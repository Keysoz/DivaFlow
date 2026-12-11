"""Low-stock rules (ENH-I-02, RULE-STOCK)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rules_engine.low_stock import (
    ALERT_REPEAT_AFTER,
    DEFAULT_THRESHOLD_DOZENS,
    StockRow,
    StockUomError,
    build_low_stock_report,
    select_warehouses,
    should_alert,
    stock_state,
    threshold_in_stock_uom,
    warehouse_matches,
)


def _row(
    item_code: str = "RD-123",
    *,
    item_name: str = "ASD",
    stock_uom: str = "Nos",
    warehouse: str = "Main Inventory - DD",
    qty: str = "0",
) -> StockRow:
    return StockRow(
        item_code=item_code,
        item_name=item_name,
        stock_uom=stock_uom,
        warehouse=warehouse,
        qty=Decimal(qty),
    )


class TestThreshold:
    def test_ten_dozens_is_120_pieces(self) -> None:
        assert threshold_in_stock_uom(10, "Nos") == Decimal(120)

    def test_ten_dozens_of_a_dozen_item_stays_ten(self) -> None:
        assert threshold_in_stock_uom(10, "Dozen") == Decimal(10)

    def test_an_unknown_uom_is_refused(self) -> None:
        with pytest.raises(StockUomError, match="kilogram"):
            threshold_in_stock_uom(10, "kilogram")

    def test_a_negative_threshold_is_refused(self) -> None:
        with pytest.raises(StockUomError, match="negative"):
            threshold_in_stock_uom(-1, "Nos")

    def test_the_default_is_ten_dozens(self) -> None:
        assert DEFAULT_THRESHOLD_DOZENS == 10


class TestStockState:
    def test_a_negative_bin_counts_as_out(self) -> None:
        assert stock_state(Decimal("-3"), Decimal(120)) == "out"

    def test_zero_is_out(self) -> None:
        assert stock_state(Decimal(0), Decimal(120)) == "out"

    def test_one_piece_under_the_threshold_is_low(self) -> None:
        assert stock_state(Decimal(119), Decimal(120)) == "low"

    def test_exactly_the_threshold_is_not_low(self) -> None:
        # "under 10 Dozens" is strict: 10 Dozens exactly is fine.
        assert stock_state(Decimal(120), Decimal(120)) == "ok"


class TestReport:
    def test_a_low_warehouse_lists_the_other_warehouses(self) -> None:
        rows = [
            _row(warehouse="Main Inventory - DD", qty="30"),
            _row(warehouse="Shop - DD", qty="400"),
        ]

        report = build_low_stock_report(rows)

        assert len(report) == 1
        item = report[0]
        assert item.warehouse == "Main Inventory - DD"
        assert item.state == "low"
        assert item.threshold == Decimal(120)
        assert item.other_warehouses == (("Shop - DD", Decimal(400)),)

    def test_each_warehouse_is_judged_on_its_own(self) -> None:
        rows = [
            _row(warehouse="Main Inventory - DD", qty="5"),
            _row(warehouse="Shop - DD", qty="5"),
        ]

        report = build_low_stock_report(rows)

        assert [item.warehouse for item in report] == [
            "Main Inventory - DD",
            "Shop - DD",
        ]

    def test_a_healthy_item_produces_nothing(self) -> None:
        assert build_low_stock_report([_row(qty="500")]) == []

    def test_a_dozen_item_is_compared_in_dozens(self) -> None:
        report = build_low_stock_report([_row(stock_uom="Dozen", qty="4")])

        assert report[0].threshold == Decimal(10)
        assert report[0].state == "low"
        assert report[0].qty_dozens == Decimal(4)

    def test_a_nos_quantity_is_shown_in_dozens(self) -> None:
        report = build_low_stock_report([_row(stock_uom="Nos", qty="30")])

        assert report[0].qty_dozens == Decimal("2.5")

    def test_an_unsupported_uom_is_skipped_not_guessed(self) -> None:
        report = build_low_stock_report([_row(stock_uom="kilogram", qty="1")])

        assert report == []

    def test_a_per_item_override_replaces_the_default(self) -> None:
        # 150 pieces clears the 120-piece default but not a 200 override.
        rows = [_row(qty="150")]

        assert build_low_stock_report(rows) == []
        report = build_low_stock_report(rows, {("RD-123", "Main Inventory - DD"): Decimal(200)})
        assert report[0].threshold == Decimal(200)

    def test_the_report_is_sorted_for_a_stable_alert(self) -> None:
        rows = [
            _row(item_code="B", warehouse="Shop - DD", qty="1"),
            _row(item_code="A", warehouse="Shop - DD", qty="1"),
        ]

        assert [item.item_code for item in build_low_stock_report(rows)] == ["A", "B"]

    def test_an_empty_store_produces_an_empty_report(self) -> None:
        assert build_low_stock_report([]) == []


NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


class TestAlertCadence:
    def test_a_recovery_is_silent(self) -> None:
        assert not should_alert(previous_state="low", state="ok", last_alerted_at=NOW, now=NOW)

    def test_entering_low_alerts_immediately(self) -> None:
        assert should_alert(previous_state="ok", state="low", last_alerted_at=None, now=NOW)

    def test_a_first_run_alerts_on_a_real_problem(self) -> None:
        assert should_alert(previous_state=None, state="out", last_alerted_at=None, now=NOW)

    def test_staying_low_does_not_repeat_inside_the_window(self) -> None:
        assert not should_alert(
            previous_state="low",
            state="low",
            last_alerted_at=NOW,
            now=NOW + timedelta(hours=2),
        )

    def test_staying_low_repeats_after_a_day(self) -> None:
        assert should_alert(
            previous_state="low",
            state="low",
            last_alerted_at=NOW,
            now=NOW + ALERT_REPEAT_AFTER,
        )

    def test_worsening_from_low_to_out_alerts_again(self) -> None:
        assert should_alert(
            previous_state="low",
            state="out",
            last_alerted_at=NOW,
            now=NOW + timedelta(minutes=5),
        )

    def test_a_low_item_without_a_previous_alert_alerts(self) -> None:
        assert should_alert(previous_state="low", state="low", last_alerted_at=None, now=NOW)


class TestWarehouseSelection:
    def test_a_company_suffix_still_matches(self) -> None:
        assert warehouse_matches("Main Inventory - DD", "Main Inventory")
        assert warehouse_matches("shop - dd", "Shop")

    def test_a_different_warehouse_does_not_match(self) -> None:
        assert not warehouse_matches("Gallery - DD", "Shop")
        assert not warehouse_matches("Returns and Defects - DD", "Main Inventory")

    def test_an_exact_name_matches(self) -> None:
        assert warehouse_matches("Shop", "Shop")

    def test_a_blank_entry_matches_nothing(self) -> None:
        assert not warehouse_matches("Shop - DD", "  ")

    def test_selection_returns_real_names_and_reports_missing(self) -> None:
        available = ["Main Inventory - DD", "Shop - DD", "Gallery - DD"]

        matched, missing = select_warehouses(available, ["Shop", "Main Inventory", "Branch 2"])

        assert matched == ["Shop - DD", "Main Inventory - DD"]
        assert missing == ["Branch 2"]

    def test_selection_never_duplicates_a_warehouse(self) -> None:
        matched, missing = select_warehouses(["Shop - DD"], ["Shop", "shop"])

        assert matched == ["Shop - DD"]
        assert missing == []
