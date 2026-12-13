"""DivaFlow workspace redesign contracts (DEC-138).

One combined main workspace titled DivaFlow (record name and short route
unchanged), Diva Reports retired once its links move, a low-stock Script
Report reusing the pure rule, and JS decorations (greeting, alerts
banner, quick-action tiles) that only ever render real data.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DESK_YAML = ROOT / "infra" / "erpnext-config" / "desk.yaml"
DESK_JS = ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_desk.js"
REPORT_DIR = ROOT / "apps/custom_reports/custom_reports/custom_reports/report/diva_low_stock"


def _desk() -> dict:
    return yaml.safe_load(DESK_YAML.read_text(encoding="utf-8"))


def test_main_workspace_is_titled_divaflow_on_the_same_route() -> None:
    config = _desk()
    store = next(w for w in config["workspaces"] if w["name"] == "Diva Store")
    assert store["title"] == "DivaFlow"
    # Route/docname unchanged: DEC-122 short form /desk/diva-store intact.
    assert store["name"] == "Diva Store"
    reports = next(w for w in config["workspaces"] if w["name"] == "Diva Reports")
    assert reports["is_hidden"] == 1


def test_reference_charts_are_bars_and_placed() -> None:
    config = _desk()
    by_name = {c["name"]: c for c in config["dashboard_charts"]}
    for name in ("Diva Sales Trend", "Diva Top Customers", "Diva Top Suppliers"):
        assert by_name[name]["type"] == "Bar", name
    store = next(w for w in config["workspaces"] if w["name"] == "Diva Store")
    placed = [c["chart_name"] for c in store["charts"]]
    for expected in (
        "Diva Sales Trend",
        "Diva Sales by Item Group",
        "Diva Payments by Mode",
        "Diva Receivables Ageing",
        "Diva Stock Value by Warehouse",
        "Diva Sales by Warehouse",
    ):
        assert expected in placed, expected


def test_low_stock_report_reuses_the_pure_rule() -> None:
    for filename in (
        "__init__.py",
        "diva_low_stock.json",
        "diva_low_stock.py",
        "diva_low_stock.js",
    ):
        assert (REPORT_DIR / filename).exists(), filename
    source = (REPORT_DIR / "diva_low_stock.py").read_text(encoding="utf-8")
    assert "from rules_engine.low_stock import StockRow, build_low_stock_report" in source
    assert (
        '"Main Inventory", "Shop"' in source
        or "'Main Inventory', 'Shop'" in source
        or '"Main Inventory"' in source
    )
    report = yaml.safe_load((REPORT_DIR / "diva_low_stock.json").read_text(encoding="utf-8"))
    assert report["report_name"] == "Diva Low Stock"
    assert report["report_type"] == "Script Report"


def test_workspace_decorations_render_real_data_only() -> None:
    source = DESK_JS.read_text(encoding="utf-8")
    for marker in (
        "function decorate_workspace_greeting()",
        "function mark_quick_action_band()",
        "async function load_workspace_alerts()",
        "frappe.desk.query_report.run",
        'report_name: "Diva Low Stock"',
        'per_billed: ["<", 100]',
        "diva-alerts-banner",
    ):
        assert marker in source, marker
    # No banner when every count is zero (all-clear renders nothing).
    assert "if (!items.length) return;" in source
