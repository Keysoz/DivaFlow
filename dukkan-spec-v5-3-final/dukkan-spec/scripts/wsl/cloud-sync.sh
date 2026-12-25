#!/bin/bash
# Dukkan Google Drive sync (TASK-E-17 Phase 4, DEC-177/178).
#
# PER-INSTALLATION and OPT-IN: each store admin connects their OWN Google
# account with a one-time `rclone config` OAuth on this machine (token in
# /root/.config/rclone/rclone.conf, mode 0600, never in ERPNext or logs).
# The vendor never sees or holds any store's Google credentials. Until the
# admin enables it (DUKKAN_CLOUD_ENABLED=1 in /etc/dukkan-backup/config.env)
# this script reports `not_configured` and exits 0 — local and external
# backups are never affected by cloud state.
#
# When enabled: quota check first (stop without deleting anything when free
# space is insufficient), `rclone copy` (never sync/move) archive then
# manifest, SHA-256 (or MD5 fallback) + size verification of the uploaded
# object, then 7/4/3 GFS retention that never deletes the only/newest verified
# cloud copy. Status files are written before they are imported into the
# Backup Center, including failure statuses.
# Exit codes: 0 ok or not configured, 3 enabled-but-unconfigured/broken,
# 4 upload failed or insufficient quota.
set -uo pipefail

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
COMPOSE_DIR="${DUKKAN_COMPOSE_DIR:-/opt/dukkan}"
COMPOSE_FILE="${DUKKAN_COMPOSE_FILE:-$COMPOSE_DIR/store.prod.yml}"
ENV_FILE="${DUKKAN_ENV_FILE:-$COMPOSE_DIR/.env}"
CLOUD_ENABLED="${DUKKAN_CLOUD_ENABLED:-0}"
CLOUD_REMOTE="${DUKKAN_CLOUD_REMOTE:-gdrive}"
CLOUD_FOLDER="${DUKKAN_CLOUD_FOLDER:-DukkanStore-Backups}"
CLOUD_DAILY="${DUKKAN_CLOUD_DAILY:-7}"
CLOUD_WEEKLY="${DUKKAN_CLOUD_WEEKLY:-4}"
CLOUD_MONTHLY="${DUKKAN_CLOUD_MONTHLY:-3}"
RCLONE_CONFIG_FILE="${DUKKAN_RCLONE_CONFIG:-$HOME/.config/rclone/rclone.conf}"
LOG_FILE="${DUKKAN_BACKUP_LOG:-/var/log/dukkan-backup/backup.log}"
STATUS_DIR="$BACKUP_ROOT/status"

RCLONE_BIN="${RCLONE_BIN:-}"
if [ -z "$RCLONE_BIN" ]; then
	if command -v rclone >/dev/null 2>&1; then
		RCLONE_BIN="rclone"
	elif [ -x /opt/dukkan/rclone ]; then
		RCLONE_BIN="/opt/dukkan/rclone"
	else
		RCLONE_BIN="rclone"
	fi
fi

log() {
	local msg="[$(TZ="$BACKUP_TZ" date '+%Y-%m-%d %H:%M:%S %Z')] cloud-sync: $*"
	printf '%s\n' "$msg"
	if [ -d "$(dirname "$LOG_FILE")" ]; then
		printf '%s\n' "$msg" >>"$LOG_FILE" 2>/dev/null || true
	fi
}

