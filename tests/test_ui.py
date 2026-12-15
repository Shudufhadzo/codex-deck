import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))
from textual import events

from deck.views import Ask, Sessions
from launch import Deck


class UITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)

    def setUp(self):
        self.app = Deck(str(Path.cwd()), layout="grid", commands="compact", offline=True)
        self.app.engine.status = "Connected"
        self.app.engine.online = True

    async def test_independent_inputs(self):
        app = self.app
        async with app.run_test(size=(150, 44)) as pilot:
            for i, letter in enumerate("abcd"):
                self.assertTrue(await pilot.click(f"#draft-{i}"))
                await pilot.press(letter)
            self.assertEqual([p.draft for p in app.engine.board.panes], list("abcd"))
            await pilot.press("alt+2", "z", "tab", "y")
            self.assertEqual([p.draft for p in app.engine.board.panes], ["a", "bz", "cy", "d"])
            await pilot.press("f10")
            self.assertEqual([p.display for p in app.panels], [False, False, True, False])
            await pilot.press("alt+4", "f10")
            self.assertTrue(all(p.display for p in app.panels))
            self.assertIs(app.focused, app.panels[3].editor)
            with patch.object(app.engine, "submit", AsyncMock()) as send:
                await pilot.press("enter")
                await pilot.pause()
                send.assert_awaited_once_with(app.engine.board.panes[3], "d")
                self.assertEqual(app.panels[3].editor.text, "")
                self.assertEqual(app.panels[0].editor.text, "a")

    async def test_rapid_tab_and_type(self):
        app = self.app
        async with app.run_test(size=(80, 25)) as pilot:
            for char in "alpha\tbeta\tgamma\tdelta":
                app.post_message(events.Key("tab" if char == "\t" else char, char))
            await pilot.pause(0.5)
            self.assertEqual(
                [p.draft for p in app.engine.board.panes], ["alpha", "beta", "gamma", "delta"]
            )

    async def test_dialogs(self):
        app = self.app
        with patch("deck.app.write_file") as prefs:
            async with app.run_test(size=(120, 38)) as pilot:
                await pilot.press("f4", "down", "enter")
                self.assertEqual(app.arrangement, "lead")
                await pilot.press("f5", "down", "enter")
                self.assertEqual(app.output_mode, "full")
                self.assertTrue(prefs.called)
                await pilot.press("f6", "down", "enter")
                self.assertEqual(app.engine.board.mode, "solo")
                await pilot.press("f1")
                self.assertIsInstance(app.screen, Ask)
                await pilot.press("escape")
                await pilot.resize_terminal(80, 25)
                await pilot.pause()
                self.assertGreater(app.panels[1].editor.size.width, 18)
                await pilot.press("alt+2", "v", "ctrl+n")
                self.assertIsInstance(app.screen, Ask)
                await pilot.press("enter")
                self.assertEqual(app.panels[1].editor.text, "v")

    async def test_sessions(self):
        app = self.app
        e = app.engine
        e.server.recent = AsyncMock(return_value={"data": [{"id": "abc", "name": "Example"}]})
        e.server.history = AsyncMock(return_value={"data": []})
        async with app.run_test(size=(127, 40)) as pilot:
            await pilot.press("f2")
            await pilot.pause()
            self.assertIsInstance(app.screen, Sessions)
            self.assertEqual(len(app.screen.rows), 1)
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(e.board.panes[0].thread, "abc")
            self.assertFalse(e.board.panes[0].owned)

    async def test_permission_default_and_accept(self):
        app = self.app
        app.engine.board.panes[1].thread = "test"
        app.engine.server.send = AsyncMock()
        async with app.run_test(size=(132, 43)) as pilot:
            for n, decision in enumerate(["decline", "accept"]):
                app.engine.receive(
                    {
                        "id": n,
                        "method": "item/commandExecution/requestApproval",
                        "params": {"threadId": "test", "command": "Get-Location"},
                    }
                )
                await pilot.pause(0.35)
                self.assertIsInstance(app.screen, Ask)
                if n:
                    self.assertTrue(await pilot.click("#answer-0"))
                else:
                    await pilot.press("enter")
                for _ in range(20):
                    await pilot.pause(0.08)
                    if app.engine.server.send.await_count == n + 1:
                        break
                app.engine.server.send.assert_awaited_with(
                    {"id": n, "result": {"decision": decision}}
                )
