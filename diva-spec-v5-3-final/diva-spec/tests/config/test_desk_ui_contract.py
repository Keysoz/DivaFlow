"""The Desk UI contract for the owner's ENH-E-05 follow-up corrections (DEC-97, DEC-100).

These are static checks on the client layer because the behaviour itself
(buttons, dialogs, Enter) only exists in a browser; the live browser checks are
recorded in `docs/appendix-erpnext-verification.md` and the server half is
covered by `scripts/test_desk_workflows.py`.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DESK_JS = ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "diva_desk.js"
POS_PATCHES = ROOT / "infra" / "posnext-patches" / "v2.0.0"
QUICK_ENTRY_JS = (
    ROOT / "apps" / "diva_desk" / "diva_desk" / "public" / "js" / "party_quick_entry.js"
)


def desk_js() -> str:
    return DESK_JS.read_text(encoding="utf-8")


def test_purchase_receipt_keeps_the_one_erpnext_primary_action() -> None:
    """No Save/Submit split: the Desk must not override the primary action."""
    source = desk_js()
    assert "set_primary_action" not in source
    assert "Save & Submit" not in source


def test_print_is_its_own_button_and_sharing_is_one_dropdown() -> None:
    source = desk_js()
    start = source.index("function add_share_buttons")
    block = source[start : source.index("function fieldname_of", start)]
    assert 'frm.add_custom_button(__("Print")' in block
    assert 'frm.add_custom_button(\n\t\t\t__("Download PDF")' in block
    assert '__("Open in WhatsApp"), () => open_whatsapp(frm), __("Share")' in block
    assert block.count('__("Share")') == 2


def test_add_new_item_dialog_is_restored_on_every_surface() -> None:
    source = desk_js()
    assert "function open_item_dialog" in source
    assert "function add_new_item_dialog" in source
    # The Item list "Add" opens the Diva dialog, not the standard quick entry.
    assert 'if (doctype === "Item" && is_item_list_route())' in source
    # Purchase Receipt, Purchase Invoice and Sales Invoice each offer it.
    assert source.count('frm.add_custom_button(__("Add New Item")') == 3
    # Document mode must not post a second opening reconciliation.
    assert "post_opening_stock: 0" in source
    assert "post_opening_stock: 1" in source


def test_edit_in_full_is_offered_by_both_dialogs() -> None:
    """DEC-100: the dialog can hand its values to the full Item form."""
    source = desk_js()
    assert "function open_item_full_form" in source
    assert "function item_form_defaults" in source
    # Both the Item-list dialog and the document dialog offer it.
    assert source.count('secondary_action_label: __("Edit in full")') == 2
    # The handoff is applied once on the new Item form.
    assert "ITEM_FORM_DEFAULTS_KEY" in source
    assert 'frappe.ui.form.on("Item", {\n\t\trefresh(frm)' in source
    # Buying and wholesale prices are carried into the full form.
    assert "custom_buying_price" in source
    assert "custom_wholesale_price" in source


def test_item_has_the_owner_approved_price_fields() -> None:
    """DEC-100 amendment: two governed Item fields carry the buying/wholesale price."""
    config = (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    for fieldname in ("custom_buying_price", "custom_wholesale_price"):
        assert f"fieldname: {fieldname}" in config, fieldname
    assert "fieldname: custom_buying_price\n    label: Buying Price (EGP/Dozen)" in config
    assert "fieldname: custom_wholesale_price\n    label: Wholesale Price (EGP/Dozen)" in config
    events = (ROOT / "apps" / "diva_guard" / "diva_guard" / "events.py").read_text(encoding="utf-8")
    assert "def sync_item_price_fields" in events
    assert '"Standard Buying"' in events
    assert '"Wholesale"' in events
    desk_api = (ROOT / "apps" / "diva_guard" / "diva_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )
    # The entered opening balance is kept on the Item so its form shows it.
    assert '"opening_stock": float(qty)' in desk_api


def test_enter_on_item_stock_and_price_fields_never_opens_the_image_upload() -> None:
    source = desk_js()
    start = source.index("const ITEM_SAFE_NEXT")
    block = source[start : source.index("function handle_item_enter", start)]
    assert 'opening_stock: "standard_rate"' in block
    assert 'standard_rate: "stock_uom"' in block
    assert 'stock_uom: "description"' in block
    assert "handle_item_enter(event)" in source


def test_pos_next_groups_the_same_share_actions() -> None:
    patches = sorted(POS_PATCHES.glob("0016-*.patch"))
    assert len(patches) == 1, patches
    patch = patches[0].read_text(encoding="utf-8")
    assert "+" in patch
    assert "Dropdown" in patch
    assert '__("Share")' in patch
    assert "Download PDF" in patch
    assert "Open in WhatsApp" in patch
    assert '<Button @click="handlePrint">' in patch


def test_item_label_print_buttons() -> None:
    """DEC-100 follow-up: print the item code + barcode from the Item form and list."""
    source = desk_js()
    # Item form: Print Label opens the count dialog (default = opening stock).
    assert 'frm.add_custom_button(__("Print Label"), () =>' in source
    assert "print_label_dialog({" in source
    # Item list: Print Labels fetches opening stock, then opens the per-item dialog.
    assert 'listview.page.add_action_item(__("Print Labels"), () =>' in source
    assert "listview.get_checked_items()" in source
    assert '"diva_guard.desk_api.item_opening_stock"' in source
    assert "print_labels_dialog(" in source
    # The label shows the code and the barcode only (no name line).
    start = source.index("function label_block")
    block = source[start : source.index("function open_label_window", start)]
    assert 'class="code"' in block
    assert 'class="name"' not in block
    assert "ean13Svg(barcode)" in block
    # One label per page, one print window for all labels.
    assert "page-break-after" in source
    assert "function open_label_window" in source
    # One count per item in the many-items dialog; single item uses one field.
    assert 'label: __("Number of labels")' in source
    assert "count_${index}" in source
    assert "Math.max(1, opening)" in source


def test_item_opening_stock_endpoint() -> None:
    desk_api = (ROOT / "apps" / "diva_guard" / "diva_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )
    assert "def item_opening_stock" in desk_api
    assert '"opening_stock"' in desk_api
    assert "frappe.parse_json" in desk_api


def test_item_code_is_re_shown_on_saved_items() -> None:
    """Frappe hides the autoname field after save; the owner wants it visible."""
    source = desk_js()
    assert 'frm.toggle_display("item_code", true)' in source


def test_item_price_fields_can_be_backfilled() -> None:
    events = (ROOT / "apps" / "diva_guard" / "diva_guard" / "events.py").read_text(encoding="utf-8")
    assert "def backfill_item_price_fields" in events
    assert '"Wholesale Of The Wholesale"' in events
    assert "last_purchase_rate" in events
    assert 'frappe.only_for("System Manager")' in events


def test_add_item_errors_keep_the_dialog_open() -> None:
    """DEC-100 follow-up: a duplicate code must not close the dialog or lose input."""
    source = desk_js()
    # The old pattern (hide before the call) is gone from both item dialogs, and
    # both handlers now receive the dialog so they can keep it open.
    for function in ("function open_item_dialog", "function add_new_item_dialog"):
        start = source.index(function)
        block = source[start : source.index("secondary_action_label", start)]
        assert "dialog.hide();\n\t\t\t\tfrappe.dom.freeze(" not in block
        assert "show_create_error(error, dialog)" in block
        assert "frappe.dom.unfreeze();" in block
    assert ".catch(show_create_error)" not in source
    # The handler parses the server messages and focuses the item code to fix.
    assert "function call_server" in source
    assert "function server_error_message" in source
    assert "error._server_messages" in source
    assert "error.exception" in source
    assert "ValidationError: () => {}" in source
    assert "dialog.fields_dict.item_code" in source
    assert 'field.$input.trigger("focus")' in source


def test_diva_store_shortcuts_start_the_page_and_show_icons() -> None:
    """DEC-90/DEC-130: the Diva Store shortcuts come first and carry icons."""
    desk = (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    config = yaml.safe_load(desk)
    store = next(w for w in config["workspaces"] if w["name"] == "Diva Store")
    blocks = store["content"]
    # DEC-138: the page opens with the greeting header, then KPIs.
    assert blocks[0]["type"] == "header" and "Welcome back" in blocks[0]["text"]
    first_shortcut = next(b for b in blocks if b["type"] == "shortcut")
    assert first_shortcut["shortcut_name"] == "Open POS"
    # The two Sales Invoice shortcuts are present with icons.
    labels = {row["label"]: row for row in store["shortcuts"]}
    assert labels["New Sales Invoice"]["doc_view"] == "New"
    assert all(row.get("icon") for row in store["shortcuts"])
    # Frappe's shortcut widget ignores the icon, so diva_desk re-applies it.
    source = desk_js()
    assert "function decorate_workspace_shortcuts" in source
    assert 'frappe.utils.icon(icon, "sm")' in source


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= char <= "\u06ff" for char in text)


def test_workspaces_follow_the_sectioned_dashboard_pattern() -> None:
    """DEC-130: every Diva workspace is daily shortcuts, a KPI strip,
    charts grouped under section headers, then link cards."""
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    )
    expected_cards = {
        # DEC-132: Sales/Purchase/Inventory/Accounts are shortcut bands on
        # Diva Store; the section cards below mirror them (DEC-138).
        "Diva Store": [
            "Sales",
            "Purchasing",
            "Inventory",
            "Accounts",
            "Reports",
            "Guard",
            "Configuration",
        ],
        "Diva Reports": ["Statements", "Financial Reports", "Stock Reports", "Setup"],
        "Diva Guard": ["Rules", "Approvals", "Operations", "System"],
    }
    expected_shortcuts = {"Diva Store": 27, "Diva Reports": 8, "Diva Guard": 8}
    for workspace in config["workspaces"]:
        name = workspace["name"]
        if name not in expected_cards:
            continue
        blocks = workspace["content"]
        shortcut_labels = [row["label"] for row in workspace["shortcuts"]]
        chart_labels = [row["label"] for row in workspace["charts"]]
        card_labels = [row["label"] for row in workspace["number_cards"]]
        # Band 1: Arabic-primary shortcut band(s) open the workspace.
        # Diva Store opens with its greeting header, then KPIs and the
        # Quick Actions band (DEC-138); the other workspaces keep the
        # DEC-130 daily-shortcuts band.
        if name == "Diva Store":
            assert "Welcome back" in blocks[0]["text"], name
        else:
            assert _has_arabic(blocks[0]["text"]), name
            assert "Daily shortcuts" in blocks[0]["text"], name
        assert any(b["type"] == "shortcut" for b in blocks[:14]), name
        assert len(workspace["shortcuts"]) == expected_shortcuts[name], name
        assert len(set(shortcut_labels)) == len(shortcut_labels), name
        # Band 2: exactly one KPI strip. Diva Store carries six cards
        # (DEC-138 Overview); the others keep four.
        kpis = [b for b in blocks if b["type"] == "number_card"]
        assert len(kpis) == (6 if name == "Diva Store" else 4), name
        # Band 3: charts under Arabic-primary section headers.
        chart_blocks = [b for b in blocks if b["type"] == "chart"]
        assert len(chart_blocks) >= 2, name
        for block in blocks:
            if block["type"] == "header":
                # The greeting header is personalised by JS at runtime
                # (DEC-138); every other header is bilingual-static.
                if "Welcome back" in block["text"]:
                    continue
                assert _has_arabic(block["text"]), (name, block["text"])
        # Band 5 last: cards trail the content and mirror the Card Breaks.
        cards = [b["card_name"] for b in blocks if b["type"] == "card"]
        assert cards == expected_cards[name], name
        assert [b["type"] for b in blocks[-len(cards) :]] == ["card"] * len(cards), name
        breaks = [row["label"] for row in workspace["links"] if row["type"] == "Card Break"]
        assert breaks == cards, name
        # Every content block resolves to a declared child row.
        for block in blocks:
            if block["type"] == "shortcut":
                assert block["shortcut_name"] in shortcut_labels, (name, block)
            elif block["type"] == "chart":
                assert block["chart_name"] in chart_labels, (name, block)
            elif block["type"] == "number_card":
                assert block["number_card_name"] in card_labels, (name, block)
    # The Guard workspace stays manager-only (DEC-104).
    guard = next(w for w in config["workspaces"] if w["name"] == "Diva Guard")
    roles = [row["role"] for row in guard["roles"]]
    assert "System Manager" in roles and "Accounts User" in roles
    # New charts/cards are declared once, on the right documents.
    charts = {row["name"]: row for row in config["dashboard_charts"]}
    stock = charts["Diva Stock Value by Warehouse"]
    assert stock["document_type"] == "Bin" and stock["group_by_based_on"] == "warehouse"
    assert stock["aggregate_function_based_on"] == "stock_value"
    overrides = charts["Diva Overrides by Document"]
    assert overrides["document_type"] == "Diva Override Approval"
    assert overrides["group_by_based_on"] == "voucher_doctype"
    cards = {row["name"]: row for row in config["number_cards"]}
    assert cards["Diva Overrides Today"]["document_type"] == "Diva Override Approval"
    # Their labels have Arabic translations (DEC-130).
    app_config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    translated = {
        record["match"]["source_text"]: record["set"]["translated_text"]
        for record in app_config["records"]
        if record.get("doctype") == "Translation"
    }
    for source in ("Overrides Today", "Stock Value by Warehouse", "Overrides by Document"):
        assert source in translated and _has_arabic(translated[source]), source


def test_diva_store_action_sections() -> None:
    """DEC-132/138: Diva Store bands are Sales / Purchase / Inventory /
    Accounts under a Quick Actions row.

    "New ..." actions are shortcuts because only Workspace Shortcut rows
    carry `doc_view` (card links cannot open a New document).
    """
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    )
    store = next(w for w in config["workspaces"] if w["name"] == "Diva Store")
    bands: dict[str, list[str]] = {}
    current = ""
    for block in store["content"]:
        if block["type"] == "header":
            current = block["text"]
        elif block["type"] == "shortcut":
            bands.setdefault(current, []).append(block["shortcut_name"])
        elif block["type"] in ("number_card", "chart", "card"):
            current = ""
    by_suffix = {}
    for header, names in bands.items():
        for suffix in ("Sales", "Purchase", "Inventory", "Accounts", "Quick Actions"):
            if f"· {suffix}" in header:
                by_suffix[suffix] = names
    assert by_suffix["Quick Actions"] == [
        "Open POS",
        "New Sales Invoice",
        "Purchase with Invoice",
        "Receive Goods Only",
        "New Customer",
        "New Supplier",
    ]
    assert by_suffix["Sales"] == [
        "Open POS",
        "New Sales Invoice",
        "Sales Invoices",
        "Customers",
        "New Customer",
    ]
    assert by_suffix["Purchase"] == [
        "Purchase with Invoice",
        "Receive Goods Only",
        "Purchase Invoices",
        "Purchase Receipts",
        "Suppliers",
        "New Supplier",
    ]
    assert by_suffix["Inventory"] == [
        "New Item",
        "Items",
        "Product Info",
        "New Stock Entry",
        "Stock Entries",
        "New Stock Reconciliation",
        "Stock Reconciliations",
        "Stock Balance",
        "Stock Ledger",
        "Warehouses",
        "Batches",
    ]
    assert by_suffix["Accounts"] == [
        "Payment Entries",
        "New Payment Entry",
        "Party Statement",
        "Accounts Receivable",
        "Accounts Payable",
    ]
    assert "MISC" not in by_suffix
    shortcuts = {row["label"]: row for row in store["shortcuts"]}
    for label, doctype in (
        ("New Sales Invoice", "Sales Invoice"),
        ("New Customer", "Customer"),
        ("Purchase with Invoice", "Purchase Invoice"),
        ("Receive Goods Only", "Purchase Receipt"),
        ("New Supplier", "Supplier"),
        ("New Item", "Item"),
        ("New Payment Entry", "Payment Entry"),
        ("New Stock Entry", "Stock Entry"),
        ("New Stock Reconciliation", "Stock Reconciliation"),
    ):
        assert shortcuts[label]["link_to"] == doctype, label
        assert shortcuts[label].get("doc_view") == "New", label
    assert shortcuts["Product Info"]["url"] == "/product_info"
    assert shortcuts["Stock Balance"]["type"] == "Report"
    assert shortcuts["Stock Ledger"]["type"] == "Report"
    assert shortcuts["Stock Ledger"]["link_to"] == "Stock Ledger"
    assert all(row.get("icon") for row in store["shortcuts"])
    # Section bands hide by role (DEC-131/132); fail-open + admin escape.
    source = desk_js()
    assert "function hide_workspace_sections_by_role()" in source
    assert '.closest(".ce-block")' in source
    for section in ("Sales", "Purchase", "Inventory", "Accounts"):
        assert f"{section}:" in source, section
    # New labels have Arabic translations (DEC-132).
    app_config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    translated = {
        record["match"]["source_text"]: record["set"]["translated_text"]
        for record in app_config["records"]
        if record.get("doctype") == "Translation"
    }
    for source_text in (
        "New Sales Invoice",
        "New Customer",
        "Purchase with Invoice",
        "Receive Goods Only",
        "New Supplier",
        "New Item",
        "Inventory",
        "New Stock Entry",
        "Batches",
        "Quick Actions",
    ):
        assert source_text in translated and _has_arabic(translated[source_text]), source_text


def test_app_visibility_is_admin_only_for_guard_and_pos() -> None:
    """DEC-105: the Administrator/System Manager sees every app; every other
    user sees ERPNext and Diva Store (POS and Guard open from the dashboard)."""
    perms = (ROOT / "apps" / "diva_guard" / "diva_guard" / "permissions.py").read_text(
        encoding="utf-8"
    )
    assert "def can_see_admin_apps" in perms
    assert "System Manager" in perms
    hooks = (ROOT / "apps" / "diva_guard" / "diva_guard" / "hooks.py").read_text(encoding="utf-8")
    assert 'has_permission": "diva_guard.permissions.can_see_admin_apps"' in hooks
    reports = (ROOT / "apps" / "custom_reports" / "custom_reports" / "hooks.py").read_text(
        encoding="utf-8"
    )
    # The Diva Store tile must show for every desk user.
    assert '"has_permission":' not in reports
    patches = sorted((ROOT / "infra" / "posnext-patches" / "v2.0.0").glob("0017-*.patch"))
    assert len(patches) == 1, patches
    admin_tile = sorted((ROOT / "infra" / "posnext-patches" / "v2.0.0").glob("0019-*.patch"))
    assert len(admin_tile) == 1, admin_tile
    patch = admin_tile[0].read_text(encoding="utf-8")
    assert "pos_next.permissions.can_see_admin_apps" in patch
    assert '"route": "/app/posnext"' in patch


def test_share_and_dialog_strings_have_arabic_translations() -> None:
    config = (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    for source_text in (
        "Share",
        "Create Item & Add Line",
        "Opening Stock (Dozen)",
        "Quantity (Dozen)",
        "Source Warehouse",
        "Store WhatsApp number",
        "Edit in full",
        "Print Label",
        "Print Labels",
    ):
        assert f'source_text: "{source_text}"' in config, source_text


def test_party_quick_entry_drops_email_postal_and_state() -> None:
    """DEC-107: the supplier/customer quick entry keeps only what the shop uses."""
    source = QUICK_ENTRY_JS.read_text(encoding="utf-8")
    # The three removed inputs, and the two values the dialog pre-fills.
    for fieldname in ("email_address", "pincode", "state"):
        assert f'"{fieldname}"' in source, fieldname
    assert '"القاهرة"' in source
    assert '"Egypt"' in source
    # Both parties use the same dialog class.
    assert "frappe.ui.form.SupplierQuickEntryForm = " in source
    assert "frappe.ui.form.CustomerQuickEntryForm = " in source
    # An ERPNext upgrade must never break "Add Supplier".
    assert "typeof base.prototype.get_variant_fields" in source
    assert "return;" in source


def test_party_quick_entry_is_loaded_by_the_desk() -> None:
    hooks = (ROOT / "apps" / "diva_desk" / "diva_desk" / "hooks.py").read_text(encoding="utf-8")
    assert '"/assets/diva_desk/js/party_quick_entry.js"' in hooks
    assert '"/assets/diva_desk/js/diva_desk.js"' in hooks


def test_supplier_country_default_is_a_real_country_record() -> None:
    """DEC-107: the link value is `Egypt`; "مصر" is not a Country record."""
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    rows = [
        row
        for row in config["property_setters"]
        if row["doctype"] == "Supplier" and row["fieldname"] == "country"
    ]
    assert rows, "Supplier.country default is missing"
    assert rows[0]["property"] == "default"
    assert rows[0]["value"] == "Egypt"


def test_purchase_receipt_submit_opens_its_purchase_invoice() -> None:
    """DEC-108: submitting a receipt lands on the invoice it just created."""
    source = desk_js()
    assert 'frappe.ui.form.on("Purchase Receipt", {' in source
    assert "on_submit(frm)" in source
    assert '"diva_guard.desk_api.purchase_invoice_for_receipt"' in source
    assert 'frappe.set_route("Form", "Purchase Invoice", invoice)' in source
    # A missing invoice (or no permission) must leave the user on the receipt.
    assert "if (!invoice) {\n\t\t\t\t\t\treturn;\n\t\t\t\t\t}" in source
    assert 'frappe.model.can_read("Purchase Invoice")' in source


def test_purchase_invoice_lookup_is_read_only() -> None:
    """DEC-108: the lookup never creates, changes or submits anything."""
    api = (ROOT / "apps" / "diva_guard" / "diva_guard" / "desk_api.py").read_text(encoding="utf-8")
    body = api.split("def purchase_invoice_for_receipt", 1)[1].split("\n@frappe.whitelist", 1)[0]
    assert "frappe.db.get_all" in body
    assert 'has_permission("Purchase Receipt", "read"' in body
    assert 'has_permission("Purchase Invoice", "read"' in body
    for forbidden in (".insert(", ".submit(", "db_set", ".save("):
        assert forbidden not in body, forbidden
    # Only a draft or submitted invoice is returned, never a cancelled one.
    assert '"docstatus": ["<", 2]' in body


def test_workspace_shortcut_tiles_open_in_a_new_tab() -> None:
    """DEC-122 (amended): a shortcut tile on any workspace keeps it open.

    The behaviour only exists in a browser; this pins the contract to Frappe's
    documented `frappe.open_in_new_tab` flag (the Ctrl+click path) instead of
    rebuilding the route a second time. It applies to every module's
    workspace, not only the Diva ones, so no workspace allowlist may return.
    """
    source = desk_js()

    assert "NEW_TAB_WORKSPACES" not in source
    assert 'route[0] === "Workspaces" && Boolean(route[1])' in source
    assert 'target.closest(".shortcut-widget-box")' in source
    assert "frappe.open_in_new_tab = true;" in source
    # The flag must be cleared on the next tick or the next navigation leaks.
    assert "frappe.open_in_new_tab = false;" in source


def test_purchase_invoice_has_the_same_pay_button_as_a_sales_invoice() -> None:
    """The owner's Pay button: a submitted Purchase Invoice pays its supplier."""
    source = desk_js()
    assert 'PAY_PURCHASE_INVOICE_METHOD = "diva_guard.desk_api.pay_purchase_invoice"' in source

    block = source.split('frappe.ui.form.on("Purchase Invoice", {', 1)[1]
    block = block.split('frappe.ui.form.on("Payment Entry", {', 1)[0]
    assert "if (is_submitted(frm))" in block
    assert 'frm.add_custom_button(__("Pay")' in block
    assert "pay_invoice_dialog(frm, PAY_PURCHASE_INVOICE_METHOD)" in block
    assert "flt(frm.doc.outstanding_amount) > 0" in block
    # A debit note (return) is settled from the Return document, never Pay.
    assert "!frm.doc.is_return" in block
    # Print stays exactly where it was; this change only adds Pay.
    assert "add_share_buttons(frm, PURCHASE_INVOICE_PRINT_FORMAT);" in block

    dialog = source.split("function pay_invoice_dialog", 1)[1]
    dialog = dialog.split("function ", 1)[0]
    assert "method = PAY_INVOICE_METHOD" in dialog
    assert ".xcall(method, {" in dialog


