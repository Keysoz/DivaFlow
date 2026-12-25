"""First-run provisioning for a fresh Dukkan store (PROD-25).

The installer creates an empty ERPNext site, installs the Dukkan apps and calls
:func:`prepare_first_run`. The web wizard then creates the Company with the
owner's name and abbreviation, and :func:`apply_configuration` applies
``infra/erpnext-config/config.yaml`` and ``infra/erpnext-config/desk.yaml`` once
the wizard has committed.

Both are applied through the same REST scripts the rest of the project uses
(``apply.py`` and ``apply_desk.py``), so no rule or setting is duplicated here.
The desk layout must be applied on a fresh install: without the Dukkan,
Dukkan Reports and Dukkan Guard workspaces their desk routes 404.
It runs in an RQ worker, not in the web request: a first apply takes minutes and
the wizard must be able to show progress instead of timing out.

DEC-164: the status is stored in the database, not only in Redis. Every stack
start runs ``bench migrate`` from ``create-site.sh``, and Frappe clears the
cache there, so a Redis-only status reported "pending" for a finished site.
The same start used to reset ``setup_complete`` and send the owner back to the
wizard after every reboot.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime
from rules_engine import (
	LEGACY_WAREHOUSE_BASES,
	WAREHOUSE_SAMPLES,
	warehouse_docname,
)

CONFIG_STATUS_KEY = "dukkan_guard:config_status"
CONFIG_STATUS_TTL_SECONDS = 7 * 24 * 3600
STATUS_DOCTYPE = "Dukkan Setup Status"
SETUP_JOB_ID = "dukkan-setup-configuration"
DEFAULT_CONFIG = "/home/frappe/frappe-bench/infra/erpnext-config/config.yaml"
DEFAULT_APPLY = "/home/frappe/frappe-bench/infra/erpnext-config/apply.py"
DEFAULT_DESK_CONFIG = "/home/frappe/frappe-bench/infra/erpnext-config/desk.yaml"
DEFAULT_DESK_APPLY = "/home/frappe/frappe-bench/infra/erpnext-config/apply_desk.py"
DEFAULT_MIGRATE_RECORD_NAMES = "/home/frappe/frappe-bench/infra/erpnext-config/migrate_record_names.py"
DEFAULT_MIGRATE_UOM = "/home/frappe/frappe-bench/infra/erpnext-config/migrate_uom_arabic.py"
DEFAULT_URL = "http://frontend:8080"

# The workspaces apply_desk.py owns. Their absence means the desk layout has
# never been applied, whatever setup_complete says.
DUKKAN_WORKSPACES = ("Dukkan", "Dukkan Reports", "Dukkan Guard")
# Workspaces from before the Dukkan rebrand (DEC-169). An upgraded store has
# these until apply_desk.py creates the renamed workspaces.
LEGACY_DUKKAN_WORKSPACES = ("Dukkan Store", "Dukkan Reports", "Dukkan Guard")

# A pending or queued job that has not started in two minutes was dropped
# (worker down, wrong queue, Redis flushed). A running job gets 90 minutes:
# apply.py and apply_desk.py may each take 30.
STUCK_AFTER_SECONDS = {"pending": 120, "queued": 120, "running": 5400}

# Backoff between automatic retries, in minutes. After the last one the wizard
# stops re-queueing and points the owner at the repair shortcut instead of
# looping forever.
RETRY_DELAYS_MINUTES = (2, 5, 15, 30, 60)


def _config_path() -> Path:
	return Path(os.environ.get("DUKKAN_CONFIG_PATH", DEFAULT_CONFIG))


def _apply_path() -> Path:
	return Path(os.environ.get("DUKKAN_APPLY_PATH", DEFAULT_APPLY))


def _desk_config_path() -> Path:
	return Path(os.environ.get("DUKKAN_DESK_CONFIG_PATH", DEFAULT_DESK_CONFIG))


def _desk_apply_path() -> Path:
	return Path(os.environ.get("DUKKAN_DESK_APPLY_PATH", DEFAULT_DESK_APPLY))


def _migrate_record_names_path() -> Path:
	return Path(os.environ.get("DUKKAN_MIGRATE_RECORD_NAMES_PATH", DEFAULT_MIGRATE_RECORD_NAMES))


def _migrate_uom_path() -> Path:
	return Path(os.environ.get("DUKKAN_MIGRATE_UOM_PATH", DEFAULT_MIGRATE_UOM))


def _status_row() -> dict:
	"""Read the stored status row, tolerating a site that predates the doctype."""
	try:
		return frappe.db.get_singles_dict(STATUS_DOCTYPE) or {}
	except Exception:
		return {}


def _set_status(
	status: str,
	error: str = "",
	step: str = "",
	job_id: str | None = None,
) -> None:
	"""Record the configuration state.

	The database is the source of truth (DEC-164); the Redis copy is only a
	fast path for the wizard. A failure to write must not break the wizard, so
	it is logged and the request continues.
	"""
	now = now_datetime()
	message = (error or "")[:4000]
	try:
		values: dict[str, object] = {
			"status": status,
			"step": step or "",
			"error": message,
			"updated_at": now,
		}
		if job_id:
			values["job_id"] = job_id
		if status == "running":
			values["started_at"] = now
		if status in ("ok", "partial", "failed", "stuck"):
			values["finished_at"] = now
		for fieldname, value in values.items():
			frappe.db.set_single_value(STATUS_DOCTYPE, fieldname, value)
		frappe.db.commit()
	except Exception:
		# The wizard stays usable; the error log is best-effort on purpose.
		with contextlib.suppress(Exception):
			frappe.log_error(title="Dukkan setup status", message=frappe.get_traceback())
	frappe.cache.set_value(
		CONFIG_STATUS_KEY,
		{"status": status, "error": message, "step": step or "", "updated_at": str(now)},
		expires_in_sec=CONFIG_STATUS_TTL_SECONDS,
	)


def get_config_status() -> dict:
	"""Return the last config run for the wizard and the installer.

	Reads the database first: the Redis key is cleared by ``bench migrate``,
	which ``create-site.sh`` runs on every stack start.
	"""
	row = _status_row()
	if row.get("status"):
		return {
			"status": row.get("status"),
			"error": row.get("error") or "",
			"step": row.get("step") or "",
			"updated_at": str(row.get("updated_at") or ""),
			"job_id": row.get("job_id") or "",
			"retry_count": int(row.get("retry_count") or 0),
		}
	value = frappe.cache.get_value(CONFIG_STATUS_KEY)
	if not value:
		return {
			"status": "pending",
			"error": "",
			"step": "",
			"updated_at": "",
			"job_id": "",
			"retry_count": 0,
		}
	return value


def _has_dukkan_workspaces() -> bool:
	"""True when the desk layout (current or pre-rebrand) already exists."""
	return any(
		all(frappe.db.exists("Workspace", name) for name in names)
		for names in (DUKKAN_WORKSPACES, LEGACY_DUKKAN_WORKSPACES)
	)


def _has_company() -> bool:
	"""True once the setup wizard (or an import) has created a Company."""
	if _configured_company() is not None:
		return True
	return bool(frappe.db.get_all("Company", fields=["name"], limit=1))


def _configured_company():
	"""The site's default Company, or None before the wizard creates one."""
	name = frappe.db.get_single_value("Global Defaults", "default_company")
	if not name or not frappe.db.exists("Company", str(name)):
		return None
	return frappe.get_doc("Company", str(name))


