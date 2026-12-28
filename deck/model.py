"""Pane state, transcript normalization and team ownership."""

import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from math import isqrt
from pathlib import Path

from .usage import Usage

DEFAULT_MODEL = "deepseek-chat"
DEFAULT_EFFORT = "high"

ACTIVE = {
    "Starting",
    "Loading",
    "Working",
    "Running",
    "Following",
    "Thinking",
    "Typing",
    "Planning",
    "Editing",
    "Searching",
    "Generating image",
    "Viewing image",
    "Retrying",
    "Needs input",
    "Stopping",
    "In Progress",
    "Queued",
}
FINISHED = {"Done", "Completed", "Failed", "Stopped", "Interrupted", "Canceled", "Cancelled"}


def public_item(item, previous=None):
    """Only a model's public summary belongs in the transcript."""
    if item.get("type") != "reasoning":
        return item
    parts = item.get("summary")
    if not isinstance(parts, list) or not any(isinstance(s, str) and s.strip() for s in parts):
        parts = (previous or {}).get("summary", [])
    return {
        "id": item.get("id"),
        "type": "reasoning",
        "summary": [s if isinstance(s, str) else "" for s in parts],
    }


def grid_shape(count):
    """Smallest near-square rectangle, adding columns before rows."""
    count = max(4, count)
    columns = isqrt(count - 1) + 1
    return columns, (count + columns - 1) // columns


def effort_label(level):
    return {"xhigh": "Extra high", "": "Model default"}.get(level, level.capitalize())


@dataclass(frozen=True)
class ModelSpec:
    name: str
    label: str
    levels: dict[str, str]
    default: str

    @classmethod
    def from_row(cls, row):
        name = row.get("model") or row["id"]
        label = row.get("displayName") or name
        levels = {
            item["reasoningEffort"]: item.get("description") or ""
            for item in row.get("supportedReasoningEfforts") or []
            if item.get("reasoningEffort")
        }
        default = row.get("defaultReasoningEffort") or ""
        if not levels:
            levels[default] = "Use the model's default reasoning level."
        return cls(name, label, levels, default if default in levels else next(iter(levels)))

    def resolve(self, level):
        return level if level in self.levels else self.default


def possibly_active(turn, updated):
    # A different app-server reports a running Desktop turn as interrupted.
    # Treat a recently changing, unfinished turn as follow-only for a while.
    return turn.get("status") == "inProgress" or (
        turn.get("status") == "interrupted" and time.time() - updated < 180
    )


def compact(value, width=90):
    clean = " ".join(str(value or "").split())
    return clean if len(clean) <= width else clean[: width - 1].rstrip() + "…"


