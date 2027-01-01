#!/usr/bin/env python3
"""Read-only, local terminal feed for Zərif Dünya and AZE SMS PANEL."""
import argparse
from collections import Counter, deque
import datetime as dt
import json
import os
import queue
import shutil
import socket
import unicodedata
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

ACCESS_LOG = "/var/log/apache2/zerif-shop-access.log"
SHOP_ROUTES = {
    "/": "HOME",
    "/index.php": "HOME",
    "/shop.php": "CATALOG",
    "/product.php": "PRODUCT",
    "/cart.php": "CART",
    "/checkout.php": "CHECKOUT",
    "/contact.php": "CONTACT",
    "/track.php": "ORDER_TRACKING",
    "/info.php": "INFORMATION",
    "/wishlist.php": "FAVORITES",
    "/favorites.php": "FAVORITES",
    "/chat.php": "SUPPORT_CHAT",
    "/visitor-notification.php": "VISITOR_REQUEST",
    "/telegram-chat-webhook.php": "SUPPORT_REPLY",
}
BOT_EVENTS = {
    "START", "MENU", "PROFILE", "BALANCE", "LEADERBOARD", "REFERRAL",
    "COMMAND", "BUTTON_CLICK", "MINIAPP_EVENT", "MESSAGE_RECEIVED",
}
MINIAPP_EVENTS = {
    "DASHBOARD_REQUEST", "PROFILE_REQUEST", "SERVICES_REQUEST", "PRICES_REQUEST",
    "COUNTRIES_REQUEST", "ORDERS_REQUEST", "PAYMENT_PAGE_REQUEST", "ACCOUNT_REQUEST",
    "LEADERBOARD_REQUEST", "HISTORY_REQUEST", "ADMIN_REQUEST", "LOGIN_REQUEST",
    "LOGOUT_REQUEST", "SERVICE_REQUEST", "AZ_ACCESS_REQUEST", "PROMO_REQUEST",
}
# Capture only the method, route and status; never print the original log line.
ACCESS = re.compile(r'^.*?"(GET|POST|PUT|PATCH|DELETE|HEAD) ([^"\s]+) HTTP/[^"\s]+" ([1-5][0-9]{2})(?:\s|$)')
BOT_LINE = re.compile(r'^\[live-activity\] (BOT|MINIAPP) ([A-Z_]+) (GET|POST|PUT|PATCH|DELETE|-) ([1-5][0-9]{2}|-)$')


def parse_shop(line):
    match = ACCESS.match(line)
    if match is None:
        return None
    method, raw_url, status = match.groups()
    try:
        path = urlsplit(raw_url).path
    except ValueError:
        return None
    event = "ADMIN_REQUEST" if path.startswith("/admin/") or path == "/admin" else SHOP_ROUTES.get(path)
    if event is None:
        return None
    if event == "SUPPORT_CHAT" and method == "GET":
        return None  # chat polling is not a new user action
    if method == "POST":
        event = {
            "CART": "CART_UPDATE", "CHECKOUT": "CHECKOUT_SUBMIT",
            "SUPPORT_CHAT": "CHAT_SUBMIT", "CONTACT": "CONTACT_SUBMIT",
        }.get(event, event)
    return ("SHOP", event, method, status)


NUMBER_LINE = re.compile(r"^\[live-activity\] NUMBER NUMBER_ACTIVATED ((?:\+[1-9][0-9]{0,2})?\*{4}[0-9]{4}|\*{8})$")


def parse_bot(line):
    line = line.rstrip("\r\n")
    if line.startswith("[live-activity] START_NAME "):
        try:
            info = json.loads(line.split(" ", 2)[2])
            if not isinstance(info, dict):
                return None
            name = clean_text(info.get("name"), 64) or "Unknown"
            username = info.get("username", "")
            if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", username):
                name += " @" + username
            return "BOT", "START", name, "-"
        except (ValueError, TypeError):
            return None
    selected = NUMBER_LINE.fullmatch(line)
    if selected:
        return "NUMBER", "NUMBER_ACTIVATED", selected.group(1), "-"
    match = BOT_LINE.fullmatch(line)
    if match is None:
        return None
    source, event, method, status = match.groups()
    if source == "BOT" and event in BOT_EVENTS and method == status == "-":
        return source, event, method, status
    if source == "MINIAPP" and event in MINIAPP_EVENTS and method != "-" and status != "-":
        return source, event, method, status
    return None


