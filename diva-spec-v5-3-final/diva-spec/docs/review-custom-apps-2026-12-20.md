# Full review of the custom apps — 2026-12-20

Scope: the three custom Frappe apps in this repository at HEAD `45a7004`
(`task/dec-172-owner-config-batch`):

- `apps/diva_guard` — server-side business rules, Desk API, Ops API, licensing, setup
- `apps/diva_desk` — client-only Desk theme, keyboard/focus layer, pages, Product Info page
- `apps/custom_reports` — Dukkan dashboard endpoints, Party Statement / Low Stock reports, print templates

Method: full source read of every Python/JS/HTML file in the three apps,
permission audit of every `@frappe.whitelist` method, full test suite and
linters, JS syntax checks, live checks on the dev stack (`dukkan-backend-1`,
site `diva.local`, company `Diva Store Cairo`) including calls as the cashier
user, and a repository-vs-container drift check. No browser click-through was
possible on this host; UI verification is by bench/API/static contracts.

## Space freed (snapshots deleted)

Deleted as requested — all were rollback/test snapshots, none was in use by a
running container (active image is `dukkan:latest`):

| Deleted | Size |
| --- | --- |
| `diva-store:before-dec148`, `before-dec154`, `before-hero`, `before-item-import`, `:dev-lic`, `:latest` (6 tags) | ~44 GB |
| `diva-cloud-api:test`, `diva-cloud-api-review:latest`, `diva-local-api:test` | ~0.7 GB |
| 2 dangling images (`docker image prune`) | 4.5 GB |
| Build cache (`docker builder prune -af`) | 111.8 GB |

Disk went from **151G used / 83%** to **33G used / 18%** (150G free).
Kept deliberately: `dukkan:latest` (running), `diva-wsl-rootfs:latest`
(installer build input), `frappe/erpnext`, `mariadb`, `redis`, `alpine`,
`gitleaks` base images, all named volumes (site data), the current release
artifact `dist/installer/Dukkan-Setup-3276dd4.exe` (DEC-171), and
`~/frappe-sites-backup-2026-10-24-0237.tar.gz` (13 MB — the only site backup
found; deleting it was not asked for). Rollback tags can be rebuilt from git
at any time; there is no longer a one-command image rollback.

## Test evidence (actually run)

| Check | Command | Result |
| --- | --- | --- |
| Full test suite | `uv run pytest -q` | exit 0 — 1020 tests collected |
| Lint | `uv run ruff check .` | All checks passed |
| Format | `uv run ruff format --check .` | 325 files already formatted |
| Types (project config) | `uv run mypy` | Success, 100 source files |
| JS syntax | `node --check` on every `.js` in the 3 apps | clean |
| Python compile | `py_compile` on 62 app files | clean |
| Migrations | `bench --site diva.local migrate` | SUCCESS |
| Secret scan | `make secret-scan` (gitleaks) | no leaks in working tree, no leaks in 404 commits |
| Repo ↔ container drift | sha256 of every source file in the 3 apps | 0 differences (one built bundle `.js` exists only in the container, expected) |
| Module imports in bench | import all 22 app modules | all import |
| Live endpoints | `analytics.get_overview/get_chart`, low-stock, settings pages (all 6), `product_info`, item-import headers, Party Statement `execute()` | all returned correctly as Administrator; license `active`, `key_valid=true` |
| Permission spot-checks as `cashier@diva.local` | settings page, barcode backfill, overview capabilities | correctly blocked/limited (see findings for the exceptions) |

Not run: `tests/e2e` is still a placeholder (no Playwright suite exists), and
the nine `scripts/test_*.py` HTTP integration scripts cannot run on the
current site (finding M2). Running `mypy` directly against `apps/*` fails with
270 unresolved-`frappe` import errors because Frappe is not installed in the
host venv; the project-configured `uv run mypy` run above is the supported one.

## Findings

### Medium

**M1 — Party Statement closing balance disagrees with the GL by EGP 0.90 (live).**
Running the report for the counter customer `عميل` over 2026 returns closing
**−1,000.90** against the GL balance **−1,000.00**, and the report correctly
prints its mismatch warning. Suspect root cause in
`party_statement.py:56`: `_dec()` is `Decimal(str(flt(value)))` — money takes a
binary-float round trip before becoming Decimal, and document-currency amounts
are then multiplied by the conversion rate. Fix: use `rules_engine.to_decimal` directly on the raw DB value and re-check this exact case.

