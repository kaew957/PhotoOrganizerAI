"""30-Day Trash Retention and Permanent Deletion manager backed by SQLite (cache.db)."""

from __future__ import annotations

import hashlib
import math
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import config
from core.cache_manager import CacheManager
from core.image_loader import find_live_photo_companion
from core.models import PhotoRecord, TrashActionResult, TrashItem, TrashSummary


def format_bytes(num_bytes: int) -> str:
    """Format byte count into human-readable B / KB / MB / GB string."""
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} TB"


def _is_within_dir(path: Path, root: Path) -> bool:
    """Return True if resolved path stays inside resolved root (prevents path traversal/symlink escape)."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _unique_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding file path inside directory."""
    dir_root = directory.resolve()
    dir_root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise ValueError(f"Unsafe filename: {filename}")
    candidate = dir_root / safe_name
    if not _is_within_dir(candidate, dir_root):
        raise ValueError(f"Path traversal blocked: {filename}")
    if not candidate.exists():
        return candidate
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    idx = 1
    while True:
        candidate = dir_root / f"{stem}_{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


def _unique_restore_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding restore path inside directory, appending `_restored` on collision."""
    dir_root = directory.resolve()
    dir_root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise ValueError(f"Unsafe filename: {filename}")
    candidate = dir_root / safe_name
    if not _is_within_dir(candidate, dir_root):
        raise ValueError(f"Path traversal blocked: {filename}")
    if not candidate.exists():
        return candidate
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    candidate = dir_root / f"{stem}_restored{suffix}"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        candidate = dir_root / f"{stem}_restored_{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


def _sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file for verified copy-then-delete restore."""
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(131072)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def safe_restore_move(src: Path, intended_dst: Path) -> Path:
    """Move a file back during Undo/Restore without ever overwriting an existing destination file.

    - If `intended_dst` already exists, automatically chooses `<stem>_restored<ext>` (or `_restored_2`, ...).
    - Prefers atomic same-volume `os.rename()` only when target does not exist.
    - On cross-device fallback, copies first, verifies byte size + SHA-256 integrity, and ONLY THEN
      deletes `src` (preserving `src` intact if copy or verification fails).
    """
    src_p = Path(src)
    dst_target = _unique_restore_path(Path(intended_dst).parent, Path(intended_dst).name)
    src_size = src_p.stat().st_size

    # Never overwrite an existing destination
    if dst_target.exists():
        dst_target = _unique_restore_path(dst_target.parent, dst_target.name)

    try:
        os.rename(str(src_p), str(dst_target))
        return dst_target
    except OSError:
        # Cross-device or rename unavailable: copy, verify integrity, then remove source
        pass

    try:
        shutil.copy2(str(src_p), str(dst_target))
        if not dst_target.is_file() or dst_target.stat().st_size != src_size:
            raise OSError(f"Restore verification failed (size mismatch): {dst_target.name}")
        if src_size > 0 and _sha256_file(src_p) != _sha256_file(dst_target):
            raise OSError(f"Restore verification failed (SHA-256 mismatch): {dst_target.name}")
    except Exception:
        try:
            if dst_target.exists():
                os.remove(str(dst_target))
        except OSError:
            pass
        raise

    os.remove(str(src_p))
    return dst_target


def _resolve_active_paths(record: PhotoRecord) -> tuple[Optional[Path], Optional[Path]]:
    """Determine (primary_file_to_act_on, extra_copy_to_clean) for a PhotoRecord."""
    orig = record.path
    dest = record.destination_path

    orig_exists = orig is not None and orig.exists()
    dest_exists = dest is not None and dest.exists()

    if orig_exists and dest_exists:
        try:
            same = orig.resolve() == dest.resolve()
        except Exception:
            same = str(orig) == str(dest)
        return (orig, None if same else dest)
    if orig_exists:
        return (orig, None)
    if dest_exists:
        return (dest, None)
    return (None, None)


def estimate_records_total_bytes(records: list[PhotoRecord]) -> int:
    """Compute total disk space (bytes) that will be freed for a list of PhotoRecords (including Live Photo .MOV)."""
    total = 0
    seen: set[str] = set()
    for rec in records:
        primary, extra = _resolve_active_paths(rec)
        for p in (primary, extra):
            if p is None or not p.exists() or p.is_symlink():
                continue
            comp = find_live_photo_companion(p)
            for target in (p, comp):
                if target is None or not target.exists() or target.is_symlink():
                    continue
                key = os.path.normcase(str(target.resolve()))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    total += target.stat().st_size
                except OSError:
                    pass
    return total


