"""Tests for core.ui_theme (Modern Studio Dark theme & headless compatibility)."""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("PHOTO_ORGANIZER_HEADLESS", "1")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import ui_theme  # noqa: E402
from core.ui_backend import ctk  # noqa: E402


class TestUITheme(unittest.TestCase):
    def test_imports_ctk_only_from_core_ui_backend(self) -> None:
        theme_path = PROJECT_ROOT / "core" / "ui_theme.py"
        tree = ast.parse(theme_path.read_text(encoding="utf-8"))

        imported_modules: list[str] = []
        imported_from: list[tuple[str, list[str]]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported_from.append((node.module or "", [alias.name for alias in node.names]))

        self.assertNotIn("customtkinter", imported_modules)
        self.assertTrue(all(mod != "customtkinter" for mod, _ in imported_from))
        self.assertIn(("core.ui_backend", ["ctk"]), imported_from)

    def test_palette_colors_match_studio_dark_spec(self) -> None:
        self.assertEqual(ui_theme.COLORS["bg"], "#0D0F14")
        self.assertEqual(ui_theme.COLORS["card"], "#181C25")
        self.assertEqual(ui_theme.COLORS["border"], "#2A303D")
        self.assertEqual(ui_theme.COLORS["primary"], "#6366F1")
        self.assertEqual(ui_theme.COLORS["best_picks"], "#10B981")
        self.assertEqual(ui_theme.COLORS["review_sets"], "#3B82F6")
        self.assertEqual(ui_theme.COLORS["duplicates"], "#F59E0B")
        self.assertEqual(ui_theme.COLORS["blurry"], "#EF4444")

    def test_apply_studio_theme_and_font(self) -> None:
        root = ctk.CTk()
        ui_theme.apply_studio_theme()
        self.assertEqual(ctk.get_appearance_mode(), "Dark")

        ui_theme.apply_studio_theme(root)
        self.assertEqual(root.cget("fg_color"), "#0D0F14")

        regular = ui_theme.font(14, bold=False)
        bold = ui_theme.font(18, True)
        self.assertEqual(regular.size, 14)
        self.assertEqual(regular.weight, "normal")
        self.assertEqual(bold.size, 18)
        self.assertEqual(bold.weight, "bold")
        root.destroy()

    def test_create_card_variants(self) -> None:
        root = ctk.CTk()
        card_default = ui_theme.create_card(root)
        self.assertEqual(card_default.cget("fg_color"), "#181C25")
        self.assertEqual(card_default.cget("border_width"), 1)
        self.assertEqual(card_default.cget("border_color"), "#2A303D")
        self.assertEqual(card_default.cget("corner_radius"), 12)

        card_alt_no_border = ui_theme.create_card(root, corner_radius=16, alt=True, border=False)
        self.assertEqual(card_alt_no_border.cget("fg_color"), ui_theme.COLORS["card_alt"])
        self.assertEqual(card_alt_no_border.cget("border_width"), 0)
        self.assertEqual(card_alt_no_border.cget("corner_radius"), 16)
        root.destroy()

    def test_create_badge_tones_and_dynamic_update(self) -> None:
        root = ctk.CTk()
        expected = {
            "best": "#10B981",
            "review": "#3B82F6",
            "duplicates": "#F59E0B",
            "blurry": "#EF4444",
        }
        for tone, text_color in expected.items():
            badge = ui_theme.create_badge(root, text=f"Tag-{tone}", tone=tone)
            self.assertEqual(badge.cget("text"), f"Tag-{tone}")
            self.assertEqual(badge.cget("text_color"), text_color)

        badge = ui_theme.create_badge(root, "Initial", tone="neutral")
        badge.configure(text="Best Pick", tone="best")
        self.assertEqual(badge.cget("text"), "Best Pick")
        self.assertEqual(badge.cget("text_color"), "#10B981")
        root.destroy()


if __name__ == "__main__":
    unittest.main()
