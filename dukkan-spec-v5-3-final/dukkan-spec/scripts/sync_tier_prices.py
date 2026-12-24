#!/usr/bin/env python3
"""Sync per-tier Item Prices and customer default price lists (TASK-E-05).

The Item form is the source of truth (DEC-100): `standard_rate` feeds the
Arabic selling price list (`بيع قياسي`) and `custom_wholesale_price` feeds
the wholesale list (`جملة`), each as a دستة row plus its دستة/12 قطعة row
(DEC-170 Arabic record names; DEC-183 canonical Arabic UOMs, with legacy
دستة/قطعة rows matched as aliases until migrate_uom_arabic.py renames them).
The save hooks in `dukkan_guard.events`
maintain rows for items saved through the Desk, but rows written before a
list existed are never backfilled — this script closes that gap
idempotently.

Customers get `default_price_list`: `جملة` for named reseller customers,
`بيع قياسي` for generic cash-counter names (contains "Cash" or the generic
"عميل"). Price *editing* stays manager-only in ERPNext DocPerms (verified
for E-05; this script runs as Administrator and is an ops tool, not a user
feature).

Credentials from the environment, writes are limited to Item Price
rows and Customer.default_price_list:
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... \
      python3 scripts/sync_tier_prices.py
"""

import json
import os
import sys
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import httpx

BASE = os.environ.get("ERPNEXT_URL", "").rstrip("/")
USER = os.environ.get("ERPNEXT_USER", "")
PASSWORD = os.environ.get("ERPNEXT_PASSWORD", "")
CENT = Decimal("0.01")
PCS_PER_DOZEN = Decimal(12)
STANDARD = "بيع قياسي"
WHOLESALE = "جملة"
UOM_DOZEN = "دستة"
UOM_PIECE = "قطعة"
LEGACY_UOM_ALIASES = {"Dozen": UOM_DOZEN, "Nos": UOM_PIECE}


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def customer_price_list(name: str) -> str:
    """Generic cash-counter customers pay the selling list; named
    reseller customers pay the wholesale tier (OPEN-03 default)."""
    lowered = name.strip().lower()
    if "cash" in lowered or name.strip() == "عميل":
        return STANDARD
    return WHOLESALE


def plan_item_prices(
    items: list[dict[str, Any]], existing: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Item Price rows to create/update so both tiers mirror the Item."""
    current = {
        (
            row["item_code"],
            row["price_list"],
            LEGACY_UOM_ALIASES.get(str(row["uom"]), row["uom"]),
        ): row
        for row in existing
    }
    plan: list[dict[str, Any]] = []
    for item in items:
        code = str(item["item_code"])
        sources = {
            WHOLESALE: _money(item.get("custom_wholesale_price")),
            STANDARD: _money(item.get("standard_rate")),
        }
        for price_list, dozen_rate in sources.items():
            if dozen_rate <= 0:
                continue
            for uom, rate in (
                (UOM_DOZEN, dozen_rate),
                (UOM_PIECE, _money(dozen_rate / PCS_PER_DOZEN)),
            ):
                row = current.get((code, price_list, uom))
                if row is None:
                    plan.append(
                        {
                            "action": "create",
                            "item_code": code,
                            "price_list": price_list,
                            "uom": uom,
                            "rate": str(rate),
                            "name": None,
                        }
                    )
                elif abs(_money(row.get("price_list_rate")) - rate) > Decimal("0.0001"):
                    plan.append(
                        {
                            "action": "update",
                            "item_code": code,
                            "price_list": price_list,
                            "uom": uom,
                            "rate": str(rate),
                            "name": row["name"],
                        }
                    )
    return plan


def plan_customer_defaults(
    customers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Customers whose default price list differs from the tier rule."""
    plan = []
    for customer in customers:
        target = customer_price_list(str(customer["name"]))
        if customer.get("default_price_list") != target:
            plan.append({"name": customer["name"], "default_price_list": target})
    return plan


def main() -> int:
    if not (BASE and USER and PASSWORD):
        sys.exit("Set ERPNEXT_URL, ERPNEXT_USER and ERPNEXT_PASSWORD")
    with httpx.Client(base_url=BASE, timeout=120) as client:
        client.post("/api/method/login", data={"usr": USER, "pwd": PASSWORD}).raise_for_status()

        def get(doctype: str, filters: list[Any], fields: list[str]) -> list[dict[str, Any]]:
            response = client.get(
                f"/api/resource/{doctype}",
                params={
                    "filters": json.dumps(filters),
                    "fields": json.dumps(fields),
                    "limit_page_length": "0",
                },
            )
            response.raise_for_status()
            return cast(list[dict[str, Any]], response.json()["data"])

        lists = get(
            "Price List",
            [["Price List", "name", "=", STANDARD]],
            ["name"],
        )
        if not lists:
            client.post(
                "/api/resource/Price List",
                json={
                    "price_list_name": STANDARD,
                    "selling": 1,
                    "currency": "EGP",
                    "enabled": 1,
                },
            ).raise_for_status()
            print(f"created price list {STANDARD}")

        items = get(
            "Item",
            [["Item", "disabled", "=", 0]],
            ["item_code", "standard_rate", "custom_wholesale_price"],
        )
        existing = get(
            "Item Price",
            [["Item Price", "price_list", "in", [STANDARD, WHOLESALE]]],
            ["name", "item_code", "price_list", "uom", "price_list_rate"],
        )
        price_plan = plan_item_prices(items, existing)
        for row in price_plan:
            payload = {
                "item_code": row["item_code"],
                "price_list": row["price_list"],
                "uom": row["uom"],
                "price_list_rate": float(row["rate"]),
                "currency": "EGP",
                "selling": 1,
                "buying": 0,
            }
            if row["action"] == "create":
                response = client.post("/api/resource/Item Price", json=payload)
                if not response.is_success:
                    # Inserting the دستة row auto-creates its قطعة row via
                    # the Item Price hooks; a duplicate here means the row
                    # now exists. The re-plan below verifies the rate.
                    if "ItemPriceDuplicateItem" in response.text:
                        print(
                            f"note: {row['item_code']} {row['price_list']} "
                            f"{row['uom']} already exists (auto-created)"
                        )
                        continue
                    print(f"CREATE FAILED {row}: {response.text[:500]}")
                    raise SystemExit(1)
            else:
                response = client.put(
                    f"/api/resource/Item Price/{row['name']}",
                    json={"price_list_rate": float(row["rate"])},
                )
                if not response.is_success:
                    print(f"UPDATE FAILED {row}: {response.text[:500]}")
                    raise SystemExit(1)

        remaining = plan_item_prices(
            items,
            get(
                "Item Price",
                [["Item Price", "price_list", "in", [STANDARD, WHOLESALE]]],
                ["name", "item_code", "price_list", "uom", "price_list_rate"],
            ),
        )

        customers = get(
            "Customer",
            [["Customer", "disabled", "=", 0]],
            ["name", "default_price_list"],
        )
        customer_plan = plan_customer_defaults(customers)
        for row in customer_plan:
            client.put(
                f"/api/resource/Customer/{row['name']}",
                json={"default_price_list": row["default_price_list"]},
            ).raise_for_status()

    missing = [
        item["item_code"]
        for item in items
        if _money(item.get("standard_rate")) <= 0
        and _money(item.get("custom_wholesale_price")) <= 0
    ]
    print(
        json.dumps(
            {
                "price_rows_changed": len(price_plan),
                "customers_changed": len(customer_plan),
                "items_without_any_price": missing,
                "remaining_diffs": remaining,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 1 if remaining else 0


if __name__ == "__main__":
    sys.exit(main())
