"""Saved project selection in a real terminal with synthetic server replies."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launch import Deck
from deck.rpc import CodexError
from textual.widgets import Input


def project(key, name, *paths):
    return {"id": key, "name": name, "roots": [{"path": str(p)} for p in paths]}


class Projects(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.folder = self.base / "checkout & tools"
        self.folder.mkdir()
        self.app = Deck(str(self.base), layout="grid", offline=True)
        self.app.offer_projects = True
        self.e = self.app.engine
        self.e.online = True
        self.p = self.e.board.panes[0]
        self.rows = [project("a", "Example", self.base), project("b", "Mobile", self.folder)]
        self.e.server.call = AsyncMock(side_effect=self.rpc)
        mock = patch("deck.views.web_projects", return_value=[])
        self.web = mock.start()
        self.addCleanup(mock.stop)

    async def rpc(self, method, params, **kwargs):
        if method == "project/list":
            return {"data": self.rows}
        if method == "thread/start":
            return {"thread": {"id": "fresh", "projectId": params.get("projectId"),
                               "cwd": params["cwd"]}}
        if method == "turn/start":
            return {"turn": {"id": "turn"}}
        raise AssertionError(method)

    def calls(self, method):
        return [c.args[1] for c in self.e.server.call.await_args_list if c.args[0] == method]

    async def test_first_send_can_cancel_and_retry(self):
        async with self.app.run_test(size=(133, 40)) as pilot:
            await pilot.press("h", "i", "enter")
            await pilot.pause()
            self.assertIsInstance(self.app.focused, Input)
            await pilot.press("escape")
            self.assertEqual(self.p.draft, "hi")
            self.assertFalse(self.calls("thread/start"))
            await pilot.press("enter", "m", "o", "b", "enter")
            await pilot.pause()
            start, = self.calls("thread/start")
            self.assertEqual(start["projectId"], "b")
            self.assertEqual(start["cwd"], str(self.folder))
            self.assertEqual(self.calls("turn/start")[0]["input"][0]["text"], "hi")
            self.assertEqual(self.p.thread, "fresh")
            self.assertEqual(self.p.draft, "")

    async def test_new_does_not_replace_history_until_selection(self):
        self.p.thread = "old"
        async with self.app.run_test(size=(118, 37)) as pilot:
            await pilot.press("ctrl+n", "escape")
            self.assertIs(self.e.board.panes[0], self.p)
            await pilot.press("ctrl+n", "m", "o", "b", "enter")
            await pilot.pause()
            new = self.e.board.panes[0]
            self.assertIsNot(new, self.p)
            self.assertEqual(new.project_id, "b")
            self.assertEqual(self.p.thread, "old")
            self.assertFalse(new.thread)
            self.assertFalse(self.calls("thread/start"))
            self.assertIn("Mobile", str(self.app.panels[0].meta.content))

    async def test_explicit_project_reserves_idle_pane_and_keeps_draft(self):
        async with self.app.run_test(size=(142, 40)) as pilot:
            await pilot.press("alt+2", "z", "f3", "m", "o", "b", "enter")
            await pilot.pause()
            pane = self.e.board.panes[1]
            self.assertEqual(pane.draft, "z")
            self.assertEqual(pane.project_id, "b")
            await pilot.press("backspace")
            await pilot.pause()
            self.assertFalse(pane.available)
            self.assertNotIn(pane, self.e.board.free())
            self.assertEqual(self.p.cwd, str(self.base))
            await pilot.press("g", "enter")
            await pilot.pause()
            self.assertEqual(len(self.calls("project/list")), 1)
            self.assertEqual(self.calls("thread/start")[0]["projectId"], "b")

    async def test_each_saved_root_is_searchable_and_stale_folder_blocks_send(self):
        self.rows = [project("id", "Tools", self.base, self.folder)]
        async with self.app.run_test(size=(86, 25)) as pilot:
            await pilot.press("f3", *"checkout", "enter")
            await pilot.pause()
            self.assertEqual(self.p.cwd, str(self.folder))
            self.folder.rmdir()
            await pilot.press("x", "enter")
            await pilot.pause()
            self.assertFalse(self.calls("thread/start"))
            self.assertEqual(self.p.draft, "x")

    async def test_picker_refreshes_and_preserves_duplicate_names(self):
        self.rows[1]["name"] = "Example"
        async with self.app.run_test(size=(96, 26)) as pilot:
            await pilot.press("f3", *"example")
            await pilot.pause()
            self.assertEqual(len(self.app.screen.matches), 2)
            await pilot.press("escape")
            self.rows.append(project("c", "New work", self.base))
            await pilot.press("ctrl+n", *"new work", "enter")
            await pilot.pause()
            self.assertEqual(self.e.board.panes[0].project_id, "c")

    async def test_no_saved_projects_manual_folder_still_works(self):
        self.e.server.call.side_effect = CodexError("Unknown method")
        async with self.app.run_test(size=(94, 27)) as pilot:
            await pilot.press("f3")
            await pilot.pause()
            await pilot.click("#other-folder")
            self.app.screen.query_one(Input).value = str(self.folder)
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(self.p.cwd, str(self.folder))
            self.assertFalse(self.p.project_id)
            self.assertTrue(self.p.project_chosen)

    async def test_web_shortcut_is_not_a_local_project(self):
        from deck.library import web_projects
        import follow

        path = "/g/g-p-" + "1" * 32 + "-example/project"
        with patch("deck.library.home_dir", return_value=self.base):
            follow.save({"title": "Remote team", "projectPath": path})
            with self.assertRaises(ValueError):
                follow.save({"title": "Untrusted", "projectPath": "//example.org"})
            self.web.return_value = web_projects()
        with patch("deck.app.webbrowser.open", return_value=True) as browser:
            async with self.app.run_test(size=(115, 33)) as pilot:
                await pilot.press("x", "enter")
                await pilot.pause()
                self.assertTrue(await pilot.click("#web-filter"))
                await pilot.press("enter")
                await pilot.pause()
                browser.assert_called_once_with("https://chatgpt.com" + path)
                self.assertFalse(self.calls("thread/start"))
                self.assertEqual(self.p.draft, "x")

    async def test_resumed_thread_never_opens_picker(self):
        self.p.thread = "old"
        self.p.owned = True
        async with self.app.run_test(size=(120, 34)) as pilot:
            await pilot.press("x", "enter")
            await pilot.pause()
            self.assertFalse(self.calls("project/list"))
            self.assertEqual(self.calls("turn/start")[0]["threadId"], "old")

    async def test_project_list_follows_cursor_and_ignores_duplicates(self):
        self.e.server.call.side_effect = [
            {"data": self.rows[:1], "nextCursor": "page"},
            {"data": self.rows, "nextCursor": "page"},
        ]
        rows = await self.e.server.projects()
        self.assertEqual([p["id"] for p in rows], ["a", "b"])
        self.assertEqual(self.calls("project/list")[1]["cursor"], "page")

    async def test_mismatched_project_does_not_receive_prompt(self):
        self.p.project_id = "expected"
        self.e.server.call.side_effect = [{"thread": {"id": "t", "projectId": "other"}}]
        with self.assertRaises(CodexError):
            await self.e.submit(self.p, "hello")
        self.assertFalse(self.p.thread)
        self.assertFalse(self.calls("turn/start"))
