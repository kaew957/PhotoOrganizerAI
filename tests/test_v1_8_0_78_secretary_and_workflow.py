"""Unit tests for v1.8.0.78: AI Secretary Locale-Aware Voice, 3-Case Interactive Guide & Wishlist,
Smart Resume & Checkpoint, Storage Saved Estimator, Smart Trip & Event Grouping, and Speed Review Mode.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import config
from core.cache_manager import CacheManager
from core.file_manager import compute_trip_groups, normalize_grouping_mode, organize_files
from core.models import PhotoRecord, PipelineResult
from core.trash_manager import estimate_storage_saved
from core.user_guide import (
    SECRETARY_GUIDE_SCRIPTS,
    SUPPORTED_GUIDE_LANGS,
    search_guide,
)
import web_app


class TestV18078SecretaryAndWorkflow(unittest.TestCase):
    """Comprehensive tests for all v1.8.0.78 upgrades."""

    def test_secretary_voice_and_scripts_cover_all_supported_languages(self) -> None:
        html = web_app.MOBILE_HTML
        # Verify AI Secretary search-bar controls, animations & speech parameters
        self.assertNotIn('id="aiSecWidget"', html)
        self.assertNotIn('id="btnSecToggle"', html)
        self.assertNotIn('id="btnSecMic"', html)
        self.assertIn('id="btnTopOpenSecChat"', html)
        self.assertIn('id="btnTopSearchMic"', html)
        self.assertIn("utt.pitch = vPitch", html)
        self.assertIn("utt.rate = vRate", html)
        self.assertIn("SEC_YOUNG_FEMALE_PROFILES", html)
        self.assertIn("pickFemaleVoice", html)
        self.assertIn("sec-welcome", html)
        self.assertIn("sec-idle", html)
        self.assertIn("sec-speaking", html)
        self.assertIn("sec-celebrate", html)
        self.assertIn("สวัสดีค่ะ! ${n} พร้อมให้บริการแล้วค่ะ", html)

        # Verify all 8 languages exist in backend SECRETARY_GUIDE_SCRIPTS and frontend SEC_SCRIPTS
        for lang in SUPPORTED_GUIDE_LANGS:
            self.assertIn(lang, SECRETARY_GUIDE_SCRIPTS)
            pack = SECRETARY_GUIDE_SCRIPTS[lang]
            self.assertTrue(pack.get("found_prefix"))
            self.assertIn("{topic}", pack.get("no_match_tpl", ""))
            self.assertTrue(pack.get("feature_request"))
            self.assertIn(f"{lang}:", html)

    def test_guide_three_cases_and_feature_wishlist_persistence(self) -> None:
        # Case 1: Match found
        res_match = search_guide("ลบรูปถาวร", lang="th", use_ai_api=False)
        self.assertEqual(res_match["response_case"], "match_found")
        self.assertTrue(res_match["secretary_speech"].startswith("ค้นพบคำตอบดังนี้ค่ะ!"))
        self.assertGreater(res_match["total_matches"], 0)

        # Case 2: No exact match -> polite suggestion of closest topic
        res_nomatch = search_guide("xyzzy_quantum_banana_999", lang="th", use_ai_api=False)
        self.assertEqual(res_nomatch["response_case"], "no_exact_match")
        self.assertIn("หนูค้นหาคำตอบเรื่องนี้ในคู่มือไม่พบค่ะ", res_nomatch["secretary_speech"])
        self.assertIsNotNone(res_nomatch["closest_topic"])
        self.assertTrue(res_nomatch["closest_topic"]["title"])

        # Case 3: Unimplemented feature request -> constructive response + wishlist persistence
        with tempfile.TemporaryDirectory() as tmp:
            state = web_app.MobileAppState(
                cache_db_path=Path(tmp) / "cache.db",
                trash_dir=Path(tmp) / "trash",
            )
            try:
                res_feat = state.search_user_guide("อยากให้เพิ่มฟีเจอร์ตัดต่อวิดีโอและลบพื้นหลัง", lang="th", use_ai_api=False)
                self.assertEqual(res_feat["response_case"], "feature_request")
                self.assertTrue(res_feat.get("wishlist_suggested"))
                self.assertTrue(res_feat.get("wishlist_saved"))
                self.assertIn("จดบันทึกไว้ให้แล้วนะคะ", res_feat["secretary_speech"])

                wl = state.get_wishlist_payload()
                self.assertTrue(wl["ok"])
                self.assertEqual(len(wl["items"]), 1)
                self.assertIn("ตัดต่อวิดีโอ", wl["items"][0]["query"])

                item_id = wl["items"][0]["id"]
                del_res = state.delete_wishlist_payload(item_id=item_id)
                self.assertTrue(del_res["ok"])
                self.assertEqual(len(del_res["items"]), 0)
            finally:
                state.cache_manager.close()

    def test_smart_resume_latest_unfinished_checkpoint_and_dismiss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "photos"
            in_dir.mkdir()
            db_path = Path(tmp) / "cache.db"
            cm = CacheManager(db_path=db_path)
            try:
                self.assertIsNone(cm.get_latest_unfinished_checkpoint())
                cm.update_checkpoint(
                    input_dir=in_dir,
                    output_dir=in_dir / "_PhotoOrganizer_Output",
                    blur_threshold=100.0,
                    mode="inplace",
                    status="running",
                    last_stage="blur_detection",
                    total_files=120,
                    processed_files=45,
                )
                cp = cm.get_latest_unfinished_checkpoint()
                self.assertIsNotNone(cp)
                self.assertEqual(cp["status"], "running")
                self.assertEqual(cp["total_files"], 120)
                self.assertEqual(cp["processed_files"], 45)
                self.assertTrue(cp["is_unfinished"])

                # Dismiss checkpoint -> no longer returned as unfinished
                updated = cm.dismiss_checkpoint(in_dir)
                self.assertEqual(updated, 1)
                self.assertIsNone(cm.get_latest_unfinished_checkpoint())
            finally:
                cm.close()

    def test_storage_saved_estimator_deduplicates_and_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "dup1.jpg"
            p2 = Path(tmp) / "blur1.jpg"
            p1.write_bytes(b"a" * (2 * 1024 * 1024))  # 2 MB
            p2.write_bytes(b"b" * (3 * 1024 * 1024))  # 3 MB
            now = datetime.now()
            r1 = PhotoRecord(path=p1, captured_at=now, file_size=2 * 1024 * 1024)
            r2 = PhotoRecord(path=p2, captured_at=now, file_size=3 * 1024 * 1024)

            est = estimate_storage_saved([r1], [r2, r1])  # r1 passed twice -> deduplicated!
            self.assertEqual(est["duplicate_bytes"], 2 * 1024 * 1024)
            self.assertEqual(est["blurry_bytes"], 3 * 1024 * 1024)
            self.assertEqual(est["total_bytes"], 5 * 1024 * 1024)
            self.assertIn("5.00 MB", est["total_human"])

    def test_smart_trip_and_date_grouping_export(self) -> None:
        self.assertEqual(normalize_grouping_mode("trip"), "trip")
        self.assertEqual(normalize_grouping_mode("date"), "date")
        self.assertEqual(normalize_grouping_mode("month"), "month")
        self.assertEqual(normalize_grouping_mode("invalid"), "flat")

        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()
            t1 = datetime(2026, 1, 10, 9, 0, 0)
            t2 = datetime(2026, 1, 11, 14, 0, 0)  # +29h -> same trip if gap > 29h, or new trip with 24h
            t3 = datetime(2026, 1, 10, 18, 0, 0)  # +9h from t1 -> same trip as t1
            t4 = datetime(2026, 2, 20, 10, 0, 0)  # +40 days -> Trip 002

            f1 = in_dir / "img1.jpg"
            f3 = in_dir / "img3.jpg"
            f4 = in_dir / "img4.jpg"
            for f in (f1, f3, f4):
                f.write_bytes(b"\xff\xd8\xff\xd9")

            r1 = PhotoRecord(path=f1, captured_at=t1, file_size=4)
            r3 = PhotoRecord(path=f3, captured_at=t3, file_size=4)
            r4 = PhotoRecord(path=f4, captured_at=t4, file_size=4)

            trip_map = compute_trip_groups([r1, r3, r4], gap_hours=24.0)
            self.assertEqual(len(set(trip_map.values())), 2)

            res = PipelineResult(total_scanned=3, best_picks=[r1, r3, r4])
            organize_files(res, out_dir, mode="copy", grouping_mode="trip")

            best_root = out_dir / config.FOLDER_BEST_PICKS
            subdirs = sorted(p.name for p in best_root.iterdir() if p.is_dir())
            self.assertEqual(len(subdirs), 2)
            self.assertTrue(subdirs[0].startswith("Trip_001_2026-01-10"))
            self.assertTrue(subdirs[1].startswith("Trip_002_2026-02-20"))

            # Verify date grouping
            out_date = Path(tmp) / "out_date"
            res2 = PipelineResult(total_scanned=1, best_picks=[PhotoRecord(path=f1, captured_at=t1, file_size=4)])
            organize_files(res2, out_date, mode="copy", grouping_mode="date")
            self.assertTrue((out_date / config.FOLDER_BEST_PICKS / "2026-01-10" / "img1.jpg").is_file())

    def test_one_handed_speed_review_best_trash_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "sample.jpg"
            photo.write_bytes(b"fakejpeg" * 128)
            state = web_app.MobileAppState(
                cache_db_path=Path(tmp) / "cache.db",
                trash_dir=Path(tmp) / "trash",
            )
            try:
                rec = PhotoRecord(path=photo, captured_at=datetime.now(), file_size=photo.stat().st_size, category=config.FOLDER_REVIEW_SETS)
                key = web_app.normalize_path_key(photo)
                state.gallery_items[config.FOLDER_REVIEW_SETS][key] = rec

                # Space: promote to Best Picks
                r_best = state.perform_speed_review_action({"action": "toggle_best", "category": config.FOLDER_REVIEW_SETS, "key": key})
                self.assertTrue(r_best["ok"])
                self.assertIn(key, state.gallery_items[config.FOLDER_BEST_PICKS])
                self.assertNotIn(key, state.gallery_items[config.FOLDER_REVIEW_SETS])

                # Z / Ctrl+Z: undo back to Review Sets
                r_undo1 = state.perform_speed_review_action({"action": "undo"})
                self.assertTrue(r_undo1["ok"])
                self.assertIn(key, state.gallery_items[config.FOLDER_REVIEW_SETS])

                # Delete: move to 30-day trash
                r_trash = state.perform_speed_review_action({"action": "trash_one", "category": config.FOLDER_REVIEW_SETS, "key": key})
                self.assertTrue(r_trash["ok"])
                self.assertFalse(photo.exists())
                self.assertNotIn(key, state.gallery_items[config.FOLDER_REVIEW_SETS])

                # Z / Ctrl+Z: restore from trash back to gallery!
                r_undo2 = state.perform_speed_review_action({"action": "undo"})
                self.assertTrue(r_undo2["ok"])
                self.assertTrue(photo.exists())
                self.assertIn(key, state.gallery_items[config.FOLDER_REVIEW_SETS])
            finally:
                state.cache_manager.close()


if __name__ == "__main__":
    unittest.main()
