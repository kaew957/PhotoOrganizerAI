"""Default configuration for PhotoOrganizerAI."""

import os
import platform
import sys
from pathlib import Path

# Architecture & Edition detection (Windows 64-bit Full AI vs 32-bit Lite Mode)
ARCH_BITS: str = platform.architecture()[0]  # "64bit" or "32bit"
IS_32BIT: bool = (ARCH_BITS == "32bit")
ENABLE_HEAVY_AI_MODELS: bool = not IS_32BIT
RUNTIME_EDITION_LABEL: str = (
    "Windows 32-bit Lite Mode (OpenCV Fast)"
    if IS_32BIT
    else f"{ARCH_BITS} Full AI Mode (SigLIP + MUSIQ)"
)


def _resolve_frozen_base_dir() -> Path:
    """Return writable data dir: exe folder (Portable) or %LOCALAPPDATA% if read-only (e.g. Program Files)."""
    exe_dir = Path(sys.executable).resolve().parent
    probe = exe_dir / ".poai_write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return exe_dir
    except OSError:
        local_app = os.environ.get("LOCALAPPDATA")
        fallback = (Path(local_app) / "PhotoOrganizerAI") if local_app else (Path.home() / ".PhotoOrganizerAI")
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


# Project directories (PyInstaller-aware: writable user data lives next to the .exe
# or in %LOCALAPPDATA%\PhotoOrganizerAI when installed in read-only Program Files,
# while read-only bundled resources may live inside sys._MEIPASS)
if getattr(sys, "frozen", False):
    BASE_DIR = _resolve_frozen_base_dir()
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    BASE_DIR = Path(__file__).resolve().parent
    RESOURCE_DIR = BASE_DIR

_bundled_models = RESOURCE_DIR / "models"
_local_models = BASE_DIR / "models"
if (_local_models / "face_landmarker.task").is_file():
    MODELS_DIR = _local_models
elif (_bundled_models / "face_landmarker.task").is_file():
    MODELS_DIR = _bundled_models
else:
    MODELS_DIR = _local_models

CACHE_DB_PATH = BASE_DIR / "cache.db"
TRASH_DIR = BASE_DIR / "_Trash_30Days"
TRASH_RETENTION_DAYS = 30

# App version & auto-update sources
APP_VERSION_NAME = "1.8.1.05"
APP_VERSION_CODE = 105
MIN_COMPATIBLE_VERSION_CODE = 50
REINSTALL_NOTICE = (
    "อัปเดตจาก v1.8.0.50 ขึ้นไปติดตั้งทับได้ทันที ไม่ต้องถอนการติดตั้ง — เฉพาะเครื่องที่ใช้เวอร์ชันเก่ากว่า v1.8.0.50 เท่านั้นที่ต้องถอนการติดตั้ง 1 ครั้งก่อนติดตั้งใหม่\\n"
    "Updating from v1.8.0.50 or newer installs in-place without needing to uninstall; only legacy builds older than v1.8.0.50 must uninstall once before installing."
)
UPDATE_GITHUB_RELEASES_URL = "https://api.github.com/repos/kaew957/PhotoOrganizerAI/releases/latest"
UPDATE_GITHUB_MANIFEST_URL = "https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/update.json"
UPDATE_GITHUB_SOURCE_ZIP_URL = "https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip"
UPDATE_GITHUB_API_ZIPBALL_URL = "https://api.github.com/repos/kaew957/PhotoOrganizerAI/zipball/main"
UPDATE_REPO_URL = "https://github.com/kaew957/PhotoOrganizerAI/releases"

# Developer Feedback / Bug Report routing
FEEDBACK_DEVELOPER_EMAIL = os.environ.get("PHOTOAI_FEEDBACK_EMAIL", "kaew957@gmail.com")
FEEDBACK_WEBHOOK_URL = os.environ.get("PHOTOAI_FEEDBACK_WEBHOOK", "")

