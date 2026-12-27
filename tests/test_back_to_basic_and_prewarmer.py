"""Tests for Back-to-Basic Simple 1-2-3 UI, i18n fallback guard, Headless Secretary Action Router, and Incremental Cache Pre-warmer."""

from __future__ import annotations

from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

import config
import web_app
from core.cache_manager import CacheManager
from core.cache_prewarmer import BackgroundCachePrewarmer
from core.i18n import t as i18n_t
from core.models import PhotoRecord
from core.secretary_search import SecretaryActionRouter, SecretarySearchEngine


def _write_jpeg_with_gps(path: Path, lat: float, lon: float, dt_str: str = "2025:11:10 14:30:00") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), (100, 160, 220))
    exif = Image.Exif()
    exif[306] = dt_str
    exif[36867] = dt_str

    def _to_dms(val: float) -> tuple[IFDRational, IFDRational, IFDRational]:
        av = abs(val)
        deg = int(av)
        rem = (av - deg) * 60.0
        mnt = int(rem)
        sec = int(round((rem - mnt) * 60.0 * 100))
        return (IFDRational(deg, 1), IFDRational(mnt, 1), IFDRational(sec, 100))

    exif[34853] = {
        1: "N" if lat >= 0 else "S",
        2: _to_dms(lat),
        3: "E" if lon >= 0 else "W",
        4: _to_dms(lon),
    }
    img.save(path, format="JPEG", exif=exif.tobytes())


