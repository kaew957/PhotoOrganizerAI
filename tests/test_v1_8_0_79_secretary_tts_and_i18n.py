"""Unit tests for v1.8.0.79:
- Reliable Startup Greeting & Autoplay Unlock (Web + Android pending TTS queue)
- TTS Audio Warm-up & 300ms Pre-padding (Web + Android playSilentUtterance)
- Custom Secretary Name (Settings + Inline Widget + Storage + 8-language intro)
- Voice Mute / Sound OFF Toggle (Top Bar + Avatar FAB + Bubble + Settings)
- Automatic TTS Voice Pack Check, OS Speech Settings (ACTION_INSTALL_TTS_DATA / ms-settings:speech) & Fallback
- 8-Language Scan Status Translation (th, en, zh, ja, ko, es, fr, de) & Mobile Button CSS
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from unittest import mock

import web_app


ALL_8_LANGS = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")
MAIN_ACTIVITY_JAVA = (
    Path(__file__).resolve().parent.parent
    / "android-app"
    / "src"
    / "com"
    / "kaew957"
    / "photoorganizerai"
    / "MainActivity.java"
)


class TestV18079SecretaryTtsAndI18n(unittest.TestCase):
    """Verify all v1.8.0.79 AI Secretary, TTS, Custom Name, Mute, and 8-language features."""

    def test_reliable_startup_greeting_and_autoplay_unlock(self) -> None:
        html = web_app.MOBILE_HTML
        # Immediate startup greeting & search-bar secretary entry
        self.assertNotIn('class="ai-sec-widget sec-welcome" id="aiSecWidget"', html)
        self.assertIn('id="btnTopOpenSecChat"', html)
        self.assertIn("this.setState('welcome');", html)
        self.assertIn("this.showBubble(this.getWelcomeText(currentLang)", html)
        # Autoplay unlock listeners on pointerdown, click, touchstart, keydown
        self.assertIn("_pendingAutoplayText", html)
        self.assertIn("playPendingGreeting()", html)
        self.assertIn("document.addEventListener('pointerdown', unlock", html)
        self.assertIn("document.addEventListener('click', unlock", html)
        self.assertIn("document.addEventListener('touchstart', unlock", html)
        self.assertIn("document.addEventListener('keydown', unlock", html)

        # Android native TTS queues startup speech if TextToSpeech is still initializing
        java_src = MAIN_ACTIVITY_JAVA.read_text(encoding="utf-8")
        self.assertIn("pendingSpeechText", java_src)
        self.assertIn("speakInternal(pText, pLoc, pPitch, pRate, pGender)", java_src)

    def test_tts_audio_warmup_and_prepadding(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("const TTS_PRE_SPEECH_DELAY_MS = 300;", html)
        self.assertIn("warmUpTts()", html)
        self.assertIn("prepareSpeechText(text)", html)
        self.assertIn("}, TTS_PRE_SPEECH_DELAY_MS);", html)

        # Android native 120ms startup warm-up + 300ms pre-speech silent utterance padding
        java_src = MAIN_ACTIVITY_JAVA.read_text(encoding="utf-8")
        self.assertIn('tts.playSilentUtterance(120L, TextToSpeech.QUEUE_ADD, "poai_warmup")', java_src)
        self.assertIn('tts.playSilentUtterance(300L, TextToSpeech.QUEUE_FLUSH, "poai_prepad")', java_src)
        self.assertIn('tts.speak(text.trim(), TextToSpeech.QUEUE_ADD, null, "poai_sec")', java_src)

    def test_custom_secretary_name_and_voice_mute_controls(self) -> None:
        html = web_app.MOBILE_HTML
        # Persistent storage keys
        self.assertIn("photoai_sec_name", html)
        self.assertIn("photoai_sec_muted", html)
        # Default names (น้องแก้ว for th, Mina for others)
        self.assertIn("defaultName: 'น้องแก้ว'", html)
        self.assertIn("defaultName: 'Mina'", html)
        # Settings UI + search-bar secretary modal controls
        for elem_id in (
            'id="secPersonalizeModal"',
            'id="secModalNameInput"',
            'id="secAvatarFileInput"',
            'id="chkSecVoiceMute"',
            'id="btnOpenSpeechSettings"',
            'id="btnTopOpenSecChat"',
            'id="btnTopSearchMic"',
        ):
            self.assertIn(elem_id, html, f"Missing UI control {elem_id}")
        # Floating widget and floating speaker/mic buttons must be absent
        for removed_id in ('id="aiSecWidget"', 'id="btnSecMuteBubble"', 'id="btnSecMuteFab"', 'id="btnSecMuteTop"', 'id="btnSecMic"'):
            self.assertNotIn(removed_id, html, f"Floating control {removed_id} should be removed")

        # Verify all 8 languages include custom name interpolation in welcome() and renameSaved()
        for lang in ALL_8_LANGS:
            pattern = rf"{lang}:\s*\{{[\s\S]*?welcome:\s*\(n\)\s*=>\s*`[^`]*\$\{{n\}}[^`]*`"
            self.assertRegex(html, pattern, f"Language '{lang}' welcome script must interpolate custom name ${{n}}")
            rename_pat = rf"{lang}:\s*\{{[\s\S]*?renameSaved:\s*\(n\)\s*=>"
            self.assertRegex(html, rename_pat, f"Language '{lang}' must define renameSaved(n)")

        # Verify muted mode skips audio while keeping animations and speech bubble
        self.assertIn("if (this.muted)", html)

    def test_voice_pack_check_os_settings_and_tts_fallback(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn('checkVoicePack(langCode)', html)
        self.assertIn("checkVoicePack(langCode)", html)
        self.assertIn("openSpeechSettings()", html)
        self.assertIn("/api/native/open-speech-settings", html)
        self.assertIn("ms-settings:speech", html)
        self.assertIn("_lastVoiceFallback = true", html)

        # Android native ACTION_INSTALL_TTS_DATA + isTtsLanguageAvailable + Locale.US fallback
        java_src = MAIN_ACTIVITY_JAVA.read_text(encoding="utf-8")
        self.assertIn("ACTION_INSTALL_TTS_DATA", java_src)
        self.assertIn("isTtsLanguageAvailable", java_src)
        self.assertIn("openTtsSettings", java_src)
        self.assertIn("LANG_MISSING_DATA", java_src)
        self.assertIn("Locale.US", java_src)

        # Windows backend helper invokes ms-settings:speech
        with mock.patch("web_app.os.name", "nt"), mock.patch("web_app.os.startfile", create=True) as mock_start:
            ok, msg = web_app._open_speech_settings_native()
            self.assertTrue(ok)
            self.assertIn("ms-settings:speech", msg)
            mock_start.assert_called_once_with("ms-settings:speech")

    def test_scan_status_translation_all_8_languages_and_mobile_css(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("const SCAN_STATUS_I18N = {", html)
        self.assertIn("function translateScanStatus(rawMsg, lang)", html)
        self.assertIn("ตรวจความคมชัด", html)
        self.assertIn("AiSecretary.ensureVisible()", html)

        # Extract SCAN_STATUS_I18N block and confirm all 8 languages have complete keys
        m = re.search(r"const SCAN_STATUS_I18N = \{([\s\S]*?)\n\};", html)
        self.assertIsNotNone(m, "SCAN_STATUS_I18N block not found")
        block = m.group(1)
        for lang in ALL_8_LANGS:
            self.assertRegex(block, rf"\b{lang}:\s*\{{", f"Missing SCAN_STATUS_I18N entry for {lang}")
            # Non-Thai entries must not contain Thai script in their blur translation
            if lang != "th":
                lm = re.search(rf"\b{lang}:\s*\{{([\s\S]*?)\n  \}},", block)
                self.assertIsNotNone(lm, f"Could not isolate {lang} block in SCAN_STATUS_I18N")
                self.assertNotRegex(lm.group(1), r"[\u0E00-\u0E7F]", f"Thai text leaked into {lang} scan status!")

        # Mobile responsive button sizing to prevent word clipping
        self.assertIn("@media (max-width: 520px)", html)
        self.assertIn("word-break: keep-all;", html)

    def test_js_runtime_translate_status_custom_name_mute_and_autoplay_unlock(self) -> None:
        """Execute extracted v1.8.0.79 JS logic in Node.js (if available) to verify runtime behavior."""
        import shutil
        import subprocess
        import tempfile

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed")

        html = web_app.MOBILE_HTML
        m_status = re.search(
            r"(const SCAN_STATUS_I18N = \{[\s\S]*?function translateScanStatus\(rawMsg, lang\) \{[\s\S]*?\n\})",
            html,
        )
        self.assertIsNotNone(m_status)
        m_sec = re.search(
            r"(const SEC_LOCALE_MAP = \{[\s\S]*?function resetSecretaryNameFromSettings\(\) \{[\s\S]*?\n\})",
            html,
        )
        self.assertIsNotNone(m_sec)

        harness = r"""
