"""Views for the adaptive grid of independently focused terminal panes."""

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .library import chat_rows, cloud_session, dated, web_projects
from .gallery import InlinePicture
from .formatting import format_message
from .model import compact, effort_label, normalize_item, safe, title_of
from .rpc import cloud_tasks

INK = "#060817"
TEAL = "#32ffcb"
BLUE = "#46e6ff"
MUTED = "#a3b2d3"
WHITE = "#edf1ff"
GOLD = "#ffd46a"
RED = "#ff668e"
PURPLE = "#bb91ff"
PINK = "#ff72e4"
LIME = "#b8ff52"
BADGES = (TEAL, BLUE, PINK, PURPLE, GOLD, LIME)
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
COLORS = {
    "You": BLUE,
    "Question": GOLD,
    "Codex": TEAL,
    "ChatGPT": TEAL,
    "Team": PINK,
    "Plan": PURPLE,
    "Summary": PURPLE,
    "Failed": RED,
    "Error": RED,
    "Files": GOLD,
    "Assignment": GOLD,
    "Run": LIME,
    "Tool": BLUE,
    "Search": BLUE,
    "Deck": PURPLE,
}


def status_color(pane):
    if pane.display_status in {"Failed", "Offline", "Stopped", "Interrupted"}:
        return RED
    if pane.display_status in {"Needs input", "Retrying", "Starting", "Loading"}:
        return GOLD
    if pane.display_status in {"Thinking", "Planning"}:
        return PINK
    if pane.display_status in {"Done", "Completed"}:
        return LIME
    return BLUE if pane.display_status == "Following" else TEAL if pane.active else MUTED


def transcript(pane, display, mode):
    text = Text(no_wrap=False, overflow="fold")
    visible = []
    budget = 55000
    for item in reversed(pane.items.values()):
        label, value = normalize_item(item, display)
        value = safe(value).strip()
        if not value:
            continue
        visible.append((label, value[-16000:]))
        budget -= min(len(value), 16000)
        if budget <= 0 or len(visible) >= 380:
            break
    for label, value in reversed(visible):
        command = label in {"Tool", "Run", "Search", "Files", "Team"}
        if text:
            text.append("\n" if command else "\n\n")
        text.append(label + "  ", style="bold " + COLORS.get(label, MUTED))
        if label == "Codex":
            text.append_text(format_message(value))
        else:
            text.append(value, style="#d4bdff" if label == "Summary" else MUTED if command else WHITE)
    if not text:
        if pane.thread:
            text.append(
                "Waiting for activity…" if pane.child else "No saved messages yet.", style=MUTED
            )
        elif pane.slot == 0 and mode == "auto":
            text.append("Lead a task", style=f"bold {WHITE}")
            text.append(
                "\nCodex can assign parallel work. Try /team 5 followed by a task for five helpers.",
                style=MUTED,
            )
        elif mode == "live":
            text.append("Following local activity", style="bold " + WHITE)
            text.append("\nActive sessions appear here as they start.", style=MUTED)
        else:
            text.append("Available", style="bold " + WHITE)
            text.append("\nStart a separate chat or choose a session with F2.", style=MUTED)
    return text


def token_count(value):
    return f"{value:,}" if value is not None else "—"


def aligned(label, number, width, color=WHITE):
    """Keep the numeric column aligned even with wide or Unicode pane names."""
    value = token_count(number)
    line = Text(safe(label), style=MUTED, no_wrap=True)
    line.truncate(max(1, width - len(value) - 1), overflow="ellipsis", pad=True)
    line.append(" " + value, style=color)
    return line


