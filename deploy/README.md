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
