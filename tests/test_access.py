"""Permissions belong to the selected folder, never to the visual pane number."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launch import Deck
from deck.rpc import CodexError
from deck.views import Ask, Choose


class Access(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.other = self.root / "subproject"
        self.other.mkdir()
        self.app = Deck(str(self.root), offline=True)
        self.engine = self.app.engine
        self.engine.online = True
        self.pane = self.engine.board.panes[0]
        self.engine.server.history = AsyncMock(return_value={"data": []})
        self.engine.server.call = AsyncMock(side_effect=self.rpc)
        self.defaults = {"sandbox": {"type": "workspaceWrite", "writableRoots": [str(self.root)]},
                         "approvalPolicy": "on-request"}

    async def rpc(self, method, params, **kwargs):
        if method in ("thread/start", "thread/resume", "thread/fork"):
            return {**self.defaults, "thread": {"id": params.get("threadId", "new")
                    if method != "thread/fork" else "fork", "cwd": str(self.root)}}
        if method == "turn/start":
            return {"turn": {"id": "active"}}
        raise AssertionError(method)

    def params(self, method):
        return [c.args[1] for c in self.engine.server.call.await_args_list if c.args[0] == method][-1]

    def assert_inherited(self, method):
        for param in ("sandbox", "approvalPolicy", "permissions", "sandboxPolicy", "approvalsReviewer"):
            self.assertNotIn(param, self.params(method))

    async def test_native_defaults_on_new_resume_and_fork(self):
        self.defaults = {"approvalPolicy": "never", "sandbox": {"type": "dangerFullAccess"}}
        await self.engine.submit(self.pane, "hello")
        self.assert_inherited("thread/start")
        self.assert_inherited("turn/start")
        self.assertIn("Full Access", self.engine.access_label(self.pane))
        self.pane.turn = ""
        self.pane.owned = False
        await self.engine.submit(self.pane, "again")
        self.assert_inherited("thread/resume")
        self.assert_inherited("turn/start")
        self.pane.turn = ""
        await self.engine.fork(self.pane, "branch")
        self.assert_inherited("thread/fork")
        self.assert_inherited("turn/start")

    async def test_preview_is_folder_specific_and_never_overrides_server(self):
        e, p = self.engine, self.pane
        e.server.call.side_effect = [{"config": {"sandbox_mode": "danger-full-access"}}]
        await e.read_access(p.cwd)
        self.assertEqual(self.params("config/read")["cwd"], p.cwd)
        self.assertIn("Full Access", e.access_label(p))
        e.board.panes[1].cwd = str(self.other)
        self.assertNotIn("Full Access", e.access_label(e.board.panes[1]))
        e.server.call.side_effect = self.rpc
        await e.submit(p, "test")
        self.assert_inherited("turn/start")
        self.assertIn("Workspace", e.access_label(p))

    async def test_manual_modes_on_resume_and_fork(self):
        e, p = self.engine, self.pane
        p.thread = "saved"
        await self.app.perform_menu("access", 0, "workspace")
        await e.submit(p, "first")
        self.assertEqual(self.params("turn/start")["sandboxPolicy"]["type"], "workspaceWrite")
        self.assertEqual(self.params("turn/start")["approvalPolicy"], "on-request")
        p.turn = ""
        e.set_access(p, "full")
        await e.fork(p, "continue")
        self.assertEqual(self.params("turn/start")["sandboxPolicy"]["type"], "dangerFullAccess")
        self.assertEqual(self.params("turn/start")["approvalPolicy"], "never")

    async def test_folder_scope_and_restore_on_existing_thread(self):
        e, p = self.engine, self.pane
        await e.submit(p, "before")
        p.turn = ""
        e.set_access(p, "full")
        self.assertEqual(e.access_mode(e.board.panes[1]), "full")
        e.board.panes[1].cwd = str(self.other)
        self.assertEqual(e.access_mode(e.board.panes[1]), "inherit")
        await e.submit(p, "after")
        turn = self.params("turn/start")
        self.assertEqual(turn["sandboxPolicy"], {"type": "dangerFullAccess"})
        self.assertEqual(turn["approvalPolicy"], "never")
        with self.assertRaises(CodexError):
            e.set_access(p, "inherit")
        p.turn = ""
        e.set_access(p, "inherit")
        await e.submit(p, "revert")
        self.assertEqual(self.params("turn/start")["sandboxPolicy"], self.defaults["sandbox"])
        self.assertEqual(self.params("turn/start")["approvalPolicy"], "on-request")
        p.turn = ""
        await e.submit(p, "native")
        self.assert_inherited("turn/start")

    async def test_restore_named_profile_and_granular_rules(self):
        self.defaults.update(activePermissionProfile={"id": "custom"},
                             approvalPolicy={"granular": {"rules": True}})
        self.engine.set_access(self.pane, "full")
        await self.engine.submit(self.pane, "first")
        self.pane.turn = ""
        self.engine.set_access(self.pane, "inherit")
        await self.engine.submit(self.pane, "second")
        turn = self.params("turn/start")
        self.assertEqual(turn["permissions"], "custom")
        self.assertNotIn("sandboxPolicy", turn)
        self.assertEqual(turn["approvalPolicy"], self.defaults["approvalPolicy"])

    async def test_locked_launch_applies_on_resume_and_fork(self):
        e, p = self.engine, self.pane
        e.read_only = True
        with self.assertRaises(CodexError):
            e.set_access(p, "full")
        p.thread = "saved"
        await e.submit(p, "review")
        self.assertEqual(self.params("thread/resume")["sandbox"], "read-only")
        p.turn = ""
        await e.fork(p, "review again")
        self.assertEqual(self.params("thread/fork")["sandbox"], "read-only")
        self.assertEqual(self.params("turn/start")["sandboxPolicy"]["type"], "readOnly")
        self.assertEqual(self.params("turn/start")["approvalPolicy"], "never")

    async def test_unconfirmed_folder_never_runs_with_override(self):
        self.defaults["cwd"] = str(self.other)
        self.engine.set_access(self.pane, "full")
        with self.assertRaises(CodexError):
            await self.engine.submit(self.pane, "stop")
        self.assertEqual(self.engine.server.call.await_count, 1)

    async def test_denied_override_does_not_retry_or_accept_requests(self):
        self.engine.set_access(self.pane, "full")
        self.engine.server.call.side_effect = [
            {**self.defaults, "thread": {"id": "t"}}, CodexError("restricted by policy")
        ]
        with self.assertRaisesRegex(CodexError, "restricted by policy"):
            await self.engine.submit(self.pane, "hello")
        self.assertEqual(self.engine.server.call.await_count, 2)
        self.assertFalse(self.pane.busy)

    async def test_menu_confirmation_draft_and_reset(self):
        async with self.app.run_test(size=(110, 32)) as pilot:
            await pilot.press("x", "f11")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Choose)
            await pilot.press("end", "enter")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Ask)
            await pilot.press("enter")
            self.assertEqual(self.engine.access_mode(self.pane), "inherit")
            self.assertTrue(await pilot.click("#bar-access"))
            await pilot.press("end", "enter")
            await pilot.pause()
            self.assertTrue(await pilot.click("#answer-0"))
            await pilot.pause()
            self.assertEqual(self.engine.access_mode(self.pane), "full")
            self.assertIn("Full Access", str(self.app.bottom.content))
            await pilot.press("f11", "home", "enter")
            await pilot.pause()
            self.assertEqual(self.engine.access_mode(self.pane), "inherit")
            self.assertEqual(self.pane.draft, "x")
            self.engine.server.call.assert_not_awaited()
