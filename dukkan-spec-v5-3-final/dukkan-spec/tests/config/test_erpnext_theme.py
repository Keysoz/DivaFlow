"""ERPNext-embedded surfaces follow the ERPNext theme (DEC-92 amended).

Every web page and print template Dukkan ships inside ERPNext uses the Frappe
16 light palette: gray-900 primary (#171717), ink text, gray-700 muted,
gray-100/200/300 surfaces and borders, blue-600 (#077ddf) accents, and the
ERPNext green/red/yellow scales. Standalone apps (Ops PWA, Mini App,
Control Room, vendor console) keep the DEC-92 Dukkan brand palette and are not
covered here.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

WWW_PAGES = [
    ROOT / "apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html",
    ROOT / "apps/dukkan_guard/dukkan_guard/www/dukkan-license.html",
    ROOT / "apps/dukkan_desk/dukkan_desk/www/product_info.html",
]
PRINT_FORMATS = [
    ROOT / "infra/erpnext-config/print_formats/dukkan_journal_entry_a4.html",
    ROOT / "infra/erpnext-config/print_formats/dukkan_payment_receipt.html",
    ROOT / "infra/erpnext-config/print_formats/dukkan_purchase_invoice_a4.html",
    ROOT / "infra/erpnext-config/print_formats/dukkan_purchase_receipt_a4.html",
    ROOT / "infra/erpnext-config/print_formats/dukkan_sales_invoice_a4.html",
    ROOT / "apps/custom_reports/custom_reports/print_format/dukkan_report.html",
    ROOT / "apps/custom_reports/custom_reports/print_format/party_statement_print.html",
    ROOT / "apps/custom_reports/custom_reports/print_format/dukkan_customer_statement.html",
    ROOT / "apps/custom_reports/custom_reports/print_format/dukkan_supplier_statement.html",
]
DESK_YAML = ROOT / "infra/erpnext-config/desk.yaml"
CONFIG_YAML = ROOT / "infra/erpnext-config/config.yaml"

# Mantle/Dukkan-brand hexes replaced by the ERPNext palette (DEC-92 amendment).
FORBIDDEN = [
    "#0f4c5c",
    "#16232b",
    "#1f2933",
    "#263238",
    "#14233a",
    "#0f1b2d",
    "#c9a24b",
    "#d6b25e",
    "#1f3a5f",
    "#1971c2",
    "#212529",
    "#6c757d",
    "#ced4da",
    "#64748b",
    "#6b7c86",
    "#52606d",
    "#dce4e8",
    "#d9e2e6",
    "#eaf2f4",
    "#f2f7f8",
]


def test_www_pages_use_frappe_theme_variables() -> None:
    for path in WWW_PAGES:
        html = path.read_text(encoding="utf-8")
        assert "var(--primary-color" in html, f"{path.name} does not use the ERPNext primary"
        assert "var(--text-color" in html, f"{path.name} does not use the ERPNext text color"
        for hex_color in FORBIDDEN:
            assert hex_color not in html.lower(), f"{path.name} still uses {hex_color}"


def test_product_info_uses_the_dashboard_palette() -> None:
    """DEC-143a: Product Info takes the dashboard Espresso literals.

    The standalone www page loads no Desk tokens, so it must carry the same
    rendered Desk tokens (probed live): #e6f4ff -> #f8f8f8 canvas,
    #0d8ef8 accent, #f1f8fe/#f0faf3 price tints, transparent header.
    """
    html = (ROOT / "apps/dukkan_desk/dukkan_desk/www/product_info.html").read_text(encoding="utf-8")
    literals = (
        "#e6f4ff",
        "#f8f8f8",
        "#0d8ef8",
        "#f1f8fe",
        "#f0faf3",
        "#43ac79",
        "#0a2e5c",
        "#0f233d",
        "#072716",
        "#2480cc",
    )
    for literal in literals:
        assert literal in html, literal
    for retired in ("#077ddf", "var(--gold", "var(--on-gold"):
        assert retired not in html, retired
    header = html[html.index("\theader {") : html.index("\theader .brand")]
    assert "background: var(--panel)" not in header
    assert "border-bottom" not in header


def test_print_templates_use_the_erpnext_palette() -> None:
    for path in PRINT_FORMATS:
        html = path.read_text(encoding="utf-8").lower()
        for hex_color in FORBIDDEN:
            assert hex_color not in html, f"{path.name} still uses {hex_color}"
        assert "#171717" in html, f"{path.name} has no ERPNext gray-900"


def test_desk_yaml_data_colors_use_erpnext_scales() -> None:
    source = DESK_YAML.read_text(encoding="utf-8").lower()
    for hex_color in ("#1971c2", "#2b8a3e", "#7048e8", "#e8590c", "#6741d9", "#c2255c"):
        assert hex_color not in source, f"desk.yaml still uses {hex_color}"
    assert "#077ddf" in source


def test_retired_infra_statement_copies_stay_retired() -> None:
    # The DocType copies of the Dukkan statement formats were retired when the
    # Report versions became canonical (DEC-91 amended); config-apply must
    # not resurrect them and flip the registration back.
    folder = ROOT / "infra/erpnext-config/print_formats"
    assert not (folder / "dukkan_customer_statement.html").exists()
    assert not (folder / "dukkan_supplier_statement.html").exists()
    config = CONFIG_YAML.read_text(encoding="utf-8")
    assert "print_formats/dukkan_customer_statement.html" not in config
    assert "print_formats/dukkan_supplier_statement.html" not in config