def safe(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", str(value or "").replace("\r", ""))


def title_of(thread):
    return compact(
        thread.get("name")
        or thread.get("title")
        or thread.get("preview")
        or thread.get("agentNickname")
        or thread.get("id"),
        120,
    )


def agent_label(thread):
    return compact(thread.get("agentRole") or thread.get("agentNickname") or "Agent", 25).replace(
        "_", " "
    )


def team_instructions(free, required=False):
    if not free:
        return "Work independently in this pane. All other panes are occupied."
    action = (
        f"Use spawn_agent to launch exactly {free} different helpers concurrently for this task."
        if required
        else f"When parallel work helps, use spawn_agent for up to {free} distinct helpers by default. "
        "Use more when the user requests a larger team. Handle simple requests yourself."
    )
    return (
        "The user enabled team mode in Codex Deck and explicitly authorizes parallel delegation. "
        + action
        + " Give each helper a short, descriptive role and a self-contained assignment. "
        "For edits, assign disjoint files and tell each helper to preserve the work of others. "
        "Do not have helpers spawn more agents. Keep the lead task, review their findings, wait for "
        "all relevant results, then give the user one integrated response. Never extend the user's authorization."
    )


@dataclass(frozen=True)
class Question:
    key: str
    title: str
    options: tuple[str, ...]

    def render(self):
        return "\n".join([self.title, *(f"  {i}. {s}" for i, s in enumerate(self.options, 1))])

    def reply(self, answer):
        row = {"questionItemId": self.key, "question": self.title, "answer": answer}
        return (
            "<send_user_message_question_reply>\n"
            + json.dumps([row], ensure_ascii=False).replace("<", "\\u003c")
            + "\n</send_user_message_question_reply>"
        )


def question_key(ident, index):
    return json.dumps(["request_user_input_async", ident, index], separators=(",", ":"))


def questions_in(item):
    rows = item.get("questions")
    if item.get("type") != "agentMessage" or not isinstance(rows, list):
        return
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        title = row.get("title") or row.get("question")
        if not isinstance(title, str) or not safe(title).strip():
            continue
        options = row.get("options")
        labels = []
        for option in options if isinstance(options, list) else ():
            label = option.get("label") if isinstance(option, dict) else option
            if isinstance(label, str) and safe(label).strip():
                labels.append(safe(label).strip())
        yield Question(question_key(item.get("id"), index), safe(title).strip(), tuple(labels))


def replies_in(text):
    """Only recognize complete, structured Codex replies, never casual mentions."""
    start, end = "<send_user_message_question_reply>", "</send_user_message_question_reply>"
    if not isinstance(text, str):
        return {}
    text = text.strip()
    if not (text.startswith(start) and text.endswith(end)):
        return {}
    answers = {}
    try:
        rows = json.loads(text[len(start) : -len(end)])
        for row in rows:
            method, ident, index = json.loads(row["questionItemId"])
            if (
                method != "request_user_input_async"
                or not isinstance(ident, str)
                or type(index) is not int or index < 0
                or not isinstance(row["answer"], str)
            ):
                return {}
            answers[question_key(ident, index)] = row["answer"]
    except (KeyError, TypeError, ValueError, RecursionError):
        return {}
    return answers


def history_key(turn):
    # A client can finish a partial message or attach choices in place.
    items = turn.get("items", [])
    visible = tuple(
        (
            i.get("id"),
            i.get("text"),
            str(i.get("questions")),
            tuple(part.get("text") for part in i.get("content") or [] if part.get("type") == "text"),
        )
        for i in items
        if i.get("type") in {"agentMessage", "userMessage"}
    )
    assets = tuple(
        (i.get("id"), i.get("status"), i.get("fileId"), i.get("savedPath"),
         i.get("path"), bool(i.get("result")), bool(i.get("contentItems")))
        for i in items
        if i.get("type") in {"imageGeneration", "imageView", "mcpToolCall", "dynamicToolCall"}
    )
    return f"{turn['id']}:{turn['status']}:{len(items)}:{hash((visible, assets))}"


def normalize_item(item, display):
    kind = item.get("type")
    if kind in {"imageGeneration", "imageView", "browserImages"}:
        if item.get("failure") or item.get("status") == "failed":
            return "Failed", "Image generation failed"
        if kind == "imageGeneration" and item.get("status") == "inProgress":
            return "Image", "Generating…"
        if kind == "imageGeneration" and not (item.get("savedPath") or item.get("result")):
            return "Image", "Ctrl+G gallery · /open original"
        return "Image", "Preview in gallery · Ctrl+G"
    if kind == "dynamicToolCall":
        return "Tool", f"{item.get('tool', 'Client tool')} · {item.get('status', '')}"
    if kind == "userMessage":
        pieces = [
            ("\n".join(replies_in(piece.get("text", "")).values()) or piece.get("text", ""))
            if piece.get("type") == "text"
            else f"[{piece.get('type', 'attachment')}]"
            for piece in item.get("content", [])
        ]
        return "You", "\n".join(pieces)
    if kind == "agentMessage":
        questions = list(questions_in(item))
        if questions:
            body = (item.get("text") or "").strip()
            # Some clients have already supplied a visible copy of the full card.
            if body and all(
                q.title in body and all(option in body for option in q.options) for q in questions
            ):
                return "Question", body
            if body == questions[0].title:
                body = ""
            return "Question", "\n\n".join(filter(None, [body, *(q.render() for q in questions)]))
        text = item.get("text") or ""
        if "data:image/" in text:
            text = re.sub(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=]+", "Ctrl+G gallery", text)
        return "DeepSeek", text
    if kind == "reasoning":
        parts = public_item(item)["summary"]
        return "Summary", "\n".join(part.strip() for part in parts if part.strip())
    if kind == "plan":
        return "Plan", item.get("text", "")
    if kind in {"note", "error", "handoff"}:
        return item.get("label", "Deck"), item.get("text", "")
    if kind == "collabAgentToolCall":
        label = {
            "spawnAgent": "Assigned",
            "wait": "Waiting",
            "sendInput": "Follow-up",
            "closeAgent": "Finished",
        }.get(item.get("tool"), "Team")
        if item.get("tool") == "wait" and item.get("status") == "completed":
            label = "Results received"
        return "Team", label + (" · " + compact(item["prompt"], 170) if item.get("prompt") else "")
    if kind == "subAgentActivity":
        return "Team", f"{item.get('agentPath', 'Agent')} · {item.get('kind', 'active')}"
    if display == "quiet":
        return "", ""
    if kind == "commandExecution":
        command = item.get("command", "")
        failed = item.get("status") in {"failed", "declined"} or item.get("exitCode") not in (
            None,
            0,
        )
        output = item.get("aggregatedOutput") or ""
        if display == "compact":
            command = compact(command, 155)
        if output and (display == "full" or failed):
            command += "\n" + output[-5000:].rstrip()
        return ("Failed" if failed else "Run"), command
    if kind == "fileChange":
        return "Files", " · ".join(change.get("path", "") for change in item.get("changes", []))
    if kind == "mcpToolCall":
        return (
            "Tool",
            f"{item.get('server', '')} / {item.get('tool', '')} · {item.get('status', '')}",
        )
    if kind == "webSearch":
        return "Search", item.get("query", "")
    return "", ""


@dataclass
class PaneState:
    slot: int
    cwd: str
    thread: str = ""
    parent: str = ""
    name: str = ""
    origin: str = ""
    model: str = ""
    effort: str = DEFAULT_EFFORT
    last_submit: float = 0
    status: str = "Ready"
    turn: str = ""
    owned: bool = False
    child: bool = False
    pending: bool = False
    external_busy: bool = False
    draft: str = ""
    attachments: list[dict] = field(default_factory=list)
    attachment_versions: dict = field(default_factory=dict)
    picture: object = None
    media_pending: dict = field(default_factory=dict, repr=False)
    pinned: bool = False
    held: bool = False
    items: OrderedDict = field(default_factory=OrderedDict)
    cursor: str = ""
    link: str = ""
    reference: str = ""
    updated: int = 0
    history_version: str = ""
    history_turn: str = ""
    questions: dict[str, Question] = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)
    revision: int = 0
    finished: set = field(default_factory=set)
    finished_at: float = 0
    finish_order: int = 0
    active_item: str = ""
    touch: float = 0
    batch: int = 0
    usage: Usage | None = None
    usage_path: str = ""
    project_id: str = ""
    project_name: str = ""
    project_chosen: bool = False
    choosing_project: bool = False
    usage_live: bool = False
    last_usage_check: float = 0

    @property
    def available(self):
        return not (
            self.thread or self.pending or self.draft or self.attachments or self.reference or self.pinned
            or self.project_chosen or self.choosing_project
        )

    @property
    def busy(self):
        return bool(self.turn or self.pending)

    @property
    def folder(self):
        return Path(self.cwd).name or self.cwd

    def change(self):
        self.revision += 1

    @property
    def display_status(self):
        return "Needs input" if self.questions else self.status

    @property
    def active(self):
        return bool(self.questions) or self.busy or self.external_busy or self.status in ACTIVE

    def display_key(self):
        if self.pinned:
            return (-1, self.slot, 0)
        if self.active:
            return (0, 0, 0)
        if self.status in FINISHED or (self.status == "Saved" and self.finished_at):
            return (1, -self.finished_at, -self.finish_order)
        return (2 if self.thread or self.reference else 3, 0, 0)

    def set_status(self, status, *, completed_at=None, history=False):
        if status in ACTIVE:
            self.finished_at = self.finish_order = 0
        elif status in FINISHED or (status == "Saved" and completed_at):
            if self.status != status or not self.finished_at:
                # Use the server clock for saved turns. Local arrival breaks live ties.
                self.finish_order = 0 if history else time.monotonic_ns()
                self.finished_at = completed_at or (self.updated if history else time.time())
            elif completed_at:
                self.finished_at = completed_at
        if self.status != status:
            self.status = status
            self.change()

    def begin_turn(self, ident):
        if self.history_turn != ident:
            self.history_turn = ident
            self.questions.clear()
            self.answered.clear()
            self.change()

    def track_questions(self, item):
        if item.get("type") == "userMessage":
            for part in item.get("content", []):
                if part.get("type") == "text":
                    for key in replies_in(part.get("text", "")):
                        self.answered.add(key)
                        self.questions.pop(key, None)
        elif item.get("questions"):
            for question in questions_in(item):
                if question.key not in self.answered:
                    self.questions[question.key] = question

    def track_media(self, key, item, turn_id=""):
        kind = item.get("type")
        if kind in {"imageView", "imageGeneration", "mcpToolCall", "dynamicToolCall", "browserImages"} or (
            kind == "agentMessage" and "![" in (item.get("text") or "")
        ) or (kind == "userMessage" and any(
            p.get("type") in ("image", "localImage") for p in item.get("content", [])
        )):
            self.media_pending[key] = turn_id or self.turn or self.history_turn

    def add(self, item, key=None):
        key = key or item.get("id")
        if not key:
            return
        self.track_questions(item)
        self.items[key] = public_item(item, self.items.get(key))
        self.track_media(key, item)
        while len(self.items) > 380:
            self.items.popitem(last=False)
        self.change()

    def log(self, text, label="Deck", error=False):
        self.add(
            {"type": "error" if error else "note", "text": text, "label": label},
            f"deck.{self.revision}",
        )

    def summary_delta(self, params):
        key = params.get("itemId")
        offset = params.get("summaryIndex", 0)
        delta = params.get("delta")
        if (
            not key
            or type(offset) is not int
            or not 0 <= offset < 512
            or not isinstance(delta, str)
            or not delta
        ):
            return
        parts = list(self.items.get(key, {}).get("summary", []))
        if offset >= len(parts):
            parts.extend([""] * (offset + 1 - len(parts)))
        parts[offset] = (parts[offset] + delta)[-16000:]
        self.add({"id": key, "type": "reasoning", "summary": parts})

    def delta(self, params, command=False, plan=False):
        key = params["itemId"]
        kind = "commandExecution" if command else "plan" if plan else "agentMessage"
        current = self.items.get(key, {"type": kind, "id": key})
        field_name = "aggregatedOutput" if command else "text"
        current[field_name] = ((current.get(field_name) or "") + params.get("delta", ""))[-30000:]
        self.add(current)

    def load_history(self, page, older=False):
        turns = page.get("data", [])
        incoming = OrderedDict()
        for turn in reversed(turns):
            for item in turn.get("items", []):
                if item.get("id"):
                    incoming[item["id"]] = public_item(item, self.items.get(item["id"]))
                    if self.items.get(item["id"]) != incoming[item["id"]]:
                        self.track_media(item["id"], item, turn["id"])
        if older:
            incoming.update(self.items)
            self.items = incoming
        else:
            for key, value in incoming.items():
                self.items[key] = value
        self.cursor = page.get("nextCursor") if older or not self.history_version else self.cursor
        if turns and not older:
            latest = turns[0]
            self.history_version = history_key(latest)
            self.begin_turn(latest["id"])
            self.questions.clear()
            for item in latest.get("items", []):
                self.track_questions(item)
            if not self.owned:
                self.external_busy = possibly_active(latest, self.updated)
                status = "Following" if self.external_busy else "Saved"
                if self.child and not self.external_busy:
                    status = {
                        "completed": "Done",
                        "failed": "Failed",
                        "interrupted": "Stopped",
                    }.get(latest["status"], "Working")
                self.set_status(
                    status, completed_at=latest.get("completedAt") or self.updated, history=True
                )
        self.change()