def estimate_storage_saved(
    duplicates: list[PhotoRecord],
    blurry_or_closed: list[PhotoRecord],
) -> dict[str, object]:
    """Estimate total disk space (bytes & human-readable MB/GB) reclaimable from duplicates & blurry photos."""
    seen: set[str] = set()

    def _sum_group(recs: list[PhotoRecord]) -> tuple[int, int]:
        total_b = 0
        count = 0
        for rec in recs:
            try:
                key = os.path.normcase(str(rec.path.resolve()))
            except Exception:
                key = os.path.normcase(str(rec.path))
            if key in seen:
                continue
            seen.add(key)
            size = int(getattr(rec, "file_size", 0) or 0)
            if size <= 0:
                try:
                    if rec.path and rec.path.exists():
                        size = int(rec.path.stat().st_size)
                except OSError:
                    size = 0
            total_b += max(0, size)
            count += 1
        return total_b, count

    dup_bytes, dup_count = _sum_group(duplicates or [])
    blur_bytes, blur_count = _sum_group(blurry_or_closed or [])
    total_bytes = dup_bytes + blur_bytes
    return {
        "duplicate_bytes": dup_bytes,
        "blurry_bytes": blur_bytes,
        "total_bytes": total_bytes,
        "duplicate_human": format_bytes(dup_bytes),
        "blurry_human": format_bytes(blur_bytes),
        "total_human": format_bytes(total_bytes),
        "duplicate_count": dup_count,
        "blurry_count": blur_count,
        "total_count": dup_count + blur_count,
    }


def _build_output_subfolder_index(search_roots: Optional[list[Path]]) -> dict[str, list[Path]]:
    """Build a single-pass O(M) index of files inside organized output subfolders keyed by lowercase stem."""
    index: dict[str, list[Path]] = {}
    if not search_roots:
        return index
    seen_roots: set[str] = set()
    for root in search_roots:
        if root is None:
            continue
        rkey = os.path.normcase(str(root))
        if rkey in seen_roots:
            continue
        seen_roots.add(rkey)
        for cat in config.OUTPUT_FOLDERS:
            cat_dir = root / cat
            if not cat_dir.is_dir():
                continue
            for dirpath, _dirnames, filenames in os.walk(cat_dir):
                for fn in filenames:
                    cand = Path(dirpath) / fn
                    stem_l = cand.stem.lower()
                    index.setdefault(stem_l, []).append(cand)
                    # Also index base stem if suffixed like IMG_1234_1
                    us = stem_l.rfind("_")
                    if us > 0 and stem_l[us + 1 :].isdigit():
                        base_l = stem_l[:us]
                        if base_l != stem_l:
                            index.setdefault(base_l, []).append(cand)
    return index


def _find_output_subfolder_copies(
    filename: str,
    expected_size: int,
    search_roots: Optional[list[Path]],
    exclude_paths: set[str],
    precomputed_index: Optional[dict[str, list[Path]]] = None,
) -> list[Path]:
    """Find redundant copies of a photo across organized output category subfolders in O(1) using precomputed index."""
    if not filename:
        return []
    index = precomputed_index if precomputed_index is not None else _build_output_subfolder_index(search_roots)
    if not index:
        return []
    stem = Path(filename).stem
    stem_l = stem.lower()
    suffix = Path(filename).suffix.lower()
    candidates = index.get(stem_l, [])
    if not candidates:
        return []
    matches: list[Path] = []
    seen: set[str] = set(exclude_paths)

    for cand in candidates:
        if not cand.exists():
            continue
        fn = cand.name
        try:
            norm = os.path.normcase(str(cand.resolve()))
        except Exception:
            norm = os.path.normcase(str(cand))
        if norm in seen:
            continue
        same_exact = fn.lower() == filename.lower()
        same_suffixed = (
            cand.suffix.lower() == suffix
            and cand.stem.lower().startswith(stem_l + "_")
            and cand.stem[len(stem) + 1 :].isdigit()
        )
        if not (same_exact or same_suffixed):
            continue
        # Safety: never match by filename alone - the copy must have the same byte size as the source
        if expected_size > 0:
            try:
                if cand.stat().st_size != expected_size:
                    continue
            except OSError:
                continue
        seen.add(norm)
        matches.append(cand)
    return matches


