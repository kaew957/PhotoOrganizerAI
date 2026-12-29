from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.scanner import is_screenshot_by_metadata, scan_photos
from core.secretary_search import SecretarySearchEngine, parse_secretary_query
import sync_to_gdrive
import web_app


def test_edge_tts_cache_key_includes_lang_gender_voice_text(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "_tts_cache_dir", lambda: tmp_path)
    web_app._TTS_CACHE.clear()

    calls: list[tuple[str, str]] = []

    class FakeComm:
        def __init__(self, text: str, voice: str) -> None:
            calls.append((text, voice))

        async def stream(self):
            yield {"type": "audio", "data": f"{calls[-1][1]}:{calls[-1][0]}".encode("utf-8")}

    class FakeEdgeTts:
        Communicate = FakeComm

    monkeypatch.setitem(sys.modules, "edge_tts", FakeEdgeTts)

    b_th_f = web_app._generate_edge_tts_mp3("สวัสดี", gender="female", lang="th")
    b_th_m = web_app._generate_edge_tts_mp3("สวัสดี", gender="male", lang="th")
    b_en_m = web_app._generate_edge_tts_mp3("สวัสดี", gender="male", lang="en")
    # Cache hit on exact same tuple
    b_th_m_2 = web_app._generate_edge_tts_mp3("สวัสดี", gender="male", lang="th")

    assert b_th_f != b_th_m
    assert b_th_m != b_en_m
    assert b_th_m == b_th_m_2
    assert len(calls) == 3


def test_renamed_img_screenshot_detection_and_exclusion(tmp_path):
    # 1. Renamed screenshot: IMG_YYYYMMDD_HHMMSS.jpg with 1080x2400 (20:9) and no camera EXIF
    shot = tmp_path / "IMG_20250412_153000.jpg"
    Image.new("RGB", (1080, 2400), color=(240, 240, 240)).save(shot, "JPEG")

    # 2. Real camera photo: IMG_YYYYMMDD_HHMMSS.jpg with 4000x3000 (4:3) and camera EXIF
    cam = tmp_path / "IMG_20250412_160000.jpg"
    im = Image.new("RGB", (1600, 1200), color=(120, 150, 90))
    exif = Image.Exif()
    exif[271] = "Apple"
    exif[272] = "iPhone 15"
    exif[36867] = "2025:04:12 16:00:00"
    im.save(cam, "JPEG", exif=exif.tobytes())

    assert is_screenshot_by_metadata(shot, width=1080, height=2400) is True
    assert is_screenshot_by_metadata(cam, width=1600, height=1200) is False

    recs = scan_photos(tmp_path)
    names = [r.path.name for r in recs]
    assert "IMG_20250412_153000.jpg" not in names
    assert "IMG_20250412_160000.jpg" in names


def test_secretary_search_cross_folder_filename_date_and_bilingual_place(tmp_path):
    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path=db_path)
    try:
        folder_a = tmp_path / "TripA"
        folder_b = tmp_path / "TripB"
        folder_a.mkdir()
        folder_b.mkdir()

        p1 = folder_a / "IMG_20250412_090000.jpg"
        p2 = folder_b / "DSC_9988.jpg"
        p1.write_bytes(b"fake1")
        p2.write_bytes(b"fake2")

        r1 = PhotoRecord(
            path=p1,
            captured_at=datetime(2025, 4, 12, 9, 0, 0),
            timestamp_source="exif",
            width=4000,
            height=3000,
            file_size=1234,
            mtime_ns=100,
            location_name="Bangkok, Thailand",
            gps_lat=13.7563,
            gps_lon=100.5018,
            category=config.FOLDER_BEST_PICKS,
            blur_type="sharp",
        )
        r2 = PhotoRecord(
            path=p2,
            captured_at=datetime(2024, 11, 5, 17, 30, 0),
            timestamp_source="exif",
            width=4000,
            height=3000,
            file_size=2345,
            mtime_ns=200,
            location_name="Chiang Mai",
            gps_lat=18.7883,
            gps_lon=98.9853,
            category=config.FOLDER_BEST_PICKS,
            blur_type="bokeh",
        )
        cm.upsert_scan_metadata(folder_a, r1)
        cm.save_blur_result(folder_a, r1)
        cm.save_photo_metadata_tags(folder_a, r1.path, gps_lat=r1.gps_lat, gps_lon=r1.gps_lon, location_name=r1.location_name)
        cm.upsert_scan_metadata(folder_b, r2)
        cm.save_blur_result(folder_b, r2)
        cm.save_photo_metadata_tags(folder_b, r2.path, gps_lat=r2.gps_lat, gps_lon=r2.gps_lon, location_name=r2.location_name)

        engine = SecretarySearchEngine(cm)

        # Filename search
        res_fn = engine.search("DSC_9988", allow_siglip=False, allow_fs_fallback=False)
        assert len(res_fn["items"]) == 1
        assert res_fn["items"][0]["filename"].lower() == "dsc_9988.jpg"

        # Date DD/MM/YYYY search
        parsed_dmy = parse_secretary_query("12/04/2025")
        assert parsed_dmy["date_from"] == "2025-04-12"
        res_dmy = engine.search("12/04/2025", allow_siglip=False, allow_fs_fallback=False)
        assert len(res_dmy["items"]) == 1
        assert res_dmy["items"][0]["filename"].lower() == "img_20250412_090000.jpg"

        # Thai place -> English location_name + year
        res_place = engine.search("กรุงเทพ 2025", allow_siglip=False, allow_fs_fallback=False)
        assert len(res_place["items"]) == 1
        assert res_place["items"][0]["location_name"] == "Bangkok, Thailand"

        # All photos
        res_all = engine.search("ทั้งหมด", allow_siglip=False, allow_fs_fallback=False)
        assert len(res_all["items"]) == 2
    finally:
        cm.close()


