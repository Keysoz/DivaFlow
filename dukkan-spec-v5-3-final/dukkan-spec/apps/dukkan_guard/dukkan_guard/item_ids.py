"""Automatic internal Item IDs (DEC-145).

The document name (``item_code``) stays the unique, never-renamed identifier
every transaction references, but employees no longer invent it: new Items
are named ``DIV-ITEM-.#####`` here, in a ``before_naming`` hook that runs
before ERPNext's ``Item.autoname()``. The repetitive employee code lives in
``custom_catalog_code`` and may repeat. Existing documents are never renamed.

ERPNext's own naming-series parser would drop the literal dot in
``DIV-ITEM-.#####`` (and switching ``Stock Settings.item_naming_by`` rewrites
the ``item_code`` property setters), so the sequence is drawn from the same
``tabSeries`` counter with ``frappe.model.naming.getseries`` and formatted by
the pure rule in ``rules_engine.item_identity``.
"""

from __future__ import annotations

from typing import Any

import frappe  # type: ignore[import-not-found]
from frappe.model.naming import getseries  # type: ignore[import-not-found]
from rules_engine.item_identity import (
	INTERNAL_ITEM_DIGITS,
	INTERNAL_ITEM_PREFIX,
	format_internal_item_id,
	is_internal_item_id,
	legacy_catalog_candidate,
)

_LEGACY_PREDICATE = (
	"ifnull(custom_catalog_code, '') = '' "
	"and ifnull(item_code, '') <> '' "
	"and item_code not like %s and item_code not like %s"
)
_GENERATED_PATTERNS = (f"{INTERNAL_ITEM_PREFIX}%", "POS-ITEM-.%")


def next_internal_item_id() -> str:
	"""Next free ``DIV-ITEM-.#####`` ID from the shared Series counter."""
	while True:
		number = int(getseries(INTERNAL_ITEM_PREFIX, INTERNAL_ITEM_DIGITS))
		candidate = format_internal_item_id(number)
		if not frappe.db.exists("Item", candidate):
			return candidate


def assign_internal_item_id(doc: Any, method: str | None = None) -> None:
	"""``Item.before_naming`` hook: mint the internal ID, keep typed codes.

		A code typed before DEC-145 (any creation path, including a stale dialog
	or a legacy import template) is preserved as ``custom_catalog_code`` when
	that field is blank; generated codes (``DIV-ITEM-.…``, POS Next's old
	``POS-ITEM-.…``) are never captured. Variants keep ERPNext's variant naming.
	An explicitly supplied free ``DIV-ITEM-.…`` ID (restore/import) is honoured.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if str(doc.get("variant_of") or "").strip():
		return

	current = str(doc.get("item_code") or "").strip()
	if is_internal_item_id(current) and not frappe.db.exists("Item", current):
		doc.item_code = current
		return

	if not str(doc.get("custom_catalog_code") or "").strip() and doc.meta.has_field("custom_catalog_code"):
		candidate = legacy_catalog_candidate(current)
		if candidate:
			doc.custom_catalog_code = candidate

	doc.item_code = next_internal_item_id()


def backfill_catalog_codes() -> int:
	"""Copy each legacy ``item_code`` into a blank ``custom_catalog_code``.

	One UPDATE, generated codes excluded, so a second run changes nothing.
	Returns how many Items were updated. Used by the DEC-145 patch.
	"""
	if not frappe.get_meta("Item").has_field("custom_catalog_code"):
		return 0
	updated = frappe.db.sql(  # type: ignore[no-any-return]
		f"SELECT COUNT(*) FROM `tabItem` WHERE {_LEGACY_PREDICATE}",
		_GENERATED_PATTERNS,
	)[0][0]
	if updated:
		frappe.db.sql(
			f"UPDATE `tabItem` SET custom_catalog_code = item_code WHERE {_LEGACY_PREDICATE}",
			_GENERATED_PATTERNS,
		)
	return int(updated)
