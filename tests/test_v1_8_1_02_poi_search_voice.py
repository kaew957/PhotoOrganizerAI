from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from core.cache_manager import CacheManager
from core.search_synonyms import (
    generate_voice_search_candidates,
    match_location_gps_radii,
    strip_thai_tone_marks,
)
from core.secretary_search import SecretarySearchEngine
from core.smart_organizer import (
    detect_geocode_region,
    gcj02_to_wgs84,
    is_in_china_mainland,
    offline_reverse_geocode_from_places,
    reverse_geocode_location,
    wgs84_to_gcj02,
)


def test_version_is_1_8_1_02():
    ver_tuple = tuple(int(x) for x in config.APP_VERSION_NAME.split("."))
    assert ver_tuple >= (1, 8, 1, 2)
    assert config.APP_VERSION_CODE >= 102
    manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:versionCode="{config.APP_VERSION_CODE}"' in manifest
    assert f'android:versionName="{config.APP_VERSION_NAME}"' in manifest
    upd = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
    assert upd["versionCode"] == config.APP_VERSION_CODE
    assert upd["versionName"] == config.APP_VERSION_NAME


def test_offline_poi_mapping_global_landmarks():
    # Zion National Park, Utah
    zion_en = offline_reverse_geocode_from_places(37.2982, -113.0263, lang="en")
    assert "Zion National Park" in zion_en
    assert "Utah" in zion_en
    assert "United States" in zion_en

    # Wat Yai Chai Mongkhon, Ayutthaya
    wat_th = offline_reverse_geocode_from_places(14.3458, 100.5920, lang="th")
    assert "วัดใหญ่ชัยมงคล" in wat_th
    assert "อยุธยา" in wat_th

    # China (Forbidden City)
    cn_en = offline_reverse_geocode_from_places(39.9163, 116.3972, lang="en")
    assert "Forbidden City" in cn_en
    assert "Beijing" in cn_en

    # Japan (Senso-ji)
    jp_en = offline_reverse_geocode_from_places(35.7148, 139.7967, lang="en")
    assert "Senso-ji" in jp_en
    assert "Tokyo" in jp_en

    # South Korea (Gyeongbokgung)
    kr_en = offline_reverse_geocode_from_places(37.5796, 126.9770, lang="en")
    assert "Gyeongbokgung" in kr_en
    assert "Seoul" in kr_en


def test_china_gcj02_conversion_and_region_detection():
    assert detect_geocode_region(39.9163, 116.3972) == "cn"
    assert detect_geocode_region(35.7148, 139.7967) == "jp"
    assert detect_geocode_region(37.5796, 126.9770) == "kr"
    assert detect_geocode_region(14.3458, 100.5920) == "th"
    assert detect_geocode_region(37.2982, -113.0263) == "global"

    assert is_in_china_mainland(39.9163, 116.3972) is True
    assert is_in_china_mainland(22.3193, 114.1694) is False  # Hong Kong uses WGS84

    g_lat, g_lon = wgs84_to_gcj02(39.9163, 116.3972)
    assert abs(g_lat - 39.9163) > 0.0005
    assert abs(g_lon - 116.3972) > 0.0005
    w_lat, w_lon = gcj02_to_wgs84(g_lat, g_lon)
    assert abs(w_lat - 39.9163) < 0.001
    assert abs(w_lon - 116.3972) < 0.001


def test_reverse_geocode_poi_extraction_and_never_caches_gps(tmp_path):
    cm = CacheManager(tmp_path / "test_cache.db")
    try:
        cm.save_cached_geocode(37.2982, -113.0263, "GPS 37.30, -113.03", lang="en")
        assert cm.get_cached_geocode(37.2982, -113.0263, lang="en") is None

        def fake_fetcher(_url: str) -> dict:
            return {
                "address": {
                    "national_park": "Zion National Park",
                    "town": "Springdale",
                    "state": "Utah",
                    "country": "United States",
                }
            }

        loc = reverse_geocode_location(
            37.2982,
            -113.0263,
            cache_manager=cm,
            allow_network=True,
            http_fetcher=fake_fetcher,
            lang="en",
        )
        assert "Zion National Park" in loc
        assert "Utah" in loc
        assert cm.get_cached_geocode(37.2982, -113.0263, lang="en") == loc

        # User-confirmed POI updates geocode_cache & nearby photo_cache rows
        in_dir = str(tmp_path / "photos")
        fp = str(tmp_path / "photos" / "IMG_001.jpg")
        cm._conn.execute(
            """
            INSERT INTO photo_cache (input_dir, file_path, file_size, mtime_ns, gps_lat, gps_lon, location_name, updated_at)
            VALUES (?, ?, 1024, 1000, ?, ?, '', '2026-01-01T00:00:00')
            """,
            (in_dir, fp, 14.3458, 100.5920),
        )
        cm._conn.commit()
        assert cm.confirm_poi_geocode(14.3458, 100.5920, "วัดใหญ่ชัยมงคล, พระนครศรีอยุธยา", lang="th") is True
        row = cm._conn.execute("SELECT location_name FROM photo_cache WHERE file_path = ?", (fp,)).fetchone()
        assert row is not None and "วัดใหญ่ชัยมงคล" in row["location_name"]
        assert cm.confirm_poi_geocode(14.3458, 100.5920, "GPS 14.35, 100.59", lang="th") is False
    finally:
        cm.close()


