"""Unit tests for v1.8.0.95: EXIF GPS -> Memories (Places/Dates/Years), headless AiSecretary/TTS, and expanded AI Secretary."""

from __future__ import annotations

from datetime import datetime
import struct
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

import config
import web_app
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.scanner import scan_photos
from core.secretary_search import SecretarySearchEngine
from core.smart_organizer import offline_reverse_geocode_from_places, reverse_geocode_location


def _write_jpeg_with_gps(path: Path, lat: float, lon: float, dt_str: str = "2025:11:10 14:30:00") -> None:
    """Create a minimal JPEG with EXIF DateTimeOriginal and GPSLatitude/GPSLongitude."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), (120, 180, 220))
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

    gps_ifd = {
        1: "N" if lat >= 0 else "S",
        2: _to_dms(lat),
        3: "E" if lon >= 0 else "W",
        4: _to_dms(lon),
    }
    exif[34853] = gps_ifd
    img.save(path, format="JPEG", exif=exif.tobytes())


class TestV18095GpsMemoriesAndHeadlessSec(unittest.TestCase):
    def test_offline_reverse_geocode_and_scan_persists_gps_location(self) -> None:
        # CentralWorld coordinates from core/places_data.json
        loc = offline_reverse_geocode_from_places(13.7466, 100.5393, lang="th")
        self.assertNotEqual(loc, "")
        self.assertNotIn("ไม่ระบุ", loc)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            photo = tmp_path / "Trip_Bangkok" / "IMG_GPS_001.jpg"
            _write_jpeg_with_gps(photo, 13.7466, 100.5393, "2025:11:10 14:30:00")

            cm = CacheManager(db_path=tmp_path / "cache.db")
            try:
                records = scan_photos(tmp_path, cache_manager=cm)
                self.assertEqual(len(records), 1)
                rec = records[0]
                self.assertIsNotNone(rec.gps_lat)
                self.assertIsNotNone(rec.gps_lon)
                self.assertAlmostEqual(rec.gps_lat, 13.7466, places=2)
                self.assertAlmostEqual(rec.gps_lon, 100.5393, places=2)
                self.assertTrue(rec.location_name)

                row = cm.get_cached_photo_row(tmp_path, photo, rec.file_size, rec.mtime_ns)
                self.assertIsNotNone(row)
                self.assertIsNotNone(row["gps_lat"])
                self.assertTrue(str(row["location_name"]).strip())

                # Verify reverse_geocode_location offline also resolves via places_data.json
                loc_en = reverse_geocode_location(13.7466, 100.5393, cache_manager=cm, allow_network=False, lang="en")
                self.assertTrue(loc_en)
                self.assertNotIn("ไม่ระบุ", loc_en)
            finally:
                cm.close()

    def test_memories_and_collections_grouped_by_places_dates_years(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            p1 = tmp_path / "2025_Trip" / "IMG_1.jpg"
            p2 = tmp_path / "2024_Trip" / "IMG_2.jpg"
            _write_jpeg_with_gps(p1, 13.7466, 100.5393, "2025:11:10 10:00:00")
            _write_jpeg_with_gps(p2, 43.0618, 141.3545, "2024:02:15 15:00:00")

            cm = CacheManager(db_path=tmp_path / "cache.db")
            try:
                r1 = PhotoRecord(
                    path=p1,
                    file_size=p1.stat().st_size,
                    mtime_ns=p1.stat().st_mtime_ns,
                    captured_at=datetime(2025, 11, 10, 10, 0, 0),
                    timestamp_source="exif",
                    blur_type="sharp",
                    effective_sharpness=200.0,
                    category=config.FOLDER_BEST_PICKS,
                    gps_lat=13.7466,
                    gps_lon=100.5393,
                    location_name="CentralWorld, Bangkok",
                )
                r2 = PhotoRecord(
                    path=p2,
                    file_size=p2.stat().st_size,
                    mtime_ns=p2.stat().st_mtime_ns,
                    captured_at=datetime(2024, 2, 15, 15, 0, 0),
                    timestamp_source="exif",
                    blur_type="sharp",
                    effective_sharpness=210.0,
                    category=config.FOLDER_BEST_PICKS,
                    gps_lat=43.0618,
                    gps_lon=141.3545,
                    location_name="Hokkaido, Japan",
                )
                cm.save_blur_result(tmp_path, r1)
                cm.save_blur_result(tmp_path, r2)

                st = web_app.MobileAppState()
                st.cache_manager = cm
                payload = st.get_collections_overview_payload()

                mem_ids = {m["id"] for m in payload["memories"]}
                self.assertIn("recent_places", mem_ids)
                self.assertIn("dates_trips", mem_ids)
                self.assertIn("years", mem_ids)

                cols = payload["collections"]
                self.assertEqual(cols["places"]["count"], 2)
                self.assertEqual(cols["dates"]["count"], 2)
                self.assertEqual(cols["years"]["count"], 2)
                year_names = [g["name"] for g in cols["years"]["groups"]]
                self.assertEqual(year_names, ["2025", "2024"])
                date_keys = [g["date"] for g in cols["dates"]["groups"]]
                self.assertEqual(date_keys, ["2025-11-10", "2024-02-15"])
            finally:
                cm.close()

    def test_headless_ai_secretary_and_tts_without_widget(self) -> None:
        html = web_app.MOBILE_HTML
        # #aiSecWidget HTML element must not be present, yet AiSecretary & TTS hooks exist headlessly
        self.assertNotIn('id="aiSecWidget"', html)
        self.assertIn("window.AiSecretary = {", html)
        self.assertIn("headless: true", html)
        self.assertIn("isHeadless()", html)
        self.assertIn("setVoiceGender(gender, opts)", html)
        self.assertIn("window.AiSecretary.setVoiceGender(g)", html)
        self.assertIn('id="v1895-edge-tts-hook"', html)
        # Ensure v1895-edge-tts-hook creates a speechSynthesis shim if missing
        self.assertIn("if (!window.speechSynthesis)", html)

    def test_expanded_secretary_search_guided_assistant_and_status_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            p_person = tmp_path / "Family" / "IMG_PERSON.jpg"
            p_pet = tmp_path / "Pets" / "cat_cute.jpg"
            p_blur = tmp_path / "Blurry" / "IMG_BLUR.jpg"
            p_dup = tmp_path / "Dup" / "IMG_DUP.jpg"
            for p in (p_person, p_pet, p_blur, p_dup):
                _write_jpeg_with_gps(p, 13.7466, 100.5393)

            cm = CacheManager(db_path=tmp_path / "cache.db")
            try:
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_person,
                        file_size=1000,
                        mtime_ns=1,
                        captured_at=datetime(2025, 11, 10, 12, 0, 0),
                        blur_type="sharp",
                        faces_detected=2,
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
                        captured_at=datetime(2025, 11, 10, 12, 5, 0),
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
                        captured_at=datetime(2025, 11, 10, 12, 10, 0),
                        blur_type="motion_blur",
                        effective_sharpness=15.0,
                        category=config.FOLDER_BLURRY_OR_CLOSED_EYES,
                    ),
                )
                cm.save_blur_result(
                    tmp_path,
                    PhotoRecord(
                        path=p_dup,
                        file_size=1000,
                        mtime_ns=4,
                        captured_at=datetime(2025, 11, 10, 12, 15, 0),
                        blur_type="sharp",
                        effective_sharpness=180.0,
                        category=config.FOLDER_DUPLICATES,
                    ),
                )

                engine = SecretarySearchEngine(cm)

                # 1. GPS coordinates search
                res_gps = engine.search("13.7466, 100.5393", allow_siglip=False, allow_fs_fallback=False)
                self.assertGreaterEqual(res_gps["total"], 1)

                # 2. People search
                res_ppl = engine.search("รูปคน", allow_siglip=False, allow_fs_fallback=False)
                self.assertEqual([it["filename"].lower() for it in res_ppl["items"]], ["img_person.jpg"])

                # 3. Pets search
                res_pet = engine.search("แมว", allow_siglip=False, allow_fs_fallback=False)
                self.assertIn("cat_cute.jpg", [it["filename"].lower() for it in res_pet["items"]])

                # 4. Duplicates & Blurry search
                res_dup = engine.search("รูปซ้ำ", allow_siglip=False, allow_fs_fallback=False)
                self.assertIn("img_dup.jpg", [it["filename"].lower() for it in res_dup["items"]])
                res_blur = engine.search("รูปเบลอ", allow_siglip=False, allow_fs_fallback=False)
                self.assertIn("img_blur.jpg", [it["filename"].lower() for it in res_blur["items"]])

                # 5. Guided assistant
                res_guide = engine.search("แนะนำการใช้งาน", lang="th", status_snapshot={"run_state": "idle", "counts": {"best": 2, "dup": 1, "blurry": 1, "set": 0}})
                self.assertEqual(res_guide["result_type"], "assistant")
                self.assertGreaterEqual(len(res_guide["steps"]), 4)

                # 6. Real-time scan status & completion summary
                res_run = engine.search(
                    "สแกนไปได้แค่ไหนแล้ว",
                    lang="th",
                    status_snapshot={
                        "run_state": "running",
                        "total_files": 100,
                        "processed_files": 45,
                        "progress": 0.45,
                        "counts": {"best": 20, "dup": 10, "blurry": 5, "set": 10},
                        "telemetry": {"remaining_human": "1m 10s"},
                    },
                )
                self.assertIn("45%", res_run["reply"])
                self.assertIn("55", res_run["reply"])

                res_done = engine.search(
                    "สรุปผล",
                    lang="en",
                    status_snapshot={
                        "run_state": "idle",
                        "total_files": 4,
                        "processed_files": 4,
                        "progress": 1.0,
                        "counts": {"best": 2, "dup": 1, "blurry": 1, "set": 0},
                        "storage_saved": {"total_human": "12.5 MB"},
                    },
                )
                self.assertIn("Best Picks", res_done["reply"])
                self.assertIn("12.5 MB", res_done["reply"])
            finally:
                cm.close()


if __name__ == "__main__":
    unittest.main()
