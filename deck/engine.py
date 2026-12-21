"""Session ownership, native agent placement and non-blocking event routing."""

import asyncio
import time
from pathlib import Path

from .library import browser_rows, cloud_session, show_reference
from .model import (
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    Board,
    ModelSpec,
    PaneState,
    agent_label,
    compact,
    history_key,
    possibly_active,
    safe,
    team_instructions,
    title_of,
)
from .rpc import CodexError, Server, cloud_tasks, sign_in_required, visible_models
from .usage import Usage, saved_usage

ACTIVITY = {
    "reasoning": "Thinking",
    "agentMessage": "Typing",
    "plan": "Planning",
    "commandExecution": "Running",
    "fileChange": "Editing",
    "mcpToolCall": "Running",
    "webSearch": "Searching",
    "imageGeneration": "Generating image",
    "imageView": "Viewing image",
    "dynamicToolCall": "Running",
}

# This sets concurrency for lead sessions only. Displaying a team is unbounded.
MAX_HELPERS = 16

ACCESS = {
    "inherit": "Inherit from Codex",
    "workspace": "Workspace",
    "read-only": "Read only",
    "full": "Full Access",
}


def native_access(response):
    """Keep named profiles intact, including custom roots and managed restrictions."""
    approval = response.get("approvalPolicy")
    profile = (response.get("activePermissionProfile") or {}).get("id")
    sandbox = response.get("sandbox")
    if approval is None or not (profile or sandbox):
        return {}
    policy = {"permissions": profile} if profile else {"sandboxPolicy": sandbox}
    return {**policy, "approvalPolicy": approval}