# Frappe v16's ``frappe.is_setup_complete()`` reads these two rows, not
# ``System Settings.setup_complete``. On a store with only Administrator (no
# cashier yet) the ``frappe`` row stayed 0, ``bench migrate`` reset the single
# back to 0 and the owner was sent through the setup wizard again (DEC-168).
SETUP_COMPLETE_APPS = ("frappe", "erpnext")


def mark_setup_complete() -> None:
	"""Mark the site as set up where Frappe and ERPNext actually look.

	Idempotent; callers commit. ``InstalledApplications.update_versions()``
	keeps a row already at 1, so ``bench migrate`` no longer clears the flag.
	"""
	frappe.db.set_single_value("System Settings", "setup_complete", 1)
	for app in SETUP_COMPLETE_APPS:
		frappe.db.set_value(
			"Installed Application",
			{"app_name": app},
			"is_setup_complete",
			1,
		)


def _status_is_stale(state: dict, seconds: int) -> bool:
	"""A status with no timestamp is stale: it predates the durable record."""
	updated = state.get("updated_at")
	if not updated:
		return True
	try:
		then = get_datetime(updated)
	except Exception:
		return True
	return (now_datetime() - then).total_seconds() >= seconds


def ensure_site_defaults() -> None:
	"""Set the language and country defaults a bare site lacks.

	A site created with ``bench new-site`` has no ``System Settings.language``;
	without it Frappe's address rendering fails with an unbound locale value.
	Arabic is the site default because Arabic is primary (docs/19): cashiers and
	store staff start RTL, and each user can switch to English per profile.
	Egypt and EGP are the store's defaults (DEC-20).
	"""
	if not frappe.db.get_single_value("System Settings", "language"):
		frappe.db.set_single_value("System Settings", "language", "ar")
	if not frappe.db.get_single_value("System Settings", "country"):
		frappe.db.set_single_value("System Settings", "country", "Egypt")
	frappe.db.set_single_value("System Settings", "date_format", "dd-mm-yyyy")
	frappe.db.set_single_value("System Settings", "time_format", "HH:mm")
	frappe.db.set_single_value("Global Defaults", "country", "Egypt")
	frappe.db.set_single_value("Global Defaults", "default_currency", "EGP")
	# DEC-154: report company filters default from the "company" user
	# default, which a bare site never gets; mirror the Global Default.
	company = frappe.db.get_single_value("Global Defaults", "default_company")
	if company and not frappe.defaults.get_global_default("company"):
		frappe.defaults.set_global_default("company", company)
	frappe.db.commit()


