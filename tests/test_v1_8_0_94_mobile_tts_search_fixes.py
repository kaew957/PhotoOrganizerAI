"""Unit tests for v1.8.0.94 mobile UI, TTS, i18n, and AI Secretary Search fixes."""

from __future__ import annotations

from datetime import datetime
import json
import tempfile
import unittest
from pathlib import Path

import web_app
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.secretary_search import SecretarySearchEngine

ROOT = Path(__file__).resolve().parent.parent


class TestV18094Fixes(unittest.TestCase):
    def test_bottom_nav_hidden_permanently_on_mobile(self) -> None:
        html = web_app.MOBILE_HTML
        idx = html.find("@media (max-width: 959px)")
        self.assertGreater(idx, 0)
        mobile_block = html[idx : idx + 350]
        self.assertIn(".bottom-nav", mobile_block)
        self.assertIn("display: none !important;", mobile_block)

    def test_tts_gender_voice_mapping_and_welcome_session(self) -> None:
        # Backend VOICE_MAP
        self.assertEqual(web_app._resolve_tts_voice("th", "female")[1], "th-TH-PremwadeeNeural")
        self.assertEqual(web_app._resolve_tts_voice("th", "male")[1], "th-TH-NiwatNeural")
        self.assertEqual(web_app._resolve_tts_voice("en", "female")[1], "en-US-AriaNeural")
        self.assertEqual(web_app._resolve_tts_voice("en", "male")[1], "en-US-GuyNeural")

        html = web_app.MOBILE_HTML
        # Ensure word-boundary \bmale\b is used so "female" never matches maleRe
        self.assertIn(r"\bmale\b", html)
        self.assertIn("pickVoiceByGender(", html)
        self.assertIn("resetSession()", html)
        self.assertIn("AiSecretary.welcome()", html)

    def test_i18n_keys_mapped_inline_and_locales(self) -> None:
        required_keys = [
            "gal_info_tpl",
            "gal_sel_summary_tpl",
            "gal_sel_bytes_tpl",
            "top_search_not_found",
            "btn_swipe_mode",
            "top_search_res_title",
            "top_search_res_close",
            "gal_dup_orig_badge",
            "gal_dup_copy_badge",
            "zoom_selected_btn",
            "zoom_select_btn",
            "swipe_empty_toast",
        ]
        html = web_app.MOBILE_HTML
        for k in required_keys:
            self.assertGreaterEqual(html.count(f"{k}:"), 2, f"{k} missing in inline UI_I18N en/th")

        for lang in ("en", "th"):
            data = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in required_keys:
                self.assertIn(k, data)
                self.assertTrue(str(data[k]).strip())

    def test_no_hardcoded_thai_in_gallery_dup_zoom_swipe_js(self) -> None:
        html = web_app.MOBILE_HTML
        js_start = html.find("function shortBlurBadge(")
        js_end = html.find("function _resolveTrashConfirm(")
        self.assertGreater(js_start, 0)
        self.assertGreater(js_end, js_start)
        js_slice = html[js_start:js_end]
        for thai_literal in (
            "ชุดรูปซ้ำ",
            "ต้นฉบับแนะนำเก็บ",
            "ติ๊กเลือกรูปนี้",
            "ไม่มีรูปในหมวดนี้สำหรับปัดคัดรูป",
            "เปรียบเทียบภาพในชุด",
        ):
            self.assertNotIn(thai_literal, js_slice, f"Hardcoded Thai literal {thai_literal!r} still in JS")

    def test_secretary_search_bokeh_locations_and_case_insensitive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test_cache.db"
            cm = CacheManager(db_path=db_path)
            try:
                records = [
                    PhotoRecord(
                        path=Path(tmp) / "Portrait_Session" / "IMG_BOKEH_001.JPG",
                        file_size=123456,
                        mtime_ns=1,
                        captured_at=datetime(2025, 11, 10, 10, 0, 0),
                        blur_type="bokeh",
                        bokeh_score=0.88,
                        has_bokeh_subject=True,
                        effective_sharpness=92.0,
                        category="1_Best_Picks",
                    ),
                    PhotoRecord(
                        path=Path(tmp) / "Bangkok_Trip" / "IMG_BKK_002.JPG",
                        file_size=223456,
                        mtime_ns=2,
                        captured_at=datetime(2025, 10, 5, 14, 0, 0),
                        blur_type="sharp",
                        effective_sharpness=85.0,
                        gps_lat=13.7563,
                        gps_lon=100.5018,
                        location_name="Bangkok, Thailand",
                        category="1_Best_Picks",
                    ),
                    PhotoRecord(
                        path=Path(tmp) / "Park_Walk" / "IMG_PARK_003.JPG",
                        file_size=323456,
                        mtime_ns=3,
                        captured_at=datetime(2025, 9, 12, 8, 30, 0),
                        blur_type="sharp",
                        effective_sharpness=88.0,
                        gps_lat=13.6873,
                        gps_lon=100.6637,
                        location_name="Suan Luang Rama IX, Prawet, Bangkok",
                        category="1_Best_Picks",
                    ),
                    PhotoRecord(
                        path=Path(tmp) / "Japan_Trip" / "IMG_TOKYO_004.JPG",
                        file_size=423456,
                        mtime_ns=4,
                        captured_at=datetime(2025, 4, 1, 11, 0, 0),
                        blur_type="sharp",
                        effective_sharpness=90.0,
                        gps_lat=35.6762,
                        gps_lon=139.6503,
                        location_name="Tokyo, Japan",
                        category="1_Best_Picks",
                    ),
                    PhotoRecord(
                        path=Path(tmp) / "HOKKAIDO_WINTER" / "img_snow_005.jpg",
                        file_size=523456,
                        mtime_ns=5,
                        captured_at=datetime(2025, 2, 15, 15, 0, 0),
                        blur_type="sharp",
                        effective_sharpness=91.0,
                        gps_lat=43.0618,
                        gps_lon=141.3545,
                        location_name="Sapporo, Hokkaido, Japan",
                        category="1_Best_Picks",
                    ),
                ]
                for r in records:
                    cm.save_blur_result(tmp, r)
                    if r.gps_lat is not None or r.location_name:
                        cm.save_photo_metadata_tags(
                            tmp,
                            r.path,
                            gps_lat=r.gps_lat,
                            gps_lon=r.gps_lon,
                            location_name=r.location_name,
                        )

                engine = SecretarySearchEngine(cm)

                for q, expected_file in [
                    ("หน้าชัดหลังเบลอ", "IMG_BOKEH_001.JPG"),
                    ("bokeh", "IMG_BOKEH_001.JPG"),
                    ("หน้าชัดหลังละลาย", "IMG_BOKEH_001.JPG"),
                    ("กรุงเทพ", "IMG_BKK_002.JPG"),
                    ("สวนหลวงร.9", "IMG_PARK_003.JPG"),
                    ("ญี่ปุ่น", "IMG_TOKYO_004.JPG"),
                    ("ฮอกไกโด", "img_snow_005.jpg"),
                    ("hokkaido_winter", "img_snow_005.jpg"),
                    ("img_tokyo_004", "IMG_TOKYO_004.JPG"),
                ]:
                    res = engine.search(q, allow_siglip=False, allow_fs_fallback=False)
                    self.assertTrue(res["ok"], f"Search failed for {q!r}")
                    names = [it["filename"].lower() for it in res["items"]]
                    self.assertIn(expected_file.lower(), names, f"Expected {expected_file} for query {q!r}, got {names}")
            finally:
                cm.close()


if __name__ == "__main__":
    unittest.main()
