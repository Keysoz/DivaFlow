"""Jinja methods available to print formats (no request context required)."""

import io
import re

import frappe  # type: ignore[import-not-found]
import pyqrcode
from rules_engine import is_valid_telegram_username, payment_balance, quantize_money, to_decimal


def store_telegram_channel_username() -> str:
	"""The store Telegram channel username from Dukkan Guard Settings.

	The owner enters only the username (optionally with a leading @); the app
	constructs the https://t.me/<username> link for the QR (DEC-183). Blank or
	malformed values return an empty string so no QR card prints.
	"""
	try:
		value = frappe.db.get_single_value("Dukkan Guard Settings", "telegram_channel_username")
	except Exception:  # pragma: no cover - defensive when no site/db is connected
		value = None
	username = str(value or "").strip().lstrip("@").strip()
	# A Telegram username is 5-32 chars starting with a letter; letters,
	# digits and single underscores only. Anything else (spaces, a pasted
	# t.me/ URL, trailing/doubled underscores) prints no card.
	if not is_valid_telegram_username(username):
		return ""
	return username


def telegram_channel_link() -> str:
	"""The Telegram channel link printed as the QR (DEC-183)."""
	username = store_telegram_channel_username()
	if not username:
		return ""
	return f"https://t.me/{username}"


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
