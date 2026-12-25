"""Server-side enforcement of the Dukkan counter rules (DEC-30, TASK-E-14a).

The rules themselves come from ``packages/rules-engine``; this module only maps
ERPNext documents onto them. Nothing here may be bypassed from the browser:
validation runs on the server for every Sales Invoice, whether it comes from
POS Next, the desk or an API client.
"""

import hashlib
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime
from rules_engine import (
	LEGACY_WAREHOUSE_BASES,
	PCS_PER_DOZEN,
	PRICE_LIST_BUYING,
	PRICE_LIST_SELLING,
	PRICE_LIST_WHOLESALE,
	UOM_DOZEN,
	UOM_PIECE,
	WAREHOUSE_SHOP,
	is_below_cost,
	is_dozen_uom,
	is_piece_uom,
	is_valid_ean13,
	next_internal_ean13,
	quantize_money,
	resolve_warehouse,
	to_decimal,
	validate_discount,
	validate_moq,
)

MANAGER_ROLES = {"Sales Manager", "Sales Master Manager", "System Manager"}
OVERRIDE_HEADER = "X-Dukkan-Override-Token"

LEGACY_PRICE_LISTS = {
	PRICE_LIST_SELLING: "Standard Selling",
	PRICE_LIST_BUYING: "Standard Buying",
	PRICE_LIST_WHOLESALE: "Wholesale",
}


def _price_list_name(name: str) -> str:
	"""Resolve an operational price list to its live name (Arabic, else legacy)."""
	if frappe.db.exists("Price List", name):
		return name
	legacy = LEGACY_PRICE_LISTS.get(name, "")
	if legacy and frappe.db.exists("Price List", legacy):
		return legacy
	return name


def _setting(name: str, default: object = None) -> object:
	value = frappe.db.get_single_value("Dukkan Guard Settings", name)
	return default if value is None else value


def _shop_warehouse(company: str = "") -> str:
	"""The store's selling warehouse docname (المحل - {abbr}), Arabic first."""
	names = frappe.get_all("Warehouse", pluck="name", limit_page_length=0)
	abbr = str(frappe.get_cached_value("Company", company, "abbr") or "") if company else ""
	return resolve_warehouse(
		names,
		WAREHOUSE_SHOP,
		legacy_base=LEGACY_WAREHOUSE_BASES[WAREHOUSE_SHOP],
		abbr=abbr,
	)


def _user_roles(user: str) -> set[str]:
	return set(frappe.get_roles(user))


def _is_manager(user: str) -> bool:
	return bool(MANAGER_ROLES & _user_roles(user))


def _product_rule(item_code: str):
	return frappe.db.get_value(
		"Dukkan Product Rule",
		{"item": item_code, "is_active": 1},
		["moq_dozen", "step_dozen", "max_discount_pct"],
		as_dict=True,
	)


def _dec(value: object) -> Decimal:
	return to_decimal(str(value or 0))


def _qty_dozens(item) -> Decimal:
	"""Quantities in Dozen, whatever the item's stock UOM is (DEC-96)."""
	qty = _dec(item.stock_qty)
	if is_dozen_uom(item.get("stock_uom")):
		return qty
	return qty / Decimal(PCS_PER_DOZEN)


def _check_counter_payment(doc) -> None:
	paid = sum(
		(_dec(payment.amount) for payment in doc.payments or []),
		Decimal("0"),
	)
	due = _dec(doc.rounded_total or doc.grand_total)
	if paid < due:
		frappe.throw(
			_(
				"Counter sales must be paid in full: paid {0}, due {1}. "
				"Partial payment and credit are not allowed at the counter."
			).format(paid, due),
			frappe.ValidationError,
		)


def _check_moq(doc) -> None:
	for item in doc.items:
		rule = _product_rule(item.item_code)
		if not rule:
			continue
		violations = validate_moq(_qty_dozens(item), str(rule.moq_dozen or 0), str(rule.step_dozen or 0))
		if violations:
			frappe.throw(
				_("Minimum quantity for {0} is {1} دستة in steps of {2} دستة (current {3} دستة).").format(
					item.item_code,
					rule.moq_dozen or 0,
					rule.step_dozen or 0,
					_qty_dozens(item),
				),
				frappe.ValidationError,
			)


def _check_stock(doc) -> None:
	for item in doc.items:
		if not item.warehouse:
			continue
		is_stock_item = frappe.db.get_value("Item", item.item_code, "is_stock_item")
		if not is_stock_item:
			continue
		bin_row = frappe.db.get_value(
			"Bin",
			{"item_code": item.item_code, "warehouse": item.warehouse},
			["actual_qty", "reserved_qty"],
			as_dict=True,
		)
		# No Bin means nothing was ever received there: zero available, not a skip.
		available = _dec(bin_row.actual_qty) - _dec(bin_row.reserved_qty) if bin_row else Decimal("0")
		if available < _dec(item.stock_qty):
			frappe.throw(
				_("Not enough available stock for {0} in {1}: available {2}, requested {3}.").format(
					item.item_code,
					item.warehouse,
					available,
					item.stock_qty,
				),
				frappe.ValidationError,
			)


