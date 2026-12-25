"""One-time data migration for the DEC-163 Egypt configuration.

The declarative config in `config.yaml` can create and disable records, but it
cannot rename a document, merge one group into another, move existing items
between groups, or move opening stock out of a warehouse it is about to
disable. This script performs those data moves through the REST API.

Run it before `apply.py` on an existing site (so items and stock leave the
groups/warehouses that the config deletes or disables), then run it again after
`apply.py` to assign parties to the new supplier/customer groups. Every step is
idempotent: a second run changes nothing.

Before planning, a preflight check blocks the whole run (without writing
anything) when the target `Stores - {abbr}` warehouse or the `General` item
group is missing, or when stock in a soon-disabled warehouse is negative or
belongs to a batch/serial-tracked item that needs a manual transfer.

Stock transfers carry a deterministic `remarks` key. A draft left behind by a
crash is submitted on the next run instead of creating a second Stock Entry;
an already submitted entry is skipped. Non-idempotent creates and submits are
sent without automatic retry.

Usage (credentials from the environment, never hard-coded):
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... \\
    python3 infra/erpnext-config/migrate_egypt_config.py [--apply]

Without `--apply` it prints the plan only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from apply import ApiError, Client, _query, _quoted, resolve_identity

DEFAULT_ITEM_GROUP = "General"
ITEM_GROUP_ROOT = "All Item Groups"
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
SUPPLIER_GROUP_ROOT = "All Supplier Groups"
IMPORT_GROUP = "Import (China)"
SUPPLIER_GROUPS = ("Local", IMPORT_GROUP, "Shipping/Courier", "Packaging", "Services")
CUSTOMER_GROUP_TARGET = "Individual"
CUSTOMER_GROUP_ROOT = "All Customer Groups"
CUSTOMER_GROUPS = ("Individual", "Commercial")
TERRITORY = "Egypt"
TERRITORY_ROOT = "All Territories"
STOCK_SOURCE_WAREHOUSES = ("Finished Goods", "Work In Progress")
STOCK_TARGET_WAREHOUSE = "Stores"
STOCK_ENTRY_TYPE = "Material Transfer"


class MigrationBlocked(RuntimeError):
    """The site state is not safe to migrate automatically; nothing was written."""


@dataclass(frozen=True)
class Change:
    """One planned write. `payload` is sent as-is to the REST endpoint."""

    kind: str
    target: str
    action: str
    payload: dict[str, Any]

    def summary(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True)


def _group_changes(
    groups: list[dict[str, Any]],
    *,
    kind: str,
    doctype: str,
    target: str,
    root: str,
    keep: set[str],
    preferred: str | None = None,
) -> list[Change]:
    """Rename the first old group to `target` when absent, merge all others.

    Renaming/merging (rather than deleting) updates references on submitted
    vouchers and parties, so the config's delete records become no-ops and
    history is never broken.
    """
    names = {str(group["name"]) for group in groups}
    sources = sorted(name for name in names if name not in keep and name not in {target, root})
    if not sources:
        return []
    changes: list[Change] = []
    if target in names:
        remaining = sources
    else:
        rename_source = preferred if preferred in sources else sources[0]
        changes.append(
            Change(
                kind,
                f"{rename_source} -> {target}",
                "rename",
                {
                    "doctype": doctype,
                    "old_name": rename_source,
                    "new_name": target,
                    "merge": 0,
                },
            )
        )
        remaining = [name for name in sources if name != rename_source]
    for name in remaining:
        changes.append(
            Change(
                kind,
                f"{name} -> {target}",
                "merge",
                {
                    "doctype": doctype,
                    "old_name": name,
                    "new_name": target,
                    "merge": 1,
                },
            )
        )
    return changes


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
    LinkExistsError), and deleting it would break history. Renaming/merging
    keeps the voucher and repoints its classification to General, so the shop
    ends with one item group without losing a document. Empty groups are
    removed by the same merge, so the config's delete records become no-ops.
    """
    return _group_changes(
        groups,
        kind="item_group",
        doctype="Item Group",
        target=DEFAULT_ITEM_GROUP,
        root=ITEM_GROUP_ROOT,
        keep=set(),
        preferred="Accessories",
    )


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


def plan_supplier_group_consolidation(groups: list[dict[str, Any]]) -> list[Change]:
    """Merge every non-Egyptian supplier group into Local, never delete it."""
    return _group_changes(
        groups,
        kind="supplier_group",
        doctype="Supplier Group",
        target=SUPPLIER_GROUP_TARGET,
        root=SUPPLIER_GROUP_ROOT,
        keep=set(SUPPLIER_GROUPS),
        preferred=SUPPLIER_GROUP_SOURCE,
    )


