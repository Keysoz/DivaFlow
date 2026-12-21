# Dukkan external-disk backup sync (TASK-E-17 Phase 3, DEC-177).
#
# Copies completed age-encrypted archives + manifests from the WSL distro
# (/srv/diva-backups) to a configurable Windows external-disk folder,
# verifies each copy's SHA-256 against its manifest, applies GFS retention
# (14 daily / 8 weekly / 12 monthly by default), and writes a
# <backup-id>.windows.json status per archive (also copied back into the
# distro status folder for the Backup Center). A checksum mismatch or a
# missing disk is a hard failure (distinct exit codes), never a silent skip.
#
# Configuration: -ExternalRoot wins, else backup-sync.json next to this
# script ({"ExternalRoot": "D:\\DukkanBackups"}), else
# C:\Dukkan\external-backups. Exit codes: 0 ok, 2 disk unavailable,
# 3 distro unavailable, 4 checksum mismatch, 5 no completed backups.

[CmdletBinding()]
param(
    [string]$ExternalRoot = "",
    [string]$Distro = "dukkan",
    [string]$ConfigFile = "",
    [int]$RetentionDaily = 14,
    [int]$RetentionWeekly = 8,
    [int]$RetentionMonthly = 12
)

$ErrorActionPreference = "Stop"
$script:LogFile = Join-Path $env:TEMP "dukkan-backup-sync.log"

function Write-Step {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $script:LogFile -Value $line -Encoding UTF8
}

