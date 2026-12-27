#!/usr/bin/env python3
"""Local-only HTTPS tunnel supervisor; run just one production bot instance."""
import argparse
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
QUICK_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")
stop = threading.Event()


def configuration():
    env = os.environ.copy()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", env.get("BOT_TOKEN", "")):
        raise ValueError("BOT_TOKEN is missing or invalid")
    if not (env.get("AZE_SMS_API_KEY") or env.get("VOLTX_API_KEY")):
        raise ValueError("AZE_SMS_API_KEY is missing")
    if not env.get("NUMBER_ARCHIVE_GITHUB_REPO") or not env.get("NUMBER_ARCHIVE_GITHUB_TOKEN"):
        raise ValueError("Private backup repository and token are required for migration")
    path = Path(env.get("DB_FOLDER") or "/missing").expanduser()
    if not env.get("DB_FOLDER") or not path.is_absolute() or not path.is_dir():
        raise ValueError("DB_FOLDER must be an existing absolute persistent directory")
    if not os.access(path, os.W_OK):
        raise ValueError("DB_FOLDER is not writable")
    port = int(env.get("PORT", "8080"))
    if not 1024 <= port <= 65535:
        raise ValueError("PORT must be between 1024 and 65535")
    env["PORT"] = str(port)
    # IPv4 avoids false/real IPv6 connectivity failures on some home networks.
    edge_ip_version = env.get("CLOUDFLARED_EDGE_IP_VERSION", "4").strip() or "4"
    if edge_ip_version not in ("4", "6", "auto"):
        raise ValueError("CLOUDFLARED_EDGE_IP_VERSION must be 4, 6 or auto")
    env["CLOUDFLARED_EDGE_IP_VERSION"] = edge_ip_version
    env["BIND_HOST"] = "127.0.0.1"
    env["REQUIRE_BACKUP_RESTORE"] = "1"
    # Polling does not require Telegram's webhook to follow each tunnel URL.
    env.pop("WEBHOOK_URL", None)
    env.pop("RENDER_EXTERNAL_URL", None)
    url = env.get("WEBAPP_URL", "").strip()
    if url:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            raise ValueError("WEBAPP_URL must be a public HTTPS origin (or leave it empty for Quick Tunnel)")
        if parsed.hostname.endswith(".trycloudflare.com"):
            raise ValueError("Leave WEBAPP_URL empty: Quick Tunnel URL changes automatically")
    if not url and not shutil.which("cloudflared"):
        raise ValueError("Install cloudflared before using Quick Tunnel")
    return env, url


def read_tunnel(process, urls, registered):
    assert process.stdout is not None
    for line in process.stdout:
        match = QUICK_URL.search(line)
        if match:
            urls.put(match.group(0))
        if "Registered tunnel connection" in line:
            registered.set()
        # Do not print private environment settings or credentials.
        print("[cloudflared] " + line.rstrip(), flush=True)


def finish(process, sig=signal.SIGTERM, timeout=25):
    if process is None or process.poll() is not None:
        return
    process.send_signal(sig)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run(env, url):
    tunnel = bot = None
    try:
        if not url:
            # Give the tunnel only non-secret process environment.
            safe_env = {k: v for k, v in env.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ")}
            tunnel = subprocess.Popen(
                ["cloudflared", "tunnel", "--edge-ip-version", env["CLOUDFLARED_EDGE_IP_VERSION"],
                 "--url", "http://127.0.0.1:" + env["PORT"]],
                env=safe_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", bufsize=1)
            urls = queue.Queue()
            registered = threading.Event()
            threading.Thread(target=read_tunnel, args=(tunnel, urls, registered), daemon=True).start()
            deadline = time.monotonic() + 120
            while not stop.is_set() and tunnel.poll() is None and time.monotonic() < deadline:
                if not url:
                    try:
                        url = urls.get(timeout=1)
                    except queue.Empty:
                        continue
                if registered.wait(timeout=1):
                    break
            if stop.is_set():
                return 0
            if not url or not registered.is_set() or tunnel.poll() is not None:
                print("[self-host] HTTPS tunnel unavailable (no registered connection)", flush=True)
                return 1
        if stop.is_set():
            return 0
        env["WEBAPP_URL"] = url.rstrip("/") + "/"
        print("[self-host] Mini App URL: " + env["WEBAPP_URL"], flush=True)
        bot = subprocess.Popen([sys.executable, "-u", "main.py"], cwd=ROOT, env=env)
        while not stop.wait(1):
            if bot.poll() is not None or (tunnel is not None and tunnel.poll() is not None):
                print("[self-host] Process ended; restarting through systemd", flush=True)
                return 1
        return 0
    finally:
        # SIGINT triggers asyncio's cleanup and backup flush before exiting.
        finish(bot, signal.SIGINT, timeout=30)
        finish(tunnel, timeout=5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Validate config without starting the bot")
    args = parser.parse_args()
    try:
        env, url = configuration()
    except (ValueError, OSError) as exc:
        print("[self-host] " + str(exc), file=sys.stderr)
        return 1
    if args.check:
        print("[self-host] Local configuration OK; bot has not been started.")
        return 0
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return run(env, url)


if __name__ == "__main__":
    sys.exit(main())
