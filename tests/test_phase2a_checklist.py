"""Phase 2A Checklist unit & integration tests."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from core.blur_detector import evaluate_eye_state
from core.models import PhotoRecord
from core.smart_organizer import (
    build_finalize_plan,
    execute_finalize_plan,
    load_last_organize_transaction,
    undo_organize_transaction,
)
import web_app


class TestPhase2AChecklist(unittest.TestCase):
    def test_1_unified_ai_secretary_ui_and_i18n(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn('id="topSearchInput"', html)
        self.assertIn('id="btnTopOpenSecChat"', html)
        # Duplicate secretary search box inside floating bubble must be removed
        self.assertNotIn('id="aiSecSearchBox"', html)
        self.assertNotIn('id="aiSecSearchInput"', html)
        self.assertIn("return submitTopSearch(overrideQuery);", html)

        for lang in ("en", "th", "zh", "ja", "ko", "es", "fr", "de"):
            self.assertIn(f"  {lang}: {{", html)

    def test_2_feedback_modal_and_i18n_keys(self) -> None:
        html = web_app.MOBILE_HTML
        self.assertIn('id="btnTopFeedback"', html)
        self.assertIn('id="feedbackModal"', html)
        self.assertIn("function openFeedbackModal()", html)
        self.assertIn("function copyFeedbackReport()", html)
        self.assertIn("function saveFeedbackReport()", html)
        self.assertIn("/api/feedback/save", html)

        # Verify all 8 languages have feedback + scoring + conflict i18n keys
        for key in (
            "feedback_btn:",
            "fb_modal_title:",
            "fb_copy_btn:",
            "fb_save_btn:",
            "score_sharpness:",
            "score_squint_smile:",
            "score_exposure:",
            "fin_conflicts_title:",
            "fin_undo_last:",
        ):
            self.assertGreaterEqual(
                html.count(key),
                8,
                f"Expected key {key} in all 8 UI_I18N languages",
            )

    def test_3_squint_smile_distinction_and_transparent_scoring(self) -> None:
        # Open eyes
        closed, squint = evaluate_eye_state(blink_score=0.15, smile_score=0.10)
        self.assertFalse(closed)
        self.assertFalse(squint)

        # Neutral closed eyes -> flagged closed
        closed, squint = evaluate_eye_state(blink_score=0.72, smile_score=0.05)
        self.assertTrue(closed)
        self.assertFalse(squint)

        # Smiling squint ("ยิ้มตาหยี") -> NOT flagged closed, marked as smiling_squint
        closed, squint = evaluate_eye_state(
            blink_score=0.70,
            smile_score=0.72,
            eye_squint_score=0.45,
        )
        self.assertFalse(closed)
        self.assertTrue(squint)

        # Tight shut eyes without squint even if smiling -> still closed
        closed, squint = evaluate_eye_state(
            blink_score=0.95,
            smile_score=0.50,
            eye_squint_score=0.10,
            cheek_squint_score=0.10,
        )
        self.assertTrue(closed)
        self.assertFalse(squint)

        # Transparent score breakdown in _record_to_dict
        rec = PhotoRecord(
            path=Path("C:/tmp/smile_test.jpg"),
            captured_at=datetime(2026, 1, 1, 12, 0),
            effective_sharpness=210.5,
            center_sharpness=205.0,
            border_sharpness=45.0,
            faces_detected=1,
            eyes_closed=False,
            eye_blink_score=0.65,
            smile_score=0.78,
            is_smiling_squint=True,
            exposure_score=0.82,
            contrast_score=0.74,
            quality_score=88.5,
            category=config.FOLDER_BEST_PICKS,
            recommend_note="Best Pick (Sharp + Smiling)",
        )
        d = web_app._record_to_dict(rec)
        self.assertIn("score_breakdown", d)
        bd = d["score_breakdown"]
        self.assertEqual(bd["eye_status"], "smiling_squint")
        self.assertAlmostEqual(bd["smile_pct"], 78.0, places=1)
        self.assertAlmostEqual(bd["exposure_pct"], 82.0, places=1)
        self.assertIn("Best Pick", bd["decision_reason"])
        self.assertIn('id="zoomScoreBreakdown"', web_app.MOBILE_HTML)

    def test_4_conflict_preview_and_transaction_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "Output"
            best_dir = out_dir / config.FOLDER_BEST_PICKS
            best_dir.mkdir(parents=True, exist_ok=True)
            target_dir = root / "Sorted"
            target_dir.mkdir(parents=True, exist_ok=True)

            # Create a source file and an existing file with the same name at destination -> conflict!
            src_file = best_dir / "IMG_001.jpg"
            src_file.write_bytes(b"new-photo-bytes")
            (target_dir / config.FOLDER_BEST_PICKS).mkdir(parents=True, exist_ok=True)
            (target_dir / config.FOLDER_BEST_PICKS / "IMG_001.jpg").write_bytes(b"existing-photo")

            plan = build_finalize_plan(
                output_roots=[out_dir],
                dest_to_orig={},
                fallback_input=root,
                strategy="split_new_folder",
                split_categories=[config.FOLDER_BEST_PICKS],
                target_new_folder=str(target_dir),
                use_date=False,
                use_location=False,
                use_person=False,
                file_action="move",
            )
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["conflict_count"], 1)
            self.assertEqual(len(plan["conflicts"]), 1)
            self.assertNotEqual(plan["conflicts"][0]["resolved_name"], "IMG_001.jpg")

            tx_path = root / "tx.json"
            exec_res = execute_finalize_plan(plan, tx_log_path=tx_path)
            self.assertTrue(exec_res["ok"])
            self.assertEqual(exec_res["moved"], 1)
            self.assertTrue(exec_res["undo_available"])
            self.assertFalse(src_file.exists())

            loaded_tx = load_last_organize_transaction(tx_log_path=tx_path)
            self.assertIsNotNone(loaded_tx)
            self.assertEqual(len(loaded_tx["ops"]), 1)

            # Undo restores file back to src_file and clears tx log
            undo_res = undo_organize_transaction(loaded_tx, tx_log_path=tx_path)
            self.assertTrue(undo_res["ok"])
            self.assertEqual(undo_res["restored"], 1)
            self.assertTrue(src_file.exists())
            self.assertIsNone(load_last_organize_transaction(tx_log_path=tx_path))


if __name__ == "__main__":
    unittest.main()
