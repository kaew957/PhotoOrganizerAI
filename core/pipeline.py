"""Main PhotoOrganizerAI processing pipeline with Modular Tasks, Pause/Resume/Stop, and SQLite Cache."""

from __future__ import annotations

import gc
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import config
from core.best_picker import (
    MUSIQScorer,
    build_blurry_comparison_pairs,
    build_duplicate_comparison_pairs,
    pick_best_in_sets,
)
from core.cache_manager import CacheManager, normalize_path_key
from core.file_manager import organize_files
from core.models import ComparisonPair, PhotoRecord, PhotoSet, PipelineResult, TaskSelection
from core.scanner import scan_photos
from core.set_grouper import SigLIPSetGrouper, find_duplicates_phash
from core.telemetry import ScanTelemetry
from core.trash_manager import estimate_storage_saved


class PhotoPipeline:
    """Orchestrates modular or all-in-one photo organization with Pause/Resume/Stop & SQLite cache."""

    def __init__(
        self,
        cache_manager: Optional[CacheManager] = None,
        grouper: Optional[SigLIPSetGrouper] = None,
        musiq_scorer: Optional[MUSIQScorer] = None,
    ) -> None:
        self.cache_manager = cache_manager or CacheManager()
        # Keep grouper & MUSIQ lazy so Task 1 / Task 2 standalone never load SigLIP or MUSIQ
        self._grouper: Optional[SigLIPSetGrouper] = grouper
        self._musiq_scorer: Optional[MUSIQScorer] = musiq_scorer
        self._injected_grouper: bool = grouper is not None
        self._injected_musiq: bool = musiq_scorer is not None

        # Thread synchronization events
        self.pause_event = threading.Event()  # Set = paused, Clear = running
        self.stop_event = threading.Event()   # Set = stop/cancel requested

        # Current execution context for checkpointing & scan history
        self._current_input_dir: Optional[Path] = None
        self._current_output_dir: Optional[Path] = None
        self._current_blur_threshold: float = config.DEFAULT_BLUR_THRESHOLD
        self._current_mode: str = config.DEFAULT_FILE_MODE
        self._current_stage: str = "idle"
        self._current_session_id: Optional[int] = None
        self._total_files: int = 0
        self._processed_files: int = 0
        self._live_counts: dict[str, int] = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
        self._session_records: list[PhotoRecord] = []
        self.telemetry: ScanTelemetry = ScanTelemetry()

    @property
    def grouper(self) -> SigLIPSetGrouper:
        """Lazily create the SigLIPSetGrouper only when Task 3 (Grouping) is requested."""
        if self._grouper is None:
            self._grouper = SigLIPSetGrouper()
        return self._grouper

    @property
    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    @property
    def is_stopped(self) -> bool:
        return self.stop_event.is_set()

    def reset_events(self) -> None:
        """Reset pause and stop flags before starting a new run."""
        self.pause_event.clear()
        self.stop_event.clear()

    def pause(self) -> None:
        """Request pause; pipeline will halt immediately after finishing the current file."""
        self.pause_event.set()
        self.telemetry.pause()

    def resume(self) -> None:
        """Resume a paused pipeline run."""
        self.pause_event.clear()
        self.telemetry.resume()

    def stop(self) -> None:
        """Request stop/cancel (also unblocks a paused pipeline immediately)."""
        self.stop_event.set()
        self.pause_event.clear()

    def release_memory(self) -> None:
        """Unload lazy-loaded AI models and reclaim RAM immediately after scan completes/pauses/stops."""
        if self._grouper is not None:
            try:
                self._grouper.unload()
            except Exception:
                pass
            if not self._injected_grouper:
                self._grouper = None
        if self._musiq_scorer is not None:
            try:
                self._musiq_scorer.unload()
            except Exception:
                pass
            if not self._injected_musiq:
                self._musiq_scorer = None
        gc.collect()

    def _save_checkpoint(self, status: str) -> None:
        if self._current_input_dir is None:
            return
        self.cache_manager.update_checkpoint(
            input_dir=self._current_input_dir,
            output_dir=self._current_output_dir or "",
            blur_threshold=self._current_blur_threshold,
            mode=self._current_mode,
            status=status,
            last_stage=self._current_stage,
            total_files=self._total_files,
            processed_files=self._processed_files,
        )
        if self._current_session_id is not None:
            status_map = {
                "running": "Running",
                "paused": "Paused",
                "stopped": "Stopped",
                "completed": "Completed",
            }
            if status in ("paused", "stopped") and self._session_records:
                processed_subset = [
                    r for r in self._session_records
                    if r.category or r.effective_sharpness > 0 or r.phash or r.destination_path
                ]
                if processed_subset:
                    self.cache_manager.upsert_session_files(self._current_session_id, processed_subset)
            self.cache_manager.update_scan_session(
                session_id=self._current_session_id,
                status=status_map.get(status, status.capitalize()),
                total_files=self._total_files,
                best_count=self._live_counts["best"],
                set_count=self._live_counts["set"],
                duplicate_count=self._live_counts["dup"],
                blurry_count=self._live_counts["blurry"],
            )
        if status == "stopped":
            self.telemetry.finish(total_items=self._total_files, cancelled=True)
        if status in ("paused", "stopped", "completed"):
            self.cache_manager.flush()

    @staticmethod
    def _compute_stage_ranges(tasks: TaskSelection) -> dict[str, tuple[float, float]]:
        """Allocate smooth [start, end] progress bar ranges for only the active stages."""
        weights: list[tuple[str, float]] = [("scan", 15.0)]
        if tasks.run_blur:
            weights.append(("blur", 25.0))
        if tasks.run_duplicates:
            weights.append(("phash", 15.0))
        if tasks.run_grouping:
            weights.append(("siglip", 28.0))
            weights.append(("best_pick", 10.0))
        weights.append(("organize", 12.0))

        total_w = sum(w for _, w in weights)
        ranges: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        for name, w in weights:
            nxt = cursor + (w / total_w)
            ranges[name] = (cursor, nxt)
            cursor = nxt
        return ranges

    def run(
        self,
        input_dir: Path | str,
        output_dir: Path | str,
        blur_threshold: float = config.DEFAULT_BLUR_THRESHOLD,
        mode: str = config.DEFAULT_FILE_MODE,
        tasks: Optional[TaskSelection] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
        counts_callback: Optional[Callable[[int, int, int, int], None]] = None,
        state_callback: Optional[Callable[[str, str], None]] = None,
        item_callback: Optional[Callable[[PhotoRecord], None]] = None,
        blur_mode: str = "protect_bokeh",
        bokeh_sensitivity: Optional[str] = None,
        grouping_mode: str = "flat",
        max_time_gap_seconds: Optional[float] = None,
    ) -> PipelineResult:
        """Run selected tasks (modular or all-in-one) with Pause/Resume/Stop & SQLite checkpointing."""
        active_tasks = tasks if tasks is not None else TaskSelection()
        if not active_tasks.any_selected():
            raise ValueError("กรุณาเลือกอย่างน้อย 1 ขั้นตอนการทำงาน (Select at least one task)")

        self.reset_events()

        in_path = Path(input_dir).resolve()
        out_path = Path(output_dir).resolve()
        self._current_input_dir = in_path
        self._current_output_dir = out_path
        self._current_blur_threshold = float(blur_threshold)
        self._current_mode = mode.strip().lower()
        self._current_stage = "scanning"
        self._total_files = 0
        self._processed_files = 0
        self._live_counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
        self._session_records = []
        self.telemetry.start(total_items=0)
        category_by_path: dict[str, str] = {}
        self._current_session_id = self.cache_manager.create_scan_session(
            input_folder=in_path,
            output_folder=out_path,
            tasks_run=active_tasks.summary_label(),
            mode=mode,
            total_files=0,
            status="Running",
        )

        ranges = self._compute_stage_ranges(active_tasks)
        resume_floor = 0.0
        resume_stage_key = ""
        resume_offset = 0
        try:
            cp_info = self.cache_manager.get_resume_summary(in_path)
            if cp_info and getattr(cp_info, "is_unfinished", False):
                st_map = {
                    "scanning": "scan",
                    "blur_detection": "blur",
                    "blur": "blur",
                    "phash_duplicates": "phash",
                    "phash": "phash",
                    "duplicates": "phash",
                    "siglip_grouping": "siglip",
                    "grouping": "siglip",
                    "best_picking": "best_pick",
                    "organizing": "organize",
                }
                resume_stage_key = st_map.get(str(getattr(cp_info, "last_stage", "") or "").lower(), "")
                resume_offset = max(0, int(getattr(cp_info, "processed_files", 0) or 0))
                if resume_stage_key in ranges:
                    lo_r, hi_r = ranges[resume_stage_key]
                    tot_cp = max(1, int(getattr(cp_info, "total_files", 0) or 0))
                    frac_cp = min(1.0, resume_offset / tot_cp) if tot_cp > 0 else 0.0
                    resume_floor = max(0.0, min(0.98, lo_r + (hi_r - lo_r) * frac_cp))
        except Exception:
            pass
        last_checkpoint_ts = time.monotonic()

        def emit_stage_progress(stage_key: str, i: int, n: int, msg: str) -> None:
            nonlocal last_checkpoint_ts
            lo, hi = ranges[stage_key]
            frac = max(0.0, min(1.0, lo + (hi - lo) * (i / max(1, n))))
            if resume_floor > 0.0 and frac < resume_floor:
                frac = resume_floor
            if stage_key == "scan" and n > 0 and self._total_files == 0:
                self.telemetry.update(progress=frac, total_items=n)
            else:
                self.telemetry.update(progress=frac, total_items=self._total_files if self._total_files > 0 else None)
            if i > 0:
                self._processed_files = max(self._processed_files, min(i, self._total_files or i))
                now_mono = time.monotonic()
                if (i % 20 == 0) or (now_mono - last_checkpoint_ts >= 15.0):
                    last_checkpoint_ts = now_mono
                    try:
                        self._save_checkpoint("running")
                    except Exception:
                        pass
            if progress_callback:
                progress_callback(frac, msg)

        def emit_progress(frac: float, msg: str) -> None:
            clamped = max(0.0, min(1.0, frac))
            self.telemetry.update(progress=clamped, total_items=self._total_files if self._total_files > 0 else None)
            if progress_callback:
                progress_callback(clamped, msg)

        def emit_counts(best: int, review: int, dup: int, blurry: int) -> None:
            self._live_counts = {"best": best, "set": review, "dup": dup, "blurry": blurry}
            if counts_callback:
                counts_callback(best, review, dup, blurry)

        def emit_state(state: str, msg: str) -> None:
            if state == "paused":
                self.telemetry.pause()
            elif state == "running":
                self.telemetry.resume()
            if state_callback:
                state_callback(state, msg)

        def emit_item(rec: PhotoRecord) -> None:
            cat = rec.category
            if cat in (
                config.FOLDER_BEST_PICKS,
                config.FOLDER_REVIEW_SETS,
                config.FOLDER_DUPLICATES,
                config.FOLDER_BLURRY_OR_CLOSED_EYES,
            ):
                key = normalize_path_key(rec.path)
                prev_cat = category_by_path.get(key)
                if prev_cat != cat:
                    category_by_path[key] = cat
                    best_c = sum(1 for v in category_by_path.values() if v == config.FOLDER_BEST_PICKS)
                    set_c = sum(1 for v in category_by_path.values() if v == config.FOLDER_REVIEW_SETS)
                    dup_c = sum(1 for v in category_by_path.values() if v == config.FOLDER_DUPLICATES)
                    blur_c = sum(1 for v in category_by_path.values() if v == config.FOLDER_BLURRY_OR_CLOSED_EYES)
                    emit_counts(best_c, set_c, dup_c, blur_c)
            if item_callback:
                item_callback(rec)

        def pause_or_stop_check() -> bool:
            """Block while paused (flushing SQLite immediately); return True if stopped."""
            if self.stop_event.is_set():
                self._save_checkpoint("stopped")
                return True

            if self.pause_event.is_set():
                self._save_checkpoint("paused")
                emit_state(
                    "paused",
                    "หยุดชั่วคราว — บันทึกความคืบหน้าลง cache.db เรียบร้อยแล้ว (ปลอดภัยหากปิดโปรแกรม)",
                )
                while self.pause_event.is_set() and not self.stop_event.is_set():
                    self.stop_event.wait(timeout=0.05)

                if self.stop_event.is_set():
                    self._save_checkpoint("stopped")
                    return True

                self._save_checkpoint("running")
                emit_state("running", "กำลังทำงานต่อจากจุดที่ค้างไว้...")

            return self.stop_event.is_set()

        self._save_checkpoint("running")
        emit_state("running", f"กำลังเริ่มต้น ({active_tasks.summary_label()})...")

        # ------------------------------------------------------------------
        # Stage 0: Scan images & EXIF (always runs; uses cache when available)
        # ------------------------------------------------------------------
        self._current_stage = "scanning"
        emit_stage_progress("scan", 0, 1, "สแกนไฟล์รูปภาพและอ่านข้อมูล EXIF...")
        records = scan_photos(
            input_dir=in_path,
            output_dir=out_path,
            progress_callback=lambda i, n, m: emit_stage_progress("scan", i, n, m),
            cancel_check=self.stop_event.is_set,
            pause_check=pause_or_stop_check,
            cache_manager=self.cache_manager,
        )
        if self.stop_event.is_set():
            self._save_checkpoint("stopped")
            self.telemetry.finish(total_items=self._total_files, cancelled=True)
            return PipelineResult(
                cancelled=True,
                session_id=self._current_session_id,
                tasks_executed=active_tasks,
            )

        self._total_files = len(records)
        self.telemetry.update(total_items=self._total_files)
        self._session_records = records
        self._save_checkpoint("running")
        if not records:
            self._save_checkpoint("completed")
            self.telemetry.finish(total_items=0, cancelled=False)
            return PipelineResult(
                total_scanned=0,
                session_id=self._current_session_id,
                tasks_executed=active_tasks,
            )

        # Working collections
        candidates: list[PhotoRecord] = records
        blurry_or_closed: list[PhotoRecord] = []
        duplicates: list[PhotoRecord] = []
        best_picks: list[PhotoRecord] = []
        review_sets: list[PhotoRecord] = []
        sets: list[PhotoSet] = []
        comparison_pairs: list[ComparisonPair] = []

        cache_hits_blur = 0
        cache_hits_phash = 0
        cache_hits_embedding = 0

        # ------------------------------------------------------------------
        # Task 1: Blur & Closed-Eye Detection (OpenCV + MediaPipe)
        # Lazy-loaded ONLY when active_tasks.run_blur is True!
        # ------------------------------------------------------------------
        if active_tasks.run_blur:
            from core.blur_detector import BlurAndEyeDetector

            self._current_stage = "blur_detection"
            emit_stage_progress("blur", 0, 1, "ขั้นที่ 1: ตรวจสอบความเบลอและสถานะการหลับตา (OpenCV + MediaPipe)...")

            def on_blur_progress(i: int, n: int, msg: str) -> None:
                self._processed_files = i
                emit_stage_progress("blur", i, n, msg)

            with BlurAndEyeDetector(
                blur_threshold=blur_threshold,
                blur_mode=blur_mode,
                bokeh_sensitivity=bokeh_sensitivity,
                status_callback=lambda m: emit_stage_progress("blur", 0, 1, m),
            ) as detector:
                valid_records, blurry_or_closed = detector.analyze_batch(
                    records,
                    progress_callback=on_blur_progress,
                    cancel_check=self.stop_event.is_set,
                    pause_check=pause_or_stop_check,
                    cache_manager=self.cache_manager,
                    input_dir=in_path,
                    on_item_classified=emit_item,
                )

            emit_counts(0, 0, 0, len(blurry_or_closed))
            if self._current_session_id is not None:
                self.cache_manager.upsert_session_files(
                    self._current_session_id,
                    blurry_or_closed + valid_records,
                )
            if self.stop_event.is_set():
                self._save_checkpoint("stopped")
                return PipelineResult(
                    total_scanned=len(records),
                    blurry_or_closed_eyes=blurry_or_closed,
                    cancelled=True,
                    session_id=self._current_session_id,
                    tasks_executed=active_tasks,
                )

            cache_hits_blur = sum(1 for r in records if r.blur_cached)
            candidates = valid_records
        else:
            # Task 1 skipped: hydrate cached measurements & skip photos previously rejected as blurry
            filtered: list[PhotoRecord] = []
            for rec in records:
                if pause_or_stop_check():
                    self._save_checkpoint("stopped")
                    return PipelineResult(
                        total_scanned=len(records),
                        cancelled=True,
                        session_id=self._current_session_id,
                        tasks_executed=active_tasks,
                    )
                self.cache_manager.hydrate_cached_measurements(in_path, rec)
                if rec.category == config.FOLDER_BLURRY_OR_CLOSED_EYES:
                    continue
                filtered.append(rec)
            candidates = filtered

        # ------------------------------------------------------------------
        # Task 2: Exact Duplicate Detection (ImageHash pHash)
        # Runs ONLY when active_tasks.run_duplicates is True!
        # ------------------------------------------------------------------
        if active_tasks.run_duplicates:
            self._current_stage = "phash_duplicates"
            emit_stage_progress("phash", 0, 1, "ขั้นที่ 2: ตรวจสอบรูปซ้ำด้วย ImageHash (pHash)...")
            unique_records, duplicates = find_duplicates_phash(
                candidates,
                progress_callback=lambda i, n, m: emit_stage_progress("phash", i, n, m),
                cancel_check=self.stop_event.is_set,
                pause_check=pause_or_stop_check,
                cache_manager=self.cache_manager,
                input_dir=in_path,
                on_item_classified=emit_item,
            )
            emit_counts(0, 0, len(duplicates), len(blurry_or_closed))
            if self._current_session_id is not None:
                self.cache_manager.upsert_session_files(
                    self._current_session_id,
                    duplicates + unique_records,
                )
            if self.stop_event.is_set():
                self._save_checkpoint("stopped")
                return PipelineResult(
                    total_scanned=len(records),
                    duplicates=duplicates,
                    blurry_or_closed_eyes=blurry_or_closed,
                    cancelled=True,
                    session_id=self._current_session_id,
                    tasks_executed=active_tasks,
                )

            # Persist duplicate flags in cache.db so a later Task 3 standalone run skips them
            for rec in unique_records:
                self.cache_manager.save_duplicate_status(in_path, rec)
            for rec in duplicates:
                self.cache_manager.save_duplicate_status(in_path, rec)

            cache_hits_phash = sum(1 for r in candidates if r.phash_cached)
            candidates = unique_records
        else:
            # Task 2 skipped: exclude photos previously marked as 3_Duplicates in cache.db
            filtered_non_dup: list[PhotoRecord] = []
            for rec in candidates:
                if pause_or_stop_check():
                    self._save_checkpoint("stopped")
                    return PipelineResult(
                        total_scanned=len(records),
                        blurry_or_closed_eyes=blurry_or_closed,
                        cancelled=True,
                        session_id=self._current_session_id,
                        tasks_executed=active_tasks,
                    )
                if not rec.category:
                    self.cache_manager.hydrate_cached_measurements(in_path, rec)
                if rec.category == config.FOLDER_DUPLICATES:
                    continue
                filtered_non_dup.append(rec)
            candidates = filtered_non_dup

        # ------------------------------------------------------------------
        # Task 3: Set Grouping & Best Pick (SigLIP)
        # Lazy-loaded ONLY when active_tasks.run_grouping is True!
        # ------------------------------------------------------------------
        if active_tasks.run_grouping:
            self._current_stage = "siglip_grouping"
            if max_time_gap_seconds is not None and max_time_gap_seconds > 0:
                self.grouper.max_time_gap_seconds = float(max_time_gap_seconds)
            emit_stage_progress("siglip", 0, 1, "ขั้นที่ 3: จัดกลุ่มรูปถ่ายต่อเนื่องด้วย SigLIP...")
            sets = self.grouper.group_into_sets(
                candidates,
                progress_callback=lambda i, n, m: emit_stage_progress("siglip", i, n, m),
                cancel_check=self.stop_event.is_set,
                pause_check=pause_or_stop_check,
                cache_manager=self.cache_manager,
                input_dir=in_path,
            )
            if self.stop_event.is_set():
                self._save_checkpoint("stopped")
                return PipelineResult(
                    total_scanned=len(records),
                    cancelled=True,
                    session_id=self._current_session_id,
                    tasks_executed=active_tasks,
                )

            cache_hits_embedding = sum(1 for r in candidates if r.embedding_cached)

            self._current_stage = "best_picking"
            emit_stage_progress("best_pick", 0, 1, "ให้คะแนนคุณภาพและเลือกใบที่ดีที่สุดในแต่ละเซ็ต...")
            best_picks, review_sets, comparison_pairs = pick_best_in_sets(
                sets=sets,
                duplicates=duplicates,
                blurry_or_closed=blurry_or_closed,
                progress_callback=lambda i, n, m: emit_stage_progress("best_pick", i, n, m),
                cancel_check=self.stop_event.is_set,
                pause_check=pause_or_stop_check,
                cache_manager=self.cache_manager,
                input_dir=in_path,
                on_item_classified=emit_item,
                musiq_scorer=self._musiq_scorer,
            )
            self.cache_manager.save_set_assignments(in_path, best_picks + review_sets)
            emit_counts(len(best_picks), len(review_sets), len(duplicates), len(blurry_or_closed))
            if self.stop_event.is_set():
                self._save_checkpoint("stopped")
                return PipelineResult(
                    total_scanned=len(records),
                    cancelled=True,
                    session_id=self._current_session_id,
                    tasks_executed=active_tasks,
                )
        else:
            # Build comparison pairs for whichever standalone tasks ran (Task 1 and/or Task 2)
            if active_tasks.run_duplicates and duplicates:
                comparison_pairs.extend(build_duplicate_comparison_pairs(candidates, duplicates))
            if active_tasks.run_blur and blurry_or_closed:
                comparison_pairs.extend(build_blurry_comparison_pairs(candidates, blurry_or_closed))

        storage_est = estimate_storage_saved(duplicates, blurry_or_closed)
        result = PipelineResult(
            total_scanned=len(records),
            best_picks=best_picks,
            review_sets=review_sets,
            duplicates=duplicates,
            blurry_or_closed_eyes=blurry_or_closed,
            sets=sets,
            comparison_pairs=comparison_pairs,
            cache_hits_blur=cache_hits_blur,
            cache_hits_phash=cache_hits_phash,
            cache_hits_embedding=cache_hits_embedding,
            session_id=self._current_session_id,
            tasks_executed=active_tasks,
            storage_saved_bytes=int(storage_est["total_bytes"]),
            duplicate_saved_bytes=int(storage_est["duplicate_bytes"]),
            blurry_saved_bytes=int(storage_est["blurry_bytes"]),
        )

        if self.stop_event.is_set():
            result.cancelled = True
            self._save_checkpoint("stopped")
            return result

        # ------------------------------------------------------------------
        # Stage Final: Copy / Move files ONLY for folders of selected tasks
        # (Skipped completely in "inplace" mode -> 0 MB extra storage!)
        # ------------------------------------------------------------------
        if mode != "inplace":
            self._current_stage = "organizing_files"
            target_folders = active_tasks.selected_output_folders()
            organize_files(
                result=result,
                output_dir=out_path,
                mode=mode,
                progress_callback=lambda i, n, m: emit_stage_progress("organize", i, n, m),
                cancel_check=self.stop_event.is_set,
                pause_check=pause_or_stop_check,
                cache_manager=self.cache_manager,
                input_dir=in_path,
                target_folders=target_folders,
                on_item_updated=emit_item,
                grouping_mode=grouping_mode,
            )

        # Persist final per-file history (including destination_path, category, set_group_id)
        if self._current_session_id is not None:
            categorized = best_picks + review_sets + duplicates + blurry_or_closed
            categorized_ids = {id(r) for r in categorized}
            remaining = [r for r in candidates if id(r) not in categorized_ids]
            self.cache_manager.upsert_session_files(self._current_session_id, categorized + remaining)

        if result.cancelled or self.stop_event.is_set():
            result.cancelled = True
            self._save_checkpoint("stopped")
            self.telemetry.finish(total_items=len(records), cancelled=True)
        else:
            self._current_stage = "completed"
            self._processed_files = len(records)
            self._save_checkpoint("completed")
            emit_progress(1.0, f"เสร็จสิ้น ({active_tasks.summary_label()})!")
            self.telemetry.finish(total_items=len(records), cancelled=False)

        self.release_memory()
        return result
