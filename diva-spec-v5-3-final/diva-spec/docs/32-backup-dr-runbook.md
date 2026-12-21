# Dukkan Backup & Disaster Recovery Runbook (TASK-E-17, DEC-177/178)

Targets (not guarantees): **RPO 24 hours** (lose at most one day), **RTO 4–8 hours** (counter back same day). A backup is only as good as its last restore test — `Diva Backup Restore Test` records are the evidence, and the Backup Center alerts when one is overdue (>30 days by default).

## 1. What exists where

| Stage | Tool | Location | Schedule |
|---|---|---|---|
| Encrypted backup | `/opt/diva/backup.sh` (bench backup → tar → age) | distro `/srv/diva-backups/daily`, manifests in `/srv/diva-backups/manifests` | Windows task `Dukkan Backup`, daily 02:00 (`StartWhenAvailable`) |
| External copy | `backup-sync.ps1` (SHA-256 verified) | owner-configured external disk (`C:\Dukkan\backup-sync.json`) | Windows task `Dukkan Backup Sync`, daily 03:00 |
| Cloud copy (opt-in per store) | `/opt/diva/cloud-sync.sh` (rclone) | that store admin's own Google Drive `DivaStore-Backups/` | Windows task `Dukkan Cloud Sync`, daily 02:30 |

Retention (GFS union, each archive kept once): local 14 daily / 8 weekly / 12 monthly; external 14/8/12; cloud 7/4/3. The newest verified archive is never deleted. Configuration: `/etc/diva-backup/config.env` (0600, root).

## 2. Scenarios and first actions

