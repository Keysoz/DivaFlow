"""DEC-145: copy legacy Item codes into the new repeatable catalog code.

Existing Items keep their document names (internal IDs) untouched; the code
employees already know becomes ``custom_catalog_code``. Idempotent: rows
that already carry a catalog code, or a generated ID, are skipped.
"""

from __future__ import annotations

import frappe  # type: ignore[import-not-found]

from diva_guard.item_ids import backfill_catalog_codes


def execute() -> None:
	updated = backfill_catalog_codes()
	frappe.logger("diva_guard").info(
		"DEC-145 backfill: %s Item(s) copied to custom_catalog_code", updated
	)
