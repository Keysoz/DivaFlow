"""Low-stock report for the DivaFlow Overview alerts (DEC-138, DEC-139).

Reuses the pure rule in `rules_engine.low_stock` (the same logic behind the
Telegram low-stock alerts) through the shared `low_stock_data` loader. The
report is scoped **by warehouse**: each row is one item in one warehouse, and
the warehouse filter narrows the list without changing the rule.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from custom_reports.low_stock_data import (
    SELLABLE_PREFIXES,
    available_warehouses,
    load_rows,
    sellable_warehouses,
)


def _columns() -> list[dict]:
    return [
        {
            "fieldname": "warehouse",
            "label": _("Warehouse"),
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 180,
        },
        {
            "fieldname": "item_code",
            "label": _("Item"),
            "fieldtype": "Link",
            "options": "Item",
            "width": 120,
        },
        {
            "fieldname": "catalog_code",
            "label": _("Item Code"),
            "fieldtype": "Data",
            "width": 130,
        },
        {
            "fieldname": "item_name",
            "label": _("Item Name"),
            "fieldtype": "Data",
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


def _stored_state(state: str) -> str:
    return {"low": _("Low"), "out": _("Out")}.get(state, state)


def execute(filters: Any = None) -> tuple[list[dict], list[dict]]:
    filters = frappe._dict(filters or {})
    threshold_dozen = int(filters.get("threshold_dozen") or 10)
    chosen = (filters.get("warehouse") or "").strip()

    if chosen:
        # An explicitly chosen warehouse may sit outside the sellable prefixes;
        # the owner asked for it, so the report honours the choice.
        warehouses = [chosen] if chosen in available_warehouses() else []
    else:
        warehouses = sellable_warehouses()
        if not warehouses:
            # An empty table would read as "no low stock" even though the
            # report could not look at any store warehouse.
            frappe.msgprint(
                _(
                    "No store warehouse matches {0}; "
                    "pick a warehouse or configure the store warehouses."
                ).format(", ".join(SELLABLE_PREFIXES)),
                indicator="orange",
                alert=True,
            )

    report = load_rows(warehouses, threshold_dozen)
    data = [
        {
            "warehouse": row.warehouse,
            "item_code": row.item_code,
            "catalog_code": row.catalog_code,
            "item_name": row.item_name,
            "qty": float(row.qty),
            "uom": row.stock_uom,
            "qty_dozen": float(row.qty_dozens),
            "threshold": float(row.threshold),
            "state": _stored_state(row.state),
        }
        for row in report
    ]
    # Warehouse first: the page reads as "this shelf needs attention".
    data.sort(key=lambda row: (str(row["warehouse"]), str(row["item_code"])))
    return _columns(), data
