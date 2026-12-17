"""End-to-end checks for structured questions and expandable terminal panes."""
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))
from deck.library import chatgpt_session, show_reference
from deck.model import PaneState
from deck.rpc import CodexError
from deck.views import transcript
from launch import Deck

QUESTION = {"title": "Which build should we use?", "options": ["Stable", "Preview"]}


def message(questions=None):
    return {
        "id": "call_1", "type": "agentMessage", "delivery": "async",
        "text": "", "questions": questions or [QUESTION],
    }


def page(*items, status="inProgress", turn="turn"):
    return {"data": [{"id": turn, "status": status, "items": list(items)}]}


def reply(index=0):
    answer = {
        "questionItemId": json.dumps(["request_user_input_async", "call_1", index]),
        "question": QUESTION["title"], "answer": "Preview",
    }
    body = "<send_user_message_question_reply>\n" + json.dumps([answer]) + "\n</send_user_message_question_reply>"
    return {"type": "userMessage", "id": "reply", "content": [{"type": "text", "text": body}]}


class Questions(unittest.IsolatedAsyncioTestCase):
    def test_pending_and_answered_questions_with_no_body(self):
        pane = PaneState(0, ".")
        pane.load_history(page(message([QUESTION, {"title": "Any notes?", "options": None}])))
        for display in ("quiet", "compact", "full"):
            text = transcript(pane, display, "auto").plain
            self.assertIn(QUESTION["title"], text)
            self.assertIn("Preview", text)
            self.assertIn("Any notes?", text)
        self.assertEqual(len(pane.questions), 2)
        pane.load_history(page(message([QUESTION, {"title": "Any notes?"}]), reply()))
        self.assertEqual([q.title for q in pane.questions.values()], ["Any notes?"])
        text = transcript(pane, "quiet", "auto").plain
        self.assertIn("Preview", text)
        self.assertNotIn("questionItemId", text)
        pane.load_history(page(message(), reply(), status="completed"))
        self.assertFalse(pane.questions)
        pane.load_history(page(message(), turn="earlier"), older=True)
        self.assertFalse(pane.questions)

    async def test_same_item_count_refreshes_and_stale_answer_cannot_steer(self):
        engine = Deck(".", offline=True).engine
        engine.online = True
        engine.server.call = AsyncMock()
        engine.server.history = AsyncMock(return_value=page(
            {"type": "agentMessage", "id": "call_1", "text": "Working"}, status="interrupted"
        ))
        pane = await engine.pick(1, {"id": "sample", "updatedAt": time.time() - 500})
        engine.server.history.return_value = page(message(), status="interrupted")
        await engine.follow(pane)
        self.assertIn("Stable", transcript(pane, "quiet", "auto").plain)
        question = next(iter(pane.questions.values()))
        engine.server.history.return_value = page(message(), reply(), status="completed")
        with self.assertRaises(CodexError):
            await engine.answer(pane, question, "Stable")
        engine.server.call.assert_not_awaited()
        self.assertFalse(pane.questions)

    async def test_foreign_live_turn_never_resumed_or_replaced(self):
        engine = Deck(".", offline=True).engine
        engine.online = True
        engine.server.history = AsyncMock(return_value=page(message()))
        pane = await engine.pick(1, {"id": "sample"})
        engine.server.call = AsyncMock(side_effect=CodexError("Not loaded"))
        self.assertIn("Stable", transcript(pane, "quiet", "auto").plain)
        with self.assertRaises(CodexError):
            await engine.answer(pane, next(iter(pane.questions.values())), "Stable")
        self.assertEqual([c.args[0] for c in engine.server.call.await_args_list], ["turn/steer"])
        self.assertEqual(engine.server.call.await_args.args[1]["expectedTurnId"], "turn")
        self.assertFalse(pane.owned)
        self.assertTrue(pane.questions)

    async def test_accepted_reply_is_not_reopened_by_late_history(self):
        engine = Deck(".", offline=True).engine
        engine.online = True
        engine.server.history = AsyncMock(return_value=page(message()))
        engine.server.call = AsyncMock(return_value={"turnId": "turn"})
        pane = await engine.pick(1, {"id": "sample"})
        question = next(iter(pane.questions.values()))
        await engine.answer(pane, question, "Preview")
        await engine.follow(pane)
        self.assertFalse(pane.questions)
        with self.assertRaises(CodexError):
            await engine.answer(pane, question, "Preview")
        self.assertEqual(engine.server.call.await_count, 1)

    def test_native_host_retains_visible_card_only(self):
        import follow

        page = {
            "id": "00000000-0000-4000-8000-000000000003", "messages": [],
            "questions": [{"title": QUESTION["title"], "options": [*QUESTION["options"], None],
                           "input": "never copy"}, {}, "broken"],
        }
        with patch.object(follow, "write_file") as save:
            follow.save(page)
        self.assertEqual(save.call_args.args[1]["questions"], [QUESTION])

    def test_browser_question_can_arrive_and_clear_without_new_message(self):
        pane = PaneState(0, ".", draft="unfinished")
        original = {"id": "sample", "source": "browser", "title": "Tests", "messages": []}
        show_reference(pane, chatgpt_session(dict(original, questions=[QUESTION])))
        self.assertIn("Which build", transcript(pane, "quiet", "auto").plain)
        self.assertTrue(pane.questions)
        show_reference(pane, chatgpt_session(original))
        self.assertFalse(pane.questions)
        self.assertEqual(pane.draft, "unfinished")


