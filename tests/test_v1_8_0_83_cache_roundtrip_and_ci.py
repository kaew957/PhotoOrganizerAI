"""Comprehensive Cache Round-Trip Persistence, Legacy Migration & CI Coverage Tests (v1.8.0.83)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime
import re
from pathlib import Path

import cv2
import numpy as np

from core.blur_detector import BlurAndEyeDetector
from core.cache_manager import CacheManager, normalize_path_key
from core.models import PhotoRecord


def _save_jpg(arr_bgr: np.ndarray, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", arr_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    path.write_bytes(buf.tobytes())
    return path


def _make_record_from_file(p: Path) -> PhotoRecord:
    st = p.stat()
    return PhotoRecord(
        path=p,
        captured_at=datetime(2026, 12, 16, 12, 0, 0),
        file_size=st.st_size,
        mtime_ns=st.st_mtime_ns,
    )


class TestV18083CacheRoundTripPersistence(unittest.TestCase):
    def _assert_roundtrip_matches(self, cm: CacheManager, det: BlurAndEyeDetector, in_dir: Path, rec: PhotoRecord, expected_type: str) -> None:
        # Evaluate fresh classification, save to cache.db, then hydrate a brand-new PhotoRecord from cache.db
        det._apply_thresholds(rec)
        self.assertEqual(rec.blur_type, expected_type)
        cm.save_blur_result(in_dir, rec)

        row = cm.get_cached_photo_row(in_dir, rec.path, rec.file_size, rec.mtime_ns)
        self.assertIsNotNone(row)

        reloaded = PhotoRecord(
            path=rec.path,
            captured_at=rec.captured_at,
            file_size=rec.file_size,
            mtime_ns=rec.mtime_ns,
        )
        det._hydrate_from_cache(reloaded, row)

        self.assertTrue(reloaded.blur_cached)
        self.assertEqual(reloaded.blur_type, rec.blur_type)
        self.assertEqual(reloaded.is_blurry, rec.is_blurry)
        self.assertEqual(reloaded.is_blurry_or_closed_eyes, rec.is_blurry_or_closed_eyes)
        self.assertAlmostEqual(reloaded.edge_sharpness, rec.edge_sharpness, places=2)
        self.assertEqual(reloaded.has_bokeh_subject, rec.has_bokeh_subject)
        self.assertEqual(reloaded.night_bokeh_orbs, rec.night_bokeh_orbs)
        self.assertEqual(reloaded.is_landscape_scene, rec.is_landscape_scene)

    def test_fresh_db_roundtrip_preserves_all_five_categories(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            in_dir = root / "photos"
            in_dir.mkdir()
            det = BlurAndEyeDetector(blur_threshold=100.0, blur_mode="protect_bokeh")
            with CacheManager(root / "cache.db") as cm:
                # 1) Sharp photo that previously flipped to portrait_dof/bokeh when has_bokeh_subject=False was lost!
                p_sharp = in_dir / "sharp_no_subject.jpg"
                p_sharp.write_bytes(b"sharp-bytes")
                r_sharp = _make_record_from_file(p_sharp)
                r_sharp.laplacian_var = 95.0
                r_sharp.center_sharpness = 260.0
                r_sharp.border_sharpness = 35.0
                r_sharp.effective_sharpness = 260.0
                r_sharp.edge_sharpness = 310.0
                r_sharp.border_std = 30.0
                r_sharp.has_bokeh_subject = False
                r_sharp.night_bokeh_orbs = False
                r_sharp.is_landscape_scene = False
                self._assert_roundtrip_matches(cm, det, in_dir, r_sharp, "sharp")

                # 2) Blurry photo (soft_blur)
                p_blur = in_dir / "blurry.jpg"
                p_blur.write_bytes(b"blur-bytes")
                r_blur = _make_record_from_file(p_blur)
                r_blur.laplacian_var = 28.0
                r_blur.center_sharpness = 30.0
                r_blur.border_sharpness = 26.0
                r_blur.effective_sharpness = 30.0
                r_blur.edge_sharpness = 32.0
                r_blur.has_bokeh_subject = False
                r_blur.night_bokeh_orbs = False
                r_blur.is_landscape_scene = False
                self._assert_roundtrip_matches(cm, det, in_dir, r_blur, "soft_blur")

                # 3) Subject Bokeh photo
                p_bokeh = in_dir / "bokeh_subject.jpg"
                p_bokeh.write_bytes(b"bokeh-bytes")
                r_bokeh = _make_record_from_file(p_bokeh)
                r_bokeh.laplacian_var = 130.0
                r_bokeh.center_sharpness = 380.0
                r_bokeh.border_sharpness = 42.0
                r_bokeh.effective_sharpness = 380.0
                r_bokeh.edge_sharpness = 420.0
                r_bokeh.border_std = 34.0
                r_bokeh.has_bokeh_subject = True
                r_bokeh.night_bokeh_orbs = False
                r_bokeh.is_landscape_scene = False
                self._assert_roundtrip_matches(cm, det, in_dir, r_bokeh, "bokeh")

                # 4) Night Bokeh photo
                p_night = in_dir / "bokeh_night.jpg"
                p_night.write_bytes(b"night-bokeh")
                r_night = _make_record_from_file(p_night)
                r_night.laplacian_var = 110.0
                r_night.center_sharpness = 210.0
                r_night.border_sharpness = 35.0
                r_night.effective_sharpness = 210.0
                r_night.edge_sharpness = 240.0
                r_night.bokeh_score = 0.06
                r_night.border_std = 28.0
                r_night.has_bokeh_subject = False
                r_night.night_bokeh_orbs = True
                r_night.is_landscape_scene = False
                self._assert_roundtrip_matches(cm, det, in_dir, r_night, "bokeh")

                # 5) Portrait DOF photo (border_lap >= subj * 0.25 and < subj * 0.30 -> portrait_dof)
                p_dof = in_dir / "portrait_dof.jpg"
                p_dof.write_bytes(b"dof-bytes")
                r_dof = _make_record_from_file(p_dof)
                r_dof.laplacian_var = 140.0
                r_dof.center_sharpness = 220.0
                r_dof.border_sharpness = 60.0
                r_dof.effective_sharpness = 220.0
                r_dof.edge_sharpness = 250.0
                r_dof.border_std = 26.0
                r_dof.has_bokeh_subject = True
                r_dof.night_bokeh_orbs = False
                r_dof.is_landscape_scene = False
                self._assert_roundtrip_matches(cm, det, in_dir, r_dof, "portrait_dof")

                # 6) Landscape / Sea / Boat photo (is_landscape_scene=True blocks bokeh even if subject=True)
                p_land = in_dir / "sea_boat.jpg"
                p_land.write_bytes(b"landscape-bytes")
                r_land = _make_record_from_file(p_land)
                r_land.laplacian_var = 115.0
                r_land.center_sharpness = 340.0
                r_land.border_sharpness = 30.0
                r_land.effective_sharpness = 340.0
                r_land.edge_sharpness = 390.0
                r_land.border_std = 30.0
                r_land.has_bokeh_subject = True
                r_land.night_bokeh_orbs = False
                r_land.is_landscape_scene = True
                self._assert_roundtrip_matches(cm, det, in_dir, r_land, "sharp")

    def test_real_image_analyze_batch_roundtrip_matches_100_percent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            in_dir = root / "real_imgs"
            # Boat on open blue sea -> must stay 'sharp' (never bokeh) both before and after cache reload
            sea = np.zeros((320, 480, 3), dtype=np.uint8)
            sea[:160, :, :] = (235, 190, 120)
            sea[160:, :, :] = (175, 120, 45)
            cv2.rectangle(sea, (180, 145), (300, 185), (60, 110, 165), -1)
            cv2.rectangle(sea, (180, 145), (300, 185), (20, 20, 20), 2)
            p_sea = _save_jpg(sea, in_dir / "boat_sea.jpg")

            # Genuinely blurry image
            rng = np.random.default_rng(99)
            blur_img = cv2.GaussianBlur(rng.integers(30, 220, size=(320, 480, 3), dtype=np.uint8), (31, 31), 12.0)
            p_blur = _save_jpg(blur_img, in_dir / "soft.jpg")

            with CacheManager(root / "cache.db") as cm:
                with BlurAndEyeDetector(blur_threshold=100.0) as det:
                    r1_a = _make_record_from_file(p_sea)
                    r2_a = _make_record_from_file(p_blur)
                    det.analyze_batch([r1_a, r2_a], cache_manager=cm, input_dir=in_dir)
                    self.assertFalse(r1_a.blur_cached)
                    self.assertFalse(r2_a.blur_cached)

                    # Second pass: loaded strictly from cache.db
                    r1_b = _make_record_from_file(p_sea)
                    r2_b = _make_record_from_file(p_blur)
                    det.analyze_batch([r1_b, r2_b], cache_manager=cm, input_dir=in_dir)
                    self.assertTrue(r1_b.blur_cached)
                    self.assertTrue(r2_b.blur_cached)

                    self.assertEqual(r1_b.blur_type, r1_a.blur_type)
                    self.assertEqual(r1_b.is_landscape_scene, r1_a.is_landscape_scene)
                    self.assertEqual(r1_b.has_bokeh_subject, r1_a.has_bokeh_subject)
                    self.assertEqual(r1_b.night_bokeh_orbs, r1_a.night_bokeh_orbs)
                    self.assertAlmostEqual(r1_b.edge_sharpness, r1_a.edge_sharpness, places=2)
                    self.assertNotEqual(r1_b.blur_type, "bokeh")

                    self.assertEqual(r2_b.blur_type, r2_a.blur_type)
                    self.assertEqual(r2_b.is_blurry, r2_a.is_blurry)

    def test_legacy_db_schema_migration_preserves_existing_rows_and_adds_new_columns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "legacy_cache.db"
            in_dir = root / "old_album"
            in_dir.mkdir()
            legacy_file = in_dir / "old_photo.jpg"
            legacy_file.write_bytes(b"legacy-data")
            st = legacy_file.stat()

            # Create a legacy pre-v1.8.0.83 photo_cache table WITHOUT the 4 new columns
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE photo_cache (
                    input_dir TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    captured_at TEXT,
                    timestamp_source TEXT,
                    width INTEGER DEFAULT 0,
                    height INTEGER DEFAULT 0,
                    blur_done INTEGER DEFAULT 0,
                    laplacian_var REAL,
                    face_laplacian_var REAL,
                    effective_sharpness REAL,
                    faces_detected INTEGER DEFAULT 0,
                    eyes_closed INTEGER DEFAULT 0,
                    eye_blink_score REAL,
                    phash TEXT,
                    siglip_embedding BLOB,
                    embedding_dim INTEGER,
                    embedding_model TEXT,
                    quality_score REAL,
                    exposure_score REAL,
                    contrast_score REAL,
                    category TEXT,
                    reject_reason TEXT,
                    destination_path TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (input_dir, file_path)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    blur_done, laplacian_var, effective_sharpness, updated_at
                ) VALUES (?, ?, ?, ?, 1, 220.0, 220.0, '2026-01-01T00:00:00')
                """,
                (normalize_path_key(in_dir), normalize_path_key(legacy_file), st.st_size, st.st_mtime_ns),
            )
            conn.commit()
            conn.close()

            # Open with CacheManager -> MUST migrate non-destructively!
            with CacheManager(db_path) as cm:
                cols = {r[1] for r in cm._conn.execute("PRAGMA table_info(photo_cache)").fetchall()}
                for required_col in ("edge_sharpness", "has_bokeh_subject", "night_bokeh_orbs", "is_landscape_scene"):
                    self.assertIn(required_col, cols)

                # Existing legacy row must still exist!
                legacy_row = cm.get_cached_photo_row(in_dir, legacy_file, st.st_size, st.st_mtime_ns)
                self.assertIsNotNone(legacy_row)
                self.assertAlmostEqual(float(legacy_row["laplacian_var"]), 220.0)

                # New row with all 4 new columns must round-trip cleanly on the migrated DB
                new_file = in_dir / "migrated_sharp.jpg"
                new_file.write_bytes(b"new-data-123")
                rec = _make_record_from_file(new_file)
                rec.laplacian_var = 92.0
                rec.center_sharpness = 270.0
                rec.border_sharpness = 32.0
                rec.effective_sharpness = 270.0
                rec.edge_sharpness = 305.0
                rec.border_std = 29.0
                rec.has_bokeh_subject = False
                rec.night_bokeh_orbs = False
                rec.is_landscape_scene = True
                det = BlurAndEyeDetector(blur_threshold=100.0)
                self._assert_roundtrip_matches(cm, det, in_dir, rec, "sharp")


