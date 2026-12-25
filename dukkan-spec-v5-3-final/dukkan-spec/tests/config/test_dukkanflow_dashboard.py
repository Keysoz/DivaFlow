"""Dukkan Overview contracts (DEC-139).

The dashboard is one Custom Block fed by two read-only endpoints. These tests
pin the rules that matter and that a text review can check without a bench:
the server owns dates, permissions and money; the browser only formats Decimal
strings; the alert banner counts categories; analytics stays below actions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ANALYTICS = ROOT / "apps/custom_reports/custom_reports/analytics.py"
LOW_STOCK_DATA = ROOT / "apps/custom_reports/custom_reports/low_stock_data.py"
FLOW_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_flow.js"
FLOW_CSS = ROOT / "apps/dukkan_desk/dukkan_desk/public/css/dukkan_flow.css"
DESK_YAML = ROOT / "infra/erpnext-config/desk.yaml"


def _analytics() -> str:
    return ANALYTICS.read_text(encoding="utf-8")


def _flow() -> str:
    return FLOW_JS.read_text(encoding="utf-8")


def _desk() -> dict[str, Any]:
    return yaml.safe_load(DESK_YAML.read_text(encoding="utf-8"))


def test_overview_resolves_the_preset_on_the_server() -> None:
    source = _analytics()
    assert "def get_overview(" in source
    start = source.index("def get_overview(")
    signature = source[start : source.index(") -> dict", start)]
    for argument in ("preset: str", "start: str | None", "end: str | None", "company: str | None"):
        assert argument in signature, argument
    # The browser sends a preset or two dates; the rule resolves them.
    assert "resolve_range(" in source
    assert "business_date(" in source
    # A custom range keeps the rules-engine one-year limit.
    assert "frappe.throw(str(error), frappe.ValidationError)" in source


def test_every_metric_is_permission_gated() -> None:
    source = _analytics()
    for doctype in ("Sales Invoice", "Purchase Invoice", "Bin", "Item", "Payment Entry"):
        assert f'frappe.has_permission("{doctype}", "read")' in source, doctype
    # A missing permission yields None (hidden), never a zero that looks real.
    assert 'if can["sales"]' in source
    assert 'if can["inventory"]' in source
    for kpi in ("sales_today", "sales_range", "stock_value", "active_customers", "receivables"):
        assert f'"{kpi}"' in source, kpi
    for alert in ("unbilled_receipts", "low_stock", "overdue_invoices", "pending_approvals"):
        assert f'"{alert}"' in source, alert


def test_money_leaves_the_server_as_decimal_strings() -> None:
    source = _analytics()
    # No float() anywhere in the money path; every serialised amount is 2dp.
    assert "float(" not in source
    assert "Decimal(str(value if value is not None else 0))" in source
    assert 'f"{_decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP):.2f}"' in source
    assert 'f"{value:.2f}"' in source
    # The five KPIs use the one helper, so a card cannot invent a format.
    assert "def _kpi(" in source
    assert 'kind == "money"' in source


def test_low_stock_is_scoped_by_warehouse_for_both_surfaces() -> None:
    loader = LOW_STOCK_DATA.read_text(encoding="utf-8")
    assert "select_warehouses(" in loader
    assert "SELLABLE_PREFIXES" in loader
    # The banner count uses the same loader as the report.
    source = _analytics()
    assert "from custom_reports.low_stock_data import" in source
    assert "SELLABLE_PREFIXES" in source
    assert "def _low_stock()" in source
    assert "load_rows(warehouses)" in source
    # An empty prefix match is a visible configuration warning, not a zero:
    # the site cannot answer "is stock low?" without a store warehouse.
    assert "low-stock alerts cannot run" in source
    # DEC-141: the store warehouse on this site is a sellable prefix.
    assert '"Stores - DSC"' in loader
    assert '"warnings": warnings' in source
    # No company filter in the loader: stock is a warehouse fact.
    assert '"company"' not in loader
    assert 'filters={"warehouse": ["in", selected]}' in loader
    report = (
        ROOT
        / "apps/custom_reports/custom_reports/custom_reports"
        / "report/dukkan_low_stock/dukkan_low_stock.py"
    ).read_text(encoding="utf-8")
    assert "pick a warehouse or configure the store warehouses" in report
    assert "SELLABLE_PREFIXES" in report


def test_chart_filters_are_merged_with_the_chart_definition() -> None:
    """DEC-139: `dashboard_chart.get` replaces `filters_json` when filters are
    passed, so the endpoint must send the stored conditions back with the
    date range. Replacing them pulled supplier payments into Payment Modes."""
    source = _analytics()
    assert 'chart_doc = frappe.get_doc("Dashboard Chart", chart_name)' in source
    assert "stored = frappe.parse_json(chart_doc.filters_json) or []" in source
    assert "filters.extend(" in source
    # The stored filters are copied, not mutated in place.
    assert "filters = [list(row) for row in stored" in source


def test_empty_dashboard_chart_data_renders_an_empty_panel() -> None:
    """ERPNext group-by charts return None for an empty range; get_chart must
    normalize it and _panel must tolerate falsy data instead of crashing the
    whole chart request with AttributeError on None.get."""
    source = _analytics()
    assert 'data = {"labels": [], "datasets": []}' in source
    assert "if not data:" in source
    panel = source[source.index("def _panel(") :]
    panel = panel[: panel.index("def _ageing_panel(")]
    assert "data = data or {}" in panel
    get_chart = source[source.index("def get_chart(") :]
    get_chart = get_chart[: get_chart.index("def _panel(")]
    assert get_chart.index("if not data:") < get_chart.index("return _panel(kind, data)")


def test_chart_endpoint_is_a_whitelist() -> None:
    source = _analytics()
    assert "CHART_KEYS" in source
    assert "if key not in CHART_KEYS:" in source
    assert 'frappe.throw(_("Unknown chart {0}.")' in source
    # Each panel is gated on its own document type.
    assert '("Dukkan Sales Trend", "Sales Invoice", "bar")' in source
    assert '("Dukkan Payments by Mode", "Payment Entry", "donut")' in source
    assert '("Dukkan Top Suppliers", "Purchase Invoice", "list")' in source
    # The ageing panel reuses the Accounts Receivable report, the canonical
    # GL source, and degrades to an empty panel without permission.
    assert '"Accounts Receivable"' in source
    assert '"permitted": False' in source
    assert '"credits": "0.00"' in source


def test_ageing_uses_the_reports_own_columns_not_translated_labels() -> None:
    source = _analytics()
    # Buckets are summed by position (`range0` … `range5`), so an Arabic
    # "121-فوق" label can never drop the last bucket.
    assert 'field = f"range{index}"' in source
    assert "for index in range(len(labels))" in source
    # Credits (unallocated advances) are not receivables: they are reported
    # separately so the panel total matches the Receivables KPI.
    assert "credits += -value" in source
    assert '"credits": f"{credits:.2f}"' in source
    # The translated labels are display-only.
    assert "AGEING_LABELS" not in source
    assert "Customer credits not included" in _flow()


def test_the_browser_only_formats_money() -> None:
    source = _flow()
    # Decimal strings are grouped character by character, never parsed.
    assert "function money(value)" in source
    assert "parseFloat" not in source
    assert "Number(value)" not in source.split("function share(")[0]
    # Number() appears only for geometry ratios, after the money formatter.
    geometry = source[source.index("function share(") :]
    assert "Number(" in geometry
    # DEC-140: compact KPI display is string maths only, exact value in title.
    compact = source[source.index("function compact_money") : source.index("function share(")]
    assert "Number(" not in compact
    assert "parseFloat" not in compact
    assert 'title="' in source and "kpi_display(kpi)" in source
    assert 't("K")' in source and 't("M")' in source and 't("B")' in source
    # No client-side money totals: the server sends `total` per panel.
    assert "reduce((total" not in source
    assert "data.total" in source or "parts.total" in source
    # No client-side database access at all.
    assert "frappe.client.get_list" not in source
    assert "frappe.db." not in source
    assert "frappe.desk.query_report.run" not in source


def test_alerts_count_categories_not_records() -> None:
    source = _flow()
    # Heading is the number of categories with an issue, matching the
    # reference ("2 items require attention" for receipts + low stock).
    assert 't("1 item requires attention:")' in source
    assert 't("{0} items require attention:", [items.length])' in source
    # DEC-140: exactly one bar; warnings merge into it, no second strip.
    assert "function render_alerts(alerts, warnings)" in source
    assert "df-alert-warning" in source
    assert "render_warnings" not in source
    assert "data-config" not in source
    assert source.count('<div class="df-alerts" data-alerts') == 1
    # Each category is a chip with its own count and a real destination.
    assert 'class="df-alert-chip"' in source
    assert "/desk/purchase-receipt?status=" in source
    assert "/desk/query-report/Dukkan%20Low%20Stock" in source
    assert "/desk/sales-invoice?status=Overdue" in source
    assert "/desk/dukkan-override-approval?status=Pending" in source
    # Categories the caller cannot see are None and never rendered.
    assert "if (alerts.unbilled_receipts)" in source
    assert "if (alerts.low_stock)" in source


def test_layout_order_is_structural() -> None:
    source = _flow()
    # Band order: header, KPIs, alerts, actions, analytics (DEC-140: the
    # nav strip moved to the ERPNext sidebar). The shell is a list, so index
    # order is the rendered order at every breakpoint.
    assert "df-nav" not in source
    assert "render_nav" not in source
    # DEC-141: dashboard shell ends at the tile sections; the analytics
    # section lives in the analytics-mode shell below it in the file.
    order = ["df-head", "df-kpis", "df-alerts", "df-actions", "data-tile-sections"]
    positions = [source.index(marker) for marker in order]
    assert positions == sorted(positions), positions
    # The reference's four Quick Actions and six panels.
    for action in ("New Purchase", "Receive Goods", "New Sales Invoice", "Open POS"):
        assert action in source, action
    for panel in (
        "Sales Trend",
        "Sales by Item Group",
        "Payment Modes",
        "Top Customers",
        "Top Suppliers",
        "Receivables Ageing",
    ):
        assert panel in source, panel


def test_css_uses_espresso_tokens_and_logical_properties() -> None:
    css = FLOW_CSS.read_text(encoding="utf-8")
    # Espresso tokens only: no second palette, no gold/navy literals.
    assert "--surface-base" in css
    assert "--ink-gray-9" in css
    assert "--outline-gray-1" in css
    assert "--elevation-sm" in css
    assert "--dukkan-" not in css
    # Charts do not mirror with the interface.
    assert 'dir="ltr"' in _flow()
    # Physical left/right properties would mirror wrongly in Arabic.
    for prop in ("margin-left", "margin-right", "padding-left", "padding-right"):
        assert prop not in css, prop
    assert "text-align: left" not in css
    assert "text-align: right" not in css
    # Responsive breakpoints keep actions before analytics and one column on
    # phones; dark mode comes free from the tokens.
    for width in ("1280px", "1100px", "860px", "720px", "520px"):
        assert f"max-width: {width}" in css, width
    assert "prefers-reduced-motion" in css


def test_the_block_is_declared_once_and_applied_as_data() -> None:
    config = _desk()
    blocks = config["custom_html_blocks"]
    assert [row["name"] for row in blocks] == ["Dukkan Dashboard", "Dukkan Analytics"]
    entry = blocks[0]
    assert entry["private"] == 0
    assert entry["roles"] == []
    store = next(w for w in config["workspaces"] if w["name"] == "Dukkan")
    block = next(b for b in store["content"] if b["type"] == "custom_block")
    child = next(row for row in store["custom_blocks"] if row["custom_block_name"] == entry["name"])
    # The widget matches the child row by label and the content by name.
    assert child["label"] == entry["name"]
    assert block["custom_block_name"] == entry["name"]
    # Legacy bands are cleared so a re-apply deletes the stored rows.
    for field in ("shortcuts", "charts", "number_cards", "links"):
        assert store[field] == [], field


def test_dashboard_tile_sections_and_analytics_page() -> None:
    source = _flow()
    # DEC-141: icon sections with the daily destinations, gated by can[].
    for label in (
        "New Sales Invoice",
        "Sales Invoices",
        "New Customer",
        "Customers",
        "New Purchase Invoice",
        "Purchase Invoices",
        "New Purchase Receipt",
        "Purchase Receipts",
        "New Supplier",
        "Suppliers",
        "New Item",
        "Items",
        "Import Items",
        "New Stock Reconciliation",
        "Stock Reconciliation",
        "Inventory Operations / عمليات المخزون",
        "Product Info",
        "New Payment Entry",
        "New Journal Entry",
        "Party Statement",
    ):
        assert label in source, label
    assert "/product_info" in source
    assert "/desk/dukkan-item-import" in source
    # DEC-155: Share Invoices renders a real glyph (the tile referenced
    # "share" before the ICONS entry existed), and Product Info sits in
    # the Sales section, not Inventory.
    assert 'icon: "share"' in source
    assert "\t\tshare:" in source
    sales_at = source.index('key: "sales"')
    product_info_at = source.index('t("Product Info")')
    purchasing_at = source.index('key: "purchasing"')
    assert sales_at < product_info_at < purchasing_at
    assert "render_tiles(overview.can)" in source
    # Skeleton must tolerate the dashboard shell (no panel grid there).
    assert "if (!grid) return;" in source
    css = FLOW_CSS.read_text(encoding="utf-8")
    assert ".df-mode-analytics .df-panel-grid" in css
    assert "ANALYTICS_MODE" in source
    # The analytics workspace mounts the analytics-mode block.
    config = _desk()
    analytics = next(w for w in config["workspaces"] if w["name"] == "Dukkan Analytics")
    assert analytics["content"][0]["custom_block_name"] == "Dukkan Analytics"
    reports = next(w for w in config["workspaces"] if w["name"] == "Dukkan Reports")
    assert reports["is_hidden"] == 0
    assert "Dukkan Low Stock" in [r["label"] for r in reports["shortcuts"]]


def test_panels_are_equal_and_analytics_hash_scrolls() -> None:
    source = _flow()
    # DEC-140: six equal panels; no wide/full spans, sub-label under title.
    assert "wide: true" not in source
    assert "full: true" not in source
    assert "panel_class" not in source
    assert "df-panel-title-row" in source
    assert 'id="analytics"' in source
    assert "scroll_to_analytics" in source
    assert "hashchange" in source


def test_sidebar_rows_are_declared_in_desk_yaml() -> None:
    import hashlib

    config = _desk()
    sidebars = config["custom_sidebars"]
    assert len(sidebars) == 3
    by_module = {layer["module"]: layer for layer in sidebars}
    assert set(by_module) == {"Custom Reports", "Dukkan Guard", "Dukkan Desk"}
    layer = by_module["Custom Reports"]
    assert layer.get("user", "") == ""
    assert layer["label"] == "Dukkan Manager / إدارة Dukkan"
    # DEC-183: Dukkan Guard and Dukkan Desk sidebars carry two labelled sections.
    guard = by_module["Dukkan Guard"]["sidebar_items"]
    desk = by_module["Dukkan Desk"]["sidebar_items"]
    assert [row["label"] for row in guard if row["type"] == "Section Break"] == [
        "Counter controls / ضوابط الكاشير",
        "System & backup / النظام والنسخ الاحتياطي",
    ]
    assert [row["label"] for row in desk if row["type"] == "Section Break"] == [
        "Operations / العمليات",
        "Settings / الإعدادات",
    ]
    assert "Dukkan Product Rule" in [row["label"] for row in guard]
    assert "dukkan-ops" in [row.get("link_to") for row in desk]
    rows = layer["sidebar_items"]
    visible = [row for row in rows if not row.get("hidden")]
    assert [row["label"] for row in visible] == [
        "Dashboard",
        "Sales",
        "Purchasing",
        "Inventory",
        "Accounts",
        "Reports",
        "Dukkan Guard",
        "Settings",
        "Analytics",
    ]
    assert all(row.get("added") == 1 for row in visible)
    # DEC-166: Stock Ops stays on the dashboard tile only; it is removed
    # from the Desk sidebar permanently.
    assert "Stock Ops" not in [row["label"] for row in rows]
    assert "dukkan-ops" not in [row.get("link_to") for row in rows]
    flow_js = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
    ).read_text(encoding="utf-8")
    assert 'label: () => t("Inventory Operations / عمليات المخزون")' in flow_js
    assert 'href: "/desk/dukkan-ops"' in flow_js
    # DEC-141: Reports/Analytics are Workspace rows on pages in this shell.
    by_label = {row["label"]: row for row in visible}
    assert by_label["Reports"]["link_type"] == "Workspace"
    assert by_label["Reports"]["link_to"] == "Dukkan Reports"
    assert by_label["Analytics"]["link_type"] == "Workspace"
    assert by_label["Analytics"]["link_to"] == "Dukkan Analytics"
    hidden = [row for row in rows if row.get("hidden")]
    assert [row["label"] for row in hidden] == ["Reports", "Party Statement", "Dukkan Low Stock"]
    assert all(row.get("added", 0) == 0 for row in hidden)
    section = hidden[0]
    assert section["key"] == hashlib.sha1(b"Section Break|Reports").hexdigest()[:10]


def test_hero_frame_wraps_welcome_and_kpis_only() -> None:
    """DEC-146: the reference blue frame wraps header + KPIs in both shells;
    the single alerts bar stays outside, directly below the hero."""
    source = _flow()
    assert source.count('<section class="df-hero">') == 2
    hero_open = source.index('<section class="df-hero">')
    assert hero_open < source.index('<header class="df-head">')
    kpis = source.index('<section class="df-kpis"')
    alerts = source.index('<div class="df-alerts"')
    assert hero_open < kpis < alerts
    # The hero closes between the KPI grid and the alerts bar.
    assert '"</section>"' in source[kpis:alerts]
    # Analytics shell: framed header, then the panels outside the hero.
    second_hero = source.index('<section class="df-hero">', hero_open + 1)
    analytics = source.index('<section class="df-analytics"')
    assert second_hero < analytics
    assert '"</section>"' in source[source.index("</header>", second_hero) : analytics]

    css = FLOW_CSS.read_text(encoding="utf-8")
    hero_rule = css[css.index(".df-hero {") : css.index(".df-hero {") + 400]
    assert "--surface-blue-2" in hero_rule
    assert "border-radius: 16px" in hero_rule
    assert "padding: 20px" in hero_rule