**M2 — The HTTP integration scripts are stale and cannot pass on the current site.**
`scripts/test_diva_guard.py`, `test_desk_workflows.py`, `test_fefo.py`,
`test_invoice_sharing.py`, `test_party_statement.py`,
`test_party_statement_combined.py`, `test_quick_barcode.py`,
`test_quick_quantity.py`, `test_product_info.py` hard-code company
`Diva Dev`, warehouses `Main Inventory - DD` / `Stores - DD` and item group
`Accessories`. Verified live: none of those records exist any more (company is
`Diva Store Cairo`, warehouses are `المخزن - DSC` / `المحل - DSC`, the group is
`عام`). These scripts were the main live regression net for the custom apps;
until they are updated they give no protection. Recommend parameterising them
via environment variables (like `PARTY_STATEMENT_JSON` already is) with the
current Arabic names as defaults.

**M3 — Party-pay double-submit token is not atomic, and is burned on failure.**
`desk_api.pay_party` does a cache `get` then `set` with no lock
(`desk_api.py` ~842). Two concurrent submits with the same token can both pass
the check. Conversely, the token is stored before any posting, so a failed
attempt (e.g. validation error) leaves the token burned for 10 minutes and the
user's retry is rejected as "already submitted". The override-token path in
`events._consume_override` already solves this correctly with a Redis lock —
reuse that pattern (lock + store only on success).

**M4 — Manager PIN is an oracle for any authenticated user.**
`api.verify_manager_pin` and `api.approve_discount` only require a logged-in
session; the PIN check is rate-limited per user (5 attempts / 5 min, cache) and
the minimum PIN length is 6. A cashier-level account can therefore grind the
PIN slowly. Additionally `approve_discount` hard-codes
`approved_by: "Administrator"` regardless of who verified, which falsifies
the audit trail. Recommend: require a manager role (or System Manager) to call
both endpoints, enforce a longer minimum PIN, and record the actual verifying
user. (The discount ceiling itself is still enforced server-side in
`events._check_discount`, so this cannot be used to exceed manager limits.)

### Low

**L1 — A few whitelisted endpoints have no explicit permission check.**
Verified live as the cashier: `desk_api.item_opening_stock` returned opening
stock (`{"DIV-ITEM-.00060": 100.0}`) with no `has_permission` call;
`custom_reports.low_stock_data.available_warehouses` /
`sellable_warehouses` listed warehouses; `api.get_installation_id` disclosed
the installation ID; `party_statement.get_fiscal_year_start` answered for any
staff user; `api.qr_svg` renders a QR for arbitrary text for any staff user.
All of this data is low-sensitivity and every caller here already had some
Desk access, but each endpoint should check the same permission its page
needs (Item read, Warehouse read, System Manager for the installation ID).
The remaining 39 whitelisted functions were audited and do check permissions,
tokens (setup/bootstrap, both hashed, single-use, short TTL), or manager roles.

**L2 — Money still passes through float in several places.**
44 `float(`/`flt(` uses across the custom apps. Most are conversions at the
ERPNext Float-field boundary (Item Price rates, document fields), which ERPNext
requires. Two are not acceptable under the repo's Decimal rule:
`share.py:115-116` formats the WhatsApp amount with `float(amount)` (can
misstate cents on large invoices), and `party_statement._dec` above. Recommend
Decimal formatting in `share._message`.

**L3 — `get_all` reads bypass permission query conditions in a few spots.**
`desk_api._contact_links` reads Contact/Contact Phone with `get_all`; the
final party lookup still goes through `frappe.get_list`, so results stay
permission-scoped, but the intermediate read is broader than needed.
`item_opening_stock` (L1) has the same pattern without the second filter.

**L4 — Stock availability check is a read-then-validate race.**
`events._check_stock` compares Bin qty minus reserved qty with no locking;
two concurrent counter sales can both pass and oversell. ERPNext reservations
narrow but do not close the window. Acceptable for a single-till store; noted
for completeness.

