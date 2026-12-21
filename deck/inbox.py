"""In-memory, connection-scoped requests. Replies never become composer text."""

import asyncio
import ipaddress
import json
import math
import re
import time
import webbrowser
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlsplit

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Label, Select, SelectionList, Static

from .model import compact, safe
from .views import Ask, Choose, Dialog


COMMAND = "item/commandExecution/requestApproval"
FILES = "item/fileChange/requestApproval"
ACCESS = "item/permissions/requestApproval"
QUESTIONS = "item/tool/requestUserInput"
MCP = "mcpServer/elicitation/request"
LABELS = {
    COMMAND: "Run command", FILES: "Edit files", ACCESS: "Extra permissions",
    QUESTIONS: "Question", MCP: "Tool request",
}


@dataclass(eq=False, repr=False)
class Request:
    key: tuple
    method: str
    data: dict
    pane: object
    process: object
    screen: Dialog | None = None
    created: float = field(default_factory=time.monotonic)

    def decline(self):
        if self.method == QUESTIONS:
            return {"answers": {}}
        if self.method == MCP:
            return {"action": "decline", "content": None, "_meta": None}
        if self.method == ACCESS:
            return {"permissions": {}, "scope": "turn"}
        choices = self.data.get("availableDecisions")
        return {"decision": "decline" if choices is None or "decline" in choices else "cancel"}


def browser_origin(url):
    """Show the actual HTTPS authority. Keep potentially sensitive query data private."""
    if not isinstance(url, str) or not url.isascii() or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError
    parts = urlsplit(url)
    host = parts.hostname
    if (parts.scheme != "https" or parts.username is not None or not host
            or not re.fullmatch(r"[A-Za-z0-9.-]+", host) or parts.port == 0):
        raise ValueError
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Avoid local names and alternate numeric spellings of loopback addresses.
        if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host):
            raise ValueError
        if host.endswith((".local", ".localhost")):
            raise ValueError
    else:
        if not address.is_global:
            raise ValueError
    return "https://" + parts.netloc


def options(spec):
    if spec["type"] == "boolean":
        return [(Text("Yes"), True), (Text("No"), False)]
    source = spec["items"] if spec["type"] == "array" else spec
    if "enum" in source:
        values = source["enum"]
        labels = source.get("enumNames") or values
        if not isinstance(values, list) or not isinstance(labels, list):
            raise ValueError
        pairs = list(zip(labels, values, strict=True))
    else:
        pairs = [(row["title"], row["const"]) for row in source.get("anyOf", source.get("oneOf", []))]
    if not pairs and ("enum" in source or "oneOf" in source or spec["type"] == "array"):
        raise ValueError
    if len(pairs) > 256 or any(not isinstance(v, str) for _, v in pairs):
        raise ValueError
    return [(Text(safe(label if label == v else f"{label} ({v})")), v) for label, v in pairs]


def fields(schema):
    """Accept the flat MCP form schema, never execute schemas or follow references."""
    props = schema["properties"]
    required = schema.get("required") or []
    if (schema.get("type") != "object" or not isinstance(props, dict) or len(props) > 64
            or not isinstance(required, list) or set(required) - props.keys()):
        raise ValueError
    for key, spec in props.items():
        if (spec["type"] not in {"integer", "number", "boolean", "array", "string"}
                or not isinstance(spec.get("title") or "", str)
                or spec.get("format") not in (None, "email", "uri", "date", "date-time")):
            raise ValueError
        # MCP forbids soliciting passwords and credentials via form elicitation.
        if (spec.get("isSecret") or spec.get("writeOnly") or spec.get("format") == "password"
                or re.search(r"password|passphrase|api[ _-]?key|access[ _-]?token|secret|private[ _-]?key",
                             key + " " + str(spec.get("title", "")), re.I)):
            raise ValueError
        yield key, spec, key in required, options(spec)


