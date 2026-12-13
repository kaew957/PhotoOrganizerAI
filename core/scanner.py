"""Image scanner and EXIF timestamp extractor with optional SQLite cache & pause support."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from PIL import ExifTags, Image

import config
from core.image_loader import open_pil_image
from core.models import PhotoRecord

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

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

    ext_set = {ext.lower() for ext in supported_extensions}
    image_paths: list[Path] = []

    for path in input_root.rglob("*"):
        if cancel_check and cancel_check():
            return []
        if pause_check and pause_check():
            return []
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
        if path.suffix.lower() in ext_set:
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
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=captured_at,
                    timestamp_source=source,
                    width=width,
                    height=height,
                    file_size=file_size,
                    mtime_ns=mtime_ns,
                )
            except Exception:
                captured_at, source, width, height = extract_capture_info(img_path)
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=captured_at,
                    timestamp_source=source,
                    width=width,
                    height=height,
                    file_size=file_size,
                    mtime_ns=mtime_ns,
                )
                if cache_manager is not None:
                    cache_manager.upsert_scan_metadata(input_root, rec)
        else:
            try:
                captured_at, source, width, height = extract_capture_info(img_path)
            except Exception:
                captured_at, source, width, height = datetime.now(), "fallback", 0, 0
            rec = PhotoRecord(
                path=img_path,
                captured_at=captured_at,
                timestamp_source=source,
                width=width,
                height=height,
                file_size=file_size,
                mtime_ns=mtime_ns,
            )
            if cache_manager is not None:
                cache_manager.upsert_scan_metadata(input_root, rec)

        records.append(rec)
        if progress_callback:
            progress_callback(idx, total, f"Scanning EXIF ({idx}/{total}): {img_path.name}")

    records.sort(key=lambda r: (r.captured_at, r.path.name.lower()))
    return records