class Details(Vertical):
    """The right column always follows the selected editor, including in zoom."""

    def __init__(self):
        super().__init__(id="details")
        self.summary = Static(id="usage-summary", markup=False)
        self.agents = OptionList(id="usage-list")
        self.breakdown = Static(id="usage-breakdown", markup=False)
        self.signature = None

    def compose(self):
        yield self.summary
        yield self.agents
        yield self.breakdown

    @on(OptionList.OptionSelected, "#usage-list")
    def focus_editor(self, event):
        event.stop()
        if event.option_id:
            self.app.action_pane(int(event.option_id))

    def refresh_usage(self, board, order, selected, model, shape):
        panes = [board.panes[slot] for slot in order]
        selected = order.index(selected)
        width = self.size.width
        if width < 12:
            return
        key = (
            width,
            self.size.height,
            selected,
            model,
            board.mode,
            shape,
            tuple(
                (
                    p.slot,
                    p.thread,
                    p.name,
                    p.reference,
                    p.display_status,
                    p.child,
                    p.model,
                    p.effort,
                    p.usage,
                    p.usage_live,
                    p.busy,
                )
                for p in panes
            ),
        )
        if key == self.signature:
            return
        self.signature = key
        ready = [p.usage for p in panes if p.usage is not None]
        total = sum(usage.total for usage in ready) if ready else None
        label = "Split" if shape[0] == 1 and shape[1] > 1 else f"{shape[0]}×{shape[1]}"
        heading = Text("DETAILS", style="bold " + TEAL)
        heading.append(label.rjust(max(4, width - 7)), style=BLUE)
        heading.append("\n")
        heading.append_text(
            aligned(
                "Reported total" if width >= 26 else "Grid total", total, width, "bold " + WHITE
            )
        )
        heading.append("\n")
        heading.append("Agent".ljust(max(6, width - 6)) + "Tokens", style=MUTED)
        self.summary.update(heading)
        tall = self.size.height >= len(panes) * 2 + 16
        options = []
        for index, p in enumerate(panes):
            dot = status_color(p)
            title = (
                ("Lead" if p.slot == 0 and board.mode == "auto" else "Codex")
                if not p.child
                else "Helper"
            )
            name = p.name if p.name and (p.slot or p.reference or board.mode != "auto") else title
            line = Text("● ", style=dot, no_wrap=True)
            line.append_text(
                aligned(
                    f"{index + 1} {name}",
                    p.usage.total if p.usage else None,
                    width - 3,
                    LIME if index == selected else WHITE,
                )
            )
            if tall:
                line.append("\n  " + safe(compact(p.display_status, width - 4)), style=MUTED)
            options.append(Option(line, id=str(p.slot)))
        before = self.agents.highlighted
        scroll = self.agents.scroll_y
        self.agents.set_options(options)
        self.agents.highlighted = selected
        if before == selected:
            self.agents.scroll_to(y=scroll, animate=False)
        else:
            self.agents.scroll_to_highlight()
        pane = panes[selected]
        usage = pane.usage
        details = Text(
            f"Codex {selected + 1}  ", style="bold " + TEAL, no_wrap=True, overflow="ellipsis"
        )
        details.append(safe(pane.display_status), style=status_color(pane))
        details.append("\n")
        if pane.reference:
            details.append(safe(pane.origin), style=BLUE)
        else:
            details.append(f"{safe(pane.model or model)} · {effort_label(pane.effort)}", style=BLUE)
        details.append("\n")
        for name, attr in (
            ("Total", "total"),
            ("Input", "inputs"),
            ("  Cached", "cached"),
            ("Output", "outputs"),
            ("  Reasoning", "reasoning"),
            ("Last call", "last"),
            ("Context cap", "window"),
        ):
            color = {"total": LIME, "inputs": BLUE, "outputs": TEAL, "reasoning": PINK}.get(
                attr, WHITE
            )
            details.append_text(aligned(name, getattr(usage, attr, None), width, color))
            details.append("\n")
        note = (
            ("Live usage" if pane.usage_live else "Saved usage")
            if usage
            else ("No token data" if pane.reference else "Awaiting usage")
        )
        details.append(note, style=MUTED)
        self.breakdown.update(details)


class Composer(TextArea):
    class Submit(Message):
        def __init__(self, slot, value):
            super().__init__()
            self.slot, self.value = slot, value

    def __init__(self, slot):
        self.slot = slot
        super().__init__(
            id=f"draft-{slot}",
            soft_wrap=True,
            compact=True,
            highlight_cursor_line=False,
            placeholder="Ask Codex…",
            tab_behavior="focus",
        )

    def on_key(self, event: events.Key):
        if event.key in {"enter", "shift+enter", "ctrl+j", "alt+enter"}:
            event.prevent_default()
            event.stop()
            if event.key == "enter":
                if self.text.strip():
                    self.post_message(self.Submit(self.slot, self.text))
            else:
                self.insert("\n")


