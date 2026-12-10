"""Tests for Real-time Gallery Review, 30-Day Trash Retention, Auto-Purge, Restore, and Zoom UI."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.pipeline import PhotoPipeline
from core.set_grouper import SigLIPSetGrouper
from core.trash_manager import TrashManager


def _make_sharp_image(seed: int, size: tuple[int, int] = (320, 240), shift_x: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((size[1], size[0], 3), (125, 130, 135), dtype=np.uint8)
    step = 24
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                c = tuple(int(v) for v in rng.integers(35, 225, size=3))
                cv2.rectangle(img, (x + shift_x, y), (x + step + shift_x, y + step), c, -1)
    cv2.putText(img, f"GAL-{seed}", (20 + shift_x, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    return img


def _save_jpg(bgr: np.ndarray, path: Path, dt: datetime) -> None:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    exif = pil_img.getexif()
    exif[306] = dt.strftime("%Y:%m:%d %H:%M:%S")
    exif[36867] = dt.strftime("%Y:%m:%d %H:%M:%S")
    pil_img.save(path, quality=95, exif=exif)


class TestGalleryAndTrashRetention(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_trash_test_"))
        self.input_dir = self.tmp_dir / "input"
        self.output_dir = self.tmp_dir / "output"
        self.trash_dir = self.tmp_dir / "_Trash_30Days"
        self.db_path = self.tmp_dir / "cache.db"
        self.input_dir.mkdir(parents=True, exist_ok=True)

        base_dt = datetime(2026, 10, 1, 10, 0, 0)
        a1 = _make_sharp_image(10, shift_x=0)
        a2 = np.clip(_make_sharp_image(11, shift_x=24).astype(np.float32) * 0.78, 0, 255).astype(np.uint8)
        blur1 = cv2.GaussianBlur(_make_sharp_image(20), (31, 31), 12.0)
        blur2 = cv2.GaussianBlur(_make_sharp_image(21), (31, 31), 12.0)

        self.p_best = self.input_dir / "best_a1.jpg"
        self.p_dup = self.input_dir / "dup_a1.jpg"
        self.p_rev = self.input_dir / "review_a2.jpg"
        self.p_blur1 = self.input_dir / "blurry_01.jpg"
        self.p_blur2 = self.input_dir / "blurry_02.jpg"

        _save_jpg(a1, self.p_best, base_dt)
        _save_jpg(a1.copy(), self.p_dup, base_dt + timedelta(seconds=1))
        _save_jpg(a2, self.p_rev, base_dt + timedelta(seconds=2))
        _save_jpg(blur1, self.p_blur1, base_dt + timedelta(seconds=3))
        _save_jpg(blur2, self.p_blur2, base_dt + timedelta(seconds=4))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _make_record(path: Path, category: str, sharpness: float = 200.0) -> PhotoRecord:
        st = path.stat()
        return PhotoRecord(
            path=path,
            captured_at=datetime(2026, 10, 1, 10, 0, 0),
            file_size=st.st_size,
            mtime_ns=st.st_mtime_ns,
            laplacian_var=sharpness,
            effective_sharpness=sharpness,
            category=category,
        )

    def test_move_to_30_day_trash_and_restore(self) -> None:
        rec1 = self._make_record(self.p_blur1, config.FOLDER_BLURRY_OR_CLOSED_EYES, 15.0)
        rec2 = self._make_record(self.p_blur2, config.FOLDER_BLURRY_OR_CLOSED_EYES, 18.0)

        with CacheManager(self.db_path) as cm:
            tm = TrashManager(cm, trash_dir=self.trash_dir, retention_days=30)
            now = datetime(2026, 10, 10, 12, 0, 0)

            move_res = tm.move_to_trash([rec1, rec2], now=now)
            self.assertEqual(move_res.succeeded_count, 2)
            self.assertGreater(move_res.bytes_affected, 0)
            self.assertFalse(self.p_blur1.exists())
            self.assertFalse(self.p_blur2.exists())

            items = tm.list_trash_items(now=now)
            self.assertEqual(len(items), 2)
            self.assertTrue(all(Path(i.trash_path).exists() for i in items))
            self.assertTrue(all(i.days_remaining == 30 for i in items))

            summary = tm.get_trash_summary(now=now)
            self.assertEqual(summary.item_count, 2)
            self.assertEqual(summary.min_days_remaining, 30)

            # Restore the first item back to its original path
            target_item = next(i for i in items if i.original_filename == "blurry_01.jpg")
            restore_res = tm.restore_items([target_item.trash_id])
            self.assertEqual(restore_res.succeeded_count, 1)
            self.assertTrue(self.p_blur1.exists())
            self.assertFalse(Path(target_item.trash_path).exists())
            self.assertEqual(len(tm.list_trash_items(now=now)), 1)

    def test_auto_purge_expired_over_30_days(self) -> None:
        rec_old = self._make_record(self.p_blur1, config.FOLDER_BLURRY_OR_CLOSED_EYES, 12.0)
        rec_recent = self._make_record(self.p_blur2, config.FOLDER_BLURRY_OR_CLOSED_EYES, 14.0)

        now = datetime(2026, 12, 10, 12, 0, 0)
        with CacheManager(self.db_path) as cm:
            tm = TrashManager(cm, trash_dir=self.trash_dir, retention_days=30)
            # Move rec_old 31 days ago (expired!) and rec_recent 10 days ago (20 days left)
            tm.move_to_trash([rec_old], now=now - timedelta(days=31))
            tm.move_to_trash([rec_recent], now=now - timedelta(days=10))

            before = tm.list_trash_items(now=now)
            self.assertEqual(len(before), 2)
            old_item = next(i for i in before if i.original_filename == "blurry_01.jpg")
            recent_item = next(i for i in before if i.original_filename == "blurry_02.jpg")
            self.assertEqual(old_item.days_remaining, 0)
            self.assertEqual(recent_item.days_remaining, 20)

            # Run auto-purge as done at startup
            purge_res = tm.purge_expired(now=now)
            self.assertEqual(purge_res.succeeded_count, 1)
            self.assertFalse(Path(old_item.trash_path).exists())
            self.assertTrue(Path(recent_item.trash_path).exists())

            after = tm.list_trash_items(now=now)
            self.assertEqual(len(after), 1)
            self.assertEqual(after[0].original_filename, "blurry_02.jpg")

    def test_delete_permanently_and_empty_trash(self) -> None:
        rec_del = self._make_record(self.p_dup, config.FOLDER_DUPLICATES, 250.0)
        rec_trash = self._make_record(self.p_blur1, config.FOLDER_BLURRY_OR_CLOSED_EYES, 10.0)

        with CacheManager(self.db_path) as cm:
            tm = TrashManager(cm, trash_dir=self.trash_dir, retention_days=30)
            del_res = tm.delete_permanently([rec_del])
            self.assertEqual(del_res.succeeded_count, 1)
            self.assertGreater(del_res.bytes_affected, 0)
            self.assertFalse(self.p_dup.exists())

            tm.move_to_trash([rec_trash])
            self.assertEqual(tm.get_trash_summary().item_count, 1)
            empty_res = tm.empty_trash()
            self.assertEqual(empty_res.succeeded_count, 1)
            self.assertEqual(tm.get_trash_summary().item_count, 0)
            self.assertEqual(len(list(self.trash_dir.glob("*.jpg"))), 0)

    def test_realtime_item_callback_in_pipeline(self) -> None:
        streamed: list[tuple[str, str]] = []

        def mock_embed(paths: list[Path]) -> np.ndarray:
            return np.asarray([[0.99, 0.14, 0.0, 0.0] for _ in paths], dtype=np.float32)

        with CacheManager(self.db_path) as cm:
            grouper = SigLIPSetGrouper(batch_size=1, embed_fn=mock_embed)
            pipeline = PhotoPipeline(cache_manager=cm, grouper=grouper)
            res = pipeline.run(
                input_dir=self.input_dir,
                output_dir=self.output_dir,
                mode="copy",
                item_callback=lambda rec: streamed.append((rec.category, rec.path.name)),
            )
            self.assertFalse(res.cancelled)
            seen_cats = {cat for cat, _ in streamed}
            self.assertIn(config.FOLDER_BLURRY_OR_CLOSED_EYES, seen_cats)
            self.assertIn(config.FOLDER_DUPLICATES, seen_cats)
            self.assertIn(config.FOLDER_BEST_PICKS, seen_cats)
            self.assertIn(config.FOLDER_REVIEW_SETS, seen_cats)

    def test_ui_realtime_gallery_checkboxes_zoom_trash_and_restore(self) -> None:
        import main as app_main

        app = app_main.PhotoOrganizerApp(cache_db_path=self.db_path, trash_dir=self.trash_dir)
        try:
            rec_blur1 = self._make_record(self.p_blur1, config.FOLDER_BLURRY_OR_CLOSED_EYES, 15.0)
            rec_blur2 = self._make_record(self.p_blur2, config.FOLDER_BLURRY_OR_CLOSED_EYES, 18.0)
            rec_dup = self._make_record(self.p_dup, config.FOLDER_DUPLICATES, 220.0)
            rec_rev = self._make_record(self.p_rev, config.FOLDER_REVIEW_SETS, 240.0)
            rec_best = self._make_record(self.p_best, config.FOLDER_BEST_PICKS, 350.0)

            for r in (rec_blur1, rec_blur2, rec_dup, rec_rev, rec_best):
                app.add_or_update_gallery_item(r)
            app.update_idletasks()

            # Blurry & Duplicates must be AUTO-CHECKED by default!
            app.switch_gallery_category(config.FOLDER_BLURRY_OR_CLOSED_EYES)
            self.assertEqual(len(app.get_checked_records_in_active_category()), 2)

            app.switch_gallery_category(config.FOLDER_DUPLICATES)
            self.assertEqual(len(app.get_checked_records_in_active_category()), 1)

            # Review Sets & Best Picks must default to UNCHECKED!
            app.switch_gallery_category(config.FOLDER_REVIEW_SETS)
            self.assertEqual(len(app.get_checked_records_in_active_category()), 0)

            app.switch_gallery_category(config.FOLDER_BEST_PICKS)
            self.assertEqual(len(app.get_checked_records_in_active_category()), 0)

            # Test Select All / Deselect All
            app.gallery_select_all()
            self.assertEqual(len(app.get_checked_records_in_active_category()), 1)
            app.gallery_deselect_all()
            self.assertEqual(len(app.get_checked_records_in_active_category()), 0)

            # Test Zoom Quick View opens cleanly
            zoom_dlg = app.open_zoom_quick_view()
            self.assertIsNotNone(zoom_dlg)
            zoom_dlg.update_idletasks()
            zoom_dlg.destroy()

            # Switch to Blurry tab, uncheck blur2 (keep it), move checked blur1 to 30-day Trash!
            app.switch_gallery_category(config.FOLDER_BLURRY_OR_CLOSED_EYES)
            app._on_card_checkbox_toggle(app._record_key(rec_blur2), False)
            self.assertEqual(len(app.get_checked_records_in_active_category()), 1)

            app.action_move_selected_to_trash()
            app.update_idletasks()
            self.assertFalse(self.p_blur1.exists())
            self.assertTrue(self.p_blur2.exists())
            self.assertIn("1 ไฟล์", app._btn_open_trash.cget("text"))
            self.assertIn("เหลือ 30 วัน", app._btn_open_trash.cget("text"))

            # Open TrashDialog, verify 1 item, then restore it
            trash_dlg = app.open_trash_dialog()
            trash_dlg.update_idletasks()
            self.assertEqual(len(trash_dlg._items), 1)
            restored = app._trash_manager.restore_items([trash_dlg._items[0].trash_id])
            self.assertEqual(restored.succeeded_count, 1)
            self.assertTrue(self.p_blur1.exists())
            trash_dlg.destroy()

            # Switch to Duplicates tab and permanently delete checked duplicate
            app.switch_gallery_category(config.FOLDER_DUPLICATES)
            app.action_delete_selected_permanently(skip_confirm=True)
            app.update_idletasks()
            self.assertFalse(self.p_dup.exists())
            self.assertEqual(len(app._gallery_items[config.FOLDER_DUPLICATES]), 0)
        finally:
            app._on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
