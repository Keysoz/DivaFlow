"""Unit tests for the E-05 tier-price sync planner (DEC-137)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "scripts" / "sync_tier_prices.py"
    spec = importlib.util.spec_from_file_location("sync_tier_prices", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plan_item_prices_creates_both_tiers_with_nos_derivation() -> None:
    sync = _load()
    items = [
        {"item_code": "RD-1", "standard_rate": "144", "custom_wholesale_price": "132"},
        {"item_code": "RD-2", "standard_rate": "120", "custom_wholesale_price": "110"},
    ]
    existing = [
        {
            "name": "p1",
            "item_code": "RD-1",
            "price_list": "جملة",
            "uom": "Dozen",
            "price_list_rate": "132",
        }
    ]
    # DEC-183: canonical Arabic UOMs; the legacy Dozen row above is matched
    # as an alias of دستة, so it is not recreated.
    plan = sync.plan_item_prices(items, existing)
    created = {(r["item_code"], r["price_list"], r["uom"]) for r in plan}
    assert ("RD-1", "جملة", "دستة") not in created  # already correct
    assert ("RD-1", "جملة", "قطعة") in created
    assert ("RD-1", "بيع قياسي", "دستة") in created
    assert ("RD-2", "بيع قياسي", "قطعة") in created
    nos = next(
        r
        for r in plan
        if r["item_code"] == "RD-2" and r["uom"] == "قطعة" and r["price_list"] == "بيع قياسي"
    )
    assert nos["rate"] == "10.00"


def test_plan_item_prices_updates_stale_rate() -> None:
    sync = _load()
    items = [{"item_code": "RD-1", "standard_rate": "144", "custom_wholesale_price": "130"}]
    existing = [
        {
            "name": "p1",
            "item_code": "RD-1",
            "price_list": "جملة",
            "uom": "Dozen",
            "price_list_rate": "132",
        }
    ]
    plan = sync.plan_item_prices(items, existing)
    updates = [r for r in plan if r["action"] == "update"]
    assert updates and updates[0]["name"] == "p1" and updates[0]["rate"] == "130.00"


def test_customer_default_price_list_rule() -> None:
    sync = _load()
    assert sync.customer_price_list("Ahmed Ramadan") == "جملة"
    assert sync.customer_price_list("Cash Customer") == "بيع قياسي"
    assert sync.customer_price_list("عميل") == "بيع قياسي"
    plan = sync.plan_customer_defaults(
        [
            {"name": "Ahmed Ramadan", "default_price_list": None},
            {"name": "Cash Customer", "default_price_list": "بيع قياسي"},
        ]
    )
    assert plan == [{"name": "Ahmed Ramadan", "default_price_list": "جملة"}]


def test_standard_selling_price_list_is_configured() -> None:
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    records = {
        record["match"].get("price_list_name"): record["set"]
        for record in config["records"]
        if record.get("doctype") == "Price List"
    }
    assert records["بيع قياسي"] == {
        "buying": 0,
        "selling": 1,
        "currency": "EGP",
        "enabled": 1,
    }
    assert records["جملة"] == {
        "buying": 0,
        "selling": 1,
        "currency": "EGP",
        "enabled": 1,
    }
