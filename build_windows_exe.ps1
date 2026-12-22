# Build standalone Windows PhotoOrganizerAI.exe (Portable Folder)
$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot "venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $py = "python"
}

Write-Host "1/3 Generating PhotoOrganizerAI.ico..." -ForegroundColor Cyan
& $py -c "from PIL import Image; img = Image.open(r'ios-app\PhotoOrganizerAI\Assets.xcassets\AppIcon.appiconset\AppIcon1024.png').convert('RGBA'); img.save('PhotoOrganizerAI.ico', format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "2/3 Building PhotoOrganizerAI.exe with PyInstaller..." -ForegroundColor Cyan
& $py -m PyInstaller --noconfirm --clean PhotoOrganizerAI.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "3/3 Done!" -ForegroundColor Green
Write-Host "Executable ready at: $PSScriptRoot\dist\PhotoOrganizerAI\PhotoOrganizerAI.exe" -ForegroundColor Green
