# Dukkan Backup & Disaster Recovery Runbook (TASK-E-17, DEC-177/178)

Targets (not guarantees): **RPO 24 hours** (lose at most one day), **RTO 4–8 hours** (counter back same day). A backup is only as good as its last restore test — `Dukkan Backup Restore Test` records are the evidence, and the Backup Center alerts when one is overdue (>30 days by default).

## 1. What exists where

| Stage | Tool | Location | Schedule |
|---|---|---|---|
All schedules run in **Africa/Cairo** (the installers set the Linux/WSL host timezone; containers pin `TZ=Africa/Cairo`; the Windows installer warns if Windows is not Egypt Standard Time). Stored instants remain UTC and the Backup Center displays Cairo time.

| Encrypted backup | `/opt/dukkan/backup.sh` (bench backup → tar → age) | distro `/srv/dukkan-backups/daily`, manifests in `/srv/dukkan-backups/manifests` | Windows task `Dukkan Backup`, daily 02:00 (`StartWhenAvailable`) |
| External copy | `backup-sync.ps1` (SHA-256 verified) | owner-configured external disk (`C:\Dukkan\backup-sync.json`) | Windows task `Dukkan Backup Sync`, daily 03:00 |
| Cloud copy (opt-in per store) | `/opt/dukkan/cloud-sync.sh` (rclone) | that store admin's own Google Drive `DukkanStore-Backups/` | Windows task `Dukkan Cloud Sync`, daily 02:30 |

Retention (GFS union, each archive kept once): local 14 daily / 8 weekly / 12 monthly; external 14/8/12; cloud 7/4/3. The newest verified archive is never deleted. Configuration: `/etc/dukkan-backup/config.env` (0600, root).

**Same-disk warning:** the fallback external folder (`C:\Dukkan\external-backups`) lives on the Windows system drive, so losing that disk loses the local and external copies together (cloud copies remain if enabled). Before relying on external backups for disaster recovery, set a real external/USB drive in `C:\Dukkan\backup-sync.json` (`{"ExternalRoot": "D:\\DukkanBackups"}`); `backup-sync.ps1` warns when the configured root is on the system drive.

## 2. Scenarios and first actions

