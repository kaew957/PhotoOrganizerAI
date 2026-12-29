"""Regression and release tests for PhotoOrganizerAI v1.8.1.01 (versionCode: 101)."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import sync_to_gdrive  # noqa: E402
import web_app  # noqa: E402
from core.cache_manager import CacheManager  # noqa: E402
from core.models import PhotoRecord  # noqa: E402
from core.search_synonyms import (  # noqa: E402
    detect_intent_sql,
    expand_location_terms,
    match_location_gps_boxes,
)
from core.secretary_search import SecretarySearchEngine  # noqa: E402
from core.smart_organizer import (  # noqa: E402
    DEFAULT_UNKNOWN_LOCATION,
    offline_reverse_geocode_from_places,
    reverse_geocode_location,
)


def _read(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Scan 42% Hang / Crash Fix, Checkpoint Recovery & Gallery/Session Integrity
# ---------------------------------------------------------------------------

def test_android_scan_42_percent_guards_and_checkpoint_recovery():
    photo_engine = _read("android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java")
    cache_db = _read("android-app/src/com/kaew957/photoorganizerai/CacheDb.java")
    scan_svc = _read("android-app/src/com/kaew957/photoorganizerai/ScanService.java")

    # Stage 1 must compute total after Stage 0 screenshot filtering so records.get(i) never OOB at ~42%
    assert "total = records.size();" in photo_engine
    # Worker must catch Throwable and preserve progress/total_files instead of zeroing session counts
    assert "catch (Throwable exc)" in photo_engine
    assert "catch (Throwable perItemErr)" in photo_engine
    # Decode must guard extreme panoramas and OOM
    assert "catch (OutOfMemoryError" in photo_engine

    # CacheDb v6+ must store dup/set grouping metadata & expose checkpoint resume helpers
    assert ("DB_VERSION = 6" in cache_db) or ("DB_VERSION = 7" in cache_db)
    assert "dup_group_id" in cache_db
    assert "duplicate_of" in cache_db
    assert "getLatestUnfinishedCheckpoint" in cache_db
    assert "dismissCheckpoint" in cache_db
    assert '"/api/resume/latest"' in scan_svc
    assert '"/api/resume/dismiss"' in scan_svc


def test_gallery_duplicates_no_zero_with_selected_and_load_cache_recovery(tmp_path):
    in_dir = tmp_path / "DCIM" / "Camera"
    out_dir = tmp_path / "Sorted"
    in_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    orig_p = in_dir / "IMG_1001.jpg"
    dup_p = in_dir / "IMG_1002.jpg"
    best_p = in_dir / "IMG_1003.jpg"
    for p in (orig_p, dup_p, best_p):
        Image.new("RGB", (800, 600), (100, 140, 180)).save(p, "JPEG")

    state = web_app.MobileAppState()
    state.cache_manager = CacheManager(db_path=tmp_path / "cache.db")
    try:
        sid = state.cache_manager.create_scan_session(
            in_dir, out_dir, "blur,dup,group", "inplace", total_files=0, status="Paused"
        )
        r_orig = PhotoRecord(
            path=orig_p,
            captured_at=datetime(2025, 6, 1, 10, 0, 0),
            width=800,
            height=600,
            file_size=orig_p.stat().st_size,
            mtime_ns=orig_p.stat().st_mtime_ns,
            category=config.FOLDER_BEST_PICKS,
            blur_type="sharp",
            effective_sharpness=240.0,
        )
        r_dup = PhotoRecord(
            path=dup_p,
            captured_at=datetime(2025, 6, 1, 10, 0, 5),
            width=800,
            height=600,
            file_size=dup_p.stat().st_size,
            mtime_ns=dup_p.stat().st_mtime_ns,
            is_duplicate=True,
            duplicate_of=orig_p,
            dup_group_id=1,
            category=config.FOLDER_DUPLICATES,
            blur_type="sharp",
            effective_sharpness=210.0,
        )
        r_best = PhotoRecord(
            path=best_p,
            captured_at=datetime(2025, 6, 1, 11, 0, 0),
            width=800,
            height=600,
            file_size=best_p.stat().st_size,
            mtime_ns=best_p.stat().st_mtime_ns,
            category=config.FOLDER_BEST_PICKS,
            blur_type="sharp",
            effective_sharpness=260.0,
        )
        for rec in (r_orig, r_dup, r_best):
            state.cache_manager.upsert_scan_metadata(in_dir, rec)
            state.cache_manager.save_blur_result(in_dir, rec)
        state.cache_manager.save_duplicate_status(in_dir, r_dup)
        state.cache_manager.save_set_assignments(in_dir, [r_orig, r_best])
        state.cache_manager.upsert_session_files(sid, [r_orig, r_dup, r_best])

        # Reload session whose session row had total_files == 0 and confirm photo_cache recovery populates counts
        loaded = state.load_session_into_workspace(sid)
        assert loaded["ok"] is True
        assert loaded["total_files"] >= 3
        assert state.counts["dup"] == 1
        assert state.counts["best"] >= 2

        # Must never report 0 photos while having checked_count > 0 in 3_Duplicates (Original + Duplicate pair = 2 items)
        gal_dup = state.get_gallery_payload(config.FOLDER_DUPLICATES, page=1, page_size=60)
        assert gal_dup["total"] == 2
        assert len(gal_dup["items"]) == 2
        assert gal_dup["checked_count"] == sum(1 for it in gal_dup["items"] if it.get("checked"))
        assert 1 <= gal_dup["checked_count"] <= gal_dup["total"]

        # Removing dup items or having zero visible items must never leave orphan checked_count > 0
        state.gallery_items[config.FOLDER_DUPLICATES].clear()
        state.checked_keys[config.FOLDER_DUPLICATES].add("nonexistent_key_999")
        gal_empty = state.get_gallery_payload(config.FOLDER_DUPLICATES, page=1, page_size=60)
        assert gal_empty["total"] == 0
        assert gal_empty["checked_count"] == 0
    finally:
        state.cache_manager.close()


def test_mobile_html_idle_gallery_never_stuck_preparing():
    html = web_app.MOBILE_HTML
    assert "&& lastCatCnt > 0" not in html


# ---------------------------------------------------------------------------
# 2. English Default i18n Sweep & Topbar/Settings Gear/Sticky Search Layout
# ---------------------------------------------------------------------------

def test_english_default_ui_and_topbar_layout():
    html = web_app.MOBILE_HTML
    assert '<html lang="en"' in html

    # Navigation, subfolder select, exclusion notice & Connect cards must have English defaults
    assert 'data-i18n="nav_gallery">Photos<' in html
    assert 'data-i18n="nav_collections">Collections<' in html
    assert 'data-i18n="nav_scan">Scan / AI<' in html
    assert 'data-i18n="opt_all_subfolders">📁 All Subfolders...<' in html
    assert "Screenshots and videos are excluded from scanning" in html
    assert 'data-i18n="col_detail_title">📚 Collection Items<' in html
    assert 'data-i18n="conn_pick_usb"' in html

    # No unconditional Thai in critical JS status / browser / modal renderers
    assert "isTh ? `📁 โฟลเดอร์ย่อย" in html
    assert "isTh ? '✨ พร้อมใช้งาน PhotoOrganizerAI v' : '✨ PhotoOrganizerAI ready • v'" in html

    # Sticky top search layout: root containers must not break sticky compositing & gear sits inside row2
    assert "overflow-x: clip !important;" in html
    assert "overflow-y: visible !important;" in html
    row2_start = html.index('class="topbar-row2"')
    row2_end = html.index("</header>", row2_start)
    row2_block = html[row2_start:row2_end]
    assert 'id="btnTopProfile"' in row2_block
    row1_block = html[html.index('class="topbar-row1"'):row2_start]
    assert 'id="btnTopProfile"' not in row1_block


# ---------------------------------------------------------------------------
# 3. US GPS Place Mapping & Coordinate Reverse Geocoding / Offline Fallback
# ---------------------------------------------------------------------------

def test_us_gps_search_mapping_and_coordinate_re_geocoding(tmp_path):
    # Word-boundary guard: "focus" / "use" must NEVER expand to United States
    assert match_location_gps_boxes("focus") == []
    assert match_location_gps_boxes("use portrait") == []
    assert "united states" not in expand_location_terms("focus")

    # Country, states & cities map to valid US GPS bounding boxes and do not trigger non-location SQL intent
    for q in ("United States", "USA", "US", "California", "Nevada", "Utah", "Texas", "Las Vegas", "Los Angeles"):
        assert match_location_gps_boxes(q), f"Expected GPS bounding box for {q}"
        assert detect_intent_sql(q) == []

    # Offline reverse geocode maps US coordinates into City/State/Country instead of "ไม่ระบุสถานที่"
    la_name = offline_reverse_geocode_from_places(34.0522, -118.2437, lang="en")
    nv_name = offline_reverse_geocode_from_places(36.1699, -115.1398, lang="en")
    ut_name = offline_reverse_geocode_from_places(37.2982, -113.0263, lang="en")
    tx_name = offline_reverse_geocode_from_places(29.7604, -95.3698, lang="en")
    assert "Los Angeles" in la_name and "California" in la_name and "United States" in la_name
    assert "Las Vegas" in nv_name and "Nevada" in nv_name and "United States" in nv_name
    assert "Zion" in ut_name and "Utah" in ut_name
    assert "Houston" in tx_name and "Texas" in tx_name and "United States" in tx_name

    # Coordinates inside Nevada (Las Vegas) must NOT be matched as California
    ca_boxes = match_location_gps_boxes("California")
    assert not any(b[0] <= 36.1699 <= b[1] and b[2] <= -115.1398 <= b[3] for b in ca_boxes)

    # Online Nominatim formatter includes city + state + country when country is provided
    def fake_us_fetch(url: str):
        return {
            "address": {
                "city": "Las Vegas",
                "county": "Clark County",
                "state": "Nevada",
                "country": "United States",
            }
        }

    cm = CacheManager(db_path=tmp_path / "cache.db")
    try:
        loc_us = reverse_geocode_location(36.1699, -115.1398, cache_manager=cm, http_fetcher=fake_us_fetch, lang="en")
        assert "Las Vegas" in loc_us and "Nevada" in loc_us and "United States" in loc_us
        assert "Clark County" not in loc_us

        # Coordinate placeholder "GPS ..." must never poison geocode_cache
        cm.save_cached_geocode(10.123, 20.456, "GPS 10.12, 20.46", lang="en")
        assert cm.get_cached_geocode(10.123, 20.456, lang="en") is None

        # Seed US photos with coordinate-only "GPS ..." / empty location_name and verify search + re-geocode
        us_dir = tmp_path / "USA_Trip"
        us_dir.mkdir()
        coords = [
            ("la_trip.jpg", 34.0522, -118.2437, "GPS 34.05, -118.24"),
            ("vegas.jpg", 36.1699, -115.1398, "GPS 36.17, -115.14"),
            ("zion.jpg", 37.2982, -113.0263, ""),
            ("houston.jpg", 29.7604, -95.3698, "GPS 29.76, -95.37"),
        ]
        for fn, lat, lon, raw_loc in coords:
            fp = us_dir / fn
            Image.new("RGB", (1000, 750), (140, 170, 210)).save(fp, "JPEG")
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 7, 4, 15, 0, 0),
                timestamp_source="exif",
                width=1000,
                height=750,
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                gps_lat=lat,
                gps_lon=lon,
                location_name=raw_loc,
                category=config.FOLDER_BEST_PICKS,
                blur_type="sharp",
                effective_sharpness=250.0,
            )
            cm.upsert_scan_metadata(us_dir, rec)
            cm.save_blur_result(us_dir, rec)
            cm.save_photo_metadata_tags(us_dir, fp, gps_lat=lat, gps_lon=lon, location_name=raw_loc)

        engine = SecretarySearchEngine(cm)
        res_us = engine.search("United States", allow_siglip=False, allow_fs_fallback=False)
        assert {it["filename"] for it in res_us["items"]} == {"la_trip.jpg", "vegas.jpg", "zion.jpg", "houston.jpg"}

        res_usa = engine.search("USA", allow_siglip=False, allow_fs_fallback=False)
        assert len(res_usa["items"]) == 4

        res_ca = engine.search("California", allow_siglip=False, allow_fs_fallback=False)
        assert [it["filename"] for it in res_ca["items"]] == ["la_trip.jpg"]

        res_nv = engine.search("Nevada", allow_siglip=False, allow_fs_fallback=False)
        assert [it["filename"] for it in res_nv["items"]] == ["vegas.jpg"]

        res_ut = engine.search("Utah", allow_siglip=False, allow_fs_fallback=False)
        assert [it["filename"] for it in res_ut["items"]] == ["zion.jpg"]

        res_tx = engine.search("Texas", allow_siglip=False, allow_fs_fallback=False)
        assert [it["filename"] for it in res_tx["items"]] == ["houston.jpg"]

        # Refresh index must upgrade cached "GPS ..." placeholders to resolved city/state/country names offline
        state = web_app.MobileAppState()
        state.cache_manager = cm
        ref = state.refresh_collections_index(allow_network_geocode=False, lang="en", time_budget_sec=3.0)
        assert ref["ok"] is True
        assert ref["gps_named_count"] == 4
        ov_places = [g["name"] for g in ref["overview"]["collections"]["places"]["groups"]]
        assert any("Los Angeles" in n and "California" in n for n in ov_places)
        assert any("Las Vegas" in n and "Nevada" in n for n in ov_places)
    finally:
        cm.close()


# ---------------------------------------------------------------------------
# 4. Memories Unlimited (>12), Pagination, Document Filter & People & Pets
# ---------------------------------------------------------------------------

def test_memories_no_12_limit_scenic_filter_and_people_refresh(tmp_path):
    state = web_app.MobileAppState()
    state.cache_manager = CacheManager(db_path=tmp_path / "cache.db")
    try:
        d = tmp_path / "Vacation"
        d.mkdir()

        # Seed 16 sharp EXIF photos (including scenic flat-sky & trip photos)
        for i in range(16):
            fp = d / f"IMG_TRIP_{i:02d}.jpg"
            im = Image.new("RGB", (1200, 900), (110, 160, 220))
            im.save(fp, "JPEG")
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 8, 1 + (i % 5), 17, 15, 0),
                timestamp_source="exif",
                width=1200,
                height=900,
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                gps_lat=34.0522,
                gps_lon=-118.2437,
                location_name="Los Angeles, California, United States",
                blur_type="bokeh" if i % 2 == 0 else "sharp",
                bokeh_score=0.25 if i % 2 == 0 else 0.0,
                is_landscape_scene=True,
                border_flat_ratio=0.72,  # High flat sky border must NOT force real camera scenic into Documents
                border_white_ratio=0.42,
                category=config.FOLDER_BEST_PICKS,
                effective_sharpness=240.0 + i,
            )
            state.cache_manager.upsert_scan_metadata(d, rec)
            state.cache_manager.save_blur_result(d, rec)
            state.cache_manager.save_photo_metadata_tags(
                d, fp, gps_lat=rec.gps_lat, gps_lon=rec.gps_lon, location_name=rec.location_name
            )

        # Seed 2 photos with faces_detected=1 and empty person_labels -> Refresh Index must group People & Pets
        for j in range(2):
            fp = d / f"IMG_PORTRAIT_{j}.jpg"
            Image.new("RGB", (1000, 800), (210, 170, 140)).save(fp, "JPEG")
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 8, 10, 12, 0, 0),
                timestamp_source="exif",
                width=1000,
                height=800,
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                faces_detected=1,
                border_flat_ratio=0.50,
                category=config.FOLDER_BEST_PICKS,
                blur_type="sharp",
                effective_sharpness=280.0,
            )
            state.cache_manager.upsert_scan_metadata(d, rec)
            state.cache_manager.save_blur_result(d, rec)

        # Seed an explicit mobile screenshot that must stay ONLY in Documents, never in Memories covers or lists
        shot = d / "Screenshot_20250810_120500.png"
        Image.new("RGB", (1080, 2400), (245, 245, 245)).save(shot, "PNG")
        rec_shot = PhotoRecord(
            path=shot,
            captured_at=datetime(2025, 8, 10, 12, 5, 0),
            timestamp_source="mtime",
            width=1080,
            height=2400,
            file_size=shot.stat().st_size,
            mtime_ns=shot.stat().st_mtime_ns,
            border_flat_ratio=0.80,
            category=config.FOLDER_BEST_PICKS,
            blur_type="sharp",
            effective_sharpness=300.0,
        )
        state.cache_manager.upsert_scan_metadata(d, rec_shot)
        state.cache_manager.save_blur_result(d, rec_shot)

        ref = state.refresh_collections_index(allow_network_geocode=False, lang="en", time_budget_sec=3.0)
        assert ref["ok"] is True
        ov = ref["overview"]
        mems = {m["id"]: m for m in ov["memories"]}
        cols = ov["collections"]

        # Best Picks & Years/Places/Dates must return > 12 items (12-photo truncation removed!)
        assert len(mems["best_picks"]["items"]) == 18
        assert len(cols["places"]["groups"][0]["items"]) == 16
        assert len(cols["years"]["groups"][0]["items"]) == 18

        # Screenshot excluded from all Memories covers & items, present in Documents; scenic camera photos NOT in Documents
        doc_names = {str(it["filename"]).lower() for it in cols["documents"]["items"]}
        assert doc_names == {"screenshot_20250810_120500.png"}
        for m in ov["memories"]:
            assert "Screenshot_" not in str(m.get("cover_path") or "")
            assert all("Screenshot_" not in str(it.get("filename") or "") for it in m["items"])

        # People & Pets populated cleanly even when person_labels started empty
        assert cols["people_pets"]["photo_count"] >= 2
        assert cols["people_pets"]["count"] >= 1
        assert ref["people_status"] == "grouped"

        # Client-side pagination Load More present in web_app.py
        assert "const PAGE_SIZE = 48;" in web_app.MOBILE_HTML
        assert "col_load_more_tpl" in web_app.MOBILE_HTML
    finally:
        state.cache_manager.close()


# ---------------------------------------------------------------------------
# 5. Version v1.8.1.01, Android Signing Config & Google Drive Sync Map
# ---------------------------------------------------------------------------

def test_v1_8_1_01_release_parity_and_signing_config():
    assert config.APP_VERSION_CODE >= 101

    upd = json.loads(_read("update.json"))
    assert upd["versionName"] == config.APP_VERSION_NAME
    assert upd["versionCode"] == config.APP_VERSION_CODE
    assert upd["apkFileName"] == f"PhotoOrganizerAI-v{config.APP_VERSION_NAME}.apk"

    manifest = _read("android-app/AndroidManifest.xml")
    assert f'android:versionCode="{config.APP_VERSION_CODE}"' in manifest
    assert f'android:versionName="{config.APP_VERSION_NAME}"' in manifest

    vi = _read("version_info.txt")
    assert config.APP_VERSION_NAME in vi

    ps = _read("PROJECT_STATUS.md")
    assert f"v{config.APP_VERSION_NAME}" in ps
    assert f"versionCode: {config.APP_VERSION_CODE}" in ps

    # Android build.ps1 and build_apk.sh must share identical keystore/alias config
    build_ps1 = _read("android-app/build.ps1")
    build_sh = _read("android-app/build_apk.sh")
    assert "photoorganizer_dev.jks" in build_ps1 and "photoorganizer_dev.jks" in build_sh
    assert 'KeyAlias = "photoorganizer_dev"' in build_ps1 and 'KEY_ALIAS="photoorganizer_dev"' in build_sh
    assert (ROOT / "android-app/keystore/photoorganizer_dev.jks").is_file()

    # Android PhotoEngine also includes US GPS region lookup, unrestricted Memories, and document filter
    photo_engine = _read("android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java")
    assert "OFFLINE_REGION_BOXES" in photo_engine
    assert "matchRegionsForQuery" in photo_engine
    assert "isDocumentOrScreenshotPhoto" in photo_engine
    assert "toJsonArraySlice(items, 2000)" in photo_engine

    # Google Drive sync map covers key Python + Android native + v1.8.1.01 test files
    mapped_srcs = {src for src, _ in sync_to_gdrive.SYNC_FILE_MAP}
    for req in (
        "PROJECT_STATUS.md",
        "config.py",
        "core/pipeline.py",
        "core/scanner.py",
        "core/cache_manager.py",
        "core/secretary_search.py",
        "core/search_synonyms.py",
        "core/places_data.json",
        "core/smart_organizer.py",
        "tests/test_v1_8_1_01_fixes_and_release.py",
        "android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java",
        "android-app/src/com/kaew957/photoorganizerai/ScanService.java",
        "android-app/src/com/kaew957/photoorganizerai/CacheDb.java",
        "android-app/AndroidManifest.xml",
    ):
        assert req in mapped_srcs
