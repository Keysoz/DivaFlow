"""Behaviour of the first-run status and recovery logic (DEC-164).

`apps/dukkan_guard/dukkan_guard/setup.py` runs inside Frappe, which is not installed
in this test environment. The existing contract tests only grep the source. A
Windows install showed the limit of that: `prepare_first_run` ran on every
`docker compose up`, reset `setup_complete` and the status, and the wizard
reported "pending" for a configured site.

This module imports the real `setup.py` with a small in-memory `frappe` stub and
exercises the behaviour: idempotent preparation, durable status, independent
config/desk steps, pre-wizard desk repair and the wizard's self-healing retry.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SETUP_PATH = (
    Path(__file__).resolve().parents[2] / "apps" / "dukkan_guard" / "dukkan_guard" / "setup.py"
)

DUKKAN_WORKSPACES = ("Dukkan", "Dukkan Reports", "Dukkan Guard")


class FakeDB:
    def __init__(self) -> None:
        self.singles: dict[str, dict[str, Any]] = {
            "System Settings": {"setup_complete": 0},
            "Global Defaults": {"default_company": None},
        }
        self.status: dict[str, Any] = {}
        self.companies: dict[str, dict[str, str]] = {}
        self.warehouses: set[str] = set()
        self.workspaces: set[str] = set()
        self.installed_apps: dict[str, dict[str, Any]] = {
            "frappe": {"app_name": "frappe", "is_setup_complete": 0},
            "erpnext": {"app_name": "erpnext", "is_setup_complete": 0},
        }
        self.commits = 0

    # -- singles -----------------------------------------------------------
    def get_single_value(self, doctype: str, fieldname: str) -> Any:
        return self.singles.get(doctype, {}).get(fieldname)

    def set_single_value(self, doctype: str, fieldname: str, value: Any) -> None:
        if doctype == "Dukkan Setup Status":
            self.status[fieldname] = value
            return
        self.singles.setdefault(doctype, {})[fieldname] = value

    def get_singles_dict(self, doctype: str) -> dict[str, Any]:
        if doctype == "Dukkan Setup Status":
            return dict(self.status)
        return {}

    # -- documents ---------------------------------------------------------
    def exists(self, doctype: str, name: str) -> bool:
        if doctype == "Workspace":
            return name in self.workspaces
        if doctype == "Company":
            return name in self.companies
        return doctype in ("Warehouse Type", "Warehouse")

    def get_value(self, doctype: str, filters: Any, fieldname: str = "name") -> Any:
        if doctype == "Company":
            company = self.companies.get(str(filters))
            return company.get(fieldname) if company else None
        if doctype == "Warehouse":
            return None
        return None

    def get_all(
        self, doctype: str, fields: Any = None, limit: int | None = None, **kwargs: Any
    ) -> list[Any]:
        if doctype == "Company":
            rows = [{"name": name} for name in self.companies]
            return rows[:limit] if limit else rows
        if doctype == "Installed Application":
            return [dict(row) for row in self.installed_apps.values()]
        return []

    def set_value(self, doctype: str, name: Any, fieldname: str, value: Any, **kwargs: Any) -> None:
        if doctype == "Installed Application":
            if isinstance(name, dict):
                matches = [
                    row
                    for row in self.installed_apps.values()
                    if all(row.get(key) == wanted for key, wanted in name.items())
                ]
            else:
                matches = [self.installed_apps[name]] if name in self.installed_apps else []
            for row in matches:
                row[fieldname] = value
            return
        if doctype == "Company" and name in self.companies:
            self.companies[name][fieldname] = value

    def commit(self) -> None:
        self.commits += 1


class FakeDefaults:
    def __init__(self) -> None:
        self.values: dict[str, str] = {"company": "Test Co"}

    def get_global_default(self, key: str) -> str | None:
        return self.values.get(key)

    def set_global_default(self, key: str, value: str) -> None:
        self.values[key] = value


class FakeCache:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def get_value(self, key: str) -> Any:
        return self.store.get(key)

    def set_value(self, key: str, value: Any, expires_in_sec: int | None = None) -> None:
        self.store[key] = value

    def delete_value(self, key: str) -> None:
        self.store.pop(key, None)


class FakeFrappe(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("frappe")
        self.db = FakeDB()
        self.conf: dict[str, str] = {
            "dukkan_api_key": "key",
            "dukkan_api_secret": "secret",
        }
        self.defaults = FakeDefaults()
        self.cache = FakeCache()
        self.now = datetime(2026, 12, 18, 10, 0, 0)
        self.enqueued: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.errors: list[dict[str, Any]] = []
        self.logs: list[str] = []
        self.cleared = 0

        self._ = lambda text: text
        self.throw = self._throw
        self.whitelist = lambda *args, **kwargs: lambda fn: fn
        self.parse_json = lambda value: (
            __import__("json").loads(value) if isinstance(value, str) else value
        )
        self.log_error = lambda **kwargs: self.errors.append(kwargs)
        self.get_traceback = lambda: "traceback"
        self.get_doc = self._get_doc
        self.logger = lambda name=None: types.SimpleNamespace(
            info=lambda message, *args: self.logs.append(message % args if args else message)
        )

    def _throw(self, message: str, exc: Any = None) -> None:
        raise RuntimeError(message)

    def _get_doc(self, doctype: Any, name: Any = None) -> Any:
        if doctype == "Company":
            values = self.db.companies[str(name)]
            return types.SimpleNamespace(
                name=str(name),
                abbr=values.get("abbr", ""),
                company_name=values.get("company_name", ""),
            )
        if isinstance(doctype, dict) and doctype.get("doctype") == "Warehouse":
            return types.SimpleNamespace(insert=lambda **kwargs: None)
        raise AssertionError(f"unexpected get_doc({doctype!r}, {name!r})")

    def enqueue(self, method: str, **kwargs: Any) -> Any:
        self.enqueued.append(((method,), kwargs))
        return types.SimpleNamespace(id="job-1")

    def clear_cache(self) -> None:
        self.cleared += 1
        self.cache.store.clear()


def parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:26], fmt)
        except ValueError:
            continue
    raise ValueError(f"unparseable datetime: {value!r}")


@pytest.fixture()
def setup_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Import the real setup.py against the in-memory frappe."""
    config = tmp_path / "config.yaml"
    config.write_text("records: []\n", encoding="utf-8")
    for name, content in (
        ("apply.py", "raise SystemExit(0)\n"),
        ("desk.yaml", "workspaces: []\n"),
        ("apply_desk.py", "raise SystemExit(0)\n"),
        ("migrate_record_names.py", "raise SystemExit(0)\n"),
        ("migrate_uom_arabic.py", "raise SystemExit(0)\n"),
    ):
        (tmp_path / name).write_text(content, encoding="utf-8")
    monkeypatch.setenv("DUKKAN_CONFIG_PATH", str(config))
    monkeypatch.setenv("DUKKAN_APPLY_PATH", str(tmp_path / "apply.py"))
    monkeypatch.setenv("DUKKAN_DESK_CONFIG_PATH", str(tmp_path / "desk.yaml"))
    monkeypatch.setenv("DUKKAN_DESK_APPLY_PATH", str(tmp_path / "apply_desk.py"))
    monkeypatch.setenv(
        "DUKKAN_MIGRATE_RECORD_NAMES_PATH", str(tmp_path / "migrate_record_names.py")
    )
    monkeypatch.setenv("DUKKAN_MIGRATE_UOM_PATH", str(tmp_path / "migrate_uom_arabic.py"))

    fake = FakeFrappe()
    utils = types.ModuleType("frappe.utils")
    utils.get_datetime = parse_datetime
    utils.now_datetime = lambda: fake.now
    fake.utils = utils

    monkeypatch.setitem(sys.modules, "frappe", fake)
    monkeypatch.setitem(sys.modules, "frappe.utils", utils)

    name = "dukkan_guard_setup_under_test"
    spec = importlib.util.spec_from_file_location(name, SETUP_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)

    module.fake = fake  # type: ignore[attr-defined]
    return module


