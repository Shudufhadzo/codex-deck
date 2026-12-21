"""Image lifecycle and deliberate, pane-scoped attachment selection."""

import asyncio
import base64
import os
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path

from . import media
from .gallery import Gallery
from .library import home_dir
from .model import compact, safe
from .rpc import CodexError, process_options
from .views import Ask, Choose

MEDIA_COMMANDS = {"gallery", "attach", "attachments", "paste-image", "viewer"}
LIMIT = 8


def attachment(path, cwd):
    """Only the user selects paths here. Never expand or run an agent's command."""
    name = path.strip().strip('"')
    if not name or name.startswith(("\\\\", "//")):
        raise ValueError("Choose a local path.")
    file = (Path(cwd) / Path(name).expanduser()).resolve(strict=True)
    suffix = file.suffix.lower()
    if file.is_file() and suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        media.read_image(file)
        return {"type": "localImage", "path": str(file)}
    if file.is_file() and suffix in {".wav", ".mp3", ".m4a", ".ogg", ".flac"}:
        if not 0 < file.stat().st_size <= media.MAX_BYTES:
            raise ValueError("Choose audio up to 16 MiB.")
        return {"type": "localAudio", "path": str(file)}
    if not (file.is_file() or file.is_dir()):
        raise ValueError("Choose a file or folder.")
    return {"type": "text", "text": "Local reference: " + str(file), "text_elements": []}


def describe(part):
    if part["type"] == "text":
        return compact(safe(part["text"]), 120)
    return safe(part.get("name") or Path(part["path"]).name)


def media_versions(inputs):
    versions = {}
    for part in inputs:
        if part.get("type") in {"localImage", "localAudio"}:
            try:
                info = Path(part["path"]).stat()
            except OSError as exc:
                raise CodexError("Media unavailable. Check the file and attach it again.") from exc
            versions[part["path"]] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return versions


def verify_attachments(pane):
    for path, version in media_versions(pane.attachments).items():
        if pane.attachment_versions.get(path, version) != version:
            raise CodexError("An attached file changed. Remove it with /attachments and review it again.")


def image_clipboard(copy=None):
    """Read or copy image data only, using the OS clipboard. No shell interpolation."""
    if sys.platform == "win32":
        shell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        if not shell.is_absolute():
            raise ValueError("No system PowerShell available.")
        script = """
        $ErrorActionPreference='Stop'
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $stream=New-Object System.IO.MemoryStream
        """
        if copy:
            script += """
            [Console]::OpenStandardInput().CopyTo($stream)
            $stream.Position=0
            $image=[Drawing.Image]::FromStream($stream)
            [Windows.Forms.Clipboard]::SetImage($image)
            """
        else:
            script += """
            $image=[Windows.Forms.Clipboard]::GetImage()
            if (!$image -or $image.Width * $image.Height -gt 20000000) { exit 2 }
            $image.Save($stream,[Drawing.Imaging.ImageFormat]::Png)
            if ($stream.Length -gt 16777216) { exit 2 }
            $stream.Position=0
            $stream.CopyTo([Console]::OpenStandardOutput())
            """
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
            input=media.read_image(copy) if copy else b"", capture_output=True, timeout=12, **process_options()
        )
        if result.returncode:
            raise ValueError("Clipboard image unavailable. Copy an image or use /attach.")
        return result.stdout
    if sys.platform != "darwin":
        raise ValueError("Use /attach to select a file on this platform.")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "clipboard.png"
        if copy:
            subprocess.run(["/usr/bin/sips", "-s", "format", "png", copy, "--out", str(file)],
                           check=True, capture_output=True, timeout=10)
            code = "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)"
        else:
            code = """set f to open for access (POSIX file (item 1 of argv)) with write permission
            write (the clipboard as «class PNGf») to f
            close access f"""
        subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e", code, "-e", "end run", str(file)],
                       timeout=10, capture_output=True, check=True)
        return b"" if copy else media.read_image(file)


def save_copy(picture, destination):
    path = Path(destination.strip().strip('"')).expanduser()
    data = media.read_image(picture.path)
    kind = media.image_type(data)
    if not path.is_absolute() or path.suffix.lower() not in ({".jpeg", ".jpg"} if kind == "jpg" else {"." + kind}):
        raise ValueError(f"Choose an absolute path ending in .{kind}.")
    with path.open("xb") as output:
        output.write(data)


