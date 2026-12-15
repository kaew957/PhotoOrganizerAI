@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM ============================================================================
REM PhotoOrganizerAI — Smart Windows Launcher (Auto 64-bit / 32-bit + Recovery)
REM ============================================================================
set "OS_ARCH=32bit"
set "PLAT_KEY=win32"
if /I "%PROCESSOR_ARCHITECTURE%"=="AMD64" (
  set "OS_ARCH=64bit"
  set "PLAT_KEY=win64"
)
if /I "%PROCESSOR_ARCHITEW6432%"=="AMD64" (
  set "OS_ARCH=64bit"
  set "PLAT_KEY=win64"
)
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" (
  set "OS_ARCH=64bit"
  set "PLAT_KEY=win64"
)

echo [PhotoOrganizerAI] Detected Windows OS Architecture: %OS_ARCH% (%PLAT_KEY%)

if /I "%PLAT_KEY%"=="win64" (
  set "TARGET_EXE=dist\PhotoOrganizerAI\PhotoOrganizerAI.exe"
  set "WRONG_EXE=dist\PhotoOrganizerAI_32bit\PhotoOrganizerAI_32bit.exe"
) else (
  set "TARGET_EXE=dist\PhotoOrganizerAI_32bit\PhotoOrganizerAI_32bit.exe"
  set "WRONG_EXE=dist\PhotoOrganizerAI\PhotoOrganizerAI.exe"
)

REM 1. Launch matching native .exe if already present
if exist "%TARGET_EXE%" (
  echo [PhotoOrganizerAI] Launching matching %OS_ARCH% edition: %TARGET_EXE%
  start "" "%TARGET_EXE%"
  if not errorlevel 1 exit /b 0
  echo [WARN] Failed to start %TARGET_EXE% (possible architecture mismatch). Starting Auto-Recovery...
  goto :auto_recover
)

REM 2. If only mismatched .exe exists (no source venv), auto-recover matching package from update.json
if exist "%WRONG_EXE%" (
  if not exist "web_app.py" (
    echo [WARN] Architecture mismatch detected: found %WRONG_EXE% on %OS_ARCH% Windows.
    goto :auto_recover
  )
)

REM 3. Run directly from Python source if available (matching architecture)
if /I "%PLAT_KEY%"=="win64" (
  if exist "venv\Scripts\python.exe" (
    start "" "http://127.0.0.1:8080"
    "venv\Scripts\python.exe" web_app.py --host 0.0.0.0 --port 8080
    exit /b %errorlevel%
  )
) else (
  if exist ".py38_32\python.exe" (
    start "" "http://127.0.0.1:8080"
    ".py38_32\python.exe" web_app.py --host 0.0.0.0 --port 8080
    exit /b %errorlevel%
  )
)

if exist "web_app.py" (
  where python >nul 2>&1
  if not errorlevel 1 (
    start "" "http://127.0.0.1:8080"
    python web_app.py --host 0.0.0.0 --port 8080
    exit /b %errorlevel%
  )
)

:auto_recover
echo [PhotoOrganizerAI] Running Architecture Mismatch Auto-Recovery for %PLAT_KEY%...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$plat='%PLAT_KEY%';" ^
  "$u='https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/update.json';" ^
  "$m=Invoke-RestMethod -Uri $u -UseBasicParsing;" ^
  "$entry=$m.platforms.$plat;" ^
  "if(-not $entry -or -not $entry.downloadUrl){ throw \"No package found for $plat in update.json\" }" ^
  "$zip=Join-Path $env:TEMP ('PhotoOrganizerAI_' + $plat + '.zip');" ^
  "Write-Host ('Downloading ' + $entry.fileName + ' for ' + $plat + '...');" ^
  "Invoke-WebRequest -Uri $entry.downloadUrl -OutFile $zip -UseBasicParsing;" ^
  "$dest=Join-Path (Get-Location) 'dist';" ^
  "New-Item -ItemType Directory -Force -Path $dest | Out-Null;" ^
  "Expand-Archive -Path $zip -DestinationPath $dest -Force;" ^
  "Remove-Item -Force $zip -ErrorAction SilentlyContinue;" ^
  "Write-Host 'Auto-Recovery complete!'"
if errorlevel 1 (
  echo [ERROR] Auto-Recovery failed. Please download the %PLAT_KEY% package from GitHub Releases.
  pause
  exit /b 1
)
if exist "%TARGET_EXE%" (
  echo [PhotoOrganizerAI] Launching recovered %OS_ARCH% edition...
  start "" "%TARGET_EXE%"
  exit /b 0
)
echo [PhotoOrganizerAI] Extracted package to dist\. Please open the executable inside dist\.
pause
exit /b 0