@echo off
setlocal enabledelayedexpansion
echo ============================================================
echo  PhotoOrganizerAI - Build Windows 64-bit Full AI Edition
echo ============================================================

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 64-bit not found in PATH. Please install Python 3.10+ ^(64-bit^).
    exit /b 1
)

for /f "delims=" %%A in ('python -c "import platform; print(platform.architecture()[0])"') do set ARCH=%%A
echo Detected Python architecture: %ARCH%
if /I not "%ARCH%"=="64bit" (
    echo [ERROR] Expected 64-bit Python, but detected %ARCH%. Use build_win32.bat for 32-bit Python.
    exit /b 1
)

echo [1/3] Installing 64-bit Full AI dependencies...
python -m pip install --upgrade pip
python -m pip install -r requirements_win64.txt pyinstaller
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    exit /b 1
)

echo [2/3] Building PhotoOrganizerAI.exe (64-bit Full AI)...
python -m PyInstaller --noconfirm --clean PhotoOrganizerAI.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller 64-bit build failed.
    exit /b 1
)

echo [3/3] Done! Output: dist\PhotoOrganizerAI\PhotoOrganizerAI.exe
endlocal