def _price_list_rate(doc, item) -> Decimal:
	"""Authoritative rate from Item Price, never the client-supplied rate.

	Item Price rows are usually per Dozen. For a Nos line we convert the Dozen
	price down (1 Dozen = 12 Nos) so a missing Nos row cannot become an
	arbitrary client price.
	"""
	rows = frappe.get_all(
		"Item Price",
		filters={"item_code": item.item_code, "price_list": doc.selling_price_list},
		fields=["uom", "price_list_rate"],
		limit=0,
	)
	if not rows:
		frappe.throw(
			_("No selling price is configured for {0} in {1}.").format(
				item.item_code, doc.selling_price_list
			),
			frappe.ValidationError,
		)
	exact = next((row for row in rows if row.uom == item.uom), None)
	if exact:
		return _dec(exact.price_list_rate)
	stock_uom = frappe.db.get_value("Item", item.item_code, "stock_uom")
	source = next((row for row in rows if is_dozen_uom(row.uom)), None)
	if source is None:
		source = next((row for row in rows if row.uom == stock_uom), rows[0])
	source_factor = _dec(
		frappe.db.get_value(
			"UOM Conversion Detail",
			{"parent": item.item_code, "uom": source.uom},
			"conversion_factor",
		)
	) or Decimal("1")
	line_factor = _dec(item.conversion_factor) or Decimal("1")
	return _dec(source.price_list_rate) / source_factor * line_factor


def _invoice_discount(doc) -> tuple[Decimal, Decimal]:
	"""Return (price-list subtotal, net subtotal after all discounts)."""
	price_total = Decimal("0")
	for item in doc.items:
		price_total += _price_list_rate(doc, item) * _dec(item.qty)
	net_total = _dec(doc.net_total) - _dec(doc.discount_amount)
	return price_total, net_total


def _consume_override(doc, discount_percent: Decimal, amount: Decimal) -> bool:
	token = frappe.get_request_header(OVERRIDE_HEADER)
	if not token:
		return False
	token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
	lock = frappe.cache.lock(f"dukkan_guard:override:{token_hash}", timeout=10)
	if not lock.acquire(blocking=False):
		return False
	try:
		rows = frappe.db.sql(
			"""
            SELECT name, user, voucher_name, discount_percent, amount, expires_at,
                   status, used
            FROM `tabDukkan Override Approval`
            WHERE token_hash=%s
            """,
			(token_hash,),
			as_dict=True,
		)
		approval = rows[0] if rows else None
		if not approval:
			return False
		if approval.user != frappe.session.user:
			return False
		if approval.status == "Used" and approval.voucher_name == doc.name:
			return True
		if approval.status != "Pending" or approval.used:
			return False
		if approval.voucher_name and approval.voucher_name != doc.name:
			return False
		if get_datetime(approval.expires_at) < now_datetime():
			frappe.db.set_value("Dukkan Override Approval", approval.name, "status", "Expired")
			return False
		if _dec(approval.discount_percent) + Decimal("0.01") < discount_percent:
			return False
		if _dec(approval.amount) + Decimal("0.01") < amount:
			return False
		frappe.db.set_value(
			"Dukkan Override Approval",
			approval.name,
			{
				"status": "Used",
				"used": 1,
				"voucher_doctype": doc.doctype,
				"voucher_name": doc.name,
			},
		)
		return True
	finally:
		lock.release()


def _check_pos_price_list(doc) -> None:
	if not doc.get("is_pos"):
		return
	if not doc.get("pos_profile"):
		frappe.throw(_("A POS sale must have a POS profile."), frappe.ValidationError)
	expected = frappe.db.get_value("POS Profile", doc.pos_profile, "selling_price_list")
	if not expected or doc.selling_price_list == expected:
		return
	# ERPNext's SalesInvoice.set_pos_fields(for_validate=True) prefers the
	# customer's (or customer group's) default price list over the profile, so
	# a counter sale to a customer with another default arrives here carrying
	# that list even though POS Next priced every line from the profile list.
	# Re-apply the profile list in exactly that case; any other mismatch is a
	# real violation and is still rejected.
	customer = (
		frappe.db.get_value(
			"Customer",
			doc.customer,
			["default_price_list", "customer_group"],
			as_dict=True,
		)
		or {}
	)
	group_default = (
		frappe.db.get_value("Customer Group", customer.get("customer_group"), "default_price_list")
		if customer.get("customer_group")
		else None
	)
	customer_defaults = {customer.get("default_price_list"), group_default}
	if not doc.selling_price_list or doc.selling_price_list in customer_defaults:
		doc.selling_price_list = expected
		return
	frappe.throw(
		_("This POS profile must use the {0} price list.").format(expected),
		frappe.ValidationError,
	)


