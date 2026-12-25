"""Per-app Desk settings pages (DEC-127).

Each Dukkan app gets one short-routed Desk page. Dukkan Guard exposes its existing
non-secret settings; Dukkan License and Telegram show status only; Dukkan,
Dukkan Reports and Product Info show read-only facts and links. Bot tokens, API
keys, the licence key and the manager PIN hash are never returned.

The page data is built here rather than in ``api.py`` so this feature has one
small, auditable surface.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, get_fullname
from rules_engine import is_valid_telegram_username

SETUP_ROLES = frozenset({"System Manager"})

# Only these fields may be written by the Dukkan Guard page. The manager PIN hash,
# salt and iteration count are deliberately absent: they are never displayed or
# editable from a Desk page.
GUARD_SETTINGS_FIELDS = (
	"enabled",
	"telegram_channel_username",
	"discount_cashier_limit_pct",
	"discount_manager_limit_pct",
	"enforce_moq",
	"enforce_price_list",
	"block_counter_credit",
	"enforce_reserved_stock",
)

LICENSE_STATE_LABELS = {
	"active": "Active",
	"trial": "Trial",
	"grace": "Grace",
	"subscription_expired": "Expired",
	"trial_expired": "Expired",
	"invalid_key": "Invalid key",
	"clock_tamper": "Clock tamper",
}


def _audit(subject: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": subject,
			"user": frappe.session.user,
			"full_name": get_fullname(frappe.session.user),
			"status": "Success",
		}
	).insert(ignore_permissions=True)


def _require_settings_editor() -> None:
	if frappe.session.user in (None, "Guest"):
		frappe.throw(_("Please sign in first."), frappe.PermissionError)
	if not SETUP_ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Only a System Manager can change Dukkan settings."), frappe.PermissionError)


def _fact(label: str, value: object) -> dict[str, str]:
	return {"label": _(label), "value": "—" if value in (None, "") else str(value)}


def _link(label: str, url: str) -> dict[str, str]:
	return {"label": _(label), "url": url}


def _guard_settings_page() -> dict:
	meta = frappe.get_meta("Dukkan Guard Settings")
	doc = frappe.get_single("Dukkan Guard Settings")
	fields: list[dict[str, object]] = []
	for fieldname in GUARD_SETTINGS_FIELDS:
		df = meta.get_field(fieldname)
		if df is None:
			continue
		value = doc.get(fieldname)
		if df.fieldtype == "Check":
			value = 1 if value else 0
		elif df.fieldtype in ("Float", "Int"):
			value = value or 0
		else:
			value = value or ""
		fields.append(
			{
				"fieldname": fieldname,
				"label": _(df.label),
				"fieldtype": df.fieldtype,
				"options": df.options or "",
				"value": value,
			}
		)
	return {
		"app": "dukkan-guard",
		"title": _("Dukkan Guard settings"),
		"editable": True,
		"fields": fields,
		"facts": [],
		"links": [_link("Open workspace", "/desk/dukkan-guard")],
		"note": _("The manager PIN and its approval hashes are never shown here."),
	}


def _license_settings_page() -> dict:
	from dukkan_guard.licensing import get_status

	status = get_status()
	state = str(status.get("state") or "")
	expires = status.get("subscription_ends_on") or status.get("trial_ends_on") or "—"
	facts = [
		_fact("State", _(LICENSE_STATE_LABELS.get(state, state))),
		_fact("Days left", status.get("days_left")),
		_fact("Customer", status.get("customer")),
		_fact("Edition", status.get("edition")),
		_fact("Expires on", expires),
	]
	if status.get("lifetime"):
		facts.append(_fact("Lifetime", _("Perpetual")))
	return {
		"app": "dukkan-license",
		"title": _("Dukkan License settings"),
		"editable": False,
		"fields": [],
		"facts": facts,
		"links": [
			_link("Open activation page", "/dukkan-license"),
			_link("Open workspace", "/desk/dukkan-guard"),
		],
		"note": _("The licence key is verified on this store and never leaves it."),
	}


def _telegram_settings_page() -> dict:
	return {
		"app": "dukkan-telegram",
		"title": _("Telegram settings"),
		"editable": False,
		"fields": [],
		"facts": [
			_fact("Link status", _("Managed by the cloud")),
			_fact("Bot token", _("Stored in the cloud, never in the store")),
			_fact("Alerts", _("Low stock, large invoices, licence expiry, daily 21:00 summary")),
		],
		"links": [],
		"note": _("Open the Control Room on the cloud to check the Telegram link."),
	}


def _store_settings_page() -> dict:
	company_name = frappe.db.get_single_value("Global Defaults", "default_company")
	company = frappe.get_doc("Company", company_name) if company_name else None
	facts = [
		_fact("Company", company.company_name if company else _("Not configured")),
		_fact("Currency", company.default_currency if company else "—"),
		_fact("Warehouses", frappe.db.count("Warehouse", {"is_group": 0, "disabled": 0})),
		_fact("POS Profiles", frappe.db.count("POS Profile", {"disabled": 0})),
	]
	return {
		"app": "dukkan",
		"title": _("Dukkan settings"),
		"editable": False,
		"fields": [],
		"facts": facts,
		"links": [
			_link("Open workspace", "/desk/dukkan"),
			_link("Open POS", "/pos"),
		],
		"note": _("Store operations are configured through ERPNext; this page shows what is active."),
	}


def _reports_settings_page() -> dict:
	reports = frappe.get_all("Report", filters={"module": "Custom Reports"}, pluck="name")
	# Config-owned formats carry both the old Dukkan prefix and the Dukkan one
	# (Dukkan Receipt 80mm, DEC-169); count each format once.
	print_formats = sorted(
		set(frappe.get_all("Print Format", filters={"name": ("like", "Dukkan%")}, pluck="name"))
		| set(frappe.get_all("Print Format", filters={"name": ("like", "Dukkan%")}, pluck="name"))
	)
	return {
		"app": "dukkan-reports",
		"title": _("Dukkan Reports settings"),
		"editable": False,
		"fields": [],
		"facts": [
			_fact("Dukkan reports", len(reports)),
			_fact("Print formats", len(print_formats)),
		],
		"links": [_link("Open workspace", "/desk/dukkan-reports")],
		"note": _("Reports and print formats are data; edit them in the report builder."),
	}


def _product_info_settings_page() -> dict:
	return {
		"app": "dukkan-product-info",
		"title": _("Product Info settings"),
		"editable": False,
		"fields": [],
		"facts": [
			_fact("Product rules", frappe.db.count("Dukkan Product Rule")),
			_fact("Active rules", frappe.db.count("Dukkan Product Rule", {"is_active": 1})),
			_fact(
				"Published rules",
				frappe.db.count("Dukkan Product Rule", {"publish_status": "Published"}),
			),
		],
		"links": [
			_link("Open product rules", "/desk/dukkan-product-rule"),
			_link("Open shop page", "/product_info"),
		],
		"note": _("Prices, minimum quantities and publish state live in Dukkan Product Rule."),
	}


APP_PAGE_BUILDERS = {
	"dukkan-guard": _guard_settings_page,
	"dukkan-license": _license_settings_page,
	"dukkan-telegram": _telegram_settings_page,
	"dukkan": _store_settings_page,
	"dukkan-reports": _reports_settings_page,
	"dukkan-product-info": _product_info_settings_page,
}


def _with_ui_labels(page: dict) -> dict:
	page["ui"] = {
		"save": _("Save"),
		"saved": _("Saved"),
		"load_failed": _("Could not load settings."),
		"save_failed": _("Could not save settings."),
		"read_only": _("Read-only"),
	}
	return page


@frappe.whitelist()
def get_app_settings_page(app: str) -> dict:
	"""Return one app's settings page data (DEC-127). System Manager only."""
	_require_settings_editor()
	builder = APP_PAGE_BUILDERS.get(str(app or "").strip())
	if builder is None:
		frappe.throw(_("Unknown Dukkan app."), frappe.DoesNotExistError)
	return _with_ui_labels(builder())


