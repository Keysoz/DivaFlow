#!/bin/bash
# Scheduled entry point for the nightly Dukkan backup (TASK-E-17 Phase 2).
#
# Invoked by the Windows Scheduled Task "Dukkan Backup" (daily 02:00
# Africa/Cairo, StartWhenAvailable) via:
#   wsl.exe -d dukkan -u root -- /opt/dukkan/backup-job.sh
# Ensures the stack is up, then delegates to backup.sh (age-encrypted backup,
# manifest, GFS retention). Exit codes: 0 ok, 3 stack/age unavailable,
# otherwise the backup.sh exit code. Failures are never reported as success.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
START_SCRIPT="${DUKKAN_START_SCRIPT:-/opt/dukkan/start.sh}"
BACKUP_SCRIPT="${DUKKAN_BACKUP_SCRIPT:-$HERE/backup.sh}"
LOG_FILE="${DUKKAN_BACKUP_LOG:-/var/log/dukkan-backup/backup.log}"

log() {
	local msg="[$(TZ="${DUKKAN_BACKUP_TZ:-Africa/Cairo}" date '+%Y-%m-%d %H:%M:%S %Z')] backup-job: $*"
	printf '%s\n' "$msg"
	if [ -d "$(dirname "$LOG_FILE")" ]; then
		printf '%s\n' "$msg" >>"$LOG_FILE" 2>/dev/null || true
	fi
}

if [ -x "$START_SCRIPT" ]; then
	log "ensuring the Dukkan stack is running"
	"$START_SCRIPT" >/dev/null 2>>"$LOG_FILE" || {
		log "ERROR: start.sh failed; stack may be down"
		exit 3
	}
fi

if ! command -v age >/dev/null 2>&1 && [ ! -x /opt/dukkan/age ] && [ -z "${AGE_BIN:-}" ]; then
	log "ERROR: age binary not available (install the current Dukkan image or payload age binary)"
	exit 3
fi

[ -x "$BACKUP_SCRIPT" ] || {
	log "ERROR: backup.sh not found at $BACKUP_SCRIPT"
	exit 3
}

log "starting nightly backup"
"$BACKUP_SCRIPT"
code=$?
if [ "$code" -ne 0 ]; then
	log "ERROR: backup.sh failed with exit $code"
	exit "$code"
fi
log "nightly backup finished"
exit 0
