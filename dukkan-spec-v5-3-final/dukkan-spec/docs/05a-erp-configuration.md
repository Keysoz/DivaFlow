# 05a ERPNext Configuration Baseline (Phase E)

ERPNext is simplified by **configuration, not code**. This file is the specification for `TASK-E-01` to `TASK-E-11` and `TASK-E-15` to `TASK-E-17`.

## 1. Principles
**DEC-172 note (2026-12-19):** the owner configuration batch lives entirely in `infra/erpnext-config/config.yaml` and `apply.py` (singles, custom field `Item.custom_price_uom`, property setters, translations) plus governed hooks/templates in `dukkan_guard`/`dukkan_desk`. It sets System Settings (Arabic, precision 2, Monday week start, username login, default app `custom_reports`), simplifies Item (auto read-only Internal Item ID with `reqd=0`, editable catalog code/name/barcode/group, prices in Dozen or Nos with per-Dozen storage, stock-UOM change guard after stock moves, one-time opening-stock valuation from buying price, simplified tabs/fields), the nine-column Import Items template (UOM only converts opening quantity; prices stay per Dozen), Dukkan Quick Actions (`New Sales Invoice` first), Desk non-POS Sales Invoice free rates (POS Next keeps price-list and discount limits), Customer Territory `مصر` / Supplier Country `Egypt`, Purchase Invoice defaults (`update_stock=1`, `المخزن - {abbr}`, PR-linked `update_stock=0`, silent core expense mapping, Dozen conversion fixes), Purchase Receipt/Stock Entry/Journal Entry simplified forms and Material Transfer default, and Payment Entry default `نقدي` plus the before/amount/after payment receipt (`rules_engine.payment_balance`). See DEC-172 for the full decision record and live dev evidence.

**DEC-170 note (2026-12-19):** operational record names below (Item Group, Supplier/Customer Groups, Territory, Price Lists, Warehouses, Payment Modes) are now stored in Arabic in every language — see DEC-170 for the exact map. The English names in this specification are legacy references; migration is `infra/erpnext-config/migrate_record_names.py` (also renames legacy `Dukkan Counter` / `Dukkan Receipt 80mm` rebrand records; Warehouse uses forced core `frappe.rename_doc`). Structural names (site IDs, doctypes, UOMs, tree roots, Country `Egypt`, chart accounts) are unchanged.
- Keep ERPNext's standard stock, accounting, payment and reporting behavior. Simplify the interface around it.
- Allowed: module and workspace visibility, blocked modules per role, Customize Form and Property Setters (hide, default, read-only, mandatory where safe), Role Permission Manager, User Permissions, Print Format Builder, price lists, payment terms, naming series, Stock, Accounts and Selling settings.
- Forbidden: Server Scripts, Client Scripts, custom fields, editing core, uninstalling apps (DEC-04). The governed exceptions are `dukkan_guard` and the POS Next patch set (DEC-29) and `custom_reports` for reports (DEC-82); they never edit core.
- Desk navigation is data too: `infra/erpnext-config/desk.yaml` defines the Dukkan/Dukkan Reports/Dukkan Guard workspaces, number cards and Dashboard Charts, applied by the idempotent `apply_desk.py` (`make config-apply`). Unused standard workspaces are hidden in `config.yaml`. The first-run setup job (`dukkan_guard.setup.apply_configuration`) runs both scripts, so a fresh install has the Dukkan workspaces and their desk routes do not 404.
- Hiding a field never deletes data or removes a process. A hidden field may still be filled by defaults; test it.
- **Never hide without a dependency review:** document identity and status; quantities and units; rates and amounts; required accounting dates; company and currency; tax data; warehouse and stock fields; payment and outstanding amounts; fields required by validation; fields used by an installed app.
- Everything is applied by the idempotent script `infra/erpnext-config/apply.py` through the REST API. Settings live in git as files. The script prints a diff, runs on staging first, and is rerun after every ERPNext upgrade.

## 2. Field and module decision register
Classify every reviewed field and feature as **KEEP, MODIFY, HIDE, OPTIONAL, DEFAULT, DISABLE, INVESTIGATE, DO NOT CHANGE or FUTURE**. Produce `docs/erp-field-register.csv` from the **live site** (never from memory or guesses) with: module and DocType, section, label, verified fieldname, type, current visibility and default, classification, reason, dependencies, method, test case, rollback. Do not invent fieldnames. Mark anything unverified as INVESTIGATE.