def checked(value, spec, required):
    """Validate without interpolating submitted values into errors."""
    if value is Select.NULL or value == "" or (value == [] and not required):
        if required:
            raise ValueError("Complete this required field.")
        return None
    kind = spec["type"]
    try:
        if kind in ("integer", "number"):
            value = int(value) if kind == "integer" else float(value)
            if not math.isfinite(value):
                raise ValueError
        if kind == "string":
            fmt = spec.get("format")
            if fmt == "date":
                date.fromisoformat(value)
            elif fmt == "date-time":
                if "T" not in value.upper() or datetime.fromisoformat(value).tzinfo is None:
                    raise ValueError
            elif fmt == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+", value):
                raise ValueError
            elif fmt == "uri" and (not urlsplit(value).scheme or re.search(r"\s", value)):
                raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("Expected " + str(spec.get("format") or kind) + ".") from None
    if kind == "boolean":
        return value
    if kind == "string":
        lower, upper, scale = "minLength", "maxLength", len(value)
    elif kind == "array":
        lower, upper, scale = "minItems", "maxItems", len(value)
    else:
        lower, upper, scale = "minimum", "maximum", value
    if spec.get(lower) is not None and scale < spec[lower]:
        raise ValueError(f"{lower} = {spec[lower]}")
    if spec.get(upper) is not None and scale > spec[upper]:
        raise ValueError(f"{upper} = {spec[upper]}")
    return value


class PrivateQuestion(Ask):
    """Textual password inputs mask the screen but normally still copy plaintext."""

    BINDINGS = [Binding("ctrl+c,ctrl+x", "keep_private", show=False, priority=True)]

    def action_keep_private(self):
        pass


class Review(Dialog):
    """One explicit decision, including a separate way to defer without replying."""

    DEFAULT_CSS = """
    Review > .dialog { width: 94%; max-width: 94; height: 85%; padding: 0 1; }
    Review .inbox-body { height: 1fr; scrollbar-size: 1 1; }
    Review .field-label { margin-top: 1; color: #81eeff; }
    Review SelectionList { height: auto; min-height: 2; max-height: 8; }
    Review #inbox-error { color: #ff91ac; height: auto; }
    Review .buttons { height: 3; margin-top: 0; }
    Review .buttons Button { width: auto; min-width: 8; margin-left: 1; }
    """

    def __init__(self, title, body, verb, form=()):
        super().__init__()
        self.heading, self.body, self.verb, self.form = title, body, verb, form

    def compose(self):
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="dialog-title", markup=False)
            with VerticalScroll(classes="inbox-body"):
                yield Static(self.body, markup=False)
                for i, (name, spec, required, choices) in enumerate(self.form):
                    label = spec.get("title") or name
                    if label != name:
                        label += " (" + name + ")"
                    label += "  ·  " + (spec.get("format") or spec["type"])
                    if not required:
                        label += "  ·  optional"
                    yield Static(safe(label), classes="field-label", markup=False)
                    if spec.get("description"):
                        yield Static(safe(spec["description"]), markup=False)
                    ident = f"field-{i}"
                    if spec["type"] == "array":
                        yield SelectionList(*choices, id=ident)
                    elif choices:
                        yield Select(choices, id=ident)
                    else:
                        yield Input(id=ident, max_length=16384)
            yield Static("", id="inbox-error", markup=False)
            with Horizontal(classes="buttons"):
                yield Button(self.verb, id="inbox-accept", variant="primary")
                yield Button("Decline", id="inbox-deny")
                yield Button("Later", id="inbox-later")

    def on_mount(self):
        self.query_one("#field-0" if self.form else "#inbox-later").focus()

    @on(Button.Pressed)
    def decide(self, event):
        if event.button.id != "inbox-accept":
            self.dismiss(False if event.button.id == "inbox-deny" else None)
            return
        content = {}
        for i, (name, spec, required, _) in enumerate(self.form):
            control = self.query_one(f"#field-{i}")
            raw = control.selected if isinstance(control, SelectionList) else control.value
            try:
                value = checked(raw, spec, required)
            except (TypeError, ValueError) as error:
                self.query_one("#inbox-error", Static).update(safe(f"{name} · {error}"))
                control.focus()
                return
            if value is not None:
                content[name] = value
        self.dismiss(content)


