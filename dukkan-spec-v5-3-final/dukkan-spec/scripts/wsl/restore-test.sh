#!/bin/bash
# Decrypt a Dukkan backup archive and restore it to an ISOLATED test site,
# verify it, then drop the test site (TASK-E-17 Phase 1, DEC-177).
#
# Usage: restore-test.sh <archive.tar.age> <age-private-key-file> [target-site]
# The private key is read from the operator's file only; it is never copied
# into the repo, the container or a log. Production is never touched: the
# target is a fresh site inside the backend container, dropped afterwards.
set -euo pipefail

ARCHIVE="${1:?usage: restore-test.sh <archive.tar.age> <age-private-key> [target-site]}"
PRIVATE_KEY="${2:?usage: restore-test.sh <archive.tar.age> <age-private-key> [target-site]}"
TARGET_SITE="${3:-restore-test}"
SOURCE_SITE="${DUKKAN_SITE:-dukkan.local}"

BACKUP_TZ="${DUKKAN_BACKUP_TZ:-Africa/Cairo}"
COMPOSE_DIR="${DUKKAN_COMPOSE_DIR:-/opt/dukkan}"
COMPOSE_FILE="${DUKKAN_COMPOSE_FILE:-$COMPOSE_DIR/store.prod.yml}"
ENV_FILE="${DUKKAN_ENV_FILE:-$COMPOSE_DIR/.env}"
AGE_BIN="${AGE_BIN:-age}"

compose() {
	docker compose --project-directory "$COMPOSE_DIR" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}
die() {
	printf 'ERROR: %s\n' "$*" >&2
	exit 1
}

DB_ROOT_PASSWORD="$(grep -E '^DB_ROOT_PASSWORD=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
ADMIN_PASSWORD="$(grep -E '^ADMIN_PASSWORD=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
export DB_ROOT_PASSWORD ADMIN_PASSWORD
[ -n "$DB_ROOT_PASSWORD" ] && [ -n "$ADMIN_PASSWORD" ] || die "DB_ROOT_PASSWORD/ADMIN_PASSWORD missing in $ENV_FILE"

