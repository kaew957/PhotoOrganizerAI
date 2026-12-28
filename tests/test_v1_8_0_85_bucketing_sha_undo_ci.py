"""Tests & benchmarks for v1.8.0.85:
1. Exact Aspect-Ratio Bucketing Recall across bucket boundaries
2. O(N) SHA-256 Hash Grouping for large same-size file groups
3. Safe Undo Collision Handling (_restored suffix + verified copy-before-delete)
4. 32-bit / Python 3.8-3.9 64-bit pHash compatibility (Issue #22)
5. Android parity & v1.8.0.85 version checks
"""

from __future__ import annotations

import math
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

import config
from core import set_grouper
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.set_grouper import (
    _aspect_ratio_bucket,
    _aspect_ratios_close,
    _parse_phash_hex,
    find_duplicates_phash,
)
from core.trash_manager import TrashManager, safe_restore_move
import web_app


def _make_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (96, 72)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    img.save(path, format="JPEG", quality=92)
    return path


class TestAspectRatioBucketingExactRecall(unittest.TestCase):
    def test_boundary_pairs_always_within_adjacent_buckets(self) -> None:
        """Every pair passing _aspect_ratios_close() must land in bin-1..bin+1 (never 2 bins apart)."""
        base_dt = datetime(2026, 12, 16, 12, 0, 0)
        max_diff = config.DUPLICATE_MAX_ASPECT_RATIO_DIFF  # 0.06
        # Sweep aspect ratios densely around bucket boundaries
        for k in range(-25, 26):
            # Test just below and just above boundary ratios
            ar1 = math.exp(k * 0.059)
            # Maximum ratio that still passes _aspect_ratios_close even after integer pixel rounding
            ar2 = ar1 / (1.0 - max_diff + 1e-4)
            w1, h1 = int(round(ar1 * 100000)), 100000
            w2, h2 = int(round(ar2 * 100000)), 100000
            r1 = PhotoRecord(path=Path("a.jpg"), captured_at=base_dt, width=w1, height=h1)
            r2 = PhotoRecord(path=Path("b.jpg"), captured_at=base_dt, width=w2, height=h2)
            self.assertTrue(_aspect_ratios_close(r1, r2, max_diff=max_diff))
            b1 = _aspect_ratio_bucket(r1, max_diff=max_diff)
            b2 = _aspect_ratio_bucket(r2, max_diff=max_diff)
            self.assertIsNotNone(b1)
            self.assertIsNotNone(b2)
            self.assertLessEqual(
                abs(b1 - b2),
                1,
                f"Boundary pair ({w1}x{h1} vs {w2}x{h2}) fell into non-adjacent bins {b1} vs {b2}",
            )

    def test_find_duplicates_detects_near_duplicate_across_ar_bucket_boundary(self) -> None:
        """Near-duplicate right at the aspect-ratio tolerance boundary must be found via adjacent buckets."""
        base_dt = datetime(2026, 12, 16, 12, 0, 0)
        d = config.DUPLICATE_MAX_ASPECT_RATIO_DIFF
        # Construct a pair whose bins differ by 1 right at the boundary
        ar1 = 1.3333
        ar2 = ar1 / (1.0 - d + 1e-5)
        p1 = Path("boundary_orig.jpg")
        p2 = Path("boundary_dup.jpg")
        r1 = PhotoRecord(
            path=p1,
            captured_at=base_dt,
            width=int(round(ar1 * 10000)),
            height=10000,
            file_size=123456,
            mtime_ns=1_700_000_001,
            effective_sharpness=150.0,
        )
        r2 = PhotoRecord(
            path=p2,
            captured_at=base_dt + timedelta(seconds=1),
            width=int(round(ar2 * 10000)),
            height=10000,
            file_size=123999,
            mtime_ns=1_700_000_002,
            effective_sharpness=110.0,
        )
        self.assertTrue(_aspect_ratios_close(r1, r2))

        base_hash = 0xA1B2C3D4E5F60718
        dup_hash = base_hash ^ 0x0000000000000005  # Hamming distance 2
        cached = {str(p1): f"{base_hash:016x}", str(p2): f"{dup_hash:016x}"}

        class _MockCache:
            def get_cached_photo_row(self, _in_dir, path, _sz, _mt):
                hx = cached.get(str(path))
                return {"phash": hx} if hx else None

            def save_phash(self, _in_dir, _rec):
                pass

        unit_vec = np.ones(112, dtype=np.float32)
        unit_vec /= float(np.linalg.norm(unit_vec))

        with patch("core.set_grouper._extract_lite_visual_embedding", return_value=unit_vec):
            uniq, dups = find_duplicates_phash(
                [r1, r2],
                max_distance=3,
                similarity_threshold=0.96,
                cache_manager=_MockCache(),
                input_dir=Path("."),
            )
        self.assertEqual(len(dups), 1)
        self.assertEqual(len(uniq), 1)


