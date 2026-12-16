"""Duplicate detection (ImageHash pHash) and burst/set grouping (SigLIP + time gap) with cache & pause support."""

from __future__ import annotations

import gc
import hashlib
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import imagehash
import numpy as np
from PIL import Image, ImageOps

import config
from core.image_loader import open_pil_image
from core.models import PhotoRecord, PhotoSet

if TYPE_CHECKING:
    from core.cache_manager import CacheManager


def _extract_lite_visual_embedding(image_path: Path) -> np.ndarray:
    """Fast 32-bit / Lite Mode visual descriptor (RGB histograms + 8x8 spatial luma, L2-normalized)."""
    img = _open_rgb_image(image_path)
    if img is None:
        vec = np.zeros(112, dtype=np.float32)
        vec[0] = 1.0
        return vec
    try:
        small = img.resize((64, 64), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32)
        hists = []
        for ch in range(3):
            h, _ = np.histogram(arr[:, :, ch], bins=16, range=(0.0, 256.0))
            hists.append(h.astype(np.float32))
        gray = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2])
        spatial = gray.reshape(8, 8, 8, 8).mean(axis=(1, 3)).ravel() / 255.0
        vec = np.concatenate(hists + [spatial.astype(np.float32)]).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        return (vec / norm).astype(np.float32) if norm > 0 else vec
    except Exception:
        vec = np.zeros(112, dtype=np.float32)
        vec[0] = 1.0
        return vec


def _compute_phash_obj(img: Image.Image, hash_size: int = 8) -> imagehash.ImageHash:
    """Compute perceptual hash using OpenCV DCT (zero SciPy dependency, 5x faster & ~45MB smaller bundle)."""
    highfreq_factor = 4
    img_size = hash_size * highfreq_factor
    gray_img = img.convert("L").resize((img_size, img_size), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray_img, dtype=np.float32)
    dct = cv2.dct(pixels)
    dct_lowfreq = dct[:hash_size, :hash_size]
    med = float(np.median(dct_lowfreq))
    diff = dct_lowfreq > med
    return imagehash.ImageHash(diff)


def _open_rgb_image(image_path: Path) -> Optional[Image.Image]:
    """Open an image (including Apple .HEIC/.HEIF) as EXIF-oriented RGB."""
    try:
        with open_pil_image(image_path) as img:
            img = ImageOps.exif_transpose(img)
            return img.convert("RGB")
    except Exception:
        return None


def _compute_file_sha256(image_path: Path) -> str:
    """Compute exact SHA-256 hex digest of a file for 100% certain exact-duplicate detection."""
    try:
        h = hashlib.sha256()
        with open(image_path, "rb") as fp:
            while True:
                chunk = fp.read(131072)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _aspect_ratios_close(
    a: PhotoRecord,
    b: PhotoRecord,
    max_diff: float = config.DUPLICATE_MAX_ASPECT_RATIO_DIFF,
) -> bool:
    """Return True if both images have close aspect ratios (or dimensions are unavailable)."""
    if a.width > 0 and a.height > 0 and b.width > 0 and b.height > 0:
        ar1 = float(a.width) / float(a.height)
        ar2 = float(b.width) / float(b.height)
        denom = max(ar1, ar2, 1e-6)
        return (abs(ar1 - ar2) / denom) <= max_diff
    return True