def action_details(request):
    data = request.data
    lines = ["Folder   " + (data.get("cwd") or request.pane.cwd)]
    if data.get("environmentId"):
        lines.append("Environment   " + data["environmentId"])
    if data.get("reason"):
        lines.append("Reason   " + data["reason"])
    if request.method == FILES:
        item = request.pane.items.get(data.get("itemId"), {})
        for change in item.get("changes") or []:
            lines.append(change["path"] + "\n" + (change.get("diff") or ""))
        if data.get("grantRoot"):
            lines.append("Requested write root for this session   " + data["grantRoot"])
        elif not item.get("changes"):
            lines.append("No file preview supplied.")
    if request.method == COMMAND:
        kind = "Terminal input" if data.get("kind") == "writeStdin" else "Command"
        lines.append(kind + "\n" + (data.get("command") or "No command supplied."))
    for key, title in (
        ("networkApprovalContext", "Network"), ("additionalPermissions", "Additional permissions"),
        ("permissions", "Permissions for this turn"),
    ):
        if data.get(key):
            lines.append(title + "\n" + json.dumps(data[key], indent=2, ensure_ascii=False))
    # Escape invisible controls rather than silently changing the command under review.
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]",
                  lambda m: f"\\u{ord(m.group()):04x}", "\n\n".join(lines))


