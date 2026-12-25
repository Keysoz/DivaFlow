"""DEC-184: daily local backup scheduling, Google Drive hardening, UI restore.

Contracts for the Linux systemd timers, the dev-host user timers, the
shared control-directory permissions, restore actions on both sides of the
agent bridge, and the Backup Center restore UI. The age private key must
never cross the bridge: restore actions carry only backup_id/target_site.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "scripts/wsl/backup-agent.sh"
BC = ROOT / "apps/dukkan_guard/dukkan_guard/backup_center.py"
DESK_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_backup_center.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_daily_timers_exist_and_match_windows_schedule() -> None:
    for name, cal in (("dukkan-backup", "02:00:00"), ("dukkan-cloud-sync", "02:30:00")):
        timer = _read(ROOT / f"scripts/wsl/{name}.timer")
        assert f"OnCalendar=*-*-* {cal}" in timer, name
        assert "Persistent=true" in timer, name
        service = _read(ROOT / f"scripts/wsl/{name}.service")
        assert "Type=oneshot" in service, name
        assert f"Unit={name}.service" in timer, name
    # Windows keeps owning execution there via Scheduled Tasks (install.ps1).
    install = _read(ROOT / "scripts/install.ps1")
    assert '"Dukkan Backup"' in install and "02:00" in install
    assert '"Dukkan Cloud Sync"' in install and "02:30" in install


def test_linux_and_dev_installers_ship_timers_and_fix_perms() -> None:
    linux = _read(ROOT / "scripts/wsl/install-linux-backup.sh")
    for unit in ("dukkan-backup-agent.service", "dukkan-backup.timer", "dukkan-cloud-sync.timer"):
        assert unit in linux, unit
    assert "2775" in linux and "backup-control/requests" in linux
    assert "DUKKAN_GOOGLE_CLIENT_ID" in linux
    dev = _read(ROOT / "scripts/wsl/install-dev-backup-timers.sh")
    assert "systemctl --user" in dev
    assert "dukkan-backup.timer" in dev and "02:00:00" in dev
    assert "infra/compose" in dev or "COMPOSE_DIR" in dev
    assert "2775" in dev


def test_agent_publishes_container_readable_files_and_tracks_failures() -> None:
    agent = _read(AGENT)
    # mktemp is 0600 root-owned; atomics must be opened to the container user.
    assert "chmod 664" in agent
    assert "2775" in agent
    # Failed jobs report "failed", never a false "done".
    assert "job-$name.exit" in agent and "JOB_EXIT_FILE" in agent
    assert "printf 'failed' >\"$STATE_DIR/job-$name.done\"" in agent
    assert 'for name in cloud_sync backup restore_test restore_production' in agent


def test_google_client_and_test_flow_hardening() -> None:
    agent = _read(AGENT)
    assert "google_client_id" in agent and "google_client_secret" in agent
    assert "client_id=$cid" in agent and "client_secret=$csecret" in agent
    # cloud_test must call the binary directly: timeout(1) cannot exec a
    # shell function (live-proven: "failed to run command 'rclone_cmd'").
    assert 'out="$(timeout 30 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" lsd' in agent
    cloud = _read(ROOT / "scripts/wsl/cloud-sync.sh")
    assert cloud.count('exec 8>"$LOCK_FILE"') == 1
    # Non-/opt installs must honour the explicit config path, not /etc only.
    for rel in ("scripts/wsl/cloud-sync.sh", "scripts/wsl/backup.sh"):
        assert "DUKKAN_BACKUP_CONFIG_ENV" in _read(ROOT / rel), rel


def test_restore_actions_validate_on_both_sides_without_keys() -> None:
    agent = _read(AGENT)
    assert "restore_test_run)" in agent and "restore_production_run)" in agent
    assert "valid_backup_id" in agent and "valid_target_site" in agent
    # The host key file is referenced by path only; its contents never cross.
    assert "AGE_PRIVATE_KEY_FILE" in agent
    assert "age-private.key" in agent
    bc = _read(BC)
    assert '"restore_test_run"' in bc and '"restore_production_run"' in bc
    assert "confirm_site" in bc and '!= "dukkan.local"' in bc
    assert "age-private" not in bc and "AGE-SECRET" not in bc
    assert "Restore test must target an isolated site" in bc


def test_restore_scripts_safety_order_and_recording() -> None:
    prod = _read(ROOT / "scripts/wsl/restore-production.sh")
    safety = prod.index('"$BACKUP_JOB_SCRIPT"')
    assert "safety backup" in prod
    assert safety < prod.index("compose stop")
    assert '"$AGE_BIN" -d -i "$PRIVATE_KEY"' in prod
    test = _read(ROOT / "scripts/wsl/restore-test.sh")
    assert "import_restore_test" in test
    assert 'record_result "Pass"' in test and 'record_result "Fail"' in test
    # Recording happens after verification, before PASS is printed.
    assert test.index('record_result "Pass"') < test.index("printf 'PASS:")


def test_gui_has_local_backup_and_restore_panels() -> None:
    js = _read(DESK_JS)
    for label in (
        "Local backup",
        "Back up now",
        "Restore",
        "Run restore test",
        "Restore production",
        "Restore test",
    ):
        assert f'__("{label}")' in js, label
    for action in ("restore_test_run", "restore_production_run", "cloud_job_poll"):
        assert action in js, action
    assert "bc-row-restore" in js and "bc-prod-confirm" in js
    assert "dukkan.local" in js
    # Polling watcher exists so long host jobs report completion in-page.
    assert "function pollJob" in js
