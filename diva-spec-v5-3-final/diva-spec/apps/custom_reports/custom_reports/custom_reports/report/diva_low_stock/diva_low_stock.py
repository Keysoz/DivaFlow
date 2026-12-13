"""Low-stock report for the DivaFlow Overview alerts (DEC-138, E-07/E-18).

Reuses the pure rule in `rules_engine.low_stock` (the same logic behind
the Telegram low-stock alerts): per sellable warehouse, per item, with
the threshold converted into the item's stock UOM and per-item
`Item Reorder` levels honoured. Read-only; no business rule is
reimplemented here.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import frappe
from frappe import _

from rules_engine.low_stock import StockRow, build_low_stock_report, select_warehouses

SELLABLE_PREFIXES = ("Main Inventory", "Shop")


def _columns() -> list[dict]:
    return [
        {
            "fieldname": "item_code",
            "label": _("Item"),
            "fieldtype": "Link",
            "options": "Item",
            "width": 120,
        },
        {
            "fieldname": "item_name",
            "label": _("Item Name"),
            "fieldtype": "Data",
            "width": 180,
        },
        {
            "fieldname": "warehouse",
            "label": _("Warehouse"),
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 180,
        },
        {"fieldname": "qty", "label": _("Quantity"), "fieldtype": "Float", "width": 90},
        {"fieldname": "uom", "label": _("UOM"), "fieldtype": "Data", "width": 70},
        {
            "fieldname": "qty_dozen",
            "label": _("Quantity (Dozen)"),
            "fieldtype": "Float",
            "width": 130,
        },
        {"fieldname": "threshold", "label": _("Threshold"), "fieldtype": "Float", "width": 90},
        {"fieldname": "state", "label": _("State"), "fieldtype": "Data", "width": 80},
    ]


def execute(filters: Any = None) -> tuple[list[dict], list[dict]]:
    filters = frappe._dict(filters or {})
    company = filters.get("company") or frappe.db.get_single_value(
        "Global Defaults", "default_company"
    )
    threshold_dozen = int(filters.get("threshold_dozen") or 10)

    warehouses = [
        row.name
        for row in frappe.get_all(
            "Warehouse",
            filters={"company": company, "is_group": 0, "disabled": 0},
            fields=["name"],
            limit_page_length=0,
        )
    ]
    # Sellable = the configured store warehouses (DEC-49), matched with the
    # same helper as the local-api gateway. No fallback to ERPNext's
    # manufacturing-default warehouses: a missing name yields an empty
    # report, never false "out" alerts for empty warehouses.
    sellable, _missing = select_warehouses(warehouses, SELLABLE_PREFIXES)
    if not sellable:
        return _columns(), []

    bins = frappe.get_all(
        "Bin",
        filters={"warehouse": ["in", sellable]},
        fields=["item_code", "warehouse", "actual_qty"],
        limit_page_length=0,
    )
    reorders = frappe.get_all(
        "Item Reorder",
        filters={
            "parenttype": "Item",
            "warehouse": ["in", sellable],
        },
        fields=["parent", "warehouse", "warehouse_reorder_level"],
        limit_page_length=0,
    )
    thresholds = {
        (row.parent, row.warehouse): Decimal(str(row.warehouse_reorder_level or 0))
        for row in reorders
    }
    item_codes = sorted({row.item_code for row in bins} | {row.parent for row in reorders})
    items = {
        row.name: row
        for row in frappe.get_all(
            "Item",
            filters={"name": ["in", item_codes], "disabled": 0, "is_stock_item": 1},
            fields=["name", "item_name", "stock_uom"],
            limit_page_length=0,
        )
    }
    qty_by_key = {(row.item_code, row.warehouse): Decimal(str(row.actual_qty or 0)) for row in bins}
    rows = [
        StockRow(
            item_code=code,
            item_name=items[code].item_name or code,
            stock_uom=items[code].stock_uom or "",
            warehouse=warehouse,
            qty=qty_by_key.get((code, warehouse), Decimal(0)),
        )
        for code in sorted(items)
        for warehouse in sellable
    ]
    report = build_low_stock_report(rows, thresholds, default_dozens=threshold_dozen)
    data = [
        {
            "item_code": row.item_code,
            "item_name": row.item_name,
            "warehouse": row.warehouse,
            "qty": float(row.qty),
            "uom": row.stock_uom,
            "qty_dozen": float(row.qty_dozens),
            "threshold": float(row.threshold),
            "state": row.state,
        }
        for row in report
    ]
    return _columns(), data