@frappe.whitelist()
def update_app_settings_page(app: str, values: str | dict | None = None) -> dict:
	"""Save the non-secret settings of one app (DEC-127).

	Only ``GUARD_SETTINGS_FIELDS`` can be written. A field the caller sends that
	is not on that list is ignored rather than written, so the manager PIN hash
	can never be changed through this endpoint.
	"""
	_require_settings_editor()
	if str(app or "").strip() != "dukkan-guard":
		frappe.throw(_("This app has no editable settings."), frappe.ValidationError)
	payload = frappe.parse_json(values) if isinstance(values, str) else values
	if not isinstance(payload, dict):
		frappe.throw(_("The settings must be a mapping of fields."), frappe.ValidationError)

	meta = frappe.get_meta("Dukkan Guard Settings")
	doc = frappe.get_single("Dukkan Guard Settings")
	changed: list[str] = []
	for fieldname in GUARD_SETTINGS_FIELDS:
		if fieldname not in payload:
			continue
		df = meta.get_field(fieldname)
		if df is None:
			continue
		raw = payload.get(fieldname)
		if df.fieldtype == "Check":
			clean: object = 1 if raw in (1, "1", True, "true", "Yes", "on") else 0
		elif df.fieldtype in ("Float", "Int"):
			clean = flt(raw)
			if not 0 <= clean <= 100:
				frappe.throw(_("The discount limit must be between 0 and 100."), frappe.ValidationError)
		else:
			clean = str(raw or "").strip()[:140]
			if fieldname == "telegram_channel_username":
				# Strict Telegram username rules (rules_engine.units): 5-32
				# chars, starts with a letter, single underscores only. This
				# rejects spaces and pasted t.me/ URLs alike.
				bare = clean.lstrip("@")
				if bare and not is_valid_telegram_username(bare):
					frappe.throw(
						_(
							"Enter only the Telegram channel username (e.g., 'mychannel' or '@mychannel'). No spaces or full URLs."
						),
						frappe.ValidationError,
					)
				# The QR/link builder always adds https://t.me/; store the bare username.
				clean = bare
		if doc.get(fieldname) != clean:
			doc.set(fieldname, clean)
			changed.append(fieldname)

	if changed:
		doc.save()
		_audit(_("Dukkan settings updated: {0}").format(", ".join(sorted(changed))))
	return _with_ui_labels(_guard_settings_page())
