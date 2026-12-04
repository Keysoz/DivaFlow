# 31 — Vendor console (offline licenses, customers and payments)

Status: implemented in `vendor/console` (VEN-01) on 2026-12-04. This document is
vendor-only and is **not** part of the customer install.

## 1. Why it exists

`docs/30-licensing.md` defines the customer side: a 30-day trial, an annual
subscription, a 14-day grace window and an Ed25519 key bound to the
installation ID. Before VEN-01 the only way to create that key was
`scripts/diva-license.py`, and the seller had no record of who bought which
installation, when it expires or what was paid.

The vendor console is a small local web application that keeps that ledger and
signs keys with the same code as the CLI. It is a single-user tool on the
seller's own PC:

- bound to `127.0.0.1` only, no remote access and no cloud dependency;
- Arabic-first with an English toggle, like the store;
- stores customers, installations, licenses, renewals and payments in SQLite;
- never ships to customers and never enters the store image or installer.

## 2. Threat model and hard rules

The private key is the product. The console does not change that model:

- The private key remains a PEM file **outside the repository**, by default
  `C:\DivaStore\license-private-key.pem`. Only its path is stored in
  `%LOCALAPPDATA%\DivaVendor\config.json`.
- The console never writes the private key to the database, logs, exports or
  the web page. The settings page shows only the derived public key.
- The database, backups and exported `.key` files live under the console home
  or `C:\DivaStore\issued`, never inside the repository.
- `vendor/` is ignored by Docker and is not referenced by the store Dockerfile,
  the compose files or the installer. A contract test fails if that changes.
- The web UI is local only. It still uses a password hash (Argon2id), a signed
  session cookie and a CSRF token on every POST, so another local process or a
  browser tab cannot silently issue keys.

## 3. Layout

```
packages/licensing-signer/     shared Ed25519 helpers (no private key inside)
scripts/diva-license.py        vendor CLI, now calls licensing_signer
vendor/console/
  src/diva_vendor/
    cli.py                     init, serve, backup, public-key
    config.py                  paths, password hash, session secret
    db.py / models.py          SQLite ledger (customers, installations, licenses, payments, events)
    ledger.py                  serials, renewals, supersede chain, dashboard counts
    web.py                     FastAPI routes, auth, CSRF, issue/reveal/download
    i18n/{ar,en}.json          Arabic-first strings, identical key sets
    templates/                 server-rendered pages
```

## 4. First run

On the vendor machine, with the private key already created by
`scripts/diva-license.py generate-keypair`:

```powershell
cd <repo>\diva-spec-v5-3-final\diva-spec
py -m pip install fastapi uvicorn jinja2 sqlalchemy argon2-cffi python-multipart itsdangerous
$env:PYTHONPATH = "packages/rules-engine/src;packages/licensing-signer/src;vendor/console/src"

py -m diva_vendor init --private-key C:\DivaStore\license-private-key.pem
py -m diva_vendor serve
```

Open `http://127.0.0.1:8090`. `init` asks for a password of at least eight
characters and writes `%LOCALAPPDATA%\DivaVendor\config.json`, `ledger.db` and
`backups\`. Use `--home` for a different folder, `--export-dir` for exported
keys, and `--force` only when deliberately replacing the password or paths.

`py -m diva_vendor public-key` prints the public key derived from the private
key. It must equal `PUBLIC_KEY_HEX` in
`apps/diva_guard/diva_guard/licensing.py`; the settings page shows the same
check and a red warning when a rotated pair does not match the shipped store.

## 5. Daily workflow

1. **Customer** — create the customer once (Arabic name, English name, phone,
   email, tax ID, address, notes).
2. **Installation** — add each store PC with its installation ID (from
   `/diva-license`), a label and the site URL. The ID is unique in the ledger.
3. **Issue / renew** — open the installation, choose the edition
   (Basic/Pro/Enterprise), the end date, grace days and limits. A renewal
   extends an active term by one year; an expired or trial installation starts
   one year from today. The console signs the payload and redirects to the
   license page.
4. **Deliver** — the license page shows a masked key. **Show key** reveals it
   for the session and enables **Download .key**. Send only that file to the
   customer, who pastes it into `/diva-license`.
5. **Reissue** — if the customer loses the key, reissue the same terms as a new
   serial; the previous row stays in history and is marked superseded.
6. **Payments** — record EGP amounts (integer piastres internally), method
   (InstaPay, Vodafone Cash, Fawry, bank, cash), reference, date and optional
   license.
7. **Back up** — `py -m diva_vendor backup` or the Settings button copies the
   SQLite database to `backups\ledger-YYYYMMDD-HHMMSS.db`. Keep a copy offline
   with the private key's own backup.

## 6. License IDs

Serials are `DIVA-EG-YYYY-NNNN`, where `YYYY` is the issue year and `NNNN` is
the next free number for that prefix and year. The ID is stored in the signed
payload, so a mistake cannot be corrected by editing the row; issue a new key.
A prefix can be changed in Settings for a different reseller series.

## 7. Tests and checks

```powershell
$env:PYTHONPATH = "packages/rules-engine/src;packages/licensing-signer/src;packages/erpnext-adapter/src;apps/cloud-api/src;apps/local-api/src;vendor/console/src;infra/erpnext-config"
py -m pytest tests/vendor tests/config/test_vendor_console_contract.py -q
py -m ruff check packages/licensing-signer vendor/console scripts tests/vendor
py -m mypy
```

Covered: signer round-trip and tamper refusal; CLI/console key parity;
serial allocation; renewal extension and supersede chain; reissue; amounts;
dashboard counts; login, CSRF, issue, reveal, download and verify; i18n key
parity; public-key agreement with `diva_guard`; and static guarantees that the
console is absent from the store image, compose files and installer.

## 8. Deliberate limits (v1)

- Single local user and password; no roles, no remote login.
- No remote status check or revocation. The site is offline by design; a
  revoked customer is handled commercially, not by a network call.
- No invoice PDFs, VAT accounting or multi-currency. The ledger is a record of
  payments, not an accounting system.
- No executable signing, auto-update or cloud sync.
- The console is not installed as a Windows service; run it when issuing keys
  and keep the SQLite file backed up.

## 9. Change log

- 2026-12-04 (VEN-01, DEC-114): first version. Shared `licensing-signer`
  package, CLI refactor, local FastAPI console with customers, installations,
  licenses, renewals, payments, settings, backups, Arabic/English UI and
  contract tests.
