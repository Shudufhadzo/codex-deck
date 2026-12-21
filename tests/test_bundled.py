"""Exercise selected native runtimes without invoking an installed account."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deck import rpc


class BundledRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Deck bundled ")
        self.addCleanup(tmp.cleanup)
        self.binary = Path(tmp.name) / "codex.exe"
        self.binary.touch(mode=0o755)
        self.enterContext(patch.dict(os.environ, CODEX_DECK_BUNDLED_CODEX=str(self.binary)))

    def test_fresh_machine_uses_bundled_binary(self):
        with (
            patch.object(rpc, "cli_executable", return_value=None),
            patch.object(rpc, "desktop_executable", return_value=None),
            patch.object(rpc, "cli_version") as version,
        ):
            self.assertEqual(rpc.executable(), str(self.binary))
            version.assert_not_called()

    def test_newest_wins_preserving_existing_runtime_on_tie(self):
        versions = {"cli": (0, 175, 0), "desktop": (0, 179, 0), str(self.binary): (0, 180, 0)}
        with (
            patch.object(rpc, "cli_executable", return_value="cli"),
            patch.object(rpc, "desktop_executable", return_value="desktop"),
            patch.object(rpc, "cli_version", side_effect=versions.get),
        ):
            self.assertEqual(rpc.executable(), str(self.binary))
            versions[str(self.binary)] = (0, 179, 0)
            self.assertEqual(rpc.executable(), "desktop")
            versions["cli"] = (0, 181, 0)
            self.assertEqual(rpc.executable(), "cli")

    def test_no_batch_shims_or_relative_paths(self):
        shim = self.binary.with_suffix(".cmd")
        shim.touch(mode=0o755)
        with patch.object(rpc.sys, "platform", "win32"):
            for value in ("codex.exe", str(shim), str(self.binary.parent / "absent.exe")):
                with patch.dict(os.environ, CODEX_DECK_BUNDLED_CODEX=value):
                    self.assertIsNone(rpc.bundled_executable())