def plan_customer_group_consolidation(groups: list[dict[str, Any]]) -> list[Change]:
    """Merge every non-Egyptian customer group into Individual."""
    return _group_changes(
        groups,
        kind="customer_group",
        doctype="Customer Group",
        target=CUSTOMER_GROUP_TARGET,
        root=CUSTOMER_GROUP_ROOT,
        keep=set(CUSTOMER_GROUPS),
    )


def plan_territory_consolidation(territories: list[dict[str, Any]]) -> list[Change]:
    """Merge every non-Egyptian territory into Egypt."""
    return _group_changes(
        territories,
        kind="territory",
        doctype="Territory",
        target=TERRITORY,
        root=TERRITORY_ROOT,
        keep=set(),
    )


def _effective_names(names: set[str], changes: list[Change], target: str) -> set[str]:
    result = set(names)
    for change in changes:
        result.discard(str(change.payload["old_name"]))
        result.add(target)
    return result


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


def _territory_names(territories: Iterable[dict[str, Any] | str] | None) -> set[str]:
    if territories is None:
        return {TERRITORY}
    return {str(item["name"]) if isinstance(item, dict) else str(item) for item in territories}


def plan_customer_assignments(
    customers: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    territories: Iterable[dict[str, Any] | str] | None = None,
) -> list[Change]:
    """Put every customer in Individual/Commercial and in Egypt.

    Missing target groups or territory are skipped rather than failing mid-run;
    on a fresh site the post-config run applies them once `apply.py` has
    created Egypt / Individual.
    """
    names = {str(group["name"]) for group in groups}
    territory_names = _territory_names(territories)
    changes: list[Change] = []
    for customer in customers:
        payload: dict[str, Any] = {}
        current_group = str(customer.get("customer_group") or "")
        if current_group not in CUSTOMER_GROUPS and "Individual" in names:
            payload["customer_group"] = "Individual"
        if TERRITORY in territory_names and str(customer.get("territory") or "") != TERRITORY:
            payload["territory"] = TERRITORY
        if payload:
            changes.append(Change("customer", str(customer["name"]), "update", payload))
    return changes


