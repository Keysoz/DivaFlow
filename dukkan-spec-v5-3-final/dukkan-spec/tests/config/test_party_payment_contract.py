"""Party Pay button contracts (DEC-144).

The Customer/Supplier Pay flow must stay split the governed way: the Desk
layer (dukkan_party_pay.js) only draws the button/dialog, dukkan_guard owns
permissions and posting, and the allocation ladder is the pure rule in
packages/rules-engine. These pins keep the client from ever deciding which
invoices get paid or posting a payment twice.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESK_API = ROOT / "apps/dukkan_guard/dukkan_guard/desk_api.py"
PARTY_PAY_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_party_pay.js"
HOOKS = ROOT / "apps/dukkan_desk/dukkan_desk/hooks.py"
RULE = ROOT / "packages/rules-engine/src/rules_engine/payment_allocation.py"


def test_rule_module_is_pure_python() -> None:
    source = RULE.read_text(encoding="utf-8")
    assert "import frappe" not in source
    assert "from frappe" not in source
    assert "def allocate_payment" in source


def test_party_pay_endpoints_exist_with_server_side_guards() -> None:
    source = DESK_API.read_text(encoding="utf-8")
    for name in ("def party_payment_summary", "def preview_party_payment", "def pay_party"):
        assert name in source, name
    assert '"dukkan_guard.desk_api.pay_party"' not in source  # client calls it, server defines it
    # Permission gates: preview needs create, posting needs create + submit.
    assert "_require_payment_permission(submit=False)" in source
    assert "_require_payment_permission(submit=True)" in source
    # One-time request token stops a double submit posting twice: a durable
    # IdempotencyGuard replays stored successes and never burns a failed
    # attempt's token (DEC-176, was a non-atomic cache get/set).
    assert 'IdempotencyGuard("pay_party", request_token)' in source
    assert "guard.replay" in source
    assert "guard.commit(result)" in source
    # The rollback/release behaviour lives in dukkan_guard.idempotency.
    assert "from dukkan_guard.idempotency import IdempotencyGuard" in source
    # The server recomputes the ladder from live invoices via the pure rule.
    assert "result = allocate_payment(amount_value, scoped2)" in source
    assert '"outstanding_amount": [">", 0]' in source
    assert '"is_return": 0' in source
    # One Payment Entry with one reference row per touched invoice.
    assert '"allocated_amount": allocation.allocated' in source
    assert "payment.submit()" in source
    # Audit + per-invoice comment, like the per-invoice Pay buttons.
    assert "_audit_party_payment(" in source
    # Unallocated advances are netted and reconciled before posting, so
    # the dialog matches the GL party balance behind the dashboard stats.
    assert "def _unallocated_payments(" in source
    assert "def _apply_unallocated_advances(" in source
    assert "reconcile_against_document(args)" in source
    assert '"net_outstanding"' in source
    assert '"advance_allocated"' in source
    assert "created from the party Pay button" in source


def test_invoice_pay_uses_the_party_account() -> None:
    source = DESK_API.read_text(encoding="utf-8")
    assert "def _party_account(" in source
    assert '"default_receivable_account"' in source
    assert '"default_payable_account"' in source
    assert "Party Account" in source


def test_party_pay_js_is_loaded_and_gated() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    assert "/assets/dukkan_desk/js/dukkan_party_pay.js" in hooks
    source = PARTY_PAY_JS.read_text(encoding="utf-8")
    assert 'frappe.ui.form.on("Customer"' in source
    assert 'frappe.ui.form.on("Supplier"' in source
    assert '"dukkan_guard.desk_api.party_payment_summary"' in source
    assert '"dukkan_guard.desk_api.preview_party_payment"' in source
    assert '"dukkan_guard.desk_api.pay_party"' in source
    assert "add_custom_button" in source
    # Plain Pay label (no amount); the amount is always typed manually.
    assert 'add_custom_button(__("Pay")' in source
    assert '__("Pay {0}", [money' not in source
    assert "default: default_company" not in source
    assert "disable_primary_action" in source
    assert "request_token: token" in source
    # The client never posts a Payment Entry itself.
    head = source.split("frappe.xcall(PAY_METHOD")[0]
    assert "Payment Entry" not in head.split("const PAY_METHOD")[-1]