class Panel(Vertical):
    def __init__(self, slot):
        self.slot = slot
        self.last_signature = self.last_heading = None
        self.state = None
        self.header_line = Static(id=f"heading-{slot}", classes="heading")
        self.expand_button = Static(" Expand ", id=f"expand-{slot}", classes="expand")
        self.expand_button.tooltip = "Expand or restore this chat (Ctrl+E)"
        self.question = Static(id=f"question-{slot}", classes="question", markup=False)
        self.question.display = False
        self.dragging = False
        self.feed = Static(classes="feed", markup=False)
        self.viewport = VerticalScroll(self.feed, classes="viewport", can_focus=False)
        self.picture = InlinePicture(slot)
        self.editor = Composer(slot)
        self.meta = Static(classes="meta", markup=False)
        super().__init__(id=f"panel-{slot}", classes="panel")

    def compose(self):
        with Horizontal(classes="heading-row"):
            yield self.header_line
            yield self.expand_button
        yield self.viewport
        yield self.picture
        yield self.question
        yield self.meta
        yield self.editor

    def on_mouse_down(self, event):
        if (
            self.has_class("expanded")
            and event.button == 1
            and event.screen_x == self.region.right - 1
        ):
            self.dragging = True
            self.capture_mouse()
            event.stop()

    def on_mouse_move(self, event):
        if self.dragging:
            self.app.resize_split(event.screen_x)
            event.stop()

    def on_mouse_up(self, event):
        if self.dragging:
            self.dragging = False
            self.release_mouse()
            self.app.resize_split(event.screen_x)
            try:
                self.app.save_view()
            except OSError:
                self.app.notice("Could not save the split for next time.")
            event.stop()

    def on_click(self, event):
        if event.widget is self.meta and self.meta.has_class("select-project"):
            event.stop()
            self.app.action_pane(self.slot)
            self.app.action_menu("folder")
        elif event.widget in (self.header_line, self.expand_button, self.question):
            event.stop()
            self.app.action_pane(self.slot)
            self.app.action_menu("answer" if event.widget is self.question else "expand")
        elif not isinstance(event.widget, Composer):
            self.screen.set_focus(self.editor, scroll_visible=False)

    def on_mount(self):
        self.viewport.anchor()

    def render_heading(self, pane, mode, number):
        active = pane.active and pane.display_status != "Needs input"
        icon = (
            SPINNER[int(time.monotonic() * 8) % len(SPINNER)]
            if active
            else ("✓" if pane.display_status in {"Done", "Completed"} else "●")
        )
        width = self.header_line.size.width
        key = (pane.name, pane.project_name, pane.display_status, pane.child, pane.folder, mode, number, width, icon)
        if self.last_heading == key:
            return
        self.last_heading = key
        self.set_class(active, "busy")
        name = pane.name or pane.project_name or ("Lead" if mode == "auto" and self.slot == 0 else pane.folder)
        if pane.child and width >= 46:
            name = "Helper · " + name
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(f" Codex {number} ", style=f"bold {INK} on {BADGES[self.slot % len(BADGES)]}")
        room = width - title.cell_len
        status = (
            icon + " " + safe(pane.display_status)
            if room >= len(pane.display_status) + 3
            else icon
        )
        gap = room - len(status)
        if gap > 4:
            label = Text(safe(compact(name, 80)), style="bold " + WHITE)
            label.truncate(gap - 3, overflow="ellipsis", pad=True)
            title.append("  ")
            title.append_text(label)
            title.append(" ")
        else:
            title.append(" " * max(0, gap))
        title.append(status, style="bold " + status_color(pane))
        self.header_line.update(title)

    def render_pane(self, pane, display, mode, default_model, number):
        self.render_heading(pane, mode, number)
        self.picture.show_picture(pane.picture)
        signature = (id(pane), pane.revision, display, mode, default_model, self.size)
        if self.last_signature == signature:
            return
        self.last_signature = signature
        switched = pane is not self.state
        self.state = pane
        self.question.display = bool(pane.questions)
        if pane.questions:
            first = next(iter(pane.questions.values()))
            count = f" ({len(pane.questions)})" if len(pane.questions) > 1 else ""
            line = Text(f" ? Ctrl+R{count}  {compact(first.title, 300)}", no_wrap=True)
            line.truncate(max(1, self.size.width), overflow="ellipsis")
            self.question.update(line)
            self.question.tooltip = Text(first.render())
        content = transcript(pane, display, mode)
        if switched or self.feed.content != content:
            self.feed.update(content)
            # Reattach on new text even after Page Up. Textual measures wrapped
            # lines on the next refresh, then keeps the bottom pinned on reflow.
            if not pane.held:
                self.viewport.scroll_end(animate=False, x_axis=False)
        if pane.reference:
            info = f"{pane.origin}   ·   /open original   ·   /fork request"
            placeholder = "Open with /open or continue with /fork…"
        else:
            model = pane.model or default_model
            owner = "via lead" if pane.child else pane.origin
            info = "  ·  ".join(
                filter(
                    None, [model, effort_label(pane.effort) if model else "", pane.project_name or pane.folder, owner]
                )
            )
            placeholder = (
                "Send a follow-up via the lead…"
                if pane.child
                else "Steer this turn…"
                if pane.turn
                else "Follow live · /fork to branch…"
                if pane.external_busy
                else "Ask Codex…"
                if not pane.thread
                else "Continue this chat…"
            )
        fresh = not (pane.thread or pane.reference or pane.pending)
        self.meta.set_class(fresh, "select-project")
        if fresh:
            label = pane.project_name or pane.folder
            info = f"F3  {label}  ·  {model}  ·  {effort_label(pane.effort)}"
            if not pane.project_chosen:
                info = f"F3  Choose project  ·  {label}  ·  {model}"
        if pane.attachments:
            info = f"+{len(pane.attachments)} attached  ·  " + info
        if pane.held:
            info = "Scroll paused  ·  /hold   " + info
        if pane.pinned:
            info = "Pinned   " + info
        self.meta.update(Text(safe(info), style=BLUE if fresh else "#9ab4e8", no_wrap=True, overflow="ellipsis"))
        self.meta.tooltip = pane.cwd
        self.editor.placeholder = placeholder
        if switched and self.editor.text != pane.draft:
            self.editor.load_text(pane.draft)


