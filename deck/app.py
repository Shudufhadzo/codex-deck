"""An adaptive terminal grid for parallel Codex conversations."""

import asyncio
import os
import re
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from textual import events, on, work
from textual.app import App
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.widgets import Button, Static, TextArea

from . import __version__, updates
from .commands import CommandsMixin, EXTRA_COMMANDS
from .compose import AttachmentsMixin, MEDIA_COMMANDS, verify_attachments
from .inbox import InboxMixin
from .routines import ROUTINE_COMMANDS, RoutinesMixin
from .workflow import WorkflowMixin, WORKFLOW_COMMANDS
from .engine import ACCESS, Engine
from .library import chat_rows, chatgpt_link, import_chats, read_file, write_file
from .model import DEFAULT_EFFORT, compact, grid_shape, safe
from .rpc import CodexError
from .views import Ask, Choose, Composer, Details, ModelPicker, Panel, ProjectPicker, Sessions

LAYOUTS = {
    "grid": "Grid    ·  Grow with the team",
    "lead": "Lead    ·  Stack other panes on the right",
    "columns": "Columns ·  Four side by side",
    "focus": "Focus   ·  One pane at a time",
}
MODES = {
    "auto": "Auto    ·  Pane 1 delegates when useful",
    "solo": "Solo    ·  Independent conversations",
    "live": "Live    ·  Follow active local sessions in free panes",
}
VIEWS = {
    "compact": "Compact ·  Short commands and errors",
    "full": "Full    ·  Commands and output",
    "quiet": "Quiet   ·  Messages and team activity",
}
MENUS = {"layout": LAYOUTS, "mode": MODES, "commands": VIEWS}
HELP = """Click a pane, choose it in Details, or press Alt+1 to Alt+9. Tab cycles all panes.
Ctrl+K opens searchable commands. Ctrl+B opens the inbox for all panes.
Ctrl+G opens the live gallery. Ctrl+O attaches files. Ctrl+Y attaches a clipboard image.
Use /attachments to remove items. /tools and /skills show the current catalog.
/queue adds a follow-up after success. /assign and /broadcast choose recipients.
/workflow loads reusable prompts. /role adds specialist instructions. /goal manages goals.
/workspace saves and restores sessions. /results reviews changes and failures.
/hold pauses scrolling. /pin keeps an agent near the front. /search searches open panes.
Click a pane title or use Ctrl+E to expand or restore. Drag its right edge to resize.
Click a question or use Ctrl+R to review and answer. Esc keeps it pending.
F12 shows or hides Details. Counts are cumulative per conversation.
Cached input and reasoning are subsets. A dash means no count is available.
Enter sends. Alt+Enter adds a line. Paste multi-line prompts directly.
F2 opens saved sessions. F3 selects a project before your first message.
F4 changes layout. F5 changes command detail. F6 changes how panes fill.
F7 selects model and reasoning together. F8 stops a turn. F9 reconnects. F10 zooms.
F11 or /access selects permissions for this folder until Deck closes.
/update checks for a newer version or reviews an update scheduled for exit.
Ctrl+N starts a new chat in a project. Esc keeps the current chat. Ctrl+Q exits.

In Auto, ask pane 1 to solve a task. A simple request stays in one pane.
Use /team for three helpers or /team 5 followed by a task for five.
Grid starts at 2×2 and expands when additional helpers are created.
Type in a helper to send a follow-up via its lead. Use Solo for separate work.
Use separate folders for concurrent edits to the same project.

/latest opens recent local chats. /chats fills empty panes from saved ChatGPT copies.
/more loads earlier turns. /open opens the original ChatGPT or cloud page.
/fork followed by a request continues in a separate local chat.
/import accepts a ChatGPT export ZIP or conversations JSON.
/model gpt-6.3-astra high sets both for this pane. /effort changes reasoning.
Use /cd with a folder, /name with a title, or /model for the combined picker.
Click Follow in Codex Deck on an enabled ChatGPT tab to display its replies.
The lead stays first. Active panes come next, followed by recent finishes.
Use Page Up or the wheel to read back. New text returns that pane to the end.
Thinking and typing show live activity. Summaries appear when Codex shares them."""
BAR = [
    ("palette", "^K Menu"),
    ("inbox", "Inbox"),
    ("gallery", "^G Media"),
    ("sessions", "F2 Sessions"),
    ("folder", "F3 Projects"),
    ("layout", "F4 Layout"),
    ("commands", "F5 Output"),
    ("mode", "F6 Mode"),
    ("model", "F7 Model"),
    ("zoom", "F10 Zoom"),
    ("access", "F11 Access"),
    ("details", "F12 Details"),
]
YES_NO = [(True, "Continue"), (False, "Cancel")]


