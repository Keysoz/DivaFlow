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
GUARD = ROOT / "apps" / "diva_guard" / "diva_guard" / "item_import.py"
PAGE_DIR = ROOT / "apps" / "diva_desk" / "diva_desk" / "diva_desk" / "page" / "diva_item_import"
PAGE_JS = ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_item_import.js"
DESK_JS = ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_desk.js"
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
    assert "from diva_guard.desk_api import create_item_with_opening_stock" in source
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
    assert (PAGE_DIR / "diva_item_import.json").exists()
    assert (PAGE_DIR / "diva_item_import.js").exists()
    page_js = (PAGE_DIR / "diva_item_import.js").read_text(encoding="utf-8")
    assert 'frappe.pages["diva-item-import"].on_page_load' in page_js
    assert "/assets/diva_desk/js/diva_item_import.js" in page_js
    desk_js = DESK_JS.read_text(encoding="utf-8")
    assert '"diva-item-import"' in desk_js  # DIVA_PAGES theme slug
    render_js = PAGE_JS.read_text(encoding="utf-8")
    assert "preview_item_import" in render_js
    assert "commit_item_import" in render_js
    assert "item_import_template" in render_js
    # DEC-147 follow-up: reachable from Dashboard -> Inventory, and the
    # page roles cover the purchasers who actually import supplier files
    # (the API still requires Item create, so this is visibility only).
    flow_js = (
        ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_flow.js"
    ).read_text(encoding="utf-8")
    assert 't("Import Items")' in flow_js
    assert 'href: "/desk/diva-item-import"' in flow_js
    page_doc = json.loads((PAGE_DIR / "diva_item_import.json").read_text(encoding="utf-8"))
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
    # DEC-159: the template itself no longer carries Image/Warehouse
    # (the import still accepts them when a sheet includes the headers).
    assert "Image" not in names and "Warehouse" not in names
    assert names[-1] == "Barcode"
    # Per-row warehouse overrides the page warehouse at commit; unknown
    # row warehouses are line errors; the image reaches the creator.
    assert 'row["warehouse"] or result["warehouse"]' in guard
    assert 'image=row["image"]' in guard
    assert '"unknown_warehouse", "field": "warehouse"' in guard
    desk_api = (ROOT / "apps" / "diva_guard" / "diva_guard" / "desk_api.py").read_text(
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
    assert 'Alignment(horizontal="center"' in guard


def test_template_headers_match_the_rules_aliases() -> None:
    guard = GUARD.read_text(encoding="utf-8")
    rules = RULES.read_text(encoding="utf-8")
    headers = re.search(r"TEMPLATE_HEADERS = \[(.*?)\]", guard, re.S)
    assert headers, "TEMPLATE_HEADERS missing"
    for header in re.findall(r'"([^"]+)"', headers.group(1)):
        assert header.lower() in rules.lower(), header
    assert "validate_import_rows" in guard
    assert "rows_from_sheet" in guard
