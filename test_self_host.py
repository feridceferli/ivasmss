"""Offline tests for local configuration and migration safety."""
import io
import os
import queue
import threading
from types import SimpleNamespace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import run_self_host
from test_user_backup import FakeGitHub
from user_backup import UserProfileBackup


class SelfHostTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {
            "BOT_TOKEN": "123:offline-test",
            "AZE_SMS_API_KEY": "offline-test",
            "NUMBER_ARCHIVE_GITHUB_REPO": "example/private-test",
            "NUMBER_ARCHIVE_GITHUB_TOKEN": "offline-test",
            "DB_FOLDER": folder.name,
            "WEBHOOK_URL": "https://old.example/webhook",
            "RENDER_EXTERNAL_URL": "https://old.example",
            "WEBAPP_URL": "",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch("deploy.run_self_host.shutil.which", return_value="/usr/bin/cloudflared")
    def test_quick_tunnel_overrides_old_render_config(self, _):
        env, url = run_self_host.configuration()
        self.assertEqual(url, "")
        self.assertNotIn("WEBHOOK_URL", env)
        self.assertNotIn("RENDER_EXTERNAL_URL", env)
        self.assertEqual(env["BIND_HOST"], "127.0.0.1")
        self.assertEqual(env["REQUIRE_BACKUP_RESTORE"], "1")
        self.assertEqual(env["CLOUDFLARED_EDGE_IP_VERSION"], "4")

    @patch("builtins.print")
    def test_url_does_not_imply_connection(self, _):
        urls = queue.Queue()
        registered = threading.Event()
        process = SimpleNamespace(stdout=io.StringIO(
            "https://example.trycloudflare.com\n"))
        run_self_host.read_tunnel(process, urls, registered)
        self.assertEqual(urls.get_nowait(), "https://example.trycloudflare.com")
        self.assertFalse(registered.is_set())
        process.stdout = io.StringIO("INF Registered tunnel connection connIndex=0\n")
        run_self_host.read_tunnel(process, urls, registered)
        self.assertTrue(registered.is_set())

    def test_missing_backup_token_rejected(self):
        os.environ.pop("NUMBER_ARCHIVE_GITHUB_TOKEN")
        with self.assertRaisesRegex(ValueError, "backup"):
            run_self_host.configuration()

    def test_stale_quick_url_rejected(self):
        os.environ["WEBAPP_URL"] = "https://old.trycloudflare.com/"
        with self.assertRaisesRegex(ValueError, "Quick Tunnel"):
            run_self_host.configuration()

    def test_stable_https_url_accepted(self):
        os.environ["WEBAPP_URL"] = "https://app.example.org/"
        _, url = run_self_host.configuration()
        self.assertEqual(url, "https://app.example.org/")

    def test_frontend_has_no_render_origin(self):
        for name in ("app.js", "az-provider-diagnostics.js", "world-provider-diagnostics.js",
                     "web-login.js", "index.html", "locales.js"):
            self.assertNotIn("ivasmss.onrender.com", (run_self_host.ROOT / "docs" / name).read_text())


class MigrationBackupTests(unittest.IsolatedAsyncioTestCase):
    async def test_blank_backup_path_defaults_to_existing_archive(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "NUMBER_ARCHIVE_GITHUB_REPO": "example/private-test",
            "NUMBER_ARCHIVE_GITHUB_TOKEN": "offline-test",
            "USER_BACKUP_GITHUB_PATH": "",
        }):
            root = Path(folder)
            backup = UserProfileBackup(root / "users.json", root / "stats.json")
            gh = FakeGitHub()
            gh.stored = b'{"version":1,"users":{"123":{"balance":1}},"stats":{}}'
            await backup.restore(gh, require_existing=True)
            self.assertTrue(backup.ready)
            self.assertTrue((root / "users.json").exists())

    def test_restore_error_hides_unknown_sensitive_message(self):
        self.assertEqual(
            UserProfileBackup._safe_restore_error(ValueError("private value")),
            "ValueError")
        self.assertEqual(
            UserProfileBackup._safe_restore_error(ValueError("Invalid private user backup path")),
            "Invalid private user backup path")

    async def test_empty_remote_does_not_enable_backup(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "NUMBER_ARCHIVE_GITHUB_REPO": "example/private-test",
            "NUMBER_ARCHIVE_GITHUB_TOKEN": "offline-test",
        }):
            root = Path(folder)
            backup = UserProfileBackup(root / "users.json", root / "stats.json")
            with self.assertRaisesRegex(RuntimeError, "Existing private user backup"):
                await backup.restore(FakeGitHub(), require_existing=True)
            self.assertFalse(backup.ready)


if __name__ == "__main__":
    unittest.main()
