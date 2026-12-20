"""DEC-170 Arabic record-name migration planner and execution tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import pytest
from migrate_record_names import (
    Change,
    MigrationBlocked,
    apply_change,
    apply_plan,
    collect_changes,
    plan_company_defaults,
    plan_record_renames,
    plan_single_repairs,
    plan_warehouse_changes,
    plan_workspace_and_block_renames,
)

from rules_engine import record_names

ROOT = Path(__file__).resolve().parents[2]


def test_local_migration_map_matches_the_rules_engine() -> None:
    """The governed script copies the constants; drift must fail CI."""
    import migrate_record_names as migration

    assert migration.RECORD_RENAMES == record_names.RECORD_RENAMES
    assert migration.LEGACY_WORKSPACES == record_names.LEGACY_WORKSPACES
    assert migration.LEGACY_CUSTOM_BLOCKS == record_names.LEGACY_CUSTOM_BLOCKS
    assert migration.LEGACY_SINGLE_VALUES == record_names.LEGACY_SINGLE_VALUES
    assert migration.LEGACY_REBRAND_RECORDS == record_names.LEGACY_REBRAND_RECORDS


def test_plan_record_renames_renames_or_merges() -> None:
    changes = plan_record_renames(
        {
            "Item Group": {"All Item Groups", "General"},
            "Price List": {"Standard Selling", "Wholesale", "جملة"},
            "Mode of Payment": {"Cash", "Bank Transfer"},
            "Territory": {"Egypt"},
        }
    )
    by_target = {change.payload["old_name"]: change for change in changes}
    assert by_target["General"].action == "rename"
    assert by_target["General"].payload == {
        "doctype": "Item Group",
        "old_name": "General",
        "new_name": "عام",
        "merge": 0,
    }
    assert by_target["Standard Selling"].action == "rename"
    assert by_target["Wholesale"].action == "merge"
    assert by_target["Wholesale"].payload["merge"] == 1
    assert by_target["Cash"].payload["new_name"] == "نقدي"
    assert by_target["Egypt"].payload["new_name"] == "مصر"
    assert plan_record_renames({"Item Group": {"عام"}, "Mode of Payment": {"نقدي"}}) == []


def test_plan_legacy_rebrand_records_renames_or_merges() -> None:
    changes = plan_record_renames(
        {
            "Print Format": {"Diva Receipt 80mm", "Dukkan Receipt 80mm"},
            "POS Profile": {"Diva Counter"},
        },
        record_names.LEGACY_REBRAND_RECORDS,
    )
    by_old = {change.payload["old_name"]: change for change in changes}
    assert list(by_old) == ["Diva Receipt 80mm", "Diva Counter"]
    assert by_old["Diva Receipt 80mm"].payload == {
        "doctype": "Print Format",
        "old_name": "Diva Receipt 80mm",
        "new_name": "Dukkan Receipt 80mm",
        "merge": 1,
    }
    assert by_old["Diva Counter"].payload["merge"] == 0
    assert by_old["Diva Counter"].payload["new_name"] == "Dukkan Counter"


def test_plan_warehouse_changes_sets_arabic_name_and_renames_docname() -> None:
    warehouses = [
        {
            "name": "Stores - DSC",
            "warehouse_name": "Stores",
            "company": "Dukkan Cairo",
        },
        {
            "name": "Samples - DSC",
            "warehouse_name": "Samples",
            "company": "Dukkan Cairo",
        },
        {
            "name": "المحل - DSC",
            "warehouse_name": "المحل",
            "company": "Dukkan Cairo",
        },
        {
            "name": "Stores - OTH",
            "warehouse_name": "Stores",
            "company": "Other Co",
        },
    ]
    changes = plan_warehouse_changes(warehouses, "Dukkan Cairo", "DSC")
    assert [(c.kind, c.target) for c in changes] == [
        ("warehouse_name", "Samples - DSC"),
        ("warehouse_rename", "Samples - DSC -> عينات - DSC"),
        ("warehouse_name", "Stores - DSC"),
        ("warehouse_rename", "Stores - DSC -> المخزن - DSC"),
    ]
    assert all("Other Co" not in change.target for change in changes)
    assert changes[0].payload["warehouse_name"] == "عينات"
    assert changes[1].payload == {
        "doctype": "Warehouse",
        "old_name": "Samples - DSC",
        "new_name": "عينات - DSC",
        "merge": 0,
    }


def test_plan_warehouse_changes_merges_when_target_docname_exists() -> None:
    warehouses = [
        {"name": "Stores - DSC", "warehouse_name": "Stores", "company": "Dukkan Cairo"},
        {"name": "المخزن - DSC", "warehouse_name": "المخزن", "company": "Dukkan Cairo"},
    ]
    changes = plan_warehouse_changes(warehouses, "Dukkan Cairo", "DSC")
    rename = [change for change in changes if change.kind == "warehouse_rename"]
    assert len(rename) == 1
    assert rename[0].action == "merge"
    assert rename[0].payload["merge"] == 1


def test_plan_company_defaults_and_single_repairs() -> None:
    company = plan_company_defaults(
        "Dukkan Cairo",
        "DSC",
        {
            "default_warehouse": "Stores - DSC",
            "default_fg_warehouse": "Stores - DSC",
            "sample_retention_warehouse": "Samples - DSC",
            "default_wip_warehouse": "المخزن - DSC",
        },
    )
    assert len(company) == 1
    assert company[0].payload == {
        "default_warehouse": "المخزن - DSC",
        "default_fg_warehouse": "المخزن - DSC",
        "sample_retention_warehouse": "عينات - DSC",
    }
    assert plan_company_defaults("Dukkan Cairo", "DSC", {"default_warehouse": "المخزن - DSC"}) == []

    singles = plan_single_repairs(
        {
            "Stock Settings": {"item_group": "General"},
            "Selling Settings": {"selling_price_list": "Standard Selling"},
            "Buying Settings": {"buying_price_list": "شراء قياسي"},
        }
    )
    assert [(c.target, c.payload["value"]) for c in singles] == [
        ("Stock Settings.item_group", "عام"),
        ("Selling Settings.selling_price_list", "بيع قياسي"),
    ]


def test_workspace_and_block_renames_rename_or_delete_legacy() -> None:
    changes = plan_workspace_and_block_renames(
        ["Diva Store", "Diva Reports", "Dukkan Reports"],
        ["DivaFlow Dashboard", "DivaFlow Analytics"],
    )
    actions = {(c.kind, c.target, c.action) for c in changes}
    assert ("record_rename", "Workspace: Diva Store -> Dukkan", "rename") in actions
    assert ("workspace_delete", "Workspace: Diva Reports", "delete") in actions
    assert (
        "record_rename",
        "Custom HTML Block: DivaFlow Analytics -> Dukkan Analytics",
        "rename",
    ) in actions
    assert ("record_rename", "Workspace: Diva Guard -> Dukkan Guard", "rename") not in actions


class FakeREST:
    """Minimal stateful stand-in for apply.Client used by the migration."""

    def __init__(self, data: dict[str, list[dict[str, Any]]], default_company: str = "") -> None:
        import copy

        self.data = copy.deepcopy(data)
        self.default_company = default_company
        self.requests: list[tuple[str, str, Any]] = []

    @staticmethod
    def _split(path: str) -> tuple[str, str]:
        raw = path.split("?", 1)[0]
        parts = [unquote(part) for part in raw[len("/api/resource/") :].split("/")]
        return parts[0], parts[1] if len(parts) > 1 else ""

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("/api/resource/Global%20Defaults/Global%20Defaults"):
            return {"data": {"default_company": self.default_company}}
        doctype, name = self._split(path)
        rows = self.data.get(doctype, [])
        if name:
            match = next((row for row in rows if str(row.get("name")) == name), None)
            if match is None:
                from apply import ApiError

                raise ApiError("missing", 404)
            return {"data": dict(match)}
        return {"data": [dict(row) for row in rows]}

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.requests.append(("POST", path, payload))
        if path == "/api/method/frappe.client.rename_doc":
            doctype = str(payload["doctype"])
            old, new = str(payload["old_name"]), str(payload["new_name"])
        elif path == "/api/method/frappe.rename_doc":
            assert payload["force"] == 1
            doctype = str(payload["doctype"])
            old, new = str(payload["old"]), str(payload["new"])
        else:
            raise AssertionError(f"unexpected POST {path}")
        rows = self.data.setdefault(doctype, [])
        if bool(int(payload.get("merge") or 0)):
            rows[:] = [row for row in rows if str(row.get("name")) != old]
        else:
            for row in rows:
                if str(row.get("name")) == old:
                    row["name"] = new
        return {"message": new}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(("PUT", path, payload))
        doctype, name = self._split(path)
        for row in self.data.get(doctype, []):
            if str(row.get("name")) == name:
                row.update(payload)
                return {"data": row}
        raise AssertionError(f"unknown PUT {path}")

    def delete(self, path: str) -> dict[str, Any]:
        self.requests.append(("DELETE", path, None))
        doctype, name = self._split(path)
        self.data[doctype] = [
            row for row in self.data.get(doctype, []) if str(row.get("name")) != name
        ]
        return {}


def _site() -> dict[str, list[dict[str, Any]]]:
    return {
        "Item Group": [{"name": "All Item Groups"}, {"name": "General"}],
        "Supplier Group": [
            {"name": "All Supplier Groups"},
            {"name": "Local"},
            {"name": "Import (China)"},
        ],
        "Customer Group": [
            {"name": "All Customer Groups"},
            {"name": "Individual"},
        ],
        "Territory": [{"name": "All Territories"}, {"name": "Egypt"}],
        "Price List": [{"name": "Standard Selling"}, {"name": "Wholesale"}],
        "Mode of Payment": [{"name": "Cash"}, {"name": "Bank Transfer"}],
        "Warehouse": [
            {
                "name": "Stores - DSC",
                "warehouse_name": "Stores",
                "company": "Dukkan Cairo",
            },
            {
                "name": "Samples - DSC",
                "warehouse_name": "Samples",
                "company": "Dukkan Cairo",
            },
        ],
        "Company": [
            {
                "name": "Dukkan Cairo",
                "abbr": "DSC",
                "default_warehouse": "Stores - DSC",
                "sample_retention_warehouse": "Samples - DSC",
            }
        ],
        "Stock Settings": [{"name": "Stock Settings", "item_group": "General"}],
        "Selling Settings": [
            {"name": "Selling Settings", "selling_price_list": "Standard Selling"}
        ],
        "Buying Settings": [{"name": "Buying Settings", "buying_price_list": "شراء قياسي"}],
        "Workspace": [{"name": "Diva Store"}, {"name": "Diva Reports"}],
        "Custom HTML Block": [{"name": "DivaFlow Dashboard"}],
        "Print Format": [{"name": "Diva Receipt 80mm", "doc_type": "Sales Invoice"}],
        "POS Profile": [
            {"name": "Diva Counter", "print_format": "Diva Receipt 80mm", "company": "Dukkan Cairo"}
        ],
    }


def test_collect_and_apply_are_idempotent_and_touch_no_core() -> None:
    rest = FakeREST(_site(), default_company="Dukkan Cairo")
    changes = collect_changes(cast(Any, rest), "Dukkan Cairo", "DSC")
    assert changes
    assert any(change.kind == "record_rename" for change in changes)
    assert any(change.kind == "warehouse_rename" for change in changes)
    assert any(change.kind == "company" for change in changes)
    assert any(change.kind == "single" for change in changes)

    for change in changes:
        apply_change(cast(Any, rest), change)

    warehouse_posts = [
        (path, payload)
        for method, path, payload in rest.requests
        if method == "POST" and path == "/api/method/frappe.rename_doc"
    ]
    assert len(warehouse_posts) == 2
    assert all(payload["force"] == 1 for _path, payload in warehouse_posts)
    verify = FakeREST(rest.data, default_company="Dukkan Cairo")
    assert collect_changes(cast(Any, verify), "Dukkan Cairo", "DSC") == []
    names = {row["name"] for row in rest.data["Item Group"]}
    assert {"عام", "All Item Groups"} <= names and "General" not in names
    assert {row["name"] for row in rest.data["Warehouse"]} == {"المخزن - DSC", "عينات - DSC"}
    assert rest.data["Stock Settings"][0]["item_group"] == "عام"
    assert rest.data["Selling Settings"][0]["selling_price_list"] == "بيع قياسي"
    assert rest.data["Company"][0]["default_warehouse"] == "المخزن - DSC"
    assert rest.data["Company"][0]["sample_retention_warehouse"] == "عينات - DSC"
    assert [row["name"] for row in rest.data["Workspace"]] == ["Dukkan", "Dukkan Reports"]
    assert [row["name"] for row in rest.data["Custom HTML Block"]] == ["Dukkan Dashboard"]
    assert [row["name"] for row in rest.data["Print Format"]] == ["Dukkan Receipt 80mm"]
    assert [row["name"] for row in rest.data["POS Profile"]] == ["Dukkan Counter"]


def test_collect_changes_without_a_company_skips_warehouse_work() -> None:
    data = _site()
    data["Warehouse"] = []
    rest = FakeREST(data)
    changes = collect_changes(cast(Any, rest), "", "")
    assert all(
        change.kind not in {"warehouse_name", "warehouse_rename", "company"} for change in changes
    )
    assert any(change.kind == "record_rename" for change in changes)


def test_collect_changes_blocks_legacy_warehouses_without_a_company() -> None:
    rest = FakeREST(_site())
    with pytest.raises(MigrationBlocked, match="Legacy warehouses exist"):
        collect_changes(cast(Any, rest), "", "")
    assert rest.requests == []


def test_change_summary_is_utf8_json() -> None:
    change = Change(
        "record_rename",
        "Item Group: General -> عام",
        "rename",
        {"doctype": "Item Group", "old_name": "General", "new_name": "عام", "merge": 0},
    )
    assert json.loads(change.summary())["new_name"] == "عام"


def test_apply_plan_retries_a_transient_error_after_replanning() -> None:
    import migrate_record_names as migration
    from apply import ApiError

    rest = FakeREST(_site(), default_company="Dukkan Cairo")
    changes = collect_changes(cast(Any, rest), "Dukkan Cairo", "DSC")
    original = migration.apply_change
    first = changes[0]
    failures = [True]

    def flaky(client: Any, change: Any) -> None:
        if change == first and failures[0]:
            failures[0] = False
            # A concurrent session update can return QueryDeadlockError after
            # the server committed the rename.
            original(client, change)
            raise ApiError("POST /api/method/frappe.client.rename_doc failed: 500 Deadlock", 500)
        original(client, change)

    migration.apply_change = flaky  # type: ignore[assignment]
    try:
        applied = apply_plan(cast(Any, rest), "Dukkan Cairo", "DSC", changes)
    finally:
        migration.apply_change = original  # type: ignore[assignment]
    assert applied == len(changes)
    verify = FakeREST(rest.data, default_company="Dukkan Cairo")
    assert collect_changes(cast(Any, verify), "Dukkan Cairo", "DSC") == []


def test_apply_plan_retries_when_the_change_still_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    import migrate_record_names as migration
    from apply import ApiError

    rest = FakeREST(_site(), default_company="Dukkan Cairo")
    changes = collect_changes(cast(Any, rest), "Dukkan Cairo", "DSC")
    original = migration.apply_change
    first = changes[0]
    failures = [1]

    def flaky(client: Any, change: Any) -> None:
        if change == first and failures[0]:
            failures[0] -= 1
            raise ApiError("failed: 500 QueryDeadlockError", 500)
        original(client, change)

    monkeypatch.setattr(migration, "apply_change", flaky)
    monkeypatch.setattr(migration.time, "sleep", lambda _seconds: None)
    assert apply_plan(cast(Any, rest), "Dukkan Cairo", "DSC", changes) == len(changes)
    verify = FakeREST(rest.data, default_company="Dukkan Cairo")
    assert collect_changes(cast(Any, verify), "Dukkan Cairo", "DSC") == []


def test_apply_plan_does_not_retry_a_real_error() -> None:
    import migrate_record_names as migration
    from apply import ApiError

    rest = FakeREST(_site(), default_company="Dukkan Cairo")
    changes = collect_changes(cast(Any, rest), "Dukkan Cairo", "DSC")

    def fails(_client: Any, _change: Any) -> None:
        raise ApiError("failed: 417 ValidationError", 417)

    original = migration.apply_change
    migration.apply_change = fails  # type: ignore[assignment]
    try:
        with pytest.raises(ApiError, match="417"):
            apply_plan(cast(Any, rest), "Dukkan Cairo", "DSC", changes)
    finally:
        migration.apply_change = original  # type: ignore[assignment]
