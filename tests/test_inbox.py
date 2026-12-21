"""Exercise real dialogs with synthetic requests. Never contact a live account."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))

from textual.app import App
from textual.widgets import Input, Select, SelectionList

from deck.engine import Engine
from deck.inbox import ACCESS, COMMAND, FILES, MCP, QUESTIONS, InboxMixin, browser_origin, checked
from deck.views import Ask, Choose


def request(ident, method=COMMAND, thread="lead", **extra):
    return {"method": method, "id": ident, "params": {
        "threadId": thread, "turnId": "active", **extra,
    }}


class Client(InboxMixin, App):
    CSS_PATH = Path(__file__).resolve().parents[1] / "deck" / "style.tcss"

    def __init__(self):
        super().__init__()
        self.init_inbox()
        self.notice = Mock()
        self.engine = Engine(".", self.notice, lambda _: None)
        self.engine.server.send = AsyncMock()
        self.selected, self.order = 0, (0, 1, 2, 3)
        self.dialog_lock = asyncio.Lock()
        self.answer_question = AsyncMock()
        for pane, ident in zip(self.engine.board.panes, ["lead", "helper"]):
            pane.thread, pane.turn, pane.draft = ident, "active", ident + " draft"

    def compose(self):
        yield Input(value="Still writing", id="draft")

    async def dialog(self, screen):
        async with self.dialog_lock:
            return await self.push_screen_wait(screen)


class InboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Client()
        self.sent = self.app.engine.server.send
        self.lead, self.helper = self.app.engine.board.panes[:2]

    async def show(self, pilot, index=0):
        self.app.run_worker(self.app.show_inbox())
        await pilot.pause()
        self.assertIsInstance(self.app.screen, Choose)
        await pilot.press(*(["down"] * index), "enter")
        await pilot.pause()

    async def test_pending_grants_keep_draft_escape_and_reorder(self):
        app = self.app
        async with app.run_test(size=(78, 19)) as pilot:
            await app.handle_request(request(12, command="npm run build"))
            await app.handle_request(request("13", ACCESS, "helper", permissions={"network": {"enabled": True}}))
            app.order = (1, 0, 2, 3)
            self.assertEqual(app.inbox_count(), 2)
            self.assertEqual(app.focused.id, "draft")
            await self.show(pilot, 1)
            self.assertEqual(app.focused.id, "inbox-later")
            await pilot.press("escape")
            self.sent.assert_not_awaited()
            self.assertEqual(app.inbox_count(), 2)
            await self.show(pilot, 1)
            self.assertTrue(await pilot.click("#inbox-accept"))
            await pilot.pause()
            self.sent.assert_awaited_once_with({"id": "13", "result": {
                "permissions": {"network": {"enabled": True}}, "scope": "turn",
            }})
            await self.show(pilot)
            await pilot.click("#inbox-deny")
            await pilot.pause()
            self.sent.assert_awaited_with({"id": 12, "result": {"decision": "decline"}})
            self.assertEqual(app.inbox_count(), 0)
            self.assertEqual(app.query_one("#draft", Input).value, "Still writing")
            self.assertEqual(self.lead.draft, "lead draft")

    async def test_mcp_form_widget_types_required_fields_and_ranges(self):
        app = self.app
        schema = {"type": "object", "required": ["size", "branch"], "properties": {
            "size": {"type": "integer", "minimum": 1, "maximum": 10},
            "branch": {"type": "string", "oneOf": [{"title": "Develop", "const": "dev"}]},
            "tests": {"type": "boolean"},
            "platforms": {"type": "array", "items": {"type": "string", "enum": ["Android", "iOS"]}},
            "notes": {"type": "string", "minLength": 2},
        }}
        async with app.run_test(size=(100, 28)) as pilot:
            await app.handle_request(request("abc", MCP, mode="form", serverName="Projects",
                                             requestedSchema=schema, message="Choose a run."))
            await self.show(pilot)
            await pilot.click("#inbox-accept")
            await pilot.pause()
            self.sent.assert_not_awaited()
            screen = app.screen
            screen.query_one("#field-0", Input).value = "11"
            screen.query_one("#field-1", Select).value = "dev"
            screen.query_one("#field-2", Select).value = False
            screen.query_one("#field-3", SelectionList).select("Android")
            await pilot.pause(0.3)
            await pilot.click("#inbox-accept")
            await pilot.pause()
            self.sent.assert_not_awaited()
            screen.query_one("#field-0", Input).value = "5"
            await pilot.pause(0.3)
            await pilot.click("#inbox-accept")
            await pilot.pause()
            self.sent.assert_awaited_once_with({"id": "abc", "result": {
                "action": "accept", "_meta": None, "content": {
                    "size": 5, "branch": "dev", "tests": False, "platforms": ["Android"],
                },
            }})

    async def test_expired_question_cannot_reply_or_steer_another_thread(self):
        app = self.app
        msg = request(9, QUESTIONS, isBlocking=True, questions=[
            {"id": "q", "isSecret": True, "question": "Private value?"},
        ])
        async with app.run_test() as pilot:
            await app.handle_request(msg)
            await self.show(pilot)
            self.assertIsInstance(app.screen, Ask)
            self.assertTrue(app.screen.query_one(Input).password)
            await pilot.press("x", "y")
            app.resolve_request({"requestId": 9, "threadId": "helper"})
            self.assertEqual(app.inbox_count(), 1)
            app.resolve_request({"requestId": 9, "threadId": "lead"})
            await pilot.pause()
            self.assertEqual(app.inbox_count(), 0)
            await app.handle_request(msg)
            self.assertEqual(app.inbox_count(), 0)
            self.assertNotIn("xy", str(app.notice.call_args_list))
            self.sent.assert_not_awaited()

    async def test_mcp_url_needs_explicit_action(self):
        app = self.app
        url = "https://example.org/go?state=private"
        async with app.run_test() as pilot:
            with patch("deck.inbox.webbrowser.open", return_value=True) as launch:
                await app.handle_request(request(4, MCP, serverName="Example", mode="url",
                                                 url=url, message="Sign in"))
                await self.show(pilot)
                self.assertNotIn("private", app.screen.body)
                self.assertIn("https://example.org", app.screen.body)
                launch.assert_not_called()
                await pilot.click("#inbox-accept")
                await pilot.pause()
                launch.assert_called_once_with(url)
                self.sent.assert_awaited_once_with({"id": 4, "result": {
                    "action": "accept", "content": None, "_meta": None,
                }})

    async def test_live_and_saved_questions_keep_distinct_reply_routes(self):
        app = self.app
        self.helper.add({"id": "msg", "type": "agentMessage",
                         "questions": [{"title": "One?"}, {"title": "Two?"}]})
        async with app.run_test() as pilot:
            await app.handle_request(request(3, QUESTIONS, isBlocking=True, questions=[
                {"id": "build", "question": "Which?", "options": [{"label": "Staging"}]},
            ]))
            self.assertEqual(app.inbox_count(), 3)
            await self.show(pilot, 2)
            app.answer_question.assert_awaited_once_with(self.helper, list(self.helper.questions.values())[1])
            self.sent.assert_not_awaited()
            await self.show(pilot)
            await pilot.press("enter")
            await pilot.pause()
            self.sent.assert_awaited_once_with({"id": 3, "result": {
                "answers": {"build": {"answers": ["Staging"]}},
            }})

    async def test_guard_disconnected_turns_read_only_and_unknown_requests(self):
        app = self.app
        await app.handle_request(request(1))
        self.lead.finished.add("active")
        self.assertEqual(app.inbox_count(), 0)
        await app.handle_request(request(2, FILES, "helper"))
        app.close_inbox()
        self.sent.assert_not_awaited()
        self.assertEqual(app.inbox_count(), 0)
        app.engine.read_only = True
        await app.handle_request(request(3, FILES, "helper"))
        self.sent.assert_awaited_with({"id": 3, "result": {"decision": "decline"}})
        await app.handle_request(request(4, COMMAND, "missing", availableDecisions=["accept", "cancel"]))
        self.sent.assert_awaited_with({"id": 4, "result": {"decision": "cancel"}})
        await app.handle_request(request(5, "item/tool/call"))
        self.assertIs(self.sent.await_args.args[0]["result"]["success"], False)

    def test_unsafe_links_and_bad_field_values(self):
        for url in ("file:///foo", "http://example.org", "https://localhost", "https://0x7f000001",
                    "https://127.0.0.1", "https://example.org@bad.com", "https://example.org/\r"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                browser_origin(url)
        for fmt, value in [("date", "wrong"), ("email", "fake"), ("date-time", "2025-03-01")]:
            with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                checked(value, {"type": "string", "format": fmt}, True)
        with self.assertRaises(ValueError):
            checked("nan", {"type": "number"}, True)
