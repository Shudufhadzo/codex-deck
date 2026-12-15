"""Streaming, public summaries, pane sorting and terminal input under reordering."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor"))
from deck.model import Board
from deck.views import transcript
from launch import Deck


def event(engine, slot, method, **params):
    engine.receive(
        {"method": method, "params": {"threadId": engine.board.panes[slot].thread, **params}}
    )


def start(engine, slot, turn="turn"):
    event(engine, slot, "turn/started", turn={"id": turn})


def finish(engine, slot, at, turn="turn"):
    event(
        engine, slot, "turn/completed", turn={"id": turn, "completedAt": at, "status": "completed"}
    )


def setup_deck():
    app = Deck(".", layout="grid", offline=True)
    app.show_details = True
    for p in app.engine.board.panes:
        p.name = f"Work {p.slot}"
        p.thread = f"session-{p.slot}"
        p.owned = True
    return app


class StreamEvents(unittest.TestCase):
    def test_only_public_summary_sections_and_final_replacement(self):
        e = setup_deck().engine
        p = e.board.panes[2]
        start(e, 2)
        self.assertEqual(p.status, "Thinking")
        event(
            e,
            2,
            "item/started",
            item={"id": "r", "type": "reasoning", "summary": [], "content": ["ignored"]},
        )
        event(e, 2, "item/reasoning/textDelta", itemId="r", delta="ignored")
        for i, part in [(0, "Checking "), (0, "the totals."), (1, "Verifying dates.")]:
            event(e, 2, "item/reasoning/summaryPartAdded", itemId="r", summaryIndex=i)
            event(e, 2, "item/reasoning/summaryTextDelta", itemId="r", summaryIndex=i, delta=part)
        self.assertEqual(p.items["r"]["summary"], ["Checking the totals.", "Verifying dates."])
        self.assertNotIn("ignored", repr(p.items))
        self.assertIn(
            "Checking the totals.\nVerifying dates.", transcript(p, "compact", "auto").plain
        )
        self.assertFalse(e.board.panes[1].items)
        event(e, 2, "item/completed", item={"id": "r", "type": "reasoning", "summary": []})
        self.assertEqual(len(p.items["r"]["summary"]), 2)
        event(
            e,
            2,
            "item/completed",
            item={
                "id": "r",
                "type": "reasoning",
                "summary": ["Totals verified."],
                "content": ["ignored"],
            },
        )
        self.assertEqual(
            p.items["r"], {"id": "r", "type": "reasoning", "summary": ["Totals verified."]}
        )
        for mode in ("full", "quiet", "compact"):
            shown = transcript(p, mode, "auto").plain
            self.assertEqual(shown.count("Totals verified."), 1)
            self.assertNotIn("Checking", shown)
        event(e, 2, "item/agentMessage/delta", itemId="reply", delta="Result")
        self.assertEqual(p.status, "Typing")
        self.assertIn("Result", transcript(p, "compact", "auto").plain)
        event(
            e, 2, "item/completed", item={"id": "reply", "type": "agentMessage", "text": "Result."}
        )
        finish(e, 2, 120)
        self.assertEqual(p.status, "Done")
        self.assertEqual(transcript(p, "compact", "auto").plain.count("Result"), 1)

    def test_activity_transitions_and_empty_summary(self):
        e = setup_deck().engine
        p = e.board.panes[1]
        start(e, 1)
        event(e, 1, "item/started", item={"id": "r", "type": "reasoning", "summary": []})
        self.assertNotIn("Summary", transcript(p, "compact", "auto").plain)
        event(e, 1, "item/plan/delta", itemId="plan", delta="Check input")
        self.assertEqual(p.status, "Planning")
        event(e, 1, "item/completed", item={"type": "reasoning", "id": "r", "summary": []})
        self.assertEqual(p.status, "Planning")
        event(
            e, 1, "item/started", item={"type": "commandExecution", "id": "run", "command": "demo"}
        )
        self.assertEqual(p.status, "Running")
        event(e, 1, "thread/status/changed", status={"activeFlags": ["waitingOnApproval"]})
        event(e, 1, "item/commandExecution/outputDelta", itemId="run", delta="some output")
        self.assertEqual(p.status, "Needs input")
        event(e, 1, "thread/status/changed", status={"activeFlags": []})
        finish(e, 1, 100)
        event(e, 1, "item/completed", item={"type": "commandExecution", "id": "run"})
        self.assertEqual(p.status, "Done")

    def test_lead_pinned_live_ties_and_reactivation(self):
        e = setup_deck().engine
        b = e.board
        for slot in range(4):
            start(e, slot)
        finish(e, 0, 2)
        finish(e, 1, 100)
        self.assertEqual(b.display_order(), (0, 2, 3, 1))
        finish(e, 3, 101)
        self.assertEqual(b.display_order(), (0, 2, 3, 1))
        finish(e, 2, 101)
        self.assertEqual(b.display_order(), (0, 2, 3, 1))
        finish(e, 3, 101)
        self.assertEqual(b.display_order(), (0, 2, 3, 1))
        start(e, 1, "again")
        self.assertEqual(b.display_order(), (0, 1, 2, 3))
        finish(e, 1, 90, "again")
        self.assertEqual(b.display_order(), (0, 2, 3, 1))
        self.assertEqual([p.thread for p in b.panes], [f"session-{i}" for i in range(4)])

    def test_saved_team_uses_server_time_instead_of_response_order(self):
        b = Board(".")
        b.panes[0].thread = "lead"
        for i in range(1, 7):
            b.attach_agent({"parentThreadId": "lead", "id": f"child-{i}"})

        def load(slot, at, status="completed"):
            b.panes[slot].load_history(
                {
                    "data": [
                        {
                            "id": "t",
                            "completedAt": at,
                            "status": status,
                            "items": [
                                {
                                    "type": "reasoning",
                                    "id": "s",
                                    "summary": ["Public"],
                                    "content": ["ignored"],
                                }
                            ],
                        }
                    ]
                }
            )

        for i, at in [(5, 5), (2, 30), (3, 10), (1, 20), (6, 3)]:
            load(i, at)
        load(4, None, "inProgress")
        self.assertEqual(b.panes[4].status, "Following")
        self.assertEqual(b.display_order(), (0, 4, 2, 1, 3, 5, 6, 7, 8))
        self.assertNotIn("ignored", repr(b.panes[2].items))
        self.assertIn("Public", transcript(b.panes[2], "full", "auto").plain)
        load(4, 15)
        self.assertEqual(b.display_order(), (0, 2, 1, 4, 3, 5, 6, 7, 8))


class LiveGrid(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = setup_deck()

    async def test_short_reply_is_at_bottom_without_negative_scroll(self):
        app = self.app
        p = app.engine.board.panes[0]
        async with app.run_test(size=(134, 40)) as pilot:
            p.add(
                {
                    "type": "userMessage",
                    "id": "q",
                    "content": [{"type": "text", "text": "What is 28 + 14?"}],
                }
            )
            p.add({"type": "agentMessage", "id": "a", "text": "42"})
            await pilot.pause(0.3)
            panel = app.panels[0]
            for w in app.panels:
                self.assertEqual((w.viewport.scroll_y, w.viewport.max_scroll_y), (0, 0))
            bottom = panel.viewport.region.bottom - 1
            row = app.screen._compositor.render_strips()[bottom]
            self.assertIn("42", "".join(segment.text for segment in row))
            p.log("long line\n" * 40)
            await pilot.pause(0.3)
            self.assertGreater(panel.viewport.scroll_y, 0)
            self.assertEqual(panel.viewport.scroll_y, panel.viewport.max_scroll_y)

    async def test_all_panes_resume_following_on_new_text_after_scroll_and_resize(self):
        app = self.app
        e = app.engine
        async with app.run_test(size=(142, 38)) as pilot:
            for i, p in enumerate(e.board.panes):
                start(e, i)
                p.log("\n".join(f"Line {n}" for n in range(40)))
            await pilot.pause(0.35)
            for panel in app.panels:
                self.assertGreater(panel.viewport.max_scroll_y, 0)
                panel.viewport.scroll_home(animate=False)
            await pilot.pause(0.25)
            self.assertTrue(all(panel.viewport.scroll_y == 0 for panel in app.panels))
            for i in range(4):
                event(
                    e,
                    i,
                    "item/reasoning/summaryTextDelta",
                    itemId="r",
                    summaryIndex=0,
                    delta=f"Checking {i}",
                )
            await pilot.pause(0.3)
            for i, panel in enumerate(app.panels):
                self.assertEqual(panel.viewport.scroll_y, panel.viewport.max_scroll_y)
                self.assertIn(f"Checking {i}", str(panel.feed.content))
                self.assertIn("Thinking", str(panel.header_line.content))
            await pilot.press("pageup")
            await pilot.pause(0.2)
            lead = app.panels[0].viewport
            self.assertLess(lead.scroll_y, lead.max_scroll_y)
            for i in range(1, 4):
                event(e, i, "item/agentMessage/delta", itemId="a", delta="Other output\n" * 9)
            await pilot.pause(0.25)
            self.assertLess(lead.scroll_y, lead.max_scroll_y)
            await pilot.press("f10")
            for n in range(12):
                for i in range(4):
                    event(
                        e, i, "item/agentMessage/delta", itemId="a", delta=f"\nReply {i} line {n}"
                    )
            await pilot.press("f10")
            await pilot.resize_terminal(110, 28)
            await pilot.pause(0.42)
            for i, panel in enumerate(app.panels):
                self.assertEqual(panel.viewport.scroll_y, panel.viewport.max_scroll_y)
                self.assertIn("Typing", str(panel.header_line.content))
                self.assertTrue(str(panel.feed.content).endswith(f"Reply {i} line 11"))

    async def test_sort_widgets_preserve_draft_focus_route_and_sidebar(self):
        app = self.app
        e = app.engine
        for i in range(4):
            start(e, i)
        async with app.run_test(size=(152, 44)) as pilot:
            await pilot.press("alt+2", "a")
            selected = app.focused
            finish(e, 1, 110)
            finish(e, 2, 135)
            await pilot.pause(0.35)
            self.assertEqual(app.order, (0, 3, 2, 1))
            self.assertEqual(tuple(w.slot for w in app.grid.children), app.order)
            self.assertGreater(app.panels[1].region.y, app.panels[3].region.y)
            self.assertIs(app.focused, selected)
            self.assertEqual(app.details.agents.highlighted, 3)
            self.assertIn("Codex 4", str(app.details.breakdown.content))
            self.assertIn("Codex 4", str(app.panels[1].header_line.content))
            await pilot.press("b")
            self.assertEqual(e.board.panes[1].draft, "ab")
            self.assertEqual(selected.text, "ab")
            await pilot.press("alt+2", "q", "tab", "w", "shift+tab")
            self.assertIs(app.focused, app.panels[3].editor)
            self.assertEqual([p.draft for p in e.board.panes], ["", "ab", "w", "q"])
            await pilot.click("#usage-list", offset=(2, 6))
            await pilot.pause(0.2)
            self.assertIs(app.focused, selected)
            e.submit = AsyncMock()
            await pilot.press("enter")
            await pilot.pause(0.15)
            e.submit.assert_awaited_once_with(e.board.panes[1], "ab")
            start(e, 1, "resumed")
            await pilot.pause(0.25)
            self.assertEqual(app.order, (0, 1, 3, 2))
            self.assertIs(app.focused, selected)
            self.assertIn("Codex 2", str(app.details.breakdown.content))

    async def test_summary_requested_without_changing_model_effort(self):
        e = self.app.engine
        e.online = True
        e.server.call = AsyncMock(return_value={"turn": {"id": "s"}})
        await e.submit(e.board.panes[0], "Check the totals")
        payload = e.server.call.await_args.args[1]
        self.assertEqual(payload["summary"], "auto")
        self.assertEqual((payload["model"], payload["effort"]), ("gpt-6.3-astra", "high"))
        await e.close()