def configured_site(module: Any) -> None:
    fake = module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 1
    fake.db.companies["Test Co"] = {"abbr": "TC", "company_name": "Test Co"}
    fake.db.singles["Global Defaults"]["default_company"] = "Test Co"
    fake.db.workspaces.update(DUKKAN_WORKSPACES)
    fake.db.status = {
        "status": "ok",
        "step": "done",
        "error": "",
        "retry_count": 0,
        "last_retry_at": None,
        "updated_at": fake.now - timedelta(hours=1),
    }


# --- prepare_first_run is idempotent on every stack start -------------------


def test_prepare_first_run_keeps_a_configured_site(setup_module: Any) -> None:
    configured_site(setup_module)
    result = setup_module.prepare_first_run()

    assert setup_module.fake.db.singles["System Settings"]["setup_complete"] == 1
    assert setup_module.get_config_status()["status"] == "ok"
    assert result["setup_complete"] == 1
    assert result["status"] == "already_configured"


def test_prepare_first_run_backfills_a_redis_only_status(setup_module: Any) -> None:
    """An install upgraded from a build that lost its status is still configured."""
    configured_site(setup_module)
    setup_module.fake.db.status = {}
    result = setup_module.prepare_first_run()

    assert result["status"] == "already_configured"
    status = setup_module.get_config_status()
    assert status["status"] == "ok"
    assert status["step"] == "existing-install"


