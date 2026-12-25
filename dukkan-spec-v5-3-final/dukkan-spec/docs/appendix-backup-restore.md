# Appendix: Backup and restore rehearsal (TASK-P0-09)

**Status: partial — same-host restore proven (2026-10-27); the separate-VM proof and the datasets remain owner actions.** Everything below ran on the disposable dev stack (section 1 of `appendix-erpnext-verification.md`) with synthetic data; no production credentials were used (DEC-38).

Environment: site `frontend` on erpnext 16.52.1 / frappe 16.53.0 with pos_next 1.17.0 (pinned tag `v2.0.0`), MariaDB 11.8 inside the compose stack.

## 1. Rehearsed procedure

1. **Backup** the site with files:
   `bench --site frontend backup --with-files`
   Produced the timestamped set `20261027_042229-frontend-{database.sql.gz,files.tar,private-files.tar,site_config_backup.json}` in `sites/frontend/private/backups/`: database `1.2 MB`, public files `10 KiB`, private files `10 KiB`, plus the site-config backup.
2. **Create an empty target site:**
   `bench new-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD"`
3. **Restore** into it:
   `bench --site restore-test --force restore <db.sql.gz> --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --with-public-files <files.tar> --with-private-files <private.tar>`
   *Gotcha:* without the `--db-root-*-password` flags, `restore` prompts and, in a non-interactive shell, ends without restoring. Always pass them explicitly (from the environment; never from the repository).
4. **Verify:** the app list and the row counts matched the source exactly (table below).
5. **Clean up:** `bench drop-site restore-test --db-root-username root --db-root-password "$DB_ROOT_PASSWORD" --no-backup --force` (site archived, removed from `sites`). The archive stays under `sites/../archived/sites/` and keeps the site's `site_config.json`; delete it manually if a full cleanup is required.

## 2. Verification result

| Check | Source `frontend` | Restored `restore-test` |
|---|---|---|
| Apps | frappe 16.53.0, erpnext 16.52.1, pos_next 1.17.0 | same |
| Item | 1 | 1 |
| Customer | 2 | 2 |
| Sales Invoice | 2 | 2 |
| Sales Order | 3 | 3 |
| Custom Field | 33 | 33 |
| UOM | 240 | 240 |
| Company | 1 | 1 |
| Warehouse | 5 | 5 |
| Bin | 1 | 1 |
| Record `ACC-SINV-2026-00002` | present | present |
| POS-mode invoices (`is_pos = 1`) | 2 | 2 |
| POS Next custom fields on those invoices (`posa_*`) | present | present |
| Item `P004-DOZEN` | present | present |

## 3. Findings

- The backup/restore path works on ERPNext 16 with POS Next installed: the restore brings the installed-app list, custom fields (including the vendor `posa_*` fields), stock, invoices and the POS-mode invoices. The dev site has no POS shift or `POS Invoice` records yet, so those are not part of this evidence.
- The database root password is required explicitly for `new-site`, `restore` and `drop-site`; keep it in the environment or the secret manager, never in a script or the repository (`26-secrets-and-rotation.md`).
- A restore is only as good as the backup cadence: the scheduled daily backup, the off-site encrypted copy and the store-VM restore belong to TASK-E-17; this rehearsal validates the manual path and the data integrity.
- **The separate-VM proof required by P0-09 is still open**: it needs the owner's second VM (or a disposable cloud VM). Running it on the same host proves the commands and the data, not the recovery from a lost machine.
- The datasets — item master export, 100 anonymized chats, 50 voice notes — are owner-provided. Real customer data must never be sent to any model (docs/21 section 4); anonymize locally first.

## 4. Gaps for later tasks

- TASK-E-17: scheduled backups, off-site encrypted copy, restore test on the store VM, downtime runbook, retention policy.
- Owner: the separate VM for the P0-09 proof, and the three datasets.

## 5. TASK-E-17 Phase 1 rehearsal (2026-12-21, DEC-177)

Encrypted local backup proven end-to-end on the dev stack (`dukkan`, site `dukkan.local`):

