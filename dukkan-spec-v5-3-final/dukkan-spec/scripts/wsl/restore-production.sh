#!/bin/bash
# Production restore (DEC-184): safety backup FIRST, then restore the chosen
# encrypted archive into the production site.
#
# Usage: restore-production.sh <archive.tar.age> <age-private-key>
# The private key is read from the operator's host file only; it never enters
# the repo, the container image, a log, or the Backup Center. This script is
# invoked by the host backup agent only after the GUI typed-confirmation and
# System Manager checks. It stops the app services while restoring and
# restarts the stack afterwards (also on failure, best effort).
set -uo pipefail

ARCHIVE="${1:?usage: restore-production.sh <archive.tar.age> <age-private-key>}"
PRIVATE_KEY="${2:?usage: restore-production.sh <archive.tar.age> <age-private-key>}"

SITE="${DUKKAN_SITE:-dukkan.local}"
BACKUP_TZ="${DUKKAN_BACKUP_TZ:-Africa/Cairo}"
COMPOSE_DIR="${DUKKAN_COMPOSE_DIR:-/opt/dukkan}"
COMPOSE_FILE="${DUKKAN_COMPOSE_FILE:-$COMPOSE_DIR/store.prod.yml}"
ENV_FILE="${DUKKAN_ENV_FILE:-$COMPOSE_DIR/.env}"
BACKUP_JOB_SCRIPT="${DUKKAN_BACKUP_JOB_SCRIPT:-/opt/dukkan/backup-job.sh}"
START_SCRIPT="${DUKKAN_START_SCRIPT:-/opt/dukkan/start.sh}"
AGE_BIN="${AGE_BIN:-age}"
LOG_FILE="${DUKKAN_BACKUP_LOG:-/var/log/dukkan-backup/backup.log}"

log() {
	local msg="[$(TZ="$BACKUP_TZ" date '+%Y-%m-%d %H:%M:%S %Z')] restore-production: $*"
	printf '%s\n' "$msg"
	if [ -d "$(dirname "$LOG_FILE")" ]; then
		printf '%s\n' "$msg" >>"$LOG_FILE" 2>/dev/null || true
	fi
}
die() {
	log "ERROR: $*"
	exit 1
}

compose() {
	docker compose --project-directory "$COMPOSE_DIR" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

[ -s "$ARCHIVE" ] || die "archive not found or empty: $ARCHIVE"
[ -s "$PRIVATE_KEY" ] || die "age private key file not found: $PRIVATE_KEY"
ARCHIVE_NAME="$(basename "$ARCHIVE")"
[[ "$ARCHIVE_NAME" =~ ^dukkan-backup-[0-9]{8}T[0-9]{6}Z\.tar\.age$ ]] || die "invalid archive name: $ARCHIVE_NAME"
command -v "$AGE_BIN" >/dev/null 2>&1 || die "age binary not found (AGE_BIN=$AGE_BIN)"

# 1. Safety backup of the current live site BEFORE anything is touched.
#    Refuse to restore when no safety backup can be taken.
[ -x "$BACKUP_JOB_SCRIPT" ] || die "safety backup script is not available: $BACKUP_JOB_SCRIPT"
log "taking safety backup before production restore"
"$BACKUP_JOB_SCRIPT" || die "safety backup failed; production restore aborted"

STAGING="$(mktemp -d)"
cleanup() {
	rm -rf "$STAGING"
}
trap cleanup EXIT

log "decrypting $ARCHIVE_NAME"
"$AGE_BIN" -d -i "$PRIVATE_KEY" "$ARCHIVE" | tar -x -C "$STAGING" || die "age decryption failed (wrong key or corrupt archive)"
ls "$STAGING"/*-database.sql.gz >/dev/null 2>&1 || die "archive does not contain the bench backup set"

# 2. Stop writers, restore into production, restart (restart even on failure).
log "stopping app services for production restore"
compose stop backend scheduler queue-long queue-short frontend websocket >/dev/null 2>&1 || true

restart_stack() {
	if [ -x "$START_SCRIPT" ]; then
		"$START_SCRIPT" >/dev/null 2>&1 || compose up -d >/dev/null 2>&1 || true
	else
		compose up -d >/dev/null 2>&1 || true
	fi
}

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RESTORE_SCRIPT="${DUKKAN_RESTORE_SCRIPT:-$HERE/restore.sh}"
[ -x "$RESTORE_SCRIPT" ] || { restart_stack; die "restore script is not available: $RESTORE_SCRIPT"; }

if ! "$RESTORE_SCRIPT" "$STAGING"; then
	restart_stack
	die "production restore failed; stack restarted best effort"
fi

restart_stack

# 3. Verify the restored site answers.
BACKEND_ID="$(compose ps -q backend 2>/dev/null || true)"
[ -n "$BACKEND_ID" ] || die "backend not running after restore"
docker exec "$BACKEND_ID" bash -lc "cd /home/frappe/frappe-bench && bench --site '$SITE' version" >/dev/null 2>&1 \
	|| die "restored site does not report versions"

log "PASS: production site $SITE restored from $ARCHIVE_NAME"
printf 'PASS: production site restored from %s\n' "$ARCHIVE_NAME"