class TestBackToBasicAndPrewarmer(unittest.TestCase):
    def test_simple_123_ui_mode_default_and_advanced_hiding(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("body.ui-simple .advanced-only { display: none !important; }", html)
        self.assertIn("localStorage.getItem('photoai_ui_mode') || 'simple'", html)
        self.assertIn('id="simple123Banner"', html)
        self.assertIn('id="btnUiModeToggle"', html)
        self.assertIn('id="btnToggleAdvancedFromCard"', html)
        for adv_id in (
            'id="outputDirField"',
            'id="advancedBlurField"',
            'id="advancedBlurModeField"',
            'id="advancedBokehSensField"',
            'id="advancedTimeGapField"',
            'id="advancedFileModeField"',
            'id="exportGroupingField"',
            'id="advancedCacheBtnRow"',
        ):
            self.assertIn(adv_id, html)
        self.assertIn("initUiMode();", html)

    def test_i18n_fallback_guard_never_exposes_raw_tpl_or_not_found_keys(self) -> None:
        for lang in ("th", "en", "ja", "zh"):
            tpl_out = i18n_t("nonexistent_metric_tpl", lang=lang, n=5)
            self.assertNotIn("_tpl", tpl_out)
            self.assertIn("5", tpl_out)

            nf_out = i18n_t("nonexistent_search_not_found", lang=lang)
            self.assertNotIn("_not_found", nf_out)
            self.assertTrue(len(nf_out) > 0)

        html = web_app.MOBILE_HTML
        self.assertIn("function _i18nFallbackGuard(key, resolved)", html)
        self.assertIn("_i18nFallbackGuard(key, pack[key])", html)

    def test_headless_secretary_action_router_search_progress_summary_and_undo(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertNotIn('id="aiSecWidget"', html)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            p_person = tmp_path / "2024_Trip" / "person_smile.jpg"
            p_pet = tmp_path / "2025_Pets" / "cat_sleep.jpg"
            p_blur = tmp_path / "2025_Trip" / "blur_shot.jpg"
            p_dup = tmp_path / "2025_Trip" / "dup_shot.jpg"
            _write_jpeg_with_gps(p_person, 13.7466, 100.5393, "2024:05:10 10:00:00")
            _write_jpeg_with_gps(p_pet, 13.7466, 100.5393, "2025:11:10 12:00:00")
            _write_jpeg_with_gps(p_blur, 13.7466, 100.5393, "2025:11:10 12:05:00")
            _write_jpeg_with_gps(p_dup, 13.7466, 100.5393, "2025:11:10 12:10:00")

            cm = CacheManager(db_path=tmp_path / "cache.db")
            try:
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_person,
                        file_size=1000,
                        mtime_ns=1,
                        captured_at=datetime(2024, 5, 10, 10, 0, 0),
                        blur_type="sharp",
                        faces_detected=1,
                        effective_sharpness=200.0,
                        category=config.FOLDER_BEST_PICKS,
                        gps_lat=13.7466,
                        gps_lon=100.5393,
                        location_name="Bangkok",
                    ),
                )
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_pet,
                        file_size=1000,
                        mtime_ns=2,
                        captured_at=datetime(2025, 11, 10, 12, 0, 0),
                        blur_type="sharp",
                        effective_sharpness=190.0,
                        category=config.FOLDER_BEST_PICKS,
                    ),
                )
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_blur,
                        file_size=1000,
                        mtime_ns=3,
                        captured_at=datetime(2025, 11, 10, 12, 5, 0),
                        blur_type="motion_blur",
                        effective_sharpness=12.0,
                        category=config.FOLDER_BLURRY_OR_CLOSED_EYES,
                    ),
                )
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_dup,
                        file_size=1000,
                        mtime_ns=4,
                        captured_at=datetime(2025, 11, 10, 12, 10, 0),
                        blur_type="sharp",
                        effective_sharpness=180.0,
                        category=config.FOLDER_DUPLICATES,
                    ),
                )

                engine = SecretarySearchEngine(cm)
                router = SecretaryActionRouter(engine)

                # Search commands (voice & text)
                r_blur = router.route("รูปเบลอ", source="voice", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual(r_blur["source"], "voice")
                self.assertEqual([i["filename"] for i in r_blur["items"]], ["blur_shot.jpg"])

                r_dup = router.route("รูปซ้ำ", source="text", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual([i["filename"] for i in r_dup["items"]], ["dup_shot.jpg"])

                r_ppl = router.route("รูปคน", source="voice", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual([i["filename"] for i in r_ppl["items"]], ["person_smile.jpg"])

                r_pet = router.route("แมว", source="text", allow_siglip=False, allow_fs_fallback=False)
                self.assertIn("cat_sleep.jpg", [i["filename"] for i in r_pet["items"]])

                r_place = router.route("Bangkok", source="voice", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual([i["filename"] for i in r_place["items"]], ["person_smile.jpg"])

                r_year = router.route("ปี 2024", source="text", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual([i["filename"] for i in r_year["items"]], ["person_smile.jpg"])

                # Progress + remaining report
                r_prog = router.route(
                    "สแกนไปได้แค่ไหนแล้ว",
                    source="voice",
                    lang="th",
                    status_snapshot={
                        "run_state": "running",
                        "total_files": 50,
                        "processed_files": 20,
                        "progress": 0.4,
                        "counts": {"best": 10, "dup": 5, "blurry": 3, "set": 2},
                        "telemetry": {"remaining_human": "30s"},
                    },
                )
                self.assertEqual(r_prog["action"], "report_progress")
                self.assertEqual(r_prog["progress_pct"], 40)
                self.assertEqual(r_prog["remaining_files"], 30)

                # Summary + next step
                r_sum = router.route(
                    "สรุปผล",
                    source="text",
                    lang="th",
                    status_snapshot={
                        "run_state": "idle",
                        "total_files": 4,
                        "processed_files": 4,
                        "progress": 1.0,
                        "counts": {"best": 2, "dup": 1, "blurry": 1, "set": 0},
                        "storage_saved": {"total_human": "4.2 MB"},
                    },
                )
                self.assertEqual(r_sum["action"], "report_summary")
                self.assertIn("4.2 MB", r_sum["reply"])

                # Copy + Undo via headless router
                export_dir = tmp_path / "Export_Test"
                act_res = engine.execute_action(
                    action="move_to_new_folder",
                    paths=[str(p_person)],
                    target_folder=str(export_dir),
                    action_mode="copy",
                    session_key="s1",
                )
                self.assertTrue(act_res["ok"])
                self.assertTrue((export_dir / "person_smile.jpg").is_file())

                undo_res = router.route("ย้อนกลับ", source="voice", session_key="s1", lang="th")
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_res["action"], "undo")
                self.assertFalse((export_dir / "person_smile.jpg").exists())

                # Fallback undo_callback when stack is empty
                called = {"n": 0}
                def _cb() -> dict:
                    called["n"] += 1
                    return {"ok": True, "message": "Restored from trash"}
                undo_cb = router.route("undo", source="text", session_key="s1", undo_callback=_cb)
                self.assertTrue(undo_cb["ok"])
                self.assertEqual(called["n"], 1)
            finally:
                cm.close()

    def test_incremental_cache_prewarmer_resume_and_power_throttling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            p1 = tmp_path / "Photos" / "IMG_1.jpg"
            p2 = tmp_path / "Photos" / "IMG_2.jpg"
            p3 = tmp_path / "Photos" / "IMG_3.jpg"
            _write_jpeg_with_gps(p1, 13.7466, 100.5393, "2025:01:10 10:00:00")
            _write_jpeg_with_gps(p2, 13.7466, 100.5393, "2025:02:10 10:00:00")
            _write_jpeg_with_gps(p3, 13.7466, 100.5393, "2025:03:10 10:00:00")

            cm = CacheManager(db_path=tmp_path / "cache.db")
            try:
                # 1. Low battery / battery saver pauses prewarmer
                pw_low = BackgroundCachePrewarmer(
                    cm,
                    folders=[tmp_path / "Photos"],
                    power_probe=lambda: {"on_ac": False, "battery_pct": 15, "battery_saver": False},
                    ac_delay_sec=0.0,
                    battery_delay_sec=0.0,
                )
                r_low = pw_low.run_once(max_files=2)
                self.assertTrue(r_low["paused"])
                self.assertEqual(r_low["reason"], "low_battery")

                # 2. Foreground scan active pauses prewarmer
                pw_busy = BackgroundCachePrewarmer(
                    cm,
                    folders=[tmp_path / "Photos"],
                    power_probe=lambda: {"on_ac": True, "battery_pct": 90, "battery_saver": False},
                    is_busy_fn=lambda: True,
                    ac_delay_sec=0.0,
                )
                r_busy = pw_busy.run_once(max_files=2)
                self.assertTrue(r_busy["paused"])
                self.assertEqual(r_busy["reason"], "foreground_scan_active")

                # 3. Incremental batch 1 (2 files) -> batch 2 (remaining 1 file)
                pw = BackgroundCachePrewarmer(
                    cm,
                    folders=[tmp_path / "Photos"],
                    power_probe=lambda: {"on_ac": True, "battery_pct": 100, "battery_saver": False},
                    ac_delay_sec=0.0,
                    battery_delay_sec=0.0,
                )
                r1 = pw.run_once(max_files=2)
                self.assertFalse(r1["paused"])
                self.assertEqual(r1["warmed_now"], 2)
                self.assertEqual(r1["state"]["cursor"], 2)
                self.assertFalse(r1["state"]["completed"])

                # Simulate restart: new BackgroundCachePrewarmer resumes from cursor=2
                pw2 = BackgroundCachePrewarmer(
                    cm,
                    folders=[tmp_path / "Photos"],
                    power_probe=lambda: {"on_ac": False, "battery_pct": 75, "battery_saver": False},
                    ac_delay_sec=0.0,
                    battery_delay_sec=0.0,
                )
                r2 = pw2.run_once(max_files=2)
                self.assertEqual(r2["reason"], "battery_throttled")
                self.assertEqual(r2["warmed_now"], 1)
                self.assertEqual(r2["state"]["cursor"], 3)
                self.assertTrue(r2["state"]["completed"])

                # Subsequent pass skips already-cached EXIF/GPS photos
                r3 = pw2.run_once(max_files=5)
                self.assertEqual(r3["warmed_now"], 0)
                self.assertEqual(r3["skipped_now"], 3)
            finally:
                cm.close()

        # Verify Android worker exists and is wired in ScanService.java
        android_prewarmer = Path(config.BASE_DIR) / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "CachePrewarmer.java"
        scan_svc = Path(config.BASE_DIR) / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "ScanService.java"
        self.assertTrue(android_prewarmer.is_file())
        self.assertIn("cachePrewarmer.start();", scan_svc.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
