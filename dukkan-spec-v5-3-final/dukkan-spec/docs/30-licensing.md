# 30 Offline Licensing

Commercial licensing for the on-premises Dukkan install (TASK-LIC-01). The
store is sold with a **30-day trial**, then a paid **annual subscription** or a
**perpetual (lifetime) license**, activated with an **offline license key**.
The customer site never needs the internet: the key is a JSON payload signed
by the vendor and verified with a public key embedded in `dukkan_guard`.

## 1. Shape of the deal

| Phase | Duration | Behaviour |
|---|---|---|
| Trial | 30 days from the first status read | Full Dukkan features |
| Active | Until `subscription_until` | Full Dukkan features |
| Perpetual | No end date (`lifetime: true`) | Full Dukkan features, never expires |
| Grace | 14 days after expiry | Full Dukkan features, banner shown |
| Lapsed | After grace | Dukkan features read-only, renewal page reachable |

Editions are **Basic / Pro / Enterprise**. The limits live in the signed
payload, not only in the code, so a negotiated Enterprise deal needs no release:

| Edition | Users | Branches | Terminals |
|---|---|---|---|
| Basic | 3 | 1 | 1 |
| Pro | 10 | 3 | 5 |
| Enterprise | unlimited | unlimited | unlimited |

`0` means unlimited. `scripts/dukkan-license.py issue` takes `--users`,
`--branches`, `--terminals` to override any default for one key.

## 2. Why this design

* **Offline.** Many Egyptian shops have unstable or no internet. An online
  activation service would lock a paying customer out of their own till.
* **Asymmetric signature.** Only the vendor holds the Ed25519 private key. The
  site carries only the public key, so a customer cannot mint keys even with
  full access to the source.
* **Bound to one install.** The payload names the site's `installation_id`, so
  copying a key to a second store is refused.
* **Dukkan-only enforcement.** The gate blocks the Dukkan namespaces (`/pos`,
  `dukkan_guard.`, `custom_reports.`, `dukkan_desk.`) and leaves `frappe.*` and
  `erpnext.*` untouched. ERPNext is GPLv3 and must keep working without a Dukkan
  license; only the Dukkan layer is commercial.
* **Fail open on bugs.** If the licensing code itself errors, the request is
  logged and allowed. A licensing bug must never lock the owner out of their
  ERPNext data.

**Limits of an offline scheme.** A determined customer with root on the server
can patch the Python. This protects against casual copying, not against a
motivated attacker; that is an accepted trade-off for offline operation. If
stronger enforcement is needed later, add an optional online heartbeat that
only *records* status (never gates), plus watermarked builds per customer.

## 3. Wire format

A key is one line:

```
base64url(canonical JSON) + "." + base64url(Ed25519 signature)
```

* **Canonical JSON** = UTF-8, keys sorted, compact separators `,` `:`, and the
  `signature` key removed if present. The vendor signs exactly these bytes and
  the site verifies exactly these bytes (`rules_engine.licensing.canonical_payload`).
* **base64url** without `=` padding, decoded leniently (padding restored).

Payload fields:

| Field | Type | Notes |
|---|---|---|
| `license_id` | string | Vendor reference, e.g. `DUKKAN-EG-2027-0001` |
| `customer` | string | Legal/customer name, Arabic or English |
| `edition` | string | `basic`, `pro`, `enterprise` |
| `installation_id` | string | The target site's ID |
| `issued` | ISO date | Issue date |
| `subscription_until` | ISO date or `null` | End of the paid term (inclusive); `null` only for a lifetime key |
| `lifetime` | bool | `true` for a perpetual key; annual keys may omit it |
| `grace_days` | int | Default 14 |
| `limits` | object | `users`, `branches`, `terminals` (0 = unlimited) |
| `features` | string[] | e.g. `pos`, `ops`, `labels`, `statements` |

Extra vendor fields are preserved by validation, so a future payload does not
need a code release.

## 4. Key management

* **Private key:** `C:\Dukkan\license-private-key.pem` on the vendor
  machine. It is **never** in the repository; `.gitignore` covers
  `license-private-key.pem`, `*.license-key` and `licenses/`, and the CLI
  refuses to write a key inside the repo. Keep a backup offline (Bitwarden
  attachment or a printed/encrypted copy); losing it means issuing a new
  keypair and rebuilding every install.
* **Public key:** embedded as `PUBLIC_KEY_HEX` in
  `apps/dukkan_guard/dukkan_guard/licensing.py`. Rotating the pair requires a
  release.
* **Customer keys** are files (`DUKKAN-EG-2027-0001.key`), sent by email or
  WhatsApp and pasted into `/dukkan-license`.

Generate a pair (once):

```bash
python scripts/dukkan-license.py generate-keypair \
  --private-key C:\Dukkan\license-private-key.pem
```

The command prints the public key hex; paste it into `PUBLIC_KEY_HEX`.

## 5. Issuing and checking a key

Issue an annual Pro key:

```bash
python scripts/dukkan-license.py issue \
  --private-key C:\Dukkan\license-private-key.pem \
  --customer "شركة النور للتجارة" \
  --installation-id 2fcc169a2641ce11dadd13d1ac674a7f \
  --edition pro --until 2027-12-04 \
  --license-id DUKKAN-EG-2027-0001 \
  --out DUKKAN-EG-2027-0001.key
```

