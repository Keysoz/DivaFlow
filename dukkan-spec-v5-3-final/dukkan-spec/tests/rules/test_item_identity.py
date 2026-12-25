"""Item identity rules (DEC-145): generated internal IDs, catalog codes."""

from __future__ import annotations

import pytest

from rules_engine.item_identity import (
    display_item_code,
    format_internal_item_id,
    is_generated_item_code,
    is_internal_item_id,
    legacy_catalog_candidate,
    parse_internal_item_id,
    pick_catalog_match,
)


def test_format_internal_item_id_pads_to_five_digits() -> None:
    assert format_internal_item_id(1) == "DIV-ITEM-.00001"
    assert format_internal_item_id(42) == "DIV-ITEM-.00042"
    assert format_internal_item_id(100000) == "DIV-ITEM-.100000"


def test_format_internal_item_id_rejects_zero_and_negative() -> None:
    with pytest.raises(ValueError):
        format_internal_item_id(0)
    with pytest.raises(ValueError):
        format_internal_item_id(-3)


def test_parse_internal_item_id_round_trips() -> None:
    assert parse_internal_item_id("DIV-ITEM-.00007") == 7
    assert parse_internal_item_id(format_internal_item_id(12345)) == 12345
    assert is_internal_item_id("DIV-ITEM-.99999")


@pytest.mark.parametrize(
    "value",
    ["DIV-ITEM-00001", "DIV-ITEM-.1", "DIV-ITEM-.", "RD-122", "", None, 42],
)
def test_parse_internal_item_id_rejects_other_shapes(value: object) -> None:
    assert parse_internal_item_id(value) is None
    assert not is_internal_item_id(value)


def test_generated_codes_cover_pos_legacy_series() -> None:
    assert is_generated_item_code("DIV-ITEM-.00001")
    assert is_generated_item_code("POS-ITEM-.00012")
    assert not is_generated_item_code("RD-122")
    assert not is_generated_item_code("")


def test_legacy_catalog_candidate_keeps_typed_codes_only() -> None:
    assert legacy_catalog_candidate("RD-122") == "RD-122"
    assert legacy_catalog_candidate("DIV-ITEM-.00001") == ""
    assert legacy_catalog_candidate("POS-ITEM-.00003") == ""
    assert legacy_catalog_candidate("  ") == ""
    assert legacy_catalog_candidate(None) == ""


def test_pick_catalog_match_never_guesses_between_duplicates() -> None:
    assert pick_catalog_match([]) is None
    assert pick_catalog_match(["DIV-ITEM-.00001"]) == "DIV-ITEM-.00001"
    assert pick_catalog_match(["DIV-ITEM-.00001", "DIV-ITEM-.00002"]) is None
    # The same row returned twice is still one unambiguous match.
    assert pick_catalog_match(["DIV-ITEM-.00001", "DIV-ITEM-.00001"]) == "DIV-ITEM-.00001"


def test_display_item_code_prefers_catalog_then_internal() -> None:
    assert display_item_code("CAT-9", "DIV-ITEM-.00001") == "CAT-9"
    assert display_item_code("", "DIV-ITEM-.00001") == "DIV-ITEM-.00001"
    assert display_item_code(None, None) == ""
