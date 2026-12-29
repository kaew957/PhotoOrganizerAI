"""Image scanner and EXIF timestamp extractor with optional SQLite cache & pause support."""

from __future__ import annotations

import mimetypes
import os
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from PIL import ExifTags, Image

import config
from core.image_loader import open_pil_image
from core.models import PhotoRecord

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

_EXCLUDED_VIDEO_EXT_SET = frozenset(ext.lower() for ext in config.EXCLUDED_VIDEO_EXTENSIONS)
_DEFAULT_IMAGE_EXT_SET = frozenset(ext.lower() for ext in config.SUPPORTED_EXTENSIONS) - _EXCLUDED_VIDEO_EXT_SET
_SCREENSHOT_DIR_NAMES = frozenset({
    "screenshots", "screenshot", "screen_shot", "screen captures",
    "screenrecord", "screen_record", "ภาพหน้าจอ", "สกรีนช็อต",
})
_SCREENSHOT_NAME_KEYWORDS = (
    "screenshot", "screen_shot", "screen-shot",
    "screenrecord", "screen_record", "ภาพหน้าจอ", "สกรีนช็อต",
)
_RENAMED_IMG_PREFIX_RE = re.compile(r"^(?:img|pxl|photo)[_-]?\d{8}", re.IGNORECASE)
_COMMON_SCREEN_SHORT_SIDES = frozenset({
    480, 540, 640, 720, 750, 828, 900, 1080, 1125, 1170, 1179,
    1200, 1220, 1242, 1280, 1284, 1290, 1320, 1440, 1600, 2160,
})
_EXIF_CAMERA_TAGS = (271, 272, 33434, 33437, 34855, 37386)  # Make, Model, ExposureTime, FNumber, ISO, FocalLength
_EXIF_SOFTWARE_TAGS = (305, 270, 37510)  # Software, ImageDescription, UserComment


def is_excluded_screenshot_file(name_or_path: Path | str) -> bool:
    """Return True if filename or parent directory indicates a screenshot or screen capture."""
    name_str = str(name_or_path or "").strip()
    if not name_str:
        return False
    p = Path(name_str)
    fn_low = p.name.lower()
    if any(k in fn_low for k in _SCREENSHOT_NAME_KEYWORDS):
        return True
    try:
        parts_low = {part.lower() for part in p.parts[:-1]}
        if parts_low & _SCREENSHOT_DIR_NAMES:
            return True
    except Exception:
        pass
    return False


def is_screenshot_by_metadata(
    name_or_path: Path | str,
    width: int = 0,
    height: int = 0,
    exif: Optional[dict] = None,
    timestamp_source: str = "",
) -> bool:
    """Detect screenshots even when renamed to IMG_YYYYMMDD_* using screen aspect ratio & EXIF metadata."""
    if is_excluded_screenshot_file(name_or_path):
        return True
    name_str = str(name_or_path or "").strip()
    if not name_str:
        return False
    p = Path(name_str)
    fn = p.name
    suffix = p.suffix.lower()

    has_camera_exif = False
    exif_map = exif
    if exif_map is None and p.is_file():
        try:
            with open_pil_image(p) as im:
                if width <= 0 or height <= 0:
                    width, height = im.size
                raw_exif = im.getexif()
                if raw_exif:
                    exif_map = dict(raw_exif)
                    try:
                        sub = raw_exif.get_ifd(_EXIF_IFD_POINTER)
                        if sub:
                            exif_map.update(sub)
                    except Exception:
                        pass
        except Exception:
            exif_map = None

    if exif_map:
        for tag in _EXIF_SOFTWARE_TAGS:
            val = exif_map.get(tag)
            if val:
                v_low = str(val).lower()
                if any(k in v_low for k in ("screenshot", "screencap", "screen_shot", "systemui", "snip", "ภาพหน้าจอ")):
                    return True
        for tag in _EXIF_CAMERA_TAGS:
            val = exif_map.get(tag)
            if val is not None and str(val).strip() not in ("", "0", "0.0"):
                has_camera_exif = True
                break
        if has_camera_exif:
            return False

    if exif_map is None and str(timestamp_source or "").lower() == "exif":
        # Cached row had EXIF timestamp; only flag if dimensions are unmistakable tall phone screen & renamed
        pass

    if width > 0 and height > 0:
        long_side = max(int(width), int(height))
        short_side = min(int(width), int(height))
        if short_side > 0:
            aspect = long_side / float(short_side)
            is_renamed_img = bool(_RENAMED_IMG_PREFIX_RE.match(fn))
            is_screen_width = short_side in _COMMON_SCREEN_SHORT_SIDES
            # Modern phone screenshots: 16:9 (1.778) to 22:9 (2.444) without camera EXIF
            if aspect >= 1.72 and (is_renamed_img or is_screen_width or suffix == ".png"):
                return True
            if suffix == ".png" and is_screen_width and aspect >= 1.55:
                return True
    return False