class TestV18083AndroidCacheParityAndCiWorkflow(unittest.TestCase):
    def test_android_cache_db_and_photo_engine_persist_new_metrics(self) -> None:
        java_dir = Path(__file__).resolve().parent.parent / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai"
        cache_java = (java_dir / "CacheDb.java").read_text(encoding="utf-8")
        engine_java = (java_dir / "PhotoEngine.java").read_text(encoding="utf-8")

        m_ver = re.search(r"DB_VERSION\s*=\s*(\d+)", cache_java)
        self.assertIsNotNone(m_ver)
        self.assertGreaterEqual(int(m_ver.group(1)), 5)
        for col in ("edge_sharpness", "has_bokeh_subject", "night_bokeh_orbs", "is_landscape_scene"):
            self.assertIn(col, cache_java)
        for fld in ("cp.edgeSharpness", "cp.hasBokehSubject", "cp.nightBokehOrbs", "cp.isLandscapeScene"):
            self.assertIn(fld, engine_java)

    def test_ci_workflow_runs_new_feature_test_suites(self) -> None:
        ci_path = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
        ci_text = ci_path.read_text(encoding="utf-8")
        self.assertIn("tests/test_platform_fallback.py", ci_text)
        self.assertIn("tests/test_v1_8_0_81_ai_and_ui_upgrades.py", ci_text)
        self.assertIn("tests/test_v1_8_0_82_nav_bokeh_cleanup_update_tts.py", ci_text)
        self.assertIn("tests/test_v1_8_0_83_cache_roundtrip_and_ci.py", ci_text)


if __name__ == "__main__":
    unittest.main()
