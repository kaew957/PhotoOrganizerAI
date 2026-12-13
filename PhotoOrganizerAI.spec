# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PhotoOrganizerAI Windows Desktop App (.exe)."""

from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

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
    "sentencepiece",
    "safetensors",
    "tokenizers",
    "huggingface_hub",
    "scipy.fft",
    "scipy.fftpack",
    "scipy.ndimage",
]

# Project assets & bundled offline face landmarker model
model_file = PROJECT_ROOT / "models" / "face_landmarker.task"
if model_file.is_file():
    datas.append((str(model_file), "models"))

touch_icon = PROJECT_ROOT / "android-app" / "assets" / "apple-touch-icon.png"
if touch_icon.is_file():
    datas.append((str(touch_icon), "android-app/assets"))

update_json = PROJECT_ROOT / "update.json"
if update_json.is_file():
    datas.append((str(update_json), "."))

ico_file = PROJECT_ROOT / "PhotoOrganizerAI.ico"
if ico_file.is_file():
    datas.append((str(ico_file), "."))

# Collect native libraries and data for MediaPipe, OpenCV, Certifi, Transformers
for pkg in ("mediapipe", "certifi", "tzdata"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

for pkg in ("mediapipe", "cv2", "pillow_heif"):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

# Transformers lazy-loaded SigLIP & Auto classes
for mod in (
    "transformers.models.siglip",
    "transformers.models.auto",
    "mediapipe.tasks",
    "pillow_heif",
    "pyiqa",
):
    try:
        hiddenimports += collect_submodules(mod)
    except Exception:
        pass

# Package metadata required by transformers / huggingface_hub version checks
for dist_name in (
    "torch",
    "transformers",
    "huggingface_hub",
    "safetensors",
    "tokenizers",
    "sentencepiece",
    "tqdm",
    "regex",
    "packaging",
    "filelock",
    "numpy",
    "pillow",
    "scipy",
    "mediapipe",
    "ImageHash",
    "PyYAML",
    "fsspec",
):
    try:
        datas += copy_metadata(dist_name)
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
    name="PhotoOrganizerAI",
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
    name="PhotoOrganizerAI",
)
