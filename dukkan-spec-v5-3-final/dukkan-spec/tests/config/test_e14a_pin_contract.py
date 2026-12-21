"""E-14a POS manager-PIN dialog patch contracts (DEC-153).

Pins the tracked patch (0022) that wires the POS discount flow to
dukkan_guard's approval tokens, and the governed sample-warehouse fix
in setup provisioning that unblocks POS sales from the main warehouse.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "infra" / "posnext-patches" / "v2.0.0"
SETUP = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "setup.py"


def _pin_patch() -> str:
    matches = sorted(PATCHES.glob("0022-*.patch"))
    assert len(matches) == 1, matches
    return matches[0].read_text(encoding="utf-8")


def test_patch_series_has_24_patches_ending_with_the_preselected_cash_total() -> None:
    patches = sorted(PATCHES.glob("*.patch"))
    assert len(patches) == 24
    assert patches[-3].name.startswith("0022-")
    assert patches[-2].name.startswith("0023-")
    assert patches[-1].name.startswith("0024-")


def test_quick_amount_patch_starts_with_the_exact_invoice_total() -> None:
    """DEC-163 follow-up: one tap pays the bill, cash included."""
    matches = sorted(PATCHES.glob("0023-*.patch"))
    assert len(matches) == 1, matches
    patch = matches[0].read_text(encoding="utf-8")
    assert "useQuickAmounts(remainingAmount)" in patch
    assert "roundCurrency(remaining)" in patch
    assert "Math.ceil(remaining)" in patch  # removed line, kept in the diff context
    assert "isLastMethodCash" in patch


def test_preselect_patch_enables_one_click_cash_payment() -> None:
    """DEC-163 follow-up: checkout pre-selects the exact Cash total.

    Patch 0024 must preselect the remaining total in the amount field for
    Cash, highlight that quick-amount button, enable Complete Payment for
    the pending (not yet tendered) amount, tender it on click, and let the
    next typed digit replace the preset instead of appending to it.
    """
    matches = sorted(PATCHES.glob("0024-*.patch"))
    assert len(matches) == 1, matches
    patch = matches[0].read_text(encoding="utf-8")
    assert "preselectExactCashAmount" in patch
    assert "isQuickAmountSelected" in patch
    assert "async function completePayment" in patch
    assert "await addCustomPayment(lastSelectedMethod.value, numpadValue.value)" in patch
    assert "presetPending" in patch
    # Cash only, and only before anything is tendered.
    assert "paymentEntries.value.length === 0" in patch
    assert "isCashPaymentMethod(method)" in patch


def test_pin_patch_wires_dialog_token_and_csrf() -> None:
    patch = _pin_patch()
    assert "ManagerPinDialog.vue" in patch
    assert "dukkan_guard.api.approve_discount" in patch
    assert "X-Dukkan-Override-Token" in patch
    assert "ensureCSRFToken" in patch
    assert "manager PIN approval" in patch
    assert "اعتماد برقم المدير السري" in patch


def test_setup_repoints_sample_retention_off_the_main_warehouse() -> None:
    source = SETUP.read_text(encoding="utf-8")
    assert "def _ensure_sample_warehouse(" in source
    assert "sample_retention_warehouse" in source
    apply_cfg = source[source.index("def apply_configuration") :]
    assert "_ensure_sample_warehouse(company, abbr)" in apply_cfg
