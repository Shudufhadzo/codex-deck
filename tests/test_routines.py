"""No live agent or saved account is needed to exercise roles, workflows and goals."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "vendor")]

from deck.routines import ROLES, WORKFLOWS, TemplateEditor, templates
from deck.rpc import CodexError
from launch import Deck
from textual.widgets import TextArea


class Routines(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"LOCALAPPDATA": directory.name})
        env.start()
        self.addCleanup(env.stop)
        self.app = Deck(directory.name, offline=True)
        self.app.notice = Mock()
        self.e = self.app.engine
        self.e.online = True
        self.rpc = self.e.server.call = AsyncMock(return_value={"goal": None})
        self.pane = self.e.board.panes[0]
        self.pane.thread = "review-chat"
        self.pane.owned = True

    async def test_roles_and_workflows_preserve_attachments_and_text(self):
        self.pane.attachments.append({"type": "text", "text": "reference"})
        async with self.app.run_test(size=(120, 35)) as pilot:
            await pilot.press("a", "b")
            await self.app.perform_menu("role", 0, "QA")
            await self.app.perform_menu("workflow", 0, "review")
            await self.app.perform_menu("workflow", 1, "release")
            await pilot.pause()
            self.assertTrue(self.pane.draft.startswith("ab\n\n" + ROLES["qa"]))
            self.assertIn("Review the current changes", self.pane.draft)
            self.assertNotIn("/team", self.pane.draft)
            self.assertNotIn("/team", self.e.board.panes[1].draft)
            self.assertEqual(self.pane.draft, self.app.panels[0].editor.text)
            self.assertEqual(len(self.pane.attachments), 1)
            self.rpc.assert_not_awaited()

    async def test_multiline_saved_prompt_and_team_template_are_drafts_only(self):
        text = "Trace the error.\nVerify recovery."
        async with self.app.run_test(size=(104, 32)) as pilot:
            self.app.menu("workflow", 0, "save reproduction")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, TemplateEditor)
            self.app.screen.query_one(TextArea).load_text(text)
            await pilot.press("ctrl+s")
            await pilot.pause()
            self.assertEqual(templates(), {"reproduction": text})
            await self.app.perform_menu("workflow", 1, "reproduction")
            await self.app.perform_menu("workflow", 0, "review")
            self.assertEqual(self.e.board.panes[1].draft, text)
            self.assertEqual(self.pane.draft, WORKFLOWS["review"][1])
            self.assertTrue(self.pane.draft.startswith("/team 3 "))
            self.rpc.assert_not_awaited()

    async def test_cancel_secret_detection_and_stale_recipient(self):
        self.app.dialog = AsyncMock(side_effect=[None, "password=example", "line one\nline two", False, True])
        await self.app.routine_menu("workflow", self.pane, "save first")
        with self.assertRaises(CodexError):
            await self.app.routine_menu("workflow", self.pane, "save second")
        self.assertEqual(templates(), {})
        await self.app.routine_menu("workflow", self.pane, "save saved")
        await self.app.routine_menu("workflow", self.pane, "delete saved")
        self.assertIn("saved", templates())
        await self.app.routine_menu("workflow", self.pane, "delete saved")
        self.assertEqual(templates(), {})
        self.e.board.empty(0)
        with self.assertRaises(CodexError):
            await self.app.routine_menu("role", self.pane, "designer")
        self.rpc.assert_not_awaited()

    async def test_budgeted_goal_starts_paused_and_checks_acknowledgement(self):
        self.app.dialog = AsyncMock(return_value=True)
        goal = {"objective": "Check all reports", "status": "paused", "tokenBudget": 4000,
                "threadId": self.pane.thread}
        self.rpc.side_effect = [{"goal": None}, {"goal": None}, {"goal": goal}]
        await self.app.routine_menu("goal", self.pane, "set --budget 4000 Check all reports")
        self.assertEqual([c.args[0] for c in self.rpc.await_args_list],
                         ["thread/goal/get", "thread/goal/get", "thread/goal/set"])
        self.assertEqual(self.rpc.await_args.args[1], {**goal, "origin": "user"})
        self.assertIn("paused", self.app.notice.call_args.args[0])

    async def test_invalid_budget_and_unsupported_runtime_never_set(self):
        for value in ("-1", "1e3", "0", "1.1"):
            with self.assertRaises(CodexError):
                await self.app.routine_menu("goal", self.pane, f"set --budget {value} objective")
        self.rpc.side_effect = CodexError("Method unavailable")
        with self.assertRaisesRegex(CodexError, "unavailable"):
            await self.app.routine_menu("goal", self.pane, "set objective")
        self.assertTrue(all(call.args[0] == "thread/goal/get" for call in self.rpc.await_args_list))

    async def test_external_and_stale_threads_never_receive_goal_changes(self):
        self.app.dialog = AsyncMock(return_value=True)
        self.pane.owned = False
        with self.assertRaises(CodexError):
            await self.app.routine_menu("goal", self.pane, "set goal")
        self.pane.owned = True
        self.rpc.side_effect = [{"goal": None}, {"goal": {"threadId": "review-chat", "status": "active"}}]
        with self.assertRaisesRegex(CodexError, "goal changed"):
            await self.app.routine_menu("goal", self.pane, "set goal")
        self.assertTrue(all(call.args[0] == "thread/goal/get" for call in self.rpc.await_args_list))

    async def test_reviewed_resume_uses_current_thread_without_sending_any_turn(self):
        goal = {"threadId": "review-chat", "objective": "Verify", "status": "paused"}
        self.rpc.side_effect = [{"goal": goal}] * 3 + [{"goal": {**goal, "status": "active"}}]
        self.app.dialog = AsyncMock(side_effect=[False, True])
        await self.app.routine_menu("goal", self.pane, "resume")
        self.rpc.assert_awaited_once()
        await self.app.routine_menu("goal", self.pane, "resume")
        self.assertEqual(self.rpc.await_args.args, (
            "thread/goal/set", {"threadId": "review-chat", "status": "active", "origin": "user"}
        ))