class Dialog(ModalScreen):
    BINDINGS = [("escape", "cancel", "Cancel")]

    def action_cancel(self):
        self.dismiss(None)


class Choose(Dialog):
    def __init__(self, heading, options, active=0):
        self.heading, self.options, self.active = heading, options, active
        super().__init__()

    def compose(self):
        with Vertical(classes="dialog choice"):
            with VerticalScroll(classes="choice-prompt", can_focus=False):
                yield Label(self.heading, classes="dialog-title", markup=False)
            yield OptionList(*(Option(Text(str(text))) for _, text in self.options), id="choices")
            yield Static("↑ ↓  Select     Enter  Apply     Esc  Close", classes="hints")

    def on_mount(self):
        options = self.query_one("#choices", OptionList)
        options.highlighted = self.active
        options.focus()

    @on(OptionList.OptionSelected)
    def select(self, event):
        self.dismiss(self.options[event.option_index][0])


class ModelPicker(Dialog):
    """Stage both controls locally. One confirmation updates the originating pane."""

    BINDINGS = [
        Binding("left", "column('models')", priority=True),
        Binding("right", "column('levels')", priority=True),
        Binding("enter", "confirm", priority=True),
    ]

    def __init__(self, specs, model, effort, slot, focus_effort=False):
        super().__init__()
        self.specs = list(specs.values())
        self.spec = specs[model]
        self.slot = slot
        self.focus_effort = focus_effort
        self.models = OptionList(
            *(Option(Text(safe(s.label))) for s in self.specs), id="pair-models"
        )
        self.levels = OptionList(id="pair-levels")
        self.initial = effort

    def compose(self):
        with Vertical(classes="dialog model-picker"):
            yield Label(f"Codex {self.slot + 1}   /   Next turn", classes="dialog-title")
            with Horizontal(id="pair-lists"):
                with Vertical(id="model-column"):
                    yield Label("Model", classes="pair-label")
                    yield self.models
                with Vertical(id="level-column"):
                    yield Label("Reasoning", classes="pair-label")
                    yield self.levels
            yield Static("", id="pair-description", markup=False)
            with Horizontal(id="pair-actions"):
                yield Static("← →  Switch    ↑ ↓  Choose", id="pair-hint")
                yield Button("Cancel", id="pair-cancel")
                yield Button("Apply", id="pair-apply", variant="primary")

    def on_mount(self):
        self.models.highlighted = self.specs.index(self.spec)
        self.fill_levels(self.initial)
        self.action_column("levels" if self.focus_effort else "models")

    def action_column(self, name):
        self.set_focus(self.levels if name == "levels" else self.models)

    @property
    def effort(self):
        return list(self.spec.levels)[self.levels.highlighted or 0]

    def fill_levels(self, current):
        self.levels.clear_options()
        self.levels.add_options([Option(Text(effort_label(level))) for level in self.spec.levels])
        self.levels.highlighted = list(self.spec.levels).index(self.spec.resolve(current))
        self.describe()

    def describe(self):
        level = self.effort
        details = Text(f"{safe(self.spec.label)}  ·  {effort_label(level)}", style="bold " + TEAL)
        if self.spec.levels[level]:
            details.append("\n" + safe(self.spec.levels[level]), style=MUTED)
        self.query_one("#pair-description", Static).update(details)

    @on(OptionList.OptionHighlighted, "#pair-models")
    def change_model(self):
        spec = self.specs[self.models.highlighted or 0]
        if spec != self.spec:
            previous = self.effort
            self.spec = spec
            self.fill_levels(previous)

    @on(OptionList.OptionHighlighted, "#pair-levels")
    def change_effort(self):
        self.describe()

    def action_confirm(self):
        if self.focused is self.query_one("#pair-cancel"):
            self.dismiss(None)
            return
        self.change_model()
        self.dismiss((self.spec.name, self.effort))

    @on(Button.Pressed)
    def choose(self, event):
        if event.button.id == "pair-cancel":
            self.dismiss(None)
        else:
            self.action_confirm()


