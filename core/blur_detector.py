"""Blur detection (OpenCV Laplacian Variance) and face/closed-eye detection (MediaPipe)."""

from __future__ import annotations

import gc
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import numpy as np

import config
from core.image_loader import load_cv2_bgr
from core.models import PhotoRecord

if TYPE_CHECKING:
    from core.cache_manager import CacheManager

# Standard 468/478-point MediaPipe FaceMesh eye contour indices for EAR fallback
_LEFT_EYE_IDX = (33, 160, 158, 133, 153, 144)
_RIGHT_EYE_IDX = (362, 385, 387, 263, 373, 380)


def _read_bgr_image(image_path: Path) -> Optional[np.ndarray]:
    """Read an image via OpenCV/PIL (Unicode-safe and supports Apple .HEIC/.HEIF)."""
    return load_cv2_bgr(image_path)


def _resize_for_analysis(image: np.ndarray, max_dim: int = 1280) -> np.ndarray:
    """Downscale large images so Laplacian variance and face detection are fast & consistent."""
    h, w = image.shape[:2]
    if max(h, w) <= max_dim:
        return image
    scale = max_dim / float(max(h, w))
    return cv2.resize(
        image,
        (max(1, int(w * scale)), max(1, int(h * scale))),
        interpolation=cv2.INTER_AREA,
    )


BLUR_TYPE_LABELS: dict[str, str] = {
    "sharp": "✅ คมชัดทั้งภาพ",
    "bokeh": "✨ โบเก้ (หน้าชัดหลังละลาย)",
    "portrait_dof": "🎯 หน้าชัดหลังเบลอ",
    "back_focus": "🔄 หลังชัดหน้าเบลอ",
    "motion_blur": "💨 เบลอเพราะสั่นไหว",
    "soft_blur": "🌫 หลุดโฟกัส / เบลอทั้งภาพ",
}