def test_prepare_first_run_starts_a_new_site_unconfigured(setup_module: Any) -> None:
    fake = setup_module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    fake.db.workspaces.clear()
    result = setup_module.prepare_first_run()

    assert fake.db.singles["System Settings"]["setup_complete"] == 0
    assert all(row["is_setup_complete"] == 0 for row in fake.db.installed_apps.values())
    assert result["setup_complete"] == 0
    assert setup_module.get_config_status()["status"] == "pending"


def test_prepare_first_run_queues_record_migration_with_the_company(setup_module: Any) -> None:
    """create-site has no frontend hostname yet; the worker runs the REST migration."""
    configured_site(setup_module)
    result = setup_module.prepare_first_run()

    migration = [
        entry
        for entry in setup_module.fake.enqueued
        if entry[0] == ("dukkan_guard.setup.migrate_record_names_job",)
    ]
    assert len(migration) == 1
    kwargs = migration[0][1]
    assert kwargs["queue"] == "long"
    assert kwargs["job_id"] == setup_module.RECORD_NAMES_JOB_ID
    assert kwargs["deduplicate"] is True
    assert kwargs["company"] == "Test Co"
    assert kwargs["abbr"] == "TC"
    assert result["record_names"] == "queued"

    uom_migration = [
        entry
        for entry in setup_module.fake.enqueued
        if entry[0] == ("dukkan_guard.setup.migrate_uom_job",)
    ]
    assert len(uom_migration) == 1
    assert uom_migration[0][1]["job_id"] == setup_module.UOM_JOB_ID
    assert uom_migration[0][1]["deduplicate"] is True
    assert result["uom_migration"] == "queued"


def test_prepare_first_run_skips_record_migration_before_the_wizard(setup_module: Any) -> None:
    fake = setup_module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    fake.db.companies.clear()
    fake.db.singles["Global Defaults"]["default_company"] = None

    result = setup_module.prepare_first_run()

    assert fake.enqueued == []
    assert result["record_names"] == "skipped"
    assert result["uom_migration"] == "skipped"


