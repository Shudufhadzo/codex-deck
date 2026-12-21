import base64
import http.client
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor"))
sys.path.insert(0, str(ROOT))

from deck import viewer
from deck.media import Picture


def png(color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" + color))
        + chunk(b"IEND", b"")
    )


class ViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "example.png"
        self.source = png(b"\x7f\x7f\x7f")
        self.file.write_bytes(self.source)
        self.picture = Picture(str(self.file), "<img onerror=alert(1)>", "Tool")
        self.browser = self.enterContext(patch.object(viewer.webbrowser, "open", return_value=True))
        self.calls = []

    def launch(self, callback=None):
        self.session = viewer.open_viewer([self.picture], self.root, callback)
        self.addCleanup(self.session.close)
        self.browser.assert_called_once_with(self.session.url, new=2)
        self.url = urlsplit(self.session.url)
        self.assertEqual(self.url.hostname, "127.0.0.1")
        self.origin = "http://" + self.url.netloc

    def request(self, route, payload=None, headers=None):
        connection = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=5)
        try:
            if payload is None:
                method = "GET"
            else:
                method = "POST"
                headers = {"Content-Type": "application/json", "Origin": self.origin, **(headers or {})}
                payload = json.dumps(payload).encode("utf-8")
            path = route if route.startswith("/") else self.url.path + route
            connection.request(method, path, payload, headers or {})
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def test_image_snapshot_and_title_isolation(self):
        self.launch()
        code, page, headers = self.request("")
        self.assertEqual(code, 200)
        self.assertNotIn(self.picture.title.encode(), page)
        self.assertNotIn(b"__DECK_NONCE__", page)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'nonce-", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        catalog = self.request("catalog")[1]
        self.assertNotIn(self.file.name.encode(), catalog)
        self.assertFalse(json.loads(catalog)["attach"])
        self.assertEqual(json.loads(catalog)["pictures"][0]["title"], self.picture.title)
        self.file.unlink()
        code, data, headers = self.request("image/0")
        self.assertEqual((code, data, headers["Content-Type"]), (200, self.source, "image/png"))
        self.assertEqual(self.request("attach", [{"index": 0}])[0], 404)
        self.session.close()
        with self.assertRaises(OSError):
            self.request("image/0")

    def test_capability_origin_and_file_boundary(self):
        self.launch(self.calls.append)
        for route in ("/", "/catalog", "/image/0", "image/1", "../example.png", "image/%2e%2e"):
            self.assertEqual(self.request(route)[0], 404)
        for headers in ({"Host": "other.test"}, {"Origin": "https://other.test"}, {"Origin": "null"}):
            self.assertEqual(self.request("image/0", headers=headers)[0], 404)
            self.assertEqual(self.request("attach", [{"index": 0}], headers)[0], 404)
        self.assertEqual(self.request("attach", [], {"Content-Type": "text/plain"})[0], 400)
        with patch.object(viewer, "_MAX_BODY", 4):
            self.assertEqual(self.request("attach", [{"index": 0}])[0], 413)
        for items in (
            [], {}, [{"index": -1}], [{"index": 0, "path": "other.jpg"}], [{"index": True}],
            [{"index": 0}, {"index": 0}], [{"index": 0, "png": "data:text/html,hello"}],
            [{"index": 0, "png": "data:image/png;base64,iVBORw0KGgo="}],
        ):
            self.assertEqual(self.request("attach", items)[0], 400)
        self.assertEqual(self.calls, [])

    def test_attach_original_or_export_and_refuse_changed_source(self):
        self.launch(self.calls.append)
        self.assertEqual(self.request("attach", [{"index": 0}])[0], 204)
        self.assertEqual(self.calls.pop(), [str(self.file)])
        annotated = png(b"\x00\x88\xff")
        uri = "data:image/png;base64," + base64.b64encode(annotated).decode("ascii")
        self.assertEqual(self.request("attach", [{"index": 0, "png": uri}])[0], 204)
        path = Path(self.calls.pop()[0])
        self.assertEqual(path.parent, self.root / "media")
        self.assertEqual(path.read_bytes(), annotated)
        self.assertEqual(self.file.read_bytes(), self.source)
        self.file.write_bytes(annotated)
        self.assertEqual(self.request("attach", [{"index": 0}])[0], 400)
        self.assertEqual(self.calls, [])

    def test_invalid_files_and_no_browser(self):
        with self.assertRaises(ValueError):
            viewer.open_viewer([], self.root)
        self.browser.return_value = False
        with self.assertRaises(OSError):
            self.launch()
        self.url = urlsplit(self.browser.call_args.args[0])
        with self.assertRaises(OSError):
            self.request("")
        self.file.write_text("<html>", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.launch()
