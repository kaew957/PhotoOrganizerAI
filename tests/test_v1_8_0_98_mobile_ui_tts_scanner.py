from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import web_app
from core.cache_manager import CacheManager
from core.scanner import (
    is_excluded_screenshot_file,
    is_excluded_video_file,
    is_supported_image_file,
    scan_photos,
)
from core.secretary_search import SecretarySearchEngine

ROOT = Path(__file__).resolve().parent.parent


def test_tts_cache_key_separated_by_lang_and_gender(tmp_path: Path):
    seen_voices: list[str] = []

    class _FakeComm:
        def __init__(self, text: str, voice: str) -> None:
            seen_voices.append(voice)
            self.voice = voice

        async def stream(self):
            yield {"type": "audio", "data": f"MP3-{self.voice}".encode("utf-8")}

    with (
        patch("web_app._tts_cache_dir", return_value=tmp_path),
        patch("edge_tts.Communicate", _FakeComm),
    ):
        web_app._TTS_CACHE.clear()
        b_fem = web_app._generate_edge_tts_mp3("สวัสดี", gender="female", lang="th")
        b_male = web_app._generate_edge_tts_mp3("สวัสดี", gender="male", lang="th")
        b_en_male = web_app._generate_edge_tts_mp3("สวัสดี", gender="male", lang="en")

    assert b_fem == b"MP3-th-TH-PremwadeeNeural"
    assert b_male == b"MP3-th-TH-NiwatNeural"
    assert b_en_male == b"MP3-en-US-GuyNeural"
    assert seen_voices == [
        "th-TH-PremwadeeNeural",
        "th-TH-NiwatNeural",
        "en-US-GuyNeural",
    ]


def test_android_main_activity_respects_male_tts_and_light_bg():
    java_src = (
        ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java"
    ).read_text(encoding="utf-8")
    assert "hasMaleVoice" in java_src
    assert "isMaleVoiceName" in java_src
    assert "Never fall back to a female system voice when Male was explicitly requested" in java_src
    assert 'Color.parseColor("#F8FAFC")' in java_src


def test_mobile_html_ui_v18098_requirements():
    html = web_app.MOBILE_HTML

    # 1. No female fallback in Web Speech when male is requested
    assert "refusing female system fallback" in html

    # 2. Unified secretary settings inside #secPersonalizeModal (gender, on/off, avatar, name, lip-sync)
    sec_modal_start = html.index('id="secPersonalizeModal"')
    sec_modal_end = html.index('id="trashConfirmModal"')
    sec_modal = html[sec_modal_start:sec_modal_end]
    assert "setSecGenderFromModal('female')" in sec_modal
    assert "setSecGenderFromModal('male')" in sec_modal
    assert "setSecVoiceOnOff(true)" in sec_modal
    assert "setSecVoiceOnOff(false)" in sec_modal
    assert 'id="secAvatarFileInput"' in sec_modal
    assert 'id="secModalNameInput"' in sec_modal
    assert "testSecretaryLipSync()" in sec_modal

    # 3. Secretary pill inside top-search-bar; language selector moved next to fontZoomGroup in topbar-row2
    search_bar_start = html.index('class="top-search-bar"')
    search_bar_end = html.index('<div class="topbar-row1">')
    search_bar = html[search_bar_start:search_bar_end]
    assert 'id="btnTopOpenSecChat"' in search_bar
    assert 'id="langSelect"' not in search_bar
    row2_start = html.index('class="topbar-row2"')
    row2_end = html.index('id="topSettingsDropdown"')
    row2 = html[row2_start:row2_end]
    assert 'id="fontZoomGroup"' in row2
    assert 'id="langSelect"' in row2

    # 4. Settings dropdown holds Install, Guide, Feedback, Simple 1-2-3, 1-2-3 steps; bottom guide-card removed
    dd_start = html.index('id="topSettingsDropdown"')
    dd_end = html.index('id="quickNavBackdrop"')
    dd = html[dd_start:dd_end]
    for elem_id in ("btnTopInstall", "btnTopGuide", "btnTopFeedback", "btnUiModeToggle", "simple123Banner", "s123Step1", "s123Step2", "s123Step3"):
        assert elem_id in dd
    assert '<div class="guide-card">' not in html

    # 5. Light theme forced from frame 1
    assert '<meta name="theme-color" id="metaThemeColor" content="#F8FAFC">' in html
    assert '<body class="theme-light">' in html
    assert "localStorage.getItem('photoai_theme') || 'light'" in html

    # 6. Subfolder dropdown in folder picker
    assert 'id="subfolderSelect"' in html
    assert "onSubfolderSelectChange" in html

    # 7. Memories below scan-grid inside #view-scan, and loadCollectionsView() called in init()
    scan_idx = html.index('id="view-scan"')
    scan_grid_idx = html.index('class="scan-grid"', scan_idx)
    mem_idx = html.index('id="memoriesCarouselSection"')
    gal_idx = html.index('id="view-gallery"')
    assert scan_idx < scan_grid_idx < mem_idx < gal_idx
    assert "loadCollectionsView();" in html

    # 8. Per-category live sorted previews & prominent storage saved
    assert 'id="liveCatPreview_4_Blurry_or_ClosedEyes"' in html
    assert 'id="liveCatPreview_1_Best_Picks"' in html
    assert "renderLiveSortedPhotos" in html
    assert "clamp(1.7rem, 4.8vw, 2.25rem)" in html

    # 9. Screenshot & video exclusion notices
    assert html.count("ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ") >= 3


def test_scanner_excludes_screenshots_and_videos(tmp_path: Path):
    cam_dir = tmp_path / "DCIM" / "Camera"
    ss_dir = tmp_path / "DCIM" / "Screenshots"
    cam_dir.mkdir(parents=True)
    ss_dir.mkdir(parents=True)

    real_photo = cam_dir / "IMG_20261228_001.jpg"
    ss_in_cam = cam_dir / "Screenshot_20261228.png"
    ss_in_dir = ss_dir / "IMG_002.png"
    vid_in_cam = cam_dir / "VID_20261228.mp4"

    for f in (real_photo, ss_in_cam, ss_in_dir, vid_in_cam):
        f.write_bytes(b"dummy")

    assert is_excluded_screenshot_file(ss_in_cam) is True
    assert is_excluded_screenshot_file(ss_in_dir) is True
    assert is_excluded_screenshot_file(real_photo) is False
    assert is_excluded_video_file(vid_in_cam) is True

    assert is_supported_image_file(real_photo) is True
    assert is_supported_image_file(ss_in_cam) is False
    assert is_supported_image_file(ss_in_dir) is False
    assert is_supported_image_file(vid_in_cam) is False

    records = scan_photos(tmp_path)
    scanned_names = {r.path.name for r in records}
    assert scanned_names == {"IMG_20261228_001.jpg"}


def test_secretary_reply_mentions_screenshot_video_exclusion(tmp_path: Path):
    cm = CacheManager(db_path=tmp_path / "test_cache.db")
    try:
        eng = SecretarySearchEngine(cm)
        res = eng.search(
            "สถานะการสแกนเป็นอย่างไรบ้าง",
            lang="th",
            status_snapshot={"run_state": "idle", "counts": {"best": 3, "dup": 1, "blurry": 2, "set": 0}},
        )
        assert "ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ" in res["reply"]
    finally:
        cm.close()