# Supported image extensions (lowercase, case-insensitive matching across all scanners)
SUPPORTED_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".jfif",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
    ".avif",
    ".jxl",
    ".raw",
    ".cr2",
    ".cr3",
    ".nef",
    ".arw",
    ".dng",
    ".orf",
    ".rw2",
    ".raf",
    ".srw",
)

# Strictly excluded video/clip extensions (never scanned as images)
EXCLUDED_VIDEO_EXTENSIONS = (
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".wmv",
    ".flv",
    ".webm",
    ".m4v",
    ".3gp",
    ".3g2",
    ".mpeg",
    ".mpg",
    ".ts",
    ".mts",
    ".m2ts",
    ".vob",
    ".ogv",
    ".rm",
    ".rmvb",
    ".asf",
)

# Blur & Eye detection defaults
DEFAULT_BLUR_THRESHOLD = 100.0
BLUR_THRESHOLD_MIN = 20.0
BLUR_THRESHOLD_MAX = 500.0

# Output folder is auto-bound as a sub-folder of the chosen Input folder
OUTPUT_SUBDIR_NAME = "_PhotoOrganizer_Output"

# Bokeh / portrait-DOF strictness: low = lenient guards, high = stricter bokeh sorting
BOKEH_SENSITIVITY_LEVELS = ("low", "medium", "high")
BOKEH_SENSITIVITY = "medium"
BOKEH_SENSITIVITY_MULT = {"low": 0.8, "medium": 1.0, "high": 1.25}

# Face & closed-eye detection thresholds
EYE_BLINK_BLENDSHAPE_THRESHOLD = 0.55  # MediaPipe FaceLandmarker eyeBlinkLeft/Right score (0..1)
EYE_AR_THRESHOLD = 0.21               # Fallback Eye Aspect Ratio threshold
FACE_DETECTION_MIN_CONFIDENCE = 0.5

# MediaPipe FaceLandmarker model download URL (official Google MediaPipe model)
FACE_LANDMARKER_MODEL_FILENAME = "face_landmarker.task"
FACE_LANDMARKER_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)

# Duplicate & Burst/Set grouping defaults
PHASH_HASH_SIZE = 8
PHASH_MAX_DISTANCE = 3                # Strict Hamming distance for near-duplicate detection
DUPLICATE_SIMILARITY_THRESHOLD = 0.96 # High visual/embedding cosine similarity for duplicates
DUPLICATE_MAX_ASPECT_RATIO_DIFF = 0.06 # Max 6% aspect ratio difference for duplicates
SIMILARITY_THRESHOLD = 0.90           # 90% cosine similarity for SigLIP set grouping
DEFAULT_SET_TIME_GAP_MINUTES = 20     # Default 20 minutes (15-30 min) between shots in a set
MAX_TIME_GAP_SECONDS = 1200.0         # Default 20 minutes (configurable) between consecutive shots in a set

# SigLIP model for semantic/visual grouping
SIGLIP_MODEL_NAME = "google/siglip-base-patch16-224"
SIGLIP_BATCH_SIZE = 8
SIGLIP_BATCH_SIZE_CPU = 1   # Per-file responsiveness for Pause & immediate SQLite checkpointing on CPU
SIGLIP_BATCH_SIZE_GPU = 8

# Output category folder names
FOLDER_BEST_PICKS = "1_Best_Picks"
FOLDER_REVIEW_SETS = "2_Review_Sets"
FOLDER_DUPLICATES = "3_Duplicates"
FOLDER_BLURRY_OR_CLOSED_EYES = "4_Blurry_or_ClosedEyes"

OUTPUT_FOLDERS = (
    FOLDER_BEST_PICKS,
    FOLDER_REVIEW_SETS,
    FOLDER_DUPLICATES,
    FOLDER_BLURRY_OR_CLOSED_EYES,
)

# Hybrid Best-Shot Selection weights (60% MUSIQ + 40% MediaPipe Face/Eye)
MUSIQ_WEIGHT = 0.60
MEDIAPIPE_FACE_EYE_WEIGHT = 0.40
CLOSED_EYES_PENALTY = 50.0

# File operation mode
DEFAULT_FILE_MODE = "copy"            # "copy" or "move"
