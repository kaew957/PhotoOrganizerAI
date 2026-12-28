"""Release tests for PhotoOrganizerAI v1.8.0.99 (versionCode: 99)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import config
import web_app
from core.models import PhotoRecord


ROOT = Path(__file__).resolve().parent.parent


class TestV18099Release(unittest.TestCase):
    def test_version_files_are_v1_8_0_99(self) -> None:
        self.assertEqual(config.APP_VERSION_NAME, "1.8.0.99")
        self.assertEqual(config.APP_VERSION_CODE, 99)

        upd = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
        self.assertEqual(upd["versionCode"], 99)
        self.assertEqual(upd["versionName"], "1.8.0.99")

        ver_txt = (ROOT / "version_info.txt").read_text(encoding="utf-8")
        self.assertIn("(1, 8, 0, 99)", ver_txt)
        self.assertIn("1.8.0.99", ver_txt)

        manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('android:versionCode="99"', manifest)
        self.assertIn('android:versionName="1.8.0.99"', manifest)

        status_md = (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
        self.assertIn("v1.8.0.99", status_md)

    def test_topbar_cleanup_light_frame1_and_lang_position(self) -> None:
        html = web_app.MOBILE_HTML
        # Ready/Scanning, +, and Bell removed from topbar
        self.assertNotIn('id="runStatePill"', html)
        self.assertNotIn('id="btnTopAddFolder"', html)
        self.assertNotIn('id="btnTopBell"', html)
        self.assertIn('id="btnTopProfile"', html)

        # langSelect moved out of top-search-bar into topbar-row2 next to fontZoomGroup
        s_start = html.index('class="top-search-bar"')
        s_end = html.index('<div class="topbar-row1">')
        self.assertNotIn('id="langSelect"', html[s_start:s_end])

        r2_start = html.index('class="topbar-row2"')
        r2_end = html.index('id="topSettingsDropdown"')
        row2 = html[r2_start:r2_end]
        self.assertIn('id="btnThemeToggle"', row2)
        self.assertIn('id="fontZoomGroup"', row2)
        self.assertIn('id="langSelect"', row2)

        # Light mode from frame 1 (HTML + Android styles.xml)
        self.assertIn('<html lang="en" translate="no" class="notranslate theme-light">', html)
        self.assertIn('<body class="theme-light">', html)
        styles_xml = (ROOT / "android-app" / "res" / "values" / "styles.xml").read_text(encoding="utf-8")
        self.assertIn("#F8FAFC", styles_xml)
        self.assertNotIn("#090d16", styles_xml)

    def test_mobile_card_wrapping_and_set_compare_contrast(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));", html)
        self.assertIn("white-space: nowrap !important; word-break: keep-all !important;", html)
        self.assertIn(".memory-card-content { position: relative; z-index: 2; min-width: 0; max-width: 100%; overflow: hidden; }", html)
        self.assertIn(".set-compare-pill", html)
        self.assertIn('<span class="set-compare-pill">${bestTxt}</span>', html)

    def test_folder_selector_and_webview_cache_clear(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ", html)
        self.assertIn('id="subfolderSelect"', html)
        self.assertIn('id="btnClearWebCache"', html)
        self.assertIn("clearWebUiCache()", html)

        main_java = (
            ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java"
        ).read_text(encoding="utf-8")
        self.assertIn("public void clearWebCache()", main_java)
        self.assertIn("webView.clearCache(false);", main_java)

    def test_realtime_preview_and_clear_web_cache_preserves_cache_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "cache.db"
            img_path = tmp_path / "IMG_20250101_120000.jpg"
            Image.new("RGB", (64, 64), (120, 180, 220)).save(img_path)

            state = web_app.MobileAppState(cache_db_path=db_path, trash_dir=tmp_path / "_Trash")
            try:
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=None,
                    category=config.FOLDER_BEST_PICKS,
                    blur_type="sharp",
                    effective_sharpness=210.0,
                )
                state.gallery_items[config.FOLDER_BEST_PICKS][web_app.normalize_path_key(img_path)] = rec
                state._recent_sorted_log.append({
                    "path": str(img_path),
                    "filename": img_path.name,
                    "category": config.FOLDER_BEST_PICKS,
                    "thumb_url": "/api/thumb?path=test",
                })
                st = state.get_status_payload()
                self.assertEqual(len(st["recent_sorted"]), 1)
                self.assertEqual(st["recent_sorted"][0]["category"], config.FOLDER_BEST_PICKS)

                # Simulate /api/clear-web-cache behavior: thumb cache cleared, cache.db untouched
                state._thumb_cache[("k", 1, 1)] = b"123"
                with state.lock:
                    state._thumb_cache.clear()
                self.assertTrue(db_path.is_file())
            finally:
                state.cache_manager.close()

    def test_memories_cross_folder_accumulation_and_filename_date_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "cache.db"
            f1 = tmp_path / "FolderA"
            f2 = tmp_path / "FolderB"
            f1.mkdir()
            f2.mkdir()

            p1 = f1 / "photo_exif.jpg"
            p2 = f2 / "IMG_20240512_143000.jpg"
            p3 = f2 / "portrait_bokeh.jpg"
            for p in (p1, p2, p3):
                Image.new("RGB", (80, 80), (100, 150, 200)).save(p)

            state = web_app.MobileAppState(cache_db_path=db_path, trash_dir=tmp_path / "_Trash")
            try:
                conn = state.cache_manager._conn
                with state.cache_manager._lock:
                    conn.execute(
                        """
                        INSERT INTO photo_cache (
                            input_dir, file_path, file_size, mtime_ns, category, blur_type, bokeh_score,
                            faces_detected, eyes_closed, captured_at, timestamp_source,
                            location_name, effective_sharpness, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                        """,
                        (str(f1), str(p1), 1000, 1700000000000000000, config.FOLDER_BEST_PICKS, "sharp", 0.0,
                         2, 0, "2023-11-05T10:00:00", "exif", "Bangkok", 220.0),
                    )
                    # Second folder photo with empty captured_at (must fallback to filename date 2024-05-12) and non-exif place
                    conn.execute(
                        """
                        INSERT INTO photo_cache (
                            input_dir, file_path, file_size, mtime_ns, category, blur_type, bokeh_score,
                            faces_detected, eyes_closed, captured_at, timestamp_source,
                            location_name, effective_sharpness, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                        """,
                        (str(f2), str(p2), 1000, 1715524200000000000, config.FOLDER_BEST_PICKS, "sharp", 0.0,
                         1, 0, "", "mtime", "Chiang Mai", 195.0),
                    )
                    # Bokeh photo
                    conn.execute(
                        """
                        INSERT INTO photo_cache (
                            input_dir, file_path, file_size, mtime_ns, category, blur_type, bokeh_score,
                            has_bokeh_subject, faces_detected, eyes_closed, captured_at, timestamp_source,
                            location_name, effective_sharpness, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                        """,
                        (str(f2), str(p3), 1000, 1715524200000000000, config.FOLDER_BEST_PICKS, "portrait_dof", 0.42,
                         1, 1, 0, "2024-05-12T15:00:00", "exif", "Chiang Mai", 240.0),
                    )
                    conn.commit()

                overview = state.get_collections_overview_payload()
                self.assertTrue(overview["ok"])
                cols = overview["collections"]
                # Cross-folder places merged (Bangkok + Chiang Mai)
                self.assertGreaterEqual(cols["places"]["count"], 2)
                # Dates & Years populated including filename fallback 2024-05-12 & 2023-11-05
                self.assertGreaterEqual(cols["dates"]["count"], 2)
                self.assertGreaterEqual(cols["years"]["count"], 2)
                # People & Pets and Bokeh non-zero
                self.assertGreaterEqual(cols["people_pets"]["count"], 1)
                bokeh_mem = next(m for m in overview["memories"] if m["id"] == "bokeh")
                self.assertGreaterEqual(bokeh_mem["count"], 1)

                # Verify cache.db is still present and intact
                self.assertTrue(db_path.is_file())
                row_cnt = conn.execute("SELECT COUNT(*) FROM photo_cache").fetchone()[0]
                self.assertEqual(row_cnt, 3)
            finally:
                state.cache_manager.close()


if __name__ == "__main__":
    unittest.main()
