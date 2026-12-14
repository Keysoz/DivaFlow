"""Unit tests for the Desk layout planner (ENH-E-02)."""

from pathlib import Path
from typing import Any, cast

from apply import Action
from apply_desk import (
    _desired,
    _same,
    _workspace_content,
    apply_entries,
    custom_block_removals,
    load_block_files,
    plan_entries,
)


def _chart(**overrides: Any) -> dict[str, Any]:
    entry = {
        "doctype": "Dashboard Chart",
        "name": "Diva Sales Trend",
        "chart_name": "Diva Sales Trend",
        "chart_type": "Sum",
        "document_type": "Sales Invoice",
        "is_public": 1,
        "filters_json": [["Sales Invoice", "docstatus", "=", 1]],
    }
    entry.update(overrides)
    return entry


def test_workspace_content_ids_are_stable() -> None:
    blocks = [
        {"type": "header", "text": "<b>Store</b>", "col": 12},
        {"type": "chart", "chart_name": "Sales Trend", "col": 12},
    ]
    first = _workspace_content("Diva Store", blocks)
    second = _workspace_content("Diva Store", blocks)
    assert first == second
    assert '"id":"' in first
    assert _workspace_content("Diva Reports", blocks) != first


def test_json_fields_are_canonical_for_comparison() -> None:
    current = {"filters_json": '[["Sales Invoice", "docstatus", "=", 1]]'}
    desired = _desired(_chart())
    assert _same(current, "filters_json", desired["filters_json"])


def test_chart_plan_create_noop_update() -> None:
    entry = _chart()
    assert plan_entries([entry], {})[0].action == "create"
    existing = {
        ("Dashboard Chart", "Diva Sales Trend"): {
            "name": "Diva Sales Trend",
            "chart_name": "Diva Sales Trend",
            "chart_type": "Sum",
            "document_type": "Sales Invoice",
            "is_public": 1,
            "filters_json": '[["Sales Invoice", "docstatus", "=", 1]]',
            "creation": "2026-10-29",
        }
    }
    assert plan_entries([entry], existing)[0].action == "noop"
    existing[("Dashboard Chart", "Diva Sales Trend")]["chart_type"] = "Bar"
    assert plan_entries([entry], existing)[0].action == "update"


def test_workspace_child_rows_ignore_server_fields() -> None:
    entry = {
        "doctype": "Workspace",
        "name": "Diva Store",
        "label": "Diva Store",
        "charts": [{"chart_name": "Diva Sales Trend", "label": "Sales Trend"}],
        "shortcuts": [{"label": "Open POS", "type": "URL", "url": "/pos/"}],
    }
    existing = {
        ("Workspace", "Diva Store"): {
            "name": "Diva Store",
            "label": "Diva Store",
            "charts": [
                {
                    "name": "row1",
                    "parent": "Diva Store",
                    "chart_name": "Diva Sales Trend",
                    "label": "Sales Trend",
                }
            ],
            "shortcuts": [
                {
                    "name": "row2",
                    "parent": "Diva Store",
                    "label": "Open POS",
                    "type": "URL",
                    "url": "/pos/",
                    "doc_view": "",
                }
            ],
        }
    }
    assert plan_entries([entry], existing)[0].action == "noop"


def test_number_card_create_sets_name_then_display_label() -> None:
    entry = {
        "doctype": "Number Card",
        "name": "Diva Today Sales",
        "label": "Today's Sales",
        "type": "Document Type",
        "document_type": "Sales Invoice",
        "function": "Sum",
        "aggregate_function_based_on": "base_grand_total",
    }
    desired = _desired(entry)
    client = _FakeClient()
    apply_entries(
        cast(Any, client),
        [entry],
        [Action("desk", "Number Card::Diva Today Sales", "create", None, desired)],
    )
    assert client.calls[0][0] == "POST"
    assert client.calls[0][2]["label"] == "Diva Today Sales"
    assert client.calls[1][0] == "PUT"
    assert client.calls[1][2] == {"label": "Today's Sales"}


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("POST", path, payload))
        return {}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("PUT", path, payload))
        return {}


def test_custom_block_content_id_uses_the_block_name() -> None:
    blocks = [{"type": "custom_block", "custom_block_name": "DivaFlow Dashboard", "col": 12}]
    content = _workspace_content("Diva Store", blocks)
    assert '"custom_block_name":"DivaFlow Dashboard"' in content
    assert '"col":12' in content
    other = _workspace_content(
        "Diva Store", [{"type": "custom_block", "custom_block_name": "Another", "col": 12}]
    )
    assert other != content


