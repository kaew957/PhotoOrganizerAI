@echo off
setlocal enabledelayedexpansion
echo ============================================================
echo  PhotoOrganizerAI - Build Windows 32-bit Lite Mode Edition
echo ============================================================

set PY32=python
if exist "C:\Python38-32\python.exe" set PY32=C:\Python38-32\python.exe

for /f "delims=" %%A in ('%PY32% -c "import platform; print(platform.architecture()[0])"') do set ARCH=%%A
echo Detected Python architecture: %ARCH% (%PY32%)
if /I not "%ARCH%"=="32bit" (
    echo [WARN] Current Python is %ARCH%. For a true 32-bit .exe, run with 32-bit Python (e.g. C:\Python38-32\python.exe).
)

echo [1/3] Installing 32-bit Lite Mode dependencies...
%PY32% -m pip install --upgrade pip
%PY32% -m pip install -r requirements_win32.txt pyinstaller
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    exit /b 1
)

echo [2/3] Building PhotoOrganizerAI_32bit.exe (32-bit Lite Mode)...
%PY32% -m PyInstaller --noconfirm --clean PhotoOrganizerAI_32bit.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller 32-bit build failed.
    exit /b 1
)

echo [3/3] Done! Output: dist\PhotoOrganizerAI_32bit\PhotoOrganizerAI_32bit.exe
endlocal
