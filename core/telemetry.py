"""Real-time Scan Telemetry engine (Elapsed Time, Pause-aware EMA Speed, ETA, Finish Time)."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional


class ScanTelemetry:
    """Thread-safe real-time scan telemetry with pause-aware timer and EMA speed smoothing.

    - Elapsed time starts on ``start()``, freezes while paused via ``pause()`` / ``resume()``,
      and locks on ``finish()`` so the completed summary persists after 100%.
    - Speed (photos/sec) is computed using an Exponential Moving Average (EMA) over
      active processing intervals (default alpha=0.25, min sample interval=0.5s) so
      ETA and Estimated Total remain smooth and accurate without jumping wildly.
    """

    def __init__(
        self,
        ema_alpha: float = 0.25,
        min_sample_interval: float = 0.5,
        monotonic_fn: Optional[Callable[[], float]] = None,
        wall_clock_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self._alpha = max(0.05, min(0.95, float(ema_alpha)))
        self._min_sample_interval = max(0.05, float(min_sample_interval))
        self._mono = monotonic_fn or time.monotonic
        self._wall = wall_clock_fn or time.time
        self._lock = threading.Lock()

        self._active: bool = False
        self._paused: bool = False
        self._completed: bool = False
        self._cancelled: bool = False

        self._accumulated_sec: float = 0.0
        self._run_started_mono: Optional[float] = None

        self._total_items: int = 0
        self._processed_items: float = 0.0
        self._progress: float = 0.0

        self._ema_speed_pps: Optional[float] = None
        self._last_sample_active_sec: float = 0.0
        self._last_sample_processed: float = 0.0

        self._finished_wall_ts: Optional[float] = None

    def _active_elapsed_unlocked(self, now_mono: Optional[float] = None) -> float:
        elapsed = self._accumulated_sec
        if self._active and not self._paused and self._run_started_mono is not None:
            t = self._mono() if now_mono is None else now_mono
            elapsed += max(0.0, t - self._run_started_mono)
        return elapsed

    def reset(self) -> None:
        with self._lock:
            self._active = False
            self._paused = False
            self._completed = False
            self._cancelled = False
            self._accumulated_sec = 0.0
            self._run_started_mono = None
            self._total_items = 0
            self._processed_items = 0.0
            self._progress = 0.0
            self._ema_speed_pps = None
            self._last_sample_active_sec = 0.0
            self._last_sample_processed = 0.0
            self._finished_wall_ts = None

    def start(self, total_items: int = 0) -> None:
        now = self._mono()
        with self._lock:
            self._active = True
            self._paused = False
            self._completed = False
            self._cancelled = False
            self._accumulated_sec = 0.0
            self._run_started_mono = now
            self._total_items = max(0, int(total_items))
            self._processed_items = 0.0
            self._progress = 0.0
            self._ema_speed_pps = None
            self._last_sample_active_sec = 0.0
            self._last_sample_processed = 0.0
            self._finished_wall_ts = None

    def pause(self) -> None:
        now = self._mono()
        with self._lock:
            if not self._active or self._paused:
                return
            if self._run_started_mono is not None:
                self._accumulated_sec += max(0.0, now - self._run_started_mono)
            self._run_started_mono = None
            self._paused = True

    def resume(self) -> None:
        now = self._mono()
        with self._lock:
            if not self._active or not self._paused:
                return
            self._paused = False
            self._run_started_mono = now
            # Anchor EMA sample baseline so resumed delta measures only new work
            self._last_sample_active_sec = self._accumulated_sec
            self._last_sample_processed = self._processed_items

    def update(
        self,
        progress: Optional[float] = None,
        total_items: Optional[int] = None,
        processed_items: Optional[float] = None,
    ) -> None:
        now = self._mono()
        with self._lock:
            if not self._active:
                return
            if total_items is not None and total_items > 0:
                self._total_items = int(total_items)
            if progress is not None:
                self._progress = max(0.0, min(1.0, float(progress)))

            if processed_items is not None:
                new_proc = max(self._processed_items, float(processed_items))
                if self._total_items > 0:
                    new_proc = min(float(self._total_items), new_proc)
                self._processed_items = new_proc
            elif self._total_items > 0:
                # Derive monotonic effective processed photos from weighted overall progress
                derived = self._progress * float(self._total_items)
                if derived > self._processed_items:
                    self._processed_items = min(float(self._total_items), derived)

            if self._paused:
                return

            active_sec = self._active_elapsed_unlocked(now)
            dt = active_sec - self._last_sample_active_sec
            dp = self._processed_items - self._last_sample_processed

            if dt >= self._min_sample_interval and dp > 0.0:
                inst_speed = dp / dt
                if self._ema_speed_pps is None:
                    self._ema_speed_pps = inst_speed
                else:
                    self._ema_speed_pps = (
                        self._alpha * inst_speed + (1.0 - self._alpha) * self._ema_speed_pps
                    )
                self._last_sample_active_sec = active_sec
                self._last_sample_processed = self._processed_items
            elif self._ema_speed_pps is None and active_sec >= 0.15 and self._processed_items > 0.0:
                # Early responsive estimate before first full sample window
                self._ema_speed_pps = self._processed_items / active_sec

    def finish(self, total_items: Optional[int] = None, cancelled: bool = False) -> None:
        now_mono = self._mono()
        now_wall = self._wall()
        with self._lock:
            if self._active and not self._paused and self._run_started_mono is not None:
                self._accumulated_sec += max(0.0, now_mono - self._run_started_mono)
            self._run_started_mono = None
            self._active = False
            self._paused = False
            self._cancelled = bool(cancelled)
            self._completed = not bool(cancelled)
            if total_items is not None and total_items >= 0:
                self._total_items = int(total_items)
            if self._completed:
                self._progress = 1.0
                if self._total_items > 0:
                    self._processed_items = float(self._total_items)
            self._finished_wall_ts = now_wall
            if self._accumulated_sec > 0.0 and self._processed_items > 0.0:
                self._ema_speed_pps = self._processed_items / self._accumulated_sec

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable telemetry snapshot for UI & API consumption."""
        now_mono = self._mono()
        now_wall = self._wall()
        with self._lock:
            elapsed_sec = self._active_elapsed_unlocked(now_mono)
            total = self._total_items
            processed = self._processed_items
            avg_speed = (
                (processed / elapsed_sec)
                if (elapsed_sec > 0.0 and processed > 0.0)
                else 0.0
            )

            if self._completed:
                speed = avg_speed
                remaining_sec: Optional[float] = 0.0
                est_total_sec: Optional[float] = elapsed_sec
                finish_ts: Optional[float] = self._finished_wall_ts or now_wall
            elif self._cancelled:
                speed = self._ema_speed_pps if self._ema_speed_pps is not None else avg_speed
                remaining_sec = None
                est_total_sec = None
                finish_ts = None
            elif self._active:
                speed = self._ema_speed_pps if self._ema_speed_pps is not None else avg_speed
                remaining_items = max(0.0, float(total) - processed) if total > 0 else 0.0
                if total > 0 and speed > 1e-6:
                    remaining_sec = remaining_items / speed
                    est_total_sec = elapsed_sec + remaining_sec
                    finish_ts = now_wall + remaining_sec
                else:
                    remaining_sec = None
                    est_total_sec = None
                    finish_ts = None
            else:
                speed = 0.0
                remaining_sec = None
                est_total_sec = None
                finish_ts = None

            return {
                "active": self._active,
                "paused": self._paused,
                "completed": self._completed,
                "cancelled": self._cancelled,
                "has_data": bool(self._active or self._completed or self._cancelled),
                "elapsed_sec": round(elapsed_sec, 2),
                "remaining_sec": round(remaining_sec, 2) if remaining_sec is not None else None,
                "est_total_sec": round(est_total_sec, 2) if est_total_sec is not None else None,
                "finish_timestamp": round(finish_ts, 2) if finish_ts is not None else None,
                "speed_pps": round(speed, 2),
                "avg_speed_pps": round(avg_speed, 2),
                "processed_items": int(round(processed)),
                "total_items": int(total),
            }


def format_duration_short(seconds: Optional[float], lang: str = "th") -> str:
    """Format seconds into a compact human-readable duration (e.g. '2m 15s' / '2 นาที 15 วิ')."""
    if seconds is None or seconds < 0:
        return "--"
    sec_int = int(round(seconds))
    h, rem = divmod(sec_int, 3600)
    m, s = divmod(rem, 60)
    if lang == "th":
        if h > 0:
            return f"{h} ชม. {m} นาที" if m > 0 else f"{h} ชม."
        if m > 0:
            return f"{m} นาที {s} วิ" if s > 0 else f"{m} นาที"
        return f"{s} วิ"
    if h > 0:
        return f"{h}h {m}m" if m > 0 else f"{h}h"
    if m > 0:
        return f"{m}m {s}s" if s > 0 else f"{m}m"
    return f"{s}s"
