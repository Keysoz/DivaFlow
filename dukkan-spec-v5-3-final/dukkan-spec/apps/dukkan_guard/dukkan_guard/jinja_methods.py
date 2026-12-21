"""Jinja methods available to print formats (no request context required)."""

import io
import re
from urllib.parse import quote

import frappe  # type: ignore[import-not-found]
import pyqrcode
from rules_engine import payment_balance, quantize_money, to_decimal

from dukkan_guard.share import _normalize_phone

# Seed number for the store's WhatsApp (P0-07). It lives in Dukkan Guard Settings
# so the owner can rotate it without code; this is only a last-resort fallback.
DEFAULT_WHATSAPP = "201119595715"
MESSAGES = {
	"ar": "مرحبًا، أود الاستفسار عن منتجاتكم.",
	"en": "Hello, I would like to ask about your products.",
}


def store_whatsapp_number() -> str:
	"""The store WhatsApp number from Dukkan Guard Settings, normalized for wa.me."""
	try:
		value = frappe.db.get_single_value("Dukkan Guard Settings", "whatsapp_number")
	except Exception:  # pragma: no cover - defensive when no site/db is connected
		value = None
	return _normalize_phone(str(value or DEFAULT_WHATSAPP))


def whatsapp_link(language: str = "ar") -> str:
	"""The click-to-chat link printed as the Message-us QR (ENH-C-09)."""
	number = store_whatsapp_number()
	if not number:
		return ""
	message = MESSAGES["en" if str(language).lower().startswith("en") else "ar"]
	return f"https://wa.me/{number}?text={quote(message)}"


def qr_svg(text: str) -> str:
	"""Return an inline SVG QR code for print formats (UTF-8, no external service)."""
	code = pyqrcode.create(str(text)[:900], error="M", encoding="utf-8")
	buffer = io.BytesIO()
	code.svg(buffer, scale=3, quiet_zone=2)
	svg = buffer.getvalue().decode("utf-8")
	width_match = re.search(r'width="(\d+)"', svg)
	height_match = re.search(r'height="(\d+)"', svg)
	if width_match and height_match:
		width, height = width_match.group(1), height_match.group(1)
		svg = svg.replace(
			'class="pyqrcode">',
			f'class="pyqrcode" viewBox="0 0 {width} {height}" shape-rendering="crispEdges">',
			1,
		)
	return svg


def payment_balance_summary(doc) -> dict:
	"""Before / paid / after balances for the simplified Payment Receipt (DEC-172).

	The party's outstanding balance is read from the ledger as of the payment
	posting date, excluding this Payment Entry itself. Customer balances are
	receivables and Supplier balances are payables. All arithmetic is Decimal;
	the ledger query is the only database access.
	"""
	paid = quantize_money(to_decimal(str(doc.get("paid_amount") or "0")))
	party_type = str(doc.get("party_type") or "")
	party = str(doc.get("party") or "")
	company = str(doc.get("company") or "")
	currency = ""
	if company:
		currency = str(frappe.get_cached_value("Company", company, "default_currency") or "")
	currency = currency or str(doc.get("paid_from_account_currency") or "EGP")
	if party_type not in ("Customer", "Supplier") or not party:
		zero = quantize_money(to_decimal("0"))
		return {
			"applicable": False,
			"before": zero,
			"paid": paid,
			"after": zero,
			"currency": currency,
		}
	rows = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(gl.debit - gl.credit), 0)
		FROM `tabGL Entry` gl
		WHERE gl.party_type = %s
		  AND gl.party = %s
		  AND gl.is_cancelled = 0
		  AND gl.posting_date <= %s
		  AND NOT (gl.voucher_type = 'Payment Entry' AND gl.voucher_no = %s)
		""",
		(party_type, party, doc.get("posting_date"), doc.get("name")),
	)
	net = to_decimal(str(rows[0][0] if rows else 0))
	# Customers: debit balance is receivable. Suppliers: credit balance is payable.
	outstanding_before = net if party_type == "Customer" else -net
	before, after = payment_balance(
		outstanding_before,
		paid,
		party_type,
		str(doc.get("payment_type") or ""),
	)
	return {
		"applicable": True,
		"before": before,
		"paid": paid,
		"after": after,
		"currency": currency,
	}
