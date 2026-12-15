"""Unit tests for Real-time Telemetry (Elapsed, Pause-aware EMA Speed, ETA, Finish Time) & Live Counters."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

import config
import web_app
from core.cache_manager import CacheManager
from core.models import TaskSelection
from core.pipeline import PhotoPipeline
from core.telemetry import ScanTelemetry, format_duration_short


def _create_sharp_image(path: Path, seed: int = 1) -> None:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, size=(240, 240, 3), dtype=np.uint8)
    # Draw crisp high-contrast geometric edges so Laplacian variance is very high
    for i in range(0, 240, 20):
        cv2.line(img, (i, 0), (i, 239), (255, 255, 255), 1)
        cv2.line(img, (0, i), (239, i), (0, 0, 0), 1)
    cv2.imwrite(str(path), img)


def _create_blurry_image(path: Path) -> None:
    img = np.full((240, 240, 3), 128, dtype=np.uint8)
    cv2.circle(img, (120, 120), 60, (135, 135, 135), -1)
    img = cv2.GaussianBlur(img, (51, 51), 25)
    cv2.imwrite(str(path), img)


class TestRealtimeTelemetryAndLiveCounters(unittest.TestCase):
    def test_1_telemetry_elapsed_pause_resume_and_ema_eta(self) -> None:
        clock = {"mono": 100.0, "wall": 1700000000.0}

        def advance(sec: float) -> None:
            clock["mono"] += sec
            clock["wall"] += sec

        tele = ScanTelemetry(
            ema_alpha=0.25,
            min_sample_interval=0.5,
            monotonic_fn=lambda: clock["mono"],
            wall_clock_fn=lambda: clock["wall"],
        )

        # Idle before start
        snap0 = tele.snapshot()
        self.assertFalse(snap0["has_data"])
        self.assertFalse(snap0["active"])

        # Start scanning 100 photos
        tele.start(total_items=100)
        advance(1.0)
        tele.update(progress=0.10, total_items=100)  # 10 photos in 1.0s => inst 10.0 pps
        s1 = tele.snapshot()
        self.assertTrue(s1["active"])
        self.assertTrue(s1["has_data"])
        self.assertAlmostEqual(s1["elapsed_sec"], 1.0, places=2)
        self.assertAlmostEqual(s1["speed_pps"], 10.0, places=2)
        self.assertAlmostEqual(s1["remaining_sec"], 9.0, places=2)
        self.assertAlmostEqual(s1["est_total_sec"], 10.0, places=2)
        self.assertAlmostEqual(s1["finish_timestamp"], clock["wall"] + 9.0, places=2)

        # Pause for 60 seconds: elapsed time & EMA speed must freeze!
        tele.pause()
        advance(60.0)
        sp = tele.snapshot()
        self.assertTrue(sp["paused"])
        self.assertAlmostEqual(sp["elapsed_sec"], 1.0, places=2)
        self.assertAlmostEqual(sp["speed_pps"], 10.0, places=2)

        # Resume and process 20 photos in 1.0s => inst 20.0 pps => EMA = 0.25*20 + 0.75*10 = 12.5 pps
        tele.resume()
        advance(1.0)
        tele.update(progress=0.30, total_items=100)
        s2 = tele.snapshot()
        self.assertFalse(s2["paused"])
        self.assertAlmostEqual(s2["elapsed_sec"], 2.0, places=2)
        self.assertAlmostEqual(s2["speed_pps"], 12.5, places=2)
        # 70 remaining / 12.5 = 5.6s
        self.assertAlmostEqual(s2["remaining_sec"], 5.6, places=2)
        self.assertAlmostEqual(s2["est_total_sec"], 7.6, places=2)

        # Finish at 100% after 3.0 more active seconds (total active = 5.0s, 100 photos => avg 20.0 pps)
        advance(3.0)
        tele.finish(total_items=100, cancelled=False)
        sf = tele.snapshot()
        self.assertTrue(sf["completed"])
        self.assertFalse(sf["active"])
        self.assertTrue(sf["has_data"])
        self.assertAlmostEqual(sf["elapsed_sec"], 5.0, places=2)
        self.assertAlmostEqual(sf["remaining_sec"], 0.0, places=2)
        self.assertAlmostEqual(sf["est_total_sec"], 5.0, places=2)
        self.assertAlmostEqual(sf["avg_speed_pps"], 20.0, places=2)
        self.assertAlmostEqual(sf["speed_pps"], 20.0, places=2)

        # Formatting helper sanity
        self.assertEqual(format_duration_short(135, lang="en"), "2m 15s")
        self.assertEqual(format_duration_short(135, lang="th"), "2 นาที 15 วิ")
        self.assertEqual(format_duration_short(None, lang="en"), "--")

    def test_2_pipeline_emits_live_incremental_counts_and_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()
            db_path = Path(tmp) / "cache.db"

            # Create 2 blurry images + 2 identical sharp duplicates + 1 distinct sharp image
            _create_blurry_image(in_dir / "blur_1.jpg")
            _create_blurry_image(in_dir / "blur_2.jpg")
            _create_sharp_image(in_dir / "sharp_a.jpg", seed=10)
            _create_sharp_image(in_dir / "sharp_a_dup.jpg", seed=10)
            _create_sharp_image(in_dir / "sharp_b.jpg", seed=99)

            cm = CacheManager(db_path=db_path)
            try:
                pipeline = PhotoPipeline(cache_manager=cm)

                live_count_events: list[tuple[int, int, int, int]] = []
                live_items: list[str] = []

                res = pipeline.run(
                    input_dir=in_dir,
                    output_dir=out_dir,
                    blur_threshold=100.0,
                    mode="inplace",
                    tasks=TaskSelection(run_blur=True, run_duplicates=True, run_grouping=False),
                    counts_callback=lambda b, r, d, bl: live_count_events.append((b, r, d, bl)),
                    item_callback=lambda rec: live_items.append(rec.category),
                )

                self.assertFalse(res.cancelled)
                self.assertEqual(res.total_scanned, 5)
                self.assertEqual(len(res.blurry_or_closed_eyes), 2)
                self.assertEqual(len(res.duplicates), 1)

                # Verify live incremental counts fired per-item (e.g. blurry incremented 1 -> 2 before dup)
                blurry_seq = [e[3] for e in live_count_events]
                self.assertIn(1, blurry_seq)
                self.assertIn(2, blurry_seq)
                self.assertLess(blurry_seq.index(1), blurry_seq.index(2))
                self.assertEqual(live_count_events[-1][2], 1)
                self.assertEqual(live_count_events[-1][3], 2)

                # Verify pipeline telemetry completed cleanly
                tele = pipeline.telemetry.snapshot()
                self.assertTrue(tele["completed"])
                self.assertEqual(tele["total_items"], 5)
                self.assertGreaterEqual(tele["elapsed_sec"], 0.0)
                self.assertEqual(tele["remaining_sec"], 0.0)
            finally:
                cm.close()

    def test_3_webapp_status_telemetry_i18n_and_android_parity(self) -> None:
        html = web_app.MOBILE_HTML
        # UI elements under Scan Progress
        for elem_id in (
            'id="scanTelemetryPanel"',
            'id="teleValElapsed"',
            'id="teleValRemaining"',
            'id="teleValTotal"',
            'id="teleValSpeed"',
            'id="teleSummaryTxt"',
            'function renderScanTelemetry(',
            'function scheduleNextPoll(',
        ):
            self.assertIn(elem_id, html, f"Missing {elem_id} in web_app.MOBILE_HTML")

        # All 8 languages in UI_I18N must include every new telemetry key
        required_keys = (
            "tele_elapsed",
            "tele_remaining",
            "tele_est_total",
            "tele_speed",
            "tele_avg_speed",
            "tele_pps",
            "tele_finish_at",
            "tele_total_prefix",
            "tele_done_summary",
            "tele_paused_tag",
            "tele_unit_h",
            "tele_unit_m",
            "tele_unit_s",
        )
        m = re.search(r"const UI_I18N = \{(.*?)^\};", html, re.S | re.M)
        self.assertIsNotNone(m, "UI_I18N block not found in MOBILE_HTML")
        ui_i18n_block = m.group(1)
        for lang in ("en", "th", "zh", "ja", "ko", "es", "fr", "de"):
            lm = re.search(rf"^\s*{lang}:\s*\{{(.*?)^\s*\}},?", ui_i18n_block, re.S | re.M)
            self.assertIsNotNone(lm, f"Language block '{lang}' missing in UI_I18N")
            lang_body = lm.group(1)
            for k in required_keys:
                self.assertIn(f"{k}:", lang_body, f"Missing i18n key '{k}' in language '{lang}'")

        # Verify MobileAppState exposes telemetry in get_status_payload()
        with tempfile.TemporaryDirectory() as tmp:
            state = web_app.MobileAppState(
                cache_db_path=Path(tmp) / "c.db",
                trash_dir=Path(tmp) / "t",
            )
            try:
                payload = state.get_status_payload()
                self.assertIn("telemetry", payload)
                self.assertIn("elapsed_sec", payload["telemetry"])
                self.assertIn("speed_pps", payload["telemetry"])
                self.assertIn("remaining_sec", payload["telemetry"])
                self.assertIn("est_total_sec", payload["telemetry"])
                self.assertIn("finish_timestamp", payload["telemetry"])
            finally:
                state.cache_manager.close()

        # Verify Android PhotoEngine.java has telemetry + live gallery_ver parity
        java_path = Path(config.BASE_DIR) / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "PhotoEngine.java"
        java_src = java_path.read_text(encoding="utf-8")
        self.assertIn("buildTelemetryJsonLocked", java_src)
        self.assertIn('out.put("telemetry"', java_src)
        self.assertIn('out.put("gallery_ver"', java_src)


if __name__ == "__main__":
    unittest.main()
