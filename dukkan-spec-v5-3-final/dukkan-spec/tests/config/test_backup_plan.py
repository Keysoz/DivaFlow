"""TASK-E-17 Phase 1 (DEC-177): encrypted backup + GFS retention contracts."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OWNER_RECIPIENT = "age1dj4jqwfsy8ud399uhn7ekndf73tmk970pj4es2v2jygy3xweruyq64f5q6"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _gfs(ids: list[str], daily: int, weekly: int, monthly: int) -> list[str]:
    script = (
        f'source "{ROOT}/scripts/wsl/backup-lib.sh"; '
        f'printf "%s\\n" {" ".join(ids)} | gfs_select_keep {daily} {weekly} {monthly}'
    )
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return [line for line in proc.stdout.splitlines() if line.strip()]


def test_gfs_union_keeps_daily_weekly_monthly_without_duplicates() -> None:
    ids = [
        "20261221T020000Z",  # Mon, newest
        "20261220T020000Z",
        "20261219T020000Z",
        "20261214T020000Z",  # previous ISO week
        "20261207T020000Z",  # week before
        "20261130T020000Z",  # previous month
        "20261102T020000Z",
        "20261015T020000Z",
    ]
    # ISO weeks: 2026-12-21 is Monday of week 52; 12-14..12-20 are week 51.
    keep = _gfs(ids, daily=2, weekly=2, monthly=2)
    assert keep[0] == ids[0]  # newest always kept
    assert "20261220T020000Z" in keep  # second daily + newest of week 51
    assert "20261214T020000Z" not in keep  # same ISO week as 12-20, not daily
    assert "20261130T020000Z" in keep  # newest of previous month
    assert "20261015T020000Z" not in keep  # outside every window
    assert len(keep) == len(set(keep))  # union, no duplicates


def test_gfs_never_drops_everything() -> None:
    keep = _gfs(["20261221T020000Z", "20260101T020000Z"], daily=1, weekly=0, monthly=0)
    assert keep == ["20261221T020000Z"]


def test_backup_script_encrypts_atomically_and_manifests_last() -> None:
    src = _read("scripts/wsl/backup.sh")
    assert 'bench --site "$SITE" backup --with-files' in src
    assert '"$AGE_BIN" -r "$RECIPIENT"' in src
    assert "sha256sum" in src
    assert "flock -n 9" in src
    # Archive is renamed into place before the manifest is written.
    assert src.index('mv "$TMP_ARCHIVE" "$FINAL_ARCHIVE"') < src.index(".manifest.json.tmp")
    # Retention uses the shared GFS helper and spares the newest archive.
    assert "gfs_select_keep" in src
    assert '"$id" = "$NEWEST"' in src
    # The recipient must be a well-formed age public key.
    assert "^age1[0-9a-z]{58}$" in src


def test_no_private_key_or_secrets_in_backup_scripts() -> None:
    for rel in (
        "scripts/wsl/backup.sh",
        "scripts/wsl/backup-lib.sh",
        "scripts/wsl/restore-test.sh",
        "infra/images/wsl/Dockerfile",
    ):
        src = _read(rel)
        assert "AGE-SECRET-KEY" not in src, rel
        assert "age-private" not in src or "restore-test" in rel, rel


def test_rootfs_ships_age_and_owner_public_recipient_only() -> None:
    dockerfile = _read("infra/images/wsl/Dockerfile")
    assert "age \\" in dockerfile or "\nage " in dockerfile or "        age \\" in dockerfile
    assert OWNER_RECIPIENT in dockerfile
    assert "backup.sh" in dockerfile and "restore-test.sh" in dockerfile
    assert "/srv/dukkan-backups" in dockerfile


def test_restore_test_targets_isolated_site_and_drops_it() -> None:
    src = _read("scripts/wsl/restore-test.sh")
    assert '"$AGE_BIN" -d -i "$PRIVATE_KEY"' in src
    assert "bench new-site" in src
    assert "bench drop-site" in src
    assert "--with-public-files" in src and "--with-private-files" in src
    # Passwords are read from the env file at runtime, never literals.
    assert 'DB_ROOT_PASSWORD="$(grep' in src
    assert "DB_ROOT_PASSWORD=root" not in src
    assert 'ADMIN_PASSWORD="$(grep' in src
    # Safety: never drop an existing/production site. Validate the target name,
    # refuse an existing site, and only mark CREATED after new-site succeeds.
    assert '[[ "$TARGET_SITE" =~ ^[a-z0-9][a-z0-9-]*$ ]]' in src
    assert '[ "$TARGET_SITE" != "$SOURCE_SITE" ]' in src
    assert 'test -e "/home/frappe/frappe-bench/sites/$TARGET_SITE"' in src
    assert src.index("bench new-site") < src.index("\nCREATED=1")
    assert "CREATED=1\n" not in src[: src.index("bench new-site")]


def test_backup_script_writes_status_before_import_and_prunes_statuses() -> None:
    src = _read("scripts/wsl/backup.sh")
    status_write = src.index('status/${BACKUP_ID}.local.json"')
    manifest_import = src.index('import_to_center "$MANIFEST_FILE"')
    assert status_write < manifest_import
    assert "status/*.cloud.json" in src and "status/*.windows.json" in src
    assert "jq -cn --arg p" in src  # no string-interpolated kwargs JSON
    assert "compose images -q backend" in src  # real image id, not a placeholder
    assert "status/${id}.cloud.json" in src  # retention prunes status files too


def test_cloud_sync_hardening_contracts() -> None:
    src = _read("scripts/wsl/cloud-sync.sh")
    assert "flock -n 8" in src
    assert "publish_status" in src and "write_status" in src and "import_status_to_center" in src
    # Status is written BEFORE it is imported, and failures are published too.
    assert src.index('write_status "$backup_id" "$fields"') < src.index(
        'import_status_to_center "$backup_id"'
    )
    assert src.count('publish_status "$backup_id" \'{"cloud_status":"failed"') >= 3
    assert "remote_hash SHA256" in src and "remote_hash MD5" in src
    assert "grep -E '^dukkan-backup-[0-9]{8}T[0-9]{6}Z\\.tar\\.age$'" in src
    assert '[[ "$QUOTA_FREE" =~ ^[0-9]+$ ]]' in src
    assert "sort -r" in src and "gfs_select_keep" in src
    assert '"${#KEEP_IDS[@]}" -gt 0' in src


def test_backup_job_ensures_stack_and_propagates_failure() -> None:
    src = _read("scripts/wsl/backup-job.sh")
    assert "start.sh" in src
    assert '"$BACKUP_SCRIPT"' in src
    assert 'exit "$code"' in src  # failures are never reported as success
    # Lock conflict: backup.sh takes a non-blocking flock and dies visibly.
    backup = _read("scripts/wsl/backup.sh")
    assert "flock -n 9" in backup
    assert "another backup is already running" in backup


def test_installer_registers_daily_backup_task() -> None:
    text = _read("scripts/install.ps1")
    seg = text[text.index('"Dukkan Backup"') - 2000 : text.index('"Dukkan Backup"') + 200]
    assert '-Argument "-d $script:Distro -u root -- /opt/dukkan/backup-job.sh"' in text
    assert '-TaskName "Dukkan Backup"' in text
    assert "-StartWhenAvailable" in seg  # missed runs catch up (Phase 2)
    assert "-Daily" in text and '"02:00"' in text
    assert "IgnoreNew" in text  # no overlapping runs
    # Uninstall removes the backup task as well.
    removal = text[text.index("function Remove-PersistentStartup") :]
    assert 'Unregister-ScheduledTask -TaskName "Dukkan Backup"' in removal[:600]


def test_installer_copies_backup_scripts_and_age_into_distro() -> None:
    text = _read("scripts/install.ps1")
    for name in (
        "backup-lib.sh",
        "backup.sh",
        "backup-job.sh",
        "restore-test.sh",
        "age",
        "age-recipient",
    ):
        assert f'Join-Path $script:Payload "{name}"' in text, name
    assert "/etc/dukkan-backup/config.env" in text
    # -Action Backup prefers the encrypted job when present.
    backup = text[text.index("function Backup-Dukkan") :]
    assert "test -x /opt/dukkan/backup-job.sh" in backup[:1200]
    assert "/opt/dukkan/backup-job.sh" in backup[:1200]


def test_build_installer_ships_backup_payload_and_checks_rootfs() -> None:
    build = _read("scripts/build-installer.sh")
    assert 'cp "$ROOT/scripts/wsl/backup-job.sh" "$PAYLOAD/backup-job.sh"' in build
    assert "backup-job.sh" in build[build.index("sha256sum install.ps1") :]
    assert "opt/dukkan/backup-job.sh" in build  # rootfs content check


def test_backup_sync_verifies_before_counting_and_never_fakes_success() -> None:
    src = _read("scripts/backup-sync.ps1")
    assert "Get-FileHash -LiteralPath $localArchive -Algorithm SHA256" in src
    assert "checksum_mismatch" in src
    assert "exit 4" in src and "exit 2" in src and "exit 3" in src
    # Retention only ever runs over the verified set and spares the newest.
    assert "$verified" in src
    assert "$id -eq $newest" in src
    assert "RetentionDaily = 14" in src
    # Distro copy-back of the Windows status for the Backup Center, for both
    # verified and failure statuses, and written without a BOM for Python.
    assert "windows.json" in src and "/srv/dukkan-backups/status/" in src
    assert "UTF8Encoding($false)" in src and "WriteAllText" in src
    assert "Record-Status" in src and "Copy-StatusToDistro" in src
    assert "checksum_mismatch" in src and "sync_error" in src
    # Manifest names/archive names are validated before being passed to WSL.
    assert "ManifestNamePattern" in src and "ArchiveNamePattern" in src
    assert "ConvertTo-WslQuoted" in src


def test_installer_registers_and_removes_backup_sync_task() -> None:
    text = _read("scripts/install.ps1")
    assert 'Register-ScheduledTask -TaskName "Dukkan Backup Sync"' in text
    assert '-Daily -At "03:00"' in text
    assert "backup-sync.ps1" in text
    assert "backup-sync.json" in text
    removal = text[text.index("function Remove-PersistentStartup") :]
    assert 'Unregister-ScheduledTask -TaskName "Dukkan Backup Sync"' in removal[:900]


def test_build_installer_ships_backup_sync() -> None:
    build = _read("scripts/build-installer.sh")
    assert 'cp "$ROOT/scripts/backup-sync.ps1" "$PAYLOAD/backup-sync.ps1"' in build
    assert "backup-sync.ps1" in build[build.index("sha256sum install.ps1") :]


def test_cloud_sync_is_per_store_opt_in_and_never_holds_credentials() -> None:
    src = _read("scripts/wsl/cloud-sync.sh")
    assert 'CLOUD_ENABLED="${DUKKAN_CLOUD_ENABLED:-0}"' in src  # disabled by default
    assert (
        '"cloud_status":"not_configured"' in src
        or '"cloud_status": "not_configured"' in src
        or "not_configured" in src
    )
    assert "rclone config" in src  # admin-run OAuth instructions, never a token here
    assert "AGE-SECRET" not in src and "client_secret" not in src.lower()


def test_cloud_sync_quota_first_copy_never_sync_and_retention_guards() -> None:
    src = _read("scripts/wsl/cloud-sync.sh")
    assert 'about "$CLOUD_REMOTE:"' in src  # quota via rclone about
    assert "insufficient_quota" in src
    assert "rclone_cmd copy" in src
    assert "rclone_cmd sync" not in src and "rclone_cmd move" not in src
    assert "gfs_select_keep" in src
    assert '"$id" = "$NEWEST_ID"' in src  # never delete newest cloud copy
    assert "CLOUD_DAILY:-7" in src and "CLOUD_WEEKLY:-4" in src and "CLOUD_MONTHLY:-3" in src


def test_installer_registers_cloud_task_and_ships_rclone() -> None:
    text = _read("scripts/install.ps1")
    assert 'Register-ScheduledTask -TaskName "Dukkan Cloud Sync"' in text
    assert "/opt/dukkan/cloud-sync.sh" in text
    assert "DUKKAN_CLOUD_ENABLED=0" in text  # opt-in default in seeded config.env
    removal = text[text.index("function Remove-PersistentStartup") :]
    assert 'Unregister-ScheduledTask -TaskName "Dukkan Cloud Sync"' in removal[:1200]
    build = _read("scripts/build-installer.sh")
    assert "cloud-sync.sh" in build[build.index("sha256sum install.ps1") :]
    assert "/usr/bin/rclone" in build  # extracted from rootfs for older distros
    dockerfile = _read("infra/images/wsl/Dockerfile")
    assert "rclone \\" in dockerfile


def test_restore_test_counts_rows_via_sql_not_frappe_db_count() -> None:
    src = _read("scripts/wsl/restore-test.sh")
    assert "execute frappe.db.count" not in src  # bogus-constant bug found in Phase 6
    assert "SELECT COUNT(*)" in src
    assert "chr(96)" in src  # backtick-safe identifier quoting inside double quotes
