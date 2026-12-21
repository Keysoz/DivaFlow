#!/bin/bash
# Dukkan Google Drive sync (TASK-E-17 Phase 4, DEC-177/178).
#
# PER-INSTALLATION and OPT-IN: each store admin connects their OWN Google
# account with a one-time `rclone config` OAuth on this machine (token in
# /root/.config/rclone/rclone.conf, mode 0600, never in ERPNext or logs).
# The vendor never sees or holds any store's Google credentials. Until the
# admin enables it (DIVA_CLOUD_ENABLED=1 in /etc/diva-backup/config.env)
# this script reports `not_configured` and exits 0 — local and external
# backups are never affected by cloud state.
#
# When enabled: quota check first (stop without deleting anything when free
# space is insufficient), `rclone copy` (never sync/move) archive then
# manifest, size-verify the uploaded object, then 7/4/3 GFS retention that
# never deletes the only/newest verified cloud copy.
# Exit codes: 0 ok or not configured, 3 enabled-but-unconfigured/broken,
# 4 upload failed or insufficient quota.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

if [ -f /etc/diva-backup/config.env ]; then
	# shellcheck disable=SC1091
	source /etc/diva-backup/config.env
fi

BACKUP_TZ="${DIVA_BACKUP_TZ:-Africa/Cairo}"
BACKUP_ROOT="${DIVA_BACKUP_ROOT:-/srv/diva-backups}"
COMPOSE_DIR="${DIVA_COMPOSE_DIR:-/opt/diva}"
COMPOSE_FILE="${DIVA_COMPOSE_FILE:-$COMPOSE_DIR/store.prod.yml}"
ENV_FILE="${DIVA_ENV_FILE:-$COMPOSE_DIR/.env}"
CLOUD_ENABLED="${DIVA_CLOUD_ENABLED:-0}"
CLOUD_REMOTE="${DIVA_CLOUD_REMOTE:-gdrive}"
CLOUD_FOLDER="${DIVA_CLOUD_FOLDER:-DivaStore-Backups}"
CLOUD_DAILY="${DIVA_CLOUD_DAILY:-7}"
CLOUD_WEEKLY="${DIVA_CLOUD_WEEKLY:-4}"
CLOUD_MONTHLY="${DIVA_CLOUD_MONTHLY:-3}"
RCLONE_CONFIG_FILE="${DIVA_RCLONE_CONFIG:-$HOME/.config/rclone/rclone.conf}"
LOG_FILE="${DIVA_BACKUP_LOG:-/var/log/diva-backup/backup.log}"
STATUS_DIR="$BACKUP_ROOT/status"

RCLONE_BIN="${RCLONE_BIN:-}"
if [ -z "$RCLONE_BIN" ]; then
	if command -v rclone >/dev/null 2>&1; then
		RCLONE_BIN="rclone"
	elif [ -x /opt/diva/rclone ]; then
		RCLONE_BIN="/opt/diva/rclone"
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

write_status() {
	# write_status <backup_id> <json-fields>
	local backup_id="$1" fields="$2"
	mkdir -p "$STATUS_DIR" 2>/dev/null || true
	jq -n --arg backup_id "$backup_id" \
		--arg checked_at_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
		--argjson fields "$fields" \
		'{backup_id: $backup_id, checked_at_utc: $checked_at_utc} + $fields' \
		>"$STATUS_DIR/${backup_id}.cloud.json" 2>/dev/null || true
}

rclone_cmd() {
	if [ -f "$RCLONE_CONFIG_FILE" ]; then
		"$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" "$@"
	else
		"$RCLONE_BIN" "$@"
	fi
}

# --- Opt-in gate ----------------------------------------------------------
if [ "$CLOUD_ENABLED" != "1" ]; then
	log "cloud sync is disabled (per-store opt-in); set DIVA_CLOUD_ENABLED=1 in /etc/diva-backup/config.env after configuring rclone"
	write_status "cloud" '{"cloud_status":"not_configured","enabled":false}'
	exit 0
fi

if ! command -v "$RCLONE_BIN" >/dev/null 2>&1 || [ ! -f "$RCLONE_CONFIG_FILE" ]; then
	log "ERROR: cloud sync enabled but rclone or its config ($RCLONE_CONFIG_FILE) is missing — run: rclone config"
	write_status "cloud" '{"cloud_status":"config_error","enabled":true}'
	exit 3
fi
command -v jq >/dev/null 2>&1 || { log "ERROR: jq is required"; exit 3; }

REMOTE_ROOT="${CLOUD_REMOTE}:${CLOUD_FOLDER}"
ARCHIVES_REMOTE="${REMOTE_ROOT}/Archives"
MANIFESTS_REMOTE="${REMOTE_ROOT}/Manifests"

# --- Quota first (never delete just to force an upload) -------------------
QUOTA_JSON="$(rclone_cmd about "$CLOUD_REMOTE:" --json 2>/dev/null || true)"
QUOTA_FREE=""
if [ -n "$QUOTA_JSON" ]; then
	QUOTA_FREE="$(printf '%s' "$QUOTA_JSON" | jq -r '.free // empty' 2>/dev/null || true)"
fi
if [ -z "$QUOTA_FREE" ]; then
	log "quota information unavailable from provider; continuing with per-file verification"
fi

