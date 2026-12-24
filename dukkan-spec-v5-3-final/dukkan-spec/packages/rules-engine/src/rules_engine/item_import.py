"""Excel item-import validation (ENH-ITEM-IMPORT, DEC-147).

Pure rules shared by the Desk import page: header mapping (English and
Arabic sheet headers), row normalisation and validation. Nothing here
touches Frappe or the filesystem — the caller reads the workbook into
plain values and persists the validated rows through
``dukkan_guard``'s governed item creation, so the internal ID allocator
(DEC-145) and price-sync hooks always apply. Prices are EGP per Dozen
and quantities are Dozen (stock UOM), matching every other Dukkan surface.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from rules_engine.record_names import DEFAULT_ITEM_GROUP
from rules_engine.units import UOM_DOZEN, UOM_PIECE

# Canonical field -> accepted sheet headers (English + Arabic, matched
# case-insensitively after trimming). The first row of the sheet is the
# header row; unknown columns are ignored.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "catalog_code": ("item code", "كود الصنف", "الرمز"),
    "item_name": ("item name", "اسم الصنف", "الصنف"),
    "item_group": ("item group", "مجموعة الأصناف", "المجموعة"),
    "buying_price": ("buying price", "سعر الشراء"),
    "selling_price": ("selling price", "سعر البيع"),
    "wholesale_price": ("wholesale price", "سعر الجملة"),
    "opening_qty": (
        "opening qty",
        "opening quantity",
        "qty",
        "quantity",
        "الكمية الافتتاحية",
        "الكمية",
    ),
    "barcode": ("barcode", "الباركود"),
    "image": ("image", "الصورة"),
    "warehouse": ("warehouse", "المخزن"),
    "uom": (
        "uom",
        "unit",
        "unit of measure",
        "unit of measurement",
        "وحدة القياس",
        "الوحدة",
        "وحدة",
    ),
}

_ALIAS_TO_FIELD = {alias: field for field, aliases in HEADER_ALIASES.items() for alias in aliases}

# Error codes returned to the Desk page, which renders the localised text.
ERR_MISSING_NAME = "missing_item_name"
ERR_UNKNOWN_GROUP = "unknown_item_group"
ERR_BAD_NUMBER = "invalid_number"
ERR_NEGATIVE = "negative_value"
ERR_SELLING_REQUIRED = "selling_price_required"
ERR_DUPLICATE_ROW = "duplicate_row"
ERR_BAD_BARCODE = "invalid_barcode"
ERR_BAD_IMAGE = "invalid_image"
ERR_EMPTY_ROW = "empty_row"
ERR_INVALID_UOM = "invalid_uom"

# DEC-172: the sheet UOM applies to the opening quantity only. Prices stay
# per دستة. Blank means دستة; قطعة means pieces and is converted to دستة.
# DEC-183: canonical UOM names are Arabic; legacy Dozen/Nos accepted as aliases.
DEFAULT_UOM = UOM_DOZEN
UOM_ALIASES = {
    "dozen": UOM_DOZEN,
    "doz": UOM_DOZEN,
    "دستة": UOM_DOZEN,
    "دزينة": UOM_DOZEN,
    "nos": UOM_PIECE,
    "no": UOM_PIECE,
    "piece": UOM_PIECE,
    "pieces": UOM_PIECE,
    "pcs": UOM_PIECE,
    "قطعة": UOM_PIECE,
}


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value).strip()


def rows_from_sheet(values: list[list[Any]]) -> list[dict[str, Any]]:
    """Map sheet values (header row first) to raw row dicts with ``line``.

    ``line`` is the 1-based sheet row number so errors point at the exact
    spreadsheet row. Fully blank rows are kept (validation flags them) so
    line numbers never drift from the staff member's sheet.
    """
    if not values:
        return []
    headers = [_cell_text(cell).lower() for cell in values[0]]
    columns: dict[int, str] = {}
    for index, header in enumerate(headers):
        field = _ALIAS_TO_FIELD.get(header)
        if field and field not in columns.values():
            columns[index] = field
    rows: list[dict[str, Any]] = []
    for offset, raw_row in enumerate(values[1:]):
        row: dict[str, Any] = {"line": offset + 2}
        for index, field in columns.items():
            row[field] = raw_row[index] if index < len(raw_row) else None
        rows.append(row)
    return rows


def _money(value: Any) -> Decimal | None:
    """Parse a sheet cell as a Decimal price/qty; None when not numeric."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            parsed = Decimal(str(value))
        except InvalidOperation:
            return None
    else:
        text = str(value).strip().replace(",", "").replace("٬", "")
        text = text.replace("٫", ".")
        if not text:
            return None
        try:
            parsed = Decimal(text)
        except InvalidOperation:
            return None
    return parsed if parsed.is_finite() else None


