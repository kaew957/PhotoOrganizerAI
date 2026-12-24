"""Hybrid quality scoring (MUSIQ 60% + MediaPipe Face/Eye 40% with OpenCV 32-bit Lite fallback) and best-shot selection."""

from __future__ import annotations

import gc
import math
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import numpy as np

import config
from core.i18n import t
from core.image_loader import load_cv2_bgr, open_pil_image
from core.models import ComparisonPair, PhotoRecord, PhotoSet
from core.set_grouper import filter_best_pick_candidates

if TYPE_CHECKING:
    from core.cache_manager import CacheManager


class MUSIQScorer:
    """Lazy-loaded offline MUSIQ image quality scorer via pyiqa with graceful 32-bit/Lite degradation."""

    def __init__(self, score_fn: Optional[Callable[[Path], Optional[float]]] = None) -> None:
        self._score_fn = score_fn
        self._metric = None
        self._load_attempted = False
        self._available = False

    def _ensure_loaded(self) -> bool:
        if self._score_fn is not None:
            return True
        if self._load_attempted:
            return self._available
        self._load_attempted = True

        # Automatically disable heavy AI scoring on Windows 32-bit Lite Mode
        if config.IS_32BIT or not config.ENABLE_HEAVY_AI_MODELS:
            self._available = False
            return False

        try:
            import pyiqa  # type: ignore
            import torch  # type: ignore

            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            self._metric = pyiqa.create_metric("musiq", device=device)
            self._available = True
        except Exception:
            self._metric = None
            self._available = False
        return self._available

    @property
    def is_available(self) -> bool:
        return self._ensure_loaded()

    def unload(self) -> None:
        """Release MUSIQ model from RAM/VRAM immediately after scan completes."""
        self._metric = None
        self._load_attempted = False
        self._available = False
        try:
            import torch  # type: ignore
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        gc.collect()

    def score_image(self, image_path: Path) -> Optional[float]:
        """Return normalized MUSIQ score (0..100) or None if unavailable."""
        if not self._ensure_loaded():
            return None
        try:
            if self._score_fn is not None:
                val = self._score_fn(image_path)
                return max(0.0, min(100.0, float(val))) if val is not None else None

            import torch  # type: ignore
            from PIL import ImageOps

            with open_pil_image(image_path) as img:
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((1024, 1024))
                arr = np.asarray(img, dtype=np.float32) / 255.0
            tensor = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0)
            with torch.no_grad():
                raw = float(self._metric(tensor).item())
            return max(0.0, min(100.0, raw))
        except Exception:
            return None


def _compute_face_eye_score_100(record: PhotoRecord) -> float:
    """Compute MediaPipe face sharpness & eye openness sub-score on a 0..100 scale."""
    # Base visual sharpness (0..60) from face Laplacian (preferred) or effective sharpness
    sharp_ref = (
        record.face_laplacian_var
        if (record.faces_detected > 0 and record.face_laplacian_var is not None)
        else record.effective_sharpness
    )
    sharp_norm = min(1.0, math.log1p(max(0.0, sharp_ref)) / math.log1p(600.0))

    if record.faces_detected > 0:
        if record.eye_blink_score is not None:
            openness = max(0.0, min(1.0, 1.0 - float(record.eye_blink_score)))
        else:
            openness = 0.0 if record.eyes_closed else 0.85
        # Face sharpness (60%) + eye openness (40%) within the 40% MediaPipe component
        return round((sharp_norm * 60.0) + (openness * 40.0), 2)

    # No faces in scene (landscape/object): combine sharpness + exposure/contrast balance
    lighting_norm = max(0.0, min(1.0, (record.exposure_score * 0.6) + (record.contrast_score * 0.4)))
    return round((sharp_norm * 70.0) + (lighting_norm * 30.0), 2)


def _read_bgr_image(image_path: Path) -> Optional[np.ndarray]:
    """Unicode-safe OpenCV image loader with Apple .HEIC/.HEIF support."""
    return load_cv2_bgr(image_path)


def _compute_exposure_and_contrast(image_path: Path) -> tuple[float, float, float]:
    """Compute normalized exposure (0..1), contrast (0..1), and quick Laplacian sharpness."""
    bgr = _read_bgr_image(image_path)
    if bgr is None or bgr.size == 0 or bgr.ndim < 2:
        return 0.5, 0.5, 0.0

    try:
        # Quick sharpness fallback if Task 1 (Blur detection) was skipped
        h, w = bgr.shape[:2]
        if h <= 0 or w <= 0:
            return 0.5, 0.5, 0.0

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
        if not math.isfinite(quick_lap):
            quick_lap = 0.0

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
    except Exception:
        return 0.5, 0.5, 0.0


