"""The customer-facing prints carry the store Telegram channel QR (DEC-183).

The QR encodes the store Telegram channel link from Dukkan Guard Settings
through ``telegram_channel_link()``: the owner enters only the channel
username, the app builds ``https://t.me/<username>``, and a blank username
prints no QR card. Only documents a customer receives carry it - never an
internal purchase document. The WhatsApp share buttons stay separate.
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
# The statement formats live in custom_reports as Report print formats; the
# supplier statement keeps the Telegram channel QR card.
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


def test_customer_prints_show_the_telegram_channel_qr() -> None:
    for name in CUSTOMER_FACING:
        html = (PRINT_DIR / name).read_text(encoding="utf-8")
        assert "telegram_channel_link()" in html, name
        assert "qr_svg(telegram_url)" in html, name
        assert "قناتنا على تيليجرام" in html and "Telegram Channel" in html, name
        assert "whatsapp_link" not in html, name
        # A blank username yields an empty link and the QR card is skipped.
        assert "{% if telegram_url %}" in html, name


def test_supplier_statement_keeps_the_telegram_card_and_customer_has_none() -> None:
    html = (STATEMENT_DIR / "dukkan_supplier_statement.html").read_text(encoding="utf-8")
    assert "function telegram_channel_link()" in html
    assert "https://t.me/" in html
    assert "meta.telegram_channel_username" in html
    assert "qr_svg(telegram_url)" in html
    assert "قناتنا على تيليجرام" in html and "Telegram Channel" in html
    assert "{% if (telegram_url) { %}" in html
    assert "whatsapp_link" not in html
    # The GL-ledger customer design has no QR card.
    customer = (STATEMENT_DIR / "dukkan_customer_statement.html").read_text(encoding="utf-8")
    assert "qr-card" not in customer
    assert "TOTAL DEBIT" in customer


def test_internal_prints_do_not_carry_the_channel_qr() -> None:
    for name in INTERNAL:
        html = (PRINT_DIR / name).read_text(encoding="utf-8")
        assert "telegram_channel_link" not in html, name
        assert "whatsapp_link" not in html, name
        assert "Telegram Channel" not in html, name


def test_store_channel_username_is_configurable_data_not_code() -> None:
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
    assert "telegram_channel_username" in fields
    assert "telegram_channel_username" in doctype["field_order"]
    assert "whatsapp_number" not in fields
    assert "whatsapp_number" not in doctype["field_order"]

    seed = (ROOT / "scripts" / "seed_dukkan_guard.py").read_text(encoding="utf-8")
    assert '"telegram_channel_username"' in seed
    assert "DUKKAN_TELEGRAM_CHANNEL_USERNAME" in seed
    assert "whatsapp_number" not in seed

    helper = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "jinja_methods.py").read_text(
        encoding="utf-8"
    )
    assert "def store_telegram_channel_username" in helper
    assert "def telegram_channel_link" in helper
    assert "Dukkan Guard Settings" in helper
    assert "https://t.me/" in helper
    assert "def whatsapp_link" not in helper
    assert "201119595715" not in helper

    settings_api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "app_settings.py").read_text(
        encoding="utf-8"
    )
    assert '"telegram_channel_username"' in settings_api
    assert 'lstrip("@")' in settings_api
    # DEC-183 review: both surfaces use the governed rules_engine validator
    # (single source of truth), never two hand-written regexes.
    assert "is_valid_telegram_username" in settings_api
    helper = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "jinja_methods.py").read_text(
        encoding="utf-8"
    )
    assert "is_valid_telegram_username" in helper
    units = (ROOT / "packages" / "rules-engine" / "src" / "rules_engine" / "units.py").read_text(
        encoding="utf-8"
    )
    assert "def is_valid_telegram_username" in units
    assert "TELEGRAM_USERNAME_RE" in units
