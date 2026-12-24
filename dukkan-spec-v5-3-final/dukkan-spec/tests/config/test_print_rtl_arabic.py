"""Every Dukkan print format is RTL and Arabic-primary (DEC-129).

The templates must force the direction on their own root instead of relying
on the desk language or the PDF ``_lang`` parameter, because a store can
print from an English desk. Dynamic document terms go through ``__()`` /
``_()`` and the config's Translation records override ERPNext core's poor
Arabic business terms (for example "Payment Entry").
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PRINT_FORMAT_DIR = ROOT / "infra" / "erpnext-config" / "print_formats"
REPORT_FORMAT_DIR = ROOT / "apps" / "custom_reports" / "custom_reports" / "print_format"
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"

INFRA_TEMPLATES = sorted(PRINT_FORMAT_DIR.glob("*.html"))
STATEMENT_TEMPLATES = (
    "dukkan_customer_statement.html",
    "dukkan_supplier_statement.html",
)


def test_infra_print_formats_are_rtl_arabic_fragments() -> None:
    """Jinja invoice/receipt formats wrap their own RTL Arabic root.

    Frappe already renders a full printview document, so the saved print
    format is a fragment. A nested document tag would fight the printview
    shell and let its ``_lang``/direction win.
    """
    assert INFRA_TEMPLATES, "no infra print formats found"
    for path in INFRA_TEMPLATES:
        html = path.read_text(encoding="utf-8")
        assert '<div class="dukkan-print" dir="rtl" lang="ar">' in html, path.name
        assert "direction: rtl" in html, path.name
        lowered = html.lower()
        assert "<!doctype" not in lowered, path.name
        assert "<html" not in lowered, path.name
        assert "<body" not in lowered, path.name


def test_infra_formats_translate_dynamic_document_terms() -> None:
    """Status, UOM, party type, payment mode and doctype names are Arabic."""
    translations = {
        "dukkan_sales_invoice_a4.html": (
            "_(doc.status)",
            "_(item.uom)",
            "_(payment.mode_of_payment)",
        ),
        "dukkan_purchase_invoice_a4.html": ("_(doc.status)", "_(item.uom)"),
        "dukkan_purchase_receipt_a4.html": ("_(doc.status)", "_(item.uom)"),
        "dukkan_payment_receipt.html": ("_(doc.mode_of_payment)",),
        "dukkan_journal_entry_a4.html": ("_(doc.voucher_type)",),
        "dukkan_receipt_80mm.html": ("_(item.uom)", "_(payment.mode_of_payment)"),
    }
    for filename, markers in translations.items():
        html = (PRINT_FORMAT_DIR / filename).read_text(encoding="utf-8")
        for marker in markers:
            assert marker in html, (filename, marker)


def test_customer_and_supplier_statements_force_rtl() -> None:
    for filename in STATEMENT_TEMPLATES:
        html = (REPORT_FORMAT_DIR / filename).read_text(encoding="utf-8")
        assert '<div class="statement" dir="rtl" lang="ar">' in html, filename
        assert ".statement {\n    width: 100%;\n    direction: rtl;\n}" in html, filename
        # Document types on each ledger line are translated, not raw English.
        assert "voucher_type: __(" in html, filename
        assert 'voucher_type: "Payment Entry"' not in html, filename


def test_party_statement_print_is_rtl_and_translates_payment_methods() -> None:
    html = (REPORT_FORMAT_DIR / "party_statement_print.html").read_text(encoding="utf-8")
    assert '<div class="dukkan-ps" dir="rtl" lang="ar">' in html
    assert ".dukkan-ps {\n\t\tdirection: rtl;" in html
    assert "esc(__(row.method))" in html


def test_generic_report_print_is_rtl() -> None:
    html = (REPORT_FORMAT_DIR / "dukkan_report.html").read_text(encoding="utf-8")
    assert '<div class="dukkan-report" dir="rtl" lang="ar">' in html
    assert ".dukkan-report {\n\t\tdirection: rtl;" in html


def _translation_records() -> list[dict]:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return [
        record for record in config.get("records", []) if record.get("doctype") == "Translation"
    ]


def test_every_translation_source_is_unique() -> None:
    """Duplicate source texts make apply.py order-dependent."""
    records = _translation_records()
    duplicates = [
        text
        for text, count in Counter(r["match"]["source_text"] for r in records).items()
        if count > 1
    ]
    assert duplicates == []


def test_print_terms_have_arabic_translations() -> None:
    records = _translation_records()
    translated = {
        record["match"]["source_text"]: record["set"]["translated_text"]
        for record in records
        # DEC-183 delete:true records carry no "set" payload.
        if "set" in record
    }
    # Core ERPNext already ships some Arabic, but its business wording is
    # poor ("Payment Entry" -> تدوينات المدفوعات). The config wins.
    for source in ("Payment Entry", "Sales Invoice", "Purchase Invoice", "Journal Entry"):
        assert source in translated, source
        assert any("\u0600" <= char <= "\u06ff" for char in translated[source]), source

    expected = {
        "Opening": "افتتاحي",
        "Invoice": "فاتورة",
        "Credit/Debit Note": "إشعار دائن/مدين",
        "Advance": "دفعة مقدمة",
        "Refund": "مرتجع",
        "Document": "المستند",
        "Outstanding": "المتبقي",
        "Sales": "المبيعات",
        "Purchases": "المشتريات",
        "Paid In": "المدفوع الوارد",
        "Paid Out": "المدفوع الصادر",
        "Advance / Unallocated": "دفعة مقدمة / غير مخصصة",
        "Allocated": "المخصص",
        "Unallocated": "غير المخصص",
        "Unallocated Amount": "المبلغ غير المخصص",
        "Overdue": "متأخرة",
        "Unpaid": "غير مدفوعة",
        "Partly Paid": "مدفوعة جزئياً",
        "Credit Note Issued": "صدر إشعار دائن",
        "Debit Note Issued": "صدر إشعار مدين",
        "Reconciled": "تمت المطابقة",
        "Account Statement": "كشف حساب",
        "Credit Notes": "إشعارات دائنة",
        "Debit Notes": "إشعارات مدينة",
        "of which paid at counter": "منها المدفوع في الكاشير",
        "of which unallocated": "منها غير المخصص",
        "Printed": "طُبع",
        "Reviewed by": "راجعه",
        "rows": "صفوف",
        "No data for the selected filters.": "لا توجد بيانات للفلاتر المحددة.",
        "Page {0}": "صفحة {0}",
        "Page {0} of {1}": "صفحة {0} من {1}",
        "Totals in {0}.": "الإجماليات بعملة {0}.",
        "Party Type must be Customer or Supplier": "يجب أن يكون نوع الطرف عميلاً أو مورداً",
        "From Date cannot be after To Date": "لا يمكن أن يكون تاريخ البداية بعد تاريخ النهاية",
        "You do not have permission to read {0}": "ليس لديك صلاحية قراءة {0}",
        "No transactions found for this party in the selected period.": (
            "لا توجد حركات لهذا الطرف في الفترة المحددة."
        ),
    }
    for source, target in expected.items():
        assert translated.get(source) == target, source