def _check_discount(doc, consume: bool = True) -> None:
	cashier_limit = _dec(_setting("discount_cashier_limit_pct", 5))
	manager_limit = _dec(_setting("discount_manager_limit_pct", 15))
	for item in doc.items:
		rule = _product_rule(item.item_code)
		if rule and rule.max_discount_pct:
			manager_limit = min(manager_limit, _dec(rule.max_discount_pct))
		list_rate = _price_list_rate(doc, item)
		if list_rate > 0 and _dec(item.rate) > list_rate:
			frappe.throw(
				_("Rate for {0} is above the price list ({1} > {2}).").format(
					item.item_code, item.rate, list_rate
				),
				frappe.ValidationError,
			)
	price_total, net_total = _invoice_discount(doc)
	if price_total <= 0:
		return
	result = validate_discount(price_total, net_total, cashier_limit, manager_limit)
	if result["violations"]:
		frappe.throw(
			_("Discount {0}% exceeds the manager limit of {1}%.").format(
				result["discount_percent"], manager_limit
			),
			frappe.ValidationError,
		)
	if not result["requires_manager"]:
		return
	if _is_manager(frappe.session.user):
		return
	if not consume:
		# Draft saves may wait for a manager; submit enforces the approval.
		return
	discount = to_decimal(str(result["discount_percent"]))
	if _consume_override(doc, discount, price_total - net_total):
		return
	frappe.throw(
		_("Discount {0}% is above the cashier limit of {1}%: a manager PIN approval is required.").format(
			discount, cashier_limit
		),
		frappe.PermissionError,
	)


def _item_cost_per_stock_unit(item_code: str) -> Decimal:
	"""Best positive configured cost per stock UOM (DEC-173).

	Candidates, highest wins: the buying price-list rate converted to the
	item's stock UOM, ``custom_buying_price`` converted from per-Dozen
	storage, and ``Item.valuation_rate`` (already per stock UOM). ``0`` when
	nothing positive is configured, in which case the guard does not block.
	"""
	item = frappe.db.get_value(
		"Item",
		item_code,
		["stock_uom", "valuation_rate", "custom_buying_price", "custom_price_uom"],
		as_dict=True,
	)
	if not item:
		return Decimal("0")
	stock_uom = str(item.get("stock_uom") or UOM_DOZEN)
	candidates: list[Decimal] = []
	if _dec(item.get("valuation_rate")) > 0:
		candidates.append(_dec(item.get("valuation_rate")))
	per_dozen = _price_to_dozen(item, item.get("custom_buying_price"))
	if per_dozen > 0:
		candidates.append(per_dozen if is_dozen_uom(stock_uom) else per_dozen / Decimal(PCS_PER_DOZEN))
	buying_list = _price_list_name(PRICE_LIST_BUYING)
	if frappe.db.exists("Price List", buying_list):
		rows = frappe.get_all(
			"Item Price",
			filters={"item_code": item_code, "price_list": buying_list},
			fields=["uom", "price_list_rate"],
			limit=0,
		)
		for row in rows:
			rate = _dec(row.price_list_rate)
			if rate <= 0:
				continue
			if str(row.uom) == stock_uom:
				candidates.append(rate)
				continue
			factor = _dec(
				frappe.db.get_value(
					"UOM Conversion Detail",
					{"parent": item_code, "uom": row.uom},
					"conversion_factor",
				)
			)
			if factor > 0:
				candidates.append(rate / factor)
	return max(candidates) if candidates else Decimal("0")


def _check_below_cost(doc) -> None:
	"""Block selling below the configured buying cost (DEC-173).

	Server-side on Sales Order and Sales Invoice validate/before_submit, so
	Desk, POS Next consolidation, Data Import and REST API cannot bypass it.
	Returns are skipped; manager-approved free items keep their existing path.
	"""
	if doc.get("is_return"):
		return
	for item in doc.get("items") or []:
		if not item.get("item_code") or _dec(item.get("qty")) <= 0:
			continue
		if item.get("is_free_item"):
			continue
		conversion = _dec(item.get("conversion_factor")) or Decimal("1")
		net_rate = (
			_dec(item.get("net_rate")) if item.get("net_rate") not in (None, "") else _dec(item.get("rate"))
		)
		net_per_stock = net_rate / conversion if conversion > 0 else net_rate
		cost_per_stock = _item_cost_per_stock_unit(str(item.item_code))
		if is_below_cost(net_per_stock, cost_per_stock):
			frappe.throw(
				_("Selling below cost is not allowed: {0} line {1} rate {2} is below cost {3}.").format(
					item.item_code,
					item.idx,
					quantize_money(net_rate),
					quantize_money(cost_per_stock * conversion),
				),
				frappe.ValidationError,
			)


def validate_sales_order(doc, method: str | None = None) -> None:
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if not _setting("enabled", 1):
		return
	_check_below_cost(doc)


