"""Unit tests for PhotoOrganizerAI v1.8.0.88:
1. Face-BBox Blur vs Bokeh tuning, motion/soft blur separation, and metric tooltips
2. Smart Metadata Folder Organizer (Date/GPS/Face) & Interactive Finalize Preview/Execute
3. Interactive Local Folder Search Assistant (AI Secretary + multi-turn follow-up)
4. Version parity check for v1.8.0.88
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

import config
from core.blur_detector import (
    BlurAndEyeDetector,
    analyze_photography_blur,
    classify_blur_type,
    format_blur_metrics_tooltip,
)
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.secretary_search import SecretarySearchEngine, parse_secretary_query
from core.smart_organizer import (
    DEFAULT_FAMILY_GROUP_FOLDER,
    DEFAULT_SCENERY_FOLDER,
    DEFAULT_UNKNOWN_LOCATION,
    build_finalize_plan,
    cluster_face_labels,
    execute_finalize_plan,
    extract_photo_date,
    reverse_geocode_location,
)
from web_app import MobileAppState, _record_to_dict


def _make_textured_patch(h: int, w: int, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    patch = rng.integers(30, 230, size=(h, w, 3), dtype=np.uint8)
    cv2.rectangle(patch, (4, 4), (w - 5, h - 5), (255, 255, 255), 2)
    cv2.line(patch, (0, 0), (w - 1, h - 1), (10, 10, 10), 2)
    return patch


# ---------------------------------------------------------------------------
# 1. Blur vs Bokeh (Face BBox, Motion/Soft separation, Metric Tooltips, Cache)
# ---------------------------------------------------------------------------
def test_face_bbox_portrait_dof_and_back_focus() -> None:
    # Build 400x400 image with an OFF-CENTER face zone at top-left (20..120, 20..120)
    # Case A: Sharp off-center face + blurred natural-looking multi-tone background -> portrait_dof / bokeh
    bg = np.full((400, 400, 3), 80, dtype=np.uint8)
    for y in range(0, 400, 50):
        for x in range(0, 400, 50):
            color = (40 + (x * 3) % 180, 60 + (y * 5) % 160, 50 + ((x + y) * 2) % 170)
            cv2.circle(bg, (x + 25, y + 25), 22, color, -1)
    bg_blur = cv2.GaussianBlur(bg, (15, 15), 4.0)
    # Add natural camera sensor grain so blurred bg is photographic (not flat vector graphic)
    grain = np.random.default_rng(7).integers(-5, 6, size=bg_blur.shape, dtype=np.int16)
    img_front = np.clip(bg_blur.astype(np.int16) + grain, 0, 255).astype(np.uint8)
    img_front[20:120, 20:120] = _make_textured_patch(100, 100, seed=11)

    m_front = analyze_photography_blur(img_front, face_boxes=[(20, 20, 120, 120)])
    assert m_front["used_face_mask"] == 1.0
    assert m_front["center_lap"] > m_front["border_lap"] * 5.0
    assert m_front["max_patch_lap"] > 100.0
    btype_front, _ = classify_blur_type(
        global_lap=m_front["global_lap"],
        center_lap=m_front["center_lap"],
        border_lap=m_front["border_lap"],
        subject_lap=m_front["subject_lap"],
        motion_ratio=m_front["motion_ratio"],
        bokeh_score=m_front["bokeh_score"],
        threshold=100.0,
        border_flat_ratio=m_front["border_flat_ratio"],
        border_white_ratio=m_front["border_white_ratio"],
        border_std=m_front["border_std"],
        edge_sharpness=m_front["edge_sharpness"],
        has_bokeh_subject=True,
        night_bokeh_orbs=False,
        is_landscape_scene=False,
        max_patch_lap=m_front["max_patch_lap"],
        used_face_mask=True,
    )
    assert btype_front in ("portrait_dof", "bokeh")

    # Case B: Blurry off-center face + crisp textured background -> back_focus
    img_back = _make_textured_patch(400, 400, seed=99)
    img_back[20:120, 20:120] = cv2.GaussianBlur(img_back[20:120, 20:120], (31, 31), 10.0)
    m_back = analyze_photography_blur(img_back, face_boxes=[(20, 20, 120, 120)])
    assert m_back["used_face_mask"] == 1.0
    assert m_back["border_lap"] > m_back["center_lap"] * 4.0
    btype_back, _ = classify_blur_type(
        global_lap=m_back["global_lap"],
        center_lap=m_back["center_lap"],
        border_lap=m_back["border_lap"],
        subject_lap=m_back["subject_lap"],
        motion_ratio=m_back["motion_ratio"],
        bokeh_score=m_back["bokeh_score"],
        threshold=100.0,
        border_flat_ratio=m_back["border_flat_ratio"],
        border_white_ratio=m_back["border_white_ratio"],
        border_std=m_back["border_std"],
        edge_sharpness=m_back["edge_sharpness"],
        has_bokeh_subject=True,
        night_bokeh_orbs=False,
        is_landscape_scene=False,
        max_patch_lap=m_back["max_patch_lap"],
        used_face_mask=True,
    )
    assert btype_back == "back_focus"


def test_motion_blur_and_soft_blur_separated_from_bokeh() -> None:
    # High directional motion_ratio with weak max_patch_lap and edge_sharpness must be motion_blur, NOT bokeh
    btype_motion, _ = classify_blur_type(
        global_lap=45.0,
        center_lap=95.0,
        border_lap=15.0,
        subject_lap=95.0,
        motion_ratio=1.85,
        bokeh_score=0.05,
        threshold=100.0,
        border_std=28.0,
        edge_sharpness=80.0,
        has_bokeh_subject=True,
        night_bokeh_orbs=False,
        max_patch_lap=105.0,
    )
    assert btype_motion == "motion_blur"

    # Low max_patch_lap & low edge_sharpness everywhere -> soft_blur, NOT bokeh/portrait_dof
    btype_soft, _ = classify_blur_type(
        global_lap=35.0,
        center_lap=75.0,
        border_lap=14.0,
        subject_lap=75.0,
        motion_ratio=1.08,
        bokeh_score=0.04,
        threshold=100.0,
        border_std=25.0,
        edge_sharpness=70.0,
        has_bokeh_subject=True,
        night_bokeh_orbs=False,
        max_patch_lap=85.0,
    )
    assert btype_soft == "soft_blur"


def test_blur_metrics_tooltip_and_cache_roundtrip(tmp_path: Path) -> None:
    img_path = tmp_path / "sample.jpg"
    Image.fromarray(_make_textured_patch(160, 160)).save(img_path)
    st = img_path.stat()
    rec = PhotoRecord(
        path=img_path,
        captured_at=datetime(2025, 6, 15, 10, 30),
        file_size=st.st_size,
        mtime_ns=st.st_mtime_ns,
        laplacian_var=180.0,
        center_sharpness=240.5,
        border_sharpness=32.1,
        max_patch_lap=265.0,
        motion_ratio=1.12,
        edge_sharpness=310.4,
        subject_zone_source="face_bbox",
        blur_type="portrait_dof",
        blur_type_label="🎯 หน้าชัดหลังเบลอ",
        effective_sharpness=240.5,
    )
    tip = format_blur_metrics_tooltip(rec)
    for token in ("portrait_dof", "center_lap=240.5", "border_lap=32.1", "max_patch_lap=265.0", "motion_ratio=1.12", "edge_sharpness=310.4"):
        assert token in tip

    d = _record_to_dict(rec)
    assert d["max_patch_lap"] == 265.0
    assert d["motion_ratio"] == 1.12
    assert d["edge_sharpness"] == 310.4
    assert "max_patch_lap=265.0" in d["blur_metrics_tooltip"]

    cm = CacheManager(tmp_path / "cache.db")
    try:
        cm.save_blur_result(tmp_path, rec)
        row = cm.get_cached_photo_row(tmp_path, img_path, st.st_size, st.st_mtime_ns)
        assert row is not None
        assert float(row["max_patch_lap"]) == 265.0
        assert row["subject_zone_source"] == "face_bbox"
        assert row["blur_type"] == "portrait_dof"

        rec2 = PhotoRecord(path=img_path, captured_at=rec.captured_at, file_size=st.st_size, mtime_ns=st.st_mtime_ns)
        det = BlurAndEyeDetector(blur_threshold=100.0)
        det._hydrate_from_cache(rec2, row)
        assert rec2.max_patch_lap == 265.0
        assert rec2.subject_zone_source == "face_bbox"
    finally:
        cm.close()


# ---------------------------------------------------------------------------
# 2. Smart Metadata Organizer & Interactive Finalize
# ---------------------------------------------------------------------------
def test_geocode_cache_and_face_clustering_modes(tmp_path: Path) -> None:
    cm = CacheManager(tmp_path / "geo.db")
    calls = {"n": 0}

    def fake_fetch(_url: str) -> dict:
        calls["n"] += 1
        return {"address": {"province": "นครราชสีมา", "national_park": "เขาใหญ่"}}

    try:
        # Missing GPS -> ไม่ระบุสถานที่
        assert reverse_geocode_location(None, None, cache_manager=cm, allow_network=False) == DEFAULT_UNKNOWN_LOCATION
        # First call hits fetcher and caches
        loc1 = reverse_geocode_location(14.439, 101.372, cache_manager=cm, http_fetcher=fake_fetch)
        assert "นครราชสีมา" in loc1 and "เขาใหญ่" in loc1
        assert calls["n"] == 1
        # Second call uses SQLite geocode_cache (zero network hits!)
        loc2 = reverse_geocode_location(14.439, 101.372, cache_manager=cm, allow_network=False)
        assert loc2 == loc1
        assert calls["n"] == 1
    finally:
        cm.close()

    # Face clustering: scenery, single person, multi-person (family_group vs copy_per_person)
    p_scenery = tmp_path / "scenery.jpg"
    p_solo = tmp_path / "solo.jpg"
    p_group = tmp_path / "group.jpg"
    for p in (p_scenery, p_solo, p_group):
        Image.new("RGB", (40, 40), (120, 120, 120)).save(p)

    v1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    v2 = np.array([0.0, 1.0, 0.0], dtype=np.float32)

    def fake_extractor(path: Path) -> list[np.ndarray]:
        if path.name == "scenery.jpg":
            return []
        if path.name == "solo.jpg":
            return [v1]
        return [v1, v2]

    items = [{"path": p_scenery}, {"path": p_solo}, {"path": p_group}]
    _k = lambda p: os.path.normcase(os.path.abspath(str(p)))
    fam = cluster_face_labels(items, multi_face_mode="family_group", descriptor_extractor=fake_extractor)
    assert fam[_k(p_scenery)] == [DEFAULT_SCENERY_FOLDER]
    assert fam[_k(p_solo)] == ["Person_01"]
    assert fam[_k(p_group)] == [DEFAULT_FAMILY_GROUP_FOLDER]

    per_p = cluster_face_labels(items, multi_face_mode="copy_per_person", descriptor_extractor=fake_extractor)
    assert per_p[_k(p_group)] == ["Person_01", "Person_02"]


def test_finalize_split_new_folder_preview_and_execute(tmp_path: Path) -> None:
    in_dir = tmp_path / "Input"
    out_dir = in_dir / config.OUTPUT_SUBDIR_NAME
    best_dir = out_dir / config.FOLDER_BEST_PICKS
    blur_dir = out_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES
    best_dir.mkdir(parents=True)
    blur_dir.mkdir(parents=True)

    f_best = best_dir / "trip_01.jpg"
    f_blur = blur_dir / "blur_01.jpg"
    Image.new("RGB", (64, 64), (200, 100, 50)).save(f_best)
    Image.new("RGB", (64, 64), (50, 50, 50)).save(f_blur)

    date_str, _src = extract_photo_date(f_best)
    assert len(date_str) == 10

    new_export = tmp_path / "MySortedTrip"
    plan = build_finalize_plan(
        output_roots=[out_dir],
        dest_to_orig={},
        fallback_input=in_dir,
        strategy="split_new_folder",
        split_categories=[config.FOLDER_BEST_PICKS],
        target_new_folder=new_export,
        use_date=True,
        use_location=True,
        use_person=True,
        multi_face_mode="copy_per_person",
        file_action="move",
        return_unselected=True,
        record_lookup={
            str(f_best.resolve()).lower(): {
                "location_name": "เขาใหญ่",
                "person_labels": ["แม่", "พ่อ"],
            }
        },
        allow_geocode_network=False,
    )
    assert plan["ok"] is True
    assert plan["strategy"] == "split_new_folder"
    assert plan["split_count"] == 2  # copied to แม่ + moved to พ่อ
    assert plan["return_count"] == 1  # unselected blur_01.jpg returns to in_dir

    exec_res = execute_finalize_plan(plan)
    assert exec_res["ok"] is True
    assert (new_export / date_str / "เขาใหญ่" / "แม่" / "trip_01.jpg").is_file()
    assert (new_export / date_str / "เขาใหญ่" / "พ่อ" / "trip_01.jpg").is_file()
    assert (in_dir / "blur_01.jpg").is_file()


def test_web_app_finalize_split_api(tmp_path: Path) -> None:
    in_dir = tmp_path / "WebIn"
    out_dir = in_dir / config.OUTPUT_SUBDIR_NAME
    best_dir = out_dir / config.FOLDER_BEST_PICKS
    best_dir.mkdir(parents=True)
    f1 = best_dir / "photo_a.jpg"
    Image.new("RGB", (50, 50), (10, 120, 200)).save(f1)

    state = MobileAppState(cache_db_path=tmp_path / "web_cache.db", trash_dir=tmp_path / "trash")
    try:
        target = tmp_path / "WebExport"
        prev = state.preview_finalize_output(
            input_dir=str(in_dir),
            output_dir=str(out_dir),
            strategy="split_new_folder",
            split_categories=[config.FOLDER_BEST_PICKS],
            target_new_folder=str(target),
            use_date=True,
            use_location=False,
            use_person=False,
        )
        assert prev["ok"] is True
        assert prev["strategy"] == "split_new_folder"
        assert prev["split_count"] == 1
        assert len(prev["target_folders_summary"]) == 1

        res = state.finalize_output_to_source(
            input_dir=str(in_dir),
            output_dir=str(out_dir),
            strategy="split_new_folder",
            split_categories=[config.FOLDER_BEST_PICKS],
            target_new_folder=str(target),
            use_date=True,
        )
        assert res["ok"] is True
        assert res["moved_back"] == 1
        assert any(target.rglob("photo_a.jpg"))
    finally:
        state.cache_manager.close()


# ---------------------------------------------------------------------------
# 3. Interactive Local Folder Search Assistant (AI Secretary)
# ---------------------------------------------------------------------------
def test_secretary_query_parser_examples() -> None:
    ref_now = datetime(2026, 6, 1)

    p1 = parse_secretary_query("หารูปที่ไปเที่ยวเขาใหญ่เมื่อปีที่แล้ว", now=ref_now)
    assert p1["location_filter"] == "เขาใหญ่"
    assert p1["date_from"] == "2025-01-01"
    assert p1["date_to"] == "2025-12-31"

    p2 = parse_secretary_query("หารูปที่มีหน้าแม่ในโฟลเดอร์ Downloads", now=ref_now)
    assert p2["person_filter"] == "แม่"
    assert p2["folder_filter"] == "Downloads"

    p3 = parse_secretary_query("แสดงโฟลเดอร์ที่มีรูปเบลอเยอะที่สุด", now=ref_now)
    assert p3["intent"] == "folder_blur_ranking"

    p4 = parse_secretary_query("หารูปโบเก้ที่ยังไม่เคยย้าย", now=ref_now)
    assert "bokeh" in p4["blur_types"]
    assert p4["unmoved_only"] is True

    p5 = parse_secretary_query("คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ Best_Trip", now=ref_now)
    assert p5["use_previous_results"] is True
    assert p5["sharp_only"] is True
    assert p5["create_folder_name"] == "Best_Trip"


def test_secretary_search_engine_and_multiturn_export(tmp_path: Path) -> None:
    trip_dir = tmp_path / "KhaoYai_2025"
    dl_dir = tmp_path / "Downloads"
    trip_dir.mkdir()
    dl_dir.mkdir()

    p_sharp = trip_dir / "ky_sharp.jpg"
    p_blur = trip_dir / "ky_blur.jpg"
    p_mom = dl_dir / "mom_bokeh.jpg"
    for p in (p_sharp, p_blur, p_mom):
        Image.new("RGB", (60, 60), (90, 140, 200)).save(p)

    cm = CacheManager(tmp_path / "sec.db")
    try:
        for folder, path, dt, btype, cat, loc, persons in (
            (trip_dir, p_sharp, datetime(2025, 11, 5), "sharp", config.FOLDER_BEST_PICKS, "นครราชสีมา_เขาใหญ่", ["พ่อ"]),
            (trip_dir, p_blur, datetime(2025, 11, 5), "motion_blur", config.FOLDER_BLURRY_OR_CLOSED_EYES, "นครราชสีมา_เขาใหญ่", ["พ่อ"]),
            (dl_dir, p_mom, datetime(2026, 2, 10), "bokeh", config.FOLDER_BEST_PICKS, "กรุงเทพมหานคร", ["แม่"]),
        ):
            st = path.stat()
            rec = PhotoRecord(
                path=path,
                captured_at=dt,
                file_size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                laplacian_var=250.0 if btype != "motion_blur" else 20.0,
                effective_sharpness=250.0 if btype != "motion_blur" else 20.0,
                blur_type=btype,
                category=cat,
            )
            cm.save_blur_result(folder, rec)
            cm.save_photo_metadata_tags(folder, path, location_name=loc, person_labels=persons)

        engine = SecretarySearchEngine(cm)
        ref_now = datetime(2026, 6, 1)

        # Query 1: Khao Yai last year -> returns both sharp & blur photos
        r1 = engine.search("หารูปที่ไปเที่ยวเขาใหญ่เมื่อปีที่แล้ว", session_key="s1", active_input_dir=str(trip_dir), now=ref_now)
        assert r1["ok"] is True
        assert r1["total"] == 2

        # Multi-turn follow-up: filter sharp only & prepare Best_Trip folder
        r2 = engine.search("คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ Best_Trip", session_key="s1", active_input_dir=str(trip_dir), now=ref_now)
        assert r2["ok"] is True
        assert r2["total"] == 1
        assert r2["items"][0]["filename"] == "ky_sharp.jpg"
        assert r2["quick_actions"][0]["id"] == "create_and_copy"

        # Execute the quick action -> Best_Trip folder created with ky_sharp.jpg only
        act = engine.execute_action(
            action="create_and_copy",
            paths=r2["quick_actions"][0]["paths"],
            target_folder=r2["quick_actions"][0]["target_folder"],
            action_mode="copy",
            session_key="s1",
        )
        assert act["ok"] is True
        assert act["processed"] == 1
        assert (trip_dir / "Best_Trip" / "ky_sharp.jpg").is_file()
        assert not (trip_dir / "Best_Trip" / "ky_blur.jpg").exists()

        # Query 2: Mom in Downloads
        r3 = engine.search("หารูปที่มีหน้าแม่ในโฟลเดอร์ Downloads", session_key="s2", now=ref_now)
        assert r3["total"] == 1
        assert r3["items"][0]["filename"] == "mom_bokeh.jpg"

        # Query 3: Bokeh unmoved
        r4 = engine.search("หารูปโบเก้ที่ยังไม่เคยย้าย", session_key="s3", now=ref_now)
        assert r4["total"] == 1
        assert r4["items"][0]["blur_type"] == "bokeh"

        # Query 4: Folder with most blurry photos
        r5 = engine.search("แสดงโฟลเดอร์ที่มีรูปเบลอเยอะที่สุด", session_key="s4", now=ref_now)
        assert r5["result_type"] == "folders"
        assert r5["folders"][0]["blurry_count"] == 1
        assert "khaoyai_2025" in r5["folders"][0]["input_dir"].lower()
    finally:
        cm.close()


# ---------------------------------------------------------------------------
# 4. Version Parity Check (v1.8.0.88)
# ---------------------------------------------------------------------------
def test_v1_8_0_88_version_parity() -> None:
    root = Path(__file__).resolve().parent.parent
    assert config.APP_VERSION_CODE >= 88
    name = config.APP_VERSION_NAME
    code = config.APP_VERSION_CODE
    parts = name.split(".")

    manifest = (root / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:versionCode="{code}"' in manifest
    assert f'android:versionName="{name}"' in manifest

    ver_info = (root / "version_info.txt").read_text(encoding="utf-8")
    assert name in ver_info
    assert "(" + ", ".join(str(int(p)) for p in parts) + ")" in ver_info

    upd = json.loads((root / "update.json").read_text(encoding="utf-8"))
    assert upd["versionCode"] == code
    assert upd["versionName"] == name

    status_md = (root / "PROJECT_STATUS.md").read_text(encoding="utf-8")
    assert "v1.8.0.88" in status_md
