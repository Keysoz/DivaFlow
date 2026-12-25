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
import os
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import frappe  # type: ignore[import-not-found]
from frappe import _
from rules_engine.clock import (
	cairo_date,
	cairo_today,
	format_cairo,
	now_utc,
	parse_utc,
	to_cairo,
)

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


def _cairo_display(value: Any) -> str:
	"""Return an instant rendered in Africa/Cairo (empty when unparseable)."""
	return format_cairo(value)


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
			day_key = cairo_today()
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
			day_key = cairo_today()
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
				_parse_dt(payload.get("checked_at_utc")) or now_utc().replace(tzinfo=None)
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
		"test_date": str(payload.get("test_date") or cairo_today()),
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
	# Manifest timestamps are UTC; business day/week keys and restore-test
	# dates are Africa/Cairo (DEC-185). Never compare naive local against UTC.
	now = now_utc()
	now_cairo = to_cairo(now)
	rpo_hours = int(settings.rpo_threshold_hours or 24)
	today_key = now_cairo.strftime("%Y-%m-%d")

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
		created = parse_utc(created_utc)
		if created and (now - created) > timedelta(hours=rpo_hours):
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
		if last_test_date and (now_cairo.date() - last_test_date.date()).days < due_days:
			test_due = False
	if test_due:
		week_key = now_cairo.strftime("%G-W%V")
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


# --- Backup GUI host bridge (DEC-181) ---------------------------------------
# The Backup Center GUI talks to a root agent on the store host through a
# shared control directory. Requests are allowlisted JSON files; the agent
# executes and answers with response files + status.json. No shell command,
# path, or secret ever crosses this bridge: the Google token stays in
# rclone's host config, and this module only forwards validated fields.
_CONTROL_DIR_ENV = "DUKKAN_BACKUP_CONTROL_DIR"
CLOUD_ACTIONS = frozenset(
	{
		"cloud_connect_start",
		"cloud_connect_poll",
		"cloud_connect_paste",
		"cloud_connect_token",
		"cloud_list_folders",
		"cloud_disconnect",
		"cloud_save_settings",
		"cloud_test",
		"cloud_sync_now",
		"backup_now",
		"restore_test_run",
		"restore_production_run",
		"cloud_job_poll",
		"get_status",
	}
)
_MUTATING_ACTIONS = CLOUD_ACTIONS - {
	"cloud_job_poll",
	"get_status",
	"cloud_test",
	"cloud_connect_poll",
	"cloud_list_folders",
}
_REMOTE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")
_REQUEST_MAX_BYTES = 16384
_STATUS_MAX_BYTES = 65536


def _control_dir() -> Path:
	return Path(os.environ.get(_CONTROL_DIR_ENV) or "/opt/dukkan-backup-control")


def _audit_backup_action(action: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": _("Dukkan backup GUI action: {0} by {1}").format(action, frappe.session.user),
			"user": frappe.session.user,
			"full_name": frappe.session.user,
			"status": "Success",
		}
	).insert(ignore_permissions=True)