class Terminal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Deck(".", layout="grid", commands="compact", offline=True)
        self.app.show_details = True
        self.app.split = 66
        self.engine = self.app.engine
        self.engine.online = True
        self.pane = self.engine.board.panes[0]
        self.pane.thread = "lead"
        self.pane.owned = True
        self.pane.turn = "turn"

    async def test_sticky_question_choice_and_response_keep_draft(self):
        app = self.app
        self.engine.server.call = AsyncMock(return_value={"turnId": "turn"})
        async with app.run_test(size=(164, 46)) as pilot:
            await pilot.press("d")
            for item in (message(), {"id": "more", "type": "agentMessage", "text": "update\n" * 90}):
                self.engine.receive({"method": "item/completed", "params": {"threadId": "lead", "item": item}})
            app.paint()
            await pilot.pause()
            self.assertIn("Needs input", str(app.panels[0].header_line.content))
            banner = app.query_one("#question-0")
            self.assertTrue(banner.display)
            self.assertIn("Which build", str(banner.content))
            await pilot.click("#question-0")
            await pilot.press("escape")
            self.engine.server.call.assert_not_awaited()
            await pilot.press("ctrl+r", "down", "enter")
            await pilot.pause()
            method, params = self.engine.server.call.await_args.args
            self.assertEqual(method, "turn/steer")
            self.assertEqual(params["expectedTurnId"], "turn")
            self.assertIn("Preview", params["input"][0]["text"])
            self.assertEqual(app.panels[0].editor.text, "d")
            self.assertFalse(banner.display)

    async def test_native_request_keeps_its_own_reply_channel(self):
        self.engine.server.send = AsyncMock()
        self.engine.server.call = AsyncMock()
        async with self.app.run_test(size=(124, 38)) as pilot:
            self.engine.receive({
                "id": 52,
                "method": "item/tool/requestUserInput",
                "params": {
                    "threadId": "lead",
                    "questions": [{
                        "id": "build", "question": QUESTION["title"], "isOther": True,
                        "options": [{"label": "Stable"}, {"label": "Preview"}],
                    }],
                },
            })
            await pilot.pause(0.2)
            await pilot.press("down", "enter")
            await pilot.pause()
            self.engine.server.send.assert_awaited_once_with({
                "id": 52, "result": {"answers": {"build": {"answers": ["Preview"]}}},
            })
            self.engine.server.call.assert_not_awaited()

    async def test_custom_answer_when_several_questions_are_pending(self):
        self.engine.server.call = AsyncMock(return_value={"turnId": "turn"})
        self.pane.add(message([QUESTION, {"title": "Any notes?"}]))
        async with self.app.run_test(size=(124, 38)) as pilot:
            await pilot.press("ctrl+r", "down", "enter", "o", "k", "enter")
            await pilot.pause()
            self.assertEqual([q.title for q in self.pane.questions.values()], [QUESTION["title"]])
            payload = self.engine.server.call.await_args.args[1]["input"][0]["text"]
            self.assertIn("Any notes?", payload)
            self.assertIn("ok", payload)
            self.assertTrue(self.app.query_one("#question-0").display)

    async def test_copied_question_only_opens_original_on_request(self):
        app = self.app
        self.pane.owned = False
        self.pane.thread = self.pane.turn = ""
        show_reference(self.pane, chatgpt_session({
            "id": "00000000-0000-4000-8000-000000000003",
            "source": "browser", "questions": [QUESTION],
        }))
        self.engine.server.call = AsyncMock()
        with patch("deck.app.webbrowser.open", return_value=True) as launch:
            async with app.run_test(size=(124, 38)) as pilot:
                await pilot.click("#question-0")
                await pilot.press("escape")
                launch.assert_not_called()
                await pilot.press("ctrl+r")
                self.assertTrue(await pilot.click("#answer-0"))
                await pilot.pause()
                launch.assert_called_once_with(self.pane.link)
                self.engine.server.call.assert_not_awaited()
                self.assertTrue(self.pane.questions)

    async def test_click_expand_switch_resize_then_restore_grid(self):
        app = self.app
        with patch("deck.app.write_file") as save:
            async with app.run_test(size=(169, 46)) as pilot:
                await pilot.press("a")
                await pilot.click("#heading-0")
                await pilot.pause()
                lead, *others = app.panels
                self.assertGreater(lead.region.width, others[0].region.width)
                self.assertEqual(len({p.region.x for p in others}), 1)
                self.assertEqual(len({p.region.y for p in others}), 3)
                self.assertGreater(lead.region.height, 2 * others[0].region.height)
                width = lead.region.width
                await pilot.mouse_down("#panel-0", offset=(width - 1, 6))
                await pilot.hover("#grid", offset=(width - 18, 6))
                await pilot.mouse_up("#grid", offset=(width - 18, 6))
                await pilot.pause()
                self.assertLess(lead.region.width, width - 10)
                self.assertTrue(save.called)
                await pilot.click("#draft-2")
                await pilot.press("b")
                self.assertEqual(app.selected, 2)
                await pilot.click("#expand-2")
                await pilot.pause()
                self.assertLess(app.panels[2].region.x, lead.region.x)
                self.assertEqual(app.order[0], 0)
                await pilot.press("f10")
                self.assertEqual([p.slot for p in app.panels if p.display], [2])
                await pilot.press("f10", "ctrl+e")
                await pilot.pause()
                self.assertEqual(len({p.region.x for p in app.panels}), 2)
                self.assertEqual(len({p.region.y for p in app.panels}), 2)
                self.assertEqual([p.editor.text for p in app.panels], ["a", "", "b", ""])
                self.assertIs(app.focused, app.panels[2].editor)

    async def test_expand_with_many_agents_preserves_pin_and_order(self):
        app = self.app
        async with app.run_test(size=(167, 42)) as pilot:
            await pilot.press("ctrl+e")
            for i in range(1, 9):
                self.engine.board.attach_agent({"id": str(i), "parentThreadId": "lead"})
            self.engine.board.panes[2].set_status("Done")
            app.paint()
            await pilot.pause(0.25)
            self.assertEqual(len({p.region.x for p in app.panels[1:]}), 1)
            self.assertEqual(app.order[-1], 2)
            self.assertTrue(all(p.editor.size.height for p in app.panels))
            await pilot.press("alt+9", "j")
            await pilot.pause()
            self.assertEqual(app.panels[2].editor.text, "j")
            self.assertEqual(app.panels[0].region.y, app.grid.region.y)
            await pilot.resize_terminal(62, 15)
            self.assertEqual([p.slot for p in app.panels if p.display], [2])
            await pilot.resize_terminal(167, 42)
            await pilot.pause()
            self.assertGreater(app.panels[0].region.width, app.panels[1].region.width)