1. **ERPNext app failure:** check `/desk/dukkan-backup-center` and `docker compose -f /opt/dukkan/store.prod.yml ps/logs backend`. Restore only if the site/DB is actually damaged (see §3).
2. **MariaDB corruption:** stop writers (`docker compose stop backend scheduler queue-long queue-short frontend websocket`), restore the newest verified archive (§3), verify, restart.
3. **Accidental data deletion:** restore the newest archive **before** the deletion into the isolated test site, export/reconcile the needed records — never overwrite production blindly.
4. **Debian VM / WSL disk loss:** rebuild on another Windows machine: install Dukkan from the installer, then restore (§3) from the external disk or Google Drive copy. You need: the encrypted archive + manifest, the age **private** key, and the installer/DB root password from the store's `C:\Dukkan\.env` custody.
5. **Windows host failure:** same as 4 — the external disk and cloud copies are independent of the host.
6. **External disk failure:** local (`/srv/dukkan-backups`) and cloud copies remain; replace the disk and let the next sync repopulate it (sync copies missing archives, it does not need the disk's history).
7. **Ransomware / suspected compromise:** disconnect the store from the network, do **not** restore over anything yet. Recover from the newest archive that predates the incident, on a clean machine; rotate `ADMIN_PASSWORD`, DB passwords and the age keypair afterwards (old archives keep the old age key — keep a copy of the retired private key offline).
8. **Google account unavailable:** local + external copies are unaffected. Re-run `rclone config` with a replacement account when ready; re-enable with `DUKKAN_CLOUD_ENABLED=1`.
9. **Lost age private key:** backups encrypted to that key **cannot be decrypted** — this is by design. Prevention: the private key exists in at least two offline copies held by the owner (password manager + USB/paper), never on the store box. Test decryption quarterly (Part 11 of the original plan: decrypt one archive on a separate machine).
10. **Failed/incomplete backup:** the Backup Center alert + `Dukkan Backup Alert` record shows kind/stage. Check `/var/log/dukkan-backup/backup.log` in the distro (`wsl -d dukkan -u root -- tail -100 /var/log/dukkan-backup/backup.log`). Partial staging under `/srv/dukkan-backups/work` is cleaned by trap; a `.tmp` archive is never promoted.

## 3. Restore procedure (isolated first, always)

Bench is 5.31.0 **inside the backend container** (`/home/frappe/frappe-bench`); site is `dukkan.local`. All commands below run against the compose stack in `/opt/dukkan` (or the dev repo's `infra/compose`).

```bash
# 0. Get the archive + manifest (external disk folder, or Google Drive via
#    rclone: rclone copy gdrive:DukkanStore-Backups/Archives/<file> ./)
# 1. Verify + decrypt ON A TRUSTED MACHINE (age private key stays offline):
sha256sum dukkan-backup-<id>.tar.age        # must equal manifest sha256
age -d -i age-private.key dukkan-backup-<id>.tar.age | tar -x -C ./restored/
#    ./restored contains: <ts>-dukkan_local-{database.sql.gz,files.tar,
#    private-files.tar,site_config_backup.json}, backup-info.json,
#    versions.txt, apps.txt
# 2. Isolated proof restore (never production first):
/opt/dukkan/restore-test.sh dukkan-backup-<id>.tar.age <age-private.key-file> restore-test
#    — or manually inside the backend container:
bench new-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD"
bench --site restore-test --force restore <db.sql.gz> \
  --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" \
  --with-public-files <files.tar> --with-private-files <private-files.tar>
#    Verify: bench --site restore-test version; row counts vs source
#    (Item/Customer/Company/Warehouse); POS Next posa_* fields present.
#    Record a Dukkan Backup Restore Test. Drop the site afterwards:
bench drop-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --no-backup --force
```

Gotchas (all hit during rehearsals, see `appendix-backup-restore.md`):
- `restore-test.sh` only accepts a fresh lowercase target name and refuses `dukkan.local`, the source site or a site that already exists; it drops only a site it created itself (`CREATED=1` set after `bench new-site` succeeds), so a typo can never drop production. Pick a new target name if a previous run was interrupted and left `restore-test` behind.
- Always pass `--db-root-username/--db-root-password` explicitly; without them `new-site`/`restore` prompt and silently do nothing in a non-interactive shell.
- The DB root password must match the **volume's** initialized password (the one in the store `.env` from install time). If it drifted, root login fails while the site still works (site has its own DB user) — reset root via a one-off `--skip-grant-tables` container as done on dev (2026-12-21).
- `site_config_backup.json` inside the archive carries `db_password` and the Frappe `encryption_key`; `bench restore` uses it to rebuild the site config. Treat the decrypted folder like a secret: restore, verify, delete.

## 4. Production restore (owner approval required)

Only after the isolated restore passes and the owner approves:

```powershell
# Windows, using the decrypted folder from §3 step 1:
powershell -File C:\Dukkan\payload\install.ps1 -Action Restore -BackupFile <decrypted-folder>
```

This stops the app services, restores into `dukkan.local` via `/opt/dukkan/restore.sh`, and restarts the stack. Afterwards: confirm `/api/method/ping`, POS opens, create a test sale, and record the incident + timings in this runbook's log (§7).

## 4b. Daily schedule on every platform (DEC-184)

| Platform | Local backup | Cloud sync | Owner |
|---|---|---|---|
| Windows store | `Dukkan Backup` task 02:00 | `Dukkan Cloud Sync` task 02:30 | Windows Task Scheduler → `wsl.exe` into the distro |
| Native Linux store | `dukkan-backup.timer` 02:00 (`Persistent=true`) | `dukkan-cloud-sync.timer` 02:30 | systemd (installed by `scripts/wsl/install-linux-backup.sh`, run with sudo) |
| Dev host | `dukkan-backup.timer` (user unit) 02:00 | `dukkan-cloud-sync.timer` (user unit) 02:30 | `scripts/wsl/install-dev-backup-timers.sh` (no sudo, repo-relative paths) |

`Persistent=true` runs a missed backup at next boot/login — the Linux equivalent of Windows `StartWhenAvailable`. Check with `systemctl status dukkan-backup.timer` (system) or `systemctl --user status dukkan-backup.timer` (dev).

**Restore from the UI (preferred, DEC-184):** open **Backup Center** → **Restore** panel:
- **Restore test:** pick a backup → Run restore test. The host agent decrypts with the host age key file (`/etc/dukkan-backup/age-private.key` on a store; dev: `local-backups/age-private.key`) into a fresh isolated site, verifies counts, drops it, and records a `Dukkan Backup Restore Test`. The key itself never enters the browser, Frappe, or a log.
- **Restore production:** type `dukkan.local` to unlock, then confirm. The agent first takes a safety backup of the live site, then stops the app services, restores, restarts, and verifies. There is no undo — use the restore test first.

## 5. Enabling Google Drive (per store admin, ~10 minutes)

**From the app (DEC-181, preferred):** open **Backup Center** (`/desk/dukkan-backup-center`) as System Manager and use the **Google Drive cloud backup** panel: Connect Google Drive → sign in with the store's Google account in the browser (copy the sign-in link if needed; paste the redirect code back) **or** paste a Google OAuth token JSON (`access_token` + `refresh_token`) in the token box and click Connect with token → enable cloud sync, choose the discovered Drive folder (or root) and retention → Save → Test connection → Run cloud sync now. The host Backup Agent executes allowlisted actions only; the token stays in `/root/.config/rclone/rclone.conf` on the store host and never enters Frappe.

Manual equivalent (recovery / headless):

1. Use a Google account the store controls (dedicated backup account recommended), 2-step verification on. The vendor never sees these credentials. Recommended: create your **own Google OAuth client** (Google Cloud Console → APIs & Services → Credentials → OAuth client ID, Desktop app) and publish the consent screen to **In production** — the shared rclone client can hit quota/rate limits, and a client left in *Testing* mode can see its refresh token expire after ~7 days, silently stopping sync. Put the values only in the host config (`DUKKAN_GOOGLE_CLIENT_ID` / `DUKKAN_GOOGLE_CLIENT_SECRET` in `/etc/dukkan-backup/config.env`); the agent passes them to rclone and never returns them. Request the `drive.file` scope so rclone can only see files it creates.
2. In the distro: `wsl -d dukkan -u root` then `rclone config` → new remote `gdrive` → Google Drive → browser sign-in (token stays in `/root/.config/rclone/rclone.conf`).
3. In `/etc/dukkan-backup/config.env` set `DUKKAN_CLOUD_ENABLED=1`, then run `/opt/dukkan/cloud-sync.sh` once manually and confirm `verified` in `/srv/dukkan-backups/status/<id>.cloud.json` and the Backup Center.
4. Free-quota reality: check the account's actual quota in Drive settings; the sync stops cleanly (status `insufficient_quota`, nothing deleted) rather than forcing space.

## 6. Key custody

- **age public recipient** (`age1dj4j…`): ships in the image at `/etc/dukkan-backup/age-recipient`. Safe to share.
- **age private key**: owner-held, ≥2 offline copies, never on the store box, in the repo, or in ERPNext. Losing it = unrestorable backups.
- **rclone OAuth token**: only in the store's `/root/.config/rclone/rclone.conf` (0600). Rotate by re-running `rclone config` and revoking the old grant at myaccount.google.com/permissions.
- Rotation (suspected exposure): new age keypair → update `/etc/dukkan-backup/age-recipient` (installer payload) → new backups use the new key; keep the retired private key offline for old archives.

## 7. Rehearsal log

| Date | Target | Source copy | Result | Duration |
|---|---|---|---|---|
| 2026-12-21 | same-host isolated site | local encrypted archive (Phase 1) | pass, counts match | — |
| 2026-12-21 | same-host isolated site | external-folder copy (Phase 3) | pass | — |
| 2026-12-21 | same-host isolated site | cloud-remote download (Phase 4 sim) | pass | — |
| 2026-12-21 | fresh containers, no original stack state | external-folder copy | pass — counts identical (48/7/1/9/20), posa_* fields present | ~105 s site+restore+verify (dev-sized) |

Monthly: full restore to an isolated site from the newest archive. Quarterly: encryption-key recovery drill + this runbook review. Record every drill as a `Dukkan Backup Restore Test`.

## 8. Review hardening notes (2026-12-21, critical self-review)

- `restore-test.sh` target safety as above; backup and status files are written atomically and statuses are published before Backup Center import (including failure statuses), so a stale or missing file is never imported.
- `cloud-sync.sh` takes a non-blocking `flock`, accepts only a positive integer free-quota figure, requires SHA-256 with MD5 fallback for both existing and newly uploaded objects (size alone is never accepted), validates manifest/archive IDs, and only deletes valid remote archive names when the GFS keep-list is non-empty. `backup-sync.ps1` writes UTF-8 without BOM, copies failure statuses (`checksum_mismatch`, `sync_error`, `disk_unavailable`, `distro_unavailable`, `no_backups`) back to `/srv/dukkan-backups/status`, validates names before passing them to WSL, quotes paths, and rejects non-drive roots.
- Backup Center only reads staged files from the container `/tmp` with expected manifest/status basenames, tolerates PowerShell BOMs, validates status values, raises deduplicated alerts when no run exists or a global `cloud`/`none` status fails or cloud reports `config_error`, and returns `last_restore_test` as an object for the Desk page.
- Remaining owner gates before merge: cross-vendor review (review-by-glm unavailable at `opencode-go/glm-5.3`), Western-vendor review, Windows run of the PowerShell tasks, real per-store Google Drive OAuth, and native review of the new Arabic drafts in `infra/erpnext-config/config.yaml`.
