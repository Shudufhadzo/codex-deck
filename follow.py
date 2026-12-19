"""Receive a user-selected ChatGPT page over a browser-native local pipe."""

import hashlib
import json
import os
import shlex
import struct
import sys
import tempfile
import time
import uuid
from pathlib import Path

from deck.library import home_dir, save_web_project, write_file

EXTENSION_ID = "cbgljghabdeppplhmncpniamoghmkjmf"
HOST = "local.codex_deck.follow"


def save(page):
    if "projectPath" in page:
        save_web_project(page.get("title"), page["projectPath"])
        return
    ident = str(uuid.UUID(page["id"]))
    if ident != page["id"] or not isinstance(page.get("messages"), list):
        raise ValueError("Expected an ordinary ChatGPT conversation")
    messages = []
    for item in page["messages"][-12:]:
        if item.get("role") in {"user", "assistant"} and isinstance(item.get("text"), str):
            messages.append({"role": item["role"], "text": item["text"][:10000]})
    questions = []
    cards = page.get("questions")
    for card in cards[:8] if isinstance(cards, list) else ():
        if not isinstance(card, dict) or not isinstance(card.get("title"), str):
            continue
        title = card["title"].strip()[:4000]
        if title:
            options = card.get("options")
            labels = options[:12] if isinstance(options, list) else []
            questions.append({
                "title": title,
                "options": [s.strip()[:1000] for s in labels if isinstance(s, str) and s.strip()],
            })
    if not messages and not questions and page.get("cleared") is not True:
        raise ValueError("Empty page")
    row = {
        "id": ident,
        "title": str(page.get("title") or "ChatGPT")[:120],
        "updatedAt": time.time(),
        "messages": messages,
        "questions": questions,
        "source": "browser",
    }
    write_file("follow/" + ident + ".json", row)


def handle(source, target):
    ok = False
    try:
        (length,) = struct.unpack("<I", source.read(4))
        if length < 1 or length > 800000:
            raise ValueError("Invalid size")
        save(json.loads(source.read(length)))
        ok = True
    except (OSError, struct.error, TypeError, ValueError, AttributeError, KeyError):
        pass
    data = json.dumps({"ok": ok}).encode()
    target.write(struct.pack("<I", len(data)) + data)
    target.flush()


REGISTRY_KEYS = tuple(
    rf"Software\{browser}\NativeMessagingHosts\{HOST}"
    for browser in (r"Google\Chrome", r"BraveSoftware\Brave-Browser")
)
MAC_PROFILES = ("Google/Chrome", "BraveSoftware/Brave-Browser")
ORIGIN = f"chrome-extension://{EXTENSION_ID}/"


def _paths():
    """Keep generated files out of npm's potentially read-only package directory."""
    if sys.platform not in ("win32", "darwin"):
        raise RuntimeError("The optional browser reader supports Windows and macOS.")
    script = Path(__file__).resolve()
    # Identifies this installation even when another copy uses the same profile.
    owner = hashlib.sha256(os.fsencode(os.path.normcase(str(script)))).hexdigest()[:16]
    folder = home_dir().parent.resolve() / "native-messaging" / owner
    if sys.platform == "win32":
        return script, folder / "follow.cmd", [folder / "host.json"]
    support = Path.home() / "Library/Application Support"
    manifests = [
        support / browser / "NativeMessagingHosts" / f"{HOST}.json" for browser in MAC_PROFILES
    ]
    return script, folder / "follow", manifests


def _runner(script):
    python = str(Path(sys.executable).absolute())
    if sys.platform == "win32":
        # Quote literal paths, disable ! expansion and pass only the extension origin.
        def quote(path):
            if any(c in path for c in '"\r\n'):
                raise ValueError("Invalid character in browser reader path.")
            return '"' + path.replace("%", "%%") + '"'

        command = f'{quote(python)} -E -s -B -X utf8 {quote(str(script))} "%~1"'
        return (
            "@echo off\r\nsetlocal DisableDelayedExpansion\r\n"
            "chcp 65001 >nul\r\n" + command + "\r\n"
        ).encode("utf-8")
    command = shlex.join([python, "-E", "-s", "-B", "-X", "utf8", str(script)])
    return f'#!/bin/sh\nexec {command} "$1"\n'.encode("utf-8")


def _manifest(runner):
    return {
        "name": HOST,
        "description": "Follow a selected ChatGPT page in Codex Deck",
        "path": str(runner),
        "type": "stdio",
        "allowed_origins": [ORIGIN],
    }


def _matches(path, runner):
    try:
        return json.loads(path.read_text(encoding="utf-8")) == _manifest(runner)
    except (FileNotFoundError, ValueError):
        return False


def _write(path, data, *, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
    try:
        temp.write_bytes(data)
        if executable:
            temp.chmod(0o700)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _registry_path(key):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, kind = winreg.QueryValueEx(handle, "")
    except FileNotFoundError:
        return None
    if kind != winreg.REG_SZ:
        raise RuntimeError(f"Unexpected native messaging registration at {key}.")
    return Path(value)


def register():
    script, runner, manifests = _paths()
    # Refuse to replace another application's registration. Allow the previous
    # Windows installer layout only when its manifest belongs to Codex Deck.
    for path in manifests:
        if path.exists() and not _matches(path, runner):
            raise RuntimeError(
                f"Existing browser reader at {path}. Disconnect it from its original installation first."
            )
    if sys.platform == "win32":
        import winreg

        legacy = [runner.parents[2] / "app" / "host.json", script.parent / "host.json"]
        for key in REGISTRY_KEYS:
            current = _registry_path(key)
            if current is not None and current != manifests[0]:
                if current not in legacy or not _matches(current, current.parent / "follow.cmd"):
                    raise RuntimeError(
                        f"Existing browser reader at {key}. Disconnect it from its original installation first."
                    )

    _write(runner, _runner(script), executable=sys.platform == "darwin")
    data = json.dumps(_manifest(runner), indent=2).encode("utf-8")
    for path in manifests:
        _write(path, data)
    if sys.platform == "win32":
        for key in REGISTRY_KEYS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, str(manifests[0]))
    print(
        "Registered the local ChatGPT reader. Load the unpacked browser extension from",
        script.parent / "browser",
    )


def unregister():
    """Disconnect only this installation, keeping saved conversations and other hosts."""
    script, runner, manifests = _paths()
    if sys.platform == "win32":
        import winreg

        if _matches(manifests[0], runner):
            for key in REGISTRY_KEYS:
                if _registry_path(key) == manifests[0]:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE
                    ) as handle:
                        winreg.DeleteValue(handle, "")
    for path in manifests:
        if _matches(path, runner):
            path.unlink()
    if runner.is_file() and runner.read_bytes() == _runner(script):
        runner.unlink()
    print(
        "Disconnected this installation's browser reader. Remove the unpacked extension in the browser if desired."
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--register"]:
        register()
    elif sys.argv[1:] == ["--unregister"]:
        unregister()
    elif len(sys.argv) > 1 and sys.argv[1] == ORIGIN:
        if os.name == "nt":
            import msvcrt

            for stream in (sys.stdin, sys.stdout):
                msvcrt.setmode(stream.fileno(), os.O_BINARY)
        handle(sys.stdin.buffer, sys.stdout.buffer)