class Ask(Dialog):
    def __init__(self, label, prompt, value="", choices=None, password=False):
        self.heading, self.prompt, self.initial = label, prompt, value
        self.choices, self.password = choices, password
        super().__init__()

    def compose(self):
        with Vertical(classes="dialog ask"):
            yield Label(self.heading, classes="dialog-title", markup=False)
            with VerticalScroll(classes="notice-body"):
                yield Static(self.prompt, markup=False)
            if self.choices:
                with Horizontal(classes="buttons"):
                    for index, (_, title) in enumerate(self.choices):
                        yield Button(
                            title,
                            id=f"answer-{index}",
                            variant="primary" if index == 0 else "default",
                        )
            else:
                yield Input(value=self.initial, id="answer", password=self.password)
                yield Static("Enter  Confirm     Esc  Cancel", classes="hints")

    def on_mount(self):
        if self.choices:
            self.query(Button).last().focus()
        else:
            self.query_one(Input).focus()

    @on(Input.Submitted)
    def submit(self, event):
        self.dismiss(event.value)

    @on(Button.Pressed)
    def decide(self, event):
        self.dismiss(self.choices[int(event.button.id.split("-")[1])][0])


@dataclass(frozen=True)
class ProjectChoice:
    name: str
    path: str
    ident: str = ""
    url: str = ""


