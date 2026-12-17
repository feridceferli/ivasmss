"""Persistent delegated administrators; the existing owner is never editable."""
import json
import re
from pathlib import Path

from data_storage import atomic_save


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


class AdminRoles:
    def __init__(self, filename, owner, available, changed):
        self.path = Path(filename)
        self.owner = owner
        self.available = available
        self.changed = changed

    def delegated(self):
        if not self.available():
            raise RuntimeError("storage_not_ready")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(data, dict) or not isinstance(data.get("admins"), list):
            raise ValueError("storage_error")
        return sorted({parse_admin_id(uid) for uid in data["admins"]} - {self.owner})

    def __iter__(self):
        # Owner access survives missing/corrupt/unrestored role storage.
        try:
            return iter([self.owner, *self.delegated()])
        except (OSError, ValueError, RuntimeError):
            return iter([self.owner])

    def __contains__(self, uid):
        return uid in list(self)

    def change(self, uid, grant):
        uid = parse_admin_id(uid)
        if uid == self.owner:
            raise ValueError("super_admin_protected")
        current = set(self.delegated())
        if grant:
            current.add(uid)
        else:
            current.discard(uid)
        atomic_save({"admins": sorted(current)}, self.path)
        self.changed()
        return sorted(current)