def test_block_files_are_loaded_into_reviewable_fields(tmp_path: Path) -> None:
    """DEC-139: long block bodies live in files, the document stores plain data."""
    (tmp_path / "blocks").mkdir()
    (tmp_path / "blocks" / "block.html").write_text("<div></div>", encoding="utf-8")
    (tmp_path / "blocks" / "block.js").write_text("void 0;", encoding="utf-8")
    (tmp_path / "blocks" / "block.css").write_text(".a{}", encoding="utf-8")
    entries = [
        {
            "doctype": "Custom HTML Block",
            "name": "DivaFlow Dashboard",
            "html_file": "blocks/block.html",
            "script_file": "blocks/block.js",
            "style_file": "blocks/block.css",
        }
    ]
    load_block_files(tmp_path, entries)
    assert entries[0]["html"] == "<div></div>"
    assert entries[0]["script"] == "void 0;"
    assert entries[0]["style"] == ".a{}"
    for key in ("html_file", "script_file", "style_file"):
        assert key not in entries[0]
    assert _desired(entries[0]) == {
        "html": "<div></div>",
        "script": "void 0;",
        "style": ".a{}",
    }


class _FakeSidebarClient:
    """List + document reads for one Custom Sidebar layer, calls recorded."""

    def __init__(self, existing: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.existing = existing

    def get(self, path: str) -> dict[str, Any]:
        if "/Custom%20Sidebar?" in path or path.endswith("/Custom%20Sidebar"):
            if self.existing is None:
                return {"data": []}
            return {
                "data": [
                    {
                        "name": self.existing["name"],
                        "module": self.existing["module"],
                        "user": self.existing.get("user") or "",
                    }
                ]
            }
        return {"data": self.existing}

    def post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("POST", path, payload))
        return {}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("PUT", path, payload))
        return {}


def _sidebar_entry() -> dict[str, Any]:
    return {
        "module": "Custom Reports",
        "user": "",
        "sidebar_items": [
            {
                "type": "Link",
                "label": "Dashboard",
                "link_type": "Workspace",
                "link_to": "Diva Store",
                "icon": "house",
                "added": 1,
                "hidden": 0,
            },
            {
                "type": "Link",
                "label": "Analytics",
                "link_type": "URL",
                "url": "/desk/diva-store#analytics",
                "icon": "chart-column",
                "added": 1,
                "hidden": 0,
            },
        ],
    }


def test_custom_sidebar_create_noop_update() -> None:
    from apply_desk import apply_custom_sidebars

    entry = _sidebar_entry()
    # Create: no layer for the module yet.
    client = _FakeSidebarClient()
    assert apply_custom_sidebars(cast(Any, client), [entry], apply=True) == 1
    assert client.calls[0][0] == "POST"
    assert client.calls[0][2]["module"] == "Custom Reports"
    assert client.calls[0][2]["sidebar_items"] == entry["sidebar_items"]
    # Noop: stored rows already match the desired ones.
    stored = {
        "name": "abc123",
        "module": "Custom Reports",
        "user": "",
        "sidebar_items": [dict(row) for row in entry["sidebar_items"]],
    }
    client = _FakeSidebarClient(stored)
    assert apply_custom_sidebars(cast(Any, client), [entry], apply=True) == 0
    assert client.calls == []
    # Update: one stored label drifted.
    stored["sidebar_items"][0]["label"] = "Home"
    client = _FakeSidebarClient(stored)
    assert apply_custom_sidebars(cast(Any, client), [entry], apply=True) == 1
    assert client.calls[0][0] == "PUT"
    assert "abc123" in client.calls[0][1]


def test_custom_block_removal_is_detected_and_refused() -> None:
    """A stale config must not silently unmount a workspace Custom Block."""
    with_block = _workspace_content(
        "Diva Store", [{"type": "custom_block", "custom_block_name": "DivaFlow Dashboard"}]
    )
    without_block = _workspace_content(
        "Diva Store", [{"type": "header", "text": "Welcome back!", "col": 12}]
    )
    removal = Action(
        "desk",
        "Workspace::Diva Store",
        "update",
        {"content": with_block},
        {"content": without_block},
    )
    assert custom_block_removals([removal]) == ["Workspace::Diva Store"]
    # Keeping the mount, adding one, creates and non-workspace updates pass.
    keep = Action(
        "desk",
        "Workspace::Diva Store",
        "update",
        {"content": with_block},
        {"content": with_block},
    )
    add = Action(
        "desk",
        "Workspace::Diva Store",
        "update",
        {"content": without_block},
        {"content": with_block},
    )
    create = Action("desk", "Workspace::New", "create", None, {"content": without_block})
    other = Action(
        "desk", "Number Card::X", "update", {"content": with_block}, {"content": without_block}
    )
    assert custom_block_removals([keep, add, create, other]) == []
    # Unparsable content never blocks a run.
    broken = Action(
        "desk",
        "Workspace::Diva Store",
        "update",
        {"content": "not json"},
        {"content": without_block},
    )
    assert custom_block_removals([broken]) == []