def test_record_migration_job_succeeds_and_retries_transient_errors(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = iter(
        [
            {
                "status": "failed",
                "error": "urlopen error [Errno -3] Temporary failure in name resolution",
            },
            {"status": "ok", "output": "applied"},
        ]
    )
    monkeypatch.setattr(
        setup_module, "_run_record_names_migration", lambda company="", abbr="": next(outcomes)
    )
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    result = setup_module.migrate_record_names_job("Test Co", "TC")

    assert result["status"] == "ok"


def test_record_migration_job_failure_is_explicit(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        setup_module,
        "_run_record_names_migration",
        lambda company="", abbr="": {"status": "failed", "error": "Migration blocked"},
    )
    with pytest.raises(RuntimeError, match="Record-name migration failed: Migration blocked"):
        setup_module.migrate_record_names_job("Test Co", "TC")


# --- DEC-168: Frappe is_setup_complete() reads Installed Application -------


def simulate_migrate_reset(module: Any) -> None:
    """What ``bench migrate`` leaves on a store with only Administrator.

    ``InstalledApplications.update_versions`` sets erpnext=1 when a Company
    exists, leaves frappe=0 (no non-Administrator System User) and rewrites
    System Settings.setup_complete from the two rows.
    """
    fake = module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    fake.db.installed_apps["frappe"]["is_setup_complete"] = 0
    fake.db.installed_apps["erpnext"]["is_setup_complete"] = 1


def test_prepare_first_run_accepts_pre_rebrand_workspaces(setup_module: Any) -> None:
    """An upgraded store keeps its configured status until apply_desk renames the workspaces."""
    configured_site(setup_module)
    fake = setup_module.fake
    fake.db.workspaces.clear()
    fake.db.workspaces.update(("Dukkan Store", "Dukkan Reports", "Dukkan Guard"))
    simulate_migrate_reset(setup_module)

    result = setup_module.prepare_first_run()

    assert fake.db.singles["System Settings"]["setup_complete"] == 1
    assert fake.db.installed_apps["frappe"]["is_setup_complete"] == 1
    assert result["status"] == "already_configured"
    assert setup_module.get_config_status()["status"] == "ok"


def test_prepare_first_run_repairs_a_migrate_reset_configured_site(setup_module: Any) -> None:
    configured_site(setup_module)
    simulate_migrate_reset(setup_module)

    result = setup_module.prepare_first_run()

    fake = setup_module.fake
    assert fake.db.singles["System Settings"]["setup_complete"] == 1
    assert fake.db.installed_apps["frappe"]["is_setup_complete"] == 1
    assert fake.db.installed_apps["erpnext"]["is_setup_complete"] == 1
    assert result["setup_complete"] == 1
    assert result["status"] == "already_configured"
    assert setup_module.get_config_status()["status"] == "ok"


def test_migrate_reset_keeps_a_pending_status_configured(setup_module: Any) -> None:
    """A store with a Company and the workspaces must not be sent back to pending."""
    configured_site(setup_module)
    simulate_migrate_reset(setup_module)
    setup_module.fake.db.status = {}

    result = setup_module.prepare_first_run()

    assert result["status"] == "already_configured"
    status = setup_module.get_config_status()
    assert status["status"] == "ok"
    assert status["step"] == "existing-install"


def test_mark_setup_complete_writes_both_flags(setup_module: Any) -> None:
    setup_module.mark_setup_complete()

    fake = setup_module.fake
    assert fake.db.singles["System Settings"]["setup_complete"] == 1
    assert fake.db.installed_apps["frappe"]["is_setup_complete"] == 1
    assert fake.db.installed_apps["erpnext"]["is_setup_complete"] == 1


def test_workspaces_without_a_company_stay_unconfigured(setup_module: Any) -> None:
    """apply_desk runs before the wizard; an empty Company is not a finished setup."""
    fake = setup_module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    fake.db.workspaces.update(DUKKAN_WORKSPACES)
    simulate_migrate_reset(setup_module)

    result = setup_module.prepare_first_run()

    assert result["setup_complete"] == 0
    assert fake.db.installed_apps["frappe"]["is_setup_complete"] == 0
    assert fake.db.singles["System Settings"]["setup_complete"] == 0
    assert setup_module.get_config_status()["status"] == "pending"


# --- status is durable ------------------------------------------------------


def test_status_survives_a_cache_flush(setup_module: Any) -> None:
    fake = setup_module.fake
    setup_module._set_status("ok", step="done")
    fake.clear_cache()

    status = setup_module.get_config_status()
    assert status["status"] == "ok"
    assert status["step"] == "done"


def test_status_write_failure_is_logged_not_raised(setup_module: Any) -> None:
    fake = setup_module.fake

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("db down")

    fake.db.set_single_value = broken
    setup_module._set_status("failed", "boom", step="config")
    assert fake.errors
    assert fake.cache.get_value(setup_module.CONFIG_STATUS_KEY)["status"] == "failed"


# --- apply_configuration runs both steps independently ----------------------


def completed(returncode: int, output: str = "") -> Any:
    import subprocess

    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=output, stderr="")


