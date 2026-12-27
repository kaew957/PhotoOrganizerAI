"""CPU & battery-aware Background Cache Pre-warmer for EXIF, GPS, and Memories.

Incrementally warms `cache.db` with EXIF capture timestamps (Dates/Years Memories)
and offline reverse-geocoded GPS coordinates (Places Memories) in the background
so the app opens ready to browse immediately.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import config
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.scanner import extract_capture_info, is_supported_image_file
from core.smart_organizer import (
    DEFAULT_UNKNOWN_LOCATION,
    extract_exif_gps,
    reverse_geocode_location,
)

_SKIP_DIR_NAMES = frozenset(
    {
        "_trash_30days",
        "_photoorganizer_output",
        "__pycache__",
        ".git",
        "node_modules",
        "$recycle.bin",
        "system volume information",
    }
)


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def get_system_power_state() -> dict[str, Any]:
    """Query OS power/battery state (Windows GetSystemPowerStatus with safe fallback)."""
    if sys.platform == "win32":
        try:
            status = _SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                ac_raw = int(status.ACLineStatus) & 0xFF
                pct_raw = int(status.BatteryLifePercent) & 0xFF
                saver_raw = int(status.SystemStatusFlag) & 0xFF
                on_ac = ac_raw != 0  # 1 = AC, 255 = unknown/desktop
                battery_pct = None if pct_raw == 255 else max(0, min(100, pct_raw))
                battery_saver = saver_raw == 1
                return {
                    "on_ac": on_ac,
                    "battery_pct": battery_pct,
                    "battery_saver": battery_saver,
                }
        except Exception:
            pass
    return {"on_ac": True, "battery_pct": None, "battery_saver": False}


def _lower_thread_priority() -> None:
    """Best-effort lower background thread priority on Windows/POSIX."""
    if sys.platform == "win32":
        try:
            handle = ctypes.windll.kernel32.GetCurrentThread()
            # THREAD_PRIORITY_BELOW_NORMAL = -1
            ctypes.windll.kernel32.SetThreadPriority(handle, -1)
        except Exception:
            pass
    elif hasattr(os, "nice"):
        try:
            os.nice(5)
        except Exception:
            pass


def _default_picture_folders() -> list[Path]:
    """Return common user photo folders that exist on disk."""
    home = Path.home()
    candidates = [home / "Pictures", home / "OneDrive" / "Pictures"]
    return [p for p in candidates if p.is_dir()]


def _iter_image_files(folders: list[Path], max_scan: int = 5000) -> list[tuple[Path, Path]]:
    """Collect (root_folder, image_path) pairs deterministically."""
    collected: list[tuple[Path, Path]] = []
    for root in folders:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d.lower() not in _SKIP_DIR_NAMES
            )
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if is_supported_image_file(fpath):
                    collected.append((root, fpath))
                    if len(collected) >= max_scan:
                        return collected
    return collected


class BackgroundCachePrewarmer:
    """CPU & battery-throttled background worker that pre-warms EXIF/GPS/Memories cache."""

    STATE_KEY = "prewarm_state"

    def __init__(
        self,
        cache_manager: CacheManager,
        folders: Optional[list[Path | str]] = None,
        power_probe: Optional[Callable[[], dict[str, Any]]] = None,
        is_busy_fn: Optional[Callable[[], bool]] = None,
        ac_delay_sec: float = 0.02,
        battery_delay_sec: float = 0.12,
        min_battery_pct: int = 20,
    ) -> None:
        self.cache_manager = cache_manager
        self._explicit_folders = [Path(f) for f in folders] if folders is not None else None
        self._power_probe = power_probe or get_system_power_state
        self._is_busy_fn = is_busy_fn
        self.ac_delay_sec = max(0.0, float(ac_delay_sec))
        self.battery_delay_sec = max(0.0, float(battery_delay_sec))
        self.min_battery_pct = int(min_battery_pct)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._paused = False
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_throttle_reason = ""

    def _resolve_folders(self) -> list[Path]:
        if self._explicit_folders is not None:
            return [p for p in self._explicit_folders if p.is_dir()]
        found: list[Path] = []
        seen: set[str] = set()
        try:
            for sess in self.cache_manager.list_scan_sessions(limit=8):
                p = Path(str(sess.input_dir or ""))
                key = str(p).lower()
                if p.is_dir() and key not in seen:
                    seen.add(key)
                    found.append(p)
        except Exception:
            pass
        for p in _default_picture_folders():
            key = str(p).lower()
            if key not in seen:
                seen.add(key)
                found.append(p)
        return found

    def _load_state(self) -> dict[str, Any]:
        raw = self.cache_manager.get_app_setting(self.STATE_KEY, "")
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {
            "cursor": 0,
            "warmed_count": 0,
            "skipped_cached_count": 0,
            "total_discovered": 0,
            "completed": False,
            "last_path": "",
            "last_run_at": "",
        }

    def _save_state(self, state: dict[str, Any]) -> None:
        state["last_run_at"] = datetime.now().isoformat(timespec="seconds")
        self.cache_manager.set_app_setting(self.STATE_KEY, json.dumps(state, ensure_ascii=False))

    def should_throttle_pause(self) -> tuple[bool, str, float]:
        """Return (should_pause, reason, per_file_sleep_sec) based on power & foreground busy state."""
        if self._paused or self._stop_event.is_set():
            return True, "paused", 0.0
        if self._is_busy_fn is not None:
            try:
                if self._is_busy_fn():
                    return True, "foreground_scan_active", 0.0
            except Exception:
                pass
        pwr = self._power_probe()
        on_ac = bool(pwr.get("on_ac", True))
        bat = pwr.get("battery_pct")
        saver = bool(pwr.get("battery_saver", False))
        if saver:
            return True, "battery_saver", 0.0
        if not on_ac and bat is not None and int(bat) < self.min_battery_pct:
            return True, "low_battery", 0.0
        delay = self.ac_delay_sec if on_ac else self.battery_delay_sec
        reason = "ac_power" if on_ac else "battery_throttled"
        return False, reason, delay

    def run_once(self, max_files: int = 25, folders: Optional[list[Path | str]] = None) -> dict[str, Any]:
        """Incrementally pre-warm up to `max_files` uncached photos, resuming from saved cursor."""
        should_pause, reason, delay = self.should_throttle_pause()
        self._last_throttle_reason = reason
        state = self._load_state()
        if should_pause:
            return {
                "ok": True,
                "paused": True,
                "reason": reason,
                "warmed_now": 0,
                "skipped_now": 0,
                "state": state,
            }

        target_folders = [Path(f) for f in folders] if folders is not None else self._resolve_folders()
        pairs = _iter_image_files(target_folders)
        total = len(pairs)
        state["total_discovered"] = total
        if total == 0:
            state["cursor"] = 0
            state["completed"] = True
            self._save_state(state)
            return {
                "ok": True,
                "paused": False,
                "reason": reason,
                "warmed_now": 0,
                "skipped_now": 0,
                "state": state,
            }

        cursor = int(state.get("cursor") or 0)
        if cursor < 0 or cursor >= total:
            cursor = 0

        warmed_now = 0
        skipped_now = 0
        processed_in_batch = 0

        while cursor < total and processed_in_batch < max_files:
            should_pause, reason, delay = self.should_throttle_pause()
            self._last_throttle_reason = reason
            if should_pause:
                break

            root, img_path = pairs[cursor]
            cursor += 1
            processed_in_batch += 1

            try:
                st = img_path.stat()
                file_size = int(st.st_size)
                mtime_ns = int(st.st_mtime_ns)
            except OSError:
                continue

            cached = self.cache_manager.get_cached_photo_row(root, img_path, file_size, mtime_ns)
            if cached is not None:
                has_dt = bool(cached.get("captured_at"))
                has_gps = cached.get("gps_lat") is not None and cached.get("gps_lon") is not None
                has_loc = bool(str(cached.get("location_name") or "").strip())
                if has_dt and (not has_gps or has_loc):
                    skipped_now += 1
                    state["skipped_cached_count"] = int(state.get("skipped_cached_count") or 0) + 1
                    state["last_path"] = str(img_path)
                    continue

            try:
                captured_at, source, width, height = extract_capture_info(img_path)
            except Exception:
                captured_at, source, width, height = datetime.now(), "fallback", 0, 0

            gps_lat: Optional[float] = None
            gps_lon: Optional[float] = None
            loc_name = ""
            try:
                coords = extract_exif_gps(img_path)
                if coords is not None:
                    gps_lat, gps_lon = float(coords[0]), float(coords[1])
                    resolved = reverse_geocode_location(
                        gps_lat,
                        gps_lon,
                        cache_manager=self.cache_manager,
                        allow_network=False,
                    )
                    if resolved and resolved != DEFAULT_UNKNOWN_LOCATION:
                        loc_name = resolved
            except Exception:
                pass

            rec = PhotoRecord(
                path=img_path,
                captured_at=captured_at,
                timestamp_source=source,
                width=width,
                height=height,
                file_size=file_size,
                mtime_ns=mtime_ns,
                gps_lat=gps_lat,
                gps_lon=gps_lon,
                location_name=loc_name,
            )
            self.cache_manager.upsert_scan_metadata(root, rec)
            warmed_now += 1
            state["warmed_count"] = int(state.get("warmed_count") or 0) + 1
            state["last_path"] = str(img_path)

            if delay > 0:
                time.sleep(delay)

        state["cursor"] = cursor
        state["completed"] = cursor >= total
        self._save_state(state)
        return {
            "ok": True,
            "paused": False,
            "reason": self._last_throttle_reason,
            "warmed_now": warmed_now,
            "skipped_now": skipped_now,
            "state": state,
        }

    def start(self, initial_delay_sec: float = 2.0, batch_size: int = 20) -> bool:
        """Start the background pre-warmer daemon thread."""
        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._paused = False
            self._running = True

            def _loop() -> None:
                _lower_thread_priority()
                if initial_delay_sec > 0:
                    self._stop_event.wait(initial_delay_sec)
                while not self._stop_event.is_set():
                    try:
                        res = self.run_once(max_files=batch_size)
                        st = res.get("state") or {}
                        if res.get("paused"):
                            self._stop_event.wait(5.0)
                        elif st.get("completed"):
                            self._stop_event.wait(300.0)
                        else:
                            self._stop_event.wait(0.5)
                    except Exception:
                        self._stop_event.wait(5.0)
                with self._lock:
                    self._running = False

            self._thread = threading.Thread(
                target=_loop,
                name="PhotoAI-CachePrewarmer",
                daemon=True,
            )
            self._thread.start()
            return True

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def stop(self, join_timeout: float = 1.0) -> None:
        self._stop_event.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=join_timeout)
        with self._lock:
            self._running = False

    def get_status(self) -> dict[str, Any]:
        pwr = self._power_probe()
        return {
            "running": self._running,
            "paused": self._paused,
            "throttle_reason": self._last_throttle_reason,
            "power": pwr,
            "state": self._load_state(),
        }