## 3. Modules
| Module | Decision | Notes |
|---|---|---|
| Accounting, Stock, Selling, Buying | KEEP | Core |
| Setup and system settings | KEEP, owner and manager only | |
| Manufacturing | HIDE | You do not manufacture |
| HR and Payroll | HIDE | Not needed (DEC-24); no payroll in scope |
| Projects, Quality | HIDE | Not used |
| Assets | HIDE unless equipment tracking is wanted | |
| CRM | HIDE | Chat tools replace it; revisit in Phase G |
| Website, E-commerce, Support | HIDE | |
| Education, Healthcare, others | HIDE if present | Inspect installed apps first |
Hide by blocking modules and workspaces per user or role. Never uninstall an app to simplify navigation. Verify each hidden module has no dependency (for example, accounts reports) before hiding.

## 4. Units, items and barcodes (DEC-20)
- **Stock UOM:** Dozen for new items (DEC-96 supersedes the Nos-stock half of DEC-20); existing items with history keep their UOM. **Dozen:** UOM with conversion 12 (Nos = 1/12). **Purchase UOM and Sales UOM:** Dozen. Item prices are per Dozen. Configure Dozen as whole-number so trading quantities are whole dozens. Piece quantities (single defective pieces, counts, adjustments) use Nos.
- **Barcodes (DEC-32):** internal EAN-13 (GS1 in-store prefix 20–29), as the legacy app generates. Keep all existing barcodes. A dozen (pack) barcode has UOM Dozen; a piece barcode has UOM Nos. Supplier EAN codes are extra barcodes. Barcodes are unique.
- **Item Groups (DEC-163, supersedes OPEN-13):** one flat group, **General**. The migration merges the old catalog groups into General (a referenced group is merged, never deleted, so submitted vouchers keep their history) and the config removes the leftovers. The migration is `infra/erpnext-config/migrate_egypt_config.py`; run it before and after the config on an existing site.
- **Quick entry:** the Item quick entry has **Barcode**, **Selling Price (EGP/Dozen)** and **Opening Stock** fields (DEC-78/79/80). On save the barcode is copied into the Barcodes table, duplicates are rejected, the price is written to Standard Selling (Dozen at the entered rate, stock UOM at rate/12), and the opening quantity posts a Stock Reconciliation to the company default warehouse. If valuation rate is blank it is set to the Dozen price ÷ 12. POS Next reads the resulting stock and already provides +/- and editable quantity controls in its cart. The barcode field is created by `infra/erpnext-config`, not by hand.
- **Cosmetics (DEC-163):** the separate Cosmetics group is not created; the shop sells one accessories catalog. Batch and expiry stay available for any item that needs them. Batch selection is FEFO (`Stock Settings.pick_serial_and_batch_based_on = Expiry`), outward bundles are created automatically, and ERPNext excludes expired batches from available stock (TASK-E-14c). Existing stock must be migrated into batches before an item is switched to batch tracking; production items get batches on receipt.
- **Item codes (DEC-32):** existing items keep their codes (the internal EAN-13). New items get an internal EAN-13 as item code. Never reuse a code. Arabic and English names carry the meaning.
- **Simplified Item form:** KEEP code, name, group, UOM and conversion, stock item flag, sales and purchase flags, disabled, barcodes, image, short description, reorder level. HIDE manufacturing and BOM, serial, warranty, weight and shipping, commission, website and similar fields. Keep variant fields where an item has shades or sizes. **Implemented (TASK-E-04, DEC-99)** through property setters in `infra/erpnext-config`: Manufacturing, Quality and Tax tabs, deferred accounting, foreign trade and supplier drop-ship sections, asset/allowance/alternative/end-of-life/warranty/weight/negative-stock/serial/sample/commission/customs fields are hidden; variant fields and batch/expiry stay visible.
- **Valuation is FIFO (DEC-45).** Audit the existing valuation setting and stock ledger on staging first; never switch blindly or edit the ledger; reconcile with the accountant. Disable negative stock.
- Defaults: warehouse, UOM, company, price list.
- **Warehouses (DEC-49, DEC-163):** **Stores** (main stock), **Shop** (the counter), **Gallery**, **Returns and Defects** (not sellable), **Goods In Transit** (Transit type) and **Samples** (retention warehouse). The stock `Finished Goods` and `Work In Progress` warehouses are disabled after the migration moves any opening stock to Stores; no stock is left in a disabled warehouse. Sellable flags and chat availability follow OPEN-20.

