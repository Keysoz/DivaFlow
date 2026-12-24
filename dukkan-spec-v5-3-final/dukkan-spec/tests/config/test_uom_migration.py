"""DEC-183 Arabic UOM migration planner and execution tests."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, cast

import pytest
from migrate_uom_arabic import (
    Change,
    apply_change,
    apply_plan,
    collect_changes,
    plan_item_price_uom_updates,
    plan_uom_renames,
)

from rules_engine import units

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "infra/erpnext-config/README.md"
SCRIPT = ROOT / "infra/erpnext-config/migrate_uom_arabic.py"


def test_local_migration_map_matches_the_rules_engine() -> None:
    import migrate_uom_arabic as migration

    assert migration.UOM_RENAMES == units.LEGACY_UOM_RENAMES
    assert migration.UOM_RENAMES == {"Dozen": "دستة", "Nos": "قطعة"}


def test_plan_uom_renames_renames_or_merges() -> None:
    changes = plan_uom_renames(["Dozen", "Nos", "Kilogram"])
    assert [(c.kind, c.action, c.target) for c in changes] == [
        ("record_rename", "rename", "UOM: Dozen -> دستة"),
        ("record_rename", "rename", "UOM: Nos -> قطعة"),
    ]
    assert changes[0].payload == {
        "doctype": "UOM",
        "old_name": "Dozen",
        "new_name": "دستة",
        "merge": 0,
    }
    merged = plan_uom_renames(["Dozen", "دستة", "Nos", "قطعة"])
    assert [(c.action, c.payload["merge"]) for c in merged] == [
        ("merge", 1),
        ("merge", 1),
    ]
    assert plan_uom_renames(["دستة", "قطعة", "Kilogram"]) == []


def test_plan_item_price_uom_updates_only_legacy_select_values() -> None:
    changes = plan_item_price_uom_updates(
        [
            {"name": "ITEM-3", "custom_price_uom": "Nos"},
            {"name": "ITEM-1", "custom_price_uom": "Dozen"},
            {"name": "ITEM-2", "custom_price_uom": "دستة"},
            {"name": "ITEM-4", "custom_price_uom": None},
        ]
    )
    assert [c.target for c in changes] == [
        "Item: ITEM-1.custom_price_uom Dozen -> دستة",
        "Item: ITEM-3.custom_price_uom Nos -> قطعة",
    ]
    assert changes[0].kind == "item_price_uom"
    assert changes[0].payload == {
        "item_code": "ITEM-1",
        "current_value": "Dozen",
        "new_value": "دستة",
    }


class FakeUOMREST:
    """Minimal stateful stand-in for apply.Client used by the UOM migration."""

    def __init__(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.data = copy.deepcopy(data)
        self.requests: list[tuple[str, str, Any]] = []

    @staticmethod
    def _split(path: str) -> str:
        raw = path.split("?", 1)[0]
        parts = raw[len("/api/resource/") :].split("/")
        from urllib.parse import unquote

        return unquote(parts[0])

    def get(self, path: str) -> dict[str, Any]:
        doctype = self._split(path)
        return {"data": [dict(row) for row in self.data.get(doctype, [])]}

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.requests.append(("POST", path, payload))
        if path == "/api/method/frappe.client.rename_doc":
            assert payload["doctype"] == "UOM"
            old, new = str(payload["old_name"]), str(payload["new_name"])
            rows = self.data.setdefault("UOM", [])
            if bool(int(payload.get("merge") or 0)):
                rows[:] = [row for row in rows if str(row.get("name")) != old]
            else:
                for row in rows:
                    if str(row.get("name")) == old:
                        row["name"] = new
            return {"message": new}
        if path == "/api/method/dukkan_guard.setup.migrate_legacy_uom_field_values":
            for update in payload["updates"]:
                for row in self.data.get("Item", []):
                    if str(row.get("name")) == str(update["item_code"]):
                        row["custom_price_uom"] = update["new_value"]
            return {"message": {"updated": [row["item_code"] for row in payload["updates"]]}}
        raise AssertionError(f"unexpected POST {path}")


def _site() -> dict[str, list[dict[str, Any]]]:
    return {
        "UOM": [
            {"name": "Dozen"},
            {"name": "Nos"},
            {"name": "Kilogram"},
        ],
        "Item": [
            {"name": "ITEM-1", "custom_price_uom": "Dozen"},
            {"name": "ITEM-2", "custom_price_uom": "Nos"},
            {"name": "ITEM-3", "custom_price_uom": "دستة"},
            {"name": "ITEM-4", "custom_price_uom": None},
        ],
    }


def test_collect_and_apply_are_idempotent_and_use_governed_endpoints() -> None:
    rest = FakeUOMREST(_site())
    changes = collect_changes(cast(Any, rest))
    assert [(c.kind, c.target) for c in changes] == [
        ("record_rename", "UOM: Dozen -> دستة"),
        ("record_rename", "UOM: Nos -> قطعة"),
        ("item_price_uom", "Item: ITEM-1.custom_price_uom Dozen -> دستة"),
        ("item_price_uom", "Item: ITEM-2.custom_price_uom Nos -> قطعة"),
    ]
    assert apply_plan(cast(Any, rest), changes) == 4

    assert [row["name"] for row in rest.data["UOM"]] == [
        "دستة",
        "قطعة",
        "Kilogram",
    ]
    assert [row["custom_price_uom"] for row in rest.data["Item"]] == [
        "دستة",
        "قطعة",
        "دستة",
        None,
    ]
    assert [path for _method, path, _payload in rest.requests] == [
        "/api/method/frappe.client.rename_doc",
        "/api/method/frappe.client.rename_doc",
        "/api/method/dukkan_guard.setup.migrate_legacy_uom_field_values",
        "/api/method/dukkan_guard.setup.migrate_legacy_uom_field_values",
    ]
    assert collect_changes(cast(Any, rest)) == []


def test_collect_merges_when_the_arabic_uom_already_exists() -> None:
    data = _site()
    data["UOM"].extend([{"name": "دستة"}, {"name": "قطعة"}])
    rest = FakeUOMREST(data)
    changes = collect_changes(cast(Any, rest))
    assert [c.action for c in changes[:2]] == ["merge", "merge"]
    assert [c.payload["merge"] for c in changes[:2]] == [1, 1]
    apply_plan(cast(Any, rest), changes)
    assert [row["name"] for row in rest.data["UOM"]] == ["Kilogram", "دستة", "قطعة"]
    assert collect_changes(cast(Any, rest)) == []


def test_change_summary_is_utf8_json() -> None:
    change = Change(
        "record_rename",
        "UOM: Dozen -> دستة",
        "rename",
        {"doctype": "UOM", "old_name": "Dozen", "new_name": "دستة"},
    )
    assert "\\u" not in change.summary()
    assert "دستة" in change.summary()


def test_apply_change_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="unknown change kind"):
        apply_change(cast(Any, FakeUOMREST(_site())), Change("other", "x", "update", {}))


def test_transient_rename_error_replans_before_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import migrate_uom_arabic as migration
    from apply import ApiError

    rest = FakeUOMREST(_site())
    changes = collect_changes(cast(Any, rest))
    original = migration.apply_change
    first = changes[0]
    failures = [1]

    def flaky(client: Any, change: Any) -> None:
        if change == first and failures[0]:
            failures[0] -= 1
            # Simulate the rename having committed before the transient error.
            for row in client.data["UOM"]:
                if row["name"] == "Dozen":
                    row["name"] = "دستة"
            raise ApiError("failed: 500 QueryDeadlockError", 500)
        original(client, change)

    monkeypatch.setattr(migration, "apply_change", flaky)
    monkeypatch.setattr(migration.time, "sleep", lambda _seconds: None)
    assert apply_plan(cast(Any, rest), changes) == len(changes)
    assert collect_changes(cast(Any, FakeUOMREST(rest.data))) == []


def test_migration_documents_backup_and_sql_requirement() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    readme = README.read_text(encoding="utf-8")
    assert "Take a" in script or "Take a" in script.replace("**Take a", "Take a")
    assert "database backup" in script
    assert "rename_doc" in script
    assert "migrate_uom_arabic.py" in readme
    assert "backup" in readme.lower()
    assert "mariadb-dump" in readme or "bench backup" in readme
