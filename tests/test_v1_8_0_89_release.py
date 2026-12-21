"""Tests for PhotoOrganizerAI v1.8.0.89.

Covers: blur_detector fixes, cache_manager fixes + secretary profile persistence, centered
Update Modal, Drive sync list, AI Secretary personalization / lip-sync / anti-interruption
(runtime in Node.js), Top Search bar behaviour, Google-Photos UI structure and version parity.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

import config
import sync_to_gdrive
import web_app
from core.cache_manager import CacheManager

ROOT = Path(__file__).resolve().parent.parent
HTML = web_app.MOBILE_HTML


# ---------------------------------------------------------------- Part 1: bug fixes
def test_blur_detector_bg_mask_used_for_border_metrics() -> None:
    src = (ROOT / "core" / "blur_detector.py").read_text(encoding="utf-8")
    assert "bg_mask" in src
    m = re.search(r"def analyze_photography_blur[\s\S]*?(?=\n    def |\nclass |\Z)", src)
    assert m
    body = m.group(0)
    for var in ("border_gray", "b_hsv", "b_grad"):
        line = next(l for l in body.splitlines() if re.match(rf"\s*{var}\s*=", l))
        assert "~mask" not in line, f"{var} still uses ~mask: {line}"
        assert "bg_mask" in line, f"{var} must use bg_mask: {line}"


def test_blur_detector_face_mask_blocks_global_sharp_and_reason_is_consistent() -> None:
    src = (ROOT / "core" / "blur_detector.py").read_text(encoding="utf-8")
    assert "used_face_mask" in src
    m = re.search(r"def _apply_thresholds[\s\S]*?(?=\n    def |\nclass |\Z)", src)
    assert m
    body = m.group(0)
    assert "motion_ratio" in body
    assert "c_lap" in body or "center_sharpness" in body


def test_cache_manager_load_blur_extras_has_new_fields() -> None:
    src = (ROOT / "core" / "cache_manager.py").read_text(encoding="utf-8")
    m = re.search(r"def _load_blur_extras[\s\S]*?(?=\n    def )", src)
    assert m
    for f in ("has_bokeh_subject", "night_bokeh_orbs", "is_landscape_scene"):
        assert f in m.group(0)


def test_secretary_profile_persists_in_cache_db() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "cache.db"
        cm = CacheManager(db)
        assert cm.get_secretary_profile().get("name", "") == ""
        cm.save_secretary_profile(name="น้องมะลิ", avatar="data:image/png;base64,AAAA")
        cm.close()
        cm2 = CacheManager(db)
        prof = cm2.get_secretary_profile()
        assert prof["name"] == "น้องมะลิ"
        assert prof["avatar"].startswith("data:image/png;base64,")
        cm2.save_secretary_profile(reset_name=True, reset_avatar=True)
        prof = cm2.get_secretary_profile()
        assert not prof.get("name") and not prof.get("avatar")
        cm2.close()


def test_update_modal_is_centered_and_outside_main() -> None:
    assert "z-index: 9999 !important" in HTML
    assert "inset: 0 !important" in HTML
    assert "width: min(560px, 92vw)" in HTML
    assert "max-height: 85vh" in HTML
    assert "transform: none" in HTML
    main_start, main_end = HTML.index("<main>"), HTML.index("</main>")
    for mid in ('id="installModal"', 'id="updateAlertModal"'):
        pos = HTML.index(mid)
        assert not (main_start < pos < main_end)
    assert HTML.count("update-modal-box") >= 2


def test_sync_to_gdrive_lists_new_modules_and_splits_web_app_losslessly() -> None:
    m = dict(sync_to_gdrive.SYNC_FILE_MAP)
    assert m["core/smart_organizer.py"] == "smart_organizer.txt"
    assert m["core/secretary_search.py"] == "secretary_search.txt"
    split_map = dict(sync_to_gdrive.SPLIT_SYNC_FILES)
    assert split_map["web_app.py"] == (
        "web_app_part1.txt",
        "web_app_part2.txt",
        "web_app_part3.txt",
    )
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "PhotoOrganizerAI_Code"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "web_app.txt").write_text("stale", encoding="utf-8")
        res = sync_to_gdrive.sync_files(src_root=ROOT, dest_dir=dest)
        assert res["ok"] is True
        assert res["synced_count"] == 16
        assert not (dest / "web_app.txt").exists()
        assert (dest / "smart_organizer.txt").is_file()
        assert (dest / "secretary_search.txt").is_file()
        assert (dest / "search_synonyms.txt").is_file()
        assert (dest / "export_trip_manifest.txt").is_file()
        for f in dest.iterdir():
            assert f.stat().st_size < 600_000, f"{f.name} exceeds 600 KB"
        reconstructed = []
        for pname in ("web_app_part1.txt", "web_app_part2.txt", "web_app_part3.txt"):
            pfile = dest / pname
            assert pfile.is_file()
            # Each part must stay well under 380 KB so Google Drive never truncates
            assert 50_000 < pfile.stat().st_size < 380_000
            lines = pfile.read_text(encoding="utf-8").splitlines(keepends=True)
            assert lines[0].startswith("# === web_app.py (Part ")
            reconstructed.append("".join(lines[1:]))
        orig_norm = (ROOT / "web_app.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "".join(reconstructed) == orig_norm


# ---------------------------------------------------------------- Parts 2/3: Node runtime
def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed")
    return node


def _run_node(script: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.js"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([_node(), str(p)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


_HARNESS = r"""
let currentLang = 'th';
const store = {};
global.localStorage = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; } };
const elements = {};
function makeEl(id) {
  const props = {};
  return { id, textContent: '', innerHTML: '', value: '', style: { setProperty: (k, v) => { props[k] = v; }, props }, dataset: {},
    attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k]; },
    classList: { _s: new Set(), add(...x) { x.forEach(i => this._s.add(i)); }, remove(...x) { x.forEach(i => this._s.delete(i)); },
      toggle(x, f) { (f === undefined ? !this._s.has(x) : f) ? this._s.add(x) : this._s.delete(x); }, contains(x) { return this._s.has(x); } }, focus() {} };
}
['aiSecWidget','aiSecBubble','aiSecText','aiSecActions','aiSecName','btnSecToggle','btnSecMuteTop','btnSecMuteBubble','btnSecMuteFab','chkSecVoiceMute','secCustomNameInput','secInlineNameInput','secInlineRenameWrap','ttsVoiceBanner','ttsVoiceBannerText','topSearchInput','btnTopSearchClear'].forEach(id => { elements[id] = makeEl(id); });
global.document = { activeElement: null, getElementById: id => elements[id] || null, addEventListener() {}, removeEventListener() {} };
const spoken = [];
global.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
global.window = { speechSynthesis: { speaking: false, getVoices: () => [], cancel() {}, speak: u => { spoken.push(u.text); if (u.onstart) u.onstart(); if (u.onend) u.onend(); } } };
global.toast = () => {};
global.fetch = () => Promise.reject(new Error('offline'));
"""


def _sec_scripts() -> tuple[str, str]:
    base = re.search(
        r"(const SEC_LOCALE_MAP = \{[\s\S]*?function resetSecretaryNameFromSettings\(\) \{[\s\S]*?\n\})", HTML
    )
    ext = re.search(r"(\(function installSecretaryV89\(\) \{[\s\S]*?\n\}\)\(\);)", HTML)
    assert base and ext
    return base.group(1), ext.group(1)


def test_secretary_never_speaks_while_user_busy_and_lipsync_runtime() -> None:
    base, ext = _sec_scripts()
    script = _HARNESS + base + "\n" + ext + r"""
