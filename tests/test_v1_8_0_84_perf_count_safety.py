"""Tests & benchmarks for v1.8.0.84: Hash Bucketing / Time Indexing, Approximate+Full Count, Preview Summary & Undo."""

from __future__ import annotations

import json
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.set_grouper import (
    SigLIPSetGrouper,
    _aspect_ratio_bucket,
    _aspect_ratios_close,
    _partition_time_windows,
    _phash_band_keys,
    find_duplicates_phash,
)
from core.trash_manager import TrashManager
import web_app


def _make_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (96, 72)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    img.save(path, format="JPEG", quality=92)
    return path


class TestHashBucketingAndTimeIndexing(unittest.TestCase):
    def test_pigeonhole_band_keys_guarantee_exact_recall(self) -> None:
        rng = random.Random(20261216)
        for _ in range(200):
            h1 = rng.getrandbits(64)
            # Flip 1..3 random bits -> Hamming distance <= 3
            flips = rng.sample(range(64), rng.randint(1, 3))
            h2 = h1
            for bit in flips:
                h2 ^= (1 << bit)
            k1 = set(_phash_band_keys(h1, 64, 4))
            k2 = set(_phash_band_keys(h2, 64, 4))
            self.assertTrue(k1 & k2, "Pigeonhole 4-band keys must share >= 1 band for Hamming dist <= 3")

    def test_aspect_ratio_bucket_adjacency(self) -> None:
        base_dt = datetime(2026, 12, 16, 12, 0, 0)
        for w1, h1, w2, h2 in [
            (4000, 3000, 3900, 3000),
            (1920, 1080, 1920, 1120),
            (1080, 1920, 1060, 1920),
        ]:
            r1 = PhotoRecord(path=Path("a.jpg"), captured_at=base_dt, width=w1, height=h1)
            r2 = PhotoRecord(path=Path("b.jpg"), captured_at=base_dt, width=w2, height=h2)
            if _aspect_ratios_close(r1, r2):
                b1 = _aspect_ratio_bucket(r1)
                b2 = _aspect_ratio_bucket(r2)
                self.assertIsNotNone(b1)
                self.assertIsNotNone(b2)
                self.assertLessEqual(abs(b1 - b2), 1)

    def test_find_duplicates_10k_benchmark_and_exact_recall(self) -> None:
        """Benchmark 10,000 records with cached pHashes: must complete rapidly and find all injected duplicates."""
        rng = random.Random(42)
        base_dt = datetime(2026, 12, 16, 9, 0, 0)
        n_total = 10_000
        records: list[PhotoRecord] = []
        cached_hashes: dict[str, str] = {}

        # Generate 9,990 distinct random 64-bit hashes + 10 near-duplicates (1-2 bit flips)
        base_hashes: list[int] = []
        for i in range(n_total - 10):
            h = rng.getrandbits(64)
            base_hashes.append(h)
            p = Path(f"photo_{i:05d}.jpg")
            records.append(PhotoRecord(
                path=p,
                captured_at=base_dt + timedelta(seconds=i),
                width=4000,
                height=3000,
                file_size=100_000 + i,
                mtime_ns=1_700_000_000 + i,
                effective_sharpness=120.0,
            ))
            cached_hashes[str(p)] = f"{h:016x}"

        # Inject 10 near-duplicates (Hamming distance 1 or 2 from early photos)
        for j in range(10):
            src_h = base_hashes[j * 100]
            dup_h = src_h ^ (1 << (j * 5)) ^ (1 << ((j * 5 + 17) % 64))
            p = Path(f"dup_{j:03d}.jpg")
            records.append(PhotoRecord(
                path=p,
                captured_at=base_dt + timedelta(seconds=n_total + j),
                width=4000,
                height=3000,
                file_size=90_000 + j,
                mtime_ns=1_700_100_000 + j,
                effective_sharpness=80.0,
            ))
            cached_hashes[str(p)] = f"{dup_h:016x}"

        class _MockCache:
            def get_cached_photo_row(self, _in_dir, path, _sz, _mt):
                hx = cached_hashes.get(str(path))
                return {"phash": hx} if hx else None

            def save_phash(self, _in_dir, _rec):
                pass

        unit_vec = np.ones(112, dtype=np.float32)
        unit_vec /= float(np.linalg.norm(unit_vec))

        t0 = time.perf_counter()
        with patch("core.set_grouper._extract_lite_visual_embedding", return_value=unit_vec):
            uniq, dups = find_duplicates_phash(
                records,
                max_distance=3,
                similarity_threshold=0.96,
                cache_manager=_MockCache(),
                input_dir=Path("."),
            )
        elapsed = time.perf_counter() - t0

        self.assertEqual(len(dups), 10, f"Expected all 10 near-duplicates detected, got {len(dups)}")
        self.assertEqual(len(uniq), n_total - 10)
        self.assertLess(elapsed, 5.0, f"10,000-photo bucketed duplicate check took too long: {elapsed:.2f}s")

    def test_time_window_indexing_and_10k_set_grouping_benchmark(self) -> None:
        base_dt = datetime(2026, 12, 16, 10, 0, 0)
        records: list[PhotoRecord] = []
        # 2,000 bursts of 5 photos each (10,000 photos total), separated by 1 hour between bursts
        for b in range(2000):
            burst_start = base_dt + timedelta(hours=b)
            for k in range(5):
                records.append(PhotoRecord(
                    path=Path(f"b{b:04d}_{k}.jpg"),
                    captured_at=burst_start + timedelta(seconds=k * 2),
                ))

        windows = _partition_time_windows(records, max_time_gap_seconds=600.0)
        self.assertEqual(len(windows), 2000)
        self.assertTrue(all(len(w) == 5 for w in windows))

        # Identical unit embeddings inside each burst
        fixed_vec = np.zeros(16, dtype=np.float32)
        fixed_vec[0] = 1.0

        def _fast_embed(paths: list[Path]) -> np.ndarray:
            return np.tile(fixed_vec, (len(paths), 1))

        grouper = SigLIPSetGrouper(
            similarity_threshold=0.90,
            max_time_gap_seconds=600.0,
            batch_size=2000,
            embed_fn=_fast_embed,
        )
        t0 = time.perf_counter()
        sets = grouper.group_into_sets(records)
        elapsed = time.perf_counter() - t0

        self.assertEqual(len(sets), 2000)
        self.assertTrue(all(len(s.photos) == 5 for s in sets))
        self.assertLess(elapsed, 5.0, f"10,000-photo set grouping took too long: {elapsed:.2f}s")


