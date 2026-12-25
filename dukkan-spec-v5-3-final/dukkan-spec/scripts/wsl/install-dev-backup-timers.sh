#!/bin/bash
# Dev-host install of the Dukkan backup agent + daily timers (DEC-184).
#
# No sudo: installs systemd *user* units pointing at this checkout and the
# repo compose stack (infra/compose), so the Backup Center GUI on the dev
# host gets a live agent and a daily 02:00 local backup without touching
# /opt or /etc. Idempotent: units are rewritten and re-enabled.
#
#   scripts/wsl/install-dev-backup-timers.sh
#   systemctl --user start dukkan-backup.service   # manual proof run
#   journalctl --user -u dukkan-backup-agent -f    # agent log
set -euo pipefail

# Timers use host-local OnCalendar; warn early when the dev host is not on
# store time (the Docker/app containers are pinned separately).
if command -v timedatectl >/dev/null 2>&1; then
	host_tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
	if [ -n "$host_tz" ] && [ "$host_tz" != "Africa/Cairo" ]; then
		echo "WARNING: host timezone is $host_tz; timers still use OnCalendar host local time. Run: sudo timedatectl set-timezone Africa/Cairo" >&2
	fi
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PAYLOAD="$REPO/dist/installer/payload"
COMPOSE_DIR="$REPO/infra/compose"
BACKUPS_ROOT="${DUKKAN_DEV_BACKUP_ROOT:-$REPO/local-backups}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

[ -f "$COMPOSE_DIR/store.prod.yml" ] || { echo "compose file not found: $COMPOSE_DIR/store.prod.yml" >&2; exit 1; }
[ -f "$COMPOSE_DIR/.env" ] || { echo "dev env not found: $COMPOSE_DIR/.env" >&2; exit 1; }
[ -x "$PAYLOAD/age" ] || { echo "bundled age binary missing: $PAYLOAD/age (rebuild the installer payload)" >&2; exit 1; }
[ -x "$PAYLOAD/rclone" ] || { echo "bundled rclone binary missing: $PAYLOAD/rclone" >&2; exit 1; }

mkdir -p "$UNIT_DIR" "$BACKUPS_ROOT/work" "$BACKUPS_ROOT/daily" \
	"$BACKUPS_ROOT/manifests" "$BACKUPS_ROOT/status" "$COMPOSE_DIR/backup-control/requests" \
	"$COMPOSE_DIR/backup-control/responses" "$REPO/backup-control/state"
chmod 2775 "$COMPOSE_DIR/backup-control" "$COMPOSE_DIR/backup-control/requests" \
	"$COMPOSE_DIR/backup-control/responses" 2>/dev/null || true

# Dev age recipient (public only) + config.env for the agent/cloud scripts.
if [ ! -f "$BACKUPS_ROOT/age-recipient" ]; then
	cp "$PAYLOAD/age-recipient" "$BACKUPS_ROOT/age-recipient"
fi
if [ ! -f "$BACKUPS_ROOT/config.env" ]; then
	cat > "$BACKUPS_ROOT/config.env" <<'EOF'
DUKKAN_LOCAL_DAILY=14
DUKKAN_LOCAL_WEEKLY=8
DUKKAN_LOCAL_MONTHLY=12
DUKKAN_CLOUD_ENABLED=0
DUKKAN_CLOUD_DAILY=7
DUKKAN_CLOUD_WEEKLY=4
DUKKAN_CLOUD_MONTHLY=3
DUKKAN_CLOUD_REMOTE=gdrive
DUKKAN_CLOUD_FOLDER=DukkanStore-Backups
EOF
fi
# Dev age private key for restore tests lives ONLY on this host (operator
# places it); the installer never creates or copies one.

COMMON_ENV="Environment=DUKKAN_COMPOSE_DIR=$COMPOSE_DIR
Environment=DUKKAN_COMPOSE_FILE=$COMPOSE_DIR/store.prod.yml
Environment=DUKKAN_ENV_FILE=$COMPOSE_DIR/.env
Environment=DUKKAN_BACKUP_ROOT=$BACKUPS_ROOT
Environment=DUKKAN_AGE_RECIPIENT_FILE=$BACKUPS_ROOT/age-recipient
Environment=AGE_BIN=$PAYLOAD/age
Environment=RCLONE_BIN=$PAYLOAD/rclone
Environment=DUKKAN_BACKUP_CONFIG_ENV=$BACKUPS_ROOT/config.env
Environment=DUKKAN_BACKUP_LOG=$BACKUPS_ROOT/backup.log
Environment=DUKKAN_SKIP_START=1
Environment=TZ=Africa/Cairo"

cat > "$UNIT_DIR/dukkan-backup-agent.service" <<EOF
[Unit]
Description=Dukkan Backup Agent (dev user unit)
After=default.target

[Service]
Type=simple
ExecStart=$REPO/scripts/wsl/backup-agent.sh
$COMMON_ENV
Environment=DUKKAN_BACKUP_CONTROL_DIR=$COMPOSE_DIR/backup-control
Environment=DUKKAN_BACKUP_AGENT_STATE=$REPO/backup-control/state
Environment=DUKKAN_RCLONE_CONFIG=$BACKUPS_ROOT/rclone.conf
Environment=DUKKAN_CLOUD_SYNC_SCRIPT=$REPO/scripts/wsl/cloud-sync.sh
Environment=DUKKAN_BACKUP_JOB_SCRIPT=$REPO/scripts/wsl/backup-job.sh
Environment=DUKKAN_RESTORE_TEST_SCRIPT=$REPO/scripts/wsl/restore-test.sh
Environment=DUKKAN_RESTORE_PRODUCTION_SCRIPT=$REPO/scripts/wsl/restore-production.sh
Environment=DUKKAN_AGE_PRIVATE_KEY_FILE=$BACKUPS_ROOT/age-private.key
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

cat > "$UNIT_DIR/dukkan-backup.service" <<EOF
[Unit]
Description=Dukkan nightly encrypted local backup (dev)

[Service]
Type=oneshot
ExecStart=$REPO/scripts/wsl/backup-job.sh
$COMMON_ENV
Environment=DUKKAN_BACKUP_SCRIPT=$REPO/scripts/wsl/backup.sh
EOF

cat > "$UNIT_DIR/dukkan-backup.timer" <<'EOF'
[Unit]
Description=Daily Dukkan local backup (dev, 02:00 Africa/Cairo)

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true
Unit=dukkan-backup.service

[Install]
WantedBy=timers.target
EOF

cat > "$UNIT_DIR/dukkan-cloud-sync.service" <<EOF
[Unit]
Description=Dukkan Google Drive cloud sync (dev, opt-in)

[Service]
Type=oneshot
ExecStart=$REPO/scripts/wsl/cloud-sync.sh
$COMMON_ENV
EOF

cat > "$UNIT_DIR/dukkan-cloud-sync.timer" <<'EOF'
[Unit]
Description=Daily Dukkan cloud sync (dev, 02:30 local)

[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true
Unit=dukkan-cloud-sync.service

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now dukkan-backup-agent.service dukkan-backup.timer dukkan-cloud-sync.timer
# Keep usermanager units alive after logout on dev hosts where supported.
loginctl enable-linger "$USER" >/dev/null 2>&1 || true

echo "Dev backup agent + daily timers installed (user units)."
echo "Proof run: systemctl --user start dukkan-backup.service"
echo "Status:    systemctl --user status dukkan-backup-agent dukkan-backup.timer dukkan-cloud-sync.timer"
