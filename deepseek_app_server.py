#!/usr/bin/env python3
"""DeepSeek app-server: Codex app-server compatible JSON-RPC stdio shim backed by DeepSeek.

Codex Deck (this fork) launches it as:
    python deepseek_app_server.py app-server --stdio

It implements the subset of the Codex app-server protocol used by the Deck TUI:
  initialize, account/read, model/list, config/read, project/list,
  thread/list, thread/read, thread/turns/list, thread/start, thread/resume,
  thread/fork, turn/start, turn/steer, turn/interrupt, skills/list,
  mcpServerStatus/list
Turns are executed against the DeepSeek API (OpenAI compatible chat completions)
with function calling tools (run_command, read_file, write_file) and results are
streamed back as Codex app-server notifications.
"""
import asyncio
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HOME = Path(os.environ.get("DEEPSEEK_DECK_HOME") or (Path.home() / ".deepseek-deck"))
THREADS = HOME / "threads"
THREADS.mkdir(parents=True, exist_ok=True)
BASE_URL = (os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
DEFAULT_MODEL = os.environ.get("DEEPSEEK_DEFAULT_MODEL") or "deepseek-chat"
CONTEXT_WINDOW = int(os.environ.get("DEEPSEEK_CONTEXT_WINDOW") or "65536")
MAX_STEPS = int(os.environ.get("DEEPSEEK_MAX_STEPS") or "24")
COMMAND_TIMEOUT = int(os.environ.get("DEEPSEEK_COMMAND_TIMEOUT") or "180")

WRITE_LOCK = threading.Lock()


class RpcError(Exception):
    pass


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False)
    with WRITE_LOCK:
        sys.stdout.write(line)
        sys.stdout.write("\n")
        sys.stdout.flush()


def now_ms():
    return int(time.time() * 1000)


def new_id(prefix=""):
    return prefix + uuid.uuid4().hex[:16]


def compact(text, limit=80):
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def load_key():
    key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if key:
        return key
    try:
        cfg = json.loads((HOME / "config.json").read_text())
        return str(cfg.get("api_key") or "").strip()
    except Exception:
        return ""


def model_catalog():
    raw = os.environ.get("DEEPSEEK_MODELS") or "deepseek-chat,deepseek-reasoner"
    labels = {
        "deepseek-chat": "DeepSeek Chat (V3)",
        "deepseek-reasoner": "DeepSeek Reasoner",
    }
    rows = []
    for item in raw.split(","):
        name = item.strip()
        if not name:
            continue
        rows.append({
            "id": name,
            "model": name,
            "displayName": labels.get(name, name),
            "hidden": False,
            "supportedReasoningEfforts": [
                {"reasoningEffort": "high", "description": "Use the model's built-in reasoning"},
            ],
            "defaultReasoningEffort": "high",
        })
    return rows


def model_names():
    return {row["model"] for row in model_catalog()}


def model_supports_tools(model):
    return "reasoner" not in (model or "").lower()


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command inside the project folder. Returns the exit code and combined stdout/stderr output.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to execute."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from disk. Paths are resolved relative to the project folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path, relative to the project or absolute."},
                    "start_line": {"type": "integer", "description": "First line to return (1-based)."},
                    "lines": {"type": "integer", "description": "How many lines to return (default 400, max 2000)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a text file in the project folder with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path, relative to the project or absolute."},
                    "content": {"type": "string", "description": "Full file content to write."},
                },
                "required": ["path", "content"],
            },
        },
    },
]


