"""Interaction checks for live terminal pictures. Uses only synthetic images."""

import asyncio
import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from rich.text import Text
from textual.app import App
from textual.containers import Vertical
from textual.widgets import Static

from deck.gallery import Gallery, InlinePicture, _NativePicture, _supports_sixel, _write_sixel
from deck.media import Picture


def picture(number):
    return Picture(f"sample-{number}.png", f"Screen {number}", "Android")


class Demo(App):
    def compose(self):
        yield Vertical(Static("Transcript"), InlinePicture(3), Static("Draft"), id="pane")

    def action_pane(self, slot):
        self.selected = slot

    def action_menu(self, action):
        self.requested = action

    def review(self, pictures, current=None):
        self.result = "pending"
        gallery = Gallery(pictures, current)
        self.push_screen(gallery, lambda value: setattr(self, "result", value))
        return gallery


class PanePictureTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_image_to_right_draft_in_small_window(self):
        from deck.app import Deck

        asyncio.get_running_loop().set_debug(False)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": folder}))
        path = Path(folder).resolve() / "screen.png"
        # Two by two RGB pixels with different top and bottom rows.
        path.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGP4z8"
            "DAAMIM/4EAAB/uBfsL2WiLAAAAAElFTkSuQmCC"
        ))
        app = Deck(str(path.parent), offline=True)
        pane = app.engine.board.panes[1]
        pane.add({"type": "imageView", "id": "screen", "path": str(path)})
        async with app.run_test(size=(120, 38)) as pilot:
            panel = app.panels[1]
            await pilot.press("alt+2", "f", "i", "x", "alt+1")
            for _ in range(50):
                if "▀" in str(panel.picture.content):
                    break
                await pilot.pause(0.1)
            self.assertIn("▀", str(panel.picture.content))
            self.assertTrue(await pilot.click(panel.picture))
            self.assertIsInstance(app.screen, Gallery)
            self.assertEqual(app.selected, 1)
            await pilot.press("a")
            self.assertEqual(pane.draft, "fix")
            self.assertTrue(path.samefile(pane.attachments[0]["path"]))
            self.assertFalse(app.engine.board.panes[0].attachments)
            await pilot.resize_terminal(90, 23)
            await pilot.pause(0.35)
            self.assertGreaterEqual(panel.viewport.size.height, 2)
            self.assertLess(panel.editor.region.bottom, panel.region.bottom)


class GalleryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Demo()
        self.preview = self.enterContext(patch(
            "deck.gallery.media.preview",
            side_effect=lambda path, w, h, **kwargs: Text(path, style="red on green"),
        ))

    async def test_inline_stable_click_and_clear(self):
        async with self.app.run_test(size=(65, 18)) as pilot:
            inline = self.app.query_one(InlinePicture)
            self.assertFalse(inline.display)
            inline.show_picture(picture(1))
            await pilot.pause(0.2)
            self.assertEqual(inline.content.plain, "sample-1.png")
            self.assertLess(inline.size.height, 8)
            count = self.preview.call_count
            for _ in range(20):
                inline.show_picture(picture(1))
            await pilot.pause(0.12)
            self.assertEqual(self.preview.call_count, count)
            self.assertTrue(await pilot.click(InlinePicture))
            self.assertEqual(self.app.selected, 3)
            self.assertEqual(self.app.requested, "gallery")
            inline.show_picture(picture(2))
            inline.show_picture(None)
            await pilot.pause(0.12)
            self.assertFalse(inline.display)
            self.assertEqual(inline.content, "")

    async def test_live_updates_pause_during_review_then_resume(self):
        pictures = []
        async with self.app.run_test(size=(80, 24)) as pilot:
            gallery = self.app.review(pictures)
            await pilot.pause()
            self.assertTrue(gallery.buttons["attach"].disabled)
            pictures.extend([picture(1), picture(2)])
            gallery.sync()
            await pilot.pause(0.15)
            self.assertEqual(gallery.left.content.plain, picture(2).path)
            await pilot.press("left")
            pictures.append(picture(3))
            gallery.sync()
            self.assertEqual(gallery.current, picture(1))
            await pilot.press("l")
            self.assertEqual(gallery.current, picture(3))
            pictures.clear()
            gallery.sync()
            self.assertIsNone(gallery.current)
            await pilot.press("a", "escape")
            self.assertIsNone(self.app.result)

    async def test_multi_select_compare_zoom_pan_and_attach(self):
        pictures = [picture(1), picture(2), picture(3)]
        async with self.app.run_test(size=(80, 24)) as pilot:
            gallery = self.app.review(pictures, picture(2))
            await pilot.pause()
            await pilot.press("space", "left", "space", "c", "plus", "right")
            await pilot.pause(0.15)
            self.assertEqual(gallery.marked, [picture(2), picture(1)])
            self.assertEqual(gallery.left.picture, picture(1))
            self.assertEqual(gallery.right.picture, picture(2))
            self.assertGreater(gallery.pan[0], 0.5)
            self.assertEqual(self.preview.call_args.kwargs["zoom"], 2)
            self.assertEqual(self.preview.call_args.kwargs["pan_x"], gallery.pan[0])
            await pilot.resize_terminal(42, 13)
            await pilot.press("0")
            self.assertEqual(gallery.zoom, 1)
            self.assertEqual(gallery.pan, (0.5, 0.5))
            self.assertGreater(gallery.left.size.height, 0)
            self.assertGreater(gallery.right.size.width, 0)
            self.assertTrue(await pilot.click("#media-attach"))
            self.assertEqual(self.app.result, ("attach", [picture(2), picture(1)]))

    async def test_compare_opens_pair_in_viewer_and_save_only_focused(self):
        pictures = [picture(1), picture(2)]
        async with self.app.run_test() as pilot:
            self.app.review(pictures)
            await pilot.pause()
            await pilot.press("c", "v")
            self.assertEqual(self.app.result, ("viewer", [picture(2), picture(1)]))
            for key, action in (("s", "save"), ("y", "copy"), ("o", "open")):
                self.app.review(pictures)
                await pilot.pause()
                await pilot.press("space", "left", key)
                self.assertEqual(self.app.result, (action, [picture(1)]))

    async def test_native_screen_renders_after_resize_and_returns(self):
        with patch("deck.gallery.media.sixel", return_value="\x1bPq?\x1b\\") as encode:
            async with self.app.run_test(size=(100, 30)) as pilot:
                self.app.push_screen(_NativePicture(picture(1), 2, (0.3, 0.7)))
                await pilot.pause(0.2)
                encode.assert_called_with(
                    picture(1).path, 700, 378, zoom=2, pan_x=0.3, pan_y=0.7
                )
                await pilot.resize_terminal(70, 22)
                await pilot.pause(0.2)
                self.assertEqual(encode.call_args.args[1:], (490, 266))
                await pilot.press("escape")
                self.assertEqual(len(self.app.screen_stack), 1)

    def test_native_is_guarded_against_unsupported_terminals_and_controls(self):
        self.assertFalse(_supports_sixel({}))
        self.assertTrue(_supports_sixel({"WT_SESSION": "1"}))
        self.assertFalse(_supports_sixel({"WT_SESSION": "1", "TMUX": "1"}))
        self.assertFalse(_supports_sixel({"WT_SESSION": "1", "CODEX_DECK_SIXEL": "0"}))
        self.assertTrue(_supports_sixel({"CODEX_DECK_SIXEL": "1"}))
        output = Mock()
        self.assertFalse(_write_sixel(output, "\x1bPq?\x1b]52;c;bad\a\x1b\\", 20))
        output.write.assert_not_called()
        data = "\x1bPq" + "?" * 9000 + "\x1b\\"
        self.assertTrue(_write_sixel(output, data, 20))
        chunks = [call.args[0] for call in output.write.call_args_list]
        self.assertTrue(all(len(chunk) <= 8192 for chunk in chunks))
        self.assertIn(data, "".join(chunks))
        output.flush.assert_called_once()
