"""DEC-174 Stock Ops plan: tabbed page, picker, count guard, idempotency.

Pins the governed layers: `dukkan_guard.ops_api` endpoints and their
validations, the `dukkan_ops.js` tab shell/picker/preview, and the CSS tokens.
Live dev behaviour is verified separately and recorded in DEC-174.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPS_API = ROOT / "apps/dukkan_guard/dukkan_guard/ops_api.py"
OPS_JS = ROOT / "apps/dukkan_desk/dukkan_desk/public/js/dukkan_ops.js"
OPS_CSS = ROOT / "apps/dukkan_desk/dukkan_desk/public/css/dukkan_desk.css"


def _api() -> str:
    return OPS_API.read_text(encoding="utf-8")


def _js() -> str:
    return OPS_JS.read_text(encoding="utf-8")


def test_endpoints_exist_and_are_permission_gated() -> None:
    src = _api()
    for fn in ("ops_item_lookup", "ops_count_preview", "ops_stock_availability", "ops_overview"):
        assert f"def {fn}(" in src, fn
    assert '"capabilities"' in src and "frappe.has_permission" in src
    # Every new endpoint starts with a permission check.
    for fn in ("ops_item_lookup", "ops_count_preview", "ops_overview"):
        body = src[src.index(f"def {fn}(") :]
        assert "_require(" in body[:600], fn


def test_idempotency_tokens_on_all_writes() -> None:
    src = _api()
    actions = {
        "receive_purchase": "receive",
        "transfer_stock": "transfer",
        "count_stock": "count",
        "create_expense": "expense",
    }
    for fn in actions:
        body = src[src.index(f"def {fn}(") :]
        head = body[:2500]
        assert "request_token" in head, fn
        # DEC-176 (M3/N4): every write runs inside a durable IdempotencyGuard
        # that replays stored successes and releases the token on failure.
        assert f'IdempotencyGuard("{actions[fn]}", request_token)' in body[:4000], fn
        assert "guard.commit(result)" in body, fn
        assert "guard.replay" in body, fn
    js = _js()
    assert "request_token: request_token()" in js
    assert js.count("request_token: request_token()") >= 3


def test_receive_guards_duplicate_bill_and_overpay() -> None:
    src = _api()
    body = src[src.index("def receive_purchase(") : src.index("def transfer_stock(")]
    assert "is already received as" in body
    assert "Paid amount cannot exceed the receipt total" in body
    assert body.index("cannot exceed") < body.index("invoice.insert")


def test_transfer_blocks_over_transfer() -> None:
    src = _api()
    body = src[src.index("def transfer_stock(") : src.index("def count_stock(")]
    assert "Insufficient stock for" in body
    assert "reserved_qty" in body


def test_count_requires_reason_above_threshold_and_supports_draft() -> None:
    src = _api()
    body = src[src.index("def count_stock(") : src.index("def create_expense(")]
    assert "variance_needs_reason" in body
    assert "A reason is required" in body
    assert "submitted" in body
    preview = src[src.index("def ops_count_preview(") :]
    assert "count_variance" in preview and "needs_reason" in preview


def test_tabbed_shell_and_capability_hiding() -> None:
    js = _js()
    for tab in (
        '"overview"',
        '"receive"',
        '"transfer"',
        '"count"',
        '"collect"',
        '"expenses"',
        '"labels"',
    ):
        assert f"id: {tab}" in js, tab
    assert "dukkan-ops-tab" in js and "show_tab" in js
    assert "localStorage" in js
    assert "data.capabilities" in js
    assert "tab_buttons[cap_tabs[key]].hide()" in js


def test_item_picker_lookup_and_scan_merge() -> None:
    js = _js()
    assert "dukkan_guard.ops_api.ops_item_lookup" in js
    assert "}, 250);" in js  # 250 ms debounce
    assert "duplicate" in js and "pick_item" in js
    assert 'class="form-control dukkan-ops-uom"' in js or "dukkan-ops-uom" in js


def test_count_preview_and_receive_total_ui() -> None:
    js = _js()
    assert "ops_count_preview" in js
    assert "Preview count" in js and "Save as draft" in js
    assert "refresh_receive_total" in js
    assert "ops_overview" in js and "load_overview" in js


def test_labels_quantity_and_page_size() -> None:
    js = _js()
    assert "dukkan-ops-label-qty" in js
    assert "dukkan-ops-label-size" in js
    assert "@page { size: " in js
    # DEC-175 fix: each price variant (دستة/قطعة) prints the barcode whose
    # UOM matches it, falling back to the first; the card width follows the
    # chosen label size so 38mm does not overflow a 58mm card.
    assert "variant.match_uom.indexOf(b.uom) !== -1" in js
    assert "style=\"width:' + esc(label_size)" in js
    src = _api()
    assert "qty_by_code" in src


def test_css_uses_tokens_and_logical_properties() -> None:
    css = OPS_CSS.read_text(encoding="utf-8")
    assert ".dukkan-ops-tabs" in css and ".dukkan-ops-tab.active" in css
    assert "--dukkan-success:" in css
    assert "var(--dukkan-success)" in css
    ops_css = css[css.index(".dukkan-ops-tabs") : css.index(".dukkan-label-card")]
    assert not re.search(r"(?<![\w-])#[0-9a-fA-F]{3,8}\b", ops_css)
    assert "margin-inline" in ops_css or "padding-inline" in ops_css