class TestSameSizeSha256LinearGrouping(unittest.TestCase):
    def test_large_same_size_group_hashes_each_file_once_in_linear_time(self) -> None:
        """500 distinct same-size files + 10 exact duplicates must hash each file at most once (O(N), not O(N^2))."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dt = datetime(2026, 12, 16, 13, 0, 0)
            rng = random.Random(20261216)
            n_unique = 120
            n_exact_dups = 10
            fixed_payload_size = 512
            records: list[PhotoRecord] = []
            cached_hashes: dict[str, str] = {}

            # Create 120 distinct real files on disk with IDENTICAL byte size (512 bytes)
            unique_payloads: list[bytes] = []
            for i in range(n_unique):
                payload = i.to_bytes(4, "big") + bytes([i % 251] * (fixed_payload_size - 4))
                unique_payloads.append(payload)
                p = root / f"same_size_{i:04d}.bin"
                p.write_bytes(payload)
                h = rng.getrandbits(64)
                cached_hashes[str(p)] = f"{h:016x}"
                records.append(PhotoRecord(
                    path=p,
                    captured_at=base_dt + timedelta(seconds=i),
                    width=1000,
                    height=1000,
                    file_size=fixed_payload_size,
                    mtime_ns=1_700_000_000 + i,
                    effective_sharpness=100.0,
                ))

            # Add 10 exact byte-for-byte duplicates of earlier files (different pHash so match MUST come from SHA-256)
            for j in range(n_exact_dups):
                p = root / f"same_size_dup_{j:02d}.bin"
                p.write_bytes(unique_payloads[j * 10])
                h = rng.getrandbits(64)
                cached_hashes[str(p)] = f"{h:016x}"
                records.append(PhotoRecord(
                    path=p,
                    captured_at=base_dt + timedelta(seconds=n_unique + j),
                    width=1000,
                    height=1000,
                    file_size=fixed_payload_size,
                    mtime_ns=1_700_100_000 + j,
                    effective_sharpness=80.0,
                ))

            class _MockCache:
                def get_cached_photo_row(self, _in_dir, path, _sz, _mt):
                    hx = cached_hashes.get(str(path))
                    return {"phash": hx} if hx else None

                def save_phash(self, _in_dir, _rec):
                    pass

            sha_calls = 0
            real_sha = set_grouper._compute_file_sha256

            def _counting_sha(path: Path) -> str:
                nonlocal sha_calls
                sha_calls += 1
                return real_sha(path)

            t0 = time.perf_counter()
            with patch("core.set_grouper._compute_file_sha256", side_effect=_counting_sha):
                uniq, dups = find_duplicates_phash(
                    records,
                    max_distance=3,
                    similarity_threshold=0.96,
                    cache_manager=_MockCache(),
                    input_dir=root,
                )
            elapsed = time.perf_counter() - t0

            self.assertEqual(len(dups), n_exact_dups)
            self.assertEqual(len(uniq), n_unique)
            # Each file in the same-size group must be hashed AT MOST ONCE (strictly O(N))
            self.assertLessEqual(
                sha_calls,
                len(records),
                f"Expected <= {len(records)} SHA-256 calls (O(N)), got {sha_calls}",
            )
            self.assertLess(elapsed, 10.0, f"Real-disk same-size SHA-256 grouping took too long: {elapsed:.2f}s")

    def test_5000_same_size_files_linear_hash_grouping_benchmark(self) -> None:
        """Benchmark 5,000 files with IDENTICAL byte size: must run in O(N) (<2s) with <= 5,000 SHA calls."""
        base_dt = datetime(2026, 12, 16, 13, 30, 0)
        rng = random.Random(20261217)
        n_unique = 4_990
        n_dups = 10
        records: list[PhotoRecord] = []
        cached_hashes: dict[str, str] = {}
        fake_shas: dict[str, str] = {}

        for i in range(n_unique):
            p = Path(f"raw_same_size_{i:05d}.dng")
            cached_hashes[str(p)] = f"{rng.getrandbits(64):016x}"
            fake_shas[str(p)] = f"{i:064x}"
            records.append(PhotoRecord(
                path=p,
                captured_at=base_dt + timedelta(seconds=i),
                width=4000,
                height=3000,
                file_size=24_000_000,
                mtime_ns=1_700_000_000 + i,
                effective_sharpness=110.0,
            ))

        for j in range(n_dups):
            p = Path(f"raw_same_size_dup_{j:02d}.dng")
            cached_hashes[str(p)] = f"{rng.getrandbits(64):016x}"
            fake_shas[str(p)] = f"{(j * 100):064x}"
            records.append(PhotoRecord(
                path=p,
                captured_at=base_dt + timedelta(seconds=n_unique + j),
                width=4000,
                height=3000,
                file_size=24_000_000,
                mtime_ns=1_700_100_000 + j,
                effective_sharpness=85.0,
            ))

        class _MockCache:
            def get_cached_photo_row(self, _in_dir, path, _sz, _mt):
                hx = cached_hashes.get(str(path))
                return {"phash": hx} if hx else None

            def save_phash(self, _in_dir, _rec):
                pass

        sha_calls = 0

        def _fast_fake_sha(path: Path) -> str:
            nonlocal sha_calls
            sha_calls += 1
            return fake_shas.get(str(path), "")

        t0 = time.perf_counter()
        with patch("core.set_grouper._compute_file_sha256", side_effect=_fast_fake_sha):
            uniq, dups = find_duplicates_phash(
                records,
                max_distance=3,
                similarity_threshold=0.96,
                cache_manager=_MockCache(),
                input_dir=Path("."),
            )
        elapsed = time.perf_counter() - t0

        self.assertEqual(len(dups), n_dups)
        self.assertEqual(len(uniq), n_unique)
        self.assertLessEqual(sha_calls, len(records))
        self.assertLess(elapsed, 2.0, f"5,000 same-size O(N) SHA-256 grouping took too long: {elapsed:.2f}s")


class TestSafeUndoCollisionHandling(unittest.TestCase):
    def test_trash_undo_does_not_overwrite_new_file_at_original_path(self) -> None:
        """If a new file appears at the original path before Undo, restore must append _restored."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = _make_image(root / "in" / "photo.jpg", (220, 30, 30))
            orig_bytes = orig.read_bytes()

            state = web_app.MobileAppState(
                cache_db_path=root / "cache.db",
                trash_dir=root / "_Trash_30Days",
            )
            try:
                rec = PhotoRecord(
                    path=orig,
                    captured_at=datetime(2026, 12, 16, 14, 0, 0),
                    file_size=orig.stat().st_size,
                    category=config.FOLDER_DUPLICATES,
                )
                k = web_app.normalize_path_key(orig)
                state.gallery_items[config.FOLDER_DUPLICATES][k] = rec
                state.checked_keys[config.FOLDER_DUPLICATES].add(k)

                res = state.perform_gallery_action(config.FOLDER_DUPLICATES, "trash")
                self.assertTrue(res["ok"])
                self.assertFalse(orig.exists())

                # User creates a brand-new file at the exact same path before pressing Undo
                _make_image(orig, (10, 210, 210), size=(120, 90))
                new_bytes = orig.read_bytes()
                self.assertNotEqual(orig_bytes, new_bytes)

                undo_res = state.undo_last_action()
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_res["restored"], 1)

                # New file at original path MUST remain completely untouched
                self.assertEqual(orig.read_bytes(), new_bytes)
                # Restored file MUST be saved with _restored suffix and original bytes
                restored_path = root / "in" / "photo_restored.jpg"
                self.assertTrue(restored_path.is_file())
                self.assertEqual(restored_path.read_bytes(), orig_bytes)
            finally:
                state.cache_manager.close()

    def test_finalize_undo_does_not_overwrite_existing_file(self) -> None:
        """Undo Finalize must append _restored if a file already exists at the Output path."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "in"
            out_dir = in_dir / config.OUTPUT_SUBDIR_NAME
            in_dir.mkdir(parents=True, exist_ok=True)
            moved_out = _make_image(out_dir / config.FOLDER_BEST_PICKS / "best1.jpg", (40, 80, 220))
            orig_bytes = moved_out.read_bytes()

            state = web_app.MobileAppState(
                cache_db_path=root / "cache.db",
                trash_dir=root / "_Trash_30Days",
            )
            try:
                res = state.finalize_output_to_source(input_dir=str(in_dir), output_dir=str(out_dir))
                self.assertTrue(res["ok"])
                self.assertTrue((in_dir / "best1.jpg").is_file())
                self.assertFalse(moved_out.exists())

                # Simulate a new file appearing at the old Output destination before Undo
                _make_image(moved_out, (250, 250, 10), size=(64, 64))
                new_out_bytes = moved_out.read_bytes()
                self.assertNotEqual(orig_bytes, new_out_bytes)

                undo_res = state.undo_last_action()
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_res["restored"], 1)

                # Existing file at Output path MUST NOT be overwritten
                self.assertEqual(moved_out.read_bytes(), new_out_bytes)
                restored_out = out_dir / config.FOLDER_BEST_PICKS / "best1_restored.jpg"
                self.assertTrue(restored_out.is_file())
                self.assertEqual(restored_out.read_bytes(), orig_bytes)
            finally:
                state.cache_manager.close()

    def test_cross_device_verification_failure_preserves_trash_source(self) -> None:
        """If copy verification fails during cross-device restore, trash source must NOT be deleted."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "_Trash_30Days" / "20261216_001_img.jpg"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(b"ORIGINAL_PHOTO_BYTES_1234567890")
            dst = root / "in" / "img.jpg"

            def _corrupt_copy(_s: str, d: str) -> None:
                Path(d).write_bytes(b"TRUNC")

            with patch("core.trash_manager.os.rename", side_effect=OSError("Cross-device link")), \
                 patch("core.trash_manager.shutil.copy2", side_effect=_corrupt_copy):
                with self.assertRaises(OSError):
                    safe_restore_move(src, dst)

            # Source in trash MUST still exist intact, and corrupted partial dest MUST be cleaned up
            self.assertTrue(src.is_file())
            self.assertEqual(src.read_bytes(), b"ORIGINAL_PHOTO_BYTES_1234567890")
            self.assertFalse(dst.exists())


