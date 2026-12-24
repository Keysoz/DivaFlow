"""Backup Center page route (TASK-E-17 Phase 5).

This module provides the route for the Backup Center page, which allows users to
manage backups, restore data, and configure backup settings.
"""

from __future__ import annotations

import frappe  # type: ignore[import-not-found]
from frappe import _


def backup_center_page() -> dict:
	"""Backup Center page route.

	Returns the page configuration for the Backup Center, including the JavaScript
	file and the page title.
	"""
	return {
		"title": _("Backup Center"),
		"route": "/desk/dukkan-backup-center",
		"javascript": "/assets/dukkan_desk/js/dukkan_backup_center.js",
		"module": "Dukkan",
	}
