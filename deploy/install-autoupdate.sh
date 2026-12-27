#!/usr/bin/env bash
# Automatic updates for the installed single-instance Debian Telegram bot.
# Run as the normal bot user, never use sudo.
set -euo pipefail
umask 077
if [[ $EUID == 0 ]]; then echo 'Run as the normal Debian user, without sudo.'; exit 1; fi
REPO="$HOME/ivasmss"
CONF="$HOME/.config/ivasmss/server.env"
UNITDIR="$HOME/.config/systemd/user"
STATE="$HOME/.local/state/ivasmss-autoupdate"
BIN="$HOME/.local/bin"
[[ -d "$REPO/.git" && -x "$REPO/venv/bin/python" && -r "$CONF" && -f "$UNITDIR/ivasmss.service" ]] || {
    echo 'The existing Debian ivasmss installation is missing.'; exit 1;
}
[[ $(git -C "$REPO" branch --show-current) == self-host-debian ]] || {
    echo 'Expected the existing self-host-debian checkout.'; exit 1;
}
for cmd in git python3 curl flock tar systemctl systemd-run; do
    command -v "$cmd" >/dev/null || { echo "Missing command: $cmd"; exit 1; }
done
mkdir -p "$BIN" "$STATE/backups" "$STATE/venvs" "$UNITDIR"
chmod 700 "$STATE" "$STATE/backups" "$STATE/venvs"
# Install the updater outside the checkout once. It never runs GitHub's
# installer as root, and never changes the separate server.env configuration.
tmp=$(mktemp "$BIN/.ivasmss-autoupdate.XXXXXXXX")
cat > "$tmp" <<'UPDATER'
#!/usr/bin/env bash
set -euo pipefail
umask 077
REPO="$HOME/ivasmss"
CONF="$HOME/.config/ivasmss/server.env"
STATE="$HOME/.local/state/ivasmss-autoupdate"
BRANCH=self-host-debian
SERVICE=ivasmss.service
PORT=8080
[[ -d "$REPO/.git" && -r "$CONF" && -x "$REPO/venv/bin/python" ]] || { echo 'Existing bot installation not found.'; exit 1; }
exec 9>"$STATE/update.lock"
flock -n 9 || { echo 'An update is already running.'; exit 0; }
[[ $(git -C "$REPO" branch --show-current) == "$BRANCH" ]] || { echo 'Wrong checkout; no update.'; exit 1; }
if ! git -C "$REPO" diff --quiet || ! git -C "$REPO" diff --cached --quiet; then
    echo 'Local tracked files have changes. No automatic update; preserve those changes first.'; exit 1
fi
# Fetch only the Debian branch. Non-fast-forward changes require manual review.
export GIT_TERMINAL_PROMPT=0
git -C "$REPO" -c core.hooksPath=/dev/null fetch --quiet --no-tags origin "refs/heads/$BRANCH:refs/remotes/origin/$BRANCH"
old=$(git -C "$REPO" rev-parse HEAD)
target=$(git -C "$REPO" rev-parse "refs/remotes/origin/$BRANCH")
if [[ "$old" == "$target" ]]; then echo "Already current: ${old:0:12}"; exit 0; fi
if [[ -f "$STATE/failed-revision" ]] && [[ $(cat "$STATE/failed-revision") == "$target" ]]; then
    echo "Skipped previously rejected release ${target:0:12}; waiting for a new revision."; exit 0
fi
git -C "$REPO" merge-base --is-ancestor "$old" "$target" || {
    echo 'The old checkout is not an ancestor of the new branch. Manual review required.'; exit 1;
}
# Do not restart the bot if only the updater instructions changed.
if git -C "$REPO" diff --quiet "$old" "$target" -- . ':(exclude)deploy/install-autoupdate.sh' ':(exclude)deploy/README.md'; then
    git -C "$REPO" -c core.hooksPath=/dev/null merge --ff-only "$target"
    echo 'Updater documentation changed; the bot was not restarted.'
    exit 0
fi
if ! systemctl --user is-active --quiet "$SERVICE"; then
    echo 'Bot is not active; leaving it stopped and retrying on a later check.'; exit 0
fi

