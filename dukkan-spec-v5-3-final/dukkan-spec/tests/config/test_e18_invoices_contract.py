"""E-18 wiring contracts (DEC-149): Ops Invoices screen + Message-us QR.

Pins the governed sharing list endpoint, the Desk page, and the
Telegram-channel QR on customer-facing prints (DEC-183). The QR must encode
the STORE channel (dukkan_guard Jinja telegram_channel_link / report meta),
never the party's own phone.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARE = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "share.py"
PAGE_DIR = (
    ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "dukkan_desk" / "page" / "dukkan_invoices"
)
RENDERER = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_invoices.js"
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_desk.js"
FLOW_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
STATEMENT_PY = (
    ROOT
    / "apps/custom_reports/custom_reports/custom_reports/report/party_statement/party_statement.py"
)
CUSTOMER_STATEMENT = (
    ROOT / "apps/custom_reports/custom_reports/print_format/dukkan_customer_statement.html"
)
SUPPLIER_STATEMENT = (
    ROOT / "apps/custom_reports/custom_reports/print_format/dukkan_supplier_statement.html"
)
PURCHASE_FORMATS = [
    ROOT / "infra/erpnext-config/print_formats/dukkan_purchase_invoice_a4.html",
    ROOT / "infra/erpnext-config/print_formats/dukkan_purchase_receipt_a4.html",
]


def test_shareable_documents_endpoint_is_permission_scoped() -> None:
    source = SHARE.read_text(encoding="utf-8")
    assert "def list_shareable_documents(" in source
    listing = source[source.index("def list_shareable_documents") :]
    assert 'frappe.has_permission(doctype, "read")' in listing
    assert '"docstatus": 1' in listing
    assert "invoice_share" in source


def test_invoices_page_wiring() -> None:
    assert (PAGE_DIR / "dukkan_invoices.json").exists()
    stub = (PAGE_DIR / "dukkan_invoices.js").read_text(encoding="utf-8")
    assert 'frappe.pages["dukkan-invoices"].on_page_load' in stub
    renderer = RENDERER.read_text(encoding="utf-8")
    assert "list_shareable_documents" in renderer
    assert "dukkan_guard.share.invoice_share" in renderer
    assert "download_pdf" in renderer and "/printview?" in renderer
    assert '"dukkan-invoices"' in DESK_JS.read_text(encoding="utf-8")
    assert "/desk/dukkan-invoices" in FLOW_JS.read_text(encoding="utf-8")
    # DEC-175 fix: each row must carry the sixth <td> for the Share column,
    # matching the 6-column header, so the action buttons land in their own
    # cell instead of the Outstanding column.
    assert "</td><td></td></tr>" in renderer


def test_statement_meta_carries_the_store_telegram_channel() -> None:
    source = STATEMENT_PY.read_text(encoding="utf-8")
    assert "def _store_telegram_channel_username" in source
    assert "from dukkan_guard.jinja_methods import store_telegram_channel_username" in source
    assert '"telegram_channel_username": _store_telegram_channel_username()' in source
    assert "whatsapp" not in source.lower()


def test_supplier_statement_qr_uses_the_store_channel_not_the_party_phone() -> None:
    supplier = SUPPLIER_STATEMENT.read_text(encoding="utf-8")
    # Regression pin: the QR targets the store Telegram channel supplied in
    # report meta, never the party's own phone (DEC-183).
    assert "meta.telegram_channel_username" in supplier
    helper = supplier.split("function telegram_channel_link")[1].split("}")[0]
    assert "meta.party_phone" not in helper
    assert "https://t.me/" in helper
    # Deliberate exclusions stay excluded (pinned in test_message_us_qr.py):
    # purchase documents are internal and the customer statement has no QR card.
    customer = CUSTOMER_STATEMENT.read_text(encoding="utf-8")
    assert "qr-card" not in customer
    for path in PURCHASE_FORMATS:
        text = path.read_text(encoding="utf-8")
        assert "telegram_channel_link" not in text, path
        assert "whatsapp_link" not in text, path
