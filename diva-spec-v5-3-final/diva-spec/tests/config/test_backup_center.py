"""TASK-E-17 Phase 5: Backup Center contracts (DEC-177/178)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BC = ROOT / "apps/diva_guard/diva_guard/backup_center.py"
DESK_JS = ROOT / "apps/diva_desk/diva_desk/public/js/diva_backup_center.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_doctypes_exist_and_are_system_manager_only() -> None:
    base = ROOT / "apps/diva_guard/diva_guard/diva_guard/doctype"
    for name in (
        "diva_backup_settings",
        "diva_backup_run",
        "diva_backup_restore_test",
        "diva_backup_alert",
    ):
        data = json.loads((base / name / f"{name}.json").read_text(encoding="utf-8"))
        roles = {perm["role"] for perm in data["permissions"]}
        assert roles == {"System Manager"}, name
        fields = {f["fieldname"] for f in data["fields"]}
        if name == "diva_backup_run":
            assert {"backup_id", "sha256", "cloud_status", "windows_status"} <= fields
            assert data["fields"][0]["unique"] == 1  # backup_id first + unique
        if name == "diva_backup_alert":
            assert "dedupe_key" in fields
    settings = json.loads(
        (base / "diva_backup_settings" / "diva_backup_settings.json").read_text(encoding="utf-8")
    )
    assert settings["issingle"] == 1


def test_import_is_idempotent_upsert_with_validation() -> None:
    src = _read(BC)
    assert "def import_manifest(" in src
    assert 'frappe.db.get_value(RUN_DOCTYPE, {"backup_id": backup_id}, "name")' in src
    assert "frappe.db.set_value(RUN_DOCTYPE, existing, values)" in src
    assert "_BACKUP_ID_RE" in src and "_SHA256_RE" in src and "_ARCHIVE_RE" in src
    # Manager gate uses roles (bench-execute Administrator bypass).
    assert '"System Manager" not in frappe.get_roles(user)' in src


def test_health_alerts_are_deduplicated_and_recorded() -> None:
    src = _read(BC)
    assert "def check_health" in src
    for kind in (
        "missing_backup",
        "backup_failed",
        "cloud_failed",
        "windows_checksum_mismatch",
        "restore_test_overdue",
    ):
        assert kind in src, kind
    assert "dedupe_key" in src and "frappe.db.exists(ALERT_DOCTYPE" in src
    hooks = _read(ROOT / "apps/diva_guard/diva_guard/hooks.py")
    assert "diva_guard.backup_center.check_health" in hooks


def test_dashboard_endpoint_is_manager_only_and_stage_specific() -> None:
    src = _read(BC)
    assert "def get_backup_center_data" in src
    assert '"cloud_verified": _count({"cloud_status": "verified"})' in src
    assert '"windows_verified": _count({"windows_status": "verified"})' in src
    assert '"local_ok": _count({"local_status": "ok"})' in src
    # No shell/filesystem escape hatches in the server module.
    for forbidden in ("os.system", "subprocess", "eval(", "exec("):
        assert forbidden not in src, forbidden


def test_desk_page_uses_shared_asset_and_translated_strings() -> None:
    page_js = _read(
        ROOT / "apps/diva_desk/diva_desk/diva_desk/page/diva_backup_center/diva_backup_center.js"
    )
    assert "/assets/diva_desk/js/diva_backup_center.js" in page_js
    js = _read(DESK_JS)
    assert "diva_guard.backup_center.get_backup_center_data" in js
    assert '__("Backup Center")' in js
    page = json.loads(
        (
            ROOT
            / "apps/diva_desk/diva_desk/diva_desk/page/diva_backup_center/diva_backup_center.json"
        ).read_text(encoding="utf-8")
    )
    assert page["roles"] == [{"role": "System Manager"}]


def test_scripts_import_best_effort_without_failing_the_backup() -> None:
    backup = _read(ROOT / "scripts/wsl/backup.sh")
    assert "import_manifest_file" in backup
    assert 'BACKUP_ROOT"/status/*.windows.json' in backup or "status/*.windows.json" in backup
    cloud = _read(ROOT / "scripts/wsl/cloud-sync.sh")
    assert "import_status_file" in cloud


def test_review_hardening_contracts_in_backup_center() -> None:
    src = _read(BC)
    # Windows BOM tolerance + strict staged-path/file-name validation.
    assert 'encoding="utf-8-sig"' in src
    assert "_MANIFEST_FILE_RE" in src and "_STATUS_FILE_RE" in src
    assert '_STAGING_DIR = Path("/tmp")' in src
    assert "Unexpected status path" in src
    # Alert coverage for all failure statuses, global failures and config errors.
    assert "CLOUD_FAILURE_STATUSES" in src and "WINDOWS_FAILURE_STATUSES" in src
    assert '"config_error"' in src
    assert '"sync_error"' in src and '"disk_unavailable"' in src
    assert "External backup sync reported {0}." in src
    assert "if latest is None:" in src  # alert even when no run was ever imported
    # The dashboard payload returns a dict for last_restore_test (the JS reads
    # .test_date / .overall_result, not a positional list).
    assert "def _row_dict" in src
    assert '"last_restore_test": last_restore_test' in src
    assert "last_restore_test = _row_dict(" in src