1. `scripts/wsl/backup.sh` (with a throwaway **dev** age recipient for the proof; the production recipient is the owner's public key baked into the WSL rootfs) ran `bench --site dukkan.local backup --with-files`, copied the four bench files out of the backend container, added `versions.txt`/`apps.txt`/`backup-info.json`, tarred and encrypted with age, then atomically renamed to `dukkan-backup-20261221T133127Z.tar.age` (4,056,216 bytes, sha256 `c4a6335621d2ef9e7092d3ce0ff2957e0d29fad273add6b15d01b7dc66b9dae2`) and wrote the manifest last.
2. `scripts/wsl/restore-test.sh <archive> <dev-private-key> restore-test` decrypted the archive, ran `bench new-site restore-test` and `bench restore … --with-public-files … --with-private-files …` inside the backend container, and verified: Item 48 = 48, Customer 7 = 7, Company 1 = 1, Warehouse 9 = 9 (source = restored; SQL counts — an early `frappe.db.count` check returned a bogus constant on both sides and was replaced by SQL counting in Phase 6), versions report OK. The test site was then dropped by the script's cleanup trap; `dukkan.local` still answers `/api/method/ping`.
3. Gotcha found and fixed on dev: the MariaDB root password in `infra/compose/.env` had drifted from the `db_data` volume (site logins were unaffected because the site has its own DB user). Root was reset to match `DB_ROOT_PASSWORD` via a one-off `--skip-grant-tables` container; `bench new-site`/`restore`/`drop-site` then work with the documented `--db-root-*` flags. On a fresh store install the root password comes from the installer's `.env` at first init, so this drift should not exist; the runbook (Phase 6) includes the check.

`s​ite_config_backup.json` (db password + Frappe `encryption_key`) exists only inside the encrypted archive — never in staging leftovers, logs or manifests. If the owner's age private key is lost, these backups cannot be decrypted by design; keep at least two offline copies.

## 6. TASK-E-17 Phase 2 rehearsal (2026-12-21)

- `scripts/wsl/backup-job.sh` ensures the stack (`start.sh`) and delegates to `backup.sh`, propagating its exit code. Live on dev (start stubbed): produced `dukkan-backup-20261221T134446Z.tar.age`, job exit 0.
- Lock conflict: with `/var/lock/dukkan-backup.lock` held, `backup.sh` exits 1 with `ERROR: another backup is already running` and writes nothing.
- Installer (`scripts/install.ps1`) registers the `Dukkan Backup` scheduled task (daily 02:00, `StartWhenAvailable` so a missed run executes at the next opportunity, `IgnoreNew`, 2-hour limit, restart twice after 10 minutes), unregisters it on uninstall, shows its state/last result in `-Action Status`, and `-Action Backup` runs the encrypted job when present (legacy plain path otherwise). `Copy-ComposeIntoDistro` now also copies `backup-lib.sh`, `backup.sh`, `backup-job.sh`, `restore-test.sh`, the standalone `age` binary and `age-recipient` into the distro and creates `/etc/dukkan-backup/config.env` defaults (14 daily / 8 weekly / 12 monthly) without overwriting an existing one — so upgraded stores get backups without a rootfs re-import. `scripts/build-installer.sh` ships those payload files (age binary extracted from the freshly built rootfs) and verifies `backup.sh`/`backup-job.sh`/`restore-test.sh` inside `rootfs.tar`.
- Windows execution of the task itself still needs the owner's Windows machine (pattern used throughout this repo); the Linux-side job, lock and exit-code behaviour are proven on dev.

## 7. TASK-E-17 Phase 3 rehearsal (2026-12-21)

- `scripts/backup-sync.ps1` (payload-shipped, task `Dukkan Backup Sync` daily 03:00): copies archive+manifest pairs from `/srv/dukkan-backups` in the distro to `<ExternalRoot>\Archives` + `\Manifests`, verifies size and SHA-256 against the manifest (mismatch = copied file deleted, status `checksum_mismatch`, exit 4; missing disk exit 2; missing distro exit 3; no manifests exit 5), then GFS-retains 14 daily / 8 weekly / 12 monthly over verified archives only, never deleting the newest. Per-archive `<id>.windows.json` status is written on Windows and copied back to `/srv/dukkan-backups/status/` for the Phase 5 Backup Center. External root resolution: `-ExternalRoot` > `backup-sync.json` (`backup-sync.ps1` folder, then `C:\Dukkan\`) > `C:\Dukkan\external-backups`; the installer seeds `C:\Dukkan\backup-sync.json` pointing at `C:\Dukkan\external-backups` for the owner to retarget at the real external drive.
- Linux-side acceptance simulation (PowerShell itself needs the owner's Windows machine): both dev archives were copied to an "external" folder, SHA-256-verified against their manifests (2/2 verified; a flipped byte in a scratch copy is detected), and `dukkan-backup-20261221T134446Z.tar.age` was **restored from the external folder** to isolated `restore-test` (counts match, site dropped, `dukkan.local` healthy).

## 8. TASK-E-17 Phase 4 rehearsal (2026-12-21, DEC-178)

Cloud sync is **per installation, on the store admin's own Google account** — there is no vendor account and no shared credential. `scripts/wsl/cloud-sync.sh` is disabled by default (`DUKKAN_CLOUD_ENABLED=0` seeded in `/etc/dukkan-backup/config.env`); unconfigured stores write `cloud.cloud.json` with `cloud_status: not_configured` and exit 0. When the admin enables it after running `rclone config` themselves (dedicated backup Google account recommended, 2-step verification on, token only in that store's `/root/.config/rclone/rclone.conf` 0600), the script checks quota with `rclone about` (insufficient free space = stop, delete nothing), uploads archive then manifest with `rclone copy` (never sync/move), verifies the remote size, writes `<id>.cloud.json`, and applies 7 daily / 4 weekly / 3 monthly GFS retention without ever deleting the newest verified cloud copy. The installer registers `Dukkan Cloud Sync` daily at 02:30 and ships `rclone` (rootfs apt + standalone payload binary for older distros).

Dev proof (mechanics; a local rclone remote stood in for Drive because the real OAuth is each admin's own action): disabled path exits 0 with `not_configured`; enabled path uploaded both dev archives (`20261221T133127Z`, `20261221T134446Z`) and recorded `verified` status for each; the newest archive was then downloaded from the remote, SHA-256-matched to its manifest, decrypted and restored to isolated `restore-test` (counts match, site dropped). Each real store repeats this drill with its own account at enablement time; quota reporting uses whatever `rclone about` returns for that account (unknown quota is reported as such, never invented).

## 9. TASK-E-17 Phase 5 rehearsal (2026-12-21)

Backup Center shipped in the governed split: DocTypes + import/health logic in `dukkan_guard` (`backup_center.py`), page in `dukkan_desk`. `backup.sh` imports the new manifest (and any pending `*.windows.json`) and `cloud-sync.sh` imports each `<id>.cloud.json`, both best-effort via `bench execute … import_*_file` — the JSON files on disk remain the source of truth if ERPNext is down. `check_health` (hourly scheduler) creates deduplicated `Dukkan Backup Alert` records (missing backup past RPO, failed local/cloud/windows stages, overdue restore test) and emails `Dukkan Backup Settings.notify_recipients` when set. The page (`/desk/dukkan-backup-center`, System Manager only) shows stage-specific counts (local-ok / cloud-verified / windows-verified separately), last success, last restore test and recent failures; all strings have Arabic config translations (drafts, native review owed).

Live on dev: files copied into the backend container, `bench migrate` created the four DocTypes, both dev manifests and cloud statuses imported (re-import returns the same record — idempotent), a restore-test record for the Phase 1 proof imported, and `GET dukkan_guard.backup_center.get_backup_center_data` as Administrator returned counts `{runs: 2, local_ok: 2, cloud_verified: 2, windows_verified: 0}` with both runs listed. Running `check_health` three times produced exactly **one** alert (the pre-restore-test overdue alert) — dedupe keyed by kind/backup/week works.

## 10. TASK-E-17 Phase 6 full DR rehearsal (2026-12-21)

Rehearsal from an **external-folder copy only**, in brand-new containers (fresh MariaDB 11.8, Redis, and a backend container from `dukkan:latest` with an empty sites layer — none of the original stack's state):

1. SHA-256 of the external copy matched its manifest; age-decrypt + extract on the operator host (<1 s).
2. Fresh site: `bench new-site restore-test` against the fresh MariaDB — **42 s**.
3. `bench restore … --with-public-files … --with-private-files …` — **51 s**.
4. SQL verification against the restored database: Item 48, Customer 7, Company 1, Warehouse 9, Sales Invoice 20 — identical to the source site counts; 6 POS Next `posa_*` custom fields present; `bench version` reported frappe 16.53.0 / erpnext 16.52.1 / pos_next 1.17.0 (fe17b80) and the three custom apps.
5. Total measured: **~105 s** for site creation + restore + verification (dev-sized database, 4 MB archive). A production-sized restore plus container/image provisioning is what the 4–8 h RTO target covers; the data path itself is minutes.

The rehearsal also caught and fixed a verification bug in `restore-test.sh`: its first count method (`frappe.db.count` kwargs) silently returned `1` for every DocType on both source and target, so early PASSes proved restore completion but not row equality. Counting is now SQL-based (`tab<DocType>` via the site's own DB user) and re-proven: Item 48, Customer 7, Company 1, Warehouse 9 on both sides. All rehearsal containers/network were torn down; `dukkan.local` stayed healthy throughout.
