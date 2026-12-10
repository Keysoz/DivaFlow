"""Large-document threshold rules (DEC-123)."""

from decimal import Decimal

import pytest

from rules_engine.large_documents import (
    DEFAULT_LARGE_PURCHASE_THRESHOLD,
    DEFAULT_LARGE_SALE_THRESHOLD,
    ThresholdError,
    exceeds,
    normalise,
    parse_threshold,
)


class TestThreshold:
    def test_the_default_sale_threshold_is_50k(self) -> None:
        assert Decimal("50000") == DEFAULT_LARGE_SALE_THRESHOLD

    def test_large_purchase_is_off_by_default(self) -> None:
        assert DEFAULT_LARGE_PURCHASE_THRESHOLD is None

    def test_a_configured_amount_parses(self) -> None:
        assert parse_threshold("75000.50") == Decimal("75000.50")

    def test_blank_and_zero_disable_the_rule(self) -> None:
        assert parse_threshold("") is None
        assert parse_threshold("   ") is None
        assert parse_threshold(None) is None
        assert parse_threshold("0") is None
        assert parse_threshold(0) is None

    def test_a_negative_threshold_is_refused(self) -> None:
        with pytest.raises(ThresholdError, match="negative"):
            parse_threshold("-1")

    def test_a_nonsense_value_is_refused_not_defaulted(self) -> None:
        with pytest.raises(ThresholdError, match="not an amount"):
            parse_threshold("fifty thousand")

    def test_infinity_is_refused(self) -> None:
        with pytest.raises(ThresholdError, match="finite"):
            parse_threshold("Infinity")


class TestExceeds:
    def test_just_over_the_threshold_alerts(self) -> None:
        assert exceeds(Decimal("50000.01"), Decimal("50000"))

    def test_exactly_the_threshold_does_not_alert(self) -> None:
        # "exceeds 50k" is strict: 50,000.00 exactly is not over the line.
        assert not exceeds(Decimal("50000"), Decimal("50000"))

    def test_under_the_threshold_does_not_alert(self) -> None:
        assert not exceeds(Decimal("49999.99"), Decimal("50000"))

    def test_a_zero_threshold_would_alert_on_any_positive_total(self) -> None:
        # Zero is rejected by parse_threshold; this only pins the predicate.
        assert exceeds(Decimal("1"), Decimal("0"))


class TestNormalise:
    def test_a_json_float_is_read_through_its_shortest_repr(self) -> None:
        assert normalise(50000.1) == Decimal("50000.1")

    def test_an_erpnext_string_is_exact(self) -> None:
        assert normalise("1234.56") == Decimal("1234.56")

    def test_a_missing_total_is_zero(self) -> None:
        assert normalise(None) == Decimal(0)
