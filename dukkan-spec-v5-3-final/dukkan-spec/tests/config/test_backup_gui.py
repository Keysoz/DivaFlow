"""DEC-181: Backup Center GUI cloud setup via the host backup agent.

The GUI is the control layer; the host agent is the only executor. These
contracts pin the allowlist on both sides, the no-secrets boundary, the
compose bind mount, and the installer/rootfs packaging of the agent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "scripts/wsl/backup-agent.sh"
UNIT = ROOT / "scripts/wsl/dukkan-backup-agent.service"
BC = ROOT / "apps/dukkan_guard/dukkan_guard/backup_center.py"
DESK_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_backup_center.js"
SETTINGS = (
    ROOT
    / "apps/dukkan_guard/dukkan_guard/dukkan_guard/doctype/dukkan_backup_settings"
    / "dukkan_backup_settings.json"
)

EXPECTED_ACTIONS = {
    "cloud_connect_start",
    "cloud_connect_poll",
    "cloud_connect_paste",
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


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_agent_and_python_allowlists_match() -> None:
    agent = _read(AGENT)
    for action in EXPECTED_ACTIONS:
        assert re.search(rf"^\s*{re.escape(action)}\)", agent, re.M), action
    bc = _read(BC)
    for action in EXPECTED_ACTIONS:
        assert f'"{action}"' in bc, action
    # No other action may be executed: unknown actions get an error response.
    assert '"Unknown action."' in agent
    assert '"Unknown backup action"' in bc


def test_agent_never_leaks_credentials() -> None:
    agent = _read(AGENT)
    # Pasted codes/tokens are consumed in-process only.
    assert "unset pasted code" in agent
    assert "access_token" in agent  # the poll-side parse, host-local only
    bc = _read(BC)
    # The Frappe side never sees or stores tokens.
    assert "access_token" not in bc
    assert "refresh_token" not in bc
    assert "rclone.conf" not in bc
    # Responses/status cross the bridge only through the sanitised fields.
    assert "_sanitize_cloud_status" in bc
    assert "accounts.google.com" in bc


def test_agent_validates_before_executing() -> None:
    agent = _read(AGENT)
    assert "valid_folder" in agent and "valid_remote" in agent and "valid_int" in agent
    assert "jq -e" in agent
    # Single-instance guard so systemd + Windows task cannot both run it.
    assert "flock -n" in agent
    # Host paths are overridable for dev/testing, production defaults stay.
    assert "/opt/dukkan/backup-control" in agent
    assert "/etc/dukkan-backup/config.env" in agent
    assert "DUKKAN_RCLONE_CONFIG" in agent


def test_settings_doctype_has_cloud_mirrors() -> None:
    data = json.loads(_read(SETTINGS))
    fields = {f["fieldname"] for f in data["fields"]}
    assert {
        "cloud_enabled",
        "cloud_remote",
        "cloud_folder",
        "cloud_daily",
        "cloud_weekly",
        "cloud_monthly",
        "cloud_connected",
    } <= fields
    assert data["issingle"] == 1


def test_gui_wiring() -> None:
    js = _read(DESK_JS)
    for method in ("get_backup_cloud_status", "request_backup_cloud_action"):
        assert method in js
    for action in (
        "cloud_connect_start",
        "cloud_connect_paste",
        "cloud_save_settings",
        "cloud_test",
    ):
        assert action in js
    for label in ("Connect Google Drive", "Back up now", "Run cloud sync now"):
        assert f'__("{label}")' in js


def test_packaging_ships_agent() -> None:
    assert _read(UNIT).startswith("[Unit]")
    assert "backup-agent.sh" in _read(ROOT / "infra/images/wsl/Dockerfile")
    assert "dukkan-backup-agent.service" in _read(ROOT / "infra/images/wsl/Dockerfile")
    build = _read(ROOT / "scripts/build-installer.sh")
    assert "backup-agent.sh" in build and "dukkan-backup-agent.service" in build
    install_ps1 = _read(ROOT / "scripts/install.ps1")
    assert "Dukkan Backup Agent" in install_ps1
    assert "backup-control" in install_ps1
    compose = _read(ROOT / "infra/compose/store.prod.yml")
    assert "./backup-control:/opt/dukkan-backup-control" in compose
    # Only the backend service mounts the control dir.
    backend_section = compose.split("  backend:")[1].split("  websocket:")[0]
    assert "backup-control" in backend_section
    websocket_section = compose.split("  websocket:")[1].split("  scheduler:")[0]
    assert "backup-control" not in websocket_section
