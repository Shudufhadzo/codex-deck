"""Short-lived, loopback-only image review for a specific Deck selection."""

import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer

from . import media


_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
_MAX_BODY = 32 * 1024 * 1024
_LIFETIME = 45 * 60
_MAX_SELECTION = 8


class _Review:
    """Snapshot the approved image bytes. No route accepts a path or a URL."""

    def __init__(self, pictures, data_dir, callback):
        self.images = {}
        self.paths = []
        self.data_dir = data_dir
        self.callback = callback
        self.lock = threading.Lock()
        self.closed = threading.Event()
        rows = []
        total = 0
        for i, picture in enumerate(pictures):
            data = media.read_image(picture.path)
            total += len(data)
            if total > 128 * 1024 * 1024 or i >= 64:
                raise ValueError("Select fewer images for one review (64 images or 128 MB).")
            key = f"image/{i}"
            self.images[key] = (_TYPES[media.image_type(data)], data)
            self.paths.append(str(picture.path))
            rows.append({"url": key, "title": picture.title, "source": picture.source})
        if not rows:
            raise ValueError("Choose at least one picture to review.")
        self.catalog = json.dumps({
            "pictures": rows, "attach": callback is not None,
            "limit": _MAX_SELECTION, "maxBody": _MAX_BODY, "maxPixels": media.MAX_PIXELS,
        }).encode("utf-8")
        self.prefix = "/" + secrets.token_urlsafe(32) + "/"
        self.nonce = secrets.token_urlsafe(24)
        template = Path(__file__).with_name("viewer.html").read_text(encoding="utf-8")
        self.page = template.replace("__DECK_NONCE__", self.nonce).encode("utf-8")

    def attach(self, body):
        items = json.loads(body)
        if not isinstance(items, list) or not 1 <= len(items) <= _MAX_SELECTION:
            raise ValueError("Invalid selection")
        paths, seen = [], set()
        for row in items:
            if not isinstance(row, dict) or row.keys() - {"index", "png"}:
                raise ValueError("Invalid attachment")
            index = row.get("index")
            if type(index) is not int or index in seen or not 0 <= index < len(self.paths):
                raise ValueError("Invalid image")
            seen.add(index)
            if "png" in row:
                data = row["png"]
                if not isinstance(data, str) or not data.startswith("data:image/png;base64,iVBORw0KGgo"):
                    raise ValueError("Invalid export")
                path = media.cached_image(data, self.data_dir)
                if not path:
                    raise ValueError("Invalid PNG")
            else:
                path = self.paths[index]
                if media.read_image(path) != self.images[f"image/{index}"][1]:
                    raise ValueError("Image changed")
            paths.append(str(path))
        if self.closed.is_set():
            raise ValueError("Session closed")
        self.callback(paths)


class _Request(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Never write the capability URL or image metadata to terminal history.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def _respond(self, status, content_type="text/plain", data=b""):
        nonce = self.server.review.nonce
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def _route(self):
        review = self.server.review
        host = f"127.0.0.1:{self.server.server_port}"
        if review.closed.is_set() or self.headers.get_all("Host") != [host]:
            return None
        origins = self.headers.get_all("Origin")
        if (self.command == "POST" or origins) and origins != ["http://" + host]:
            return None
        if self.path.startswith(review.prefix):
            return self.path[len(review.prefix):]
        return None

    def do_GET(self):
        route, review = self._route(), self.server.review
        if route == "":
            self._respond(200, "text/html; charset=utf-8", review.page)
        elif route == "catalog":
            self._respond(200, "application/json", review.catalog)
        elif route in review.images:
            self._respond(200, *review.images[route])
        else:
            self._respond(404)

    def do_POST(self):
        review = self.server.review
        if self._route() != "attach" or review.callback is None:
            return self._respond(404)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or self.headers.get_content_type() != "application/json"
            or len(lengths) != 1 or len(lengths[0]) > 9 or not lengths[0].isdecimal()
        ):
            return self._respond(400)
        size = int(lengths[0])
        if not 0 < size <= _MAX_BODY:
            return self._respond(413)
        if not review.lock.acquire(blocking=False):
            return self._respond(409)
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                return self._respond(400)
            review.attach(body)
        except (ValueError, OSError, RecursionError):
            return self._respond(400)
        except Exception:
            # A withdrawn draft or a disconnected client can invalidate the callback.
            return self._respond(409)
        finally:
            review.lock.release()
        self._respond(204)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        # Skip HTTPServer's DNS lookup. The server is only ever reached by numeric IP.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, request, client_address):
        # Clients can close a tab during a transfer. Keep stderr clear for the TUI.
        pass


class _Session:
    def __init__(self, review):
        self._server = _Server(("127.0.0.1", 0), _Request)
        self._server.review = review
        self.url = f"http://127.0.0.1:{self._server.server_port}" + review.prefix
        self._timer = threading.Timer(_LIFETIME, self.close)
        self._timer.daemon = True
        threading.Thread(target=self._server.serve_forever, args=(0.1,), daemon=True).start()
        self._timer.start()

    def close(self):
        review = self._server.review
        if not review.closed.is_set():
            review.closed.set()
            self._timer.cancel()
            self._server.shutdown()
            self._server.server_close()
            review.images.clear()
            review.callback = None


def open_viewer(pictures, data_dir, callback=None):
    """Open the local review. The optional callback runs on the HTTP worker thread."""
    session = _Session(_Review(pictures, data_dir, callback))
    try:
        if not webbrowser.open(session.url, new=2):
            raise OSError("Unable to open your default browser.")
    except Exception:
        session.close()
        raise
    return session