def _validate_cloud_payload(action: str, payload: Any) -> dict[str, Any]:
	if not isinstance(payload, dict):
		frappe.throw(_("Invalid backup request payload"))
	cleaned: dict[str, Any] = {}
	if action == "cloud_save_settings":
		if "enabled" in payload:
			if not isinstance(payload["enabled"], bool):
				frappe.throw(_("Invalid cloud enabled value"))
			cleaned["enabled"] = payload["enabled"]
		folder = payload.get("folder")
		if folder:
			if not isinstance(folder, str) or not _FOLDER_RE.match(folder) or ".." in folder:
				frappe.throw(_("Invalid Drive folder name"))
			cleaned["folder"] = folder
		remote = payload.get("remote")
		if remote:
			if not isinstance(remote, str) or not _REMOTE_RE.match(remote):
				frappe.throw(_("Invalid remote name"))
			cleaned["remote"] = remote
		for key in ("daily", "weekly", "monthly"):
			if key in payload and payload[key] is not None and payload[key] != "":
				value = payload[key]
				if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 365:
					frappe.throw(_("Retention values must be whole numbers between 0 and 365"))
				cleaned[key] = value
	elif action in ("cloud_connect_start", "cloud_connect_paste", "cloud_connect_token"):
		scope = payload.get("scope") or "drive.file"
		if scope not in ("drive.file", "drive"):
			frappe.throw(_("Invalid Drive scope"))
		cleaned["scope"] = scope
		remote = payload.get("remote")
		if remote:
			if not isinstance(remote, str) or not _REMOTE_RE.match(remote):
				frappe.throw(_("Invalid remote name"))
			cleaned["remote"] = remote
		if action == "cloud_connect_paste":
			token = payload.get("token")
			if not isinstance(token, str) or not token.strip() or len(token) > 4096:
				frappe.throw(_("Paste the code from the Google redirect page"))
			cleaned["token"] = token.strip()
		if action == "cloud_connect_token":
			token = payload.get("token")
			if not isinstance(token, str) or not token.strip() or len(token) > 8192:
				frappe.throw(_("Paste the Google OAuth token JSON"))
			cleaned["token"] = token.strip()
	elif action == "cloud_job_poll":
		job = payload.get("job") or "cloud_sync"
		if job not in ("cloud_sync", "backup", "restore_test", "restore_production"):
			frappe.throw(_("Invalid backup job"))
		cleaned["job"] = job
	elif action in ("restore_test_run", "restore_production_run"):
		backup_id = payload.get("backup_id")
		if not isinstance(backup_id, str) or not _BACKUP_ID_RE.match(backup_id):
			frappe.throw(_("Invalid backup ID"))
		cleaned["backup_id"] = backup_id
		if action == "restore_test_run":
			target = payload.get("target_site")
			if target:
				if not isinstance(target, str) or not re.match(r"^[a-z0-9][a-z0-9-]*$", target):
					frappe.throw(_("Invalid restore target site"))
				if target == "dukkan.local":
					frappe.throw(_("Restore test must target an isolated site, not production"))
				cleaned["target_site"] = target
			else:
				cleaned["target_site"] = f"restore-{backup_id.lower()}-{uuid.uuid4().hex[:6]}"
		else:
			# Production restore is destructive: the caller must type the exact
			# production site name. The agent re-checks it and takes a safety
			# backup before restoring (DEC-184).
			if payload.get("confirm_site") != "dukkan.local":
				frappe.throw(_("Type the site name to confirm production restore"))
			cleaned["confirm_site"] = "dukkan.local"
	return cleaned


def _control_request(action: str, payload: dict[str, Any], timeout: float = 25) -> dict[str, Any]:
	control = _control_dir()
	requests_dir = control / "requests"
	responses_dir = control / "responses"
	if not requests_dir.is_dir():
		return {
			"ok": False,
			"state": "agent_unavailable",
			"message": _(
				"Backup agent is not reachable yet. The Dukkan Backup Agent service must be running on the store host."
			),
		}
	request_id = uuid.uuid4().hex
	body = json.dumps({"action": action, "payload": payload})
	tmp_path = requests_dir / f".tmp-{request_id}.json"
	final_path = requests_dir / f"{request_id}.json"
	tmp_path.write_text(body, encoding="utf-8")
	try:
		tmp_path.chmod(0o664)
	except OSError:
		pass
	tmp_path.replace(final_path)
	response_path = responses_dir / f"{request_id}.json"
	deadline = time.time() + timeout
	while time.time() < deadline:
		if response_path.is_file():
			raw = response_path.read_bytes()[:_STATUS_MAX_BYTES]
			response_path.unlink(missing_ok=True)
			try:
				data = json.loads(raw.decode("utf-8"))
			except (UnicodeDecodeError, ValueError):
				return {"ok": False, "state": "error", "message": _("Invalid response from the backup agent")}
			if (
				not isinstance(data, dict)
				or data.get("schema") != 1
				or data.get("id") != request_id
				or data.get("action") != action
			):
				return {"ok": False, "state": "error", "message": _("Invalid response from the backup agent")}
			return data
		time.sleep(0.5)
	return {
		"ok": False,
		"state": "timeout",
		"message": _("Backup agent did not respond in time. Try again or check the Backup Agent service."),
	}


