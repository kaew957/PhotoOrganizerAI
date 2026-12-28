"""Unit tests for v1.8.0.97 mobile WebView TTS playback, audio unlock, and /api/tts fallback."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import web_app

ROOT = Path(__file__).resolve().parent.parent


def test_android_webview_allows_media_playback_and_cleartext() -> None:
    manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:name="android.permission.INTERNET"' in manifest
    assert 'android:usesCleartextTraffic="true"' in manifest

    main_java = (
        ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java"
    ).read_text(encoding="utf-8")
    assert "setMediaPlaybackRequiresUserGesture(false)" in main_java


def test_mobile_webview_audio_unlock_and_gesture_hooks() -> None:
    html = web_app.MOBILE_HTML
    assert "window.__poaiUnlockAudio" in html
    assert "window.__poaiSharedAudio" in html
    assert "window.__poaiPlayEdgeTts" in html

    # User gesture hooks on Female/Male, Mic, Search, and Pending Greeting
    assert "startVoiceAsk(origin)" in html
    assert "submitTopSearch(overrideQ)" in html
    assert "playPendingGreeting()" in html
    assert "AiSecretary.warmUpTts()" in html
    for ev in ("pointerdown", "touchstart", "click", "keydown"):
        assert f'"{ev}"' in html or f"'{ev}'" in html


def test_webview_tts_fallback_when_speech_synthesis_missing_or_blocked() -> None:
    html = web_app.MOBILE_HTML
    # When AndroidBridge is not ready or missing locale, must fall through to /api/tts
    assert "isTtsReady" in html
    assert "isTtsLanguageAvailable" in html
    assert "using /api/tts MP3 audio" in html

    # When speechSynthesis is missing in WebView, _drainQueue must call __poaiPlayEdgeTts
    drain_idx = html.find("_drainQueue()")
    assert drain_idx > 0
    drain_slice = html[drain_idx : drain_idx + 2800]
    assert "window.__poaiPlayEdgeTts" in drain_slice

    # Clear console error reporting & NotAllowedError autoplay queue
    hook_idx = html.find('id="v1895-edge-tts-hook"')
    assert hook_idx > 0
    hook_slice = html[hook_idx:]
    assert "[EDGE-TTS ERROR]" in hook_slice
    assert "NotAllowedError" in hook_slice
    assert "_pendingAutoplayText" in hook_slice
    assert "Cannot fall back to Web Speech (no voices in WebView)" in hook_slice


def test_api_tts_endpoint_returns_mp3_and_error_json(tmp_path: Path) -> None:
    state = web_app.MobileAppState()
    handler_cls = web_app.make_handler(state)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        hdrs = {"X-Session-Token": state.session_token}
        # 1. Success -> 200 audio/mpeg
        with mock.patch.object(web_app, "_generate_edge_tts_mp3", return_value=b"ID3fake-mp3-bytes"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/api/tts?lang=th&gender=female&text=hello", headers=hdrs)
            resp = conn.getresponse()
            body = resp.read()
            assert resp.status == 200
            assert resp.getheader("Content-Type") == "audio/mpeg"
            assert body == b"ID3fake-mp3-bytes"
            conn.close()

        # 2. Empty text -> 400
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/tts?lang=th&gender=female&text=", headers=hdrs)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 400
        conn.close()

        # 3. Empty MP3 -> 503 with fallback JSON
        with mock.patch.object(web_app, "_generate_edge_tts_mp3", return_value=b""):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/api/tts?lang=th&gender=female&text=hello", headers=hdrs)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 503
            assert data["ok"] is False
            assert data["fallback"] == "web_speech"
            conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
