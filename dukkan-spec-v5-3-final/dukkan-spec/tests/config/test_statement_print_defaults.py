"""Party Statement print defaults follow the party type (DEC-91 amended).

The Dukkan Customer/Supplier Statement formats were edited in the UI as Jinja
DocType print formats. Frappe report printing only serves enabled Print
Formats with print_format_for="Report" and renders their HTML as a JS
template over the report rows, so the shipped templates must consume the
execute() rows (meta merged into every row) instead of querying documents.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORMAT_DIR = ROOT / "apps" / "custom_reports" / "custom_reports" / "print_format"
REPORT_JS = (
    ROOT
    / "apps/custom_reports/custom_reports/custom_reports/report/party_statement/party_statement.js"
)
INSTALL_PY = ROOT / "apps/custom_reports/custom_reports/install.py"

TEMPLATES = {
    "Dukkan Customer Statement": "dukkan_customer_statement.html",
    "Dukkan Supplier Statement": "dukkan_supplier_statement.html",
}


def test_dukkan_statement_templates_are_js_report_templates() -> None:
    for filename in TEMPLATES.values():
        html = (FORMAT_DIR / filename).read_text(encoding="utf-8")
        # No Jinja data acquisition may remain: report JS templates receive
        # execute() rows and must not query documents themselves.
        for forbidden in (
            "{% set",
            "frappe.get_list",
            "frappe.form_dict",
            "{% endfor",
            "{% endif",
            "{% elif",
        ):
            assert forbidden not in html, f"{filename} still contains {forbidden!r}"
        # The prep block rebuilds the design variables from report rows.
        assert 'row.section === "invoice"' in html
        assert "var meta = rows.length ? rows[0] : {};" in html


def test_customer_statement_uses_the_gl_ledger_design() -> None:
    """DEC-91 (amended): the customer format is the GL-style ledger design.

    Opening/period/closing debit-credit summary cards, a chronological
    ledger with running debit/credit balances, and a final balance panel,
    all fed by the GL-reconciled report rows in base currency.
    """
    html = (FORMAT_DIR / "dukkan_customer_statement.html").read_text(encoding="utf-8")
    for marker in (
        "TOTAL DEBIT",
        "TOTAL CREDIT",
        "PERIOD TOTAL",
        "FINAL BALANCE SUMMARY",
        "row.base_total",
        "direction_code",
        "t.debit_balance",
        "opening_balance",
    ):
        assert marker in html, marker


def test_supplier_statement_uses_the_same_gl_ledger_design() -> None:
    """DEC-91 (amended): the supplier format mirrors the customer GL design.

    Same ledger layout with supplier information instead of customer
    information, GL signs inverted for the credit-normal Payable account
    (invoices credit, payments debit), and the WhatsApp card retained.
    """
    html = (FORMAT_DIR / "dukkan_supplier_statement.html").read_text(encoding="utf-8")
    for marker in (
        "SUPPLIER STATEMENT",
        "كشف حساب مورد",
        "TOTAL DEBIT",
        "PERIOD TOTAL",
        "FINAL BALANCE SUMMARY",
        "Purchase Invoice",
        "direction_code",
        "t.debit_balance",
        "qr-card",
    ):
        assert marker in html, marker
    assert "كشف حساب عميل" not in html
    assert "CUSTOMER STATEMENT" not in html


def test_combined_statement_carries_both_party_infos() -> None:
    """DEC-91 (amended): same-name parties share one document per print.

    The server merges the counterpart's meta as counterparty_* fields and
    both templates branch on row.party_side, showing the customer and
    supplier info cards together when meta.combined.
    """
    server = (
        ROOT
        / "apps/custom_reports/custom_reports/custom_reports/report/party_statement"
        / "party_statement.py"
    ).read_text(encoding="utf-8")
    assert "counterparty_meta = _party_meta(other_type, party)" in server
    assert '"counterparty_name": counterparty_meta.get("party_name") or party' in server
    for filename in TEMPLATES.values():
        html = (FORMAT_DIR / filename).read_text(encoding="utf-8")
        assert "party_side" in html, filename
        assert "counterparty_name" in html, filename
        assert "information--triple" in html, filename


def test_statement_rows_sort_by_date_then_creation() -> None:
    """DEC-91 (amended): prints follow the order of operations.

    The report rows carry each document's creation timestamp, the combined
    merge sorts by (posting_date, creation, document), and both Dukkan
    templates sort their ledger by (date, creation) so same-day documents
    print in the order they were actually created.
    """
    server = (
        ROOT
        / "apps/custom_reports/custom_reports/custom_reports/report/party_statement"
        / "party_statement.py"
    ).read_text(encoding="utf-8")
    assert '"creation": str(invoice.creation or "")' in server
    assert '"creation": str(entry.creation or "")' in server
    assert 'str(row.get("creation") or "")' in server
    for filename in TEMPLATES.values():
        html = (FORMAT_DIR / filename).read_text(encoding="utf-8")
        assert "creation: row.creation" in html, filename
        assert "a.creation < b.creation" in html, filename


def test_install_syncs_both_dukkan_statement_formats() -> None:
    source = INSTALL_PY.read_text(encoding="utf-8")
    for name, filename in TEMPLATES.items():
        assert f'"{name}": "{filename}"' in source
    assert "sync_dukkan_statement_print_formats()" in source
    # Both hooks must run it, otherwise a fresh install would miss them.
    assert source.count("sync_dukkan_statement_print_formats()") >= 3


def test_party_statement_defaults_follow_party_type() -> None:
    source = REPORT_JS.read_text(encoding="utf-8")
    assert 'const CUSTOMER_STATEMENT_FORMAT = "Dukkan Customer Statement";' in source
    assert 'const SUPPLIER_STATEMENT_FORMAT = "Dukkan Supplier Statement";' in source
    # Combined same-name statements print with the party-type Dukkan doc
    # (both infos + merged ledger); Party Statement Print is manual only.
    assert "rows[0].combined" not in source
    assert 'values.party_type === "Supplier" ? SUPPLIER_STATEMENT_FORMAT' in source
    # The Print Statement button resolves the format at click time.
    assert "const printFormat = statementPrintFormat(report);" in source


def test_journal_rows_use_only_real_journal_entry_fields() -> None:
    """DEC-183: opening-balance Journal Entry rows appear on the statement.

    ERPNext v16 Journal Entry has no ``currency`` or ``conversion_rate``
    field (selecting either raises MySQL 1054), and its debit/credit amounts
    are already in company currency. The JE query must use
    ``total_amount_currency`` and treat base amounts as the account amounts.
    """
    report_dir = ROOT / "apps/custom_reports/custom_reports/custom_reports/report"
    source = (report_dir / "party_statement/party_statement.py").read_text(encoding="utf-8")
    journal = source[source.index("def _journal_rows(") :]
    journal = journal[: journal.index("def _side_data(")]
    assert '"total_amount_currency"' in journal
    fields_block = journal[
        journal.index("fields=[") : journal.index("],", journal.index("fields=["))
    ]
    assert '"currency"' not in fields_block
    assert '"conversion_rate"' not in fields_block
    assert "entry.conversion_rate" not in journal
    assert '"currency": entry.total_amount_currency' in journal
    assert "SECTION_JOURNAL" in journal


def test_statement_templates_have_no_line_comments_in_js_blocks() -> None:
    """Frappe microtemplate strips newlines before compiling, so a ``//``
    comment inside a {% %} block comments out the rest of the block.

    The customer statement failed to compile at all (its JE branch comment
    swallowed the closing ``});`` of the forEach) and the supplier statement
    lost every definition after its first comment. Only /* */ comments are
    safe in these templates.
    """
    import re

    files = [*TEMPLATES.values(), "party_statement_print.html", "dukkan_report.html"]
    for filename in files:
        html = (FORMAT_DIR / filename).read_text(encoding="utf-8")
        for block in re.findall(r"\{%(.*?)%\}", html, re.S):
            # Drop string literals so URLs like https://t.me/ do not count.
            code = re.sub(r'"[^"\n]*"', '""', block)
            code = re.sub(r"'[^'\n]*'", "''", code)
            assert "//" not in code, f"{filename}: line comment in JS block: {code[:120]!r}"


def test_dukkan_low_stock_has_a_report_print_format() -> None:
    """DEC-142: our own script report prints with the shared Dukkan template,
    named exactly like the report so Frappe picks it as the default."""
    install = INSTALL_PY.read_text(encoding="utf-8")
    assert '"Dukkan Low Stock": "dukkan_report.html"' in install
    assert (FORMAT_DIR / "dukkan_report.html").exists()
