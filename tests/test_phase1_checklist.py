"""Phase 1 Checklist Unit Tests (Thread Safety, Cross-FS Move, Timeouts, Alias Norm, Neural TTS, Locales)."""

from __future__ import annotations

import errno
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import smart_search_helper
from core import smart_organizer


class TestPhase1ThreadSafety(unittest.TestCase):
    def test_safe_after_ui_skips_when_closing_or_destroyed(self) -> None:
        import main

        called = []
        fake = SimpleNamespace(
            _closing=False,
            winfo_exists=lambda: True,
            after=lambda _ms, fn: fn(),
        )
        fake._is_ui_alive = lambda: main.PhotoOrganizerApp._is_ui_alive(fake)
        main.PhotoOrganizerApp._safe_after_ui(fake, lambda: called.append("ok"))
        self.assertEqual(called, ["ok"])

        # When _closing is True, callback must NOT be scheduled or executed
        fake._closing = True
        main.PhotoOrganizerApp._safe_after_ui(fake, lambda: called.append("should_not_run"))
        self.assertEqual(called, ["ok"])

        # When winfo_exists raises RuntimeError/TclError, _safe_after_ui must not crash
        fake._closing = False
        fake.winfo_exists = MagicMock(side_effect=RuntimeError("window destroyed"))
        main.PhotoOrganizerApp._safe_after_ui(fake, lambda: called.append("nope"))
        self.assertEqual(called, ["ok"])

    def test_safe_after_ui_guards_mid_flight_close(self) -> None:
        import main

        scheduled = []
        called = []
        fake = SimpleNamespace(
            _closing=False,
            winfo_exists=lambda: True,
            after=lambda _ms, fn: scheduled.append(fn),
        )
        fake._is_ui_alive = lambda: main.PhotoOrganizerApp._is_ui_alive(fake)
        main.PhotoOrganizerApp._safe_after_ui(fake, lambda: called.append("ran"))
        self.assertEqual(len(scheduled), 1)

        # Simulate user closing window before Tk runs the queued callback
        fake._closing = True
        scheduled[0]()
        self.assertEqual(called, [])


class TestPhase1CrossFilesystemMove(unittest.TestCase):
    def test_safe_move_file_normal_and_cross_device_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src" / "photo.jpg"
            dst = root / "dst" / "photo.jpg"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(b"JPEGDATA1234567890")

            # Force EXDEV on shutil.move so fallback copy2 + verify + remove runs
            with patch("core.smart_organizer.shutil.move", side_effect=OSError(errno.EXDEV, "Cross-device link")):
                out = smart_organizer.safe_move_file(src, dst)

            self.assertEqual(out, dst)
            self.assertFalse(src.exists())
            self.assertTrue(dst.is_file())
            self.assertEqual(dst.read_bytes(), b"JPEGDATA1234567890")

    def test_safe_move_file_keeps_source_if_verify_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.jpg"
            dst = root / "dst.jpg"
            src.write_bytes(b"ORIGINAL_BYTES_12345")

            def corrupt_copy2(_s: str, d: str) -> None:
                Path(d).write_bytes(b"SHORT")

            with patch("core.smart_organizer.shutil.move", side_effect=OSError(errno.EXDEV, "Cross-device")), \
                 patch("core.smart_organizer.shutil.copy2", side_effect=corrupt_copy2):
                with self.assertRaises(OSError):
                    smart_organizer.safe_move_file(src, dst)

            self.assertTrue(src.is_file())
            self.assertFalse(dst.exists())


