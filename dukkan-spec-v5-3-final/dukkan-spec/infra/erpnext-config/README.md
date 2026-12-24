# ERPNext configuration (idempotent) — TASK-E-03, TASK-E-02

Configuration is stored as data and applied only through `apply.py` (AGENTS.md §2). No core files, Server Scripts or custom fields are created.

## Config

`config.yaml` holds two sections:

```yaml
property_setters:      # hide / default / read-only, applied through Property Setter
  - doctype: Sales Invoice
    fieldname: tax_id
    property: hidden
    value: 1
workspaces:            # hide unneeded workspaces for staff (E-02)
  - name: HR
    hidden: true
```

## Desk layout

`desk.yaml` holds the Desk organization as data:

```yaml
dashboard_charts:      # sales trend, item mix, payments, top customers/suppliers, ageing
number_cards:          # today, month, receivables, stock value, customers, payables, guard
workspaces:            # Dukkan, Dukkan Reports, Dukkan Guard (shortcuts, links, charts, cards)
```

`apply_desk.py` creates/updates those records and is idempotent. `make
config-dry-run` and `make config-apply` run both scripts. The first-run setup
job (`dukkan_guard.setup.apply_configuration`) also runs both, so a fresh install
has the Dukkan, Dukkan Reports and Dukkan Guard workspaces from the start.

## Run

### DEC-170 operational record names

The record names staff pick are Arabic in every language: Item Group `عام`,
Supplier Groups `محلي` / `استيراد (الصين)` / `شحن وشحن سريع` / `تغليف` /
`خدمات`, Customer Groups `أفراد` / `تجاري`, Territory `مصر`, Price Lists
`شراء قياسي` / `بيع قياسي` / `جملة`, Warehouses `المخزن` / `المحل` /
`صالة العرض` / `مرتجعات وتالف` / `بضاعة بالطريق` / `عينات`, and the Payment
Mode records (`نقدي`, `تحويل بنكي`, `بطاقة`, …). The canonical constants and
legacy English maps live in `packages/rules-engine/src/rules_engine/record_names.py`.

Existing stores migrate before `apply.py`:

```bash
ERPNEXT_URL=http://localhost:8080 ERPNEXT_API_KEY=… ERPNEXT_API_SECRET=… \
  python3 infra/erpnext-config/migrate_record_names.py           # dry run
# add --apply to write, optional --company and --abbr
```

The migration is idempotent, renames or merges through
`frappe.client.rename_doc` (Warehouse uses the whitelisted core
`frappe.rename_doc` with `force=1` because its DocType metadata sets
`allow_rename=0`), updates Warehouse names/docnames and Company defaults,
repairs Singles, removes legacy Dukkan workspaces/blocks when the Dukkan name
already exists, migrates legacy `Dukkan Counter` / `Dukkan Receipt 80mm` rebrand
records, and blocks without writing when legacy warehouses exist before a
Company does. Concurrent Frappe session writes can return `QueryDeadlockError`
after a rename commits: the script re-fetches the plan after transient errors,
skips changes already applied and retries with bounded backoff (1/2/4 s),
raising real errors and exhausted retries explicitly.
`dukkan_guard.setup.apply_configuration` and
`repair_desk_layout_if_configured` run it synchronously before `apply.py`/desk;
`prepare_first_run` enqueues it as `dukkan_guard.setup.migrate_record_names_job`
on the `long` queue because the REST API is not reachable yet during the
one-shot `create-site` job. The historical DEC-163 `migrate_egypt_config.py`
remains and runs first on old stores.

### DEC-183 Arabic UOM records

The canonical UOM records are `دستة` and `قطعة`. Existing stores still have the
legacy English records `Dozen` and `Nos`; applying `config.yaml` directly would
create duplicate Arabic UOMs beside them. Back up the database first, then
migrate before `apply.py`:

```bash
# Back up before any data migration (production and dev).
bench --site <site> backup
# or on the Docker DB container:
docker exec dukkan-db-1 sh -c \
  'mariadb-dump -uroot -p"$MYSQL_ROOT_PASSWORD" <db_name>' | gzip > uom-pre-migration.sql.gz

ERPNEXT_URL=http://localhost:8080 ERPNEXT_API_KEY=… ERPNEXT_API_SECRET=… \
  python3 infra/erpnext-config/migrate_uom_arabic.py           # dry run
# add --apply to write
```

`migrate_uom_arabic.py` is idempotent and renames or merges the two UOM records
through `frappe.client.rename_doc`. Frappe updates every Link field and Single
pointing at the UOM in the same transaction (Item Stock/Purchase/Sales UOM,
UOM Conversion Detail, Item Price, Item Barcode, Bin, Stock Ledger Entry,
transaction item rows, UOM Conversion Factor, Stock Settings). The Select field
`Item.custom_price_uom` is not a Link, so its stored `Dozen`/`Nos` values are
rewritten through the governed
`dukkan_guard.setup.migrate_legacy_uom_field_values` endpoint without running
Item save hooks. No hand-written SQL is required; the script only calls
ERPNext's own rename endpoint (which performs the `tabUOM` rename and Link
rewrites). `dukkan_guard.setup.apply_configuration` and
`repair_desk_layout_if_configured` run it synchronously before config/desk;
`prepare_first_run` enqueues it as `dukkan_guard.setup.migrate_uom_job`.

Credentials come from the environment (never commit them):

```bash
export ERPNEXT_URL=http://localhost:8080            # https://… on the store LAN
export ERPNEXT_USER=Administrator ERPNEXT_PASSWORD=…  # dev only
# or, preferred: ERPNEXT_API_KEY / ERPNEXT_API_SECRET

python3 infra/erpnext-config/apply.py --config infra/erpnext-config/config.yaml            # dry run
python3 infra/erpnext-config/apply.py --config infra/erpnext-config/config.yaml --apply    # write
python3 infra/erpnext-config/apply_desk.py --config infra/erpnext-config/desk.yaml         # dry run
python3 infra/erpnext-config/apply_desk.py --config infra/erpnext-config/desk.yaml --apply # write
```

The dry run prints one line per entry (`create` / `update` / `noop` / `missing`). Re-running after an apply must print **0 changes** — that is the idempotency check. Reapply after every upgrade (DEC-35 / E-03 acceptance).

## Scope

- Property setters: Check-type properties (hidden, read-only) by default; set `property_type: Data` on an entry for a non-check property such as a text default.
- Workspaces: global visibility (`is_hidden`) and, for the Dukkan workspaces, shortcuts, links, charts and cards (`desk.yaml`). Per-role refinement lands with the roles/users task (E-16).