const assert = require('assert');
const S = window.AiSecretary;
S.setMuted(true, true);
S.muted = false;
// --- anti-interruption ---
assert.strictEqual(S.isUserBusy(), false);
S.noteUserTyping();
assert.strictEqual(S.isUserBusy(), true, 'typing => busy');
S.speakNow('background message', 'speaking');
S.enqueue('queued message', 'speaking');
assert.strictEqual(S._suppressedCount, 2, 'background speech suppressed while typing');
assert.strictEqual(S._queue.length, 0);
S.noteUserSubmitted();
assert.strictEqual(S.isUserBusy(), false, 'submit => idle');
S.beginUpload();
assert.strictEqual(S.isUserBusy(), true, 'upload => busy');
S.speakNow('during upload', 'speaking');
assert.strictEqual(S._suppressedCount, 3);
S.endUpload();
assert.strictEqual(S.isUserBusy(), false);
S._voiceListening = true;
assert.strictEqual(S.isUserBusy(), true, 'voice listening => busy');
S._voiceListening = false;
S._composing = true;
assert.strictEqual(S.isUserBusy(), true, 'IME composing => busy');
S._composing = false;
// explicit replies are allowed
S.noteUserTyping();
S.speakNow('explicit reply', 'speaking', { userTriggeredReply: true });
assert.strictEqual(S._suppressedCount, 3, 'explicit reply not suppressed');
S.noteUserSubmitted();
// --- lip-sync ---
assert.strictEqual(S.visemeForChar('า'), 'open');
assert.strictEqual(S.visemeForChar('a'), 'open');
assert.strictEqual(S.visemeForChar('o'), 'round');
assert.strictEqual(S.visemeForChar('ม'), 'closed');
assert.strictEqual(S.visemeForChar(' '), 'closed');
assert.strictEqual(S.visemeForChar('k'), 'half');
S.onNativeTtsEvent('boundary', 0, 1);
S._lipText = 'สวัสดี aoe';
S.onNativeTtsEvent('boundary', 8, 9);
assert.strictEqual(elements.aiSecWidget.attrs['data-viseme'], 'round');
S.stopLipSync();
assert.strictEqual(elements.aiSecWidget.attrs['data-viseme'], 'closed');
assert.strictEqual(elements.aiSecWidget.style.props['--sec-mouth-amp'], '0.00');
// utterance hook chains original handlers and closes mouth on end
const u = new SpeechSynthesisUtterance('hello');
let ended = false;
u.onend = () => { ended = true; };
S.startUtteranceLipSync('hello', u, 1500);
u.onboundary({ charIndex: 1, charLength: 1 });
assert.notStrictEqual(elements.aiSecWidget.attrs['data-viseme'], undefined);
u.onend();
assert.strictEqual(ended, true);
assert.strictEqual(elements.aiSecWidget.attrs['data-viseme'], 'closed');
assert.strictEqual(S._lipTimer, null);
// --- avatar ---
assert.strictEqual(S.setCustomAvatar('http://evil/x.png', true), false);
assert.strictEqual(S.setCustomAvatar('data:text/html;base64,AAA', true), false);
assert.strictEqual(S.setCustomAvatar('data:image/png;base64,AAAA', true), true);
assert.strictEqual(store['photoai_sec_avatar'], 'data:image/png;base64,AAAA');
S.resetCustomAvatar(true);
assert.strictEqual(S.customAvatar, '');
assert.strictEqual(store['photoai_sec_avatar'], undefined);
// --- custom name ---
S.setCustomName('Aria', true);
assert.strictEqual(S.getName('th'), 'Aria');
S.resetCustomName();
console.log('OK');
setTimeout(() => process.exit(0), 10);
"""
    assert "OK" in _run_node(script)


def test_top_search_never_searches_while_typing_only_on_enter() -> None:
    m = re.search(r"(function onTopSearchInput\(\) \{[\s\S]*?\n\}\nfunction onTopSearchKeydown\(ev\) \{[\s\S]*?\n\})", HTML)
    assert m
    script = _HARNESS + r"""
