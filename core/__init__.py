"""Core processing modules for PhotoOrganizerAI."""

from core.cache_manager import CacheManager
from core.models import (
    ComparisonPair,
    PhotoRecord,
    PhotoSet,
    PipelineResult,
    ResumeSummary,
    ScanSession,
    SessionFileRecord,
    TaskSelection,
    TrashActionResult,
    TrashItem,
    TrashSummary,
)
from core.pipeline import PhotoPipeline
from core.trash_manager import TrashManager

__all__ = [
    "CacheManager",
    "ComparisonPair",
    "PhotoPipeline",
    "PhotoRecord",
    "PhotoSet",
    "PipelineResult",
    "ResumeSummary",
    "ScanSession",
    "SessionFileRecord",
    "TaskSelection",
    "TrashActionResult",
    "TrashItem",
    "TrashManager",
    "TrashSummary",
]
