"""Reported thread totals and the most recent local usage snapshot."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


@dataclass(frozen=True)
class Usage:
    total: int
    inputs: int | None = None
    cached: int | None = None
    outputs: int | None = None
    reasoning: int | None = None
    last: int | None = None
    window: int | None = None

    @classmethod
    def parse(cls, payload):
        if not isinstance(payload, dict):
            return None

        def field(mapping, camel, snake):
            if not isinstance(mapping, dict):
                return None
            number = mapping.get(camel, mapping.get(snake))
            return number if type(number) is int and number >= 0 else None

        totals = payload.get("total") or payload.get("total_token_usage")
        last = payload.get("last") or payload.get("last_token_usage")
        total = field(totals, "totalTokens", "total_tokens")
        if total is None:
            return None
        return cls(
            total,
            field(totals, "inputTokens", "input_tokens"),
            field(totals, "cachedInputTokens", "cached_input_tokens"),
            field(totals, "outputTokens", "output_tokens"),
            field(totals, "reasoningOutputTokens", "reasoning_output_tokens"),
            field(last, "totalTokens", "total_tokens"),
            field(payload, "modelContextWindow", "model_context_window"),
        )


def saved_usage(thread_id, file_path):
    """Read only a bounded tail of the matching local Codex session, off the UI thread."""
    if not file_path or not thread_id:
        return None
    try:
        uid = str(UUID(thread_id))
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        path = Path(file_path).resolve(strict=True)
        if not path.name.endswith("-" + uid + ".jsonl") or not path.is_file():
            return None
        # Windows Codex can return an extended-length path for the lead and
        # ordinary paths for helpers. Compare the resolved directory identities.
        if not any(
            folder.name in ("sessions", "archived_sessions") and folder.parent.samefile(home)
            for folder in path.parents
        ):
            return None
        with path.open("rb") as handle:
            handle.seek(max(0, os.fstat(handle.fileno()).st_size - 2 * 1024 * 1024))
            for line in reversed(handle.read(2 * 1024 * 1024).splitlines()):
                if b'"token_count"' not in line:
                    continue
                try:
                    data = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(data, dict) or data.get("type") != "event_msg":
                    continue
                event = data.get("payload")
                if isinstance(event, dict) and event.get("type") == "token_count":
                    result = Usage.parse(event.get("info"))
                    if result is not None:
                        return result
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
        pass
    return None
