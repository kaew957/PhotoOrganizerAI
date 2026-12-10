"""Tests for SQLite CacheManager, Pause/Resume, Stop & App Restart Recovery, and UI Resume Banner."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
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
    cv2.putText(img, f"IMG-{seed}", (20 + shift_x, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    return img


def _save_jpg(bgr: np.ndarray, path: Path, dt: datetime) -> None:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    exif = pil_img.getexif()
    exif[306] = dt.strftime("%Y:%m:%d %H:%M:%S")
    exif[36867] = dt.strftime("%Y:%m:%d %H:%M:%S")
    pil_img.save(path, quality=95, exif=exif)


class TestCacheAndPauseResume(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_cache_test_"))
        self.input_dir = self.tmp_dir / "input"
        self.output_dir = self.tmp_dir / "output"
        self.db_path = self.tmp_dir / "cache.db"
        self.input_dir.mkdir(parents=True, exist_ok=True)

        base_dt = datetime(2026, 7, 1, 9, 0, 0)
        # 3 sharp burst shots (Set A) + 1 exact duplicate + 1 blurry + 2 separate scenes (Set B & C)
        a1 = _make_sharp_image(100, shift_x=0)
        a2 = np.clip(_make_sharp_image(101, shift_x=24).astype(np.float32) * 0.78, 0, 255).astype(np.uint8)
        a3 = np.clip(_make_sharp_image(102, shift_x=48).astype(np.float32) * 0.85, 0, 255).astype(np.uint8)
        blurry = cv2.GaussianBlur(_make_sharp_image(200), (31, 31), 12.0)
        b1 = _make_sharp_image(300, shift_x=0)
        c1 = _make_sharp_image(400, shift_x=0)

        _save_jpg(a1, self.input_dir / "a1.jpg", base_dt)
        _save_jpg(a1.copy(), self.input_dir / "a1_dup.jpg", base_dt + timedelta(seconds=1))
        _save_jpg(a2, self.input_dir / "a2.jpg", base_dt + timedelta(seconds=2))
        _save_jpg(a3, self.input_dir / "a3.jpg", base_dt + timedelta(seconds=3))
        _save_jpg(blurry, self.input_dir / "blurry.jpg", base_dt + timedelta(seconds=5))
        _save_jpg(b1, self.input_dir / "b1.jpg", base_dt + timedelta(seconds=40))
        _save_jpg(c1, self.input_dir / "c1.jpg", base_dt + timedelta(seconds=80))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _deterministic_vec(path: Path) -> list[float]:
        if path.name.startswith("a"):
            return [0.99, 0.14, 0.0, 0.0]
        if path.name.startswith("b"):
            return [0.0, 0.0, 0.99, 0.14]
        return [0.0, 0.99, 0.0, 0.14]

    def test_cache_manager_blob_and_invalidation(self) -> None:
        img_path = self.input_dir / "a1.jpg"
        st = img_path.stat()
        rec = PhotoRecord(
            path=img_path,
            captured_at=datetime(2026, 7, 1, 9, 0, 0),
            width=320,
            height=240,
            file_size=st.st_size,
            mtime_ns=st.st_mtime_ns,
            laplacian_var=412.5,
            effective_sharpness=412.5,
            phash="abcdef0123456789",
        )
        vec = np.array([0.25, -0.5, 0.75, 0.125], dtype=np.float32)

        with CacheManager(self.db_path) as cm:
            cm.upsert_scan_metadata(self.input_dir, rec)
            cm.save_blur_result(self.input_dir, rec)
            cm.save_phash(self.input_dir, rec)
            cm.save_embedding(self.input_dir, rec, vec, config.SIGLIP_MODEL_NAME)

            loaded_vec = cm.get_embedding(self.input_dir, rec, config.SIGLIP_MODEL_NAME)
            self.assertIsNotNone(loaded_vec)
            np.testing.assert_allclose(loaded_vec, vec, rtol=1e-6, atol=1e-6)

            # Mutate file on disk -> mtime/size fingerprint changes -> cache must invalidate!
            time.sleep(0.02)
            with open(img_path, "ab") as f:
                f.write(b"\x00")
            new_st = img_path.stat()
            rec_modified = PhotoRecord(
                path=img_path,
                captured_at=rec.captured_at,
                file_size=new_st.st_size,
                mtime_ns=new_st.st_mtime_ns,
            )
            self.assertIsNone(
                cm.get_cached_photo_row(self.input_dir, img_path, rec_modified.file_size, rec_modified.mtime_ns)
            )
            self.assertIsNone(cm.get_embedding(self.input_dir, rec_modified, config.SIGLIP_MODEL_NAME))

            deleted = cm.clear_cache(self.input_dir)
            self.assertEqual(deleted, 1)
            self.assertFalse(cm.get_resume_summary(self.input_dir).has_cache)

    def test_pause_and_resume_in_session(self) -> None:
        paused_confirmed = threading.Event()
        computed_count = 0

        with CacheManager(self.db_path) as cm:
            def slow_embed(paths: list[Path]) -> np.ndarray:
                nonlocal computed_count
                vecs = []
                for p in paths:
                    time.sleep(0.06)
                    computed_count += 1
                    vecs.append(self._deterministic_vec(p))
                    if computed_count == 2:
                        # Trigger Pause right after the 2nd image finishes
                        pipeline.pause()
                return np.asarray(vecs, dtype=np.float32)

            grouper = SigLIPSetGrouper(batch_size=1, embed_fn=slow_embed)
            pipeline = PhotoPipeline(cache_manager=cm, grouper=grouper)

            state_history: list[str] = []
            result_holder: dict[str, object] = {}

            def on_state(state: str, _msg: str) -> None:
                state_history.append(state)
                if state == "paused":
                    paused_confirmed.set()

            def worker() -> None:
                result_holder["res"] = pipeline.run(
                    input_dir=self.input_dir,
                    output_dir=self.output_dir,
                    mode="copy",
                    state_callback=on_state,
                )

            t = threading.Thread(target=worker, daemon=True)
            t.start()

            # Wait until pipeline cleanly halts in paused state
            self.assertTrue(paused_confirmed.wait(timeout=15.0), "Pipeline did not enter paused state in time")
            count_at_pause = computed_count
            time.sleep(0.25)
            # Must NOT continue computing while paused
            self.assertEqual(computed_count, count_at_pause)

            # Verify SQLite was flushed with paused checkpoint & embeddings while paused
            with CacheManager(self.db_path) as inspector:
                summary = inspector.get_resume_summary(self.input_dir)
                self.assertTrue(summary.is_unfinished)
                self.assertEqual(summary.status, "paused")
                self.assertGreaterEqual(summary.embedding_done_count, 2)

            # Now resume and let it finish
            pipeline.resume()
            t.join(timeout=20.0)
            self.assertFalse(t.is_alive(), "Pipeline did not finish after resume")

            res = result_holder["res"]
            self.assertFalse(res.cancelled)
            self.assertEqual(res.total_scanned, 7)
            self.assertEqual(len(res.best_picks), 3)  # Sets A, B, C
            self.assertEqual(len(res.review_sets), 2)  # a2, a3
            self.assertEqual(len(res.duplicates), 1)   # a1_dup
            self.assertEqual(len(res.blurry_or_closed_eyes), 1)  # blurry
            self.assertIn("paused", state_history)
            self.assertEqual(cm.get_resume_summary(self.input_dir).status, "completed")

    def test_stop_and_restart_app_resumes_from_sqlite_without_recomputing(self) -> None:
        # ---- Session 1: Run partially and stop mid-SigLIP (simulating app close) ----
        run1_embedded: list[str] = []
        with CacheManager(self.db_path) as cm1:
            def embed_run1(paths: list[Path]) -> np.ndarray:
                vecs = []
                for p in paths:
                    run1_embedded.append(p.name)
                    vecs.append(self._deterministic_vec(p))
                    if len(run1_embedded) >= 2:
                        # Stop right after 2 embeddings are computed and committed
                        pipeline1.stop()
                return np.asarray(vecs, dtype=np.float32)

            grouper1 = SigLIPSetGrouper(batch_size=1, embed_fn=embed_run1)
            pipeline1 = PhotoPipeline(cache_manager=cm1, grouper=grouper1)
            res1 = pipeline1.run(input_dir=self.input_dir, output_dir=self.output_dir, mode="copy")
            self.assertTrue(res1.cancelled)
            self.assertEqual(len(run1_embedded), 2)

        # ---- Session 2: Brand-new CacheManager & PhotoPipeline (simulating app reopen) ----
        run2_embedded: list[str] = []
        with CacheManager(self.db_path) as cm2:
            summary = cm2.get_resume_summary(self.input_dir)
            self.assertTrue(summary.has_cache)
            self.assertTrue(summary.is_unfinished)
            self.assertEqual(summary.blur_done_count, 7)
            self.assertEqual(summary.embedding_done_count, 2)

            def embed_run2(paths: list[Path]) -> np.ndarray:
                vecs = []
                for p in paths:
                    run2_embedded.append(p.name)
                    vecs.append(self._deterministic_vec(p))
                return np.asarray(vecs, dtype=np.float32)

            grouper2 = SigLIPSetGrouper(batch_size=1, embed_fn=embed_run2)
            pipeline2 = PhotoPipeline(cache_manager=cm2, grouper=grouper2)
            res2 = pipeline2.run(input_dir=self.input_dir, output_dir=self.output_dir, mode="copy")

            self.assertFalse(res2.cancelled)
            # Zero overlap: photos embedded in Session 1 MUST NOT be recomputed in Session 2!
            self.assertTrue(set(run1_embedded).isdisjoint(set(run2_embedded)))
            self.assertEqual(res2.cache_hits_blur, 7)
            self.assertEqual(res2.cache_hits_phash, 6)
            self.assertEqual(res2.cache_hits_embedding, 2)
            # Remaining 3 unique photos were embedded in Session 2 (total 5 unique non-blurry photos)
            self.assertEqual(len(run2_embedded), 3)

            # Final organized output is complete & accurate
            self.assertEqual(len(res2.best_picks), 3)
            self.assertEqual(len(res2.review_sets), 2)
            self.assertEqual(len(res2.duplicates), 1)
            self.assertEqual(len(res2.blurry_or_closed_eyes), 1)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_BEST_PICKS).glob("*.jpg"))), 3)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_REVIEW_SETS).rglob("*.jpg"))), 2)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_DUPLICATES).glob("*.jpg"))), 1)
            self.assertEqual(len(list((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).glob("*.jpg"))), 1)

    def test_ui_resume_banner_and_buttons(self) -> None:
        # Seed a paused checkpoint in temp cache.db
        with CacheManager(self.db_path) as cm:
            img_path = self.input_dir / "a1.jpg"
            st = img_path.stat()
            rec = PhotoRecord(
                path=img_path,
                captured_at=datetime(2026, 7, 1, 9, 0, 0),
                file_size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                laplacian_var=300.0,
                effective_sharpness=300.0,
            )
            cm.save_blur_result(self.input_dir, rec)
            cm.update_checkpoint(
                input_dir=self.input_dir,
                output_dir=self.output_dir,
                blur_threshold=100.0,
                mode="copy",
                status="paused",
                last_stage="blur_detection",
                total_files=7,
                processed_files=1,
            )

        import main as app_main

        app = app_main.PhotoOrganizerApp(cache_db_path=self.db_path)
        try:
            app._input_var.set(str(self.input_dir))
            app.update_idletasks()
            banner_text = app._resume_banner_var.get()
            self.assertIn("พบข้อมูลที่สแกนค้างไว้", banner_text)
            self.assertEqual(app._btn_resume.cget("state"), "normal")
            self.assertEqual(app._btn_pause.cget("state"), "disabled")
            self.assertEqual(app._btn_clear_cache.cget("state"), "normal")
        finally:
            app._on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
