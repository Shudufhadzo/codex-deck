"""Local workspace snapshots, explicit message routing and in-memory follow-ups."""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Button, Label, SelectionList, Static

from .compose import describe, media_versions, verify_attachments
from .library import chat_rows, cloud_session, home_dir, read_file, show_reference, write_file
from .model import Board, PaneState, compact, safe
from .rpc import CodexError, cloud_tasks
from .views import Ask, Choose, Dialog

WORKFLOW_COMMANDS = {"workspace", "queue", "assign", "broadcast"}
WORKSPACES = "workspaces.json"


def workspaces():
    """Never use a user-provided workspace name as a file path."""
    rows = read_file(WORKSPACES, None)
    if rows is None and not (home_dir() / WORKSPACES).exists():
        return {}
    if not isinstance(rows, dict):
        raise CodexError("Cannot read workspaces.json. The file was left untouched.")
    return rows


def snapshot(app):
    # Deliberate allow-list. Never serialize a pane, its prompts or its credentials.
    board = app.engine.board
    return {
        "layout": app.arrangement, "commands": app.output_mode, "mode": board.mode,
        "split": app.split, "details": app.show_details, "zoomed": app.zoomed,
        "expanded": app.expanded, "selected": app.selected,
        "panes": [
            {
                "cwd": str(Path(p.cwd).absolute()), "thread": p.thread,
                "parent": p.parent if p.child else "", "reference": p.reference,
                "name": p.name, "model": p.model or app.engine.default_model,
                "effort": p.effort, "pinned": p.pinned,
                "project_id": p.project_id, "project_name": p.project_name,
                "project_chosen": p.project_chosen,
            }
            for p in board.panes
        ],
    }


async def stage_workspace(engine, rows):
    """Read all sessions before replacing even one pane. No resume, start or submit."""
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise CodexError("Invalid workspace. Your current panes are unchanged.")
    for row in rows:
        strings = ("cwd", "thread", "reference", "parent", "project_id", "model", "effort")
        if any(not isinstance(row.get(k, ""), str) for k in strings) or not row.get("cwd"):
            raise CodexError("Invalid saved pane settings. The current workspace is unchanged.")
    board = Board(rows[0]["cwd"], engine.board.default_effort)
    board.ensure_capacity(len(rows))
    references = {r.get("reference") for r in rows if r.get("reference")}
    previews = {}
    if any(ref.startswith("ChatGPT/") for ref in references):
        previews.update({"ChatGPT/" + r["id"]: r for r in await asyncio.to_thread(chat_rows)})
    if any(ref.startswith("Cloud/") for ref in references):
        previews.update({"Cloud/" + r["id"]: cloud_session(r) for r in await cloud_tasks()})
    for slot, row in enumerate(rows):
        path = Path(row["cwd"])
        if not path.is_absolute() or not await asyncio.to_thread(path.is_dir):
            raise CodexError(f"Workspace folder is unavailable · {safe(path)}")
        thread, ref, parent = row.get("thread"), row.get("reference"), row.get("parent")
        if (thread and ref) or board.find(thread) or (parent and not thread):
            raise CodexError("Invalid or duplicate workspace session.")
        pane = PaneState(slot, str(path))
        if ref:
            if ref not in previews:
                raise CodexError(f"Saved preview is no longer available · {safe(ref)}")
            show_reference(pane, previews[ref])
        elif thread:
            if not engine.online:
                raise CodexError("Connect to Codex before restoring saved sessions.")
            info = (await engine.server.call(
                "thread/read", {"threadId": thread, "includeTurns": False}
            ))["thread"]
            if (
                info.get("id") != thread
                or not info.get("cwd") or not path.samefile(info["cwd"])
                or (row.get("project_id") and info.get("projectId")
                    and row["project_id"] != info["projectId"])
                or (parent and (not slot or parent != board.panes[0].thread
                                or (info.get("parentThreadId") or parent) != parent))
            ):
                raise CodexError("The session, lead or project folder changed. Check F2.")
            pane.thread = thread
            pane.parent, pane.child = parent or "", bool(parent)
            pane.updated = info.get("updatedAt") or 0
            pane.origin = "Helper" if parent else info.get("originator") or "Codex"
            pane.usage_path = info.get("path") or ""
            pane.set_status("Saved")
            pane.load_history(await engine.server.history(thread))
            if parent:
                board.placed.add(thread)
        pane.project_id = row.get("project_id") or ""
        pane.project_name = safe(row.get("project_name"))
        pane.project_chosen = bool(row.get("project_chosen") or pane.project_id)
        pane.name = safe(row.get("name")) or pane.name
        pane.pinned = row.get("pinned") is True
        pane.model = row.get("model") or ""
        if engine.specs and pane.model not in engine.specs:
            pane.model = ""
        spec = engine.specs.get(pane.model or engine.default_model)
        effort = row.get("effort") or board.default_effort
        pane.effort = spec.resolve(effort) if spec else effort
        board.panes[slot] = pane
    return board


