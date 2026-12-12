"""PhotoOrganizerAI Mobile-First Web App (PWA-style UI for Android & Desktop Browsers).

Runs a lightweight local HTTP server backed directly by PhotoPipeline,
CacheManager, and TrashManager — no external web framework required.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

import cv2
import numpy as np
from PIL import Image, ImageOps

import config
from core.cache_manager import CacheManager, normalize_path_key
from core.models import PhotoRecord, PipelineResult, TaskSelection
from core.pipeline import PhotoPipeline
from core.set_grouper import SigLIPSetGrouper
from core.trash_manager import TrashManager, estimate_records_total_bytes, format_bytes

AUTO_CHECK_CATEGORIES = {
    config.FOLDER_BLURRY_OR_CLOSED_EYES,
    config.FOLDER_DUPLICATES,
}

CATEGORY_META = [
    {"key": config.FOLDER_BLURRY_OR_CLOSED_EYES, "label": "เบลอ/หลับตา", "short": "เบลอ", "color": "#ef4444", "auto_check": True},
    {"key": config.FOLDER_DUPLICATES, "label": "รูปซ้ำ", "short": "ซ้ำ", "color": "#f59e0b", "auto_check": True},
    {"key": config.FOLDER_REVIEW_SETS, "label": "ชุดเดียวกัน", "short": "จัดชุด", "color": "#3b82f6", "auto_check": False},
    {"key": config.FOLDER_BEST_PICKS, "label": "ภาพที่ดีที่สุด", "short": "Best", "color": "#22c55e", "auto_check": False},
]


def _parse_semver(version: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(version or ""))
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def _is_newer_version(
    latest_name: str,
    latest_code: int,
    cur_name: str = config.APP_VERSION_NAME,
    cur_code: int = config.APP_VERSION_CODE,
) -> bool:
    lv = _parse_semver(latest_name)
    cv = _parse_semver(cur_name)
    max_len = max(len(lv), len(cv))
    lv_pad = lv + (0,) * (max_len - len(lv))
    cv_pad = cv + (0,) * (max_len - len(cv))
    if lv_pad != cv_pad:
        return lv_pad > cv_pad
    return int(latest_code or 0) > int(cur_code or 0)


def _fetch_json_url(url: str, auth_token: str = "", timeout: float = 5.0) -> Optional[dict[str, Any]]:
    headers = {
        "User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}",
        "Accept": "application/vnd.github+json, application/json",
    }
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else None


def _has_siglip_stack() -> bool:
    try:
        return (
            importlib.util.find_spec("torch") is not None
            and importlib.util.find_spec("transformers") is not None
        )
    except Exception:
        return False


def _lightweight_visual_embed(items: list[Any]) -> np.ndarray:
    """Fast, low-memory pure-NumPy/OpenCV visual descriptor fallback for mobile when PyTorch is absent."""
    vecs: list[np.ndarray] = []
    for item in items:
        if isinstance(item, (Path, str)):
            with Image.open(item) as opened:
                try:
                    # Use JPEG DCT fast downscale (1/8 resolution) to avoid decoding full 24MP+ images on mobile
                    opened.draft("RGB", (128, 128))
                except Exception:
                    pass
                pil_img = ImageOps.exif_transpose(opened).convert("RGB")
                rgb = np.asarray(pil_img.resize((64, 64), Image.Resampling.BILINEAR), dtype=np.uint8)
        else:
            pil_img = item.convert("RGB")
            rgb = np.asarray(pil_img.resize((64, 64), Image.Resampling.BILINEAR), dtype=np.uint8)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        # Global HSV histogram (16+8+8 -> 32 bins) + 4x4 downsampled RGB spatial layout (48 dims)
        h_hist = cv2.calcHist([hsv], [0], None, [16], [0, 180]).flatten()
        s_hist = cv2.calcHist([hsv], [1], None, [8], [0, 256]).flatten()
        v_hist = cv2.calcHist([hsv], [2], None, [8], [0, 256]).flatten()
        spatial = cv2.resize(rgb, (4, 4), interpolation=cv2.INTER_AREA).astype(np.float32).flatten() / 255.0
        hist = np.concatenate([h_hist, s_hist, v_hist]).astype(np.float32)
        h_norm = float(np.linalg.norm(hist))
        if h_norm > 0:
            hist /= h_norm
        s_norm = float(np.linalg.norm(spatial))
        if s_norm > 0:
            spatial /= s_norm
        vec = np.concatenate([hist * 0.65, spatial * 0.75]).astype(np.float32)
        v_norm = float(np.linalg.norm(vec))
        if v_norm > 0:
            vec /= v_norm
        vecs.append(vec)
    return np.vstack(vecs) if vecs else np.zeros((0, 80), dtype=np.float32)


def _count_images_quick(path: Path, depth: int = 0, max_depth: int = 2) -> int:
    if depth > max_depth or not path.is_dir():
        return 0
    cnt = 0
    try:
        for entry in path.iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_file() and entry.suffix.lower() in config.SUPPORTED_EXTENSIONS:
                cnt += 1
                if cnt >= 9999:
                    return cnt
            elif entry.is_dir() and depth < max_depth:
                cnt += _count_images_quick(entry, depth + 1, max_depth=max_depth)
                if cnt >= 9999:
                    return 9999
    except OSError:
        pass
    return cnt


def _discover_quick_folders(base_root: Optional[Path] = None) -> list[dict[str, Any]]:
    """Dynamically discover all photo folders, disambiguating duplicate names (e.g. DCIM/Facebook & Pictures/Facebook)."""
    skip_names = {
        "photoorganizerai_output",
        "photoorganizerai_external",
        "photoorganizerai_imports",
        "photoorganizerai",
        ".thumbnails",
        ".trash",
        "android",
    }
    root = base_root if base_root is not None else (Path("/storage/emulated/0") if Path("/storage/emulated/0").exists() else Path.home())
    is_android = (base_root is not None) or (str(root) == "/storage/emulated/0")

    discovered: dict[str, Path] = {}
    if is_android:
        priority_rels = ("DCIM/Camera", "DCIM/Screenshots", "Pictures/Screenshots", "Pictures", "DCIM", "Download", "Documents")
        for rel in priority_rels:
            p = root / rel
            if p.is_dir():
                discovered[str(p.resolve())] = p
        for scan_root_name in ("DCIM", "Pictures", "Download", "Documents"):
            sr = root / scan_root_name
            if not sr.is_dir():
                continue
            try:
                for sub in sorted(sr.iterdir(), key=lambda x: x.name.lower()):
                    if not sub.is_dir():
                        continue
                    nl = sub.name.lower()
                    if nl.startswith(".") or nl in skip_names:
                        continue
                    if _count_images_quick(sub, 0) > 0:
                        discovered[str(sub.resolve())] = sub
            except OSError:
                pass
    else:
        for name in ("Pictures", "Downloads", "Desktop", "Documents"):
            for cand in (root / name, root / "OneDrive" / name):
                if cand.is_dir():
                    discovered[str(cand.resolve())] = cand
                    break

    root_resolved = root.resolve()
    kept: list[tuple[Path, str, int]] = []
    name_freq: dict[str, int] = {}
    core_rels = {"dcim/camera", "pictures", "download", "documents"}
    for _key, p in discovered.items():
        try:
            rel = p.resolve().relative_to(root_resolved).as_posix()
        except Exception:
            rel = p.name
        cnt = _count_images_quick(p, 0)
        if is_android and rel.lower() not in core_rels and cnt == 0:
            continue
        kept.append((p, rel, cnt))
        bn = p.name.lower()
        name_freq[bn] = name_freq.get(bn, 0) + 1

    def _prio(item: tuple[Path, str, int]) -> tuple[int, int, str]:
        _p, rel, cnt = item
        rl = rel.lower()
        if rl == "dcim/camera":
            pr = 0
        elif rl == "dcim/screenshots":
            pr = 1
        elif rl == "pictures/screenshots":
            pr = 2
        elif "/" in rel:
            pr = 3
        else:
            pr = 4
        return (pr, -cnt, rl)

    kept.sort(key=_prio)
    results: list[dict[str, Any]] = []
    for p, rel, cnt in kept:
        bn = p.name
        is_dup = name_freq.get(bn.lower(), 0) > 1
        if rel.lower() == "dcim/camera":
            label = "กล้อง (DCIM/Camera)"
        elif bn.lower() == "screenshots":
            label = f"ภาพหน้าจอ ({rel})"
        elif is_dup or "/" in rel:
            label = f"{bn} ({rel})"
        else:
            label = bn
        results.append({"label": label, "path": str(p.resolve()), "photo_count": cnt})
    return results


def _default_output_dir() -> str:
    android_docs = Path("/storage/emulated/0/Documents")
    if android_docs.exists():
        return str(android_docs / "PhotoOrganizerAI_Output")
    return str(config.BASE_DIR / "output")


def _external_import_root() -> Path:
    android_docs = Path("/storage/emulated/0/Documents")
    if android_docs.exists():
        root = android_docs / "PhotoOrganizerAI_External"
    else:
        root = config.BASE_DIR / "external_imports"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _discover_external_drives(session_imports: Optional[set[str]] = None) -> list[dict[str, Any]]:
    """Detect mounted USB/SSD/external drives & imported cross-device folders."""
    drives: list[dict[str, Any]] = []
    seen: set[str] = set()
    active_set = session_imports or set()

    def add_drive(name: str, path: Path, source_type: str, removable: bool = True) -> None:
        try:
            key = str(path.resolve())
        except Exception:
            key = str(path)
        if key in seen or not path.exists() or not path.is_dir():
            return
        seen.add(key)
        free_fmt = ""
        total_fmt = ""
        try:
            usage = shutil.disk_usage(path)
            free_fmt = format_bytes(usage.free)
            total_fmt = format_bytes(usage.total)
        except OSError:
            pass
        photo_count = _count_images_quick(path, 0, max_depth=0 if removable else 1)
        drives.append({
            "name": name,
            "path": key,
            "removable": removable,
            "source_type": source_type,
            "active_in_session": removable or (key in active_set),
            "free_fmt": free_fmt,
            "total_fmt": total_fmt,
            "photo_count": photo_count,
        })

    if os.name == "nt":
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            p = Path(f"{letter}:\\")
            if p.exists():
                add_drive(f"Drive {letter}:", p, "usb", True)
    else:
        for base in (Path("/Volumes"), Path("/media"), Path("/mnt"), Path("/storage")):
            if not base.exists():
                continue
            try:
                for entry in sorted(base.iterdir(), key=lambda x: x.name.lower()):
                    if entry.name in ("emulated", "self", "Macintosh HD", "Data") or entry.name.startswith("."):
                        continue
                    if entry.is_dir():
                        add_drive(f"USB/SSD ({entry.name})", entry, "usb", True)
            except OSError:
                pass

    imp_root = _external_import_root()
    try:
        top_dirs = sorted(
            [e for e in imp_root.iterdir() if e.is_dir() and not e.name.startswith(".")],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        for entry in top_dirs:
            sub_batches = [
                sd for sd in entry.iterdir()
                if sd.is_dir() and not sd.name.startswith(".") and _count_images_quick(sd, 0) > 0
            ]
            if sub_batches:
                sub_batches.sort(key=lambda x: x.stat().st_mtime, reverse=True)
                for sd in sub_batches:
                    add_drive(f"นำเข้า: {entry.name}/{sd.name}", sd, "imported", False)
            elif _count_images_quick(entry, 0) > 0:
                add_drive(f"นำเข้า: {entry.name}", entry, "imported", False)
    except OSError:
        pass
    return drives


def _get_local_ips() -> tuple[str, str]:
    wifi_ip = ""
    ts_ip = ""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip.startswith("100."):
            ts_ip = ip
        elif not ip.startswith("127."):
            wifi_ip = ip
    except Exception:
        pass
    return wifi_ip, ts_ip


def _record_to_dict(rec: PhotoRecord, checked: bool = False) -> dict[str, Any]:
    active_path = rec.destination_path if (rec.destination_path and rec.destination_path.exists()) else rec.path
    return {
        "key": normalize_path_key(rec.path),
        "filename": rec.path.name,
        "path": str(rec.path),
        "active_path": str(active_path),
        "destination_path": str(rec.destination_path) if rec.destination_path else "",
        "category": rec.category,
        "sharpness": round(float(rec.effective_sharpness or 0.0), 1),
        "center_sharpness": round(float(rec.center_sharpness or 0.0), 1),
        "border_sharpness": round(float(rec.border_sharpness or 0.0), 1),
        "blur_type": rec.blur_type or "sharp",
        "blur_type_label": rec.blur_type_label or "",
        "quality_score": round(float(rec.quality_score or 0.0), 2),
        "file_size": int(rec.file_size or 0),
        "file_size_fmt": format_bytes(int(rec.file_size or 0)),
        "width": int(rec.width or 0),
        "height": int(rec.height or 0),
        "captured_at": rec.captured_at.strftime("%Y-%m-%d %H:%M") if rec.captured_at else "",
        "reject_reason": rec.reject_reason or "",
        "set_id": rec.set_id,
        "set_rank": int(rec.set_rank or 0),
        "set_size": int(rec.set_size or 0),
        "star_rating": int(rec.star_rating or 0),
        "recommend_note": rec.recommend_note or "",
        "best_in_set_name": rec.best_in_set_name or "",
        "similarity": round(float(rec.similarity_to_best) * 100, 1) if rec.similarity_to_best is not None else None,
        "checked": checked,
    }


class MobileAppState:
    """Thread-safe backend state shared across HTTP requests."""

    def __init__(
        self,
        cache_db_path: Path | str = config.CACHE_DB_PATH,
        trash_dir: Path | str = config.TRASH_DIR,
    ) -> None:
        self.lock = threading.RLock()
        self.cache_manager = CacheManager(db_path=cache_db_path)
        self.trash_manager = TrashManager(self.cache_manager, trash_dir=trash_dir)
        self.has_siglip = _has_siglip_stack()

        grouper = None if self.has_siglip else SigLIPSetGrouper(
            batch_size=1,
            embed_fn=_lightweight_visual_embed,
        )
        self.pipeline = PhotoPipeline(cache_manager=self.cache_manager, grouper=grouper)

        self.startup_purge = self.trash_manager.purge_expired()

        # Live job state
        self.run_state = "idle"  # idle | running | paused | stopping
        self.progress = 0.0
        self.status_message = "พร้อมใช้งาน — เลือกโฟลเดอร์รูปภาพแล้วกดเริ่มสแกน"
        if self.startup_purge.succeeded_count > 0:
            self.status_message = (
                f"ล้างไฟล์ในถังขยะที่ครบ {config.TRASH_RETENTION_DAYS} วันอัตโนมัติ "
                f"{self.startup_purge.succeeded_count} ไฟล์ ({format_bytes(self.startup_purge.bytes_affected)})"
            )
        self.counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
        self.last_error = ""
        self.current_input_dir = ""
        self.current_output_dir = _default_output_dir()
        self.worker_thread: Optional[threading.Thread] = None

        # Gallery items keyed by category -> OrderedDict[norm_key, PhotoRecord]
        self.gallery_items: dict[str, OrderedDict[str, PhotoRecord]] = {
            c["key"]: OrderedDict() for c in CATEGORY_META
        }
        self.checked_keys: dict[str, set[str]] = {
            c["key"]: set() for c in CATEGORY_META
        }

        # Small LRU JPEG thumbnail cache
        self._thumb_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self._thumb_cache_max = 180
        self.lan_enabled = False
        self.lan_pin = f"{secrets.randbelow(900000) + 100000}"
        self.port = 8080
        self.session_imported_paths: set[str] = set()
        self.external_import_ver: int = 0
        self.last_imported_path: str = ""
        self.last_imported_label: str = ""
        self.is_desktop: bool = (os.name == "nt") or (sys.platform == "darwin")
        self.last_heartbeat: float = time.time()
        self.client_connected: bool = False
        self.shutdown_callback: Optional[Any] = None
        # Auto-update checker state (enabled by default on Windows/macOS Desktop)
        self.update_source_url: str = config.UPDATE_GITHUB_RELEASES_URL
        self.update_auth_token: str = ""
        self.update_auto_check: bool = True
        self.update_auto_download: bool = False
        self.update_latest: Optional[dict[str, Any]] = None
        self.update_last_message: str = f"พร้อมตรวจสอบอัปเดตอัตโนมัติ (เวอร์ชันปัจจุบัน v{config.APP_VERSION_NAME})"
        self.update_last_checked: float = 0.0

    def get_update_status(self) -> dict[str, Any]:
        with self.lock:
            return {
                "current_version_code": config.APP_VERSION_CODE,
                "current_version_name": config.APP_VERSION_NAME,
                "can_install_packages": False,
                "is_desktop": self.is_desktop,
                "source_url": self.update_source_url,
                "has_token": bool(self.update_auth_token),
                "auto_check": self.update_auto_check,
                "auto_download": self.update_auto_download,
                "latest": dict(self.update_latest) if self.update_latest else None,
                "has_update": bool(
                    self.update_latest
                    and _is_newer_version(
                        str(self.update_latest.get("version_name", "")),
                        int(self.update_latest.get("version_code", 0) or 0),
                    )
                ),
                "last_message": self.update_last_message,
            }

    def save_update_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            src = str(body.get("source_url", "") or "").strip()
            if src:
                self.update_source_url = src
            if "auto_check" in body:
                self.update_auto_check = bool(body.get("auto_check"))
            if "auto_download" in body:
                self.update_auto_download = bool(body.get("auto_download"))
            tok = str(body.get("auth_token", "") or "").strip()
            if tok:
                self.update_auth_token = tok
            self.update_last_message = "บันทึกการตั้งค่าการตรวจสอบอัปเดตแล้ว"
        out = self.get_update_status()
        out["ok"] = True
        out["message"] = self.update_last_message
        return out

    def check_for_updates(self, source_url: str = "") -> dict[str, Any]:
        with self.lock:
            custom_src = (source_url or "").strip()
            if custom_src:
                self.update_source_url = custom_src
            primary_url = self.update_source_url or config.UPDATE_GITHUB_RELEASES_URL
            token = self.update_auth_token

        candidates: list[dict[str, Any]] = []
        urls_to_try: list[str] = [primary_url]
        if config.UPDATE_GITHUB_MANIFEST_URL not in urls_to_try and "github.com" in primary_url:
            urls_to_try.append(config.UPDATE_GITHUB_MANIFEST_URL)

        last_err = ""
        for u in urls_to_try:
            try:
                data = _fetch_json_url(u, auth_token=token, timeout=5.0)
                if not data:
                    continue
                if "tag_name" in data:
                    # GitHub Releases API payload
                    vname = str(data.get("tag_name") or data.get("name") or "").lstrip("vV").strip()
                    rel_url = str(data.get("html_url") or config.UPDATE_REPO_URL)
                    dl_url = rel_url
                    assets = data.get("assets") or []
                    if isinstance(assets, list):
                        for a in assets:
                            if not isinstance(a, dict):
                                continue
                            aname = str(a.get("name", "")).lower()
                            if aname.endswith((".exe", ".zip")) and "win" in aname:
                                dl_url = str(a.get("browser_download_url") or dl_url)
                                break
                    candidates.append({
                        "version_name": vname,
                        "version_code": 0,
                        "notes": str(data.get("body") or data.get("name") or "").strip()[:500],
                        "download_url": dl_url,
                        "release_url": rel_url,
                        "published_at": str(data.get("published_at") or ""),
                    })
                elif "versionName" in data or "versionCode" in data:
                    # PhotoOrganizerAI update.json manifest payload
                    vname = str(data.get("versionName") or "").lstrip("vV").strip()
                    vcode = int(data.get("versionCode") or 0)
                    dl_raw = str(data.get("downloadUrl") or config.UPDATE_REPO_URL)
                    if not dl_raw.startswith(("http://", "https://")):
                        dl_raw = config.UPDATE_REPO_URL
                    candidates.append({
                        "version_name": vname,
                        "version_code": vcode,
                        "notes": str(data.get("notes") or "").strip()[:500],
                        "download_url": dl_raw,
                        "release_url": config.UPDATE_REPO_URL,
                        "published_at": str(data.get("publishedAt") or ""),
                    })
            except Exception as exc:
                last_err = str(exc)

        if not candidates:
            msg = f"ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์ตรวจสอบอัปเดตได้ ({last_err or 'offline'})"
            with self.lock:
                self.update_last_message = msg
                self.update_last_checked = time.time()
            return {
                "ok": False,
                "has_update": False,
                "current_version_name": config.APP_VERSION_NAME,
                "current_version_code": config.APP_VERSION_CODE,
                "message": msg,
            }

        # Pick the highest version across all reachable sources
        best = candidates[0]
        for c in candidates[1:]:
            if _is_newer_version(c["version_name"], c["version_code"], best["version_name"], best["version_code"]):
                best = c

        has_upd = _is_newer_version(best["version_name"], best["version_code"])
        if has_upd:
            msg = f"🎉 พบเวอร์ชันใหม่ v{best['version_name']} (ปัจจุบัน v{config.APP_VERSION_NAME})"
        else:
            msg = f"✅ เป็นเวอร์ชันล่าสุดแล้ว (v{config.APP_VERSION_NAME})"

        with self.lock:
            self.update_latest = best
            self.update_last_message = msg
            self.update_last_checked = time.time()

        return {
            "ok": True,
            "has_update": has_upd,
            "current_version_name": config.APP_VERSION_NAME,
            "current_version_code": config.APP_VERSION_CODE,
            "latest": best,
            "message": msg,
        }

    def trigger_update_action(self) -> dict[str, Any]:
        with self.lock:
            latest = dict(self.update_latest) if self.update_latest else None
        url = (
            str(latest.get("download_url") or latest.get("release_url") or config.UPDATE_REPO_URL)
            if latest
            else config.UPDATE_REPO_URL
        )
        try:
            webbrowser.open(url)
            return {
                "ok": True,
                "opened_url": url,
                "message": "เปิดหน้าดาวน์โหลดเวอร์ชันใหม่บน GitHub แล้วครับ",
            }
        except Exception as exc:
            return {
                "ok": False,
                "opened_url": url,
                "message": f"เปิดลิงก์ไม่สำเร็จ: {exc}",
            }

    def get_connect_info(self) -> dict[str, Any]:
        wifi_ip, ts_ip = _get_local_ips()
        urls: list[str] = []
        if wifi_ip:
            urls.append(f"http://{wifi_ip}:{self.port}")
        if ts_ip:
            urls.append(f"http://{ts_ip}:{self.port}")
        return {
            "lan_enabled": self.lan_enabled,
            "port": self.port,
            "pin": self.lan_pin,
            "wifi_ip": wifi_ip,
            "tailscale_ip": ts_ip,
            "urls": urls,
            "upload_dir": str(_external_import_root()),
        }

    def save_uploaded_photo(self, device: str, folder: str, filename: str, data: bytes) -> dict[str, Any]:
        safe_dev = re.sub(r"[^A-Za-z0-9ก-๙._ -]", "_", (device or "External").strip())[:40] or "External"
        safe_sub = re.sub(r"[^A-Za-z0-9ก-๙._ -]", "_", (folder or "").strip())[:50]
        safe_name = Path(filename or f"photo_{int(time.time()*1000)}.jpg").name
        safe_name = re.sub(r"[^A-Za-z0-9ก-๙._ -]", "_", safe_name)
        if Path(safe_name).suffix.lower() not in config.SUPPORTED_EXTENSIONS:
            ext = ".jpg"
            if data[:4] == b"\x89PNG":
                ext = ".png"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                ext = ".webp"
            elif len(data) >= 12 and data[4:8] == b"ftyp" and data[8:11].lower() in (b"hei", b"mif", b"msf"):
                ext = ".heic"
            safe_name = safe_name + ext
        top_dir = _external_import_root() / safe_dev
        target_dir = top_dir
        if safe_sub:
            target_dir = target_dir / safe_sub
        target_dir.mkdir(parents=True, exist_ok=True)
        resolved_target = str(target_dir.resolve())
        self.session_imported_paths.add(resolved_target)
        self.session_imported_paths.add(str(top_dir.resolve()))
        self.last_imported_path = resolved_target
        self.last_imported_label = f"{safe_dev}/{safe_sub}" if safe_sub else safe_dev
        self.external_import_ver += 1
        dest = target_dir / safe_name
        if dest.exists():
            stem, suf = dest.stem, dest.suffix
            idx = 1
            while dest.exists():
                dest = target_dir / f"{stem}_{idx}{suf}"
                idx += 1
        dest.write_bytes(data)
        return {"ok": True, "saved_path": str(dest), "folder_path": str(target_dir)}

    def clear_imported_folder(self, req_path: str = "") -> dict[str, Any]:
        imp_root = _external_import_root().resolve()
        removed = 0
        if req_path.strip():
            target = Path(req_path.strip()).resolve()
            if target.exists() and imp_root in target.parents:
                shutil.rmtree(target, ignore_errors=True)
                self.session_imported_paths.discard(str(target))
                removed = 1
        else:
            for c in list(imp_root.iterdir()):
                if c.is_dir() and not c.name.startswith("."):
                    shutil.rmtree(c, ignore_errors=True)
                    removed += 1
            self.session_imported_paths.clear()
        return {
            "ok": True,
            "removed": removed,
            "message": f"ล้างโฟลเดอร์นำเข้าแล้ว {removed} รายการ" if removed else "ไม่มีโฟลเดอร์นำเข้าค้างอยู่",
        }

    def dismiss_session_import(self, req_path: str = "") -> dict[str, Any]:
        if req_path.strip():
            self.session_imported_paths.discard(str(Path(req_path.strip()).resolve()))
        else:
            self.session_imported_paths.clear()
        self.external_import_ver += 1
        return {"ok": True, "message": "ซ่อนป้ายนำเข้าแล้ว"}

    def delete_history_session(self, session_id: int = -1, clear_all: bool = False) -> dict[str, Any]:
        if clear_all:
            deleted = self.cache_manager.clear_all_scan_sessions()
            return {"ok": True, "deleted": deleted, "message": f"ล้างประวัติการสแกนทั้งหมดแล้ว ({deleted} รายการ)"}
        deleted = self.cache_manager.delete_scan_session(session_id)
        return {
            "ok": True,
            "deleted": deleted,
            "message": f"ลบประวัติ #{session_id} แล้ว" if deleted else "ไม่พบประวัติที่ต้องการลบ",
        }

    def pull_from_remote_http(self, base_url: str, username: str = "", password: str = "", device_name: str = "RemotePC") -> dict[str, Any]:
        base_url = (base_url or "").strip()
        if not base_url.startswith(("http://", "https://")):
            return {"ok": False, "message": "URL ต้องขึ้นต้นด้วย http:// หรือ https://"}
        if not base_url.endswith("/"):
            base_url += "/"
        headers = {"User-Agent": "PhotoOrganizerAI/1.0"}
        if username:
            tok = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {tok}"

        image_urls: list[tuple[str, str]] = []
        # Try WebDAV PROPFIND first, then fallback to HTML directory listing
        try:
            req = urllib.request.Request(base_url, method="PROPFIND", headers={**headers, "Depth": "1"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                xml_txt = resp.read().decode("utf-8", errors="replace")
            for href in re.findall(r"<[^>]*href[^>]*>([^<]+)</[^>]*href>", xml_txt, flags=re.IGNORECASE):
                full = urllib.parse.urljoin(base_url, href.strip())
                name = Path(urllib.parse.unquote(urllib.parse.urlparse(full).path)).name
                if name and Path(name).suffix.lower() in config.SUPPORTED_EXTENSIONS:
                    image_urls.append((full, name))
        except Exception:
            try:
                req = urllib.request.Request(base_url, headers=headers)
                with urllib.request.urlopen(req, timeout=10) as resp:
                    html_txt = resp.read().decode("utf-8", errors="replace")
                for href in re.findall(r'href=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE):
                    full = urllib.parse.urljoin(base_url, href.strip())
                    name = Path(urllib.parse.unquote(urllib.parse.urlparse(full).path)).name
                    if name and Path(name).suffix.lower() in config.SUPPORTED_EXTENSIONS:
                        image_urls.append((full, name))
            except Exception as exc:
                return {"ok": False, "message": f"เชื่อมต่อไม่สำเร็จ: {exc}"}

        if not image_urls:
            return {"ok": False, "message": "ไม่พบไฟล์รูปภาพที่ URL นี้ (ตรวจสอบว่าเปิดแชร์ WebDAV หรือ HTTP directory แล้ว)"}

        safe_dev = re.sub(r"[^A-Za-z0-9ก-๙._ -]", "_", (device_name or "RemotePC").strip())[:40] or "RemotePC"
        target_dir = _external_import_root() / safe_dev
        target_dir.mkdir(parents=True, exist_ok=True)
        downloaded = 0
        for url, name in image_urls[:500]:
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    (target_dir / name).write_bytes(resp.read())
                downloaded += 1
            except Exception:
                continue
        return {
            "ok": True,
            "downloaded": downloaded,
            "folder_path": str(target_dir),
            "message": f"ดึงรูปจาก {safe_dev} สำเร็จ {downloaded} รูป",
        }

    def get_status_payload(self) -> dict[str, Any]:
        with self.lock:
            trash_sum = self.trash_manager.get_trash_summary()
            resume = (
                self.cache_manager.get_resume_summary(self.current_input_dir)
                if self.current_input_dir
                else None
            )
            recent_sessions = self.cache_manager.list_scan_sessions(limit=1)
            latest_sess = recent_sessions[0] if recent_sessions else None
            return {
                "run_state": self.run_state,
                "progress": round(self.progress, 4),
                "status_message": self.status_message,
                "last_error": self.last_error,
                "counts": dict(self.counts),
                "gallery_counts": {k: len(v) for k, v in self.gallery_items.items()},
                "checked_counts": {k: len(v) for k, v in self.checked_keys.items()},
                "input_dir": self.current_input_dir,
                "output_dir": self.current_output_dir,
                "grouping_engine": (
                    "SigLIP AI"
                    if self.has_siglip
                    else ("Fast Visual (32-bit)" if (self.is_desktop and struct.calcsize("P") * 8 == 32) else "Fast Visual (Mobile)")
                ),
                "is_desktop": self.is_desktop,
                "platform": sys.platform,
                "external_import_ver": self.external_import_ver,
                "last_imported_path": self.last_imported_path,
                "last_imported_label": self.last_imported_label,
                "trash_summary": {
                    "item_count": trash_sum.item_count,
                    "total_bytes": trash_sum.total_bytes,
                    "total_bytes_fmt": format_bytes(trash_sum.total_bytes),
                    "min_days_remaining": trash_sum.min_days_remaining,
                },
                "latest_session": {
                    "session_id": latest_sess.session_id,
                    "input_folder": latest_sess.input_folder,
                    "output_folder": latest_sess.output_folder,
                    "folder_name": Path(latest_sess.input_folder).name,
                    "status": latest_sess.status,
                    "total_files": latest_sess.total_files,
                    "best_count": latest_sess.best_count,
                    "set_count": latest_sess.set_count,
                    "duplicate_count": latest_sess.duplicate_count,
                    "blurry_count": latest_sess.blurry_count,
                    "timestamp": latest_sess.timestamp,
                } if latest_sess else None,
                "resume": {
                    "has_cache": resume.has_cache,
                    "is_unfinished": resume.is_unfinished,
                    "cached_count": resume.cached_count,
                    "total_files": resume.total_files,
                    "status": resume.status,
                } if resume else None,
            }

    def start_scan(self, params: dict[str, Any]) -> tuple[bool, str]:
        with self.lock:
            if self.run_state in ("running", "paused"):
                return False, "กำลังสแกนอยู่ กรุณารอหรือหยุดงานเดิมก่อน"

            input_dir = str(params.get("input_dir", "")).strip()
            output_dir = str(params.get("output_dir", "")).strip() or _default_output_dir()
            if not input_dir or not Path(input_dir).is_dir():
                return False, "ไม่พบโฟลเดอร์ Input ที่เลือก"

            blur_threshold = float(params.get("blur_threshold", config.DEFAULT_BLUR_THRESHOLD))
            blur_mode = str(params.get("blur_mode", "protect_bokeh")).strip().lower()
            if blur_mode not in ("protect_bokeh", "strict", "shake_only"):
                blur_mode = "protect_bokeh"
            mode = str(params.get("mode", "inplace")).strip().lower()
            if mode not in ("inplace", "copy", "move"):
                mode = "inplace"

            tasks = TaskSelection(
                run_blur=bool(params.get("run_blur", True)),
                run_duplicates=bool(params.get("run_duplicates", True)),
                run_grouping=bool(params.get("run_grouping", True)),
            )
            if not tasks.any_selected():
                return False, "กรุณาเลือกอย่างน้อย 1 ขั้นตอนการทำงาน"

            # Reset live state & gallery
            self.current_input_dir = str(Path(input_dir).resolve())
            self.current_output_dir = str(Path(output_dir).resolve())
            self.run_state = "running"
            self.progress = 0.0
            self.last_error = ""
            self.counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
            self.status_message = f"กำลังเริ่มต้น ({tasks.summary_label()})..."
            for cat in self.gallery_items:
                self.gallery_items[cat].clear()
                self.checked_keys[cat].clear()

            def on_progress(frac: float, msg: str) -> None:
                with self.lock:
                    self.progress = frac
                    self.status_message = msg

            def on_counts(best: int, review: int, dup: int, blurry: int) -> None:
                with self.lock:
                    self.counts = {"best": best, "set": review, "dup": dup, "blurry": blurry}

            def on_state(st: str, msg: str) -> None:
                with self.lock:
                    if st in ("running", "paused"):
                        self.run_state = st
                    self.status_message = msg

            def on_item(rec: PhotoRecord) -> None:
                cat = rec.category
                if cat not in self.gallery_items:
                    return
                key = normalize_path_key(rec.path)
                with self.lock:
                    is_new = key not in self.gallery_items[cat]
                    self.gallery_items[cat][key] = rec
                    if is_new and cat in AUTO_CHECK_CATEGORIES:
                        self.checked_keys[cat].add(key)

            def worker() -> None:
                try:
                    res: PipelineResult = self.pipeline.run(
                        input_dir=self.current_input_dir,
                        output_dir=self.current_output_dir,
                        blur_threshold=blur_threshold,
                        mode=mode,
                        tasks=tasks,
                        progress_callback=on_progress,
                        counts_callback=on_counts,
                        state_callback=on_state,
                        item_callback=on_item,
                        blur_mode=blur_mode,
                    )
                    with self.lock:
                        self.run_state = "idle"
                        if res.cancelled:
                            self.status_message = "หยุดการสแกนแล้ว (บันทึกความคืบหน้าลง cache.db เรียบร้อย)"
                        else:
                            self.progress = 1.0
                            self.counts = {
                                "best": len(res.best_picks),
                                "set": len(res.review_sets),
                                "dup": len(res.duplicates),
                                "blurry": len(res.blurry_or_closed_eyes),
                            }
                            cache_parts = []
                            if res.cache_hits_blur:
                                cache_parts.append(f"Blur {res.cache_hits_blur:,}")
                            if res.cache_hits_phash:
                                cache_parts.append(f"pHash {res.cache_hits_phash:,}")
                            if res.cache_hits_embedding:
                                cache_parts.append(f"Group {res.cache_hits_embedding:,}")
                            cache_note = f" (แคช: {', '.join(cache_parts)})" if cache_parts else ""
                            self.status_message = (
                                f"เสร็จสิ้น! สแกนทั้งหมด {res.total_scanned:,} รูป{cache_note}"
                            )
                except Exception as exc:
                    with self.lock:
                        self.run_state = "idle"
                        self.last_error = str(exc)
                        self.status_message = f"เกิดข้อผิดพลาด: {exc}"

            self.worker_thread = threading.Thread(target=worker, daemon=True)
            self.worker_thread.start()
            return True, "เริ่มการสแกนแล้ว"

    def pause_scan(self) -> None:
        with self.lock:
            if self.run_state == "running":
                self.pipeline.pause()
                self.run_state = "paused"
                self.status_message = "กำลังหยุดชั่วคราว..."

    def resume_scan(self) -> None:
        with self.lock:
            if self.run_state == "paused":
                self.pipeline.resume()
                self.run_state = "running"
                self.status_message = "กำลังทำงานต่อ..."

    def stop_scan(self) -> None:
        with self.lock:
            if self.run_state in ("running", "paused"):
                self.pipeline.stop()
                self.run_state = "stopping"
                self.status_message = "กำลังหยุดและบันทึกความคืบหน้า..."

    def get_resume_payload(self, input_dir: str) -> dict[str, Any]:
        input_dir = input_dir.strip()
        if not input_dir or not Path(input_dir).is_dir():
            return {"has_cache": False, "is_unfinished": False, "cached_count": 0, "total_files": 0, "status": "none"}
        with self.lock:
            r = self.cache_manager.get_resume_summary(input_dir)
            return {
                "has_cache": r.has_cache,
                "is_unfinished": r.is_unfinished,
                "cached_count": r.cached_count,
                "total_files": r.total_files,
                "status": r.status,
                "last_stage": r.last_stage,
                "output_dir": r.output_dir,
            }

    def clear_cache(self, input_dir: Optional[str] = None) -> tuple[bool, str, int]:
        with self.lock:
            if self.run_state in ("running", "paused"):
                return False, "กรุณาหยุดการสแกนก่อนล้างแคช", 0
            target = input_dir.strip() if input_dir else None
            if target and not Path(target).is_dir():
                target = None
            deleted = self.cache_manager.clear_cache(target)
            for cat in self.gallery_items:
                self.gallery_items[cat].clear()
                self.checked_keys[cat].clear()
            self.counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
            self.progress = 0.0
            self.last_error = ""
            self.status_message = f"ล้างแคชเรียบร้อยแล้ว ({deleted:,} รายการ) — พร้อมสแกนใหม่ทั้งหมด"
            return True, self.status_message, deleted

    def rescan(self, params: dict[str, Any]) -> tuple[bool, str]:
        with self.lock:
            if self.run_state in ("running", "paused"):
                return False, "กรุณาหยุดการสแกนปัจจุบันก่อนกดสแกนใหม่"
            input_dir = str(params.get("input_dir", "")).strip()
            if not input_dir or not Path(input_dir).is_dir():
                return False, "ไม่พบโฟลเดอร์ Input ที่เลือก"
            self.cache_manager.clear_cache(input_dir)
            return self.start_scan(params)

    def get_gallery_payload(
        self,
        category: str,
        page: int = 1,
        page_size: int = 60,
        blur_type: str = "all",
    ) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            items_od = self.gallery_items[category]
            checked = self.checked_keys[category]
            raw_records = list(items_od.values())

            # In Review Sets, ALSO include #1 Best Pick for every multi-photo set right beside #2..#N
            best_od = self.gallery_items.get(config.FOLDER_BEST_PICKS, OrderedDict())
            if category == config.FOLDER_REVIEW_SETS and raw_records:
                active_sids = {r.set_id for r in raw_records if r.set_id is not None}
                for bk, brec in best_od.items():
                    if brec.set_id is not None and brec.set_id in active_sids and bk not in items_od:
                        raw_records.append(brec)

            blur_counts: dict[str, int] = {}
            for r in raw_records:
                bt = r.blur_type or "sharp"
                blur_counts[bt] = blur_counts.get(bt, 0) + 1

            if blur_type and blur_type.lower() != "all":
                all_records = [r for r in raw_records if (r.blur_type or "sharp").lower() == blur_type.lower()]
            else:
                all_records = list(raw_records)

            if category == config.FOLDER_REVIEW_SETS:
                all_records.sort(key=lambda r: (r.set_id if r.set_id is not None else 999999, r.set_rank or 999))

            total = len(all_records)
            page = max(1, page)
            page_size = max(12, min(120, page_size))
            start = (page - 1) * page_size
            slice_recs = all_records[start : start + page_size]

            checked_recs = []
            for k in checked:
                rec = items_od.get(k)
                if rec is None and category == config.FOLDER_REVIEW_SETS:
                    rec = best_od.get(k)
                if rec is not None:
                    checked_recs.append(rec)
            est_bytes = estimate_records_total_bytes(checked_recs) if checked_recs else 0
            has_imported = any("PhotoOrganizerAI_Imports" in str(r.path) for r in raw_records)

            items_out = []
            for r in slice_recs:
                d = _record_to_dict(r, checked=(normalize_path_key(r.path) in checked))
                d["is_set_best"] = (category == config.FOLDER_REVIEW_SETS and r.category == config.FOLDER_BEST_PICKS)
                items_out.append(d)

            return {
                "category": category,
                "total": total,
                "total_unfiltered": len(raw_records),
                "page": page,
                "page_size": page_size,
                "checked_count": len(checked_recs),
                "checked_bytes_fmt": format_bytes(est_bytes),
                "has_imported": has_imported,
                "blur_counts": blur_counts,
                "items": items_out,
            }

    def get_checked_filenames_payload(self, category: str) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            items_od = self.gallery_items[category]
            checked = self.checked_keys[category]
            filenames: list[str] = []
            stems: list[str] = []
            seen: set[str] = set()
            has_imported = False
            for k, rec in items_od.items():
                if k not in checked:
                    continue
                if "PhotoOrganizerAI_Imports" in str(rec.path):
                    has_imported = True
                fn = rec.path.name
                filenames.append(fn)
                stem = rec.path.stem
                stem = re.sub(r"^(IMG_E?\d{4,})_\d+$", r"\1", stem)
                if stem and stem not in seen:
                    seen.add(stem)
                    stems.append(stem)
            return {
                "category": category,
                "count": len(filenames),
                "has_imported": has_imported,
                "filenames": filenames,
                "stems": stems,
            }

    def toggle_selection(self, category: str, keys: list[str], checked: bool) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                return {"ok": False}
            valid = set(self.gallery_items[category].keys())
            if category == config.FOLDER_REVIEW_SETS:
                valid |= set(self.gallery_items.get(config.FOLDER_BEST_PICKS, {}).keys())
            if checked:
                self.checked_keys[category].update(k for k in keys if k in valid)
            else:
                self.checked_keys[category].difference_update(keys)
            return self.get_gallery_payload(category)

    def select_all_category(self, category: str, select: bool) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                return {"ok": False}
            if select:
                self.checked_keys[category] = set(self.gallery_items[category].keys())
            else:
                self.checked_keys[category].clear()
            return self.get_gallery_payload(category)

    def perform_gallery_action(self, category: str, action: str) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                return {"ok": False, "message": "หมวดหมู่ไม่ถูกต้อง"}
            items_od = self.gallery_items[category]
            best_od = self.gallery_items.get(config.FOLDER_BEST_PICKS, OrderedDict())
            selected_keys = []
            selected_recs = []
            for k in list(self.checked_keys[category]):
                rec = items_od.get(k)
                if rec is None and category == config.FOLDER_REVIEW_SETS:
                    rec = best_od.get(k)
                if rec is not None:
                    selected_keys.append(k)
                    selected_recs.append(rec)
            if not selected_recs:
                return {"ok": False, "message": "ยังไม่ได้เลือกรูปภาพ"}

            search_roots: list[Path] = []
            if self.current_output_dir:
                search_roots.append(Path(self.current_output_dir))
            try:
                for sess in self.cache_manager.list_scan_sessions(limit=20):
                    od = sess.get("output_folder")
                    if od:
                        p = Path(od)
                        if p not in search_roots:
                            search_roots.append(p)
            except Exception:
                pass

            if action == "trash":
                res = self.trash_manager.move_to_trash(selected_recs, extra_search_roots=search_roots)
            elif action == "delete":
                res = self.trash_manager.delete_permanently(selected_recs, extra_search_roots=search_roots)
            else:
                return {"ok": False, "message": "คำสั่งไม่ถูกต้อง"}

            processed_norm = {normalize_path_key(p) for p in res.processed_paths}
            for k in selected_keys:
                if k in processed_norm:
                    for c_key in self.gallery_items:
                        self.gallery_items[c_key].pop(k, None)
                        self.checked_keys[c_key].discard(k)

            verb = "ย้ายลงถังขยะ 30 วัน" if action == "trash" else "ลบถาวร"
            return {
                "ok": True,
                "succeeded": res.succeeded_count,
                "bytes_fmt": format_bytes(res.bytes_affected),
                "errors": res.errors,
                "message": f"{verb}สำเร็จ {res.succeeded_count} ไฟล์ ({format_bytes(res.bytes_affected)})",
            }

    def finalize_output_to_source(self) -> dict[str, Any]:
        """Return remaining moved photos back to source folder and delete redundant Output copies."""
        with self.lock:
            roots: list[Path] = []
            if self.current_output_dir:
                roots.append(Path(self.current_output_dir))
            try:
                for sess in self.cache_manager.list_scan_sessions(limit=20):
                    od = sess.get("output_folder")
                    if od:
                        p = Path(od)
                        if p not in roots:
                            roots.append(p)
            except Exception:
                pass

            dest_to_orig: dict[str, Path] = {}
            for od_map in self.gallery_items.values():
                for rec in od_map.values():
                    if rec.destination_path:
                        dest_to_orig[os.path.normcase(str(rec.destination_path))] = rec.path

            fallback_in = Path(self.current_input_dir) if self.current_input_dir else None
            moved_back = 0
            redundant_deleted = 0
            bytes_freed = 0

            for root in roots:
                if not root.is_dir():
                    continue
                for cat in config.OUTPUT_FOLDERS:
                    cat_dir = root / cat
                    if not cat_dir.is_dir():
                        continue
                    for dirpath, _dnames, fnames in os.walk(cat_dir, topdown=False):
                        for fn in fnames:
                            fp = Path(dirpath) / fn
                            if not fp.is_file():
                                continue
                            sz = fp.stat().st_size
                            orig = dest_to_orig.get(os.path.normcase(str(fp)))
                            if orig is None and fallback_in is not None and fallback_in.is_dir():
                                orig = fallback_in / fn
                            if orig is not None and orig.is_file():
                                try:
                                    os.remove(str(fp))
                                    redundant_deleted += 1
                                    bytes_freed += sz
                                except OSError:
                                    pass
                            elif orig is not None:
                                try:
                                    orig.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.move(str(fp), str(orig))
                                    moved_back += 1
                                except OSError:
                                    pass
                        try:
                            if not any(Path(dirpath).iterdir()):
                                Path(dirpath).rmdir()
                        except OSError:
                            pass

            for od_map in self.gallery_items.values():
                for rec in od_map.values():
                    rec.destination_path = None

            msg = (
                f"เก็บงานเสร็จแล้ว! คืนไฟล์กลับต้นทาง {moved_back} ไฟล์ • "
                f"ลบสำเนาซ้ำซ้อน {redundant_deleted} ไฟล์ (ประหยัดพื้นที่ {format_bytes(bytes_freed)})"
            )
            return {
                "ok": True,
                "moved_back": moved_back,
                "redundant_deleted": redundant_deleted,
                "bytes_freed_fmt": format_bytes(bytes_freed),
                "message": msg,
            }

    def get_trash_payload(self) -> dict[str, Any]:
        with self.lock:
            items = self.trash_manager.list_trash_items()
            summary = self.trash_manager.get_trash_summary()
            return {
                "summary": {
                    "item_count": summary.item_count,
                    "total_bytes": summary.total_bytes,
                    "total_bytes_fmt": format_bytes(summary.total_bytes),
                    "min_days_remaining": summary.min_days_remaining,
                },
                "items": [
                    {
                        "trash_id": it.trash_id,
                        "filename": it.original_filename,
                        "original_path": it.original_path,
                        "trash_path": it.trash_path,
                        "category": it.category,
                        "file_size_fmt": format_bytes(it.file_size),
                        "trashed_at": it.trashed_at,
                        "days_remaining": it.days_remaining,
                    }
                    for it in items
                ],
            }

    def get_history_payload(self, query: str = "", session_id: Optional[int] = None, category: str = "ALL") -> dict[str, Any]:
        with self.lock:
            sessions = self.cache_manager.list_scan_sessions(search_query=query, limit=50)
            files = []
            if session_id is not None:
                recs = self.cache_manager.search_session_files(
                    session_id=session_id,
                    search_query=query,
                    category_filter=category,
                    limit=150,
                )
                files = [
                    {
                        "id": f.id,
                        "filename": f.original_filename,
                        "original_path": f.original_path,
                        "destination_path": f.destination_path,
                        "category": f.category,
                        "blur_score": round(float(f.blur_score or 0.0), 1),
                        "scanned_at": f.scanned_at,
                    }
                    for f in recs
                ]
            return {
                "sessions": [
                    {
                        "session_id": s.session_id,
                        "timestamp": s.timestamp,
                        "input_folder": s.input_folder,
                        "output_folder": s.output_folder,
                        "tasks_run": s.tasks_run,
                        "mode": s.mode,
                        "total_files": s.total_files,
                        "best_count": s.best_count,
                        "set_count": s.set_count,
                        "duplicate_count": s.duplicate_count,
                        "blurry_count": s.blurry_count,
                        "status": s.status,
                    }
                    for s in sessions
                ],
                "files": files,
            }

    def load_session_into_workspace(self, session_id: int) -> dict[str, Any]:
        """Restore a previous ScanSession and its cached results from cache.db into the active gallery."""
        from datetime import datetime as _dt

        with self.lock:
            if self.run_state in ("running", "paused"):
                return {"ok": False, "message": "กรุณาหยุดการสแกนปัจจุบันก่อนโหลดประวัติ"}

            sessions = self.cache_manager.list_scan_sessions(limit=200)
            sess = next((s for s in sessions if s.session_id == int(session_id)), None)
            if sess is None:
                return {"ok": False, "message": f"ไม่พบประวัติรอบที่ #{session_id}"}

            files = self.cache_manager.search_session_files(
                session_id=sess.session_id,
                category_filter="ALL",
                limit=50000,
            )

            for cat in self.gallery_items:
                self.gallery_items[cat].clear()
                self.checked_keys[cat].clear()

            loaded = 0
            for f in files:
                cat = f.category
                if cat not in self.gallery_items:
                    continue
                orig_p = Path(f.original_path)
                dest_p = Path(f.destination_path) if f.destination_path else None
                active_p = dest_p if (dest_p and dest_p.exists()) else (orig_p if orig_p.exists() else None)
                if active_p is None:
                    continue
                try:
                    st = active_p.stat()
                    fsize = int(st.st_size)
                    mtime_ns = int(st.st_mtime_ns)
                    cap_dt = _dt.fromtimestamp(st.st_mtime)
                except OSError:
                    fsize = 0
                    mtime_ns = 0
                    cap_dt = _dt.now()

                rec = PhotoRecord(
                    path=orig_p,
                    captured_at=cap_dt,
                    file_size=fsize,
                    mtime_ns=mtime_ns,
                    effective_sharpness=float(f.blur_score or 0.0),
                    set_id=f.set_group_id,
                    category=cat,
                    destination_path=dest_p,
                )
                key = normalize_path_key(orig_p)
                self.gallery_items[cat][key] = rec
                if cat in AUTO_CHECK_CATEGORIES:
                    self.checked_keys[cat].add(key)
                loaded += 1

            self.current_input_dir = sess.input_folder
            self.current_output_dir = sess.output_folder or _default_output_dir()
            self.counts = {
                "best": len(self.gallery_items[config.FOLDER_BEST_PICKS]),
                "set": len(self.gallery_items[config.FOLDER_REVIEW_SETS]),
                "dup": len(self.gallery_items[config.FOLDER_DUPLICATES]),
                "blurry": len(self.gallery_items[config.FOLDER_BLURRY_OR_CLOSED_EYES]),
            }
            self.progress = 1.0 if sess.status == "Completed" else 0.0
            self.last_error = ""
            folder_name = Path(sess.input_folder).name or sess.input_folder
            self.status_message = (
                f"โหลดประวัติ #{sess.session_id} ({folder_name}) กลับมาแล้ว {loaded:,} รูป "
                f"— ดูในแกลเลอรี หรือกด 'ทำต่อ' เพื่อสแกนขั้นตอนอื่นต่อจากแคชได้เลย"
            )
            return {
                "ok": True,
                "session_id": sess.session_id,
                "input_folder": sess.input_folder,
                "output_folder": self.current_output_dir,
                "loaded_count": loaded,
                "counts": dict(self.counts),
                "message": self.status_message,
            }

    def get_thumbnail_bytes(self, file_path: str, size: int = 320) -> Optional[bytes]:
        p = Path(file_path)
        if not p.is_file():
            return None
        try:
            st = p.stat()
        except OSError:
            return None
        cache_key = (str(p.resolve()), int(st.st_mtime_ns), size)
        with self.lock:
            cached = self._thumb_cache.get(cache_key)
            if cached is not None:
                self._thumb_cache.move_to_end(cache_key)
                return cached
        try:
            with Image.open(p) as img:
                try:
                    img.draft("RGB", (size, size))
                except Exception:
                    pass
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((size, size), Image.Resampling.BILINEAR)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82)
                data = buf.getvalue()
        except Exception:
            return None
        with self.lock:
            self._thumb_cache[cache_key] = data
            self._thumb_cache.move_to_end(cache_key)
            while len(self._thumb_cache) > self._thumb_cache_max:
                self._thumb_cache.popitem(last=False)
        return data


MANIFEST_JSON = json.dumps(
    {
        "name": "PhotoOrganizerAI",
        "short_name": "PhotoAI",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#090d16",
        "theme_color": "#0f172a",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    },
    ensure_ascii=False,
)

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#3b82f6"/>
      <stop offset="100%" stop-color="#8b5cf6"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="30" fill="url(#g)"/>
  <rect x="24" y="34" width="80" height="60" rx="12" fill="none" stroke="#fff" stroke-width="7"/>
  <circle cx="48" cy="56" r="7" fill="#fde047"/>
  <path d="M32 84l22-22 14 14 16-18 14 26H32z" fill="#fff" opacity="0.92"/>
</svg>"""