Verify before sending (fails with exit code 1 on a tampered key):

```bash
python scripts/dukkan-license.py verify \
  --key-file DUKKAN-EG-2027-0001.key \
  --public-key e3e04cbcf97b40290d5940d3726b6f39977e96550f00e699564e71f810b650b9
```

Renewals issue a new key for the same `installation_id`; the customer pastes
it on `/dukkan-license`, which replaces the old key.

Issue a perpetual (lifetime) key — omit `--until` and pass `--lifetime`:

```bash
python scripts/dukkan-license.py issue \
  --private-key C:\Dukkan\license-private-key.pem \
  --customer "شركة النور للتجارة" \
  --installation-id 2fcc169a2641ce11dadd13d1ac674a7f \
  --edition enterprise --lifetime \
  --license-id DUKKAN-EG-2027-0002 \
  --out DUKKAN-EG-2027-0002.key
```

The vendor console exposes the same option as a **Perpetual license (no end
date)** checkbox on the installation page. A perpetual key reports
`lifetime: true` and no `subscription_until`; the store treats it as active
forever, with no grace clock.

## 6. Activation and storage

* The **installation ID** is created lazily and stored in `site_config.json` as
  `dukkan_installation_id` (16 random bytes, hex). The owner reads it from
  `/dukkan-license` and sends it to the vendor.
* `/dukkan-license` is a server-rendered page, Arabic-first and RTL, with an
  English toggle (`?lang=ar|en`). Guests are redirected to login. Only a
  System Manager sees the activation form.
* `dukkan_guard.api.activate_license` verifies the Ed25519 signature, validates
  the payload, checks the installation ID, stores the key on the **Dukkan
  License** single doctype (read-only fields), writes an `Activity Log` entry,
  clears the status cache and returns the new state.
* The **Dukkan License** single keeps the key, the decoded terms, the trial
  start, `last_seen` (heartbeat) and the last computed status.

## 7. Status and enforcement

`dukkan_guard.licensing.get_status()` returns one dictionary used by the API,
the pages and the gate: `state`, `reason`, `read_only`, `in_grace`,
`days_left`, dates, customer, edition, limits, features, `show_banner`,
`message`. The rule engine (`rules_engine.licensing.evaluate_license`) owns the
clock:

* no key → trial (started on first read); after 30 days → `trial_expired`
* key valid with `lifetime: true` → `active` with no end date
* key valid and today ≤ `subscription_until` → `active`
* expired but inside grace → `grace`
* after grace → `subscription_expired`
* invalid/tampered key → `invalid_key`
* system clock jumped more than a day behind `last_seen` → `clock_tamper`

`read_only` is the only field enforcement reads.

The `before_request` hook blocks requests under `/pos`,
`/api/method/pos_next.`, `/api/method/dukkan_guard.`,
`/api/method/custom_reports.` and `/api/method/dukkan_desk.` when read-only.
Always allowed: `/assets/`, `/files/`, `/private/files/`, `frappe.*`,
`erpnext.*`, login/logout/ping, `/login`, `/update-password`,
`/dukkan-license`, `/dukkan-setup`, and the license/setup API methods (including
`activate_license`, so a lapsed store can be renewed).

A desk banner (`public/js/license_banner.js`) shows the status message and an
**Activate license** link in the trial's last 14 days, in grace and when
lapsed. The message and the action label are localized per request and are
**not** cached; the language-free state is cached for 60 seconds.

## 8. Deployment checklist

1. Build the image with the new `dukkan_guard` and `rules_engine`.
2. Run `bench --site <site> migrate` so the **Dukkan License** single exists.
   Until it does, status fails open with `error=licensing_not_installed`.
3. Open `/dukkan-license`, copy the installation ID, issue a key, paste it.
4. Confirm `state=active`, `read_only=false`, and that the banner is gone.
5. Add the vendor public key to the release notes; check it matches the build.

## 9. Tests

* `packages/rules-engine/tests/test_licensing.py` — wire format, payload
  validation, editions, trial/active/grace/expired/invalid/clock-tamper.
* `tests/config/test_licensing_contract.py` — doctype, verification entry
  points, hook wiring, activation page, vendor CLI guard, Arabic strings,
  `.gitignore`.
* Live smoke on `dukkan.local` (2026-12-04): installation ID
  `2fcc169a2641ce11dadd13d1ac674a7f`; Arabic key verifies and activates;
  wrong-installation key and tampered key refused; expired key →
  `subscription_expired` and `read_only=true`; gate blocked `/pos/`,
  `dukkan_guard.*` and `custom_reports.*` while allowing `frappe.*`, `erpnext.*`,
  `/dukkan-license`, `activate_license` and `/login`; restoring the active key
  re-allowed `/pos/`. `/dukkan-license` renders Arabic/RTL and English/LTR.

## 10. Go-to-market notes (Egypt)

Annual per-branch pricing in EGP, paid by InstaPay, Vodafone Cash or Fawry.
The EULA and the licence terms need an Egyptian legal review. The product scope
excludes VAT and e-invoicing (DEC-26). See `docs/15-agreed-scope-summary.md`.