# No raw provider output, URL, command line, request body or SMS is rendered.
TASK_LIMITS = {
    "WORKERS": 20, "SMS_MONITOR": 1, "COUNTRY_NEWS": 1,
    "USER_BACKUP": 1, "NUMBER_ARCHIVE": 1, "HOURLY_PROMO": 1,
    "LOW_BALANCE": 1, "API_PROMO": 1,
}
AZ = dt.timezone(dt.timedelta(hours=4))
SYSTEM_UNITS = {
    "Apache": "apache2.service", "PHP": "php8.4-fpm.service",
    "Tunnel": "cloudflared.service", "Shop update": "zerif-autoupdate.timer",
    "Shop updater": "zerif-autoupdate.service",
}
USER_UNITS = {
    "Bot": "ivasmss.service", "Bot update": "ivasmss-autoupdate.timer",
    "Bot updater": "ivasmss-autoupdate.service",
}
COLORS = {"SHOP": 35, "BOT": 32, "MINIAPP": 36,
          "NUMBER": 93, "TASK": 94, "SYSTEM": 33, "ERROR": 31}
# Match fixed operational messages, never copy exception details or arbitrary
# text. Carefully allow only bounded aggregate figures.
OPERATION_PATTERNS = [
    (r"^\[services\] cache updated .{1,8} ([0-9]{1,5}) service\(s\)$", "SERVICE_CACHE", "COUNT"),
    (r"^\[world-news\] status=(sent|new_service|send_failed|no_news|disabled|no_fresh_news|no_group|no_headlines|cooldown|not_configured|initialized|nothing_new|translation_unavailable)$", "WORLD_NEWS", "STATUS"),
    (r"^\[global-feed\] status=(sent|new_service|send_failed)$", "COUNTRY_FEED", "STATUS"),
    (r"^\[low-balance-notice\] sent=([0-9]{1,7})$", "LOW_BALANCE_NOTICE", "SENT"),
    (r"^\[bot-hourly-promo\] wave finished targeted=([0-9]{1,7}) sent=([0-9]{1,7})$", "HOURLY_PROMO", "PROMO"),
    (r"^\[api-sales-promo\] Group announcement sent$", "API_PROMO_SENT", ""),
    (r"^\[user-backup\] Existing private backup restored successfully$", "BACKUP_RESTORED", ""),
    (r"^\[startup\] Restored ([0-9]{1,6}) unexpired active leases$", "LEASES_RESTORED", "COUNT"),
    (r"^\[startup\] Polling active; HTTP health on port [0-9]{1,5}$", "POLLING_READY", ""),
    (r"^\[startup\] Webhook active; listening on port [0-9]{1,5}$", "WEBHOOK_READY", ""),
    (r"^\[miniapp\] Global chat menu opens Mini App$", "MINIAPP_READY", ""),
    (r"^\[shutdown\] Private settings and user backup flushed$", "BACKUP_FLUSHED", ""),
]
ERROR_PREFIXES = {
    "[telegram-handler-error]": "TELEGRAM_ERROR",
    "[services] fetch error:": "SERVICE_FETCH_ERROR",
    "[service-country-watch]": "COUNTRY_FEED_ERROR",
    "[number-api] Unexpected or restricted provider range": "PROVIDER_RANGE_ERROR",
    "[number-options] provider request failed:": "NUMBER_PROVIDER_ERROR",
    "[world-news] error=": "WORLD_NEWS_ERROR",
    "[world-news] startup_probe_error=": "NEWS_PROBE_ERROR",
    "[user-backup] Initial restore unavailable:": "BACKUP_UNAVAILABLE",
    "[user-backup] Restore failed": "BACKUP_RESTORE_ERROR",
    "[bot-hourly-promo] worker error=": "PROMO_ERROR",
    "[low-balance-notice] worker error=": "LOW_BALANCE_ERROR",
    "[api-sales-promo] Send failed": "API_PROMO_ERROR",
    "[rental-refunds] retrying after": "REFUND_RETRY",
    "[api-sales] Private backup failed": "API_BACKUP_ERROR",
    "[api-sales] Storage operation failed": "API_STORAGE_ERROR",
    "[miniapp] Could not configure chat menu:": "MINIAPP_MENU_ERROR",
    "[shutdown] Backup flush pending:": "BACKUP_PENDING",
}