1. **ERPNext app failure:** check `/desk/diva-backup-center` and `docker compose -f /opt/diva/store.prod.yml ps/logs backend`. Restore only if the site/DB is actually damaged (see §3).
2. **MariaDB corruption:** stop writers (`docker compose stop backend scheduler queue-long queue-short frontend websocket`), restore the newest verified archive (§3), verify, restart.
3. **Accidental data deletion:** restore the newest archive **before** the deletion into the isolated test site, export/reconcile the needed records — never overwrite production blindly.
4. **Debian VM / WSL disk loss:** rebuild on another Windows machine: install Dukkan from the installer, then restore (§3) from the external disk or Google Drive copy. You need: the encrypted archive + manifest, the age **private** key, and the installer/DB root password from the store's `C:\Dukkan\.env` custody.
5. **Windows host failure:** same as 4 — the external disk and cloud copies are independent of the host.
6. **External disk failure:** local (`/srv/diva-backups`) and cloud copies remain; replace the disk and let the next sync repopulate it (sync copies missing archives, it does not need the disk's history).
7. **Ransomware / suspected compromise:** disconnect the store from the network, do **not** restore over anything yet. Recover from the newest archive that predates the incident, on a clean machine; rotate `ADMIN_PASSWORD`, DB passwords and the age keypair afterwards (old archives keep the old age key — keep a copy of the retired private key offline).
8. **Google account unavailable:** local + external copies are unaffected. Re-run `rclone config` with a replacement account when ready; re-enable with `DIVA_CLOUD_ENABLED=1`.
9. **Lost age private key:** backups encrypted to that key **cannot be decrypted** — this is by design. Prevention: the private key exists in at least two offline copies held by the owner (password manager + USB/paper), never on the store box. Test decryption quarterly (Part 11 of the original plan: decrypt one archive on a separate machine).
10. **Failed/incomplete backup:** the Backup Center alert + `Diva Backup Alert` record shows kind/stage. Check `/var/log/diva-backup/backup.log` in the distro (`wsl -d dukkan -u root -- tail -100 /var/log/diva-backup/backup.log`). Partial staging under `/srv/diva-backups/work` is cleaned by trap; a `.tmp` archive is never promoted.

## 3. Restore procedure (isolated first, always)

Bench is 5.31.0 **inside the backend container** (`/home/frappe/frappe-bench`); site is `diva.local`. All commands below run against the compose stack in `/opt/diva` (or the dev repo's `infra/compose`).

```bash
# 0. Get the archive + manifest (external disk folder, or Google Drive via
#    rclone: rclone copy gdrive:DivaStore-Backups/Archives/<file> ./)
# 1. Verify + decrypt ON A TRUSTED MACHINE (age private key stays offline):
sha256sum diva-backup-<id>.tar.age        # must equal manifest sha256
age -d -i age-private.key diva-backup-<id>.tar.age | tar -x -C ./restored/
#    ./restored contains: <ts>-diva_local-{database.sql.gz,files.tar,
#    private-files.tar,site_config_backup.json}, backup-info.json,
#    versions.txt, apps.txt
# 2. Isolated proof restore (never production first):
/opt/diva/restore-test.sh diva-backup-<id>.tar.age <age-private.key-file> restore-test
#    — or manually inside the backend container:
bench new-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD"
bench --site restore-test --force restore <db.sql.gz> \
  --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" \
  --with-public-files <files.tar> --with-private-files <private-files.tar>
#    Verify: bench --site restore-test version; row counts vs source
#    (Item/Customer/Company/Warehouse); POS Next posa_* fields present.
#    Record a Diva Backup Restore Test. Drop the site afterwards:
bench drop-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --no-backup --force
```

Gotchas (all hit during rehearsals, see `appendix-backup-restore.md`):
- Always pass `--db-root-username/--db-root-password` explicitly; without them `new-site`/`restore` prompt and silently do nothing in a non-interactive shell.
- The DB root password must match the **volume's** initialized password (the one in the store `.env` from install time). If it drifted, root login fails while the site still works (site has its own DB user) — reset root via a one-off `--skip-grant-tables` container as done on dev (2026-12-21).
- `site_config_backup.json` inside the archive carries `db_password` and the Frappe `encryption_key`; `bench restore` uses it to rebuild the site config. Treat the decrypted folder like a secret: restore, verify, delete.

## 4. Production restore (owner approval required)

Only after the isolated restore passes and the owner approves:

```powershell
# Windows, using the decrypted folder from §3 step 1:
powershell -File C:\Dukkan\payload\install.ps1 -Action Restore -BackupFile <decrypted-folder>
```

This stops the app services, restores into `diva.local` via `/opt/diva/restore.sh`, and restarts the stack. Afterwards: confirm `/api/method/ping`, POS opens, create a test sale, and record the incident + timings in this runbook's log (§7).

## 5. Enabling Google Drive (per store admin, ~10 minutes)

1. Use a Google account the store controls (dedicated backup account recommended), 2-step verification on. The vendor never sees these credentials.
2. In the distro: `wsl -d dukkan -u root` then `rclone config` → new remote `gdrive` → Google Drive → browser sign-in (token stays in `/root/.config/rclone/rclone.conf`).
3. In `/etc/diva-backup/config.env` set `DIVA_CLOUD_ENABLED=1`, then run `/opt/diva/cloud-sync.sh` once manually and confirm `verified` in `/srv/diva-backups/status/<id>.cloud.json` and the Backup Center.
4. Free-quota reality: check the account's actual quota in Drive settings; the sync stops cleanly (status `insufficient_quota`, nothing deleted) rather than forcing space.

## 6. Key custody

- **age public recipient** (`age1dj4j…`): ships in the image at `/etc/diva-backup/age-recipient`. Safe to share.
- **age private key**: owner-held, ≥2 offline copies, never on the store box, in the repo, or in ERPNext. Losing it = unrestorable backups.
- **rclone OAuth token**: only in the store's `/root/.config/rclone/rclone.conf` (0600). Rotate by re-running `rclone config` and revoking the old grant at myaccount.google.com/permissions.
- Rotation (suspected exposure): new age keypair → update `/etc/diva-backup/age-recipient` (installer payload) → new backups use the new key; keep the retired private key offline for old archives.

## 7. Rehearsal log

| Date | Target | Source copy | Result | Duration |
|---|---|---|---|---|
| 2026-12-21 | same-host isolated site | local encrypted archive (Phase 1) | pass, counts match | — |
| 2026-12-21 | same-host isolated site | external-folder copy (Phase 3) | pass | — |
| 2026-12-21 | same-host isolated site | cloud-remote download (Phase 4 sim) | pass | — |
| 2026-12-21 | fresh containers, no original stack state | external-folder copy | pass — counts identical (48/7/1/9/20), posa_* fields present | ~105 s site+restore+verify (dev-sized) |

Monthly: full restore to an isolated site from the newest archive. Quarterly: encryption-key recovery drill + this runbook review. Record every drill as a `Diva Backup Restore Test`.