def ensure_erpnext_fixtures() -> bool:
	"""Install ERPNext's setup fixtures (warehouse types, UOMs, item groups).

	``bench new-site --install-app erpnext`` does not run them; the ERPNext
	setup wizard does. Without the ``Transit`` warehouse type, creating the
	first Company fails.
	"""
	if frappe.db.exists("Warehouse Type", "Transit"):
		return False
	from erpnext.setup.setup_wizard.operations import install_fixtures

	install_fixtures.install(country="Egypt")
	frappe.db.commit()
	return True


def seed_translations() -> int:
	"""Insert the Arabic records before the wizard renders.

	The full config is applied after setup, but the wizard itself needs its
	Arabic strings first: Arabic is primary and the page is RTL.
	"""
	import yaml

	path = _config_path()
	if not path.is_file():
		frappe.throw(f"Configuration file not found: {path}")
	config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
	count = 0
	for record in config.get("records", []):
		if record.get("doctype") != "Translation":
			continue
		match = record.get("match") or {}
		if match.get("language") != "ar":
			continue
		source = match.get("source_text")
		translated = (record.get("set") or {}).get("translated_text")
		if not source or not translated:
			continue
		existing = frappe.db.get_value("Translation", {"language": "ar", "source_text": source}, "name")
		if existing:
			frappe.db.set_value("Translation", existing, "translated_text", translated)
		else:
			frappe.get_doc(
				{
					"doctype": "Translation",
					"language": "ar",
					"source_text": source,
					"translated_text": translated,
				}
			).insert(ignore_permissions=True)
		count += 1
	frappe.db.commit()
	return count


def cleanup_stale_user_timezones() -> dict:
	"""Reset stale per-user timezone overrides to the System Settings zone (DEC-183).

	A fresh ERPNext site seeds Administrator/Guest with ``Asia/Kolkata`` in both
	``User.time_zone`` and ``tabDefaultValue``. Those overrides beat
	``System Settings.time_zone`` (``Africa/Cairo`` here), so invoice and stock
	posting times drift by hours. Idempotent: rows already on the system zone
	are left untouched, and a second run reports zero changes.
	"""
	# The store policy is a single business timezone; never follow a drifted
	# System Settings value or a per-user override (DEC-185).
	target = "Africa/Cairo"
	if frappe.db.get_single_value("System Settings", "time_zone") != target:
		frappe.db.set_single_value("System Settings", "time_zone", target)
	users = frappe.db.get_all(
		"User",
		filters={"time_zone": ["not in", [target, ""]]},
		fields=["name"],
		limit_page_length=0,
	)
	for row in users:
		frappe.db.set_value("User", row.name, "time_zone", target, update_modified=False)
	defaults = frappe.db.get_all(
		"DefaultValue",
		filters={"defkey": "time_zone", "defvalue": ["!=", target]},
		fields=["name", "parent"],
		limit_page_length=0,
	)
	for row in defaults:
		frappe.db.set_value("DefaultValue", row.name, "defvalue", target, update_modified=False)
	if users or defaults:
		frappe.db.commit()
		for row in users:
			try:
				frappe.defaults.clear_cache(row.name)
			except Exception:  # pragma: no cover - cache is best-effort
				pass
	return {"time_zone": target, "users": len(users), "defaults": len(defaults)}


