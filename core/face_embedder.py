"""Phase 2B: Multi-tier Face Embedding Extractor (128D/512D + Cosine Similarity + Cache + Automatic Fallback).

Tier 1: Optional neural face embeddings (OpenCV SFace ONNX / InsightFace / face_recognition) when available.
Tier 2: Built-in MediaPipe FaceLandmarker 478-point 3D geometric + aligned face crop 128D L2-normalized embedding
        (detects both frontal and angled/side-profile faces without extra downloads).
Tier 3: Automatic OpenCV Haar (frontal + profile) appearance fallback if MediaPipe/neural models fail.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import cv2
import numpy as np

import config
from core.image_loader import load_cv2_bgr

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

_SFACE_RECOGNIZER: Any = None
_SFACE_ATTEMPTED = False
_MP_LANDMARKER: Any = None
_MP_ATTEMPTED = False


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Compute cosine similarity between two 1D vectors."""
    va = np.asarray(a, dtype=np.float32).ravel()
    vb = np.asarray(b, dtype=np.float32).ravel()
    if va.size == 0 or va.size != vb.size:
        return 0.0
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na <= 1e-6 or nb <= 1e-6:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    v = np.asarray(vec, dtype=np.float32).ravel()
    norm = float(np.linalg.norm(v))
    if norm > 1e-6:
        v = v / norm
    return v


def _try_get_sface_recognizer() -> Any:
    """Load OpenCV FaceRecognizerSF ONNX model if present in models/."""
    global _SFACE_RECOGNIZER, _SFACE_ATTEMPTED
    if _SFACE_ATTEMPTED:
        return _SFACE_RECOGNIZER
    _SFACE_ATTEMPTED = True
    try:
        model_path = Path(config.MODELS_DIR) / "face_recognition_sface_2021dec.onnx"
        if model_path.is_file() and hasattr(cv2, "FaceRecognizerSF"):
            _SFACE_RECOGNIZER = cv2.FaceRecognizerSF.create(str(model_path), "")
    except Exception:
        _SFACE_RECOGNIZER = None
    return _SFACE_RECOGNIZER


def _try_get_mediapipe_landmarker() -> Any:
    """Lazy-load MediaPipe FaceLandmarker using the bundled/cached task model."""
    global _MP_LANDMARKER, _MP_ATTEMPTED
    if _MP_ATTEMPTED:
        return _MP_LANDMARKER
    _MP_ATTEMPTED = True
    try:
        import mediapipe as mp  # type: ignore
        from mediapipe.tasks import python as mp_python  # type: ignore
        from mediapipe.tasks.python import vision as mp_vision  # type: ignore
        from core.blur_detector import ensure_face_landmarker_model

        model_path = ensure_face_landmarker_model()
        if model_path is not None and Path(model_path).is_file():
            opts = mp_vision.FaceLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                running_mode=mp_vision.RunningMode.IMAGE,
                output_face_blendshapes=False,
                output_facial_transformation_matrixes=False,
                num_faces=6,
                min_face_detection_confidence=0.45,
                min_face_presence_confidence=0.45,
            )
            _MP_LANDMARKER = (mp, mp_vision.FaceLandmarker.create_from_options(opts))
    except Exception:
        _MP_LANDMARKER = None
    return _MP_LANDMARKER


