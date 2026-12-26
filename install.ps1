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
    [string]$VersionTag = "latest"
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

# 4. Download package to temp folder
$TempDir = Join-Path ([IO.Path]::GetTempPath()) ("photoai_install_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TempDir -Force | Out-Null
$ZipPath = Join-Path $TempDir $Asset.name
$ExtractDir = Join-Path $TempDir "extract"
$BackupDir = Join-Path $TempDir "preserve"

try {
    Write-Host "Downloading $($Asset.browser_download_url)..."
    Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ZipPath -Headers @{ "User-Agent" = "PhotoOrganizerAI-Installer" }

    # 5. Preserve existing _app_profile and cache.db
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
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

    # 6. Extract and install in-place
    Write-Host "Extracting package..."
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force

    $TopItems = Get-ChildItem -Path $ExtractDir
    $CopySource = if ($TopItems.Count -eq 1 -and $TopItems[0].PSIsContainer) { $TopItems[0].FullName } else { $ExtractDir }

    Get-ChildItem -Path $CopySource | ForEach-Object {
        if ($_.Name -in @("_app_profile", "cache.db", "cache.db-wal", "cache.db-shm")) {
            return
        }
        $dest = Join-Path $InstallDir $_.Name
        if ($_.PSIsContainer) {
            Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force
        } else {
            Copy-Item -Path $_.FullName -Destination $dest -Force
        }
    }

    # 7. Restore preserved _app_profile and cache.db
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
