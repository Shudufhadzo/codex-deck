"""Async client for the signed-in CLI. All traffic goes through local stdio."""

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import __version__


class CodexError(RuntimeError):
    pass


def _executable_file(path):
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def _windows_npm_binary(directory):
    """Resolve the native Codex binary, without executing a batch shim."""
    modules = directory.parent if directory.name == ".bin" else directory / "node_modules"
    package = modules / "@openai/codex"
    targets = [("x64", "x86_64"), ("arm64", "aarch64")]
    if os.environ.get("PROCESSOR_ARCHITECTURE", "").lower() == "arm64":
        targets.reverse()
    for arch, machine in targets:
        target = "codex-win32-" + arch
        # npm can install the native package nested, hoisted, or in older
        # versions ship the vendor directory inside @openai/codex itself.
        for root in (package / "node_modules/@openai" / target, package.parent / target, package):
            vendor = root / "vendor" / (machine + "-pc-windows-msvc")
            for subdir in ("bin", "codex"):
                path = vendor / subdir / "codex.exe"
                if _executable_file(path):
                    return str(path)
    return None


def cli_executable():
    # Python 3.11's shutil.which implicitly searches the current directory on
    # Windows. Opening an arbitrary project must not run a codex.exe in it.
    direct = None
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"') if sys.platform == "win32" else entry)
        if not directory.is_absolute():
            continue
        if sys.platform == "win32":
            if (directory / "codex.cmd").is_file():
                native = _windows_npm_binary(directory)
                if native:
                    return native
            if not direct and _executable_file(directory / "codex.exe"):
                direct = str(directory / "codex.exe")
        elif _executable_file(directory / "codex"):
            return str(directory / "codex")
    return direct


def process_options():
    if sys.platform == "win32" and os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def mac_application_dirs():
    return (Path("/Applications"), Path.home() / "Applications")


