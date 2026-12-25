"""Data migration for the DEC-183 Arabic UOM records.

On an upgraded store ERPNext still has the English ``Dozen`` and ``Nos`` UOM
records, while ``config.yaml`` and the application now use the canonical
Arabic names ``دستة`` and ``قطعة``. Applying the config without migrating
first would create duplicate UOMs beside the old ones (and disable the old
records). This script renames (or merges, when the Arabic target already
exists) the two legacy UOM records through the ERPNext REST API; Frappe's
``rename_doc`` updates every Link field and Single that points at the UOM
(Item stock/purchase/sales UOM, UOM Conversion Detail, Item Price, Item
Barcode, Bin, Stock Ledger Entry, transaction rows, UOM Conversion Factor and
Stock Settings).

The one governed field that is a Select rather than a Link is
``Item.custom_price_uom``. Its stored values are updated in a second pass
through ``dukkan_guard.setup.migrate_legacy_uom_field_values`` so no Item save
hooks or stock movements run during the migration.

All link updates run inside Frappe's ``rename_doc`` transaction. **Take a
database backup before running this on production data**; the same is true of
every migration. The SQL footprint is a rename of the ``tabUOM`` rows plus the
Link-field rewrites performed by ``rename_doc`` (see the README).

Every step is idempotent: a second run finds no legacy UOM or legacy
``custom_price_uom`` value and plans no changes. Run it before ``apply.py`` on
an existing site; ``dukkan_guard.setup.apply_configuration`` also runs it
before every config apply, and ``prepare_first_run`` enqueues it on every
stack start.

Usage (credentials from the environment, never hard-coded):
  ERPNEXT_URL=... ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \\
    python3 infra/erpnext-config/migrate_uom_arabic.py [--apply]

Without ``--apply`` it prints the plan only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from apply import ApiError, Client, _quoted


@dataclass(frozen=True)
class Change:
    """One planned write. ``payload`` is sent as-is to the REST endpoint."""

    kind: str
    target: str
    action: str
    payload: dict[str, Any]

    def summary(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True)


# Local copy of `rules_engine.units.LEGACY_UOM_RENAMES` (DEC-183). Keep them
# identical; the migration tests assert the two maps do not drift. The script
# also runs inside the ERPNext container without the workspace packages.
UOM_RENAMES: Mapping[str, str] = {
    "Dozen": "دستة",
    "Nos": "قطعة",
}


def plan_uom_renames(
    existing: Iterable[str],
    renames: Mapping[str, str] = UOM_RENAMES,
) -> list[Change]:
    """Rename each legacy UOM to its Arabic name, merging if both exist."""
    names = {str(name) for name in existing}
    changes: list[Change] = []
    for old, new in renames.items():
        if old not in names or old == new:
            continue
        merge = new in names
        changes.append(
            Change(
                "record_rename",
                f"UOM: {old} -> {new}",
                "merge" if merge else "rename",
                {
                    "doctype": "UOM",
                    "old_name": old,
                    "new_name": new,
                    "merge": 1 if merge else 0,
                },
            )
        )
        names.discard(old)
        if not merge:
            names.add(new)
    return changes


def plan_item_price_uom_updates(items: Iterable[Mapping[str, Any]]) -> list[Change]:
    """Update legacy ``Item.custom_price_uom`` Select values to Arabic.

    ``custom_price_uom`` is a Select field, not a Link, so ``rename_doc``
    cannot rewrite it. Each affected item becomes one update through the
    governed ``dukkan_guard.setup.migrate_legacy_uom_field_values`` endpoint.
    """
    changes: list[Change] = []
    for row in sorted(items, key=lambda item: str(item.get("name") or "")):
        item_code = str(row.get("name") or "")
        value = str(row.get("custom_price_uom") or "")
        target = UOM_RENAMES.get(value)
        if not item_code or not target:
            continue
        changes.append(
            Change(
                "item_price_uom",
                f"Item: {item_code}.custom_price_uom {value} -> {target}",
                "update",
                {
                    "item_code": item_code,
                    "current_value": value,
                    "new_value": target,
                },
            )
        )
    return changes


def _fetch_all(client: Client, doctype: str, fields: list[str]) -> list[dict[str, Any]]:
    path = "/api/resource/" + _quoted(doctype) + "?fields=" + _quoted(json.dumps(fields))
    path += "&limit_page_length=0"
    return list(client.get(path).get("data") or [])


def _fetch_uom_names(client: Client) -> list[str]:
    return [
        str(row["name"])
        for row in _fetch_all(client, "UOM", ["name"])
        if row.get("name") is not None
    ]


def _fetch_items_price_uom(client: Client) -> list[dict[str, Any]]:
    items = _fetch_all(client, "Item", ["name", "custom_price_uom"])
    return [row for row in items if str(row.get("custom_price_uom") or "") in UOM_RENAMES]


def collect_changes(client: Client) -> list[Change]:
    """Fetch the live state and return the complete DEC-183 UOM plan."""
    changes = plan_uom_renames(_fetch_uom_names(client))
    changes.extend(plan_item_price_uom_updates(_fetch_items_price_uom(client)))
    return changes


def apply_change(client: Client, change: Change) -> None:
    """Write one planned change through the ERPNext REST API."""
    if change.kind == "record_rename":
        client.post("/api/method/frappe.client.rename_doc", change.payload, retry=False)
        return
    if change.kind == "item_price_uom":
        client.post(
            "/api/method/dukkan_guard.setup.migrate_legacy_uom_field_values",
            {
                "updates": [
                    {
                        "item_code": change.payload["item_code"],
                        "new_value": change.payload["new_value"],
                    }
                ]
            },
            retry=False,
        )
        return
    raise ValueError(f"unknown change kind: {change.kind}")


TRANSIENT_API_MARKERS = ("QueryDeadlockError", "Deadlock", "Lock wait timeout")
RETRY_DELAYS = (1, 2, 4)


def _is_transient_api_error(exc: ApiError) -> bool:
    return exc.code in {502, 503, 504} or any(
        marker in str(exc) for marker in TRANSIENT_API_MARKERS
    )


def apply_plan(client: Client, changes: list[Change]) -> int:
    """Apply a plan, re-planning after bounded transient errors.

    A concurrent Frappe request can update the User session row and surface a
    ``QueryDeadlockError`` after the rename already committed. Re-fetching the
    plan tells us whether the change still needs to run before retrying; real
    errors and exhausted retries are raised explicitly.
    """
    for change in changes:
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                apply_change(client, change)
                break
            except ApiError as exc:
                if not _is_transient_api_error(exc):
                    raise
                remaining = collect_changes(client)
                if change not in remaining:
                    break
                if attempt == len(RETRY_DELAYS):
                    raise
                print(
                    f"transient error in {change.kind} {change.target}; retrying",
                    file=sys.stderr,
                )
                time.sleep(RETRY_DELAYS[attempt])
    return len(changes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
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

    changes = collect_changes(client)
    for change in changes:
        print(f"{change.action:8} {change.kind:22} {change.target}  {change.summary()}")
    print(f"\n{len(changes)} change(s)")

    if args.apply and changes:
        apply_plan(client, changes)
        print("applied")
    elif not args.apply:
        print("dry run (use --apply to write)")
    else:
        print("nothing to do")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