def is_video_mime(mime_type: Optional[str]) -> bool:
    """Return True if a MIME type string starts with 'video/'."""
    if not mime_type:
        return False
    normalized = str(mime_type).split(";", 1)[0].strip().lower()
    return normalized.startswith("video/")


def is_excluded_video_file(name_or_path: Path | str, mime_type: Optional[str] = None) -> bool:
    """Return True if filename/path is a video extension or has a video/* MIME type."""
    if is_video_mime(mime_type):
        return True
    name_str = str(name_or_path or "").strip()
    if not name_str:
        return False
    suffix = Path(name_str).suffix.lower()
    if suffix in _EXCLUDED_VIDEO_EXT_SET:
        return True
    guessed_mime, _ = mimetypes.guess_type(name_str)
    if is_video_mime(guessed_mime):
        return True
    return False


def is_supported_image_file(
    name_or_path: Path | str,
    mime_type: Optional[str] = None,
    supported_extensions: Optional[tuple[str, ...] | set[str] | frozenset[str]] = None,
) -> bool:
    """Recursive Image-Only Filter: allow supported image types, strictly exclude videos & screenshots."""
    name_str = str(name_or_path or "").strip()
    if not name_str:
        return False
    if is_excluded_video_file(name_str, mime_type=mime_type):
        return False
    if is_excluded_screenshot_file(name_str):
        return False
    suffix = Path(name_str).suffix.lower()
    if not suffix:
        return False
    if supported_extensions is None:
        ext_set = _DEFAULT_IMAGE_EXT_SET
    else:
        ext_set = {ext.lower() for ext in supported_extensions} - _EXCLUDED_VIDEO_EXT_SET
    return suffix in ext_set

# Standard EXIF tag IDs for capture time (in priority order)
_EXIF_DATETIME_TAGS = (
    36867,  # DateTimeOriginal
    36868,  # DateTimeDigitized
    306,    # DateTime
)

# EXIF SubIFD pointer tag ID (0x8769)
_EXIF_IFD_POINTER = 34665


