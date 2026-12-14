"""Counter Ops operations (E-13 receive/transfer/count/collect, E-10 expenses).

Server endpoints behind the Desk Ops page (`/desk/diva-ops`). Every write
goes through the standard ERPNext document so the governed hooks always
apply: Receive submits a Purchase Invoice with Update Stock, Transfer
submits Stock Entry (Material Transfer), Count submits a Stock
Reconciliation, and an Expense is a submitted Journal Entry with an
optional receipt file attached. Quantities are Dozen by default and
whole-Dozen quantities are enforced for Dozen lines (rules-engine units).
Collect reuses the DESK party-payment endpoints; this module owns the
four stock/cash operations plus the label data (EAN module spans from
``rules_engine.barcode``) and the expense account lists.
"""

import base64
import json
from decimal import Decimal, InvalidOperation
from typing import Any

import frappe
from frappe import _
from frappe.utils import flt, now_datetime
from rules_engine.barcode import BarcodeError, bar_spans, barcode_modules
from rules_engine.units import is_whole_dozen

EXPENSE_MARKER = "DIVA-EXPENSE"
MAX_RECEIPT_BYTES = 5 * 1024 * 1024


def _require(doctype: str, perm: str = "create") -> None:
	if not frappe.has_permission(doctype, perm):
		frappe.throw(
			_("You do not have permission to {0} {1}").format(perm, _(doctype)),
			frappe.PermissionError,
		)


def _company() -> str:
	company = frappe.get_cached_value("Global Defaults", "Global Defaults", "default_company")
	if not company:
		frappe.throw(_("Set the default company before using Ops"))
	return str(company)


def _audit(subject: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": subject,
			"user": frappe.session.user,
			"full_name": frappe.utils.get_fullname(frappe.session.user),
			"status": "Success",
			"event_time": now_datetime(),
		}
	).insert(ignore_permissions=True)


def _parse_lines(items_json: str | list) -> list[dict[str, Any]]:
	if isinstance(items_json, str):
		try:
			parsed = json.loads(items_json or "[]")
		except (TypeError, ValueError):
			frappe.throw(_("The items list could not be read"))
	else:
		parsed = items_json or []
	if not isinstance(parsed, list) or not parsed:
		frappe.throw(_("At least one item line is required"))
	return [dict(row) for row in parsed if isinstance(row, dict)]


def _decimal(value: Any, field: str) -> Decimal:
	try:
		parsed = Decimal(str(value))
	except (InvalidOperation, TypeError, ValueError):
		frappe.throw(_("{0} must be a number").format(field))
	if not parsed.is_finite():
		frappe.throw(_("{0} must be a number").format(field))
	return parsed


def _resolve_line(raw: dict[str, Any]) -> dict[str, Any]:
	"""Resolve one Ops line to item/UOM/qty/rate against the live Item."""
	item_code = str(raw.get("item_code") or "").strip()
	if not item_code or not frappe.db.exists("Item", item_code):
		frappe.throw(_("Item {0} does not exist").format(item_code or "?"))
	item = frappe.get_doc("Item", item_code)
	uom = str(raw.get("uom") or item.stock_uom).strip()
	conversion = Decimal(1)
	if uom != item.stock_uom:
		row = next((r for r in (item.get("uoms") or []) if r.uom == uom), None)
		if row is None:
			frappe.throw(_("Item {0} has no {1} unit").format(item_code, uom))
		conversion = _decimal(row.conversion_factor, _("Conversion Factor"))
	qty = _decimal(raw.get("qty"), _("Quantity"))
	if qty <= 0:
		frappe.throw(_("Quantity must be greater than zero"))
	if uom == "Dozen" and not is_whole_dozen(qty):
		frappe.throw(_("Quantity in Dozen must be a whole number"))
	line: dict[str, Any] = {
		"item_code": item_code,
		"qty": float(qty),
		"uom": uom,
		"conversion_factor": float(conversion),
	}
	if raw.get("rate") not in (None, ""):
		rate = _decimal(raw.get("rate"), _("Rate"))
		if rate < 0:
			frappe.throw(_("Rate cannot be negative"))
		line["rate"] = float(rate)
	for optional in ("warehouse", "batch_no", "expiry_date"):
		if raw.get(optional):
			line[optional] = str(raw[optional]).strip()
	return line


