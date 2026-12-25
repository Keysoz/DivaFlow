# POS Next patch set

Patches we apply on top of the vendor app **POS Next by BrainWise** (`pos_next`, repository `BrainWise-DEV/POSNext`). The app is a **governed exception** (DEC-29); this patch set is tracked in git and must stay small and rebasable (DEC-35).

## Base

- Upstream tag **`v2.0.0`** = commit `e0a52c5` (2026-09-08). The tag ships app version `1.17.0` — a vendor tag/version mismatch.
- Every upgrade: rebase these patches on the new tag, run the verification list below on staging, and rehearse uninstall (DEC-35). Never auto-upgrade.

## Patches (apply in order)

| # | Patch | Why |
|---|---|---|
| 1 | `fix(api): import cint for get_receivable_accounts` | The endpoint raised `NameError: cint`; the customer/credit UI called it and failed |
| 2 | `fix(uom): dedupe the stock UOM option and make the quantity input visible` | The UOM dialog listed "Nos" twice; the quantity field was borderless and easy to miss |
| 3 | `feat(scan): support qty*barcode multiplier` | Required patch (DEC-36/E-14b): `5*890…` adds five units in one scan |
| 4 | `fix(offline): register a root-scope service worker for /pos` | The worker was scoped under `/assets/...` and could not control `/pos` |
| 5 | `i18n(ar): translate the scan placeholder and Shift History` | Two Arabic keys were missing (native review completed 2026-10-27) |
| 6 | `fix(offline): serve the precached shell for /pos navigations` | `navigateFallback` was `null`; the shell was never served offline |
| 7 | `fix(offline): claim clients and activate the new worker immediately` | `clientsClaim` / `skipWaiting` so the first session is controlled |
| 8 | `fix(offline): absolute precache URLs for the root-served worker` | At `/pos-sw.js` the relative precache URLs resolved to `/assets/...` (404) |
| 9 | `fix(offline): absolutize the workbox import and precache injected assets` | The root worker imported `./workbox-…` (→ `/workbox-…js`, 404), aborting the install; also stops the injected registrar and prefetches the manifest |
| 10 | `fix(offline): absolute URL for the injected webmanifest precache entry` | The plugin injects that entry outside the transform; a relative URL aborts the install |
| 11 | `feat(pos): owner key map, combined scan info card and Ctrl+Z focus fix` | F1–F10 and Ctrl shortcuts with `preventDefault`; a scan card shows name, code, price per Dozen, stock and the quantity added; Ctrl+Z works while the scan field has focus. F3/F4/F5 open the last-line editor (quantity and discount; a line-note field does not exist yet) |
| 12 | `feat(apps): show POS Next on the apps screen` | The Desk Apps screen only lists apps that declare `add_to_apps_screen`; the tile opens `/app/posnext` |
| 13 | `feat(pos): close custom popups with Escape` | Custom modals (settings, product/promotion management, stock lookup, invoice management, edit item, partial payments) close on Esc; frappe-ui dialogs already did |
| 14 | `fix(eod): use POS Profile company_address and show the real print error` | The EOD print format queried `POS Profile.address`, which does not exist in v16, so printview failed with `Unknown column 'address'`; use `company_address` + Address line 1. The warning now shows the actual print error (e.g. no printer) instead of a generic message. Runs on migrate. |
| 15 | `feat(pos): share an invoice from the invoice detail` | E-18/DEC-97: the invoice detail shows **Download PDF** (Dukkan A4 print preview with `trigger_print`) and **Open in WhatsApp** (`dukkan_guard.share.invoice_share` -> normalized `wa.me` link with a ready Arabic/English message) next to Print. Hidden for drafts and local-only (offline queue) invoices. |
| 16 | `feat(pos): group the invoice share actions under one Share menu` | DEC-97 amendment: Print stays its own button; **Download PDF** and **Open in WhatsApp** move into one **Share** dropdown (frappe-ui `Dropdown`), matching the Desk. Still hidden for drafts and local-only invoices. |
| 17 | `feat(app): let the cashier and managers see the POS Next app tile` | DEC-72/ENH-E-05: the vendor tile used `frappe.permissions.check_app_permission` (System Manager only). `pos_next/permissions.py` checks the shop roles instead, so the cashier and managers see the tile on the apps screen. |
| 18 | `feat(apps): keep POS Next off the apps screen` | DEC-104: the owner opens the till from the Dukkan dashboard (**Open POS** → `/pos/`), so the vendor tile leaves the Desk apps screen. No route changes; `add_to_apps_screen` is simply not declared. |
| 19 | `feat(apps): show the POS Next tile to the administrator only` | DEC-105 (supersedes the tile half of 0018): the Administrator / System Manager sees every app on the apps screen; every other user sees ERPNext and Dukkan and opens the till from the Dukkan dashboard. |
| 20 | `feat(theme): Dukkan navy + Cairo via CSS variables` | BRAND-04/DEC-134: two-file theme — bundled Cairo `@font-face` (served from `custom_reports` assets, no CDN) plus frappe-ui variable overrides (`--blue-500/600/700`, `--surface-blue-3`, `--ink-blue-3`) and a Tailwind palette override for the blue scale in `POS/src/index.css` + `POS/tailwind.config.js` (utilities compile to literal colours, so variables alone do not recolor them), all mapped to the Dukkan Navy tokens. No component or behaviour change; rebases cleanly on the pinned tag. |
| 21 | `feat(pos): catalog codes in search, cards and product create` | DEC-145: item search matches the repeatable `custom_catalog_code` (server SQL in `get_items`, relevance just below exact name, and the offline worker index/score), item cards + table + scan card display it, the product form gains an **Item Code** field, and `save_product` stores it as the catalog code instead of minting `POS-ITEM-.#####` (the `DIV-ITEM-.#####` internal ID comes from `dukkan_guard`). Every touch is guarded by `has_field`, so a site without the field keeps the old behaviour. |
| 22 | `feat(pos): manager PIN approval dialog for discounts` | DEC-153: above the cashier limit the payment flow opens **ManagerPinDialog**, posts the PIN to `dukkan_guard.api.approve_discount`, sends the returned `X-Dukkan-Override-Token` with the invoice (CSRF header included) and shows the Arabic approval string. The dialog is registered so Escape and the shortcut guard treat it like the other custom popups. |
| 23 | `feat(pos): exact invoice total as the first quick amount` | DEC-163 follow-up: `useQuickAmounts` puts the exact remaining total first for every payment method, Cash included (the vendor rounded cash up to the next whole pound). The first quick-amount button therefore pays the bill in one tap; no backend change. |
| 24 | `feat(pos): preselect exact cash total so Complete Payment is one click` | DEC-163 follow-up: on checkout with Cash selected, the exact remaining total is pre-selected in the amount field (the matching quick-amount button renders selected) and **Complete Payment** is enabled immediately; clicking it tenders the pending amount (over-amounts tender in full, remainder is change) and completes in the same click. Cash only, only while no payment is tendered yet, and the next typed digit replaces the preset instead of appending to its decimals; no backend change. |