class ProjectPicker(Dialog):
    """Choose where a new thread belongs without touching the current conversation."""

    def __init__(self, engine, pane, sending=False, new=False):
        super().__init__()
        self.engine, self.pane = engine, pane
        self.sending = sending
        self.new = new
        self.web_only = False
        self.choices = []
        self.matches = []
        self.ready = False
        self.info = ""

    def compose(self):
        with Vertical(classes="dialog library project-picker"):
            title = "Choose project and send" if self.sending else "New chat   /   Choose project"
            yield Label(title, classes="dialog-title")
            yield Input(placeholder="Search projects or folders…", id="project-search")
            with Horizontal(classes="tabs project-sources"):
                yield Static("Loading projects…", id="project-info", markup=False)
                yield Button("ChatGPT links", id="web-filter", disabled=True)
            yield OptionList(id="projects")
            with Horizontal(classes="project-actions"):
                verb = "Send" if self.sending else "Select"
                yield Static(f"↓ Browse   Enter {verb}   Esc Back", classes="project-hint")
                if self.new:
                    yield Button("Clear pane", id="clear-pane")
                yield Button("Other folder…", id="other-folder")

    def on_resize(self, event: events.Resize):
        self.set_class(event.size.height < 26, "compact-picker")

    @on(Button.Pressed, "#clear-pane")
    def clear_pane(self):
        self.dismiss("clear")

    @on(Button.Pressed, "#web-filter")
    def web_filter(self, event):
        self.web_only = not self.web_only
        event.button.label = "All projects" if self.web_only else "ChatGPT links"
        search = self.query_one(Input)
        search.value = ""
        search.focus()
        self.filter_projects()

    def on_mount(self):
        self.query_one(Input).focus()
        self.run_worker(self.load(), exit_on_error=False)

    async def load(self):
        current = ProjectChoice("Use folder only", self.pane.cwd)
        local = []
        try:
            rows = await self.engine.server.projects() if self.engine.online else []
            for row in rows:
                for root in row.get("roots") or []:
                    path = root.get("path") if isinstance(root, dict) else None
                    if isinstance(path, str) and Path(path).is_absolute():
                        name = safe(row.get("name") or Path(path).name or path)
                        local.append(ProjectChoice(name, path, row["id"]))
            self.info = f"Saved folders  ·  {len(local)}" if local else "No saved folders available"
        except (RuntimeError, OSError, ValueError):
            self.info = "Project list unavailable · F9 reconnects"
        try:
            links = await asyncio.to_thread(web_projects)
        except OSError:
            links = []
        if not self.is_mounted:
            return
        preferred = next(
            (
                p for p in local
                if Path(p.path) == Path(current.path)
                and (not self.pane.project_id or p.ident == self.pane.project_id)
            ),
            None,
        )
        self.choices = [current, *local]
        if preferred and (self.pane.project_id or not self.pane.project_chosen):
            self.choices.remove(preferred)
            self.choices.insert(0, preferred)
        if links:
            button = self.query_one("#web-filter", Button)
            button.disabled = False
            button.label = f"ChatGPT links ({len(links)})"
            button.tooltip = "Open a project in ChatGPT without sending your draft"
            self.choices.extend(ProjectChoice(name, "", url=url) for name, url in links)
        else:
            self.query_one("#web-filter", Button).display = False
        self.ready = True
        self.filter_projects()

    @on(Input.Changed, "#project-search")
    def filter_projects(self):
        if not self.ready:
            return
        term = self.query_one(Input).value.strip().casefold()
        self.matches = [
            p for p in self.choices
            if (not self.web_only or p.url)
            and (term in p.name.casefold() or term in p.path.casefold())
        ]
        if term:
            self.matches.sort(key=lambda p: (term != p.name.casefold(), term not in p.name.casefold()))
        options = self.query_one("#projects", OptionList)
        options.clear_options()
        listing = []
        for p in self.matches:
            line = Text()
            label = "ChatGPT ↗" if p.url else "Codex" if p.ident else "Folder"
            line.append(f" {label:<10}", style="bold " + (PINK if p.url else TEAL))
            line.append(safe(p.name), style="bold " + WHITE)
            line.append("\n  " + (safe(p.path) or "Open in ChatGPT · no local folder"), style=MUTED)
            listing.append(Option(line))
        options.add_options(listing)
        if listing:
            options.highlighted = 0
        info = "Opens in ChatGPT · draft stays here" if self.web_only else self.info
        self.query_one("#project-info", Static).update(info if listing else "No matching projects")

    @on(Input.Submitted)
    def use_first(self):
        if self.matches:
            self.dismiss(self.matches[0])

    @on(OptionList.OptionSelected)
    def select(self, event):
        if event.option_index < len(self.matches):
            self.dismiss(self.matches[event.option_index])

    @on(Button.Pressed, "#other-folder")
    def other(self):
        self.dismiss("manual")

    def on_key(self, event):
        if event.key == "down" and isinstance(self.focused, Input) and self.matches:
            self.query_one(OptionList).focus()
            event.stop()
            event.prevent_default()