def validate_sales_invoice(doc, method: str | None = None) -> None:
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if not _setting("enabled", 1):
		return
	if doc.get("is_return"):
		return
	# DEC-183: Sales Invoices sell from المحل explicitly, even though an Item's
	# Accepted Warehouse defaults to المخزن for purchasing.
	company = str(doc.get("company") or "")
	shop = _shop_warehouse(company)
	if shop:
		if not doc.get("set_warehouse"):
			doc.set_warehouse = shop
		for item in doc.get("items") or []:
			if not item.get("warehouse"):
				item.warehouse = shop
	is_manager = _is_manager(frappe.session.user)
	for item in doc.items:
		if _dec(item.qty) <= 0 or _dec(item.stock_qty) <= 0:
			frappe.throw(
				_("Line {0} must have a positive quantity.").format(item.idx),
				frappe.ValidationError,
			)
		if (_dec(item.rate) <= 0 or item.get("is_free_item")) and not is_manager:
			frappe.throw(
				_("Free items need manager approval (line {0}).").format(item.idx),
				frappe.PermissionError,
			)
	if _setting("block_counter_credit", 1) and (doc.get("is_pos") or not is_manager):
		_check_counter_payment(doc)
	if _setting("enforce_moq", 1):
		_check_moq(doc)
	if _setting("enforce_price_list", 1):
		_check_pos_price_list(doc)
		# DEC-172: the owner edits line rates freely on Desk (non-POS) Sales
		# Invoices; price-list ceilings and cashier discount limits stay on
		# POS Next counter sales only.
		if doc.get("is_pos"):
			_check_discount(doc, consume=method == "before_submit" or doc.docstatus == 1)
	_check_below_cost(doc)
	if _setting("enforce_reserved_stock", 1):
		_check_stock(doc)


def _price_to_dozen(doc, value: object) -> Decimal:
	"""Convert an Item form price to the per-Dozen storage (DEC-172)."""
	rate = _dec(value)
	if is_piece_uom(doc.get("custom_price_uom")):
		return rate * Decimal(PCS_PER_DOZEN)
	return rate


def _sync_standard_selling_price(doc) -> None:
	"""Keep the selling-list prices in step with the quick-entry rate.

	The quick-entry field is per Dozen. ERPNext's Item.after_insert creates a
	stock-UOM price from standard_rate; convert that one to a per-piece rate and
	keep an explicit Dozen row. The Nos row comes from ``ensure_nos_price`` so
	the Dozen -> Nos rule lives in one place (DEC-100).
	"""
	rate = _price_to_dozen(doc, doc.get("standard_rate"))
	if rate <= 0:
		return
	stock_uom = str(doc.get("stock_uom") or UOM_DOZEN)
	if not any(is_dozen_uom(row.uom) for row in doc.get("uoms") or []):
		doc.append(
			"uoms",
			{
				"uom": UOM_DOZEN,
				"conversion_factor": 1 if is_dozen_uom(stock_uom) else PCS_PER_DOZEN,
			},
		)
	price_list = _price_list_name(PRICE_LIST_SELLING)
	if not frappe.db.exists("Price List", price_list):
		return
	rows = frappe.get_all(
		"Item Price",
		filters={"item_code": doc.name, "price_list": price_list},
		fields=["name", "uom"],
		limit=0,
	)
	dozen = next((row for row in rows if is_dozen_uom(row.uom)), None)
	if dozen:
		frappe.db.set_value("Item Price", dozen.name, "price_list_rate", rate, update_modified=False)
	else:
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": doc.name,
				"price_list": price_list,
				"uom": UOM_DOZEN,
				"price_list_rate": rate,
				"selling": 1,
			}
		).insert(ignore_permissions=True)
	# The piece price is always Dozen / 12, whatever the stock UOM is.
	ensure_nos_price(doc.name, price_list, rate, selling=1)


def _has_opening_reconciliation(item_code: str) -> bool:
	"""True when a submitted Opening Stock reconciliation already exists."""
	rows = frappe.db.sql(
		"""
		SELECT 1
		FROM `tabStock Reconciliation Item` sri
		JOIN `tabStock Reconciliation` sr ON sr.name = sri.parent
		WHERE sri.item_code = %s AND sr.purpose = 'Opening Stock' AND sr.docstatus = 1
		LIMIT 1
		""",
		(item_code,),
		as_dict=True,
	)
	return bool(rows)


