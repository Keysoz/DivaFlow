# Dukkan external-disk backup sync (TASK-E-17 Phase 3, DEC-177).
#
# Copies completed age-encrypted archives + manifests from the WSL distro
# (/srv/dukkan-backups) to a configurable Windows external-disk folder,
# verifies each copy's SHA-256 against its manifest, applies GFS retention
# (14 daily / 8 weekly / 12 monthly by default), and writes a
# <backup-id>.windows.json status per archive (copied back into the distro
# status folder for the Backup Center, including failure statuses). A
# checksum mismatch or a missing disk is a hard failure (distinct exit codes),
# never a silent skip.
#
# Configuration: -ExternalRoot wins, else backup-sync.json next to this
# script ({"ExternalRoot": "D:\\DukkanBackups"}), else
# C:\Dukkan\external-backups. The default sits on the system disk, which is
# not off-machine protection: set a real external drive in backup-sync.json.
# Exit codes: 0 ok, 2 disk unavailable, 3 distro unavailable, 4 checksum
# mismatch/sync failure, 5 no completed backups.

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
$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$script:StatusIdPattern = '^(?:\d{8}T\d{6}Z|none)$'
$script:ManifestNamePattern = '^dukkan-backup-\d{8}T\d{6}Z\.manifest\.json$'
$script:ArchiveNamePattern = '^dukkan-backup-\d{8}T\d{6}Z\.tar\.age$'
$script:StatusDir = ""

function Write-Step {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $script:LogFile -Value $line -Encoding UTF8
}

function ConvertTo-WslPath {
    param([string]$Path)
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full -notmatch '^[A-Za-z]:\\') {
        throw "Unsupported path '$Path': expected a drive path such as D:\DukkanBackups"
    }
    $drive = $full.Substring(0, 1).ToLowerInvariant()
    $rest = $full.Substring(2).Replace("\", "/")
    return "/mnt/$drive$rest"
}