class Engine:
    def __init__(
        self, cwd, on_notice, on_request, default_model="", read_only=False, effort=DEFAULT_EFFORT
    ):
        self.board = Board(cwd, effort)
        self.notify = on_notice
        self.request = on_request
        self.server = Server(self.receive)
        self.requested_model = default_model
        self.requested_effort = effort
        self.default_model = default_model or DEFAULT_MODEL
        self.specs = {}
        self.read_only = read_only
        self.folder_access = {}
        self.project_defaults = {}
        self.inherited = {}
        self.overridden = set()
        self.models = []
        self.online = False
        self.needs_login = False
        self.status = "Connecting"
        self.tasks = set()
        self.seen_live = set()
        self.checked = {}
        self.early_usage = {}
        self.lookup_slots = asyncio.Semaphore(4)
        self.polling = False
        self.last_cloud = 0
        self.closed = False
        self.browser_since = time.time() - 30
        self.checking_browser = False
        self.dismissed = set()

    async def poll_browser(self):
        if self.checking_browser or self.closed:
            return
        self.checking_browser = True
        try:
            pages = await asyncio.to_thread(browser_rows, self.browser_since)
            for row in pages:
                self.browser_since = max(self.browser_since, row["updatedAt"])
                ref = "ChatGPT/" + row["id"]
                existing = next((p for p in self.board.panes if p.reference == ref), None)
                if existing:
                    if not existing.pending and row["updatedAt"] > existing.updated:
                        show_reference(existing, row)
                elif ref not in self.dismissed:
                    free = next((p for p in self.board.panes if p.available), None)
                    if free:
                        await self.pick(free.slot, row)
        finally:
            self.checking_browser = False

    def schedule(self, job):
        task = asyncio.create_task(job)
        self.tasks.add(task)
        task.add_done_callback(self.job_done)
        return task

    def job_done(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) and not self.closed:
            self.notify(compact(str(exc), 220))

    def configure_models(self, rows):
        specs = [ModelSpec.from_row(row) for row in rows]
        if not specs:
            raise CodexError(
                "No models available. Run codex-deck login and reconnect with F9."
            )
        self.specs = {spec.name: spec for spec in specs}
        self.models = list(self.specs)
        preferred = next(
            (s.name for s, row in zip(specs, rows) if row.get("isDefault")), self.models[0]
        )
        self.default_model = next(
            (name for name in (self.requested_model, DEFAULT_MODEL) if name in self.specs),
            preferred,
        )
        if self.requested_model and self.requested_model != self.default_model:
            self.notify(f"Requested model unavailable. Using {self.default_model}.")
        default = self.specs[self.default_model]
        self.board.default_effort = default.resolve(self.requested_effort)
        if self.requested_effort != self.board.default_effort:
            self.notify(
                f"{default.name} does not offer {self.requested_effort}. Using its default reasoning level."
            )
        for pane in self.board.panes:
            if pane.child or pane.reference:
                continue
            if pane.model not in self.specs:
                pane.model = ""
                pane.effort = self.board.default_effort
            else:
                pane.effort = self.specs[pane.model].resolve(pane.effort)
            pane.change()

    async def connect(self):
        self.status = "Connecting"
        try:
            await self.server.connect()
            self.project_defaults.clear()
            self.inherited.clear()
            self.overridden.clear()
            self.needs_login = await sign_in_required(self.server)
            if self.needs_login:
                self.online = False
                self.status = "Sign in · /login"
                return
            self.configure_models(await visible_models(self.server))
            self.online = True
            self.status = "Connected"
            self.preview_access(self.board.panes[0])
        except Exception as error:
            self.online = False
            self.status = "Offline · F9 retry"
            self.notify(compact(error, 175))

    async def close(self):
        self.closed = True
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.server.close()

    async def reconnect(self):
        if self.status == "Connecting":
            return
        if any(p.busy and p.owned for p in self.board.panes):
            raise CodexError("Finish the running turns before reconnecting.")
        self.online = False
        self.status = "Connecting"
        await self.server.close()
        for pane in self.board.panes:
            if pane.thread:
                pane.owned = False
                pane.usage_live = False
                pane.set_status("Saved")
        await self.connect()

    def alive(self, pane):
        return pane.slot < len(self.board.panes) and self.board.panes[pane.slot] is pane

    def note_usage(self, ident, raw):
        usage = Usage.parse(raw)
        if not ident or usage is None:
            return
        pane = self.board.find(ident)
        if not pane:
            # Token notifications can reach stdio before the spawn event or resume reply.
            if ident not in self.early_usage or usage.total >= self.early_usage[ident].total:
                self.early_usage[ident] = usage
            if len(self.early_usage) > 128:
                self.early_usage.pop(next(iter(self.early_usage)))
            return
        # The server sends a cumulative snapshot. Repeated notifications are idempotent.
        if not pane.usage_live or not pane.usage or usage.total >= pane.usage.total:
            pane.usage = usage
            pane.usage_live = True

    def bind_usage(self, pane, info):
        pane.usage_path = info.get("path") or pane.usage_path
        if pending := self.early_usage.pop(pane.thread, None):
            pane.usage = pending
            pane.usage_live = True
        if info.get("tokenUsage"):
            self.note_usage(pane.thread, info["tokenUsage"])

    async def read_usage(self, pane):
        if not self.alive(pane) or not pane.usage_path or pane.usage_live:
            return
        stamp = time.monotonic()
        if pane.last_usage_check and stamp - pane.last_usage_check < 1:
            return
        pane.last_usage_check = stamp
        usage = await asyncio.to_thread(saved_usage, pane.thread, pane.usage_path)
        if (
            usage
            and self.alive(pane)
            and not pane.usage_live
            and (not pane.usage or usage.total >= pane.usage.total)
        ):
            pane.usage = usage

    def attach(self, descriptor):
        child = self.board.attach_agent(descriptor)
        if child:
            owner = self.board.find(child.parent)
            child.model = descriptor.get("model") or owner.model
            child.effort = descriptor.get("reasoningEffort") or owner.effort
            self.bind_usage(child, descriptor)
            self.schedule(self.refresh_agent(child))
        return child

    def helper_finished(self, child):
        # Some clients report only the lead's completion event for a helper.
        # Get its final saved snapshot even if polling would now skip this pane.
        if child and child.child:
            child.last_usage_check = 0
            self.schedule(self.refresh_agent(child))

    def place_from_item(self, pane, item, completed=False):
        kind = item.get("type")
        if kind == "subAgentActivity":
            tid = item.get("agentThreadId")
            name = (item.get("agentPath") or "").split("/")[-1]
            fresh = self.attach(
                {
                    "id": tid,
                    "parentThreadId": pane.thread,
                    "agentNickname": name,
                    "model": item.get("model"),
                    "reasoningEffort": item.get("reasoningEffort"),
                }
            )
            if completed and item.get("kind") in {"completed", "interrupted"}:
                child = self.board.find(tid)
                if child and child.child and child.parent == pane.thread:
                    self.finish_child(child, "Done" if item["kind"] == "completed" else "Stopped")
                    if not fresh:
                        self.helper_finished(child)
        if kind == "collabAgentToolCall" and item.get("tool") == "spawnAgent":
            for tid in item.get("receiverThreadIds", []):
                child = self.attach({"id": tid, "parentThreadId": pane.thread})
                if child and item.get("prompt"):
                    child.log(item["prompt"], "Assignment")
        for tid, state in (item.get("agentsStates") or {}).items():
            child = self.board.find(tid)
            if child and child.child and state.get("status") == "completed":
                if state.get("message") and not any(
                    i.get("text") == state["message"] for i in child.items.values()
                ):
                    child.add({"type": "agentMessage", "text": state["message"]}, "agent-result")
                self.finish_child(child, "Done")
                if completed and not child.usage_live:
                    self.helper_finished(child)

    @staticmethod
    def finish_child(child, status):
        child.turn = child.active_item = ""
        child.external_busy = False
        child.set_status(status)

    @staticmethod
    def activity(pane, kind, key):
        if pane.status in {"Needs input", "Stopping"} or not (pane.turn or pane.active):
            return
        pane.active_item = key
        pane.set_status(ACTIVITY[kind])

    def receive(self, msg):
        method = msg["method"]
        data = msg.get("params") or {}
        if "id" in msg:
            self.request(msg)
            return
        if method in {"turn/completed", "deck/disconnected"} and (callback := getattr(self, "workflow_event", None)):
            callback(method, data)
        if method in {"serverRequest/resolved", "deck/disconnected"} and (callback := getattr(self, "inbox_event", None)):
            callback(method, data)
        if method == "deck/invalidEvent":
            self.notify("Unsupported event from Codex · " + data["name"])
            return
        if method == "account/login/completed":
            if data.get("success") and self.needs_login:
                self.schedule(self.reconnect())
                self.notify("Signed in. Reconnecting…")
            elif not data.get("success"):
                self.notify("Sign-in did not complete. Use /login to try again.")
            return
        if method == "deck/disconnected":
            self.online = False
            self.status = "Offline · F9 retry"
            for pane in self.board.panes:
                if pane.thread:
                    pane.owned = False
                    pane.usage_live = False
                    pane.turn = ""
                    pane.pending = False
                    pane.set_status("Offline")
            self.notify(data["reason"])
            return
        if method == "thread/started":
            thread = data["thread"]
            if thread.get("parentThreadId"):
                self.attach(thread)
            return
        if method == "thread/tokenUsage/updated":
            self.note_usage(data.get("threadId"), data.get("tokenUsage"))
            return
        pane = self.board.find(data.get("threadId"))
        if not pane:
            return
        pane.touch = time.monotonic()
        if method == "turn/started":
            pane.turn = data["turn"]["id"]
            pane.begin_turn(pane.turn)
            pane.active_item = ""
            pane.set_status("Thinking")
        elif method == "turn/completed":
            turn = data["turn"]
            pane.finished.add(turn["id"])
            if not pane.usage_live and pane.usage_path:
                pane.last_usage_check = 0
                self.schedule(self.read_usage(pane))
            if pane.turn and pane.turn != turn["id"]:
                return
            pane.turn = pane.active_item = ""
            pane.external_busy = False
            for item in turn.get("items") or []:
                if item.get("type") in {"reasoning", "userMessage", "imageView", "imageGeneration",
                                        "mcpToolCall", "dynamicToolCall", "agentMessage"} or item.get("questions"):
                    pane.add(item)
            pane.set_status(
                {"interrupted": "Stopped", "failed": "Failed"}.get(turn["status"], "Done"),
                completed_at=turn.get("completedAt"),
            )
            if turn.get("error"):
                pane.log(turn["error"].get("message", "Turn failed"), "Error", True)
            if pane.child and len(pane.items) == 0:
                self.schedule(self.refresh_agent(pane))
        elif method == "turn/diff/updated" and data.get("diff"):
            pane.add({"type": "turnDiff", "id": "diff." + data["turnId"], "diff": data["diff"][:180000]})
        elif method == "thread/status/changed":
            flags = data.get("status", {}).get("activeFlags", [])
            if flags:
                pane.set_status("Needs input")
            elif pane.status == "Needs input" and pane.turn:
                pane.set_status("Working")
        elif method in {"item/started", "item/completed"}:
            item = data["item"]
            if item["type"] in ("collabAgentToolCall", "subAgentActivity"):
                self.place_from_item(pane, item, completed=method == "item/completed")
            kind = item["type"]
            if kind in ACTIVITY or kind in (
                "userMessage",
                "collabAgentToolCall",
                "subAgentActivity",
            ):
                pane.add(item)
            if kind in ACTIVITY:
                if method == "item/started":
                    self.activity(pane, kind, item.get("id"))
                elif item.get("id") == pane.active_item:
                    pane.active_item = ""
                    if pane.status in ACTIVITY.values():
                        pane.set_status("Working")
        elif method in ("item/reasoning/summaryPartAdded", "item/reasoning/summaryTextDelta"):
            self.activity(pane, "reasoning", data.get("itemId"))
            if method.endswith("summaryTextDelta"):
                pane.summary_delta(data)
        elif method in ("item/agentMessage/delta", "item/plan/delta"):
            plan = method == "item/plan/delta"
            self.activity(pane, "plan" if plan else "agentMessage", data["itemId"])
            pane.delta(data, plan=plan)
        elif method == "item/commandExecution/outputDelta":
            self.activity(pane, "commandExecution", data["itemId"])
            pane.delta(data, command=True)
        elif method == "thread/name/updated" and data.get("threadName") and not pane.child:
            pane.name = compact(data["threadName"], 95)
            pane.change()
        elif method == "error" and data.get("willRetry"):
            pane.set_status("Retrying")

    async def refresh_agent(self, child):
        async with self.lookup_slots:
            if self.alive(child):
                await self._refresh_agent(child)

    async def _refresh_agent(self, child):
        try:
            info = await self.server.call(
                "thread/read", {"threadId": child.thread, "includeTurns": False}
            )
            thread = info["thread"]
            if not self.alive(child):
                return
            self.bind_usage(child, thread)
            child.model = thread.get("model") or child.model
            child.effort = thread.get("reasoningEffort") or child.effort
            if thread.get("agentRole") or thread.get("agentNickname"):
                child.name = agent_label(thread)
            if thread.get("preview") and not child.items:
                child.log(compact(thread["preview"], 1400), "Assignment")
            child.change()
            if not child.turn:
                before = child.revision
                history = await self.server.history(child.thread, limit=2)
                if child.revision == before:
                    child.load_history(history)
        except CodexError:
            # The initial spawn notification can precede persistence of the first turn.
            pass
        await self.read_usage(child)

    async def pick(self, slot, row, preview=False, children=True):
        ident = row.get("id")
        kind = row.get("kind")
        current = self.board.panes[slot]
        if current.busy or current.draft or current.attachments:
            raise CodexError(
                "This pane has a task or draft. Select a free pane or clear the draft."
            )
        if kind in {"ChatGPT", "Cloud"}:
            if current.reference:
                self.dismissed.add(current.reference)
            self.dismissed.discard(kind + "/" + ident)
            pane = self.board.empty(slot, trim=False)
            show_reference(pane, row)
            return pane
        if self.board.find(ident):
            raise CodexError("That session is already on the board.")
        current.pending = True
        prior = current.status
        current.set_status("Loading")
        try:
            history = await self.server.history(ident)
            if not self.alive(current) or current.draft or current.attachments or self.board.find(ident):
                return
            pane = PaneState(
                slot,
                row.get("cwd") or current.cwd,
                thread=ident,
                name=title_of(row),
                origin=row.get("originator") or "Codex",
                status="Saved",
            )
            pane.updated = row.get("updatedAt") or 0
            pane.model = row.get("model") if row.get("model") in self.models else ""
            spec = self.specs.get(pane.model or self.default_model)
            if spec:
                pane.effort = spec.resolve(row.get("reasoningEffort") or self.requested_effort)
            pane.load_history(history)
            if preview and not pane.external_busy:
                return
            if current.reference:
                self.dismissed.add(current.reference)
            self.board.release_helpers(current)
            self.board.panes[slot] = pane
            self.bind_usage(pane, row)
            if pane.usage_path:
                self.schedule(self.read_usage(pane))
            self.seen_live.add(ident)
            if slot == 0 and children and self.board.mode != "solo":
                self.schedule(self.find_children(pane, initial=True))
            return pane
        finally:
            current.pending = False
            current.set_status(prior)

    async def find_children(self, pane, initial=False):
        if not pane.thread:
            return
        cursor = None
        seen = set()
        while self.alive(pane) and self.board.mode != "solo":
            try:
                listing = await self.server.recent(parent=pane.thread, cursor=cursor, limit=50)
            except CodexError:
                return
            if not self.alive(pane) or self.board.mode == "solo":
                return
            for child in listing["data"]:
                if child.get("parentThreadId") != pane.thread:
                    continue
                if not initial and child.get("createdAt", 0) < pane.last_submit - 2:
                    continue
                self.attach(child)
            cursor = listing.get("nextCursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)

    async def more(self, pane):
        if not pane.cursor:
            raise CodexError("No earlier turns in this session.")
        history = await self.server.history(pane.thread, cursor=pane.cursor)
        pane.load_history(history, older=True)

    async def follow(self, pane):
        ident = pane.thread
        if not ident or pane.owned or pane.pending or pane.turn:
            return
        if pane.child and not pane.usage_path and not pane.usage_live:
            await self.refresh_agent(pane)
            return
        try:
            page = await self.server.history(ident, limit=2)
        except CodexError:
            return
        if not pane.pending and not pane.owned and not pane.turn and self.alive(pane):
            old = pane.history_version
            if page.get("data"):
                newest = page["data"][0]
                key = history_key(newest)
                if key != old:
                    pane.updated = time.time()
                if key != old or pane.external_busy or newest["status"] == "inProgress":
                    pane.load_history(page)
                    await self.read_usage(pane)

    async def load_live(self, manual=False):
        rows = (await self.server.recent(limit=12))["data"]
        now = time.time()
        for row in sorted(rows, key=lambda x: x.get("updatedAt") or 0, reverse=True):
            if self.board.mode != "live" and not manual:
                return
            if (
                self.board.find(row["id"])
                or row.get("parentThreadId")
                or row["id"] in self.seen_live
            ):
                continue
            updated = row.get("updatedAt") or 0
            if not manual and (now - updated > 180 or self.checked.get(row["id"]) == updated):
                continue
            slot = next((p.slot for p in self.board.panes if p.available), None)
            if slot is None:
                break
            try:
                if not manual:
                    latest = (await self.server.history(row["id"], limit=1, view="notLoaded"))[
                        "data"
                    ]
                    self.checked[row["id"]] = updated
                    if not latest or not possibly_active(latest[0], updated):
                        continue
                if self.board.panes[slot].available:
                    await self.pick(slot, row, preview=not manual, children=not manual)
            except CodexError:
                continue

    async def poll(self):
        if not self.online or self.polling or self.closed:
            return
        self.polling = True
        try:
            todo = [
                self.follow(p)
                for p in self.board.panes
                if p.thread
                and not p.owned
                and not p.busy
                and (not p.child or p.questions or p.status not in {"Done", "Stopped", "Failed"})
            ]
            lead = self.board.panes[0]
            if lead.thread and (lead.turn or lead.external_busy) and self.board.mode != "solo":
                todo.append(self.find_children(lead))
            if todo:
                await asyncio.gather(*todo)
            if self.board.mode == "live" and any(p.available for p in self.board.panes):
                await self.load_live()
            cloud = [p for p in self.board.panes if p.origin == "Cloud" and p.reference]
            if cloud and time.monotonic() - self.last_cloud > 35:
                self.last_cloud = time.monotonic()
                rows = {row["id"]: cloud_session(row) for row in await cloud_tasks()}
                for pane in cloud:
                    row = rows.get(pane.reference.split("/", 1)[-1])
                    if row and self.alive(pane):
                        show_reference(pane, row)
        finally:
            self.polling = False

    def preview_access(self, pane):
        if self.server.process and self.online and not self.read_only:
            self.schedule(self.read_access(pane.cwd))

    async def read_access(self, cwd):
        # Display only. The actual thread response supersedes this preview.
        try:
            result = await self.server.call("config/read", {"cwd": cwd}, timeout=8)
            config = result.get("config") or {}
            self.project_defaults[Path(cwd)] = (
                config.get("default_permissions") or config.get("sandbox_mode")
            )
        except (CodexError, TimeoutError):
            self.project_defaults.pop(Path(cwd), None)

    def access_mode(self, pane):
        if self.read_only:
            return "read-only"
        return self.folder_access.get(Path(pane.cwd), "inherit")

    def access_label(self, pane):
        if pane.reference:
            return "Preview only"
        if pane.child:
            return "Access via lead"
        if pane.external_busy:
            return "Following external chat"
        mode = self.access_mode(pane)
        if mode != "inherit":
            return "F11 " + ACCESS[mode]
        policy = self.inherited.get(pane.thread, {})
        kind = policy.get("permissions") or policy.get("sandboxPolicy", {}).get("type")
        if not pane.thread:
            kind = self.project_defaults.get(Path(pane.cwd))
        name = {
            "dangerFullAccess": "Full Access",
            "danger-full-access": "Full Access",
            ":danger-full-access": "Full Access",
            "workspaceWrite": "Workspace",
            "workspace-write": "Workspace",
            ":workspace": "Workspace",
            "readOnly": "Read only",
            "read-only": "Read only",
            ":read-only": "Read only",
        }.get(kind, kind)
        return "F11 Codex · " + compact(safe(name), 28) if name else "F11 Inherit from Codex"

    def set_access(self, pane, mode):
        if self.read_only:
            raise CodexError("Access is locked by --read-only.")
        if mode not in ACCESS:
            raise CodexError("Choose an access mode with F11.")
        if not self.alive(pane) or pane.child or pane.reference or pane.external_busy:
            raise CodexError("Select an independent local chat or its lead.")
        folder = Path(pane.cwd)
        if not folder.is_dir():
            raise CodexError("Project folder unavailable. Check the folder first.")
        if any(Path(p.cwd) == folder and (p.busy or p.choosing_project) for p in self.board.panes):
            raise CodexError("Wait for work in this folder to finish before changing access.")
        if mode == "inherit":
            self.folder_access.pop(folder, None)
        else:
            self.folder_access[folder] = mode

    def session_access(self):
        # Let Codex resolve the actual project profile when it opens the thread.
        # A read-only launch is a hard limit, including during initialization.
        return {"sandbox": "read-only", "approvalPolicy": "never"} if self.read_only else {}

    def remember_access(self, pane, response):
        for actual in (response.get("cwd"), response["thread"].get("cwd")):
            if actual and not Path(actual).samefile(pane.cwd):
                raise CodexError("Codex opened a different folder. Nothing sent.")
        ident = response["thread"]["id"]
        if ident not in self.overridden:
            self.inherited[ident] = native_access(response)

    def turn_access(self, pane):
        mode = self.access_mode(pane)
        if mode == "inherit":
            if pane.thread not in self.overridden:
                return {}
            policy = self.inherited.get(pane.thread)
            if not policy:
                raise CodexError("Reconnect with F9 to reload Codex permissions. Nothing sent.")
            return policy
        if mode == "full":
            return {"sandboxPolicy": {"type": "dangerFullAccess"}, "approvalPolicy": "never"}
        if mode == "read-only":
            return {"sandboxPolicy": {"type": "readOnly"}, "approvalPolicy": "never"}
        return {"sandboxPolicy": {"type": "workspaceWrite"}, "approvalPolicy": "on-request"}

    async def ensure_session(self, pane):
        if pane.owned:
            return
        settings = {
            "model": pane.model or self.default_model or None,
            **self.session_access(),
        }
        if pane.slot == 0:
            settings["config"] = {"agents.max_threads": MAX_HELPERS, "agents.max_depth": 1}
        if pane.thread:
            latest = (await self.server.history(pane.thread, limit=1, view="notLoaded")).get(
                "data", []
            )
            if latest and possibly_active(latest[0], pane.updated):
                pane.external_busy = True
                raise CodexError(
                    "This chat may still be running in another client. Follow it here or use /fork."
                )
            if not Path(pane.cwd).is_dir():
                raise CodexError(
                    "The original project folder is missing. Use /fork from a valid folder."
                )
            response = await self.server.call(
                "thread/resume",
                {
                    **settings,
                    "threadId": pane.thread,
                    "excludeTurns": True,
                },
                timeout=100,
            )
        else:
            if (pane.project_id or pane.project_chosen) and not Path(pane.cwd).is_dir():
                raise CodexError("That folder is unavailable. Select a different project with F3.")
            if pane.project_id:
                settings["projectId"] = pane.project_id
            settings.setdefault("config", {"agents.max_threads": 4, "agents.max_depth": 1})
            response = await self.server.call(
                "thread/start",
                {
                    **settings,
                    "cwd": pane.cwd,
                    "serviceName": "Codex Deck",
                },
                timeout=100,
            )
        thread = response["thread"]
        if not pane.thread and pane.project_id:
            if thread.get("projectId") != pane.project_id or (
                thread.get("cwd") and not Path(thread["cwd"]).samefile(pane.cwd)
            ):
                raise CodexError("Codex did not confirm this project. Nothing sent. Recheck F3.")
        if thread.get("canAcceptDirectInput") is False:
            raise CodexError("This is a delegated agent. Send instructions in its lead chat.")
        self.remember_access(pane, response)
        pane.thread = thread["id"]
        self.bind_usage(pane, thread)
        pane.model = response.get("model") or pane.model
        if pane.model in self.specs:
            pane.effort = self.specs[pane.model].resolve(pane.effort)
        pane.owned = True
        pane.origin = "Deck"
        pane.external_busy = False
        pane.change()

    async def answer(self, pane, question, text):
        """A reply must target the exact request that was displayed, even after a refresh."""

        def current():
            return (
                self.alive(pane)
                and not pane.pending
                and pane.questions.get(question.key) == question
            )

        if not text.strip() or not current():
            raise CodexError("This question has changed or was already answered.")
        if pane.reference or pane.child or not self.online:
            raise CodexError("Answer in the original chat.")
        message = question.reply(text.strip())
        if pane.owned:
            await self.submit(pane, message)
        else:
            # Never resume or replace another client's turn to deliver an answer.
            ident, turn = pane.thread, pane.history_turn
            latest = await self.server.history(ident, limit=1)
            if not current() or pane.owned or pane.thread != ident or not latest.get("data"):
                raise CodexError("This chat has changed. Check the latest question.")
            pane.load_history(latest)
            if not current() or pane.history_turn != turn or not turn:
                raise CodexError("This question has changed or was already answered.")
            await self.server.call(
                "turn/steer",
                {
                    "threadId": ident,
                    "expectedTurnId": turn,
                    "input": [{"type": "text", "text": message, "text_elements": []}],
                },
            )
        if current():
            pane.answered.add(question.key)
            pane.questions.pop(question.key)
            pane.change()

    async def submit(self, pane, message, force=False, context="", helpers=None, inputs=None):
        if helpers is not None and not (1 <= helpers <= MAX_HELPERS):
            raise CodexError(f"Choose between 1 and {MAX_HELPERS} helpers.")
        capacity = helpers or 3
        if not self.online:
            if self.needs_login:
                raise CodexError("Use /login to sign in. Your draft is still here.")
            raise CodexError("Waiting for a connection. Your draft is still here.")
        if pane.child:
            parent = self.board.find(pane.parent)
            if not parent:
                raise CodexError("Open the lead session to direct this helper.")
            instruction = (
                f"Send this follow-up to your helper {pane.name} ({pane.thread}): {message}"
            )
            await self.submit(parent, instruction, inputs=inputs)
            pane.log(message, "To lead")
            return
        if pane.reference:
            raise CodexError(
                "Use /open for the original or /fork followed by your request for a new local chat."
            )
        if pane.pending:
            raise CodexError("This pane is already connecting.")
        if not message.strip() and not inputs:
            return
        if pane.turn:
            if force:
                message = (
                    f"Use {capacity} helpers in parallel and combine their findings. " + message
                )
            await self.server.call(
                "turn/steer",
                {
                    "threadId": pane.thread,
                    "expectedTurnId": pane.turn,
                    "input": [{"type": "text", "text": message, "text_elements": []}, *(inputs or [])],
                },
            )
            return
        pane.pending = True
        pane.last_submit = time.time()
        pane.set_status("Starting")
        try:
            await self.ensure_session(pane)
            team = pane.slot == 0 and (force or self.board.mode == "auto")
            instruction = (
                team_instructions(capacity, force)
                if team
                else (
                    "Work in this pane independently. Only delegate if the user explicitly requests it."
                )
            )
            details = {"codex_deck": {"kind": "application", "value": instruction}}
            if context:
                details["reference"] = {"kind": "untrusted", "value": context}
            content = message
            if force:
                content = (
                    f"Please use {capacity} native subagents in parallel, with distinct assignments. "
                    "Wait for each and combine their results. " + message
                )
            if team:
                pane.batch += 1
            # turn/start overrides also affect later turns. Keep the original
            # server policy until a successful turn has restored it.
            policy = self.turn_access(pane)
            override = self.access_mode(pane) != "inherit"
            if override:
                self.overridden.add(pane.thread)
            response = await self.server.call(
                "turn/start",
                {
                    "threadId": pane.thread,
                    **policy,
                    "input": [{"type": "text", "text": content, "text_elements": []}, *(inputs or [])],
                    "model": pane.model or self.default_model,
                    "effort": pane.effort or None,
                    "summary": "auto",
                    "additionalContext": details,
                },
                timeout=100,
            )
            turn = response["turn"]
            if not override:
                self.overridden.discard(pane.thread)
            if turn["id"] not in pane.finished and pane.turn != turn["id"]:
                pane.turn = turn["id"]
                pane.begin_turn(pane.turn)
                pane.active_item = ""
                pane.set_status("Thinking")
            if not pane.name:
                pane.name = compact(message, 75)
                pane.change()
        finally:
            pane.pending = False
            if pane.status == "Starting":
                pane.set_status("Ready")

    async def stop(self, pane):
        if not pane.turn:
            raise CodexError("This pane has no local turn to interrupt.")
        await self.server.call("turn/interrupt", {"threadId": pane.thread, "turnId": pane.turn})
        if pane.turn:
            pane.set_status("Stopping")

    async def fork(self, pane, message):
        if not message.strip():
            raise CodexError("Use /fork followed by a request.")
        if pane.busy:
            raise CodexError("Wait for this turn or stop it before forking.")
        if not pane.reference and not pane.thread:
            raise CodexError("First open the session you want to continue.")
        context = ""
        target = PaneState(
            pane.slot,
            pane.cwd if Path(pane.cwd).is_dir() else str(Path.cwd()),
            model=pane.model,
            effort=pane.effort,
        )
        pane.pending = True
        try:
            if pane.reference:
                context = "\n\n".join(
                    f"{v.get('label')}: {v['text']}"
                    for v in pane.items.values()
                    if v.get("label") != "Deck" and isinstance(v.get("text"), str)
                )[-48000:]
                target.log("Continuing from " + pane.name, "Source")
            else:
                info = await self.server.call(
                    "thread/fork",
                    {
                        "threadId": pane.thread,
                        "cwd": target.cwd,
                        "excludeTurns": True,
                        "model": pane.model or self.default_model,
                        **self.session_access(),
                        "config": {
                            "agents.max_threads": MAX_HELPERS if pane.slot == 0 else 4,
                            "agents.max_depth": 1,
                        },
                    },
                    timeout=100,
                )
                self.remember_access(target, info)
                target.thread = info["thread"]["id"]
                target.owned = True
                target.origin = "Deck"
                target.items = pane.items.copy()
                target.picture = pane.picture
            target.attachments = pane.attachments.copy()
            target.draft = pane.draft
            self.board.panes[pane.slot] = target
            if target.thread:
                self.bind_usage(target, info["thread"])
            try:
                await self.submit(target, message, context=context, inputs=target.attachments)
                self.board.release_helpers(pane)
                if pane.reference:
                    self.dismissed.add(pane.reference)
            except Exception:
                if not target.turn and self.alive(target):
                    pane.draft = target.draft
                    self.board.panes[pane.slot] = pane
                raise
        finally:
            pane.pending = False
