"""Exercise discovery and consent without contacting npm or replacing a user's CLI."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launch import Deck
from deck import updates
from deck.views import Ask


class Versions(unittest.TestCase):
    def test_npm_latest_only(self):
        with patch("deck.updates.http.client.HTTPSConnection") as connect:
            client = connect.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"name":"codex-deck-cli","version":"1.10.1"}'
            release = updates.check()
            self.assertEqual(release, updates.Release("1.10.1"))
            self.assertEqual(release.command, "npm install -g codex-deck-cli@1.10.1 --ignore-scripts")
            connect.assert_called_once_with("registry.npmjs.org", timeout=4)
            self.assertEqual(client.request.call_args.args, ("GET", "/codex-deck-cli/latest"))
            client.close.assert_called_once()

    def test_numeric_versions_and_no_downgrade(self):
        with patch.object(updates, "__version__", "1.9.9"):
            for version in ("1.10.0", "2.0.0", "1.9.10"):
                self.assertTrue(updates.newer(updates.Release(version)))
            for version in ("1.9.9", "1.8.11", "1.10.0-beta.1", "junk", "2.0.0 --force"):
                self.assertFalse(updates.newer(updates.Release(version)))
                with self.assertRaises(RuntimeError):
                    updates.install(updates.Release(version))

    def test_bad_response_or_network_is_silent(self):
        with patch.object(updates, "metadata", side_effect=[
            OSError(), TimeoutError(), ValueError(), {}, {"name": "codex-deck", "version": "2.0.0"},
            {"name": updates.PACKAGE, "version": "2.0.0; echo bad"},
        ]):
            for _ in range(6):
                self.assertIsNone(updates.check())

    def test_other_window_already_updated(self):
        with patch.object(updates, "global_install", return_value=True), patch.object(
            Path, "read_bytes", return_value=b'{"version":"10.0.0"}'
        ), patch("deck.updates.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "Another window"):
                updates.install(updates.Release("10.0.0"))
            run.assert_not_called()


class UpdateUI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        self.app = Deck(str(Path.cwd()), offline=True)
        self.release = updates.Release("10.0.0")
        self.check = self.enterContext(patch.object(updates, "check", return_value=self.release))
        self.is_global = self.enterContext(patch.object(updates, "global_install", return_value=True))
        self.install = self.enterContext(patch.object(updates, "install"))

    async def test_startup_nonblocking_later_and_manual_check(self):
        app = self.app
        app.offline = False
        app.begin = AsyncMock()
        with patch.dict(os.environ, CODEX_DECK_NO_UPDATE_CHECK="0"):
            async with app.run_test(size=(94, 25)) as pilot:
                await pilot.pause()
                self.assertTrue(app.update_bar.display)
                self.assertIs(app.focused, app.panels[0].editor)
                await pilot.press("x")
                self.assertTrue(await pilot.click("#update-later"))
                await app.check_updates().wait()
                self.assertFalse(app.update_bar.display)
                app.action_menu("update")
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, Ask)
                self.assertIn(self.release.command, app.screen.prompt)
                await pilot.press("enter")
                self.assertIsNone(app.update_on_exit)
                self.assertEqual(app.panels[0].editor.text, "x")
                self.install.assert_not_called()

    async def test_schedule_cancel_and_quit(self):
        app = self.app
        async with app.run_test(size=(120, 34)) as pilot:
            for cancel in (True, False):
                await app.check_updates().wait()
                await pilot.pause()
                if cancel:
                    self.assertTrue(await pilot.click("#update-install"))
                else:
                    await pilot.press(*"/update", "enter")
                await pilot.pause(0.25)
                self.assertTrue(await pilot.click("#answer-0"))
                await pilot.pause()
                self.assertEqual(app.update_on_exit, self.release)
                self.install.assert_not_called()
                if cancel:
                    self.assertTrue(await pilot.click("#update-later"))
                    self.assertIsNone(app.update_on_exit)
            await pilot.press("ctrl+q")
        self.assertEqual(app.return_value, self.release)

    async def test_other_install_shows_command_only(self):
        self.is_global.return_value = False
        async with self.app.run_test(size=(92, 30)) as pilot:
            await self.app.check_updates().wait()
            await pilot.pause()
            self.assertTrue(await pilot.click("#update-install"))
            await pilot.pause()
            self.assertIn(self.release.command, self.app.screen.prompt)
            await pilot.press("enter")
            self.assertIsNone(self.app.update_on_exit)

    async def test_opt_out_and_no_new_release(self):
        app = self.app
        app.offline = False
        app.begin = AsyncMock()
        with patch.dict(os.environ, CODEX_DECK_NO_UPDATE_CHECK="1"):
            async with app.run_test() as pilot:
                await pilot.pause()
                self.check.assert_not_called()
                for result in (None, updates.Release(updates.__version__)):
                    self.check.return_value = result
                    await app.check_updates().wait()
                    self.assertFalse(app.update_bar.display)
                self.is_global.assert_not_called()