class InboxMixin:
    """Owned requests use JSON-RPC. Saved and observed questions retain their own route."""

    def init_inbox(self):
        self._requests = {}
        self._resolved = deque(maxlen=512)

    def _remove(self, key):
        req = self._requests.pop(key, None)
        if req and req.screen is not None and self.is_running and self.screen is req.screen:
            req.screen.dismiss(None)

    def resolve_request(self, params):
        key = (params.get("threadId"), params.get("requestId"))
        if isinstance(key[0], str) and type(key[1]) in (str, int):
            # A resolution can arrive on stdio before Textual schedules the request worker.
            self._resolved.append(key)
            self._remove(key)

    def close_inbox(self):
        for key in tuple(self._requests):
            self._remove(key)
        self._resolved.clear()

    def _valid(self, req):
        pane, turn = req.pane, req.data.get("turnId")
        return (
            self._requests.get(req.key) is req
            and self.engine.server.process is req.process
            and self.engine.alive(pane) and pane.thread == req.key[0]
            and (not turn or (turn not in pane.finished and (not pane.turn or turn == pane.turn)))
        )

    def inbox_count(self):
        for req in tuple(self._requests.values()):
            if not self._valid(req):
                self._remove(req.key)
        return len(self._requests) + sum(len(p.questions) for p in self.engine.board.panes)

    def _who(self, pane):
        position = self.order.index(pane.slot) + 1 if pane.slot in self.order else "…"
        name = " · ".join(filter(None, [pane.project_name or pane.folder, pane.name]))
        return f"Codex {position} · " + compact(safe(name), 45)

    async def handle_request(self, msg):
        ident, method = msg["id"], msg["method"]
        data = msg.get("params") or {}
        key = (data.get("threadId"), ident)
        server = self.engine.server
        if key in self._resolved or key in self._requests:
            return
        if method not in LABELS:
            if method == "item/tool/call":
                payload = {"result": {"success": False, "contentItems": [
                    {"type": "inputText", "text": "Client tool unavailable in Codex Deck."}
                ]}}
                self.notice("Codex requested a client tool unavailable in Deck.")
            else:
                payload = {"error": {"code": -32601, "message": "Unsupported client request"}}
            await server.send({"id": ident, **payload})
            return
        pane = self.engine.board.find(key[0])
        req = Request(key, method, data, pane, server.process)
        allowed = pane and not pane.reference
        if method in (COMMAND, FILES, ACCESS):
            allowed = allowed and self.engine.access_mode(pane) != "read-only"
            choices = data.get("availableDecisions")
            if choices is not None and "accept" not in choices:
                allowed = False
        if not allowed:
            await server.send({"id": ident, "result": req.decline()})
            return
        self._requests[key] = req
        if not self._valid(req):
            self._remove(key)
            return
        # Older servers issued immediate questions without the isBlocking flag.
        # Retain that shortcut only on an idle, focused composer.
        if (method == COMMAND and not data.get("turnId") and not self.dialog_lock.locked()
                and self.is_running and self.inbox_count() == 1
                and not self.engine.board.panes[self.selected].draft):
            # Older clients sent immediate approvals without a turn to resume.
            await self._review(req)
        elif (method == QUESTIONS and "isBlocking" not in data and not pane.draft
                and self.is_running and self.selected == pane.slot
                and self.inbox_count() == 1 and not self.dialog_lock.locked()):
            await self._review(req)
        else:
            self.notice(f"Inbox · {self._who(pane)} · {LABELS[method]}")

    async def show_inbox(self):
        if not self.inbox_count():
            self.notice("Inbox empty. No requests need your attention.")
            return
        rows = []
        for req in self._requests.values():
            name = req.data.get("serverName") if req.method == MCP else ""
            summary = LABELS[req.method] + (" · " + compact(safe(name), 36) if name else "")
            age = int(time.monotonic() - req.created)
            wait = f"{age}s" if age < 60 else f"{age // 60}m"
            rows.append((req, f"{self._who(req.pane)}  /  {summary}  ·  {wait}"))
        for pane in self.engine.board.panes:
            for q in pane.questions.values():
                rows.append(((pane, q), self._who(pane) + "  /  " + compact(q.title, 65)))
        choice = await self.dialog(Choose(f"Inbox  ·  {len(rows)} pending", rows))
        if isinstance(choice, Request):
            if self._valid(choice):
                await self._review(choice)
            else:
                self.notice("This request has expired.")
        elif choice:
            pane, question = choice
            if self.engine.alive(pane) and pane.questions.get(question.key) == question:
                await self.answer_question(pane, question)
            else:
                self.notice("This question has expired.")

    async def _prompt(self, req, screen):
        async with self.dialog_lock:
            if not self._valid(req):
                return None
            req.screen = screen
            try:
                return await self.push_screen_wait(screen)
            finally:
                req.screen = None

    async def _review(self, req):
        title = self._who(req.pane)
        try:
            if req.method == QUESTIONS:
                result = await self._questions(req, title)
            elif req.method == MCP:
                result = await self._elicit(req, title)
            else:
                label = "Allow this turn" if req.method == ACCESS else "Allow once"
                if req.method == FILES and req.data.get("grantRoot"):
                    label = "Allow write"
                heading = LABELS[req.method] + " · " + title
                details = action_details(req)
                if req.method == COMMAND and not req.data.get("turnId"):
                    review = Ask(heading, details, choices=[(True, label), (False, "Decline")])
                else:
                    review = Review(heading, details, label)
                decision = await self._prompt(req, review)
                if decision is None:
                    return
                if decision is False or self.engine.access_mode(req.pane) == "read-only":
                    result = req.decline()
                elif req.method == ACCESS:
                    result = {"permissions": req.data["permissions"], "scope": "turn"}
                else:
                    result = {"decision": "accept"}
        except (KeyError, TypeError, ValueError, AttributeError):
            result = req.decline()
            self.notice("Unsupported request declined. Review it in the original client.")
        if result is None or not self._valid(req):
            return
        self.resolve_request({"threadId": req.key[0], "requestId": req.key[1]})
        try:
            await self.engine.server.send({"id": req.key[1], "result": result})
        except (RuntimeError, OSError):
            self.notice("Reply unconfirmed. Check the original conversation before retrying.")

    async def _questions(self, req, title):
        answers = {}
        for q in req.data["questions"]:
            prompt = safe(q["question"])
            choices = [
                (op["label"], safe(" · ".join(filter(None, [op["label"], op.get("description")]))))
                for op in q.get("options") or []
            ]
            if choices and not q.get("isSecret"):
                if q.get("isOther"):
                    choices.append(("", "Other…"))
                reply = await self._prompt(req, Choose(title + " · " + prompt, choices))
                if reply is None:
                    return None
            else:
                reply = ""
            if reply == "":
                screen = PrivateQuestion(title, prompt, password=True) if q.get("isSecret") else Ask(title, prompt)
                reply = await self._prompt(req, screen)
                if reply is None:
                    return None
            answers[q["id"]] = {"answers": [reply] if reply else []}
        return {"answers": answers}

    async def _elicit(self, req, title):
        data = req.data
        heading = compact(safe(data["serverName"]), 36) + " · " + title
        message = safe(data["message"])
        if data["mode"] == "url":
            origin = browser_origin(data["url"])
            question = Review(heading, "Open in browser   " + origin + "\n\n" + message, "Open")
        elif data["mode"] in ("form", "openai/form", "openaiForm"):
            question = Review(heading, message + "\n\nDo not enter passwords or API keys.",
                              "Submit", list(fields(data["requestedSchema"])))
        else:
            raise ValueError
        response = await self._prompt(req, question)
        if response is None or not self._valid(req):
            return None
        if response is False:
            return req.decline()
        if data["mode"] == "url":
            try:
                opened = await asyncio.to_thread(webbrowser.open, data["url"])
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                self.notice("Could not open the browser. The request is still in your inbox.")
                return None
            response = None
        return {"action": "accept", "content": response, "_meta": None}
