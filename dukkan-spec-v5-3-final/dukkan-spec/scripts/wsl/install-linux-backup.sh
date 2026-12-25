#!/bin/bash
# Native-Linux production install of the Dukkan backup stack (DEC-184).
#
# Run with sudo on a Linux store host (NOT inside Windows/WSL, where the
# Windows installer + Scheduled Tasks own the schedule):
#   sudo scripts/wsl/install-linux-backup.sh [payload-or-repo-dir]
#
# Installs the backup scripts and bundled age/rclone binaries into
# /opt/dukkan, installs the host agent + daily timers, creates the shared
# control directory with container-writable permissions, and enables the
# units. Idempotent: existing /etc/dukkan-backup/config.env is preserved;
# the Google client id/secret stay in that 0600-style root config area only
# when the operator adds them (never in the repo or Frappe).
set -euo pipefail

SRC="${1:-}"
if [ -z "$SRC" ]; then
	SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
fi
# Support both a flat installer payload dir and the repo checkout layout.
if [ ! -f "$SRC/backup-agent.sh" ] && [ -f "$SRC/scripts/wsl/backup-agent.sh" ]; then
	SRC="$SRC/scripts/wsl"
fi
[ -f "$SRC/backup-agent.sh" ] || { echo "backup-agent.sh not found under: $SRC" >&2; exit 1; }
[ "$(id -u)" = "0" ] || { echo "run with sudo" >&2; exit 1; }

install -d -m 0755 /opt/dukkan /etc/dukkan-backup
install -d -m 2775 /opt/dukkan/backup-control /opt/dukkan/backup-control/requests /opt/dukkan/backup-control/responses
install -d -m 0755 /var/lib/dukkan-backup-agent /var/log/dukkan-backup \
	/srv/dukkan-backups/work /srv/dukkan-backups/daily /srv/dukkan-backups/manifests /srv/dukkan-backups/status

for f in backup-lib.sh backup.sh backup-job.sh cloud-sync.sh restore-test.sh restore-production.sh restore.sh backup-agent.sh; do
	install -m 0755 "$SRC/$f" "/opt/dukkan/$f"
done
for bin in age rclone; do
	if [ -x "$SRC/$bin" ]; then
		install -m 0755 "$SRC/$bin" "/opt/dukkan/$bin"
	fi
done
if [ -f "$SRC/age-recipient" ]; then
	install -m 0644 "$SRC/age-recipient" /etc/dukkan-backup/age-recipient
fi
if [ ! -f /etc/dukkan-backup/config.env ]; then
	cat > /etc/dukkan-backup/config.env <<'EOF'
# Dukkan backup defaults (TASK-E-17). Cloud is per-store opt-in: connect your
# own Google account in Backup Center, then set DUKKAN_CLOUD_ENABLED=1.
# Optional own Google OAuth client (no shared-client expiry surprise):
# DUKKAN_GOOGLE_CLIENT_ID=
# DUKKAN_GOOGLE_CLIENT_SECRET=
DUKKAN_LOCAL_DAILY=14
DUKKAN_LOCAL_WEEKLY=8
DUKKAN_LOCAL_MONTHLY=12
DUKKAN_CLOUD_ENABLED=0
DUKKAN_CLOUD_DAILY=7
DUKKAN_CLOUD_WEEKLY=4
DUKKAN_CLOUD_MONTHLY=3
EOF
	chmod 0644 /etc/dukkan-backup/config.env
fi
# Age private key (restore only) is operator-placed at
# /etc/dukkan-backup/age-private.key (0600); never shipped or generated here.

for unit in dukkan-backup-agent.service dukkan-backup.service dukkan-backup.timer \
	dukkan-cloud-sync.service dukkan-cloud-sync.timer; do
	install -m 0644 "$SRC/$unit" "/etc/systemd/system/$unit"
done

# DEC-185: timers use host-local OnCalendar, so pin the host timezone to
# Africa/Cairo (systemd does not accept a timezone suffix in OnCalendar here).
if command -v timedatectl >/dev/null 2>&1; then
	timedatectl set-timezone Africa/Cairo 2>/dev/null || true
fi
ln -sf /usr/share/zoneinfo/Africa/Cairo /etc/localtime 2>/dev/null || true
printf 'Africa/Cairo\n' > /etc/timezone 2>/dev/null || true

systemctl daemon-reload
systemctl enable --now dukkan-backup-agent.service dukkan-backup.timer dukkan-cloud-sync.timer

echo "Dukkan backup stack installed: agent + daily 02:00 Cairo backup + 02:30 Cairo cloud timers enabled (host timezone Africa/Cairo)."
echo "Check: systemctl status dukkan-backup-agent dukkan-backup.timer dukkan-cloud-sync.timer"
