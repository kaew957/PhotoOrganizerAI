"""Tests for v1.8.0.76: blur classification guards, cache persistence/migration, safe trash/finalize."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from core.blur_detector import BlurAndEyeDetector, classify_blur_type, get_bokeh_sensitivity_mult
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.trash_manager import _find_output_subfolder_copies, finalize_outputs_to_source


def _rec(path: Path, size: int = 10) -> PhotoRecord:
    return PhotoRecord(path=path, captured_at=datetime.now(), file_size=size, mtime_ns=123)


class TestBokehClassification(unittest.TestCase):
    def test_sensitivity_multipliers(self) -> None:
        self.assertEqual(get_bokeh_sensitivity_mult("low"), 0.8)
        self.assertEqual(get_bokeh_sensitivity_mult("medium"), 1.0)
        self.assertEqual(get_bokeh_sensitivity_mult("high"), 1.25)
        self.assertEqual(config.BOKEH_SENSITIVITY, "medium")

    def test_sharp_background_over_ceiling_is_sharp(self) -> None:
        # Sharp scenery: border 400 exceeds min(250, 250) ceiling -> never bokeh/portrait
        btype, _ = classify_blur_type(900, 1200, 400, 1200, 1.0, 0.05, 100.0, border_std=40.0)
        self.assertEqual(btype, "sharp")

    def test_true_blurred_background_is_portrait(self) -> None:
        btype, _ = classify_blur_type(400, 800, 60, 800, 1.0, 0.0, 100.0, border_std=40.0)
        self.assertEqual(btype, "portrait_dof")

    def test_bokeh_with_orbs(self) -> None:
        btype, _ = classify_blur_type(400, 800, 60, 800, 1.0, 0.05, 100.0, border_std=40.0)
        self.assertEqual(btype, "bokeh")

    def test_relative_guard_blocks_weak_contrast(self) -> None:
        # border 200 < ceiling 250 but not < subj*0.35 (300*0.35=105) -> not DOF
        btype, _ = classify_blur_type(250, 300, 200, 300, 1.0, 0.05, 100.0, border_std=40.0)
        self.assertEqual(btype, "sharp")

    def test_back_focus(self) -> None:
        btype, _ = classify_blur_type(150, 30, 220, 40, 1.0, 0.0, 100.0, border_std=40.0)
        self.assertEqual(btype, "back_focus")


class TestCachePersistence(unittest.TestCase):
    def test_blur_metrics_roundtrip_and_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "cache.db"
            # Legacy DB without new columns
            cm = CacheManager(db)
            cm.close()
            conn = sqlite3.connect(str(db))
            cols = {r[1] for r in conn.execute("PRAGMA table_info(photo_cache)")}
            conn.close()
            for c in ("center_sharpness", "border_sharpness", "motion_ratio", "bokeh_score"):
                self.assertIn(c, cols)

            # Re-open (migration must be idempotent)
            cm = CacheManager(db)
            rec = _rec(Path(td) / "a.jpg")
            rec.center_sharpness = 321.5
            rec.border_sharpness = 12.25
            rec.motion_ratio = 1.4
            rec.bokeh_score = 0.07
            rec.laplacian_var = 100.0
            rec.effective_sharpness = 300.0
            cm.save_blur_result(td, rec)

            rec2 = _rec(Path(td) / "a.jpg")
            self.assertIsNotNone(cm.hydrate_cached_measurements(td, rec2))
            self.assertAlmostEqual(rec2.center_sharpness, 321.5)
            self.assertAlmostEqual(rec2.border_sharpness, 12.25)
            self.assertAlmostEqual(rec2.motion_ratio, 1.4)
            self.assertAlmostEqual(rec2.bokeh_score, 0.07)

            det = BlurAndEyeDetector.__new__(BlurAndEyeDetector)
            det.blur_threshold = 100.0
            det.blur_mode = "protect_bokeh"
            det.sensitivity_mult = 1.0
            rec3 = _rec(Path(td) / "a.jpg")
            row = cm.get_cached_photo_row(td, rec3.path, 10, 123)
            det._hydrate_from_cache(rec3, row)
            self.assertAlmostEqual(rec3.border_sharpness, 12.25)
            self.assertAlmostEqual(rec3.bokeh_score, 0.07)
            cm.close()


class TestSafeCopyMatching(unittest.TestCase):
    def test_same_name_different_size_not_matched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cat = root / config.OUTPUT_FOLDERS[0]
            cat.mkdir(parents=True)
            f = cat / "IMG_1.jpg"
            f.write_bytes(b"x" * 50)
            from core.trash_manager import _build_output_subfolder_index

            idx = _build_output_subfolder_index([root])
            self.assertEqual(_find_output_subfolder_copies("IMG_1.jpg", 50, [root], set(), idx), [f])
            self.assertEqual(_find_output_subfolder_copies("IMG_1.jpg", 999, [root], set(), idx), [])

    def test_finalize_keeps_different_file_with_same_name(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "out"
            src = Path(td) / "src"
            cat = root / config.OUTPUT_FOLDERS[0]
            cat.mkdir(parents=True)
            src.mkdir()
            (src / "same.jpg").write_bytes(b"a" * 10)
            dup = cat / "same.jpg"
            dup.write_bytes(b"b" * 20)  # different size -> must not be deleted
            same = cat / "other.jpg"
            same.write_bytes(b"c" * 5)
            (src / "other.jpg").write_bytes(b"c" * 5)
            moved, deleted, _ = finalize_outputs_to_source([root], {}, src)
            self.assertTrue(dup.exists())
            self.assertFalse(same.exists())
            self.assertEqual(deleted, 1)


if __name__ == "__main__":
    unittest.main()


class TestOutputSubdirAutoBind(unittest.TestCase):
    def test_scanner_skips_output_subfolder(self) -> None:
        from PIL import Image
        from core.scanner import scan_photos

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            Image.new("RGB", (64, 64), "red").save(root / "a.jpg")
            sub = root / config.OUTPUT_SUBDIR_NAME / config.OUTPUT_FOLDERS[0]
            sub.mkdir(parents=True)
            Image.new("RGB", (64, 64), "blue").save(sub / "b.jpg")
            recs = scan_photos(root)
            self.assertEqual([r.path.name for r in recs], ["a.jpg"])
            self.assertEqual(config.OUTPUT_SUBDIR_NAME, "_PhotoOrganizer_Output")
