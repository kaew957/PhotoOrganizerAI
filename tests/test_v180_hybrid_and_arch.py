"""End-to-End tests for v1.8.0: Hybrid MUSIQ+MediaPipe Best-Shot, 32-bit Lite Graceful Degradation,
SQLite musiq_score migration/cache hit, Modular Task lazy-loading, and Windows 64/32-bit build assets."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import config
from core.best_picker import MUSIQScorer, pick_best_in_sets, score_photo_quality
from core.cache_manager import CacheManager
from core.models import PhotoRecord, PhotoSet, TaskSelection
from core.pipeline import PhotoPipeline
from core.set_grouper import SigLIPSetGrouper


def _make_photo(path: Path, seed: int = 1, brightness: int = 128) -> None:
    rng = np.random.default_rng(seed)
    img = rng.integers(max(0, brightness - 60), min(255, brightness + 60), size=(200, 200, 3), dtype=np.uint8)
    cv2.rectangle(img, (25, 25), (175, 175), (255, 255, 255), 3)
    cv2.imwrite(str(path), img)


class TestV180HybridBestShotAndArch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.in_dir = self.root / "input"
        self.out_dir = self.root / "output"
        self.in_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "cache.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_1_hybrid_musiq_60_mediapipe_40_and_closed_eyes_penalty(self) -> None:
        p_good = self.in_dir / "good_open.jpg"
        p_blink = self.in_dir / "high_musiq_but_blink.jpg"
        p_low = self.in_dir / "low_musiq.jpg"
        _make_photo(p_good, seed=11)
        _make_photo(p_blink, seed=12)
        _make_photo(p_low, seed=13)

        fake_musiq_map = {
            p_good.name: 78.0,
            p_blink.name: 92.0,  # Higher MUSIQ, but eyes_closed=True MUST be penalized immediately!
            p_low.name: 35.0,
        }
        scorer = MUSIQScorer(score_fn=lambda p: fake_musiq_map.get(p.name, 50.0))

        now = datetime.now()
        r_good = PhotoRecord(
            path=p_good, captured_at=now, file_size=p_good.stat().st_size, mtime_ns=p_good.stat().st_mtime_ns,
            effective_sharpness=240.0, face_laplacian_var=260.0, faces_detected=1, eyes_closed=False, eye_blink_score=0.08,
        )
        r_blink = PhotoRecord(
            path=p_blink, captured_at=now + timedelta(seconds=1), file_size=p_blink.stat().st_size, mtime_ns=p_blink.stat().st_mtime_ns,
            effective_sharpness=250.0, face_laplacian_var=260.0, faces_detected=1, eyes_closed=True, eye_blink_score=0.92,
        )
        r_low = PhotoRecord(
            path=p_low, captured_at=now + timedelta(seconds=2), file_size=p_low.stat().st_size, mtime_ns=p_low.stat().st_mtime_ns,
            effective_sharpness=180.0, face_laplacian_var=150.0, faces_detected=1, eyes_closed=False, eye_blink_score=0.10,
        )

        cm = CacheManager(self.db_path)
        photo_set = PhotoSet(set_id=1, photos=[r_blink, r_low, r_good], avg_similarity=0.95)
        best_picks, review_sets, _ = pick_best_in_sets(
            sets=[photo_set],
            duplicates=[],
            blurry_or_closed=[],
            cache_manager=cm,
            input_dir=self.in_dir,
            musiq_scorer=scorer,
        )

        self.assertEqual(len(best_picks), 1)
        self.assertEqual(best_picks[0].path, p_good)
        self.assertEqual(r_good.quality_engine, "MUSIQ+MediaPipe")
        self.assertEqual(r_good.musiq_score, 78.0)
        self.assertLess(r_blink.quality_score, r_good.quality_score)

        # Verify MUSIQ score persisted to cache.db and hits cache on a second run without recomputing
        call_count = {"n": 0}

        def counting_musiq(p: Path) -> float:
            call_count["n"] += 1
            return 99.0

        r_cached = PhotoRecord(
            path=p_good, captured_at=now, file_size=p_good.stat().st_size, mtime_ns=p_good.stat().st_mtime_ns,
            effective_sharpness=240.0, face_laplacian_var=260.0, faces_detected=1, eyes_closed=False, eye_blink_score=0.08,
        )
        score_photo_quality(r_cached, musiq_scorer=MUSIQScorer(score_fn=counting_musiq), cache_manager=cm, input_dir=self.in_dir)
        self.assertEqual(call_count["n"], 0)
        self.assertTrue(r_cached.musiq_cached)
        self.assertEqual(r_cached.musiq_score, 78.0)
        cm.close()

    def test_2_graceful_degradation_32bit_lite_mode(self) -> None:
        p1 = self.in_dir / "lite_a.jpg"
        p2 = self.in_dir / "lite_b.jpg"
        _make_photo(p1, seed=21)
        _make_photo(p2, seed=21)

        with patch.object(config, "IS_32BIT", True), patch.object(config, "ENABLE_HEAVY_AI_MODELS", False):
            # MUSIQScorer must refuse to load heavy AI on 32-bit and degrade cleanly
            scorer = MUSIQScorer()
            self.assertFalse(scorer.is_available)
            self.assertIsNone(scorer.score_image(p1))

            # Full pipeline with Task 3 enabled MUST work in 32-bit Lite Mode without torch/SigLIP/pyiqa
            cm = CacheManager(self.db_path)
            pipe = PhotoPipeline(cache_manager=cm)
            res = pipe.run(
                input_dir=self.in_dir,
                output_dir=self.out_dir,
                tasks=TaskSelection(run_blur=False, run_duplicates=False, run_grouping=True),
                mode="copy",
            )
            self.assertFalse(res.cancelled)
            self.assertEqual(len(res.best_picks) + len(res.review_sets), 2)
            for rec in res.best_picks + res.review_sets:
                self.assertEqual(rec.quality_engine, "OpenCV-Lite")
            cm.close()

    def test_3_sqlite_legacy_schema_auto_migration_adds_musiq_column(self) -> None:
        legacy_db = self.root / "legacy_cache.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            """
            CREATE TABLE photo_cache (
                input_dir TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (input_dir, file_path)
            );
            """
        )
        conn.commit()
        conn.close()

        cm = CacheManager(legacy_db)
        cols = {row[1] for row in cm._conn.execute("PRAGMA table_info(photo_cache)").fetchall()}
        self.assertIn("musiq_score", cols)
        cm.close()

    def test_4_modular_task_1_and_2_never_load_siglip_or_musiq(self) -> None:
        p1 = self.in_dir / "mod_1.jpg"
        _make_photo(p1, seed=31)
        cm = CacheManager(self.db_path)
        pipe = PhotoPipeline(cache_manager=cm)
        res = pipe.run(
            input_dir=self.in_dir,
            output_dir=self.out_dir,
            tasks=TaskSelection(run_blur=True, run_duplicates=True, run_grouping=False),
            mode="copy",
        )
        self.assertFalse(res.cancelled)
        self.assertIsNone(pipe._grouper)
        self.assertIsNone(pipe._musiq_scorer)
        cm.close()

    def test_5_win64_and_win32_build_artifacts_exist(self) -> None:
        base = Path(config.BASE_DIR)
        for fname in ("requirements_win64.txt", "requirements_win32.txt", "build_win64.bat", "build_win32.bat"):
            fp = base / fname
            self.assertTrue(fp.is_file(), f"Missing required build file: {fname}")
        req64_pkgs = [ln.strip().lower() for ln in (base / "requirements_win64.txt").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
        req32_pkgs = [ln.strip().lower() for ln in (base / "requirements_win32.txt").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
        self.assertTrue(any(p.startswith("opencv-python") for p in req64_pkgs))
        self.assertTrue(any(p.startswith("onnxruntime") for p in req64_pkgs))
        self.assertTrue(any(p.startswith("pillow-heif") for p in req64_pkgs))
        self.assertTrue(any(p.startswith("certifi") for p in req64_pkgs))
        self.assertFalse(any(p.startswith("torch") for p in req64_pkgs))
        self.assertFalse(any(p.startswith("pyiqa") for p in req64_pkgs))
        self.assertFalse(any(p.startswith("torch") for p in req32_pkgs))
        self.assertFalse(any(p.startswith("pyiqa") for p in req32_pkgs))
        self.assertIn(config.ARCH_BITS, ("64bit", "32bit"))


if __name__ == "__main__":
    unittest.main()
