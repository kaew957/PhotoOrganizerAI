"""30-Day Trash Retention and Permanent Deletion manager backed by SQLite (cache.db)."""

from __future__ import annotations

import math
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import config
from core.cache_manager import CacheManager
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


def _unique_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding file path inside directory."""
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    idx = 1
    while True:
        candidate = directory / f"{stem}_{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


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
    """Compute total disk space (bytes) that will be freed for a list of PhotoRecords."""
    total = 0
    seen: set[str] = set()
    for rec in records:
        primary, extra = _resolve_active_paths(rec)
        for p in (primary, extra):
            if p is None or not p.exists():
                continue
            key = os.path.normcase(str(p.resolve()))
            if key in seen:
                continue
            seen.add(key)
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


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
    ) -> TrashActionResult:
        """Move selected photos to _Trash_30Days and record 30-day expiry in SQLite."""
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        ts_now = now or datetime.now()
        expires = ts_now + timedelta(days=self.retention_days)
        ts_prefix = ts_now.strftime("%Y%m%d_%H%M%S")

        result = TrashActionResult()
        for idx, rec in enumerate(records, start=1):
            primary, extra_copy = _resolve_active_paths(rec)
            if primary is None:
                result.errors.append(f"ไม่พบไฟล์บนดิสก์: {rec.path.name}")
                continue

            try:
                file_size = primary.stat().st_size
                unique_name = f"{ts_prefix}_{idx:03d}_{rec.path.name}"
                trash_dest = _unique_path(self.trash_dir, unique_name)
                shutil.move(str(primary), str(trash_dest))

                # If Copy mode also placed a copy in Output folder, clean up that redundant copy
                if extra_copy is not None and extra_copy.exists():
                    try:
                        os.remove(str(extra_copy))
                    except OSError:
                        pass

                self.cache_manager.insert_trash_item(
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
            except Exception as exc:
                result.errors.append(f"ย้ายลงถังขยะไม่สำเร็จ ({rec.path.name}): {exc}")

        self.cache_manager.flush()
        return result

    def delete_permanently(self, records: list[PhotoRecord]) -> TrashActionResult:
        """Permanently delete selected files from disk using os.remove and update cache.db."""
        result = TrashActionResult()
        for rec in records:
            primary, extra_copy = _resolve_active_paths(rec)
            if primary is None:
                result.errors.append(f"ไม่พบไฟล์บนดิสก์: {rec.path.name}")
                continue

            try:
                freed = 0
                if primary.exists():
                    freed += primary.stat().st_size
                    os.remove(str(primary))
                if extra_copy is not None and extra_copy.exists():
                    freed += extra_copy.stat().st_size
                    os.remove(str(extra_copy))

                self.cache_manager.mark_file_removed(rec.path, "Deleted")
                result.succeeded_count += 1
                result.bytes_affected += freed
                result.processed_paths.append(str(rec.path))
            except Exception as exc:
                result.errors.append(f"ลบถาวรไม่สำเร็จ ({rec.path.name}): {exc}")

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
                        file_size = trash_path.stat().st_size
                        os.remove(str(trash_path))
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

            try:
                orig_path.parent.mkdir(parents=True, exist_ok=True)
                restore_dest = _unique_path(orig_path.parent, orig_path.name)
                file_size = trash_path.stat().st_size
                shutil.move(str(trash_path), str(restore_dest))
                self.cache_manager.update_trash_item_status(int(r["trash_id"]), "restored")

                result.succeeded_count += 1
                result.bytes_affected += file_size
                result.processed_paths.append(str(restore_dest))
            except Exception as exc:
                result.errors.append(f"กู้คืนไม่สำเร็จ ({r['original_filename']}): {exc}")

        self.cache_manager.flush()
        return result

    def empty_trash(self) -> TrashActionResult:
        """Permanently delete all active files in _Trash_30Days."""
        rows = self.cache_manager.get_active_trash_rows()
        result = TrashActionResult()

        for r in rows:
            trash_path = Path(str(r["trash_path"]))
            file_size = int(r["file_size"] or 0)
            try:
                if trash_path.exists():
                    file_size = trash_path.stat().st_size
                    os.remove(str(trash_path))
                self.cache_manager.update_trash_item_status(int(r["trash_id"]), "purged")
                result.succeeded_count += 1
                result.bytes_affected += file_size
                result.processed_paths.append(str(trash_path))
            except Exception as exc:
                result.errors.append(f"ล้างไฟล์ไม่สำเร็จ ({r['original_filename']}): {exc}")

        self.cache_manager.flush()
        return result
