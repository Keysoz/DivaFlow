"""Contract for dukkan_guard's POS price-list check (DEC-163 follow-up).

Frappe is not installed in this test environment, so the rule is read from the
source. It pins the narrow normalisation that keeps a counter sale valid when
the customer carries a different default price list, and the guard that every
other mismatch is still rejected.
"""

from __future__ import annotations

import ast
from pathlib import Path

EVENTS = (
    Path(__file__).resolve().parents[2] / "apps" / "dukkan_guard" / "dukkan_guard" / "events.py"
)


def _function_source(name: str) -> str:
    source = EVENTS.read_text(encoding="utf-8")
    tree = ast.parse(source)
    lines = source.splitlines()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    raise AssertionError(f"{name} is missing from events.py")


def test_counter_price_list_is_normalised_only_for_party_defaults() -> None:
    body = _function_source("_check_pos_price_list")
    # The profile list is authoritative.
    assert 'frappe.db.get_value("POS Profile", doc.pos_profile, "selling_price_list")' in body
    # ERPNext overwrites the header with the customer/customer-group default.
    assert '"Customer"' in body
    assert "customer_group" in body
    assert "customer_defaults" in body
    # Only an empty header or one of those party defaults is re-pointed.
    assert "if not doc.selling_price_list or doc.selling_price_list in customer_defaults" in body
    assert "doc.selling_price_list = expected" in body


def test_a_real_price_list_mismatch_is_still_rejected() -> None:
    body = _function_source("_check_pos_price_list")
    # The throw must stay outside the normalisation branch.
    throw_at = body.index('_("This POS profile must use the {0} price list.")')
    normalise_at = body.index("doc.selling_price_list = expected")
    assert normalise_at < throw_at
    assert "This POS profile must use the {0} price list." in body