def resolve_path(cwd, raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path(cwd) / p
    try:
        return p.resolve()
    except Exception:
        return p


def extract_text(parts):
    if isinstance(parts, str):
        return parts
    out = []
    for part in parts or []:
        if isinstance(part, dict):
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                out.append(part["text"])
            elif part.get("type") in ("image", "localImage"):
                out.append("[image attachment]")
    return "\n".join(out).strip()


def system_prompt(thread, sandbox, approval):
    cwd = thread.get("cwd") or "."
    if sandbox == "readOnly":
        mode = "Read-only sandbox: you may read files, but must not modify anything or run commands."
    elif sandbox == "dangerFullAccess":
        mode = "Full access sandbox: you may read and write anywhere and run commands without restriction."
    else:
        mode = "Workspace sandbox: edit files inside the project folder and run commands to build and test your work."
    return (
        "You are DeepSeek running as a coding agent inside DeepSeek Deck, a terminal dashboard with multiple panes. "
        "Your working directory is " + cwd + ". " + mode + " "
        "Use the provided tools to inspect and change the project. Prefer making real edits over describing them. "
        "Keep answers concise. When you finish a task, briefly summarise what you changed or found."
    )


class Store:
    def __init__(self):
        self.threads = {}
        self.load()

    def load(self):
        for path in THREADS.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("id"):
                    self.threads[data["id"]] = data
            except Exception:
                pass

    def save(self, thread):
        path = THREADS / (thread["id"] + ".json")
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(thread, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass


def usage_payload(thread):
    u = thread.get("usage") or {}
    total = int(u.get("totalTokens") or 0)
    inputs = int(u.get("inputTokens") or 0)
    outputs = int(u.get("outputTokens") or 0)
    last = u.get("last") or {"totalTokens": total, "inputTokens": inputs, "outputTokens": outputs}
    return {
        "total": {"totalTokens": total, "inputTokens": inputs, "outputTokens": outputs},
        "last": last,
        "modelContextWindow": CONTEXT_WINDOW,
    }


def thread_info(thread, include_turns=False):
    out = {
        "id": thread["id"],
        "name": thread.get("name") or "",
        "title": thread.get("name") or "",
        "preview": thread.get("preview") or "",
        "cwd": thread.get("cwd") or "",
        "model": thread.get("model") or DEFAULT_MODEL,
        "reasoningEffort": thread.get("reasoningEffort") or "high",
        "createdAt": thread.get("createdAt"),
        "updatedAt": thread.get("updatedAt"),
        "status": "idle",
        "canAcceptDirectInput": True,
        "path": str(THREADS / (thread["id"] + ".json")),
        "tokenUsage": usage_payload(thread),
    }
    if thread.get("parentThreadId"):
        out["parentThreadId"] = thread["parentThreadId"]
    if thread.get("agentRole"):
        out["agentRole"] = thread["agentRole"]
    if thread.get("agentNickname"):
        out["agentNickname"] = thread["agentNickname"]
    if include_turns:
        out["turns"] = thread.get("turns") or []
    return out


def _consume_completion(msg, out):
    if isinstance(msg.get("error"), dict):
        out["error"] = msg["error"].get("message") or str(msg["error"])
        return
    if msg.get("usage"):
        out["usage"] = msg["usage"]
    for choice in msg.get("choices") or []:
        m = choice.get("message") or {}
        rc = m.get("reasoning_content")
        if rc:
            out["reasoning"] += rc
        if m.get("content"):
            out["content"] += m["content"]
        for tc in m.get("tool_calls") or []:
            out["tool_calls"].append(tc)


def _http_stream(key, messages, model, tools, cancel, on_chunk):
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=data,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    out = {"content": "", "reasoning": "", "tool_calls": [], "usage": {}}
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            ctype = resp.headers.get("Content-Type") or ""
            if "event-stream" not in ctype:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    msg = json.loads(raw)
                except Exception:
                    return {"error": "Unexpected DeepSeek response: " + raw[:300]}
                _consume_completion(msg, out)
                return out
            calls = {}
            for rawline in resp:
                if cancel.is_set():
                    return {"cancelled": True, "content": out["content"], "reasoning": out["reasoning"], "tool_calls": [], "usage": out["usage"]}
                line = rawline.decode("utf-8", "replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    event = json.loads(body)
                except Exception:
                    continue
                if event.get("usage"):
                    out["usage"] = event["usage"]
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or choice.get("message") or {}
                    rc = delta.get("reasoning_content")
                    if rc:
                        out["reasoning"] += rc
                        on_chunk("reasoning", rc)
                    ct = delta.get("content")
                    if ct:
                        out["content"] += ct
                        on_chunk("content", ct)
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = calls.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
            out["tool_calls"] = [calls[k] for k in sorted(calls)]
            return out
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        return {"error": "DeepSeek API error " + str(exc.code) + ": " + detail}
    except Exception as exc:
        return {"error": "DeepSeek request failed: " + str(exc)}


class AppServer:
    def __init__(self):
        self.store = Store()
        self.pending = {}
        self.seq = 0
        self.active_turns = {}
        self.loop = None

    def next_request_id(self):
        self.seq += 1
        return "dsr-" + str(self.seq)

    async def ask_client(self, method, params, timeout=900):
        rid = self.next_request_id()
        fut = self.loop.create_future()
        self.pending[rid] = fut
        emit({"id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self.pending.pop(rid, None)

    async def handle(self, msg):
        if "method" not in msg:
            if "id" in msg:
                fut = self.pending.get(msg["id"])
                if fut and not fut.done():
                    fut.set_result(msg)
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        ident = msg.get("id")
        if ident is None:
            return
        try:
            result = await self.dispatch(method, params)
        except RpcError as exc:
            emit({"id": ident, "error": {"code": -32000, "message": str(exc)}})
            return
        except Exception as exc:
            emit({"id": ident, "error": {"code": -32603, "message": str(exc)}})
            return
        emit({"id": ident, "result": result if result is not None else {}})

    async def dispatch(self, method, params):
        if method == "initialize":
            return {"userAgent": "deepseek-app-server/1.0"}
        if method == "account/read":
            return {"requiresOpenaiAuth": False, "account": {"type": "apiKey", "email": "deepseek@local", "planType": "api"}}
        if method == "account/rateLimits/read":
            return {"rateLimits": {}}
        if method == "model/list":
            return {"data": model_catalog(), "nextCursor": None}
        if method == "config/read":
            cwd = params.get("cwd") or os.getcwd()
            return {"config": {"default_permissions": "workspaceWrite", "cwd": cwd}}
        if method == "project/list":
            return {"data": [], "nextCursor": None}
        if method == "skills/list":
            return {"data": []}
        if method == "mcpServerStatus/list":
            return {"data": []}
        if method == "thread/list":
            return self.thread_list(params)
        if method == "thread/read":
            t = self.store.threads.get(params.get("threadId"))
            if not t:
                raise RpcError("Thread not found: " + str(params.get("threadId")))
            return {"thread": thread_info(t, include_turns=bool(params.get("includeTurns"))), "model": t.get("model") or DEFAULT_MODEL, "cwd": t.get("cwd") or ""}
        if method == "thread/turns/list":
            return self.turns_list(params)
        if method == "thread/start":
            return self.thread_start(params)
        if method == "thread/resume":
            t = self.store.threads.get(params.get("threadId"))
            if not t:
                raise RpcError("Thread not found: " + str(params.get("threadId")))
            return {"thread": thread_info(t), "model": t.get("model") or DEFAULT_MODEL, "cwd": t.get("cwd") or ""}
        if method == "thread/fork":
            return self.thread_fork(params)
        if method == "thread/images/read":
            return {"images": []}
        if method == "turn/start":
            return self.turn_start(params)
        if method == "turn/steer":
            return self.turn_steer(params)
        if method == "turn/interrupt":
            return self.turn_interrupt(params)
        if method in ("account/login/start", "account/login/cancel"):
            raise RpcError("DeepSeek Deck uses DEEPSEEK_API_KEY; browser login is not available.")
        raise RpcError("Method not found: " + str(method))

    # ---------- threads ----------
    def thread_list(self, params):
        term = (params.get("searchTerm") or "").strip().lower()
        parent = params.get("parentThreadId")
        rows = []
        for t in self.store.threads.values():
            if parent and t.get("parentThreadId") != parent:
                continue
            hay = ((t.get("name") or "") + " " + (t.get("preview") or "")).lower()
            if term and term not in hay:
                continue
            rows.append({
                "id": t["id"],
                "name": t.get("name") or "",
                "preview": t.get("preview") or "",
                "cwd": t.get("cwd") or "",
                "updatedAt": t.get("updatedAt") or 0,
                "statusText": "DeepSeek",
            })
        rows.sort(key=lambda r: r.get("updatedAt") or 0, reverse=True)
        return {"data": rows, "nextCursor": None}

    def turns_list(self, params):
        t = self.store.threads.get(params.get("threadId"))
        if not t:
            return {"data": [], "nextCursor": None}
        turns = t.get("turns") or []
        try:
            limit = int(params.get("limit") or 50)
        except Exception:
            limit = 50
        return {"data": json.loads(json.dumps(list(reversed(turns))[:limit])), "nextCursor": None}

    def thread_start(self, params):
        cwd = params.get("cwd") or os.getcwd()
        model = params.get("model") or DEFAULT_MODEL
        if model not in model_names():
            model = DEFAULT_MODEL
        thread = {
            "id": str(uuid.uuid4()),
            "name": "",
            "preview": "",
            "cwd": cwd,
            "model": model,
            "reasoningEffort": params.get("effort") or "high",
            "createdAt": now_ms(),
            "updatedAt": now_ms(),
            "turns": [],
            "messages": [],
            "usage": {"totalTokens": 0, "inputTokens": 0, "outputTokens": 0},
            "parentThreadId": None,
            "agentRole": None,
            "agentNickname": None,
        }
        self.store.threads[thread["id"]] = thread
        self.store.save(thread)
        return {"thread": thread_info(thread), "model": model, "cwd": cwd}

    def thread_fork(self, params):
        src = self.store.threads.get(params.get("threadId"))
        if not src:
            raise RpcError("Thread not found: " + str(params.get("threadId")))
        cwd = params.get("cwd") or src.get("cwd") or os.getcwd()
        model = params.get("model") or src.get("model") or DEFAULT_MODEL
        if model not in model_names():
            model = DEFAULT_MODEL
        thread = {
            "id": str(uuid.uuid4()),
            "name": src.get("name") or "",
            "preview": src.get("preview") or "",
            "cwd": cwd,
            "model": model,
            "reasoningEffort": params.get("effort") or src.get("reasoningEffort") or "high",
            "createdAt": now_ms(),
            "updatedAt": now_ms(),
            "turns": [],
            "messages": json.loads(json.dumps(src.get("messages") or [])),
            "usage": {"totalTokens": 0, "inputTokens": 0, "outputTokens": 0},
            "parentThreadId": None,
            "agentRole": None,
            "agentNickname": None,
        }
        self.store.threads[thread["id"]] = thread
        self.store.save(thread)
        return {"thread": thread_info(thread), "model": model, "cwd": cwd}

    # ---------- turns ----------
    def turn_start(self, params):
        thread = self.store.threads.get(params.get("threadId"))
        if not thread:
            raise RpcError("Thread not found — start or resume the thread first.")
        if thread["id"] in self.active_turns:
            raise RpcError("A turn is already running on this thread.")
        text = extract_text(params.get("input"))
        model = params.get("model") or thread.get("model") or DEFAULT_MODEL
        if model not in model_names():
            model = DEFAULT_MODEL
        sandbox = (params.get("sandboxPolicy") or {}).get("type") or "workspaceWrite"
        approval = params.get("approvalPolicy") or "on-request"
        additional = params.get("additionalContext") or {}
        turn_id = str(uuid.uuid4())
        turn = {"id": turn_id, "status": "inProgress", "items": [], "completedAt": None}
        thread.setdefault("turns", []).append(turn)
        thread["model"] = model
        thread["reasoningEffort"] = params.get("effort") or thread.get("reasoningEffort") or "high"
        thread["updatedAt"] = now_ms()
        cancel = asyncio.Event()
        active = {"turn_id": turn_id, "cancel": cancel, "steer": []}
        self.active_turns[thread["id"]] = active
        task = asyncio.create_task(self.run_turn(thread, turn, text, model, sandbox, approval, additional, active))
        active["task"] = task
        self.store.save(thread)
        return {"turn": {"id": turn_id, "status": "inProgress", "items": []}}

    def turn_steer(self, params):
        active = self.active_turns.get(params.get("threadId"))
        text = extract_text(params.get("input"))
        if active and params.get("expectedTurnId") in (None, "", active["turn_id"]) and text:
            active["steer"].append(text)
        return {}

    def turn_interrupt(self, params):
        active = self.active_turns.get(params.get("threadId"))
        if active and params.get("turnId") in (None, "", active["turn_id"]):
            active["cancel"].set()
        return {}

    async def ask_approval(self, thread, turn, item_id, method, extra, active):
        params = {"threadId": thread["id"], "turnId": turn["id"], "itemId": item_id}
        params.update(extra)
        wait = asyncio.ensure_future(self.ask_client(method, params))
        stop = asyncio.ensure_future(active["cancel"].wait())
        done, pending = await asyncio.wait({wait, stop}, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        if stop in done and active["cancel"].is_set():
            return "cancel"
        try:
            msg = wait.result()
        except Exception:
            return "decline"
        if not isinstance(msg, dict) or msg.get("error"):
            return "decline"
        res = msg.get("result") or {}
        if isinstance(res, dict) and res.get("decision") in ("accept", "acceptForSession"):
            return res["decision"]
        return "decline"

    def note_usage(self, thread, usage):
        if not isinstance(usage, dict):
            return
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        total = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
        if total <= 0:
            return
        acc = thread.setdefault("usage", {"totalTokens": 0, "inputTokens": 0, "outputTokens": 0})
        acc["totalTokens"] = int(acc.get("totalTokens") or 0) + total
        acc["inputTokens"] = int(acc.get("inputTokens") or 0) + prompt_tokens
        acc["outputTokens"] = int(acc.get("outputTokens") or 0) + completion_tokens
        acc["last"] = {"totalTokens": total, "inputTokens": prompt_tokens, "outputTokens": completion_tokens}
        emit({"method": "thread/tokenUsage/updated", "params": {"threadId": thread["id"], "tokenUsage": usage_payload(thread)}})

    async def call_deepseek(self, messages, model, tools, cancel, on_chunk):
        key = load_key()
        if not key:
            return {"error": "DEEPSEEK_API_KEY is not set. Export it or write {\"api_key\": \"...\"} to " + str(HOME / "config.json")}
        loop = asyncio.get_running_loop()

        def chunk_cb(kind, delta):
            loop.call_soon_threadsafe(on_chunk, kind, delta)

        def work():
            return _http_stream(key, messages, model, tools, cancel, chunk_cb)

        return await loop.run_in_executor(None, work)

    async def execute_tool(self, thread, turn, active, call_id, name, args, sandbox, approval):
        tid = thread["id"]
        cwd = thread.get("cwd") or os.getcwd()
        if not isinstance(args, dict):
            args = {}

        if name == "run_command":
            command = str(args.get("command") or "").strip()
            if not command:
                return "Error: no command supplied."
            if sandbox == "readOnly":
                return "Blocked: this chat uses the read-only sandbox, so commands are not allowed."
            item_id = new_id("cmd.")
            item = {"id": item_id, "type": "commandExecution", "command": command, "status": "inProgress", "aggregatedOutput": "", "exitCode": None}
            turn["items"].append(item)
            emit({"method": "item/started", "params": {"threadId": tid, "item": {"id": item_id, "type": "commandExecution", "command": command, "status": "inProgress"}}})
            if approval == "on-request":
                decision = await self.ask_approval(
                    thread, turn, item_id, "item/commandExecution/requestApproval",
                    {"command": command, "reason": "Run command in " + str(cwd), "availableDecisions": ["accept", "acceptForSession", "decline", "cancel"]},
                    active,
                )
                if decision not in ("accept", "acceptForSession"):
                    item.update({"status": "declined", "exitCode": None, "aggregatedOutput": "Declined by user."})
                    emit({"method": "item/completed", "params": {"threadId": tid, "item": {"id": item_id, "type": "commandExecution", "command": command, "aggregatedOutput": "Declined by user.", "exitCode": None, "status": "declined"}}})
                    return "The user declined to run this command."
            try:
                proc = await asyncio.create_subprocess_shell(
                    command,
                    cwd=cwd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            except Exception as exc:
                err = "Failed to start command: " + str(exc)
                item.update({"status": "failed", "aggregatedOutput": err})
                emit({"method": "item/completed", "params": {"threadId": tid, "item": {"id": item_id, "type": "commandExecution", "command": command, "aggregatedOutput": err, "exitCode": None, "status": "failed"}}})
                return err
            chunks = []

            async def pump():
                while True:
                    data = await proc.stdout.read(4096)
                    if not data:
                        break
                    text = data.decode("utf-8", "replace")
                    chunks.append(text)
                    emit({"method": "item/commandExecution/outputDelta", "params": {"threadId": tid, "itemId": item_id, "delta": text}})

            pump_task = asyncio.create_task(pump())
            wait_task = asyncio.create_task(proc.wait())
            stop_task = asyncio.create_task(active["cancel"].wait())
            done, pending = await asyncio.wait({wait_task, stop_task}, timeout=COMMAND_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
            timed_out = not done
            if timed_out or active["cancel"].is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                if wait_task in pending:
                    wait_task.cancel()
            for p in pending:
                if p is not pump_task:
                    p.cancel()
            try:
                await pump_task
            except Exception:
                pass
            full = "".join(chunks)
            code = proc.returncode
            status = "failed" if (timed_out or active["cancel"].is_set() or code not in (0, None)) else "completed"
            if timed_out:
                full += "\n[command timed out after " + str(COMMAND_TIMEOUT) + "s]"
            if active["cancel"].is_set():
                full += "\n[interrupted]"
            item.update({"aggregatedOutput": full, "exitCode": code, "status": status})
            emit({"method": "item/completed", "params": {"threadId": tid, "item": {"id": item_id, "type": "commandExecution", "command": command, "aggregatedOutput": full, "exitCode": code, "status": status}}})
            body = full
            if len(body) > 12000:
                body = body[:6000] + "\n...[" + str(len(full) - 9000) + " chars omitted]...\n" + full[-3000:]
            return ("exit code: " + str(code) + ("\n" + body if body else " (no output)"))

        if name == "read_file":
            path = resolve_path(cwd, str(args.get("path") or ""))
            if not path:
                return "Error: no path supplied."
            if not path.is_file():
                return "Error: file not found: " + str(path)
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception as exc:
                return "Error reading file: " + str(exc)
            try:
                start = max(1, int(args.get("start_line") or 1))
                count = min(2000, max(1, int(args.get("lines") or 400)))
            except Exception:
                start, count = 1, 400
            chunk = lines[start - 1:start - 1 + count]
            numbered = "\n".join(str(i) + ": " + line for i, line in enumerate(chunk, start))
            return numbered if numbered else "(empty)"

        if name == "write_file":
            raw = str(args.get("path") or "")
            path = resolve_path(cwd, raw)
            if not path:
                return "Error: no path supplied."
            if sandbox == "readOnly":
                return "Blocked: this chat uses the read-only sandbox, so files cannot be changed."
            real_cwd = os.path.realpath(cwd)
            real_path = os.path.realpath(str(path))
            inside = real_path == real_cwd or real_path.startswith(real_cwd + os.sep)
            if not inside and sandbox != "dangerFullAccess":
                return "Blocked: writes outside the project folder require Full Access (F11)."
            content = args.get("content")
            if not isinstance(content, str):
                content = "" if content is None else str(content)
            item_id = new_id("file.")
            if approval == "on-request" and not inside:
                decision = await self.ask_approval(
                    thread, turn, item_id, "item/fileChange/requestApproval",
                    {"reason": "Write " + str(path), "grantRoot": str(path.parent), "availableDecisions": ["accept", "acceptForSession", "decline", "cancel"]},
                    active,
                )
                if decision not in ("accept", "acceptForSession"):
                    return "The user declined this file change."
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            except Exception as exc:
                return "Error writing file: " + str(exc)
            item = {"id": item_id, "type": "fileChange", "status": "completed", "changes": [{"path": str(path)}]}
            turn["items"].append(item)
            emit({"method": "item/completed", "params": {"threadId": tid, "item": item}})
            return "Wrote " + str(len(content)) + " characters to " + str(path)

        return "Unknown tool: " + str(name)

    async def finish_turn(self, thread, turn, status, error=None):
        turn["status"] = status
        turn["completedAt"] = now_ms()
        if error:
            turn["error"] = {"message": error}
        messages = thread.get("messages") or []
        if len(messages) > 240:
            thread["messages"] = messages[-240:]
        thread["updatedAt"] = now_ms()
        self.store.save(thread)
        self.active_turns.pop(thread["id"], None)
        payload = {
            "id": turn["id"],
            "status": status,
            "items": json.loads(json.dumps(turn.get("items") or [])),
            "completedAt": turn["completedAt"],
        }
        if error:
            payload["error"] = {"message": error}
        emit({"method": "turn/completed", "params": {"threadId": thread["id"], "turn": payload}})

    async def run_turn(self, thread, turn, text, model, sandbox, approval, additional, active):
        tid = thread["id"]
        turn_id = turn["id"]
        cancel = active["cancel"]
        try:
            emit({"method": "turn/started", "params": {"threadId": tid, "turn": {"id": turn_id}}})
            user_item = {"id": new_id("user."), "type": "userMessage", "content": [{"type": "text", "text": text or ""}]}
            turn["items"].append(user_item)
            emit({"method": "item/completed", "params": {"threadId": tid, "item": user_item}})

            if not (text or "").strip():
                await self.finish_turn(thread, turn, "completed")
                return

            if not thread.get("name"):
                thread["name"] = compact(text, 75)
                thread["preview"] = compact(text, 140)
                emit({"method": "thread/name/updated", "params": {"threadId": tid, "threadName": thread["name"]}})

            messages = thread.setdefault("messages", [])
            messages.append({"role": "user", "content": text})

            steps = 0
            while True:
                if cancel.is_set():
                    await self.finish_turn(thread, turn, "interrupted")
                    return
                while active["steer"]:
                    extra_text = active["steer"].pop(0)
                    steer_item = {"id": new_id("user."), "type": "userMessage", "content": [{"type": "text", "text": extra_text}]}
                    turn["items"].append(steer_item)
                    emit({"method": "item/completed", "params": {"threadId": tid, "item": steer_item}})
                    messages.append({"role": "user", "content": extra_text})

                steps += 1
                if steps > MAX_STEPS:
                    await self.finish_turn(thread, turn, "failed", "Stopped after " + str(MAX_STEPS) + " model steps.")
                    return

                msg_id = new_id("msg.")
                rsn_id = new_id("rsn.")
                state = {"text": "", "reasoning": "", "content_started": False, "reasoning_started": False}

                def on_chunk(kind, delta):
                    if kind == "reasoning":
                        if not state["reasoning_started"]:
                            state["reasoning_started"] = True
                            item = {"id": rsn_id, "type": "reasoning", "summary": []}
                            turn["items"].append(item)
                            emit({"method": "item/started", "params": {"threadId": tid, "item": item}})
                            emit({"method": "item/reasoning/summaryPartAdded", "params": {"threadId": tid, "itemId": rsn_id, "summaryIndex": 0}})
                        state["reasoning"] += delta
                        emit({"method": "item/reasoning/summaryTextDelta", "params": {"threadId": tid, "itemId": rsn_id, "summaryIndex": 0, "delta": delta}})
                    elif kind == "content":
                        if not state["content_started"]:
                            state["content_started"] = True
                            item = {"id": msg_id, "type": "agentMessage", "text": ""}
                            turn["items"].append(item)
                            emit({"method": "item/started", "params": {"threadId": tid, "item": item}})
                        state["text"] += delta
                        emit({"method": "item/agentMessage/delta", "params": {"threadId": tid, "itemId": msg_id, "delta": delta}})

                tools = TOOLS if model_supports_tools(model) else None
                request_messages = [{"role": "system", "content": system_prompt(thread, sandbox, approval)}] + list(messages)
                result = await self.call_deepseek(request_messages, model, tools, cancel, on_chunk)

                if result.get("error"):
                    await self.finish_turn(thread, turn, "failed", result["error"])
                    return
                if result.get("cancelled") or cancel.is_set():
                    await self.finish_turn(thread, turn, "interrupted")
                    return

                self.note_usage(thread, result.get("usage") or {})

                reasoning_text = result.get("reasoning") or state["reasoning"]
                if reasoning_text:
                    ritem = {"id": rsn_id, "type": "reasoning", "summary": [reasoning_text]}
                    if state["reasoning_started"]:
                        # replace the streaming placeholder item with the final one
                        turn["items"] = [x for x in turn["items"] if x.get("id") != rsn_id] + [ritem]
                    else:
                        turn["items"].append(ritem)
                    emit({"method": "item/completed", "params": {"threadId": tid, "item": ritem}})

                content_text = result.get("content") or ""
                tool_calls = result.get("tool_calls") or []
                if content_text or state["content_started"]:
                    final_text = content_text if content_text else state["text"]
                    aitem = {"id": msg_id, "type": "agentMessage", "text": final_text}
                    if state["content_started"]:
                        turn["items"] = [x for x in turn["items"] if x.get("id") != msg_id] + [aitem]
                    else:
                        turn["items"].append(aitem)
                    emit({"method": "item/completed", "params": {"threadId": tid, "item": aitem}})

                if tool_calls:
                    messages.append({"role": "assistant", "content": content_text or None, "tool_calls": tool_calls})
                    for call in tool_calls:
                        if cancel.is_set():
                            break
                        fn = (call.get("function") or {})
                        name = fn.get("name")
                        raw_args = fn.get("arguments") or "{}"
                        try:
                            args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
                        except Exception:
                            args = {}
                        result_text = await self.execute_tool(thread, turn, active, call.get("id") or "", name, args, sandbox, approval)
                        messages.append({"role": "tool", "tool_call_id": call.get("id") or "", "content": result_text})
                    continue

                messages.append({"role": "assistant", "content": content_text})
                await self.finish_turn(thread, turn, "completed")
                return

        except asyncio.CancelledError:
            try:
                await self.finish_turn(thread, turn, "interrupted")
            except Exception:
                pass
        except Exception as exc:
            try:
                await self.finish_turn(thread, turn, "failed", str(exc))
            except Exception:
                pass


async def read_stdin(loop, queue):
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        await queue.put(msg)


async def run_server():
    srv = AppServer()
    loop = asyncio.get_running_loop()
    srv.loop = loop
    queue = asyncio.Queue()
    reader = asyncio.create_task(read_stdin(loop, queue))
    try:
        while True:
            msg = await queue.get()
            await srv.handle(msg)
    finally:
        reader.cancel()


def main():
    if "--version" in sys.argv:
        print("deepseek-app-server 1.0.0")
        return
    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
