"""Tests for Modular Task Selection (Task 1, 2, 3 independently, sequential 1->2->3, lazy loading, and UI)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
from core.cache_manager import CacheManager
from core.models import TaskSelection
from core.pipeline import PhotoPipeline
from core.set_grouper import SigLIPSetGrouper


def _make_sharp_image(seed: int, size: tuple[int, int] = (320, 240), shift_x: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((size[1], size[0], 3), (125, 130, 135), dtype=np.uint8)
    step = 24
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                c = tuple(int(v) for v in rng.integers(35, 225, size=3))
                cv2.rectangle(img, (x + shift_x, y), (x + step + shift_x, y + step), c, -1)
    cv2.putText(img, f"MOD-{seed}", (20 + shift_x, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    return img


def _save_jpg(bgr: np.ndarray, path: Path, dt: datetime) -> None:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    exif = pil_img.getexif()
    exif[306] = dt.strftime("%Y:%m:%d %H:%M:%S")
    exif[36867] = dt.strftime("%Y:%m:%d %H:%M:%S")
    pil_img.save(path, quality=95, exif=exif)


class TestModularTasks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_modular_test_"))
        self.input_dir = self.tmp_dir / "input"
        self.output_dir = self.tmp_dir / "output"
        self.db_path = self.tmp_dir / "cache.db"
        self.input_dir.mkdir(parents=True, exist_ok=True)

        base_dt = datetime(2026, 8, 1, 12, 0, 0)
        a1 = _make_sharp_image(10, shift_x=0)
        a2 = np.clip(_make_sharp_image(11, shift_x=24).astype(np.float32) * 0.78, 0, 255).astype(np.uint8)
        blurry = cv2.GaussianBlur(_make_sharp_image(20), (31, 31), 12.0)
        b1 = _make_sharp_image(30, shift_x=0)

        _save_jpg(a1, self.input_dir / "a1.jpg", base_dt)
        _save_jpg(a1.copy(), self.input_dir / "a1_dup.jpg", base_dt + timedelta(seconds=1))
        _save_jpg(a2, self.input_dir / "a2.jpg", base_dt + timedelta(seconds=2))
        _save_jpg(blurry, self.input_dir / "blurry.jpg", base_dt + timedelta(seconds=4))
        _save_jpg(b1, self.input_dir / "b1.jpg", base_dt + timedelta(seconds=50))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _mock_embed(paths: list[Path]) -> np.ndarray:
        vecs = []
        for p in paths:
            if p.name.startswith("a"):
                vecs.append([0.99, 0.14, 0.0, 0.0])
            else:
                vecs.append([0.0, 0.0, 0.99, 0.14])
        return np.asarray(vecs, dtype=np.float32)

    def test_empty_task_selection_raises(self) -> None:
        with CacheManager(self.db_path) as cm:
            pipeline = PhotoPipeline(cache_manager=cm)
            with self.assertRaises(ValueError):
                pipeline.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    tasks=TaskSelection(run_blur=False, run_duplicates=False, run_grouping=False),
                )

    def test_task1_blur_only_skips_siglip_and_only_creates_blur_folder(self) -> None:
        with CacheManager(self.db_path) as cm:
            pipeline = PhotoPipeline(cache_manager=cm)
            res = pipeline.run(
                input_dir=self.input_dir,
                output_dir=self.output_dir,
                mode="copy",
                tasks=TaskSelection(run_blur=True, run_duplicates=False, run_grouping=False),
            )
            # SigLIP grouper was NEVER instantiated
            self.assertIsNone(pipeline._grouper)
            self.assertEqual(res.total_scanned, 5)
            self.assertEqual(len(res.blurry_or_closed_eyes), 1)
            self.assertEqual(len(res.duplicates), 0)
            self.assertEqual(len(res.best_picks), 0)
            self.assertEqual(len(res.review_sets), 0)
            self.assertGreaterEqual(len(res.comparison_pairs), 1)

            # Only 4_Blurry_or_ClosedEyes created
            self.assertTrue((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).is_dir())
            self.assertFalse((self.output_dir / config.FOLDER_DUPLICATES).exists())
            self.assertFalse((self.output_dir / config.FOLDER_BEST_PICKS).exists())
            self.assertFalse((self.output_dir / config.FOLDER_REVIEW_SETS).exists())
            self.assertEqual(len(list((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).glob("*.jpg"))), 1)

            # Cache records blur_done for all 5 photos, 0 embeddings
            summary = cm.get_resume_summary(self.input_dir)
            self.assertEqual(summary.blur_done_count, 5)
            self.assertEqual(summary.embedding_done_count, 0)

    def test_task2_duplicates_only_skips_mediapipe_and_siglip(self) -> None:
        with CacheManager(self.db_path) as cm:
            pipeline = PhotoPipeline(cache_manager=cm)
            with patch("core.blur_detector.BlurAndEyeDetector") as mock_blur_cls:
                res = pipeline.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    mode="copy",
                    tasks=TaskSelection(run_blur=False, run_duplicates=True, run_grouping=False),
                )
                mock_blur_cls.assert_not_called()

            self.assertIsNone(pipeline._grouper)
            self.assertEqual(len(res.duplicates), 1)
            self.assertEqual(len(res.blurry_or_closed_eyes), 0)
            self.assertEqual(len(res.best_picks), 0)
            self.assertEqual(len(res.comparison_pairs), 1)

            self.assertTrue((self.output_dir / config.FOLDER_DUPLICATES).is_dir())
            self.assertFalse((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).exists())
            self.assertFalse((self.output_dir / config.FOLDER_BEST_PICKS).exists())
            self.assertEqual(len(list((self.output_dir / config.FOLDER_DUPLICATES).glob("*.jpg"))), 1)

    def test_task3_grouping_only_skips_mediapipe_and_computes_sharpness_for_best_pick(self) -> None:
        with CacheManager(self.db_path) as cm:
            grouper = SigLIPSetGrouper(batch_size=1, embed_fn=self._mock_embed)
            pipeline = PhotoPipeline(cache_manager=cm, grouper=grouper)
            with patch("core.blur_detector.BlurAndEyeDetector") as mock_blur_cls:
                res = pipeline.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    mode="copy",
                    tasks=TaskSelection(run_blur=False, run_duplicates=False, run_grouping=True),
                )
                mock_blur_cls.assert_not_called()

            self.assertGreaterEqual(len(res.best_picks), 2)
            # Even without Task 1, best_picker computed Laplacian sharpness on-the-fly
            for rec in res.best_picks:
                self.assertGreater(rec.effective_sharpness, 0.0)
                self.assertGreater(rec.quality_score, 0.0)

            self.assertTrue((self.output_dir / config.FOLDER_BEST_PICKS).is_dir())
            self.assertTrue((self.output_dir / config.FOLDER_REVIEW_SETS).is_dir())
            self.assertFalse((self.output_dir / config.FOLDER_DUPLICATES).exists())
            self.assertFalse((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).exists())

    def test_sequential_step_by_step_1_then_2_then_3_via_cache(self) -> None:
        """Running Task 1 -> Task 2 -> Task 3 separately in Copy mode matches All-in-One via cache.db."""
        embedded_paths: list[str] = []

        def tracking_embed(paths: list[Path]) -> np.ndarray:
            for p in paths:
                embedded_paths.append(p.name)
            return self._mock_embed(paths)

        with CacheManager(self.db_path) as cm:
            # Step 1: Blur Only
            p1 = PhotoPipeline(cache_manager=cm)
            r1 = p1.run(
                input_dir=self.input_dir,
                output_dir=self.output_dir,
                mode="copy",
                tasks=TaskSelection(run_blur=True, run_duplicates=False, run_grouping=False),
            )
            self.assertEqual(len(r1.blurry_or_closed_eyes), 1)
            self.assertEqual(r1.blurry_or_closed_eyes[0].path.name, "blurry.jpg")

            # Step 2: Duplicates Only (must skip blurry.jpg using cache.db, without MediaPipe!)
            p2 = PhotoPipeline(cache_manager=cm)
            with patch("core.blur_detector.BlurAndEyeDetector") as mock_blur:
                r2 = p2.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    mode="copy",
                    tasks=TaskSelection(run_blur=False, run_duplicates=True, run_grouping=False),
                )
                mock_blur.assert_not_called()
            self.assertEqual(len(r2.duplicates), 1)
            self.assertIn(r2.duplicates[0].path.name, {"a1.jpg", "a1_dup.jpg"})

            # Step 3: Grouping Only (must skip BOTH blurry.jpg AND duplicate from cache.db!)
            grouper = SigLIPSetGrouper(batch_size=1, embed_fn=tracking_embed)
            p3 = PhotoPipeline(cache_manager=cm, grouper=grouper)
            with patch("core.blur_detector.BlurAndEyeDetector") as mock_blur:
                r3 = p3.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    mode="copy",
                    tasks=TaskSelection(run_blur=False, run_duplicates=False, run_grouping=True),
                )
                mock_blur.assert_not_called()

            # Blurry & duplicate were excluded -> only 3 clean unique photos sent to SigLIP!
            self.assertEqual(len(embedded_paths), 3)
            self.assertNotIn("blurry.jpg", embedded_paths)
            self.assertEqual(len(r3.best_picks), 2)   # Set A best + Set B best
            self.assertEqual(len(r3.review_sets), 1)  # Set A alt

            # All 4 folders now populated cleanly
            self.assertEqual(len(list((self.output_dir / config.FOLDER_BEST_PICKS).glob("*.jpg"))), 2)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_REVIEW_SETS).rglob("*.jpg"))), 1)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_DUPLICATES).glob("*.jpg"))), 1)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).glob("*.jpg"))), 1)

    def test_ui_task_checkboxes_and_shortcuts(self) -> None:
        import main as app_main

        app = app_main.PhotoOrganizerApp(cache_db_path=self.db_path)
        try:
            app.update_idletasks()
            # Default: All 3 tasks checked
            t = app.get_selected_tasks()
            self.assertTrue(t.run_blur and t.run_duplicates and t.run_grouping)
            self.assertEqual(app._blur_slider.cget("state"), "normal")

            # Click "Clear" shortcut -> all unchecked, blur slider disabled
            app.clear_task_selection()
            t = app.get_selected_tasks()
            self.assertFalse(t.any_selected())
            self.assertEqual(app._blur_slider.cget("state"), "disabled")

            # Select only Task 2 (Duplicates) -> blur slider stays disabled
            app._task_dup_var.set(True)
            app._on_task_selection_change()
            t = app.get_selected_tasks()
            self.assertEqual((t.run_blur, t.run_duplicates, t.run_grouping), (False, True, False))
            self.assertEqual(app._blur_slider.cget("state"), "disabled")

            # Click "All" shortcut -> all re-enabled
            app.select_all_tasks()
            t = app.get_selected_tasks()
            self.assertTrue(t.run_blur and t.run_duplicates and t.run_grouping)
            self.assertEqual(app._blur_slider.cget("state"), "normal")
        finally:
            app._on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