def prepare_first_run() -> dict:
	"""Prepare a site for the wizard (idempotent on every stack start).

	``create-site.sh`` runs this on every ``docker compose up``. A configured
	site must keep ``setup_complete`` and its configuration status: resetting
	them reopened the wizard after every reboot and made a finished install
	report "pending" (DEC-164).
	"""
	translations = seed_translations()
	# DEC-183: runs on every stack start, so an upgraded store sheds the
	# Asia/Kolkata Administrator/Guest overrides without a manual step.
	timezone_cleanup = cleanup_stale_user_timezones()
	ensure_site_defaults()
	fixtures = ensure_erpnext_fixtures()
	company = _configured_company()
	# DEC-170: this runs from the one-shot `create-site` job before the web
	# services start, so the REST migration script cannot run here (no
	# `frontend` hostname yet). Queue it for the worker that starts as soon as
	# create-site completes; the worker retries until the API is reachable.
	# `apply_configuration` still runs it synchronously before config, and the
	# installer repair path does too once the stack is up.
	if company:
		migration = _enqueue_record_names_migration(company.name, company.abbr)
		uom_migration = _enqueue_uom_migration()
	else:
		migration = {"status": "skipped"}
		uom_migration = {"status": "skipped"}

	# DEC-168: `bench migrate` ran just before this and recomputed
	# Installed Application from the live users/company. A single-operator
	# store has no non-Administrator System User, so Frappe reset the site to
	# "not set up" and reopened its wizard. A site that already has a Company
	# and the Dukkan workspaces is configured; restore both flags.
	if _has_dukkan_workspaces() and _has_company():
		mark_setup_complete()

	if frappe.db.get_single_value("System Settings", "setup_complete"):
		if get_config_status()["status"] == "pending" and _has_dukkan_workspaces():
			# Upgrade from a build that only kept the status in Redis: the
			# layout is in place, so the site is configured.
			_set_status("ok", step="existing-install")
		frappe.db.commit()
		return {
			"translations": translations,
			"timezone_cleanup": timezone_cleanup,
			"fixtures_installed": fixtures,
			"setup_complete": 1,
			"status": "already_configured",
			"record_names": migration["status"],
			"uom_migration": uom_migration["status"],
		}

	# A new site is not "set up" until the owner finishes the wizard; ERPNext may
	# otherwise send /app to its own setup wizard first.
	frappe.db.set_single_value("System Settings", "setup_complete", 0)
	frappe.db.commit()
	frappe.clear_cache()
	_set_status("pending")
	return {
		"translations": translations,
		"timezone_cleanup": timezone_cleanup,
		"fixtures_installed": fixtures,
		"setup_complete": 0,
		"status": "pending",
		"record_names": migration["status"],
		"uom_migration": uom_migration["status"],
	}


def ensure_api_credentials() -> dict:
	"""Generate the Administrator API key used by the config job.

	The plaintext secret is written only to ``site_config.json`` (mode 600 in the
	sites volume); it is never logged or returned by an endpoint. Re-running is a
	no-op while the stored key still matches the user, so a resumed installer does
	not invalidate credentials a queued job is already using.
	"""
	from frappe.core.doctype.user.user import generate_keys
	from frappe.installer import update_site_config

	stored_key = frappe.conf.get("dukkan_api_key")
	stored_secret = frappe.conf.get("dukkan_api_secret")
	current_key = frappe.db.get_value("User", "Administrator", "api_key")
	if stored_key and stored_secret and current_key == stored_key:
		return {"status": "unchanged"}

	keys = generate_keys("Administrator")
	update_site_config("dukkan_api_key", keys["api_key"])
	update_site_config("dukkan_api_secret", keys["api_secret"])
	frappe.db.commit()
	return {"status": "ok"}


def _run_script(
	script: Path,
	arguments: list[str],
	env: dict[str, str],
	timeout: int,
	label: str,
) -> tuple[subprocess.CompletedProcess[str] | None, str]:
	"""Run one config script in the worker; return it and any failure message.

	A timeout is returned as a failure message so the caller records the step
	that failed. The caller owns the status write.

	The commit is mandatory (DEC-167): the script talks to ERPNext over HTTP on
	its own database connection, so any row this worker still holds uncommitted
	blocks it. A Windows install failed with MariaDB 1205 on POS Profile because
	``_ensure_sample_warehouse`` left its Warehouse/Company rows open and
	``POS Profile.on_update()`` scans ``tabDefaultValue`` while clearing
	``is_pos``.
	"""
	frappe.db.commit()
	try:
		completed = subprocess.run(
			[sys.executable, str(script), *arguments],
			env=env,
			capture_output=True,
			text=True,
			timeout=timeout,
			check=False,
		)
	except subprocess.TimeoutExpired:
		return None, f"{label} timed out after {timeout // 60} minutes."
	return completed, ""


def _apply_env() -> dict[str, str] | None:
	"""Environment for the config scripts, or None when the API key is absent.

	The scripts authenticate with the Administrator API key/secret stored in
	``site_config.json``; the admin password is never passed or logged.
	"""
	api_key = frappe.conf.get("dukkan_api_key")
	api_secret = frappe.conf.get("dukkan_api_secret")
	if not (api_key and api_secret):
		return None
	env = os.environ.copy()
	env.update(
		{
			"ERPNEXT_URL": os.environ.get("DUKKAN_APPLY_URL", DEFAULT_URL),
			"ERPNEXT_API_KEY": str(api_key),
			"ERPNEXT_API_SECRET": str(api_secret),
		}
	)
	return env


