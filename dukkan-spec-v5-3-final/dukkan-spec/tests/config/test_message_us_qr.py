"""The customer-facing prints carry the store "Message us" QR (ENH-C-09, DEC-97).

The QR encodes the store WhatsApp number from Dukkan Guard Settings through
``whatsapp_link()``; a customer scans it and starts a chat with the shop. Only
documents a customer receives carry it - never an internal purchase document.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRINT_DIR = ROOT / "infra" / "erpnext-config" / "print_formats"

CUSTOMER_FACING = [
    "dukkan_sales_invoice_a4.html",
    "dukkan_receipt_80mm.html",
    "dukkan_payment_receipt.html",
]
# DEC-91 (amended): the statement formats live in custom_reports as Report
# print formats; their WhatsApp card keeps the owner's CONTACT US caption.
STATEMENT_FORMATS = [
    "dukkan_customer_statement.html",
    "dukkan_supplier_statement.html",
]
STATEMENT_DIR = ROOT / "apps" / "custom_reports" / "custom_reports" / "print_format"
INTERNAL = [
    "dukkan_purchase_invoice_a4.html",
    "dukkan_purchase_receipt_a4.html",
    "dukkan_journal_entry_a4.html",
]


def test_customer_prints_show_the_message_us_qr() -> None:
    for name in CUSTOMER_FACING:
        html = (PRINT_DIR / name).read_text(encoding="utf-8")
        assert "whatsapp_link()" in html, name
        assert "qr_svg(wa_link)" in html, name
        assert "راسلنا" in html and "Message us" in html, name


def test_statement_prints_keep_the_whatsapp_card() -> None:
    # The supplier design keeps the owner's CONTACT US WhatsApp card.
    html = (STATEMENT_DIR / "dukkan_supplier_statement.html").read_text(encoding="utf-8")
    assert "whatsapp_link()" in html
    assert "qr_svg(wa_link)" in html
    assert "CONTACT US" in html
    # The GL-ledger customer design has no QR card.
    customer = (STATEMENT_DIR / "dukkan_customer_statement.html").read_text(encoding="utf-8")
    assert "qr-card" not in customer
    assert "TOTAL DEBIT" in customer


def test_internal_prints_do_not_carry_the_message_us_qr() -> None:
    for name in INTERNAL:
        html = (PRINT_DIR / name).read_text(encoding="utf-8")
        assert "whatsapp_link" not in html, name
        assert "Message us" not in html, name


def test_store_number_is_configurable_data_not_code() -> None:
    settings = (
        ROOT
        / "apps"
        / "dukkan_guard"
        / "dukkan_guard"
        / "dukkan_guard"
        / "doctype"
        / "dukkan_guard_settings"
        / "dukkan_guard_settings.json"
    )
    doctype = json.loads(settings.read_text(encoding="utf-8"))
    fields = {field["fieldname"] for field in doctype["fields"]}
    assert "whatsapp_number" in fields
    assert "whatsapp_number" in doctype["field_order"]

    seed = (ROOT / "scripts" / "seed_dukkan_guard.py").read_text(encoding="utf-8")
    assert '"whatsapp_number"' in seed

    helper = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "jinja_methods.py").read_text(
        encoding="utf-8"
    )
    assert "def whatsapp_link" in helper
    assert "Dukkan Guard Settings" in helper
    # One normalization rule for the share links and the QR.
    assert "from dukkan_guard.share import _normalize_phone" in helper