## 5. Price lists
- Default **Standard Buying** and **Standard Selling** lists, per dozen (DEC-163). The reseller tier is **Wholesale**; customer-specific prices go through the Customer's default price list or a customer Item Price. The leftover `New` list is disabled, never deleted.
- Validity dates where needed. Price changes restricted to manager and owner. Existing drafts keep their price until refreshed; staff are warned.
- Never hard-code prices in code.

## 6. Purchasing (RULE-PUR)
- Supplier master. Employees see: company name, contact person, phone, address; overseas suppliers also country and currency. Managers see payment terms and outstanding payables. Supplier groups (DEC-163): **Local**, **Import (China)**, **Shipping/Courier**, **Packaging**, **Services**. Chinese suppliers sit in `Import (China)` and are bank-transfer-only (enforced by `dukkan_guard`). Customer groups are **Individual** and **Commercial**; the only territory is **Egypt**.
- **Party quick entry (DEC-107):** the `Add Supplier` and `Add Customer` dialogs keep name, type, first/last name, mobile and the two address lines, **drop Email Id, ZIP/Postal Code and State/Province**, and pre-fill **City** = `القاهرة`, **Country** = `Egypt`. The full Supplier/Customer/Address forms are unchanged. The fields belong to ERPNext's `ContactAddressQuickEntryForm` and have no configuration hook, so the change is a guarded client subclass in `dukkan_desk` (`public/js/party_quick_entry.js`, `app_include_js`) — no core edit. `Supplier.country` default is `Egypt` in `config.yaml` (a Link stores the record name; `مصر` is the display label).
- **China imports (DEC-47, DEC-75):** the owner treats the Chinese supplier like an Egyptian supplier for accounting: items and prices are registered in EGP, no foreign currency or exchange-rate handling. Keep the Purchase Order, partial Purchase Receipts (ordered vs received), a Landed Cost Voucher for freight/customs, a Purchase Invoice and two instalments (40% then 60%). Pay by bank transfer. The landed cost increases stock value; the supplier balance must return to zero. Tested on the dev site with `scripts/seed_china_import.py`.
- Purchase Invoice keep: supplier, supplier invoice number and date, posting date, items, quantity, UOM, rate, taxes, totals, paid and outstanding, remarks. Hide project, cost center if unused, landed-cost fields unless used.
- Flow (DEC-31): goods and supplier invoices arrive together, so use **Purchase Invoice with Update Stock**. Hide Purchase Receipt from daily navigation. Turn on supplier invoice number uniqueness.
- Supplier payments through Payment Entry with allocation to invoices; supplier statements and payables reports.
- **Submitting a receipt (DEC-108):** once the Purchase Receipt is submitted, the Desk opens the draft Purchase Invoice created from it (DEC-86), so the owner reviews the supplier bill and submits it. The invoice is never submitted automatically; the Dukkan lookup that finds it is read-only and returns nothing (leaving the user on the receipt) when no invoice exists or the user may not read invoices.

## 7. Sales and customers
- Sales Invoice keep: customer, dates, items, quantity (dozens), UOM, rate, amount, discount, taxes, totals, paid and outstanding, warehouse, remarks. Hide shipping, project, commission, sales-partner and campaign fields if unused.
- Customer: employees see shop name, contact person, phone and address (the preferred courier lives on the reseller profile, not in ERPNext). Managers also see default price list, payment terms, credit limit and outstanding. One record per real customer (never one per invoice). A generic Cash Customer is used only for anonymous counter sales and never overwrites a deliberate selection.
- **Counter customer (DEC-163 follow-up):** the generic cash customer is **عميل** — Customer Group **Individual**, Territory **Egypt**, Governorate **Cairo**, price list **Standard Selling**, and its phone is the shop's number. `Customer.mobile_no` is read-only and ERPNext refills it from the primary contact on every save, so the number is stored on a Contact (`عميل`) with a primary mobile row and the customer names it as its primary contact; a direct write to `mobile_no` is discarded. The number itself is site data: `apply.py` resolves the **`{company_phone}`** placeholder from `Company.phone_no` at apply time (like `{company}` and `{abbr}`), so `config.yaml` never carries a phone number. The governorate master is created before the customer.
- Discounts use ERPNext fields. Limits per role per RULE-DISC (enforced by local-api; Phase E sets the ERPNext role permission baseline).
- Returns use standard return and credit-note documents; never delete submitted documents.

