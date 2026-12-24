import json
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

import config
import web_app
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.secretary_search import SecretarySearchEngine


class TestV18091Bugfixes(unittest.TestCase):
    def test_all_locales_have_secretary_and_collections_keys(self) -> None:
        required = (
            "sec_reply_not_found",
            "tip_search_input",
            "tip_search_mic",
            "tip_top_bell",
            "tip_top_profile",
            "btn_swipe_mode",
            "top_search_not_found",
            "col_hub_title",
            "col_refresh_idx_btn",
            "col_places_title",
            "col_people_title",
        )
        for code in ("en", "th", "zh", "ja", "ko", "es", "fr", "de"):
            p = Path("locales") / f"{code}.json"
            data = json.loads(p.read_text(encoding="utf-8"))
            for k in required:
                self.assertIn(k, data, f"Missing {k} in {p}")
                self.assertTrue(str(data[k]).strip(), f"Empty {k} in {p}")

    def test_secretary_not_found_uses_requested_language_and_is_fast(self) -> None:
        from core.i18n import t

        with tempfile.TemporaryDirectory() as tmp:
            cm = CacheManager(Path(tmp) / "cache.db")
            try:
                eng = SecretarySearchEngine(cm)
                t0 = time.monotonic()
                for code in ("en", "th", "zh", "ja", "ko", "es", "fr", "de"):
                    res = eng.search("nonexistent_xyz_999", lang=code, allow_fs_fallback=False)
                    expected = t("sec_reply_not_found", lang=code, query="nonexistent_xyz_999")
                    self.assertEqual(res["reply"], expected)
                    self.assertIn("nonexistent_xyz_999", res["reply"])
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 2.0)
            finally:
                cm.close()

    def test_refresh_index_route_is_not_duplicated_in_web_app(self) -> None:
        src = Path("web_app.py").read_text(encoding="utf-8")
        self.assertEqual(src.count('if path == "/api/collections/refresh-index":'), 1)

    def test_web_html_has_tooltips_single_avatar_and_dom_guards(self) -> None:
        html = web_app._render_mobile_html("tok123")
        self.assertIn('data-i18n-title="tip_search_input"', html)
        self.assertIn('data-i18n-title="tip_search_mic"', html)
        self.assertIn('data-i18n-title="tip_top_bell"', html)
        self.assertIn('data-i18n-title="tip_top_profile"', html)
        self.assertIn('data-i18n="btn_swipe_mode"', html)
        self.assertIn('id="btnRefreshColIndex"', html)
        self.assertIn("let _galRenderedSig = '';", html)
        self.assertIn("let _topSearchAbort = null;", html)
        self.assertIn("this.enqueue(msg, 'welcome', { actionsHtml: acts, keepOpen: true });", html)
        self.assertNotIn("????????", html)

    def test_refresh_collections_index_populates_people_and_places(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img_path = tmp_path / "portrait_trip.jpg"
            Image.new("RGB", (64, 64), (180, 120, 90)).save(img_path, format="JPEG")

            cm = CacheManager(tmp_path / "cache.db")
            try:
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=__import__("datetime").datetime.now(),
                    laplacian_var=220.0,
                    effective_sharpness=220.0,
                    faces_detected=1,
                    category=config.FOLDER_BEST_PICKS,
                )
                cm.save_blur_result(tmp_path, rec)
                cm.save_final_classification(tmp_path, rec)
                cm.save_photo_metadata_tags(
                    tmp_path,
                    img_path,
                    gps_lat=13.7563,
                    gps_lon=100.5018,
                    location_name="Bangkok",
                )
                state = web_app.MobileAppState.__new__(web_app.MobileAppState)
                state.cache_manager = cm
                state.lock = __import__("threading").RLock()
                state.counts = {"best": 1, "set": 0, "dup": 0, "blurry": 0}
                state.current_input_dir = str(tmp_path)
                state.gallery_items = {}

                res = state.refresh_collections_index(
                    max_gps=10,
                    max_faces=10,
                    allow_network_geocode=False,
                    lang="en",
                )
                self.assertTrue(res["ok"])
                self.assertGreaterEqual(res["places_photo_count"], 1)
                self.assertGreaterEqual(res["people_photo_count"], 1)
            finally:
                cm.close()


if __name__ == "__main__":
    unittest.main()
