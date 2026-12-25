"""Unit conversion for the دستة/قطعة stock model (DEC-20, RULE-UOM, DEC-183).

Stock is counted in قطعة (pieces). Buying, selling and prices are in دستة
(1 دستة = 12 قطعة, DEC-20). Sales and purchases are entered in whole dozens;
piece-level quantities (returns, counts, adjustments) use قطعة. Never assume a
quantity is in pieces without checking its UOM.
"""

import re
from decimal import Decimal, InvalidOperation

PCS_PER_DOZEN = 12

# DEC-183: canonical UOM names are Arabic. Legacy ERPNext English names
# (Dozen/Nos) remain accepted as aliases for existing records and imports.
UOM_DOZEN = "دستة"
UOM_PIECE = "قطعة"

# Source names of the legacy ERPNext UOM records migrated by
# infra/erpnext-config/migrate_uom_arabic.py (DEC-183).
LEGACY_UOM_RENAMES = {"Dozen": UOM_DOZEN, "Nos": UOM_PIECE}

DOZEN_ALIASES = frozenset({"دستة", "دزينة", "dozen", "doz"})
PIECE_ALIASES = frozenset({"قطعة", "nos", "no", "piece", "pieces", "pcs"})


# Telegram channel username rules (DEC-183 review): 5-32 characters, starts
# with a letter, then letters/digits with single underscores that can never be
# leading, trailing or doubled. Used by the QR link builder and the Dukkan
# Guard settings validation so both agree on what is storable.
TELEGRAM_USERNAME_RE = re.compile(r"(?=.{5,32}$)[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*$")


def is_valid_telegram_username(username: object) -> bool:
    """True when ``username`` (optional leading @) is a valid Telegram username."""
    text = str(username or "").strip().lstrip("@").strip()
    return bool(text and TELEGRAM_USERNAME_RE.fullmatch(text))


def is_dozen_uom(uom: object) -> bool:
    """True when the UOM refers to a dozen (canonical Arabic or legacy)."""
    return str(uom or "").strip().lower() in DOZEN_ALIASES


def is_piece_uom(uom: object) -> bool:
    """True when the UOM refers to a piece (canonical Arabic or legacy)."""
    return str(uom or "").strip().lower() in PIECE_ALIASES


def canonical_uom(uom: object) -> str:
    """Return the canonical Arabic UOM name, preserving unknown values."""
    text = str(uom or "").strip()
    if is_dozen_uom(text):
        return UOM_DOZEN
    if is_piece_uom(text):
        return UOM_PIECE
    return text


class UomError(ValueError):
    """A quantity cannot be converted between دستة and قطعة."""


def dozen_to_pieces(dozens: Decimal | int | str) -> int:
    """Return whole pieces for a quantity given in Dozen."""
    value = _as_decimal(dozens)
    pieces = value * PCS_PER_DOZEN
    if pieces != pieces.to_integral_value():
        raise UomError(f"{value} Dozen is not a whole number of pieces")
    return int(pieces)


def pieces_to_dozen(pieces: Decimal | int | str) -> Decimal:
    """Return the Dozen value for a quantity given in pieces (exact division)."""
    return _as_decimal(pieces) / PCS_PER_DOZEN


def is_whole_dozen(dozens: Decimal | int | str) -> bool:
    """Say whether a quantity is a whole number of Dozen (RULE-UOM 2).

    Sales and purchases are entered in whole dozens (2, 3, ...), not 2.5.
    """
    value = _as_decimal(dozens)
    return value == value.to_integral_value()


def dozen_has_whole_pieces(dozens: Decimal | int | str) -> bool:
    """Say whether a Dozen quantity is a whole number of pieces.

    Used for piece-level work such as counts and returns, where 2.5 Dozen
    is 30 pieces and therefore valid.
    """
    value = _as_decimal(dozens) * PCS_PER_DOZEN
    return value == value.to_integral_value()


def _as_decimal(value: Decimal | int | str) -> Decimal:
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool):
        raise TypeError("a boolean is not a quantity")
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise UomError(f"{value!r} is not a decimal quantity") from exc
    else:
        raise TypeError("quantities must be Decimal, int or str, never float")
    if not result.is_finite():
        raise UomError("quantities must be finite")
    if result < 0:
        raise UomError("quantities cannot be negative")
    return result
