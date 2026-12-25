"""Static contract for the six per-app Desk settings pages (DEC-127).

Frappe is not installed in this test environment, so the checks read the page
records, the client renderer and the server API. They exist to keep the pages
short-routed, read-only where promised, and unable to expose secrets.

Frappe stores a Page under its hyphenated route name but loads its script from
the **scrubbed** folder and file name (``dukkan-license-settings`` ->
``dukkan_license_settings``). The guard page is named ``dukkan-guard-config``
because ``dukkan-guard-settings`` would collide with the Dukkan Guard Settings
DocType route.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE_DIR = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "dukkan_desk" / "page"
SETTINGS_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_settings.js"
API = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "app_settings.py"

PAGES = {
    "dukkan_guard_config": ("dukkan-guard-config", "dukkan-guard"),
    "dukkan_license_settings": ("dukkan-license-settings", "dukkan-license"),
    "dukkan_telegram_settings": ("dukkan-telegram-settings", "dukkan-telegram"),
    "dukkan_settings": ("dukkan-settings", "dukkan"),
    "dukkan_reports_settings": ("dukkan-reports-settings", "dukkan-reports"),
    "dukkan_product_info_settings": ("dukkan-product-info-settings", "dukkan-product-info"),
}


def test_every_app_has_a_short_desk_page() -> None:
    for folder, (page, _app) in PAGES.items():
        path = PAGE_DIR / folder
        assert path.is_dir(), path
        assert (path / f"{folder}.js").is_file(), folder
        assert (path / "__init__.py").is_file(), folder
        record = json.loads((path / f"{folder}.json").read_text(encoding="utf-8"))
        assert record["doctype"] == "Page"
        assert record["page_name"] == page
        assert record["name"] == page
        assert record["standard"] == "Yes"
        assert record["module"] == "Dukkan Desk"
        assert record["roles"] == [{"role": "System Manager"}]


def test_the_guard_page_does_not_shadow_the_settings_doctype() -> None:
    """A Page slug equal to a DocType slug loses the route to the DocType."""
    names = {page for page, _app in PAGES.values()}
    assert "dukkan-guard-settings" not in names
    assert "dukkan-guard-config" in names


def test_each_page_uses_the_shared_renderer_and_the_right_app() -> None:
    for folder, (page, app) in PAGES.items():
        js = (PAGE_DIR / folder / f"{folder}.js").read_text(encoding="utf-8")
        assert 'frappe.require("/assets/dukkan_desk/js/dukkan_settings.js"' in js
        assert f'frappe.pages["{page}"]' in js
        assert f'window.dukkan_settings.render(wrapper, "{app}")' in js


def test_the_renderer_calls_the_guarded_api_and_escapes_values() -> None:
    js = SETTINGS_JS.read_text(encoding="utf-8")
    assert "dukkan_guard.app_settings.get_app_settings_page" in js
    assert "dukkan_guard.app_settings.update_app_settings_page" in js
    assert "frappe.utils.escape_html" in js
    assert "group.get_values()" in js


def test_the_server_exposes_only_the_non_secret_guard_fields() -> None:
    source = API.read_text(encoding="utf-8")
    assert "def get_app_settings_page(" in source
    assert "def update_app_settings_page(" in source
    assert "def _require_settings_editor(" in source
    for field in (
        "enabled",
        "telegram_channel_username",
        "discount_cashier_limit_pct",
        "discount_manager_limit_pct",
        "enforce_moq",
        "enforce_price_list",
        "block_counter_credit",
        "enforce_reserved_stock",
    ):
        assert f'"{field}"' in source, field
    editable = source.split("GUARD_SETTINGS_FIELDS = (", 1)[1].split(")", 1)[0]
    for secret in ("manager_pin_hash", "manager_pin_salt", "manager_pin_iterations", "license_key"):
        assert secret not in editable, secret


def test_the_update_endpoint_ignores_fields_outside_the_allowlist() -> None:
    source = API.read_text(encoding="utf-8")
    update = source.split("def update_app_settings_page(", 1)[1].split("def ", 1)[0]
    assert "for fieldname in GUARD_SETTINGS_FIELDS:" in update
    assert "doc.set(fieldname, clean)" in update
    # Only Dukkan Guard has editable settings; the rest stay read-only.
    assert '"dukkan-guard"' in update
    assert "This app has no editable settings." in update


def test_the_settings_pages_are_system_manager_only() -> None:
    source = API.read_text(encoding="utf-8")
    for name in ("get_app_settings_page", "update_app_settings_page"):
        body = source.split(f"def {name}(", 1)[1].split("\ndef ", 1)[0]
        assert "_require_settings_editor()" in body, name
