"""Quality scoring and best-shot selection within each photo set."""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import numpy as np

import config
from core.models import ComparisonPair, PhotoRecord, PhotoSet

if TYPE_CHECKING:
    from core.cache_manager import CacheManager


def _read_bgr_image(image_path: Path) -> Optional[np.ndarray]:
    """Unicode-safe OpenCV image loader (handles Thai/non-ASCII paths on Windows)."""
    try:
        data = np.fromfile(str(image_path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _compute_exposure_and_contrast(image_path: Path) -> tuple[float, float, float]:
    """Compute normalized exposure (0..1), contrast (0..1), and quick Laplacian sharpness."""
    bgr = _read_bgr_image(image_path)
    if bgr is None:
        return 0.5, 0.5, 0.0

    # Quick sharpness fallback if Task 1 (Blur detection) was skipped
    h, w = bgr.shape[:2]
    sharp_bgr = bgr
    if max(h, w) > 1280:
        scale_s = 1280.0 / max(h, w)
        sharp_bgr = cv2.resize(
            bgr,
            (max(1, int(w * scale_s)), max(1, int(h * scale_s))),
            interpolation=cv2.INTER_AREA,
        )
    gray_sharp = cv2.cvtColor(sharp_bgr, cv2.COLOR_BGR2GRAY)
    quick_lap = float(cv2.Laplacian(gray_sharp, cv2.CV_64F).var())

    max_dim = 512
    if max(h, w) > max_dim:
        scale = max_dim / max(h, w)
        bgr = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)

    mean_luma = float(np.mean(gray))
    mean_score = max(0.0, 1.0 - abs(mean_luma - 127.5) / 127.5)
    clipped_dark = float(np.mean(gray < 10.0))
    clipped_bright = float(np.mean(gray > 245.0))
    clip_penalty = min(0.6, (clipped_dark + clipped_bright) * 1.2)
    exposure_score = max(0.0, min(1.0, mean_score - clip_penalty))

    std_luma = float(np.std(gray))
    contrast_score = max(0.0, min(1.0, std_luma / 64.0))

    return exposure_score, contrast_score, quick_lap


def score_photo_quality(record: PhotoRecord) -> float:
    """Compute composite quality score for picking the best photo in a set."""
    exposure, contrast, quick_lap = _compute_exposure_and_contrast(record.path)
    record.exposure_score = exposure
    record.contrast_score = contrast

    # If Task 1 was skipped, populate sharpness from OpenCV Laplacian so Best Pick remains accurate
    if record.effective_sharpness <= 0.0 and not record.blur_cached and quick_lap > 0.0:
        record.laplacian_var = round(quick_lap, 2)
        record.effective_sharpness = round(quick_lap, 2)

    sharpness_val = max(0.0, record.effective_sharpness)
    sharpness_component = math.log1p(sharpness_val) * 18.0

    face_bonus = 0.0
    if record.faces_detected > 0 and record.face_laplacian_var is not None:
        face_bonus = math.log1p(max(0.0, record.face_laplacian_var)) * 8.0

    eye_bonus = 0.0
    if record.faces_detected > 0 and record.eye_blink_score is not None:
        openness = max(0.0, 1.0 - record.eye_blink_score)
        eye_bonus = openness * 20.0
    if record.eyes_closed:
        eye_bonus -= 50.0

    lighting_component = (exposure * 15.0) + (contrast * 10.0)

    megapixels = (record.width * record.height) / 1_000_000.0 if (record.width and record.height) else 0.0
    res_component = min(5.0, math.log1p(max(0.0, megapixels)) * 1.5)

    total_score = sharpness_component + face_bonus + eye_bonus + lighting_component + res_component
    record.quality_score = round(total_score, 2)
    return record.quality_score


def pick_best_in_sets(
    sets: list[PhotoSet],
    duplicates: list[PhotoRecord],
    blurry_or_closed: list[PhotoRecord],
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    pause_check: Optional[Callable[[], bool]] = None,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
    on_item_classified: Optional[Callable[[PhotoRecord], None]] = None,
) -> tuple[list[PhotoRecord], list[PhotoRecord], list[ComparisonPair]]:
    """Score photos in each set, pick Best Pick vs Review Sets, and build UI comparison pairs."""
    best_picks: list[PhotoRecord] = []
    review_sets: list[PhotoRecord] = []
    comparison_pairs: list[ComparisonPair] = []

    total_photos = sum(len(s.photos) for s in sets)
    processed = 0

    for photo_set in sets:
        if pause_check and pause_check():
            break
        if cancel_check and cancel_check():
            break
        if not photo_set.photos:
            continue

        for record in photo_set.photos:
            if pause_check and pause_check():
                break
            if cancel_check and cancel_check():
                break
            score_photo_quality(record)
            processed += 1
            if progress_callback:
                progress_callback(
                    processed,
                    max(1, total_photos),
                    f"Scoring quality ({processed}/{total_photos}): {record.path.name}",
                )

        if (pause_check and pause_check()) or (cancel_check and cancel_check()):
            break

        ranked = sorted(
            photo_set.photos,
            key=lambda r: (r.quality_score, r.effective_sharpness),
            reverse=True,
        )
        set_size = len(ranked)
        best = ranked[0]
        best_score = max(1.0, best.quality_score)
        best.category = config.FOLDER_BEST_PICKS
        best.set_rank = 1
        best.set_size = set_size
        best.best_in_set_name = best.path.name
        best.star_rating = 5 if (best.effective_sharpness >= 120.0 and best.exposure_score >= 0.45) else 4
        if set_size > 1:
            second = ranked[1]
            diff_pct = int(round(max(0.0, (best.quality_score - second.quality_score) / max(1.0, second.quality_score) * 100.0)))
            best.recommend_note = (
                f"⭐ แนะนำดีที่สุดในชุด #{photo_set.set_id} (ดีกว่าอันดับ 2 +{diff_pct}%)"
                if diff_pct >= 5
                else f"⭐ แนะนำดีที่สุดในชุด #{photo_set.set_id} (คมชัดและแสงสมดุลสุด)"
            )
        else:
            best.recommend_note = "⭐ ภาพเดี่ยวคมชัดแนะนำเก็บไว้"
        photo_set.best_photo = best
        best_picks.append(best)
        if cache_manager is not None and input_dir is not None:
            cache_manager.save_final_classification(input_dir, best)
        if on_item_classified:
            on_item_classified(best)

        others = ranked[1:]
        photo_set.review_photos = others
        for rank_idx, other in enumerate(others, start=2):
            other.category = config.FOLDER_REVIEW_SETS
            other.set_rank = rank_idx
            other.set_size = set_size
            other.best_in_set_name = best.path.name
            ratio = other.quality_score / best_score
            gap_pct = int(round(max(0.0, (1.0 - ratio) * 100.0)))
            if ratio >= 0.92:
                other.star_rating = 4
                other.recommend_note = f"ใกล้เคียงภาพแนะนำ ({best.path.name}) ต่างเพียง {gap_pct}% • เก็บสำรองได้"
            elif ratio >= 0.78:
                other.star_rating = 3
                other.recommend_note = f"รองจาก {best.path.name} (-{gap_pct}%) • พิจารณาคัดออก"
            elif ratio >= 0.60:
                other.star_rating = 2
                other.recommend_note = f"คมชัด/แสงน้อยกว่า {best.path.name} (-{gap_pct}%) • แนะนำลบ"
            else:
                other.star_rating = 1
                other.recommend_note = f"ด้อยสุดในชุดเทียบกับ {best.path.name} (-{gap_pct}%) • แนะนำลบ"
            review_sets.append(other)
            if cache_manager is not None and input_dir is not None:
                cache_manager.save_final_classification(input_dir, other)
            if on_item_classified:
                on_item_classified(other)
            sim_text = (
                f"Similarity: {other.similarity_to_best * 100:.1f}%"
                if other.similarity_to_best is not None
                else f"Set Avg Sim: {photo_set.avg_similarity * 100:.1f}%"
            )
            comparison_pairs.append(
                ComparisonPair(
                    title=f"Set #{photo_set.set_id:03d} — Best Pick vs Review",
                    left_label="1_Best_Picks (Selected)",
                    right_label="2_Review_Sets (Alternative)",
                    left_photo=best,
                    right_photo=other,
                    similarity=other.similarity_to_best or photo_set.avg_similarity,
                    note=(
                        f"{sim_text} | Best Score: {best.quality_score:.1f} "
                        f"vs Alt Score: {other.quality_score:.1f}"
                    ),
                )
            )

    by_path: dict[Path, PhotoRecord] = {r.path: r for r in best_picks + review_sets + blurry_or_closed}
    comparison_pairs.extend(build_duplicate_comparison_pairs(list(by_path.values()), duplicates))
    comparison_pairs.extend(build_blurry_comparison_pairs(best_picks, blurry_or_closed))

    return best_picks, review_sets, comparison_pairs


def build_duplicate_comparison_pairs(
    kept_candidates: list[PhotoRecord],
    duplicates: list[PhotoRecord],
) -> list[ComparisonPair]:
    """Build Kept Original vs Duplicate pairs for UI preview."""
    by_path: dict[Path, PhotoRecord] = {r.path: r for r in kept_candidates}
    pairs: list[ComparisonPair] = []
    for dup in duplicates:
        if dup.duplicate_of and dup.duplicate_of in by_path:
            orig = by_path[dup.duplicate_of]
            pairs.append(
                ComparisonPair(
                    title="Duplicate Match — Kept vs Duplicate",
                    left_label="Kept Original",
                    right_label="3_Duplicates",
                    left_photo=orig,
                    right_photo=dup,
                    similarity=None,
                    note=f"pHash Hamming Distance: {dup.phash_distance}",
                )
            )
    return pairs


def build_blurry_comparison_pairs(
    sharp_candidates: list[PhotoRecord],
    blurry_or_closed: list[PhotoRecord],
    limit: int = 20,
) -> list[ComparisonPair]:
    """Build Sharp Reference vs Blurry/Closed-Eye pairs for UI preview."""
    if not sharp_candidates or not blurry_or_closed:
        return []
    ref_sharp = max(sharp_candidates, key=lambda r: r.effective_sharpness)
    pairs: list[ComparisonPair] = []
    for bad in blurry_or_closed[:limit]:
        pairs.append(
            ComparisonPair(
                title="Quality Check — Sharp vs Rejected",
                left_label="Passed (Sharp)",
                right_label="4_Blurry_or_ClosedEyes",
                left_photo=ref_sharp,
                right_photo=bad,
                similarity=None,
                note=f"Rejected Reason: {bad.reject_reason or 'Blurry / Closed Eyes'}",
            )
        )
    return pairs