const AiSecretary = { typing: 0, noteUserTyping() { this.typing++; } };
let submits = 0, apiCalls = 0;
function submitTopSearch() { submits++; }
function api() { apiCalls++; }
""" + m.group(1) + r"""
const assert = require('assert');
elements.topSearchInput.value = 'bokeh photos';
onTopSearchInput();
onTopSearchKeydown({ key: 'a', isComposing: false, preventDefault() {} });
onTopSearchKeydown({ key: 'Enter', isComposing: true, preventDefault() {} });
assert.strictEqual(submits, 0, 'no search while typing / IME composing');
assert.strictEqual(apiCalls, 0);
assert(AiSecretary.typing >= 3);
assert(elements.btnTopSearchClear.classList.contains('visible'));
onTopSearchKeydown({ key: 'Enter', isComposing: false, preventDefault() {} });
assert.strictEqual(submits, 1);
console.log('OK');
"""
    assert "OK" in _run_node(script)


def test_top_search_input_handler_has_no_network_or_speech() -> None:
    m = re.search(r"function onTopSearchInput\(\) \{([\s\S]*?)\n\}", HTML)
    assert m
    body = m.group(1)
    for banned in ("api(", "fetch(", "speakNow", "enqueue", "submitTopSearch"):
        assert banned not in body


def test_top_search_is_first_in_header_and_results_use_explicit_drawer() -> None:
    assert HTML.index('id="topSearchInput"') < HTML.index('id="appVersionBadge"')
    assert 'id="btnTopSearchMic"' in HTML and 'id="btnTopOpenSecChat"' in HTML
    assert "contain: layout" in HTML
    assert "userTriggeredReply: true" in HTML
    assert "_voiceListening" in HTML and "750" in HTML


def test_uploads_are_wrapped_to_keep_secretary_quiet() -> None:
    assert "['uploadSelectedFiles', 'uploadGooglePhotosFiles']" in HTML
    assert "AiSecretary.beginUpload()" in HTML and "AiSecretary.endUpload()" in HTML


def test_js_syntax_valid() -> None:
    node = _node()
    js = max(re.findall(r"<script>([\s\S]*?)</script>", HTML), key=len)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "page.js"
        p.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------- Part 4: UI
def test_vibrant_theme_and_google_photos_structure() -> None:
    for token in ("#F8FAFC", "#0F172A", "#2563EB", "#38BDF8", "#7C3AED", "#EC4899", "#F59E0B", "#EF4444",
                  "#10B981", "#06B6D4", "#F43F5E", "#FB7185"):
        assert token in HTML, token
    assert "PhotoOrganizerAI" in HTML
    assert 'id="appSplashScreen"' in HTML
    assert 'id="memoriesCarouselSection"' in HTML
    for mem in ("best_picks", "golden_hour", "selfies", "bokeh", "recent_places"):
        assert f"openMemoryHighlight('{mem}')" in HTML
    assert 'id="view-collections"' in HTML
    for cat in ("pinned", "on_device", "places", "albums", "people_pets", "documents"):
        assert f"openCollectionCategory('{cat}')" in HTML
    assert 'id="btnTopAddFolder"' in HTML and 'id="btnTopBell"' in HTML and 'id="btnTopProfile"' in HTML


def test_floating_pill_nav_icons_and_logo() -> None:
    assert "floating-assistant-orb" in HTML
    for grad in ("navPhotoGrad", "navColGrad", "navAiGrad"):
        assert grad in HTML
    assert 'data-view="collections"' in HTML
    assert "linearGradient" in web_app.ICON_SVG
    for c in ("#2563EB", "#7C3AED", "#F59E0B", "#10B981"):
        assert c.lower() in web_app.ICON_SVG.lower()


def test_secretary_profile_api_routes_exist() -> None:
    src = (ROOT / "web_app.py").read_text(encoding="utf-8")
    assert "/api/secretary/profile" in src and "/api/collections/overview" in src


# ---------------------------------------------------------------- Part 5: version parity
def test_version_parity_1_8_0_89() -> None:
    assert config.APP_VERSION_CODE >= 89
    name = config.APP_VERSION_NAME
    code = config.APP_VERSION_CODE
    parts = name.split(".")
    manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:versionCode="{code}"' in manifest and f'android:versionName="{name}"' in manifest
    vi = (ROOT / "version_info.txt").read_text(encoding="utf-8")
    assert "(" + ", ".join(parts) + ")" in vi and name in vi
    upd = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
    assert upd["versionCode"] == code and upd["versionName"] == name
    assert upd["requires_reinstall"] is False
    assert "ไม่ต้องถอนการติดตั้ง" in upd["reinstall_notice"]
    assert "without needing to uninstall" in upd["reinstall_notice"]
    assert "v1.8.0.89" in (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")