def _image(value: Any) -> tuple[str, bool]:
    """(link, ok): blank is allowed; otherwise a whitespace-free web link
    (http/https URL or a site-relative path such as /files/...)."""
    text = _cell_text(value)
    if not text:
        return "", True
    ok = not any(char.isspace() for char in text) and text.startswith(("http://", "https://", "/"))
    return text, ok


def _barcode(value: Any) -> tuple[str, bool]:
    """(digits, ok): blank is allowed (a barcode is generated later)."""
    text = _cell_text(value).replace(" ", "").replace("-", "")
    if not text:
        return "", True
    if text.endswith(".0"):
        text = text[:-2]
    return text, text.isdigit() and len(text) in (8, 13)


def _uom(value: Any) -> tuple[str, bool]:
    """(normalised UOM, ok): blank defaults to Dozen; only Dozen/Nos accepted."""
    text = _cell_text(value)
    if not text:
        return DEFAULT_UOM, True
    key = text.lower()
    resolved = UOM_ALIASES.get(key)
    return (resolved, True) if resolved else (text, False)


def validate_import_rows(
    rows: list[dict[str, Any]], known_groups: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate raw sheet rows; returns (valid_rows, errors).

    Valid rows carry Decimal-normalised prices/quantities as strings.
    Errors are ``{"line", "code", "field"}`` dicts. Duplicate catalog
    codes are allowed (DEC-146/147: uniqueness is the generated internal
    ID), but an exact repeat of code + name within the file is flagged
    as a likely copy/paste mistake.
    """
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def fail(line: int, code: str, field: str) -> None:
        errors.append({"line": line, "code": code, "field": field})

    for row in rows:
        line = int(row.get("line") or 0)
        catalog_code = _cell_text(row.get("catalog_code"))
        item_name = _cell_text(row.get("item_name"))
        item_group = _cell_text(row.get("item_group")) or DEFAULT_ITEM_GROUP
        barcode, barcode_ok = _barcode(row.get("barcode"))
        image, image_ok = _image(row.get("image"))
        warehouse = _cell_text(row.get("warehouse"))
        uom, uom_ok = _uom(row.get("uom"))
        selling = _money(row.get("selling_price"))
        buying = _money(row.get("buying_price"))
        wholesale = _money(row.get("wholesale_price"))
        opening = _money(row.get("opening_qty"))

        if not any(
            (
                catalog_code,
                item_name,
                _cell_text(row.get("item_group")),
                _cell_text(row.get("barcode")),
                _cell_text(row.get("uom")),
                image,
                warehouse,
                selling is not None,
                buying is not None,
                wholesale is not None,
                opening is not None,
            )
        ):
            fail(line, ERR_EMPTY_ROW, "")
            continue

        row_errors = 0
        if not item_name:
            fail(line, ERR_MISSING_NAME, "item_name")
            row_errors += 1
        if item_group not in known_groups:
            fail(line, ERR_UNKNOWN_GROUP, "item_group")
            row_errors += 1
        if not barcode_ok:
            fail(line, ERR_BAD_BARCODE, "barcode")
            row_errors += 1
        if not image_ok:
            fail(line, ERR_BAD_IMAGE, "image")
            row_errors += 1
        if not uom_ok:
            fail(line, ERR_INVALID_UOM, "uom")
            row_errors += 1

        normalised: dict[str, Decimal] = {}
        for field, parsed in (
            ("buying_price", buying),
            ("selling_price", selling),
            ("wholesale_price", wholesale),
            ("opening_qty", opening),
        ):
            if parsed is None:
                if str(row.get(field) or "").strip():
                    fail(line, ERR_BAD_NUMBER, field)
                    row_errors += 1
                normalised[field] = Decimal(0)
                continue
            if parsed < 0:
                fail(line, ERR_NEGATIVE, field)
                row_errors += 1
            normalised[field] = parsed

        # Opening quantity is entered in the sheet UOM; stock is دستة.
        opening_dozen = normalised["opening_qty"]
        if uom == UOM_PIECE:
            opening_dozen = opening_dozen / Decimal(12)

        if (selling is None and not str(row.get("selling_price") or "").strip()) or (
            selling is not None and selling == 0
        ):
            fail(line, ERR_SELLING_REQUIRED, "selling_price")
            row_errors += 1

        fingerprint = (catalog_code.strip().lower(), item_name.strip().lower())
        if fingerprint in seen and item_name:
            fail(line, ERR_DUPLICATE_ROW, "item_name")
            row_errors += 1
        seen.add(fingerprint)

        if row_errors:
            continue
        valid.append(
            {
                "line": line,
                "catalog_code": catalog_code,
                "item_name": item_name,
                "item_group": item_group,
                "barcode": barcode,
                "image": image,
                "warehouse": warehouse,
                "uom": uom,
                "buying_price": str(normalised["buying_price"]),
                "selling_price": str(normalised["selling_price"]),
                "wholesale_price": str(normalised["wholesale_price"]),
                "opening_qty": str(opening_dozen),
            }
        )
    return valid, errors
