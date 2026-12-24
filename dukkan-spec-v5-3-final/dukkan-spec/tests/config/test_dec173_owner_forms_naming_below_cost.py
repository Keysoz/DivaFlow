"""DEC-173 owner batch: form hides/defaults, naming series, below-cost guard.

Pins the governed config (``infra/erpnext-config/config.yaml``) and the
``dukkan_guard`` server hooks. Live dev checks are run separately and reported
in the PR; these contracts keep the config from drifting.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "infra/erpnext-config/config.yaml"
EVENTS = ROOT / "apps/dukkan_guard/dukkan_guard/events.py"
HOOKS = ROOT / "apps/dukkan_guard/dukkan_guard/hooks.py"
DESK_API = ROOT / "apps/dukkan_guard/dukkan_guard/desk_api.py"
PRINT_DIR = ROOT / "infra/erpnext-config/print_formats"


def _config() -> dict[str, Any]:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def _setter(config: dict[str, Any], dt: str, field: str, prop: str) -> Any:
    for entry in config["property_setters"]:
        if (
            entry.get("doctype") == dt
            and (entry.get("fieldname") or "") == field
            and entry.get("property") == prop
        ):
            return entry["value"]
    raise AssertionError(f"missing setter {dt}.{field}.{prop}")


def _hidden(config: dict[str, Any], dt: str, field: str) -> None:
    assert str(_setter(config, dt, field, "hidden")) == "1", (dt, field)


def test_customer_supplier_hides_and_currency_defaults() -> None:
    config = _config()
    for field in ("loyalty_points_tab", "sales_team_tab", "portal_users_tab", "tax_tab"):
        _hidden(config, "Customer", field)
    assert _setter(config, "Customer", "default_currency", "default") == "EGP"
    assert str(_setter(config, "Customer", "so_required", "default")) == "1"
    assert str(_setter(config, "Customer", "dn_required", "default")) == "1"
    for field in ("portal_users_tab", "tax_tab"):
        _hidden(config, "Supplier", field)
    assert _setter(config, "Supplier", "default_currency", "default") == "EGP"
    # Supplier has no Loyalty Points / Sales Team fields in ERPNext v16.
    removed = {
        (e.get("doctype"), e.get("fieldname")) for e in config.get("removed_property_setters", [])
    }
    hidden = {
        (e.get("doctype"), e.get("fieldname"))
        for e in config["property_setters"]
        if e.get("property") == "hidden" and e.get("value") == 1
    }
    assert not (hidden & removed)


def test_selling_and_buying_settings_singles_and_backfill_sweeps() -> None:
    config = _config()
    singles = {(s["doctype"], s["field"]): s["value"] for s in config["singles"]}
    assert singles[("Selling Settings", "territory")] == "مصر"
    assert singles[("Selling Settings", "customer_group")] == "أفراد"
    assert singles[("Selling Settings", "so_required")] == "No"
    assert singles[("Selling Settings", "dn_required")] == "No"
    assert singles[("Buying Settings", "supplier_group")] == "محلي"
    assert str(singles[("Print Settings", "with_letterhead")]) == "0"
    sweeps = {(s["doctype"]): s for s in config.get("record_sweeps", [])}
    # DEC-180: the default letter head is unset before the disable sweep,
    # because ERPNext refuses to disable a head still marked default.
    letter_head_sweeps = [
        s for s in config.get("record_sweeps", []) if s["doctype"] == "Letter Head"
    ]
    assert [s["set"] for s in letter_head_sweeps] == [{"is_default": 0}, {"disabled": 1}]
    assert sweeps["Letter Head"]["set"] == {"disabled": 1}
    # DEC-180: time_zone must be the first System Settings single — a bare
    # site has none and every System Settings PUT without it is invalid.
    assert singles[("System Settings", "time_zone")] == "Africa/Cairo"
    ss_fields = [s["field"] for s in config["singles"] if s["doctype"] == "System Settings"]
    assert ss_fields[0] == "time_zone"
    assert sweeps["Customer"]["set"] == {
        "default_currency": "EGP",
        "so_required": 1,
        "dn_required": 1,
    }
    assert sweeps["Supplier"]["set"] == {"default_currency": "EGP"}
    company = next(
        e
        for e in config["records"]
        if e.get("doctype") == "Company"
        and "set" in e
        and "default_bank_account" in (e.get("set") or {})
    )
    assert company["set"].get("default_letter_head") == ""


def test_sales_invoice_hides_and_update_stock_default() -> None:
    config = _config()
    for field in (
        "is_pos",
        "posa_is_printed",
        "is_return",
        "is_debit_note",
        "apply_tds",
        "taxes_section",
        "time_sheet_list",
        "terms_tab",
        "more_info_tab",
    ):
        _hidden(config, "Sales Invoice", field)
    assert str(_setter(config, "Sales Invoice", "update_stock", "default")) == "1"
    assert str(_setter(config, "Sales Invoice", "update_stock", "read_only")) == "1"


def test_purchase_document_hides_and_collapses() -> None:
    config = _config()
    for field in (
        "supplier_delivery_note",
        "taxes_charges_section",
        "section_break_42",
        "raw_material_details",
        "terms_tab",
        "more_info_tab",
    ):
        _hidden(config, "Purchase Receipt", field)
    for field in (
        "is_paid",
        "is_return",
        "apply_tds",
        "is_subcontracted",
        "rejected_warehouse",
        "taxes_section",
        "section_break_44",
        "raw_materials_supplied",
        "terms_tab",
        "more_info_tab",
    ):
        _hidden(config, "Purchase Invoice", field)
    # Supplier Invoice collapses by default: collapsible with a never-true dependency.
    assert (
        str(
            _setter(
                config, "Purchase Invoice", "supplier_invoice_details", "collapsible_depends_on"
            )
        )
        == "eval:0"
    )
    _hidden(config, "Payment Entry", "taxes_and_charges_section")
    assert str(_setter(config, "Payment Entry", "payment_accounts_section", "collapsible")) == "1"
    assert (
        str(_setter(config, "Payment Entry", "payment_accounts_section", "collapsible_depends_on"))
        == "eval:0"
    )


def test_item_description_hidden_and_attributes_at_details_bottom() -> None:
    config = _config()
    _hidden(config, "Item", "section_break_11")
    _hidden(config, "Item", "description")
    order = json.loads(_setter(config, "Item", "", "field_order"))
    block = [
        "section_break_zlmj",
        "is_sales_item",
        "allow_alternative_item",
        "has_variants",
        "column_break_kpmi",
        "is_purchase_item",
        "is_customer_provided_item",
    ]
    start = order.index("section_break_zlmj")
    assert order[start : start + len(block)] == block
    # Immediately before the Accounting tab: bottom of the Details tab.
    assert order.index("accounting") == start + len(block)
    assert str(_setter(config, "Item", "opening_stock", "hidden")) == "0"


def test_monthly_naming_series_options_and_defaults() -> None:
    config = _config()
    expected = {
        "Sales Invoice": ("ACC-SINV-.YY.MM.-", "ACC-SINV-RET-.YY.MM.-"),
        "Purchase Invoice": ("ACC-PINV-.YY.MM.-", "ACC-PINV-RET-.YY.MM.-"),
        "Purchase Receipt": ("MAT-PRE-.YY.MM.-", "MAT-PR-RET-.YY.MM.-"),
        "Payment Entry": ("ACC-PAY-.YY.MM.-", None),
        "Sales Order": ("SAL-ORD-.YY.MM.-", None),
        "Purchase Order": ("PUR-ORD-.YY.MM.-", None),
        "Delivery Note": ("MAT-DN-.YY.MM.-", "MAT-DN-RET-.YY.MM.-"),
        "Quotation": ("SAL-QTN-.YY.MM.-", None),
        "Journal Entry": ("ACC-JV-.YY.MM.-", None),
        "Stock Entry": ("MAT-STE-.YY.MM.-", None),
        "Material Request": ("MAT-MR-.YY.MM.-", None),
        "Stock Reconciliation": ("MAT-RECO-.YY.MM.-", None),
    }
    for dt, (main, ret) in expected.items():
        options = str(_setter(config, dt, "naming_series", "options")).splitlines()
        assert options[0] == main, dt
        if ret:
            assert options[1] == ret, dt
        # Legacy yearly options stay available so existing drafts remain valid.
        assert any(o.endswith("-.YYYY.-") for o in options), dt
        assert _setter(config, dt, "naming_series", "default") == main, dt


def test_print_format_page_sizes_are_per_format_css() -> None:
    # v16 Print Format has no page-size field; each template owns its @page size.
    expected = {
        "dukkan_sales_invoice_a4.html": "@page { size: A4;",
        "dukkan_receipt_80mm.html": "@page { size: 80mm auto;",
        "dukkan_payment_receipt.html": "@page { size: A5 landscape;",
        "dukkan_purchase_invoice_a4.html": "@page { size: A4;",
        "dukkan_purchase_receipt_a4.html": "@page { size: A4;",
        "dukkan_journal_entry_a4.html": "@page { size: A4;",
    }
    for name, rule in expected.items():
        assert rule in (PRINT_DIR / name).read_text(encoding="utf-8"), name


def test_below_cost_guard_is_server_side_on_sales_order_and_invoice() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    assert '"Sales Order": {' in hooks
    assert "dukkan_guard.events.validate_sales_order" in hooks
    events = EVENTS.read_text(encoding="utf-8")
    assert "def _check_below_cost" in events
    assert "Selling below cost is not allowed:" in events
    # Effective net rate (after discounts) is compared, never the raw rate.
    assert 'item.get("net_rate")' in events
    body_start = events.index("def validate_sales_invoice")
    assert "_check_below_cost(doc)" in events[body_start:]
    # Config carries the Arabic translation for the guard message.
    config = _config()
    translations = {
        str(e.get("match", {}).get("source_text")): e.get("set", {}).get("translated_text")
        for e in config["records"]
        if e.get("doctype") == "Translation"
    }
    key = "Selling below cost is not allowed: {0} line {1} rate {2} is below cost {3}."
    assert key in translations and translations[key]


def test_opening_stock_posts_via_standard_reconciliation_without_direct_writes() -> None:
    events = EVENTS.read_text(encoding="utf-8")
    start = events.index("def post_opening_stock_on_update")
    block = events[start : start + 1400]
    assert "doc.set_opening_stock()" in block
    assert "frappe.db.set_value" not in block
    desk = DESK_API.read_text(encoding="utf-8")
    start = desk.index("def create_item_with_opening_stock")
    block = desk[start : start + 9000]
    assert "reconciliation.submit()" in block
    assert "item.save(ignore_permissions=True)" in block
    assert 'frappe.db.set_value(\n\t\t\t"Item"' not in block