def _run_record_names_migration(company: str = "", abbr: str = "") -> dict:
	"""Rename legacy English operational records to their Arabic names (DEC-170).

	Runs before ``config.yaml`` on existing and fresh installs; the migration
	is idempotent and skips warehouse/company work when the wizard has not
	created a Company yet. Failures are returned and logged explicitly by the
	caller instead of being swallowed.
	"""
	script = _migrate_record_names_path()
	if not script.is_file():
		message = f"Record-name migration script not found: {script}"
		frappe.log_error(title="Dukkan record names", message=message)
		return {"status": "failed", "error": message}
	env = _apply_env()
	if env is None:
		message = "Dukkan API credentials are missing; run dukkan_guard.setup.ensure_api_credentials."
		frappe.log_error(title="Dukkan record names", message=message)
		return {"status": "failed", "error": message}
	arguments = ["--apply"]
	if company and abbr:
		arguments.extend(["--company", company, "--abbr", abbr])
	run, error = _run_script(script, arguments, env, 900, "Record names")
	if run is None or run.returncode != 0:
		tail = _failure_tail(run, error or "Record-name migration failed.")
		frappe.log_error(
			title="Dukkan record names",
			message=f"migrate_record_names.py failed\n\n{tail}",
		)
		return {"status": "failed", "error": tail}
	return {"status": "ok", "output": (run.stdout or "").strip()[-4000:]}


RECORD_NAMES_JOB_ID = "dukkan-record-names-migration"
_TRANSIENT_MIGRATION_ERRORS = (
	"name resolution",
	"Connection refused",
	"urlopen error",
	"timed out",
	"503",
	"502",
	"QueryDeadlockError",
)


def migrate_record_names_job(company: str = "", abbr: str = "") -> dict:
	"""RQ job: run the DEC-170 migration once the web services are reachable.

	The first tries happen while frontend/backend are still starting after
	``create-site``; transient connection errors retry briefly before failing
	explicitly so the job stays visible in RQ's failed registry.
	"""
	import time

	for attempt in range(5):
		result = _run_record_names_migration(company, abbr)
		if result["status"] == "ok":
			return result
		error = str(result.get("error") or "")
		if attempt == 4 or not any(marker in error for marker in _TRANSIENT_MIGRATION_ERRORS):
			frappe.throw(f"Record-name migration failed: {error or 'see the error log'}")
		time.sleep(3)
	return result


def _enqueue_record_names_migration(company: str, abbr: str) -> dict:
	"""Queue the record-name migration (DEC-170) after create-site succeeds."""
	try:
		frappe.enqueue(
			"dukkan_guard.setup.migrate_record_names_job",
			queue="long",
			timeout=900,
			job_id=RECORD_NAMES_JOB_ID,
			deduplicate=True,
			company=company,
			abbr=abbr,
		)
	except Exception as exc:
		message = f"Could not queue record-name migration: {exc}"
		frappe.log_error(title="Dukkan record names", message=message)
		return {"status": "failed", "error": message}
	return {"status": "queued"}


def _run_uom_migration() -> dict:
	"""Rename legacy Dozen/Nos UOM records to دستة/قطعة (DEC-183).

	Runs before ``config.yaml`` so the Arabic UOM records in the config update
	the renamed records instead of creating duplicates beside the legacy ones.
	Idempotent; failures are returned and logged explicitly by the caller.
	"""
	script = _migrate_uom_path()
	if not script.is_file():
		message = f"UOM migration script not found: {script}"
		frappe.log_error(title="Dukkan UOM migration", message=message)
		return {"status": "failed", "error": message}
	env = _apply_env()
	if env is None:
		message = "Dukkan API credentials are missing; run dukkan_guard.setup.ensure_api_credentials."
		frappe.log_error(title="Dukkan UOM migration", message=message)
		return {"status": "failed", "error": message}
	run, error = _run_script(script, ["--apply"], env, 900, "UOM migration")
	if run is None or run.returncode != 0:
		tail = _failure_tail(run, error or "UOM migration failed.")
		frappe.log_error(
			title="Dukkan UOM migration",
			message=f"migrate_uom_arabic.py failed\n\n{tail}",
		)
		return {"status": "failed", "error": tail}
	return {"status": "ok", "output": (run.stdout or "").strip()[-4000:]}


UOM_JOB_ID = "dukkan-uom-migration"


def migrate_uom_job() -> dict:
	"""RQ job: run the DEC-183 UOM migration once the web services are reachable."""
	import time

	for attempt in range(5):
		result = _run_uom_migration()
		if result["status"] == "ok":
			return result
		error = str(result.get("error") or "")
		if attempt == 4 or not any(marker in error for marker in _TRANSIENT_MIGRATION_ERRORS):
			frappe.throw(f"UOM migration failed: {error or 'see the error log'}")
		time.sleep(3)
	return result