class TestPhase1NetworkTimeouts(unittest.TestCase):
    def test_nominatim_timeout_6s_and_silent_fallback(self) -> None:
        seen_timeouts = []

        def fake_urlopen(_req, timeout=None):
            seen_timeouts.append(timeout)
            raise TimeoutError("timed out")

        with patch("core.smart_organizer.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("core.smart_organizer.time.sleep"):
            loc = smart_organizer.reverse_geocode_location(13.7563, 100.5018, allow_network=True)
            loc_ocean = smart_organizer.reverse_geocode_location(0.0, 0.0, allow_network=True)

        self.assertNotEqual(loc, smart_organizer.DEFAULT_UNKNOWN_LOCATION)
        self.assertFalse(loc.upper().startswith("GPS "))
        self.assertEqual(loc_ocean, smart_organizer.DEFAULT_UNKNOWN_LOCATION)
        self.assertEqual(seen_timeouts, [6.0, 6.0, 6.0, 6.0])

    def test_online_translate_fallback_timeout_and_silent_failure(self) -> None:
        seen_timeouts = []

        def fake_urlopen(_req, timeout=None):
            seen_timeouts.append(timeout)
            raise TimeoutError("network unreachable")

        with patch("smart_search_helper.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("smart_search_helper.time.sleep"):
            res = smart_search_helper.online_translate_fallback("ภูเขาไฟ")

        self.assertEqual(res, "")
        self.assertEqual(seen_timeouts, [6.0, 6.0])


class TestPhase1AliasNormalization(unittest.TestCase):
    def test_norm_handles_spaces_zero_width_and_special_chars(self) -> None:
        self.assertEqual(smart_search_helper._norm("  Jim-Thompson!!  "), "jim thompson")
        self.assertEqual(smart_search_helper._norm("tsim_sha.tsui"), "tsim sha tsui")
        self.assertEqual(smart_search_helper._norm("บาง\u200bปู..."), "บางปู")
        self.assertEqual(smart_search_helper._norm("  เซ็นทรัล - เวิลด์ (CTW) "), "เซ็นทรัล เวิลด์ ctw")

    def test_cross_language_alias_matching_with_special_chars(self) -> None:
        for query, expected in [
            ("  จิม - ทอมป์สัน!!  ", "jim thompson"),
            ("tsim-sha-tsui", "จิมซาจุ่ย"),
            ("Central_World", "เซ็นทรัลเวิลด์"),
            ("บาง\u200bปู...", "bangpoo"),
            ("Samut.Prakan", "สมุทรปราการ"),
            ("โคราช!!", "nakhon ratchasima"),
        ]:
            with self.subTest(query=query):
                cands = smart_search_helper.generate_candidate_queries(query, allow_online=False)
                self.assertIn(expected, cands)


class TestPhase1NeuralTTSLocalesAndDefaultName(unittest.TestCase):
    def test_voice_map_and_resolve_tts_voice(self) -> None:
        import web_app

        expected_langs = {"th", "en", "zh", "ja", "ko", "es", "fr", "de"}
        self.assertEqual(set(web_app.VOICE_MAP.keys()), expected_langs)
        self.assertEqual(web_app._resolve_tts_voice("th", "female")[1], "th-TH-PremwadeeNeural")
        self.assertEqual(web_app._resolve_tts_voice("th", "male")[1], "th-TH-NiwatNeural")
        self.assertEqual(web_app._resolve_tts_voice("ja-JP", "male")[1], "ja-JP-KeitaNeural")
        self.assertEqual(web_app._resolve_tts_voice("de", "female")[1], "de-DE-KatjaNeural")
        self.assertEqual(web_app._resolve_tts_voice("unknown", "female")[1], "en-US-AriaNeural")

    def test_load_external_locales_and_inject_html(self) -> None:
        import web_app

        with tempfile.TemporaryDirectory() as tmp:
            loc_dir = Path(tmp) / "locales"
            loc_dir.mkdir(parents=True, exist_ok=True)
            (loc_dir / "vi.json").write_text(
                json.dumps({"_label": "🇻🇳 Tiếng Việt", "btn_start": "Bắt đầu"}),
                encoding="utf-8",
            )
            loaded = web_app._load_external_locales(loc_dir)
            self.assertIn("vi", loaded)
            self.assertEqual(loaded["vi"]["btn_start"], "Bắt đầu")

        with patch("web_app._load_external_locales", return_value={"vi": {"btn_start": "Bắt đầu"}}):
            html = web_app._render_mobile_html()
        self.assertIn("Bắt đầu", html)
        self.assertNotIn("Kantida", html)
        self.assertNotIn("กานต์ธิดา", html)


if __name__ == "__main__":
    unittest.main()
