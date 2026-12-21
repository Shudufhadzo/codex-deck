"""Local preferences and read-only ChatGPT / cloud sources."""

import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .model import compact, safe, title_of


def home_dir():
    root = Path(os.environ.get("LOCALAPPDATA") or "")
    if not root.is_absolute():
        root = Path.home() / (
            "Library/Application Support" if sys.platform == "darwin" else ".local/share"
        )
    return root / "CodexDeck" / "data"


def read_file(name, fallback):
    try:
        return json.loads((home_dir() / name).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return fallback


def write_file(name, payload):
    path = home_dir() / name
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as out:
        json.dump(payload, out, ensure_ascii=False)
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def web_project_id(path):
    match = re.fullmatch(r"/g/(g-p-[0-9a-f]{32})(?:-[\w-]+)?/project/?", path)
    return match[1] if match else None


def save_web_project(title, path):
    ident = web_project_id(path)
    if not ident or not isinstance(title, str) or not title.strip():
        raise ValueError("Expected a ChatGPT project name and path")
    write_file(f"web-projects/{ident}.json", {"name": safe(title)[:160], "path": path})


def web_projects():
    """Local shortcuts only. Never send a web project identifier to thread/start."""
    result = []
    for file in (home_dir() / "web-projects").glob("g-p-*.json"):
        row = read_file("web-projects/" + file.name, {})
        if not isinstance(row, dict):
            continue
        path, name = row.get("path"), row.get("name")
        if isinstance(path, str) and isinstance(name, str) and web_project_id(path) == file.stem:
            result.append((safe(name), "https://chatgpt.com" + path))
    return sorted(result)


def cloud_session(task):
    summary = task.get("summary") or {}
    if isinstance(summary, dict):
        summary = " · ".join(
            f"{str(k).replace('_', ' ')} {v}"
            for k, v in summary.items()
            if isinstance(v, (str, int, float))
        )
    return {
        "id": task["id"],
        "name": title_of(task),
        "kind": "Cloud",
        "updatedAt": task.get("updated_at"),
        "statusText": task.get("status") or "Unknown",
        "url": task.get("url"),
        "environment": task.get("environment_label"),
        "summary": compact(summary, 1300),
    }


def chatgpt_session(row):
    return {
        "id": row["id"],
        "name": title_of(row),
        "kind": "ChatGPT",
        "updatedAt": row.get("updatedAt"),
        "statusText": "Browser" if row.get("source") == "browser" else "Snapshot",
        "url": "https://chatgpt.com/c/" + row["id"],
        "messages": row.get("messages", []),
        "questions": row.get("questions", []),
    }


def chatgpt_link(link):
    parsed = urlsplit(link or "")
    return parsed.scheme == "https" and parsed.hostname in {
        "chatgpt.com",
        "www.chatgpt.com",
        "chat.openai.com",
    }


def exported_messages(record):
    mapping = record.get("mapping", {})
    current = record.get("current_node")
    messages, seen = [], set()
    while current and current in mapping and current not in seen:
        seen.add(current)
        node = mapping[current]
        current = node.get("parent")
        message = node.get("message") or {}
        role = message.get("author", {}).get("role")
        if role not in ("user", "assistant") or message.get("metadata", {}).get(
            "is_visually_hidden_from_conversation"
        ):
            continue
        parts = message.get("content", {}).get("parts", [])
        text = "\n".join(part for part in parts if isinstance(part, str)).strip()
        if text:
            messages.append({"role": role, "text": text})
    return list(reversed(messages))


def import_chats(path):
    source = Path(path).expanduser().resolve(strict=True)
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            names = [
                entry
                for entry in archive.infolist()
                if Path(entry.filename).name.startswith("conversations")
                and entry.filename.endswith(".json")
            ]
            if sum(entry.file_size for entry in names) > 400_000_000:
                raise ValueError(
                    "Select an individual conversations JSON file from this large export."
                )
            records = []
            for entry in names:
                records.extend(json.loads(archive.read(entry)))
    else:
        records = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(records, list):
        raise ValueError("Choose a conversations.json file or the ChatGPT export ZIP.")
    existing = {row["id"]: row for row in read_file("chats.json", [])}
    count = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        chat_id = record.get("conversation_id") or record.get("id")
        if not chat_id:
            continue
        messages = exported_messages(record) if record.get("mapping") else record.get("messages")
        if not messages:
            continue
        existing[chat_id] = {
            "id": chat_id,
            "title": title_of(record),
            "updatedAt": record.get("update_time") or record.get("updatedAt"),
            "messages": messages,
        }
        count += 1
    if count == 0:
        raise ValueError("This file contains no readable ChatGPT conversations.")
    write_file("chats.json", list(existing.values()))
    return count


def timestamp(value):
    try:
        if isinstance(value, str) and not value.isdigit():
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        number = float(value)
        return number / 1000 if number > 1e11 else number
    except (TypeError, ValueError, OverflowError):
        return 0


def dated(row):
    seconds = timestamp(row.get("updatedAt"))
    if seconds:
        return datetime.fromtimestamp(seconds).strftime("%d %b %H:%M")
    return ""


def chat_rows():
    rows = {
        row["id"]: chatgpt_session(row)
        for name in ("previews.json", "chats.json")
        for row in read_file(name, [])
    }
    for row in browser_rows():
        if timestamp(row.get("updatedAt")) > timestamp(rows.get(row["id"], {}).get("updatedAt")):
            rows[row["id"]] = row
    return sorted(rows.values(), key=lambda row: timestamp(row.get("updatedAt")), reverse=True)


def browser_rows(since=0):
    rows = []
    for path in (home_dir() / "follow").glob("*.json"):
        try:
            if path.stat().st_mtime < since - 1:
                continue
            page = read_file("follow/" + path.name, {})
            if page.get("id") == path.stem and page.get("updatedAt", 0) > since:
                rows.append(chatgpt_session(page))
        except OSError:
            continue
    return sorted(rows, key=lambda row: row["updatedAt"], reverse=True)


def show_reference(pane, row):
    pane.updated = timestamp(row.get("updatedAt"))
    pane.reference = row["kind"] + "/" + row["id"]
    pane.origin = row["kind"]
    pane.name = title_of(row)
    pane.link = row.get("url") or ""
    pane.set_status(row["statusText"].replace("_", " ").title())
    pane.items.clear()
    pane.media_pending.clear()
    pane.picture = None
    pane.questions.clear()
    pane.answered.clear()
    pane.log(pane.name, row["kind"])
    if pane.origin == "Cloud":
        pane.log(
            " · ".join(filter(None, [row.get("environment"), dated(row), row["statusText"]])),
            "Cloud",
        )
        if row.get("summary"):
            pane.log(row["summary"], "Changes")
    else:
        for msg in row.get("messages", [])[-80:]:
            if isinstance(msg, dict) and msg.get("role") in {"user", "assistant"}:
                pane.log(safe(msg.get("text", "")), "You" if msg["role"] == "user" else "ChatGPT")
                if row.get("statusText") == "Browser" and msg["role"] == "assistant" and msg.get("images"):
                    pane.add({"type": "browserImages", "images": msg["images"][:4]}, f"browser.{pane.revision}")
        if row.get("questions"):
            pane.add({"type": "agentMessage", "id": "browser.card", "questions": row["questions"]})
    pane.log("Use /open for the original or /fork followed by a request to continue here.", "Deck")
