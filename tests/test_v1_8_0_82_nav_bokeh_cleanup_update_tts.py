"""Comprehensive unit tests for PhotoOrganizerAI v1.8.0.82 fixes & upgrades."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

import config
import web_app
from core.blur_detector import analyze_photography_blur, classify_blur_type
from core.models import PhotoRecord


class TestV18082SlideDownQuickNav(unittest.TestCase):
    def test_arrows_removed_and_slide_down_menu_present(self) -> None:
        html = web_app.MOBILE_HTML
        # Faded ← → arrow buttons must be completely removed from both main & guide headers
        self.assertNotIn('id="btnNavBack"', html)
        self.assertNotIn('id="btnNavForward"', html)
        self.assertNotIn('id="btnGuideNavBack"', html)
        self.assertNotIn('id="btnGuideNavForward"', html)

        # Prominent topbar & guide slide-down quick navigation menu buttons & drawer
        self.assertIn('id="btnQuickNavMenu"', html)
        self.assertIn('id="btnGuideQuickNavMenu"', html)
        self.assertIn('id="quickNavDrawer"', html)
        self.assertIn("function toggleQuickNavMenu()", html)
        self.assertIn("function quickNavGo(target)", html)

        # All 6 required pages present in the slide-down menu
        for target in ("scan", "gallery", "connect", "trash", "history", "guide"):
            self.assertIn(f'data-qnav="{target}"', html)


class TestV18082BokehStrictGate(unittest.TestCase):
    def test_boat_on_sea_and_foggy_landscape_never_classified_as_bokeh(self) -> None:
        # 1) Boat on calm blue sea under open sky
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:240, :, :] = (235, 190, 120)   # calm blue sky (BGR)
        img[240:, :, :] = (175, 120, 45)    # calm blue sea (BGR)
        # Small wooden boat in center with crisp edges
        cv2.rectangle(img, (260, 225), (380, 265), (60, 110, 165), -1)
        cv2.line(img, (320, 175), (320, 225), (245, 245, 245), 3)
        cv2.rectangle(img, (260, 225), (380, 265), (20, 20, 20), 2)

        metrics = analyze_photography_blur(img)
        self.assertGreaterEqual(metrics["is_landscape_scene"], 0.5)
        btype, _ = classify_blur_type(
            global_lap=metrics["global_lap"],
            center_lap=metrics["center_lap"],
            border_lap=metrics["border_lap"],
            subject_lap=metrics["subject_lap"],
            motion_ratio=metrics["motion_ratio"],
            bokeh_score=metrics["bokeh_score"],
            threshold=100.0,
            border_flat_ratio=metrics["border_flat_ratio"],
            border_white_ratio=metrics["border_white_ratio"],
            border_std=metrics["border_std"],
            edge_sharpness=metrics["edge_sharpness"],
            has_bokeh_subject=bool(metrics["has_subject_cue"] >= 0.5),
            night_bokeh_orbs=bool(metrics["night_bokeh_orbs"] >= 0.5),
            is_landscape_scene=bool(metrics["is_landscape_scene"] >= 0.5),
        )
        self.assertNotEqual(btype, "bokeh")
        self.assertNotEqual(btype, "portrait_dof")

        # 2) Foggy/misty open scene with low contrast & soft center
        fog = np.full((480, 640, 3), (205, 205, 205), dtype=np.uint8)
        cv2.circle(fog, (320, 240), 45, (150, 150, 155), -1)
        fog = cv2.GaussianBlur(fog, (15, 15), 4.0)
        fog_m = analyze_photography_blur(fog)
        btype_fog, _ = classify_blur_type(
            global_lap=fog_m["global_lap"],
            center_lap=fog_m["center_lap"],
            border_lap=fog_m["border_lap"],
            subject_lap=fog_m["subject_lap"],
            motion_ratio=fog_m["motion_ratio"],
            bokeh_score=fog_m["bokeh_score"],
            threshold=100.0,
            border_flat_ratio=fog_m["border_flat_ratio"],
            border_white_ratio=fog_m["border_white_ratio"],
            border_std=fog_m["border_std"],
            edge_sharpness=fog_m["edge_sharpness"],
            has_bokeh_subject=bool(fog_m["has_subject_cue"] >= 0.5),
            night_bokeh_orbs=bool(fog_m["night_bokeh_orbs"] >= 0.5),
            is_landscape_scene=bool(fog_m["is_landscape_scene"] >= 0.5),
        )
        self.assertNotEqual(btype_fog, "bokeh")

    def test_landscape_flag_hard_blocks_bokeh_even_with_subject(self) -> None:
        btype, _ = classify_blur_type(
            global_lap=140.0,
            center_lap=360.0,
            border_lap=30.0,
            subject_lap=360.0,
            motion_ratio=1.0,
            bokeh_score=0.0,
            threshold=100.0,
            border_std=32.0,
            has_bokeh_subject=True,
            night_bokeh_orbs=False,
            is_landscape_scene=True,
        )
        self.assertNotEqual(btype, "bokeh")
        self.assertNotEqual(btype, "portrait_dof")

    def test_low_center_sharpness_blocks_subject_bokeh(self) -> None:
        # Center sharpness 115 is below strict minimum close-up threshold (140) -> NOT bokeh
        btype, _ = classify_blur_type(
            global_lap=90.0,
            center_lap=115.0,
            border_lap=22.0,
            subject_lap=115.0,
            motion_ratio=1.0,
            bokeh_score=0.0,
            threshold=100.0,
            border_std=28.0,
            has_bokeh_subject=True,
            night_bokeh_orbs=False,
            is_landscape_scene=False,
        )
        self.assertNotEqual(btype, "bokeh")


class TestV18082FinalizeScopeAndRealtimeSync(unittest.TestCase):
    def test_finalize_only_touches_current_active_folder_and_clears_cache_and_gallery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder_a = root / "FolderA"
            out_a = folder_a / config.OUTPUT_SUBDIR_NAME
            folder_b = root / "FolderB"
            out_b = folder_b / config.OUTPUT_SUBDIR_NAME
            (out_a / config.FOLDER_BEST_PICKS).mkdir(parents=True)
            (out_b / config.FOLDER_BEST_PICKS).mkdir(parents=True)

            # Folder A: copy mode (orig exists) + move mode (orig missing)
            a_copy_orig = folder_a / "a_copy.jpg"
            a_copy_orig.write_bytes(b"copy-data-a")
            a_copy_dest = out_a / config.FOLDER_BEST_PICKS / "a_copy.jpg"
            a_copy_dest.write_bytes(b"copy-data-a")

            a_move_orig = folder_a / "a_move.jpg"
            a_move_dest = out_a / config.FOLDER_BEST_PICKS / "a_move.jpg"
            a_move_dest.write_bytes(b"move-data-a")

            # Folder B (other historical folder): MUST NOT be touched!
            b_orig = folder_b / "b_keep.jpg"
            b_orig.write_bytes(b"copy-data-b")
            b_dest = out_b / config.FOLDER_BEST_PICKS / "b_keep.jpg"
            b_dest.write_bytes(b"copy-data-b")

            state = web_app.MobileAppState(cache_db_path=root / "cache.db", trash_dir=root / "trash")
            try:
                now = datetime.now()
                # Seed cache & history for BOTH Folder A and Folder B
                rec_a1 = PhotoRecord(path=a_copy_orig, captured_at=now, file_size=11, mtime_ns=1, category=config.FOLDER_BEST_PICKS, destination_path=a_copy_dest)
                rec_a2 = PhotoRecord(path=a_move_orig, captured_at=now, file_size=11, mtime_ns=2, category=config.FOLDER_BEST_PICKS, destination_path=a_move_dest)
                rec_b1 = PhotoRecord(path=b_orig, captured_at=now, file_size=11, mtime_ns=3, category=config.FOLDER_BEST_PICKS, destination_path=b_dest)

                state.cache_manager.save_blur_result(folder_a, rec_a1)
                state.cache_manager.save_blur_result(folder_a, rec_a2)
                state.cache_manager.save_blur_result(folder_b, rec_b1)
                state.cache_manager.create_scan_session(folder_b, out_b, "blur", "copy", 1)
                state.cache_manager.create_scan_session(folder_a, out_a, "blur", "copy", 2)

                # Populate gallery with both A and B items, but set active folder to Folder A
                state.current_input_dir = str(folder_a)
                state.current_output_dir = str(out_a)
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(a_copy_orig)] = rec_a1
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(a_move_orig)] = rec_a2
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(b_orig)] = rec_b1
                prev_ver = state.gallery_ver

                res = state.finalize_output_to_source()
                self.assertTrue(res["ok"])
                self.assertEqual(res["redundant_deleted"], 1)
                self.assertEqual(res["moved_back"], 1)
                self.assertTrue(a_move_orig.is_file())
                self.assertFalse(a_copy_dest.exists())

                # Folder B MUST remain completely untouched!
                self.assertTrue(b_dest.is_file())
                self.assertIn(web_app.normalize_path_key(b_orig), state.gallery_items[config.FOLDER_BEST_PICKS])

                # Folder A items MUST be removed from gallery & cache.db immediately + gallery_ver bumped
                self.assertNotIn(web_app.normalize_path_key(a_copy_orig), state.gallery_items[config.FOLDER_BEST_PICKS])
                self.assertNotIn(web_app.normalize_path_key(a_move_orig), state.gallery_items[config.FOLDER_BEST_PICKS])
                self.assertGreater(state.gallery_ver, prev_ver)
                self.assertEqual(res["gallery_counts"][config.FOLDER_BEST_PICKS], 1)

                # Verify cache.db deleted Folder A rows but kept Folder B rows
                row_a = state.cache_manager.get_cached_photo_row(folder_a, a_copy_orig, 11, 1)
                row_b = state.cache_manager.get_cached_photo_row(folder_b, b_orig, 11, 3)
                self.assertIsNone(row_a)
                self.assertIsNotNone(row_b)
            finally:
                state.cache_manager.close()


class TestV18082AutoUpdateAndTtsVoices(unittest.TestCase):
    def test_os_specific_update_guide_and_post_update_congrats(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn('id="updAlertOsGuideBox"', html)
        self.assertIn("function buildOsUpdateGuide(", html)
        self.assertIn("-win64.zip", html)
        self.assertIn("-win32.zip", html)
        self.assertIn("_app_profile", html)
        self.assertIn("Install unknown apps", html)
        self.assertIn("updateCongrats:", html)
        self.assertIn("_detectPostUpdateLaunch()", html)
        self.assertIn("/api/update/ack-version", html)

    def test_young_female_tts_profiles_all_languages_and_android_parity(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("SEC_YOUNG_FEMALE_PROFILES", html)
        for token in ("premwadee", "aria", "jenny", "xiaoxiao", "nanami", "sunhi", "elvira", "denise", "katja"):
            self.assertIn(token, html)

        java_dir = Path(__file__).resolve().parent.parent / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai"
        main_java = (java_dir / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("premwadee", main_java)
        self.assertIn("th-th-x-mol", main_java)
        self.assertIn("Voice.QUALITY_HIGH", main_java)

        pe_java = (java_dir / "PhotoEngine.java").read_text(encoding="utf-8")
        self.assertIn("isLandscapeScene", pe_java)
        self.assertIn("markOutputsFinalizedForFolder", pe_java)


if __name__ == "__main__":
    unittest.main()