def clean_text(value, limit=100):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(" " if unicodedata.category(c).startswith("C")
                            else c for c in value[:400]).split())[:limit]


def parse_operation(line):
    for prefix, event in ERROR_PREFIXES.items():
        if line.startswith(prefix):
            # Only a known class name can be rendered; no exception strings.
            return "ERROR", event, "-", "-"
    for pattern, event, kind in OPERATION_PATTERNS:
        match = re.fullmatch(pattern, line)
        if match:
            detail = "-"
            if kind == "COUNT":
                detail = "count=" + match[1]
            elif kind == "SENT":
                detail = "sent=" + match[1]
            elif kind == "STATUS":
                detail = match[1].upper()
            elif kind == "PROMO":
                detail = "targeted=" + match[1] + " sent=" + match[2]
            return "ERROR" if detail == "SEND_FAILED" else "TASK", event, detail, "-"
    return None


def parse_snapshot(line):
    if not line.startswith("[live-activity] BG_STATE "):
        return None
    try:
        data = json.loads(line.split(" ", 2)[2])
        if not isinstance(data, dict) or set(data) != set(TASK_LIMITS):
            return None
        for label, expected in TASK_LIMITS.items():
            pair = data[label]
            if (not isinstance(pair, list) or len(pair) != 2
                    or any(type(n) is not int for n in pair)
                    or pair[1] != expected or not 0 <= pair[0] <= expected):
                return None
        return data
    except (ValueError, TypeError):
        return None


def journal_record(line):
    try:
        data = json.loads(line)
        if not isinstance(data, dict):
            return None
        msg = data.get("MESSAGE")
        if not isinstance(msg, str) or len(msg) > 4096:
            return None
        stamp = float(data["__REALTIME_TIMESTAMP"])/1000000
        if not 0 < stamp < 4102444800:
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    snapshot = parse_snapshot(msg)
    if snapshot is not None:
        return stamp, "snapshot", snapshot
    event = parse_bot(msg) or parse_operation(msg)
    return (stamp, "event", event) if event else None


def shop_record(line):
    event = parse_shop(line)
    if not event:
        return None
    stamp = time.time()
    match = re.search(r"\[([0-9]{2}/[A-Za-z]{3}/[0-9]{4}:[0-9:]{8} [+-][0-9]{4})\]", line)
    if match:
        try:
            stamp = dt.datetime.strptime(match[1], "%d/%b/%Y:%H:%M:%S %z").timestamp()
        except ValueError:
            pass
    return stamp, "event", event


def unit_status(units, user=False):
    result = {}
    try:
        args = ["systemctl"] + (["--user"] if user else []) + [
            "show", "--no-pager", "-p", "Id", "-p", "LoadState",
            "-p", "ActiveState", "-p", "SubState", *units.values()]
        raw = subprocess.run(args, capture_output=True, text=True,
                             errors="replace", timeout=4).stdout
        names = {v: k for k, v in units.items()}
        for block in raw.split("\n\n"):
            fields = dict(row.split("=", 1) for row in block.splitlines() if "=" in row)
            name = names.get(fields.get("Id"))
            if not name:
                continue
            state = fields.get("ActiveState")
            if fields.get("LoadState") == "not-found":
                state = "missing"
            elif state == "active" and fields.get("SubState") == "waiting":
                state = "waiting"
            elif state == "inactive" and name.endswith("updater"):
                state = "idle"
            result[name] = state if state in {
                "active", "waiting", "idle", "inactive", "activating",
                "deactivating", "failed", "missing", "reloading"
            } else "unknown"
    except (OSError, subprocess.SubprocessError):
        pass
    return {name: result.get(name, "unknown") for name in units}


