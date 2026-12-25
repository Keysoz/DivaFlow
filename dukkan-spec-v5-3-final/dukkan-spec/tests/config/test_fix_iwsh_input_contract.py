"""Contracts for the Item-wise Sales History crash fix and input contrast (DEC-154).

The ERPNext history reports crash when the mandatory company filter
arrives empty; the fix defaults it in a governed Report override (no
core edits) and mirrors the company user-default at provisioning.
Input fields must use the control token, not the panel token.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "hooks.py"
OVERRIDE = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "report_override.py"
SETUP = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "setup.py"
CSS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_desk.css"


def test_report_override_defaults_the_company_filter() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    assert "override_doctype_class = {" in hooks
    assert '"Report": "dukkan_guard.report_override.DukkanReport"' in hooks
    source = OVERRIDE.read_text(encoding="utf-8")
    assert "class DukkanReport(Report)" in source
    assert '"Item-wise Sales History"' in source
    assert '"Item-wise Purchase History"' in source
    assert "frappe.defaults.get_global_default(" in source
    assert '"Global Defaults", "default_company"' in source
    assert "super().execute_script_report(filters)" in source


def test_setup_mirrors_the_company_user_default() -> None:
    source = SETUP.read_text(encoding="utf-8")
    # ensure_site_defaults (bare sites) + apply_configuration (wizard sites).
    assert source.count('set_global_default("company"') >= 2


def test_form_controls_use_the_control_background() -> None:
    css = CSS.read_text(encoding="utf-8")
    block = re.search(r"^\.form-control \{([^}]*)\}", css, re.M)
    assert block, ".form-control rule missing"
    assert "background-color: var(--dukkan-control)" in block.group(1)
    assert "background-color: var(--dukkan-panel)" not in block.group(1)
