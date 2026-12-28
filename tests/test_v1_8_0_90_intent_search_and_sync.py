"""Tests for PhotoOrganizerAI v1.8.0.90:
- Clean secretary_search.py logs (no [DEBUG INTENT] prints)
- Intent-based SQL filtering priority above terms = [] and guarded `if _hrows:`
- core/search_synonyms.py intent SQL clauses
- blur_detector smooth exclusion mask & set_grouper blurry candidate filter
- sync_to_gdrive.py exports all updated .py files as .txt (< 600 KB each)
- Version parity for v1.8.0.90 (versionCode 90)
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np

import config
import sync_to_gdrive
from core.blur_detector import _compute_smooth_exclusion_mask
from core.search_synonyms import detect_intent_sql, expand_location_terms
from core.set_grouper import filter_best_pick_candidates

ROOT = Path(__file__).resolve().parent.parent


def test_secretary_search_has_no_debug_intent_prints_and_guards_hybrid_rows() -> None:
    src = (ROOT / "core" / "secretary_search.py").read_text(encoding="utf-8")
    assert "[DEBUG INTENT]" not in src
    idx_intent = src.index("intent_clauses = detect_intent_sql(q)")
    idx_terms = src.index("terms = []", idx_intent - 500)
    assert idx_intent < idx_terms, "detect_intent_sql block must run before terms = []"
    assert "if _hrows:" in src
    assert "if _hrows is not None:" not in src


def test_search_synonyms_intent_and_location_expansion() -> None:
    for q in ("หน้าชัด", "หน้าชัดหลังเบลอ", "หลังเบลอ"):
        clauses = detect_intent_sql(q)
        assert isinstance(clauses, list) and len(clauses) >= 1, f"Missing intent SQL for {q}"
    expanded = expand_location_terms("พัทยา")
    assert any("pattaya" in t.lower() or "พัทยา" in t for t in expanded)


def test_blur_and_best_pick_v1_8_0_90_helpers() -> None:
    # Smooth uniform sky/water image -> returns None (too few textured pixels)
    smooth = np.full((64, 64), 180, dtype=np.uint8)
    assert _compute_smooth_exclusion_mask(smooth) is None
    # High-contrast textured image (4px stripes) -> returns boolean mask
    textured = np.zeros((64, 64), dtype=np.uint8)
    for r in range(0, 64, 8):
        textured[r : r + 4, :] = 255
    mask = _compute_smooth_exclusion_mask(textured)
    assert mask is not None and bool(mask.any())

    candidates = [
        {"name": "a.jpg", "status": "sharp", "is_blurry": False},
        {"name": "b.jpg", "status": "motion_blur", "is_blurry": True},
        {"name": "c.jpg", "status": "closed_eye", "is_blurry": False},
        {"name": "d.jpg", "status": "bokeh", "is_blurry": False},
    ]
    kept = filter_best_pick_candidates(candidates)
    assert [c["name"] for c in kept] == ["a.jpg", "d.jpg"]


def test_sync_to_gdrive_all_txt_files_under_600kb() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "PhotoOrganizerAI_Code"
        res = sync_to_gdrive.sync_files(src_root=ROOT, dest_dir=dest)
        assert res["ok"] is True
        assert res["synced_count"] >= 18
        names = {p.name for p in dest.iterdir() if p.is_file()}
        assert "search_synonyms.txt" in names
        assert "smart_search_helper.txt" in names
        assert "bg_learner.txt" in names
        assert "export_trip_manifest.txt" in names
        assert {"web_app_part1.txt", "web_app_part2.txt", "web_app_part3.txt"}.issubset(names)
        for p in dest.iterdir():
            assert p.stat().st_size < 600 * 1024, f"{p.name} is {p.stat().st_size} bytes (>= 600 KB)"


def test_version_parity_1_8_0_90() -> None:
    assert config.APP_VERSION_CODE >= 90
    name = config.APP_VERSION_NAME
    code = config.APP_VERSION_CODE
    parts = name.split(".")
    manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:versionCode="{code}"' in manifest
    assert f'android:versionName="{name}"' in manifest
    vi = (ROOT / "version_info.txt").read_text(encoding="utf-8")
    assert "(" + ", ".join(str(int(p)) for p in parts) + ")" in vi and name in vi
    upd = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
    assert upd["versionCode"] == code and upd["versionName"] == name
    assert "v1.8.0.90" in (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
    assert f"v{name}" in (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
