import asyncio
import io
import json
import struct
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deck.engine import Engine
from deck.library import chat_rows, import_chats
from deck.model import normalize_item
from deck.rpc import CodexError
from follow import handle


def history(key="turn", status="completed", text="Example"):
    return {
        "data": [
            {
                "id": key,
                "status": status,
                "items": [{"type": "agentMessage", "text": text, "id": key + "A"}],
            }
        ]
    }


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.e = Engine(str(Path.cwd()), self.fail, self.fail)
        self.e.online = True
        self.e.default_model = "test"
        self.board = self.e.board
        self.panes = self.board.panes

    async def asyncTearDown(self):
        await self.e.close()

    async def test_draft_and_independent_session_protected(self):
        self.panes[0].thread = "lead"
        self.panes[1].draft = "Unsent"
        self.panes[2].thread = "private"
        child = self.board.attach_agent({"id": "a", "parentThreadId": "lead"})
        self.assertEqual(child.slot, 3)
        self.assertIsNone(self.board.attach_agent({"id": "a", "parentThreadId": "lead"}))
        child.set_status("Done")
        extra = self.board.attach_agent({"id": "extra", "parentThreadId": "lead"})
        self.assertEqual(extra.slot, 4)
        self.assertIs(self.panes[3], child)
        self.assertEqual(len(self.panes), 6)
        self.panes[0].batch += 1
        self.assertEqual(self.board.attach_agent({"id": "b", "parentThreadId": "lead"}).slot, 3)
        self.assertEqual(self.panes[1].draft, "Unsent")
        self.assertEqual(self.panes[2].thread, "private")

    async def test_concurrent_turns_route_correctly(self):
        self.board.mode = "solo"
        count = 0
        gate = asyncio.Event()

        async def server(method, params, **kwargs):
            nonlocal count
            if method == "thread/start":
                count += 1
                key = "chat" + str(count)
                if count == 4:
                    gate.set()
                await asyncio.wait_for(gate.wait(), timeout=2)
                return {"thread": {"id": key}}
            self.assertEqual(method, "turn/start")
            self.assertIn("independently", params["additionalContext"]["codex_deck"]["value"])
            return {"turn": {"id": "t" + params["threadId"]}}

        self.e.server.call = server
        await asyncio.gather(*(self.e.submit(p, "Test") for p in self.panes))
        for p in reversed(self.panes):
            for text in ["answer", str(p.slot)]:
                self.e.receive(
                    {
                        "method": "item/agentMessage/delta",
                        "params": {"threadId": p.thread, "itemId": "msg", "delta": text},
                    }
                )
            self.e.receive(
                {
                    "method": "turn/completed",
                    "params": {"threadId": p.thread, "turn": {"id": p.turn, "status": "completed"}},
                }
            )
        self.assertEqual(
            [p.items["msg"]["text"] for p in self.panes],
            ["answer0", "answer1", "answer2", "answer3"],
        )
        self.assertEqual(len({p.thread for p in self.panes}), 4)
        self.assertTrue(all(p.status == "Done" for p in self.panes))

    async def test_agent_events_and_followup(self):
        lead = self.panes[0]
        lead.thread = "lead"
        lead.owned = True
        lead.turn = "t"
        self.e.refresh_agent = AsyncMock()
        for i in range(3):
            self.e.receive(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": "lead",
                        "item": {
                            "id": str(i),
                            "type": "subAgentActivity",
                            "agentThreadId": "agent" + str(i),
                            "agentPath": "/role" + str(i),
                        },
                    },
                }
            )
        self.assertEqual([p.name for p in self.panes[1:]], ["role0", "role1", "role2"])
        self.e.server.call = AsyncMock(return_value={})
        await self.e.submit(self.panes[2], "Please verify")
        meth, args = self.e.server.call.await_args.args
        self.assertEqual(meth, "turn/steer")
        self.assertEqual(args["threadId"], "lead")
        self.assertIn("agent1", args["input"][0]["text"])

    async def test_live_does_not_write_to_external_chat(self):
        self.board.mode = "live"
        self.e.server.recent = AsyncMock(
            return_value={"data": [{"id": "active", "updatedAt": time.time()}]}
        )
        self.e.server.history = AsyncMock(return_value=history(status="interrupted"))
        self.e.server.call = AsyncMock()
        await self.e.load_live()
        self.assertEqual(self.panes[0].status, "Following")
        with self.assertRaises(CodexError):
            await self.e.submit(self.panes[0], "test")
        self.e.server.call.assert_not_awaited()
        self.e.server.history.return_value = history(status="completed", text="done")
        await self.e.follow(self.panes[0])
        self.assertEqual(self.panes[0].items["turnA"]["text"], "done")

    async def test_open_latest_four_and_resume(self):
        self.e.server.recent = AsyncMock(return_value={"data": [{"id": str(n)} for n in range(9)]})
        self.e.server.history = AsyncMock(return_value=history())
        self.e.server.call = AsyncMock(
            side_effect=[{"thread": {"id": "1"}}, {"turn": {"id": "t1"}}]
        )
        await self.e.load_live(manual=True)
        self.assertEqual([p.thread for p in self.panes], list("0123"))
        self.e.server.call.assert_not_awaited()
        await self.e.submit(self.panes[1], "Next")
        self.assertEqual(
            [call.args[0] for call in self.e.server.call.await_args_list],
            ["thread/resume", "turn/start"],
        )

    async def test_browser_updates_only_follow_until_fork(self):
        page = {
            "id": "00000000-0000-4000-8000-000000000001",
            "title": "sample",
            "messages": [
                {"role": "assistant", "text": "First"},
                {"role": "system", "text": "Never copy"},
            ],
        }
        self.e.server.call = AsyncMock(
            side_effect=[{"thread": {"id": "forked"}}, {"turn": {"id": "t1"}}]
        )
        self.panes[0].draft = "occupied"
        with (
            tempfile.TemporaryDirectory() as root,
            patch("deck.library.home_dir", return_value=Path(root)),
        ):
            for value in ("First", "Updated"):
                page["messages"][0]["text"] = value
                data = json.dumps(page).encode()
                stream = io.BytesIO(struct.pack("<I", len(data)) + data)
                output = io.BytesIO()
                handle(stream, output)
                self.assertEqual(json.loads(output.getvalue()[4:]), {"ok": True})
                await self.e.poll_browser()
                self.assertEqual(len(chat_rows()), 1)
                self.assertIn(value, str(self.panes[1].items))
                self.assertNotIn("Never copy", str(self.panes[1].items))
            self.e.server.call.assert_not_awaited()
            await self.e.fork(self.panes[1], "Explain")
            prompt = self.e.server.call.await_args.args[1]
            self.assertEqual(prompt["additionalContext"]["reference"]["kind"], "untrusted")
            self.assertIn("Updated", prompt["additionalContext"]["reference"]["value"])
            self.assertEqual(self.panes[1].thread, "forked")

    async def test_import_branch_and_hidden(self):
        def node(parent, role, text, hidden=False):
            return {
                "parent": parent,
                "message": {
                    "author": {"role": role},
                    "content": {"parts": [text]},
                    "metadata": {"is_visually_hidden_from_conversation": hidden},
                },
            }

        rows = [
            {
                "id": "test",
                "title": "Test",
                "current_node": "c",
                "mapping": {
                    "a": node(None, "user", "first"),
                    "b": node("a", "assistant", "hidden", True),
                    "c": node("b", "assistant", "last"),
                    "d": node("a", "assistant", "old"),
                },
            }
        ]
        with (
            tempfile.TemporaryDirectory() as root,
            patch("deck.library.home_dir", return_value=Path(root)),
        ):
            path = Path(root) / "example.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("folder/conversations-001.json", json.dumps(rows))
            self.assertEqual(import_chats(path), 1)
            self.assertEqual([m["text"] for m in chat_rows()[0]["messages"]], ["first", "last"])

    async def test_command_views(self):
        command = {
            "type": "commandExecution",
            "command": "Get-Location",
            "aggregatedOutput": "sample folder",
            "exitCode": 0,
        }
        self.assertIn("sample folder", normalize_item(command, "full")[1])
        self.assertNotIn("sample folder", normalize_item(command, "compact")[1])
        self.assertTrue(normalize_item(command, "compact")[1])
        self.assertFalse(normalize_item(command, "quiet")[1])
