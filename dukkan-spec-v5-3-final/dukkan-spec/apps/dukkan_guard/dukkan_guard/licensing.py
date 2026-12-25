"""Offline licensing for Dukkan (TASK-LIC-01).

The site never calls the internet. A license key is a signed JSON payload bound
to this installation's ID; the vendor issues it from the private key, the site
verifies it with the embedded public key. Trial, subscription and grace rules
live in :mod:`rules_engine.licensing` so the vendor CLI and the site agree.

This module owns only the Frappe-facing parts:

* the installation ID (kept in ``site_config.json``),
* Ed25519 verification (``cryptography``, shipped with Frappe),
* the ``Dukkan License`` single that stores the key,
* the status the API and the pages read,
* the :func:`enforce_before_request` gate that makes Dukkan features read-only
  after the grace window while leaving ERPNext core untouched (AGENTS.md
  section 2: Dukkan-only enforcement keeps the GPL boundary intact).
"""

from __future__ import annotations

import json
import secrets
from datetime import date, datetime, timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime, today
from rules_engine import licensing as rules
from rules_engine.clock import cairo_date

# The vendor public key is safe to ship; the matching private key is never in
# the repository (see docs/30-licensing.md). Rotating the pair means issuing new
# keys and rebuilding the image.
PUBLIC_KEY_HEX = "e3e04cbcf97b40290d5940d3726b6f39977e96550f00e699564e71f810b650b9"

INSTALLATION_ID_KEY = "dukkan_installation_id"
STATUS_CACHE_KEY = "dukkan_guard:license_status"
STATUS_CACHE_TTL_SECONDS = 60
LICENSE_DOCTYPE = "Dukkan License"
MANAGER_ROLES = frozenset({"System Manager"})

# Paths that must keep working after the license lapses: login, static files,
# the license page itself and the wizard. Everything else under the Dukkan
# namespaces becomes read-only. Frappe and ERPNext are deliberately not here.
_ALWAYS_ALLOWED_PREFIXES = (
	"/assets/",
	"/files/",
	"/private/files/",
	"/api/method/frappe.",
	"/api/method/erpnext.",
	"/api/method/login",
	"/api/method/logout",
	"/api/method/ping",
	"/login",
	"/update-password",
	"/dukkan-license",
	"/dukkan-setup",
)
_ALWAYS_ALLOWED_DUKKAN_METHODS = (
	"dukkan_guard.api.get_license_status",
	"dukkan_guard.api.get_installation_id",
	"dukkan_guard.api.activate_license",
	"dukkan_guard.api.get_company_profile",
	"dukkan_guard.api.update_company_profile",
	"dukkan_guard.api.get_setup_token",
	"dukkan_guard.api.verify_setup_token",
	"dukkan_guard.api.complete_setup",
	"dukkan_guard.api.get_setup_status",
	"dukkan_guard.api.retry_setup_configuration",
)
# Dukkan entry points that are blocked when the license is read-only.
_BLOCKED_PREFIXES = (
	"/pos",
	"/api/method/pos_next.",
	"/api/method/dukkan_guard.",
	"/api/method/custom_reports.",
	"/api/method/dukkan_desk.",
)


# --- installation identity ---------------------------------------------------


def installation_id() -> str:
	"""This site's stable license identity (created once, then stored)."""
	existing = frappe.conf.get(INSTALLATION_ID_KEY)
	if existing:
		return str(existing)
	value = secrets.token_hex(16)
	from frappe.installer import update_site_config

	update_site_config(INSTALLATION_ID_KEY, value)
	frappe.db.commit()
	return value


# --- signature verification --------------------------------------------------


def _verify_key_text(key_text: str, required_installation_id: str) -> tuple[dict | None, str]:
	"""Verify the signature and the payload; return ``(payload, error)``."""
	try:
		payload, signature = rules.decode_key(key_text)
	except ValueError as exc:
		return None, str(exc)

	try:
		from cryptography.exceptions import InvalidSignature
		from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
	except ImportError:
		return None, _("The licensing library is missing on this server.")

	public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY_HEX))
	try:
		public_key.verify(signature, rules.canonical_payload(payload))
	except InvalidSignature:
		return None, _("The license signature is not valid.")
	except Exception as exc:  # malformed signature bytes, not a crash
		return None, _("The license could not be verified: {0}").format(exc)

	try:
		clean = rules.validate_payload(payload, required_installation_id=required_installation_id)
	except ValueError as exc:
		return None, str(exc)
	return clean, ""


# --- status ------------------------------------------------------------------


def _load_single():
	"""Return the single, or ``None`` if the doctype is not migrated yet."""
	try:
		return frappe.get_single(LICENSE_DOCTYPE)
	except frappe.DoesNotExistError:
		frappe.logger("dukkan_guard").warning("Dukkan License doctype is missing; run bench migrate.")
		return None