function ConvertTo-WslQuoted {
    param([string]$Path)
    # Single-quote for bash; embedded single quotes become '\''.
    return "'" + ($Path -replace "'", "'\''") + "'"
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

function Get-StatusRecord {
    param([string]$BackupId, [hashtable]$Fields)
    $record = @{
        backup_id = $BackupId
        checked_at_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }
    foreach ($key in $Fields.Keys) { $record[$key] = $Fields[$key] }
    return ($record | ConvertTo-Json -Depth 5)
}

function Write-Status {
    param([string]$BackupId, [hashtable]$Fields)
    $path = Join-Path $script:StatusDir "$BackupId.windows.json"
    # Write UTF-8 WITHOUT a BOM (PowerShell 5.1's -Encoding UTF8 adds one and
    # Python/Tools parsing the JSON would fail).
    [System.IO.File]::WriteAllText($path, (Get-StatusRecord $BackupId $Fields), $script:Utf8NoBom)
    return $path
}

function Copy-StatusToDistro {
    param([string]$BackupId, [hashtable]$Fields)
    if ($BackupId -notmatch $script:StatusIdPattern) { return }
    $temp = Join-Path $env:TEMP ("dukkan-status-" + $BackupId + ".json")
    try {
        [System.IO.File]::WriteAllText($temp, (Get-StatusRecord $BackupId $Fields), $script:Utf8NoBom)
        $wslTemp = ConvertTo-WslPath $temp
        $target = "/srv/dukkan-backups/status/$BackupId.windows.json"
        $cmd = "mkdir -p /srv/dukkan-backups/status && cp " + (ConvertTo-WslQuoted $wslTemp) + " " + (ConvertTo-WslQuoted $target)
        $copy = Invoke-Distro $cmd
        if ($copy.ExitCode -ne 0) {
            Write-Step "Warning: could not copy status $BackupId into the distro: $($copy.Output.Trim())"
        }
    } catch {
        Write-Step "Warning: could not copy status $BackupId into the distro: $($_.Exception.Message)"
    } finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

function Record-Status {
    param([string]$BackupId, [hashtable]$Fields)
    if (-not ($BackupId -match $script:StatusIdPattern)) { return }
    if ($script:StatusDir -and (Test-Path $script:StatusDir)) {
        try {
            Write-Status $BackupId $Fields | Out-Null
        } catch {
            Write-Step "Warning: could not write local status for $BackupId : $($_.Exception.Message)"
        }
    }
    Copy-StatusToDistro $BackupId $Fields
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
try {
    $ExternalRoot = [System.IO.Path]::GetFullPath($ExternalRoot)
} catch {
    Write-Step "ERROR: invalid external backup root '$ExternalRoot': $($_.Exception.Message)"
    exit 2
}
if ($ExternalRoot -notmatch '^[A-Za-z]:\\') {
    Write-Step "ERROR: external backup root must be a drive path (e.g. D:\DukkanBackups): $ExternalRoot"
    exit 2
}
if ($env:SystemDrive -and ($ExternalRoot.Substring(0, 2).ToLowerInvariant() -eq $env:SystemDrive.ToLowerInvariant())) {
    Write-Step "Warning: external backup root $ExternalRoot is on the system drive ($env:SystemDrive); set a real external disk in backup-sync.json for off-machine protection."
}
$archivesDir = Join-Path $ExternalRoot "Archives"
$manifestsDir = Join-Path $ExternalRoot "Manifests"
$script:StatusDir = Join-Path $ExternalRoot "status"

# --- External disk must exist and be writable ----------------------------
try {
    New-Item -ItemType Directory -Force -Path $archivesDir, $manifestsDir, $script:StatusDir | Out-Null
    $probe = Join-Path $ExternalRoot ".dukkan-sync-probe.tmp"
    Set-Content -Path $probe -Value "probe" -Encoding ASCII
    Remove-Item -LiteralPath $probe -Force
} catch {
    $errorMessage = $_.Exception.Message
    Write-Step "ERROR: external backup folder unavailable ($ExternalRoot): $errorMessage"
    Record-Status -BackupId "none" -Fields @{ windows_status = "disk_unavailable"; external_root = $ExternalRoot; error = $errorMessage }
    exit 2
}

# --- Distro must be reachable --------------------------------------------
$distros = (& wsl.exe --list --quiet 2>$null) -join "`n"
$distros = $distros -replace "`0", ""
if (($distros -split "`r?`n" | ForEach-Object { $_.Trim() }) -notcontains $Distro) {
    Write-Step "ERROR: WSL distro '$Distro' is not registered"
    Record-Status -BackupId "none" -Fields @{ windows_status = "distro_unavailable" }
    exit 3
}
$ping = Invoke-Distro "test -d /srv/dukkan-backups/manifests && echo ok"
if ($ping.ExitCode -ne 0 -or $ping.Output -notmatch "ok") {
    Write-Step "ERROR: distro backup folder unreachable: $($ping.Output.Trim())"
    Record-Status -BackupId "none" -Fields @{ windows_status = "distro_unavailable" }
    exit 3
}

# --- Discover completed backups in the distro -----------------------------
$listing = Invoke-Distro "ls -1 /srv/dukkan-backups/manifests/*.manifest.json 2>/dev/null"
$manifestNames = @(
    $listing.Output -split "`r?`n" |
        ForEach-Object { (Split-Path $_.Trim() -Leaf) } |
        Where-Object { $_ -match $script:ManifestNamePattern } |
        Sort-Object -Descending
)
if ($manifestNames.Count -eq 0) {
    Write-Step "ERROR: no completed backup manifests found in the distro"
    Record-Status -BackupId "none" -Fields @{ windows_status = "no_backups" }
    exit 5
}

$wslArchives = ConvertTo-WslPath $archivesDir
$wslManifests = ConvertTo-WslPath $manifestsDir
$verified = @()
$failed = $false

foreach ($manifestName in $manifestNames) {
    $backupId = $manifestName -replace "^dukkan-backup-", "" -replace "\.manifest\.json$", ""
    if ($backupId -notmatch '^\d{8}T\d{6}Z$') {
        Write-Step "Warning: skipping unexpected manifest name $manifestName"
        continue
    }
    $localManifest = Join-Path $manifestsDir $manifestName
    $localArchive = $null
    $manifest = $null
    $archiveName = $null
    $manifestSha = $null
    $manifestSize = 0L
    try {
        $sourceManifest = "/srv/dukkan-backups/manifests/$manifestName"
        $targetManifest = "$wslManifests/$manifestName"
        $copyManifest = Invoke-Distro ("cp " + (ConvertTo-WslQuoted $sourceManifest) + " " + (ConvertTo-WslQuoted $targetManifest))
        if ($copyManifest.ExitCode -ne 0) { throw "manifest copy failed: $($copyManifest.Output.Trim())" }
        $manifest = Get-Content -LiteralPath $localManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if ([string]$manifest.backup_id -ne $backupId) { throw "manifest backup_id mismatch" }
        $archiveName = [string]$manifest.archive
        if ($archiveName -notmatch $script:ArchiveNamePattern -or $archiveName -ne "dukkan-backup-$backupId.tar.age") {
            throw "invalid archive name in manifest: $archiveName"
        }
        $manifestSha = ([string]$manifest.sha256).ToLowerInvariant()
        if ($manifestSha -notmatch '^[0-9a-f]{64}$') { throw "invalid sha256 in manifest" }
        $manifestSize = [long]$manifest.size_bytes
        $localArchive = Join-Path $archivesDir $archiveName
        if (-not (Test-Path -LiteralPath $localArchive)) {
            $sourceArchive = "/srv/dukkan-backups/daily/$archiveName"
            $targetArchive = "$wslArchives/$archiveName"
            $copyArchive = Invoke-Distro ("cp " + (ConvertTo-WslQuoted $sourceArchive) + " " + (ConvertTo-WslQuoted $targetArchive))
            if ($copyArchive.ExitCode -ne 0) { throw "archive copy failed: $($copyArchive.Output.Trim())" }
        }
    } catch {
        $errorMessage = $_.Exception.Message
        Write-Step "ERROR: sync failed for $backupId : $errorMessage"
        Record-Status -BackupId $backupId -Fields @{ windows_status = "sync_error"; error = $errorMessage }
        $failed = $true
        continue
    }

    # Verify size + SHA-256 before this copy counts as verified.
    $size = (Get-Item -LiteralPath $localArchive).Length
    $hash = (Get-FileHash -LiteralPath $localArchive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne $manifestSha -or $size -ne $manifestSize) {
        Write-Step "ERROR: checksum mismatch for $backupId (manifest $manifestSha, copied $hash)"
        Remove-Item -LiteralPath $localArchive -Force -ErrorAction SilentlyContinue
        Record-Status -BackupId $backupId -Fields @{ windows_status = "checksum_mismatch"; archive = $archiveName; sha256 = $hash }
        $failed = $true
        continue
    }

    $statusFields = @{
        windows_status = "verified"
        archive = $archiveName
        sha256 = $manifestSha
        size_bytes = $manifestSize
    }
    Write-Status -BackupId $backupId -Fields $statusFields | Out-Null
    Copy-StatusToDistro -BackupId $backupId -Fields $statusFields
    $verified += $backupId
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
        if ($id -notmatch '^\d{8}T\d{6}Z$') { continue }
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
        if ($id -notmatch '^\d{8}T\d{6}Z$') { continue }
        if ($id -eq $newest -or $keep.Contains($id)) { continue }
        Write-Step "retention: deleting $id"
        Remove-Item -LiteralPath (Join-Path $archivesDir "dukkan-backup-$id.tar.age") -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $manifestsDir "dukkan-backup-$id.manifest.json") -Force -ErrorAction SilentlyContinue
    }
}

if ($failed) {
    Write-Step "ERROR: one or more backups failed sync/verification"
    exit 4
}
Write-Step "sync complete: $($verified.Count) verified archive(s) on $ExternalRoot"
exit 0
