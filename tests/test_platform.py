"""Platform discovery using temporary CLI layouts, never the user's own executables."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deck import library, rpc


class PlatformLayout(unittest.TestCase):
    def setUp(self):
        # Nested npm package fixtures exceed MAX_PATH under long Windows
        # sandbox temp roots. Use the extended path for both creation and cleanup.
        base = tempfile.gettempdir()
        if os.name == "nt" and not base.startswith("\\\\"):
            base = "\\\\?\\" + base
        tmp = tempfile.TemporaryDirectory(prefix="Codex Deck ", dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin with spaces"
        self.start_patch(
            patch.dict(
                os.environ,
                {
                    "PATH": str(self.bin), "LOCALAPPDATA": "", "CODEX_APP_RUNTIME_CLI_PATH": "",
                    "CODEX_DECK_BUNDLED_CODEX": "",
                },
            )
        )
        self.start_patch(patch.object(Path, "home", return_value=self.root))

    def start_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def make_program(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.chmod(0o755)
        return str(path)

    def test_data_paths_and_isolated_profiles(self):
        with patch.object(sys, "platform", "darwin"):
            data = self.root / "Library/Application Support/CodexDeck/data"
            self.assertEqual(library.home_dir(), data)
            library.write_file("prefs.json", {"layout": "grid"})
            self.assertEqual(library.read_file("prefs.json", None), {"layout": "grid"})
            self.assertTrue((data / "prefs.json").is_file())
        profile = self.root / "isolated"
        with patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}):
            for system in ("win32", "darwin"):
                with patch.object(sys, "platform", system):
                    self.assertEqual(library.home_dir(), profile / "CodexDeck/data")
                    self.assertIsNone(library.read_file("prefs.json", None))
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(library.home_dir(), self.root / ".local/share/CodexDeck/data")

    def test_project_executables_are_not_implicitly_trusted(self):
        for name in ("codex.exe", "codex"):
            self.make_program(self.root / name)
        current = Path.cwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "bin", str(self.bin)])}):
                for system in ("win32", "darwin"):
                    with patch.object(sys, "platform", system):
                        self.assertIsNone(rpc.cli_executable())
        finally:
            os.chdir(current)

    @patch.object(sys, "platform", "win32")
    def test_windows_native_and_global_npm(self):
        direct = self.make_program(self.bin / "codex.exe")
        self.assertEqual(rpc.cli_executable(), direct)
        self.make_program(self.bin / "codex.cmd")
        package = self.bin / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64"
        native = self.make_program(package / "vendor/x86_64-pc-windows-msvc/bin/codex.exe")
        self.assertEqual(rpc.cli_executable(), native)

    @patch.object(sys, "platform", "win32")
    def test_windows_local_npm_with_hoisted_native_dependency(self):
        modules = self.root / "node_modules"
        self.make_program(modules / ".bin/codex.cmd")
        native = self.make_program(
            modules / "@openai/codex-win32-arm64/vendor/aarch64-pc-windows-msvc/bin/codex.exe"
        )
        with patch.dict(os.environ, {"PATH": str(modules / ".bin")}):
            self.assertEqual(rpc.cli_executable(), native)

    @patch.object(sys, "platform", "win32")
    def test_cmd_shim_alone_is_never_executed(self):
        shim = self.make_program(self.bin / "codex.cmd")
        with patch.dict(os.environ, {"CODEX_APP_RUNTIME_CLI_PATH": shim}):
            self.assertIsNone(rpc.cli_executable())
            with patch.object(rpc.subprocess, "run", side_effect=OSError):
                self.assertIsNone(rpc.desktop_executable())

    @patch.object(sys, "platform", "darwin")
    def test_macos_path_and_runtime_hint_compare_versions(self):
        regular = self.make_program(self.bin / "codex")
        desktop = self.make_program(self.root / "Desktop Runtime/codex")
        with patch.dict(os.environ, {"CODEX_APP_RUNTIME_CLI_PATH": desktop}):
            for version, expected in [
                ((1, 2, 0), desktop),
                ((1, 0, 0), regular),
                ((0, 9, 5), regular),
            ]:
                with patch.object(
                    rpc, "cli_version", side_effect={regular: (1, 0, 0), desktop: version}.get
                ):
                    self.assertEqual(rpc.executable(), expected)

    @patch.object(sys, "platform", "darwin")
    def test_both_macos_app_layouts_without_powershell(self):
        apps = self.root / "Applications"
        classic = self.make_program(apps / "Codex.app/Contents/Resources/codex")
        nested = self.make_program(
            apps / "ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        )
        with (
            patch.object(rpc, "mac_application_dirs", return_value=(apps,)),
            patch.object(
                rpc, "cli_version", side_effect={classic: (1, 1, 0), nested: (1, 2, 0)}.get
            ),
            patch.object(rpc.subprocess, "run") as run,
        ):
            self.assertEqual(rpc.process_options(), {})
            self.assertEqual(rpc.executable(), nested)
            Path(nested).unlink()
            self.assertEqual(rpc.executable(), classic)
            run.assert_not_called()

    @patch.object(sys, "platform", "darwin")
    def test_relative_hint_is_ignored_and_missing_cli_has_setup_steps(self):
        with (
            patch.object(rpc, "mac_application_dirs", return_value=()),
            patch.dict(os.environ, {"CODEX_APP_RUNTIME_CLI_PATH": "launch.py"}),
            patch.object(rpc.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(rpc.CodexError, r"--include=optional codex-deck-cli.*codex-deck login"):
                rpc.executable()
            run.assert_not_called()
