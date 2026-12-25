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
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_desk.js"
POS_PATCHES = ROOT / "infra" / "posnext-patches" / "v2.0.0"
QUICK_ENTRY_JS = (
    ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "party_quick_entry.js"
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
    # The Item list "Add" opens the Dukkan dialog, not the standard quick entry.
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
    assert "fieldname: custom_buying_price\n    label: Buying Price (EGP/دستة)" in config
    assert "fieldname: custom_wholesale_price\n    label: Wholesale Price (EGP/دستة)" in config
    events = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "events.py").read_text(
        encoding="utf-8"
    )
    assert "def sync_item_price_fields" in events
    assert '"Standard Buying"' in events
    assert '"Wholesale"' in events
    desk_api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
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
    assert '"dukkan_guard.desk_api.item_opening_stock"' in source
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
    desk_api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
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
    events = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "events.py").read_text(
        encoding="utf-8"
    )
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
    # The handler parses the server messages and focuses the catalog code to fix (DEC-145).
    assert "function call_server" in source
    assert "function server_error_message" in source
    assert "error._server_messages" in source
    assert "error.exception" in source
    assert "ValidationError: () => {}" in source
    assert "dialog.fields_dict.catalog_code" in source
    assert 'field.$input.trigger("focus")' in source


def test_dukkan_store_shortcuts_start_the_page_and_show_icons() -> None:
    """DEC-139: the Dukkan page is one Custom Block; the other workspaces
    keep the shortcut tiles and their icon decoration."""
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    )
    store = next(w for w in config["workspaces"] if w["name"] == "Dukkan")
    assert [block["type"] for block in store["content"]] == ["custom_block"]
    # The four Quick Actions are rendered by the block from real routes.
    flow = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
    ).read_text(encoding="utf-8")
    for href in (
        "/desk/purchase-invoice/new",
        "/desk/purchase-receipt/new",
        "/desk/sales-invoice/new",
        "/pos/",
    ):
        assert href in flow, href
    # The reports/guard workspaces still use Frappe shortcut tiles.
    for workspace in ("Dukkan Reports", "Dukkan Guard"):
        entry = next(w for w in config["workspaces"] if w["name"] == workspace)
        assert entry["shortcuts"], workspace
        assert all(row.get("icon") for row in entry["shortcuts"]), workspace
    # Frappe's shortcut widget ignores the icon, so dukkan_desk re-applies it.
    source = desk_js()
    assert "function decorate_workspace_shortcuts" in source
    assert 'frappe.utils.icon(icon, "sm")' in source


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= char <= "\u06ff" for char in text)