def post_opening_stock_on_update(doc, method: str | None = None) -> None:
	"""Post opening stock typed after the item was created (DEC-100).

	ERPNext posts ``opening_stock`` only in ``after_insert`` (item.py), so an
	opening balance added later through the full form never reached stock. Post
	it once here. An item created with opening stock, or a second save, is
	skipped because an opening Stock Reconciliation already exists.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if not int(doc.get("is_stock_item") or 0):
		return
	if _dec(doc.get("opening_stock")) <= 0:
		return
	if _has_opening_reconciliation(doc.name):
		return
	# DEC-173: no direct DB write for stock. The validate hook
	# (apply_quick_barcode) derives valuation_rate in memory before the save
	# persists it; this hook only posts through ERPNext's standard
	# set_opening_stock() -> submitted Stock Reconciliation (SLE + Bin).
	if not _dec(doc.get("valuation_rate")):
		frappe.throw(_("Set a valuation rate or a selling price before posting opening stock"))
	doc.set_opening_stock()


def _item_has_uom(item_code: str, uom: str) -> bool:
	"""True when the item accepts this UOM (stock UOM or a conversion row).

	Legacy items created before the Dozen migration may only carry their stock
	UOM; ERPNext refuses an Item Price in a UOM the item does not have.
	"""
	stock = str(frappe.db.get_value("Item", item_code, "stock_uom") or "")
	if stock == uom:
		return True
	if is_dozen_uom(uom) and is_dozen_uom(stock):
		return True
	if is_piece_uom(uom) and is_piece_uom(stock):
		return True
	for row in frappe.get_all(
		"UOM Conversion Detail", filters={"parent": item_code}, fields=["uom"], limit_page_length=0
	):
		if str(row.uom) == uom:
			return True
		if is_dozen_uom(uom) and is_dozen_uom(row.uom):
			return True
		if is_piece_uom(uom) and is_piece_uom(row.uom):
			return True
	return False


def ensure_nos_price(
	item_code: str,
	price_list: str,
	dozen_rate: Decimal | float | str,
	currency: str = "",
	selling: int = 0,
	buying: int = 0,
) -> str:
	"""Add or update the Nos price as Dozen / 12 for an item and price list."""
	rate = _dec(dozen_rate)
	if not item_code or not price_list or rate <= 0:
		return ""
	if not _item_has_uom(item_code, UOM_PIECE):
		return ""
	nos_rate = float(quantize_money(rate / Decimal(PCS_PER_DOZEN)))
	existing = frappe.get_all(
		"Item Price",
		filters={"item_code": item_code, "price_list": price_list, "uom": ["in", [UOM_PIECE, "Nos"]]},
		fields=["name", "price_list_rate"],
		limit_page_length=0,
	)
	if existing:
		row = existing[0]
		if abs(_dec(row.price_list_rate) - _dec(nos_rate)) > Decimal("0.0001"):
			frappe.db.set_value("Item Price", row.name, "price_list_rate", nos_rate, update_modified=False)
		return str(row.name)
	company = str(frappe.defaults.get_global_default("company") or "")
	doc = frappe.get_doc(
		{
			"doctype": "Item Price",
			"item_code": item_code,
			"price_list": price_list,
			"uom": UOM_PIECE,
			"price_list_rate": nos_rate,
			"currency": currency
			or (frappe.get_cached_value("Company", company, "default_currency") if company else None)
			or "EGP",
			"selling": 1 if selling else 0,
			"buying": 1 if buying else 0,
		}
	)
	doc.insert(ignore_permissions=True)
	return str(doc.name)


def sync_nos_price(doc, method: str | None = None) -> None:
	"""A Dozen Item Price always gains a Nos row equal to Dozen / 12 (DEC-100).

	Applies to any price list, not only the selling list.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if not is_dozen_uom(doc.get("uom")):
		return
	ensure_nos_price(
		str(doc.item_code),
		str(doc.price_list),
		doc.get("price_list_rate"),
		currency=str(doc.get("currency") or ""),
		selling=int(doc.get("selling") or 0),
		buying=int(doc.get("buying") or 0),
	)


def _existing_barcodes() -> list[str]:
	"""Every barcode already in use, so a generated one is never a duplicate."""
	values = frappe.get_all("Item Barcode", pluck="barcode", limit_page_length=0)
	extra = frappe.get_all(
		"Item",
		filters={"custom_barcode": ["is", "set"]},
		pluck="custom_barcode",
		limit_page_length=0,
	)
	return [str(value) for value in values + extra if value]


def _ensure_uom(doc, uom: str, conversion_factor: float) -> None:
	"""Keep one UOM Conversion Detail row per UOM, relative to the stock UOM."""
	for row in doc.get("uoms") or []:
		if str(row.uom) == uom:
			row.conversion_factor = conversion_factor
			return
	doc.append("uoms", {"uom": uom, "conversion_factor": conversion_factor})


