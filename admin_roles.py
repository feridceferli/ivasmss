"""Persistent delegated administrators and least-privilege edit rights."""
import json
import re
from pathlib import Path

from data_storage import atomic_save

# Stable keys shared by the API and Mini App. Owner-only role management
# is intentionally not delegatable. New and migrated admins are read-only.
ADMIN_PERMISSIONS = {
    "users": "İstifadəçiləri blokla / blokdan çıxart",
    "az_access": "+994 istifadəçi icazələri",
    "balances": "İstifadəçi balansını dəyiş",
    "prices": "Ölkə və nömrə qiymətləri",
    "rental": "Nömrə və xidmət ayarları",
    "system": "Sistem konfiqurasiyası və görünmə",
    "channels": "Tələb olunan kanallar",
    "referrals": "WhatsApp dəvət parametrləri",
    "api_sales": "API satışı və kataloq",
    "api_promos": "API satış elanları",
    "payment": "Ödəniş məlumatları",
    "low_balance": "Balans bildirişi",
    "hourly_promos": "Saatlıq bot elanları",
    "ai_posts": "AI paylaşım ayarları",
    "world_news": "Dünya xəbərləri",
    "notifications": "Qrupa bildiriş göndərmək",
    "tests": "WhatsApp sınaq mesajı",
}

# Explicit action allowlist. No unknown action gets delegated access.
# "view" is only for existing, non-mutating previews/status actions.
ADMIN_ACTIONS = {
    "admin": {
        "ban": "users", "unban": "users", "az_approve": "az_access",
        "az_revoke": "az_access", "balance": "balances",
        "rental_settings": "rental",
    },
    "prices": dict.fromkeys(("set_country", "reset_country", "set_range",
                             "reset_range", "set_default"), "prices"),
    "topup-details": dict.fromkeys(("set_m10", "set_contact"), "payment"),
    "api-sales": {
        "upsert": "api_sales", "visibility": "api_sales",
        "product_visibility": "api_sales", "delete": "api_sales",
        "promo_settings": "api_promos", "promo_preview": "view",
    },
    "bot-promos": {
        "low_balance_notice": "low_balance", "settings": "hourly_promos",
        "preview": "view", "test": "hourly_promos",
    },
    "admin-tools": {
        "save_settings": "system", "az_section_visibility": "system",
        "wa_referral_settings": "referrals", "add_channel": "channels",
        "remove_channel": "channels", "ai_settings": "ai_posts",
        "ai_preview": "ai_posts", "world_news_settings": "world_news",
        "world_news_preview": "world_news", "whatsapp_status": "view",
        "whatsapp_test": "tests", "group_notice": "notifications",
    },
}


def parse_admin_id(value):
    # Telegram user IDs have at most 52 significant bits (safe in JavaScript).
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("invalid_user_id")
    value = str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value):
        raise ValueError("invalid_user_id")
    uid = int(value)
    if uid >= 2**52:
        raise ValueError("invalid_user_id")
    return uid


def parse_permissions(values):
    if (not isinstance(values, list) or len(values) > len(ADMIN_PERMISSIONS)
            or any(not isinstance(item, str) or item not in ADMIN_PERMISSIONS
                   for item in values)):
        raise ValueError("invalid_permissions")
    return sorted(set(values))


class AdminRoles:
    def __init__(self, filename, owner, available, changed):
        self.path = Path(filename)
        self.owner = owner
        self.available = available
        self.changed = changed

    def _read(self):
        if not self.available():
            raise RuntimeError("storage_not_ready")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {"admins": []}
        if not isinstance(data, dict) or not isinstance(data.get("admins"), list):
            raise ValueError("storage_error")
        admins = {parse_admin_id(uid) for uid in data["admins"]} - {self.owner}
        raw = data.get("permissions", {})
        if not isinstance(raw, dict):
            raise ValueError("storage_error")
        # Validate known IDs/permissions only. Removed accounts never keep rights.
        permissions = {str(uid): parse_permissions(raw.get(str(uid), [])) for uid in admins}
        return admins, permissions

    def delegated(self):
        return sorted(self._read()[0])

    def __iter__(self):
        try:
            return iter([self.owner, *self.delegated()])
        except (OSError, ValueError, RuntimeError):
            return iter([self.owner])

    def __contains__(self, uid):
        return uid in list(self)

    def permissions(self, uid):
        if uid == self.owner:
            return sorted(ADMIN_PERMISSIONS)
        try:
            admins, permissions = self._read()
            return permissions.get(str(uid), []) if uid in admins else []
        except (OSError, ValueError, RuntimeError):
            return []

    def can_edit(self, uid, permission):
        return permission in ADMIN_PERMISSIONS and permission in self.permissions(uid)

    def can_act(self, uid, route, action):
        if not isinstance(action, str):
            return False
        permission = ADMIN_ACTIONS.get(route, {}).get(action)
        if permission == "view":
            return uid in self
        return bool(permission and self.can_edit(uid, permission))

    def _save(self, admins, permissions):
        atomic_save({"admins": sorted(admins),
                     "permissions": {str(uid): permissions.get(str(uid), [])
                                     for uid in sorted(admins)}}, self.path)
        self.changed()

    def change(self, uid, grant):
        uid = parse_admin_id(uid)
        if uid == self.owner:
            raise ValueError("super_admin_protected")
        admins, permissions = self._read()
        if grant:
            admins.add(uid)
        else:
            admins.discard(uid)
            permissions.pop(str(uid), None)
        self._save(admins, permissions)
        return sorted(admins)

    def set_permissions(self, uid, values):
        uid = parse_admin_id(uid)
        if uid == self.owner:
            raise ValueError("super_admin_protected")
        permissions = parse_permissions(values)
        current, stored = self._read()
        if uid not in current:
            raise ValueError("admin_not_found")
        stored[str(uid)] = permissions
        self._save(current, stored)
        return permissions
