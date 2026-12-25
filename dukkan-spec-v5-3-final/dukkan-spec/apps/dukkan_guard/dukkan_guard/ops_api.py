"""Counter Ops operations (E-13 receive/transfer/count/collect, E-10 expenses).

Server endpoints behind the Desk Ops page (`/desk/dukkan-ops`). Every write
goes through the standard ERPNext document so the governed hooks always
apply: Receive submits a Purchase Invoice with Update Stock, Transfer
submits Stock Entry (Material Transfer), Count submits a Stock
Reconciliation, and an Expense is a submitted Journal Entry with an
optional receipt file attached. Quantities are دستة by default and whole-دستة quantities are enforced for
دستة lines (rules-engine units).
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
from rules_engine import (
	COUNT_REASONS,
	EGYPT_CITIES,
	EXPENSE_CATEGORIES,
	LEGACY_WAREHOUSE_BASES,
	PRICE_LIST_BUYING,
	PRICE_LIST_SELLING,
	WAREHOUSE_IN_TRANSIT,
	WAREHOUSE_STORES,
	count_variance,
	resolve_warehouse,
	variance_needs_reason,
)
from rules_engine.barcode import BarcodeError, bar_spans, barcode_modules
from rules_engine.clock import format_cairo
from rules_engine.units import is_dozen_uom, is_whole_dozen

from dukkan_guard.idempotency import IdempotencyGuard

EXPENSE_MARKER = "DUKKAN-EXPENSE"
MAX_RECEIPT_BYTES = 5 * 1024 * 1024


def _require(doctype: str, perm: str = "create") -> None:
	if not frappe.has_permission(doctype, perm):
		frappe.throw(
			_("You do not have permission to {0} {1}").format(perm, _(doctype)),
			frappe.PermissionError,
		)


def _company_abbr(company: str) -> str:
	return str(frappe.get_cached_value("Company", company, "abbr") or "")


def _ops_warehouse(warehouses: list[str], base: str, abbr: str) -> str:
	"""Pick a company warehouse by Arabic name, falling back to legacy English."""
	legacy = LEGACY_WAREHOUSE_BASES[base]
	name = (
		resolve_warehouse(warehouses, base, legacy_base=legacy, abbr=abbr)
		if abbr
		else resolve_warehouse(warehouses, base, legacy_base=legacy)
	)
	return name if name in warehouses else ""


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


def _bin_row(item_code: str, warehouse: str) -> dict[str, Any]:
	if not warehouse:
		return {}
	row = frappe.db.get_value(
		"Bin",
		{"item_code": item_code, "warehouse": warehouse},
		["actual_qty", "reserved_qty", "valuation_rate"],
		as_dict=True,
	)
	return dict(row) if row else {}


def _price_for(item_code: str, price_list: str) -> tuple[str, str]:
	"""First Item Price rate for a list, as (rate, uom); ("0", "") when unset."""
	rows = frappe.get_all(
		"Item Price",
		filters={"item_code": item_code, "price_list": price_list},
		fields=["price_list_rate", "uom"],
		limit_page_length=1,
	)
	if not rows:
		return "0", ""
	return str(rows[0].price_list_rate), str(rows[0].uom or "")


def _stock_required(line: dict[str, Any]) -> Decimal:
	return Decimal(str(line["qty"])) * Decimal(str(line.get("conversion_factor") or 1))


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
	if is_dozen_uom(uom) and not is_whole_dozen(qty):
		frappe.throw(_("Quantity in دستة must be a whole number"))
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
	abbr = _company_abbr(company)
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
	default_warehouse = _ops_warehouse(list(warehouses), WAREHOUSE_STORES, abbr)
	in_transit = _ops_warehouse(list(warehouses), WAREHOUSE_IN_TRANSIT, abbr)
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
		"customers": frappe.get_all(
			"Customer",
			filters={"disabled": 0},
			fields=["name", "customer_name"],
			order_by="customer_name asc",
			limit_page_length=0,
		),
		"expense_categories": list(EXPENSE_CATEGORIES),
		"count_reasons": list(COUNT_REASONS),
		"payment_modes": frappe.get_all(
			"Mode of Payment", pluck="name", order_by="name asc", limit_page_length=0
		),
		"expense_accounts": expense_accounts,
		"cash_bank_accounts": cash_bank_accounts,
		"default_cost_center": frappe.db.get_value("Company", company, "cost_center") or "",
		"capabilities": {
			"receive": bool(frappe.has_permission("Purchase Invoice", "create")),
			"transfer": bool(frappe.has_permission("Stock Entry", "create")),
			"count": bool(frappe.has_permission("Stock Reconciliation", "create")),
			"collect": bool(frappe.has_permission("Payment Entry", "create")),
			"expense": bool(frappe.has_permission("Journal Entry", "create")),
			"labels": bool(frappe.has_permission("Item", "read")),
		},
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
	request_token: str = "",
) -> dict:
	"""Receive a local purchase: submitted Purchase Invoice with Update Stock.

	Quantities default to دستة and rates are EGP per the line UOM
	(دستة unless the line says otherwise). When a paid amount is given,
	a Payment Entry is recorded through the governed per-invoice Pay
	path; it is never auto-verified.
	"""
	_require("Purchase Invoice")
	with IdempotencyGuard("receive", request_token) as guard:
		if guard.replay:
			return guard.replay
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
		bill_no = (bill_no or "").strip()
		if bill_no:
			existing = frappe.db.get_value(
				"Purchase Invoice",
				{"supplier": supplier, "bill_no": bill_no, "docstatus": 1},
				"name",
			)
			if existing:
				frappe.throw(_("Supplier invoice {0} is already received as {1}.").format(bill_no, existing))
		paid = _decimal(paid_amount, _("Paid Amount")) if str(paid_amount or "").strip() else Decimal(0)
		total = sum((Decimal(str(line["qty"])) * Decimal(str(line["rate"])) for line in lines), Decimal(0))
		if paid > total:
			frappe.throw(_("Paid amount cannot exceed the receipt total {0}.").format(total))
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
		if paid > 0:
			from dukkan_guard.desk_api import pay_purchase_invoice

			payment_entry = pay_purchase_invoice(
				invoice.name,
				float(paid),
				mode_of_payment=(payment_mode or "").strip(),
				reference_no=(reference_no or "").strip(),
			)["payment_entry"]
		_audit(f"Ops receive: {invoice.name} for supplier {supplier}")
		result = {"purchase_invoice": invoice.name, "payment_entry": payment_entry}
		guard.commit(result)
		return result


@frappe.whitelist()  # type: ignore[untyped-decorator]
def transfer_stock(
	from_warehouse: str = "",
	to_warehouse: str = "",
	items_json: str | list = "[]",
	via_in_transit: int | str = 0,
	request_token: str = "",
) -> dict:
	"""Move stock between warehouses (Stock Entry, Material Transfer).

	With ``via_in_transit`` the transfer is the two-step form: from the
	source into the transit warehouse, then from there to the destination,
	so both legs stay visible in the ledger.
	"""
	_require("Stock Entry")
	with IdempotencyGuard("transfer", request_token) as guard:
		if guard.replay:
			return guard.replay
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
		for line in lines:
			row = _bin_row(line["item_code"], from_warehouse)
			available = Decimal(str(row.get("actual_qty") or 0)) - Decimal(str(row.get("reserved_qty") or 0))
			required = _stock_required(line)
			if required > available:
				frappe.throw(
					_("Insufficient stock for {0}: available {1}, requested {2}.").format(
						line["item_code"], available, required
					)
				)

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
			company = _company()
			in_transit = _ops_warehouse(
				frappe.get_all(
					"Warehouse",
					filters={"is_group": 0, "disabled": 0, "company": company},
					pluck="name",
					limit_page_length=0,
				),
				WAREHOUSE_IN_TRANSIT,
				_company_abbr(company),
			)
			if not in_transit:
				frappe.throw(_("No transit warehouse exists for this company"))
			entries.append(_entry(from_warehouse, in_transit))
			entries.append(_entry(in_transit, to_warehouse))
		else:
			entries.append(_entry(from_warehouse, to_warehouse))
		_audit(f"Ops transfer: {', '.join(entries)} {from_warehouse} -> {to_warehouse}")
		result = {"stock_entries": entries}
		guard.commit(result)
		return result


@frappe.whitelist()  # type: ignore[untyped-decorator]
def count_stock(
	warehouse: str = "",
	items_json: str | list = "[]",
	reason: str = "",
	submit: int | str = 1,
	request_token: str = "",
) -> dict:
	"""Save (draft) or submit a Stock Reconciliation with the counted quantities.

	Submitting requires a reason when any line varies from the Bin quantity
	by more than the OPS-05 threshold (rules_engine.stock_ops).
	"""
	_require("Stock Reconciliation")
	with IdempotencyGuard("count", request_token) as guard:
		if guard.replay:
			return guard.replay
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
		for line in lines:
			row = _bin_row(line["item_code"], warehouse)
			system_qty = Decimal(str(row.get("actual_qty") or 0))
			if flt(submit) and variance_needs_reason(system_qty, _stock_required(line)):
				if not (reason or "").strip():
					frappe.throw(
						_(
							"A reason is required when the counted quantity differs from the system quantity by more than the allowed variance ({0})."
						).format(line["item_code"])
					)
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
		if (reason or "").strip() and frappe.get_meta("Stock Reconciliation").has_field("remarks"):
			reconciliation.remarks = (reason or "").strip()
			reconciliation.save(ignore_permissions=True)
		submitted = bool(flt(submit))
		if submitted:
			reconciliation.submit()
		_audit(f"Ops count: {reconciliation.name} in {warehouse}")
		result = {"stock_reconciliation": reconciliation.name, "submitted": submitted}
		guard.commit(result)
		return result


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
	request_token: str = "",
) -> dict:
	"""Record a petty expense as a submitted Journal Entry (E-10).

	The debit lands on the expense account and the credit on the cash or
	bank account it was paid from. An optional receipt image/PDF is
	stored as a private File attached to the Journal Entry.
	"""
	_require("Journal Entry")
	with IdempotencyGuard("expense", request_token) as guard:
		if guard.replay:
			return guard.replay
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
		result = {"journal_entry": entry.name, "receipt_attached": receipt_attached}
		guard.commit(result)
		return result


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
def ops_item_lookup(query: str = "", warehouse: str = "", limit: int | str = 20) -> dict:
	"""Search items by code/name/catalog/barcode with on-hand (OPS-03)."""
	_require("Item", "read")
	needle = (query or "").strip()
	if len(needle) < 2:
		return {"items": []}
	limit_int = max(1, min(50, int(flt(limit) or 20)))
	codes: list[str] = []
	barcode_rows = frappe.get_all(
		"Item Barcode",
		filters={"barcode": needle},
		fields=["parent as item_code", "barcode"],
		limit_page_length=limit_int,
	)
	for row in barcode_rows:
		if row.item_code and row.item_code not in codes:
			codes.append(row.item_code)
	items = frappe.get_all(
		"Item",
		filters={"disabled": 0},
		or_filters={
			"item_code": ["like", f"%{needle}%"],
			"item_name": ["like", f"%{needle}%"],
			"custom_catalog_code": ["like", f"%{needle}%"],
		},
		fields=[
			"name as item_code",
			"item_name",
			"stock_uom",
			"custom_catalog_code",
			"standard_rate",
			"custom_buying_price",
		],
		order_by="item_name asc",
		limit_page_length=limit_int,
	)
	seen = set(codes)
	ordered = list(items)
	for item in ordered:
		seen.add(item.item_code)
	for code in codes:
		if code not in {r.item_code for r in ordered}:
			rows = frappe.get_all(
				"Item",
				filters={"name": code},
				fields=[
					"name as item_code",
					"item_name",
					"stock_uom",
					"custom_catalog_code",
					"standard_rate",
					"custom_buying_price",
				],
				limit_page_length=1,
			)
			ordered.extend(rows)
	buying_list = PRICE_LIST_BUYING
	results = []
	for item in ordered[:limit_int]:
		bin_row = _bin_row(item.item_code, (warehouse or "").strip())
		selling_rate, selling_uom = _price_for(item.item_code, PRICE_LIST_SELLING)
		buying_rate, buying_uom = _price_for(item.item_code, buying_list)
		if buying_rate == "0" and str(item.custom_buying_price or 0) != "0":
			buying_rate, buying_uom = str(item.custom_buying_price), ""
		if selling_rate == "0" and str(item.standard_rate or 0) != "0":
			selling_rate = str(item.standard_rate)
		barcodes = frappe.get_all(
			"Item Barcode",
			filters={"parent": item.item_code},
			pluck="barcode",
			limit_page_length=1,
		)
		results.append(
			{
				"item_code": item.item_code,
				"item_name": item.item_name,
				"catalog_code": item.custom_catalog_code or "",
				"stock_uom": item.stock_uom,
				"warehouse_qty": str(bin_row.get("actual_qty") or 0),
				"reserved_qty": str(bin_row.get("reserved_qty") or 0),
				"selling_price": selling_rate,
				"selling_uom": selling_uom,
				"buying_price": buying_rate,
				"buying_uom": buying_uom,
				"barcode": barcodes[0] if barcodes else "",
			}
		)
	return {"items": results}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def ops_count_preview(warehouse: str = "", items_json: str | list = "[]") -> dict:
	"""System vs counted quantities per line, before a count is saved (OPS-05)."""
	_require("Stock Reconciliation", "read")
	warehouse = (warehouse or "").strip()
	if not warehouse or not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Warehouse does not exist"))
	lines = []
	for raw in _parse_lines(items_json):
		line = _resolve_line(raw)
		row = _bin_row(line["item_code"], warehouse)
		system_qty = Decimal(str(row.get("actual_qty") or 0))
		counted_stock = _stock_required(line)
		valuation = Decimal(str(row.get("valuation_rate") or 0))
		if valuation <= 0:
			valuation = _decimal(
				frappe.db.get_value("Item", line["item_code"], "valuation_rate") or 0, _("Price")
			)
		difference = count_variance(system_qty, counted_stock)
		lines.append(
			{
				"item_code": line["item_code"],
				"item_name": frappe.db.get_value("Item", line["item_code"], "item_name") or "",
				"uom": line["uom"],
				"qty": str(line["qty"]),
				"system_qty": str(system_qty),
				"counted_stock_qty": str(counted_stock),
				"difference": str(difference),
				"reserved_qty": str(row.get("reserved_qty") or 0),
				"valuation_rate": str(valuation),
				"value_delta": str(difference * valuation),
				"needs_reason": bool(variance_needs_reason(system_qty, counted_stock)),
			}
		)
	return {"warehouse": warehouse, "lines": lines}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def ops_overview(warehouse: str = "") -> dict:
	"""Today's Ops totals, low stock, in-transit and recent activity (OPS-07)."""
	_require("Item", "read")
	company = _company()
	today = frappe.utils.today()
	warehouse = (warehouse or "").strip()

	def _sum(doctype: str, filters: dict, field: str) -> str:
		rows = frappe.get_all(doctype, filters=filters, fields=[field], limit_page_length=0)
		total = sum((Decimal(str(getattr(r, field) or 0)) for r in rows), Decimal(0))
		return str(total)

	received_rows = frappe.get_all(
		"Purchase Invoice",
		filters={"docstatus": 1, "posting_date": today},
		fields=["grand_total"],
		limit_page_length=0,
	)
	transfers = frappe.get_all(
		"Stock Entry",
		filters={"docstatus": 1, "posting_date": today, "purpose": "Material Transfer"},
		fields=["name"],
		limit_page_length=100,
	)
	counts = frappe.get_all(
		"Stock Reconciliation",
		filters={"docstatus": 1, "posting_date": today, "purpose": "Stock Reconciliation"},
		fields=["name"],
		limit_page_length=100,
	)
	low_stock = []
	for reorder in frappe.get_all(
		"Item Reorder",
		filters={"warehouse_reorder_qty": [">", 0]},
		fields=["parent as item_code", "warehouse", "warehouse_reorder_qty"],
		limit_page_length=50,
	):
		if warehouse and reorder.warehouse != warehouse:
			continue
		row = _bin_row(reorder.item_code, reorder.warehouse)
		available = Decimal(str(row.get("actual_qty") or 0))
		if available < Decimal(str(reorder.warehouse_reorder_qty)):
			low_stock.append(
				{
					"item_code": reorder.item_code,
					"warehouse": reorder.warehouse,
					"available_qty": str(available),
					"reorder_qty": str(reorder.warehouse_reorder_qty),
				}
			)
	transit = _ops_warehouse(
		frappe.get_all(
			"Warehouse",
			filters={"is_group": 0, "disabled": 0, "company": company},
			pluck="name",
			limit_page_length=0,
		),
		WAREHOUSE_IN_TRANSIT,
		_company_abbr(company),
	)
	in_transit = []
	if transit:
		for row in frappe.get_all(
			"Bin",
			filters={"warehouse": transit, "actual_qty": [">", 0]},
			fields=["item_code", "actual_qty"],
			limit_page_length=50,
		):
			in_transit.append({"item_code": row.item_code, "qty": str(row.actual_qty)})
	recent = frappe.get_all(
		"Activity Log",
		filters={"subject": ["like", "Ops %"]},
		fields=["subject", "creation", "user"],
		order_by="creation desc",
		limit_page_length=10,
	)
	return {
		"date": today,
		"received_count": len(received_rows),
		"received_total": str(sum((Decimal(str(r.grand_total or 0)) for r in received_rows), Decimal(0))),
		"collected_total": _sum(
			"Payment Entry",
			{"docstatus": 1, "posting_date": today, "payment_type": "Receive"},
			"paid_amount",
		),
		"transfers": transfers,
		"counts": [r.name for r in counts],
		"low_stock": low_stock,
		"in_transit": in_transit,
		"in_transit_warehouse": transit,
		"recent": [
			{
				"subject": r.subject,
				"creation": format_cairo(r.creation),
				"user": r.user,
			}
			for r in recent
		],
	}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def ops_stock_availability(from_warehouse: str = "", items_json: str | list = "[]") -> dict:
	"""Available vs requested quantity per transfer line (OPS-09 preview)."""
	_require("Stock Entry", "read")
	from_warehouse = (from_warehouse or "").strip()
	if not from_warehouse or not frappe.db.exists("Warehouse", from_warehouse):
		frappe.throw(_("Warehouse {0} does not exist").format(from_warehouse or "?"))
	lines = []
	for raw in _parse_lines(items_json):
		line = _resolve_line(raw)
		row = _bin_row(line["item_code"], from_warehouse)
		available = Decimal(str(row.get("actual_qty") or 0)) - Decimal(str(row.get("reserved_qty") or 0))
		required = _stock_required(line)
		lines.append(
			{
				"item_code": line["item_code"],
				"uom": line["uom"],
				"qty": str(line["qty"]),
				"available_qty": str(available),
				"reserved_qty": str(row.get("reserved_qty") or 0),
				"required_stock_qty": str(required),
				"ok": bool(required <= available),
			}
		)
	return {"from_warehouse": from_warehouse, "lines": lines}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def ops_labels_data(items_json: str | list = "[]") -> dict:
	"""Label payloads (dozen + piece) with EAN module spans for printing.

	Prices come from the configured selling price list (دستة row, falling
	back to the Item standard rate); the قطعة price is دستة/12 in Decimal.
	Barcodes that are not EAN-8/EAN-13 still get a label with the digits
	printed and no bars.
	"""
	_require("Item", "read")
	codes: list[str] = []
	qty_by_code: dict[str, str] = {}
	parsed = json.loads(items_json) if isinstance(items_json, str) else items_json
	for entry in parsed or []:
		code = entry.get("item_code") if isinstance(entry, dict) else entry
		if code and str(code).strip():
			code = str(code).strip()
			qty = entry.get("qty") if isinstance(entry, dict) else 1
			if code not in qty_by_code:
				codes.append(code)
			qty_by_code[code] = str(qty or 1)
	labels = []
	for item_code in codes:
		if not frappe.db.exists("Item", item_code):
			frappe.throw(_("Item {0} does not exist").format(item_code))
		item = frappe.get_doc("Item", item_code)
		price_rows = frappe.get_all(
			"Item Price",
			filters={"item_code": item_code, "price_list": PRICE_LIST_SELLING},
			fields=["uom", "price_list_rate"],
			limit_page_length=0,
		)
		dozen_rate = next(
			(_decimal(r.price_list_rate, _("Price")) for r in price_rows if is_dozen_uom(r.uom)),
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
				"qty": qty_by_code.get(item_code, "1"),
			}
		)
	return {"labels": labels}