class TestTransparentCountAndFullCount(unittest.TestCase):
    def test_count_with_status_approx_vs_exact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(15):
                _make_image(root / f"sub_{i % 3}" / f"img_{i:02d}.jpg", (i * 10, 80, 120))

            # Capped by max_count -> must flag approx=True
            cnt_cap, approx_cap = web_app._count_images_with_status(root, max_count=5, time_budget_sec=2.0)
            self.assertEqual(cnt_cap, 5)
            self.assertTrue(approx_cap)
            self.assertEqual(web_app._format_photo_count(1500, True), "~1,500+ รูป")
            self.assertEqual(web_app._format_photo_count(1500, False), "1,500 รูป")

            # Depth-limited pruning non-empty subdirs -> must flag approx=True
            cnt_depth, approx_depth = web_app._count_images_with_status(root, max_depth=0, time_budget_sec=2.0)
            self.assertEqual(cnt_depth, 0)
            self.assertTrue(approx_depth)

            # Unlimited Full Count -> exact count & approx=False
            cnt_full, approx_full = web_app._count_images_with_status(root, max_depth=None, time_budget_sec=0.0, max_count=10_000_000)
            self.assertEqual(cnt_full, 15)
            self.assertFalse(approx_full)


class TestPreviewSummaryPermissionErrorsAndUndo(unittest.TestCase):
    def test_trash_preview_execute_and_undo_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = _make_image(root / "in" / "dup1.jpg", (200, 40, 40))
            p2 = _make_image(root / "in" / "dup2.jpg", (40, 200, 40))
            state = web_app.MobileAppState(
                cache_db_path=root / "cache.db",
                trash_dir=root / "_Trash_30Days",
            )
            try:
                now = datetime(2026, 12, 16, 11, 0, 0)
                r1 = PhotoRecord(path=p1, captured_at=now, file_size=p1.stat().st_size, category=config.FOLDER_DUPLICATES)
                r2 = PhotoRecord(path=p2, captured_at=now, file_size=p2.stat().st_size, category=config.FOLDER_DUPLICATES)
                k1 = web_app.normalize_path_key(p1)
                k2 = web_app.normalize_path_key(p2)
                state.gallery_items[config.FOLDER_DUPLICATES][k1] = r1
                state.gallery_items[config.FOLDER_DUPLICATES][k2] = r2
                state.checked_keys[config.FOLDER_DUPLICATES].update({k1, k2})

                # 1. Dry-run preview must NOT touch files
                prev = state.preview_gallery_action(config.FOLDER_DUPLICATES, "trash")
                self.assertTrue(prev["ok"])
                self.assertEqual(prev["file_count"], 2)
                self.assertTrue(prev["can_undo"])
                self.assertTrue(p1.exists() and p2.exists())

                # Delete preview must declare can_undo=False
                prev_del = state.preview_gallery_action(config.FOLDER_DUPLICATES, "delete")
                self.assertTrue(prev_del["ok"])
                self.assertFalse(prev_del["can_undo"])

                # 2. Execute Trash -> files moved to trash, undo_available=True
                res = state.perform_gallery_action(config.FOLDER_DUPLICATES, "trash")
                self.assertTrue(res["ok"])
                self.assertEqual(res["succeeded"], 2)
                self.assertTrue(res["undo_available"])
                self.assertFalse(p1.exists())
                self.assertFalse(p2.exists())

                # 3. Undo -> restores both files back to original paths
                undo_res = state.undo_last_action()
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_res["restored"], 2)
                self.assertTrue(p1.exists() and p2.exists())
            finally:
                state.cache_manager.close()

    def test_finalize_preview_execute_and_undo_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "in"
            out_dir = in_dir / config.OUTPUT_SUBDIR_NAME
            in_dir.mkdir(parents=True, exist_ok=True)
            # Simulated Move-mode file inside Output (not in in_dir)
            moved_out = _make_image(out_dir / config.FOLDER_BEST_PICKS / "moved_best.jpg", (50, 90, 200))
            # Simulated Copy-mode redundant file (exists in both in_dir and out_dir with same size)
            orig_copy = _make_image(in_dir / "copied_best.jpg", (90, 200, 50))
            dup_copy = out_dir / config.FOLDER_BEST_PICKS / "copied_best.jpg"
            dup_copy.write_bytes(orig_copy.read_bytes())

            state = web_app.MobileAppState(
                cache_db_path=root / "cache.db",
                trash_dir=root / "_Trash_30Days",
            )
            try:
                prev = state.preview_finalize_output(input_dir=str(in_dir), output_dir=str(out_dir))
                self.assertTrue(prev["ok"])
                self.assertEqual(prev["moved_back_count"], 1)
                self.assertEqual(prev["redundant_delete_count"], 1)
                self.assertTrue(prev["can_undo"])
                # Dry-run must not mutate disk
                self.assertTrue(moved_out.exists() and dup_copy.exists())

                res = state.finalize_output_to_source(input_dir=str(in_dir), output_dir=str(out_dir))
                self.assertTrue(res["ok"])
                self.assertEqual(res["moved_back"], 1)
                self.assertEqual(res["redundant_deleted"], 1)
                self.assertTrue(res["undo_available"])
                self.assertTrue((in_dir / "moved_best.jpg").is_file())
                self.assertFalse(dup_copy.exists())

                # Undo finalize moves moved_best.jpg back into Output
                undo_res = state.undo_last_action()
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_res["restored"], 1)
                self.assertTrue(moved_out.is_file())
            finally:
                state.cache_manager.close()

    def test_trash_manager_reports_permission_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = _make_image(root / "locked.jpg", (100, 100, 100))
            cm = CacheManager(root / "cache.db")
            try:
                tm = TrashManager(cm, trash_dir=root / "_Trash_30Days")
                rec = PhotoRecord(path=p1, captured_at=datetime.now(), file_size=p1.stat().st_size)
                with patch("core.trash_manager.shutil.move", side_effect=PermissionError("Access denied")):
                    res = tm.move_to_trash([rec])
                self.assertEqual(res.succeeded_count, 0)
                self.assertEqual(res.skipped_count, 1)
                self.assertEqual(len(res.permission_errors), 1)
                self.assertIn("Permission Error", res.permission_errors[0])
            finally:
                cm.close()


