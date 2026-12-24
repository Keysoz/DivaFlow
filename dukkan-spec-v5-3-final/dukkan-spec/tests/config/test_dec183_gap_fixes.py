"""DEC-183 plan-completeness fixes: the items the first pass left behind.

Covers the stale per-user timezone cleanup, Item.accepted_warehouse actually
driving purchase/stock row defaults, the Opening Balances Desk page,
base_totals_section collapsible (not hidden), the import template example
warehouse, strict Telegram username validation, the Backup Center nav
fallback + sidebar placement, dashboard quick-entry handlers, and the Item
form right-column price block.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "apps" / "dukkan_guard" / "dukkan_guard"
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js"
PAGE_DIR = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "dukkan_desk" / "page"


def _config() -> dict:
    return yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )


def _desk() -> dict:
    return yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    )


def _setter(config: dict, doctype: str, fieldname: str, prop: str):
    for row in config.get("property_setters", []):
        if (
            row.get("doctype") == doctype
            and row.get("fieldname") == fieldname
            and row.get("property") == prop
        ):
            return row.get("value")
    return None


def test_stale_user_timezone_cleanup_is_governed_and_wired() -> None:
    setup = (GUARD / "setup.py").read_text(encoding="utf-8")
    assert "def cleanup_stale_user_timezones" in setup
    assert '"DefaultValue"' in setup
    assert "Asia/Kolkata" in setup
    # Runs on every stack start (prepare_first_run) and inside apply_configuration.
    assert setup.count("cleanup_stale_user_timezones()") >= 2


def test_accepted_warehouse_drives_purchase_row_defaults() -> None:
    config = _config()
    field = next(c for c in config["custom_fields"] if c.get("fieldname") == "accepted_warehouse")
    assert field["dt"] == "Item"
    assert field["fieldtype"] == "Link" and field["options"] == "Warehouse"
    assert field["default"] == "المخزن - {abbr}"

    events = (GUARD / "events.py").read_text(encoding="utf-8")
    assert "_default_row_warehouses" in events
    assert "prepare_stock_entry" in events
    # Purchase Invoice, Purchase Receipt and Stock Entry apply it; rows already
    # derived from a Purchase Receipt keep their receipt warehouse.
    assert "_default_row_warehouses(doc)" in events
    assert 'item.get("purchase_receipt")' in events
    assert 'frappe.db.get_all(\n\t\t\t"Item",' in events
    hooks = (GUARD / "hooks.py").read_text(encoding="utf-8")
    assert '"dukkan_guard.events.prepare_purchase_receipt"' in hooks
    # Warehouses must be set before ERPNext's controller validates (Stock Entry
    # throws "Target warehouse is mandatory" in its own validate, which runs
    # before the validate doc-event hooks), so both run on before_validate.
    assert '"before_validate": "dukkan_guard.events.prepare_purchase_receipt"' in hooks
    assert '"before_validate": "dukkan_guard.events.prepare_stock_entry"' in hooks
    assert "المحل" in events


def test_opening_balances_page_exists_and_is_linked() -> None:
    page = PAGE_DIR / "dukkan_opening_balances"
    doc = json.loads((page / "dukkan_opening_balances.json").read_text(encoding="utf-8"))
    assert doc["name"] == "dukkan-opening-balances"
    roles = {row["role"] for row in doc["roles"]}
    assert roles == {"System Manager", "Accounts Manager"}
    js = (page / "dukkan_opening_balances.js").read_text(encoding="utf-8")
    assert 'frappe.pages["dukkan-opening-balances"]' in js
    assert "make_app_page" in js
    assert "dukkan_guard.desk_api.post_opening_balance" in js

    # DEC-183 review: the party-form button mirrors the backend permission.
    desk_js = (DESK_JS / "dukkan_desk.js").read_text(encoding="utf-8")
    assert 'frappe.user.has_role("Accounts Manager", "System Manager")' in desk_js

    desk = _desk()
    desk_sidebar = next(s for s in desk["custom_sidebars"] if s["module"] == "Dukkan Desk")
    assert "dukkan-opening-balances" in [
        row.get("link_to") for row in desk_sidebar["sidebar_items"]
    ]
    # Backup Center belongs to the Guard/system sidebar, not a store operation.
    guard_sidebar = next(s for s in desk["custom_sidebars"] if s["module"] == "Dukkan Guard")
    assert "dukkan-backup-center" in [row.get("link_to") for row in guard_sidebar["sidebar_items"]]
    assert "dukkan-backup-center" not in [
        row.get("link_to") for row in desk_sidebar["sidebar_items"]
    ]


def test_base_totals_section_is_collapsible_not_hidden() -> None:
    config = _config()
    assert str(_setter(config, "Sales Invoice", "base_totals_section", "collapsible")) == "1"
    assert _setter(config, "Sales Invoice", "base_totals_section", "hidden") is None
    # Primary Totals stays visible: the old hide setter was removed.
    removed = {
        (row.get("doctype"), row.get("fieldname"), row.get("property"))
        for row in config.get("removed_property_setters", [])
    }
    assert ("Sales Invoice", "totals_section", "hidden") in removed
    # The earlier hidden setter is deleted on apply (upgrades keep it otherwise).
    assert ("Sales Invoice", "base_totals_section", "hidden") in removed


def test_import_template_example_row_carries_a_warehouse() -> None:
    guard = (GUARD / "item_import.py").read_text(encoding="utf-8")
    example = re.search(r"example_row = \[(.*?)\]", guard, re.S)
    assert example and '"المخزن"' in example.group(1)
    headers = re.search(r"TEMPLATE_HEADERS = \[(.*?)\]", guard, re.S)
    assert headers and '"المخزن"' in headers.group(1)


def test_telegram_username_validation_is_strict_everywhere() -> None:
    # The single source of truth lives in rules_engine.units; the helper is
    # used by both the QR link builder and the settings validation.
    units = (ROOT / "packages" / "rules-engine" / "src" / "rules_engine" / "units.py").read_text(
        encoding="utf-8"
    )
    assert "TELEGRAM_USERNAME_RE" in units
    assert "(?=.{5,32}$)[A-Za-z]" in units
    helper = (GUARD / "jinja_methods.py").read_text(encoding="utf-8")
    assert "is_valid_telegram_username" in helper
    assert "re.fullmatch" not in helper
    settings_api = (GUARD / "app_settings.py").read_text(encoding="utf-8")
    assert "is_valid_telegram_username" in settings_api
    assert "re.fullmatch" not in settings_api
    # No live (non-delete) WhatsApp-number translation remains.
    config = _config()
    sources = {
        row.get("match", {}).get("source_text")
        for row in config.get("records", [])
        if row.get("doctype") == "Translation" and "set" in row
    }
    assert "The WhatsApp number is too long." not in sources


def test_backup_nav_has_a_no_title_area_fallback() -> None:
    nav = (DESK_JS / "dukkan_nav.js").read_text(encoding="utf-8")
    assert "Fallback for pages without a standard page head" in nav
    assert '.querySelector(".page-head")' in nav
    # The fallback must never attach to the document body (transient-load
    # duplicates) and stray main-section navs are cleaned up.
    assert "Never attach to the document body" in nav
    assert '.querySelectorAll(".layout-main-section > .dukkan-nav")' in nav
    assert "||\n\t\t\t\tdocument.body" not in nav
    backup = (DESK_JS / "dukkan_backup_center.js").read_text(encoding="utf-8")
    assert "make_app_page" in backup


def test_dashboard_quick_entry_handlers_are_wired() -> None:
    flow = (DESK_JS / "dukkan_flow.js").read_text(encoding="utf-8")
    assert "data-quick-entry" in flow
    assert 'frappe.new_doc(kind === "customer" ? "Customer" : "Supplier")' in flow
    assert "window.dukkan_open_item_dialog" in flow
    desk = (DESK_JS / "dukkan_desk.js").read_text(encoding="utf-8")
    assert "window.dukkan_open_item_dialog = open_item_dialog" in desk
    # Buying Price is optional in the document-line dialog too.
    assert "reqd: is_sales ? 0 : 1" not in desk


def test_manual_workflow_script_expects_no_auto_invoice() -> None:
    script = (ROOT / "scripts" / "test_desk_workflows.py").read_text(encoding="utf-8")
    assert "no Purchase Invoice is created automatically" in script
    assert "a Purchase Invoice is created automatically" not in script


def test_item_form_price_block_sits_right_of_identity() -> None:
    config = _config()
    order = json.loads(_setter(config, "Item", "", "field_order"))
    identity = ["item_code", "custom_catalog_code", "item_name", "custom_barcode", "item_group"]
    price_block = [
        "stock_uom",
        "standard_rate",
        "opening_stock",
        "custom_buying_price",
        "custom_wholesale_price",
        "custom_price_uom",
        "accepted_warehouse",
    ]
    col = order.index("column_break0")
    assert order[col + 1 : col + 1 + len(price_block)] == price_block
    assert all(order.index(f) < col for f in identity)
    # Maintain Stock sits immediately after the Item Attributes table.
    assert order.index("is_stock_item") == order.index("attributes") + 1