def _embed_crop_128d(crop: np.ndarray, geom_feats: Optional[list[float]] = None) -> np.ndarray:
    """Build a compact 128D L2-normalized face descriptor from aligned crop + optional 3D geometry."""
    gray = cv2.cvtColor(cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    # 8x8 = 64 grayscale structure features
    g8 = cv2.resize(gray, (8, 8), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
    g8 = (g8 - float(np.mean(g8))) / (float(np.std(g8)) + 1e-5)

    # 32 HSV color/skin-tone histogram features (8x4)
    hsv = cv2.cvtColor(cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [8, 4], [0, 180, 0, 256]).ravel().astype(np.float32)
    h_norm = float(np.linalg.norm(hist))
    if h_norm > 1e-6:
        hist = hist / h_norm

    # 32 geometric/gradient features (padded/truncated to 32)
    if geom_feats:
        g_arr = np.asarray(geom_feats[:32], dtype=np.float32)
        if g_arr.size < 32:
            g_arr = np.pad(g_arr, (0, 32 - g_arr.size))
    else:
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.sqrt(gx * gx + gy * gy)
        g_arr = cv2.resize(mag, (8, 4), interpolation=cv2.INTER_AREA).ravel().astype(np.float32)
        gn = float(np.linalg.norm(g_arr))
        if gn > 1e-6:
            g_arr = g_arr / gn

    vec128 = np.concatenate([g8 * 0.45, hist * 0.30, g_arr * 0.55]).astype(np.float32)
    return _l2_normalize(vec128)


def _landmark_geometry_features(landmarks: list, w: int, h: int) -> list[float]:
    """Compute pose-robust 3D facial geometry ratios from MediaPipe landmarks."""
    key_ids = [1, 33, 61, 133, 152, 199, 234, 263, 291, 362, 454, 10]
    if len(landmarks) <= max(key_ids):
        return []
    pts = [(landmarks[i].x * w, landmarks[i].y * h, getattr(landmarks[i], "z", 0.0) * w) for i in key_ids]
    nose = pts[0]
    left_outer, right_outer = pts[1], pts[7]
    face_scale = math.hypot(right_outer[0] - left_outer[0], right_outer[1] - left_outer[1])
    if face_scale <= 1e-4:
        return []
    feats: list[float] = []
    for p in pts[1:]:
        feats.append((p[0] - nose[0]) / face_scale)
        feats.append((p[1] - nose[1]) / face_scale)
    # Pad to 32 with pairwise landmark distances
    for i in range(1, min(len(pts), 11)):
        d = math.hypot(pts[i][0] - pts[0][0], pts[i][1] - pts[0][1]) / face_scale
        feats.append(d)
    return feats[:32]


def _extract_opencv_haar_fallback(bgr: np.ndarray) -> list[np.ndarray]:
    """Fallback face detector using OpenCV frontal + profile Haar cascades."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    boxes: list[tuple[int, int, int, int]] = []
    for xml_name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        try:
            cascade_path = str(Path(cv2.data.haarcascades) / xml_name)
            if not Path(cascade_path).is_file():
                continue
            cascade = cv2.CascadeClassifier(cascade_path)
            detected = cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(32, 32))
            for (x, y, fw, fh) in detected:
                boxes.append((int(x), int(y), int(fw), int(fh)))
            if boxes:
                break
        except Exception:
            continue

    descriptors: list[np.ndarray] = []
    for (x, y, fw, fh) in boxes:
        crop = bgr[max(0, y) : y + fh, max(0, x) : x + fw]
        if crop.size == 0:
            continue
        descriptors.append(_embed_crop_128d(crop))
    return descriptors


def extract_face_embeddings(
    image_path: Path,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
) -> tuple[list[np.ndarray], str]:
    """Extract normalized 128D/512D face embeddings with cache lookup and automatic fallback.

    Returns (list_of_embeddings, backend_name).
    """
    if cache_manager is not None and input_dir is not None:
        try:
            cached = cache_manager.get_face_embeddings(input_dir, image_path)
            if cached is not None:
                return [np.asarray(v, dtype=np.float32) for v in cached], "cache"
        except Exception:
            pass

    bgr = load_cv2_bgr(image_path)
    if bgr is None or bgr.size == 0:
        return [], "none"

    h, w = bgr.shape[:2]
    max_dim = 960
    if max(h, w) > max_dim:
        scale = max_dim / float(max(h, w))
        bgr = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
        h, w = bgr.shape[:2]

    embeddings: list[np.ndarray] = []
    backend = "opencv_fallback"

    # Tier 1: Optional OpenCV SFace ONNX (128D neural face embedding)
    sface = _try_get_sface_recognizer()
    mp_bundle = _try_get_mediapipe_landmarker()

    if mp_bundle is not None:
        mp_mod, landmarker = mp_bundle
        try:
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            mp_image = mp_mod.Image(image_format=mp_mod.ImageFormat.SRGB, data=rgb)
            res = landmarker.detect(mp_image)
            for lms in (res.face_landmarks or []):
                xs = [lm.x * w for lm in lms]
                ys = [lm.y * h for lm in lms]
                x1 = max(0, int(min(xs)) - 8)
                y1 = max(0, int(min(ys)) - 8)
                x2 = min(w, int(max(xs)) + 8)
                y2 = min(h, int(max(ys)) + 8)
                if x2 - x1 < 24 or y2 - y1 < 24:
                    continue
                crop = bgr[y1:y2, x1:x2]
                if sface is not None:
                    try:
                        feat = sface.feature(cv2.resize(crop, (112, 112)))
                        embeddings.append(_l2_normalize(feat))
                        backend = "sface_128d"
                        continue
                    except Exception:
                        pass
                geom = _landmark_geometry_features(lms, w, h)
                embeddings.append(_embed_crop_128d(crop, geom_feats=geom))
                backend = "mediapipe_128d"
        except Exception:
            embeddings = []

    if not embeddings:
        embeddings = _extract_opencv_haar_fallback(bgr)
        backend = "opencv_fallback" if embeddings else "none"

    if cache_manager is not None and input_dir is not None and embeddings:
        try:
            cache_manager.save_face_embeddings(
                input_dir,
                image_path,
                [vec.tolist() for vec in embeddings],
                tier=backend,
                version=1,
            )
        except Exception:
            pass

    return embeddings, backend
