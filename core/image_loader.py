"""Unified image loader supporting JPEG/PNG/WebP and Apple HEIC/HEIF + Live Photos companions."""

from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageOps

HEIF_EXTENSIONS = (".heic", ".heif")
RAW_EXTENSIONS = (".raw", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf", ".srw")
MODERN_EXTENSIONS = (".avif", ".jxl")
LIVE_PHOTO_STILL_EXTENSIONS = (".heic", ".heif", ".jpg", ".jpeg")
LIVE_PHOTO_VIDEO_EXTENSIONS = (".mov", ".mp4")

_HEIF_REGISTERED = False
_HEIF_AVAILABLE = False


def register_heif_support() -> bool:
    """Register pillow-heif / pillow-avif / pillow-jxl openers with Pillow once (safe no-op if not installed)."""
    global _HEIF_REGISTERED, _HEIF_AVAILABLE
    if _HEIF_REGISTERED:
        return _HEIF_AVAILABLE
    _HEIF_REGISTERED = True
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        if hasattr(pillow_heif, "register_avif_opener"):
            try:
                pillow_heif.register_avif_opener()
            except Exception:
                pass
        _HEIF_AVAILABLE = True
    except Exception:
        _HEIF_AVAILABLE = False
    try:
        import pillow_avif  # type: ignore  # noqa: F401
    except Exception:
        pass
    try:
        import pillow_jxl  # type: ignore  # noqa: F401
    except Exception:
        pass
    return _HEIF_AVAILABLE


# Auto-register on import so any PIL.Image.open() in the codebase gains HEIC/AVIF/JXL support
register_heif_support()


def is_heif_path(path: Path | str) -> bool:
    return Path(path).suffix.lower() in HEIF_EXTENSIONS


def is_raw_path(path: Path | str) -> bool:
    return Path(path).suffix.lower() in RAW_EXTENSIONS


def _decode_raw_via_rawpy(image_path: Path) -> Optional[Image.Image]:
    """Optional RAW camera file decoder via rawpy (returns embedded thumbnail or postprocessed RGB)."""
    try:
        import rawpy  # type: ignore

        with rawpy.imread(str(image_path)) as raw:
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    img = Image.open(io.BytesIO(thumb.data))
                    img.load()
                    return img
                if thumb.format == rawpy.ThumbFormat.BITMAP:
                    return Image.fromarray(thumb.data)
            except Exception:
                pass
            rgb = raw.postprocess(use_camera_wb=True, half_size=True)
            return Image.fromarray(rgb)
    except Exception:
        return None


def _decode_heif_via_cli(image_path: Path) -> Optional[Image.Image]:
    """Fallback HEIC decoder via ffmpeg when pillow-heif is unavailable (e.g. minimal builds)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(image_path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout:
            img = Image.open(io.BytesIO(proc.stdout))
            img.load()
            return img
    except Exception:
        pass
    return None


def open_pil_image(image_path: Path | str) -> Image.Image:
    """Open any supported photo (JPEG/PNG/WebP/GIF/HEIC/AVIF/JXL/RAW) as a PIL Image."""
    register_heif_support()
    p = Path(image_path)
    if is_raw_path(p):
        raw_img = _decode_raw_via_rawpy(p)
        if raw_img is not None:
            return raw_img
    try:
        return Image.open(p)
    except Exception:
        if is_heif_path(p) or p.suffix.lower() in MODERN_EXTENSIONS or is_raw_path(p):
            fallback = _decode_heif_via_cli(p)
            if fallback is not None:
                return fallback
        raise


def load_cv2_bgr(image_path: Path | str) -> Optional[np.ndarray]:
    """Unicode-safe OpenCV BGR image loader with seamless HEIC/AVIF/JXL/RAW decoding."""
    p = Path(image_path)
    # OpenCV imdecode does not natively decode HEIC/HEIF/AVIF/JXL/RAW — go straight through PIL/rawpy/ffmpeg
    if not is_heif_path(p) and not is_raw_path(p) and p.suffix.lower() not in MODERN_EXTENSIONS:
        try:
            data = np.fromfile(str(p), dtype=np.uint8)
            if data.size > 0:
                bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
                if bgr is not None:
                    return bgr
        except Exception:
            pass

    # Fallback / HEIC / RAW path: decode via Pillow (+ pillow-heif / rawpy / ffmpeg fallback) -> BGR ndarray
    try:
        with open_pil_image(p) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            rgb = np.asarray(img, dtype=np.uint8)
            if rgb.size == 0 or rgb.ndim != 3:
                return None
            return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def find_live_photo_companion(image_path: Path | str) -> Optional[Path]:
    """Find Apple Live Photo companion .MOV video sharing the exact same stem in the same folder."""
    p = Path(image_path)
    if p.suffix.lower() not in LIVE_PHOTO_STILL_EXTENSIONS:
        return None
    parent = p.parent
    if not parent.is_dir():
        return None
    stem_lower = p.stem.lower()
    # Direct case-exact checks first (fast path on case-insensitive & case-sensitive FS)
    for ext in (".MOV", ".mov"):
        cand = parent / f"{p.stem}{ext}"
        if cand.is_file():
            return cand
    # Case-insensitive scan fallback for Linux/Android filesystems
    try:
        for child in parent.iterdir():
            if child.is_file() and child.suffix.lower() == ".mov" and child.stem.lower() == stem_lower:
                return child
    except OSError:
        pass
    return None
