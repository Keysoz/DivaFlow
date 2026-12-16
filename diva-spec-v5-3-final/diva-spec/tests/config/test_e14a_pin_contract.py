"""E-14a POS manager-PIN dialog patch contracts (DEC-153).

Pins the tracked patch (0022) that wires the POS discount flow to
diva_guard's approval tokens, and the governed sample-warehouse fix
in setup provisioning that unblocks POS sales from the main warehouse.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "infra" / "posnext-patches" / "v2.0.0"
SETUP = ROOT / "apps" / "diva_guard" / "diva_guard" / "setup.py"


def _pin_patch() -> str:
    matches = sorted(PATCHES.glob("0022-*.patch"))
    assert len(matches) == 1, matches
    return matches[0].read_text(encoding="utf-8")


def test_patch_series_has_23_patches_ending_with_the_exact_quick_amount() -> None:
    patches = sorted(PATCHES.glob("*.patch"))
    assert len(patches) == 23
    assert patches[-2].name.startswith("0022-")
    assert patches[-1].name.startswith("0023-")


def test_quick_amount_patch_starts_with_the_exact_invoice_total() -> None:
    """DEC-163 follow-up: one tap pays the bill, cash included."""
    matches = sorted(PATCHES.glob("0023-*.patch"))
    assert len(matches) == 1, matches
    patch = matches[0].read_text(encoding="utf-8")
    assert "useQuickAmounts(remainingAmount)" in patch
    assert "roundCurrency(remaining)" in patch
    assert "Math.ceil(remaining)" in patch  # removed line, kept in the diff context
    assert "isLastMethodCash" in patch


def test_pin_patch_wires_dialog_token_and_csrf() -> None:
    patch = _pin_patch()
    assert "ManagerPinDialog.vue" in patch
    assert "diva_guard.api.approve_discount" in patch
    assert "X-Diva-Override-Token" in patch
    assert "ensureCSRFToken" in patch
    assert "manager PIN approval" in patch
    assert "اعتماد برقم المدير السري" in patch


def test_setup_repoints_sample_retention_off_the_main_warehouse() -> None:
    source = SETUP.read_text(encoding="utf-8")
    assert "def _ensure_sample_warehouse(" in source
    assert "sample_retention_warehouse" in source
    apply_cfg = source[source.index("def apply_configuration") :]
    assert "_ensure_sample_warehouse(company, abbr)" in apply_cfg