def _clock_tamper(single) -> bool:
	"""True when the system date moved more than a day behind the last heartbeat."""
	last_seen = single.get("last_seen") if single else None
	if not last_seen:
		return False
	try:
		seen = get_datetime(last_seen).date()
	except (TypeError, ValueError):
		return False
	return cairo_date() < seen - timedelta(days=1)


def _status_message(state: dict) -> str:
	reason = state.get("reason")
	days = state.get("days_left")
	if reason in (rules.REASON_TRIAL, rules.REASON_NOT_STARTED):
		return _("Trial: {0} days left").format(days)
	if reason == rules.REASON_ACTIVE:
		if state.get("lifetime"):
			return _("Licensed to {0} (perpetual)").format(state.get("customer", ""))
		return _("Licensed to {0} until {1}").format(
			state.get("customer", ""), state.get("subscription_ends_on", "")
		)
	if reason == rules.REASON_GRACE:
		return _("Subscription ended; renewal grace: {0} days left").format(days)
	if reason == rules.REASON_TRIAL_EXPIRED:
		return _("The trial has ended. Activate a license key to continue.")
	if reason == rules.REASON_SUBSCRIPTION_EXPIRED:
		return _("The subscription has ended. Dukkan features are read-only until you activate a new key.")
	if reason == rules.REASON_INVALID_KEY:
		return _("The license key is not valid for this installation.")
	if reason == rules.REASON_CLOCK_TAMPER:
		return _("The system clock moved backwards; Dukkan features are read-only until you activate a key.")
	return ""


def _show_banner(state: dict) -> bool:
	reason = state.get("reason")
	if reason == rules.REASON_TRIAL:
		return int(state.get("days_left") or 0) <= 14
	return reason in {
		rules.REASON_GRACE,
		rules.REASON_TRIAL_EXPIRED,
		rules.REASON_SUBSCRIPTION_EXPIRED,
		rules.REASON_INVALID_KEY,
		rules.REASON_CLOCK_TAMPER,
	}


def _compute_status() -> dict:
	install = installation_id()
	single = _load_single()
	if single is None:
		return {
			"installation_id": install,
			"state": rules.REASON_TRIAL,
			"reason": rules.REASON_NOT_STARTED,
			"read_only": False,
			"in_grace": False,
			"days_left": rules.TRIAL_DAYS,
			"trial_started_on": None,
			"trial_ends_on": None,
			"subscription_ends_on": None,
			"clock_tamper": False,
			"lifetime": False,
			"key_present": False,
			"key_valid": False,
			"error": "licensing_not_installed",
			"customer": "",
			"edition": "",
			"license_id": "",
			"features": [],
			"limits": {},
			"grace_days": rules.GRACE_DAYS,
			"show_banner": False,
		}

	key_text = str(single.get("license_key") or "").strip()
	key_present = bool(key_text)
	payload: dict | None = None
	error = ""
	if key_present:
		payload, error = _verify_key_text(key_text, install)

	trial_started = single.get("trial_started_on") or None
	if not key_present and not trial_started:
		single.trial_started_on = today()
		single.save(ignore_permissions=True)
		trial_started = single.trial_started_on

	state = rules.evaluate_license(
		today=today(),
		trial_started_on=trial_started,
		trial_days=rules.TRIAL_DAYS,
		subscription_until=(payload or {}).get("subscription_until"),
		grace_days=int((payload or {}).get("grace_days", rules.GRACE_DAYS)),
		key_present=key_present,
		key_valid=payload is not None,
		clock_tamper=_clock_tamper(single),
		lifetime=bool((payload or {}).get("lifetime", False)),
	)
	state.update(
		installation_id=install,
		key_present=key_present,
		key_valid=payload is not None,
		error=error,
		customer=(payload or {}).get("customer", ""),
		edition=(payload or {}).get("edition", ""),
		license_id=(payload or {}).get("license_id", ""),
		features=(payload or {}).get("features", []),
		limits=(payload or {}).get("limits", {}),
		grace_days=int((payload or {}).get("grace_days", rules.GRACE_DAYS)),
		trial_started_on=_iso(trial_started),
	)
	# The message reads the customer and the subscription date, so build it
	# after the payload fields are merged in. `message` and `action_label` are
	# deliberately not cached: they are localized per request, and one user's
	# language must never leak into another user's banner.
	state["show_banner"] = _show_banner(state)
	return state


def _iso(value) -> str | None:
	if not value:
		return None
	if isinstance(value, datetime):
		return value.date().isoformat()
	if isinstance(value, date):
		return value.isoformat()
	return str(value)[:10]