def _enqueue_uom_migration() -> dict:
	"""Queue the UOM migration (DEC-183) after create-site succeeds."""
	try:
		frappe.enqueue(
			"dukkan_guard.setup.migrate_uom_job",
			queue="long",
			timeout=900,
			job_id=UOM_JOB_ID,
			deduplicate=True,
		)
	except Exception as exc:
		message = f"Could not queue UOM migration: {exc}"
		frappe.log_error(title="Dukkan UOM migration", message=message)
		return {"status": "failed", "error": message}
	return {"status": "queued"}


@frappe.whitelist()
def migrate_legacy_uom_field_values(updates: str | list[dict] | None = None) -> dict:
	"""Update non-Link UOM text values during the DEC-183 UOM migration.

	``Item.custom_price_uom`` is a Select field, not a Link, so ``rename_doc``
	does not rewrite its stored values. The migration script calls this
	endpoint with the exact items to update; direct ``db.set_value`` avoids
	running Item save hooks (price sync / opening stock) during the migration.
	"""
	frappe.only_for("System Manager")
	if isinstance(updates, str):
		updates = frappe.parse_json(updates) or []
	allowed = {"دستة", "قطعة"}
	updated: list[str] = []
	for row in updates or []:
		if not isinstance(row, dict):
			continue
		item_code = str(row.get("item_code") or "").strip()
		target = str(row.get("new_value") or "").strip()
		if not item_code or target not in allowed:
			continue
		if not frappe.db.exists("Item", item_code):
			continue
		current = str(frappe.db.get_value("Item", item_code, "custom_price_uom") or "")
		if current == target:
			continue
		frappe.db.set_value(
			"Item",
			item_code,
			"custom_price_uom",
			target,
			update_modified=False,
		)
		updated.append(item_code)
	if updated:
		frappe.db.commit()
		frappe.clear_cache(doctype="Item")
	return {"updated": updated}


def _ensure_sample_warehouse(company: str, abbr: str) -> str:
	"""Point the sample-retention warehouse at a dedicated Arabic Samples warehouse.

	ERPNext's setup defaults leave ``sample_retention_warehouse`` on the
	main warehouse, and the selling controller then refuses every sale
	from it ("Cannot sell item ... from Sample Retention Warehouse").
	Sales must come from Stores, so samples get their own leaf warehouse
	(DEC-153). DEC-170 renames the warehouse to ``عينات``; a legacy
	``Samples - {abbr}`` record still present before the migration is
	adopted instead of duplicated. Idempotent; only repoints when unset or
	equal to the company's default warehouse.
	"""
	name = warehouse_docname(WAREHOUSE_SAMPLES, abbr)
	legacy = warehouse_docname(LEGACY_WAREHOUSE_BASES[WAREHOUSE_SAMPLES], abbr)
	target = name
	if not frappe.db.exists("Warehouse", name):
		if frappe.db.exists("Warehouse", legacy):
			target = legacy
		else:
			parent = (
				frappe.db.get_value(
					"Warehouse",
					{"company": company, "is_group": 1, "warehouse_name": "All Warehouses"},
					"name",
				)
				or ""
			)
			frappe.get_doc(
				{
					"doctype": "Warehouse",
					"warehouse_name": WAREHOUSE_SAMPLES,
					"company": company,
					"parent_warehouse": parent or None,
					"is_group": 0,
				}
			).insert(ignore_permissions=True)
	current = frappe.db.get_value("Company", company, "sample_retention_warehouse")
	default_warehouse = frappe.db.get_value("Company", company, "default_warehouse")
	if current != target and (not current or current == default_warehouse):
		frappe.db.set_value("Company", company, "sample_retention_warehouse", target)
	# Never leak these writes to a caller that then runs a config script on
	# another connection (DEC-167).
	frappe.db.commit()
	return target


def _failure_tail(run: subprocess.CompletedProcess[str] | None, fallback: str) -> str:
	"""The last lines a script printed, for the wizard and the error log."""
	if run is None:
		return fallback
	return (run.stderr or run.stdout or "").strip()[-4000:] or fallback