def test_flexible_search_gps_radius_and_technical_terms(tmp_path):
    cm = CacheManager(tmp_path / "search_cache.db")
    try:
        in_dir = str(tmp_path / "trip")
        rows = [
            (in_dir, f"{in_dir}/EOS_R5_001.CR3", 25000000, 1000, "2026-04-12T09:00:00", 37.2982, -113.0263, "", "exif", 0.0, 0, "1_Best"),
            (in_dir, f"{in_dir}/IMG_20260413.HEIC", 4000000, 1000, "2026-04-13T11:00:00", 14.3458, 100.5920, "", "exif", 0.72, 1, "1_Best"),
            (in_dir, f"{in_dir}/ISO1600_night.jpg", 3000000, 1000, "2026-04-14T21:00:00", 39.9163, 116.3972, "Forbidden City, Beijing, China", "mtime", 0.1, 0, "1_Best"),
        ]
        for r in rows:
            cm._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns, captured_at,
                    gps_lat, gps_lon, location_name, timestamp_source,
                    bokeh_score, has_bokeh_subject, category, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-04-15T00:00:00')
                """,
                r,
            )
        cm._conn.commit()

        # GPS radius match even when location_name is empty
        radii = match_location_gps_radii("Zion National Park")
        assert any("Zion" in lbl for _, _, _, lbl in radii)
        res_zion = cm.search_indexed_photos(query="Zion")
        assert any("EOS_R5_001.CR3" in x["file_path"] for x in res_zion)

        res_wat = cm.search_indexed_photos(query="วัดใหญ่ชัยมงคล")
        assert any("IMG_20260413.HEIC" in x["file_path"] for x in res_wat)

        # Short & technical terms
        assert any("EOS_R5_001.CR3" in x["file_path"] for x in cm.search_indexed_photos(query="RAW"))
        assert any("EOS_R5_001.CR3" in x["file_path"] for x in cm.search_indexed_photos(query="EOS"))
        assert any("IMG_20260413.HEIC" in x["file_path"] for x in cm.search_indexed_photos(query="HEIC"))
        assert any("IMG_20260413.HEIC" in x["file_path"] for x in cm.search_indexed_photos(query="DOF"))
        assert any("ISO1600_night.jpg" in x["file_path"] for x in cm.search_indexed_photos(query="ISO"))
        assert len(cm.search_indexed_photos(query="EXIF")) >= 2
    finally:
        cm.close()


def test_voice_normalization_and_anti_dead_end_fallback(tmp_path):
    assert strip_thai_tone_marks("วัดใหญ่ชัยมงคล") == "วัดใหญชัยมงคล"
    cands = generate_voice_search_candidates("วัด ใหญ่ ชัย มงคล")
    assert any("วัดใหญ่ชัยมงคล" in c for c in cands)
    assert any("wat yai chai mongkhon" in c.lower() for c in cands)

    cm = CacheManager(tmp_path / "voice_cache.db")
    try:
        in_dir = str(tmp_path / "ayutthaya")
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at,
                gps_lat, gps_lon, location_name, category, updated_at
            ) VALUES (?, ?, 1024, 1000, '2026-05-01T10:00:00', 14.3458, 100.5920, 'วัดใหญ่ชัยมงคล, พระนครศรีอยุธยา', '1_Best', '2026-05-01T10:00:00')
            """,
            (in_dir, f"{in_dir}/temple_01.jpg"),
        )
        cm._conn.commit()
        sec = SecretarySearchEngine(cm)
        res = sec.search("วัด ใหญ ชัยมงคล อยุธยา", lang="th")
        assert res["ok"] is True
        assert res["total"] >= 1
    finally:
        cm.close()


def test_android_and_web_bridges_present():
    main_java = (ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java").read_text(encoding="utf-8")
    assert "openMapPicker" in main_java
    assert "getTtsStatusJson" in main_java
    assert "missing_local_voice" in main_java
    assert "EXTRA_LANGUAGE_PREFERENCE" in main_java

    cache_java = (ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "CacheDb.java").read_text(encoding="utf-8")
    assert ("DB_VERSION = 7" in cache_java) or ("DB_VERSION = 8" in cache_java)
    assert "geocode_cache" in cache_java
    assert "confirmPoiGeocode" in cache_java

    web_py = (ROOT / "web_app.py").read_text(encoding="utf-8")
    assert "micLangSelect" in web_py
    assert "voiceHeardBar" in web_py
    assert "/api/geocode/confirm-poi" in web_py
