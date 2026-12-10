"""Default configuration for PhotoOrganizerAI."""

from pathlib import Path

# Project directories
BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
CACHE_DB_PATH = BASE_DIR / "cache.db"
TRASH_DIR = BASE_DIR / "_Trash_30Days"
TRASH_RETENTION_DAYS = 30

# Supported image extensions (lowercase)
SUPPORTED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

# Blur & Eye detection defaults
DEFAULT_BLUR_THRESHOLD = 100.0
BLUR_THRESHOLD_MIN = 20.0
BLUR_THRESHOLD_MAX = 500.0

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
PHASH_MAX_DISTANCE = 5                # Max Hamming distance for duplicate detection
SIMILARITY_THRESHOLD = 0.90           # 90% cosine similarity for SigLIP set grouping
MAX_TIME_GAP_SECONDS = 10.0           # Max 10 seconds between consecutive shots in a set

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

# File operation mode
DEFAULT_FILE_MODE = "copy"            # "copy" or "move"