def apply_configuration(company: str, abbr: str) -> dict:
	"""Apply ``config.yaml`` then ``desk.yaml`` for the wizard's identity.

	Run by an RQ worker after ``complete_setup`` commits. Idempotent: a retry
	after a partial run only adds what is missing.

	The two steps are independent (DEC-164). A failure in ``apply.py`` used to
	return before ``apply_desk.py``, which left every Dukkan workspace at 404 on
	a fresh store; the desk layout now runs either way and the status records
	which step failed.
	"""
	_set_status("running", step="prepare")
	cleanup_stale_user_timezones()
	ensure_api_credentials()
	_ensure_sample_warehouse(company, abbr)
	if not frappe.defaults.get_global_default("company"):
		frappe.defaults.set_global_default("company", company)

	config_path, apply_path = _config_path(), _apply_path()
	desk_config_path, desk_apply_path = _desk_config_path(), _desk_apply_path()
	missing = [
		str(path)
		for path in (config_path, apply_path, desk_config_path, desk_apply_path)
		if not path.is_file()
	]
	if missing:
		message = f"Configuration files not found: {', '.join(missing)}"
		_set_status("failed", message, step="prepare")
		frappe.log_error(title="Dukkan setup configuration", message=message)
		return {"status": "failed", "error": message, "step": "prepare"}

	env = _apply_env()
	if env is None:
		message = "Dukkan API credentials are missing; run dukkan_guard.setup.ensure_api_credentials."
		_set_status("failed", message, step="prepare")
		frappe.log_error(title="Dukkan setup configuration", message=message)
		return {"status": "failed", "error": message, "step": "prepare"}

	failures: dict[str, str] = {}
	config_run = None

	migration = _run_record_names_migration(company, abbr)
	if migration["status"] != "ok":
		failures["migration"] = migration.get("error") or "Record-name migration failed."
	else:
		uom_migration = _run_uom_migration()
		if uom_migration["status"] != "ok":
			failures["uom_migration"] = uom_migration.get("error") or "UOM migration failed."
		else:
			config_run, error = _run_script(
				apply_path,
				[
					"--config",
					str(config_path),
					"--apply",
					"--strict",
					"--company",
					company,
					"--abbr",
					abbr,
				],
				env,
				1800,
				"Configuration",
			)
			if config_run is None or config_run.returncode != 0:
				tail = _failure_tail(config_run, error or "Configuration failed.")
				failures["config"] = tail
				frappe.log_error(
					title="Dukkan setup configuration",
					message=f"apply.py failed\n\n{tail}",
				)

	_set_status("running", step="desk")
	desk_run, error = _run_script(
		desk_apply_path,
		["--config", str(desk_config_path), "--apply"],
		env,
		1800,
		"Desk layout",
	)
	if desk_run is None or desk_run.returncode != 0:
		tail = _failure_tail(desk_run, error or "Desk layout failed.")
		failures["desk"] = tail
		frappe.log_error(
			title="Dukkan setup configuration",
			message=f"apply_desk.py failed\n\n{tail}",
		)

	if not failures:
		_set_status("ok", step="done")
		frappe.logger("dukkan_guard").info(
			"Dukkan configuration applied for %s (%s): %s",
			company,
			abbr,
			((config_run.stdout if config_run else "") + (desk_run.stdout or "")).strip()[-2000:],
		)
		return {"status": "ok", "step": "done"}

	message = "\n\n".join(failures.values())[-4000:]
	if "migration" in failures or "uom_migration" in failures:
		step = "migration"
	elif "config" in failures:
		step = "config"
	else:
		step = "desk"
	status = "failed" if len(failures) >= 2 else "partial"
	_set_status(status, message, step=step)
	return {"status": status, "error": message, "step": step}


def repair_desk_layout_if_configured() -> dict:
	"""Apply the desk layout on every install, upgrade and repair (idempotent).

	The Windows installer runs this after the stack is up and before the
	wizard. ``desk.yaml`` never references the Company, so the layout can be
	applied before setup completes (DEC-164). It is deliberately *not* skipped
	when the workspaces already exist: an upgrade keeps the old Custom HTML
	Block script and sidebar otherwise, hiding new dashboard tiles (DEC-165).
	``apply_desk.py`` only writes differences, so a no-op run is cheap.
	"""
	desk_config_path, desk_apply_path = _desk_config_path(), _desk_apply_path()
	missing = [str(path) for path in (desk_config_path, desk_apply_path) if not path.is_file()]
	if missing:
		message = f"Desk layout files not found: {', '.join(missing)}"
		frappe.log_error(title="Dukkan desk repair", message=message)
		return {"status": "failed", "error": message}

	ensure_api_credentials()
	env = _apply_env()
	if env is None:
		message = "Dukkan API credentials are missing; run dukkan_guard.setup.ensure_api_credentials."
		frappe.log_error(title="Dukkan desk repair", message=message)
		return {"status": "failed", "error": message}

	# DEC-170: every installer/repair run migrates legacy English records to
	# their Arabic names before refreshing the desk layout. The stack is up at
	# this point (the create-site job cannot reach the REST API itself).
	company = _configured_company()
	if company:
		migration = _run_record_names_migration(company.name, company.abbr)
		if migration["status"] != "ok":
			return {
				"status": "failed",
				"error": migration.get("error") or "Record-name migration failed.",
			}
		uom_migration = _run_uom_migration()
		if uom_migration["status"] != "ok":
			return {
				"status": "failed",
				"error": uom_migration.get("error") or "UOM migration failed.",
			}

	desk_run, error = _run_script(
		desk_apply_path,
		["--config", str(desk_config_path), "--apply"],
		env,
		1800,
		"Desk layout",
	)
	if desk_run is None:
		return {"status": "failed", "error": error}
	if desk_run.returncode != 0:
		tail = (desk_run.stderr or desk_run.stdout or "").strip()[-4000:]
		frappe.log_error(
			title="Dukkan desk repair",
			message=f"apply_desk.py exited {desk_run.returncode}\n\n{tail}",
		)
		return {"status": "failed", "error": tail}

	frappe.logger("dukkan_guard").info(
		"Dukkan desk layout repaired: %s", (desk_run.stdout or "").strip()[-2000:]
	)
	return {"status": "ok"}


