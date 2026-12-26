"""Unit tests for v1.8.0.93 mobile/PWA UI fixes and install.ps1 comment header."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import web_app


ROOT = Path(__file__).resolve().parent.parent


class TestV18093MobileUIFixes(unittest.TestCase):
    def test_floating_secretary_removed_only_search_bar_remains(self) -> None:
        html = web_app.MOBILE_HTML
        for removed in (
            'id="aiSecWidget"',
            'id="btnSecMuteFab"',
            'id="btnSecMic"',
            'id="btnSecMuteBubble"',
            'id="btnSecMuteTop"',
            'id="btnSecToggle"',
        ):
            self.assertNotIn(removed, html)
        self.assertIn('id="btnTopOpenSecChat"', html)
        self.assertIn('id="btnTopSearchMic"', html)

    def test_bottom_nav_hidden_in_overlays_and_safe_padding(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn("body:has(.modal.open) .bottom-nav", html)
        self.assertIn("body:has(#galActionBar.show) .bottom-nav", html)
        self.assertIn("padding-bottom: calc(max(132px, 8.2rem) + env(safe-area-inset-bottom, 0px));", html)
        self.assertIn("z-index: 75;", html)

    def test_collection_i18n_keys_mapped_inline_and_in_locales(self) -> None:
        keys = [
            "col_albums_title",
            "col_photos_unit",
            "col_pinned_title",
            "col_refresh_idx_btn",
            "col_sub_pinned_tpl",
            "col_sub_ondevice_tpl",
            "col_sub_places_tpl",
            "col_sub_albums_tpl",
        ]
        html = web_app.MOBILE_HTML
        for key in keys:
            self.assertGreaterEqual(html.count(f"{key}:"), 2, f"{key} must be mapped in both en and th UI_I18N")

        for lang in ("en", "th"):
            data = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
            for key in keys:
                self.assertIn(key, data)
                self.assertTrue(str(data[key]).strip())

    def test_install_ps1_top_comment_uses_hash(self) -> None:
        lines = (ROOT / "install.ps1").read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("#"), "install.ps1 line 1 must start with #")
        for line in lines[:8]:
            self.assertTrue(line.startswith("#"), f"Expected # comment on line: {line!r}")


if __name__ == "__main__":
    unittest.main()
