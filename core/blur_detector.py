"""Blur detection (OpenCV Laplacian Variance) and face/closed-eye detection (MediaPipe)."""

from __future__ import annotations

import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import numpy as np

import config
from core.models import PhotoRecord

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

# Standard 468/478-point MediaPipe FaceMesh eye contour indices for EAR fallback
_LEFT_EYE_IDX = (33, 160, 158, 133, 153, 144)
_RIGHT_EYE_IDX = (362, 385, 387, 263, 373, 380)


def _read_bgr_image(image_path: Path) -> Optional[np.ndarray]:
    """Read an image via NumPy + imdecode so non-ASCII Windows paths work reliably."""
    try:
        data = np.fromfile(str(image_path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _resize_for_analysis(image: np.ndarray, max_dim: int = 1280) -> np.ndarray:
    """Downscale large images so Laplacian variance and face detection are fast & consistent."""
    h, w = image.shape[:2]
    if max(h, w) <= max_dim:
        return image
    scale = max_dim / float(max(h, w))
    return cv2.resize(
        image,
        (max(1, int(w * scale)), max(1, int(h * scale))),
        interpolation=cv2.INTER_AREA,
    )


def compute_laplacian_variance(bgr_image: np.ndarray) -> float:
    """Calculate focus/sharpness metric using the variance of the Laplacian."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _compute_ear(landmarks: list, indices: tuple[int, int, int, int, int, int], w: int, h: int) -> float:
    """Compute Eye Aspect Ratio (EAR) from 6 eye landmarks."""
    pts = [np.array([landmarks[i].x * w, landmarks[i].y * h], dtype=np.float64) for i in indices]
    v1 = np.linalg.norm(pts[1] - pts[5])
    v2 = np.linalg.norm(pts[2] - pts[4])
    horiz = np.linalg.norm(pts[0] - pts[3])
    if horiz <= 1e-6:
        return 1.0
    return float((v1 + v2) / (2.0 * horiz))


def ensure_face_landmarker_model(
    status_callback: Optional[Callable[[str], None]] = None,
) -> Optional[Path]:
    """Ensure the official MediaPipe face_landmarker.task model is downloaded locally."""
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    model_path = config.MODELS_DIR / config.FACE_LANDMARKER_MODEL_FILENAME
    if model_path.exists() and model_path.stat().st_size > 100_000:
        return model_path

    if status_callback:
        status_callback("Downloading MediaPipe FaceLandmarker model...")
    try:
        tmp_path = model_path.with_suffix(".tmp")
        urllib.request.urlretrieve(config.FACE_LANDMARKER_MODEL_URL, str(tmp_path))
        tmp_path.replace(model_path)
        return model_path
    except Exception:
        return None


class BlurAndEyeDetector:
    """Detects blurry photos (OpenCV) and closed eyes on faces (MediaPipe)."""

    def __init__(
        self,
        blur_threshold: float = config.DEFAULT_BLUR_THRESHOLD,
        blink_threshold: float = config.EYE_BLINK_BLENDSHAPE_THRESHOLD,
        ear_threshold: float = config.EYE_AR_THRESHOLD,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.blur_threshold = float(blur_threshold)
        self.blink_threshold = float(blink_threshold)
        self.ear_threshold = float(ear_threshold)

        self._mp = None
        self._backend = "none"
        self._landmarker = None
        self._face_mesh = None
        self._init_mediapipe(status_callback=status_callback)

    def _init_mediapipe(self, status_callback: Optional[Callable[[str], None]] = None) -> None:
        """Initialize MediaPipe Tasks FaceLandmarker (preferred in MP 0.10+/1.x) or legacy FaceMesh."""
        try:
            import mediapipe as mp

            self._mp = mp
        except Exception:
            self._backend = "none"
            return

        # 1. Preferred modern MediaPipe Tasks API (supports blendshapes for eyeBlinkLeft/Right)
        try:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            model_path = ensure_face_landmarker_model(status_callback=status_callback)
            if model_path is not None:
                options = mp_vision.FaceLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                    running_mode=mp_vision.RunningMode.IMAGE,
                    output_face_blendshapes=True,
                    output_facial_transformation_matrixes=False,
                    num_faces=5,
                    min_face_detection_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                    min_face_presence_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                )
                self._landmarker = mp_vision.FaceLandmarker.create_from_options(options)
                self._backend = "tasks"
                return
        except Exception:
            self._landmarker = None

        # 2. Fallback to legacy mp.solutions.face_mesh (older MediaPipe <= 0.10.21)
        try:
            if hasattr(self._mp, "solutions") and hasattr(self._mp.solutions, "face_mesh"):
                self._face_mesh = self._mp.solutions.face_mesh.FaceMesh(
                    static_image_mode=True,
                    max_num_faces=5,
                    refine_landmarks=True,
                    min_detection_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                )
                self._backend = "solutions"
                return
        except Exception:
            self._face_mesh = None

        self._backend = "none"

    def close(self) -> None:
        """Release underlying MediaPipe resources."""
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        if self._face_mesh is not None:
            try:
                self._face_mesh.close()
            except Exception:
                pass
            self._face_mesh = None

    def __enter__(self) -> "BlurAndEyeDetector":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _analyze_faces(
        self,
        bgr_image: np.ndarray,
    ) -> tuple[int, bool, Optional[float], Optional[float]]:
        """Run MediaPipe face & eye analysis."""
        if self._backend == "none":
            return 0, False, None, None

        rgb = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB)
        h, w = bgr_image.shape[:2]

        face_landmarks_list = []
        blendshapes_list = []

        if self._backend == "tasks" and self._landmarker is not None:
            try:
                mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
                result = self._landmarker.detect(mp_image)
                face_landmarks_list = list(result.face_landmarks or [])
                blendshapes_list = list(result.face_blendshapes or [])
            except Exception:
                return 0, False, None, None

        elif self._backend == "solutions" and self._face_mesh is not None:
            try:
                result = self._face_mesh.process(rgb)
                if result.multi_face_landmarks:
                    face_landmarks_list = [fl.landmark for fl in result.multi_face_landmarks]
            except Exception:
                return 0, False, None, None

        faces_detected = len(face_landmarks_list)
        if faces_detected == 0:
            return 0, False, None, None

        any_eyes_closed = False
        max_blink_score: Optional[float] = None
        face_sharpness_values: list[float] = []

        for idx, landmarks in enumerate(face_landmarks_list):
            xs = [lm.x * w for lm in landmarks]
            ys = [lm.y * h for lm in landmarks]
            x1 = max(0, int(min(xs)) - 10)
            y1 = max(0, int(min(ys)) - 10)
            x2 = min(w, int(max(xs)) + 10)
            y2 = min(h, int(max(ys)) + 10)
            if x2 - x1 >= 24 and y2 - y1 >= 24:
                face_crop = bgr_image[y1:y2, x1:x2]
                face_sharpness_values.append(compute_laplacian_variance(face_crop))

            face_closed = False
            blink_val: Optional[float] = None

            if idx < len(blendshapes_list) and blendshapes_list[idx]:
                scores = {cat.category_name: float(cat.score) for cat in blendshapes_list[idx]}
                if "eyeBlinkLeft" in scores and "eyeBlinkRight" in scores:
                    left_b = scores["eyeBlinkLeft"]
                    right_b = scores["eyeBlinkRight"]
                    blink_val = min(left_b, right_b)
                    if blink_val >= self.blink_threshold:
                        face_closed = True

            if blink_val is None and len(landmarks) > max(_LEFT_EYE_IDX + _RIGHT_EYE_IDX):
                left_ear = _compute_ear(landmarks, _LEFT_EYE_IDX, w, h)
                right_ear = _compute_ear(landmarks, _RIGHT_EYE_IDX, w, h)
                avg_ear = (left_ear + right_ear) / 2.0
                blink_val = max(0.0, min(1.0, 1.0 - (avg_ear / 0.35)))
                if max(left_ear, right_ear) < self.ear_threshold:
                    face_closed = True

            if blink_val is not None:
                max_blink_score = blink_val if max_blink_score is None else max(max_blink_score, blink_val)
            if face_closed:
                any_eyes_closed = True

        best_face_lap = max(face_sharpness_values) if face_sharpness_values else None
        return faces_detected, any_eyes_closed, max_blink_score, best_face_lap

    def _apply_thresholds(self, record: PhotoRecord) -> PhotoRecord:
        """Apply blur & closed-eye thresholds to already-computed measurements."""
        reasons: list[str] = []
        if record.effective_sharpness < self.blur_threshold:
            record.is_blurry = True
            reasons.append(f"Blurry (sharpness {record.effective_sharpness:.1f} < {self.blur_threshold:.1f})")
        else:
            record.is_blurry = False

        if record.eyes_closed:
            reasons.append("Closed eyes detected")

        record.is_blurry_or_closed_eyes = record.is_blurry or record.eyes_closed
        record.reject_reason = "; ".join(reasons)
        if record.is_blurry_or_closed_eyes:
            record.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
        elif record.category == config.FOLDER_BLURRY_OR_CLOSED_EYES:
            record.category = ""
        return record

    def analyze_photo(self, record: PhotoRecord) -> PhotoRecord:
        """Analyze a single PhotoRecord for blur and closed eyes."""
        bgr = _read_bgr_image(record.path)
        if bgr is None:
            record.is_blurry = True
            record.is_blurry_or_closed_eyes = True
            record.reject_reason = "Unreadable image"
            record.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            return record

        resized = _resize_for_analysis(bgr, max_dim=1280)
        full_lap = compute_laplacian_variance(resized)
        faces_detected, eyes_closed, blink_score, face_lap = self._analyze_faces(resized)

        record.laplacian_var = round(full_lap, 2)
        record.face_laplacian_var = round(face_lap, 2) if face_lap is not None else None
        effective = max(full_lap, face_lap) if face_lap is not None else full_lap
        record.effective_sharpness = round(effective, 2)
        record.faces_detected = faces_detected
        record.eyes_closed = eyes_closed
        record.eye_blink_score = round(blink_score, 3) if blink_score is not None else None
        record.blur_cached = False

        return self._apply_thresholds(record)

    def _hydrate_from_cache(self, record: PhotoRecord, cached_row: dict) -> PhotoRecord:
        """Populate blur/eye measurements from SQLite cache and evaluate current threshold."""
        record.laplacian_var = float(cached_row.get("laplacian_var") or 0.0)
        face_lap = cached_row.get("face_laplacian_var")
        record.face_laplacian_var = float(face_lap) if face_lap is not None else None
        record.effective_sharpness = float(cached_row.get("effective_sharpness") or record.laplacian_var)
        record.faces_detected = int(cached_row.get("faces_detected") or 0)
        record.eyes_closed = bool(cached_row.get("eyes_closed") or 0)
        blink = cached_row.get("eye_blink_score")
        record.eye_blink_score = float(blink) if blink is not None else None
        record.blur_cached = True
        return self._apply_thresholds(record)

    def analyze_batch(
        self,
        records: list[PhotoRecord],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        pause_check: Optional[Callable[[], bool]] = None,
        cache_manager: Optional["CacheManager"] = None,
        input_dir: Optional[Path | str] = None,
        on_item_classified: Optional[Callable[[PhotoRecord], None]] = None,
    ) -> tuple[list[PhotoRecord], list[PhotoRecord]]:
        """Analyze all photos, returning (valid_photos, blurry_or_closed_eye_photos)."""
        valid: list[PhotoRecord] = []
        rejected: list[PhotoRecord] = []
        total = len(records)

        for idx, rec in enumerate(records, start=1):
            if pause_check and pause_check():
                break
            if cancel_check and cancel_check():
                break

            cached_row = None
            if cache_manager is not None and input_dir is not None and rec.file_size > 0:
                cached_row = cache_manager.get_cached_photo_row(
                    input_dir, rec.path, rec.file_size, rec.mtime_ns
                )

            if cached_row is not None and int(cached_row.get("blur_done") or 0) == 1:
                self._hydrate_from_cache(rec, cached_row)
                tag = "[Cached] "
            else:
                self.analyze_photo(rec)
                if cache_manager is not None and input_dir is not None:
                    cache_manager.save_blur_result(input_dir, rec)
                tag = ""

            if rec.is_blurry_or_closed_eyes:
                rejected.append(rec)
                if on_item_classified:
                    on_item_classified(rec)
            else:
                valid.append(rec)

            if progress_callback:
                progress_callback(
                    idx,
                    max(1, total),
                    f"{tag}Blur & Eye check ({idx}/{total}): {rec.path.name}",
                )

            # Check pause right after finishing & committing current file
            if pause_check and pause_check():
                break
            if cancel_check and cancel_check():
                break

        return valid, rejected
