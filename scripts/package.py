"""Pack, inspect, install and remove a release without touching the global prefix."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
META = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
NAME, VERSION = META["name"], META["version"]
BASENAME = NAME + "-" + VERSION
VENDOR_DIGEST = "8aef23698be03fe05b6ae8acdd61544ec6094a639dd9c87cc10df805647ad74e"
WINDOWS = sys.platform == "win32"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def run(argv, *, env, cwd=ROOT, expected=0):
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=480,
    )
    text = result.stdout.decode("utf-8-sig", "replace")
    if result.returncode != expected:
        problem = result.stderr.decode("utf-8", "replace")[-1500:] or text[-400:]
        raise RuntimeError(f"{Path(argv[0]).name} returned {result.returncode}. {problem}")
    return text if expected == 0 else text + result.stderr.decode("utf-8-sig", "replace")


def inspect_package(archive):
    # A release only contains the program, guides and verified vendor files.
    expected = {
        "README.md",
        "LICENSE",
        "package.json",
        "QUICKSTART.md",
        "THIRD-PARTY-NOTICES.md",
        "launch.py",
        "follow.py",
        "browser/manifest.json",
        "browser/worker.js",
        "bin/codex-deck.cjs",
        "bin/install.cjs",
        "bin/pixels.cjs",
        "bin/runtime.cjs",
        "bin/runtimes.json",
        "deck/style.tcss",
        "deck/viewer.html",
    }
    expected.update(
        "deck/" + name + ".py"
        for name in (
            "__init__", "app", "commands", "compose", "engine", "formatting", "gallery", "inbox",
            "library", "media", "model", "routines", "rpc", "updates", "usage", "viewer", "views", "workflow",
        )
    )
    hashes = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            require(member.isfile() and member.name.startswith("package/"), "Invalid npm member")
            name = member.name[len("package/") :]
            require(
                name not in hashes and (name in expected or name.startswith("vendor/")),
                "Unexpected npm entry " + name,
            )
            source = ROOT / name
            require(
                source.resolve().is_relative_to(ROOT)
                and source.is_file()
                and not source.is_symlink(),
                "Invalid source file " + name,
            )
            data = tar.extractfile(member).read()
            require(data == source.read_bytes(), "Content mismatch for " + name)
            hashes[name] = digest(data)
    require(
        expected.issubset(hashes), "Missing package entries " + str(expected.difference(hashes))
    )
    vendor = "".join(
        f"{name} {hashes[name]}\n" for name in sorted(hashes) if name.startswith("vendor/")
    )
    require(
        digest(vendor.encode()) == VENDOR_DIGEST,
        "Vendor files differ from the reviewed distribution",
    )
    scripts = META.get("scripts", {})
    require(
        scripts.get("postinstall") == "node bin/install.cjs"
        and not set(scripts) & {"preinstall", "install", "prepare"},
        "Only the reviewed Deck runtime bootstrap may run during installation",
    )
    print(
        f"Inspected {len(hashes)} files, including {vendor.count(chr(10))} verified dependency files.",
        flush=True,
    )
    return hashes


def check_installed(prefix, cwd, env, hashes, *, node, live=False):
    shim = prefix / "codex-deck.cmd" if WINDOWS else prefix / "bin/codex-deck"
    package = (prefix if WINDOWS else prefix / "lib") / "node_modules" / NAME
    require(shim.is_file() and os.access(shim, os.X_OK), "Missing executable npm launcher")
    require(
        all(
            (package / name).is_file() and digest((package / name).read_bytes()) == sha
            for name, sha in hashes.items()
        ),
        "Installed package differs from the tarball",
    )

    def launch(*args, expected=0, settings=env):
        if WINDOWS:
            # Exercise npm's actual .cmd shim through PowerShell. Arguments are
            # passed as data, including spaces and ampersands in the fixture.
            executable = (
                Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            code = (
                "$arguments=@(ConvertFrom-Json -InputObject $env:DECK_VERIFY_ARGS); "
                "& $env:DECK_VERIFY_COMMAND @arguments; exit $LASTEXITCODE"
            )
            command = [executable, "-NoProfile", "-NonInteractive", "-Command", code]
            settings = dict(
                settings, DECK_VERIFY_COMMAND=str(shim), DECK_VERIFY_ARGS=json.dumps(args)
            )
        else:
            command = [shim, *args]
        return run(command, cwd=cwd, env=settings, expected=expected)

    require(launch("--version").strip() == "Codex Deck " + VERSION, "Incorrect launcher version")
    codex = launch("--codex-version").strip()
    require(
        codex.split()[-1:] == [META["dependencies"]["@openai/codex"]],
        "The included Codex CLI does not match the pinned version",
    )
    require("login" in launch("login", "--help").lower(), "Bundled login command unavailable")
    print("Included runtime:", codex, flush=True)
    run(
        [node, ROOT / "scripts/verify-install.cjs", "--verify-images", package / "bin/pixels.cjs"],
        cwd=cwd, env=env,
    )
    print("Verified installed PNG and JPEG image decoding.", flush=True)
    python = launch("--setup").strip()
    require("Codex Deck " + VERSION + " is ready with Python" in python, "Missing Python runtime")
    print(python.splitlines()[0], flush=True)
    # All remaining local runs must work without a download.
    env["CODEX_DECK_NO_DOWNLOAD"] = "1"
    help_text = launch("--help")
    require("--disconnect-browser" in help_text and "codex-deck login" in help_text, "Incomplete help text")
    if not env.get("CODEX_HOME"):
        raise RuntimeError("The fresh installation must use an isolated Codex home.")
    # Test explicitly against the npm binary even when this machine has Desktop.
    # The account check uses an empty private home. It does not perform a login.
    probe = run(
        [node, "-e", "process.stdout.write(require(process.argv[1]).bundledCodex())",
         package / "bin/runtime.cjs"], cwd=cwd, env=env,
    )
    require(Path(probe).resolve().is_relative_to(package.resolve()), "Expected private npm Codex")
    if WINDOWS:
        unsigned = launch("login", "status", expected=1)
        require("not logged in" in unsigned.lower(), "No signed-out status in clean install")
        print("Verified first-run profile has no existing Codex sign-in.", flush=True)
    folder = cwd / "work & notes"
    folder.mkdir()
    require("is ready" in launch(folder.name, "--setup"), "CWD or argument forwarding failed")
    launch("not a real project", "--setup", expected=2)
    sample = cwd / "demo export.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "id": "sample",
                    "title": "Example",
                    "messages": [{"role": "assistant", "text": "Synthetic test only"}],
                }
            ]
        ),
        encoding="utf-8",
    )
    require("Imported conversations 1" in launch("--import-chatgpt", sample.name), "Import failed")
    home = (
        Path(env["LOCALAPPDATA"])
        if WINDOWS
        else Path(env["HOME"])
        / ("Library/Application Support" if sys.platform == "darwin" else ".local/share")
    )
    saved = home / "CodexDeck/data/chats.json"
    require(
        json.loads(saved.read_text(encoding="utf-8"))[0]["id"] == "sample", "Unexpected data path"
    )
    require(
        not list(package.rglob("*.pyc")) and not list(package.rglob("host.json")),
        "Install was modified",
    )
    if live:
        # Explicit, local developer check only. No turns and no account data in the archive.
        settings = dict(os.environ, CODEX_DECK_NO_DOWNLOAD="1")
        result = launch("--check", settings=settings)
        require("Connected. Available models" in result, "Codex catalog unavailable")
        print(
            next(line for line in result.splitlines() if line.startswith("Connected.")), flush=True
        )
    print(
        "Verified shim, version, help, project path, error code and isolated user storage.",
        flush=True,
    )
    return shim, package, saved


def release(archive):
    output = ROOT / "outputs"
    output.mkdir(exist_ok=True)
    sha = digest(archive.read_bytes())
    checksum = archive.name + ".sha256"
    check_text = f"{sha}  {archive.name}\n"
    with tempfile.TemporaryDirectory(dir=output, prefix=".pack-") as stage:
        folder = Path(stage)
        shutil.copyfile(archive, folder / archive.name)
        (folder / checksum).write_text(check_text, encoding="ascii", newline="\n")
        bundle = folder / ("Codex-Deck-" + VERSION + "-Windows-macOS.zip")
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.write(folder / archive.name, archive.name, compress_type=zipfile.ZIP_STORED)
            z.write(folder / checksum, checksum)
            z.write(ROOT / "QUICKSTART.md", "QUICKSTART.md")
        with zipfile.ZipFile(bundle) as z:
            require(z.testzip() is None and digest(z.read(archive.name)) == sha, "Bad release ZIP")
        for item in (folder / archive.name, folder / checksum, bundle):
            os.replace(item, output / item.name)
    print("Release", archive.name, "SHA256", sha)
    print("Share", output / bundle.name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("node")
    parser.add_argument("npm")
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--managed", action="store_true")
    parser.add_argument(
        "--skip-hooks", action="store_true",
        help="verify fallback setup for users whose npm policy ignores lifecycle scripts",
    )
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--posix-probe",
        action="store_true",
        help="test npm Unix symlinks on a Linux host with local Python",
    )
    parser.add_argument(
        "--archive", type=Path, help="verify a prebuilt npm archive from this source"
    )
    args = parser.parse_args()
    if args.posix_probe:
        require(
            sys.platform == "linux" and not (args.managed or args.release or args.check),
            "POSIX probe is a local Linux-only simulation",
        )
    else:
        require(
            sys.platform in {"win32", "darwin"}, "Use Windows or macOS for a native release check"
        )
    require(
        not (args.managed and args.check),
        "Run the isolated managed test separately from a live check",
    )
    with tempfile.TemporaryDirectory(prefix="Codex Deck package ") as temp:
        base = Path(temp).resolve()
        prefix = base / "npm prefix"
        work = base / "test project"
        work.mkdir()
        # Keep npm's lifecycle and CLI checks inside a clean profile. No user
        # npmrc, credentials, Desktop hints or preinstalled CLI on the test PATH.
        keep = {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PROCESSOR_ARCHITECTURE",
            "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "PROGRAMFILES", "PROGRAMFILES(X86)",
        }
        env = {key: value for key, value in os.environ.items() if key.upper() in keep}
        # Codex requires an explicit CODEX_HOME override to exist already.
        (base / ".codex").mkdir()
        env.update(USERPROFILE=str(base), HOME=str(base), CODEX_HOME=str(base / ".codex"))
        if WINDOWS:
            system = Path(os.environ["SystemRoot"])
            paths = [system / "System32", system]
            env.update(LOCALAPPDATA=str(base / "Local AppData"), APPDATA=str(base / "Roaming"))
        else:
            paths = [Path("/usr/bin"), Path("/bin")]
        env["PATH"] = os.pathsep.join(map(str, [Path(args.node).parent, *paths]))
        if args.managed and not WINDOWS:
            env["CODEX_DECK_PYTHON"] = "managed"
        elif not args.managed:
            env.update(CODEX_DECK_PYTHON=sys.executable, CODEX_DECK_NO_DOWNLOAD="1")
        npm_env = dict(
            env,
            npm_config_cache=str(base / "npm-cache"),
            npm_config_audit="false",
            npm_config_fund="false",
            npm_config_update_notifier="false",
            npm_config_fetch_retries="1",
        )

        def npm(*params):
            options = [] if params[0] == "install" and not args.skip_hooks else ["--ignore-scripts"]
            if params[0] != "install":
                options.append("--offline")
            return run([args.node, args.npm, *params, *options], env=npm_env)

        if args.archive:
            archive = args.archive.resolve(strict=True)
        else:
            npm("pack", "--pack-destination", str(base), "--silent")
            archive = base / (BASENAME + ".tgz")
        require(archive.name == BASENAME + ".tgz", "Wrong package version")
        hashes = inspect_package(archive)
        # npm 10 rejects Linux clients for a Windows/macOS package even with
        # --os=darwin. Relax only that simulated install in a new, empty prefix.
        # Native verification and release builds always enforce normal checks.
        require(not prefix.exists() and prefix.parent == base, "Expected a fresh npm prefix")
        platform = ["--force"] if args.posix_probe else []
        npm("install", "--global", "--prefix", str(prefix), str(archive), *platform)
        require(prefix.resolve().is_relative_to(base), "Unexpected npm prefix")
        if args.managed and not args.skip_hooks:
            # No lazy download is allowed to mask a skipped or broken hook.
            if WINDOWS:
                runtime_root = Path(env["LOCALAPPDATA"]) / "CodexDeck/runtime"
                require(any(runtime_root.glob("*/python/python.exe")), "Missing npm-prepared Python")
            env["CODEX_DECK_NO_DOWNLOAD"] = "1"
            print("Checking npm-prepared Python with downloads disabled.", flush=True)
        shim, package, saved = check_installed(
            prefix, work, env, hashes, node=args.node, live=args.check
        )
        npm("uninstall", "--global", "--prefix", str(prefix), NAME, *platform)
        require(
            not shim.exists()
            and not shim.is_symlink()
            and not package.exists()
            and saved.is_file(),
            "Uninstall did not remove just the package",
        )
        print("Temporary npm installation removed. Synthetic user data preserved.", flush=True)
        if args.release:
            release(archive)


if __name__ == "__main__":
    main()
