# 31 — Vendor console (offline licenses, customers and payments)

Status: implemented in `vendor/console` (VEN-01) on 2026-12-04. This document is
vendor-only and is **not** part of the customer install.

## 1. Why it exists

`docs/30-licensing.md` defines the customer side: a 30-day trial, an annual
subscription, a 14-day grace window and an Ed25519 key bound to the
installation ID. Before VEN-01 the only way to create that key was
`scripts/dukkan-license.py`, and the seller had no record of who bought which
installation, when it expires or what was paid.

The vendor console is a small local web application that keeps that ledger and
signs keys with the same code as the CLI. It is a single-user tool on the
seller's own PC:

- listens on `127.0.0.1` by default, with no cloud dependency; a vendor who runs
  it in a VM sets `"host": "0.0.0.0"` in `config.json` (or passes `--host`) to
  open it from the host browser on a trusted network;
- Arabic-first with an English toggle, like the store;
- stores customers, installations, licenses, renewals and payments in SQLite;
- never ships to customers and never enters the store image or installer.

## 2. Threat model and hard rules

The private key is the product. The console does not change that model:

- The private key remains a PEM file **outside the repository**. On Linux the
  default is `~/.config/dukkan-vendor/license-private-key.pem`; on Windows it is
  `C:\Dukkan\license-private-key.pem`. Only its path is stored in
  `~/.local/share/dukkan-vendor/config.json`
  (`%LOCALAPPDATA%\DukkanVendor\config.json` on Windows).
- The console never writes the private key to the database, logs, exports or
  the web page. The settings page shows only the derived public key.
- The database, backups and exported `.key` files live under the console home
  (`~/.local/share/dukkan-vendor`, or `%LOCALAPPDATA%\DukkanVendor` on Windows) or
  `~/.local/share/dukkan-vendor/issued` (`C:\Dukkan\issued` on Windows),
  never inside the repository.
- `vendor/` is ignored by Docker and is not referenced by the store Dockerfile,
  the compose files or the installer. A contract test fails if that changes.
- The web UI is local only. It still uses a password hash (Argon2id), a signed
  session cookie and a CSRF token on every POST, so another local process or a
  browser tab cannot silently issue keys.

## 3. Layout

```
packages/licensing-signer/     shared Ed25519 helpers (no private key inside)
scripts/dukkan-license.py        vendor CLI, now calls licensing_signer
vendor/console/
  src/dukkan_vendor/
    cli.py                     init, serve, backup, public-key
    config.py                  paths, password hash, session secret
    db.py / models.py          SQLite ledger (customers, installations, licenses, payments, events)
    ledger.py                  serials, renewals, supersede chain, dashboard counts
    web.py                     FastAPI routes, auth, CSRF, issue/reveal/download
    i18n/{ar,en}.json          Arabic-first strings, identical key sets
    templates/                 server-rendered pages
```

## 4. First run

On the vendor machine (Linux), with the private key already created by
`scripts/dukkan-license.py generate-keypair`:

```bash
cd <repo>/dukkan-spec-v5-3-final/dukkan-spec
uv sync
uv run dukkan-vendor init --private-key ~/.config/dukkan-vendor/license-private-key.pem
uv run dukkan-vendor serve
```

Open `http://127.0.0.1:8090`. `init` asks for a password of at least eight
characters and writes `~/.local/share/dukkan-vendor/config.json`, `ledger.db` and
`backups/`, with the directory at `0700` and the files at `0600`. Set `"host"`
and `"port"` in `config.json` (or pass `--host` / `--port`) to change the bind
address; keep the default loopback unless the machine is on a trusted network.
Use `--home` for a different folder, `--export-dir` for exported keys, and
`--force` only when deliberately replacing the password or paths.
`DUKKAN_VENDOR_HOME`, `DUKKAN_VENDOR_PRIVATE_KEY` (or `DUKKAN_VENDOR_KEY`) and
`DUKKAN_VENDOR_EXPORT_DIR` override the defaults.

For a permanent install, run the service installer as root. It creates the
`dukkan-vendor` system account, copies the console to `/opt/dukkan-vendor`, puts
the ledger in `/var/lib/dukkan-vendor`, copies the key to
`/etc/dukkan-vendor/license-private-key.pem` (`0600`) and enables the service at
boot:

