from __future__ import annotations

from pathlib import Path
from PIL import Image

import config
import web_app
from core.cache_manager import CacheManager


def _make_img(path: Path, rgb: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (64, 64), rgb)
    im.save(path, format="JPEG")


def test_memories_exclude_docs_and_find_golden_and_selfies(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    cm = CacheManager(str(db_path))

    warm_photo = tmp_path / "IMG_20250101_173000.jpg"
    _make_img(warm_photo, (220, 150, 80))

    cool_doc = tmp_path / "IMG_20250101_173500.jpg"
    _make_img(cool_doc, (245, 245, 245))

    screenshot_img = tmp_path / "screenshot_20250101_174000.jpg"
    _make_img(screenshot_img, (220, 150, 80))

    screenshot_folder_img = tmp_path / "Screenshots" / "IMG_20250101_174500.jpg"
    _make_img(screenshot_folder_img, (220, 150, 80))

    thai_screenshot_img = tmp_path / "ภาพหน้าจอ" / "IMG_20250101_175000.jpg"
    _make_img(thai_screenshot_img, (220, 150, 80))

    selfie_img = tmp_path / "IMG_portrait.jpg"
    _make_img(selfie_img, (180, 140, 130))

    mtime_selfie_img = tmp_path / "IMG_mtime_portrait.jpg"
    _make_img(mtime_selfie_img, (180, 140, 130))

    with cm._lock:
        # 1. Warm EXIF golden hour photo
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                border_flat_ratio, border_white_ratio, updated_at
            ) VALUES (?, ?, 1000, 1, '2025-01-01T17:30:00', 'exif', '', 0, 0, 'sharp', 250.0, 0.05, 0.0, 100)
            """,
            (str(tmp_path), str(warm_photo)),
        )
        # 2. White/gray document with EXIF time in golden hour -> must be excluded from Memories
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                border_flat_ratio, border_white_ratio, updated_at
            ) VALUES (?, ?, 1000, 1, '2025-01-01T17:35:00', 'exif', '', 0, 0, 'sharp', 250.0, 0.05, 0.0, 101)
            """,
            (str(tmp_path), str(cool_doc)),
        )
        # 3. Screenshot filename with warm colors -> must be excluded from Memories, kept in documents
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                border_flat_ratio, border_white_ratio, updated_at
            ) VALUES (?, ?, 1000, 1, '2025-01-01T17:40:00', 'mtime', '', 0, 0, 'sharp', 250.0, 0.40, 0.30, 102)
            """,
            (str(tmp_path), str(screenshot_img)),
        )
        # 4. Old portrait row (faces_detected=1, eyes_closed=0, exif)
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                border_flat_ratio, border_white_ratio, updated_at
            ) VALUES (?, ?, 1000, 1, '2025-01-01T12:00:00', 'exif', ?, 1, 0, 'sharp', 300.0, 0.05, 0.0, 1)
            """,
            (str(tmp_path), str(selfie_img), config.FOLDER_BEST_PICKS),
        )
        # 5. Screenshot inside Screenshots/ and ภาพหน้าจอ/ even with exif -> must be excluded from Memories
        for idx, p_scr in enumerate((screenshot_folder_img, thai_screenshot_img), start=103):
            cm._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                    category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                    border_flat_ratio, border_white_ratio, updated_at
                ) VALUES (?, ?, 1000, 1, '2025-01-01T17:45:00', 'exif', ?, 1, 0, 'sharp', 350.0, 0.05, 0.0, ?)
                """,
                (str(tmp_path), str(p_scr), config.FOLDER_BEST_PICKS, idx),
            )
        # 6. Non-EXIF (mtime) portrait -> lower priority than EXIF portrait
        cm._conn.execute(
            """
            INSERT INTO photo_cache (
                input_dir, file_path, file_size, mtime_ns, captured_at, timestamp_source,
                category, faces_detected, eyes_closed, blur_type, effective_sharpness,
                border_flat_ratio, border_white_ratio, updated_at
            ) VALUES (?, ?, 1000, 1, '2025-01-01T12:05:00', 'mtime', ?, 1, 0, 'sharp', 500.0, 0.05, 0.0, 105)
            """,
            (str(tmp_path), str(mtime_selfie_img), config.FOLDER_BEST_PICKS),
        )
        cm._conn.commit()

    st = web_app.MobileAppState()
    st.cache_manager = cm
    payload = st.get_collections_overview_payload()
    by_id = {m["id"]: m for m in payload["memories"]}

    golden_paths = [it["path"] for it in by_id["golden_hour"]["items"]]
    assert str(warm_photo) in golden_paths
    assert str(cool_doc) not in golden_paths
    assert str(screenshot_img) not in golden_paths
    assert str(screenshot_folder_img) not in golden_paths
    assert str(thai_screenshot_img) not in golden_paths

    selfie_paths = [it["path"] for it in by_id["selfies"]["items"]]
    assert str(selfie_img) in selfie_paths
    assert str(mtime_selfie_img) not in selfie_paths
    assert str(screenshot_folder_img) not in selfie_paths
    assert str(thai_screenshot_img) not in selfie_paths
    assert by_id["selfies"]["count"] >= 1

    best_paths = [it["path"] for it in by_id["best_picks"]["items"]]
    assert str(screenshot_folder_img) not in best_paths
    assert str(thai_screenshot_img) not in best_paths
    assert str(mtime_selfie_img) not in best_paths

    doc_paths = [it["path"] for it in payload["collections"]["documents"]["items"]]
    assert str(screenshot_img) in doc_paths


def test_tts_voice_resolution_and_single_unified_hook() -> None:
    assert web_app._resolve_tts_voice("th", "female") == ("th", "th-TH-PremwadeeNeural")
    assert web_app._resolve_tts_voice("th", "male") == ("th", "th-TH-NiwatNeural")
    assert web_app._resolve_tts_voice("en-US", "female") == ("en", "en-US-AriaNeural")
    assert web_app._resolve_tts_voice("en", "male") == ("en", "en-US-GuyNeural")

    html = web_app.MOBILE_HTML
    assert "v1895-edge-tts-hook" in html
    assert "v1892-tts-hook" not in html
    assert "__poaiUnifiedTTSFixed" not in html