def _parse_exif_datetime(raw_value: object) -> Optional[datetime]:
    """Parse common EXIF datetime strings into a datetime object."""
    if not raw_value:
        return None
    if isinstance(raw_value, bytes):
        raw_value = raw_value.decode("utf-8", errors="ignore")
    text = str(raw_value).strip().rstrip("\x00")
    if not text or text.startswith("0000:00:00"):
        return None

    for fmt in (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y:%m:%d %H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def extract_capture_info(image_path: Path) -> tuple[datetime, str, int, int]:
    """Read capture timestamp from EXIF (or fallback to mtime) and image dimensions."""
    width = 0
    height = 0
    captured_at: Optional[datetime] = None

    try:
        with open_pil_image(image_path) as img:
            width, height = img.size
            exif = img.getexif()
            if exif:
                sub_ifd = exif.get_ifd(_EXIF_IFD_POINTER) if hasattr(exif, "get_ifd") else {}
                for tag_id in _EXIF_DATETIME_TAGS:
                    val = None
                    if isinstance(sub_ifd, dict) and tag_id in sub_ifd:
                        val = sub_ifd.get(tag_id)
                    elif tag_id in exif:
                        val = exif.get(tag_id)
                    parsed = _parse_exif_datetime(val)
                    if parsed is not None:
                        captured_at = parsed
                        break

                if captured_at is None:
                    tag_names = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                    for key in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                        parsed = _parse_exif_datetime(tag_names.get(key))
                        if parsed is not None:
                            captured_at = parsed
                            break
    except Exception:
        pass

    if captured_at is not None:
        return captured_at, "exif", width, height

    try:
        mtime = image_path.stat().st_mtime
        return datetime.fromtimestamp(mtime), "mtime", width, height
    except (OSError, OverflowError, ValueError):
        return datetime.now(), "fallback", width, height


_SCAN_FILE_TIMEOUT_SEC = 10.0
_SCAN_TIMEOUT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ScanFileIO")


def _extract_capture_info_guarded(img_path: Path, timeout_s: float = _SCAN_FILE_TIMEOUT_SEC) -> tuple[datetime, str, int, int]:
    """Run extract_capture_info with a per-file timeout and exception guard."""
    fut = _SCAN_TIMEOUT_POOL.submit(extract_capture_info, img_path)
    try:
        return fut.result(timeout=timeout_s)
    except (FuturesTimeoutError, Exception):
        fut.cancel()
        try:
            mtime = datetime.fromtimestamp(img_path.stat().st_mtime)
        except OSError:
            mtime = datetime.now()
        return mtime, "fallback", 0, 0


def scan_photos(
    input_dir: Path | str,
    output_dir: Optional[Path | str] = None,
    supported_extensions: tuple[str, ...] = config.SUPPORTED_EXTENSIONS,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    pause_check: Optional[Callable[[], bool]] = None,
    cache_manager: Optional["CacheManager"] = None,
) -> list[PhotoRecord]:
    """Recursively scan input_dir for supported images and sort by capture time."""
    input_root = Path(input_dir).resolve()
    output_root = Path(output_dir).resolve() if output_dir else None

    if not input_root.exists() or not input_root.is_dir():
        raise FileNotFoundError(f"Input directory not found: {input_root}")

    ext_set = {ext.lower() for ext in supported_extensions} - _EXCLUDED_VIDEO_EXT_SET
    image_paths: list[Path] = []

    for dirpath, dirnames, filenames in os.walk(input_root, followlinks=False):
        if cancel_check and cancel_check():
            return []
        if pause_check and pause_check():
            return []

        cur_dir = Path(dirpath)
        # Prune symlinked directories and output_root so we never traverse them
        pruned_dirs: list[str] = []
        for dname in dirnames:
            if dname.lower() == config.OUTPUT_SUBDIR_NAME.lower():
                continue  # never rescan our own output folder
            if dname.lower() in _SCREENSHOT_DIR_NAMES:
                continue  # never scan screenshot folders
            sub = cur_dir / dname
            try:
                if sub.is_symlink():
                    continue
                resolved_sub = sub.resolve()
                resolved_sub.relative_to(input_root)
                if output_root is not None:
                    try:
                        resolved_sub.relative_to(output_root)
                        continue
                    except ValueError:
                        pass
            except (OSError, ValueError):
                continue
            pruned_dirs.append(dname)
        dirnames[:] = pruned_dirs

        for fname in filenames:
            if cancel_check and cancel_check():
                return []
            if pause_check and pause_check():
                return []
            path = cur_dir / fname
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                resolved_path = path.resolve()
                resolved_path.relative_to(input_root)
            except (OSError, ValueError):
                continue
            if output_root is not None:
                try:
                    resolved_path.relative_to(output_root)
                    continue
                except ValueError:
                    pass
            if is_supported_image_file(path, supported_extensions=ext_set):
                image_paths.append(path)

    total = len(image_paths)
    records: list[PhotoRecord] = []

    for idx, img_path in enumerate(image_paths, start=1):
        if cancel_check and cancel_check():
            break
        if pause_check and pause_check():
            break

        try:
            st = img_path.stat()
            file_size = int(st.st_size)
            mtime_ns = int(st.st_mtime_ns)
        except OSError:
            continue

        cached_row = (
            cache_manager.get_cached_photo_row(input_root, img_path, file_size, mtime_ns)
            if cache_manager is not None
            else None
        )

        if cached_row is not None and cached_row.get("captured_at"):
            try:
                captured_at = datetime.fromisoformat(str(cached_row["captured_at"]))
                source = str(cached_row.get("timestamp_source") or "exif")
                width = int(cached_row.get("width") or 0)
                height = int(cached_row.get("height") or 0)
                gps_lat = cached_row.get("gps_lat")
                gps_lon = cached_row.get("gps_lon")
                loc_name = str(cached_row.get("location_name") or "").strip()
                if gps_lat is None or gps_lon is None or not loc_name:
                    try:
                        from core.smart_organizer import (
                            DEFAULT_UNKNOWN_LOCATION,
                            extract_exif_gps,
                            reverse_geocode_location,
                        )
                        if gps_lat is None or gps_lon is None:
                            coords = extract_exif_gps(img_path)
                            if coords is not None:
                                gps_lat, gps_lon = coords
                        if (gps_lat is not None and gps_lon is not None) and not loc_name:
                            resolved = reverse_geocode_location(
                                float(gps_lat),
                                float(gps_lon),
                                cache_manager=cache_manager,
                                allow_network=False,
                            )
                            if resolved and resolved != DEFAULT_UNKNOWN_LOCATION:
                                loc_name = resolved
                        if cache_manager is not None and (gps_lat is not None or loc_name):
                            cache_manager.save_photo_metadata_tags(
                                input_root,
                                img_path,
                                gps_lat=float(gps_lat) if gps_lat is not None else None,
                                gps_lon=float(gps_lon) if gps_lon is not None else None,
                                location_name=loc_name,
                            )
                    except Exception:
                        pass
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=captured_at,
                    timestamp_source=source,
                    width=width,
                    height=height,
                    file_size=file_size,
                    mtime_ns=mtime_ns,
                    gps_lat=float(gps_lat) if gps_lat is not None else None,
                    gps_lon=float(gps_lon) if gps_lon is not None else None,
                    location_name=loc_name,
                )
            except Exception:
                captured_at, source, width, height = _extract_capture_info_guarded(img_path)
                gps_lat, gps_lon, loc_name = None, None, ""
                try:
                    from core.smart_organizer import (
                        DEFAULT_UNKNOWN_LOCATION,
                        extract_exif_gps,
                        reverse_geocode_location,
                    )
                    coords = extract_exif_gps(img_path)
                    if coords is not None:
                        gps_lat, gps_lon = coords
                        resolved = reverse_geocode_location(
                            float(gps_lat),
                            float(gps_lon),
                            cache_manager=cache_manager,
                            allow_network=False,
                        )
                        if resolved and resolved != DEFAULT_UNKNOWN_LOCATION:
                            loc_name = resolved
                except Exception:
                    pass
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=captured_at,
                    timestamp_source=source,
                    width=width,
                    height=height,
                    file_size=file_size,
                    mtime_ns=mtime_ns,
                    gps_lat=gps_lat,
                    gps_lon=gps_lon,
                    location_name=loc_name,
                )
                if cache_manager is not None:
                    cache_manager.upsert_scan_metadata(input_root, rec)
        else:
            try:
                captured_at, source, width, height = _extract_capture_info_guarded(img_path)
            except Exception:
                captured_at, source, width, height = datetime.now(), "fallback", 0, 0
            gps_lat, gps_lon, loc_name = None, None, ""
            try:
                from core.smart_organizer import (
                    DEFAULT_UNKNOWN_LOCATION,
                    extract_exif_gps,
                    reverse_geocode_location,
                )
                coords = extract_exif_gps(img_path)
                if coords is not None:
                    gps_lat, gps_lon = coords
                    resolved = reverse_geocode_location(
                        float(gps_lat),
                        float(gps_lon),
                        cache_manager=cache_manager,
                        allow_network=False,
                    )
                    if resolved and resolved != DEFAULT_UNKNOWN_LOCATION:
                        loc_name = resolved
            except Exception:
                pass
            rec = PhotoRecord(
                path=img_path,
                captured_at=captured_at,
                timestamp_source=source,
                width=width,
                height=height,
                file_size=file_size,
                mtime_ns=mtime_ns,
                gps_lat=gps_lat,
                gps_lon=gps_lon,
                location_name=loc_name,
            )
            if cache_manager is not None:
                cache_manager.upsert_scan_metadata(input_root, rec)

        if is_screenshot_by_metadata(img_path, width=rec.width, height=rec.height, timestamp_source=rec.timestamp_source):
            continue
        records.append(rec)
        if progress_callback:
            progress_callback(idx, total, f"Scanning EXIF ({idx}/{total}): {img_path.name}")

    records.sort(key=lambda r: (r.captured_at, r.path.name.lower()))
    return records
