"""Backup Center server logic (TASK-E-17 Phase 5, DEC-177/178).

Monitoring only: the operating system (Linux backup job, Windows sync tasks)
owns scheduling and execution. This module imports the JSON manifests/status
files those jobs produce (idempotent upserts by ``backup_id``), serves the
Backup Center page data to System Managers, and raises deduplicated failure
alerts. No endpoint here runs shell commands, touches the filesystem outside
the status files it is handed, or exposes secrets — manifests never contain
paths, passwords or tokens by construction (see scripts/wsl/backup.sh).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import frappe  # type: ignore[import-not-found]
from frappe import _

RUN_DOCTYPE = "Dukkan Backup Run"
ALERT_DOCTYPE = "Dukkan Backup Alert"
RESTORE_TEST_DOCTYPE = "Dukkan Backup Restore Test"
SETTINGS_DOCTYPE = "Dukkan Backup Settings"

_BACKUP_ID_RE = re.compile(r"^\d{8}T\d{6}Z$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ARCHIVE_RE = re.compile(r"^dukkan-backup-\d{8}T\d{6}Z\.tar\.age$")
_MANIFEST_FILE_RE = re.compile(r"^dukkan-backup-\d{8}T\d{6}Z\.manifest\.json$")
_STATUS_FILE_RE = re.compile(r"^(?:\d{8}T\d{6}Z|cloud|none)\.(?:cloud|windows)\.json$")

CLOUD_STATUSES = frozenset({"not_configured", "config_error", "verified", "failed", "insufficient_quota"})
WINDOWS_STATUSES = frozenset(
	{
		"verified",
		"checksum_mismatch",
		"sync_error",
		"disk_unavailable",
		"distro_unavailable",
		"no_backups",
	}
)
CLOUD_FAILURE_STATUSES = frozenset({"failed", "insufficient_quota", "config_error"})
WINDOWS_FAILURE_STATUSES = WINDOWS_STATUSES - {"verified"}
# The backup scripts copy files into the container's /tmp before calling
# bench execute; only files from that staging directory with the expected
# basename are accepted (no arbitrary path reads).
_STAGING_DIR = Path("/tmp")


def _manager_only() -> None:
	# Administrator bypasses role checks in bench execute contexts.
	user = frappe.session.user
	if user != "Administrator" and "System Manager" not in frappe.get_roles(user):
		frappe.throw(_("System Manager role required"))


def _settings() -> Any:
	return frappe.get_single(SETTINGS_DOCTYPE)


def _parse_dt(value: Any) -> datetime | None:
	if not value:
		return None
	if isinstance(value, datetime):
		parsed = value
	else:
		text = str(value).strip().replace("Z", "+00:00")
		try:
			parsed = datetime.fromisoformat(text)
		except ValueError:
			return None
	# MariaDB DATETIME is naive; store UTC wall-clock without tzinfo.
	if parsed.tzinfo:
		return parsed.astimezone(UTC).replace(tzinfo=None)
	return parsed


def _read_json(path: Path) -> Any:
	try:
		# utf-8-sig accepts files written by Windows PowerShell (BOM) and the
		# plain UTF-8 files written by the Linux scripts.
		return json.loads(path.read_text(encoding="utf-8-sig"))
	except (OSError, ValueError) as exc:
		frappe.throw(_("Invalid JSON in backup file: {0}").format(str(exc)[:200]))


def _staged_file(path: str, pattern: re.Pattern[str], unexpected_msg: str, missing_msg: str) -> Path:
	staging = _STAGING_DIR.resolve()
	candidate = Path(str(path)).resolve()
	if candidate.parent != staging or not pattern.match(candidate.name):
		frappe.throw(unexpected_msg)
	if not candidate.is_file():
		frappe.throw(missing_msg)
	return candidate


def _validate_manifest(manifest: Any) -> dict[str, Any]:
	if not isinstance(manifest, dict):
		frappe.throw(_("Backup manifest must be a JSON object"))
	if manifest.get("schema") != 1:
		frappe.throw(_("Unsupported backup manifest schema"))
	backup_id = str(manifest.get("backup_id") or "")
	if not _BACKUP_ID_RE.match(backup_id):
		frappe.throw(_("Invalid backup ID in manifest"))
	archive = str(manifest.get("archive") or "")
	if not _ARCHIVE_RE.match(archive) or archive != f"dukkan-backup-{backup_id}.tar.age":
		frappe.throw(_("Invalid archive name in manifest"))
	sha256 = str(manifest.get("sha256") or "")
	if not _SHA256_RE.match(sha256):
		frappe.throw(_("Invalid SHA-256 in manifest"))
	try:
		size_bytes = int(manifest.get("size_bytes") or 0)
	except (TypeError, ValueError):
		size_bytes = -1
	if size_bytes <= 0:
		frappe.throw(_("Invalid size in manifest"))
	return manifest


def import_manifest(manifest: dict[str, Any]) -> str:
	"""Upsert one backup manifest by ``backup_id`` (idempotent)."""
	_manager_only()
	data = _validate_manifest(manifest)
	backup_id = str(data["backup_id"])
	values: dict[str, Any] = {
		"backup_id": backup_id,
		"site": str(data.get("site") or ""),
		"created_utc": _parse_dt(data.get("created_utc")),
		"created_local": str(data.get("created_local") or ""),
		"backup_type": str(data.get("type") or ""),
		"archive": str(data.get("archive") or ""),
		"size_bytes": int(data.get("size_bytes") or 0),
		"sha256": str(data.get("sha256") or ""),
		"encryption": str(data.get("encryption") or ""),
		"age_recipient": str(data.get("age_recipient") or ""),
		"database_included": 1 if data.get("database_included") else 0,
		"public_files_included": 1 if data.get("public_files_included") else 0,
		"private_files_included": 1 if data.get("private_files_included") else 0,
		"recovery_metadata_included": 1 if data.get("recovery_metadata_included") else 0,
		"versions_text": json.dumps(data.get("versions") or {}, ensure_ascii=False)[:4000],
		"local_status": str(data.get("status") or ""),
	}
	existing = frappe.db.get_value(RUN_DOCTYPE, {"backup_id": backup_id}, "name")
	if existing:
		frappe.db.set_value(RUN_DOCTYPE, existing, values)
		return str(existing)
	doc = frappe.get_doc({**values, "doctype": RUN_DOCTYPE})
	doc.insert(ignore_permissions=True)
	return doc.name


@frappe.whitelist()  # type: ignore[untyped-decorator]
def import_manifest_file(path: str) -> str:
	"""Import a manifest JSON file inside the container (bench execute)."""
	_manager_only()
	manifest_path = _staged_file(
		path,
		_MANIFEST_FILE_RE,
		_("Unexpected manifest path"),
		_("Manifest file not found"),
	)
	return import_manifest(_read_json(manifest_path))


@frappe.whitelist()  # type: ignore[untyped-decorator]
def import_status_file(path: str) -> str:
	"""Import one ``<id>.cloud.json`` / ``<id>.windows.json`` status file."""
	_manager_only()
	status_path = _staged_file(
		path,
		_STATUS_FILE_RE,
		_("Unexpected status path"),
		_("Status file not found"),
	)
	payload = _read_json(status_path)
	if not isinstance(payload, dict):
		frappe.throw(_("Backup manifest must be a JSON object"))
	return import_status(payload)


def import_status(payload: dict[str, Any]) -> str:
	"""Apply a cloud/windows status payload to its run (no-op if unknown)."""
	_manager_only()
	if not isinstance(payload, dict):
		frappe.throw(_("Backup manifest must be a JSON object"))
	backup_id = str(payload.get("backup_id") or "")
	cloud_status = str(payload.get("cloud_status") or "")
	windows_status = str(payload.get("windows_status") or "")
	if "cloud_status" in payload and cloud_status not in CLOUD_STATUSES:
		frappe.throw(_("Invalid backup status value"))
	if "windows_status" in payload and windows_status not in WINDOWS_STATUSES:
		frappe.throw(_("Invalid backup status value"))

	# Run-independent status files (no matching backup id) still raise an alert.
	if backup_id == "cloud":
		if cloud_status in CLOUD_FAILURE_STATUSES:
			day_key = frappe.utils.now_datetime().strftime("%Y-%m-%d")
			key = f"cloud_global_{cloud_status}:{day_key}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"cloud_failed",
					"",
					key,
					_("Cloud sync reported {0}.").format(cloud_status),
				)
		return ""
	if backup_id == "none":
		if windows_status in WINDOWS_FAILURE_STATUSES:
			day_key = frappe.utils.now_datetime().strftime("%Y-%m-%d")
			key = f"windows_global_{windows_status}:{day_key}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"windows_failed",
					"",
					key,
					_("External backup sync reported {0}.").format(windows_status),
				)
		return ""
	if not _BACKUP_ID_RE.match(backup_id):
		frappe.throw(_("Invalid backup ID in status"))
	name = frappe.db.get_value(RUN_DOCTYPE, {"backup_id": backup_id}, "name")
	if not name:
		return ""
	updates: dict[str, Any] = {}
	if "cloud_status" in payload:
		updates["cloud_status"] = cloud_status
		if cloud_status == "verified":
			updates["cloud_verified_at"] = (
				_parse_dt(payload.get("checked_at_utc")) or frappe.utils.now_datetime()
			)
	if "windows_status" in payload:
		updates["windows_status"] = windows_status
	if "error" in payload and payload.get("error"):
		updates["error"] = str(payload.get("error"))[:1000]
	if updates:
		frappe.db.set_value(RUN_DOCTYPE, name, updates)
	return str(name)


def import_restore_test(payload: dict[str, Any]) -> str:
	"""Upsert one restore-test record by ``test_id`` (idempotent)."""
	_manager_only()
	test_id = str(payload.get("test_id") or "")
	if not test_id or "/" in test_id or " " in test_id:
		frappe.throw(_("Invalid restore test ID"))
	values = {
		"test_id": test_id,
		"backup_id": str(payload.get("backup_id") or ""),
		"test_date": str(payload.get("test_date") or frappe.utils.today()),
		"target_site": str(payload.get("target_site") or ""),
		"database_status": str(payload.get("database_status") or ""),
		"public_files_status": str(payload.get("public_files_status") or ""),
		"private_files_status": str(payload.get("private_files_status") or ""),
		"app_compatibility": str(payload.get("app_compatibility") or ""),
		"functional_status": str(payload.get("functional_status") or ""),
		"overall_result": str(payload.get("overall_result") or ""),
		"notes": str(payload.get("notes") or "")[:1000],
	}
	existing = frappe.db.get_value(RESTORE_TEST_DOCTYPE, {"test_id": test_id}, "name")
	if existing:
		frappe.db.set_value(RESTORE_TEST_DOCTYPE, existing, values)
		return str(existing)
	doc = frappe.get_doc({**values, "doctype": RESTORE_TEST_DOCTYPE})
	doc.insert(ignore_permissions=True)
	return doc.name


def _alert(kind: str, backup_id: str, dedupe_key: str, message: str) -> str:
	"""Record one deduplicated alert and try to email it (best effort)."""
	recipients = [r.strip() for r in str(_settings().notify_recipients or "").split(",") if r.strip()]
	result = "recorded"
	now = frappe.utils.now_datetime()
	if recipients:
		try:
			frappe.sendmail(
				recipients=recipients,
				subject=_("Dukkan backup alert: {0}").format(kind),
				message=message,
				now=True,
			)
			result = "sent"
		except Exception as exc:
			result = f"failed: {exc}"[:200]
	doc = frappe.get_doc(
		{
			"doctype": ALERT_DOCTYPE,
			"dedupe_key": dedupe_key,
			"kind": kind,
			"backup_id": backup_id,
			"channel": "Email",
			"attempted_at": now,
			"result": result,
			"message": message[:1000],
		}
	)
	try:
		doc.insert(ignore_permissions=True)
		return str(doc.name)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		# Another worker recorded the same alert between exists() and insert().
		return str(frappe.db.get_value(ALERT_DOCTYPE, {"dedupe_key": dedupe_key}, "name") or "")


def check_health() -> None:
	"""Hourly: alert on failed/stale backups and overdue restore tests."""
	settings = _settings()
	enabled = settings.enabled
	if enabled is not None and not int(enabled or 0):
		return
	now = frappe.utils.now_datetime()
	now_naive = now.replace(tzinfo=None) if now.tzinfo else now
	rpo_hours = int(settings.rpo_threshold_hours or 24)
	today_key = now.strftime("%Y-%m-%d")

	latest = frappe.db.get_value(
		RUN_DOCTYPE,
		{},
		["backup_id", "created_utc", "local_status", "cloud_status", "windows_status"],
		order_by="created_utc desc",
	)
	if latest is None:
		key = f"missing_backup:{today_key}"
		if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
			_alert(
				"missing_backup",
				"",
				key,
				_("No successful backup within {0} hours.").format(rpo_hours),
			)
	else:
		backup_id, created_utc, local_status, cloud_status, windows_status = latest
		created = _parse_dt(created_utc)
		if created and (now_naive - created) > timedelta(hours=rpo_hours):
			key = f"missing_backup:{today_key}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"missing_backup",
					str(backup_id),
					key,
					_("No successful backup within {0} hours.").format(rpo_hours),
				)
		if local_status not in ("ok", "", None):
			key = f"backup_failed:{backup_id}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"backup_failed",
					str(backup_id),
					key,
					_("Backup {0} finished with status {1}.").format(backup_id, local_status),
				)
		if cloud_status in CLOUD_FAILURE_STATUSES:
			key = f"cloud_{cloud_status}:{backup_id}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"cloud_failed",
					str(backup_id),
					key,
					_("Cloud sync for backup {0} reported {1}.").format(backup_id, cloud_status),
				)
		if windows_status == "checksum_mismatch":
			key = f"windows_checksum:{backup_id}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"windows_checksum_mismatch",
					str(backup_id),
					key,
					_("External copy of backup {0} failed checksum verification.").format(backup_id),
				)
		elif windows_status in WINDOWS_FAILURE_STATUSES:
			key = f"windows_{windows_status}:{backup_id}"
			if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
				_alert(
					"windows_failed",
					str(backup_id),
					key,
					_("External copy of backup {0} reported {1}.").format(backup_id, windows_status),
				)

	due_days = int(settings.restore_test_due_days or 30)
	last_test = frappe.db.get_value(RESTORE_TEST_DOCTYPE, {}, "test_date", order_by="test_date desc")
	test_due = True
	if last_test:
		last_test_date = _parse_dt(last_test)
		if last_test_date and (now.date() - last_test_date.date()).days < due_days:
			test_due = False
	if test_due:
		week_key = now.strftime("%G-W%V")
		key = f"restore_test_overdue:{week_key}"
		if not frappe.db.exists(ALERT_DOCTYPE, {"dedupe_key": key}):
			_alert(
				"restore_test_overdue",
				"",
				key,
				_("No restore test recorded within {0} days.").format(due_days),
			)


def _row_dict(row: Any, fields: list[str]) -> dict[str, Any] | None:
	if not row:
		return None
	if isinstance(row, dict):
		return {field: row.get(field) for field in fields}
	return dict(zip(fields, row, strict=False))


@frappe.whitelist()  # type: ignore[untyped-decorator]
def get_backup_center_data() -> dict[str, Any]:
	"""Dashboard payload for the Backup Center page (System Manager only)."""
	_manager_only()
	settings = _settings()

	def _count(filters: dict[str, Any]) -> int:
		return int(frappe.db.count(RUN_DOCTYPE, filters))

	runs = frappe.get_all(
		RUN_DOCTYPE,
		fields=[
			"backup_id",
			"site",
			"created_utc",
			"created_local",
			"backup_type",
			"archive",
			"size_bytes",
			"sha256",
			"local_status",
			"cloud_status",
			"windows_status",
			"cloud_verified_at",
			"error",
		],
		order_by="created_utc desc",
		limit=30,
	)
	last_success_row = frappe.db.get_value(
		RUN_DOCTYPE, {"local_status": "ok"}, ["backup_id", "created_utc"], order_by="created_utc desc"
	)
	last_success = _row_dict(last_success_row, ["backup_id", "created_utc"])
	if last_success is not None:
		last_success["created_utc"] = str(last_success["created_utc"])
	last_restore_row = frappe.db.get_value(
		RESTORE_TEST_DOCTYPE,
		{},
		["test_id", "backup_id", "test_date", "overall_result"],
		order_by="test_date desc",
	)
	last_restore_test = _row_dict(last_restore_row, ["test_id", "backup_id", "test_date", "overall_result"])
	if last_restore_test is not None:
		last_restore_test["test_date"] = str(last_restore_test["test_date"])
	recent_failures = frappe.get_all(
		RUN_DOCTYPE,
		filters=[["local_status", "!=", "ok"], ["local_status", "!=", ""]],
		fields=["backup_id", "created_utc", "local_status", "error"],
		order_by="created_utc desc",
		limit=10,
	)
	enabled_value = settings.enabled
	return {
		"enabled": True if enabled_value is None else bool(int(enabled_value or 0)),
		"rpo_threshold_hours": int(settings.rpo_threshold_hours or 24),
		"restore_test_due_days": int(settings.restore_test_due_days or 30),
		"cloud_configured_hint": _(
			"Cloud sync is per store: run rclone config with your own Google account, then set DUKKAN_CLOUD_ENABLED=1"
		),
		"counts": {
			"runs": _count({}),
			"local_ok": _count({"local_status": "ok"}),
			"cloud_verified": _count({"cloud_status": "verified"}),
			"windows_verified": _count({"windows_status": "verified"}),
		},
		"last_success": last_success,
		"last_restore_test": last_restore_test,
		"recent_failures": recent_failures,
		"runs": runs,
	}