def _mirror_cloud_settings(values: dict[str, Any]) -> None:
	"""Best-effort mirror of host cloud settings onto the settings single."""
	try:
		settings = _settings()
		changed = False
		mapping = {
			"enabled": "cloud_enabled",
			"remote": "cloud_remote",
			"folder": "cloud_folder",
			"daily": "cloud_daily",
			"weekly": "cloud_weekly",
			"monthly": "cloud_monthly",
			"connected": "cloud_connected",
		}
		for source, field in mapping.items():
			if source in values and values[source] is not None:
				new_value = (
					int(values[source]) if field in ("cloud_enabled", "cloud_connected") else values[source]
				)
				if getattr(settings, field, None) != new_value:
					setattr(settings, field, new_value)
					changed = True
		if changed:
			settings.save(ignore_permissions=True)
	except Exception:  # mirror only; the host agent remains authoritative
		frappe.log_error(title="Backup cloud settings mirror", message="Failed to mirror cloud settings")


def _sanitize_cloud_status(data: Any) -> dict[str, Any] | None:
	if not isinstance(data, dict) or data.get("schema") != 1:
		return None
	cloud = data.get("cloud") if isinstance(data.get("cloud"), dict) else {}
	connect = cloud.get("connect") if isinstance(cloud.get("connect"), dict) else {}
	auth_url = connect.get("auth_url")
	if not (isinstance(auth_url, str) and auth_url.startswith("https://accounts.google.com/")):
		auth_url = None
	quota_raw = cloud.get("quota") if isinstance(cloud.get("quota"), dict) else None
	quota = None
	if quota_raw:
		quota = {
			key: (int(quota_raw[key]) if isinstance(quota_raw.get(key), int) else None)
			for key in ("free_bytes", "total_bytes", "used_bytes")
		}
	jobs_raw = data.get("jobs") if isinstance(data.get("jobs"), dict) else {}

	def _job(name: str) -> dict[str, Any]:
		job = jobs_raw.get(name) if isinstance(jobs_raw.get(name), dict) else {}
		state = job.get("state") if job.get("state") in ("idle", "running", "done", "failed") else "idle"
		started_at = str(job.get("started_at") or "")[:32]
		return {
			"state": state,
			"id": str(job.get("id") or "")[:64],
			"started_at": started_at,
			"started_at_cairo": _cairo_display(started_at),
			"message": str(job.get("message") or "")[:300],
		}

	def _int(value: Any, default: int) -> int:
		return int(value) if isinstance(value, int) and not isinstance(value, bool) else default

	local = data.get("local") if isinstance(data.get("local"), dict) else {}
	updated_at_utc = str(data.get("updated_at_utc") or "")[:32]
	connect_started = str(connect.get("started_at") or "")[:32]
	return {
		"updated_at_utc": updated_at_utc,
		"updated_at_cairo": _cairo_display(updated_at_utc),
		"cloud": {
			"enabled": bool(cloud.get("enabled")),
			"remote": str(cloud.get("remote") or "gdrive")[:32],
			"folder": str(cloud.get("folder") or "")[:64],
			"daily": _int(cloud.get("daily"), 7),
			"weekly": _int(cloud.get("weekly"), 4),
			"monthly": _int(cloud.get("monthly"), 3),
			"connected": bool(cloud.get("connected")),
			"connect": {
				"state": connect.get("state")
				if connect.get("state") in ("none", "pending", "failed", "timeout")
				else "none",
				"auth_url": auth_url,
				"message": str(connect.get("message") or "")[:300],
				"started_at": connect_started,
				"started_at_cairo": _cairo_display(connect_started),
			},
			"quota": quota,
		},
		"local": {
			"daily": _int(local.get("daily"), 14),
			"weekly": _int(local.get("weekly"), 8),
			"monthly": _int(local.get("monthly"), 12),
		},
		"jobs": {
			"cloud_sync": _job("cloud_sync"),
			"backup": _job("backup"),
			"restore_test": _job("restore_test"),
			"restore_production": _job("restore_production"),
		},
	}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def get_backup_cloud_status() -> dict[str, Any]:
	"""Host-agent cloud status for the Backup Center GUI (System Manager only)."""
	_manager_only()
	status_path = _control_dir() / "status.json"
	if not status_path.is_file():
		return {
			"agent_available": False,
			"message": _(
				"Backup agent is not reachable yet. The Dukkan Backup Agent service must be running on the store host."
			),
		}
	try:
		data = json.loads(status_path.read_bytes()[:_STATUS_MAX_BYTES].decode("utf-8"))
	except (OSError, UnicodeDecodeError, ValueError):
		return {"agent_available": False, "message": _("Backup agent status is invalid.")}
	cleaned = _sanitize_cloud_status(data)
	if cleaned is None:
		return {"agent_available": False, "message": _("Backup agent status is invalid.")}
	return {"agent_available": True, **cleaned}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def request_backup_cloud_action(action: str, payload: str | dict[str, Any] = "{}") -> dict[str, Any]:
	"""Run one allowlisted host-agent action (System Manager only)."""
	_manager_only()
	if action not in CLOUD_ACTIONS:
		frappe.throw(_("Unknown backup action"))
	if isinstance(payload, str):
		if len(payload) > _REQUEST_MAX_BYTES:
			frappe.throw(_("Invalid backup request payload"))
		try:
			parsed = json.loads(payload or "{}")
		except ValueError:
			frappe.throw(_("Invalid backup request payload"))
	else:
		parsed = payload
	cleaned = _validate_cloud_payload(action, parsed)
	timeout = (
		35
		if action == "cloud_connect_start"
		else 10
		if action == "cloud_connect_paste"
		else 25
	)
	result = _control_request(action, cleaned, timeout=timeout)
	if action in _MUTATING_ACTIONS:
		_audit_backup_action(action)
	if result.get("ok") and action in (
		"cloud_save_settings",
		"cloud_disconnect",
		"cloud_connect_poll",
		"cloud_connect_token",
	):
		status = get_backup_cloud_status()
		cloud = status.get("cloud") if status.get("agent_available") else None
		if isinstance(cloud, dict):
			_mirror_cloud_settings(
				{
					"enabled": cloud.get("enabled"),
					"remote": cloud.get("remote"),
					"folder": cloud.get("folder"),
					"daily": cloud.get("daily"),
					"weekly": cloud.get("weekly"),
					"monthly": cloud.get("monthly"),
					"connected": cloud.get("connected"),
				}
			)
		elif action == "cloud_disconnect":
			_mirror_cloud_settings({"enabled": False, "connected": False})
	return result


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
		last_success["created_cairo"] = _cairo_display(last_success["created_utc"])
	last_restore_row = frappe.db.get_value(
		RESTORE_TEST_DOCTYPE,
		{},
		["test_id", "backup_id", "test_date", "overall_result"],
		order_by="test_date desc",
	)
	last_restore_test = _row_dict(last_restore_row, ["test_id", "backup_id", "test_date", "overall_result"])
	if last_restore_test is not None:
		last_restore_test["test_date"] = str(last_restore_test["test_date"])
	for run in runs:
		if isinstance(run, dict):
			run["created_cairo"] = _cairo_display(run.get("created_utc")) or str(run.get("created_local") or "")
	recent_failures = frappe.get_all(
		RUN_DOCTYPE,
		filters=[["local_status", "!=", "ok"], ["local_status", "!=", ""]],
		fields=["backup_id", "created_utc", "local_status", "error"],
		order_by="created_utc desc",
		limit=10,
	)
	for failure in recent_failures:
		if isinstance(failure, dict):
			failure["created_cairo"] = _cairo_display(failure.get("created_utc"))
	enabled_value = settings.enabled
	return {
		"enabled": True if enabled_value is None else bool(int(enabled_value or 0)),
		"rpo_threshold_hours": int(settings.rpo_threshold_hours or 24),
		"restore_test_due_days": int(settings.restore_test_due_days or 30),
		"cloud_configured_hint": _(
			"Cloud sync is per store: connect your own Google account below; the token stays on the store host"
		),
		"cloud_settings": {
			"enabled": bool(int(getattr(settings, "cloud_enabled", 0) or 0)),
			"connected": bool(int(getattr(settings, "cloud_connected", 0) or 0)),
			"remote": getattr(settings, "cloud_remote", None) or "gdrive",
			"folder": getattr(settings, "cloud_folder", None) or "DukkanStore-Backups",
			"daily": int(getattr(settings, "cloud_daily", None) or 7),
			"weekly": int(getattr(settings, "cloud_weekly", None) or 4),
			"monthly": int(getattr(settings, "cloud_monthly", None) or 3),
		},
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
