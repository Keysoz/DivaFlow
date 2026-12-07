# Cloud foundation — PUB-01 and PUB-02

Status: **partial** (code and local tests done; VPS deployment, the real
WireGuard link, uptime alerts and object storage still need the owner's cloud
account).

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

## Next tasks

PUB-02 is code complete and tested; it still needs the real WireGuard tunnel and
`STORE_GATEWAY_*` values on the VPS before the 60-second/zero-drift acceptance
can be demonstrated against production-like data. Next: PUB-03 (Telegram bot
skeleton, owner alerts) and PUB-04 (Control Room shell). The database models and
auth are ready for them.
