# Build Universal 32-bit (x86) PhotoOrganizerAI_32bit.exe
# Compatible with Windows 7 SP1 / 8 / 8.1 / 10 / 11 & future Windows (32-bit and 64-bit)
$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $PSScriptRoot

$py32 = Join-Path $PSScriptRoot ".py38_32\python.exe"
if (-not (Test-Path $py32)) {
    throw "32-bit Python 3.8 not found at $py32"
}

Write-Host "Building PhotoOrganizerAI_32bit.exe (x86 Universal)..." -ForegroundColor Cyan
& $py32 -m PyInstaller --noconfirm --clean PhotoOrganizerAI_32bit.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Done! 32-bit executable ready at: $PSScriptRoot\dist\PhotoOrganizerAI_32bit\PhotoOrganizerAI_32bit.exe" -ForegroundColor Green