def apply_quick_barcode(doc, method: str | None = None) -> None:
	"""Copy the quick-entry barcode and prices, and default stock to Dozen (DEC-96).

	A new stock Item is stocked, bought and sold in Dozen (supersedes the Nos
	stock half of DEC-20). A blank barcode gets an internal EAN-13 (GS1 prefix
	20), stored with type EAN-13 and UOM Dozen. The primary barcode is kept on
	the Item so the list view can show it.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	is_stock = int(doc.get("is_stock_item") or 0)
	if doc.is_new() and is_stock:
		if not doc.get("stock_uom"):
			doc.stock_uom = UOM_DOZEN
		if not doc.get("purchase_uom"):
			doc.purchase_uom = UOM_DOZEN
		if not doc.get("sales_uom"):
			doc.sales_uom = UOM_DOZEN

	stock_uom = str(doc.get("stock_uom") or UOM_DOZEN)
	if is_stock:
		if is_dozen_uom(stock_uom):
			_ensure_uom(doc, UOM_DOZEN, 1)
			_ensure_uom(doc, UOM_PIECE, 1 / PCS_PER_DOZEN)
		else:
			_ensure_uom(doc, UOM_DOZEN, PCS_PER_DOZEN)
			_ensure_uom(doc, UOM_PIECE, 1)

	if _dec(doc.get("opening_stock")) > 0 and not _dec(doc.get("valuation_rate")):
		buying = _price_to_dozen(doc, doc.get("custom_buying_price"))
		fallback = _price_to_dozen(doc, doc.get("standard_rate"))
		rate = buying if buying > 0 else fallback
		if rate > 0:
			divisor = 1 if is_dozen_uom(stock_uom) else PCS_PER_DOZEN
			doc.valuation_rate = quantize_money(rate / divisor)

	if not doc.meta.has_field("custom_barcode"):
		return
	value = str(doc.get("custom_barcode") or "").strip()
	if not value and doc.is_new() and is_stock:
		value = next_internal_ean13(_existing_barcodes(), prefix=20)
	if not value:
		if not doc.is_new():
			previous = str(frappe.db.get_value("Item", doc.name, "custom_barcode") or "").strip()
			if previous:
				for row in list(doc.get("barcodes") or []):
					if str(row.barcode or "").strip() == previous:
						doc.remove(row)
		doc.custom_barcode = ""
		return
	owner = frappe.db.get_value("Item Barcode", {"barcode": value}, "parent")
	if owner and owner != doc.name:
		frappe.throw(
			_("Barcode {0} is already used by item {1}.").format(value, owner),
			frappe.ValidationError,
		)
	previous = ""
	if not doc.is_new():
		previous = str(frappe.db.get_value("Item", doc.name, "custom_barcode") or "").strip()
	if previous and previous != value:
		# DEC-172: the owner may change the barcode at any time; replace the
		# old primary row instead of leaving a stale duplicate behind.
		for row in list(doc.get("barcodes") or []):
			if str(row.barcode or "").strip() == previous:
				doc.remove(row)
	existing_row = next(
		(row for row in doc.get("barcodes") or [] if str(row.barcode or "").strip() == value),
		None,
	)
	if existing_row is None:
		doc.append(
			"barcodes",
			{
				"barcode": value,
				"barcode_type": "EAN-13" if is_valid_ean13(value) else "",
				"uom": UOM_DOZEN,
			},
		)
	else:
		existing_row.barcode_type = "EAN-13" if is_valid_ean13(value) else ""
	# Keep the primary barcode on the Item (the list view shows this field).
	doc.custom_barcode = value


def sync_quick_price(doc, method: str | None = None) -> None:
	"""Sync the quick-entry selling rate after the Item exists (DEC-79)."""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if method == "on_update" and not (
		doc.has_value_changed("standard_rate") or doc.has_value_changed("custom_price_uom")
	):
		# Do not clobber a deliberate Item Price edit on an unrelated Item save.
		return
	_sync_standard_selling_price(doc)


def _upsert_dozen_price(item_code: str, price_list: str, rate: Decimal, selling: int, buying: int) -> None:
	"""Add or update the Dozen row of a price list and its Dozen / 12 Nos row."""
	if not _item_has_uom(item_code, UOM_DOZEN):
		return
	company = frappe.defaults.get_global_default("company")
	currency = frappe.get_cached_value("Company", company, "default_currency") if company else "EGP"
	rows = frappe.get_all(
		"Item Price",
		filters={"item_code": item_code, "price_list": price_list},
		fields=["name", "uom"],
		limit_page_length=0,
	)
	dozen = next((row for row in rows if is_dozen_uom(row.uom)), None)
	if dozen:
		frappe.db.set_value("Item Price", dozen.name, "price_list_rate", float(rate), update_modified=False)
	else:
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": item_code,
				"price_list": price_list,
				"uom": UOM_DOZEN,
				"price_list_rate": float(rate),
				"currency": currency,
				"selling": 1 if selling else 0,
				"buying": 1 if buying else 0,
			}
		).insert(ignore_permissions=True)
	ensure_nos_price(
		item_code,
		price_list,
		rate,
		currency=str(currency or ""),
		selling=selling,
		buying=buying,
	)


def sync_item_price_fields(doc, method: str | None = None) -> None:
	"""The editable Buying/Wholesale prices on the Item form drive their Item Price rows (DEC-100).

	``custom_wholesale_price`` feeds the wholesale list as a Dozen row plus its
	Dozen / 12 Nos row. ``custom_buying_price`` is kept on the Item (it is the
	opening-stock valuation); a buying-row is added only when that list exists,
	so a site without a buying list is never broken. The fields are the source
	of truth on the Item form; a deliberate Item Price edit on an unrelated Item
	save is left alone.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if not doc.meta.has_field("custom_buying_price"):
		return
	buying = _price_to_dozen(doc, doc.get("custom_buying_price"))
	wholesale = _price_to_dozen(doc, doc.get("custom_wholesale_price"))
	if method == "on_update":
		uom_changed = doc.has_value_changed("custom_price_uom")
		buying_changed = doc.has_value_changed("custom_buying_price") or uom_changed
		wholesale_changed = doc.has_value_changed("custom_wholesale_price") or uom_changed
	else:
		buying_changed = wholesale_changed = True
	buying_list = _price_list_name(PRICE_LIST_BUYING)
	if buying > 0 and buying_changed and frappe.db.exists("Price List", buying_list):
		_upsert_dozen_price(doc.name, buying_list, buying, selling=0, buying=1)
	wholesale_list = _price_list_name(PRICE_LIST_WHOLESALE)
	if wholesale > 0 and wholesale_changed and frappe.db.exists("Price List", wholesale_list):
		_upsert_dozen_price(doc.name, wholesale_list, wholesale, selling=1, buying=0)


