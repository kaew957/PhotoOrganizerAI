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


if __name__ == "__main__":
    unittest.main()
