"""Item identity rules (DEC-145): internal ID vs repeatable catalog code.

The employee-facing catalog code (``custom_catalog_code``) may repeat across
Items; the ERPNext document name (``item_code``) stays unique forever and is
generated as ``DIV-ITEM-.#####`` by ``dukkan_guard``. These helpers are pure so
every caller (Desk dialogs, POS patch, imports, Product Info) shares one
definition of "generated ID", "legacy code worth keeping" and "unambiguous
catalog match". Nothing here touches Frappe.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

INTERNAL_ITEM_PREFIX = "DIV-ITEM-."
INTERNAL_ITEM_DIGITS = 5

_INTERNAL_ID_RE = re.compile(r"^DIV-ITEM-\.(\d{5,})$")
_POS_GENERATED_RE = re.compile(r"^POS-ITEM-\.\d+$")


def format_internal_item_id(number: int) -> str:
    """Render a sequence number as ``DIV-ITEM-.00001`` (widens past 99999)."""
    if number <= 0:
        raise ValueError("Internal item ID number must be positive")
    return f"{INTERNAL_ITEM_PREFIX}{number:0{INTERNAL_ITEM_DIGITS}d}"


def parse_internal_item_id(value: object) -> int | None:
    """Sequence number of a generated internal ID, else None."""
    match = _INTERNAL_ID_RE.match(str(value or "").strip())
    return int(match.group(1)) if match else None


def is_internal_item_id(value: object) -> bool:
    return parse_internal_item_id(value) is not None


def is_generated_item_code(value: object) -> bool:
    """True for IDs minted by a generator (ours or POS Next's legacy series).

    Such codes were never typed by an employee as a catalog code, so they are
    not captured into ``custom_catalog_code`` during migration.
    """
    text = str(value or "").strip()
    return bool(_INTERNAL_ID_RE.match(text) or _POS_GENERATED_RE.match(text))


def legacy_catalog_candidate(value: object) -> str:
    """Catalog code to keep from a pre-DEC-145 ``item_code``, or "".

    A code an employee typed before internal IDs existed (e.g. ``RD-122``)
    stays available as the catalog code; generated codes yield "".
    """
    text = str(value or "").strip()
    return "" if not text or is_generated_item_code(text) else text


def pick_catalog_match(names: Sequence[str]) -> str | None:
    """The single Item name for a catalog code, or None when 0 or 2+ match.

    An ambiguous catalog code must never auto-select the first Item: callers
    show every match and let the employee pick.
    """
    unique = list(dict.fromkeys(str(name) for name in names if name))
    return unique[0] if len(unique) == 1 else None


def display_item_code(catalog_code: object, internal_id: object) -> str:
    """Code shown to employees: catalog code first, internal ID as fallback."""
    return str(catalog_code or "").strip() or str(internal_id or "").strip()
