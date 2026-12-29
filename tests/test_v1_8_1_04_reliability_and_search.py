"""Behavioral tests for PhotoOrganizerAI v1.8.1.04:
1. Scan reliability, resume floor (no 42% regression), per-file timeout/guard, UI preparing fallback.
2. Search accuracy (short words, proper nouns, POI, GPS radius, shared DB connection reuse).
3. Voice search candidate_queries, #micLangSelect, heard_transcript, and explicit language-change notice.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.pipeline import PhotoPipeline, TaskSelection
from core.scanner import _extract_capture_info_guarded
from core.secretary_search import SecretaryActionRouter, SecretarySearchEngine, _query_photo_cache_keywords


ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_scanner_per_file_guard_handles_exception(tmp_path: Path) -> None:
    bad_file = tmp_path / "corrupt_108mp.jpg"
    bad_file.write_bytes(b"not-an-image")
    with patch("core.scanner.extract_capture_info", side_effect=RuntimeError("corrupt exif")):
        dt, src, w, h = _extract_capture_info_guarded(bad_file, timeout_s=1.0)
    assert isinstance(dt, datetime)
    assert src == "fallback"
    assert w == 0 and h == 0


def test_pipeline_resume_floor_does_not_regress_below_checkpoint(tmp_path: Path) -> None:
    in_dir = tmp_path / "photos"
    out_dir = tmp_path / "organized"
    in_dir.mkdir()
    for i in range(4):
        (in_dir / f"IMG_20250101_000{i}.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 64)

    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path=db_path)
    try:
        cm.update_checkpoint(
            input_dir=in_dir,
            output_dir=out_dir,
            blur_threshold=100.0,
            mode="inplace",
            status="paused",
            last_stage="phash_duplicates",
            total_files=4,
            processed_files=2,
        )
        pipe = PhotoPipeline(cache_manager=cm)
        seen_fracs: list[float] = []
        res = pipe.run(
            input_dir=in_dir,
            output_dir=out_dir,
            tasks=TaskSelection(run_blur=True, run_duplicates=True, run_grouping=True),
            progress_callback=lambda f, _m: seen_fracs.append(f),
        )
        assert not res.cancelled
        assert seen_fracs, "Expected progress callbacks"
        # Resume floor for phash_duplicates (2/4) must prevent dropping back to 0.0
        assert seen_fracs[0] >= 0.35
        assert all(f >= seen_fracs[0] for f in seen_fracs)
    finally:
        cm.close()


def test_android_java_and_ui_reliability_guards() -> None:
    java = _read("android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java")
    assert "PER_FILE_TIMEOUT_MS" in java
    assert "runWithFileTimeout(" in java
    assert '"duplicates", total, dupMatchIdx' in java
    assert "db.queryCachedPhotosForDir(currentInputDir)" in java

    web_py = _read("web_app.py")
    assert "_galPreparingSince" in web_py
    assert "elapsedPrep >= 6000" in web_py
    assert "_initMicLangSelectNotice" in web_py

    idx_html = _read("android-app/assets/index.html")
    assert "_galPreparingSince" in idx_html
    assert "elapsedPrep >= 6000" in idx_html


def test_search_short_words_proper_nouns_poi_gps_and_shared_conn(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path=db_path)
    try:
        in_dir = tmp_path / "Album"
        in_dir.mkdir()
        recs = [
            PhotoRecord(
                path=in_dir / "IMG_วัดพระแก้ว_4K_01.jpg",
                captured_at=datetime(2025, 3, 15, 10, 0, 0),
                timestamp_source="exif",
                width=3840,
                height=2160,
                file_size=4096,
                mtime_ns=1000,
                blur_type="sharp",
                effective_sharpness=220.0,
                category=config.FOLDER_BEST_PICKS,
                gps_lat=13.7515,
                gps_lon=100.4926,
                location_name="วัดพระแก้ว กรุงเทพมหานคร",
                person_labels="สมชาย",
            ),
            PhotoRecord(
                path=in_dir / "DSC_CentralWorld_CR3_02.jpg",
                captured_at=datetime(2025, 5, 20, 14, 0, 0),
                timestamp_source="exif",
                width=4000,
                height=3000,
                file_size=5096,
                mtime_ns=2000,
                blur_type="bokeh",
                effective_sharpness=250.0,
                category=config.FOLDER_BEST_PICKS,
                gps_lat=13.7466,
                gps_lon=100.5393,
                location_name="CentralWorld Bangkok",
                person_labels="Alice",
            ),
        ]
        for r in recs:
            cm.upsert_scan_metadata(in_dir, r)
            cm.save_blur_result(in_dir, r)
            cm.save_photo_metadata_tags(
                in_dir,
                r.path,
                gps_lat=r.gps_lat,
                gps_lon=r.gps_lon,
                location_name=r.location_name,
                person_labels=r.person_labels,
            )

        engine = SecretarySearchEngine(cm)
        router = SecretaryActionRouter(engine)

        # Short Thai word + technical short token
        r_wat = engine.search("วัด", allow_siglip=False, allow_fs_fallback=False)
        assert r_wat["total"] >= 1
        r_4k = engine.search("4K", allow_siglip=False, allow_fs_fallback=False)
        assert r_4k["total"] >= 1
        r_cr3 = engine.search("CR3", allow_siglip=False, allow_fs_fallback=False)
        assert r_cr3["total"] >= 1

        # Proper noun
        r_person = engine.search("สมชาย", allow_siglip=False, allow_fs_fallback=False)
        assert r_person["total"] >= 1

        # POI + GPS radius (Thai alias -> CentralWorld GPS)
        r_poi = engine.search("เซ็นทรัลเวิลด์", allow_siglip=False, allow_fs_fallback=False)
        assert r_poi["total"] >= 1
        assert any("centralworld" in (it.get("path") or "").lower() for it in r_poi["items"])

        # Voice route with #micLangSelect + heard_transcript + candidate_queries
        r_voice = router.route(
            command="เซ็นทรัล เวิล",
            source="voice",
            mic_lang="th-TH",
            heard_transcript="เซ็นทรัล เวิล",
            allow_siglip=False,
            allow_fs_fallback=False,
        )
        assert r_voice["ok"] is True
        assert r_voice["source"] == "voice"
        assert r_voice["mic_lang"] == "th-TH"
        assert r_voice["heard_transcript"] == "เซ็นทรัล เวิล"
        assert isinstance(r_voice.get("candidate_queries"), list) and len(r_voice["candidate_queries"]) >= 1
        assert r_voice["total"] >= 1

        # Shared connection reuse: _query_photo_cache_keywords must NOT call sqlite3.connect when cm._conn exists
        with patch("sqlite3.connect", side_effect=AssertionError("Must reuse CacheManager._conn")):
            kw_rows = _query_photo_cache_keywords(cm, "CentralWorld", allow_siglip=False)
            assert len(kw_rows) >= 1
    finally:
        cm.close()
