"""First-run provisioning for a fresh Diva store (PROD-25).

The installer creates an empty ERPNext site, installs the Diva apps and calls
:func:`prepare_first_run`. The web wizard then creates the Company with the
owner's name and abbreviation, and :func:`apply_configuration` applies
``infra/erpnext-config/config.yaml`` and ``infra/erpnext-config/desk.yaml`` once
the wizard has committed.

Both are applied through the same REST scripts the rest of the project uses
(``apply.py`` and ``apply_desk.py``), so no rule or setting is duplicated here.
The desk layout must be applied on a fresh install: without the Diva Store,
Diva Reports and Diva Guard workspaces their desk routes 404.
It runs in an RQ worker, not in the web request: a first apply takes minutes and
the wizard must be able to show progress instead of timing out.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import frappe

CONFIG_STATUS_KEY = "diva_guard:config_status"
CONFIG_STATUS_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_CONFIG = "/home/frappe/frappe-bench/infra/erpnext-config/config.yaml"
DEFAULT_APPLY = "/home/frappe/frappe-bench/infra/erpnext-config/apply.py"
DEFAULT_DESK_CONFIG = "/home/frappe/frappe-bench/infra/erpnext-config/desk.yaml"
DEFAULT_DESK_APPLY = "/home/frappe/frappe-bench/infra/erpnext-config/apply_desk.py"
DEFAULT_URL = "http://frontend:8080"


def _config_path() -> Path:
	return Path(os.environ.get("DIVA_CONFIG_PATH", DEFAULT_CONFIG))


def _apply_path() -> Path:
	return Path(os.environ.get("DIVA_APPLY_PATH", DEFAULT_APPLY))


def _desk_config_path() -> Path:
	return Path(os.environ.get("DIVA_DESK_CONFIG_PATH", DEFAULT_DESK_CONFIG))


def _desk_apply_path() -> Path:
	return Path(os.environ.get("DIVA_DESK_APPLY_PATH", DEFAULT_DESK_APPLY))


def _set_status(status: str, error: str = "") -> None:
	frappe.cache.set_value(
		CONFIG_STATUS_KEY,
		{"status": status, "error": error[:4000]},
		expires_in_sec=CONFIG_STATUS_TTL_SECONDS,
	)


def get_config_status() -> dict:
	"""Return the last config run for the wizard and the installer."""
	value = frappe.cache.get_value(CONFIG_STATUS_KEY)
	if not value:
		return {"status": "pending", "error": ""}
	return value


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


def prepare_first_run() -> dict:
	"""Prepare a newly created site for the wizard (idempotent)."""
	translations = seed_translations()
	ensure_site_defaults()
	fixtures = ensure_erpnext_fixtures()
	# A new site is not "set up" until the owner finishes the wizard; ERPNext may
	# otherwise send /app to its own setup wizard first.
	frappe.db.set_single_value("System Settings", "setup_complete", 0)
	frappe.db.commit()
	frappe.clear_cache()
	_set_status("pending")
	return {
		"translations": translations,
		"fixtures_installed": fixtures,
		"setup_complete": 0,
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

	stored_key = frappe.conf.get("diva_api_key")
	stored_secret = frappe.conf.get("diva_api_secret")
	current_key = frappe.db.get_value("User", "Administrator", "api_key")
	if stored_key and stored_secret and current_key == stored_key:
		return {"status": "unchanged"}

	keys = generate_keys("Administrator")
	update_site_config("diva_api_key", keys["api_key"])
	update_site_config("diva_api_secret", keys["api_secret"])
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

	A timeout is recorded as a failure here so the wizard sees the state, and the
	caller stops before applying the next step.
	"""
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
		message = f"{label} timed out after {timeout // 60} minutes."
		_set_status("failed", message)
		frappe.log_error(title="Diva setup configuration", message=message)
		return None, message
	return completed, ""


def _apply_env() -> dict[str, str] | None:
	"""Environment for the config scripts, or None when the API key is absent.

	The scripts authenticate with the Administrator API key/secret stored in
	``site_config.json``; the admin password is never passed or logged.
	"""
	api_key = frappe.conf.get("diva_api_key")
	api_secret = frappe.conf.get("diva_api_secret")
	if not (api_key and api_secret):
		return None
	env = os.environ.copy()
	env.update(
		{
			"ERPNEXT_URL": os.environ.get("DIVA_APPLY_URL", DEFAULT_URL),
			"ERPNEXT_API_KEY": str(api_key),
			"ERPNEXT_API_SECRET": str(api_secret),
		}
	)
	return env