class Recipients(Dialog):
    BINDINGS = [Binding("enter", "review", priority=True)]

    def __init__(self, choices):
        super().__init__()
        self.choices = choices

    def compose(self):
        with Vertical(classes="dialog library"):
            yield Label("Broadcast  ·  Choose recipients", classes="dialog-title")
            yield SelectionList(*[(Text(label), i) for i, label in self.choices])
            yield Static("Space  Toggle     Enter  Review     Esc  Cancel", classes="hints")
            yield Button("Review", variant="primary")

    @on(Button.Pressed)
    def action_review(self):
        selected = self.query_one(SelectionList).selected
        if selected:
            self.dismiss(selected)
        else:
            self.notify("Select at least one recipient.")


def label(pane):
    name = pane.name or pane.project_name or pane.folder
    route = " via lead" if pane.child else ""
    suffix = " · " + safe(pane.thread[-6:]) if pane.thread else ""
    return f"{safe(compact(name, 45))}{route} · {safe(pane.folder)}{suffix}"


@dataclass(eq=False)
class Route:
    pane: PaneState
    owner: PaneState
    identity: tuple
    turn: str


@dataclass(eq=False)
class FollowUp:
    route: Route
    text: str
    inputs: list
    files: tuple
    state: str = "Waiting"

    def check_files(self):
        if file_versions(self.inputs) != self.files:
            raise CodexError("Queued media changed. Remove the follow-up and attach the new file.")


def file_versions(inputs):
    """Pause instead of sending a newly replaced asset behind the user's back."""
    return tuple(media_versions(inputs).items())