function ConvertTo-WslPath {
    param([string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    $drive = $full.Substring(0, 1).ToLowerInvariant()
    $rest = $full.Substring(2).Replace("\", "/")
    return "/mnt/$drive$rest"
}

function Invoke-Distro {
    param([string]$Command)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = (& wsl.exe -d $Distro -u root -- bash -lc $Command 2>&1 | Out-String)
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    return [pscustomobject]@{ ExitCode = $code; Output = ($output -replace "`0", "") }
}

function Write-Status {
    param([string]$StatusDir, [string]$BackupId, [hashtable]$Fields)
    $record = @{ backup_id = $BackupId; checked_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ") }
    foreach ($key in $Fields.Keys) { $record[$key] = $Fields[$key] }
    $path = Join-Path $StatusDir "$BackupId.windows.json"
    $record | ConvertTo-Json -Depth 5 | Set-Content -Path $path -Encoding UTF8
    return $path
}

# --- Resolve the external root -------------------------------------------
if (-not $ConfigFile) {
    $candidates = @(
        (Join-Path $PSScriptRoot "backup-sync.json"),
        (Join-Path (Split-Path $PSScriptRoot -Parent) "backup-sync.json")
    )
    $ConfigFile = ($candidates | Where-Object { Test-Path $_ } | Select-Object -First 1)
    if (-not $ConfigFile) { $ConfigFile = $candidates[0] }
}
if (-not $ExternalRoot -and (Test-Path $ConfigFile)) {
    try {
        $cfg = Get-Content $ConfigFile -Raw | ConvertFrom-Json
        if ($cfg.ExternalRoot) { $ExternalRoot = [string]$cfg.ExternalRoot }
    } catch {
        Write-Step "Warning: could not parse $ConfigFile : $($_.Exception.Message)"
    }
}
if (-not $ExternalRoot) {
    $ExternalRoot = "C:\Dukkan\external-backups"
}
$archivesDir = Join-Path $ExternalRoot "Archives"
$manifestsDir = Join-Path $ExternalRoot "Manifests"
$statusDir = Join-Path $ExternalRoot "status"

# --- External disk must exist and be writable ----------------------------
try {
    New-Item -ItemType Directory -Force -Path $archivesDir, $manifestsDir, $statusDir | Out-Null
    $probe = Join-Path $ExternalRoot ".dukkan-sync-probe.tmp"
    Set-Content -Path $probe -Value "probe" -Encoding ASCII
    Remove-Item $probe -Force
} catch {
    Write-Step "ERROR: external backup folder unavailable ($ExternalRoot): $($_.Exception.Message)"
    if (Test-Path $statusDir) {
        Write-Status $statusDir "none" @{ windows_status = "disk_unavailable"; external_root = $ExternalRoot; error = "$_" } | Out-Null
    }
    exit 2
}

# --- Distro must be reachable --------------------------------------------
$distros = (& wsl.exe --list --quiet 2>$null) -join "`n"
$distros = $distros -replace "`0", ""
if (($distros -split "`r?`n" | ForEach-Object { $_.Trim() }) -notcontains $Distro) {
    Write-Step "ERROR: WSL distro '$Distro' is not registered"
    Write-Status $statusDir "none" @{ windows_status = "distro_unavailable" } | Out-Null
    exit 3
}
$ping = Invoke-Distro "test -d /srv/diva-backups/manifests && echo ok"
if ($ping.ExitCode -ne 0 -or $ping.Output -notmatch "ok") {
    Write-Step "ERROR: distro backup folder unreachable: $($ping.Output.Trim())"
    Write-Status $statusDir "none" @{ windows_status = "distro_unavailable" } | Out-Null
    exit 3
}

# --- Discover completed backups in the distro -----------------------------
$listing = Invoke-Distro "ls -1 /srv/diva-backups/manifests/*.manifest.json 2>/dev/null"
$manifestNames = @($listing.Output -split "`r?`n" | ForEach-Object { (Split-Path $_ -Leaf).Trim() } | Where-Object { $_ -like "*.manifest.json" })
if ($manifestNames.Count -eq 0) {
    Write-Step "ERROR: no completed backup manifests found in the distro"
    Write-Status $statusDir "none" @{ windows_status = "no_backups" } | Out-Null
    exit 5
}

$wslArchives = ConvertTo-WslPath $archivesDir
$wslManifests = ConvertTo-WslPath $manifestsDir
$wslStatus = ConvertTo-WslPath $statusDir
$verified = @()
$failed = $false

foreach ($manifestName in $manifestNames) {
    $backupId = $manifestName -replace "^diva-backup-", "" -replace "\.manifest\.json$", ""
    $localManifest = Join-Path $manifestsDir $manifestName
    $localArchive = $null
    $manifest = $null
    try {
        $copyManifest = Invoke-Distro "cp '/srv/diva-backups/manifests/$manifestName' '$wslManifests/$manifestName'"
        if ($copyManifest.ExitCode -ne 0) { throw "manifest copy failed: $($copyManifest.Output.Trim())" }
        $manifest = Get-Content $localManifest -Raw | ConvertFrom-Json
        $localArchive = Join-Path $archivesDir ([string]$manifest.archive)
        if (-not (Test-Path $localArchive)) {
            $copyArchive = Invoke-Distro "cp '/srv/diva-backups/daily/$($manifest.archive)' '$wslArchives/$($manifest.archive)'"
            if ($copyArchive.ExitCode -ne 0) { throw "archive copy failed: $($copyArchive.Output.Trim())" }
        }
    } catch {
        Write-Step "ERROR: sync failed for $backupId : $($_.Exception.Message)"
        Write-Status $statusDir $backupId @{ windows_status = "sync_error"; error = "$_" } | Out-Null
        $failed = $true
        continue
    }

    # Verify size + SHA-256 before this copy counts as verified.
    $size = (Get-Item $localArchive).Length
    $hash = (Get-FileHash $localArchive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne ([string]$manifest.sha256).ToLowerInvariant() -or $size -ne [long]$manifest.size_bytes) {
        Write-Step "ERROR: checksum mismatch for $backupId (manifest $($manifest.sha256), copied $hash)"
        Remove-Item $localArchive -Force -ErrorAction SilentlyContinue
        Write-Status $statusDir $backupId @{ windows_status = "checksum_mismatch"; archive = [string]$manifest.archive; sha256 = $hash } | Out-Null
        $failed = $true
        continue
    }

    $statusPath = Write-Status $statusDir $backupId @{
        windows_status = "verified"; archive = [string]$manifest.archive
        sha256 = [string]$manifest.sha256; size_bytes = [long]$manifest.size_bytes
    }
    $verified += $backupId
    # Best-effort copy-back so the distro status folder carries Windows state.
    $wslStatusPath = ConvertTo-WslPath $statusPath
    Invoke-Distro "cp '$wslStatusPath' '/srv/diva-backups/status/$backupId.windows.json'" | Out-Null
    Write-Step "verified $backupId ($size bytes)"
}

# --- GFS retention on the external folder ---------------------------------
# Union of newest-N daily, newest per ISO-ish week (Monday rule) and newest
# per month. Only verified archives count; the newest is never deleted.
if ($verified.Count -gt 0) {
    $cal = [System.Globalization.CultureInfo]::InvariantCulture.Calendar
    $sorted = @($verified | Sort-Object -Descending)
    $keep = New-Object System.Collections.Generic.HashSet[string]
    for ($i = 0; $i -lt [Math]::Min($RetentionDaily, $sorted.Count); $i++) { [void]$keep.Add($sorted[$i]) }
    $seenWeek = @{}; $weeks = 0
    $seenMonth = @{}; $months = 0
    foreach ($id in $sorted) {
        $dt = [DateTime]::ParseExact($id.Substring(0, 8), "yyyyMMdd", [System.Globalization.CultureInfo]::InvariantCulture)
        $weekKey = "{0}-{1}" -f $dt.Year, $cal.GetWeekOfYear($dt, [System.Globalization.CalendarWeekRule]::FirstFourDayWeek, [DayOfWeek]::Monday)
        if (-not $seenWeek.ContainsKey($weekKey)) {
            $seenWeek[$weekKey] = $true; $weeks++
            if ($weeks -le $RetentionWeekly) { [void]$keep.Add($id) }
        }
        $monthKey = $id.Substring(0, 6)
        if (-not $seenMonth.ContainsKey($monthKey)) {
            $seenMonth[$monthKey] = $true; $months++
            if ($months -le $RetentionMonthly) { [void]$keep.Add($id) }
        }
    }
    $newest = $sorted[0]
    foreach ($id in $sorted) {
        if ($id -eq $newest -or $keep.Contains($id)) { continue }
        Write-Step "retention: deleting $id"
        Get-ChildItem $archivesDir -Filter "diva-backup-$id.tar.age" -ErrorAction SilentlyContinue | Remove-Item -Force
        Get-ChildItem $manifestsDir -Filter "diva-backup-$id.manifest.json" -ErrorAction SilentlyContinue | Remove-Item -Force
    }
}

# --- Optional copy-back to the distro was per-file above ------------------
if ($failed) {
    Write-Step "ERROR: one or more backups failed sync/verification"
    exit 4
}
Write-Step "sync complete: $($verified.Count) verified archive(s) on $ExternalRoot"
exit 0
