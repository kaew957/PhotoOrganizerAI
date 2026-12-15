"""File organizer for copying or moving categorized photos into the 4 output folders."""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import config
from core.image_loader import find_live_photo_companion
from core.models import PhotoRecord, PipelineResult

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

VALID_GROUPING_MODES = ("flat", "date", "month", "trip")


def normalize_grouping_mode(mode: Optional[str]) -> str:
    """Normalize export folder grouping mode to one of flat, date, month, trip."""
    m = (mode or "flat").strip().lower()
    return m if m in VALID_GROUPING_MODES else "flat"


def compute_trip_groups(
    records: list[PhotoRecord],
    gap_hours: float = 24.0,
) -> dict[str, str]:
    """Group photos chronologically into Trip/Event folder names based on EXIF capture time gaps."""
    if not records:
        return {}
    gap_seconds = max(3600.0, float(gap_hours) * 3600.0)
    sorted_recs = sorted(
        records,
        key=lambda r: (r.captured_at or datetime.fromtimestamp(0), str(r.path)),
    )
    trips: list[list[PhotoRecord]] = []
    for rec in sorted_recs:
        if not trips:
            trips.append([rec])
            continue
        prev = trips[-1][-1]
        dt_prev = prev.captured_at or datetime.fromtimestamp(0)
        dt_cur = rec.captured_at or datetime.fromtimestamp(0)
        if abs((dt_cur - dt_prev).total_seconds()) > gap_seconds:
            trips.append([rec])
        else:
            trips[-1].append(rec)

    trip_map: dict[str, str] = {}
    for idx, group in enumerate(trips, start=1):
        start_d = (group[0].captured_at or datetime.fromtimestamp(0)).strftime("%Y-%m-%d")
        end_d = (group[-1].captured_at or datetime.fromtimestamp(0)).strftime("%Y-%m-%d")
        label = f"Trip_{idx:03d}_{start_d}" if start_d == end_d else f"Trip_{idx:03d}_{start_d}_to_{end_d}"
        for rec in group:
            try:
                key = os.path.normcase(str(rec.path.resolve()))
            except Exception:
                key = os.path.normcase(str(rec.path))
            trip_map[key] = label
    return trip_map


def resolve_export_subdir(
    base_dir: Path,
    rec: PhotoRecord,
    grouping_mode: str = "flat",
    trip_map: Optional[dict[str, str]] = None,
) -> Path:
    """Resolve optional Date / Month / Smart Trip subfolder under base_dir."""
    gmode = normalize_grouping_mode(grouping_mode)
    if gmode == "flat":
        return base_dir
    dt = rec.captured_at or datetime.fromtimestamp(0)
    if gmode == "date":
        return base_dir / dt.strftime("%Y-%m-%d")
    if gmode == "month":
        return base_dir / dt.strftime("%Y-%m")
    if gmode == "trip":
        try:
            key = os.path.normcase(str(rec.path.resolve()))
        except Exception:
            key = os.path.normcase(str(rec.path))
        trip_name = (trip_map or {}).get(key) or f"Trip_001_{dt.strftime('%Y-%m-%d')}"
        return base_dir / trip_name
    return base_dir


def _is_within_dir(path: Path, root: Path) -> bool:
    """Return True if resolved path stays inside resolved root (prevents path traversal/symlink escape)."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _unique_destination(dest_dir: Path, filename: str) -> Path:
    """Return a non-colliding file path inside dest_dir."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise ValueError(f"Unsafe destination filename: {filename}")
    candidate = dest_root / safe_name
    if not _is_within_dir(candidate, dest_root):
        raise ValueError(f"Path traversal blocked: {filename}")
    if not candidate.exists():
        return candidate

    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    counter = 1
    while True:
        candidate = dest_root / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _is_already_in_dir(existing_dest: Optional[str], expected_dir: Path) -> Optional[Path]:
    """Return Path if file was already copied/moved into expected_dir in an earlier resumed run."""
    if not existing_dest:
        return None
    p = Path(existing_dest)
    try:
        if p.exists() and p.parent.resolve() == expected_dir.resolve():
            return p
    except Exception:
        return None
    return None


