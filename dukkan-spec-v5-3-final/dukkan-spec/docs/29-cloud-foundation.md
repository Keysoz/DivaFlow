# Cloud foundation — PUB-01, PUB-02 and PUB-03

Status: **partial** (code and local tests done; VPS deployment, the real
WireGuard link, the Telegram bot token, uptime alerts and object storage still
need the owner's accounts).

## What exists

`apps/cloud-api` (FastAPI) now has:

- **PostgreSQL** via SQLAlchemy 2 and Alembic (`apps/cloud-api/migrations`).
- **Auth:** a single owner bootstrap guarded by a one-time `BOOTSTRAP_TOKEN`
  (constant-time compare; a partial unique index enforces one owner); passwords
  hashed with Argon2id; short-lived JWT access tokens (30 min) and refresh tokens
  stored as SHA-256 hashes (14 days). Refresh rotation is an atomic conditional
  update; replaying a rotated token revokes every session for that user.
- **MFA:** TOTP (RFC 6238) for every owner login, with secrets encrypted under a
  dedicated `MFA_ENCRYPTION_KEY` (separate from `JWT_SECRET`) and eight single-use
  recovery codes (hashed). An owner cannot obtain a token until MFA is enabled;
  staff MFA is optional and uses the same setup/enable endpoints. The secret can
  only be initialized once; a reset is an audited manual procedure.
- **Audit log:** bootstrap, MFA setup/enable/failure, login success/failure,
  refresh/reuse, logout and user creation, with actor, trusted-proxy-aware IP and
  result. `GET /admin/audit` (owner) returns the latest entries. Rows are indexed
  for the rate-limit query.
- **Health:** `GET /health` (liveness) and `GET /ready` (database check) for the
  reverse proxy and Uptime Kuma.
- **Rate limit:** five failed password/MFA attempts per email **or IP** in 15 minutes return 429; attempts are audited. The threshold is intentionally low; tune it on staging.
- Security headers and a CORS allow-list from the environment.

### Endpoints

```
POST /auth/bootstrap        X-Bootstrap-Token; one owner only; returns TOTP secret + URI
POST /auth/mfa/setup        email + password; regenerates a pending TOTP secret
POST /auth/mfa/enable       email + password + TOTP; returns recovery codes
POST /auth/login            email + password + TOTP or recovery code
POST /auth/refresh          rotate the refresh token
POST /auth/logout           revoke the refresh token
GET  /auth/me               current user
POST /admin/users           owner creates staff/admin users
GET  /admin/audit           latest audit entries (owner)
GET  /health, /ready        liveness and database readiness
```

An owner is blocked from `/auth/me` and every protected route until MFA is on
(`MFA setup required for the owner`); login returns `mfa_required` without a code.

## Store link and catalog cache (PUB-02)

The cloud reaches the store only through `local-api` over the Link.

**Store gateway (`apps/local-api`)**

```
GET /gateway/health                 bearer; liveness for the watchdog
GET /gateway/changes                bearer; cursor=... for a delta page
GET /gateway/changes?full=true      bearer; offset/limit paging for reconcile
```

Every response is typed. A page carries `items`, the next `cursor` (the newest
`modified` value, opaque to the caller), `full` and `has_more`. Full pages are
ordered by item name so paging is stable; delta pages are ordered by `modified`.
The adapter methods are `ErpNextClient.get_items_changed_since()` and
`get_items_page()` (`packages/erpnext-adapter`).

**Cloud (`apps/cloud-api`)**

- `CatalogItem`, `CatalogState` and `LinkState` are new tables (Alembic
  `0002_catalog_link`). The cache is read-only and holds only the fields needed
  for browsing and AI answers; every order, price and stock check is still
  revalidated through the gateway.
- `catalog.py` upserts a delta page and reconciles: the full scan pages every
  active item, removes cache rows the store no longer returns, and fails loudly
  if the final cache count differs from the store count.
- `link.py` records one health signal. The transition rule is pure
  (`rules_engine.next_link_state`): three consecutive failures open the circuit
  (`store_offline`), three consecutive successes close it (`store_online`).
  Opening and closing are audited as `store.link_closed` / `store.link_opened`.
- `worker.py` runs one asyncio task: every `LINK_CHECK_INTERVAL_SECONDS` (15 s)
  it probes health, then runs a delta sync when online. The first successful
  tick seeds the cache with a full reconcile; a reconcile repeats when
  `CATALOG_FULL_RECONCILE_HOURS` (24 h) has elapsed. While the circuit is open no
  catalog work is attempted, so browsing serves the last good cache with a
  "prices may be outdated" notice (the notice is PUB-03/04 UI work).
- An item change therefore appears within one tick (15 s, target under 60 s);
  the full reconcile is the zero-drift backstop.

**Settings** (secret manager outside dev):

```
STORE_GATEWAY_URL=http://10.8.0.1:8000     # local-api over WireGuard
STORE_GATEWAY_TOKEN=<the local-api bearer token>
LINK_WATCHDOG_ENABLED=true                 # default false so a laptop does not poll
LINK_CHECK_INTERVAL_SECONDS=15
CATALOG_FULL_RECONCILE_HOURS=24
```

Outside `dev`, startup refuses a `STORE_GATEWAY_URL` without a token. The token
is the same `LOCAL_API_TOKEN` the store already uses for its API.

**Admin endpoints** (owner/admin bearer):

```
GET  /admin/link                 current state and counters (no probe)
POST /admin/link/check           probe now and apply one signal
GET  /admin/catalog/state        cursor, item_count, last delta/full times
GET  /admin/catalog/items        browse/search the cache
POST /admin/catalog/sync         run one delta now
POST /admin/catalog/reconcile    run a full reconcile now
```

**Evidence:** local tests cover the state machine, delta upsert, paging,
reconcile deletion, an empty store, offline short-circuit, the full-reconcile
cadence, admin auth/roles and the HTTP client. A live run against the dev
ERPNext returned `RD-123` from both the delta and the full page, and the
gateway answered 401 without the service token. Alembic `upgrade head` and
`downgrade 0001_initial` both ran cleanly on SQLite.

## Telegram admin bot and owner alerts (PUB-03)

The bot runs inside `apps/cloud-api` (M-TELEGRAM-ADMIN) and is **webhook only**:
one process owns incoming updates (DEC-119). The transfer is one HTTP endpoint:

```
POST /telegram/webhook    header X-Telegram-Bot-Api-Secret-Token must match
                          TELEGRAM_WEBHOOK_SECRET (constant-time compare)
```

Without a configured secret every update is refused, so a half-configured bot
fails closed. Telegram retries an update when a webhook fails, so the processed
`update_id` is stored (`telegram_updates`); a retry returns `duplicate: true`
and runs nothing.

**Accounts and roles.** A Telegram account is never trusted on its own: the
owner links an id to an existing cloud user with
`POST /admin/telegram/link {telegram_user_id, email, language}`. An unlinked id
is audited (`telegram.denied`) and gets **no reply**, so the bot does not
advertise itself to strangers. The linked user's role decides what runs, and
that policy is a shared pure rule (`rules_engine.telegram`): `/start`, `/help`
and `/whoami` are open to every linked role; `/link` needs owner or admin.
Unknown commands (`/orders` before its task exists) are refused rather than
answered vaguely.

**What the skeleton does.** `/link` reads the current link state (no probe) and
offers an inline **Refresh status** button. The button calls
`rules_engine`-checked `link:check`, probes `GET /gateway/health` through the
same `cloud-api` gateway client, records the signal and re-sends the state.
Arabic is the default; English is chosen only when the linked account is set to
`en`. Every string comes from `locales/ar.json` and `locales/en.json`, and the
translation test fails if the two files diverge.

**Owner alerts.** Link-state transitions alert the owner automatically: three
failures send `alert.link_closed`, three successes send `alert.link_opened`
(audited `telegram.alert_sent` / `telegram.alert_failed`). The alert is sent
after the state commit, so a Telegram failure never rolls back the health
record. The owner chat is `TELEGRAM_OWNER_CHAT_ID`, else the linked owner
account. `POST /admin/telegram/alert-test` sends one test message.

**Settings** (secret manager outside dev):

```
TELEGRAM_BOT_TOKEN=<BotFather token>            # secret
TELEGRAM_WEBHOOK_SECRET=<A-Z a-z 0-9 _ ->       # secret, 1-256 chars
TELEGRAM_WEBHOOK_URL=https://cloud.example.com/telegram/webhook
TELEGRAM_OWNER_CHAT_ID=123456789                 # optional; linked owner also works
TELEGRAM_API_BASE_URL=https://api.telegram.org
TELEGRAM_TIMEOUT_SECONDS=10
```

Outside `dev`, a bot token without a webhook secret refuses to start, and a
webhook URL without a token refuses too (DEC-119).

**Admin endpoints** (owner unless stated):

```
GET    /admin/telegram                 configuration state (no secrets)
GET    /admin/telegram/users           linked accounts (owner/admin)
POST   /admin/telegram/link            link a Telegram id to a cloud user
DELETE /admin/telegram/link/{id}       deactivate a link
POST   /admin/telegram/alert-test      send one test alert to the owner
POST   /admin/telegram/webhook         call setWebhook with the configured URL
DELETE /admin/telegram/webhook         call deleteWebhook
```

**Evidence:** the Bot API client is tested with `httpx.MockTransport` (token
path, payload, no token in an error message), and the webhook tests cover the
secret header, an unlinked account, staff versus admin commands, the unknown
command, deduplicated retries, the callback button, link/unlink, the test alert
and the translation parity. A live delivery needs the owner's bot token and
chat id (pending). Alembic `0003_telegram` upgrades and downgrades cleanly on
SQLite.

**Running the bot on a laptop (DEC-120).** Telegrams deliver either by webhook
or by polling, never both: `getUpdates` answers `409 Conflict` while a webhook
is registered. A laptop has no public HTTPS URL, so development may set:

```
ENVIRONMENT=dev
TELEGRAM_BOT_TOKEN=<token from @BotFather>
TELEGRAM_POLLING_ENABLED=true
TELEGRAM_OWNER_CHAT_ID=<your chat id>      # optional; link the owner instead
```

The poller deletes the webhook once at start and then long-polls. It is refused
outside `dev`, needs a token, and refuses to start without one, so production
stays webhook-only. A malformed update is logged and skipped, and the stored
`update_id` still makes a redelivery safe.

## Low-stock alerts (ENH-I-02)

The owner wants to hear when a warehouse is running out, and to know where else
the item still is. The split follows the architecture: **the store decides what
is low** (it is the only component that reads ERPNext, and the threshold rule is
shared), **the cloud decides whether to speak** (it owns the Telegram token).

```
GET /gateway/low-stock        local-api, service token
POST /admin/stock/check       cloud, owner/admin: poll now
GET  /admin/stock             cloud, owner/admin: current state
```

**The rule** (`rules_engine.low_stock`):

- Every **sellable warehouse is judged on its own**, never as a combined total.
  Only warehouses in `LOW_STOCK_WAREHOUSES` are read (default
  `Main Inventory,Shop`), so Gallery, Returns and Defects and In Transit are
  ignored. A name that matches no warehouse is reported as
  `missing_warehouses`, not silently dropped.
- The threshold is **10 Dozens**, converted into each item's own stock UOM:
  120 for a `Nos` item, 10 for a `Dozen` item. `Bin.actual_qty` is kept in that
  UOM, so the comparison stays exact. An item whose UOM is neither is skipped
  and counted (`skipped_uom_items`) rather than guessed.
- "Under" is strict: exactly 10 Dozens is not low, 0 or negative is **out**.
- An item can carry its own exception through ERPNext's own **`Item Reorder`**
  rows (`warehouse_reorder_level`, in the item's stock UOM), so no custom field
  is needed (DEC-29).
- A report includes the item's other sellable warehouses, so staff transfer
  instead of re-ordering.

**The cadence** is also a rule: alert on entering `low`/`out`, then at most once
every 24 hours while it stays low, and stay silent on recovery (the row is
deleted; a later dip alerts again). A failed send leaves `last_alerted_at`
unset so the next run retries; a failed poll changes nothing.

**Settings:**

```
STOCK_ALERTS_ENABLED=false          # cloud; requires STORE_GATEWAY_URL
STOCK_ALERT_INTERVAL_MINUTES=15     # cloud poll interval
LOW_STOCK_WAREHOUSES=Main Inventory,Shop   # local-api, comma separated
```

**Telegram.** `/stock` (owner/admin) prints the cached low-stock list; the
automatic alert is one message listing up to ten items with their other
warehouses, sent to the owner chat.

**Evidence:** the rules are tested for Dozens/Nos conversion, the strict
boundary, per-warehouse judgement, overrides, unsupported UOMs, warehouse
matching and the alert cadence. The local endpoint is tested for the service
token, warehouse selection, sibling stock, out-of-stock and overrides; the cloud
side for first-run, silence, the daily repeat, worsening, recovery, a failed
send, the admin roles and the HTTP client. Live on the dev ERPNext the endpoint
returned `Stores - DSC` with `RD-123` at 100 Dozens (stock UOM Dozen) and no
alert, which is the correct answer for a 10-Dozen threshold, and answered 401
without the service token.

## Large-document alerts (DEC-123)

The owner asked to hear when a single customer receipt crosses 50,000. That is
**one rule, one document type**:

- The watched document is the **Sales Invoice**, and the amount is
  `base_grand_total` (company currency, so it does not move with exchange
  rates). Purchase Receipt uses the same path but is **off by default**.
- "Exceeds" is **strict**: exactly 50,000.00 does not alert. The predicate is
  `rules_engine.large_documents.exceeds`, and the threshold parser refuses a
  negative or unparsable amount instead of silently defaulting.
- `local-api` serves `GET /gateway/large-documents` behind the service token and
  returns a `modified` cursor. `doctype` narrows the feed so each document type
  keeps its own cursor. Without `since` it returns the newest rows
  (newest-first) so the cloud can seed.
- The cloud only speaks. On its **first poll it seeds the cursor silently**, so
  switching the feature on never dumps history into Telegram. Later polls ask
  for rows newer than that feed's cursor, drop anything already in
  `document_alerts` (unique on `(doctype, name)`), and advance the cursor only
  after a message actually left. A failed send is retried on the next run; no Telegram token
  means nothing is marked as reported.

**Settings:**

```
LARGE_SALE_THRESHOLD=50000              # local-api; blank or 0 disables
LARGE_PURCHASE_THRESHOLD=               # local-api; blank = off
LARGE_DOCUMENT_ALERTS_ENABLED=false     # cloud; requires STORE_GATEWAY_URL
LARGE_DOCUMENT_ALERT_INTERVAL_MINUTES=5 # cloud poll interval
```

**Endpoints:** `GET /admin/documents` lists what has been reported (newest
first) and `POST /admin/documents/check` polls now. Both are admin-only and
audited through the normal Telegram alert log.

**Evidence:** `rules_engine` tests cover the strict boundary, blank/zero
disabling, a negative and an unparsable threshold; the local endpoint is tested
for the service token, the default sales-only rule, the purchase switch, the
cursor and the newest-first seeding; the cloud side for silent seeding, a new
document, dedupe, a failed send, no Telegram, cursor advance, the admin roles,
the HTTP client and Arabic/English text. Alembic `0005_document_alerts` upgrades
and downgrades cleanly.

## Licence expiry alerts (DEC-124)

The owner asked to hear before a Dukkan licence or trial runs out. The decision
(2026-12-10): **warn 30 days before the end, repeat at most once a week** while
the licence stays in the window. The store keeps deciding, the cloud keeps
speaking:

- `rules_engine.licensing.should_warn_expiry` is the one predicate:
  `WARNING_DAYS = 30`, `WARNING_REPEAT_DAYS = 7`. It warns only while the store
  is still usable (`active`, `trial`, `grace`). A **lifetime** key never warns;
  an already read-only licence (`subscription_expired`, `trial_expired`,
  `invalid_key`, `clock_tamper`) is not "expiring" — the store already shows it.
- `dukkan_guard` owns key verification and the trial/grace clock. `local-api`
  serves `GET /gateway/license` behind the service token and only forwards that
  snapshot. A store without `dukkan_guard` answers `available: false`, so the cloud
  stays quiet instead of failing every poll.
- The cloud stores the snapshot and the last warning in `license_alert_state`
  (Alembic `0006_license_alerts`). It warns on the first poll inside the window,
  then not again for seven days. A **failed send leaves `last_alerted_at`
  unset**, so the next run retries. A **changed expiry date** (the owner renewed)
  resets the warning cycle, so a renewal is never silenced by the old window.
- Trial, paid-subscription and grace states have their own Arabic-first and
  English messages, with the customer and edition appended when known.

**Settings:**

```
LICENSE_ALERTS_ENABLED=false          # cloud; requires STORE_GATEWAY_URL
LICENSE_ALERT_INTERVAL_HOURS=24       # cloud poll interval
```

**Endpoints:** `GET /admin/license` returns the last snapshot; `POST
/admin/license/check` reads the store now and warns if due. Both are admin-only;
every send is audited as `telegram.alert_sent` / `telegram.alert_failed`.

**Evidence:** the rule tests cover the 30/31-day boundary, lifetime, read-only
states, grace, the weekly repeat, a naive timestamp and a missing day count; the
local endpoint is tested for the service token, a normal snapshot, a lifetime key
and a store without the app; the cloud side for first warning, silence outside
the window, lifetime, read-only, the weekly cadence, renewal reset, a failed send
retry, no Telegram, a missing app, a gateway failure, the admin roles, the audit
entry, the HTTP client and Arabic/English text. Alembic `0006_license_alerts`
upgrades and downgrades cleanly. Live on the dev ERPNext the adapter returned
`active`, `days_left: 726`, customer `احمج`, edition `pro` — far outside the
30-day window, so no alert, which is the correct answer.

## The 21:00 daily summary (DEC-126)

The owner chose four numbers for the end-of-day message: **today's sales
total, the invoice count, the cash collected, and how many items are low or
out**. It arrives at **21:00 Africa/Cairo**. The store computes, the cloud
schedules and speaks:

- `rules_engine.daily_summary` owns the money and the calendar. It sums the
  **Cairo** trading day in `Decimal` (`business_date`), never the UTC day, so a
  23:30 sale belongs to that day. `sales_total` is net of credit notes; returns
  are counted separately and subtracted. `cash_collected` is customer money
  received minus customer refunds — supplier payments and internal transfers
  are not counter cash.
- `local-api` serves `GET /gateway/daily-summary` behind the service token:
  submitted Sales Invoices and customer Payment Entries for the Cairo date,
  company-currency `base_*` amounts, the company currency read from ERPNext,
  and the low/out counts from the **same** low-stock report the alert uses (so
  the two can never disagree). An amount that is not a number and an unknown
  payment type are refused, not treated as zero.
- `summary_due` sends **once per trading date at 21:00 Cairo**. A restart after
  21:00 does not repeat a summary that already left, and a restart before 21:00
  does not send yesterday's numbers. Before 21:00 the store is not polled.
- `daily_summary_state` (Alembic `0007_daily_summary`) records the last numbers
  and the last successful send. `business_date` is only advanced when the
  message actually left, so a failed send is retried on the next tick.
- Arabic-first and English text, with a returns line only when there were
  returns. Amounts use two decimals and a thousands separator, not floats.

**Settings:**

```
DAILY_SUMMARY_ENABLED=false          # cloud; requires STORE_GATEWAY_URL
DAILY_SUMMARY_HOUR=21                # Cairo hour
DAILY_SUMMARY_INTERVAL_MINUTES=5     # how often the due check runs
```

**Endpoints:** `GET /admin/daily-summary` returns the last summary that left;
`POST /admin/daily-summary/check` runs the due check now. Both are admin-only;
sends are audited as `telegram.alert_sent` / `telegram.alert_failed`.

**Evidence:** rule tests cover the Cairo date across midnight, a naive moment,
net-of-returns maths, customer refunds, an empty day, a boolean string return,
a non-numeric amount, an unknown payment type, the 21:00 boundary, once per
date and an impossible hour. The local endpoint is tested for the service
token, the four numbers, the currency, the low/out counts and decimal strings.
The cloud side is tested for no store call before 21:00, one send per date, the
next day, a failed-send retry, no Telegram, a gateway failure, the admin roles,
the audit entry, the HTTP client and Arabic/English text. Alembic
`0007_daily_summary` upgrades and downgrades cleanly. Live on the dev ERPNext,
2026-12-10 returned zero invoices, `EGP`, and zero totals; the 2026-12-05 query
returned `ACC-SINV-2026-00001` at `550.0`, which is the correct invoice for that
date.

## Run locally

```
cp infra/compose/.env.example infra/compose/.env   # fill POSTGRES_PASSWORD, JWT_SECRET, BOOTSTRAP_TOKEN
make dev-cloud
# then bootstrap once (example uses the dev defaults from .env):
curl -X POST http://localhost:8000/auth/bootstrap \
  -H 'Content-Type: application/json' \
  -H "X-Bootstrap-Token: $BOOTSTRAP_TOKEN" \
  -d '{"email":"owner@example.com","password":"a-long-password"}'
# scan the returned otpauth URI, then:
curl -X POST http://localhost:8000/auth/mfa/enable \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.com","password":"a-long-password","code":"123456"}'
```

Migrations run automatically in the container (`alembic upgrade head`); locally
run `uv run alembic upgrade head` from `apps/cloud-api` with `DATABASE_URL` set.

## Secrets and deployment

- `JWT_SECRET` (≥32 random bytes), `BOOTSTRAP_TOKEN` (one-time), `POSTGRES_PASSWORD`
  and `DATABASE_URL` come from the secret manager (Bitwarden, `26`), never git.
- Set `ENVIRONMENT` explicitly (`dev`, `staging`, `production`); outside `dev`,
  startup refuses the dev JWT secret, MFA key and bootstrap token. `JWT_SECRET`,
  `MFA_ENCRYPTION_KEY` and `BOOTSTRAP_TOKEN` must each be at least 32 bytes where
  applicable and come from the secret manager.
- Deploy to a small VPS first (2 vCPU/4 GB), terminate TLS at the reverse proxy,
  expose only 443, keep the API on `127.0.0.1:8000` and PostgreSQL bound to
  localhost, set `TRUSTED_PROXIES` to the proxy address, and run Uptime Kuma and
  GlitchTip (or Sentry-compatible DSN) on the same private network. HSTS is sent
  when `ENVIRONMENT=production`.
- Back up PostgreSQL daily and test a restore quarterly; store copies in R2/B2.

## Lost password / lost MFA device

There is no self-service reset (by design). The owner must:

1. Stop the API or use a maintenance shell on the VPS (never edit production data
   from an agent session).
2. Record the action in the audit log/runbook.
3. Clear the affected user's `totp_secret_encrypted`, `mfa_enabled` and
   `recovery_codes_hashed` with a reviewed SQL statement, force a password reset,
   then re-run MFA setup/enable. The owner's new secret is scanned immediately.
4. Rotate `JWT_SECRET` if a token may be compromised (this signs out everyone).

This procedure is pending an audited admin CLI; until then it is a documented
manual operation for the owner only.

## Known test gap

The suite runs against SQLite; a PostgreSQL integration test (refresh/timestamps)
still needs a reachable Postgres in CI or staging. The Docker Hub pull was not
available in this session, so it could not be run locally.

## Pending owner actions

- Create the cloud VPS/domain, DNS and TLS; provide the provider account.
- Provide the GlitchTip/Sentry DSN (or approve self-hosted GlitchTip) and the
  Uptime Kuma monitor target.
- Approve the object-storage bucket (R2 or B2) for media/backups.
- Create the admin bot with `@BotFather`, then provide `TELEGRAM_BOT_TOKEN`, a
  `TELEGRAM_WEBHOOK_SECRET`, the public `TELEGRAM_WEBHOOK_URL` and the owner
  chat id (or link the owner's Telegram account first) so a live alert can be
  delivered.

## Next tasks

PUB-02 is code complete and tested; it still needs the real WireGuard tunnel and
`STORE_GATEWAY_*` values on the VPS before the 60-second/zero-drift acceptance
can be demonstrated against production-like data.

PUB-03 is code complete and tested with a mocked Bot API. It still needs the
owner's bot token (`@BotFather`) and owner chat id before a live alert can be
delivered; see the Telegram section above. Next: PUB-04 (Control Room shell).
The cached catalog and the link state are ready to feed its pages.
