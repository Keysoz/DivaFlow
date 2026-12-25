#!/bin/bash
# Dukkan encrypted backup (TASK-E-17 Phase 1, DEC-177).
#
# Runs a native bench backup inside the backend container, packages the four
# bench files (database dump, public files, private files and
# site_config_backup.json) with recovery metadata, encrypts the tar with age
# (public recipient only — the private key never lives on this machine),
# verifies size + SHA-256, renames atomically into daily/, and only then
# writes the JSON manifest. Local GFS retention runs last and never deletes
# the newest verified archive.
#
# Production (inside the dukkan WSL distro) defaults to /opt/dukkan; on the dev
# host pass DUKKAN_COMPOSE_DIR/DUKKAN_COMPOSE_FILE/DUKKAN_ENV_FILE and
# DUKKAN_BACKUP_ROOT/DUKKAN_AGE_RECIPIENT_FILE explicitly.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

# Explicit env config wins (dev installs); production default is /etc/...
CONFIG_ENV="${DUKKAN_BACKUP_CONFIG_ENV:-/etc/dukkan-backup/config.env}"
if [ -f "$CONFIG_ENV" ]; then
	# shellcheck disable=SC1091
	source "$CONFIG_ENV"
fi

SITE="${DUKKAN_SITE:-dukkan.local}"
BACKUP_TZ="${DUKKAN_BACKUP_TZ:-Africa/Cairo}"
BACKUP_ROOT="${DUKKAN_BACKUP_ROOT:-/srv/dukkan-backups}"
RECIPIENT_FILE="${DUKKAN_AGE_RECIPIENT_FILE:-/etc/dukkan-backup/age-recipient}"
COMPOSE_DIR="${DUKKAN_COMPOSE_DIR:-/opt/dukkan}"
COMPOSE_FILE="${DUKKAN_COMPOSE_FILE:-$COMPOSE_DIR/store.prod.yml}"
ENV_FILE="${DUKKAN_ENV_FILE:-$COMPOSE_DIR/.env}"
LOCAL_DAILY="${DUKKAN_LOCAL_DAILY:-14}"
LOCAL_WEEKLY="${DUKKAN_LOCAL_WEEKLY:-8}"
LOCAL_MONTHLY="${DUKKAN_LOCAL_MONTHLY:-12}"
MIN_FREE_KB="${DUKKAN_MIN_FREE_KB:-1048576}"
AGE_BIN="${AGE_BIN:-}"
if [ -z "$AGE_BIN" ]; then
	if command -v age >/dev/null 2>&1; then
		AGE_BIN="age"
	elif [ -x /opt/dukkan/age ]; then
		AGE_BIN="/opt/dukkan/age"
	else
		AGE_BIN="age"
	fi
fi
LOG_FILE="${DUKKAN_BACKUP_LOG:-/var/log/dukkan-backup/backup.log}"

