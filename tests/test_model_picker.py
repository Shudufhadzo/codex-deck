"""Model selection must commit one valid pair to exactly one pane."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))
from deck.engine import Engine
from deck.rpc import CodexError
from deck.views import ModelPicker
from launch import Deck

ASTRA = "gpt-6.3-astra"
SOL = "gpt-6.2-sol"


def row(model, levels, default):
    return {
        "model": model,
        "displayName": model.upper(),
        "defaultReasoningEffort": default,
        "supportedReasoningEfforts": [
            {"reasoningEffort": name, "description": "Use " + name} for name in levels
        ],
    }


CATALOG = [
    row(ASTRA, ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"], "medium"),
    row(SOL, ["low", "medium", "high", "xhigh"], "low"),
    row("light", ["low", "medium"], "medium"),
]


class PairTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Deck(str(Path.cwd()), layout="grid", offline=True)
        self.e = self.app.engine
        self.e.online = True
        self.e.configure_models(CATALOG)

    def settings(self, slot=0):
        pane = self.e.board.panes[slot]
        return pane.model or self.e.default_model, pane.effort

    async def test_default_and_fresh_panes(self):
        self.assertEqual([self.settings(i) for i in range(4)], [(ASTRA, "high")] * 4)
        await self.app.perform_menu("model", 2, SOL + " low")
        self.assertEqual(self.settings(2), (SOL, "low"))
        self.e.board.empty(2)
        self.assertEqual(self.settings(2), (ASTRA, "high"))

    async def test_keyboard_pair_escape_then_apply(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await pilot.press("alt+2", "x", "f7")
            screen = self.app.screen
            self.assertIsInstance(screen, ModelPicker)
            self.assertEqual((screen.spec.name, screen.effort), (ASTRA, "high"))
            await pilot.press("down", "right", "up")
            self.assertEqual((screen.spec.name, screen.effort), (SOL, "medium"))
            self.assertEqual(self.settings(1), (ASTRA, "high"))
            await pilot.press("escape")
            self.assertEqual(self.settings(1), (ASTRA, "high"))
            await pilot.press("f7", "down", "right", "up", "enter")
            self.assertEqual(self.settings(1), (SOL, "medium"))
            self.assertEqual(self.settings(), (ASTRA, "high"))
            self.assertEqual(self.e.board.panes[1].draft, "x")
            self.assertIs(self.app.focused, self.app.panels[1].editor)

    async def test_mouse_pair_and_cancel(self):
        async with self.app.run_test(size=(124, 38)) as pilot:
            await pilot.press("f7")
            await pilot.pause(0.2)
            self.assertTrue(await pilot.click("#pair-models", offset=(3, 1)))
            self.assertTrue(await pilot.click("#pair-levels", offset=(3, 0)))
            self.assertEqual(self.settings(), (ASTRA, "high"))
            self.assertTrue(await pilot.click("#pair-apply"))
            await pilot.pause(0.25)
            self.assertEqual(self.settings(), (SOL, "low"))
            await pilot.press("f7")
            await pilot.pause(0.2)
            self.assertTrue(await pilot.click("#pair-models", offset=(3, 0)))
            self.assertTrue(await pilot.click("#pair-cancel"))
            await pilot.pause(0.25)
            self.assertEqual(self.settings(), (SOL, "low"))

    async def test_levels_change_with_model(self):
        async with self.app.run_test(size=(100, 31)) as pilot:
            await pilot.press("f7", "right", "end")
            self.assertEqual(self.app.screen.effort, "persistent")
            await pilot.press("left", "down")
            self.assertEqual(self.app.screen.effort, "low")
            self.assertEqual(self.app.screen.levels.option_count, 4)
            await pilot.press("down", "right", "end", "enter")
            self.assertEqual(self.settings(), ("light", "medium"))

    async def test_slash_commands_validate_both_before_writing(self):
        await self.app.perform_menu("model", 0, ASTRA + " persistent")
        self.assertEqual(self.settings(), (ASTRA, "persistent"))
        with self.assertRaises(ValueError):
            await self.app.perform_menu("model", 0, SOL + " persistent")
        self.assertEqual(self.settings(), (ASTRA, "persistent"))
        await self.app.perform_menu("model", 0, SOL)
        self.assertEqual(self.settings(), (SOL, "low"))
        await self.app.perform_menu("effort", 0, "high")
        self.assertEqual(self.settings(), (SOL, "high"))
        with self.assertRaises(ValueError):
            await self.app.perform_menu("effort", 0, "ultra")
        self.assertEqual(self.settings(), (SOL, "high"))
        self.e.board.panes[0].child = True
        with self.assertRaises(CodexError):
            await self.app.perform_menu("model", 0, ASTRA + " medium")

    async def test_startup_override_and_unsupported_default(self):
        e = Engine(".", self.fail, self.fail, default_model=SOL, effort="low")
        e.configure_models(CATALOG)
        self.assertEqual((e.default_model, e.board.empty(0).effort), (SOL, "low"))
        e = Engine(".", lambda _: None, self.fail)
        e.configure_models([CATALOG[-1]])
        self.assertEqual((e.default_model, e.board.empty(0).effort), ("light", "medium"))

    async def test_new_and_existing_turn_send_pair(self):
        engine = self.e
        engine.server.call = AsyncMock(
            side_effect=[
                {"thread": {"id": "one"}, "model": ASTRA},
                {"turn": {"id": "a"}},
                {"turn": {"id": "b"}},
            ]
        )
        pane = engine.board.panes[0]
        await engine.submit(pane, "one")
        pane.turn = ""
        await self.app.perform_menu("model", 0, SOL + " low")
        await engine.submit(pane, "two")
        turns = [c.args[1] for c in engine.server.call.await_args_list if c.args[0] == "turn/start"]
        self.assertEqual(
            [(t["model"], t["effort"]) for t in turns], [(ASTRA, "high"), (SOL, "low")]
        )
