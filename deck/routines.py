"""Reusable draft instructions and reviewed changes to native Codex thread goals."""

import re

from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Label, Static, TextArea

from .library import home_dir, read_file, write_file
from .model import compact, safe
from .rpc import CodexError
from .views import Ask, Choose, Dialog

ROUTINE_COMMANDS = {"workflow", "role", "goal"}
TEMPLATES = "workflows.json"
WORKFLOWS = {
    "review": (
        "Review the current changes",
        "/team 3 Review the current changes without editing files.\n"
        "1. Establish the base revision, changed files and expected behavior.\n"
        "2. Check correctness, accessibility and regression coverage independently.\n"
        "3. Reproduce high-impact findings. Report severity, file and line, evidence and a fix."
    ),
    "mobile-bug": (
        "Reproduce and resolve a mobile bug",
        "Investigate the reported mobile bug on the affected platform.\n"
        "1. Reproduce the exact steps and collect relevant logs without credentials.\n"
        "2. Trace the cause. Add a failing regression check before changing the code.\n"
        "3. Apply the smallest fix, then repeat the same steps and related checks.\n"
        "4. Separate simulator, physical device and unverified results. Do not publish."
    ),
    "release": (
        "Check release readiness",
        "/team 3 Assess release readiness without publishing or deploying.\n"
        "1. Identify the target version, source revision and release criteria.\n"
        "2. Independently check package contents, test evidence and rollout risks.\n"
        "3. Reconcile findings against the same revision. List blockers, supporting evidence "
        "and the next safe action. Distinguish local checks from provider and device results."
    ),
    "morning": (
        "Prepare a morning briefing",
        "Prepare a read-only morning briefing for this project.\n"
        "1. Inspect the latest checkpoint, open changes and available build results.\n"
        "2. Separate finished work from blockers, stale evidence and pending decisions.\n"
        "3. Recommend three actions in dependency order. Include source links and gaps."
    ),
}
ROLES = {
    "qa": "Act as a QA engineer. Reproduce the issue, isolate the failing step and verify the fix on the same path.",
    "designer": "Act as a product designer. Check layout, interaction, accessibility and small-screen behavior.",
    "architect": "Act as a software architect. Map dependencies and contracts. Explain migration and rollback risks.",
    "frontend": "Act as a frontend engineer. Cover loading, empty, error and success states, including keyboard access.",
    "backend": "Act as a backend engineer. Check validation, data integrity, concurrency and failure handling.",
    "reviewer": "Act as an independent reviewer. Prioritize reproducible regressions and cite file locations.",
    "devops": "Act as a release engineer. Assess configuration, deployment evidence and rollback options without deploying.",
    "researcher": "Act as a researcher. Use primary sources, cite dates and distinguish evidence from assumptions.",
}


def checked_text(value, limit):
    text = value.strip()
    if not text or len(text) > limit or safe(text) != text:
        raise CodexError(f"Use between 1 and {limit:,} characters of plain text.")
    # Reject common pasted credentials. Never automatically save a conversation or draft.
    if re.search(
        r"(?i)-----BEGIN [\w ]*PRIVATE KEY-----|\bBearer\s+\S{8,}|\b(?:sk-|ghp_|github_pat_)\S{12,}"
        r"|\b(?:api[_-]?key|access[_-]?token|secret|password)\s*[:=]\s*\S+"
        r"|\b(?:akia|asia)[a-z0-9]{16}\b|https?://[^/\s]+:[^/\s]+@",
        text,
    ):
        raise CodexError("Remove credentials before saving. Use a reference to a configured secret.")
    return text


def checked_prompt(value):
    text = checked_text(value, 16000)
    if text.startswith("/") and not text.startswith("/team "):
        raise CodexError("Write a prompt or begin with /team followed by a task.")
    return text


def templates():
    rows = read_file(TEMPLATES, None)
    if rows is None and not (home_dir() / TEMPLATES).exists():
        return {}
    if not isinstance(rows, dict) or not all(isinstance(v, str) for v in rows.values()):
        raise CodexError("Cannot read workflows.json. The file was left unchanged.")
    return rows


