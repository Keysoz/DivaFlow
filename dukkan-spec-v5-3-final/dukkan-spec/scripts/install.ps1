# Dukkan installer for Windows 10 22H2 and Windows 11 (DEC-109, DEC-161).
#
# Docker Engine CE runs inside a dedicated Debian WSL2 distro, not Docker
# Desktop. This script imports that distro, loads the offline images, writes the
# secrets, starts the compose stack and opens the setup wizard. It works with
# systemd (Windows 11 / Store WSL) and without it (Windows 10 inbox WSL2).
#
# Windows 10 22H2 needs WSL2 pre-provisioned once (see README.txt); the
# preflight checks for it and prints the one-time wsl --update / Store step.
#
# It is safe to run again after a reboot: every step checks what already exists.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action Status
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action Backup
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action Uninstall -Force

#Requires -RunAsAdministrator

[CmdletBinding()]
param(
    [ValidateSet("Install", "Start", "Stop", "Backup", "Restore", "Uninstall", "Status")]
    [string]$Action = "Install",
    [string]$PayloadDir = $PSScriptRoot,
    [string]$InstallDir = "C:\Dukkan",
    [string]$Distro = "dukkan",
    [string]$BackupFile = "",
    [switch]$Force,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

# setup.cmd passes its own directory, which ends with a backslash. Depending on
# how cmd.exe rebuilds the command line, that can leave a literal quote in the
# value ("Illegal characters in path" from GetFullPath). Normalize it before any
# path API sees it.
$PayloadDir = "$PayloadDir".Trim().Trim('"').Trim()
if (-not $PayloadDir) {
    $PayloadDir = $PSScriptRoot
}

$script:Distro = $Distro
$script:LogFile = Join-Path $env:TEMP "dukkan-install.log"
$script:SiteUrl = "http://localhost:8080"
$script:Payload = Join-Path $InstallDir "payload"
$script:EnvFile = Join-Path $InstallDir ".env"
$script:AdminFile = Join-Path $InstallDir "ADMIN_PASSWORD.txt"
# Pre-rebrand install paths (DEC-169). An upgrade exports this distro to a tar,
# imports it as the Dukkan distro (keeping Docker volumes and data), copies
# the Windows files across and removes the old one.
$script:LegacyInstallDir = "C:\DukkanStore"
$script:LegacyDistro = "dukkan-store"

function Write-Step {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $script:LogFile -Value $line -Encoding UTF8
}

function Write-Ok {
    param([string]$Message)
    Write-Host "  OK  $Message" -ForegroundColor Green
}

function Fail {
    param([string]$Message)
    Write-Step "ERROR: $Message"
    throw $Message
}

function New-RandomSecret {
    param([int]$Length = 24)
    $alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    $bytes = New-Object byte[] $Length
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    $chars = New-Object char[] $Length
    for ($i = 0; $i -lt $Length; $i++) {
        $chars[$i] = $alphabet[$bytes[$i] % $alphabet.Length]
    }
    return [string]::new($chars)
}

function Get-WslDistros {
    $raw = (& wsl.exe --list --quiet) -join "`n"
    $raw = $raw -replace "`0", ""
    return @($raw -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Invoke-Wsl {
    param([string]$Command, [switch]$Quiet, [string]$Distro = $script:Distro)
    # Native stderr must not become a terminating error under
    # $ErrorActionPreference = "Stop": probes such as `docker image inspect`
    # legitimately exit non-zero and print "No such image". The caller decides
    # from the exit code whether that is a failure.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Quiet) {
            & wsl.exe -d $Distro -u root -- bash -lc $Command *> $null
        } else {
            & wsl.exe -d $Distro -u root -- bash -lc $Command | Out-Host
        }
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Invoke-WslChecked {
    param([string]$Command, [string]$Distro = $script:Distro)
    $code = Invoke-Wsl -Command $Command -Distro $Distro
    if ($code -ne 0) {
        Fail "WSL command failed (exit $code): $Command"
    }
}

function Invoke-NativeCapture {
    # Runs a native executable and returns its exit code plus merged output.
    # wsl.exe writes UTF-16LE, so NUL characters are stripped before matching.
    param(
        [string]$FilePath,
        [string[]]$Arguments
    )
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = (& $FilePath @Arguments 2>&1 | Out-String)
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    $text = ($output -replace "`0", "")
    return [pscustomobject]@{ ExitCode = $code; Output = $text }
}

function Assert-HostRequirements {
    # DEC-161: support Windows 10 22H2 (build 19045) 64-bit and Windows 11.
    # Older Windows 10 builds (<19041) cannot run WSL2 reliably.
    $os = [Environment]::OSVersion.Version
    if (-not [Environment]::Is64BitOperatingSystem) {
        Fail "A 64-bit version of Windows 10 22H2 (build 19045) or Windows 11 is required. This is a 32-bit Windows."
    }
    if (($os.Major -lt 10) -or (($os.Major -eq 10) -and ($os.Build -lt 19041))) {
        Fail "Windows 10 22H2 (build 19045) or Windows 11, 64-bit, is required. Found Windows $($os.Major).$($os.Minor) build $($os.Build). Update Windows and run the installer again."
    }
    if (($os.Major -eq 10) -and ($os.Build -lt 22000)) {
        if ($os.Build -lt 19045) {
            Write-Step "Warning: Windows 10 build $($os.Build) predates 22H2 (19045); install the 22H2 update for the supported configuration."
        } else {
            Write-Step "Windows 10 22H2 (build $($os.Build)) detected. Windows 10 is past end of support; the owner accepted this risk."
        }
    } else {
        Write-Step "Windows 11 (build $($os.Build)) detected."
    }

    $hypervisorPresent = $false
    try {
        $hypervisorPresent = [bool](Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop).HypervisorPresent
    } catch {
        $hypervisorPresent = $false
    }
    $virtEnabled = $true
    try {
        $cpu = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
        if ($cpu -and ($cpu.PSObject.Properties.Name -contains "VirtualizationFirmwareEnabled") -and ($null -ne $cpu.VirtualizationFirmwareEnabled)) {
            $virtEnabled = [bool]$cpu.VirtualizationFirmwareEnabled
        }
    } catch {
        $virtEnabled = $true
    }
    if ((-not $hypervisorPresent) -and (-not $virtEnabled)) {
        Write-Step "Warning: hardware virtualization appears disabled in the BIOS/UEFI. If WSL2 fails to start with 0x80370102, enable Intel VT-x or AMD-V in firmware and restart Windows."
    }
}

function Test-Wsl2Ready {
    # Store WSL answers `wsl --version` and bundles its kernel. Windows 10
    # inbox WSL has no `--version`; accept a kernel reported by `wsl --status`
    # or the inbox WSL2 kernel file. If neither is present the owner must run
    # the one-time `wsl --update` / Store provisioning step (DEC-161).
    $version = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--version")
    if (($version.ExitCode -eq 0) -and ($version.Output -match "WSL version")) {
        return $true
    }
    $status = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--status")
    if (($status.ExitCode -eq 0) -and ($status.Output -match "Kernel version")) {
        return $true
    }
    $inboxKernel = Join-Path $env:SystemRoot "System32\lxss\tools\kernel"
    if (Test-Path $inboxKernel) {
        return $true
    }
    return $false
}

function ConvertTo-WslPath {
    param([string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    $drive = $full.Substring(0, 1).ToLowerInvariant()
    $rest = $full.Substring(2).Replace("\", "/")
    return "/mnt/$drive$rest"
}

function Ensure-Directories {
    foreach ($dir in @($InstallDir, $script:Payload, (Join-Path $InstallDir "backups"), (Join-Path $InstallDir "wsl"))) {
        if (-not (Test-Path $dir)) {
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
        }
    }
}

function Assert-DiskSpace {
    $drive = (Get-Item $InstallDir).PSDrive
    $freeGb = [math]::Round($drive.Free / 1GB, 1)
    if ($freeGb -lt 20) {
        Fail "At least 20 GB free is required on $($drive.Name):; found $freeGb GB."
    }
    Write-Step "Free disk space: $freeGb GB"
}

function Enable-WslFeatures {
    $features = @("Microsoft-Windows-Subsystem-Linux", "VirtualMachinePlatform")
    $needsReboot = $false
    foreach ($name in $features) {
        $feature = Get-WindowsOptionalFeature -Online -FeatureName $name
        if ($feature.State -ne "Enabled") {
            Write-Step "Enabling Windows feature $name..."
            Enable-WindowsOptionalFeature -Online -FeatureName $name -All -NoRestart | Out-Null
            $needsReboot = $true
        }
    }
    if ($needsReboot) {
        Write-Step "A restart is required. Run this installer again after Windows restarts."
        exit 3010
    }
}

function Ensure-Wsl {
    Enable-WslFeatures
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        Fail "wsl.exe is not available yet. Restart Windows so the WSL features finish enabling, then run this installer again."
    }
    if (Test-Wsl2Ready) {
        Write-Step "WSL2 is ready."
    } else {
        $os = [Environment]::OSVersion.Version
        if ($os.Build -ge 22000) {
            Write-Step "WSL2 is not ready. Trying 'wsl --install --no-distribution'..."
            $install = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--install", "--no-distribution")
            if ($install.ExitCode -eq 0) {
                Write-Step "WSL2 installed. Restart Windows and run this installer again."
                exit 3010
            }
            Write-Step "wsl --install --no-distribution did not complete (exit $($install.ExitCode))."
        }
        Fail "WSL2 is not ready. On Windows 10 22H2 or Windows 11, install or update WSL2 once from an elevated PowerShell with 'wsl --update' (or install 'Windows Subsystem for Linux' from Microsoft Store), restart Windows, then run this installer again. Only this one-time step needs internet; Dukkan runs offline."
    }
    # Explicit --version 2 on import is authoritative; this keeps a fresh
    # distro on WSL2 when the user previously defaulted to WSL1.
    Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--set-default-version", "2") | Out-Null
}

function Import-Distro {
    $distros = Get-WslDistros
    if ($distros -contains $script:Distro) {
        Write-Step "WSL2 distro '$script:Distro' already exists; resuming."
        return
    }
    $rootfs = Join-Path $script:Payload "rootfs.tar"
    if (-not (Test-Path $rootfs)) {
        Fail "rootfs.tar is missing from $script:Payload. Re-run the installer."
    }
    $target = Join-Path $InstallDir "wsl"
    Write-Step "Importing the Debian WSL2 distro (this can take a few minutes)..."
    $import = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--import", $script:Distro, $target, $rootfs, "--version", "2")
    if (($import.ExitCode -ne 0) -and ($import.Output -match "Invalid command line option|unrecognized|--version")) {
        # Some Windows 10 inbox WSL builds reject --version on --import.
        # The default version was set to 2 above; retry without the flag.
        Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--set-default-version", "2") | Out-Null
        $import = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--import", $script:Distro, $target, $rootfs)
    }
    if ($import.ExitCode -ne 0) {
        $detail = $import.Output.Trim()
        if ($detail -match "kernel|0x80040306|0x8007019e|WSL_E_WSL2_KERNEL|update to its kernel") {
            Fail "WSL2 could not start the distro because its kernel is not installed (wsl --import exit $($import.ExitCode)). Run 'wsl --update' from an elevated PowerShell (or install 'Windows Subsystem for Linux' from Microsoft Store), restart Windows, then run this installer again. Details: $detail"
        }
        if ($detail -match "0x80370102|0x800701bc|virtualization|HCS_E_HYPERV_NOT_INSTALLED") {
            Fail "WSL2 could not start because hardware virtualization is unavailable (wsl --import exit $($import.ExitCode)). Enable Intel VT-x or AMD-V in BIOS/UEFI, make sure Virtual Machine Platform is enabled, restart Windows, then run the installer again. Details: $detail"
        }
        Fail "wsl --import failed with exit code $($import.ExitCode): $detail"
    }
    Write-Ok "Distro imported."
}

function Remove-LegacyArtifacts {
    Unregister-ScheduledTask -TaskName "Dukkan Store" -Confirm:$false -ErrorAction SilentlyContinue
    $startup = [Environment]::GetFolderPath("Startup")
    if ($startup) {
        foreach ($name in @("Dukkan Store.lnk", "Dukkan POS.lnk")) {
            Remove-Item -Path (Join-Path $startup $name) -Force -ErrorAction SilentlyContinue
        }
    }
    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop) {
        foreach ($name in @("Dukkan POS.url", "Dukkan Store.url", "Dukkan Repair.cmd")) {
            Remove-Item -Path (Join-Path $desktop $name) -Force -ErrorAction SilentlyContinue
        }
    }
}

function Migrate-LegacyInstall {
    # DEC-169: Dukkan Store -> Dukkan. Export the existing WSL2 distro and import
    # it under the new name so Docker volumes (dukkan-store_*), the site database
    # and files stay intact; then move the Windows secrets/backups and pin
    # VOLUME_PREFIX=dukkan-store so the renamed Compose project reuses them.
    $legacyFolder = Test-Path $script:LegacyInstallDir
    $legacyRegistered = (Get-WslDistros) -contains $script:LegacyDistro
    if (-not $legacyFolder -and -not $legacyRegistered) {
        Remove-LegacyArtifacts
        return
    }
    if ((Get-WslDistros) -contains $script:Distro) {
        Write-Step "The Dukkan distro already exists; removing legacy Dukkan Store leftovers."
        Remove-LegacyArtifacts
        if ($legacyFolder) {
            if (-not (Test-Path $script:EnvFile) -and (Test-Path (Join-Path $script:LegacyInstallDir ".env"))) {
                Copy-Item -Path (Join-Path $script:LegacyInstallDir ".env") -Destination $script:EnvFile -Force
                Set-EnvValue -Path $script:EnvFile -Key "VOLUME_PREFIX" -Value $script:LegacyDistro
            }
            if (-not (Test-Path $script:AdminFile) -and (Test-Path (Join-Path $script:LegacyInstallDir "ADMIN_PASSWORD.txt"))) {
                Copy-Item -Path (Join-Path $script:LegacyInstallDir "ADMIN_PASSWORD.txt") -Destination $script:AdminFile -Force
            }
            $legacyBackups = Join-Path $script:LegacyInstallDir "backups"
            if (Test-Path $legacyBackups) {
                Copy-Item -Path (Join-Path $legacyBackups "*") -Destination (Join-Path $InstallDir "backups") -Recurse -Force -ErrorAction SilentlyContinue
                Remove-Item -Recurse -Force $script:LegacyInstallDir -ErrorAction SilentlyContinue
            }
        }
        if ($legacyRegistered) {
            & wsl.exe --terminate $script:LegacyDistro | Out-Null
            & wsl.exe --unregister $script:LegacyDistro | Out-Null
        }
        return
    }
    if (-not $legacyRegistered) {
        Fail "Found $($script:LegacyInstallDir) but the WSL2 distro '$($script:LegacyDistro)' is not registered. Re-register it or restore a backup before installing Dukkan."
    }
    Write-Step "Upgrading the existing Dukkan Store installation in place..."
    $code = Invoke-Wsl -Distro $script:LegacyDistro "/opt/dukkan/start.sh --daemon-only"
    if ($code -ne 0) {
        Fail "The existing Dukkan Store Docker Engine did not start; the pre-upgrade backup could not run."
    }
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $legacyBackupRoot = if ($legacyFolder) { Join-Path $script:LegacyInstallDir "backups" } else { Join-Path $InstallDir "backups" }
    $backupTarget = Join-Path $legacyBackupRoot $stamp
    New-Item -ItemType Directory -Force -Path $backupTarget | Out-Null
    Write-Step "Taking an automatic pre-upgrade backup..."
    $code = Invoke-Wsl -Distro $script:LegacyDistro "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml exec -T backend bench --site dukkan.local backup --with-files"
    if ($code -ne 0) {
        Fail "Pre-upgrade backup failed (exit $code). Nothing was changed; fix the existing store and run the installer again."
    }
    $wslBackup = ConvertTo-WslPath $backupTarget
    $code = Invoke-Wsl -Distro $script:LegacyDistro "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml cp backend:/home/frappe/frappe-bench/sites/dukkan.local/private/backups/. '$wslBackup/'"
    if ($code -ne 0) {
        Fail "Could not copy the pre-upgrade backup to $backupTarget."
    }
    Write-Ok "Pre-upgrade backup saved to $backupTarget"
    # Stop/remove the old project's containers, keeping named volumes.
    Invoke-Wsl -Distro $script:LegacyDistro "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml down" | Out-Null
    & wsl.exe --terminate $script:LegacyDistro | Out-Null
    $exportTar = Join-Path $env:TEMP "dukkan-upgrade-$stamp.tar"
    Write-Step "Exporting the existing distro (this can take a few minutes)..."
    $export = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--export", $script:LegacyDistro, $exportTar)
    if (($export.ExitCode -ne 0) -or (-not (Test-Path $exportTar))) {
        Fail "wsl --export of '$($script:LegacyDistro)' failed: $($export.Output.Trim())"
    }
    $target = Join-Path $InstallDir "wsl"
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Write-Step "Importing the distro as '$($script:Distro)'..."
    $import = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--import", $script:Distro, $target, $exportTar, "--version", "2")
    if (($import.ExitCode -ne 0) -and ($import.Output -match "Invalid command line option|unrecognized|--version")) {
        $import = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("--import", $script:Distro, $target, $exportTar)
    }
    if ($import.ExitCode -ne 0) {
        Fail "Could not import the upgraded distro: $($import.Output.Trim())"
    }
    Remove-Item -Path $exportTar -Force -ErrorAction SilentlyContinue
    # Carry the Windows-side files across before deleting the old folder.
    if ($legacyFolder) {
        foreach ($name in @(".env", "ADMIN_PASSWORD.txt")) {
            $source = Join-Path $script:LegacyInstallDir $name
            $destination = Join-Path $InstallDir $name
            if ((Test-Path $source) -and (-not (Test-Path $destination))) {
                Copy-Item -Path $source -Destination $destination -Force
            }
        }
        $oldBackups = Join-Path $script:LegacyInstallDir "backups"
        if (Test-Path $oldBackups) {
            $newBackups = Join-Path $InstallDir "backups"
            New-Item -ItemType Directory -Force -Path $newBackups | Out-Null
            Copy-Item -Path (Join-Path $oldBackups "*") -Destination $newBackups -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    if (-not (Test-Path $script:EnvFile)) {
        $envOutput = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("-d", $script:Distro, "-u", "root", "--", "cat", "/opt/dukkan/.env")
        if (($envOutput.ExitCode -eq 0) -and $envOutput.Output.Trim()) {
            [System.IO.File]::WriteAllText($script:EnvFile, (($envOutput.Output -replace "`r", "").Trim() + "`n"), [System.Text.Encoding]::ASCII)
        }
    }
    if (Test-Path $script:EnvFile) {
        Set-EnvValue -Path $script:EnvFile -Key "VOLUME_PREFIX" -Value $script:LegacyDistro
    }
    & wsl.exe --unregister $script:LegacyDistro | Out-Null
    if ($legacyFolder) {
        Remove-Item -Recurse -Force $script:LegacyInstallDir -ErrorAction SilentlyContinue
    }
    Remove-LegacyArtifacts
    Write-Ok "Upgraded Dukkan Store to Dukkan; database, volumes and backups preserved."
}

function Set-StoreTimezone {
    # DEC-185: the app, systemd backup timers and logs use Africa/Cairo.
    # The WSL rootfs is built with Cairo, but an upgraded distro may predate
    # that; enforce it on every install. Windows Scheduled Tasks run in the
    # Windows host timezone, so warn when it is not Egypt Standard Time.
    Invoke-Wsl "if command -v timedatectl >/dev/null 2>&1; then timedatectl set-timezone Africa/Cairo >/dev/null 2>&1 || true; fi; ln -sf /usr/share/zoneinfo/Africa/Cairo /etc/localtime 2>/dev/null || true; echo Africa/Cairo > /etc/timezone 2>/dev/null || true" -Quiet | Out-Null
    try {
        $tz = Get-TimeZone
        if ($tz.Id -ne "Egypt Standard Time") {
            Write-Step "Warning: Windows time zone is '$($tz.DisplayName)' ($($tz.Id)). Scheduled backups are set for 02:00 / 02:30 / 03:00 local time; set Windows to Egypt Standard Time (Cairo) so they fire at the intended Africa/Cairo time. The web app itself displays and schedules in Africa/Cairo."
        } else {
            Write-Ok "Store timezone is Africa/Cairo (Windows timezone: Egypt Standard Time)."
        }
    } catch {
        Write-Step "Could not read the Windows timezone; ensure it is Egypt Standard Time (Cairo)."
    }
}

function Start-Distro {
    Write-Step "Booting the WSL2 distro and Docker Engine..."
    # start.sh uses systemd when it is PID 1 (Windows 11 / Store WSL) and
    # launches containerd + dockerd in the background on Windows 10 inbox WSL2
    # where systemd is unavailable (DEC-161).
    $code = Invoke-Wsl "/opt/dukkan/start.sh --daemon-only"
    if ($code -ne 0) {
        Fail "Docker Engine did not start inside the WSL2 distro. Check 'wsl -d $script:Distro -u root -- tail -n 100 /var/log/dukkan-dockerd.log' or 'journalctl -u docker'."
    }
    Write-Ok "Docker Engine is running."
}

function Ensure-DistroDocker {
    if (-not ((Get-WslDistros) -contains $script:Distro)) {
        Fail "The WSL2 distro '$script:Distro' is not installed. Run the installer again to install or repair it."
    }
    $code = Invoke-Wsl "/opt/dukkan/start.sh --daemon-only"
    if ($code -ne 0) {
        Fail "Docker Engine did not start inside the WSL2 distro. Check 'wsl -d $script:Distro -u root -- tail -n 100 /var/log/dukkan-dockerd.log' or 'journalctl -u docker'."
    }
}

function Copy-Payload {
    if ([System.IO.Path]::GetFullPath($PayloadDir) -eq [System.IO.Path]::GetFullPath($script:Payload)) {
        Write-Step "Payload already in place."
        return
    }
    $files = @("rootfs.tar", "images.tar", "VERSION", "install.ps1", "setup.cmd", "store.prod.yml", "env.prod.example", "README.txt", "build-assets.sh", "dukkan-setup.html", "start.sh", "backup-lib.sh", "backup.sh", "backup-job.sh", "restore-test.sh", "cloud-sync.sh", "age", "rclone", "age-recipient", "backup-sync.ps1", "backup-agent.sh", "dukkan-backup-agent.service", "restore-production.sh", "restore.sh", "dukkan-backup.service", "dukkan-backup.timer", "dukkan-cloud-sync.service", "dukkan-cloud-sync.timer", "install-linux-backup.sh", "SHA256SUMS")
    foreach ($name in $files) {
        $source = Join-Path $PayloadDir $name
        if (-not (Test-Path $source)) {
            if (($name -eq "SHA256SUMS") -or ($name -eq "VERSION")) { continue }
            Fail "Payload file missing: $source"
        }
        $destination = Join-Path $script:Payload $name
        if (Test-Path $destination) {
            $srcItem = Get-Item $source
            $dstItem = Get-Item $destination
            $same = ($dstItem.Length -eq $srcItem.Length)
            if ($same -and ($srcItem.Length -lt 52428800)) {
                # Same length is not enough for scripts/templates: an upgraded
                # installer can ship a same-sized fix that would otherwise be
                # left stale in C:\Dukkan\payload.
                $same = ((Get-FileHash -Algorithm SHA256 -Path $source).Hash -eq (Get-FileHash -Algorithm SHA256 -Path $destination).Hash)
            }
            if ($same) { continue }
        }
        Write-Step "Copying $name to $script:Payload ..."
        Copy-Item -Path $source -Destination $destination -Force
    }
}

function Verify-Payload {
    $manifest = Join-Path $script:Payload "SHA256SUMS"
    if (-not (Test-Path $manifest)) {
        Write-Step "No SHA256SUMS file; skipping checksum verification."
        return
    }
    Write-Step "Verifying payload checksums..."
    foreach ($line in Get-Content $manifest) {
        if (-not $line.Trim()) { continue }
        $parts = $line -split "\s+", 2
        if ($parts.Length -ne 2) { continue }
        $expected = $parts[0].Trim().ToLowerInvariant()
        $name = $parts[1].Trim()
        $path = Join-Path $script:Payload $name
        if (-not (Test-Path $path)) { Fail "Checksummed file missing: $name" }
        $actual = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLowerInvariant()
        if ($actual -ne $expected) {
            Fail "Checksum mismatch for $name. The installer file is corrupt; download it again."
        }
    }
    Write-Ok "Checksums verified."
}

function Set-EnvValue {
    param([string]$Path, [string]$Key, [string]$Value)
    $lines = @()
    if (Test-Path $Path) {
        $lines = @(Get-Content -Path $Path | Where-Object { $_ -notmatch "^\s*$([regex]::Escape($Key))\s*=" })
    }
    $lines += "$Key=$Value"
    [System.IO.File]::WriteAllText($Path, (($lines -join "`n") + "`n"), [System.Text.Encoding]::ASCII)
}

function New-EnvFile {
    if (Test-Path $script:EnvFile) {
        Write-Step "Keeping existing secrets from $script:EnvFile."
        $envText = Get-Content -Path $script:EnvFile -Raw
        if ($envText -notmatch "(?m)^\s*VOLUME_PREFIX\s*=") {
            # An upgraded store already has dukkan-store volumes; the migration
            # writes that prefix before this runs. Anything else keeps the
            # Dukkan default.
            Set-EnvValue -Path $script:EnvFile -Key "VOLUME_PREFIX" -Value "dukkan"
        }
        return
    }
    Write-Step "Generating store secrets..."
    $lines = @(
        "# Generated by the Dukkan installer. Keep this file private.",
        "DB_ROOT_PASSWORD=$(New-RandomSecret 28)",
        "REDIS_CACHE_PASSWORD=$(New-RandomSecret 28)",
        "REDIS_QUEUE_PASSWORD=$(New-RandomSecret 28)",
        "ADMIN_PASSWORD=$(New-RandomSecret 16)",
        "HTTP_PORT=8080",
        "VOLUME_PREFIX=dukkan"
    )
    # Compose reads this file inside Linux; write LF endings so no value ends
    # up with a stray carriage return.
    $text = ($lines -join "`n") + "`n"
    [System.IO.File]::WriteAllText($script:EnvFile, $text, [System.Text.Encoding]::ASCII)
    # Only the Administrator password is shown to the owner.
    $admin = ($lines | Where-Object { $_ -like "ADMIN_PASSWORD=*" }) -replace "^ADMIN_PASSWORD=", ""
    [System.IO.File]::WriteAllText($script:AdminFile, "$admin`n", [System.Text.Encoding]::ASCII)
}

function Protect-Secrets {
    # The .env and the admin password file are the only secrets on disk.
    # Restrict them to the installing user, Administrators and SYSTEM so
    # another local account cannot read the Administrator password.
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    # icacls accepts only one file per invocation when ACL options are present;
    # passing both paths at once fails with "Invalid parameter" (exit 87) and
    # leaves the secrets readable by every local user.
    $aclOk = $true
    foreach ($secretFile in @($script:EnvFile, $script:AdminFile)) {
        & icacls.exe $secretFile /inheritance:r /grant:r "*${sid}:F" "*S-1-5-32-544:F" "*S-1-5-18:F" *> $null
        if ($LASTEXITCODE -ne 0) {
            $aclOk = $false
        }
    }
    if (-not $aclOk) {
        Write-Step "Warning: could not restrict permissions on the secret files."
    } else {
        Write-Ok "Secret files restricted to this user and administrators."
    }
}

function Set-IniValue {
    # Merge one key into an INI file without discarding the user's other
    # settings (for example an existing .wslconfig with memory limits).
    param(
        [string]$Path,
        [string]$Section,
        [string]$Key,
        [string]$Value
    )
    $lines = [System.Collections.Generic.List[string]]::new()
    if (Test-Path $Path) {
        foreach ($line in Get-Content -Path $Path) { $lines.Add($line) }
    }

    $sectionStart = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim() -match "^\[$([regex]::Escape($Section))\]$") {
            $sectionStart = $i
            break
        }
    }

    $entry = "$Key=$Value"
    if ($sectionStart -lt 0) {
        if ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim()) { $lines.Add("") }
        $lines.Add("[$Section]")
        $lines.Add($entry)
    } else {
        $sectionEnd = $lines.Count
        for ($i = $sectionStart + 1; $i -lt $lines.Count; $i++) {
            if ($lines[$i].Trim() -match '^\[.+\]$') {
                $sectionEnd = $i
                break
            }
        }
        $replaced = $false
        for ($i = $sectionStart + 1; $i -lt $sectionEnd; $i++) {
            if ($lines[$i] -match "^\s*$([regex]::Escape($Key))\s*=") {
                $lines[$i] = $entry
                $replaced = $true
                break
            }
        }
        if (-not $replaced) {
            $lines.Insert($sectionEnd, $entry)
        }
    }

    [System.IO.File]::WriteAllText($Path, (($lines -join "`r`n") + "`r`n"), [System.Text.Encoding]::ASCII)
}

function Enable-PersistentStartup {
    # WSL2 shuts an idle distro down after ~15 seconds, which stops Docker and
    # takes the store offline. `instanceIdleTimeout=-1` disables that, and a
    # large `vmIdleTimeout` keeps the VM alive. Values are merged into any
    # existing .wslconfig instead of replacing it.
    $wslConfig = Join-Path $env:USERPROFILE ".wslconfig"
    Write-Step "Configuring WSL2 to keep the store running..."
    try {
        Set-IniValue -Path $wslConfig -Section "wsl2" -Key "vmIdleTimeout" -Value "2147483647"
        Set-IniValue -Path $wslConfig -Section "general" -Key "instanceIdleTimeout" -Value "-1"
        Write-Ok "WSL2 idle shutdown disabled."
    } catch {
        Write-Step "Warning: could not update $wslConfig. The store may stop when WSL idles."
    }

    # Register a logon task rather than a Startup shortcut: the task restarts
    # if it fails, can start after a missed schedule, and is visible in Task
    # Scheduler. start.sh starts Docker with systemd when available and
    # launches dockerd itself on Windows 10 inbox WSL2 without systemd.
    try {
        $taskName = "Dukkan"
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $action = New-ScheduledTaskAction `
            -Execute (Join-Path $env:SystemRoot "System32\wsl.exe") `
            -Argument "-d $script:Distro -u root -- /opt/dukkan/start.sh"
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 999 `
            -RestartInterval (New-TimeSpan -Minutes 1) `
            -StartWhenAvailable
        $task = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings `
            -Description "Start the Dukkan WSL distro and containers"
        Register-ScheduledTask -TaskName $taskName -InputObject $task -Force | Out-Null
        Write-Ok "Startup task '$taskName' created."
    } catch {
        Write-Step "Warning: could not create the startup task: $($_.Exception.Message)"
    }

    # TASK-E-17 Phase 2: nightly encrypted backup at 02:00 local time.
    # StartWhenAvailable runs a missed backup at the next opportunity (after a
    # shutdown or reboot); backup-job.sh itself takes a lock and brings the
    # stack up, so one mechanism works on Windows 10 (no systemd) and 11.
    try {
        $backupAction = New-ScheduledTaskAction `
            -Execute (Join-Path $env:SystemRoot "System32\wsl.exe") `
            -Argument "-d $script:Distro -u root -- /opt/dukkan/backup-job.sh"
        $backupTrigger = New-ScheduledTaskTrigger -Daily -At "02:00"
        $backupSettings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
            -RestartCount 2 `
            -RestartInterval (New-TimeSpan -Minutes 10) `
            -StartWhenAvailable
        $backupTask = New-ScheduledTask -Action $backupAction -Trigger $backupTrigger -Settings $backupSettings `
            -Description "Dukkan nightly encrypted backup (age, manifest, GFS retention)"
        Register-ScheduledTask -TaskName "Dukkan Backup" -InputObject $backupTask -Force | Out-Null
        Write-Ok "Backup task 'Dukkan Backup' created (daily 02:00)."
    } catch {
        Write-Step "Warning: could not create the backup task: $($_.Exception.Message)"
    }

    # TASK-E-17 Phase 3: copy the completed encrypted archive to the external
    # disk folder (configurable in backup-sync.json next to the installer).
    # Runs an hour after the backup; StartWhenAvailable catches missed runs.
    try {
        $syncAction = New-ScheduledTaskAction `
            -Execute (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe") `
            -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$($script:Payload)\backup-sync.ps1`""
        $syncTrigger = New-ScheduledTaskTrigger -Daily -At "03:00"
        $syncSettings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
            -StartWhenAvailable
        $syncTask = New-ScheduledTask -Action $syncAction -Trigger $syncTrigger -Settings $syncSettings `
            -Description "Copy Dukkan encrypted backups to the external disk and verify checksums"
        Register-ScheduledTask -TaskName "Dukkan Backup Sync" -InputObject $syncTask -Force | Out-Null
        Write-Ok "Backup sync task 'Dukkan Backup Sync' created (daily 03:00)."
    } catch {
        Write-Step "Warning: could not create the backup sync task: $($_.Exception.Message)"
    }

    # TASK-E-17 Phase 4: per-store Google Drive sync at 02:30. Opt-in inside
    # the distro (DUKKAN_CLOUD_ENABLED=1 after the admin's own rclone OAuth);
    # unconfigured stores report not_configured and the task still succeeds.
    try {
        $cloudAction = New-ScheduledTaskAction `
            -Execute (Join-Path $env:SystemRoot "System32\wsl.exe") `
            -Argument "-d $script:Distro -u root -- /opt/dukkan/cloud-sync.sh"
        $cloudTrigger = New-ScheduledTaskTrigger -Daily -At "02:30"
        $cloudSettings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
            -StartWhenAvailable
        $cloudTask = New-ScheduledTask -Action $cloudAction -Trigger $cloudTrigger -Settings $cloudSettings `
            -Description "Upload Dukkan encrypted backups to this store's Google Drive (opt-in)"
        Register-ScheduledTask -TaskName "Dukkan Cloud Sync" -InputObject $cloudTask -Force | Out-Null
        Write-Ok "Cloud sync task 'Dukkan Cloud Sync' created (daily 02:30, opt-in)."
    } catch {
        Write-Step "Warning: could not create the cloud sync task: $($_.Exception.Message)"
    }

    # DEC-181: Backup Center GUI bridge agent. The agent single-instances
    # itself with flock, so running it here alongside the systemd unit (on
    # systemd distros) is harmless. Unlimited execution time: it is a daemon.
    try {
        $agentAction = New-ScheduledTaskAction `
            -Execute (Join-Path $env:SystemRoot "System32\wsl.exe") `
            -Argument "-d $script:Distro -u root -- /opt/dukkan/backup-agent.sh"
        $agentTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
        $agentSettings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) `
            -StartWhenAvailable
        $agentTask = New-ScheduledTask -Action $agentAction -Trigger $agentTrigger -Settings $agentSettings `
            -Description "Dukkan Backup Agent: Backup Center GUI bridge (allowlisted host actions only)"
        Register-ScheduledTask -TaskName "Dukkan Backup Agent" -InputObject $agentTask -Force | Out-Null
        Write-Ok "Backup agent task 'Dukkan Backup Agent' created."
    } catch {
        Write-Step "Warning: could not create the backup agent task: $($_.Exception.Message)"
    }

    # Default external-folder config (owner edits ExternalRoot to the real
    # external drive, e.g. D:\DukkanBackups). Never overwritten afterwards.
    $syncConfig = Join-Path $InstallDir "backup-sync.json"
    if (-not (Test-Path $syncConfig)) {
        @{ ExternalRoot = (Join-Path $InstallDir "external-backups") } | ConvertTo-Json |
            Set-Content -Path $syncConfig -Encoding UTF8
    }

    # The rootfs enables this unit at build time; re-assert it after an import
    # when systemd is available so an older image cannot leave the store down
    # after a reboot. On Windows 10 inbox WSL2 systemd is unavailable and the
    # scheduled task's start.sh handles startup instead.
    if ((Invoke-Wsl "test -d /run/systemd/system" -Quiet) -eq 0) {
        Invoke-Wsl "systemctl enable dukkan.service" | Out-Null
    }

    # Remove the shortcuts used by earlier installers.
    $legacyShortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "Dukkan.lnk"
    Remove-Item -Path $legacyShortcut -Force -ErrorAction SilentlyContinue
    Remove-LegacyArtifacts
}

function Remove-PersistentStartup {
    Unregister-ScheduledTask -TaskName "Dukkan" -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName "Dukkan Backup" -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName "Dukkan Backup Sync" -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName "Dukkan Cloud Sync" -Confirm:$false -ErrorAction SilentlyContinue
    $shortcutPath = Join-Path ([Environment]::GetFolderPath("Startup")) "Dukkan.lnk"
    Remove-Item -Path $shortcutPath -Force -ErrorAction SilentlyContinue
    Remove-LegacyArtifacts
    # Leave .wslconfig in place: it may hold unrelated WSL settings the user set.
}

function Copy-ComposeIntoDistro {
    $wslCompose = ConvertTo-WslPath (Join-Path $script:Payload "store.prod.yml")
    $wslEnv = ConvertTo-WslPath $script:EnvFile
    $wslReadme = ConvertTo-WslPath (Join-Path $script:Payload "README.txt")
    $wslStart = ConvertTo-WslPath (Join-Path $script:Payload "start.sh")
    $wslBackupLib = ConvertTo-WslPath (Join-Path $script:Payload "backup-lib.sh")
    $wslBackup = ConvertTo-WslPath (Join-Path $script:Payload "backup.sh")
    $wslBackupJob = ConvertTo-WslPath (Join-Path $script:Payload "backup-job.sh")
    $wslRestoreTest = ConvertTo-WslPath (Join-Path $script:Payload "restore-test.sh")
    $wslCloudSync = ConvertTo-WslPath (Join-Path $script:Payload "cloud-sync.sh")
    $wslBackupAgent = ConvertTo-WslPath (Join-Path $script:Payload "backup-agent.sh")
    $wslRestoreProduction = ConvertTo-WslPath (Join-Path $script:Payload "restore-production.sh")
    $wslRestore = ConvertTo-WslPath (Join-Path $script:Payload "restore.sh")
    $wslAgentUnit = ConvertTo-WslPath (Join-Path $script:Payload "dukkan-backup-agent.service")
    $wslRclone = ConvertTo-WslPath (Join-Path $script:Payload "rclone")
    $wslAge = ConvertTo-WslPath (Join-Path $script:Payload "age")
    $wslRecipient = ConvertTo-WslPath (Join-Path $script:Payload "age-recipient")
    Write-Step "Installing compose file, start script and secrets into the distro..."
    # start.sh is copied on upgrade too because an existing distro keeps its
    # old rootfs; strip CR defensively and keep LF for bash.
    Invoke-WslChecked "mkdir -p /opt/dukkan && cp '$wslCompose' /opt/dukkan/store.prod.yml && cp '$wslEnv' /opt/dukkan/.env && cp '$wslReadme' /opt/dukkan/README.txt && cp '$wslStart' /opt/dukkan/start.sh && sed -i 's/\r$//' /opt/dukkan/start.sh && chmod 600 /opt/dukkan/.env && chmod 755 /opt/dukkan/start.sh && cp '$wslBackupLib' /opt/dukkan/backup-lib.sh && cp '$wslBackup' /opt/dukkan/backup.sh && cp '$wslBackupJob' /opt/dukkan/backup-job.sh && cp '$wslRestoreTest' /opt/dukkan/restore-test.sh && cp '$wslCloudSync' /opt/dukkan/cloud-sync.sh && cp '$wslBackupAgent' /opt/dukkan/backup-agent.sh && cp '$wslRestoreProduction' /opt/dukkan/restore-production.sh && cp '$wslRestore' /opt/dukkan/restore.sh && cp '$wslAgentUnit' /etc/systemd/system/dukkan-backup-agent.service && ln -sf /etc/systemd/system/dukkan-backup-agent.service /etc/systemd/system/multi-user.target.wants/dukkan-backup-agent.service && cp '$wslAge' /opt/dukkan/age && cp '$wslRclone' /opt/dukkan/rclone && mkdir -p /opt/dukkan/backup-control/requests /opt/dukkan/backup-control/responses /var/lib/dukkan-backup-agent && chmod 2775 /opt/dukkan/backup-control /opt/dukkan/backup-control/requests /opt/dukkan/backup-control/responses && mkdir -p /etc/dukkan-backup /srv/dukkan-backups/work /srv/dukkan-backups/daily /srv/dukkan-backups/manifests /srv/dukkan-backups/status /var/log/dukkan-backup && cp '$wslRecipient' /etc/dukkan-backup/age-recipient && (test -f /etc/dukkan-backup/config.env || printf '# Dukkan backup defaults (TASK-E-17). Cloud is per-store opt-in: run rclone config (own Google account), then set DUKKAN_CLOUD_ENABLED=1.\nDUKKAN_LOCAL_DAILY=14\nDUKKAN_LOCAL_WEEKLY=8\nDUKKAN_LOCAL_MONTHLY=12\nDUKKAN_CLOUD_ENABLED=0\nDUKKAN_CLOUD_DAILY=7\nDUKKAN_CLOUD_WEEKLY=4\nDUKKAN_CLOUD_MONTHLY=3\n' > /etc/dukkan-backup/config.env) && sed -i 's/\r$//' /opt/dukkan/backup.sh /opt/dukkan/backup-lib.sh /opt/dukkan/backup-job.sh /opt/dukkan/cloud-sync.sh /opt/dukkan/restore-test.sh /opt/dukkan/backup-agent.sh /opt/dukkan/restore-production.sh /opt/dukkan/restore.sh && chmod 755 /opt/dukkan/backup.sh /opt/dukkan/backup-lib.sh /opt/dukkan/backup-job.sh /opt/dukkan/cloud-sync.sh /opt/dukkan/restore-test.sh /opt/dukkan/backup-agent.sh /opt/dukkan/restore-production.sh /opt/dukkan/restore.sh /opt/dukkan/age /opt/dukkan/rclone && chmod 644 /etc/dukkan-backup/age-recipient && if [ -f /etc/systemd/system/dukkan-store.service ]; then sed 's/Description=Dukkan Store/Description=Dukkan/' /etc/systemd/system/dukkan-store.service > /etc/systemd/system/dukkan.service && rm -f /etc/systemd/system/dukkan-store.service /etc/systemd/system/multi-user.target.wants/dukkan-store.service && ln -sf /etc/systemd/system/dukkan.service /etc/systemd/system/multi-user.target.wants/dukkan.service; fi"
    Write-Ok "Configuration copied."
}

function Load-Images {
    $images = Join-Path $script:Payload "images.tar"
    if (-not (Test-Path $images)) {
        Fail "images.tar is missing from $script:Payload."
    }
    $payloadVersion = ""
    $versionFile = Join-Path $script:Payload "VERSION"
    if (Test-Path $versionFile) {
        $payloadVersion = (Get-Content -Path $versionFile -Raw).Trim()
    }
    $loadedVersion = (Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("-d", $script:Distro, "-u", "root", "--", "cat", "/opt/dukkan/.images-version")).Output.Trim()
    $imagesPresent = ((Invoke-Wsl "docker image inspect dukkan:latest mariadb:11.8 redis:6.2-alpine" -Quiet) -eq 0)
    if ($imagesPresent -and $payloadVersion -and ($loadedVersion -eq $payloadVersion)) {
        Write-Step "Container images are already loaded ($payloadVersion)."
        return
    }
    $wslImages = ConvertTo-WslPath $images
    Write-Step "Loading offline container images (this can take several minutes)..."
    Invoke-WslChecked "docker load -i '$wslImages'"
    if ($payloadVersion) {
        Invoke-Wsl "printf '%s' '$payloadVersion' > /opt/dukkan/.images-version" -Quiet | Out-Null
    }
    $loadedSuffix = if ($payloadVersion) { " ($payloadVersion)" } else { "" }
    Write-Ok "Images loaded$loadedSuffix."
}

function Build-Assets {
    # The bundled image contains prebuilt hashed files but an empty assets.json
    # and no RTL bundles, so Frappe emits root-relative URLs like
    # /rtl_login.bundle.css and the desk/login pages load without CSS. Build the
    # assets once and commit the result, so every container from the image has
    # the same assets.json and dist/css-rtl files.
    #
    # The setup wizard template is patched in the same step: it must request a
    # fresh setup token on submit, otherwise a page left open past the one-hour
    # token TTL fails with "invalid or expired setup token".
    $assetsBuilt = Invoke-Wsl "docker run --rm --entrypoint sh dukkan:latest -c 'test -s /home/frappe/frappe-bench/assets/assets-rtl.json'" -Quiet
    $templatePatched = Invoke-Wsl "docker run --rm --entrypoint sh dukkan:latest -c 'grep -q get_setup_token /home/frappe/frappe-bench/apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html'" -Quiet
    if (($assetsBuilt -eq 0) -and ($templatePatched -eq 0)) {
        Write-Step "Frontend assets and setup template are already up to date."
        return
    }
    Invoke-Wsl "docker rm -f dukkan-build-assets >/dev/null 2>&1" | Out-Null
    $changed = $false
    if ($assetsBuilt -ne 0) {
        Write-Step "Building frontend assets (first run only, this can take a few minutes)..."
        $wslScript = ConvertTo-WslPath (Join-Path $script:Payload "build-assets.sh")
        Invoke-WslChecked "cp '$wslScript' /tmp/dukkan-build-assets.sh && sed -i 's/\r$//' /tmp/dukkan-build-assets.sh"
        Invoke-WslChecked 'cd /opt/dukkan && VOLUME_PREFIX="$(sed -n "s/^VOLUME_PREFIX=//p" .env | tail -1)"; VOLUME_PREFIX="${VOLUME_PREFIX:-dukkan}"; docker volume create "${VOLUME_PREFIX}_sites" >/dev/null'
        Invoke-WslChecked 'cd /opt/dukkan && VOLUME_PREFIX="$(sed -n "s/^VOLUME_PREFIX=//p" .env | tail -1)"; VOLUME_PREFIX="${VOLUME_PREFIX:-dukkan}"; docker run --name dukkan-build-assets -v /tmp/dukkan-build-assets.sh:/tmp/build-assets.sh:ro -v "${VOLUME_PREFIX}_sites:/home/frappe/frappe-bench/sites" dukkan:latest bash /tmp/build-assets.sh'
        $changed = $true
    } else {
        Invoke-WslChecked "docker create --name dukkan-build-assets dukkan:latest >/dev/null"
    }
    if ($templatePatched -ne 0) {
        Write-Step "Applying the setup page token fix..."
        $wslTemplate = ConvertTo-WslPath (Join-Path $script:Payload "dukkan-setup.html")
        Invoke-WslChecked "docker cp '$wslTemplate' dukkan-build-assets:/home/frappe/frappe-bench/apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html"
        $changed = $true
    }
    if ($changed) {
        Invoke-WslChecked "docker commit dukkan-build-assets dukkan:latest"
    }
    Invoke-Wsl "docker rm -f dukkan-build-assets" | Out-Null
    Write-Ok "Image updated with frontend assets and setup fixes."
}

function Start-Stack {
    Write-Step "Starting the Dukkan stack..."
    Invoke-WslChecked "/opt/dukkan/start.sh"
    Write-Ok "Stack started."
}

function Wait-ForSite {
    $start = Get-Date
    $deadline = $start.AddMinutes(30)
    Write-Step "Waiting for the site to finish creating (first run takes 5-15 minutes)..."
    $lastReport = $start
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "$script:SiteUrl/api/method/ping" -TimeoutSec 5
            if ($response.StatusCode -eq 200 -and $response.Content -match "pong") {
                Write-Ok "The site is responding."
                return
            }
        } catch {
            # Not ready yet.
        }
        if (((Get-Date) - $lastReport).TotalMinutes -ge 2) {
            $elapsed = [math]::Round(((Get-Date) - $start).TotalMinutes, 0)
            Write-Step "Still creating the site... ($elapsed minutes elapsed)"
            $lastReport = Get-Date
        }
        Start-Sleep -Seconds 10
    }
    Fail "The site did not respond within 30 minutes. Check logs with: wsl -d $script:Distro -u root -- docker compose -f /opt/dukkan/store.prod.yml logs create-site"
}

function Repair-DeskLayout {
    # The Dukkan workspaces must exist before the wizard: the wizard's own
    # configuration runs in a queue worker, and a job that never ran left
    # /app/dukkan and /app/dukkan-guard at 404 (DEC-164). desk.yaml is
    # company-agnostic, so the layout can be applied before setup completes.
    # It also runs on upgrades where the workspaces already exist, so a new
    # dashboard block script and sidebar reach existing stores (DEC-165);
    # apply_desk.py only writes differences. A non-zero exit means it could
    # not run at all; that is reported but does not fail the install because
    # the store itself is healthy.
    Write-Step "Checking the Dukkan desk layout..."
    $code = Invoke-Wsl "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml exec -T backend bench --site dukkan.local execute dukkan_guard.setup.repair_desk_layout_if_configured"
    if ($code -ne 0) {
        Write-Step "Desk layout repair could not run (exit $code). See the backend log; apply_desk.py can be run from infra/erpnext-config."
        return
    }
    Write-Ok "Desk layout check finished."
}

function Show-Credentials {
    $admin = Get-Content $script:AdminFile -ErrorAction SilentlyContinue
    if (-not $admin -and (Test-Path $script:EnvFile)) {
        $admin = (Get-Content $script:EnvFile | Where-Object { $_ -like "ADMIN_PASSWORD=*" }) -replace "^ADMIN_PASSWORD=", ""
        if ($admin) { Set-Content -Path $script:AdminFile -Value $admin -Encoding ASCII }
    }
    Write-Host ""
    Write-Host "Dukkan is ready." -ForegroundColor Green
    Write-Host "  Address:    $script:SiteUrl/dukkan-setup"
    Write-Host "  Login:      Administrator"
    if ($admin) {
        Write-Host "  Password:   $admin"
        Write-Host "  (also saved in $script:AdminFile)"
    }
    Write-Host ""
    Write-Host "The first page asks only for the company name, abbreviation and phone."
    Write-Host "Everything else is optional there. After you finish, the store configures"
    Write-Host "itself in the background and shows a short first-steps checklist."
    Write-Host "Desktop shortcuts: 'Dukkan POS' opens the counter, 'Dukkan' the dashboard."
    Write-Host ""
}

function Get-BootstrapLoginUrl {
    # Mint a one-time login token inside the backend container and return the
    # matching /dukkan-bootstrap URL, so the owner lands in the wizard signed in
    # as Administrator. Any failure falls back to the normal login page; the
    # Administrator password file stays the recovery path.
    $command = "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml exec -T backend bench --site dukkan.local execute dukkan_guard.api.create_bootstrap_login_token"
    $result = Invoke-NativeCapture -FilePath "wsl.exe" -Arguments @("-d", $script:Distro, "-u", "root", "--", "bash", "-lc", $command)
    if ($result.ExitCode -ne 0) {
        return $null
    }
    # token_urlsafe(32) is exactly 43 URL-safe characters; match a whole line
    # so log text or paths can never be mistaken for the token.
    $match = [regex]::Match($result.Output, "(?m)^[A-Za-z0-9_-]{43}\s*$")
    if (-not $match.Success) {
        Write-Step "Bootstrap login token could not be read; falling back to the login page."
        return $null
    }
    return "$script:SiteUrl/dukkan-bootstrap?token=$($match.Value.Trim())"
}

function Create-DesktopShortcuts {
    # One click to the counter: a Desktop ".url" shortcut opens POS directly
    # (the signed-in browser session is shared), the other opens the store
    # dashboard. These are plain Internet shortcuts, overwritten on re-run.
    $desktop = [Environment]::GetFolderPath("Desktop")
    if (-not $desktop) {
        return
    }
    foreach ($shortcut in @(
        @{ Name = "Dukkan POS.url"; Url = "$script:SiteUrl/pos/" },
        @{ Name = "Dukkan.url"; Url = "$script:SiteUrl/app" }
    )) {
        $path = Join-Path $desktop $shortcut.Name
        "[InternetShortcut]`r`nURL=$($shortcut.Url)`r`n" | Set-Content -Path $path -Encoding ASCII
    }
    # Dukkan Repair: runs the same synchronous, idempotent repair the wizard's
    # retry cannot (it has minutes, not a 120 s HTTP timeout). Support can ask
    # the owner to double-click it; it prints its result and waits (DEC-164).
    $repair = Join-Path $desktop "Dukkan Repair.cmd"
    @(
        "@echo off",
        "echo Repairing Dukkan. Keep this window open...",
        ('wsl -d ' + $script:Distro + ' -u root -- bash -lc "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml exec -T backend bench --site dukkan.local execute dukkan_guard.setup.repair"'),
        "echo.",
        "pause"
    ) | Set-Content -Path $repair -Encoding ASCII
    Write-Ok "Desktop shortcuts created: Dukkan POS, Dukkan and Dukkan Repair."
}

function Open-Browser {
    if (-not $NoBrowser) {
        $bootstrapUrl = Get-BootstrapLoginUrl
        if ($bootstrapUrl) {
            Start-Process $bootstrapUrl
        } else {
            Start-Process "$script:SiteUrl/login?redirect-to=/dukkan-setup"
        }
    }
}

function Install-Dukkan {
    Write-Step "Dukkan installer starting."
    Assert-HostRequirements
    Ensure-Directories
    Assert-DiskSpace
    Copy-Payload
    Verify-Payload
    Ensure-Wsl
    Migrate-LegacyInstall
    Import-Distro
    New-EnvFile
    Protect-Secrets
    Copy-ComposeIntoDistro
    Enable-PersistentStartup
    Start-Distro
    Set-StoreTimezone
    Load-Images
    Build-Assets
    Start-Stack
    Wait-ForSite
    Repair-DeskLayout
    Create-DesktopShortcuts
    Show-Credentials
    Open-Browser
}

function Start-Dukkan {
    Ensure-DistroDocker
    Set-StoreTimezone
    Start-Stack
    Wait-ForSite
    Write-Ok "Dukkan is running at $script:SiteUrl"
}

function Stop-Dukkan {
    Write-Step "Stopping Dukkan..."
    if ((Get-WslDistros) -contains $script:Distro) {
        if ((Invoke-Wsl "/opt/dukkan/start.sh --daemon-only") -eq 0) {
            Invoke-Wsl "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml stop" | Out-Null
        } else {
            Write-Step "Warning: Docker Engine is not running; the containers are already stopped."
        }
    }
    Write-Ok "Dukkan stopped. Data is kept."
}

function Backup-Dukkan {
    Ensure-DistroDocker
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $target = Join-Path (Join-Path $InstallDir "backups") $stamp
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    $wslTarget = ConvertTo-WslPath $target
    if ((Invoke-Wsl "test -x /opt/dukkan/backup-job.sh" -Quiet) -eq 0) {
        # TASK-E-17: encrypted archive + manifest inside the distro.
        Write-Step "Running the encrypted backup job..."
        Invoke-WslChecked "/opt/dukkan/backup-job.sh"
        Invoke-WslChecked "cp `$(ls -t /srv/dukkan-backups/daily/*.tar.age | head -1) '$wslTarget/' && cp `$(ls -t /srv/dukkan-backups/manifests/*.manifest.json | head -1) '$wslTarget/'"
    } else {
        Write-Step "Running a database and files backup (legacy path)..."
        Invoke-WslChecked "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml exec -T backend bench --site dukkan.local backup --with-files"
        Invoke-WslChecked "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml cp backend:/home/frappe/frappe-bench/sites/dukkan.local/private/backups/. '$wslTarget/'"
    }
    Write-Ok "Backup saved to $target"
}

function Restore-Dukkan {
    if (-not $BackupFile) {
        Fail "Pass -BackupFile <path to a backup folder produced by -Action Backup>."
    }
    if (-not (Test-Path $BackupFile)) {
        Fail "Backup folder not found: $BackupFile"
    }
    Ensure-DistroDocker
    $wslSource = ConvertTo-WslPath $BackupFile
    Write-Step "Restoring from $BackupFile ..."
    Invoke-WslChecked "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml stop backend frontend websocket scheduler queue-long queue-short"
    Invoke-WslChecked "bash /opt/dukkan/restore.sh '$wslSource'"
    Invoke-WslChecked "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml up -d"
    Write-Ok "Restore finished."
}

function Uninstall-Dukkan {
    if (-not $Force) {
        $answer = Read-Host "This deletes the site, database and container images. Type DELETE to continue"
        if ($answer -ne "DELETE") {
            Write-Step "Uninstall cancelled."
            return
        }
    }
    Write-Step "Stopping and removing containers and volumes..."
    if ((Get-WslDistros) -contains $script:Distro) {
        Invoke-Wsl "/opt/dukkan/start.sh --daemon-only" -Quiet | Out-Null
        Invoke-Wsl "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml down -v" | Out-Null
        Write-Step "Unregistering the WSL2 distro..."
        & wsl.exe --terminate $script:Distro | Out-Null
        & wsl.exe --unregister $script:Distro | Out-Null
    }
    Remove-PersistentStartup
    Write-Step "Removing installation files..."
    Remove-Item -Recurse -Force $InstallDir -ErrorAction SilentlyContinue
    Write-Ok "Dukkan uninstalled."
}

function Show-Status {
    Write-Step "Dukkan status"
    if (-not ((Get-WslDistros) -contains $script:Distro)) {
        Write-Host "  Distro: not installed"
        return
    }
    Write-Host "  Distro: $script:Distro (installed)"
    $task = Get-ScheduledTask -TaskName "Dukkan" -ErrorAction SilentlyContinue
    if ($task) {
        Write-Host "  Service: $($task.State)"
    } else {
        Write-Host "  Service: not registered"
    }
    $backupTask = Get-ScheduledTask -TaskName "Dukkan Backup" -ErrorAction SilentlyContinue
    if ($backupTask) {
        $info = Get-ScheduledTaskInfo -TaskName "Dukkan Backup" -ErrorAction SilentlyContinue
        Write-Host "  Backup task: $($backupTask.State) (last run $($info.LastRunTime), result $($info.LastTaskResult))"
    } else {
        Write-Host "  Backup task: not registered"
    }
    $syncTask = Get-ScheduledTask -TaskName "Dukkan Backup Sync" -ErrorAction SilentlyContinue
    if ($syncTask) {
        $syncInfo = Get-ScheduledTaskInfo -TaskName "Dukkan Backup Sync" -ErrorAction SilentlyContinue
        Write-Host "  Backup sync task: $($syncTask.State) (last run $($syncInfo.LastRunTime), result $($syncInfo.LastTaskResult))"
    }
    if ((Invoke-Wsl "/opt/dukkan/start.sh --daemon-only" -Quiet) -ne 0) {
        Write-Host "  Docker: not running"
        Write-Host "  Stack:  not running"
        return
    }
    Write-Host "  Docker: running"
    $code = Invoke-Wsl "cd /opt/dukkan && docker compose --env-file .env -f store.prod.yml ps"
    if ($code -ne 0) {
        Write-Host "  Stack: not running"
        return
    }
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "$script:SiteUrl/api/method/ping" -TimeoutSec 5
        Write-Host "  Site:   $script:SiteUrl ($($response.StatusCode))"
    } catch {
        Write-Host "  Site:   not responding"
    }
}

switch ($Action) {
    "Install"   { Install-Dukkan }
    "Start"     { Start-Dukkan }
    "Stop"      { Stop-Dukkan }
    "Backup"    { Backup-Dukkan }
    "Restore"   { Restore-Dukkan }
    "Uninstall" { Uninstall-Dukkan }
    "Status"    { Show-Status }
}