class WorkflowMixin:
    def init_workflow(self):
        self.follow_ups = []
        self.engine.workflow_event = self.workflow_event

    def queue_count(self):
        return len(self.follow_ups)

    def _workspace_guard(self):
        if self.sending or self.queue_count() or self.inbox_count() or any(
            p.busy or p.external_busy or p.choosing_project or p.draft or p.attachments
            or p.questions or (p.child and p.active)
            for p in self.engine.board.panes
        ):
            raise CodexError("Finish active work and resolve drafts, attachments, inbox and queue first.")
        return [(id(p), p.thread, p.revision) for p in self.engine.board.panes]

    async def restore_workspace(self, record):
        original = self._workspace_guard()
        engine = self.engine
        staged = await stage_workspace(engine, record["panes"])
        layout = record.get("layout")
        commands = record.get("commands")
        mode = record.get("mode")
        if (layout not in ("grid", "lead", "columns", "focus")
                or commands not in ("quiet", "compact", "full")
                or mode not in ("solo", "auto", "live")):
            raise CodexError("Unknown workspace layout or mode.")
        if self._workspace_guard() != original:
            raise CodexError("The current workspace changed. Check the panes and try again.")
        staged.mode = mode
        engine.dismissed.update(p.reference for p in engine.board.panes if p.reference)
        engine.board = staged
        for pane in staged.panes:
            if pane.reference:
                engine.dismissed.discard(pane.reference)
            if pane.thread:
                engine.seen_live.add(pane.thread)
                if pane.usage_path:
                    engine.schedule(engine.read_usage(pane))
        self.arrangement, self.output_mode = layout, commands
        split = record.get("split")
        self.split = split if type(split) is int and 25 <= split <= 80 else 66
        self.show_details, self.zoomed = bool(record.get("details")), bool(record.get("zoomed"))
        expanded, selected = record.get("expanded"), record.get("selected")
        slots = range(len(staged.panes))
        self.expanded = expanded if type(expanded) is int and expanded in slots else None
        self.action_pane(selected if type(selected) is int and selected in slots else 0)
        engine.preview_access(staged.panes[self.selected])

    async def _workspaces(self, arg):
        rows = workspaces()
        action, _, name = arg.partition(" ")
        names = sorted(rows, key=str.casefold)
        if not action or action == "list":
            options = [("save", "Save current workspace")]
            options.extend((("load", n), "Open  ·  " + safe(n)) for n in names)
            if names:
                options.append(("delete", "Forget a workspace…"))
            action = await self.dialog(Choose("Workspaces", options))
            if isinstance(action, tuple):
                action, name = action
        if not action:
            return
        if action not in {"save", "load", "delete"}:
            raise CodexError("Use /workspace or /workspace save, load or delete followed by a name.")
        if not name:
            if action == "save":
                name = await self.dialog(Ask(
                    "Save workspace", "Name for these sessions, projects and layout. Drafts, queue and access are excluded."
                ))
            elif names:
                name = await self.dialog(Choose("Select workspace", [(n, safe(n)) for n in names]))
            else:
                raise CodexError("No workspaces saved yet. Try /workspace save followed by a name.")
        if not name:
            return
        name = name.strip()
        if not name or name != compact(safe(name), 80):
            raise CodexError("Use a short name with single spaces, up to 80 characters.")
        if action != "save" and name not in rows:
            raise CodexError("Unknown workspace. Use /workspace to see saved names.")
        if action == "load":
            await self.restore_workspace(rows[name])
            self.notice(f"Opened {name}. Nothing was sent.")
            return
        if name in rows:
            verb = "Replace" if action == "save" else "Forget"
            if not await self.dialog(Ask(
                f"{verb} {name}?", "Only the saved workspace changes. Conversations stay in F2.",
                choices=[(True, verb), (False, "Cancel")],
            )):
                return
        if workspaces() != rows:
            raise CodexError("Saved workspaces changed. Reopen /workspace.")
        if action == "save":
            rows[name] = snapshot(self)
        else:
            del rows[name]
        write_file(WORKSPACES, rows)
        self.notice(("Saved " if action == "save" else "Forgot ") + name)

    def _route(self, pane):
        e = self.engine
        owner = e.board.find(pane.parent) if pane.child else pane
        if (e.closed or not e.online or not e.alive(pane) or not owner or owner.reference or owner.child
                or owner.pending or owner.external_busy or owner.choosing_project
                or not (owner.thread or owner.project_chosen)):
            raise CodexError("Choose a connected local conversation or a project with F3.")
        identity = (
            pane.thread, pane.cwd, pane.name if pane.child else "", owner.thread,
            owner.cwd, owner.project_id, e.access_mode(owner), owner.model, owner.effort,
        )
        return Route(pane, owner, identity, owner.turn)

    def _check_route(self, route, expected_turn):
        now = self._route(route.pane)
        if (now.owner is not route.owner or now.identity != route.identity
                or now.turn != expected_turn or now.owner.slot in self.sending):
            raise CodexError("The recipient, model, permissions or turn changed. Review your message.")

    def queue_next(self, pane, message, inputs=None):
        verify_attachments(pane)
        route = self._route(pane)
        if not message.strip():
            raise CodexError("Enter a follow-up message.")
        if not route.turn or not route.owner.owned or route.owner.status == "Stopping":
            raise CodexError("Queue while a local turn is running. Use Enter to send now.")
        parts = deepcopy(inputs or [])
        self.follow_ups.append(FollowUp(route, message, parts, file_versions(parts)))
        self.notice(f"Queued for {label(pane)} · /queue to edit or cancel")

    def workflow_event(self, method, data):
        """Called before Engine clears the active turn. Never dispatch from saved history."""
        if method == "deck/disconnected":
            for entry in self.follow_ups:
                entry.state = "Disconnected · check history"
            return
        turn = data.get("turn") or {}
        owner = self.engine.board.find(data.get("threadId"))
        if not owner or not owner.turn or owner.turn != turn.get("id"):
            return
        due = [
            entry for entry in self.follow_ups
            if entry.state in {"Waiting", "Reviewing"} and entry.route.owner is owner
            and entry.route.turn == owner.turn
        ]
        if not due:
            return
        if (turn.get("status") != "completed" or turn.get("error") or not owner.owned
                or any(item.state == "Reviewing" for item in due)):
            for entry in due:
                entry.state = "Held"
            self.notice("Follow-ups paused. Review or cancel them with /queue.")
            return
        for entry in due:
            entry.state = "Ready"
        self.engine.schedule(self._send_next(due))

    async def _send_next(self, due):
        first = due[0]
        owner = first.route.owner
        if first.state != "Ready":
            return
        try:
            self._check_route(first.route, "")
            if (not owner.owned or first.route.turn not in owner.finished
                    or owner.questions or owner.status != "Done"):
                raise CodexError("Check the previous turn before continuing.")
            first.check_files()
            first.state = "Sending"
            await self.engine.submit(first.route.pane, first.text, inputs=first.inputs)
            self.follow_ups.remove(first)
            self.notice("Sent follow-up to " + label(first.route.pane))
            if owner.turn and self.engine.alive(owner) and self.engine.online and owner.owned:
                for entry in due[1:]:
                    if entry.state == "Ready":
                        entry.route.turn = owner.turn
                        entry.state = "Waiting"
        except Exception as exc:
            if first.state == "Sending":
                first.state = "Unconfirmed · check history"
            self.notice(f"Queue paused · {exc}")
        finally:
            for entry in due:
                if entry.state == "Ready":
                    entry.state = "Held"

    async def _manage_queue(self):
        entry = await self.dialog(Choose("Queued follow-ups  ·  This session only", [
            (item, f"{item.state} · {label(item.route.pane)} · {compact(safe(item.text), 50)}")
            for item in self.follow_ups
        ]))
        if not entry or entry not in self.follow_ups:
            return
        if entry.state in {"Ready", "Sending"}:
            raise CodexError("Delivery is already in progress.")
        # A completion arriving during review must not send an outdated instruction.
        prior = entry.state
        entry.state = "Reviewing"
        route = entry.route
        try:
            options = [("edit", "Edit text"), ("cancel", "Remove from queue")]
            if prior != "Waiting" or route.owner.turn != route.turn:
                options.append(("retry", "Review and send now…"))
            files = ", ".join(describe(part) for part in entry.inputs)
            summary = label(route.pane) + ("\n" + files if files else "")
            action = await self.dialog(Choose(
                f"{summary}\n{safe(entry.text)}", options
            ))
            if action == "cancel":
                self.follow_ups.remove(entry)
                self.notice("Removed from queue.")
            elif action == "edit":
                text = await self.dialog(Ask("Edit follow-up", label(route.pane), entry.text))
                if text and text.strip():
                    entry.text = text
            elif action == "retry":
                self._check_route(route, "")
                if await self.dialog(Ask(
                    "Send follow-up now?",
                    f"{summary}\nCheck history first to avoid duplicate delivery.\n\n{safe(entry.text)}",
                    choices=[(True, "Send now"), (False, "Cancel")],
                )):
                    self._check_route(route, "")
                    entry.check_files()
                    entry.state = "Sending"
                    try:
                        await self.engine.submit(route.pane, entry.text, inputs=entry.inputs)
                    except Exception:
                        entry.state = "Unconfirmed · check history"
                        raise
                    self.follow_ups.remove(entry)
                    self.notice("Sent follow-up to " + label(route.pane))
        finally:
            if entry in self.follow_ups and entry.state == "Reviewing":
                entry.state = prior if route.owner.turn == route.turn else "Held"

    async def _send_selected(self, action, message):
        choices = []
        routes = {}
        for index, slot in enumerate(self.engine.board.display_order(), 1):
            pane = self.engine.board.panes[slot]
            try:
                routes[slot] = self._route(pane)
            except CodexError:
                continue
            choices.append((slot, f"Codex {index} · {label(pane)}"))
        if not choices:
            raise CodexError("Open a local session or select a project before assigning work.")
        if action == "assign":
            slot = await self.dialog(Choose("Assign to", choices))
            if slot is None:
                return
            selected = [slot]
        else:
            selected = await self.dialog(Recipients(choices))
            if not selected:
                return
        if not message:
            message = await self.dialog(Ask("Message", "Text to send to the selected recipients"))
        if not message or not message.strip():
            return
        targets = [routes[s] for s in selected]
        summary = "\n".join(
            f"{label(r.pane)} · {'Steer now' if r.turn else 'Start turn'} · {safe(r.owner.cwd)}"
            for r in targets
        )
        if not await self.dialog(Ask(
            "Send text to selected agents?", summary + "\n\n" + safe(message),
            choices=[(True, "Send"), (False, "Cancel")],
        )):
            return
        for route in targets:
            self._check_route(route, route.turn)
        # Several helpers can share one lead. Start or steer that lead once so a
        # broadcast does not race its own turn/start acknowledgement.
        groups = {}
        for route in targets:
            groups.setdefault(route.owner.slot, []).append(route)
        sent = []
        for group in groups.values():
            recipient, instruction = group[0].pane, message
            if len(group) > 1:
                recipient = group[0].owner
                helpers = ", ".join(r.pane.thread for r in group if r.pane.child)
                lead_copy = " and apply it yourself" if recipient.slot in selected else ""
                instruction = f"Relay this follow-up to helpers {helpers}{lead_copy}: {message}"
            try:
                for route in group:
                    self._check_route(route, route.turn)
                await self.engine.submit(recipient, instruction)
                sent.extend(label(r.pane) for r in group)
            except Exception as exc:
                raise CodexError(
                    f"Stopped at {label(recipient)} · {exc}. Already sent to {', '.join(sent) or 'none'}."
                ) from exc
        self.notice("Sent to " + ", ".join(sent))
        return True

    async def workflow_menu(self, action, slot, arg=""):
        pane = self.engine.board.panes[slot]
        if action == "workspace":
            await self._workspaces(arg)
        elif action == "queue":
            if not arg and self.follow_ups:
                await self._manage_queue()
                return
            if not arg:
                route = self._route(pane)
                arg = await self.dialog(Ask(
                    "Queue next", f"{label(pane)} · {len(pane.attachments)} attachments"
                ))
                if not arg:
                    return
                self._check_route(route, route.turn)
            if arg:
                self.queue_next(pane, arg, pane.attachments)
                pane.attachments.clear()
                pane.attachment_versions.clear()
                pane.change()
        else:
            if pane.attachments:
                raise CodexError("Assign and broadcast share text only. Remove the attachments first.")
            return await self._send_selected(action, arg)
