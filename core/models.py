"""Shared data models for PhotoOrganizerAI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class PhotoRecord:
    """Metadata and analysis scores for a single scanned photo."""

    path: Path
    captured_at: datetime
    timestamp_source: str = "exif"  # "exif" or "mtime"
    width: int = 0
    height: int = 0
    file_size: int = 0
    mtime_ns: int = 0

    # Cache hit flags
    blur_cached: bool = False
    phash_cached: bool = False
    embedding_cached: bool = False

    # Blur & Eye analysis
    laplacian_var: float = 0.0
    face_laplacian_var: Optional[float] = None
    effective_sharpness: float = 0.0
    center_sharpness: float = 0.0
    border_sharpness: float = 0.0
    edge_sharpness: float = 0.0
    max_patch_lap: float = 0.0
    subject_zone_source: str = "center_box"  # "face_bbox" or "center_box"
    motion_ratio: float = 1.0
    bokeh_score: float = 0.0
    border_flat_ratio: float = 0.0
    border_white_ratio: float = 0.0
    border_std: float = 25.0
    has_bokeh_subject: Optional[bool] = None
    night_bokeh_orbs: Optional[bool] = None
    is_landscape_scene: bool = False
    blur_type: str = "sharp"  # sharp, bokeh, portrait_dof, back_focus, motion_blur, soft_blur
    blur_type_label: str = ""
    faces_detected: int = 0
    eyes_closed: bool = False
    eye_blink_score: Optional[float] = None
    smile_score: Optional[float] = None
    is_smiling_squint: bool = False
    is_blurry: bool = False
    is_blurry_or_closed_eyes: bool = False
    reject_reason: str = ""

    # Extended metadata for smart folder organization & AI search (v1.8.0.88)
    gps_lat: Optional[float] = None
    gps_lon: Optional[float] = None
    location_name: str = ""
    person_labels: list[str] = field(default_factory=list)
    face_embeddings: list[list[float]] = field(default_factory=list)

    # Duplicate & Grouping analysis
    phash: Optional[str] = None
    is_duplicate: bool = False
    duplicate_of: Optional[Path] = None
    phash_distance: Optional[int] = None
    dup_group_id: Optional[int] = None
    dup_group_size: int = 0
    set_id: Optional[int] = None
    set_rank: int = 0
    set_size: int = 0
    star_rating: int = 0  # 1..5 stars
    recommend_note: str = ""
    best_in_set_name: str = ""
    similarity_to_best: Optional[float] = None

    # Best-picker quality score (Hybrid MUSIQ 60% + MediaPipe Face/Eye 40% or OpenCV Lite)
    musiq_score: Optional[float] = None
    musiq_cached: bool = False
    quality_engine: str = ""
    quality_score: float = 0.0
    exposure_score: float = 0.0
    contrast_score: float = 0.0

    # Final routing
    category: str = ""  # One of config.OUTPUT_FOLDERS
    destination_path: Optional[Path] = None


@dataclass
class PhotoSet:
    """A burst/shooting set of visually similar photos taken close in time."""

    set_id: int
    photos: list[PhotoRecord] = field(default_factory=list)
    best_photo: Optional[PhotoRecord] = None
    review_photos: list[PhotoRecord] = field(default_factory=list)
    avg_similarity: float = 1.0


@dataclass
class ComparisonPair:
    """A pair of photos for side-by-side preview in the UI."""

    title: str
    left_label: str
    right_label: str
    left_photo: PhotoRecord
    right_photo: PhotoRecord
    similarity: Optional[float] = None
    note: str = ""


@dataclass
class ResumeSummary:
    """Summary of cached/checkpointed progress for an input directory."""

    has_cache: bool = False
    is_unfinished: bool = False
    cached_count: int = 0
    blur_done_count: int = 0
    phash_done_count: int = 0
    embedding_done_count: int = 0
    organized_count: int = 0
    total_files: int = 0
    status: str = "none"  # "none", "running", "paused", "stopped", "completed"
    last_stage: str = ""
    output_dir: str = ""
    updated_at: str = ""


import config


@dataclass
class TaskSelection:
    """User-selected modular tasks to execute in a pipeline run."""

    run_blur: bool = True
    run_duplicates: bool = True
    run_grouping: bool = True

    def any_selected(self) -> bool:
        return bool(self.run_blur or self.run_duplicates or self.run_grouping)

    def selected_output_folders(self) -> tuple[str, ...]:
        folders: list[str] = []
        if self.run_grouping:
            folders.append(config.FOLDER_BEST_PICKS)
            folders.append(config.FOLDER_REVIEW_SETS)
        if self.run_duplicates:
            folders.append(config.FOLDER_DUPLICATES)
        if self.run_blur:
            folders.append(config.FOLDER_BLURRY_OR_CLOSED_EYES)
        return tuple(folders)

    def summary_label(self) -> str:
        parts: list[str] = []
        if self.run_blur:
            parts.append("Blur/Eyes")
        if self.run_duplicates:
            parts.append("Duplicates")
        if self.run_grouping:
            parts.append("Set/BestPick")
        return " + ".join(parts) if parts else "None"


@dataclass
class ScanSession:
    """Historical record of a single scan run stored in SQLite scan_sessions."""

    session_id: int
    timestamp: str
    input_folder: str
    output_folder: str
    tasks_run: str
    mode: str
    total_files: int = 0
    best_count: int = 0
    set_count: int = 0
    duplicate_count: int = 0
    blurry_count: int = 0
    status: str = "Running"  # "Running", "Completed", "Paused", "Stopped"
    updated_at: str = ""


@dataclass
class SessionFileRecord:
    """Per-file result linked to a ScanSession stored in scan_session_files."""

    id: int
    session_id: int
    original_filename: str
    original_path: str
    destination_path: str = ""
    category: str = ""
    blur_score: float = 0.0
    set_group_id: Optional[int] = None
    scanned_at: str = ""
    input_folder: str = ""


@dataclass
class TrashItem:
    """A photo stored temporarily in the 30-day _Trash_30Days folder."""

    trash_id: int
    original_filename: str
    original_path: str
    trash_path: str
    category: str
    file_size: int = 0
    trashed_at: str = ""
    expires_at: str = ""
    days_remaining: int = 30
    status: str = "trashed"


@dataclass
class TrashSummary:
    """Summary stats of active files currently held in _Trash_30Days."""

    item_count: int = 0
    total_bytes: int = 0
    min_days_remaining: Optional[int] = None


@dataclass
class TrashActionResult:
    """Outcome of a move-to-trash, permanent delete, restore, or purge operation."""

    succeeded_count: int = 0
    bytes_affected: int = 0
    processed_paths: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped_count: int = 0
    missing_count: int = 0
    permission_errors: list[str] = field(default_factory=list)
    created_trash_ids: list[int] = field(default_factory=list)


@dataclass
class PipelineResult:
    """Summary output of a complete photo organization run."""

    total_scanned: int = 0
    best_picks: list[PhotoRecord] = field(default_factory=list)
    review_sets: list[PhotoRecord] = field(default_factory=list)
    duplicates: list[PhotoRecord] = field(default_factory=list)
    blurry_or_closed_eyes: list[PhotoRecord] = field(default_factory=list)
    sets: list[PhotoSet] = field(default_factory=list)
    comparison_pairs: list[ComparisonPair] = field(default_factory=list)
    cache_hits_blur: int = 0
    cache_hits_phash: int = 0
    cache_hits_embedding: int = 0
    session_id: Optional[int] = None
    tasks_executed: Optional[TaskSelection] = None
    storage_saved_bytes: int = 0
    duplicate_saved_bytes: int = 0
    blurry_saved_bytes: int = 0
    cancelled: bool = False
    paused: bool = False
    errors: list[str] = field(default_factory=list)