def recover_stuck_configuration(state: dict | None = None) -> dict:
	"""Re-queue the configuration when the wizard's job never ran.

	The wizard polls this every couple of seconds. If the site is set up but
	the job is still pending/queued after two minutes, it is queued again with
	a stable RQ job id, so a dropped enqueue heals itself instead of leaving
	the owner on a spinner forever (DEC-164). Retries back off and stop after
	``RETRY_DELAYS_MINUTES`` so a broken worker does not loop.
	"""
	state = state or get_config_status()
	status = state.get("status")
	if status not in STUCK_AFTER_SECONDS:
		return state
	if not frappe.db.get_single_value("System Settings", "setup_complete"):
		return state
	if not _status_is_stale(state, STUCK_AFTER_SECONDS[status]):
		return state

	row = _status_row()
	retries = int(row.get("retry_count") or 0)
	if retries >= len(RETRY_DELAYS_MINUTES):
		return {
			**state,
			"status": "stuck",
			"error": _(
				"Automatic retries stopped. Run Dukkan Repair from the desktop or ask support to repair the store."
			),
		}

	last_retry = row.get("last_retry_at")
	if last_retry:
		try:
			waited = (now_datetime() - get_datetime(str(last_retry))).total_seconds()
		except Exception:
			waited = RETRY_DELAYS_MINUTES[retries] * 60
		if waited < RETRY_DELAYS_MINUTES[retries] * 60:
			return state

	company = _configured_company()
	if company is None:
		return state

	frappe.db.set_single_value(STATUS_DOCTYPE, "retry_count", retries + 1)
	frappe.db.set_single_value(STATUS_DOCTYPE, "last_retry_at", now_datetime())
	frappe.db.commit()
	_set_status("queued", step="config")
	try:
		job = frappe.enqueue(
			"dukkan_guard.setup.apply_configuration",
			queue="long",
			company=company.name,
			abbr=company.abbr,
			timeout=1800,
			job_id=SETUP_JOB_ID,
			deduplicate=True,
		)
	except Exception as exc:
		_set_status("failed", str(exc), step="enqueue")
		frappe.log_error(title="Dukkan setup retry", message=str(exc))
		return get_config_status()
	_set_status("queued", step="config", job_id=str(getattr(job, "id", "") or ""))
	return get_config_status()


def repair() -> dict:
	"""Synchronously repair an install: credentials, desk layout, configuration.

	Run by the installer and by the desktop "Dukkan Repair" shortcut, which has
	no HTTP timeout. Idempotent: it only applies what is missing or failed.
	"""
	ensure_api_credentials()
	desk = repair_desk_layout_if_configured()
	company = _configured_company()
	if company is None:
		return {
			"desk": desk,
			"config": {"status": "skipped", "reason": "no company yet"},
			"status": get_config_status(),
		}
	config: dict | None = None
	if get_config_status()["status"] != "ok" or not _has_dukkan_workspaces():
		config = apply_configuration(company.name, company.abbr)
	return {"desk": desk, "config": config, "status": get_config_status()}


def diagnose() -> dict:
	"""Everything a support engineer needs in one call, with no arguments."""
	company = _configured_company()
	return {
		"status": get_config_status(),
		"setup_complete": int(frappe.db.get_single_value("System Settings", "setup_complete") or 0),
		"company": (
			{"name": company.name, "abbr": company.abbr, "company_name": company.company_name}
			if company
			else None
		),
		"workspaces": {name: bool(frappe.db.exists("Workspace", name)) for name in DUKKAN_WORKSPACES},
		"files": {
			"config": _config_path().is_file(),
			"apply": _apply_path().is_file(),
			"desk_config": _desk_config_path().is_file(),
			"desk_apply": _desk_apply_path().is_file(),
			"record_names": _migrate_record_names_path().is_file(),
			"uom_migration": _migrate_uom_path().is_file(),
		},
		"credentials": bool(frappe.conf.get("dukkan_api_key") and frappe.conf.get("dukkan_api_secret")),
	}