def _existing_wholesale_rate(item_code: str) -> Decimal:
	"""The item's wholesale price per Dozen from the wholesale-tier lists.

	Prefer the wholesale list (Arabic, then legacy); fall back to
	**Wholesale Of The Wholesale** (the seeded tier), so old items are not left
	at zero (DEC-100).
	"""
	for price_list in dict.fromkeys((PRICE_LIST_WHOLESALE, "Wholesale", "Wholesale Of The Wholesale")):
		rate = frappe.db.get_value(
			"Item Price",
			{"item_code": item_code, "price_list": price_list, "uom": ["in", [UOM_DOZEN, "Dozen"]]},
			"price_list_rate",
		)
		if rate:
			return _dec(rate)
	return Decimal("0")


@frappe.whitelist()  # type: ignore[untyped-decorator]
def backfill_item_price_fields() -> dict[str, int]:
	"""Populate the Item price fields from existing data (DEC-100 follow-up).

	One-time migration for items created before ``custom_buying_price`` and
	``custom_wholesale_price`` existed. The wholesale price comes from the
	wholesale-tier Item Price row (the wholesale list, then
	``Wholesale Of The Wholesale``) and is consolidated into the wholesale list;
	the buying price comes from ``last_purchase_rate`` when there is one. Nothing
	is overwritten when the field already has a value.
	"""
	frappe.only_for("System Manager")
	items = frappe.get_all(
		"Item",
		filters={"is_stock_item": 1},
		fields=[
			"name",
			"custom_buying_price",
			"custom_wholesale_price",
			"last_purchase_rate",
		],
		limit_page_length=0,
	)
	stats = {"items": 0, "wholesale": 0, "buying": 0}
	for row in items:
		stats["items"] += 1
		updates: dict[str, float] = {}
		if not _dec(row.get("custom_wholesale_price")):
			rate = _existing_wholesale_rate(str(row.name))
			if rate > 0:
				updates["custom_wholesale_price"] = float(rate)
				stats["wholesale"] += 1
		if not _dec(row.get("custom_buying_price")):
			buying = _dec(row.get("last_purchase_rate"))
			if buying > 0:
				updates["custom_buying_price"] = float(buying)
				stats["buying"] += 1
		if not updates:
			continue
		frappe.db.set_value("Item", row.name, updates, update_modified=False)
		wholesale_list = _price_list_name(PRICE_LIST_WHOLESALE)
		if "custom_wholesale_price" in updates and frappe.db.exists("Price List", wholesale_list):
			# Consolidate the tier into the wholesale list (Dozen + its Nos row).
			_upsert_dozen_price(
				str(row.name),
				wholesale_list,
				_dec(updates["custom_wholesale_price"]),
				selling=1,
				buying=0,
			)
	frappe.db.commit()
	return stats


def guard_stock_uom_change(doc, method: str | None = None) -> None:
	"""Refuse changing an existing item's Default UOM after stock transactions (DEC-172).

	Runs on ``before_validate`` because ERPNext's own ``validate_uom`` runs
	inside the controller before doc_events ``validate`` hooks. The message is
	explicit and tells the owner what to do instead.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False) or doc.is_new():
		return
	old_uom = str(frappe.db.get_value("Item", doc.name, "stock_uom") or "")
	new_uom = str(doc.get("stock_uom") or "")
	if not old_uom or old_uom == new_uom:
		return
	has_sle = frappe.db.exists("Stock Ledger Entry", {"item_code": doc.name})
	has_bin = bool(
		frappe.db.exists(
			"Bin",
			{"item_code": doc.name, "actual_qty": ["!=", 0]},
		)
	)
	if has_sle or has_bin:
		frappe.throw(
			_(
				"Default UOM for {0} cannot be changed after stock transactions exist. Create a new item with the required UOM instead."
			).format(doc.name),
			frappe.ValidationError,
		)


def _default_row_warehouses(doc) -> None:
	"""Default purchase/stock rows from Item.accepted_warehouse (DEC-183).

	A blank row warehouse, or one still carrying the governed
	``المخزن - {abbr}`` property default, takes the item's Accepted Warehouse.
	Rows already derived from a Purchase Receipt keep their receipt warehouse
	(a receipt-created Purchase Invoice row must not be re-targeted), and an
	explicitly chosen warehouse is never overwritten. Sales Invoice is exempt:
	it sells from ``المحل`` (see ``validate_sales_invoice``).
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	abbr = str(frappe.get_cached_value("Company", doc.get("company") or "", "abbr") or "")
	fallback = f"المخزن - {abbr}" if abbr else ""
	pending: dict[str, str] = {}
	codes: set[str] = set()
	for item in doc.get("items") or []:
		if item.get("purchase_receipt"):
			# The warehouse came from the receipt line; never re-target it.
			continue
		current = str(item.get("warehouse") or "").strip()
		if current and current != fallback:
			continue
		code = str(item.get("item_code") or "").strip()
		if code:
			pending[code] = str(item.get("warehouse") or "")
			codes.add(code)
	if not pending:
		return
	accepted: dict[str, str] = {}
	if frappe.get_meta("Item").has_field("accepted_warehouse"):
		for row in frappe.db.get_all(
			"Item",
			filters={"name": ["in", sorted(codes)]},
			fields=["name", "accepted_warehouse"],
			limit_page_length=0,
		):
			warehouse = str(row.get("accepted_warehouse") or "").strip()
			if warehouse and frappe.db.exists("Warehouse", warehouse):
				accepted[str(row.get("name"))] = warehouse
	for item in doc.get("items") or []:
		if item.get("purchase_receipt"):
			continue
		current = str(item.get("warehouse") or "").strip()
		if current and current != fallback:
			continue
		code = str(item.get("item_code") or "").strip()
		target = accepted.get(code) or ""
		if target:
			item.warehouse = target
		elif not current:
			item.warehouse = str(doc.get("set_warehouse") or fallback or "")


