# Debian self-host (separate branch)

This branch is served from the local backend itself, not GitHub Pages or Render.
The free Cloudflare Quick Tunnel is a temporary development/testing URL, not a
guaranteed production endpoint. Each new tunnel gets a different URL. The
supervisor automatically passes that URL to the bot; old buttons remain stale.
For a permanent address, set WEBAPP_URL to a stable HTTPS origin routed to
127.0.0.1:8080; cloudflared is then not started by this script.

**Do not run two copies with the same Telegram token.** First confirm the
private backup in the current server, export any missing data, and then stop
the Render instance immediately before starting the local bot. Do not delete it.
Copy the existing Render environment values manually into a private local
configuration, excluding Render's automatic variables and its old WEBHOOK_URL,
WEBAPP_URL, PORT and DB_FOLDER. Preserve all backup and group settings. If the
private restore fails, this local branch stops instead of starting workers.

```sh
mkdir -p ~/.config/ivasmss ~/ivasmss-data ~/.config/systemd/user
chmod 700 ~/.config/ivasmss ~/ivasmss-data
cp -n deploy/server.env.example ~/.config/ivasmss/server.env
chmod 600 ~/.config/ivasmss/server.env
nano ~/.config/ivasmss/server.env
# Validate without starting a bot (source only your OWN trusted secret file).
set -a; source ~/.config/ivasmss/server.env; set +a
venv/bin/python deploy/run_self_host.py --check
# AFTER backup verification and stopping Render:
cp deploy/ivasmss.service ~/.config/systemd/user/ivasmss.service
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now ivasmss.service
journalctl --user -u ivasmss.service -f
```

The service uses Telegram polling and binds its web server only to 127.0.0.1.
A real Telegram user must open /start to receive the new URL; existing buttons
from previous Quick Tunnels are invalid. Close your systemd log viewer with
Ctrl+C (this does not stop the service). Stop with systemctl --user stop ivasmss.

## Connectivity troubleshooting

Quick Tunnel uses IPv4 by default to avoid IPv6 connectivity/pre-check
failures seen on some home networks. To use IPv6 or automatic selection, set
CLOUDFLARED_EDGE_IP_VERSION to 6 or auto in the private server.env. The bot
waits until cloudflared reports a registered connection, not merely a URL.
If connectivity still fails, run cloudflared tunnel diag and verify outbound
TCP/UDP port 7844 to both Cloudflare tunnel regions. Do not disable your firewall.

## Quick Tunnel rate limits

If cloudflared reports provisioning status 429, stop the service to avoid
repeated provisioning requests. Wait at least 30 minutes before trying again;
the actual provider cooldown is not guaranteed. The Debian 13 service now
backs off from 5 minutes up to 1 hour on consecutive failures. After updating
the repository, reinstall the service file and reload systemd:

    cp deploy/ivasmss.service ~/.config/systemd/user/
    systemctl --user daemon-reload

Quick Tunnel is for testing and is not a production SLA. For production use a
stable public HTTPS endpoint instead of repeatedly requesting ephemeral URLs.

## Automatic updates on this Debian server

Install once as the normal Debian bot user (no sudo). Fetch without modifying the
running checkout, then run the installer from the fetched Debian branch:

```sh
cd ~/ivasmss
git fetch origin
git show origin/self-host-debian:deploy/install-autoupdate.sh > ~/sms-update.sh
bash ~/sms-update.sh
```

The user systemd timer `ivasmss-autoupdate.timer` checks the
`self-host-debian` branch approximately every five minutes and after reboot
when the user's linger setting is enabled. Keep the production bot changes on
this branch (or review and merge upstream changes into it). Do not automatically
replace it with main, since self-hosting and private backup/restore protections
are specific to this branch.

An update is applied only when its commit is a fast-forward and there are no
local tracked edits. It stages and checks Python source before stopping the
existing bot, checks the supervisor configuration through the existing systemd
EnvironmentFile, and prepares a new Python environment only when requirements
change. It backs up the external `~/ivasmss-data` directory after stopping the
bot gracefully, starts exactly the same user service, and checks
`127.0.0.1:8080/health`. If the new version fails health checks, the old code
and Python environment are restored and the original service is started.
The seven most recent successful pre-update data backups are kept in
`~/.local/state/ivasmss-autoupdate/backups`, accessible only to the Debian user.
A failed revision is skipped until another commit is published. Data is never
automatically overwritten from an old backup, since new transactions could be
lost. The existing `server.env`, systemd service and Cloudflare tunnel are
unchanged, and a manually stopped bot is not restarted by the updater.

Check:

```sh
systemctl --user is-active ivasmss-autoupdate.timer
journalctl --user -u ivasmss-autoupdate.service -n 30 --no-pager
```

Disable future automatic update checks (does not stop the bot):

```sh
systemctl --user disable --now ivasmss-autoupdate.timer
```