def test_workspaces_follow_the_sectioned_dashboard_pattern() -> None:
    """DEC-130/139: Dukkan is the Dukkan Overview block; the reports and
    guard workspaces keep the daily-shortcuts, KPI, chart and card pattern."""
    config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "desk.yaml").read_text(encoding="utf-8")
    )
    workspaces = {workspace["name"]: workspace for workspace in config["workspaces"]}
    store = workspaces["Dukkan"]
    assert [block["type"] for block in store["content"]] == ["custom_block"]
    assert store["custom_blocks"] == [
        {"label": "Dukkan Dashboard", "custom_block_name": "Dukkan Dashboard"}
    ]

    expected_cards = {
        "Dukkan Reports": ["Statements", "Financial Reports", "Stock Reports", "Setup"],
        "Dukkan Guard": ["Rules", "Approvals", "Operations", "System", "Backup"],
    }
    expected_shortcuts = {
        "Dukkan Reports": 11,
        "Dukkan Guard": 9,
    }  # DEC-150: +2 saved-filter presets
    for name, cards in expected_cards.items():
        workspace = workspaces[name]
        blocks = workspace["content"]
        shortcut_labels = [row["label"] for row in workspace["shortcuts"]]
        chart_labels = [row["label"] for row in workspace["charts"]]
        card_labels = [row["label"] for row in workspace["number_cards"]]
        # Band 1: Arabic-primary shortcut band(s) open the workspace.
        assert _has_arabic(blocks[0]["text"]), name
        assert "Daily shortcuts" in blocks[0]["text"], name
        assert any(b["type"] == "shortcut" for b in blocks[:14]), name
        assert len(workspace["shortcuts"]) == expected_shortcuts[name], name
        assert len(set(shortcut_labels)) == len(shortcut_labels), name
        # Band 2: exactly one KPI strip.
        kpis = [b for b in blocks if b["type"] == "number_card"]
        assert len(kpis) == 4, name
        # Band 3: charts under Arabic-primary section headers.
        chart_blocks = [b for b in blocks if b["type"] == "chart"]
        assert len(chart_blocks) >= 2, name
        for block in blocks:
            if block["type"] == "header":
                assert _has_arabic(block["text"]), (name, block["text"])
        # Band 5 last: cards trail the content and mirror the Card Breaks.
        block_cards = [b["card_name"] for b in blocks if b["type"] == "card"]
        assert block_cards == cards, name
        assert [b["type"] for b in blocks[-len(block_cards) :]] == ["card"] * len(block_cards), name
        breaks = [row["label"] for row in workspace["links"] if row["type"] == "Card Break"]
        assert breaks == block_cards, name
        # Every content block resolves to a declared child row.
        for block in blocks:
            if block["type"] == "shortcut":
                assert block["shortcut_name"] in shortcut_labels, (name, block)
            elif block["type"] == "chart":
                assert block["chart_name"] in chart_labels, (name, block)
            elif block["type"] == "number_card":
                assert block["number_card_name"] in card_labels, (name, block)
    # The Guard workspace stays manager-only (DEC-104).
    guard = workspaces["Dukkan Guard"]
    roles = [row["role"] for row in guard["roles"]]
    assert "System Manager" in roles and "Accounts User" in roles
    # New charts/cards are declared once, on the right documents.
    charts = {row["name"]: row for row in config["dashboard_charts"]}
    stock = charts["Dukkan Stock Value by Warehouse"]
    assert stock["document_type"] == "Bin" and stock["group_by_based_on"] == "warehouse"
    assert stock["aggregate_function_based_on"] == "stock_value"
    overrides = charts["Dukkan Overrides by Document"]
    assert overrides["document_type"] == "Dukkan Override Approval"
    assert overrides["group_by_based_on"] == "voucher_doctype"
    cards = {row["name"]: row for row in config["number_cards"]}
    assert cards["Dukkan Overrides Today"]["document_type"] == "Dukkan Override Approval"
    # Their labels have Arabic translations (DEC-130).
    app_config = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    translated = {
        record["match"]["source_text"]: record["set"]["translated_text"]
        for record in app_config["records"]
        # DEC-183 delete:true records carry no "set" payload.
        if record.get("doctype") == "Translation" and "set" in record
    }
    for source in ("Overrides Today", "Stock Value by Warehouse", "Overrides by Document"):
        assert source in translated and _has_arabic(translated[source]), source