def organize_files(
    result: PipelineResult,
    output_dir: Path | str,
    mode: str = config.DEFAULT_FILE_MODE,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    pause_check: Optional[Callable[[], bool]] = None,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
    target_folders: Optional[tuple[str, ...]] = None,
    on_item_updated: Optional[Callable[[PhotoRecord], None]] = None,
    grouping_mode: str = "flat",
    trip_gap_hours: float = 24.0,
) -> PipelineResult:
    """Create the selected output folders and copy/move all categorized photos."""
    normalized_mode = mode.strip().lower()
    if normalized_mode not in ("copy", "move"):
        raise ValueError(f"Unsupported file mode: {mode}. Expected 'copy' or 'move'.")
    gmode = normalize_grouping_mode(grouping_mode)

    active_folders = tuple(target_folders) if target_folders is not None else config.OUTPUT_FOLDERS
    out_root = Path(output_dir).resolve()
    for folder_name in active_folders:
        (out_root / folder_name).mkdir(parents=True, exist_ok=True)

    trip_map: Optional[dict[str, str]] = None
    if gmode == "trip":
        all_export_recs = (
            list(result.best_picks)
            + list(result.review_sets)
            + list(result.duplicates)
            + list(result.blurry_or_closed_eyes)
        )
        trip_map = compute_trip_groups(all_export_recs, gap_hours=trip_gap_hours)

    tasks: list[tuple[PhotoRecord, Path]] = []

    if config.FOLDER_BEST_PICKS in active_folders:
        for rec in result.best_picks:
            rec.category = config.FOLDER_BEST_PICKS
            target_dir = resolve_export_subdir(out_root / config.FOLDER_BEST_PICKS, rec, gmode, trip_map)
            tasks.append((rec, target_dir))

    if config.FOLDER_REVIEW_SETS in active_folders:
        for rec in result.review_sets:
            rec.category = config.FOLDER_REVIEW_SETS
            base_review = resolve_export_subdir(out_root / config.FOLDER_REVIEW_SETS, rec, gmode, trip_map)
            if rec.set_id is not None:
                target_dir = base_review / f"Set_{rec.set_id:03d}"
            else:
                target_dir = base_review
            tasks.append((rec, target_dir))

    if config.FOLDER_DUPLICATES in active_folders:
        for rec in result.duplicates:
            rec.category = config.FOLDER_DUPLICATES
            target_dir = resolve_export_subdir(out_root / config.FOLDER_DUPLICATES, rec, gmode, trip_map)
            tasks.append((rec, target_dir))

    if config.FOLDER_BLURRY_OR_CLOSED_EYES in active_folders:
        for rec in result.blurry_or_closed_eyes:
            rec.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            target_dir = resolve_export_subdir(out_root / config.FOLDER_BLURRY_OR_CLOSED_EYES, rec, gmode, trip_map)
            tasks.append((rec, target_dir))

    total = len(tasks)
    action_label = "Copying" if normalized_mode == "copy" else "Moving"

    for idx, (rec, dest_dir) in enumerate(tasks, start=1):
        if pause_check and pause_check():
            result.cancelled = True
            break
        if cancel_check and cancel_check():
            result.cancelled = True
            break

        # Skip if already copied/moved into this exact destination during an interrupted run
        already_dest: Optional[Path] = None
        if cache_manager is not None and input_dir is not None and rec.file_size > 0:
            cached_row = cache_manager.get_cached_photo_row(
                input_dir, rec.path, rec.file_size, rec.mtime_ns
            )
            if cached_row and cached_row.get("category") == rec.category:
                already_dest = _is_already_in_dir(cached_row.get("destination_path"), dest_dir)

        if already_dest is not None:
            rec.destination_path = already_dest
            if progress_callback:
                progress_callback(idx, max(1, total), f"[Skipped existing] ({idx}/{total}): {rec.path.name}")
            continue

        if not rec.path.exists():
            result.errors.append(f"Source file missing: {rec.path}")
            continue

        if rec.path.is_symlink():
            result.errors.append(f"Skipped symlink source: {rec.path}")
            continue

        if input_dir is not None and not _is_within_dir(rec.path, Path(input_dir)):
            result.errors.append(f"Skipped out-of-root source: {rec.path}")
            continue

        dest_path = _unique_destination(dest_dir, rec.path.name)
        companion = find_live_photo_companion(rec.path)
        if companion is not None and (
            companion.is_symlink() or companion.resolve().parent != rec.path.resolve().parent
        ):
            companion = None
        try:
            if normalized_mode == "copy":
                shutil.copy2(str(rec.path), str(dest_path))
                if companion is not None and companion.is_file():
                    comp_dest = dest_path.with_suffix(companion.suffix)
                    if not comp_dest.exists():
                        shutil.copy2(str(companion), str(comp_dest))
            else:
                shutil.move(str(rec.path), str(dest_path))
                if companion is not None and companion.is_file():
                    comp_dest = dest_path.with_suffix(companion.suffix)
                    if not comp_dest.exists():
                        shutil.move(str(companion), str(comp_dest))
            rec.destination_path = dest_path
            if cache_manager is not None and input_dir is not None:
                cache_manager.save_final_classification(input_dir, rec)
            if on_item_updated:
                on_item_updated(rec)
        except Exception as exc:
            result.errors.append(f"Failed to {normalized_mode} {rec.path.name}: {exc}")

        if progress_callback:
            progress_callback(idx, max(1, total), f"{action_label} ({idx}/{total}): {rec.path.name}")

        if pause_check and pause_check():
            result.cancelled = True
            break
        if cancel_check and cancel_check():
            result.cancelled = True
            break

    return result
