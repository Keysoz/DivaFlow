"""Pins for the DEC-163 Egypt configuration and its data migration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from migrate_egypt_config import (
    Change,
    plan_customer_assignments,
    plan_item_group_consolidation,
    plan_item_group_rename,
    plan_item_moves,
    plan_stock_transfers,
    plan_supplier_assignments,
    plan_supplier_group_rename,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"
DESK = ROOT / "infra" / "erpnext-config" / "desk.yaml"


def _config() -> dict[str, Any]:
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _records(doctype: str) -> list[dict[str, Any]]:
    return [row for row in _config()["records"] if row.get("doctype") == doctype]


def _record(doctype: str, field: str, value: str) -> dict[str, Any]:
    for row in _records(doctype):
        if (row.get("match") or {}).get(field) == value:
            return row
    raise AssertionError(f"{doctype} record {field}={value!r} missing")


def test_one_item_group_and_old_groups_are_deleted() -> None:
    created = {
        row["match"]["item_group_name"] for row in _records("Item Group") if not row.get("delete")
    }
    assert created == {"General"}
    deleted = {
        row["match"]["item_group_name"] for row in _records("Item Group") if row.get("delete")
    }
    assert {"Accessories", "Cosmetics", "استانلس", "بوك", "توك"} <= deleted


def test_supplier_customer_and_territory_lists_are_egyptian() -> None:
    supplier_groups = {row["match"]["supplier_group_name"] for row in _records("Supplier Group")}
    assert {"Local", "Import (China)", "Shipping/Courier", "Packaging", "Services"} <= (
        supplier_groups
    )
    customer_groups = {row["match"]["customer_group_name"] for row in _records("Customer Group")}
    assert {"Individual", "Commercial"} <= customer_groups
    assert {"Non Profit", "Government"} <= customer_groups  # delete records, never created
    territories = {row["match"]["territory_name"] for row in _records("Territory")}
    assert "Egypt" in territories
    assert "Rest Of The World" in territories  # delete record


def test_chart_has_egyptian_accounts_and_keeps_opening_accounts() -> None:
    accounts = {
        row["match"]["account_name"]: row
        for row in _records("Account")
        if "account_name" in (row.get("match") or {})
    }
    for name in (
        "Bank Misr",
        "Digital Wallets",
        "Vodafone Cash",
        "InstaPay",
        "ECash",
        "WePay",
        "Shop Rent",
        "Packaging",
        "Shop Maintenance",
        "نقدي",
        "المبيعات",
        "خدمة",
        "تجاوز عن الفارق",
    ):
        assert name in accounts, name
    for english_duplicate in ("Cash", "Sales", "Service", "Write Off"):
        assert accounts[english_duplicate].get("create") is False
        assert accounts[english_duplicate]["set"]["disabled"] == 1

    sweeps = {row["doctype"]: row for row in _config()["record_sweeps"]}
    keep = set(sweeps["Account"]["keep"])
    assert "Temporary Opening - {abbr}" in keep
    assert "Bank Misr - {abbr}" in keep
    assert "نقدي - {abbr}" in keep
    assert "Cost of Goods Sold - {abbr}" in keep


def test_seven_payment_modes_and_old_modes_disabled() -> None:
    modes = {row["match"]["mode_of_payment"]: row for row in _records("Mode of Payment")}
    for name in ("Cash", "Bank Transfer", "Card", "Vodafone Cash", "InstaPay", "ECash", "WePay"):
        assert modes[name]["set"]["enabled"] == 1, name
    for old in ("Cheque", "Credit Card", "Bank Draft", "Wire Transfer"):
        assert modes[old]["set"]["enabled"] == 0
        assert modes[old].get("create") is False


def test_price_lists_warehouses_and_counter_profile() -> None:
    price_lists = {row["match"]["price_list_name"]: row for row in _records("Price List")}
    assert price_lists["Standard Buying"]["set"]["buying"] == 1
    assert price_lists["Standard Selling"]["set"]["selling"] == 1
    assert price_lists["New"]["set"]["enabled"] == 0

    warehouses = {row["match"]["warehouse_name"]: row for row in _records("Warehouse")}
    for name in ("Stores", "Samples", "Goods In Transit", "Shop", "Gallery", "Returns and Defects"):
        assert warehouses[name]["set"].get("disabled", 0) == 0, name
    for retired in ("Finished Goods", "Work In Progress"):
        assert warehouses[retired]["set"]["disabled"] == 1
        assert warehouses[retired].get("create") is False

    profile = _record("POS Profile", "name", "Diva Counter")
    values = profile["set"]
    assert values["warehouse"] == "Stores - {abbr}"
    assert values["currency"] == "EGP"
    assert values["update_stock"] == 1
    assert values["validate_stock_on_save"] == 1
    assert values["print_format"] == "Diva Receipt 80mm"
    payments = profile["children"]["payments"]
    assert len(payments) == 7
    assert [row["mode_of_payment"] for row in payments if row["default"]] == ["Cash"]
    assert profile["children"]["applicable_for_users"] == []


def test_settings_singles_and_workspace_trims() -> None:
    singles = {(row["doctype"], row["field"]): row["value"] for row in _config()["singles"]}
    assert singles[("Stock Settings", "item_group")] == "General"
    assert singles[("Stock Settings", "stock_uom")] == "Dozen"
    assert singles[("Selling Settings", "selling_price_list")] == "Standard Selling"
    assert singles[("Buying Settings", "buying_price_list")] == "Standard Buying"
    for field in (
        "enable_subscription",
        "enable_common_party_accounting",
        "automatically_process_deferred_accounting_entry",
        "add_taxes_from_item_tax_template",
        "add_taxes_from_taxes_and_charges_template",
    ):
        assert singles[("Accounts Settings", field)] == 0

    hidden = {row["name"] for row in _config()["workspaces"] if row.get("hidden")}
    assert {"Invoicing", "Payments"} <= hidden

    desk = yaml.safe_load(DESK.read_text(encoding="utf-8"))
    trims = {row["workspace"]: set(row["remove_cards"]) for row in desk["workspace_trims"]}
    assert {"Banking", "Tax & Compliance", "Invoicing & Payments"} <= trims["Accounting"]
    assert {"Subcontracting Reports", "Setup"} <= trims["Buying"]
    assert {"Sales Team Reports", "Pricing"} <= trims["Selling"]


def test_migration_renames_or_merges_item_groups() -> None:
    rename = plan_item_group_rename([{"name": "Accessories"}, {"name": "All Item Groups"}])
    assert len(rename) == 1
    assert rename[0].action == "rename"
    assert rename[0].payload["merge"] == 0

    merge = plan_item_group_rename([{"name": "Accessories"}, {"name": "General"}])
    assert merge[0].action == "merge"
    assert merge[0].payload["merge"] == 1

    assert plan_item_group_rename([{"name": "General"}]) == []


def test_migration_consolidates_referenced_item_groups_by_merging() -> None:
    changes = plan_item_group_consolidation(
        [
            {"name": "All Item Groups"},
            {"name": "Accessories"},
            {"name": "توك"},
            {"name": "بوك"},
        ]
    )
    assert [(change.action, change.payload["old_name"]) for change in changes] == [
        ("rename", "Accessories"),
        ("merge", "بوك"),
        ("merge", "توك"),
    ]
    assert all(change.payload["new_name"] == "General" for change in changes)


def test_migration_moves_items_to_general() -> None:
    changes = plan_item_moves(
        [
            {"name": "DIV-1", "item_group": "توك"},
            {"name": "DIV-2", "item_group": "General"},
            {"name": "DIV-3", "item_group": None},
        ]
    )
    assert [(change.target, change.payload["item_group"]) for change in changes] == [
        ("DIV-1", "General"),
        ("DIV-3", "General"),
    ]


def test_migration_merges_distributor_into_local() -> None:
    merge = plan_supplier_group_rename(
        [{"name": "Distributor"}, {"name": "Local"}, {"name": "All Supplier Groups"}]
    )
    assert merge[0].action == "merge"
    assert merge[0].payload == {
        "doctype": "Supplier Group",
        "old_name": "Distributor",
        "new_name": "Local",
        "merge": 1,
    }


def test_migration_assigns_suppliers_and_customers() -> None:
    groups = [{"name": name} for name in ("Local", "Import (China)", "Individual", "Commercial")]
    suppliers = plan_supplier_assignments(
        [
            {"name": "الصين", "supplier_group": None, "country": "China"},
            {"name": "Ahmed", "supplier_group": None, "country": "Egypt"},
            {"name": "Hima", "supplier_group": "Distributor", "country": "Egypt"},
            {"name": "Courier", "supplier_group": "Shipping/Courier", "country": "Egypt"},
        ],
        groups,
    )
    assert {change.target: change.payload["supplier_group"] for change in suppliers} == {
        "الصين": "Import (China)",
        "Ahmed": "Local",
        "Hima": "Local",
    }

    customers = plan_customer_assignments(
        [
            {"name": "C1", "customer_group": None, "territory": None},
            {"name": "C2", "customer_group": "Commercial", "territory": "Egypt"},
            {"name": "C3", "customer_group": "Government", "territory": "Egypt"},
        ],
        groups,
    )
    assert {change.target: change.payload for change in customers} == {
        "C1": {"customer_group": "Individual", "territory": "Egypt"},
        "C3": {"customer_group": "Individual"},
    }


def test_migration_transfers_only_positive_stock_from_retired_warehouses() -> None:
    changes = plan_stock_transfers(
        [
            {
                "item_code": "A",
                "warehouse": "Finished Goods - DSC",
                "actual_qty": 10,
                "stock_uom": "Dozen",
            },
            {
                "item_code": "B",
                "warehouse": "Finished Goods - DSC",
                "actual_qty": 0,
                "stock_uom": "Dozen",
            },
            {
                "item_code": "C",
                "warehouse": "Work In Progress - DSC",
                "actual_qty": 5,
                "stock_uom": "Nos",
            },
            {
                "item_code": "D",
                "warehouse": "Stores - DSC",
                "actual_qty": 3,
                "stock_uom": "Dozen",
            },
        ],
        target_warehouse="Stores - DSC",
    )
    assert len(changes) == 2
    by_warehouse = {change.target: change for change in changes}
    fg = by_warehouse["Finished Goods - DSC"].payload
    assert fg["to_warehouse"] == "Stores - DSC"
    assert [row["item_code"] for row in fg["items"]] == ["A"]
    assert fg["items"][0]["qty"] == 10.0
    wip = by_warehouse["Work In Progress - DSC"].payload
    assert wip["items"][0]["uom"] == "Nos"


def test_change_summary_is_stable() -> None:
    change = Change("item", "DIV-1", "update", {"item_group": "General"})
    assert change.summary() == '{"item_group": "General"}'