def find_duplicates_phash(
    records: list[PhotoRecord],
    max_distance: int = config.PHASH_MAX_DISTANCE,
    hash_size: int = config.PHASH_HASH_SIZE,
    similarity_threshold: float = config.DUPLICATE_SIMILARITY_THRESHOLD,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    pause_check: Optional[Callable[[], bool]] = None,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
    on_item_classified: Optional[Callable[[PhotoRecord], None]] = None,
) -> tuple[list[PhotoRecord], list[PhotoRecord]]:
    """Detect duplicate/near-duplicate photos using Exact SHA-256 + strict pHash + >=0.96 visual similarity + aspect ratio.

    Assigns a shared `dup_group_id` (>= 2 photos per group) to both the kept original and its duplicates.
    """
    unique_records: list[PhotoRecord] = []
    unique_hashes: list[imagehash.ImageHash] = []
    unique_sha256: list[str] = []
    unique_visual_vecs: list[Optional[np.ndarray]] = []
    duplicates: list[PhotoRecord] = []
    next_dup_group_id = 1
    group_members: dict[int, list[PhotoRecord]] = {}

    total = len(records)
    for idx, rec in enumerate(records, start=1):
        if pause_check and pause_check():
            break
        if cancel_check and cancel_check():
            break

        phash_obj: Optional[imagehash.ImageHash] = None
        tag = ""

        # Check SQLite cache for precomputed pHash
        if cache_manager is not None and input_dir is not None and rec.file_size > 0:
            cached_row = cache_manager.get_cached_photo_row(
                input_dir, rec.path, rec.file_size, rec.mtime_ns
            )
            if cached_row and cached_row.get("phash"):
                try:
                    phash_obj = imagehash.hex_to_hash(str(cached_row["phash"]))
                    rec.phash = str(cached_row["phash"])
                    rec.phash_cached = True
                    tag = "[Cached] "
                except Exception:
                    phash_obj = None

        if phash_obj is None:
            img = _open_rgb_image(rec.path)
            if img is None:
                unique_records.append(rec)
                unique_hashes.append(imagehash.ImageHash(np.zeros((hash_size, hash_size), dtype=bool)))
                unique_sha256.append("")
                unique_visual_vecs.append(None)
                continue
            try:
                phash_obj = _compute_phash_obj(img, hash_size=hash_size)
            except Exception:
                unique_records.append(rec)
                unique_hashes.append(imagehash.ImageHash(np.zeros((hash_size, hash_size), dtype=bool)))
                unique_sha256.append("")
                unique_visual_vecs.append(None)
                continue
            rec.phash = str(phash_obj)
            rec.phash_cached = False
            if cache_manager is not None and input_dir is not None:
                cache_manager.save_phash(input_dir, rec)

        rec_sha = _compute_file_sha256(rec.path)
        rec_vec: Optional[np.ndarray] = None
        matched_index: Optional[int] = None
        matched_dist: int = max_distance + 1

        # 1. Exact SHA-256 byte-for-byte match first
        if rec_sha:
            for u_idx, existing_sha in enumerate(unique_sha256):
                if existing_sha and existing_sha == rec_sha:
                    matched_index = u_idx
                    matched_dist = 0
                    break

        # 2. Strict Perceptual Hash + Aspect Ratio + High Visual Similarity (>= 0.96)
        if matched_index is None:
            for u_idx, existing_hash in enumerate(unique_hashes):
                dist = int(phash_obj - existing_hash)
                if dist <= max_distance and dist < matched_dist:
                    existing_rec = unique_records[u_idx]
                    if not _aspect_ratios_close(rec, existing_rec):
                        continue
                    if rec_vec is None:
                        rec_vec = _extract_lite_visual_embedding(rec.path)
                    if unique_visual_vecs[u_idx] is None:
                        unique_visual_vecs[u_idx] = _extract_lite_visual_embedding(existing_rec.path)
                    sim = float(np.dot(rec_vec, unique_visual_vecs[u_idx]))
                    if sim >= similarity_threshold:
                        matched_dist = dist
                        matched_index = u_idx

        if matched_index is not None:
            existing_rec = unique_records[matched_index]
            gid = existing_rec.dup_group_id
            if gid is None:
                gid = next_dup_group_id
                next_dup_group_id += 1
                existing_rec.dup_group_id = gid
                group_members[gid] = [existing_rec]
            rec.dup_group_id = gid
            group_members[gid].append(rec)

            rec_rank = (rec.effective_sharpness, rec.width * rec.height, rec.file_size)
            existing_rank = (existing_rec.effective_sharpness, existing_rec.width * existing_rec.height, existing_rec.file_size)

            if rec_rank > existing_rank:
                unique_records[matched_index] = rec
                unique_hashes[matched_index] = phash_obj
                unique_sha256[matched_index] = rec_sha
                unique_visual_vecs[matched_index] = rec_vec
                existing_rec.is_duplicate = True
                existing_rec.duplicate_of = rec.path
                existing_rec.phash_distance = matched_dist
                existing_rec.category = config.FOLDER_DUPLICATES
                duplicates.append(existing_rec)
                if on_item_classified:
                    on_item_classified(existing_rec)
            else:
                rec.is_duplicate = True
                rec.duplicate_of = existing_rec.path
                rec.phash_distance = matched_dist
                rec.category = config.FOLDER_DUPLICATES
                duplicates.append(rec)
                if on_item_classified:
                    on_item_classified(rec)
        else:
            unique_records.append(rec)
            unique_hashes.append(phash_obj)
            unique_sha256.append(rec_sha)
            unique_visual_vecs.append(rec_vec)

        if progress_callback:
            progress_callback(
                idx,
                max(1, total),
                f"{tag}Duplicate check pHash ({idx}/{total}): {rec.path.name}",
            )

        if pause_check and pause_check():
            break
        if cancel_check and cancel_check():
            break

    # Finalize dup_group_size on every member of every valid duplicate group (>= 2 photos)
    for gid, members in group_members.items():
        sz = len(members)
        for m in members:
            m.dup_group_size = sz

    unique_records.sort(key=lambda r: (r.captured_at, r.path.name.lower()))
    return unique_records, duplicates


