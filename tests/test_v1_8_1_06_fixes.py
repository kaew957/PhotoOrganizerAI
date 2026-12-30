from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.search_synonyms import expand_location_terms
from core.secretary_search import SecretarySearchEngine, _score_and_rank_poi_rows
from core.smart_organizer import offline_reverse_geocode_from_places
import web_app
from web_app import MobileAppState


def _make_photo(path: Path, color: tuple[int, int, int] = (40, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (120, 120), color)
    im.save(path, format="JPEG")
    return path


def _make_code_screen(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (160, 160), (20, 24, 30))
    dr = ImageDraw.Draw(im)
    for y in range(10, 150, 10):
        for x in range(12, 140, 14):
            dr.line([(x, y), (x + 8, y)], fill=(245, 245, 245), width=3)
    im.save(path, format="JPEG")
    return path


def _upsert(cm: CacheManager, input_dir: Path, file_path: Path, **kwargs) -> None:
    st = file_path.stat()
    rec = PhotoRecord(
        path=file_path,
        file_size=st.st_size,
        mtime_ns=st.st_mtime_ns,
        captured_at=kwargs.get("captured_at", datetime(2026, 7, 17, 10, 0, 0)),
        timestamp_source=kwargs.get("timestamp_source", "exif"),
        width=kwargs.get("width", 120),
        height=kwargs.get("height", 120),
        effective_sharpness=kwargs.get("effective_sharpness", 250.0),
        blur_type=kwargs.get("blur_type", "sharp"),
        faces_detected=kwargs.get("faces_detected", 0),
        eyes_closed=kwargs.get("eyes_closed", 0),
        phash=kwargs.get("phash", ""),
        category=kwargs.get("category", config.FOLDER_BEST_PICKS),
        destination_path=kwargs.get("destination_path"),
        gps_lat=kwargs.get("gps_lat"),
        gps_lon=kwargs.get("gps_lon"),
        location_name=kwargs.get("location_name", ""),
        person_labels=kwargs.get("person_labels", []),
        dup_group_id=kwargs.get("dup_group_id"),
        set_id=kwargs.get("set_id"),
    )
    cm.upsert_scan_metadata(input_dir, rec)
    cm.save_blur_result(input_dir, rec)
    if rec.phash:
        cm.save_phash(input_dir, rec)
    if rec.dup_group_id is not None:
        cm.save_duplicate_status(input_dir, rec)
    cm.save_final_classification(input_dir, rec)
    cm.save_photo_metadata_tags(
        input_dir,
        file_path,
        location_name=rec.location_name or None,
        person_labels=rec.person_labels or None,
    )


def test_offline_reverse_geocode_rayong_and_korat():
    assert "ระยอง" in offline_reverse_geocode_from_places(12.66, 101.27, lang="th")
    assert "Rayong" in offline_reverse_geocode_from_places(12.66, 101.27, lang="en")
    assert "ระยอง" in offline_reverse_geocode_from_places(12.74, 101.28, lang="th")
    assert "นครราชสีมา" in offline_reverse_geocode_from_places(14.98, 102.09, lang="th")
    assert "Nakhon Ratchasima" in offline_reverse_geocode_from_places(14.98, 102.09, lang="en")


def test_search_aliases_fuzzy_and_blur_dup_filters(tmp_path: Path):
    la_terms = expand_location_terms("ลอส แอง เจ ลิส")
    assert "los angeles" in la_terms

    bkk_terms_th = expand_location_terms("งเทพ")
    bkk_terms_en = expand_location_terms("gkok")
    assert "bangkok" in bkk_terms_th
    assert "bangkok" in bkk_terms_en

    cm = CacheManager(tmp_path / "cache.db")
    try:
        d1 = tmp_path / "DCIM"
        d2 = tmp_path / "Pictures"
        p_blur = _make_photo(d1 / "IMG_blur.jpg")
        p_dup = _make_photo(d1 / "IMG_dup.jpg")
        p_place = _make_photo(d1 / "IMG_bkk.jpg")
        p_place_copy = _make_photo(d2 / "IMG_bkk.jpg")
        _upsert(cm, d1, p_blur, blur_type="motion_blur", category=config.FOLDER_BLURRY_OR_CLOSED_EYES)
        _upsert(cm, d1, p_dup, category=config.FOLDER_DUPLICATES, dup_group_id=1)
        _upsert(cm, d1, p_place, location_name="Bangkok, Thailand", phash="abcd1234abcd1234")
        _upsert(cm, d2, p_place_copy, location_name="Bangkok, Thailand", phash="abcd1234abcd1234")

        eng = SecretarySearchEngine(cm)
        res_blur = eng.search("รูปเบลอ")
        assert any(it["filename"].lower() == "img_blur.jpg" for it in res_blur["items"])

        res_dup = eng.search("รูปซ้ำ")
        assert any(it["filename"].lower() == "img_dup.jpg" for it in res_dup["items"])

        res_bkk = eng.search("bangkok")
        bkk_names = [it["filename"].lower() for it in res_bkk["items"]]
        assert bkk_names.count("img_bkk.jpg") == 1

        ranked, _ = _score_and_rank_poi_rows(
            [
                {"file_path": str(d1 / "Screenshot_bkk.png"), "location_name": "Bangkok", "border_flat_ratio": 0.7, "effective_sharpness": 300.0},
                {"file_path": str(p_place), "location_name": "Bangkok, Thailand", "effective_sharpness": 200.0},
            ],
            "bangkok",
        )
        assert Path(ranked[0]["file_path"]).name.lower() == "img_bkk.jpg"
    finally:
        cm.close()


def test_collections_dedup_docs_people_and_pinned(tmp_path: Path):
    cm = CacheManager(tmp_path / "cache.db")
    try:
        d1 = tmp_path / "DCIM"
        d2 = tmp_path / "Backup"
        p1 = _make_photo(d1 / "IMG_20261015_122341.jpg")
        p1_copy = _make_photo(d2 / "IMG_20261015_122341.jpg")
        p_coin = _make_photo(d1 / "coin_10baht.jpg")
        p_code = _make_code_screen(d1 / "IMG_code_screen.jpg")
        p_ss = _make_code_screen(d1 / "Screenshot_20260717.png")

        _upsert(cm, d1, p1, faces_detected=1, person_labels=["Alice"], location_name="Bangkok, Thailand", phash="1111222233334444")
        _upsert(cm, d2, p1_copy, faces_detected=1, person_labels=["Alice"], location_name="Bangkok, Thailand", phash="1111222233334444")
        _upsert(cm, d1, p_coin, faces_detected=1)
        _upsert(cm, d1, p_code, location_name="Bangkok, Thailand")
        _upsert(cm, d1, p_ss, timestamp_source="mtime", category="documents")

        cm.close()
        state = MobileAppState(cache_db_path=tmp_path / "cache.db", trash_dir=tmp_path / "trash")
        try:
            payload = state.get_collections_overview_payload(lang="th")
            cols = payload["collections"]

            # Places & People deduplicated, code screen excluded from Places & Cover
            bkk_places = [g for g in cols["places"]["groups"] if "กรุงเทพ" in g["name"] or "Bangkok" in g["name"]]
            assert len(bkk_places) == 1
            assert len(bkk_places[0]["items"]) == 1
            assert Path(bkk_places[0]["cover_path"]).name.lower() != "img_code_screen.jpg"

            # People excludes coin_10baht.jpg and deduplicates Alice
            person_names = {g["name"]: g for g in cols["people_pets"]["groups"]}
            assert "Alice" in person_names
            assert len(person_names["Alice"]["items"]) == 1
            all_person_files = [it["filename"].lower() for g in cols["people_pets"]["groups"] for it in g["items"]]
            assert "coin_10baht.jpg" not in all_person_files

            # Documents counter matches actual docs/screenshots
            assert cols["documents"]["count"] >= 2
            doc_files = {it["filename"].lower() for it in cols["documents"]["items"]}
            assert "screenshot_20260717.png" in doc_files
            assert "img_code_screen.jpg" in doc_files

            # Dates deduplicated
            date_labels = [g["name"] for g in cols["dates"]["groups"]]
            assert len(date_labels) == len(set(date_labels))

            # Pinned separates folders and places
            assert "pinned_folders" in cols["pinned"]
            assert "pinned_places" in cols["pinned"]

            # Storage saved has locked scope & status has per-category previews
            st = state.get_status_payload()
            assert st["storage_saved"]["scope"] in ("current_scan", "all_cache")
            assert set(st["recent_sorted_by_cat"].keys()) == {
                "4_Blurry_or_ClosedEyes",
                "3_Duplicates",
                "2_Review_Sets",
                "1_Best_Picks",
            }
        finally:
            state.cache_manager.close()
    finally:
        if not cm.is_closed():
            cm.close()


def test_ui_search_bar_pinned_filters_and_live_preview_layout():
    html = web_app.MOBILE_HTML
    assert 'id="micLangSelect"' not in html
    assert 'id="topSearchInput"' in html
    assert 'type="text"' in html
    assert 'id="liveSortedPanel"' not in html
    assert 'id="liveCatPreview_4_Blurry_or_ClosedEyes"' in html
    assert 'id="liveCatPreview_3_Duplicates"' in html
    assert 'id="liveCatPreview_2_Review_Sets"' in html
    assert 'id="liveCatPreview_1_Best_Picks"' in html
    assert "สกรีนช็อต/เอกสาร" in html
    assert "ซ่อนภาพซ้ำ" in html