## 8. Payments, accounts, expenses
- Modes of Payment (DEC-48, DEC-163): **Cash** (نقدي), **Bank Transfer** and **Card** (Bank Misr), **Vodafone Cash**, **InstaPay**, **ECash** and **WePay** (each wallet account). Cash is the POS default. `Cheque`, `Credit Card`, `Bank Draft` and `Wire Transfer` are disabled, never deleted.
- Banking: **Bank Misr** with one company bank account (`Main Account - Bank Misr`), set as the company default bank account.
- Payment Entry for customer receipts and supplier payments, with allocation. Journal Entry restricted to authorized roles.
- Expenses: simple flow through Payment Entry or Journal Entry with an expense account; expense categories tailored to the shop; optional receipt attachment. On the dev site (TASK-E-10, DEC-163) the enabled categories under `Indirect Expenses - {abbr}` include Shop Rent, Packaging, Shop Maintenance, Marketing Expenses, Utility Expenses, Salary, Telephone Expenses, Bank Charges and Freight and Forwarding Charges; expenses are cash or bank Journal Entries with a cost center.
- Cash tracking: daily cash closing checklist — (1) record the opening cash, (2) add cash receipts from the ledger, (3) subtract cash expenses, (4) compare the expected closing with the counted drawer, (5) record any difference with a reason, (6) attach the count sheet. Sales totals are not cash received; only the cash ledger lines count. `scripts/seed_dev_expenses.py` seeds synthetic expenses and prints this checklist with the reconciled cash and bank movements.
- Reports: cash inflows, outflows and net movement. Daily cash closing checklist. Sales totals are not cash received.
- **Egypt chart baseline (DEC-163):** the declarative config creates `Bank Misr`, the `Digital Wallets` group with Vodafone Cash/InstaPay/ECash/WePay, and the expense accounts Shop Rent, Packaging and Shop Maintenance. It adds Arabic ledger accounts (`نقدي`, `المبيعات`, `خدمة`, `تجاوز عن الفارق`) and disables the unused English duplicates (`Cash`, `Sales`, `Service`, `Write Off`) on a Standard chart. Every other account that is not part of the shop baseline is **disabled, never deleted**, so history stays intact; `Temporary Opening` and `Temporary Accounts` stay enabled because opening stock and `dukkan_guard.desk_api` depend on them. Account Category stays as ERPNext data; the chart-import fields (`account_category`, `account_number`, `tax_rate`, `freeze_account`, `balance_must_be`, `include_in_gross`) are hidden on the account form.
- **Existing-site migration (DEC-163):** `infra/erpnext-config/migrate_egypt_config.py` is the one-time data move that the declarative config cannot express. Deploy the updated `apply.py`, `apply_desk.py` and `migrate_egypt_config.py` **before** running the new `config.yaml`/`desk.yaml` on a site. Run the migration **before** `apply.py` to rename/merge the old **item, supplier, customer and territory** groups into General/Local/Individual/Egypt (merging instead of deleting, so referenced groups and submitted history survive and the config's delete records become no-ops), move items, assign parties and move opening stock out of the soon-disabled Finished Goods/Work In Progress warehouses; run it again **after** `apply.py` to assign the Chinese supplier to `Import (China)` and any parties whose target group/territory was created by the config. A preflight refuses the whole run (without writing) when the `Stores - {abbr}` target warehouse or `General` item group is missing, when a retired warehouse holds negative stock, or when a batch/serial-tracked item would need a manual transfer; Bins are filtered to the company. Stock transfers carry a deterministic `remarks` key, resume a draft left by a crash instead of creating a duplicate and skip an already submitted entry. It is idempotent (dry run by default, `--apply` to write) and uses the same REST client as the config scripts.
- **Sweep safety (DEC-163):** the Account sweep is scoped to the current company and only sets `disabled: 1` on accounts outside the keep baseline — it never deletes accounts or touches another company; the UOM sweep only disables non-Dozen/Nos UOMs. On an existing site with custom accounts or UOMs, add them to the relevant `keep` list in `config.yaml` before applying; drafted retries never duplicate creates (`retry=False` on non-idempotent POSTs), and the desk workspace trims validate every workspace before any write. The Custom Workspace trims are snapshots of the standard workspace: after an ERPNext upgrade, delete the Accounting/Buying/Selling Custom Workspace records and re-run `apply_desk.py` to rebuild them against the new base layout.

## 9. Taxes
Not applicable (DEC-26): the shop charges no VAT and issues no e-invoices. Keep tax templates empty and hide tax fields after a dependency check. Test that invoices, returns and reports show no tax lines. Revisit if obligations change.

## 10. Permissions
- Owner: System Manager (only the owner).
- Manager: sales, purchase and stock manager roles, accounts access as needed, price list edit.
- Cashier and employees: sales user and stock user only, plus the POS Next vendor role `POSNext Cashier` (required by the approved POS app, DEC-70). Restricted: price lists, large discounts, cancelling submitted documents, Stock Reconciliation, Journal Entry, Chart of Accounts, user management, sensitive reports.
- **POS Next custom permissions (DEC-72):** POS Next installs `Custom DocPerm` rows, which make Frappe ignore the standard `DocPerm` table for those doctypes. `infra/erpnext-config` mirrors the ERPNext standard rows back into `Custom DocPerm` so managers and cashiers keep their documented access; run `make config-apply` after every POS Next install or upgrade. The vendor `POSNext Cashier` and `Nexus POS Manager` rows are never modified.
- **POS Profile access (DEC-163):** POS Next lists profiles through an inner join on `POS Profile User`, so an empty `applicable_for_users` hides `Dukkan Counter` from every user ("No POS Profiles available"). Staff users are created per site, not stored in git; `config.yaml` declares `children_from_roles` and `apply.py` writes a default `POS Profile User` row for every enabled `POSNext Cashier` / `Nexus POS Manager` user plus `Administrator` on each run.
- **Baseline verified on the dev site (TASK-E-16)** with synthetic accounts `manager@dukkan.test` and `cashier@dukkan.test` (`scripts/seed_dev_users.py`): manager can edit price lists, list invoices, payments, Stock Reconciliation and Journal Entry; cashier can create invoices and open the POS but cannot edit price lists, list Stock Reconciliation or Journal Entry, or create users.
- Each staff member has their own ERPNext user (DEC-09). Test every workflow with real employee accounts, not only Administrator.

## 11. Standard reports (saved filters first)
Daily sales; sales by item and by customer; purchases by supplier; gross profit; stock balance by item and warehouse; low stock; customer receivables; supplier payables; outstanding invoices; payment history; cash and bank movements; expenses; returns and cancellations; near-expiry batches. Custom aggregation (Control Room) must reconcile with the standard reports.

## 12. Printing
Sales invoice A4, 80 mm receipt, payment receipt, customer and supplier statements, built with Print Format Builder. Show business identity, number, date, customer, item names, quantities in dozens (the line UOM is printed), rates, totals, discounts, taxes, payment and outstanding. EGP formatting. Arabic right-to-left fonts verified on the real printers. Hide internal fields. Labels are drawn by Dukkan Ops (not ERPNext).

**Implemented on the dev site (TASK-E-15, partial):** eight bilingual Jinja print formats, stored as data and applied by `infra/erpnext-config` (templates in `infra/erpnext-config/print_formats/`): `Dukkan Sales Invoice A4`, `Dukkan Receipt 80mm` (Sales Invoice), `Dukkan Payment Receipt` (Payment Entry), `Dukkan Purchase Invoice A4` (Purchase Invoice), `Dukkan Purchase Receipt A4` (Purchase Receipt), `Dukkan Journal Entry A4` (Journal Entry), `Dukkan Customer Statement` (Customer) and `Dukkan Supplier Statement` (Supplier). The document formats use a modern RTL layout, company name/logo block (monogram fallback), inline QR verification code and only customer-facing fields. They show Arabic primary with an English second line, `EGP` amounts (the EGP currency symbol is set to `EGP`), the line UOM (Dozen or Nos), paid and outstanding amounts and allocated payment references. The document formats brand as the company everywhere (footer issuer line and scan-to-verify QR payload both render `{{ company }}`, DEC-175) and omit duplicated identity boxes, internal status and party-type lines and the always-zero Outstanding row (DEC-175). Both languages live inside the templates because ERPNext print formats are configuration data, not app code, so the `packages/i18n` CI gate does not cover them. Rendering was checked in a browser at A4 and 80 mm widths with synthetic data. Still pending: saved-filter reports, PDF generation with a locally bundled Arabic font (the current PDF path pulls a remote font through Frappe's print CSS), and the real 80 mm printer test (hardware deferred, P0-06).

## 13. Backup, staging and rollback
Back up before every change set. Apply configuration to staging first. Keep configuration files in git. Rollback means reapplying the previous configuration commit. Run a restore test on a separate environment each quarter.

## 14. Acceptance (Phase E)
1. Create an item; find it by code, name and barcode (dozen and piece).
2. Purchase invoice with several items; receive stock using the chosen flow; verify ledger and valuation.
3. Sales invoice with several items; quantities and rates are per dozen; stock leaves once.
4. Full payment, partial payment (back office), and an outstanding invoice appearing in the receivables report.
5. Pay a supplier; payables update.
6. Return or cancellation; verify stock and accounting.
7. Taxes and accounting entries match the accountant's expectation.
8. Employee account cannot change prices, cancel documents or open restricted modules; hidden modules are not visible.
9. Standard reports agree with Control Room summaries.
10. Restore a backup on a test environment; reapply configuration after a simulated upgrade.
Record expected result, actual result, evidence and pass or fail for each.

## 15. Per-app Desk settings pages (DEC-127)

Each Dukkan app has one page under `/desk/` so staff do not hunt through DocTypes:

| Page | App | What it shows |
| --- | --- | --- |
| `/desk/dukkan-guard-config` | Dukkan Guard | Eight editable non-secret settings |
| `/desk/dukkan-license-settings` | Dukkan License | Read-only licence state, days left, customer, edition, expiry |
| `/desk/dukkan-telegram-settings` | Telegram | Read-only link status and alert list |
| `/desk/dukkan-settings` | Dukkan | Company, currency, warehouse and POS profile counts, links |
| `/desk/dukkan-reports-settings` | Dukkan Reports | Report and print-format counts, link |
| `/desk/dukkan-product-info-settings` | Product Info | Product-rule counts, links |

The pages are standard `Page` records in the `dukkan_desk` module, drawn by one
shared `dukkan_settings.js`, and fed by `dukkan_guard.app_settings`. Only a System
Manager may load or save. Dukkan Guard's save writes only its allowlisted fields
(`enabled`, `whatsapp_number`, `discount_cashier_limit_pct`,
`discount_manager_limit_pct`, `enforce_moq`, `enforce_price_list`,
`block_counter_credit`, `enforce_reserved_stock`); the manager PIN hash, salt and
iteration count and the licence key are never returned, and unknown fields are
ignored rather than written. Every save is recorded in Activity Log.

The guard page is `dukkan-guard-config`, not `dukkan-guard-settings`: a Page and a
DocType with the same slug collide, and the DocType wins the route. The other
five slugs do not collide. All six are applied by the idempotent
`infra/erpnext-config` run (`config.yaml` for Arabic translations, `desk.yaml`
for the workspace shortcut tiles) and are linked from Dukkan, Dukkan Reports
and Dukkan Guard.

**Evidence (dev site, 2026-12-10):** `bench migrate` created all six Page
records; `bench execute dukkan_guard.app_settings.get_app_settings_page` returned
the expected facts for all six apps; the save path was exercised from the real
Desk page (cashier limit 5 -> 6 -> 5) and the Activity Log recorded the change;
a payload containing `manager_pin_hash` left the stored value `NULL`; all six
pages rendered in Arabic RTL in Chromium through Playwright, with the read-only
pill on the five status pages and no secret field visible.


## 16. Owner configuration batch (DEC-172)

All items below are configuration data applied by the idempotent `infra/erpnext-config/apply.py` or governed server/client hooks; no ERPNext core file is edited and no Server/Client Script is created.

**Revert (2026-12-20, owner):** the DEC-172 "noise hidden" parts of this section are reverted — main fields, parts and tabs were hidden. The 530 DEC-172 `hidden=1` setters (Sales Invoice 111, Purchase Invoice 111, Purchase Receipt 68, Stock Entry 64, Customer 58, Supplier 52, Journal Entry 50, Item 16) are removed from `property_setters` and listed under `removed_property_setters`; `apply.py` deletes the live Property Setter rows (530 applied on dev, re-run `0 change(s)`). The 11 hides that already existed on dev before DEC-172 stay hidden, as do older hides from earlier decisions (DEC-26/87/90/99). All defaults, hooks, the Item price-UOM logic, the import template and the payment receipt from DEC-172 stay unchanged.

| Area | Applied behavior |
| --- | --- |
| System Settings | Language Arabic, Currency Precision 2, first week day Monday, allow login using username, default app `custom_reports` |
| Item | Internal Item ID auto-generated and read-only (`item_code.reqd=0`); editable Item Code = `custom_catalog_code`; name, barcode, group, prices, opening stock editable; `custom_price_uom` (`Dozen`/`Nos`, default `Dozen`) stores prices per Dozen (Nos x12); default stock UOM editable until stock transactions exist, then blocked with an Arabic message; opening stock posts once using `custom_buying_price` (selling fallback); variant/sales/tax/manufacturing/quality/sourcing/accounting noise hidden |
| Import Items | Nine columns: كود الصنف، اسم الصنف، مجموعة الأصناف، وحدة القياس، الكمية الافتتاحية، سعر الشراء، سعر البيع، سعر الجملة، الباركود. UOM (`Dozen` default, `Nos` /12) converts opening quantity only; prices are per Dozen |
| Dukkan Dashboard | Quick Actions starts with `New Sales Invoice` |
| Sales Invoice | Non-POS Desk rates may exceed the price list and skip cashier/manager discount limits; POS Next (`is_pos`) keeps price-list/discount enforcement; MOQ, stock and counter payment stay; noise tabs/fields hidden |
| Customer / Supplier | Customer territory default `مصر`; Supplier country default `Egypt`; unneeded fields/tabs hidden |
| Purchase Invoice | `update_stock=1`, warehouses `المخزن - {abbr}`; PR-linked invoices forced `update_stock=0`; `prepare_purchase_invoice` pre-fills the expected inventory account via core `set_expense_account(for_validate=False)` so `Expense Head Changed` is not printed; Dozen conversion fixes stock posting |
| Purchase Receipt / Stock Entry | Noise hidden; Stock Entry default type `Material Transfer` |
| Journal Entry | Keeps Entry Type, Series, Posting Date, Company, Accounts table, Reference No/Date and Remark; Multi-Currency, Tax Withholding, Deferred/Periodic, Pay To/Received From, Payment Order, Auto Repeat, Stock/Asset/Inter-Company hidden |
| Payment Entry | Default mode `نقدي` (property setter `property_type: Data`; `apply.py` repairs mismatched property types); `Dukkan Payment Receipt` shows outstanding before / paid amount / outstanding after from GL in Decimal (`rules_engine.payment_balance`) and keeps the WhatsApp QR |

## 17. Owner forms, naming and below-cost batch (DEC-173)

| Area | Applied behavior |
| --- | --- |
| Letter Heads / printing | Both Letter Head records disabled (sweep), `Print Settings.with_letterhead=0`, `Company.default_letter_head` cleared. Paper size/orientation is per print format in the template `@page` CSS (v16 Print Format has no page-size field): SI/PI/PR/JE A4 portrait, Payment Receipt A5 landscape, Dukkan Receipt 80mm auto |
| Customer / Selling Settings | Loyalty, Sales Team, Portal Users, Tax tabs hidden; Billing Currency `EGP` (default + backfill); SI allowed without SO/DN (settings `No`, Customer flags default/backfill 1); Territory `مصر`, Customer Group `أفراد` |
| Sales Invoice | POS/print/return/debit-note/TDS fields, Taxes and Charges, Time Sheet List, Terms and More Info hidden; `update_stock` default 1 read-only (core keeps 0 for DN-linked invoices) |
| Supplier / Purchase documents | Supplier Billing Currency `EGP`, Portal/Tax hidden, Supplier Group `محلي`; PR/PI tax/discount/raw-material sections, Terms/More Info and listed fields hidden; PI Supplier Invoice section collapsed by default |
| Item / Payment Entry | Opening stock only via standard submitted Stock Reconciliation (no direct DB stock writes); Description section hidden; Item Attributes at the bottom of Details (`field_order`); Payment Entry tax section hidden, Accounts collapsed by default |
| Naming series | Major doctypes default `PREFIX-.YY.MM.-` + `.#####` = `PREFIX-YYMM-#####`, counter restarts monthly at 00001; legacy `.YYYY.` options kept, existing names unchanged |
| Below-cost guard | `dukkan_guard` Sales Order + Sales Invoice `validate`/`before_submit` hooks block net rates below the highest positive configured cost (buying price list / `custom_buying_price` / `valuation_rate`, UOM-converted, `Decimal`); pure rule in `rules_engine.below_cost` |
