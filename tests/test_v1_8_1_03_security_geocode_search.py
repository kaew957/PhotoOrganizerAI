import json
import sqlite3
from pathlib import Path

from core.cache_manager import CacheManager
from core.search_synonyms import load_places_data
from core.secretary_search import _query_photo_cache_keywords, _run_hybrid_query
from core.smart_organizer import DEFAULT_UNKNOWN_LOCATION, reverse_geocode_location


ROOT = Path(__file__).resolve().parents[1]


def test_reverse_geocode_network_failure_falls_back_to_offline_places(tmp_path):
    cm = CacheManager(tmp_path / "cache.db")
    try:
        # Bangkok Suan Luang Rama IX coordinates: network raises -> must fall back to offline places_data.json
        def failing_fetcher(_url: str):
            raise ConnectionError("network down")

        loc = reverse_geocode_location(
            13.6881,
            100.6626,
            cache_manager=cm,
            allow_network=True,
            http_fetcher=failing_fetcher,
            lang="th",
        )
        assert loc != DEFAULT_UNKNOWN_LOCATION
        assert not loc.upper().startswith("GPS ")

        # Also when fetcher returns empty dict (no address -> DEFAULT_UNKNOWN_LOCATION)
        loc2 = reverse_geocode_location(
            13.6881,
            100.6626,
            cache_manager=None,
            allow_network=True,
            http_fetcher=lambda _u: {},
            lang="en",
        )
        assert loc2 != DEFAULT_UNKNOWN_LOCATION
        assert not loc2.upper().startswith("GPS ")
    finally:
        cm.close()


def test_reverse_geocode_never_caches_gps_string_over_existing_name(tmp_path):
    cm = CacheManager(tmp_path / "cache.db")
    try:
        cm.save_cached_geocode(13.7563, 100.5018, "กรุงเทพมหานคร", lang="th")
        cm.save_cached_geocode(13.7563, 100.5018, "GPS 13.7563, 100.5018", lang="th")
        assert cm.get_cached_geocode(13.7563, 100.5018, lang="th") == "กรุงเทพมหานคร"

        # If network returns a "GPS ..." name for an uncached coordinate, it must not be cached
        loc = reverse_geocode_location(
            13.7500,
            100.5000,
            cache_manager=cm,
            allow_network=True,
            http_fetcher=lambda _u: {"name": "GPS 13.7500, 100.5000", "address": {}},
            lang="th",
        )
        assert not loc.upper().startswith("GPS ")
        cached = cm.get_cached_geocode(13.7500, 100.5000, lang="th")
        assert cached is None or not cached.upper().startswith("GPS ")
    finally:
        cm.close()


def test_places_data_single_source_of_truth_and_synonyms(tmp_path):
    places = load_places_data()
    assert "landmark_aliases" in places
    assert "hybrid_query_replacements" in places
    assert "สวนหลวงร.9" in places["landmark_aliases"]
    assert "เซ็นทรัลเวิลด์" in places["hybrid_query_replacements"]

    sec_src = (ROOT / "core" / "secretary_search.py").read_text(encoding="utf-8")
    assert "_TH_ALIAS_H" not in sec_src
    assert "file_path LIKE '%{yr}%'" not in sec_src

    # Verify hybrid query & keyword query work with consolidated places_data.json
    db_path = tmp_path / "search_test.db"
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute(
        """
        CREATE TABLE photo_cache (
            id INTEGER PRIMARY KEY,
            input_dir TEXT,
            file_path TEXT,
            location_name TEXT,
            captured_at TEXT,
            created_at TEXT,
            quality_score REAL DEFAULT 80.0,
            gps_lat REAL,
            gps_lon REAL,
            has_bokeh_subject INTEGER DEFAULT 0,
            bokeh_score REAL DEFAULT 0.0,
            blur_type TEXT DEFAULT 'none'
        )
        """
    )
    con.execute(
        "INSERT INTO photo_cache (input_dir, file_path, location_name, captured_at, quality_score, gps_lat, gps_lon) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("D:/Photos", "D:/Photos/2023/centralworld_01.jpg", "ปทุมวัน กรุงเทพมหานคร", "2023-05-01", 95.0, 13.7466, 100.5393),
    )
    con.commit()

    cur = con.cursor()
    res_hybrid = _run_hybrid_query(cur, "เซ็นทรัลเวิลด์ 2023", 10)
    assert res_hybrid is not None
    assert len(res_hybrid) == 1

    res_kw = _query_photo_cache_keywords(db_path, "อิมแพ็ค", 10)
    assert isinstance(res_kw, list)
    con.close()


def test_android_security_hardening_and_dead_code_removal():
    scan_svc = (ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "ScanService.java").read_text(encoding="utf-8")
    main_act = (ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java").read_text(encoding="utf-8")
    index_html = (ROOT / "android-app" / "assets" / "index.html").read_text(encoding="utf-8")

    # 1. Loopback session token
    assert "getOrCreateSessionToken()" in scan_svc
    assert "x-session-token" in scan_svc
    assert "constantTimeEquals(getOrCreateSessionToken(), reqSessionToken)" in scan_svc
    assert "/#token=" in main_act
    assert "savedSessionToken" in index_html
    assert "X-Session-Token" in index_html

    # 2. Host & Origin validation
    assert "isAllowedHost(hostHeader)" in scan_svc
    assert "isAllowedOrigin(originHeader)" in scan_svc
    assert "forbidden host" in scan_svc
    assert "forbidden origin" in scan_svc

    # 3. Rate limit for lanPin (429 Too Many Requests)
    assert "PIN_MAX_FAILURES = 5" in scan_svc
    assert "PIN_LOCKOUT_MS = 60_000L" in scan_svc
    assert "isPinRateLimited(" in scan_svc
    assert "sendJson(out, 429" in scan_svc

    # 4. Dead code buildCollectionsOverviewJson() removed from ScanService.java
    assert "private JSONObject buildCollectionsOverviewJson()" not in scan_svc


def test_ci_checksum_and_project_status_sync():
    ci_yml = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "Compute release checksums and update update.json" in ci_yml
    assert "sha256_and_size" in ci_yml

    status_md = (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
    update_json = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
    assert update_json.get("macosStatus") == "unavailable_in_release"
    assert "unavailable_in_release" in status_md
