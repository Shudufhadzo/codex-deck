"""The native host accepts only bounded, opted-in assistant thumbnails."""

import base64
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))
import follow
from deck.library import browser_rows, show_reference
from deck.media import collect
from deck.model import PaneState


# Synthetic 2x2 JPEG. Decoding tests and the native host do not need Pillow.
THUMB = (
    "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBk"
    "SEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAACAAIBAREA/8QAFAABAAAA"
    "AAAAAAAAAAAAAAAACP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AP7//2Q=="
)


class BrowserMediaTests(unittest.TestCase):
    def receive(self, messages, **kwargs):
        page = dict(id="00000000-0000-4000-8000-000000000003", messages=messages, **kwargs)
        body = json.dumps(page).encode()
        output = io.BytesIO()
        with patch.object(follow, "write_file") as write:
            follow.handle(io.BytesIO(struct.pack("<I", len(body)) + body), output)
            self.assertEqual(json.loads(output.getvalue()[4:]), {"ok": True})
            self.assertEqual(write.call_count, 1)
            return write.call_args.args[1]["messages"]

    def test_image_only_and_text_messages(self):
        messages = [
            {"role": "assistant", "text": "", "images": [THUMB]},
            {"role": "assistant", "text": "review"},
        ]
        self.assertEqual(self.receive(messages, imagePreviews=True), messages)

    def test_explicit_opt_in_and_assistant_only(self):
        item = {"role": "assistant", "text": "a", "images": [THUMB]}
        for options in ({}, {"imagePreviews": False}, {"imagePreviews": "true"}):
            self.assertNotIn("images", self.receive([item], **options)[0])
        self.assertNotIn("images", self.receive([dict(item, role="user")], imagePreviews=True)[0])

    def test_invalid_media_never_crosses_bridge(self):
        item = {"role": "assistant", "text": "a"}
        jpeg = base64.b64decode(THUMB.split(",")[1])
        oversized = jpeg.replace(b"\xff\xc0\x00\x0b\x08\x00\x02", b"\xff\xc0\x00\x0b\x08\x10\x00")
        self.assertNotEqual(jpeg, oversized)
        for images in (
            [None, {"path": "/private"}, "https://example.org", "file:///private/file.jpg"],
            ["data:image/svg+xml;base64,PHN2Zz4=", "data:image/jpeg;base64,YWJj", THUMB + "!"],
            ["data:image/jpeg;base64," + base64.b64encode(oversized).decode()],
            [THUMB + "A" * 150000],
            THUMB,
        ):
            self.assertEqual(self.receive([dict(item, images=images)], imagePreviews=True), [item])

    def test_snapshot_limit(self):
        items = [
            {"role": "assistant", "text": "a", "images": [THUMB.replace("AQAB", text, 1)]}
            for text in ("AQAB", "AgAB", "AwAB", "BAAB", "BQAB", "BgAB")
        ]
        rows = self.receive(items, imagePreviews=True)
        self.assertEqual(sum(len(r.get("images", [])) for r in rows), 4)
        self.assertEqual(rows[-1], items[-1])

    def test_native_snapshot_reaches_read_only_pane_and_media_cache(self):
        pane = PaneState(0, ".", draft="unsubmitted")
        page = {
            "id": "00000000-0000-4000-8000-000000000003",
            "imagePreviews": True,
            "messages": [{"role": "assistant", "text": "Preview", "images": [THUMB]}],
        }
        with tempfile.TemporaryDirectory() as folder, patch("deck.library.home_dir", return_value=Path(folder)):
            follow.save(page)
            show_reference(pane, browser_rows()[0])
            self.assertEqual(pane.reference, "ChatGPT/" + page["id"])
            self.assertEqual(len(pane.media_pending), 1)
            item = pane.items[next(iter(pane.media_pending))]
            self.assertNotIn("text", item)
            pictures = collect(item, None, Path(folder))
            self.assertEqual(len(pictures), 1)
            self.assertEqual(Path(pictures[0].path).read_bytes(), base64.b64decode(THUMB.split(",")[1]))
            pane.picture = pictures[0]
            follow.save(dict(page, imagePreviews=False))
            show_reference(pane, browser_rows()[0])
            self.assertIsNone(pane.picture)
            self.assertFalse(pane.media_pending)
            self.assertEqual(pane.draft, "unsubmitted")
