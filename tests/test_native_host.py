"""Native messaging tests. Always use a temporary profile and an in-memory registry."""

import io
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import follow

ROOT = Path(__file__).resolve().parents[1]


class Registry:
    HKEY_CURRENT_USER = object()
    REG_SZ = 1
    KEY_SET_VALUE = 2

    def __init__(self):
        self.values = {}

    def OpenKey(self, root, key, *_):
        assert root is self.HKEY_CURRENT_USER
        return nullcontext(key)

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):
        if (key, name) not in self.values:
            raise FileNotFoundError
        return self.values[key, name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        assert kind == self.REG_SZ and reserved == 0
        self.values[key, name] = value

    def DeleteValue(self, key, name):
        del self.values[key, name]


class NativeHostTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.profile = self.root / "Sample User"
        self.package = self.root / "Alice's App & テスト %PATH%!" / "node_modules" / "codex-deck"
        self.package.mkdir(parents=True)
        self.script = self.package / "follow.py"
        shutil.copyfile(ROOT / "follow.py", self.script)
        self.registry = Registry()
        stack.enter_context(patch.dict(sys.modules, {"winreg": self.registry}))
        stack.enter_context(patch.object(follow, "__file__", str(self.script)))
        stack.enter_context(patch.object(Path, "home", return_value=self.profile))
        stack.enter_context(
            patch.object(follow, "home_dir", return_value=self.profile / "CodexDeck" / "data")
        )
        stack.enter_context(redirect_stdout(io.StringIO()))

    def test_windows_registration_and_conservative_disconnect(self):
        with patch.object(sys, "platform", "win32"):
            follow.register()
            follow.register()
            _, runner, paths = follow._paths()
            self.assertTrue(runner.is_absolute())
            self.assertFalse(runner.is_relative_to(self.package))
            self.assertEqual(set(self.registry.values.values()), {str(paths[0])})
            self.assertEqual(len(self.registry.values), 2)
            self.assertIn("%%PATH%%", runner.read_text(encoding="utf-8"))
            self.assertNotIn("%*", runner.read_text(encoding="utf-8"))
            self.assertEqual(
                json.loads(paths[0].read_text(encoding="utf-8")), follow._manifest(runner)
            )
            self.assertEqual(follow._manifest(runner)["allowed_origins"], [follow.ORIGIN])
            chrome, brave = follow.REGISTRY_KEYS
            self.assertIn("Google\\Chrome", chrome)
            self.assertIn("BraveSoftware\\Brave-Browser", brave)
            self.registry.values[chrome, ""] = "another implementation"
            self.registry.values[brave, "extra"] = "untouched"
            follow.unregister()
            follow.unregister()
            self.assertEqual(
                self.registry.values,
                {(chrome, ""): "another implementation", (brave, "extra"): "untouched"},
            )
            self.assertFalse(paths[0].exists())
            self.assertFalse(runner.exists())
            self.assertEqual(list(self.package.iterdir()), [self.script])

    def test_windows_legacy_installation_upgrade(self):
        with patch.object(sys, "platform", "win32"):
            legacy = self.profile / "CodexDeck" / "app"
            legacy.mkdir(parents=True)
            old = legacy / "host.json"
            old.write_text(json.dumps(follow._manifest(legacy / "follow.cmd")), encoding="utf-8")
            key = (follow.REGISTRY_KEYS[0], "")
            self.registry.values[key] = str(old)
            follow.register()
            self.assertNotEqual(self.registry.values[key], str(old))
            self.assertTrue(old.exists())

    def test_windows_rejects_unrelated_registration(self):
        with patch.object(sys, "platform", "win32"):
            key = (follow.REGISTRY_KEYS[1], "")
            self.registry.values[key] = "another implementation"
            with self.assertRaisesRegex(RuntimeError, "Existing browser reader"):
                follow.register()
            self.assertEqual(self.registry.values, {key: "another implementation"})
            self.assertFalse(follow._paths()[1].exists())

    def test_macos_locations_quoting_and_disconnect(self):
        with patch.object(sys, "platform", "darwin"):
            follow.register()
            follow.register()
            script, runner, manifests = follow._paths()
            support = self.profile / "Library/Application Support"
            self.assertEqual(
                manifests,
                [
                    support / browser / "NativeMessagingHosts" / "local.codex_deck.follow.json"
                    for browser in ("Google/Chrome", "BraveSoftware/Brave-Browser")
                ],
            )
            self.assertTrue(runner.is_absolute())
            self.assertFalse(runner.is_relative_to(self.package))
            lines = runner.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "#!/bin/sh")
            self.assertEqual(
                shlex.split(lines[1]),
                [
                    "exec",
                    str(Path(sys.executable).absolute()),
                    "-E",
                    "-s",
                    "-B",
                    "-X",
                    "utf8",
                    str(script),
                    "$1",
                ],
            )
            if os.name == "posix":
                self.assertEqual(runner.stat().st_mode & 0o777, 0o700)
            for path in manifests:
                self.assertEqual(
                    json.loads(path.read_text(encoding="utf-8")), follow._manifest(runner)
                )
            self.assertFalse(self.registry.values)
            with patch.object(follow, "__file__", str(self.root / "other" / "follow.py")):
                follow.unregister()
                self.assertTrue(all(p.exists() for p in manifests))
            manifests[0].write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Existing browser reader"):
                follow.register()
            follow.unregister()
            follow.unregister()
            self.assertEqual(manifests[0].read_text(encoding="utf-8"), "{}")
            self.assertFalse(manifests[1].exists())
            self.assertFalse(runner.exists())

    def test_real_runner_round_trip(self):
        # Exercise the platform's own launcher without touching the system registry
        # or any real profile. Unix also covers the macOS POSIX shell script.
        for name in ("__init__.py", "library.py", "model.py", "usage.py"):
            (self.package / "deck").mkdir(exist_ok=True)
            shutil.copyfile(ROOT / "deck" / name, self.package / "deck" / name)
        platform = "win32" if os.name == "nt" else "darwin"
        with patch.object(sys, "platform", platform):
            follow.register()
            _, runner, _ = follow._paths()
        ident = "00000000-0000-4000-8000-000000000002"
        page = {"id": ident, "title": "test", "messages": [{"role": "assistant", "text": "hello"}]}
        data = json.dumps(page).encode()
        result = subprocess.run(
            [str(runner), follow.ORIGIN, "--parent-window=0"],
            input=struct.pack("<I", len(data)) + data,
            cwd=self.root,
            env={**os.environ, "LOCALAPPDATA": str(self.profile), "HOME": str(self.profile)},
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(result.returncode, 0, result.stderr[:400])
        self.assertEqual(int.from_bytes(result.stdout[:4], "little"), len(result.stdout) - 4)
        self.assertEqual(json.loads(result.stdout[4:]), {"ok": True})
        path = self.profile / "CodexDeck" / "data" / "follow" / (ident + ".json")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["messages"], page["messages"])

    def test_unsupported_platform_has_actionable_error(self):
        with patch.object(sys, "platform", "linux"):
            with self.assertRaisesRegex(RuntimeError, "Windows and macOS"):
                follow.register()
        self.assertFalse(self.registry.values)


if __name__ == "__main__":
    unittest.main()
