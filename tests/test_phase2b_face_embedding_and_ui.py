"""Phase 2B unit tests: Left-panel Secretary cleanup, bubble auto-hide, and Face Embedding + cache.db."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.cache_manager import CacheManager
from core.face_embedder import cosine_similarity, extract_face_embeddings
from core.models import PhotoRecord
from core.smart_organizer import cluster_face_labels
import web_app


class TestPhase2BFaceEmbeddingAndUI(unittest.TestCase):
    def test_1_left_panel_secretary_removed_and_bubble_autohide(self) -> None:
        html = web_app.MOBILE_HTML
        # Left panel AI Secretary box must be removed
        self.assertNotIn('id="secSettingsBox"', html)
        self.assertNotIn('id="secCustomNameInput"', html)
        # Settings remain accessible in #secPersonalizeModal & #aiSecWidget
        self.assertIn('id="secPersonalizeModal"', html)
        self.assertIn('id="secAvatarFileInput"', html)
        self.assertIn('id="chkSecVoiceMute"', html)
        self.assertIn('id="btnOpenSpeechSettings"', html)
        # Welcome bubble auto-hides & closing personalize modal hides bubble
        self.assertIn("autoHideMs: 4200", html)
        self.assertIn("AiSecretary.hideBubble()", html)

    def test_2_cosine_similarity_and_clustering(self) -> None:
        v1 = np.ones(128, dtype=np.float32)
        v1 = v1 / np.linalg.norm(v1)
        v2 = np.zeros(128, dtype=np.float32)
        v2[0] = 1.0
        self.assertAlmostEqual(cosine_similarity(v1, v1), 1.0, places=4)
        self.assertLess(cosine_similarity(v1, v2), 0.2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "a.jpg"
            p2 = root / "b.jpg"
            p3 = root / "c.jpg"
            for p in (p1, p2, p3):
                p.write_bytes(b"fake")

            fake_vecs = {
                p1: [v1],
                p2: [v1 * 0.99],
                p3: [v2],
            }
            labels = cluster_face_labels(
                [{"path": p1}, {"path": p2}, {"path": p3}],
                descriptor_extractor=lambda path: fake_vecs[path],
            )
            import os
            k1 = os.path.normcase(os.path.abspath(str(p1)))
            k2 = os.path.normcase(os.path.abspath(str(p2)))
            k3 = os.path.normcase(os.path.abspath(str(p3)))
            self.assertEqual(labels[k1], ["Person_01"])
            self.assertEqual(labels[k2], ["Person_01"])
            self.assertEqual(labels[k3], ["Person_02"])

    def test_3_face_embedding_cache_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm = CacheManager(root / "cache.db")
            try:
                img_path = root / "portrait.jpg"
                img_path.write_bytes(b"not-a-real-jpeg")
                rec = PhotoRecord(
                    path=img_path,
                    captured_at=datetime(2026, 1, 5, 12, 0),
                    effective_sharpness=150.0,
                    faces_detected=1,
                )
                cm.save_blur_result(root, rec)
                vec = [round(1.0 / np.sqrt(128.0), 5)] * 128
                cm.save_face_embeddings(root, img_path, [vec])
                loaded = cm.get_face_embeddings(root, img_path)
                self.assertIsNotNone(loaded)
                self.assertEqual(len(loaded[0]), 128)

                # Cache hit returns ("cache")
                vecs, backend = extract_face_embeddings(img_path, cache_manager=cm, input_dir=root)
                self.assertEqual(backend, "cache")
                self.assertEqual(len(vecs), 1)
                self.assertEqual(vecs[0].shape[0], 128)

                # Unreadable image with forced fallback returns ([], "none") without crashing
                with patch("core.face_embedder._try_get_mediapipe_landmarker", return_value=None):
                    vecs2, backend2 = extract_face_embeddings(root / "missing.jpg")
                    self.assertEqual(vecs2, [])
                    self.assertEqual(backend2, "none")
            finally:
                cm.close()

    def test_4_empty_trash_clears_missing_files_and_updates_summary(self) -> None:
        import config
        from core.trash_manager import TrashManager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm = CacheManager(root / "cache.db")
            tm = TrashManager(cache_manager=cm, trash_dir=root / "_Trash_30Days")
            try:
                # Insert a trash record pointing to a missing/disconnected drive path (e.g. Z:\missing\DSCF2081.JPG)
                cm.insert_trash_item(
                    original_filename="DSCF2081.JPG",
                    original_path="Z:\\1\\DSCF2081.JPG",
                    trash_path="Z:\\1\\_Trash_30Days\\DSCF2081.JPG",
                    category=config.FOLDER_BLURRY_OR_CLOSED_EYES,
                    file_size=123456,
                    trashed_at="2026-12-01T10:00:00",
                    expires_at="2026-12-31T10:00:00",
                )
                self.assertEqual(tm.get_trash_summary().item_count, 1)

                res = tm.empty_trash()
                self.assertEqual(res.succeeded_count, 1)
                self.assertEqual(res.missing_count, 1)
                self.assertEqual(res.errors, [])
                self.assertEqual(tm.get_trash_summary().item_count, 0)

                # Also test existing file inside another folder's _Trash_30Days (cross-dir/portable exe scenario)
                alt_trash_dir = root / "other_loc" / "_Trash_30Days"
                alt_trash_dir.mkdir(parents=True, exist_ok=True)
                alt_file = alt_trash_dir / "DSCF2082.JPG"
                alt_file.write_bytes(b"img-bytes")
                cm.insert_trash_item(
                    original_filename="DSCF2082.JPG",
                    original_path="E:\\1\\DSCF2082.JPG",
                    trash_path=str(alt_file),
                    category=config.FOLDER_BLURRY_OR_CLOSED_EYES,
                    file_size=9,
                    trashed_at="2026-12-01T10:00:00",
                    expires_at="2026-12-31T10:00:00",
                )
                res2 = tm.empty_trash()
                self.assertEqual(res2.succeeded_count, 1)
                self.assertEqual(res2.errors, [])
                self.assertFalse(alt_file.exists())
                self.assertEqual(tm.get_trash_summary().item_count, 0)
            finally:
                cm.close()

        # Verify Trash i18n keys across all 8 languages and no hardcoded Thai confirm()
        html = web_app.MOBILE_HTML
        self.assertNotIn("confirm('ยืนยันล้างถังขยะทั้งหมดแบบถาวร?')", html)
        self.assertIn('id="trashConfirmModal"', html)
        for key in ("trash_summary_fmt:", "trash_days_left:", "trash_restore_btn:", "trash_empty_confirm_msg:"):
            self.assertGreaterEqual(html.count(key), 8, f"Expected {key} in all 8 languages")


if __name__ == "__main__":
    unittest.main()
