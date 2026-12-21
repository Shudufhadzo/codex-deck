"""Cross-component checks. No account changes or real agent turns."""

import asyncio
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "vendor")]

from deck.app import Deck
from deck.commands import Picker, public_result
from deck.compose import attachment
from deck.gallery import Gallery
from deck.media import Picture
from deck.rpc import CodexError
from deck.views import Ask, transcript

PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGP4z8"
       "DAAMIM/4EAAB/uBfsL2WiLAAAAAElFTkSuQmCC")


class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch("deck.compose.home_dir", return_value=self.root))
        self.app = Deck(str(self.root), layout="grid", offline=True)
        self.engine = self.app.engine
        self.pane = self.engine.board.panes[0]
        self.pane.thread = "lead"
        self.pane.owned = True
        self.engine.online = True
        self.engine.server.call = AsyncMock()

    async def test_account_check_precedes_offline_model_catalog(self):
        self.engine.server.connect = AsyncMock()
        self.engine.server.call.return_value = {"requiresOpenaiAuth": True, "account": None}
        await self.engine.connect()
        self.assertTrue(self.engine.needs_login)
        self.assertFalse(self.engine.online)
        self.engine.server.call.assert_awaited_once_with("account/read", {"refreshToken": False}, timeout=10)
        with self.assertRaisesRegex(CodexError, "login"):
            await self.engine.submit(self.pane, "never sent")
        self.app.dialog = AsyncMock(return_value=True)
        self.engine.server.call.return_value = {"type": "chatgpt", "authUrl": "https://auth.openai.com.invalid/"}
        with patch("deck.app.webbrowser.open") as browser, self.assertRaises(CodexError):
            await self.app.perform_menu("login", 0)
        browser.assert_not_called()
        self.engine.server.call.return_value = {"type": "chatgpt", "authUrl": "https://auth.openai.com/example"}
        with patch("deck.app.webbrowser.open", return_value=True) as browser:
            await self.app.perform_menu("login", 0)
        browser.assert_called_once()

    async def test_media_live_and_reopened_without_base64_in_the_feed(self):
        item = {"id": "demo", "type": "agentMessage",
                "text": f"Before ![card](data:image/png;base64,{PNG}) after"}
        self.engine.receive({"method": "item/completed", "params": {"threadId": "lead", "item": item}})
        self.app.scan_media()
        await asyncio.gather(*self.engine.tasks)
        self.assertEqual(len(self.app.pictures), 1)
        self.assertEqual(Path(self.pane.picture.path).read_bytes(), base64.b64decode(PNG))
        for text in (transcript(self.pane, "full", "auto").plain, public_result(item)[1]):
            self.assertIn("Before", text)
            self.assertIn("after", text)
            self.assertNotIn(PNG, text)
        other = self.engine.board.panes[1]
        other.name = "QA"
        other.thread = "helper"
        self.engine.server.call.return_value = {"result": PNG}
        other.load_history({"data": [{"id": "t1", "status": "completed", "items": [
            {"id": "generated", "type": "imageGeneration", "fileId": "stored", "status": "completed"}
        ]}]})
        self.app.scan_media()
        await asyncio.gather(*self.engine.tasks)
        self.assertIn("QA", other.picture.source)
        self.assertEqual(self.engine.server.call.await_args.args[1], {
            "threadId": "helper", "turnId": "t1", "itemId": "generated", "index": 0,
        })
        self.assertEqual(len(self.app.pictures), 2)

    async def test_compose_steer_and_start_with_multiple_attachments(self):
        image = self.root / "test.png"
        image.write_bytes(base64.b64decode(PNG))
        parts = [attachment(str(image), self.root), attachment(str(self.root), self.root)]
        self.engine.ensure_session = AsyncMock()
        self.engine.server.call.return_value = {"turn": {"id": "working", "status": "inProgress"}}
        await self.engine.submit(self.pane, "first", inputs=parts)
        self.assertEqual(self.engine.server.call.await_args.args[0], "turn/start")
        self.assertEqual(self.engine.server.call.await_args.args[1]["input"][1:], parts)
        self.pane.turn = "working"
        await self.engine.submit(self.pane, "steer", inputs=parts)
        self.assertEqual(self.engine.server.call.await_args.args[0], "turn/steer")
        self.assertEqual(self.engine.server.call.await_args.args[1]["input"][1:], parts)
        self.assertEqual(self.engine.server.call.await_args.args[1]["expectedTurnId"], "working")

    async def test_changed_attachment_preserves_draft_and_blocks_dispatch(self):
        image = self.root / "image.png"
        image.write_bytes(base64.b64decode(PNG))
        self.engine.submit = AsyncMock()
        self.app.notice = Mock()
        self.app.add_parts(self.pane, [attachment(str(image), self.root)])
        self.pane.draft = "review"
        image.write_bytes(b"changed")
        await self.app.dispatch(self.pane, "review")
        self.engine.submit.assert_not_awaited()
        self.assertEqual(self.pane.draft, "review")
        self.assertEqual(len(self.pane.attachments), 1)
        self.assertIn("changed", self.app.notice.call_args.args[0])

    async def test_palette_keeps_draft_and_canceled_assignment(self):
        async with self.app.run_test(size=(96, 30)) as pilot:
            await pilot.press("a", "ctrl+k")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Picker)
            await pilot.press("n", "a", "m", "e", "enter")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Ask)
            await pilot.press("q", "a", "enter")
            await pilot.pause()
            self.assertEqual(self.pane.name, "qa")
            self.assertEqual(self.pane.draft, "a")
            for cmd in ("assign", "broadcast"):
                draft = "/" + cmd + " check once"
                self.app.panels[0].editor.load_text(draft)
                await pilot.pause()
                await pilot.press("enter", "escape")
                await pilot.pause()
                self.assertEqual(self.pane.draft, draft)
                self.assertEqual(self.app.panels[0].editor.text, draft)
            self.engine.server.call.assert_not_awaited()

    async def test_gallery_action_targets_the_displayed_picture(self):
        first = Picture("a.png", "First", "QA")
        second = Picture("b.png", "Second", "API")
        pictures = [first]
        gallery = Gallery(pictures)
        async with self.app.run_test(size=(112, 34)) as pilot:
            result = []
            self.app.push_screen(gallery, result.append)
            await pilot.pause()
            self.assertEqual(gallery.left.picture, first)
            pictures.append(second)
            gallery.action_choose("attach")
            await pilot.pause()
            self.assertEqual(result, [("attach", [first])])

    async def test_tools_are_discoverable_without_invoking_them(self):
        self.engine.server.call.return_value = {
            "data": [{"name": "test", "tools": {"read": {"description": "Read fixture"}}}]
        }
        self.app.dialog = AsyncMock(side_effect=[("test", "read", {"description": "Read fixture"}), True])
        await self.app.perform_menu("tools", 0)
        self.assertEqual(self.engine.server.call.await_count, 1)
        self.assertEqual(self.engine.server.call.await_args.args[0], "mcpServerStatus/list")
        self.assertIn("test/read", self.pane.attachments[0]["text"])
