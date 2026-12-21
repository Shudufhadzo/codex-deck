"""Agent pictures in the live grid and a keyboard-accessible, cross-pane gallery."""

import asyncio
import os
import re
import sys
import time

from rich.text import Text
from textual import on, work
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from . import media
from .model import compact, safe


def _stamp(picture):
    """A tool may rewrite its screenshot in place."""
    try:
        info = os.stat(picture.path)
        return info.st_mtime_ns, info.st_size, info.st_ino
    except OSError:
        return None


def _name(picture):
    return compact(safe(picture.title), 160) or "Image"


class _PictureView(Static):
    """Coalesce reflows and ignore decodes that finish after the user navigates."""

    DEFAULT_CSS = """
    _PictureView {
        width: 1fr; height: 1fr;
        background: #080c1c; content-align: center middle;
    }
    """

    def __init__(self, **kwargs):
        super().__init__(markup=False, **kwargs)
        self.picture = None
        self.request = None
        self.zoom = 1
        self.pan = (0.5, 0.5)
        self.check_after = 0

    def on_resize(self):
        self.show_picture(self.picture)

    def show_picture(self, picture):
        self.picture = picture
        width, height = self.content_size
        if not picture or not width or not height:
            if self.request is not None:
                self.request = None
                self.update("")
            return
        # Pane headers repaint on every spinner tick, even for unchanged images.
        frame = (picture, width, height, self.zoom, self.pan)
        now = time.monotonic()
        if self.request and self.request[0] == frame and now < self.check_after:
            return
        self.check_after = now + 0.45
        request = (frame, _stamp(picture))
        if request != self.request:
            if not self.request or self.request[0][0] != picture:
                self.update("Loading…")
            self.request = request
            self.decode(request)

    @work(exclusive=True)
    async def decode(self, request):
        await asyncio.sleep(0.06)
        picture, width, height, zoom, pan = request[0]
        try:
            preview = await asyncio.to_thread(
                media.preview, picture.path, width, height, zoom=zoom, pan_x=pan[0], pan_y=pan[1]
            )
        except Exception:
            preview = Text("Preview unavailable · V for viewer")
        if request == self.request and self.is_mounted:
            self.update(preview, layout=False)


class InlinePicture(_PictureView):
    """A fixed-height preview outside the scrolling transcript."""

    DEFAULT_CSS = """
    InlinePicture {
        height: 8; max-height: 38%; width: 1fr;
        border-top: solid #495482; border-title-color: #81eeff;
    }
    InlinePicture:hover { border-top: solid #32ffcb; border-title-color: #b8ff52; }
    InlinePicture.collapsed { border: none; }
    """

    def __init__(self, slot):
        super().__init__(id=f"inline-picture-{slot}")
        self.slot = slot
        self._height_budget = None
        self.display = False

    def show_picture(self, picture):
        if picture != self.picture:
            self.display = bool(picture)
            if picture:
                self.border_title = Text(f"Ctrl+G  {_name(picture)}")
                self.tooltip = Text("Open gallery · " + _name(picture))
        if picture and self.is_mounted and hasattr(self.parent, "viewport"):
            # Share space with the transcript without taking its last two rows
            # from short panes, e.g. when a question bar becomes visible.
            room = self.parent.viewport.region.height + self.region.height
            budget = min(8, max(0, room - 2))
            if budget != self._height_budget:
                self._height_budget = budget
                self.styles.height = budget
                self.set_class(budget == 0, "collapsed")
        super().show_picture(picture)

    def on_click(self, event):
        if self.picture and event.button == 1:
            event.stop()
            self.app.action_pane(self.slot)
            self.app.action_menu("gallery")


def _supports_sixel(env):
    """Never probe the terminal by consuming input meant for the editor."""
    if "CODEX_DECK_SIXEL" in env:
        return env["CODEX_DECK_SIXEL"] == "1"
    if env.get("TMUX") or env.get("STY"):
        return False
    return bool(env.get("WT_SESSION")) or env.get("TERM_PROGRAM") in ("WezTerm", "iTerm.app", "foot")


def _write_sixel(driver, data, rows):
    # Never pass arbitrary control sequences from a file or an agent to the terminal.
    if not re.fullmatch(r"\x1bP[0-9;]*q[ -~]+\x1b\\", data):
        return False
    # Use the same serialized output queue as Textual, including its Windows
    # write-size workaround. The gallery is restored by popping this screen.
    sequence = f"\x1b7\x1b[{max(1, rows - 1)};1H\x1b[1J\x1b[H" + data + "\x1b8"
    for start in range(0, len(sequence), 8192):
        driver.write(sequence[start : start + 8192])
    driver.flush()
    return True