def test_collections_overview_and_refresh_index_grouping(tmp_path):
    state = web_app.MobileAppState()
    state.cache_manager = CacheManager(db_path=tmp_path / "cache.db")
    try:
        d = tmp_path / "Photos"
        d.mkdir()
        p1 = d / "beach.jpg"
        p2 = d / "portrait.jpg"
        Image.new("RGB", (1200, 900), (200, 140, 80)).save(p1, "JPEG")
        Image.new("RGB", (1200, 900), (100, 150, 200)).save(p2, "JPEG")

        r1 = PhotoRecord(
            path=p1,
            captured_at=datetime(2025, 5, 10, 17, 45, 0),
            timestamp_source="exif",
            width=1200,
            height=900,
            file_size=p1.stat().st_size,
            mtime_ns=p1.stat().st_mtime_ns,
            location_name="Phuket",
            gps_lat=7.8804,
            gps_lon=98.3923,
            category=config.FOLDER_BEST_PICKS,
            blur_type="sharp",
        )
        r2 = PhotoRecord(
            path=p2,
            captured_at=datetime(2024, 12, 25, 10, 0, 0),
            timestamp_source="exif",
            width=1200,
            height=900,
            file_size=p2.stat().st_size,
            mtime_ns=p2.stat().st_mtime_ns,
            faces_detected=2,
            person_labels="กลุ่มครอบครัว",
            category=config.FOLDER_BEST_PICKS,
            blur_type="bokeh",
        )
        for rec in (r1, r2):
            state.cache_manager.upsert_scan_metadata(d, rec)
            state.cache_manager.save_blur_result(d, rec)
            state.cache_manager.save_photo_metadata_tags(
                d, rec.path,
                gps_lat=rec.gps_lat, gps_lon=rec.gps_lon,
                location_name=rec.location_name, person_labels=rec.person_labels,
            )

        ref = state.refresh_collections_index(allow_network_geocode=False, time_budget_sec=2.0)
        assert ref["ok"] is True
        cols = ref["overview"]["collections"]
        assert cols["places"]["count"] >= 1
        assert cols["places"]["groups"][0]["name"] == "Phuket"
        assert cols["dates"]["count"] == 2
        assert cols["years"]["count"] == 2
        assert cols["people_pets"]["count"] >= 1
    finally:
        state.cache_manager.close()


def test_version_v1_8_1_00_and_sync_file_map():
    assert config.APP_VERSION_CODE >= 100
    assert tuple(int(x) for x in config.APP_VERSION_NAME.split(".")) >= (1, 8, 1, 0)

    upd = json.loads(Path("update.json").read_text(encoding="utf-8"))
    assert upd["versionName"] == config.APP_VERSION_NAME
    assert upd["versionCode"] == config.APP_VERSION_CODE

    manifest = Path("android-app/AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:versionCode="{config.APP_VERSION_CODE}"' in manifest
    assert f'android:versionName="{config.APP_VERSION_NAME}"' in manifest

    vi = Path("version_info.txt").read_text(encoding="utf-8")
    assert config.APP_VERSION_NAME in vi

    ps = Path("PROJECT_STATUS.md").read_text(encoding="utf-8")
    assert "v1.8.1.00" in ps

    mapped_srcs = {src for src, _ in sync_to_gdrive.SYNC_FILE_MAP}
    assert "android-app/src/com/kaew957/photoorganizerai/MainActivity.java" in mapped_srcs
    assert "android-app/res/values/styles.xml" in mapped_srcs
    assert "android-app/AndroidManifest.xml" in mapped_srcs
    assert "android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java" in mapped_srcs
    assert "android-app/src/com/kaew957/photoorganizerai/ScanService.java" in mapped_srcs

    scan_svc = Path("android-app/src/com/kaew957/photoorganizerai/ScanService.java").read_text(encoding="utf-8")
    assert '"/api/secretary/search"' in scan_svc
    assert '"/api/collections/refresh-index"' in scan_svc
