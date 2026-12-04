Diva Store — Windows 11 installer
=================================

This file installs Diva Store on a Windows 11 Pro computer. It does not need
internet access: the Linux environment, Docker Engine, ERPNext and every
container image are inside the installer.

What it does
------------
1. Enables the Windows features WSL2 needs (a restart may be required).
2. Imports a Debian WSL2 distro named `diva-store`.
3. Loads the offline container images.
4. Creates the ERPNext site `diva.local`.
5. Starts the store at http://localhost:8080.
6. Opens the setup wizard, where you enter the company name, abbreviation,
   logo and address. The store then applies its configuration in the
   background.

Requirements
------------
- Windows 11 Pro, 64-bit.
- 8 GB RAM (16 GB recommended), 40 GB free disk.
- Virtualization enabled in the BIOS/UEFI.
- Administrator rights.

First run
---------
Run `DivaStore-Setup-<version>.exe` and accept the prompt, then approve the
Windows Administrator (UAC) prompt. The installer unpacks to `%TEMP%` first and
copies the payload to `C:\DivaStore`, so keep at least 20 GB free. Keep the
window open until it prints the Administrator password. The password is also
saved in:

    C:\DivaStore\ADMIN_PASSWORD.txt

Open http://localhost:8080/login?redirect-to=/diva-setup and sign in as
`Administrator`. The wizard is available only while setup is incomplete.
The `.env` file and `ADMIN_PASSWORD.txt` are readable only by the installing
Windows user and administrators.

Trial and activation
--------------------
The store starts with a 30-day trial with every Diva feature enabled. After it
ends, a 14-day grace period still allows full use and shows a reminder banner.
After that, the Diva features (POS, Diva dashboards, statements and labels)
become read-only until you activate an annual or perpetual license key. ERPNext
itself keeps working, and the activation page stays reachable.

1. Open http://localhost:8080/diva-license as `Administrator` and copy the
   installation ID shown on the page.
2. Send that ID to Diva support and pay the annual subscription.
3. You receive a key file or key text. Paste it into the same page and choose
   Activate. The page then shows the customer name, edition, limits and end
   date.

Activation needs no internet. Renewal uses the same page with the new key Diva
sends before the end date. A perpetual key has no end date and needs no renewal.

Everyday commands
-----------------
Run these in an elevated PowerShell from `C:\DivaStore\payload`:

    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Start
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Stop
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Status
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Backup
    powershell -ExecutionPolicy Bypass -File install.ps1 -Action Uninstall

Backups are written to `C:\DivaStore\backups\<timestamp>`.
`-Action Uninstall` deletes the site and its database; it asks for confirmation.

After a Windows restart
-----------------------
The installer registers the **Diva Store** task in Task Scheduler. At logon it
starts the `diva-store` WSL distro, whose own `diva-store.service` starts the
Docker Compose stack. The task restarts if it fails and does not stop when the
laptop switches to battery. Check it with:

    Get-ScheduledTask -TaskName "Diva Store"
    wsl -d diva-store -u root -- systemctl status diva-store.service

If the store does not come back, run `-Action Start`.

WSL2 clock drift
----------------
WSL2 can lose time after sleep. If timestamps look wrong, run:

    wsl -d diva-store -u root -- date -s "<current date and time>"

Troubleshooting
---------------
Installer log: `%TEMP%\diva-install.log`

Container logs:

    wsl -d diva-store -u root -- docker compose -f /opt/diva/store.prod.yml logs --tail 200

Create-site log (first run):

    wsl -d diva-store -u root -- docker compose -f /opt/diva/store.prod.yml logs create-site

Do not edit files inside the containers. Configuration is applied from
`/opt/diva/store.prod.yml` and the Diva config scripts in the backend image.
