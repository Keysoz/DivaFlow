"""Dukkan workspace redesign contracts (DEC-138, DEC-139).

One combined main workspace titled Dukkan (record name and short route
unchanged), Dukkan Reports retired once its links move, a low-stock Script
Report scoped by warehouse, and one Custom Block that renders the whole
Overview from server-side data.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DESK_YAML = ROOT / "infra" / "erpnext-config" / "desk.yaml"
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_desk.js"
FLOW_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
REPORT_DIR = ROOT / "apps/custom_reports/custom_reports/custom_reports/report/dukkan_low_stock"
LOW_STOCK_DATA = ROOT / "apps/custom_reports/custom_reports/low_stock_data.py"


def _desk() -> dict:
    return yaml.safe_load(DESK_YAML.read_text(encoding="utf-8"))


def test_main_workspace_is_titled_dukkanflow_on_the_same_route() -> None:
    config = _desk()
    store = next(w for w in config["workspaces"] if w["name"] == "Dukkan")
    assert store["title"] == "Dukkan"
    # Route/docname unchanged: DEC-122 short form /desk/dukkan intact.
    assert store["name"] == "Dukkan"
    reports = next(w for w in config["workspaces"] if w["name"] == "Dukkan Reports")
    # DEC-141: visible again; the sidebar Reports row opens this page.
    assert reports["is_hidden"] == 0


def test_reference_charts_are_bars_and_declared() -> None:
    config = _desk()
    by_name = {c["name"]: c for c in config["dashboard_charts"]}
    for name in ("Dukkan Sales Trend", "Dukkan Top Customers", "Dukkan Top Suppliers"):
        assert by_name[name]["type"] == "Bar", name
    # DEC-139: the workspace mounts one Custom Block, so the charts are data
    # for the block endpoint rather than workspace child rows.
    for expected in (
        "Dukkan Sales Trend",
        "Dukkan Sales by Item Group",
        "Dukkan Payments by Mode",
        "Dukkan Receivables Ageing",
        "Dukkan Top Customers",
        "Dukkan Top Suppliers",
    ):
        assert expected in by_name, expected


def test_low_stock_report_reuses_the_pure_rule_and_scopes_by_warehouse() -> None:
    for filename in (
        "__init__.py",
        "dukkan_low_stock.json",
        "dukkan_low_stock.py",
        "dukkan_low_stock.js",
    ):
        assert (REPORT_DIR / filename).exists(), filename
    source = (REPORT_DIR / "dukkan_low_stock.py").read_text(encoding="utf-8")
    # DEC-139: the report and the Overview banner share one loader, so the
    # banner count and the report rows can never disagree.
    assert "from custom_reports.low_stock_data import" in source
    assert "load_rows" in source and "sellable_warehouses" in source
    assert "from rules_engine.low_stock import" not in source
    loader = LOW_STOCK_DATA.read_text(encoding="utf-8")
    assert "from rules_engine.low_stock import" in loader
    assert "select_warehouses" in loader
    # Stock is scoped by warehouse: the old company filter is gone.
    assert 'filters.get("warehouse")' in source
    assert 'filters.get("company")' not in source
    assert "SELLABLE_PREFIXES" in loader
    report = yaml.safe_load((REPORT_DIR / "dukkan_low_stock.json").read_text(encoding="utf-8"))
    assert report["report_name"] == "Dukkan Low Stock"
    assert report["report_type"] == "Script Report"
    filters_js = (REPORT_DIR / "dukkan_low_stock.js").read_text(encoding="utf-8")
    assert 'fieldname: "warehouse"' in filters_js
    assert 'fieldname: "company"' not in filters_js


def test_the_dashboard_is_one_custom_block_with_warehouse_aware_alerts() -> None:
    config = _desk()
    store = next(w for w in config["workspaces"] if w["name"] == "Dukkan")
    block = next(b for b in store["content"] if b["type"] == "custom_block")
    assert block["custom_block_name"] == "Dukkan Dashboard"
    assert block["col"] == 12
    # The legacy bands are gone from both the page and its child rows.
    legacy_types = {"shortcut", "chart", "number_card", "header"}
    assert not [b for b in store["content"] if b["type"] in legacy_types]
    for child in ("shortcuts", "charts", "number_cards", "links"):
        assert store.get(child) == [], child
    assert store["custom_blocks"] == [
        {"label": "Dukkan Dashboard", "custom_block_name": "Dukkan Dashboard"}
    ]
    # The block document itself is declared once, with reviewable files.
    blocks = {row["name"]: row for row in config["custom_html_blocks"]}
    assert "Dukkan Dashboard" in blocks
    entry = blocks["Dukkan Dashboard"]
    for key in ("html_file", "script_file", "style_file"):
        assert entry[key], key
        assert (DESK_YAML.parent / entry[key]).resolve().exists(), entry[key]
    assert not entry.get("private")
    # The renderer never computes a business rule client-side: it calls the
    # two server endpoints and formats Decimal strings.
    source = FLOW_JS.read_text(encoding="utf-8")
    assert 'METHOD = "custom_reports.analytics."' in source
    assert '"get_overview"' in source and '"get_chart"' in source
    assert "frappe.desk.query_report.run" not in source
    assert "frappe.client.get_list" not in source
    assert "load_workspace_alerts" not in DESK_JS.read_text(encoding="utf-8")