log() {
	local msg="[$(TZ="$BACKUP_TZ" date '+%Y-%m-%d %H:%M:%S %Z')] $*"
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

command -v flock >/dev/null 2>&1 || die "flock is required"
command -v "$AGE_BIN" >/dev/null 2>&1 || die "age binary not found (AGE_BIN=$AGE_BIN)"
command -v jq >/dev/null 2>&1 || die "jq is required"
[ -f "$RECIPIENT_FILE" ] || die "age recipient file missing: $RECIPIENT_FILE"
RECIPIENT="$(tr -d ' \t\r\n' <"$RECIPIENT_FILE")"
[[ "$RECIPIENT" =~ ^age1[0-9a-z]{58}$ ]] || die "invalid age public recipient in $RECIPIENT_FILE"

if [ -w /var/lock ]; then
	exec 9>/var/lock/dukkan-backup.lock
else
	exec 9>/tmp/dukkan-backup.lock
fi
flock -n 9 || die "another backup is already running"

mkdir -p "$BACKUP_ROOT/work" "$BACKUP_ROOT/daily" "$BACKUP_ROOT/manifests" "$BACKUP_ROOT/status" 2>/dev/null || true

FREE_KB="$(df -Pk "$BACKUP_ROOT" | awk 'NR==2 {print $4}')"
[ "$FREE_KB" -ge "$MIN_FREE_KB" ] || die "free space ${FREE_KB}KB below minimum ${MIN_FREE_KB}KB"

if [ "${DUKKAN_SKIP_START:-0}" != "1" ] && [ -x /opt/dukkan/start.sh ]; then
	/opt/dukkan/start.sh --daemon-only >/dev/null
fi

BACKUP_ID="$(date -u +%Y%m%dT%H%M%SZ)"
ARCHIVE_NAME="dukkan-backup-${BACKUP_ID}.tar.age"
FINAL_ARCHIVE="$BACKUP_ROOT/daily/$ARCHIVE_NAME"
MANIFEST_FILE="$BACKUP_ROOT/manifests/dukkan-backup-${BACKUP_ID}.manifest.json"
[ ! -e "$FINAL_ARCHIVE" ] || die "archive already exists: $FINAL_ARCHIVE"

STAGING="$(mktemp -d "$BACKUP_ROOT/work/${BACKUP_ID}.XXXXXX")"
TMP_ARCHIVE=""
cleanup() {
	rm -rf "$STAGING"
	[ -n "$TMP_ARCHIVE" ] && rm -f "$TMP_ARCHIVE"
	return 0
}
trap cleanup EXIT

log "backup $BACKUP_ID started for site $SITE"

# 1. Native bench backup inside the backend container.
compose exec -T backend bench --site "$SITE" backup --with-files >/dev/null \
	|| die "bench backup failed"

BACKUPS_DIR="/home/frappe/frappe-bench/sites/$SITE/private/backups"
PREFIX="$(compose exec -T backend sh -c "ls -t $BACKUPS_DIR/*-database.sql.gz | head -1" | xargs -r basename | sed 's/-database\.sql\.gz$//')"
[ -n "$PREFIX" ] || die "could not locate the new bench backup set"

for suffix in database.sql.gz files.tar private-files.tar site_config_backup.json; do
	fname="${PREFIX}-${suffix}"
	# site_config_backup.json holds db_password + encryption_key: it only ever
	# enters the encrypted archive below, never a log or the manifest.
	compose cp "backend:${BACKUPS_DIR}/${fname}" "$STAGING/${fname}" >/dev/null \
		|| die "could not copy $fname out of the backend container"
	[ -s "$STAGING/$fname" ] || die "backup file empty or missing: $fname"
done

# 2. Recovery metadata (versions only, never secrets).
compose exec -T backend bench --site "$SITE" version >"$STAGING/versions.txt" 2>/dev/null \
	|| die "could not read app versions"
compose cp "backend:/home/frappe/frappe-bench/sites/apps.txt" "$STAGING/apps.txt" >/dev/null \
	|| die "could not copy apps.txt"
IMAGE_ID="$(compose images -q backend 2>/dev/null | head -1 | tr -d '\r\n' || true)"
[ -n "$IMAGE_ID" ] || IMAGE_ID="unknown"

CREATED_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
CREATED_LOCAL="$(TZ="$BACKUP_TZ" date +%Y-%m-%dT%H:%M:%S%:z)"
VERSIONS_JSON="$(jq -R -s 'split("\n") | map(select(length > 0))' "$STAGING/versions.txt")"
APPS_JSON="$(jq -R -s 'split("\n") | map(select(length > 0))' "$STAGING/apps.txt")"

jq -n \
	--arg backup_id "$BACKUP_ID" --arg site "$SITE" \
	--arg created_utc "$CREATED_UTC" --arg created_local "$CREATED_LOCAL" \
	--arg timezone "$BACKUP_TZ" --arg recipient "$RECIPIENT" --arg image_id "$IMAGE_ID" \
	--argjson versions "$VERSIONS_JSON" --argjson apps "$APPS_JSON" \
	'{
		schema: 1, backup_id: $backup_id, site: $site,
		created_utc: $created_utc, created_local: $created_local, timezone: $timezone,
		type: "full", encryption: "age", age_recipient: $recipient,
		database_included: true, public_files_included: true,
		private_files_included: true, recovery_metadata_included: true,
		versions: {apps: $apps, image_id: $image_id}, version_lines: $versions,
		status: "ok"
	}' >"$STAGING/backup-info.json"

# 3. Encrypt to a temporary name, checksum, then rename atomically.
TMP_ARCHIVE="$BACKUP_ROOT/daily/.tmp-${BACKUP_ID}.tar.age"
rm -f "$TMP_ARCHIVE"
(cd "$STAGING" && tar -cf - .) | "$AGE_BIN" -r "$RECIPIENT" -o "$TMP_ARCHIVE" \
	|| die "age encryption failed"
[ -s "$TMP_ARCHIVE" ] || die "encrypted archive is empty"
SHA256="$(sha256sum "$TMP_ARCHIVE" | awk '{print $1}')"
SIZE_BYTES="$(stat -c%s "$TMP_ARCHIVE")"
mv "$TMP_ARCHIVE" "$FINAL_ARCHIVE"
log "archive written: $ARCHIVE_NAME ($SIZE_BYTES bytes, sha256 $SHA256)"

# 4. Manifest last (only after the archive is complete and verified).
MANIFEST_JSON="$(jq -n \
	--arg backup_id "$BACKUP_ID" --arg site "$SITE" \
	--arg created_utc "$CREATED_UTC" --arg created_local "$CREATED_LOCAL" \
	--arg timezone "$BACKUP_TZ" --arg archive "$ARCHIVE_NAME" \
	--argjson size_bytes "$SIZE_BYTES" --arg sha256 "$SHA256" \
	--arg recipient "$RECIPIENT" --arg image_id "$IMAGE_ID" \
	--argjson versions "$VERSIONS_JSON" --argjson apps "$APPS_JSON" \
	'{
		schema: 1, backup_id: $backup_id, site: $site,
		created_utc: $created_utc, created_local: $created_local, timezone: $timezone,
		type: "full", archive: $archive, size_bytes: $size_bytes, sha256: $sha256,
		encryption: "age", age_recipient: $recipient,
		database_included: true, public_files_included: true,
		private_files_included: true, recovery_metadata_included: true,
		versions: {apps: $apps, image_id: $image_id, version_lines: $versions},
		status: "ok"
	}')"

printf '%s\n' "$MANIFEST_JSON" >"$BACKUP_ROOT/manifests/.dukkan-backup-${BACKUP_ID}.manifest.json.tmp"
mv "$BACKUP_ROOT/manifests/.dukkan-backup-${BACKUP_ID}.manifest.json.tmp" "$MANIFEST_FILE"

# Local status file is written BEFORE any Backup Center import so the
# importer never reads a missing/stale file.
printf '%s\n' "$MANIFEST_JSON" >"$BACKUP_ROOT/status/.tmp-${BACKUP_ID}.local.json"
mv "$BACKUP_ROOT/status/.tmp-${BACKUP_ID}.local.json" "$BACKUP_ROOT/status/${BACKUP_ID}.local.json"

# Best-effort import into the Backup Center (Phase 5). The files on disk are
# the source of truth; a failed import (e.g. site down) only logs.
import_to_center() {
	local src_file="$1" fn="$2" base
	base="$(basename "$src_file")"
	[[ "$base" =~ ^[A-Za-z0-9._-]+$ ]] || {
		log "WARNING: skipping Backup Center import for unsafe filename $base"
		return 0
	}
	if compose cp "$src_file" "backend:/tmp/${base}" >/dev/null 2>&1; then
		compose exec -T backend bench --site "$SITE" execute "$fn" \
			--kwargs "$(jq -cn --arg p "/tmp/${base}" '{path: $p}')" >/dev/null 2>&1 \
			|| log "WARNING: Backup Center import failed for $base (will retry next run)"
	fi
	return 0
}
import_to_center "$MANIFEST_FILE" dukkan_guard.backup_center.import_manifest_file
# The manifest import already records local_status; cloud/windows status files
# update their runs idempotently (Status IDs include "cloud"/"none" globals).
for status_file in "$BACKUP_ROOT"/status/*.cloud.json "$BACKUP_ROOT"/status/*.windows.json; do
	if [ -e "$status_file" ]; then
		import_to_center "$status_file" dukkan_guard.backup_center.import_status_file
	fi
done

# 5. Local GFS retention (public phase-1 function). Never delete the newest
# verified archive, and never delete when the keep-list is empty.
mapfile -t ALL_IDS < <(
	for f in "$BACKUP_ROOT"/daily/dukkan-backup-*.tar.age; do
		[ -e "$f" ] || continue
		base="$(basename "$f")"
		printf '%s\n' "${base#dukkan-backup-}" | sed 's/\.tar\.age$//'
	done | sort -r
)
if [ "${#ALL_IDS[@]}" -gt 0 ]; then
	mapfile -t KEEP_IDS < <(printf '%s\n' "${ALL_IDS[@]}" | gfs_select_keep "$LOCAL_DAILY" "$LOCAL_WEEKLY" "$LOCAL_MONTHLY")
	if [ "${#KEEP_IDS[@]}" -gt 0 ]; then
		declare -A KEEP_SET=()
		for k in "${KEEP_IDS[@]}"; do KEEP_SET["$k"]=1; done
		NEWEST="${ALL_IDS[0]}"
		for id in "${ALL_IDS[@]}"; do
			[ "$id" = "$NEWEST" ] && continue
			[ -n "${KEEP_SET[$id]:-}" ] && continue
			[ -f "$BACKUP_ROOT/manifests/dukkan-backup-${NEWEST}.manifest.json" ] || continue
			log "retention: deleting $id"
			rm -f "$BACKUP_ROOT/daily/dukkan-backup-${id}.tar.age" \
				"$BACKUP_ROOT/manifests/dukkan-backup-${id}.manifest.json" \
				"$BACKUP_ROOT/status/${id}.local.json" \
				"$BACKUP_ROOT/status/${id}.windows.json" \
				"$BACKUP_ROOT/status/${id}.cloud.json"
		done
	fi
fi

log "backup $BACKUP_ID complete"
printf '%s\n' "$FINAL_ARCHIVE"
