"""End-to-end verification tests for PhotoOrganizerAI pipeline."""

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
from core.best_picker import pick_best_in_sets
from core.blur_detector import BlurAndEyeDetector
from core.file_manager import organize_files
from core.models import PipelineResult
from core.scanner import scan_photos
from core.set_grouper import SigLIPSetGrouper, find_duplicates_phash


def _make_sharp_image(seed: int, size: tuple[int, int] = (400, 300), shift_x: int = 0) -> np.ndarray:
    """Create a synthetic textured image with strong crisp edges."""
    rng = np.random.default_rng(seed)
    img = np.full((size[1], size[0], 3), (120, 130, 140), dtype=np.uint8)
    # Checkerboard & sharp geometric shapes for high Laplacian variance
    step = 24
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step)) % 2 == 0:
                c = tuple(int(v) for v in rng.integers(40, 220, size=3))
                cv2.rectangle(img, (x + shift_x, y), (x + step + shift_x, y + step), c, -1)
    cv2.putText(img, f"SHARP-{seed}", (30 + shift_x, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    return img


def _save_with_exif(bgr: np.ndarray, path: Path, dt: datetime | None = None) -> None:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    if dt is not None and path.suffix.lower() in (".jpg", ".jpeg"):
        exif = pil_img.getexif()
        exif[306] = dt.strftime("%Y:%m:%d %H:%M:%S")
        exif[36867] = dt.strftime("%Y:%m:%d %H:%M:%S")
        pil_img.save(path, quality=95, exif=exif)
    else:
        pil_img.save(path)


class TestPhotoOrganizerPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="photo_org_test_"))
        self.input_dir = self.tmp_dir / "input"
        self.output_dir = self.tmp_dir / "output"
        self.input_dir.mkdir(parents=True, exist_ok=True)

        base_dt = datetime(2026, 6, 15, 10, 0, 0)

        # 1. Burst Set A (3 sharp shots within 4 seconds, shifted enough to not be exact pHash duplicates)
        shot_a1 = _make_sharp_image(seed=10, shift_x=0)
        shot_a2 = _make_sharp_image(seed=11, shift_x=25)  # sharp alternative in same burst
        # Darken shot_a2 slightly so shot_a1 wins exposure/sharpness scoring
        shot_a2 = np.clip(shot_a2.astype(np.float32) * 0.72, 0, 255).astype(np.uint8)
        shot_a3 = _make_sharp_image(seed=12, shift_x=48)
        shot_a3 = np.clip(shot_a3.astype(np.float32) * 0.85, 0, 255).astype(np.uint8)

        # 2. Exact Duplicate of shot_a1
        shot_a1_dup = shot_a1.copy()

        # 3. Blurry photo (heavy Gaussian blur)
        shot_blurry = cv2.GaussianBlur(_make_sharp_image(seed=20), (31, 31), 12.0)

        # 4. Separate Set B (taken 60 seconds later, different scene)
        shot_b1 = _make_sharp_image(seed=99, shift_x=0)

        _save_with_exif(shot_a1, self.input_dir / "burst_a1.jpg", base_dt)
        _save_with_exif(shot_a1_dup, self.input_dir / "burst_a1_dup.jpg", base_dt + timedelta(seconds=1))
        _save_with_exif(shot_a2, self.input_dir / "burst_a2.jpg", base_dt + timedelta(seconds=2))
        _save_with_exif(shot_a3, self.input_dir / "burst_a3.jpg", base_dt + timedelta(seconds=4))
        _save_with_exif(shot_blurry, self.input_dir / "blurry_shot.jpg", base_dt + timedelta(seconds=6))
        _save_with_exif(shot_b1, self.input_dir / "scene_b1.jpg", base_dt + timedelta(seconds=60))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_full_pipeline_copy_mode(self) -> None:
        # 1. Scan
        records = scan_photos(self.input_dir, self.output_dir)
        self.assertEqual(len(records), 6)
        self.assertEqual(records[0].path.name, "burst_a1.jpg")
        self.assertEqual(records[0].timestamp_source, "exif")
        self.assertEqual(records[-1].path.name, "scene_b1.jpg")

        # 2. Blur & Eye detection
        with BlurAndEyeDetector(blur_threshold=config.DEFAULT_BLUR_THRESHOLD) as detector:
            valid, blurry = detector.analyze_batch(records)

        blurry_names = {r.path.name for r in blurry}
        self.assertIn("blurry_shot.jpg", blurry_names)
        self.assertEqual(len(blurry), 1)
        self.assertEqual(len(valid), 5)

        # 3. Duplicate detection (pHash)
        unique, duplicates = find_duplicates_phash(valid, max_distance=config.PHASH_MAX_DISTANCE)
        self.assertGreaterEqual(len(duplicates), 1)

        # 4. Set grouping using deterministic embeddings simulating SigLIP similarity
        def mock_embed(paths: list[Path]) -> np.ndarray:
            vecs = []
            for p in paths:
                if p.name.startswith("burst_a"):
                    vecs.append([0.99, 0.14, 0.0, 0.0])
                else:
                    vecs.append([0.0, 0.0, 0.99, 0.14])
            return np.asarray(vecs, dtype=np.float32)

        grouper = SigLIPSetGrouper(
            similarity_threshold=config.SIMILARITY_THRESHOLD,
            max_time_gap_seconds=config.MAX_TIME_GAP_SECONDS,
            embed_fn=mock_embed,
        )
        sets = grouper.group_into_sets(unique)
        # Should form 2 sets: Burst A and Scene B
        self.assertEqual(len(sets), 2)

        # 5. Best picker
        best_picks, review_sets, pairs = pick_best_in_sets(sets, duplicates, blurry)
        self.assertEqual(len(best_picks), 2)
        self.assertGreaterEqual(len(pairs), 1)

        # 6. File manager (Copy mode)
        result = PipelineResult(
            total_scanned=len(records),
            best_picks=best_picks,
            review_sets=review_sets,
            duplicates=duplicates,
            blurry_or_closed_eyes=blurry,
            sets=sets,
            comparison_pairs=pairs,
        )
        organize_files(result, self.output_dir, mode="copy")
        self.assertEqual(len(result.errors), 0)

        for folder in config.OUTPUT_FOLDERS:
            self.assertTrue((self.output_dir / folder).is_dir(), f"Missing output folder: {folder}")

        self.assertEqual(len(list((self.output_dir / config.FOLDER_BEST_PICKS).glob("*.jpg"))), 2)
        self.assertEqual(len(list((self.output_dir / config.FOLDER_REVIEW_SETS).rglob("*.jpg"))), len(review_sets))
        self.assertGreaterEqual(len(review_sets), 1)
        self.assertEqual(len(list((self.output_dir / config.FOLDER_DUPLICATES).glob("*.jpg"))), len(duplicates))
        self.assertEqual(len(list((self.output_dir / config.FOLDER_BLURRY_OR_CLOSED_EYES).glob("*.jpg"))), 1)
        # Originals still intact in copy mode
        self.assertEqual(len(list(self.input_dir.glob("*.jpg"))), 6)

    def test_file_manager_move_mode(self) -> None:
        records = scan_photos(self.input_dir, self.output_dir)
        result = PipelineResult(
            total_scanned=len(records),
            best_picks=records[:2],
            review_sets=records[2:4],
            duplicates=records[4:5],
            blurry_or_closed_eyes=records[5:6],
        )
        organize_files(result, self.output_dir, mode="move")
        self.assertEqual(len(result.errors), 0)
        # Input directory should now be empty after Move
        self.assertEqual(len(list(self.input_dir.glob("*.jpg"))), 0)
        moved_total = sum(len(list((self.output_dir / f).rglob("*.jpg"))) for f in config.OUTPUT_FOLDERS)
        self.assertEqual(moved_total, 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