[ -s "$ARCHIVE" ] || die "archive not found or empty: $ARCHIVE"
[ -s "$PRIVATE_KEY" ] || die "age private key file not found: $PRIVATE_KEY"
command -v "$AGE_BIN" >/dev/null 2>&1 || die "age binary not found (AGE_BIN=$AGE_BIN)"
[[ "$TARGET_SITE" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "invalid target site name: $TARGET_SITE (lowercase letters, digits, dashes only)"
[ "$TARGET_SITE" != "$SOURCE_SITE" ] || die "target site must not be the production site ($SOURCE_SITE)"
[ "$TARGET_SITE" != "dukkan.local" ] || die "target site must not be dukkan.local"

STAGING="$(mktemp -d)"
CREATED=0
cleanup() {
	if [ "$CREATED" = "1" ]; then
		compose exec -T -e DB_ROOT_PASSWORD -e ADMIN_PASSWORD backend bash -lc \
			"cd /home/frappe/frappe-bench && bench drop-site '$TARGET_SITE' --db-root-username root --db-root-password \"\$DB_ROOT_PASSWORD\" --no-backup --force" \
			>/dev/null 2>&1 || true
	fi
	BACKEND_ID="$(compose ps -q backend 2>/dev/null || true)"
	[ -n "$BACKEND_ID" ] && docker exec "$BACKEND_ID" rm -rf /tmp/dukkan-restore-test >/dev/null 2>&1 || true
	rm -rf "$STAGING"
}
trap cleanup EXIT

printf 'decrypting %s ...\n' "$ARCHIVE"
"$AGE_BIN" -d -i "$PRIVATE_KEY" "$ARCHIVE" | tar -x -C "$STAGING" \
	|| die "age decryption failed (wrong key or corrupt archive)"

DB="$(ls "$STAGING"/*-database.sql.gz 2>/dev/null | head -1 || true)"
FILES="$(ls "$STAGING"/*-files.tar 2>/dev/null | head -1 || true)"
PRIVATE="$(ls "$STAGING"/*-private-files.tar 2>/dev/null | head -1 || true)"
[ -n "$DB" ] && [ -n "$FILES" ] && [ -n "$PRIVATE" ] \
	|| die "archive does not contain the bench backup set"

BACKEND_ID="$(compose ps -q backend)"
[ -n "$BACKEND_ID" ] || die "backend container not running"
# Never create over (or later drop) an existing site: the target must be new.
if compose exec -T backend test -e "/home/frappe/frappe-bench/sites/$TARGET_SITE" 2>/dev/null; then
	die "target site already exists in the backend: $TARGET_SITE (pick a fresh name)"
fi
docker exec "$BACKEND_ID" mkdir -p /tmp/dukkan-restore-test
docker cp "$STAGING/." "$BACKEND_ID:/tmp/dukkan-restore-test/"

printf 'creating isolated site %s ...\n' "$TARGET_SITE"
compose exec -T -e DB_ROOT_PASSWORD -e ADMIN_PASSWORD backend bash -lc \
	"cd /home/frappe/frappe-bench && bench new-site '$TARGET_SITE' --db-root-username root --db-root-password \"\$DB_ROOT_PASSWORD\" --admin-password \"\$ADMIN_PASSWORD\"" \
	|| die "bench new-site $TARGET_SITE failed"
# Only now is the site ours to drop on cleanup (never an existing site).
CREATED=1

DB_NAME="$(basename "$DB")"
FILES_NAME="$(basename "$FILES")"
PRIVATE_NAME="$(basename "$PRIVATE")"
printf 'restoring into %s ...\n' "$TARGET_SITE"
compose exec -T -e DB_ROOT_PASSWORD -e ADMIN_PASSWORD backend bash -lc \
	"cd /home/frappe/frappe-bench && bench --site '$TARGET_SITE' --force restore \"/tmp/dukkan-restore-test/$DB_NAME\" --db-root-username root --db-root-password \"\$DB_ROOT_PASSWORD\" --with-public-files \"/tmp/dukkan-restore-test/$FILES_NAME\" --with-private-files \"/tmp/dukkan-restore-test/$PRIVATE_NAME\"" \
	|| die "bench restore into $TARGET_SITE failed"

count_for() {
	# SQL count via the site's own DB credentials (frappe.db.count's signature
	# differs across versions and once returned a bogus constant here).
	compose exec -T backend /home/frappe/frappe-bench/env/bin/python -c "
import json, sys, MySQLdb
site = sys.argv[1]; table = sys.argv[2]
cfg = json.load(open(f'/home/frappe/frappe-bench/sites/{site}/site_config.json'))
conn = MySQLdb.connect(host='db', user=cfg['db_user'], password=cfg['db_password'], database=cfg['db_name'])
cur = conn.cursor(); cur.execute('SELECT COUNT(*) FROM ' + chr(96) + table + chr(96)); print(cur.fetchone()[0])
" "$1" "$2" 2>/dev/null | tail -1
}

printf 'verifying restored site against %s ...\n' "$SOURCE_SITE"
FAILED=0
for doctype in Item Customer Company Warehouse; do
	SRC_COUNT="$(count_for "$SOURCE_SITE" "tab$doctype" || true)"
	DST_COUNT="$(count_for "$TARGET_SITE" "tab$doctype" || true)"
	if [ -z "$SRC_COUNT" ] || [ -z "$DST_COUNT" ] || [ "$SRC_COUNT" != "$DST_COUNT" ]; then
		printf 'FAIL count %s: source=%s restored=%s\n' "$doctype" "$SRC_COUNT" "$DST_COUNT"
		FAILED=1
	else
		printf 'OK count %s: %s\n' "$doctype" "$DST_COUNT"
	fi
done

compose exec -T backend bench --site "$TARGET_SITE" version >/dev/null 2>&1 \
	&& printf 'OK restored site reports versions\n' || { printf 'FAIL version check\n'; FAILED=1; }

# Record the outcome in the Backup Center (best effort, DEC-184): idempotent
# upsert by test_id. Runs as the site user via bench execute; never fails the
# restore test itself, and never carries the age key or any secret.
record_result() {
	local overall="$1"
	command -v jq >/dev/null 2>&1 || return 0
	[ -f "$COMPOSE_FILE" ] || return 0
	local backup_id test_id
	backup_id="$(basename "$ARCHIVE" | sed 's/^dukkan-backup-//; s/\.tar\.age$//')"
	test_id="restore-$(date -u +%Y%m%dT%H%M%SZ)-${TARGET_SITE}"
	local status db_status pub_status priv_status compat_status func_status
	if [ "$overall" = "Pass" ]; then
		db_status="ok"; pub_status="ok"; priv_status="ok"; compat_status="ok"; func_status="ok"
	else
		db_status="failed"; pub_status="failed"; priv_status="failed"; compat_status="failed"; func_status="failed"
	fi
	compose exec -T backend bench --site "$SOURCE_SITE" execute \
		dukkan_guard.backup_center.import_restore_test \
		--kwargs "$(jq -cn \
			--arg test_id "$test_id" --arg backup_id "$backup_id" \
			--arg test_date "$(TZ="$BACKUP_TZ" date +%Y-%m-%d)" --arg target_site "$TARGET_SITE" \
			--arg database_status "$db_status" --arg public_files_status "$pub_status" \
			--arg private_files_status "$priv_status" --arg app_compatibility "$compat_status" \
			--arg functional_status "$func_status" --arg overall_result "$overall" \
			--arg notes "Isolated restore test via Backup Center" \
			'{payload:{test_id:$test_id, backup_id:$backup_id, test_date:$test_date, target_site:$target_site, database_status:$database_status, public_files_status:$public_files_status, private_files_status:$private_files_status, app_compatibility:$app_compatibility, functional_status:$functional_status, overall_result:$overall_result, notes:$notes}}')" \
		>/dev/null 2>&1 \
		|| printf 'WARNING: Backup Center restore-test record failed (will not retry)\n'
}

if [ "$FAILED" != "0" ]; then
	record_result "Fail"
	die "restore verification failed"
fi
record_result "Pass"
printf 'PASS: archive decrypted and restored to isolated site %s\n' "$TARGET_SITE"
