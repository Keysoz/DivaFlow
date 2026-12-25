"""License status and offline activation page (TASK-LIC-01).

Serves ``/dukkan-license``: the status a manager needs to see and the one field
where a new key is pasted. Every string is a ``_()`` key (Arabic primary, RTL),
and the page calls only the whitelisted ``dukkan_guard.api`` methods, so no core
code is touched.
"""

from __future__ import annotations

import frappe
from frappe import _

RTL_LANGS = ("ar", "he", "fa", "ur")
MANAGER_ROLES = frozenset({"System Manager"})


def _is_manager() -> bool:
	return bool(MANAGER_ROLES.intersection(frappe.get_roles()))


def _state_labels() -> dict[str, str]:
	return {
		"not_started": _("Not started"),
		"trial": _("Trial"),
		"active": _("Active"),
		"grace": _("Grace period"),
		"trial_expired": _("Expired"),
		"subscription_expired": _("Expired"),
		"invalid_key": _("Invalid key"),
		"clock_tamper": _("Clock tampering"),
	}


def get_context(context: dict) -> None:
	# The status changes with activation and the clock; never cache the page.
	context.no_cache = 1

	if frappe.session.user in (None, "Guest"):
		frappe.local.flags.redirect_location = "/login?redirect-to=/dukkan-license"
		raise frappe.Redirect

	requested = (frappe.form_dict.get("lang") or "").strip()
	if requested in ("ar", "en"):
		# Display only; it selects which translation catalog `_()` resolves.
		frappe.local.lang = requested

	from dukkan_guard.licensing import get_status

	status = get_status()
	lang = requested or frappe.local.lang or "en"
	context.lang_code = lang
	context.is_rtl = lang in RTL_LANGS
	context.is_manager = _is_manager()
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.status = status
	context.state_label = _state_labels().get(status.get("state", ""), status.get("state", ""))
	context.unlimited = _("Unlimited")
	context.limits = status.get("limits") or {}
