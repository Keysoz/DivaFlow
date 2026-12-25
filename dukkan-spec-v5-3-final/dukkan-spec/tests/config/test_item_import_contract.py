"""ENH-ITEM-IMPORT wiring contracts (DEC-147), checkable without a bench.

The workbook parsing itself needs the site (openpyxl + Frappe), so these
tests pin the governed wiring: preview writes nothing, commit goes
through the DEC-145-aware creator in one transaction, the Desk page is
registered like the settings pages, and the template headers match the
rules-engine aliases.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "item_import.py"
PAGE_DIR = (
    ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "dukkan_desk" / "page" / "dukkan_item_import"
)
PAGE_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_item_import.js"
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_desk.js"
RULES = ROOT / "packages" / "rules-engine" / "src" / "rules_engine" / "item_import.py"


def test_endpoints_require_item_create_and_reuse_the_governed_creator() -> None:
    source = GUARD.read_text(encoding="utf-8")
    for endpoint in (
        "preview_item_import",
        "commit_item_import",
        "item_import_template",
        "get_item_import_options",
    ):
        assert f"def {endpoint}(" in source, endpoint
    assert source.count("_require_item_create()") >= 3
    assert 'frappe.has_permission("Item", "create")' in source
    # Creation goes through the DEC-145-aware single-item creator: the
    # internal ID is generated there, never taken from the sheet.
    assert "from dukkan_guard.desk_api import create_item_with_opening_stock" in source
    assert "catalog_code=row[" in source
    assert '"item_code": row[' not in source and "item_code=row[" not in source


def test_commit_is_all_or_nothing_and_audited() -> None:
    source = GUARD.read_text(encoding="utf-8")
    commit = source[source.index("def commit_item_import") :]
    assert "frappe.db.rollback()" in commit
    assert "Import failed and was rolled back" in commit
    assert '"doctype": "Activity Log"' in commit
    # Item Supplier link for the chosen supplier.
    assert '"supplier_items"' in commit
    assert '"supplier": result["supplier"]' in commit


def test_preview_writes_nothing() -> None:
    source = GUARD.read_text(encoding="utf-8")
    preview = source[
        source.index("def preview_item_import") : source.index("def commit_item_import")
    ]
    assert ".insert(" not in preview
    assert ".save(" not in preview
    assert "create_item_with_opening_stock" not in preview


def test_desk_page_registered_like_the_settings_pages() -> None:
    assert (PAGE_DIR / "dukkan_item_import.json").exists()
    assert (PAGE_DIR / "dukkan_item_import.js").exists()
    page_js = (PAGE_DIR / "dukkan_item_import.js").read_text(encoding="utf-8")
    assert 'frappe.pages["dukkan-item-import"].on_page_load' in page_js
    assert "/assets/dukkan_desk/js/dukkan_item_import.js" in page_js
    desk_js = DESK_JS.read_text(encoding="utf-8")
    assert '"dukkan-item-import"' in desk_js  # DUKKAN_PAGES theme slug
    render_js = PAGE_JS.read_text(encoding="utf-8")
    assert "preview_item_import" in render_js
    assert "commit_item_import" in render_js
    assert "item_import_template" in render_js
    # DEC-147 follow-up: reachable from Dashboard -> Inventory, and the
    # page roles cover the purchasers who actually import supplier files
    # (the API still requires Item create, so this is visibility only).
    flow_js = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
    ).read_text(encoding="utf-8")
    assert 't("Import Items")' in flow_js
    assert 'href: "/desk/dukkan-item-import"' in flow_js
    page_doc = json.loads((PAGE_DIR / "dukkan_item_import.json").read_text(encoding="utf-8"))
    roles = {row["role"] for row in page_doc["roles"]}
    assert roles == {
        "System Manager",
        "Stock Manager",
        "Stock User",
        "Purchase Manager",
        "Purchase User",
    }


def test_template_carries_image_and_warehouse_columns() -> None:
    guard = GUARD.read_text(encoding="utf-8")
    headers = re.search(r"TEMPLATE_HEADERS = \[(.*?)\]", guard, re.S)
    assert headers, "TEMPLATE_HEADERS missing"
    names = re.findall(r'"([^"]+)"', headers.group(1))
    # DEC-166: headers are Arabic on an LTR sheet, with room for the text.
    assert names == [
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
    # DEC-159/DEC-183: the template no longer carries Image, while المخزن
    # (warehouse) is a governed tenth column for imported stock.
    assert "Image" not in names and "Warehouse" not in names
    assert names[-1] == "المخزن"
    assert "rightToLeft = False" in guard
    assert "readingOrder=1" in guard
    assert "wrap_text=True" in guard
    assert "sheet.column_dimensions[get_column_letter(index)].width" in guard
    assert "sheet.row_dimensions[1].height" in guard
    assert "sheet.row_dimensions[2].height" in guard
    # Per-row warehouse overrides the page warehouse at commit; unknown
    # row warehouses are line errors; the image reaches the creator.
    assert 'row["warehouse"] or result["warehouse"]' in guard
    assert 'image=row["image"]' in guard
    assert '"unknown_warehouse", "field": "warehouse"' in guard
    desk_api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )
    creator = desk_api[desk_api.index("def create_item_with_opening_stock") :]
    assert 'image: str = ""' in creator
    assert 'item_values["image"]' in creator
    assert "invalid_image" in PAGE_JS.read_text(encoding="utf-8")
    # DEC-158/DEC-159: the downloaded template highlights its header row
    # — yellow fill, black bold centred text.
    assert "PatternFill" in guard
    assert '"FFFF00"' in guard
    assert "cell.fill = header_fill" in guard
    assert "cell.font = header_font" in guard
    assert "cell.alignment = header_alignment" in guard
    assert 'horizontal="center"' in guard and 'vertical="center"' in guard


def test_template_example_row_and_fallback_are_arabic() -> None:
    """DEC-170: the template sample and blank-group fallback use Arabic names."""
    guard = GUARD.read_text(encoding="utf-8")
    assert '"RD-001"' in guard
    assert '"صنف تجريبي"' in guard
    example = re.search(r"example_row = \[(.*?)\]", guard, re.S)
    assert example and "DEFAULT_ITEM_GROUP" in example.group(1)
    assert '"dukkan-item-import-template.xlsx"' in guard
    rules = RULES.read_text(encoding="utf-8")
    assert "from rules_engine.record_names import DEFAULT_ITEM_GROUP" in rules
    assert 'item_group = _cell_text(row.get("item_group")) or DEFAULT_ITEM_GROUP' in rules
    from rules_engine import record_names

    assert record_names.DEFAULT_ITEM_GROUP == "عام"


def test_template_headers_match_the_rules_aliases() -> None:
    guard = GUARD.read_text(encoding="utf-8")
    rules = RULES.read_text(encoding="utf-8")
    headers = re.search(r"TEMPLATE_HEADERS = \[(.*?)\]", guard, re.S)
    assert headers, "TEMPLATE_HEADERS missing"
    for header in re.findall(r'"([^"]+)"', headers.group(1)):
        assert header.lower() in rules.lower(), header
    # Every Arabic header is a rules-engine alias, not a translated literal.
    for header in re.findall(r'"([^"]+)"', headers.group(1)):
        assert f'"{header}"' in rules, header
    assert "validate_import_rows" in guard
    assert "rows_from_sheet" in guard
