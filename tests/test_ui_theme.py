"""Tests for core.ui_theme (Modern Studio Dark theme & headless compatibility)."""

from __future__ import annotations

import ast
from datetime import datetime
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

os.environ.setdefault("PHOTO_ORGANIZER_HEADLESS", "1")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import ui_dialogs, ui_theme  # noqa: E402
from core.cache_manager import CacheManager  # noqa: E402
from core.models import ComparisonPair, PhotoRecord  # noqa: E402
from core.trash_manager import TrashManager  # noqa: E402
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
        self.assertIs(ui_theme.PALETTE, ui_theme.COLORS)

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


class TestUIDialogsThemeAndHeic(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_dialogs_test_"))
        self.img_path = self.tmp_dir / "sample.jpg"
        Image.new("RGB", (120, 90), color=(40, 120, 200)).save(self.img_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_dialogs_use_open_pil_image_and_ui_backend_and_ui_theme(self) -> None:
        source = (PROJECT_ROOT / "core" / "ui_dialogs.py").read_text(encoding="utf-8")
        self.assertNotIn("Image.open(", source)
        self.assertIn("from core.image_loader import open_pil_image", source)
        self.assertIn("from core.ui_backend import ctk, messagebox", source)
        self.assertIn("from core.ui_theme import PALETTE, create_badge, create_card, font", source)

    def test_image_zoom_dialog_opens_via_open_pil_image_and_styles_with_palette(self) -> None:
        root = ctk.CTk()
        rec = PhotoRecord(
            path=self.img_path,
            captured_at=datetime(2026, 12, 13, 12, 0, 0),
            category="1_Best_Picks",
            effective_sharpness=180.5,
            quality_score=88.0,
            file_size=self.img_path.stat().st_size,
        )
        toggled: list[tuple[str, bool]] = []
        with patch("core.ui_dialogs.open_pil_image", wraps=ui_dialogs.open_pil_image) as mock_open:
            dlg = ui_dialogs.ImageZoomDialog(
                master=root,
                records=[rec],
                start_index=0,
                is_selected_fn=lambda _r: False,
                toggle_select_fn=lambda r, val: toggled.append((r.path.name, val)),
            )
            self.assertEqual(mock_open.call_count, 1)
            self.assertEqual(dlg.cget("fg_color"), ui_theme.PALETTE["bg"])
            self.assertEqual(dlg._category_badge.cget("text"), "Best Pick")
            self.assertEqual(dlg._category_badge.cget("text_color"), ui_theme.PALETTE["best_picks"])
            self.assertIsNotNone(dlg._ctk_img)
            dlg._toggle_zoom_mode()
            self.assertEqual(dlg._zoom_mode, "100%")
            self.assertEqual(mock_open.call_count, 2)
            dlg._check_var.set(True)
            dlg._on_toggle_check()
            self.assertEqual(toggled, [("sample.jpg", True)])
            dlg.destroy()
        root.destroy()

    def test_trash_dialog_uses_open_pil_image_and_studio_theme(self) -> None:
        root = ctk.CTk()
        cache = CacheManager(db_path=self.tmp_dir / "cache.db")
        trash_mgr = TrashManager(cache, trash_dir=self.tmp_dir / "_Trash_30Days")
        rec = PhotoRecord(
            path=self.img_path,
            captured_at=datetime(2026, 12, 13, 12, 0, 0),
            category="4_Blurry_or_ClosedEyes",
            file_size=self.img_path.stat().st_size,
        )
        move_res = trash_mgr.move_to_trash([rec])
        self.assertEqual(move_res.succeeded_count, 1)

        with patch("core.ui_dialogs.open_pil_image", wraps=ui_dialogs.open_pil_image) as mock_open:
            dlg = ui_dialogs.TrashDialog(master=root, trash_manager=trash_mgr)
            self.assertEqual(mock_open.call_count, 1)
            self.assertEqual(dlg.cget("fg_color"), ui_theme.PALETTE["bg"])
            self.assertEqual(len(dlg._items), 1)
            self.assertEqual(len(dlg._thumb_refs), 1)
            dlg._select_all()
            self.assertTrue(all(v.get() for v in dlg._check_vars.values()))
            dlg._deselect_all()
            self.assertFalse(any(v.get() for v in dlg._check_vars.values()))
            dlg.destroy()
        cache.close()
        root.destroy()


class TestMainWindowStudioRedesign(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_main_ui_test_"))
        self.db_path = self.tmp_dir / "cache.db"
        self.trash_dir = self.tmp_dir / "_Trash_30Days"
        self.img_left = self.tmp_dir / "left.jpg"
        self.img_right = self.tmp_dir / "right.jpg"
        Image.new("RGB", (140, 100), color=(30, 180, 90)).save(self.img_left)
        Image.new("RGB", (140, 100), color=(180, 50, 50)).save(self.img_right)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_main_uses_ui_backend_ui_theme_and_open_pil_image(self) -> None:
        source = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("import customtkinter", source)
        self.assertNotIn("Image.open(", source)
        self.assertIn("from core.ui_backend import ctk, filedialog, messagebox, ttk", source)
        self.assertIn("from core.image_loader import open_pil_image", source)
        self.assertIn("apply_studio_theme", source)

    def test_modes_comparison_pairs_and_auto_pause_on_close(self) -> None:
        import main as app_main

        app = app_main.PhotoOrganizerApp(cache_db_path=self.db_path, trash_dir=self.trash_dir)
        try:
            self.assertEqual(app._mode_selector.cget("values"), ["copy", "move", "inplace"])
            self.assertEqual(app._blur_mode_selector.cget("values"), ["protect_bokeh", "strict", "shake_only"])

            rec_l = PhotoRecord(
                path=self.img_left,
                captured_at=datetime(2026, 12, 13, 12, 0, 0),
                category="1_Best_Picks",
                effective_sharpness=240.0,
                quality_score=92.0,
            )
            rec_r = PhotoRecord(
                path=self.img_right,
                captured_at=datetime(2026, 12, 13, 12, 0, 1),
                category="2_Review_Sets",
                effective_sharpness=180.0,
                quality_score=74.0,
            )
            pair = ComparisonPair(
                title="Set #001 Comparison",
                left_label="Best Pick",
                right_label="Review Set",
                left_photo=rec_l,
                right_photo=rec_r,
                similarity=0.94,
                note="Sharpest shot wins",
            )
            app.set_comparison_pairs([pair])
            self.assertIsNotNone(app._compare_left_img)
            self.assertIsNotNone(app._compare_right_img)
            self.assertIn("94.0%", app._compare_sim_badge.cget("text"))
            self.assertIn("Sharpest shot wins", app._cmp_note_label.cget("text"))

            # Verify counts_callback helper updates all 4 summary cards
            app._update_counts_ui(5, 3, 2, 1)
            self.assertEqual(app._count_vars[app_main.config.FOLDER_BEST_PICKS].get(), "5")
            self.assertEqual(app._count_vars[app_main.config.FOLDER_REVIEW_SETS].get(), "3")
            self.assertEqual(app._count_vars[app_main.config.FOLDER_DUPLICATES].get(), "2")
            self.assertEqual(app._count_vars[app_main.config.FOLDER_BLURRY_OR_CLOSED_EYES].get(), "1")

            # Verify top-bar Open Output button syncs with _output_var
            self.assertEqual(app._btn_top_open_output.cget("state"), "disabled")
            app._output_var.set(str(self.tmp_dir))
            self.assertEqual(app._btn_top_open_output.cget("state"), "normal")
            self.assertEqual(app._btn_open_output.cget("state"), "normal")

            # Verify closing while running calls pipeline.pause() automatically
            app._run_state = "running"
            with patch.object(app._pipeline, "pause", wraps=app._pipeline.pause) as mock_pause:
                app._on_close()
                mock_pause.assert_called_once()
        except Exception:
            app._on_close()
            raise


if __name__ == "__main__":
    unittest.main()