class _NativePicture(ModalScreen):
    """Full-screen graphics on request only. Leave the app and agent IO running."""

    DEFAULT_CSS = """
    _NativePicture { background: #060713; }
    _NativePicture Static { dock: bottom; color: #81eeff; height: 1; }
    """
    BINDINGS = [("escape,enter,x", "back", "Gallery")]

    def __init__(self, picture, zoom, pan):
        super().__init__()
        self.picture = picture
        self.zoom = zoom
        self.pan = pan
        self.hint = Static("Rendering Sixel…   Esc  Back", markup=False)

    def compose(self):
        yield self.hint

    def on_resize(self, event):
        self.draw(event.size)

    @work(exclusive=True)
    async def draw(self, size):
        await asyncio.sleep(0.08)
        try:
            data = await asyncio.to_thread(
                media.sixel, self.picture.path, min(size.width * 7, 1200),
                min(max(1, size.height - 3) * 14, 900),
                zoom=self.zoom, pan_x=self.pan[0], pan_y=self.pan[1],
            )
        except Exception:
            data = ""
        if self.app.screen is self and self.size == size:
            self.hint.update("Sixel   ·   Esc  Back to gallery")
            self.call_after_refresh(self.output, data, size)

    def output(self, data, size):
        if self.app.screen is not self or self.size != size:
            return
        driver = getattr(self.app, "_driver", None)
        if not driver or not data or not _write_sixel(driver, data, size.height):
            self.hint.update("No native preview   ·   Esc  Back to gallery")

    def action_back(self):
        self.dismiss()

    def on_click(self):
        self.action_back()


# (action, keys, full button label, narrow button label)
_ACTIONS = [
    ("previous", "left,up", "← Prev", "←"),
    ("next", "right,down", "Next →", "→"),
    ("mark", "space", "Space Mark", "Mark"),
    ("compare", "c", "C Compare", "Pair"),
    ("live", "l", "L Live", "Live"),
    ("out", "minus", "−  Out", "−"),
    ("in", "plus,equals", "+  In", "+"),
    ("fit", "0", "0 Fit", "Fit"),
    ("native", "x", "X Sixel", "Sixel"),
    ("viewer", "v", "V Viewer", "View"),
    ("attach", "a", "A Attach", "Add"),
    ("copy", "y", "Y Copy", "Copy"),
    ("save", "s", "S Save", "Save"),
    ("open", "o", "O Open", "Open"),
    ("close", "escape", "Esc Close", "Esc"),
]