def _cleanup_empty_set_dirs(search_roots: Optional[list[Path]]) -> None:
    """Remove empty Set_XXX subfolders inside 2_Review_Sets after deletion."""
    if not search_roots:
        return
    for root in search_roots:
        if root is None:
            continue
        review_dir = root / config.FOLDER_REVIEW_SETS
        if not review_dir.is_dir():
            continue
        try:
            for sub in list(review_dir.iterdir()):
                if sub.is_dir() and sub.name.startswith("Set_"):
                    try:
                        if not any(sub.iterdir()):
                            sub.rmdir()
                    except OSError:
                        pass
        except OSError:
            pass


def finalize_outputs_to_source(
    roots: list[Path],
    dest_to_orig: dict[str, Path],
    fallback_input: Optional[Path] = None,
) -> tuple[int, int, int]:
    """Send files in Output category folders back to source and delete redundant copies.

    Returns (moved_back, redundant_deleted, bytes_freed). Name-only matches against the
    fallback input folder are deleted only when the byte size is identical.
    """
    moved_back = redundant_deleted = bytes_freed = 0
    for root in roots:
        if root is None or not root.is_dir():
            continue
        for cat in config.OUTPUT_FOLDERS:
            cat_dir = root / cat
            if not cat_dir.is_dir():
                continue
            for dirpath, _dn, fnames in os.walk(cat_dir, topdown=False):
                for fn in fnames:
                    fp = Path(dirpath) / fn
                    try:
                        if not fp.is_file() or fp.is_symlink():
                            continue
                        sz = fp.stat().st_size
                        orig = dest_to_orig.get(os.path.normcase(str(fp)))
                        from_fallback = False
                        if orig is None and fallback_input is not None and fallback_input.is_dir():
                            orig = fallback_input / fn
                            from_fallback = True
                        if orig is not None and orig.is_file():
                            if from_fallback and orig.stat().st_size != sz:
                                continue
                            os.remove(str(fp))
                            redundant_deleted += 1
                            bytes_freed += sz
                        elif orig is not None:
                            orig.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(fp), str(orig))
                            moved_back += 1
                    except OSError:
                        pass
                try:
                    if not any(Path(dirpath).iterdir()):
                        Path(dirpath).rmdir()
                except OSError:
                    pass
    return moved_back, redundant_deleted, bytes_freed