MOBILE_HTML = r"""<!doctype html>
<html lang="th" translate="no" class="notranslate">
<head>
<meta charset="utf-8">
<meta name="google" content="notranslate">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f172a">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="PhotoOrganizerAI">
<meta name="mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<title>PhotoOrganizerAI</title>
<style>
  :root {
    --bg: #070b14;
    --bg-grad: radial-gradient(circle at 12% 0%, rgba(59,130,246,0.16), transparent 42%), radial-gradient(circle at 88% 12%, rgba(139,92,246,0.13), transparent 38%);
    --surface: rgba(17, 24, 39, 0.88);
    --surface-solid: #111827;
    --surface2: #1e293b;
    --input-bg: #0b1220;
    --nav-bg: rgba(11, 17, 30, 0.94);
    --topbar-bg: rgba(11, 17, 30, 0.88);
    --border: rgba(148,163,184,0.16);
    --border-strong: rgba(148,163,184,0.28);
    --text: #f8fafc;
    --text-soft: #cbd5e1;
    --muted: #94a3b8;
    --primary: #3b82f6;
    --primary-2: #6366f1;
    --primary-glow: rgba(59,130,246,0.32);
    --green: #22c55e;
    --amber: #f59e0b;
    --red: #ef4444;
    --radius: 16px;
    --shadow-card: 0 8px 28px rgba(0, 0, 0, 0.28);
    --sidebar-w: 248px;
    --safe-bottom: env(safe-area-inset-bottom, 0px);
  }
  body.theme-light {
    --bg: #f1f5f9;
    --bg-grad: radial-gradient(circle at 10% 0%, rgba(59,130,246,0.10), transparent 40%), radial-gradient(circle at 90% 10%, rgba(99,102,241,0.09), transparent 38%);
    --surface: rgba(255, 255, 255, 0.94);
    --surface-solid: #ffffff;
    --surface2: #e2e8f0;
    --input-bg: #f8fafc;
    --nav-bg: rgba(255, 255, 255, 0.96);
    --topbar-bg: rgba(255, 255, 255, 0.90);
    --border: rgba(15, 23, 42, 0.11);
    --border-strong: rgba(15, 23, 42, 0.20);
    --text: #0f172a;
    --text-soft: #334155;
    --muted: #64748b;
    --shadow-card: 0 6px 22px rgba(15, 23, 42, 0.06);
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body {
    margin: 0; padding: 0; background: var(--bg); background-image: var(--bg-grad); background-attachment: fixed; color: var(--text);
    font-family: "Segoe UI Variable", "Segoe UI", -apple-system, BlinkMacSystemFont, "Noto Sans Thai", Roboto, sans-serif;
    min-height: 100vh; min-height: 100dvh; overscroll-behavior-y: contain;
    transition: background-color 0.2s ease, color 0.2s ease;
  }
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: rgba(148,163,184,0.28); border-radius: 999px; }
  ::-webkit-scrollbar-thumb:hover { background: rgba(148,163,184,0.45); }

  .topbar {
    position: sticky; top: 0; z-index: 30;
    background: var(--topbar-bg); backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border-bottom: 1px solid var(--border);
    padding: calc(10px + env(safe-area-inset-top, 0px)) 16px 10px;
    display: flex; flex-direction: column; gap: 8px;
  }
  .topbar-row1 {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; width: 100%;
  }
  .topbar-row2 {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%;
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1; }
  .brand-icon {
    width: 36px; height: 36px; border-radius: 11px; flex: 0 0 auto;
    background: linear-gradient(135deg,#3b82f6,#8b5cf6);
    display: grid; place-items: center; font-size: 18px; box-shadow: 0 4px 14px var(--primary-glow);
  }
  .brand-text { min-width: 0; overflow: hidden; }
  .brand-title { font-weight: 800; font-size: 1.05rem; letter-spacing: -0.02em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .brand-sub { font-size: 0.74rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pill-badge {
    font-size: 0.74rem; padding: 5px 12px; border-radius: 999px; white-space: nowrap; flex: 0 0 auto;
    background: rgba(59,130,246,0.16); color: #60a5fa; border: 1px solid rgba(59,130,246,0.32);
    font-weight: 700; display: inline-flex; align-items: center; gap: 6px;
  }
  body.theme-light .pill-badge { color: #2563eb; background: rgba(59,130,246,0.12); }

  main {
    padding: 16px 14px calc(92px + var(--safe-bottom));
    max-width: 740px; margin: 0 auto;
  }
  .view { display: none; animation: fadeIn 0.18s ease-out; }
  .view.active { display: block; }
  @keyframes fadeIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: none; } }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 16px; margin-bottom: 14px;
    box-shadow: var(--shadow-card);
    transition: border-color 0.18s ease, box-shadow 0.18s ease;
  }
  .card:hover { border-color: var(--border-strong); }
  .card-title {
    font-size: 0.9rem; font-weight: 700; color: var(--text);
    margin: 0 0 12px; display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }

  .chips { display: flex; gap: 8px; overflow-x: auto; padding-bottom: 6px; scrollbar-width: none; }
  .chips::-webkit-scrollbar { display: none; }
  .chip {
    flex: 0 0 auto; border: 1px solid var(--border); background: var(--surface2);
    color: var(--text); border-radius: 999px; padding: 8px 14px;
    font-size: 0.82rem; font-weight: 600; cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
    transition: all 0.14s ease;
  }
  .chip:hover { border-color: var(--primary); transform: translateY(-1px); }
  .chip.active { background: linear-gradient(135deg, var(--primary), var(--primary-2)); border-color: transparent; color: #fff; box-shadow: 0 4px 12px var(--primary-glow); }
  .chip .cnt { font-size: 0.72rem; opacity: 0.9; background: rgba(0,0,0,0.22); padding: 1px 7px; border-radius: 999px; }
  body.theme-light .chip:not(.active) .cnt { background: rgba(15,23,42,0.10); color: var(--text-soft); }

  .field { margin-top: 12px; }
  .field label { display: block; font-size: 0.78rem; font-weight: 600; color: var(--muted); margin-bottom: 6px; }
  .input-row { display: flex; gap: 8px; align-items: center; }
  input[type="text"], input[type="search"], input[type="url"], select {
    width: 100%; background: var(--input-bg); border: 1px solid var(--border); color: var(--text);
    border-radius: 12px; padding: 11px 13px; font-size: 0.88rem; outline: none;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }
  input[type="text"]:focus, input[type="search"]:focus, input[type="url"]:focus, select:focus {
    border-color: var(--primary); box-shadow: 0 0 0 3px rgba(59,130,246,0.18);
  }

  .task-item {
    display: flex; align-items: center; justify-content: space-between;
    padding: 11px 0; border-bottom: 1px solid var(--border);
  }
  .task-item:last-child { border-bottom: none; padding-bottom: 2px; }
  .task-info { padding-right: 12px; }
  .task-name { font-size: 0.91rem; font-weight: 600; color: var(--text); }
  .task-desc { font-size: 0.76rem; color: var(--muted); margin-top: 2px; }

  /* iOS / Material Toggle Switch */
  .switch { position: relative; width: 48px; height: 28px; flex: 0 0 auto; }
  .switch input { opacity: 0; width: 0; height: 0; }
  .slider-sw {
    position: absolute; top: 0; right: 0; bottom: 0; left: 0; inset: 0; background: #475569; border-radius: 999px; transition: 0.2s; cursor: pointer;
  }
  body.theme-light .slider-sw { background: #cbd5e1; }
  .slider-sw:before {
    content: ""; position: absolute; width: 22px; height: 22px; left: 3px; top: 3px;
    background: #fff; border-radius: 50%; transition: 0.2s; box-shadow: 0 1px 4px rgba(0,0,0,0.25);
  }
  .switch input:checked + .slider-sw { background: linear-gradient(135deg, var(--primary), var(--primary-2)); }
  .switch input:checked + .slider-sw:before { transform: translateX(20px); }

  .seg {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px;
    background: var(--input-bg); padding: 4px; border-radius: 12px; border: 1px solid var(--border);
  }
  .seg button {
    border: none; background: transparent; color: var(--muted); font-weight: 600;
    padding: 9px 6px; border-radius: 9px; font-size: 0.78rem; cursor: pointer; transition: all 0.15s ease;
  }
  .seg button:hover { color: var(--text); }
  .seg button.active { background: linear-gradient(135deg, var(--primary), var(--primary-2)); color: #fff; box-shadow: 0 3px 10px var(--primary-glow); }

  .range-row { display: flex; align-items: center; gap: 12px; margin-top: 6px; }
  input[type="range"] { flex: 1; accent-color: var(--primary); height: 6px; cursor: pointer; }
  .range-val { min-width: 48px; text-align: right; font-weight: 800; color: var(--primary); font-size: 0.95rem; }
  .preset-row { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
  .preset-pill {
    border: 1px solid var(--border); background: var(--input-bg); color: var(--text-soft);
    border-radius: 999px; padding: 4px 10px; font-size: 0.72rem; font-weight: 600; cursor: pointer;
    transition: all 0.14s ease;
  }
  .preset-pill:hover, .preset-pill.active { border-color: var(--primary); color: var(--primary); background: rgba(59,130,246,0.12); }

  .btn {
    border: none; border-radius: 12px; padding: 12px 16px; font-size: 0.9rem;
    font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    transition: transform 0.1s ease, opacity 0.15s ease, box-shadow 0.15s ease, filter 0.15s ease;
  }
  .btn:hover:not(:disabled) { filter: brightness(1.07); }
  .btn:active:not(:disabled) { transform: scale(0.97); }
  .btn:disabled { opacity: 0.42; cursor: not-allowed; transform: none; }
  .btn-primary { width: 100%; background: linear-gradient(135deg,#3b82f6,#4f46e5); color: #fff; box-shadow: 0 6px 18px var(--primary-glow); }
  .btn-soft { background: var(--surface2); color: var(--text); border: 1px solid var(--border); padding: 10px 13px; font-size: 0.82rem; }
  .btn-amber { background: linear-gradient(135deg,#f59e0b,#d97706); color: #fff; }
  .btn-danger { background: linear-gradient(135deg,#ef4444,#dc2626); color: #fff; }
  .btn-green { background: linear-gradient(135deg,#22c55e,#16a34a); color: #fff; }
  .btn-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }

  .prog-head { display: flex; align-items: center; justify-content: space-between; margin-top: 14px; font-size: 0.78rem; color: var(--muted); font-weight: 600; }
  .prog-pct { color: var(--primary); font-weight: 800; font-size: 0.88rem; }
  .prog-track { width: 100%; height: 11px; background: var(--input-bg); border: 1px solid var(--border); border-radius: 999px; overflow: hidden; margin: 6px 0 8px; }
  .prog-fill { height: 100%; width: 0%; background: linear-gradient(90deg,#3b82f6,#6366f1,#22c55e); transition: width 0.28s ease; border-radius: 999px; }
  .status-txt { font-size: 0.83rem; color: var(--text-soft); line-height: 1.45; }

  .stats-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-top: 14px; }
  .stat-box {
    background: var(--input-bg); border: 1px solid var(--border); border-radius: 14px;
    padding: 12px 8px; text-align: center; cursor: pointer;
    transition: transform 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
  }
  .stat-box:hover { transform: translateY(-2px); border-color: var(--primary); box-shadow: 0 6px 16px rgba(0,0,0,0.2); }
  .stat-num { font-size: 1.35rem; font-weight: 800; line-height: 1.15; }
  .stat-lbl { font-size: 0.71rem; color: var(--muted); margin-top: 4px; font-weight: 600; }

  .guide-card {
    background: linear-gradient(135deg, rgba(59,130,246,0.10), rgba(99,102,241,0.08));
    border: 1px solid rgba(99,102,241,0.26);
    border-radius: var(--radius); padding: 14px 16px; margin-bottom: 14px;
  }
  .guide-steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-top: 10px; }
  .guide-step {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 10px;
    font-size: 0.76rem; color: var(--text-soft); line-height: 1.4;
  }
  .guide-step strong { display: block; color: var(--text); font-size: 0.8rem; margin-bottom: 3px; }

  /* Gallery Grid */
  .gal-toolbar {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin: 10px 0 12px; flex-wrap: wrap;
  }
  .photo-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  @media (min-width: 560px) { .photo-grid { grid-template-columns: repeat(4, 1fr); gap: 10px; } }
  .pcard {
    position: relative; aspect-ratio: 1 / 1; border-radius: 14px; overflow: hidden;
    background: var(--input-bg); border: 2px solid transparent; cursor: pointer;
    box-shadow: 0 4px 14px rgba(0,0,0,0.18);
    transition: transform 0.16s ease, border-color 0.16s ease, box-shadow 0.16s ease;
  }
  .pcard:hover { transform: translateY(-2px); box-shadow: 0 10px 24px rgba(0,0,0,0.32); }
  .pcard:hover img { transform: scale(1.04); }
  .pcard.is-best { border-color: #22c55e; box-shadow: 0 0 0 1px rgba(34,197,94,0.45); }
  .pcard.checked { border-color: var(--red); box-shadow: 0 0 0 2px rgba(239,68,68,0.35); }
  .pcard img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform 0.22s ease; }
  .pcard-chk {
    position: absolute; top: 7px; left: 7px; width: 26px; height: 26px; border-radius: 50%;
    background: rgba(15,23,42,0.78); border: 2px solid rgba(255,255,255,0.88);
    display: grid; place-items: center; color: #fff; font-size: 13px; font-weight: 800;
    transition: transform 0.12s ease, background-color 0.12s ease;
  }
  .pcard-chk:hover { transform: scale(1.1); }
  .pcard.checked .pcard-chk { background: var(--red); border-color: #fff; }
  .pcard-badge {
    position: absolute; top: 7px; right: 6px;
    background: rgba(15,23,42,0.88); border: 1px solid rgba(148,163,184,0.35);
    border-radius: 999px; padding: 3px 7px; font-size: 0.62rem; font-weight: 700;
    color: #fde68a; max-width: calc(100% - 40px); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .pcard-badge.stars { color: #fbbf24; border-color: rgba(251,191,36,0.5); letter-spacing: -0.4px; }
  .pcard-badge.best-one { background: linear-gradient(135deg,rgba(22,163,74,0.95),rgba(202,138,4,0.95)); color: #fff; border-color: #fde047; letter-spacing: -0.4px; }
  .pcard-badge.blur-bokeh { color: #a7f3d0; border-color: rgba(52,211,153,0.45); }
  .pcard-badge.blur-warn { color: #fca5a5; border-color: rgba(248,113,113,0.45); }
  .set-group-hdr {
    grid-column: 1 / -1;
    background: linear-gradient(135deg, rgba(59,130,246,0.16), rgba(99,102,241,0.12));
    border: 1px solid rgba(96,165,250,0.35);
    border-radius: 12px; padding: 10px 14px; margin-top: 6px;
    font-size: 0.8rem; color: var(--text); font-weight: 700;
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  .pcard-meta {
    position: absolute; left: 0; right: 0; bottom: 0;
    background: linear-gradient(transparent, rgba(0,0,0,0.88));
    padding: 20px 8px 6px; font-size: 0.68rem; color: #f1f5f9;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  #view-gallery {
    padding-bottom: 186px;
  }
  .gal-pager {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-top: 14px; padding: 10px 14px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  }
  .gal-pager-info { font-size: 0.84rem; font-weight: 700; color: var(--text-soft); }
  .sticky-action {
    position: fixed; left: 12px; right: 12px; bottom: calc(74px + var(--safe-bottom));
    max-width: 720px; margin: 0 auto; z-index: 25;
    background: var(--nav-bg); backdrop-filter: blur(18px);
    border: 1px solid rgba(239,68,68,0.42); border-radius: 18px; padding: 12px 14px;
    box-shadow: 0 14px 36px rgba(0,0,0,0.48); display: none;
  }
  .sticky-action.show { display: block; }
  .sticky-top { display: flex; justify-content: space-between; font-size: 0.84rem; margin-bottom: 8px; color: #f87171; font-weight: 700; }

  /* List rows for Trash & History */
  .list-row {
    display: flex; align-items: center; gap: 12px; padding: 11px 12px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 14px; margin-bottom: 8px;
    transition: border-color 0.14s ease, transform 0.12s ease;
  }
  .list-row:hover { border-color: var(--border-strong); }
  .list-thumb { width: 58px; height: 58px; border-radius: 10px; object-fit: cover; background: var(--input-bg); flex: 0 0 auto; }
  .list-body { flex: 1; min-width: 0; }
  .list-title { font-size: 0.9rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .list-sub { font-size: 0.75rem; color: var(--muted); margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .empty { text-align: center; padding: 48px 16px; color: var(--muted); font-size: 0.92rem; line-height: 1.6; }

  /* Bottom Navigation Bar (Mobile) -> Sidebar (Desktop) */
  .sidebar-brand { display: none; }
  .sidebar-footer { display: none; }
  .bottom-nav {
    position: fixed; left: 0; right: 0; bottom: 0; z-index: 40;
    background: var(--nav-bg); backdrop-filter: blur(18px);
    border-top: 1px solid var(--border);
    padding: 6px 4px calc(8px + var(--safe-bottom));
    display: grid; grid-template-columns: repeat(5, 1fr); gap: 2px;
  }
  .nav-btn {
    border: none; background: transparent; color: var(--muted);
    display: flex; flex-direction: column; align-items: center; gap: 3px;
    padding: 6px 2px; border-radius: 12px; cursor: pointer; position: relative;
    font-size: 0.7rem; font-weight: 600; transition: all 0.15s ease;
  }
  .nav-btn:hover { color: var(--text); background: rgba(148,163,184,0.10); }
  .nav-btn .ico { font-size: 1.25rem; line-height: 1; }
  .nav-btn.active { color: #3b82f6; background: rgba(59,130,246,0.14); }
  .nav-badge {
    position: absolute; top: 2px; right: 18%; background: var(--red); color: #fff;
    font-size: 0.64rem; font-weight: 800; padding: 1px 6px; border-radius: 999px; display: none;
  }
  .nav-badge.show { display: inline-block; }

  /* Fullscreen Lightbox & Folder Browser Modal */
  .modal {
    position: fixed; top: 0; right: 0; bottom: 0; left: 0; inset: 0; z-index: 60; background: rgba(2,6,23,0.92); backdrop-filter: blur(10px);
    display: none; flex-direction: column;
  }
  .modal.open { display: flex; }
  .modal-head {
    padding: 13px 18px; display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid var(--border); background: var(--surface-solid);
  }
  .modal-body { flex: 1; overflow: auto; display: grid; place-items: center; padding: 14px; }
  .modal-body img { max-width: 100%; max-height: 78vh; max-height: 78dvh; border-radius: 12px; object-fit: contain; box-shadow: 0 18px 50px rgba(0,0,0,0.55); }
  .modal-foot {
    padding: 12px 18px calc(14px + var(--safe-bottom)); background: var(--surface-solid);
    border-top: 1px solid var(--border); display: flex; gap: 10px; align-items: center; justify-content: center; flex-wrap: wrap;
  }
  .toast {
    position: fixed; top: 72px; left: 50%; transform: translateX(-50%); z-index: 80;
    background: var(--surface-solid); color: var(--text); border: 1px solid rgba(59,130,246,0.45);
    padding: 10px 18px; border-radius: 999px; font-size: 0.85rem; font-weight: 600;
    box-shadow: 0 12px 30px rgba(0,0,0,0.38); display: none; max-width: 92vw; text-align: center;
  }
  .browser-shell {
    display: flex; flex-direction: column; width: 100%; height: 100%;
    background: var(--bg); overflow: hidden;
  }
  @media (min-width: 760px) {
    #browserModal { padding: 24px; align-items: center; justify-content: center; }
    .browser-shell {
      width: min(880px, 94vw); height: min(84vh, 740px);
      border-radius: 18px; border: 1px solid var(--border-strong);
      box-shadow: 0 24px 64px rgba(0,0,0,0.6);
    }
  }
  .browser-bar {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 10px 16px; background: var(--surface); border-bottom: 1px solid var(--border);
  }
  .browser-sec-title {
    font-size: 0.78rem; font-weight: 700; color: var(--muted);
    margin: 6px 0 8px; display: flex; align-items: center; justify-content: space-between;
  }
  .browser-dirs {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    gap: 8px; margin-bottom: 14px;
  }
  .browser-dirs .list-row { margin-bottom: 0; padding: 10px 12px; }
  .browser-banner {
    background: rgba(34,197,94,0.13); border: 1px solid rgba(34,197,94,0.42);
    color: #22c55e; border-radius: 12px; padding: 10px 13px;
    font-size: 0.82rem; font-weight: 700; margin-bottom: 12px;
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }
  .browser-preview-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 8px;
  }
  .bthumb {
    position: relative; aspect-ratio: 1 / 1; border-radius: 10px; overflow: hidden;
    background: var(--input-bg); border: 1px solid var(--border);
  }
  .bthumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .bthumb-lbl {
    position: absolute; left: 0; right: 0; bottom: 0;
    background: linear-gradient(transparent, rgba(0,0,0,0.85));
    color: #f8fafc; font-size: 0.62rem; padding: 12px 5px 3px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .bthumb-more {
    aspect-ratio: 1 / 1; border-radius: 10px; background: var(--surface2);
    border: 1px dashed var(--border-strong); display: grid; place-items: center;
    text-align: center; padding: 8px; font-size: 0.78rem; font-weight: 700; color: var(--text-soft);
  }
  .desktop-only { display: none; }

  /* ==================== DESKTOP STUDIO LAYOUT (>= 960px) ==================== */
  @media (min-width: 960px) {
    .desktop-only { display: inline-flex; }
    .bottom-nav {
      top: 0; bottom: 0; left: 0; right: auto; width: var(--sidebar-w);
      border-top: none; border-right: 1px solid var(--border);
      padding: 18px 14px;
      display: flex; flex-direction: column; gap: 6px;
    }
    .sidebar-brand {
      display: flex; align-items: center; gap: 11px;
      padding: 6px 8px 16px; margin-bottom: 6px;
      border-bottom: 1px solid var(--border);
    }
    .sidebar-brand .brand-icon { width: 42px; height: 42px; font-size: 21px; border-radius: 13px; }
    .sidebar-brand .brand-title { font-size: 1.08rem; }
    .nav-btn {
      flex-direction: row; justify-content: flex-start; gap: 12px;
      padding: 12px 14px; font-size: 0.9rem; width: 100%; border-radius: 13px;
    }
    .nav-btn .ico { font-size: 1.18rem; width: 22px; text-align: center; }
    .nav-btn.active {
      background: linear-gradient(135deg, rgba(59,130,246,0.22), rgba(99,102,241,0.18));
      color: #60a5fa; border: 1px solid rgba(59,130,246,0.30);
    }
    body.theme-light .nav-btn.active { color: #2563eb; background: rgba(59,130,246,0.12); }
    .nav-badge { position: static; margin-left: auto; font-size: 0.72rem; padding: 2px 8px; }
    .sidebar-footer {
      display: flex; flex-direction: column; gap: 8px;
      margin-top: auto; padding-top: 14px; border-top: 1px solid var(--border);
      font-size: 0.73rem; color: var(--muted);
    }

    .topbar {
      margin-left: var(--sidebar-w);
      flex-direction: row; align-items: center; justify-content: space-between;
      padding: 12px 28px; min-height: 64px;
    }
    .topbar-row1 { width: auto; flex: 1; }
    .topbar-row1 .brand-icon { display: none; }
    .topbar-row2 { width: auto; flex: 0 0 auto; gap: 10px; }
    .topbar-row2 #btnTopInstall { flex: 0 0 auto; padding: 8px 14px; }

    main {
      margin-left: var(--sidebar-w);
      max-width: 1420px;
      padding: 24px 30px 110px;
    }
    .scan-grid {
      display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(360px, 0.85fr);
      gap: 20px; align-items: start;
    }
    .scan-col-right { position: sticky; top: 86px; }
    .photo-grid { grid-template-columns: repeat(auto-fill, minmax(185px, 1fr)); gap: 12px; }
    .sticky-action {
      left: calc(var(--sidebar-w) + 30px); right: 30px; bottom: 20px;
      max-width: 820px;
    }
    .connect-grid {
      display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; align-items: start;
    }
    .history-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); gap: 14px;
    }
    .history-grid .empty { grid-column: 1 / -1; }
    .toast { left: calc(50% + var(--sidebar-w) / 2); }
  }
</style>
</head>
<body>

<header class="topbar">
  <div class="topbar-row1">
    <div class="brand">
      <div class="brand-icon">📸</div>
      <div class="brand-text">
        <div class="brand-title">PhotoOrganizerAI</div>
        <div class="brand-sub" id="engineSub">กำลังเตรียมพร้อม...</div>
      </div>
    </div>
    <span class="pill-badge" id="runStatePill">พร้อม</span>
  </div>
  <div class="topbar-row2">
    <button class="btn btn-soft" style="padding:7px 11px;font-size:0.78rem;border-radius:10px;white-space:nowrap;" onclick="toggleTheme()" id="btnThemeToggle" title="สลับโหมดมืด/สว่าง">☀️ สว่าง</button>
    <button class="btn btn-soft" style="padding:7px 12px;font-size:0.76rem;border-radius:10px;white-space:nowrap;flex:1;" onclick="openInstallModal()" id="btnTopInstall">📲 ติดตั้ง / อัปเดต</button>
    <select id="langSelect" onchange="setLanguage(this.value)" style="width:auto;background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:10px;padding:7px 10px;font-size:0.76rem;font-weight:600;outline:none;flex:0 0 auto;">
      <option value="th">🇹🇭 ภาษาไทย</option>
      <option value="en">🇺🇸 English</option>
      <option value="zh">🇨🇳 中文</option>
      <option value="ja">🇯🇵 日本語</option>
      <option value="ko">🇰🇷 한국어</option>
      <option value="es">🇪🇸 Español</option>
      <option value="fr">🇫🇷 Français</option>
      <option value="de">🇩🇪 Deutsch</option>
    </select>
    <button class="btn btn-soft" id="btnDesktopQuit" style="display:none;padding:7px 11px;font-size:0.76rem;border-radius:10px;border-color:rgba(239,68,68,0.4);color:#f87171;white-space:nowrap;" onclick="quitDesktopApp()" title="ปิดโปรแกรม"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg> ปิด</button>
  </div>
</header>

<div class="toast" id="toast"></div>

<main>
  <div id="bulkProgressBanner" style="display:none;background:linear-gradient(135deg,rgba(239,68,68,0.18),rgba(245,158,11,0.16));border:1px solid rgba(248,113,113,0.5);border-radius:14px;padding:10px 12px;margin-bottom:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
      <div style="font-size:0.82rem;font-weight:700;color:#fecaca;" id="bulkProgressText">🗑 กำลังลบไฟล์...</div>
      <div style="font-size:0.76rem;font-weight:700;color:#fde68a;" id="bulkProgressPct">0%</div>
    </div>
    <div class="prog-track" style="margin:0;height:8px;"><div class="prog-fill" id="bulkProgressFill" style="background:linear-gradient(90deg,#f59e0b,#ef4444);"></div></div>
  </div>
  <div id="appUpdateBanner" style="display:none;background:linear-gradient(135deg,rgba(34,197,94,0.18),rgba(59,130,246,0.18));border:1px solid rgba(34,197,94,0.5);border-radius:14px;padding:10px 12px;margin-bottom:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
      <div style="font-size:0.82rem;font-weight:700;color:#bbf7d0;" id="appUpdateBannerText">🎉 พบอัปเดตเวอร์ชันใหม่!</div>
      <button class="btn btn-green" style="padding:7px 12px;font-size:0.76rem;flex:0 0 auto;" onclick="triggerApkUpdate()">⬇ อัปเดตเลย</button>
    </div>
  </div>
  <!-- VIEW 1: SCAN -->
  <section class="view active" id="view-scan">
   <div class="scan-grid">
    <div class="scan-col-left">
    <div class="card">
      <div class="card-title">
        <span>📁 1. เลือกโฟลเดอร์รูปภาพ</span>
        <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;border-color:rgba(56,189,248,0.45);color:#38bdf8;" onclick="openRemoteImportQuick()">📲 iPhone/iPad</button>
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;" onclick="pickExternalUsb()">🔌 USB/SSD</button>
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;" onclick="pickFolderSmart('input')">📂 เรียกดู</button>
        </div>
      </div>
      <div class="chips" id="externalChips" style="display:none;margin-bottom:4px;"></div>
      <div class="chips" id="quickFolders"></div>
      <div class="field">
        <label>โฟลเดอร์ต้นทางที่เก็บรูป (Input)</label>
        <div class="input-row">
          <input type="text" id="inputDir" placeholder="เลือกโฟลเดอร์รูปภาพ เช่น C:\Users\...\Pictures">
          <button class="btn btn-soft" style="white-space:nowrap;padding:10px 12px;" onclick="pickFolderSmart('input')" title="เลือกโฟลเดอร์ต้นทาง">📂 เลือก</button>
          <button class="btn btn-soft desktop-only" id="btnOpenInExplorer" style="white-space:nowrap;padding:10px 11px;" onclick="openFolderInExplorer('input')" title="เปิดโฟลเดอร์ใน Explorer">↗</button>
        </div>
      </div>
      <div class="field">
        <label>โฟลเดอร์ปลายทาง (Output — ใช้เมื่อเลือกโหมด Copy / Move)</label>
        <div class="input-row">
          <input type="text" id="outputDir">
          <button class="btn btn-soft" style="white-space:nowrap;padding:10px 12px;" onclick="pickFolderSmart('output')" title="เลือกโฟลเดอร์ปลายทาง">📂 เลือก</button>
          <button class="btn btn-soft desktop-only" id="btnOpenOutExplorer" style="white-space:nowrap;padding:10px 11px;" onclick="openFolderInExplorer('output')" title="เปิดโฟลเดอร์ปลายทางใน Explorer">↗</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>⚡ 2. ขั้นตอนและการตั้งค่า AI</span></div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name">1. คัดแยกภาพเบลอ / หลับตา</div>
          <div class="task-desc">วิเคราะห์ความคมชัดด้วย OpenCV และตรวจจับดวงตาด้วย MediaPipe AI</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkBlur" checked><span class="slider-sw"></span></label>
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name">2. ค้นหารูปซ้ำ (Duplicates)</div>
          <div class="task-desc">ตรวจจับภาพซ้ำและภาพคล้ายกันด้วย Perceptual Hash</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkDup" checked><span class="slider-sw"></span></label>
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name">3. จัดกลุ่มภาพชุด &amp; คัด Best Pick</div>
          <div class="task-desc">รวมภาพถ่ายรัวด้วย AI และให้ดาวเลือกภาพที่คมชัดที่สุดอัตโนมัติ</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkGroup" checked><span class="slider-sw"></span></label>
      </div>

      <div class="field" style="margin-top:14px;">
        <label>เกณฑ์ความเบลอ (ค่าสูง = คัดออกเข้มงวดขึ้น)</label>
        <div class="range-row">
          <input type="range" id="blurRange" min="20" max="500" step="5" value="100" oninput="onBlurRangeChange(this.value)">
          <span class="range-val" id="blurVal">100</span>
        </div>
        <div class="preset-row">
          <button type="button" class="preset-pill" data-blur="60" onclick="setBlurPreset(60)">🟢 ผ่อนปรน (60)</button>
          <button type="button" class="preset-pill active" data-blur="100" onclick="setBlurPreset(100)">🔵 มาตรฐาน (100)</button>
          <button type="button" class="preset-pill" data-blur="160" onclick="setBlurPreset(160)">🟠 เข้มงวด (160)</button>
        </div>
      </div>

      <div class="field">
        <label>ระดับการแยกประเภทภาพเบลอ (Photography Blur Mode)</label>
        <select id="blurModeSelect" style="width:100%;font-size:0.84rem;font-weight:600;">
          <option value="protect_bokeh">✨ ปกป้องภาพโบเก้ &amp; หน้าชัดหลังเบลอ (แนะนำ — คัดเฉพาะสั่นไหว / หลังชัดหน้าเบลอ / หลุดโฟกัส)</option>
          <option value="strict">🎯 คัดเข้มทุกระดับ (รวมหน้าชัดหลังเบลอที่ค่าคมรวมต่ำ)</option>
          <option value="shake_only">💨 เฉพาะภาพสั่นไหว &amp; หลุดโฟกัสทั้งภาพเท่านั้น</option>
        </select>
      </div>

      <div class="field">
        <label>โหมดจัดการไฟล์</label>
        <div class="seg">
          <button type="button" id="modeInplace" class="active" onclick="setMode('inplace')">⚡ ไม่สร้างสำเนา</button>
          <button type="button" id="modeCopy" onclick="setMode('copy')">Copy (คัดลอก)</button>
          <button type="button" id="modeMove" onclick="setMode('move')">Move (ย้าย)</button>
        </div>
        <div id="modeHintTxt" style="font-size:0.74rem;color:#22c55e;margin-top:7px;line-height:1.45;">
          ✨ แนะนำ "ไม่สร้างสำเนา" (ประหยัดพื้นที่ 100%) — ลบรูปเสียออกแล้ว รูปดีทั้งหมดจะอยู่โฟลเดอร์ต้นทางเดิมทันที
        </div>
      </div>
    </div>
    </div>

    <div class="scan-col-right">
    <div class="card">
      <div class="card-title"><span>🚀 3. เริ่มสแกนและติดตามผล</span></div>
      <div id="resumeBanner" style="display:none;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.45);color:#f59e0b;border-radius:12px;padding:10px 12px;font-size:0.8rem;font-weight:600;margin-bottom:10px;line-height:1.45;"></div>
      <div id="latestSessionBanner" style="display:none;background:rgba(34,197,94,0.12);border:1px solid rgba(34,197,94,0.4);color:#22c55e;border-radius:12px;padding:10px 12px;font-size:0.8rem;margin-bottom:10px;">
        <div id="latestSessionText" style="font-weight:600;margin-bottom:8px;"></div>
        <div style="display:flex;gap:8px;">
          <button class="btn btn-green" style="padding:8px 12px;font-size:0.78rem;flex:1;" onclick="loadLatestSession(false)">📂 โหลดแคชมาทำต่อ</button>
          <button class="btn btn-soft" style="padding:8px 12px;font-size:0.78rem;flex:1;" onclick="loadLatestSession(true)">🖼 เปิดแกลเลอรี</button>
        </div>
      </div>

      <div class="btn-row" style="margin-top:0;">
        <button class="btn btn-primary" id="btnStart" onclick="startScan()">▶ เริ่มสแกน</button>
        <button class="btn btn-amber" id="btnPause" onclick="pauseScan()" disabled>⏸ หยุดชั่วคราว</button>
      </div>
      <div class="btn-row">
        <button class="btn btn-green" id="btnResume" onclick="resumeScan()" disabled>▶ ทำต่อ</button>
        <button class="btn btn-danger" id="btnStop" onclick="stopScan()" disabled>⏹ หยุด</button>
      </div>
      <div class="btn-row">
        <button class="btn btn-soft" id="btnRescan" onclick="rescanFolder()">🔄 สแกนใหม่</button>
        <button class="btn btn-soft" id="btnClearCache" style="border-color:rgba(239,68,68,0.45);color:#ef4444;" onclick="clearCache()">🗑 ล้างแคช</button>
      </div>

      <div class="prog-head">
        <span>ความคืบหน้าการสแกน</span>
        <span class="prog-pct" id="progPctTxt">0%</span>
      </div>
      <div class="prog-track"><div class="prog-fill" id="progFill"></div></div>
      <div class="status-txt" id="statusTxt">พร้อมใช้งาน — เลือกโฟลเดอร์ด้านซ้ายแล้วกดเริ่มสแกน</div>

      <div class="stats-grid">
        <div class="stat-box" style="border-top:3px solid #ef4444;" onclick="jumpGallery('4_Blurry_or_ClosedEyes')">
          <div class="stat-num" style="color:#ef4444;" id="cntBlurry">0</div>
          <div class="stat-lbl">เบลอ/หลับตา</div>
        </div>
        <div class="stat-box" style="border-top:3px solid #f59e0b;" onclick="jumpGallery('3_Duplicates')">
          <div class="stat-num" style="color:#f59e0b;" id="cntDup">0</div>
          <div class="stat-lbl">รูปซ้ำ</div>
        </div>
        <div class="stat-box" style="border-top:3px solid #3b82f6;" onclick="jumpGallery('2_Review_Sets')">
          <div class="stat-num" style="color:#3b82f6;" id="cntSet">0</div>
          <div class="stat-lbl">จัดชุด</div>
        </div>
        <div class="stat-box" style="border-top:3px solid #22c55e;" onclick="jumpGallery('1_Best_Picks')">
          <div class="stat-num" style="color:#22c55e;" id="cntBest">0</div>
          <div class="stat-lbl">Best Picks</div>
        </div>
      </div>
    </div>

    <div class="guide-card">
      <div style="font-weight:700;font-size:0.84rem;color:var(--text);">💡 วิธีใช้งานง่ายๆ ใน 3 ขั้นตอน</div>
      <div class="guide-steps">
        <div class="guide-step"><strong>1. เลือกโฟลเดอร์</strong>กดปุ่ม "📂 เลือก" หรือเลือกโฟลเดอร์ด่วนด้านบน</div>
        <div class="guide-step"><strong>2. กดเริ่มสแกน</strong>AI จะคัดรูปเบลอ รูปซ้ำ และจัดชุดให้ดาวอัตโนมัติ</div>
        <div class="guide-step"><strong>3. ตรวจดูและลบ</strong>คลิกการ์ดตัวเลขเพื่อเปิดแกลเลอรีและย้ายลงถังขยะ 30 วัน</div>
      </div>
    </div>
    </div>
   </div>
  </section>

  <!-- VIEW 2: GALLERY -->
  <section class="view" id="view-gallery">
    <div class="chips" id="galCats"></div>
    <div class="chips" id="galBlurFilters" style="display:none;margin-top:6px;"></div>
    <div class="gal-toolbar">
      <span style="font-size:0.8rem;color:var(--muted);" id="galInfo">0 รูป</span>
      <div style="display:flex;gap:6px;">
        <button class="btn btn-soft" style="padding:7px 11px;font-size:0.76rem;" onclick="selectAllGal(true)">เลือกทั้งหมด</button>
        <button class="btn btn-soft" style="padding:7px 11px;font-size:0.76rem;" onclick="selectAllGal(false)">ล้างที่เลือก</button>
      </div>
    </div>
    <button class="btn btn-soft" id="btnFinalizeOutput" style="width:100%;margin-bottom:10px;padding:9px 12px;font-size:0.78rem;border-color:rgba(34,197,94,0.45);color:#86efac;" onclick="finalizeOutputToSource()">🧹 เก็บงาน: คืนรูปที่เหลือกลับต้นทาง &amp; ล้างโฟลเดอร์สำเนา</button>
    <div class="photo-grid" id="photoGrid"></div>
    <div class="gal-pager" id="galPager" style="display:none;">
      <button class="btn btn-soft" style="padding:8px 13px;font-size:0.8rem;" id="btnGalPrev" onclick="stepGalPage(-1)">◀ ก่อนหน้า</button>
      <span class="gal-pager-info" id="galPageInfo">หน้า 1 / 1</span>
      <button class="btn btn-soft" style="padding:8px 13px;font-size:0.8rem;" id="btnGalNext" onclick="stepGalPage(1)">ถัดไป ▶</button>
    </div>
    <div class="empty" id="galEmpty" style="display:none;">ยังไม่มีรูปในหมวดหมู่นี้<br>กดสแกนในแท็บ "คัดแยก" เพื่อดูผลลัพธ์แบบเรียลไทม์</div>
  </section>

  <!-- VIEW 5: CONNECT & EXTERNAL SOURCES -->
  <section class="view" id="view-connect">
   <div class="connect-grid">
    <div class="card">
      <div class="card-title">
        <span>💾 USB / SSD / Flash Drive / External HDD</span>
        <button class="btn btn-soft" style="padding:5px 10px;font-size:0.74rem;" onclick="loadExternalDrives()">🔄 รีเฟรช</button>
      </div>
      <div id="externalDriveList"></div>
      <button class="btn btn-primary" style="margin-top:8px;" onclick="pickExternalUsb()">🔌 เลือกไดรฟ์ USB / SSD / External Disk</button>
      <div style="font-size:0.73rem;color:var(--muted);margin-top:8px;line-height:1.4;">
        รองรับ USB OTG, External SSD, Flash Drive, Hard Disk และ SD Card (หากเสียบสายแล้วให้กด "รีเฟรช" หรือปุ่มเลือกด้านบน)
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>📡 เชื่อมต่อ Wi-Fi / Hotspot / Tailscale (มือถืออื่น • Tablet • iPhone • iPad • PC • Mac)</span></div>
      <div class="task-item" style="padding-top:2px;">
        <div class="task-info">
          <div class="task-name">เปิดรับเชื่อมต่อผ่าน Wi-Fi / Hotspot</div>
          <div class="task-desc">สแกน QR Code จากมือถืออื่น, iPhone, iPad, Tablet, PC, Mac เพื่อส่งรูปเข้ามาสแกนหรือดูผล</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkLanShare" onchange="toggleLanShare(this.checked)"><span class="slider-sw"></span></label>
      </div>
      <div id="lanInfoBox" style="display:none;margin-top:10px;background:#0b1220;border:1px solid rgba(59,130,246,0.35);border-radius:12px;padding:12px;">
        <div id="lanQrWrap" style="display:none;text-align:center;margin-bottom:10px;">
          <img id="lanQrImg" alt="QR Code" style="width:176px;height:176px;border-radius:12px;background:#fff;padding:6px;display:inline-block;">
          <div style="font-size:0.74rem;color:#93c5fd;margin-top:4px;">ใช้กล้อง iPhone / iPad / Android / Tablet สแกนเพื่อเชื่อมต่อทันที (ปลดล็อก PIN อัตโนมัติ)</div>
        </div>
        <div style="font-size:0.76rem;color:var(--muted);">หรือเปิดลิงก์นี้บน Safari / Chrome ของ PC, Mac, iPhone, iPad, Tablet:</div>
        <div id="lanUrlsWrap" style="margin-top:6px;display:flex;flex-direction:column;gap:6px;"></div>
        <div style="margin-top:10px;display:flex;align-items:center;justify-content:space-between;background:rgba(59,130,246,0.12);padding:8px 12px;border-radius:10px;">
          <span style="font-size:0.78rem;color:#93c5fd;">รหัส PIN ความปลอดภัย:</span>
          <strong id="lanPinText" style="font-size:1.15rem;letter-spacing:0.18em;color:#fff;">------</strong>
        </div>
      </div>

      <div id="wifiPeersWrap" style="margin-top:12px;display:none;">
        <div style="font-size:0.8rem;font-weight:700;color:#93c5fd;margin-bottom:6px;">📶 อุปกรณ์ PhotoOrganizerAI ที่พบในวง Wi-Fi เดียวกัน</div>
        <div id="wifiPeersList"></div>
      </div>

      <div style="margin-top:14px;border-top:1px solid var(--border);padding-top:12px;">
        <div style="font-size:0.84rem;font-weight:700;margin-bottom:8px;">📤 ส่งรูปจาก iPhone / iPad / มือถืออื่น / Tablet / PC / Mac เข้ามาสแกน</div>
        <div class="field" style="margin-top:0;">
          <label>ชื่ออุปกรณ์ / อัลบั้มปลายทาง (ตรวจจับอัตโนมัติ — แก้ไขได้)</label>
          <input type="text" id="uploadDeviceName" value="iPhone" placeholder="เช่น iPhone, iPad, GalaxyTab, MacBook">
        </div>
        <div style="margin-top:10px;background:rgba(14,165,233,0.12);border:1px solid rgba(56,189,248,0.4);border-radius:12px;padding:11px;">
          <div style="font-size:0.8rem;font-weight:700;color:#bae6fd;margin-bottom:6px;">🍎 แนะนำสำหรับ iPhone / iPad (ได้ชื่อจริง IMG_XXXX + ลบใน Photos ได้ 100%)</div>
          <button class="btn btn-primary" style="width:100%;padding:10px;font-size:0.82rem;background:linear-gradient(135deg,#0ea5e9,#6366f1);" onclick="runIosSendShortcut()">🚀 ส่งรูปผ่านคำสั่งลัด "PhotoAI Send"</button>
          <div style="font-size:0.72rem;color:#cbd5e1;margin-top:6px;line-height:1.45;">
            Safari บน iPad/iPhone มักเปลี่ยนชื่อรูปเป็นรหัสสุ่ม (UUID) ทำให้ลบอัตโนมัติไม่เจอรูป — ส่งผ่าน <b>PhotoAI Send</b> จะได้ชื่อจริง <code>IMG_XXXX</code> + วันที่ถ่ายครบ!
          </div>
          <div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;">
            <a class="btn btn-green" id="btnInstallSendShortcut" style="flex:1;text-decoration:none;padding:8px 10px;font-size:0.75rem;" href="https://www.icloud.com/shortcuts/39a2b6bb3bd443e9ade491544a149794" target="_blank" rel="noopener" onclick="return openSavedSendShortcut(event)">📥 ติดตั้ง PhotoAI Send (1 คลิก)</a>
            <a class="btn btn-soft" style="flex:1;text-decoration:none;padding:8px 10px;font-size:0.74rem;" href="https://apps.apple.com/app/shortcuts/id915249334" target="_blank" rel="noopener">📱 โหลดแอป Shortcuts (ฟรี)</a>
          </div>
          <details id="iosSendGuide" style="margin-top:8px;background:rgba(15,23,42,0.55);border:1px solid var(--border);border-radius:10px;padding:9px 10px;">
            <summary style="cursor:pointer;font-size:0.75rem;font-weight:700;color:#93c5fd;">📖 คู่มือสร้างเอง / เปลี่ยนลิงก์ iCloud (ไม่บังคับ)</summary>
            <ol style="margin:8px 0 0;padding-left:18px;font-size:0.75rem;color:#cbd5e1;line-height:1.6;">
              <li>เปิดแอป <b>Shortcuts</b> บน iPad/iPhone → แตะ <b>+</b> → ตั้งชื่อว่า <code style="color:#93c5fd;">PhotoAI Send</code></li>
              <li><b>บล็อก 1 — Select Photos:</b> แตะ <code>&gt;</code> → เปิดสวิตช์ <b>Select Multiple</b></li>
              <li><b>บล็อก 2 — Repeat with Each</b> (ใน <code>Photos</code>)</li>
              <li><b>บล็อก 3 (ในลูป) — Get Details of Images:</b> แตะ <code>Detail</code> เลือก <b>Name</b> ของ <code>Repeat Item</code></li>
              <li><b>บล็อก 4 (ในลูป) — Get Contents of URL:</b> ช่อง URL ใส่ <code>[Shortcut Input]&amp;filename=[Name]</code> → แตะ <code>&gt;</code> → Method = <b>POST</b>, Request Body = <b>File</b> → เลือก <code>[Repeat Item]</code></li>
            </ol>
            <div style="display:flex;gap:6px;margin-top:8px;">
              <input type="url" id="icloudSendUrlInput" placeholder="https://www.icloud.com/shortcuts/..." style="flex:1;padding:6px 8px;font-size:0.72rem;">
              <button class="btn btn-soft" style="padding:6px 9px;font-size:0.72rem;white-space:nowrap;" onclick="saveIcloudSendUrl()">💾 บันทึก</button>
            </div>
          </details>
        </div>
        <div class="btn-row" style="margin-top:10px;">
          <button class="btn btn-primary" style="padding:10px;font-size:0.8rem;" onclick="document.getElementById('fileUploadPhotos').click()">📷 เลือกรูปภาพ (Safari/Chrome)</button>
          <button class="btn btn-soft" style="padding:10px;font-size:0.8rem;" onclick="document.getElementById('fileUploadFolder').click()">📁 เลือกทั้งโฟลเดอร์</button>
        </div>
        <input type="file" id="fileUploadPhotos" accept="image/*" multiple style="display:none;" onchange="uploadSelectedFiles(this)">
        <input type="file" id="fileUploadFolder" webkitdirectory multiple style="display:none;" onchange="uploadSelectedFiles(this)">
        <div id="uploadProgressWrap" style="display:none;margin-top:10px;">
          <div class="prog-track"><div class="prog-fill" id="uploadProgFill"></div></div>
          <div class="status-txt" id="uploadStatusTxt">กำลังอัปโหลด...</div>
        </div>
        <button class="btn btn-green" id="btnScanUploaded" style="display:none;width:100%;margin-top:10px;" onclick="scanUploadedFolder()">✨ สแกนรูปที่รับมาทันที</button>
      </div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>🔵 Bluetooth (มือถืออื่น • Tablet • PC • Mac)</span>
        <button class="btn btn-soft" style="padding:5px 10px;font-size:0.74rem;" onclick="loadBluetoothStatus()">🔄 รีเฟรช</button>
      </div>
      <div id="btPermBanner" style="display:none;margin-bottom:10px;">
        <button class="btn btn-amber" style="width:100%;padding:10px;font-size:0.82rem;" onclick="requestBtPerms()">🔓 อนุญาตสิทธิ์ Bluetooth เพื่อดูอุปกรณ์ที่จับคู่</button>
      </div>
      <div class="btn-row" style="margin-top:0;">
        <button class="btn btn-primary" style="padding:10px;font-size:0.78rem;" onclick="makeBtDiscoverable()">🔵 เปิดรับไฟล์ Bluetooth</button>
        <button class="btn btn-soft" style="padding:10px;font-size:0.78rem;" id="btnBtServer" onclick="toggleBtServer()">📡 แชร์ BT Direct: ปิด</button>
      </div>
      <div style="font-size:0.73rem;color:var(--muted);margin-top:8px;line-height:1.45;">
        • <strong>Android / Tablet / PC / Mac:</strong> ส่งรูปผ่าน Bluetooth Share หรือ Quick Share แล้วกดสแกนโฟลเดอร์รับด้านล่าง หรือดึงตรงผ่าน BT Direct (ไม่ต้องใช้ Wi-Fi)<br>
        • <strong>iPhone / iPad:</strong> iOS ไม่อนุญาตส่งไฟล์ผ่าน Bluetooth OPP แนะนำให้สแกน <strong>QR Code ผ่าน Wi-Fi / Hotspot</strong> ด้านบนแทน (เร็วกว่า Bluetooth 20 เท่า)
      </div>

      <div id="btRecvSection" style="margin-top:12px;">
        <div style="font-size:0.8rem;font-weight:700;color:#cbd5e1;margin-bottom:6px;">📥 โฟลเดอร์ที่รับไฟล์จาก Bluetooth / Quick Share</div>
        <div id="btRecvList"></div>
      </div>

      <div id="btDevSection" style="margin-top:12px;">
        <div style="font-size:0.8rem;font-weight:700;color:#cbd5e1;margin-bottom:6px;">🔗 อุปกรณ์ Bluetooth ที่จับคู่ไว้ (ดึงรูปตรงผ่าน BT Direct)</div>
        <div id="btDevList"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span>💻 ดึงรูปจาก PC / Mac / NAS (WebDAV / HTTP Share)</span></div>
      <div class="field" style="margin-top:0;">
        <label>URL โฟลเดอร์บน PC / Mac / NAS (รองรับ WebDAV &amp; HTTP Index)</label>
        <input type="text" id="remoteUrl" placeholder="http://192.168.1.50:8000/photos/">
      </div>
      <div class="btn-row">
        <div class="field" style="margin-top:6px;">
          <label>ชื่อโฟลเดอร์ปลายทาง</label>
          <input type="text" id="remoteDeviceName" value="PC_Mac" placeholder="MacBook / HomePC">
        </div>
        <div class="field" style="margin-top:6px;">
          <label>Username (ถ้ามี)</label>
          <input type="text" id="remoteUser" placeholder="ไม่บังคับ">
        </div>
      </div>
      <div class="field">
        <label>Password (ถ้ามี)</label>
        <input type="text" id="remotePass" placeholder="ไม่บังคับ">
      </div>
      <button class="btn btn-primary" style="margin-top:12px;" id="btnPullRemote" onclick="pullFromRemote()">⬇ ดึงรูปจาก PC / Mac เข้ามาสแกน</button>
    </div>
   </div>
  </section>

  <!-- VIEW 3: TRASH -->
  <section class="view" id="view-trash">
    <div class="card" style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
      <div>
        <div style="font-weight:700;font-size:0.95rem;">🗑 ถังขยะ 30 วัน</div>
        <div style="font-size:0.76rem;color:var(--muted);margin-top:2px;" id="trashSummaryTxt">ว่างเปล่า</div>
      </div>
      <button class="btn btn-danger" style="padding:9px 13px;font-size:0.78rem;" id="btnEmptyTrash" onclick="emptyTrash()">ล้างถังขยะ</button>
    </div>
    <div id="trashList"></div>
  </section>

  <!-- VIEW 4: HISTORY -->
  <section class="view" id="view-history">
    <div class="card">
      <div style="display:flex;gap:8px;align-items:center;">
        <input type="search" id="histSearch" placeholder="🔍 ค้นหาชื่อโฟลเดอร์หรือไฟล์..." oninput="loadHistory()" style="flex:1;">
        <button class="btn btn-danger" style="padding:10px 12px;font-size:0.76rem;white-space:nowrap;" onclick="clearAllHistory()">🗑 ล้างทั้งหมด</button>
      </div>
    </div>
    <div id="historyList" class="history-grid"></div>
  </section>
</main>

<!-- Sticky Gallery Action Sheet -->
<div class="sticky-action" id="galActionBar">
  <div class="sticky-top">
    <span id="selSummary">เลือกไว้ 0 รูป</span>
    <span id="selBytes">0 B</span>
  </div>
  <div class="btn-row" style="margin-top:0;">
    <button id="btnGalTrash" class="btn btn-amber" style="padding:10px;font-size:0.82rem;" onclick="doGalAction('trash')">🗑 ลงถังขยะ 30 วัน</button>
    <button id="btnGalDelete" class="btn btn-danger" style="padding:10px;font-size:0.82rem;" onclick="doGalAction('delete')">❌ ลบถาวร</button>
  </div>
  <button id="btnIosDelete" class="btn btn-primary" style="display:none;width:100%;margin-top:8px;padding:10px;font-size:0.82rem;background:linear-gradient(135deg,#0ea5e9,#6366f1);" onclick="openIosDeleteModal()">🍎 ลบออกจากไลบรารี iPhone (Shortcuts)</button>
</div>

<!-- Bottom Navigation (Mobile) / Left Sidebar (Desktop) -->
<nav class="bottom-nav">
  <div class="sidebar-brand">
    <div class="brand-icon">📸</div>
    <div class="brand-text">
      <div class="brand-title">PhotoOrganizerAI</div>
      <div class="brand-sub">Windows Edition • v1.7.1</div>
    </div>
  </div>
  <button class="nav-btn active" data-view="scan" onclick="switchView('scan')"><span class="ico">✨</span><span data-i18n="nav_scan">คัดแยก</span></button>
  <button class="nav-btn" data-view="gallery" onclick="switchView('gallery')"><span class="ico">🖼</span><span data-i18n="nav_gallery">แกลเลอรี</span></button>
  <button class="nav-btn" data-view="connect" onclick="switchView('connect')"><span class="ico">🔗</span><span data-i18n="nav_connect">เชื่อมต่อ</span></button>
  <button class="nav-btn" data-view="trash" onclick="switchView('trash')">
    <span class="ico">🗑</span><span data-i18n="nav_trash">ถังขยะ</span>
    <span class="nav-badge" id="trashNavBadge">0</span>
  </button>
  <button class="nav-btn" data-view="history" onclick="switchView('history')"><span class="ico">🕘</span><span data-i18n="nav_history">ประวัติ</span></button>
  <div class="sidebar-footer">
    <div>⌨️ คีย์ลัดดูรูป: <b>← / →</b> เลื่อน • <b>Space</b> เลือก • <b>Esc</b> ปิด</div>
  </div>
</nav>

<!-- Multilingual Multi-Platform Install Wizard Modal -->
<div class="modal" id="installModal">
  <div class="modal-head">
    <div style="font-weight:700;font-size:0.95rem;" id="instModalTitle">📲 ติดตั้ง PhotoOrganizerAI บนอุปกรณ์ต่างๆ</div>
    <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeInstallModal()">✕</button>
  </div>
  <div class="modal-body" style="display:block;padding:14px;max-width:640px;margin:0 auto;width:100%;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px;">
      <span style="font-size:0.8rem;color:var(--muted);" id="instLangLbl">🌐 เลือกภาษา / Language</span>
      <select id="instLangSelect" onchange="setLanguage(this.value)" style="background:#111827;color:#f8fafc;border:1px solid var(--border);border-radius:10px;padding:7px 10px;font-size:0.82rem;font-weight:600;">
        <option value="th">🇹🇭 ภาษาไทย (Thai)</option>
        <option value="en">🇺🇸 English</option>
        <option value="zh">🇨🇳 简体中文 (Chinese)</option>
        <option value="ja">🇯🇵 日本語 (Japanese)</option>
        <option value="ko">🇰🇷 한국어 (Korean)</option>
        <option value="es">🇪🇸 Español (Spanish)</option>
        <option value="fr">🇫🇷 Français (French)</option>
        <option value="de">🇩🇪 Deutsch (German)</option>
      </select>
    </div>

    <div class="chips" id="instPlatformTabs" style="margin-bottom:12px;">
      <button class="chip active" data-plat="update" onclick="selectInstallPlatform('update')">🔄 อัปเดตแอป (Auto/Manual)</button>
      <button class="chip" data-plat="android" onclick="selectInstallPlatform('android')">🤖 Android (.apk)</button>
      <button class="chip" data-plat="ios" onclick="selectInstallPlatform('ios')">🍎 iPhone / iPad</button>
      <button class="chip" data-plat="mac" onclick="selectInstallPlatform('mac')">💻 macOS</button>
      <button class="chip" data-plat="win" onclick="selectInstallPlatform('win')">🖥 Windows</button>
    </div>

    <div class="card" id="instPlatformCard" style="margin-bottom:10px;"></div>
  </div>
  <div class="modal-foot">
    <span style="font-size:0.75rem;color:var(--muted);" id="instFooterVer">v1.7.1 • Universal Multi-Platform</span>
    <button class="btn btn-primary" style="width:auto;padding:9px 18px;" onclick="closeInstallModal()" id="instCloseBtn">ปิด</button>
  </div>
</div>

<!-- Startup Update Available Alert Modal -->
<div class="modal" id="updateAlertModal">
  <div class="browser-shell" style="height:auto;max-height:82vh;max-width:520px;">
    <div class="modal-head">
      <div style="font-weight:800;font-size:1rem;">🎉 พบเวอร์ชันใหม่ของ PhotoOrganizerAI!</div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeUpdateAlertModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:18px;">
      <div style="display:flex;align-items:center;justify-content:center;gap:12px;margin-bottom:14px;background:rgba(34,197,94,0.12);border:1px solid rgba(34,197,94,0.38);border-radius:14px;padding:12px;">
        <span style="font-size:0.86rem;color:var(--muted);">ปัจจุบัน <strong id="updAlertCurVer" style="color:var(--text);">v1.7.0</strong></span>
        <span style="font-size:1.1rem;color:#22c55e;">→</span>
        <span style="font-size:0.95rem;color:#22c55e;font-weight:800;" id="updAlertNewVer">v1.7.1</span>
      </div>
      <div style="font-size:0.82rem;color:var(--text-soft);line-height:1.55;background:var(--input-bg);border:1px solid var(--border);border-radius:12px;padding:12px;white-space:pre-line;max-height:200px;overflow:auto;" id="updAlertNotes"></div>
      <div style="font-size:0.76rem;color:var(--muted);margin-top:10px;line-height:1.45;">
        แนะนำให้อัปเดตเพื่อรับการแก้ไขบั๊กและฟีเจอร์ล่าสุดครับ
      </div>
    </div>
    <div class="modal-foot" style="justify-content:space-between;">
      <button class="btn btn-soft" onclick="closeUpdateAlertModal()">ไว้ทีหลัง</button>
      <div style="display:flex;gap:8px;">
        <button class="btn btn-soft" onclick="closeUpdateAlertModal();openInstallModal();">⚙ ตั้งค่า</button>
        <button class="btn btn-green" onclick="closeUpdateAlertModal();triggerApkUpdate();">⬇ อัปเดตเลย</button>
      </div>
    </div>
  </div>
</div>

<!-- Remote PIN Unlock Modal (shown only to remote PC/Mac/iPhone/iPad browsers) -->
<div class="modal" id="pinModal">
  <div class="modal-head">
    <div style="font-weight:700;font-size:0.95rem;">🔐 ใส่รหัส PIN เชื่อมต่อ</div>
  </div>
  <div class="modal-body" style="display:block;padding:24px 18px;max-width:420px;margin:0 auto;width:100%;">
    <div style="font-size:0.86rem;color:#cbd5e1;margin-bottom:14px;line-height:1.5;">
      ใส่รหัส PIN 6 หลักที่แสดงในแท็บ <strong>"🔗 เชื่อมต่อ"</strong> บนหน้าจอมือถือ เพื่ออัปโหลดรูปหรือควบคุม PhotoOrganizerAI จากอุปกรณ์นี้
    </div>
    <input type="text" id="remotePinInput" inputmode="numeric" maxlength="6" placeholder="000000" style="text-align:center;font-size:1.4rem;letter-spacing:0.3em;">
    <button class="btn btn-primary" style="margin-top:14px;" onclick="submitRemotePin()">ปลดล็อกเชื่อมต่อ</button>
    <div id="pinErrTxt" style="color:#f87171;font-size:0.8rem;margin-top:10px;text-align:center;"></div>
  </div>
</div>

<!-- Lightbox Zoom Modal -->
<div class="modal" id="zoomModal">
  <div class="modal-head">
    <div style="min-width:0;padding-right:10px;">
      <div style="font-weight:700;font-size:0.9rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" id="zoomTitle"></div>
      <div style="font-size:0.74rem;color:var(--muted);" id="zoomSub"></div>
    </div>
    <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeZoom()">✕ ปิด</button>
  </div>
  <div class="modal-body"><img id="zoomImg" alt=""></div>
  <div class="modal-foot">
    <button class="btn btn-soft" style="padding:10px 12px;" onclick="stepZoom(-1)">◀</button>
    <button class="btn btn-amber" style="padding:10px 12px;font-size:0.82rem;" id="zoomToggleBtn" onclick="toggleZoomCheck()">ติ๊กเลือก</button>
    <button class="btn btn-soft" style="padding:10px 12px;font-size:0.82rem;" onclick="downloadZoomPhoto()">⬇ บันทึก</button>
    <button class="btn btn-soft" style="padding:10px 12px;" onclick="stepZoom(1)">▶</button>
  </div>
</div>

<!-- Visual Folder Browser Modal (shows drives, subfolders & live photo thumbnails) -->
<div class="modal" id="browserModal">
  <div class="browser-shell">
    <div class="modal-head">
      <div style="min-width:0;padding-right:10px;">
        <div style="font-weight:700;font-size:0.96rem;">📂 เลือกโฟลเดอร์รูปภาพ</div>
        <div style="font-size:0.76rem;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px;" id="browserPath"></div>
      </div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeBrowser()">✕</button>
    </div>
    <div class="browser-bar">
      <button class="btn btn-soft" style="padding:7px 12px;font-size:0.78rem;" onclick="openBrowser('__ROOT__', browserTargetField)">💻 This PC (ทุกไดรฟ์)</button>
      <button class="btn btn-soft" style="padding:7px 12px;font-size:0.78rem;" onclick="browseUp()">⬆ ขึ้นไป 1 ชั้น</button>
      <button class="btn btn-soft" id="btnNativeWinPick" style="padding:7px 12px;font-size:0.78rem;margin-left:auto;" onclick="pickFolderNativeDirect()">🖥 หน้าต่าง Windows</button>
    </div>
    <div class="modal-body" style="display:block;padding:14px 16px;" id="browserList"></div>
    <div class="modal-foot" style="justify-content:space-between;">
      <button class="btn btn-soft" onclick="closeBrowser()">ยกเลิก</button>
      <button class="btn btn-primary" id="btnPickBrowserOk" style="width:auto;padding:10px 22px;" onclick="pickBrowserFolder()">✓ ใช้โฟลเดอร์นี้</button>
    </div>
  </div>
</div>

<!-- iPhone Remote Delete via Apple Shortcuts Modal -->
<div class="modal" id="iosDeleteModal">
  <div class="modal-head">
    <div style="min-width:0;padding-right:10px;">
      <div style="font-weight:700;font-size:0.95rem;">🍎 ลบรูปออกจากไลบรารี iPhone / iPad</div>
      <div style="font-size:0.72rem;color:var(--muted);">รองรับทั้งคนที่มีและยังไม่มีแอปคำสั่งลัด (Shortcuts) • ใช้พื้นที่ 0 MB</div>
    </div>
    <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeIosDeleteModal()">✕ ปิด</button>
  </div>
  <div class="modal-body" style="display:block;padding:14px;overflow-y:auto;">
    <div id="iosUuidWarnBox" style="display:none;background:rgba(245,158,11,0.16);border:1px solid rgba(251,191,36,0.55);border-radius:12px;padding:11px;font-size:0.79rem;color:#fef08a;line-height:1.55;margin-bottom:12px;">
      ⚠️ <b>ตรวจพบชื่อไฟล์แบบสุ่ม (UUID) จาก Safari บน iPad/iPhone:</b> Safari เปลี่ยนชื่อจริง <code>IMG_XXXX</code> เป็นรหัสสุ่มและลบวันที่ถ่าย ทำให้แอป Photos จับคู่ชื่อลบอัตโนมัติไม่ได้<br>
      💡 <b>วิธีแก้ให้ลบได้ 100%:</b> ส่งรูปจากแอป Photos ผ่านคำสั่งลัด <b>PhotoAI Send</b> ในแท็บ "เชื่อมต่อ" (จะส่งชื่อจริง <code>IMG_XXXX</code> มาให้ครบ)
      <button class="btn btn-amber" style="width:100%;margin-top:8px;padding:8px;font-size:0.78rem;" onclick="closeIosDeleteModal();switchView('connect');">📤 ไปส่งรูปใหม่ด้วย "PhotoAI Send"</button>
    </div>

    <div style="background:rgba(14,165,233,0.12);border:1px solid rgba(56,189,248,0.35);border-radius:12px;padding:11px;font-size:0.8rem;color:#bae6fd;line-height:1.5;margin-bottom:12px;">
      <b>ทำไมต้องใช้คำสั่งลัด?</b> Apple ห้ามเว็บ Safari ลบรูปใน Photos Library โดยตรง การใช้ <b>คำสั่งลัด (Shortcuts)</b> จะสั่งให้ iPhone/iPad ค้นหาและลบต้นฉบับได้จริง เหมาะมากเมื่อ <b>เมมโมรีเต็ม</b> ครับ
    </div>

    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
      <span id="iosDelCountTxt" style="font-size:0.84rem;font-weight:700;color:#f8fafc;">กำลังโหลดรายชื่อ...</span>
      <span id="iosDelBatchWrap" style="display:none;gap:6px;align-items:center;">
        <button class="btn btn-soft" style="padding:4px 9px;font-size:0.74rem;" onclick="stepIosBatch(-1)">◀</button>
        <span id="iosDelBatchTxt" style="font-size:0.75rem;color:#93c5fd;font-weight:700;">ชุด 1/1</span>
        <button class="btn btn-soft" style="padding:4px 9px;font-size:0.74rem;" onclick="stepIosBatch(1)">▶</button>
      </span>
    </div>

    <textarea id="iosDelNamesBox" readonly rows="4" style="width:100%;background:#0b1220;color:#cbd5e1;border:1px solid var(--border);border-radius:10px;padding:9px;font-family:monospace;font-size:0.76rem;resize:vertical;"></textarea>

    <div class="toggle-row" style="margin-top:10px;background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:10px 12px;">
      <div class="toggle-text">
        <div class="t">🗑 ลบสำเนาบนเครื่อง Android พร้อมกันด้วย</div>
        <div class="d" id="delBothSidesHint">ปิด = ลบเฉพาะใน iPhone/iPad (เก็บสำเนาบน Android ไว้ก่อน)</div>
      </div>
      <label class="switch"><input type="checkbox" id="chkDelBothSides" onchange="onToggleDelBothSides()"><span class="slider"></span></label>
    </div>

    <button class="btn btn-primary" style="margin-top:10px;background:linear-gradient(135deg,#0ea5e9,#6366f1);" onclick="runIosDeleteShortcut(false)">🚀 สั่งลบใน iPhone / iPad ผ่านคำสั่งลัด "PhotoAI Delete"</button>
    <div class="btn-row" style="margin-top:8px;">
      <button class="btn btn-amber" style="padding:10px;font-size:0.78rem;" onclick="runIosDeleteShortcut(true)">🧪 ทดสอบลบ 1 รูปแรก</button>
      <button class="btn btn-soft" style="padding:10px;font-size:0.78rem;" onclick="copyIosDeleteList()">📋 คัดลอกรายชื่อ</button>
    </div>
    <button class="btn btn-danger" style="width:100%;margin-top:8px;padding:9px;font-size:0.78rem;" onclick="deleteAndroidCopiesToo()">🗑 ลบเฉพาะสำเนาบน Android ตอนนี้</button>

    <!-- User-Friendly First-Time & Returning User Setup Card -->
    <div style="margin-top:14px;background:var(--surface);border:1px solid rgba(56,189,248,0.35);border-radius:14px;padding:12px;">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
        <div style="font-weight:700;font-size:0.84rem;color:#f8fafc;">🧩 เตรียมพร้อมบน iPhone / iPad (ทำครั้งแรกครั้งเดียว)</div>
        <button class="btn btn-soft" id="btnIosSetupDone" style="padding:4px 9px;font-size:0.7rem;" onclick="toggleIosSetupDone()">✓ ติดตั้งแล้ว</button>
      </div>
      <div id="iosQuickInstallBox">
        <div style="font-size:0.77rem;color:#cbd5e1;line-height:1.5;margin-bottom:8px;">
          • <b>ยังไม่มีแอปคำสั่งลัด (Shortcuts)?</b> (บางเครื่องอาจเคยลบออก) โหลดฟรีจาก App Store ก่อน:<br>
          • <b>มีแอปอยู่แล้ว?</b> ข้ามไปขั้นตอนติดตั้งคำสั่งลัดได้เลย (หากเคยติดตั้งไว้แล้ว iOS จะถามแทนที่ให้เองอย่างปลอดภัย)
        </div>
        <div class="btn-row" style="margin-top:0;">
          <a class="btn btn-green" id="btnInstallIcloudShortcut" style="text-decoration:none;padding:10px;font-size:0.78rem;" href="https://www.icloud.com/shortcuts/c5119f2f3482411c9b3508e022c21bbd" target="_blank" rel="noopener" onclick="return openSavedIcloudShortcut(event)">📥 ติดตั้ง PhotoAI Delete (1 คลิก)</a>
          <a class="btn btn-soft" style="text-decoration:none;padding:10px;font-size:0.76rem;" href="https://apps.apple.com/app/shortcuts/id915249334" target="_blank" rel="noopener">📱 โหลดแอป Shortcuts (ฟรี)</a>
        </div>
        <details style="margin-top:8px;">
          <summary style="cursor:pointer;font-size:0.73rem;color:var(--muted);">⚙ เปลี่ยนลิงก์ iCloud Shortcut เอง (ไม่บังคับ)</summary>
          <div style="display:flex;gap:6px;margin-top:6px;">
            <input type="url" id="icloudShortcutUrlInput" placeholder="https://www.icloud.com/shortcuts/..." style="flex:1;padding:7px 9px;font-size:0.74rem;">
            <button class="btn btn-soft" style="padding:7px 10px;font-size:0.73rem;white-space:nowrap;" onclick="saveIcloudShortcutUrl()">💾 บันทึก</button>
          </div>
        </details>
      </div>
    </div>

    <details id="iosShortcutGuide" style="margin-top:10px;background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:12px;">
      <summary style="cursor:pointer;font-weight:700;font-size:0.84rem;color:#f8fafc;">📖 คู่มือสร้างคำสั่งลัดเอง (กรณีไม่มีลิงก์ iCloud)</summary>
      <ol style="margin:10px 0 0;padding-left:18px;font-size:0.78rem;color:#cbd5e1;line-height:1.65;">
        <li>เปิดแอป <b>คำสั่งลัด (Shortcuts)</b> บน iPhone/iPad → สร้างคำสั่งชื่อ <code style="color:#93c5fd;">PhotoAI Delete</code> <span style="color:#fbbf24;">(สะกดตรงตัว)</span></li>
        <li><b>บล็อก 1 — แยกข้อความ (Split Text):</b> แยก <b>ข้อมูลนำเข้าคำสั่งลัด (Shortcut Input)</b> ด้วย <b>บรรทัดใหม่ (New Lines)</b></li>
        <li><b>บล็อก 2 — ทำซ้ำกับแต่ละรายการ (Repeat with Each)</b> ใน <b>ข้อความที่แยกแล้ว</b> → ด้านในใส่:
          <ul style="margin:4px 0;padding-left:16px;">
            <li><b>ค้นหารูปภาพ (Find Photos):</b> เพิ่มตัวกรอง <b>ชื่อ (Name)</b> → <b>เริ่มต้นด้วย (begins with)</b> → <b>รายการที่ทำซ้ำ (Repeat Item)</b></li>
            <li><b>เพิ่มลงในตัวแปร (Add to Variable):</b> เพิ่ม <b>รูปภาพ (Photos)</b> ลงตัวแปร <code style="color:#86efac;">ToDelete</code></li>
          </ul>
        </li>
        <li><b>บล็อก 3–4 (หลัง <i>สิ้นสุดการทำซ้ำ</i>):</b> <b>นับจำนวน (Count)</b> ของ <code style="color:#86efac;">ToDelete</code> → <b>แสดงการแจ้งเตือน (Show Alert)</b> → <b>ลบรูปภาพ (Delete Photos)</b> เลือก <code style="color:#86efac;">ToDelete</code> <span style="color:#fca5a5;">(ห้ามใช้ Repeat Results)</span></li>
        <li><b>เช็กสิทธิ์ 2 จุด:</b> <i>การตั้งค่า → แอป → คำสั่งลัด → ขั้นสูง → อนุญาตการลบข้อมูลจำนวนมาก</i> และ <i>ความเป็นส่วนตัว → รูปภาพ → คำสั่งลัด = เข้าถึงทั้งหมด</i></li>
        <li><b>แชร์เป็นปุ่ม 1 คลิกให้เครื่องอื่น:</b> ทำเสร็จแล้วกด <b>แชร์ → คัดลอกลิงก์ iCloud</b> นำมาวางในช่องด้านบน เครื่อง iPhone/iPad อื่นจะติดตั้งได้ใน 1 คลิกทันที!</li>
      </ol>
      <div style="margin-top:8px;font-size:0.76rem;color:#93c5fd;">
        💡 หลังลบสำเร็จ เข้าแอป <b>รูปภาพ → เพิ่งลบล่าสุด (Recently Deleted) → ลบทั้งหมด</b> เพื่อคืนพื้นที่ทันที
      </div>
    </details>
  </div>
</div>

<script>
const CATEGORIES = __CATEGORIES_JSON__;
let currentView = 'scan';
let currentMode = 'inplace';
let activeCat = CATEGORIES[0].key;
let activeBlurFilter = 'all';
let galPage = 1;
let galTotalPages = 1;
let galItems = [];
let galHasImported = false;
let iosDeleteStems = [];
let iosDeleteBatchIdx = 0;
const IOS_DELETE_BATCH_SIZE = 150;
const isIOSClient = /iPhone|iPad|iPod/i.test(navigator.userAgent || '') || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
let zoomIndex = 0;
let browserCurPath = '';
let browserTargetField = 'inputDir';
let isDesktopHost = false;
let lastRunState = 'idle';
let pollFailCount = 0;
let pollInFlight = false;
let bulkOpActive = false;
let lastBulkDoneId = -1;
let lastExtImportVer = -1;
let folderResumeInfo = null;
let latestSessionInfo = null;
let loadedSessionId = null;
let lastUploadedFolder = '';
let btServerOn = false;
let savedPin = (() => {
  const qp = new URLSearchParams(window.location.search).get('pin');
  if (qp && /^\d{6}$/.test(qp)) {
    localStorage.setItem('photoai_pin', qp);
    document.cookie = 'photoai_pin=' + encodeURIComponent(qp) + '; path=/; SameSite=Lax';
    return qp;
  }
  const stored = localStorage.getItem('photoai_pin') || '';
  if (stored) {
    document.cookie = 'photoai_pin=' + encodeURIComponent(stored) + '; path=/; SameSite=Lax';
  }
  return stored;
})();

function withPin(url) {
  if (!savedPin) return url;
  return url + (url.includes('?') ? '&' : '?') + 'pin=' + encodeURIComponent(savedPin);
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { el.style.display = 'none'; }, 3000);
}

async function api(url, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (savedPin) headers['X-App-Pin'] = savedPin;
  const res = await fetch(url, Object.assign({}, opts, {headers}));
  if (res.status === 401) {
    document.getElementById('pinModal').classList.add('open');
    throw new Error('PIN_REQUIRED');
  }
  return await res.json();
}

async function submitRemotePin() {
  const pin = document.getElementById('remotePinInput').value.trim();
  savedPin = pin;
  try {
    const r = await api('/api/status');
    if (r && r.run_state) {
      localStorage.setItem('photoai_pin', pin);
      document.cookie = 'photoai_pin=' + encodeURIComponent(pin) + '; path=/; SameSite=Lax';
      document.getElementById('pinModal').classList.remove('open');
      document.getElementById('pinErrTxt').textContent = '';
      init();
    }
  } catch (e) {
    document.getElementById('pinErrTxt').textContent = 'รหัส PIN ไม่ถูกต้อง กรุณาลองใหม่';
  }
}

function switchView(name) {
  currentView = name;
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + name));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  document.getElementById('galActionBar').classList.toggle('show', name === 'gallery' && galItems.some(i => i.checked));
  if (name === 'gallery') loadGallery();
  if (name === 'connect') { loadExternalDrives(); loadConnectInfo(); loadWifiPeers(); loadBluetoothStatus(); }
  if (name === 'trash') loadTrash();
  if (name === 'history') loadHistory();
}

function jumpGallery(catKey) {
  activeCat = catKey;
  activeBlurFilter = 'all';
  galPage = 1;
  switchView('gallery');
}

function setMode(m) {
  currentMode = m;
  const bIn = document.getElementById('modeInplace');
  if (bIn) bIn.classList.toggle('active', m === 'inplace');
  document.getElementById('modeCopy').classList.toggle('active', m === 'copy');
  document.getElementById('modeMove').classList.toggle('active', m === 'move');
  const h = document.getElementById('modeHintTxt');
  if (h) {
    if (m === 'inplace') {
      h.textContent = '✨ แนะนำ "ไม่สร้างสำเนา" (ประหยัดพื้นที่ 100%) — ลบรูปเสียออกแล้ว รูปดีทั้งหมดจะอยู่โฟลเดอร์ต้นทางเดิมทันที';
      h.style.color = '#86efac';
    } else if (m === 'copy') {
      h.textContent = 'โหมด Copy จะสร้างไฟล์สำเนาเพิ่มในโฟลเดอร์ Output (หลังคัดเสร็จ กดปุ่ม "🧹 เก็บงาน" ในแกลเลอรีเพื่อล้างสำเนาได้)';
      h.style.color = '#fde68a';
    } else {
      h.textContent = 'โหมด Move จะย้ายไฟล์แยกโฟลเดอร์ (หลังคัดเสร็จ กดปุ่ม "🧹 เก็บงาน" เพื่อย้ายรูปที่เหลือกลับโฟลเดอร์ต้นทางได้)';
      h.style.color = '#93c5fd';
    }
  }
}

async function finalizeOutputToSource() {
  if (bulkOpActive) {
    toast('กำลังทำงานชุดก่อนหน้าอยู่ กรุณารอสักครู่...');
    return;
  }
  if (!confirm('ยืนยันเก็บงาน?\n• รูปที่เหลือจากโหมด Move จะถูกย้ายกลับไปที่โฟลเดอร์ต้นทาง\n• ไฟล์สำเนาซ้ำซ้อนในโฟลเดอร์ Output จะถูกลบทิ้งเพื่อคืนพื้นที่เครื่อง')) return;
  const r = await api('/api/organize/finalize', {method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}'});
  toast(r.message || 'เก็บงานเสร็จแล้ว');
  if (r && r.async) {
    bulkOpActive = true;
    pollStatus();
  } else {
    loadGallery();
    pollStatus();
  }
}

function detectClientDeviceName() {
  const ua = navigator.userAgent || '';
  if (/iPad/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)) return 'iPad';
  if (/iPhone/i.test(ua)) return 'iPhone';
  if (/iPod/i.test(ua)) return 'iPod';
  if (/Macintosh|Mac OS X/i.test(ua)) return 'Mac';
  if (/Windows/i.test(ua)) return 'Windows_PC';
  if (/Android/i.test(ua)) return 'Android_Phone';
  return 'External_Device';
}

async function openRemoteImportQuick() {
  switchView('connect');
  const chk = document.getElementById('chkLanShare');
  if (chk && !chk.checked) {
    chk.checked = true;
    await toggleLanShare(true);
  }
  const el = document.getElementById('lanInfoBox');
  if (el) el.scrollIntoView({behavior: 'smooth', block: 'center'});
}

async function init() {
  const devEl = document.getElementById('uploadDeviceName');
  if (devEl) devEl.value = detectClientDeviceName();
  const data = await api('/api/quick-folders');
  if (typeof data.is_desktop === 'boolean') isDesktopHost = data.is_desktop;
  document.getElementById('outputDir').value = data.default_output_dir;
  const wrap = document.getElementById('quickFolders');
  wrap.innerHTML = '';
  data.folders.forEach((f, idx) => {
    const btn = document.createElement('button');
    btn.className = 'chip' + (idx === 0 ? ' active' : '');
    btn.innerHTML = `<span>${f.label}</span><span class="cnt">${f.photo_count}</span>`;
    btn.onclick = () => {
      clearActiveFolderChips();
      btn.classList.add('active');
      document.getElementById('inputDir').value = f.path;
      checkFolderResume();
    };
    wrap.appendChild(btn);
    if (idx === 0) document.getElementById('inputDir').value = f.path;
  });
  document.getElementById('inputDir').addEventListener('change', () => {
    clearActiveFolderChips();
    checkFolderResume();
  });
  initTheme();
  initLanguage();
  renderCatChips({});
  loadExternalDrives();
  await checkFolderResume();
  pollStatus();
  setInterval(pollStatus, 1200);
  setTimeout(autoCheckUpdatesOnLaunch, 2200);
}

function clearActiveFolderChips() {
  document.querySelectorAll('#quickFolders .chip, #externalChips .chip').forEach(c => c.classList.remove('active'));
}

function initTheme() {
  const saved = localStorage.getItem('photoai_theme') || 'dark';
  applyTheme(saved);
}

function applyTheme(theme) {
  const isLight = theme === 'light';
  document.body.classList.toggle('theme-light', isLight);
  localStorage.setItem('photoai_theme', isLight ? 'light' : 'dark');
  const btn = document.getElementById('btnThemeToggle');
  if (btn) btn.textContent = isLight ? '🌙 มืด' : '☀️ สว่าง';
}

function toggleTheme() {
  const isLight = document.body.classList.contains('theme-light');
  applyTheme(isLight ? 'dark' : 'light');
}

function onBlurRangeChange(val) {
  const num = Number(val);
  document.getElementById('blurVal').textContent = num;
  document.querySelectorAll('.preset-pill').forEach(p => {
    p.classList.toggle('active', Number(p.dataset.blur) === num);
  });
}

function setBlurPreset(val) {
  const el = document.getElementById('blurRange');
  if (el) el.value = val;
  onBlurRangeChange(val);
}

async function pickFolderSmart(target, opts) {
  const fieldId = target === 'output' ? 'outputDir' : 'inputDir';
  browserTargetField = fieldId;
  const cur = (document.getElementById(fieldId).value || '').trim();
  const startAtRoot = !!(opts && opts.startAtRoot);
  // Open our Visual Folder Browser (shows drives, subfolders AND live photo thumbnails — never a white blank picker!)
  openBrowser(startAtRoot ? '__ROOT__' : (cur || (isDesktopHost ? '__ROOT__' : '/storage/emulated/0')), fieldId);
}

async function pickFolderNativeDirect() {
  const fieldId = browserTargetField || 'inputDir';
  const isLocal = ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname);
  if (!(isLocal && isDesktopHost)) {
    toast('หน้าต่าง Windows ใช้ได้บนเครื่องคอมพิวเตอร์โดยตรงเท่านั้น');
    return;
  }
  const cur = (browserCurPath && browserCurPath !== '__ROOT__')
    ? browserCurPath
    : (document.getElementById(fieldId).value || '').trim();
  try {
    const r = await api('/api/native/pick-folder', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        initial_dir: cur,
        use_parent: true,
        must_exist: fieldId !== 'outputDir',
        title: fieldId === 'outputDir'
          ? 'เลือกโฟลเดอร์ปลายทาง (Output) — PhotoOrganizerAI'
          : 'เลือกโฟลเดอร์รูปภาพ (Windows จะซ่อนไฟล์รูป ให้กด Select Folder ได้เลย)',
      }),
    });
    if (r && r.supported && !r.cancelled && r.path) {
      document.getElementById(fieldId).value = r.path;
      closeBrowser();
      if (fieldId === 'inputDir') {
        clearActiveFolderChips();
        await checkFolderResume();
      }
      toast('เลือกโฟลเดอร์: ' + r.path);
    }
  } catch (e) {
    toast('ไม่สามารถเปิดหน้าต่าง Windows ได้');
  }
}

async function openFolderInExplorer(target) {
  const fieldId = target === 'output' ? 'outputDir' : 'inputDir';
  const cur = (document.getElementById(fieldId).value || '').trim();
  if (!cur) { toast('กรุณาเลือกโฟลเดอร์ก่อน'); return; }
  try {
    const r = await api('/api/native/open-folder', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({path: cur}),
    });
    toast(r.message || 'เปิดโฟลเดอร์แล้ว');
  } catch (e) {
    toast('ไม่สามารถเปิดโฟลเดอร์ได้');
  }
}

async function quitDesktopApp() {
  if (!confirm('ต้องการปิดโปรแกรม PhotoOrganizerAI หรือไม่?')) return;
  try {
    await api('/api/app/shutdown', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
  } catch (e) {}
  toast('กำลังปิดโปรแกรม...');
  setTimeout(() => { window.close(); }, 350);
}

// ------------------------------------------------------------------
// Multilingual i18n (8 Languages) & Multi-Platform Install Wizard UI
// ------------------------------------------------------------------
const I18N = {
  th: {
    install_btn: '📲 ติดตั้ง',
    install_title: '📲 ติดตั้ง PhotoOrganizerAI บนอุปกรณ์ต่างๆ',
    lang_label: '🌐 เลือกภาษา / Language',
    close: 'ปิด',
    nav_scan: 'คัดแยก', nav_gallery: 'แกลเลอรี', nav_connect: 'เชื่อมต่อ', nav_trash: 'ถังขยะ', nav_history: 'ประวัติ',
    btn_start: '▶ เริ่มสแกน', btn_pause: '⏸ หยุดชั่วคราว', btn_resume: '▶ ทำต่อ', btn_stop: '⏹ หยุด', btn_rescan: '🔄 สแกนใหม่', btn_clear: '🗑 ล้างแคช',
    dl_apk: '⬇ ดาวน์โหลด PhotoOrganizerAI.apk (Android 6.0–15+)',
    copy_cmd: 'คัดลอกคำสั่ง',
    android_title: '🤖 ติดตั้งบน Android (รองรับ Android 6.0 – 15+ ทุกรุ่น)',
    android_steps: [
      'กดปุ่ม <strong>ดาวน์โหลด APK</strong> ด้านล่างเพื่อรับไฟล์ติดตั้งตรงจากเครื่องนี้ผ่าน Wi-Fi',
      'แตะเปิดไฟล์ <code>PhotoOrganizerAI.apk</code> แล้วกด <strong>ติดตั้ง (Install)</strong> (อนุญาตติดตั้งจากแหล่งนี้หากระบบถาม)',
      'เปิดแอปครั้งแรกแล้วเปิดสิทธิ์ <strong>เข้าถึงไฟล์ทั้งหมด (All Files Access)</strong> เพื่อสแกนรูปและ USB/SSD ได้ทันที'
    ],
    ios_title: '🍎 ติดตั้งบน iPhone / iPad (iOS & iPadOS)',
    ios_steps: [
      '<strong>แบบที่ 1 — ติดตั้งเป็นแอปเต็มจอทันที (iOS PWA):</strong> เปิดลิงก์นี้ใน <strong>Safari</strong> → กดปุ่ม <strong>แชร์ (Share ⬆️)</strong> → เลือก <strong>เพิ่มไปยังหน้าจอโฮม (Add to Home Screen)</strong>',
      '<strong>แบบที่ 2 — แอป iOS Native (Xcode):</strong> เปิดโฟลเดอร์ <code>ios-app/PhotoOrganizerAI.xcodeproj</code> บนเครื่อง Mac → เลือก Apple ID → กด <strong>▶ Run</strong> ลง iPhone/iPad เพื่อสแกน Apple Photos & USB-C SSD แบบออฟไลน์'
    ],
    mac_title: '💻 ติดตั้งบน macOS (MacBook / iMac)',
    mac_steps: [
      'รันคำสั่งด้านล่างใน Terminal หรือโคลนจาก GitHub แล้วดับเบิลคลิก <code>Start_PhotoOrganizerAI_Mac.command</code>',
      'ต้องการไอคอนแอป <code>PhotoOrganizerAI.app</code> ใน Applications ให้รัน <code>bash mac-app/build_mac_app.sh</code>'
    ],
    win_title: '🖥 ติดตั้งบน Windows PC',
    win_steps: [
      'โคลนโปรเจกต์จาก GitHub แล้วดับเบิลคลิก <code>Start_PhotoOrganizerAI_Windows.bat</code> (โหมด Web/Mobile) หรือรัน <code>python main.py</code> (โหมด Desktop)'
    ]
  },
  en: {
    install_btn: '📲 Install',
    install_title: '📲 Install PhotoOrganizerAI on Any Device',
    lang_label: '🌐 Language',
    close: 'Close',
    nav_scan: 'Scan', nav_gallery: 'Gallery', nav_connect: 'Connect', nav_trash: 'Trash', nav_history: 'History',
    btn_start: '▶ Start', btn_pause: '⏸ Pause', btn_resume: '▶ Resume', btn_stop: '⏹ Stop', btn_rescan: '🔄 Rescan', btn_clear: '🗑 Clear Cache',
    dl_apk: '⬇ Download PhotoOrganizerAI.apk (Android 6.0–15+)',
    copy_cmd: 'Copy Command',
    android_title: '🤖 Install on Android (Android 6.0 – 15+ Universal)',
    android_steps: [
      'Tap <strong>Download APK</strong> below to beam the signed installer directly over Wi-Fi.',
      'Open <code>PhotoOrganizerAI.apk</code> and tap <strong>Install</strong> (allow unknown apps if prompted).',
      'Launch the app and grant <strong>All Files Access</strong> to scan local photos and USB/SSD drives.'
    ],
    ios_title: '🍎 Install on iPhone / iPad (iOS & iPadOS)',
    ios_steps: [
      '<strong>Option 1 — Instant Full-Screen App (iOS PWA):</strong> Open this page in <strong>Safari</strong> → tap <strong>Share ⬆️</strong> → tap <strong>Add to Home Screen</strong>.',
      '<strong>Option 2 — Native Offline iOS App (Xcode):</strong> Open <code>ios-app/PhotoOrganizerAI.xcodeproj</code> on a Mac, pick your Apple ID team, and click <strong>▶ Run</strong> onto iPhone/iPad.'
    ],
    mac_title: '💻 Install on macOS (MacBook / iMac)',
    mac_steps: [
      'Run the command below in Terminal, or double-click <code>Start_PhotoOrganizerAI_Mac.command</code>.',
      'To build a native <code>PhotoOrganizerAI.app</code> bundle for Applications, run <code>bash mac-app/build_mac_app.sh</code>.'
    ],
    win_title: '🖥 Install on Windows PC',
    win_steps: [
      'Clone the repository and double-click <code>Start_PhotoOrganizerAI_Windows.bat</code> (Web Server mode) or run <code>python main.py</code> (Desktop GUI).'
    ]
  },
  zh: {
    install_btn: '📲 安装',
    install_title: '📲 在各设备上安装 PhotoOrganizerAI',
    lang_label: '🌐 选择语言',
    close: '关闭',
    nav_scan: '扫描', nav_gallery: '相册', nav_connect: '连接', nav_trash: '回收站', nav_history: '历史',
    btn_start: '▶ 开始扫描', btn_pause: '⏸ 暂停', btn_resume: '▶ 继续', btn_stop: '⏹ 停止', btn_rescan: '🔄 重新扫描', btn_clear: '🗑 清除缓存',
    dl_apk: '⬇ 下载 PhotoOrganizerAI.apk (Android 6.0–15+)',
    copy_cmd: '复制命令',
    android_title: '🤖 安装到 Android 手机/平板 (支持 Android 6.0–15+)',
    android_steps: [
      '点击下方 <strong>下载 APK</strong> 通过 Wi-Fi 直接获取安装包。',
      '打开 <code>PhotoOrganizerAI.apk</code> 并点击 <strong>安装</strong>。',
      '首次打开后授予 <strong>所有文件访问权限</strong> 即可扫描本地照片及外接 USB/SSD 硬盘。'
    ],
    ios_title: '🍎 安装到 iPhone / iPad (iOS)',
    ios_steps: [
      '<strong>方式 1 — 主屏幕应用 (iOS PWA):</strong> 在 <strong>Safari</strong> 打开本页 → 点击 <strong>分享 ⬆️</strong> → 选择 <strong>添加到主屏幕</strong>。',
      '<strong>方式 2 — 原生离线应用 (Xcode):</strong> 在 Mac 上打开 <code>ios-app/PhotoOrganizerAI.xcodeproj</code> 并运行到 iPhone/iPad。'
    ],
    mac_title: '💻 安装到 macOS (MacBook / iMac)',
    mac_steps: [
      '在终端运行下方命令，或双击 <code>Start_PhotoOrganizerAI_Mac.command</code> 即可启动。',
      '运行 <code>bash mac-app/build_mac_app.sh</code> 可生成 <code>PhotoOrganizerAI.app</code> 应用程序。'
    ],
    win_title: '🖥 安装到 Windows 电脑',
    win_steps: [
      '克隆仓库后双击 <code>Start_PhotoOrganizerAI_Windows.bat</code> 或运行 <code>python main.py</code>。'
    ]
  },
  ja: {
    install_btn: '📲 インストール',
    install_title: '📲 各デバイスへのインストール方法',
    lang_label: '🌐 言語 / Language',
    close: '閉じる',
    nav_scan: 'スキャン', nav_gallery: 'ギャラリー', nav_connect: '接続', nav_trash: 'ゴミ箱', nav_history: '履歴',
    btn_start: '▶ 開始', btn_pause: '⏸ 一時停止', btn_resume: '▶ 再開', btn_stop: '⏹ 停止', btn_rescan: '🔄 再スキャン', btn_clear: '🗑 キャッシュ削除',
    dl_apk: '⬇ PhotoOrganizerAI.apk をダウンロード (Android 6.0–15+)',
    copy_cmd: 'コマンドをコピー',
    android_title: '🤖 Android 端末へインストール (Android 6.0–15+ 対応)',
    android_steps: [
      '下の <strong>APK をダウンロード</strong> をタップして Wi-Fi 経由で直接取得します。',
      '<code>PhotoOrganizerAI.apk</code> を開いて <strong>インストール</strong> をタップします。',
      '初回起動時に <strong>すべてのファイルへのアクセス</strong> を許可すると USB/SSD もスキャン可能です。'
    ],
    ios_title: '🍎 iPhone / iPad へインストール (iOS)',
    ios_steps: [
      '<strong>方法 1 — ホーム画面アプリ (iOS PWA):</strong> <strong>Safari</strong> で開き → <strong>共有 ⬆️</strong> → <strong>ホーム画面に追加</strong> を選択します。',
      '<strong>方法 2 — ネイティブ iOS アプリ (Xcode):</strong> Mac で <code>ios-app/PhotoOrganizerAI.xcodeproj</code> を開いて実行します。'
    ],
    mac_title: '💻 macOS (MacBook / iMac) へインストール',
    mac_steps: [
      'ターミナルで下のコマンドを実行するか、<code>Start_PhotoOrganizerAI_Mac.command</code> をダブルクリックします。',
      '<code>bash mac-app/build_mac_app.sh</code> で <code>PhotoOrganizerAI.app</code> を作成できます。'
    ],
    win_title: '🖥 Windows PC へインストール',
    win_steps: [
      'リポジトリを取得し、<code>Start_PhotoOrganizerAI_Windows.bat</code> または <code>python main.py</code> を実行します。'
    ]
  },
  ko: {
    install_btn: '📲 설치',
    install_title: '📲 기기별 PhotoOrganizerAI 설치 가이드',
    lang_label: '🌐 언어 선택',
    close: '닫기',
    nav_scan: '스캔', nav_gallery: '갤러리', nav_connect: '연결', nav_trash: '휴지통', nav_history: '기록',
    btn_start: '▶ 스캔 시작', btn_pause: '⏸ 일시정지', btn_resume: '▶ 이어하기', btn_stop: '⏹ 중지', btn_rescan: '🔄 다시 스캔', btn_clear: '🗑 캐시 삭제',
    dl_apk: '⬇ PhotoOrganizerAI.apk 다운로드 (Android 6.0–15+)',
    copy_cmd: '명령 복사',
    android_title: '🤖 Android 설치 (Android 6.0 – 15+ 지원)',
    android_steps: [
      '아래 <strong>APK 다운로드</strong> 버튼을 눌러 설치 파일을 받으세요.',
      '<code>PhotoOrganizerAI.apk</code> 를 열어 <strong>설치</strong>를 누르세요.',
      '앱 실행 후 <strong>모든 파일 액세스 권한</strong>을 허용하면 외장 SSD/USB도 스캔할 수 있습니다.'
    ],
    ios_title: '🍎 iPhone / iPad 설치 (iOS)',
    ios_steps: [
      '<strong>방법 1 — 홈 화면 앱 (iOS PWA):</strong> <strong>Safari</strong>에서 열기 → <strong>공유 ⬆️</strong> → <strong>홈 화면에 추가</strong>를 선택하세요.',
      '<strong>방법 2 — 네이티브 iOS 앱 (Xcode):</strong> Mac에서 <code>ios-app/PhotoOrganizerAI.xcodeproj</code> 를 열어 실행하세요.'
    ],
    mac_title: '💻 macOS 설치 (MacBook / iMac)',
    mac_steps: [
      '터미널에서 아래 명령을 실행하거나 <code>Start_PhotoOrganizerAI_Mac.command</code> 를 더블 클릭하세요.',
      '<code>bash mac-app/build_mac_app.sh</code> 로 <code>PhotoOrganizerAI.app</code> 앱을 생성할 수 있습니다.'
    ],
    win_title: '🖥 Windows PC 설치',
    win_steps: [
      '저장소를 클론한 뒤 <code>Start_PhotoOrganizerAI_Windows.bat</code> 또는 <code>python main.py</code> 를 실행하세요.'
    ]
  },
  es: {
    install_btn: '📲 Instalar',
    install_title: '📲 Instalar PhotoOrganizerAI en cualquier dispositivo',
    lang_label: '🌐 Idioma',
    close: 'Cerrar',
    nav_scan: 'Escanear', nav_gallery: 'Galería', nav_connect: 'Conectar', nav_trash: 'Papelera', nav_history: 'Historial',
    btn_start: '▶ Iniciar', btn_pause: '⏸ Pausar', btn_resume: '▶ Reanudar', btn_stop: '⏹ Detener', btn_rescan: '🔄 Re-escanear', btn_clear: '🗑 Limpiar caché',
    dl_apk: '⬇ Descargar PhotoOrganizerAI.apk (Android 6.0–15+)',
    copy_cmd: 'Copiar comando',
    android_title: '🤖 Instalar en Android (Android 6.0 – 15+)',
    android_steps: [
      'Pulsa <strong>Descargar APK</strong> para obtener el instalador por Wi-Fi.',
      'Abre <code>PhotoOrganizerAI.apk</code> y pulsa <strong>Instalar</strong>.',
      'Concede el permiso de <strong>Acceso a todos los archivos</strong> para escanear fotos y unidades USB/SSD.'
    ],
    ios_title: '🍎 Instalar en iPhone / iPad (iOS)',
    ios_steps: [
      '<strong>Opción 1 (iOS PWA):</strong> Abre en <strong>Safari</strong> → pulsa <strong>Compartir ⬆️</strong> → <strong>Añadir a pantalla de inicio</strong>.',
      '<strong>Opción 2 (App nativa Xcode):</strong> Abre <code>ios-app/PhotoOrganizerAI.xcodeproj</code> en Mac y pulsa <strong>▶ Run</strong>.'
    ],
    mac_title: '💻 Instalar en macOS',
    mac_steps: ['Ejecuta el comando en Terminal o haz doble clic en <code>Start_PhotoOrganizerAI_Mac.command</code>.'],
    win_title: '🖥 Instalar en Windows PC',
    win_steps: ['Clona el repositorio y ejecuta <code>Start_PhotoOrganizerAI_Windows.bat</code> o <code>python main.py</code>.']
  },
  fr: {
    install_btn: '📲 Installer',
    install_title: '📲 Installer PhotoOrganizerAI sur tous vos appareils',
    lang_label: '🌐 Langue',
    close: 'Fermer',
    nav_scan: 'Scanner', nav_gallery: 'Galerie', nav_connect: 'Connecter', nav_trash: 'Corbeille', nav_history: 'Historique',
    btn_start: '▶ Démarrer', btn_pause: '⏸ Pause', btn_resume: '▶ Reprendre', btn_stop: '⏹ Arrêter', btn_rescan: '🔄 Rescanner', btn_clear: '🗑 Vider le cache',
    dl_apk: '⬇ Télécharger PhotoOrganizerAI.apk (Android 6.0–15+)',
    copy_cmd: 'Copier la commande',
    android_title: '🤖 Installer sur Android (Android 6.0 – 15+)',
    android_steps: [
      'Appuyez sur <strong>Télécharger APK</strong> ci-dessous.',
      'Ouvrez <code>PhotoOrganizerAI.apk</code> puis appuyez sur <strong>Installer</strong>.',
      'Accordez l’autorisation <strong>Accès à tous les fichiers</strong> pour scanner vos photos et SSD/USB.'
    ],
    ios_title: '🍎 Installer sur iPhone / iPad (iOS)',
    ios_steps: [
      '<strong>Option 1 (iOS PWA) :</strong> Ouvrez dans <strong>Safari</strong> → <strong>Partager ⬆️</strong> → <strong>Sur l’écran d’accueil</strong>.',
      '<strong>Option 2 (Xcode natif) :</strong> Ouvrez <code>ios-app/PhotoOrganizerAI.xcodeproj</code> sur Mac et cliquez sur <strong>▶ Run</strong>.'
    ],
    mac_title: '💻 Installer sur macOS',
    mac_steps: ['Lancez la commande dans le Terminal ou double-cliquez sur <code>Start_PhotoOrganizerAI_Mac.command</code>.'],
    win_title: '🖥 Installer sur Windows PC',
    win_steps: ['Clonez le dépôt puis lancez <code>Start_PhotoOrganizerAI_Windows.bat</code> ou <code>python main.py</code>.']
  },
  de: {
    install_btn: '📲 Installieren',
    install_title: '📲 PhotoOrganizerAI auf jedem Gerät installieren',
    lang_label: '🌐 Sprache',
    close: 'Schließen',
    nav_scan: 'Scannen', nav_gallery: 'Galerie', nav_connect: 'Verbinden', nav_trash: 'Papierkorb', nav_history: 'Verlauf',
    btn_start: '▶ Starten', btn_pause: '⏸ Pause', btn_resume: '▶ Fortsetzen', btn_stop: '⏹ Stopp', btn_rescan: '🔄 Neu scannen', btn_clear: '🗑 Cache leeren',
    dl_apk: '⬇ PhotoOrganizerAI.apk herunterladen (Android 6.0–15+)',
    copy_cmd: 'Befehl kopieren',
    android_title: '🤖 Auf Android installieren (Android 6.0 – 15+)',
    android_steps: [
      'Tippen Sie unten auf <strong>APK herunterladen</strong>.',
      'Öffnen Sie <code>PhotoOrganizerAI.apk</code> und tippen Sie auf <strong>Installieren</strong>.',
      'Erteilen Sie beim ersten Start <strong>Zugriff auf alle Dateien</strong> für Fotos und USB/SSD.'
    ],
    ios_title: '🍎 Auf iPhone / iPad installieren (iOS)',
    ios_steps: [
      '<strong>Option 1 (iOS PWA):</strong> In <strong>Safari</strong> öffnen → <strong>Teilen ⬆️</strong> → <strong>Zum Home-Bildschirm</strong>.',
      '<strong>Option 2 (Native Xcode-App):</strong> <code>ios-app/PhotoOrganizerAI.xcodeproj</code> auf dem Mac öffnen und starten.'
    ],
    mac_title: '💻 Auf macOS installieren',
    mac_steps: ['Führen Sie den Befehl im Terminal aus oder doppelklicken Sie auf <code>Start_PhotoOrganizerAI_Mac.command</code>.'],
    win_title: '🖥 Auf Windows PC installieren',
    win_steps: ['Repository klonen und <code>Start_PhotoOrganizerAI_Windows.bat</code> oder <code>python main.py</code> starten.']
  }
};

let currentLang = localStorage.getItem('photoai_lang') || 'th';
let installPlatform = 'update';
let updateState = null;

function initLanguage() {
  if (!I18N[currentLang]) currentLang = 'th';
  const ua = navigator.userAgent || '';
  if (window.AndroidBridge && window.AndroidBridge.isAndroidApp) installPlatform = 'update';
  else if (/iPhone|iPad|iPod/i.test(ua)) installPlatform = 'ios';
  else if (/Macintosh|Mac OS X/i.test(ua)) installPlatform = 'mac';
  else if (/Windows/i.test(ua)) installPlatform = 'win';
  else installPlatform = 'android';
  setLanguage(currentLang, true);
}

function setLanguage(lang, silent) {
  if (!I18N[lang]) lang = 'th';
  currentLang = lang;
  localStorage.setItem('photoai_lang', lang);
  const t = I18N[lang];
  const s1 = document.getElementById('langSelect');
  const s2 = document.getElementById('instLangSelect');
  if (s1) s1.value = lang;
  if (s2) s2.value = lang;

  const btnInst = document.getElementById('btnTopInstall');
  if (btnInst) btnInst.textContent = t.install_btn;
  document.getElementById('instModalTitle').textContent = t.install_title;
  document.getElementById('instLangLbl').textContent = t.lang_label;
  document.getElementById('instCloseBtn').textContent = t.close;

  document.querySelectorAll('[data-i18n]').forEach(el => {
    const k = el.getAttribute('data-i18n');
    if (t[k]) el.textContent = t[k];
  });
  document.getElementById('btnStart').textContent = t.btn_start;
  document.getElementById('btnPause').textContent = t.btn_pause;
  document.getElementById('btnResume').textContent = t.btn_resume;
  document.getElementById('btnStop').textContent = t.btn_stop;
  document.getElementById('btnRescan').textContent = t.btn_rescan;
  document.getElementById('btnClearCache').textContent = t.btn_clear;

  renderInstallPlatformCard();
  if (!silent) toast('🌐 ' + lang.toUpperCase());
}

async function openInstallModal() {
  await loadUpdateStatus();
  renderInstallPlatformCard();
  document.getElementById('installModal').classList.add('open');
}

function closeInstallModal() {
  document.getElementById('installModal').classList.remove('open');
}

function selectInstallPlatform(plat) {
  installPlatform = plat;
  document.querySelectorAll('#instPlatformTabs .chip').forEach(c => {
    c.classList.toggle('active', c.dataset.plat === plat);
  });
  renderInstallPlatformCard();
}

async function loadUpdateStatus() {
  try {
    updateState = await api('/api/update/status');
    const fv = document.getElementById('instFooterVer');
    if (fv && updateState.current_version_name) {
      fv.textContent = `v${updateState.current_version_name} (build ${updateState.current_version_code}) • Universal`;
    }
  } catch (e) {}
}

function showUpdateAlertModal(latest, curVer) {
  if (!latest || !latest.version_name) return;
  const shownKey = 'photoai_upd_alert_' + latest.version_name;
  if (sessionStorage.getItem(shownKey) === '1') return;
  sessionStorage.setItem(shownKey, '1');
  const curEl = document.getElementById('updAlertCurVer');
  const newEl = document.getElementById('updAlertNewVer');
  const notesEl = document.getElementById('updAlertNotes');
  if (curEl) curEl.textContent = 'v' + (curVer || '1.7.0');
  if (newEl) newEl.textContent = 'v' + latest.version_name;
  if (notesEl) notesEl.textContent = latest.notes || 'มีเวอร์ชันใหม่พร้อมให้ดาวน์โหลดบน GitHub แล้ว';
  const m = document.getElementById('updateAlertModal');
  if (m) m.classList.add('open');
}

function closeUpdateAlertModal() {
  const m = document.getElementById('updateAlertModal');
  if (m) m.classList.remove('open');
}

async function autoCheckUpdatesOnLaunch() {
  try {
    await loadUpdateStatus();
    if (!updateState || !updateState.auto_check) return;
    const r = await api('/api/update/check', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({})
    });
    if (r.ok && r.has_update && r.latest) {
      updateState.latest = r.latest;
      const b = document.getElementById('appUpdateBanner');
      document.getElementById('appUpdateBannerText').textContent =
        `🎉 พบเวอร์ชันใหม่ v${r.latest.version_name} (ปัจจุบัน v${r.current_version_name})`;
      b.style.display = 'block';
      showUpdateAlertModal(r.latest, r.current_version_name);
      if (updateState.auto_download && updateState.can_install_packages) {
        toast('พบเวอร์ชันใหม่ กำลังดาวน์โหลดอัปเดตอัตโนมัติ...');
        await triggerApkUpdate();
      }
    } else if (r.ok && !r.has_update) {
      document.getElementById('appUpdateBanner').style.display = 'none';
    }
  } catch (e) {}
}

async function saveUpdateSettings() {
  const payload = {
    source_url: document.getElementById('updSourceUrl').value.trim(),
    auto_check: document.getElementById('updAutoCheck').checked,
    auto_download: document.getElementById('updAutoDownload').checked,
  };
  const tok = document.getElementById('updTokenInput').value.trim();
  if (tok) payload.auth_token = tok;
  const r = await api('/api/update/settings', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
  });
  updateState = r;
  toast(r.message || 'บันทึกแล้ว');
  renderInstallPlatformCard();
}

async function checkUpdateNow() {
  const srcInput = document.getElementById('updSourceUrl');
  const url = srcInput ? srcInput.value.trim() : '';
  const st = document.getElementById('updResultTxt');
  if (st) st.textContent = '⏳ กำลังตรวจสอบเวอร์ชันล่าสุด...';
  const r = await api('/api/update/check', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({source_url: url})
  });
  await loadUpdateStatus();
  if (r.ok && r.has_update && r.latest) {
    document.getElementById('appUpdateBannerText').textContent = `🎉 พบเวอร์ชันใหม่ v${r.latest.version_name} (ปัจจุบัน v${r.current_version_name})`;
    document.getElementById('appUpdateBanner').style.display = 'block';
  } else if (r.ok && !r.has_update) {
    document.getElementById('appUpdateBanner').style.display = 'none';
  }
  toast(r.message || (r.ok ? 'เช็กอัปเดตแล้ว' : 'เช็กไม่สำเร็จ'));
  renderInstallPlatformCard();
}

async function triggerApkUpdate() {
  toast(isDesktopHost ? 'กำลังเปิดหน้าดาวน์โหลดเวอร์ชันใหม่...' : 'กำลังดาวน์โหลดไฟล์ APK อัปเดต...');
  const r = await api('/api/update/install', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({})
  });
  if (r.need_install_permission) {
    toast(r.message);
    requestInstallAppPerm();
    return;
  }
  toast(r.message || (r.ok ? 'กำลังเปิดหน้าติดตั้งอัปเดต...' : 'อัปเดตไม่สำเร็จ'));
  await loadUpdateStatus();
  renderInstallPlatformCard();
}

function requestInstallAppPerm() {
  if (window.AndroidBridge && window.AndroidBridge.requestInstallPermission) {
    window.AndroidBridge.requestInstallPermission();
    toast('เปิดสิทธิ์ "อนุญาตจากแหล่งนี้" แล้วกลับมาที่แอปได้เลยครับ');
    setTimeout(() => { loadUpdateStatus().then(renderInstallPlatformCard); }, 3000);
  } else {
    toast('ตั้งค่าสิทธิ์ติดตั้งอัปเดตได้ในแอป PhotoOrganizerAI.apk บน Android');
  }
}

function renderInstallPlatformCard() {
  const t = I18N[currentLang] || I18N.th;
  document.querySelectorAll('#instPlatformTabs .chip').forEach(c => {
    c.classList.toggle('active', c.dataset.plat === installPlatform);
  });
  const card = document.getElementById('instPlatformCard');

  if (installPlatform === 'update') {
    const u = updateState || {current_version_name: '1.5.0', current_version_code: 6, can_install_packages: true, source_url: 'https://api.github.com/repos/kaew957/PhotoOrganizerAI/releases/latest', auto_check: true, auto_download: false, last_message: ''};
    const permBadge = u.can_install_packages
      ? '<span style="color:#4ade80;font-weight:700;">✅ ได้รับสิทธิ์ติดตั้งอัปเดตแล้ว</span>'
      : '<button class="btn btn-amber" style="padding:7px 11px;font-size:0.76rem;" onclick="requestInstallAppPerm()">🔐 อนุญาตสิทธิ์ติดตั้งอัปเดต</button>';
    const hasUpd = u.latest && u.latest.has_update;
    card.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <div style="font-weight:700;font-size:0.95rem;">🔄 อัปเดตแอป (v${u.current_version_name})</div>
        ${permBadge}
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name">เช็กอัปเดตอัตโนมัติเมื่อเปิดแอป</div>
          <div class="task-desc">แจ้งเตือนทันทีเมื่อมีเวอร์ชันใหม่</div>
        </div>
        <label class="switch"><input type="checkbox" id="updAutoCheck" ${u.auto_check ? 'checked' : ''} onchange="saveUpdateSettings()"><span class="slider-sw"></span></label>
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name">ดาวน์โหลดและเปิดหน้าอัปเดตอัตโนมัติ</div>
          <div class="task-desc">โหลด APK + ตรวจ SHA-256 และเด้งหน้าติดตั้งทันทีที่เจอเวอร์ชันใหม่</div>
        </div>
        <label class="switch"><input type="checkbox" id="updAutoDownload" ${u.auto_download ? 'checked' : ''} onchange="saveUpdateSettings()"><span class="slider-sw"></span></label>
      </div>
      <div class="field">
        <label>แหล่งเช็กอัปเดต (GitHub Releases หรือ URL โน้ตบุ้คบ้าน /api/update-manifest)</label>
        <input type="text" id="updSourceUrl" value="${(u.source_url || '').replace(/"/g, '&quot;')}">
      </div>
      <div class="field">
        <label>GitHub Token (ใส่เฉพาะกรณี repo เป็น Private ${u.has_token ? '• บันทึกไว้แล้ว' : ''})</label>
        <input type="text" id="updTokenInput" placeholder="${u.has_token ? '•••••••• (บันทึกไว้แล้ว)' : 'ไม่บังคับ (สำหรับ Private Repo)'}">
      </div>
      <div class="btn-row" style="margin-top:10px;">
        <button class="btn btn-soft" style="padding:10px;font-size:0.8rem;" onclick="saveUpdateSettings()">💾 บันทึกการตั้งค่า</button>
        <button class="btn btn-primary" style="padding:10px;font-size:0.8rem;" onclick="checkUpdateNow()">🔄 เช็กอัปเดตตอนนี้</button>
      </div>
      <div id="updResultTxt" style="margin-top:10px;font-size:0.8rem;color:#93c5fd;line-height:1.45;">${u.last_message || 'กด "เช็กอัปเดตตอนนี้" เพื่อตรวจสอบเวอร์ชันล่าสุด'}</div>
      ${hasUpd ? `<button class="btn btn-green" style="width:100%;margin-top:10px;" onclick="triggerApkUpdate()">⬇ ดาวน์โหลด &amp; อัปเดตเป็น v${u.latest.version_name} ทันที</button>` : ''}
    `;
    return;
  }

  let title = '', steps = [], extra = '';

  if (installPlatform === 'android') {
    title = t.android_title;
    steps = t.android_steps;
    extra = `<a class="btn btn-primary" style="text-decoration:none;margin-top:12px;" href="${withPin('/api/download-apk')}">${t.dl_apk}</a>`;
  } else if (installPlatform === 'ios') {
    title = t.ios_title;
    steps = t.ios_steps;
    const cmd = 'git clone https://github.com/kaew957/PhotoOrganizerAI.git && open PhotoOrganizerAI/ios-app/PhotoOrganizerAI.xcodeproj';
    extra = `<pre style="background:#0b1220;padding:10px;border-radius:10px;font-size:0.75rem;overflow-x:auto;color:#93c5fd;margin-top:10px;white-space:pre-wrap;">${cmd}</pre><button class="btn btn-soft" style="margin-top:6px;width:100%;" onclick="copyText('${cmd}')">📋 ${t.copy_cmd}</button>`;
  } else if (installPlatform === 'mac') {
    title = t.mac_title;
    steps = t.mac_steps;
    const cmd = 'git clone https://github.com/kaew957/PhotoOrganizerAI.git && cd PhotoOrganizerAI && ./Start_PhotoOrganizerAI_Mac.command';
    extra = `<pre style="background:#0b1220;padding:10px;border-radius:10px;font-size:0.75rem;overflow-x:auto;color:#93c5fd;margin-top:10px;white-space:pre-wrap;">${cmd}</pre><button class="btn btn-soft" style="margin-top:6px;width:100%;" onclick="copyText('${cmd}')">📋 ${t.copy_cmd}</button>`;
  } else {
    title = t.win_title;
    steps = t.win_steps;
    const cmd = 'git clone https://github.com/kaew957/PhotoOrganizerAI.git && cd PhotoOrganizerAI && Start_PhotoOrganizerAI_Windows.bat';
    extra = `<pre style="background:#0b1220;padding:10px;border-radius:10px;font-size:0.75rem;overflow-x:auto;color:#93c5fd;margin-top:10px;white-space:pre-wrap;">${cmd}</pre><button class="btn btn-soft" style="margin-top:6px;width:100%;" onclick="copyText('${cmd}')">📋 ${t.copy_cmd}</button>`;
  }

  const listHtml = steps.map((s, i) => `<li style="margin-bottom:8px;line-height:1.5;font-size:0.84rem;color:#e2e8f0;">${s}</li>`).join('');
  card.innerHTML = `<div style="font-weight:700;font-size:0.95rem;margin-bottom:10px;">${title}</div><ol style="padding-left:20px;margin:0;">${listHtml}</ol>${extra}`;
}

function downloadZoomPhoto() {
  const it = galItems[zoomIndex];
  if (!it) return;
  window.location.href = withPin('/api/download?path=' + encodeURIComponent(it.active_path));
}

async function loadExternalDrives() {
  try {
    const data = await api('/api/external/drives');
    const drives = data.drives || [];
    // Scan tab quick chips: show ONLY plugged-in USB/SSD drives OR folders imported in THIS active session
    // (old imports from previous app runs stay cleared on reopen so UI stays clean; past scans are in History!)
    const activeChips = drives.filter(d => d.removable || d.active_in_session);
    const chipWrap = document.getElementById('externalChips');
    chipWrap.innerHTML = '';
    if (activeChips.length) {
      chipWrap.style.display = 'flex';
      activeChips.forEach(d => {
        const btn = document.createElement('div');
        btn.className = 'chip';
        btn.style.cssText = 'border-color:rgba(34,197,94,0.55);cursor:pointer;';
        const lbl = document.createElement('span');
        lbl.textContent = `${d.removable ? '💾' : '📲'} ${d.name}`;
        const cnt = document.createElement('span');
        cnt.className = 'cnt';
        cnt.textContent = String(d.photo_count);
        btn.appendChild(lbl);
        btn.appendChild(cnt);
        if (!d.removable) {
          const x = document.createElement('span');
          x.textContent = '✕';
          x.style.cssText = 'margin-left:4px;padding:0 4px;color:#fca5a5;font-weight:800;';
          x.addEventListener('click', (ev) => {
            ev.stopPropagation();
            dismissImportChip(d.path);
          });
          btn.appendChild(x);
        }
        btn.addEventListener('click', () => {
          clearActiveFolderChips();
          btn.classList.add('active');
          selectExternalPath(d.path, d.name);
        });
        chipWrap.appendChild(btn);
      });
    } else {
      chipWrap.style.display = 'none';
    }

    // Update full list in Connect view (with quick Delete button for old imported folders)
    const listWrap = document.getElementById('externalDriveList');
    if (!drives.length) {
      listWrap.innerHTML = '<div style="font-size:0.8rem;color:var(--muted);padding:10px 4px;">ยังไม่พบ USB / SSD / External Disk ที่เสียบอยู่ (หรือแตะปุ่มด้านล่างเพื่อเลือกโฟลเดอร์/ไดรฟ์)</div>';
      return;
    }
    listWrap.innerHTML = '';
    drives.forEach(d => {
      const row = document.createElement('div');
      row.className = 'list-row';
      const space = d.free_fmt ? ` • ว่าง ${d.free_fmt}/${d.total_fmt}` : '';
      const iconSpan = document.createElement('span');
      iconSpan.style.fontSize = '1.5rem';
      iconSpan.textContent = d.removable ? '💾' : '📲';
      const bodyDiv = document.createElement('div');
      bodyDiv.className = 'list-body';
      const titleDiv = document.createElement('div');
      titleDiv.className = 'list-title';
      titleDiv.textContent = d.name;
      const sub1 = document.createElement('div');
      sub1.className = 'list-sub';
      sub1.textContent = `${d.photo_count} รูป${space}`;
      const sub2 = document.createElement('div');
      sub2.className = 'list-sub';
      sub2.textContent = d.path;
      bodyDiv.appendChild(titleDiv);
      bodyDiv.appendChild(sub1);
      bodyDiv.appendChild(sub2);

      const actDiv = document.createElement('div');
      actDiv.style.cssText = 'display:flex;gap:5px;flex:0 0 auto;';
      const selBtn = document.createElement('button');
      selBtn.className = 'btn btn-green';
      selBtn.style.cssText = 'padding:8px 11px;font-size:0.76rem;';
      selBtn.textContent = 'เลือก';
      selBtn.addEventListener('click', () => selectExternalPath(d.path, d.name));
      actDiv.appendChild(selBtn);
      if (!d.removable) {
        const delBtn = document.createElement('button');
        delBtn.className = 'btn btn-danger';
        delBtn.style.cssText = 'padding:8px 9px;font-size:0.74rem;';
        delBtn.textContent = '🗑';
        delBtn.addEventListener('click', () => clearImportedDrive(d.path, d.name));
        actDiv.appendChild(delBtn);
      }
      row.appendChild(iconSpan);
      row.appendChild(bodyDiv);
      row.appendChild(actDiv);
      listWrap.appendChild(row);
    });
  } catch (e) {}
}

async function clearImportedDrive(path, name) {
  if (!confirm(`ลบโฟลเดอร์นำเข้า "${name}" ออกจากเครื่องนี้หรือไม่? (ไฟล์ต้นฉบับบนเครื่องที่ส่งมายังอยู่ครบ)`)) return;
  const r = await api('/api/external/clear-imports', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({path})
  });
  toast(r.message || 'ล้างแล้ว');
  loadExternalDrives();
}

async function dismissImportChip(path) {
  await api('/api/external/dismiss-import', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({path})
  });
  loadExternalDrives();
}

function selectExternalPath(path, label) {
  document.getElementById('inputDir').value = path;
  switchView('scan');
  checkFolderResume();
  toast('เลือกแหล่งข้อมูลภายนอก: ' + label);
}

function pickExternalUsb() {
  if (window.AndroidBridge && typeof window.AndroidBridge.pickExternalFolder === 'function') {
    window.AndroidBridge.pickExternalFolder();
  } else if (isDesktopHost) {
    pickFolderSmart('input', {startAtRoot: true});
  } else {
    openBrowser('/storage');
  }
}

window.onExternalFolderPicked = function(path, label, count) {
  document.getElementById('inputDir').value = path;
  loadExternalDrives();
  switchView('scan');
  checkFolderResume();
  toast(`เชื่อมต่อ ${label} แล้ว (${count} รูป)`);
};

window.onExternalImportProgress = function(msg) {
  toast(msg);
};

async function loadConnectInfo() {
  try {
    const info = await api('/api/external/connect-info');
    document.getElementById('chkLanShare').checked = !!info.lan_enabled;
    const box = document.getElementById('lanInfoBox');
    box.style.display = info.lan_enabled ? 'block' : 'none';
    document.getElementById('lanPinText').textContent = info.pin || '------';
    const wrap = document.getElementById('lanUrlsWrap');
    wrap.innerHTML = '';
    const urls = info.urls || [];
    const qrWrap = document.getElementById('lanQrWrap');
    if (info.lan_enabled && urls.length) {
      const qrTarget = urls[0] + '/?pin=' + encodeURIComponent(info.pin || '');
      document.getElementById('lanQrImg').src = withPin('/api/external/qr.svg?text=' + encodeURIComponent(qrTarget));
      qrWrap.style.display = 'block';
    } else {
      qrWrap.style.display = 'none';
    }
    if (!urls.length) {
      wrap.innerHTML = '<div style="font-size:0.78rem;color:#fbbf24;">กรุณาเชื่อมต่อ Wi-Fi หรือเปิด Hotspot เพื่อให้เครื่องอื่นเข้าถึงได้</div>';
    } else {
      urls.forEach(u => {
        const div = document.createElement('div');
        div.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;background:#111827;padding:8px 10px;border-radius:10px;border:1px solid var(--border);';
        div.innerHTML = `<code style="font-size:0.82rem;color:#93c5fd;word-break:break-all;">${u}</code><button class="btn btn-soft" style="padding:5px 9px;font-size:0.72rem;" onclick="copyText('${u}')">คัดลอก</button>`;
        wrap.appendChild(div);
      });
    }
  } catch (e) {}
}

async function loadWifiPeers() {
  try {
    const data = await api('/api/external/wifi-peers');
    const peers = data.peers || [];
    const wrap = document.getElementById('wifiPeersWrap');
    const list = document.getElementById('wifiPeersList');
    if (!peers.length) {
      wrap.style.display = 'none';
      return;
    }
    wrap.style.display = 'block';
    list.innerHTML = '';
    peers.forEach(p => {
      const row = document.createElement('div');
      row.className = 'list-row';
      row.innerHTML = `
        <span style="font-size:1.3rem;">📱</span>
        <div class="list-body">
          <div class="list-title">${p.name}</div>
          <div class="list-sub">${p.url}</div>
        </div>
        <button class="btn btn-soft" style="padding:7px 10px;font-size:0.74rem;" onclick="copyText('${p.url}')">คัดลอก</button>
      `;
      list.appendChild(row);
    });
  } catch (e) {}
}

async function loadBluetoothStatus() {
  try {
    const data = await api('/api/external/bt-status');
    btServerOn = !!data.server_running;
    const btnSrv = document.getElementById('btnBtServer');
    btnSrv.textContent = btServerOn ? '📡 แชร์ BT Direct: เปิดอยู่' : '📡 แชร์ BT Direct: ปิด';
    btnSrv.className = 'btn ' + (btServerOn ? 'btn-green' : 'btn-soft');
    document.getElementById('btPermBanner').style.display = data.permission_needed ? 'block' : 'none';

    // Received folders
    const rList = document.getElementById('btRecvList');
    const folders = data.received_folders || [];
    if (!folders.length) {
      rList.innerHTML = '<div style="font-size:0.78rem;color:var(--muted);padding:4px 0;">ยังไม่มีไฟล์ที่รับผ่าน Bluetooth / Quick Share</div>';
    } else {
      rList.innerHTML = '';
      folders.forEach(f => {
        const row = document.createElement('div');
        row.className = 'list-row';
        row.innerHTML = `
          <span style="font-size:1.3rem;">📥</span>
          <div class="list-body">
            <div class="list-title">${f.name}</div>
            <div class="list-sub">${f.photo_count} รูป • ${f.path}</div>
          </div>
          <button class="btn btn-green" style="padding:7px 10px;font-size:0.74rem;" onclick="selectExternalPath('${f.path.replace(/'/g, "\\'")}', 'BT: ${f.name.replace(/'/g, "\\'")}')">สแกน</button>
        `;
        rList.appendChild(row);
      });
    }

    // Paired devices
    const dList = document.getElementById('btDevList');
    const devs = data.devices || [];
    if (!data.supported) {
      dList.innerHTML = '<div style="font-size:0.78rem;color:var(--muted);">โหมด Bluetooth Direct ใช้ได้ในแอป Android (.apk)</div>';
    } else if (!data.enabled) {
      dList.innerHTML = '<div style="font-size:0.78rem;color:#fbbf24;">กรุณาเปิด Bluetooth ในการตั้งค่ามือถือก่อนครับ</div>';
    } else if (!devs.length) {
      dList.innerHTML = '<div style="font-size:0.78rem;color:var(--muted);">ยังไม่พบอุปกรณ์ที่จับคู่ Bluetooth ไว้</div>';
    } else {
      dList.innerHTML = '';
      devs.forEach(d => {
        const ico = d.kind === 'pc_mac' ? '💻' : (d.kind === 'phone' ? '📱' : '🔵');
        const row = document.createElement('div');
        row.className = 'list-row';
        row.innerHTML = `
          <span style="font-size:1.3rem;">${ico}</span>
          <div class="list-body">
            <div class="list-title">${d.name}</div>
            <div class="list-sub">${d.address}</div>
          </div>
          <button class="btn btn-primary" style="width:auto;padding:7px 11px;font-size:0.74rem;" onclick="pullFromBt('${d.address}', '${d.name.replace(/'/g, "\\'")}')">⬇ ดึงรูป</button>
        `;
        dList.appendChild(row);
      });
    }
  } catch (e) {}
}

function requestBtPerms() {
  if (window.AndroidBridge && window.AndroidBridge.requestBluetoothPermissions) {
    window.AndroidBridge.requestBluetoothPermissions();
    setTimeout(loadBluetoothStatus, 2500);
  }
}

function makeBtDiscoverable() {
  if (window.AndroidBridge && window.AndroidBridge.makeBluetoothDiscoverable) {
    window.AndroidBridge.makeBluetoothDiscoverable();
    toast('เปิดโหมดรับไฟล์ Bluetooth (300 วินาที) — ส่งรูปจาก PC/Mac/มือถืออื่นเข้ามาได้เลย');
  } else {
    toast('ฟังก์ชันนี้ใช้งานได้ในแอป PhotoOrganizerAI.apk บน Android');
  }
}

async function toggleBtServer() {
  const folder = document.getElementById('inputDir').value.trim();
  const r = await api('/api/external/bt-server', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({enabled: !btServerOn, folder})
  });
  toast(r.message || 'อัปเดตสถานะ Bluetooth แล้ว');
  loadBluetoothStatus();
}

async function pullFromBt(address, name) {
  toast('กำลังเชื่อมต่อ Bluetooth ไปยัง ' + name + '...');
  const r = await api('/api/external/bt-pull', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({address, name, max_count: 100})
  });
  toast(r.message || (r.ok ? 'ดึงรูปผ่าน Bluetooth สำเร็จ' : 'เชื่อมต่อไม่สำเร็จ'));
  if (r.ok && r.folder_path) {
    document.getElementById('inputDir').value = r.folder_path;
    loadExternalDrives();
    switchView('scan');
    checkFolderResume();
  }
}

function copyText(t) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(t).catch(() => fallbackCopyText(t));
  } else {
    fallbackCopyText(t);
  }
  const preview = t.length > 48 ? t.slice(0, 48) + '...' : t;
  toast('คัดลอกแล้ว: ' + preview);
}

function fallbackCopyText(t) {
  try {
    const ta = document.createElement('textarea');
    ta.value = t;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-9999px';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
  } catch (e) {}
}

async function toggleLanShare(enabled) {
  try {
    const r = await api('/api/external/lan-toggle', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({enabled})
    });
    toast(r.message || (enabled ? 'เปิดรับเชื่อมต่อแล้ว' : 'ปิดรับเชื่อมต่อแล้ว'));
    loadConnectInfo();
  } catch (e) {}
}

async function uploadSelectedFiles(inputEl) {
  const rawList = inputEl && inputEl.files ? Array.from(inputEl.files) : Array.from(inputEl || []);
  if (inputEl && 'value' in inputEl) {
    try { inputEl.value = ''; } catch (e) {}
  }
  const files = rawList.filter(f => (f.type && f.type.startsWith('image/')) || /\.(jpe?g|png|webp|heic|heif)$/i.test(f.name || ''));
  if (!files.length) {
    toast('ไม่พบไฟล์รูปภาพที่เลือก');
    return;
  }
  const device = (document.getElementById('uploadDeviceName').value.trim()) || detectClientDeviceName();
  const now = new Date();
  const pad2 = n => String(n).padStart(2, '0');
  const batchFolder = `${pad2(now.getHours())}${pad2(now.getMinutes())}${pad2(now.getSeconds())}`;
  const wrap = document.getElementById('uploadProgressWrap');
  const fill = document.getElementById('uploadProgFill');
  const txt = document.getElementById('uploadStatusTxt');
  wrap.style.display = 'block';
  let ok = 0;
  let failed = 0;
  let folderPath = '';
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    const fname = f.name || `photo_${i + 1}.jpg`;
    txt.textContent = `กำลังอัปโหลดจาก ${device} (${i + 1}/${files.length}): ${fname}`;
    fill.style.width = Math.round(((i + 1) / files.length) * 100) + '%';
    try {
      const headers = {'Content-Type': 'application/octet-stream'};
      if (savedPin) headers['X-App-Pin'] = savedPin;
      const url = withPin('/api/external/upload?device=' + encodeURIComponent(device)
        + '&folder=' + encodeURIComponent(batchFolder)
        + '&filename=' + encodeURIComponent(fname));
      const res = await fetch(url, {method: 'POST', headers, body: f});
      if (res.status === 401) {
        document.getElementById('pinModal').classList.add('open');
        txt.textContent = 'ต้องใส่รหัส PIN 6 หลักก่อนอัปโหลด';
        toast('กรุณาใส่รหัส PIN 6 หลักใหม่');
        return;
      }
      const jr = await res.json();
      if (jr && jr.ok) {
        ok++;
        folderPath = jr.folder_path || folderPath;
      } else {
        failed++;
      }
    } catch (e) {
      failed++;
    }
  }
  txt.textContent = `อัปโหลดจาก ${device} เสร็จสิ้น ${ok}/${files.length} รูป` + (failed ? ` (ล้มเหลว ${failed})` : '');
  if (folderPath) {
    lastUploadedFolder = folderPath;
    document.getElementById('inputDir').value = folderPath;
    document.getElementById('btnScanUploaded').style.display = 'inline-flex';
    loadExternalDrives();
  }
  toast(ok > 0 ? `รับรูปจาก ${device} เข้าเครื่องแล้ว ${ok} รูป` : 'อัปโหลดไม่สำเร็จ กรุณาเช็ก Wi-Fi และรหัส PIN');
}

function scanUploadedFolder() {
  if (!lastUploadedFolder) return;
  document.getElementById('inputDir').value = lastUploadedFolder;
  switchView('scan');
  checkFolderResume();
  toast('พร้อมสแกนรูปที่รับมาแล้ว กด "เริ่มสแกน" ได้เลย');
}

async function pullFromRemote() {
  const url = document.getElementById('remoteUrl').value.trim();
  const device = document.getElementById('remoteDeviceName').value.trim() || 'PC_Mac';
  const username = document.getElementById('remoteUser').value.trim();
  const password = document.getElementById('remotePass').value;
  if (!url) { toast('กรุณาใส่ URL ของ PC / Mac / NAS'); return; }
  const btn = document.getElementById('btnPullRemote');
  btn.disabled = true;
  btn.textContent = '⏳ กำลังดึงรูป...';
  try {
    const r = await api('/api/external/webdav-pull', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({url, username, password, device_name: device})
    });
    toast(r.message || (r.ok ? 'ดึงรูปสำเร็จ' : 'ดึงรูปไม่สำเร็จ'));
    if (r.ok && r.folder_path) {
      document.getElementById('inputDir').value = r.folder_path;
      loadExternalDrives();
      switchView('scan');
      checkFolderResume();
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '⬇ ดึงรูปจาก PC / Mac เข้ามาสแกน';
  }
}

async function checkFolderResume() {
  const dir = document.getElementById('inputDir').value.trim();
  if (!dir) { folderResumeInfo = null; renderResumeBanner(); return; }
  try {
    folderResumeInfo = await api('/api/resume?input_dir=' + encodeURIComponent(dir));
  } catch (e) { folderResumeInfo = null; }
  renderResumeBanner();
}

function renderResumeBanner() {
  const banner = document.getElementById('resumeBanner');
  if (folderResumeInfo && folderResumeInfo.is_unfinished) {
    banner.textContent = `⏸ พบข้อมูลที่สแกนค้างไว้ (${folderResumeInfo.cached_count}/${folderResumeInfo.total_files} รูป) — กด "ทำต่อ" เพื่อสแกนต่อทันที หรือ "สแกนใหม่" เพื่อเริ่มใหม่`;
    banner.style.display = 'block';
  } else if (folderResumeInfo && folderResumeInfo.has_cache) {
    banner.textContent = `💾 พบแคชเดิมของโฟลเดอร์นี้ (${folderResumeInfo.cached_count} รูป) — กด "เริ่มสแกน" เพื่อใช้แคช หรือ "สแกนใหม่" เพื่อวิเคราะห์ใหม่ทั้งหมด`;
    banner.style.display = 'block';
  } else {
    banner.style.display = 'none';
  }
}

function renderCatChips(counts) {
  const wrap = document.getElementById('galCats');
  wrap.innerHTML = '';
  CATEGORIES.forEach(c => {
    const cnt = counts[c.key] || 0;
    const btn = document.createElement('button');
    btn.className = 'chip' + (activeCat === c.key ? ' active' : '');
    btn.innerHTML = `<span>${c.short}</span><span class="cnt">${cnt}</span>`;
    btn.onclick = () => { activeCat = c.key; activeBlurFilter = 'all'; galPage = 1; renderCatChips(counts); loadGallery(); };
    wrap.appendChild(btn);
  });
}

async function pollStatus() {
  if (pollInFlight) return;
  pollInFlight = true;
  try {
    const s = await api('/api/status');
    pollFailCount = 0;
    isDesktopHost = !!s.is_desktop;
    const isLocalClient = ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname);
    document.getElementById('engineSub').textContent = (isDesktopHost ? 'Desktop App • ' : 'Mobile App • ') + s.grouping_engine;
    const quitBtn = document.getElementById('btnDesktopQuit');
    if (quitBtn) quitBtn.style.display = (isDesktopHost && isLocalClient) ? 'inline-flex' : 'none';
    const pill = document.getElementById('runStatePill');
    const stateLabel = {idle:'พร้อม', running:'กำลังสแกน...', paused:'หยุดชั่วคราว', stopping:'กำลังหยุด...'}[s.run_state] || s.run_state;
    pill.textContent = stateLabel;

    // Live non-blocking background bulk delete / empty trash progress
    const bo = s.bulk_op || null;
    const bBanner = document.getElementById('bulkProgressBanner');
    if (bo && bBanner) {
      bulkOpActive = !!bo.active;
      const bTr = document.getElementById('btnGalTrash');
      const bDel = document.getElementById('btnGalDelete');
      if (bTr) bTr.disabled = bulkOpActive;
      if (bDel) bDel.disabled = bulkOpActive;
      if (bo.active) {
        const pct = bo.total > 0 ? Math.min(100, Math.round((bo.processed / bo.total) * 100)) : 0;
        bBanner.style.display = 'block';
        document.getElementById('bulkProgressText').textContent = '🗑 ' + (bo.message || 'กำลังลบไฟล์...');
        document.getElementById('bulkProgressPct').textContent = pct + '%';
        document.getElementById('bulkProgressFill').style.width = pct + '%';
      } else {
        bBanner.style.display = 'none';
      }
      if (lastBulkDoneId === -1) {
        lastBulkDoneId = bo.done_id || 0;
      } else if ((bo.done_id || 0) > lastBulkDoneId) {
        lastBulkDoneId = bo.done_id;
        if (bo.done_message) toast(bo.done_message);
        if (currentView === 'gallery') loadGallery();
        if (currentView === 'trash') loadTrash();
      }
    }

    // Live real-time refresh whenever iPhone/iPad/PC/USB uploads new photos
    if (s.external_import_ver != null) {
      if (lastExtImportVer === -1) {
        lastExtImportVer = s.external_import_ver;
      } else if (s.external_import_ver !== lastExtImportVer) {
        lastExtImportVer = s.external_import_ver;
        loadExternalDrives();
        if (s.last_imported_label) {
          toast('📥 รับรูปใหม่จาก ' + s.last_imported_label + ' แล้ว — เลือกสแกนได้ทันที');
        }
      }
    }

    const pctVal = Math.round((s.progress || 0) * 100);
    document.getElementById('progFill').style.width = pctVal + '%';
    const pctEl = document.getElementById('progPctTxt');
    if (pctEl) pctEl.textContent = pctVal + '%';
    document.getElementById('statusTxt').textContent = s.status_message;
    document.getElementById('cntBlurry').textContent = s.counts.blurry || 0;
    document.getElementById('cntDup').textContent = s.counts.dup || 0;
    document.getElementById('cntSet').textContent = s.counts.set || 0;
    document.getElementById('cntBest').textContent = s.counts.best || 0;

    const isRunning = s.run_state === 'running';
    const isPaused = s.run_state === 'paused';
    const isActive = isRunning || isPaused || s.run_state === 'stopping';
    latestSessionInfo = s.latest_session || null;

    // Show quick-recovery banner when app was restarted/closed and cache history exists but gallery is still empty
    const totalInGal = Object.values(s.gallery_counts || {}).reduce((a, b) => a + b, 0);
    const lsBanner = document.getElementById('latestSessionBanner');
    if (!isActive && latestSessionInfo && totalInGal === 0 && loadedSessionId !== latestSessionInfo.session_id) {
      document.getElementById('latestSessionText').textContent =
        `💾 พบประวัติล่าสุด #${latestSessionInfo.session_id} (${latestSessionInfo.folder_name} • ${latestSessionInfo.status} • ซ้ำ ${latestSessionInfo.duplicate_count} / เบลอ ${latestSessionInfo.blurry_count} / Best ${latestSessionInfo.best_count})`;
      lsBanner.style.display = 'block';
    } else {
      lsBanner.style.display = 'none';
    }

    const canResumeFromCache = !isActive && !!(folderResumeInfo && (folderResumeInfo.is_unfinished || folderResumeInfo.has_cache));

    document.getElementById('btnStart').disabled = isActive;
    document.getElementById('btnPause').disabled = !isRunning;
    document.getElementById('btnResume').disabled = !(isPaused || canResumeFromCache);
    document.getElementById('btnStop').disabled = !(isRunning || isPaused);
    document.getElementById('btnRescan').disabled = isActive;
    document.getElementById('btnClearCache').disabled = isActive;

    const badge = document.getElementById('trashNavBadge');
    const tc = s.trash_summary ? s.trash_summary.item_count : 0;
    badge.textContent = tc;
    badge.classList.toggle('show', tc > 0);

    if (currentView === 'gallery') {
      renderCatChips(s.gallery_counts || {});
      if (isActive || lastRunState !== s.run_state) loadGallery();
    }
    if (lastRunState !== 'idle' && s.run_state === 'idle') {
      checkFolderResume();
      if (!s.last_error) toast('สแกนเสร็จแล้ว! แตะแท็บแกลเลอรีเพื่อดูผล');
    }
    lastRunState = s.run_state;
  } catch (e) {
    pollFailCount += 1;
    if (pollFailCount >= 2) {
      document.getElementById('runStatePill').textContent = 'ขาดการเชื่อมต่อ...';
      document.getElementById('statusTxt').textContent = 'กำลังเชื่อมต่อเซิร์ฟเวอร์ใหม่... (ข้อมูลที่สแกนไปแล้วถูกบันทึกไว้ใน cache.db แล้ว)';
    }
  } finally {
    pollInFlight = false;
  }
}

function buildScanPayload() {
  return {
    input_dir: document.getElementById('inputDir').value.trim(),
    output_dir: document.getElementById('outputDir').value.trim(),
    blur_threshold: Number(document.getElementById('blurRange').value),
    blur_mode: (document.getElementById('blurModeSelect') || {}).value || 'protect_bokeh',
    mode: currentMode,
    run_blur: document.getElementById('chkBlur').checked,
    run_duplicates: document.getElementById('chkDup').checked,
    run_grouping: document.getElementById('chkGroup').checked,
  };
}

async function startScan() {
  const r = await api('/api/scan/start', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(buildScanPayload())
  });
  toast(r.message || (r.ok ? 'เริ่มสแกนแล้ว' : 'ไม่สามารถเริ่มได้'));
  pollStatus();
}

async function pauseScan() {
  await api('/api/scan/pause', {method:'POST'});
  toast('กำลังหยุดชั่วคราว...');
  pollStatus();
}

async function resumeScan() {
  if (lastRunState === 'paused') {
    await api('/api/scan/resume', {method:'POST'});
    toast('กำลังสแกนต่อ...');
    pollStatus();
    return;
  }
  await startScan();
}

async function loadLatestSession(openGallery) {
  if (!latestSessionInfo) return;
  await loadSessionById(latestSessionInfo.session_id, openGallery);
}

async function loadSessionById(sessionId, openGallery) {
  const r = await api('/api/history/load', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({session_id: sessionId})
  });
  if (!r.ok) {
    toast(r.message || 'โหลดประวัติไม่สำเร็จ');
    return;
  }
  loadedSessionId = r.session_id;
  document.getElementById('inputDir').value = r.input_folder;
  document.getElementById('outputDir').value = r.output_folder;
  await checkFolderResume();
  await pollStatus();
  toast(r.message);
  if (openGallery) {
    galPage = 1;
    // Auto-select first category that has items
    const counts = r.counts || {};
    if (counts.blurry > 0) activeCat = '4_Blurry_or_ClosedEyes';
    else if (counts.dup > 0) activeCat = '3_Duplicates';
    else if (counts.set > 0) activeCat = '2_Review_Sets';
    else if (counts.best > 0) activeCat = '1_Best_Picks';
    switchView('gallery');
  } else {
    switchView('scan');
  }
}

async function stopScan() {
  await api('/api/scan/stop', {method:'POST'});
  toast('กำลังหยุดและบันทึกความคืบหน้า...');
  pollStatus();
}

async function rescanFolder() {
  if (!confirm('ล้างแคชของโฟลเดอร์นี้แล้วสแกนใหม่ทั้งหมดตั้งแต่ต้น?')) return;
  const r = await api('/api/scan/rescan', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(buildScanPayload())
  });
  toast(r.message || 'เริ่มสแกนใหม่แล้ว');
  checkFolderResume();
  pollStatus();
}

async function clearCache() {
  const dir = document.getElementById('inputDir').value.trim();
  if (!confirm('ยืนยันล้างแคชของโฟลเดอร์ที่เลือก?')) return;
  const r = await api('/api/cache/clear', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({input_dir: dir})
  });
  toast(r.message || 'ล้างแคชแล้ว');
  await checkFolderResume();
  pollStatus();
}

function renderStars(n) {
  const s = Math.max(0, Math.min(5, Number(n) || 0));
  if (!s) return '';
  return '★'.repeat(s) + '☆'.repeat(5 - s);
}

function shortBlurBadge(bt) {
  if (bt === 'bokeh') return {txt: '✨ โบเก้', cls: 'blur-bokeh'};
  if (bt === 'portrait_dof') return {txt: '🎯 หน้าชัดหลังเบลอ', cls: 'blur-bokeh'};
  if (bt === 'back_focus') return {txt: '🔄 หลังชัดหน้าเบลอ', cls: 'blur-warn'};
  if (bt === 'motion_blur') return {txt: '💨 สั่นไหว', cls: 'blur-warn'};
  if (bt === 'soft_blur') return {txt: '🌫 หลุดโฟกัส', cls: 'blur-warn'};
  return null;
}

function renderBlurFilterChips(counts, totalUnfiltered) {
  const wrap = document.getElementById('galBlurFilters');
  if (!wrap) return;
  const showCats = (activeCat === '4_Blurry_or_ClosedEyes' || activeCat === '1_Best_Picks');
  const defs = [
    {k: 'all', lbl: 'ทั้งหมด', cnt: totalUnfiltered || 0},
    {k: 'motion_blur', lbl: '💨 สั่นไหว', cnt: (counts && counts.motion_blur) || 0},
    {k: 'back_focus', lbl: '🔄 หลังชัดหน้าเบลอ', cnt: (counts && counts.back_focus) || 0},
    {k: 'soft_blur', lbl: '🌫 หลุดโฟกัส', cnt: (counts && counts.soft_blur) || 0},
    {k: 'bokeh', lbl: '✨ โบเก้', cnt: (counts && counts.bokeh) || 0},
    {k: 'portrait_dof', lbl: '🎯 หน้าชัดหลังเบลอ', cnt: (counts && counts.portrait_dof) || 0},
    {k: 'sharp', lbl: '✅ คมทั้งภาพ', cnt: (counts && counts.sharp) || 0},
  ];
  const nonZero = defs.filter(d => d.k !== 'all' && d.cnt > 0);
  if (!showCats || nonZero.length === 0) {
    wrap.style.display = 'none';
    return;
  }
  wrap.style.display = 'flex';
  wrap.innerHTML = '';
  defs.forEach(d => {
    if (d.k !== 'all' && d.cnt === 0) return;
    const b = document.createElement('button');
    b.className = 'chip' + (activeBlurFilter === d.k ? ' active' : '');
    b.innerHTML = `<span>${d.lbl}</span><span class="cnt">${d.cnt}</span>`;
    b.onclick = () => { activeBlurFilter = d.k; galPage = 1; loadGallery(); };
    wrap.appendChild(b);
  });
}

async function loadGallery() {
  const data = await api('/api/gallery?category=' + encodeURIComponent(activeCat)
    + '&page=' + galPage + '&page_size=60&blur_type=' + encodeURIComponent(activeBlurFilter));
  renderBlurFilterChips(data.blur_counts || {}, data.total_unfiltered != null ? data.total_unfiltered : data.total);
  galTotalPages = Math.max(1, Math.ceil((data.total || 0) / (data.page_size || 60)));
  if (galPage > galTotalPages) {
    galPage = galTotalPages;
    return loadGallery();
  }
  galItems = data.items || [];
  document.getElementById('galInfo').textContent = `${data.total} รูป • เลือกแล้ว ${data.checked_count} รูป`;
  const grid = document.getElementById('photoGrid');
  const empty = document.getElementById('galEmpty');
  const pager = document.getElementById('galPager');
  grid.innerHTML = '';
  empty.style.display = galItems.length ? 'none' : 'block';

  if (galTotalPages > 1) {
    pager.style.display = 'flex';
    document.getElementById('galPageInfo').textContent = `หน้า ${galPage} / ${galTotalPages} (ทั้งหมด ${data.total} รูป)`;
    document.getElementById('btnGalPrev').disabled = galPage <= 1;
    document.getElementById('btnGalNext').disabled = galPage >= galTotalPages;
  } else {
    pager.style.display = 'none';
  }

  let lastRenderedSetId = null;
  galItems.forEach((it, idx) => {
    // In Review Sets, insert a clear Set Recommendation Header before each set group
    if (activeCat === '2_Review_Sets' && it.set_id != null && it.set_id !== lastRenderedSetId) {
      lastRenderedSetId = it.set_id;
      const hdr = document.createElement('div');
      hdr.className = 'set-group-hdr';
      const bestTxt = it.best_in_set_name ? `⭐ ภาพแนะนำดีที่สุด: ${it.best_in_set_name}` : 'เปรียบเทียบภาพในชุด';
      hdr.innerHTML = `<span>📸 ชุดที่ #${it.set_id}${it.set_size ? ' (' + it.set_size + ' รูป)' : ''}</span><span style="color:#fde68a;">${bestTxt}</span>`;
      grid.appendChild(hdr);
    }

    const card = document.createElement('div');
    card.className = 'pcard' + (it.is_set_best ? ' is-best' : '') + (it.checked ? ' checked' : '');
    const thumbUrl = withPin('/api/thumb?size=300&path=' + encodeURIComponent(it.active_path));

    let badgeHtml = '';
    if ((activeCat === '1_Best_Picks' || activeCat === '2_Review_Sets') && it.star_rating > 0) {
      if (it.is_set_best) {
        badgeHtml = `<div class="pcard-badge best-one">⭐#1 ${renderStars(it.star_rating)}</div>`;
      } else {
        const rankTag = it.set_rank > 0 ? `#${it.set_rank} ` : '';
        badgeHtml = `<div class="pcard-badge stars">${rankTag}${renderStars(it.star_rating)}</div>`;
      }
    } else {
      const bb = shortBlurBadge(it.blur_type);
      if (bb) badgeHtml = `<div class="pcard-badge ${bb.cls}">${bb.txt}</div>`;
    }

    const metaExtra = (activeCat === '2_Review_Sets' || activeCat === '1_Best_Picks') && it.recommend_note
      ? it.recommend_note
      : `คม ${it.sharpness}`;
    card.innerHTML = `
      <img loading="lazy" src="${thumbUrl}" alt="">
      <div class="pcard-chk">${it.checked ? '✓' : ''}</div>
      ${badgeHtml}
      <div class="pcard-meta">${it.filename} • ${metaExtra}</div>
    `;
    card.querySelector('.pcard-chk').onclick = (ev) => {
      ev.stopPropagation();
      toggleItemCheck(it.key, !it.checked);
    };
    card.onclick = () => openZoom(idx);
    grid.appendChild(card);
  });

  galHasImported = !!data.has_imported;
  const bar = document.getElementById('galActionBar');
  document.getElementById('selSummary').textContent = `เลือกไว้ ${data.checked_count} รูป`;
  document.getElementById('selBytes').textContent = `ประหยัดพื้นที่ ${data.checked_bytes_fmt}`;
  const btnIos = document.getElementById('btnIosDelete');
  if (btnIos) btnIos.style.display = (isIOSClient || galHasImported) ? 'flex' : 'none';
  bar.classList.toggle('show', currentView === 'gallery' && data.checked_count > 0);
}

async function toggleItemCheck(key, checked) {
  await api('/api/gallery/select', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({category: activeCat, keys: [key], checked})
  });
  loadGallery();
}

async function selectAllGal(select) {
  await api('/api/gallery/select-all', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({category: activeCat, select})
  });
  loadGallery();
}

function stepGalPage(delta) {
  const next = Math.max(1, Math.min(galTotalPages, galPage + delta));
  if (next === galPage) return;
  galPage = next;
  loadGallery();
  window.scrollTo({top: 0, behavior: 'smooth'});
}

async function doGalAction(action) {
  if (bulkOpActive) {
    toast('กำลังลบไฟล์ชุดก่อนหน้าอยู่ กรุณารอสักครู่...');
    return;
  }
  if (action === 'delete') {
    const msg = galHasImported
      ? 'หมายเหตุ: ปุ่มนี้จะลบเฉพาะไฟล์สำเนาบนเครื่อง Android เท่านั้น (ถ้าต้องการลบรูปต้นฉบับออกจาก iPhone ให้กดปุ่ม "🍎 ลบออกจากไลบรารี iPhone" ด้านล่าง)\n\nยืนยันลบไฟล์สำเนาที่เลือกแบบถาวรหรือไม่?'
      : 'ยืนยันลบไฟล์ที่เลือกแบบถาวร? (ไม่สามารถกู้คืนได้)';
    if (!confirm(msg)) return;
  }
  const bTr = document.getElementById('btnGalTrash');
  const bDel = document.getElementById('btnGalDelete');
  if (bTr) bTr.disabled = true;
  if (bDel) bDel.disabled = true;
  try {
    const r = await api('/api/gallery/action', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({category: activeCat, action})
    });
    toast(r.message || 'ดำเนินการแล้ว');
    if (r && r.async) {
      bulkOpActive = true;
      pollStatus();
    } else {
      loadGallery();
      pollStatus();
    }
  } finally {
    if (!bulkOpActive) {
      if (bTr) bTr.disabled = false;
      if (bDel) bDel.disabled = false;
    }
  }
}

const DEFAULT_ICLOUD_SHORTCUT_URL = 'https://www.icloud.com/shortcuts/c5119f2f3482411c9b3508e022c21bbd';
const DEFAULT_ICLOUD_SEND_URL = 'https://www.icloud.com/shortcuts/39a2b6bb3bd443e9ade491544a149794';
let pendingIosSendReturn = false;

function refreshIosSendInstallUi() {
  const u = (localStorage.getItem('photoai_icloud_send_url') || DEFAULT_ICLOUD_SEND_URL).trim();
  const inp = document.getElementById('icloudSendUrlInput');
  const btn = document.getElementById('btnInstallSendShortcut');
  if (inp && !inp.value) inp.value = u;
  if (btn) {
    if (u) {
      btn.href = u;
      btn.style.display = 'inline-flex';
    } else {
      btn.style.display = 'none';
    }
  }
}

function saveIcloudSendUrl() {
  const v = ((document.getElementById('icloudSendUrlInput') || {}).value || '').trim();
  if (v && !v.startsWith('https://www.icloud.com/shortcuts/')) {
    toast('ลิงก์ต้องขึ้นต้นด้วย https://www.icloud.com/shortcuts/...');
    return;
  }
  localStorage.setItem('photoai_icloud_send_url', v);
  refreshIosSendInstallUi();
  toast(v ? 'บันทึกลิงก์ PhotoAI Send แล้ว!' : 'ล้างลิงก์แล้ว');
}

function openSavedSendShortcut(ev) {
  const u = ((document.getElementById('icloudSendUrlInput') || {}).value || localStorage.getItem('photoai_icloud_send_url') || DEFAULT_ICLOUD_SEND_URL).trim();
  const btn = document.getElementById('btnInstallSendShortcut');
  if (!u) {
    if (ev) ev.preventDefault();
    toast('ยังไม่ได้ตั้งลิงก์ iCloud ของ PhotoAI Send');
    return false;
  }
  if (btn) btn.href = u;
  return true;
}

function runIosSendShortcut() {
  const devEl = document.getElementById('uploadDeviceName');
  const device = ((devEl && devEl.value) ? devEl.value.trim() : '') || detectClientDeviceName();
  const now = new Date();
  const pad2 = n => String(n).padStart(2, '0');
  const batchFolder = `${pad2(now.getHours())}${pad2(now.getMinutes())}${pad2(now.getSeconds())}`;
  const origin = window.location.origin;
  let uploadBase = origin + '/api/external/upload?device=' + encodeURIComponent(device)
    + '&folder=' + encodeURIComponent(batchFolder);
  if (savedPin) {
    uploadBase += '&pin=' + encodeURIComponent(savedPin);
  }
  const wrap = document.getElementById('uploadProgressWrap');
  const fill = document.getElementById('uploadProgFill');
  const txt = document.getElementById('uploadStatusTxt');
  if (wrap) wrap.style.display = 'block';
  if (fill) fill.style.width = '35%';
  if (txt) txt.textContent = `กำลังเปิด PhotoAI Send (${device}/${batchFolder}) — เลือกรูปในแอปคำสั่งลัดแล้วรอส่งเสร็จ...`;
  pendingIosSendReturn = true;
  const scUrl = 'shortcuts://run-shortcut?name=' + encodeURIComponent('PhotoAI Send')
    + '&input=text&text=' + encodeURIComponent(uploadBase);
  toast('กำลังเปิดคำสั่งลัด "PhotoAI Send"...');
  const startedAt = Date.now();
  window.location.href = scUrl;
  setTimeout(() => {
    if (!document.hidden && (Date.now() - startedAt) < 2600) {
      const guide = document.getElementById('iosSendGuide');
      if (guide) guide.open = true;
      toast('หากยังไม่เปิดคำสั่งลัด กรุณาสร้าง/ติดตั้ง "PhotoAI Send" ตามคู่มือ 4 บล็อกด้านล่างครับ');
    }
  }, 1600);
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden && pendingIosSendReturn) {
    pendingIosSendReturn = false;
    const fill = document.getElementById('uploadProgFill');
    const txt = document.getElementById('uploadStatusTxt');
    if (fill) fill.style.width = '100%';
    if (txt) txt.textContent = 'กลับมาจาก PhotoAI Send แล้ว — กำลังอัปเดตรายการโฟลเดอร์...';
    loadExternalDrives();
    pollStatus();
    toast('🔄 อัปเดตรายการรูปที่รับจาก PhotoAI Send แล้ว!');
  }
});
refreshIosSendInstallUi();

async function openIosDeleteModal() {
  document.getElementById('iosDeleteModal').classList.add('open');
  const chk = document.getElementById('chkDelBothSides');
  if (chk) {
    chk.checked = localStorage.getItem('photoai_del_both_sides') === '1';
    onToggleDelBothSides();
  }
  const savedIcloud = localStorage.getItem('photoai_icloud_shortcut_url') || DEFAULT_ICLOUD_SHORTCUT_URL;
  const urlIn = document.getElementById('icloudShortcutUrlInput');
  if (urlIn) urlIn.value = savedIcloud;
  const linkBtn = document.getElementById('btnInstallIcloudShortcut');
  if (linkBtn) linkBtn.href = savedIcloud;
  applyIosSetupDoneUi();

  document.getElementById('iosDelCountTxt').textContent = 'กำลังดึงรายชื่อไฟล์ที่เลือกทั้งหมด...';
  document.getElementById('iosDelNamesBox').value = '';
  try {
    const data = await api('/api/gallery/checked?category=' + encodeURIComponent(activeCat));
    iosDeleteStems = data.stems || [];
    iosDeleteBatchIdx = 0;
    // Detect random UUID filenames generated by iOS/iPadOS Safari picker (cannot match Apple Photos Name)
    const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const hasUuid = iosDeleteStems.some(s => uuidRe.test(s));
    const warnEl = document.getElementById('iosUuidWarnBox');
    if (warnEl) warnEl.style.display = hasUuid ? 'block' : 'none';
    renderIosDeleteBatch();
  } catch (e) {
    document.getElementById('iosDelCountTxt').textContent = 'โหลดรายชื่อไม่สำเร็จ';
  }
}

function applyIosSetupDoneUi() {
  const done = localStorage.getItem('photoai_ios_setup_done') === '1';
  const box = document.getElementById('iosQuickInstallBox');
  const guide = document.getElementById('iosShortcutGuide');
  const btn = document.getElementById('btnIosSetupDone');
  if (box) box.style.display = done ? 'none' : 'block';
  if (guide) guide.open = false;
  if (btn) btn.textContent = done ? '⚙ แสดงปุ่มติดตั้ง' : '✓ ฉันติดตั้งไว้แล้ว';
}

function toggleIosSetupDone() {
  const cur = localStorage.getItem('photoai_ios_setup_done') === '1';
  localStorage.setItem('photoai_ios_setup_done', cur ? '0' : '1');
  applyIosSetupDoneUi();
}

function saveIcloudShortcutUrl() {
  const v = (document.getElementById('icloudShortcutUrlInput').value || '').trim();
  if (v && !v.startsWith('https://www.icloud.com/shortcuts/')) {
    toast('ลิงก์ต้องขึ้นต้นด้วย https://www.icloud.com/shortcuts/...');
    return;
  }
  const finalUrl = v || DEFAULT_ICLOUD_SHORTCUT_URL;
  localStorage.setItem('photoai_icloud_shortcut_url', finalUrl);
  const linkBtn = document.getElementById('btnInstallIcloudShortcut');
  if (linkBtn) linkBtn.href = finalUrl;
  toast(v ? 'บันทึกลิงก์ติดตั้ง 1 คลิกแล้ว!' : 'คืนค่าลิงก์เริ่มต้นแล้ว');
}

function openSavedIcloudShortcut(ev) {
  const v = ((document.getElementById('icloudShortcutUrlInput') || {}).value || localStorage.getItem('photoai_icloud_shortcut_url') || DEFAULT_ICLOUD_SHORTCUT_URL).trim();
  const linkBtn = document.getElementById('btnInstallIcloudShortcut');
  if (linkBtn) linkBtn.href = v;
  return true;
}

function onToggleDelBothSides() {
  const chk = document.getElementById('chkDelBothSides');
  const hint = document.getElementById('delBothSidesHint');
  const on = !!(chk && chk.checked);
  localStorage.setItem('photoai_del_both_sides', on ? '1' : '0');
  if (hint) {
    hint.textContent = on
      ? 'เปิด = ลบทั้ง 2 ฝั่ง (ลบสำเนาบน Android + สั่งลบต้นฉบับใน iPhone พร้อมกัน)'
      : 'ปิด = ลบเฉพาะใน iPhone (เก็บสำเนาบน Android ไว้เป็นแบ็กอัปก่อน)';
    hint.style.color = on ? '#fca5a5' : 'var(--muted)';
  }
}

function closeIosDeleteModal() {
  document.getElementById('iosDeleteModal').classList.remove('open');
}

function getIosCurrentBatch() {
  const start = iosDeleteBatchIdx * IOS_DELETE_BATCH_SIZE;
  return iosDeleteStems.slice(start, start + IOS_DELETE_BATCH_SIZE);
}

function renderIosDeleteBatch() {
  const total = iosDeleteStems.length;
  const totalBatches = Math.max(1, Math.ceil(total / IOS_DELETE_BATCH_SIZE));
  iosDeleteBatchIdx = Math.max(0, Math.min(totalBatches - 1, iosDeleteBatchIdx));
  const batch = getIosCurrentBatch();
  const startNo = iosDeleteBatchIdx * IOS_DELETE_BATCH_SIZE + 1;
  const endNo = startNo + batch.length - 1;
  document.getElementById('iosDelCountTxt').textContent = total
    ? `พร้อมลบใน iPhone: ${total} รูป` + (totalBatches > 1 ? ` (ชุดนี้ #${startNo}-${endNo})` : '')
    : 'ยังไม่ได้ติ๊กเลือกรูป';
  const wrap = document.getElementById('iosDelBatchWrap');
  wrap.style.display = totalBatches > 1 ? 'inline-flex' : 'none';
  document.getElementById('iosDelBatchTxt').textContent = `ชุด ${iosDeleteBatchIdx + 1}/${totalBatches}`;
  document.getElementById('iosDelNamesBox').value = batch.join('\n');
}

function stepIosBatch(delta) {
  iosDeleteBatchIdx += delta;
  renderIosDeleteBatch();
}

function copyIosDeleteList() {
  const txt = iosDeleteStems.join('\n');
  if (!txt) { toast('ไม่มีรายชื่อรูป'); return; }
  copyText(txt);
}

function runIosDeleteShortcut(testOneOnly = false) {
  const batch = testOneOnly ? iosDeleteStems.slice(0, 1) : getIosCurrentBatch();
  if (!batch.length) { toast('ยังไม่ได้เลือกรูป'); return; }
  const payload = batch.join('\n');
  fallbackCopyText(payload);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(payload).catch(() => {});
  }
  const delBoth = !testOneOnly && !!(document.getElementById('chkDelBothSides') && document.getElementById('chkDelBothSides').checked);
  if (delBoth) {
    const totalBatches = Math.ceil(iosDeleteStems.length / IOS_DELETE_BATCH_SIZE);
    const okMsg = totalBatches > 1
      ? `คุณเลือก "ลบทั้ง 2 ฝั่ง" แต่มีหลายชุด (${totalBatches} ชุด) — หากลบสำเนาบน Android ตอนนี้ ชุดที่เหลือจะหายจากรายการ\n\nยืนยันลบสำเนาบน Android ทั้งหมดพร้อมสั่งลบชุดนี้ใน iPhone หรือไม่?`
      : `ยืนยันลบทั้ง 2 ฝั่ง (ลบสำเนาบน Android + เปิดคำสั่งลัดลบ ${batch.length} รูปใน iPhone)?`;
    if (!confirm(okMsg)) return;
    const hdrs = {'Content-Type':'application/json'};
    if (savedPin) hdrs['X-App-Pin'] = savedPin;
    fetch('/api/gallery/action', {
      method: 'POST', headers: hdrs, keepalive: true,
      body: JSON.stringify({category: activeCat, action: 'delete'})
    }).then(() => { loadGallery(); pollStatus(); }).catch(() => {});
    setTimeout(() => { closeIosDeleteModal(); loadGallery(); pollStatus(); }, 900);
  }
  const url = 'shortcuts://run-shortcut?name=' + encodeURIComponent('PhotoAI Delete')
    + '&input=text&text=' + encodeURIComponent(payload);
  toast(testOneOnly
    ? `กำลังทดสอบลบรูปแรก (${batch[0]}) ใน PhotoAI Delete...`
    : `กำลังเปิดคำสั่งลัด PhotoAI Delete (${batch.length} รูป)...`);
  const startedAt = Date.now();
  window.location.href = url;
  // Helpful hint if user does NOT have Apple Shortcuts installed (page stayed visible)
  setTimeout(() => {
    if (!document.hidden && (Date.now() - startedAt) < 2600) {
      toast('หากไม่เปิดแอปคำสั่งลัด ให้กดปุ่ม "📱 โหลดแอป Shortcuts (ฟรี)" หรือติดตั้งคำสั่งลัดด้านล่างครับ');
    }
  }, 1600);
}

async function deleteAndroidCopiesToo() {
  if (!confirm('ยืนยันลบไฟล์สำเนาที่อัปโหลดมาบนเครื่อง Android ด้วยหรือไม่?')) return;
  const r = await api('/api/gallery/action', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({category: activeCat, action: 'delete'})
  });
  toast(r.message || 'ลบสำเนาบน Android แล้ว');
  closeIosDeleteModal();
  loadGallery();
  pollStatus();
}

function openZoom(idx) {
  if (!galItems.length) return;
  zoomIndex = Math.max(0, Math.min(idx, galItems.length - 1));
  renderZoom();
  document.getElementById('zoomModal').classList.add('open');
}
function closeZoom() { document.getElementById('zoomModal').classList.remove('open'); }
function stepZoom(delta) {
  if (!galItems.length) return;
  zoomIndex = (zoomIndex + delta + galItems.length) % galItems.length;
  renderZoom();
}
function renderZoom() {
  const it = galItems[zoomIndex];
  const starsTxt = it.star_rating > 0 ? ' • ' + renderStars(it.star_rating) : '';
  document.getElementById('zoomTitle').textContent = `${zoomIndex + 1}/${galItems.length} • ${it.filename}${starsTxt}`;
  const parts = [`คม ${it.sharpness}`];
  if (it.center_sharpness > 0 || it.border_sharpness > 0) {
    parts.push(`หน้า ${it.center_sharpness}/หลัง ${it.border_sharpness}`);
  }
  if (it.blur_type_label) parts.push(it.blur_type_label);
  if (it.recommend_note) parts.push(it.recommend_note);
  else if (it.reject_reason) parts.push(it.reject_reason);
  parts.push(`${it.width}×${it.height} • ${it.file_size_fmt}`);
  document.getElementById('zoomSub').textContent = parts.join(' • ');
  document.getElementById('zoomImg').src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(it.active_path));
  const btn = document.getElementById('zoomToggleBtn');
  btn.textContent = it.checked ? '✓ เลือกอยู่ (แตะเพื่อยกเลิก)' : 'ติ๊กเลือกรูปนี้';
  btn.className = 'btn ' + (it.checked ? 'btn-danger' : 'btn-amber');
}
async function toggleZoomCheck() {
  const it = galItems[zoomIndex];
  await toggleItemCheck(it.key, !it.checked);
  if (galItems[zoomIndex]) renderZoom();
}

async function loadTrash() {
  const data = await api('/api/trash');
  const s = data.summary;
  document.getElementById('trashSummaryTxt').textContent =
    s.item_count ? `${s.item_count} ไฟล์ (${s.total_bytes_fmt}) • เหลืออย่างน้อย ${s.min_days_remaining} วัน` : 'ถังขยะว่างเปล่า';
  document.getElementById('btnEmptyTrash').disabled = !s.item_count;
  const wrap = document.getElementById('trashList');
  if (!data.items.length) {
    wrap.innerHTML = '<div class="empty">ไม่มีรูปในถังขยะ 30 วัน</div>';
    return;
  }
  wrap.innerHTML = '';
  data.items.forEach(it => {
    const row = document.createElement('div');
    row.className = 'list-row';
    row.innerHTML = `
      <img class="list-thumb" src="${withPin('/api/thumb?size=160&path=' + encodeURIComponent(it.trash_path))}" alt="">
      <div class="list-body">
        <div class="list-title">${it.filename}</div>
        <div class="list-sub">${it.file_size_fmt} • เหลือ ${it.days_remaining} วัน</div>
        <div class="list-sub">${it.original_path}</div>
      </div>
      <button class="btn btn-green" style="padding:8px 11px;font-size:0.76rem;" onclick="restoreTrash(${it.trash_id})">กู้คืน</button>
    `;
    wrap.appendChild(row);
  });
}

async function restoreTrash(id) {
  const r = await api('/api/trash/restore', {
    method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({trash_ids:[id]})
  });
  toast(r.message || 'กู้คืนแล้ว');
  loadTrash();
  pollStatus();
}

async function emptyTrash() {
  if (!confirm('ยืนยันล้างถังขยะทั้งหมดแบบถาวร?')) return;
  const r = await api('/api/trash/empty', {method:'POST'});
  toast(r.message || 'ล้างถังขยะแล้ว');
  loadTrash();
  pollStatus();
}

async function loadHistory() {
  const q = document.getElementById('histSearch').value.trim();
  const data = await api('/api/history?q=' + encodeURIComponent(q));
  const wrap = document.getElementById('historyList');
  if (!data.sessions.length) {
    wrap.innerHTML = '<div class="empty">ยังไม่มีประวัติการสแกน</div>';
    return;
  }
  wrap.innerHTML = '';
  data.sessions.forEach(s => {
    const row = document.createElement('div');
    row.className = 'card';
    row.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
        <strong style="font-size:0.88rem;">#${s.session_id} • ${s.status}</strong>
        <span style="font-size:0.72rem;color:var(--muted);">${s.timestamp}</span>
      </div>
      <div style="font-size:0.78rem;color:#cbd5e1;word-break:break-all;">📁 ${s.input_folder}</div>
      <div style="font-size:0.74rem;color:var(--muted);margin-top:6px;">
        ทั้งหมด ${s.total_files} • Best ${s.best_count} • ชุด ${s.set_count} • ซ้ำ ${s.duplicate_count} • เบลอ ${s.blurry_count}
      </div>
      <div style="display:flex;gap:6px;margin-top:10px;">
        <button class="btn btn-green" style="flex:1;padding:9px 8px;font-size:0.76rem;" onclick="loadSessionById(${s.session_id}, false)">▶ โหลดมาทำต่อ</button>
        <button class="btn btn-soft" style="flex:1;padding:9px 8px;font-size:0.76rem;" onclick="loadSessionById(${s.session_id}, true)">🖼 เปิดแกลเลอรี</button>
        <button class="btn btn-danger" style="flex:0 0 auto;padding:9px 11px;font-size:0.76rem;" onclick="deleteHistorySession(${s.session_id})">🗑 ลบ</button>
      </div>
    `;
    wrap.appendChild(row);
  });
}

async function deleteHistorySession(sessionId) {
  if (!confirm(`ยืนยันลบประวัติการสแกน #${sessionId} ออกจากรายการหรือไม่? (ไม่ลบไฟล์รูปจริงในเครื่อง)`)) return;
  const r = await api('/api/history/delete', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({session_id: sessionId})
  });
  toast(r.message || 'ลบประวัติแล้ว');
  loadHistory();
  pollStatus();
}

async function clearAllHistory() {
  if (!confirm('ยืนยันล้างประวัติการสแกนทั้งหมดหรือไม่? (ไม่ลบไฟล์รูปจริงในเครื่อง)')) return;
  const r = await api('/api/history/delete', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({clear_all: true})
  });
  toast(r.message || 'ล้างประวัติทั้งหมดแล้ว');
  loadHistory();
  pollStatus();
}

async function openBrowser(path, targetField) {
  if (targetField) browserTargetField = targetField;
  const start = (path !== undefined && path !== null && path !== '')
    ? path
    : (document.getElementById(browserTargetField || 'inputDir').value.trim() || (isDesktopHost ? '__ROOT__' : '/storage/emulated/0'));
  const data = await api('/api/browse?path=' + encodeURIComponent(start));
  browserCurPath = data.path;
  const isRoot = data.path === '__ROOT__';
  const photoCnt = Number(data.photo_count || 0);
  const otherCnt = Number(data.other_files_count || 0);
  const samplePhotos = data.sample_photos || [];

  document.getElementById('browserPath').textContent = isRoot
    ? 'This PC — เลือกไดรฟ์หรือโฟลเดอร์ที่เก็บรูปภาพ'
    : (data.path + ` (พบ ${photoCnt.toLocaleString()} รูปในโฟลเดอร์นี้)`);

  const okBtn = document.getElementById('btnPickBrowserOk');
  if (okBtn) {
    okBtn.disabled = isRoot;
    okBtn.textContent = isRoot
      ? '✓ กรุณาเข้าโฟลเดอร์ก่อน'
      : (photoCnt > 0 ? `✓ ใช้โฟลเดอร์นี้ (${photoCnt.toLocaleString()} รูป)` : '✓ ใช้โฟลเดอร์นี้');
  }
  const winBtn = document.getElementById('btnNativeWinPick');
  if (winBtn) {
    const isLocal = ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname);
    winBtn.style.display = (isLocal && isDesktopHost) ? 'inline-flex' : 'none';
  }

  const list = document.getElementById('browserList');
  list.innerHTML = '';

  if (!isRoot && photoCnt > 0) {
    const banner = document.createElement('div');
    banner.className = 'browser-banner';
    banner.innerHTML = `<span>✅ พบ ${photoCnt.toLocaleString()} รูปภาพในโฟลเดอร์นี้ — กดปุ่ม "✓ ใช้โฟลเดอร์นี้" เพื่อเริ่มสแกนได้ทันที</span>`;
    list.appendChild(banner);
  }

  // Section 1: Drives / Subfolders
  if (data.subdirs && data.subdirs.length) {
    const sec1 = document.createElement('div');
    sec1.className = 'browser-sec-title';
    sec1.textContent = isRoot
      ? `💾 ไดรฟ์และโฟลเดอร์ด่วน (${data.subdirs.length})`
      : `📁 โฟลเดอร์ย่อย (${data.subdirs.length})`;
    list.appendChild(sec1);

    const dirGrid = document.createElement('div');
    dirGrid.className = 'browser-dirs';
    data.subdirs.forEach(d => {
      const row = document.createElement('div');
      row.className = 'list-row';
      row.style.cursor = 'pointer';
      const ico = d.icon || '📁';
      const subTxt = d.sub ? `<div class="list-sub"></div>` : '';
      row.innerHTML = `<span style="font-size:1.35rem;">${ico}</span><div class="list-body"><div class="list-title"></div>${subTxt}</div><span style="color:var(--muted);font-weight:700;">›</span>`;
      row.querySelector('.list-title').textContent = d.name;
      if (d.sub) row.querySelector('.list-sub').textContent = d.sub;
      row.onclick = () => openBrowser(d.path, browserTargetField);
      dirGrid.appendChild(row);
    });
    list.appendChild(dirGrid);
  }

  // Section 2: Live Photo Thumbnails inside this folder!
  if (!isRoot && samplePhotos.length) {
    const sec2 = document.createElement('div');
    sec2.className = 'browser-sec-title';
    sec2.textContent = `🖼 ตัวอย่างรูปภาพในโฟลเดอร์นี้ (แสดง ${samplePhotos.length} จาก ${photoCnt.toLocaleString()} รูป)`;
    list.appendChild(sec2);

    const pgrid = document.createElement('div');
    pgrid.className = 'browser-preview-grid';
    samplePhotos.forEach(ph => {
      const card = document.createElement('div');
      card.className = 'bthumb';
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.src = withPin('/api/thumb?size=180&path=' + encodeURIComponent(ph.path));
      img.alt = ph.name;
      const lbl = document.createElement('div');
      lbl.className = 'bthumb-lbl';
      lbl.textContent = ph.name;
      card.appendChild(img);
      card.appendChild(lbl);
      pgrid.appendChild(card);
    });
    if (photoCnt > samplePhotos.length) {
      const more = document.createElement('div');
      more.className = 'bthumb-more';
      more.textContent = `+ อีก ${(photoCnt - samplePhotos.length).toLocaleString()} รูป`;
      pgrid.appendChild(more);
    }
    list.appendChild(pgrid);
  } else if (!isRoot && (!data.subdirs || !data.subdirs.length)) {
    const emp = document.createElement('div');
    emp.className = 'empty';
    emp.textContent = otherCnt > 0
      ? `ไม่พบไฟล์รูปภาพที่รองรับในโฟลเดอร์นี้ (มีไฟล์ชนิดอื่น ${otherCnt.toLocaleString()} ไฟล์)`
      : 'โฟลเดอร์นี้ว่างเปล่า (ไม่มีรูปภาพหรือโฟลเดอร์ย่อย)';
    list.appendChild(emp);
  }

  document.getElementById('browserModal').classList.add('open');
}
function closeBrowser() { document.getElementById('browserModal').classList.remove('open'); }
function browseUp() {
  const raw = (browserCurPath || '').trim();
  if (!raw || raw === '__ROOT__') return;
  const isWin = raw.includes('\\') || /^[A-Za-z]:/.test(raw);
  if (isWin) {
    const trimmed = raw.replace(/\\+$/, '');
    if (/^[A-Za-z]:$/.test(trimmed)) {
      openBrowser('__ROOT__', browserTargetField);
      return;
    }
    const idx = trimmed.lastIndexOf('\\');
    if (idx > 2) openBrowser(trimmed.slice(0, idx), browserTargetField);
    else if (idx === 2) openBrowser(trimmed.slice(0, 3), browserTargetField);
    else openBrowser('__ROOT__', browserTargetField);
    return;
  }
  const p = raw.replace(/\/+$/, '');
  const idx = p.lastIndexOf('/');
  if (idx > 0) openBrowser(p.slice(0, idx), browserTargetField);
}
function pickBrowserFolder() {
  if (!browserCurPath || browserCurPath === '__ROOT__') {
    toast('กรุณาเข้าไปในไดรฟ์หรือโฟลเดอร์ที่ต้องการก่อน');
    return;
  }
  const fieldId = browserTargetField || 'inputDir';
  document.getElementById(fieldId).value = browserCurPath;
  closeBrowser();
  if (fieldId === 'inputDir') {
    clearActiveFolderChips();
    checkFolderResume();
  }
  toast('เลือกโฟลเดอร์แล้ว');
}

document.addEventListener('keydown', (ev) => {
  const zoomOpen = document.getElementById('zoomModal').classList.contains('open');
  if (zoomOpen) {
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); stepZoom(-1); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); stepZoom(1); }
    else if (ev.key === ' ' && document.activeElement.tagName !== 'BUTTON') { ev.preventDefault(); toggleZoomCheck(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); closeZoom(); }
    return;
  }
  if (ev.key === 'Escape') {
    ['browserModal', 'installModal', 'iosDeleteModal', 'updateAlertModal'].forEach(id => {
      const m = document.getElementById(id);
      if (m) m.classList.remove('open');
    });
  }
});

init();
</script>
</body>
</html>
""".replace("__CATEGORIES_JSON__", json.dumps(CATEGORY_META, ensure_ascii=False))


