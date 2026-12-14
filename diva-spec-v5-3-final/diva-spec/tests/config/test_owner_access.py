"""Owner access configuration (DEC-104).

The owner removed Diva Guard and POS Next from the Desk apps screen (both now
open from the Diva Store dashboard) and asked for the `ahmed_ramadan` account to
land on Diva Store after login. Everything must be data in the config pipeline,
never a code path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _config() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "infra" / "erpnext-config" / "config.yaml").read_text("utf-8"))


def _desk() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text("utf-8"))


def test_ahmed_ramadan_record_redirects_him_to_diva_store() -> None:
    records = _config().get("records", [])
    rows = [
        record
        for record in records
        if record.get("doctype") == "User"
        and record.get("match", {}).get("username") == "ahmed_ramadan"
    ]
    assert len(rows) == 1, rows
    record = rows[0]
    assert record["create"] is False, "the pipeline must not create the staff account"
    assert record["set"]["default_app"] == "custom_reports"
    assert record["set"]["language"] == "ar"


def test_ahmed_ramadan_roles_are_additive_and_complete() -> None:
    entries = _config().get("user_roles", [])
    rows = [entry for entry in entries if entry["user"] == "ahmed_ramadan"]
    assert len(rows) == 1, rows
    roles = set(rows[0]["roles"])
    assert {"POSNext Cashier", "Sales User", "Stock User", "Purchase User"} <= roles


def test_apply_supports_update_only_records_and_additive_roles() -> None:
    source = (ROOT / "infra" / "erpnext-config" / "apply.py").read_text(encoding="utf-8")
    assert 'entry.get("create", True)' in source
    assert "plan_user_roles" in source
    assert "fetch_user_roles" in source


def test_diva_guard_workspace_is_manager_only() -> None:
    workspaces = {entry["name"]: entry for entry in _desk()["workspaces"]}
    guard = workspaces["Diva Guard"]
    roles = {row["role"] for row in guard["roles"]}
    assert roles == {
        "System Manager",
        "Sales Manager",
        "Sales Master Manager",
        "Purchase Manager",
        "Stock Manager",
        "Accounts Manager",
        "Accounts User",
    }
    assert "POSNext Cashier" not in roles
    assert "Sales User" not in roles


def test_diva_store_has_the_two_entry_points() -> None:
    """DEC-139/DEC-140: POS is a Quick Action in the block; Diva Guard is a
    sidebar row in the Custom Sidebar layer (desk.yaml), not a shortcut row
    (the page itself is one block)."""
    workspaces = {entry["name"]: entry for entry in _desk()["workspaces"]}
    store = workspaces["Diva Store"]
    assert [block["type"] for block in store["content"]] == ["custom_block"]
    flow = (ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_flow.js").read_text(
        encoding="utf-8"
    )
    assert 'href: "/pos/"' in flow
    # The in-block nav (and its approvals gate) is gone; the sidebar row is
    # permission-filtered by ERPNext against the workspace's own roles.
    assert "render_nav" not in flow
    sidebar = _desk()["custom_sidebars"][0]["sidebar_items"]
    guard_rows = [row for row in sidebar if row["label"] == "Diva Guard"]
    assert guard_rows and guard_rows[0]["link_type"] == "Workspace"
    assert guard_rows[0]["link_to"] == "Diva Guard"
    # POS and Guard stay off the apps screen (DEC-105).
    permissions = (ROOT / "apps" / "diva_guard" / "diva_guard" / "permissions.py").read_text(
        encoding="utf-8"
    )
    assert "def can_see_admin_apps" in permissions


def test_non_admin_staff_land_on_diva_store_after_login() -> None:
    """DEC-106: the login home page is the Diva Store dashboard for every
    non-admin staff account; the Administrator keeps the standard Desk."""
    home = (ROOT / "apps" / "diva_guard" / "diva_guard" / "home.py").read_text(encoding="utf-8")
    assert 'DIVA_STORE_ROUTE = "/desk/diva-store"' in home
    assert 'user in ("Administrator", "Guest")' in home
    assert '"System Manager" in frappe.get_roles(user)' in home
    hooks = (ROOT / "apps" / "diva_guard" / "diva_guard" / "hooks.py").read_text(encoding="utf-8")
    assert 'get_website_user_home_page = "diva_guard.home.get_website_user_home_page"' in hooks


def test_the_user_record_does_not_override_the_login_hook() -> None:
    """An explicit default_workspace would win over the hook, so it stays empty."""
    records = _config().get("records", [])
    row = next(
        record
        for record in records
        if record.get("doctype") == "User"
        and record.get("match", {}).get("username") == "ahmed_ramadan"
    )
    assert row["set"]["default_workspace"] == ""


def test_diva_workspace_urls_are_the_short_form() -> None:
    """DEC-122: a public workspace resolves at /desk/{slug}.

    The long `/desk/custom-reports/diva-store` form only appeared because the
    workspace lives in the Custom Reports module; the short form is what Frappe's
    own router resolves first and it is what the owner sees.
    """
    desk = _desk()
    urls = [
        shortcut["url"]
        for workspace in desk["workspaces"]
        for shortcut in workspace.get("shortcuts", [])
        if shortcut.get("type") == "URL"
    ]

    assert "/desk/diva-store" in urls
    assert "/desk/diva-guard" in urls
    assert "/desk/diva-reports" in urls
    assert not [url for url in urls if url.startswith("/app/")]
    assert not [url for url in urls if "/custom-reports/" in url]


def test_the_app_screen_routes_and_the_login_hook_use_the_short_form() -> None:
    guard_hooks = (ROOT / "apps" / "diva_guard" / "diva_guard" / "hooks.py").read_text("utf-8")
    reports_hooks = (ROOT / "apps" / "custom_reports" / "custom_reports" / "hooks.py").read_text(
        "utf-8"
    )
    home = (ROOT / "apps" / "diva_guard" / "diva_guard" / "home.py").read_text("utf-8")

    for source in (guard_hooks, reports_hooks, home):
        assert "/desk/custom-reports/" not in source
        assert '"/app/diva-' not in source
    assert '"route": "/desk/diva-guard"' in guard_hooks
    assert '"route": "/desk/diva-store"' in reports_hooks
