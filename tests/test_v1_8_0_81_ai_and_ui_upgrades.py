"""Comprehensive unit tests for PhotoOrganizerAI v1.8.0.81 upgrades (AI + UI/UX, Windows & Android)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

import config
import web_app
from core.blur_detector import BlurAndEyeDetector, analyze_photography_blur, classify_blur_type
from core.models import PhotoRecord
from core.set_grouper import SigLIPSetGrouper, find_duplicates_phash


def _save_jpg(arr_bgr: np.ndarray, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", arr_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    path.write_bytes(buf.tobytes())
    return path


class TestFolderVisibilityAndRecursiveCounts(unittest.TestCase):
    def test_android_album_discovery_includes_all_media_roots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dummy = np.full((64, 64, 3), 120, dtype=np.uint8)
            _save_jpg(dummy, root / "DCIM" / "Camera" / "cam1.jpg")
            _save_jpg(dummy, root / "Pictures" / "LINE" / "line1.jpg")
            _save_jpg(dummy, root / "Pictures" / "Instagram" / "ig1.jpg")
            _save_jpg(dummy, root / "Pictures" / "Facebook" / "fb1.jpg")
            _save_jpg(dummy, root / "Pictures" / "Messenger" / "msg1.jpg")
            _save_jpg(dummy, root / "Download" / "sub1" / "sub2" / "dl1.jpg")
            _save_jpg(dummy, root / "Movies" / "poster.jpg")
            _save_jpg(dummy, root / "Android" / "media" / "com.whatsapp" / "WhatsApp Images" / "wa1.jpg")

            folders = web_app._discover_quick_folders(base_root=root)
            paths = {Path(f["path"]).resolve() for f in folders}
            self.assertIn((root / "DCIM" / "Camera").resolve(), paths)
            self.assertIn((root / "Pictures" / "LINE").resolve(), paths)
            self.assertIn((root / "Pictures" / "Instagram").resolve(), paths)
            self.assertIn((root / "Pictures" / "Facebook").resolve(), paths)
            self.assertIn((root / "Pictures" / "Messenger").resolve(), paths)
            self.assertIn((root / "Movies").resolve(), paths)
            self.assertIn((root / "Android" / "media" / "com.whatsapp" / "WhatsApp Images").resolve(), paths)

            # Recursive count must find nested image inside Download/sub1/sub2/dl1.jpg
            dl_entry = next(f for f in folders if Path(f["path"]).resolve() == (root / "Download").resolve())
            self.assertEqual(dl_entry["photo_count"], 1)

    def test_windows_drives_and_standard_folders(self) -> None:
        items = web_app._list_windows_drives_and_standard_folders()
        self.assertIsInstance(items, list)
        # On Windows at least C:\ should exist
        if web_app.os.name == "nt":
            paths = [it["path"].upper() for it in items]
            self.assertTrue(any(p.startswith("C:\\") for p in paths))


class TestBlurAndBokehAccuracy(unittest.TestCase):
    def test_sharp_photo_with_large_smooth_sky_not_blurry_at_100(self) -> None:
        # Top 70% completely smooth blue sky, bottom 30% sharp textured skyline
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:336, :, :] = (230, 180, 110)  # smooth blue sky (BGR)
        rng = np.random.default_rng(42)
        skyline = rng.integers(20, 235, size=(144, 640, 3), dtype=np.uint8)
        # Add crisp building edges
        for x in range(20, 620, 40):
            cv2.rectangle(skyline, (x, 10), (x + 25, 130), (255, 255, 255), 2)
        img[336:, :, :] = skyline

        metrics = analyze_photography_blur(img)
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
        )
        self.assertEqual(btype, "sharp")

    def test_genuinely_blurry_photo_flagged_at_100(self) -> None:
        rng = np.random.default_rng(7)
        base = rng.integers(40, 215, size=(400, 500, 3), dtype=np.uint8)
        blurry = cv2.GaussianBlur(base, (31, 31), 12.0)
        with tempfile.TemporaryDirectory() as td:
            p = _save_jpg(blurry, Path(td) / "blurry.jpg")
            rec = PhotoRecord(path=p, captured_at=datetime.now())
            with BlurAndEyeDetector(blur_threshold=100.0) as det:
                det.analyze_photo(rec)
            self.assertTrue(rec.is_blurry)
            self.assertIn(rec.blur_type, ("soft_blur", "motion_blur"))

    def test_general_sharp_scene_never_classified_as_bokeh(self) -> None:
        # Sharp architectural/table scene with texture across both center and border
        rng = np.random.default_rng(123)
        img = rng.integers(30, 220, size=(480, 640, 3), dtype=np.uint8)
        for y in range(20, 460, 40):
            cv2.line(img, (0, y), (640, y), (240, 240, 240), 2)
        for x in range(20, 620, 40):
            cv2.line(img, (x, 0), (x, 480), (20, 20, 20), 2)
        metrics = analyze_photography_blur(img)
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
        )
        self.assertEqual(btype, "sharp")

    def test_strict_bokeh_requires_subject_or_night_orbs(self) -> None:
        # Without subject cue or night orbs, even low-border high-center should NOT be classified as bokeh
        btype_no_subj, _ = classify_blur_type(
            global_lap=120.0,
            center_lap=350.0,
            border_lap=45.0,
            subject_lap=350.0,
            motion_ratio=1.0,
            bokeh_score=0.05,
            threshold=100.0,
            border_std=32.0,
            has_bokeh_subject=False,
            night_bokeh_orbs=False,
        )
        self.assertNotEqual(btype_no_subj, "bokeh")

        # With portrait/flower subject cue + strongly melted background -> bokeh
        btype_subj, _ = classify_blur_type(
            global_lap=120.0,
            center_lap=350.0,
            border_lap=45.0,
            subject_lap=350.0,
            motion_ratio=1.0,
            bokeh_score=0.0,
            threshold=100.0,
            border_std=32.0,
            has_bokeh_subject=True,
            night_bokeh_orbs=False,
        )
        self.assertEqual(btype_subj, "bokeh")

        # With night bokeh orbs -> bokeh
        btype_night, _ = classify_blur_type(
            global_lap=120.0,
            center_lap=350.0,
            border_lap=45.0,
            subject_lap=350.0,
            motion_ratio=1.0,
            bokeh_score=0.05,
            threshold=100.0,
            border_std=32.0,
            has_bokeh_subject=False,
            night_bokeh_orbs=True,
        )
        self.assertEqual(btype_night, "bokeh")


class TestDuplicatesAndSetsGrouping(unittest.TestCase):
    def test_duplicates_require_strict_match_and_gallery_enforces_at_least_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            rng = np.random.default_rng(55)
            img1 = rng.integers(10, 245, size=(300, 400, 3), dtype=np.uint8)
            cv2.circle(img1, (200, 150), 60, (255, 220, 40), -1)
            p1 = _save_jpg(img1, d / "orig.jpg")
            p1_copy = _save_jpg(img1, d / "dup.jpg")

            # Different photo with different aspect ratio
            img2 = rng.integers(10, 245, size=(400, 250, 3), dtype=np.uint8)
            p2 = _save_jpg(img2, d / "other.jpg")

            now = datetime(2026, 12, 16, 10, 0, 0)
            r1 = PhotoRecord(path=p1, captured_at=now, width=400, height=300, file_size=p1.stat().st_size, effective_sharpness=300.0)
            r1_dup = PhotoRecord(path=p1_copy, captured_at=now + timedelta(seconds=1), width=400, height=300, file_size=p1_copy.stat().st_size, effective_sharpness=250.0)
            r2 = PhotoRecord(path=p2, captured_at=now + timedelta(seconds=2), width=250, height=400, file_size=p2.stat().st_size, effective_sharpness=280.0)

            uniq, dups = find_duplicates_phash([r1, r1_dup, r2])
            self.assertEqual(len(dups), 1)
            self.assertEqual(len(uniq), 2)
            self.assertIsNotNone(dups[0].dup_group_id)
            self.assertEqual(dups[0].dup_group_id, r1.dup_group_id)
            self.assertEqual(dups[0].dup_group_size, 2)

            # Verify gallery payload for 3_Duplicates includes original + dup (>= 2) and hides singletons
            state = web_app.MobileAppState(cache_db_path=d / "cache.db", trash_dir=d / "trash")
            try:
                r1.category = config.FOLDER_BEST_PICKS
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(r1.path)] = r1
                state.gallery_items[config.FOLDER_DUPLICATES][web_app.normalize_path_key(dups[0].path)] = dups[0]

                # Add an orphan singleton duplicate (no original in gallery) -> MUST be hidden!
                orphan = PhotoRecord(path=p2, captured_at=now, category=config.FOLDER_DUPLICATES, dup_group_id=99, dup_group_size=1)
                state.gallery_items[config.FOLDER_DUPLICATES][web_app.normalize_path_key(orphan.path)] = orphan

                payload = state.get_gallery_payload(config.FOLDER_DUPLICATES)
                self.assertEqual(payload["total"], 2)
                gids = {it["dup_group_id"] for it in payload["items"]}
                self.assertEqual(gids, {dups[0].dup_group_id})
                self.assertTrue(any(it["is_dup_original"] for it in payload["items"]))
            finally:
                state.cache_manager.close()

    def test_sets_enforce_capture_time_window_and_hide_singletons(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            t0 = datetime(2026, 12, 16, 10, 0, 0)
            p1 = d / "s1.jpg"
            p2 = d / "s2.jpg"
            p3 = d / "next_day.jpg"
            for p in (p1, p2, p3):
                p.write_bytes(b"jpg")

            recs = [
                PhotoRecord(path=p1, captured_at=t0),
                PhotoRecord(path=p2, captured_at=t0 + timedelta(minutes=10)),  # within 20 min
                PhotoRecord(path=p3, captured_at=t0 + timedelta(hours=26)),    # different day!
            ]

            def same_embed(paths: list[Path]) -> np.ndarray:
                return np.tile(np.array([[1.0, 0.0, 0.0]], dtype=np.float32), (len(paths), 1))

            grouper = SigLIPSetGrouper(
                similarity_threshold=0.90,
                max_time_gap_seconds=20 * 60.0,
                embed_fn=same_embed,
            )
            sets = grouper.group_into_sets(recs)
            self.assertEqual(len(sets), 2)
            self.assertEqual(len(sets[0].photos), 2)
            self.assertEqual(len(sets[1].photos), 1)

            # Gallery Review Sets must hide singleton set #2
            state = web_app.MobileAppState(cache_db_path=d / "cache.db", trash_dir=d / "trash")
            try:
                recs[0].category = config.FOLDER_BEST_PICKS
                recs[0].set_rank = 1
                recs[1].category = config.FOLDER_REVIEW_SETS
                recs[1].set_rank = 2
                recs[2].category = config.FOLDER_REVIEW_SETS
                recs[2].set_rank = 1
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(recs[0].path)] = recs[0]
                state.gallery_items[config.FOLDER_REVIEW_SETS][web_app.normalize_path_key(recs[1].path)] = recs[1]
                state.gallery_items[config.FOLDER_REVIEW_SETS][web_app.normalize_path_key(recs[2].path)] = recs[2]

                payload = state.get_gallery_payload(config.FOLDER_REVIEW_SETS)
                self.assertEqual(payload["total"], 2)
                self.assertEqual({it["set_id"] for it in payload["items"]}, {1})
            finally:
                state.cache_manager.close()


class TestUiUxAndAndroidParity(unittest.TestCase):
    def test_guide_nav_bar_back_forward_arrows_and_ai_secretary_ux(self) -> None:
        html = web_app.MOBILE_HTML
        # Req 6: Guide shows main bottom nav + Back to Home button
        self.assertIn('id="btnGuideBackHome"', html)
        self.assertIn("← กลับหน้าแรก (Scan)", html)
        self.assertIn("z-index: 65;", html)
        self.assertIn("bottom: calc(4.4rem + var(--safe-bottom));", html)

        # Req 7 (v1.8.0.82): Replaced topbar ← → arrows with Slide-Down Quick Navigation Menu
        self.assertNotIn('id="btnNavBack"', html)
        self.assertNotIn('id="btnNavForward"', html)
        self.assertIn('id="btnQuickNavMenu"', html)
        self.assertIn('id="quickNavDrawer"', html)

        # Req 8: No auto-search/TTS on keystroke, stopSpeech on new search, dark opaque sec-bubble
        on_input_idx = html.index("function onGuideSearchInput()")
        on_input_body = html[on_input_idx : on_input_idx + 500]
        self.assertNotIn("setTimeout(() => { runGuideAiSearch(); }", on_input_body)
        run_search_idx = html.index("async function runGuideAiSearch(opts)")
        run_search_body = html[run_search_idx : run_search_idx + 500]
        self.assertIn("AiSecretary.stopSpeech()", run_search_body)
        self.assertIn("background: rgba(15, 23, 42, 0.96);", html)

        # Req 2: Gallery badge readable without single-line ellipsis truncation
        badge_idx = html.index(".pcard-badge {")
        badge_css = html[badge_idx : badge_idx + 350]
        self.assertIn("white-space: normal;", badge_css)
        self.assertNotIn("text-overflow: ellipsis;", badge_css)

        # Req 4: Configurable Set Capture Time Window selector
        self.assertIn('id="setTimeGapSelect"', html)

    def test_android_photo_engine_parity_markers(self) -> None:
        java_path = Path(__file__).resolve().parent.parent / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "PhotoEngine.java"
        src = java_path.read_text(encoding="utf-8")
        self.assertIn("Android/media", src)
        self.assertIn("Pictures/LINE", src)
        self.assertIn("DUP_SIMILARITY_THRESHOLD = 0.96", src)
        self.assertIn("DEFAULT_MAX_TIME_GAP_MS", src)
        self.assertIn("is_dup_original", src)
        self.assertIn("nightBokehOrbs", src)
        self.assertIn("hasBokehSubject", src)
        self.assertIn("edgeSharpness", src)


if __name__ == "__main__":
    unittest.main()
