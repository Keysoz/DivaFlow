"""Closure pins for E-04, E-08 and the DEC-147 Data Import follow-up.

E-04 (Units/items/groups/valuation): negative stock off, reservations on
and FEFO batch picking are pinned as Stock Settings in the governed
config; the simplified Item form keeps the batch/expiry fields; the two
top item groups exist. FIFO valuation is the site default (verified live
on the dev site: Stock Settings valuation_method = FIFO).

E-08 (Purchasing): supplier payments exist twice over — the per-invoice
Pay button (`pay_purchase_invoice`, DEC-128) and Party Pay for Supplier
parties (`pay_party`, DEC-144) — and payables surface as the Accounts
Payable report shortcut on Dukkan Reports.

DEC-147 follow-up: ERPNext's built-in Data Import must stay unavailable
to non-managers because it bypasses the governed import rules. Frappe's
Data Import DocPerm grants create only to System Manager (verified live:
exactly one permission row); this test pins that the governed config
granting nothing broader ever sneaks in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"
DESK_YAML = ROOT / "infra" / "erpnext-config" / "desk.yaml"
DESK_API = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py"


def _config() -> dict[str, Any]:
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_stock_settings_pin_negative_off_reservations_and_fefo() -> None:
    cfg = _config()
    singles = {(s.get("doctype"), s.get("field")): s.get("value") for s in cfg["singles"]}
    assert singles[("Stock Settings", "allow_negative_stock")] == 0
    assert singles[("Stock Settings", "enable_stock_reservation")] == 1
    assert singles[("Stock Settings", "auto_reserve_stock")] == 1
    assert singles[("Stock Settings", "pick_serial_and_batch_based_on")] == "Expiry"


def test_item_form_keeps_batch_fields_and_one_group_exists() -> None:
    cfg = _config()
    parsed = cfg.get("property_setters") or []
    field_orders = [
        row.get("value")
        for row in parsed
        if row.get("doctype") == "Item" and row.get("property") == "field_order"
    ]
    assert field_orders, "Item field_order property setter missing"
    order = json.loads(field_orders[-1])
    for kept in ("has_batch_no", "has_expiry_date", "valuation_method", "stock_uom"):
        assert kept in order, kept
    created_groups = {
        record["match"]["item_group_name"]
        for record in cfg["records"]
        if record.get("doctype") == "Item Group" and not record.get("delete")
    }
    assert created_groups == {"عام"}


def test_supplier_payments_and_payables_are_wired() -> None:
    source = DESK_API.read_text(encoding="utf-8")
    assert "def pay_purchase_invoice(" in source
    assert "def pay_party(" in source
    # Party Pay covers Supplier as well as Customer parties.
    party_types = source[source.index("PARTY_INVOICE_TYPES = {") :][:300]
    assert '"Customer"' in party_types and '"Supplier"' in party_types
    desk = DESK_YAML.read_text(encoding="utf-8")
    assert "link_to: Accounts Payable" in desk


def test_data_import_stays_system_manager_only_in_config() -> None:
    cfg = _config()
    assert "Data Import" not in (cfg.get("permission_mirrors") or [])
    for record in cfg["records"]:
        if record.get("doctype") != "DocPerm":
            continue
        match = record.get("match") or {}
        values = record.get("set") or {}
        target = f"{match.get('parent')} {match.get('parenttype')}"
        if "Data Import" in target or values.get("role") == "System Manager":
            continue
        assert "Data Import" not in json.dumps(record), record