class Board:
    def __init__(self, cwd, effort=DEFAULT_EFFORT):
        self.default_effort = effort
        self.panes = [PaneState(i, str(cwd), effort=effort) for i in range(4)]
        self.mode = "auto"
        self.placed = set()
        self.stable_order = False

    def display_order(self):
        """Sort the view only. RPC events, editors and drafts keep their original slots."""
        if self.stable_order:
            # Only explicit pinning changes the positions of other agents.
            return (0, *(p.slot for p in sorted(self.panes[1:], key=lambda p: not p.pinned)))
        return (0, *(p.slot for p in sorted(self.panes[1:], key=PaneState.display_key)))

    def ensure_capacity(self, count):
        columns, rows = grid_shape(count)
        self.panes.extend(
            PaneState(i, self.panes[0].cwd, effort=self.default_effort)
            for i in range(len(self.panes), columns * rows)
        )

    def trim(self):
        # Never renumber panes. Only remove whole rows/columns of empty trailing slots.
        last = max(
            (
                p.slot + 1
                for p in self.panes
                if not p.available or p.model or p.name or p.items or p.cwd != self.panes[0].cwd
            ),
            default=4,
        )
        columns, rows = grid_shape(last)
        del self.panes[columns * rows :]

    def find(self, thread):
        if thread:
            return next((p for p in self.panes if p.thread == thread), None)

    def free(self, next_batch=False):
        return [
            p
            for p in self.panes[1:]
            if p.available
            or (
                p.child
                and p.parent == self.panes[0].thread
                and not p.busy and not p.choosing_project
                and not p.questions
                and not p.draft
                and not p.attachments and not p.pinned
                and p.status in {"Done", "Stopped", "Failed"}
                and (next_batch or p.batch < self.panes[0].batch)
            )
        ]

    def attach_agent(self, thread):
        ident = thread.get("id")
        parent = thread.get("parentThreadId")
        owner = self.find(parent)
        if not ident or not owner or owner.slot != 0 or self.find(ident) or ident in self.placed:
            return None
        slots = self.free()
        if not slots:
            self.ensure_capacity(len(self.panes) + 1)
            slots = self.free()
        target = slots[0]
        child = PaneState(
            target.slot,
            thread.get("cwd") or owner.cwd,
            thread=ident,
            parent=parent,
            batch=owner.batch,
            updated=thread.get("updatedAt") or 0,
            child=True,
            status="Working",
            name=agent_label(thread),
            origin="Helper",
        )
        self.panes[target.slot] = child
        self.placed.add(ident)
        return child

    def release_helpers(self, lead):
        """A new lead should not inherit the previous team's usage or slot reservations."""
        if lead.slot != 0 or not lead.thread:
            return
        self.placed.clear()
        for p in self.panes[1:]:
            if (
                p.child and p.parent == lead.thread
                and not (p.busy or p.draft or p.attachments or p.pinned or p.external_busy or p.questions)
            ):
                self.panes[p.slot] = PaneState(p.slot, lead.cwd, effort=self.default_effort)
        self.trim()

    def empty(self, slot, *, trim=True):
        old = self.panes[slot]
        if old.busy:
            raise ValueError("Stop this turn or wait for it to finish before replacing the pane.")
        self.release_helpers(old)
        fresh = PaneState(slot, old.cwd, effort=self.default_effort)
        self.panes[slot] = fresh
        if trim:
            self.trim()
        return fresh