stage=$(mktemp -d "$STATE/stage-XXXXXXXX")
candidate=
old_venv=
restarted=0
stopped=0
committed=0
new_venv_link=0
backup_tmp=
cleanup() {
    rc=$?
    trap - EXIT
    # If anything fails after stopping the bot, put the previous code and
    # environment back and restart only the previously-running instance.
    if [[ $stopped == 1 && $committed == 0 ]]; then
        if [[ $restarted == 1 ]]; then
            if ! systemctl --user stop "$SERVICE"; then
                echo 'Could not stop the updated service; preserving rollback files for manual recovery.'
                exit 1
            fi
        fi
        if [[ $(git -C "$REPO" rev-parse HEAD) != "$old" ]]; then
            if ! git -C "$REPO" -c core.hooksPath=/dev/null reset --keep "$old"; then
                echo "Rollback could not safely restore Git revision $old; manual review required."
                exit 1
            fi
        fi
        if [[ $new_venv_link == 1 ]]; then
            [[ -L "$REPO/venv" ]] && rm -- "$REPO/venv"
        fi
        if [[ -n "$old_venv" && ( -e "$old_venv" || -L "$old_venv" ) ]]; then
            if ! mv -- "$old_venv" "$REPO/venv"; then
                echo "Previous Python environment is preserved at $old_venv; manual recovery needed."
                exit 1
            fi
        fi
        echo 'Previous bot code restored; restarting the original service.'
        systemctl --user reset-failed "$SERVICE" || true
        systemctl --user start "$SERVICE" || echo 'Old service could not start; inspect its journal.'
    fi
    if [[ $committed == 0 && -n "$candidate" ]]; then rm -rf -- "$candidate"; fi
    if [[ -n "$backup_tmp" ]]; then rm -f -- "$backup_tmp"; fi
    rm -rf -- "$stage"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir "$stage/src"
# Syntax validation in a private staging directory, without starting Telegram.
git -C "$REPO" archive "$target" | tar -xf - -C "$stage/src"
[[ -f "$stage/src/main.py" && -f "$stage/src/deploy/run_self_host.py" && -f "$stage/src/requirements.txt" ]] || {
    echo 'A required bot file is absent; refusing upgrade.'; exit 1;
}
# Preserve the existing environment on ordinary code updates. When dependency
# specifications change, prepare a new permanent venv before stopping the bot.
candidate_python="$REPO/venv/bin/python"
if ! git -C "$REPO" diff --quiet "$old" "$target" -- requirements.txt; then
    candidate=$(mktemp -d "$STATE/venvs/venv-XXXXXXXX")
    python3 -m venv "$candidate"
    (cd "$stage/src" && "$candidate/bin/python" -m pip --disable-pip-version-check install --no-input -r requirements.txt)
    candidate_python="$candidate/bin/python"
fi
if ! "$candidate_python" -m compileall -q "$stage/src"; then
    echo 'Python syntax check failed; existing bot untouched.'
    printf '%s\n' "$target" > "$STATE/failed-revision"; exit 1
fi
"$candidate_python" -c 'import telegram, httpx, aiohttp'

# Let systemd interpret the existing EnvironmentFile, not the shell. No
# credentials are printed or passed to Git/pip/compiler. Only the persistent
# directory and local HTTP port are returned.
settings=$(systemd-run --user --wait --collect --pipe --quiet --property="EnvironmentFile=$CONF" \
    /usr/bin/python3 -c 'import os; from pathlib import Path; print(Path(os.environ["DB_FOLDER"]).resolve()); print(int(os.environ.get("PORT","8080")))')
mapfile -t values <<<"$settings"
data="${values[0]:-}"
PORT="${values[1]:-}"
# This deployment was installed with an external ivasmss-data folder. Do not
# back up an arbitrary path (e.g. a home directory) if configuration changes.
[[ "$data" == "$(realpath "$HOME/ivasmss-data")" && -d "$data" && "$PORT" =~ ^[0-9]+$ && "$PORT" == 8080 ]] || {
    echo 'Unexpected external data directory or local port. No automatic update; review server.env.'; exit 1;
}
if ! systemd-run --user --wait --collect --pipe --quiet --property="EnvironmentFile=$CONF" \
    --property="WorkingDirectory=$stage/src" "$candidate_python" "$stage/src/deploy/run_self_host.py" --check; then
    echo 'New supervisor configuration check failed; existing bot untouched.'
    printf '%s\n' "$target" > "$STATE/failed-revision"; exit 1
fi

# Stop only the existing systemd instance, allowing the supervisor to flush
# private backup/JSON/SQLite data. Never start a second polling bot.
if ! systemctl --user is-active --quiet "$SERVICE"; then
    echo 'Bot stopped while preparing update; leaving it stopped.'; exit 0
fi
echo "Preparing bot update ${old:0:12} -> ${target:0:12}."
stopped=1
systemctl --user stop "$SERVICE"
# Backup the whole persistent folder while the bot is stopped, including any
# SQLite WAL files. Store only in a private local directory, not GitHub.
backup="$STATE/backups/pre-$(date -u +%Y%m%dT%H%M%SZ)-${target:0:12}.tar.gz"
backup_tmp=$(mktemp "$STATE/backups/.backup-XXXXXXXX")
tar --one-file-system -czf "$backup_tmp" -C "$(dirname "$data")" "$(basename "$data")"
tar -tzf "$backup_tmp" >/dev/null
mv -- "$backup_tmp" "$backup"
backup_tmp=
# No source changes are made outside the tracked checkout.
git -C "$REPO" -c core.hooksPath=/dev/null merge --ff-only "$target"
if [[ -n "$candidate" ]]; then
    # Keep the old venv intact until the new service is healthy. The new
    # environment remains at its original path so its shebangs stay valid.
    old_venv="$STATE/previous-venv-$(date -u +%Y%m%dT%H%M%SZ)-${old:0:12}"
    mv -- "$REPO/venv" "$old_venv"
    ln -s -- "$candidate" "$REPO/venv"
    new_venv_link=1
fi
systemctl --user reset-failed "$SERVICE" || true
restarted=1
systemctl --user start "$SERVICE"
# A valid local health response checks that the startup restore completed.
# Avoid probing Telegram APIs or starting another process with the same token.
healthy=0
for ((i=0; i<36; i++)); do
    if systemctl --user is-active --quiet "$SERVICE" &&
        curl --noproxy '*' -fsS --max-time 4 "http://127.0.0.1:$PORT/health" 2>/dev/null |
        /usr/bin/python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("ok") is True and d.get("telegram_mode")=="polling" and d.get("provider_configured") is True else 1)' 2>/dev/null; then
        healthy=1
        break
    fi
    sleep 5