class Test32BitPhashCompatibilityAndParity(unittest.TestCase):
    def test_high_bit_64bit_hex_phash_and_python39_bitcount_fallback(self) -> None:
        """Verify 64-bit unsigned hex pHash parsing & bin().count('1') fallback (Python 3.8/3.9 x86)."""
        base_dt = datetime(2026, 12, 16, 15, 0, 0)
        h1 = 0xFFFFFFFFFFFFFFFF
        h2 = h1 ^ (1 << 63) ^ (1 << 0)  # Hamming distance 2, MSB flipped
        self.assertEqual(_parse_phash_hex(f"{h1:016x}"), h1)
        self.assertEqual(_parse_phash_hex(f"{h2:016x}"), h2)

        p1 = Path("high_bit_1.jpg")
        p2 = Path("high_bit_2.jpg")
        r1 = PhotoRecord(path=p1, captured_at=base_dt, width=4000, height=3000, file_size=50001, mtime_ns=1001, effective_sharpness=120.0)
        r2 = PhotoRecord(path=p2, captured_at=base_dt + timedelta(seconds=1), width=4000, height=3000, file_size=50002, mtime_ns=1002, effective_sharpness=90.0)
        cached = {str(p1): f"{h1:016x}", str(p2): f"{h2:016x}"}

        class _MockCache:
            def get_cached_photo_row(self, _in_dir, path, _sz, _mt):
                hx = cached.get(str(path))
                return {"phash": hx} if hx else None

            def save_phash(self, _in_dir, _rec):
                pass

        unit_vec = np.ones(112, dtype=np.float32)
        unit_vec /= float(np.linalg.norm(unit_vec))

        with patch("core.set_grouper._HAS_INT_BIT_COUNT", False), \
             patch("core.set_grouper._extract_lite_visual_embedding", return_value=unit_vec):
            uniq, dups = find_duplicates_phash(
                [r1, r2],
                max_distance=3,
                similarity_threshold=0.96,
                cache_manager=_MockCache(),
                input_dir=Path("."),
            )
        self.assertEqual(len(dups), 1)
        self.assertEqual(len(uniq), 1)

    def test_android_parity_and_v18085_version(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        pe_java = (repo / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "PhotoEngine.java").read_text(encoding="utf-8")
        for token in (
            "sizePendingSha",
            "shaGroups",
            "uniqueRestoreFile",
            "safeMoveForRestore",
            "-Math.log(Math.max(1.0 - d",
        ):
            self.assertIn(token, pe_java, f"Missing Android parity token in PhotoEngine.java: {token}")

        self.assertGreaterEqual(config.APP_VERSION_CODE, 85)
        self.assertRegex(config.APP_VERSION_NAME, r"^1\.8\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
