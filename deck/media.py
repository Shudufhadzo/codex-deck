"""Bounded, local-only image extraction and terminal rendering."""
import asyncio
import base64
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from rich.color import Color
from rich.style import Style
from rich.text import Text

from .model import compact, safe

MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 20_000_000
_MAX_ENCODED = ((MAX_BYTES + 2) // 3) * 4
_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_MAGIC = re.compile(r"data:image/(png|jpe?g|gif|webp);base64,", re.I)
_MARKDOWN = re.compile(r"!\[([^\]\r\n]{0,256})\]\([ \t]*")
_PIXELS = Path(__file__).resolve().parents[1] / "bin" / "pixels.cjs"
_DECODERS = threading.BoundedSemaphore(2)
_LEVELS = bytes((n + 25) // 51 for n in range(256))


@dataclass(frozen=True)
class Picture:
    path: str
    title: str
    source: str


def image_type(data: bytes) -> str | None:
    """Identify raster headers before caching, decoding or exporting an image."""
    if not 24 <= len(data) <= MAX_BYTES:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        if len(data) < 57 or b"IDAT" not in data or b"IEND\xaeB\x60\x82" not in data:
            return None
        kind = "png"
        w, h = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    elif data.startswith((b"GIF87a", b"GIF89a")):
        kind = "gif"
        w, h = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        kind = "webp"
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
        elif chunk == b"VP8L" and data[20] == 0x2F and len(data) >= 25:
            bits = int.from_bytes(data[21:25], "little")
            w, h = 1 + (bits & 16383), 1 + ((bits >> 14) & 16383)
        elif chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a" and len(data) >= 30:
            w = int.from_bytes(data[26:28], "little") & 16383
            h = int.from_bytes(data[28:30], "little") & 16383
        else:
            return None
    elif data.startswith(b"\xff\xd8\xff"):
        kind = "jpg"
        # The frame marker follows any optional EXIF and comment segments.
        i = 2
        while i + 9 <= len(data) and data[i] == 0xFF:
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            size = int.from_bytes(data[i + 2 : i + 4])
            if size < 2 or i + 2 + size > len(data):
                return None
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                if size < 8:
                    return None
                h = int.from_bytes(data[i + 5 : i + 7])
                w = int.from_bytes(data[i + 7 : i + 9])
                break
            i += size + 2
        else:
            return None
    else:
        return None
    return kind if 0 < w <= 32768 and 0 < h <= 32768 and w * h <= MAX_PIXELS else None


def _link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _plain_path(value):
    # The app server sometimes supplies extended-length local Windows paths.
    if os.name == "nt" and re.match(r"^\\\\\?\\[A-Za-z]:\\", value):
        value = value[4:]
    if not value or len(value) > 4096 or value.startswith(("\\", "//", "/\\")) or "\x00" in value:
        raise ValueError("Expected a local image path.")
    file = Path(value)
    if ":" in value[len(file.drive) :] or (file.drive and not file.is_absolute()):
        raise ValueError("Remote and alternate stream paths are unavailable.")
    return file


def _image_stat(path):
    if path.suffix.lower() not in _EXTENSIONS:
        raise ValueError("Expected an image filename.")
    info = path.lstat()
    if _link(info) or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
        raise ValueError("Expected a regular raster image up to 16 MiB.")
    return info


def read_image(path) -> bytes:
    """Read a previously selected local image with size and signature checks."""
    file = _plain_path(os.fspath(path))
    info = _image_stat(file)
    with file.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size or not image_type(data):
        raise ValueError("Invalid or oversized raster image.")
    return data


def cached_image(data: str, data_dir) -> str | None:
    """Store a data URL or raw base64 image once, with a content-derived name."""
    if not isinstance(data, str) or not data or len(data) > _MAX_ENCODED + 64:
        return None
    header = _MAGIC.match(data)
    try:
        raw = base64.b64decode(data[header.end() :] if header else data, validate=True)
        kind = image_type(raw)
        if not kind or (header and header[1].lower().replace("jpeg", "jpg") != kind):
            return None
        folder = _plain_path(os.fspath(data_dir)).absolute() / "media"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _link(folder.lstat()):
            return None
        path = folder / (hashlib.sha256(raw).hexdigest() + "." + kind)
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if _link(info) or not stat.S_ISREG(info.st_mode):
                return None
            if info.st_size == len(raw):
                with path.open("rb") as current:
                    if current.read(len(raw) + 1) == raw:
                        return str(path)
        stream = tempfile.NamedTemporaryFile(dir=folder, delete=False)
        try:
            with stream:
                stream.write(raw)
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)
        return str(path)
    except (OSError, ValueError, TypeError):
        return None


def _local_image(name, cwd, data_dir):
    """Check containment before accessing any model-provided path component."""
    if not cwd or not isinstance(name, str):
        return None
    try:
        target = _plain_path(name)
        if ".." in target.parts or target.suffix.lower() not in _EXTENSIONS:
            return None
        workspace = _plain_path(os.fspath(cwd)).absolute()
        file = workspace / target
        codex = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
        roots = (
            workspace,
            _plain_path(codex).absolute() / "generated_images",
            _plain_path(os.fspath(data_dir)).absolute() / "media",
        )
        for root in roots:
            if not file.is_relative_to(root):
                continue
            if _link(root.lstat()):
                return None
            checked = root
            for part in file.relative_to(root).parts:
                if os.name == "nt" and (part.endswith((" ", ".")) or Path(part).is_reserved()):
                    return None
                checked /= part
                if _link(checked.lstat()):
                    return None
            resolved = file.resolve(strict=True)
            if not resolved.is_relative_to(root.resolve(strict=True)):
                return None
            read_image(resolved)
            return str(resolved)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return None


def _markdown_images(text):
    if not isinstance(text, str):
        return
    pos = 0
    for _ in range(32):
        match = _MARKDOWN.search(text, pos)
        if not match:
            break
        start = match.end()
        # Local paths may contain balanced parentheses, especially duplicate
        # screenshot names. Data URLs do not need a character-by-character scan.
        if _MAGIC.match(text, start):
            end = text.find(")", start, start + _MAX_ENCODED + 64)
        else:
            depth, end = 1, -1
            for i in range(start, min(start + 4097, len(text))):
                if text[i] == "(":
                    depth += 1
                elif text[i] == ")":
                    depth -= 1
                    if not depth:
                        end = i
                        break
        if end < 0:
            pos = start
            continue
        pos = end + 1
        value = text[start:end].strip()
        if _MAGIC.match(value):
            yield value, match[1]
        elif len(value) <= 4096:
            value = re.sub(r"""\s+["'][^"']*["']$""", "", value).strip("<>")
            yield unquote(value), match[1]


def _parts(rows):
    if isinstance(rows, list):
        yield from (entry for entry in rows[:64] if isinstance(entry, dict))


def _candidates(item):
    kind = item.get("type")
    if kind == "imageGeneration":
        yield item.get("savedPath"), "Generated image", "Generated", False
        yield item.get("result"), "Generated image", "Generated", True
    elif kind == "imageView":
        yield item.get("path"), "", "Viewed", False
    elif kind in ("agentMessage", "userMessage", "mcpToolCall", "dynamicToolCall"):
        if kind == "agentMessage":
            for value, alt in _markdown_images(item.get("text")):
                yield value, alt, "Codex", bool(_MAGIC.match(value))
        result = item.get("result")
        if kind == "mcpToolCall" and isinstance(result, dict):
            rows = result.get("content")
        elif kind == "dynamicToolCall":
            rows = item.get("contentItems")
        else:
            rows = item.get("content")
        source = {"userMessage": "You", "agentMessage": "Codex"}.get(kind, "Tool")
        for part in _parts(rows):
            if part.get("type") == "localImage":
                yield part.get("path"), "", source, False
            elif part.get("type") in ("image", "inputImage", "input_image"):
                payload = (
                    part.get("data") or part.get("imageUrl")
                    or part.get("image_url") or part.get("url")
                )
                yield payload, "Image", source, True
    images = item.get("images")
    if isinstance(images, list):
        for image in images[:8]:
            if isinstance(image, dict):
                yield image.get("dataUrl"), image.get("title"), "Browser", True
            else:
                yield image, "ChatGPT image", "Browser", True


def collect(item, cwd, data_dir) -> list[Picture]:
    """Extract public images from a single history or live item. Use cwd=None for copies."""
    if not isinstance(item, dict) or item.get("type") == "reasoning":
        return []
    found = {}
    budget = 2 * _MAX_ENCODED
    for value, label, source, inline in _candidates(item):
        if not isinstance(value, str) or not value:
            continue
        if inline:
            if len(value) > budget:
                continue
            budget -= len(value)
            path = cached_image(value, data_dir)
        else:
            path = _local_image(value, cwd, data_dir)
        if path and path not in found:
            title = label if isinstance(label, str) and label.strip() else Path(path).name
            found[path] = Picture(path, compact(safe(title), 100), source)
        if len(found) == 8 or (found and item.get("type") == "imageGeneration"):
            break
    return list(found.values())


async def collect_live(item, cwd, data_dir, server=None, thread_id="", turn_id=""):
    """Recover attachment-store images only from their originating Codex item."""
    pictures = await asyncio.to_thread(collect, item, cwd, data_dir)
    if not (server and cwd and thread_id and turn_id and isinstance(item, dict) and item.get("id")):
        return pictures
    generated = item.get("type") == "imageGeneration"
    if generated and not pictures and item.get("fileId") and item.get("status") not in (
        "inProgress", "failed", "canceled",
    ):
        indices = [0]
    elif item.get("type") == "userMessage" and isinstance(item.get("content"), list):
        indices = [
            i for i, part in enumerate(item["content"][:64])
            if isinstance(part, dict) and part.get("type") == "image"
            and part.get("fileId") and not part.get("url")
        ]
    else:
        return pictures

    for index in indices[: 8 - len(pictures)]:
        params = {"threadId": thread_id, "turnId": turn_id, "itemId": item["id"], "index": index}
        try:
            payload = await server.call("thread/images/read", params, timeout=6)
        except (RuntimeError, OSError):
            # Earlier app servers do not implement thread/images/read.
            break
        if isinstance(payload, dict):
            value = payload.get("result" if generated else "url")
            path = await asyncio.to_thread(cached_image, value, data_dir)
            if path and all(p.path != path for p in pictures):
                if generated:
                    pictures.append(Picture(path, "Generated image", "Generated"))
                else:
                    pictures.append(Picture(path, "Image", "You"))
    return pictures


def _node():
    binary = os.environ.get("CODEX_DECK_NODE")
    if binary and Path(binary).is_absolute():
        return binary
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if directory.is_absolute():
            file = directory / ("node.exe" if os.name == "nt" else "node")
            if file.is_file() and os.access(file, os.X_OK):
                return str(file)
    raise FileNotFoundError("Node is unavailable.")


@lru_cache(maxsize=16)
def _sample(path, stamp, width, height, zoom, pan_x, pan_y):
    # Pass bytes on stdin, never a model-provided path or shell expression.
    with _DECODERS:
        image = read_image(path)
        dims = map(str, (width, height, zoom, pan_x, pan_y))
        result = subprocess.run(
            [_node(), "--max-old-space-size=192", str(_PIXELS), *dims],
            input=image,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    w, h = int.from_bytes(result[:2]), int.from_bytes(result[2:4])
    if not (0 < w <= width and 0 < h <= height and len(result) == 4 + w * h * 3):
        raise ValueError("Incomplete thumbnail.")
    return w, h, result[4:]


def _pixels(path, width, height, zoom, pan_x, pan_y):
    file = _plain_path(os.fspath(path))
    info = _image_stat(file)
    stamp = info.st_mtime_ns, info.st_size, info.st_ino
    return _sample(str(file), stamp, width, height, zoom, pan_x, pan_y)


def preview(path, cols, rows, *, zoom=1, pan_x=0.5, pan_y=0.5) -> Text:
    """Return up to two truecolor pixels per terminal cell."""
    try:
        w, h, rgb = _pixels(
            path, max(1, min(cols, 240)), max(1, min(rows, 120)) * 2, zoom, pan_x, pan_y
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return Text("Preview unavailable · Open original", style="dim")
    text = Text(no_wrap=True, overflow="crop")
    for y in range(0, h, 2):
        if y:
            text.append("\n")
        for x in range(w):
            top = 3 * (y * w + x)
            bottom = top + 3 * w if y + 1 < h else top
            fg = Color.from_rgb(*rgb[top : top + 3])
            bg = Color.from_rgb(*rgb[bottom : bottom + 3])
            text.append("▀", style=Style(color=fg, bgcolor=bg))
    return text


def _run(count, mask):
    symbol = chr(63 + mask)
    return f"!{count}{symbol}" if count > 3 else symbol * count


def sixel(path, width, height, *, zoom=1, pan_x=0.5, pan_y=0.5) -> str:
    """Encode a bounded 216-colour SIXEL frame. Only the delimiters are controls."""
    try:
        w, h, rgb = _pixels(
            path, max(1, min(width, 1200)), max(1, min(height, 900)), zoom, pan_x, pan_y
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    output = [f'\x1bPq"1;1;{w};{h}']
    palette = set()
    rgb = rgb.translate(_LEVELS)
    for y in range(0, h, 6):
        bands = {}
        for x in range(w):
            for dy in range(min(6, h - y)):
                i = 3 * ((y + dy) * w + x)
                r, g, b = rgb[i : i + 3]
                index = 36 * r + 6 * g + b
                if index not in palette:
                    output.append(f"#{index};2;{20 * r};{20 * g};{20 * b}")
                    palette.add(index)
                band = bands.setdefault(index, {})
                band[x] = band.get(x, 0) | (1 << dy)
        if y:
            output.append("-")
        # Sparse colour planes omit trailing blanks. X is inserted in ascending order.
        for index, band in bands.items():
            output.append("$#" + str(index))
            cursor = count = mask = 0
            for x, value in band.items():
                if x != cursor or value != mask:
                    output.append(_run(count, mask))
                    output.append(_run(x - cursor, 0))
                    count, mask = 0, value
                count += 1
                cursor = x + 1
            output.append(_run(count, mask))
    output.append("\x1b\\")
    return "".join(output)