def compute_laplacian_variance(bgr_image: np.ndarray) -> float:
    """Calculate focus/sharpness metric using the variance of the Laplacian."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def get_bokeh_sensitivity_mult(level: str | None = None) -> float:
    """Map 'low'/'medium'/'high' bokeh sensitivity to its multiplier (default medium=1.0)."""
    key = str(level if level is not None else getattr(config, "BOKEH_SENSITIVITY", "medium")).strip().lower()
    return float(config.BOKEH_SENSITIVITY_MULT.get(key, 1.0))


def analyze_photography_blur(
    bgr_image: np.ndarray,
    sensitivity_mult: float = 1.0,
    face_boxes: Optional[list[tuple[int, int, int, int]]] = None,
) -> dict[str, float]:
    """Compute subject-weighted sharpness (Face BBox when available, else center box),
    max patch sharpness, edge sharpness, motion shake, night bokeh orbs, and bokeh subject cues.
    """
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    global_lap = float(lap.var())

    # Subject mask: prefer actual detected Face BBox / Subject Zone when provided & valid;
    # otherwise fall back to inner 44% width x 56% height center box.
    mask = np.zeros((h, w), dtype=bool)
    bg_mask: Optional[np.ndarray] = None
    used_face_mask = False
    if face_boxes:
        face_mask = np.zeros((h, w), dtype=bool)
        face_outer = np.zeros((h, w), dtype=bool)
        for box in face_boxes:
            if not box or len(box) < 4:
                continue
            bx1, by1, bx2, by2 = int(box[0]), int(box[1]), int(box[2]), int(box[3])
            bx1 = max(0, min(w - 1, bx1))
            by1 = max(0, min(h - 1, by1))
            bx2 = max(bx1 + 1, min(w, bx2))
            by2 = max(by1 + 1, min(h, by2))
            if (bx2 - bx1) >= 8 and (by2 - by1) >= 8:
                # Exclude a 2px boundary ring from both foreground & background so sharp/blurry edge transitions never bleed
                pad_x = 2 if (bx2 - bx1) >= 20 else 0
                pad_y = 2 if (by2 - by1) >= 20 else 0
                face_mask[by1 + pad_y : by2 - pad_y, bx1 + pad_x : bx2 - pad_x] = True
                face_outer[max(0, by1 - 2) : min(h, by2 + 2), max(0, bx1 - 2) : min(w, bx2 + 2)] = True
        fg_pixels = int(np.sum(face_mask))
        bg_pixels = int(np.sum(~face_outer))
        if fg_pixels >= 64 and bg_pixels >= 64 and (fg_pixels / float(max(1, h * w))) <= 0.85:
            mask = face_mask
            bg_mask = ~face_outer
            used_face_mask = True

    if not used_face_mask:
        x1, x2 = max(1, int(w * 0.28)), min(w - 1, int(w * 0.72))
        y1, y2 = max(1, int(h * 0.22)), min(h - 1, int(h * 0.78))
        mask[y1:y2, x1:x2] = True
        bg_mask = ~mask

    center_vals = lap[mask]
    border_vals = lap[bg_mask]
    smooth_textured_mask = _compute_smooth_exclusion_mask(gray)
    if not used_face_mask and smooth_textured_mask is not None:
        subject_textured = mask & smooth_textured_mask
        if int(np.count_nonzero(subject_textured)) > 16:
            center_vals = lap[subject_textured]
    center_lap = float(center_vals.var()) if center_vals.size > 16 else global_lap
    border_lap = float(border_vals.var()) if border_vals.size > 16 else global_lap

    # Rule-of-thirds / off-center subject: max variance among 3x3 patches
    max_patch_lap = center_lap
    ph, pw = max(1, h // 3), max(1, w // 3)
    for gy in range(3):
        for gx in range(3):
            patch = lap[gy * ph : (gy + 1) * ph, gx * pw : (gx + 1) * pw]
            if patch.size > 16:
                pv = float(patch.var())
                if pv > max_patch_lap:
                    max_patch_lap = pv

    # Directional motion-blur / camera-shake anisotropy + Edge Sharpness (protects sharp photos with smooth sky/bg)
    gx_arr = cv2.Sobel(gray, cv2.CV_64F, 1, 0, ksize=3)
    gy_arr = cv2.Sobel(gray, cv2.CV_64F, 0, 1, ksize=3)
    ex = float(np.mean(np.abs(gx_arr))) + 1e-6
    ey = float(np.mean(np.abs(gy_arr))) + 1e-6
    motion_ratio = max(ex / ey, ey / ex)

    # Top-15% strong edge energy (Laplacian squared on high-gradient pixels) so smooth sky/wall never drags down sharp shots
    grad_mag = np.abs(gx_arr) + np.abs(gy_arr)
    lap_sq = lap * lap
    if grad_mag.size > 64:
        p85 = float(np.percentile(grad_mag, 85))
        if p85 >= 18.0:
            edge_mask = grad_mag >= p85
            edge_sharpness = float(np.mean(lap_sq[edge_mask])) if np.any(edge_mask) else global_lap
        else:
            edge_sharpness = global_lap
    else:
        edge_sharpness = global_lap

    # Border naturalness, night bokeh orb detection, landscape/sea/fog guard, and portrait/flower/animal subject cues
    border_gray = gray[bg_mask]
    border_abs_lap = np.abs(border_vals)
    night_bokeh_orbs = 0.0
    has_subject_cue = 0.0
    is_landscape_scene = 0.0
    if border_gray.size > 0:
        border_flat_ratio = float(np.mean(border_abs_lap < 1.5))
        border_white_ratio = float(np.mean(border_gray >= 246))
        border_std = float(np.std(border_gray))
        border_mean_luma = float(np.mean(border_gray))
        border_dark_ratio = float(np.mean(border_gray < 75))

        # True optical Night Bokeh orbs: strictly requires DARK background + localized circular bright specular highlights
        if border_lap < 140.0 * sensitivity_mult:
            gray_f = gray.astype(np.float32)
            ksize = max(15, (min(h, w) // 12) | 1)
            local_mean = cv2.blur(gray_f, (ksize, ksize))
            peak = (gray_f - local_mean) >= 60.0
            local_sharp = cv2.blur(np.abs(lap).astype(np.float32), (15, 15))
            blob = peak & (local_sharp < 20.0) & (gray_f >= 170.0) & (gray_f < 252.0)
            bokeh_score = float(np.mean(blob[bg_mask]))
            # Night bokeh: MUST have dark night background AND genuine circular bright specular orbs
            if (
                border_mean_luma < 80.0
                and border_dark_ratio >= 0.45
                and 0.012 <= bokeh_score <= 0.22
                and border_lap < 95.0 * sensitivity_mult
                and border_std >= 18.0
            ):
                night_bokeh_orbs = 1.0
        else:
            bokeh_score = 0.0

        # Landscape / Sea / Sky / Fog / Wide Scene Guard + Portrait / Flower / Animal foreground subject cue
        try:
            hsv = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2HSV)
            c_hsv = hsv[mask]
            b_hsv = hsv[bg_mask]
            b_h, b_s, b_v = b_hsv[:, 0], b_hsv[:, 1], b_hsv[:, 2]
            b_grad = grad_mag[bg_mask]

            # Detect open sea / blue sky / fog / mist / smooth wide horizon in border
            border_sky_sea_ratio = float(
                np.mean((b_h >= 85) & (b_h <= 135) & (b_s >= 18) & (b_v >= 60) & (b_grad < 28.0))
            )
            border_fog_mist_ratio = float(
                np.mean((b_s < 45) & (b_v >= 110) & (b_grad < 24.0))
            )
            top_h = max(2, int(h * 0.25))
            top_lap = float(lap[:top_h, :].var())
            top_edge_density = float(np.mean(grad_mag[:top_h, :] > 30.0))
            top_mean_luma = float(np.mean(gray[:top_h, :]))
            top_strip_smooth = (top_lap < 38.0 and top_edge_density < 0.045 and top_mean_luma >= 95.0)

            if (
                (border_sky_sea_ratio >= 0.36 and border_lap < 65.0)
                or (border_fog_mist_ratio >= 0.42 and border_lap < 65.0)
                or ((border_sky_sea_ratio + border_fog_mist_ratio) >= 0.52 and border_lap < 75.0)
                or (top_strip_smooth and (border_sky_sea_ratio + border_fog_mist_ratio) >= 0.28)
            ):
                is_landscape_scene = 1.0

            # 1) Skin-tone cluster in center (Portrait / Person cue)
            c_h, c_s, c_v = c_hsv[:, 0], c_hsv[:, 1], c_hsv[:, 2]
            skin_mask = ((c_h <= 25) | (c_h >= 168)) & (c_s >= 28) & (c_s <= 175) & (c_v >= 60)
            skin_ratio = float(np.mean(skin_mask))
            # 2) Vibrant floral petal cluster in center (Macro Flower / Colorful Subject cue)
            floral_mask = (c_s >= 115) & (c_v >= 70) & (((c_h <= 35) | (c_h >= 125)))
            floral_ratio = float(np.mean(floral_mask))
            c_sat_mean = float(np.mean(c_s))
            b_sat_mean = float(np.mean(b_s))
            # 3) Focused organic close-up subject (Animal / Pet / Macro) with genuinely crisp center & melted background
            c_edge_density = float(np.mean(grad_mag[mask] > 35.0))
            b_edge_density = float(np.mean(b_grad > 35.0)) + 1e-6
            center_crisp_enough = (center_lap >= 145.0 and c_edge_density >= 0.11)

            if is_landscape_scene < 0.5:
                is_portrait_skin = (0.10 <= skin_ratio <= 0.65) and center_crisp_enough
                is_flower_subject = (
                    floral_ratio >= 0.16
                    and c_sat_mean >= 90.0
                    and c_sat_mean > b_sat_mean + 25.0
                    and center_crisp_enough
                )
                is_animal_focus = (
                    center_lap >= 200.0
                    and center_lap >= border_lap * 6.0
                    and c_edge_density >= 0.14
                    and (c_edge_density / b_edge_density) >= 3.0
                    and border_lap < 70.0 * sensitivity_mult
                    and border_std >= 20.0
                )
                if is_portrait_skin or is_flower_subject or is_animal_focus:
                    has_subject_cue = 1.0
        except Exception:
            pass
    else:
        border_flat_ratio = 0.0
        border_white_ratio = 0.0
        border_std = 0.0
        bokeh_score = 0.0

    # Center/Subject-weighted sharpness:
    # - When Face BBox is active, use the face zone directly so a sharp background never masks a blurry face (back_focus).
    # - Otherwise, allow off-center subject via max_patch_lap so smooth sky/plain background doesn't cause false blur.
    if used_face_mask:
        subject_lap = center_lap
    else:
        subject_lap = max(center_lap, max_patch_lap * 0.90, 0.70 * center_lap + 0.30 * border_lap)
    return {
        "global_lap": global_lap,
        "center_lap": center_lap,
        "border_lap": border_lap,
        "max_patch_lap": max_patch_lap,
        "subject_lap": subject_lap,
        "edge_sharpness": edge_sharpness,
        "motion_ratio": motion_ratio,
        "bokeh_score": bokeh_score,
        "border_flat_ratio": border_flat_ratio,
        "border_white_ratio": border_white_ratio,
        "border_std": border_std,
        "night_bokeh_orbs": night_bokeh_orbs,
        "has_subject_cue": has_subject_cue,
        "is_landscape_scene": is_landscape_scene,
        "used_face_mask": 1.0 if used_face_mask else 0.0,
    }


def format_blur_metrics_tooltip(record: PhotoRecord) -> str:
    """Build a human-readable metric tooltip explaining why a photo was classified as sharp, bokeh, or blurry."""
    btype = getattr(record, "blur_type", "sharp") or "sharp"
    blabel = getattr(record, "blur_type_label", "") or BLUR_TYPE_LABELS.get(btype, btype)
    c_lap = float(getattr(record, "center_sharpness", 0.0) or 0.0)
    b_lap = float(getattr(record, "border_sharpness", 0.0) or 0.0)
    mp_lap = float(getattr(record, "max_patch_lap", 0.0) or 0.0)
    m_ratio = float(getattr(record, "motion_ratio", 1.0) or 1.0)
    e_sharp = float(getattr(record, "edge_sharpness", 0.0) or 0.0)
    zone = "Face BBox" if getattr(record, "subject_zone_source", "center_box") == "face_bbox" else "Center Zone"
    return (
        f"{blabel} [{btype}] ({zone}) | "
        f"center_lap={c_lap:.1f}, border_lap={b_lap:.1f}, max_patch_lap={mp_lap:.1f}, "
        f"motion_ratio={m_ratio:.2f}, edge_sharpness={e_sharp:.1f}"
    )


def classify_blur_type(
    global_lap: float,
    center_lap: float,
    border_lap: float,
    subject_lap: float,
    motion_ratio: float,
    bokeh_score: float,
    threshold: float,
    border_flat_ratio: float = 0.0,
    border_white_ratio: float = 0.0,
    border_std: float = 25.0,
    sensitivity_mult: float = 1.0,
    edge_sharpness: float = 0.0,
    has_bokeh_subject: Optional[bool] = None,
    night_bokeh_orbs: Optional[bool] = None,
    is_landscape_scene: bool = False,
    max_patch_lap: float = 0.0,
    used_face_mask: bool = False,
) -> tuple[str, str]:
    """Classify photo into one of 6 photography focus/blur categories with strict bokeh,
    Face-BBox subject focus, motion-shake vs bokeh separation, and smooth-sky protection.
    """
    t = max(10.0, float(threshold))
    subj = center_lap if used_face_mask else max(center_lap, subject_lap)
    peak_patch = max(center_lap, max_patch_lap) if max_patch_lap > 0.0 else subj
    # Flat graphic / white studio background / screenshot / meme guard
    is_flat_graphic_bg = (
        border_flat_ratio >= 0.35
        or border_white_ratio >= 0.25
        or border_lap < 4.0
    )
    # True melted/blurred background: absolute ceiling AND significantly softer than subject
    border_cap = min(t * 1.4, 120.0) * sensitivity_mult
    bg_truly_blurred = border_lap < border_cap and border_lap < subj * 0.30

    # 1. Back-focus (background genuinely sharp & textured, subject/face clearly soft)
    if (
        not is_flat_graphic_bg
        and border_lap >= max(t * 1.2, 40.0)
        and border_std >= 18.0
        and center_lap < t * (0.85 if used_face_mask else 0.60)
        and center_lap < border_lap * (0.55 if used_face_mask else 0.40)
        and (used_face_mask or subject_lap < border_lap * 0.80)
    ):
        return "back_focus", BLUR_TYPE_LABELS["back_focus"]

    # Motion-shake & whole-frame soft-blur guards so smeared/soft images never leak into bokeh/portrait_dof
    is_strong_motion_shake = (
        motion_ratio >= 1.45
        and peak_patch < max(t * 1.45, 155.0)
        and (edge_sharpness <= 0.0 or edge_sharpness < t * 1.35)
    )
    no_crisp_patch = (
        max_patch_lap > 0.0
        and max_patch_lap < max(t * 1.15, 115.0)
        and (edge_sharpness <= 0.0 or edge_sharpness < t * 1.15)
    )
    if is_strong_motion_shake and global_lap < t and subj < t * 1.25:
        return "motion_blur", BLUR_TYPE_LABELS["motion_blur"]

    # 2. Intentional Bokeh — STRICT GATE:
    #    (a) Portrait/Macro Bokeh: clear subject (person/animal/flower) AND genuinely crisp close-up subject sharpness
    #        above minimum threshold (blocks fog/mist/open sea/distant boat, motion shake, and whole-frame soft blur).
    #    (b) Night Bokeh: dark background + genuine circular bright specular highlights only.
    #    (c) NEVER classify Landscape / Wide Scene / Sea / Sky / Fog as bokeh!
    min_subject_sharpness = max(t * 1.35, 140.0)
    is_night_bokeh = (
        bool(night_bokeh_orbs)
        and not is_flat_graphic_bg
        and not is_strong_motion_shake
        and not no_crisp_patch
        and subj >= t * 1.05
        and bg_truly_blurred
        and 0.012 <= bokeh_score <= 0.25
        and border_std >= 18.0
    )
    # When called directly in unit tests (has_bokeh_subject is None & night_bokeh_orbs is None),
    # fall back to orb-based bokeh check; on real images both flags are explicitly computed.
    is_subject_bokeh = (
        not is_landscape_scene
        and not is_flat_graphic_bg
        and not is_strong_motion_shake
        and not no_crisp_patch
        and center_lap >= min_subject_sharpness
        and subj >= min_subject_sharpness
        and bg_truly_blurred
        and border_lap < subj * 0.25
        and border_std >= 20.0
        and border_flat_ratio < 0.30
        and (
            (has_bokeh_subject is True)
            or (has_bokeh_subject is None and night_bokeh_orbs is None and 0.015 <= bokeh_score <= 0.28)
        )
    )
    if is_night_bokeh or is_subject_bokeh:
        return "bokeh", BLUR_TYPE_LABELS["bokeh"]

    # 3. Portrait / Shallow Depth of Field (sharp subject + clearly softer photographic background, never wide sea/fog)
    if (
        not is_landscape_scene
        and not is_flat_graphic_bg
        and not is_strong_motion_shake
        and not no_crisp_patch
        and center_lap >= max(t * 1.15, 120.0)
        and subj >= max(t * 1.15, 120.0)
        and bg_truly_blurred
        and (has_bokeh_subject is None or has_bokeh_subject is True)
    ):
        return "portrait_dof", BLUR_TYPE_LABELS["portrait_dof"]

    # 4. Sharp all over — includes sharp photos with large smooth sky / plain background!
    #    When Face BBox is active (used_face_mask=True), never let global_lap or background edge_sharpness
    #    override a soft face (center_lap < t), preventing back-focused portraits from leaking into "sharp".
    if (
        (global_lap >= t and (not used_face_mask or center_lap >= t))
        or subj >= t
        or (
            center_lap >= t * 0.85
            and border_lap >= t * 0.55
            and (not used_face_mask or center_lap >= t or border_lap <= center_lap * 1.25)
        )
        or (
            edge_sharpness >= t * 1.15
            and subj >= t * 0.65
            and not is_strong_motion_shake
            and (not used_face_mask or center_lap >= t)
        )
        or (is_flat_graphic_bg and subj >= t * 0.85)
    ):
        return "sharp", BLUR_TYPE_LABELS["sharp"]

    # 5. Motion blur / camera shake (soft everywhere + directional smear)
    if motion_ratio >= 1.32:
        return "motion_blur", BLUR_TYPE_LABELS["motion_blur"]
    # 6. Out-of-focus / general soft blur
    return "soft_blur", BLUR_TYPE_LABELS["soft_blur"]


def _compute_ear(landmarks: list, indices: tuple[int, int, int, int, int, int], w: int, h: int) -> float:
    """Compute Eye Aspect Ratio (EAR) from 6 eye landmarks."""
    pts = [np.array([landmarks[i].x * w, landmarks[i].y * h], dtype=np.float64) for i in indices]
    v1 = np.linalg.norm(pts[1] - pts[5])
    v2 = np.linalg.norm(pts[2] - pts[4])
    horiz = np.linalg.norm(pts[0] - pts[3])
    if horiz <= 1e-6:
        return 1.0
    return float((v1 + v2) / (2.0 * horiz))


def _compute_smile_from_landmarks(landmarks: list, w: int, h: int) -> float:
    """Estimate smile intensity (0..1) from mouth corner width and elevation landmarks."""
    if len(landmarks) <= 454:
        return 0.0
    left_c = (landmarks[61].x * w, landmarks[61].y * h)
    right_c = (landmarks[291].x * w, landmarks[291].y * h)
    upper_lip = (landmarks[13].x * w, landmarks[13].y * h)
    lower_lip = (landmarks[14].x * w, landmarks[14].y * h)
    left_cheek = (landmarks[234].x * w, landmarks[234].y * h)
    right_cheek = (landmarks[454].x * w, landmarks[454].y * h)

    face_w = float(np.hypot(right_cheek[0] - left_cheek[0], right_cheek[1] - left_cheek[1]))
    mouth_w = float(np.hypot(right_c[0] - left_c[0], right_c[1] - left_c[1]))
    if face_w <= 1e-6:
        return 0.0

    width_ratio = mouth_w / face_w
    lip_mid_y = (upper_lip[1] + lower_lip[1]) / 2.0
    corners_y = (left_c[1] + right_c[1]) / 2.0
    lift_norm = max(0.0, (lip_mid_y - corners_y) / max(1.0, face_w))

    width_score = max(0.0, min(1.0, (width_ratio - 0.38) / 0.14))
    lift_score = max(0.0, min(1.0, lift_norm / 0.035))
    return round(min(1.0, (width_score * 0.65) + (lift_score * 0.35)), 3)


def evaluate_eye_state(
    blink_score: Optional[float],
    smile_score: Optional[float],
    eye_squint_score: Optional[float] = None,
    cheek_squint_score: Optional[float] = None,
    blink_threshold: float = config.EYE_BLINK_BLENDSHAPE_THRESHOLD,
) -> tuple[bool, bool]:
    """Distinguish true closed eyes from a happy smiling squint ('ยิ้มตาหยี').

    Returns (eyes_closed, is_smiling_squint).
    """
    if blink_score is None:
        return False, False
    blink_val = float(blink_score)
    if blink_val < float(blink_threshold):
        return False, False

    smile_val = float(smile_score or 0.0)
    squint_val = max(float(eye_squint_score or 0.0), float(cheek_squint_score or 0.0))

    if smile_val >= 0.45 and (blink_val < 0.86 or squint_val >= 0.30):
        return False, True

    return True, False


def ensure_face_landmarker_model(
    status_callback: Optional[Callable[[str], None]] = None,
) -> Optional[Path]:
    """Ensure the official MediaPipe face_landmarker.task model is downloaded locally."""
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    model_path = config.MODELS_DIR / config.FACE_LANDMARKER_MODEL_FILENAME
    if model_path.exists() and model_path.stat().st_size > 100_000:
        return model_path

    if status_callback:
        status_callback("Downloading MediaPipe FaceLandmarker model...")
    try:
        tmp_path = model_path.with_suffix(".tmp")
        urllib.request.urlretrieve(config.FACE_LANDMARKER_MODEL_URL, str(tmp_path))
        tmp_path.replace(model_path)
        return model_path
    except Exception:
        return None


class BlurAndEyeDetector:
    """Detects blurry photos (OpenCV) and closed eyes on faces (MediaPipe)."""

    def __init__(
        self,
        blur_threshold: float = config.DEFAULT_BLUR_THRESHOLD,
        blink_threshold: float = config.EYE_BLINK_BLENDSHAPE_THRESHOLD,
        ear_threshold: float = config.EYE_AR_THRESHOLD,
        blur_mode: str = "protect_bokeh",
        status_callback: Optional[Callable[[str], None]] = None,
        bokeh_sensitivity: Optional[str] = None,
    ) -> None:
        self.blur_threshold = float(blur_threshold)
        self.blink_threshold = float(blink_threshold)
        self.ear_threshold = float(ear_threshold)
        self.blur_mode = blur_mode or "protect_bokeh"
        self.bokeh_sensitivity = str(bokeh_sensitivity or getattr(config, "BOKEH_SENSITIVITY", "medium")).lower()
        self.sensitivity_mult = get_bokeh_sensitivity_mult(self.bokeh_sensitivity)

        self._mp = None
        self._backend = "none"
        self._landmarker = None
        self._face_mesh = None
        self._mp_initialized = False
        self._status_callback = status_callback
        self._last_smile_score: Optional[float] = None
        self._last_is_smiling_squint: bool = False

    def _ensure_mediapipe(self) -> None:
        if self._mp_initialized:
            return
        self._mp_initialized = True
        self._init_mediapipe(status_callback=self._status_callback)

    def _init_mediapipe(self, status_callback: Optional[Callable[[str], None]] = None) -> None:
        """Initialize MediaPipe Tasks FaceLandmarker (preferred in MP 0.10+/1.x) or legacy FaceMesh."""
        try:
            import mediapipe as mp

            self._mp = mp
        except Exception:
            self._backend = "none"
            return

        # 1. Preferred modern MediaPipe Tasks API (supports blendshapes for eyeBlinkLeft/Right)
        try:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            model_path = ensure_face_landmarker_model(status_callback=status_callback)
            if model_path is not None:
                options = mp_vision.FaceLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                    running_mode=mp_vision.RunningMode.IMAGE,
                    output_face_blendshapes=True,
                    output_facial_transformation_matrixes=False,
                    num_faces=5,
                    min_face_detection_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                    min_face_presence_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                )
                self._landmarker = mp_vision.FaceLandmarker.create_from_options(options)
                self._backend = "tasks"
                return
        except Exception:
            self._landmarker = None

        # 2. Fallback to legacy mp.solutions.face_mesh (older MediaPipe <= 0.10.21)
        try:
            if hasattr(self._mp, "solutions") and hasattr(self._mp.solutions, "face_mesh"):
                self._face_mesh = self._mp.solutions.face_mesh.FaceMesh(
                    static_image_mode=True,
                    max_num_faces=5,
                    refine_landmarks=True,
                    min_detection_confidence=config.FACE_DETECTION_MIN_CONFIDENCE,
                )
                self._backend = "solutions"
                return
        except Exception:
            self._face_mesh = None

        self._backend = "none"

    def close(self) -> None:
        """Release underlying MediaPipe resources and reclaim RAM immediately."""
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        if self._face_mesh is not None:
            try:
                self._face_mesh.close()
            except Exception:
                pass
            self._face_mesh = None
        self._mp = None
        self._backend = "none"
        self._mp_initialized = False
        gc.collect()

    def __enter__(self) -> "BlurAndEyeDetector":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _detect_faces_with_boxes(
        self,
        bgr_image: np.ndarray,
    ) -> tuple[int, bool, Optional[float], Optional[float], list[tuple[int, int, int, int]]]:
        """Run MediaPipe face & eye analysis and return face bounding boxes (x1, y1, x2, y2)."""
        self._ensure_mediapipe()
        if self._backend == "none":
            return 0, False, None, None, []

        rgb = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB)
        h, w = bgr_image.shape[:2]

        face_landmarks_list = []
        blendshapes_list = []

        if self._backend == "tasks" and self._landmarker is not None:
            try:
                mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
                result = self._landmarker.detect(mp_image)
                face_landmarks_list = list(result.face_landmarks or [])
                blendshapes_list = list(result.face_blendshapes or [])
            except Exception:
                return 0, False, None, None, []

        elif self._backend == "solutions" and self._face_mesh is not None:
            try:
                result = self._face_mesh.process(rgb)
                if result.multi_face_landmarks:
                    face_landmarks_list = [fl.landmark for fl in result.multi_face_landmarks]
            except Exception:
                return 0, False, None, None, []

        faces_detected = len(face_landmarks_list)
        if faces_detected == 0:
            return 0, False, None, None, []

        any_eyes_closed = False
        any_smiling_squint = False
        max_blink_score: Optional[float] = None
        max_smile_score: Optional[float] = None
        face_sharpness_values: list[float] = []
        face_boxes: list[tuple[int, int, int, int]] = []

        for idx, landmarks in enumerate(face_landmarks_list):
            xs = [lm.x * w for lm in landmarks]
            ys = [lm.y * h for lm in landmarks]
            x1 = max(0, int(min(xs)) - 10)
            y1 = max(0, int(min(ys)) - 10)
            x2 = min(w, int(max(xs)) + 10)
            y2 = min(h, int(max(ys)) + 10)
            if x2 - x1 >= 24 and y2 - y1 >= 24:
                face_boxes.append((x1, y1, x2, y2))
                face_crop = bgr_image[y1:y2, x1:x2]
                face_sharpness_values.append(compute_laplacian_variance(face_crop))

            face_closed = False
            face_smiling_squint = False
            blink_val: Optional[float] = None
            smile_val: Optional[float] = None
            eye_squint_val: Optional[float] = None
            cheek_squint_val: Optional[float] = None

            if idx < len(blendshapes_list) and blendshapes_list[idx]:
                scores = {cat.category_name: float(cat.score) for cat in blendshapes_list[idx]}
                if "mouthSmileLeft" in scores or "mouthSmileRight" in scores:
                    smile_val = (scores.get("mouthSmileLeft", 0.0) + scores.get("mouthSmileRight", 0.0)) / 2.0
                if "eyeSquintLeft" in scores or "eyeSquintRight" in scores:
                    eye_squint_val = (scores.get("eyeSquintLeft", 0.0) + scores.get("eyeSquintRight", 0.0)) / 2.0
                if "cheekSquintLeft" in scores or "cheekSquintRight" in scores:
                    cheek_squint_val = (scores.get("cheekSquintLeft", 0.0) + scores.get("cheekSquintRight", 0.0)) / 2.0
                if "eyeBlinkLeft" in scores and "eyeBlinkRight" in scores:
                    left_b = scores["eyeBlinkLeft"]
                    right_b = scores["eyeBlinkRight"]
                    blink_val = min(left_b, right_b)
                    face_closed, face_smiling_squint = evaluate_eye_state(
                        blink_val,
                        smile_val,
                        eye_squint_score=eye_squint_val,
                        cheek_squint_score=cheek_squint_val,
                        blink_threshold=self.blink_threshold,
                    )

            if blink_val is None and len(landmarks) > max(_LEFT_EYE_IDX + _RIGHT_EYE_IDX):
                left_ear = _compute_ear(landmarks, _LEFT_EYE_IDX, w, h)
                right_ear = _compute_ear(landmarks, _RIGHT_EYE_IDX, w, h)
                avg_ear = (left_ear + right_ear) / 2.0
                blink_val = max(0.0, min(1.0, 1.0 - (avg_ear / 0.35)))
                if smile_val is None:
                    smile_val = _compute_smile_from_landmarks(landmarks, w, h)
                if max(left_ear, right_ear) < self.ear_threshold:
                    if smile_val >= 0.45 and max(left_ear, right_ear) >= (self.ear_threshold * 0.55):
                        face_closed = False
                        face_smiling_squint = True
                    else:
                        face_closed = True

            if blink_val is not None:
                max_blink_score = blink_val if max_blink_score is None else max(max_blink_score, blink_val)
            if smile_val is not None:
                max_smile_score = smile_val if max_smile_score is None else max(max_smile_score, smile_val)
            if face_closed:
                any_eyes_closed = True
            if face_smiling_squint:
                any_smiling_squint = True

        self._last_smile_score = max_smile_score
        self._last_is_smiling_squint = any_smiling_squint
        best_face_lap = max(face_sharpness_values) if face_sharpness_values else None
        return faces_detected, any_eyes_closed, max_blink_score, best_face_lap, face_boxes

    def _analyze_faces(
        self,
        bgr_image: np.ndarray,
    ) -> tuple[int, bool, Optional[float], Optional[float]]:
        """Run MediaPipe face & eye analysis (lazy-loaded on first face check)."""
        n_faces, eyes_closed, blink, face_lap, _boxes = self._detect_faces_with_boxes(bgr_image)
        return n_faces, eyes_closed, blink, face_lap

    def _apply_thresholds(self, record: PhotoRecord) -> PhotoRecord:
        """Apply multi-level blur & closed-eye thresholds to already-computed measurements."""
        reasons: list[str] = []
        used_face_mask = getattr(record, "subject_zone_source", "center_box") == "face_bbox"
        c_lap = record.center_sharpness if record.center_sharpness > 0 else record.effective_sharpness
        b_lap = record.border_sharpness if record.border_sharpness > 0 else record.laplacian_var
        if used_face_mask:
            subject_lap = max(c_lap, record.face_laplacian_var or 0.0)
        else:
            subject_lap = max(
                record.center_sharpness or 0.0,
                record.face_laplacian_var or 0.0,
                record.effective_sharpness or 0.0,
            )
        btype, blabel = classify_blur_type(
            global_lap=record.laplacian_var,
            center_lap=c_lap,
            border_lap=b_lap,
            subject_lap=subject_lap,
            motion_ratio=record.motion_ratio or 1.0,
            bokeh_score=record.bokeh_score or 0.0,
            threshold=self.blur_threshold,
            border_flat_ratio=getattr(record, "border_flat_ratio", 0.0),
            border_white_ratio=getattr(record, "border_white_ratio", 0.0),
            border_std=getattr(record, "border_std", 25.0),
            sensitivity_mult=self.sensitivity_mult,
            edge_sharpness=getattr(record, "edge_sharpness", 0.0),
            has_bokeh_subject=getattr(record, "has_bokeh_subject", None),
            night_bokeh_orbs=getattr(record, "night_bokeh_orbs", None),
            is_landscape_scene=bool(getattr(record, "is_landscape_scene", False)),
            max_patch_lap=float(getattr(record, "max_patch_lap", 0.0) or 0.0),
            used_face_mask=used_face_mask,
        )
        record.blur_type = btype
        record.blur_type_label = blabel

        if self.blur_mode == "strict":
            is_blur = (record.laplacian_var < self.blur_threshold) or (btype in ("back_focus", "motion_blur", "soft_blur"))
        elif self.blur_mode == "shake_only":
            is_blur = btype in ("motion_blur", "soft_blur")
        else:
            # protect_bokeh (default): keep bokeh & portrait_dof, reject back_focus / motion_blur / soft_blur
            is_blur = btype in ("back_focus", "motion_blur", "soft_blur")

        record.is_blurry = is_blur
        if is_blur:
            m_ratio = float(record.motion_ratio or 1.0)
            if btype == "back_focus":
                reasons.append(f"{blabel} (หน้า {c_lap:.0f} / หลัง {b_lap:.0f})")
            elif btype == "motion_blur":
                if c_lap < self.blur_threshold:
                    reasons.append(
                        f"{blabel} (motion_ratio={m_ratio:.2f}, ความคมจุดโฟกัส {c_lap:.1f} < {self.blur_threshold:.1f})"
                    )
                else:
                    reasons.append(
                        f"{blabel} (motion_ratio={m_ratio:.2f}, ความคมจุดโฟกัส {c_lap:.1f}, ทั้งภาพ {record.laplacian_var:.1f})"
                    )
            elif btype == "soft_blur":
                compared_lap = c_lap if c_lap < self.blur_threshold else min(c_lap, record.laplacian_var)
                reasons.append(f"{blabel} (ความคมจุดโฟกัส {compared_lap:.1f} < {self.blur_threshold:.1f})")
            else:
                reasons.append(f"{blabel} (ความคมทั้งภาพ {record.laplacian_var:.1f} < {self.blur_threshold:.1f})")

        if record.eyes_closed:
            reasons.append("Closed eyes detected")

        record.is_blurry_or_closed_eyes = record.is_blurry or record.eyes_closed
        record.reject_reason = "; ".join(reasons)
        if record.is_blurry_or_closed_eyes:
            record.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
        elif record.category == config.FOLDER_BLURRY_OR_CLOSED_EYES:
            record.category = ""
        return record

    def analyze_photo(self, record: PhotoRecord) -> PhotoRecord:
        """Analyze a single PhotoRecord for multi-level photography blur and closed eyes."""
        bgr = _read_bgr_image(record.path)
        if bgr is None or bgr.size == 0 or bgr.ndim < 2:
            record.is_blurry = True
            record.is_blurry_or_closed_eyes = True
            record.blur_type = "soft_blur"
            record.blur_type_label = BLUR_TYPE_LABELS["soft_blur"]
            record.reject_reason = "Unreadable image"
            record.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            return record

        try:
            resized = _resize_for_analysis(bgr, max_dim=1280)
            faces_detected, eyes_closed, blink_score, face_lap, face_boxes = self._detect_faces_with_boxes(resized)
            metrics = analyze_photography_blur(
                resized,
                sensitivity_mult=self.sensitivity_mult,
                face_boxes=face_boxes if face_boxes else None,
            )
            full_lap = metrics["global_lap"]

            record.laplacian_var = round(full_lap, 2)
            record.center_sharpness = round(metrics["center_lap"], 2)
            record.border_sharpness = round(metrics["border_lap"], 2)
            record.edge_sharpness = round(metrics.get("edge_sharpness", 0.0), 2)
            record.max_patch_lap = round(metrics.get("max_patch_lap", 0.0), 2)
            record.subject_zone_source = "face_bbox" if metrics.get("used_face_mask", 0.0) >= 0.5 else "center_box"
            record.motion_ratio = round(metrics["motion_ratio"], 3)
            record.bokeh_score = round(metrics["bokeh_score"], 4)
            record.border_flat_ratio = round(metrics["border_flat_ratio"], 4)
            record.border_white_ratio = round(metrics["border_white_ratio"], 4)
            record.border_std = round(metrics["border_std"], 2)
            record.night_bokeh_orbs = bool(metrics.get("night_bokeh_orbs", 0.0) >= 0.5)
            record.is_landscape_scene = bool(metrics.get("is_landscape_scene", 0.0) >= 0.5)
            # Only treat a detected face as bokeh subject if it's not an open sea/fog landscape OR face is genuinely crisp close-up
            face_close_up = faces_detected > 0 and (
                (not record.is_landscape_scene) or ((face_lap or 0.0) >= max(self.blur_threshold * 1.5, 160.0))
            )
            record.has_bokeh_subject = bool(face_close_up or metrics.get("has_subject_cue", 0.0) >= 0.5)
            record.face_laplacian_var = round(face_lap, 2) if face_lap is not None else None
            effective = (
                max(metrics["subject_lap"], face_lap or 0.0)
                if record.subject_zone_source == "face_bbox"
                else max(full_lap, metrics["subject_lap"], face_lap or 0.0)
            )
            record.effective_sharpness = round(effective, 2)
            record.faces_detected = faces_detected
            record.eyes_closed = eyes_closed
            record.eye_blink_score = round(blink_score, 3) if blink_score is not None else None
            record.smile_score = round(self._last_smile_score, 3) if self._last_smile_score is not None else None
            record.is_smiling_squint = bool(self._last_is_smiling_squint)
            record.blur_cached = False

            return self._apply_thresholds(record)
        except Exception:
            record.is_blurry = True
            record.is_blurry_or_closed_eyes = True
            record.blur_type = "soft_blur"
            record.blur_type_label = BLUR_TYPE_LABELS["soft_blur"]
            record.reject_reason = "Unreadable image"
            record.category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            return record

    def _hydrate_from_cache(self, record: PhotoRecord, cached_row: dict) -> PhotoRecord:
        """Populate blur/eye measurements from SQLite cache and evaluate current threshold."""
        record.laplacian_var = float(cached_row.get("laplacian_var") or 0.0)
        face_lap = cached_row.get("face_laplacian_var")
        record.face_laplacian_var = float(face_lap) if face_lap is not None else None
        record.effective_sharpness = float(cached_row.get("effective_sharpness") or record.laplacian_var)
        record.faces_detected = int(cached_row.get("faces_detected") or 0)
        record.eyes_closed = bool(cached_row.get("eyes_closed") or 0)
        blink = cached_row.get("eye_blink_score")
        record.eye_blink_score = float(blink) if blink is not None else None
        for fld, default in (
            ("center_sharpness", 0.0),
            ("border_sharpness", 0.0),
            ("edge_sharpness", 0.0),
            ("max_patch_lap", 0.0),
            ("motion_ratio", 1.0),
            ("bokeh_score", 0.0),
            ("border_flat_ratio", 0.0),
            ("border_white_ratio", 0.0),
            ("border_std", 25.0),
        ):
            val = cached_row.get(fld)
            if val is not None:
                setattr(record, fld, float(val))
            elif not getattr(record, fld, None):
                setattr(record, fld, default)
        if cached_row.get("subject_zone_source"):
            record.subject_zone_source = str(cached_row["subject_zone_source"])
        elif record.faces_detected > 0:
            record.subject_zone_source = "face_bbox"
        else:
            record.subject_zone_source = "center_box"
        has_subj_val = cached_row.get("has_bokeh_subject")
        record.has_bokeh_subject = bool(has_subj_val) if has_subj_val is not None else None
        night_orbs_val = cached_row.get("night_bokeh_orbs")
        record.night_bokeh_orbs = bool(night_orbs_val) if night_orbs_val is not None else None
        landscape_val = cached_row.get("is_landscape_scene")
        record.is_landscape_scene = bool(landscape_val) if landscape_val is not None else False
        record.blur_cached = True
        return self._apply_thresholds(record)

    def analyze_batch(
        self,
        records: list[PhotoRecord],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        pause_check: Optional[Callable[[], bool]] = None,
        cache_manager: Optional["CacheManager"] = None,
        input_dir: Optional[Path | str] = None,
        on_item_classified: Optional[Callable[[PhotoRecord], None]] = None,
    ) -> tuple[list[PhotoRecord], list[PhotoRecord]]:
        """Analyze all photos, returning (valid_photos, blurry_or_closed_eye_photos)."""
        valid: list[PhotoRecord] = []
        rejected: list[PhotoRecord] = []
        total = len(records)

        for idx, rec in enumerate(records, start=1):
            if pause_check and pause_check():
                break
            if cancel_check and cancel_check():
                break

            cached_row = None
            if cache_manager is not None and input_dir is not None and rec.file_size > 0:
                cached_row = cache_manager.get_cached_photo_row(
                    input_dir, rec.path, rec.file_size, rec.mtime_ns
                )

            if cached_row is not None and int(cached_row.get("blur_done") or 0) == 1:
                self._hydrate_from_cache(rec, cached_row)
                tag = "[Cached] "
            else:
                self.analyze_photo(rec)
                if cache_manager is not None and input_dir is not None:
                    cache_manager.save_blur_result(input_dir, rec)
                tag = ""

            if rec.is_blurry_or_closed_eyes:
                rejected.append(rec)
                if on_item_classified:
                    on_item_classified(rec)
            else:
                valid.append(rec)

            if progress_callback:
                progress_callback(
                    idx,
                    max(1, total),
                    f"{tag}Blur & Eye check ({idx}/{total}): {rec.path.name}",
                )

            # Check pause right after finishing & committing current file
            if pause_check and pause_check():
                break
            if cancel_check and cancel_check():
                break

        return valid, rejected

# --- v1.8.0.90 sky/water exclusion patch ---
def _compute_smooth_exclusion_mask(gray_img):
    try:
        import cv2
        import numpy as np
        gx = cv2.Sobel(gray_img, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray_img, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        textured = mag > 12.0
        if np.count_nonzero(textured) >= max(50, int(gray_img.size * 0.015)):
            return textured
    except Exception:
        pass
    return None