def system_metrics(previous_cpu=None):
    ram = disk = uptime = cpu = "?"
    current_cpu = previous_cpu
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            mem = {k: int(v.split()[0]) for k, v in
                   (row.split(":", 1) for row in f) if v.split()[0].isdigit()}
        ram = f"{(mem['MemTotal']-mem['MemAvailable'])//1024}/{mem['MemTotal']//1024}MB"
    except (OSError, ValueError, KeyError, IndexError):
        pass
    try:
        usage = shutil.disk_usage("/")
        disk = f"{usage.used/usage.total*100:.0f}%"
        with open("/proc/uptime", encoding="ascii") as f:
            seconds = int(float(f.read().split()[0]))
        uptime = f"{seconds//86400}d {(seconds//3600)%24:02}h {(seconds//60)%60:02}m"
    except (OSError, ValueError, ZeroDivisionError, IndexError):
        pass
    try:
        with open("/proc/stat", encoding="ascii") as f:
            stats = list(map(int, f.readline().split()[1:9]))
        total, idle = sum(stats), stats[3] + stats[4]
        current_cpu = total, idle
        if previous_cpu is not None and total > previous_cpu[0]:
            used = 1 - (idle-previous_cpu[1])/(total-previous_cpu[0])
            cpu = f"{max(0,min(100,used*100)):.0f}%"
    except (OSError, ValueError, IndexError):
        pass
    return {"ram": ram, "disk": disk, "uptime": uptime, "cpu": cpu}, current_cpu


def health():
    bot = shop = "down"
    try:
        with urlopen("http://127.0.0.1:8080/health", timeout=2) as response:
            payload = json.loads(response.read(65536))
        if isinstance(payload, dict) and payload.get("ok") is True:
            mode = payload.get("telegram_mode")
            bot = "ok/" + mode if mode in ("polling","webhook") else "ok"
    except (OSError, ValueError, TypeError):
        pass
    try:
        with socket.create_connection(("127.0.0.1", 8081), timeout=2):
            shop = "listening"
    except OSError:
        pass
    return bot, shop


def put(output, data):
    try:
        output.put_nowait(data)
    except queue.Full:
        pass


def reader(proc, parser, name, output):
    try:
        for line in proc.stdout:
            event = parser(line)
            if event:
                put(output, event)
    finally:
        put(output, (time.time(), "event", ("SYSTEM", name+"_DISCONNECTED", "-", "-")))


def probe_loop(output, stop):
    cpu = None
    while not stop.is_set():
        try:
            status = {**unit_status(SYSTEM_UNITS), **unit_status(USER_UNITS, user=True)}
            metrics, cpu = system_metrics(cpu)
            bot, shop = health()
            put(output, (time.time(), "probe", (status, metrics, bot, shop)))
        except Exception:
            put(output, (time.time(), "event", ("ERROR", "STATUS_CHECK_FAILED", "-", "-")))
        stop.wait(5)


def visible_width(value):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
               for c in value)


def fit(value, width):
    # Clip before adding ANSI escapes; names cannot inject terminal controls.
    width = max(1, width)
    if visible_width(value) <= width:
        return value
    out, used = [], 0
    for c in value:
        size = visible_width(c)
        if used + size > width-1:
            break
        out.append(c)
        used += size
    return "".join(out) + "~"


def time_label(stamp):
    return dt.datetime.fromtimestamp(stamp, AZ).strftime("%H:%M:%S")


