"""EAN module patterns for label rendering (E-13).

The expected patterns were generated with the independent `python-barcode`
reference implementation (EAN13.build()/EAN8.build()) and pinned here; the
runtime encoder must reproduce them module for module.
"""

from __future__ import annotations

import pytest

from rules_engine.barcode import (
    BarcodeError,
    bar_spans,
    barcode_modules,
    ean8_modules,
    ean13_modules,
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "5901234123457",
            "10100010110100111011001100100110111101001110101010110011011011001000010101110010011101000100101",
        ),
        (
            "4006381333931",
            "10100011010100111010111101111010001001011001101010100001010000101000010111010010000101100110101",
        ),
        (
            "2001234567893",
            "10100011010001101011001100110110111101001110101010100111010100001000100100100011101001000010101",
        ),
        (
            "0123456789050",
            "10100110010010011011110101000110110001010111101010100010010010001110100111001010011101110010101",
        ),
    ],
)
def test_ean13_modules_match_reference(code: str, expected: str) -> None:
    modules = ean13_modules(code)
    assert modules == expected
    assert len(modules) == 95
    assert modules.startswith("101") and modules.endswith("101")


def test_ean8_modules_match_reference() -> None:
    modules = ean8_modules("12345670")
    assert modules == "1010011001001001101111010100011010101001110101000010001001110010101"
    assert len(modules) == 67


def test_barcode_modules_dispatches_on_length() -> None:
    assert barcode_modules("12345670") == ean8_modules("12345670")
    with pytest.raises(BarcodeError):
        barcode_modules("123456789012")  # 12 digits: no module pattern


def test_invalid_check_digit_is_rejected() -> None:
    with pytest.raises(BarcodeError):
        ean13_modules("5901234123450")
    with pytest.raises(BarcodeError):
        ean8_modules("12345671")


def test_bar_spans_runs_of_ones() -> None:
    assert bar_spans("1010001101") == [(0, 1), (2, 1), (6, 2), (9, 1)]
    assert bar_spans("000") == []
    spans = bar_spans(ean13_modules("5901234123457"))
    assert spans[0] == (0, 1)
    assert all(width >= 1 for _, width in spans)
