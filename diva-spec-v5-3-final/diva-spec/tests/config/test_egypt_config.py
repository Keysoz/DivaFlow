"""Pins for the DEC-163 Egypt configuration and its data migration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import pytest
import yaml
from apply import ApiError
from migrate_egypt_config import (
    Change,
    MigrationBlocked,
    apply_change,
    collect_changes,
    plan_customer_assignments,
    plan_customer_group_consolidation,
    plan_item_group_consolidation,
    plan_item_group_rename,
    plan_item_moves,
    plan_stock_transfers,
    plan_supplier_assignments,
    plan_supplier_group_consolidation,
    plan_supplier_group_rename,
    plan_territory_consolidation,
    preflight_blockers,
    stock_transfer_remarks,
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
    assert created == {"عام"}
    deleted = {
        row["match"]["item_group_name"] for row in _records("Item Group") if row.get("delete")
    }
    assert {"Accessories", "Cosmetics", "استانلس", "بوك", "توك"} <= deleted


def test_supplier_customer_and_territory_lists_are_egyptian() -> None:
    supplier_groups = {row["match"]["supplier_group_name"] for row in _records("Supplier Group")}
    assert {"محلي", "استيراد (الصين)", "شحن وشحن سريع", "تغليف", "خدمات"} <= (supplier_groups)
    customer_groups = {row["match"]["customer_group_name"] for row in _records("Customer Group")}
    assert {"أفراد", "تجاري"} <= customer_groups
    assert {"Non Profit", "Government"} <= customer_groups  # delete records, never created
    territories = {row["match"]["territory_name"] for row in _records("Territory")}
    assert "مصر" in territories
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

    account_records = [
        row for row in _records("Account") if "account_name" in (row.get("match") or {})
    ]
    assert all(row["match"].get("company") == "{company}" for row in account_records)

    sweeps = {row["doctype"]: row for row in _config()["record_sweeps"]}
    keep = set(sweeps["Account"]["keep"])
    assert "Temporary Opening - {abbr}" in keep
    assert "Bank Misr - {abbr}" in keep
    assert "نقدي - {abbr}" in keep
    assert "Cost of Goods Sold - {abbr}" in keep


def test_seven_payment_modes_and_old_modes_disabled() -> None:
    modes = {row["match"]["mode_of_payment"]: row for row in _records("Mode of Payment")}
    for name in (
        "نقدي",
        "تحويل بنكي",
        "بطاقة",
        "فودافون كاش",
        "إنستاباي",
        "إي كاش",
        "وي باي",
    ):
        assert modes[name]["set"]["enabled"] == 1, name
    for old in ("شيك", "بطاقة ائتمان", "حوالة مصرفية", "تحويل سلكي"):
        assert modes[old]["set"]["enabled"] == 0
        assert modes[old].get("create") is False


def test_price_lists_warehouses_and_counter_profile() -> None:
    price_lists = {row["match"]["price_list_name"]: row for row in _records("Price List")}
    assert price_lists["شراء قياسي"]["set"]["buying"] == 1
    assert price_lists["بيع قياسي"]["set"]["selling"] == 1
    assert price_lists["جملة"]["set"]["selling"] == 1
    assert price_lists["New"]["set"]["enabled"] == 0

    warehouses = {row["match"]["warehouse_name"]: row for row in _records("Warehouse")}
    for name in ("المخزن", "عينات", "بضاعة بالطريق", "المحل", "صالة العرض", "مرتجعات وتالف"):
        assert warehouses[name]["set"].get("disabled", 0) == 0, name
    for retired in ("Finished Goods", "Work In Progress"):
        assert warehouses[retired]["set"]["disabled"] == 1
        assert warehouses[retired].get("create") is False

    profile = _record("POS Profile", "name", "Dukkan Counter")
    values = profile["set"]
    assert values["warehouse"] == "المخزن - {abbr}"
    assert values["currency"] == "EGP"
    assert values["update_stock"] == 1
    assert values["validate_stock_on_save"] == 1
    assert values["print_format"] == "Dukkan Receipt 80mm"
    payments = profile["children"]["payments"]
    assert len(payments) == 7
    assert [row["mode_of_payment"] for row in payments if row["default"]] == ["نقدي"]
    # POS Next requires a POS Profile User row for the signed-in user; staff
    # users are per-site, so the rows are resolved from roles at apply time.
    assert "applicable_for_users" not in profile["children"]
    role_children = profile["children_from_roles"]["applicable_for_users"]
    assert role_children["roles"] == ["POSNext Cashier", "Nexus POS Manager"]
    assert role_children["include_users"] == ["Administrator"]
    assert role_children["set"] == {"default": 1}


def test_record_order_company_defaults_before_duplicate_disables() -> None:
    """Fresh-install regression: disabling Cash/Sales/Service/Write Off while
    a Company default still points at them fails HTTP 417, and the Company
    save fails if sample_retention_warehouse (Samples) does not exist yet.
    Order must be: Arabic accounts -> Bank/Bank Account -> Warehouses ->
    Company defaults -> English duplicate disables."""
    records = _config()["records"]

    def index_of(doctype: str, **match: Any) -> int:
        for i, row in enumerate(records):
            if row.get("doctype") == doctype and all(
                (row.get("match") or {}).get(k) == v for k, v in match.items()
            ):
                return i
        raise AssertionError(f"{doctype} record {match} missing")

    arabic_cash = index_of("Account", account_name="نقدي")
    arabic_sales = index_of("Account", account_name="المبيعات")
    bank_account = index_of("Bank Account", account_name="Main Account")
    samples = index_of("Warehouse", warehouse_name="عينات")
    company = index_of("Company", name="{company}")
    cash_dup = index_of("Account", account_name="Cash")
    sales_dup = index_of("Account", account_name="Sales")
    service_dup = index_of("Account", account_name="Service")
    writeoff_dup = index_of("Account", account_name="Write Off")
    assert arabic_cash < company and arabic_sales < company
    assert bank_account < company
    assert samples < company
    assert company < cash_dup < sales_dup < service_dup < writeoff_dup


def test_pos_next_settings_are_attached_to_the_counter_profile() -> None:
    """POS Next settings are per-profile; the Dukkan Counter profile must carry
    an enabled POS Settings record from the first config apply, not wait for
    POS Next to lazily create defaults on first POS open."""
    records = _config()["records"]
    profile_at = next(
        i
        for i, row in enumerate(records)
        if row.get("doctype") == "POS Profile"
        and (row.get("match") or {}).get("name") == "Dukkan Counter"
    )
    settings = _record("POS Settings", "pos_profile", "Dukkan Counter")
    assert settings["set"] == {"enabled": 1}
    settings_at = records.index(settings)
    assert profile_at < settings_at


def test_default_counter_customer_uses_the_shop_phone_and_cairo() -> None:
    """DEC-163 follow-up: the walk-in customer is real, complete and site-neutral."""
    governorate = _record("Governorate", "name", "Cairo")
    assert governorate["set"] == {"governorate": "Cairo"}
    customer = _record("Customer", "name", "عميل")
    assert customer["set"] == {
        "customer_name": "عميل",
        "customer_group": "أفراد",
        "territory": "مصر",
        "custom_governorate": "Cairo",
        "default_price_list": "بيع قياسي",
        "customer_primary_contact": "عميل",
        "mobile_no": "{company_phone}",
        "disabled": 0,
    }
    # Customer.mobile_no is read-only and refilled from the primary contact, so
    # the number is owned by a Contact created before the Customer.
    contact = _record("Contact", "name", "عميل")
    assert contact["set"] == {"first_name": "عميل", "mobile_no": "{company_phone}"}
    assert contact["children"]["phone_nos"] == [
        {"phone": "{company_phone}", "is_primary_mobile_no": 1}
    ]
    # The linked master and the phone-bearing contact must exist before the
    # Customer is created or updated.
    records = _config()["records"]
    governorate_at = next(i for i, row in enumerate(records) if row.get("doctype") == "Governorate")
    contact_at = next(
        i
        for i, row in enumerate(records)
        if row.get("doctype") == "Contact" and row["match"].get("name") == "عميل"
    )
    customer_at = next(
        i
        for i, row in enumerate(records)
        if row.get("doctype") == "Customer" and row["match"].get("name") == "عميل"
    )
    assert governorate_at < customer_at
    assert contact_at < customer_at


def test_settings_singles_and_workspace_trims() -> None:
    singles = {(row["doctype"], row["field"]): row["value"] for row in _config()["singles"]}
    assert singles[("Stock Settings", "item_group")] == "عام"
    assert singles[("Stock Settings", "stock_uom")] == "Dozen"
    assert singles[("Selling Settings", "selling_price_list")] == "بيع قياسي"
    assert singles[("Buying Settings", "buying_price_list")] == "شراء قياسي"
    for field in (
        "enable_subscription",
        "enable_common_party_accounting",
        "automatically_process_deferred_accounting_entry",
        "add_taxes_from_item_tax_template",
        "add_taxes_from_taxes_and_charges_template",
    ):
        assert singles[("Accounts Settings", field)] == 0

    hidden = {row["name"] for row in _config()["workspaces"] if row.get("hidden")}
    assert {
        "Quality",
        "Assets",
        "Projects",
        "Manufacturing",
        "Invoicing",
        "Payments",
    } <= hidden

    desk = yaml.safe_load(DESK.read_text(encoding="utf-8"))
    trims = {row["workspace"]: set(row.get("remove_cards", [])) for row in desk["workspace_trims"]}
    assert {"Banking", "Tax & Compliance", "Invoicing & Payments"} <= trims["Accounting"]
    assert {"Subcontracting Reports", "Setup"} <= trims["Buying"]
    assert {"Sales Team Reports", "Pricing"} <= trims["Selling"]
    stock_trim = next(row for row in desk["workspace_trims"] if row["workspace"] == "Stock")
    assert {"Manufacturer", "Quality Inspection Template", "Quality Inspection Parameter"} <= set(
        stock_trim["remove_links"]
    )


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


def test_migration_consolidates_supplier_customer_and_territory_groups() -> None:
    supplier_merge = plan_supplier_group_consolidation(
        [
            {"name": "All Supplier Groups"},
            {"name": "Distributor"},
            {"name": "Electrical"},
            {"name": "Local"},
        ]
    )
    assert [
        (change.action, change.payload["old_name"], change.payload["new_name"])
        for change in supplier_merge
    ] == [
        ("merge", "Distributor", "Local"),
        ("merge", "Electrical", "Local"),
    ]
    supplier_rename = plan_supplier_group_consolidation(
        [{"name": "All Supplier Groups"}, {"name": "Distributor"}, {"name": "Electrical"}]
    )
    assert [(change.action, change.payload["old_name"]) for change in supplier_rename] == [
        ("rename", "Distributor"),
        ("merge", "Electrical"),
    ]
    assert (
        plan_supplier_group_consolidation([{"name": "All Supplier Groups"}, {"name": "Local"}])
        == []
    )

    customer_merge = plan_customer_group_consolidation(
        [
            {"name": "All Customer Groups"},
            {"name": "Non Profit"},
            {"name": "Government"},
            {"name": "Individual"},
        ]
    )
    assert {change.payload["old_name"] for change in customer_merge} == {
        "Non Profit",
        "Government",
    }
    assert all(
        change.action == "merge" and change.payload["new_name"] == "Individual"
        for change in customer_merge
    )

    territory_merge = plan_territory_consolidation(
        [{"name": "All Territories"}, {"name": "Rest Of The World"}, {"name": "Egypt"}]
    )
    assert [(change.action, change.payload["old_name"]) for change in territory_merge] == [
        ("merge", "Rest Of The World")
    ]
    territory_rename = plan_territory_consolidation(
        [{"name": "All Territories"}, {"name": "Rest Of The World"}]
    )
    assert [
        (change.action, change.payload["old_name"], change.payload["new_name"])
        for change in territory_rename
    ] == [("rename", "Rest Of The World", "Egypt")]


def test_customer_assignment_skips_missing_territory_and_group_targets() -> None:
    customers = [{"name": "C1", "customer_group": "Government", "territory": "Rest Of The World"}]
    without_territory = plan_customer_assignments(customers, [{"name": "Individual"}], [])
    assert without_territory[0].payload == {"customer_group": "Individual"}
    without_group = plan_customer_assignments(customers, [], [{"name": "Egypt"}])
    assert without_group[0].payload == {"territory": "Egypt"}
    changes = plan_customer_assignments(customers, [{"name": "Individual"}], [{"name": "Egypt"}])
    assert changes[0].payload == {"customer_group": "Individual", "territory": "Egypt"}


def test_preflight_blocks_missing_targets_negative_and_tracked_stock() -> None:
    warehouses = [
        {
            "name": "Stores - DSC",
            "company": "Dukkan Cairo",
            "disabled": 0,
            "is_group": 0,
        },
        {
            "name": "Finished Goods - DSC",
            "company": "Dukkan Cairo",
            "disabled": 0,
            "is_group": 0,
        },
        {
            "name": "Work In Progress - DSC",
            "company": "Dukkan Cairo",
            "disabled": 0,
            "is_group": 0,
        },
    ]
    items = [
        {"name": "BATCH", "has_batch_no": 1, "has_serial_no": 0},
        {"name": "SERIAL", "has_batch_no": 0, "has_serial_no": 1},
        {"name": "PLAIN", "has_batch_no": 0, "has_serial_no": 0},
    ]
    bins = [
        {
            "item_code": "BATCH",
            "warehouse": "Finished Goods - DSC",
            "company": "Dukkan Cairo",
            "actual_qty": 2,
        },
        {
            "item_code": "SERIAL",
            "warehouse": "Finished Goods - DSC",
            "company": "Dukkan Cairo",
            "actual_qty": 1,
        },
        {
            "item_code": "PLAIN",
            "warehouse": "Work In Progress - DSC",
            "company": "Dukkan Cairo",
            "actual_qty": -1,
        },
        {
            "item_code": "PLAIN",
            "warehouse": "Finished Goods - DSC",
            "company": "Other Company",
            "actual_qty": -99,
        },
    ]
    blockers = preflight_blockers(
        company="Dukkan Cairo",
        abbr="DSC",
        item_group_names={"General"},
        warehouses=warehouses,
        items=items,
        bins=bins,
    )
    assert any("batch/serial" in blocker and "BATCH" in blocker for blocker in blockers)
    assert any("batch/serial" in blocker and "SERIAL" in blocker for blocker in blockers)
    assert any("Negative stock" in blocker for blocker in blockers)
    assert not any("Other Company" in blocker for blocker in blockers)

    missing = preflight_blockers(
        company="Dukkan Cairo",
        abbr="DSC",
        item_group_names={"All Item Groups"},
        warehouses=[],
        items=[],
        bins=[],
    )
    assert any("'General'" in blocker for blocker in missing)
    assert any("'Stores - DSC'" in blocker for blocker in missing)


def test_stock_transfer_key_is_deterministic_and_resumes_existing_entries() -> None:
    bins = [
        {
            "item_code": "A",
            "warehouse": "Finished Goods - DSC",
            "actual_qty": 10,
            "stock_uom": "Dozen",
        }
    ]
    company = "Dukkan Cairo"
    planned = plan_stock_transfers(bins, target_warehouse="Stores - DSC", company=company)
    assert len(planned) == 1
    assert planned[0].action == "create"
    payload = planned[0].payload
    assert payload["remarks"] == stock_transfer_remarks(
        "Finished Goods - DSC", "Stores - DSC", payload["items"], company
    )
    remarks = payload["remarks"]

    submitted = [
        {
            "name": "MAT-STE-00001",
            "remarks": remarks,
            "docstatus": 1,
            "company": company,
            "stock_entry_type": "Material Transfer",
        }
    ]
    assert (
        plan_stock_transfers(
            bins,
            target_warehouse="Stores - DSC",
            company=company,
            existing_entries=submitted,
        )
        == []
    )

    draft = [{**submitted[0], "docstatus": 0}]
    resumed = plan_stock_transfers(
        bins, target_warehouse="Stores - DSC", company=company, existing_entries=draft
    )
    assert resumed[0].action == "submit"
    assert resumed[0].payload["name"] == "MAT-STE-00001"

    duplicate_draft = [{**draft[0], "name": "MAT-STE-00002"}]
    with pytest.raises(MigrationBlocked, match="Multiple draft"):
        plan_stock_transfers(
            bins,
            target_warehouse="Stores - DSC",
            company=company,
            existing_entries=[*draft, *duplicate_draft],
        )

    cancelled = [{**submitted[0], "docstatus": 2}]
    recreated = plan_stock_transfers(
        bins, target_warehouse="Stores - DSC", company=company, existing_entries=cancelled
    )
    assert recreated[0].action == "create"


class _FakeErp:
    """Minimal stateful REST fake for the migration execution tests."""

    def __init__(
        self, data: dict[str, list[dict[str, Any]]], *, fail_submit_once: bool = False
    ) -> None:
        self.data: dict[str, list[dict[str, Any]]] = json.loads(json.dumps(data))
        self.fail_submit_once = fail_submit_once
        self.posts: list[tuple[str, dict[str, Any], bool]] = []
        self.created = 0

    def get(self, path: str) -> dict[str, Any]:
        if "/api/resource/Stock%20Entry/" in path:
            name = unquote(path.rsplit("/", 1)[-1])
            for row in self.data.get("Stock Entry", []):
                if row["name"] == name:
                    return {"data": dict(row)}
            raise ApiError("missing", 404)
        if path.startswith("/api/resource/"):
            raw = path[len("/api/resource/") :].split("?", 1)[0]
            doctype = unquote(raw)
            return {"data": [dict(row) for row in self.data.get(doctype, [])]}
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.posts.append((path, payload, retry))
        if path.endswith("/api/method/frappe.client.submit"):
            if self.fail_submit_once:
                self.fail_submit_once = False
                raise RuntimeError("simulated crash before submit")
            doc = json.loads(str(payload["doc"]))
            for row in self.data["Stock Entry"]:
                if row["name"] == doc["name"]:
                    row["docstatus"] = 1
                    return {}
            raise AssertionError(f"unknown Stock Entry {doc['name']}")
        if path.endswith("/api/resource/Stock%20Entry"):
            self.created += 1
            document = {
                "name": f"MAT-STE-TEST-{self.created:05d}",
                "docstatus": 0,
                **payload,
            }
            self.data["Stock Entry"].append(document)
            return {"data": dict(document)}
        raise AssertionError(f"unexpected POST {path}")

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError(f"unexpected PUT {path}")


def _migration_data() -> dict[str, list[dict[str, Any]]]:
    return {
        "Item Group": [
            {"name": "All Item Groups", "is_group": 1},
            {"name": "General", "is_group": 0},
        ],
        "Item": [{"name": "A", "item_group": "General", "has_batch_no": 0, "has_serial_no": 0}],
        "Supplier Group": [
            {"name": "All Supplier Groups", "is_group": 1},
            {"name": "Local", "is_group": 0},
        ],
        "Supplier": [],
        "Customer Group": [
            {"name": "All Customer Groups", "is_group": 1},
            {"name": "Individual", "is_group": 0},
            {"name": "Commercial", "is_group": 0},
        ],
        "Customer": [],
        "Territory": [
            {"name": "All Territories", "is_group": 1},
            {"name": "Egypt", "is_group": 0},
        ],
        "Warehouse": [
            {
                "name": "Stores - DSC",
                "warehouse_name": "Stores",
                "company": "Dukkan Cairo",
                "disabled": 0,
                "is_group": 0,
            },
            {
                "name": "Finished Goods - DSC",
                "warehouse_name": "Finished Goods",
                "company": "Dukkan Cairo",
                "disabled": 0,
                "is_group": 0,
            },
        ],
        "Bin": [
            {
                "item_code": "A",
                "warehouse": "Finished Goods - DSC",
                "company": "Dukkan Cairo",
                "actual_qty": 10,
                "stock_uom": "Dozen",
            },
            {
                "item_code": "A",
                "warehouse": "Finished Goods - DSC",
                "company": "Other Company",
                "actual_qty": 5,
                "stock_uom": "Dozen",
            },
        ],
        "Stock Entry": [],
    }


def test_migration_blocks_before_writing_when_preflight_fails() -> None:
    data = _migration_data()
    data["Item Group"] = [{"name": "All Item Groups", "is_group": 1}]
    data["Item"] = []
    data["Warehouse"] = []
    erp = _FakeErp(data)
    with pytest.raises(MigrationBlocked) as excinfo:
        collect_changes(cast(Any, erp), "Dukkan Cairo", "DSC")
    message = str(excinfo.value)
    assert "General" in message
    assert "Stores - DSC" in message
    assert erp.posts == []
    assert erp.data["Stock Entry"] == []


def test_migration_stock_transfer_is_idempotent_across_a_crash() -> None:
    erp = _FakeErp(_migration_data(), fail_submit_once=True)
    company, abbr = "Dukkan Cairo", "DSC"

    planned = collect_changes(cast(Any, erp), company, abbr)
    assert len(planned) == 1
    assert planned[0].action == "create"
    # Bins from another company are ignored.
    assert [row["qty"] for row in planned[0].payload["items"]] == [10.0]

    with pytest.raises(RuntimeError, match="simulated crash"):
        apply_change(cast(Any, erp), planned[0], company)
    assert len(erp.data["Stock Entry"]) == 1
    assert erp.data["Stock Entry"][0]["docstatus"] == 0
    assert [retry for _path, _payload, retry in erp.posts] == [False, False]

    resumed = collect_changes(cast(Any, erp), company, abbr)
    assert len(resumed) == 1
    assert resumed[0].action == "submit"
    assert resumed[0].payload["name"] == "MAT-STE-TEST-00001"
    apply_change(cast(Any, erp), resumed[0], company)

    assert erp.created == 1
    assert erp.data["Stock Entry"][0]["docstatus"] == 1
    assert collect_changes(cast(Any, erp), company, abbr) == []
    assert all(not retry for _path, _payload, retry in erp.posts)
