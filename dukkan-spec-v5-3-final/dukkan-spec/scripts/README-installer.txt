Dukkan — Windows 10 / Windows 11 installer
=============================================

This file installs Dukkan on a Windows 10 22H2 or Windows 11 64-bit
computer. It does not need internet access: the Linux environment, Docker
Engine, ERPNext and every container image are inside the installer.

What it does
------------
1. Checks the Windows version and virtualization support.
2. Enables the Windows features WSL2 needs (a restart may be required).
3. Imports a Debian WSL2 distro named `dukkan`.
4. Loads the offline container images.
5. Creates the ERPNext site `dukkan.local`.
6. Starts the store at http://localhost:8080.
7. Opens the setup wizard, where you enter the company name, abbreviation,
   logo and address. The store then applies its configuration in the
   background.

Requirements
------------
- Windows 11 (64-bit), or Windows 10 22H2 (build 19045, 64-bit).
- 8 GB RAM (16 GB recommended), 40 GB free disk.
- Virtualization enabled in the BIOS/UEFI.
- Administrator rights.

Windows 10 end-of-support risk
------------------------------
Windows 10 reached the end of support on 14 October 2025 (consumer Extended
Security Updates ended 13 October 2026). Dukkan works on Windows 10 22H2,
but Microsoft no longer supplies security updates for it; the owner accepted
this risk. Keep Windows 10 store PCs off the public internet where possible
and prefer Windows 11 for new installations.

Windows 10 one-time WSL2 setup
------------------------------
Windows 11 can install WSL2 by itself when the installer runs (that step may
also need internet). Windows 10 needs WSL2 (and its kernel) installed once
before the installer can use it.
The installer does not bundle Microsoft's kernel installer. If WSL2 is not
ready, the preflight stops before importing anything and prints the step.

Do this once on Windows 10 22H2, in an elevated PowerShell:

    wsl --update

Or install "Windows Subsystem for Linux" from Microsoft Store. Restart
Windows, then run the Dukkan installer again. Only this one-time step
needs internet access; Dukkan itself runs offline. On Windows 10 without
systemd the installer starts Docker Engine directly inside the distro, so
nothing else is required.

First run
---------
Run `Dukkan-Setup-<version>.exe` and accept the prompt, then approve the
Windows Administrator (UAC) prompt. The installer unpacks to `%TEMP%` first and
copies the payload to `C:\Dukkan`, so keep at least 20 GB free. Keep the
window open until it prints the Administrator password. The password is also
saved in:

    C:\Dukkan\ADMIN_PASSWORD.txt

The browser opens the setup wizard already signed in as `Administrator`
(one-time bootstrap link, valid for a few minutes). If it asks you to sign
in instead, open http://localhost:8080/login?redirect-to=/dukkan-setup and
sign in as `Administrator`. The wizard is available only while setup is
incomplete. The `.env` file and `ADMIN_PASSWORD.txt` are readable only by
the installing Windows user and administrators; keep ADMIN_PASSWORD.txt as
the recovery password.

The wizard asks only for the company name, abbreviation (suggested for you
from the name) and phone. Logo, address, email, website, tax ID and
description are optional under "More details". City and country start as
Cairo / Egypt.

When configuration finishes, a short "First steps" checklist appears on the
same page: activate the license, set the manager PIN, add cashiers, import
items (the import page has a Download template button with an example row),
and open POS. Two Desktop shortcuts are created for you: "Dukkan POS" opens
the counter directly and "Dukkan" opens the dashboard.

Trial and activation
--------------------
The store starts with a 30-day trial with every Dukkan feature enabled. After it
ends, a 14-day grace period still allows full use and shows a reminder banner.
After that, the Dukkan features (POS, Dukkan dashboards, statements and labels)
become read-only until you activate an annual or perpetual license key. ERPNext
itself keeps working, and the activation page stays reachable.

1. Open http://localhost:8080/dukkan-license as `Administrator` and copy the
   installation ID shown on the page.
2. Send that ID to Dukkan support and pay the annual subscription.
3. You receive a key file or key text. Paste it into the same page and choose
   Activate. The page then shows the customer name, edition, limits and end
   date.

Activation needs no internet. Renewal uses the same page with the new key Dukkan
sends before the end date. A perpetual key has no end date and needs no renewal.

Everyday commands
-----------------
Run these in an elevated PowerShell from `C:\Dukkan\payload`:

    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Start
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Stop
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Status
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Backup
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Uninstall

Start, Stop, Backup, Restore and Status make sure Docker Engine is running
inside the WSL2 distro first (`/opt/dukkan/start.sh`).

Backups are written to `C:\Dukkan\backups\<timestamp>`.
`-Action Uninstall` deletes the site and its database; it asks for confirmation.

Moving to a new PC: run `-Action Backup` on the old PC, copy the backup
folder across (USB drive is fine), install Dukkan on the new PC, then
run `-Action Restore -BackupFile <folder>` there.

After a Windows restart
-----------------------
The installer registers the **Dukkan** task in Task Scheduler. At logon it
runs `/opt/dukkan/start.sh` inside the `dukkan` WSL distro. The script uses
`dukkan.service` when systemd is available (Windows 11 / Store WSL) and
starts containerd and dockerd itself on Windows 10 inbox WSL2 where systemd is
not available. The task restarts if it fails and does not stop when the laptop
switches to battery. Check it with:

    Get-ScheduledTask -TaskName "Dukkan"

On Windows 11 or Store WSL:

    wsl -d dukkan -u root -- systemctl status dukkan.service

On Windows 10 without systemd:

    wsl -d dukkan -u root -- /opt/dukkan/start.sh --daemon-only

If the store does not come back, run `-Action Start`.

WSL2 clock drift
----------------
WSL2 can lose time after sleep. If timestamps look wrong, run:

    wsl -d dukkan -u root -- date -s "<current date and time>"

Troubleshooting
---------------
Installer log: `%TEMP%\dukkan-install.log`

Docker Engine log (Windows 10 systemd-free start):

    wsl -d dukkan -u root -- tail -n 100 /var/log/dukkan-dockerd.log

Container logs:

    wsl -d dukkan -u root -- docker compose -f /opt/dukkan/store.prod.yml logs --tail 200

Create-site log (first run):

    wsl -d dukkan -u root -- docker compose -f /opt/dukkan/store.prod.yml logs create-site

If the installer says WSL2 is not ready on Windows 10, run `wsl --update` in an
elevated PowerShell (or install "Windows Subsystem for Linux" from Microsoft
Store), restart Windows, and run the installer again.

Do not edit files inside the containers. Configuration is applied from
`/opt/dukkan/store.prod.yml` and the Dukkan config scripts in the backend image.