class Sessions(Dialog):
    def __init__(self, engine):
        self.engine = engine
        self.source = "local"
        self.rows = []
        self.cursor = None
        self.generation = 0
        self.debounce = None
        self.snapshots = None
        self.remote = None
        super().__init__()

    def compose(self):
        with Vertical(classes="dialog library"):
            yield Label("Open a session", classes="dialog-title")
            with Horizontal(classes="tabs"):
                yield Button("Local Codex", id="local", variant="primary")
                yield Button("ChatGPT", id="chats")
                yield Button("Codex Cloud", id="cloud")
            yield Input(placeholder="Search recent sessions…", id="search")
            yield Static("Loading…", id="result-info", markup=False)
            yield OptionList(id="sessions")
            yield Static("Enter  Open     ↓  Browse     Esc  Back", classes="hints")

    def on_mount(self):
        self.query_one("#search", Input).focus()
        self.refresh_list()

    def refresh_list(self, more=False):
        self.generation += 1
        self.query_one("#result-info", Static).update("Loading…")
        key = self.query_one("#search", Input).value.strip()
        self.run_worker(
            self.load(self.generation, key, more),
            exclusive=True,
            group="library",
            exit_on_error=False,
        )

    async def load(self, generation, term, more):
        try:
            cursor = None
            info = ""
            if self.source == "local":
                page = await self.engine.server.recent(
                    term, self.cursor if more else None, limit=50
                )
                rows = page["data"]
                cursor = page.get("nextCursor")
                info = "Desktop and CLI history · opens in follow mode"
            else:
                if self.source == "chats":
                    if self.snapshots is None:
                        import asyncio

                        self.snapshots = await asyncio.to_thread(chat_rows)
                    rows = self.snapshots
                    info = "Saved ChatGPT copies · /open original · /import for a newer export"
                else:
                    if self.remote is None:
                        self.remote = [cloud_session(row) for row in await cloud_tasks()]
                    rows = self.remote
                    info = "Codex Cloud tasks · /open for the full task"
                rows = [r for r in rows if term.casefold() in title_of(r).casefold()]
                limit = (len(self.rows) if more else 0) + 80
                cursor = True if len(rows) > limit else None
                rows = rows[len(self.rows) if more else 0 : limit]
            if not self.is_mounted or generation != self.generation:
                return
            if more:
                self.rows.extend(rows)
            else:
                self.rows = rows
            self.cursor = cursor
            options = self.query_one("#sessions", OptionList)
            previous = options.highlighted or 0
            options.clear_options()
            listing = []
            for row in self.rows:
                project = Path(row.get("cwd") or "").name
                detail = compact(row.get("statusText") or project or "Codex", 23)
                line = Text(no_wrap=True, overflow="ellipsis")
                line.append(dated(row).ljust(13), style=MUTED)
                line.append(safe(detail).ljust(25), style=TEAL)
                line.append(safe(title_of(row)), style=WHITE)
                listing.append(Option(line))
            if cursor:
                listing.append(Option(Text("Load more sessions", style=TEAL)))
            options.add_options(listing)
            options.highlighted = previous if more else 0
            self.query_one("#result-info", Static).update(
                info if self.rows else "No matching sessions. " + info
            )
        except Exception as error:
            if self.is_mounted and generation == self.generation:
                self.query_one("#result-info", Static).update(compact(error, 190))
                self.query_one("#sessions", OptionList).clear_options()
                self.rows = []

    @on(Button.Pressed)
    def switch(self, event):
        self.source = event.button.id
        for button in self.query(Button):
            button.variant = "primary" if button.id == self.source else "default"
        self.rows = []
        self.query_one("#sessions", OptionList).clear_options()
        search = self.query_one("#search", Input)
        search.value = ""
        search.focus()
        self.refresh_list()

    @on(Input.Changed, "#search")
    def search(self):
        self.generation += 1
        self.rows = []
        self.query_one("#sessions", OptionList).clear_options()
        if self.debounce:
            self.debounce.stop()
        self.debounce = self.set_timer(0.24, self.refresh_list)

    @on(Input.Submitted, "#search")
    def use_first(self):
        if self.rows:
            self.dismiss(self.rows[0])

    def on_key(self, event):
        if event.key == "down" and isinstance(self.focused, Input):
            self.query_one("#sessions", OptionList).focus()
            event.stop()
            event.prevent_default()

    @on(OptionList.OptionSelected)
    def select(self, event):
        if event.option_index < len(self.rows):
            self.dismiss(self.rows[event.option_index])
        elif self.cursor:
            self.refresh_list(more=True)
