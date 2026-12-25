"""Bulk Excel item import (ENH-ITEM-IMPORT, DEC-147).

Staff upload one workbook for one supplier; the Desk page previews every
row before anything is written. Preview validates through the pure
``rules_engine.item_import`` rules and persists nothing. Commit
re-validates and creates every Item through
``desk_api.create_item_with_opening_stock`` (DEC-90/100/145) inside one
transaction: the internal ID is always generated, catalog codes may
repeat, and each new Item is linked to the chosen supplier through an
Item Supplier row. Any failure rolls the whole file back and is written
to the Activity Log only on success — a failed import created nothing.
"""

import base64
import hashlib
import io

import frappe
from frappe import _
from frappe.utils import now_datetime
from rules_engine import DEFAULT_ITEM_GROUP, LEGACY_WAREHOUSE_BASES, WAREHOUSE_STORES, resolve_warehouse
from rules_engine.item_import import rows_from_sheet, validate_import_rows

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000

# DEC-172: the sheet UOM applies to the opening quantity only (blank = دستة;
# قطعة is converted to دستة by rules_engine.item_import). Prices stay per دستة.
# DEC-183: canonical UOM names are Arabic (دستة/قطعة); added المخزن header.
TEMPLATE_HEADERS = [
	"كود الصنف",
	"اسم الصنف",
	"مجموعة الأصناف",
	"وحدة القياس",
	"الكمية الافتتاحية",
	"سعر الشراء",
	"سعر البيع",
	"سعر الجملة",
	"الباركود",
	"المخزن",
]


def _require_item_create() -> None:
	if not frappe.has_permission("Item", "create"):
		frappe.throw(_("You do not have permission to create items"), frappe.PermissionError)


def _decode_upload(file_b64: str, filename: str) -> bytes:
	if filename and not filename.lower().endswith(".xlsx"):
		frappe.throw(_("Only .xlsx Excel files are supported"))
	try:
		payload = base64.b64decode(file_b64 or "", validate=True)
	except Exception:
		frappe.throw(_("The uploaded file could not be read"))
	if not payload:
		frappe.throw(_("The uploaded file is empty"))
	if len(payload) > MAX_FILE_BYTES:
		frappe.throw(_("The file is larger than 5 MB"))
	return payload


def _read_sheet(payload: bytes) -> list[list[object]]:
	import openpyxl

	try:
		workbook = openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
	except Exception:
		frappe.throw(_("The uploaded file could not be read as an Excel workbook"))
	sheet = workbook.active
	if sheet is None:
		frappe.throw(_("The workbook has no worksheet"))
	values = [list(row) for row in sheet.iter_rows(values_only=True)]
	workbook.close()
	return values


def _validate(supplier: str, warehouse: str, payload: bytes) -> dict:
	"""Shared preview/commit validation. Returns the preview payload."""
	errors: list[dict] = []
	supplier = (supplier or "").strip()
	if not supplier or not frappe.db.exists("Supplier", supplier):
		errors.append({"line": 0, "code": "supplier_not_found", "field": "supplier"})
	elif frappe.db.get_value("Supplier", supplier, "disabled"):
		errors.append({"line": 0, "code": "supplier_disabled", "field": "supplier"})

	values = _read_sheet(payload)
	rows = rows_from_sheet(values)
	if len(rows) > MAX_ROWS:
		frappe.throw(_("The file has more than {0} rows").format(MAX_ROWS))
	known_groups = set(frappe.get_all("Item Group", pluck="name", limit_page_length=0))
	valid, row_errors = validate_import_rows(rows, known_groups)
	errors.extend(row_errors)

	# DEC-157: a row may name its own opening-stock warehouse; blank
	# falls back to the page warehouse. Unknown names are line errors.
	known_warehouses = set(frappe.get_all("Warehouse", pluck="name", limit_page_length=0))
	checked_valid: list[dict] = []
	for row in valid:
		if row["warehouse"] and row["warehouse"] not in known_warehouses:
			errors.append({"line": row["line"], "code": "unknown_warehouse", "field": "warehouse"})
		else:
			checked_valid.append(row)
	valid = checked_valid

	warehouse = (warehouse or "").strip()
	needs_warehouse = any(float(row["opening_qty"]) > 0 and not row["warehouse"] for row in valid)
	if needs_warehouse and not warehouse:
		errors.append({"line": 0, "code": "warehouse_required", "field": "warehouse"})
	elif warehouse and not frappe.db.exists("Warehouse", warehouse):
		errors.append({"line": 0, "code": "unknown_warehouse", "field": "warehouse"})

	return {
		"supplier": supplier,
		"warehouse": warehouse,
		"valid": valid,
		"errors": errors,
		"total_rows": len(rows),
		"sha256": hashlib.sha256(payload).hexdigest(),
	}