```bash
sudo vendor/console/deploy/install-service.sh \
  --private-key ~/.config/dukkan-vendor/license-private-key.pem
```

The first run asks for the console password. The unit binds to
`127.0.0.1:8090`, runs as `dukkan-vendor`, and restarts on failure. Check it with
`systemctl status dukkan-vendor` and `journalctl -u dukkan-vendor -f`.

For development without root, the user unit is still available:

```bash
mkdir -p ~/.config/systemd/user
cp vendor/console/deploy/dukkan-vendor.service.example ~/.config/systemd/user/dukkan-vendor.service
systemctl --user daemon-reload
systemctl --user enable --now dukkan-vendor.service
loginctl enable-linger "$USER"
```

Adjust `WorkingDirectory` in the user unit if the repository is elsewhere.

Windows development is still supported: `py -m dukkan_vendor init --private-key
C:\Dukkan\license-private-key.pem`, then `py -m dukkan_vendor serve`; the
defaults stay under `%LOCALAPPDATA%\DukkanVendor` and `C:\Dukkan`.

`uv run dukkan-vendor public-key` prints the public key derived from the private
key. It must equal `PUBLIC_KEY_HEX` in
`apps/dukkan_guard/dukkan_guard/licensing.py`; the settings page shows the same
check and a red warning when a rotated pair does not match the shipped store.

## 5. Daily workflow

1. **Customer** — create the customer once (Arabic name, English name, phone,
   email, tax ID, address, notes).
2. **Installation** — add each store PC with its installation ID (from
   `/dukkan-license`), a label and the site URL. The ID is unique in the ledger.
3. **Issue / renew** — open the installation, choose the edition
   (Basic/Pro/Enterprise), the end date, grace days and limits. A renewal
   extends an active term by one year; an expired or trial installation starts
   one year from today. Tick **Perpetual license (no end date)** for a lifetime
   sale; the date is ignored and the key never expires. The console signs the
   payload and redirects to the license page.
4. **Deliver** — the license page shows a masked key. **Show key** reveals it
   for the session and enables **Download .key**. Send only that file to the
   customer, who pastes it into `/dukkan-license`.
5. **Reissue** — if the customer loses the key, reissue the same terms as a new
   serial; the previous row stays in history and is marked superseded.
6. **Payments** — record EGP amounts (integer piastres internally), method
   (InstaPay, Vodafone Cash, Fawry, bank, cash), reference, date and optional
   license.
7. **Back up** — `uv run dukkan-vendor backup` or the Settings button copies the
   SQLite database to `backups/ledger-YYYYMMDD-HHMMSS.db`. Keep a copy offline
   with the private key's own backup.

## 6. License IDs

Serials are `DUKKAN-EG-YYYY-NNNN`, where `YYYY` is the issue year and `NNNN` is
the next free number for that prefix and year. The ID is stored in the signed
payload, so a mistake cannot be corrected by editing the row; issue a new key.
A prefix can be changed in Settings for a different reseller series.

## 7. Tests and checks

```bash
uv run pytest tests/vendor tests/config/test_vendor_console_contract.py -q
uv run ruff check packages/licensing-signer vendor/console scripts tests/vendor
uv run mypy
```

Covered: signer round-trip and tamper refusal; CLI/console key parity;
serial allocation; renewal extension and supersede chain; reissue; amounts;
dashboard counts; login, CSRF, issue, reveal, download and verify; i18n key
parity; public-key agreement with `dukkan_guard`; and static guarantees that the
console is absent from the store image, compose files and installer.

## 8. Deliberate limits (v1)

- Single local user and password; no roles, no remote login.
- No remote status check or revocation. The site is offline by design; a
  revoked customer is handled commercially, not by a network call.
- No invoice PDFs, VAT accounting or multi-currency. The ledger is a record of
  payments, not an accounting system.
- No executable signing, auto-update or cloud sync.
- On Linux the console runs as a systemd system service under the
  `dukkan-vendor` account (section 4); the user unit remains for development. On
  Windows it is not installed as a service. Keep the SQLite ledger backed up.

## 9. Change log

- 2026-12-04 (VEN-01, DEC-114): first version. Shared `licensing-signer`
  package, CLI refactor, local FastAPI console with customers, installations,
  licenses, renewals, payments, settings, backups, Arabic/English UI and
  contract tests.