class Deck(AttachmentsMixin, CommandsMixin, RoutinesMixin, WorkflowMixin, InboxMixin, App):
    TITLE = "Codex Deck"
    CSS_PATH = "style.tcss"
    BINDINGS = [Binding(f"alt+{n + 1}", f"position({n})", priority=True) for n in range(9)] + [
        Binding(k, f"menu('{act}')", priority=True)
        for k, act in [
            ("f1", "help"),
            ("f2", "sessions"),
            ("f3", "folder"),
            ("f4", "layout"),
            ("f5", "commands"),
            ("f6", "mode"),
            ("f7", "model"),
            ("f8", "stop"),
            ("f9", "reconnect"),
            ("f10", "zoom"),
            ("f11", "access"),
            ("f12", "details"),
            ("ctrl+e", "expand"),
            ("ctrl+k", "palette"),
            ("ctrl+b", "inbox"),
            ("ctrl+g", "gallery"),
            ("ctrl+o", "attach"),
            ("ctrl+y", "paste-image"),
            ("ctrl+r", "answer"),
            ("ctrl+n", "new"),
            ("ctrl+q", "quit"),
            ("pageup", "back"),
            ("pagedown", "forward"),
            ("tab", "next"),
            ("shift+tab", "previous"),
        ]
    ]

    def __init__(
        self,
        cwd,
        *,
        layout=None,
        commands=None,
        mode="auto",
        model="",
        read_only=False,
        latest=False,
        sessions=(),
        chats=False,
        offline=False,
        effort=DEFAULT_EFFORT,
    ):
        super().__init__()
        self.engine = Engine(cwd, self.notice, self.ask_server, model, read_only, effort)
        self.engine.board.mode = mode
        prefs = read_file("prefs.json", {})
        self.arrangement = layout or prefs.get("layout", "grid")
        self.output_mode = commands or prefs.get("commands", "compact")
        if self.arrangement not in LAYOUTS:
            self.arrangement = "grid"
        if self.output_mode not in VIEWS:
            self.output_mode = "compact"
        self.startup = sessions, latest, chats
        self.offline = offline
        self.offer_projects = not offline
        self.engine.board.ensure_capacity(len(sessions))
        self.panels = [Panel(p.slot) for p in self.engine.board.panes]
        self.show_details = prefs.get("details", True)
        self.details = Details()
        self.order = tuple(range(len(self.panels)))
        self.grid = Container(*self.panels, id="grid")
        self.brand = Static("CODEX DECK", id="brand")
        self.bottom = Static("", id="bottom", markup=False)
        self.selected = 0
        self.zoomed = False
        self.expanded = 0 if self.arrangement == "lead" else None
        split = prefs.get("split")
        self.split = split if type(split) is int and 25 <= split <= 80 else 66
        self.dialog_lock = asyncio.Lock()
        self.sending = set()
        self.banner = ""
        self.update_offer = None
        self.update_on_exit = None
        self.update_deferred = ""
        self.checking_updates = False
        self.can_update = False
        self.update_bar = Horizontal(
            Static("", id="update-message", markup=False),
            Button("Update on exit", id="update-install"),
            Button("Later", id="update-later"),
            id="update-bar",
        )
        self.update_bar.display = False
        self.init_inbox()
        self.init_workflow()
        self.init_attachments()
        self.engine.inbox_event = self.inbox_event
        self.inbox_button = Button("Inbox 0", id="bar-inbox")

    def compose(self):
        with Horizontal(id="top"):
            yield self.brand
            for action, label in BAR:
                wide = action in {"commands", "model", "zoom", "details", "layout", "mode"}
                if action == "inbox":
                    yield self.inbox_button
                else:
                    yield Button(label, id="bar-" + action, classes="wide" if wide else "")
        with Horizontal(id="workspace"):
            yield self.grid
            yield self.details
        yield self.update_bar
        yield self.bottom

    def on_mount(self):
        self.root_screen = self.screen
        self.arrange()
        self.action_pane(0)
        self.paint()
        self.set_interval(0.12, self.paint)
        if not self.offline:
            self.engine.schedule(self.begin())
            if os.environ.get("CODEX_DECK_NO_UPDATE_CHECK") != "1":
                self.check_updates()
                self.set_interval(updates.CHECK_INTERVAL, self.check_updates)
            self.set_interval(3, self.poll_board)
            self.set_interval(3, self.poll_browser)

    @work(exit_on_error=False)
    async def check_updates(self, manual=False):
        if self.checking_updates:
            if manual:
                self.notice("Checking for updates…")
            return
        if self.update_on_exit:
            if manual and await self.dialog(Ask(
                "Update scheduled", f"Install {self.update_on_exit.version} when Deck exits.",
                choices=[(True, "Cancel update"), (False, "Keep scheduled")],
            )):
                self.defer_update()
            return
        self.checking_updates = True
        try:
            if manual:
                self.notice("Checking npm…")
            release = await asyncio.to_thread(updates.check)
            if not updates.newer(release):
                if release and not self.update_on_exit:
                    self.update_bar.display = False
                if manual:
                    self.notice(
                        f"Codex Deck {__version__} is up to date." if release
                        else "Could not check npm. Try again later."
                    )
                return
            if not manual and release.version == self.update_deferred:
                return
            can_update = await asyncio.to_thread(updates.global_install)
            if self.update_on_exit or (not manual and release.version == self.update_deferred):
                return
            self.update_offer = release
            self.can_update = can_update
            self.render_update()
            if manual:
                await self.review_update()
        except (OSError, RuntimeError, ValueError):
            if manual:
                self.notice("Could not check for updates. Try again later.")
        finally:
            self.checking_updates = False

    def render_update(self):
        release = self.update_offer
        bar = self.update_bar
        scheduled = bool(self.update_on_exit)
        label = f"Deck {release.version} from npm"
        text = f"{label} on exit" if scheduled else f"{label} available · Installed {__version__}"
        bar.query_one("#update-message", Static).update(text)
        install = bar.query_one("#update-install", Button)
        install.display = not scheduled
        install.label = "Update on exit" if self.can_update else "How to update"
        bar.query_one("#update-later", Button).label = "Cancel update" if scheduled else "Later"
        bar.display = True

    def defer_update(self):
        self.update_deferred = self.update_offer.version
        self.update_on_exit = None
        self.update_bar.display = False

    async def review_update(self):
        release = self.update_offer
        title = f"Codex Deck {__version__} → {release.version}  ·  npm"
        if self.can_update:
            accepted = await self.dialog(Ask(
                title,
                "Update this global npm installation when you quit with Ctrl+Q? "
                "Current chats stay open until you quit.\n\n" + release.command,
                choices=[(True, "Update on exit"), (False, "Later")],
            ))
            if self.update_offer == release:
                if accepted:
                    self.update_on_exit = release
                    self.render_update()
                else:
                    self.defer_update()
        else:
            await self.dialog(Ask(
                title, "To install this version globally, run in a terminal after quitting Deck."
                "\n\n" + release.command, choices=[(False, "Close")],
            ))

    @on(Button.Pressed, "#update-install")
    @work(exit_on_error=False)
    async def update_clicked(self):
        try:
            await self.review_update()
        finally:
            self.action_pane(self.selected)

    @on(Button.Pressed, "#update-later")
    def later_clicked(self):
        self.defer_update()
        self.action_pane(self.selected)

    def poll_browser(self):
        if not self.engine.checking_browser:
            self.engine.schedule(self.engine.poll_browser())

    async def begin(self):
        await self.engine.connect()
        if self.engine.needs_login:
            self.menu("login", self.selected)
        sessions, latest, chats = self.startup
        if self.engine.online:
            for slot, session in enumerate(sessions):
                try:
                    row = (
                        await self.engine.server.call(
                            "thread/read", {"threadId": session, "includeTurns": False}
                        )
                    )["thread"]
                    await self.engine.pick(slot, row, children=len(sessions) == 1)
                except Exception as exc:
                    self.notice(str(exc))
            if latest or self.engine.board.mode == "live":
                await self.engine.load_live(manual=latest)
        if chats:
            await self.fill_chats()

    def poll_board(self):
        if not self.engine.polling:
            self.engine.schedule(self.engine.poll())

    async def on_unmount(self):
        self.close_inbox()
        await self.close_viewers()
        await self.engine.close()

    def inbox_event(self, method, params):
        if method == "deck/disconnected":
            self.close_inbox()
        else:
            self.resolve_request(params)

    def notice(self, message):
        if self.is_running:
            self.notify(safe(compact(message, 300)), title="Codex Deck", markup=False, timeout=7)

    def on_resize(self, event: events.Resize):
        if hasattr(self, "root_screen"):
            # Textual updates App.size after dispatching this resize event.
            self.arrange(event.size)

    def sync_panels(self):
        count = len(self.engine.board.panes)
        if len(self.panels) == count:
            return
        if count > len(self.panels):
            added = [Panel(i) for i in range(len(self.panels), count)]
            self.panels.extend(added)
            self.grid.mount(*added)
        else:
            for panel in self.panels[count:]:
                panel.remove()
            del self.panels[count:]
        refocus = self.selected >= count
        if refocus:
            self.selected = 0
        self.arrange()
        if refocus and len(self.screen_stack) == 1:
            self.root_screen.set_focus(self.panels[0].editor, scroll_visible=False)

    def resize_split(self, screen_x):
        width = self.grid.content_region.width
        if width > 0:
            left = screen_x - self.grid.content_region.x + 1
            self.split = min(80, max(25, round(100 * left / width)))
            self.arrange()

    def arrange(self, size=None):
        width, height = size or self.size
        narrow = width < 116
        self.root_screen.set_class(width < 154, "compact-bar")
        self.root_screen.set_class(width < 194, "trim-bar")
        self.root_screen.set_class(width < 103, "small-bar")
        self.root_screen.set_class(width < 62, "tiny-bar")
        self.root_screen.set_class(narrow, "narrow")
        self.root_screen.set_class(height < 23, "tight")
        self.details.display = self.show_details and width >= 72 and height >= 18
        room = width - (24 if narrow else 33) * int(self.details.display)
        single = self.zoomed or self.arrangement == "focus" or width < 70 or height < 17
        if self.expanded is not None and self.expanded >= len(self.panels):
            self.expanded = 0 if self.arrangement == "lead" else None
        expanded = None if single else self.expanded
        columns, rows = grid_shape(len(self.panels))
        if single:
            columns, rows = 1, 1
        elif expanded is not None:
            columns, rows = 1, len(self.panels) - 1
        elif self.arrangement == "columns" and len(self.panels) == 4:
            columns, rows = 4, 1
        short = height < 39 or height // rows < 16
        usable = height - (2 if short else 4)
        self.root_screen.set_class(short, "short")
        self.root_screen.set_class(usable // rows < 10 or room // columns < 26, "dense")
        styles = self.grid.styles
        styles.grid_size_columns = columns
        styles.grid_size_rows = rows
        col_unit = "1fr" if room - 2 >= columns * 13 else "16"
        min_height = 7 if expanded is not None else 5
        row_unit = "1fr" if usable >= rows * min_height else str(max(min_height, 6))
        styles.grid_columns = " ".join([col_unit] * columns)
        styles.grid_rows = " ".join([row_unit] * rows)
        # Docking keeps the large session stationary while the side stack scrolls.
        width = room - 3 - int(row_unit != "1fr")  # Padding and splitter gutter
        left = min(width - 25, max(23, round(width * self.split / 100)))
        for i, panel in enumerate(self.panels):
            panel.display = not single or self.selected == i
            panel.set_class(i == self.selected, "selected")
            panel.set_class(i == expanded, "expanded")
            panel.styles.width = left if i == expanded else None
            panel.expand_button.display = not single
            panel.expand_button.update(" Restore " if i == expanded else " Expand ")
            panel.border_subtitle = "Drag edge ↔" if i == expanded and left >= 34 else ""

    def sync_order(self):
        order = self.engine.board.display_order()
        if order == self.order:
            return
        self.order = order
        # Reorder the mounted widgets. Never swap session state or reconstruct editors.
        positions = {slot: i for i, slot in enumerate(order)}
        self.grid.sort_children(key=lambda panel: positions.get(panel.slot, len(order)))
        if self.grid.max_scroll_y or self.grid.max_scroll_x:
            self.grid.call_after_refresh(
                self.grid.scroll_to_widget, self.panels[self.selected], animate=False
            )

    def paint(self):
        self.sync_panels()
        self.sync_order()
        e = self.engine
        self.scan_media()
        count = self.inbox_count()
        if getattr(self, "_last_inbox", None) != count:
            self.inbox_button.label = f"Inbox {count}"
            self.inbox_button.set_class(bool(count), "waiting")
            self._last_inbox = count
        brief = f"  CODEX DECK   /   {e.board.mode.upper()}   ·   {e.status}"
        if e.read_only:
            brief += "   ·   Read only"
        if self.size.width < 214:
            state = "●" if e.online else ("…" if e.status == "Connecting" else "F9")
            brief = f"DECK  {e.board.mode.upper()} {state}" + (" RO" if e.read_only else "")
        if e.needs_login:
            brief = "DECK  /login"
        if self.banner != brief:
            self.brand.update(brief)
            self.banner = brief
        for number, slot in enumerate(self.order, 1):
            panel = self.panels[slot]
            if panel.display:
                panel.render_pane(
                    e.board.panes[slot], self.output_mode, e.board.mode, e.default_model, number
                )
        if self.details.display:
            self.details.refresh_usage(
                e.board,
                self.order,
                self.selected,
                e.default_model,
                (self.grid.styles.grid_size_columns, self.grid.styles.grid_size_rows),
            )
        keys = f"Alt+1–{min(9, len(self.panels))}"
        current = e.board.panes[self.selected]
        access = e.access_label(current)
        footer = (
            f"{access}   {keys} Pane   Ctrl+E Expand   Ctrl+R Answer"
            "   Ctrl+N New   F8 Stop   F1 Help   Ctrl+Q Quit"
        )
        if self.size.width < 128:
            footer = f"{access}   {keys} Pane   Ctrl+E Expand   Ctrl+R Answer   F1 Help   Ctrl+Q Quit"
        if current.attachments:
            footer = f"Ctrl+O · {len(current.attachments)} attached   " + footer
        if self.queue_count():
            footer = f"/queue {self.queue_count()}   " + footer
        if e.needs_login:
            footer = "Sign in with /login   ·   Ctrl+K Menu   Ctrl+Q Quit"
        if getattr(self, "_last_footer", "") != footer:
            self._last_footer = footer
            self.bottom.update(footer)

    def action_position(self, position):
        if 0 <= position < len(self.order):
            self.action_pane(self.order[position])

    def action_pane(self, slot):
        if len(self.screen_stack) > 1:
            return
        self.sync_panels()
        if not 0 <= slot < len(self.panels):
            return
        self.selected = slot
        self.arrange()
        # Widget.focus defers until the next loop iteration. In a fast burst
        # after Tab this can send the first characters to the old pane.
        self.root_screen.set_focus(self.panels[slot].editor, scroll_visible=False)
        if self.grid.max_scroll_x or self.grid.max_scroll_y:
            self.grid.scroll_to_widget(self.panels[slot], animate=False)
        self.paint()

    def on_descendant_focus(self, event: events.DescendantFocus):
        if (
            isinstance(event.widget, Composer)
            and self.focused is event.widget
            and self.selected != event.widget.slot
        ):
            self.selected = event.widget.slot
            self.arrange()

    @on(TextArea.Changed)
    def draft_changed(self, event):
        if isinstance(event.text_area, Composer):
            editor = event.text_area
            if (
                editor.slot < len(self.engine.board.panes)
                and self.panels[editor.slot].editor is editor
            ):
                self.engine.board.panes[editor.slot].draft = editor.text

    @on(Button.Pressed)
    def bar_action(self, event):
        if (event.button.id or "").startswith("bar-"):
            self.action_menu(event.button.id[4:])

    def check_action(self, action, parameters):
        if action in ("menu", "position", "pane") and len(self.screen_stack) > 1:
            return False
        return True

    def action_menu(self, action):
        if action in ("next", "previous"):
            position = self.order.index(self.selected)
            self.action_position((position + (1 if action == "next" else -1)) % len(self.order))
        elif action in ("forward", "back"):
            view = self.panels[self.selected].viewport
            (view.scroll_page_down if action == "forward" else view.scroll_page_up)(animate=False)
        else:
            self.menu(action, self.selected)

    async def dialog(self, screen):
        async with self.dialog_lock:
            return await self.push_screen_wait(screen)

    @work(exit_on_error=False)
    async def menu(self, action, slot, arg=""):
        try:
            await self.perform_menu(action, slot, arg)
        except Exception as exc:
            self.notice(str(exc))
        finally:
            if self.is_running and self.selected == slot and len(self.screen_stack) == 1:
                self.action_pane(slot)

    async def fill_chats(self):
        rows = await asyncio.to_thread(chat_rows)
        if not rows:
            self.notice("No ChatGPT copies yet. Use /import to add an export.")
        for row in rows:
            if any(p.reference == "ChatGPT/" + row["id"] for p in self.engine.board.panes):
                continue
            free = next((p for p in self.engine.board.panes if p.available), None)
            if not free:
                break
            await self.engine.pick(free.slot, row)

    def save_view(self):
        write_file(
            "prefs.json",
            {
                "layout": self.arrangement,
                "commands": self.output_mode,
                "details": self.show_details,
                "split": self.split,
            },
        )

    async def open_original(self, pane):
        link = pane.link
        if not chatgpt_link(link):
            if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", pane.thread):
                raise CodexError(
                    "No original chat link available. Open the session in its source app."
                )
            link = "codex://threads/" + pane.thread
        if not await asyncio.to_thread(webbrowser.open, link):
            self.notice(link)

    async def answer_question(self, pane, question=None):
        questions = list(pane.questions.values())
        if not questions:
            self.notice("No pending question in this pane.")
            return
        if question is not None and pane.questions.get(question.key) != question:
            raise CodexError("That question has changed. Reopen the inbox.")
        if question is None and len(questions) > 1:
            question = await self.dialog(
                Choose("Pending questions", [(q, q.title) for q in questions])
            )
            if not question:
                return
        question = question or questions[0]
        if pane.reference or pane.child:
            launch = await self.dialog(
                Ask(
                    "Answer in the original chat",
                    question.render() + "\n\nThis pane follows a read-only copy.",
                    choices=[(True, "Open original"), (False, "Close")],
                )
            )
            if launch:
                await self.open_original(pane)
            return
        text = ""
        if question.options:
            options = [(label, label) for label in question.options]
            text = await self.dialog(Choose(question.title, options + [("", "Write an answer…")]))
            if text is None:
                return
        if not text:
            text = await self.dialog(Ask("Answer question", question.title))
        if not text or not text.strip():
            return
        try:
            await self.engine.answer(pane, question, text)
        except CodexError:
            if (
                pane.owned
                or not self.engine.alive(pane)
                or pane.questions.get(question.key) != question
            ):
                raise
            launch = await self.dialog(
                Ask(
                    "Reply unconfirmed · Check the original chat",
                    f"{question.title}\n\nYour answer\n{text}\n\n"
                    "Deck could not confirm delivery to the other client. "
                    "Check for an existing answer before pasting.",
                    choices=[(True, "Copy & open"), (False, "Close")],
                )
            )
            if launch:
                self.copy_to_clipboard(text)
                await self.open_original(pane)

    async def select_project(self, pane, *, new=False, path="", sending=False):
        engine = self.engine
        if pane.busy or pane.choosing_project:
            raise CodexError("Wait for this pane to finish before choosing a new project.")
        if not new and (pane.thread or pane.reference):
            raise CodexError("Use Ctrl+N to choose a project for a new chat.")
        pane.choosing_project = True
        try:
            if new and (pane.draft or pane.attachments) and not await self.dialog(
                Ask("New session", "Discard this unsent draft?", choices=YES_NO)
            ):
                return False
            choice = None
            if not path:
                choice = await self.dialog(ProjectPicker(engine, pane, sending, new))
                if not choice:
                    return False
                if choice == "clear":
                    if new and engine.alive(pane) and not pane.busy:
                        if pane.reference:
                            engine.dismissed.add(pane.reference)
                        engine.board.empty(pane.slot)
                        self.sync_panels()
                    return False
                if choice == "manual":
                    path = await self.dialog(Ask("Project folder", "Working folder", pane.cwd))
                    if not path or not path.strip():
                        return False
                    choice = None
                elif choice.url:
                    if not await asyncio.to_thread(webbrowser.open, choice.url):
                        self.notice(choice.url)
                    else:
                        self.notice("Start the chat in ChatGPT. Your Deck pane is unchanged.")
                    return False
            if choice:
                folder = Path(choice.path)
            else:
                path = Path(os.path.expandvars(path.strip().strip('"'))).expanduser()
                folder = (Path(pane.cwd) / path).resolve()
            if not await asyncio.to_thread(folder.is_dir):
                raise CodexError("Folder unavailable. Use F3 to choose a different project.")
            if not engine.alive(pane) or pane.busy or (not new and (pane.thread or pane.reference)):
                raise CodexError("The pane changed. Choose the project again.")
            target = pane
            if new:
                if pane.reference:
                    engine.dismissed.add(pane.reference)
                target = engine.board.empty(pane.slot, trim=False)
            target.cwd = str(folder)
            target.project_id = choice.ident if choice else ""
            target.project_name = choice.name if target.project_id else ""
            target.project_chosen = True
            target.change()
            engine.preview_access(target)
            if new:
                engine.board.trim()
                self.sync_panels()
            self.paint()
            return True
        finally:
            pane.choosing_project = False

    @work(exit_on_error=False)
    async def first_message(self, pane, text):
        try:
            if await self.select_project(pane, sending=True):
                if self.panels[pane.slot].editor.text == text:
                    await self.dispatch(pane, text)
        except Exception as exc:
            self.notice(str(exc))
        finally:
            self.sending.discard(pane.slot)
            if self.is_running and self.selected == pane.slot and len(self.screen_stack) == 1:
                self.action_pane(pane.slot)

    async def choose_access(self, pane, arg):
        engine = self.engine
        if engine.read_only:
            raise CodexError("Access is locked by --read-only.")
        if pane.child or pane.reference or pane.external_busy:
            raise CodexError("Choose the lead or an independent local chat.")
        folder = pane.cwd
        current = engine.access_mode(pane)
        mode = arg.lower() or await self.dialog(
            Choose(
                f"Access for this folder until Deck closes\n{safe(folder)}",
                [
                    ("inherit", "Inherit from Codex  ·  Use project permissions"),
                    ("workspace", "Workspace  ·  Ask before going beyond the workspace"),
                    ("read-only", "Read only  ·  No writes or escalation"),
                    ("full", "Full Access  ·  Unrestricted commands and network"),
                ],
                list(ACCESS).index(current),
            )
        )
        if not mode or mode == current:
            return
        if mode == "full" and not await self.dialog(
            Ask(
                "Enable Full Access?",
                f"All local chats in this folder can run commands without approval, "
                f"change files outside the project and use the network until Deck closes.\n\n"
                f"{safe(folder)}\n\nUse F11 to change access again.",
                choices=[(True, "Enable Full Access"), (False, "Cancel")],
            )
        ):
            return
        if pane.cwd != folder or engine.access_mode(pane) != current:
            raise CodexError("The project or access changed. Check F11 again.")
        engine.set_access(pane, mode)
        self.notice(f"{ACCESS[mode]} · Applies from the next turn in this folder.")

    async def perform_menu(self, action, slot, arg=""):
        e = self.engine
        board = e.board
        pane = board.panes[slot]
        if action == "login":
            if not e.needs_login:
                self.notice("Already connected." if e.online else "Reconnect with F9 to check your account.")
                return
            if not await self.dialog(Ask(
                "Sign in to Codex",
                "Deck includes Codex. Sign in with ChatGPT in your browser to start working. "
                "Return here when finished. You can also use codex-deck login --device-auth in a terminal.",
                choices=[(True, "Open browser"), (False, "Later")],
            )):
                return
            result = await e.server.call("account/login/start", {"type": "chatgpt"})
            url = result.get("authUrl", "")
            auth = urlsplit(url)
            if (auth.scheme != "https" or auth.netloc != "auth.openai.com"
                    or not await asyncio.to_thread(webbrowser.open, url)):
                if result.get("loginId"):
                    await e.server.call("account/login/cancel", {"loginId": result["loginId"]})
                raise CodexError("Use codex-deck login in your terminal, then F9 to reconnect.")
            self.notice("Complete sign-in in your browser. Deck will reconnect.")
        elif action == "inbox":
            await self.show_inbox()
        elif action in WORKFLOW_COMMANDS:
            editor = self.panels[slot].editor
            original = editor.text
            delivered = await self.workflow_menu(action, slot, arg)
            if (delivered and arg and e.alive(pane) and editor.text == original
                    and original.strip().partition(" ")[0].lower() == "/" + action):
                editor.load_text("")
                pane.draft = ""
        elif action in ROUTINE_COMMANDS:
            await self.routine_menu(action, pane, arg)
        elif action in MEDIA_COMMANDS:
            await self.media_menu(action, pane, arg)
        elif action in EXTRA_COMMANDS:
            await self.extra_menu(action, pane, arg)
        elif action == "answer":
            if slot in self.sending:
                return
            self.sending.add(slot)
            try:
                await self.answer_question(pane)
            finally:
                self.sending.discard(slot)
        elif action == "expand":
            self.zoomed = False
            self.expanded = None if self.expanded == slot else slot
            if self.arrangement == "focus" or (self.arrangement == "lead" and self.expanded is None):
                self.arrangement = "grid"
                self.save_view()
            self.arrange()
        elif action == "details":
            self.show_details = not self.show_details
            self.arrange()
            self.save_view()
        elif action in MENUS:
            current = {
                "layout": self.arrangement,
                "commands": self.output_mode,
                "mode": board.mode,
            }[action]
            options = MENUS[action]
            choice = (
                arg.lower()
                if arg
                else await self.dialog(
                    Choose(action.title(), list(options.items()), list(options).index(current))
                )
            )
            if not choice:
                return
            if choice not in options:
                raise ValueError("Choose " + ", ".join(options))
            if action == "mode":
                board.mode = choice
                if choice == "live":
                    self.poll_board()
            else:
                if action == "layout":
                    self.arrangement, self.zoomed = choice, False
                    self.expanded = 0 if choice == "lead" else None
                    self.arrange()
                else:
                    self.output_mode = choice
                self.save_view()
        elif action == "zoom":
            if self.arrangement == "focus":
                self.arrangement = "grid"
            else:
                self.zoomed = not self.zoomed
            self.arrange()
        elif action == "help":
            await self.dialog(
                Ask("Codex Deck   /   Shortcuts and commands", HELP, choices=[(True, "Close")])
            )
        elif action == "sessions":
            if pane.busy or pane.draft or pane.attachments:
                raise CodexError("Select an idle pane without a draft to open a saved chat.")
            row = await self.dialog(Sessions(e))
            if row and e.alive(pane):
                await e.pick(slot, row)
        elif action == "new":
            await self.select_project(pane, new=True)
        elif action in ("folder", "project", "cd"):
            await self.select_project(pane, path=arg)
        elif action == "access":
            await self.choose_access(pane, arg)
        elif action in ("model", "effort"):
            if pane.child or pane.reference:
                raise CodexError("Select the lead or an independent chat first.")
            if not e.specs:
                raise CodexError("Connect first to load your models.")
            current = pane.model or e.default_model
            if not arg:
                result = await self.dialog(
                    ModelPicker(
                        e.specs, current, pane.effort, self.order.index(slot), action == "effort"
                    )
                )
                if not result or not e.alive(pane):
                    return
                model, level = result
            elif action == "model":
                model, _, level = arg.partition(" ")
                if model not in e.specs:
                    raise ValueError("Choose a model with F7.")
                level = level.strip().lower() or e.specs[model].resolve(pane.effort)
            else:
                model, level = current, arg.lower()
            if model not in e.specs or level not in e.specs[model].levels:
                raise ValueError(
                    "Unsupported model or reasoning level. Press F7 for available pairs."
                )
            pane.model, pane.effort = model, level
            pane.change()
        elif action == "more":
            await e.more(pane)
            self.paint()
            self.panels[slot].viewport.scroll_home(animate=False)
        elif action == "stop":
            await e.stop(pane)
        elif action == "reconnect":
            await e.reconnect()
            if e.online:
                self.close_inbox()
        elif action == "update":
            self.check_updates(manual=True)
        elif action == "latest":
            await e.load_live(manual=True)
        elif action == "chats":
            await self.fill_chats()
        elif action == "name":
            value = arg or await self.dialog(Ask("Name this agent", "Pane label", pane.name))
            if value and e.alive(pane):
                pane.name = compact(safe(value), 80)
                pane.change()
        elif action == "open":
            await self.open_original(pane)
        elif action == "import":
            path = arg or await self.dialog(
                Ask(
                    "Import ChatGPT history",
                    "Path to your export ZIP or JSON. A local copy will be saved under CodexDeck in your user data.",
                )
            )
            if path:
                count = await asyncio.to_thread(import_chats, path.strip().strip('"'))
                self.notice(f"Imported {count} chats. Choose F2 → ChatGPT or use /chats.")
        elif action == "quit":
            risk = self.queue_count() or self.inbox_count() or any(
                p.turn or p.pending or p.draft or p.attachments for p in board.panes
            )
            if not risk or await self.dialog(
                Ask(
                    "Exit Codex Deck?",
                    "Quitting can interrupt local work and discard drafts and queued messages. Saved sessions remain in F2.",
                    choices=[(True, "Quit"), (False, "Stay")],
                )
            ):
                self.exit(self.update_on_exit)
        else:
            raise ValueError("Unknown command. Press F1 for help.")

    @on(Composer.Submit)
    def send_message(self, event):
        slot, text = event.slot, event.value
        if slot in self.sending:
            return
        pane = self.engine.board.panes[slot]
        command, _, arg = text.strip().partition(" ")
        if command.lower() == "/queue" and arg.strip():
            try:
                self.queue_next(pane, arg.strip(), pane.attachments)
            except CodexError as exc:
                self.notice(str(exc))
                return
            pane.attachments.clear()
            pane.attachment_versions.clear()
            self.panels[slot].editor.load_text("")
            pane.draft = ""
            pane.change()
            return
        if text.startswith("/") and command not in ("/team", "/fork"):
            if command[1:].lower() not in set(MENUS) | MEDIA_COMMANDS | WORKFLOW_COMMANDS | EXTRA_COMMANDS | ROUTINE_COMMANDS | {
                "inbox",
                "login",
                "folder",
                "project",
                "zoom",
                "expand",
                "answer",
                "details",
                "help",
                "sessions",
                "new",
                "cd",
                "access",
                "model",
                "effort",
                "more",
                "stop",
                "reconnect",
                "update",
                "latest",
                "chats",
                "name",
                "open",
                "import",
                "quit",
            }:
                self.notice("Unknown command. Press F1 for help.")
                return
            if command.lower() not in ("/assign", "/broadcast") or not arg.strip():
                self.panels[slot].editor.load_text("")
                pane.draft = ""
            self.menu(command[1:].lower(), slot, arg.strip())
            return
        self.sending.add(slot)
        if (
            self.offer_projects and self.engine.online and command != "/fork"
            and not (pane.thread or pane.reference or pane.project_chosen)
        ):
            self.first_message(pane, text)
        else:
            self.engine.schedule(self.dispatch(pane, text))

    async def dispatch(self, pane, text):
        slot, editor = pane.slot, self.panels[pane.slot].editor
        inputs = list(pane.attachments)
        extra = {"inputs": inputs} if inputs else {}
        try:
            verify_attachments(pane)
            cmd, _, arg = text.strip().partition(" ")
            if cmd == "/fork":
                await self.engine.fork(pane, arg)
            elif cmd == "/team":
                if slot != 0 or not arg.strip():
                    raise ValueError("Use /team followed by a task in pane 1.")
                words = arg.split(maxsplit=1)
                if words[0].isdecimal():
                    if len(words) != 2:
                        raise ValueError("Add a task after the number of helpers.")
                    await self.engine.submit(pane, words[1], force=True, helpers=int(words[0]), **extra)
                else:
                    await self.engine.submit(pane, arg, force=True, **extra)
            else:
                await self.engine.submit(pane, text, **extra)
            current = self.engine.board.panes[slot]
            if inputs and current.attachments[:len(inputs)] == inputs:
                del current.attachments[:len(inputs)]
                for part in inputs:
                    current.attachment_versions.pop(part.get("path"), None)
                current.change()
            if editor.text == text:
                editor.load_text("")
                self.engine.board.panes[slot].draft = ""
        except Exception as exc:
            self.notice(str(exc))
        finally:
            self.sending.discard(slot)

    @work(exit_on_error=False)
    async def ask_server(self, msg):
        await self.handle_request(msg)
