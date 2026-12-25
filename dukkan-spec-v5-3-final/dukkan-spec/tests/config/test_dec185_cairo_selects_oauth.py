"""DEC-185: Cairo timezone, select lists, OAuth token connect and installer fixes."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages" / "rules-engine" / "src"))

from rules_engine import clock, options  # noqa: E402


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_clock_uses_cairo_business_dates_and_utc_instants() -> None:
    # 23:30 UTC on 30 April is already 02:30 Cairo on 1 May (EEST).
    moment = datetime(2026, 4, 30, 23, 30, tzinfo=UTC)
    assert clock.cairo_date(moment).isoformat() == "2026-05-01"
    assert clock.parse_utc("2026-12-25T00:30:00Z").tzinfo is not None
    # Naive input is treated as UTC, never host-local.
    assert clock.parse_utc("2026-12-25 00:30:00") == datetime(2026, 12, 25, 0, 30, tzinfo=UTC)
    assert clock.format_cairo("2026-12-25T00:30:00Z") == "2026-12-25 02:30"


def test_governed_select_lists_are_stable() -> None:
    assert "Cairo" in options.EGYPT_CITIES
    assert "Other" in options.EXPENSE_CATEGORIES
    assert "Damaged" in options.COUNT_REASONS


def test_setup_wizard_uses_country_and_city_selects() -> None:
    page = _read("apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html")
    controller = _read("apps/dukkan_guard/dukkan_guard/www/dukkan_setup.py")
    assert '<select id="city"' in page and '<select id="country"' in page
    assert "context.countries" in controller and "context.cities" in controller
    api = _read("apps/dukkan_guard/dukkan_guard/api.py")
    assert "Select a valid city." in api and "Select a valid country." in api


def test_ops_page_uses_selects_for_parties_categories_and_reasons() -> None:
    api = _read("apps/dukkan_guard/dukkan_guard/ops_api.py")
    js = _read("apps/dukkan_desk/dukkan_desk/public/js/dukkan_ops.js")
    assert '"customers": frappe.get_all(' in api
    assert '"expense_categories": list(EXPENSE_CATEGORIES)' in api
    assert '"count_reasons": list(COUNT_REASONS)' in api
    for cls in ("dukkan-ops-co-party", "dukkan-ops-ex-category", "dukkan-ops-ct-reason"):
        assert f'class="form-control {cls}"' in js
        assert f'<select class="form-control {cls}"' in js


def test_backup_center_shows_cairo_and_offers_token_oauth() -> None:
    js = _read("apps/dukkan_desk/dukkan_desk/public/js/dukkan_backup_center.js")
    assert "Africa/Cairo" in js
    assert "created_cairo" in js or "cairoTime" in js
    assert "cloud_connect_token" in js
    assert "bc-token" in js
    py = _read("apps/dukkan_guard/dukkan_guard/backup_center.py")
    agent = _read("scripts/wsl/backup-agent.sh")
    for action in ("cloud_connect_token", "cloud_list_folders"):
        assert f'"{action}"' in py
        assert f"{action})" in agent
    assert "access_token" not in py and "refresh_token" not in py
    assert "Africa/Cairo" in agent
    # rclone_cmd always targets the configured config file (first-run config
    # create must not fall back to ~/.config and lose the custom path).
    assert '"$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" "$@"' in agent
    # A hung rclone config create cannot block the single-threaded agent, and
    # an empty/failed folder listing still returns a valid JSON array.
    assert 'timeout 25 "$RCLONE_BIN" --config "$RCLONE_CONFIG_FILE" config create' in agent
    assert "folders_json='[]'" in agent


def test_timezone_pinned_in_containers_scripts_and_units() -> None:
    store = _read("infra/images/store/Dockerfile")
    local_api = _read("apps/local-api/Dockerfile")
    compose = _read("infra/compose/store.prod.yml")
    assert "ENV TZ=Africa/Cairo" in store and "/usr/share/zoneinfo/Africa/Cairo" in store
    assert "TZ=Africa/Cairo" in local_api and "/etc/localtime" in local_api
    assert compose.count("TZ: Africa/Cairo") >= 4
    for unit in (
        "scripts/wsl/dukkan-backup.service",
        "scripts/wsl/dukkan-cloud-sync.service",
        "scripts/wsl/dukkan-backup-agent.service",
    ):
        assert "Environment=TZ=Africa/Cairo" in _read(unit)
    assert "timedatectl set-timezone Africa/Cairo" in _read("scripts/wsl/install-linux-backup.sh")
    assert "BACKUP_TZ" in _read("scripts/wsl/restore-test.sh")
    assert "TZ=\"$BACKUP_TZ\" date +%Y-%m-%d" in _read("scripts/wsl/restore-test.sh")
    assert "TZ=\"$gfs_tz\"" in _read("scripts/wsl/backup-lib.sh")


def test_backup_center_health_uses_aware_utc_and_cairo_keys() -> None:
    source = _read("apps/dukkan_guard/dukkan_guard/backup_center.py")
    assert "now = now_utc()" in source
    assert "now_cairo = to_cairo(now)" in source
    assert "parse_utc(created_utc)" in source
    assert "cairo_today()" in source
    assert "format_cairo" in source


def test_installer_enforces_timezone_and_refreshes_changed_images() -> None:
    ps1 = _read("scripts/install.ps1")
    assert "function Set-StoreTimezone" in ps1
    assert "timedatectl set-timezone Africa/Cairo" in ps1
    assert "Egypt Standard Time" in ps1
    assert "Set-StoreTimezone" in ps1[ps1.index("function Install-Dukkan") :]
    assert ".images-version" in ps1
    assert "Get-FileHash" in ps1
    build = _read("scripts/build-installer.sh")
    assert "VERSION" in build and "$PAYLOAD/VERSION" in build


def test_setup_page_surfaces_server_and_http_errors() -> None:
    page = _read("apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html")
    assert "response.text()" in page
    assert "stripHtml" in page
    assert "HTTP " in page
