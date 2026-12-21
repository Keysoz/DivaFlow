"""Party balance before/after a Payment Entry (DEC-172).

Pure Decimal arithmetic used by the simplified payment receipt print: the
party's outstanding balance before the payment and after it. The ledger query
lives in ``dukkan_guard.jinja_methods``; the sign convention is here.
"""

from __future__ import annotations

from decimal import Decimal

from rules_engine.values import quantize_money, to_decimal


def payment_balance(
    before: Decimal | int | str,
    paid_amount: Decimal | int | str,
    party_type: str,
    payment_type: str,
) -> tuple[Decimal, Decimal]:
    """Return (outstanding before, outstanding after) as quantized Decimals.

    Customer balances are receivables (a Receive payment reduces them; a Pay
    refund increases them). Supplier balances are payables (a Pay payment
    reduces them; a Receive refund increases them).
    """
    before_value = to_decimal(before)
    paid_value = to_decimal(paid_amount)
    if party_type == "Customer":
        after = (
            before_value - paid_value if payment_type == "Receive" else before_value + paid_value
        )
    elif party_type == "Supplier":
        after = before_value - paid_value if payment_type == "Pay" else before_value + paid_value
    else:
        after = before_value
    return quantize_money(before_value), quantize_money(after)