let currentLang = 'th';
const store = {};
global.localStorage = {
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
  removeItem: (k) => { delete store[k]; },
};
const listeners = {};
const elements = {};
function makeEl(id) {
  return {
    id, textContent: '', innerHTML: '', value: '', placeholder: '', checked: false,
    style: {}, dataset: {},
    classList: {
      _s: new Set(),
      add(...xs) { xs.forEach(x => this._s.add(x)); },
      remove(...xs) { xs.forEach(x => this._s.delete(x)); },
      toggle(x, f) { if (f === undefined) { this._s.has(x) ? this._s.delete(x) : this._s.add(x); } else { f ? this._s.add(x) : this._s.delete(x); } },
      contains(x) { return this._s.has(x); },
    },
    focus() {},
  };
}
['aiSecWidget','aiSecBubble','aiSecText','aiSecActions','aiSecName','btnSecToggle','btnSecMuteTop','btnSecMuteBubble','btnSecMuteFab','chkSecVoiceMute','secCustomNameInput','secInlineNameInput','secInlineRenameWrap','ttsVoiceBanner','ttsVoiceBannerText'].forEach(id => { elements[id] = makeEl(id); });
global.document = {
  activeElement: null,
  getElementById: (id) => elements[id] || null,
  addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
  removeEventListener: (ev, fn) => { if (listeners[ev]) listeners[ev] = listeners[ev].filter(f => f !== fn); },
};
const spoken = [];
global.SpeechSynthesisUtterance = class {
  constructor(t) { this.text = t; this.lang = ''; this.pitch = 1; this.rate = 1; }
};
let blockAutoplay = true;
global.window = {
  speechSynthesis: {
    speaking: false,
    getVoices: () => [{ name: 'Microsoft Premwadee Online', lang: 'th-TH' }, { name: 'Microsoft Aria', lang: 'en-US' }],
    cancel: () => {},
    speak: (u) => {
      spoken.push(u.text);
      if (blockAutoplay) {
        if (u.onerror) u.onerror({ error: 'not-allowed' });
      } else {
        if (u.onstart) u.onstart();
        if (u.onend) u.onend();
      }
    },
  },
};
global.toast = () => {};
""" + "\n" + m_status.group(1) + "\n" + m_sec.group(1) + r"""
const assert = require('assert');
// 1. Verify translateScanStatus across all 8 languages has zero Thai leftovers when non-Thai
const langs = ['th','en','zh','ja','ko','es','fr','de'];
for (const l of langs) {
  const out = translateScanStatus('ตรวจความคมชัด (12/100): IMG_001.jpg', l);
  assert(out.includes('(12/100): IMG_001.jpg'), 'Must preserve progress suffix for ' + l);
  if (l !== 'th') {
    assert(!/[\u0E00-\u0E7F]/.test(out), 'Thai leaked in ' + l + ': ' + out);
  }
}
// 2. Verify Custom Secretary Name persistence & 8-language welcome interpolation
assert.strictEqual(window.AiSecretary.getName('th'), 'น้องแก้ว');
assert.strictEqual(window.AiSecretary.getName('en'), 'Mina');
window.AiSecretary.setCustomName('น้องมะลิ', true);
assert.strictEqual(localStorage.getItem('photoai_sec_name'), 'น้องมะลิ');
for (const l of langs) {
  const w = window.AiSecretary.getWelcomeText(l);
  assert(w.includes('น้องมะลิ'), 'Welcome in ' + l + ' must contain custom name');
}
// 3. Verify Voice Mute toggle persists and keeps bubble active without calling speechSynthesis
window.AiSecretary.setMuted(true, true);
assert.strictEqual(localStorage.getItem('photoai_sec_muted'), '1');
const beforeMutedCount = spoken.length;
window.AiSecretary.speakNow('Silent test message', 'speaking');
assert.strictEqual(elements.aiSecBubble.classList.contains('show'), true);
assert.strictEqual(elements.aiSecText.textContent, 'Silent test message');
assert.strictEqual(spoken.length, beforeMutedCount);
// 4. Verify Autoplay unlock plays pending greeting on first pointerdown
window.AiSecretary.setMuted(false, true);
window.AiSecretary.init();
setTimeout(() => {
  assert(window.AiSecretary._pendingAutoplayText, 'Should queue pending greeting when autoplay is blocked');
  blockAutoplay = false;
  (listeners.pointerdown || []).slice().forEach(fn => fn());
  setTimeout(() => {
    assert(spoken.some(s => s.includes('น้องมะลิ')), 'Pending greeting should speak after first user interaction');
    console.log('JS_RUNTIME_OK');
    process.exit(0);
  }, 450);
}, 750);
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(harness)
            js_path = tf.name
        try:
            proc = subprocess.run([node, js_path], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("JS_RUNTIME_OK", proc.stdout)
        finally:
            Path(js_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