def test_apply_configuration_runs_desk_even_when_config_fails(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        if label == "Configuration":
            return completed(1, "apply.py traceback"), ""
        return completed(0, "desk ok"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.apply_configuration("Test Co", "TC")

    assert calls == ["Record names", "UOM migration", "Configuration", "Desk layout"]
    assert result["status"] == "partial"
    assert result["step"] == "config"
    status = setup_module.get_config_status()
    assert status["status"] == "partial"
    assert status["step"] == "config"
    assert "apply.py traceback" in status["error"]


def test_apply_configuration_reports_ok_when_both_steps_pass(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        return completed(0, "ok"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.apply_configuration("Test Co", "TC")

    assert calls == ["Record names", "UOM migration", "Configuration", "Desk layout"]
    assert result["status"] == "ok"
    assert setup_module.get_config_status()["status"] == "ok"


def test_apply_configuration_stops_before_config_when_record_migration_fails(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Migration fails explicitly and config does not create duplicate records."""
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        if label == "Record names":
            return completed(2, "Migration blocked: legacy warehouses"), ""
        return completed(0, "desk ok"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.apply_configuration("Test Co", "TC")

    assert calls == ["Record names", "Desk layout"]
    assert result["status"] == "partial"
    assert result["step"] == "migration"
    assert "Migration blocked" in result["error"]


def test_apply_configuration_stops_before_config_when_uom_migration_fails(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        if label == "UOM migration":
            return completed(2, "UOM migration failed"), ""
        return completed(0, "ok"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.apply_configuration("Test Co", "TC")

    assert calls == ["Record names", "UOM migration", "Desk layout"]
    assert result["status"] == "partial"
    assert result["step"] == "migration"
    assert "UOM migration failed" in result["error"]


# --- desk layout exists before the wizard -----------------------------------


def test_desk_repair_migrates_record_names_when_configured(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        return completed(0, "applied"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    assert setup_module.repair_desk_layout_if_configured()["status"] == "ok"
    assert calls == ["Record names", "UOM migration", "Desk layout"]


def test_desk_repair_stops_when_record_migration_fails(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured_site(setup_module)
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        return completed(2, "Migration blocked: legacy warehouses"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.repair_desk_layout_if_configured()
    assert result["status"] == "failed"
    assert "Migration blocked" in result["error"]
    assert calls == ["Record names"]


def test_desk_layout_is_applied_before_setup_is_complete(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = setup_module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    fake.db.workspaces.clear()
    calls: list[str] = []

    def fake_run(script: Path, arguments: list[str], env: dict[str, str], timeout: int, label: str):
        calls.append(label)
        fake.db.workspaces.update(DUKKAN_WORKSPACES)
        return completed(0, "applied"), ""

    monkeypatch.setattr(setup_module, "_run_script", fake_run)
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    assert setup_module.repair_desk_layout_if_configured()["status"] == "ok"
    assert calls == ["Desk layout"]

    # DEC-165: a later installer/repair run re-applies even when the
    # workspaces exist, so upgrades receive new block scripts and sidebars.
    assert setup_module.repair_desk_layout_if_configured()["status"] == "ok"
    assert calls == ["Desk layout", "Desk layout"]


def test_desk_repair_failure_is_reported(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_module.fake.db.workspaces.clear()
    monkeypatch.setattr(setup_module, "_run_script", lambda *a, **k: (completed(2, "bad yaml"), ""))
    monkeypatch.setattr(setup_module, "ensure_api_credentials", lambda: {"status": "unchanged"})

    result = setup_module.repair_desk_layout_if_configured()
    assert result["status"] == "failed"
    assert "bad yaml" in result["error"]


# --- wizard self-healing -----------------------------------------------------


def stale_status(module: Any, status: str, minutes: int) -> None:
    module.fake.db.status = {
        "status": status,
        "step": "config",
        "error": "",
        "retry_count": 0,
        "last_retry_at": None,
        "updated_at": module.fake.now - timedelta(minutes=minutes),
    }


def test_stuck_job_is_requeued(setup_module: Any) -> None:
    configured_site(setup_module)
    stale_status(setup_module, "queued", minutes=10)

    state = setup_module.recover_stuck_configuration()

    assert state["status"] == "queued"
    assert len(setup_module.fake.enqueued) == 1
    method, kwargs = setup_module.fake.enqueued[0]
    assert method == ("dukkan_guard.setup.apply_configuration",)
    assert kwargs["queue"] == "long"
    assert kwargs["company"] == "Test Co"
    assert kwargs["abbr"] == "TC"
    assert kwargs["job_id"] == setup_module.SETUP_JOB_ID
    assert kwargs["deduplicate"] is True
    assert setup_module.fake.db.status["retry_count"] == 1


def test_fresh_job_is_not_requeued(setup_module: Any) -> None:
    configured_site(setup_module)
    stale_status(setup_module, "queued", minutes=0)
    setup_module.recover_stuck_configuration()
    assert setup_module.fake.enqueued == []


def test_running_job_gets_the_long_window(setup_module: Any) -> None:
    configured_site(setup_module)
    stale_status(setup_module, "running", minutes=30)
    setup_module.recover_stuck_configuration()
    assert setup_module.fake.enqueued == []


def test_retry_backs_off_and_then_stops(setup_module: Any) -> None:
    configured_site(setup_module)
    stale_status(setup_module, "queued", minutes=10)
    setup_module.fake.db.status["retry_count"] = 1
    setup_module.fake.db.status["last_retry_at"] = setup_module.fake.now - timedelta(minutes=1)

    state = setup_module.recover_stuck_configuration()
    assert setup_module.fake.enqueued == []
    assert state["status"] == "queued"

    setup_module.fake.db.status["retry_count"] = len(setup_module.RETRY_DELAYS_MINUTES)
    state = setup_module.recover_stuck_configuration()
    assert state["status"] == "stuck"
    assert setup_module.fake.enqueued == []


def test_unconfigured_site_is_never_requeued(setup_module: Any) -> None:
    fake = setup_module.fake
    fake.db.singles["System Settings"]["setup_complete"] = 0
    stale_status(setup_module, "pending", minutes=60)
    setup_module.recover_stuck_configuration()
    assert fake.enqueued == []


def test_ok_status_is_never_requeued(setup_module: Any) -> None:
    configured_site(setup_module)
    setup_module.recover_stuck_configuration()
    assert setup_module.fake.enqueued == []


# --- DEC-167: commit before crossing the subprocess boundary ----------------


def test_run_script_commits_before_starting_the_child(
    setup_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child talks to ERPNext on another connection; nothing may stay open.

    A Windows install failed with MariaDB 1205 (Lock wait timeout) on
    POS Profile because the worker held its Warehouse/Company rows and the
    ``company`` default uncommitted while apply.py posted over the REST API.
    """
    fake = setup_module.fake
    seen: dict[str, int] = {}

    def fake_subprocess_run(*args: Any, **kwargs: Any) -> Any:
        seen["commits"] = fake.db.commits
        return completed(0, "ok")

    monkeypatch.setattr(setup_module.subprocess, "run", fake_subprocess_run)
    before = fake.db.commits

    run, error = setup_module._run_script(Path("apply.py"), [], {}, 60, "Configuration")

    assert error == ""
    assert run is not None and run.returncode == 0
    assert seen["commits"] == before + 1


def test_ensure_sample_warehouse_commits_its_own_writes(setup_module: Any) -> None:
    """The helper must not leave a transaction open for its caller to leak."""
    configured_site(setup_module)
    fake = setup_module.fake
    before = fake.db.commits

    name = setup_module._ensure_sample_warehouse("Test Co", "TC")

    assert name == "عينات - TC"
    assert fake.db.commits > before
    assert fake.db.companies["Test Co"]["sample_retention_warehouse"] == name
