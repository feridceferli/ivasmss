"""Offline role management tests, including the actual Mini App endpoint."""
import ast
import asyncio
import json
import tempfile
import unittest
import sys
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from admin_roles import AdminRoles, ADMIN_PERMISSIONS, ADMIN_ACTIONS, parse_admin_id, parse_permissions
from user_backup import UserProfileBackup
from api_sales import ApiSalesError
from number_pricing import initial_prices, price_rule, valid_country, valid_range, quote_range, PricingError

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
            "parse_permissions": parse_permissions,
            "ADMIN_PERMISSIONS": ADMIN_PERMISSIONS,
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
        self.assertEqual(data["admins"][1]["permissions"], [])
        self.assertEqual(set(item["key"] for item in data["permission_options"]), set(ADMIN_PERMISSIONS))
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
            self.assertEqual((await self.call("POST", {"action":"set_permissions","user_id":"123",
                                                       "permissions":["balances"]}))[0], expected)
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
        self.assertEqual(first["settings"]["admin_roles"], {"admins": [123], "permissions": {"123": []}})
        self.registry.change(123, False)
        latest = backup._snapshot()
        self.path.unlink()
        backup._merge_restore(latest)
        self.assertEqual(list(self.registry), [OWNER])
        self.assertEqual(json.loads(self.path.read_text()), {"admins": [], "permissions": {}})

    async def test_per_admin_grants_and_revocation_survive_restart(self):
        # Existing role-file schema migrates to read-only, not full access.
        self.path.write_text(json.dumps({"admins":[123]}))
        self.assertIn(123, self.registry)
        self.assertFalse(self.registry.can_edit(123, "prices"))
        self.assertTrue(self.registry.can_act(123, "api-sales", "promo_preview"))
        status, data = await self.call("POST", {"action":"set_permissions", "user_id":"123",
                                               "permissions":["prices", "channels"]})
        self.assertEqual(status, 200)
        self.assertEqual(data["admins"][1]["permissions"], ["channels", "prices"])
        self.assertEqual(set(self.registry.permissions(OWNER)), set(ADMIN_PERMISSIONS))
        restarted = AdminRoles(self.path, OWNER, lambda: True, lambda: None)
        self.assertTrue(restarted.can_act(123, "prices", "set_country"))
        self.assertTrue(restarted.can_act(123, "admin-tools", "add_channel"))
        self.assertFalse(restarted.can_act(123, "admin", "balance"))
        self.assertFalse(restarted.can_act(123, "admin-roles", "set_permissions"))
        self.assertFalse(restarted.can_act(123, "prices", "unknown_action"))
        status, _ = await self.call("POST", {"action":"set_permissions", "user_id":"123","permissions":[]})
        self.assertEqual(status, 200)
        self.assertFalse(restarted.can_edit(123, "prices"))
        self.registry.set_permissions(123, ["prices"])
        self.registry.change(123, False)
        self.registry.change(123, True)
        self.assertEqual(restarted.permissions(123), [])

    async def test_no_grant_to_owner_nonadmin_or_invalid_keys(self):
        self.registry.change(123, True)
        for values in (["role_management"], ["*"], "prices", {"prices": True}, [False], [None]):
            status, _ = await self.call("POST", {"action":"set_permissions","user_id":"123","permissions":values})
            self.assertEqual(status, 400)
        self.assertEqual((await self.call("POST", {"action":"set_permissions","user_id":str(OWNER),"permissions":[]}))[0], 403)
        self.assertEqual((await self.call("POST", {"action":"set_permissions","user_id":"999","permissions":["prices"]}))[0], 404)
        self.assertFalse(self.registry.can_edit(123, "prices"))

    async def test_granular_rights_backup_round_trip(self):
        self.registry.change(123, True)
        self.registry.set_permissions(123, ["prices"])
        backup = UserProfileBackup(self.root / "users.json", self.root / "stats.json",
                                   extra_files={"admin_roles": self.path})
        snapshot = backup._snapshot()
        self.path.unlink()
        backup._merge_restore(snapshot)
        self.assertTrue(self.registry.can_edit(123, "prices"))
        self.assertFalse(self.registry.can_edit(123, "balances"))

    async def test_actual_http_handlers_deny_every_ungranted_mutation(self):
        """Send every write directly, not through the disabled UI."""
        self.registry.change(123, True)
        self.actor = 123
        self.backup.ready = True
        write = Mock(side_effect=AssertionError("Permission bypass reached a write"))
        fake_cfg = SimpleNamespace(validate=lambda: None)
        fake_whatsapp = SimpleNamespace(
            WhatsAppConfig=SimpleNamespace(from_env=lambda: fake_cfg),
            WhatsAppConfigError=ValueError, get_whatsapp_smoke_test=write,
        )
        self.context.update({
            "is_admin": lambda uid: uid in self.registry,
            "_api_sales_persistence_lock": asyncio.Lock(),
            "ApiSalesError": ApiSalesError,
            "save_data": write, "save_number_prices": write,
            "save_system_config": write, "api_sales_store": write,
            "manual_topups": write, "save_bot_promo_admin_change": write,
        })
        functions = {
            "admin": "miniapp_admin_api", "prices": "miniapp_prices_api",
            "topup-details": "miniapp_topup_details_api", "api-sales": "miniapp_api_sales_api",
            "bot-promos": "miniapp_bot_promos_api", "admin-tools": "miniapp_admin_tools_api",
        }
        selected = set(functions.values()) | {"admin_can_act", "admin_action_denied"}
        for n in TREE.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in selected:
                exec(compile(ast.Module(body=[n], type_ignores=[]), "main.py", "exec"), self.context)
        with patch.dict(sys.modules, {"whatsapp_safe": fake_whatsapp}):
            for route, actions in ADMIN_ACTIONS.items():
                handler = self.context[functions[route]]
                for action, perm in actions.items():
                    if perm == "view":
                        continue
                    with self.subTest(route=route, action=action):
                        request = SimpleNamespace(method="POST", json=AsyncMock(
                            return_value={"action": action, "user_id": "456", "amount": 100}))
                        status, data = await handler(request)
                        self.assertEqual(status, 403)
                        self.assertEqual(data["error"], "admin_read_only")
        write.assert_not_called()

    async def test_actual_price_endpoint_allows_only_granted_admin_and_rechecks(self):
        self.registry.change(123, True)
        self.registry.set_permissions(123, ["prices"])
        self.actor = 123
        save = Mock()
        self.context.update({
            "is_admin": lambda uid: uid in self.registry,
            "load_number_prices": initial_prices,
            "save_number_prices": save, "price_rule": price_rule,
            "valid_country": valid_country, "valid_range": valid_range,
            "quote_range": quote_range, "PricingError": PricingError,
        })
        for n in TREE.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in {
                    "admin_can_act", "admin_action_denied", "miniapp_prices_api"}:
                exec(compile(ast.Module(body=[n], type_ignores=[]), "main.py", "exec"), self.context)
        handler = self.context["miniapp_prices_api"]
        req = SimpleNamespace(method="POST", json=AsyncMock(return_value={
            "action": "set_country", "country_iso": "AZ", "price": "2.00", "free": False,
        }))
        self.assertEqual((await handler(req))[0], 200)
        self.assertEqual(save.call_count, 1)
        self.registry.set_permissions(123, [])
        self.assertEqual((await handler(req))[0], 403)
        self.assertEqual(save.call_count, 1)
        self.assertEqual((await handler(SimpleNamespace(method="GET")))[0], 200)
        self.actor = OWNER
        self.assertEqual((await handler(req))[0], 200)
        self.assertEqual(save.call_count, 2)

    async def test_direct_legacy_mutation_callbacks_require_owner(self):
        for name in ("admin_approve_withdraw", "admin_reject_withdraw", "handle_toggle_method_callback"):
            n = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
            for arg in n.args.args:
                arg.annotation = None
            exec(compile(ast.Module(body=[n], type_ignores=[]), "main.py", "exec"), self.context)
            self.registry.change(123, True)
            query = SimpleNamespace(from_user=SimpleNamespace(id=123), answer=AsyncMock())
            update = SimpleNamespace(callback_query=query)
            if name.startswith("admin_"):
                await self.context[name](update, None, "test")
            else:
                await self.context[name](update, None)
            query.answer.assert_awaited_once()
            self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))

    def test_ui_and_route_are_wired(self):
        keys = set(re.findall(r'data-admin-edit="([a-z_]+)"', HTML))
        keys.update(re.findall(r'updateAdminEditControl\(\w+, "([a-z_]+)"\)', JS))
        self.assertEqual(keys, set(ADMIN_PERMISSIONS))
        self.assertIn('action:"set_permissions"', JS)
        for route, actions in ADMIN_ACTIONS.items():
            for perm in actions.values():
                if perm != "view":
                    self.assertIn(perm, keys)
        self.assertIn('"/api/admin-roles", miniapp_admin_roles_api', PY)
        self.assertIn('"is_super_admin": is_super_admin(uid)', PY)
        self.assertIn('id="admin-roles-section" hidden', HTML)
        self.assertIn('id="admin-roles-nav" class="action-small" hidden', HTML)
        self.assertIn("if (!state.isSuperAdmin", JS)
        self.assertIn('api("/api/admin-roles"', JS)
        self.assertIn('if (user.role !== "super_admin")', JS)


if __name__ == "__main__":
    unittest.main()