@frappe.whitelist()  # type: ignore[untyped-decorator]
def get_ops_options() -> dict:
	"""Warehouses, suppliers, modes and expense accounts for the Ops page."""
	if not frappe.has_permission("Item", "read"):
		frappe.throw(_("You do not have permission to read items"), frappe.PermissionError)
	company = _company()
	warehouses = frappe.get_all(
		"Warehouse",
		filters={"is_group": 0, "disabled": 0, "company": company},
		pluck="name",
		order_by="name asc",
		limit_page_length=0,
	)
	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0},
		fields=["name", "account_type", "parent_account"],
		limit_page_length=0,
	)
	expense_accounts = sorted(
		row.name
		for row in accounts
		if row.account_type == "Expense"
		or "expense" in (row.parent_account or "").lower()
		or "مصروفات" in (row.parent_account or "")
	)
	cash_bank_accounts = sorted(row.name for row in accounts if row.account_type in ("Cash", "Bank"))
	default_warehouse = "Stores - DSC" if "Stores - DSC" in warehouses else ""
	in_transit = next((w for w in warehouses if w.startswith("Goods In Transit")), "")
	return {
		"company": company,
		"warehouses": warehouses,
		"default_warehouse": default_warehouse,
		"in_transit_warehouse": in_transit,
		"suppliers": frappe.get_all(
			"Supplier",
			filters={"disabled": 0},
			fields=["name", "supplier_name"],
			order_by="supplier_name asc",
			limit_page_length=0,
		),
		"payment_modes": frappe.get_all(
			"Mode of Payment", pluck="name", order_by="name asc", limit_page_length=0
		),
		"expense_accounts": expense_accounts,
		"cash_bank_accounts": cash_bank_accounts,
		"default_cost_center": frappe.db.get_value("Company", company, "cost_center") or "",
	}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def receive_purchase(
	supplier: str = "",
	warehouse: str = "",
	bill_no: str = "",
	items_json: str | list = "[]",
	payment_mode: str = "",
	paid_amount: str | float = "",
	reference_no: str = "",
) -> dict:
	"""Receive a local purchase: submitted Purchase Invoice with Update Stock.

	Quantities default to Dozen and rates are EGP per the line UOM
	(Dozen unless the line says otherwise). When a paid amount is given,
	a Payment Entry is recorded through the governed per-invoice Pay
	path; it is never auto-verified.
	"""
	_require("Purchase Invoice")
	supplier = (supplier or "").strip()
	if not supplier or not frappe.db.exists("Supplier", supplier):
		frappe.throw(_("Supplier does not exist"))
	if frappe.db.get_value("Supplier", supplier, "disabled"):
		frappe.throw(_("Supplier is disabled"))
	warehouse = (warehouse or "").strip()
	if not warehouse or not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Warehouse does not exist"))
	lines = []
	for raw in _parse_lines(items_json):
		line = _resolve_line(raw)
		if "rate" not in line:
			frappe.throw(_("Rate is required for every received line"))
		line["warehouse"] = warehouse
		lines.append(line)
	invoice = frappe.get_doc(
		{
			"doctype": "Purchase Invoice",
			"company": _company(),
			"supplier": supplier,
			"update_stock": 1,
			"posting_date": frappe.utils.today(),
			"bill_no": (bill_no or "").strip(),
			"items": lines,
		}
	)
	invoice.insert(ignore_permissions=True)
	invoice.submit()
	payment_entry = ""
	paid = _decimal(paid_amount, _("Paid Amount")) if str(paid_amount or "").strip() else Decimal(0)
	if paid > 0:
		from diva_guard.desk_api import pay_purchase_invoice

		payment_entry = pay_purchase_invoice(
			invoice.name,
			float(paid),
			mode_of_payment=(payment_mode or "").strip(),
			reference_no=(reference_no or "").strip(),
		)["payment_entry"]
	_audit(f"Ops receive: {invoice.name} for supplier {supplier}")
	return {"purchase_invoice": invoice.name, "payment_entry": payment_entry}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def transfer_stock(
	from_warehouse: str = "",
	to_warehouse: str = "",
	items_json: str | list = "[]",
	via_in_transit: int | str = 0,
) -> dict:
	"""Move stock between warehouses (Stock Entry, Material Transfer).

	With ``via_in_transit`` the transfer is the two-step form: from the
	source into Goods In Transit, then from Goods In Transit to the
	destination, so both legs stay visible in the ledger.
	"""
	_require("Stock Entry")
	from_warehouse = (from_warehouse or "").strip()
	to_warehouse = (to_warehouse or "").strip()
	for warehouse in (from_warehouse, to_warehouse):
		if not warehouse or not frappe.db.exists("Warehouse", warehouse):
			frappe.throw(_("Warehouse {0} does not exist").format(warehouse or "?"))
	if from_warehouse == to_warehouse:
		frappe.throw(_("Source and destination warehouses must differ"))
	lines = []
	for raw in _parse_lines(items_json):
		line = _resolve_line(raw)
		line.pop("rate", None)
		lines.append(line)

	def _entry(source_wh: str, target_wh: str) -> str:
		entry_lines = []
		for line in lines:
			entry_lines.append(
				{
					"item_code": line["item_code"],
					"qty": line["qty"],
					"uom": line["uom"],
					"conversion_factor": line["conversion_factor"],
					"s_warehouse": source_wh,
					"t_warehouse": target_wh,
				}
			)
		entry = frappe.get_doc(
			{
				"doctype": "Stock Entry",
				"purpose": "Material Transfer",
				"stock_entry_type": "Material Transfer",
				"company": _company(),
				"from_warehouse": source_wh,
				"to_warehouse": target_wh,
				"items": entry_lines,
			}
		)
		entry.insert(ignore_permissions=True)
		entry.submit()
		return entry.name

	entries: list[str] = []
	if flt(via_in_transit):
		in_transit = next(
			(
				w
				for w in frappe.get_all(
					"Warehouse",
					filters={"is_group": 0, "disabled": 0, "company": _company()},
					pluck="name",
					limit_page_length=0,
				)
				if w.startswith("Goods In Transit")
			),
			"",
		)
		if not in_transit:
			frappe.throw(_("No Goods In Transit warehouse exists for this company"))
		entries.append(_entry(from_warehouse, in_transit))
		entries.append(_entry(in_transit, to_warehouse))
	else:
		entries.append(_entry(from_warehouse, to_warehouse))
	_audit(f"Ops transfer: {', '.join(entries)} {from_warehouse} -> {to_warehouse}")
	return {"stock_entries": entries}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def count_stock(warehouse: str = "", items_json: str | list = "[]") -> dict:
	"""Submit a Stock Reconciliation with the counted quantities."""
	_require("Stock Reconciliation")
	warehouse = (warehouse or "").strip()
	if not warehouse or not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Warehouse does not exist"))
	lines = []
	for raw in _parse_lines(items_json):
		line = _resolve_line(raw)
		line.pop("rate", None)
		valuation = frappe.db.get_value(
			"Bin", {"item_code": line["item_code"], "warehouse": warehouse}, "valuation_rate"
		)
		if valuation is None:
			valuation = frappe.db.get_value("Item", line["item_code"], "valuation_rate") or 0
		line["warehouse"] = warehouse
		line["valuation_rate"] = float(valuation)
		lines.append(line)
	reconciliation = frappe.get_doc(
		{
			"doctype": "Stock Reconciliation",
			"purpose": "Stock Reconciliation",
			"company": _company(),
			"set_warehouse": warehouse,
			"posting_date": frappe.utils.today(),
			"items": lines,
		}
	)
	reconciliation.insert(ignore_permissions=True)
	reconciliation.submit()
	_audit(f"Ops count: {reconciliation.name} in {warehouse}")
	return {"stock_reconciliation": reconciliation.name}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def create_expense(
	account: str = "",
	paid_from: str = "",
	amount: str | float = "",
	posting_date: str = "",
	category: str = "",
	remark: str = "",
	receipt_b64: str = "",
	receipt_filename: str = "",
) -> dict:
	"""Record a petty expense as a submitted Journal Entry (E-10).

	The debit lands on the expense account and the credit on the cash or
	bank account it was paid from. An optional receipt image/PDF is
	stored as a private File attached to the Journal Entry.
	"""
	_require("Journal Entry")
	company = _company()
	account = (account or "").strip()
	paid_from = (paid_from or "").strip()
	for value, label in ((account, _("Expense Account")), (paid_from, _("Paid From"))):
		if not value or not frappe.db.exists("Account", value):
			frappe.throw(_("{0} does not exist").format(label))
	total = _decimal(amount, _("Amount"))
	if total <= 0:
		frappe.throw(_("Amount must be greater than zero"))
	cost_center = frappe.db.get_value("Company", company, "cost_center") or ""
	note = f"{EXPENSE_MARKER}:{(category or '').strip()} {(remark or '').strip()}".strip()
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": company,
			"posting_date": (posting_date or "").strip() or frappe.utils.today(),
			"user_remark": note[:140],
			"accounts": [
				{
					"account": account,
					"debit_in_account_currency": float(total),
					"cost_center": cost_center or None,
				},
				{"account": paid_from, "credit_in_account_currency": float(total)},
			],
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()
	receipt_attached = False
	if receipt_b64:
		payload = base64.b64decode(receipt_b64, validate=True)
		if len(payload) > MAX_RECEIPT_BYTES:
			frappe.throw(_("The receipt file is larger than 5 MB"))
		filename = (receipt_filename or "receipt").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": filename or "receipt",
				"attached_to_doctype": "Journal Entry",
				"attached_to_name": entry.name,
				"content": payload,
				"is_private": 1,
			}
		).insert(ignore_permissions=True)
		receipt_attached = True
	_audit(f"Ops expense: {entry.name} {account} {total} from {paid_from}")
	return {"journal_entry": entry.name, "receipt_attached": receipt_attached}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def list_expenses(limit: int | str = 20) -> dict:
	"""Recent Ops expenses with receipt flags and today's totals (E-10)."""
	_require("Journal Entry", "read")
	rows = frappe.get_all(
		"Journal Entry",
		filters={"docstatus": 1, "user_remark": ["like", f"{EXPENSE_MARKER}%"]},
		fields=["name", "posting_date", "user_remark"],
		order_by="posting_date desc, creation desc",
		limit_page_length=int(flt(limit) or 20),
	)
	names = [row.name for row in rows]
	debit_rows = (
		frappe.get_all(
			"Journal Entry Account",
			filters={"parent": ["in", names], "debit_in_account_currency": [">", 0]},
			fields=["parent", "account", "debit_in_account_currency"],
			limit_page_length=0,
		)
		if names
		else []
	)
	debit_by_parent = {row.parent: row for row in debit_rows}
	receipts = (
		set(
			frappe.get_all(
				"File",
				filters={"attached_to_doctype": "Journal Entry", "attached_to_name": ["in", names]},
				pluck="attached_to_name",
			)
		)
		if names
		else set()
	)
	expenses = []
	for row in rows:
		debit = debit_by_parent.get(row.name)
		expenses.append(
			{
				"journal_entry": row.name,
				"posting_date": str(row.posting_date),
				"remark": row.user_remark or "",
				"account": debit.account if debit else "",
				"amount": str(debit.debit_in_account_currency) if debit else "0",
				"has_receipt": row.name in receipts,
			}
		)
	return {"expenses": expenses}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def ops_labels_data(items_json: str | list = "[]") -> dict:
	"""Label payloads (dozen + piece) with EAN module spans for printing.

	Prices come from the Standard Selling price list (Dozen row, falling
	back to the Item standard rate); the Nos price is Dozen/12 in Decimal.
	Barcodes that are not EAN-8/EAN-13 still get a label with the digits
	printed and no bars.
	"""
	_require("Item", "read")
	codes: list[str] = []
	parsed = json.loads(items_json) if isinstance(items_json, str) else items_json
	for entry in parsed or []:
		code = entry.get("item_code") if isinstance(entry, dict) else entry
		if code and str(code).strip():
			codes.append(str(code).strip())
	labels = []
	for item_code in codes:
		if not frappe.db.exists("Item", item_code):
			frappe.throw(_("Item {0} does not exist").format(item_code))
		item = frappe.get_doc("Item", item_code)
		price_rows = frappe.get_all(
			"Item Price",
			filters={"item_code": item_code, "price_list": "Standard Selling"},
			fields=["uom", "price_list_rate"],
			limit_page_length=0,
		)
		dozen_rate = next(
			(_decimal(r.price_list_rate, _("Price")) for r in price_rows if r.uom == "Dozen"),
			None,
		)
		if dozen_rate is None:
			dozen_rate = _decimal(item.get("standard_rate") or 0, _("Price"))
		nos_rate = (dozen_rate / Decimal(12)).quantize(Decimal("0.01"))
		barcodes = []
		for row in item.get("barcodes") or []:
			code = "".join(ch for ch in str(row.barcode or "") if ch.isdigit())
			spans: list[list[int]] = []
			if len(code) in (8, 13):
				try:
					spans = [list(span) for span in bar_spans(barcode_modules(code))]
				except BarcodeError:
					spans = []
			barcodes.append({"code": str(row.barcode or ""), "uom": row.uom, "spans": spans})
		labels.append(
			{
				"item_code": item_code,
				"catalog_code": item.get("custom_catalog_code") or "",
				"item_name": item.item_name,
				"stock_uom": item.stock_uom,
				"price_dozen": str(dozen_rate),
				"price_nos": str(nos_rate),
				"barcodes": barcodes,
			}
		)
	return {"labels": labels}