class Gallery(ModalScreen):
    """Follow new frames until the user starts choosing, comparing or zooming."""

    DEFAULT_CSS = """
    Gallery { align: center middle; background: #040516 80%; }
    Gallery #media-box {
        width: 98%; height: 96%; border: round #a26cff;
        background: #10132b; padding: 0 1;
    }
    Gallery #media-info { height: 1; color: #32ffcb; text-style: bold; }
    Gallery #media-hint { height: 1; color: #acbee6; }
    Gallery #media-frames { height: 1fr; }
    Gallery .media-title { height: 1; color: #edf1ff; background: #182145; }
    Gallery #media-pair { margin-left: 1; }
    Gallery #media-controls {
        height: 3; grid-size: 5 3; grid-columns: 1fr; grid-rows: 1; grid-gutter: 0 1;
    }
    Gallery #media-controls Button {
        min-width: 1; width: 1fr; height: 1; padding: 0;
        background: #182145; border: none; color: #81eeff; text-style: none;
    }
    Gallery #media-controls Button.checked { color: #b8ff52; background: #185244; }
    Gallery #media-controls Button:focus, Gallery #media-controls Button:hover {
        background: #49376e; color: #f3ff8e;
    }
    Gallery #media-controls Button:disabled { color: #667395; }
    Gallery.tiny #media-box { width: 100%; height: 100%; border: none; padding: 0; }
    Gallery.tiny #media-controls { grid-gutter: 0 0; }
    """
    BINDINGS = [
        Binding(keys, f"choose('{name}')", priority=True)
        for name, keys, *_ in _ACTIONS
        if name not in ("previous", "next")
    ] + [
        Binding(key, f"navigate('{key}')", priority=True)
        for key in ("left", "right", "up", "down")
    ]

    def __init__(self, pictures, current=None):
        super().__init__()
        self.pictures = pictures
        self.current = current if current in pictures else (pictures[-1] if pictures else None)
        self.live = bool(not pictures or self.current == pictures[-1])
        self.marked = []
        self.compare = False
        self.zoom = 1
        self.pan = (0.5, 0.5)
        self.seen = None
        self.info = Static(id="media-info")
        self.hint = Static(id="media-hint")
        self.left = _PictureView()
        self.right = _PictureView()
        self.title_a = Static(classes="media-title")
        self.title_b = Static(classes="media-title")
        self.pair = Vertical(self.title_b, self.right, id="media-pair")
        self.pair.display = False
        self.buttons = {
            name: Button(label, id="media-" + name)
            for name, _, label, _ in _ACTIONS
        }

    def compose(self):
        with Vertical(id="media-box"):
            yield self.info
            with Horizontal(id="media-frames"):
                yield Vertical(self.title_a, self.left)
                yield self.pair
            yield self.hint
            yield Grid(*self.buttons.values(), id="media-controls")

    def on_mount(self):
        self.sync()
        self.set_interval(0.5, self.sync)

    def on_resize(self, event):
        self.set_class(event.size.width < 60 or event.size.height < 16, "tiny")
        self.sync(force=True)

    def sync(self, force=False):
        latest = self.pictures[-1] if self.pictures else None
        snapshot = tuple(self.pictures)
        if force or self.seen != snapshot:
            self.seen = snapshot
            if self.live or self.current not in self.pictures:
                self.current = latest
            self.marked = [p for p in self.marked if p in self.pictures]
            self.compare &= len(self.pictures) > 1
            self.render_state()
        elif self.app.screen is self:
            for frame in (self.left, self.right):
                if frame.picture:
                    frame.show_picture(frame.picture)

    def other(self):
        if self.compare:
            for item in self.marked:
                if item != self.current:
                    return item
            return self.pictures[self.pictures.index(self.current) - 1]
        return None

    def render_state(self):
        tiny = self.has_class("tiny")
        marked = self.current in self.marked
        count = len(self.pictures)
        title = "Gallery"
        if self.current:
            title += f"   {self.pictures.index(self.current) + 1}/{count}"
        if self.marked:
            title += f"   {len(self.marked)} marked"
        if self.zoom > 1:
            title += f"   {self.zoom}×"
        if self.live:
            title += "   LIVE"
        self.info.update(Text(title, no_wrap=True, overflow="ellipsis"))
        second = self.other()
        self.pair.display = bool(second)
        for frame, caption, picture in (
            (self.left, self.title_a, self.current), (self.right, self.title_b, second)
        ):
            name = "Waiting for the first picture…"
            if picture:
                check = "✓ " if picture in self.marked else ""
                name = f" {check}{_name(picture)}  ·  {compact(safe(picture.source))}"
            caption.update(Text(name, no_wrap=True, overflow="ellipsis"))
            frame.zoom, frame.pan = self.zoom, self.pan
            frame.show_picture(picture)
        for name, _, label, short in _ACTIONS:
            button = self.buttons[name]
            if name == "mark" and marked:
                label, short = "Space Undo", "Undo"
            button.label = short if tiny else label
            button.set_class(
                {"mark": marked, "compare": self.compare, "live": self.live}.get(name, False),
                "checked",
            )
            button.disabled = (
                (not count and name != "close")
                or (count < 2 and name in ("previous", "next", "compare"))
                or (self.zoom == 1 and name in ("fit", "out"))
                or (self.zoom == 4 and name == "in")
                or (name == "native" and not _supports_sixel(os.environ))
            )
        hint = "Arrows pan · 0 fit" if self.zoom > 1 else "Arrows browse · Space marks"
        hint += " · Attach marked images" if self.marked else " · A attaches current"
        self.hint.update(Text(hint, no_wrap=True, overflow="ellipsis"))

    @on(Button.Pressed)
    def press_button(self, event):
        event.stop()
        self.action_choose(event.button.id.removeprefix("media-"))

    def action_navigate(self, key):
        if self.zoom == 1:
            self.action_choose("previous" if key in ("left", "up") else "next")
        else:
            x, y = self.pan
            x += 0.15 * ((key == "right") - (key == "left"))
            y += 0.15 * ((key == "down") - (key == "up"))
            self.pan = (min(1, max(0, x)), min(1, max(0, y)))
            self.render_state()

    def action_choose(self, name):
        if name == "close":
            self.dismiss(None)
            return
        # Work on the frame the user saw. A pending live update may belong to
        # another conversation and must never retarget a click or keystroke.
        if self.current and self.current not in self.pictures:
            self.sync()
            return
        if not self.current or self.buttons[name].disabled:
            return
        if name in ("attach", "viewer", "open", "copy", "save"):
            targets = [self.current]
            if name == "viewer" and self.compare:
                if self.right.picture:
                    targets.append(self.right.picture)
            elif name in ("attach", "viewer") and self.marked:
                targets = self.marked.copy()
            self.dismiss((name, targets))
            return
        if name == "native":
            if self.app.is_headless or not sys.__stdout__ or not sys.__stdout__.isatty():
                self.hint.update("Sixel needs an interactive terminal")
            else:
                self.app.push_screen(_NativePicture(self.current, self.zoom, self.pan))
            return
        self.live = name == "live" and not self.live
        if name in ("previous", "next"):
            position = self.pictures.index(self.current) + (1 if name == "next" else -1)
            self.current = self.pictures[position % len(self.pictures)]
        elif name == "mark":
            if self.current in self.marked:
                self.marked.remove(self.current)
            else:
                self.marked.append(self.current)
        elif name == "compare":
            self.compare = not self.compare
        elif name in ("in", "out"):
            self.zoom += 1 if name == "in" else -1
        elif self.live:
            self.current = self.pictures[-1]
            self.compare = False
        if name in ("fit", "previous", "next", "live"):
            self.zoom = 1
        if self.zoom == 1:
            self.pan = (0.5, 0.5)
        self.render_state()
