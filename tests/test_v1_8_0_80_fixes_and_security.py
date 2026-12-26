"""Comprehensive unit tests for v1.8.0.80:
Part 1 (Bug Fixes):
  1. Prominent Custom Secretary Name rename button/chip & top placement in Settings
  2. Guide AI Search: clears old speech & results, greets user in active language, disables auto-hide timer
  3. Trash / Permanent Delete / Empty Trash / Restore AI Secretary speech reports (8 languages)
Part 2 (Security Hardening):
  4. Encrypted Credential Storage (DPAPI / Vault / AndroidKeyStore) & Token/Secret Redaction
  5. Strict HTTPS + TLS verification + Cloud Domain Allowlist + Redirect Guard
  6. Magic Bytes Image Validation + Max File Size Cap + Filename Sanitization & Path Traversal Guard
  7. Localhost 127.0.0.1 Binding + Security Headers (CSP, X-Content-Type-Options: nosniff) + SHA-256 Check & AI Alert
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from PIL import Image

import desktop_launcher
import web_app
from core.cloud_manager import CloudStorageManager
from core.security import (
    MAX_IMAGE_FILE_BYTES,
    SECURITY_HTTP_HEADERS,
    SecurityPolicyError,
    StrictDomainRedirectHandler,
    build_strict_ssl_context,
    detect_image_format_from_magic,
    is_allowed_cloud_url,
    is_protected_secret,
    protect_secret,
    redact_secrets,
    safe_join_within,
    sanitize_filename,
    unprotect_secret,
    validate_image_bytes,
    validate_trusted_https_url,
    verify_sha256,
)

ALL_8_LANGS = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")
ROOT_DIR = Path(__file__).resolve().parent.parent
ANDROID_SRC_DIR = ROOT_DIR / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai"


class TestV18080Part1Fixes(unittest.TestCase):
    """Verify all 3 Part 1 UI & AI Secretary fixes."""

    def test_1_secretary_rename_prominent_and_top_of_settings(self) -> None:
        html = web_app.MOBILE_HTML
        # Floating bubble header removed; secretary rename & settings live in #secPersonalizeModal + search bar
        self.assertNotIn('id="aiSecName" class="sec-name-chip"', html)
        self.assertNotIn('id="btnSecRename" class="sec-rename-pill"', html)
        self.assertIn('id="btnTopOpenSecChat"', html)
        # Settings modal & left panel cleaned (secSettingsBox moved to #secPersonalizeModal)
        self.assertIn('id="secPersonalizeModal"', html)
        self.assertIn('data-i18n="task1_name"', html)
        self.assertNotIn('id="secSettingsBox"', html)

    def test_2_guide_search_greeting_and_no_auto_close(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("const GUIDE_AUTOCOLLAPSE_DISABLED = true;", html)
        self.assertIn("AiSecretary.stopSpeech()", html)
        self.assertIn("guideSearchWelcome", html)
        # Thai greeting text requested by user
        self.assertIn("ขอต้อนรับเข้าสู่ระบบค้นหาในโปรแกรมค่ะ", html)
        # All 8 languages define guideSearchWelcome & btnRenameShort
        for lang in ALL_8_LANGS:
            self.assertRegex(
                html,
                rf"\b{lang}:\s*\{{[\s\S]*?guideSearchWelcome:\s*'",
                f"Missing guideSearchWelcome for {lang}",
            )
            self.assertRegex(
                html,
                rf"\b{lang}:\s*\{{[\s\S]*?btnRenameShort:\s*'",
                f"Missing btnRenameShort for {lang}",
            )
        # Unified search input exists
        self.assertIn('id="topSearchInput"', html)

    def test_3_trash_delete_restore_speech_all_8_langs(self) -> None:
        html = web_app.MOBILE_HTML
        for fn_name in ("announceTrashMoved", "announceDeletedPerm", "announceTrashEmptied", "announceRestored", "announceSecurityAlert"):
            self.assertIn(fn_name, html, f"Missing AiSecretary.{fn_name}")
        for key in ("trashMoved", "deletedPerm", "trashEmptied", "restored", "securityAlert"):
            for lang in ALL_8_LANGS:
                self.assertRegex(
                    html,
                    rf"\b{lang}:\s*\{{[\s\S]*?{key}:\s*\(",
                    f"Missing {key} script for {lang}",
                )
        # Wired into Gallery and Trash JS actions
        self.assertIn("AiSecretary.announceTrashMoved(", html)
        self.assertIn("AiSecretary.announceDeletedPerm(", html)
        self.assertIn("AiSecretary.announceTrashEmptied(", html)
        self.assertIn("AiSecretary.announceRestored(", html)

    def test_3b_js_runtime_guide_search_no_autohide_and_trash_speech(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed")

        html = web_app.MOBILE_HTML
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
['aiSecWidget','aiSecBubble','aiSecText','aiSecActions','aiSecName','btnSecRename','btnSecToggle','btnSecMuteTop','btnSecMuteBubble','btnSecMuteFab','chkSecVoiceMute','secCustomNameInput','secInlineNameInput','secInlineRenameWrap','ttsVoiceBanner','ttsVoiceBannerText'].forEach(id => { elements[id] = makeEl(id); });
global.document = {
  activeElement: null,
  getElementById: (id) => elements[id] || null,
  addEventListener: () => {},
  removeEventListener: () => {},
};
global.SpeechSynthesisUtterance = class {
  constructor(t) { this.text = t; this.lang = ''; this.pitch = 1; this.rate = 1; }
};
const cancelled = [];
global.window = {
  speechSynthesis: {
    speaking: false,
    getVoices: () => [{ name: 'Microsoft Premwadee Online', lang: 'th-TH' }],
    cancel: () => { cancelled.push(1); },
    speak: (u) => { if (u.onstart) u.onstart(); if (u.onend) u.onend(); },
  },
};
global.toast = () => {};
""" + "\n" + m_sec.group(1) + r"""
const assert = require('assert');
// 1. Verify trash/delete/restore/security announcements update speech bubble in Thai & English
window.AiSecretary.setMuted(true, true);
window.AiSecretary.announceTrashMoved(5, '12.50 MB');
assert(elements.aiSecText.textContent.includes('5') && elements.aiSecText.textContent.includes('12.50 MB'));
window.AiSecretary.announceDeletedPerm(3, '8.00 MB');
assert(elements.aiSecText.textContent.includes('3') && elements.aiSecText.textContent.includes('8.00 MB'));
window.AiSecretary.announceRestored(2);
assert(elements.aiSecText.textContent.includes('2') && elements.aiSecText.textContent.includes('กู้คืน'));
window.AiSecretary.announceSecurityAlert('SHA-256 mismatch');
assert(elements.aiSecText.textContent.includes('SHA-256'));
// 2. Verify btnSecRename label updates across languages
currentLang = 'en';
window.AiSecretary.syncUiLabels();
assert(elements.btnSecRename.textContent.includes('Rename'));
console.log('V18080_JS_OK');
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(harness)
            js_path = tf.name
        try:
            proc = subprocess.run([node, js_path], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"Node failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            self.assertIn("V18080_JS_OK", proc.stdout)
        finally:
            Path(js_path).unlink(missing_ok=True)


class TestV18080Part2SecurityHardening(unittest.TestCase):
    """Verify all Security Hardening controls across Python & Android."""

    def test_4_encrypted_credential_storage_and_log_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            key_dir = Path(td)
            secret = "GOCSPX-SuperSecretValue123456"
            protected = protect_secret(secret, key_dir=key_dir)
            self.assertTrue(is_protected_secret(protected))
            self.assertNotIn(secret, protected)
            self.assertEqual(unprotect_secret(protected, key_dir=key_dir), secret)

            # Verify CloudStorageManager saves encrypted secret (no plain-text client_secret on disk!)
            cm = CloudStorageManager()
            prof_file = key_dir / "_app_profile" / "google_oauth.json"
            with mock.patch.object(cm, "_get_google_oauth_profile_paths", return_value=[prof_file]), \
                 mock.patch.object(cm, "sync_google_oauth_to_rclone_conf", return_value={"rclone_config_path": "", "updated_remotes": []}):
                res = cm.save_google_oauth_config(
                    client_id="12345.apps.googleusercontent.com",
                    client_secret=secret,
                )
                self.assertTrue(res["ok"])
                raw_disk = prof_file.read_text(encoding="utf-8")
                self.assertNotIn(secret, raw_disk, "Plain-text client_secret must NEVER be stored on disk!")
                self.assertIn("client_secret_enc", raw_disk)
                loaded = cm.load_google_oauth_config()
                self.assertEqual(loaded["client_secret"], secret)

        # Log & error redaction
        dirty = (
            "Authorization: Bearer ya29.a0AfH6SMBxSecretTokenValue12345 "
            "ghp_1234567890abcdefGHIJKL "
            "client_secret=GOCSPX-MySecret123456 "
            "api_key=sk_live_999888777"
        )
        cleaned = redact_secrets(dirty)
        self.assertNotIn("ya29.a0AfH6SMBxSecretTokenValue12345", cleaned)
        self.assertNotIn("ghp_1234567890abcdefGHIJKL", cleaned)
        self.assertNotIn("GOCSPX-MySecret123456", cleaned)
        self.assertNotIn("sk_live_999888777", cleaned)
        self.assertIn("[REDACTED]", cleaned)

    def test_5_strict_https_domain_allowlist_and_redirect_guard(self) -> None:
        # Strict TLS context verification
        ctx = build_strict_ssl_context()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

        # Trusted official domains allowed
        for good_url in (
            "https://www.googleapis.com/drive/v3/files",
            "https://lh3.googleusercontent.com/photo123",
            "https://photos.google.com/",
            "https://www.icloud.com/shortcuts/abc",
            "https://appleid.apple.com/auth",
            "https://github.com/kaew957/PhotoOrganizerAI/releases",
            "https://api.github.com/repos/kaew957/PhotoOrganizerAI/releases/latest",
            "https://objects.githubusercontent.com/github-production-release-asset/file.zip",
            "https://downloads.rclone.org/rclone-current-windows-amd64.zip",
        ):
            self.assertTrue(is_allowed_cloud_url(good_url), f"Should allow {good_url}")

        # Untrusted domains, HTTP, spoofed subdomains, and embedded credentials blocked
        for bad_url in (
            "http://github.com/kaew957/PhotoOrganizerAI",
            "http://api.github.com/repos/kaew957/PhotoOrganizerAI",
            "https://evil.com/steal",
            "https://googleapis.com.evil.com/data",
            "https://evil-github.com/release.zip",
            "https://user:pass@github.com/repo",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ):
            self.assertFalse(is_allowed_cloud_url(bad_url), f"Should block {bad_url}")
            with self.assertRaises(SecurityPolicyError):
                validate_trusted_https_url(bad_url)

        # Redirect guard blocks redirect to untrusted domain
        handler = StrictDomainRedirectHandler()
        orig_req = urllib.request.Request("https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1/app.zip")
        with self.assertRaises(SecurityPolicyError):
            handler.redirect_request(orig_req, None, 302, "Found", {}, "https://attacker.evil.com/malware.zip")
        with self.assertRaises(SecurityPolicyError):
            handler.redirect_request(orig_req, None, 302, "Found", {}, "http://objects.githubusercontent.com/downgrade.zip")
        # Redirect to trusted CDN is allowed
        redir_req = handler.redirect_request(
            orig_req, None, 302, "Found", {}, "https://objects.githubusercontent.com/release/app.zip"
        )
        self.assertIsNotNone(redir_req)

    def test_6_magic_bytes_max_size_and_path_traversal_guard(self) -> None:
        # Valid image headers
        buf_jpg = io.BytesIO()
        Image.new("RGB", (16, 16), (10, 20, 30)).save(buf_jpg, format="JPEG")
        ok, fmt, _ = validate_image_bytes(buf_jpg.getvalue())
        self.assertTrue(ok)
        self.assertEqual(fmt, "jpeg")

        buf_png = io.BytesIO()
        Image.new("RGB", (16, 16), (10, 20, 30)).save(buf_png, format="PNG")
        ok, fmt, _ = validate_image_bytes(buf_png.getvalue())
        self.assertTrue(ok)
        self.assertEqual(fmt, "png")

        self.assertEqual(detect_image_format_from_magic(b"RIFF\x10\x00\x00\x00WEBP"), "webp")
        self.assertEqual(detect_image_format_from_magic(b"GIF89a\x01\x00"), "gif")
        self.assertEqual(detect_image_format_from_magic(b"\x00\x00\x00\x18ftypheic"), "heic")
        self.assertEqual(detect_image_format_from_magic(b"II*\x00\x08\x00\x00\x00"), "tiff_or_raw")

        # Malicious payloads disguised as .jpg must be rejected!
        for fake in (
            b"<html><script>alert(1)</script></html>",
            b"MZ\x90\x00\x03\x00\x00\x00PE_EXECUTABLE",
            b"#!/bin/sh\nrm -rf /",
            b"",
        ):
            ok, fmt, _ = validate_image_bytes(fake)
            self.assertFalse(ok)
            self.assertIsNone(fmt)

        # Max size cap prevents memory exhaustion
        ok, _, msg = validate_image_bytes(buf_jpg.getvalue(), max_size_bytes=10)
        self.assertFalse(ok)
        self.assertIn("ขนาดใหญ่เกิน", msg)

        # Filename sanitization & Path traversal guard
        self.assertEqual(sanitize_filename("../../Windows/System32/evil.jpg"), "evil.jpg")
        self.assertEqual(sanitize_filename("..\\..\\secret.png"), "secret.png")
        self.assertTrue(sanitize_filename("CON.jpg").startswith("file_"))
        self.assertEqual(sanitize_filename("a\x00b.jpg"), "ab.jpg")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            safe = safe_join_within(base, "sub", "photo.jpg")
            self.assertTrue(str(safe).startswith(str(base.resolve())))
            for bad_seg in ("../escape.jpg", "..\\escape.jpg", "/etc/passwd", "C:\\Windows\\win.ini"):
                with self.assertRaises(SecurityPolicyError):
                    safe_join_within(base, bad_seg)

    def test_7_localhost_binding_security_headers_and_sha256_check(self) -> None:
        # desktop_launcher.py binds to 127.0.0.1 only
        launcher_src = (ROOT_DIR / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn('host="127.0.0.1"', launcher_src)
        self.assertNotIn('host="0.0.0.0"', launcher_src)

        # Live HTTP server returns CSP & X-Content-Type-Options: nosniff + blocks fake upload
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server, state = web_app.create_server(
                host="127.0.0.1",
                port=0,
                cache_db_path=root / "cache.db",
                trash_dir=root / "trash",
            )
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/health")
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
                self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer")
                csp = resp.getheader("Content-Security-Policy") or ""
                self.assertIn("default-src 'self'", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                conn.close()

                # Uploading fake script disguised as .jpg must be rejected with 400 + security_alert
                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn2.request(
                    "POST",
                    "/api/external/upload?device=Test&filename=../../evil.jpg",
                    body=b"<script>evil()</script>",
                    headers={"X-Session-Token": state.session_token},
                )
                r2 = conn2.getresponse()
                body2 = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 400)
                self.assertFalse(body2["ok"])
                self.assertTrue(body2.get("security_alert"))
                conn2.close()
            finally:
                server.shutdown()
                server.server_close()
                state.cache_manager.close()

        # Constant-time SHA-256 verification
        payload = b"PhotoOrganizerAI-v1.8.0.80-package-bytes"
        good_sha = hashlib.sha256(payload).hexdigest()
        bad_sha = "0" * 64
        ok1, actual1, _ = verify_sha256(payload, good_sha)
        self.assertTrue(ok1)
        self.assertEqual(actual1, good_sha)

        ok2, _, msg2 = verify_sha256(payload, bad_sha)
        self.assertFalse(ok2)
        self.assertIn("SHA-256", msg2)

        ok3, _, msg3 = verify_sha256(payload, "", require_expected=True)
        self.assertFalse(ok3)
        self.assertIn("SHA-256", msg3)

    def test_8_android_security_hardening_present(self) -> None:
        sec_java = (ANDROID_SRC_DIR / "SecurityHelper.java").read_text(encoding="utf-8")
        self.assertIn("AndroidKeyStore", sec_java)
        self.assertIn("AES/GCM/NoPadding", sec_java)
        self.assertIn("Content-Security-Policy", sec_java)
        self.assertIn("X-Content-Type-Options: nosniff", sec_java)
        self.assertIn("openTrustedHttpsFollowingRedirects", sec_java)
        self.assertIn("redactSecrets", sec_java)

        scan_java = (ANDROID_SRC_DIR / "ScanService.java").read_text(encoding="utf-8")
        self.assertIn("SecurityHelper.SECURITY_HTTP_HEADERS", scan_java)

        upd_java = (ANDROID_SRC_DIR / "UpdateManager.java").read_text(encoding="utf-8")
        self.assertIn("SecurityHelper.protectSecret", upd_java)
        self.assertIn("SecurityHelper.openTrustedHttpsFollowingRedirects", upd_java)
        self.assertIn('"security_alert"', upd_java)

        cloud_java = (ANDROID_SRC_DIR / "CloudManager.java").read_text(encoding="utf-8")
        self.assertIn("client_secret_enc", cloud_java)
        self.assertIn("SecurityHelper.protectSecret", cloud_java)


if __name__ == "__main__":
    unittest.main()
