"""Small, privacy-preserving operational events for the local server console."""
import re
from time import monotonic

# Only fixed names and method/status metadata may enter the journal.
COMMANDS = {
    "/start": "START", "/menu": "MENU", "/profile": "PROFILE",
    "/balance": "BALANCE", "/leaderboard": "LEADERBOARD",
    "/referral": "REFERRAL",
}
API_ROUTES = {
    "/api/dashboard": "DASHBOARD_REQUEST",
    "/api/profile": "PROFILE_REQUEST",
    "/api/services": "SERVICES_REQUEST",
    "/api/prices": "PRICES_REQUEST",
    "/api/countries": "COUNTRIES_REQUEST",
    "/api/orders": "ORDERS_REQUEST",
    "/api/topup-details": "PAYMENT_PAGE_REQUEST",
    "/api/withdrawals": "ACCOUNT_REQUEST",
    "/api/leaderboard": "LEADERBOARD_REQUEST",
    "/api/activity-history": "HISTORY_REQUEST",
    "/api/admin": "ADMIN_REQUEST",
    "/api/admin-roles": "ADMIN_REQUEST",
    "/api/admin-tools": "ADMIN_REQUEST",
    "/api/web-auth/start": "LOGIN_REQUEST",
    "/api/web-auth/logout": "LOGOUT_REQUEST",
    "/api/get-number": "SERVICE_REQUEST",
    "/api/my-numbers": "ACCOUNT_REQUEST",
    "/api/api-sales": "SERVICE_REQUEST",
}
_LAST = {}


def _emit(source, event, method="-", status="-", interval=0.15):
    # Keys are fixed enum values, never IDs, usernames, URLs or message content.
    key = (source, event, method, status)
    now = monotonic()
    if now - _LAST.get(key, -1000) < interval:
        return
    _LAST[key] = now
    try:
        print(f"[live-activity] {source} {event} {method} {status}", flush=True)
    except (OSError, ValueError):
        # Observability must not interrupt a bot response.
        pass


def observe_number_activation(number, country_prefix=""):
    """Report each persisted rental, never the full number or owner identity."""
    try:
        if not isinstance(number, str) or not re.fullmatch(r"[0-9]{8,15}", number):
            masked = "********"
        else:
            prefix = country_prefix if (isinstance(country_prefix, str)
                and re.fullmatch(r"[1-9][0-9]{0,2}", country_prefix)
                and number.startswith(country_prefix)
                and len(number) > len(country_prefix) + 4) else ""
            masked = ("+" + prefix if prefix else "") + "****" + number[-4:]
        # No sampling: each successful activation gets its own event.
        print(f"[live-activity] NUMBER NUMBER_ACTIVATED {masked}", flush=True)
    except (OSError, ValueError, TypeError):
        pass


async def observe_telegram(update, context):
    """Passive handler in its own group; does not reply or inspect callback values."""
    chat = getattr(update, "effective_chat", None)
    if getattr(chat, "type", None) != "private":
        return
    if getattr(update, "callback_query", None) is not None:
        _emit("BOT", "BUTTON_CLICK")
        return
    message = getattr(update, "message", None)
    if message is None:
        return
    if getattr(message, "web_app_data", None) is not None:
        _emit("BOT", "MINIAPP_EVENT")
        return
    text = getattr(message, "text", "") or ""
    if text.startswith("/"):
        command = text.split(None, 1)[0].lower().split("@", 1)[0]
        _emit("BOT", COMMANDS.get(command, "COMMAND"))
    else:
        _emit("BOT", "MESSAGE_RECEIVED")


async def observe_http(request, handler):
    """Record completion of a curated Mini App request, not its body or query."""
    event = API_ROUTES.get(request.path)
    method = request.method
    if event is None or method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        return await handler(request)
    status = 500
    try:
        response = await handler(request)
        status = response.status
        return response
    except Exception as exc:
        value = getattr(exc, "status", 500)
        status = value if isinstance(value, int) and 100 <= value <= 599 else 500
        raise
    finally:
        # Dashboard requests may come from background refreshes. Reduce repeated
        # read events rather than misrepresenting all of them as manual clicks.
        _emit("MINIAPP", event, method, str(status), interval=2.0 if method == "GET" else 0.1)