def get_status(use_cache: bool = True) -> dict:
	"""Return the current license state for the API, the pages and the gate."""
	status: dict
	if use_cache:
		cached = frappe.cache.get_value(STATUS_CACHE_KEY)
		if cached:
			status = dict(cached)
		else:
			status = _compute_status()
			frappe.cache.set_value(STATUS_CACHE_KEY, status, expires_in_sec=STATUS_CACHE_TTL_SECONDS)
	else:
		status = _compute_status()
		frappe.cache.set_value(STATUS_CACHE_KEY, status, expires_in_sec=STATUS_CACHE_TTL_SECONDS)

	# Localize on every call, after the cache: the cached part is language-free.
	result = dict(status)
	result["message"] = _status_message(result)
	result["action_label"] = _("Activate license")
	return result


def is_read_only() -> bool:
	return bool(get_status().get("read_only"))


# --- activation --------------------------------------------------------------


def _require_manager() -> None:
	if frappe.session.user in (None, "Guest"):
		frappe.throw(_("Please sign in first."), frappe.PermissionError)
	if not MANAGER_ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Only a System Manager can activate a license."), frappe.PermissionError)


def _audit(subject: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": subject,
			"user": frappe.session.user,
			"full_name": frappe.utils.get_fullname(frappe.session.user),
			"status": "Success",
		}
	).insert(ignore_permissions=True)


def activate(key_text: str) -> dict:
	"""Verify an offline key, store it, and return the new status.

	A key is bound to this installation's ID, so a key copied from another site
	is refused. Activation is a data change on a Dukkan-owned doctype only.
	"""
	_require_manager()
	key_text = str(key_text or "").strip()
	if not key_text:
		frappe.throw(_("Paste a license key first."), frappe.ValidationError)

	install = installation_id()
	payload, error = _verify_key_text(key_text, install)
	if payload is None:
		frappe.throw(_("This license key cannot be activated: {0}").format(error), frappe.ValidationError)

	single = _load_single()
	if single is None:
		frappe.throw(
			_("Licensing is not installed on this site yet. Run bench migrate and try again."),
			frappe.ValidationError,
		)

	single.license_key = key_text
	single.installation_id = install
	single.license_id = payload["license_id"]
	single.customer = payload["customer"]
	single.edition = payload["edition"].title()
	single.issued_on = payload["issued"]
	single.subscription_until = payload["subscription_until"]
	single.lifetime = 1 if payload.get("lifetime") else 0
	single.grace_days = payload["grace_days"]
	single.features_json = json.dumps(payload["features"], ensure_ascii=False, indent=1)
	single.limits_json = json.dumps(payload["limits"], sort_keys=True, indent=1)
	single.activated_on = now_datetime()
	single.last_seen = now_datetime()
	single.save(ignore_permissions=True)
	_audit(_("Dukkan license activated: {0}").format(payload["license_id"]))
	frappe.db.commit()
	frappe.cache.delete_value(STATUS_CACHE_KEY)
	status = get_status(use_cache=False)
	# Store the computed state without re-saving the stale in-memory doc.
	frappe.db.set_single_value(LICENSE_DOCTYPE, "status", status.get("state"))
	return status


# --- enforcement -------------------------------------------------------------


def require_active() -> None:
	"""Raise when the license is past its grace window (used by Dukkan writes)."""
	if is_read_only():
		frappe.throw(
			_("Your Dukkan subscription has ended. Open /dukkan-license to activate a new key."),
			frappe.PermissionError,
		)


def _is_allowed(path: str) -> bool:
	if path.startswith(_ALWAYS_ALLOWED_PREFIXES):
		return True
	for method in _ALWAYS_ALLOWED_DUKKAN_METHODS:
		if path == f"/api/method/{method}":
			return True
	return False


def enforce_before_request() -> None:
	"""Make Dukkan surfaces read-only after grace, without touching ERPNext core.

	Runs on every HTTP request, so it is deliberately cheap: one cached status
	read. Guests and the license/setup/login pages are always allowed; Frappe
	and ERPNext calls are always allowed. Unexpected errors are logged and the
	request is allowed through, so a licensing bug can never lock the owner out
	of their own ERPNext.
	"""
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", "") if request else ""
	if not path or _is_allowed(path):
		return
	if frappe.session.user in (None, "Guest"):
		return
	try:
		if not is_read_only():
			return
	except Exception:
		frappe.log_error(title="Dukkan license check", message=frappe.get_traceback())
		return
	if path.startswith(_BLOCKED_PREFIXES):
		frappe.throw(
			_("Your Dukkan subscription has ended. Open /dukkan-license to activate a new key."),
			frappe.PermissionError,
		)


# --- scheduler ---------------------------------------------------------------


def daily() -> None:
	"""Record a heartbeat and refresh the stored status once a day."""
	single = _load_single()
	if single is None:
		return
	single.last_seen = now_datetime()
	single.save(ignore_permissions=True)
	frappe.db.commit()
	frappe.cache.delete_value(STATUS_CACHE_KEY)
	status = get_status(use_cache=False)
	# A direct field write avoids re-saving a stale document, which would undo a
	# trial_started_on that the status read may have just set.
	frappe.db.set_single_value(LICENSE_DOCTYPE, "status", status.get("state"))
	frappe.db.commit()