## Apply

```bash
bash infra/posnext-patches/apply.sh /home/frappe/frappe-bench/apps/pos_next
```

The script refuses to apply unless the checkout is at the recorded base tag/commit, and it supplies a commit identity when the checkout has none (it works on linked worktrees too).

Then rebuild the frontend and re-deploy the assets (see `docs/appendix-posnext-fit-test.md` §1 for the dev steps and §1e for the verification results):

```bash
cd apps/pos_next/POS
export PATH=/path/to/node24/bin:$PATH
yarn install
yarn build          # writes public/pos/ and www/pos-sw.js (workbox import absolutized)
```

The production packaging (Node build stage in the image, asset deployment) belongs to TASK-E-14.

## Verify after applying or rebasing

1. `GET /api/method/pos_next.api.pos_profile.get_receivable_accounts?pos_profile=<profile>` returns 200 (no `cint` NameError).
2. Scanning a barcode opens the UOM dialog with **one** `Nos` option; scanning `3*<barcode>` pre-fills quantity 3.
3. The quantity field has a visible border/background.
4. Arabic: the item-search placeholder and "Shift History" are translated; layout mirrors (`dir=rtl`).
5. Service worker (cache-proof protocol): after one load, `navigator.serviceWorker.controller` is **non-null**; the precache cache is named after the `/pos` scope; every precache URL is absolute and 200. With the server **stopped**, opening an **unvisited** `/pos/<random>` path and reloading both serve the app shell.
6. Key map: F1 lists the shortcuts; F2 focuses the customer search; F3/F4/F5 open the last-line editor (quantity and discount; no line-note field yet); F6 removes the last line; F7 drafts; F8 payment (asks for a customer if none); F9 prints the last invoice or warns before one exists; F10 clears (with confirmation); Ctrl+F search; Ctrl+Delete clear; Ctrl+Z undo last scan (also while the scan field has focus); Ctrl+R return on the main POS view (with no registered dialog open it is intercepted, so it does not reload the page).
7. Every scan shows the scan card (name, code, price per Dozen from the price list, stock in its UOM, quantity added in the scanned UOM) and focus returns to the barcode field.
8. Shortcuts are ignored while a **registered** dialog is open (payment, drafts, return, clear cart, offers) and while the help overlay is up; Escape closes the help overlay. The edit-item and scan dialogs are not registered yet.
9. `make secret-scan` stays clean (no secrets in the patches).
10. The Desk **Apps** screen shows ERPNext, Dukkan, Dukkan Guard, POS Next and Framework; the POS Next tile opens the POSNext workspace.
11. Esc closes the topmost custom popup (Settings, Product Management, Promotions, Stock Lookup, Invoice Management, Edit Item, Partial Payments) and the POS stays usable; frappe-ui dialogs (payment, customer, drafts, returns, history, shift) still close as before.
12. The EOD print preview renders for a closed POS Closing Shift (`/printview?doctype=POS Closing Shift&name=...&format=POS Next EOD Report`) with **END-OF-DAY REPORT** and no `Unknown column 'address'` error. If QZ Tray/printer is unavailable, closing a shift shows the real reason and keeps the Reprint button.
13. Invoice Management -> View shows **Print** and one **Share** menu holding **Download PDF** and **Open in WhatsApp** for a submitted invoice; Download opens the Dukkan A4 print preview with `trigger_print=1`; WhatsApp opens a `wa.me` link with the normalized number and the message in the POS language; drafts and local-only invoices hide the whole Share menu.
14. The POS Next app tile is visible to the cashier (`POSNext Cashier`), the managers and System Manager (not only System Manager), so they can open POS Next from the apps screen.
15. Theme (BRAND-04): POS accents render in Dukkan navy (`#1F3A5F` family), Arabic/Latin text uses the bundled Dukkan Cairo font, and scanning, cart, payment and shift dialogs behave exactly as before patch 20.
16. Discount above the cashier limit opens the manager PIN dialog; a valid PIN completes the sale, a wrong PIN blocks it, and the dialog closes with Escape (DEC-153).
17. In the payment dialog the **first** quick-amount button shows the exact remaining total for Cash as well as for the other methods; tapping it clears the balance with no rounding (DEC-163 follow-up).
18. Opening checkout with **Cash** selected pre-selects the exact total: the amount field shows the invoice total, the matching quick-amount button is highlighted, and **Complete Payment** is enabled — clicking it completes the sale in one click (DEC-163 follow-up). Selecting another cash amount (quick button or numpad) still tenders that amount with change due; non-cash methods are unchanged.

## Rebase recipe

```bash
cd apps/pos_next
git fetch --tags
git checkout -b dukkan-patches <new-tag>
git am --3way /path/to/patches/v<new>/*.patch     # resolve conflicts by hand
yarn --cwd POS install && yarn --cwd POS build
# run the verification list, then update the base tag here and in the appendix
```

After deploying a new worker, clear the Frappe website cache — a stale `/pos-sw.js` otherwise persists. Serve `/pos-sw.js` with `Cache-Control: no-cache` in production (E-14 packaging).

The built worker may list `manifest.webmanifest` twice (the globbed entry and the plugin-injected one); both have the same revision, so Workbox deduplicates them. If a future build gives them different revisions, `precacheAndRoute` throws — strip one entry in `copy-sw.cjs` if that happens.

Keep the patches vendor-neutral where possible and offer them upstream (AGPL: the modified source stays available to its users).