# --- Upload newest-first, verify each object ------------------------------
mapfile -t MANIFESTS < <(ls -1t "$BACKUP_ROOT"/manifests/*.manifest.json 2>/dev/null | head -n 50 || true)
[ "${#MANIFESTS[@]}" -gt 0 ] || { log "ERROR: no local manifests to sync"; exit 3; }

FAILED=0
declare -A CLOUD_VERIFIED=()
for manifest_path in "${MANIFESTS[@]}"; do
	backup_id="$(basename "$manifest_path" | sed 's/^diva-backup-//; s/\.manifest\.json$//')"
	archive_name="$(jq -r '.archive' "$manifest_path")"
	archive_path="$BACKUP_ROOT/daily/$archive_name"
	if [ ! -s "$archive_path" ]; then
		log "ERROR: $backup_id archive missing locally ($archive_path)"
		write_status "$backup_id" '{"cloud_status":"failed","error":"archive missing locally"}'
		FAILED=1
		continue
	fi
	archive_size="$(stat -c%s "$archive_path")"
	if [ -n "$QUOTA_FREE" ] && [ "$QUOTA_FREE" -lt "$archive_size" ] && [ "$FAILED" = "0" ]; then
		log "insufficient cloud quota: free=$QUOTA_FREE archive=$archive_size — no upload, no deletions"
		write_status "$backup_id" '{"cloud_status":"insufficient_quota"}'
		exit 4
	fi

	remote_size="$(rclone_cmd size "${ARCHIVES_REMOTE}/${archive_name}" --json 2>/dev/null | jq -r '.bytes // empty' 2>/dev/null || true)"
	if [ "$remote_size" != "$archive_size" ]; then
		if ! rclone_cmd copy "$archive_path" "$ARCHIVES_REMOTE" >/dev/null 2>&1; then
			log "ERROR: upload failed for $archive_name"
			write_status "$backup_id" '{"cloud_status":"failed","error":"upload failed"}'
			FAILED=1
			continue
		fi
		remote_size="$(rclone_cmd size "${ARCHIVES_REMOTE}/${archive_name}" --json 2>/dev/null | jq -r '.bytes // empty' 2>/dev/null || true)"
	fi
	if [ "$remote_size" != "$archive_size" ]; then
		log "ERROR: uploaded size mismatch for $archive_name (local $archive_size, remote $remote_size)"
		write_status "$backup_id" '{"cloud_status":"failed","error":"size mismatch after upload"}'
		FAILED=1
		continue
	fi
	rclone_cmd copy "$manifest_path" "$MANIFESTS_REMOTE" >/dev/null 2>&1 \
		|| { log "ERROR: manifest upload failed for $backup_id"; FAILED=1; continue; }

	CLOUD_VERIFIED["$backup_id"]=1
	# Best-effort Backup Center import of this status file (Phase 5).
	if [ -f "$COMPOSE_FILE" ] && command -v docker >/dev/null 2>&1; then
		docker compose --project-directory "$COMPOSE_DIR" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
			cp "$STATUS_DIR/${backup_id}.cloud.json" "backend:/tmp/${backup_id}.cloud.json" >/dev/null 2>&1 && \
		docker compose --project-directory "$COMPOSE_DIR" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
			exec -T backend bench --site "${DIVA_SITE:-diva.local}" execute diva_guard.backup_center.import_status_file \
			--kwargs "{\"path\": \"/tmp/${backup_id}.cloud.json\"}" >/dev/null 2>&1 || true
	fi
	write_status "$backup_id" \
		"{\"cloud_status\":\"verified\",\"archive\":\"$archive_name\",\"size_bytes\":$archive_size}"
	log "verified $backup_id on $CLOUD_REMOTE ($archive_size bytes)"
done

# --- Cloud GFS retention (never delete newest / only verified copy) -------
NEWEST_ID="$(basename "${MANIFESTS[0]}" | sed 's/^diva-backup-//; s/\.manifest\.json$//')"
if [ -n "${CLOUD_VERIFIED[$NEWEST_ID]:-}" ]; then
	mapfile -t REMOTE_IDS < <(
		rclone_cmd lsf "$ARCHIVES_REMOTE" 2>/dev/null \
			| sed 's/^diva-backup-//; s/\.tar\.age$//' | sort -r || true
	)
	if [ "${#REMOTE_IDS[@]}" -gt 0 ]; then
		mapfile -t KEEP_IDS < <(printf '%s\n' "${REMOTE_IDS[@]}" \
			| gfs_select_keep "$CLOUD_DAILY" "$CLOUD_WEEKLY" "$CLOUD_MONTHLY")
		declare -A KEEP_SET=()
		for k in "${KEEP_IDS[@]}"; do KEEP_SET["$k"]=1; done
		for id in "${REMOTE_IDS[@]}"; do
			[ "$id" = "$NEWEST_ID" ] && continue
			[ -n "${KEEP_SET[$id]:-}" ] && continue
			log "retention: deleting cloud copy $id"
			rclone_cmd deletefile "${ARCHIVES_REMOTE}/diva-backup-${id}.tar.age" >/dev/null 2>&1 || true
			rclone_cmd deletefile "${MANIFESTS_REMOTE}/diva-backup-${id}.manifest.json" >/dev/null 2>&1 || true
		done
	fi
else
	log "newest backup not verified in cloud; skipping retention deletes"
fi

if [ "$FAILED" = "1" ]; then
	exit 4
fi
log "cloud sync complete"
exit 0
