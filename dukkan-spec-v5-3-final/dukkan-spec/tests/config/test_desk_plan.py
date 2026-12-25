"""Unit tests for the Desk layout planner (ENH-E-02)."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from apply import Action, ApiError
from apply_desk import (
    _desired,
    _same,
    _workspace_content,
    apply_entries,
    apply_standard_shortcuts,
    apply_workspace_trims,
    custom_block_removals,
    load_block_files,
    plan_entries,
    plan_workspace_trims,
    trim_workspace_content,
)


def _chart(**overrides: Any) -> dict[str, Any]:
    entry = {
        "doctype": "Dashboard Chart",
        "name": "Dukkan Sales Trend",
        "chart_name": "Dukkan Sales Trend",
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
    first = _workspace_content("Dukkan", blocks)
    second = _workspace_content("Dukkan", blocks)
    assert first == second
    assert '"id":"' in first
    assert _workspace_content("Dukkan Reports", blocks) != first


def test_json_fields_are_canonical_for_comparison() -> None:
    current = {"filters_json": '[["Sales Invoice", "docstatus", "=", 1]]'}
    desired = _desired(_chart())
    assert _same(current, "filters_json", desired["filters_json"])


def test_chart_plan_create_noop_update() -> None:
    entry = _chart()
    assert plan_entries([entry], {})[0].action == "create"
    existing = {
        ("Dashboard Chart", "Dukkan Sales Trend"): {
            "name": "Dukkan Sales Trend",
            "chart_name": "Dukkan Sales Trend",
            "chart_type": "Sum",
            "document_type": "Sales Invoice",
            "is_public": 1,
            "filters_json": '[["Sales Invoice", "docstatus", "=", 1]]',
            "creation": "2026-10-29",
        }
    }
    assert plan_entries([entry], existing)[0].action == "noop"
    existing[("Dashboard Chart", "Dukkan Sales Trend")]["chart_type"] = "Bar"
    assert plan_entries([entry], existing)[0].action == "update"


def test_workspace_child_rows_ignore_server_fields() -> None:
    entry = {
        "doctype": "Workspace",
        "name": "Dukkan",
        "label": "Dukkan",
        "charts": [{"chart_name": "Dukkan Sales Trend", "label": "Sales Trend"}],
        "shortcuts": [{"label": "Open POS", "type": "URL", "url": "/pos/"}],
    }
    existing = {
        ("Workspace", "Dukkan"): {
            "name": "Dukkan",
            "label": "Dukkan",
            "charts": [
                {
                    "name": "row1",
                    "parent": "Dukkan",
                    "chart_name": "Dukkan Sales Trend",
                    "label": "Sales Trend",
                }
            ],
            "shortcuts": [
                {
                    "name": "row2",
                    "parent": "Dukkan",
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
        "name": "Dukkan Today Sales",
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
        [Action("desk", "Number Card::Dukkan Today Sales", "create", None, desired)],
    )
    assert client.calls[0][0] == "POST"
    assert client.calls[0][2]["label"] == "Dukkan Today Sales"
    assert client.calls[1][0] == "PUT"
    assert client.calls[1][2] == {"label": "Today's Sales"}


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.calls.append(("POST", path, payload))
        return {}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("PUT", path, payload))
        return {}


def test_custom_block_content_id_uses_the_block_name() -> None:
    blocks = [{"type": "custom_block", "custom_block_name": "Dukkan Dashboard", "col": 12}]
    content = _workspace_content("Dukkan", blocks)
    assert '"custom_block_name":"Dukkan Dashboard"' in content
    assert '"col":12' in content
    other = _workspace_content(
        "Dukkan", [{"type": "custom_block", "custom_block_name": "Another", "col": 12}]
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
            "name": "Dukkan Dashboard",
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

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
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
                "link_to": "Dukkan",
                "icon": "house",
                "added": 1,
                "hidden": 0,
            },
            {
                "type": "Link",
                "label": "Analytics",
                "link_type": "URL",
                "url": "/desk/dukkan#analytics",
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


def test_trim_workspace_content_removes_only_named_cards() -> None:
    content = json.dumps(
        [
            {"id": "a", "type": "card", "data": {"card_name": "Keep Me", "col": 4}},
            {"id": "b", "type": "card", "data": {"card_name": "Drop Me", "col": 4}},
            {"id": "c", "type": "shortcut", "data": {"shortcut_name": "Open POS"}},
        ]
    )
    trimmed, removed = trim_workspace_content(content, ["Drop Me"])
    assert removed == ["Drop Me"]
    blocks = json.loads(trimmed)
    assert [block["data"].get("card_name") or block["type"] for block in blocks] == [
        "Keep Me",
        "shortcut",
    ]


def test_workspace_trim_removes_links_via_card_override() -> None:
    content = json.dumps(
        [
            {"id": "a", "type": "card", "data": {"card_name": "Setup", "col": 4}},
            {"id": "b", "type": "shortcut", "data": {"shortcut_name": "Product Info"}},
        ]
    )
    base = {
        "name": "Stock",
        "content": content,
        "links": [
            {"idx": 1, "type": "Card Break", "label": "Setup", "hidden": 0},
            {
                "idx": 2,
                "type": "Link",
                "label": "Manufacturer",
                "link_type": "DocType",
                "link_to": "Manufacturer",
            },
            {
                "idx": 3,
                "type": "Link",
                "label": "Warehouse Type",
                "link_type": "DocType",
                "link_to": "Warehouse Type",
            },
            {
                "idx": 4,
                "type": "Link",
                "label": "Quality Inspection Template",
                "link_type": "DocType",
                "link_to": "Quality Inspection Template",
            },
        ],
    }
    entry = {
        "workspace": "Stock",
        "remove_links": ["Manufacturer", "Quality Inspection Template"],
    }
    existing = {
        "name": "Stock",
        "content": content,
        "widgets": json.dumps({"shortcut": [{"label": "Product Info"}]}),
    }
    client = _FakeWorkspaceClient(base, existing)
    assert apply_workspace_trims(cast(Any, client), [entry], apply=True) == 1
    assert client.calls[0][0] == "PUT"
    payload = client.calls[0][2]
    widgets = json.loads(payload["widgets"])
    assert len(widgets["card"]) == 1
    card = widgets["card"][0]
    assert card["label"] == "Setup"
    assert card["link_count"] == 1
    assert [link["label"] for link in json.loads(card["links"])] == ["Warehouse Type"]
    # Existing widget (shortcut) survives the card override.
    assert widgets["shortcut"] == [{"label": "Product Info"}]
    # Second run with the stored snapshot is a no-op.
    stored = {"name": "Stock", "content": payload["content"], "widgets": payload["widgets"]}
    client = _FakeWorkspaceClient(base, stored)
    assert apply_workspace_trims(cast(Any, client), [entry], apply=True) == 0
    assert client.calls == []
    # Unknown link names fail validation before any write.
    bad = {"workspace": "Stock", "remove_links": ["Not A Link"]}
    client = _FakeWorkspaceClient(base)
    with pytest.raises(ValueError, match="unknown link"):
        apply_workspace_trims(cast(Any, client), [bad], apply=True)
    assert client.calls == []


class _StatefulWorkspaceClient:
    """A fake that keeps the Custom Workspace written by a shortcut create."""

    def __init__(self, base: dict[str, Any]) -> None:
        self.base = base
        self.custom: dict[str, Any] | None = None
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, path: str) -> dict[str, Any]:
        if "/Custom%20Workspace/" in path:
            if self.custom is None:
                raise ApiError("missing", 404)
            return {"data": self.custom}
        if "/Workspace/" in path:
            return {"data": self.base}
        return {"data": {}}

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.calls.append(("POST", path, payload))
        self.custom = {"name": payload["workspace"], **payload}
        return {}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("PUT", path, payload))
        if self.custom is not None:
            self.custom.update(payload)
        return {}


def test_shortcut_then_trim_replans_update_instead_of_double_create() -> None:
    """Stock gets Product Info and a link trim; a fresh install must POST once."""
    content = json.dumps([{"id": "a", "type": "card", "data": {"card_name": "Setup", "col": 4}}])
    base = {
        "name": "Stock",
        "content": content,
        "shortcuts": [],
        "links": [
            {"idx": 1, "type": "Card Break", "label": "Setup", "hidden": 0},
            {
                "idx": 2,
                "type": "Link",
                "label": "Manufacturer",
                "link_type": "DocType",
                "link_to": "Manufacturer",
            },
            {
                "idx": 3,
                "type": "Link",
                "label": "Warehouse Type",
                "link_type": "DocType",
                "link_to": "Warehouse Type",
            },
        ],
    }
    client = _StatefulWorkspaceClient(base)
    shortcut = {
        "workspace": "Stock",
        "label": "Product Info",
        "type": "URL",
        "url": "/product_info",
        "icon": "search",
        "col": 3,
    }
    trim = {"workspace": "Stock", "remove_links": ["Manufacturer"]}
    assert apply_standard_shortcuts(cast(Any, client), [shortcut], apply=True) == 1
    assert [call[0] for call in client.calls] == ["POST"]
    plans = plan_workspace_trims(cast(Any, client), [trim])
    assert plans[0].action == "update"
    assert apply_workspace_trims(cast(Any, client), [trim], apply=True, plans=plans) == 1
    assert [call[0] for call in client.calls] == ["POST", "PUT"]
    widgets = json.loads(client.custom["widgets"])
    assert widgets["shortcut"][0]["label"] == "Product Info"
    links = json.loads(widgets["card"][0]["links"])
    assert [link["label"] for link in links] == ["Warehouse Type"]


class _FakeWorkspaceClient:
    def __init__(self, base: dict[str, Any], custom: dict[str, Any] | None = None) -> None:
        self.base = base
        self.custom = custom
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, path: str) -> dict[str, Any]:
        if "/Custom%20Workspace/" in path:
            if self.custom is None:
                raise ApiError("missing", 404)
            return {"data": self.custom}
        if "/Workspace/" in path:
            return {"data": self.base}
        return {"data": {}}

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.calls.append(("POST", path, payload))
        return {}

    def put(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("PUT", path, payload))
        return {}


def test_apply_workspace_trims_create_update_noop() -> None:
    content = json.dumps(
        [
            {"id": "a", "type": "card", "data": {"card_name": "Keep Me", "col": 4}},
            {"id": "b", "type": "card", "data": {"card_name": "Drop Me", "col": 4}},
        ]
    )
    entry = {"workspace": "Accounting", "remove_cards": ["Drop Me"]}
    base = {"name": "Accounting", "content": content}
    # Missing Custom Workspace -> create a snapshot without the card.
    client = _FakeWorkspaceClient(base)
    assert apply_workspace_trims(cast(Any, client), [entry], apply=True) == 1
    assert client.calls[0][0] == "POST"
    assert client.calls[0][2]["workspace"] == "Accounting"
    assert "Drop Me" not in client.calls[0][2]["content"]
    # Existing snapshot already trimmed -> noop.
    client = _FakeWorkspaceClient(
        base,
        {
            "name": "Accounting",
            "content": json.dumps([json.loads(content)[0]]),
            "widgets": "{}",
        },
    )
    assert apply_workspace_trims(cast(Any, client), [entry], apply=True) == 0
    assert client.calls == []
    # Existing snapshot still has the card -> update content in place.
    client = _FakeWorkspaceClient(base, {"name": "Accounting", "content": content, "widgets": "{}"})
    assert apply_workspace_trims(cast(Any, client), [entry], apply=True) == 1
    assert client.calls[0][0] == "PUT"
    assert "Drop Me" not in client.calls[0][2]["content"]


def test_custom_block_removal_is_detected_and_refused() -> None:
    """A stale config must not silently unmount a workspace Custom Block."""
    with_block = _workspace_content(
        "Dukkan", [{"type": "custom_block", "custom_block_name": "Dukkan Dashboard"}]
    )
    without_block = _workspace_content(
        "Dukkan", [{"type": "header", "text": "Welcome back!", "col": 12}]
    )
    removal = Action(
        "desk",
        "Workspace::Dukkan",
        "update",
        {"content": with_block},
        {"content": without_block},
    )
    assert custom_block_removals([removal]) == ["Workspace::Dukkan"]
    # Keeping the mount, adding one, creates and non-workspace updates pass.
    keep = Action(
        "desk",
        "Workspace::Dukkan",
        "update",
        {"content": with_block},
        {"content": with_block},
    )
    add = Action(
        "desk",
        "Workspace::Dukkan",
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
        "Workspace::Dukkan",
        "update",
        {"content": "not json"},
        {"content": without_block},
    )
    assert custom_block_removals([broken]) == []


class _MultiWorkspaceClient:
    def __init__(self, bases: dict[str, dict[str, Any]]) -> None:
        self.bases = bases
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, path: str) -> dict[str, Any]:
        if "/Custom%20Workspace/" in path:
            raise ApiError("missing", 404)
        workspace = path.rsplit("/", 1)[-1]
        return {"data": self.bases[workspace]}

    def post(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.writes.append(("POST", path, payload))
        return {}

    def put(self, path: str, payload: dict[str, Any], *, retry: bool = True) -> dict[str, Any]:
        self.writes.append(("PUT", path, payload))
        return {}


def test_workspace_trim_validation_finishes_before_any_write() -> None:
    def content(*cards: str) -> str:
        return json.dumps(
            [{"id": name, "type": "card", "data": {"card_name": name, "col": 4}} for name in cards]
        )

    client = _MultiWorkspaceClient(
        {
            "Accounting": {"name": "Accounting", "content": content("Drop Me")},
            "Buying": {"name": "Buying", "content": content("Keep Me")},
        }
    )
    entries = [
        {"workspace": "Accounting", "remove_cards": ["Drop Me"]},
        {"workspace": "Buying", "remove_cards": ["Not In Workspace"]},
    ]
    with pytest.raises(ValueError, match="unknown card"):
        plan_workspace_trims(cast(Any, client), entries)
    with pytest.raises(ValueError, match="unknown card"):
        apply_workspace_trims(cast(Any, client), entries, apply=True)
    # The first workspace was valid, but validation failed before any write.
    assert client.writes == []


def test_workspace_trim_rejects_non_dict_blocks_and_guards_widget_cards() -> None:
    with pytest.raises(ValueError, match="not an object"):
        trim_workspace_content(json.dumps([{"type": "card"}, "oops"]), ["Drop Me"])

    content = json.dumps(
        [
            {"id": "a", "type": "card", "data": "malformed data"},
            {"id": "b", "type": "card", "data": {"card_name": "Drop Me", "col": 4}},
        ]
    )
    trimmed, removed = trim_workspace_content(content, ["Drop Me"])
    assert removed == ["Drop Me"]
    assert json.loads(trimmed) == [{"id": "a", "type": "card", "data": "malformed data"}]

    base = {"name": "Accounting", "content": content}
    custom = {
        "name": "Accounting",
        "content": content,
        "widgets": json.dumps({"card": [{"label": "Drop Me"}, "junk"]}),
    }
    client = _FakeWorkspaceClient(base, custom)
    assert (
        apply_workspace_trims(
            cast(Any, client),
            [{"workspace": "Accounting", "remove_cards": ["Drop Me"]}],
            apply=True,
        )
        == 1
    )
    widgets = json.loads(client.calls[0][2]["widgets"])
    assert widgets == {"card": ["junk"]}
