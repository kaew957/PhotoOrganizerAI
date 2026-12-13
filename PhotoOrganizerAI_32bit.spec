# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PhotoOrganizerAI Universal 32-bit (x86) Windows App.

Targets BOTH 32-bit and 64-bit Windows from Windows 7 SP1 / 8 / 8.1 / 10 / 11
through future Windows versions (via WOW64 on 64-bit systems).
Uses fast OpenCV + NumPy + Pillow + ImageHash visual engine (no 64-bit-only PyTorch).
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

PROJECT_ROOT = Path(SPECPATH).resolve()

datas = []
binaries = []
hiddenimports = [
    "config",
    "web_app",
    "core",
    "core.best_picker",
    "core.blur_detector",
    "core.cache_manager",
    "core.image_loader",
    "core.models",
    "core.pipeline",
    "core.set_grouper",
    "core.trash_manager",
    "tkinter",
    "tkinter.filedialog",
    "PIL._tkinter_finder",
    "imagehash",
    "pywt",
    "scipy.fft",
    "scipy.fftpack",
    "scipy.ndimage",
]

touch_icon = PROJECT_ROOT / "android-app" / "assets" / "apple-touch-icon.png"
if touch_icon.is_file():
    datas.append((str(touch_icon), "android-app/assets"))

update_json = PROJECT_ROOT / "update.json"
if update_json.is_file():
    datas.append((str(update_json), "."))

ico_file = PROJECT_ROOT / "PhotoOrganizerAI.ico"
if ico_file.is_file():
    datas.append((str(ico_file), "."))

for pkg in ("certifi",):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

for pkg in ("cv2",):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

a = Analysis(
    [str(PROJECT_ROOT / "desktop_launcher.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch",
        "transformers",
        "mediapipe",
        "pyiqa",
        "matplotlib",
        "customtkinter",
        "pytest",
        "IPython",
        "jupyter",
        "notebook",
        "sphinx",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

manifest_file = PROJECT_ROOT / "PhotoOrganizerAI.manifest"
version_file = PROJECT_ROOT / "version_info.txt"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PhotoOrganizerAI_32bit",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ico_file) if ico_file.is_file() else None,
    manifest=str(manifest_file) if manifest_file.is_file() else None,
    version=str(version_file) if version_file.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PhotoOrganizerAI_32bit",
)
