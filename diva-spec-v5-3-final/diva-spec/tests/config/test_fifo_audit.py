"""Unit tests for the pure logic of the E-07/E-09 audit scripts.

The scripts themselves talk to a live site over REST (same pattern as
`scripts/test_fefo.py`); these tests pin the offline queue rebuild and
the receivable aggregation against synthetic rows.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rebuild_fifo_consumes_oldest_layers_first() -> None:
    fifo = _load("audit_fifo_valuation")
    entries = [
        {"qty_after_transaction": 100, "incoming_rate": 10, "valuation_rate": 10},
        {"qty_after_transaction": 200, "incoming_rate": 12, "valuation_rate": 11},
        {"qty_after_transaction": 50, "incoming_rate": 0, "valuation_rate": 11},
    ]
    layers = fifo.rebuild_fifo(entries)
    assert layers == [(Decimal(50), Decimal(12))]
    assert fifo.queue_value(layers) == Decimal("600.00")


def test_rebuild_fifo_negative_stock_layer_is_absorbed() -> None:
    fifo = _load("audit_fifo_valuation")
    entries = [
        {"qty_after_transaction": -30, "incoming_rate": 0, "valuation_rate": 9},
        {"qty_after_transaction": 20, "incoming_rate": 10, "valuation_rate": 10},
    ]
    layers = fifo.rebuild_fifo(entries)
    assert layers == [(Decimal(20), Decimal(10))]


def test_rebuild_fifo_reconciliation_delta_and_layer_merge() -> None:
    fifo = _load("audit_fifo_valuation")
    entries = [
        {
            "qty_after_transaction": 100,
            "incoming_rate": 0,
            "valuation_rate": 90,
            "stock_value_difference": 9000,
        },
        {
            "qty_after_transaction": 200,
            "incoming_rate": 90,
            "valuation_rate": 90,
            "stock_value_difference": 9000,
        },
    ]
    assert fifo.rebuild_fifo(entries) == [(Decimal(200), Decimal(90))]


def test_rebuild_fifo_purchase_return_consumes_matching_rate() -> None:
    fifo = _load("audit_fifo_valuation")
    entries = [
        {
            "qty_after_transaction": 100,
            "incoming_rate": 0,
            "valuation_rate": 90,
            "stock_value_difference": 9000,
        },
        {
            "qty_after_transaction": 200,
            "incoming_rate": 105,
            "valuation_rate": 97,
            "stock_value_difference": 10500,
        },
        {
            "qty_after_transaction": 300,
            "incoming_rate": 0,
            "valuation_rate": 65,
            "stock_value_difference": 0,
        },
        {
            "qty_after_transaction": 200,
            "incoming_rate": 0,
            "outgoing_rate": 0,
            "valuation_rate": 97,
            "stock_value_difference": 0,
            "is_return_purchase": True,
        },
    ]
    assert fifo.rebuild_fifo(entries) == [
        (Decimal(100), Decimal(90)),
        (Decimal(100), Decimal(105)),
    ]


def test_summarize_receivables_matches_and_flags() -> None:
    audit = _load("audit_receivable_reconciliation")
    invoices = [
        {"name": "SI-1", "customer": "A", "currency": "EGP", "outstanding_amount": "500.00"},
        {"name": "SI-2", "customer": "A", "currency": "EGP", "outstanding_amount": "-100.00"},
        {"name": "SI-3", "customer": "B", "currency": "EGP", "outstanding_amount": "250.00"},
        {"name": "SI-4", "customer": "C", "currency": "USD", "outstanding_amount": "10.00"},
    ]
    gl_rows = [
        {"party": "A", "debit": "500.00", "credit": "100.00"},
        {"party": "B", "debit": "200.00", "credit": "0"},
        {"party": "D", "debit": "0", "credit": "300.00"},
    ]
    advances = [
        {"party": "D", "payment_type": "Receive", "unallocated_amount": "300.00"},
    ]
    report = audit.summarize(invoices, gl_rows, advances, "EGP")
    assert report["foreign_currency_invoices"] == ["SI-4"]
    assert report["mismatches"] == [
        {
            "party": "B",
            "invoice_outstanding": "250.00",
            "unallocated_advance": "0.00",
            "expected_gl": "250.00",
            "gl_balance": "200.00",
        }
    ]
    assert report["invoice_total"] == "650.00"
    assert report["gl_total"] == "300.00"