**L5 — Client-side polling/observers.**
`diva_desk.js` runs `setInterval(patch_item_list, 1000)` forever on every Desk
page, and `diva_nav.js` observes the whole `<body>` subtree with a
MutationObserver. `diva_flow.js` adds window/document listeners on every
block mount without removing them. None of this breaks correctness; on a
low-power counter PC it is worth throttling or scoping to the routes that need
it.

**L6 — Print templates render two fields without escaping.**
`diva_customer_statement.html` / `diva_supplier_statement.html` output
`{{ row.description }}` and `{{ row.voucher_no }}` server-side with no
explicit escape. These are staff-entered invoice/GL texts rendered into
staff-facing prints, so the risk is negligible, but escaping them costs
nothing. The JS-driven print templates all use an `esc()` helper consistently.

**L7 — `add_cashier` accepts the new password in a POST argument** with an
8-character minimum. It is System-Manager-only and never logged by the app
code, but the value transits the request body; keep the minimum at 8+ and
prefer the existing wizard flow. Server-side logo validation (magic bytes,
2 MB cap) is correctly enforced in `api._decode_logo`.

### Informational / confirmed good

- **No guest access**: no `allow_guest` anywhere; every whitelisted method
  requires a session. `product_info` www page redirects guests to login.
- **No SQL injection surface found**: every `frappe.db.sql` call in the three
  apps is parameterised (`%s`); the one f-string SQL in `item_ids` interpolates
  only a module constant predicate plus `%s` patterns. Party Statement reads
  exclusively through parameterised `frappe.get_all` filters as its docstring
  claims.
- **No XSS surface found**: every JS renderer (dashboard, Ops, party pay,
  invoices, settings, item import, Product Info) escapes interpolated values
  via `esc`/`escapeHtml`/`frappe.utils.escape_html`; the one `document.write`
  (label printing) writes escaped content only. No `eval`, no external URLs,
  no CDN fonts (Cairo is bundled).
- **Secrets handling is sound**: manager PIN and license key exist only as
  hashes/salted PBKDF2; setup and bootstrap tokens are SHA-256 hashed,
  single-use and short-lived; API credentials for the config subprocess come
  from `site_config.json`, are never logged, and the failure tail stored in
  the setup-status doctype is capped at 4000 chars.
- **Payment safety**: `pay_invoice`, `pay_purchase_invoice`, `pay_party` and
  Ops receive all create normal submitted Payment Entries only after the
  click, check create+submit permissions and invoice read permission, bound
  the amount with Decimal, and never call any verification step.
- **Licensing gate** fails open on unexpected errors (logged) so a licensing
  bug can never lock the owner out of ERPNext core — a deliberate, documented
  trade-off in `licensing.enforce_before_request`.
- **i18n**: strings go through `__()`/`_()` and config Translation records;
  the Product Info www page is Arabic-literal by design (DEC-95), so English
  users see Arabic there — worth a deliberate decision, not a bug.
- **Hooks are exactly as declared**: live `doc_events` shows only
  `diva_guard` methods on Sales Invoice, Purchase Invoice, Purchase Receipt,
  Item and Item Price; `diva_desk` ships no server code beyond asset hashing;
  `custom_reports` overrides its own whitelisted methods to itself.
- **Doctypes**: the five Diva Guard doctypes are sensibly permissioned
  (Settings/License/Setup Status singletons are System-Manager-only;
  `Diva Product Rule` is the only one writable by Sales Manager; override
  approvals are read-only for Sales Manager). No TODO/FIXME markers remain in
  the three apps.

## Recommended fix order

1. **M1** — replace `flt()` in `party_statement._dec` with `to_decimal`, re-run
   the `عميل` 2026 case, confirm the 0.90 mismatch disappears.
2. **M2** — update the `scripts/test_*.py` constants (or env-parameterise them)
   and run the full set against the dev site; without this the live net is gone.
3. **M3 + M4** — one small critical-review PR: lock the party-pay token like
   `_consume_override`, restrict PIN endpoints to manager roles, record the
   real approver.
4. **L1/L2** — add the missing permission checks and Decimal formatting in
   `share._message` (bundled with the next config batch).
5. **L5** — scope the 1-second poll and the MutationObserver to the routes
   that need them.