compose() {
	docker compose --project-directory "$COMPOSE_DIR" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

is_backup_id() {
	[[ "$1" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]
}

write_status() {
	# write_status <backup_id|cloud> <json-fields>
	local backup_id="$1" fields="$2"
	if ! is_backup_id "$backup_id" && [ "$backup_id" != "cloud" ]; then
		return 0
	fi
	mkdir -p "$STATUS_DIR" 2>/dev/null || true
	local target="$STATUS_DIR/${backup_id}.cloud.json"
	local tmp="$STATUS_DIR/.tmp-${backup_id}.cloud.json"
	if jq -n --arg backup_id "$backup_id" \
		--arg checked_at_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
		--arg checked_at_local "$(TZ="$BACKUP_TZ" date +%Y-%m-%dT%H:%M:%S%:z)" \
		--argjson fields "$fields" \
		'{backup_id: $backup_id, checked_at_utc: $checked_at_utc, checked_at_local: $checked_at_local} + $fields' \
		>"$tmp" 2>/dev/null; then
		mv -f "$tmp" "$target"
	else
		rm -f "$tmp"
		log "WARNING: could not write cloud status for $backup_id"
	fi
}

import_status_to_center() {
	# Best-effort import into the Backup Center. Never fails the sync.
	local backup_id="$1"
	if ! is_backup_id "$backup_id" && [ "$backup_id" != "cloud" ]; then
		return 0
	fi
	local base="${backup_id}.cloud.json"
	local status_file="$STATUS_DIR/$base"
	[ -s "$status_file" ] || return 0
	[ -f "$COMPOSE_FILE" ] && command -v docker >/dev/null 2>&1 || return 0
	if compose cp "$status_file" "backend:/tmp/$base" >/dev/null 2>&1; then
		compose exec -T backend bench --site "$SITE" execute \
			dukkan_guard.backup_center.import_status_file \
			--kwargs "{\"path\": \"/tmp/$base\"}" >/dev/null 2>&1 \
			|| log "WARNING: Backup Center import failed for $base (will retry next run)"
	fi
}

publish_status() {
	local backup_id="$1" fields="$2"
	write_status "$backup_id" "$fields"
	import_status_to_center "$backup_id"
}

rclone_cmd() {
	if [ -f "$RCLONE_CONFIG_FILE" ]; then
		"$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" "$@"
	else
		"$RCLONE_BIN" "$@"
	fi
}

remote_hash() {
	# remote_hash <SHA256|MD5> <remote-path> -> lowercase hex or empty
	local algo="$1" target="$2"
	rclone_cmd hashsum "$algo" "$target" 2>/dev/null | awk 'NF {print tolower($1); exit}'
}

# --- Opt-in gate ----------------------------------------------------------
if [ "$CLOUD_ENABLED" != "1" ]; then
	log "cloud sync is disabled (per-store opt-in); set DUKKAN_CLOUD_ENABLED=1 in /etc/dukkan-backup/config.env after configuring rclone"
	write_status "cloud" '{"cloud_status":"not_configured","enabled":false}'
	exit 0
fi

if ! command -v "$RCLONE_BIN" >/dev/null 2>&1 || [ ! -f "$RCLONE_CONFIG_FILE" ]; then
	log "ERROR: cloud sync enabled but rclone or its config ($RCLONE_CONFIG_FILE) is missing — run: rclone config"
	publish_status "cloud" '{"cloud_status":"config_error","enabled":true}'
	exit 3
fi
command -v jq >/dev/null 2>&1 || { log "ERROR: jq is required"; exit 3; }
command -v flock >/dev/null 2>&1 || { log "ERROR: flock is required"; exit 3; }

LOCK_FILE="/var/lock/dukkan-cloud-sync.lock"
[ -w /var/lock ] || LOCK_FILE="/tmp/dukkan-cloud-sync.lock"
exec 8>"$LOCK_FILE"
flock -n 8 || { log "ERROR: another cloud sync is already running"; exit 3; }

REMOTE_ROOT="${CLOUD_REMOTE}:${CLOUD_FOLDER}"
ARCHIVES_REMOTE="${REMOTE_ROOT}/Archives"
MANIFESTS_REMOTE="${REMOTE_ROOT}/Manifests"

# --- Quota first (never delete just to force an upload) -------------------
QUOTA_JSON="$(rclone_cmd about "$CLOUD_REMOTE:" --json 2>/dev/null || true)"
QUOTA_FREE=""
if [ -n "$QUOTA_JSON" ]; then
	QUOTA_FREE="$(printf '%s' "$QUOTA_JSON" | jq -r '.free // empty' 2>/dev/null || true)"
fi
if ! [[ "$QUOTA_FREE" =~ ^[0-9]+$ ]] || [ "$QUOTA_FREE" -le 0 ]; then
	QUOTA_FREE=""
	log "quota information unavailable from provider; continuing with per-file verification"
fi

# --- Upload newest-first (by backup id), verify each object ----------------
mapfile -t MANIFESTS < <(
	for f in "$BACKUP_ROOT"/manifests/dukkan-backup-*.manifest.json; do
		[ -e "$f" ] && printf '%s\n' "$f"
	done | sort -r | head -n 50
)
[ "${#MANIFESTS[@]}" -gt 0 ] || { log "ERROR: no local manifests to sync"; exit 3; }

FAILED=0
declare -A CLOUD_VERIFIED=()
for manifest_path in "${MANIFESTS[@]}"; do
	backup_id="$(basename "$manifest_path" | sed 's/^dukkan-backup-//; s/\.manifest\.json$//')"
	manifest_id="$(jq -r '.backup_id // empty' "$manifest_path" 2>/dev/null || true)"
	archive_name="$(jq -r '.archive // empty' "$manifest_path" 2>/dev/null || true)"
	manifest_sha="$(jq -r '.sha256 // empty' "$manifest_path" 2>/dev/null | tr 'A-F' 'a-f' || true)"
	if ! is_backup_id "$backup_id" || [ "$manifest_id" != "$backup_id" ]; then
		log "ERROR: invalid manifest identity in $manifest_path"
		FAILED=1
		continue
	fi
	if ! [[ "$archive_name" =~ ^dukkan-backup-[0-9]{8}T[0-9]{6}Z\.tar\.age$ ]] \
		|| [ "$archive_name" != "dukkan-backup-${backup_id}.tar.age" ]; then
		log "ERROR: invalid archive name in manifest for $backup_id"
		publish_status "$backup_id" '{"cloud_status":"failed","error":"invalid archive name in manifest"}'
		FAILED=1
		continue
	fi
	archive_path="$BACKUP_ROOT/daily/$archive_name"
	if [ ! -s "$archive_path" ]; then
		log "ERROR: $backup_id archive missing locally ($archive_path)"
		publish_status "$backup_id" '{"cloud_status":"failed","error":"archive missing locally"}'
		FAILED=1
		continue
	fi
	archive_size="$(stat -c%s "$archive_path")"
	local_sha="$(sha256sum "$archive_path" | awk '{print tolower($1)}')"
	if [ -n "$manifest_sha" ] && [ "$local_sha" != "$manifest_sha" ]; then
		log "ERROR: local archive checksum mismatch for $archive_name"
		publish_status "$backup_id" '{"cloud_status":"failed","error":"local archive checksum mismatch"}'
		FAILED=1
		continue
	fi
	if [ -n "$QUOTA_FREE" ] && [ "$QUOTA_FREE" -lt "$archive_size" ]; then
		log "insufficient cloud quota: free=$QUOTA_FREE archive=$archive_size — no upload, no deletions"
		publish_status "$backup_id" '{"cloud_status":"insufficient_quota"}'
		exit 4
	fi

	remote_size="$(rclone_cmd size "${ARCHIVES_REMOTE}/${archive_name}" --json 2>/dev/null | jq -r '.bytes // empty' 2>/dev/null || true)"
	need_copy=1
	if [ "$remote_size" = "$archive_size" ]; then
		remote_sha="$(remote_hash SHA256 "${ARCHIVES_REMOTE}/${archive_name}")"
		if [ -n "$remote_sha" ]; then
			if [ "$remote_sha" = "$local_sha" ]; then
				need_copy=0
			fi
		else
			local_md5="$(md5sum "$archive_path" | awk '{print tolower($1)}')"
			remote_md5="$(remote_hash MD5 "${ARCHIVES_REMOTE}/${archive_name}")"
			if [ -n "$remote_md5" ]; then
				if [ "$remote_md5" = "$local_md5" ]; then
					need_copy=0
				fi
			else
				log "ERROR: provider returned no content hash for existing $archive_name; cannot verify (size alone is not enough)"
				publish_status "$backup_id" '{"cloud_status":"failed","error":"no content hash available for verification"}'
				FAILED=1
				continue
			fi
		fi
	fi

	if [ "$need_copy" = "1" ]; then
		if ! rclone_cmd copy "$archive_path" "$ARCHIVES_REMOTE" >/dev/null 2>&1; then
			log "ERROR: upload failed for $archive_name"
			publish_status "$backup_id" '{"cloud_status":"failed","error":"upload failed"}'
			FAILED=1
			continue
		fi
		remote_size="$(rclone_cmd size "${ARCHIVES_REMOTE}/${archive_name}" --json 2>/dev/null | jq -r '.bytes // empty' 2>/dev/null || true)"
		if [ "$remote_size" != "$archive_size" ]; then
			log "ERROR: uploaded size mismatch for $archive_name (local $archive_size, remote $remote_size)"
			publish_status "$backup_id" '{"cloud_status":"failed","error":"size mismatch after upload"}'
			FAILED=1
			continue
		fi
		remote_sha="$(remote_hash SHA256 "${ARCHIVES_REMOTE}/${archive_name}")"
		if [ -n "$remote_sha" ]; then
			if [ "$remote_sha" != "$local_sha" ]; then
				log "ERROR: uploaded SHA-256 mismatch for $archive_name"
				publish_status "$backup_id" '{"cloud_status":"failed","error":"sha256 mismatch after upload"}'
				FAILED=1
				continue
			fi
		else
			local_md5="$(md5sum "$archive_path" | awk '{print tolower($1)}')"
			remote_md5="$(remote_hash MD5 "${ARCHIVES_REMOTE}/${archive_name}")"
			if [ -n "$remote_md5" ]; then
				if [ "$remote_md5" != "$local_md5" ]; then
					log "ERROR: uploaded MD5 mismatch for $archive_name"
					publish_status "$backup_id" '{"cloud_status":"failed","error":"md5 mismatch after upload"}'
					FAILED=1
					continue
				fi
			else
				log "ERROR: provider returned no content hash for uploaded $archive_name; cannot verify (size alone is not enough)"
				publish_status "$backup_id" '{"cloud_status":"failed","error":"no content hash available after upload"}'
				FAILED=1
				continue
			fi
		fi
	fi
	if ! rclone_cmd copy "$manifest_path" "$MANIFESTS_REMOTE" >/dev/null 2>&1; then
		log "ERROR: manifest upload failed for $backup_id"
		publish_status "$backup_id" '{"cloud_status":"failed","error":"manifest upload failed"}'
		FAILED=1
		continue
	fi

	# Write status first, then import it (the importer reads the file).
	publish_status "$backup_id" \
		"{\"cloud_status\":\"verified\",\"archive\":\"$archive_name\",\"size_bytes\":$archive_size}"
	CLOUD_VERIFIED["$backup_id"]=1
	log "verified $backup_id on $CLOUD_REMOTE ($archive_size bytes)"
done

# --- Cloud GFS retention (never delete newest / only verified copy) -------
NEWEST_MANIFEST="${MANIFESTS[0]}"
NEWEST_ID="$(basename "$NEWEST_MANIFEST" | sed 's/^dukkan-backup-//; s/\.manifest\.json$//')"
if is_backup_id "$NEWEST_ID" && [ -n "${CLOUD_VERIFIED[$NEWEST_ID]:-}" ]; then
	mapfile -t REMOTE_IDS < <(
		rclone_cmd lsf "$ARCHIVES_REMOTE" 2>/dev/null \
			| grep -E '^dukkan-backup-[0-9]{8}T[0-9]{6}Z\.tar\.age$' \
			| sed 's/^dukkan-backup-//; s/\.tar\.age$//' | sort -ru || true
	)
	if [ "${#REMOTE_IDS[@]}" -gt 0 ]; then
		mapfile -t KEEP_IDS < <(printf '%s\n' "${REMOTE_IDS[@]}" \
			| gfs_select_keep "$CLOUD_DAILY" "$CLOUD_WEEKLY" "$CLOUD_MONTHLY")
		if [ "${#KEEP_IDS[@]}" -gt 0 ]; then
			declare -A KEEP_SET=()
			for k in "${KEEP_IDS[@]}"; do KEEP_SET["$k"]=1; done
			for id in "${REMOTE_IDS[@]}"; do
				is_backup_id "$id" || continue
				[ "$id" = "$NEWEST_ID" ] && continue
				[ -n "${KEEP_SET[$id]:-}" ] && continue
				log "retention: deleting cloud copy $id"
				rclone_cmd deletefile "${ARCHIVES_REMOTE}/dukkan-backup-${id}.tar.age" >/dev/null 2>&1 || true
				rclone_cmd deletefile "${MANIFESTS_REMOTE}/dukkan-backup-${id}.manifest.json" >/dev/null 2>&1 || true
			done
		fi
	fi
else
	log "newest backup not verified in cloud; skipping retention deletes"
fi

if [ "$FAILED" = "1" ]; then
	exit 4
fi
log "cloud sync complete"
exit 0