class TemplateEditor(Dialog):
    BINDINGS = [Binding("ctrl+s", "save", priority=True)]

    def __init__(self, name, initial):
        super().__init__()
        self.name_label, self.initial = name, initial

    def compose(self):
        with Vertical(classes="dialog library"):
            yield Label("Workflow  ·  " + self.name_label, classes="dialog-title", markup=False)
            yield Static("Saved locally as plain text. Leave credentials out. Ctrl+S saves.")
            yield TextArea(self.initial, soft_wrap=True, tab_behavior="focus")
            with Horizontal(classes="buttons"):
                yield Button("Save locally", id="save-template", variant="primary")
                yield Button("Cancel", id="cancel-template")

    def on_mount(self):
        self.query_one(TextArea).focus()

    @on(Button.Pressed, "#save-template")
    def action_save(self):
        try:
            text = checked_prompt(self.query_one(TextArea).text)
        except CodexError as error:
            self.notify(str(error), severity="warning")
            return
        self.dismiss(text)

    @on(Button.Pressed, "#cancel-template")
    def cancel(self):
        self.dismiss(None)


class RoutinesMixin:
    async def routine_menu(self, action, pane, arg=""):
        if action == "goal":
            await self._thread_goal(pane, arg)
            return
        if action == "role":
            name = arg.strip().casefold() or await self.dialog(Choose(
                "Add role instructions to draft",
                [(key, key.upper() if key == "qa" else key.title()) for key in ROLES],
            ))
            if not name:
                return
            if name not in ROLES:
                raise CodexError("Use /role to see available specialists.")
            text = ROLES[name]
        else:
            text = await self._workflow_prompt(arg)
            if not text:
                return
        if not self.engine.alive(pane) or pane.pending or pane.slot in self.sending:
            raise CodexError("The conversation changed. Select the pane and try again.")
        if pane.reference:
            raise CodexError("This is a read-only copy. Choose a local conversation first.")
        editor = self.panels[pane.slot].editor
        if pane.draft != editor.text:
            raise CodexError("The draft changed. Review the pane and try again.")
        if (pane.slot or editor.text) and text.startswith("/team "):
            # Team dispatch is only valid at the start of a lead message.
            text = re.sub(r"^/team +(?:[0-9]+ +)?", "", text)
        editor.insert(("\n\n" if editor.text else "") + text,
                      location=editor.document.end, maintain_selection_offset=False)
        pane.draft = editor.text
        self.notice("Added to your draft. Edit it before sending.")

    async def _workflow_prompt(self, arg):
        rows = templates()
        name = arg.strip().casefold()
        if not name or name == "list":
            options = [(k, f"{k}  ·  {title}") for k, (title, _) in WORKFLOWS.items()]
            options.extend((k, "My workflow  ·  " + safe(k)) for k in sorted(rows))
            options.append(("save", "Create a multiline template…"))
            if rows:
                options.extend([("edit", "Edit saved template…"), ("delete", "Delete saved template…")])
            name = await self.dialog(Choose("Add workflow to draft", options))
        if not name:
            return
        if name in WORKFLOWS:
            return WORKFLOWS[name][1]
        if name in rows:
            return checked_prompt(rows[name])
        verb, _, key = name.partition(" ")
        if verb not in {"save", "edit", "delete"}:
            raise CodexError("Use /workflow to choose a workflow or create a template.")
        if not key:
            if verb == "save":
                key = await self.dialog(Ask("Workflow name", "Choose a short name for this local template."))
            elif rows:
                key = await self.dialog(Choose("Saved workflows", [(k, safe(k)) for k in sorted(rows)]))
            else:
                raise CodexError("Create a template first with /workflow save followed by a name.")
        if not key:
            return
        key = checked_text(key.casefold(), 60)
        if (key != compact(key) or key in WORKFLOWS or key.partition(" ")[0] in
                {"save", "edit", "delete", "list"}):
            raise CodexError("Choose a different workflow name.")
        if verb != "save" and key not in rows:
            raise CodexError("No saved template with that name. Use /workflow to list them.")
        if verb == "delete":
            if not await self.dialog(Ask(
                "Delete template?", key, choices=[(True, "Delete"), (False, "Cancel")]
            )):
                return
            updated = {k: v for k, v in rows.items() if k != key}
        else:
            result = await self.dialog(TemplateEditor(key, rows.get(key, "")))
            if result is None:
                return
            updated = {**rows, key: checked_prompt(result)}
        if templates() != rows:
            raise CodexError("The saved templates changed. Reopen /workflow.")
        write_file(TEMPLATES, updated)
        self.notice(("Deleted " if verb == "delete" else "Saved ") + key)

    async def _thread_goal(self, pane, arg):
        engine, thread = self.engine, pane.thread

        def guard(edit=False):
            if (not engine.online or not thread or not engine.alive(pane) or pane.thread != thread
                    or pane.reference or pane.child):
                raise CodexError("Choose a connected local thread to view its goal.")
            if edit and (not pane.owned or pane.busy or pane.external_busy
                         or engine.access_mode(pane) == "read-only" or pane.slot in self.sending
                         or any(item.route.owner is pane for item in self.follow_ups)):
                raise CodexError("Change goals in an idle Deck-owned chat with no queued work.")

        async def request(method, **params):
            guard(method == "set")
            try:
                result = await engine.server.call(
                    "thread/goal/" + method, {"threadId": thread, **params}, timeout=15
                )
            except CodexError as exc:
                if method == "set":
                    raise CodexError("Goal change unconfirmed. Check /goal before retrying.") from exc
                raise CodexError("Goals unavailable for this thread or Codex runtime.") from exc
            guard()
            goal = result.get("goal")
            if goal is not None and (not isinstance(goal, dict) or goal.get("threadId") != thread):
                raise CodexError("Codex returned a different goal. Check the thread.")
            return goal

        current = await request("get")
        verb, _, objective = arg.strip().partition(" ")
        if verb in ("", "get"):
            summary = "This thread has no saved goal."
            if current:
                summary = (
                    f"{safe(current.get('objective'))}\n\n{safe(current.get('status'))}  ·  "
                    f"{current.get('tokensUsed', 0)} tokens used  ·  "
                    f"Budget {current.get('tokenBudget') or 'unset'}"
                )
            buttons = [("set", "Set goal")]
            if current and current.get("status") in {"paused", "active"}:
                buttons.append(("pause", "Pause") if current["status"] == "active" else ("resume", "Resume"))
            if verb == "get" or not pane.owned or engine.access_mode(pane) == "read-only" or pane.busy:
                buttons = []
            verb = await self.dialog(Ask("Thread goal", summary, choices=buttons + [(None, "Close")]))
            if not verb:
                return
        guard(True)
        change = {"origin": "user"}
        if verb == "set":
            budget = ""
            if not objective:
                objective = await self.dialog(Ask("Set goal", "Objective for this thread"))
                if not objective:
                    return
                budget = await self.dialog(Ask("Token budget", "Optional positive token limit. Leave blank to keep the current setting."))
                if budget is None:
                    return
            elif objective.partition(" ")[0] == "--budget":
                _, _, rest = objective.partition(" ")
                budget, _, objective = rest.partition(" ")
                if not budget:
                    raise CodexError("Use /goal set --budget 50000 followed by an objective.")
            if budget:
                if not re.fullmatch(r"[1-9][0-9]{0,17}", budget):
                    raise CodexError("Enter a positive whole number of tokens.")
                change["tokenBudget"] = int(budget)
            change.update(objective=checked_text(objective, 4000), status="paused")
        elif verb in {"resume", "pause"} and current and not objective:
            change["status"] = "active" if verb == "resume" else "paused"
        else:
            raise CodexError("Use /goal, /goal set [--budget N] objective, /goal pause or /goal resume.")
        title = change.get("objective") or (current or {}).get("objective")
        limit = change.get("tokenBudget", (current or {}).get("tokenBudget"))
        note = "Codex may continue work and use tokens." if change["status"] == "active" else "The goal will be paused."
        if not await self.dialog(Ask(
            "Change this thread’s goal?",
            f"{safe(pane.name or pane.folder)} · {safe(thread[-8:])}\n{safe(title)}\n\nBudget {limit or 'unset'} · {note}",
            choices=[(True, "Apply"), (False, "Cancel")],
        )):
            return
        guard(True)
        if await request("get") != current:
            raise CodexError("The goal changed. Review it with /goal.")
        goal = await request("set", **change)
        if (not goal or goal.get("status") != change["status"] or goal.get("objective") != title
                or ("tokenBudget" in change and goal.get("tokenBudget") != limit)):
            raise CodexError("Codex did not confirm the requested settings. Check /goal.")
        self.notice("Thread goal updated · " + goal["status"])
