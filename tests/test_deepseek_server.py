"""Protocol tests for the DeepSeek app-server shim against a mocked DeepSeek API."""

import asyncio
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "deepseek_app_server.py"


class MockDeepSeek(http.server.BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        MockDeepSeek.requests.append(body)
        messages = body.get("messages") or []
        tools = body.get("tools") or []
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = m.get("content") or ""
                break
        pending_tool = bool(messages) and messages[-1].get("role") == "tool"

        if tools and not pending_tool and "TOOL_TEST" in last_user:
            chunks = [
                {"choices": [{"delta": {"content": "Running a check. "}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call_1", "type": "function",
                     "function": {"name": "run_command", "arguments": json.dumps({"command": "echo hello-ds"})}}
                ]}}]},
                {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}},
            ]
        elif tools and not pending_tool and "WRITE_TEST" in last_user:
            chunks = [
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call_w", "type": "function",
                     "function": {"name": "write_file", "arguments": json.dumps({"path": "note.txt", "content": "hello deepseek"})}}
                ]}}]},
                {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14}},
            ]
        elif tools and not pending_tool and "READ_TEST" in last_user:
            chunks = [
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call_r", "type": "function",
                     "function": {"name": "read_file", "arguments": json.dumps({"path": "note.txt"})}}
                ]}}]},
                {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14}},
            ]
        else:
            reply = "All done!"
            if pending_tool and "TOOL_TEST" in last_user:
                reply = "Command finished: " + (messages[-1].get("content") or "")
            chunks = [
                {"choices": [{"delta": {"content": reply[:4]}}]},
                {"choices": [{"delta": {"content": reply[4:]}}]},
                {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}},
            ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class ShimClient:
    def __init__(self, proc):
        self.proc = proc
        self.seq = 0
        self.pending = {}
        self.events = asyncio.Queue()
        self.requests = []
        self.approach = "accept"
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            msg = json.loads(line.decode("utf-8"))
            if "method" in msg and "id" in msg:
                self.requests.append(msg)
                if self.approach == "accept":
                    result = {"decision": "accept"}
                else:
                    result = {"decision": "decline"}
                self.proc.stdin.write((json.dumps({"id": msg["id"], "result": result}) + "\n").encode())
                await self.proc.stdin.drain()
            elif "method" in msg:
                await self.events.put(msg)
            else:
                fut = self.pending.pop(msg.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(msg)

    async def call(self, method, params=None):
        self.seq += 1
        ident = self.seq
        fut = asyncio.get_running_loop().create_future()
        self.pending[ident] = fut
        self.proc.stdin.write((json.dumps({"id": ident, "method": method, "params": params or {}}) + "\n").encode())
        await self.proc.stdin.drain()
        return await asyncio.wait_for(fut, 20)

    async def wait_turn(self, timeout=20):
        notes = []
        while True:
            msg = await asyncio.wait_for(self.events.get(), timeout)
            notes.append(msg)
            if msg.get("method") == "turn/completed":
                return notes


class DeepSeekShimTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        MockDeepSeek.requests = []
        self.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), MockDeepSeek)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.home = tempfile.mkdtemp(prefix="dsdeck-home-")
        self.work = tempfile.mkdtemp(prefix="dsdeck-work-")
        env = os.environ.copy()
        env.update({
            "DEEPSEEK_API_KEY": "test-key",
            "DEEPSEEK_BASE_URL": "http://127.0.0.1:" + str(self.port),
            "DEEPSEEK_DECK_HOME": self.home,
        })
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, str(SHIM), "app-server", "--stdio",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env,
        )
        self.client = ShimClient(self.proc)
        res = await self.client.call("initialize", {"clientInfo": {"name": "test"}})
        self.assertIn("result", res)

    async def asyncTearDown(self):
        self.client.task.cancel()
        try:
            self.proc.kill()
        except ProcessLookupError:
            pass
        self.httpd.shutdown()
        self.httpd.server_close()

    async def test_account_models_threads_and_turn(self):
        acct = await self.client.call("account/read", {})
        self.assertFalse(acct["result"].get("requiresOpenaiAuth"))
        models = await self.client.call("model/list", {})
        names = [m["model"] for m in models["result"]["data"]]
        self.assertIn("deepseek-chat", names)

        started = await self.client.call("thread/start", {"cwd": self.work, "model": "deepseek-chat"})
        thread = started["result"]["thread"]["id"]

        # simple text turn
        turn = await self.client.call("turn/start", {
            "threadId": thread,
            "input": [{"type": "text", "text": "Say hi"}],
            "model": "deepseek-chat",
            "sandboxPolicy": {"type": "workspaceWrite"},
            "approvalPolicy": "never",
        })
        self.assertIn("result", turn)
        notes = await self.client.wait_turn()
        methods = [n["method"] for n in notes]
        self.assertIn("turn/started", methods)
        self.assertIn("item/agentMessage/delta", methods)
        final = notes[-1]["params"]["turn"]
        self.assertEqual(final["status"], "completed")
        self.assertTrue(any(i.get("type") == "agentMessage" and i.get("text") == "All done!" for i in final["items"]))
        self.assertIn("thread/tokenUsage/updated", methods)

        # tool call turn (run_command requires approval in on-request mode)
        self.client.approach = "accept"
        await self.client.call("turn/start", {
            "threadId": thread,
            "input": [{"type": "text", "text": "TOOL_TEST run it"}],
            "model": "deepseek-chat",
            "sandboxPolicy": {"type": "workspaceWrite"},
            "approvalPolicy": "on-request",
        })
        notes = await self.client.wait_turn()
        final = notes[-1]["params"]["turn"]
        self.assertEqual(final["status"], "completed")
        cmds = [i for i in final["items"] if i.get("type") == "commandExecution"]
        self.assertTrue(cmds)
        self.assertEqual(cmds[-1].get("exitCode"), 0)
        self.assertIn("hello-ds", cmds[-1].get("aggregatedOutput") or "")
        self.assertTrue(any(r.get("method") == "item/commandExecution/requestApproval" for r in self.client.requests))

        # write_file then read_file
        await self.client.call("turn/start", {
            "threadId": thread,
            "input": [{"type": "text", "text": "WRITE_TEST"}],
            "model": "deepseek-chat",
            "sandboxPolicy": {"type": "workspaceWrite"},
            "approvalPolicy": "never",
        })
        await self.client.wait_turn()
        self.assertEqual((Path(self.work) / "note.txt").read_text(), "hello deepseek")
        await self.client.call("turn/start", {
            "threadId": thread,
            "input": [{"type": "text", "text": "READ_TEST"}],
            "model": "deepseek-chat",
            "sandboxPolicy": {"type": "workspaceWrite"},
            "approvalPolicy": "never",
        })
        notes = await self.client.wait_turn()
        self.assertEqual(notes[-1]["params"]["turn"]["status"], "completed")
        tool_payloads = [
            req["messages"][-1].get("content") or ""
            for req in MockDeepSeek.requests
            if req.get("messages") and req["messages"][-1].get("role") == "tool"
        ]
        self.assertTrue(any("hello deepseek" in payload for payload in tool_payloads))

        # history and listing
        listed = await self.client.call("thread/list", {"limit": 10})
        self.assertTrue(any(r["id"] == thread for r in listed["result"]["data"]))
        turns = await self.client.call("thread/turns/list", {"threadId": thread, "limit": 10})
        self.assertEqual(len(turns["result"]["data"]), 4)


if __name__ == "__main__":
    unittest.main()

