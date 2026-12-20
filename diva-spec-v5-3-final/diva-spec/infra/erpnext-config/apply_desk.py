"""Idempotent Desk layout: workspaces, charts and number cards (ENH-E-02).

Applies a declarative `desk.yaml` through the ERPNext REST API, with a dry-run
diff by default. Re-running must change nothing. Everything is stored as data
(Workspace, Dashboard Chart, Number Card); no core code is touched.

Usage:
  ERPNEXT_URL=... ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \
    python3 infra/erpnext-config/apply_desk.py --config infra/erpnext-config/desk.yaml [--apply]
  ERPNEXT_URL=... ERPNEXT_USER=... ERPNEXT_PASSWORD=... (session login fallback)
"""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from apply import Action, ApiError, Client, _query, _quoted, _short

# Fields stored as JSON text in the database but written as YAML structures.
JSON_FIELDS = frozenset(
    {
        "content",
        "filters_json",
        "dynamic_filters_json",
        "filters_config",
        "custom_options",
        "chart_options",
    }
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _canon(value: Any) -> str:
    """Canonical JSON for a value that may already be a JSON string."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return str(value)
    return str(json.dumps(value, sort_keys=True, separators=(",", ":")))


def _workspace_content(name: str, blocks: list[dict[str, Any]]) -> str:
    """Build the workspace `content` JSON with stable block ids.

    The ids are derived from the workspace, block index, type and key, so a
    second apply produces byte-identical content (idempotent).
    """
    out: list[dict[str, Any]] = []
    for index, block in enumerate(blocks):
        block_type = str(block["type"])
        data = {key: value for key, value in block.items() if key != "type"}
        key = (
            data.get("text")
            or data.get("shortcut_name")
            or data.get("chart_name")
            or data.get("number_card_name")
            or data.get("card_name")
            or data.get("custom_block_name")
            or str(index)
        )
        digest = hashlib.sha1(f"{name}:{index}:{block_type}:{key}".encode()).hexdigest()[:10]
        out.append({"id": digest, "type": block_type, "data": data})
    return json.dumps(out, separators=(",", ":"))


# Long-form block content lives in reviewable files, not in YAML literals; the
# applier reads them and writes the plain field, so the stored document is
# still pure data and a second dry run reports no change.
FILE_FIELDS = {"html": "html_file", "script": "script_file", "style": "style_file"}


def load_block_files(config_dir: Path, entries: list[dict[str, Any]]) -> None:
    """Replace `html_file`/`script_file`/`style_file` with the file contents."""
    for entry in entries:
        for field, key in FILE_FIELDS.items():
            relative = entry.pop(key, None)
            if not relative:
                continue
            path = (config_dir / str(relative)).resolve()
            entry[field] = path.read_text(encoding="utf-8")


def _desired(entry: dict[str, Any]) -> dict[str, Any]:
    """Turn a YAML entry into the REST payload for its doctype."""
    payload: dict[str, Any] = {}
    values = entry.get("set") or {
        key: value
        for key, value in entry.items()
        if key not in {"doctype", "name", "children", "set"}
    }
    for key, value in values.items():
        if key == "content" and entry["doctype"] == "Workspace" and not isinstance(value, str):
            payload[key] = _workspace_content(str(entry["name"]), value)
        elif key in JSON_FIELDS and not isinstance(value, str):
            payload[key] = json.dumps(value, separators=(",", ":"))
        else:
            payload[key] = value
    for child, rows in entry.get("children", {}).items():
        payload[child] = rows
    return payload


def _same(current: dict[str, Any], key: str, desired: Any) -> bool:
    if key in JSON_FIELDS:
        return _canon(current.get(key)) == _canon(desired)
    if isinstance(desired, list):
        current_rows = current.get(key) or []
        if len(current_rows) != len(desired):
            return False
        for current_row, desired_row in zip(current_rows, desired, strict=True):
            for row_key, row_value in desired_row.items():
                if _text(current_row.get(row_key)) != _text(row_value):
                    return False
        return True
    return _text(current.get(key)) == _text(desired)


def plan_entries(
    entries: list[dict[str, Any]], existing: dict[tuple[str, str], dict[str, Any]]
) -> list[Action]:
    actions: list[Action] = []
    for entry in entries:
        doctype, name = str(entry["doctype"]), str(entry["name"])
        desired = _desired(entry)
        current = existing.get((doctype, name))
        target = f"{doctype}::{name}"
        if current is None:
            actions.append(Action("desk", target, "create", None, desired))
            continue
        if any(not _same(current, key, value) for key, value in desired.items()):
            shown = {key: current.get(key) for key in desired}
            actions.append(Action("desk", target, "update", shown, desired))
        else:
            actions.append(Action("desk", target, "noop", _summary(desired), desired))
    return actions


def _content_block_types(content: Any) -> set[str]:
    """Block types in a workspace `content` value (JSON text or parsed list)."""
    try:
        blocks = json.loads(content) if isinstance(content, str) else content
    except (TypeError, ValueError):
        return set()
    if not isinstance(blocks, list):
        return set()
    return {str(block.get("type")) for block in blocks if isinstance(block, dict)}


def custom_block_removals(actions: list[Action]) -> list[str]:
    """Workspace updates that would unmount a Custom HTML Block.

    A stale config copy (e.g. the one baked into a container image) once
    rewrote the Dukkan workspace with the pre-block layout, silently
    unhooking the dashboard. Refusing that shape turns the next stale run
    into a loud failure instead of a missing dashboard; `--force` is the
    explicit override for an intentional removal.
    """
    offenders: list[str] = []
    for action in actions:
        if action.action != "update" or not action.target.startswith("Workspace::"):
            continue
        current_types = _content_block_types((action.current or {}).get("content"))
        desired_types = _content_block_types((action.desired or {}).get("content"))
        if "custom_block" in current_types and "custom_block" not in desired_types:
            offenders.append(action.target)
    return offenders


def _summary(values: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (value if not isinstance(value, (list, dict)) else f"<{type(value).__name__}>")
        for key, value in values.items()
    }


def fetch_existing(
    client: Client, entries: list[dict[str, Any]]
) -> dict[tuple[str, str], dict[str, Any]]:
    existing: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        doctype, name = str(entry["doctype"]), str(entry["name"])
        try:
            existing[(doctype, name)] = client.get(
                "/api/resource/" + _quoted(doctype) + "/" + _quoted(name)
            )["data"]
        except ApiError as exc:
            if exc.code != 404:
                raise
    return existing


def apply_entries(client: Client, entries: list[dict[str, Any]], actions: list[Action]) -> None:
    by_target = {f"{entry['doctype']}::{entry['name']}": entry for entry in entries}
    for action in actions:
        if action.action not in {"create", "update"}:
            continue
        entry = by_target[action.target]
        doctype, name = str(entry["doctype"]), str(entry["name"])
        payload = _desired(entry)
        if action.action == "create":
            body = {"doctype": doctype, "name": name, **payload}
            # Number Card.autoname uses the label, so create it with the
            # document name as a temporary label, then set the display label.
            if doctype == "Number Card" and payload.get("label") != name:
                body["label"] = name
                client.post("/api/resource/" + _quoted(doctype), body, retry=False)
                client.put(
                    "/api/resource/" + _quoted(doctype) + "/" + _quoted(name),
                    {"label": payload["label"]},
                )
            else:
                client.post("/api/resource/" + _quoted(doctype), body, retry=False)
        else:
            client.put(
                "/api/resource/" + _quoted(doctype) + "/" + _quoted(name),
                payload,
            )


def _shortcut_row(entry: dict[str, Any]) -> dict[str, Any]:
    """A Workspace Shortcut child row from a YAML entry."""
    return {
        "label": str(entry["label"]),
        "type": str(entry.get("type", "URL")),
        "url": str(entry.get("url", "")),
        "link_to": str(entry.get("link_to", "")),
        "icon": str(entry.get("icon", "link")),
        "doc_view": "",
        "report_ref_doctype": str(entry.get("report_ref_doctype", "")),
        "stats_filter": "",
    }


def _shortcut_block(workspace: str, label: str, col: int) -> dict[str, Any]:
    digest = hashlib.sha1(f"{workspace}:standard:{label}".encode()).hexdigest()[:10]
    return {"id": digest, "type": "shortcut", "data": {"shortcut_name": label, "col": col}}


def apply_standard_shortcuts(client: Client, entries: list[dict[str, Any]], apply: bool) -> int:
    """Append a shortcut to a standard workspace, idempotently.

    Standard workspaces cannot be edited directly (Frappe keeps site edits in a
    `Custom Workspace` delta), so this reads the base workspace and the existing
    delta, appends the block and widget once, and saves the delta.
    """
    changes = 0
    for entry in entries:
        workspace = str(entry["workspace"])
        label = str(entry["label"])
        try:
            base = client.get("/api/resource/" + _quoted("Workspace") + "/" + _quoted(workspace))[
                "data"
            ]
        except ApiError as exc:
            if exc.code == 404:
                print(f"missing  workspace  {workspace}::{label}")
                continue
            raise
        try:
            custom = client.get(
                "/api/resource/" + _quoted("Custom Workspace") + "/" + _quoted(workspace)
            )["data"]
        except ApiError as exc:
            if exc.code != 404:
                raise
            custom = None

        content = json.loads((custom or {}).get("content") or base.get("content") or "[]")
        widgets = json.loads((custom or {}).get("widgets") or "{}")
        already = any(str(row.get("label")) == label for row in base.get("shortcuts") or []) or any(
            block.get("type") == "shortcut" and block.get("data", {}).get("shortcut_name") == label
            for block in content
        )
        if already:
            print(f"noop     shortcut   {workspace}::{label}")
            continue

        changes += 1
        content.append(_shortcut_block(workspace, label, int(entry.get("col", 3))))
        widgets.setdefault("shortcut", []).append(_shortcut_row(entry))
        print(f"create   shortcut   {workspace}::{label}")
        if apply:
            payload = {
                "workspace": workspace,
                "content": json.dumps(content, separators=(",", ":")),
                "widgets": json.dumps(widgets, separators=(",", ":")),
            }
            if custom:
                client.put(
                    "/api/resource/" + _quoted("Custom Workspace") + "/" + _quoted(workspace),
                    payload,
                )
            else:
                client.post("/api/resource/" + _quoted("Custom Workspace"), payload, retry=False)
    return changes


@dataclass(frozen=True)
class WorkspaceTrimPlan:
    """A validated workspace-trim action, computed before any write happens."""

    target: str
    action: str
    workspace: str
    payload: dict[str, Any] | None = None


def _blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError(f"workspace content is not valid JSON: {exc}") from exc
    else:
        parsed = content
    if not isinstance(parsed, list):
        raise ValueError("workspace content must be a JSON list")
    blocks: list[dict[str, Any]] = []
    for index, block in enumerate(parsed):
        if not isinstance(block, dict):
            raise ValueError(f"workspace content block #{index} is not an object")
        blocks.append(block)
    return blocks


def _block_data(block: dict[str, Any]) -> dict[str, Any]:
    data = block.get("data")
    return data if isinstance(data, dict) else {}


def _card_names(content: Any) -> set[str]:
    return {
        str(_block_data(block).get("card_name"))
        for block in _blocks(content)
        if block.get("type") == "card" and _block_data(block).get("card_name")
    }


def trim_workspace_content(content: Any, remove_cards: list[str]) -> tuple[str, list[str]]:
    """Return workspace content without the named link cards and the removed names."""
    blocks = _blocks(content)
    wanted = {str(name) for name in remove_cards}
    kept: list[dict[str, Any]] = []
    removed: list[str] = []
    for block in blocks:
        card = str(_block_data(block).get("card_name") or "")
        if block.get("type") == "card" and card in wanted:
            removed.append(card)
            continue
        kept.append(block)
    return json.dumps(kept, separators=(",", ":")), removed


def _prune_card_widgets(widgets: Any, remove_cards: list[str]) -> tuple[str, bool]:
    """Drop added card widget definitions matching trimmed card names."""
    text = widgets if isinstance(widgets, str) and widgets else "{}"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text, False
    if not isinstance(parsed, dict):
        return text, False
    cards = parsed.get("card")
    if not isinstance(cards, list):
        return text, False
    wanted = {str(name) for name in remove_cards}
    kept = [
        card for card in cards if not (isinstance(card, dict) and str(card.get("label")) in wanted)
    ]
    if len(kept) == len(cards):
        return text, False
    parsed["card"] = kept
    return json.dumps(parsed, separators=(",", ":")), True


WORKSPACE_LINK_KEYS = (
    "label",
    "link_type",
    "link_to",
    "onboard",
    "only_for",
    "dependencies",
    "is_query_report",
)


def _card_links(card: dict[str, Any]) -> list[dict[str, Any]]:
    links = card.get("links")
    if isinstance(links, str):
        try:
            links = json.loads(links)
        except json.JSONDecodeError:
            links = []
    if not isinstance(links, list):
        return []
    return [
        {key: row.get(key) for key in WORKSPACE_LINK_KEYS} for row in links if isinstance(row, dict)
    ]


def _base_link_cards(links: Any) -> list[dict[str, Any]]:
    """Group a base workspace's flat `links` rows into card widget definitions."""
    if not isinstance(links, list):
        return []
    cards: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    rows = [row for row in links if isinstance(row, dict)]
    for row in sorted(rows, key=lambda item: int(item.get("idx") or 0)):
        if row.get("type") == "Card Break":
            current = {
                "label": row.get("label"),
                "icon": row.get("icon"),
                "description": row.get("description"),
                "hidden": row.get("hidden") or 0,
                "links": [],
            }
            cards.append(current)
        elif row.get("type") == "Link" and current is not None:
            current["links"].append({key: row.get(key) for key in WORKSPACE_LINK_KEYS})
    for card in cards:
        card["link_count"] = len(card["links"])
        card["links"] = json.dumps(card["links"], separators=(",", ":"))
    return cards


def remove_workspace_links(
    widgets: Any, base_links: Any, remove_links: list[str]
) -> tuple[str, bool]:
    """Hide named links by overriding their card in `Custom Workspace.widgets`.

    Frappe's `Workspace.build_links_table_from_card` replaces a shipped card
    when a `widgets.card` entry carries the same label, so an override with
    the unwanted links removed hides them without touching the app-owned
    Workspace record. Unknown link names raise before any write.
    """
    text = widgets if isinstance(widgets, str) and widgets else "{}"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    raw_existing = parsed.get("card")
    existing: list[Any] = raw_existing if isinstance(raw_existing, list) else []
    wanted = {str(name) for name in remove_links}
    if not wanted:
        return text, False

    effective: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    base_cards = _base_link_cards(base_links)
    for card in base_cards:
        label = str(card.get("label"))
        effective[label] = card
        order.append(label)
    for card in existing:
        if isinstance(card, dict) and card.get("label") is not None:
            label = str(card["label"])
            normalized = dict(card)
            normalized["links"] = _card_links(card)
            effective[label] = normalized
            if label not in order:
                order.append(label)

    # Validate against the base links as well as live overrides so a second
    # run (where the override already dropped them) stays idempotent.
    present: set[str] = set()
    existing_cards = [card for card in existing if isinstance(card, dict)]
    for card in [*base_cards, *existing_cards]:
        for link in _card_links(card):
            present.add(str(link.get("label")))
    missing = sorted(wanted - present)
    if missing:
        raise ValueError(f"unknown link(s) in config: {', '.join(missing)}")

    overrides: dict[str, dict[str, Any]] = {}
    for label in order:
        card = effective[label]
        links = _card_links(card)
        kept = [link for link in links if str(link.get("label")) not in wanted]
        if len(kept) == len(links):
            continue
        override = dict(card)
        override["label"] = label
        override["links"] = json.dumps(kept, separators=(",", ":"))
        override["link_count"] = len(kept)
        overrides[label] = override

    merged: list[Any] = []
    replaced: set[str] = set()
    for card in existing:
        if isinstance(card, dict) and str(card.get("label")) in overrides:
            label = str(card["label"])
            merged.append(overrides[label])
            replaced.add(label)
        else:
            merged.append(card)
    for label in order:
        if label in overrides and label not in replaced:
            merged.append(overrides[label])
    parsed["card"] = merged
    new_text = json.dumps(parsed, separators=(",", ":"))
    return new_text, _canon(new_text) != _canon(text)


def plan_workspace_trims(client: Client, entries: list[dict[str, Any]]) -> list[WorkspaceTrimPlan]:
    """Validate every trim and compute its write payload without mutating anything.

    Validation runs for all workspaces first, so an unknown card or malformed
    content on a later workspace cannot leave earlier workspaces partially
    trimmed.
    """
    plans: list[WorkspaceTrimPlan] = []
    for entry in entries:
        workspace = str(entry["workspace"])
        remove_cards = [str(name) for name in entry.get("remove_cards") or []]
        target = f"workspace_trim  {workspace}"
        try:
            base = client.get("/api/resource/Workspace/" + _quoted(workspace))["data"]
        except ApiError as exc:
            if exc.code == 404:
                plans.append(WorkspaceTrimPlan(target, "missing", workspace))
                continue
            raise
        try:
            custom = client.get("/api/resource/Custom%20Workspace/" + _quoted(workspace))["data"]
        except ApiError as exc:
            if exc.code != 404:
                raise
            custom = None
        base_content = base.get("content") or "[]"
        current_source = (custom or {}).get("content") or base_content
        known = _card_names(base_content) | _card_names(current_source)
        missing_cards = [name for name in remove_cards if name not in known]
        if missing_cards:
            raise ValueError(f"{target}: unknown card(s) in config: {', '.join(missing_cards)}")
        desired_content, _removed = trim_workspace_content(current_source, remove_cards)
        remove_links = [str(name) for name in entry.get("remove_links") or []]
        desired_widgets, widgets_changed = _prune_card_widgets(
            (custom or {}).get("widgets"), remove_cards
        )
        if remove_links:
            try:
                desired_widgets, links_changed = remove_workspace_links(
                    desired_widgets, base.get("links"), remove_links
                )
            except ValueError as exc:
                raise ValueError(f"{target}: {exc}") from exc
            widgets_changed = widgets_changed or links_changed
        custom_widgets = (custom or {}).get("widgets") or "{}"
        if custom is None:
            plans.append(
                WorkspaceTrimPlan(
                    target,
                    "create",
                    workspace,
                    {
                        "workspace": workspace,
                        "content": desired_content,
                        "widgets": desired_widgets,
                    },
                )
            )
            continue
        content_changed = _canon(custom.get("content") or base_content) != _canon(desired_content)
        if not content_changed and not widgets_changed:
            plans.append(WorkspaceTrimPlan(target, "noop", workspace))
            continue
        payload: dict[str, Any] = {"content": desired_content}
        if widgets_changed or custom_widgets != desired_widgets:
            payload["widgets"] = desired_widgets
        plans.append(WorkspaceTrimPlan(target, "update", workspace, payload))
    return plans


def apply_workspace_trims(
    client: Client,
    entries: list[dict[str, Any]],
    apply: bool,
    *,
    plans: list[WorkspaceTrimPlan] | None = None,
) -> int:
    """Trim named cards from standard workspaces via a Custom Workspace snapshot.

    Standard workspaces are app-owned; their layout changes live in a
    `Custom Workspace` delta whose content is a full snapshot of the blocks.
    Removing a card block hides that card (its links stay in the base record).
    Removing individual links overrides their card in `widgets.card` with the
    remaining links, which Frappe substitutes for the shipped card.

    Limitation: the snapshot is copied from the base workspace the first time a
    trim is written. If a later ERPNext upgrade adds blocks to that standard
    workspace, the old Custom Workspace snapshot hides them; after an upgrade,
    delete that Custom Workspace record and re-run `apply_desk.py` to rebuild
    the snapshot from the new base layout.
    """
    resolved = plans if plans is not None else plan_workspace_trims(client, entries)
    changes = 0
    for plan in resolved:
        if plan.action == "missing":
            print(f"missing  {plan.target}")
            continue
        if plan.action == "noop":
            print(f"noop     {plan.target}")
            continue
        changes += 1
        print(f"{plan.action:8} {plan.target}")
        if not apply or plan.payload is None:
            continue
        if plan.action == "create":
            client.post(
                "/api/resource/" + _quoted("Custom Workspace"),
                plan.payload,
                retry=False,
            )
        elif plan.action == "update":
            client.put(
                "/api/resource/" + _quoted("Custom Workspace") + "/" + _quoted(plan.workspace),
                plan.payload,
            )
        else:
            raise ValueError(f"{plan.target}: unknown trim action {plan.action!r}")
    return changes


def apply_custom_sidebars(client: Client, entries: list[dict[str, Any]], apply: bool) -> int:
    """Create/update the site-wide `Custom Sidebar` layer, idempotently (DEC-140).

    A `Sidebar` document cannot be written outside developer mode, so the
    site-owned mechanism is a `Custom Sidebar` keyed by module. Its name is
    a hash, so the document is resolved by `module` + falsy `user` (the
    site layer), then compared field by field with `_same`, which already
    handles the `sidebar_items` child list.
    """
    changes = 0
    for entry in entries:
        module = str(entry["module"])
        user = str(entry.get("user") or "")
        desired = {
            key: value
            for key, value in entry.items()
            if key not in {"module", "user", "sidebar_items", "name"}
        }
        desired["module"] = module
        if user:
            desired["user"] = user
        desired["sidebar_items"] = entry.get("sidebar_items", [])
        target = f"Custom Sidebar::{module}::{user or '<site>'}"
        rows = client.get(
            "/api/resource/"
            + _quoted("Custom Sidebar")
            + _query([["module", "=", module]], ["name", "module", "user"])
        )["data"]
        match = next((row for row in rows if str(row.get("user") or "") == user), None)
        if match is None:
            changes += 1
            print(f"create   custom_sidebar  {target}")
            if apply:
                client.post(
                    "/api/resource/" + _quoted("Custom Sidebar"),
                    {"doctype": "Custom Sidebar", **desired},
                    retry=False,
                )
            continue
        current = client.get(
            "/api/resource/" + _quoted("Custom Sidebar") + "/" + _quoted(str(match["name"]))
        )["data"]
        changed = any(not _same(current, key, value) for key, value in desired.items())
        if not changed:
            print(f"noop     custom_sidebar  {target}")
            continue
        changes += 1
        print(f"update   custom_sidebar  {target}")
        if apply:
            client.put(
                "/api/resource/" + _quoted("Custom Sidebar") + "/" + _quoted(str(match["name"])),
                desired,
            )
    return changes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow removing a mounted custom_block from a workspace (dangerous)",
    )
    args = parser.parse_args()

    base = os.environ.get("ERPNEXT_URL", "").rstrip("/")
    if not base:
        sys.exit("Set ERPNEXT_URL")

    with open(args.config, encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}

    entries: list[dict[str, Any]] = []
    for section, doctype in (
        ("dashboard_charts", "Dashboard Chart"),
        ("number_cards", "Number Card"),
        ("custom_html_blocks", "Custom HTML Block"),
        ("workspaces", "Workspace"),
    ):
        for raw in config.get(section, []):
            name = raw.get("name") or raw.get("chart_name") or raw.get("label")
            if not name:
                sys.exit(f"{section} entry is missing a name")
            entries.append({"doctype": doctype, "name": str(name), **raw})

    load_block_files(Path(args.config).resolve().parent, entries)

    client = Client(base)
    key, secret = os.environ.get("ERPNEXT_API_KEY"), os.environ.get("ERPNEXT_API_SECRET")
    if key and secret:
        client.headers["Authorization"] = f"token {key}:{secret}"
    else:
        user, password = os.environ.get("ERPNEXT_USER"), os.environ.get("ERPNEXT_PASSWORD")
        if not (user and password):
            sys.exit("Set ERPNEXT_API_KEY/ERPNEXT_API_SECRET or ERPNEXT_USER/ERPNEXT_PASSWORD")
        client.post("/api/method/login", {"usr": user, "pwd": password})

    existing = fetch_existing(client, entries)
    actions = plan_entries(entries, existing)

    for action in actions:
        print(
            f"{action.action:8} {action.kind:10} {action.target}  "
            f"current={_short(action.current)} desired={_short(action.desired)}"
        )
    changed = [action for action in actions if action.action in {"create", "update"}]
    removals = custom_block_removals(actions)
    if removals and not args.force:
        for target in removals:
            print(
                f"refusing to unmount custom HTML Block in {target}: "
                "the desired content has no custom_block. If this is a stale "
                "config copy, re-apply from the repository config; pass "
                "--force only for an intentional removal.",
                file=sys.stderr,
            )
        return 2
    trim_entries = config.get("workspace_trims", [])
    try:
        # Preflight every trim before any write (unknown card/link names stop
        # the run). Re-plan below because standard shortcuts may create the
        # same Custom Workspace first (Stock carries both).
        plan_workspace_trims(client, trim_entries)
    except ValueError as exc:
        print(f"refusing workspace trim: {exc}", file=sys.stderr)
        return 2
    shortcut_changes = apply_standard_shortcuts(
        client, config.get("standard_shortcuts", []), apply=args.apply
    )
    sidebar_changes = apply_custom_sidebars(
        client, config.get("custom_sidebars", []), apply=args.apply
    )
    trim_plans = plan_workspace_trims(client, trim_entries)
    trim_changes = apply_workspace_trims(client, trim_entries, apply=args.apply, plans=trim_plans)
    total = len(changed) + shortcut_changes + sidebar_changes + trim_changes
    print(f"\n{total} change(s), {len(actions) - len(changed)} no-op/missing")

    if args.apply and changed:
        apply_entries(client, entries, changed)
    if args.apply and total:
        print("applied")
    elif not args.apply:
        print("dry run (use --apply to write)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
