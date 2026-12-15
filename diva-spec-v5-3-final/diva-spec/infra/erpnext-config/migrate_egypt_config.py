"""One-time data migration for the DEC-163 Egypt configuration.

The declarative config in `config.yaml` can create and disable records, but it
cannot rename a document, merge one group into another, move existing items
between groups, or move opening stock out of a warehouse it is about to
disable. This script performs those data moves through the REST API.

Run it before `apply.py` on an existing site (so items and stock leave the
groups/warehouses that the config deletes or disables), then run it again after
`apply.py` to assign parties to the new supplier/customer groups. Every step is
idempotent: a second run changes nothing.

Usage (credentials from the environment, never hard-coded):
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... \\
    python3 infra/erpnext-config/migrate_egypt_config.py [--apply]

Without `--apply` it prints the plan only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Any

from apply import ApiError, Client, _query, _quoted, resolve_identity

DEFAULT_ITEM_GROUP = "General"
OLD_ITEM_GROUPS = (
    "Accessories",
    "Cosmetics",
    "Jewelry",
    "Makeup and Cosmetics",
    "Products",
    "Raw Material",
    "Services",
    "Sub Assemblies",
    "Consumable",
    "استانلس",
    "بوك",
    "توك",
)
SUPPLIER_GROUP_SOURCE = "Distributor"
SUPPLIER_GROUP_TARGET = "Local"
IMPORT_GROUP = "Import (China)"
SUPPLIER_GROUPS = ("Local", IMPORT_GROUP, "Shipping/Courier", "Packaging", "Services")
CUSTOMER_GROUPS = ("Individual", "Commercial")
TERRITORY = "Egypt"
STOCK_SOURCE_WAREHOUSES = ("Finished Goods", "Work In Progress")
STOCK_TARGET_WAREHOUSE = "Stores"


@dataclass(frozen=True)
class Change:
    """One planned write. `payload` is sent as-is to the REST endpoint."""

    kind: str
    target: str
    action: str
    payload: dict[str, Any]

    def summary(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True)


def plan_item_group_rename(groups: list[dict[str, Any]]) -> list[Change]:
    """Rename Accessories to General, or merge it when General already exists."""
    names = {str(group["name"]) for group in groups}
    if "Accessories" not in names:
        return []
    merge = DEFAULT_ITEM_GROUP in names
    return [
        Change(
            "item_group",
            f"Accessories -> {DEFAULT_ITEM_GROUP}",
            "merge" if merge else "rename",
            {
                "doctype": "Item Group",
                "old_name": "Accessories",
                "new_name": DEFAULT_ITEM_GROUP,
                "merge": 1 if merge else 0,
            },
        )
    ]


def plan_item_group_consolidation(groups: list[dict[str, Any]]) -> list[Change]:
    """Consolidate every old leaf group into General.

    A group referenced by a submitted voucher cannot be deleted (Frappe raises
    LinkExistsError), and deleting it would break history. Merging keeps the
    voucher and repoints its classification to General, so the shop ends with
    one item group without losing a document. Empty groups are removed by the
    same merge, so the config's delete records become no-ops.
    """
    names = {str(group["name"]) for group in groups}
    changes = plan_item_group_rename(groups)
    if DEFAULT_ITEM_GROUP not in names and "Accessories" not in names:
        return changes
    for name in sorted(names):
        if name in {DEFAULT_ITEM_GROUP, "Accessories", "All Item Groups"}:
            continue
        changes.append(
            Change(
                "item_group",
                f"{name} -> {DEFAULT_ITEM_GROUP}",
                "merge",
                {
                    "doctype": "Item Group",
                    "old_name": name,
                    "new_name": DEFAULT_ITEM_GROUP,
                    "merge": 1,
                },
            )
        )
    return changes


def plan_item_moves(items: list[dict[str, Any]]) -> list[Change]:
    """Move every item that is not already in the one shop group."""
    return [
        Change("item", str(item["name"]), "update", {"item_group": DEFAULT_ITEM_GROUP})
        for item in items
        if str(item.get("item_group") or "") != DEFAULT_ITEM_GROUP
    ]


def plan_supplier_group_rename(groups: list[dict[str, Any]]) -> list[Change]:
    """Merge the stock Distributor group into Local (or rename when absent)."""
    names = {str(group["name"]) for group in groups}
    if SUPPLIER_GROUP_SOURCE not in names:
        return []
    merge = SUPPLIER_GROUP_TARGET in names
    return [
        Change(
            "supplier_group",
            f"{SUPPLIER_GROUP_SOURCE} -> {SUPPLIER_GROUP_TARGET}",
            "merge" if merge else "rename",
            {
                "doctype": "Supplier Group",
                "old_name": SUPPLIER_GROUP_SOURCE,
                "new_name": SUPPLIER_GROUP_TARGET,
                "merge": 1 if merge else 0,
            },
        )
    ]


def plan_supplier_assignments(
    suppliers: list[dict[str, Any]], groups: list[dict[str, Any]]
) -> list[Change]:
    """Assign each supplier to a kept group; Chinese suppliers to the import group.

    A target group that does not exist yet is skipped: before the first config
    run `Import (China)` is created by `apply.py`, and the post-config run
    assigns those suppliers.
    """
    names = {str(group["name"]) for group in groups}
    changes: list[Change] = []
    for supplier in suppliers:
        current = str(supplier.get("supplier_group") or "")
        if current in SUPPLIER_GROUPS:
            continue
        target = IMPORT_GROUP if str(supplier.get("country") or "") == "China" else "Local"
        if target not in names:
            continue
        changes.append(
            Change("supplier", str(supplier["name"]), "update", {"supplier_group": target})
        )
    return changes


def plan_customer_assignments(
    customers: list[dict[str, Any]], groups: list[dict[str, Any]]
) -> list[Change]:
    """Put every customer in Individual/Commercial and in Egypt."""
    names = {str(group["name"]) for group in groups}
    changes: list[Change] = []
    for customer in customers:
        payload: dict[str, Any] = {}
        current_group = str(customer.get("customer_group") or "")
        if current_group not in CUSTOMER_GROUPS and "Individual" in names:
            payload["customer_group"] = "Individual"
        if str(customer.get("territory") or "") != TERRITORY:
            payload["territory"] = TERRITORY
        if payload:
            changes.append(Change("customer", str(customer["name"]), "update", payload))
    return changes


def plan_stock_transfers(
    bins: list[dict[str, Any]],
    *,
    source_warehouses: tuple[str, ...] = STOCK_SOURCE_WAREHOUSES,
    target_warehouse: str = STOCK_TARGET_WAREHOUSE,
) -> list[Change]:
    """Move positive stock from soon-disabled warehouses to Stores.

    One Material Transfer per source warehouse keeps the ledger readable and
    lets the transfer carry every item in that warehouse in a single voucher.
    """
    by_warehouse: dict[str, list[dict[str, Any]]] = {}
    for row in bins:
        warehouse = str(row.get("warehouse") or "")
        name = warehouse.rsplit(" - ", 1)[0]
        if name not in source_warehouses:
            continue
        if float(row.get("actual_qty") or 0) <= 0:
            continue
        by_warehouse.setdefault(warehouse, []).append(row)
    changes: list[Change] = []
    for warehouse, rows in sorted(by_warehouse.items()):
        items = [
            {
                "item_code": str(row["item_code"]),
                "qty": float(row["actual_qty"]),
                "uom": str(row.get("stock_uom") or "Nos"),
                "s_warehouse": warehouse,
                "t_warehouse": target_warehouse,
            }
            for row in rows
        ]
        changes.append(
            Change(
                "stock_transfer",
                warehouse,
                "create",
                {
                    "stock_entry_type": "Material Transfer",
                    "purpose": "Material Transfer",
                    "from_warehouse": warehouse,
                    "to_warehouse": target_warehouse,
                    "items": items,
                },
            )
        )
    return changes


def _fetch_all(client: Client, doctype: str, fields: list[str]) -> list[dict[str, Any]]:
    path = "/api/resource/" + _quoted(doctype) + _query([], fields) + "&limit_page_length=0"
    return list(client.get(path)["data"])


def collect_changes(client: Client, company: str, abbr: str) -> list[Change]:
    groups = _fetch_all(client, "Item Group", ["name", "parent_item_group", "is_group"])
    items = _fetch_all(client, "Item", ["name", "item_group"])
    supplier_groups = _fetch_all(
        client, "Supplier Group", ["name", "parent_supplier_group", "is_group"]
    )
    suppliers = _fetch_all(client, "Supplier", ["name", "supplier_group", "country"])
    customer_groups = _fetch_all(
        client, "Customer Group", ["name", "parent_customer_group", "is_group"]
    )
    customers = _fetch_all(client, "Customer", ["name", "customer_group", "territory"])
    bins = _fetch_all(
        client,
        "Bin",
        ["item_code", "warehouse", "actual_qty", "stock_uom"],
    )

    # A rename/merge changes the group set used by the assignment planners below.
    group_changes = plan_item_group_consolidation(groups)
    item_group_names = {str(group["name"]) for group in groups}
    if group_changes:
        item_group_names.add(DEFAULT_ITEM_GROUP)
        item_group_names.discard("Accessories")
    supplier_group_changes = plan_supplier_group_rename(supplier_groups)
    supplier_group_names = {str(group["name"]) for group in supplier_groups}
    if supplier_group_changes:
        supplier_group_names.add(SUPPLIER_GROUP_TARGET)
        supplier_group_names.discard(SUPPLIER_GROUP_SOURCE)

    return (
        group_changes
        + plan_item_moves(items)
        + supplier_group_changes
        + plan_supplier_assignments(suppliers, [{"name": name} for name in supplier_group_names])
        + plan_customer_assignments(
            customers, [{"name": str(group["name"])} for group in customer_groups]
        )
        + plan_stock_transfers(bins, target_warehouse=f"{STOCK_TARGET_WAREHOUSE} - {abbr}")
    )


def apply_change(client: Client, change: Change, company: str) -> None:
    if change.kind in {"item_group", "supplier_group"}:
        client.post("/api/method/frappe.client.rename_doc", change.payload)
        return
    if change.kind in {"item", "supplier", "customer"}:
        doctype = {"item": "Item", "supplier": "Supplier", "customer": "Customer"}[change.kind]
        client.put(
            "/api/resource/" + _quoted(doctype) + "/" + _quoted(change.target),
            change.payload,
        )
        return
    if change.kind == "stock_transfer":
        payload = {**change.payload, "company": company}
        document = client.post("/api/resource/" + _quoted("Stock Entry"), payload)["data"]
        client.post("/api/method/frappe.client.submit", {"doc": json.dumps(document)})
        return
    raise ValueError(f"unknown change kind: {change.kind}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    parser.add_argument("--company", help="Value for {company} (default: the site's company)")
    parser.add_argument("--abbr", help="Value for {abbr} (default: the site's abbreviation)")
    args = parser.parse_args()

    base = os.environ.get("ERPNEXT_URL", "").rstrip("/")
    if not base:
        sys.exit("Set ERPNEXT_URL")

    client = Client(base)
    key, secret = os.environ.get("ERPNEXT_API_KEY"), os.environ.get("ERPNEXT_API_SECRET")
    if key and secret:
        client.headers["Authorization"] = f"token {key}:{secret}"
    else:
        user, password = os.environ.get("ERPNEXT_USER"), os.environ.get("ERPNEXT_PASSWORD")
        if not (user and password):
            sys.exit("Set ERPNEXT_API_KEY/ERPNEXT_API_SECRET or ERPNEXT_USER/ERPNEXT_PASSWORD")
        try:
            client.post("/api/method/login", {"usr": user, "pwd": password})
        except ApiError as exc:
            sys.exit(f"login failed: {exc}")

    company, abbr = resolve_identity(client, args.company, args.abbr)
    changes = collect_changes(client, company, abbr)
    for change in changes:
        print(f"{change.action:8} {change.kind:15} {change.target}  {change.summary()}")
    print(f"\n{len(changes)} change(s)")

    if args.apply and changes:
        for change in changes:
            apply_change(client, change, company)
        print("applied")
    elif not args.apply:
        print("dry run (use --apply to write)")
    else:
        print("nothing to do")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