def score_photo_quality(
    record: PhotoRecord,
    musiq_scorer: Optional[MUSIQScorer] = None,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
) -> float:
    """Compute Hybrid Best-Shot score (MUSIQ 60% + MediaPipe Face/Eye 40%) with OpenCV 32-bit Lite fallback."""
    exposure, contrast, quick_lap = _compute_exposure_and_contrast(record.path)
    record.exposure_score = exposure
    record.contrast_score = contrast

    # If Task 1 was skipped, populate sharpness from OpenCV Laplacian so Best Pick remains accurate
    if record.effective_sharpness <= 0.0 and not record.blur_cached and quick_lap > 0.0:
        record.laplacian_var = round(quick_lap, 2)
        record.effective_sharpness = round(quick_lap, 2)

    # 1. Try cached MUSIQ score first (skips recomputation across resumes/restarts)
    musiq_val = record.musiq_score
    if musiq_val is None and cache_manager is not None and input_dir is not None and record.file_size > 0:
        cached_m = cache_manager.get_musiq_score(input_dir, record)
        if cached_m is not None:
            musiq_val = cached_m
            record.musiq_score = round(cached_m, 2)
            record.musiq_cached = True

    # 2. Compute MUSIQ lazily if not cached and heavy AI models are enabled (64-bit)
    if musiq_val is None and musiq_scorer is not None:
        computed = musiq_scorer.score_image(record.path)
        if computed is not None:
            musiq_val = computed
            record.musiq_score = round(computed, 2)
            record.musiq_cached = False

    if musiq_val is not None:
        # Hybrid AI formula: 60% MUSIQ + 40% MediaPipe Face/Eye score, immediate penalty for closed eyes
        face_eye_100 = _compute_face_eye_score_100(record)
        hybrid = (config.MUSIQ_WEIGHT * musiq_val) + (config.MEDIAPIPE_FACE_EYE_WEIGHT * face_eye_100)
        if record.eyes_closed:
            hybrid -= config.CLOSED_EYES_PENALTY
        record.quality_engine = "MUSIQ+MediaPipe"
        record.quality_score = round(hybrid, 2)
        if cache_manager is not None and input_dir is not None and not record.musiq_cached:
            cache_manager.save_musiq_score(input_dir, record)
        return record.quality_score

    # 3. Graceful Degradation (Windows 32-bit Lite Mode or pyiqa not installed): OpenCV + Exposure/Contrast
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
        eye_bonus -= config.CLOSED_EYES_PENALTY

    lighting_component = (exposure * 15.0) + (contrast * 10.0)

    megapixels = (record.width * record.height) / 1_000_000.0 if (record.width and record.height) else 0.0
    res_component = min(5.0, math.log1p(max(0.0, megapixels)) * 1.5)

    total_score = sharpness_component + face_bonus + eye_bonus + lighting_component + res_component
    record.quality_engine = "OpenCV-Lite"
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
    musiq_scorer: Optional[MUSIQScorer] = None,
) -> tuple[list[PhotoRecord], list[PhotoRecord], list[ComparisonPair]]:
    """Score photos in each set, pick Best Pick vs Review Sets, and build UI comparison pairs."""
    best_picks: list[PhotoRecord] = []
    review_sets: list[PhotoRecord] = []
    comparison_pairs: list[ComparisonPair] = []

    # Lazily instantiate MUSIQ scorer ONLY here (Task 3) so Task 1 / Task 2 never load MUSIQ
    active_musiq = musiq_scorer if musiq_scorer is not None else (MUSIQScorer() if config.ENABLE_HEAVY_AI_MODELS else None)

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
            if cancel_check and cancel_check():
                break
            if pause_check and pause_check():
                break
            try:
                score_photo_quality(
                    record,
                    musiq_scorer=active_musiq,
                    cache_manager=cache_manager,
                    input_dir=input_dir,
                )
            except Exception:
                record.quality_engine = record.quality_engine or "Fallback"
                record.quality_score = float(record.quality_score or 0.0)
            processed += 1
            if progress_callback:
                engine_tag = f" [{record.quality_engine}]" if record.quality_engine else ""
                progress_callback(
                    processed,
                    max(1, total_photos),
                    f"Scoring quality{engine_tag} ({processed}/{total_photos}): {record.path.name}",
                )

        if (cancel_check and cancel_check()) or (pause_check and pause_check()):
            break

        sharp_candidates = filter_best_pick_candidates(photo_set.photos)
        pick_pool = sharp_candidates if sharp_candidates else photo_set.photos
        ranked_pool = sorted(
            pick_pool,
            key=lambda r: (
                r.quality_score if math.isfinite(r.quality_score) else 0.0,
                r.effective_sharpness if math.isfinite(r.effective_sharpness) else 0.0,
            ),
            reverse=True,
        )
        if not ranked_pool:
            continue
        best = ranked_pool[0]
        ranked_all = sorted(
            photo_set.photos,
            key=lambda r: (
                r.quality_score if math.isfinite(r.quality_score) else 0.0,
                r.effective_sharpness if math.isfinite(r.effective_sharpness) else 0.0,
            ),
            reverse=True,
        )
        ranked = [best] + [r for r in ranked_all if r is not best]
        set_size = len(ranked)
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
                t("best_note_top_diff", set_id=photo_set.set_id, diff_pct=diff_pct)
                if diff_pct >= 5
                else t("best_note_top_balanced", set_id=photo_set.set_id)
            )
        else:
            best.recommend_note = t("best_note_single_sharp")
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
                other.recommend_note = t("best_note_close_backup", best_name=best.path.name, gap_pct=gap_pct)
            elif ratio >= 0.78:
                other.star_rating = 3
                other.recommend_note = t("best_note_runner_up", best_name=best.path.name, gap_pct=gap_pct)
            elif ratio >= 0.60:
                other.star_rating = 2
                other.recommend_note = t("best_note_lower_quality", best_name=best.path.name, gap_pct=gap_pct)
            else:
                other.star_rating = 1
                other.recommend_note = t("best_note_lowest_in_set", best_name=best.path.name, gap_pct=gap_pct)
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
