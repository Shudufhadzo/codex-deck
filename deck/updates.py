"""Public version metadata only. Install an accepted version after the TUI closes."""

import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import __version__

PACKAGE = "codex-deck-cli"
ROOT = Path(__file__).resolve().parents[1]
CHECK_INTERVAL = 6 * 60 * 60


def stable(version):
    if isinstance(version, str) and re.fullmatch(
        r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", version
    ):
        return tuple(map(int, version.split(".")))
    return None


@dataclass(frozen=True)
class Release:
    version: str

    @property
    def spec(self):
        if not stable(self.version):
            raise ValueError("Invalid release version")
        return f"{PACKAGE}@{self.version}"

    @property
    def command(self):
        return f"npm install -g {self.spec} --ignore-scripts"


def metadata():
    connection = http.client.HTTPSConnection("registry.npmjs.org", timeout=4)
    try:
        connection.request("GET", f"/{PACKAGE}/latest", headers={"User-Agent": PACKAGE})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Version lookup unavailable")
        data = response.read(131073)
        if len(data) > 131072:
            raise ValueError("Unexpected response size")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError("Invalid metadata")
        return value
    finally:
        connection.close()


def check():
    try:
        manifest = metadata()
        if manifest.get("name") == PACKAGE and stable(manifest.get("version")):
            return Release(manifest["version"])
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        pass
    return None


def newer(release):
    installed = stable(__version__)
    target = stable(release.version) if release else None
    return bool(installed and target and target > installed)


def report():
    release = check()
    print(f"Installed Codex Deck {__version__}")
    if not release:
        raise RuntimeError("Could not check npm. Try again later.")
    print(f"Latest on npm {release.version}")
    if newer(release):
        print(release.command)
    else:
        print("No newer stable version found.")


def npm_command():
    # The Node launcher supplies its own absolute path. Never search a project
    # folder for an executable or run a shell with server-provided arguments.
    node = Path(os.environ.get("CODEX_DECK_NODE") or "")
    if not node.is_absolute() or not node.is_file():
        return None
    modules = node.parent if sys.platform == "win32" else node.parent.parent / "lib"
    cli = modules / "node_modules/npm/bin/npm-cli.js"
    if not cli.is_file() and sys.platform == "darwin":
        cli = (node.parent / "npm").resolve()
    if cli.name == "npm-cli.js" and cli.is_file():
        return [str(node), str(cli)]
    return None


def global_install():
    if ROOT.name != PACKAGE or ROOT.parent.name != "node_modules":
        return False
    npm = npm_command()
    if not npm:
        return False
    try:
        with tempfile.TemporaryDirectory() as cwd:
            root = subprocess.check_output(
                [*npm, "root", "--global"], cwd=cwd, text=True, encoding="utf-8",
                stderr=subprocess.DEVNULL, timeout=8,
            ).strip()
        return Path(root).is_absolute() and (Path(root) / PACKAGE).samefile(ROOT)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False


def install(release):
    if not newer(release) or not global_install():
        raise RuntimeError("Installation changed. Check your current version and use --check-update.")
    manifest = ROOT / "package.json"
    current = json.loads(manifest.read_bytes())
    if current.get("name") != PACKAGE or current.get("version") != __version__:
        raise RuntimeError("Another window changed this installation. Reopen Codex Deck.")
    print(f"Updating Codex Deck to {release.version} from npm...", flush=True)
    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run(
            [*npm_command(), "install", "--global", "--ignore-scripts", "--no-audit",
             "--no-fund", "--registry=https://registry.npmjs.org/", release.spec],
            cwd=cwd, check=True, timeout=180,
        )
    result = json.loads(manifest.read_bytes())
    if result.get("name") != PACKAGE or result.get("version") != release.version:
        raise RuntimeError("Could not verify the installed version.")
    print(f"Codex Deck {release.version} installed. Run codex-deck to reopen.")
