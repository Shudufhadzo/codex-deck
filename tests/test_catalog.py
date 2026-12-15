import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deck import rpc
from deck.engine import Engine


class ClientSelection(unittest.TestCase):
    def choose(self, standalone, desktop):
        with patch.object(
            rpc, "cli_version", side_effect={"cli": standalone, "desktop": desktop}.get
        ):
            return rpc.select_windows_cli("cli", "desktop")

    def test_newer_desktop(self):
        self.assertEqual(self.choose((0, 174, 0), (0, 177, 4)), "desktop")

    def test_uses_newer_standalone_and_ties(self):
        self.assertEqual(self.choose((0, 180, 1), (0, 177, 4)), "cli")
        self.assertEqual(self.choose((0, 177, 4), (0, 177, 4)), "cli")

    def test_missing_windows_client(self):
        self.assertEqual(rpc.select_windows_cli("cli", None), "cli")
        self.assertEqual(rpc.select_windows_cli(None, "desktop"), "desktop")
        self.assertEqual(self.choose((0, 177, 4), ()), "cli")
        self.assertIsNone(rpc.select_windows_cli(None, None))

    def test_compare_numeric_versions(self):
        with patch.object(rpc.subprocess, "run") as run:
            run.return_value.stdout = b"codex-cli 0.177.10\r\n"
            self.assertEqual(rpc.cli_version("codex.exe"), (0, 177, 10))


class Catalog(unittest.IsolatedAsyncioTestCase):
    async def test_picker_gets_all_pages_once(self):
        service = AsyncMock()
        service.call.side_effect = [
            {"data": [{"model": "a"}, {"model": "hidden", "hidden": True}], "nextCursor": "page2"},
            {"data": [{"model": "a"}, {"id": "b", "isDefault": True}], "nextCursor": None},
        ]
        rows = await rpc.visible_models(service)
        self.assertEqual(rows, [{"model": "a"}, {"id": "b", "isDefault": True}])
        self.assertFalse(service.call.await_args_list[0].args[1]["includeHidden"])
        self.assertNotIn("cursor", service.call.await_args_list[0].args[1])
        self.assertEqual(service.call.await_args_list[1].args[1]["cursor"], "page2")

    async def test_repeated_page_is_rejected(self):
        service = AsyncMock()
        service.call.return_value = {"data": [{"model": "one"}], "nextCursor": "same"}
        with self.assertRaises(rpc.CodexError):
            await rpc.visible_models(service)
        self.assertEqual(service.call.await_count, 2)

    async def test_catalog_default_does_not_override_selection(self):
        for option, expected in [("", "gpt-6.3-astra"), ("gpt-6.2-sol", "gpt-6.2-sol")]:
            engine = Engine(str(Path.cwd()), self.fail, self.fail, default_model=option)
            engine.server = AsyncMock()
            engine.server.call.return_value = {
                "data": [
                    {
                        "model": "gpt-6.3-astra",
                        "defaultReasoningEffort": "medium",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": "medium"},
                            {"reasoningEffort": "high"},
                        ],
                    },
                    {"model": "gpt-6.2-sol", "isDefault": True, "defaultReasoningEffort": "high"},
                ]
            }
            await engine.connect()
            self.assertTrue(engine.online)
            self.assertEqual(engine.models, ["gpt-6.3-astra", "gpt-6.2-sol"])
            self.assertEqual(engine.default_model, expected)
            self.assertTrue(all(p.effort == "high" for p in engine.board.panes))
            await engine.close()