def prepare_purchase_receipt(doc, method: str | None = None) -> None:
	"""Purchase Receipt rows default to each Item's Accepted Warehouse (DEC-183)."""
	_default_row_warehouses(doc)


def prepare_stock_entry(doc, method: str | None = None) -> None:
	"""Material Receipt rows default to each Item's Accepted Warehouse (DEC-183).

	Only a row with no source and no target warehouse is touched (the classic
	manual Material Receipt). Material Transfer/Issue rows have an explicit
	from/to warehouse and are never rewritten.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	if str(doc.get("stock_entry_type") or "") != "Material Receipt":
		return
	pending: dict[str, str] = {}
	for item in doc.get("items") or []:
		if item.get("s_warehouse") or item.get("t_warehouse"):
			continue
		code = str(item.get("item_code") or "").strip()
		if code:
			pending[code] = str(item.get("t_warehouse") or "")
	if not pending:
		return
	accepted: dict[str, str] = {}
	if frappe.get_meta("Item").has_field("accepted_warehouse"):
		for row in frappe.db.get_all(
			"Item",
			filters={"name": ["in", sorted(pending)]},
			fields=["name", "accepted_warehouse"],
			limit_page_length=0,
		):
			warehouse = str(row.get("accepted_warehouse") or "").strip()
			if warehouse and frappe.db.exists("Warehouse", warehouse):
				accepted[str(row.get("name"))] = warehouse
	for item in doc.get("items") or []:
		if item.get("s_warehouse") or item.get("t_warehouse"):
			continue
		item.t_warehouse = accepted.get(str(item.get("item_code") or "").strip()) or item.get("t_warehouse")


def prepare_purchase_invoice(doc, method: str | None = None) -> None:
	"""Purchase Invoice pre-validation guards (DEC-172).

	1. A Purchase Invoice linked to a Purchase Receipt must not post stock a
	   second time: force ``update_stock = 0``.
	2. Under perpetual inventory ERPNext replaces a stock item's Expense Head
	   with the warehouse inventory account (or Stock Received But Not Billed)
	   and raises an "Expense Head Changed" msgprint when the row carried a
	   different account. Populate the expected account silently first by
	   calling core's own mapping with for_validate=False; the normal validate
	   pass then sees the same account and emits no msgprint. Service items,
	   fixed assets, opening entries and drop-ship rows keep their proper
	   behaviour because the mapping is core's.
	"""
	if getattr(doc.flags, "ignore_dukkan_guard", False):
		return
	_default_row_warehouses(doc)
	items = doc.get("items") or []
	if any(item.get("purchase_receipt") for item in items):
		doc.update_stock = 0
	if not items:
		return
	try:
		import erpnext
	except Exception:  # pragma: no cover - defensive
		return
	if not erpnext.is_perpetual_inventory_enabled(doc.company):
		return
	if not doc.get("is_opening"):
		doc.is_opening = "No"
	if str(doc.get("is_opening")) != "No":
		return
	doc.set_expense_account(for_validate=False)


def force_cairo_user_timezone(doc, method: str | None = None) -> None:
	"""Keep every user on the store business timezone (DEC-185).

	``System Settings.time_zone`` is Africa/Cairo and stored instants stay UTC;
	a per-user override (for example ERPNext's seeded Asia/Kolkata) silently
	shifts invoice/stock display and any client date helper. Enforce the
	policy on save instead of only cleaning stale rows at startup.
	"""
	if getattr(doc, "time_zone", None) != "Africa/Cairo":
		doc.time_zone = "Africa/Cairo"


def force_cairo_default_timezone(doc, method: str | None = None) -> None:
	"""Keep saved user defaults for time_zone on Africa/Cairo (DEC-185)."""
	if getattr(doc, "defkey", None) == "time_zone" and getattr(doc, "defvalue", None) != "Africa/Cairo":
		doc.defvalue = "Africa/Cairo"
