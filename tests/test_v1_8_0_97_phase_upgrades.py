"""Tests for PhotoOrganizerAI upgrades (Phase 1, Phase 2, Phase 3)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import bg_learner
import export_trip_manifest
from core.search_synonyms import detect_intent_sql, detect_intent_sql_with_params


def test_phase1_detect_intent_no_collision_blur_vs_sharp() -> None:
    # "ไม่ชัด" must match blur only, never best_sharp
    clauses = detect_intent_sql("ไม่ชัด")
    assert len(clauses) == 1
    assert "motion_blur" in clauses[0]
    assert "blur_type = 'sharp'" not in clauses[0]

    clauses_param, params = detect_intent_sql_with_params("รูปไม่ชัด")
    assert len(clauses_param) == 1
    assert "?" in clauses_param[0]
    assert "motion_blur" in params
    assert "sharp" not in params

    # "หน้าชัดหลังเบลอ" must still match sharp_bokeh
    bokeh_clauses, bokeh_params = detect_intent_sql_with_params("หน้าชัดหลังเบลอ")
    assert len(bokeh_clauses) == 1
    assert "bokeh" in bokeh_params

    # "ชัด" alone must match best_sharp
    sharp_clauses, sharp_params = detect_intent_sql_with_params("ชัด")
    assert sharp_clauses == ["blur_type = ?"]
    assert sharp_params == ["sharp"]


def test_phase1_export_trip_manifest_time_sort_and_params(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    p1 = tmp_path / "b_earlier.jpg"
    p2 = tmp_path / "a_later.jpg"
    p3 = tmp_path / "c_blur.jpg"
    for p in (p1, p2, p3):
        p.write_bytes(b"jpg")

    con = sqlite3.connect(tmp_path / "cache.db")
    con.execute(
        """
        CREATE TABLE photo_cache (
            file_path TEXT PRIMARY KEY,
            location_name TEXT,
            captured_at TEXT,
            quality_score REAL,
            blur_type TEXT,
            bokeh_score REAL,
            is_landscape_scene INTEGER
        )
        """
    )
    con.execute(
        "INSERT INTO photo_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(p1), "ฮ่องกง", "2026-01-01T10:00:00", 0.8, "sharp", 0.1, 0),
    )
    con.execute(
        "INSERT INTO photo_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(p2), "ฮ่องกง", "2026-01-02T10:00:00", 0.9, "sharp", 0.1, 0),
    )
    con.execute(
        "INSERT INTO photo_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(p3), "ฮ่องกง", "2026-01-03T10:00:00", 0.3, "motion_blur", 0.0, 0),
    )
    con.commit()
    con.close()

    out_time = tmp_path / "manifest_time.json"
    export_trip_manifest.export_manifest(
        location_query="ฮ่องกง",
        intent_query="",
        output_file=str(out_time),
        limit=10,
        sort_by="time",
    )
    data_time = json.loads(out_time.read_text(encoding="utf-8"))
    # p1 (b_earlier.jpg) has earlier captured_at than p2 (a_later.jpg)
    assert [x["file_path"] for x in data_time["photos"]] == [str(p1), str(p2), str(p3)]
    assert data_time["photos"][0]["captured_at"] == "2026-01-01T10:00:00"

    out_blur = tmp_path / "manifest_blur.json"
    export_trip_manifest.export_manifest(
        location_query="ฮ่องกง",
        intent_query="ไม่ชัด",
        output_file=str(out_blur),
        limit=10,
        sort_by="time",
    )
    data_blur = json.loads(out_blur.read_text(encoding="utf-8"))
    assert data_blur["total_exported"] == 1
    assert data_blur["photos"][0]["file_path"] == str(p3)


def test_phase1_bg_learner_atomic_write(tmp_path: Path, monkeypatch) -> None:
    unmatched = tmp_path / "unmatched_queries.json"
    unmatched.write_text(json.dumps(["ทดสอบ 📸"], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(bg_learner, "UNMATCHED_FILE", unmatched)
    monkeypatch.setattr(bg_learner, "online_translate_fallback", lambda q, timeout=6.0: None)

    bg_learner.main()
    loaded = json.loads(unmatched.read_text(encoding="utf-8"))
    assert loaded == ["ทดสอบ 📸"]
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_phase2_places_data_single_source_of_truth() -> None:
    import smart_search_helper
    from core.search_synonyms import LOCATION_SYNONYMS, expand_location_terms, load_places_data

    places = load_places_data()
    assert "location_synonyms" in places
    assert "base_aliases" in places
    assert "alias_groups" in places
    assert "gps_landmarks" in places
    assert "gps_landmarks_exact" in places

    assert LOCATION_SYNONYMS == places["location_synonyms"]
    assert smart_search_helper.BASE_ALIASES == places["base_aliases"]
    assert smart_search_helper.ALIAS_GROUPS == places["alias_groups"]

    # Existing search behavior preserved
    assert "tsim sha tsui" in expand_location_terms("จิมซาจุ่ย")
    assert "bangpoo" in smart_search_helper.get_alias_group("บางปู")

    root = Path(__file__).resolve().parent.parent
    for spec_name in ("PhotoOrganizerAI.spec", "PhotoOrganizerAI_32bit.spec"):
        spec_txt = (root / spec_name).read_text(encoding="utf-8")
        assert "places_data.json" in spec_txt, f"{spec_name} must bundle core/places_data.json"


def test_phase3_sync_audit_bundle_and_secret_redaction(tmp_path: Path) -> None:
    import sync_to_gdrive

    sample = (
        "api_key='supersecretvalue123'\n"
        "password=MySecretPass99\n"
        "token: AIzaSyDummyFakeGoogleKey1234567890\n"
        "gh=ghp_1234567890abcdefghij1234567890\n"
        "sk=sk-proj-1234567890abcdefghij1234567890\n"
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz1234\n"
    )
    redacted, hits = sync_to_gdrive.redact_secrets(sample)
    assert hits >= 6
    assert "supersecretvalue123" not in redacted
    assert "MySecretPass99" not in redacted
    assert "AIzaSyDummyFakeGoogleKey1234567890" not in redacted
    assert "ghp_1234567890" not in redacted
    assert "sk-proj-1234567890" not in redacted
    assert "abcdefghijklmnopqrstuvwxyz1234" not in redacted

    root = Path(__file__).resolve().parent.parent
    dest = tmp_path / "gdrive_out"
    res = sync_to_gdrive.sync_files(src_root=root, dest_dir=dest)
    assert res["ok"] is True
    audit_file = dest / "audit_bundle.txt"
    assert audit_file.is_file()
    assert audit_file.stat().st_size < 600 * 1024
    audit_txt = audit_file.read_text(encoding="utf-8")
    assert "PROJECT_STATUS.md" in audit_txt
    assert "Diff Details" in audit_txt


def test_phase3b_best_pick_excludes_blurry_and_closed_eyes(tmp_path: Path) -> None:
    from datetime import datetime
    from core.best_picker import pick_best_in_sets
    from core.models import PhotoRecord, PhotoSet

    p_blur = tmp_path / "blur.jpg"
    p_sharp = tmp_path / "sharp.jpg"
    p_blur.write_bytes(b"a")
    p_sharp.write_bytes(b"b")

    r_blur = PhotoRecord(
        path=p_blur,
        file_size=100,
        captured_at=datetime(2026, 12, 1, 10, 0, 0),
        quality_score=95.0,
        effective_sharpness=40.0,
        blur_type="motion_blur",
        is_blurry=True,
        is_blurry_or_closed_eyes=True,
    )
    r_sharp = PhotoRecord(
        path=p_sharp,
        file_size=100,
        captured_at=datetime(2026, 12, 1, 10, 0, 2),
        quality_score=80.0,
        effective_sharpness=200.0,
        blur_type="sharp",
        is_blurry=False,
        is_blurry_or_closed_eyes=False,
    )
    pset = PhotoSet(set_id=1, photos=[r_blur, r_sharp])
    best_picks, _review, _pairs = pick_best_in_sets(sets=[pset], duplicates=[], blurry_or_closed=[r_blur])
    assert len(best_picks) == 1
    assert best_picks[0].path == p_sharp


def test_phase3b_multilingual_search_cjk_european_and_quality_synonyms() -> None:
    import smart_search_helper
    from core.user_guide import _tokenize_query

    # CJK space compacting
    assert smart_search_helper.compact_thai_spaces("东 京 旅 行") == "东京旅行"
    assert smart_search_helper.compact_thai_spaces("東 京") == "東京"

    # European accented Latin tokenization
    toks = _tokenize_query("café résumé niño über straße")
    assert toks == ["café", "résumé", "niño", "über", "straße"]

    # 8-language quality synonyms
    for q in ("模糊", "ぼけ", "흐림", "borroso", "flou", "unscharf"):
        clauses = detect_intent_sql(q)
        assert clauses and "motion_blur" in clauses[0], f"Expected blur for {q}"

    for q in ("闭眼", "目つぶり", "눈 감음", "ojos cerrados", "yeux fermés", "geschlossene augen"):
        clauses = detect_intent_sql(q)
        assert clauses and "eyes_closed" in clauses[0], f"Expected closed_eye for {q}"

    assert "blur" in smart_search_helper.get_alias_group("ぼけ")


def test_phase3b_gallery_month_batch_culling_and_ui_features(tmp_path: Path) -> None:
    from datetime import datetime
    import config
    import web_app
    from core.models import PhotoRecord

    state = web_app.MobileAppState()
    p1 = tmp_path / "dec.jpg"
    p2 = tmp_path / "nov.jpg"
    p1.write_bytes(b"1")
    p2.write_bytes(b"2")

    r1 = PhotoRecord(path=p1, file_size=10, captured_at=datetime(2026, 12, 10, 9, 0, 0), blur_type="sharp")
    r2 = PhotoRecord(path=p2, file_size=10, captured_at=datetime(2026, 11, 5, 9, 0, 0), blur_type="sharp")
    cat = config.FOLDER_BEST_PICKS
    state.gallery_items[cat][web_app.normalize_path_key(p1)] = r1
    state.gallery_items[cat][web_app.normalize_path_key(p2)] = r2

    payload_all = state.get_gallery_payload(cat)
    assert payload_all["month_counts"] == {"2026-12": 1, "2026-11": 1}

    payload_dec = state.get_gallery_payload(cat, month_filter="2026-12")
    assert payload_dec["total"] == 1
    assert payload_dec["items"][0]["filename"] == "dec.jpg"
    assert payload_dec["month_progress"]["month"] == "2026-12"
    assert payload_dec["month_progress"]["remaining"] == 1

    # Verify UI hooks for Swipe Culling Mode, Synced Split-Zoom & Month Batch Culling
    src = (Path(__file__).resolve().parent.parent / "web_app.py").read_text(encoding="utf-8")
    assert "swipeCullModal" in src
    assert "splitZoomWrap" in src
    assert "applySplitTransform" in src
    assert "galMonthFilters" in src
    assert "tokenizeGuideQueryClient" in src
    assert "\\u00c0-\\u024f" in src



