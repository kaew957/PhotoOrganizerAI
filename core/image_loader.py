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
LIVE_PHOTO_STILL_EXTENSIONS = (".heic", ".heif", ".jpg", ".jpeg")
LIVE_PHOTO_VIDEO_EXTENSIONS = (".mov", ".mp4")

_HEIF_REGISTERED = False
_HEIF_AVAILABLE = False


def register_heif_support() -> bool:
    """Register pillow-heif opener with Pillow once (safe no-op if not installed)."""
    global _HEIF_REGISTERED, _HEIF_AVAILABLE
    if _HEIF_REGISTERED:
        return _HEIF_AVAILABLE
    _HEIF_REGISTERED = True
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        _HEIF_AVAILABLE = True
    except Exception:
        _HEIF_AVAILABLE = False
    return _HEIF_AVAILABLE


# Auto-register on import so any PIL.Image.open() in the codebase gains HEIC support
register_heif_support()


def is_heif_path(path: Path | str) -> bool:
    return Path(path).suffix.lower() in HEIF_EXTENSIONS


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
    """Open any supported photo (including Apple .HEIC/.HEIF) as a PIL Image."""
    register_heif_support()
    p = Path(image_path)
    try:
        return Image.open(p)
    except Exception:
        if is_heif_path(p):
            fallback = _decode_heif_via_cli(p)
            if fallback is not None:
                return fallback
        raise


def load_cv2_bgr(image_path: Path | str) -> Optional[np.ndarray]:
    """Unicode-safe OpenCV BGR image loader with seamless Apple .HEIC/.HEIF decoding."""
    p = Path(image_path)
    # OpenCV imdecode does not natively decode HEIC/HEIF — go straight through PIL/pillow-heif
    if not is_heif_path(p):
        try:
            data = np.fromfile(str(p), dtype=np.uint8)
            if data.size > 0:
                bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
                if bgr is not None:
                    return bgr
        except Exception:
            pass

    # Fallback / HEIC path: decode via Pillow (+ pillow-heif or ffmpeg fallback) -> BGR ndarray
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
