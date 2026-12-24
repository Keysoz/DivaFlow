"""Owner ERPNext configuration/UI batch (DEC-172).

Pins the governed config and server/client contracts added for the owner's
System Settings, Item, Dashboard, Sales/Purchase documents, Stock Entry,
Journal Entry and Payment Entry print requests. The live checks are run on
the dev stack; these keep the config from drifting.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "infra/erpnext-config/config.yaml"
APPLY = ROOT / "infra/erpnext-config/apply.py"
EVENTS = ROOT / "apps/dukkan_guard/dukkan_guard/events.py"
HOOKS = ROOT / "apps/dukkan_guard/dukkan_guard/hooks.py"
JINJA = ROOT / "apps/dukkan_guard/dukkan_guard/jinja_methods.py"
PRINT = ROOT / "infra/erpnext-config/print_formats/dukkan_payment_receipt.html"
DESK_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_desk.js"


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


def test_fiscal_years_are_governed() -> None:
    """DEC-182: bare sites have no Fiscal Year (the custom wizard never
    creates one), so posting fails with "not in any active Fiscal Year".
    Calendar years 2026 and 2027 are governed records."""
    config = _config()
    fiscal = {
        record["match"]["name"]: record["set"]
        for record in config["records"]
        if record.get("doctype") == "Fiscal Year"
    }
    assert fiscal["2026"] == {
        "year": "2026",
        "year_start_date": "2026-01-01",
        "year_end_date": "2026-12-31",
        "disabled": 0,
    }
    assert fiscal["2027"]["year_start_date"] == "2027-01-01"
    assert fiscal["2027"]["year_end_date"] == "2027-12-31"


def test_system_settings_singles() -> None:
    singles = {(s["doctype"], s["field"]): s["value"] for s in _config()["singles"]}
    assert singles[("System Settings", "language")] == "ar"
    assert str(singles[("System Settings", "currency_precision")]) == "2"
    assert singles[("System Settings", "first_day_of_the_week")] == "Monday"
    assert str(singles[("System Settings", "allow_login_using_user_name")]) == "1"
    assert singles[("System Settings", "default_app")] == "custom_reports"


def test_item_code_editable_name_price_uom_and_stock_uom_guard() -> None:
    config = _config()
    # Internal ID is generated (read-only, not mandatory); catalog code stays editable.
    assert str(_setter(config, "Item", "item_code", "reqd")) == "0"
    assert str(_setter(config, "Item", "item_code", "read_only")) == "1"
    price_uom = next(c for c in config["custom_fields"] if c["fieldname"] == "custom_price_uom")
    assert price_uom["dt"] == "Item"
    assert price_uom["fieldtype"] == "Select"
    assert price_uom["options"] == "دستة\nقطعة"
    assert price_uom["default"] == "دستة"
    order = json.loads(_setter(config, "Item", "", "field_order"))
    assert order.index("custom_wholesale_price") < order.index("custom_price_uom")
    assert '"default"' in APPLY.read_text(encoding="utf-8")
    # The three editable price fields and stock UOM stay visible.
    hidden_item = {
        e.get("fieldname")
        for e in config["property_setters"]
        if e["doctype"] == "Item" and e.get("property") == "hidden" and e.get("value") == 1
    }
    for field in (
        "custom_catalog_code",
        "item_name",
        "custom_barcode",
        "item_group",
        "stock_uom",
        "opening_stock",
        "standard_rate",
        "custom_buying_price",
        "custom_wholesale_price",
        "custom_price_uom",
    ):
        assert field not in hidden_item, field


def test_customer_supplier_purchase_document_defaults() -> None:
    config = _config()
    assert _setter(config, "Customer", "territory", "default") == "مصر"
    assert _setter(config, "Supplier", "country", "default") == "Egypt"
    assert str(_setter(config, "Purchase Invoice", "update_stock", "default")) == "1"
    assert _setter(config, "Purchase Invoice", "set_warehouse", "default") == "المخزن - {abbr}"
    assert _setter(config, "Purchase Invoice Item", "warehouse", "default") == "المخزن - {abbr}"
    assert _setter(config, "Stock Entry", "stock_entry_type", "default") == "Material Transfer"
    assert _setter(config, "Payment Entry", "mode_of_payment", "default") == "نقدي"


def test_journal_entry_keeps_only_the_owner_fields() -> None:
    config = _config()
    je_hidden = {
        e.get("fieldname")
        for e in config["property_setters"]
        if e["doctype"] == "Journal Entry" and e.get("property") == "hidden" and e.get("value") == 1
    }
    je_removed = {
        e.get("fieldname")
        for e in config.get("removed_property_setters", [])
        if e["doctype"] == "Journal Entry"
    }
    # Reverted 2026-12-20: DEC-172 hid these; the fields are visible again and
    # the live rows are deleted through removed_property_setters.
    for field in (
        "multi_currency",
        "tax_withholding_category",
        "process_deferred_accounting",
        "pay_to_recd_from",
        "payment_order",
        "auto_repeat",
        "stock_entry",
    ):
        assert field in je_removed, field
        assert field not in je_hidden, field
    for kept in (
        "voucher_type",
        "naming_series",
        "posting_date",
        "company",
        "accounts",
        "cheque_no",
        "cheque_date",
        "remark",
    ):
        assert kept not in je_hidden, kept
        assert kept not in je_removed, kept


def test_dec172_hides_reverted_but_older_hides_and_defaults_stay() -> None:
    config = _config()
    removed = {
        (e["doctype"], e.get("fieldname"))
        for e in config.get("removed_property_setters", [])
        if e.get("property") == "hidden"
    }
    hidden = {
        (e["doctype"], e.get("fieldname"))
        for e in config["property_setters"]
        if e.get("property") == "hidden" and e.get("value") == 1
    }
    # Main fields, parts and tabs hidden by DEC-172 are visible again.
    for dt, field in (
        ("Sales Invoice", "totals_section"),
        ("Sales Invoice", "customer_address"),
        ("Sales Invoice", "connections_tab"),
        ("Sales Invoice", "terms"),
        ("Purchase Invoice", "totals_section"),
        ("Purchase Invoice", "write_off"),
        ("Purchase Invoice", "connections_tab"),
        ("Purchase Receipt", "taxes_section"),
        ("Purchase Receipt", "connections_tab"),
        ("Stock Entry", "additional_costs_section"),
        ("Stock Entry", "work_order"),
        ("Stock Entry", "purpose"),
        # DEC-173 (owner, 2026-12-20) explicitly re-hides the Customer/Supplier
        # Tax and Portal Users tabs; those three are pinned there instead.
        ("Customer", "credit_limits"),
        ("Supplier", "payment_terms"),
        ("Journal Entry", "total_debit"),
        ("Journal Entry", "total_credit"),
        ("Item", "stock_levels_section"),
    ):
        assert (dt, field) in removed, (dt, field)
        assert (dt, field) not in hidden, (dt, field)
    # DEC-183: Totals stays visible while Totals (Company Currency) is folded:
    # collapsible, not hidden (plan-completeness fix).
    assert ("Sales Invoice", "base_totals_section") in removed
    assert ("Sales Invoice", "base_totals_section") not in hidden
    assert str(_setter(config, "Sales Invoice", "base_totals_section", "collapsible")) == "1"
    # No key is both kept hidden and scheduled for deletion.
    assert not (hidden & removed)
    # Older hides from earlier decisions stay exactly as they were.
    for dt, field in (
        ("Sales Invoice", "tax_id"),  # DEC-26
        ("Sales Invoice", "taxes_and_charges"),  # DEC-26
        ("Sales Invoice", "set_posting_time"),  # DEC-87
        ("Sales Invoice", "loyalty_points_redemption"),  # pre-DEC-172 on dev
        ("Sales Invoice", "accounting_dimensions_section"),  # pre-DEC-172 on dev
        ("Item", "manufacturing"),  # DEC-99
        ("Item", "quality_tab"),  # DEC-99
        ("Purchase Receipt Item", "rejected_qty"),  # DEC-86
    ):
        assert (dt, field) in hidden, (dt, field)
        assert (dt, field) not in removed, (dt, field)
    # The non-hide DEC-172 defaults stay.
    assert _setter(config, "Stock Entry", "stock_entry_type", "default") == "Material Transfer"


def test_sales_invoice_desk_rates_bypass_price_list_but_pos_keeps_it() -> None:
    source = EVENTS.read_text(encoding="utf-8")
    tree = ast.parse(source)
    lines = source.splitlines()
    body = ""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "validate_sales_invoice":
            body = "\n".join(lines[node.lineno - 1 : node.end_lineno])
    assert 'if doc.get("is_pos"):\n\t\t\t_check_discount' in body
    assert "_check_moq(doc)" in body
    assert "_check_stock(doc)" in body


def test_purchase_invoice_hook_and_stock_conversion_fixes() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    assert (
        '"Purchase Invoice": {\n\t\t"before_validate": '
        '"dukkan_guard.events.prepare_purchase_invoice"'
    ) in hooks
    assert '"Item": {\n\t\t"before_naming"' in hooks
    assert '"before_validate": "dukkan_guard.events.guard_stock_uom_change"' in hooks
    events = EVENTS.read_text(encoding="utf-8")
    assert "doc.update_stock = 0" in events
    assert "doc.set_expense_account(for_validate=False)" in events
    assert "def guard_stock_uom_change" in events
    assert "Default UOM for {0} cannot be changed after stock transactions exist" in events
    # Dozen is the stock UOM: the DocDialog/quick-price conversion factor is 1.
    start = events.index("def _sync_standard_selling_price")
    block = events[start : start + 1800]
    assert "1 if is_dozen_uom(stock_uom) else PCS_PER_DOZEN" in block
    desk = DESK_JS.read_text(encoding="utf-8")
    assert "conversion_factor: 1" in desk
    assert "stock_qty: values.quantity" in desk


def test_price_uom_conversion_and_opening_valuation() -> None:
    events = EVENTS.read_text(encoding="utf-8")
    assert "def _price_to_dozen" in events
    assert 'doc.get("custom_price_uom")' in events
    assert "custom_buying_price" in events
    assert "if buying > 0 else fallback" in events
    assert 'doc.has_value_changed("custom_price_uom")' in events


def test_payment_receipt_shows_before_amount_after_from_decimal() -> None:
    html = PRINT.read_text(encoding="utf-8")
    assert "payment_balance_summary(doc)" in html
    assert "balance.before" in html and "balance.after" in html
    assert 'doc.get_formatted("paid_amount")' in html
    assert "المستحق قبل الدفع" in html and "المستحق بعد الدفع" in html
    assert "telegram_channel_link()" in html and "qr_svg(telegram_url)" in html
    jinja = JINJA.read_text(encoding="utf-8")
    assert "from rules_engine import" in jinja and "payment_balance" in jinja
    assert "is_valid_telegram_username" in jinja
    assert "tabGL Entry" in jinja
    assert "voucher_no = %s" in jinja
    assert "to_decimal" in jinja
    assert "float(" not in jinja