def test_purchase_invoice_pay_endpoint_creates_a_supplier_payment() -> None:
    """A Pay Payment Entry debits Payable and credits the Cash/Bank mode account."""
    api = (ROOT / "apps" / "diva_guard" / "diva_guard" / "desk_api.py").read_text(encoding="utf-8")

    block = api.split("def pay_purchase_invoice", 1)[1].split("\n@frappe.whitelist", 1)[0]
    assert '_validate_payable_invoice("Purchase Invoice", invoice_name)' in block
    assert 'payment_type="Pay"' in block
    assert 'party_type="Supplier"' in block
    assert "party=invoice.supplier" in block

    shared = api.split("def _create_invoice_payment", 1)[1].split("\n@frappe.whitelist", 1)[0]
    # One creation path for both invoices; no duplicated payment rules.
    assert api.count('"doctype": "Payment Entry"') == 1
    assert '"payment_type": payment_type' in shared
    assert "default_payable_account" in shared
    assert "default_receivable_account" in shared
    assert '"reference_doctype": invoice_doctype' in shared
    # The human verification rule is untouched by the desk endpoint.
    assert "payment_reviewer" in api.split("def _create_invoice_payment", 1)[0]
    assert "verified" not in shared.lower()
    assert "docstatus = 1" not in shared.replace("docstatus != 1", "")


def test_pay_shortcut_and_translation_cover_both_invoices() -> None:
    """F8 pays either invoice; the new help label is translated in Arabic."""
    source = desk_js()
    assert '["F8", __("Pay the invoice")]' in source
    assert "isPurchaseInvoice ? PAY_PURCHASE_INVOICE_METHOD : PAY_INVOICE_METHOD" in source

    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    translated = {
        row["match"]["source_text"]: row["set"]["translated_text"]
        for row in config["records"]
        if row.get("doctype") == "Translation" and row["match"].get("language") == "ar"
    }
    assert translated["Pay the invoice"] == "سداد الفاتورة"
    # Strings reused by the Purchase Invoice dialog keep their Arabic.
    for key in ("Pay Invoice {0}", "Pay the full outstanding amount", "Payment failed"):
        assert key in translated, key
