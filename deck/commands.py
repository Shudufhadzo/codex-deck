"""A single keyboard-first picker for actions, agents, results and native tools."""

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from .model import compact, normalize_item, safe
from .rpc import CodexError
from .views import Ask, Dialog


ACTIONS = {
    "inbox": "Answer questions and review permissions",
    "login": "Sign in with ChatGPT",
    "attach": "Attach an image, audio clip or local path",
    "paste-image": "Paste screenshot from clipboard",
    "gallery": "View, compare and select images",
    "viewer": "Annotate the latest image in a local browser",
    "attachments": "Review or remove attachments",
    "queue": "Queue a follow-up or edit pending work",
    "assign": "Send to a specific agent",
    "broadcast": "Review and send to selected agents",
    "agents": "Jump to a project or agent",
    "workflow": "Use a reusable task or prompt template",
    "role": "Add a specialist role to the draft",
    "goal": "Review a thread goal and budget",
    "workspace": "Save or restore a workspace",
    "brief": "See what each agent is doing",
    "tools": "Inspect connected MCP servers and tools",
    "skills": "Add an available skill to your draft",
    "results": "Review outputs from all panes",
    "diff": "Inspect reported file changes",
    "search": "Search open transcripts",
    "pin": "Pin or unpin this pane near the front",
    "hold": "Pause or resume automatic scrolling",
    "usage": "Check account usage limits",
    "name": "Name this agent",
    "sessions": "Browse saved conversations",
    "new": "Create a new chat",
    "folder": "Choose a project",
    "layout": "Change pane layout",
    "mode": "Auto, solo or live",
    "commands": "Change command output detail",
    "model": "Change model and reasoning",
    "access": "Review project permissions",
    "expand": "Expand or restore this pane",
    "open": "Open the source conversation",
    "more": "Load earlier turns",
    "details": "Toggle token details",
    "update": "Check for updates",
    "help": "Show shortcuts",
}
EXTRA_COMMANDS = {
    "palette", "tools", "skills", "agents", "brief", "results", "search", "diff", "hold", "pin", "usage",
}


class Picker(Dialog):
    BINDINGS = [
        Binding("up", "step(-1)", priority=True),
        Binding("down", "step(1)", priority=True),
        Binding("enter", "accept", priority=True),
    ]
    DEFAULT_CSS = """
    Picker .dialog { width: 88; max-width: 96%; height: 28; max-height: 96%; padding: 0 1; }
    Picker OptionList { height: 1fr; }
    """

    def __init__(self, title, choices, query=""):
        super().__init__()
        self.heading = title
        self.rows = list(choices)
        self.matches = []
        self.initial = query

    def compose(self):
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="dialog-title", markup=False)
            yield Input(self.initial, placeholder="Type to filter…", id="filter")
            yield OptionList(id="matches")
            yield Static("↑ ↓  Select     Enter  Open     Esc  Close", classes="hints")

    def on_mount(self):
        self.filter_rows(self.initial)
        self.query_one(Input).focus()

    def filter_rows(self, term):
        parts = term.casefold().strip().split()
        self.matches = [(key, label) for key, label in self.rows if all(p in label.casefold() for p in parts)]
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options(Option(Text(safe(label))) for _, label in self.matches[:200])
        options.highlighted = 0 if self.matches else None
        self.query_one(".hints", Static).update(
            f"{min(200, len(self.matches))} of {len(self.matches)}   ↑ ↓ Select   Enter Open   Esc Close"
            if self.matches else "No matches   ·   Esc Close"
        )

    @on(Input.Changed)
    def filtered(self, event):
        self.filter_rows(event.value)

    def action_step(self, delta):
        options = self.query_one(OptionList)
        if self.matches:
            options.highlighted = ((options.highlighted or 0) + delta) % min(len(self.matches), 200)

    def action_accept(self):
        index = self.query_one(OptionList).highlighted
        if index is not None and index < len(self.matches):
            self.dismiss(self.matches[index][0])

    @on(OptionList.OptionSelected)
    def select(self, event):
        if event.option_index < len(self.matches):
            self.dismiss(self.matches[event.option_index][0])


def public_result(item):
    """Exclude arbitrary metadata, private reasoning and binary tool payloads."""
    label, value = normalize_item(item, "full")
    if item.get("type") == "turnDiff":
        return "Diff", safe(item.get("diff"))[:16000]
    if item.get("type") == "fileChange":
        value = "\n".join(
            f"{c.get('path', '')}\n{c.get('diff', '')}" for c in item.get("changes", [])
        )
    if item.get("type") == "mcpToolCall":
        result = item.get("result")
        if isinstance(result, dict):
            value += "".join(
                "\n" + str(p.get("text", ""))[:12000] for p in (result.get("content") or [])[:12]
                if isinstance(p, dict) and p.get("type") == "text"
            )
    return label, safe(value)[:16000]


def agent_name(pane):
    return compact(safe(pane.name or pane.project_name or pane.folder), 45)