done
if [[ $healthy != 1 ]]; then
    echo 'New bot did not pass the local health check. Rolling back the code and Python environment.'
    printf '%s\n' "$target" > "$STATE/failed-revision"
    exit 1
fi
committed=1
rm -f "$STATE/failed-revision"
shopt -s nullglob
backups=("$STATE"/backups/pre-*.tar.gz)
while (( ${#backups[@]} > 7 )); do
    rm -f -- "${backups[0]}"
    backups=("${backups[@]:1}")
done
echo "Successfully updated AZE SMS PANEL to ${target:0:12}; backup saved."
UPDATER
bash -n "$tmp"
chmod 0755 "$tmp"
mv -f -- "$tmp" "$BIN/ivasmss-autoupdate"

cat > "$UNITDIR/ivasmss-autoupdate.service" <<'UNIT'
[Unit]
Description=Update AZE SMS PANEL Debian branch

[Service]
Type=oneshot
ExecStart=%h/.local/bin/ivasmss-autoupdate
TimeoutStartSec=20min
Nice=10
UMask=0077
UNIT

cat > "$UNITDIR/ivasmss-autoupdate.timer" <<'UNIT'
[Unit]
Description=Check AZE SMS PANEL GitHub updates every five minutes

[Timer]
OnBootSec=3min
OnUnitInactiveSec=5min
AccuracySec=15s
Unit=ivasmss-autoupdate.service

[Install]
WantedBy=timers.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now ivasmss-autoupdate.timer
systemctl --user start --no-block ivasmss-autoupdate.service
systemctl --user is-enabled ivasmss-autoupdate.timer
systemctl --user is-active ivasmss-autoupdate.timer
echo 'Automatic updater enabled for self-host-debian (no sudo needed).'
echo 'Check log: journalctl --user -u ivasmss-autoupdate.service -n 30 --no-pager'