def test_dukkanflow_quick_actions_sit_above_analytics() -> None:
    """DEC-139: four Quick Actions, then the six analytics panels, at every
    breakpoint, with the reference alert banner above both."""
    flow = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_flow.js"
    ).read_text(encoding="utf-8")
    # DEC-172: New Sales Invoice is the first Quick Action, then purchasing.
    actions = flow[flow.index("const ACTIONS = [") : flow.index("function render_actions")]
    labels = [
        "New Sales Invoice",
        "New Purchase",
        "Receive Goods",
        "Open POS",
    ]
    positions = [actions.index('t("' + label + '")') for label in labels]
    assert positions == sorted(positions), positions
    assert actions.count("key:") == 4
    # Every action is permission-gated by the server capability map.
    assert actions.count("can: (can) =>") == 4
    # DOM order: actions before analytics (the requirement is structural,
    # not a CSS reorder that would break on mobile).
    assert flow.index("data-actions") < flow.index("data-analytics")
    # Alerts use the reference wording and only real categories.
    assert "items require attention:" in flow
    assert "1 item requires attention:" in flow
    assert "purchase receipts awaiting supplier invoices" in flow
    assert "low-stock items" in flow
    assert "overdue customer balances" in flow
    assert "pending Dukkan Guard approvals" in flow
    assert "Dukkan%20Low%20Stock" in flow
    assert "View Details" in flow
    # A zero-count category is dropped, never printed as "0 ...".
    assert "if (alerts." in flow
    # The six reference panels, in the reference order.
    panel_order = [
        "sales_trend",
        "sales_by_item_group",
        "payment_modes",
        "top_customers",
        "top_suppliers",
        "receivables_ageing",
    ]
    cursor = 0
    for key in panel_order:
        index = flow.index('"' + key + '"', cursor)
        cursor = index
    assert flow.count('key: "') >= len(panel_order)
    # No client-side database reads and no second chart library.
    assert "frappe.client.get_list" not in flow
    assert "frappe.desk.query_report" not in flow
    assert "frappe.Chart" not in flow
    # Every visible string is translated (the i18n coverage test owns the
    # completeness part; this catches a new literal that bypasses __()).
    css = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_flow.css"
    ).read_text(encoding="utf-8")
    assert "@media (max-width: 720px)" in css
    assert "grid-template-columns: repeat(3" in css
    # DEC-140: tinted Quick Action tiles with a hint line.
    for hint in ("Create purchase order", "Update stock", "Create invoice", "Start selling"):
        assert hint in flow, hint
    assert "df-action-hint" in css
    assert ".df-action--purple" in css
    # Six equal panels: no span classes survive in the stylesheet.
    assert "df-panel--wide" not in css
    assert "df-panel--full" not in css
    # The analytics grid follows the actions in the stylesheet's cascade too.
    assert ".df-panel-grid" in css


def test_dukkanflow_route_is_60vw_centered_and_sidebar_scoped() -> None:
    """DEC-140/DEC-156: 60vw centred main column (no data-page-route
    dependency), full width below 1100px, blue active pill scoped to
    this route only."""
    css = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_desk.css"
    ).read_text(encoding="utf-8")
    assert "body.dukkanflow-route .layout-main" in css
    assert "max-width: 60vw" in css
    assert "70vw" not in css
    assert "margin-inline: auto" in css
    assert '[data-page-route="Workspaces"] .layout-main' not in css
    route_block = css[css.index("body.dukkanflow-route .layout-main") :]
    assert "@media (max-width: 1100px)" in route_block
    assert "body.dukkanflow-route .body-sidebar .standard-sidebar-item.active-sidebar" in css
    # DEC-142: Reports/Guard workspaces and settings pages share the theme;
    # only the two block pages own the page edge-to-edge.
    assert "body.dukkan-block-route .layout-main-section" in css
    assert "body.dukkanflow-route .dukkan-settings" in css
    js = desk_js()
    for name in ("Dukkan Reports", "Dukkan Guard", "Dukkan Analytics"):
        assert f'"{name}"' in js, name
    for slug in ("dukkan-settings", "dukkan-guard-config", "dukkan-telegram-settings"):
        assert slug in js, slug
    assert "DUKKAN_BLOCK_WORKSPACES" in js


def test_app_visibility_is_admin_only_for_guard_and_pos() -> None:
    """DEC-105: the Administrator/System Manager sees every app; every other
    user sees ERPNext and Dukkan (POS and Guard open from the dashboard)."""
    perms = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "permissions.py").read_text(
        encoding="utf-8"
    )
    assert "def can_see_admin_apps" in perms
    assert "System Manager" in perms
    hooks = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "hooks.py").read_text(
        encoding="utf-8"
    )
    assert 'has_permission": "dukkan_guard.permissions.can_see_admin_apps"' in hooks
    reports = (ROOT / "apps" / "custom_reports" / "custom_reports" / "hooks.py").read_text(
        encoding="utf-8"
    )
    # The Dukkan tile must show for every desk user.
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
        "Opening Stock (دستة)",
        "Quantity (دستة)",
        "Source Warehouse",
        "Telegram Channel Username",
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
    hooks = (ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "hooks.py").read_text(encoding="utf-8")
    assert '"/assets/dukkan_desk/js/party_quick_entry.js"' in hooks
    assert '"/assets/dukkan_desk/js/dukkan_desk.js"' in hooks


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