class AttachmentsMixin:
    def init_attachments(self):
        self.pictures = []
        self.viewers = []
        self.scanning = set()

    async def close_viewers(self):
        await asyncio.gather(*(asyncio.to_thread(viewer.close) for viewer in self.viewers),
                             return_exceptions=True)
        self.viewers.clear()

    def scan_media(self):
        for pane in self.engine.board.panes:
            if pane.media_pending and pane.slot not in self.scanning:
                self.scanning.add(pane.slot)
                self.engine.schedule(self._collect_media(pane))

    async def _collect_media(self, pane):
        try:
            while pane.media_pending and self.engine.alive(pane):
                key = next(iter(pane.media_pending))
                turn = pane.media_pending.pop(key)
                item = pane.items.get(key)
                if not item:
                    continue
                try:
                    pictures = await media.collect_live(
                        item, None if pane.reference else pane.cwd, home_dir(),
                        self.engine.server if self.engine.online and not pane.reference else None,
                        pane.thread, turn,
                    )
                except (OSError, ValueError, TypeError):
                    continue
                if not self.engine.alive(pane) or pane.items.get(key) is not item:
                    continue
                for picture in pictures:
                    self.note_picture(pane, picture)
        finally:
            self.scanning.discard(pane.slot)

    def note_picture(self, pane, picture):
        source = pane.name or pane.project_name or pane.folder
        picture = media.Picture(picture.path, picture.title, f"{compact(safe(source), 32)} · {picture.source}")
        if picture not in self.pictures:
            self.pictures.append(picture)
            del self.pictures[:-160]
        pane.picture = picture
        pane.change()

    def add_parts(self, pane, parts):
        if not self.engine.alive(pane) or pane.slot in self.sending:
            raise ValueError("The destination changed or is sending. Select the pane again.")
        additions = []
        for part in parts:
            if part not in pane.attachments and part not in additions:
                additions.append(part)
        if len(pane.attachments) + len(additions) > LIMIT:
            raise ValueError(f"Attach up to {LIMIT} items per message.")
        pane.attachment_versions.update(media_versions(additions))
        pane.attachments.extend(additions)
        for part in additions:
            if part["type"] == "localImage":
                path = part["path"]
                self.note_picture(pane, media.Picture(path, Path(path).name, "Draft"))
        pane.change()
        self.notice(f"{len(pane.attachments)} attached to {pane.name or pane.folder} · /attachments to review")

    async def media_menu(self, action, pane, arg):
        if action == "attach":
            path = arg or await self.dialog(Ask(
                "Attach to this draft",
                "Paste an image or audio path. Other files and folders are added as local references."
            ))
            if path:
                self.add_parts(pane, [await asyncio.to_thread(attachment, path, pane.cwd)])
            return
        if action == "paste-image":
            image = await asyncio.to_thread(image_clipboard)
            path = await asyncio.to_thread(media.cached_image, base64.b64encode(image).decode("ascii"), home_dir())
            if not path:
                raise ValueError("No supported image in the clipboard.")
            self.add_parts(pane, [{"type": "localImage", "path": path}])
            return
        if action == "attachments":
            if not pane.attachments:
                self.notice("No attachments. Ctrl+O adds a file.")
                return
            selected = await self.dialog(Choose("Remove attachment", [
                (item, describe(item)) for item in pane.attachments
            ] + [("all", "Remove all")]))
            if selected == "all":
                pane.attachments.clear()
                pane.attachment_versions.clear()
            elif selected in pane.attachments:
                pane.attachments.remove(selected)
                pane.attachment_versions.pop(selected.get("path"), None)
            pane.change()
            return
        if action == "gallery":
            choice = await self.dialog(Gallery(self.pictures, current=pane.picture))
            if not choice:
                return
            action, images = choice
        else:
            images = [pane.picture] if pane.picture else self.pictures[-1:]
        if not images:
            raise CodexError("No images available yet. Ctrl+G follows new images.")
        current = images[0]
        if action == "attach":
            self.add_parts(pane, [{"type": "localImage", "path": p.path} for p in images])
        elif action == "viewer":
            from .viewer import open_viewer
            def receive(paths):
                parts = [attachment(path, pane.cwd) for path in paths]
                if not all(part["type"] == "localImage" for part in parts):
                    raise ValueError("Only images can be returned.")
                self.call_from_thread(self.add_parts, pane, parts)
            handle = await asyncio.to_thread(open_viewer, images, home_dir(), receive)
            self.viewers.append(handle)
        elif action == "save":
            name = await self.dialog(Ask("Save a copy", "New file path", str(Path.home() / Path(current.path).name)))
            if name:
                await asyncio.to_thread(save_copy, current, name)
                self.notice("Saved image copy.")
        elif action == "copy":
            await asyncio.to_thread(image_clipboard, current.path)
            self.notice("Image copied.")
        elif action == "open":
            await asyncio.to_thread(media.read_image, current.path)
            if not await asyncio.to_thread(webbrowser.open, Path(current.path).as_uri()):
                self.notice(current.path)
