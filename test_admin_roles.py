"""Offline role management tests, including the actual Mini App endpoint."""
import ast
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from admin_roles import AdminRoles, parse_admin_id
from user_backup import UserProfileBackup

ROOT = Path(__file__).parent
PY = (ROOT / "main.py").read_text(encoding="utf-8")
JS = (ROOT / "docs/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "docs/index.html").read_text(encoding="utf-8")
TREE = ast.parse(PY)
OWNER = 5152261397


class AdminRoleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "roles.json"
        self.ready = True
        self.registry = AdminRoles(self.path, OWNER, lambda: self.ready, lambda: None)
        self.users = {"123": {"first_name": "Test"}, "456": {}}
        self.actor = OWNER
        self.backup = SimpleNamespace(ready=False, sync_once=AsyncMock())
        self.context = {
            "web": SimpleNamespace(
                json_response=lambda data, status=200, **kw: (status, data)),
            "_miniapp_cors": lambda response: response,
            "_miniapp_auth": lambda request: ({"id": self.actor}, None)
                if self.actor else (None, "no_auth"),
            "is_super_admin": lambda uid: uid == OWNER,
            "admin_roles_storage_ready": lambda: self.ready,
            "SUPER_ADMIN_ID": OWNER,
            "ADMINS": self.registry,
            "_admin_roles_lock": asyncio.Lock(),
            "parse_admin_id": parse_admin_id,
            "load_data": lambda path: self.users,
            "USER_DATA_FILE": "users.json",
            "user_exists": lambda uid: str(uid) in self.users,
            "is_user_banned": lambda uid: uid == 456,
            "user_backup": self.backup,
        }
        target = next(node for node in TREE.body if isinstance(node, ast.AsyncFunctionDef)
                      and node.name == "miniapp_admin_roles_api")
        exec(compile(ast.Module(body=[target], type_ignores=[]), "main.py", "exec"), self.context)

    async def call(self, method="GET", body=None):
        request = SimpleNamespace(method=method, json=AsyncMock(return_value=body))
        return await self.context["miniapp_admin_roles_api"](request)

    async def test_grant_persist_revoke_and_owner_protection(self):
        self.assertEqual(list(self.registry), [OWNER])
        status, data = await self.call("POST", {"action": "add", "user_id": "123"})
        self.assertEqual(status, 200)
        self.assertEqual(data["admins"][1]["role"], "admin")
        self.assertIn(123, self.registry)
        restarted = AdminRoles(self.path, OWNER, lambda: True, lambda: None)
        self.assertIn(123, restarted)
        self.assertEqual((await self.call("POST", {"action": "add", "user_id": "123"}))[0], 200)
        self.assertEqual(list(self.registry), [OWNER, 123])
        for action in ("add", "remove"):
            self.assertEqual((await self.call("POST", {"action": action, "user_id": str(OWNER)}))[0], 403)
        self.assertEqual((await self.call("POST", {"action": "remove", "user_id": "123"}))[0], 200)
        self.assertNotIn(123, restarted)
        self.assertEqual(list(restarted), [OWNER])

    async def test_delegated_admin_and_user_cannot_manage_roles(self):
        self.registry.change(123, True)
        for actor, expected in ((123, 403), (456, 403), (None, 401)):
            self.actor = actor
            self.assertEqual((await self.call())[0], expected)
            self.assertEqual((await self.call("POST", {"action":"add","user_id":"456",
                                                       "role":"super_admin"}))[0], expected)
        self.assertEqual(list(self.registry), [OWNER, 123])

    async def test_bad_id_and_unregistered_and_banned_targets(self):
        for target in ("0", "00123", "", "-123", "1.2", "9999999999999999", True, {}, None):
            self.assertEqual((await self.call("POST", {"action":"add","user_id":target}))[0], 400)
        self.assertEqual((await self.call("POST", {"action":"add","user_id":"999"}))[0], 404)
        self.assertEqual((await self.call("POST", {"action":"add","user_id":"456"}))[0], 409)
        self.assertEqual(list(self.registry), [OWNER])

    async def test_corruption_and_unrestored_storage_fail_closed(self):
        self.registry.change(123, True)
        self.ready = False
        self.assertEqual(list(self.registry), [OWNER])
        self.assertEqual((await self.call())[0], 503)
        self.ready = True
        self.path.write_text("not JSON")
        self.assertEqual(list(self.registry), [OWNER])
        self.assertEqual((await self.call())[0], 503)
        self.assertEqual((await self.call("POST", {"action":"add","user_id":"123"}))[0], 503)
        self.assertEqual(self.path.read_text(), "not JSON")

    async def test_private_backup_preserves_role_revocation(self):
        self.registry.change(123, True)
        backup = UserProfileBackup(self.root / "users.json", self.root / "stats.json",
                                   extra_files={"admin_roles": self.path})
        first = backup._snapshot()
        self.assertEqual(first["settings"]["admin_roles"], {"admins": [123]})
        self.registry.change(123, False)
        latest = backup._snapshot()
        self.path.unlink()
        backup._merge_restore(latest)
        self.assertEqual(list(self.registry), [OWNER])
        self.assertEqual(json.loads(self.path.read_text()), {"admins": []})

    def test_ui_and_route_are_wired(self):
        self.assertIn('"/api/admin-roles", miniapp_admin_roles_api', PY)
        self.assertIn('"is_super_admin": is_super_admin(uid)', PY)
        self.assertIn('id="admin-roles-section" hidden', HTML)
        self.assertIn('id="admin-roles-nav" class="action-small" hidden', HTML)
        self.assertIn("if (!state.isSuperAdmin", JS)
        self.assertIn('api("/api/admin-roles"', JS)
        self.assertIn('if (user.role !== "super_admin")', JS)


if __name__ == "__main__":
    unittest.main()
