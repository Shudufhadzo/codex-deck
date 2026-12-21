"""Exercise routing and restore against an isolated profile and simulated app server."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from deck.library import home_dir
from deck.model import PaneState
from deck.rpc import CodexError
from deck.views import Ask
from deck.workflow import Recipients, snapshot, workspaces
from launch import Deck


class Workflows(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = folder.name
        env = patch.dict(os.environ, {"LOCALAPPDATA": self.path})
        env.start()
        self.addCleanup(env.stop)
        self.app = Deck(self.path, offline=True)
        self.app.notice = Mock()
        self.e = self.app.engine
        self.e.online = True
        self.p = self.e.board.panes[0]
        self.p.name, self.p.thread, self.p.owned = "Review", "lead", True
        self.e.server.call = AsyncMock(return_value={"turn": {"id": "next"}})
        self.e.server.history = AsyncMock(return_value={"data": []})

    def start(self):
        self.e.receive({"method": "turn/started", "params": {
            "threadId": "lead", "turn": {"id": "initial"},
        }})

    async def complete(self, turn="initial", status="completed"):
        self.e.receive({"method": "turn/completed", "params": {
            "threadId": "lead", "turn": {"id": turn, "status": status},
        }})
        if self.e.tasks:
            await asyncio.gather(*self.e.tasks)

    async def test_queue_waits_for_exact_turn_then_sends_once_in_order(self):
        self.start()
        image = Path(self.path) / "example.png"
        image.write_bytes(b"sample")
        self.p.attachments.append({"type": "localImage", "path": str(image)})
        await self.app.workflow_menu("queue", 0, "Check this")
        self.assertFalse(self.p.attachments)
        self.app.queue_next(self.p, "Review again")
        self.p.draft = "Separate draft"
        await self.complete("other")
        self.e.server.call.assert_not_called()
        await self.complete()
        await self.complete()
        self.e.server.call.assert_awaited_once()
        method, params = self.e.server.call.await_args.args
        self.assertEqual((method, params["threadId"]), ("turn/start", "lead"))
        self.assertEqual(params["input"][0]["text"], "Check this")
        self.assertIn({"type": "localImage", "path": str(image)}, params["input"])
        self.assertEqual(self.app.queue_count(), 1)
        await self.complete("next")
        self.assertEqual(self.e.server.call.await_count, 2)
        self.assertEqual(self.app.queue_count(), 0)
        self.assertEqual(self.p.draft, "Separate draft")

    async def test_replaced_media_does_not_send(self):
        self.start()
        image = Path(self.path) / "screen.png"
        image.write_bytes(b"first")
        self.app.queue_next(self.p, "Inspect", [{"type": "localImage", "path": str(image)}])
        image.write_bytes(b"second")
        await self.complete()
        self.e.server.call.assert_not_awaited()
        self.assertEqual(self.app.follow_ups[0].state, "Held")

    async def test_failed_interrupted_external_and_disconnected_do_not_dispatch(self):
        with self.assertRaises(CodexError):
            self.app.queue_next(self.p, "idle")
        self.start()
        self.p.owned = False
        with self.assertRaises(CodexError):
            self.app.queue_next(self.p, "external")
        self.p.owned = True
        for status in ("failed", "interrupted"):
            self.start()
            self.app.queue_next(self.p, "do not send")
            await self.complete(status=status)
        self.start()
        self.app.queue_next(self.p, "disconnected")
        self.e.receive({"method": "deck/disconnected", "params": {"reason": "offline"}})
        self.e.online = self.p.owned = True
        self.start()
        await self.complete()
        self.e.server.call.assert_not_awaited()
        self.assertEqual(self.app.queue_count(), 3)

    async def test_unconfirmed_send_needs_explicit_retry(self):
        self.start()
        self.app.queue_next(self.p, "check this")
        self.e.server.call.side_effect = TimeoutError("delivery unknown")
        await self.complete()
        self.assertEqual(self.app.queue_count(), 1)
        entry, = self.app.follow_ups
        self.assertIn("Unconfirmed", entry.state)
        self.e.server.call.side_effect = None
        self.app.dialog = AsyncMock(side_effect=[entry, "retry", False, entry, "retry", True])
        await self.app.workflow_menu("queue", 0)
        self.e.server.call.assert_awaited_once()
        await self.app.workflow_menu("queue", 0)
        self.assertEqual(self.e.server.call.await_count, 2)
        self.assertFalse(self.app.queue_count())

    async def test_edit_cancel_and_access_change(self):
        self.start()
        self.app.queue_next(self.p, "first")
        self.app.queue_next(self.p, "second")
        first, second = self.app.follow_ups
        self.app.dialog = AsyncMock(side_effect=[first, "edit", "revised", second, "cancel"])
        await self.app.workflow_menu("queue", 0)
        await self.app.workflow_menu("queue", 0)
        self.assertEqual([item.text for item in self.app.follow_ups], ["revised"])
        self.e.folder_access[Path(self.path)] = "full"
        await self.complete()
        self.e.server.call.assert_not_awaited()
        self.assertEqual(first.state, "Held")

    async def test_helper_replaced_during_parent_turn_never_gets_old_instruction(self):
        self.start()
        helper = self.e.board.attach_agent({"id": "qa", "parentThreadId": "lead"})
        self.app.queue_next(helper, "Recheck device")
        self.e.board.panes[helper.slot] = PaneState(helper.slot, self.path, thread="other")
        await self.complete()
        self.e.server.call.assert_not_awaited()

    async def test_finishing_during_edit_holds_entire_sequence(self):
        self.start()
        self.app.queue_next(self.p, "first")
        self.app.queue_next(self.p, "second")
        first = self.app.follow_ups[0]

        async def choices(screen):
            if isinstance(screen, Ask):
                await self.complete()
                return "revised"
            return "edit" if screen.options[0][0] == "edit" else first

        self.app.dialog = choices
        await self.app.workflow_menu("queue", 0)
        self.e.server.call.assert_not_awaited()
        self.assertEqual(first.text, "revised")
        self.assertEqual([f.state for f in self.app.follow_ups], ["Held", "Held"])

    async def test_broadcast_keeps_target_after_display_order_changes(self):
        qa, api = self.e.board.panes[1:3]
        qa.name, qa.thread, qa.owned = "QA", "thread-qa", True
        api.name, api.thread, api.owned = "API", "thread-api", True

        async def choose(screen):
            if isinstance(screen, Recipients):
                api.pinned = True
                return [1]
            return True

        self.app.dialog = choose
        await self.app.workflow_menu("broadcast", 0, "review")
        self.assertEqual(self.e.board.display_order()[1], 2)
        self.assertEqual(self.e.server.call.await_args.args[1]["threadId"], "thread-qa")

    async def test_broadcast_review_groups_helpers_without_duplicate_lead_turns(self):
        for ident in ("qa", "web"):
            self.e.board.attach_agent({"id": ident, "parentThreadId": "lead"})
        self.app.dialog = AsyncMock(side_effect=[[1, 2], False, [1, 2], True])
        await self.app.workflow_menu("broadcast", 0, "status")
        self.e.server.call.assert_not_awaited()
        await self.app.workflow_menu("broadcast", 0, "status")
        self.e.server.call.assert_awaited_once()
        method, params = self.e.server.call.await_args.args
        self.assertEqual((method, params["threadId"]), ("turn/start", "lead"))
        self.assertIn("qa, web", params["input"][0]["text"])

    async def test_assign_catches_changed_target_before_dispatch(self):
        async def decide(screen):
            if hasattr(screen, "options"):
                return 0
            self.p.thread = "replacement"
            return True

        self.app.dialog = decide
        with self.assertRaises(CodexError):
            await self.app.workflow_menu("assign", 0, "stay here")
        self.e.server.call.assert_not_awaited()

    async def test_saved_workspace_reloads_read_only_and_excludes_messages(self):
        self.p.draft = "unsent private draft"
        self.p.attachments.append({"type": "text", "text": "unsent document"})
        self.e.folder_access[Path(self.path)] = "full"
        second = self.e.board.panes[1]
        second.project_chosen = True
        second.pinned = True
        second.project_id, second.project_name = "p2", "Backend"
        second.model, second.effort = "small", "low"
        self.app.arrangement, self.app.expanded = "lead", 1
        self.app.selected = 1
        await self.app.workflow_menu("workspace", 0, "save Release review")
        saved = workspaces()
        self.assertNotIn("unsent", json.dumps(saved))
        self.assertNotIn("full", json.dumps(saved))
        self.e.folder_access.clear()
        self.p.draft = ""
        self.p.attachments.clear()
        self.app.selected = 0
        self.e.server.call.return_value = {"thread": {"id": "lead", "cwd": self.path}}
        async with self.app.run_test(size=(130, 37)) as pilot:
            await self.app.workflow_menu("workspace", 0, "load Release review")
            await pilot.pause()
            first, second, *_ = self.e.board.panes
            self.assertEqual((first.thread, first.name), ("lead", "Review"))
            self.assertFalse(first.owned or first.draft or first.attachments)
            self.assertTrue(second.pinned)
            self.assertEqual((second.project_id, second.model, second.effort), ("p2", "small", "low"))
            self.assertEqual((self.app.selected, self.app.expanded, self.app.arrangement), (1, 1, "lead"))
            self.assertEqual(self.e.access_mode(first), "inherit")
            self.e.server.call.assert_awaited_once_with(
                "thread/read", {"threadId": "lead", "includeTurns": False}
            )

    async def test_restore_is_atomic_even_if_a_draft_appears_during_lookup(self):
        record = snapshot(self.app)
        self.p.attachments.append({"type": "text", "text": "private"})
        with self.assertRaises(CodexError):
            await self.app.restore_workspace(record)
        self.e.server.call.assert_not_awaited()
        self.p.attachments.clear()
        self.e.server.call.return_value = {"thread": {"id": "wrong", "cwd": self.path}}
        with self.assertRaises(CodexError):
            await self.app.restore_workspace(record)

        async def interrupted(*args):
            self.p.draft = "new draft"
            return {"thread": {"id": "lead", "cwd": self.path}}

        self.e.server.call.side_effect = interrupted
        with self.assertRaises(CodexError):
            await self.app.restore_workspace(record)
        self.assertIs(self.p, self.e.board.panes[0])
        self.assertEqual(self.p.draft, "new draft")

    async def test_malformed_workspace_file_is_never_overwritten(self):
        home_dir().mkdir(parents=True, exist_ok=True)
        path = home_dir() / "workspaces.json"
        path.write_text("invalid")
        with self.assertRaises(CodexError):
            await self.app.workflow_menu("workspace", 0, "save My work")
        self.assertEqual(path.read_text(), "invalid")

    async def test_recipient_keyboard_flow_preserves_draft_on_cancel(self):
        async with self.app.run_test(size=(95, 27)) as pilot:
            await pilot.press("h", "i")
            self.app.action_menu("broadcast")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Recipients)
            await pilot.press("space", "enter")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, Ask)
            await pilot.press("escape")
            await pilot.pause()
            self.e.server.call.assert_not_called()
            self.assertEqual(self.p.draft, "hi")
