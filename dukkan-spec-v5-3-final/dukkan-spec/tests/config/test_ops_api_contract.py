"""E-13/E-10 Ops API wiring contracts (DEC-148), checkable without a bench.

The document writes themselves need the site (ERPNext validation, stock
ledger), so these tests pin the governed wiring: permission gates per
operation, Receive through Purchase Invoice with Update Stock, Transfer
two-step via Goods In Transit, Count valuation from the Bin, Expense as
a marked Journal Entry with a private receipt File, and label payloads
built from rules-engine EAN spans.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "ops_api.py"
BARCODE = ROOT / "packages" / "rules-engine" / "src" / "rules_engine" / "barcode.py"


def _source() -> str:
    return OPS.read_text(encoding="utf-8")


def test_endpoints_exist_and_are_permission_gated() -> None:
    source = _source()
    for endpoint in (
        "get_ops_options",
        "receive_purchase",
        "transfer_stock",
        "count_stock",
        "create_expense",
        "list_expenses",
        "ops_labels_data",
    ):
        assert f"def {endpoint}(" in source, endpoint
    assert '_require("Purchase Invoice")' in source
    assert '_require("Stock Entry")' in source
    assert '_require("Stock Reconciliation")' in source
    assert '_require("Journal Entry")' in source
    assert '_require("Journal Entry", "read")' in source
    assert '_require("Item", "read")' in source
    assert "frappe.has_permission(doctype, perm)" in source


def test_receive_uses_update_stock_and_governed_payment() -> None:
    source = _source()
    receive = source[source.index("def receive_purchase") : source.index("def transfer_stock")]
    assert '"doctype": "Purchase Invoice"' in receive
    assert '"update_stock": 1' in receive
    assert "pay_purchase_invoice" in receive
    assert "is_whole_dozen" in source
    assert "Ops receive:" in receive


def test_transfer_supports_two_step_via_in_transit() -> None:
    source = _source()
    transfer = source[source.index("def transfer_stock") : source.index("def count_stock")]
    assert '"purpose": "Material Transfer"' in transfer
    assert '"stock_entry_type": "Material Transfer"' in transfer
    assert "WAREHOUSE_IN_TRANSIT" in transfer
    assert "via_in_transit" in transfer
    assert "source_wh" in transfer and "target_wh" in transfer


def test_count_takes_valuation_from_the_bin() -> None:
    source = _source()
    count = source[source.index("def count_stock") : source.index("def create_expense")]
    assert '"set_warehouse": warehouse' in count
    assert 'line["warehouse"] = warehouse' in count
    assert '"Bin"' in count and "valuation_rate" in count


def test_expense_is_marked_journal_with_private_receipt() -> None:
    source = _source()
    expense = source[source.index("def create_expense") : source.index("def list_expenses")]
    assert "EXPENSE_MARKER" in expense
    assert '"doctype": "Journal Entry"' in expense
    assert '"doctype": "File"' in expense
    assert '"is_private": 1' in expense
    assert '"content": payload' in expense


def test_labels_use_rules_engine_ean_spans_and_decimal_prices() -> None:
    source = _source()
    labels = source[source.index("def ops_labels_data") :]
    assert "barcode_modules" in labels and "bar_spans" in labels
    assert "PRICE_LIST_SELLING" in labels
    assert "Decimal(12)" in labels
    rules = BARCODE.read_text(encoding="utf-8")
    for fn in ("def ean13_modules(", "def ean8_modules(", "def bar_spans("):
        assert fn in rules, fn


def test_ops_desk_page_wiring() -> None:
    page_dir = ROOT / "apps/dukkan_desk/dukkan_desk/dukkan_desk/page/dukkan_ops"
    assert (page_dir / "dukkan_ops.json").exists()
    assert (page_dir / "dukkan_ops.js").exists()
    stub = (page_dir / "dukkan_ops.js").read_text(encoding="utf-8")
    assert 'frappe.pages["dukkan-ops"].on_page_load' in stub
    assert "/assets/dukkan_desk/js/dukkan_ops.js" in stub
    renderer = (ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_ops.js").read_text(
        encoding="utf-8"
    )
    for method in (
        "dukkan_guard.ops_api.get_ops_options",
        "dukkan_guard.ops_api.receive_purchase",
        "dukkan_guard.ops_api.transfer_stock",
        "dukkan_guard.ops_api.count_stock",
        "dukkan_guard.ops_api.create_expense",
        "dukkan_guard.ops_api.list_expenses",
        "dukkan_guard.ops_api.ops_labels_data",
        "dukkan_guard.desk_api.global_search",
        "dukkan_guard.desk_api.party_payment_summary",
        "dukkan_guard.desk_api.preview_party_payment",
        "dukkan_guard.desk_api.pay_party",
    ):
        assert method in renderer, method
    desk_js = (ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_desk.js").read_text(
        encoding="utf-8"
    )
    assert '"dukkan-ops"' in desk_js
    flow_js = (ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_flow.js").read_text(
        encoding="utf-8"
    )
    assert "/desk/dukkan-ops" in flow_js