class TestUiAndroidParityAndVersion(unittest.TestCase):
    def test_ui_and_android_parity_and_project_status(self) -> None:
        html = web_app.MOBILE_HTML
        for token in (
            "btnBrowserFullCount",
            "runFullFolderCount",
            "formatCountLabel",
            "actionPreviewModal",
            "undoActionBar",
            "openActionPreviewModal",
            "executeUndoLastAction",
            "/api/folder/full-count",
            "/api/gallery/action-preview",
            "/api/organize/finalize-preview",
            "/api/action/undo",
        ):
            self.assertIn(token, html, f"Missing UI token: {token}")

        repo = Path(__file__).resolve().parent.parent
        pe_java = (repo / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "PhotoEngine.java").read_text(encoding="utf-8")
        for token in (
            "packBandKey",
            "computeAspectRatioBin",
            "countImagesWithBudget",
            "getFullFolderCountJson",
            "previewGalleryActionJson",
            "previewFinalizeOutputJson",
            "undoLastActionJson",
        ):
            self.assertIn(token, pe_java, f"Missing Android PhotoEngine token: {token}")

        ss_java = (repo / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "ScanService.java").read_text(encoding="utf-8")
        for route in (
            "/api/folder/full-count",
            "/api/gallery/action-preview",
            "/api/organize/finalize-preview",
            "/api/action/undo",
        ):
            self.assertIn(route, ss_java, f"Missing Android ScanService route: {route}")

        self.assertEqual(config.APP_VERSION_NAME, "1.8.0.84")
        self.assertEqual(config.APP_VERSION_CODE, 84)
        status_md = repo / "PROJECT_STATUS.md"
        self.assertTrue(status_md.is_file(), "PROJECT_STATUS.md must exist in repository root")
        self.assertIn("v1.8.0.84", status_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
