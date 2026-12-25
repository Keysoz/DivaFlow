"""Manager PIN approvals for discounts and price overrides (TASK-E-14a).

The PIN itself is never stored in the repository or returned by the API. Only a
PBKDF2-HMAC-SHA256 hash and its salt are stored in Dukkan Guard Settings; the PIN
is read from the environment when the site is seeded/rotated.

PROD-19..PROD-26: the same module carries the company profile endpoints and the
one-time setup token used by the first-run wizard. Every write here is a data
change only; no core code is modified.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets

import frappe
from frappe import _
from frappe.utils import add_to_date, get_fullname, now_datetime, validate_email_address

PIN_ITERATIONS = 260000
MAX_ATTEMPTS = 5
ATTEMPT_WINDOW_SECONDS = 300

SETUP_TOKEN_CACHE_KEY = "dukkan_guard:setup_token_hash"
SETUP_TOKEN_TTL_SECONDS = 3600
SETUP_ROLES = frozenset({"System Manager"})

MAX_LOGO_BYTES = 2 * 1024 * 1024
LOGO_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))
ABBR_PATTERN = re.compile(r"^[A-Z0-9]{1,8}$")

# A company that owns any submitted document is frozen for name and abbreviation.
TRANSACTION_DOCTYPES = (
	"Sales Invoice",
	"Purchase Invoice",
	"Delivery Note",
	"Purchase Receipt",
	"Stock Entry",
	"Payment Entry",
	"Journal Entry",
	"GL Entry",
)

PROFILE_TEXT_FIELDS = {
	"phone": "phone_no",
	"email": "email",
	"website": "website",
	"tax_id": "tax_id",
	"description": "company_description",
}


def hash_pin(pin: str, salt_hex: str, iterations: int = PIN_ITERATIONS) -> str:
	safe_iterations = max(int(iterations or PIN_ITERATIONS), PIN_ITERATIONS)
	return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), safe_iterations).hex()


def _attempts_key() -> str:
	return f"dukkan_guard:pin_attempts:{frappe.session.user}"


def _too_many_attempts() -> bool:
	attempts = int(frappe.cache.get(_attempts_key()) or 0)
	return attempts >= MAX_ATTEMPTS


def _record_failure() -> None:
	key = _attempts_key()
	attempts = int(frappe.cache.get(key) or 0) + 1
	frappe.cache.set(key, attempts, ex=ATTEMPT_WINDOW_SECONDS)


def _verify_pin(pin: str) -> None:
	settings = frappe.get_single("Dukkan Guard Settings")
	if not settings.manager_pin_hash or not settings.manager_pin_salt:
		frappe.throw(
			_("Manager PIN is not configured. Set it with the Dukkan Guard seed script."),
			frappe.PermissionError,
		)
	try:
		bytes.fromhex(settings.manager_pin_salt)
	except ValueError:
		frappe.throw(
			_("Manager PIN salt is malformed; re-run the Dukkan Guard seed script."),
			frappe.PermissionError,
		)
	if _too_many_attempts():
		frappe.throw(
			_("Too many PIN attempts. Try again in a few minutes."),
			frappe.PermissionError,
		)
	actual = hash_pin(
		str(pin), settings.manager_pin_salt, int(settings.manager_pin_iterations or PIN_ITERATIONS)
	)
	if not hmac.compare_digest(actual, settings.manager_pin_hash):
		_record_failure()
		frappe.throw(_("Invalid manager PIN."), frappe.PermissionError)
	frappe.cache.delete(_attempts_key())


@frappe.whitelist()
def approve_discount(
	pin: str,
	reason: str,
	discount_percent: float,
	amount: float,
	voucher_doctype: str = "Sales Invoice",
	voucher_name: str | None = None,
) -> dict[str, str]:
	"""Verify the manager PIN and issue a short-lived, single-use approval token."""
	if len(str(pin)) < 6:
		frappe.throw(_("The manager PIN must be at least 6 characters."), frappe.PermissionError)
	if voucher_doctype != "Sales Invoice":
		frappe.throw(_("Only Sales Invoice approvals are supported."), frappe.ValidationError)
	_verify_pin(pin)
	token = secrets.token_urlsafe(24)
	token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
	expires_at = add_to_date(now_datetime(), minutes=10)
	approval = frappe.get_doc(
		{
			"doctype": "Dukkan Override Approval",
			"token_hash": token_hash,
			"user": frappe.session.user,
			"voucher_doctype": voucher_doctype,
			"voucher_name": voucher_name,
			"discount_percent": discount_percent,
			"amount": amount,
			"reason": reason,
			"approved_by": "Administrator",
			"approval_method": "Manager PIN",
			"expires_at": expires_at,
			"status": "Pending",
		}
	)
	approval.insert(ignore_permissions=True)
	return {"token": token, "expires_at": str(expires_at), "name": approval.name}


@frappe.whitelist()
def qr_svg(text: str) -> str:
	"""Return an inline SVG QR code for API clients (print formats use the Jinja method)."""
	from dukkan_guard.jinja_methods import qr_svg as render_qr

	return render_qr(text)


@frappe.whitelist()
def verify_manager_pin(pin: str) -> dict[str, str]:
	"""Check the manager PIN without issuing a discount approval."""
	_verify_pin(pin)
	return {"status": "ok"}


@frappe.whitelist()
def set_manager_pin(pin: str) -> dict[str, str]:
	"""Set or replace the manager PIN (System Manager only).

	Salt and PBKDF2 hash only are stored; the PIN itself is never persisted
	or returned. This lets the owner set the PIN from the first-run
	checklist instead of a seed script.
	"""
	_require_system_manager()
	if len(str(pin)) < 6:
		frappe.throw(_("The manager PIN must be at least 6 characters."), frappe.ValidationError)
	salt_hex = secrets.token_hex(16)
	settings = frappe.get_single("Dukkan Guard Settings")
	settings.manager_pin_salt = salt_hex
	settings.manager_pin_iterations = PIN_ITERATIONS
	settings.manager_pin_hash = hash_pin(str(pin), salt_hex, PIN_ITERATIONS)
	settings.save(ignore_permissions=True)
	_audit(_("Manager PIN was set by {0}").format(frappe.session.user))
	frappe.db.commit()
	return {"status": "ok"}


# --- Company profile (PROD-19) -------------------------------------------------


def _require_system_manager() -> None:
	if frappe.session.user in (None, "Guest"):
		frappe.throw(_("Please sign in first."), frappe.PermissionError)
	if not SETUP_ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Only a System Manager can change the company profile."), frappe.PermissionError)


def _default_company() -> str:
	name = frappe.db.get_single_value("Global Defaults", "default_company")
	if not name:
		frappe.throw(
			_("No default company is configured. Finish the setup wizard first."),
			frappe.ValidationError,
		)
	return str(name)


def _has_transactions(company: str) -> bool:
	for doctype in TRANSACTION_DOCTYPES:
		if frappe.db.exists(doctype, {"company": company, "docstatus": 1}):
			return True
	return False


def _abbr_locked(company: str) -> bool:
	"""The abbreviation names every warehouse, so it is locked once one exists."""
	return bool(frappe.db.exists("Warehouse", {"company": company}))


def _billing_address_name(company: str) -> str | None:
	candidates = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Company", "link_name": company},
		pluck="parent",
	)
	if not candidates:
		return None
	primary = frappe.get_all(
		"Address",
		filters={"name": ["in", candidates], "is_primary_address": 1, "address_type": "Billing"},
		pluck="name",
	)
	return (primary or candidates)[0]


def _as_dict(value: str | dict | None, label: str) -> dict:
	if value is None:
		return {}
	if isinstance(value, dict):
		return value
	try:
		parsed = json.loads(value)
	except (TypeError, ValueError):
		frappe.throw(_("{0} must be a JSON object.").format(label), frappe.ValidationError)
	if not isinstance(parsed, dict):
		frappe.throw(_("{0} must be a JSON object.").format(label), frappe.ValidationError)
	return parsed


def _empty_profile() -> dict:
	"""A fresh site has no Company yet; the wizard creates it."""
	return {
		"name": "",
		"company_name": "",
		"abbr": "",
		"logo": None,
		"phone": "",
		"email": "",
		"website": "",
		"tax_id": "",
		"description": "",
		"country": "Egypt",
		"currency": "EGP",
		"address": None,
		"can_change_name": True,
		"can_change_abbr": True,
		"setup_complete": _setup_complete(),
	}


@frappe.whitelist()
def get_company_profile() -> dict:
	"""Return the editable company profile for the wizard and the profile screen."""
	_require_system_manager()
	name = frappe.db.get_single_value("Global Defaults", "default_company")
	if not name or not frappe.db.exists("Company", str(name)):
		return _empty_profile()
	company = frappe.get_doc("Company", str(name))
	address_name = _billing_address_name(company.name)
	address = frappe.get_doc("Address", address_name) if address_name else None
	has_transactions = _has_transactions(company.name)
	return {
		"name": company.name,
		"company_name": company.company_name,
		"abbr": company.abbr,
		"logo": company.company_logo or None,
		"phone": company.phone_no or "",
		"email": company.email or "",
		"website": company.website or "",
		"tax_id": company.tax_id or "",
		"description": company.company_description or "",
		"country": company.country or "",
		"currency": company.default_currency or "",
		"address": {
			"address_line1": address.address_line1 or "",
			"address_line2": address.address_line2 or "",
			"city": address.city or "",
			"country": address.country or "",
		}
		if address
		else None,
		"can_change_name": not has_transactions,
		"can_change_abbr": not has_transactions and not _abbr_locked(company.name),
		"setup_complete": _setup_complete(),
	}


def _decode_logo(data_uri: str) -> tuple[bytes, str]:
	"""Return (content, extension) for a base64 data URI, checked by magic bytes."""
	if not isinstance(data_uri, str) or not data_uri.startswith("data:") or ";base64" not in data_uri:
		frappe.throw(_("The logo must be a base64 PNG or JPEG image."), frappe.ValidationError)
	payload = data_uri.split(",", 1)[1] if "," in data_uri else ""
	try:
		content = base64.b64decode(payload, validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("The logo could not be decoded."), frappe.ValidationError)
	if not content:
		frappe.throw(_("The logo file is empty."), frappe.ValidationError)
	if len(content) > MAX_LOGO_BYTES:
		frappe.throw(_("The logo must be smaller than 2 MB."), frappe.ValidationError)
	for signature, extension in LOGO_SIGNATURES:
		if content.startswith(signature):
			return content, extension
	frappe.throw(_("The logo must be a PNG or JPEG image."), frappe.ValidationError)
	raise AssertionError("unreachable")


def _attach_logo(company: str, content: bytes, extension: str) -> str:
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"company-logo.{extension}",
			"attached_to_doctype": "Company",
			"attached_to_name": company,
			"is_private": 0,
			"content": content,
		}
	)
	file_doc.insert(ignore_permissions=True)
	return file_doc.file_url


def _save_billing_address(company: frappe.Document, payload: dict) -> None:
	from rules_engine.options import EGYPT_CITIES

	address_name = _billing_address_name(company.name)
	address = frappe.get_doc("Address", address_name) if address_name else frappe.new_doc("Address")
	if not address_name:
		address.address_type = "Billing"
		address.is_primary_address = 1
		address.append("links", {"link_doctype": "Company", "link_name": company.name})
	for field in ("address_line1", "address_line2"):
		if field in payload:
			setattr(address, field, str(payload.get(field) or "").strip())
	if "city" in payload:
		city = str(payload.get("city") or "").strip()
		# Keep an existing saved value editable; new values come from the
		# governed Egyptian city select list.
		if city and city != address.city and city not in EGYPT_CITIES:
			frappe.throw(_("Select a valid city."), frappe.ValidationError)
		address.city = city
	if "country" in payload:
		country = str(payload.get("country") or "").strip() or "Egypt"
		if not frappe.db.exists("Country", country):
			frappe.throw(_("Select a valid country."), frappe.ValidationError)
		address.country = country
	address.save()


@frappe.whitelist()
def update_company_profile(profile_data: str | dict | None = None) -> dict[str, str]:
	"""Update the company profile."""
	_require_system_manager()
	return _apply_company_profile(_as_dict(profile_data, _("Company profile")))


def _company_to_edit(payload: dict) -> frappe.Document:
	"""Return the site's company, creating it on a fresh site.

	ERPNext derives the chart of accounts and the default warehouse names from
	the abbreviation at Company creation, so the wizard must create the Company
	instead of renaming one that was seeded earlier.
	"""
	name = frappe.db.get_single_value("Global Defaults", "default_company")
	if name and frappe.db.exists("Company", str(name)):
		return frappe.get_doc("Company", str(name))

	company_name = str(payload.get("company_name") or "").strip()
	abbr = str(payload.get("abbr") or "").strip().upper()
	if not company_name:
		frappe.throw(_("Company Name is required."), frappe.ValidationError)
	if not ABBR_PATTERN.match(abbr):
		frappe.throw(
			_("The abbreviation must be 1 to 8 uppercase letters or digits."),
			frappe.ValidationError,
		)
	address = payload.get("address") if isinstance(payload.get("address"), dict) else {}
	country = str(payload.get("country") or (address or {}).get("country") or "Egypt")
	# A bare site lacks ERPNext's setup fixtures and language defaults; the
	# standard setup wizard normally installs them before creating the Company.
	from frappe.translate import print_language

	from dukkan_guard.setup import ensure_erpnext_fixtures, ensure_site_defaults

	ensure_site_defaults()
	ensure_erpnext_fixtures()
	company = frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": company_name,
			"abbr": abbr,
			"country": country,
			"default_currency": str(payload.get("currency") or "EGP"),
			"create_chart_of_accounts_based_on": "Standard Template",
			"chart_of_accounts": "Standard",
		}
	)
	# ERPNext translates the Standard chart of accounts and the default
	# warehouse names through _() while the Company is inserted. The declarative
	# config in infra/erpnext-config expects the English base chart and adds the
	# Arabic accounts on top; the site UI stays Arabic.
	with print_language("en"):
		company.insert()
	frappe.db.set_single_value("Global Defaults", "default_company", company.name)
	return company


def _apply_company_profile(payload: dict) -> dict[str, str]:
	"""Write the profile fields.

	The name and abbreviation freeze once the company owns a submitted document.
	The abbreviation additionally freezes once a warehouse exists, because
	warehouse names embed it. Everything else stays editable forever.
	"""
	company = _company_to_edit(payload)
	has_transactions = _has_transactions(company.name)

	new_name = str(payload.get("company_name") or "").strip()
	if new_name and new_name != company.company_name:
		if has_transactions:
			frappe.throw(
				_("The company name cannot change after the first transaction."),
				frappe.ValidationError,
			)
		company.company_name = new_name

	new_abbr = str(payload.get("abbr") or "").strip().upper()
	if new_abbr and new_abbr != company.abbr:
		if has_transactions:
			frappe.throw(
				_("The company abbreviation cannot change after the first transaction."),
				frappe.ValidationError,
			)
		if _abbr_locked(company.name):
			frappe.throw(
				_("The abbreviation cannot change because warehouses already use it."),
				frappe.ValidationError,
			)
		if not ABBR_PATTERN.match(new_abbr):
			frappe.throw(
				_("The abbreviation must be 1 to 8 uppercase letters or digits."),
				frappe.ValidationError,
			)
		company.abbr = new_abbr

	for key, fieldname in PROFILE_TEXT_FIELDS.items():
		if key not in payload:
			continue
		value = str(payload.get(key) or "").strip()
		if fieldname == "email" and value:
			validate_email_address(value, throw=True)
		setattr(company, fieldname, value)

	logo = payload.get("logo")
	if logo:
		content, extension = _decode_logo(str(logo))
		company.company_logo = _attach_logo(company.name, content, extension)
		# DEC-95: the Desk navbar reads app_logo, which must be the public copy.
		frappe.db.set_single_value("Navbar Settings", "app_logo", company.company_logo)

	address_payload = payload.get("address")
	if isinstance(address_payload, dict):
		_save_billing_address(company, address_payload)

	company.save()
	return {
		"status": "ok",
		"name": company.name,
		"company_name": company.company_name,
		"abbr": company.abbr,
	}


# --- First-run setup token (PROD-23, PROD-26) ----------------------------------


def _setup_complete() -> bool:
	"""Frappe v16 reads Installed Application first (DEC-168).

	Fall back to the single only on a build that has no ``is_setup_complete``
	helper; ``mark_setup_complete()`` always writes both.
	"""
	is_setup_complete = getattr(frappe, "is_setup_complete", None)
	if callable(is_setup_complete):
		return bool(is_setup_complete())
	return bool(frappe.db.get_single_value("System Settings", "setup_complete"))


def _token_digest(token: str) -> str:
	return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _audit(subject: str) -> None:
	# Activity Log.operation only allows Login/Logout/Impersonate, so the action
	# is carried by the subject and the status stays Success.
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": subject,
			"user": frappe.session.user,
			"full_name": get_fullname(frappe.session.user),
			"status": "Success",
		}
	).insert(ignore_permissions=True)


@frappe.whitelist()
def get_setup_token() -> dict:
	"""Issue a short-lived, single-use token for the first-run wizard."""
	_require_system_manager()
	if _setup_complete():
		frappe.throw(_("Setup is already complete."), frappe.PermissionError)
	token = secrets.token_urlsafe(32)
	frappe.cache.set_value(
		SETUP_TOKEN_CACHE_KEY,
		_token_digest(token),
		expires_in_sec=SETUP_TOKEN_TTL_SECONDS,
	)
	return {"token": token, "expires_in_seconds": SETUP_TOKEN_TTL_SECONDS}


@frappe.whitelist()
def verify_setup_token(token: str) -> dict:
	"""Check the setup token without consuming it."""
	_require_system_manager()
	stored = frappe.cache.get_value(SETUP_TOKEN_CACHE_KEY)
	if not stored or not hmac.compare_digest(str(stored), _token_digest(token)):
		frappe.throw(
			_("The setup token is invalid or has expired."),
			frappe.PermissionError,
		)
	return {"status": "ok"}


@frappe.whitelist()
def complete_setup(token: str, profile_data: str | dict | None = None) -> dict:
	"""Consume the setup token, save the profile, and start the configuration.

	The token is verified before any write. Saving the Company clears Frappe's
	cache, which would wipe the token mid-request if the order were reversed.
	The full ERPNext configuration is applied by an RQ worker afterwards: it
	takes minutes and must not block the wizard request.
	"""
	_require_system_manager()
	verify_setup_token(token)
	if profile_data is None:
		company = frappe.get_doc("Company", _default_company())
		result = {
			"status": "ok",
			"name": company.name,
			"company_name": company.company_name,
			"abbr": company.abbr,
		}
	else:
		result = _apply_company_profile(_as_dict(profile_data, _("Company profile")))
	frappe.db.set_single_value("System Settings", "setup_complete", 1)
	from dukkan_guard.setup import mark_setup_complete

	# DEC-168: Frappe v16 reads Installed Application.is_setup_complete, so
	# setting the single alone sent /app to ERPNext's own setup wizard.
	mark_setup_complete()
	_audit(_("Dukkan setup completed by {0}").format(frappe.session.user))
	frappe.db.commit()
	# Cache writes are not transactional: only burn the token once the row is committed.
	frappe.cache.delete_value(SETUP_TOKEN_CACHE_KEY)
	from dukkan_guard.setup import SETUP_JOB_ID, _set_status

	_set_status("queued", step="config")
	try:
		job = frappe.enqueue(
			"dukkan_guard.setup.apply_configuration",
			queue="long",
			company=result["name"],
			abbr=result["abbr"],
			timeout=1800,
			# A stable id lets the wizard's poll re-queue a dropped job without
			# stacking duplicates (DEC-164).
			job_id=SETUP_JOB_ID,
			deduplicate=True,
		)
		_set_status("queued", step="config", job_id=str(getattr(job, "id", "") or ""))
		config_status = "queued"
	except Exception as exc:  # Redis down: the owner can retry from the page.
		_set_status("failed", str(exc), step="enqueue")
		frappe.log_error(title="Dukkan setup enqueue", message=str(exc))
		config_status = "failed"
	return {"status": "ok", "config": config_status}


@frappe.whitelist()
def get_setup_status() -> dict:
	"""Progress of the post-wizard configuration, polled by the wizard page.

	A job that never reached a worker is re-queued here, so the page recovers
	on its own instead of waiting on a status that will never change.
	"""
	_require_system_manager()
	from dukkan_guard.setup import get_config_status, recover_stuck_configuration

	state = get_config_status()
	if _setup_complete():
		state = recover_stuck_configuration(state)
	return {"setup_complete": _setup_complete(), "config": state}


@frappe.whitelist()
def retry_setup_configuration() -> dict:
	"""Queue the configuration again after a failure."""
	_require_system_manager()
	from dukkan_guard.setup import SETUP_JOB_ID, _set_status

	company = frappe.get_doc("Company", _default_company())
	_set_status("queued", step="config")
	frappe.enqueue(
		"dukkan_guard.setup.apply_configuration",
		queue="long",
		company=company.name,
		abbr=company.abbr,
		timeout=1800,
		job_id=SETUP_JOB_ID,
		deduplicate=True,
	)
	return {"status": "queued"}


@frappe.whitelist()
def repair_layout() -> dict:
	"""Apply the desk layout only; the wizard's fast repair button.

	Runs in the web request: ``apply_desk.py`` writes a few dozen records, so
	it finishes well inside the proxy timeout, unlike the full configuration.
	"""
	_require_system_manager()
	from dukkan_guard.setup import repair_desk_layout_if_configured

	result = repair_desk_layout_if_configured()
	_audit(_("Dukkan desk layout repaired by {0}").format(frappe.session.user))
	return result


# --- First-run steps after setup (owner onboarding) ----------------------------

BOOTSTRAP_TOKEN_CACHE_KEY = "dukkan_guard:bootstrap_login_hash"
BOOTSTRAP_TOKEN_TTL_SECONDS = 600

CASHIER_ROLES = ("POSNext Cashier", "Nexus POS Manager", "Sales User")
COUNTER_POS_PROFILE = "Dukkan Counter"


def create_bootstrap_login_token() -> str:
	"""Mint a one-time bootstrap login token for the Windows installer.

	Not whitelisted: the installer calls it with ``bench execute`` inside the
	backend container, which already proves local administrator access. The
	token is stored hashed, expires in minutes, and is burned on first use
	by the /dukkan-bootstrap page, which logs in as Administrator and sends
	the owner straight to the setup wizard.
	"""
	token = secrets.token_urlsafe(32)
	frappe.cache.set_value(
		BOOTSTRAP_TOKEN_CACHE_KEY,
		_token_digest(token),
		expires_in_sec=BOOTSTRAP_TOKEN_TTL_SECONDS,
	)
	return token


def _consume_bootstrap_token(token: str) -> bool:
	"""Validate and burn a bootstrap login token; True only on first use."""
	stored = frappe.cache.get_value(BOOTSTRAP_TOKEN_CACHE_KEY)
	if not stored or not token or not hmac.compare_digest(str(stored), _token_digest(token)):
		return False
	frappe.cache.delete_value(BOOTSTRAP_TOKEN_CACHE_KEY)
	return True


@frappe.whitelist()
def get_onboarding_status() -> dict:
	"""State of the first-run checklist shown after the wizard configures."""
	_require_system_manager()
	from dukkan_guard.setup import get_config_status

	settings = frappe.get_single("Dukkan Guard Settings")
	cashier_parents = frappe.get_all(
		"Has Role",
		filters={"role": "POSNext Cashier", "parenttype": "User"},
		pluck="parent",
	)
	cashier_count = 0
	if cashier_parents:
		cashier_count = frappe.db.count(
			"User",
			{"enabled": 1, "name": ["in", [name for name in cashier_parents if name != "Administrator"]]},
		)
	pos_ready = bool(
		frappe.db.exists("POS Profile", COUNTER_POS_PROFILE)
		and frappe.db.exists("DocType", "POS Settings")
		and frappe.db.exists("POS Settings", {"pos_profile": COUNTER_POS_PROFILE, "enabled": 1})
	)
	license_active = False
	try:
		from dukkan_guard.licensing import get_status as get_license_status

		license_active = bool(get_license_status().get("key_valid"))
	except Exception:
		license_active = False
	return {
		"setup_complete": _setup_complete(),
		"config": get_config_status(),
		"manager_pin_set": bool(settings.manager_pin_hash and settings.manager_pin_salt),
		"cashier_count": cashier_count,
		"has_items": bool(frappe.db.exists("Item", {"disabled": 0})),
		"pos_ready": pos_ready,
		"license_active": license_active,
	}


@frappe.whitelist()
def add_cashier(full_name: str, email: str, password: str) -> dict:
	"""Create a cashier user and attach it to the Dukkan Counter POS Profile.

	System Manager only. Roles are the same package the config pipeline
	resolves for the counter, and the POS Profile User row is appended now
	— config re-runs only resolve roles at apply time, so a cashier added
	later would otherwise never see the profile.
	"""
	_require_system_manager()
	name = str(full_name or "").strip()
	mail = str(email or "").strip().lower()
	if not name:
		frappe.throw(_("Full name is required."), frappe.ValidationError)
	validate_email_address(mail, throw=True)
	if len(str(password or "")) < 8:
		frappe.throw(_("Password must be at least 8 characters."), frappe.ValidationError)
	if frappe.db.exists("User", mail):
		frappe.throw(_("A user with this email already exists."), frappe.ValidationError)
	if not frappe.db.exists("POS Profile", COUNTER_POS_PROFILE):
		frappe.throw(_("POS Profile is not configured yet."), frappe.ValidationError)

	parts = name.split(None, 1)
	user = frappe.new_doc("User")
	user.email = mail
	user.first_name = parts[0]
	if len(parts) > 1:
		user.last_name = parts[1]
	user.enabled = 1
	user.user_type = "System User"
	user.language = "ar"
	user.new_password = str(password)
	user.insert(ignore_permissions=True)
	user.add_roles(*CASHIER_ROLES)

	profile = frappe.get_doc("POS Profile", COUNTER_POS_PROFILE)
	rows = profile.get("applicable_for_users") or []
	if mail not in {row.get("user") for row in rows}:
		profile.append(
			"applicable_for_users",
			{"user": mail, "default": 0 if any(row.get("default") for row in rows) else 1},
		)
		profile.save(ignore_permissions=True)

	_audit(_("Cashier {0} was added by {1}").format(mail, frappe.session.user))
	frappe.db.commit()
	return {"status": "ok", "user": mail}


# --- Offline licensing (TASK-LIC-01) ------------------------------------------


@frappe.whitelist()
def get_license_status() -> dict:
	"""Current license state for the banner and the /dukkan-license page."""
	if frappe.session.user in (None, "Guest"):
		frappe.throw(_("Please sign in first."), frappe.PermissionError)
	from dukkan_guard.licensing import get_status

	return get_status()


@frappe.whitelist()
def get_installation_id() -> dict:
	"""The ID a customer sends to the vendor to receive a key."""
	if frappe.session.user in (None, "Guest"):
		frappe.throw(_("Please sign in first."), frappe.PermissionError)
	from dukkan_guard.licensing import installation_id

	return {"installation_id": installation_id()}


@frappe.whitelist()
def activate_license(key: str) -> dict:
	"""Verify and store an offline license key (System Manager only)."""
	from dukkan_guard.licensing import activate

	return activate(key)