def stock_transfer_remarks(
    warehouse: str,
    target_warehouse: str,
    items: list[dict[str, Any]],
    company: str = "",
) -> str:
    """Stable idempotency key stored on the Stock Entry `remarks` field."""
    canonical = [
        {
            "item_code": str(item["item_code"]),
            "qty": format(float(item["qty"]), ".12g"),
            "uom": str(item["uom"]),
        }
        for item in sorted(items, key=lambda row: (str(row["item_code"]), str(row["uom"])))
    ]
    digest = hashlib.sha256(
        json.dumps(
            {
                "company": company,
                "items": canonical,
                "target": target_warehouse,
                "warehouse": warehouse,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()[:16]
    return f"DEC-163 stock transfer {warehouse} -> {target_warehouse} [{digest}]"


def plan_stock_transfers(
    bins: list[dict[str, Any]],
    *,
    source_warehouses: tuple[str, ...] = STOCK_SOURCE_WAREHOUSES,
    target_warehouse: str = STOCK_TARGET_WAREHOUSE,
    company: str | None = None,
    existing_entries: list[dict[str, Any]] | None = None,
) -> list[Change]:
    """Move positive stock from soon-disabled warehouses to Stores.

    One Material Transfer per source warehouse keeps the ledger readable and
    lets the transfer carry every item in that warehouse in a single voucher.
    Existing entries with the same deterministic `remarks` key are reused: a
    submitted one skips the transfer, a single draft is resumed (submitted),
    and two live drafts for the same key block the run.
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
    entries = list(existing_entries or [])
    for warehouse, rows in sorted(by_warehouse.items()):
        items = [
            {
                "item_code": str(row["item_code"]),
                "qty": float(row["actual_qty"]),
                "uom": str(row.get("stock_uom") or "Nos"),
                "s_warehouse": warehouse,
                "t_warehouse": target_warehouse,
            }
            for row in sorted(rows, key=lambda row: str(row["item_code"]))
        ]
        remarks = stock_transfer_remarks(warehouse, target_warehouse, items, company or "")
        matches = [
            entry
            for entry in entries
            if str(entry.get("remarks") or "") == remarks
            and (
                company is None or not entry.get("company") or str(entry.get("company")) == company
            )
        ]
        if any(int(entry.get("docstatus") or 0) == 1 for entry in matches):
            continue
        drafts = [entry for entry in matches if int(entry.get("docstatus") or 0) == 0]
        if len(drafts) > 1:
            names = ", ".join(str(entry.get("name")) for entry in drafts)
            raise MigrationBlocked(
                f"Multiple draft Stock Entries share the migration key for {warehouse}: "
                f"{names}. Cancel the extra draft(s) before re-running."
            )
        if drafts:
            changes.append(
                Change(
                    "stock_transfer",
                    warehouse,
                    "submit",
                    {"name": str(drafts[0]["name"]), "remarks": remarks},
                )
            )
            continue
        changes.append(
            Change(
                "stock_transfer",
                warehouse,
                "create",
                {
                    "stock_entry_type": STOCK_ENTRY_TYPE,
                    "purpose": STOCK_ENTRY_TYPE,
                    "from_warehouse": warehouse,
                    "to_warehouse": target_warehouse,
                    "remarks": remarks,
                    "items": items,
                },
            )
        )
    return changes


def preflight_blockers(
    *,
    company: str,
    abbr: str,
    item_group_names: set[str],
    warehouses: list[dict[str, Any]],
    items: list[dict[str, Any]],
    bins: list[dict[str, Any]],
) -> list[str]:
    """Human-actionable reasons the migration must refuse to write anything."""
    blockers: list[str] = []
    if DEFAULT_ITEM_GROUP not in item_group_names:
        blockers.append(
            f"Item group {DEFAULT_ITEM_GROUP!r} is missing and cannot be created by a "
            "group rename. Create it (or keep an old item group so it can be renamed) "
            "before running the migration."
        )

    def belongs_to_company(row: dict[str, Any]) -> bool:
        value = row.get("company")
        return not value or str(value) == company

    company_warehouses = {str(row["name"]): row for row in warehouses if belongs_to_company(row)}
    target = f"{STOCK_TARGET_WAREHOUSE} - {abbr}"
    target_row = company_warehouses.get(target)
    if target_row is None:
        blockers.append(
            f"Target warehouse {target!r} is missing for {company}. Create/enable it "
            "before moving stock out of the retired warehouses."
        )
    else:
        if int(target_row.get("disabled") or 0):
            blockers.append(f"Target warehouse {target!r} is disabled; enable it first.")
        if int(target_row.get("is_group") or 0):
            blockers.append(f"Target warehouse {target!r} is a group, not a leaf warehouse.")

    items_by_name = {str(row["name"]): row for row in items}
    company_bins = [row for row in bins if belongs_to_company(row)]
    for row in company_bins:
        warehouse = str(row.get("warehouse") or "")
        base = warehouse.rsplit(" - ", 1)[0]
        if base not in STOCK_SOURCE_WAREHOUSES:
            continue
        quantity = float(row.get("actual_qty") or 0)
        item_code = str(row.get("item_code") or "")
        if quantity < 0:
            blockers.append(
                f"Negative stock ({quantity}) for {item_code} in {warehouse}; correct the "
                "inventory before the warehouse is disabled."
            )
            continue
        if quantity <= 0:
            continue
        warehouse_row = company_warehouses.get(warehouse)
        if warehouse_row is None:
            blockers.append(
                f"Stock bin for {item_code} references missing warehouse {warehouse!r}."
            )
        elif int(warehouse_row.get("disabled") or 0):
            blockers.append(
                f"Warehouse {warehouse!r} is disabled but still holds {quantity} of "
                f"{item_code}; enable it so the stock can be moved to {target!r}."
            )
        item = items_by_name.get(item_code)
        if item is None:
            blockers.append(
                f"Stock bin for {item_code} in {warehouse!r} references a missing Item."
            )
        elif int(item.get("has_batch_no") or 0) or int(item.get("has_serial_no") or 0):
            blockers.append(
                f"Item {item_code} in {warehouse!r} uses batch/serial tracking; automatic "
                "stock transfer is not supported. Move its stock manually with batch/serial "
                f"details before disabling {warehouse!r}."
            )
    return blockers


def _fetch_all(client: Client, doctype: str, fields: list[str]) -> list[dict[str, Any]]:
    path = "/api/resource/" + _quoted(doctype) + _query([], fields) + "&limit_page_length=0"
    return list(client.get(path)["data"])


def collect_changes(client: Client, company: str, abbr: str) -> list[Change]:
    groups = _fetch_all(client, "Item Group", ["name", "parent_item_group", "is_group"])
    items = _fetch_all(
        client,
        "Item",
        ["name", "item_group", "has_batch_no", "has_serial_no"],
    )
    supplier_groups = _fetch_all(
        client, "Supplier Group", ["name", "parent_supplier_group", "is_group"]
    )
    suppliers = _fetch_all(client, "Supplier", ["name", "supplier_group", "country"])
    customer_groups = _fetch_all(
        client, "Customer Group", ["name", "parent_customer_group", "is_group"]
    )
    customers = _fetch_all(client, "Customer", ["name", "customer_group", "territory"])
    territories = _fetch_all(client, "Territory", ["name", "parent_territory", "is_group"])
    warehouses = _fetch_all(
        client,
        "Warehouse",
        ["name", "warehouse_name", "company", "disabled", "is_group"],
    )
    raw_bins = _fetch_all(
        client,
        "Bin",
        ["item_code", "warehouse", "company", "actual_qty", "stock_uom"],
    )
    bins = [row for row in raw_bins if not row.get("company") or str(row.get("company")) == company]
    raw_entries = _fetch_all(
        client,
        "Stock Entry",
        ["name", "remarks", "docstatus", "company", "stock_entry_type"],
    )
    existing_entries = [
        row
        for row in raw_entries
        if str(row.get("stock_entry_type") or "") == STOCK_ENTRY_TYPE
        and (not row.get("company") or str(row.get("company")) == company)
    ]

    # A rename/merge changes the group set used by the assignment planners below.
    group_changes = plan_item_group_consolidation(groups)
    item_group_names = _effective_names(
        {str(group["name"]) for group in groups}, group_changes, DEFAULT_ITEM_GROUP
    )
    supplier_group_changes = plan_supplier_group_consolidation(supplier_groups)
    supplier_group_names = _effective_names(
        {str(group["name"]) for group in supplier_groups},
        supplier_group_changes,
        SUPPLIER_GROUP_TARGET,
    )
    customer_group_changes = plan_customer_group_consolidation(customer_groups)
    customer_group_names = _effective_names(
        {str(group["name"]) for group in customer_groups},
        customer_group_changes,
        CUSTOMER_GROUP_TARGET,
    )
    territory_changes = plan_territory_consolidation(territories)
    territory_names = _effective_names(
        {str(group["name"]) for group in territories}, territory_changes, TERRITORY
    )

    blockers = preflight_blockers(
        company=company,
        abbr=abbr,
        item_group_names=item_group_names,
        warehouses=warehouses,
        items=items,
        bins=bins,
    )
    if blockers:
        raise MigrationBlocked(
            "Migration blocked; no changes were written:\n- " + "\n- ".join(blockers)
        )

    return (
        group_changes
        + plan_item_moves(items)
        + supplier_group_changes
        + customer_group_changes
        + territory_changes
        + plan_supplier_assignments(suppliers, [{"name": name} for name in supplier_group_names])
        + plan_customer_assignments(
            customers,
            [{"name": name} for name in customer_group_names],
            sorted(territory_names),
        )
        + plan_stock_transfers(
            bins,
            target_warehouse=f"{STOCK_TARGET_WAREHOUSE} - {abbr}",
            company=company,
            existing_entries=existing_entries,
        )
    )


def apply_change(client: Client, change: Change, company: str) -> None:
    if change.kind in {"item_group", "supplier_group", "customer_group", "territory"}:
        client.post("/api/method/frappe.client.rename_doc", change.payload, retry=False)
        return
    if change.kind in {"item", "supplier", "customer"}:
        doctype = {"item": "Item", "supplier": "Supplier", "customer": "Customer"}[change.kind]
        client.put(
            "/api/resource/" + _quoted(doctype) + "/" + _quoted(change.target),
            change.payload,
        )
        return
    if change.kind == "stock_transfer":
        if change.action == "submit":
            name = str(change.payload["name"])
            document = client.get("/api/resource/Stock%20Entry/" + _quoted(name))["data"]
            client.post(
                "/api/method/frappe.client.submit",
                {"doc": json.dumps(document)},
                retry=False,
            )
            return
        if change.action != "create":
            raise ValueError(f"unknown stock transfer action: {change.action}")
        payload = {**change.payload, "company": company}
        document = client.post("/api/resource/" + _quoted("Stock Entry"), payload, retry=False)[
            "data"
        ]
        client.post(
            "/api/method/frappe.client.submit",
            {"doc": json.dumps(document)},
            retry=False,
        )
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
    try:
        changes = collect_changes(client, company, abbr)
    except MigrationBlocked as exc:
        print(str(exc), file=sys.stderr)
        return 2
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
