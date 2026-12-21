"""Pure rules for the Excel item import (ENH-ITEM-IMPORT, DEC-147).

Duplicates of the Item Code are allowed (uniqueness is the generated
internal ID); every other bad row must be reported with its sheet line.
"""

from __future__ import annotations

from rules_engine.item_import import (
    DEFAULT_ITEM_GROUP,
    rows_from_sheet,
    validate_import_rows,
)

GROUPS = {"عام", "All Item Groups", "Electronics"}


def _row(line: int, **values: object) -> dict:
    return {"line": line, **values}


def test_rows_from_sheet_maps_english_and_arabic_headers() -> None:
    values = [
        ["Item Code", "اسم الصنف", "Item Group", "سعر الشراء", "Selling Price", "الكمية"],
        ["RD-1", "Widget", "عام", "120", "144", "5"],
    ]
    rows = rows_from_sheet(values)
    assert rows == [
        {
            "line": 2,
            "catalog_code": "RD-1",
            "item_name": "Widget",
            "item_group": "عام",
            "buying_price": "120",
            "selling_price": "144",
            "opening_qty": "5",
        }
    ]


def test_image_and_warehouse_columns_in_arabic_headers() -> None:
    values = [
        ["Item Name", "Selling Price", "الصورة", "المخزن"],
        ["Widget", "144", "https://example.com/w.jpg", "Stores - DSC"],
        ["Gadget", "10", "not a link", ""],
    ]
    rows = rows_from_sheet(values)
    valid, errors = validate_import_rows(rows, GROUPS)
    assert valid[0]["image"] == "https://example.com/w.jpg"
    assert valid[0]["warehouse"] == "Stores - DSC"
    assert errors == [{"line": 3, "code": "invalid_image", "field": "image"}]


def test_image_blank_or_site_relative_path_is_allowed() -> None:
    valid, errors = validate_import_rows(
        [
            _row(2, item_name="Widget", selling_price="10", image="/files/widget.jpg"),
            _row(3, item_name="Gadget", selling_price="10"),
        ],
        GROUPS,
    )
    assert errors == []
    assert valid[0]["image"] == "/files/widget.jpg"
    assert valid[1]["image"] == "" and valid[1]["warehouse"] == ""


def test_valid_row_gets_default_group_and_decimal_strings() -> None:
    valid, errors = validate_import_rows(
        [_row(2, item_name="Widget", buying_price="120.50", selling_price="144")], GROUPS
    )
    assert errors == []
    assert valid[0]["item_group"] == DEFAULT_ITEM_GROUP
    assert valid[0]["buying_price"] == "120.50"
    assert valid[0]["opening_qty"] == "0"
    assert valid[0]["catalog_code"] == ""
    assert valid[0]["uom"] == "Dozen"


def test_duplicate_catalog_codes_are_allowed_but_exact_repeats_flagged() -> None:
    rows = [
        _row(2, catalog_code="RD-1", item_name="Widget", selling_price="10"),
        _row(3, catalog_code="RD-1", item_name="Gadget", selling_price="10"),
        _row(4, catalog_code="RD-1", item_name="Widget", selling_price="10"),
    ]
    valid, errors = validate_import_rows(rows, GROUPS)
    assert [row["item_name"] for row in valid] == ["Widget", "Gadget"]
    assert errors == [{"line": 4, "code": "duplicate_row", "field": "item_name"}]


def test_row_errors_carry_sheet_lines_and_codes() -> None:
    rows = [
        _row(2, selling_price="10"),  # no name
        _row(3, item_name="X", item_group="Nope", selling_price="10"),
        _row(4, item_name="Y", buying_price="-1", selling_price="abc", barcode="123"),
        _row(5),  # empty
        _row(6, item_name="Z", selling_price="0"),
    ]
    valid, errors = validate_import_rows(rows, GROUPS)
    assert valid == []
    codes = {(error["line"], error["code"]) for error in errors}
    assert (2, "missing_item_name") in codes
    assert (3, "unknown_item_group") in codes
    assert (4, "negative_value") in codes
    assert (4, "invalid_number") in codes
    assert (4, "invalid_barcode") in codes
    assert (5, "empty_row") in codes
    assert (6, "selling_price_required") in codes


def test_money_cells_accept_numbers_and_thousands_separators() -> None:
    valid, errors = validate_import_rows(
        [_row(2, item_name="Widget", buying_price=120, selling_price="1,440.00")], GROUPS
    )
    assert errors == []
    assert valid[0]["buying_price"] == "120"
    assert valid[0]["selling_price"] == "1440.00"


def test_uom_column_defaults_to_dozen_and_nos_converts_to_dozen() -> None:
    values = [
        ["Item Name", "Selling Price", "وحدة القياس", "الكمية الافتتاحية"],
        ["Widget", "144", "", "5"],
        ["Gadget", "144", "Nos", "24"],
        ["Thing", "144", "Dozen", "3"],
    ]
    rows = rows_from_sheet(values)
    valid, errors = validate_import_rows(rows, GROUPS)
    assert errors == []
    assert [(row["uom"], row["opening_qty"]) for row in valid] == [
        ("Dozen", "5"),
        ("Nos", "2"),
        ("Dozen", "3"),
    ]
    # Prices stay per Dozen regardless of the opening-quantity UOM.
    assert all(row["selling_price"] == "144" for row in valid)


def test_invalid_uom_is_a_line_error() -> None:
    valid, errors = validate_import_rows(
        [
            _row(2, item_name="Widget", selling_price="10", uom="Kilogram"),
            _row(3, item_name="Gadget", selling_price="10", uom="قطعة", opening_qty="12"),
        ],
        GROUPS,
    )
    assert errors == [{"line": 2, "code": "invalid_uom", "field": "uom"}]
    assert valid[0]["uom"] == "Nos" and valid[0]["opening_qty"] == "1"
