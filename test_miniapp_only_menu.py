"""Regression tests: Telegram bot panel is admin-only; customers use Mini App."""
import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

SOURCE = Path(__file__).with_name("main.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def extract(name, ns):
    matches = [node for node in TREE.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name == name]
    assert len(matches) == 1
    exec(compile(ast.Module(body=matches, type_ignores=[]), "main.py", "exec"), ns)
    return ns[name]


class MiniAppOnlyMenuTests(unittest.TestCase):
    def test_user_gets_only_one_miniapp_button(self):
        ns = {
            "get_user_language": lambda uid: "az",
            "menu_labels": lambda lang: {"mini_app": "🚀 Mini App"},
            "premium_inline_button": lambda label, key, **kwargs:
                InlineKeyboardButton(label, **{k: v for k, v in kwargs.items() if k != "style"}),
            "WebAppInfo": WebAppInfo,
            "InlineKeyboardMarkup": InlineKeyboardMarkup,
            "WEBAPP_URL": "https://example.invalid/app",
            "is_admin": lambda uid: uid == 100,
        }
        menu = extract("main_keyboard", ns)(200)
        self.assertEqual(len(menu.inline_keyboard), 1)
        self.assertEqual(len(menu.inline_keyboard[0]), 1)
        self.assertEqual(menu.inline_keyboard[0][0].web_app.url,
                         "https://example.invalid/app")
        self.assertIsNone(menu.inline_keyboard[0][0].callback_data)

    def test_admin_keeps_full_legacy_panel(self):
        self.assertIn('if not is_admin(user_id):\n        return InlineKeyboardMarkup(rows)', SOURCE)
        self.assertIn('callback_data="menu_admin"', SOURCE)
        self.assertIn('callback_data="menu_get_number"', SOURCE)


class CommandGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reply = AsyncMock()
        self.ns = {
            "is_admin": lambda uid: uid == 100,
            "ApplicationHandlerStop": ApplicationHandlerStop,
            "Update": Update,
            "ContextTypes": ContextTypes,
            "main_keyboard": lambda uid: "MINIAPP_ONLY",
        }
        self.guard = extract("miniapp_only_command_gate", self.ns)

    async def test_non_admin_old_commands_are_blocked(self):
        for command in ("/balance", "/profile", "/get1number", "/searchotp", "/apis"):
            update = SimpleNamespace(
                effective_user=SimpleNamespace(id=200),
                effective_message=SimpleNamespace(text=command, reply_text=self.reply),
                effective_chat=SimpleNamespace(type="private"),
            )
            with self.assertRaises(ApplicationHandlerStop):
                await self.guard(update, None)
        self.assertEqual(self.reply.await_count, 5)

    async def test_necessary_deep_links_and_opt_out_survive(self):
        for command in ("/start", "/menu", "/topup", "/az_request",
                        "/promo_off", "/promo_on"):
            update = SimpleNamespace(
                effective_user=SimpleNamespace(id=200),
                effective_message=SimpleNamespace(text=command, reply_text=self.reply),
                effective_chat=SimpleNamespace(type="private"),
            )
            await self.guard(update, None)
        self.reply.assert_not_awaited()

    async def test_admin_commands_pass(self):
        update = SimpleNamespace(effective_user=SimpleNamespace(id=100))
        await self.guard(update, None)
        self.reply.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
