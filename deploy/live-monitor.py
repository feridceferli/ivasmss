#!/usr/bin/env python3
"""Read-only, local terminal feed for Zərif Dünya and AZE SMS PANEL."""
import datetime as dt
import os
import queue
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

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
    "LOGOUT_REQUEST", "SERVICE_REQUEST",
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


def reader(proc, parser, name, output):
    try:
        for line in proc.stdout:
            event = parser(line)
            if event:
                # Keep memory bounded on this 2 GB server.
                try:
                    output.put_nowait(event)
                except queue.Full:
                    pass
    finally:
        try:
            output.put_nowait(("SYSTEM", f"{name}_DISCONNECTED", "-", "-"))
        except queue.Full:
            pass


def main():
    if os.geteuid() == 0:
        print("Run as the normal Debian user, not with sudo.")
        return 1
    # Only the Apache log-reading child needs elevation. Use the terminal's
    # existing sudo timestamp from sudo -v; do not elevate the bot monitor.
    shop_command = ["tail", "-n", "0", "-F", ACCESS_LOG]
    if not os.access(ACCESS_LOG, os.R_OK):
        print("Checking Apache log access (sudo may ask for your password).")
        if subprocess.call(["sudo", "-v"]) != 0:
            return 1
        shop_command = ["sudo", "-n", *shop_command]
    commands = [
        (shop_command, parse_shop, "SHOP"),
        (["journalctl", "--user", "-u", "ivasmss.service", "-f", "-n", "0", "-o", "cat", "--no-pager"], parse_bot, "BOT"),
    ]
    output = queue.Queue(maxsize=500)
    procs = []
    tty = sys.stdout.isatty()
    reset = "\033[0m" if tty else ""
    color = lambda n: f"\033[{n}m" if tty else ""
    colors = {"SHOP": 35, "BOT": 32, "MINIAPP": 36, "NUMBER": 93, "SYSTEM": 33}
    try:
        for command, parser, name in commands:
            p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, errors="replace", bufsize=1)
            procs.append(p)
            threading.Thread(target=reader, args=(p, parser, name, output), daemon=True).start()
        if tty:
            print("\033[2J\033[H", end="")
        print(color(92) + "============================================================" + reset)
        print(color(92) + "  AZE SMS PANEL  //  ZERIF DUNYA  ::  LIVE ACTIVITY" + reset)
        print(color(90) + "  LIVE EVENTS  |  MASKED NUMBERS  |  CTRL+C TO EXIT" + reset)
        print(color(92) + "============================================================" + reset)
        print(color(90) + "[SYSTEM] Monitoring... waiting for activity." + reset, flush=True)
        sequence = 0
        while True:
            try:
                source, event, method, status = output.get(timeout=1)
            except queue.Empty:
                if all(p.poll() is not None for p in procs):
                    return 1
                continue
            sequence += 1
            stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=4))).strftime("%H:%M:%S")
            detail = f" {method}" if method != "-" else ""
            result = ""
            if source == "NUMBER":
                result = color(32) + " [OK]" + reset
            if status != "-":
                result = "  HTTP " + status
                result += " [OK]" if int(status) < 400 else " [ERROR]"
                result = color(32 if int(status) < 400 else 31) + result + reset
            print(f"{color(90)}[{stamp}] 0x{sequence:06X}{reset} "
                  f"{color(colors[source])}[{source:^7}]{reset} {event:<23}{detail}{result}",
                  flush=True)
    except KeyboardInterrupt:
        print("\nMonitor stopped. Services continue running.")
        return 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    raise SystemExit(main())