def _ensure_sample_warehouse(company: str, abbr: str) -> str:
	"""Point the sample-retention warehouse at a dedicated Samples warehouse.

		ERPNext's setup defaults leave ``sample_retention_warehouse`` on the
		main warehouse, and the selling controller then refuses every sale
		from it ("Cannot sell item ... from Sample Retention Warehouse").
		Sales must come from Stores, so samples get their own leaf warehouse
	(DEC-153). Idempotent; only repoints when unset or equal to the
	company's default warehouse.
	"""
	name = f"Samples - {abbr}"
	if not frappe.db.exists("Warehouse", name):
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
				"warehouse_name": "Samples",
				"company": company,
				"parent_warehouse": parent or None,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	current = frappe.db.get_value("Company", company, "sample_retention_warehouse")
	default_warehouse = frappe.db.get_value("Company", company, "default_warehouse")
	if current != name and (not current or current == default_warehouse):
		frappe.db.set_value("Company", company, "sample_retention_warehouse", name)
	return name


def apply_configuration(company: str, abbr: str) -> dict:
	"""Apply ``config.yaml`` then ``desk.yaml`` for the wizard's identity.

	Run by an RQ worker after ``complete_setup`` commits. Idempotent: a retry
	after a partial run only adds what is missing. The desk layout runs after the
	config so the Diva Store, Diva Reports and Diva Guard workspaces exist on a
	fresh install; their desk routes 404 without them.
	"""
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
		_set_status("failed", message)
		frappe.log_error(title="Diva setup configuration", message=message)
		return {"status": "failed", "error": message}

	env = _apply_env()
	if env is None:
		message = "Diva API credentials are missing; run diva_guard.setup.ensure_api_credentials."
		_set_status("failed", message)
		frappe.log_error(title="Diva setup configuration", message=message)
		return {"status": "failed", "error": message}
	_set_status("running")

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
	if config_run is None:
		return {"status": "failed", "error": error}
	if config_run.returncode != 0:
		tail = (config_run.stderr or config_run.stdout or "").strip()[-4000:]
		_set_status("failed", tail or "Configuration failed.")
		frappe.log_error(
			title="Diva setup configuration",
			message=f"apply.py exited {config_run.returncode}\n\n{tail}",
		)
		return {"status": "failed", "error": tail}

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
		_set_status("failed", tail or "Desk layout failed.")
		frappe.log_error(
			title="Diva setup configuration",
			message=f"apply_desk.py exited {desk_run.returncode}\n\n{tail}",
		)
		return {"status": "failed", "error": tail}

	_set_status("ok")
	frappe.logger("diva_guard").info(
		"Diva configuration applied for %s (%s): %s",
		company,
		abbr,
		((config_run.stdout or "") + (desk_run.stdout or "")).strip()[-2000:],
	)
	return {"status": "ok"}


def repair_desk_layout_if_configured() -> dict:
	"""Apply the desk layout to an already-configured site (upgrade path).

	A fresh install applies ``desk.yaml`` from the wizard, but
	``apply_configuration`` never runs again once ``setup_complete`` is 1. A site
	created by an older build would therefore keep returning 404 for
	``/desk/diva-store`` and ``/desk/diva-guard`` after an upgrade. The Windows
	installer calls this after the stack is up: it skips an unconfigured site
	(the wizard will apply everything) and is idempotent on a configured one.
	"""
	if not frappe.db.get_single_value("System Settings", "setup_complete"):
		return {"status": "skipped", "reason": "setup is not complete"}

	desk_config_path, desk_apply_path = _desk_config_path(), _desk_apply_path()
	missing = [str(path) for path in (desk_config_path, desk_apply_path) if not path.is_file()]
	if missing:
		message = f"Desk layout files not found: {', '.join(missing)}"
		frappe.log_error(title="Diva desk repair", message=message)
		return {"status": "failed", "error": message}

	ensure_api_credentials()
	env = _apply_env()
	if env is None:
		message = "Diva API credentials are missing; run diva_guard.setup.ensure_api_credentials."
		frappe.log_error(title="Diva desk repair", message=message)
		return {"status": "failed", "error": message}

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
			title="Diva desk repair",
			message=f"apply_desk.py exited {desk_run.returncode}\n\n{tail}",
		)
		return {"status": "failed", "error": tail}

	frappe.logger("diva_guard").info("Diva desk layout repaired: %s", (desk_run.stdout or "").strip()[-2000:])
	return {"status": "ok"}
