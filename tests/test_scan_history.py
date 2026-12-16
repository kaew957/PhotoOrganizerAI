"""Tests for Scan History & Search (SQLite scan_sessions/scan_session_files + 2-Tab UI)."""

from __future__ import annotations

import shutil
import sys
import tempfile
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
    cv2.putText(img, f"HIST-{seed}", (20 + shift_x, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    return img


def _save_jpg(bgr: np.ndarray, path: Path, dt: datetime) -> None:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    exif = pil_img.getexif()
    exif[306] = dt.strftime("%Y:%m:%d %H:%M:%S")
    exif[36867] = dt.strftime("%Y:%m:%d %H:%M:%S")
    pil_img.save(path, quality=95, exif=exif)


class TestScanHistoryAndSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_history_test_"))
        self.trip_dir = self.tmp_dir / "trip_japan"
        self.trip_out = self.tmp_dir / "trip_japan_out"
        self.studio_dir = self.tmp_dir / "studio_portrait"
        self.studio_out = self.tmp_dir / "studio_out"
        self.db_path = self.tmp_dir / "cache.db"

        self.trip_dir.mkdir(parents=True, exist_ok=True)
        self.studio_dir.mkdir(parents=True, exist_ok=True)

        base_dt = datetime(2026, 9, 10, 14, 0, 0)
        t1 = _make_sharp_image(1, shift_x=0)
        t2 = np.clip(_make_sharp_image(2, shift_x=24).astype(np.float32) * 0.78, 0, 255).astype(np.uint8)
        t_blur = cv2.GaussianBlur(_make_sharp_image(3), (31, 31), 12.0)
        t_b = _make_sharp_image(4, shift_x=0)

        _save_jpg(t1, self.trip_dir / "tokyo_a1.jpg", base_dt)
        _save_jpg(t1.copy(), self.trip_dir / "tokyo_a1_dup.jpg", base_dt + timedelta(seconds=1))
        _save_jpg(t2, self.trip_dir / "tokyo_a2.jpg", base_dt + timedelta(seconds=2))
        _save_jpg(t_blur, self.trip_dir / "tokyo_blurry.jpg", base_dt + timedelta(seconds=4))
        _save_jpg(t_b, self.trip_dir / "kyoto_b1.jpg", base_dt + timedelta(seconds=45))

        s1 = _make_sharp_image(50, shift_x=0)
        s2 = _make_sharp_image(51, shift_x=0)
        _save_jpg(s1, self.studio_dir / "portrait_01.jpg", base_dt + timedelta(hours=2))
        _save_jpg(s2, self.studio_dir / "portrait_02.jpg", base_dt + timedelta(hours=2, seconds=30))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _mock_embed(paths: list[Path]) -> np.ndarray:
        vecs = []
        for p in paths:
            if p.name.startswith("tokyo_a"):
                vecs.append([0.99, 0.14, 0.0, 0.0])
            elif p.name.startswith("kyoto"):
                vecs.append([0.0, 0.0, 0.99, 0.14])
            else:
                vecs.append([0.0, 0.99, 0.0, 0.14])
        return np.asarray(vecs, dtype=np.float32)

    def test_scan_sessions_recording_and_search_filters(self) -> None:
        with CacheManager(self.db_path) as cm:
            # Session 1: Completed full run on trip_japan
            g1 = SigLIPSetGrouper(batch_size=1, embed_fn=self._mock_embed)
            p1 = PhotoPipeline(cache_manager=cm, grouper=g1)
            r1 = p1.run(input_dir=self.trip_dir, output_dir=self.trip_out, mode="copy")
            self.assertFalse(r1.cancelled)
            self.assertIsNotNone(r1.session_id)

            # Session 2: Blur-only run on studio_portrait
            p2 = PhotoPipeline(cache_manager=cm)
            r2 = p2.run(
                input_dir=self.studio_dir,
                output_dir=self.studio_out,
                mode="copy",
                tasks=TaskSelection(run_blur=True, run_duplicates=False, run_grouping=False),
            )
            self.assertFalse(r2.cancelled)
            self.assertIsNotNone(r2.session_id)

            # List sessions ordered newest first
            sessions = cm.list_scan_sessions()
            self.assertEqual(len(sessions), 2)
            self.assertEqual(sessions[0].session_id, r2.session_id)
            self.assertEqual(sessions[1].session_id, r1.session_id)

            # Verify Session 1 counts & status
            s1 = sessions[1]
            self.assertEqual(s1.status, "Completed")
            self.assertEqual(s1.total_files, 5)
            self.assertEqual(s1.best_count, 2)
            self.assertEqual(s1.set_count, 1)
            self.assertEqual(s1.duplicate_count, 1)
            self.assertEqual(s1.blurry_count, 1)

            # Search sessions by folder name
            trip_sessions = cm.list_scan_sessions(search_query="trip_japan")
            self.assertEqual(len(trip_sessions), 1)
            self.assertEqual(trip_sessions[0].session_id, r1.session_id)

            # Search sessions by filename inside session
            kyoto_sessions = cm.list_scan_sessions(search_query="kyoto_b1")
            self.assertEqual(len(kyoto_sessions), 1)
            self.assertEqual(kyoto_sessions[0].session_id, r1.session_id)

            # Search files by filename across all sessions
            matches_a2 = cm.search_session_files(search_query="tokyo_a2")
            self.assertEqual(len(matches_a2), 1)
            self.assertEqual(matches_a2[0].original_filename, "tokyo_a2.jpg")
            self.assertEqual(matches_a2[0].category, config.FOLDER_REVIEW_SETS)
            self.assertIsNotNone(matches_a2[0].set_group_id)
            self.assertTrue(Path(matches_a2[0].destination_path).exists())

            # Search files by folder name
            studio_files = cm.search_session_files(search_query="studio_portrait")
            self.assertEqual(len(studio_files), 2)

            # Category filter tests on Session 1
            best_files = cm.search_session_files(session_id=r1.session_id, category_filter=config.FOLDER_BEST_PICKS)
            self.assertEqual(len(best_files), 2)
            blur_files = cm.search_session_files(
                session_id=r1.session_id, category_filter=config.FOLDER_BLURRY_OR_CLOSED_EYES
            )
            self.assertEqual(len(blur_files), 1)
            self.assertEqual(blur_files[0].original_filename, "tokyo_blurry.jpg")
            dup_files = cm.search_session_files(session_id=r1.session_id, category_filter=config.FOLDER_DUPLICATES)
            self.assertEqual(len(dup_files), 1)

    def test_ui_history_tab_search_filter_preview_and_load_resume(self) -> None:
        # Seed a completed session into temp cache.db
        with CacheManager(self.db_path) as cm:
            g1 = SigLIPSetGrouper(batch_size=1, embed_fn=self._mock_embed)
            p1 = PhotoPipeline(cache_manager=cm, grouper=g1)
            r1 = p1.run(input_dir=self.trip_dir, output_dir=self.trip_out, mode="copy")
            self.assertIsNotNone(r1.session_id)

        import main as app_main

        app = app_main.PhotoOrganizerApp(cache_db_path=self.db_path)
        try:
            # Switch to Scan History tab
            app._tabview.set(app_main.TAB_HISTORY)
            app._on_tab_changed()
            app.update_idletasks()

            self.assertEqual(len(app._history_sessions), 1)
            self.assertEqual(len(app._history_tree.get_children()), 5)

            # Select the session card
            app.select_history_session(app._history_sessions[0])
            app.update_idletasks()
            self.assertEqual(app._btn_history_load_resume.cget("state"), "normal")
            self.assertEqual(app._btn_history_open_output.cget("state"), "normal")

            # Live search by filename (flush debounce timer deterministically on real Tk)
            app._history_search_var.set("tokyo_blurry")
            if app._history_search_after_id is not None:
                app._execute_debounced_history_search()
            app.update_idletasks()
            self.assertEqual(len(app._history_tree.get_children()), 1)

            # Clear search & filter by Best Picks
            app._history_search_var.set("")
            if app._history_search_after_id is not None:
                app._execute_debounced_history_search()
            app._history_category_var.set("Best Picks")
            app._refresh_history_files_table()
            app.update_idletasks()
            self.assertEqual(len(app._history_tree.get_children()), 2)

            # Select first row in Treeview -> Thumbnail Preview loads & Show in Explorer enabled
            first_iid = app._history_tree.get_children()[0]
            app._history_tree.selection_set(first_iid)
            app._on_history_file_selected()
            app.update_idletasks()
            self.assertIsNotNone(app._history_thumb_img)
            self.assertEqual(app._btn_show_in_explorer.cget("state"), "normal")

            # Click "Load & Resume" -> switches to Tab 1 with Input & Output populated
            app.load_and_resume_selected_session()
            app.update_idletasks()
            self.assertEqual(app._tabview.get(), app_main.TAB_ORGANIZER)
            self.assertEqual(Path(app._input_var.get()).resolve(), self.trip_dir.resolve())
            self.assertEqual(Path(app._output_var.get()).resolve(), self.trip_out.resolve())
        finally:
            app._on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