class Dashboard:
    def __init__(self):
        self.events = deque(maxlen=220)
        self.starts = deque(maxlen=100)
        self.latest = {}
        self.counts = Counter()
        self.status = {}
        self.metrics = {}
        self.bot = self.shop = "?"
        self.tasks = {}
        self.task_time = 0
        self.probe_time = 0
        self.sequence = 0

    def ingest(self, record):
        stamp, kind, payload = record
        if kind == "snapshot":
            if stamp >= self.task_time:
                self.tasks, self.task_time = payload, stamp
            return
        if kind == "probe":
            self.status, self.metrics, self.bot, self.shop = payload
            self.probe_time = stamp
            return
        source, event, detail, status = payload
        self.sequence += 1
        self.events.append((stamp, self.sequence, source, event, detail, status))
        self.counts[source] += 1
        if status != "-" and int(status) >= 400:
            self.counts["HTTP_ERROR"] += 1
        if source == "BOT" and event == "START":
            self.starts.append((stamp, detail if detail != "-" else "Name unavailable"))
        if source in ("TASK", "ERROR"):
            self.latest[event] = (stamp, detail)

    @staticmethod
    def event_line(record):
        stamp, seq, source, event, detail, status = record
        suffix = "" if detail == "-" else " " + detail
        if status != "-":
            suffix += " HTTP " + status + (" [OK]" if int(status)<400 else " [ERROR]")
        if source == "NUMBER":
            suffix += " [OK]"
        return f"[{time_label(stamp)}] {seq:06X} [{source:<7}] {event}{suffix}"

    def screen(self, width, height):
        now = time.time()
        lines = []
        def add(color, line):
            lines.append((color, fit(line, width-1)))
        def state(name):
            return self.status.get(name, "?").upper()
        def metrics(key):
            return self.metrics.get(key, "?")
        add(92, "AZE SMS PANEL // ZERIF DUNYA  |  LIVE CONTROL CENTER")
        add(90, f"{time_label(now)} AZT | CPU {metrics('cpu')}  RAM {metrics('ram')}  DISK {metrics('disk')}  UPTIME {metrics('uptime')}")
        def status_color(names, checks=()):
            states = [self.status.get(n,"unknown") for n in names]
            if any(s in ("failed","inactive","missing") for s in states) or "down" in checks:
                return 31
            if any(s in ("unknown","activating","deactivating") for s in states) or "?" in checks:
                return 33
            return 96
        add(status_color(("Bot","Apache","PHP","Tunnel"),(self.bot,self.shop)),
            f"BOT {state('Bot')} health={self.bot.upper()} | SHOP Apache={state('Apache')} PHP={state('PHP')}")
        add(status_color(("Tunnel","Bot update","Shop update"),(self.shop,)),
            f"TUNNEL {state('Tunnel')} | SHOP port={self.shop.upper()} | UPDATE timers:")
        add(status_color(("Bot update","Shop update")),
            f"   BOT {state('Bot update')}/{state('Bot updater')} | SHOP {state('Shop update')}/{state('Shop updater')}")
        fresh = now-self.task_time <= 45 and self.status.get("Bot") not in ("inactive", "failed", "missing")
        def task_label(name, alias):
            if not fresh or name not in self.tasks:
                return alias+"=?"
            alive, expected = self.tasks[name]
            return f"{alias}={alive}/{expected}"
        task_color = 33 if not fresh or any(a != b for a,b in self.tasks.values()) else 94
        add(task_color, "BACKGROUND: " + "  ".join(task_label(n,a) for n,a in (
            ("WORKERS","workers"),("SMS_MONITOR","SMS"),("COUNTRY_NEWS","news"),("USER_BACKUP","backup"))))
        add(task_color, "            " + "  ".join(task_label(n,a) for n,a in (
            ("NUMBER_ARCHIVE","archive"),("HOURLY_PROMO","promo"),("LOW_BALANCE","balance"),("API_PROMO","API"))))
        if not fresh:
            add(33, "Background status waiting for current bot snapshot (15s heartbeat).")
        else:
            latest = sorted(self.latest.items(),key=lambda item:item[1][0],reverse=True)[:2]
            if latest:
                add(94, "LAST JOB: " + " | ".join(time_label(stamp)+" "+key+" "+detail for key,(stamp,detail) in latest))
        add(92, f"STARTS {len(self.starts)} recent | BOT {self.counts['BOT']} | SHOP {self.counts['SHOP']} | MINIAPP {self.counts['MINIAPP']} | NUMBER {self.counts['NUMBER']} | ERR {self.counts['ERROR']+self.counts['HTTP_ERROR']}")
        for stamp, name in list(self.starts)[-2:][::-1]:
            add(32, f"  /start  {time_label(stamp)}  {name}")
        add(90, "-"*(width-1))
        remaining = max(0, height-len(lines)-1)
        for record in list(self.events)[-remaining:] if remaining else []:
            color = 31 if record[5] != "-" and int(record[5]) >= 400 else COLORS.get(record[2],37)
            add(color, self.event_line(record))
        while len(lines) < height-1:
            lines.append((90, ""))
        add(90, "CTRL+C close monitor only | selected events, local admin view")
        return lines[:height]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", action="store_true", help="Use scrolling log instead of full-screen dashboard.")
    args = parser.parse_args()
    if os.geteuid() == 0:
        print("Run as the normal Debian user, not with sudo.")
        return 1
    shop_command = ["tail", "-n", "0", "-F", ACCESS_LOG]
    if not os.access(ACCESS_LOG, os.R_OK):
        print("Checking Apache log access (sudo may ask for your password).")
        if subprocess.call(["sudo", "-v"]) == 0:
            shop_command = ["sudo", "-n", *shop_command]
        else:
            shop_command = None
    commands = [
        (["journalctl", "--user", "-u", "ivasmss.service", "-f", "-n", "1500",
          "--since=-24h", "-o", "json", "--no-pager"], journal_record, "BOT")
    ]
    if shop_command:
        commands.append((shop_command, shop_record, "SHOP"))
    output = queue.Queue(maxsize=2500)
    procs = []
    stop = threading.Event()
    dashboard = Dashboard()
    tty = sys.stdout.isatty() and not args.stream
    try:
        for command, decoder, name in commands:
            p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, errors="replace", bufsize=1)
            procs.append(p)
            threading.Thread(target=reader, args=(p, decoder, name, output), daemon=True).start()
        if not shop_command:
            dashboard.ingest((time.time(),"event",("ERROR","SHOP_LOG_UNAVAILABLE","-","-")))
        threading.Thread(target=probe_loop, args=(output,stop), daemon=True).start()
        if tty:
            sys.stdout.write("\033[?1049h\033[?25l")
        else:
            print("AZE SMS PANEL // ZERIF DUNYA | LIVE ACTIVITY", flush=True)
        next_draw = 0
        while True:
            try:
                record = output.get(timeout=0.3)
                dashboard.ingest(record)
                if not tty and record[1]=="event":
                    print(Dashboard.event_line(dashboard.events[-1]), flush=True)
            except queue.Empty:
                pass
            if tty and time.monotonic() >= next_draw:
                size = shutil.get_terminal_size((100,30))
                lines = dashboard.screen(max(20,size.columns),max(8,size.lines))
                sys.stdout.write("\033[H" + "\n".join(
                    f"\033[{color}m{line}\033[0m\033[K" for color,line in lines)
                    + "\033[J")
                sys.stdout.flush()
                next_draw=time.monotonic()+0.7
            if all(p.poll() is not None for p in procs) and output.empty():
                # Leave the last state visible so failures remain diagnosable.
                stop.wait(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()
        if tty:
            sys.stdout.write("\033[0m\033[?25h\033[?1049l")
            sys.stdout.flush()
        for p in procs:
            if p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        for p in procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                except OSError:
                    pass
        print("\nMonitor stopped. Services continue running.")


if __name__ == "__main__":
    raise SystemExit(main())