def desktop_executable():
    """Find the desktop runtime without requiring a desktop-launched terminal."""
    hint = os.environ.get("CODEX_APP_RUNTIME_CLI_PATH")
    if hint:
        candidate = Path(hint)
        if (sys.platform != "win32" or candidate.suffix.lower() == ".exe") and _executable_file(
            candidate
        ):
            return str(candidate)
    if sys.platform == "darwin":
        best = None
        for directory in mac_application_dirs():
            for app in ("Codex.app", "ChatGPT.app"):
                resources = directory / app / "Contents/Resources"
                for name in ("codex-cli/CodexCLI.app/Contents/MacOS/codex", "codex"):
                    candidate = resources / name
                    if _executable_file(candidate):
                        best = select_cli(best, str(candidate))
                        break
        return best
    if sys.platform != "win32":
        return None
    shell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    if not shell.is_absolute():
        return None
    try:
        result = subprocess.run(
            [
                str(shell),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                "Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1 -ExpandProperty InstallLocation",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8-sig",
            timeout=8,
            check=True,
            **process_options(),
        )
        root = Path(result.stdout.strip())
        path = root / "app/resources/codex.exe"
        if root.is_absolute() and path.is_file():
            return str(path)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return None


def cli_version(path):
    try:
        result = subprocess.run(
            [path, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=5,
            **process_options(),
        )
        version = re.search(rb"\b(\d+)\.(\d+)\.(\d+)\b", result.stdout)
        if version:
            return tuple(map(int, version.groups()))
    except (OSError, subprocess.SubprocessError):
        pass
    return ()


def select_cli(standalone, desktop):
    if not standalone or not desktop or os.path.normcase(standalone) == os.path.normcase(desktop):
        return standalone or desktop
    # Keep the standalone CLI on a tie. The newer binary may ship an expanded
    # model catalog, even when both use the same ChatGPT sign-in.
    return desktop if cli_version(desktop) > cli_version(standalone) else standalone


# Backward-compatible name used by the Windows catalog checks.
select_windows_cli = select_cli


def bundled_executable():
    """The npm launcher supplies the platform-specific binary from its dependency."""
    candidate = Path(os.environ.get("CODEX_DECK_BUNDLED_CODEX", ""))
    if sys.platform == "win32" and candidate.suffix.lower() != ".exe":
        return None
    return str(candidate) if _executable_file(candidate) else None


def executable():
    path = select_cli(select_cli(cli_executable(), desktop_executable()), bundled_executable())
    if not path:
        raise CodexError(
            "Missing Codex runtime. Run npm install -g --include=optional codex-deck-cli "
            "to repair the installation, then codex-deck login to sign in."
        )
    return path


async def sign_in_required(server):
    """The local model catalog can be populated even before the first login."""
    try:
        response = await server.call("account/read", {"refreshToken": False}, timeout=10)
    except CodexError as error:
        if "method not found" in str(error).lower():
            return False
        raise
    return response.get("requiresOpenaiAuth") is True and not response.get("account")


async def visible_models(server):
    """Use the signed-in provider's picker catalog, including every page."""
    params = {"limit": 100, "includeHidden": False}
    seen = set()
    models = {}
    while True:
        page = await server.call("model/list", dict(params))
        for row in page.get("data", []):
            name = row.get("model") or row.get("id")
            if name and not row.get("hidden"):
                models.setdefault(name, row)
        cursor = page.get("nextCursor")
        if not cursor:
            return list(models.values())
        if cursor in seen:
            raise CodexError(
                "Codex returned a repeated model catalog cursor. Press F9 to reconnect."
            )
        seen.add(cursor)
        params["cursor"] = cursor


class Server:
    def __init__(self, on_event):
        self.event = on_event
        self.process = None
        self.reader = None
        self.pending = {}
        self.seq = 0
        self.closing = False
        self.binary = None

    async def connect(self):
        self.closing = False
        self.binary = await asyncio.to_thread(executable)
        # Prefer Windows native isolation, scoped to Deck's private server.
        windows = ["-c", "features.prefer_mxc=true"] if sys.platform == "win32" else []
        self.process = await asyncio.create_subprocess_exec(
            self.binary,
            "app-server",
            "--stdio",
            *windows,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=64 * 1024 * 1024,
            **process_options(),
        )
        self.reader = asyncio.create_task(self.read_messages())
        try:
            await self.call(
                "initialize",
                {
                    "clientInfo": {
                        "name": "codex_deck",
                        "title": "Codex Deck",
                        "version": __version__,
                    },
                    "capabilities": {"experimentalApi": True},
                },
                timeout=25,
            )
            await self.send({"method": "initialized"})
        except BaseException:
            await self.close()
            raise

    async def read_messages(self):
        error = "Codex server disconnected. Reconnect with F9."
        try:
            while line := await self.process.stdout.readline():
                msg = json.loads(line)
                if "method" in msg:
                    try:
                        self.event(msg)
                    except (TypeError, KeyError, ValueError, AttributeError):
                        self.event(
                            {"method": "deck/invalidEvent", "params": {"name": msg["method"]}}
                        )
                    continue
                future = self.pending.get(msg.get("id"))
                if not future or future.done():
                    continue
                if msg.get("error"):
                    future.set_exception(
                        CodexError(msg["error"].get("message", "Codex request failed"))
                    )
                else:
                    future.set_result(msg.get("result", {}))
        except (OSError, ValueError, asyncio.IncompleteReadError) as exc:
            error = f"Lost Codex connection: {exc}"
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(CodexError(error))
            if not self.closing:
                self.event({"method": "deck/disconnected", "params": {"reason": error}})

    async def send(self, data):
        if (
            not self.process
            or self.process.returncode is not None
            or self.process.stdin.is_closing()
        ):
            raise CodexError("No connection to Codex. Press F9 to reconnect.")
        self.process.stdin.write(json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\n")
        await self.process.stdin.drain()

    async def call(self, method, params, timeout=60):
        self.seq += 1
        seq = self.seq
        future = asyncio.get_running_loop().create_future()
        self.pending[seq] = future
        try:
            await self.send({"method": method, "id": seq, "params": params})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError as exc:
            raise CodexError(f"{method} timed out. Check recent sessions before retrying.") from exc
        finally:
            self.pending.pop(seq, None)

    async def close(self):
        self.closing = True
        proc = self.process
        if not proc:
            return
        if proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                await proc.wait()
        if self.reader:
            with contextlib.suppress(asyncio.CancelledError):
                await self.reader
        self.process = None

    async def projects(self):
        """Use the desktop catalog in sidebar order, including projects without chats."""
        projects, cursors = {}, set()
        params = {"limit": 100}
        while True:
            page = await self.call("project/list", params, timeout=10)
            for row in page.get("data", []):
                if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]:
                    projects.setdefault(row["id"], row)
            cursor = page.get("nextCursor")
            if not cursor or cursor in cursors:
                return list(projects.values())
            cursors.add(cursor)
            params = {**params, "cursor": cursor}

    async def recent(self, query="", cursor=None, parent=None, limit=50):
        params = {
            "limit": limit,
            "sortKey": "updated_at",
            "sortDirection": "desc",
            "currentAccountOnly": True,
            "useStateDbOnly": True,
        }
        if query:
            params["searchTerm"] = query
        if cursor:
            params["cursor"] = cursor
        if parent:
            params.update(parentThreadId=parent, sourceKinds=["subAgentThreadSpawn", "subAgent"])
        return await self.call("thread/list", params, timeout=20)

    async def history(self, thread, cursor=None, limit=6, view="full"):
        params = {"threadId": thread, "sortDirection": "desc", "limit": limit, "itemsView": view}
        if cursor:
            params["cursor"] = cursor
        return await self.call("thread/turns/list", params, timeout=25)


async def cloud_tasks():
    binary = await asyncio.to_thread(executable)
    proc = await asyncio.create_subprocess_exec(
        binary,
        "cloud",
        "list",
        "--json",
        "--limit",
        "20",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **process_options(),
    )
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), 22)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise CodexError("Codex Cloud is unavailable. Check codex-deck login status and your connection.")
    return json.loads(output).get("tasks", [])
