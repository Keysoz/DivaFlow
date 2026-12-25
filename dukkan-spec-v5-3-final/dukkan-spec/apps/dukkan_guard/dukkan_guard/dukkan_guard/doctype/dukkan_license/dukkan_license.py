"""Dukkan License single: stores the verified offline key (TASK-LIC-01).

The fields are read-only in the form; ``dukkan_guard.licensing.activate`` is the
only writer, so every key passes Ed25519 verification and the installation-ID
check before it is stored.
"""

from __future__ import annotations

from frappe.model.document import Document


class DukkanLicense(Document):
	pass