class TrashManager:
    """Manages _Trash_30Days folder, SQLite trash_items tracking, auto-purge (>30 days), and Restore."""

    def __init__(
        self,
        cache_manager: CacheManager,
        trash_dir: Path | str = config.TRASH_DIR,
        retention_days: int = config.TRASH_RETENTION_DAYS,
    ) -> None:
        self.cache_manager = cache_manager
        self.trash_dir = Path(trash_dir).resolve()
        self.retention_days = max(1, int(retention_days))

    def move_to_trash(
        self,
        records: list[PhotoRecord],
        now: Optional[datetime] = None,
        extra_search_roots: Optional[list[Path]] = None,
    ) -> TrashActionResult:
        """Move selected photos to _Trash_30Days and record 30-day expiry in SQLite."""
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        ts_now = now or datetime.now()
        expires = ts_now + timedelta(days=self.retention_days)
        ts_prefix = ts_now.strftime("%Y%m%d_%H%M%S")

        result = TrashActionResult()
        subfolder_index = _build_output_subfolder_index(extra_search_roots) if extra_search_roots else {}
        for idx, rec in enumerate(records, start=1):
            primary, extra_copy = _resolve_active_paths(rec)
            if primary is None:
                result.skipped_count += 1
                result.errors.append(f"ไม่พบไฟล์บนดิสก์: {rec.path.name}")
                continue
            if primary.is_symlink():
                result.skipped_count += 1
                result.errors.append(f"ข้ามไฟล์ symlink เพื่อความปลอดภัย: {rec.path.name}")
                continue

            try:
                primary_size = primary.stat().st_size
                file_size = primary_size
                companion = find_live_photo_companion(primary)
                if companion is not None and companion.is_symlink():
                    companion = None
                exclude: set[str] = set()
                try:
                    exclude.add(os.path.normcase(str(primary.resolve())))
                except Exception:
                    pass
                unique_name = f"{ts_prefix}_{idx:03d}_{rec.path.name}"
                trash_dest = _unique_path(self.trash_dir, unique_name)
                shutil.move(str(primary), str(trash_dest))

                # Also move Apple Live Photo companion .MOV into _Trash_30Days alongside the image
                if companion is not None and companion.is_file():
                    try:
                        file_size += companion.stat().st_size
                        comp_trash = trash_dest.with_suffix(companion.suffix)
                        shutil.move(str(companion), str(comp_trash))
                    except OSError:
                        pass

                # Clean up recorded Copy-mode destination AND any stale copies in other output subfolders
                if extra_copy is not None and extra_copy.exists() and not extra_copy.is_symlink():
                    try:
                        exclude.add(os.path.normcase(str(extra_copy.resolve())))
                        extra_comp = find_live_photo_companion(extra_copy)
                        os.remove(str(extra_copy))
                        if extra_comp is not None and extra_comp.is_file() and not extra_comp.is_symlink():
                            os.remove(str(extra_comp))
                    except OSError:
                        pass
                for stale in _find_output_subfolder_copies(rec.path.name, primary_size, extra_search_roots, exclude, precomputed_index=subfolder_index):
                    try:
                        if stale.exists() and not stale.is_symlink():
                            stale_comp = find_live_photo_companion(stale)
                            os.remove(str(stale))
                            if stale_comp is not None and stale_comp.is_file() and not stale_comp.is_symlink():
                                os.remove(str(stale_comp))
                    except OSError:
                        pass

                trash_id = self.cache_manager.insert_trash_item(
                    original_filename=rec.path.name,
                    original_path=str(rec.path.resolve()),
                    trash_path=str(trash_dest.resolve()),
                    category=rec.category or "",
                    file_size=file_size,
                    trashed_at=ts_now.isoformat(timespec="seconds"),
                    expires_at=expires.isoformat(timespec="seconds"),
                )
                self.cache_manager.mark_file_removed(rec.path, "Trashed")

                result.succeeded_count += 1
                result.bytes_affected += file_size
                result.processed_paths.append(str(rec.path))
                if trash_id:
                    result.created_trash_ids.append(int(trash_id))
            except PermissionError as exc:
                result.skipped_count += 1
                msg = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({rec.path.name}): {exc}"
                result.permission_errors.append(msg)
                result.errors.append(msg)
            except Exception as exc:
                result.skipped_count += 1
                result.errors.append(f"ย้ายลงถังขยะไม่สำเร็จ ({rec.path.name}): {exc}")

        _cleanup_empty_set_dirs(extra_search_roots)
        self.cache_manager.flush()
        return result

    def delete_permanently(
        self,
        records: list[PhotoRecord],
        extra_search_roots: Optional[list[Path]] = None,
    ) -> TrashActionResult:
        """Permanently delete selected files from disk using os.remove and update cache.db."""
        result = TrashActionResult()
        subfolder_index = _build_output_subfolder_index(extra_search_roots) if extra_search_roots else {}
        for rec in records:
            primary, extra_copy = _resolve_active_paths(rec)
            if primary is None:
                result.skipped_count += 1
                result.errors.append(f"ไม่พบไฟล์บนดิสก์: {rec.path.name}")
                continue
            if primary.is_symlink():
                result.skipped_count += 1
                result.errors.append(f"ข้ามไฟล์ symlink เพื่อความปลอดภัย: {rec.path.name}")
                continue

            try:
                freed = 0
                file_size = primary.stat().st_size if primary.exists() else 0
                exclude: set[str] = set()
                if primary.exists():
                    try:
                        exclude.add(os.path.normcase(str(primary.resolve())))
                    except Exception:
                        pass
                    primary_comp = find_live_photo_companion(primary)
                    freed += file_size
                    os.remove(str(primary))
                    if primary_comp is not None and primary_comp.is_file() and not primary_comp.is_symlink():
                        try:
                            freed += primary_comp.stat().st_size
                            os.remove(str(primary_comp))
                        except OSError:
                            pass
                if extra_copy is not None and extra_copy.exists() and not extra_copy.is_symlink():
                    try:
                        exclude.add(os.path.normcase(str(extra_copy.resolve())))
                    except Exception:
                        pass
                    extra_comp = find_live_photo_companion(extra_copy)
                    freed += extra_copy.stat().st_size
                    os.remove(str(extra_copy))
                    if extra_comp is not None and extra_comp.is_file() and not extra_comp.is_symlink():
                        try:
                            freed += extra_comp.stat().st_size
                            os.remove(str(extra_comp))
                        except OSError:
                            pass
                for stale in _find_output_subfolder_copies(rec.path.name, file_size, extra_search_roots, exclude, precomputed_index=subfolder_index):
                    try:
                        if stale.exists() and not stale.is_symlink():
                            stale_comp = find_live_photo_companion(stale)
                            freed += stale.stat().st_size
                            os.remove(str(stale))
                            if stale_comp is not None and stale_comp.is_file() and not stale_comp.is_symlink():
                                freed += stale_comp.stat().st_size
                                os.remove(str(stale_comp))
                    except OSError:
                        pass

                self.cache_manager.mark_file_removed(rec.path, "Deleted")
                result.succeeded_count += 1
                result.bytes_affected += freed
                result.processed_paths.append(str(rec.path))
            except PermissionError as exc:
                result.skipped_count += 1
                msg = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({rec.path.name}): {exc}"
                result.permission_errors.append(msg)
                result.errors.append(msg)
            except Exception as exc:
                result.skipped_count += 1
                result.errors.append(f"ลบถาวรไม่สำเร็จ ({rec.path.name}): {exc}")

        _cleanup_empty_set_dirs(extra_search_roots)
        self.cache_manager.flush()
        return result

    def list_trash_items(self, now: Optional[datetime] = None) -> list[TrashItem]:
        """List all active trashed items with computed remaining days."""
        ts_now = now or datetime.now()
        rows = self.cache_manager.get_active_trash_rows()
        items: list[TrashItem] = []

        for r in rows:
            try:
                exp_dt = datetime.fromisoformat(str(r["expires_at"]))
                remaining_secs = (exp_dt - ts_now).total_seconds()
                days_rem = max(0, int(math.ceil(remaining_secs / 86400.0)))
            except Exception:
                days_rem = self.retention_days

            items.append(
                TrashItem(
                    trash_id=int(r["trash_id"]),
                    original_filename=str(r["original_filename"]),
                    original_path=str(r["original_path"]),
                    trash_path=str(r["trash_path"]),
                    category=str(r["category"] or ""),
                    file_size=int(r["file_size"] or 0),
                    trashed_at=str(r["trashed_at"]),
                    expires_at=str(r["expires_at"]),
                    days_remaining=days_rem,
                    status=str(r["status"]),
                )
            )
        return items

    def get_trash_summary(self, now: Optional[datetime] = None) -> TrashSummary:
        """Return count, total bytes, and minimum remaining days among active trashed items."""
        items = self.list_trash_items(now=now)
        if not items:
            return TrashSummary(item_count=0, total_bytes=0, min_days_remaining=None)
        return TrashSummary(
            item_count=len(items),
            total_bytes=sum(i.file_size for i in items),
            min_days_remaining=min(i.days_remaining for i in items),
        )

    def purge_expired(self, now: Optional[datetime] = None) -> TrashActionResult:
        """Auto-delete any trashed files older than retention_days (default 30 days)."""
        ts_now = now or datetime.now()
        rows = self.cache_manager.get_active_trash_rows()
        result = TrashActionResult()

        for r in rows:
            try:
                exp_dt = datetime.fromisoformat(str(r["expires_at"]))
            except Exception:
                try:
                    trashed_dt = datetime.fromisoformat(str(r["trashed_at"]))
                    exp_dt = trashed_dt + timedelta(days=self.retention_days)
                except Exception:
                    continue

            if ts_now >= exp_dt:
                trash_path = Path(str(r["trash_path"]))
                file_size = int(r["file_size"] or 0)
                try:
                    if trash_path.exists():
                        if trash_path.is_symlink() or not _is_within_dir(trash_path, self.trash_dir):
                            result.errors.append(f"ข้ามพาธไม่ปลอดภัย ({r['original_filename']})")
                            continue
                        file_size = trash_path.stat().st_size
                        comp = find_live_photo_companion(trash_path)
                        os.remove(str(trash_path))
                        if comp is not None and comp.is_file() and not comp.is_symlink() and _is_within_dir(comp, self.trash_dir):
                            file_size += comp.stat().st_size
                            os.remove(str(comp))
                    self.cache_manager.update_trash_item_status(int(r["trash_id"]), "purged")
                    result.succeeded_count += 1
                    result.bytes_affected += file_size
                    result.processed_paths.append(str(trash_path))
                except Exception as exc:
                    result.errors.append(f"ลบไฟล์หมดอายุไม่สำเร็จ ({r['original_filename']}): {exc}")

        if result.succeeded_count > 0:
            self.cache_manager.flush()
        return result

    def restore_items(self, trash_ids: list[int]) -> TrashActionResult:
        """Restore selected trashed files back to their original paths."""
        rows = self.cache_manager.get_trash_rows_by_ids(trash_ids)
        result = TrashActionResult()

        for r in rows:
            trash_path = Path(str(r["trash_path"]))
            orig_path = Path(str(r["original_path"]))
            if not trash_path.exists():
                result.errors.append(f"ไม่พบไฟล์ในถังขยะ: {r['original_filename']}")
                self.cache_manager.update_trash_item_status(int(r["trash_id"]), "purged")
                continue
            if trash_path.is_symlink() or not _is_within_dir(trash_path, self.trash_dir):
                result.errors.append(f"ข้ามพาธไม่ปลอดภัย ({r['original_filename']})")
                continue

            try:
                orig_path.parent.mkdir(parents=True, exist_ok=True)
                file_size = trash_path.stat().st_size
                comp = find_live_photo_companion(trash_path)
                restore_dest = safe_restore_move(trash_path, orig_path)
                if comp is not None and comp.is_file() and not comp.is_symlink() and _is_within_dir(comp, self.trash_dir):
                    try:
                        file_size += comp.stat().st_size
                        comp_restore = restore_dest.with_suffix(comp.suffix)
                        safe_restore_move(comp, comp_restore)
                    except OSError:
                        pass
                self.cache_manager.update_trash_item_status(int(r["trash_id"]), "restored")

                result.succeeded_count += 1
                result.bytes_affected += file_size
                result.processed_paths.append(str(restore_dest))
            except PermissionError as exc:
                msg = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({r['original_filename']}): {exc}"
                result.permission_errors.append(msg)
                result.errors.append(msg)
            except Exception as exc:
                result.errors.append(f"กู้คืนไม่สำเร็จ ({r['original_filename']}): {exc}")

        self.cache_manager.flush()
        return result

    def empty_trash(self) -> TrashActionResult:
        """Permanently delete all active files in _Trash_30Days and force-purge all trash_items rows."""
        rows = self.cache_manager.get_active_trash_rows()
        result = TrashActionResult()
        trash_folder_name = str(getattr(config, "TRASH_FOLDER_NAME", "_Trash_30Days") or "_Trash_30Days")

        for r in rows:
            trash_id = int(r["trash_id"])
            trash_path = Path(str(r["trash_path"]))
            file_size = int(r["file_size"] or 0)
            try:
                try:
                    exists = trash_path.exists()
                except OSError:
                    exists = False

                if not exists:
                    result.missing_count += 1
                    result.succeeded_count += 1
                    result.bytes_affected += file_size
                    result.processed_paths.append(str(trash_path))
                else:
                    is_valid_trash = _is_within_dir(trash_path, self.trash_dir) or (
                        trash_folder_name in trash_path.parts
                    )
                    if not trash_path.is_symlink() and is_valid_trash:
                        try:
                            file_size = trash_path.stat().st_size
                            comp = find_live_photo_companion(trash_path)
                            os.remove(str(trash_path))
                            if comp is not None and comp.is_file() and not comp.is_symlink() and _is_within_dir(comp, trash_path.parent):
                                file_size += comp.stat().st_size
                                os.remove(str(comp))
                        except FileNotFoundError:
                            result.missing_count += 1
                        except OSError as exc:
                            result.errors.append(f"ลบไฟล์ไม่สำเร็จ ({r['original_filename']}): {exc}")
                    else:
                        result.missing_count += 1
                    result.succeeded_count += 1
                    result.bytes_affected += file_size
                    result.processed_paths.append(str(trash_path))
            except Exception as exc:
                result.errors.append(f"ล้างไฟล์ไม่สำเร็จ ({r['original_filename']}): {exc}")
            finally:
                # Always purge the DB record on explicit Empty Trash so stale rows never remain stuck
                try:
                    self.cache_manager.update_trash_item_status(trash_id, "purged")
                except Exception:
                    pass

        self.cache_manager.flush()
        return result