class CommandsMixin:
    async def extra_menu(self, action, pane, arg):
        board = self.engine.board
        if action == "palette":
            command = await self.dialog(Picker("Commands", [
                (key, f"/{key:<14}  {title}") for key, title in ACTIONS.items()
            ], arg))
            if command and self.engine.alive(pane):
                await self.perform_menu(command, pane.slot)
        elif action in ("agents", "brief"):
            choices = []
            for n, slot in enumerate(board.display_order(), 1):
                other = board.panes[slot]
                description = f"{n:>2}  {agent_name(other)}   ·   {other.display_status}"
                if action == "brief":
                    latest = next((normalize_item(x, "full")[1] for x in reversed(other.items.values())
                                   if x.get("type") == "agentMessage" and x.get("text")), "")
                    description += "   " + compact(safe(latest), 140)
                choices.append((other, description))
            target = await self.dialog(Picker("Jump to conversation", choices, arg))
            if target and self.engine.alive(target):
                self.action_pane(target.slot)
        elif action == "hold":
            pane.held = not pane.held
            viewport = self.panels[pane.slot].viewport
            if pane.held:
                viewport.release_anchor()
            else:
                viewport.anchor()
                viewport.scroll_end(animate=False, x_axis=False)
            pane.change()
        elif action == "pin":
            if pane.slot == 0:
                self.notice("The lead is always first.")
            else:
                pane.pinned = not pane.pinned
                pane.change()
        elif action in {"search", "results", "diff"}:
            await self.result_picker(action, pane, arg)
        elif action == "skills":
            response = await self.engine.server.call("skills/list", {"cwds": [pane.cwd]}, timeout=15)
            choices = []
            for row in response.get("data", []):
                for skill in row.get("skills", []):
                    if skill.get("enabled", True) and skill.get("path") and skill.get("name"):
                        desc = skill.get("shortDescription") or skill.get("description") or ""
                        choices.append((skill, f"{skill['name']}   ·   {compact(safe(desc), 95)}"))
            if not choices:
                raise CodexError("No enabled skills were reported for this project.")
            skill = await self.dialog(Picker("Add a skill to this draft", choices, arg))
            if skill:
                self.add_parts(pane, [{"type": "skill", "name": skill["name"], "path": skill["path"]}])
        elif action == "tools":
            await self.choose_tool(pane, arg)
        elif action == "usage":
            response = await self.engine.server.call("account/rateLimits/read", {}, timeout=15)
            report = response.get("rateLimits") or {}
            lines = []
            for kind in ("primary", "secondary"):
                window = report.get(kind) or {}
                if window.get("usedPercent") is not None:
                    duration = window.get("windowDurationMins")
                    label = f"{duration} min" if duration else kind.title()
                    lines.append(f"{label}   ·   {window['usedPercent']}% used")
            await self.dialog(Ask("Account limits", "\n".join(lines) or "No usage window reported.",
                                  choices=[(True, "Close")]))

    async def choose_tool(self, pane, arg):
        options, seen = [], set()
        params = {"limit": 50}
        if pane.thread and not pane.reference:
            params["threadId"] = pane.thread
        while True:
            response = await self.engine.server.call("mcpServerStatus/list", params.copy(), timeout=20)
            for server in response.get("data", []):
                name = server.get("name", "")
                auth = server.get("authStatus") or "unknown"
                tools = server.get("tools") or {}
                if not tools:
                    options.append(((name, "", {}), f"{name}  ·  {auth}  ·  No tools reported"))
                for key, spec in tools.items():
                    options.append(((name, key, spec), f"{name}  /  {key}   ·   {auth}"))
            cursor = response.get("nextCursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
            params["cursor"] = cursor
        if not options:
            raise CodexError("No MCP tools reported by this Codex runtime.")
        selection = await self.dialog(Picker("MCP tools and authentication", options, arg))
        if selection and self.engine.alive(pane):
            name, key, spec = selection
            if not key:
                self.notice("No callable tools for this server.")
                return
            if await self.dialog(Ask(
                f"{safe(name)} / {safe(key)}", safe(spec.get("description") or "No description.")[:2000],
                choices=[(True, "Add to draft"), (False, "Close")],
            )):
                self.add_parts(pane, [{"type": "text", "text": f"Use the available tool {name}/{key}.",
                                       "text_elements": []}])

    async def result_picker(self, action, pane, arg):
        rows = []
        for slot in self.engine.board.display_order():
            source = self.engine.board.panes[slot]
            for item in reversed(source.items.values()):
                kind = item.get("type")
                if action == "diff" and kind not in {"fileChange", "turnDiff"}:
                    continue
                if action == "results" and kind not in {
                    "agentMessage", "commandExecution", "fileChange", "turnDiff", "error", "mcpToolCall", "dynamicToolCall",
                }:
                    continue
                label, text = public_result(item)
                if text:
                    title = f"{agent_name(source)}  ·  {label}"
                    if arg and arg.casefold() not in (title + " " + text).casefold():
                        continue
                    rows.append(((title, text), title + "   " + compact(text, 240)))
        if not rows:
            raise CodexError("No matching items in the loaded transcripts.")
        choice = await self.dialog(Picker(f"{action.title()}  ·  Open panes", rows))
        if choice:
            title, text = choice
            result = await self.dialog(Ask(title, text, choices=[
                ("add", "Attach to draft"), ("copy", "Copy"), (None, "Close")
            ]))
            if result == "add":
                self.add_parts(pane, [{"type": "text", "text": f"Reference material only ({title}):\n{text}",
                                       "text_elements": []}])
            elif result == "copy":
                self.copy_to_clipboard(text)