_native_dialog_lock = threading.Lock()


def _pick_folder_native(
    initial_dir: str = "",
    title: str = "เลือกโฟลเดอร์รูปภาพ — PhotoOrganizerAI",
    use_parent: bool = True,
    must_exist: bool = True,
) -> Optional[str]:
    """Open native OS folder picker dialog on desktop (Windows/macOS)."""
    with _native_dialog_lock:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            try:
                root.lift()
                root.attributes("-topmost", True)
                root.focus_force()
            except Exception:
                pass

            kwargs: dict[str, Any] = {
                "parent": root,
                "title": title,
                "mustexist": bool(must_exist),
            }
            if initial_dir:
                p = Path(initial_dir)
                if p.is_dir():
                    target = p.parent if (use_parent and p.parent != p and p.parent.is_dir()) else p
                    kwargs["initialdir"] = str(target)
                elif p.parent.is_dir():
                    kwargs["initialdir"] = str(p.parent)

            picked = filedialog.askdirectory(**kwargs)
            root.destroy()
            return os.path.normpath(str(Path(picked))) if picked else ""
        except Exception:
            return None


def _open_folder_native(folder_path: str) -> tuple[bool, str]:
    """Open a folder in Windows Explorer / macOS Finder."""
    p = Path(folder_path) if folder_path else Path.home()
    if not p.exists():
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, f"ไม่พบโฟลเดอร์: {exc}"
    try:
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True, f"เปิดโฟลเดอร์ {p.name} แล้ว"
    except Exception as exc:
        return False, f"ไม่สามารถเปิดโฟลเดอร์ได้: {exc}"