def test_purchase_receipt_submit_does_not_create_or_redirect_to_an_invoice() -> None:
    """DEC-183: submitting a receipt no longer auto-creates a Purchase Invoice."""
    source = desk_js()
    assert 'frappe.ui.form.on("Purchase Receipt", {' in source
    assert "purchase_invoice_for_receipt" not in source
    assert "on_submit(frm)" not in source
    assert 'frappe.set_route("Form", "Purchase Invoice", invoice)' not in source
    api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )
    assert "def purchase_invoice_for_receipt" not in api
    assert "def auto_create_from_purchase_receipt" in api
    submit_block = api.split("def auto_create_from_purchase_receipt", 1)[1].split("\ndef ", 1)[0]
    # Only the draft stock transfer remains; no Purchase Invoice is created.
    assert "_create_transfer(doc)" in submit_block


def test_purchase_receipt_still_drafts_a_material_transfer() -> None:
    """DEC-183: an accepted warehouse outside المخزن drafts a Material Transfer."""
    api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )
    block = api.split("def _create_transfer", 1)[1].split("\ndef ", 1)[0]
    assert 'entry.stock_entry_type = "Material Transfer"' in block
    assert '"s_warehouse": source' in block
    assert '"t_warehouse": target_warehouse' in block
    assert "submit()" not in block


def test_workspace_shortcut_tiles_open_in_a_new_tab() -> None:
    """DEC-122 (amended): a shortcut tile on any workspace keeps it open.

    The behaviour only exists in a browser; this pins the contract to Frappe's
    documented `frappe.open_in_new_tab` flag (the Ctrl+click path) instead of
    rebuilding the route a second time. It applies to every module's
    workspace, not only the Dukkan ones, so no workspace allowlist may return.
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
    assert 'PAY_PURCHASE_INVOICE_METHOD = "dukkan_guard.desk_api.pay_purchase_invoice"' in source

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
    api = (ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "desk_api.py").read_text(
        encoding="utf-8"
    )

    block = api.split("def pay_purchase_invoice", 1)[1].split("\n@frappe.whitelist", 1)[0]
    assert '_validate_payable_invoice("Purchase Invoice", invoice_name)' in block
    assert 'payment_type="Pay"' in block
    assert 'party_type="Supplier"' in block
    assert "party=invoice.supplier" in block

    shared = api.split("def _create_invoice_payment", 1)[1].split("\n@frappe.whitelist", 1)[0]
    # One creation path for both single invoices; DEC-144 adds a second,
    # multi-reference creation site for party payments (pay_party).
    assert api.count('"doctype": "Payment Entry"') == 2
    assert "def pay_party(" in api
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
        # DEC-183 delete:true records carry no "set" payload.
        if (
            row.get("doctype") == "Translation"
            and "set" in row
            and row["match"].get("language") == "ar"
        )
    }
    assert translated["Pay the invoice"] == "سداد الفاتورة"
    # Strings reused by the Purchase Invoice dialog keep their Arabic.
    for key in ("Pay Invoice {0}", "Pay the full outstanding amount", "Payment failed"):
        assert key in translated, key


def test_block_pages_flat_canvas_and_versioned_assets() -> None:
    """DEC-146: block routes sit on the flat brand page canvas (so the hero
    panel reads as a frame), every app_include_* URL carries a content-hash
    ?v=, and the desk install script clears the merged app_hooks cache."""
    css = (
        ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_desk.css"
    ).read_text(encoding="utf-8")
    start = css.index("body.dukkan-block-route .layout-main-section {")
    block = css[start : start + 500]
    assert "background-image: none" in block
    assert "var(--dukkan-page)" in block

    hooks = (ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "hooks.py").read_text(encoding="utf-8")
    assert hooks.count("_asset_url(") >= 5  # definition + css + three js files
    assert "?v=" in hooks

    script = (ROOT / "scripts" / "install_dukkan_desk.sh").read_text(encoding="utf-8")
    assert "app_hooks" in script
