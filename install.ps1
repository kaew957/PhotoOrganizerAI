# .SYNOPSIS
#     PhotoOrganizerAI — Universal Auto-Detect Installer for Windows (64-bit & 32-bit)
# .DESCRIPTION
#     Automatically detects Windows OS architecture ($env:PROCESSOR_ARCHITEW6432 / $env:PROCESSOR_ARCHITECTURE),
#     downloads the matching PhotoOrganizerAI win64.zip or win32.zip from GitHub Releases (kaew957/PhotoOrganizerAI),
#     stops any running PhotoOrganizerAI process, and installs in-place while preserving _app_profile and cache.db.
# .EXAMPLE
#     irm https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.ps1 | iex
param(
    [string]$InstallDir = "$env:LOCALAPPDATA\PhotoOrganizerAI",
    [string]$VersionTag = "latest",
    [string]$ExpectedSha256 = "",
    [switch]$AllowUnverified
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = "kaew957/PhotoOrganizerAI"
Write-Host "=== PhotoOrganizerAI Universal Installer (Windows) ===" -ForegroundColor Cyan

# 1. Auto-detect true Windows OS architecture (64-bit vs 32-bit, WOW64-safe)
$rawArch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
$is64Bit = $false
if ($rawArch -match "AMD64|ARM64|IA64|64") {
    $is64Bit = $true
} elseif ([Environment]::Is64BitOperatingSystem) {
    $is64Bit = $true
}

$PlatformKey = if ($is64Bit) { "win64" } else { "win32" }
$ExeName = if ($is64Bit) { "PhotoOrganizerAI.exe" } else { "PhotoOrganizerAI_32bit.exe" }

Write-Host "Detected Architecture : $rawArch -> $PlatformKey"
Write-Host "Install Directory     : $InstallDir"

# 2. Fetch latest release metadata from GitHub API
$ApiUrl = if ($VersionTag -eq "latest") {
    "https://api.github.com/repos/$Repo/releases/latest"
} else {
    "https://api.github.com/repos/$Repo/releases/tags/$VersionTag"
}

$Headers = @{
    "User-Agent" = "PhotoOrganizerAI-Installer"
    "Accept"     = "application/vnd.github+json"
}
$Release = Invoke-RestMethod -Uri $ApiUrl -Headers $Headers
$TagName = $Release.tag_name

# Match exact Windows zip asset (win64 vs win32; strictly never .apk)
$Asset = $null
if ($PlatformKey -eq "win32") {
    $Asset = $Release.assets | Where-Object { $_.name -match "win32|32bit|x86" -and $_.name -like "*.zip" } | Select-Object -First 1
} else {
    $Asset = $Release.assets | Where-Object { $_.name -match "win64" -and $_.name -like "*.zip" } | Select-Object -First 1
    if (-not $Asset) {
        $Asset = $Release.assets | Where-Object { $_.name -match "win" -and $_.name -notmatch "win32|32bit|x86" -and $_.name -like "*.zip" } | Select-Object -First 1
    }
}

if (-not $Asset) {
    throw "Could not find a matching $PlatformKey release package in $TagName."
}

# Resolve expected SHA-256 from parameter, release asset digest, or tag update.json (never allow null in release mode)
$ResolvedSha256 = ($ExpectedSha256 -as [string]).Trim().ToLowerInvariant()
if (-not $ResolvedSha256 -and $Asset.digest) {
    $dStr = ($Asset.digest -as [string]).Trim().ToLowerInvariant()
    if ($dStr -match "^sha256:([0-9a-f]{64})$") {
        $ResolvedSha256 = $Matches[1]
    }
}
if (-not $ResolvedSha256) {
    $ManifestUrl = "https://raw.githubusercontent.com/$Repo/$TagName/update.json"
    try {
        $Manifest = Invoke-RestMethod -Uri $ManifestUrl -Headers @{ "User-Agent" = "PhotoOrganizerAI-Installer" }
        $platObj = $Manifest.platforms.$PlatformKey
        if ($platObj -and $platObj.sha256) {
            $ResolvedSha256 = ($platObj.sha256 -as [string]).Trim().ToLowerInvariant()
        } elseif ($PlatformKey -eq "win32" -and $Manifest.win32Sha256) {
            $ResolvedSha256 = ($Manifest.win32Sha256 -as [string]).Trim().ToLowerInvariant()
        } elseif ($PlatformKey -eq "win64" -and $Manifest.windowsSha256) {
            $ResolvedSha256 = ($Manifest.windowsSha256 -as [string]).Trim().ToLowerInvariant()
        }
    } catch {
        if (-not $AllowUnverified) {
            throw "Failed to fetch SHA-256 manifest from $ManifestUrl : $_"
        }
    }
}

if (-not $AllowUnverified) {
    if (-not $ResolvedSha256 -or $ResolvedSha256 -eq "null" -or $ResolvedSha256 -notmatch "^[0-9a-f]{64}$") {
        throw "Release security check failed: missing or null SHA-256 digest for $PlatformKey in $TagName."
    }
}

Write-Host "Release Tag           : $TagName"
Write-Host "Selected Package      : $($Asset.name)" -ForegroundColor Green

# 3. Stop any running PhotoOrganizerAI processes cleanly
foreach ($procName in @("PhotoOrganizerAI", "PhotoOrganizerAI_32bit")) {
    Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object {
        Write-Host "Stopping running process: $($_.ProcessName) (PID $($_.Id))..." -ForegroundColor Yellow
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Milliseconds 600

# 4. Download package to temp folder and verify SHA-256 BEFORE touching InstallDir
$TempDir = Join-Path ([IO.Path]::GetTempPath()) ("photoai_install_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TempDir -Force | Out-Null
$ZipPath = Join-Path $TempDir $Asset.name
$ExtractDir = Join-Path $TempDir "extract"
$StageDir = Join-Path $TempDir "stage"
$BackupDir = Join-Path $TempDir "preserve"
$RollbackDir = Join-Path $TempDir "rollback"

try {
    Write-Host "Downloading $($Asset.browser_download_url)..."
    Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ZipPath -Headers @{ "User-Agent" = "PhotoOrganizerAI-Installer" }

    $ActualSha256 = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if (-not $AllowUnverified) {
        if ($ActualSha256 -ne $ResolvedSha256) {
            throw "SHA-256 verification failed for $($Asset.name)! Expected $ResolvedSha256, got $ActualSha256"
        }
        Write-Host "SHA-256 Verified      : $ActualSha256" -ForegroundColor Green
    }

    # 5. Stage extracted archive & preserve existing _app_profile and cache.db
    Write-Host "Extracting & staging package..."
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force
    $TopItems = @(Get-ChildItem -Path $ExtractDir)
    $CopySource = if ($TopItems.Count -eq 1 -and $TopItems[0].PSIsContainer) { $TopItems[0].FullName } else { $ExtractDir }
    if (-not (Get-ChildItem -Path $CopySource | Select-Object -First 1)) {
        throw "Extracted package is empty; aborting before modifying $InstallDir."
    }

    New-Item -ItemType Directory -Path $StageDir -Force | Out-Null
    Get-ChildItem -Path $CopySource | ForEach-Object {
        if ($_.Name -in @("_app_profile", "cache.db", "cache.db-wal", "cache.db-shm")) {
            return
        }
        $sdest = Join-Path $StageDir $_.Name
        if ($_.PSIsContainer) {
            Copy-Item -Path $_.FullName -Destination $sdest -Recurse -Force
        } else {
            Copy-Item -Path $_.FullName -Destination $sdest -Force
        }
    }

    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
    New-Item -ItemType Directory -Path $RollbackDir -Force | Out-Null
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null

    $ProfileSrc = Join-Path $InstallDir "_app_profile"
    if (Test-Path $ProfileSrc) {
        Copy-Item -Path $ProfileSrc -Destination (Join-Path $BackupDir "_app_profile") -Recurse -Force
        Write-Host "Preserved existing _app_profile" -ForegroundColor DarkGray
    }
    foreach ($dbFile in @("cache.db", "cache.db-wal", "cache.db-shm")) {
        $dbSrc = Join-Path $InstallDir $dbFile
        if (Test-Path $dbSrc) {
            Copy-Item -Path $dbSrc -Destination (Join-Path $BackupDir $dbFile) -Force
            Write-Host "Preserved existing $dbFile" -ForegroundColor DarkGray
        }
    }

    # Snapshot existing app binaries/files for atomic rollback on failure
    Get-ChildItem -Path $InstallDir | ForEach-Object {
        if ($_.Name -in @("_app_profile", "cache.db", "cache.db-wal", "cache.db-shm")) {
            return
        }
        $rbDest = Join-Path $RollbackDir $_.Name
        if ($_.PSIsContainer) {
            Copy-Item -Path $_.FullName -Destination $rbDest -Recurse -Force
        } else {
            Copy-Item -Path $_.FullName -Destination $rbDest -Force
        }
    }

    # 6. Atomic apply from StageDir with automatic rollback on any failure
    try {
        Get-ChildItem -Path $StageDir | ForEach-Object {
            $dest = Join-Path $InstallDir $_.Name
            if ($_.PSIsContainer) {
                Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force
            } else {
                Copy-Item -Path $_.FullName -Destination $dest -Force
            }
        }
    } catch {
        Write-Warning "Install failed mid-apply; rolling back $InstallDir..."
        Get-ChildItem -Path $RollbackDir | ForEach-Object {
            $rbTarget = Join-Path $InstallDir $_.Name
            if ($_.PSIsContainer) {
                Copy-Item -Path $_.FullName -Destination $rbTarget -Recurse -Force -ErrorAction SilentlyContinue
            } else {
                Copy-Item -Path $_.FullName -Destination $rbTarget -Force -ErrorAction SilentlyContinue
            }
        }
        throw
    } finally {
        # 7. Always restore preserved _app_profile and cache.db
        $ProfileBak = Join-Path $BackupDir "_app_profile"
        if (Test-Path $ProfileBak) {
            Copy-Item -Path $ProfileBak -Destination $ProfileSrc -Recurse -Force
        }
        foreach ($dbFile in @("cache.db", "cache.db-wal", "cache.db-shm")) {
            $dbBak = Join-Path $BackupDir $dbFile
            if (Test-Path $dbBak) {
                Copy-Item -Path $dbBak -Destination (Join-Path $InstallDir $dbFile) -Force
            }
        }
    }

    Write-Host ""
    Write-Host "PhotoOrganizerAI $TagName ($PlatformKey) installed successfully!" -ForegroundColor Green
    Write-Host "Location : $InstallDir"
    Write-Host "Launch   : $(Join-Path $InstallDir $ExeName)"
}
finally {
    if (Test-Path $TempDir) {
        Remove-Item -Path $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