def make_handler(state: MobileAppState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, obj: Any, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200, cache_control: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/" or path == "/index.html":
                self._send_bytes(MOBILE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/manifest.json":
                self._send_bytes(MANIFEST_JSON.encode("utf-8"), "application/manifest+json; charset=utf-8")
                return
            if path == "/icon.svg":
                self._send_bytes(ICON_SVG.encode("utf-8"), "image/svg+xml")
                return
            if path == "/apple-touch-icon.png":
                icon_candidates = [
                    config.BASE_DIR / "android-app" / "assets" / "apple-touch-icon.png",
                    config.RESOURCE_DIR / "android-app" / "assets" / "apple-touch-icon.png",
                ]
                icon_file = next((c for c in icon_candidates if c.is_file()), None)
                if icon_file is not None:
                    self._send_bytes(icon_file.read_bytes(), "image/png", cache_control="public, max-age=86400")
                else:
                    self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            if path == "/api/health":
                self._send_json({"ok": True, "service": "PhotoOrganizerAI-Mobile"})
                return
            if path == "/api/quick-folders":
                self._send_json({
                    "folders": _discover_quick_folders(),
                    "default_output_dir": _default_output_dir(),
                    "is_desktop": state.is_desktop,
                })
                return
            if path == "/api/browse":
                req_path = unquote(qs.get("path", ["__ROOT__" if os.name == "nt" else "/storage/emulated/0"])[0])
                if os.name == "nt" and req_path == "__ROOT__":
                    subdirs: list[dict[str, str]] = []
                    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                        dp = Path(f"{letter}:\\")
                        if dp.exists():
                            sub_info = ""
                            try:
                                u = shutil.disk_usage(dp)
                                sub_info = f"ว่าง {format_bytes(u.free)} / {format_bytes(u.total)}"
                            except OSError:
                                pass
                            subdirs.append({"name": f"Local Disk ({letter}:)", "path": str(dp), "icon": "💾", "sub": sub_info})
                    for qname in ("Pictures", "Downloads", "Desktop", "Documents"):
                        for cand in (Path.home() / qname, Path.home() / "OneDrive" / qname):
                            if cand.is_dir():
                                qcnt = _count_images_quick(cand, 0, max_depth=1)
                                subdirs.append({"name": qname, "path": str(cand), "icon": "📂", "sub": f"{qcnt:,} รูป"})
                                break
                    self._send_json({"path": "__ROOT__", "subdirs": subdirs, "photo_count": 0, "sample_photos": [], "other_files_count": 0})
                    return
                p = Path(req_path)
                if not p.exists() or not p.is_dir():
                    if os.name == "nt":
                        subdirs = []
                        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                            dp = Path(f"{letter}:\\")
                            if dp.exists():
                                subdirs.append({"name": f"Local Disk ({letter}:)", "path": str(dp), "icon": "💾"})
                        self._send_json({"path": "__ROOT__", "subdirs": subdirs, "photo_count": 0, "sample_photos": [], "other_files_count": 0})
                        return
                    p = Path("/storage/emulated/0") if Path("/storage/emulated/0").exists() else Path.home()
                subdirs = []
                sample_photos: list[dict[str, str]] = []
                photo_count = 0
                other_files_count = 0
                try:
                    for entry in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                        if entry.name.startswith("."):
                            continue
                        if entry.is_dir():
                            subdirs.append({"name": entry.name, "path": str(entry)})
                        elif entry.is_file():
                            if entry.suffix.lower() in config.SUPPORTED_EXTENSIONS:
                                photo_count += 1
                                if len(sample_photos) < 24:
                                    sample_photos.append({"name": entry.name, "path": str(entry)})
                            else:
                                other_files_count += 1
                except OSError:
                    pass
                self._send_json({
                    "path": str(p),
                    "subdirs": subdirs,
                    "photo_count": photo_count,
                    "sample_photos": sample_photos,
                    "other_files_count": other_files_count,
                })
                return
            if path == "/api/status":
                state.last_heartbeat = time.time()
                state.client_connected = True
                self._send_json(state.get_status_payload())
                return
            if path == "/api/resume":
                req_dir = unquote(qs.get("input_dir", [""])[0])
                self._send_json(state.get_resume_payload(req_dir))
                return
            if path == "/api/gallery":
                cat = qs.get("category", [config.FOLDER_BLURRY_OR_CLOSED_EYES])[0]
                page = int(qs.get("page", ["1"])[0])
                page_size = int(qs.get("page_size", ["60"])[0])
                blur_type = qs.get("blur_type", ["all"])[0]
                self._send_json(state.get_gallery_payload(cat, page=page, page_size=page_size, blur_type=blur_type))
                return
            if path == "/api/gallery/checked":
                cat = qs.get("category", [config.FOLDER_BLURRY_OR_CLOSED_EYES])[0]
                self._send_json(state.get_checked_filenames_payload(cat))
                return
            if path == "/api/trash":
                self._send_json(state.get_trash_payload())
                return
            if path == "/api/history":
                q = qs.get("q", [""])[0]
                sid_raw = qs.get("session_id", [""])[0]
                sid = int(sid_raw) if sid_raw.isdigit() else None
                cat = qs.get("category", ["ALL"])[0]
                self._send_json(state.get_history_payload(query=q, session_id=sid, category=cat))
                return
            if path == "/api/thumb":
                fp = unquote(qs.get("path", [""])[0])
                size = max(80, min(1600, int(qs.get("size", ["320"])[0])))
                data = state.get_thumbnail_bytes(fp, size=size)
                if data is None:
                    self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(data, "image/jpeg", cache_control="private, max-age=300")
                return
            if path == "/api/download":
                fp = unquote(qs.get("path", [""])[0])
                p = Path(fp)
                if not p.is_file():
                    self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                data = p.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/download-apk":
                apk_candidates = [
                    config.BASE_DIR / "android-app" / "dist" / "PhotoOrganizerAI.apk",
                    Path("/storage/emulated/0/Download/PhotoOrganizerAI.apk"),
                ]
                apk_file = next((c for c in apk_candidates if c.is_file()), None)
                if apk_file is None:
                    self._send_json({"error": "APK not built yet"}, status=HTTPStatus.NOT_FOUND)
                    return
                data = apk_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.android.package-archive")
                self.send_header("Content-Disposition", 'attachment; filename="PhotoOrganizerAI.apk"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/update-manifest":
                mf_candidates = [
                    config.BASE_DIR / "update.json",
                    config.RESOURCE_DIR / "update.json",
                ]
                mf_file = next((c for c in mf_candidates if c.is_file()), None)
                if mf_file is not None:
                    self._send_bytes(mf_file.read_bytes(), "application/json; charset=utf-8")
                else:
                    self._send_json({
                        "versionCode": config.APP_VERSION_CODE,
                        "versionName": config.APP_VERSION_NAME,
                        "downloadUrl": config.UPDATE_REPO_URL,
                        "notes": f"PhotoOrganizerAI v{config.APP_VERSION_NAME}",
                    })
                return
            if path == "/api/update/status":
                self._send_json(state.get_update_status())
                return
            if path == "/api/external/drives":
                self._send_json({"drives": _discover_external_drives(state.session_imported_paths), "has_android_saf": False})
                return
            if path == "/api/external/connect-info":
                self._send_json(state.get_connect_info())
                return
            if path == "/api/external/wifi-peers":
                self._send_json({"peers": []})
                return
            if path == "/api/external/bt-status":
                self._send_json({"supported": False, "enabled": False, "server_running": False, "devices": [], "received_folders": []})
                return
            if path == "/api/external/qr.svg":
                svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#fff"/><text x="50" y="54" text-anchor="middle" font-size="10" fill="#0f172a">QR in APK</text></svg>'
                self._send_bytes(svg.encode("utf-8"), "image/svg+xml; charset=utf-8")
                return

            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/api/external/upload":
                qs = parse_qs(parsed.query)
                device = unquote(qs.get("device", ["External"])[0])
                folder = unquote(qs.get("folder", [""])[0])
                filename = unquote(qs.get("filename", ["photo.jpg"])[0])
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0 or length > 80 * 1024 * 1024:
                    self._send_json({"ok": False, "message": "ขนาดไฟล์ไม่ถูกต้อง"}, status=400)
                    return
                raw = self.rfile.read(length)
                res = state.save_uploaded_photo(device, folder, filename, raw)
                self._send_json(res)
                return

            body = self._read_json()

            if path == "/api/external/lan-toggle":
                state.lan_enabled = bool(body.get("enabled", False))
                self._send_json({
                    "ok": True,
                    "lan_enabled": state.lan_enabled,
                    "message": "เปิดรับเชื่อมต่อ LAN/Tailscale แล้ว" if state.lan_enabled else "ปิดรับเชื่อมต่อแล้ว",
                })
                return
            if path == "/api/external/webdav-pull":
                res = state.pull_from_remote_http(
                    str(body.get("url", "")),
                    str(body.get("username", "")),
                    str(body.get("password", "")),
                    str(body.get("device_name", "PC_Mac")),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/scan/start":
                ok, msg = state.start_scan(body)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return
            if path == "/api/scan/pause":
                state.pause_scan()
                self._send_json({"ok": True})
                return
            if path == "/api/scan/resume":
                state.resume_scan()
                self._send_json({"ok": True})
                return
            if path == "/api/scan/stop":
                state.stop_scan()
                self._send_json({"ok": True})
                return
            if path == "/api/scan/rescan":
                ok, msg = state.rescan(body)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return
            if path == "/api/cache/clear":
                ok, msg, deleted = state.clear_cache(body.get("input_dir"))
                self._send_json({"ok": ok, "message": msg, "deleted": deleted}, status=200 if ok else 400)
                return
            if path == "/api/history/load":
                sid = int(body.get("session_id", 0))
                res = state.load_session_into_workspace(sid)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/gallery/select":
                res = state.toggle_selection(
                    str(body.get("category", "")),
                    list(body.get("keys", [])),
                    bool(body.get("checked", True)),
                )
                self._send_json(res)
                return
            if path == "/api/gallery/select-all":
                res = state.select_all_category(
                    str(body.get("category", "")),
                    bool(body.get("select", True)),
                )
                self._send_json(res)
                return
            if path == "/api/gallery/action":
                res = state.perform_gallery_action(
                    str(body.get("category", "")),
                    str(body.get("action", "")),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/organize/finalize":
                res = state.finalize_output_to_source()
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/external/clear-imports":
                res = state.clear_imported_folder(str(body.get("path", "")))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/external/dismiss-import":
                res = state.dismiss_session_import(str(body.get("path", "")))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/history/delete":
                res = state.delete_history_session(
                    session_id=int(body.get("session_id", -1)),
                    clear_all=bool(body.get("clear_all", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/trash/restore":
                ids = [int(x) for x in body.get("trash_ids", [])]
                res = state.trash_manager.restore_items(ids)
                self._send_json({
                    "ok": True,
                    "succeeded": res.succeeded_count,
                    "message": f"กู้คืนสำเร็จ {res.succeeded_count} ไฟล์",
                })
                return
            if path == "/api/trash/empty":
                res = state.trash_manager.empty_trash()
                self._send_json({
                    "ok": True,
                    "succeeded": res.succeeded_count,
                    "message": f"ล้างถังขยะแล้ว {res.succeeded_count} ไฟล์ ({format_bytes(res.bytes_affected)})",
                })
                return
            if path == "/api/native/pick-folder":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "supported": False, "message": "Native picker available on local desktop only"}, status=403)
                    return
                picked = _pick_folder_native(
                    initial_dir=str(body.get("initial_dir", "") or ""),
                    title=str(body.get("title", "เลือกโฟลเดอร์ — PhotoOrganizerAI") or "เลือกโฟลเดอร์ — PhotoOrganizerAI"),
                    use_parent=bool(body.get("use_parent", True)),
                    must_exist=bool(body.get("must_exist", True)),
                )
                if picked is None:
                    self._send_json({"ok": False, "supported": False})
                else:
                    self._send_json({"ok": True, "supported": True, "path": picked, "cancelled": picked == ""})
                return
            if path == "/api/native/open-folder":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "message": "Local desktop only"}, status=403)
                    return
                ok, msg = _open_folder_native(str(body.get("path", "") or ""))
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return
            if path == "/api/update/check":
                res = state.check_for_updates(str(body.get("source_url", "") or ""))
                self._send_json(res, status=200)
                return
            if path == "/api/update/settings":
                res = state.save_update_settings(body)
                self._send_json(res, status=200)
                return
            if path == "/api/update/install":
                res = state.trigger_update_action()
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/app/shutdown":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "message": "Local desktop only"}, status=403)
                    return
                self._send_json({"ok": True, "message": "กำลังปิดโปรแกรม..."})
                cb = state.shutdown_callback
                if callable(cb):
                    threading.Thread(target=cb, daemon=True).start()
                return

            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    return Handler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    cache_db_path: Path | str = config.CACHE_DB_PATH,
    trash_dir: Path | str = config.TRASH_DIR,
) -> tuple[ThreadingHTTPServer, MobileAppState]:
    state = MobileAppState(cache_db_path=cache_db_path, trash_dir=trash_dir)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    return server, state


def main() -> None:
    parser = argparse.ArgumentParser(description="PhotoOrganizerAI Mobile Web App")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default 8080)")
    args = parser.parse_args()

    server, _ = create_server(host=args.host, port=args.port)
    print(f"PhotoOrganizerAI Mobile App listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