def _default_warehouse(names: list[str]) -> str:
	"""The store warehouse for the import page, Arabic first then legacy."""
	user_default = str(frappe.defaults.get_user_default("Warehouse") or "")
	company = str(
		frappe.defaults.get_global_default("company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or ""
	)
	abbr = str(frappe.get_cached_value("Company", company, "abbr") or "") if company else ""
	legacy = LEGACY_WAREHOUSE_BASES[WAREHOUSE_STORES]
	if abbr:
		preferred = resolve_warehouse(names, WAREHOUSE_STORES, legacy_base=legacy, abbr=abbr)
	else:
		preferred = resolve_warehouse(names, WAREHOUSE_STORES, legacy_base=legacy)
	if preferred in names:
		return preferred
	return user_default


@frappe.whitelist()  # type: ignore[untyped-decorator]
def get_item_import_options() -> dict:
	"""Suppliers, groups and warehouses for the import page dropdowns."""
	_require_item_create()
	suppliers = frappe.get_all(
		"Supplier",
		filters={"disabled": 0},
		fields=["name", "supplier_name"],
		order_by="supplier_name asc",
		limit_page_length=0,
	)
	warehouses = frappe.get_all(
		"Warehouse", filters={"disabled": 0}, fields=["name"], order_by="name asc", limit_page_length=0
	)
	names = [row.name for row in warehouses]
	default_warehouse = _default_warehouse(names)
	return {
		"suppliers": suppliers,
		"item_groups": frappe.get_all("Item Group", pluck="name", order_by="name asc", limit_page_length=0),
		"warehouses": names,
		"default_warehouse": default_warehouse,
	}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def preview_item_import(
	supplier: str = "", warehouse: str = "", file_b64: str = "", filename: str = ""
) -> dict:
	"""Validate the workbook and return per-row results. Writes nothing."""
	_require_item_create()
	payload = _decode_upload(file_b64, filename)
	result = _validate(supplier, warehouse, payload)
	return {
		"supplier": result["supplier"],
		"warehouse": result["warehouse"],
		"valid": result["valid"],
		"errors": result["errors"],
		"total_rows": result["total_rows"],
	}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def commit_item_import(
	supplier: str = "", warehouse: str = "", file_b64: str = "", filename: str = ""
) -> dict:
	"""Create every valid row in one transaction (all-or-nothing)."""
	_require_item_create()
	payload = _decode_upload(file_b64, filename)
	result = _validate(supplier, warehouse, payload)
	if result["errors"]:
		frappe.throw(_("Import cancelled: {0} problem(s) in the file").format(len(result["errors"])))
	if not result["valid"]:
		frappe.throw(_("The file has no item rows to import"))

	from dukkan_guard.desk_api import create_item_with_opening_stock

	created: list[dict] = []
	try:
		for row in result["valid"]:
			opening_qty = float(row["opening_qty"])
			created_item = create_item_with_opening_stock(
				catalog_code=row["catalog_code"],
				item_name=row["item_name"],
				item_group=row["item_group"],
				barcode=row["barcode"],
				image=row["image"],
				selling_price=row["selling_price"],
				wholesale_price=row["wholesale_price"],
				buying_price=row["buying_price"],
				accepted_qty=row["opening_qty"],
				warehouse=(row["warehouse"] or result["warehouse"]) if opening_qty > 0 else "",
				post_opening_stock=1 if opening_qty > 0 else 0,
			)
			item = frappe.get_doc("Item", created_item["item_code"])
			item.append(
				"supplier_items",
				{"supplier": result["supplier"], "supplier_part_no": row["catalog_code"]},
			)
			item.save(ignore_permissions=True)
			created.append(
				{
					"item_code": created_item["item_code"],
					"catalog_code": row["catalog_code"],
					"item_name": row["item_name"],
				}
			)
	except Exception as error:
		frappe.db.rollback()
		frappe.throw(_("Import failed and was rolled back: {0}").format(error))

	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"subject": "Item import: {0} items for supplier {1} ({2})".format(
				len(created), result["supplier"], result["sha256"][:12]
			),
			"user": frappe.session.user,
			"full_name": frappe.utils.get_fullname(frappe.session.user),
			"status": "Success",
			"event_time": now_datetime(),
		}
	).insert(ignore_permissions=True)

	return {"created": created, "count": len(created), "supplier": result["supplier"]}


@frappe.whitelist()  # type: ignore[untyped-decorator]
def item_import_template() -> dict:
	"""A blank workbook with a highlighted header row (base64 for the page)."""
	_require_item_create()
	import openpyxl
	from openpyxl.styles import Alignment, Font, PatternFill
	from openpyxl.utils import get_column_letter

	example_row = [
		"RD-001",
		"صنف تجريبي",
		DEFAULT_ITEM_GROUP,
		"دستة",
		"10",
		"120",
		"144",
		"132",
		"",
		"المخزن",
	]
	workbook = openpyxl.Workbook()
	sheet = workbook.active
	# DEC-166: Arabic headers on an LTR sheet; columns and rows are sized so
	# the Arabic labels fit without truncation.
	sheet.sheet_view.rightToLeft = False
	sheet.append(TEMPLATE_HEADERS)
	sheet.append(example_row)
	# DEC-159: highlight the header row (black bold centred text on
	# yellow) so the column names stand out from the data rows.
	header_fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")
	header_font = Font(bold=True, color="000000", size=12)
	header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True, readingOrder=1)
	for cell in sheet[1]:
		cell.fill = header_fill
		cell.font = header_font
		cell.alignment = header_alignment
	for index, (header, sample) in enumerate(zip(TEMPLATE_HEADERS, example_row, strict=True), start=1):
		width = max(len(header), len(sample)) + 6
		sheet.column_dimensions[get_column_letter(index)].width = max(18, min(36, width))
	sheet.row_dimensions[1].height = 34
	sheet.row_dimensions[2].height = 24
	buffer = io.BytesIO()
	workbook.save(buffer)
	return {
		"filename": "dukkan-item-import-template.xlsx",
		"content_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
	}