class SigLIPSetGrouper:
    """Groups continuous/burst photos using SigLIP visual embeddings and capture time gap."""

    def __init__(
        self,
        model_name: str = config.SIGLIP_MODEL_NAME,
        similarity_threshold: float = config.SIMILARITY_THRESHOLD,
        max_time_gap_seconds: float = config.MAX_TIME_GAP_SECONDS,
        batch_size: Optional[int] = None,
        embed_fn: Optional[Callable[[list[Path]], np.ndarray]] = None,
    ) -> None:
        self.model_name = model_name
        self.similarity_threshold = float(similarity_threshold)
        self.max_time_gap_seconds = float(max_time_gap_seconds)
        self._explicit_batch_size = max(1, int(batch_size)) if batch_size is not None else None
        self._embed_fn = embed_fn

        self._processor = None
        self._model = None
        self._device = None
        self._onnx_session = None
        self._onnx_input_name = ""
        self._onnx_input_size = 224

    def unload(self) -> None:
        """Unload ONNX / PyTorch vision models from RAM/VRAM immediately after scan completes."""
        self._onnx_session = None
        self._onnx_input_name = ""
        self._model = None
        self._processor = None
        self._device = None
        try:
            import torch  # type: ignore
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        gc.collect()

    def _try_load_onnx(self, status_callback: Optional[Callable[[str], None]] = None) -> bool:
        """Try loading lightweight ONNX Runtime vision encoder (on-demand from models/siglip_vision.onnx)."""
        if self._onnx_session is not None:
            return True
        if config.IS_32BIT:
            return False
        try:
            import onnxruntime as ort  # type: ignore
        except Exception:
            return False

        model_path = config.MODELS_DIR / getattr(config, "ONNX_VISION_MODEL_FILENAME", "siglip_vision.onnx")
        onnx_url = str(getattr(config, "ONNX_VISION_MODEL_URL", "") or "").strip()
        if not model_path.is_file() and onnx_url:
            try:
                config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
                if status_callback:
                    status_callback("Downloading lightweight ONNX Vision model on-demand...")
                tmp_p = model_path.with_suffix(".tmp")
                urllib.request.urlretrieve(onnx_url, str(tmp_p))
                tmp_p.replace(model_path)
            except Exception:
                return False

        if not model_path.is_file() or model_path.stat().st_size < 100_000:
            return False

        try:
            if status_callback:
                status_callback("Loading lightweight ONNX Runtime Vision model...")
            providers = ["DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
            avail = set(ort.get_available_providers() or ["CPUExecutionProvider"])
            chosen = [p for p in providers if p in avail] or ["CPUExecutionProvider"]
            self._onnx_session = ort.InferenceSession(str(model_path), providers=chosen)
            inp = self._onnx_session.get_inputs()[0]
            self._onnx_input_name = inp.name
            if len(inp.shape) >= 4 and isinstance(inp.shape[-1], int) and inp.shape[-1] > 0:
                self._onnx_input_size = int(inp.shape[-1])
            return True
        except Exception:
            self._onnx_session = None
            return False

    def _embed_onnx_batch(self, paths: list[Path]) -> np.ndarray:
        """Run lightweight ONNX Runtime inference on a batch of images."""
        sz = self._onnx_input_size or 224
        batch = []
        for p in paths:
            img = _open_rgb_image(p)
            if img is None:
                arr = np.zeros((3, sz, sz), dtype=np.float32)
            else:
                small = img.resize((sz, sz), Image.Resampling.BILINEAR)
                arr = (np.asarray(small, dtype=np.float32) / 255.0 - 0.5) / 0.5
                arr = np.transpose(arr, (2, 0, 1))
            batch.append(arr)
        inp_tensor = np.stack(batch, axis=0).astype(np.float32)
        outs = self._onnx_session.run(None, {self._onnx_input_name: inp_tensor})
        embs = np.asarray(outs[0], dtype=np.float32)
        if embs.ndim > 2:
            embs = embs.mean(axis=1)
        norms = np.linalg.norm(embs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return (embs / norms).astype(np.float32)

    def _effective_batch_size(self) -> int:
        if self._explicit_batch_size is not None:
            return self._explicit_batch_size
        if self._device is not None and self._device.type == "cuda":
            return config.SIGLIP_BATCH_SIZE_GPU
        return config.SIGLIP_BATCH_SIZE_CPU

    def _load_model(self, status_callback: Optional[Callable[[str], None]] = None) -> None:
        """Lazily load SigLIP processor and model."""
        if self._model is not None and self._processor is not None:
            return

        import torch
        from transformers import AutoModel, AutoProcessor

        self._device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if status_callback:
            status_callback(f"Loading SigLIP model ({self.model_name}) on {self._device.type.upper()}...")

        self._processor = AutoProcessor.from_pretrained(self.model_name)
        self._model = AutoModel.from_pretrained(self.model_name)
        self._model.to(self._device)
        self._model.eval()

    def _extract_embeddings(
        self,
        records: list[PhotoRecord],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        pause_check: Optional[Callable[[], bool]] = None,
        cache_manager: Optional["CacheManager"] = None,
        input_dir: Optional[Path | str] = None,
    ) -> Optional[np.ndarray]:
        """Extract or reuse cached L2-normalized SigLIP embeddings for all records.

        Returns None if cancelled/stopped mid-way.
        """
        total = len(records)
        if total == 0:
            return np.zeros((0, 1), dtype=np.float32)

        embeddings_by_idx: list[Optional[np.ndarray]] = [None] * total
        missing_indices: list[int] = []
        done_count = 0

        # 1. Load any already-cached SigLIP embeddings from SQLite
        for i, rec in enumerate(records):
            if pause_check and pause_check():
                return None
            if cancel_check and cancel_check():
                return None

            cached_vec: Optional[np.ndarray] = None
            if cache_manager is not None and input_dir is not None and rec.file_size > 0:
                cached_vec = cache_manager.get_embedding(input_dir, rec, self.model_name)

            if cached_vec is not None:
                norm = float(np.linalg.norm(cached_vec))
                if norm > 0:
                    cached_vec = (cached_vec / norm).astype(np.float32)
                embeddings_by_idx[i] = cached_vec
                rec.embedding_cached = True
                done_count += 1
                if progress_callback:
                    progress_callback(
                        done_count,
                        total,
                        f"[Cached] Loaded SigLIP embedding ({done_count}/{total}): {rec.path.name}",
                    )
            else:
                rec.embedding_cached = False
                missing_indices.append(i)

        # 2. Compute embeddings ONLY for photos not yet cached
        if missing_indices:
            if self._embed_fn is not None:
                batch_sz = self._explicit_batch_size or 1
                for start in range(0, len(missing_indices), batch_sz):
                    if pause_check and pause_check():
                        return None
                    if cancel_check and cancel_check():
                        return None

                    idxs = missing_indices[start : start + batch_sz]
                    batch_recs = [records[k] for k in idxs]
                    raw_embs = np.asarray(self._embed_fn([r.path for r in batch_recs]), dtype=np.float32)
                    if raw_embs.ndim == 1:
                        raw_embs = raw_embs.reshape(1, -1)
                    norms = np.linalg.norm(raw_embs, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    normed = (raw_embs / norms).astype(np.float32)

                    for local_j, rec_idx in enumerate(idxs):
                        vec = normed[local_j]
                        embeddings_by_idx[rec_idx] = vec
                        if cache_manager is not None and input_dir is not None:
                            cache_manager.save_embedding(input_dir, records[rec_idx], vec, self.model_name)
                        done_count += 1
                        if progress_callback:
                            progress_callback(
                                done_count,
                                total,
                                f"Extracting SigLIP embedding ({done_count}/{total}): {records[rec_idx].path.name}",
                            )

                    if pause_check and pause_check():
                        return None
                    if cancel_check and cancel_check():
                        return None
            else:
                use_onnx = False
                use_lite_fallback = (config.IS_32BIT or not config.ENABLE_HEAVY_AI_MODELS)

                def _status(msg: str) -> None:
                    if progress_callback:
                        progress_callback(done_count, total, msg)

                if not use_lite_fallback:
                    # 1. Prefer lightweight ONNX Runtime engine (low RAM, fast CPU/DirectML)
                    if self._try_load_onnx(status_callback=_status):
                        use_onnx = True
                    else:
                        # 2. Optional PyTorch/Transformers fallback (dev / full installs only)
                        try:
                            import torch  # noqa: F401
                            self._load_model(status_callback=_status)
                        except Exception:
                            use_lite_fallback = True

                if use_onnx:
                    onnx_model_tag = f"{self.model_name}::onnx"
                    batch_sz = self._explicit_batch_size or config.SIGLIP_BATCH_SIZE_CPU
                    for start in range(0, len(missing_indices), batch_sz):
                        if pause_check and pause_check():
                            return None
                        if cancel_check and cancel_check():
                            return None
                        idxs = missing_indices[start : start + batch_sz]
                        batch_recs = [records[k] for k in idxs]
                        normed = self._embed_onnx_batch([r.path for r in batch_recs])
                        for local_j, rec_idx in enumerate(idxs):
                            vec = normed[local_j]
                            embeddings_by_idx[rec_idx] = vec
                            if cache_manager is not None and input_dir is not None:
                                cache_manager.save_embedding(input_dir, records[rec_idx], vec, onnx_model_tag)
                            done_count += 1
                            if progress_callback:
                                progress_callback(
                                    done_count,
                                    total,
                                    f"ONNX visual grouping ({done_count}/{total}): {records[rec_idx].path.name}",
                                )
                elif use_lite_fallback:
                    lite_model_tag = f"{self.model_name}::lite"
                    for rec_idx in missing_indices:
                        if pause_check and pause_check():
                            return None
                        if cancel_check and cancel_check():
                            return None
                        vec = _extract_lite_visual_embedding(records[rec_idx].path)
                        embeddings_by_idx[rec_idx] = vec
                        if cache_manager is not None and input_dir is not None:
                            cache_manager.save_embedding(input_dir, records[rec_idx], vec, lite_model_tag)
                        done_count += 1
                        if progress_callback:
                            progress_callback(
                                done_count,
                                total,
                                f"Fast Visual Grouping [Lite] ({done_count}/{total}): {records[rec_idx].path.name}",
                            )
                else:
                    import torch

                    batch_sz = self._effective_batch_size()

                    for start in range(0, len(missing_indices), batch_sz):
                        if pause_check and pause_check():
                            return None
                        if cancel_check and cancel_check():
                            return None

                        idxs = missing_indices[start : start + batch_sz]
                        batch_recs = [records[k] for k in idxs]
                        pil_images: list[Image.Image] = []
                        for rec in batch_recs:
                            if cancel_check and cancel_check():
                                return None
                            img = _open_rgb_image(rec.path)
                            if img is None:
                                img = Image.new("RGB", (224, 224), color=(0, 0, 0))
                            pil_images.append(img)

                        inputs = self._processor(images=pil_images, return_tensors="pt")
                        inputs = {k: v.to(self._device) for k, v in inputs.items()}

                        with torch.no_grad():
                            features = self._model.get_image_features(**inputs)
                            if not isinstance(features, torch.Tensor):
                                if hasattr(features, "image_embeds") and features.image_embeds is not None:
                                    features = features.image_embeds
                                elif hasattr(features, "pooler_output") and features.pooler_output is not None:
                                    features = features.pooler_output
                                elif hasattr(features, "last_hidden_state"):
                                    features = features.last_hidden_state.mean(dim=1)
                            features = torch.nn.functional.normalize(features.float(), p=2, dim=-1)
                            batch_np = features.cpu().numpy().astype(np.float32)

                        for local_j, rec_idx in enumerate(idxs):
                            vec = batch_np[local_j]
                            embeddings_by_idx[rec_idx] = vec
                            if cache_manager is not None and input_dir is not None:
                                cache_manager.save_embedding(input_dir, records[rec_idx], vec, self.model_name)
                            done_count += 1
                            if progress_callback:
                                progress_callback(
                                    done_count,
                                    total,
                                    f"Extracting SigLIP embedding ({done_count}/{total}): {records[rec_idx].path.name}",
                                )

                    if pause_check and pause_check():
                        return None
                    if cancel_check and cancel_check():
                        return None

        if any(e is None for e in embeddings_by_idx):
            return None
        return np.vstack([e for e in embeddings_by_idx if e is not None])

    def group_into_sets(
        self,
        records: list[PhotoRecord],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        pause_check: Optional[Callable[[], bool]] = None,
        cache_manager: Optional["CacheManager"] = None,
        input_dir: Optional[Path | str] = None,
    ) -> list[PhotoSet]:
        """Group chronologically ordered photos into burst sets using time gap + SigLIP similarity."""
        if not records:
            return []

        ordered = sorted(records, key=lambda r: (r.captured_at, r.path.name.lower()))
        embeddings = self._extract_embeddings(
            ordered,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            pause_check=pause_check,
            cache_manager=cache_manager,
            input_dir=input_dir,
        )
        if embeddings is None or len(embeddings) != len(ordered):
            return []

        sets: list[PhotoSet] = []
        current_photos: list[PhotoRecord] = [ordered[0]]
        current_embs: list[np.ndarray] = [embeddings[0]]
        current_sims: list[float] = [1.0]
        ordered[0].similarity_to_best = 1.0

        def _finalize_set(set_idx: int) -> PhotoSet:
            pset = PhotoSet(
                set_id=set_idx,
                photos=list(current_photos),
                avg_similarity=float(np.mean(current_sims)) if current_sims else 1.0,
            )
            for p in pset.photos:
                p.set_id = set_idx
            return pset

        set_counter = 1
        for i in range(1, len(ordered)):
            if pause_check and pause_check():
                return []
            if cancel_check and cancel_check():
                return []

            prev_photo = current_photos[-1]
            curr_photo = ordered[i]
            time_gap = abs((curr_photo.captured_at - prev_photo.captured_at).total_seconds())

            prev_sim = float(np.dot(embeddings[i], current_embs[-1]))
            mean_emb = np.mean(current_embs, axis=0)
            mean_norm = float(np.linalg.norm(mean_emb))
            mean_sim = float(np.dot(embeddings[i], mean_emb / mean_norm)) if mean_norm > 0 else prev_sim
            similarity = max(prev_sim, mean_sim)

            if time_gap <= self.max_time_gap_seconds and similarity >= self.similarity_threshold:
                curr_photo.similarity_to_best = round(similarity, 4)
                current_photos.append(curr_photo)
                current_embs.append(embeddings[i])
                current_sims.append(similarity)
            else:
                sets.append(_finalize_set(set_counter))
                set_counter += 1
                curr_photo.similarity_to_best = 1.0
                current_photos = [curr_photo]
                current_embs = [embeddings[i]]
                current_sims = [1.0]

        if current_photos:
            sets.append(_finalize_set(set_counter))

        return sets
