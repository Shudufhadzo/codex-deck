"""Adaptive grid, thread-level accounting and focus behavior."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))
from deck.engine import MAX_HELPERS, Engine
from deck.model import Board, grid_shape
from deck.rpc import CodexError
from deck.usage import Usage, saved_usage
from deck.views import token_count
from launch import Deck


def usage_event(ident, count):
    return {
        "method": "thread/tokenUsage/updated",
        "params": {
            "threadId": ident,
            "tokenUsage": {
                "total": {
                    "totalTokens": count,
                    "inputTokens": count - 12,
                    "outputTokens": 12,
                    "cachedInputTokens": 25,
                    "reasoningOutputTokens": 8,
                },
                "last": {"totalTokens": 67},
                "modelContextWindow": 200000,
            },
        },
    }


def child(n):
    return {"parentThreadId": "lead", "id": f"agent-{n}", "agentNickname": f"Role {n}"}


class BoardTests(unittest.TestCase):
    def test_grid_thresholds(self):
        for slots, shape in [
            (1, (2, 2)),
            (4, (2, 2)),
            (5, (3, 2)),
            (6, (3, 2)),
            (7, (3, 3)),
            (9, (3, 3)),
            (10, (4, 3)),
            (12, (4, 3)),
            (13, (4, 4)),
            (17, (5, 4)),
            (21, (5, 5)),
        ]:
            self.assertEqual(grid_shape(slots), shape)
        b = Board(".")
        b.panes[0].thread = "lead"
        b.panes[1].draft = "keep"
        b.panes[2].thread = "independent"
        b.panes[3].reference = "ChatGPT/one"
        for i in range(18):
            self.assertEqual(b.attach_agent(child(i)).slot, 4 + i)
            self.assertIsNone(b.attach_agent(child(i)))
        self.assertEqual(len(b.panes), 25)
        b.panes[9].draft = "also keep"
        b.panes[13].turn = "running"
        b.empty(0)
        self.assertEqual(len(b.panes), 16)
        self.assertEqual(b.panes[9].draft, "also keep")
        self.assertEqual(b.panes[13].turn, "running")
        self.assertEqual(b.panes[1].draft, "keep")
        self.assertEqual(b.panes[2].thread, "independent")
        self.assertEqual(b.panes[3].reference, "ChatGPT/one")

    def test_saved_snapshot_is_specific_to_thread(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"CODEX_HOME": root}):
            ident = str(uuid4())
            path = Path(root) / "sessions" / "2026" / f"rollout-date-{ident}.jsonl"
            path.parent.mkdir(parents=True)

            def line(count):
                return (
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "token_count",
                                "info": {
                                    "total_token_usage": {
                                        "total_tokens": count,
                                        "input_tokens": 90,
                                        "output_tokens": 10,
                                        "cached_input_tokens": 70,
                                        "reasoning_output_tokens": 4,
                                    },
                                    "last_token_usage": {"total_tokens": 15},
                                    "model_context_window": 250000,
                                },
                            },
                        }
                    )
                    + "\n"
                )

            path.write_text(line(80) + line(100) + '{"type":"token_count"\n', encoding="utf-8")
            self.assertEqual(saved_usage(ident, path), Usage(100, 90, 70, 10, 4, 15, 250000))
            if os.name == "nt":
                extended = "\\\\?\\" + str(path.resolve())
                self.assertEqual(saved_usage(ident, extended), saved_usage(ident, path))
            self.assertIsNone(saved_usage(str(uuid4()), path))
            outside = Path(root) / path.name
            outside.write_text(line(80), encoding="utf-8")
            self.assertIsNone(saved_usage(ident, outside))
            self.assertIsNone(saved_usage(ident, ""))

    def test_unknown_and_zero_are_distinct(self):
        for invalid in (
            None,
            {},
            {"total": {}},
            {"total": {"totalTokens": False}},
            {"total": {"totalTokens": -5}},
            {"total": {"totalTokens": "0"}},
        ):
            self.assertIsNone(Usage.parse(invalid))
        self.assertEqual(Usage.parse({"total": {"totalTokens": 0}}), Usage(0))
        self.assertEqual(token_count(None), "—")
        self.assertEqual(token_count(0), "0")


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = Engine(".", self.fail, self.fail)
        self.engine.refresh_agent = AsyncMock()
        self.lead = self.engine.board.panes[0]
        self.lead.thread = "lead"

    async def asyncTearDown(self):
        await self.engine.close()

    async def test_live_usage_arrival_order_and_routing(self):
        e = self.engine
        e.receive(usage_event("agent-4", 210))
        e.receive(usage_event("agent-4", 120))
        for i in range(1, 6):
            item = {"type": "subAgentActivity", "id": f"item-{i}", "agentThreadId": child(i)["id"]}
            e.receive({"method": "item/completed", "params": {"threadId": "lead", "item": item}})
            e.receive({"method": "thread/started", "params": {"thread": child(i)}})
        e.receive(usage_event("lead", 310))
        e.receive(usage_event("lead", 310))
        e.receive(usage_event("lead", 180))
        self.assertEqual(len(e.board.panes), 6)
        self.assertEqual(e.board.panes[4].usage, Usage(210, 198, 25, 12, 8, 67, 200000))
        self.assertTrue(e.board.panes[4].usage_live)
        self.assertEqual(self.lead.usage.total, 310)
        self.assertIsNone(e.board.panes[1].usage)
        e.receive(usage_event("agent-4", 400))
        self.assertEqual(sum(p.usage.total for p in e.board.panes if p.usage), 710)
        e.board.empty(4)
        self.assertIsNone(e.board.panes[4].usage)

    async def test_all_helper_pages_even_when_full(self):
        e = self.engine
        e.server.recent = AsyncMock(
            side_effect=[
                {"data": [child(i) for i in range(1, 5)], "nextCursor": "next"},
                {"data": [child(4), child(5), child(6), {"parentThreadId": "other", "id": "skip"}]},
            ]
        )
        await e.find_children(self.lead, initial=True)
        self.assertEqual(e.server.recent.await_count, 2)
        self.assertEqual(e.server.recent.await_args.kwargs["cursor"], "next")
        self.assertEqual(len(e.board.panes), 9)
        self.assertEqual(
            [p.thread for p in e.board.panes[1:7]], [f"agent-{i}" for i in range(1, 7)]
        )
        self.assertIsNone(e.board.find("skip"))

    async def test_switch_leads_without_losing_a_draft(self):
        e = self.engine
        e.server.history = AsyncMock(return_value={"data": []})
        for i in range(1, 6):
            agent = e.board.attach_agent(child(i))
            agent.set_status("Done")
            e.receive(usage_event(agent.thread, 100))
        e.board.panes[2].draft = "keep me"
        await e.pick(0, {"id": "next"}, children=False)
        self.assertEqual(len(e.board.panes), 4)
        self.assertEqual(e.board.panes[2].draft, "keep me")
        self.assertEqual([p.thread for p in e.board.panes], ["next", "", "agent-2", ""])
        self.assertEqual(sum(p.usage.total for p in e.board.panes if p.usage), 100)
        await e.pick(0, {"id": "lead"}, children=False)
        self.assertIsNotNone(e.board.attach_agent(child(1)))

    async def test_helper_completion_refreshes_last_saved_usage(self):
        e = self.engine
        agent = e.board.attach_agent(child(1))
        agent.usage = Usage(10)
        agent.last_usage_check = 1e20
        item = {
            "id": "activity",
            "type": "subAgentActivity",
            "kind": "completed",
            "agentThreadId": agent.thread,
        }
        e.receive({"method": "item/completed", "params": {"threadId": "lead", "item": item}})
        await asyncio.gather(*e.tasks)
        e.refresh_agent.assert_awaited_once_with(agent)
        self.assertEqual(agent.last_usage_check, 0)

    async def test_requested_team_size(self):
        e = self.engine
        e.online = True
        self.lead.thread = ""
        e.server.call = AsyncMock(side_effect=[{"thread": {"id": "lead"}}, {"turn": {"id": "one"}}])
        await e.submit(self.lead, "review changes", force=True, helpers=5)
        start, submit = e.server.call.await_args_list
        self.assertGreaterEqual(start.args[1]["config"]["agents.max_threads"], 5)
        self.assertIn("5 native subagents", submit.args[1]["input"][0]["text"])
        self.assertIn("exactly 5", submit.args[1]["additionalContext"]["codex_deck"]["value"])
        for value in (0, MAX_HELPERS + 1):
            with self.assertRaises(CodexError):
                await e.submit(self.lead, "invalid", force=True, helpers=value)
        self.assertEqual(e.server.call.await_count, 2)


class DetailsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Deck(".", layout="grid", offline=True)
        self.app.show_details = True
        self.board = self.app.engine.board
        self.board.panes[0].thread = "lead"

    async def test_growth_and_shrink_preserve_focus_and_input(self):
        app, b = self.app, self.board
        async with app.run_test(size=(155, 46)) as pilot:
            await pilot.press("a")
            editor = app.panels[0].editor
            for count in (4, 5, 6, 7, 9, 10):
                for i in range(1, count):
                    b.attach_agent(child(i))
                app.paint()
                await pilot.pause(0.15)
                cols, rows = grid_shape(count)
                self.assertEqual(len(app.panels), cols * rows)
                self.assertEqual(len({p.region.x for p in app.panels}), cols)
                self.assertEqual(len({p.region.y for p in app.panels}), rows)
                self.assertEqual(app.details.agents.option_count, cols * rows)
                self.assertTrue(all(p.region.right <= app.details.region.x for p in app.panels))
                self.assertIs(app.focused, editor)
                self.assertEqual(editor.text, "a")
            await pilot.click("#draft-4")
            await pilot.press("x", "alt+9", "y", "tab", "z")
            self.assertEqual([b.panes[i].draft for i in (0, 4, 8, 9)], ["a", "x", "y", "z"])
            await pilot.resize_terminal(80, 24)
            await pilot.pause(0.2)
            self.assertIs(app.focused, app.panels[9].editor)
            self.assertTrue(all(p.editor.size.height >= 1 for p in app.panels))
            await pilot.press("f10")
            self.assertEqual([p.slot for p in app.panels if p.display], [9])
            await pilot.press(
                "f10",
                "backspace",
                "alt+9",
                "backspace",
                "alt+5",
                "backspace",
                "alt+1",
                "backspace",
                "ctrl+n",
            )
            await pilot.pause()
            self.assertTrue(await pilot.click("#clear-pane"))
            await pilot.pause(0.2)
            self.assertEqual(len(app.panels), 4)
            self.assertEqual(app.details.agents.option_count, 4)
            self.assertIs(app.focused, editor)

    async def test_details_and_selection(self):
        app, b = self.app, self.board
        b.attach_agent(child(1))
        app.engine.receive(usage_event("lead", 1212))
        app.engine.receive(usage_event("agent-1", 2500))
        with patch("deck.app.write_file") as write:
            async with app.run_test(size=(150, 44)) as pilot:
                await pilot.pause(0.25)
                self.assertTrue(app.details.display)
                self.assertIn("3,712", str(app.details.summary.content))
                self.assertTrue(await pilot.click("#usage-list", offset=(3, 2)))
                await pilot.pause(0.15)
                self.assertEqual(app.selected, 1)
                self.assertIs(app.focused, app.panels[1].editor)
                detail = str(app.details.breakdown.content)
                for label in ("2,500", "2,488", "Cached", "Reasoning", "Live usage", "200,000"):
                    self.assertIn(label, detail)
                await pilot.press("f12")
                self.assertFalse(app.details.display)
                self.assertFalse(write.call_args.args[1]["details"])
                await pilot.press("f12", "alt+3")
                await pilot.pause(0.2)
                self.assertTrue(app.details.display)
                self.assertIn("Awaiting usage", str(app.details.breakdown.content))
                self.assertIs(app.focused, app.panels[2].editor)

    async def test_team_command_and_startup_capacity(self):
        app = self.app
        with patch.object(app.engine, "submit", AsyncMock()) as submit:
            await app.dispatch(self.board.panes[0], "/team 5 verify release")
            submit.assert_awaited_once_with(
                self.board.panes[0], "verify release", force=True, helpers=5
            )
        expanded = Deck(".", sessions=tuple(str(i) for i in range(8)), offline=True)
        self.assertEqual(len(expanded.panels), 9)
