
from __future__ import annotations

import asyncio
import hashlib
import random
import tempfile
from collections import OrderedDict as _OrderedDict
import threading as _threading

# --- Neural TTS (edge-tts) with multi-language VOICE_MAP & cache ---
VOICE_MAP: dict[str, dict[str, str]] = {
    "th": {"female": "th-TH-PremwadeeNeural", "male": "th-TH-NiwatNeural"},
    "en": {"female": "en-US-AriaNeural", "male": "en-US-GuyNeural"},
    "zh": {"female": "zh-CN-XiaoxiaoNeural", "male": "zh-CN-YunxiNeural"},
    "ja": {"female": "ja-JP-NanamiNeural", "male": "ja-JP-KeitaNeural"},
    "ko": {"female": "ko-KR-SunHiNeural", "male": "ko-KR-InJoonNeural"},
    "es": {"female": "es-ES-ElviraNeural", "male": "es-ES-AlvaroNeural"},
    "fr": {"female": "fr-FR-DeniseNeural", "male": "fr-FR-HenriNeural"},
    "de": {"female": "de-DE-KatjaNeural", "male": "de-DE-ConradNeural"},
}
_TTS_CACHE_MAX = 128
_TTS_CACHE: _OrderedDict[str, bytes] = _OrderedDict()
_TTS_CACHE_LOCK = _threading.Lock()


def _resolve_tts_voice(lang: str = "th", gender: str = "female") -> tuple[str, str]:
    lang_code = str(lang or "th").strip().lower().split("-")[0].split("_")[0]
    if lang_code not in VOICE_MAP:
        lang_code = "en"
    g = "male" if str(gender or "female").strip().lower() == "male" else "female"
    return lang_code, VOICE_MAP[lang_code][g]


def _tts_cache_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "photoai_tts_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _generate_edge_tts_mp3(
    text: str,
    gender: str = "female",
    lang: str = "th",
    timeout: float = 4.5,
) -> bytes:
    lang_code, voice = _resolve_tts_voice(lang=lang, gender=gender)
    clean_text = str(text or "").strip()
    if lang_code == "th":
        # แก้การออกเสียง "ผู้หญิง"/"ผู้ชาย" ที่บางครั้งเพี้ยนเป็น "พ่อ"
        clean_text = (
            clean_text.replace("ผู้หญิง", "ผู้ หญิง")
            .replace("ผู้ชาย", "ผู้ ชาย")
            .replace("เลขาหญิง", "เลขาหญิง")
            .replace("เลขาชาย", "เลขาชาย")
        )
    if not clean_text:
        return b""

    cache_key = hashlib.sha256(f"{voice}:{clean_text}".encode("utf-8")).hexdigest()[:32]
    with _TTS_CACHE_LOCK:
        cached = _TTS_CACHE.get(cache_key)
        if cached:
            _TTS_CACHE.move_to_end(cache_key)
            return cached

    disk_path = _tts_cache_dir() / f"{cache_key}.mp3"
    if disk_path.is_file():
        try:
            disk_bytes = disk_path.read_bytes()
            if disk_bytes:
                with _TTS_CACHE_LOCK:
                    _TTS_CACHE[cache_key] = disk_bytes
                    if len(_TTS_CACHE) > _TTS_CACHE_MAX:
                        _TTS_CACHE.popitem(last=False)
                return disk_bytes
        except OSError:
            pass

    import edge_tts

    async def _run() -> bytes:
        comm = edge_tts.Communicate(clean_text, voice)
        data = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                data.extend(chunk["data"])
        return bytes(data)

    async def _run_with_timeout() -> bytes:
        return await asyncio.wait_for(_run(), timeout=timeout)

    mp3_bytes = asyncio.run(_run_with_timeout())
    if mp3_bytes:
        with _TTS_CACHE_LOCK:
            _TTS_CACHE[cache_key] = mp3_bytes
            _TTS_CACHE.move_to_end(cache_key)
            while len(_TTS_CACHE) > _TTS_CACHE_MAX:
                _TTS_CACHE.popitem(last=False)
        try:
            disk_path.write_bytes(mp3_bytes)
        except OSError:
            pass
    return mp3_bytes


def _load_external_locales(locales_dir: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Load optional plugin language packs from locales/*.json to merge into UI_I18N."""
    merged: dict[str, dict[str, Any]] = {}
    candidates: list[Path] = []
    if locales_dir is not None:
        candidates.append(Path(locales_dir))
    else:
        for base in (config.BASE_DIR, config.RESOURCE_DIR, Path(__file__).resolve().parent):
            p = Path(base) / "locales"
            if p not in candidates:
                candidates.append(p)
    for folder in candidates:
        if not folder.is_dir():
            continue
        for json_file in sorted(folder.glob("*.json")):
            code = json_file.stem.strip().lower()
            if not code or code.startswith("guide_"):
                continue
            try:
                raw = json.loads(json_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged.setdefault(code, {}).update(raw)
            except Exception:
                continue
    return merged


def _render_mobile_html(session_token: str = "") -> str:
    ext_locales = _load_external_locales()
    payload = json.dumps(ext_locales, ensure_ascii=False).replace("</", "<\\/")
    rendered = MOBILE_HTML.replace("/*__EXTERNAL_LOCALES_JSON__*/ {}", payload)
    if session_token:
        import html as _html
        meta = f'<meta name="poai-session-token" content="{_html.escape(session_token, quote=True)}">'
        rendered = rendered.replace("</head>", f"{meta}\n</head>", 1)
    return rendered

"""PhotoOrganizerAI Mobile-First Web App (PWA-style UI for Android & Desktop Browsers).

Runs a lightweight local HTTP server backed directly by PhotoPipeline,
CacheManager, and TrashManager — no external web framework required.
"""


import argparse
import base64
import importlib.util
import io
import json
import mimetypes
import os
import platform
import queue
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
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
from core.cloud_manager import CLOUD_PROVIDERS, CloudStorageManager
from core.file_manager import normalize_grouping_mode
from core.i18n import t
from core.image_loader import LIVE_PHOTO_VIDEO_EXTENSIONS, open_pil_image
from core.models import PhotoRecord, PipelineResult, TaskSelection
from core.blur_detector import BLUR_TYPE_LABELS, format_blur_metrics_tooltip
from core.pipeline import PhotoPipeline
from core.secretary_search import SecretarySearchEngine
from core.smart_organizer import (
    build_finalize_plan,
    clear_organize_transaction,
    execute_finalize_plan,
    load_last_organize_transaction,
    save_organize_transaction,
    undo_organize_transaction,
)
from core.platform_utils import (
    detect_platform_info,
    match_release_asset_from_list,
    normalize_arch as _normalize_cpu_arch,
    normalize_os as _normalize_os_name,
    resolve_platform_key,
)
from core.windows_updater import write_and_launch_windows_updater
from core.scanner import is_excluded_video_file, is_supported_image_file, is_video_mime
from core.security import (
    MAX_IMAGE_FILE_BYTES,
    SECURITY_HTTP_HEADERS,
    SecurityPolicyError,
    build_strict_ssl_context,
    redact_secrets,
    safe_join_within,
    sanitize_filename,
    secure_urlopen,
    validate_image_bytes,
    verify_sha256,
)
from core.set_grouper import SigLIPSetGrouper
from core.trash_manager import (
    TrashManager,
    estimate_records_total_bytes,
    estimate_storage_saved,
    format_bytes,
    safe_restore_move,
)
from core.user_guide import (
    GUIDE_SYNONYMS,
    SECRETARY_GUIDE_SCRIPTS,
    get_guide_content,
    get_guide_topbar_labels,
    search_guide,
)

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
    cur_name: Optional[str] = None,
    cur_code: Optional[int] = None,
) -> bool:
    if cur_name is None:
        cur_name = config.APP_VERSION_NAME
    if cur_code is None:
        cur_code = config.APP_VERSION_CODE
    lv = _parse_semver(latest_name)
    cv = _parse_semver(cur_name)
    max_len = max(len(lv), len(cv))
    lv_pad = lv + (0,) * (max_len - len(lv))
    cv_pad = cv + (0,) * (max_len - len(cv))
    if lv_pad != cv_pad:
        return lv_pad > cv_pad
    return int(latest_code or 0) > int(cur_code or 0)


def _needs_reinstall_for_update(
    cur_code: int,
    requires_reinstall: bool,
    min_compatible_code: int,
    remote_code: int = 0,
) -> bool:
    """Return True if the installed versionCode uses a legacy signing key and must uninstall once."""
    cur = int(cur_code or 0)
    min_compat = int(min_compatible_code or 0)
    rem = int(remote_code or 0)
    if min_compat > 0:
        return cur > 0 and cur < min_compat
    if requires_reinstall:
        return rem <= 0 or (cur > 0 and cur < rem)
    return False


def _build_ssl_context() -> ssl.SSLContext:
    ca_file = os.environ.get("SSL_CERT_FILE") or "/data/user/0/com.agy/files/usr/etc/tls/cert.pem"
    if ca_file and os.path.isfile(ca_file):
        return ssl.create_default_context(cafile=ca_file)
    return ssl.create_default_context()


def _detect_host_platform() -> str:
    return str(detect_platform_info()["os"])


def _detect_host_arch() -> str:
    return str(detect_platform_info()["arch"])


def _detect_windows_os_arch() -> str:
    """Detect the true Windows OS architecture ('64bit' or '32bit') even when running a 32-bit binary under WOW64."""
    if os.name != "nt":
        return config.ARCH_BITS
    env_arch = ""
    for env_key in ("PROCESSOR_ARCHITEW6432", "PROCESSOR_ARCHITECTURE"):
        env_arch = _normalize_cpu_arch(str(os.environ.get(env_key, "") or ""))
        if env_arch:
            break
    mach = "" if env_arch else str(platform.machine() or "")
    return str(detect_platform_info(os_name=os.name, machine=mach, env=os.environ)["arch_bits"])


def _normalize_arch_bits(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return ""
    if val in ("64", "64bit", "x64", "amd64", "win64", "arm64", "x86_64"):
        return "64bit"
    if val in ("32", "32bit", "x86", "i386", "i686", "win32"):
        return "32bit"
    return ""


def _detect_client_arch_from_ua(
    user_agent: str = "",
    explicit_arch: str = "",
    fallback_arch: str = "",
) -> str:
    """Detect client Windows architecture ('64bit' or '32bit') from explicit hint or User-Agent."""
    norm_exp = _normalize_arch_bits(explicit_arch)
    if norm_exp:
        return norm_exp
    ua = str(user_agent or "").lower()
    if ua:
        if any(tok in ua for tok in ("win64", "x64", "wow64", "amd64", "arm64", "x86_64")):
            return "64bit"
        if "windows" in ua or "win32" in ua:
            return "32bit"
    return _normalize_arch_bits(fallback_arch) or _detect_windows_os_arch()


def _normalize_platform_name(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return ""
    if val in ("windows", "win", "win32", "win64", "nt"):
        return "windows"
    if val in ("android", "apk"):
        return "android"
    if val in ("macos", "mac", "darwin", "osx", "os x"):
        return "macos"
    if val in ("ios", "iphone", "ipad", "ipados", "ipod"):
        return "ios"
    if val in ("linux", "unix"):
        return "linux"
    return ""


def _detect_client_platform_from_ua(
    user_agent: str = "",
    explicit_platform: str = "",
    fallback_host: str = "",
) -> str:
    """Detect client OS from explicit hint or HTTP User-Agent (works across Tailscale/LAN)."""
    norm_explicit = _normalize_platform_name(explicit_platform)
    if norm_explicit:
        return norm_explicit
    ua = str(user_agent or "").lower()
    if ua:
        if "android" in ua:
            return "android"
        if any(tok in ua for tok in ("iphone", "ipad", "ipod", "cpu os", "cpu iphone os")):
            return "ios"
        if any(tok in ua for tok in ("windows", "win64", "win32", "wow64")):
            return "windows"
        if any(tok in ua for tok in ("macintosh", "mac os x", "macos")):
            return "macos"
        if "linux" in ua or "x11" in ua:
            return "linux"
    norm_fallback = _normalize_platform_name(fallback_host)
    return norm_fallback or _detect_host_platform()


def _sanitize_http_url(url: Any, fallback: str = "") -> str:
    val = str(url or "").strip()
    if val.startswith(("http://", "https://")):
        return val
    return fallback


def _is_apk_url(url: str) -> bool:
    clean = str(url or "").split("?", 1)[0].strip().lower()
    return clean.endswith(".apk")


def _is_windows_binary_url(url: str) -> bool:
    clean = str(url or "").split("?", 1)[0].strip().lower()
    return clean.endswith((".exe", ".msi")) or (clean.endswith(".zip") and "win" in clean)


def _build_platforms_from_manifest(data: dict[str, Any], release_url: str) -> dict[str, dict[str, Any]]:
    """Build normalized per-OS update entries from update.json (supports both new `platforms` & legacy fields)."""
    raw_plats = data.get("platforms") if isinstance(data.get("platforms"), dict) else {}
    raw_win = raw_plats.get("windows") if isinstance(raw_plats.get("windows"), dict) else {}
    raw_win64 = raw_plats.get("win64") if isinstance(raw_plats.get("win64"), dict) else raw_win
    raw_win32 = raw_plats.get("win32") if isinstance(raw_plats.get("win32"), dict) else {}
    raw_and = raw_plats.get("android") if isinstance(raw_plats.get("android"), dict) else {}
    raw_mac = raw_plats.get("macos") if isinstance(raw_plats.get("macos"), dict) else {}
    raw_mac_arm64 = raw_plats.get("macos-arm64") if isinstance(raw_plats.get("macos-arm64"), dict) else (raw_plats.get("macos_arm64") if isinstance(raw_plats.get("macos_arm64"), dict) else {})
    raw_mac_x64 = raw_plats.get("macos-x64") if isinstance(raw_plats.get("macos-x64"), dict) else (raw_plats.get("macos_x64") if isinstance(raw_plats.get("macos_x64"), dict) else {})
    raw_linux = raw_plats.get("linux") if isinstance(raw_plats.get("linux"), dict) else {}
    raw_linux_x64 = raw_plats.get("linux-x64") if isinstance(raw_plats.get("linux-x64"), dict) else (raw_plats.get("linux_x64") if isinstance(raw_plats.get("linux_x64"), dict) else raw_linux)
    raw_linux_arm64 = raw_plats.get("linux-arm64") if isinstance(raw_plats.get("linux-arm64"), dict) else (raw_plats.get("linux_arm64") if isinstance(raw_plats.get("linux_arm64"), dict) else {})
    raw_ios = raw_plats.get("ios") if isinstance(raw_plats.get("ios"), dict) else {}

    vname = str(data.get("versionName") or "").lstrip("vV").strip()
    tag_release_url = _sanitize_http_url(
        data.get("releaseUrl") or data.get("release_url"),
        f"https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v{vname}" if vname else release_url,
    )

    # Android entry
    and_dl = _sanitize_http_url(
        raw_and.get("downloadUrl")
        or raw_and.get("download_url")
        or data.get("apkDownloadUrl")
        or (data.get("downloadUrl") if _is_apk_url(str(data.get("downloadUrl") or "")) else ""),
        "",
    )
    if _is_windows_binary_url(and_dl):
        and_dl = ""
    and_entry: dict[str, Any] = {
        "fileName": str(raw_and.get("fileName") or data.get("apkFileName") or (f"PhotoOrganizerAI-v{vname}.apk" if vname else "PhotoOrganizerAI.apk")),
        "downloadUrl": and_dl or tag_release_url,
        "sha256": str(raw_and.get("sha256") or data.get("sha256") or ""),
        "sizeBytes": int(raw_and.get("sizeBytes") or data.get("sizeBytes") or 0),
        "releaseUrl": _sanitize_http_url(raw_and.get("releaseUrl"), tag_release_url),
        "requires_reinstall": bool(raw_and.get("requires_reinstall", data.get("requires_reinstall", False))),
        "min_compatible_version_code": int(raw_and.get("min_compatible_version_code", data.get("min_compatible_version_code", 0)) or 0),
    }

    # Windows 64-bit entry (NEVER allow an .apk URL here)
    win64_dl_cand = _sanitize_http_url(
        raw_win64.get("downloadUrl")
        or raw_win64.get("download_url")
        or raw_win.get("downloadUrl")
        or data.get("windowsDownloadUrl")
        or data.get("windows_download_url")
        or (data.get("downloadUrl") if _is_windows_binary_url(str(data.get("downloadUrl") or "")) else ""),
        "",
    )
    if _is_apk_url(win64_dl_cand):
        win64_dl_cand = ""
    win64_entry: dict[str, Any] = {
        "fileName": str(raw_win64.get("fileName") or raw_win.get("fileName") or data.get("windowsFileName") or ""),
        "exeFileName": str(raw_win64.get("exeFileName") or raw_win.get("exeFileName") or "PhotoOrganizerAI.exe"),
        "downloadUrl": win64_dl_cand or tag_release_url,
        "sha256": str(raw_win64.get("sha256") or raw_win.get("sha256") or data.get("windowsSha256") or ""),
        "sizeBytes": int(raw_win64.get("sizeBytes") or raw_win.get("sizeBytes") or data.get("windowsSizeBytes") or 0),
        "arch": "64bit",
        "releaseUrl": _sanitize_http_url(raw_win64.get("releaseUrl") or raw_win.get("releaseUrl"), tag_release_url),
        "sourceZipUrl": _sanitize_http_url(raw_win64.get("sourceZipUrl") or raw_win.get("sourceZipUrl"), config.UPDATE_GITHUB_SOURCE_ZIP_URL),
    }

    # Windows 32-bit Lite entry (NEVER allow an .apk URL here)
    win32_dl_cand = _sanitize_http_url(
        raw_win32.get("downloadUrl")
        or raw_win32.get("download_url")
        or data.get("win32DownloadUrl")
        or data.get("windows32DownloadUrl"),
        "",
    )
    if _is_apk_url(win32_dl_cand):
        win32_dl_cand = ""
    win32_entry: dict[str, Any] = {
        "fileName": str(raw_win32.get("fileName") or data.get("win32FileName") or ""),
        "exeFileName": str(raw_win32.get("exeFileName") or "PhotoOrganizerAI_32bit.exe"),
        "downloadUrl": win32_dl_cand or tag_release_url,
        "sha256": str(raw_win32.get("sha256") or data.get("win32Sha256") or ""),
        "sizeBytes": int(raw_win32.get("sizeBytes") or data.get("win32SizeBytes") or 0),
        "arch": "32bit",
        "releaseUrl": _sanitize_http_url(raw_win32.get("releaseUrl"), tag_release_url),
        "sourceZipUrl": _sanitize_http_url(raw_win32.get("sourceZipUrl"), config.UPDATE_GITHUB_SOURCE_ZIP_URL),
    }
    win_entry = dict(win64_entry)

    # macOS entries (Apple Silicon arm64 & Intel x64; NEVER allow .apk or .exe)
    mac_dl_cand = _sanitize_http_url(
        raw_mac.get("downloadUrl") or raw_mac.get("download_url") or data.get("macosDownloadUrl"),
        config.UPDATE_GITHUB_SOURCE_ZIP_URL,
    )
    if _is_apk_url(mac_dl_cand) or _is_windows_binary_url(mac_dl_cand):
        mac_dl_cand = config.UPDATE_GITHUB_SOURCE_ZIP_URL
    mac_entry: dict[str, Any] = {
        "fileName": str(raw_mac.get("fileName") or ""),
        "downloadUrl": mac_dl_cand,
        "sha256": str(raw_mac.get("sha256") or ""),
        "sizeBytes": int(raw_mac.get("sizeBytes") or 0),
        "arch": str(raw_mac.get("arch") or "arm64"),
        "releaseUrl": _sanitize_http_url(raw_mac.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_mac.get("installMode") or "macos_bundle"),
    }
    mac_arm64_dl = _sanitize_http_url(
        raw_mac_arm64.get("downloadUrl") or raw_mac_arm64.get("download_url") or mac_dl_cand,
        mac_dl_cand,
    )
    if _is_apk_url(mac_arm64_dl) or _is_windows_binary_url(mac_arm64_dl):
        mac_arm64_dl = mac_dl_cand
    mac_arm64_entry: dict[str, Any] = {
        "fileName": str(raw_mac_arm64.get("fileName") or raw_mac.get("fileName") or ""),
        "downloadUrl": mac_arm64_dl,
        "sha256": str(raw_mac_arm64.get("sha256") or raw_mac.get("sha256") or ""),
        "sizeBytes": int(raw_mac_arm64.get("sizeBytes") or raw_mac.get("sizeBytes") or 0),
        "arch": "arm64",
        "releaseUrl": _sanitize_http_url(raw_mac_arm64.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_mac_arm64.get("installMode") or mac_entry["installMode"]),
    }
    mac_x64_dl = _sanitize_http_url(
        raw_mac_x64.get("downloadUrl") or raw_mac_x64.get("download_url") or mac_dl_cand,
        mac_dl_cand,
    )
    if _is_apk_url(mac_x64_dl) or _is_windows_binary_url(mac_x64_dl):
        mac_x64_dl = mac_dl_cand
    mac_x64_entry: dict[str, Any] = {
        "fileName": str(raw_mac_x64.get("fileName") or raw_mac.get("fileName") or ""),
        "downloadUrl": mac_x64_dl,
        "sha256": str(raw_mac_x64.get("sha256") or raw_mac.get("sha256") or ""),
        "sizeBytes": int(raw_mac_x64.get("sizeBytes") or raw_mac.get("sizeBytes") or 0),
        "arch": "x64",
        "releaseUrl": _sanitize_http_url(raw_mac_x64.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_mac_x64.get("installMode") or mac_entry["installMode"]),
    }

    # Linux entries (x64 & arm64; NEVER allow .apk or .exe)
    linux_x64_dl = _sanitize_http_url(
        raw_linux_x64.get("downloadUrl") or raw_linux_x64.get("download_url") or raw_linux.get("downloadUrl") or data.get("linuxDownloadUrl"),
        config.UPDATE_GITHUB_SOURCE_ZIP_URL,
    )
    if _is_apk_url(linux_x64_dl) or _is_windows_binary_url(linux_x64_dl):
        linux_x64_dl = config.UPDATE_GITHUB_SOURCE_ZIP_URL
    linux_x64_entry: dict[str, Any] = {
        "fileName": str(raw_linux_x64.get("fileName") or raw_linux.get("fileName") or ""),
        "downloadUrl": linux_x64_dl,
        "sha256": str(raw_linux_x64.get("sha256") or raw_linux.get("sha256") or ""),
        "sizeBytes": int(raw_linux_x64.get("sizeBytes") or raw_linux.get("sizeBytes") or 0),
        "arch": "x64",
        "releaseUrl": _sanitize_http_url(raw_linux_x64.get("releaseUrl") or raw_linux.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_linux_x64.get("installMode") or "linux_tarball"),
    }
    linux_arm64_dl = _sanitize_http_url(
        raw_linux_arm64.get("downloadUrl") or raw_linux_arm64.get("download_url") or linux_x64_dl,
        linux_x64_dl,
    )
    if _is_apk_url(linux_arm64_dl) or _is_windows_binary_url(linux_arm64_dl):
        linux_arm64_dl = linux_x64_dl
    linux_arm64_entry: dict[str, Any] = {
        "fileName": str(raw_linux_arm64.get("fileName") or raw_linux_x64.get("fileName") or ""),
        "downloadUrl": linux_arm64_dl,
        "sha256": str(raw_linux_arm64.get("sha256") or ""),
        "sizeBytes": int(raw_linux_arm64.get("sizeBytes") or 0),
        "arch": "arm64",
        "releaseUrl": _sanitize_http_url(raw_linux_arm64.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_linux_arm64.get("installMode") or "linux_tarball"),
    }
    linux_entry = dict(linux_x64_entry)

    # iOS entry (NEVER allow .apk or .exe)
    ios_dl_cand = _sanitize_http_url(
        raw_ios.get("downloadUrl") or raw_ios.get("download_url") or data.get("iosDownloadUrl"),
        tag_release_url,
    )
    if _is_apk_url(ios_dl_cand) or _is_windows_binary_url(ios_dl_cand):
        ios_dl_cand = tag_release_url
    ios_entry: dict[str, Any] = {
        "fileName": str(raw_ios.get("fileName") or ""),
        "downloadUrl": ios_dl_cand,
        "releaseUrl": _sanitize_http_url(raw_ios.get("releaseUrl"), tag_release_url),
        "installMode": str(raw_ios.get("installMode") or "xcode_or_pwa"),
    }

    return {
        "windows": win_entry,
        "win64": win64_entry,
        "win32": win32_entry,
        "android": and_entry,
        "macos": mac_entry,
        "macos-arm64": mac_arm64_entry,
        "macos-x64": mac_x64_entry,
        "linux": linux_entry,
        "linux-x64": linux_x64_entry,
        "linux-arm64": linux_arm64_entry,
        "ios": ios_entry,
    }


def _build_platforms_from_github_release(data: dict[str, Any], release_url: str) -> dict[str, dict[str, Any]]:
    """Build per-OS & CPU-architecture update entries from GitHub Releases API assets."""
    assets = [a for a in (data.get("assets") or []) if isinstance(a, dict)]

    def _pick(key: str) -> tuple[str, str, int]:
        a = match_release_asset_from_list(assets, key)
        if not a:
            return "", "", 0
        return (
            _sanitize_http_url(a.get("browser_download_url"), ""),
            str(a.get("name") or ""),
            int(a.get("size") or 0),
        )

    win64_dl, win64_name, win64_size = _pick("win64")
    win32_dl, win32_name, win32_size = _pick("win32")
    and_dl, and_name, and_size = _pick("android")
    mac_arm64_dl, mac_arm64_name, mac_arm64_size = _pick("macos-arm64")
    mac_x64_dl, mac_x64_name, mac_x64_size = _pick("macos-x64")
    linux_x64_dl, linux_x64_name, linux_x64_size = _pick("linux-x64")
    linux_arm64_dl, linux_arm64_name, linux_arm64_size = _pick("linux-arm64")

    ios_dl, ios_name, ios_size = "", "", 0
    for a in assets:
        raw_name = str(a.get("name") or "")
        if raw_name.lower().endswith(".ipa"):
            ios_dl = _sanitize_http_url(a.get("browser_download_url"), "")
            ios_name = raw_name
            ios_size = int(a.get("size") or 0)
            break

    win64_obj = {
        "fileName": win64_name,
        "exeFileName": "PhotoOrganizerAI.exe",
        "downloadUrl": win64_dl or release_url,
        "sha256": "",
        "sizeBytes": win64_size,
        "arch": "64bit",
        "releaseUrl": release_url,
        "sourceZipUrl": config.UPDATE_GITHUB_SOURCE_ZIP_URL,
    }
    win32_obj = {
        "fileName": win32_name,
        "exeFileName": "PhotoOrganizerAI_32bit.exe",
        "downloadUrl": win32_dl or release_url,
        "sha256": "",
        "sizeBytes": win32_size,
        "arch": "32bit",
        "releaseUrl": release_url,
        "sourceZipUrl": config.UPDATE_GITHUB_SOURCE_ZIP_URL,
    }
    mac_arm64_obj = {
        "fileName": mac_arm64_name,
        "downloadUrl": mac_arm64_dl or config.UPDATE_GITHUB_SOURCE_ZIP_URL,
        "sha256": "",
        "sizeBytes": mac_arm64_size,
        "arch": "arm64",
        "releaseUrl": release_url,
        "installMode": "macos_bundle" if mac_arm64_dl else "source_zip",
    }
    mac_x64_obj = {
        "fileName": mac_x64_name,
        "downloadUrl": mac_x64_dl or mac_arm64_dl or config.UPDATE_GITHUB_SOURCE_ZIP_URL,
        "sha256": "",
        "sizeBytes": mac_x64_size or mac_arm64_size,
        "arch": "x64",
        "releaseUrl": release_url,
        "installMode": "macos_bundle" if (mac_x64_dl or mac_arm64_dl) else "source_zip",
    }
    linux_x64_obj = {
        "fileName": linux_x64_name,
        "downloadUrl": linux_x64_dl or config.UPDATE_GITHUB_SOURCE_ZIP_URL,
        "sha256": "",
        "sizeBytes": linux_x64_size,
        "arch": "x64",
        "releaseUrl": release_url,
        "installMode": "linux_tarball" if linux_x64_dl else "source_zip",
    }
    linux_arm64_obj = {
        "fileName": linux_arm64_name,
        "downloadUrl": linux_arm64_dl or linux_x64_dl or config.UPDATE_GITHUB_SOURCE_ZIP_URL,
        "sha256": "",
        "sizeBytes": linux_arm64_size or linux_x64_size,
        "arch": "arm64",
        "releaseUrl": release_url,
        "installMode": "linux_tarball" if (linux_arm64_dl or linux_x64_dl) else "source_zip",
    }
    return {
        "windows": dict(win64_obj),
        "win64": win64_obj,
        "win32": win32_obj,
        "android": {
            "fileName": and_name,
            "downloadUrl": and_dl or release_url,
            "sha256": "",
            "sizeBytes": and_size,
            "releaseUrl": release_url,
        },
        "macos": dict(mac_arm64_obj),
        "macos-arm64": mac_arm64_obj,
        "macos-x64": mac_x64_obj,
        "linux": dict(linux_x64_obj),
        "linux-x64": linux_x64_obj,
        "linux-arm64": linux_arm64_obj,
        "ios": {
            "fileName": ios_name,
            "downloadUrl": ios_dl or release_url,
            "releaseUrl": release_url,
            "installMode": "ipa" if ios_dl else "xcode_or_pwa",
        },
    }


def _resolve_platform_update_info(
    latest: Optional[dict[str, Any]],
    target_platform: str,
    target_arch: str = "",
) -> dict[str, Any]:
    """Resolve the exact download URL & metadata for `target_platform` + `target_arch`, strictly preventing OS/arch mismatch."""
    plat = _normalize_platform_name(target_platform) or _detect_host_platform()
    raw_cpu_arch = _normalize_cpu_arch(target_arch)
    arch_bits = _normalize_arch_bits(target_arch) or _detect_windows_os_arch()
    if plat == "windows":
        plat_key = "win32" if (raw_cpu_arch == "x86" or arch_bits == "32bit") else "win64"
        eff_arch = "32bit" if plat_key == "win32" else "64bit"
    elif plat == "macos":
        eff_arch = raw_cpu_arch if raw_cpu_arch in ("arm64", "x64") else (_detect_host_arch() if _detect_host_platform() == "macos" else "arm64")
        plat_key = resolve_platform_key("macos", eff_arch)
    elif plat == "linux":
        eff_arch = raw_cpu_arch if raw_cpu_arch in ("arm64", "x64") else (_detect_host_arch() if _detect_host_platform() == "linux" else "x64")
        plat_key = resolve_platform_key("linux", eff_arch)
    else:
        plat_key = plat
        eff_arch = raw_cpu_arch or ""

    if not latest:
        return {
            "platform": plat,
            "platform_key": plat_key,
            "arch": eff_arch,
            "download_url": config.UPDATE_REPO_URL,
            "file_name": "",
            "sha256": "",
            "size_bytes": 0,
            "release_url": config.UPDATE_REPO_URL,
            "is_direct_package": False,
            "is_apk": False,
            "is_windows_package": False,
        }

    release_url = _sanitize_http_url(latest.get("release_url"), config.UPDATE_REPO_URL)
    plats = latest.get("platforms") if isinstance(latest.get("platforms"), dict) else {}
    entry = plats.get(plat_key) if isinstance(plats.get(plat_key), dict) else {}
    if not entry or not _sanitize_http_url(entry.get("downloadUrl") or entry.get("download_url"), ""):
        if plat == "windows" and plat_key == "win64" and isinstance(plats.get("windows"), dict):
            entry = plats["windows"]
        elif plat in ("macos", "linux") and isinstance(plats.get(plat), dict):
            entry = plats[plat]

    dl_url = _sanitize_http_url(entry.get("downloadUrl") or entry.get("download_url"), "")
    file_name = str(entry.get("fileName") or entry.get("file_name") or "")
    sha256 = str(entry.get("sha256") or "")
    size_bytes = int(entry.get("sizeBytes") or entry.get("size_bytes") or 0)

    if plat == "android":
        if not dl_url:
            dl_url = _sanitize_http_url(latest.get("apk_download_url") or latest.get("download_url"), release_url)
        if _is_windows_binary_url(dl_url):
            dl_url = release_url
        if not file_name:
            file_name = str(latest.get("apk_filename") or "")
    elif plat == "windows":
        if not dl_url and plat_key == "win64":
            dl_url = _sanitize_http_url(latest.get("windows_download_url") or latest.get("download_url"), release_url)
        if _is_apk_url(dl_url):
            dl_url = release_url
        if not file_name and plat_key == "win64":
            file_name = str(latest.get("windows_filename") or "")
    elif plat == "macos":
        if not dl_url:
            dl_url = config.UPDATE_GITHUB_SOURCE_ZIP_URL
        if _is_apk_url(dl_url) or _is_windows_binary_url(dl_url):
            dl_url = config.UPDATE_GITHUB_SOURCE_ZIP_URL
    elif plat == "linux":
        if not dl_url:
            dl_url = config.UPDATE_GITHUB_SOURCE_ZIP_URL
        if _is_apk_url(dl_url) or _is_windows_binary_url(dl_url):
            dl_url = config.UPDATE_GITHUB_SOURCE_ZIP_URL
    elif plat == "ios":
        if not dl_url:
            dl_url = release_url
        if _is_apk_url(dl_url) or _is_windows_binary_url(dl_url):
            dl_url = release_url
    else:
        if not dl_url:
            dl_url = config.UPDATE_GITHUB_SOURCE_ZIP_URL
        if _is_apk_url(dl_url) or _is_windows_binary_url(dl_url):
            dl_url = release_url

    is_apk = _is_apk_url(dl_url)
    is_win_pkg = _is_windows_binary_url(dl_url)
    is_direct = bool(is_apk or is_win_pkg or dl_url.lower().endswith((".dmg", ".pkg", ".ipa", ".zip", ".tar.gz", ".tgz", ".appimage", ".deb")))
    return {
        "platform": plat,
        "platform_key": plat_key,
        "arch": eff_arch,
        "download_url": dl_url or release_url,
        "file_name": file_name,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "release_url": release_url,
        "is_direct_package": is_direct,
        "is_apk": is_apk,
        "is_windows_package": is_win_pkg,
    }


def _resolve_source_project_dir() -> Optional[Path]:
    """Locate writable PhotoOrganizerAI source directory (works from source or adjacent dist\\ folder)."""
    candidates: list[Path] = []
    if not getattr(sys, "frozen", False):
        candidates.append(Path(__file__).resolve().parent)
    candidates.append(config.BASE_DIR)
    try:
        candidates.append(config.BASE_DIR.parent)
        candidates.append(config.BASE_DIR.parent.parent)
    except Exception:
        pass
    seen: set[str] = set()
    for cand in candidates:
        try:
            rp = cand.resolve()
            key = os.path.normcase(str(rp))
            if key in seen:
                continue
            seen.add(key)
            if (rp / "web_app.py").is_file() and (rp / "config.py").is_file():
                return rp
        except Exception:
            continue
    return None


def _windows_build_instructions() -> dict[str, Any]:
    recommended_bat = "build_win32.bat" if config.IS_32BIT else "build_win64.bat"
    recommended_ps1 = (
        "powershell -ExecutionPolicy Bypass -File build_windows_32bit_exe.ps1"
        if config.IS_32BIT
        else "powershell -ExecutionPolicy Bypass -File build_windows_exe.ps1"
    )
    return {
        "recommended_build_cmd": recommended_bat,
        "build_commands": {
            "win64_bat": "build_win64.bat",
            "win32_bat": "build_win32.bat",
            "win64_ps1": "powershell -ExecutionPolicy Bypass -File build_windows_exe.ps1",
            "win32_ps1": "powershell -ExecutionPolicy Bypass -File build_windows_32bit_exe.ps1",
            "restart_bat": "Start_PhotoOrganizerAI_Windows.bat",
        },
        "build_steps": [
            "1. ปิดหน้าต่างโปรแกรม PhotoOrganizerAI เดิมก่อน (ถ้าเปิดอยู่)",
            f"2. ดับเบิลคลิก {recommended_bat} (64-bit Full AI ใช้ build_win64.bat / 32-bit Lite ใช้ build_win32.bat)",
            f"3. หรือรันใน PowerShell: {recommended_ps1}",
            "4. ไฟล์ .exe ใหม่จะถูกสร้างที่ dist\\PhotoOrganizerAI\\PhotoOrganizerAI.exe (หรือรันเว็บแอปทันทีด้วย Start_PhotoOrganizerAI_Windows.bat)",
        ],
    }


_SOURCE_UPDATE_PROTECTED_TOP = {
    ".git",
    "venv",
    ".venv",
    "env",
    "dist",
    "build",
    "bin",
    "__pycache__",
    "_trash_30days",
    "_app_profile",
    "models",
    "rclone",
    "rclone.conf",
    "google_oauth.json",
    "cache.db",
    "cache.db-wal",
    "cache.db-shm",
    ".poai_write_probe",
}

_SOURCE_UPDATE_PROTECTED_PREFIXES = (
    "android-app/keystore/",
    "android-app/dist/",
    "android-app/native-libs/",
)


def _apply_source_zip_update(zip_bytes: bytes, target_dir: Path) -> dict[str, Any]:
    """Safely extract GitHub main ZIP archive over target_dir without requiring git.exe."""
    target_root = target_dir.resolve()
    target_root_norm = os.path.normcase(str(target_root))
    updated_files: list[str] = []
    skipped_files: list[str] = []
    errors: list[str] = []

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if not infos:
            raise ValueError("ZIP archive is empty")

        # Determine common single top-level directory prefix (e.g. PhotoOrganizerAI-main/)
        top_names = {
            info.filename.replace("\\", "/").split("/", 1)[0]
            for info in infos
            if "/" in info.filename.replace("\\", "/")
        }
        strip_prefix = (next(iter(top_names)) + "/") if len(top_names) == 1 else ""

        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if strip_prefix and raw_name.startswith(strip_prefix):
                rel_posix = raw_name[len(strip_prefix):]
            else:
                rel_posix = raw_name
            rel_posix = rel_posix.lstrip("/")
            if not rel_posix:
                continue

            parts = [p for p in rel_posix.split("/") if p]
            if not parts or any(p in ("..", ".") for p in parts) or ":" in parts[0]:
                skipped_files.append(rel_posix)
                continue

            rel_lower = rel_posix.lower()
            top_lower = parts[0].lower()
            if (
                top_lower in _SOURCE_UPDATE_PROTECTED_TOP
                or any(rel_lower.startswith(pref) for pref in _SOURCE_UPDATE_PROTECTED_PREFIXES)
                or rel_lower.endswith((".apk", ".jks", ".keystore", ".db", ".db-wal", ".db-shm"))
            ):
                skipped_files.append(rel_posix)
                continue

            dest_path = (target_root / Path(*parts)).resolve()
            dest_norm = os.path.normcase(str(dest_path))
            if dest_norm != target_root_norm and not dest_norm.startswith(target_root_norm + os.sep):
                skipped_files.append(rel_posix)
                continue

            try:
                data = zf.read(info)
                # Ensure Windows batch scripts always have CRLF line endings
                if dest_path.suffix.lower() in (".bat", ".cmd"):
                    data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").replace(b"\n", b"\r\n")
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_bytes(data)
                updated_files.append(rel_posix)
            except Exception as exc:
                errors.append(f"{rel_posix}: {exc}")

    # Detect newly extracted version from config.py or update.json
    new_version = config.APP_VERSION_NAME
    try:
        cfg_file = target_root / "config.py"
        if cfg_file.is_file():
            m_ver = re.search(r'APP_VERSION_NAME\s*=\s*["\']([^"\']+)["\']', cfg_file.read_text(encoding="utf-8", errors="replace"))
            if m_ver:
                new_version = m_ver.group(1).strip().lstrip("vV")
    except Exception:
        pass
    try:
        upd_file = target_root / "update.json"
        if upd_file.is_file():
            upd_doc = json.loads(upd_file.read_text(encoding="utf-8", errors="replace"))
            u_ver = str(upd_doc.get("versionName") or "").strip().lstrip("vV")
            if u_ver and _is_newer_version(u_ver, int(upd_doc.get("versionCode") or 0), new_version, 0):
                new_version = u_ver
    except Exception:
        pass

    return {
        "updated_count": len(updated_files),
        "skipped_count": len(skipped_files),
        "updated_sample": updated_files[:20],
        "errors": errors[:15],
        "new_version": new_version,
    }


def _fetch_json_url(url: str, auth_token: str = "", timeout: float = 5.0) -> Optional[dict[str, Any]]:
    headers = {
        "User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}",
        "Accept": "application/vnd.github+json, application/json",
    }
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, context=_build_ssl_context(), timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else None


_COUNTRY_TO_LANG: dict[str, tuple[str, str]] = {
    "TH": ("th", "🇹🇭 ภาษาไทย (Thai)"),
    "CN": ("zh", "🇨🇳 简体中文 (Chinese)"),
    "TW": ("zh", "🇨🇳 中文 (Chinese)"),
    "HK": ("zh", "🇨🇳 中文 (Chinese)"),
    "MO": ("zh", "🇨🇳 中文 (Chinese)"),
    "SG": ("zh", "🇨🇳 中文 (Chinese)"),
    "JP": ("ja", "🇯🇵 日本語 (Japanese)"),
    "KR": ("ko", "🇰🇷 한국어 (Korean)"),
    "ES": ("es", "🇪🇸 Español (Spanish)"),
    "MX": ("es", "🇪🇸 Español (Spanish)"),
    "AR": ("es", "🇪🇸 Español (Spanish)"),
    "CO": ("es", "🇪🇸 Español (Spanish)"),
    "CL": ("es", "🇪🇸 Español (Spanish)"),
    "PE": ("es", "🇪🇸 Español (Spanish)"),
    "FR": ("fr", "🇫🇷 Français (French)"),
    "BE": ("fr", "🇫🇷 Français (French)"),
    "LU": ("fr", "🇫🇷 Français (French)"),
    "MC": ("fr", "🇫🇷 Français (French)"),
    "DE": ("de", "🇩🇪 Deutsch (German)"),
    "AT": ("de", "🇩🇪 Deutsch (German)"),
    "CH": ("de", "🇩🇪 Deutsch (German)"),
}


def _detect_geo_language() -> dict[str, Any]:
    """Detect approximate country/language from public IP (best-effort, fast timeout, offline-safe)."""
    endpoints = (
        ("http://ip-api.com/json/?fields=status,country,countryCode", "countryCode", "country"),
        ("https://ipwho.is/?fields=success,country,country_code", "country_code", "country"),
    )
    for url, code_key, country_key in endpoints:
        try:
            data = _fetch_json_url(url, timeout=5.0)
            if not data:
                continue
            cc = str(data.get(code_key) or "").upper().strip()
            country = str(data.get(country_key) or "").strip()
            if cc and len(cc) == 2:
                lang, native_name = _COUNTRY_TO_LANG.get(cc, ("en", "🇺🇸 English"))
                return {
                    "ok": True,
                    "country_code": cc,
                    "country": country or cc,
                    "lang": lang,
                    "native_name": native_name,
                }
        except Exception:
            continue
    return {"ok": False, "country_code": "", "country": "", "lang": "en", "native_name": "🇺🇸 English"}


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
        try:
            if isinstance(item, (Path, str)):
                with open_pil_image(item) as opened:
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
        except Exception:
            fallback = np.zeros(80, dtype=np.float32)
            fallback[0] = 1.0
            vecs.append(fallback)
    return np.vstack(vecs) if vecs else np.zeros((0, 80), dtype=np.float32)


_SKIP_SCAN_DIR_NAMES = frozenset({
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    "node_modules",
    ".git",
    ".thumbnails",
    ".trash",
    "_trash_30days",
    config.OUTPUT_SUBDIR_NAME.lower(),
    "photoorganizerai_output",
    "photoorganizerai_external",
    "photoorganizerai_imports",
})


def _format_photo_count(count: int, is_approx: bool = False) -> str:
    """Format photo count clearly: '~1,500+ รูป' when approximate, '1,500 รูป' when exact."""
    n = max(0, int(count))
    return f"~{n:,}+ รูป" if is_approx else f"{n:,} รูป"


def _count_images_with_status(
    path: Path,
    depth: int = 0,
    max_depth: Optional[int] = None,
    time_budget_sec: float = 0.6,
    max_count: int = 99999,
) -> tuple[int, bool]:
    """Count supported image files recursively and return (count, is_approximate).

    `is_approximate` is True whenever counting stopped early due to time_budget_sec,
    max_count, or max_depth pruning non-empty subdirectories.
    """
    if not path.is_dir():
        return 0, False
    if max_depth is not None and depth > max_depth:
        return 0, True
    cnt = 0
    is_approx = False
    root_depth = len(path.parts)
    deadline = time.monotonic() + max(0.05, float(time_budget_sec)) if time_budget_sec > 0 else 0.0
    try:
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            if deadline and time.monotonic() > deadline:
                is_approx = True
                break
            cur = Path(dirpath)
            cur_rel_depth = len(cur.parts) - root_depth + depth
            filtered_dirs = [
                d for d in dirnames
                if not d.startswith(".") and d.lower() not in _SKIP_SCAN_DIR_NAMES
            ]
            if max_depth is not None and cur_rel_depth >= max_depth:
                if filtered_dirs:
                    is_approx = True
                dirnames[:] = []
            else:
                dirnames[:] = filtered_dirs
            for fn in filenames:
                if deadline and (cnt & 63) == 63 and time.monotonic() > deadline:
                    is_approx = True
                    return cnt, True
                if fn.startswith("."):
                    continue
                if is_supported_image_file(fn):
                    cnt += 1
                    if cnt >= max_count:
                        return max_count, True
    except OSError:
        pass
    return cnt, is_approx


def _count_images_quick(
    path: Path,
    depth: int = 0,
    max_depth: Optional[int] = None,
    time_budget_sec: float = 0.6,
    max_count: int = 99999,
) -> int:
    """Count supported image files recursively (all nested subfolders) with a safety time budget."""
    cnt, _ = _count_images_with_status(
        path,
        depth=depth,
        max_depth=max_depth,
        time_budget_sec=time_budget_sec,
        max_count=max_count,
    )
    return cnt


def _get_windows_drive_type(drive_root: str) -> int:
    """Return Win32 GetDriveTypeW code (2=REMOVABLE/USB, 3=FIXED, 4=REMOTE, 5=CDROM)."""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        return int(ctypes.windll.kernel32.GetDriveTypeW(drive_root))
    except Exception:
        return 3


def _list_windows_drives_and_standard_folders() -> list[dict[str, Any]]:
    """Return all Windows drives (C:, D:, E:, USB/External) + standard folders (Pictures, Desktop, Downloads, OneDrive, iCloud Photos)."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    sys_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\").upper()

    # 1. All mounted drives A:..Z:
    if os.name == "nt":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive_str = f"{letter}:\\"
            dp = Path(drive_str)
            if not dp.exists():
                continue
            key = str(dp).lower()
            if key in seen:
                continue
            seen.add(key)
            dtype = _get_windows_drive_type(drive_str)
            is_removable = (dtype == 2)
            is_remote = (dtype == 4)
            icon = "🔌" if is_removable else ("🌐" if is_remote else "💾")
            label_base = (
                f"USB / External Drive ({letter}:)"
                if is_removable
                else (f"Network Drive ({letter}:)" if is_remote else f"Local Disk ({letter}:)")
            )
            sub_parts: list[str] = []
            try:
                u = shutil.disk_usage(dp)
                sub_parts.append(f"ว่าง {format_bytes(u.free)} / {format_bytes(u.total)}")
            except OSError:
                pass
            p_cnt = 0
            p_approx = False
            if f"{letter}:" != sys_drive:
                p_cnt, p_approx = _count_images_with_status(dp, 0, max_depth=4, time_budget_sec=0.18)
                if p_cnt > 0:
                    sub_parts.append(_format_photo_count(p_cnt, p_approx))
            items.append({
                "name": label_base,
                "label": label_base,
                "path": str(dp),
                "icon": icon,
                "sub": " • ".join(sub_parts),
                "photo_count": p_cnt,
                "photo_count_approx": p_approx,
                "is_drive": True,
                "removable": is_removable,
            })

    # 2. Standard Windows folders: Pictures, Desktop, Downloads, Documents, OneDrive, iCloud Photos
    home = Path.home()
    onedrive_candidates: list[Path] = []
    for env_key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            onedrive_candidates.append(Path(val))
    onedrive_candidates.append(home / "OneDrive")

    std_specs: list[tuple[str, str, list[Path]]] = [
        ("Pictures", "🖼", [home / "Pictures"]),
        ("Desktop", "🖥", [home / "Desktop"]),
        ("Downloads", "⬇", [home / "Downloads"]),
        ("Documents", "📄", [home / "Documents"]),
        ("OneDrive", "☁️", onedrive_candidates),
        ("OneDrive / Pictures", "☁️", [od / "Pictures" for od in onedrive_candidates]),
        ("iCloud Photos", "🍎", [
            home / "Pictures" / "iCloud Photos" / "Photos",
            home / "Pictures" / "iCloud Photos",
            home / "iCloudDrive" / "Photos",
            home / "iCloud Photos",
        ]),
    ]
    for label, icon, cands in std_specs:
        for cand in cands:
            try:
                if not cand.is_dir():
                    continue
                resolved = str(cand.resolve())
                key = resolved.lower()
                if key in seen:
                    continue
                seen.add(key)
                qcnt, qapprox = _count_images_with_status(cand, 0, max_depth=None, time_budget_sec=0.25)
                items.append({
                    "name": label,
                    "label": label,
                    "path": resolved,
                    "icon": icon,
                    "sub": f"{_format_photo_count(qcnt, qapprox)} (รวมโฟลเดอร์ย่อย)",
                    "photo_count": qcnt,
                    "photo_count_approx": qapprox,
                    "is_drive": False,
                })
                break
            except OSError:
                continue

    return items


def _discover_quick_folders(base_root: Optional[Path] = None) -> list[dict[str, Any]]:
    """Dynamically discover all photo folders & albums on Windows (drives + standard folders) and Android (all albums)."""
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

    if not is_android and os.name == "nt":
        win_items = _list_windows_drives_and_standard_folders()
        # Sort: standard folders with photos first, then other standard folders, then drives (C:, D:, E:, USB)
        std_only = [it for it in win_items if not it.get("is_drive")]
        drv_only = [it for it in win_items if it.get("is_drive")]
        results: list[dict[str, Any]] = []
        for it in std_only + drv_only:
            results.append({
                "label": f"{it.get('icon', '📁')} {it['label']}",
                "path": it["path"],
                "photo_count": int(it.get("photo_count", 0)),
                "photo_count_approx": bool(it.get("photo_count_approx", False)),
                "sub": it.get("sub", ""),
                "is_drive": bool(it.get("is_drive", False)),
            })
        return results

    discovered: dict[str, Path] = {}
    if is_android:
        priority_rels = (
            "DCIM/Camera",
            "DCIM/Screenshots",
            "Pictures/Screenshots",
            "Pictures",
            "DCIM",
            "Download",
            "Movies",
            "Documents",
        )
        for rel in priority_rels:
            p = root / rel
            if p.is_dir():
                discovered[str(p.resolve())] = p
        for scan_root_name in ("DCIM", "Pictures", "Download", "Movies", "Documents"):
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
                    if _count_images_quick(sub, 0, max_depth=4, time_budget_sec=0.15) > 0:
                        discovered[str(sub.resolve())] = sub
            except OSError:
                pass
        # Also discover media albums inside Android/media (e.g. WhatsApp Images, Telegram, LINE)
        android_media = root / "Android" / "media"
        if android_media.is_dir():
            try:
                base_depth = len(android_media.parts)
                for dirpath, dirnames, filenames in os.walk(android_media, followlinks=False):
                    cur = Path(dirpath)
                    rel_d = len(cur.parts) - base_depth
                    if rel_d >= 4:
                        dirnames[:] = []
                    else:
                        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in skip_names]
                    has_img = any(not fn.startswith(".") and is_supported_image_file(fn) for fn in filenames)
                    if has_img:
                        discovered[str(cur.resolve())] = cur
            except OSError:
                pass
    else:
        for name in ("Pictures", "Downloads", "Desktop", "Documents"):
            for cand in (root / name, root / "OneDrive" / name):
                if cand.is_dir():
                    discovered[str(cand.resolve())] = cand
                    break

    root_resolved = root.resolve()
    kept: list[tuple[Path, str, int, bool]] = []
    name_freq: dict[str, int] = {}
    core_rels = {"dcim/camera", "pictures", "download", "movies", "documents"}
    for _key, p in discovered.items():
        try:
            rel = p.resolve().relative_to(root_resolved).as_posix()
        except Exception:
            rel = p.name
        cnt, is_approx = _count_images_with_status(p, 0, max_depth=None, time_budget_sec=0.2)
        if is_android and rel.lower() not in core_rels and cnt == 0:
            continue
        kept.append((p, rel, cnt, is_approx))
        bn = p.name.lower()
        name_freq[bn] = name_freq.get(bn, 0) + 1

    def _prio(item: tuple[Path, str, int, bool]) -> tuple[int, int, str]:
        _p, rel, cnt, _approx = item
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
    results = []
    for p, rel, cnt, is_approx in kept:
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
        results.append({
            "label": label,
            "path": str(p.resolve()),
            "photo_count": cnt,
            "photo_count_approx": is_approx,
        })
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
    blink_sc = getattr(rec, "eye_blink_score", None)
    smile_sc = getattr(rec, "smile_score", None)
    squint_ok = bool(getattr(rec, "is_smiling_squint", False))
    faces_n = int(getattr(rec, "faces_detected", 0) or 0)
    eyes_cl = bool(getattr(rec, "eyes_closed", False))
    exp_sc = round(float(getattr(rec, "exposure_score", 0.0) or 0.0) * 100.0, 1)
    con_sc = round(float(getattr(rec, "contrast_score", 0.0) or 0.0) * 100.0, 1)
    eye_open_pct = round(max(0.0, min(100.0, (1.0 - float(blink_sc)) * 100.0)), 1) if blink_sc is not None else (0.0 if eyes_cl else 100.0)
    smile_pct = round(max(0.0, min(100.0, float(smile_sc) * 100.0)), 1) if smile_sc is not None else None
    eye_status = "smiling_squint" if squint_ok else ("closed" if eyes_cl else ("open" if faces_n > 0 else "no_face"))
    decision_reason = rec.recommend_note or rec.reject_reason or rec.blur_type_label or rec.category or "sharp"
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
        "max_patch_lap": round(float(getattr(rec, "max_patch_lap", 0.0) or 0.0), 1),
        "motion_ratio": round(float(getattr(rec, "motion_ratio", 1.0) or 1.0), 2),
        "edge_sharpness": round(float(getattr(rec, "edge_sharpness", 0.0) or 0.0), 1),
        "subject_zone_source": str(getattr(rec, "subject_zone_source", "center_box") or "center_box"),
        "blur_type": rec.blur_type or "sharp",
        "blur_type_label": rec.blur_type_label or "",
        "blur_metrics_tooltip": format_blur_metrics_tooltip(rec),
        "quality_score": round(float(rec.quality_score or 0.0), 2),
        "musiq_score": round(float(rec.musiq_score), 1) if getattr(rec, "musiq_score", None) is not None else None,
        "quality_engine": str(getattr(rec, "quality_engine", "") or ""),
        "exposure_score": round(float(getattr(rec, "exposure_score", 0.0) or 0.0), 3),
        "contrast_score": round(float(getattr(rec, "contrast_score", 0.0) or 0.0), 3),
        "faces_detected": faces_n,
        "eyes_closed": eyes_cl,
        "eye_blink_score": round(float(blink_sc), 3) if blink_sc is not None else None,
        "smile_score": round(float(smile_sc), 3) if smile_sc is not None else None,
        "is_smiling_squint": squint_ok,
        "score_breakdown": {
            "sharpness": round(float(rec.effective_sharpness or 0.0), 1),
            "center_sharpness": round(float(rec.center_sharpness or 0.0), 1),
            "border_sharpness": round(float(rec.border_sharpness or 0.0), 1),
            "eye_status": eye_status,
            "eye_open_pct": eye_open_pct if faces_n > 0 or blink_sc is not None else None,
            "smile_pct": smile_pct,
            "exposure_pct": exp_sc,
            "contrast_pct": con_sc,
            "quality_score": round(float(rec.quality_score or 0.0), 1),
            "decision_reason": decision_reason,
        },
        "file_size": int(rec.file_size or 0),
        "file_size_fmt": format_bytes(int(rec.file_size or 0)),
        "width": int(rec.width or 0),
        "height": int(rec.height or 0),
        "captured_at": rec.captured_at.strftime("%Y-%m-%d %H:%M") if rec.captured_at else "",
        "reject_reason": rec.reject_reason or "",
        "set_id": rec.set_id,
        "set_rank": int(rec.set_rank or 0),
        "set_size": int(rec.set_size or 0),
        "dup_group_id": rec.dup_group_id,
        "dup_group_size": int(rec.dup_group_size or 0),
        "duplicate_of": str(rec.duplicate_of) if rec.duplicate_of else "",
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
        self.secretary_search = SecretarySearchEngine(self.cache_manager)
        self.trash_manager = TrashManager(self.cache_manager, trash_dir=trash_dir)
        self.cloud_manager = CloudStorageManager()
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
        self.status_message = t("web_ready_status")
        if self.startup_purge.succeeded_count > 0:
            self.status_message = t(
                "web_startup_purge",
                days=config.TRASH_RETENTION_DAYS,
                count=self.startup_purge.succeeded_count,
                size=format_bytes(self.startup_purge.bytes_affected),
            )
        self.counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}
        self.storage_saved: dict[str, Any] = {
            "duplicate_bytes": 0,
            "blurry_bytes": 0,
            "total_bytes": 0,
            "duplicate_human": "0 B",
            "blurry_human": "0 B",
            "total_human": "0 B",
            "duplicate_count": 0,
            "blurry_count": 0,
            "total_count": 0,
        }
        self._review_undo_stack: list[dict[str, Any]] = []
        self.last_error = ""
        self.current_input_dir = ""
        self.current_output_dir = ""
        self.worker_thread: Optional[threading.Thread] = None

        # Gallery items keyed by category -> OrderedDict[norm_key, PhotoRecord]
        self.gallery_items: dict[str, OrderedDict[str, PhotoRecord]] = {
            c["key"]: OrderedDict() for c in CATEGORY_META
        }
        self.checked_keys: dict[str, set[str]] = {
            c["key"]: set() for c in CATEGORY_META
        }
        self._month_baselines: dict[str, dict[str, int]] = {}

        # Small LRU JPEG thumbnail cache
        self._thumb_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self._thumb_cache_max = 180
        self._browsed_dirs: set[str] = set()
        self.sync_ver: int = 0
        self.gallery_ver: int = 0
        self.last_undo_batch: Optional[dict[str, Any]] = None
        self.trash_ver: int = 0
        self._sse_lock = threading.Lock()
        self._sse_clients: list[queue.Queue] = []
        self.lan_enabled, self.lan_pin = self._load_lan_profile()
        self.port = 8080
        self.session_token: str = secrets.token_urlsafe(32)
        self.session_imported_paths: set[str] = set()
        self.external_import_ver: int = 0
        self.last_imported_path: str = ""
        self.last_imported_label: str = ""
        self.platform_info: dict[str, Any] = detect_platform_info()
        self.is_desktop: bool = bool(self.platform_info["is_desktop"])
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
        self.last_source_update: Optional[dict[str, Any]] = None
        self._geo_cache: Optional[dict[str, Any]] = None

    def register_browsed_dir(self, dir_path: Path | str) -> None:
        try:
            resolved = str(Path(dir_path).resolve())
            with self.lock:
                self._browsed_dirs.add(resolved)
                if len(self._browsed_dirs) > 64:
                    self._browsed_dirs.pop()
        except Exception:
            pass

    def _allowed_media_roots(self) -> list[Path]:
        roots: list[Path] = []
        candidates: list[Path | str] = [
            self.trash_manager.trash_dir,
            config.TRASH_DIR,
            _external_import_root(),
        ]
        if self.current_input_dir:
            candidates.append(self.current_input_dir)
        if self.current_output_dir:
            candidates.append(self.current_output_dir)
        for bd in list(self._browsed_dirs):
            candidates.append(bd)
        for sd in list(self.session_imported_paths):
            candidates.append(sd)
        try:
            for sess in self.cache_manager.list_scan_sessions(limit=50):
                in_dir = sess.get("input_folder") if isinstance(sess, dict) else getattr(sess, "input_folder", None)
                out_dir = sess.get("output_folder") if isinstance(sess, dict) else getattr(sess, "output_folder", None)
                if in_dir:
                    candidates.append(in_dir)
                if out_dir:
                    candidates.append(out_dir)
        except Exception:
            pass
        for extra in (
            Path("/storage/emulated/0"),
            Path("/sdcard"),
            Path.home() / "Pictures",
            Path.home() / "Downloads",
            Path.home() / "Documents",
            Path.home() / "Desktop",
            Path.home() / "OneDrive",
        ):
            if extra.is_dir():
                candidates.append(extra)
        seen: set[str] = set()
        for c in candidates:
            try:
                rp = Path(c).resolve()
                key = os.path.normcase(str(rp))
                if key not in seen:
                    seen.add(key)
                    roots.append(rp)
            except Exception:
                pass
        return roots

    def is_allowed_media_path(self, file_path: str, allow_video: bool = False) -> Optional[Path]:
        """Validate path is an existing supported media file inside allowed directories (blocks path traversal)."""
        if not file_path or "\x00" in file_path:
            return None
        try:
            p = Path(file_path).resolve()
        except Exception:
            return None
        if not p.is_file():
            return None
        if allow_video:
            if not (is_supported_image_file(p) or p.suffix.lower() in LIVE_PHOTO_VIDEO_EXTENSIONS):
                return None
        else:
            if not is_supported_image_file(p):
                return None
        # Explicitly deny sensitive dot-directories (.ssh, .gemini, etc.) unless it is the exact trash/input dir
        p_parts_lower = {part.lower() for part in p.parts}
        forbidden_parts = {".ssh", ".gnupg", ".aws", ".kube", "etc", "proc", "sys"}
        if p_parts_lower & forbidden_parts:
            return None
        p_norm = os.path.normcase(str(p))
        for root in self._allowed_media_roots():
            r_norm = os.path.normcase(str(root))
            if p_norm == r_norm or p_norm.startswith(r_norm + os.sep):
                return p
        return None

    def broadcast_sync(self, event_type: str = "sync", kind: str = "all", message: str = "") -> None:
        """Increment sync counters and push an instant SSE event to all connected browsers."""
        with self.lock:
            self.sync_ver += 1
            if kind in ("all", "gallery", "selection"):
                self.gallery_ver += 1
            if kind in ("all", "trash"):
                self.trash_ver += 1
            payload = {
                "event": event_type,
                "kind": kind,
                "sync_ver": self.sync_ver,
                "gallery_ver": self.gallery_ver,
                "trash_ver": self.trash_ver,
                "message": message,
                "ts": time.time(),
            }
        with self._sse_lock:
            dead: list[queue.Queue] = []
            for q in self._sse_clients:
                try:
                    q.put_nowait((event_type, payload))
                except queue.Full:
                    dead.append(q)
            for q in dead:
                try:
                    self._sse_clients.remove(q)
                except ValueError:
                    pass

    def get_geo_language(self) -> dict[str, Any]:
        with self.lock:
            if self._geo_cache is not None:
                return dict(self._geo_cache)
        res = _detect_geo_language()
        with self.lock:
            self._geo_cache = dict(res)
        return res

    def get_update_status(
        self,
        client_platform: str = "",
        is_remote_client: bool = False,
        client_arch: str = "",
    ) -> dict[str, Any]:
        host_plat = _detect_host_platform()
        os_arch = _detect_windows_os_arch()
        app_arch = config.ARCH_BITS
        eff_client = _normalize_platform_name(client_platform) or host_plat
        eff_arch = _normalize_arch_bits(client_arch) or os_arch
        arch_mismatch = (host_plat == "windows") and (not is_remote_client) and (os_arch != app_arch)
        src_dir = _resolve_source_project_dir()
        win_build = _windows_build_instructions()
        with self.lock:
            latest = dict(self.update_latest) if self.update_latest else None
            last_src_upd = dict(self.last_source_update) if self.last_source_update else None
            needs_reinstall = False
            resolved_update = _resolve_platform_update_info(latest, eff_client, target_arch=eff_arch)
            if latest:
                needs_reinstall = _needs_reinstall_for_update(
                    config.APP_VERSION_CODE,
                    bool(latest.get("requires_reinstall", False)),
                    int(latest.get("min_compatible_version_code", 0) or 0),
                    int(latest.get("version_code", 0) or 0),
                )
                latest["needs_reinstall"] = needs_reinstall
                latest["resolved_platform"] = resolved_update["platform"]
                latest["resolved_platform_key"] = resolved_update.get("platform_key", resolved_update["platform"])
                latest["resolved_arch"] = resolved_update.get("arch", "")
                latest["resolved_download_url"] = resolved_update["download_url"]
                latest["resolved_file_name"] = resolved_update["file_name"]
                latest["resolved_sha256"] = resolved_update["sha256"]
                latest["resolved_size_bytes"] = resolved_update["size_bytes"]
                latest["download_url"] = resolved_update["download_url"]
            return {
                "current_version_code": config.APP_VERSION_CODE,
                "current_version_name": config.APP_VERSION_NAME,
                "can_install_packages": False,
                "is_desktop": self.is_desktop,
                "host_platform": host_plat,
                "host_platform_info": self.platform_info,
                "client_platform": eff_client,
                "client_arch": eff_arch,
                "client_platform_key": resolve_platform_key(eff_client, eff_arch),
                "os_arch": os_arch,
                "app_arch": app_arch,
                "arch_mismatch": arch_mismatch,
                "is_remote_client": bool(is_remote_client),
                "is_windows": eff_client == "windows",
                "is_android_host": host_plat == "android",
                "is_frozen": bool(getattr(sys, "frozen", False)),
                "arch_bits": config.ARCH_BITS,
                "edition_label": config.RUNTIME_EDITION_LABEL,
                "project_dir": str(src_dir or config.BASE_DIR),
                "can_update_source": (src_dir is not None) and (not is_remote_client) and (host_plat == "windows"),
                "source_zip_url": config.UPDATE_GITHUB_SOURCE_ZIP_URL,
                "recommended_build_cmd": win_build["recommended_build_cmd"],
                "build_commands": win_build["build_commands"],
                "build_steps": win_build["build_steps"],
                "last_source_update": last_src_upd,
                "source_url": self.update_source_url,
                "has_token": bool(self.update_auth_token),
                "auto_check": self.update_auto_check,
                "auto_download": self.update_auto_download,
                "latest": latest,
                "resolved_update": resolved_update,
                "has_update": bool(
                    latest
                    and _is_newer_version(
                        str(latest.get("version_name", "")),
                        int(latest.get("version_code", 0) or 0),
                    )
                ),
                "needs_reinstall": needs_reinstall,
                "requires_reinstall": bool(latest.get("requires_reinstall", False)) if latest else False,
                "min_compatible_version_code": int(latest.get("min_compatible_version_code", 0) or 0) if latest else 0,
                "reinstall_notice": str(latest.get("reinstall_notice", "")) if latest else "",
                "last_message": self.update_last_message,
                "last_installed_version": self._get_profile_installed_version(),
            }

    def _profile_version_file(self) -> Path:
        p = config.BASE_DIR / "_app_profile" / "installed_version.json"
        return p

    def _lan_profile_file(self) -> Path:
        return config.BASE_DIR / "_app_profile" / "lan_profile.json"

    def _load_lan_profile(self) -> tuple[bool, str]:
        """Load persisted Wi-Fi Share state and 6-digit LAN PIN from _app_profile/lan_profile.json."""
        fp = self._lan_profile_file()
        lan_enabled = False
        lan_pin = ""
        needs_save = False
        try:
            if fp.is_file():
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    lan_enabled = bool(data.get("lan_enabled", False))
                    raw_pin = str(data.get("lan_pin", "") or "").strip()
                    if len(raw_pin) == 6 and raw_pin.isdigit():
                        lan_pin = raw_pin
        except Exception:
            pass
        if not lan_pin:
            lan_pin = f"{secrets.randbelow(900000) + 100000}"
            needs_save = True
        if needs_save:
            self._save_lan_profile(lan_enabled=lan_enabled, lan_pin=lan_pin)
        return lan_enabled, lan_pin

    def _save_lan_profile(self, lan_enabled: Optional[bool] = None, lan_pin: Optional[str] = None) -> None:
        """Persist Wi-Fi Share enabled flag and LAN PIN so iPhone/iPad Shortcuts reconnect seamlessly."""
        enabled_val = self.lan_enabled if lan_enabled is None else bool(lan_enabled)
        pin_val = self.lan_pin if lan_pin is None else str(lan_pin).strip()
        try:
            fp = self._lan_profile_file()
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(
                json.dumps({"lan_enabled": enabled_val, "lan_pin": pin_val}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def set_lan_enabled(self, enabled: bool) -> dict[str, Any]:
        with self.lock:
            self.lan_enabled = bool(enabled)
            self._save_lan_profile()
            return {
                "ok": True,
                "lan_enabled": self.lan_enabled,
                "pin": self.lan_pin,
                "message": t("web_lan_enabled") if self.lan_enabled else t("web_lan_disabled"),
            }

    def _get_profile_installed_version(self) -> str:
        try:
            fp = self._profile_version_file()
            if fp.is_file():
                data = json.loads(fp.read_text(encoding="utf-8"))
                return str(data.get("version_name", "") or "").strip()
        except Exception:
            pass
        return ""

    def save_profile_installed_version(self, version_name: str = "") -> dict[str, Any]:
        ver = (version_name or config.APP_VERSION_NAME).strip()
        try:
            fp = self._profile_version_file()
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(
                json.dumps({"version_name": ver, "version_code": config.APP_VERSION_CODE}, ensure_ascii=False),
                encoding="utf-8",
            )
            return {"ok": True, "version_name": ver}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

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
            self.update_last_message = t("web_update_settings_saved")
        out = self.get_update_status()
        out["ok"] = True
        out["message"] = self.update_last_message
        return out

    def check_for_updates(
        self,
        source_url: str = "",
        client_platform: str = "",
        is_remote_client: bool = False,
        client_arch: str = "",
    ) -> dict[str, Any]:
        host_plat = _detect_host_platform()
        os_arch = _detect_windows_os_arch()
        eff_client = _normalize_platform_name(client_platform) or host_plat
        eff_arch = _normalize_arch_bits(client_arch) or os_arch
        arch_mismatch = (host_plat == "windows") and (not is_remote_client) and (os_arch != config.ARCH_BITS)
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
                    rel_url = _sanitize_http_url(data.get("html_url"), config.UPDATE_REPO_URL)
                    plats = _build_platforms_from_github_release(data, rel_url)
                    candidates.append({
                        "version_name": vname,
                        "version_code": 0,
                        "notes": str(data.get("body") or data.get("name") or "").strip()[:500],
                        "download_url": plats["windows"]["downloadUrl"],
                        "windows_download_url": plats["windows"]["downloadUrl"],
                        "windows_filename": plats["windows"]["fileName"],
                        "apk_download_url": plats["android"]["downloadUrl"],
                        "apk_filename": plats["android"]["fileName"],
                        "platforms": plats,
                        "release_url": rel_url,
                        "published_at": str(data.get("published_at") or ""),
                    })
                elif "versionName" in data or "versionCode" in data:
                    # PhotoOrganizerAI update.json manifest payload
                    vname = str(data.get("versionName") or "").lstrip("vV").strip()
                    vcode = int(data.get("versionCode") or 0)
                    rel_url = _sanitize_http_url(
                        data.get("releaseUrl") or data.get("release_url"),
                        f"https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v{vname}" if vname else config.UPDATE_REPO_URL,
                    )
                    plats = _build_platforms_from_manifest(data, rel_url)
                    req_reinstall = bool(data.get("requires_reinstall", data.get("requiresReinstall", False)))
                    min_compat = int(data.get("min_compatible_version_code", data.get("minCompatibleVersionCode", 0)) or 0)
                    reinstall_notice = str(data.get("reinstall_notice", data.get("reinstallNotice", "")) or "").strip()
                    candidates.append({
                        "version_name": vname,
                        "version_code": vcode,
                        "notes": str(data.get("notes") or "").strip()[:500],
                        "download_url": plats["windows"]["downloadUrl"] if self.is_desktop else plats["android"]["downloadUrl"],
                        "windows_download_url": plats["windows"]["downloadUrl"],
                        "windows_filename": plats["windows"]["fileName"],
                        "apk_download_url": plats["android"]["downloadUrl"],
                        "apk_filename": plats["android"]["fileName"],
                        "platforms": plats,
                        "release_url": rel_url,
                        "published_at": str(data.get("publishedAt") or ""),
                        "requires_reinstall": req_reinstall,
                        "min_compatible_version_code": min_compat,
                        "reinstall_notice": reinstall_notice,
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
                "host_platform": host_plat,
                "client_platform": eff_client,
                "is_remote_client": bool(is_remote_client),
                "message": msg,
            }

        # Pick the highest version across all reachable sources
        best = dict(candidates[0])
        best["platforms"] = {k: dict(v) for k, v in (best.get("platforms") or {}).items()}
        for c in candidates[1:]:
            if _is_newer_version(c["version_name"], c["version_code"], best["version_name"], best["version_code"]):
                best = dict(c)
                best["platforms"] = {k: dict(v) for k, v in (c.get("platforms") or {}).items()}

        # Merge platform assets & keystore migration metadata across same-version candidates (e.g. Releases API + update.json)
        for c in candidates:
            if not best.get("min_compatible_version_code") and c.get("min_compatible_version_code"):
                best["min_compatible_version_code"] = int(c["min_compatible_version_code"])
            if not best.get("requires_reinstall") and c.get("requires_reinstall"):
                best["requires_reinstall"] = bool(c["requires_reinstall"])
            if not best.get("reinstall_notice") and c.get("reinstall_notice"):
                best["reinstall_notice"] = str(c["reinstall_notice"])
            if c.get("version_name") == best.get("version_name") and isinstance(c.get("platforms"), dict):
                for pk, pv in c["platforms"].items():
                    if not isinstance(pv, dict):
                        continue
                    cur_pv = best["platforms"].setdefault(pk, {})
                    for fld in ("fileName", "exeFileName", "sha256", "sizeBytes", "arch", "sourceZipUrl", "releaseUrl", "installMode"):
                        if not cur_pv.get(fld) and pv.get(fld):
                            cur_pv[fld] = pv[fld]
                    cand_dl = str(pv.get("downloadUrl") or "")
                    cur_dl = str(cur_pv.get("downloadUrl") or "")
                    if cand_dl and (not cur_dl or cur_dl == best.get("release_url") or cur_dl == config.UPDATE_REPO_URL):
                        if pk in ("windows", "win64", "win32") and not _is_apk_url(cand_dl):
                            cur_pv["downloadUrl"] = cand_dl
                        elif pk == "android" and not _is_windows_binary_url(cand_dl):
                            cur_pv["downloadUrl"] = cand_dl
                        elif pk in ("macos", "ios") and not _is_apk_url(cand_dl) and not _is_windows_binary_url(cand_dl):
                            cur_pv["downloadUrl"] = cand_dl

        best.setdefault("requires_reinstall", False)
        best.setdefault("min_compatible_version_code", 0)
        best.setdefault("reinstall_notice", "")

        has_upd = _is_newer_version(best["version_name"], best["version_code"])
        needs_reinstall = _needs_reinstall_for_update(
            config.APP_VERSION_CODE,
            bool(best.get("requires_reinstall", False)),
            int(best.get("min_compatible_version_code", 0) or 0),
            int(best.get("version_code", 0) or 0),
        )
        resolved = _resolve_platform_update_info(best, eff_client, target_arch=eff_arch)
        best["has_update"] = has_upd
        best["needs_reinstall"] = needs_reinstall
        best["resolved_platform"] = resolved["platform"]
        best["resolved_platform_key"] = resolved.get("platform_key", resolved["platform"])
        best["resolved_arch"] = resolved.get("arch", "")
        best["resolved_download_url"] = resolved["download_url"]
        best["resolved_file_name"] = resolved["file_name"]
        best["resolved_sha256"] = resolved["sha256"]
        best["resolved_size_bytes"] = resolved["size_bytes"]
        best["download_url"] = resolved["download_url"]
        if best["platforms"].get("windows", {}).get("downloadUrl"):
            best["windows_download_url"] = best["platforms"]["windows"]["downloadUrl"]
            best["windows_filename"] = best["platforms"]["windows"].get("fileName", "")
        if best["platforms"].get("win32", {}).get("downloadUrl"):
            best["win32_download_url"] = best["platforms"]["win32"]["downloadUrl"]
            best["win32_filename"] = best["platforms"]["win32"].get("fileName", "")
        if best["platforms"].get("android", {}).get("downloadUrl"):
            best["apk_download_url"] = best["platforms"]["android"]["downloadUrl"]
            best["apk_filename"] = best["platforms"]["android"].get("fileName", "")

        if has_upd:
            if needs_reinstall:
                msg = f"⚠️ พบเวอร์ชันใหม่ v{best['version_name']} (ปัจจุบัน v{config.APP_VERSION_NAME}) — ต้องถอนการติดตั้งตัวเก่า 1 ครั้งก่อนติดตั้งใหม่"
            else:
                msg = f"🎉 พบเวอร์ชันใหม่ v{best['version_name']} สำหรับ {resolved['platform_key'].upper()} (ปัจจุบัน v{config.APP_VERSION_NAME})"
        else:
            msg = f"✅ เป็นเวอร์ชันล่าสุดแล้ว (v{config.APP_VERSION_NAME})"

        with self.lock:
            self.update_latest = best
            self.update_last_message = msg
            self.update_last_checked = time.time()

        return {
            "ok": True,
            "has_update": has_upd,
            "needs_reinstall": needs_reinstall,
            "requires_reinstall": bool(best.get("requires_reinstall", False)),
            "min_compatible_version_code": int(best.get("min_compatible_version_code", 0) or 0),
            "reinstall_notice": str(best.get("reinstall_notice", "")),
            "current_version_name": config.APP_VERSION_NAME,
            "current_version_code": config.APP_VERSION_CODE,
            "host_platform": host_plat,
            "host_platform_info": self.platform_info,
            "client_platform": eff_client,
            "client_arch": eff_arch,
            "client_platform_key": resolved.get("platform_key", resolve_platform_key(eff_client, eff_arch)),
            "os_arch": os_arch,
            "app_arch": config.ARCH_BITS,
            "arch_mismatch": arch_mismatch,
            "is_remote_client": bool(is_remote_client),
            "is_windows": eff_client == "windows",
            "is_desktop": self.is_desktop,
            "resolved_update": resolved,
            "latest": best,
            "message": msg,
        }

    def update_windows_source(
        self,
        source_zip_url: str = "",
        target_dir: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Download latest GitHub main branch ZIP and overwrite project source without git.exe."""
        resolved_target = target_dir.resolve() if target_dir is not None else _resolve_source_project_dir()
        win_build = _windows_build_instructions()
        if resolved_target is None or not resolved_target.is_dir():
            msg = (
                "ไม่พบโฟลเดอร์ซอร์สโค้ด (web_app.py / config.py) สำหรับเขียนทับ — "
                "หากรันจากไฟล์ .exe เดี่ยว กรุณาแตกไฟล์ซอร์สโค้ดจาก GitHub main แล้วรัน build_win64.bat หรือ build_win32.bat"
            )
            with self.lock:
                self.update_last_message = msg
            return {
                "ok": False,
                "message": msg,
                "source_zip_url": config.UPDATE_GITHUB_SOURCE_ZIP_URL,
                **win_build,
            }

        with self.lock:
            token = self.update_auth_token

        zip_url = (source_zip_url or "").strip()
        if not zip_url:
            zip_url = config.UPDATE_GITHUB_API_ZIPBALL_URL if token else config.UPDATE_GITHUB_SOURCE_ZIP_URL

        headers = {
            "User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}",
            "Accept": "application/vnd.github+json, application/zip, */*",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            req = urllib.request.Request(zip_url, headers=headers)
            with secure_urlopen(req, context=build_strict_ssl_context(), timeout=60.0) as resp:
                zip_bytes = resp.read()
        except SecurityPolicyError as exc:
            msg = f"บล็อกการอัปเดตจากแหล่งที่ไม่ปลอดภัย: {redact_secrets(exc)}"
            with self.lock:
                self.update_last_message = msg
            return {
                "ok": False,
                "security_alert": True,
                "message": msg,
                "source_zip_url": zip_url,
                "project_dir": str(resolved_target),
                **win_build,
            }
        except Exception as exc:
            msg = f"ดาวน์โหลดซอร์สโค้ดล่าสุดจาก GitHub main ไม่สำเร็จ: {redact_secrets(exc)}"
            with self.lock:
                self.update_last_message = msg
            return {
                "ok": False,
                "message": msg,
                "source_zip_url": zip_url,
                "project_dir": str(resolved_target),
                **win_build,
            }

        try:
            apply_res = _apply_source_zip_update(zip_bytes, resolved_target)
        except Exception as exc:
            msg = f"แตกไฟล์อัปเดตซอร์สโค้ดไม่สำเร็จ: {exc}"
            with self.lock:
                self.update_last_message = msg
            return {
                "ok": False,
                "message": msg,
                "source_zip_url": zip_url,
                "project_dir": str(resolved_target),
                **win_build,
            }

        new_ver = str(apply_res.get("new_version") or config.APP_VERSION_NAME)
        updated_count = int(apply_res.get("updated_count") or 0)
        skipped_count = int(apply_res.get("skipped_count") or 0)
        errs = list(apply_res.get("errors") or [])
        rec_bat = win_build["recommended_build_cmd"]
        msg = (
            f"✅ อัปเดตซอร์สโค้ดจาก GitHub (main) สำเร็จ {updated_count} ไฟล์ → v{new_ver} "
            f"(ไม่ต้องใช้ git.exe) — รัน {rec_bat} เพื่อบิลด์ไฟล์ .exe ใหม่ หรือรีสตาร์ทเว็บแอป"
        )
        if errs:
            msg += f" (ข้ามไฟล์ที่ถูกล็อก {len(errs)} ไฟล์)"

        result = {
            "ok": True,
            "mode": "windows_source_update",
            "updated_files": updated_count,
            "skipped_files": skipped_count,
            "errors": errs,
            "previous_version": config.APP_VERSION_NAME,
            "new_version": new_ver,
            "project_dir": str(resolved_target),
            "source_zip_url": zip_url,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": msg,
            **win_build,
        }
        with self.lock:
            self.last_source_update = dict(result)
            self.update_last_message = msg
        return result

    def windows_self_update(
        self,
        client_arch: str = "",
        app_dir: Optional[Path] = None,
        exe_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Download matching Windows onedir .zip, launch external %TEMP% updater, and exit cleanly."""
        if os.name != "nt":
            return {"ok": False, "message": "Windows self-update รองรับเฉพาะระบบปฏิบัติการ Windows"}

        eff_arch = _normalize_arch_bits(client_arch) or _detect_windows_os_arch()
        plat_key = "win32" if eff_arch == "32bit" else "win64"

        with self.lock:
            latest = dict(self.update_latest) if self.update_latest else None
            token = self.update_auth_token
        if not latest:
            chk = self.check_for_updates(client_platform="windows", client_arch=eff_arch)
            if chk.get("ok") and chk.get("latest"):
                latest = dict(chk["latest"])

        resolved = _resolve_platform_update_info(latest, "windows", target_arch=eff_arch)
        dl_url = str(resolved.get("download_url") or "").strip()
        release_url = str(resolved.get("release_url") or config.UPDATE_REPO_URL).strip()
        expected_sha = str(resolved.get("sha256") or "").strip().lower()

        if not dl_url or _is_apk_url(dl_url) or not dl_url.lower().endswith(".zip"):
            try:
                webbrowser.open(release_url)
            except Exception:
                pass
            return {
                "ok": False,
                "platform": "windows",
                "platform_key": plat_key,
                "release_url": release_url,
                "message": f"ไม่พบไฟล์ .zip สำหรับ {plat_key} — เปิดหน้า GitHub Releases ให้ดาวน์โหลดเองแล้วครับ",
            }

        tmp_zip = Path(tempfile.gettempdir()) / f"PhotoOrganizerAI_update_{plat_key}.zip"
        headers = {
            "User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}",
            "Accept": "application/octet-stream, application/zip, */*",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            ctx = build_strict_ssl_context()
            req = urllib.request.Request(dl_url, headers=headers)
            with secure_urlopen(req, timeout=240, context=ctx) as resp, tmp_zip.open("wb") as out_f:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    out_f.write(chunk)

            if expected_sha:
                sha_ok, _, sha_msg = verify_sha256(tmp_zip, expected_sha, require_expected=True)
                if not sha_ok:
                    tmp_zip.unlink(missing_ok=True)
                    return {
                        "ok": False,
                        "security_alert": True,
                        "platform": "windows",
                        "platform_key": plat_key,
                        "message": f"ตรวจสอบ SHA-256 ไม่ผ่านสำหรับแพ็กเกจ {plat_key}: {sha_msg}",
                    }
        except SecurityPolicyError as exc:
            tmp_zip.unlink(missing_ok=True)
            return {
                "ok": False,
                "security_alert": True,
                "platform": "windows",
                "platform_key": plat_key,
                "message": f"บล็อกแพ็กเกจอัปเดตที่ไม่ปลอดภัย: {redact_secrets(exc)}",
            }
        except Exception as exc:
            tmp_zip.unlink(missing_ok=True)
            try:
                webbrowser.open(release_url)
            except Exception:
                pass
            return {
                "ok": False,
                "platform": "windows",
                "platform_key": plat_key,
                "release_url": release_url,
                "message": f"ดาวน์โหลดแพ็กเกจอัปเดตไม่สำเร็จ ({redact_secrets(exc)}) — เปิดหน้า GitHub Releases ให้แล้วครับ",
            }

        resolved_exe = (
            exe_path.resolve()
            if exe_path is not None
            else (
                Path(sys.executable).resolve()
                if getattr(sys, "frozen", False)
                else (config.BASE_DIR / "dist" / ("PhotoOrganizerAI_32bit" if plat_key == "win32" else "PhotoOrganizerAI") / ("PhotoOrganizerAI_32bit.exe" if plat_key == "win32" else "PhotoOrganizerAI.exe"))
            )
        )
        resolved_app_dir = app_dir.resolve() if app_dir is not None else resolved_exe.parent

        try:
            launch_res = write_and_launch_windows_updater(
                zip_path=tmp_zip,
                app_dir=resolved_app_dir,
                exe_path=resolved_exe,
                target_pid=os.getpid(),
                release_url=release_url,
            )
        except Exception as exc:
            return {
                "ok": False,
                "platform": "windows",
                "platform_key": plat_key,
                "release_url": release_url,
                "message": f"ไม่สามารถเริ่มตัวอัปเดตภายนอกได้: {redact_secrets(exc)}",
            }

        msg = "✅ ดาวน์โหลดอัปเดตเรียบร้อย กำลังปิดโปรแกรมเพื่อติดตั้งทับและเปิดใหม่โดยอัตโนมัติ (รักษา cache.db เดิมไว้ครบถ้วน)"
        with self.lock:
            self.update_last_message = msg

        if callable(self.shutdown_callback):
            threading.Timer(0.5, self.shutdown_callback).start()

        return {
            "ok": True,
            "mode": "windows_self_update",
            "restarting": True,
            "platform": "windows",
            "platform_key": plat_key,
            "file_name": resolved.get("file_name", ""),
            "log_path": launch_res.get("log_path", ""),
            "message": msg,
        }

    def trigger_update_action(self, mode: str = "", client_platform: str = "", client_arch: str = "") -> dict[str, Any]:
        if mode == "source":
            return self.update_windows_source()
        eff_client = _normalize_platform_name(client_platform) or _detect_host_platform()
        eff_arch = _normalize_arch_bits(client_arch) or _detect_windows_os_arch()
        if eff_client == "windows" and (
            mode == "self_update" or (mode != "download" and getattr(sys, "frozen", False))
        ):
            return self.windows_self_update(client_arch=eff_arch)
        with self.lock:
            latest = dict(self.update_latest) if self.update_latest else None
        resolved = _resolve_platform_update_info(latest, eff_client, target_arch=eff_arch)
        url = resolved["download_url"]
        try:
            webbrowser.open(url)
            return {
                "ok": True,
                "platform": resolved["platform"],
                "platform_key": resolved.get("platform_key", resolved["platform"]),
                "opened_url": url,
                "file_name": resolved["file_name"],
                "message": f"เปิดลิงก์ดาวน์โหลดสำหรับ {resolved.get('platform_key', resolved['platform']).upper()} แล้วครับ",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": resolved["platform"],
                "opened_url": url,
                "message": f"เปิดลิงก์ไม่สำเร็จ: {exc}",
            }

    def recover_architecture_package(
        self,
        target_arch: str = "",
        install_root: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Architecture Mismatch Auto-Recovery: fetch matching win64/win32 package from update.json & extract."""
        desired_arch = _normalize_arch_bits(target_arch) or _detect_windows_os_arch()
        plat_key = "win32" if desired_arch == "32bit" else "win64"
        chk = self.check_for_updates(client_platform="windows", client_arch=desired_arch)
        if not chk.get("ok") or not chk.get("latest"):
            return {
                "ok": False,
                "target_arch": desired_arch,
                "platform_key": plat_key,
                "message": chk.get("message") or "ไม่สามารถดึงข้อมูลแพ็กเกจจาก update.json ได้",
            }
        resolved = _resolve_platform_update_info(chk["latest"], "windows", target_arch=desired_arch)
        dl_url = str(resolved.get("download_url") or "")
        expected_sha = str(resolved.get("sha256") or "").strip().lower()
        if not dl_url or _is_apk_url(dl_url) or not dl_url.lower().endswith(".zip"):
            return {
                "ok": False,
                "target_arch": desired_arch,
                "platform_key": plat_key,
                "download_url": dl_url,
                "message": f"ไม่พบไฟล์ .zip สำหรับ {plat_key} ใน update.json (กรุณาดาวน์โหลดจาก GitHub Releases)",
            }
        dest_root = (install_root or (config.BASE_DIR / "dist")).resolve()
        dest_root.mkdir(parents=True, exist_ok=True)
        tmp_zip = dest_root / f"_recover_{plat_key}.zip"
        try:
            ctx = build_strict_ssl_context()
            req = urllib.request.Request(dl_url, headers={"User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}"})
            with secure_urlopen(req, timeout=180, context=ctx) as resp, tmp_zip.open("wb") as out_f:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    out_f.write(chunk)
            sha_ok, actual_sha, sha_msg = verify_sha256(tmp_zip, expected_sha, require_expected=True)
            if not sha_ok:
                tmp_zip.unlink(missing_ok=True)
                return {
                    "ok": False,
                    "security_alert": True,
                    "target_arch": desired_arch,
                    "platform_key": plat_key,
                    "message": f"ตรวจสอบ SHA-256 ไม่ผ่านสำหรับแพ็กเกจ {plat_key}: {sha_msg}",
                }
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                for info in zf.infolist():
                    norm = info.filename.replace("\\", "/")
                    if norm.startswith("/") or ".." in Path(norm).parts:
                        continue
                    try:
                        target_path = safe_join_within(dest_root, norm)
                    except SecurityPolicyError:
                        continue
                    if info.is_dir():
                        target_path.mkdir(parents=True, exist_ok=True)
                    else:
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src_f, target_path.open("wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f, length=262144)
            tmp_zip.unlink(missing_ok=True)
            exe_rel = (
                "PhotoOrganizerAI_32bit/PhotoOrganizerAI_32bit.exe"
                if plat_key == "win32"
                else "PhotoOrganizerAI/PhotoOrganizerAI.exe"
            )
            exe_path = dest_root / exe_rel
            msg = f"✅ สลับและกู้คืนแพ็กเกจ {plat_key.upper()} ({desired_arch}) เรียบร้อยแล้วที่ {exe_path}"
            with self.lock:
                self.update_last_message = msg
            return {
                "ok": True,
                "target_arch": desired_arch,
                "platform_key": plat_key,
                "download_url": dl_url,
                "sha256": actual_sha,
                "extracted_dir": str(dest_root),
                "exe_path": str(exe_path),
                "message": msg,
            }
        except SecurityPolicyError as exc:
            tmp_zip.unlink(missing_ok=True)
            return {
                "ok": False,
                "security_alert": True,
                "target_arch": desired_arch,
                "platform_key": plat_key,
                "download_url": dl_url,
                "message": f"บล็อกแพ็กเกจอัปเดตที่ไม่ปลอดภัย ({plat_key}): {redact_secrets(exc)}",
            }
        except Exception as exc:
            tmp_zip.unlink(missing_ok=True)
            return {
                "ok": False,
                "target_arch": desired_arch,
                "platform_key": plat_key,
                "download_url": dl_url,
                "message": f"กู้คืนแพ็กเกจ {plat_key} ไม่สำเร็จ: {redact_secrets(exc)}",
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

    def save_uploaded_photo(
        self,
        device: str,
        folder: str,
        filename: str,
        data: bytes,
        content_type: str = "",
    ) -> dict[str, Any]:
        safe_dev = sanitize_filename(device or "External", default="External", max_len=40)
        safe_sub = sanitize_filename(folder, default="", max_len=50) if (folder or "").strip() else ""
        safe_name = sanitize_filename(filename or f"photo_{int(time.time()*1000)}.jpg", default=f"photo_{int(time.time()*1000)}.jpg")
        if is_excluded_video_file(safe_name, mime_type=content_type):
            return {
                "ok": False,
                "skipped": True,
                "message": f"ข้ามไฟล์วิดีโอ ({safe_name}) — รองรับเฉพาะไฟล์รูปภาพเท่านั้น",
            }
        valid_img, magic_fmt, magic_err = validate_image_bytes(data, max_size_bytes=MAX_IMAGE_FILE_BYTES)
        if not valid_img:
            return {
                "ok": False,
                "security_alert": True,
                "message": f"ปฏิเสธไฟล์ {safe_name}: {magic_err}",
            }
        if not is_supported_image_file(safe_name):
            ext_map = {
                "jpeg": ".jpg",
                "png": ".png",
                "webp": ".webp",
                "gif": ".gif",
                "heic": ".heic",
                "avif": ".avif",
                "bmp": ".bmp",
                "tiff_or_raw": ".tif",
                "raw": ".raw",
                "jxl": ".jxl",
            }
            safe_name = safe_name + ext_map.get(magic_fmt or "jpeg", ".jpg")
        imp_root = _external_import_root()
        top_dir = safe_join_within(imp_root, safe_dev)
        target_dir = safe_join_within(top_dir, safe_sub) if safe_sub else top_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        resolved_target = str(target_dir.resolve())
        self.session_imported_paths.add(resolved_target)
        self.session_imported_paths.add(str(top_dir.resolve()))
        self.last_imported_path = resolved_target
        self.last_imported_label = f"{safe_dev}/{safe_sub}" if safe_sub else safe_dev
        self.external_import_ver += 1
        dest = safe_join_within(target_dir, safe_name)
        if dest.exists():
            stem, suf = dest.stem, dest.suffix
            idx = 1
            while dest.exists():
                dest = safe_join_within(target_dir, f"{stem}_{idx}{suf}")
                idx += 1
        dest.write_bytes(data)
        return {"ok": True, "saved_path": str(dest), "folder_path": str(target_dir), "detected_format": magic_fmt}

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

    @staticmethod
    def _parse_webdav_propfind_xml(xml_txt: str, cur_url: str) -> list[dict[str, Any]]:
        """Parse WebDAV multistatus XML into [{url, is_dir, content_type}]."""
        entries: list[dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_txt.encode("utf-8", errors="replace"))
            for elem in root.iter():
                if elem.tag.split("}")[-1].lower() != "response":
                    continue
                href_val = ""
                is_dir = False
                ctype = ""
                for child in elem.iter():
                    local = child.tag.split("}")[-1].lower()
                    if local == "href" and child.text and not href_val:
                        href_val = child.text.strip()
                    elif local == "collection":
                        is_dir = True
                    elif local == "getcontenttype" and child.text and not ctype:
                        ctype = child.text.strip()
                if not href_val:
                    continue
                full_url = urllib.parse.urljoin(cur_url, href_val)
                if href_val.endswith("/"):
                    is_dir = True
                entries.append({"url": full_url, "is_dir": is_dir, "content_type": ctype})
        except Exception:
            for href in re.findall(r"<[^>]*href[^>]*>([^<]+)</[^>]*href>", xml_txt, flags=re.IGNORECASE):
                hv = href.strip()
                if not hv:
                    continue
                full_url = urllib.parse.urljoin(cur_url, hv)
                entries.append({"url": full_url, "is_dir": hv.endswith("/"), "content_type": ""})
        return entries

    @staticmethod
    def _safe_rel_path_from_url(base_url: str, item_url: str) -> str:
        """Compute a safe POSIX relative path under base_url (no path traversal)."""
        base_p = urllib.parse.unquote(urllib.parse.urlparse(base_url).path).rstrip("/")
        item_p = urllib.parse.unquote(urllib.parse.urlparse(item_url).path).rstrip("/")
        if base_p and item_p.startswith(base_p + "/"):
            rel = item_p[len(base_p) + 1 :]
        elif not base_p:
            rel = item_p.lstrip("/")
        else:
            rel = Path(item_p).name
        safe_parts: list[str] = []
        for part in rel.split("/"):
            p_clean = part.strip()
            if not p_clean or p_clean in (".", ".."):
                continue
            p_clean = re.sub(r'[<>:"\\|?*\x00-\x1f]', "_", p_clean)
            if p_clean:
                safe_parts.append(p_clean)
        return "/".join(safe_parts)

    def pull_from_remote_http(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        device_name: str = "RemotePC",
        max_files: int = 2000,
    ) -> dict[str, Any]:
        base_url = (base_url or "").strip()
        if not base_url.startswith(("http://", "https://")):
            return {"ok": False, "message": "URL ต้องขึ้นต้นด้วย http:// หรือ https://"}
        if not base_url.endswith("/"):
            base_url += "/"
        headers = {"User-Agent": "PhotoOrganizerAI/1.8"}
        if username:
            tok = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {tok}"

        base_parsed = urllib.parse.urlparse(base_url)
        base_origin = f"{base_parsed.scheme}://{base_parsed.netloc}"
        base_path_norm = base_parsed.path.rstrip("/") + "/"

        image_items: list[tuple[str, str]] = []  # (full_url, rel_posix)
        seen_files: set[str] = set()
        skipped_videos = 0
        webdav_ok = False
        last_err = ""

        def _is_under_base(candidate_url: str) -> bool:
            cp = urllib.parse.urlparse(candidate_url)
            if f"{cp.scheme}://{cp.netloc}" != base_origin:
                return False
            cpath = cp.path or "/"
            return cpath == base_path_norm.rstrip("/") or cpath.startswith(base_path_norm)

        def _norm_dir_url(u: str) -> str:
            p = urllib.parse.urlparse(u)
            path_part = p.path if p.path.endswith("/") else (p.path + "/")
            return urllib.parse.urlunparse((p.scheme, p.netloc, path_part, "", "", ""))

        # 1. Try recursive WebDAV PROPFIND (Depth: infinity first, fallback to recursive Depth: 1 BFS)
        try:
            req_inf = urllib.request.Request(
                base_url,
                method="PROPFIND",
                headers={**headers, "Depth": "infinity"},
            )
            with urllib.request.urlopen(req_inf, timeout=15) as resp:
                xml_txt = resp.read().decode("utf-8", errors="replace")
            webdav_ok = True
            for ent in self._parse_webdav_propfind_xml(xml_txt, base_url):
                full = ent["url"]
                if ent["is_dir"] or not _is_under_base(full):
                    continue
                rel = self._safe_rel_path_from_url(base_url, full)
                if not rel or full in seen_files:
                    continue
                if is_excluded_video_file(rel, mime_type=ent["content_type"]):
                    skipped_videos += 1
                    continue
                if is_supported_image_file(rel, mime_type=ent["content_type"]):
                    seen_files.add(full)
                    image_items.append((full, rel))
        except Exception as exc_inf:
            last_err = str(exc_inf)
            # Fallback: recursive BFS PROPFIND with Depth: 1 (for WebDAV servers that disable Depth: infinity)
            dir_queue: list[tuple[str, int]] = [(_norm_dir_url(base_url), 0)]
            visited_dirs: set[str] = set()
            while dir_queue:
                cur_dir_url, depth = dir_queue.pop(0)
                if cur_dir_url in visited_dirs or depth > 24:
                    continue
                visited_dirs.add(cur_dir_url)
                try:
                    req_d1 = urllib.request.Request(
                        cur_dir_url,
                        method="PROPFIND",
                        headers={**headers, "Depth": "1"},
                    )
                    with urllib.request.urlopen(req_d1, timeout=12) as resp:
                        xml_txt = resp.read().decode("utf-8", errors="replace")
                    webdav_ok = True
                except Exception as exc_d1:
                    last_err = str(exc_d1)
                    if not webdav_ok:
                        break
                    continue

                for ent in self._parse_webdav_propfind_xml(xml_txt, cur_dir_url):
                    full = ent["url"]
                    if not _is_under_base(full):
                        continue
                    if ent["is_dir"]:
                        sub_url = _norm_dir_url(full)
                        if sub_url != cur_dir_url and sub_url not in visited_dirs:
                            dir_queue.append((sub_url, depth + 1))
                        continue
                    rel = self._safe_rel_path_from_url(base_url, full)
                    if not rel or full in seen_files:
                        continue
                    if is_excluded_video_file(rel, mime_type=ent["content_type"]):
                        skipped_videos += 1
                        continue
                    if is_supported_image_file(rel, mime_type=ent["content_type"]):
                        seen_files.add(full)
                        image_items.append((full, rel))

        # 2. Fallback: recursive HTML directory listing if server does not speak WebDAV PROPFIND
        if not webdav_ok:
            html_queue: list[tuple[str, int]] = [(_norm_dir_url(base_url), 0)]
            visited_html: set[str] = set()
            html_any_ok = False
            while html_queue:
                cur_dir_url, depth = html_queue.pop(0)
                if cur_dir_url in visited_html or depth > 24:
                    continue
                visited_html.add(cur_dir_url)
                try:
                    req = urllib.request.Request(cur_dir_url, headers=headers)
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        html_txt = resp.read().decode("utf-8", errors="replace")
                    html_any_ok = True
                except Exception as exc:
                    last_err = str(exc)
                    if not html_any_ok:
                        return {"ok": False, "message": f"เชื่อมต่อไม่สำเร็จ: {exc}"}
                    continue
                for href in re.findall(r'href=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE):
                    hv = href.strip()
                    if not hv or hv.startswith(("?", "#", "mailto:", "javascript:")):
                        continue
                    full = urllib.parse.urljoin(cur_dir_url, hv)
                    if not _is_under_base(full):
                        continue
                    if hv.endswith("/"):
                        sub_url = _norm_dir_url(full)
                        if sub_url != cur_dir_url and sub_url not in visited_html:
                            html_queue.append((sub_url, depth + 1))
                        continue
                    rel = self._safe_rel_path_from_url(base_url, full)
                    if not rel or full in seen_files:
                        continue
                    if is_excluded_video_file(rel):
                        skipped_videos += 1
                        continue
                    if is_supported_image_file(rel):
                        seen_files.add(full)
                        image_items.append((full, rel))

        if not image_items:
            vid_note = f" (ข้ามไฟล์วิดีโอ {skipped_videos} ไฟล์)" if skipped_videos else ""
            return {
                "ok": False,
                "skipped_videos": skipped_videos,
                "message": f"ไม่พบไฟล์รูปภาพที่ URL นี้{vid_note} (ตรวจสอบว่าเปิดแชร์ WebDAV หรือ HTTP directory แล้ว)",
            }

        safe_dev = re.sub(r"[^A-Za-z0-9ก-๙._ -]", "_", (device_name or "RemotePC").strip())[:40] or "RemotePC"
        target_dir = _external_import_root() / safe_dev
        target_dir.mkdir(parents=True, exist_ok=True)
        resolved_root = target_dir.resolve()
        downloaded = 0
        file_map: dict[str, dict[str, Any]] = {}
        for url, rel in image_items[: max(1, int(max_files))]:
            try:
                dest_path = (resolved_root / rel).resolve()
                dest_path.relative_to(resolved_root)
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    resp_ct = str(resp.headers.get("Content-Type", "") or "")
                    if is_video_mime(resp_ct):
                        skipped_videos += 1
                        continue
                    raw_bytes = resp.read()
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_bytes(raw_bytes)
                rel_posix = dest_path.relative_to(resolved_root).as_posix()
                file_map[rel_posix] = {
                    "remote_path": rel,
                    "webdav_url": url,
                }
                downloaded += 1
            except Exception:
                continue

        if downloaded > 0:
            self.session_imported_paths.add(str(resolved_root))
            self.last_imported_path = str(resolved_root)
            self.last_imported_label = safe_dev
            self.external_import_ver += 1

        vid_suffix = f" (คัดกรองข้ามวิดีโอ {skipped_videos} ไฟล์)" if skipped_videos else ""
        return {
            "ok": downloaded > 0,
            "downloaded": downloaded,
            "skipped_videos": skipped_videos,
            "folder_path": str(resolved_root),
            "file_map": file_map,
            "message": (
                f"ดึงรูปจาก {safe_dev} สำเร็จ {downloaded} รูป{vid_suffix}"
                if downloaded > 0
                else f"ไม่สามารถดาวน์โหลดรูปภาพจาก {safe_dev} ได้{vid_suffix}"
            ),
        }

    # ------------------------------------------------------------------
    # Cloud Storage (rclone: Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)
    # ------------------------------------------------------------------

    def get_cloud_status(self) -> dict[str, Any]:
        return self.cloud_manager.get_status()

    def get_google_oauth_config(self) -> dict[str, Any]:
        return self.cloud_manager.get_google_oauth_public_status()

    def save_google_oauth_config(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.cloud_manager.save_google_oauth_config(
            client_id=str(body.get("client_id", "") or ""),
            client_secret=str(body.get("client_secret", "") or ""),
            clear=bool(body.get("clear", False)),
        )

    def get_cloud_remotes(self) -> dict[str, Any]:
        st = self.cloud_manager.get_status()
        return {
            "ok": True,
            "installed": st["installed"],
            "version": st["version"],
            "platform": st["platform"],
            "providers": st["providers"],
            "remotes": st["remotes"],
            "active_servers": st["active_servers"],
            "oauth_job": st["oauth_job"],
            "google_oauth": st.get("google_oauth", {}),
        }

    def install_rclone(self) -> dict[str, Any]:
        return self.cloud_manager.install_rclone()

    def connect_cloud_remote(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.cloud_manager.connect_remote(
            name=str(body.get("name", "") or ""),
            provider=str(body.get("provider", "") or ""),
            credentials=body.get("credentials") if isinstance(body.get("credentials"), dict) else body,
            use_oauth=bool(body.get("use_oauth", True)),
            use_rclone=bool(body.get("use_rclone", False)),
        )

    def delete_cloud_remote(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.cloud_manager.delete_remote(str(body.get("name", "") or ""))

    def stop_cloud_server(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.cloud_manager.stop_webdav_server(str(body.get("remote", "") or ""))

    def scan_cloud_remote(
        self,
        remote_name: str,
        subpath: str = "",
        max_files: int = 2000,
    ) -> dict[str, Any]:
        """Start `rclone serve webdav <remote>: --addr 127.0.0.1:<free_port>` and recursively pull image-only files."""
        rname = (remote_name or "").strip().rstrip(":")
        if not rname:
            return {"ok": False, "message": "กรุณาเลือกบัญชีคลาวด์ที่ต้องการสแกน"}

        remotes_list = self.cloud_manager.list_remotes()
        rmeta = next((r for r in remotes_list if r["name"] == rname), None)
        provider = rmeta["provider"] if rmeta else "cloud"

        srv = self.cloud_manager.start_webdav_server(rname, subpath=subpath)
        if not srv.get("ok"):
            return srv

        pull_res = self.pull_from_remote_http(
            base_url=srv["url"],
            device_name=f"Cloud_{rname}",
            max_files=max_files,
        )
        if not pull_res.get("ok"):
            return {
                "ok": False,
                "remote": rname,
                "webdav_url": srv["url"],
                "port": srv["port"],
                "skipped_videos": int(pull_res.get("skipped_videos") or 0),
                "message": pull_res.get("message", f"ไม่พบรูปภาพบนคลาวด์ {rname}"),
            }

        folder_path = str(pull_res["folder_path"])
        raw_map = pull_res.get("file_map") or {}
        sub_prefix = subpath.strip("/")
        origin_entries: dict[str, dict[str, Any]] = {}
        for rel_local, info in raw_map.items():
            rpath = str(info.get("remote_path") or rel_local).lstrip("/")
            if sub_prefix:
                rpath = f"{sub_prefix}/{rpath}"
            origin_entries[rel_local] = {
                "remote": rname,
                "provider": provider,
                "remote_path": rpath,
                "webdav_url": str(info.get("webdav_url") or ""),
            }

        self.cloud_manager.set_server_sync_dir(rname, folder_path)
        self.cloud_manager.register_cloud_files(
            sync_root=folder_path,
            remote_name=rname,
            provider=provider,
            rel_entries=origin_entries,
            subpath=sub_prefix,
            webdav_base_url=srv["url"],
        )

        return {
            "ok": True,
            "remote": rname,
            "provider": provider,
            "webdav_url": srv["url"],
            "port": srv["port"],
            "folder_path": folder_path,
            "downloaded": int(pull_res.get("downloaded") or 0),
            "skipped_videos": int(pull_res.get("skipped_videos") or 0),
            "message": (
                f"☁️ เชื่อมต่อ {rname}: ผ่าน WebDAV ({srv['url']}) และดึงรูปภาพทั้งหมด "
                f"{pull_res['downloaded']} รูปแล้ว"
                + (f" (ข้ามวิดีโอ {pull_res['skipped_videos']} ไฟล์)" if pull_res.get("skipped_videos") else "")
            ),
        }

    def inspect_google_takeout_folder(self, folder_path: str) -> dict[str, Any]:
        """Recursively inspect a downloaded Google Takeout folder in Image-Only mode (skipping all videos)."""
        raw = (folder_path or "").strip()
        if not raw:
            return {"ok": False, "message": "กรุณาเลือกโฟลเดอร์ Google Takeout ในเครื่องหรือ USB/SSD ก่อน"}
        try:
            root = Path(raw).expanduser().resolve()
        except Exception:
            return {"ok": False, "message": "พาธโฟลเดอร์ Google Takeout ไม่ถูกต้อง"}
        if not root.exists() or not root.is_dir():
            return {"ok": False, "message": f"ไม่พบโฟลเดอร์: {raw}"}

        image_count = 0
        skipped_videos = 0
        skipped_metadata = 0
        subfolder_count = 0
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            cur = Path(dirpath)
            safe_dirs: list[str] = []
            for dname in dirnames:
                if dname.lower() == config.OUTPUT_SUBDIR_NAME.lower():
                    continue
                sub = cur / dname
                try:
                    if sub.is_symlink():
                        continue
                    sub.resolve().relative_to(root)
                except (OSError, ValueError):
                    continue
                safe_dirs.append(dname)
            dirnames[:] = safe_dirs
            subfolder_count += len(safe_dirs)

            for fname in filenames:
                fpath = cur / fname
                try:
                    if fpath.is_symlink() or not fpath.is_file():
                        continue
                    fpath.resolve().relative_to(root)
                except (OSError, ValueError):
                    continue
                if is_excluded_video_file(fpath):
                    skipped_videos += 1
                elif is_supported_image_file(fpath):
                    image_count += 1
                elif fpath.suffix.lower() == ".json":
                    skipped_metadata += 1

        if image_count == 0:
            extra = f" (ข้ามวิดีโอ {skipped_videos} ไฟล์)" if skipped_videos else ""
            return {
                "ok": False,
                "folder_path": str(root),
                "image_count": 0,
                "skipped_videos": skipped_videos,
                "skipped_metadata": skipped_metadata,
                "subfolder_count": subfolder_count,
                "mode": "recursive_image_only",
                "message": (
                    f"ไม่พบไฟล์รูปภาพในโฟลเดอร์ Takeout นี้{extra} "
                    "— กรุณาตรวจสอบว่าแตกไฟล์ ZIP จาก Google Takeout แล้ว"
                ),
            }

        parts = [f"พบ {image_count:,} รูปภาพในโฟลเดอร์ Takeout"]
        if skipped_videos:
            parts.append(f"ข้ามวิดีโอ {skipped_videos:,} ไฟล์")
        if skipped_metadata:
            parts.append(f"ข้ามเมตาดาต้า .json {skipped_metadata:,} ไฟล์")
        return {
            "ok": True,
            "folder_path": str(root),
            "image_count": image_count,
            "skipped_videos": skipped_videos,
            "skipped_metadata": skipped_metadata,
            "subfolder_count": subfolder_count,
            "mode": "recursive_image_only",
            "message": " • ".join(parts) + " (โหมด Recursive Image-Only)",
        }

    # ------------------------------------------------------------------
    # Interactive Multilingual Visual User Guide & AI Help Search
    # ------------------------------------------------------------------

    def get_user_guide(self, lang: str = "th") -> dict[str, Any]:
        return get_guide_content(lang=lang)

    def search_user_guide(
        self,
        query: str,
        lang: str = "th",
        use_ai_api: bool = True,
    ) -> dict[str, Any]:
        res = search_guide(query=query, lang=lang, use_ai_api=use_ai_api)
        if res.get("response_case") == "feature_request" and (query or "").strip():
            try:
                item = self.cache_manager.add_wishlist_item(query=query, lang=lang)
                res["wishlist_saved"] = True
                res["wishlist_item"] = item
            except Exception:
                res["wishlist_saved"] = False
        return res

    def _compute_live_storage_saved(self) -> dict[str, Any]:
        dups = list(self.gallery_items.get(config.FOLDER_DUPLICATES, OrderedDict()).values())
        blurs = list(self.gallery_items.get(config.FOLDER_BLURRY_OR_CLOSED_EYES, OrderedDict()).values())
        est = estimate_storage_saved(dups, blurs)
        self.storage_saved = est
        return est

    def get_wishlist_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "items": self.cache_manager.list_wishlist_items(limit=100),
        }

    def add_wishlist_payload(self, query: str, lang: str = "th") -> dict[str, Any]:
        q_clean = (query or "").strip()
        if not q_clean:
            return {"ok": False, "message": "Empty query"}
        item = self.cache_manager.add_wishlist_item(q_clean, lang=lang)
        return {"ok": True, "item": item, "items": self.cache_manager.list_wishlist_items(limit=100)}

    def delete_wishlist_payload(self, item_id: int = -1, clear_all: bool = False) -> dict[str, Any]:
        if clear_all:
            deleted = self.cache_manager.clear_wishlist()
        else:
            deleted = self.cache_manager.delete_wishlist_item(item_id)
        return {"ok": True, "deleted": deleted, "items": self.cache_manager.list_wishlist_items(limit=100)}

    def get_latest_unfinished_checkpoint_payload(self) -> dict[str, Any]:
        cp = self.cache_manager.get_latest_unfinished_checkpoint()
        return {"ok": True, "checkpoint": cp}

    def dismiss_checkpoint_payload(self, input_dir: str) -> dict[str, Any]:
        n = self.cache_manager.dismiss_checkpoint(input_dir)
        return {"ok": True, "updated": n}

    def perform_speed_review_action(self, body: dict[str, Any]) -> dict[str, Any]:
        """One-Handed Speed Review actions: toggle_best (Space), trash_one (Delete), undo (Ctrl+Z / Z)."""
        action = str(body.get("action", "")).strip().lower()
        category = str(body.get("category", "")).strip()
        key = str(body.get("key", "")).strip()
        with self.lock:
            if action == "toggle_best":
                if not key:
                    return {"ok": False, "message": "Missing photo key"}
                best_od = self.gallery_items[config.FOLDER_BEST_PICKS]
                if category == config.FOLDER_BEST_PICKS and key in best_od:
                    rec = best_od.pop(key)
                    prev_cat = getattr(rec, "_prev_speed_cat", config.FOLDER_REVIEW_SETS)
                    if prev_cat not in self.gallery_items or prev_cat == config.FOLDER_BEST_PICKS:
                        prev_cat = config.FOLDER_REVIEW_SETS
                    rec.category = prev_cat
                    self.gallery_items[prev_cat][key] = rec
                    self._review_undo_stack.append({"type": "toggle_best", "key": key, "from_cat": config.FOLDER_BEST_PICKS, "to_cat": prev_cat})
                    self.gallery_ver += 1
                    self._compute_live_storage_saved()
                    return {"ok": True, "action": "demoted_from_best", "key": key, "to_category": prev_cat, "can_undo": True}
                src_cat = category if (category in self.gallery_items and key in self.gallery_items[category]) else None
                if src_cat is None:
                    for c_key, od in self.gallery_items.items():
                        if key in od:
                            src_cat = c_key
                            break
                if src_cat is None:
                    return {"ok": False, "message": "Photo not found in gallery"}
                rec = self.gallery_items[src_cat].pop(key)
                self.checked_keys[src_cat].discard(key)
                setattr(rec, "_prev_speed_cat", src_cat)
                rec.category = config.FOLDER_BEST_PICKS
                best_od[key] = rec
                self._review_undo_stack.append({"type": "toggle_best", "key": key, "from_cat": src_cat, "to_cat": config.FOLDER_BEST_PICKS})
                self.gallery_ver += 1
                self._compute_live_storage_saved()
                return {"ok": True, "action": "promoted_to_best", "key": key, "from_category": src_cat, "to_category": config.FOLDER_BEST_PICKS, "can_undo": True}

            if action == "trash_one":
                if not key:
                    return {"ok": False, "message": "Missing photo key"}
                src_cat = category if (category in self.gallery_items and key in self.gallery_items[category]) else None
                if src_cat is None:
                    for c_key, od in self.gallery_items.items():
                        if key in od:
                            src_cat = c_key
                            break
                if src_cat is None:
                    return {"ok": False, "message": "Photo not found in gallery"}
                rec = self.gallery_items[src_cat][key]
                search_roots = self._collect_output_roots()
                before_ids = {int(r["trash_id"]) for r in self.cache_manager.get_active_trash_rows()}
                res = self.trash_manager.move_to_trash([rec], extra_search_roots=search_roots)
                after_rows = self.cache_manager.get_active_trash_rows()
                new_ids = [int(r["trash_id"]) for r in after_rows if int(r["trash_id"]) not in before_ids]
                trash_id = new_ids[0] if new_ids else None
                for c_key in self.gallery_items:
                    self.gallery_items[c_key].pop(key, None)
                    self.checked_keys[c_key].discard(key)
                self._review_undo_stack.append({
                    "type": "trash_one",
                    "key": key,
                    "src_cat": src_cat,
                    "record": rec,
                    "trash_id": trash_id,
                })
                self.gallery_ver += 1
                self.trash_ver += 1
                self._compute_live_storage_saved()
                return {
                    "ok": True,
                    "action": "trashed",
                    "key": key,
                    "trash_id": trash_id,
                    "bytes_fmt": format_bytes(res.bytes_affected),
                    "can_undo": True,
                }

            if action == "undo":
                if not self._review_undo_stack:
                    return {"ok": False, "message": "Nothing to undo", "can_undo": False}
                last = self._review_undo_stack.pop()
                if last["type"] == "toggle_best":
                    k = last["key"]
                    to_cat = last["to_cat"]
                    from_cat = last["from_cat"]
                    if k in self.gallery_items.get(to_cat, {}):
                        rec = self.gallery_items[to_cat].pop(k)
                        rec.category = from_cat
                        self.gallery_items[from_cat][k] = rec
                        self.gallery_ver += 1
                        self._compute_live_storage_saved()
                        return {"ok": True, "action": "undone_best", "key": k, "restored_category": from_cat, "can_undo": bool(self._review_undo_stack)}
                    return {"ok": False, "message": "Item no longer available to undo", "can_undo": bool(self._review_undo_stack)}
                if last["type"] == "trash_one":
                    tid = last.get("trash_id")
                    if tid is not None:
                        self.trash_manager.restore_items([int(tid)])
                    rec = last["record"]
                    src_cat = last["src_cat"]
                    rec.category = src_cat
                    self.gallery_items[src_cat][last["key"]] = rec
                    self.gallery_ver += 1
                    self.trash_ver += 1
                    self._compute_live_storage_saved()
                    return {"ok": True, "action": "undone_trash", "key": last["key"], "restored_category": src_cat, "can_undo": bool(self._review_undo_stack)}
            return {"ok": False, "message": "Invalid speed review action"}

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
            unfinished_cp = (
                None
                if self.run_state in ("running", "paused")
                else self.cache_manager.get_latest_unfinished_checkpoint()
            )
            storage_saved = self._compute_live_storage_saved()
            return {
                "run_state": self.run_state,
                "progress": round(self.progress, 4),
                "status_message": self.status_message,
                "last_error": self.last_error,
                "counts": dict(self.counts),
                "storage_saved": storage_saved,
                "unfinished_checkpoint": unfinished_cp,
                "can_undo_review": bool(self._review_undo_stack),
                "gallery_counts": {k: len(v) for k, v in self.gallery_items.items()},
                "checked_counts": {k: len(v) for k, v in self.checked_keys.items()},
                "telemetry": self.pipeline.telemetry.snapshot(),
                "input_dir": self.current_input_dir,
                "output_dir": self.current_output_dir,
                "grouping_engine": (
                    "SigLIP + MUSIQ (64-bit)"
                    if (self.has_siglip and not config.IS_32BIT)
                    else ("Fast Visual (32-bit Lite)" if config.IS_32BIT else "Fast Visual (Mobile)")
                ),
                "arch_bits": config.ARCH_BITS,
                "is_32bit": config.IS_32BIT,
                "edition_label": config.RUNTIME_EDITION_LABEL,
                "is_desktop": self.is_desktop,
                "platform": sys.platform,
                "external_import_ver": self.external_import_ver,
                "sync_ver": self.sync_ver,
                "gallery_ver": self.gallery_ver,
                "trash_ver": self.trash_ver,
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
            output_dir = str(params.get("output_dir", "")).strip()
            if not output_dir and input_dir:
                output_dir = str(Path(input_dir) / config.OUTPUT_SUBDIR_NAME)
            output_dir = output_dir or _default_output_dir()
            if not input_dir or not Path(input_dir).is_dir():
                return False, "ไม่พบโฟลเดอร์ Input ที่เลือก"

            blur_threshold = float(params.get("blur_threshold", config.DEFAULT_BLUR_THRESHOLD))
            blur_mode = str(params.get("blur_mode", "protect_bokeh")).strip().lower()
            if blur_mode not in ("protect_bokeh", "strict", "shake_only"):
                blur_mode = "protect_bokeh"
            bokeh_sensitivity = str(params.get("bokeh_sensitivity", config.BOKEH_SENSITIVITY)).strip().lower()
            if bokeh_sensitivity not in config.BOKEH_SENSITIVITY_LEVELS:
                bokeh_sensitivity = "medium"
            mode = str(params.get("mode", "inplace")).strip().lower()
            if mode not in ("inplace", "copy", "move"):
                mode = "inplace"
            grouping_mode = normalize_grouping_mode(str(params.get("grouping_mode", "flat")))
            try:
                set_time_gap_minutes = float(params.get("set_time_gap_minutes", config.DEFAULT_SET_TIME_GAP_MINUTES))
            except (TypeError, ValueError):
                set_time_gap_minutes = float(config.DEFAULT_SET_TIME_GAP_MINUTES)
            set_time_gap_minutes = max(1.0, min(1440.0, set_time_gap_minutes))
            max_time_gap_seconds = set_time_gap_minutes * 60.0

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
                    # Keep live summary counters & gallery version immediately in sync during scan
                    self.counts = {
                        "best": len(self.gallery_items[config.FOLDER_BEST_PICKS]),
                        "set": len(self.gallery_items[config.FOLDER_REVIEW_SETS]),
                        "dup": len(self.gallery_items[config.FOLDER_DUPLICATES]),
                        "blurry": len(self.gallery_items[config.FOLDER_BLURRY_OR_CLOSED_EYES]),
                    }
                    self.gallery_ver += 1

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
                        bokeh_sensitivity=bokeh_sensitivity,
                        grouping_mode=grouping_mode,
                        max_time_gap_seconds=max_time_gap_seconds,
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
                    if not res.cancelled:
                        threading.Thread(
                            target=self.refresh_collections_index,
                            kwargs={"max_gps": 250, "max_faces": 150, "allow_network_geocode": False},
                            daemon=True,
                        ).start()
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
        month_filter: str = "all",
    ) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                category = config.FOLDER_BLURRY_OR_CLOSED_EYES
            items_od = self.gallery_items[category]
            checked = self.checked_keys[category]
            raw_records = list(items_od.values())

            # In Review Sets, ALSO include #1 Best Pick for every multi-photo set right beside #2..#N
            best_od = self.gallery_items.get(config.FOLDER_BEST_PICKS, OrderedDict())
            set_od = self.gallery_items.get(config.FOLDER_REVIEW_SETS, OrderedDict())
            if category == config.FOLDER_REVIEW_SETS and raw_records:
                active_sids = {r.set_id for r in raw_records if r.set_id is not None}
                for bk, brec in best_od.items():
                    if brec.set_id is not None and brec.set_id in active_sids and bk not in items_od:
                        raw_records.append(brec)

            # In Duplicates, group each duplicate with its kept original so users can compare >= 2 photos per group!
            dup_orig_keys: set[str] = set()
            if category == config.FOLDER_DUPLICATES and raw_records:
                all_non_dup_lookup: dict[str, PhotoRecord] = {}
                dup_gid_lookup: dict[int, PhotoRecord] = {}
                for src_od in (best_od, set_od):
                    for sk, srec in src_od.items():
                        all_non_dup_lookup[sk] = srec
                        if srec.dup_group_id is not None and srec.dup_group_id not in dup_gid_lookup:
                            dup_gid_lookup[srec.dup_group_id] = srec
                # Map each dup item to a group key (dup_group_id or duplicate_of path key)
                dup_groups: dict[str, list[PhotoRecord]] = {}
                orig_added: set[str] = set()
                for drec in raw_records:
                    gkey = (
                        f"g:{drec.dup_group_id}"
                        if drec.dup_group_id is not None
                        else (f"p:{normalize_path_key(drec.duplicate_of)}" if drec.duplicate_of else f"s:{normalize_path_key(drec.path)}")
                    )
                    dup_groups.setdefault(gkey, []).append(drec)
                    # Pull in the matched kept original if available
                    orig_rec: Optional[PhotoRecord] = None
                    if drec.duplicate_of:
                        okey = normalize_path_key(drec.duplicate_of)
                        orig_rec = all_non_dup_lookup.get(okey)
                    if orig_rec is None and drec.dup_group_id is not None:
                        orig_rec = dup_gid_lookup.get(drec.dup_group_id)
                    if orig_rec is not None:
                        ok = normalize_path_key(orig_rec.path)
                        if ok not in items_od and ok not in orig_added:
                            orig_added.add(ok)
                            dup_orig_keys.add(ok)
                            dup_groups[gkey].insert(0, orig_rec)

                # Strictly enforce >= 2 photos per duplicate group; hide any singleton group!
                grouped_dups: list[PhotoRecord] = []
                seq_gid = 1
                for _gkey, members in dup_groups.items():
                    if len(members) < 2:
                        continue
                    gid_val = next((m.dup_group_id for m in members if m.dup_group_id is not None), None)
                    if gid_val is None:
                        gid_val = seq_gid
                    seq_gid += 1
                    members.sort(key=lambda r: (0 if normalize_path_key(r.path) in dup_orig_keys else 1, -float(r.effective_sharpness or 0.0)))
                    for m in members:
                        if m.dup_group_id is None:
                            m.dup_group_id = gid_val
                        m.dup_group_size = len(members)
                        grouped_dups.append(m)
                raw_records = grouped_dups

            blur_counts: dict[str, int] = {}
            month_counts_raw: dict[str, int] = {}
            for r in raw_records:
                bt = r.blur_type or "sharp"
                blur_counts[bt] = blur_counts.get(bt, 0) + 1
                ym = r.captured_at.strftime("%Y-%m") if getattr(r, "captured_at", None) else "unknown"
                month_counts_raw[ym] = month_counts_raw.get(ym, 0) + 1

            month_counts = dict(
                sorted(
                    month_counts_raw.items(),
                    key=lambda kv: (kv[0] != "unknown", kv[0]),
                    reverse=True,
                )
            )
            cat_base = self._month_baselines.setdefault(category, {})
            for ym_k, ym_cnt in month_counts.items():
                if ym_cnt > cat_base.get(ym_k, 0):
                    cat_base[ym_k] = ym_cnt
            active_m = (month_filter or "all").strip()
            if active_m.lower() == "all":
                m_rem = len(raw_records)
                m_base = max(m_rem, sum(cat_base.values())) if cat_base else m_rem
            else:
                m_rem = month_counts.get(active_m, 0)
                m_base = max(m_rem, cat_base.get(active_m, m_rem))
            month_progress = {
                "month": active_m,
                "total": m_base,
                "remaining": m_rem,
                "cleared": max(0, m_base - m_rem),
            }

            if blur_type and blur_type.lower() != "all":
                all_records = [r for r in raw_records if (r.blur_type or "sharp").lower() == blur_type.lower()]
            else:
                all_records = list(raw_records)

            if active_m.lower() != "all":
                all_records = [
                    r for r in all_records
                    if (r.captured_at.strftime("%Y-%m") if getattr(r, "captured_at", None) else "unknown") == active_m
                ]

            if category == config.FOLDER_REVIEW_SETS:
                # Hide any set that has < 2 remaining photos in the Sets tab
                sid_counts: dict[int, int] = {}
                for r in all_records:
                    if r.set_id is not None:
                        sid_counts[r.set_id] = sid_counts.get(r.set_id, 0) + 1
                all_records = [r for r in all_records if r.set_id is not None and sid_counts.get(r.set_id, 0) >= 2]
                for r in all_records:
                    r.set_size = sid_counts.get(r.set_id, r.set_size)
                all_records.sort(key=lambda r: (r.set_id if r.set_id is not None else 999999, r.set_rank or 999))
            elif category == config.FOLDER_DUPLICATES:
                # Re-verify >= 2 per duplicate group after any blur filter
                dg_counts: dict[int, int] = {}
                for r in all_records:
                    if r.dup_group_id is not None:
                        dg_counts[r.dup_group_id] = dg_counts.get(r.dup_group_id, 0) + 1
                all_records = [r for r in all_records if r.dup_group_id is not None and dg_counts.get(r.dup_group_id, 0) >= 2]
                all_records.sort(key=lambda r: (r.dup_group_id if r.dup_group_id is not None else 999999, 0 if normalize_path_key(r.path) in dup_orig_keys else 1))

            total = len(all_records)
            page = max(1, page)
            page_size = max(12, min(120, page_size))
            start = (page - 1) * page_size
            slice_recs = all_records[start : start + page_size]

            checked_recs = []
            for k in checked:
                rec = items_od.get(k)
                if rec is None and category in (config.FOLDER_REVIEW_SETS, config.FOLDER_DUPLICATES):
                    rec = best_od.get(k) or set_od.get(k)
                if rec is not None:
                    checked_recs.append(rec)
            est_bytes = estimate_records_total_bytes(checked_recs) if checked_recs else 0
            has_imported = any("PhotoOrganizerAI_Imports" in str(r.path) for r in raw_records)

            items_out = []
            for r in slice_recs:
                rk = normalize_path_key(r.path)
                d = _record_to_dict(r, checked=(rk in checked))
                d["is_set_best"] = (category == config.FOLDER_REVIEW_SETS and r.category == config.FOLDER_BEST_PICKS)
                d["is_dup_original"] = (category == config.FOLDER_DUPLICATES and rk in dup_orig_keys)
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
                "month_counts": month_counts,
                "month_progress": month_progress,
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
            if category in (config.FOLDER_REVIEW_SETS, config.FOLDER_DUPLICATES):
                valid |= set(self.gallery_items.get(config.FOLDER_BEST_PICKS, {}).keys())
                valid |= set(self.gallery_items.get(config.FOLDER_REVIEW_SETS, {}).keys())
            if checked:
                self.checked_keys[category].update(k for k in keys if k in valid)
            else:
                self.checked_keys[category].difference_update(keys)
            payload = self.get_gallery_payload(category)
        self.broadcast_sync("selection", "selection")
        return payload

    def select_all_category(self, category: str, select: bool) -> dict[str, Any]:
        with self.lock:
            if category not in self.gallery_items:
                return {"ok": False}
            if select:
                self.checked_keys[category] = set(self.gallery_items[category].keys())
            else:
                self.checked_keys[category].clear()
            payload = self.get_gallery_payload(category)
        self.broadcast_sync("selection", "selection")
        return payload

    def preview_gallery_action(self, category: str, action: str) -> dict[str, Any]:
        """Dry-run preview summary before moving to trash or permanently deleting."""
        with self.lock:
            if category not in self.gallery_items:
                return {"ok": False, "message": "หมวดหมู่ไม่ถูกต้อง"}
            if action not in ("trash", "delete"):
                return {"ok": False, "message": "คำสั่งไม่ถูกต้อง"}
            items_od = self.gallery_items[category]
            best_od = self.gallery_items.get(config.FOLDER_BEST_PICKS, OrderedDict())
            selected_recs: list[PhotoRecord] = []
            for k in list(self.checked_keys[category]):
                rec = items_od.get(k)
                if rec is None and category == config.FOLDER_REVIEW_SETS:
                    rec = best_od.get(k)
                if rec is not None:
                    selected_recs.append(rec)
            if not selected_recs:
                return {"ok": False, "message": "ยังไม่ได้เลือกรูปภาพ"}

            total_bytes = 0
            sample_files: list[dict[str, Any]] = []
            permission_warnings: list[str] = []
            skipped_preview = 0
            for rec in selected_recs:
                p = rec.path if (rec.path and rec.path.exists()) else rec.destination_path
                warn = ""
                sz = int(getattr(rec, "file_size", 0) or 0)
                if p is None or not p.exists():
                    warn = "ไม่พบไฟล์บนดิสก์ (จะถูกข้าม)"
                    permission_warnings.append(f"{rec.path.name}: {warn}")
                    skipped_preview += 1
                elif p.is_symlink():
                    warn = "ไฟล์ symlink (จะถูกข้ามเพื่อความปลอดภัย)"
                    permission_warnings.append(f"{rec.path.name}: {warn}")
                    skipped_preview += 1
                else:
                    try:
                        sz = int(p.stat().st_size)
                    except OSError:
                        pass
                    if not os.access(str(p), os.W_OK):
                        warn = "ไฟล์อ่านอย่างเดียวหรือติดสิทธิ์การเข้าถึง (Permission Error)"
                        permission_warnings.append(f"{rec.path.name}: {warn}")
                total_bytes += max(0, sz)
                if len(sample_files) < 12:
                    sample_files.append({
                        "name": rec.path.name,
                        "path": str(p or rec.path),
                        "size_fmt": format_bytes(sz),
                        "warning": warn,
                    })

            return {
                "ok": True,
                "action": action,
                "category": category,
                "file_count": len(selected_recs),
                "total_bytes": total_bytes,
                "bytes_fmt": format_bytes(total_bytes),
                "skipped_count": skipped_preview,
                "permission_warnings": permission_warnings,
                "sample_files": sample_files,
                "can_undo": (action == "trash"),
            }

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

            search_roots = self._collect_output_roots()

            if action == "trash":
                res = self.trash_manager.move_to_trash(selected_recs, extra_search_roots=search_roots)
            elif action == "delete":
                res = self.trash_manager.delete_permanently(selected_recs, extra_search_roots=search_roots)
            else:
                return {"ok": False, "message": "คำสั่งไม่ถูกต้อง"}

            processed_norm = {normalize_path_key(p) for p in res.processed_paths}
            cloud_affected = 0
            cloud_errors: list[str] = []
            for k, rec in zip(selected_keys, selected_recs):
                if k in processed_norm:
                    if action == "trash":
                        cres = self.cloud_manager.trash_cloud_file(rec.path)
                    else:
                        cres = self.cloud_manager.delete_cloud_file(rec.path)
                    if cres is not None:
                        if cres.get("ok"):
                            cloud_affected += 1
                        elif cres.get("error"):
                            cloud_errors.append(f"Cloud ({cres.get('remote')}:{cres.get('remote_path')}): {cres['error']}")
                    for c_key in self.gallery_items:
                        self.gallery_items[c_key].pop(k, None)
                        self.checked_keys[c_key].discard(k)

            undo_available = False
            undo_label = ""
            if action == "trash" and res.created_trash_ids:
                self.last_undo_batch = {
                    "type": "trash",
                    "trash_ids": list(res.created_trash_ids),
                    "count": len(res.created_trash_ids),
                    "label": f"ย้ายลงถังขยะ {len(res.created_trash_ids)} ไฟล์",
                }
                undo_available = True
                undo_label = self.last_undo_batch["label"]

            verb = "ย้ายลงถังขยะ 30 วัน" if action == "trash" else "ลบถาวร"
            msg = f"{verb}สำเร็จ {res.succeeded_count} ไฟล์ ({format_bytes(res.bytes_affected)})"
            if res.skipped_count > 0 or res.permission_errors:
                msg += f" • ⚠️ ข้าม/ติดสิทธิ์ {res.skipped_count} ไฟล์"
            if cloud_affected > 0:
                cloud_verb = "ย้ายลงถังขยะบนคลาวด์" if action == "trash" else "ลบไฟล์จริงบนคลาวด์"
                msg += f" • ☁️ {cloud_verb}แล้ว {cloud_affected} ไฟล์"
            out = {
                "ok": True,
                "succeeded": res.succeeded_count,
                "skipped_count": res.skipped_count,
                "permission_errors": list(res.permission_errors),
                "bytes_fmt": format_bytes(res.bytes_affected),
                "cloud_affected": cloud_affected,
                "cloud_errors": cloud_errors,
                "errors": list(res.errors) + cloud_errors,
                "undo_available": undo_available,
                "undo_label": undo_label,
                "message": msg,
            }
        self.broadcast_sync("gallery_action", "all", msg)
        return out

    def preview_finalize_output(
        self,
        input_dir: Optional[str] = None,
        output_dir: Optional[str] = None,
        strategy: str = "return_all",
        split_categories: Optional[list[str]] = None,
        target_new_folder: Optional[str] = None,
        use_date: bool = False,
        use_location: bool = False,
        use_person: bool = False,
        multi_face_mode: str = "family_group",
        file_action: str = "move",
        return_unselected: bool = True,
    ) -> dict[str, Any]:
        """Dry-run preview summary before returning Output files back to source folder
        or splitting selected groups into structured new folders ([Date]/[Location]/[Person]).
        """
        with self.lock:
            active_in_str = (input_dir or "").strip() or (self.current_input_dir or "").strip()
            active_out_str = (output_dir or "").strip() or (self.current_output_dir or "").strip()
            if not active_out_str and active_in_str:
                active_out_str = str(Path(active_in_str) / config.OUTPUT_SUBDIR_NAME)

            active_in = Path(active_in_str) if active_in_str else None
            active_out = Path(active_out_str) if active_out_str else None
            if active_out is None:
                return {"ok": False, "message": "กรุณาเลือกโฟลเดอร์ที่ใช้งานอยู่ก่อนกดเก็บงาน"}

            active_out_norm = os.path.normcase(os.path.abspath(str(active_out)))

            def _is_under(path_obj: Optional[Path], base_norm: str) -> bool:
                if not path_obj or not base_norm:
                    return False
                p_norm = os.path.normcase(os.path.abspath(str(path_obj)))
                return p_norm == base_norm or p_norm.startswith(base_norm + os.sep)

            dest_to_orig: dict[str, Path] = {}
            record_lookup: dict[str, dict[str, Any]] = {}
            for od_map in self.gallery_items.values():
                for rec in od_map.values():
                    info = {
                        "faces_detected": rec.faces_detected,
                        "person_labels": list(getattr(rec, "person_labels", []) or []),
                        "location_name": getattr(rec, "location_name", "") or "",
                        "gps_lat": getattr(rec, "gps_lat", None),
                        "gps_lon": getattr(rec, "gps_lon", None),
                    }
                    record_lookup[os.path.normcase(os.path.abspath(str(rec.path)))] = info
                    if rec.destination_path and _is_under(rec.destination_path, active_out_norm):
                        dnorm = os.path.normcase(os.path.abspath(str(rec.destination_path)))
                        dest_to_orig[dnorm] = rec.path
                        record_lookup[dnorm] = info

            if str(strategy or "return_all").strip().lower() == "split_new_folder":
                plan = build_finalize_plan(
                    output_roots=[active_out],
                    dest_to_orig=dest_to_orig,
                    fallback_input=active_in,
                    strategy="split_new_folder",
                    split_categories=split_categories,
                    target_new_folder=target_new_folder,
                    use_date=bool(use_date),
                    use_location=bool(use_location),
                    use_person=bool(use_person),
                    multi_face_mode=multi_face_mode,
                    file_action=file_action,
                    return_unselected=bool(return_unselected),
                    record_lookup=record_lookup,
                    cache_manager=self.cache_manager,
                )
                sample_files = [
                    {
                        "name": Path(op["src"]).name,
                        "src": op["src"],
                        "path": op["dst"],
                        "action_type": op["op"],
                        "size_fmt": format_bytes(int(op.get("size") or 0)),
                        "conflict": bool(op.get("conflict", False)),
                        "resolved_name": op.get("resolved_name", Path(op["dst"]).name),
                        "warning": f"ชื่อไฟล์ซ้ำ → เปลี่ยนเป็น {op.get('resolved_name', '')}" if op.get("conflict") else "",
                    }
                    for op in (plan.get("planned_operations") or [])[:15]
                ]
                return {
                    "ok": True,
                    "action": "finalize_split",
                    "strategy": "split_new_folder",
                    "file_count": int(plan.get("split_count", 0)) + int(plan.get("return_count", 0)) + int(plan.get("redundant_delete_count", 0)),
                    "split_count": int(plan.get("split_count", 0)),
                    "moved_back_count": int(plan.get("return_count", 0)),
                    "redundant_delete_count": int(plan.get("redundant_delete_count", 0)),
                    "target_folder_count": int(plan.get("target_folder_count", 0)),
                    "target_folders_summary": plan.get("target_folders_summary", []),
                    "conflict_count": int(plan.get("conflict_count", 0)),
                    "conflicts": list(plan.get("conflicts") or []),
                    "bytes_freed": 0,
                    "bytes_fmt": format_bytes(int(plan.get("total_bytes", 0))),
                    "skipped_count": 0,
                    "permission_warnings": [],
                    "sample_files": sample_files,
                    "can_undo": True,
                    "input_dir": active_in_str,
                    "output_dir": active_out_str,
                    "message": plan.get("message", ""),
                }

            moved_back_count = 0
            redundant_delete_count = 0
            bytes_freed = 0
            skipped_count = 0
            permission_warnings: list[str] = []
            conflicts: list[dict[str, Any]] = []
            sample_files: list[dict[str, Any]] = []

            if active_out.is_dir():
                for cat in config.OUTPUT_FOLDERS:
                    cat_dir = active_out / cat
                    if not cat_dir.is_dir():
                        continue
                    for dirpath, _dnames, fnames in os.walk(cat_dir, topdown=False):
                        for fn in fnames:
                            fp = Path(dirpath) / fn
                            if not fp.is_file() or fp.is_symlink():
                                continue
                            try:
                                sz = fp.stat().st_size
                            except OSError as exc:
                                skipped_count += 1
                                permission_warnings.append(f"{fn}: อ่านไฟล์ไม่ได้ ({exc})")
                                continue
                            fp_norm = os.path.normcase(os.path.abspath(str(fp)))
                            orig = dest_to_orig.get(fp_norm)
                            from_fallback = False
                            if orig is None and active_in is not None and active_in.is_dir():
                                orig = active_in / fn
                                from_fallback = True
                            warn = ""
                            if not os.access(str(fp), os.W_OK):
                                warn = "ติดสิทธิ์การเข้าถึง (Permission Error)"
                                permission_warnings.append(f"{fn}: {warn}")
                            if orig is not None and orig.is_file():
                                try:
                                    if from_fallback and orig.stat().st_size != sz:
                                        skipped_count += 1
                                        conflicts.append({
                                            "filename": fn,
                                            "resolved_name": fn,
                                            "src": str(fp),
                                            "dst": str(orig),
                                            "reason": "different_size_exists",
                                        })
                                        continue
                                except OSError:
                                    skipped_count += 1
                                    continue
                                redundant_delete_count += 1
                                bytes_freed += sz
                                if len(sample_files) < 15:
                                    sample_files.append({
                                        "name": fn,
                                        "src": str(fp),
                                        "path": str(fp),
                                        "action_type": "delete_copy",
                                        "size_fmt": format_bytes(sz),
                                        "conflict": False,
                                        "warning": warn,
                                    })
                            elif orig is not None:
                                moved_back_count += 1
                                if len(sample_files) < 15:
                                    sample_files.append({
                                        "name": fn,
                                        "src": str(fp),
                                        "path": str(orig),
                                        "action_type": "move_back",
                                        "size_fmt": format_bytes(sz),
                                        "conflict": False,
                                        "warning": warn,
                                    })

            return {
                "ok": True,
                "action": "finalize",
                "file_count": moved_back_count + redundant_delete_count,
                "moved_back_count": moved_back_count,
                "redundant_delete_count": redundant_delete_count,
                "conflict_count": len(conflicts),
                "conflicts": conflicts[:50],
                "bytes_freed": bytes_freed,
                "bytes_fmt": format_bytes(bytes_freed),
                "skipped_count": skipped_count,
                "permission_warnings": permission_warnings,
                "sample_files": sample_files,
                "can_undo": moved_back_count > 0,
                "input_dir": active_in_str,
                "output_dir": active_out_str,
            }

    def undo_last_action(self) -> dict[str, Any]:
        """Undo the most recent reversible action (30-Day Trash batch, Finalize move-back, or Split organize)."""
        with self.lock:
            batch = self.last_undo_batch
            if not batch:
                persisted = load_last_organize_transaction()
                if persisted and persisted.get("ops"):
                    batch = persisted
            if not batch:
                return {"ok": False, "message": "ไม่มีรายการล่าสุดที่สามารถเลิกทำ (Undo) ได้"}

            btype = batch.get("type")
            if btype == "trash":
                trash_ids = list(batch.get("trash_ids") or [])
                res = self.trash_manager.restore_items(trash_ids)
                self.last_undo_batch = None
                msg = f"↩️ เลิกทำสำเร็จ! กู้คืนไฟล์จากถังขยะ {res.succeeded_count} ไฟล์ ({format_bytes(res.bytes_affected)})"
                if res.errors:
                    msg += f" • ⚠️ ข้าม/ผิดพลาด {len(res.errors)} รายการ"
                out = {
                    "ok": True,
                    "restored": res.succeeded_count,
                    "errors": list(res.errors),
                    "message": msg,
                }
            elif btype == "finalize_split":
                out = undo_organize_transaction(batch)
                self.last_undo_batch = None
                msg = out["message"]
            elif btype == "finalize":
                moves = list(batch.get("moves") or [])
                if not moves and batch.get("ops"):
                    out = undo_organize_transaction(batch)
                    self.last_undo_batch = None
                    msg = out["message"]
                else:
                    restored = 0
                    skipped = 0
                    perm_errors: list[str] = []
                    errors: list[str] = []
                    for orig_str, out_str in moves:
                        src_p = Path(orig_str)
                        dst_p = Path(out_str)
                        if not src_p.is_file():
                            skipped += 1
                            errors.append(f"ไม่พบไฟล์ต้นทางเพื่อย้อนกลับ: {src_p.name}")
                            continue
                        try:
                            safe_restore_move(src_p, dst_p)
                            restored += 1
                        except PermissionError as exc:
                            skipped += 1
                            pe = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({src_p.name}): {exc}"
                            perm_errors.append(pe)
                            errors.append(pe)
                        except OSError as exc:
                            skipped += 1
                            errors.append(f"ย้อนกลับไม่สำเร็จ ({src_p.name}): {exc}")
                    self.last_undo_batch = None
                    clear_organize_transaction()
                    msg = f"↩️ เลิกทำการเก็บงานสำเร็จ! ย้ายไฟล์กลับโฟลเดอร์ Output {restored} ไฟล์"
                    if skipped > 0:
                        msg += f" • ⚠️ ข้าม/ติดสิทธิ์ {skipped} ไฟล์"
                    out = {
                        "ok": True,
                        "restored": restored,
                        "skipped_count": skipped,
                        "permission_errors": perm_errors,
                        "errors": errors,
                        "message": msg,
                    }
            else:
                return {"ok": False, "message": "ไม่รองรับการเลิกทำสำหรับคำสั่งนี้"}
        self.broadcast_sync("gallery_action", "all", msg)
        return out

    def finalize_output_to_source(
        self,
        input_dir: Optional[str] = None,
        output_dir: Optional[str] = None,
        strategy: str = "return_all",
        split_categories: Optional[list[str]] = None,
        target_new_folder: Optional[str] = None,
        use_date: bool = False,
        use_location: bool = False,
        use_person: bool = False,
        multi_face_mode: str = "family_group",
        file_action: str = "move",
        return_unselected: bool = True,
    ) -> dict[str, Any]:
        """Return remaining moved photos back to source folder OR split selected groups into structured new folders
        STRICTLY within the Current Active Input/Output Folder ONLY, and sync cache.db + UI in real time.
        """
        with self.lock:
            active_in_str = (input_dir or "").strip() or (self.current_input_dir or "").strip()
            active_out_str = (output_dir or "").strip() or (self.current_output_dir or "").strip()
            if not active_out_str and active_in_str:
                active_out_str = str(Path(active_in_str) / config.OUTPUT_SUBDIR_NAME)

            active_in = Path(active_in_str) if active_in_str else None
            active_out = Path(active_out_str) if active_out_str else None

            if active_out is None:
                return {
                    "ok": True,
                    "moved_back": 0,
                    "redundant_deleted": 0,
                    "bytes_freed_fmt": format_bytes(0),
                    "gallery_counts": {k: len(v) for k, v in self.gallery_items.items()},
                    "message": "กรุณาเลือกโฟลเดอร์ที่ใช้งานอยู่ก่อนกดเก็บงาน",
                }

            active_out_norm = os.path.normcase(os.path.abspath(str(active_out)))
            active_in_norm = os.path.normcase(os.path.abspath(str(active_in))) if active_in else ""

            def _is_under(path_obj: Optional[Path], base_norm: str) -> bool:
                if not path_obj or not base_norm:
                    return False
                p_norm = os.path.normcase(os.path.abspath(str(path_obj)))
                return p_norm == base_norm or p_norm.startswith(base_norm + os.sep)

            dest_to_orig: dict[str, Path] = {}
            record_lookup: dict[str, dict[str, Any]] = {}
            for od_map in self.gallery_items.values():
                for rec in od_map.values():
                    info = {
                        "faces_detected": rec.faces_detected,
                        "person_labels": list(getattr(rec, "person_labels", []) or []),
                        "location_name": getattr(rec, "location_name", "") or "",
                        "gps_lat": getattr(rec, "gps_lat", None),
                        "gps_lon": getattr(rec, "gps_lon", None),
                    }
                    record_lookup[os.path.normcase(os.path.abspath(str(rec.path)))] = info
                    if rec.destination_path and _is_under(rec.destination_path, active_out_norm):
                        dnorm = os.path.normcase(os.path.abspath(str(rec.destination_path)))
                        dest_to_orig[dnorm] = rec.path
                        record_lookup[dnorm] = info

            if str(strategy or "return_all").strip().lower() == "split_new_folder":
                plan = build_finalize_plan(
                    output_roots=[active_out],
                    dest_to_orig=dest_to_orig,
                    fallback_input=active_in,
                    strategy="split_new_folder",
                    split_categories=split_categories,
                    target_new_folder=target_new_folder,
                    use_date=bool(use_date),
                    use_location=bool(use_location),
                    use_person=bool(use_person),
                    multi_face_mode=multi_face_mode,
                    file_action=file_action,
                    return_unselected=bool(return_unselected),
                    record_lookup=record_lookup,
                    cache_manager=self.cache_manager,
                )
                exec_res = execute_finalize_plan(plan, cache_manager=self.cache_manager)
                exec_ops = list(exec_res.get("executed_ops") or [])
                undo_available = bool(exec_ops)
                undo_label = f"จัดระเบียบ {len(exec_ops)} ไฟล์" if exec_ops else ""
                if exec_ops:
                    self.last_undo_batch = {
                        "type": "finalize_split",
                        "ops": exec_ops,
                        "count": len(exec_ops),
                        "label": undo_label,
                    }
                cleared_count = 0
                for cat_key in list(self.gallery_items.keys()):
                    cat_map = self.gallery_items[cat_key]
                    keys_to_remove = [
                        k for k, rec in cat_map.items()
                        if _is_under(rec.destination_path, active_out_norm)
                        or (active_in_norm and _is_under(rec.path, active_in_norm))
                    ]
                    for k in keys_to_remove:
                        cat_map.pop(k, None)
                        self.checked_keys.get(cat_key, set()).discard(k)
                        cleared_count += 1
                self.counts = {k: len(self.gallery_items.get(k, {})) for k in config.OUTPUT_FOLDERS}
                self._compute_live_storage_saved()
                self.gallery_ver += 1
                msg = exec_res["message"]
                out = {
                    "ok": True,
                    "strategy": "split_new_folder",
                    "moved_back": int(exec_res.get("moved", 0)),
                    "copied": int(exec_res.get("copied", 0)),
                    "redundant_deleted": int(exec_res.get("redundant_deleted", 0)),
                    "skipped_count": int(exec_res.get("skipped", 0)),
                    "created_folders": exec_res.get("created_folders", []),
                    "permission_errors": exec_res.get("permission_errors", []),
                    "errors": exec_res.get("errors", []),
                    "bytes_freed_fmt": format_bytes(int(exec_res.get("bytes_freed", 0))),
                    "cleared_count": cleared_count,
                    "gallery_counts": dict(self.counts),
                    "undo_available": undo_available,
                    "undo_label": undo_label,
                    "message": msg,
                }
                self.broadcast_sync("gallery_action", "all", msg)
                return out

            moved_back = 0
            redundant_deleted = 0
            bytes_freed = 0
            skipped_count = 0
            permission_errors: list[str] = []
            errors: list[str] = []
            moved_pairs: list[tuple[str, str]] = []
            affected_orig_paths: list[Path] = []

            if active_out.is_dir():
                for cat in config.OUTPUT_FOLDERS:
                    cat_dir = active_out / cat
                    if not cat_dir.is_dir():
                        continue
                    for dirpath, _dnames, fnames in os.walk(cat_dir, topdown=False):
                        for fn in fnames:
                            fp = Path(dirpath) / fn
                            if not fp.is_file():
                                continue
                            try:
                                sz = fp.stat().st_size
                            except OSError as exc:
                                skipped_count += 1
                                errors.append(f"อ่านไฟล์ไม่สำเร็จ ({fn}): {exc}")
                                continue
                            fp_norm = os.path.normcase(os.path.abspath(str(fp)))
                            orig = dest_to_orig.get(fp_norm)
                            from_fallback = False
                            if orig is None and active_in is not None and active_in.is_dir():
                                orig = active_in / fn
                                from_fallback = True
                            if orig is not None and orig.is_file():
                                try:
                                    # Name-only matches must also match file size before deleting the copy
                                    if from_fallback and orig.stat().st_size != sz:
                                        skipped_count += 1
                                        continue
                                    os.remove(str(fp))
                                    redundant_deleted += 1
                                    bytes_freed += sz
                                    affected_orig_paths.append(orig)
                                except PermissionError as exc:
                                    skipped_count += 1
                                    pe = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({fn}): {exc}"
                                    permission_errors.append(pe)
                                    errors.append(pe)
                                except OSError as exc:
                                    skipped_count += 1
                                    errors.append(f"ลบสำเนาไม่สำเร็จ ({fn}): {exc}")
                            elif orig is not None:
                                try:
                                    orig.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.move(str(fp), str(orig))
                                    moved_back += 1
                                    moved_pairs.append((str(orig), str(fp)))
                                    affected_orig_paths.append(orig)
                                except PermissionError as exc:
                                    skipped_count += 1
                                    pe = f"ติดสิทธิ์การเข้าถึง (Permission Error) ({fn}): {exc}"
                                    permission_errors.append(pe)
                                    errors.append(pe)
                                except OSError as exc:
                                    skipped_count += 1
                                    errors.append(f"ย้ายไฟล์กลับไม่สำเร็จ ({fn}): {exc}")
                        try:
                            if not any(Path(dirpath).iterdir()):
                                Path(dirpath).rmdir()
                        except OSError:
                            pass
                try:
                    if not any(active_out.iterdir()):
                        active_out.rmdir()
                except OSError:
                    pass

            undo_available = False
            undo_label = ""
            if moved_pairs:
                self.last_undo_batch = {
                    "type": "finalize",
                    "moves": moved_pairs,
                    "count": len(moved_pairs),
                    "label": f"เก็บงานคืนต้นทาง {len(moved_pairs)} ไฟล์",
                }
                try:
                    save_organize_transaction({
                        "type": "finalize",
                        "strategy": "return_all",
                        "ops": [{"op": "move", "src": out_s, "dst": orig_s} for orig_s, out_s in moved_pairs],
                    })
                except Exception:
                    pass
                undo_available = True
                undo_label = self.last_undo_batch["label"]

            # Remove ONLY items belonging to the finalized active folder from gallery & counts in real time
            affected_orig_norms = {
                os.path.normcase(os.path.abspath(str(p))) for p in affected_orig_paths if p
            }
            cleared_count = 0
            for cat_key in list(self.gallery_items.keys()):
                cat_map = self.gallery_items[cat_key]
                keys_to_remove: list[str] = []
                for k, rec in cat_map.items():
                    rec_orig_norm = os.path.normcase(os.path.abspath(str(rec.path)))
                    in_active = (
                        _is_under(rec.destination_path, active_out_norm)
                        or (active_in_norm and _is_under(rec.path, active_in_norm))
                        or (rec_orig_norm in affected_orig_norms)
                    )
                    if in_active:
                        keys_to_remove.append(k)
                        affected_orig_paths.append(rec.path)
                for k in keys_to_remove:
                    cat_map.pop(k, None)
                    self.checked_keys.get(cat_key, set()).discard(k)
                    cleared_count += 1

            # Recompute live counts & storage_saved from remaining gallery items & bump gallery_ver for instant UI refresh
            self.counts = {k: len(self.gallery_items.get(k, {})) for k in config.OUTPUT_FOLDERS}
            self._compute_live_storage_saved()
            self.gallery_ver += 1

            try:
                self.cache_manager.mark_outputs_finalized(
                    [str(active_out)],
                    input_dir=active_in,
                    file_paths=affected_orig_paths,
                )
                self.cache_manager.flush()
            except Exception:
                pass

            msg = (
                f"เก็บงานเสร็จแล้ว! คืนไฟล์กลับต้นทาง {moved_back} ไฟล์ • "
                f"ลบสำเนาซ้ำซ้อน {redundant_deleted} ไฟล์ (ประหยัดพื้นที่ {format_bytes(bytes_freed)})"
            )
            if skipped_count > 0 or permission_errors:
                msg += f" • ⚠️ ข้าม/ติดสิทธิ์ {skipped_count} ไฟล์"
            out = {
                "ok": True,
                "moved_back": moved_back,
                "redundant_deleted": redundant_deleted,
                "skipped_count": skipped_count,
                "permission_errors": permission_errors,
                "errors": errors,
                "undo_available": undo_available,
                "undo_label": undo_label,
                "bytes_freed_fmt": format_bytes(bytes_freed),
                "cleared_count": cleared_count,
                "gallery_counts": dict(self.counts),
                "message": msg,
            }
        self.broadcast_sync("gallery_action", "all", msg)
        return out

    def _collect_output_roots(self) -> list[Path]:
        """Current Output dir plus every Output folder from scan history (deduplicated)."""
        roots: list[Path] = []
        seen: set[str] = set()

        def _add(raw: Any) -> None:
            if not raw:
                return
            p = Path(str(raw))
            k = os.path.normcase(str(p))
            if k not in seen:
                seen.add(k)
                roots.append(p)

        _add(self.current_output_dir)
        try:
            for od in self.cache_manager.get_output_folder_history(limit=50):
                _add(od)
        except Exception:
            pass
        return roots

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
            self.gallery_ver += 1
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
        p = self.is_allowed_media_path(file_path, allow_video=False)
        if p is None:
            return None
        try:
            st = p.stat()
        except OSError:
            return None
        cache_key = (str(p), int(st.st_mtime_ns), size)
        with self.lock:
            cached = self._thumb_cache.get(cache_key)
            if cached is not None:
                self._thumb_cache.move_to_end(cache_key)
                return cached
        try:
            with open_pil_image(p) as img:
                try:
                    img.draft("RGB", (size * 2, size * 2))
                except Exception:
                    pass
                # Downscale BEFORE exif_transpose to avoid allocating 100+ MB buffers on 48MP photos
                img.thumbnail((size, size), Image.Resampling.BILINEAR)
                img = ImageOps.exif_transpose(img).convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82, optimize=True)
                data = buf.getvalue()
        except Exception:
            return None
        with self.lock:
            self._thumb_cache[cache_key] = data
            self._thumb_cache.move_to_end(cache_key)
            while len(self._thumb_cache) > self._thumb_cache_max:
                self._thumb_cache.popitem(last=False)
        return data

    def get_secretary_profile_payload(self) -> dict[str, Any]:
        prof = self.cache_manager.get_secretary_profile()
        return {
            "ok": True,
            "name": prof.get("name", ""),
            "avatar": prof.get("avatar", ""),
        }

    def save_secretary_profile_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        reset_name = bool(body.get("reset_name", False))
        reset_avatar = bool(body.get("reset_avatar", False))
        name = body.get("name") if "name" in body else None
        avatar = body.get("avatar") if "avatar" in body else None

        if name is not None:
            name = str(name).strip()[:28]

        if avatar is not None and not reset_avatar:
            avatar_str = str(avatar).strip()
            if avatar_str:
                m = re.match(
                    r"^data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\s]+)$",
                    avatar_str,
                    re.IGNORECASE,
                )
                if not m:
                    return {
                        "ok": False,
                        "message": "รองรับเฉพาะไฟล์รูปภาพ JPG, PNG หรือ WebP เท่านั้น",
                    }
                try:
                    raw_bytes = base64.b64decode(m.group(2), validate=False)
                except Exception:
                    return {"ok": False, "message": "ข้อมูลไฟล์รูป Avatar ไม่ถูกต้อง"}
                if len(raw_bytes) <= 0 or len(raw_bytes) > 2 * 1024 * 1024:
                    return {"ok": False, "message": "ขนาดรูป Avatar ต้องไม่เกิน 2 MB"}
                try:
                    validate_image_bytes(raw_bytes, max_size_bytes=2 * 1024 * 1024)
                except SecurityPolicyError as exc:
                    return {"ok": False, "message": f"รูปภาพไม่ผ่านการตรวจสอบ: {exc}"}
                mime_sub = "jpeg" if m.group(1).lower() == "jpg" else m.group(1).lower()
                clean_b64 = base64.b64encode(raw_bytes).decode("ascii")
                avatar = f"data:image/{mime_sub};base64,{clean_b64}"
            else:
                avatar = ""

        prof = self.cache_manager.save_secretary_profile(
            name=name,
            avatar=avatar,
            reset_name=reset_name,
            reset_avatar=reset_avatar,
        )
        return {
            "ok": True,
            "name": prof.get("name", ""),
            "avatar": prof.get("avatar", ""),
            "message": "บันทึกการตั้งค่าตัวตนเลขา AI เรียบร้อยแล้ว",
        }

    @staticmethod
    def _is_document_or_screenshot_row(rd: dict[str, Any], fname: str = "", path: str = "") -> bool:
        """Return True if a cached row looks like a screenshot, screen recording, document, receipt, or flat graphic."""
        flat_r = float(rd.get("border_flat_ratio") or 0.0)
        white_r = float(rd.get("border_white_ratio") or 0.0)
        border_std = rd.get("border_std")
        if flat_r >= 0.36 or white_r >= 0.26:
            return True
        if border_std is not None and float(border_std) < 8.0 and flat_r >= 0.20:
            return True
        low_fn = (fname or (Path(path).name if path else "")).lower()
        low_full = str(path or "").lower()
        screenshot_kws = (
            "screenshot", "screenshots", "screen_shot", "screenrecord", "screen_record",
            "screen_", "screen-", "capture", "snip", "ภาพหน้าจอ", "สกรีนช็อต",
        )
        if any(k in low_full or k in low_fn for k in screenshot_kws):
            return True
        doc_kws = (
            "doc", "scan", "receipt", "slip", "note", "line_", "chat_", "meme",
            "poster", "flyer", "banner", "slide", "ppt", "pdf", "invoice", "bill", "qr_",
        )
        if any(k in low_fn for k in doc_kws):
            return True
        if path:
            try:
                parts_low = {p.lower() for p in Path(path).parts}
                if parts_low & {
                    "screenshots", "screenshot", "screen_shot", "screenrecord",
                    "screen captures", "documents", "receipts", "slips", "scans",
                    "ภาพหน้าจอ", "สกรีนช็อต",
                }:
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _is_warm_golden_photo(path: str) -> bool:
        """Lightweight check that an image is a real warm-toned photo (not a white/gray document or cool graphic)."""
        try:
            p = Path(path)
            st = p.stat()
            cache = getattr(MobileAppState, "_golden_tone_cache", None)
            if cache is None:
                cache = {}
                MobileAppState._golden_tone_cache = cache
            key = (str(p), int(getattr(st, "st_mtime_ns", 0)))
            if key in cache:
                return cache[key]
            from PIL import Image
            with Image.open(p) as im:
                try:
                    im.draft("RGB", (64, 64))
                except Exception:
                    pass
                rgb = im.convert("RGB").resize((48, 48))
                raw = rgb.tobytes()
            if not raw:
                cache[key] = False
                return False
            n = len(raw) // 3
            sum_r = sum_b = white_cnt = gray_cnt = 0
            for i in range(0, len(raw), 3):
                r = raw[i]
                g = raw[i + 1]
                b = raw[i + 2]
                sum_r += r
                sum_b += b
                if r > 235 and g > 235 and b > 235:
                    white_cnt += 1
                if max(r, g, b) - min(r, g, b) < 12:
                    gray_cnt += 1
            if (white_cnt / n) > 0.45 or (gray_cnt / n) > 0.80:
                cache[key] = False
                return False
            mean_r = sum_r / n
            mean_b = sum_b / n
            is_warm = (mean_r > mean_b * 1.03) and ((mean_r - mean_b) >= 4.0)
            if len(cache) > 2048:
                cache.clear()
            cache[key] = is_warm
            return is_warm
        except Exception:
            return False

    def get_collections_overview_payload(self) -> dict[str, Any]:
        """Build Google-Photos-style Memories Carousel & Collections counts/previews from cache.db and local folders."""
        quick_folders = _discover_quick_folders()
        sessions = self.cache_manager.list_scan_sessions(limit=24)

        best_items: list[dict[str, Any]] = []
        golden_items: list[dict[str, Any]] = []
        selfie_items: list[dict[str, Any]] = []
        bokeh_items: list[dict[str, Any]] = []
        place_groups: dict[str, list[dict[str, Any]]] = {}
        person_groups: dict[str, list[dict[str, Any]]] = {}
        doc_items: list[dict[str, Any]] = []
        unknown_location_labels = (
            "ไม่ระบุสถานที่",
            "ไม่ระบุ",
            "unknown location",
            "unknown",
            "unknown place",
            "no location",
            "未知地点",
            "未知地點",
            "場所不明",
            "위치 알 수 없음",
            "ubicación desconocida",
            "lieu inconnu",
            "unbekannter ort",
        )
        unknown_loc_placeholders = ", ".join("?" for _ in unknown_location_labels)

        try:
            with self.cache_manager._lock:
                cols_sql = """
                    SELECT file_path, destination_path, captured_at, timestamp_source, category,
                           faces_detected, eyes_closed, blur_type, bokeh_score,
                           border_flat_ratio, border_white_ratio, border_std,
                           location_name, person_labels, effective_sharpness
                    FROM photo_cache
                """
                not_screenshot_sql = """
                    AND LOWER(COALESCE(destination_path, file_path, '')) NOT LIKE '%screenshot%'
                    AND LOWER(COALESCE(destination_path, file_path, '')) NOT LIKE '%screen_shot%'
                    AND LOWER(COALESCE(destination_path, file_path, '')) NOT LIKE '%screenrecord%'
                    AND LOWER(COALESCE(destination_path, file_path, '')) NOT LIKE '%capture%'
                    AND COALESCE(destination_path, file_path, '') NOT LIKE '%ภาพหน้าจอ%'
                    AND COALESCE(destination_path, file_path, '') NOT LIKE '%สกรีนช็อต%'
                """
                best_rows = self.cache_manager._conn.execute(
                    cols_sql + f"""
                    WHERE (category = ? OR (COALESCE(category, '') = '' AND blur_type IN ('sharp', 'bokeh', 'portrait_dof') AND COALESCE(effective_sharpness, 0) >= 160.0))
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                      {not_screenshot_sql}
                    ORDER BY CASE WHEN timestamp_source = 'exif' THEN 0 ELSE 1 END,
                             COALESCE(effective_sharpness, 0) DESC, updated_at DESC
                    LIMIT 300
                    """,
                    (config.FOLDER_BEST_PICKS,),
                ).fetchall()
                golden_rows = self.cache_manager._conn.execute(
                    cols_sql + f"""
                    WHERE timestamp_source = 'exif'
                      AND COALESCE(category, '') NOT IN (?, ?)
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                      {not_screenshot_sql}
                    ORDER BY COALESCE(effective_sharpness, 0) DESC, updated_at DESC
                    LIMIT 800
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                ).fetchall()
                selfie_rows = self.cache_manager._conn.execute(
                    cols_sql + f"""
                    WHERE COALESCE(faces_detected, 0) > 0
                      AND COALESCE(eyes_closed, 0) = 0
                      AND COALESCE(category, '') NOT IN (?, ?)
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                      {not_screenshot_sql}
                    ORDER BY CASE WHEN timestamp_source = 'exif' THEN 0 ELSE 1 END,
                             CASE WHEN blur_type IN ('sharp', 'bokeh', 'portrait_dof') THEN 0 ELSE 1 END,
                             COALESCE(effective_sharpness, 0) DESC,
                             updated_at DESC
                    LIMIT 2500
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                ).fetchall()
                bokeh_rows = self.cache_manager._conn.execute(
                    cols_sql + f"""
                    WHERE (blur_type IN ('bokeh', 'portrait_dof') OR COALESCE(bokeh_score, 0) >= 0.015)
                      AND COALESCE(category, '') NOT IN (?, ?)
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                      {not_screenshot_sql}
                    ORDER BY CASE WHEN timestamp_source = 'exif' THEN 0 ELSE 1 END,
                             COALESCE(bokeh_score, 0) DESC, COALESCE(effective_sharpness, 0) DESC, updated_at DESC
                    LIMIT 600
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                ).fetchall()
                place_rows = self.cache_manager._conn.execute(
                    cols_sql + f"""
                    WHERE location_name IS NOT NULL
                      AND TRIM(location_name) != ''
                      AND LOWER(TRIM(location_name)) NOT IN ({unknown_loc_placeholders})
                      AND COALESCE(category, '') NOT IN (?, ?)
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                      {not_screenshot_sql}
                    ORDER BY CASE WHEN timestamp_source = 'exif' THEN 0 ELSE 1 END, updated_at DESC
                    LIMIT 2500
                    """,
                    (*unknown_location_labels, config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                ).fetchall()
                person_rows = self.cache_manager._conn.execute(
                    cols_sql + """
                    WHERE (COALESCE(person_labels, '') != '' OR COALESCE(faces_detected, 0) > 0)
                      AND COALESCE(category, '') NOT IN (?, ?)
                      AND COALESCE(border_flat_ratio, 0) < 0.36
                      AND COALESCE(border_white_ratio, 0) < 0.26
                    ORDER BY COALESCE(effective_sharpness, 0) DESC, updated_at DESC
                    LIMIT 2500
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                ).fetchall()
                recent_rows = self.cache_manager._conn.execute(
                    cols_sql + " ORDER BY updated_at DESC LIMIT 400"
                ).fetchall()
        except Exception:
            best_rows = golden_rows = selfie_rows = bokeh_rows = place_rows = person_rows = recent_rows = []

        def _row_to_entry(r: Any) -> tuple[dict[str, Any], dict[str, Any], str, str] | None:
            rd = dict(r)
            fp = str(rd.get("destination_path") or rd.get("file_path") or "").strip()
            orig_fp = str(rd.get("file_path") or fp).strip()
            active_p = fp if (fp and Path(fp).is_file()) else (orig_fp if (orig_fp and Path(orig_fp).is_file()) else "")
            if not active_p:
                return None
            fname = Path(active_p).name
            entry = {
                "filename": fname,
                "path": active_p,
                "category": str(rd.get("category") or ""),
                "blur_type": str(rd.get("blur_type") or "sharp"),
                "faces_detected": int(rd.get("faces_detected") or 0),
                "location_name": str(rd.get("location_name") or "").strip(),
                "captured_at": str(rd.get("captured_at") or ""),
            }
            return rd, entry, fname, active_p

        def _collect_exif_first_and_shuffle(rows_in: list[Any], limit: int = 24) -> list[dict[str, Any]]:
            exif_pool: list[dict[str, Any]] = []
            fallback_pool: list[dict[str, Any]] = []
            seen: set[str] = set()
            for r in rows_in:
                parsed = _row_to_entry(r)
                if not parsed:
                    continue
                rd, entry, fname, active_p = parsed
                if active_p in seen or self._is_document_or_screenshot_row(rd, fname, active_p):
                    continue
                seen.add(active_p)
                if str(rd.get("timestamp_source") or "").lower() == "exif":
                    exif_pool.append(entry)
                else:
                    fallback_pool.append(entry)
            pool = exif_pool if exif_pool else fallback_pool
            random.shuffle(pool)
            return pool[:limit]

        best_items = _collect_exif_first_and_shuffle(best_rows, 24)

        golden_cands: list[tuple[dict[str, Any], str]] = []
        seen_golden: set[str] = set()
        for r in golden_rows:
            parsed = _row_to_entry(r)
            if not parsed:
                continue
            rd, entry, fname, active_p = parsed
            if active_p in seen_golden or self._is_document_or_screenshot_row(rd, fname, active_p):
                continue
            cap_str = entry["captured_at"]
            mins = -1
            if "T" in cap_str:
                try:
                    tpart = cap_str.split("T", 1)[1]
                    mins = int(tpart[:2]) * 60 + int(tpart[3:5])
                except Exception:
                    mins = -1
            # Golden Hour: 05:30-08:00 (330..480) or 16:30-19:15 (990..1155)
            if not ((330 <= mins <= 480) or (990 <= mins <= 1155)):
                continue
            seen_golden.add(active_p)
            golden_cands.append((entry, active_p))

        random.shuffle(golden_cands)
        for entry, active_p in golden_cands[:60]:
            if not self._is_warm_golden_photo(active_p):
                continue
            golden_items.append(entry)
            if len(golden_items) >= 24:
                break

        selfie_items = _collect_exif_first_and_shuffle(selfie_rows, 24)
        bokeh_items = _collect_exif_first_and_shuffle(bokeh_rows, 24)

        exif_place_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        fallback_place_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen_place: set[str] = set()
        for r in place_rows:
            parsed = _row_to_entry(r)
            if not parsed:
                continue
            rd, entry, fname, active_p = parsed
            if active_p in seen_place or self._is_document_or_screenshot_row(rd, fname, active_p):
                continue
            loc = entry["location_name"]
            if not loc or loc.strip().lower() in unknown_location_labels:
                continue
            seen_place.add(active_p)
            if str(rd.get("timestamp_source") or "").lower() == "exif":
                exif_place_rows.append((rd, entry))
            else:
                fallback_place_rows.append((rd, entry))
        for _rd, entry in (exif_place_rows if exif_place_rows else fallback_place_rows):
            place_groups.setdefault(entry["location_name"], []).append(entry)

        for r in person_rows:
            parsed = _row_to_entry(r)
            if not parsed:
                continue
            rd, entry, fname, active_p = parsed
            if self._is_document_or_screenshot_row(rd, fname, active_p):
                continue
            persons_raw = str(rd.get("person_labels") or "").strip()
            faces = entry["faces_detected"]
            if persons_raw:
                for pl in [x.strip() for x in persons_raw.split(",") if x.strip()]:
                    person_groups.setdefault(pl, []).append(entry)
            elif faces > 0:
                lbl = "ภาพบุคคล (Portraits)" if faces == 1 else "ภาพกลุ่ม / ครอบครัว"
                person_groups.setdefault(lbl, []).append(entry)

        for r in recent_rows:
            parsed = _row_to_entry(r)
            if not parsed:
                continue
            rd, entry, fname, active_p = parsed
            if self._is_document_or_screenshot_row(rd, fname, active_p):
                if len(doc_items) < 24:
                    doc_items.append(entry)

        recent_place_items: list[dict[str, Any]] = []
        for _loc_name, plist in place_groups.items():
            recent_place_items.extend(plist[:6])
        random.shuffle(recent_place_items)
        recent_place_items = recent_place_items[:24]

        memories = [
            {
                "id": "best_picks",
                "title_th": "Best Picks คัดพิเศษ",
                "title_en": "Best Picks",
                "subtitle_th": "ภาพคมชัดที่สุดที่ AI คัดให้",
                "subtitle_en": "Sharpest AI-curated shots",
                "count": len(best_items) or int(self.counts.get("best", 0)),
                "gradient": "linear-gradient(135deg, #2563EB, #38BDF8)",
                "cover_path": best_items[0]["path"] if best_items else "",
                "items": best_items[:12],
            },
            {
                "id": "golden_hour",
                "title_th": "แสงสีทอง (Golden Hour)",
                "title_en": "Golden Hour",
                "subtitle_th": "ช่วงเช้าตรู่และยามเย็นแสนอบอุ่น",
                "subtitle_en": "Warm sunrise & sunset moments",
                "count": len(golden_items),
                "gradient": "linear-gradient(135deg, #F59E0B, #EF4444)",
                "cover_path": golden_items[0]["path"] if golden_items else "",
                "items": golden_items[:12],
            },
            {
                "id": "selfies",
                "title_th": "เซลฟี่ & รอยยิ้ม",
                "title_en": "Selfies & Faces",
                "subtitle_th": "ภาพบุคคลตาเปิดคมชัด",
                "subtitle_en": "Crisp portraits with open eyes",
                "count": len(selfie_items),
                "gradient": "linear-gradient(135deg, #F43F5E, #FB7185)",
                "cover_path": selfie_items[0]["path"] if selfie_items else "",
                "items": selfie_items[:12],
            },
            {
                "id": "bokeh",
                "title_th": "หน้าชัดหลังเบลอ (Bokeh)",
                "title_en": "Bokeh & Portrait DOF",
                "subtitle_th": "โบเก้ละลายหลังสวยงาม",
                "subtitle_en": "Artistic shallow depth of field",
                "count": len(bokeh_items),
                "gradient": "linear-gradient(135deg, #7C3AED, #EC4899)",
                "cover_path": bokeh_items[0]["path"] if bokeh_items else "",
                "items": bokeh_items[:12],
            },
            {
                "id": "recent_places",
                "title_th": "สถานที่ล่าสุด",
                "title_en": "Recent Places",
                "subtitle_th": f"{len(place_groups)} พิกัดสถานที่ในคลัง",
                "subtitle_en": f"{len(place_groups)} mapped locations",
                "count": sum(len(v) for v in place_groups.values()),
                "gradient": "linear-gradient(135deg, #10B981, #06B6D4)",
                "cover_path": recent_place_items[0]["path"] if recent_place_items else "",
                "items": recent_place_items[:12],
            },
        ]

        collections = {
            "pinned": {
                "count": len(best_items) + (1 if self.current_input_dir else 0),
                "items": best_items[:12],
                "pinned_folder": self.current_input_dir or (quick_folders[0]["path"] if quick_folders else ""),
            },
            "on_device": {
                "count": len(quick_folders),
                "folders": quick_folders[:12],
            },
            "places": {
                "count": len(place_groups),
                "photo_count": sum(len(v) for v in place_groups.values()),
                "groups": [
                    {"name": k, "count": len(v), "cover_path": v[0]["path"], "items": v[:12]}
                    for k, v in list(place_groups.items())[:16]
                ],
            },
            "albums": {
                "count": len(sessions),
                "sessions": [
                    {
                        "session_id": s.session_id,
                        "title": Path(s.input_folder).name or s.input_folder,
                        "input_folder": s.input_folder,
                        "total_files": s.total_files,
                        "best_count": s.best_count,
                        "timestamp": s.timestamp,
                    }
                    for s in sessions[:12]
                ],
            },
            "people_pets": {
                "count": len(person_groups),
                "photo_count": sum(len(v) for v in person_groups.values()),
                "groups": [
                    {"name": k, "count": len(v), "cover_path": v[0]["path"], "items": v[:12]}
                    for k, v in list(person_groups.items())[:16]
                ],
            },
            "documents": {
                "count": len(doc_items),
                "items": doc_items[:16],
            },
        }
        return {
            "ok": True,
            "memories": memories,
            "collections": collections,
        }

    def refresh_collections_index(
        self,
        max_gps: int = 350,
        max_faces: int = 200,
        allow_network_geocode: bool = True,
        lang: str = "th",
        time_budget_sec: float = 8.0,
    ) -> dict[str, Any]:
        """Enrich missing EXIF GPS/location_name and face-cluster person_labels in cache.db."""
        from core.smart_organizer import (
            cluster_face_labels,
            extract_exif_gps,
            reverse_geocode_location,
            DEFAULT_UNKNOWN_LOCATION,
        )
        deadline = time.monotonic() + max(1.0, float(time_budget_sec or 8.0))
        gps_updated = 0
        people_updated = 0
        lang_code = str(lang or "th").strip().lower().split("-")[0].split("_")[0] or "th"

        # 1. Enrich missing GPS / location_name for existing files
        try:
            with self.cache_manager._lock:
                gps_rows = self.cache_manager._conn.execute(
                    """
                    SELECT input_dir, file_path, destination_path, gps_lat, gps_lon, location_name
                    FROM photo_cache
                    WHERE (gps_lat IS NULL OR gps_lon IS NULL OR COALESCE(TRIM(location_name), '') = '')
                      AND COALESCE(category, '') NOT IN (?, ?)
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES, int(max_gps) * 2),
                ).fetchall()
        except Exception:
            gps_rows = []

        checked_gps = 0
        for r in gps_rows:
            if checked_gps >= max_gps or time.monotonic() > deadline:
                break
            rd = dict(r)
            in_dir = str(rd.get("input_dir") or "").strip()
            fp_raw = str(rd.get("file_path") or "").strip()
            dst_raw = str(rd.get("destination_path") or "").strip()
            active_p = Path(dst_raw) if (dst_raw and Path(dst_raw).is_file()) else (Path(fp_raw) if (fp_raw and Path(fp_raw).is_file()) else None)
            if active_p is None:
                continue
            checked_gps += 1
            lat = rd.get("gps_lat")
            lon = rd.get("gps_lon")
            if lat is None or lon is None:
                coords = extract_exif_gps(active_p)
                if coords is not None:
                    lat, lon = coords
            if lat is None or lon is None:
                continue
            loc = str(rd.get("location_name") or "").strip()
            if not loc or loc == DEFAULT_UNKNOWN_LOCATION:
                loc = reverse_geocode_location(
                    float(lat),
                    float(lon),
                    cache_manager=self.cache_manager,
                    allow_network=allow_network_geocode and (time.monotonic() < deadline),
                    lang=lang_code,
                )
                if loc == DEFAULT_UNKNOWN_LOCATION:
                    loc = ""
            self.cache_manager.save_photo_metadata_tags(
                in_dir or str(active_p.parent),
                fp_raw or str(active_p),
                gps_lat=float(lat),
                gps_lon=float(lon),
                location_name=loc,
            )
            gps_updated += 1

        # 2. Cluster faces & persist person_labels for photos with faces_detected > 0
        try:
            with self.cache_manager._lock:
                face_rows = self.cache_manager._conn.execute(
                    """
                    SELECT input_dir, file_path, destination_path, faces_detected, person_labels
                    FROM photo_cache
                    WHERE COALESCE(faces_detected, 0) > 0
                      AND COALESCE(TRIM(person_labels), '') = ''
                      AND COALESCE(category, '') NOT IN (?, ?)
                    ORDER BY COALESCE(effective_sharpness, 0) DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES, int(max_faces) * 2),
                ).fetchall()
        except Exception:
            face_rows = []

        face_items: list[dict[str, Any]] = []
        key_to_orig: dict[str, tuple[str, str]] = {}
        for r in face_rows:
            if len(face_items) >= max_faces or time.monotonic() > deadline:
                break
            rd = dict(r)
            in_dir = str(rd.get("input_dir") or "").strip()
            fp_raw = str(rd.get("file_path") or "").strip()
            dst_raw = str(rd.get("destination_path") or "").strip()
            active_p = Path(dst_raw) if (dst_raw and Path(dst_raw).is_file()) else (Path(fp_raw) if (fp_raw and Path(fp_raw).is_file()) else None)
            if active_p is None:
                continue
            k = os.path.normcase(os.path.abspath(str(active_p)))
            key_to_orig[k] = (in_dir or str(active_p.parent), fp_raw or str(active_p))
            face_items.append({"path": str(active_p), "faces_detected": int(rd.get("faces_detected") or 0)})

        if face_items and time.monotonic() < deadline:
            try:
                labels_map = cluster_face_labels(face_items, multi_face_mode="family_group")
                for k, lbls in labels_map.items():
                    orig_pair = key_to_orig.get(k)
                    if orig_pair and lbls:
                        self.cache_manager.save_photo_metadata_tags(
                            orig_pair[0],
                            orig_pair[1],
                            person_labels=lbls,
                        )
                        people_updated += 1
            except Exception:
                pass

        overview = self.get_collections_overview_payload()
        C = overview.get("collections") or {}
        return {
            "ok": True,
            "gps_updated": gps_updated,
            "people_updated": people_updated,
            "places_photo_count": int((C.get("places") or {}).get("photo_count") or 0),
            "people_photo_count": int((C.get("people_pets") or {}).get("photo_count") or 0),
            "overview": overview,
        }

    def start_background_geocode_enrich(
        self,
        lang: str = "th",
        max_unique_coords: int = 25,
        time_budget_sec: float = 10.0,
    ) -> bool:
        """Run bounded network reverse-geocoding in a non-blocking single background thread."""
        with self.lock:
            if getattr(self, "_collections_bg_running", False):
                return False
            self._collections_bg_running = True

        def _bg_worker() -> None:
            try:
                from core.smart_organizer import (
                    DEFAULT_UNKNOWN_LOCATION,
                    reverse_geocode_location,
                )

                deadline = time.monotonic() + max(1.0, float(time_budget_sec or 10.0))
                lang_code = str(lang or "th").strip().lower().split("-")[0].split("_")[0] or "th"
                try:
                    with self.cache_manager._lock:
                        rows = self.cache_manager._conn.execute(
                            """
                            SELECT input_dir, file_path, destination_path, gps_lat, gps_lon
                            FROM photo_cache
                            WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL
                              AND COALESCE(TRIM(location_name), '') = ''
                              AND COALESCE(category, '') NOT IN (?, ?)
                            ORDER BY updated_at DESC
                            LIMIT 250
                            """,
                            (config.FOLDER_BLURRY_OR_CLOSED_EYES, config.FOLDER_DUPLICATES),
                        ).fetchall()
                except Exception:
                    rows = []

                seen_coords: set[tuple[str, str]] = set()
                updated = 0
                for r in rows:
                    if time.monotonic() > deadline:
                        break
                    rd = dict(r)
                    lat = float(rd["gps_lat"])
                    lon = float(rd["gps_lon"])
                    ck = (f"{lat:.3f}", f"{lon:.3f}")
                    if ck not in seen_coords:
                        if len(seen_coords) >= max_unique_coords:
                            continue
                        seen_coords.add(ck)
                    loc = reverse_geocode_location(
                        lat,
                        lon,
                        cache_manager=self.cache_manager,
                        allow_network=(time.monotonic() < deadline),
                        lang=lang_code,
                    )
                    if loc and loc != DEFAULT_UNKNOWN_LOCATION:
                        in_dir = str(rd.get("input_dir") or "").strip()
                        fp_raw = str(rd.get("file_path") or "").strip()
                        if in_dir and fp_raw:
                            self.cache_manager.save_photo_metadata_tags(
                                in_dir,
                                fp_raw,
                                gps_lat=lat,
                                gps_lon=lon,
                                location_name=loc,
                            )
                            updated += 1
                if updated and hasattr(self, "bump_sync"):
                    self.bump_sync("sync", {"collections_enriched": updated})
            except Exception:
                pass
            finally:
                with self.lock:
                    self._collections_bg_running = False

        threading.Thread(target=_bg_worker, daemon=True).start()
        return True


MANIFEST_JSON = json.dumps(
    {
        "name": "PhotoOrganizerAI",
        "short_name": "PhotoAI",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0F172A",
        "theme_color": "#2563EB",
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
    <linearGradient id="poaiBg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0F172A"/>
      <stop offset="100%" stop-color="#1E1B4B"/>
    </linearGradient>
    <linearGradient id="poaiP1" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#2563EB"/>
      <stop offset="100%" stop-color="#38BDF8"/>
    </linearGradient>
    <linearGradient id="poaiP2" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#7C3AED"/>
      <stop offset="100%" stop-color="#EC4899"/>
    </linearGradient>
    <linearGradient id="poaiP3" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#F59E0B"/>
      <stop offset="100%" stop-color="#EF4444"/>
    </linearGradient>
    <linearGradient id="poaiP4" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#10B981"/>
      <stop offset="100%" stop-color="#06B6D4"/>
    </linearGradient>
    <linearGradient id="poaiStar" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="100%" stop-color="#FDE68A"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="30" fill="url(#poaiBg)"/>
  <!-- 4 Vibrant Multi-Color Camera Shutter Pinwheel Petals -->
  <path d="M64 16 C82 16 96 30 96 48 C96 58 88 64 76 64 L64 64 L64 28 C64 21 60 16 64 16 Z" fill="url(#poaiP1)"/>
  <path d="M112 64 C112 82 98 96 80 96 C70 96 64 88 64 76 L64 64 L100 64 C107 64 112 60 112 64 Z" fill="url(#poaiP2)"/>
  <path d="M64 112 C46 112 32 98 32 80 C32 70 40 64 52 64 L64 64 L64 100 C64 107 68 112 64 112 Z" fill="url(#poaiP3)"/>
  <path d="M16 64 C16 46 30 32 48 32 C58 32 64 40 64 52 L64 64 L28 64 C21 64 16 68 16 64 Z" fill="url(#poaiP4)"/>
  <!-- Central AI Sparkle Star -->
  <circle cx="64" cy="64" r="18" fill="#0F172A" opacity="0.78"/>
  <path d="M64 43 L68.8 59.2 L85 64 L68.8 68.8 L64 85 L59.2 68.8 L43 64 L59.2 59.2 Z" fill="url(#poaiStar)"/>
  <circle cx="96" cy="28" r="4" fill="#38BDF8"/>
  <circle cx="30" cy="98" r="3.5" fill="#FBBF24"/>
</svg>"""


MOBILE_HTML = r"""<!doctype html>
<html lang="en" translate="no" class="notranslate">
<head>
<meta charset="utf-8">
<meta name="google" content="notranslate">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0f172a">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="PhotoOrganizerAI">
<meta name="mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<title>PhotoOrganizerAI</title>
<script>
(function(){
  try {
    var s = parseFloat(localStorage.getItem('photoai_font_scale') || '1');
    var valid = [1, 1.15, 1.3, 1.5];
    var best = 1;
    for (var i = 0; i < valid.length; i++) {
      if (Math.abs(valid[i] - s) < 0.03) { best = valid[i]; break; }
    }
    document.documentElement.style.setProperty('--font-scale', String(best));
    document.documentElement.dataset.fontScale = String(Math.round(best * 100));
  } catch (e) {}
})();
</script>
<style>
  :root {
    --font-scale: 1;
    --bg: #0F172A;
    --bg-grad:
      radial-gradient(circle at 8% 0%, rgba(37,99,235,0.20), transparent 40%),
      radial-gradient(circle at 88% 8%, rgba(236,72,153,0.16), transparent 36%),
      radial-gradient(circle at 52% 96%, rgba(16,185,129,0.13), transparent 42%);
    --surface: rgba(30, 41, 59, 0.78);
    --surface-solid: #111827;
    --surface2: rgba(51, 65, 85, 0.72);
    --input-bg: rgba(15, 23, 42, 0.86);
    --nav-bg: rgba(15, 23, 42, 0.88);
    --topbar-bg: rgba(15, 23, 42, 0.84);
    --border: rgba(148,163,184,0.18);
    --border-strong: rgba(148,163,184,0.34);
    --text: #F8FAFC;
    --text-soft: #CBD5E1;
    --muted: #94A3B8;
    --primary: #2563EB;
    --primary-2: #38BDF8;
    --primary-glow: rgba(37,99,235,0.34);
    --green: #10B981;
    --amber: #F59E0B;
    --red: #EF4444;
    /* Distinct Category Gradients (Vibrant Google Photos+) */
    --cat-photos-grad: linear-gradient(135deg, #2563EB, #38BDF8);
    --cat-collections-grad: linear-gradient(135deg, #7C3AED, #EC4899);
    --cat-scan-grad: linear-gradient(135deg, #F59E0B, #EF4444);
    --cat-places-grad: linear-gradient(135deg, #10B981, #06B6D4);
    --cat-people-grad: linear-gradient(135deg, #F43F5E, #FB7185);
    --cat-trash-grad: linear-gradient(135deg, #FB923C, #475569);
    --radius: 22px;
    --shadow-card: 0 10px 30px rgba(2, 6, 23, 0.28);
    --sidebar-w: clamp(248px, 16rem, 320px);
    --safe-bottom: env(safe-area-inset-bottom, 0px);
  }
  body.theme-light {
    --bg: #F8FAFC;
    --bg-grad:
      radial-gradient(circle at 10% 0%, rgba(56,189,248,0.16), transparent 40%),
      radial-gradient(circle at 90% 8%, rgba(236,72,153,0.12), transparent 38%),
      radial-gradient(circle at 50% 96%, rgba(16,185,129,0.11), transparent 42%);
    --surface: rgba(255, 255, 255, 0.88);
    --surface-solid: #FFFFFF;
    --surface2: rgba(241, 245, 249, 0.92);
    --input-bg: #FFFFFF;
    --nav-bg: rgba(255, 255, 255, 0.90);
    --topbar-bg: rgba(248, 250, 252, 0.88);
    --border: rgba(15, 23, 42, 0.10);
    --border-strong: rgba(15, 23, 42, 0.20);
    --text: #0F172A;
    --text-soft: #334155;
    --muted: #64748B;
    --shadow-card: 0 10px 28px rgba(15, 23, 42, 0.07);
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html {
    font-size: calc(16px * var(--font-scale, 1));
  }
  html, body {
    margin: 0; padding: 0; background: var(--bg); background-image: var(--bg-grad); background-attachment: fixed; color: var(--text);
    font-family: "Segoe UI Variable", "Segoe UI", -apple-system, BlinkMacSystemFont, "Noto Sans Thai", Roboto, sans-serif;
    overflow-x: hidden;
    overflow-y: auto !important;
    height: auto !important;
    min-height: 100vh;
    min-height: 100dvh;
    position: static !important;
    touch-action: pan-y pinch-zoom;
    -webkit-overflow-scrolling: touch;
    overscroll-behavior-y: auto;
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
    display: flex; align-items: center; justify-content: space-between; gap: 10px; width: 100%; flex-wrap: wrap;
  }
  .topbar-row2 {
    display: flex; align-items: center; justify-content: flex-start; gap: 6px; width: 100%; flex-wrap: wrap;
  }
  @media (max-width: 520px) {
    .topbar { padding: calc(8px + env(safe-area-inset-top, 0px)) 10px 8px; gap: 6px; }
    .topbar-row2 { gap: 5px; }
    .topbar-row2 .btn, .topbar-row2 select {
      font-size: 0.7rem !important;
      padding: 0.36rem 0.5rem !important;
      line-height: 1.2 !important;
      white-space: nowrap;
      max-width: 100%;
    }
    .font-zoom-btn, .font-zoom-val {
      font-size: 0.68rem !important;
      padding: 0.34rem 0.42rem !important;
    }
    .btn-row .btn {
      font-size: 0.76rem !important;
      padding: 0.58rem 0.55rem !important;
      line-height: 1.25 !important;
      white-space: normal !important;
      word-break: keep-all;
      overflow-wrap: break-word;
    }
    .seg button {
      font-size: 0.72rem !important;
      padding: 0.48rem 0.35rem !important;
      line-height: 1.2 !important;
      white-space: normal !important;
      word-break: keep-all;
    }
    .nav-btn { font-size: 0.68rem !important; padding: 6px 2px !important; }
  }
  .font-zoom-group {
    display: inline-flex; align-items: center; flex: 0 0 auto;
    background: var(--surface2); border: 1px solid var(--border);
    border-radius: 10px; overflow: hidden;
  }
  .font-zoom-group.is-zoomed {
    border-color: rgba(59,130,246,0.55);
    box-shadow: 0 0 0 1px rgba(59,130,246,0.22);
  }
  .font-zoom-btn, .font-zoom-val {
    border: none; background: transparent; color: var(--text);
    font-weight: 700; font-size: 0.76rem; line-height: 1.1;
    padding: 0.42rem 0.55rem; cursor: pointer; white-space: nowrap;
    display: inline-flex; align-items: center; justify-content: center;
    transition: background-color 0.14s ease, color 0.14s ease, opacity 0.14s ease;
  }
  .font-zoom-btn:hover:not(:disabled), .font-zoom-val:hover {
    background: rgba(59,130,246,0.16); color: #60a5fa;
  }
  body.theme-light .font-zoom-btn:hover:not(:disabled), body.theme-light .font-zoom-val:hover {
    color: #2563eb;
  }
  .font-zoom-btn:disabled { opacity: 0.38; cursor: not-allowed; }
  .font-zoom-val {
    border-left: 1px solid var(--border); border-right: 1px solid var(--border);
    min-width: 3.1em; color: var(--text-soft); font-variant-numeric: tabular-nums;
  }
  .font-zoom-group.is-zoomed .font-zoom-val {
    color: #60a5fa; background: rgba(59,130,246,0.12);
  }
  body.theme-light .font-zoom-group.is-zoomed .font-zoom-val { color: #2563eb; }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1; }
  .brand-icon {
    width: 2.25rem; height: 2.25rem; border-radius: 11px; flex: 0 0 auto;
    background: linear-gradient(135deg,#3b82f6,#8b5cf6);
    display: grid; place-items: center; font-size: 1.125rem; box-shadow: 0 4px 14px var(--primary-glow);
  }
  .brand-text { min-width: 0; overflow: hidden; }
  .brand-title { font-weight: 800; font-size: 1.05rem; letter-spacing: -0.02em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .brand-title > span:first-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .brand-title > span + span { flex: 0 0 auto; white-space: nowrap; }
  @media (max-width: 420px) { .brand-title { font-size: 0.95rem; } }
  .brand-sub { font-size: 0.74rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pill-badge {
    font-size: 0.74rem; padding: 5px 12px; border-radius: 999px; white-space: nowrap; flex: 0 0 auto;
    background: rgba(59,130,246,0.16); color: #60a5fa; border: 1px solid rgba(59,130,246,0.32);
    font-weight: 700; display: inline-flex; align-items: center; gap: 6px;
  }
  body.theme-light .pill-badge { color: #2563eb; background: rgba(59,130,246,0.12); }

  main, .app-shell, .container, .main-content, .tab-content, .tab-panel, .view {
    overflow-y: visible !important;
    height: auto !important;
  }
  main {
    padding: 16px 14px calc(132px + env(safe-area-inset-bottom, 0px));
    padding-bottom: calc(max(132px, 8.2rem) + env(safe-area-inset-bottom, 0px));
    max-width: 740px; margin: 0 auto;
  }
  .view { display: none; animation: fadeIn 0.18s ease-out; }
  .view.active { display: block; }
  @keyframes fadeIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: none; } }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 16px; margin-bottom: 14px;
    box-shadow: var(--shadow-card); word-break: break-word; overflow-wrap: break-word;
    transition: border-color 0.18s ease, box-shadow 0.18s ease;
  }
  .card:hover { border-color: var(--border-strong); }
  .card-title {
    font-size: 0.9rem; font-weight: 700; color: var(--text);
    margin: 0 0 12px; display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    word-break: break-word; overflow-wrap: break-word;
  }

  .chips { display: flex; flex-wrap: wrap; gap: 8px; overflow-x: auto; padding-bottom: 6px; scrollbar-width: none; touch-action: pan-x pan-y; }
  .chips::-webkit-scrollbar { display: none; }
  .chip {
    flex: 0 0 auto; border: 1px solid var(--border); background: var(--surface2);
    color: var(--text); border-radius: 999px; padding: 0.48rem 0.85rem;
    font-size: 0.82rem; font-weight: 600; cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 70vw;
    transition: all 0.14s ease;
  }
  .chip:hover { border-color: var(--primary); transform: translateY(-1px); }
  .chip.active { background: linear-gradient(135deg, var(--primary), var(--primary-2)); border-color: transparent; color: #fff; box-shadow: 0 4px 12px var(--primary-glow); }
  .chip .cnt { font-size: 0.72rem; opacity: 0.9; background: rgba(0,0,0,0.22); padding: 1px 7px; border-radius: 999px; }
  body.theme-light .chip:not(.active) .cnt { background: rgba(15,23,42,0.10); color: var(--text-soft); }

  .field { margin-top: 12px; }
  .field label { display: block; font-size: 0.78rem; font-weight: 600; color: var(--muted); margin-bottom: 6px; word-break: break-word; }
  .input-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .input-row input { flex: 1 1 180px; min-width: 150px; }
  input[type="text"], input[type="search"], input[type="url"], select {
    width: 100%; background: var(--input-bg); border: 1px solid var(--border); color: var(--text);
    border-radius: 12px; padding: 0.65rem 0.8rem; font-size: 0.88rem; outline: none;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }
  input[type="text"]:focus, input[type="search"]:focus, input[type="url"]:focus, select:focus {
    border-color: var(--primary); box-shadow: 0 0 0 3px rgba(59,130,246,0.18);
  }

  .task-item {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 11px 0; border-bottom: 1px solid var(--border);
  }
  .task-item:last-child { border-bottom: none; padding-bottom: 2px; }
  .task-info { padding-right: 8px; min-width: 0; flex: 1; word-break: break-word; overflow-wrap: break-word; }
  .task-name { font-size: 0.91rem; font-weight: 600; color: var(--text); word-break: break-word; }
  .task-desc { font-size: 0.76rem; color: var(--muted); margin-top: 2px; word-break: break-word; }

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
    display: grid; grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)); gap: 5px;
    background: var(--input-bg); padding: 4px; border-radius: 12px; border: 1px solid var(--border);
  }
  .seg button {
    border: none; background: transparent; color: var(--muted); font-weight: 600;
    padding: 0.55rem 0.45rem; border-radius: 9px; font-size: 0.78rem; cursor: pointer;
    word-break: break-word; line-height: 1.25; transition: all 0.15s ease;
  }
  .seg button:hover { color: var(--text); }
  .seg button.active { background: linear-gradient(135deg, var(--primary), var(--primary-2)); color: #fff; box-shadow: 0 3px 10px var(--primary-glow); }

  .range-row { display: flex; align-items: center; gap: 12px; margin-top: 6px; }
  input[type="range"] { flex: 1; accent-color: var(--primary); height: 6px; cursor: pointer; }
  .range-val { min-width: 3rem; text-align: right; font-weight: 800; color: var(--primary); font-size: 0.95rem; }
  .preset-row { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
  .preset-pill {
    border: 1px solid var(--border); background: var(--input-bg); color: var(--text-soft);
    border-radius: 999px; padding: 0.28rem 0.65rem; font-size: 0.72rem; font-weight: 600; cursor: pointer;
    word-break: break-word; transition: all 0.14s ease;
  }
  .preset-pill:hover, .preset-pill.active { border-color: var(--primary); color: var(--primary); background: rgba(59,130,246,0.12); }

  .btn {
    border: none; border-radius: 12px; padding: 0.72rem 0.95rem; font-size: 0.9rem;
    font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    flex-wrap: wrap; text-align: center; line-height: 1.25; word-break: break-word; overflow-wrap: break-word;
    transition: transform 0.1s ease, opacity 0.15s ease, box-shadow 0.15s ease, filter 0.15s ease;
  }
  .btn:hover:not(:disabled) { filter: brightness(1.07); }
  .btn:active:not(:disabled) { transform: scale(0.97); }
  .btn:disabled { opacity: 0.42; cursor: not-allowed; transform: none; }
  .btn-primary { width: 100%; background: linear-gradient(135deg,#3b82f6,#4f46e5); color: #fff; box-shadow: 0 6px 18px var(--primary-glow); }
  .btn-soft { background: var(--surface2); color: var(--text); border: 1px solid var(--border); padding: 0.6rem 0.8rem; font-size: 0.82rem; }
  .btn-amber { background: linear-gradient(135deg,#f59e0b,#d97706); color: #fff; }
  .btn-danger { background: linear-gradient(135deg,#ef4444,#dc2626); color: #fff; }
  .btn-green { background: linear-gradient(135deg,#22c55e,#16a34a); color: #fff; }
  .btn-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 8px; margin-top: 8px; }

  .prog-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; margin-top: 14px; font-size: 0.78rem; color: var(--muted); font-weight: 600; }
  .prog-pct { color: var(--primary); font-weight: 800; font-size: 0.88rem; }
  .prog-track { width: 100%; height: 11px; background: var(--input-bg); border: 1px solid var(--border); border-radius: 999px; overflow: hidden; margin: 6px 0 8px; }
  .prog-fill { height: 100%; width: 0%; background: linear-gradient(90deg,#3b82f6,#6366f1,#22c55e); transition: width 0.28s ease; border-radius: 999px; }
  .telemetry-panel {
    margin: 8px 0 10px;
    padding: 9px 10px;
    background: var(--input-bg);
    border: 1px solid var(--border);
    border-radius: 12px;
    transition: border-color 0.2s ease, background 0.2s ease;
  }
  .telemetry-panel.tele-done {
    border-color: rgba(34, 197, 94, 0.45);
    background: rgba(34, 197, 94, 0.08);
  }
  .telemetry-panel.tele-paused {
    border-color: rgba(245, 158, 11, 0.45);
    background: rgba(245, 158, 11, 0.08);
  }
  .telemetry-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 6px 10px;
  }
  @media (min-width: 900px) {
    .telemetry-grid {
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }
  }
  .tele-item {
    min-width: 0;
    padding: 5px 7px;
    border-radius: 8px;
    background: rgba(148, 163, 184, 0.06);
  }
  .tele-lbl {
    font-size: 0.69rem;
    color: var(--muted);
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tele-val {
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--text);
    margin-top: 2px;
    font-variant-numeric: tabular-nums;
    word-break: break-word;
  }
  .tele-summary {
    margin-top: 7px;
    padding-top: 7px;
    border-top: 1px dashed var(--border);
    font-size: 0.78rem;
    font-weight: 600;
    color: #22c55e;
    line-height: 1.4;
  }
  .status-txt { font-size: 0.83rem; color: var(--text-soft); line-height: 1.45; word-break: break-word; overflow-wrap: break-word; }

  .stats-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-top: 14px; }
  .stat-box {
    background: var(--input-bg); border: 1px solid var(--border); border-radius: 14px;
    padding: 12px 6px; text-align: center; cursor: pointer; min-width: 0; word-break: break-word;
    transition: transform 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
  }
  .stat-box:hover { transform: translateY(-2px); border-color: var(--primary); box-shadow: 0 6px 16px rgba(0,0,0,0.2); }
  .stat-num { font-size: 1.35rem; font-weight: 800; line-height: 1.15; }
  .stat-lbl { font-size: 0.71rem; color: var(--muted); margin-top: 4px; font-weight: 600; word-break: break-word; }

  .guide-card {
    background: linear-gradient(135deg, rgba(59,130,246,0.10), rgba(99,102,241,0.08));
    border: 1px solid rgba(99,102,241,0.26);
    border-radius: var(--radius); padding: 14px 16px; margin-bottom: 14px; word-break: break-word;
  }
  .guide-steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-top: 10px; }
  .guide-step {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 10px;
    font-size: 0.76rem; color: var(--text-soft); line-height: 1.4; word-break: break-word;
  }
  .guide-step strong { display: block; color: var(--text); font-size: 0.8rem; margin-bottom: 3px; word-break: break-word; }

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
    display: grid; place-items: center; color: #fff; font-size: 0.8125rem; font-weight: 800;
    transition: transform 0.12s ease, background-color 0.12s ease;
  }
  .pcard-chk:hover { transform: scale(1.1); }
  .pcard.checked .pcard-chk { background: var(--red); border-color: #fff; }
  .pcard-badge {
    position: absolute; top: 6px; right: 6px;
    background: rgba(15,23,42,0.92); border: 1px solid rgba(148,163,184,0.45);
    border-radius: 10px; padding: 3px 8px; font-size: 0.68rem; font-weight: 700; line-height: 1.25;
    color: #fde68a; max-width: calc(100% - 38px); white-space: normal; word-break: keep-all;
    text-align: right; box-shadow: 0 2px 8px rgba(0,0,0,0.45);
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
    padding-bottom: calc(max(196px, 12rem) + env(safe-area-inset-bottom, 0px));
  }
  .gal-pager {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    margin-top: 14px; padding: 10px 14px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  }
  .gal-pager-info { font-size: 0.84rem; font-weight: 700; color: var(--text-soft); word-break: break-word; }
  .sticky-action {
    position: fixed; left: 12px; right: 12px; bottom: calc(12px + var(--safe-bottom));
    max-width: 720px; margin: 0 auto; z-index: 25;
    background: var(--nav-bg); backdrop-filter: blur(18px);
    border: 1px solid rgba(239,68,68,0.42); border-radius: 18px; padding: 12px 14px;
    box-shadow: 0 14px 36px rgba(0,0,0,0.48); display: none;
  }
  .sticky-action.show { display: block; }
  .sticky-top { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 6px; font-size: 0.84rem; margin-bottom: 8px; color: #f87171; font-weight: 700; }

  /* List rows for Trash & History */
  .list-row {
    display: flex; align-items: center; gap: 12px; padding: 11px 12px; flex-wrap: wrap;
    background: var(--surface); border: 1px solid var(--border); border-radius: 14px; margin-bottom: 8px;
    transition: border-color 0.14s ease, transform 0.12s ease;
  }
  .list-row:hover { border-color: var(--border-strong); }
  .list-thumb { width: 58px; height: 58px; border-radius: 10px; object-fit: cover; background: var(--input-bg); flex: 0 0 auto; }
  .list-body { flex: 1 1 160px; min-width: 0; word-break: break-word; overflow-wrap: break-word; }
  .list-title { font-size: 0.9rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .list-sub { font-size: 0.75rem; color: var(--muted); margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  html[data-font-scale="130"] .list-title,
  html[data-font-scale="150"] .list-title,
  html[data-font-scale="130"] .list-sub,
  html[data-font-scale="150"] .list-sub {
    white-space: normal; word-break: break-word; overflow-wrap: break-word;
  }
  .empty { text-align: center; padding: 48px 16px; color: var(--muted); font-size: 0.92rem; line-height: 1.6; word-break: break-word; }

  /* Bottom Navigation Bar (Mobile) -> Sidebar (Desktop) */
  .sidebar-brand { display: none; }
  .sidebar-footer { display: none; }
  .bottom-nav {
    position: fixed; left: 0; right: 0; bottom: 0; z-index: 65;
    background: var(--nav-bg); backdrop-filter: blur(18px);
    border-top: 1px solid var(--border);
    padding: 6px 4px calc(8px + var(--safe-bottom));
    display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px;
  }
  .nav-btn {
    border: none; background: transparent; color: var(--muted);
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px;
    padding: 0.35rem 0.15rem; border-radius: 12px; cursor: pointer; position: relative; min-width: 0;
    font-size: 0.7rem; font-weight: 600; line-height: 1.15; text-align: center;
    word-break: break-word; overflow-wrap: break-word; transition: all 0.15s ease;
  }
  .nav-btn:hover { color: var(--text); background: rgba(148,163,184,0.10); }
  .nav-btn .ico { font-size: 1.25rem; line-height: 1; }
  .nav-btn.active { color: #3b82f6; background: rgba(59,130,246,0.14); }
  .nav-badge {
    position: absolute; top: 2px; right: 12%; background: var(--red); color: #fff;
    font-size: 0.64rem; font-weight: 800; padding: 1px 6px; border-radius: 999px; display: none;
  }
  .nav-badge.show { display: inline-block; }
  @media (max-width: 560px) {
    html[data-font-scale="130"] .stats-grid,
    html[data-font-scale="150"] .stats-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    html[data-font-scale="130"] .guide-steps,
    html[data-font-scale="150"] .guide-steps {
      grid-template-columns: 1fr;
    }
    html[data-font-scale="150"] .nav-btn {
      font-size: 0.62rem;
    }
  }

  /* Fullscreen Lightbox & Folder Browser Modal */
  .modal {
    position: fixed; top: 0; right: 0; bottom: 0; left: 0; inset: 0; z-index: 75; background: rgba(2,6,23,0.92); backdrop-filter: blur(10px);
    display: none; flex-direction: column;
  }
  #zoomModal { z-index: 9450; }
  .modal.open { display: flex; }
  .modal-head {
    padding: 13px 18px; display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid var(--border); background: var(--surface-solid);
  }
  .modal-body { flex: 1; overflow: auto; -webkit-overflow-scrolling: touch; touch-action: pan-y pinch-zoom; display: grid; place-items: center; padding: 14px; }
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
      z-index: 9480;
    }
    #zoomModal { left: var(--sidebar-w); }
    .sidebar-brand {
      display: flex; align-items: center; gap: 11px;
      padding: 6px 8px 16px; margin-bottom: 6px;
      border-bottom: 1px solid var(--border);
    }
    .sidebar-brand .brand-icon { width: 2.6rem; height: 2.6rem; font-size: 1.3125rem; border-radius: 13px; }
    .sidebar-brand .brand-title { font-size: 1.08rem; }
    .nav-btn {
      flex-direction: row; justify-content: flex-start; gap: 12px;
      padding: 0.72rem 0.85rem; font-size: 0.9rem; width: 100%; border-radius: 13px; text-align: left;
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
      flex-direction: row; align-items: center; justify-content: space-between; flex-wrap: wrap;
      padding: 12px 28px; min-height: 64px;
    }
    .topbar-row1 { width: auto; flex: 1 1 240px; }
    .topbar-row1 .brand-icon { display: none; }
    .topbar-row2 { width: auto; flex: 0 1 auto; gap: 8px; justify-content: flex-end; }
    .topbar-row2 #btnTopInstall { flex: 0 0 auto; padding: 0.48rem 0.85rem; }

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

  /* ==================== INTERACTIVE VISUAL USER GUIDE & PRINT PDF ==================== */
  #guideModal {
    padding: 0; align-items: stretch; justify-content: flex-end;
    z-index: 55;
    bottom: 0;
  }
  .guide-shell {
    position: relative;
    display: flex; flex-direction: column; width: 100%; height: 100%;
    background: var(--bg); overflow: hidden;
  }
  @media (min-width: 900px) {
    #guideModal {
      left: var(--sidebar-w);
      bottom: 0;
      padding: 18px; align-items: center; justify-content: center;
    }
    .guide-shell {
      width: min(980px, calc(100vw - var(--sidebar-w) - 36px)); height: min(90vh, 840px);
      border-radius: 20px; border: 1px solid var(--border-strong);
      box-shadow: 0 28px 72px rgba(0,0,0,0.65);
    }
  }
  .quick-nav-trigger {
    display: inline-flex; align-items: center; gap: 6px; flex: 0 0 auto;
    padding: 0.42rem 0.78rem; border-radius: 11px;
    border: 1px solid rgba(96,165,250,0.55);
    background: linear-gradient(135deg, rgba(37,99,235,0.28), rgba(79,70,229,0.28));
    color: var(--text); font-size: 0.8rem; font-weight: 800;
    cursor: pointer; white-space: nowrap;
    box-shadow: 0 4px 14px rgba(37,99,235,0.22);
    transition: transform 0.14s ease, background 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
  }
  .quick-nav-trigger:hover {
    border-color: var(--primary);
    background: linear-gradient(135deg, rgba(37,99,235,0.42), rgba(79,70,229,0.42));
    box-shadow: 0 6px 18px rgba(37,99,235,0.34);
  }
  .quick-nav-trigger:active { transform: scale(0.96); }
  .quick-nav-trigger .qnav-caret {
    display: inline-block; transition: transform 0.22s ease; font-size: 0.78rem;
  }
  .quick-nav-trigger[aria-expanded="true"] .qnav-caret {
    transform: rotate(180deg);
  }
  .quick-nav-backdrop {
    position: fixed; inset: 0; z-index: 119;
    background: rgba(2, 6, 23, 0.52); backdrop-filter: blur(4px);
    opacity: 0; pointer-events: none;
    transition: opacity 0.22s ease;
  }
  .quick-nav-backdrop.open { opacity: 1; pointer-events: auto; }
  .quick-nav-drawer {
    position: fixed; top: calc(env(safe-area-inset-top, 0px) + 54px); left: 50%;
    transform: translate(-50%, -18px) scaleY(0.92);
    transform-origin: top center;
    width: min(640px, calc(100vw - 20px));
    z-index: 120;
    background: var(--surface-solid);
    border: 1px solid var(--border-strong);
    border-radius: 18px;
    padding: 12px;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
    opacity: 0; pointer-events: none; visibility: hidden;
    transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease, visibility 0.22s ease;
  }
  .quick-nav-drawer.open {
    opacity: 1; pointer-events: auto; visibility: visible;
    transform: translate(-50%, 0) scaleY(1);
  }
  .quick-nav-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: 2px 4px 10px; margin-bottom: 10px;
    border-bottom: 1px solid var(--border);
  }
  .quick-nav-title { font-size: 0.84rem; font-weight: 800; color: var(--text); }
  .quick-nav-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px;
  }
  @media (min-width: 560px) {
    .quick-nav-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  }
  .quick-nav-item {
    display: flex; align-items: center; gap: 8px; position: relative;
    padding: 11px 12px; border-radius: 13px;
    border: 1px solid var(--border); background: var(--surface2);
    color: var(--text); font-size: 0.83rem; font-weight: 700;
    cursor: pointer; text-align: left;
    transition: background 0.16s ease, border-color 0.16s ease, transform 0.12s ease;
  }
  .quick-nav-item:hover {
    border-color: var(--primary); background: rgba(59,130,246,0.16);
  }
  .quick-nav-item:active { transform: scale(0.97); }
  .quick-nav-item.active {
    border-color: var(--primary);
    background: linear-gradient(135deg, rgba(37,99,235,0.28), rgba(99,102,241,0.24));
    box-shadow: 0 0 0 1px rgba(96,165,250,0.35) inset;
  }
  .quick-nav-item .qnav-ico { font-size: 1.08rem; flex: 0 0 auto; }
  .quick-nav-item .qnav-lbl { flex: 1 1 auto; min-width: 0; line-height: 1.25; }
  .quick-nav-item .qnav-badge {
    display: none; padding: 1px 6px; border-radius: 999px;
    background: #ef4444; color: #fff; font-size: 0.68rem; font-weight: 800;
  }
  .quick-nav-item .qnav-badge.show { display: inline-flex; }
  .guide-head {
    padding: 9px 12px; display: flex; align-items: center; justify-content: space-between;
    gap: 8px; flex-wrap: wrap; flex-shrink: 0;
    border-bottom: 1px solid var(--border); background: var(--surface-solid);
  }
  .guide-head-title-wrap { min-width: 0; flex: 1 1 170px; }
  .guide-head-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .guide-search-row { display: flex; gap: 6px; align-items: center; flex-wrap: nowrap; }
  .guide-search-row input { flex: 1 1 auto; min-width: 0; }
  .guide-suggest-chips {
    display: flex; gap: 6px; flex-wrap: nowrap; overflow-x: auto;
    -webkit-overflow-scrolling: touch; scrollbar-width: none;
    padding-bottom: 2px;
  }
  .guide-suggest-chips::-webkit-scrollbar { display: none; }
  .guide-suggest-chip {
    flex: 0 0 auto; white-space: nowrap;
    border: 1px solid var(--border); background: var(--surface2); color: var(--text-soft);
    border-radius: 999px; padding: 0.26rem 0.65rem; font-size: 0.72rem; font-weight: 600;
    cursor: pointer; transition: all 0.15s ease;
  }
  .guide-suggest-chip:hover { border-color: #60a5fa; color: #93c5fd; background: rgba(59,130,246,0.14); }
  .guide-body {
    flex: 1; overflow-y: auto; -webkit-overflow-scrolling: touch; touch-action: pan-y pinch-zoom;
    padding: 14px 14px calc(86px + env(safe-area-inset-bottom, 0px)) 14px;
    display: flex; flex-direction: column; gap: 14px;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-fab-search {
    position: absolute; right: 86px; bottom: 14px;
    z-index: 30;
    display: inline-flex; align-items: center; gap: 6px;
    padding: 0.62rem 1.02rem; border-radius: 999px;
    border: 1px solid rgba(147,197,253,0.48);
    background: linear-gradient(135deg, #2563eb, #6366f1); color: #ffffff;
    font-size: 0.82rem; font-weight: 800; letter-spacing: 0.01em;
    box-shadow: 0 10px 28px rgba(37,99,235,0.45), 0 3px 10px rgba(0,0,0,0.35);
    cursor: pointer;
    transition: transform 0.18s ease, opacity 0.18s ease, box-shadow 0.18s ease;
  }
  .guide-fab-search:hover { transform: translateY(-2px); box-shadow: 0 14px 34px rgba(37,99,235,0.58); }
  .guide-fab-search:active { transform: scale(0.96); }
  .guide-fab-search.hidden {
    opacity: 0; pointer-events: none; transform: translateY(10px) scale(0.92);
  }
  .guide-floating-search {
    position: absolute; left: 12px; right: 12px;
    bottom: calc(12px + env(safe-area-inset-bottom, 0px));
    z-index: 35;
    background: var(--surface-solid);
    border: 1px solid rgba(96,165,250,0.52);
    border-radius: 18px;
    box-shadow: 0 20px 54px rgba(0,0,0,0.65), 0 0 0 1px rgba(59,130,246,0.22);
    padding: 11px 12px;
    display: flex; flex-direction: column; gap: 8px;
    max-height: min(64vh, 480px);
    overflow-y: auto; -webkit-overflow-scrolling: touch;
    opacity: 0; pointer-events: none;
    transform: translateY(18px) scale(0.97);
    transition: opacity 0.2s ease, transform 0.2s ease;
  }
  .guide-floating-search.open {
    opacity: 1; pointer-events: auto; transform: translateY(0) scale(1);
  }
  @media (min-width: 680px) {
    .guide-floating-search {
      left: auto; right: 18px; width: min(540px, calc(100% - 36px));
    }
  }
  .guide-float-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }
  .guide-float-title-row {
    display: flex; align-items: center; gap: 7px; flex-wrap: wrap; min-width: 0;
  }
  .guide-count-badge {
    display: inline-flex; align-items: center;
    font-size: 0.68rem; font-weight: 800; padding: 2px 8px; border-radius: 999px;
    background: rgba(59,130,246,0.2); color: #93c5fd; border: 1px solid rgba(96,165,250,0.45);
    white-space: nowrap;
  }
  .guide-count-badge.empty {
    background: rgba(245,158,11,0.16); color: #fcd34d; border-color: rgba(245,158,11,0.42);
  }
  .guide-float-results {
    display: none; flex-direction: column; gap: 6px;
  }
  .guide-float-results.show { display: flex; }
  .guide-float-result-item {
    width: 100%; text-align: left;
    display: flex; align-items: flex-start; justify-content: space-between; gap: 8px;
    padding: 8px 10px; border-radius: 12px;
    background: var(--surface2); border: 1px solid var(--border);
    color: var(--text); cursor: pointer; transition: all 0.14s ease;
  }
  .guide-float-result-item:hover, .guide-float-result-item:active {
    border-color: #60a5fa; background: rgba(59,130,246,0.14);
  }
  .guide-float-res-title {
    font-size: 0.78rem; font-weight: 700; color: var(--text); line-height: 1.3;
  }
  .guide-float-res-sub {
    font-size: 0.7rem; color: var(--muted); margin-top: 2px; line-height: 1.35;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .guide-ai-box {
    display: none; border-radius: 13px; padding: 10px 12px;
    background: linear-gradient(135deg, rgba(59,130,246,0.16), rgba(99,102,241,0.14));
    border: 1px solid rgba(96,165,250,0.45); word-break: break-word;
  }
  .guide-ai-box.show { display: block; }
  .guide-ai-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    margin-bottom: 6px;
  }
  .guide-ai-badge {
    font-size: 0.66rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
    background: rgba(34,197,94,0.18); color: #86efac; border: 1px solid rgba(34,197,94,0.42);
  }
  .guide-ai-answer { font-size: 0.8rem; line-height: 1.55; color: var(--text); white-space: pre-line; word-break: break-word; }
  .guide-ai-actions { display: flex; gap: 7px; flex-wrap: wrap; margin-top: 8px; }
  body.theme-light .guide-count-badge { color: #1d4ed8; background: rgba(59,130,246,0.12); }
  body.theme-light .guide-count-badge.empty { color: #92400e; background: rgba(245,158,11,0.16); }
  body.theme-light .guide-ai-badge { color: #166534; }
  .guide-toc {
    display: flex; gap: 7px; flex-wrap: wrap; align-items: center;
  }
  .guide-toc-btn {
    border: 1px solid var(--border); background: var(--surface2); color: var(--text-soft);
    border-radius: 10px; padding: 0.38rem 0.7rem; font-size: 0.74rem; font-weight: 700; cursor: pointer;
    word-break: break-word; text-align: left;
  }
  .guide-toc-btn:hover { border-color: #60a5fa; color: var(--text); }
  .guide-section {
    background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
    padding: 15px 16px; display: flex; flex-direction: column; gap: 11px;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-section.matched {
    border-color: rgba(59,130,246,0.65); box-shadow: 0 0 0 1px rgba(59,130,246,0.28);
  }
  .guide-sec-head,
  .guide-card-head {
    display: flex; flex-direction: row; align-items: flex-start; justify-content: space-between;
    gap: 12px; flex-wrap: wrap;
  }
  .guide-card-head-text {
    flex: 1 1 260px; min-width: 0; max-width: 100%;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-card-actions {
    display: flex; flex-wrap: wrap; gap: 0.5rem; flex: 0 0 auto; align-items: center;
  }
  .guide-sec-badge {
    display: inline-block; font-size: 0.7rem; font-weight: 800; padding: 2px 9px; border-radius: 999px;
    background: rgba(59,130,246,0.18); color: #93c5fd; border: 1px solid rgba(96,165,250,0.4);
    margin-bottom: 5px;
  }
  .guide-sec-title {
    font-size: 0.98rem; font-weight: 800; color: var(--text); line-height: 1.35;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-sec-summary {
    font-size: 0.79rem; color: var(--muted); margin-top: 3px; line-height: 1.5;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-diagram {
    border-radius: 13px; overflow: hidden; background: #0f172a; border: 1px solid var(--border);
    padding: 6px;
  }
  .guide-diagram svg { width: 100%; height: auto; display: block; }
  .guide-steps {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px;
  }
  .guide-step-card {
    background: var(--surface2); border: 1px solid var(--border); border-radius: 12px;
    padding: 11px 12px; display: flex; flex-direction: column; gap: 5px;
    width: 100%; min-width: 0; max-width: 100%;
    overflow-wrap: break-word; word-break: normal;
  }
  .guide-step-top { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .guide-step-num {
    min-width: 1.5rem; height: 1.5rem; padding: 0 0.25rem; border-radius: 999px; flex: 0 0 auto;
    background: linear-gradient(135deg, #3b82f6, #6366f1); color: #fff;
    font-size: 0.72rem; font-weight: 800; display: grid; place-items: center;
  }
  .guide-step-title {
    font-size: 0.82rem; font-weight: 700; color: var(--text); line-height: 1.35;
    min-width: 0; overflow-wrap: break-word; word-break: normal;
  }
  .guide-step-desc {
    font-size: 0.75rem; color: var(--text-soft); line-height: 1.55; white-space: pre-line;
    width: 100%; min-width: 0; overflow-wrap: break-word; word-break: normal;
  }
  .guide-tip {
    background: rgba(16,185,129,0.12); border: 1px solid rgba(16,185,129,0.38);
    border-radius: 11px; padding: 9px 12px; font-size: 0.76rem; color: #a7f3d0; line-height: 1.48;
    overflow-wrap: break-word; word-break: normal;
  }
  @media (max-width: 768px) {
    #guideBody .guide-sec-head,
    #guideBody .guide-card-head {
      display: flex;
      flex-direction: column !important;
      align-items: stretch !important;
    }
    #guideBody .guide-card-head-text,
    #guideBody .guide-sec-title,
    #guideBody .guide-sec-summary,
    #guideBody .guide-step-card,
    #guideBody .guide-step-title,
    #guideBody .guide-step-desc {
      width: 100% !important;
      min-width: 0;
      max-width: 100%;
      overflow-wrap: break-word;
      word-break: normal;
    }
    #guideBody .guide-card-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      width: 100%;
      margin-top: 0.6rem;
    }
    #guideBody .guide-steps {
      grid-template-columns: 1fr;
    }
  }
  body.theme-light .guide-tip { color: #065f46; background: rgba(16,185,129,0.10); }
  body.theme-light .guide-sec-badge { color: #1d4ed8; }
  .guide-print-footer { display: none; }
  @keyframes guidePulseRing {
    0% { box-shadow: 0 0 0 0 rgba(59,130,246,0.75); }
    70% { box-shadow: 0 0 0 12px rgba(59,130,246,0); }
    100% { box-shadow: 0 0 0 0 rgba(59,130,246,0); }
  }
  .guide-highlight-pulse { animation: guidePulseRing 1.1s ease 2; border-color: #60a5fa !important; }

  @media print {
    @page { size: A4 portrait; margin: 12mm; }
    * { -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
    body.printing-guide .topbar,
    body.printing-guide main,
    body.printing-guide .bottom-nav,
    body.printing-guide .sticky-action,
    body.printing-guide .toast,
    body.printing-guide .modal:not(#guideModal) { display: none !important; }
    body.printing-guide { background: #ffffff !important; color: #0f172a !important; }
    body.printing-guide #guideModal {
      display: block !important; position: static !important; inset: auto !important;
      padding: 0 !important; background: #ffffff !important; backdrop-filter: none !important;
    }
    body.printing-guide .guide-shell {
      width: 100% !important; height: auto !important; max-width: none !important;
      border: none !important; box-shadow: none !important; border-radius: 0 !important;
      background: #ffffff !important; overflow: visible !important;
    }
    body.printing-guide .guide-head {
      background: #ffffff !important; color: #0f172a !important;
      border-bottom: 2px solid #cbd5e1 !important; padding: 0 0 10px 0 !important;
    }
    body.printing-guide .guide-head-actions,
    body.printing-guide .guide-fab-search,
    body.printing-guide .guide-floating-search,
    body.printing-guide .guide-toc,
    body.printing-guide .guide-jump-btn,
    body.printing-guide .guide-ai-actions { display: none !important; }
    body.printing-guide .guide-body {
      overflow: visible !important; padding: 12px 0 0 0 !important; gap: 14px !important;
    }
    body.printing-guide .guide-section {
      background: #ffffff !important; color: #0f172a !important;
      border: 1px solid #cbd5e1 !important; break-inside: avoid; page-break-inside: avoid;
    }
    body.printing-guide .guide-sec-title,
    body.printing-guide .guide-step-title { color: #0f172a !important; }
    body.printing-guide .guide-sec-summary,
    body.printing-guide .guide-step-desc { color: #334155 !important; }
    body.printing-guide .guide-step-card {
      background: #f8fafc !important; border: 1px solid #cbd5e1 !important;
      break-inside: avoid; page-break-inside: avoid;
    }
    body.printing-guide .guide-diagram {
      border: 1px solid #94a3b8 !important; break-inside: avoid; page-break-inside: avoid;
    }
    body.printing-guide .guide-tip {
      background: #ecfdf5 !important; color: #065f46 !important; border-color: #6ee7b7 !important;
    }
    body.printing-guide .guide-ai-box.show {
      background: #eff6ff !important; color: #0f172a !important; border-color: #93c5fd !important;
    }
    body.printing-guide .guide-ai-answer { color: #0f172a !important; }
    body.printing-guide .guide-print-footer {
      display: block !important; text-align: center; font-size: 0.74rem; color: #64748b;
      margin-top: 12px; padding-top: 8px; border-top: 1px solid #cbd5e1;
    }
  }
  /* ===== AI Secretary Avatar, Storage Saved, Speed Review & Voice Ask (v1.8.0.78) ===== */
  .storage-saved-card {
    margin-top: 10px; padding: 10px 12px; border-radius: 13px;
    background: linear-gradient(135deg, rgba(16,185,129,0.16), rgba(59,130,246,0.12));
    border: 1px solid rgba(52,211,153,0.42);
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }
  .storage-saved-val { font-size: 1.05rem; font-weight: 800; color: #34d399; letter-spacing: -0.01em; }
  .storage-saved-sub { font-size: 0.72rem; color: var(--muted); margin-top: 2px; }
  .speed-review-hud {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    background: rgba(15,23,42,0.58); border: 1px solid var(--border); border-radius: 12px;
    padding: 7px 10px; margin-bottom: 10px; font-size: 0.72rem; color: var(--muted);
  }
  .speed-keys { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .kbd-chip {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 7px;
    background: var(--surface2); border: 1px solid var(--border); color: var(--text); font-weight: 600;
  }
  .pcard.kbd-focus {
    outline: 3px solid #38bdf8; outline-offset: 2px;
    box-shadow: 0 0 0 5px rgba(56,189,248,0.22);
    transform: translateY(-2px);
  }
  .mic-listening {
    background: linear-gradient(135deg, #ef4444, #f97316) !important;
    color: #fff !important; border-color: #fb7185 !important;
    animation: secMicPulse 1.1s infinite ease-in-out;
  }
  @keyframes secMicPulse {
    0%, 100% { box-shadow: 0 0 0 0 rgba(239,68,68,0.55); }
    50% { box-shadow: 0 0 0 8px rgba(239,68,68,0); }
  }
  .guide-wishlist-box {
    margin-top: 12px; border-radius: 13px; padding: 10px 12px;
    background: rgba(15,23,42,0.48); border: 1px solid rgba(148,163,184,0.28);
  }
  .guide-wishlist-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 8px; margin-top: 6px; border-radius: 9px;
    background: var(--surface2); border: 1px solid var(--border); font-size: 0.76rem;
  }

  /* AI Secretary Floating Draggable Dock (minimalist SVG + CSS) */
  .ai-sec-widget {
    position: fixed; top: 10px; right: 14px; bottom: auto; z-index: 9400;
    display: flex; flex-direction: column-reverse; align-items: flex-end; gap: 8px;
    pointer-events: none; transition: opacity 0.25s ease, transform 0.3s ease;
  }
  .ai-sec-widget.sec-dragging { transition: none !important; }
  .ai-sec-widget.sec-align-left { align-items: flex-start; }
  .ai-sec-widget.sec-dock-bottom { flex-direction: column; }
  .ai-sec-widget.sec-align-left .sec-bubble { border-radius: 4px 16px 16px 16px; }
  .ai-sec-widget.sec-dock-bottom .sec-bubble { border-radius: 16px 16px 4px 16px; }
  .ai-sec-widget.sec-align-left.sec-dock-bottom .sec-bubble { border-radius: 16px 16px 16px 4px; }
  @media (min-width: 900px) {
    .ai-sec-widget { top: 12px; right: 18px; bottom: auto; }
  }
  .ai-sec-widget.sec-hidden { opacity: 0; pointer-events: none !important; transform: translateY(-28px) scale(0.85); }
  .sec-bubble {
    pointer-events: auto; max-width: min(340px, calc(100vw - 28px));
    background: rgba(15, 23, 42, 0.96);
    backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
    color: #f8fafc;
    border: 1.5px solid rgba(96,165,250,0.62);
    border-radius: 16px 4px 16px 16px;
    padding: 11px 14px; box-shadow: 0 16px 40px rgba(2,6,23,0.72);
    font-size: 0.82rem; line-height: 1.5;
    opacity: 0; transform: translateY(-8px) scale(0.95);
    transition: opacity 0.25s ease, transform 0.28s cubic-bezier(.22,1,.36,1);
    display: none;
  }
  body.theme-light .sec-bubble {
    background: rgba(255, 255, 255, 0.97);
    color: #0f172a;
    border-color: rgba(37,99,235,0.45);
    box-shadow: 0 14px 36px rgba(15,23,42,0.22);
  }
  .sec-bubble.show { display: block; opacity: 1; transform: translateY(0) scale(1); }
  .sec-bubble-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-bottom: 4px; font-size: 0.7rem; font-weight: 800; color: #60a5fa;
  }
  .sec-bubble-actions {
    display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px;
  }
  .sec-avatar-dock {
    pointer-events: auto; position: relative; display: flex; align-items: flex-end; gap: 6px;
    cursor: grab; user-select: none; touch-action: none;
    transition: transform 0.35s cubic-bezier(.22,1,.36,1), opacity 0.25s ease;
  }
  .ai-sec-widget.sec-dragging .sec-avatar-dock { cursor: grabbing; }
  .ai-sec-widget.sec-idle .sec-avatar-dock {
    transform: translateY(0) scale(0.9); opacity: 0.92;
  }
  .ai-sec-widget.sec-idle .sec-avatar-dock:hover {
    transform: translateY(0) scale(1); opacity: 1;
  }
  .ai-sec-widget.sec-welcome .sec-avatar-dock,
  .ai-sec-widget.sec-speaking .sec-avatar-dock,
  .ai-sec-widget.sec-celebrate .sec-avatar-dock {
    transform: translateY(0) scale(1); opacity: 1;
  }
  .sec-svg-wrap {
    width: 74px; height: 74px; border-radius: 50%;
    background: radial-gradient(circle at 35% 25%, #eff6ff, #dbeafe 65%, #bfdbfe);
    border: 2.5px solid #60a5fa;
    box-shadow: 0 8px 24px rgba(37,99,235,0.32);
    display: flex; align-items: center; justify-content: center; overflow: visible;
    position: relative;
  }
  .sec-mic-fab {
    width: 34px; height: 34px; border-radius: 50%; border: 1.5px solid rgba(96,165,250,0.55);
    background: var(--surface); color: var(--text); font-size: 0.9rem;
    display: flex; align-items: center; justify-content: center; cursor: pointer;
    box-shadow: 0 4px 12px rgba(2,6,23,0.3); transition: transform 0.18s ease;
  }
  .sec-mic-fab:hover { transform: scale(1.1); }
  .sec-mute-fab {
    width: 34px; height: 34px; border-radius: 50%; border: 1.5px solid rgba(148,163,184,0.45);
    background: var(--surface); color: var(--text); font-size: 0.88rem;
    display: flex; align-items: center; justify-content: center; cursor: pointer;
    box-shadow: 0 4px 12px rgba(2,6,23,0.3); transition: transform 0.18s ease, border-color 0.18s ease;
  }
  .sec-mute-fab:hover { transform: scale(1.1); }
  .sec-mute-fab.is-muted {
    border-color: rgba(248,113,113,0.75); color: #fca5a5; background: rgba(127,29,29,0.45);
  }
  .sec-inline-rename {
    display: none; margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border);
  }
  .sec-inline-rename.open { display: block; }
  .sec-inline-rename-row { display: flex; gap: 6px; align-items: center; margin-top: 4px; }
  .sec-inline-rename-row input {
    flex: 1; min-width: 0; padding: 6px 8px; font-size: 0.76rem; border-radius: 8px;
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
  }
  .sec-name-chip {
    cursor: pointer; display: inline-flex; align-items: center; gap: 4px;
    padding: 2px 7px; border-radius: 999px; transition: background 0.16s ease, border-color 0.16s ease;
    border: 1px solid rgba(96,165,250,0.28); background: rgba(59,130,246,0.12);
  }
  .sec-name-chip:hover {
    background: rgba(59,130,246,0.26); border-color: rgba(147,197,253,0.7);
  }
  .sec-rename-pill {
    display: inline-flex; align-items: center; gap: 3px;
    background: rgba(59,130,246,0.2); color: #bfdbfe;
    border: 1px solid rgba(96,165,250,0.55); border-radius: 999px;
    cursor: pointer; font-size: 0.68rem; font-weight: 700; padding: 2px 7px;
    white-space: nowrap; transition: background 0.16s ease, transform 0.12s ease;
  }
  .sec-rename-pill:hover {
    background: rgba(59,130,246,0.36); color: #ffffff; transform: translateY(-1px);
  }
  .sec-settings-box {
    margin-top: 2px; margin-bottom: 12px; padding: 11px 12px; border-radius: 12px;
    background: linear-gradient(135deg, rgba(37,99,235,0.14), rgba(59,130,246,0.08));
    border: 1.5px solid rgba(96,165,250,0.48);
  }
  .tts-voice-banner {
    pointer-events: auto; display: none; max-width: min(320px, calc(100vw - 32px));
    background: linear-gradient(135deg, rgba(30,41,59,0.96), rgba(15,23,42,0.96));
    color: #f8fafc; border: 1.5px solid rgba(251,191,36,0.65);
    border-radius: 14px; padding: 9px 12px; box-shadow: 0 10px 28px rgba(2,6,23,0.45);
    font-size: 0.75rem; line-height: 1.42;
  }
  .tts-voice-banner.show { display: block; }
  .tts-voice-banner-actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 7px; }
  .sec-eyes { transform-origin: 50% 48%; animation: secBlink 4.6s infinite; }
  @keyframes secBlink {
    0%, 92%, 100% { transform: scaleY(1); }
    95%, 97% { transform: scaleY(0.12); }
  }
  .sec-hand { transform-origin: 78px 66px; opacity: 0; transition: opacity 0.2s ease; }
  .ai-sec-widget.sec-welcome .sec-hand,
  .ai-sec-widget.sec-celebrate .sec-hand {
    opacity: 1; animation: secWave 0.65s infinite ease-in-out;
  }
  @keyframes secWave {
    0%, 100% { transform: rotate(0deg); }
    50% { transform: rotate(-22deg); }
  }
  .sec-head-group { transform-origin: 50px 55px; }
  .ai-sec-widget.sec-speaking .sec-head-group { animation: secNod 0.9s infinite ease-in-out; }
  @keyframes secNod {
    0%, 100% { transform: rotate(0deg) translateY(0); }
    50% { transform: rotate(2.5deg) translateY(1.5px); }
  }
  .sec-mouth-open { opacity: 0; transform-origin: 50px 60px; }
  .ai-sec-widget.sec-speaking .sec-mouth-idle { opacity: 0; }
  .ai-sec-widget.sec-speaking .sec-mouth-open { opacity: 1; animation: secTalk 0.26s infinite alternate; }
  @keyframes secTalk {
    0% { transform: scaleY(0.45); }
    100% { transform: scaleY(1.18); }
  }
  .sec-sparkles { opacity: 0; }
  .ai-sec-widget.sec-celebrate .sec-sparkles { opacity: 1; animation: secSparkle 0.9s infinite ease-in-out; }
  .ai-sec-widget.sec-celebrate .sec-svg-wrap { animation: secBounce 0.7s infinite ease-in-out; border-color: #34d399; }
  @keyframes secBounce {
    0%, 100% { transform: translateY(0); }
    50% { transform: translateY(-6px); }
  }
  @keyframes secSparkle {
    0%, 100% { transform: scale(0.85); opacity: 0.7; }
    50% { transform: scale(1.18); opacity: 1; }
  }
  /* Update Modals (#installModal & #updateAlertModal) — Always centered viewport-wide, never clipped by sidebar */
  #installModal,
  #updateAlertModal {
    position: fixed !important;
    inset: 0 !important;
    top: 0 !important;
    right: 0 !important;
    bottom: 0 !important;
    left: 0 !important;
    margin: 0 !important;
    display: none;
    align-items: center !important;
    justify-content: center !important;
    z-index: 9999 !important;
    padding: 16px !important;
    background: rgba(2, 6, 23, 0.78);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
  }
  #installModal.open,
  #updateAlertModal.open {
    display: flex !important;
  }
  .update-modal-box {
    position: relative !important;
    margin: auto !important;
    width: min(560px, 92vw) !important;
    max-height: 85vh !important;
    overflow-y: auto !important;
    transform: none !important;
    background: var(--surface-solid);
    border: 1px solid var(--border-strong);
    border-radius: 22px;
    box-shadow: 0 24px 64px rgba(2, 6, 23, 0.62);
    display: flex;
    flex-direction: column;
  }

  /* Vibrant Splash / Loading Overlay */
  .app-splash {
    position: fixed; inset: 0; z-index: 10050;
    background: var(--bg); background-image: var(--bg-grad);
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px;
    transition: opacity 0.32s ease, visibility 0.32s ease;
  }
  .app-splash.hide { opacity: 0; visibility: hidden; pointer-events: none; }
  .app-splash-logo {
    width: 76px; height: 76px; border-radius: 24px;
    box-shadow: 0 16px 40px rgba(37,99,235,0.35), 0 0 0 1px rgba(255,255,255,0.14);
    animation: poaiSplashPulse 1.3s ease-in-out infinite;
  }
  @keyframes poaiSplashPulse {
    0%, 100% { transform: scale(1); }
    50% { transform: scale(1.06); }
  }

  /* Prominent Google-Photos Top Search Bar (Locked Layout, Non-Intrusive) */
  .top-search-shell {
    width: 100%;
    contain: layout style;
  }
  .top-search-bar {
    display: flex; align-items: center; gap: 8px;
    width: 100%; min-height: 52px;
    padding: 6px 8px 6px 14px;
    border-radius: 999px;
    background: var(--input-bg);
    border: 1.5px solid var(--border-strong);
    box-shadow: 0 6px 22px rgba(2, 6, 23, 0.14);
    backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    transition: border-color 0.18s ease, box-shadow 0.18s ease;
  }
  body.theme-light .top-search-bar {
    box-shadow: 0 6px 20px rgba(37, 99, 235, 0.09);
  }
  .top-search-bar:focus-within {
    border-color: #38BDF8;
    box-shadow: 0 8px 28px rgba(37, 99, 235, 0.24), 0 0 0 3px rgba(56, 189, 248, 0.18);
  }
  .top-search-bar input[type="search"] {
    flex: 1 1 auto; min-width: 0;
    border: none !important; background: transparent !important; box-shadow: none !important;
    padding: 8px 6px !important; font-size: 0.98rem !important; font-weight: 600;
    color: var(--text); outline: none;
  }
  .top-search-clear {
    width: 30px; height: 30px; border-radius: 50%; border: none;
    background: rgba(148,163,184,0.16); color: var(--muted);
    display: inline-flex; align-items: center; justify-content: center;
    cursor: pointer; flex: 0 0 30px;
    visibility: hidden;
  }
  .top-search-clear.visible { visibility: visible; }
  .top-search-icon-btn {
    width: 40px; height: 40px; border-radius: 50%; border: 1px solid var(--border);
    background: var(--surface2); color: var(--text);
    display: inline-flex; align-items: center; justify-content: center;
    cursor: pointer; flex: 0 0 40px; font-size: 1rem;
    transition: transform 0.14s ease, background 0.16s ease, border-color 0.16s ease;
  }
  .top-search-icon-btn:hover { transform: scale(1.06); border-color: #38BDF8; }
  .top-search-submit-btn {
    height: 40px; padding: 0 15px; border-radius: 999px; border: none;
    background: linear-gradient(135deg, #2563EB, #38BDF8);
    color: #fff; font-weight: 800; font-size: 0.82rem;
    display: inline-flex; align-items: center; gap: 6px; cursor: pointer; flex: 0 0 auto;
    box-shadow: 0 4px 14px rgba(37,99,235,0.32);
    transition: transform 0.14s ease, filter 0.15s ease;
  }
  .top-search-submit-btn:hover { filter: brightness(1.08); transform: translateY(-1px); }
  .top-sec-chat-pill {
    height: 40px; padding: 3px 12px 3px 5px; border-radius: 999px;
    border: 1.5px solid rgba(16,185,129,0.48);
    background: linear-gradient(135deg, rgba(16,185,129,0.18), rgba(6,182,212,0.16));
    color: var(--text); font-weight: 800; font-size: 0.78rem;
    display: inline-flex; align-items: center; gap: 7px; cursor: pointer; flex: 0 0 auto;
    transition: transform 0.14s ease, box-shadow 0.16s ease;
  }
  .top-sec-chat-pill:hover { transform: translateY(-1px); box-shadow: 0 6px 16px rgba(16,185,129,0.24); }
  .top-sec-mini-avatar {
    width: 30px; height: 30px; border-radius: 50%; overflow: hidden;
    background: linear-gradient(135deg, #10B981, #06B6D4);
    display: inline-flex; align-items: center; justify-content: center; flex: 0 0 30px;
    border: 1.5px solid #fff;
  }
  .top-sec-mini-avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
  @media (max-width: 560px) {
    .top-sec-chat-pill .top-sec-pill-lbl { display: none; }
    .top-sec-chat-pill { padding: 3px; width: 40px; justify-content: center; }
    .top-search-submit-btn span.sub-lbl { display: none; }
    .top-search-submit-btn { padding: 0 12px; }
  }

  /* Top Bar Google-Photos Quick Actions (+, Bell, Profile) */
  .top-gp-actions {
    display: inline-flex; align-items: center; gap: 7px; flex: 0 0 auto;
  }
  .top-gp-circle {
    width: 36px; height: 36px; border-radius: 50%;
    border: 1px solid var(--border); background: var(--surface2); color: var(--text);
    display: inline-flex; align-items: center; justify-content: center;
    cursor: pointer; position: relative; font-weight: 800; font-size: 0.95rem;
    transition: transform 0.14s ease, box-shadow 0.16s ease, border-color 0.16s ease;
  }
  .top-gp-circle:hover { transform: translateY(-1px); border-color: #38BDF8; }
  .top-gp-circle.gp-add {
    background: var(--cat-scan-grad); color: #fff; border: none;
    box-shadow: 0 4px 14px rgba(245,158,11,0.34); font-size: 1.15rem;
  }
  .top-gp-circle.gp-profile {
    padding: 0; overflow: hidden;
    border: 2px solid #EC4899;
    background: var(--cat-collections-grad); color: #fff;
  }
  .top-gp-circle.gp-profile img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .top-bell-dot {
    position: absolute; top: 5px; right: 6px; width: 8px; height: 8px; border-radius: 50%;
    background: #F43F5E; box-shadow: 0 0 0 2px var(--surface-solid);
  }
  .top-notif-popover {
    display: none; position: fixed; top: calc(env(safe-area-inset-top, 0px) + 64px); right: 16px;
    width: min(360px, calc(100vw - 24px)); z-index: 9500;
    background: var(--surface-solid); border: 1px solid var(--border-strong);
    border-radius: 20px; padding: 14px; box-shadow: 0 20px 50px rgba(2,6,23,0.48);
  }
  .top-notif-popover.open { display: block; }

  /* Top Search Explicit Submit Results Card (Never pops up while typing!) */
  .top-search-results-drawer {
    display: none;
    margin-bottom: 16px;
    background: var(--surface);
    backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
    border: 1.5px solid rgba(56,189,248,0.45);
    border-radius: 22px;
    padding: 16px;
    box-shadow: var(--shadow-card);
  }
  .top-search-results-drawer.open { display: block; }

  /* Memories / Highlight Carousel (Google Photos Vibrant Cards) */
  .memories-section { margin-bottom: 16px; }
  .memories-hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin-bottom: 10px;
  }
  .memories-title {
    font-size: 0.96rem; font-weight: 800; letter-spacing: -0.01em;
    display: inline-flex; align-items: center; gap: 7px;
  }
  .memories-carousel {
    display: flex; gap: 12px; overflow-x: auto; padding: 2px 2px 10px;
    scroll-snap-type: x mandatory; scrollbar-width: thin;
  }
  .memory-card {
    flex: 0 0 168px; height: 196px; border-radius: 22px; overflow: hidden;
    position: relative; cursor: pointer; scroll-snap-align: start;
    border: 1px solid rgba(255,255,255,0.22);
    box-shadow: 0 12px 28px rgba(2,6,23,0.22);
    display: flex; flex-direction: column; justify-content: flex-end;
    padding: 14px; color: #fff;
    transition: transform 0.2s cubic-bezier(.22,1,.36,1), box-shadow 0.2s ease;
  }
  .memory-card:hover { transform: translateY(-4px) scale(1.015); box-shadow: 0 18px 36px rgba(2,6,23,0.32); }
  .memory-card-bg {
    position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover;
    z-index: 0; transition: transform 0.35s ease;
  }
  .memory-card:hover .memory-card-bg { transform: scale(1.07); }
  .memory-card-overlay {
    position: absolute; inset: 0; z-index: 1; opacity: 0.88;
  }
  .memory-card.has-cover .memory-card-overlay {
    background: linear-gradient(180deg, rgba(15,23,42,0.12) 0%, rgba(15,23,42,0.82) 100%) !important;
    opacity: 1;
  }
  .memory-card-content { position: relative; z-index: 2; }
  .memory-badge {
    display: inline-flex; align-items: center; gap: 4px;
    font-size: 0.68rem; font-weight: 800; padding: 3px 9px; border-radius: 999px;
    background: rgba(255,255,255,0.22); backdrop-filter: blur(8px);
    margin-bottom: 6px;
  }
  .memory-name { font-size: 0.94rem; font-weight: 800; line-height: 1.25; text-shadow: 0 2px 8px rgba(0,0,0,0.35); }
  .memory-sub { font-size: 0.72rem; opacity: 0.92; margin-top: 3px; line-height: 1.3; }

  /* Collections Grid (Google Photos Vibrant Collections View) */
  .collections-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;
    margin-bottom: 16px;
  }
  @media (min-width: 760px) {
    .collections-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
  }
  .collection-tile {
    position: relative; overflow: hidden;
    border-radius: 22px; padding: 16px;
    background: var(--surface); border: 1px solid var(--border);
    box-shadow: var(--shadow-card); cursor: pointer;
    display: flex; flex-direction: column; justify-content: space-between; min-height: 132px;
    transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
  }
  .collection-tile:hover { transform: translateY(-3px); border-color: var(--border-strong); }
  .collection-tile-accent {
    width: 44px; height: 44px; border-radius: 14px;
    display: inline-flex; align-items: center; justify-content: center;
    color: #fff; font-size: 1.25rem; margin-bottom: 10px;
    box-shadow: 0 6px 16px rgba(0,0,0,0.18);
  }
  .collection-tile-title { font-size: 0.95rem; font-weight: 800; color: var(--text); }
  .collection-tile-sub { font-size: 0.75rem; color: var(--muted); margin-top: 3px; }

  /* Category Color Accents on Stat Boxes & Gallery Chips */
  .stat-box[data-cat-tone="best"] { border-color: rgba(56,189,248,0.40); background: linear-gradient(135deg, rgba(37,99,235,0.14), rgba(56,189,248,0.08)); }
  .stat-box[data-cat-tone="sets"] { border-color: rgba(236,72,153,0.38); background: linear-gradient(135deg, rgba(124,58,237,0.14), rgba(236,72,153,0.08)); }
  .stat-box[data-cat-tone="dup"]  { border-color: rgba(245,158,11,0.40); background: linear-gradient(135deg, rgba(245,158,11,0.14), rgba(239,68,68,0.08)); }
  .stat-box[data-cat-tone="blur"] { border-color: rgba(251,113,133,0.38); background: linear-gradient(135deg, rgba(244,63,94,0.14), rgba(100,116,139,0.10)); }

  /* Bottom Navigation removed permanently in Mobile/Tablet (< 960px); Quick Nav Drawer handles mobile navigation */
  @media (max-width: 959px) {
    .bottom-nav,
    body:has(.modal.open) .bottom-nav,
    body:has(#galActionBar.show) .bottom-nav,
    body.printing-guide .bottom-nav { display: none !important; }
    body:has(#galActionBar.show) .sticky-action { bottom: calc(12px + var(--safe-bottom)); }
  }
  .floating-assistant-orb {
    position: fixed;
    right: 12px;
    bottom: calc(10px + var(--safe-bottom));
    width: 56px; height: 56px;
    border-radius: 50%;
    border: 2px solid rgba(255,255,255,0.65);
    background: linear-gradient(135deg, #10B981, #06B6D4);
    color: #fff;
    z-index: 66;
    display: none !important; align-items: center; justify-content: center;
    cursor: pointer;
    box-shadow: 0 12px 28px rgba(6, 182, 212, 0.42);
    transition: transform 0.18s cubic-bezier(.22,1,.36,1), box-shadow 0.18s ease;
  }
  .floating-assistant-orb:hover {
    transform: translateY(-3px) scale(1.05);
    box-shadow: 0 16px 34px rgba(16, 185, 129, 0.52);
  }
  @media (min-width: 960px) {
    .floating-assistant-orb { display: none; }
  }

  /* Real-Time Audio-Driven Lip-Sync & Custom Photo Avatar Styles */
  .sec-svg-wrap {
    overflow: hidden;
    transition: box-shadow 0.12s ease, transform 0.12s ease, border-color 0.18s ease;
  }
  .ai-sec-widget.sec-speaking .sec-svg-wrap {
    border-color: #10B981;
    box-shadow: 0 0 0 calc(2px + var(--sec-mouth-amp, 0.35) * 7px) rgba(16, 185, 129, 0.28), 0 10px 26px rgba(37, 99, 235, 0.36);
  }
  .sec-custom-avatar-img {
    width: 100%; height: 100%; object-fit: cover; border-radius: 50%; display: none;
    transform: scale(calc(1 + var(--sec-mouth-amp, 0) * 0.055));
    transition: transform 0.06s linear;
  }
  .sec-svg-wrap.has-custom-avatar .sec-custom-avatar-img { display: block; }
  .sec-svg-wrap.has-custom-avatar > svg { display: none; }
  .sec-voice-eq {
    position: absolute; bottom: 3px; left: 50%; transform: translateX(-50%);
    display: none; align-items: flex-end; gap: 2px; height: 14px;
    padding: 2px 6px; border-radius: 999px;
    background: rgba(15, 23, 42, 0.78); border: 1px solid rgba(56, 189, 248, 0.55);
  }
  .ai-sec-widget.sec-speaking .sec-svg-wrap.has-custom-avatar .sec-voice-eq {
    display: inline-flex;
  }
  .sec-voice-eq span {
    width: 2.5px; border-radius: 2px; background: #34D399;
    height: calc(3px + var(--sec-mouth-amp, 0.25) * 9px);
    transition: height 0.05s linear;
  }
  .sec-voice-eq span:nth-child(2) { height: calc(4px + var(--sec-mouth-amp, 0.35) * 11px); background: #38BDF8; }
  .sec-voice-eq span:nth-child(3) { height: calc(3px + var(--sec-mouth-amp, 0.30) * 10px); background: #A78BFA; }
  .sec-voice-eq span:nth-child(4) { height: calc(2px + var(--sec-mouth-amp, 0.20) * 8px); background: #F472B6; }

  .sec-mouth-half, .sec-mouth-round { opacity: 0; transform-origin: 50px 59px; }
  .ai-sec-widget.sec-speaking[data-viseme="closed"] .sec-mouth-idle { opacity: 1; }
  .ai-sec-widget.sec-speaking[data-viseme="closed"] .sec-mouth-open,
  .ai-sec-widget.sec-speaking[data-viseme="closed"] .sec-mouth-half,
  .ai-sec-widget.sec-speaking[data-viseme="closed"] .sec-mouth-round { opacity: 0; animation: none; }
  .ai-sec-widget.sec-speaking[data-viseme="half"] .sec-mouth-idle,
  .ai-sec-widget.sec-speaking[data-viseme="half"] .sec-mouth-open,
  .ai-sec-widget.sec-speaking[data-viseme="half"] .sec-mouth-round { opacity: 0; animation: none; }
  .ai-sec-widget.sec-speaking[data-viseme="half"] .sec-mouth-half { opacity: 1; }
  .ai-sec-widget.sec-speaking[data-viseme="round"] .sec-mouth-idle,
  .ai-sec-widget.sec-speaking[data-viseme="round"] .sec-mouth-open,
  .ai-sec-widget.sec-speaking[data-viseme="round"] .sec-mouth-half { opacity: 0; animation: none; }
  .ai-sec-widget.sec-speaking[data-viseme="round"] .sec-mouth-round { opacity: 1; }
  .ai-sec-widget.sec-speaking[data-viseme="open"] .sec-mouth-idle,
  .ai-sec-widget.sec-speaking[data-viseme="open"] .sec-mouth-half,
  .ai-sec-widget.sec-speaking[data-viseme="open"] .sec-mouth-round { opacity: 0; }
  .ai-sec-widget.sec-speaking[data-viseme="open"] .sec-mouth-open {
    opacity: 1;
    animation: none;
    transform: scaleY(var(--sec-mouth-scale, 1.15));
  }
  @media (max-width: 959px) {
    .ai-sec-widget { top: 8px; right: 10px; bottom: auto; }
  }
  body.printing-guide .ai-sec-widget,
  body.printing-guide .floating-assistant-orb,
  body.printing-guide .app-splash { display: none !important; }
  /* Phase 3: Month/Year Batch Culling, Swipe Culling Mode & Synced Split-Zoom */
  .month-progress-wrap {
    display: none; align-items: center; gap: 10px; margin: 6px 0 8px 0;
    padding: 7px 11px; border-radius: 12px;
    background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(56, 189, 248, 0.28);
    font-size: 0.76rem; color: var(--text);
  }
  .month-progress-track {
    flex: 1; height: 7px; border-radius: 999px;
    background: rgba(148, 163, 184, 0.2); overflow: hidden;
  }
  .month-progress-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #34d399); transition: width 0.25s ease;
  }
  .swipe-stage {
    position: relative; flex: 1; display: flex; align-items: center; justify-content: center;
    overflow: hidden; padding: 14px; touch-action: none; user-select: none;
  }
  .swipe-card {
    position: relative; max-width: 92vw; max-height: 74vh;
    border-radius: 18px; overflow: hidden;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.65);
    transition: transform 0.16s ease, opacity 0.16s ease;
    cursor: grab; background: #0b1220;
  }
  .swipe-card img { display: block; max-width: 90vw; max-height: 72vh; object-fit: contain; pointer-events: none; }
  .swipe-stamp {
    position: absolute; top: 18px; padding: 6px 14px; border-radius: 10px;
    font-weight: 800; font-size: 1rem; letter-spacing: 0.05em; opacity: 0;
    pointer-events: none; border: 3px solid currentColor;
  }
  .swipe-stamp.keep { left: 18px; color: #34d399; background: rgba(6, 78, 59, 0.65); transform: rotate(-10deg); }
  .swipe-stamp.trash { right: 18px; color: #fb7185; background: rgba(136, 19, 55, 0.65); transform: rotate(10deg); }
  .split-zoom-wrap {
    display: none; grid-template-columns: 1fr 1fr; gap: 10px;
    width: 100%; height: 100%; max-height: 76vh; align-items: stretch;
  }
  .split-pane {
    position: relative; overflow: hidden; border-radius: 12px;
    background: rgba(2, 6, 23, 0.85); border: 1px solid rgba(148, 163, 184, 0.25);
    display: flex; flex-direction: column; touch-action: none; cursor: grab;
  }
  .split-pane-head {
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    padding: 6px 10px; background: rgba(15, 23, 42, 0.9); font-size: 0.72rem; z-index: 2;
  }
  .split-pane-head select {
    max-width: 65%; font-size: 0.72rem; padding: 3px 6px; border-radius: 6px;
    background: #1e293b; color: #f8fafc; border: 1px solid rgba(148, 163, 184, 0.35);
  }
  .split-pane-viewport {
    position: relative; flex: 1; overflow: hidden; display: flex; align-items: center; justify-content: center;
  }
  .split-pane-viewport img {
    max-width: 100%; max-height: 100%; object-fit: contain;
    transform-origin: center center; will-change: transform; pointer-events: none;
    border-radius: 0; box-shadow: none;
  }
  @media (max-width: 680px) {
    .split-zoom-wrap { grid-template-columns: 1fr; grid-template-rows: 1fr 1fr; }
  }
</style>
</head>
<body>

<!-- Vibrant Multi-Color Splash / Loading Overlay -->
<div class="app-splash" id="appSplashScreen" aria-hidden="true">
  <svg class="app-splash-logo" viewBox="0 0 128 128" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <linearGradient id="spBg" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#0F172A"/><stop offset="100%" stop-color="#1E1B4B"/></linearGradient>
      <linearGradient id="spP1" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#2563EB"/><stop offset="100%" stop-color="#38BDF8"/></linearGradient>
      <linearGradient id="spP2" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#7C3AED"/><stop offset="100%" stop-color="#EC4899"/></linearGradient>
      <linearGradient id="spP3" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F59E0B"/><stop offset="100%" stop-color="#EF4444"/></linearGradient>
      <linearGradient id="spP4" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#10B981"/><stop offset="100%" stop-color="#06B6D4"/></linearGradient>
    </defs>
    <rect width="128" height="128" rx="30" fill="url(#spBg)"/>
    <path d="M64 16 C82 16 96 30 96 48 C96 58 88 64 76 64 L64 64 L64 28 C64 21 60 16 64 16 Z" fill="url(#spP1)"/>
    <path d="M112 64 C112 82 98 96 80 96 C70 96 64 88 64 76 L64 64 L100 64 C107 64 112 60 112 64 Z" fill="url(#spP2)"/>
    <path d="M64 112 C46 112 32 98 32 80 C32 70 40 64 52 64 L64 64 L64 100 C64 107 68 112 64 112 Z" fill="url(#spP3)"/>
    <path d="M16 64 C16 46 30 32 48 32 C58 32 64 40 64 52 L64 64 L28 64 C21 64 16 68 16 64 Z" fill="url(#spP4)"/>
    <circle cx="64" cy="64" r="18" fill="#0F172A" opacity="0.78"/>
    <path d="M64 43 L68.8 59.2 L85 64 L68.8 68.8 L64 85 L59.2 68.8 L43 64 L59.2 59.2 Z" fill="#FFFFFF"/>
  </svg>
  <div style="font-weight:800;font-size:1.12rem;letter-spacing:-0.02em;background:linear-gradient(135deg,#38BDF8,#EC4899,#F59E0B);-webkit-background-clip:text;-webkit-text-fill-color:transparent;">PhotoOrganizerAI</div>
</div>

<header class="topbar">
  <!-- TOP SEARCH BAR AT THE VERY TOP OF THE MAIN SCREEN (Large, Clear, Non-Intrusive) -->
  <div class="top-search-shell" id="topGlobalSearchBar">
    <div class="top-search-bar">
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true" style="flex:0 0 22px;">
        <defs>
          <linearGradient id="topSrchGrad" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#10B981"/><stop offset="50%" stop-color="#06B6D4"/><stop offset="100%" stop-color="#2563EB"/>
          </linearGradient>
        </defs>
        <circle cx="10.5" cy="10.5" r="6.8" stroke="url(#topSrchGrad)" stroke-width="2.4"/>
        <path d="M15.8 15.8L21 21" stroke="url(#topSrchGrad)" stroke-width="2.5" stroke-linecap="round"/>
        <path d="M18.5 3.5L19.3 5.7L21.5 6.5L19.3 7.3L18.5 9.5L17.7 7.3L15.5 6.5L17.7 5.7Z" fill="#F59E0B"/>
      </svg>
      <input
        type="search"
        id="topSearchInput"
        autocomplete="off"
        spellcheck="false"
        placeholder="ค้นหารูปภาพ, สถานที่, บุคคล, โบเก้, วันที่ หรือถามเลขา AI (กด Enter เพื่อค้นหา)..."
        data-i18n-placeholder="top_search_ph"
        data-i18n-title="tip_search_input"
        oninput="onTopSearchInput()"
        onkeydown="onTopSearchKeydown(event)"
        onfocus="AiSecretary.noteUserTyping()"
      >
      <button type="button" class="top-search-clear" id="btnTopSearchClear" onclick="clearTopSearch()" title="ล้างคำค้นหา" data-i18n-title="tip_search_clear" aria-label="Clear search">✕</button>
      <button type="button" class="top-search-icon-btn" id="btnTopSearchMic" onclick="startVoiceAsk('top')" title="ค้นหาด้วยเสียง (รอพูดจบประโยคแล้วค้นหาอัตโนมัติ)" data-i18n-title="tip_search_mic" aria-label="Voice Search">🎙️</button>
      <button type="button" class="top-search-submit-btn" id="btnTopSearchSubmit" onclick="submitTopSearch()" title="ค้นหา" data-i18n-title="tip_search_submit">
        <span>🔍</span><span class="sub-lbl" data-i18n="top_search_btn">ค้นหา</span>
      </button>
      <button type="button" class="top-sec-chat-pill" id="btnTopOpenSecChat" onclick="openSecretaryChatFromTop()" title="เปิดเลขา AI / ตั้งค่าเลขา" data-i18n-title="tip_sec_chat">
        <span class="top-sec-mini-avatar" id="topSecMiniAvatar">👩‍💼</span>
        <span class="top-sec-pill-lbl" id="topSecPillName" data-i18n="top_sec_chat">เลขา AI</span>
      </button>
    </div>
  </div>

  <div class="topbar-row1">
    <div style="display:flex;align-items:center;gap:8px;min-width:0;flex:1 1 auto;">
      <button type="button" class="quick-nav-trigger" id="btnQuickNavMenu" onclick="toggleQuickNavMenu()" aria-expanded="false" aria-controls="quickNavDrawer" title="เมนูนำทางด่วน (Quick Menu)" data-i18n-title="tip_quick_nav">
        <span>☰</span><span class="qnav-btn-txt">เมนูหน้าหลัก</span><span class="qnav-caret">▾</span>
      </button>
      <div class="brand">
      <div class="brand-icon" style="background:none;padding:0;overflow:hidden;box-shadow:0 4px 14px rgba(37,99,235,0.28);">
        <svg viewBox="0 0 128 128" width="36" height="36" aria-hidden="true">
          <defs>
            <linearGradient id="tbBg" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#0F172A"/><stop offset="100%" stop-color="#1E1B4B"/></linearGradient>
            <linearGradient id="tbP1" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#2563EB"/><stop offset="100%" stop-color="#38BDF8"/></linearGradient>
            <linearGradient id="tbP2" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#7C3AED"/><stop offset="100%" stop-color="#EC4899"/></linearGradient>
            <linearGradient id="tbP3" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F59E0B"/><stop offset="100%" stop-color="#EF4444"/></linearGradient>
            <linearGradient id="tbP4" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#10B981"/><stop offset="100%" stop-color="#06B6D4"/></linearGradient>
          </defs>
          <rect width="128" height="128" rx="30" fill="url(#tbBg)"/>
          <path d="M64 16 C82 16 96 30 96 48 C96 58 88 64 76 64 L64 64 L64 28 C64 21 60 16 64 16 Z" fill="url(#tbP1)"/>
          <path d="M112 64 C112 82 98 96 80 96 C70 96 64 88 64 76 L64 64 L100 64 C107 64 112 60 112 64 Z" fill="url(#tbP2)"/>
          <path d="M64 112 C46 112 32 98 32 80 C32 70 40 64 52 64 L64 64 L64 100 C64 107 68 112 64 112 Z" fill="url(#tbP3)"/>
          <path d="M16 64 C16 46 30 32 48 32 C58 32 64 40 64 52 L64 64 L28 64 C21 64 16 68 16 64 Z" fill="url(#tbP4)"/>
          <circle cx="64" cy="64" r="18" fill="#0F172A" opacity="0.78"/>
          <path d="M64 43 L68.8 59.2 L85 64 L68.8 68.8 L64 85 L59.2 68.8 L43 64 L59.2 59.2 Z" fill="#FFFFFF"/>
        </svg>
      </div>
      <div class="brand-text">
        <div class="brand-title" style="display:flex;align-items:center;gap:6px;flex-wrap:nowrap;">
          <span>PhotoOrganizerAI</span>
          <span id="appVersionBadge" onclick="openInstallModal('update')" title="คลิกเพื่อดูสถานะเวอร์ชัน / อัปเดตแอป" data-i18n-title="tip_app_ver" style="cursor:pointer;font-size:0.68rem;font-weight:700;padding:2px 7px;border-radius:999px;background:rgba(59,130,246,0.18);border:1px solid rgba(96,165,250,0.45);color:#93c5fd;letter-spacing:0.01em;">v__APP_VERSION__</span>
        </div>
        <div class="brand-sub" id="engineSub">Loading...</div>
      </div>
    </div>
    </div>
    <div class="top-gp-actions">
      <span class="pill-badge" id="runStatePill">Ready</span>
      <button type="button" class="top-gp-circle gp-add" id="btnTopAddFolder" onclick="onTopQuickAddClick()" title="เพิ่มโฟลเดอร์ / เริ่มสแกนรูปภาพ (+)" data-i18n-title="tip_top_add">＋</button>
      <button type="button" class="top-gp-circle" id="btnTopBell" onclick="toggleTopNotifications()" title="การแจ้งเตือนและสถานะ AI" data-i18n-title="tip_top_bell">
        <span>🔔</span><span class="top-bell-dot" id="topBellDot" style="display:none;"></span>
      </button>
      <button type="button" class="top-gp-circle gp-profile" id="btnTopProfile" onclick="openSecPersonalizeModal()" title="โปรไฟล์ &amp; ตั้งค่าตัวตนเลขา AI (ชื่อ + รูป Avatar)" data-i18n-title="tip_top_profile">
        <span id="topProfileAvatarWrap">⚙️</span>
      </button>
    </div>
  </div>
  <div class="topbar-row2">
    <button class="btn btn-soft" style="padding:0.42rem 0.65rem;font-size:0.78rem;border-radius:10px;white-space:nowrap;" onclick="toggleTheme()" id="btnThemeToggle" title="Toggle Dark/Light Theme">☀️ Light</button>
    <div class="font-zoom-group" id="fontZoomGroup" role="group" aria-label="Font Size">
      <button type="button" class="font-zoom-btn" id="btnFontDec" onclick="stepFontScale(-1)" title="Decrease text size (A-)" aria-label="Decrease text size">A-</button>
      <button type="button" class="font-zoom-val" id="btnFontReset" onclick="resetFontScale()" title="Tap to reset text size to 100%" aria-label="Reset text size to 100%">100%</button>
      <button type="button" class="font-zoom-btn" id="btnFontInc" onclick="stepFontScale(1)" title="Increase text size (A+)" aria-label="Increase text size">A+</button>
    </div>
    <button class="btn btn-soft" style="padding:0.42rem 0.7rem;font-size:0.76rem;border-radius:10px;flex:1 1 auto;" onclick="openInstallModal()" id="btnTopInstall">📲 Install / Update</button>
    <button class="btn btn-soft" style="padding:0.42rem 0.65rem;font-size:0.76rem;border-radius:10px;flex:0 0 auto;border-color:rgba(96,165,250,0.42);" onclick="toggleUserGuide()" id="btnTopGuide" title="Interactive Visual User Guide">📖 คู่มือ / Guide</button>
    <button class="btn btn-soft" style="padding:0.42rem 0.65rem;font-size:0.75rem;border-radius:10px;flex:0 0 auto;border-color:rgba(251,191,36,0.42);color:#fde68a;" onclick="openFeedbackModal()" id="btnTopFeedback" data-i18n="feedback_btn" title="Report Bug / Suggest Idea">🐛 แจ้งปัญหา / ไอเดีย</button>
    <select id="langSelect" onchange="setLanguage(this.value)" style="width:auto;background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:10px;padding:0.42rem 0.6rem;font-size:0.76rem;font-weight:600;outline:none;flex:0 0 auto;">
      <option value="en">🇺🇸 English</option>
      <option value="th">🇹🇭 ภาษาไทย</option>
      <option value="zh">🇨🇳 中文</option>
      <option value="ja">🇯🇵 日本語</option>
      <option value="ko">🇰🇷 한국어</option>
      <option value="es">🇪🇸 Español</option>
      <option value="fr">🇫🇷 Français</option>
      <option value="de">🇩🇪 Deutsch</option>
    </select>
    <button class="btn btn-soft" id="btnDesktopQuit" style="display:none;padding:7px 11px;font-size:0.76rem;border-radius:10px;border-color:rgba(239,68,68,0.4);color:#f87171;white-space:nowrap;" onclick="quitDesktopApp()" title="Quit"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg> <span data-i18n="quit_btn">Quit</span></button>
  </div>
</header>

<!-- Slide-Down Quick Navigation Menu -->
<div class="quick-nav-backdrop" id="quickNavBackdrop" onclick="closeQuickNavMenu()"></div>
<div class="quick-nav-drawer" id="quickNavDrawer" role="menu" aria-hidden="true">
  <div class="quick-nav-head">
    <div class="quick-nav-title" id="quickNavTitle">☰ เมนูนำทางด่วน (Quick Navigation)</div>
    <button type="button" class="btn btn-soft" style="padding:4px 9px;font-size:0.74rem;" onclick="closeQuickNavMenu()" aria-label="Close">✕</button>
  </div>
  <div class="quick-nav-grid">
    <button type="button" class="quick-nav-item active" data-qnav="scan" onclick="quickNavGo('scan')">
      <span class="qnav-ico">✨</span><span class="qnav-lbl" id="qnavLblScan">คัดแยก (Scan)</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="gallery" onclick="quickNavGo('gallery')">
      <span class="qnav-ico">🖼️</span><span class="qnav-lbl" id="qnavLblGallery">รูปภาพ (Photos)</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="collections" onclick="quickNavGo('collections')">
      <span class="qnav-ico">📚</span><span class="qnav-lbl" id="qnavLblCollections">คอลเล็กชัน (Collections)</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="connect" onclick="quickNavGo('connect')">
      <span class="qnav-ico">🔗</span><span class="qnav-lbl" id="qnavLblConnect">เชื่อมต่อ (Connect)</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="trash" onclick="quickNavGo('trash')">
      <span class="qnav-ico">🗑️</span><span class="qnav-lbl" id="qnavLblTrash">ถังขยะ 30 วัน (Trash)</span>
      <span class="qnav-badge" id="qnavTrashBadge">0</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="history" onclick="quickNavGo('history')">
      <span class="qnav-ico">🕒</span><span class="qnav-lbl" id="qnavLblHistory">ประวัติ (History)</span>
    </button>
    <button type="button" class="quick-nav-item" data-qnav="guide" onclick="quickNavGo('guide')">
      <span class="qnav-ico">📖</span><span class="qnav-lbl" id="qnavLblGuide">คู่มือใช้งาน (Guide)</span>
    </button>
  </div>
</div>

<div class="toast" id="toast"></div>

<!-- Top Notification Popover -->
<div class="top-notif-popover" id="topNotifPopover" role="dialog" aria-label="Notifications">
  <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
    <strong style="font-size:0.88rem;">🔔 การแจ้งเตือน &amp; สรุปล่าสุด</strong>
    <button type="button" class="btn btn-soft" style="padding:3px 9px;font-size:0.72rem;" onclick="closeTopNotifications()">✕</button>
  </div>
  <div id="topNotifList" style="font-size:0.78rem;color:var(--text-soft);display:flex;flex-direction:column;gap:7px;">
    <div>✨ พร้อมใช้งาน PhotoOrganizerAI v__APP_VERSION__</div>
  </div>
</div>

<main>
  <!-- Top Search Results Panel (ONLY opens upon explicit Enter / Search button / finished voice sentence) -->
  <div class="top-search-results-drawer" id="topSearchResultsPanel">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
      <strong style="font-size:0.92rem;display:inline-flex;align-items:center;gap:7px;">
        <span data-i18n="top_search_res_title">✨ ผลการค้นหาจากเลขา AI</span>
        <span id="topSearchQueryBadge" style="font-size:0.74rem;padding:2px 9px;border-radius:999px;background:rgba(37,99,235,0.16);color:#38BDF8;"></span>
      </strong>
      <button type="button" class="btn btn-soft" style="padding:5px 11px;font-size:0.74rem;" onclick="closeTopSearchResults()" data-i18n="top_search_res_close">✕ ปิดผลการค้นหา</button>
    </div>
    <div id="topSearchResultsBody"></div>
  </div>

  <!-- Google-Photos Vibrant Memories / Highlight Carousel -->
  <div class="memories-section" id="memoriesCarouselSection">
    <div class="memories-hdr">
      <div class="memories-title">
        <span data-i18n="memories_title">🌈 ความทรงจำ &amp; ไฮไลต์ AI (Memories)</span>
      </div>
      <button type="button" class="btn btn-soft" style="padding:4px 10px;font-size:0.73rem;border-radius:999px;" onclick="switchView('collections')" data-i18n="memories_view_all">ดูคอลเล็กชันทั้งหมด ➜</button>
    </div>
    <div class="memories-carousel" id="memoriesCarousel">
      <div class="memory-card" style="background:linear-gradient(135deg,#2563EB,#38BDF8);" onclick="openMemoryHighlight('best_picks')">
        <div class="memory-card-overlay" style="background:linear-gradient(135deg,#2563EB,#38BDF8);"></div>
        <div class="memory-card-content">
          <div class="memory-badge">✨ Best Picks</div>
          <div class="memory-name" data-i18n="mem_best_title">ภาพสวยคัดพิเศษ</div>
          <div class="memory-sub" data-i18n="mem_best_sub">ภาพคมชัดที่สุดที่ AI คัดให้</div>
        </div>
      </div>
      <div class="memory-card" style="background:linear-gradient(135deg,#F59E0B,#EF4444);" onclick="openMemoryHighlight('golden_hour')">
        <div class="memory-card-overlay" style="background:linear-gradient(135deg,#F59E0B,#EF4444);"></div>
        <div class="memory-card-content">
          <div class="memory-badge">🌅 Golden Hour</div>
          <div class="memory-name" data-i18n="mem_golden_title">แสงสีทองอบอุ่น</div>
          <div class="memory-sub" data-i18n="mem_golden_sub">ช่วงเช้าตรู่และยามเย็นแสนอบอุ่น</div>
        </div>
      </div>
      <div class="memory-card" style="background:linear-gradient(135deg,#F43F5E,#FB7185);" onclick="openMemoryHighlight('selfies')">
        <div class="memory-card-overlay" style="background:linear-gradient(135deg,#F43F5E,#FB7185);"></div>
        <div class="memory-card-content">
          <div class="memory-badge">🤳 Selfies</div>
          <div class="memory-name" data-i18n="mem_selfie_title">เซลฟี่ &amp; รอยยิ้ม</div>
          <div class="memory-sub" data-i18n="mem_selfie_sub">ภาพบุคคลตาเปิดคมชัด</div>
        </div>
      </div>
      <div class="memory-card" style="background:linear-gradient(135deg,#7C3AED,#EC4899);" onclick="openMemoryHighlight('bokeh')">
        <div class="memory-card-overlay" style="background:linear-gradient(135deg,#7C3AED,#EC4899);"></div>
        <div class="memory-card-content">
          <div class="memory-badge">🎯 Bokeh</div>
          <div class="memory-name" data-i18n="mem_bokeh_title">หน้าชัดหลังเบลอ</div>
          <div class="memory-sub" data-i18n="mem_bokeh_sub">โบเก้ละลายหลังสวยงาม</div>
        </div>
      </div>
      <div class="memory-card" style="background:linear-gradient(135deg,#10B981,#06B6D4);" onclick="openMemoryHighlight('recent_places')">
        <div class="memory-card-overlay" style="background:linear-gradient(135deg,#10B981,#06B6D4);"></div>
        <div class="memory-card-content">
          <div class="memory-badge">📍 Places</div>
          <div class="memory-name" data-i18n="mem_places_title">สถานที่ล่าสุด</div>
          <div class="memory-sub" data-i18n="mem_places_sub_default">พิกัดทริปและสถานที่</div>
        </div>
      </div>
    </div>
  </div>
  <div id="geoLangBanner" style="display:none;background:linear-gradient(135deg,rgba(59,130,246,0.16),rgba(99,102,241,0.16));border:1px solid rgba(96,165,250,0.45);border-radius:14px;padding:11px 14px;margin-bottom:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
      <div style="font-size:0.84rem;font-weight:700;color:var(--text);" id="geoLangText">🌐 Detected your region — switch language?</div>
      <div style="display:flex;gap:8px;flex:0 0 auto;">
        <button class="btn btn-primary" style="width:auto;padding:7px 13px;font-size:0.78rem;" id="btnGeoAccept" onclick="acceptGeoLang()">✓ Switch</button>
        <button class="btn btn-soft" style="padding:7px 12px;font-size:0.78rem;" onclick="dismissGeoLang()">Keep English</button>
      </div>
    </div>
  </div>
  <div id="bulkProgressBanner" style="display:none;background:linear-gradient(135deg,rgba(239,68,68,0.18),rgba(245,158,11,0.16));border:1px solid rgba(248,113,113,0.5);border-radius:14px;padding:10px 12px;margin-bottom:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
      <div style="font-size:0.82rem;font-weight:700;color:#fecaca;" id="bulkProgressText">🗑 Deleting files...</div>
      <div style="font-size:0.76rem;font-weight:700;color:#fde68a;" id="bulkProgressPct">0%</div>
    </div>
    <div class="prog-track" style="margin:0;height:8px;"><div class="prog-fill" id="bulkProgressFill" style="background:linear-gradient(90deg,#f59e0b,#ef4444);"></div></div>
  </div>
  <div id="appUpdateBanner" style="display:none;background:linear-gradient(135deg,rgba(34,197,94,0.18),rgba(59,130,246,0.18));border:1px solid rgba(34,197,94,0.5);border-radius:14px;padding:10px 12px;margin-bottom:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <div style="font-size:0.82rem;font-weight:700;color:#bbf7d0;" id="appUpdateBannerText">🎉 New version available!</div>
      <div style="display:flex;gap:6px;flex:0 0 auto;">
        <button class="btn btn-amber" id="btnBannerAppInfo" style="display:none;padding:7px 10px;font-size:0.75rem;" onclick="openAndroidAppInfo()">⚙ App Info</button>
        <button class="btn btn-green" id="btnBannerUpdateNow" style="padding:7px 12px;font-size:0.76rem;flex:0 0 auto;" onclick="onBannerUpdateClick()" data-i18n="upd_now_btn">⬇ Update Now</button>
      </div>
    </div>
  </div>
  <!-- VIEW 1: SCAN -->
  <section class="view active" id="view-scan">
   <div class="scan-grid">
    <div class="scan-col-left">
    <div class="card">
      <div class="card-title">
        <span data-i18n="sec_folder">📁 1. Select Photo Folder</span>
        <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;border-color:rgba(56,189,248,0.45);color:#38bdf8;" onclick="openRemoteImportQuick()">📲 iPhone/iPad</button>
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;" onclick="pickExternalUsb()">🔌 USB/SSD</button>
          <button class="btn btn-soft" style="padding:6px 10px;font-size:0.73rem;" onclick="pickFolderSmart('input')" data-i18n="btn_browse">📂 Browse</button>
        </div>
      </div>
      <div class="chips" id="externalChips" style="display:none;margin-bottom:4px;"></div>
      <div class="chips" id="quickFolders" style="flex-wrap:wrap;"></div>
      <div class="field">
        <label data-i18n="lbl_input_dir">Source Photo Folder (Input)</label>
        <div class="input-row">
          <input type="text" id="inputDir" placeholder="Select a photo folder, e.g. C:\Users\...\Pictures" data-i18n-placeholder="ph_input_dir">
          <button class="btn btn-soft" style="white-space:nowrap;padding:10px 12px;" onclick="pickFolderSmart('input')" data-i18n="btn_choose">📂 Choose</button>
          <button class="btn btn-soft desktop-only" id="btnOpenInExplorer" style="white-space:nowrap;padding:10px 11px;" onclick="openFolderInExplorer('input')" title="Open in Explorer">↗</button>
        </div>
      </div>
      <div class="field">
        <label data-i18n="lbl_output_dir">Output Folder (used for Copy / Move mode)</label>
        <div class="input-row">
          <input type="text" id="outputDir">
          <button class="btn btn-soft" style="white-space:nowrap;padding:10px 12px;" onclick="pickFolderSmart('output')" data-i18n="btn_choose">📂 Choose</button>
          <button class="btn btn-soft desktop-only" id="btnOpenOutExplorer" style="white-space:nowrap;padding:10px 11px;" onclick="openFolderInExplorer('output')" title="Open in Explorer">↗</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-title"><span data-i18n="sec_ai">⚡ 2. AI Tasks &amp; Settings</span></div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name" data-i18n="task1_name">1. Detect Blurry &amp; Closed-Eye Photos</div>
          <div class="task-desc" data-i18n="task1_desc">Analyze sharpness with OpenCV &amp; detect closed eyes with MediaPipe AI</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkBlur" checked><span class="slider-sw"></span></label>
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name" data-i18n="task2_name">2. Find Duplicate Photos</div>
          <div class="task-desc" data-i18n="task2_desc">Detect exact and near-duplicate photos using Perceptual Hash</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkDup" checked><span class="slider-sw"></span></label>
      </div>
      <div class="task-item">
        <div class="task-info">
          <div class="task-name" data-i18n="task3_name">3. Group Burst Sets &amp; Best Picks</div>
          <div class="task-desc" data-i18n="task3_desc">Cluster similar burst shots with AI and auto-rank the sharpest Best Pick</div>
        </div>
        <label class="switch"><input type="checkbox" id="chkGroup" checked><span class="slider-sw"></span></label>
      </div>

      <div class="field" style="margin-top:14px;">
        <label data-i18n="lbl_blur_thresh">Blur Threshold (higher = stricter filtering)</label>
        <div class="range-row">
          <input type="range" id="blurRange" min="20" max="500" step="5" value="100" oninput="onBlurRangeChange(this.value)">
          <span class="range-val" id="blurVal">100</span>
        </div>
        <div class="preset-row">
          <button type="button" class="preset-pill" data-blur="60" onclick="setBlurPreset(60)" data-i18n="preset_relaxed">🟢 Relaxed (60)</button>
          <button type="button" class="preset-pill active" data-blur="100" onclick="setBlurPreset(100)" data-i18n="preset_standard">🔵 Standard (100)</button>
          <button type="button" class="preset-pill" data-blur="160" onclick="setBlurPreset(160)" data-i18n="preset_strict">🟠 Strict (160)</button>
        </div>
      </div>

      <div class="field">
        <label data-i18n="lbl_blur_mode">Photography Blur Mode</label>
        <select id="blurModeSelect" style="width:100%;font-size:0.84rem;font-weight:600;">
          <option value="protect_bokeh" data-i18n="blur_opt_bokeh">✨ Protect Bokeh &amp; Portrait DOF (Recommended — only flag shake / back-focus / out-of-focus)</option>
          <option value="strict" data-i18n="blur_opt_strict">🎯 Strict All Levels (also flag low-sharpness shallow-DOF shots)</option>
          <option value="shake_only" data-i18n="blur_opt_shake">💨 Camera Shake &amp; Full Out-of-Focus Only</option>
        </select>
      </div>

      <div class="field">
        <label data-i18n="lbl_bokeh_sens">Bokeh Sensitivity</label>
        <select id="bokehSensSelect" style="width:100%;font-size:0.84rem;font-weight:600;">
          <option value="low" data-i18n="bokeh_sens_low">Low (lenient)</option>
          <option value="medium" selected data-i18n="bokeh_sens_medium">Medium (default)</option>
          <option value="high" data-i18n="bokeh_sens_high">High (strict)</option>
        </select>
      </div>

      <div class="field">
        <label data-i18n="lbl_set_time_gap">⏱ ช่วงเวลาห่างสูงสุดในการจัดชุด (Set Capture Time Window)</label>
        <select id="setTimeGapSelect" style="width:100%;font-size:0.84rem;font-weight:600;">
          <option value="5" data-i18n="set_gap_5">⚡ 5 นาที (ถ่ายรัว/ต่อเนื่องทันที)</option>
          <option value="15" data-i18n="set_gap_15">🕒 15 นาที (กิจกรรมเดียวกัน)</option>
          <option value="20" selected data-i18n="set_gap_20">✨ 20 นาที (ค่าเริ่มต้นแนะนำ)</option>
          <option value="30" data-i18n="set_gap_30">🕓 30 นาที (สถานที่เดียวกัน)</option>
          <option value="60" data-i18n="set_gap_60">🕐 60 นาที (ช่วงเวลาเดียวกัน)</option>
        </select>
      </div>

      <div class="field">
        <label data-i18n="lbl_file_mode">File Handling Mode</label>
        <div class="seg">
          <button type="button" id="modeInplace" class="active" onclick="setMode('inplace')" data-i18n="mode_inplace">⚡ In-Place (No Copy)</button>
          <button type="button" id="modeCopy" onclick="setMode('copy')" data-i18n="mode_copy">Copy</button>
          <button type="button" id="modeMove" onclick="setMode('move')" data-i18n="mode_move">Move</button>
        </div>
        <div id="modeHintTxt" style="font-size:0.74rem;color:#22c55e;margin-top:7px;line-height:1.45;">
          ✨ Recommended: "In-Place" saves 100% disk space — delete bad shots and keep good photos right in your original folder.
        </div>
      </div>

      <div class="field" id="exportGroupingField">
        <label id="lblExportGrouping" data-i18n="lbl_export_grouping">🗂️ Smart Trip &amp; Event Grouping (Export Subfolders)</label>
        <select id="exportGroupingSelect" style="width:100%;font-size:0.82rem;font-weight:600;">
          <option value="flat" data-i18n="grp_flat">📁 Standard (Category Folders Only)</option>
          <option value="date" data-i18n="grp_date">📅 Group by Date (YYYY-MM-DD)</option>
          <option value="month" data-i18n="grp_month">🗓️ Group by Month (YYYY-MM)</option>
          <option value="trip" data-i18n="grp_trip">✈️ Smart Trip &amp; Event Grouping (EXIF Time Gaps)</option>
        </select>
      </div>
    </div>
    </div>

    <div class="scan-col-right">
    <div class="card">
      <div class="card-title"><span data-i18n="sec_run">🚀 3. Scan Controls &amp; Progress</span></div>
      <div id="resumeBanner" style="display:none;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.45);color:#f59e0b;border-radius:12px;padding:10px 12px;font-size:0.8rem;font-weight:600;margin-bottom:10px;line-height:1.45;"></div>
      <div id="latestSessionBanner" style="display:none;background:rgba(34,197,94,0.12);border:1px solid rgba(34,197,94,0.4);color:#22c55e;border-radius:12px;padding:10px 12px;font-size:0.8rem;margin-bottom:10px;">
        <div id="latestSessionText" style="font-weight:600;margin-bottom:8px;"></div>
        <div style="display:flex;gap:8px;">
          <button class="btn btn-green" style="padding:8px 12px;font-size:0.78rem;flex:1;" onclick="loadLatestSession(false)" data-i18n="btn_load_cache">📂 Load Cache</button>
          <button class="btn btn-soft" style="padding:8px 12px;font-size:0.78rem;flex:1;" onclick="loadLatestSession(true)" data-i18n="btn_open_gallery">🖼 Open Gallery</button>
        </div>
      </div>

      <div class="btn-row" style="margin-top:0;">
        <button class="btn btn-primary" id="btnStart" onclick="startScan()">▶ Start</button>
        <button class="btn btn-amber" id="btnPause" onclick="pauseScan()" disabled>⏸ Pause</button>
      </div>
      <div class="btn-row">
        <button class="btn btn-green" id="btnResume" onclick="resumeScan()" disabled>▶ Resume</button>
        <button class="btn btn-danger" id="btnStop" onclick="stopScan()" disabled>⏹ Stop</button>
      </div>
      <div class="btn-row">
        <button class="btn btn-soft" id="btnRescan" onclick="rescanFolder()">🔄 Rescan</button>
        <button class="btn btn-soft" id="btnClearCache" style="border-color:rgba(239,68,68,0.45);color:#ef4444;" onclick="clearCache()">🗑 Clear Cache</button>
      </div>

      <div class="prog-head">
        <span data-i18n="lbl_progress">Scan Progress</span>
        <span class="prog-pct" id="progPctTxt">0%</span>
      </div>
      <div class="prog-track"><div class="prog-fill" id="progFill"></div></div>
      <div class="telemetry-panel" id="scanTelemetryPanel" style="display:none;">
        <div class="telemetry-grid">
          <div class="tele-item">
            <div class="tele-lbl" id="teleLblElapsed" data-i18n="tele_elapsed">⏱ Elapsed</div>
            <div class="tele-val" id="teleValElapsed">0s</div>
          </div>
          <div class="tele-item">
            <div class="tele-lbl" id="teleLblRemaining" data-i18n="tele_remaining">⏳ Remaining</div>
            <div class="tele-val" id="teleValRemaining">--</div>
          </div>
          <div class="tele-item">
            <div class="tele-lbl" id="teleLblTotal" data-i18n="tele_est_total">🕒 Est. Total &amp; Finish</div>
            <div class="tele-val" id="teleValTotal">--</div>
          </div>
          <div class="tele-item">
            <div class="tele-lbl" id="teleLblSpeed" data-i18n="tele_speed">⚡ Speed</div>
            <div class="tele-val" id="teleValSpeed">--</div>
          </div>
        </div>
        <div class="tele-summary" id="teleSummaryTxt" style="display:none;"></div>
      </div>
      <div class="status-txt" id="statusTxt" data-i18n="status_ready_hint">Ready — select a photo folder on the left and click Start.</div>

      <div class="stats-grid">
        <div class="stat-box" data-cat-tone="blur" style="border-top:3px solid #FB7185;" onclick="jumpGallery('4_Blurry_or_ClosedEyes')">
          <div class="stat-num" style="color:#FB7185;" id="cntBlurry">0</div>
          <div class="stat-lbl" data-i18n="stat_blurry">Blurry / Eyes</div>
        </div>
        <div class="stat-box" data-cat-tone="dup" style="border-top:3px solid #F59E0B;" onclick="jumpGallery('3_Duplicates')">
          <div class="stat-num" style="color:#F59E0B;" id="cntDup">0</div>
          <div class="stat-lbl" data-i18n="stat_dup">Duplicates</div>
        </div>
        <div class="stat-box" data-cat-tone="sets" style="border-top:3px solid #EC4899;" onclick="jumpGallery('2_Review_Sets')">
          <div class="stat-num" style="color:#EC4899;" id="cntSet">0</div>
          <div class="stat-lbl" data-i18n="stat_set">Review Sets</div>
        </div>
        <div class="stat-box" data-cat-tone="best" style="border-top:3px solid #38BDF8;" onclick="jumpGallery('1_Best_Picks')">
          <div class="stat-num" style="color:#38BDF8;" id="cntBest">0</div>
          <div class="stat-lbl" data-i18n="stat_best">Best Picks</div>
        </div>
      </div>

      <div class="storage-saved-card" id="storageSavedCard">
        <div>
          <div style="font-size:0.76rem;font-weight:700;color:var(--text);" id="lblStorageSavedTitle">💾 พื้นที่จัดเก็บที่ประหยัดได้ (Storage Saved)</div>
          <div class="storage-saved-sub" id="storageSavedBreakdown">เบลอ/หลับตา 0 B • ภาพซ้ำ 0 B</div>
        </div>
        <div class="storage-saved-val" id="storageSavedTotal">0 B</div>
      </div>
    </div>

    <div class="guide-card">
      <div style="font-weight:700;font-size:0.84rem;color:var(--text);" data-i18n="guide_title">💡 Quick Guide in 3 Easy Steps</div>
      <div class="guide-steps">
        <div class="guide-step"><strong data-i18n="guide_s1_t">1. Pick Folder</strong><span data-i18n="guide_s1_d">Click "📂 Choose" or pick a quick folder above</span></div>
        <div class="guide-step"><strong data-i18n="guide_s2_t">2. Start Scan</strong><span data-i18n="guide_s2_d">AI detects blurry shots, duplicates &amp; burst sets</span></div>
        <div class="guide-step"><strong data-i18n="guide_s3_t">3. Review &amp; Clean</strong><span data-i18n="guide_s3_d">Click any card to open Gallery &amp; move unwanted photos to 30-day Trash</span></div>
      </div>
    </div>
    </div>
   </div>
  </section>

  <!-- VIEW 2: GALLERY -->
  <section class="view" id="view-gallery">
    <div class="chips" id="galCats"></div>
    <div class="chips" id="galBlurFilters" style="display:none;margin-top:6px;"></div>
    <div class="chips" id="galMonthFilters" style="display:none;margin-top:6px;"></div>
    <div class="month-progress-wrap" id="galMonthProgressBar">
      <span id="galMonthProgressTxt" style="white-space:nowrap;font-weight:700;">📅 0 / 0</span>
      <div class="month-progress-track"><div class="month-progress-fill" id="galMonthProgressFill"></div></div>
      <span id="galMonthProgressPct" style="white-space:nowrap;color:#34d399;font-weight:700;">0%</span>
    </div>
    <div class="gal-toolbar">
      <span style="font-size:0.8rem;color:var(--muted);" id="galInfo">0 photos</span>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button class="btn btn-primary" id="btnSwipeMode" style="padding:7px 11px;font-size:0.76rem;width:auto;" onclick="openSwipeMode()" data-i18n="btn_swipe_mode">👆 ปัดคัดรูป</button>
        <button class="btn btn-soft" style="padding:7px 11px;font-size:0.76rem;" onclick="selectAllGal(true)" data-i18n="gal_sel_all">Select All</button>
        <button class="btn btn-soft" style="padding:7px 11px;font-size:0.76rem;" onclick="selectAllGal(false)" data-i18n="gal_sel_none">Clear Selection</button>
      </div>
    </div>
    <div class="speed-review-hud" id="speedReviewHud">
      <div class="speed-keys">
        <span style="font-weight:700;color:var(--text);" id="lblSpeedReview">⚡ Speed Review:</span>
        <span class="kbd-chip">← / →</span>
        <span class="kbd-chip">Space ⭐ Best</span>
        <span class="kbd-chip">Del 🗑 Trash</span>
        <span class="kbd-chip">Z / Ctrl+Z ↩ Undo</span>
      </div>
      <button type="button" class="btn btn-soft" id="btnSpeedUndo" style="padding:5px 10px;font-size:0.72rem;" onclick="speedReviewUndo()" disabled>↩ Undo</button>
    </div>
    <button class="btn btn-soft" id="btnFinalizeOutput" style="width:100%;margin-bottom:10px;padding:9px 12px;font-size:0.78rem;border-color:rgba(34,197,94,0.45);color:#86efac;" onclick="finalizeOutputToSource()" data-i18n="gal_finalize">🧹 Finalize: Return remaining photos to source &amp; clean output copies</button>
    <div class="photo-grid" id="photoGrid"></div>
    <div class="gal-pager" id="galPager" style="display:none;">
      <button class="btn btn-soft" style="padding:8px 13px;font-size:0.8rem;" id="btnGalPrev" onclick="stepGalPage(-1)" data-i18n="gal_prev">◀ Prev</button>
      <span class="gal-pager-info" id="galPageInfo">1 / 1</span>
      <button class="btn btn-soft" style="padding:8px 13px;font-size:0.8rem;" id="btnGalNext" onclick="stepGalPage(1)" data-i18n="gal_next">Next ▶</button>
    </div>
    <div class="empty" id="galEmpty" style="display:none;" data-i18n="gal_empty">No photos in this category yet. Start a scan in the Scan tab to see real-time results.</div>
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
        • <strong>Bluetooth (จับคู่และส่งต่อพิกัด Wi-Fi เท่านั้น):</strong> ใช้ Bluetooth ค้นหา/จับคู่อุปกรณ์และรับลิงก์ Wi-Fi อัตโนมัติ (Handover) แล้วถ่ายโอนไฟล์รูปทั้งหมดผ่าน <strong>Wi-Fi Local HTTP</strong> เพื่อความเร็วและความเสถียรสูงสุด<br>
        • <strong>iPhone / iPad:</strong> สแกน <strong>QR Code ผ่าน Wi-Fi / Hotspot</strong> ด้านบนเพื่อเชื่อมต่อและคัดแยกรูปความเร็วสูงทันที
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

    <div class="card" id="cloudStorageCard">
      <div class="card-title">
        <span>☁️ เชื่อมต่อ Cloud Storage (Google Drive, Google Photos, OneDrive, iCloud, Dropbox, pCloud)</span>
        <button class="btn btn-soft" style="padding:5px 10px;font-size:0.74rem;" onclick="loadCloudStatus()">🔄 รีเฟรช</button>
      </div>
      <div id="rcloneStatusBox" style="background:#0b1220;border:1px solid var(--border);border-radius:12px;padding:10px 12px;margin-bottom:10px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div>
            <div id="rcloneStatusBadge" style="font-size:0.82rem;font-weight:700;color:#93c5fd;">กำลังตรวจสอบ rclone...</div>
            <div id="rcloneStatusSub" style="font-size:0.72rem;color:var(--muted);margin-top:2px;">รองรับ Google Drive, Google Photos (โหมด Picker / Takeout), OneDrive, iCloud Drive, Dropbox, pCloud และ Box</div>
          </div>
          <button class="btn btn-amber" id="btnInstallRclone" style="display:none;padding:8px 12px;font-size:0.76rem;" onclick="installRcloneAuto()">⬇️ ติดตั้ง rclone อัตโนมัติ (Android / Windows)</button>
        </div>
        <div id="rcloneInstallError" style="display:none;margin-top:8px;padding:8px 10px;border-radius:8px;background:rgba(239,68,68,0.14);border:1px solid rgba(248,113,113,0.45);color:#fecaca;font-size:0.74rem;line-height:1.45;word-break:break-word;"></div>
      </div>

      <div style="margin-bottom:12px;">
        <div style="font-size:0.8rem;font-weight:700;color:#cbd5e1;margin-bottom:6px;">🔗 บัญชีคลาวด์ที่เชื่อมต่อแล้ว</div>
        <div id="cloudRemotesList">
          <div style="font-size:0.78rem;color:var(--muted);">ยังไม่มีบัญชีคลาวด์ที่เชื่อมต่อ</div>
        </div>
      </div>

      <div style="border-top:1px solid var(--border);padding-top:11px;">
        <div style="font-size:0.82rem;font-weight:700;margin-bottom:8px;">➕ เชื่อมต่อบัญชี Cloud Storage ใหม่</div>
        <div class="btn-row" style="margin-top:0;">
          <div class="field" style="margin-top:0;">
            <label>ผู้ให้บริการคลาวด์</label>
            <select id="cloudProviderSelect" onchange="onCloudProviderChange()" style="width:100%;padding:9px 10px;border-radius:10px;background:#0f172a;color:#f8fafc;border:1px solid var(--border);font-size:0.82rem;">
              <option value="drive">🟢 Google Drive (OAuth)</option>
              <option value="googlephotos">🖼️ Google Photos (โหมด Picker / Takeout)</option>
              <option value="onedrive">🔵 OneDrive (OAuth)</option>
              <option value="iclouddrive">🍎 iCloud Drive (Apple ID / Credentials)</option>
              <option value="dropbox">📦 Dropbox (OAuth)</option>
              <option value="pcloud">☁️ pCloud (OAuth)</option>
              <option value="box">📁 Box (OAuth)</option>
            </select>
          </div>
          <div class="field" id="cloudRemoteNameWrap" style="margin-top:0;">
            <label>ชื่อบัญชี (Remote Name)</label>
            <input type="text" id="cloudRemoteName" value="google_drive" placeholder="เช่น my_gdrive">
          </div>
        </div>

        <div id="googleOauthConfigBox" style="margin-top:10px;background:rgba(16,185,129,0.08);border:1px solid rgba(52,211,153,0.38);border-radius:12px;padding:10px 12px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:4px;">
            <strong style="font-size:0.81rem;color:#d1fae5;">🔑 Custom Google OAuth (แก้ Error 403 rate_limit_exceeded ของ rclone)</strong>
            <span id="googleOauthStatusBadge" style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:0.7rem;font-weight:700;background:rgba(245,158,11,0.18);color:#fde68a;border:1px solid rgba(245,158,11,0.45);">ยังไม่ได้ตั้งค่าส่วนตัว</span>
          </div>
          <div style="font-size:0.72rem;color:#cbd5e1;line-height:1.45;margin-bottom:8px;">
            บันทึกเก็บไว้เฉพาะในเครื่อง (<code>_app_profile/google_oauth.json</code>) และใส่ลงใน <code>rclone.conf</code> อัตโนมัติทุกครั้งที่สร้างหรือเชื่อมต่อ Google Drive / Google Photos เพื่อหลีกเลี่ยงโควตาเต็มของ rclone ส่วนกลาง
          </div>
          <div class="btn-row" style="margin-top:0;">
            <div class="field" style="margin-top:0;">
              <label for="googleClientIdInput">Google Client ID</label>
              <input type="text" id="googleClientIdInput" autocomplete="off" spellcheck="false" placeholder="เช่น 1234567890-xxxx.apps.googleusercontent.com">
            </div>
            <div class="field" style="margin-top:0;">
              <label for="googleClientSecretInput">Google Client Secret</label>
              <div style="display:flex;gap:6px;align-items:center;">
                <input type="password" id="googleClientSecretInput" autocomplete="new-password" spellcheck="false" placeholder="เช่น GOCSPX-xxxxxxxxxxxx" style="flex:1;min-width:0;">
                <button type="button" class="btn btn-soft" id="btnToggleGoogleSecret" style="padding:8px 10px;font-size:0.74rem;white-space:nowrap;" onclick="toggleGoogleSecretVis()" title="แสดง/ซ่อน Client Secret">👁</button>
              </div>
            </div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:8px;">
            <button type="button" class="btn btn-green" id="btnSaveGoogleOauth" style="padding:7px 12px;font-size:0.75rem;" onclick="saveGoogleOauthConfig(false)">💾 บันทึกค่า Google OAuth &amp; อัปเดต rclone.conf</button>
            <button type="button" class="btn btn-soft" id="btnClearGoogleOauth" style="padding:7px 10px;font-size:0.74rem;" onclick="saveGoogleOauthConfig(true)">🗑 ล้างค่า</button>
          </div>
          <div id="googleOauthSavedHint" style="font-size:0.71rem;color:#94a3b8;margin-top:6px;line-height:1.4;word-break:break-word;"></div>
        </div>

        <div id="cloudGooglePhotosPanel" style="display:none;margin-top:10px;">
          <div style="background:rgba(59,130,246,0.12);border:1px solid rgba(59,130,246,0.4);border-radius:12px;padding:10px 12px;margin-bottom:10px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:4px;">
              <strong style="font-size:0.83rem;color:#e0f2fe;">🖼️ Google Photos</strong>
              <span id="gphotosModeBadge" style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:0.7rem;font-weight:700;background:rgba(251,191,36,0.2);color:#fde68a;border:1px solid rgba(251,191,36,0.45);">โหมด Picker / Takeout</span>
            </div>
            <div style="font-size:0.74rem;color:#cbd5e1;line-height:1.45;">
              เนื่องจาก <strong>Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ</strong> แอปจึงรองรับการดึงรูปจาก Google Photos มาสแกนผ่าน 2 ช่องทางด้านล่าง (ไม่ต้องติดตั้ง rclone)
            </div>
          </div>

          <div id="gphotosChannelPicker" style="background:#0b1220;border:1px solid var(--border);border-radius:12px;padding:11px 12px;margin-bottom:10px;">
            <div style="font-size:0.82rem;font-weight:700;color:#f8fafc;margin-bottom:4px;">⚡ ช่องทางที่ 1 (เลือกรูปด่วน): Google Photos Web / Picker</div>
            <div style="font-size:0.74rem;color:var(--muted);line-height:1.45;margin-bottom:9px;">
              เปิดหน้า Google Photos Web / Picker เพื่อเลือกรูปที่ต้องการตรวจสอบ หรือแชร์/ดาวน์โหลดรูปจาก Google Photos เข้ามาสแกนในแอปทันที (กรองเฉพาะรูปภาพ ข้ามวิดีโออัตโนมัติ)
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <a id="btnOpenGooglePhotosWeb" class="btn btn-primary" style="flex:1;min-width:190px;text-decoration:none;padding:9px 11px;font-size:0.76rem;text-align:center;" href="https://photos.google.com/" target="_blank" rel="noopener">🌐 เปิด Google Photos Web / Picker</a>
              <button id="btnGooglePhotosPickFiles" type="button" class="btn btn-green" style="flex:1;min-width:190px;padding:9px 11px;font-size:0.76rem;" onclick="pickGooglePhotosFiles()">📥 นำเข้ารูปที่เลือก/ดาวน์โหลดมาสแกนทันที</button>
            </div>
            <input type="file" id="googlePhotosFileInput" accept="image/*" multiple style="display:none;" onchange="uploadGooglePhotosFiles(this)">
            <div id="gphotosUploadProgressWrap" style="display:none;margin-top:9px;">
              <div class="prog-track"><div class="prog-fill" id="gphotosUploadProgFill"></div></div>
              <div class="status-txt" id="gphotosUploadStatusTxt">กำลังนำเข้ารูปจาก Google Photos...</div>
            </div>
            <div id="gphotosDeleteWarning" style="margin-top:9px;background:rgba(245,158,11,0.13);border:1px solid rgba(245,158,11,0.45);border-radius:10px;padding:8px 10px;font-size:0.73rem;color:#fde68a;line-height:1.45;">
              ⚠️ <strong>คำเตือนสำคัญ:</strong> Google ไม่อนุญาตให้แอปภายนอกสั่งลบไฟล์ใน Google Photos โดยตรง การลบในแอปจะลบเฉพาะไฟล์ที่นำเข้ามาในเครื่องเท่านั้น — หลังคัดแยกเสร็จกรุณากดลบในแอป Google Photos เอง
            </div>
          </div>

          <div id="gphotosChannelTakeout" style="background:#0b1220;border:1px solid var(--border);border-radius:12px;padding:11px 12px;">
            <div style="font-size:0.82rem;font-weight:700;color:#f8fafc;margin-bottom:4px;">📦 ช่องทางที่ 2 (สแกนทั้งคลังผ่าน Google Takeout)</div>
            <div style="font-size:0.74rem;color:var(--muted);line-height:1.45;margin-bottom:9px;">
              ส่งออกคลังรูปภาพทั้งหมดจาก Google Takeout ลงในเครื่องหรือ USB/SSD แล้วแตกไฟล์ ZIP จากนั้นเลือกโฟลเดอร์ Takeout ด้านล่าง เพื่อสแกนรูปภาพทั้งหมดแบบ <strong>Recursive Image-Only</strong> (ค้นหาทุกโฟลเดอร์ย่อยและข้ามวิดีโอทุกสกุล)
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
              <a id="btnOpenGoogleTakeout" class="btn btn-amber" style="flex:1;min-width:190px;text-decoration:none;padding:9px 11px;font-size:0.76rem;text-align:center;" href="https://takeout.google.com" target="_blank" rel="noopener">📦 เปิดหน้า Google Takeout</a>
              <button id="btnPickTakeoutFolder" type="button" class="btn btn-soft" style="flex:1;min-width:190px;padding:9px 11px;font-size:0.76rem;" onclick="pickGoogleTakeoutFolder()">📂 เลือกโฟลเดอร์ Takeout (ในเครื่อง / USB / SSD)</button>
            </div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              <input type="text" id="googleTakeoutDirInput" placeholder="พาธโฟลเดอร์ Takeout เช่น D:\Takeout\Google Photos หรือ /storage/emulated/0/Download/Takeout" style="flex:1;min-width:180px;">
              <button id="btnScanTakeoutFolder" type="button" class="btn btn-green" style="padding:9px 12px;font-size:0.76rem;white-space:nowrap;" onclick="scanGoogleTakeoutFolder()">🔍 สแกนโฟลเดอร์ Takeout (Image-Only)</button>
            </div>
            <div id="gphotosTakeoutStatus" style="display:none;margin-top:7px;font-size:0.73rem;color:#86efac;line-height:1.4;"></div>
          </div>

          <div id="gphotosChannelRclone" style="background:#0b1220;border:1px solid var(--border);border-radius:12px;padding:11px 12px;margin-top:10px;">
            <div style="font-size:0.82rem;font-weight:700;color:#f8fafc;margin-bottom:4px;">☁️ ช่องทางที่ 3 (ขั้นสูง): เชื่อมต่อ Google Photos ผ่าน rclone (Custom Google OAuth)</div>
            <div style="font-size:0.73rem;color:var(--muted);line-height:1.45;margin-bottom:8px;">
              เชื่อมต่อ remote ชนิด <code>google photos</code> ใน <code>rclone.conf</code> โดยใช้ Google Client ID และ Client Secret ส่วนตัวที่บันทึกไว้ด้านบนโดยอัตโนมัติ
            </div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              <input type="text" id="googlePhotosRemoteName" value="google_photos" placeholder="ชื่อบัญชี เช่น google_photos" style="flex:1;min-width:160px;">
              <button id="btnConnectGooglePhotosRclone" type="button" class="btn btn-primary" style="padding:9px 12px;font-size:0.76rem;white-space:nowrap;" onclick="connectGooglePhotosRclone()">☁️ เชื่อมต่อ Google Photos (rclone OAuth)</button>
            </div>
          </div>
        </div>

        <div id="cloudIcloudFields" style="display:none;margin-top:8px;">
          <div class="btn-row" style="margin-top:0;">
            <div class="field" style="margin-top:0;">
              <label>Apple ID (อีเมล)</label>
              <input type="text" id="cloudAppleId" placeholder="name@icloud.com">
            </div>
            <div class="field" style="margin-top:0;">
              <label>รหัสผ่าน / App-Specific Password</label>
              <input type="password" id="cloudApplePass" placeholder="••••••••">
            </div>
          </div>
        </div>

        <details id="cloudManualCreds" style="margin-top:8px;background:rgba(15,23,42,0.55);border:1px solid var(--border);border-radius:10px;padding:8px 10px;">
          <summary style="cursor:pointer;font-size:0.74rem;color:#93c5fd;font-weight:600;">🔑 ใส่ OAuth Token / Client Credentials เอง (ไม่บังคับ)</summary>
          <div class="field" style="margin-top:6px;">
            <label>rclone OAuth Token JSON (ถ้าคัดลอกจากเครื่องอื่น)</label>
            <input type="text" id="cloudTokenJson" placeholder='{"access_token":"..."}'>
          </div>
        </details>

        <div id="cloudOauthBanner" style="display:none;margin-top:8px;background:rgba(59,130,246,0.14);border:1px solid rgba(59,130,246,0.45);border-radius:10px;padding:9px 11px;">
          <div id="cloudOauthMsg" style="font-size:0.76rem;color:#bfdbfe;margin-bottom:6px;"></div>
          <a id="cloudOauthLink" class="btn btn-primary" style="display:none;text-decoration:none;padding:7px 12px;font-size:0.76rem;" href="#" target="_blank" rel="noopener">🌐 เปิดหน้าล็อกอิน OAuth</a>
        </div>

        <button class="btn btn-primary" style="width:100%;margin-top:10px;" id="btnConnectCloud" onclick="connectCloudRemote()">☁️ เชื่อมต่อบัญชีคลาวด์นี้</button>
        <div id="cloudRcloneNotes" style="font-size:0.72rem;color:var(--muted);margin-top:7px;line-height:1.45;">
          • ค้นหาทุกรูปภาพในทุกโฟลเดอร์ย่อยอัตโนมัติ (JPG, PNG, WebP, GIF, HEIC, AVIF, JXL, RAW/CR2/CR3/NEF/ARW/DNG ฯลฯ) และข้ามไฟล์วิดีโอทุกสกุล<br>
          • เมื่อกด <strong>ย้ายลงถังขยะ / ลบถาวร</strong> ในหน้า Gallery ระบบจะซิงก์ย้ายหรือลบไฟล์จริงบนคลาวด์ให้ด้วยทันที
        </div>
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
        <div style="font-weight:700;font-size:0.95rem;" data-i18n="trash_title">🗑 30-Day Trash</div>
        <div style="font-size:0.76rem;color:var(--muted);margin-top:2px;" id="trashSummaryTxt" data-i18n="trash_empty_short">Empty</div>
        <div style="font-size:0.74rem;color:#34d399;font-weight:700;margin-top:3px;" id="trashStorageSavedHint">💾 ประหยัดพื้นที่ได้เพิ่มจากรูปเบลอ/ซ้ำ: 0 B</div>
      </div>
      <button class="btn btn-danger" style="padding:9px 13px;font-size:0.78rem;" id="btnEmptyTrash" onclick="emptyTrash()" data-i18n="trash_empty_btn">Empty Trash</button>
    </div>
    <div id="trashList"></div>
  </section>

  <!-- VIEW 4: HISTORY -->
  <section class="view" id="view-history">
    <div class="card">
      <div style="display:flex;gap:8px;align-items:center;">
        <input type="search" id="histSearch" placeholder="🔍 Search folder or filename..." data-i18n-placeholder="hist_search_ph" oninput="onHistSearchInput()" onkeydown="if(event.key==='Enter'){loadHistory();}" style="flex:1;">
        <button class="btn btn-primary" style="width:auto;padding:10px 14px;font-size:0.76rem;white-space:nowrap;" onclick="loadHistory()">🔍 ค้นหา</button>
        <button class="btn btn-danger" style="padding:10px 12px;font-size:0.76rem;white-space:nowrap;" onclick="clearAllHistory()" data-i18n="hist_clear_all">🗑 Clear All</button>
      </div>
    </div>
    <div id="historyList" class="history-grid"></div>
  </section>

  <!-- VIEW 6: COLLECTIONS (Google Photos Vibrant Collections Hub) -->
  <section class="view" id="view-collections">
    <div class="card" style="background:linear-gradient(135deg,rgba(124,58,237,0.16),rgba(236,72,153,0.12));border-color:rgba(236,72,153,0.34);">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <div>
          <div style="font-size:1.06rem;font-weight:800;" data-i18n="col_hub_title">📚 คอลเล็กชัน &amp; อัลบั้มอัจฉริยะ (Collections)</div>
          <div style="font-size:0.78rem;color:var(--muted);margin-top:3px;" data-i18n="col_hub_sub">จัดหมวดหมู่ตามที่ปักหมุด อุปกรณ์ สถานที่ อัลบั้ม ผู้คน และเอกสาร สไตล์ Google Photos</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn btn-primary" id="btnRefreshColIndex" style="width:auto;padding:6px 12px;font-size:0.76rem;border-radius:999px;" onclick="refreshCollectionsIndex()" data-i18n="col_refresh_idx_btn">⚡ รีเฟรชดัชนี (People &amp; Places)</button>
          <button type="button" class="btn btn-soft" style="padding:6px 12px;font-size:0.76rem;border-radius:999px;" onclick="loadCollectionsView()" data-i18n="col_refresh_btn">🔄 รีเฟรชคอลเล็กชัน</button>
        </div>
      </div>
    </div>

    <div class="collections-grid" id="collectionsGrid">
      <div class="collection-tile" onclick="openCollectionCategory('pinned')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#2563EB,#38BDF8);">📌</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_pinned_title">ที่ปักหมุด (Pinned)</div>
          <div class="collection-tile-sub" id="colSubPinned" data-i18n="col_pinned_sub">Best Picks &amp; โฟลเดอร์โปรด</div>
        </div>
      </div>
      <div class="collection-tile" onclick="openCollectionCategory('on_device')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#6366F1,#38BDF8);">📱</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_ondevice_title">บนอุปกรณ์นี้ (On this device)</div>
          <div class="collection-tile-sub" id="colSubOnDevice" data-i18n="col_ondevice_sub">โฟลเดอร์รูปในเครื่อง &amp; USB</div>
        </div>
      </div>
      <div class="collection-tile" onclick="openCollectionCategory('places')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#10B981,#06B6D4);">📍</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_places_title">สถานที่ (Places)</div>
          <div class="collection-tile-sub" id="colSubPlaces" data-i18n="col_places_sub">จัดตามพิกัด GPS &amp; ทริป</div>
        </div>
      </div>
      <div class="collection-tile" onclick="openCollectionCategory('albums')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#7C3AED,#EC4899);">📚</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_albums_title">อัลบั้ม (Albums)</div>
          <div class="collection-tile-sub" id="colSubAlbums" data-i18n="col_albums_sub">ชุดภาพ &amp; เซสชันที่จัดแล้ว</div>
        </div>
      </div>
      <div class="collection-tile" onclick="openCollectionCategory('people_pets')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#F43F5E,#FB7185);">👥</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_people_title">ผู้คนและสัตว์เลี้ยง (People &amp; Pets)</div>
          <div class="collection-tile-sub" id="colSubPeople" data-i18n="col_people_sub">ใบหน้าบุคคล &amp; ครอบครัว</div>
        </div>
      </div>
      <div class="collection-tile" onclick="openCollectionCategory('documents')">
        <div class="collection-tile-accent" style="background:linear-gradient(135deg,#F59E0B,#EF4444);">📄</div>
        <div>
          <div class="collection-tile-title" data-i18n="col_docs_title">เอกสาร (Documents)</div>
          <div class="collection-tile-sub" id="colSubDocs" data-i18n="col_docs_sub">สกรีนช็อต สลิป &amp; เอกสาร</div>
        </div>
      </div>
    </div>

    <!-- Utility Shortcuts inside Collections (Connect / Cloud, 30-Day Trash, Scan History) -->
    <div class="btn-row" style="margin-bottom:14px;">
      <button type="button" class="btn btn-soft" style="border-radius:18px;padding:12px;" onclick="switchView('connect')" data-i18n="col_sc_connect">🔗 เชื่อมต่อคลาวด์ / Wi-Fi / USB</button>
      <button type="button" class="btn btn-soft" style="border-radius:18px;padding:12px;border-color:rgba(251,113,133,0.38);" onclick="switchView('trash')" data-i18n="col_sc_trash">🗑️ ถังขยะ 30 วัน &amp; รูปเบลอ</button>
      <button type="button" class="btn btn-soft" style="border-radius:18px;padding:12px;" onclick="switchView('history')" data-i18n="col_sc_history">🕒 ประวัติการสแกนทั้งหมด</button>
    </div>

    <div class="card" id="collectionDetailPanel" style="display:none;">
      <div class="card-title">
        <span id="collectionDetailTitle" data-i18n="col_detail_title">📚 รายการในคอลเล็กชัน</span>
        <button type="button" class="btn btn-soft" style="padding:4px 10px;font-size:0.74rem;" onclick="document.getElementById('collectionDetailPanel').style.display='none'" data-i18n="col_detail_close">✕ ปิด</button>
      </div>
      <div id="collectionDetailBody"></div>
    </div>
  </section>
</main>

<!-- Sticky Gallery Action Sheet -->
<div class="sticky-action" id="galActionBar">
  <div class="sticky-top">
    <span id="selSummary">0 selected</span>
    <span id="selBytes">0 B</span>
  </div>
  <div class="btn-row" style="margin-top:0;">
    <button id="btnGalTrash" class="btn btn-amber" style="padding:10px;font-size:0.82rem;" onclick="doGalAction('trash')" data-i18n="gal_to_trash">🗑 Move to 30-Day Trash</button>
    <button id="btnGalDelete" class="btn btn-danger" style="padding:10px;font-size:0.82rem;" onclick="doGalAction('delete')" data-i18n="gal_del_perm">❌ Delete Permanently</button>
  </div>
  <button id="btnIosDelete" class="btn btn-primary" style="display:none;width:100%;margin-top:8px;padding:10px;font-size:0.82rem;background:linear-gradient(135deg,#0ea5e9,#6366f1);" onclick="openIosDeleteModal()" data-i18n="gal_ios_del">🍎 Delete from iPhone Library (Shortcuts)</button>
</div>

<!-- Floating Pill Bottom Navigation (Mobile) / Left Studio Rail (Desktop) -->
<nav class="bottom-nav" id="mainBottomNav">
  <div class="sidebar-brand">
    <div class="brand-icon" style="background:none;padding:0;overflow:hidden;">
      <svg viewBox="0 0 128 128" width="40" height="40" aria-hidden="true">
        <rect width="128" height="128" rx="30" fill="#0F172A"/>
        <path d="M64 16 C82 16 96 30 96 48 C96 58 88 64 76 64 L64 64 L64 28 Z" fill="url(#tbP1)"/>
        <path d="M112 64 C112 82 98 96 80 96 C70 96 64 88 64 76 L64 64 L100 64 Z" fill="url(#tbP2)"/>
        <path d="M64 112 C46 112 32 98 32 80 C32 70 40 64 52 64 L64 64 L64 100 Z" fill="url(#tbP3)"/>
        <path d="M16 64 C16 46 30 32 48 32 C58 32 64 40 64 52 L64 64 L28 64 Z" fill="url(#tbP4)"/>
        <circle cx="64" cy="64" r="18" fill="#0F172A" opacity="0.8"/>
        <path d="M64 43 L68.8 59.2 L85 64 L68.8 68.8 L64 85 L59.2 68.8 L43 64 L59.2 59.2 Z" fill="#FFFFFF"/>
      </svg>
    </div>
    <div class="brand-text">
      <div class="brand-title">PhotoOrganizerAI</div>
      <div class="brand-sub" id="sidebarVersionSub">__APP_EDITION__ • v__APP_VERSION__</div>
    </div>
  </div>

  <!-- 1. รูปภาพ (Photos) — Custom Sky-Blue Layered Mountain SVG -->
  <button class="nav-btn" data-view="gallery" onclick="switchView('gallery')">
    <span class="ico" style="display:inline-flex;align-items:center;justify-content:center;">
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <defs><linearGradient id="navPhotoGrad" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#2563EB"/><stop offset="100%" stop-color="#38BDF8"/></linearGradient></defs>
        <rect x="3" y="4" width="18" height="16" rx="4.5" fill="url(#navPhotoGrad)" opacity="0.22" stroke="url(#navPhotoGrad)" stroke-width="1.8"/>
        <circle cx="8.5" cy="9.2" r="2" fill="#38BDF8"/>
        <path d="M4.5 18L9.5 12.5L13.2 16L16.2 13L19.5 18H4.5Z" fill="url(#navPhotoGrad)"/>
      </svg>
    </span>
    <span data-i18n="nav_gallery">รูปภาพ</span>
  </button>

  <!-- 2. คอลเล็กชัน (Collections) — Custom Violet-Pink Stacked Albums SVG -->
  <button class="nav-btn" data-view="collections" onclick="switchView('collections')">
    <span class="ico" style="display:inline-flex;align-items:center;justify-content:center;">
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <defs><linearGradient id="navColGrad" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#7C3AED"/><stop offset="100%" stop-color="#EC4899"/></linearGradient></defs>
        <path d="M6 4.5H18C19.1 4.5 20 5.4 20 6.5V7.5H4V6.5C4 5.4 4.9 4.5 6 4.5Z" fill="#EC4899" opacity="0.65"/>
        <rect x="3" y="8.5" width="18" height="11.5" rx="3.5" fill="url(#navColGrad)"/>
        <path d="M8 14.2H16" stroke="#FFFFFF" stroke-width="1.9" stroke-linecap="round"/>
      </svg>
    </span>
    <span data-i18n="nav_collections">คอลเล็กชัน</span>
  </button>

  <!-- 3. สแกน / จัดการ (Organize/AI) — Custom Amber-Gold AI Sparkle Wand SVG -->
  <button class="nav-btn active" data-view="scan" onclick="switchView('scan')">
    <span class="ico" style="display:inline-flex;align-items:center;justify-content:center;">
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <defs><linearGradient id="navAiGrad" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F59E0B"/><stop offset="100%" stop-color="#EF4444"/></linearGradient></defs>
        <path d="M12 2.5L14.3 8.7L20.5 11L14.3 13.3L12 19.5L9.7 13.3L3.5 11L9.7 8.7L12 2.5Z" fill="url(#navAiGrad)"/>
        <circle cx="19" cy="4.8" r="1.7" fill="#FBBF24"/>
        <circle cx="5.2" cy="18.5" r="1.4" fill="#FB923C"/>
      </svg>
    </span>
    <span data-i18n="nav_scan">สแกน / AI</span>
  </button>

  <!-- Desktop Rail Extras (also accessible via Quick Menu & Collections on Mobile) -->
  <button class="nav-btn nav-desktop-extra" data-view="connect" onclick="switchView('connect')"><span class="ico">🔗</span><span data-i18n="nav_connect">Connect</span></button>
  <button class="nav-btn nav-desktop-extra" data-view="trash" onclick="switchView('trash')">
    <span class="ico">🗑</span><span data-i18n="nav_trash">Trash</span>
    <span class="nav-badge" id="trashNavBadge">0</span>
  </button>
  <button class="nav-btn nav-desktop-extra" data-view="history" onclick="switchView('history')"><span class="ico">🕘</span><span data-i18n="nav_history">History</span></button>
  <div class="sidebar-footer">
    <div data-i18n="kbd_hint">⌨️ Viewer keys: ← / → Next • Space Select • Esc Close</div>
  </div>
</nav>

<!-- 4. Prominent Separated Circular Bottom-Right Search / AI Assistant Button -->
<button type="button" class="floating-assistant-orb" id="btnNavAssistantOrb" onclick="focusTopSearchOrAssistant()" title="เลขา AI / ค้นหาอัจฉริยะ (Search &amp; AI Assistant)" aria-label="Search and AI Assistant">
  <svg width="26" height="26" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <circle cx="10.5" cy="10.5" r="6.5" stroke="#FFFFFF" stroke-width="2.3"/>
    <path d="M15.5 15.5L20.5 20.5" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round"/>
    <path d="M18.2 3L19 5.2L21.2 6L19 6.8L18.2 9L17.4 6.8L15.2 6L17.4 5.2Z" fill="#FDE68A"/>
  </svg>
</button>

<!-- Interactive Multilingual Visual User Guide Modal Drawer (hidden by default) -->
<div class="modal" id="guideModal" aria-hidden="true">
  <div class="guide-shell">
    <div class="guide-head">
      <div class="guide-head-title-wrap">
        <div style="font-weight:800;font-size:0.96rem;color:var(--text);line-height:1.25;" id="guideModalTitle">📖 คู่มือการใช้งาน PhotoOrganizerAI</div>
        <div style="font-size:0.7rem;color:var(--muted);margin-top:2px;line-height:1.3;" id="guideModalSub">คู่มือแบบภาพประกอบครบทุกขั้นตอน • รองรับทุกภาษา • บันทึก PDF และค้นหาด้วย AI</div>
      </div>
      <div class="guide-head-actions">
        <button type="button" class="quick-nav-trigger" id="btnGuideQuickNavMenu" onclick="toggleQuickNavMenu()" aria-expanded="false" aria-controls="quickNavDrawer" title="เมนูนำทางด่วน (Quick Menu)">
          <span>☰</span><span class="qnav-btn-txt">เมนูหน้าหลัก</span><span class="qnav-caret">▾</span>
        </button>
        <button type="button" class="btn btn-primary" id="btnGuideBackHome" style="width:auto;padding:6px 11px;font-size:0.75rem;white-space:nowrap;" onclick="goHomeFromGuide()">← กลับหน้าแรก (Scan)</button>
        <div class="font-zoom-group" id="guideFontZoomGroup" role="group" aria-label="Font Size">
          <button type="button" class="font-zoom-btn" id="btnGuideFontDec" onclick="stepFontScale(-1)" title="Decrease text size (A-)" aria-label="Decrease text size">A-</button>
          <button type="button" class="font-zoom-val" id="btnGuideFontReset" onclick="resetFontScale()" title="Tap to reset text size to 100%" aria-label="Reset text size to 100%">100%</button>
          <button type="button" class="font-zoom-btn" id="btnGuideFontInc" onclick="stepFontScale(1)" title="Increase text size (A+)" aria-label="Increase text size">A+</button>
        </div>
        <select id="guideLangSelect" onchange="setLanguage(this.value)" style="width:auto;background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:10px;padding:0.34rem 0.5rem;font-size:0.74rem;font-weight:600;outline:none;">
          <option value="en">🇺🇸 English</option>
          <option value="th">🇹🇭 ภาษาไทย</option>
          <option value="zh">🇨🇳 中文</option>
          <option value="ja">🇯🇵 日本語</option>
          <option value="ko">🇰🇷 한국어</option>
          <option value="es">🇪🇸 Español</option>
          <option value="fr">🇫🇷 Français</option>
          <option value="de">🇩🇪 Deutsch</option>
        </select>
        <button class="btn btn-amber" id="btnGuideExportPdf" style="padding:6px 10px;font-size:0.74rem;white-space:nowrap;" onclick="exportGuidePdf()">📄 บันทึกเป็น PDF / พิมพ์คู่มือ</button>
        <button class="btn btn-soft" id="btnGuideClose" style="padding:6px 10px;font-size:0.76rem;" onclick="closeUserGuide()">✕</button>
      </div>
    </div>

    <div class="guide-body" id="guideBody">
      <div class="guide-toc" id="guideTocBar"></div>
      <div id="guideSectionsWrap" style="display:flex;flex-direction:column;gap:14px;"></div>
      <div class="guide-wishlist-box" id="guideWishlistBox">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <strong style="font-size:0.82rem;color:#93c5fd;" id="guideWishlistTitle">📝 รายการคำขอฟีเจอร์ที่จดบันทึกไว้ (Feature Wishlist)</strong>
          <button type="button" class="btn btn-soft" style="padding:4px 9px;font-size:0.7rem;" onclick="loadFeatureWishlist()">🔄</button>
        </div>
        <div id="guideWishlistList" style="margin-top:6px;font-size:0.76rem;color:var(--muted);"></div>
      </div>
      <div class="guide-print-footer" id="guidePrintFooter">PhotoOrganizerAI — คู่มือการใช้งานฉบับสมบูรณ์ (พร้อมภาพประกอบ)</div>
    </div>
  </div>
</div>

<!-- Multilingual Multi-Platform Install Wizard & Update Modal (Outside main/sidebar, centered) -->
<div class="modal update-modal-overlay" id="installModal" onclick="if(event.target===this)closeInstallModal()">
  <div class="update-modal-box">
    <div class="modal-head">
      <div style="font-weight:700;font-size:0.95rem;" id="instModalTitle">📲 Install PhotoOrganizerAI on Any Device</div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeInstallModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:14px;width:100%;">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px;">
        <span style="font-size:0.8rem;color:var(--muted);" id="instLangLbl">🌐 Language</span>
        <select id="instLangSelect" onchange="setLanguage(this.value)" style="background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:10px;padding:7px 10px;font-size:0.82rem;font-weight:600;width:auto;">
          <option value="en">🇺🇸 English</option>
          <option value="th">🇹🇭 ภาษาไทย (Thai)</option>
          <option value="zh">🇨🇳 简体中文 (Chinese)</option>
          <option value="ja">🇯🇵 日本語 (Japanese)</option>
          <option value="ko">🇰🇷 한국어 (Korean)</option>
          <option value="es">🇪🇸 Español (Spanish)</option>
          <option value="fr">🇫🇷 Français (French)</option>
          <option value="de">🇩🇪 Deutsch (German)</option>
        </select>
      </div>

      <div class="chips" id="instPlatformTabs" style="margin-bottom:12px;">
        <button class="chip active" data-plat="update" onclick="selectInstallPlatform('update')" data-i18n="tab_update">🔄 App Update (Auto/Manual)</button>
        <button class="chip" data-plat="android" onclick="selectInstallPlatform('android')">🤖 Android (.apk)</button>
        <button class="chip" data-plat="ios" onclick="selectInstallPlatform('ios')">🍎 iPhone / iPad</button>
        <button class="chip" data-plat="mac" onclick="selectInstallPlatform('mac')">💻 macOS</button>
        <button class="chip" data-plat="win" onclick="selectInstallPlatform('win')">🖥 Windows</button>
      </div>

      <div class="card" id="instPlatformCard" style="margin-bottom:10px;"></div>
    </div>
    <div class="modal-foot">
      <span style="font-size:0.75rem;color:var(--muted);" id="instFooterVer">v__APP_VERSION__ • Universal Multi-Platform</span>
      <button class="btn btn-primary" style="width:auto;padding:9px 18px;" onclick="closeInstallModal()" id="instCloseBtn">Close</button>
    </div>
  </div>
</div>

<!-- Startup Update Available Alert Modal (Outside main/sidebar, centered) -->
<div class="modal update-modal-overlay" id="updateAlertModal" onclick="if(event.target===this)closeUpdateAlertModal()">
  <div class="update-modal-box">
    <div class="modal-head">
      <div style="font-weight:800;font-size:1rem;" data-i18n="upd_modal_title">🎉 New Version Available!</div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeUpdateAlertModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:18px;">
      <div style="display:flex;align-items:center;justify-content:center;gap:12px;margin-bottom:14px;background:rgba(34,197,94,0.12);border:1px solid rgba(34,197,94,0.38);border-radius:14px;padding:12px;">
        <span style="font-size:0.86rem;color:var(--muted);"><span data-i18n="upd_current">Current</span> <strong id="updAlertCurVer" style="color:var(--text);">v__APP_VERSION__</strong></span>
        <span style="font-size:1.1rem;color:#22c55e;">→</span>
        <span style="font-size:0.95rem;color:#22c55e;font-weight:800;" id="updAlertNewVer">v__APP_VERSION__</span>
      </div>
      <div style="font-size:0.82rem;color:var(--text-soft);line-height:1.55;background:var(--input-bg);border:1px solid var(--border);border-radius:12px;padding:12px;white-space:pre-line;max-height:160px;overflow:auto;" id="updAlertNotes"></div>
      <div id="updAlertReinstallBox" style="display:none;margin-top:12px;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.55);border-radius:12px;padding:12px;">
        <div style="font-weight:800;font-size:0.84rem;color:#fcd34d;margin-bottom:6px;">⚠️ สำคัญ: ต้องถอนการติดตั้งเวอร์ชันเก่าออก 1 ครั้งก่อนติดตั้งใหม่</div>
        <div style="font-size:0.78rem;color:#fef3c7;line-height:1.5;margin-bottom:8px;">
          1. กด <strong>ดาวน์โหลดไฟล์ APK ก่อน</strong> (ไฟล์จะถูกเก็บไว้ในโฟลเดอร์ Download)<br>
          2. กดถอนการติดตั้งแอปเวอร์ชันเก่าออก <strong>1 ครั้ง</strong> เพื่อป้องกันข้อความ "แพ็กเกจขัดแย้งกับแพ็กเกจที่มีอยู่"<br>
          3. เปิดไฟล์ APK ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่ (หลังจากนี้จะอัปเดตทับได้ทันที)
        </div>
        <div id="updAlertReinstallNotice" style="font-size:0.74rem;color:#fde68a;line-height:1.45;white-space:pre-line;background:rgba(0,0,0,0.22);border-radius:8px;padding:8px;"></div>
        <button class="btn btn-amber" id="btnUpdAlertAppInfo" style="display:none;width:100%;margin-top:10px;padding:9px 12px;font-size:0.8rem;" onclick="openAndroidAppInfo()">⚙ เปิด App Info เพื่อถอนการติดตั้งตัวเก่า</button>
      </div>
      <div id="updAlertOsGuideBox" style="display:none;margin-top:12px;background:rgba(59,130,246,0.12);border:1px solid rgba(96,165,250,0.45);border-radius:12px;padding:12px;">
        <div id="updAlertOsGuideTitle" style="font-weight:800;font-size:0.84rem;color:#93c5fd;margin-bottom:6px;"></div>
        <div id="updAlertOsGuideBody" style="font-size:0.78rem;color:#dbeafe;line-height:1.58;"></div>
      </div>
      <div id="updAlertWindowsBox" style="display:none;margin-top:12px;background:rgba(59,130,246,0.12);border:1px solid rgba(96,165,250,0.45);border-radius:12px;padding:12px;">
        <div style="font-weight:800;font-size:0.84rem;color:#93c5fd;margin-bottom:6px;">🖥 โหมดอัปเดตฝั่ง Windows / PC (ไม่ต้องดาวน์โหลด .apk และไม่ต้องใช้ git.exe)</div>
        <div style="font-size:0.77rem;color:#dbeafe;line-height:1.55;">
          กดปุ่มด้านล่างเพื่อดึงซอร์สโค้ดล่าสุดจาก <strong>GitHub (branch main)</strong> มาเขียนทับไฟล์โปรเจกต์โดยตรง จากนั้นสามารถรันสคริปต์เพื่อบิลด์ไฟล์ <code>.exe</code> ใหม่ได้ทันที:
        </div>
        <div style="margin-top:8px;background:rgba(0,0,0,0.28);border-radius:8px;padding:8px 10px;font-family:monospace;font-size:0.74rem;color:#a7f3d0;line-height:1.55;">
          • Windows 64-bit Full AI: <strong>build_win64.bat</strong><br>
          • Windows 32-bit Lite: <strong>build_win32.bat</strong><br>
          • รีสตาร์ทเว็บแอป: <strong>Start_PhotoOrganizerAI_Windows.bat</strong>
        </div>
        <div id="updAlertWindowsResult" style="display:none;margin-top:10px;font-size:0.76rem;line-height:1.5;border-radius:8px;padding:9px 10px;background:rgba(16,185,129,0.14);border:1px solid rgba(52,211,153,0.45);color:#d1fae5;white-space:pre-line;"></div>
      </div>
      <div style="font-size:0.76rem;color:var(--muted);margin-top:10px;line-height:1.45;" data-i18n="upd_recommend">
        Updating is recommended to receive the latest bug fixes and features.
      </div>
    </div>
    <div class="modal-foot" style="justify-content:space-between;">
      <button class="btn btn-soft" onclick="closeUpdateAlertModal()" data-i18n="upd_later">Later</button>
      <div style="display:flex;gap:8px;">
        <button class="btn btn-soft" onclick="closeUpdateAlertModal();openInstallModal('update');" data-i18n="upd_settings">⚙ Settings</button>
        <button class="btn btn-green" id="btnUpdAlertNow" onclick="onUpdateAlertPrimaryClick()" data-i18n="upd_now_btn">⬇ Update Now</button>
      </div>
    </div>
  </div>
</div>

<!-- Remote PIN Unlock Modal (shown only to remote PC/Mac/iPhone/iPad browsers) -->
<div class="modal" id="pinModal">
  <div class="modal-head">
    <div style="font-weight:700;font-size:0.95rem;">🔐 Enter Connection PIN</div>
  </div>
  <div class="modal-body" style="display:block;padding:24px 18px;max-width:420px;margin:0 auto;width:100%;">
    <div style="font-size:0.86rem;color:#cbd5e1;margin-bottom:14px;line-height:1.5;">
      Enter the 6-digit PIN shown in the <strong>"🔗 Connect"</strong> tab to upload photos or control PhotoOrganizerAI from this device.
    </div>
    <input type="text" id="remotePinInput" inputmode="numeric" maxlength="6" placeholder="000000" style="text-align:center;font-size:1.4rem;letter-spacing:0.3em;">
    <button class="btn btn-primary" style="margin-top:14px;" onclick="submitRemotePin()">Unlock Connection</button>
    <div id="pinErrTxt" style="color:#f87171;font-size:0.8rem;margin-top:10px;text-align:center;"></div>
  </div>
</div>

<!-- Lightbox Zoom Modal -->
<div class="modal" id="zoomModal">
  <div class="modal-head">
    <div style="min-width:0;padding-right:10px;">
      <div style="font-weight:700;font-size:0.9rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" id="zoomTitle"></div>
      <div style="font-size:0.74rem;color:var(--muted);" id="zoomSub"></div>
      <div id="zoomScoreBreakdown" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;font-size:0.72rem;"></div>
    </div>
    <button type="button" id="btnZoomClose" class="btn btn-soft" style="padding:8px 14px;font-weight:700;flex-shrink:0;background:rgba(239,68,68,0.22);border:1px solid rgba(248,113,113,0.55);color:#fecaca;" onclick="closeZoom()" data-i18n="zoom_close">✕ Close</button>
  </div>
  <div class="modal-body" onclick="if(event.target===this)closeZoom()">
    <img id="zoomImg" alt="">
    <div class="split-zoom-wrap" id="splitZoomWrap">
      <div class="split-pane" id="splitPaneA">
        <div class="split-pane-head">
          <span id="splitLblA" style="font-weight:700;color:#7dd3fc;">ภาพซ้าย</span>
          <select id="splitSelA" onchange="onSplitSelectChange('A', this.value)"></select>
        </div>
        <div class="split-pane-viewport"><img id="splitImgA" alt=""></div>
      </div>
      <div class="split-pane" id="splitPaneB">
        <div class="split-pane-head">
          <span id="splitLblB" style="font-weight:700;color:#fde68a;">ภาพขวา</span>
          <select id="splitSelB" onchange="onSplitSelectChange('B', this.value)"></select>
        </div>
        <div class="split-pane-viewport"><img id="splitImgB" alt=""></div>
      </div>
    </div>
  </div>
  <div id="splitZoomControls" style="display:none;justify-content:center;align-items:center;gap:8px;padding:6px 12px;background:rgba(15,23,42,0.85);font-size:0.76rem;flex-wrap:wrap;">
    <span>🔍 ซูมพร้อมกัน:</span>
    <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;" onclick="setSplitZoomScale(1)">1x</button>
    <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;" onclick="setSplitZoomScale(2)">2x</button>
    <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;" onclick="setSplitZoomScale(3)">3x</button>
    <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;" onclick="setSplitZoomScale(4)">4x</button>
    <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;" onclick="resetSplitZoom()">รีเซ็ตตำแหน่ง</button>
    <span id="splitScaleBadge" style="color:#38bdf8;font-weight:700;">1.0x</span>
  </div>
  <div class="modal-foot">
    <button class="btn btn-soft" style="padding:10px 12px;" onclick="stepZoom(-1)">◀</button>
    <button class="btn btn-soft" id="btnSplitZoomToggle" style="padding:10px 12px;font-size:0.82rem;" onclick="toggleSplitZoom()">🪟 เทียบคู่ภาพ</button>
    <button class="btn btn-amber" style="padding:10px 12px;font-size:0.82rem;" id="zoomToggleBtn" onclick="toggleZoomCheck()" data-i18n="zoom_select">Select</button>
    <button class="btn btn-soft" style="padding:10px 12px;font-size:0.82rem;" onclick="downloadZoomPhoto()" data-i18n="zoom_save">⬇ Save</button>
    <button class="btn btn-soft" style="padding:10px 12px;" onclick="stepZoom(1)">▶</button>
  </div>
</div>

<!-- Swipe Culling Mode Modal -->
<div class="modal" id="swipeCullModal">
  <div class="modal-head">
    <div style="min-width:0;padding-right:10px;">
      <div style="font-weight:700;font-size:0.94rem;" id="swipeTitle">👆 ปัดซ้าย–ขวาคัดรูปเร็ว</div>
      <div style="font-size:0.74rem;color:var(--muted);" id="swipeSub">ลากหรือกดลูกศร: ขวา = เก็บไว้ • ซ้าย = ย้ายถังขยะ • Z = ย้อนกลับ</div>
    </div>
    <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeSwipeMode()">✕ ปิด</button>
  </div>
  <div class="swipe-stage" id="swipeStage">
    <div class="swipe-card" id="swipeCard">
      <div class="swipe-stamp keep" id="swipeStampKeep">เก็บไว้ ✓</div>
      <div class="swipe-stamp trash" id="swipeStampTrash">ถังขยะ 🗑</div>
      <img id="swipeImg" alt="">
    </div>
  </div>
  <div class="modal-foot" style="justify-content:center;gap:12px;">
    <button class="btn btn-danger" style="padding:11px 16px;font-size:0.84rem;" onclick="swipeAction('trash')">← ย้ายถังขยะ</button>
    <button class="btn btn-soft" id="btnSwipeUndo" style="padding:11px 14px;font-size:0.84rem;" onclick="swipeUndo()">↩ ย้อนกลับ (Z)</button>
    <button class="btn btn-primary" style="width:auto;padding:11px 18px;font-size:0.84rem;" onclick="swipeAction('keep')">เก็บไว้ →</button>
  </div>
</div>

<!-- Action Preview Summary & Safety Confirmation Modal (Trash / Permanent Delete / Finalize) -->
<div class="modal" id="actionPreviewModal">
  <div class="browser-shell" style="max-width:560px;">
    <div class="modal-head">
      <div style="min-width:0;padding-right:10px;">
        <div style="font-weight:700;font-size:0.98rem;" id="apModalTitle">📋 สรุปรายการก่อนดำเนินการ</div>
        <div style="font-size:0.75rem;color:var(--muted);margin-top:2px;" id="apModalSubtitle">ตรวจสอบรายการและสิทธิ์การเข้าถึงก่อนย้าย/ลบไฟล์จริง</div>
      </div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeActionPreviewModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:14px 16px;max-height:66vh;overflow-y:auto;">
      <div id="apSafetyBadge" style="border-radius:10px;padding:10px 12px;font-size:0.8rem;line-height:1.45;margin-bottom:12px;"></div>
      <div id="apStatsGrid" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:12px;"></div>
      <div id="apWarnBox" style="display:none;background:rgba(245,158,11,0.14);border:1px solid rgba(251,191,36,0.5);border-radius:10px;padding:10px 12px;font-size:0.78rem;color:#fde68a;margin-bottom:12px;line-height:1.45;"></div>
      <div style="font-size:0.76rem;color:var(--muted);font-weight:700;margin-bottom:6px;" id="apSampleTitle">📄 ตัวอย่างรายการที่จะดำเนินการ</div>
      <div id="apSampleList" style="display:flex;flex-direction:column;gap:5px;font-size:0.78rem;"></div>
    </div>
    <div class="modal-foot" style="justify-content:space-between;gap:10px;">
      <button class="btn btn-soft" onclick="closeActionPreviewModal()">ยกเลิก</button>
      <button class="btn btn-primary" id="btnApConfirm" style="width:auto;padding:10px 20px;" onclick="confirmPendingPreviewAction()">✓ ยืนยันดำเนินการ</button>
    </div>
  </div>
</div>

<!-- Floating Undo Action Bar -->
<div id="undoActionBar" style="display:none;position:fixed;left:50%;bottom:74px;transform:translateX(-50%);z-index:9999;background:rgba(15,23,42,0.96);border:1px solid rgba(56,189,248,0.55);color:#f8fafc;border-radius:14px;padding:10px 14px;box-shadow:0 12px 30px rgba(0,0,0,0.45);align-items:center;gap:12px;max-width:92vw;">
  <span id="undoActionText" style="font-size:0.82rem;line-height:1.35;"></span>
  <button class="btn btn-primary" id="btnUndoAction" style="padding:6px 12px;font-size:0.78rem;white-space:nowrap;" onclick="executeUndoLastAction()">↩️ เลิกทำ (Undo)</button>
  <button class="btn btn-soft" style="padding:5px 9px;font-size:0.74rem;" onclick="hideUndoBar()">✕</button>
</div>

<!-- Visual Folder Browser Modal (shows drives, subfolders & live photo thumbnails) -->
<div class="modal" id="browserModal">
  <div class="browser-shell">
    <div class="modal-head">
      <div style="min-width:0;padding-right:10px;">
        <div style="font-weight:700;font-size:0.96rem;" data-i18n="br_title">📂 Select Photo Folder</div>
        <div style="font-size:0.76rem;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px;" id="browserPath"></div>
      </div>
      <button class="btn btn-soft" style="padding:7px 12px;" onclick="closeBrowser()">✕</button>
    </div>
    <div class="browser-bar">
      <button class="btn btn-soft" id="btnBrowserRoot" style="padding:7px 12px;font-size:0.78rem;" onclick="openBrowser('__ROOT__', browserTargetField)" data-i18n="br_this_pc">💻 This PC (All Drives)</button>
      <button class="btn btn-soft" style="padding:7px 12px;font-size:0.78rem;" onclick="browseUp()" data-i18n="br_up">⬆ Up One Level</button>
      <button class="btn btn-soft" id="btnBrowserFullCount" style="padding:7px 12px;font-size:0.78rem;display:none;" onclick="runFullFolderCount()">🔢 นับจำนวนจริงทั้งหมด (Full Count)</button>
      <button class="btn btn-soft" id="btnNativeWinPick" style="padding:7px 12px;font-size:0.78rem;margin-left:auto;" onclick="pickFolderNativeDirect()" data-i18n="br_win_dlg">🖥 Windows Dialog</button>
    </div>
    <div class="modal-body" style="display:block;padding:14px 16px;" id="browserList"></div>
    <div class="modal-foot" style="justify-content:space-between;">
      <button class="btn btn-soft" onclick="closeBrowser()" data-i18n="br_cancel">Cancel</button>
      <button class="btn btn-primary" id="btnPickBrowserOk" style="width:auto;padding:10px 22px;" onclick="pickBrowserFolder()" data-i18n="br_use">✓ Use This Folder</button>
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

<!-- Interactive Finalize & Metadata Folder Split Modal (v1.8.0.88) -->
<div class="modal" id="finalizeOptionsModal" onclick="if(event.target===this)closeFinalizeOptionsModal()">
  <div class="modal-card" style="max-width:560px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <strong style="font-size:1.02rem;color:#86efac;">🧹 เลือกวิธีเก็บงาน / ส่งรูปคืนโฟลเดอร์</strong>
      <button type="button" class="btn btn-soft" style="width:auto;padding:4px 10px;" onclick="closeFinalizeOptionsModal()">✕</button>
    </div>
    <div style="font-size:0.82rem;color:var(--muted);margin-bottom:10px;">
      กรุณาเลือกก่อนดำเนินการ — ระบบจะสรุปจำนวนไฟล์และโฟลเดอร์ปลายทางให้ตรวจสอบก่อนย้าย/คัดลอกจริงทุกครั้ง
    </div>
    <label style="display:flex;align-items:flex-start;gap:8px;padding:10px;border-radius:10px;border:1px solid var(--border);margin-bottom:8px;cursor:pointer;background:var(--surface2);">
      <input type="radio" name="finStrategy" value="return_all" checked onchange="toggleFinalizeSplitOptions()" style="margin-top:3px;">
      <div>
        <div style="font-weight:700;font-size:0.88rem;">1. ส่งคืนโฟลเดอร์เดิมทั้งหมด (พร้อมจัดเรียงไฟล์)</div>
        <div style="font-size:0.76rem;color:var(--muted);">ย้ายไฟล์กลับต้นทางและลบสำเนาซ้ำซ้อนในโฟลเดอร์ Output อย่างปลอดภัย</div>
      </div>
    </label>
    <label style="display:flex;align-items:flex-start;gap:8px;padding:10px;border-radius:10px;border:1px solid var(--border);margin-bottom:8px;cursor:pointer;background:var(--surface2);">
      <input type="radio" name="finStrategy" value="split_new_folder" onchange="toggleFinalizeSplitOptions()" style="margin-top:3px;">
      <div>
        <div style="font-weight:700;font-size:0.88rem;">2. แยกรูปบางกลุ่มออกไปสร้างโฟลเดอร์ใหม่</div>
        <div style="font-size:0.76rem;color:var(--muted);">เลือกกลุ่มผลสแกน หรือแยกตามโครงสร้าง <code>[ปี-เดือน-วัน] / [สถานที่] / [ชื่อบุคคล]</code></div>
      </div>
    </label>
    <div id="finSplitConfigBox" style="display:none;padding:10px 12px;border-radius:10px;border:1px solid rgba(96,165,250,0.35);background:rgba(30,41,59,0.55);margin-bottom:10px;font-size:0.8rem;">
      <div style="font-weight:700;color:#93c5fd;margin-bottom:6px;">เลือกกลุ่มผลสแกนที่จะแยกออก:</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:4px;margin-bottom:8px;">
        <label><input type="checkbox" class="finCatChk" value="1_Best_Picks" checked> ⭐ 1_Best_Picks</label>
        <label><input type="checkbox" class="finCatChk" value="2_Review_Sets"> 📸 2_Review_Sets</label>
        <label><input type="checkbox" class="finCatChk" value="3_Duplicates"> 👯 3_Duplicates</label>
        <label><input type="checkbox" class="finCatChk" value="4_Blurry_or_ClosedEyes"> 🌫 4_Blurry_or_ClosedEyes</label>
      </div>
      <div style="font-weight:700;color:#93c5fd;margin-bottom:6px;">โครงสร้างโฟลเดอร์ย่อยอัตโนมัติ (Metadata):</div>
      <div style="display:flex;flex-direction:column;gap:4px;margin-bottom:8px;">
        <label><input type="checkbox" id="finUseDate" checked> 📅 วัน (EXIF DateTimeOriginal → fallback mtime)</label>
        <label><input type="checkbox" id="finUseLoc"> 📍 สถานที่ (EXIF GPS → แคชใน cache.db / ไม่ระบุสถานที่)</label>
        <label><input type="checkbox" id="finUsePerson"> 👤 บุคคล / หน้าคน (Face Clustering / วิวและสิ่งของ)</label>
      </div>
      <div style="display:flex;gap:12px;margin-bottom:8px;font-size:0.76rem;color:#cbd5e1;">
        <label><input type="radio" name="finFaceMode" value="family_group" checked> หลายคน → กลุ่มครอบครัว</label>
        <label><input type="radio" name="finFaceMode" value="copy_per_person"> หลายคน → Copy แยกทุกชื่อ</label>
      </div>
      <div style="margin-bottom:6px;">
        <div style="font-size:0.76rem;color:var(--muted);margin-bottom:3px;">โฟลเดอร์ปลายทางใหม่ (เว้นว่าง = สร้าง Organized_Export ในโฟลเดอร์ปัจจุบัน):</div>
        <input type="text" id="finTargetFolder" placeholder="เช่น D:\Photos\Trip_Sorted" style="width:100%;padding:7px 10px;border-radius:8px;background:var(--surface2);color:var(--text);border:1px solid var(--border);font-size:0.8rem;">
      </div>
    </div>
    <div id="finPreviewSummaryBox" style="display:none;padding:10px;border-radius:10px;background:rgba(16,185,129,0.12);border:1px solid rgba(52,211,153,0.4);margin-bottom:10px;font-size:0.8rem;">
      <div id="finPreviewMsg" style="font-weight:700;color:#86efac;margin-bottom:6px;"></div>
      <div id="finPreviewConflicts" style="display:none;margin-bottom:8px;padding:8px;border-radius:8px;background:rgba(245,158,11,0.14);border:1px solid rgba(251,191,36,0.45);color:#fde68a;font-size:0.74rem;"></div>
      <div id="finPreviewFolders" style="max-height:160px;overflow:auto;font-size:0.75rem;color:#cbd5e1;"></div>
    </div>
    <div style="display:flex;gap:8px;justify-content:space-between;align-items:center;flex-wrap:wrap;">
      <button type="button" class="btn btn-soft" id="btnFinUndoLast" style="width:auto;display:none;border-color:rgba(56,189,248,0.45);color:#93c5fd;" onclick="undoLastOrganizeFromModal()" data-i18n="fin_undo_last">↩️ ย้อนกลับครั้งล่าสุด (Undo)</button>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-left:auto;">
        <button type="button" class="btn btn-soft" style="width:auto;" onclick="closeFinalizeOptionsModal()">ยกเลิก</button>
        <button type="button" class="btn btn-primary" id="btnFinPreview" style="width:auto;" onclick="previewFinalizeFromModal()">👁️ ดูสรุป Preview</button>
        <button type="button" class="btn btn-amber" id="btnFinConfirm" style="width:auto;display:none;" onclick="confirmFinalizeFromModal()">✅ ยืนยันดำเนินการจริง</button>
      </div>
    </div>
  </div>
</div>

<!-- AI Secretary Personalization Modal (Custom Name + Custom Avatar Upload + Preview + Reset) -->
<div class="modal update-modal-overlay" id="secPersonalizeModal" onclick="if(event.target===this)closeSecPersonalizeModal()" style="z-index:9998;">
  <div class="update-modal-box">
    <div class="modal-head">
      <div style="font-weight:800;font-size:0.98rem;">👩‍💼 ตั้งค่าตัวตนเลขา AI (Personalize AI Secretary)</div>
      <button type="button" class="btn btn-soft" style="padding:6px 11px;" onclick="closeSecPersonalizeModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:18px;">
      <div style="display:flex;flex-direction:column;align-items:center;gap:10px;margin-bottom:16px;">
        <div id="secModalAvatarPreview" style="width:96px;height:96px;border-radius:50%;overflow:hidden;border:3px solid #38BDF8;background:linear-gradient(135deg,#2563EB,#7C3AED);display:flex;align-items:center;justify-content:center;box-shadow:0 10px 26px rgba(37,99,235,0.3);font-size:2.4rem;">👩‍💼</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center;">
          <input type="file" id="secAvatarFileInput" accept="image/jpeg,image/png,image/webp" style="display:none;" onchange="handleSecAvatarFileChange(this)">
          <button type="button" class="btn btn-primary" style="width:auto;padding:8px 14px;font-size:0.78rem;" onclick="document.getElementById('secAvatarFileInput').click()" data-i18n="btn_upload_sec_avatar">📷 อัปโหลดรูป Avatar (JPG / PNG / WebP)</button>
          <button type="button" class="btn btn-soft" style="width:auto;padding:8px 12px;font-size:0.76rem;" onclick="resetSecretaryAvatar()" data-i18n="btn_reset_sec_avatar">↺ คืนค่ารูปเริ่มต้น</button>
        </div>
        <div style="font-size:0.73rem;color:var(--muted);text-align:center;">รูปที่อัปโหลดจะแสดงพร้อมแอนิเมชันวงแหวนและคลื่นเสียงตรงจังหวะคำพูดอัตโนมัติ (บันทึกถาวรใน cache.db)</div>
      </div>

      <div class="field" style="margin-top:0;">
        <label style="font-weight:700;color:var(--text);">✏️ ชื่อเลขา AI ของคุณ</label>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input type="text" id="secModalNameInput" maxlength="28" placeholder="เช่น น้องแก้ว, Mina, Aria..." oninput="AiSecretary.noteUserTyping()" onkeydown="if(event.key==='Enter'){saveSecPersonalizeModal();}" style="flex:1;min-width:160px;">
          <button type="button" class="btn btn-soft" style="width:auto;padding:9px 12px;font-size:0.76rem;" onclick="resetSecretaryNameFromSettings();document.getElementById('secModalNameInput').value='';">↺ ชื่อเริ่มต้น</button>
        </div>
      </div>

      <div style="margin-top:14px;padding:11px 12px;border-radius:14px;background:var(--surface2);border:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <span style="font-size:0.78rem;font-weight:600;">🔊 ทดสอบเสียงพูด + แอนิเมชันปากขยับ (Lip-Sync)</span>
        <button type="button" class="btn btn-green" style="width:auto;padding:7px 13px;font-size:0.76rem;" onclick="testSecretaryLipSync()">▶ ทดสอบเสียงพูดตรงปาก</button>
      </div>
      <div style="margin-top:10px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <label style="display:inline-flex;align-items:center;gap:7px;font-size:0.76rem;color:var(--text);cursor:pointer;margin:0;">
          <input type="checkbox" id="chkSecVoiceMute" onchange="AiSecretary.setMuted(this.checked)" style="width:16px;height:16px;accent-color:#f87171;">
          <span id="lblSecMuteSetting">🔇 ปิดเสียงพูดเลขา AI (ยังแสดงตัวละครและข้อความ)</span>
        </label>
        <button type="button" class="btn btn-soft" id="btnOpenSpeechSettings" style="width:auto;padding:5px 10px;font-size:0.72rem;" onclick="AiSecretary.openSpeechSettings()">⚙️ ตั้งค่าเสียงพูด (TTS)</button>
      </div>
    </div>
    <div class="modal-foot" style="justify-content:space-between;">
      <button type="button" class="btn btn-soft" onclick="closeSecPersonalizeModal()">ปิด</button>
      <button type="button" class="btn btn-primary" style="width:auto;padding:9px 20px;" onclick="saveSecPersonalizeModal()">💾 บันทึกการตั้งค่า</button>
    </div>
  </div>
</div>

<!-- Custom i18n Confirmation Modal for Empty Trash -->
<div class="modal update-modal-overlay" id="trashConfirmModal" onclick="if(event.target===this)_resolveTrashConfirm(false)" style="z-index:9999;">
  <div class="update-modal-box" style="max-width:420px;">
    <div class="modal-head">
      <div style="font-weight:800;font-size:0.96rem;" id="trashConfirmTitle" data-i18n="trash_empty_confirm_title">Empty Trash</div>
      <button type="button" class="btn btn-soft" style="width:auto;padding:4px 10px;" onclick="_resolveTrashConfirm(false)">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:14px 16px;">
      <div id="trashConfirmMsg" style="font-size:0.86rem;line-height:1.5;color:var(--text);" data-i18n="trash_empty_confirm_msg">Permanently empty all items in Trash?</div>
    </div>
    <div class="modal-foot" style="justify-content:flex-end;gap:8px;">
      <button type="button" class="btn btn-soft" onclick="_resolveTrashConfirm(false)" data-i18n="trash_confirm_cancel">Cancel</button>
      <button type="button" class="btn btn-danger" style="width:auto;padding:8px 16px;" onclick="_resolveTrashConfirm(true)" data-i18n="trash_confirm_ok">Empty Trash</button>
    </div>
  </div>
</div>

<!-- Feedback / Bug Report Modal -->
<div class="modal update-modal-overlay" id="feedbackModal" onclick="if(event.target===this)closeFeedbackModal()" style="z-index:9998;">
  <div class="update-modal-box" style="max-width:540px;">
    <div class="modal-head">
      <div style="font-weight:800;font-size:0.98rem;" data-i18n="fb_modal_title">🐛 แจ้งปัญหา / เสนอไอเดีย (Feedback)</div>
      <button type="button" class="btn btn-soft" style="width:auto;padding:4px 10px;" onclick="closeFeedbackModal()">✕</button>
    </div>
    <div class="modal-body" style="display:block;padding:12px 16px;max-height:70vh;overflow-y:auto;">
      <div style="margin-bottom:10px;">
        <label style="font-size:0.76rem;color:var(--muted);display:block;margin-bottom:4px;" data-i18n="fb_category">ประเภท (Category)</label>
        <select id="fbCategory" style="width:100%;padding:8px 10px;border-radius:8px;background:var(--surface2);color:var(--text);border:1px solid var(--border);font-size:0.82rem;">
          <option value="bug" data-i18n="fb_cat_bug">🐞 แจ้งปัญหา / บั๊ก (Bug Report)</option>
          <option value="feature" data-i18n="fb_cat_idea">💡 เสนอไอเดีย / ฟีเจอร์ใหม่ (Feature Idea)</option>
          <option value="other" data-i18n="fb_cat_other">💬 อื่นๆ (Other)</option>
        </select>
      </div>
      <div style="margin-bottom:10px;">
        <label style="font-size:0.76rem;color:var(--muted);display:block;margin-bottom:4px;" data-i18n="fb_subject">หัวข้อ (Subject)</label>
        <input type="text" id="fbSubject" data-i18n-placeholder="fb_subject_ph" placeholder="สรุปปัญหาหรือไอเดียสั้นๆ..." style="width:100%;padding:8px 10px;border-radius:8px;background:var(--surface2);color:var(--text);border:1px solid var(--border);font-size:0.82rem;">
      </div>
      <div style="margin-bottom:10px;">
        <label style="font-size:0.76rem;color:var(--muted);display:block;margin-bottom:4px;" data-i18n="fb_desc">รายละเอียด (Details)</label>
        <textarea id="fbDesc" rows="4" data-i18n-placeholder="fb_desc_ph" placeholder="อธิบายขั้นตอนที่พบปัญหา หรือสิ่งที่อยากให้เพิ่ม..." style="width:100%;padding:8px 10px;border-radius:8px;background:var(--surface2);color:var(--text);border:1px solid var(--border);font-size:0.82rem;resize:vertical;"></textarea>
      </div>
      <label style="display:flex;align-items:center;gap:8px;font-size:0.78rem;margin-bottom:4px;cursor:pointer;">
        <input type="checkbox" id="fbIncludeSys" checked>
        <span data-i18n="fb_include_sys">แนบข้อมูลระบบพื้นฐานอัตโนมัติ (เวอร์ชัน, ภาษา, สถานะระบบ)</span>
      </label>
    </div>
    <div class="modal-foot" style="justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <button type="button" class="btn btn-soft" onclick="closeFeedbackModal()" data-i18n="fb_close_btn">ปิด</button>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <button type="button" class="btn btn-soft" onclick="copyFeedbackReport()" data-i18n="fb_copy_btn">📋 คัดลอกข้อความ</button>
        <button type="button" class="btn btn-soft" onclick="sendFeedbackByEmail()" data-i18n="fb_email_btn">✉️ ส่งอีเมล</button>
        <button type="button" class="btn btn-primary" style="width:auto;padding:8px 16px;" onclick="saveFeedbackReport()" data-i18n="fb_save_btn">📨 ส่งถึงผู้พัฒนา</button>
      </div>
    </div>
  </div>
</div>

<script>
const CATEGORIES = __CATEGORIES_JSON__;
let currentView = 'scan';
let currentMode = 'inplace';
let activeCat = CATEGORIES[0].key;
let activeBlurFilter = 'all';
let activeMonthFilter = 'all';
let galPage = 1;
let galTotalPages = 1;
let galItems = [];
let galHasImported = false;
let iosDeleteStems = [];
let iosDeleteBatchIdx = 0;
const IOS_DELETE_BATCH_SIZE = 150;
const isIOSClient = !window.AndroidBridge
  && !/Android|Windows|Linux/i.test(navigator.userAgent || '')
  && (/iPhone|iPad|iPod/i.test(navigator.userAgent || '') || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1));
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
let lastSyncVer = -1;
let trashAllItems = [];
let trashVisibleLimit = 60;
let syncEventSource = null;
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

let savedSessionToken = (() => {
  try {
    const h = String(window.location.hash || '');
    const m = h.match(/(?:^#|&)token=([^&]+)/);
    if (m && m[1]) {
      const tok = decodeURIComponent(m[1]);
      sessionStorage.setItem('poai_session_token', tok);
      if (window.history && typeof window.history.replaceState === 'function') {
        const cleanHash = h.replace(/(?:^#|&)token=[^&]+/, '').replace(/^&/, '#');
        window.history.replaceState(null, '', window.location.pathname + window.location.search + (cleanHash === '#' ? '' : cleanHash));
      }
      return tok;
    }
    const meta = document.querySelector('meta[name="poai-session-token"]');
    if (meta && meta.content) {
      sessionStorage.setItem('poai_session_token', meta.content);
      return meta.content;
    }
    const stored = sessionStorage.getItem('poai_session_token') || '';
    if (stored) return stored;
  } catch (e) {}
  return '';
})();

function withPin(url) {
  let out = url;
  if (savedPin) out += (out.includes('?') ? '&' : '?') + 'pin=' + encodeURIComponent(savedPin);
  if (savedSessionToken) out += (out.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(savedSessionToken);
  return out;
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
  if (savedSessionToken) headers['X-Session-Token'] = savedSessionToken;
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

// Slide-Down Quick Navigation Menu (replaces topbar ← → arrows across Windows & Android)
const QUICK_NAV_LABELS = {
  th: {
    btn: 'เมนูหน้าหลัก', title: '☰ เมนูนำทางด่วน (เลือกหน้าทันที)',
    scan: 'คัดแยก (Scan)', gallery: 'แกลเลอรี (Gallery)', collections: 'คอลเล็กชัน (Collections)', connect: 'เชื่อมต่อ (Connect)',
    trash: 'ถังขยะ 30 วัน (Trash)', history: 'ประวัติ (History)', guide: 'คู่มือใช้งาน (Guide)',
  },
  en: {
    btn: 'Main Menu', title: '☰ Quick Navigation Menu',
    scan: 'Scan', gallery: 'Gallery', collections: 'Collections', connect: 'Connect',
    trash: '30-Day Trash', history: 'History', guide: 'User Guide',
  },
  zh: {
    btn: '主菜单', title: '☰ 快捷导航菜单',
    scan: '扫描整理 (Scan)', gallery: '相册 (Gallery)', collections: '合集 (Collections)', connect: '连接 (Connect)',
    trash: '30天回收站 (Trash)', history: '历史记录 (History)', guide: '使用指南 (Guide)',
  },
  ja: {
    btn: 'メインメニュー', title: '☰ クイックメニュー',
    scan: 'スキャン (Scan)', gallery: 'ギャラリー (Gallery)', collections: 'コレクション (Collections)', connect: '接続 (Connect)',
    trash: '30日ゴミ箱 (Trash)', history: '履歴 (History)', guide: '使い方ガイド (Guide)',
  },
  ko: {
    btn: '메인 메뉴', title: '☰ 빠른 탐색 메뉴',
    scan: '스캔 (Scan)', gallery: '갤러리 (Gallery)', collections: '컬렉션 (Collections)', connect: '연결 (Connect)',
    trash: '30일 휴지통 (Trash)', history: '기록 (History)', guide: '사용 가이드 (Guide)',
  },
  es: {
    btn: 'Menú Principal', title: '☰ Navegación Rápida',
    scan: 'Escanear (Scan)', gallery: 'Galería (Gallery)', collections: 'Colecciones', connect: 'Conectar (Connect)',
    trash: 'Papelera 30d (Trash)', history: 'Historial (History)', guide: 'Guía (Guide)',
  },
  fr: {
    btn: 'Menu Principal', title: '☰ Navigation Rapide',
    scan: 'Analyser (Scan)', gallery: 'Galerie (Gallery)', collections: 'Collections', connect: 'Connecter (Connect)',
    trash: 'Corbeille 30j (Trash)', history: 'Historique (History)', guide: 'Guide (Guide)',
  },
  de: {
    btn: 'Hauptmenü', title: '☰ Schnellnavigation',
    scan: 'Scannen (Scan)', gallery: 'Galerie (Gallery)', collections: 'Sammlungen', connect: 'Verbinden (Connect)',
    trash: 'Papierkorb 30T (Trash)', history: 'Verlauf (History)', guide: 'Anleitung (Guide)',
  },
};

function syncQuickNavLabels(lang) {
  const L = QUICK_NAV_LABELS[lang] || QUICK_NAV_LABELS.en;
  document.querySelectorAll('.quick-nav-trigger .qnav-btn-txt').forEach(el => {
    el.textContent = L.btn;
  });
  const titleEl = document.getElementById('quickNavTitle');
  if (titleEl) titleEl.textContent = L.title;
  const map = {
    qnavLblScan: L.scan, qnavLblGallery: L.gallery, qnavLblCollections: L.collections, qnavLblConnect: L.connect,
    qnavLblTrash: L.trash, qnavLblHistory: L.history, qnavLblGuide: L.guide,
  };
  Object.keys(map).forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = map[id];
  });
}

function syncQuickNavActive() {
  const gm = document.getElementById('guideModal');
  const guideOpen = !!(gm && gm.classList.contains('open'));
  const activeKey = guideOpen ? 'guide' : currentView;
  document.querySelectorAll('.quick-nav-item[data-qnav]').forEach(el => {
    el.classList.toggle('active', el.getAttribute('data-qnav') === activeKey);
  });
}

function openQuickNavMenu() {
  const drawer = document.getElementById('quickNavDrawer');
  const bd = document.getElementById('quickNavBackdrop');
  if (!drawer || !bd) return;
  syncQuickNavActive();
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  bd.classList.add('open');
  ['btnQuickNavMenu', 'btnGuideQuickNavMenu'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.setAttribute('aria-expanded', 'true');
  });
}

function closeQuickNavMenu() {
  const drawer = document.getElementById('quickNavDrawer');
  const bd = document.getElementById('quickNavBackdrop');
  if (drawer) {
    drawer.classList.remove('open');
    drawer.setAttribute('aria-hidden', 'true');
  }
  if (bd) bd.classList.remove('open');
  ['btnQuickNavMenu', 'btnGuideQuickNavMenu'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.setAttribute('aria-expanded', 'false');
  });
}

function toggleQuickNavMenu() {
  const drawer = document.getElementById('quickNavDrawer');
  if (drawer && drawer.classList.contains('open')) closeQuickNavMenu();
  else openQuickNavMenu();
}

function quickNavGo(target) {
  closeQuickNavMenu();
  if (target === 'guide') {
    openUserGuide();
    return;
  }
  const gm = document.getElementById('guideModal');
  if (gm && gm.classList.contains('open')) {
    closeUserGuide();
  }
  switchView(target);
}

document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') closeQuickNavMenu();
});

function goHomeFromGuide() {
  closeQuickNavMenu();
  closeUserGuide();
  switchView('scan');
}

function switchView(name, opts) {
  closeQuickNavMenu();
  if (typeof closeZoom === 'function') closeZoom();
  const keepGuide = !!(opts && opts.keepGuide);
  if (!keepGuide) {
    const gm = document.getElementById('guideModal');
    if (gm && gm.classList.contains('open')) {
      closeUserGuide();
    }
  }
  currentView = name;
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + name));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  syncQuickNavActive();
  document.getElementById('galActionBar').classList.toggle('show', name === 'gallery' && galItems.some(i => i.checked));
  if (name === 'gallery') loadGallery();
  if (name === 'connect') { loadExternalDrives(); loadConnectInfo(); loadWifiPeers(); loadBluetoothStatus(); loadCloudStatus(); }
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
      h.textContent = tr('hint_inplace');
      h.style.color = '#22c55e';
    } else if (m === 'copy') {
      h.textContent = tr('hint_copy');
      h.style.color = '#f59e0b';
    } else {
      h.textContent = tr('hint_move');
      h.style.color = '#3b82f6';
    }
  }
}

let _secSearchSessionKey = 'sec_' + Date.now();
let _secLastSearchItems = [];

async function runSecretaryLocalSearch(overrideQuery) {
  return submitTopSearch(overrideQuery);
}

window._secPage = 1;
window._secData = null;
window.setSecretaryPage = function(pg) {
  window._secPage = Math.max(1, pg);
  if (window._secData) renderSecretarySearchResults(window._secData, true);
};
function renderSecretarySearchResults(data, keepPage) {
  if (!keepPage) window._secPage = 1;
  window._secData = data;
    window._secLastSearchData = data;
    if (data && Array.isArray(data.items)) window._secLastSearchItems = data.items;
  const resBox = document.getElementById('aiSecSearchResults');
  if (!resBox) return;
  resBox.style.display = 'block';
  const items = (data && data.items) || [];
  const folders = (data && data.folders) || [];
  const actions = (data && data.quick_actions) || [];
  _secLastSearchItems = items;

  let html = '';
  if (data && data.reply) {
    html += `<div style="font-size:0.74rem;color:#93c5fd;margin-bottom:6px;line-height:1.35;">${data.reply}</div>`;
  }
  if (folders.length) {
    html += '<div style="display:flex;flex-direction:column;gap:4px;margin-bottom:6px;">';
    folders.slice(0, 6).forEach(f => {
      const fPath = (f.input_dir || f.folder || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const extra = f.blurry_count != null
        ? tr('sec_folder_blur_tpl').replace('{blur}', f.blurry_count).replace('{total}', f.total_count)
        : tr('sec_folder_total_tpl').replace('{total}', f.total_count);
      html += `<button type="button" class="btn btn-soft" style="text-align:left;padding:5px 8px;font-size:0.72rem;justify-content:space-between;display:flex;" onclick="openSecretaryFolder('${fPath}')"><span>📂 ${f.input_dir || f.folder}</span><span style="color:#fde68a;">${extra}</span></button>`;
    });
    html += '</div>';
  }
  if (items.length) {
    html += '<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:5px;margin-bottom:6px;">';
    const _secPerPage = 80;
      const _secTotalPages = Math.max(1, Math.ceil(items.length / _secPerPage));
      const _secCurPage = Math.min(Math.max(1, window._secPage || 1), _secTotalPages);
      const _secStart = (_secCurPage - 1) * _secPerPage;
      items.slice(_secStart, _secStart + _secPerPage).forEach((it, _i) => {
        const idx = _secStart + _i;
      const thumb = withPin('/api/thumb?size=200&path=' + encodeURIComponent(it.active_path || it.path));
      const tip = `${it.filename} | ${it.blur_type_label || it.blur_type} | center=${it.center_sharpness}/border=${it.border_sharpness}/max=${it.max_patch_lap}`.replace(/"/g, '&quot;');
      html += `<div style="cursor:pointer;border-radius:7px;overflow:hidden;border:1px solid var(--border);background:var(--surface2);" title="${tip}" onclick="previewSecretaryItem(${idx})">
        <img src="${thumb}" loading="lazy" style="width:100%;height:56px;object-fit:cover;display:block;">
        <div style="font-size:0.64rem;padding:2px 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${it.filename}</div>
      </div>`;
    });
    html += '</div>';
  if (typeof _secTotalPages !== 'undefined' && _secTotalPages > 1) {
        html += '<div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin:8px 0;">';
        html += `<button type="button" class="btn btn-soft" style="padding:3px 8px;font-size:0.72rem;" ${_secCurPage<=1?'disabled':''} onclick="setSecretaryPage(${_secCurPage-1})">${tr('pg_prev')}</button>`;
        for (let _p = 1; _p <= _secTotalPages; _p++) {
          const _act = _p === _secCurPage ? 'btn-amber' : 'btn-soft';
          html += `<button type="button" class="btn ${_act}" style="padding:3px 8px;font-size:0.72rem;min-width:26px;" onclick="setSecretaryPage(${_p})">${_p}</button>`;
        }
        html += `<button type="button" class="btn btn-soft" style="padding:3px 8px;font-size:0.72rem;" ${_secCurPage>=_secTotalPages?'disabled':''} onclick="setSecretaryPage(${_secCurPage+1})">${tr('pg_next')}</button>`;
        html += `<span style="font-size:0.7rem;opacity:0.8;margin-left:4px;">${tr('pg_info_tpl').replace('{cur}', _secCurPage).replace('{tot}', _secTotalPages).replace('{n}', items.length)}</span>`;
        html += '</div>';
      }
      }
  if (actions.length) {
    html += '<div style="display:flex;flex-wrap:wrap;gap:4px;">';
    actions.forEach((act, idx) => {
      html += `<button type="button" class="btn btn-amber" style="width:auto;padding:4px 8px;font-size:0.7rem;" onclick="runSecretaryQuickAction(${idx})">${act.label}</button>`;
    });
    html += '</div>';
  }
  resBox._actions = actions;
  resBox.innerHTML = html || `<div style="font-size:0.74rem;color:var(--muted);">${tr('sec_no_results')}</div>`;
}

function openSecretaryFolder(folderPath, keepPage) {
  if (!keepPage) window._secFolderPage = 1;
    const inEl = document.getElementById('inputDir');
    if (inEl && folderPath) {
        inEl.value = folderPath;
        if (typeof checkFolderResume === 'function') checkFolderResume();
    }
    const targetLow = String(folderPath || '').split('\\').join('/').toLowerCase();
    const allItems = Array.isArray(window._secLastSearchItems) ? window._secLastSearchItems
                   : (Array.isArray(_secLastSearchItems) ? _secLastSearchItems : []);
    const filtered = allItems.filter(it => {
        const p = String((it && (it.folder || it.active_path || it.path)) || '').split('\\').join('/').toLowerCase();
        return targetLow && p.includes(targetLow);
    });
    const resBox = document.getElementById('aiSecSearchResults') || document.getElementById('secSearchResults');
    if (resBox && filtered.length) {
        let html = `<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;font-size:0.75rem;color:#93c5fd;">
            <span>📁 แสดงรปในฟลเดอร: <b>${folderPath}</b> (${filtered.length} รป)</span>
            <button type="button" class="btn btn-soft" style="padding:2px 8px;font-size:0.68rem;" onclick="if(typeof renderSecretarySearchResults==='function' && window._secLastSearchData) renderSecretarySearchResults(window._secLastSearchData);">← ดทั้งหมด</button>
        </div>`;
        html += '<div style="display:grid;grid-template-columns:repeat(6,1fr);gap:5px;margin-bottom:6px;">';
        window._secFolderPage = window._secFolderPage || 1;
        const _fpPerPage = 80;
        const _fpTotalPages = Math.max(1, Math.ceil(filtered.length / _fpPerPage));
        const _fpCurPage = Math.min(Math.max(1, window._secFolderPage), _fpTotalPages);
        const _fpStart = (_fpCurPage - 1) * _fpPerPage;
        window._secFolderArgs = { filtered, allItems, folderPath };
        window.setSecFolderPage = function(pg) {
          window._secFolderPage = Math.max(1, Math.min(pg, _fpTotalPages));
          const a = window._secFolderArgs;
          if (a && typeof openSecretaryFolder === 'function') openSecretaryFolder(a.folderPath, true);
        };
        filtered.slice(_fpStart, _fpStart + _fpPerPage).forEach((it) => {
            const origIdx = allItems.indexOf(it);
            const thumb = withPin('/api/thumb?size=200&path=' + encodeURIComponent(it.active_path || it.path));
            html += `<div style="cursor:pointer;border-radius:7px;overflow:hidden;border:1px solid var(--border);background:var(--surface2);" onclick="previewSecretaryItem(${origIdx})">
                <img src="${thumb}" loading="lazy" style="width:100%;height:70px;object-fit:cover;display:block;">
                <div style="font-size:0.64rem;padding:2px 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${it.filename || ''}</div>
            </div>`;
        });
        html += '</div>';
        if (_fpTotalPages > 1) {
          html += '<div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin:8px 0;">';
          html += `<button type="button" class="btn btn-soft" style="padding:3px 8px;font-size:0.72rem;" ${_fpCurPage<=1?'disabled':''} onclick="setSecFolderPage(${_fpCurPage-1})">${tr('pg_prev')}</button>`;
          for (let _p = 1; _p <= _fpTotalPages; _p++) {
            const _act = _p === _fpCurPage ? 'btn-amber' : 'btn-soft';
            html += `<button type="button" class="btn ${_act}" style="padding:3px 8px;font-size:0.72rem;min-width:26px;" onclick="setSecFolderPage(${_p})">${_p}</button>`;
          }
          html += `<button type="button" class="btn btn-soft" style="padding:3px 8px;font-size:0.72rem;" ${_fpCurPage>=_fpTotalPages?'disabled':''} onclick="setSecFolderPage(${_fpCurPage+1})">${tr('pg_next')}</button>`;
          html += `<span style="font-size:0.7rem;opacity:0.8;margin-left:4px;">${tr('pg_info_tpl').replace('{cur}', _fpCurPage).replace('{tot}', _fpTotalPages).replace('{n}', filtered.length)}</span>`;
          html += '</div>';
        }
resBox.innerHTML = html;
        resBox.style.display = 'block';
        toast('📁 แสดงรปในฟลเดอร: ' + folderPath + ' (' + filtered.length + ' รป)');
    } else {
        toast('📁 พบฟลเดอร: ' + folderPath);
    }
}

function previewSecretaryItem(idx) {
  const it = _secLastSearchItems[idx];
  if (!it) return;
  const zi = document.getElementById('zoomImg');
  const zt = document.getElementById('zoomTitle');
  const zs = document.getElementById('zoomSub');
  if (zi && zt && zs) {
    zt.textContent = it.filename;
    zs.textContent = `${it.blur_type_label || it.blur_type} • center_lap ${it.center_sharpness} / border_lap ${it.border_sharpness} • max_patch ${it.max_patch_lap} • motion ${it.motion_ratio} • edge ${it.edge_sharpness}`;
    zi.src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(it.active_path || it.path));
    document.getElementById('zoomModal').classList.add('open');
  }
}

async function runSecretaryQuickAction(idx) {
  const resBox = document.getElementById('aiSecSearchResults');
  const actions = (resBox && resBox._actions) || [];
  const act = actions[idx];
  if (!act) return;
  if (act.id === 'open_folder' && act.folder) {
    openSecretaryFolder(act.folder);
    return;
  }
  if (act.id === 'compare_preview') {
    if (_secLastSearchItems.length) previewSecretaryItem(0);
    return;
  }
  if (act.id === 'return_to_source') {
    finalizeOutputToSource();
    return;
  }
  let targetFolder = act.target_folder || '';
  if (!targetFolder && act.id === 'move_to_new_folder') {
    const name = prompt('ระบุชื่อโฟลเดอร์ใหม่ (เช่น ตามชื่อที่ค้นหา):', 'ตามชื่อที่ค้นหา');
    if (!name || !name.trim()) return;
    const base = (document.getElementById('inputDir') && document.getElementById('inputDir').value.trim()) || (_secLastSearchItems[0] && _secLastSearchItems[0].folder) || '';
    targetFolder = base ? (base.replace(/[\\/]$/, '') + '/' + name.trim()) : name.trim();
  }
  const r = await api('/api/secretary/action', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({
      action: act.id,
      paths: act.paths || _secLastSearchItems.map(x => x.active_path || x.path),
      target_folder: targetFolder,
      action_mode: act.action_mode || 'copy',
      session_key: _secSearchSessionKey,
    }),
  });
  toast((r && r.message) || 'ดำเนินการเสร็จแล้ว');
}

let _lastFinalizePayload = null;

function closeFinalizeOptionsModal() {
  const m = document.getElementById('finalizeOptionsModal');
  if (m) m.classList.remove('open');
}

function toggleFinalizeSplitOptions() {
  const sel = document.querySelector('input[name="finStrategy"]:checked');
  const box = document.getElementById('finSplitConfigBox');
  if (box) box.style.display = (sel && sel.value === 'split_new_folder') ? 'block' : 'none';
  const prevBox = document.getElementById('finPreviewSummaryBox');
  if (prevBox) prevBox.style.display = 'none';
  const btnC = document.getElementById('btnFinConfirm');
  if (btnC) btnC.style.display = 'none';
}

function _collectFinalizePayload() {
  const inEl = document.getElementById('inputDir');
  const outEl = document.getElementById('outputDir');
  const sel = document.querySelector('input[name="finStrategy"]:checked');
  const strategy = sel ? sel.value : 'return_all';
  const cats = Array.from(document.querySelectorAll('.finCatChk:checked')).map(el => el.value);
  const faceSel = document.querySelector('input[name="finFaceMode"]:checked');
  const targetEl = document.getElementById('finTargetFolder');
  return {
    input_dir: inEl ? (inEl.value || '').trim() : '',
    output_dir: outEl ? (outEl.value || '').trim() : '',
    strategy,
    split_categories: cats,
    target_new_folder: targetEl ? (targetEl.value || '').trim() : '',
    use_date: !!(document.getElementById('finUseDate') && document.getElementById('finUseDate').checked),
    use_location: !!(document.getElementById('finUseLoc') && document.getElementById('finUseLoc').checked),
    use_person: !!(document.getElementById('finUsePerson') && document.getElementById('finUsePerson').checked),
    multi_face_mode: faceSel ? faceSel.value : 'family_group',
    file_action: 'move',
    return_unselected: true,
  };
}

async function previewFinalizeFromModal() {
  const payload = _collectFinalizePayload();
  _lastFinalizePayload = payload;
  const btnP = document.getElementById('btnFinPreview');
  if (btnP) { btnP.disabled = true; btnP.textContent = '⏳ กำลังคำนวณ Preview...'; }
  try {
    const preview = await api('/api/organize/finalize-preview', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload),
    });
    if (!preview || !preview.ok) {
      toast((preview && preview.message) || 'ไม่สามารถแสดงตัวอย่างก่อนเก็บงานได้');
      return;
    }
    const box = document.getElementById('finPreviewSummaryBox');
    const msgEl = document.getElementById('finPreviewMsg');
    const confEl = document.getElementById('finPreviewConflicts');
    const listEl = document.getElementById('finPreviewFolders');
    if (box) box.style.display = 'block';
    if (msgEl) {
      msgEl.textContent = preview.message || `พบทั้งหมด ${preview.file_count || 0} ไฟล์ (ย้ายกลับ ${preview.moved_back_count || 0} • ลบสำเนาซ้ำ ${preview.redundant_delete_count || 0})`;
    }
    if (confEl) {
      const confCount = Number(preview.conflict_count || 0);
      const confList = preview.conflicts || [];
      if (confCount > 0) {
        confEl.style.display = 'block';
        const rowsHtml = confList.slice(0, 8).map(c => {
          const arrow = c.resolved_name && c.resolved_name !== c.filename ? ` → <b>${c.resolved_name}</b>` : ` (${c.reason || 'conflict'})`;
          return `<div style="padding:1px 0;">• ${c.filename}${arrow}</div>`;
        }).join('');
        confEl.innerHTML = `<div style="font-weight:700;margin-bottom:4px;">${tr('fin_conflicts_title')} (${confCount})</div>${rowsHtml}`;
      } else {
        confEl.style.display = 'block';
        confEl.style.background = 'rgba(16,185,129,0.1)';
        confEl.style.borderColor = 'rgba(52,211,153,0.35)';
        confEl.style.color = '#86efac';
        confEl.textContent = tr('fin_no_conflicts');
      }
    }
    if (listEl) {
      const folders = preview.target_folders_summary || [];
      const samples = preview.sample_files || [];
      let htmlOut = '';
      if (folders.length) {
        htmlOut += folders.map(f => `<div style="padding:2px 0;">📁 <b>${f.folder}</b> — ${f.count} ไฟล์</div>`).join('');
      }
      if (samples.length) {
        htmlOut += '<div style="margin-top:6px;border-top:1px solid rgba(148,163,184,0.2);padding-top:6px;">' +
          samples.slice(0, 10).map(s => `<div style="padding:2px 0;">📄 ${s.name} → <span style="color:#93c5fd;">${s.path}</span> (${s.size_fmt || ''})${s.conflict ? ' <span style="color:#fbbf24;">⚠️</span>' : ''}</div>`).join('') +
          '</div>';
      }
      listEl.innerHTML = htmlOut || '<div>ไม่มีไฟล์ค้างในโฟลเดอร์ Output</div>';
    }
    const btnC = document.getElementById('btnFinConfirm');
    if (btnC) btnC.style.display = 'inline-flex';
  } finally {
    if (btnP) { btnP.disabled = false; btnP.textContent = '👁️ ดูสรุป Preview'; }
  }
}

async function confirmFinalizeFromModal() {
  const payload = _lastFinalizePayload || _collectFinalizePayload();
  const btnC = document.getElementById('btnFinConfirm');
  if (btnC) { btnC.disabled = true; btnC.textContent = '⏳ กำลังดำเนินการ...'; }
  try {
    const r = await api('/api/organize/finalize', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload),
    });
    closeFinalizeOptionsModal();
    toast(r.message || 'เก็บงานเสร็จแล้ว');
    handleActionPostResult(r);
    if (r && r.async) {
      bulkOpActive = true;
      pollStatus();
    } else {
      if (r && r.gallery_counts && typeof renderCatChips === 'function') {
        renderCatChips(r.gallery_counts);
      }
      galPage = 1;
      await loadGallery();
      pollStatus();
    }
  } finally {
    if (btnC) { btnC.disabled = false; btnC.textContent = '✅ ยืนยันดำเนินการจริง'; }
  }
}

async function undoLastOrganizeFromModal() {
  const btn = document.getElementById('btnFinUndoLast');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/action/undo', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
    toast((r && r.message) || 'Undo complete');
    if (r && r.ok) {
      if (btn) btn.style.display = 'none';
      closeFinalizeOptionsModal();
      loadGallery();
      pollStatus();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function finalizeOutputToSource() {
  if (bulkOpActive) {
    toast('กำลังทำงานชุดก่อนหน้าอยู่ กรุณารอสักครู่...');
    return;
  }
  const modal = document.getElementById('finalizeOptionsModal');
  if (modal) {
    toggleFinalizeSplitOptions();
    modal.classList.add('open');
    try {
      const tx = await api('/api/organize/last-transaction');
      const btnU = document.getElementById('btnFinUndoLast');
      if (btnU) btnU.style.display = (tx && tx.has_transaction) ? 'inline-flex' : 'none';
    } catch (e) {}
    return;
  }
  const payload = _collectFinalizePayload();
  try {
    const preview = await api('/api/organize/finalize-preview', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload),
    });
    if (!preview || !preview.ok) {
      toast((preview && preview.message) || 'ไม่สามารถแสดงตัวอย่างก่อนเก็บงานได้');
      return;
    }
    openActionPreviewModal(preview, async () => {
      const r = await api('/api/organize/finalize', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify(payload),
      });
      toast(r.message || 'เก็บงานเสร็จแล้ว');
      handleActionPostResult(r);
      if (r && r.async) {
        bulkOpActive = true;
        pollStatus();
      } else {
        if (r && r.gallery_counts && typeof renderCatChips === 'function') {
          renderCatChips(r.gallery_counts);
        }
        galPage = 1;
        await loadGallery();
        pollStatus();
      }
    });
  } catch (e) {
    toast('เกิดข้อผิดพลาด: ' + e.message);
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
  document.getElementById('outputDir').value = '';
  const wrap = document.getElementById('quickFolders');
  wrap.innerHTML = '';
  data.folders.forEach((f, idx) => {
    const btn = document.createElement('button');
    btn.className = 'chip' + (idx === 0 ? ' active' : '');
    const cntTxt = f.photo_count_approx ? `~${Number(f.photo_count || 0).toLocaleString()}+` : Number(f.photo_count || 0).toLocaleString();
    btn.innerHTML = `<span>${f.label}</span><span class="cnt" title="${f.photo_count_approx ? 'จำนวนโดยประมาณ (หยุดนับตาม time budget เพื่อไม่ให้แอปค้าง)' : 'จำนวนรูปจริงทั้งหมด'}">${cntTxt}</span>`;
    btn.onclick = () => {
      clearActiveFolderChips();
      btn.classList.add('active');
      document.getElementById('inputDir').value = f.path;
      checkFolderResume();
    };
    wrap.appendChild(btn);
    if (idx === 0) document.getElementById('inputDir').value = f.path;
  });
  document.getElementById('inputDir').addEventListener('input', () => {
    clearActiveFolderChips();
    autoBindOutputToInput(document.getElementById('inputDir').value.trim());
  });
  document.getElementById('inputDir').addEventListener('change', () => {
    clearActiveFolderChips();
    checkFolderResume();
  });
  initTheme();
  initFontScale();
  initLanguage();
  renderCatChips({});
  loadExternalDrives();
  await checkFolderResume();
  pollStatus();
  loadUpdateStatus();
  scheduleNextPoll();
  connectSyncEvents();
  setTimeout(autoCheckUpdatesOnLaunch, 2200);
  setTimeout(detectAndPromptGeoLanguage, 900);
}

function connectSyncEvents() {
  if (typeof EventSource === 'undefined') return;
  try {
    if (syncEventSource) syncEventSource.close();
    const es = new EventSource(withPin('/api/events'));
    syncEventSource = es;
    let _galSyncTimer = null;
    const scheduleGalRefresh = () => {
      if (currentView !== 'gallery') return;
      if (_galSyncTimer) clearTimeout(_galSyncTimer);
      _galSyncTimer = setTimeout(() => {
        _galSyncTimer = null;
        if (currentView === 'gallery') loadGallery();
      }, 280);
    };
    const onSync = (ev) => {
      try {
        const d = JSON.parse(ev.data || '{}');
        if (d.sync_ver != null) lastSyncVer = Math.max(lastSyncVer, d.sync_ver);
        if (d.message && d.event === 'gallery_action') toast('🔄 ' + d.message);
      } catch (_) {}
      scheduleGalRefresh();
      if (currentView === 'trash') loadTrash();
      pollStatus();
    };
    es.addEventListener('gallery_action', onSync);
    es.addEventListener('trash_update', onSync);
    es.addEventListener('selection', scheduleGalRefresh);
    es.addEventListener('sync', onSync);
    es.onerror = () => {
      try { es.close(); } catch (_) {}
      syncEventSource = null;
      setTimeout(connectSyncEvents, 4000);
    };
  } catch (_) {}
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
  if (btn) btn.textContent = isLight ? tr('theme_dark') : tr('theme_light');
}

function toggleTheme() {
  const isLight = document.body.classList.contains('theme-light');
  applyTheme(isLight ? 'dark' : 'light');
}

// ------------------------------------------------------------------
// Accessibility Font Size / Zoom Controller (4 Levels, 8 Languages)
// ------------------------------------------------------------------
const FONT_SCALE_STORAGE_KEY = 'photoai_font_scale';
const FONT_SCALE_LEVELS = [
  { scale: 1.0,  pct: 100, key: 'font_lvl_100' },
  { scale: 1.15, pct: 115, key: 'font_lvl_115' },
  { scale: 1.3,  pct: 130, key: 'font_lvl_130' },
  { scale: 1.5,  pct: 150, key: 'font_lvl_150' }
];
let currentFontScaleIdx = 0;

function resolveFontScaleIdx(rawVal) {
  const num = parseFloat(rawVal);
  if (!isFinite(num)) return 0;
  let bestIdx = 0;
  let bestDiff = Infinity;
  for (let i = 0; i < FONT_SCALE_LEVELS.length; i++) {
    const diff = Math.abs(FONT_SCALE_LEVELS[i].scale - num);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestDiff <= 0.08 ? bestIdx : 0;
}

function initFontScale() {
  let saved = '1';
  try { saved = localStorage.getItem(FONT_SCALE_STORAGE_KEY) || '1'; } catch (_) {}
  currentFontScaleIdx = resolveFontScaleIdx(saved);
  applyFontScale(FONT_SCALE_LEVELS[currentFontScaleIdx].scale, true);
}

function refreshFontScaleUi() {
  const lvl = FONT_SCALE_LEVELS[currentFontScaleIdx] || FONT_SCALE_LEVELS[0];
  const isMin = currentFontScaleIdx <= 0;
  const isMax = currentFontScaleIdx >= FONT_SCALE_LEVELS.length - 1;
  const isZoomed = currentFontScaleIdx > 0;
  const lvlName = tr(lvl.key);
  const groupLabel = tr('font_group_label');
  const decTitle = tr('font_dec_title');
  const incTitle = tr('font_inc_title');
  const resetTitle = `${lvl.pct}% (${lvlName}) — ${tr('font_reset_title')}`;

  [
    { grp: 'fontZoomGroup', dec: 'btnFontDec', val: 'btnFontReset', inc: 'btnFontInc' },
    { grp: 'guideFontZoomGroup', dec: 'btnGuideFontDec', val: 'btnGuideFontReset', inc: 'btnGuideFontInc' }
  ].forEach(ids => {
    const g = document.getElementById(ids.grp);
    if (g) {
      g.classList.toggle('is-zoomed', isZoomed);
      g.setAttribute('aria-label', groupLabel);
    }
    const bDec = document.getElementById(ids.dec);
    if (bDec) {
      bDec.disabled = isMin;
      bDec.title = decTitle;
      bDec.setAttribute('aria-label', decTitle);
    }
    const bVal = document.getElementById(ids.val);
    if (bVal) {
      bVal.textContent = `${lvl.pct}%`;
      bVal.title = resetTitle;
      bVal.setAttribute('aria-label', resetTitle);
    }
    const bInc = document.getElementById(ids.inc);
    if (bInc) {
      bInc.disabled = isMax;
      bInc.title = incTitle;
      bInc.setAttribute('aria-label', incTitle);
    }
  });
}

function applyFontScale(scaleVal, silent) {
  currentFontScaleIdx = resolveFontScaleIdx(scaleVal);
  const lvl = FONT_SCALE_LEVELS[currentFontScaleIdx];
  document.documentElement.style.setProperty('--font-scale', String(lvl.scale));
  document.documentElement.dataset.fontScale = String(lvl.pct);
  try { localStorage.setItem(FONT_SCALE_STORAGE_KEY, String(lvl.scale)); } catch (_) {}
  refreshFontScaleUi();
  if (!silent) {
    toast(`${tr('font_toast_prefix')}: ${lvl.pct}% (${tr(lvl.key)})`);
  }
}

function stepFontScale(delta) {
  const nextIdx = Math.max(0, Math.min(FONT_SCALE_LEVELS.length - 1, currentFontScaleIdx + (delta || 0)));
  if (nextIdx === currentFontScaleIdx) {
    const lvl = FONT_SCALE_LEVELS[currentFontScaleIdx];
    toast(`${tr('font_toast_prefix')}: ${lvl.pct}% (${tr(lvl.key)})`);
    return;
  }
  applyFontScale(FONT_SCALE_LEVELS[nextIdx].scale, false);
}

function resetFontScale() {
  applyFontScale(FONT_SCALE_LEVELS[0].scale, false);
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
      } else if (fieldId === 'googleTakeoutDirInput') {
        await inspectGoogleTakeoutFolder(r.path);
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

const UI_I18N = {
  en: {
    theme_light: '☀️ Light', theme_dark: '🌙 Dark', quit_btn: 'Quit',
    state_idle: 'Ready', state_running: 'Scanning...', state_paused: 'Paused', state_stopping: 'Stopping...',
    sec_folder: '📁 1. Select Photo Folder', btn_browse: '📂 Browse', btn_choose: '📂 Choose',
    lbl_input_dir: 'Source Photo Folder (Input)', ph_input_dir: 'Select a photo folder, e.g. C:\\Users\\...\\Pictures',
    lbl_output_dir: 'Output Folder (Copy / Move)',
    sec_ai: '⚡ 2. AI Tasks & Settings',
    task1_name: '1. Detect Blurry & Closed-Eye Photos', task1_desc: 'Analyze sharpness with OpenCV & detect closed eyes with MediaPipe AI',
    task2_name: '2. Find Duplicate Photos', task2_desc: 'Detect exact and near-duplicate photos using Perceptual Hash',
    task3_name: '3. Group Burst Sets & Best Picks', task3_desc: 'Cluster similar burst shots with AI and auto-rank the sharpest Best Pick',
    lbl_blur_thresh: 'Blur Threshold (higher = stricter filtering)',
    preset_relaxed: '🟢 Relaxed (60)', preset_standard: '🔵 Standard (100)', preset_strict: '🟠 Strict (160)',
    lbl_blur_mode: 'Photography Blur Mode', lbl_bokeh_sens: 'Bokeh Sensitivity', bokeh_sens_low: 'Low (lenient)', bokeh_sens_medium: 'Medium (default)', bokeh_sens_high: 'High (strict)',
    blur_opt_bokeh: '✨ Protect Bokeh & Portrait DOF (Recommended — only flag shake / back-focus / out-of-focus)',
    blur_opt_strict: '🎯 Strict All Levels (also flag low-sharpness shallow-DOF shots)',
    blur_opt_shake: '💨 Camera Shake & Full Out-of-Focus Only',
    lbl_file_mode: 'File Handling Mode',
    mode_inplace: '⚡ In-Place (No Copy)', mode_copy: 'Copy', mode_move: 'Move',
    hint_inplace: '✨ Recommended: "In-Place" saves 100% disk space — delete bad shots and keep good photos right in your original folder.',
    hint_copy: 'Copy mode duplicates sorted photos into Output (use "🧹 Finalize" in Gallery later to clean redundant copies).',
    hint_move: 'Move mode moves photos into sorted folders (use "🧹 Finalize" in Gallery to return kept photos to source).',
    sec_run: '🚀 3. Scan Controls & Progress', btn_load_cache: '📂 Load Cache', btn_open_gallery: '🖼 Open Gallery',
    lbl_progress: 'Scan Progress', status_ready_hint: 'Ready — select a photo folder on the left and click Start.',
    tele_elapsed: '⏱ Elapsed', tele_remaining: '⏳ Remaining', tele_est_total: '🕒 Est. Total & Finish', tele_speed: '⚡ Speed', tele_avg_speed: '⚡ Avg Speed',
    tele_pps: 'photos/s', tele_finish_at: 'Done', tele_total_prefix: 'Total', tele_done_summary: '✅ Completed', tele_paused_tag: 'Paused',
    tele_unit_h: 'h', tele_unit_m: 'm', tele_unit_s: 's',
    stat_blurry: 'Blurry / Eyes', stat_dup: 'Duplicates', stat_set: 'Review Sets', stat_best: 'Best Picks',
    cat_blurry: 'Blurry', cat_dup: 'Duplicates', cat_set: 'Sets', cat_best: 'Best',
    guide_title: '💡 Quick Guide in 3 Easy Steps',
    guide_s1_t: '1. Pick Folder', guide_s1_d: 'Click "📂 Choose" or pick a quick folder above',
    guide_s2_t: '2. Start Scan', guide_s2_d: 'AI detects blurry shots, duplicates & burst sets',
    guide_s3_t: '3. Review & Clean', guide_s3_d: 'Click any card to open Gallery & move unwanted photos to 30-day Trash',
    gal_sel_all: 'Select All', gal_sel_none: 'Clear Selection',
    gal_finalize: '🧹 Finalize: Return remaining photos to source & clean output copies',
    gal_prev: '◀ Prev', gal_next: 'Next ▶',
    gal_empty: 'No photos in this category yet. Start a scan in the Scan tab to see real-time results.',
    gal_to_trash: '🗑 Move to 30-Day Trash', gal_del_perm: '❌ Delete Permanently', gal_ios_del: '🍎 Delete from iPhone Library (Shortcuts)',
    trash_title: '🗑 30-Day Trash', trash_empty_short: 'Empty', trash_empty_btn: 'Empty Trash', trash_empty_list: 'No photos in 30-Day Trash',
    hist_search_ph: '🔍 Search folder or filename...', hist_clear_all: '🗑 Clear All', hist_empty_list: 'No scan history yet',
    kbd_hint: '⌨️ Viewer keys: ← / → Next • Space Select • Esc Close',
    tab_update: '🔄 App Update (Auto/Manual)',
    upd_modal_title: '🎉 New Version Available!', upd_current: 'Current', upd_recommend: 'Updating is recommended to receive the latest bug fixes and features.',
    upd_later: 'Later', upd_settings: '⚙ Settings', upd_now_btn: '⬇ Update Now',
    zoom_close: '✕ Close', zoom_select: 'Select', zoom_save: '⬇ Save',
    br_title: '📂 Select Photo Folder', br_this_pc: '💻 This PC (All Drives)', br_up: '⬆ Up One Level', br_win_dlg: '🖥 Windows Dialog', br_cancel: 'Cancel', br_use: '✓ Use This Folder',
    geo_switch_btn: 'Switch to English',
    font_group_label: 'Font Size', font_dec_title: 'Decrease text size (A-)', font_inc_title: 'Increase text size (A+)', font_reset_title: 'Tap to reset text size to 100%',
    font_lvl_100: 'Normal', font_lvl_115: 'Large', font_lvl_130: 'Extra Large', font_lvl_150: 'Maximum', font_toast_prefix: '🔤 Text size',
    nav_collections: 'Collections',
    top_search_ph: 'Search photos, places, people, bokeh, dates, or ask AI Secretary (Enter to search)...',
    top_search_btn: 'Search', top_sec_chat: 'AI Secretary',
    gender_female: '👩 Female', gender_male: '👨 Male',
    memories_title: '🌈 Memories & AI Highlights', memories_view_all: 'View All Collections ➜',
    mem_best_title: 'Best Picks', mem_best_sub: 'Sharpest AI-curated shots',
    mem_golden_title: 'Golden Hour', mem_golden_sub: 'Warm sunrise & sunset moments',
    mem_selfie_title: 'Selfies & Faces', mem_selfie_sub: 'Crisp portraits with open eyes',
    mem_bokeh_title: 'Bokeh & Portrait DOF', mem_bokeh_sub: 'Artistic shallow depth of field',
    mem_places_title: 'Recent Places', mem_places_sub: '{n} mapped locations', mem_places_sub_default: 'Mapped trip locations',
    resume_unfinished: '⏸ Unfinished scan found ({cached}/{total} photos) — click "{resume}" to continue or "{rescan}" to restart.',
    resume_cached: '💾 Cached scan found for this folder ({cached} photos) — click "{start}" to reuse cache or "{rescan}" to re-analyze.',
    btn_sec_personalize: '🎨 Personalize AI Secretary',
    btn_upload_sec_avatar: '📷 Upload Avatar (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ Reset Avatar',
    lbl_set_time_gap: '⏱ Set Capture Time Window',
    set_gap_5: '⚡ 5 min (Rapid burst)',
    set_gap_15: '🕒 15 min (Same activity)',
    set_gap_20: '✨ 20 min (Recommended default)',
    set_gap_30: '🕓 30 min (Same location)',
    set_gap_60: '🕐 60 min (Same session)',
    lbl_export_grouping: '🗂️ Smart Trip & Event Grouping (Export Subfolders)',
    grp_flat: '📁 Standard (Category Folders Only)',
    grp_date: '📅 Group by Date (YYYY-MM-DD)',
    grp_month: '🗓️ Group by Month (YYYY-MM)',
    grp_trip: '✈️ Smart Trip & Event Grouping (EXIF Time Gaps)',
    feedback_btn: '🐛 Feedback / Bug',
    fb_modal_title: '🐛 Feedback / Bug Report',
    fb_category: 'Category',
    fb_cat_bug: '🐞 Bug Report',
    fb_cat_idea: '💡 Feature Idea',
    fb_cat_other: '💬 Other',
    fb_subject: 'Subject',
    fb_subject_ph: 'Short summary of issue or idea...',
    fb_desc: 'Details',
    fb_desc_ph: 'Describe steps to reproduce or what you would like to improve...',
    fb_include_sys: 'Attach basic system diagnostics (version, language, status)',
    fb_sys_preview: 'System Diagnostics:',
    fb_copy_btn: '📋 Copy Report',
    fb_email_btn: '✉️ Email',
    fb_save_btn: '📨 Send to Developer',
    fb_close_btn: 'Close',
    fb_copied_toast: 'Feedback report copied to clipboard',
    fb_saved_toast: 'Feedback sent to developer',
    score_sharpness: 'Sharpness',
    score_eyes: 'Eyes',
    score_eye_open: 'Open',
    score_eye_closed: 'Closed',
    score_squint_smile: 'Smiling Squint (Kept)',
    score_no_face: 'No Face',
    score_exposure: 'Brightness',
    score_quality: 'Quality',
    score_decision: 'Criteria',
    fin_conflicts_title: '⚠️ Filename Conflicts Detected',
    fin_no_conflicts: '✅ No filename conflicts',
    fin_undo_last: '↩️ Undo Last Organize',
    trash_summary_fmt: '{n} files ({size}) • At least {d} days left',
    trash_empty_state: 'Trash is empty',
    trash_days_left: '{d} days left',
    trash_restore_btn: 'Restore',
    trash_load_more: 'Load more ({v} / {t} files)',
    trash_empty_confirm_title: 'Empty Trash',
    trash_empty_confirm_msg: 'Permanently empty all items in Trash?',
    trash_confirm_ok: 'Empty Trash',
    trash_confirm_cancel: 'Cancel',
    trash_emptied_toast: 'Trash emptied',
    trash_restored_toast: 'Restored',
    col_hub_title: '📚 Collections & Smart Albums',
    col_hub_sub: 'Organized by pinned items, devices, places, albums, people & documents',
    col_refresh_btn: '🔄 Refresh',
    col_refresh_idx_btn: '⚡ Refresh Index (People & Places)',
    col_refresh_idx_busy: '⏳ Indexing...',
    col_refresh_idx_done: 'Refreshed index: {places} places, {people} people/face photos',
    col_pinned_title: 'Pinned',
    col_pinned_sub: 'Best Picks & favorite folders',
    col_ondevice_title: 'On this device',
    col_ondevice_sub: 'Local & USB photo folders',
    col_places_title: 'Places',
    col_places_sub: 'Grouped by GPS & trips',
    col_albums_title: 'Albums',
    col_albums_sub: 'Organized sets & sessions',
    col_people_title: 'People & Pets',
    col_people_sub: 'Faces, portraits & family',
    col_docs_title: 'Documents',
    col_docs_sub: 'Screenshots, slips & documents',
    col_sc_connect: '🔗 Connect Cloud / Wi-Fi / USB',
    col_sc_trash: '🗑️ 30-Day Trash & Blurry',
    col_sc_history: '🕒 Full Scan History',
    col_detail_title: '📚 Collection Items',
    col_detail_close: '✕ Close',
    col_sub_pinned_tpl: '{n} pinned items',
    col_sub_ondevice_tpl: '{n} local folders',
    col_sub_places_tpl: '{n} places • {p} photos',
    col_sub_albums_tpl: '{n} albums/sessions',
    col_sub_people_tpl: '{n} groups • {p} photos',
    col_sub_docs_tpl: '{n} documents/screenshots',
    col_empty_photos: 'No photos in this category yet — scan a folder first so AI can organize them',
    col_empty_groups: 'No items found in this category yet',
    col_empty_folders: 'No photo folders found',
    col_empty_albums: 'No scanned albums yet',
    col_photos_unit: 'photos',
    btn_swipe_mode: '👆 Swipe Review',
    gal_sel_summary_tpl: '{n} selected',
    gal_sel_bytes_tpl: 'Space saved {sz}',
    gal_info_tpl: '{total} photos • {checked} selected',
    gal_page_info_tpl: 'Page {cur} / {tot} ({total} photos)',
    top_search_res_title: '✨ AI Secretary Search Results',
    top_search_res_close: '✕ Close results',
    top_search_empty_q: 'Please enter a search query first',
    top_search_loading: '⏳ Searching...',
    top_search_not_found: 'No results matched your search',
    sec_no_results: 'No results found',
    top_search_err: 'Search failed: ',
    pg_prev: '◀ Prev',
    pg_next: 'Next ▶',
    pg_info_tpl: 'Page {cur}/{tot} ({n} photos)',
    sec_folder_blur_tpl: '{blur} blurry / {total} total photos',
    sec_folder_total_tpl: '{total} photos',
    blur_badge_bokeh: '✨ Bokeh',
    blur_badge_portrait_dof: '🎯 Portrait Bokeh',
    blur_badge_back_focus: '🔄 Back-Focus',
    blur_badge_motion: '💨 Motion Blur',
    blur_badge_soft: '🌫 Out of Focus',
    blur_filter_all: 'All',
    blur_filter_sharp: '✅ All Sharp',
    gal_set_hdr_tpl: '📸 Set #{id}',
    gal_set_photos_tpl: ' ({n} photos)',
    gal_set_best_tpl: '⭐ Best Pick: {name}',
    gal_set_compare: 'Compare photos in this set',
    gal_dup_hdr_tpl: '👯 Duplicate Group #{id}',
    gal_dup_compare: 'Compare and select duplicates to remove',
    gal_dup_orig_badge: '⭐ Original (Recommended)',
    gal_dup_copy_badge: '👯 Duplicate',
    gal_sharp_short: 'Sharp',
    swipe_empty_toast: 'No photos in this category for swipe culling',
    swipe_done_toast: '🎉 All photos in this view reviewed!',
    swipe_sub_tpl: 'Sharp {s} • {lbl} • Right = Keep | Left = Trash | Z = Undo',
    swipe_trashed_toast: '🗑 Moved to 30-day Trash ({sz})',
    swipe_kept_toast: '✓ Kept',
    zoom_selected_btn: '✓ Selected (Tap to unselect)',
    zoom_select_btn: 'Select this photo',
    top_search_prompt_folder: 'Enter new folder name:',
    top_search_action_done: 'Done'
  },
  th: {
    theme_light: '☀️ สว่าง', theme_dark: '🌙 มืด', quit_btn: 'ปิด',
    state_idle: 'พร้อม', state_running: 'กำลังสแกน...', state_paused: 'หยุดชั่วคราว', state_stopping: 'กำลังหยุด...',
    sec_folder: '📁 1. เลือกโฟลเดอร์รูปภาพ', btn_browse: '📂 เรียกดู', btn_choose: '📂 เลือก',
    lbl_input_dir: 'โฟลเดอร์ต้นทางที่เก็บรูป (Input)', ph_input_dir: 'เลือกโฟลเดอร์รูปภาพ เช่น C:\\Users\\...\\Pictures',
    lbl_output_dir: 'โฟลเดอร์ปลายทาง (Copy / Move)',
    sec_ai: '⚡ 2. ขั้นตอนและการตั้งค่า AI',
    task1_name: '1. คัดแยกภาพเบลอ / หลับตา', task1_desc: 'วิเคราะห์ความคมชัดด้วย OpenCV และตรวจจับดวงตาด้วย MediaPipe AI',
    task2_name: '2. ค้นหารูปซ้ำ (Duplicates)', task2_desc: 'ตรวจจับภาพซ้ำและภาพคล้ายกันด้วย Perceptual Hash',
    task3_name: '3. จัดกลุ่มภาพชุด & คัด Best Pick', task3_desc: 'รวมภาพถ่ายรัวด้วย AI และให้ดาวเลือกภาพที่คมชัดที่สุดอัตโนมัติ',
    lbl_blur_thresh: 'เกณฑ์ความเบลอ (ค่าสูง = คัดออกเข้มงวดขึ้น)',
    preset_relaxed: '🟢 ผ่อนปรน (60)', preset_standard: '🔵 มาตรฐาน (100)', preset_strict: '🟠 เข้มงวด (160)',
    lbl_blur_mode: 'ระดับการแยกประเภทภาพเบลอ (Photography Blur Mode)', lbl_bokeh_sens: 'ความไวในการคัดแยกโบเก้', bokeh_sens_low: 'ต่ำ (ผ่อนปรน)', bokeh_sens_medium: 'ปานกลาง (ค่าเริ่มต้น)', bokeh_sens_high: 'สูง (เข้มงวด)',
    blur_opt_bokeh: '✨ ปกป้องภาพโบเก้ & หน้าชัดหลังเบลอ (แนะนำ — คัดเฉพาะสั่นไหว / หลังชัดหน้าเบลอ / หลุดโฟกัส)',
    blur_opt_strict: '🎯 คัดเข้มทุกระดับ (รวมหน้าชัดหลังเบลอที่ค่าคมรวมต่ำ)',
    blur_opt_shake: '💨 เฉพาะภาพสั่นไหว & หลุดโฟกัสทั้งภาพเท่านั้น',
    lbl_file_mode: 'โหมดจัดการไฟล์',
    mode_inplace: '⚡ ไม่สร้างสำเนา', mode_copy: 'Copy (คัดลอก)', mode_move: 'Move (ย้าย)',
    hint_inplace: '✨ แนะนำ "ไม่สร้างสำเนา" (ประหยัดพื้นที่ 100%) — ลบรูปเสียออกแล้ว รูปดีทั้งหมดจะอยู่โฟลเดอร์ต้นทางเดิมทันที',
    hint_copy: 'โหมด Copy จะสร้างไฟล์สำเนาเพิ่มในโฟลเดอร์ Output (หลังคัดเสร็จ กดปุ่ม "🧹 เก็บงาน" ในแกลเลอรีเพื่อล้างสำเนาได้)',
    hint_move: 'โหมด Move จะย้ายไฟล์แยกโฟลเดอร์ (หลังคัดเสร็จ กดปุ่ม "🧹 เก็บงาน" เพื่อย้ายรูปที่เหลือกลับโฟลเดอร์ต้นทางได้)',
    sec_run: '🚀 3. เริ่มสแกนและติดตามผล', btn_load_cache: '📂 โหลดแคชมาทำต่อ', btn_open_gallery: '🖼 เปิดแกลเลอรี',
    lbl_progress: 'ความคืบหน้าการสแกน', status_ready_hint: 'พร้อมใช้งาน — เลือกโฟลเดอร์ด้านซ้ายแล้วกดเริ่มสแกน',
    tele_elapsed: '⏱ เวลาที่ใช้ไป', tele_remaining: '⏳ เหลืออีก', tele_est_total: '🕒 เวลารวม • เสร็จเวลา', tele_speed: '⚡ ความเร็ว', tele_avg_speed: '⚡ ความเร็วเฉลี่ย',
    tele_pps: 'รูป/วิ', tele_finish_at: 'เสร็จเวลา', tele_total_prefix: 'รวม', tele_done_summary: '✅ สแกนเสร็จสิ้น', tele_paused_tag: 'หยุดชั่วคราว',
    tele_unit_h: 'ชม.', tele_unit_m: 'นาที', tele_unit_s: 'วิ',
    stat_blurry: 'เบลอ/หลับตา', stat_dup: 'รูปซ้ำ', stat_set: 'จัดชุด', stat_best: 'คัดพิเศษ',
    cat_blurry: 'เบลอ', cat_dup: 'ซ้ำ', cat_set: 'จัดชุด', cat_best: 'Best',
    guide_title: '💡 วิธีใช้งานง่ายๆ ใน 3 ขั้นตอน',
    guide_s1_t: '1. เลือกโฟลเดอร์', guide_s1_d: 'กดปุ่ม "📂 เลือก" หรือเลือกโฟลเดอร์ด่วนด้านบน',
    guide_s2_t: '2. กดเริ่มสแกน', guide_s2_d: 'AI จะคัดรูปเบลอ รูปซ้ำ และจัดชุดให้ดาวอัตโนมัติ',
    guide_s3_t: '3. ตรวจดูและลบ', guide_s3_d: 'คลิกการ์ดตัวเลขเพื่อเปิดแกลเลอรีและย้ายลงถังขยะ 30 วัน',
    gal_sel_all: 'เลือกทั้งหมด', gal_sel_none: 'ล้างที่เลือก',
    gal_finalize: '🧹 เก็บงาน: คืนรูปที่เหลือกลับต้นทาง & ล้างโฟลเดอร์สำเนา',
    gal_prev: '◀ ก่อนหน้า', gal_next: 'ถัดไป ▶',
    gal_empty: 'ยังไม่มีรูปในหมวดหมู่นี้ กดสแกนในแท็บ "คัดแยก" เพื่อดูผลลัพธ์แบบเรียลไทม์',
    gal_to_trash: '🗑 ลงถังขยะ 30 วัน', gal_del_perm: '❌ ลบถาวร', gal_ios_del: '🍎 ลบออกจากไลบรารี iPhone (Shortcuts)',
    trash_title: '🗑 ถังขยะ 30 วัน', trash_empty_short: 'ว่างเปล่า', trash_empty_btn: 'ล้างถังขยะ', trash_empty_list: 'ไม่มีรูปในถังขยะ 30 วัน',
    hist_search_ph: '🔍 ค้นหาชื่อโฟลเดอร์หรือไฟล์...', hist_clear_all: '🗑 ล้างทั้งหมด', hist_empty_list: 'ยังไม่มีประวัติการสแกน',
    kbd_hint: '⌨️ คีย์ลัดดูรูป: ← / → เลื่อน • Space เลือก • Esc ปิด',
    tab_update: '🔄 อัปเดตแอป (Auto/Manual)',
    upd_modal_title: '🎉 พบเวอร์ชันใหม่ของ PhotoOrganizerAI!', upd_current: 'ปัจจุบัน', upd_recommend: 'แนะนำให้อัปเดตเพื่อรับการแก้ไขบั๊กและฟีเจอร์ล่าสุดครับ',
    upd_later: 'ไว้ทีหลัง', upd_settings: '⚙ ตั้งค่า', upd_now_btn: '⬇ อัปเดตเลย',
    zoom_close: '✕ ปิด', zoom_select: 'ติ๊กเลือก', zoom_save: '⬇ บันทึก',
    br_title: '📂 เลือกโฟลเดอร์รูปภาพ', br_this_pc: '💻 This PC (ทุกไดรฟ์)', br_up: '⬆ ขึ้นไป 1 ชั้น', br_win_dlg: '🖥 หน้าต่าง Windows', br_cancel: 'ยกเลิก', br_use: '✓ ใช้โฟลเดอร์นี้',
    geo_switch_btn: '✓ เปลี่ยนเป็นภาษาไทย',
    font_group_label: 'ขนาดตัวอักษร', font_dec_title: 'ลดขนาดตัวอักษร (A-)', font_inc_title: 'ขยายขนาดตัวอักษร (A+)', font_reset_title: 'แตะเพื่อรีเซ็ตขนาดตัวอักษรกลับ 100%',
    font_lvl_100: 'ปกติ', font_lvl_115: 'ใหญ่', font_lvl_130: 'ใหญ่มาก', font_lvl_150: 'ใหญ่พิเศษ', font_toast_prefix: '🔤 ขนาดตัวอักษร',
    nav_collections: 'คอลเล็กชัน',
    top_search_ph: 'ค้นหารูปภาพ, สถานที่, บุคคล, โบเก้, วันที่ หรือถามเลขา AI (กด Enter เพื่อค้นหา)...',
    top_search_btn: 'ค้นหา', top_sec_chat: 'แชตเลขา AI',
    gender_female: '👩 หญิง', gender_male: '👨 ชาย',
    memories_title: '🌈 ความทรงจำ & ไฮไลต์ AI (Memories)', memories_view_all: 'ดูคอลเล็กชันทั้งหมด ➜',
    mem_best_title: 'Best Picks คัดพิเศษ', mem_best_sub: 'ภาพคมชัดที่สุดที่ AI คัดให้',
    mem_golden_title: 'แสงสีทอง (Golden Hour)', mem_golden_sub: 'ช่วงเช้าตรู่และยามเย็นแสนอบอุ่น',
    mem_selfie_title: 'เซลฟี่ & รอยยิ้ม', mem_selfie_sub: 'ภาพบุคคลตาเปิดคมชัด',
    mem_bokeh_title: 'หน้าชัดหลังเบลอ (Bokeh)', mem_bokeh_sub: 'โบเก้ละลายหลังสวยงาม',
    mem_places_title: 'สถานที่ล่าสุด', mem_places_sub: '{n} พิกัดสถานที่ในคลัง', mem_places_sub_default: 'พิกัดทริปและสถานที่',
    resume_unfinished: '⏸ พบข้อมูลที่สแกนค้างไว้ ({cached}/{total} รูป) — กด "{resume}" เพื่อสแกนต่อทันที หรือ "{rescan}" เพื่อเริ่มใหม่',
    resume_cached: '💾 พบแคชเดิมของโฟลเดอร์นี้ ({cached} รูป) — กด "{start}" เพื่อใช้แคช หรือ "{rescan}" เพื่อวิเคราะห์ใหม่ทั้งหมด',
    btn_sec_personalize: '🎨 เปิดหน้าตั้งค่าตัวตนเลขา',
    btn_upload_sec_avatar: '📷 อัปโหลดรูป Avatar (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ คืนค่ารูปเริ่มต้น',
    lbl_set_time_gap: '⏱ ช่วงเวลาห่างสูงสุดในการจัดชุด (Set Capture Time Window)',
    set_gap_5: '⚡ 5 นาที (ถ่ายรัว/ต่อเนื่องทันที)',
    set_gap_15: '🕒 15 นาที (กิจกรรมเดียวกัน)',
    set_gap_20: '✨ 20 นาที (ค่าเริ่มต้นแนะนำ)',
    set_gap_30: '🕓 30 นาที (สถานที่เดียวกัน)',
    set_gap_60: '🕐 60 นาที (ช่วงเวลาเดียวกัน)',
    lbl_export_grouping: '🗂️ การจัดกลุ่มโฟลเดอร์ตามวัน/ทริป (Export Subfolders)',
    grp_flat: '📁 มาตรฐาน (แยกเฉพาะโฟลเดอร์หมวดหมู่)',
    grp_date: '📅 จัดกลุ่มตามวันที่ (YYYY-MM-DD)',
    grp_month: '🗓️ จัดกลุ่มตามเดือน (YYYY-MM)',
    grp_trip: '✈️ จัดกลุ่มตามทริปอัจฉริยะ (EXIF Time Gaps)',
    feedback_btn: '🐛 แจ้งปัญหา / ไอเดีย',
    fb_modal_title: '🐛 แจ้งปัญหา / เสนอไอเดีย (Feedback)',
    fb_category: 'ประเภท (Category)',
    fb_cat_bug: '🐞 แจ้งปัญหา / บั๊ก (Bug Report)',
    fb_cat_idea: '💡 เสนอไอเดีย / ฟีเจอร์ใหม่ (Feature Idea)',
    fb_cat_other: '💬 อื่นๆ (Other)',
    fb_subject: 'หัวข้อ (Subject)',
    fb_subject_ph: 'สรุปปัญหาหรือไอเดียสั้นๆ...',
    fb_desc: 'รายละเอียด (Details)',
    fb_desc_ph: 'อธิบายขั้นตอนที่พบปัญหา หรือสิ่งที่อยากให้เพิ่ม...',
    fb_include_sys: 'แนบข้อมูลระบบพื้นฐานอัตโนมัติ (เวอร์ชัน, ภาษา, สถานะระบบ)',
    fb_sys_preview: 'ข้อมูลระบบที่จะแนบ (System Diagnostics):',
    fb_copy_btn: '📋 คัดลอกข้อความ',
    fb_email_btn: '✉️ ส่งอีเมล',
    fb_save_btn: '📨 ส่งถึงผู้พัฒนา',
    fb_close_btn: 'ปิด',
    fb_copied_toast: 'คัดลอกข้อความแจ้งปัญหาเรียบร้อยแล้ว',
    fb_saved_toast: 'ส่งข้อเสนอแนะถึงผู้พัฒนาเรียบร้อยแล้ว',
    score_sharpness: 'ความคมชัด',
    score_eyes: 'ดวงตา',
    score_eye_open: 'ลืมตาปกติ',
    score_eye_closed: 'หลับตา',
    score_squint_smile: 'ยิ้มตาหยี (เก็บไว้)',
    score_no_face: 'ไม่พบใบหน้า',
    score_exposure: 'ความสว่าง',
    score_quality: 'คะแนนคุณภาพ',
    score_decision: 'เกณฑ์คัดแยก',
    fin_conflicts_title: '⚠️ พบชื่อไฟล์ชนกัน (Conflicts)',
    fin_no_conflicts: '✅ ไม่พบชื่อไฟล์ชนกัน',
    fin_undo_last: '↩️ ย้อนกลับครั้งล่าสุด (Undo)',
    trash_summary_fmt: '{n} ไฟล์ ({size}) • เหลืออย่างน้อย {d} วัน',
    trash_empty_state: 'ถังขยะว่างเปล่า',
    trash_days_left: 'เหลือ {d} วัน',
    trash_restore_btn: 'กู้คืน',
    trash_load_more: 'โหลดเพิ่ม ({v} / {t} ไฟล์)',
    trash_empty_confirm_title: 'ล้างถังขยะ',
    trash_empty_confirm_msg: 'ยืนยันล้างถังขยะทั้งหมดแบบถาวร?',
    trash_confirm_ok: 'ล้างถังขยะ',
    trash_confirm_cancel: 'ยกเลิก',
    trash_emptied_toast: 'ล้างถังขยะแล้ว',
    trash_restored_toast: 'กู้คืนแล้ว',
    col_hub_title: '📚 คอลเล็กชัน & อัลบั้มอัจฉริยะ (Collections)',
    col_hub_sub: 'จัดหมวดหมู่ตามที่ปักหมุด อุปกรณ์ สถานที่ อัลบั้ม ผู้คน และเอกสาร สไตล์ Google Photos',
    col_refresh_btn: '🔄 รีเฟรชคอลเล็กชัน',
    col_refresh_idx_btn: '⚡ รีเฟรชดัชนี (People & Places)',
    col_refresh_idx_busy: '⏳ กำลังจัดทำดัชนี...',
    col_refresh_idx_done: 'อัปเดตดัชนีแล้ว: สถานที่ {places} รูป, ใบหน้า/บุคคล {people} รูป',
    col_pinned_title: 'ที่ปักหมุด (Pinned)',
    col_pinned_sub: 'Best Picks & โฟลเดอร์โปรด',
    col_ondevice_title: 'บนอุปกรณ์นี้ (On this device)',
    col_ondevice_sub: 'โฟลเดอร์รูปในเครื่อง & USB',
    col_places_title: 'สถานที่ (Places)',
    col_places_sub: 'จัดตามพิกัด GPS & ทริป',
    col_albums_title: 'อัลบั้ม (Albums)',
    col_albums_sub: 'ชุดภาพ & เซสชันที่จัดแล้ว',
    col_people_title: 'ผู้คนและสัตว์เลี้ยง (People & Pets)',
    col_people_sub: 'ใบหน้าบุคคล & ครอบครัว',
    col_docs_title: 'เอกสาร (Documents)',
    col_docs_sub: 'สกรีนช็อต สลิป & เอกสาร',
    col_sc_connect: '🔗 เชื่อมต่อคลาวด์ / Wi-Fi / USB',
    col_sc_trash: '🗑️ ถังขยะ 30 วัน & รูปเบลอ',
    col_sc_history: '🕒 ประวัติการสแกนทั้งหมด',
    col_detail_title: '📚 รายการในคอลเล็กชัน',
    col_detail_close: '✕ ปิด',
    col_sub_pinned_tpl: '{n} รายการที่ปักหมุด',
    col_sub_ondevice_tpl: '{n} โฟลเดอร์ในเครื่อง',
    col_sub_places_tpl: '{n} สถานที่ • {p} รูป',
    col_sub_albums_tpl: '{n} อัลบั้ม/เซสชัน',
    col_sub_people_tpl: '{n} กลุ่ม • {p} รูป',
    col_sub_docs_tpl: '{n} เอกสาร/สกรีนช็อต',
    col_empty_photos: 'ยังไม่มีรูปในหมวดนี้ — สแกนโฟลเดอร์ก่อนเพื่อให้ AI จัดหมวดหมู่ให้',
    col_empty_groups: 'ยังไม่พบข้อมูลในหมวดนี้',
    col_empty_folders: 'ไม่พบโฟลเดอร์รูปภาพ',
    col_empty_albums: 'ยังไม่มีอัลบั้มที่สแกนไว้',
    col_photos_unit: 'รูป',
    btn_swipe_mode: '👆 ปัดคัดรูป',
    gal_sel_summary_tpl: 'เลือกไว้ {n} รูป',
    gal_sel_bytes_tpl: 'ประหยัดพื้นที่ {sz}',
    gal_info_tpl: '{total} รูป • เลือกแล้ว {checked} รูป',
    gal_page_info_tpl: 'หน้า {cur} / {tot} (ทั้งหมด {total} รูป)',
    top_search_res_title: '✨ ผลการค้นหาจากเลขา AI',
    top_search_res_close: '✕ ปิดผลการค้นหา',
    top_search_empty_q: 'กรุณาพิมพ์คำค้นหาก่อน',
    top_search_loading: '⏳ กำลังค้นหา...',
    top_search_not_found: 'ไม่พบผลลัพธ์ที่ตรงกับคำค้นหา',
    sec_no_results: 'ไม่พบผลลัพธ์',
    top_search_err: 'ค้นหาไม่สำเร็จ: ',
    pg_prev: '◀ ก่อนหน้า',
    pg_next: 'ถัดไป ▶',
    pg_info_tpl: 'หน้า {cur}/{tot} (ทั้งหมด {n} รูป)',
    sec_folder_blur_tpl: 'เบลอ {blur} / ทั้งหมด {total} รูป',
    sec_folder_total_tpl: '{total} รูป',
    blur_badge_bokeh: '✨ โบเก้',
    blur_badge_portrait_dof: '🎯 หน้าชัดหลังเบลอ',
    blur_badge_back_focus: '🔄 หลังชัดหน้าเบลอ',
    blur_badge_motion: '💨 สั่นไหว',
    blur_badge_soft: '🌫 หลุดโฟกัส',
    blur_filter_all: 'ทั้งหมด',
    blur_filter_sharp: '✅ คมทั้งภาพ',
    gal_set_hdr_tpl: '📸 ชุดที่ #{id}',
    gal_set_photos_tpl: ' ({n} รูป)',
    gal_set_best_tpl: '⭐ ภาพแนะนำดีที่สุด: {name}',
    gal_set_compare: 'เปรียบเทียบภาพในชุด',
    gal_dup_hdr_tpl: '👯 ชุดรูปซ้ำ #{id}',
    gal_dup_compare: 'เปรียบเทียบและเลือกลบรูปที่ซ้ำได้ทันที',
    gal_dup_orig_badge: '⭐ ต้นฉบับแนะนำเก็บ',
    gal_dup_copy_badge: '👯 ภาพซ้ำ',
    gal_sharp_short: 'คม',
    swipe_empty_toast: 'ไม่มีรูปในหมวดนี้สำหรับปัดคัดรูป',
    swipe_done_toast: '🎉 คัดรูปครบทุกรูปในหน้านี้แล้ว!',
    swipe_sub_tpl: 'คม {s} • {lbl} • ขวา = เก็บไว้ | ซ้าย = ถังขยะ | Z = ย้อนกลับ',
    swipe_trashed_toast: '🗑 ย้ายลงถังขยะ 30 วันแล้ว ({sz})',
    swipe_kept_toast: '✓ เก็บไว้',
    zoom_selected_btn: '✓ เลือกอยู่ (แตะเพื่อยกเลิก)',
    zoom_select_btn: 'ติ๊กเลือกรูปนี้',
    top_search_prompt_folder: 'ระบุชื่อโฟลเดอร์ใหม่:',
    top_search_action_done: 'ดำเนินการเสร็จแล้ว'
  },
  zh: {
    theme_light: '☀️ 浅色', theme_dark: '🌙 深色', quit_btn: '退出',
    state_idle: '就绪', state_running: '扫描中...', state_paused: '已暂停', state_stopping: '正在停止...',
    sec_folder: '📁 1. 选择照片文件夹', btn_browse: '📂 浏览', btn_choose: '📂 选择',
    lbl_input_dir: '源照片文件夹 (Input)', ph_input_dir: '选择照片文件夹，例如 C:\\Users\\...\\Pictures',
    lbl_output_dir: '输出文件夹 (Copy / Move)',
    sec_ai: '⚡ 2. AI 任务与设置',
    task1_name: '1. 检测模糊与闭眼照片', task1_desc: '使用 OpenCV 分析清晰度，MediaPipe AI 检测闭眼',
    task2_name: '2. 查找重复照片', task2_desc: '使用感知哈希 (pHash) 检测完全相同或相似照片',
    task3_name: '3. 连拍分组与精选最佳', task3_desc: 'AI 自动归类连拍照片并评星推荐最清晰的一张',
    lbl_blur_thresh: '模糊阈值 (数值越高 = 筛选越严格)',
    preset_relaxed: '🟢 宽松 (60)', preset_standard: '🔵 标准 (100)', preset_strict: '🟠 严格 (160)',
    lbl_blur_mode: '摄影模糊模式', lbl_bokeh_sens: '散景灵敏度 (Bokeh Sensitivity)', bokeh_sens_low: '低 (宽松)', bokeh_sens_medium: '中 (默认)', bokeh_sens_high: '高 (严格)',
    blur_opt_bokeh: '✨ 保护散景与人像虚化 (推荐 — 仅筛选抖动/跑焦/失焦)',
    blur_opt_strict: '🎯 全面严格筛选', blur_opt_shake: '💨 仅筛选手抖与整体失焦',
    lbl_file_mode: '文件处理模式', mode_inplace: '⚡ 原地模式 (不复制)', mode_copy: '复制 (Copy)', mode_move: '移动 (Move)',
    hint_inplace: '✨ 推荐“原地模式”（100% 节省空间）— 删除废片后好照片直接保留在原文件夹。',
    hint_copy: '复制模式会将分类结果复制到输出目录。', hint_move: '移动模式会将照片移动到分类目录。',
    sec_run: '🚀 3. 扫描控制与进度', btn_load_cache: '📂 加载缓存', btn_open_gallery: '🖼 打开相册',
    lbl_progress: '扫描进度', status_ready_hint: '就绪 — 请在左侧选择照片文件夹后点击开始。',
    tele_elapsed: '⏱ 已用时间', tele_remaining: '⏳ 预计剩余', tele_est_total: '🕒 预计总计与完成', tele_speed: '⚡ 实时速度', tele_avg_speed: '⚡ 平均速度',
    tele_pps: '张/秒', tele_finish_at: '预计完成', tele_total_prefix: '总计', tele_done_summary: '✅ 扫描完成', tele_paused_tag: '已暂停',
    tele_unit_h: '小时', tele_unit_m: '分', tele_unit_s: '秒',
    stat_blurry: '模糊/闭眼', stat_dup: '重复照片', stat_set: '连拍组', stat_best: '最佳精选',
    cat_blurry: '模糊', cat_dup: '重复', cat_set: '分组', cat_best: '最佳',
    guide_title: '💡 3 步快速使用指南',
    guide_s1_t: '1. 选择文件夹', guide_s1_d: '点击“📂 选择”或上方快捷文件夹',
    guide_s2_t: '2. 开始扫描', guide_s2_d: 'AI 自动筛选模糊、重复并整理连拍',
    guide_s3_t: '3. 预览与清理', guide_s3_d: '点击卡片查看相册并将废片移入 30 天回收站',
    gal_sel_all: '全选', gal_sel_none: '取消全选', gal_finalize: '🧹 整理收尾：将保留照片移回源目录并清理副本',
    gal_prev: '◀ 上一页', gal_next: '下一页 ▶', gal_empty: '该分类暂无照片，请先在“扫描”页开始扫描。',
    gal_to_trash: '🗑 移入 30 天回收站', gal_del_perm: '❌ 永久删除', gal_ios_del: '🍎 从 iPhone 图库删除 (Shortcuts)',
    trash_title: '🗑 30 天回收站', trash_empty_short: '为空', trash_empty_btn: '清空回收站', trash_empty_list: '回收站为空',
    hist_search_ph: '🔍 搜索文件夹或文件名...', hist_clear_all: '🗑 全部清除', hist_empty_list: '暂无扫描历史',
    kbd_hint: '⌨️ 快捷键: ← / → 切换 • Space 勾选 • Esc 关闭', tab_update: '🔄 应用更新',
    upd_modal_title: '🎉 发现新版本！', upd_current: '当前', upd_recommend: '建议更新以获取最新修复与功能。',
    upd_later: '稍后', upd_settings: '⚙ 设置', upd_now_btn: '⬇ 立即更新',
    zoom_close: '✕ 关闭', zoom_select: '勾选', zoom_save: '⬇ 保存',
    br_title: '📂 选择照片文件夹', br_this_pc: '💻 此电脑 (所有磁盘)', br_up: '⬆ 上一级', br_win_dlg: '🖥 Windows 对话框', br_cancel: '取消', br_use: '✓ 使用此文件夹',
    geo_switch_btn: '✓ 切换为简体中文',
    font_group_label: '字体大小', font_dec_title: '缩小字体 (A-)', font_inc_title: '放大字体 (A+)', font_reset_title: '点击重置字体为 100%',
    font_lvl_100: '标准', font_lvl_115: '大', font_lvl_130: '特大', font_lvl_150: '超大', font_toast_prefix: '🔤 字体大小',
    nav_collections: '合集',
    top_search_ph: '搜索照片、地点、人物、散景、日期或向 AI 秘书提问（按 Enter 搜索）...',
    top_search_btn: '搜索', top_sec_chat: 'AI 秘书聊天',
    gender_female: '👩 女', gender_male: '👨 男',
    memories_title: '🌈 回忆与 AI 精选 (Memories)', memories_view_all: '查看全部合集 ➜',
    mem_best_title: 'AI 最佳精选', mem_best_sub: 'AI 精选最清晰照片',
    mem_golden_title: '黄金时刻', mem_golden_sub: '温暖的日出与日落瞬间',
    mem_selfie_title: '自拍与人像', mem_selfie_sub: '清晰睁眼人像特写',
    mem_bokeh_title: '背景虚化 (Bokeh)', mem_bokeh_sub: '艺术级浅景深虚化效果',
    mem_places_title: '最近地点', mem_places_sub: '已标记 {n} 个地点', mem_places_sub_default: '已标记旅行地点',
    resume_unfinished: '⏸ 发现未完成的扫描 ({cached}/{total} 张) — 点击“{resume}”继续扫描，或点击“{rescan}”重新开始。',
    resume_cached: '💾 发现此文件夹的历史缓存 ({cached} 张) — 点击“{start}”复用缓存，或点击“{rescan}”重新分析。',
    btn_sec_personalize: '🎨 自定义 AI 秘书形象',
    btn_upload_sec_avatar: '📷 上传头像 (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ 恢复默认头像',
    lbl_set_time_gap: '⏱ 连拍分组最大时间间隔',
    set_gap_5: '⚡ 5 分钟 (连续抓拍)',
    set_gap_15: '🕒 15 分钟 (同一活动)',
    set_gap_20: '✨ 20 分钟 (推荐默认)',
    set_gap_30: '🕓 30 分钟 (同一地点)',
    set_gap_60: '🕐 60 分钟 (同一时段)',
    lbl_export_grouping: '🗂️ 智能行程与日期分组 (导出子文件夹)',
    grp_flat: '📁 标准模式 (仅按分类文件夹)',
    grp_date: '📅 按日期分组 (YYYY-MM-DD)',
    grp_month: '🗓️ 按月份分组 (YYYY-MM)',
    grp_trip: '✈️ 智能行程分组 (EXIF 时间间隔)',
    feedback_btn: '🐛 反馈 / 报错',
    fb_modal_title: '🐛 问题反馈 / 功能建议',
    fb_category: '类别',
    fb_cat_bug: '🐞 问题反馈 (Bug)',
    fb_cat_idea: '💡 功能建议 (Idea)',
    fb_cat_other: '💬 其他',
    fb_subject: '标题',
    fb_subject_ph: '简要描述问题或建议...',
    fb_desc: '详细信息',
    fb_desc_ph: '请描述复现步骤或希望改进的内容...',
    fb_include_sys: '自动附加系统诊断信息（版本、语言、状态）',
    fb_sys_preview: '系统诊断信息：',
    fb_copy_btn: '📋 复制报告',
    fb_email_btn: '✉️ 邮件发送',
    fb_save_btn: '📨 发送给开发者',
    fb_close_btn: '关闭',
    fb_copied_toast: '已复制反馈报告',
    fb_saved_toast: '已发送反馈给开发者',
    score_sharpness: '清晰度',
    score_eyes: '眼睛',
    score_eye_open: '睁眼',
    score_eye_closed: '闭眼',
    score_squint_smile: '眯眼微笑（保留）',
    score_no_face: '无人脸',
    score_exposure: '亮度',
    score_quality: '质量分',
    score_decision: '判定依据',
    fin_conflicts_title: '⚠️ 检测到文件名冲突',
    fin_no_conflicts: '✅ 无文件名冲突',
    fin_undo_last: '↩️ 撤销上次整理 (Undo)',
    trash_summary_fmt: '{n} 个文件 ({size}) • 至少剩余 {d} 天',
    trash_empty_state: '回收站为空',
    trash_days_left: '剩余 {d} 天',
    trash_restore_btn: '恢复',
    trash_load_more: '加载更多 ({v} / {t} 个文件)',
    trash_empty_confirm_title: '清空回收站',
    trash_empty_confirm_msg: '确定永久清空回收站中的所有项目吗？',
    trash_confirm_ok: '清空回收站',
    trash_confirm_cancel: '取消',
    trash_emptied_toast: '已清空回收站',
    trash_restored_toast: '已恢复'
  },
  ja: {
    theme_light: '☀️ ライト', theme_dark: '🌙 ダーク', quit_btn: '終了',
    state_idle: '待機中', state_running: 'スキャン中...', state_paused: '一時停止', state_stopping: '停止中...',
    sec_folder: '📁 1. 写真フォルダを選択', btn_browse: '📂 参照', btn_choose: '📂 選択',
    lbl_input_dir: '元の写真フォルダ (Input)', ph_input_dir: '写真フォルダを選択 例: C:\\Users\\...\\Pictures',
    lbl_output_dir: '出力フォルダ (Copy / Move)',
    sec_ai: '⚡ 2. AI タスクと設定',
    task1_name: '1. ピンボケ・目つぶり検出', task1_desc: 'OpenCV で鮮明度を解析し MediaPipe AI で目つぶりを判定',
    task2_name: '2. 重複写真の検出', task2_desc: 'Perceptual Hash で重複・類似写真を検出',
    task3_name: '3. 連写グループ化＆ベスト選択', task3_desc: 'AI で連写をまとめ最も鮮明なベストショットを自動選定',
    lbl_blur_thresh: 'ボケ判定しきい値 (高いほど厳格)',
    preset_relaxed: '🟢 ゆるめ (60)', preset_standard: '🔵 標準 (100)', preset_strict: '🟠 厳格 (160)',
    lbl_blur_mode: 'ボケ分類モード', lbl_bokeh_sens: 'ボケ検出感度 (Bokeh Sensitivity)', bokeh_sens_low: '低 (ゆるめ)', bokeh_sens_medium: '中 (デフォルト)', bokeh_sens_high: '高 (厳格)',
    blur_opt_bokeh: '✨ ボケ味・背景ぼかしを保護 (推奨)', blur_opt_strict: '🎯 すべて厳格に判定', blur_opt_shake: '💨 手ブレ・全体ピンボケのみ',
    lbl_file_mode: 'ファイル処理モード', mode_inplace: '⚡ コピーなし', mode_copy: 'コピー (Copy)', mode_move: '移動 (Move)',
    hint_inplace: '✨ おすすめ：コピーを作らず容量を 100% 節約し、不要な写真だけ削除できます。',
    hint_copy: 'コピーモードは出力フォルダに複製します。', hint_move: '移動モードは出力フォルダへ移動します。',
    sec_run: '🚀 3. スキャン操作と進捗', btn_load_cache: '📂 キャッシュ読込', btn_open_gallery: '🖼 ギャラリーを開く',
    lbl_progress: 'スキャン進捗', status_ready_hint: '準備完了 — 左側でフォルダを選んで開始を押してください。',
    tele_elapsed: '⏱ 経過時間', tele_remaining: '⏳ 残り時間', tele_est_total: '🕒 合計目安・完了予定', tele_speed: '⚡ 処理速度', tele_avg_speed: '⚡ 平均速度',
    tele_pps: '枚/秒', tele_finish_at: '完了予定', tele_total_prefix: '合計', tele_done_summary: '✅ スキャン完了', tele_paused_tag: '一時停止',
    tele_unit_h: '時間', tele_unit_m: '分', tele_unit_s: '秒',
    stat_blurry: 'ボケ/目つぶり', stat_dup: '重複', stat_set: '連写セット', stat_best: 'ベスト',
    cat_blurry: 'ボケ', cat_dup: '重複', cat_set: 'セット', cat_best: 'ベスト',
    guide_title: '💡 簡単 3 ステップ',
    guide_s1_t: '1. フォルダ選択', guide_s1_d: '「📂 選択」または上のクイックフォルダをクリック',
    guide_s2_t: '2. スキャン開始', guide_s2_d: 'AI がボケ・重複・連写を自動仕分け',
    guide_s3_t: '3. 確認＆整理', guide_s3_d: 'カードをクリックしてギャラリーで確認・ゴミ箱へ移動',
    gal_sel_all: 'すべて選択', gal_sel_none: '選択解除', gal_finalize: '🧹 仕上げ：残った写真を元へ戻しコピーを削除',
    gal_prev: '◀ 前へ', gal_next: '次へ ▶', gal_empty: 'まだ写真がありません。「スキャン」から開始してください。',
    gal_to_trash: '🗑 30日ゴミ箱へ', gal_del_perm: '❌ 完全削除', gal_ios_del: '🍎 iPhone 写真から削除',
    trash_title: '🗑 30日ゴミ箱', trash_empty_short: '空です', trash_empty_btn: 'ゴミ箱を空にする', trash_empty_list: 'ゴミ箱は空です',
    hist_search_ph: '🔍 フォルダ名・ファイル名で検索...', hist_clear_all: '🗑 すべて削除', hist_empty_list: 'スキャン履歴はありません',
    kbd_hint: '⌨️ キー操作: ← / → 次へ • Space 選択 • Esc 閉じる', tab_update: '🔄 アプリ更新',
    upd_modal_title: '🎉 新しいバージョンがあります！', upd_current: '現在', upd_recommend: '最新の修正と機能のため更新をおすすめします。',
    upd_later: '後で', upd_settings: '⚙ 設定', upd_now_btn: '⬇ 今すぐ更新',
    zoom_close: '✕ 閉じる', zoom_select: '選択', zoom_save: '⬇ 保存',
    br_title: '📂 写真フォルダを選択', br_this_pc: '💻 PC (すべてのドライブ)', br_up: '⬆ 上の階層へ', br_win_dlg: '🖥 Windows 選択画面', br_cancel: 'キャンセル', br_use: '✓ このフォルダを使用',
    geo_switch_btn: '✓ 日本語に切り替え',
    font_group_label: '文字サイズ', font_dec_title: '文字を小さくする (A-)', font_inc_title: '文字を大きくする (A+)', font_reset_title: 'タップで 100% にリセット',
    font_lvl_100: '標準', font_lvl_115: '大', font_lvl_130: '特大', font_lvl_150: '最大', font_toast_prefix: '🔤 文字サイズ',
    nav_collections: 'コレクション',
    top_search_ph: '写真・場所・人物・ボケ・日付を検索、または AI 秘書に質問 (Enter で検索)...',
    top_search_btn: '検索', top_sec_chat: 'AI 秘書',
    gender_female: '👩 女性', gender_male: '👨 男性',
    memories_title: '🌈 メモリー & AI ハイライト', memories_view_all: 'すべてのコレクションを見る ➜',
    mem_best_title: 'ベストピック', mem_best_sub: 'AI が厳選した最も鮮明な写真',
    mem_golden_title: 'ゴールデンアワー', mem_golden_sub: '温かな朝焼け・夕焼けの瞬間',
    mem_selfie_title: 'セルフィー & 笑顔', mem_selfie_sub: '目を開けた鮮明なポートレート',
    mem_bokeh_title: 'ボケ味 (Bokeh)', mem_bokeh_sub: '美しい浅い被写界深度',
    mem_places_title: '最近の場所', mem_places_sub: '{n} 件のマップ地点', mem_places_sub_default: '旅行先のマップ地点',
    resume_unfinished: '⏸ 未完了のスキャンが見つかりました ({cached}/{total} 枚) — 「{resume}」で続行、または「{rescan}」でやり直せます。',
    resume_cached: '💾 このフォルダのキャッシュが見つかりました ({cached} 枚) — 「{start}」で再利用、または「{rescan}」で再解析します。',
    btn_sec_personalize: '🎨 AI 秘書プロフィール設定',
    btn_upload_sec_avatar: '📷 アバター画像をアップロード (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ 初期画像に戻す',
    lbl_set_time_gap: '⏱ 連写グループ化の最大時間間隔',
    set_gap_5: '⚡ 5分 (連続撮影)',
    set_gap_15: '🕒 15分 (同じイベント)',
    set_gap_20: '✨ 20分 (おすすめ・標準)',
    set_gap_30: '🕓 30分 (同じ場所)',
    set_gap_60: '🕐 60分 (同じ時間帯)',
    lbl_export_grouping: '🗂️ スマート旅行・日付グループ分け (出力サブフォルダ)',
    grp_flat: '📁 標準 (カテゴリフォルダのみ)',
    grp_date: '📅 日付別グループ (YYYY-MM-DD)',
    grp_month: '🗓️ 月別グループ (YYYY-MM)',
    grp_trip: '✈️ スマート旅行グループ (EXIF 時間差)',
    feedback_btn: '🐛 不具合 / 要望',
    fb_modal_title: '🐛 不具合報告 / 機能アイデア',
    fb_category: 'カテゴリ',
    fb_cat_bug: '🐞 不具合報告',
    fb_cat_idea: '💡 機能アイデア',
    fb_cat_other: '💬 その他',
    fb_subject: '件名',
    fb_subject_ph: '問題やアイデアの概要...',
    fb_desc: '詳細',
    fb_desc_ph: '再現手順や改善したい点をご記入ください...',
    fb_include_sys: 'システム診断情報を自動添付（バージョン・言語・状態）',
    fb_sys_preview: 'システム診断情報：',
    fb_copy_btn: '📋 コピー',
    fb_email_btn: '✉️ メール',
    fb_save_btn: '📨 開発者に送信',
    fb_close_btn: '閉じる',
    fb_copied_toast: 'レポートをコピーしました',
    fb_saved_toast: '開発者にフィードバックを送信しました',
    score_sharpness: '鮮明度',
    score_eyes: '目',
    score_eye_open: '開眼',
    score_eye_closed: '閉眼',
    score_squint_smile: '笑顔の細め（保持）',
    score_no_face: '顔なし',
    score_exposure: '明るさ',
    score_quality: '品質スコア',
    score_decision: '判定基準',
    fin_conflicts_title: '⚠️ ファイル名の重複を検出',
    fin_no_conflicts: '✅ ファイル名の重複なし',
    fin_undo_last: '↩️ 直前の整理を元に戻す (Undo)',
    trash_summary_fmt: '{n} 件 ({size}) • 残り最低 {d} 日',
    trash_empty_state: 'ゴミ箱は空です',
    trash_days_left: '残り {d} 日',
    trash_restore_btn: '復元',
    trash_load_more: 'さらに読み込む ({v} / {t} 件)',
    trash_empty_confirm_title: 'ゴミ箱を空にする',
    trash_empty_confirm_msg: 'ゴミ箱内のすべての項目を完全に削除しますか？',
    trash_confirm_ok: 'ゴミ箱を空にする',
    trash_confirm_cancel: 'キャンセル',
    trash_emptied_toast: 'ゴミ箱を空にしました',
    trash_restored_toast: '復元しました'
  },
  ko: {
    theme_light: '☀️ 라이트', theme_dark: '🌙 다크', quit_btn: '종료',
    state_idle: '준비됨', state_running: '스캔 중...', state_paused: '일시정지', state_stopping: '중지 중...',
    sec_folder: '📁 1. 사진 폴더 선택', btn_browse: '📂 찾아보기', btn_choose: '📂 선택',
    lbl_input_dir: '원본 사진 폴더 (Input)', ph_input_dir: '사진 폴더 선택 예: C:\\Users\\...\\Pictures',
    lbl_output_dir: '출력 폴더 (Copy / Move)',
    sec_ai: '⚡ 2. AI 작업 및 설정',
    task1_name: '1. 흐림 / 눈감음 사진 감지', task1_desc: 'OpenCV 선명도 분석 및 MediaPipe AI 눈감음 감지',
    task2_name: '2. 중복 사진 찾기', task2_desc: 'Perceptual Hash로 중복/유사 사진 감지',
    task3_name: '3. 연사 그룹화 및 베스트 픽', task3_desc: 'AI로 연사 사진을 묶고 가장 선명한 베스트 샷 자동 추천',
    lbl_blur_thresh: '흐림 기준값 (높을수록 엄격)',
    preset_relaxed: '🟢 여유 (60)', preset_standard: '🔵 표준 (100)', preset_strict: '🟠 엄격 (160)',
    lbl_blur_mode: '흐림 분류 모드', lbl_bokeh_sens: '보케 민감도 (Bokeh Sensitivity)', bokeh_sens_low: '낮음 (관대)', bokeh_sens_medium: '중간 (기본값)', bokeh_sens_high: '높음 (엄격)',
    blur_opt_bokeh: '✨ 보케·배경 흐림 보호 (권장)', blur_opt_strict: '🎯 모든 수준 엄격 분류', blur_opt_shake: '💨 흔들림·전체 초점 이탈만',
    lbl_file_mode: '파일 처리 모드', mode_inplace: '⚡ 복사 없음', mode_copy: '복사 (Copy)', mode_move: '이동 (Move)',
    hint_inplace: '✨ 권장: 복사본을 만들지 않아 용량을 100% 절약합니다.',
    hint_copy: '복사 모드는 출력 폴더에 사본을 생성합니다.', hint_move: '이동 모드는 출력 폴더로 이동합니다.',
    sec_run: '🚀 3. 스캔 제어 및 진행률', btn_load_cache: '📂 캐시 불러오기', btn_open_gallery: '🖼 갤러리 열기',
    lbl_progress: '스캔 진행률', status_ready_hint: '준비됨 — 왼쪽에서 폴더를 선택한 뒤 시작을 누르세요.',
    tele_elapsed: '⏱ 경과 시간', tele_remaining: '⏳ 남은 시간', tele_est_total: '🕒 예상 총시간·완료', tele_speed: '⚡ 처리 속도', tele_avg_speed: '⚡ 평균 속도',
    tele_pps: '장/초', tele_finish_at: '완료 예정', tele_total_prefix: '총', tele_done_summary: '✅ 스캔 완료', tele_paused_tag: '일시정지',
    tele_unit_h: '시간', tele_unit_m: '분', tele_unit_s: '초',
    stat_blurry: '흐림/눈감음', stat_dup: '중복', stat_set: '연사 세트', stat_best: '베스트 픽',
    cat_blurry: '흐림', cat_dup: '중복', cat_set: '세트', cat_best: '베스트',
    guide_title: '💡 간단한 3단계 사용법',
    guide_s1_t: '1. 폴더 선택', guide_s1_d: '"📂 선택" 또는 상단 빠른 폴더 클릭',
    guide_s2_t: '2. 스캔 시작', guide_s2_d: 'AI가 흐림·중복·연사 자동 분류',
    guide_s3_t: '3. 확인 및 정리', guide_s3_d: '카드를 클릭해 갤러리에서 30일 휴지통으로 이동',
    gal_sel_all: '전체 선택', gal_sel_none: '선택 해제', gal_finalize: '🧹 정리 마무리: 남은 사진 복원 및 사본 정리',
    gal_prev: '◀ 이전', gal_next: '다음 ▶', gal_empty: '아직 이 카테고리에 사진이 없습니다.',
    gal_to_trash: '🗑 30일 휴지통으로', gal_del_perm: '❌ 영구 삭제', gal_ios_del: '🍎 iPhone 사진에서 삭제',
    trash_title: '🗑 30일 휴지통', trash_empty_short: '비어 있음', trash_empty_btn: '휴지통 비우기', trash_empty_list: '휴지통이 비어 있습니다',
    hist_search_ph: '🔍 폴더 또는 파일명 검색...', hist_clear_all: '🗑 전체 삭제', hist_empty_list: '스캔 기록이 없습니다',
    kbd_hint: '⌨️ 단축키: ← / → 이동 • Space 선택 • Esc 닫기', tab_update: '🔄 앱 업데이트',
    upd_modal_title: '🎉 새 버전이 출시되었습니다!', upd_current: '현재', upd_recommend: '최신 수정 및 기능을 위해 업데이트를 권장합니다.',
    upd_later: '나중에', upd_settings: '⚙ 설정', upd_now_btn: '⬇ 지금 업데이트',
    zoom_close: '✕ 닫기', zoom_select: '선택', zoom_save: '⬇ 저장',
    br_title: '📂 사진 폴더 선택', br_this_pc: '💻 내 PC (모든 드라이브)', br_up: '⬆ 상위 폴더', br_win_dlg: '🖥 Windows 창', br_cancel: '취소', br_use: '✓ 이 폴더 사용',
    geo_switch_btn: '✓ 한국어로 변경',
    font_group_label: '글자 크기', font_dec_title: '글자 축소 (A-)', font_inc_title: '글자 확대 (A+)', font_reset_title: '탭하여 100%로 초기화',
    font_lvl_100: '보통', font_lvl_115: '크게', font_lvl_130: '아주 크게', font_lvl_150: '최대', font_toast_prefix: '🔤 글자 크기',
    nav_collections: '컬렉션',
    top_search_ph: '사진, 장소, 인물, 보케, 날짜 검색 또는 AI 비서에게 질문 (Enter)...',
    top_search_btn: '검색', top_sec_chat: 'AI 비서',
    gender_female: '👩 여성', gender_male: '👨 남성',
    memories_title: '🌈 추억 & AI 하이라이트', memories_view_all: '전체 컬렉션 보기 ➜',
    mem_best_title: '베스트 픽', mem_best_sub: 'AI가 선별한 가장 선명한 사진',
    mem_golden_title: '골든 아워', mem_golden_sub: '따뜻한 일출과 일몰의 순간',
    mem_selfie_title: '셀피 & 미소', mem_selfie_sub: '눈을 뜬 선명한 인물 사진',
    mem_bokeh_title: '보케 & 인물 심도', mem_bokeh_sub: '아름다운 배경 흐림 효과',
    mem_places_title: '최근 장소', mem_places_sub: '{n}개 위치 기록됨', mem_places_sub_default: '기록된 여행 장소',
    resume_unfinished: '⏸ 중단된 스캔 발견 ({cached}/{total}장) — "{resume}"로 이어서 하거나 "{rescan}"으로 다시 시작하세요.',
    resume_cached: '💾 캐시된 스캔 발견 ({cached}장) — "{start}"로 캐시를 사용하거나 "{rescan}"으로 다시 분석하세요.',
    btn_sec_personalize: '🎨 AI 비서 프로필 설정',
    btn_upload_sec_avatar: '📷 아바타 업로드 (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ 기본 이미지 복원',
    lbl_set_time_gap: '⏱ 연사 그룹화 최대 시간 간격',
    set_gap_5: '⚡ 5분 (연속 촬영)',
    set_gap_15: '🕒 15분 (같은 활동)',
    set_gap_20: '✨ 20분 (추천 기본값)',
    set_gap_30: '🕓 30분 (같은 장소)',
    set_gap_60: '🕐 60분 (같은 시간대)',
    lbl_export_grouping: '🗂️ 스마트 여행·날짜 그룹화 (하위 폴더)',
    grp_flat: '📁 기본 (카테고리 폴더만)',
    grp_date: '📅 날짜별 그룹 (YYYY-MM-DD)',
    grp_month: '🗓️ 월별 그룹 (YYYY-MM)',
    grp_trip: '✈️ 스마트 여행 그룹화 (EXIF 시간 간격)',
    feedback_btn: '🐛 오류 / 제안',
    fb_modal_title: '🐛 버그 신고 / 아이디어 제안',
    fb_category: '분류',
    fb_cat_bug: '🐞 버그 신고',
    fb_cat_idea: '💡 기능 제안',
    fb_cat_other: '💬 기타',
    fb_subject: '제목',
    fb_subject_ph: '문제 또는 아이디어 요약...',
    fb_desc: '세부 내용',
    fb_desc_ph: '재현 방법이나 개선 사항을 입력하세요...',
    fb_include_sys: '기본 시스템 진단 정보 자동 첨부 (버전, 언어, 상태)',
    fb_sys_preview: '시스템 진단 정보:',
    fb_copy_btn: '📋 내용 복사',
    fb_email_btn: '✉️ 이메일',
    fb_save_btn: '📨 개발자에게 전송',
    fb_close_btn: '닫기',
    fb_copied_toast: '보고서가 복사되었습니다',
    fb_saved_toast: '개발자에게 피드백이 전송되었습니다',
    score_sharpness: '선명도',
    score_eyes: '눈 상태',
    score_eye_open: '눈 뜸',
    score_eye_closed: '눈 감음',
    score_squint_smile: '웃는 눈 (유지)',
    score_no_face: '얼굴 없음',
    score_exposure: '밝기',
    score_quality: '품질 점수',
    score_decision: '판정 기준',
    fin_conflicts_title: '⚠️ 파일명 충돌 감지',
    fin_no_conflicts: '✅ 파일명 충돌 없음',
    fin_undo_last: '↩️ 마지막 정리 실행 취소 (Undo)',
    trash_summary_fmt: '{n}개 파일 ({size}) • 최소 {d}일 남음',
    trash_empty_state: '휴지통이 비어 있습니다',
    trash_days_left: '{d}일 남음',
    trash_restore_btn: '복원',
    trash_load_more: '더 보기 ({v} / {t}개 파일)',
    trash_empty_confirm_title: '휴지통 비우기',
    trash_empty_confirm_msg: '휴지통의 모든 항목을 영구 삭제하시겠습니까?',
    trash_confirm_ok: '휴지통 비우기',
    trash_confirm_cancel: '취소',
    trash_emptied_toast: '휴지통을 비웠습니다',
    trash_restored_toast: '복원되었습니다'
  },
  es: {
    theme_light: '☀️ Claro', theme_dark: '🌙 Oscuro', quit_btn: 'Salir',
    state_idle: 'Listo', state_running: 'Escaneando...', state_paused: 'Pausado', state_stopping: 'Deteniendo...',
    sec_folder: '📁 1. Seleccionar carpeta', btn_browse: '📂 Explorar', btn_choose: '📂 Elegir',
    lbl_input_dir: 'Carpeta de origen (Input)', ph_input_dir: 'Selecciona una carpeta, ej. C:\\Users\\...\\Pictures',
    lbl_output_dir: 'Carpeta de salida (Copy / Move)',
    sec_ai: '⚡ 2. Tareas y ajustes de IA',
    task1_name: '1. Detectar fotos borrosas / ojos cerrados', task1_desc: 'Nitidez con OpenCV y ojos cerrados con MediaPipe AI',
    task2_name: '2. Buscar duplicados', task2_desc: 'Detecta fotos idénticas o casi duplicadas con Perceptual Hash',
    task3_name: '3. Agrupar ráfagas y mejores fotos', task3_desc: 'Agrupa tomas similares y elige la foto más nítida',
    lbl_blur_thresh: 'Umbral de desenfoque (más alto = más estricto)',
    preset_relaxed: '🟢 Suave (60)', preset_standard: '🔵 Estándar (100)', preset_strict: '🟠 Estricto (160)',
    lbl_blur_mode: 'Modo de desenfoque', lbl_bokeh_sens: 'Sensibilidad Bokeh', bokeh_sens_low: 'Baja (suave)', bokeh_sens_medium: 'Media (predeterminado)', bokeh_sens_high: 'Alta (estricta)', blur_opt_bokeh: '✨ Proteger bokeh y retrato (Recomendado)',
    blur_opt_strict: '🎯 Estricto en todos los niveles', blur_opt_shake: '💨 Solo movimiento y desenfoque total',
    lbl_file_mode: 'Modo de archivos', mode_inplace: '⚡ Sin copias', mode_copy: 'Copiar', mode_move: 'Mover',
    hint_inplace: '✨ Recomendado: ahorra 100% de espacio manteniendo las buenas en su carpeta original.',
    hint_copy: 'Copia los resultados en la carpeta de salida.', hint_move: 'Mueve los archivos a la carpeta de salida.',
    sec_run: '🚀 3. Control y progreso', btn_load_cache: '📂 Cargar caché', btn_open_gallery: '🖼 Abrir galería',
    lbl_progress: 'Progreso del escaneo', status_ready_hint: 'Listo — elige una carpeta a la izquierda y pulsa Iniciar.',
    tele_elapsed: '⏱ Transcurrido', tele_remaining: '⏳ Restante', tele_est_total: '🕒 Total est. y fin', tele_speed: '⚡ Velocidad', tele_avg_speed: '⚡ Vel. media',
    tele_pps: 'fotos/s', tele_finish_at: 'Fin', tele_total_prefix: 'Total', tele_done_summary: '✅ Completado', tele_paused_tag: 'Pausado',
    tele_unit_h: 'h', tele_unit_m: 'm', tele_unit_s: 's',
    stat_blurry: 'Borrosas', stat_dup: 'Duplicadas', stat_set: 'Ráfagas', stat_best: 'Mejores',
    cat_blurry: 'Borrosas', cat_dup: 'Duplicadas', cat_set: 'Ráfagas', cat_best: 'Mejores',
    guide_title: '💡 Guía rápida en 3 pasos',
    guide_s1_t: '1. Elige carpeta', guide_s1_d: 'Pulsa "📂 Elegir" o una carpeta rápida',
    guide_s2_t: '2. Inicia escaneo', guide_s2_d: 'La IA detecta borrosas, duplicadas y ráfagas',
    guide_s3_t: '3. Revisa y limpia', guide_s3_d: 'Abre la galería y mueve descartes a la papelera de 30 días',
    gal_sel_all: 'Seleccionar todo', gal_sel_none: 'Limpiar selección', gal_finalize: '🧹 Finalizar y limpiar copias',
    gal_prev: '◀ Ant.', gal_next: 'Sig. ▶', gal_empty: 'No hay fotos en esta categoría aún.',
    gal_to_trash: '🗑 Papelera 30 días', gal_del_perm: '❌ Eliminar', gal_ios_del: '🍎 Eliminar en iPhone',
    trash_title: '🗑 Papelera de 30 días', trash_empty_short: 'Vacía', trash_empty_btn: 'Vaciar papelera', trash_empty_list: 'La papelera está vacía',
    hist_search_ph: '🔍 Buscar carpeta o archivo...', hist_clear_all: '🗑 Borrar todo', hist_empty_list: 'Sin historial aún',
    kbd_hint: '⌨️ Teclas: ← / → Siguiente • Space Marcar • Esc Cerrar', tab_update: '🔄 Actualizar app',
    upd_modal_title: '🎉 ¡Nueva versión disponible!', upd_current: 'Actual', upd_recommend: 'Se recomienda actualizar para obtener mejoras.',
    upd_later: 'Más tarde', upd_settings: '⚙ Ajustes', upd_now_btn: '⬇ Actualizar',
    zoom_close: '✕ Cerrar', zoom_select: 'Seleccionar', zoom_save: '⬇ Guardar',
    br_title: '📂 Seleccionar carpeta', br_this_pc: '💻 Este equipo', br_up: '⬆ Subir nivel', br_win_dlg: '🖥 Diálogo Windows', br_cancel: 'Cancelar', br_use: '✓ Usar esta carpeta',
    geo_switch_btn: '✓ Cambiar a Español',
    font_group_label: 'Tamaño de texto', font_dec_title: 'Reducir texto (A-)', font_inc_title: 'Aumentar texto (A+)', font_reset_title: 'Toca para restablecer al 100%',
    font_lvl_100: 'Normal', font_lvl_115: 'Grande', font_lvl_130: 'Muy grande', font_lvl_150: 'Extra grande', font_toast_prefix: '🔤 Tamaño de texto',
    nav_collections: 'Colecciones',
    top_search_ph: 'Buscar fotos, lugares, personas, bokeh, fechas o preguntar al Asistente IA...',
    top_search_btn: 'Buscar', top_sec_chat: 'Asistente IA',
    gender_female: '👩 Mujer', gender_male: '👨 Hombre',
    memories_title: '🌈 Recuerdos y destacados IA', memories_view_all: 'Ver todas las colecciones ➜',
    mem_best_title: 'Mejores fotos', mem_best_sub: 'Las tomas más nítidas seleccionadas por IA',
    mem_golden_title: 'Hora dorada', mem_golden_sub: 'Momentos cálidos de amanecer y atardecer',
    mem_selfie_title: 'Selfies y rostros', mem_selfie_sub: 'Retratos nítidos con ojos abiertos',
    mem_bokeh_title: 'Bokeh y retrato', mem_bokeh_sub: 'Desenfoque artístico de fondo',
    mem_places_title: 'Lugares recientes', mem_places_sub: '{n} ubicaciones registradas', mem_places_sub_default: 'Ubicaciones de viaje',
    resume_unfinished: '⏸ Escaneo sin terminar ({cached}/{total} fotos) — pulsa "{resume}" para continuar o "{rescan}" para reiniciar.',
    resume_cached: '💾 Caché encontrada ({cached} fotos) — pulsa "{start}" para reutilizar o "{rescan}" para reanalizar.',
    btn_sec_personalize: '🎨 Personalizar Asistente IA',
    btn_upload_sec_avatar: '📷 Subir Avatar (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ Restablecer Avatar',
    lbl_set_time_gap: '⏱ Ventana máxima de ráfaga',
    set_gap_5: '⚡ 5 min (Ráfaga rápida)',
    set_gap_15: '🕒 15 min (Misma actividad)',
    set_gap_20: '✨ 20 min (Recomendado)',
    set_gap_30: '🕓 30 min (Mismo lugar)',
    set_gap_60: '🕐 60 min (Misma sesión)',
    lbl_export_grouping: '🗂️ Agrupación inteligente por viaje/fecha',
    grp_flat: '📁 Estándar (Solo carpetas de categoría)',
    grp_date: '📅 Agrupar por fecha (YYYY-MM-DD)',
    grp_month: '🗓️ Agrupar por mes (YYYY-MM)',
    grp_trip: '✈️ Agrupar por viaje inteligente (EXIF)',
    feedback_btn: '🐛 Reportar / Idea',
    fb_modal_title: '🐛 Reportar problema / Idea',
    fb_category: 'Categoría',
    fb_cat_bug: '🐞 Error / Bug',
    fb_cat_idea: '💡 Idea de función',
    fb_cat_other: '💬 Otro',
    fb_subject: 'Asunto',
    fb_subject_ph: 'Resumen breve del problema o idea...',
    fb_desc: 'Detalles',
    fb_desc_ph: 'Describe los pasos o lo que te gustaría mejorar...',
    fb_include_sys: 'Adjuntar diagnóstico del sistema (versión, idioma, estado)',
    fb_sys_preview: 'Diagnóstico del sistema:',
    fb_copy_btn: '📋 Copiar informe',
    fb_email_btn: '✉️ Correo',
    fb_save_btn: '📨 Enviar al desarrollador',
    fb_close_btn: 'Cerrar',
    fb_copied_toast: 'Informe copiado al portapapeles',
    fb_saved_toast: 'Comentarios enviados al desarrollador',
    score_sharpness: 'Nitidez',
    score_eyes: 'Ojos',
    score_eye_open: 'Abiertos',
    score_eye_closed: 'Cerrados',
    score_squint_smile: 'Sonrisa entrecerrada (Conservada)',
    score_no_face: 'Sin rostro',
    score_exposure: 'Brillo',
    score_quality: 'Calidad',
    score_decision: 'Criterio',
    fin_conflicts_title: '⚠️ Conflictos de nombres detectados',
    fin_no_conflicts: '✅ Sin conflictos de nombres',
    fin_undo_last: '↩️ Deshacer última organización',
    trash_summary_fmt: '{n} archivos ({size}) • Al menos {d} días restantes',
    trash_empty_state: 'La papelera está vacía',
    trash_days_left: '{d} días restantes',
    trash_restore_btn: 'Restaurar',
    trash_load_more: 'Cargar más ({v} / {t} archivos)',
    trash_empty_confirm_title: 'Vaciar papelera',
    trash_empty_confirm_msg: '¿Vaciar permanentemente todos los elementos de la papelera?',
    trash_confirm_ok: 'Vaciar papelera',
    trash_confirm_cancel: 'Cancelar',
    trash_emptied_toast: 'Papelera vaciada',
    trash_restored_toast: 'Restaurado'
  },
  fr: {
    theme_light: '☀️ Clair', theme_dark: '🌙 Sombre', quit_btn: 'Quitter',
    state_idle: 'Prêt', state_running: 'Analyse...', state_paused: 'En pause', state_stopping: 'Arrêt...',
    sec_folder: '📁 1. Choisir un dossier', btn_browse: '📂 Parcourir', btn_choose: '📂 Choisir',
    lbl_input_dir: 'Dossier source (Input)', ph_input_dir: 'Choisir un dossier, ex. C:\\Users\\...\\Pictures',
    lbl_output_dir: 'Dossier de sortie (Copy / Move)',
    sec_ai: '⚡ 2. Tâches et réglages IA',
    task1_name: '1. Détecter flou & yeux fermés', task1_desc: 'Netteté OpenCV et détection des yeux MediaPipe IA',
    task2_name: '2. Trouver les doublons', task2_desc: 'Détecte les photos identiques ou similaires (pHash)',
    task3_name: '3. Grouper les rafales & Meilleurs choix', task3_desc: 'Regroupe les rafales et recommande la photo la plus nette',
    lbl_blur_thresh: 'Seuil de flou (plus haut = plus strict)',
    preset_relaxed: '🟢 Souple (60)', preset_standard: '🔵 Standard (100)', preset_strict: '🟠 Strict (160)',
    lbl_blur_mode: 'Mode de détection du flou', lbl_bokeh_sens: 'Sensibilité Bokeh', bokeh_sens_low: 'Faible (souple)', bokeh_sens_medium: 'Moyen (défaut)', bokeh_sens_high: 'Élevé (strict)', blur_opt_bokeh: '✨ Protéger le bokeh & portrait (Recommandé)',
    blur_opt_strict: '🎯 Strict à tous les niveaux', blur_opt_shake: '💨 Flou de bougé / hors focus uniquement',
    lbl_file_mode: 'Mode de fichiers', mode_inplace: '⚡ Sur place (Sans copie)', mode_copy: 'Copier', mode_move: 'Déplacer',
    hint_inplace: '✨ Recommandé : économise 100 % d’espace en gardant vos bonnes photos sur place.',
    hint_copy: 'Copie les photos triées dans le dossier de sortie.', hint_move: 'Déplace les photos dans le dossier de sortie.',
    sec_run: '🚀 3. Contrôles et progression', btn_load_cache: '📂 Charger le cache', btn_open_gallery: '🖼 Ouvrir galerie',
    lbl_progress: 'Progression', status_ready_hint: 'Prêt — choisissez un dossier à gauche puis cliquez sur Démarrer.',
    tele_elapsed: '⏱ Écoulé', tele_remaining: '⏳ Restant', tele_est_total: '🕒 Total est. & Fin', tele_speed: '⚡ Vitesse', tele_avg_speed: '⚡ Vitesse moy.',
    tele_pps: 'photos/s', tele_finish_at: 'Fin', tele_total_prefix: 'Total', tele_done_summary: '✅ Terminé', tele_paused_tag: 'En pause',
    tele_unit_h: 'h', tele_unit_m: 'min', tele_unit_s: 's',
    stat_blurry: 'Floues', stat_dup: 'Doublons', stat_set: 'Séries', stat_best: 'Meilleures',
    cat_blurry: 'Floues', cat_dup: 'Doublons', cat_set: 'Séries', cat_best: 'Best',
    guide_title: '💡 Guide rapide en 3 étapes',
    guide_s1_t: '1. Choisir dossier', guide_s1_d: 'Cliquez sur « 📂 Choisir » ou un dossier rapide',
    guide_s2_t: '2. Lancer scan', guide_s2_d: 'L’IA trie les photos floues, doublons et rafales',
    guide_s3_t: '3. Vérifier', guide_s3_d: 'Ouvrez la galerie et déplacez vers la corbeille 30 jours',
    gal_sel_all: 'Tout sélectionner', gal_sel_none: 'Effacer', gal_finalize: '🧹 Finaliser et nettoyer les copies',
    gal_prev: '◀ Préc.', gal_next: 'Suiv. ▶', gal_empty: 'Aucune photo dans cette catégorie.',
    gal_to_trash: '🗑 Corbeille 30 j', gal_del_perm: '❌ Supprimer', gal_ios_del: '🍎 Supprimer sur iPhone',
    trash_title: '🗑 Corbeille 30 jours', trash_empty_short: 'Vide', trash_empty_btn: 'Vider', trash_empty_list: 'Corbeille vide',
    hist_search_ph: '🔍 Rechercher dossier ou fichier...', hist_clear_all: '🗑 Tout effacer', hist_empty_list: 'Aucun historique',
    kbd_hint: '⌨️ Clavier : ← / → Suivant • Espace Choisir • Échap Fermer', tab_update: '🔄 Mise à jour',
    upd_modal_title: '🎉 Nouvelle version disponible !', upd_current: 'Actuelle', upd_recommend: 'Mise à jour recommandée pour les derniers correctifs.',
    upd_later: 'Plus tard', upd_settings: '⚙ Réglages', upd_now_btn: '⬇ Mettre à jour',
    zoom_close: '✕ Fermer', zoom_select: 'Sélectionner', zoom_save: '⬇ Enregistrer',
    br_title: '📂 Choisir un dossier', br_this_pc: '💻 Ce PC (Disques)', br_up: '⬆ Niveau parent', br_win_dlg: '🖥 Fenêtre Windows', br_cancel: 'Annuler', br_use: '✓ Utiliser ce dossier',
    geo_switch_btn: '✓ Passer en Français',
    font_group_label: 'Taille du texte', font_dec_title: 'Réduire le texte (A-)', font_inc_title: 'Agrandir le texte (A+)', font_reset_title: 'Appuyez pour réinitialiser à 100 %',
    font_lvl_100: 'Normal', font_lvl_115: 'Grand', font_lvl_130: 'Très grand', font_lvl_150: 'Extra grand', font_toast_prefix: '🔤 Taille du texte',
    nav_collections: 'Collections',
    top_search_ph: 'Rechercher photos, lieux, personnes, bokeh, dates ou demander à l’Assistant IA...',
    top_search_btn: 'Rechercher', top_sec_chat: 'Assistant IA',
    gender_female: '👩 Femme', gender_male: '👨 Homme',
    memories_title: '🌈 Souvenirs & Temps forts IA', memories_view_all: 'Voir toutes les collections ➜',
    mem_best_title: 'Meilleurs choix', mem_best_sub: 'Les photos les plus nettes choisies par l’IA',
    mem_golden_title: 'Heure dorée', mem_golden_sub: 'Doux moments de lever et coucher du soleil',
    mem_selfie_title: 'Selfies & Visages', mem_selfie_sub: 'Portraits nets les yeux ouverts',
    mem_bokeh_title: 'Bokeh & Portrait', mem_bokeh_sub: 'Flou d’arrière-plan artistique',
    mem_places_title: 'Lieux récents', mem_places_sub: '{n} lieux cartographiés', mem_places_sub_default: 'Lieux de voyage',
    resume_unfinished: '⏸ Analyse inachevée ({cached}/{total} photos) — cliquez sur « {resume} » pour continuer ou « {rescan} ».',
    resume_cached: '💾 Cache trouvé ({cached} photos) — cliquez sur « {start} » pour réutiliser ou « {rescan} ».',
    btn_sec_personalize: '🎨 Personnaliser l’Assistant IA',
    btn_upload_sec_avatar: '📷 Importer Avatar (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ Réinitialiser Avatar',
    lbl_set_time_gap: '⏱ Fenêtre temporelle des rafales',
    set_gap_5: '⚡ 5 min (Rafale rapide)',
    set_gap_15: '🕒 15 min (Même activité)',
    set_gap_20: '✨ 20 min (Recommandé)',
    set_gap_30: '🕓 30 min (Même lieu)',
    set_gap_60: '🕐 60 min (Même session)',
    lbl_export_grouping: '🗂️ Regroupement intelligent voyage/date',
    grp_flat: '📁 Standard (Dossiers de catégorie uniquement)',
    grp_date: '📅 Grouper par date (YYYY-MM-DD)',
    grp_month: '🗓️ Grouper par mois (YYYY-MM)',
    grp_trip: '✈️ Regroupement intelligent par voyage (EXIF)',
    feedback_btn: '🐛 Signaler / Idée',
    fb_modal_title: '🐛 Signaler un bug / Suggérer une idée',
    fb_category: 'Catégorie',
    fb_cat_bug: '🐞 Bug',
    fb_cat_idea: '💡 Idée de fonctionnalité',
    fb_cat_other: '💬 Autre',
    fb_subject: 'Sujet',
    fb_subject_ph: 'Résumé rapide du problème ou de l\'idée...',
    fb_desc: 'Détails',
    fb_desc_ph: 'Décrivez les étapes ou votre suggestion...',
    fb_include_sys: 'Joindre le diagnostic système (version, langue, état)',
    fb_sys_preview: 'Diagnostic système :',
    fb_copy_btn: '📋 Copier le rapport',
    fb_email_btn: '✉️ E-mail',
    fb_save_btn: '📨 Envoyer au développeur',
    fb_close_btn: 'Fermer',
    fb_copied_toast: 'Rapport copié dans le presse-papiers',
    fb_saved_toast: 'Commentaires envoyés au développeur',
    score_sharpness: 'Netteté',
    score_eyes: 'Yeux',
    score_eye_open: 'Ouverts',
    score_eye_closed: 'Fermés',
    score_squint_smile: 'Sourire plissé (Conservé)',
    score_no_face: 'Aucun visage',
    score_exposure: 'Luminosité',
    score_quality: 'Qualité',
    score_decision: 'Critère',
    fin_conflicts_title: '⚠️ Conflits de noms détectés',
    fin_no_conflicts: '✅ Aucun conflit de nom',
    fin_undo_last: '↩️ Annuler la dernière organisation',
    trash_summary_fmt: '{n} fichiers ({size}) • Au moins {d} jours restants',
    trash_empty_state: 'La corbeille est vide',
    trash_days_left: '{d} jours restants',
    trash_restore_btn: 'Restaurer',
    trash_load_more: 'Charger plus ({v} / {t} fichiers)',
    trash_empty_confirm_title: 'Vider la corbeille',
    trash_empty_confirm_msg: 'Supprimer définitivement tous les éléments de la corbeille ?',
    trash_confirm_ok: 'Vider la corbeille',
    trash_confirm_cancel: 'Annuler',
    trash_emptied_toast: 'Corbeille vidée',
    trash_restored_toast: 'Restauré'
  },
  de: {
    theme_light: '☀️ Hell', theme_dark: '🌙 Dunkel', quit_btn: 'Beenden',
    state_idle: 'Bereit', state_running: 'Scanne...', state_paused: 'Pausiert', state_stopping: 'Stoppe...',
    sec_folder: '📁 1. Foto-Ordner wählen', btn_browse: '📂 Durchsuchen', btn_choose: '📂 Wählen',
    lbl_input_dir: 'Quellordner (Input)', ph_input_dir: 'Ordner wählen, z. B. C:\\Users\\...\\Pictures',
    lbl_output_dir: 'Zielordner (Copy / Move)',
    sec_ai: '⚡ 2. KI-Aufgaben & Einstellungen',
    task1_name: '1. Unscharfe Fotos & geschlossene Augen', task1_desc: 'Schärfeanalyse mit OpenCV & Augenerkennung mit MediaPipe KI',
    task2_name: '2. Duplikate finden', task2_desc: 'Erkennt identische & sehr ähnliche Fotos per Perceptual Hash',
    task3_name: '3. Serienbilder gruppieren & Beste wählen', task3_desc: 'Gruppiert Serienaufnahmen und wählt automatisch das schärfste Foto',
    lbl_blur_thresh: 'Unschärfe-Schwelle (höher = strenger)',
    preset_relaxed: '🟢 Locker (60)', preset_standard: '🔵 Standard (100)', preset_strict: '🟠 Streng (160)',
    lbl_blur_mode: 'Unschärfe-Modus', lbl_bokeh_sens: 'Bokeh-Empfindlichkeit', bokeh_sens_low: 'Niedrig (locker)', bokeh_sens_medium: 'Mittel (Standard)', bokeh_sens_high: 'Hoch (streng)', blur_opt_bokeh: '✨ Bokeh & Porträt schützen (Empfohlen)',
    blur_opt_strict: '🎯 Alle Stufen streng prüfen', blur_opt_shake: '💨 Nur Verwacklung & total unscharf',
    lbl_file_mode: 'Dateimodus', mode_inplace: '⚡ Direkt (Ohne Kopie)', mode_copy: 'Kopieren', mode_move: 'Verschieben',
    hint_inplace: '✨ Empfohlen: spart 100 % Speicherplatz — gute Fotos bleiben im Originalordner.',
    hint_copy: 'Kopiert sortierte Fotos in den Zielordner.', hint_move: 'Verschiebt Fotos in den Zielordner.',
    sec_run: '🚀 3. Steuerung & Fortschritt', btn_load_cache: '📂 Cache laden', btn_open_gallery: '🖼 Galerie öffnen',
    lbl_progress: 'Scan-Fortschritt', status_ready_hint: 'Bereit — wählen Sie links einen Ordner und klicken Sie auf Starten.',
    tele_elapsed: '⏱ Vergangen', tele_remaining: '⏳ Verbleibend', tele_est_total: '🕒 Gesamt & Ende', tele_speed: '⚡ Tempo', tele_avg_speed: '⚡ Ø Tempo',
    tele_pps: 'Fotos/s', tele_finish_at: 'Fertig', tele_total_prefix: 'Gesamt', tele_done_summary: '✅ Abgeschlossen', tele_paused_tag: 'Pausiert',
    tele_unit_h: 'Std.', tele_unit_m: 'Min.', tele_unit_s: 'Sek.',
    stat_blurry: 'Unscharf', stat_dup: 'Duplikate', stat_set: 'Serien', stat_best: 'Beste',
    cat_blurry: 'Unscharf', cat_dup: 'Duplikate', cat_set: 'Serien', cat_best: 'Beste',
    guide_title: '💡 Kurzanleitung in 3 Schritten',
    guide_s1_t: '1. Ordner wählen', guide_s1_d: 'Auf „📂 Wählen“ oder einen Schnellordner klicken',
    guide_s2_t: '2. Scan starten', guide_s2_d: 'KI erkennt Unschärfe, Duplikate & Serien',
    guide_s3_t: '3. Prüfen & aufräumen', guide_s3_d: 'Karte anklicken und in den 30-Tage-Papierkorb verschieben',
    gal_sel_all: 'Alle wählen', gal_sel_none: 'Auswahl aufheben', gal_finalize: '🧹 Abschließen & Kopien bereinigen',
    gal_prev: '◀ Zurück', gal_next: 'Weiter ▶', gal_empty: 'Noch keine Fotos in dieser Kategorie.',
    gal_to_trash: '🗑 30-Tage-Papierkorb', gal_del_perm: '❌ Endgültig löschen', gal_ios_del: '🍎 Von iPhone löschen',
    trash_title: '🗑 30-Tage-Papierkorb', trash_empty_short: 'Leer', trash_empty_btn: 'Leeren', trash_empty_list: 'Papierkorb ist leer',
    hist_search_ph: '🔍 Ordner oder Datei suchen...', hist_clear_all: '🗑 Alle löschen', hist_empty_list: 'Noch kein Verlauf',
    kbd_hint: '⌨️ Tasten: ← / → Weiter • Leertaste Wählen • Esc Schließen', tab_update: '🔄 App-Update',
    upd_modal_title: '🎉 Neue Version verfügbar!', upd_current: 'Aktuell', upd_recommend: 'Update empfohlen für aktuelle Fehlerbehebungen und Funktionen.',
    upd_later: 'Später', upd_settings: '⚙ Einstellungen', upd_now_btn: '⬇ Jetzt aktualisieren',
    zoom_close: '✕ Schließen', zoom_select: 'Auswählen', zoom_save: '⬇ Speichern',
    br_title: '📂 Foto-Ordner wählen', br_this_pc: '💻 Dieser PC (Laufwerke)', br_up: '⬆ Eine Ebene hoch', br_win_dlg: '🖥 Windows-Dialog', br_cancel: 'Abbrechen', br_use: '✓ Diesen Ordner nutzen',
    geo_switch_btn: '✓ Auf Deutsch umstellen',
    font_group_label: 'Schriftgröße', font_dec_title: 'Text verkleinern (A-)', font_inc_title: 'Text vergrößern (A+)', font_reset_title: 'Tippen zum Zurücksetzen auf 100 %',
    font_lvl_100: 'Normal', font_lvl_115: 'Groß', font_lvl_130: 'Sehr groß', font_lvl_150: 'Extra groß', font_toast_prefix: '🔤 Schriftgröße',
    nav_collections: 'Sammlungen',
    top_search_ph: 'Fotos, Orte, Personen, Bokeh, Daten suchen oder KI-Assistent fragen...',
    top_search_btn: 'Suchen', top_sec_chat: 'KI-Assistent',
    gender_female: '👩 Weiblich', gender_male: '👨 Männlich',
    memories_title: '🌈 Erinnerungen & KI-Highlights', memories_view_all: 'Alle Sammlungen ansehen ➜',
    mem_best_title: 'Beste Auswahl', mem_best_sub: 'Schärfste KI-kuratierte Aufnahmen',
    mem_golden_title: 'Goldene Stunde', mem_golden_sub: 'Warme Sonnenauf- und -untergänge',
    mem_selfie_title: 'Selfies & Gesichter', mem_selfie_sub: 'Scharfe Porträts mit offenen Augen',
    mem_bokeh_title: 'Bokeh & Porträt', mem_bokeh_sub: 'Künstlerische Tiefenschärfe',
    mem_places_title: 'Letzte Orte', mem_places_sub: '{n} erfasste Orte', mem_places_sub_default: 'Erfasste Reiseorte',
    resume_unfinished: '⏸ Unvollständiger Scan ({cached}/{total} Fotos) — „{resume}“ zum Fortsetzen oder „{rescan}“ zum Neustart.',
    resume_cached: '💾 Cache gefunden ({cached} Fotos) — „{start}“ zum Wiederverwenden oder „{rescan}“ zum Neu-Scannen.',
    btn_sec_personalize: '🎨 KI-Assistent anpassen',
    btn_upload_sec_avatar: '📷 Avatar hochladen (JPG/PNG/WebP)',
    btn_reset_sec_avatar: '↺ Avatar zurücksetzen',
    lbl_set_time_gap: '⏱ Max. Zeitfenster für Serienbilder',
    set_gap_5: '⚡ 5 Min. (Schnelle Serie)',
    set_gap_15: '🕒 15 Min. (Gleiche Aktivität)',
    set_gap_20: '✨ 20 Min. (Empfohlen)',
    set_gap_30: '🕓 30 Min. (Gleicher Ort)',
    set_gap_60: '🕐 60 Min. (Gleiche Sitzung)',
    lbl_export_grouping: '🗂️ Intelligente Reise- & Datumsgruppierung',
    grp_flat: '📁 Standard (Nur Kategorieordner)',
    grp_date: '📅 Nach Datum gruppieren (YYYY-MM-DD)',
    grp_month: '🗓️ Nach Monat gruppieren (YYYY-MM)',
    grp_trip: '✈️ Intelligente Reisegruppierung (EXIF)',
    feedback_btn: '🐛 Fehler / Idee',
    fb_modal_title: '🐛 Fehler melden / Idee vorschlagen',
    fb_category: 'Kategorie',
    fb_cat_bug: '🐞 Fehlerbericht',
    fb_cat_idea: '💡 Funktionsidee',
    fb_cat_other: '💬 Sonstiges',
    fb_subject: 'Betreff',
    fb_subject_ph: 'Kurze Zusammenfassung...',
    fb_desc: 'Details',
    fb_desc_ph: 'Beschreiben Sie die Schritte oder Ihren Vorschlag...',
    fb_include_sys: 'Systemdiagnose anhängen (Version, Sprache, Status)',
    fb_sys_preview: 'Systemdiagnose:',
    fb_copy_btn: '📋 Kopieren',
    fb_email_btn: '✉️ E-Mail',
    fb_save_btn: '📨 An Entwickler senden',
    fb_close_btn: 'Schließen',
    fb_copied_toast: 'Bericht in die Zwischenablage kopiert',
    fb_saved_toast: 'Feedback an Entwickler gesendet',
    score_sharpness: 'Schärfe',
    score_eyes: 'Augen',
    score_eye_open: 'Offen',
    score_eye_closed: 'Geschlossen',
    score_squint_smile: 'Lächeln mit Blinzeln (Behalten)',
    score_no_face: 'Kein Gesicht',
    score_exposure: 'Helligkeit',
    score_quality: 'Qualität',
    score_decision: 'Kriterium',
    fin_conflicts_title: '⚠️ Dateinamenskonflikte erkannt',
    fin_no_conflicts: '✅ Keine Dateinamenskonflikte',
    fin_undo_last: '↩️ Letzte Organisation rückgängig',
    trash_summary_fmt: '{n} Dateien ({size}) • Mindestens {d} Tage übrig',
    trash_empty_state: 'Papierkorb ist leer',
    trash_days_left: '{d} Tage übrig',
    trash_restore_btn: 'Wiederherstellen',
    trash_load_more: 'Mehr laden ({v} / {t} Dateien)',
    trash_empty_confirm_title: 'Papierkorb leeren',
    trash_empty_confirm_msg: 'Alle Elemente im Papierkorb endgültig löschen?',
    trash_confirm_ok: 'Papierkorb leeren',
    trash_confirm_cancel: 'Abbrechen',
    trash_emptied_toast: 'Papierkorb geleert',
    trash_restored_toast: 'Wiederhergestellt'
  }
};

function tr(key) {
  const pack = UI_I18N[currentLang] || UI_I18N.en;
  if (pack && pack[key] !== undefined) return pack[key];
  if (I18N[currentLang] && I18N[currentLang][key] !== undefined) return I18N[currentLang][key];
  if (UI_I18N.en && UI_I18N.en[key] !== undefined) return UI_I18N.en[key];
  if (I18N.en && I18N.en[key] !== undefined) return I18N.en[key];
  return key;
}

// Merge optional external language packs loaded from locales/*.json
(function applyExternalLocales() {
  try {
    const ext = window.__EXTERNAL_LOCALES__ || /*__EXTERNAL_LOCALES_JSON__*/ {};
    if (!ext || typeof ext !== 'object') return;
    Object.keys(ext).forEach(code => {
      const pack = ext[code];
      if (!pack || typeof pack !== 'object') return;
      const cleanCode = String(code).trim().toLowerCase();
      if (!cleanCode) return;
      const label = pack._label || pack.lang_name || cleanCode.toUpperCase();
      const strings = Object.assign({}, pack);
      delete strings._label;
      delete strings.lang_name;
      UI_I18N[cleanCode] = Object.assign({}, UI_I18N[cleanCode] || UI_I18N.en || {}, strings);
      I18N[cleanCode] = Object.assign({}, I18N[cleanCode] || I18N.en || {}, strings);
      ['langSelect', 'instLangSelect', 'guideLangSelect'].forEach(selId => {
        const sel = document.getElementById(selId);
        if (sel && !Array.from(sel.options).some(o => o.value === cleanCode)) {
          const opt = document.createElement('option');
          opt.value = cleanCode;
          opt.textContent = label;
          sel.appendChild(opt);
        }
      });
    });
  } catch (e) {}
})();

let currentLang = localStorage.getItem('photoai_lang_v2') || 'en';
let pendingGeoLang = null;
let installPlatform = 'update';
let updateState = null;

function initLanguage() {
  if (!I18N[currentLang]) currentLang = 'en';
  const ua = navigator.userAgent || '';
  if (window.AndroidBridge && window.AndroidBridge.isAndroidApp) installPlatform = 'update';
  else if (/iPhone|iPad|iPod/i.test(ua)) installPlatform = 'ios';
  else if (/Macintosh|Mac OS X/i.test(ua)) installPlatform = 'mac';
  else if (/Windows/i.test(ua)) installPlatform = 'win';
  else installPlatform = 'android';
  setLanguage(currentLang, true);
}

const SCAN_STATUS_I18N = {
  th: {
    ready: 'พร้อมใช้งาน — เลือกโฟลเดอร์รูปภาพแล้วกดเริ่มสแกน',
    scan_exif: 'สแกนไฟล์รูปภาพและอ่านข้อมูล EXIF',
    scan_list: 'สแกนรายชื่อรูปภาพ',
    blur: 'ตรวจความคมชัดและสถานะการหลับตา',
    phash: 'ตรวจสอบภาพซ้ำ (Perceptual Hash)',
    siglip: 'จัดกลุ่มภาพถ่ายต่อเนื่อง (Burst / Sets)',
    best_pick: 'ให้คะแนนคุณภาพและเลือกใบที่ดีที่สุด',
    organize: 'จัดระเบียบไฟล์รูปภาพ',
    copying: 'กำลังคัดลอกรูปภาพ',
    moving: 'กำลังย้ายรูปภาพ',
    resuming: 'กำลังสแกนต่อจากจุดที่ค้างไว้...',
    stopped: 'หยุดการสแกนแล้ว (บันทึกความคืบหน้าลงแคชเรียบร้อย)',
    paused: 'พักการสแกนชั่วคราว (บันทึกความคืบหน้าไว้แล้ว)',
    done_tpl: (n) => `เสร็จสิ้น! สแกนทั้งหมด ${n} รูป`,
    cache_cleared_tpl: (n) => `ล้างแคชเรียบร้อยแล้ว (${n} รายการ) — พร้อมสแกนใหม่`,
    deleting: 'กำลังลบไฟล์...',
    scanning: 'กำลังสแกน...',
    downloading_model: 'กำลังดาวน์โหลดโมเดล AI...',
    loading_model: 'กำลังโหลดโมเดล AI...',
  },
  en: {
    ready: 'Ready — select a photo folder and click Start.',
    scan_exif: 'Scanning photo files & reading EXIF',
    scan_list: 'Scanning photo list',
    blur: 'Checking sharpness & closed eyes',
    phash: 'Detecting duplicate photos (Perceptual Hash)',
    siglip: 'Grouping burst / similar photo sets',
    best_pick: 'Scoring quality & selecting Best Picks',
    organize: 'Organizing photo files',
    copying: 'Copying photos',
    moving: 'Moving photos',
    resuming: 'Resuming scan from saved checkpoint...',
    stopped: 'Scan stopped (progress safely saved to cache)',
    paused: 'Scan paused (progress saved)',
    done_tpl: (n) => `Completed! Scanned ${n} photos`,
    cache_cleared_tpl: (n) => `Cache cleared (${n} items) — ready for a fresh scan`,
    deleting: 'Deleting files...',
    scanning: 'Scanning...',
    downloading_model: 'Downloading AI model...',
    loading_model: 'Loading AI model...',
  },
  zh: {
    ready: '就绪 — 请选择照片文件夹并点击开始扫描。',
    scan_exif: '正在扫描照片文件并读取 EXIF',
    scan_list: '正在扫描照片列表',
    blur: '正在检测清晰度与闭眼状态',
    phash: '正在检测重复照片 (感知哈希)',
    siglip: '正在分组连拍与相似照片',
    best_pick: '正在评分并挑选最佳照片',
    organize: '正在整理照片文件',
    copying: '正在复制照片',
    moving: '正在移动照片',
    resuming: '正在从断点继续扫描...',
    stopped: '已停止扫描（进度已安全保存至缓存）',
    paused: '扫描已暂停（进度已保存）',
    done_tpl: (n) => `完成！共扫描 ${n} 张照片`,
    cache_cleared_tpl: (n) => `已清除缓存（${n} 条）— 可开始全新扫描`,
    deleting: '正在删除文件...',
    scanning: '正在扫描...',
    downloading_model: '正在下载 AI 模型...',
    loading_model: '正在加载 AI 模型...',
  },
  ja: {
    ready: '準備完了 — 写真フォルダを選択して開始を押してください。',
    scan_exif: '写真ファイルをスキャンして EXIF を読込中',
    scan_list: '写真リストをスキャン中',
    blur: '鮮明度と目つむりをチェック中',
    phash: '重複写真を検出中 (パーセプチュアルハッシュ)',
    siglip: '連写・類似ショットをグループ化中',
    best_pick: '画質スコアを評価してベストを選択中',
    organize: '写真ファイルを整理中',
    copying: '写真をコピー中',
    moving: '写真を移動中',
    resuming: '保存ポイントからスキャンを再開中...',
    stopped: 'スキャンを停止しました（進捗はキャッシュに保存済み）',
    paused: 'スキャンを一時停止中（進捗保存済み）',
    done_tpl: (n) => `完了！全 ${n} 枚をスキャンしました`,
    cache_cleared_tpl: (n) => `キャッシュを削除しました（${n} 件）— 新規スキャン可能`,
    deleting: 'ファイルを削除中...',
    scanning: 'スキャン中...',
    downloading_model: 'AI モデルをダウンロード中...',
    loading_model: 'AI モデルを読み込み中...',
  },
  ko: {
    ready: '준비 완료 — 사진 폴더를 선택하고 시작을 누르세요.',
    scan_exif: '사진 파일 스캔 및 EXIF 읽는 중',
    scan_list: '사진 목록 스캔 중',
    blur: '선명도 및 눈 감음 검사 중',
    phash: '중복 사진 검사 중 (퍼셉추얼 해시)',
    siglip: '연사 및 유사 사진 그룹화 중',
    best_pick: '품질 점수 평가 및 베스트 컷 선택 중',
    organize: '사진 파일 정리 중',
    copying: '사진 복사 중',
    moving: '사진 이동 중',
    resuming: '저장된 지점부터 스캔 재개 중...',
    stopped: '스캔 중지됨 (진행 상태가 캐시에 저장되었습니다)',
    paused: '스캔 일시정지됨 (진행 상태 저장됨)',
    done_tpl: (n) => `완료! 총 ${n}장 스캔됨`,
    cache_cleared_tpl: (n) => `캐시 초기화 완료 (${n}개) — 새 스캔 준비됨`,
    deleting: '파일 삭제 중...',
    scanning: '스캔 중...',
    downloading_model: 'AI 모델 다운로드 중...',
    loading_model: 'AI 모델 불러오는 중...',
  },
  es: {
    ready: 'Listo — selecciona una carpeta de fotos y pulsa Iniciar.',
    scan_exif: 'Escaneando fotos y leyendo EXIF',
    scan_list: 'Escaneando lista de fotos',
    blur: 'Comprobando nitidez y ojos cerrados',
    phash: 'Detectando fotos duplicadas (Hash perceptual)',
    siglip: 'Agrupando ráfagas y fotos similares',
    best_pick: 'Evaluando calidad y eligiendo mejores fotos',
    organize: 'Organizando archivos de fotos',
    copying: 'Copiando fotos',
    moving: 'Moviendo fotos',
    resuming: 'Reanudando escaneo desde el punto guardado...',
    stopped: 'Escaneo detenido (progreso guardado en caché)',
    paused: 'Escaneo en pausa (progreso guardado)',
    done_tpl: (n) => `¡Completado! ${n} fotos escaneadas`,
    cache_cleared_tpl: (n) => `Caché borrada (${n} elementos) — listo para escanear`,
    deleting: 'Eliminando archivos...',
    scanning: 'Escaneando...',
    downloading_model: 'Descargando modelo de IA...',
    loading_model: 'Cargando modelo de IA...',
  },
  fr: {
    ready: 'Prêt — sélectionnez un dossier photo puis cliquez sur Démarrer.',
    scan_exif: 'Analyse des photos et lecture EXIF',
    scan_list: 'Analyse de la liste des photos',
    blur: 'Vérification de la netteté et des yeux fermés',
    phash: 'Détection des doublons (Perceptual Hash)',
    siglip: 'Regroupement des rafales et photos similaires',
    best_pick: 'Évaluation qualité et sélection des meilleures photos',
    organize: 'Organisation des fichiers photo',
    copying: 'Copie des photos',
    moving: 'Déplacement des photos',
    resuming: 'Reprise de l\'analyse depuis le point de sauvegarde...',
    stopped: 'Analyse arrêtée (progression enregistrée en cache)',
    paused: 'Analyse en pause (progression sauvegardée)',
    done_tpl: (n) => `Terminé ! ${n} photos analysées`,
    cache_cleared_tpl: (n) => `Cache vidé (${n} éléments) — prêt pour une nouvelle analyse`,
    deleting: 'Suppression des fichiers...',
    scanning: 'Analyse en cours...',
    downloading_model: 'Téléchargement du modèle IA...',
    loading_model: 'Chargement du modèle IA...',
  },
  de: {
    ready: 'Bereit — wähle einen Fotoordner und klicke auf Start.',
    scan_exif: 'Fotos werden gescannt & EXIF gelesen',
    scan_list: 'Fotoliste wird gescannt',
    blur: 'Schärfe & geschlossene Augen werden geprüft',
    phash: 'Duplikate werden erkannt (Perceptual Hash)',
    siglip: 'Serienbilder & ähnliche Fotos werden gruppiert',
    best_pick: 'Qualität wird bewertet & Beste ausgewählt',
    organize: 'Fotodateien werden organisiert',
    copying: 'Fotos werden kopiert',
    moving: 'Fotos werden verschoben',
    resuming: 'Scan wird ab letztem Stand fortgesetzt...',
    stopped: 'Scan gestoppt (Fortschritt im Cache gespeichert)',
    paused: 'Scan pausiert (Fortschritt gespeichert)',
    done_tpl: (n) => `Fertig! ${n} Fotos gescannt`,
    cache_cleared_tpl: (n) => `Cache geleert (${n} Einträge) — bereit für neuen Scan`,
    deleting: 'Dateien werden gelöscht...',
    scanning: 'Wird gescannt...',
    downloading_model: 'KI-Modell wird heruntergeladen...',
    loading_model: 'KI-Modell wird geladen...',
  },
};

function translateScanStatus(rawMsg, lang) {
  const s = String(rawMsg || '').trim();
  const code = String(lang || currentLang || 'en').slice(0, 2).toLowerCase();
  const pack = SCAN_STATUS_I18N[code] || SCAN_STATUS_I18N.en;
  if (!s) return pack.ready;
  if (code === 'th') return s;

  // Preserve trailing "(12/100): filename.jpg" or "(12/100)..." suffixes
  const suffixMatch = s.match(/(\(\s*\d+\s*\/\s*\d+\s*\)(?:\s*:\s*.*|\.\.\.)?)/);
  const suffix = suffixMatch ? (' ' + suffixMatch[1]) : '';

  if (s.startsWith('พร้อมใช้งาน')) return pack.ready;
  if (/ตรวจความคมชัด|ตรวจสอบความเบลอ|ตรวจความเบลอ|Checking blur|Blur/i.test(s)) return pack.blur + (suffix || '...');
  if (/สแกนไฟล์รูปภาพ|อ่านข้อมูล EXIF|Scanning EXIF/i.test(s)) return pack.scan_exif + (suffix || '...');
  if (/สแกนรายชื่อรูปภาพ/i.test(s)) return pack.scan_list + (suffix || '...');
  if (/ตรวจสอบรูปซ้ำ|ตรวจภาพซ้ำ|ImageHash|pHash|duplicate/i.test(s)) return pack.phash + (suffix || '...');
  if (/จัดกลุ่มภาพชุด|จัดกลุ่มรูปถ่ายต่อเนื่อง|SigLIP|Grouping/i.test(s)) return pack.siglip + (suffix || '...');
  if (/ให้คะแนนคุณภาพ|เลือกใบที่ดีที่สุด|Best Pick|Scoring/i.test(s)) return pack.best_pick + (suffix || '...');
  if (/กำลังคัดลอก|Copying/i.test(s)) return pack.copying + (suffix || '...');
  if (/กำลังย้าย|Moving/i.test(s)) return pack.moving + (suffix || '...');
  if (/จัดระเบียบไฟล์|Organizing/i.test(s)) return pack.organize + (suffix || '...');
  if (/กำลังสแกนต่อ|Resum/i.test(s)) return pack.resuming;
  if (/หยุดการสแกนแล้ว/i.test(s)) return pack.stopped;
  if (/พักการสแกน|หยุดชั่วคราว/i.test(s)) return pack.paused;
  if (/กำลังลบไฟล์/i.test(s)) return pack.deleting;
  if (/Downloading .*model/i.test(s)) return pack.downloading_model;
  if (/Loading .*model/i.test(s)) return pack.loading_model;
  const doneM = s.match(/เสร็จสิ้น.*?(\d+)/);
  if (doneM) return pack.done_tpl(doneM[1]);
  const cacheM = s.match(/ล้างแคชเรียบร้อยแล้ว\s*\((\d+)/);
  if (cacheM) return pack.cache_cleared_tpl(cacheM[1]);
  if (/กำลังสแกน/i.test(s)) return pack.scanning;
  // Never leave raw Thai text when user selected another language
  if (/[\u0E00-\u0E7F]/.test(s)) return pack.scanning + suffix;
  return s;
}

function setLanguage(lang, silent) {
  if (!I18N[lang]) lang = 'en';
  currentLang = lang;
  document.documentElement.lang = lang;
  localStorage.setItem('photoai_lang_v2', lang);
  if (!silent) {
    localStorage.setItem('photoai_lang_chosen', '1');
    const gb = document.getElementById('geoLangBanner');
    if (gb) gb.style.display = 'none';
  }
  const t = I18N[lang];
  const s1 = document.getElementById('langSelect');
  const s2 = document.getElementById('instLangSelect');
  if (s1) s1.value = lang;
  if (s2) s2.value = lang;

  const btnInst = document.getElementById('btnTopInstall');
  if (btnInst) btnInst.textContent = t.install_btn;
  const btnGuide = document.getElementById('btnTopGuide');
  if (btnGuide) btnGuide.textContent = (GUIDE_TOPBAR_LABELS[lang] || GUIDE_TOPBAR_LABELS.en || '📖 Guide');
  if (typeof syncQuickNavLabels === 'function') syncQuickNavLabels(lang);
  const sGuide = document.getElementById('guideLangSelect');
  if (sGuide) sGuide.value = lang;
  document.getElementById('instModalTitle').textContent = t.install_title;
  document.getElementById('instLangLbl').textContent = t.lang_label;
  document.getElementById('instCloseBtn').textContent = t.close;

  document.querySelectorAll('[data-i18n]').forEach(el => {
    const k = el.getAttribute('data-i18n');
    const val = (UI_I18N[lang] && UI_I18N[lang][k]) || t[k] || (UI_I18N.en && UI_I18N.en[k]);
    if (val) el.textContent = val;
  });
  document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
    const k = el.getAttribute('data-i18n-placeholder');
    const val = (UI_I18N[lang] && UI_I18N[lang][k]) || (UI_I18N.en && UI_I18N.en[k]);
    if (val) el.placeholder = val;
  });
  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    const k = el.getAttribute('data-i18n-title');
    const val = (UI_I18N[lang] && UI_I18N[lang][k]) || (UI_I18N.en && UI_I18N.en[k]);
    if (val) el.title = val;
  });

  document.getElementById('btnStart').textContent = t.btn_start;
  document.getElementById('btnPause').textContent = t.btn_pause;
  document.getElementById('btnResume').textContent = t.btn_resume;
  document.getElementById('btnStop').textContent = t.btn_stop;
  document.getElementById('btnRescan').textContent = t.btn_rescan;
  document.getElementById('btnClearCache').textContent = t.btn_clear;

  // Refresh dynamic UI labels (theme button, font zoom controls, mode hint, run state pill, gallery chips)
  const isLight = document.body.classList.contains('theme-light');
  const themeBtn = document.getElementById('btnThemeToggle');
  if (themeBtn) themeBtn.textContent = isLight ? tr('theme_dark') : tr('theme_light');
  refreshFontScaleUi();
  setMode(currentMode);
  const pill = document.getElementById('runStatePill');
  if (pill) {
    const stateMap = {idle: tr('state_idle'), running: tr('state_running'), paused: tr('state_paused'), stopping: tr('state_stopping')};
    pill.textContent = stateMap[lastRunState] || tr('state_idle');
  }
  if (typeof currentView !== 'undefined' && currentView === 'trash' && typeof loadTrash === 'function') {
    loadTrash();
  }
  const stEl = document.getElementById('statusTxt');
  if (stEl) {
    if (lastRunState === 'idle' && (!stEl.dataset.hasLiveStatus)) {
      stEl.textContent = tr('status_ready_hint');
    } else if (window._lastRawStatusMessage) {
      stEl.textContent = translateScanStatus(window._lastRawStatusMessage, lang);
    }
  }
  renderCatChips(window._lastGalleryCounts || {});
  if (typeof renderScanTelemetry === 'function') renderScanTelemetry(window._lastTelemetry || null, lastRunState);
  renderResumeBanner();
  if (typeof renderMemoriesCarousel === 'function' && window._lastMemoriesData) renderMemoriesCarousel(window._lastMemoriesData);
  if (typeof applyCollectionsSubtitles === 'function') applyCollectionsSubtitles();
  if (typeof window._syncGenderBarLabels === 'function') window._syncGenderBarLabels();
  renderInstallPlatformCard();
  if (typeof syncUserGuideLanguage === 'function') syncUserGuideLanguage(lang);
  if (window.AiSecretary) {
    AiSecretary.syncUiLabels();
    AiSecretary.ensureVisible();
    AiSecretary.checkVoicePack(lang);
    if (!silent && AiSecretary.enabled && !AiSecretary.muted) {
      AiSecretary.welcome();
    }
  }
  if (typeof currentView !== 'undefined' && currentView === 'gallery' && typeof loadGallery === 'function') {
    loadGallery();
  }
  if (!silent) toast('🌐 ' + lang.toUpperCase());
}

async function detectAndPromptGeoLanguage() {
  try {
    if (localStorage.getItem('photoai_lang_chosen') === '1') return;
    let detectedLang = 'en';
    let countryName = '';
    let nativeName = '';
    try {
      const geo = await api('/api/geo-lang');
      if (geo && geo.ok && geo.lang && I18N[geo.lang]) {
        detectedLang = geo.lang;
        countryName = geo.country || geo.country_code || '';
        nativeName = geo.native_name || detectedLang.toUpperCase();
      }
    } catch (e) {}

    // Offline fallback: check browser locale if IP lookup returned en or failed
    if (detectedLang === 'en') {
      const navLang = ((navigator.language || '') + '').toLowerCase().slice(0, 2);
      if (navLang && navLang !== 'en' && I18N[navLang]) {
        detectedLang = navLang;
        const mapNative = {th:'🇹🇭 ภาษาไทย (Thai)', zh:'🇨🇳 简体中文', ja:'🇯🇵 日本語', ko:'🇰🇷 한국어', es:'🇪🇸 Español', fr:'🇫🇷 Français', de:'🇩🇪 Deutsch'};
        nativeName = mapNative[navLang] || navLang.toUpperCase();
      }
    }

    if (detectedLang === currentLang || !I18N[detectedLang]) return;
    pendingGeoLang = detectedLang;
    const locTxt = countryName ? `Detected location: ${countryName}` : 'Detected local language';
    const switchLbl = (UI_I18N[detectedLang] && UI_I18N[detectedLang].geo_switch_btn) || `✓ Switch to ${nativeName}`;
    document.getElementById('geoLangText').textContent = `🌐 ${locTxt} — Switch language to ${nativeName}?`;
    document.getElementById('btnGeoAccept').textContent = switchLbl;
    document.getElementById('geoLangBanner').style.display = 'block';
  } catch (e) {}
}

function acceptGeoLang() {
  if (pendingGeoLang && I18N[pendingGeoLang]) {
    setLanguage(pendingGeoLang, false);
  }
  const gb = document.getElementById('geoLangBanner');
  if (gb) gb.style.display = 'none';
}

function dismissGeoLang() {
  localStorage.setItem('photoai_lang_chosen', '1');
  localStorage.setItem('photoai_lang_v2', currentLang);
  const gb = document.getElementById('geoLangBanner');
  if (gb) gb.style.display = 'none';
}

async function openInstallModal(preferredTab) {
  await loadUpdateStatus();
  if (preferredTab) {
    installPlatform = preferredTab;
  } else if (isAndroidUpdatePlatform() || isWindowsOrPcUpdatePlatform()) {
    installPlatform = 'update';
  }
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
    const cPlat = detectClientPlatform();
    const cArch = detectClientArch();
    updateState = await api('/api/update/status?platform=' + encodeURIComponent(cPlat) + '&arch=' + encodeURIComponent(cArch));
    if (updateState && updateState.current_version_name) {
      const verStr = 'v' + updateState.current_version_name;
      const buildStr = updateState.current_version_code ? `build ${updateState.current_version_code}` : '';
      const badge = document.getElementById('appVersionBadge');
      if (badge) {
        badge.textContent = verStr;
        if (buildStr) badge.title = `${verStr} (${buildStr})`;
      }
      const sb = document.getElementById('sidebarVersionSub');
      if (sb) {
        sb.textContent = sb.textContent.replace(/v[0-9][0-9A-Za-z._-]*/, verStr);
      }
      const fv = document.getElementById('instFooterVer');
      if (fv) {
        fv.textContent = `${verStr}${buildStr ? ' (' + buildStr + ')' : ''} • Universal`;
      }
    }
  } catch (e) {}
}

function isReinstallRequired(latest, curCode) {
  if (!latest) return false;
  const minCompat = Number(latest.min_compatible_version_code || latest.minCompatibleVersionCode || 0);
  const reqFlag = !!(latest.requires_reinstall || latest.requiresReinstall);
  const code = Number(curCode != null ? curCode : (updateState && updateState.current_version_code) || 0);
  if (minCompat > 0) {
    return code > 0 && code < minCompat;
  }
  if (reqFlag) {
    const remCode = Number(latest.version_code || latest.versionCode || 0);
    return remCode <= 0 || (code > 0 && code < remCode);
  }
  return false;
}

function getReinstallNoticeText(latest) {
  return (latest && (latest.reinstall_notice || latest.reinstallNotice)) ||
    'เวอร์ชันนี้เปลี่ยนลายเซ็นดิจิทัลมาตรฐานใหม่ — กรุณาดาวน์โหลดไฟล์ APK ก่อน แล้วถอนการติดตั้งแอปเวอร์ชันเก่าออก 1 ครั้ง จากนั้นเปิดไฟล์ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่ (หลังจากนี้จะอัปเดตทับได้ทันที)\nThis release migrates to a unified signing keystore. Please download the APK first, uninstall the previous version once, then install the downloaded APK.';
}

function openAndroidAppInfo() {
  if (window.AndroidBridge && window.AndroidBridge.openAppInfoSettings) {
    window.AndroidBridge.openAppInfoSettings();
    toast('เปิดหน้า App Info แล้ว — กด "ถอนการติดตั้ง" 1 ครั้ง แล้วเปิดไฟล์ APK ในโฟลเดอร์ Download เพื่อติดตั้งใหม่ครับ');
  } else {
    toast('บน Android ให้ไปที่ การตั้งค่า > แอป > PhotoOrganizerAI > ถอนการติดตั้ง (1 ครั้ง)');
  }
}

function detectClientPlatform() {
  if (window.AndroidBridge && window.AndroidBridge.isAndroidApp) return 'android';
  const ua = navigator.userAgent || '';
  const uaPlat = (navigator.userAgentData && navigator.userAgentData.platform) ? String(navigator.userAgentData.platform) : '';
  const navPlat = String(navigator.platform || '');
  if (/Android/i.test(ua) || /Android/i.test(uaPlat)) return 'android';
  if (/iPhone|iPad|iPod/i.test(ua) || (navPlat === 'MacIntel' && (navigator.maxTouchPoints || 0) > 1)) return 'ios';
  if (/Windows/i.test(ua) || /Windows/i.test(uaPlat) || /^Win/i.test(navPlat)) return 'windows';
  if (/Macintosh|Mac OS X/i.test(ua) || /macOS|Mac/i.test(uaPlat) || /^Mac/i.test(navPlat)) return 'macos';
  if (/Linux|X11/i.test(ua) || /Linux/i.test(uaPlat) || /Linux/i.test(navPlat)) return 'linux';
  if (updateState && updateState.client_platform) return updateState.client_platform;
  if (updateState && updateState.host_platform) return updateState.host_platform;
  if (isDesktopHost) return 'windows';
  return 'pc';
}

function detectClientArch() {
  const ua = navigator.userAgent || '';
  const navPlat = String(navigator.platform || '');
  const cPlat = detectClientPlatform();
  if (cPlat === 'windows') {
    if (/Win64|x64|WOW64|AMD64|ARM64|x86_64/i.test(ua)) return '64bit';
    if (/Windows|Win32/i.test(ua)) {
      if (updateState && !updateState.is_remote_client && updateState.os_arch) return updateState.os_arch;
      return '32bit';
    }
    if (updateState && updateState.os_arch) return updateState.os_arch;
    return '64bit';
  }
  if (cPlat === 'macos') {
    if (updateState && !updateState.is_remote_client && updateState.host_platform_info && updateState.host_platform_info.arch) {
      return updateState.host_platform_info.arch;
    }
    if (/arm64|aarch64/i.test(ua) || /arm/i.test(navPlat)) return 'arm64';
    if (/intel|x86_64/i.test(ua)) return 'arm64'; // Modern Apple Silicon Safari/Chrome report MacIntel in UA; default to arm64 unless host reports x64
    return 'arm64';
  }
  if (cPlat === 'linux') {
    if (updateState && !updateState.is_remote_client && updateState.host_platform_info && updateState.host_platform_info.arch) {
      return updateState.host_platform_info.arch;
    }
    if (/aarch64|arm64/i.test(ua) || /aarch64|arm64/i.test(navPlat)) return 'arm64';
    return 'x64';
  }
  if (updateState && updateState.os_arch) return updateState.os_arch;
  return '64bit';
}

function getPlatformLabel(plat, arch) {
  const a = String(arch || detectClientArch() || '').toLowerCase();
  if (plat === 'windows') {
    return (a === '32bit' || a === 'x86') ? 'Windows 32-bit (Lite)' : 'Windows 64-bit (x64)';
  }
  if (plat === 'android') return 'Android (.apk)';
  if (plat === 'macos') return a === 'x64' ? 'macOS Intel (x64)' : 'macOS Apple Silicon (arm64)';
  if (plat === 'linux') return a === 'arm64' ? 'Linux (arm64)' : 'Linux (x64)';
  if (plat === 'ios') return 'iOS / iPadOS';
  return 'PC / Desktop';
}

function isApkUrl(url) {
  return String(url || '').split('?')[0].trim().toLowerCase().endsWith('.apk');
}

function isWindowsBinaryUrl(url) {
  const c = String(url || '').split('?')[0].trim().toLowerCase();
  return c.endsWith('.exe') || c.endsWith('.msi') || (c.endsWith('.zip') && c.includes('win'));
}

function getPlatformUpdateInfo(latest, plat, arch) {
  const target = plat || detectClientPlatform();
  const targetArch = arch || detectClientArch();
  let platKey = target;
  if (target === 'windows') {
    platKey = (targetArch === '32bit' || targetArch === 'x86') ? 'win32' : 'win64';
  } else if (target === 'macos') {
    platKey = (targetArch === 'x64') ? 'macos-x64' : 'macos-arm64';
  } else if (target === 'linux') {
    platKey = (targetArch === 'arm64') ? 'linux-arm64' : 'linux-x64';
  }
  const fallbackRepo = 'https://github.com/kaew957/PhotoOrganizerAI/releases';
  const relUrl = (latest && latest.release_url) || fallbackRepo;
  if (!latest) {
    return { platform: target, platformKey: platKey, arch: targetArch, downloadUrl: fallbackRepo, fileName: '', sizeBytes: 0, sha256: '', isDirect: false };
  }
  const plats = (latest.platforms && typeof latest.platforms === 'object') ? latest.platforms : {};
  let entry = (plats[platKey] && typeof plats[platKey] === 'object') ? plats[platKey] : {};
  if (target === 'windows' && (!entry || !entry.downloadUrl) && platKey === 'win64' && plats.windows) {
    entry = plats.windows;
  } else if ((target === 'macos' || target === 'linux') && (!entry || !entry.downloadUrl) && plats[target]) {
    entry = plats[target];
  }
  let dl = String(entry.downloadUrl || entry.download_url || '').trim();
  let fname = String(entry.fileName || entry.file_name || '').trim();
  let sizeBytes = Number(entry.sizeBytes || entry.size_bytes || 0) || 0;
  let sha256 = String(entry.sha256 || '').trim();

  if (target === 'android') {
    if (!dl) dl = String(latest.apk_download_url || latest.download_url || relUrl);
    if (isWindowsBinaryUrl(dl)) dl = relUrl;
    if (!fname) fname = String(latest.apk_filename || '');
  } else if (target === 'windows') {
    if (!dl && platKey === 'win32') dl = String(latest.win32_download_url || relUrl);
    if (!dl && platKey === 'win64') dl = String(latest.windows_download_url || latest.resolved_download_url || latest.download_url || relUrl);
    if (isApkUrl(dl)) dl = relUrl;
    if (!fname && platKey === 'win32') fname = String(latest.win32_filename || '');
    if (!fname && platKey === 'win64') fname = String(latest.windows_filename || latest.resolved_file_name || '');
  } else if (target === 'macos') {
    if (!dl) dl = String(entry.sourceZipUrl || 'https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip');
    if (isApkUrl(dl) || isWindowsBinaryUrl(dl)) dl = 'https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip';
  } else if (target === 'linux') {
    if (!dl) dl = String(entry.sourceZipUrl || 'https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip');
    if (isApkUrl(dl) || isWindowsBinaryUrl(dl)) dl = 'https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip';
  } else if (target === 'ios') {
    if (!dl) dl = relUrl;
    if (isApkUrl(dl) || isWindowsBinaryUrl(dl)) dl = relUrl;
  } else {
    if (!dl || isApkUrl(dl)) dl = relUrl;
  }
  const isDirect = isApkUrl(dl) || isWindowsBinaryUrl(dl) || /\.(dmg|pkg|ipa|zip|tar\.gz|tgz|appimage|deb)(\?|$)/i.test(dl);
  return { platform: target, platformKey: platKey, arch: targetArch, downloadUrl: dl || relUrl, fileName: fname, sizeBytes, sha256, isDirect };
}

async function triggerArchAutoRecovery(targetArch) {
  const arch = targetArch || (updateState && updateState.os_arch) || detectClientArch();
  const btn = document.getElementById('btnArchAutoRecover');
  if (btn) {
    btn.disabled = true;
    btn.textContent = `⏳ กำลังดาวน์โหลดและสลับเป็นรุ่น ${arch === '32bit' ? 'Windows 32-bit (Lite)' : 'Windows 64-bit'}...`;
  }
  toast(`กำลังกู้คืนและสลับแพ็กเกจให้ตรงรุ่น ${arch}...`);
  try {
    const r = await api('/api/update/recover-arch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({target_arch: arch})
    });
    toast(r.message || (r.ok ? 'สลับรุ่นเรียบร้อยแล้ว!' : 'สลับรุ่นไม่สำเร็จ'));
    if (r && r.security_alert && window.AiSecretary) {
      AiSecretary.announceSecurityAlert(r.message || '');
    }
    await loadUpdateStatus();
    renderInstallPlatformCard();
  } catch (e) {
    toast('กู้คืนแพ็กเกจไม่สำเร็จ: ' + (e && e.message ? e.message : e));
  } finally {
    if (btn) btn.disabled = false;
  }
}

function formatUpdateSize(bytes) {
  const b = Number(bytes || 0);
  if (!b || b <= 0) return '';
  if (b >= 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + ' MB';
  if (b >= 1024) return (b / 1024).toFixed(0) + ' KB';
  return b + ' B';
}

function triggerPlatformDownload(plat) {
  const target = plat || detectClientPlatform();
  const latest = updateState && updateState.latest;
  const info = getPlatformUpdateInfo(latest, target);
  if (target === 'android') {
    if (window.AndroidBridge && window.AndroidBridge.isAndroidApp) {
      return triggerApkUpdate();
    }
    const url = (info.downloadUrl && isApkUrl(info.downloadUrl)) ? info.downloadUrl : withPin('/api/download-apk');
    toast(`กำลังดาวน์โหลด APK สำหรับ Android${info.fileName ? ' (' + info.fileName + ')' : ''}...`);
    window.open(url, '_blank', 'noopener');
    return;
  }
  if (isApkUrl(info.downloadUrl)) {
    toast('บล็อกลิงก์ .apk บนเครื่องที่ไม่ใช่ Android — เปิดหน้า GitHub Releases แทนครับ');
    window.open((latest && latest.release_url) || 'https://github.com/kaew957/PhotoOrganizerAI/releases', '_blank', 'noopener');
    return;
  }
  toast(`กำลังดาวน์โหลดเวอร์ชันสำหรับ ${getPlatformLabel(target)}${info.fileName ? ' (' + info.fileName + ')' : ''}...`);
  window.open(info.downloadUrl, '_blank', 'noopener');
}

function isAndroidUpdatePlatform() {
  return detectClientPlatform() === 'android';
}

function isWindowsOrPcUpdatePlatform() {
  const p = detectClientPlatform();
  return p === 'windows' || p === 'macos' || p === 'ios' || p === 'pc';
}

function escapeUpdateHtml(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function updateBannerFromResult(r) {
  const b = document.getElementById('appUpdateBanner');
  if (!b) return;
  if (r && r.ok && r.has_update && r.latest) {
    const isAndroidClient = isAndroidUpdatePlatform();
    const needReinstall = isAndroidClient && isReinstallRequired(r.latest, r.current_version_code);
    const txt = document.getElementById('appUpdateBannerText');
    const btnAppInfo = document.getElementById('btnBannerAppInfo');
    const btnNow = document.getElementById('btnBannerUpdateNow');
    if (needReinstall) {
      b.style.background = 'linear-gradient(135deg,rgba(245,158,11,0.22),rgba(239,68,68,0.18))';
      b.style.borderColor = 'rgba(245,158,11,0.65)';
      if (txt) {
        txt.style.color = '#fde68a';
        txt.textContent = `⚠️ เวอร์ชันใหม่ v${r.latest.version_name}: ดาวน์โหลด APK ก่อน แล้วถอนการติดตั้งตัวเก่า 1 ครั้ง`;
      }
      if (btnAppInfo) btnAppInfo.style.display = (window.AndroidBridge && window.AndroidBridge.openAppInfoSettings) ? 'inline-flex' : 'none';
      if (btnNow) btnNow.textContent = '⬇ ดูขั้นตอน / โหลด APK';
    } else if (!isAndroidClient) {
      const cPlat = detectClientPlatform();
      const platLabel = getPlatformLabel(cPlat);
      const pInfo = getPlatformUpdateInfo(r.latest, cPlat);
      b.style.background = 'linear-gradient(135deg,rgba(59,130,246,0.22),rgba(16,185,129,0.18))';
      b.style.borderColor = 'rgba(96,165,250,0.6)';
      if (txt) {
        txt.style.color = '#dbeafe';
        txt.textContent = `🖥 พบเวอร์ชันใหม่ v${r.latest.version_name} สำหรับ ${platLabel} (ปัจจุบัน v${r.current_version_name})`;
      }
      if (btnAppInfo) btnAppInfo.style.display = 'none';
      if (btnNow) btnNow.textContent = (cPlat === 'windows' && pInfo.isDirect) ? '⬇ ดาวน์โหลด (Windows)' : `⬇ อัปเดต (${platLabel})`;
    } else {
      b.style.background = 'linear-gradient(135deg,rgba(34,197,94,0.18),rgba(59,130,246,0.18))';
      b.style.borderColor = 'rgba(34,197,94,0.5)';
      if (txt) {
        txt.style.color = '#bbf7d0';
        txt.textContent = `🎉 พบเวอร์ชันใหม่ v${r.latest.version_name} (ปัจจุบัน v${r.current_version_name})`;
      }
      if (btnAppInfo) btnAppInfo.style.display = 'none';
      if (btnNow) btnNow.textContent = '⬇ Update Now';
    }
    b.style.display = 'block';
  } else if (r && r.ok && !r.has_update) {
    b.style.display = 'none';
  }
}

function onBannerUpdateClick() {
  const latest = updateState && updateState.latest;
  const curCode = updateState && updateState.current_version_code;
  if (!isAndroidUpdatePlatform()) {
    if (latest) {
      showUpdateAlertModal(latest, updateState.current_version_name, curCode, true);
    } else {
      openInstallModal('update');
    }
    return;
  }
  if (latest && isReinstallRequired(latest, curCode)) {
    showUpdateAlertModal(latest, updateState.current_version_name, curCode, true);
  } else {
    triggerApkUpdate();
  }
}

function onUpdateAlertPrimaryClick() {
  const cPlat = detectClientPlatform();
  const latest = updateState && updateState.latest;
  if (cPlat !== 'android') {
    const pInfo = getPlatformUpdateInfo(latest, cPlat);
    if (cPlat === 'windows' && updateState && updateState.is_frozen && pInfo.isDirect && !isApkUrl(pInfo.downloadUrl)) {
      triggerWindowsSelfUpdate();
      return;
    }
    if (pInfo.isDirect && !isApkUrl(pInfo.downloadUrl)) {
      triggerPlatformDownload(cPlat);
      return;
    }
    if (cPlat === 'windows' && updateState && updateState.can_update_source) {
      triggerWindowsSourceUpdate(true);
      return;
    }
    triggerPlatformDownload(cPlat);
    return;
  }
  const curCode = updateState && updateState.current_version_code;
  if (latest && isReinstallRequired(latest, curCode)) {
    triggerApkUpdate();
  } else {
    closeUpdateAlertModal();
    triggerApkUpdate();
  }
}

function buildOsUpdateGuide(latest, cPlat, cArch) {
  const ver = (latest && latest.version_name) ? latest.version_name : '__APP_VERSION__';
  if (cPlat === 'android') {
    const apkName = `PhotoOrganizerAI-v${ver}.apk`;
    return {
      title: '📱 วิธีดาวน์โหลดและติดตั้งอัปเดตสำหรับ Android',
      html: `1. กดปุ่ม <strong>⬇ ดาวน์โหลด / ติดตั้งอัปเดต</strong> ด้านล่างเพื่อดาวน์โหลดไฟล์ <code>${apkName}</code><br>`
        + `2. หากระบบแจ้งเตือนสิทธิ์ ให้เปิดอนุญาต <strong>"ติดตั้งแอปจากแหล่งที่ไม่รู้จัก (Install unknown apps)"</strong> สำหรับ PhotoOrganizerAI<br>`
        + `3. กดยืนยันติดตั้งทับเวอร์ชันเดิมได้เลย ข้อมูลรูปและประวัติการสแกนเดิมจะอยู่ครบถ้วน`
    };
  }
  if (cPlat === 'windows') {
    const is32 = (String(cArch || '').toLowerCase() === '32bit' || String(cArch || '').toLowerCase() === 'x86');
    const zipName = is32 ? `PhotoOrganizerAI-v${ver}-win32.zip` : `PhotoOrganizerAI-v${ver}-win64.zip`;
    const exeName = is32 ? 'PhotoOrganizerAI_32bit.exe' : 'PhotoOrganizerAI.exe';
    return {
      title: is32
        ? '💻 วิธีดาวน์โหลดและติดตั้งอัปเดตสำหรับ Windows 32-bit (Lite)'
        : '🖥 วิธีดาวน์โหลดและติดตั้งอัปเดตสำหรับ Windows 64-bit (x64)',
      html: `1. กดปุ่มดาวน์โหลดด้านล่างเพื่อรับไฟล์ <code>${zipName}</code> (หรือรันคำสั่งอัตโนมัติใน PowerShell: <code>irm https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.ps1 | iex</code>)<br>`
        + `2. ปิดโปรแกรม PhotoOrganizerAI ที่เปิดอยู่ก่อน<br>`
        + `3. แตกไฟล์ <code>.zip</code> ทับโฟลเดอร์เดิม (โดยคงโฟลเดอร์ <code>_app_profile</code> และไฟล์ <code>cache.db</code> เดิมไว้ครบถ้วน)<br>`
        + `4. เปิด <code>${exeName}</code> เพื่อใช้งานเวอร์ชันใหม่ได้ทันที`
    };
  }
  if (cPlat === 'linux') {
    const archTag = (String(cArch || '').toLowerCase() === 'arm64') ? 'arm64' : 'x64';
    const pkgName = `PhotoOrganizerAI-v${ver}-linux-${archTag}.tar.gz`;
    return {
      title: `🐧 วิธีติดตั้งและอัปเดตสำหรับ Linux (${archTag})`,
      html: `1. <strong>ติดตั้งอัตโนมัติ 1 บรรทัด:</strong> <code>curl -fsSL https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.sh | bash</code><br>`
        + `2. หรือกดปุ่มด้านล่างเพื่อดาวน์โหลดไฟล์ <code>${pkgName}</code> แล้วแตกไฟล์ด้วย <code>tar -xzf ${pkgName}</code><br>`
        + `3. รัน <code>./start_linux.sh</code> (โหมด Desktop) หรือ <code>./start_linux.sh --headless</code> (โหมด Personal Web App คู่กับ Tailscale)`
    };
  }
  if (cPlat === 'macos') {
    const archTag = (String(cArch || '').toLowerCase() === 'x64') ? 'x64' : 'arm64';
    const cpuLabel = archTag === 'x64' ? 'Intel (x64)' : 'Apple Silicon (arm64)';
    const pkgName = `PhotoOrganizerAI-v${ver}-macos-${archTag}.zip`;
    return {
      title: `🍎 วิธีติดตั้งและอัปเดตสำหรับ macOS ${cpuLabel}`,
      html: `1. <strong>ติดตั้งอัตโนมัติ 1 บรรทัด:</strong> <code>curl -fsSL https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.sh | bash</code><br>`
        + `2. หรือกดปุ่มด้านล่างเพื่อดาวน์โหลดไฟล์ <code>${pkgName}</code> แล้วแตกไฟล์ลาก <code>PhotoOrganizerAI.app</code> ไปยัง Applications (ข้อมูลใน <code>_app_profile</code> และ <code>cache.db</code> เดิมจะถูกคงไว้)`
    };
  }
  return {
    title: `🌐 วิธีอัปเดตสำหรับ ${getPlatformLabel(cPlat, cArch)}`,
    html: `กดปุ่มดาวน์โหลดด้านล่างเพื่อรับแพ็กเกจเวอร์ชัน <strong>v${ver}</strong> ล่าสุดจาก GitHub Releases`
  };
}

function showUpdateAlertModal(latest, curVer, curCode, forceShow) {
  if (!latest || !latest.version_name) return;
  const shownKey = 'photoai_upd_alert_' + latest.version_name;
  if (!forceShow && sessionStorage.getItem(shownKey) === '1') return;
  sessionStorage.setItem(shownKey, '1');
  const isAndroidClient = isAndroidUpdatePlatform();
  const cPlat = isAndroidClient ? 'android' : detectClientPlatform();
  const cArch = detectClientArch();
  const curEl = document.getElementById('updAlertCurVer');
  const newEl = document.getElementById('updAlertNewVer');
  const notesEl = document.getElementById('updAlertNotes');
  const reinstallBox = document.getElementById('updAlertReinstallBox');
  const reinstallNoticeEl = document.getElementById('updAlertReinstallNotice');
  const osGuideBox = document.getElementById('updAlertOsGuideBox');
  const osGuideTitle = document.getElementById('updAlertOsGuideTitle');
  const osGuideBody = document.getElementById('updAlertOsGuideBody');
  const winBox = document.getElementById('updAlertWindowsBox');
  const winResEl = document.getElementById('updAlertWindowsResult');
  const btnAppInfo = document.getElementById('btnUpdAlertAppInfo');
  const btnNow = document.getElementById('btnUpdAlertNow');
  if (curEl) curEl.textContent = 'v' + (curVer || '__APP_VERSION__');
  if (newEl) newEl.textContent = 'v' + latest.version_name;
  if (notesEl) notesEl.textContent = latest.notes || 'มีเวอร์ชันใหม่พร้อมให้ดาวน์โหลดบน GitHub แล้ว';
  const needReinstall = isAndroidClient && isReinstallRequired(latest, curCode);
  if (reinstallBox) reinstallBox.style.display = needReinstall ? 'block' : 'none';
  if (reinstallNoticeEl && needReinstall) reinstallNoticeEl.textContent = getReinstallNoticeText(latest);
  if (osGuideBox && osGuideTitle && osGuideBody) {
    const guide = buildOsUpdateGuide(latest, cPlat, cArch);
    osGuideTitle.textContent = guide.title;
    osGuideBody.innerHTML = guide.html;
    osGuideBox.style.display = 'block';
  }
  if (winBox) winBox.style.display = (!isAndroidClient && updateState && updateState.can_update_source) ? 'block' : 'none';
  if (winResEl) {
    winResEl.style.display = 'none';
    winResEl.textContent = '';
  }
  if (btnAppInfo) {
    btnAppInfo.style.display = (needReinstall && window.AndroidBridge && window.AndroidBridge.openAppInfoSettings) ? 'block' : 'none';
  }
  if (btnNow) {
    btnNow.disabled = false;
    if (!isAndroidClient) {
      const pInfo = getPlatformUpdateInfo(latest, cPlat, cArch);
      if (pInfo.isDirect && pInfo.fileName) {
        btnNow.textContent = `⬇ ดาวน์โหลดสำหรับ ${getPlatformLabel(cPlat, cArch)} (${pInfo.fileName})`;
      } else if (cPlat === 'windows' && pInfo.isDirect) {
        btnNow.textContent = `⬇ ดาวน์โหลดสำหรับ ${getPlatformLabel(cPlat, cArch)} (.zip)`;
      } else if (cPlat === 'windows' && updateState && updateState.can_update_source) {
        btnNow.textContent = '🔄 อัปเดตซอร์สโค้ด (Windows)';
      } else {
        btnNow.textContent = `⬇ ดาวน์โหลดสำหรับ ${getPlatformLabel(cPlat, cArch)}`;
      }
    } else {
      btnNow.textContent = needReinstall ? '⬇ ดาวน์โหลดไฟล์ APK ก่อน' : '⬇ ดาวน์โหลด / ติดตั้งอัปเดต (.apk)';
    }
  }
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
    // Server-profile fallback: if _app_profile/installed_version.json recorded an older version
    // and localStorage hadn't triggered congrats yet, enqueue the congratulation politely without interrupting welcome.
    if (updateState && updateState.last_installed_version && window.AiSecretary && !AiSecretary._justUpdatedTo) {
      const curVer = updateState.current_version_name || '__APP_VERSION__';
      if (AiSecretary._compareVersionStr(curVer, updateState.last_installed_version) > 0) {
        AiSecretary._justUpdatedTo = curVer;
        localStorage.setItem('photoai_last_installed_ver', curVer);
        const ackHdrs = { 'Content-Type': 'application/json' };
        if (savedSessionToken) ackHdrs['X-Session-Token'] = savedSessionToken;
        fetch('/api/update/ack-version', {
          method: 'POST', headers: ackHdrs,
          body: JSON.stringify({ version_name: curVer }),
        }).catch(() => {});
        AiSecretary.enqueue(AiSecretary.getUpdateCongratsText(currentLang, curVer), 'celebrate');
      }
    }
    if (!updateState || !updateState.auto_check) return;
    const r = await api('/api/update/check', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({platform: detectClientPlatform(), arch: detectClientArch()})
    });
    if (r.ok && r.has_update && r.latest) {
      updateState.latest = r.latest;
      updateState.current_version_code = r.current_version_code;
      updateState.current_version_name = r.current_version_name;
      updateBannerFromResult(r);
      const isAndroidClient = isAndroidUpdatePlatform();
      const needReinstall = isAndroidClient && isReinstallRequired(r.latest, r.current_version_code);
      showUpdateAlertModal(r.latest, r.current_version_name, r.current_version_code, false);
      if (isAndroidClient && !needReinstall && updateState.auto_download && updateState.can_install_packages) {
        toast('พบเวอร์ชันใหม่ กำลังดาวน์โหลดอัปเดตอัตโนมัติ...');
        await triggerApkUpdate();
      }
    } else if (r.ok && !r.has_update) {
      updateBannerFromResult(r);
    }
  } catch (e) {}
}

async function saveUpdateSettings() {
  const srcEl = document.getElementById('updSourceUrl');
  const autoChkEl = document.getElementById('updAutoCheck');
  const autoDlEl = document.getElementById('updAutoDownload');
  const tokEl = document.getElementById('updTokenInput');
  const payload = {
    source_url: srcEl ? srcEl.value.trim() : '',
    auto_check: autoChkEl ? autoChkEl.checked : true,
    auto_download: autoDlEl ? autoDlEl.checked : false,
  };
  const tok = tokEl ? tokEl.value.trim() : '';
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
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({source_url: url, platform: detectClientPlatform(), arch: detectClientArch()})
  });
  await loadUpdateStatus();
  if (r.ok && r.has_update && r.latest) {
    if (updateState) updateState.latest = r.latest;
    updateBannerFromResult(r);
    if (isAndroidUpdatePlatform() && isReinstallRequired(r.latest, r.current_version_code)) {
      showUpdateAlertModal(r.latest, r.current_version_name, r.current_version_code, true);
    }
  } else if (r.ok && !r.has_update) {
    updateBannerFromResult(r);
  }
  toast(r.message || (r.ok ? 'เช็กอัปเดตแล้ว' : 'เช็กไม่สำเร็จ'));
  renderInstallPlatformCard();
}

async function triggerWindowsSourceUpdate(inAlertModal) {
  const btnModal = document.getElementById('btnUpdAlertNow');
  const btnCard = document.getElementById('btnWinSourceUpdate');
  const resModal = document.getElementById('updAlertWindowsResult');
  const resCard = document.getElementById('winSourceUpdateResult');
  if (btnModal && inAlertModal) {
    btnModal.disabled = true;
    btnModal.textContent = '⏳ กำลังดึงโค้ดจาก GitHub main...';
  }
  if (btnCard) {
    btnCard.disabled = true;
    btnCard.textContent = '⏳ กำลังดาวน์โหลดและเขียนทับซอร์สโค้ดจาก GitHub main...';
  }
  if (resCard) {
    resCard.style.display = 'block';
    resCard.innerHTML = '⏳ กำลังดาวน์โหลดซอร์สโค้ดล่าสุดจาก <strong>GitHub (main)</strong> โดยตรง (ไม่ต้องใช้ git.exe)...';
  }
  toast('กำลังดึงซอร์สโค้ดล่าสุดจาก GitHub main (ไม่ต้องใช้ git.exe)...');
  try {
    const r = await api('/api/update/source', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({})
    });
    if (updateState && r.ok) {
      updateState.last_source_update = r;
      updateState.last_message = r.message || updateState.last_message;
    }
    if (resModal && inAlertModal) {
      resModal.style.display = 'block';
      if (r.ok) {
        const stepsTxt = (r.build_steps || []).join('\n');
        resModal.style.background = 'rgba(16,185,129,0.14)';
        resModal.style.borderColor = 'rgba(52,211,153,0.45)';
        resModal.style.color = '#d1fae5';
        resModal.textContent = `${r.message}\n\nโฟลเดอร์โปรเจกต์: ${r.project_dir || ''}\n${stepsTxt}`;
      } else {
        resModal.style.background = 'rgba(239,68,68,0.16)';
        resModal.style.borderColor = 'rgba(248,113,113,0.5)';
        resModal.style.color = '#fecaca';
        resModal.textContent = `❌ ${r.message || 'อัปเดตซอร์สโค้ดไม่สำเร็จ'}`;
      }
    }
    toast(r.message || (r.ok ? 'อัปเดตซอร์สโค้ดสำเร็จแล้ว!' : 'อัปเดตซอร์สโค้ดไม่สำเร็จ'));
    await loadUpdateStatus();
    renderInstallPlatformCard();
  } catch (e) {
    const errMsg = 'เกิดข้อผิดพลาดระหว่างอัปเดตซอร์สโค้ด: ' + (e && e.message ? e.message : e);
    if (resModal && inAlertModal) {
      resModal.style.display = 'block';
      resModal.textContent = '❌ ' + errMsg;
    }
    toast(errMsg);
  } finally {
    if (btnModal && inAlertModal) {
      btnModal.disabled = false;
      btnModal.textContent = '🔄 อัปเดตซอร์สโค้ดอีกครั้ง';
    }
    if (btnCard) {
      btnCard.disabled = false;
    }
  }
}

async function triggerWindowsSelfUpdate() {
  const btn = document.getElementById('btnWinSelfUpdate');
  if (btn) {
    btn.disabled = true;
    btn.textContent = '⏳ กำลังดาวน์โหลดและเตรียมอัปเดต (.zip)...';
  }
  toast('กำลังดาวน์โหลดแพ็กเกจอัปเดต Windows (จะรักษา cache.db เดิมไว้ครบถ้วน)...');
  try {
    const r = await api('/api/update/install', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({platform: 'windows', mode: 'self_update'})
    });
    toast(r.message || (r.ok ? 'กำลังอัปเดตและรีสตาร์ทโปรแกรม...' : 'อัปเดตไม่สำเร็จ'));
    if (!r.ok && btn) {
      btn.disabled = false;
      btn.textContent = '⚡ อัปเดตอัตโนมัติ (Windows Self-Update)';
    }
  } catch (e) {
    toast('เกิดข้อผิดพลาดระหว่างอัปเดต: ' + (e && e.message ? e.message : e));
    if (btn) {
      btn.disabled = false;
      btn.textContent = '⚡ อัปเดตอัตโนมัติ (Windows Self-Update)';
    }
  }
}

async function triggerApkUpdate() {
  if (!isAndroidUpdatePlatform()) {
    return triggerWindowsSourceUpdate(false);
  }
  toast('กำลังดาวน์โหลดไฟล์ APK อัปเดต...');
  const r = await api('/api/update/install', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({platform: 'android'})
  });
  if (r && r.security_alert && window.AiSecretary) {
    AiSecretary.announceSecurityAlert(r.message || '');
  }
  if (r.need_install_permission) {
    toast(r.message);
    requestInstallAppPerm();
    return;
  }
  if (r.requires_reinstall) {
    toast(r.message || 'ดาวน์โหลด APK เรียบร้อยแล้ว กรุณาถอนการติดตั้งตัวเก่า 1 ครั้งแล้วเปิดไฟล์ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่');
    if (window.AndroidBridge && window.AndroidBridge.showReinstallDialog) {
      const latest = (updateState && updateState.latest) || {};
      const verName = (latest.version_name || '').replace(/^[vV]/, '');
      const fallbackName = latest.apk_filename || (verName ? `PhotoOrganizerAI-v${verName}.apk` : 'PhotoOrganizerAI-update.apk');
      window.AndroidBridge.showReinstallDialog(
        latest.version_name || '',
        r.saved_path || `/storage/emulated/0/Download/${fallbackName}`,
        r.reinstall_notice || getReinstallNoticeText(latest)
      );
    }
  } else {
    toast(r.message || (r.ok ? 'กำลังเปิดหน้าติดตั้งอัปเดต...' : 'อัปเดตไม่สำเร็จ'));
  }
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
    const u = updateState || {
      current_version_name: '__APP_VERSION__',
      current_version_code: 74,
      can_install_packages: false,
      source_url: 'https://api.github.com/repos/kaew957/PhotoOrganizerAI/releases/latest',
      auto_check: true,
      auto_download: false,
      last_message: '',
    };
    const isAndroidClient = isAndroidUpdatePlatform();
    const hasUpd = !!(u.latest && u.latest.has_update);

    if (!isAndroidClient) {
      const clientPlat = detectClientPlatform();
      const platLabel = getPlatformLabel(clientPlat);
      const hostPlatLabel = getPlatformLabel(u.host_platform || 'windows');
      const isCrossDevice = !!(u.is_remote_client || (u.host_platform && u.host_platform !== clientPlat));
      const editionTxt = escapeUpdateHtml(u.edition_label || `${platLabel} Edition`);
      const projDirTxt = escapeUpdateHtml(u.project_dir || 'PhotoOrganizerAI');
      const latestVerTxt = (u.latest && u.latest.version_name) ? ('v' + escapeUpdateHtml(u.latest.version_name)) : 'ยังไม่ได้ตรวจสอบ';
      const pInfo = getPlatformUpdateInfo(u.latest, clientPlat);
      const pSizeTxt = formatUpdateSize(pInfo.sizeBytes);
      const pFileLabel = pInfo.fileName
        ? `${escapeUpdateHtml(pInfo.fileName)}${pSizeTxt ? ' • ' + pSizeTxt : ''}`
        : `${platLabel} Release`;
      const statusPill = hasUpd
        ? `<span style="font-size:0.74rem;font-weight:800;padding:4px 9px;border-radius:999px;background:rgba(34,197,94,0.18);border:1px solid rgba(34,197,94,0.5);color:#86efac;">🎉 มีเวอร์ชันใหม่ ${latestVerTxt}</span>`
        : `<span style="font-size:0.74rem;font-weight:700;padding:4px 9px;border-radius:999px;background:rgba(59,130,246,0.18);border:1px solid rgba(96,165,250,0.45);color:#93c5fd;">🖥 ${platLabel} • v${escapeUpdateHtml(u.current_version_name)}</span>`;
      const buildCmds = u.build_commands || {
        win64_bat: 'build_win64.bat',
        win32_bat: 'build_win32.bat',
        win64_ps1: 'powershell -ExecutionPolicy Bypass -File build_windows_exe.ps1',
        win32_ps1: 'powershell -ExecutionPolicy Bypass -File build_windows_32bit_exe.ps1',
        restart_bat: 'Start_PhotoOrganizerAI_Windows.bat',
      };
      const recBat = escapeUpdateHtml(u.recommended_build_cmd || buildCmds.win64_bat || 'build_win64.bat');
      const lastSrc = u.last_source_update;
      const lastSrcHtml = lastSrc ? `
        <div id="winSourceUpdateResult" style="margin-top:10px;background:rgba(16,185,129,0.13);border:1px solid rgba(52,211,153,0.48);border-radius:12px;padding:11px;font-size:0.78rem;color:#d1fae5;line-height:1.55;">
          <div style="font-weight:800;color:#6ee7b7;margin-bottom:4px;">✅ อัปเดตซอร์สโค้ดล่าสุดเรียบร้อยแล้ว (${lastSrc.updated_files || 0} ไฟล์ → v${escapeUpdateHtml(lastSrc.new_version || '')})</div>
          <div style="font-size:0.74rem;color:#a7f3d0;">อัปเดตเมื่อ: ${escapeUpdateHtml(lastSrc.updated_at || '')} • โฟลเดอร์: <code>${escapeUpdateHtml(lastSrc.project_dir || projDirTxt)}</code></div>
          ${(lastSrc.errors && lastSrc.errors.length) ? `<div style="margin-top:5px;color:#fde68a;font-size:0.73rem;">⚠️ ไฟล์ที่ถูกใช้งานอยู่จึงข้าม (${lastSrc.errors.length}): ${escapeUpdateHtml(lastSrc.errors.slice(0, 3).join(', '))}</div>` : ''}
        </div>` : `<div id="winSourceUpdateResult" style="display:none;margin-top:10px;background:rgba(59,130,246,0.12);border:1px solid rgba(96,165,250,0.45);border-radius:12px;padding:10px;font-size:0.78rem;color:#dbeafe;line-height:1.5;"></div>`;

      const crossDeviceInfoHtml = isCrossDevice
        ? `<div style="margin-top:4px;font-size:0.74rem;color:#fde68a;">🌐 เปิดใช้งานข้ามอุปกรณ์ (Tailscale/LAN): เครื่องที่เปิดอยู่คือ <strong>${platLabel}</strong> (เซิร์ฟเวอร์หลักรันบน ${hostPlatLabel}) — ระบบจะเลือกลิงก์ดาวน์โหลดสำหรับ <strong>${platLabel}</strong> ให้โดยอัตโนมัติ</div>`
        : '';

      const archMismatchHtml = (u.arch_mismatch && clientPlat === 'windows') ? `
        <div style="margin-top:8px;background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.6);border-radius:10px;padding:10px;font-size:0.76rem;color:#fef3c7;">
          <div style="font-weight:800;color:#fcd34d;margin-bottom:4px;">⚠️ ตรวจพบการรันผิดสถาปัตยกรรม (Architecture Mismatch)</div>
          <div>เครื่อง Windows นี้เป็น <strong>${escapeUpdateHtml(u.os_arch || '')}</strong> แต่โปรแกรมที่เปิดอยู่เป็นรุ่น <strong>${escapeUpdateHtml(u.app_arch || '')}</strong></div>
          <button class="btn btn-amber" id="btnArchAutoRecover" style="width:100%;margin-top:7px;padding:8px;font-size:0.78rem;" onclick="triggerArchAutoRecovery('${escapeUpdateHtml(u.os_arch || '64bit')}')">
            🔧 กู้คืนและสลับเป็นรุ่น ${u.os_arch === '32bit' ? 'Windows 32-bit (Lite)' : 'Windows 64-bit'} อัตโนมัติ
          </button>
        </div>` : '';

      const selfUpdateBtnHtml = (clientPlat === 'windows' && u.is_frozen && u.latest && pInfo.downloadUrl && !isApkUrl(pInfo.downloadUrl)) ? `
        <button class="btn btn-green" id="btnWinSelfUpdate" style="width:100%;margin-top:11px;padding:11px 14px;font-size:0.84rem;" onclick="triggerWindowsSelfUpdate()">
          ⚡ อัปเดตอัตโนมัติ (Windows Self-Update • รักษา cache.db)
        </button>` : '';

      const directPkgBtnHtml = (u.latest && pInfo.downloadUrl && !isApkUrl(pInfo.downloadUrl)) ? `
        <button class="btn btn-primary" style="width:100%;margin-top:11px;padding:11px 14px;font-size:0.84rem;" onclick="triggerPlatformDownload('${clientPlat}')">
          ⬇️ ดาวน์โหลดเวอร์ชันสำหรับ ${platLabel} (${pFileLabel})
        </button>` : '';

      const canLocalWinSource = (clientPlat === 'windows' && !u.is_remote_client && u.host_platform === 'windows');
      const winSourceSectionHtml = canLocalWinSource ? `
        <button class="btn btn-green" id="btnWinSourceUpdate" style="width:100%;margin-top:9px;padding:11px 14px;font-size:0.82rem;" onclick="triggerWindowsSourceUpdate(false)">
          🔄 อัปเดตซอร์สโค้ด Windows จาก GitHub (main) โดยตรง (ไม่ต้องใช้ git.exe)
        </button>
        ${lastSrcHtml}
        <div style="margin-top:12px;background:rgba(30,41,59,0.55);border:1px solid var(--border);border-radius:12px;padding:11px 12px;">
          <div style="font-weight:700;font-size:0.83rem;color:#f8fafc;margin-bottom:6px;">🛠 ขั้นตอนและคำสั่งบิลด์ไฟล์ .exe ใหม่หลังอัปเดตโค้ด</div>
          <ol style="padding-left:18px;margin:0 0 8px 0;font-size:0.76rem;color:#cbd5e1;line-height:1.55;">
            <li>ปิดหน้าต่าง PhotoOrganizerAI เดิมก่อน (ถ้าเปิดอยู่)</li>
            <li>ดับเบิลคลิกไฟล์ <strong>${recBat}</strong> ในโฟลเดอร์โปรเจกต์เพื่อบิลด์ไฟล์ <code>.exe</code> ใหม่</li>
            <li>หรือรันคำสั่งด้านล่างผ่าน Command Prompt / PowerShell จากโฟลเดอร์โปรเจกต์</li>
          </ol>
          <div style="display:flex;flex-direction:column;gap:6px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;background:#0b1220;padding:7px 10px;border-radius:8px;">
              <code style="font-size:0.74rem;color:#86efac;overflow-x:auto;">${escapeUpdateHtml(buildCmds.win64_bat)}</code>
              <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;width:auto;flex:0 0 auto;" onclick="copyText('${escapeUpdateHtml(buildCmds.win64_bat)}')">📋 64-bit</button>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;background:#0b1220;padding:7px 10px;border-radius:8px;">
              <code style="font-size:0.74rem;color:#93c5fd;overflow-x:auto;">${escapeUpdateHtml(buildCmds.win32_bat)}</code>
              <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;width:auto;flex:0 0 auto;" onclick="copyText('${escapeUpdateHtml(buildCmds.win32_bat)}')">📋 32-bit</button>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;background:#0b1220;padding:7px 10px;border-radius:8px;">
              <code style="font-size:0.72rem;color:#fde68a;overflow-x:auto;">${escapeUpdateHtml(buildCmds.win64_ps1)}</code>
              <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;width:auto;flex:0 0 auto;" onclick="copyText('${escapeUpdateHtml(buildCmds.win64_ps1)}')">📋 PS1</button>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;background:#0b1220;padding:7px 10px;border-radius:8px;">
              <code style="font-size:0.74rem;color:#cbd5e1;overflow-x:auto;">${escapeUpdateHtml(buildCmds.restart_bat)}</code>
              <button class="btn btn-soft" style="padding:4px 9px;font-size:0.72rem;width:auto;flex:0 0 auto;" onclick="copyText('${escapeUpdateHtml(buildCmds.restart_bat)}')">📋 Run</button>
            </div>
          </div>
        </div>` : '';

      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <div style="font-weight:800;font-size:0.95rem;">🖥 อัปเดตระบบฝั่ง ${platLabel}</div>
          ${statusPill}
        </div>
        <div style="background:rgba(15,23,42,0.55);border:1px solid var(--border);border-radius:12px;padding:11px 12px;margin-bottom:12px;font-size:0.79rem;line-height:1.6;">
          <div><strong>ระบบปฏิบัติการของเครื่องนี้:</strong> ${platLabel} (${editionTxt})</div>
          <div><strong>เวอร์ชันปัจจุบัน:</strong> <span style="color:#93c5fd;font-weight:800;">v${escapeUpdateHtml(u.current_version_name)}</span> (Build ${Number(u.current_version_code || 0)}) ${u.is_frozen ? '• โหมด .exe' : '• โหมด Python Source'}</div>
          <div><strong>เวอร์ชันล่าสุดบน GitHub:</strong> <span style="color:${hasUpd ? '#4ade80' : '#cbd5e1'};font-weight:700;">${latestVerTxt}</span></div>
          <div style="font-size:0.73rem;color:var(--muted);word-break:break-all;"><strong>โฟลเดอร์โปรเจกต์:</strong> ${projDirTxt}</div>
          <div style="margin-top:6px;font-size:0.74rem;color:#93c5fd;">ℹ️ ระบบตรวจจับ OS อัตโนมัติ: เครื่อง <strong>${platLabel}</strong> จะดึงแพ็กเกจสำหรับ <strong>${platLabel}</strong> จาก <code>update.json</code> เท่านั้น (ไม่ดึงไฟล์ <code>.apk</code> ของ Android)</div>
          ${crossDeviceInfoHtml}
        </div>
        <div class="task-item">
          <div class="task-info">
            <div class="task-name">เช็กอัปเดตอัตโนมัติเมื่อเปิดแอป</div>
            <div class="task-desc">ตรวจสอบเวอร์ชันล่าสุดจาก GitHub และแจ้งเตือนทันทีเมื่อมีเวอร์ชันใหม่</div>
          </div>
          <label class="switch"><input type="checkbox" id="updAutoCheck" ${u.auto_check ? 'checked' : ''} onchange="saveUpdateSettings()"><span class="slider-sw"></span></label>
        </div>
        <div class="field">
          <label>แหล่งเช็กอัปเดต (GitHub Releases API)</label>
          <input type="text" id="updSourceUrl" value="${escapeUpdateHtml(u.source_url || '')}">
        </div>
        <div class="field">
          <label>GitHub Token (ใส่เฉพาะกรณี repo เป็น Private ${u.has_token ? '• บันทึกไว้แล้ว' : ''})</label>
          <input type="text" id="updTokenInput" placeholder="${u.has_token ? '•••••••• (บันทึกไว้แล้ว)' : 'ไม่บังคับ (สำหรับ Private Repo)'}">
        </div>
        <div class="btn-row" style="margin-top:10px;">
          <button class="btn btn-soft" style="padding:10px;font-size:0.8rem;" onclick="saveUpdateSettings()">💾 บันทึกการตั้งค่า</button>
          <button class="btn btn-primary" style="padding:10px;font-size:0.8rem;" onclick="checkUpdateNow()">🔄 เช็กอัปเดตตอนนี้</button>
        </div>
        <div id="updResultTxt" style="margin-top:10px;font-size:0.8rem;color:#93c5fd;line-height:1.45;">${escapeUpdateHtml(u.last_message || 'กด "เช็กอัปเดตตอนนี้" เพื่อตรวจสอบเวอร์ชันล่าสุด')}</div>
        ${archMismatchHtml}
        ${selfUpdateBtnHtml}
        ${directPkgBtnHtml}
        ${winSourceSectionHtml}
      `;
      return;
    }

    const permBadge = u.can_install_packages
      ? '<span style="color:#4ade80;font-weight:700;">✅ ได้รับสิทธิ์ติดตั้งอัปเดตแล้ว</span>'
      : '<button class="btn btn-amber" style="padding:7px 11px;font-size:0.76rem;" onclick="requestInstallAppPerm()">🔐 อนุญาตสิทธิ์ติดตั้งอัปเดต</button>';
    const needReinstall = hasUpd && isReinstallRequired(u.latest, u.current_version_code);
    const hasAppInfoShortcut = !!(window.AndroidBridge && window.AndroidBridge.openAppInfoSettings);
    const reinstallWarnHtml = needReinstall ? `
      <div style="margin-top:10px;background:rgba(245,158,11,0.14);border:1px solid rgba(245,158,11,0.55);border-radius:12px;padding:11px;">
        <div style="font-weight:800;font-size:0.82rem;color:#fcd34d;margin-bottom:5px;">⚠️ เวอร์ชันเก่าต้องถอนการติดตั้ง 1 ครั้งก่อนติดตั้งใหม่</div>
        <div style="font-size:0.76rem;color:#fef3c7;line-height:1.5;margin-bottom:6px;">
          1. ดาวน์โหลดไฟล์ APK ก่อน (เก็บไว้ในโฟลเดอร์ Download)<br>
          2. ถอนการติดตั้งแอปเวอร์ชันเก่าออก 1 ครั้ง<br>
          3. เปิดไฟล์ APK ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่ (หลังจากนี้จะอัปเดตทับได้ทันที)
        </div>
        <div style="font-size:0.72rem;color:#fde68a;white-space:pre-line;line-height:1.4;">${getReinstallNoticeText(u.latest).replace(/</g, '&lt;')}</div>
        ${hasAppInfoShortcut ? `<button class="btn btn-amber" style="width:100%;margin-top:8px;padding:9px;font-size:0.78rem;" onclick="openAndroidAppInfo()">⚙ 2. เปิด App Info เพื่อถอนการติดตั้งตัวเก่า</button>` : ''}
      </div>` : '';
    const updActionBtn = hasUpd
      ? (needReinstall
        ? `<button class="btn btn-green" style="width:100%;margin-top:10px;" onclick="triggerApkUpdate()">⬇ 1. ดาวน์โหลดไฟล์ APK v${u.latest.version_name} ก่อน</button>`
        : `<button class="btn btn-green" style="width:100%;margin-top:10px;" onclick="triggerApkUpdate()">⬇ ดาวน์โหลด &amp; อัปเดตเป็น v${u.latest.version_name} ทันที</button>`)
      : '';
    card.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <div style="font-weight:700;font-size:0.95rem;">🤖 อัปเดตแอป Android (.apk) • v${escapeUpdateHtml(u.current_version_name)}</div>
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
        <input type="text" id="updSourceUrl" value="${escapeUpdateHtml(u.source_url || '')}">
      </div>
      <div class="field">
        <label>GitHub Token (ใส่เฉพาะกรณี repo เป็น Private ${u.has_token ? '• บันทึกไว้แล้ว' : ''})</label>
        <input type="text" id="updTokenInput" placeholder="${u.has_token ? '•••••••• (บันทึกไว้แล้ว)' : 'ไม่บังคับ (สำหรับ Private Repo)'}">
      </div>
      <div class="btn-row" style="margin-top:10px;">
        <button class="btn btn-soft" style="padding:10px;font-size:0.8rem;" onclick="saveUpdateSettings()">💾 บันทึกการตั้งค่า</button>
        <button class="btn btn-primary" style="padding:10px;font-size:0.8rem;" onclick="checkUpdateNow()">🔄 เช็กอัปเดตตอนนี้</button>
      </div>
      <div id="updResultTxt" style="margin-top:10px;font-size:0.8rem;color:#93c5fd;line-height:1.45;">${escapeUpdateHtml(u.last_message || 'กด "เช็กอัปเดตตอนนี้" เพื่อตรวจสอบเวอร์ชันล่าสุด')}</div>
      ${reinstallWarnHtml}
      ${updActionBtn}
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
    const cmd = 'build_win64.bat';
    const winInfo = getPlatformUpdateInfo(updateState && updateState.latest, 'windows');
    const winDlBtn = (winInfo.downloadUrl && !isApkUrl(winInfo.downloadUrl))
      ? `<a class="btn btn-primary" style="text-decoration:none;width:100%;margin-top:10px;display:inline-flex;justify-content:center;" href="${escapeUpdateHtml(winInfo.downloadUrl)}" target="_blank" rel="noopener">⬇️ ดาวน์โหลดแพ็กเกจ Windows (${escapeUpdateHtml(winInfo.fileName || 'PhotoOrganizerAI Windows')})</a>`
      : '';
    extra = `
      ${winDlBtn}
      <button class="btn btn-green" style="width:100%;margin-top:8px;" onclick="selectInstallPlatform('update')">🔄 เช็กอัปเดต / อัปเดตซอร์สโค้ด Windows (ไม่ต้องใช้ git.exe)</button>
      <pre style="background:#0b1220;padding:10px;border-radius:10px;font-size:0.75rem;overflow-x:auto;color:#93c5fd;margin-top:10px;white-space:pre-wrap;">build_win64.bat   (Windows 64-bit Full AI)\nbuild_win32.bat   (Windows 32-bit Lite)\nStart_PhotoOrganizerAI_Windows.bat</pre>
      <button class="btn btn-soft" style="margin-top:6px;width:100%;" onclick="copyText('${cmd}')">📋 ${t.copy_cmd} (build_win64.bat)</button>`;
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
  const _IMG_EXT_RE = /\.(jpe?g|jfif|png|webp|gif|bmp|tiff?|heic|heif|avif|jxl|raw|cr2|cr3|nef|arw|dng|orf|rw2|raf|srw)$/i;
  const _VID_EXT_RE = /\.(mp4|mov|avi|mkv|wmv|flv|webm|m4v|3gp|3g2|mpe?g|ts|mts|m2ts|vob|ogv|rm|rmvb|asf)$/i;
  const files = rawList.filter(f => {
    const fn = f.name || '';
    const tp = (f.type || '').toLowerCase();
    if (tp.startsWith('video/') || _VID_EXT_RE.test(fn)) return false;
    return tp.startsWith('image/') || _IMG_EXT_RE.test(fn);
  });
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
      if (savedSessionToken) headers['X-Session-Token'] = savedSessionToken;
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
    autoBindOutputToInput(folderPath);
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

let _cloudOauthTimer = null;

function _escHtml(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function onCloudProviderChange() {
  const prov = document.getElementById('cloudProviderSelect').value;
  const isGooglePhotos = (prov === 'googlephotos');
  const isGoogleProvider = (prov === 'drive' || prov === 'googlephotos');
  const defaults = {
    drive: 'google_drive',
    googlephotos: 'google_photos',
    onedrive: 'onedrive',
    iclouddrive: 'icloud_drive',
    dropbox: 'dropbox',
    pcloud: 'pcloud',
    box: 'box',
  };
  const nameEl = document.getElementById('cloudRemoteName');
  if (nameEl) nameEl.value = defaults[prov] || prov;
  const nameWrap = document.getElementById('cloudRemoteNameWrap');
  if (nameWrap) nameWrap.style.display = isGooglePhotos ? 'none' : 'block';
  const goauthBox = document.getElementById('googleOauthConfigBox');
  if (goauthBox) goauthBox.style.display = isGoogleProvider ? 'block' : 'none';
  const gphotosPanel = document.getElementById('cloudGooglePhotosPanel');
  if (gphotosPanel) gphotosPanel.style.display = isGooglePhotos ? 'block' : 'none';
  const icloudBox = document.getElementById('cloudIcloudFields');
  if (icloudBox) icloudBox.style.display = (!isGooglePhotos && prov === 'iclouddrive') ? 'block' : 'none';
  const manualCreds = document.getElementById('cloudManualCreds');
  if (manualCreds) manualCreds.style.display = isGooglePhotos ? 'none' : 'block';
  const btnConn = document.getElementById('btnConnectCloud');
  if (btnConn) btnConn.style.display = isGooglePhotos ? 'none' : 'block';
  const rcloneNotes = document.getElementById('cloudRcloneNotes');
  if (rcloneNotes) rcloneNotes.style.display = isGooglePhotos ? 'none' : 'block';
}

function toggleGoogleSecretVis() {
  const inp = document.getElementById('googleClientSecretInput');
  if (!inp) return;
  inp.type = (inp.type === 'password') ? 'text' : 'password';
}

function applyGoogleOauthStatusToUi(goauth) {
  if (!goauth || typeof goauth !== 'object') return;
  const badge = document.getElementById('googleOauthStatusBadge');
  const cidInput = document.getElementById('googleClientIdInput');
  const csecInput = document.getElementById('googleClientSecretInput');
  const hint = document.getElementById('googleOauthSavedHint');
  const configured = !!goauth.configured;

  if (badge) {
    if (configured) {
      badge.textContent = '✅ ตั้งค่า OAuth ส่วนตัวแล้ว';
      badge.style.background = 'rgba(34,197,94,0.2)';
      badge.style.color = '#86efac';
      badge.style.borderColor = 'rgba(74,222,128,0.45)';
    } else {
      badge.textContent = '⚠️ ใช้ค่าส่วนกลาง rclone';
      badge.style.background = 'rgba(245,158,11,0.18)';
      badge.style.color = '#fde68a';
      badge.style.borderColor = 'rgba(245,158,11,0.45)';
    }
  }
  if (cidInput && document.activeElement !== cidInput) {
    cidInput.value = goauth.client_id || '';
  }
  if (csecInput && document.activeElement !== csecInput) {
    if (goauth.has_client_secret) {
      csecInput.value = '';
      csecInput.placeholder = `บันทึกไว้แล้ว (${goauth.masked_secret || '••••••••'}) — เว้นว่างเพื่อใช้ค่าเดิม หรือพิมพ์ใหม่`;
    } else {
      csecInput.placeholder = 'เช่น GOCSPX-xxxxxxxxxxxx';
    }
  }
  if (hint) {
    if (configured) {
      hint.style.color = '#86efac';
      hint.textContent = `ใช้งาน Client ID ส่วนตัวแล้ว (${goauth.masked_secret || 'Secret บันทึกแล้ว'}) • โปรไฟล์: ${goauth.profile_path || '_app_profile/google_oauth.json'} • rclone.conf: ${goauth.rclone_config_path || ''}`;
    } else {
      hint.style.color = '#94a3b8';
      hint.textContent = 'หากพบ Error 403: rate_limit_exceeded ตอนล็อกอิน Google Drive ให้ใส่ Google Client ID และ Client Secret ของคุณแล้วกดบันทึก';
    }
  }
}

async function saveGoogleOauthConfig(clearFlag) {
  const cidEl = document.getElementById('googleClientIdInput');
  const csecEl = document.getElementById('googleClientSecretInput');
  const btn = document.getElementById(clearFlag ? 'btnClearGoogleOauth' : 'btnSaveGoogleOauth');
  if (clearFlag && !confirm('ต้องการล้างค่า Custom Google OAuth Client ID / Secret ที่บันทึกไว้ในเครื่องใช่หรือไม่?')) {
    return;
  }
  const client_id = clearFlag ? '' : (cidEl ? cidEl.value.trim() : '');
  const client_secret = clearFlag ? '' : (csecEl ? csecEl.value.trim() : '');
  const prevTxt = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = clearFlag ? '⏳ กำลังล้างค่า...' : '⏳ กำลังบันทึก...';
  }
  try {
    const r = await api('/api/cloud/google-oauth', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({client_id, client_secret, clear: !!clearFlag}),
    });
    if (r && r.ok) {
      if (clearFlag) {
        if (cidEl) cidEl.value = '';
        if (csecEl) csecEl.value = '';
      } else if (csecEl) {
        csecEl.value = '';
      }
      applyGoogleOauthStatusToUi(r);
      toast(r.message || 'บันทึกค่า Custom Google OAuth สำเร็จ');
    } else {
      toast((r && r.message) || 'บันทึกค่า Google OAuth ไม่สำเร็จ');
    }
  } catch (err) {
    toast('บันทึกค่า Google OAuth ไม่สำเร็จ: ' + ((err && err.message) ? err.message : String(err)));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevTxt;
    }
  }
}

async function connectGooglePhotosRclone() {
  const nameEl = document.getElementById('googlePhotosRemoteName');
  const name = (nameEl && nameEl.value.trim()) ? nameEl.value.trim() : 'google_photos';
  const cid = document.getElementById('googleClientIdInput') ? document.getElementById('googleClientIdInput').value.trim() : '';
  const csec = document.getElementById('googleClientSecretInput') ? document.getElementById('googleClientSecretInput').value.trim() : '';
  const credentials = {};
  if (cid) credentials.client_id = cid;
  if (csec) credentials.client_secret = csec;
  const btn = document.getElementById('btnConnectGooglePhotosRclone');
  const prevTxt = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ กำลังเปิด OAuth...'; }
  try {
    const r = await api('/api/cloud/remotes/connect', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name, provider: 'googlephotos', credentials, use_oauth: true, use_rclone: true}),
    });
    toast(r.message || (r.ok ? 'เริ่มเชื่อมต่อ Google Photos (rclone) แล้ว' : 'เชื่อมต่อไม่สำเร็จ'));
    if (r.auth_url) {
      try {
        if (window.AndroidBridge && typeof window.AndroidBridge.openExternalUrl === 'function') {
          window.AndroidBridge.openExternalUrl(r.auth_url);
        } else {
          window.open(r.auth_url, '_blank', 'noopener');
        }
      } catch (e) {}
    }
    await loadCloudStatus();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prevTxt; }
  }
}

function pickGooglePhotosFiles() {
  const inp = document.getElementById('googlePhotosFileInput');
  if (inp) inp.click();
}

async function uploadGooglePhotosFiles(inputEl) {
  const rawList = inputEl && inputEl.files ? Array.from(inputEl.files) : Array.from(inputEl || []);
  if (inputEl && 'value' in inputEl) {
    try { inputEl.value = ''; } catch (e) {}
  }
  const _IMG_EXT_RE = /\.(jpe?g|jfif|png|webp|gif|bmp|tiff?|heic|heif|avif|jxl|raw|cr2|cr3|nef|arw|dng|orf|rw2|raf|srw)$/i;
  const _VID_EXT_RE = /\.(mp4|mov|avi|mkv|wmv|flv|webm|m4v|3gp|3g2|mpe?g|ts|mts|m2ts|vob|ogv|rm|rmvb|asf)$/i;
  let skippedVideos = 0;
  const files = rawList.filter(f => {
    const fn = f.name || '';
    const tp = (f.type || '').toLowerCase();
    if (tp.startsWith('video/') || _VID_EXT_RE.test(fn)) { skippedVideos++; return false; }
    return tp.startsWith('image/') || _IMG_EXT_RE.test(fn);
  });
  if (!files.length) {
    toast(skippedVideos > 0 ? `ข้ามวิดีโอ ${skippedVideos} ไฟล์ — ไม่พบไฟล์รูปภาพที่รองรับ` : 'ไม่พบไฟล์รูปภาพที่เลือก');
    return;
  }
  const now = new Date();
  const pad2 = n => String(n).padStart(2, '0');
  const batchFolder = `Picker_${pad2(now.getHours())}${pad2(now.getMinutes())}${pad2(now.getSeconds())}`;
  const wrap = document.getElementById('gphotosUploadProgressWrap');
  const fill = document.getElementById('gphotosUploadProgFill');
  const txt = document.getElementById('gphotosUploadStatusTxt');
  if (wrap) wrap.style.display = 'block';
  let ok = 0;
  let failed = 0;
  let folderPath = '';
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    const fname = f.name || `gphoto_${i + 1}.jpg`;
    if (txt) txt.textContent = `กำลังนำเข้ารูปจาก Google Photos (${i + 1}/${files.length}): ${fname}`;
    if (fill) fill.style.width = Math.round(((i + 1) / files.length) * 100) + '%';
    try {
      const headers = {'Content-Type': 'application/octet-stream'};
      if (savedPin) headers['X-App-Pin'] = savedPin;
      if (savedSessionToken) headers['X-Session-Token'] = savedSessionToken;
      const url = withPin('/api/external/upload?device=' + encodeURIComponent('GooglePhotos')
        + '&folder=' + encodeURIComponent(batchFolder)
        + '&filename=' + encodeURIComponent(fname));
      const res = await fetch(url, {method: 'POST', headers, body: f});
      if (res.status === 401) {
        document.getElementById('pinModal').classList.add('open');
        if (txt) txt.textContent = 'ต้องใส่รหัส PIN 6 หลักก่อนนำเข้ารูป';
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
  if (txt) {
    txt.textContent = `นำเข้ารูปจาก Google Photos เสร็จสิ้น ${ok}/${files.length} รูป`
      + (skippedVideos ? ` (ข้ามวิดีโอ ${skippedVideos} ไฟล์)` : '')
      + (failed ? ` (ล้มเหลว ${failed})` : '');
  }
  if (ok > 0 && folderPath) {
    document.getElementById('inputDir').value = folderPath;
    loadExternalDrives();
    switchView('scan');
    checkFolderResume();
    toast(`นำเข้ารูปจาก Google Photos แล้ว ${ok} รูป — กด "เริ่มสแกน" ได้ทันที (หมายเหตุ: หากต้องการลบบน Google Photos ต้องกดลบในแอป Google Photos เอง)`);
  } else {
    toast('นำเข้ารูปไม่สำเร็จ กรุณาลองใหม่อีกครั้ง');
  }
}

function pickGoogleTakeoutFolder() {
  const cur = (document.getElementById('googleTakeoutDirInput') ? document.getElementById('googleTakeoutDirInput').value.trim() : '');
  openBrowser(cur || (isDesktopHost ? '__ROOT__' : '/storage/emulated/0'), 'googleTakeoutDirInput');
}

async function inspectGoogleTakeoutFolder(dirPath) {
  const p = (dirPath || '').trim();
  const statusEl = document.getElementById('gphotosTakeoutStatus');
  if (!p) return null;
  try {
    const r = await api('/api/cloud/google-photos/takeout-inspect', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({path: p}),
    });
    if (statusEl) {
      statusEl.style.display = 'block';
      statusEl.style.color = r.ok ? '#86efac' : '#fbbf24';
      statusEl.textContent = r.message || '';
    }
    return r;
  } catch (e) {
    if (statusEl) {
      statusEl.style.display = 'block';
      statusEl.style.color = '#fca5a5';
      statusEl.textContent = 'ไม่สามารถตรวจสอบโฟลเดอร์ Takeout ได้';
    }
    return null;
  }
}

async function scanGoogleTakeoutFolder() {
  const inp = document.getElementById('googleTakeoutDirInput');
  const dirPath = inp ? inp.value.trim() : '';
  if (!dirPath) {
    pickGoogleTakeoutFolder();
    toast('กรุณาเลือกโฟลเดอร์ Google Takeout ในเครื่องหรือ USB/SSD');
    return;
  }
  const btn = document.getElementById('btnScanTakeoutFolder');
  const prevTxt = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ กำลังตรวจสอบ Takeout...'; }
  try {
    const r = await inspectGoogleTakeoutFolder(dirPath);
    if (r && r.ok && r.folder_path) {
      document.getElementById('inputDir').value = r.folder_path;
      clearActiveFolderChips();
      switchView('scan');
      checkFolderResume();
      toast(r.message || 'พร้อมสแกนโฟลเดอร์ Google Takeout แบบ Recursive Image-Only แล้ว');
    } else if (r && r.message) {
      toast(r.message);
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prevTxt; }
  }
}

async function loadCloudStatus() {
  try {
    const st = await api('/api/cloud/status');
    const badge = document.getElementById('rcloneStatusBadge');
    const sub = document.getElementById('rcloneStatusSub');
    const btnInst = document.getElementById('btnInstallRclone');
    const errBox = document.getElementById('rcloneInstallError');
    if (st.installed) {
      badge.textContent = '✅ ติดตั้ง rclone พร้อมใช้งาน' + (st.version ? ` (${st.version})` : '');
      badge.style.color = '#4ade80';
      sub.textContent = `พาธ: ${st.binary_path} • แพลตฟอร์ม: ${st.platform}`;
      btnInst.style.display = 'none';
      if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
    } else {
      badge.textContent = '⚠️ ยังไม่ได้ติดตั้ง rclone';
      badge.style.color = '#fbbf24';
      if (st.platform === 'android') {
        const dirNote = st.install_dir ? ` (ปลายทาง: ${st.install_dir})` : '';
        sub.textContent = (st.install_hint || 'กดปุ่มติดตั้งอัตโนมัติ (ดาวน์โหลด rclone ARM64 เข้า App Sandbox โดยไม่ต้องใช้ Termux)') + dirNote;
      } else {
        sub.textContent = `กดปุ่มติดตั้งอัตโนมัติ หรือรันคำสั่ง: ${st.install_hint || 'rclone'}`;
      }
      btnInst.style.display = 'inline-flex';
    }

    if (st.google_oauth) {
      applyGoogleOauthStatusToUi(st.google_oauth);
    }

    const oauthJob = st.oauth_job || {};
    const oauthBanner = document.getElementById('cloudOauthBanner');
    const oauthMsg = document.getElementById('cloudOauthMsg');
    const oauthLink = document.getElementById('cloudOauthLink');
    const curProv = document.getElementById('cloudProviderSelect') ? document.getElementById('cloudProviderSelect').value : '';
    const showOauthForCurProv = (curProv !== 'googlephotos') || (oauthJob.provider === 'googlephotos');
    if (showOauthForCurProv && (oauthJob.status === 'pending' || oauthJob.status === 'success' || oauthJob.status === 'failed')) {
      oauthBanner.style.display = 'block';
      oauthMsg.textContent = oauthJob.message || '';
      if (oauthJob.auth_url && oauthJob.status === 'pending') {
        oauthLink.href = oauthJob.auth_url;
        oauthLink.style.display = 'inline-flex';
      } else {
        oauthLink.style.display = 'none';
      }
      if (oauthJob.status === 'pending' && !_cloudOauthTimer) {
        _cloudOauthTimer = setTimeout(() => { _cloudOauthTimer = null; loadCloudStatus(); }, 3000);
      }
    } else {
      oauthBanner.style.display = 'none';
    }

    const list = document.getElementById('cloudRemotesList');
    const remotes = st.remotes || [];
    if (!remotes.length) {
      list.innerHTML = '<div style="font-size:0.78rem;color:var(--muted);padding:4px 0;">ยังไม่มีบัญชีคลาวด์ที่เชื่อมต่อ — เลือกผู้ให้บริการด้านล่างเพื่อเชื่อมต่อ</div>';
      return;
    }
    list.innerHTML = '';
    remotes.forEach(r => {
      const row = document.createElement('div');
      row.className = 'list-row';
      const safeName = _escHtml(r.name);
      const jsName = String(r.name || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const webdavTag = r.webdav_active ? ` • 🟢 WebDAV :${r.webdav_port}` : '';
      row.innerHTML = `
        <span style="font-size:1.3rem;">${_escHtml(r.icon || '☁️')}</span>
        <div class="list-body">
          <div class="list-title">${safeName}</div>
          <div class="list-sub">${_escHtml(r.provider_name || r.provider)}${webdavTag}</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
          <button class="btn btn-green" style="padding:7px 10px;font-size:0.73rem;" onclick="scanCloudRemote('${jsName}', this)">🔍 สแกนทุกโฟลเดอร์รูปภาพบนคลาวด์นี้</button>
          <button class="btn btn-soft" style="padding:7px 9px;font-size:0.73rem;" title="ลบบัญชีคลาวด์" onclick="deleteCloudRemote('${jsName}')">🗑</button>
        </div>
      `;
      list.appendChild(row);
    });
  } catch (e) {}
}

async function installRcloneAuto() {
  const btn = document.getElementById('btnInstallRclone');
  const errBox = document.getElementById('rcloneInstallError');
  btn.disabled = true;
  const prevTxt = btn.textContent;
  btn.textContent = '⏳ กำลังดาวน์โหลดและติดตั้ง rclone...';
  if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
  try {
    const r = await api('/api/cloud/install-rclone', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({})
    });
    if (r && r.ok) {
      if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
      toast(r.message || 'ติดตั้ง rclone สำเร็จ');
    } else {
      const detail = (r && (r.message || r.error)) || 'ติดตั้ง rclone ไม่สำเร็จ (ไม่ได้รับรายละเอียดข้อผิดพลาดจากเซิร์ฟเวอร์)';
      if (errBox) {
        errBox.textContent = '❌ ' + detail;
        errBox.style.display = 'block';
      }
      toast(detail);
    }
    await loadCloudStatus();
  } catch (err) {
    const errMsg = 'ติดตั้ง rclone ไม่สำเร็จ: ' + ((err && err.message) ? err.message : String(err || 'เกิดข้อผิดพลาดในการเชื่อมต่อ'));
    if (errBox) {
      errBox.textContent = '❌ ' + errMsg;
      errBox.style.display = 'block';
    }
    toast(errMsg);
  } finally {
    btn.disabled = false;
    btn.textContent = prevTxt;
  }
}

async function connectCloudRemote() {
  const provider = document.getElementById('cloudProviderSelect').value;
  if (provider === 'googlephotos') {
    toast('Google Photos ใช้โหมด Picker / Takeout — กรุณาใช้ปุ่มช่องทางที่ 1 หรือช่องทางที่ 2 ด้านบน');
    return;
  }
  const name = document.getElementById('cloudRemoteName').value.trim();
  const appleId = (document.getElementById('cloudAppleId') ? document.getElementById('cloudAppleId').value.trim() : '');
  const applePass = (document.getElementById('cloudApplePass') ? document.getElementById('cloudApplePass').value : '');
  const tokenJson = (document.getElementById('cloudTokenJson') ? document.getElementById('cloudTokenJson').value.trim() : '');
  const gClientId = (document.getElementById('googleClientIdInput') ? document.getElementById('googleClientIdInput').value.trim() : '');
  const gClientSec = (document.getElementById('googleClientSecretInput') ? document.getElementById('googleClientSecretInput').value.trim() : '');
  const credentials = {};
  if (appleId) credentials.apple_id = appleId;
  if (applePass) credentials.password = applePass;
  if (tokenJson) credentials.token = tokenJson;
  if (provider === 'drive') {
    if (gClientId) credentials.client_id = gClientId;
    if (gClientSec) credentials.client_secret = gClientSec;
  }

  const btn = document.getElementById('btnConnectCloud');
  btn.disabled = true;
  btn.textContent = '⏳ กำลังเชื่อมต่อคลาวด์...';
  try {
    const r = await api('/api/cloud/remotes/connect', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({name, provider, credentials, use_oauth: !tokenJson && provider !== 'iclouddrive'})
    });
    toast(r.message || (r.ok ? 'เริ่มเชื่อมต่อแล้ว' : 'เชื่อมต่อไม่สำเร็จ'));
    if (r.auth_url) {
      try {
        if (window.AndroidBridge && typeof window.AndroidBridge.openExternalUrl === 'function') {
          window.AndroidBridge.openExternalUrl(r.auth_url);
        } else {
          window.open(r.auth_url, '_blank', 'noopener');
        }
      } catch (e) {}
    }
    await loadCloudStatus();
  } finally {
    btn.disabled = false;
    btn.textContent = '☁️ เชื่อมต่อบัญชีคลาวด์นี้';
  }
}

async function scanCloudRemote(remoteName, btnEl) {
  if (!remoteName) return;
  const prevTxt = btnEl ? btnEl.textContent : '';
  if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ กำลังดึงรูปจากคลาวด์...'; }
  toast(`กำลังเปิด WebDAV bridge และค้นหารูปภาพทุกโฟลเดอร์บน ${remoteName}: (ข้ามวิดีโอทุกสกุล)...`);
  try {
    const r = await api('/api/cloud/scan', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({remote: remoteName})
    });
    toast(r.message || (r.ok ? 'ดึงรูปจากคลาวด์สำเร็จ' : 'สแกนคลาวด์ไม่สำเร็จ'));
    if (r.ok && r.folder_path) {
      document.getElementById('inputDir').value = r.folder_path;
      loadExternalDrives();
      loadCloudStatus();
      switchView('scan');
      checkFolderResume();
    }
  } finally {
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = prevTxt; }
  }
}

async function deleteCloudRemote(remoteName) {
  if (!remoteName) return;
  if (!confirm(`ต้องการยกเลิกการเชื่อมต่อบัญชีคลาวด์ "${remoteName}" ใช่หรือไม่?`)) return;
  const r = await api('/api/cloud/remotes/delete', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({name: remoteName})
  });
  toast(r.message || (r.ok ? 'ลบบัญชีคลาวด์แล้ว' : 'ลบไม่สำเร็จ'));
  loadCloudStatus();
}

// Output is always bound to <Input>/_PhotoOrganizer_Output (never remembered across folders)
function autoBindOutputToInput(dir) {
  const out = document.getElementById('outputDir');
  if (!out) return;
  if (!dir) { out.value = ''; return; }
  const useBack = dir.indexOf('\\') >= 0 || /^[A-Za-z]:/.test(dir);
  const sep = useBack ? '\\' : '/';
  const base = dir.replace(/[\\/]+$/, '');
  out.value = (base || dir) + sep + '_PhotoOrganizer_Output';
}

async function checkFolderResume() {
  const dir = document.getElementById('inputDir').value.trim();
  autoBindOutputToInput(dir);
  if (!dir) { folderResumeInfo = null; renderResumeBanner(); return; }
  try {
    folderResumeInfo = await api('/api/resume?input_dir=' + encodeURIComponent(dir));
  } catch (e) { folderResumeInfo = null; }
  renderResumeBanner();
}

function renderResumeBanner() {
  const banner = document.getElementById('resumeBanner');
  if (folderResumeInfo && folderResumeInfo.is_unfinished) {
    banner.textContent = tr('resume_unfinished')
      .replace('{cached}', folderResumeInfo.cached_count)
      .replace('{total}', folderResumeInfo.total_files)
      .replace('{resume}', tr('btn_resume'))
      .replace('{rescan}', tr('btn_rescan'));
    banner.style.display = 'block';
  } else if (folderResumeInfo && folderResumeInfo.has_cache) {
    banner.textContent = tr('resume_cached')
      .replace('{cached}', folderResumeInfo.cached_count)
      .replace('{start}', tr('btn_start'))
      .replace('{rescan}', tr('btn_rescan'));
    banner.style.display = 'block';
  } else {
    banner.style.display = 'none';
  }
}

function renderCatChips(counts) {
  window._lastGalleryCounts = counts || {};
  const wrap = document.getElementById('galCats');
  if (!wrap) return;
  wrap.innerHTML = '';
  const keyToI18n = {
    '4_Blurry_or_ClosedEyes': 'cat_blurry',
    '3_Duplicates': 'cat_dup',
    '2_Review_Sets': 'cat_set',
    '1_Best_Picks': 'cat_best',
  };
  CATEGORIES.forEach(c => {
    const cnt = (counts && counts[c.key]) || 0;
    const btn = document.createElement('button');
    btn.className = 'chip' + (activeCat === c.key ? ' active' : '');
    const lbl = keyToI18n[c.key] ? tr(keyToI18n[c.key]) : c.short;
    btn.innerHTML = `<span>${lbl}</span><span class="cnt">${cnt}</span>`;
    btn.onclick = () => { activeCat = c.key; activeBlurFilter = 'all'; activeMonthFilter = 'all'; galPage = 1; renderCatChips(counts); loadGallery(); };
    wrap.appendChild(btn);
  });
}

let pollTimerId = null;
let lastGalleryVer = -1;
let lastLiveGalReloadAt = 0;

function scheduleNextPoll() {
  if (pollTimerId) clearTimeout(pollTimerId);
  const delay = (lastRunState === 'running' || lastRunState === 'stopping') ? 750 : 2500;
  pollTimerId = setTimeout(async () => {
    await pollStatus();
    scheduleNextPoll();
  }, delay);
}

function formatTelemetryDuration(seconds) {
  if (seconds == null || !isFinite(seconds) || seconds < 0) return '--';
  const totalSec = Math.max(0, Math.round(seconds));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  const uh = tr('tele_unit_h') || 'h';
  const um = tr('tele_unit_m') || 'm';
  const us = tr('tele_unit_s') || 's';
  const sep = (currentLang === 'zh' || currentLang === 'ja' || currentLang === 'ko') ? '' : ' ';
  if (h > 0) return m > 0 ? `${h}${sep}${uh} ${m}${sep}${um}` : `${h}${sep}${uh}`;
  if (m > 0) return s > 0 ? `${m}${sep}${um} ${s}${sep}${us}` : `${m}${sep}${um}`;
  return `${s}${sep}${us}`;
}

function formatClockTime(unixSec) {
  if (unixSec == null || !isFinite(unixSec) || unixSec <= 0) return '--:--';
  const d = new Date(unixSec * 1000);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${hh}:${mm}`;
}

function renderScanTelemetry(tele, runState) {
  window._lastTelemetry = tele || null;
  const panel = document.getElementById('scanTelemetryPanel');
  if (!panel) return;
  if (!tele || !tele.has_data) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'block';
  const isDone = !!tele.completed && runState === 'idle';
  const isPaused = !!tele.paused || runState === 'paused';
  panel.classList.toggle('tele-done', isDone);
  panel.classList.toggle('tele-paused', !isDone && isPaused);

  const lblSpeed = document.getElementById('teleLblSpeed');
  const valElapsed = document.getElementById('teleValElapsed');
  const valRemaining = document.getElementById('teleValRemaining');
  const valTotal = document.getElementById('teleValTotal');
  const valSpeed = document.getElementById('teleValSpeed');
  const sumEl = document.getElementById('teleSummaryTxt');
  const ppsUnit = tr('tele_pps') || 'photos/s';
  const finishLbl = tr('tele_finish_at') || 'Done';
  const totalPrefix = tr('tele_total_prefix') || 'Total';

  const elapsedStr = formatTelemetryDuration(tele.elapsed_sec);
  if (valElapsed) {
    valElapsed.textContent = isPaused ? `${elapsedStr} (${tr('tele_paused_tag') || 'Paused'})` : elapsedStr;
  }

  if (isDone) {
    if (lblSpeed) lblSpeed.textContent = tr('tele_avg_speed') || '⚡ Avg Speed';
    if (valRemaining) valRemaining.textContent = '0' + ((currentLang === 'zh' || currentLang === 'ja' || currentLang === 'ko') ? '' : ' ') + (tr('tele_unit_s') || 's');
    const finClock = formatClockTime(tele.finish_timestamp);
    if (valTotal) valTotal.textContent = `${totalPrefix} ${elapsedStr} • ${finishLbl} ${finClock}`;
    const avgSpd = (tele.avg_speed_pps != null ? tele.avg_speed_pps : tele.speed_pps) || 0;
    const spdStr = `${Number(avgSpd).toFixed(1)} ${ppsUnit}`;
    if (valSpeed) valSpeed.textContent = spdStr;
    if (sumEl) {
      sumEl.style.display = 'block';
      sumEl.textContent = `${tr('tele_done_summary') || '✅ Completed'} • ${totalPrefix} ${elapsedStr} • ${tr('tele_avg_speed') || '⚡ Avg Speed'} ${spdStr} • ${finishLbl} ${finClock}`;
    }
  } else {
    if (lblSpeed) lblSpeed.textContent = tr('tele_speed') || '⚡ Speed';
    if (valRemaining) {
      valRemaining.textContent = (tele.remaining_sec != null) ? ('~' + formatTelemetryDuration(tele.remaining_sec)) : '--';
    }
    if (valTotal) {
      if (tele.est_total_sec != null && tele.finish_timestamp != null) {
        valTotal.textContent = `${totalPrefix} ~${formatTelemetryDuration(tele.est_total_sec)} • ${finishLbl} ${formatClockTime(tele.finish_timestamp)}`;
      } else {
        valTotal.textContent = '--';
      }
    }
    if (valSpeed) {
      const spd = tele.speed_pps || 0;
      valSpeed.textContent = spd > 0 ? `${Number(spd).toFixed(1)} ${ppsUnit}` : '--';
    }
    if (sumEl) sumEl.style.display = 'none';
  }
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
    const stateLabel = {
      idle: tr('state_idle'),
      running: tr('state_running'),
      paused: tr('state_paused'),
      stopping: tr('state_stopping'),
    }[s.run_state] || s.run_state;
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
        document.getElementById('bulkProgressText').textContent = '🗑 ' + translateScanStatus(bo.message || 'กำลังลบไฟล์...', currentLang);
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
    const stEl = document.getElementById('statusTxt');
    window._lastRawStatusMessage = s.status_message || '';
    const isDefaultIdleMsg = s.run_state === 'idle' && pctVal === 0 && (s.status_message || '').startsWith('พร้อมใช้งาน');
    if (isDefaultIdleMsg) {
      delete stEl.dataset.hasLiveStatus;
      stEl.textContent = tr('status_ready_hint');
    } else {
      stEl.dataset.hasLiveStatus = '1';
      stEl.textContent = translateScanStatus(s.status_message, currentLang);
    }
    const gCounts = s.gallery_counts || {};
    const cObj = s.counts || {};
    document.getElementById('cntBlurry').textContent = Math.max(cObj.blurry || 0, gCounts['4_Blurry_or_ClosedEyes'] || 0);
    document.getElementById('cntDup').textContent = Math.max(cObj.dup || 0, gCounts['3_Duplicates'] || 0);
    document.getElementById('cntSet').textContent = Math.max(cObj.set || 0, gCounts['2_Review_Sets'] || 0);
    document.getElementById('cntBest').textContent = Math.max(cObj.best || 0, gCounts['1_Best_Picks'] || 0);
    renderScanTelemetry(s.telemetry || null, s.run_state);
    updateStorageSavedUi(s.storage_saved || null);
    const btnUndo = document.getElementById('btnSpeedUndo');
    if (btnUndo) btnUndo.disabled = !s.can_undo_review;
    if (window.AiSecretary) {
      AiSecretary.onStatusPoll(s, lastRunState);
    }
    if (lastRunState === 'running' && s.run_state === 'idle' && typeof loadCollectionsView === 'function') {
      loadCollectionsView();
    }

    const isRunning = s.run_state === 'running';
    const isPaused = s.run_state === 'paused';
    const isActive = isRunning || isPaused || s.run_state === 'stopping';
    latestSessionInfo = s.latest_session || null;

    // Show quick-recovery banner when app was restarted/closed and cache history exists but gallery is still empty
    const totalInGal = Object.values(s.gallery_counts || {}).reduce((a, b) => a + b, 0);
    const lsBanner = document.getElementById('latestSessionBanner');
    if (!isActive && latestSessionInfo && totalInGal === 0 && loadedSessionId !== latestSessionInfo.session_id) {
      document.getElementById('latestSessionText').textContent = currentLang === 'th'
        ? `💾 พบประวัติล่าสุด #${latestSessionInfo.session_id} (${latestSessionInfo.folder_name} • ${latestSessionInfo.status} • ซ้ำ ${latestSessionInfo.duplicate_count} / เบลอ ${latestSessionInfo.blurry_count} / Best ${latestSessionInfo.best_count})`
        : `💾 Latest session #${latestSessionInfo.session_id} (${latestSessionInfo.folder_name} • ${latestSessionInfo.status} • ${tr('cat_dup')} ${latestSessionInfo.duplicate_count} / ${tr('cat_blurry')} ${latestSessionInfo.blurry_count} / ${tr('cat_best')} ${latestSessionInfo.best_count})`;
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

    // Real-time multi-device sync fallback via sync_ver counter
    if (s.sync_ver != null) {
      if (lastSyncVer === -1) {
        lastSyncVer = s.sync_ver;
      } else if (s.sync_ver !== lastSyncVer) {
        lastSyncVer = s.sync_ver;
        if (currentView === 'gallery') loadGallery();
        if (currentView === 'trash') loadTrash();
      }
    }

    const badge = document.getElementById('trashNavBadge');
    const tc = s.trash_summary ? s.trash_summary.item_count : 0;
    badge.textContent = tc;
    badge.classList.toggle('show', tc > 0);
    const qbadge = document.getElementById('qnavTrashBadge');
    if (qbadge) {
      qbadge.textContent = tc;
      qbadge.classList.toggle('show', tc > 0);
    }

    // Always keep Gallery category chip counts updated in real time (even before opening Gallery tab)
    renderCatChips(s.gallery_counts || {});
    if (currentView === 'gallery') {
      const galVerChanged = (s.gallery_ver != null && s.gallery_ver !== lastGalleryVer);
      if (s.gallery_ver != null) lastGalleryVer = s.gallery_ver;
      const nowMs = Date.now();
      if (lastRunState !== s.run_state || (galVerChanged && (nowMs - lastLiveGalReloadAt >= 700 || !isActive))) {
        lastLiveGalReloadAt = nowMs;
        loadGallery();
      }
    } else if (s.gallery_ver != null) {
      lastGalleryVer = s.gallery_ver;
    }
    if (lastRunState !== 'idle' && s.run_state === 'idle') {
      checkFolderResume();
      if (!s.last_error) toast('สแกนเสร็จแล้ว! แตะแท็บแกลเลอรีเพื่อดูผล');
    }
    const prevRunState = lastRunState;
    lastRunState = s.run_state;
    if (prevRunState !== lastRunState) scheduleNextPoll();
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
    bokeh_sensitivity: (document.getElementById('bokehSensSelect') || {}).value || 'medium',
    set_time_gap_minutes: Number((document.getElementById('setTimeGapSelect') || {}).value || 20),
    mode: currentMode,
    grouping_mode: (document.getElementById('exportGroupingSelect') || {}).value || 'flat',
    run_blur: document.getElementById('chkBlur').checked,
    run_duplicates: document.getElementById('chkDup').checked,
    run_grouping: document.getElementById('chkGroup').checked,
  };
}

async function startScan() {
  const payload = buildScanPayload();
  const r = await api('/api/scan/start', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
  });
  toast(r.message || (r.ok ? 'เริ่มสแกนแล้ว' : 'ไม่สามารถเริ่มได้'));
  if (r.ok && window.AiSecretary) {
    AiSecretary.announceCommandStart(payload.mode || 'inplace');
  }
  pollStatus();
}

async function pauseScan() {
  await api('/api/scan/pause', {method:'POST'});
  toast('กำลังหยุดชั่วคราว...');
  if (window.AiSecretary) AiSecretary.announcePause();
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
  await checkFolderResume();
  document.getElementById('outputDir').value = r.output_folder;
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
  if (window.AiSecretary) AiSecretary.announceStop();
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
  toast(r.message || 'Cleared cache');
  if (window.AiSecretary && typeof AiSecretary.resetSession === 'function') {
    AiSecretary.resetSession();
  }
  await checkFolderResume();
  pollStatus();
}

function renderStars(n) {
  const s = Math.max(0, Math.min(5, Number(n) || 0));
  if (!s) return '';
  return '★'.repeat(s) + '☆'.repeat(5 - s);
}

function shortBlurBadge(bt) {
  if (bt === 'bokeh') return {txt: tr('blur_badge_bokeh'), cls: 'blur-bokeh'};
  if (bt === 'portrait_dof') return {txt: tr('blur_badge_portrait_dof'), cls: 'blur-bokeh'};
  if (bt === 'back_focus') return {txt: tr('blur_badge_back_focus'), cls: 'blur-warn'};
  if (bt === 'motion_blur') return {txt: tr('blur_badge_motion'), cls: 'blur-warn'};
  if (bt === 'soft_blur') return {txt: tr('blur_badge_soft'), cls: 'blur-warn'};
  return null;
}

function renderBlurFilterChips(counts, totalUnfiltered) {
  const wrap = document.getElementById('galBlurFilters');
  if (!wrap) return;
  const showCats = (activeCat === '4_Blurry_or_ClosedEyes' || activeCat === '1_Best_Picks');
  const defs = [
    {k: 'all', lbl: tr('blur_filter_all'), cnt: totalUnfiltered || 0},
    {k: 'motion_blur', lbl: tr('blur_badge_motion'), cnt: (counts && counts.motion_blur) || 0},
    {k: 'back_focus', lbl: tr('blur_badge_back_focus'), cnt: (counts && counts.back_focus) || 0},
    {k: 'soft_blur', lbl: tr('blur_badge_soft'), cnt: (counts && counts.soft_blur) || 0},
    {k: 'bokeh', lbl: tr('blur_badge_bokeh'), cnt: (counts && counts.bokeh) || 0},
    {k: 'portrait_dof', lbl: tr('blur_badge_portrait_dof'), cnt: (counts && counts.portrait_dof) || 0},
    {k: 'sharp', lbl: tr('blur_filter_sharp'), cnt: (counts && counts.sharp) || 0},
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

function renderMonthFilterChips(monthCounts, monthProgress) {
  const wrap = document.getElementById('galMonthFilters');
  const bar = document.getElementById('galMonthProgressBar');
  if (!wrap) return;
  const keys = Object.keys(monthCounts || {});
  if (keys.length === 0) {
    wrap.style.display = 'none';
    if (bar) bar.style.display = 'none';
    return;
  }
  wrap.style.display = 'flex';
  wrap.innerHTML = '';
  const totalAll = keys.reduce((acc, k) => acc + (monthCounts[k] || 0), 0);
  const defs = [{ k: 'all', lbl: '📅 ทุกเดือน/ปี', cnt: totalAll }].concat(
    keys.map(k => ({ k, lbl: k === 'unknown' ? '📅 ไม่ทราบวันที่' : `📅 ${k}`, cnt: monthCounts[k] || 0 }))
  );
  defs.forEach(d => {
    const b = document.createElement('button');
    b.className = 'chip' + (activeMonthFilter === d.k ? ' active' : '');
    b.innerHTML = `<span>${d.lbl}</span><span class="cnt">${d.cnt}</span>`;
    b.onclick = () => { activeMonthFilter = d.k; galPage = 1; loadGallery(); };
    wrap.appendChild(b);
  });
  if (bar && monthProgress) {
    const tot = Math.max(1, monthProgress.total || 0);
    const clr = monthProgress.cleared || 0;
    const pct = Math.min(100, Math.round((clr / tot) * 100));
    const lblMonth = monthProgress.month && monthProgress.month !== 'all' ? monthProgress.month : 'ทั้งหมด';
    bar.style.display = 'flex';
    document.getElementById('galMonthProgressTxt').textContent = `📅 ${lblMonth}: เคลียร์แล้ว ${clr} / ${monthProgress.total || 0} รูป (เหลือ ${monthProgress.remaining || 0})`;
    document.getElementById('galMonthProgressFill').style.width = pct + '%';
    document.getElementById('galMonthProgressPct').textContent = pct + '%';
  }
}

let _galReqSeq = 0;
let _galRenderedSig = '';

async function loadGallery() {
  const reqSeq = ++_galReqSeq;
  const data = await api('/api/gallery?category=' + encodeURIComponent(activeCat)
    + '&page=' + galPage + '&page_size=60&blur_type=' + encodeURIComponent(activeBlurFilter)
    + '&month=' + encodeURIComponent(activeMonthFilter));
  if (reqSeq !== _galReqSeq) return;
  renderBlurFilterChips(data.blur_counts || {}, data.total_unfiltered != null ? data.total_unfiltered : data.total);
  renderMonthFilterChips(data.month_counts || {}, data.month_progress || null);
  galTotalPages = Math.max(1, Math.ceil((data.total || 0) / (data.page_size || 60)));
  if (galPage > galTotalPages) {
    galPage = galTotalPages;
    return loadGallery();
  }
  galItems = data.items || [];
  document.getElementById('galInfo').textContent = tr('gal_info_tpl')
    .replace('{total}', data.total)
    .replace('{checked}', data.checked_count);
  const grid = document.getElementById('photoGrid');
  const empty = document.getElementById('galEmpty');
  const pager = document.getElementById('galPager');
  empty.style.display = galItems.length ? 'none' : 'block';

  if (galTotalPages > 1) {
    pager.style.display = 'flex';
    document.getElementById('galPageInfo').textContent = tr('gal_page_info_tpl')
      .replace('{cur}', galPage)
      .replace('{tot}', galTotalPages)
      .replace('{total}', data.total);
    document.getElementById('btnGalPrev').disabled = galPage <= 1;
    document.getElementById('btnGalNext').disabled = galPage >= galTotalPages;
  } else {
    pager.style.display = 'none';
  }

  const nextSig = activeCat + '|' + galPage + '|' + activeBlurFilter + '|' + activeMonthFilter + '|'
    + galItems.map(it => (it.key || '') + ':' + (it.active_path || '')).join(',');

  // Patch checkmarks in place without wiping DOM/aborting in-flight thumbnails when item list is unchanged
  if (nextSig === _galRenderedSig && grid.querySelectorAll('.pcard').length === galItems.length) {
    const cards = grid.querySelectorAll('.pcard');
    galItems.forEach((it, idx) => {
      const card = cards[idx];
      if (!card) return;
      card.classList.toggle('checked', !!it.checked);
      const chk = card.querySelector('.pcard-chk');
      if (chk) chk.textContent = it.checked ? '✓' : '';
    });
  } else {
    _galRenderedSig = nextSig;
    const frag = document.createDocumentFragment();
    let lastRenderedSetId = null;
    let lastRenderedDupGid = null;
    galItems.forEach((it, idx) => {
      // In Review Sets, insert a clear Set Recommendation Header before each set group (>= 2 photos)
      if (activeCat === '2_Review_Sets' && it.set_id != null && it.set_id !== lastRenderedSetId) {
        lastRenderedSetId = it.set_id;
        const hdr = document.createElement('div');
        hdr.className = 'set-group-hdr';
        const bestTxt = it.best_in_set_name ? tr('gal_set_best_tpl').replace('{name}', it.best_in_set_name) : tr('gal_set_compare');
        const setSzTxt = it.set_size ? tr('gal_set_photos_tpl').replace('{n}', it.set_size) : '';
        hdr.innerHTML = `<span>${tr('gal_set_hdr_tpl').replace('{id}', it.set_id)}${setSzTxt}</span><span style="color:#fde68a;">${bestTxt}</span>`;
        frag.appendChild(hdr);
      }
      // In Duplicates, insert a clear Duplicate Group Header before each duplicate group (>= 2 photos)
      if (activeCat === '3_Duplicates' && it.dup_group_id != null && it.dup_group_id !== lastRenderedDupGid) {
        lastRenderedDupGid = it.dup_group_id;
        const hdr = document.createElement('div');
        hdr.className = 'set-group-hdr';
        const szTxt = it.dup_group_size ? tr('gal_set_photos_tpl').replace('{n}', it.dup_group_size) : '';
        hdr.innerHTML = `<span>${tr('gal_dup_hdr_tpl').replace('{id}', it.dup_group_id)}${szTxt}</span><span style="color:#fde68a;">${tr('gal_dup_compare')}</span>`;
        frag.appendChild(hdr);
      }

      const card = document.createElement('div');
      card.className = 'pcard' + ((it.is_set_best || it.is_dup_original) ? ' is-best' : '') + (it.checked ? ' checked' : '');
      const thumbUrl = withPin('/api/thumb?size=300&path=' + encodeURIComponent(it.active_path));

      const blurTip = (it.blur_metrics_tooltip || `blur_type=${it.blur_type || 'sharp'} | center_lap=${it.center_sharpness || 0}, border_lap=${it.border_sharpness || 0}, max_patch_lap=${it.max_patch_lap || 0}, motion_ratio=${it.motion_ratio || 1}, edge_sharpness=${it.edge_sharpness || 0}`).replace(/"/g, '&quot;');
      let badgeHtml = '';
      if (activeCat === '3_Duplicates') {
        if (it.is_dup_original) {
          badgeHtml = `<div class="pcard-badge best-one" title="${blurTip}">${tr('gal_dup_orig_badge')}</div>`;
        } else {
          badgeHtml = `<div class="pcard-badge blur-warn" title="${blurTip}">${tr('gal_dup_copy_badge')}</div>`;
        }
      } else if ((activeCat === '1_Best_Picks' || activeCat === '2_Review_Sets') && it.star_rating > 0) {
        if (it.is_set_best) {
          badgeHtml = `<div class="pcard-badge best-one" title="${blurTip}">⭐#1 ${renderStars(it.star_rating)}</div>`;
        } else {
          const rankTag = it.set_rank > 0 ? `#${it.set_rank} ` : '';
          badgeHtml = `<div class="pcard-badge stars" title="${blurTip}">${rankTag}${renderStars(it.star_rating)}</div>`;
        }
      } else {
        const bb = shortBlurBadge(it.blur_type);
        if (bb) badgeHtml = `<div class="pcard-badge ${bb.cls}" title="${blurTip}">${bb.txt}</div>`;
      }

      const metaExtra = (activeCat === '2_Review_Sets' || activeCat === '1_Best_Picks') && it.recommend_note
        ? it.recommend_note
        : `${tr('gal_sharp_short')} ${it.sharpness} • C:${it.center_sharpness || 0}/B:${it.border_sharpness || 0}`;
      card.title = it.blur_metrics_tooltip || '';
      card.innerHTML = `
        <img loading="lazy" decoding="async" src="${thumbUrl}" alt="">
        <div class="pcard-chk">${it.checked ? '✓' : ''}</div>
        ${badgeHtml}
        <div class="pcard-meta" title="${blurTip}">${it.filename} • ${metaExtra}</div>
      `;
      const imgEl = card.querySelector('img');
      if (imgEl) {
        imgEl.onerror = () => {
          if (!imgEl.dataset.retried) {
            imgEl.dataset.retried = '1';
            imgEl.src = thumbUrl + '&_r=' + Date.now();
          } else {
            imgEl.style.opacity = '0.25';
          }
        };
      }
      card.querySelector('.pcard-chk').onclick = (ev) => {
        ev.stopPropagation();
        toggleItemCheck(it.key, !it.checked);
      };
      card.onclick = () => openZoom(idx);
      frag.appendChild(card);
    });
    grid.replaceChildren(frag);
  }

  galHasImported = !!data.has_imported;
  const bar = document.getElementById('galActionBar');
  document.getElementById('selSummary').textContent = tr('gal_sel_summary_tpl').replace('{n}', data.checked_count);
  document.getElementById('selBytes').textContent = tr('gal_sel_bytes_tpl').replace('{sz}', data.checked_bytes_fmt);
  const btnIos = document.getElementById('btnIosDelete');
  if (btnIos) btnIos.style.display = isIOSClient ? 'flex' : 'none';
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

let _pendingPreviewConfirmFn = null;
let _undoBarTimer = null;

function closeActionPreviewModal() {
  _pendingPreviewConfirmFn = null;
  const m = document.getElementById('actionPreviewModal');
  if (m) m.classList.remove('open');
}

function hideUndoBar() {
  if (_undoBarTimer) { clearTimeout(_undoBarTimer); _undoBarTimer = null; }
  const bar = document.getElementById('undoActionBar');
  if (bar) bar.style.display = 'none';
}

function showUndoBar(label) {
  const bar = document.getElementById('undoActionBar');
  const txt = document.getElementById('undoActionText');
  const btn = document.getElementById('btnUndoAction');
  if (!bar || !txt) return;
  txt.textContent = `ดำเนินการแล้ว: ${label || 'รายการล่าสุด'}`;
  if (btn) { btn.disabled = false; btn.textContent = '↩️ เลิกทำ (Undo)'; }
  bar.style.display = 'flex';
  if (_undoBarTimer) clearTimeout(_undoBarTimer);
  _undoBarTimer = setTimeout(hideUndoBar, 25000);
}

async function executeUndoLastAction() {
  const btn = document.getElementById('btnUndoAction');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ กำลังเลิกทำ...'; }
  try {
    const r = await api('/api/action/undo', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
    toast((r && r.message) || 'เลิกทำรายการล่าสุดแล้ว');
    hideUndoBar();
    handleActionPostResult(r);
    if (typeof loadGallery === 'function') loadGallery();
    if (typeof loadTrash === 'function') loadTrash();
    if (typeof pollStatus === 'function') pollStatus();
  } catch (e) {
    toast('ไม่สามารถเลิกทำได้: ' + e.message);
    if (btn) { btn.disabled = false; btn.textContent = '↩️ เลิกทำ (Undo)'; }
  }
}

function handleActionPostResult(r) {
  if (!r) return;
  if (r.undo_available) {
    showUndoBar(r.undo_label || r.message || 'รายการล่าสุด');
  }
  const permErrs = Array.isArray(r.permission_errors) ? r.permission_errors : [];
  const allErrs = Array.isArray(r.errors) ? r.errors : [];
  const skipped = Number(r.skipped_count || 0);
  if (permErrs.length > 0 || allErrs.length > 0 || skipped > 0) {
    const details = (permErrs.length > 0 ? permErrs : allErrs).slice(0, 8).join('\n• ');
    const header = permErrs.length > 0
      ? `⚠️ พบไฟล์ติดสิทธิ์การเข้าถึง (Permission Error) ${permErrs.length} รายการ (ข้ามทั้งหมด ${skipped} ไฟล์):`
      : `⚠️ มีรายการที่ถูกข้าม/ไม่สำเร็จ (${skipped || allErrs.length} รายการ):`;
    alert(`${header}\n\n• ${details}${allErrs.length > 8 ? `\n... และอีก ${allErrs.length - 8} รายการ` : ''}`);
  }
}

function openActionPreviewModal(preview, onConfirmFn) {
  _pendingPreviewConfirmFn = onConfirmFn;
  const act = preview.action || 'trash';
  const titleEl = document.getElementById('apModalTitle');
  const subEl = document.getElementById('apModalSubtitle');
  const badgeEl = document.getElementById('apSafetyBadge');
  const statsEl = document.getElementById('apStatsGrid');
  const warnEl = document.getElementById('apWarnBox');
  const listEl = document.getElementById('apSampleList');
  const confirmBtn = document.getElementById('btnApConfirm');

  if (act === 'delete') {
    titleEl.textContent = '🗑️ ยืนยันลบไฟล์ถาวร (Preview Summary)';
    subEl.textContent = galHasImported
      ? 'ลบไฟล์สำเนาบนเครื่องหลักแบบถาวร (ต้นฉบับ iPhone ยังอยู่)'
      : 'ไฟล์จะถูกลบออกจากดิสก์ทันทีและไม่สามารถกู้คืนได้';
    badgeEl.style.background = 'rgba(239,68,68,0.16)';
    badgeEl.style.border = '1px solid rgba(248,113,113,0.5)';
    badgeEl.style.color = '#fecaca';
    badgeEl.innerHTML = '🔴 <b>ลบถาวร (ไม่สามารถ Undo ได้):</b> กรุณาตรวจสอบรายการด้านล่างให้แน่ใจก่อนยืนยัน';
    confirmBtn.className = 'btn btn-danger';
    confirmBtn.textContent = `🗑️ ยืนยันลบถาวร (${Number(preview.file_count || 0).toLocaleString()} ไฟล์)`;
  } else if (act === 'finalize') {
    titleEl.textContent = '📦 สรุปการเก็บงานคืนโฟลเดอร์ต้นทาง (Preview Summary)';
    subEl.textContent = preview.output_dir || 'เฉพาะโฟลเดอร์ที่ใช้งานอยู่ปัจจุบัน';
    badgeEl.style.background = 'rgba(34,197,94,0.14)';
    badgeEl.style.border = '1px solid rgba(74,222,128,0.45)';
    badgeEl.style.color = '#bbf7d0';
    badgeEl.innerHTML = preview.can_undo
      ? '🟢 <b>ปลอดภัย & รองรับ Undo:</b> คืนไฟล์จากโหมด Move กลับโฟลเดอร์ต้นทาง และลบเฉพาะสำเนาซ้ำซ้อนที่ต้นฉบับยังอยู่ครบ'
      : '🟢 <b>ปลอดภัย:</b> ลบเฉพาะไฟล์สำเนาซ้ำซ้อนในโฟลเดอร์ Output ที่ต้นฉบับยังอยู่ครบในโฟลเดอร์หลัก';
    confirmBtn.className = 'btn btn-primary';
    confirmBtn.textContent = '✓ ยืนยันเก็บงาน';
  } else {
    titleEl.textContent = '♻️ ยืนยันย้ายลงถังขยะ 30 วัน (Preview Summary)';
    subEl.textContent = 'ย้ายเข้า _Trash_30Days สามารถกด Undo หรือกู้คืนได้ภายใน 30 วัน';
    badgeEl.style.background = 'rgba(14,165,233,0.14)';
    badgeEl.style.border = '1px solid rgba(56,189,248,0.45)';
    badgeEl.style.color = '#bae6fd';
    badgeEl.innerHTML = '🟢 <b>ปลอดภัย & รองรับ Undo ทันที:</b> ไฟล์จะถูกย้ายไปเก็บไว้ในถังขยะ 30 วัน ไม่ถูกลบทิ้งทันที';
    confirmBtn.className = 'btn btn-primary';
    confirmBtn.textContent = `♻️ ยืนยันย้ายลงถังขยะ (${Number(preview.file_count || 0).toLocaleString()} ไฟล์)`;
  }

  const statBox = (lbl, val, col) => `<div style="background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.2);border-radius:10px;padding:8px 10px;text-align:center;"><div style="font-size:0.7rem;color:var(--muted);">${lbl}</div><div style="font-size:0.95rem;font-weight:700;color:${col};margin-top:2px;">${val}</div></div>`;
  if (act === 'finalize') {
    statsEl.innerHTML =
      statBox('คืนต้นทาง', `${Number(preview.moved_back_count || 0).toLocaleString()} ไฟล์`, '#38bdf8') +
      statBox('ลบสำเนาซ้ำ', `${Number(preview.redundant_delete_count || 0).toLocaleString()} ไฟล์`, '#4ade80') +
      statBox('พื้นที่ที่ได้คืน', preview.bytes_fmt || '0 B', '#fbbf24');
  } else {
    const warnCnt = (preview.permission_warnings || []).length + Number(preview.skipped_count || 0);
    statsEl.innerHTML =
      statBox('จำนวนไฟล์', `${Number(preview.file_count || 0).toLocaleString()} ไฟล์`, '#f8fafc') +
      statBox('ขนาดรวม', preview.bytes_fmt || '0 B', '#38bdf8') +
      statBox('คำเตือน/ติดสิทธิ์', warnCnt > 0 ? `${warnCnt} รายการ` : '0 (ปกติ)', warnCnt > 0 ? '#fbbf24' : '#4ade80');
  }

  const pWarns = preview.permission_warnings || [];
  if (pWarns.length > 0) {
    warnEl.style.display = 'block';
    warnEl.innerHTML = `<b>⚠️ แจ้งเตือนไฟล์ที่อาจถูกข้ามหรือติดสิทธิ์การเข้าถึง (${pWarns.length} รายการ):</b><br>` +
      pWarns.slice(0, 6).map(w => `• ${String(w).replace(/</g, '&lt;')}`).join('<br>') +
      (pWarns.length > 6 ? `<br>... และอีก ${pWarns.length - 6} รายการ` : '');
  } else {
    warnEl.style.display = 'none';
    warnEl.innerHTML = '';
  }

  const samples = preview.sample_files || [];
  listEl.innerHTML = '';
  if (samples.length === 0) {
    listEl.innerHTML = '<div style="color:var(--muted);padding:6px 0;">ไม่มีไฟล์ในโฟลเดอร์ Output ที่ต้องย้าย/ลบ (จะล้างเฉพาะสถานะหน้าจอให้เป็นปัจจุบัน)</div>';
  } else {
    samples.forEach(s => {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 9px;background:rgba(15,23,42,0.45);border-radius:8px;border:1px solid rgba(148,163,184,0.14);';
      const badge = s.action_type === 'move_back' ? '↩️ คืนต้นทาง' : (s.action_type === 'delete_copy' ? '🧹 ลบสำเนา' : (s.size_fmt || ''));
      const warnTxt = s.warning ? ` <span style="color:#fbbf24;">⚠️</span>` : '';
      row.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${String(s.name || '').replace(/</g, '&lt;')}${warnTxt}</span><span style="color:var(--muted);font-size:0.72rem;white-space:nowrap;">${badge}</span>`;
      listEl.appendChild(row);
    });
    const extra = Number(preview.file_count || 0) - samples.length;
    if (extra > 0) {
      const more = document.createElement('div');
      more.style.cssText = 'text-align:center;font-size:0.74rem;color:var(--muted);padding:4px 0;';
      more.textContent = `... และอีก ${extra.toLocaleString()} ไฟล์`;
      listEl.appendChild(more);
    }
  }

  confirmBtn.disabled = false;
  document.getElementById('actionPreviewModal').classList.add('open');
}

async function confirmPendingPreviewAction() {
  const fn = _pendingPreviewConfirmFn;
  closeActionPreviewModal();
  if (typeof fn === 'function') {
    await fn();
  }
}

async function doGalAction(action) {
  if (bulkOpActive) {
    toast('กำลังลบไฟล์ชุดก่อนหน้าอยู่ กรุณารอสักครู่...');
    return;
  }
  let preview = null;
  try {
    preview = await api('/api/gallery/action-preview', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({category: activeCat, action})
    });
  } catch (e) {
    toast('ไม่สามารถโหลดสรุปรายการก่อนดำเนินการได้: ' + e.message);
    return;
  }
  if (!preview || !preview.ok) {
    toast((preview && preview.message) || 'ยังไม่ได้เลือกรูปภาพ');
    return;
  }
  openActionPreviewModal(preview, async () => {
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
      handleActionPostResult(r);
      if (r && r.ok && !r.async && window.AiSecretary) {
        const cnt = Number(r.succeeded || 0);
        const sz = r.bytes_fmt || '0 B';
        if (action === 'trash') {
          AiSecretary.announceTrashMoved(cnt, sz);
        } else if (action === 'delete') {
          AiSecretary.announceDeletedPerm(cnt, sz);
        }
      }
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
  });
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
  if (!isIOSClient) {
    toast('ปุ่ม "ลบจากไลบรารี (shortcuts://)" ใช้ได้เฉพาะบน iPhone / iPad เท่านั้น');
    return;
  }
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
  if (!isIOSClient) {
    toast('คำสั่งลัด shortcuts://run-shortcut ใช้ได้เฉพาะบน iPhone / iPad เท่านั้น');
    return;
  }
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
      ? `คุณเลือก "ลบทั้ง 2 ฝั่ง" แต่มีหลายชุด (${totalBatches} ชุด) — สำเนาบนเครื่องหลักจะถูกย้ายเข้าถังขยะ 30 วัน (_Trash_30Days) และชุดที่เหลือจะหายจากรายการ\n\nยืนยันย้ายสำเนาเข้าถังขยะ 30 วันพร้อมสั่งลบชุดนี้ใน iPhone หรือไม่?`
      : `ยืนยันซิงก์ลบ 2 ฝั่ง (ย้ายสำเนาบนเครื่องหลักเข้าถังขยะ 30 วัน _Trash_30Days + เปิดคำสั่งลัดลบ ${batch.length} รูปใน iPhone)?`;
    if (!confirm(okMsg)) return;
    const hdrs = {'Content-Type':'application/json'};
    if (savedPin) hdrs['X-App-Pin'] = savedPin;
    if (savedSessionToken) hdrs['X-Session-Token'] = savedSessionToken;
    fetch('/api/gallery/action', {
      method: 'POST', headers: hdrs, keepalive: true,
      body: JSON.stringify({category: activeCat, action: 'trash'})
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
  if (!confirm('ยืนยันย้ายไฟล์สำเนาที่อัปโหลดมาบนเครื่องหลักเข้าถังขยะ 30 วัน (_Trash_30Days) หรือไม่?')) return;
  const r = await api('/api/gallery/action', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({category: activeCat, action: 'trash'})
  });
  toast(r.message || 'ย้ายสำเนาเข้าถังขยะ 30 วันแล้ว');
  if (r && r.ok && window.AiSecretary) {
    AiSecretary.announceTrashMoved(Number(r.succeeded || 0), r.bytes_fmt || '0 B');
  }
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
function closeZoom() {
  document.getElementById('zoomModal').classList.remove('open');
  const zi = document.getElementById('zoomImg');
  if (zi) zi.src = '';
  splitZoomActive = false;
  const sw = document.getElementById('splitZoomWrap');
  const sc = document.getElementById('splitZoomControls');
  if (sw) sw.style.display = 'none';
  if (sc) sc.style.display = 'none';
  if (zi) zi.style.display = '';
}

// --- Phase 3: Synced Split-Zoom ---
let splitZoomActive = false;
let splitIdxA = 0;
let splitIdxB = 1;
let splitScale = 1;
let splitPanX = 0;
let splitPanY = 0;
let _splitDrag = null;

function applySplitTransform() {
  const t = `translate(${splitPanX}px, ${splitPanY}px) scale(${splitScale})`;
  const imgA = document.getElementById('splitImgA');
  const imgB = document.getElementById('splitImgB');
  if (imgA) imgA.style.transform = t;
  if (imgB) imgB.style.transform = t;
  const badge = document.getElementById('splitScaleBadge');
  if (badge) badge.textContent = splitScale.toFixed(1) + 'x';
}

function setSplitZoomScale(s) {
  splitScale = Math.max(1, Math.min(6, Number(s) || 1));
  if (splitScale === 1) { splitPanX = 0; splitPanY = 0; }
  applySplitTransform();
}

function resetSplitZoom() {
  splitScale = 1; splitPanX = 0; splitPanY = 0;
  applySplitTransform();
}

function populateSplitSelectors() {
  const selA = document.getElementById('splitSelA');
  const selB = document.getElementById('splitSelB');
  if (!selA || !selB) return;
  const opts = galItems.map((it, i) => `<option value="${i}">${i + 1}. ${it.filename} (คม ${it.sharpness ?? 0})</option>`).join('');
  selA.innerHTML = opts;
  selB.innerHTML = opts;
  selA.value = String(splitIdxA);
  selB.value = String(splitIdxB);
}

function renderSplitPanes() {
  const a = galItems[splitIdxA];
  const b = galItems[splitIdxB];
  const imgA = document.getElementById('splitImgA');
  const imgB = document.getElementById('splitImgB');
  const lblA = document.getElementById('splitLblA');
  const lblB = document.getElementById('splitLblB');
  if (a && imgA) {
    imgA.src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(a.active_path));
    if (lblA) lblA.textContent = `A: ${a.filename} (คม ${a.sharpness ?? 0})`;
  }
  if (b && imgB) {
    imgB.src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(b.active_path));
    if (lblB) lblB.textContent = `B: ${b.filename} (คม ${b.sharpness ?? 0})`;
  }
  applySplitTransform();
}

function onSplitSelectChange(side, val) {
  const idx = Math.max(0, Math.min(galItems.length - 1, parseInt(val, 10) || 0));
  if (side === 'A') splitIdxA = idx;
  else splitIdxB = idx;
  renderSplitPanes();
}

function toggleSplitZoom() {
  if (galItems.length < 2) {
    toast('ต้องมีอย่างน้อย 2 รูปในหน้านี้เพื่อเทียบคู่ภาพ');
    return;
  }
  splitZoomActive = !splitZoomActive;
  const zi = document.getElementById('zoomImg');
  const sw = document.getElementById('splitZoomWrap');
  const sc = document.getElementById('splitZoomControls');
  const btn = document.getElementById('btnSplitZoomToggle');
  if (splitZoomActive) {
    splitIdxA = zoomIndex;
    splitIdxB = (zoomIndex + 1) % galItems.length;
    resetSplitZoom();
    populateSplitSelectors();
    renderSplitPanes();
    if (zi) zi.style.display = 'none';
    if (sw) sw.style.display = 'grid';
    if (sc) sc.style.display = 'flex';
    if (btn) btn.textContent = '🖼 ดูภาพเดี่ยว';
  } else {
    if (zi) zi.style.display = '';
    if (sw) sw.style.display = 'none';
    if (sc) sc.style.display = 'none';
    if (btn) btn.textContent = '🪟 เทียบคู่ภาพ';
  }
}

(function bindSplitZoomGestures() {
  ['splitPaneA', 'splitPaneB'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('wheel', (ev) => {
      if (!splitZoomActive) return;
      ev.preventDefault();
      const delta = ev.deltaY < 0 ? 0.35 : -0.35;
      setSplitZoomScale(splitScale + delta);
    }, { passive: false });
    el.addEventListener('pointerdown', (ev) => {
      if (!splitZoomActive || ev.target.tagName === 'SELECT') return;
      _splitDrag = { x: ev.clientX, y: ev.clientY, px: splitPanX, py: splitPanY };
      el.setPointerCapture && el.setPointerCapture(ev.pointerId);
    });
    el.addEventListener('pointermove', (ev) => {
      if (!_splitDrag || !splitZoomActive) return;
      splitPanX = _splitDrag.px + (ev.clientX - _splitDrag.x);
      splitPanY = _splitDrag.py + (ev.clientY - _splitDrag.y);
      applySplitTransform();
    });
    const endDrag = () => { _splitDrag = null; };
    el.addEventListener('pointerup', endDrag);
    el.addEventListener('pointercancel', endDrag);
  });
})();

// --- Phase 3: Swipe Culling Mode ---
let swipeIndex = 0;
let _swipeDrag = null;

function openSwipeMode() {
  if (!galItems.length) {
    toast(tr('swipe_empty_toast'));
    return;
  }
  swipeIndex = 0;
  renderSwipeCard();
  document.getElementById('swipeCullModal').classList.add('open');
}

function closeSwipeMode() {
  document.getElementById('swipeCullModal').classList.remove('open');
  const si = document.getElementById('swipeImg');
  if (si) si.src = '';
}

function renderSwipeCard() {
  const card = document.getElementById('swipeCard');
  const keepStamp = document.getElementById('swipeStampKeep');
  const trashStamp = document.getElementById('swipeStampTrash');
  if (card) { card.style.transform = 'translateX(0px) rotate(0deg)'; card.style.opacity = '1'; }
  if (keepStamp) keepStamp.style.opacity = '0';
  if (trashStamp) trashStamp.style.opacity = '0';
  if (!galItems.length) {
    closeSwipeMode();
    toast(tr('swipe_done_toast'));
    return;
  }
  swipeIndex = Math.max(0, Math.min(swipeIndex, galItems.length - 1));
  const it = galItems[swipeIndex];
  document.getElementById('swipeTitle').textContent = `👆 ${swipeIndex + 1} / ${galItems.length} • ${it.filename}`;
  document.getElementById('swipeSub').textContent = tr('swipe_sub_tpl').replace('{s}', it.sharpness ?? 0).replace('{lbl}', it.blur_type_label || it.blur_type || 'sharp');
  document.getElementById('swipeImg').src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(it.active_path));
}

async function swipeAction(action) {
  if (!galItems.length) return;
  const it = galItems[swipeIndex];
  if (!it) return;
  if (action === 'trash') {
    const r = await api('/api/gallery/speed-review', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'trash_one', category: activeCat, key: it.key })
    });
    if (r && r.ok) {
      toast(tr('swipe_trashed_toast').replace('{sz}', r.bytes_fmt || ''));
      await loadGallery();
      renderSwipeCard();
      pollStatus();
    }
  } else {
    toast(tr('swipe_kept_toast'));
    if (swipeIndex + 1 < galItems.length) {
      swipeIndex += 1;
      renderSwipeCard();
    } else {
      closeSwipeMode();
      toast(tr('swipe_done_toast'));
    }
  }
}

async function swipeUndo() {
  await speedReviewUndo();
  if (swipeIndex > 0) swipeIndex -= 1;
  renderSwipeCard();
}

(function bindSwipeGestures() {
  const card = document.getElementById('swipeCard');
  const keepStamp = document.getElementById('swipeStampKeep');
  const trashStamp = document.getElementById('swipeStampTrash');
  if (card) {
    card.addEventListener('pointerdown', (ev) => {
      _swipeDrag = { x: ev.clientX, dx: 0 };
      card.style.transition = 'none';
      card.setPointerCapture && card.setPointerCapture(ev.pointerId);
    });
    card.addEventListener('pointermove', (ev) => {
      if (!_swipeDrag) return;
      const dx = ev.clientX - _swipeDrag.x;
      _swipeDrag.dx = dx;
      card.style.transform = `translateX(${dx}px) rotate(${(dx * 0.04).toFixed(2)}deg)`;
      const ratio = Math.min(1, Math.abs(dx) / 90);
      if (keepStamp) keepStamp.style.opacity = dx > 10 ? String(ratio) : '0';
      if (trashStamp) trashStamp.style.opacity = dx < -10 ? String(ratio) : '0';
    });
    const finishSwipe = () => {
      if (!_swipeDrag) return;
      const dx = _swipeDrag.dx;
      _swipeDrag = null;
      card.style.transition = 'transform 0.16s ease, opacity 0.16s ease';
      if (dx >= 90) swipeAction('keep');
      else if (dx <= -90) swipeAction('trash');
      else {
        card.style.transform = 'translateX(0px) rotate(0deg)';
        if (keepStamp) keepStamp.style.opacity = '0';
        if (trashStamp) trashStamp.style.opacity = '0';
      }
    };
    card.addEventListener('pointerup', finishSwipe);
    card.addEventListener('pointercancel', finishSwipe);
  }
  document.addEventListener('keydown', (ev) => {
    const m = document.getElementById('swipeCullModal');
    if (!m || !m.classList.contains('open')) return;
    if (ev.key === 'ArrowRight') { ev.preventDefault(); swipeAction('keep'); }
    else if (ev.key === 'ArrowLeft') { ev.preventDefault(); swipeAction('trash'); }
    else if (ev.key === 'z' || ev.key === 'Z') { ev.preventDefault(); swipeUndo(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); closeSwipeMode(); }
  });
})();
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
    parts.push(`center_lap ${it.center_sharpness} / border_lap ${it.border_sharpness}`);
  }
  if (it.max_patch_lap > 0) parts.push(`max_patch ${it.max_patch_lap}`);
  if (it.motion_ratio != null) parts.push(`motion ${it.motion_ratio}`);
  if (it.edge_sharpness > 0) parts.push(`edge ${it.edge_sharpness}`);
  if (it.blur_type_label) parts.push(`${it.blur_type_label} [${it.blur_type || 'sharp'}]`);
  if (it.recommend_note) parts.push(it.recommend_note);
  else if (it.reject_reason) parts.push(it.reject_reason);
  parts.push(`${it.width}×${it.height} • ${it.file_size_fmt}`);
  const zSub = document.getElementById('zoomSub');
  zSub.textContent = parts.join(' • ');
  zSub.title = it.blur_metrics_tooltip || parts.join(' • ');
  const bdEl = document.getElementById('zoomScoreBreakdown');
  if (bdEl) {
    const bd = it.score_breakdown || {};
    const pill = (txt, bg, fg, bdr) => `<span style="padding:2px 8px;border-radius:999px;background:${bg};color:${fg};border:1px solid ${bdr};font-weight:600;">${txt}</span>`;
    const pills = [];
    pills.push(pill(`🔍 ${tr('score_sharpness')}: ${it.sharpness ?? 0} (C:${it.center_sharpness ?? 0}/B:${it.border_sharpness ?? 0})`, 'rgba(56,189,248,0.14)', '#7dd3fc', 'rgba(56,189,248,0.35)'));
    if (bd.eye_status && bd.eye_status !== 'no_face') {
      if (bd.eye_status === 'smiling_squint') {
        const smTxt = bd.smile_pct != null ? ` (${bd.smile_pct}%)` : '';
        pills.push(pill(`😊 ${tr('score_eyes')}: ${tr('score_squint_smile')}${smTxt}`, 'rgba(16,185,129,0.16)', '#6ee7b7', 'rgba(52,211,153,0.4)'));
      } else if (bd.eye_status === 'closed') {
        pills.push(pill(`😑 ${tr('score_eyes')}: ${tr('score_eye_closed')}`, 'rgba(239,68,68,0.16)', '#fca5a5', 'rgba(239,68,68,0.4)'));
      } else {
        const openTxt = bd.eye_open_pct != null ? ` ${bd.eye_open_pct}%` : '';
        pills.push(pill(`👁️ ${tr('score_eyes')}: ${tr('score_eye_open')}${openTxt}`, 'rgba(16,185,129,0.14)', '#86efac', 'rgba(52,211,153,0.35)'));
      }
    }
    if (bd.exposure_pct != null && bd.exposure_pct > 0) {
      pills.push(pill(`☀️ ${tr('score_exposure')}: ${bd.exposure_pct}%`, 'rgba(245,158,11,0.14)', '#fde68a', 'rgba(251,191,36,0.35)'));
    }
    if (it.quality_score > 0) {
      pills.push(pill(`⭐ ${tr('score_quality')}: ${Number(it.quality_score).toFixed(1)}`, 'rgba(168,85,247,0.15)', '#d8b4fe', 'rgba(168,85,247,0.38)'));
    }
    if (bd.decision_reason) {
      pills.push(pill(`📌 ${tr('score_decision')}: ${bd.decision_reason}`, 'rgba(148,163,184,0.14)', '#cbd5e1', 'rgba(148,163,184,0.35)'));
    }
    bdEl.innerHTML = pills.join('');
  }
  document.getElementById('zoomImg').src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(it.active_path));
  const btn = document.getElementById('zoomToggleBtn');
  btn.textContent = it.checked ? tr('zoom_selected_btn') : tr('zoom_select_btn');
  btn.className = 'btn ' + (it.checked ? 'btn-danger' : 'btn-amber');
}
async function toggleZoomCheck() {
  const it = galItems[zoomIndex];
  await toggleItemCheck(it.key, !it.checked);
  if (galItems[zoomIndex]) renderZoom();
}

let _trashConfirmResolve = null;
function _resolveTrashConfirm(ok) {
  const m = document.getElementById('trashConfirmModal');
  if (m) m.classList.remove('open');
  if (typeof _trashConfirmResolve === 'function') {
    const fn = _trashConfirmResolve;
    _trashConfirmResolve = null;
    fn(!!ok);
  }
}
function showTrashConfirmModal() {
  return new Promise((resolve) => {
    const m = document.getElementById('trashConfirmModal');
    if (!m) { resolve(confirm(tr('trash_empty_confirm_msg'))); return; }
    _trashConfirmResolve = resolve;
    m.classList.add('open');
  });
}

async function loadTrash(resetLimit = false) {
  if (resetLimit) trashVisibleLimit = 60;
  const data = await api('/api/trash');
  const s = data.summary;
  const summaryTxt = s.item_count
    ? tr('trash_summary_fmt')
        .replace('{n}', s.item_count)
        .replace('{size}', s.total_bytes_fmt)
        .replace('{d}', s.min_days_remaining)
    : tr('trash_empty_state');
  document.getElementById('trashSummaryTxt').textContent = summaryTxt;
  document.getElementById('btnEmptyTrash').disabled = !s.item_count;
  trashAllItems = data.items || [];
  renderTrashList();
}

function renderTrashList() {
  const wrap = document.getElementById('trashList');
  if (!trashAllItems.length) {
    wrap.innerHTML = `<div class="empty">${tr('trash_empty_list')}</div>`;
    return;
  }
  wrap.innerHTML = '';
  const visible = trashAllItems.slice(0, trashVisibleLimit);
  const restoreLbl = tr('trash_restore_btn');
  visible.forEach(it => {
    const row = document.createElement('div');
    row.className = 'list-row';
    const daysTxt = tr('trash_days_left').replace('{d}', it.days_remaining);
    row.innerHTML = `
      <img class="list-thumb" loading="lazy" decoding="async" src="${withPin('/api/thumb?size=160&path=' + encodeURIComponent(it.trash_path))}" alt="">
      <div class="list-body">
        <div class="list-title">${it.filename}</div>
        <div class="list-sub">${it.file_size_fmt} • ${daysTxt}</div>
        <div class="list-sub">${it.original_path}</div>
      </div>
      <button class="btn btn-green" style="padding:8px 11px;font-size:0.76rem;" onclick="restoreTrash(${it.trash_id})">${restoreLbl}</button>
    `;
    wrap.appendChild(row);
  });
  if (trashAllItems.length > visible.length) {
    const moreBtn = document.createElement('button');
    moreBtn.className = 'btn btn-soft';
    moreBtn.style.cssText = 'width:100%;margin-top:8px;padding:10px;';
    moreBtn.textContent = tr('trash_load_more')
      .replace('{v}', visible.length)
      .replace('{t}', trashAllItems.length);
    moreBtn.onclick = () => { trashVisibleLimit += 60; renderTrashList(); };
    wrap.appendChild(moreBtn);
  }
}

async function restoreTrash(id) {
  const r = await api('/api/trash/restore', {
    method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({trash_ids:[id]})
  });
  toast((r && r.message) || tr('trash_restored_toast'));
  if (r && r.ok && window.AiSecretary) {
    AiSecretary.announceRestored(Number(r.succeeded || 1));
  }
  loadTrash();
  pollStatus();
}

async function emptyTrash() {
  const confirmed = await showTrashConfirmModal();
  if (!confirmed) return;
  const btn = document.getElementById('btnEmptyTrash');
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/trash/empty', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:'{}'
    });
    toast((r && r.message) || tr('trash_emptied_toast'));
    if (r && r.trash_summary) {
      const tc = Number(r.trash_summary.item_count || 0);
      const badge = document.getElementById('trashNavBadge');
      if (badge) { badge.textContent = tc; badge.classList.toggle('show', tc > 0); }
      const qbadge = document.getElementById('qnavTrashBadge');
      if (qbadge) { qbadge.textContent = tc; qbadge.classList.toggle('show', tc > 0); }
    }
    if (r && r.ok && window.AiSecretary) {
      AiSecretary.announceTrashEmptied(Number(r.succeeded || 0), r.bytes_fmt || '');
    }
    await loadTrash();
    await pollStatus();
  } catch (e) {
    toast((e && e.message) ? e.message : String(e));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadHistory() {
  const q = document.getElementById('histSearch').value.trim();
  const data = await api('/api/history?q=' + encodeURIComponent(q));
  const wrap = document.getElementById('historyList');
  if (!data.sessions.length) {
    wrap.innerHTML = `<div class="empty">${tr('hist_empty_list')}</div>`;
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

function formatCountLabel(count, isApprox) {
  const n = Math.max(0, Number(count || 0));
  return isApprox ? `~${n.toLocaleString()}+ รูป` : `${n.toLocaleString()} รูป`;
}

async function runFullFolderCount(targetPath, rowSubEl, rowBtnEl) {
  const pathToCount = targetPath || browserCurPath;
  if (!pathToCount || pathToCount === '__ROOT__' || pathToCount === '__ALBUMS__') return;
  const barBtn = !targetPath ? document.getElementById('btnBrowserFullCount') : null;
  const activeBtn = rowBtnEl || barBtn;
  const origLabel = activeBtn ? activeBtn.textContent : '';
  if (activeBtn) {
    activeBtn.disabled = true;
    activeBtn.textContent = '⏳ กำลังนับ...';
  }
  try {
    const res = await api('/api/folder/full-count?path=' + encodeURIComponent(pathToCount));
    if (!res || !res.ok) {
      toast((res && res.error) || 'ไม่สามารถนับจำนวนรูปได้');
      return;
    }
    const directCnt = Number(res.photo_count || 0);
    const exactRec = Math.max(directCnt, Number(res.recursive_photo_count || 0));
    const ms = Number(res.elapsed_ms || 0);
    if (rowSubEl) {
      rowSubEl.textContent = `${exactRec.toLocaleString()} รูป (นับจริงครบแล้ว • ${ms} ms)`;
      if (rowBtnEl) rowBtnEl.remove();
      toast(`นับจริงครบแล้ว: ${exactRec.toLocaleString()} รูป`);
      return;
    }
    // Update current open folder header, banner, and OK button
    const pathEl = document.getElementById('browserPath');
    if (pathEl) {
      pathEl.textContent = pathToCount + (exactRec > directCnt
        ? ` (พบ ${directCnt.toLocaleString()} รูปในชั้นนี้ • รวมโฟลเดอร์ย่อยทั้งหมด ${exactRec.toLocaleString()} รูป ✓ นับจริงครบแล้ว)`
        : ` (พบ ${directCnt.toLocaleString()} รูปในโฟลเดอร์นี้ ✓ นับจริงครบแล้ว)`);
    }
    const okBtn = document.getElementById('btnPickBrowserOk');
    if (okBtn) {
      okBtn.textContent = exactRec > 0 ? `✓ ใช้โฟลเดอร์นี้ (${exactRec.toLocaleString()} รูป)` : '✓ ใช้โฟลเดอร์นี้';
    }
    const bannerEl = document.getElementById('browserCountBanner');
    if (bannerEl) {
      const subNote = exactRec > directCnt ? ` (รวมโฟลเดอร์ย่อยทุกชั้นทั้งหมด ${exactRec.toLocaleString()} รูป)` : '';
      bannerEl.innerHTML = `<span>✅ นับจำนวนจริงครบแล้ว: <b>${exactRec.toLocaleString()} รูป</b>${subNote} (${ms} ms) — กด "✓ ใช้โฟลเดอร์นี้" เพื่อเริ่มสแกนได้ทันที</span>`;
    }
    if (barBtn) {
      barBtn.textContent = `✓ นับจริงครบแล้ว (${exactRec.toLocaleString()} รูป)`;
      barBtn.disabled = false;
    }
    toast(`นับจริงครบแล้ว: ${exactRec.toLocaleString()} รูป (${ms} ms)`);
  } catch (e) {
    toast('เกิดข้อผิดพลาดขณะนับจำนวนรูป: ' + e.message);
    if (activeBtn) {
      activeBtn.disabled = false;
      activeBtn.textContent = origLabel || '🔢 นับจำนวนจริงทั้งหมด (Full Count)';
    }
  }
}

async function openBrowser(path, targetField) {
  if (targetField) browserTargetField = targetField;
  const start = (path !== undefined && path !== null && path !== '')
    ? path
    : (document.getElementById(browserTargetField || 'inputDir').value.trim() || '__ROOT__');
  const data = await api('/api/browse?path=' + encodeURIComponent(start));
  browserCurPath = data.path;
  const isRoot = data.path === '__ROOT__' || data.path === '__ALBUMS__';
  const isDesk = (typeof data.is_desktop === 'boolean') ? data.is_desktop : isDesktopHost;
  const photoCnt = Number(data.photo_count || 0);
  const recPhotoCnt = Math.max(photoCnt, Number(data.recursive_photo_count || 0));
  const recApprox = Boolean(data.recursive_count_approx);
  const recLabel = formatCountLabel(recPhotoCnt, recApprox);
  const otherCnt = Number(data.other_files_count || 0);
  const samplePhotos = data.sample_photos || [];

  const rootBtn = document.getElementById('btnBrowserRoot');
  if (rootBtn) {
    rootBtn.textContent = isDesk
      ? (currentLang === 'th' ? '💻 This PC (ทุกไดรฟ์)' : '💻 This PC (All Drives)')
      : (currentLang === 'th' ? '📱 อัลบั้มทั้งหมดในเครื่อง (All Device Albums)' : '📱 All Device Albums');
  }
  const fullCntBtn = document.getElementById('btnBrowserFullCount');
  if (fullCntBtn) {
    fullCntBtn.style.display = isRoot ? 'none' : 'inline-flex';
    fullCntBtn.disabled = false;
    fullCntBtn.textContent = recApprox
      ? '🔢 นับจำนวนจริงทั้งหมด (Full Count)'
      : '🔢 นับจำนวนจริงอีกครั้ง (Full Count)';
  }

  document.getElementById('browserPath').textContent = isRoot
    ? (isDesk
        ? 'This PC — เลือกไดรฟ์หรือโฟลเดอร์ที่เก็บรูปภาพ (C:, D:, E:, USB, Pictures, OneDrive, iCloud)'
        : '📱 อัลบั้มทั้งหมดในเครื่อง (All Device Albums) — เลือกอัลบั้มหรือโฟลเดอร์รูปภาพ')
    : (data.path + (recPhotoCnt > photoCnt || recApprox
        ? ` (พบ ${photoCnt.toLocaleString()} รูปในชั้นนี้ • รวมโฟลเดอร์ย่อย ${recLabel}${recApprox ? ' — ประมาณการ' : ''})`
        : ` (พบ ${photoCnt.toLocaleString()} รูปในโฟลเดอร์นี้)`));

  const okBtn = document.getElementById('btnPickBrowserOk');
  if (okBtn) {
    okBtn.disabled = isRoot;
    okBtn.textContent = isRoot
      ? '✓ กรุณาเข้าโฟลเดอร์ก่อน'
      : (recPhotoCnt > 0 ? `✓ ใช้โฟลเดอร์นี้ (${recLabel})` : '✓ ใช้โฟลเดอร์นี้');
  }
  const winBtn = document.getElementById('btnNativeWinPick');
  if (winBtn) {
    const isLocal = ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname);
    winBtn.style.display = (isLocal && isDesk) ? 'inline-flex' : 'none';
  }

  const list = document.getElementById('browserList');
  list.innerHTML = '';

  if (!isRoot && (recPhotoCnt > 0 || recApprox)) {
    const banner = document.createElement('div');
    banner.id = 'browserCountBanner';
    banner.className = 'browser-banner';
    if (recApprox) {
      banner.style.display = 'flex';
      banner.style.alignItems = 'center';
      banner.style.justifyContent = 'space-between';
      banner.style.gap = '10px';
      banner.style.flexWrap = 'wrap';
      banner.innerHTML = `<span>⚡ พบโดยประมาณ <b>${recLabel}</b> (หยุดนับตาม time budget เพื่อไม่ให้แอปค้าง)</span><button class="btn btn-soft" style="padding:5px 10px;font-size:0.74rem;" onclick="runFullFolderCount()">🔢 นับจำนวนจริงทั้งหมด (Full Count)</button>`;
    } else {
      const subNote = recPhotoCnt > photoCnt ? ` (รวมโฟลเดอร์ย่อยทุกชั้นทั้งหมด ${recPhotoCnt.toLocaleString()} รูป)` : '';
      banner.innerHTML = `<span>✅ พบ ${recPhotoCnt.toLocaleString()} รูปภาพ${subNote} — กดปุ่ม "✓ ใช้โฟลเดอร์นี้" เพื่อเริ่มสแกนได้ทันที</span>`;
    }
    list.appendChild(banner);
  }

  // Section 1: Drives / Albums / Subfolders
  if (data.subdirs && data.subdirs.length) {
    const sec1 = document.createElement('div');
    sec1.className = 'browser-sec-title';
    sec1.textContent = isRoot
      ? (isDesk
          ? `💾 ไดรฟ์และโฟลเดอร์ด่วน (${data.subdirs.length})`
          : `📱 อัลบั้มทั้งหมดในเครื่อง (${data.subdirs.length} อัลบั้ม)`)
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
      const approxBtnHtml = d.photo_count_approx
        ? `<button type="button" class="btn btn-soft row-fullcount-btn" style="padding:4px 8px;font-size:0.7rem;white-space:nowrap;" title="นับจำนวนรูปจริงทั้งหมดในโฟลเดอร์นี้">🔢 นับจริง</button>`
        : '';
      row.innerHTML = `<span style="font-size:1.35rem;">${ico}</span><div class="list-body"><div class="list-title"></div>${subTxt}</div>${approxBtnHtml}<span style="color:var(--muted);font-weight:700;">›</span>`;
      row.querySelector('.list-title').textContent = d.name;
      const subEl = row.querySelector('.list-sub');
      if (d.sub && subEl) subEl.textContent = d.sub;
      const fcBtn = row.querySelector('.row-fullcount-btn');
      if (fcBtn) {
        fcBtn.onclick = (ev) => {
          ev.stopPropagation();
          runFullFolderCount(d.path, subEl, fcBtn);
        };
      }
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
  } else if (fieldId === 'googleTakeoutDirInput') {
    inspectGoogleTakeoutFolder(browserCurPath);
  }
  toast('เลือกโฟลเดอร์แล้ว');
}

document.addEventListener('keydown', (ev) => {
  const tag = (document.activeElement && document.activeElement.tagName || '').toUpperCase();
  const isTypingField = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  const zoomOpen = document.getElementById('zoomModal').classList.contains('open');
  if (zoomOpen) {
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); stepZoom(-1); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); stepZoom(1); }
    else if (ev.key === ' ' && tag !== 'BUTTON') { ev.preventDefault(); speedReviewToggleBest(zoomIndex); }
    else if (ev.key === 'Delete') { ev.preventDefault(); speedReviewTrash(zoomIndex, true); }
    else if ((ev.key === 'z' || ev.key === 'Z') && !isTypingField) { ev.preventDefault(); speedReviewUndo(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); closeZoom(); }
    return;
  }
  if (currentView === 'gallery' && !isTypingField && !document.querySelector('.modal.open')) {
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); moveGalFocus(-1); return; }
    if (ev.key === 'ArrowRight') { ev.preventDefault(); moveGalFocus(1); return; }
    if (ev.key === ' ' && tag !== 'BUTTON') { ev.preventDefault(); speedReviewToggleBest(galFocusIdx); return; }
    if (ev.key === 'Delete') { ev.preventDefault(); speedReviewTrash(galFocusIdx, false); return; }
    if ((ev.key === 'z' || ev.key === 'Z')) { ev.preventDefault(); speedReviewUndo(); return; }
  }
  if (ev.key === 'Escape') {
    const floatPanel = document.getElementById('floatingGuideSearch');
    if (floatPanel && floatPanel.classList.contains('open')) {
      collapseFloatingGuideSearch();
      return;
    }
    ['browserModal', 'installModal', 'iosDeleteModal', 'updateAlertModal', 'guideModal'].forEach(id => {
      const m = document.getElementById(id);
      if (m) m.classList.remove('open');
    });
  }
});

// ------------------------------------------------------------------
// Interactive Multilingual Visual User Guide, PDF Export & AI Search
// ------------------------------------------------------------------
const GUIDE_TOPBAR_LABELS = __GUIDE_TOPBAR_LABELS_JSON__;
const GUIDE_SYNONYMS = __GUIDE_SYNONYMS_JSON__;
const GUIDE_AUTOCOLLAPSE_DISABLED = true;
const GUIDE_AUTOCOLLAPSE_MS = 0;
const _guideCache = {};
let _guideActiveData = null;
let _guideDebounceTimer = null;
let _guideAutoCollapseTimer = null;
let _guideIsComposing = false;
let _guideLastKeystrokeAt = 0;
let _guideIgnoreScrollUntil = 0;
let _guideLastBodyScrollTop = 0;
let _guideFloatingEventsBound = false;

async function fetchGuideData(lang) {
  const code = (lang || currentLang || 'th').toLowerCase();
  if (_guideCache[code]) return _guideCache[code];
  const data = await api('/api/guide/content?lang=' + encodeURIComponent(code));
  if (data && data.ok) _guideCache[code] = data;
  return data;
}

function isFloatingGuideSearchOpen() {
  const panel = document.getElementById('floatingGuideSearch');
  return !!(panel && panel.classList.contains('open'));
}

function clearGuideAutoCollapseTimer() {
  if (_guideAutoCollapseTimer) {
    clearTimeout(_guideAutoCollapseTimer);
    _guideAutoCollapseTimer = null;
  }
}

function scheduleGuideAutoCollapse() {
  // Auto-hide is intentionally disabled while Guide AI Search is open:
  // panel stays open until the user explicitly clicks the Close (X) button.
  clearGuideAutoCollapseTimer();
}

function noteGuideSearchInteraction(isTyping) {
  if (isTyping) _guideLastKeystrokeAt = Date.now();
  clearGuideAutoCollapseTimer();
}

function openFloatingGuideSearch(opts) {
  if (typeof closeUserGuide === 'function') closeUserGuide();
  const si = document.getElementById('topSearchInput');
  if (si) {
    try { si.focus(); si.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) {}
  }
}

function collapseFloatingGuideSearch() {
  clearGuideAutoCollapseTimer();
  const panel = document.getElementById('floatingGuideSearch');
  const fab = document.getElementById('btnFloatingGuideSearch');
  if (panel) {
    panel.classList.remove('open');
    panel.setAttribute('aria-hidden', 'true');
  }
  if (fab) {
    fab.classList.remove('hidden');
    fab.setAttribute('aria-expanded', 'false');
  }
  const inp = document.getElementById('guideSearchInput');
  if (inp && document.activeElement === inp) {
    try { inp.blur(); } catch (e) {}
  }
}

function bindGuideFloatingEvents() {
  if (_guideFloatingEventsBound) return;
  _guideFloatingEventsBound = true;
  const body = document.getElementById('guideBody');
  const panel = document.getElementById('floatingGuideSearch');
  const inp = document.getElementById('guideSearchInput');

  if (body) {
    body.addEventListener('scroll', () => {
      _guideLastBodyScrollTop = body.scrollTop;
    }, { passive: true });
  }

  if (panel) {
    ['pointerdown', 'touchstart', 'click', 'scroll'].forEach(evtName => {
      panel.addEventListener(evtName, () => noteGuideSearchInteraction(false), { passive: true });
    });
  }

  if (inp) {
    inp.addEventListener('compositionstart', () => {
      _guideIsComposing = true;
      clearGuideAutoCollapseTimer();
    });
    inp.addEventListener('compositionend', () => {
      _guideIsComposing = false;
      noteGuideSearchInteraction(true);
    });
  }
}

function selectGuideSearchResult(secId) {
  collapseFloatingGuideSearch();
  if (!secId) return;
  _guideIgnoreScrollUntil = Date.now() + 900;
  const el = document.getElementById('guide-sec-' + secId);
  if (el) {
    el.scrollIntoView({behavior: 'smooth', block: 'start'});
    el.classList.remove('guide-highlight-pulse');
    void el.offsetWidth;
    el.classList.add('guide-highlight-pulse');
    el.classList.add('matched');
  }
}

function renderGuideSections(sections, ui, matchedIds) {
  const wrap = document.getElementById('guideSectionsWrap');
  const toc = document.getElementById('guideTocBar');
  if (!wrap) return;
  const matchedSet = new Set(matchedIds || []);
  const tipLbl = (ui && ui.tip_label) || '💡 Tip';

  if (toc) {
    toc.innerHTML = '';
    const lbl = document.createElement('span');
    lbl.style.cssText = 'font-size:0.74rem;font-weight:700;color:var(--muted);margin-right:2px;';
    lbl.textContent = ((ui && ui.toc_title) || 'Contents') + ':';
    toc.appendChild(lbl);
    (sections || []).forEach(sec => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'guide-toc-btn';
      b.textContent = `${sec.icon || '📘'} ${sec.badge || ''}`;
      b.onclick = () => selectGuideSearchResult(sec.id);
      toc.appendChild(b);
    });
  }

  wrap.innerHTML = '';
  (sections || []).forEach(sec => {
    const card = document.createElement('article');
    card.className = 'guide-section' + (matchedSet.has(sec.id) ? ' matched' : '');
    card.id = 'guide-sec-' + sec.id;

    const head = document.createElement('div');
    head.className = 'guide-sec-head guide-card-head';
    const left = document.createElement('div');
    left.className = 'guide-card-head-text';
    left.innerHTML = `<span class="guide-sec-badge">${_escHtml(sec.icon || '')} ${_escHtml(sec.badge || '')}</span>`
      + `<div class="guide-sec-title">${_escHtml(sec.title || '')}</div>`
      + `<div class="guide-sec-summary">${_escHtml(sec.summary || '')}</div>`;
    head.appendChild(left);

    const actions = document.createElement('div');
    actions.className = 'guide-card-actions';
    if (sec.target_view) {
      const jbtn = document.createElement('button');
      jbtn.type = 'button';
      jbtn.className = 'btn btn-primary guide-jump-btn';
      jbtn.style.cssText = 'width:auto;padding:7px 11px;font-size:0.74rem;white-space:nowrap;';
      jbtn.textContent = '➜ ' + (sec.jump_label || sec.target_view);
      jbtn.onclick = () => jumpToGuideTarget(sec.target_view, sec.target_element || '');
      actions.appendChild(jbtn);
    }
    if (sec.secondary_view && sec.secondary_jump_label) {
      const sbtn = document.createElement('button');
      sbtn.type = 'button';
      sbtn.className = 'btn btn-soft guide-jump-btn';
      sbtn.style.cssText = 'width:auto;padding:7px 11px;font-size:0.74rem;white-space:nowrap;';
      sbtn.textContent = '➜ ' + sec.secondary_jump_label;
      sbtn.onclick = () => jumpToGuideTarget(sec.secondary_view, sec.secondary_element || '');
      actions.appendChild(sbtn);
    }
    head.appendChild(actions);
    card.appendChild(head);

    if (sec.diagram_svg) {
      const diag = document.createElement('div');
      diag.className = 'guide-diagram';
      diag.innerHTML = sec.diagram_svg;
      card.appendChild(diag);
    }

    const stepsGrid = document.createElement('div');
    stepsGrid.className = 'guide-steps';
    (sec.steps || []).forEach(st => {
      const sc = document.createElement('div');
      sc.className = 'guide-step-card';
      sc.innerHTML = `<div class="guide-step-top"><span class="guide-step-num">${_escHtml(st.num || '')}</span>`
        + `<div class="guide-step-title">${_escHtml(st.title || '')}</div></div>`
        + `<div class="guide-step-desc">${_escHtml(st.desc || '')}</div>`;
      stepsGrid.appendChild(sc);
    });
    card.appendChild(stepsGrid);

    if (sec.tip) {
      const tip = document.createElement('div');
      tip.className = 'guide-tip';
      tip.innerHTML = `<strong>${_escHtml(tipLbl)}:</strong> ${_escHtml(sec.tip)}`;
      card.appendChild(tip);
    }
    wrap.appendChild(card);
  });
}

function renderFloatingSearchResults(matchedSections, ui, hasQuery) {
  const listEl = document.getElementById('guideFloatingResults');
  const badgeEl = document.getElementById('guideSearchCountBadge');
  const count = (matchedSections || []).length;

  if (badgeEl) {
    if (!hasQuery) {
      badgeEl.style.display = 'none';
      badgeEl.textContent = '';
    } else {
      const tpl = (ui && ui.matches_count_tpl) || '{n} matches';
      badgeEl.textContent = tpl.replace('{n}', String(count));
      badgeEl.className = 'guide-count-badge' + (count === 0 ? ' empty' : '');
      badgeEl.style.display = 'inline-flex';
    }
  }

  if (!listEl) return;
  listEl.innerHTML = '';
  if (!hasQuery || count === 0) {
    listEl.classList.remove('show');
    return;
  }

  (matchedSections || []).forEach(sec => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'guide-float-result-item';
    item.setAttribute('data-guide-sec-id', sec.id || '');
    item.innerHTML = `<div style="min-width:0;flex:1;">`
      + `<div class="guide-float-res-title">${_escHtml(sec.icon || '📘')} ${_escHtml(sec.badge ? sec.badge + ' • ' : '')}${_escHtml(sec.title || '')}</div>`
      + `<div class="guide-float-res-sub">${_escHtml(sec.summary || '')}</div>`
      + `</div><span style="font-size:0.78rem;color:#60a5fa;font-weight:800;flex:0 0 auto;">↳</span>`;
    item.onclick = () => selectGuideSearchResult(sec.id);
    listEl.appendChild(item);
  });
  listEl.classList.add('show');
}

function applyGuideUiStrings(data) {
  if (!data || !data.ui) return;
  const ui = data.ui;
  const setTxt = (id, val) => { const el = document.getElementById(id); if (el && val) el.textContent = val; };
  setTxt('guideModalTitle', ui.title);
  setTxt('guideModalSub', ui.subtitle);
  setTxt('btnGuideExportPdf', ui.pdf_btn);
  setTxt('btnGuideSearch', ui.search_btn);
  setTxt('btnGuideSearchClear', ui.search_clear);
  setTxt('guideAiAnswerTitle', ui.ai_answer_title);
  setTxt('guidePrintFooter', ui.print_footer);
  setTxt('btnFloatingGuideSearch', ui.floating_search_btn || '🔍 ค้นหา AI');
  setTxt('guideFloatTitle', ui.floating_search_title || ui.search_btn);
  const collapseBtn = document.getElementById('btnGuideFloatCollapse');
  if (collapseBtn && ui.collapse_btn) collapseBtn.title = ui.collapse_btn;
  const inp = document.getElementById('guideSearchInput');
  if (inp && ui.search_placeholder) inp.placeholder = ui.search_placeholder;
  const sel = document.getElementById('guideLangSelect');
  if (sel) sel.value = data.lang || currentLang;

  const chips = document.getElementById('guideSuggestChips');
  if (chips) {
    chips.innerHTML = '';
    (ui.suggested_queries || []).forEach(q => {
      const c = document.createElement('button');
      c.type = 'button';
      c.className = 'guide-suggest-chip';
      c.textContent = '🔍 ' + q;
      c.onclick = () => {
        if (inp) inp.value = q;
        noteGuideSearchInteraction(true);
        runGuideAiSearch();
      };
      chips.appendChild(c);
    });
  }
}

async function openUserGuide(opts) {
  closeQuickNavMenu();
  const modal = document.getElementById('guideModal');
  if (!modal) return;
  bindGuideFloatingEvents();
  collapseFloatingGuideSearch();
  modal.classList.add('open');
  modal.setAttribute('aria-hidden', 'false');
  syncQuickNavActive();
  try {
    const data = await fetchGuideData(currentLang);
    _guideActiveData = data;
    applyGuideUiStrings(data);
    const curQ = (document.getElementById('guideSearchInput') ? document.getElementById('guideSearchInput').value.trim() : '');
    if (curQ) {
      renderGuideSections(data.sections || [], data.ui || {}, []);
      await runGuideAiSearch();
    } else {
      const aiBox = document.getElementById('guideAiAnswerBox');
      if (aiBox) aiBox.classList.remove('show');
      renderFloatingSearchResults([], data.ui || {}, false);
      renderGuideSections(data.sections || [], data.ui || {}, []);
    }
  } catch (e) {
    toast('ไม่สามารถโหลดคู่มือการใช้งานได้');
  }
}

function closeUserGuide(opts) {
  collapseFloatingGuideSearch();
  const modal = document.getElementById('guideModal');
  if (!modal) return;
  modal.classList.remove('open');
  modal.setAttribute('aria-hidden', 'true');
  syncQuickNavActive();
}

function toggleUserGuide() {
  const modal = document.getElementById('guideModal');
  if (modal && modal.classList.contains('open')) closeUserGuide();
  else openUserGuide();
}

async function syncUserGuideLanguage(lang) {
  const modal = document.getElementById('guideModal');
  if (!modal || !modal.classList.contains('open')) return;
  try {
    const data = await fetchGuideData(lang);
    _guideActiveData = data;
    applyGuideUiStrings(data);
    const curQ = (document.getElementById('guideSearchInput') ? document.getElementById('guideSearchInput').value.trim() : '');
    if (curQ) {
      renderGuideSections(data.sections || [], data.ui || {}, []);
      await runGuideAiSearch();
    } else {
      renderFloatingSearchResults([], data.ui || {}, false);
      renderGuideSections(data.sections || [], data.ui || {}, []);
    }
  } catch (e) {}
}

function tokenizeGuideQueryClient(text) {
  const low = String(text || '').trim().toLowerCase();
  if (!low) return [];
  const matches = low.match(/[a-z0-9\u00c0-\u024f\u1e00-\u1eff]+|[\u0e00-\u0e7f]+|[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+/g) || [];
  const seen = new Set();
  const out = [];
  matches.forEach(tok => {
    if (tok && !seen.has(tok)) {
      seen.add(tok);
      out.push(tok);
    }
  });
  return out;
}

function expandGuideQueryClient(query) {
  const qLow = String(query || '').trim().toLowerCase();
  const tokens = tokenizeGuideQueryClient(qLow);
  const expPhrases = [];
  const seenPhrases = new Set();
  const expTokens = [];
  const seenTokens = new Set(tokens);

  if (qLow && GUIDE_SYNONYMS && typeof GUIDE_SYNONYMS === 'object') {
    Object.keys(GUIDE_SYNONYMS).forEach(key => {
      const kLow = String(key || '').trim().toLowerCase();
      if (!kLow) return;
      const matched = qLow.includes(kLow) || tokens.some(t => t.length >= 2 && (t === kLow || t.includes(kLow)));
      if (!matched) return;
      (GUIDE_SYNONYMS[key] || []).forEach(syn => {
        const pl = String(syn || '').trim().toLowerCase();
        if (!pl || pl === qLow) return;
        if (!seenPhrases.has(pl)) {
          seenPhrases.add(pl);
          expPhrases.push(pl);
        }
        tokenizeGuideQueryClient(pl).forEach(tok => {
          if (tok.length >= 2 && !seenTokens.has(tok)) {
            seenTokens.add(tok);
            expTokens.push(tok);
          }
        });
      });
    });
  }
  return { qLow, tokens, expPhrases, expTokens };
}

function clientSearchGuideOffline(query, data) {
  const sections = (data && data.sections) || [];
  const { qLow, tokens, expPhrases, expTokens } = expandGuideQueryClient(query);
  if (!qLow) return { matched: sections, ids: [], expandedPhrases: [] };

  const scored = sections.map(sec => {
    const localHay = [sec.title, sec.summary, sec.tip, ...(sec.steps || []).map(s => (s.title + ' ' + s.desc))].join(' ').toLowerCase();
    const allLangHay = String(sec.search_text_all_langs || '').toLowerCase();
    const hay = localHay + ' ' + allLangHay;
    let sc = 0;
    if (localHay.includes(qLow)) sc += 12;
    else if (allLangHay.includes(qLow)) sc += 9.5;
    tokens.forEach(t => {
      if (t.length < 2) return;
      if (localHay.includes(t)) sc += 3.5;
      else if (allLangHay.includes(t)) sc += 2.6;
    });
    expPhrases.forEach(ep => {
      if (ep.length < 2) return;
      if (localHay.includes(ep)) sc += 6.0;
      else if (allLangHay.includes(ep)) sc += 5.0;
    });
    expTokens.forEach(et => {
      if (et.length < 2) return;
      if (hay.includes(et)) sc += 1.6;
    });
    return { sec, sc };
  }).filter(x => x.sc > 0).sort((a, b) => b.sc - a.sc);
  return { matched: scored.map(x => x.sec), ids: scored.map(x => x.sec.id), expandedPhrases: expPhrases };
}

function onGuideSearchKeydown(ev) {
  noteGuideSearchInteraction(true);
  if (ev && ev.key === 'Enter') {
    ev.preventDefault();
    runGuideAiSearch();
  }
}

function onGuideSearchInput() {
  noteGuideSearchInteraction(true);
  const inp = document.getElementById('guideSearchInput');
  const clearBtn = document.getElementById('btnGuideSearchClear');
  const q = inp ? inp.value.trim() : '';
  if (clearBtn) clearBtn.style.display = q ? 'inline-flex' : 'none';
  if (_guideDebounceTimer) {
    clearTimeout(_guideDebounceTimer);
    _guideDebounceTimer = null;
  }
  if (!q) {
    clearGuideSearch();
  }
  // Do NOT auto-search or trigger AI Secretary TTS on every keystroke!
  // Wait for user to press Enter or click the Search/Send button.
}

function clearGuideSearch() {
  const inp = document.getElementById('guideSearchInput');
  if (inp) inp.value = '';
  const clearBtn = document.getElementById('btnGuideSearchClear');
  if (clearBtn) clearBtn.style.display = 'none';
  const aiBox = document.getElementById('guideAiAnswerBox');
  if (aiBox) aiBox.classList.remove('show');
  renderFloatingSearchResults([], (_guideActiveData && _guideActiveData.ui) || {}, false);
  if (_guideActiveData) {
    renderGuideSections(_guideActiveData.sections || [], _guideActiveData.ui || {}, []);
  }
  noteGuideSearchInteraction(false);
}

async function runGuideAiSearch(opts) {
  const isVoice = !!(opts && opts.fromVoice);
  const inp = document.getElementById('guideSearchInput');
  const q = inp ? inp.value.trim() : '';
  const clearBtn = document.getElementById('btnGuideSearchClear');
  if (clearBtn) clearBtn.style.display = q ? 'inline-flex' : 'none';
  if (!q) { clearGuideSearch(); return; }
  // Immediately cancel any ongoing AI Secretary speech before processing new search
  if (window.AiSecretary) AiSecretary.stopSpeech();
  noteGuideSearchInteraction(false);

  const data = _guideActiveData || await fetchGuideData(currentLang);
  const ui = (data && data.ui) || {};
  const aiBox = document.getElementById('guideAiAnswerBox');
  const aiTxt = document.getElementById('guideAiAnswerText');
  const aiSrc = document.getElementById('guideAiSourceBadge');
  const aiAct = document.getElementById('guideAiActions');

  try {
    const res = await api('/api/guide/search', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({query: q, lang: currentLang}),
    });
    if (aiBox) aiBox.classList.add('show');
    if (aiTxt) aiTxt.textContent = res.answer || ui.no_results || '';
    if (aiSrc) {
      aiSrc.textContent = res.response_case === 'feature_request'
        ? '📝 Feature Wishlist'
        : (res.source === 'ai_api' ? (ui.ai_source_api || 'AI API') : (ui.ai_source_offline || 'Smart Intent'));
    }
    if (aiAct) {
      aiAct.innerHTML = '';
      (res.quick_actions || []).forEach(act => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'btn btn-green';
        b.style.cssText = 'width:auto;padding:6px 11px;font-size:0.74rem;';
        b.textContent = '➜ ' + (ui.jump_prefix || '') + (act.label || act.target_view);
        b.onclick = () => jumpToGuideTarget(act.target_view, act.target_element || '');
        aiAct.appendChild(b);
      });
      if (res.response_case === 'no_exact_match' && res.closest_topic && res.closest_topic.title) {
        const sugBtn = document.createElement('button');
        sugBtn.type = 'button';
        sugBtn.className = 'btn btn-amber';
        sugBtn.style.cssText = 'width:auto;padding:6px 11px;font-size:0.74rem;';
        sugBtn.textContent = '💡 ' + res.closest_topic.title;
        sugBtn.onclick = () => {
          if (inp) inp.value = res.closest_topic.query || res.closest_topic.title;
          runGuideAiSearch({fromVoice: isVoice});
        };
        aiAct.appendChild(sugBtn);
      }
    }
    if (res.response_case === 'feature_request') {
      saveLocalWishlistFallback(q, currentLang);
      loadFeatureWishlist();
    }
    const matchedList = res.results || [];
    const matchedIds = matchedList.map(r => r.id);
    renderFloatingSearchResults(matchedList, ui, true);
    renderGuideSections(data.sections || [], ui, matchedIds);
    if (window.AiSecretary && (isVoice || AiSecretary.enabled)) {
      AiSecretary.respondToGuideResult(res, inp);
    }
  } catch (e) {
    const local = clientSearchGuideOffline(q, data);
    if (aiBox) aiBox.classList.add('show');
    if (aiSrc) aiSrc.textContent = ui.ai_source_offline || 'Offline Search';
    if (aiTxt) {
      aiTxt.textContent = local.matched.length
        ? `${local.matched[0].title} — ${local.matched[0].summary}`
        : (ui.no_results || 'No results');
    }
    renderFloatingSearchResults(local.matched, ui, true);
    renderGuideSections(data.sections || [], ui, local.ids);
  }
}

function jumpToGuideTarget(viewName, elementId) {
  closeUserGuide();
  if (viewName) switchView(viewName);
  if (elementId) {
    setTimeout(() => {
      const targetEl = document.getElementById(elementId);
      if (targetEl) {
        targetEl.scrollIntoView({behavior: 'smooth', block: 'center'});
        targetEl.classList.remove('guide-highlight-pulse');
        void targetEl.offsetWidth;
        targetEl.classList.add('guide-highlight-pulse');
      }
    }, 180);
  }
}

function exportGuidePdf() {
  const modal = document.getElementById('guideModal');
  if (!modal || !modal.classList.contains('open')) return;
  collapseFloatingGuideSearch();
  document.body.classList.add('printing-guide');
  const cleanup = () => {
    document.body.classList.remove('printing-guide');
    window.removeEventListener('afterprint', cleanup);
  };
  window.addEventListener('afterprint', cleanup);
  setTimeout(() => {
    try { window.print(); } catch (e) { toast('เบราว์เซอร์นี้ไม่รองรับการพิมพ์ PDF โดยตรง'); }
    setTimeout(cleanup, 1200);
  }, 60);
}

// =========================================================================
// v1.8.0.78: AI Secretary (SVG + Locale-Aware Female Voice), 2-Way Voice Ask,
// Feature Wishlist, Storage Saved Estimator & One-Handed Speed Review Mode
// =========================================================================
const SEC_LOCALE_MAP = {
  th: 'th-TH', en: 'en-US', zh: 'zh-CN', ja: 'ja-JP',
  ko: 'ko-KR', es: 'es-ES', fr: 'fr-FR', de: 'de-DE',
};
// Natural, bright 25-30yo young-adult female TTS profiles per language (Edge Neural / Web Speech / Android TTS)
const SEC_YOUNG_FEMALE_PROFILES = {
  th: {
    preferred: ['premwadee', 'th-th-premwadeeneural', 'achara', 'kanya', 'narisa', 'google ภาษาไทย'],
    pitch: 1.08,
    rate: 1.04,
  },
  en: {
    preferred: ['aria', 'jenny', 'ava', 'emma', 'sonia', 'sara', 'michelle', 'samantha', 'en-us-arianeural', 'en-us-jennyneural'],
    pitch: 1.08,
    rate: 1.04,
  },
  zh: {
    preferred: ['xiaoxiao', 'zh-cn-xiaoxiaoneural', 'xiaoyi', 'xiaohan', 'xiaomeng', 'tingting', 'yaoyao', 'meijia'],
    pitch: 1.08,
    rate: 1.04,
  },
  ja: {
    preferred: ['nanami', 'ja-jp-nanamineural', 'mayu', 'shiori', 'aoi', 'kyoko', 'haruka'],
    pitch: 1.08,
    rate: 1.03,
  },
  ko: {
    preferred: ['sunhi', 'ko-kr-sunhineural', 'jimin', 'ji-min', 'seohyeon', 'seo-hyeon', 'yuna', 'heami'],
    pitch: 1.08,
    rate: 1.04,
  },
  es: {
    preferred: ['elvira', 'es-es-elviraneural', 'abril', 'estrella', 'dalia', 'laura', 'helena', 'monica'],
    pitch: 1.07,
    rate: 1.03,
  },
  fr: {
    preferred: ['denise', 'fr-fr-deniseneural', 'brigitte', 'celeste', 'coralie', 'eloise', 'amelie', 'hortense'],
    pitch: 1.07,
    rate: 1.03,
  },
  de: {
    preferred: ['katja', 'de-de-katjaneural', 'amala', 'clara', 'elke', 'louisa', 'maja', 'anna', 'hedda'],
    pitch: 1.07,
    rate: 1.03,
  },
};
const SEC_FEMALE_VOICE_HINTS = [
  'premwadee', 'kanya', 'narisa', 'achara', 'google ภาษาไทย', 'female', 'woman',
  'aria', 'jenny', 'ava', 'emma', 'sonia', 'sara', 'michelle', 'samantha', 'victoria', 'karen', 'moira', 'zira',
  'xiaoxiao', 'xiaoyi', 'xiaohan', 'yaoyao', 'tingting', 'meijia',
  'nanami', 'mayu', 'shiori', 'aoi', 'haruka', 'kyoko', 'o-ren',
  'sunhi', 'jimin', 'seohyeon', 'yuna', 'heami',
  'elvira', 'abril', 'dalia', 'helena', 'laura', 'monica',
  'denise', 'celeste', 'eloise', 'amelie', 'hortense',
  'katja', 'amala', 'clara', 'elke', 'anna', 'hedda',
];
const SEC_MALE_AVOID = [
  'niwat', 'pattara', 'david', 'mark', 'guy', 'christopher', 'roger', 'steffan',
  'yunxi', 'yunjian', 'yunyang', 'kangkang', 'keita', 'daichi', 'naoki', 'ichiro',
  'injoon', 'bongjin', 'gookmin', 'hyunsu', 'pablo', 'alvaro', 'jorge', 'dario',
  'henri', 'alain', 'claude', 'paul', 'conrad', 'bernd', 'christoph', 'kasper', 'stefan',
  'male', 'man', 'deep', 'old', 'elder',
];

const SEC_SCRIPTS = {
  th: {
    defaultName: 'น้องแก้ว',
    nameTpl: (n) => `👩‍💼 เลขา AI (${n})`,
    toggleOn: '👩‍💼 เลขา AI: ON',
    toggleOff: '👩‍💼 เลขา AI: OFF',
    muteOn: '🔇 เสียง: OFF',
    muteOff: '🔊 เสียง: ON',
    settingsTitle: '👩‍💼 ตั้งชื่อเลขา AI & เสียงพูด (AI Secretary Settings)',
    namePlaceholder: 'เช่น น้องแก้ว, Mina...',
    btnSaveName: '💾 บันทึกชื่อ',
    btnResetName: '↺ ค่าเริ่มต้น',
    muteSettingLbl: '🔇 ปิดเสียงพูดเลขา AI (ยังแสดงตัวละครและข้อความ)',
    btnSpeechSettings: '⚙️ ตั้งค่าเสียงพูด (TTS)',
    btnRenameShort: '✏️ ตั้งชื่อเลขา',
    renameInlineLbl: '✏️ ตั้งชื่อเลขา AI ของคุณ:',
    renameSaved: (n) => `บันทึกชื่อใหม่เป็น "${n}" เรียบร้อยแล้วค่ะ! ยินดีรับใช้เสมอค่ะ`,
    guideSearchWelcome: 'ขอต้อนรับเข้าสู่ระบบค้นหาในโปรแกรมค่ะ อยากให้ช่วยค้นหาอะไรดีคะ กดช่องค้นหาแล้วพิมพ์หรือสั่งด้วยเสียงได้เลยค่ะ',
    trashMoved: (c, sz) => `ย้ายรูปลงถังขยะเรียบร้อยแล้วค่ะ จำนวน ${c} รูป ประหยัดพื้นที่ได้ ${sz} ค่ะ`,
    deletedPerm: (c, sz) => `ลบไฟล์ถาวรเรียบร้อยแล้วค่ะ จำนวน ${c} รูป คืนพื้นที่จัดเก็บได้ ${sz} ค่ะ`,
    trashEmptied: (c, sz) => `ลบไฟล์ถาวรออกจากถังขยะเรียบร้อยแล้วค่ะ จำนวน ${c} รูป${sz ? ' คืนพื้นที่ได้ ' + sz : ''} ค่ะ`,
    restored: (c) => `กู้คืนรูปภาพกลับไปยังอัลบั้มเดิมเรียบร้อยแล้วค่ะ จำนวน ${c} รูป ค่ะ`,
    securityAlert: (detail) => `คำเตือนด้านความปลอดภัยค่ะ! ตรวจพบไฟล์อัปเดตที่ไม่ปลอดภัยหรือค่า SHA-256 ไม่ตรงกัน ระบบได้บล็อกการติดตั้งเพื่อความปลอดภัยแล้วค่ะ ${detail || ''}`,
    tapForSound: '🔊 แตะเพื่อเปิดเสียงต้อนรับ',
    missingVoiceMsg: '⚠️ เครื่องนี้ยังไม่มีแพ็กเกจเสียงภาษาไทย (กำลังใช้เสียงสำรอง) แตะเพื่อติดตั้งเสียงภาษาไทยได้ทันที',
    btnInstallVoice: '⚙️ ติดตั้ง/ตั้งค่าเสียงพูด',
    welcome: (n) => `สวัสดีค่ะ! ${n} พร้อมให้บริการแล้วค่ะ วันนี้ให้${n}ช่วยจัดระเบียบรูปภาพโฟลเดอร์ไหนดีคะ ยินดีรับใช้เสมอค่ะ!`,
    updateCongrats: (n, ver) => `ยินดีด้วยค่ะ! อัปเดต PhotoOrganizerAI เป็นเวอร์ชัน ${ver} เรียบร้อยแล้วค่ะ ${n}ขอให้คุณสนุกกับการใช้งานเวอร์ชันใหม่นะคะ!`,
    start_inplace: 'รับทราบคำสั่งค่ะ! กำลังเริ่มสแกนวิเคราะห์รูปภาพในโฟลเดอร์ให้ทันทีเลยนะคะ',
    start_copy: 'รับทราบค่ะ! กำลังเริ่มสแกนและคัดลอกจัดระเบียบรูปภาพไปยังโฟลเดอร์ปลายทางให้นะคะ',
    start_move: 'รับทราบค่ะ! กำลังเริ่มสแกนและย้ายจัดระเบียบรูปภาพให้อย่างปลอดภัยนะคะ',
    start_trash: 'รับทราบค่ะ! กำลังย้ายรูปที่เลือกลงถังขยะ 30 วันให้นะคะ สามารถกู้คืนได้ตลอดเวลาค่ะ',
    progress: (pct, sorted, eta) => `อัปเดตความคืบหน้าค่ะ! ตอนนี้เสร็จไปแล้ว ${pct}% คัดแยกได้แล้ว ${sorted} รูป${eta ? ' เหลือเวลาประมาณ ' + eta : ''} ค่ะ`,
    pause: 'พักการสแกนชั่วคราวให้เรียบร้อยแล้วค่ะ บันทึกความคืบหน้าไว้ปลอดภัยแล้วนะคะ',
    stop: 'หยุดการทำงานและบันทึกความคืบหน้าไว้ให้เรียบร้อยแล้วค่ะ',
    complete: (total, best, dup, blur, saved) => `จัดระเบียบเสร็จสมบูรณ์ 100% แล้วค่ะ! สแกนทั้งหมด ${total} รูป ได้ภาพสวยแนะนำ ${best} รูป พบภาพซ้ำ ${dup} รูป และภาพเบลอ ${blur} รูป ประหยัดพื้นที่จัดเก็บได้ถึง ${saved} เลยค่ะ ขอบคุณที่ใช้บริการนะคะ!`,
    resumePrompt: (folder, done, total) => `เอ๊ะ! หนูพบงานสแกนที่ค้างไว้ของโฟลเดอร์ "${folder}" (ทำไปแล้ว ${done}/${total || '?'} รูป) ให้หนูสแกนต่อจากจุดเดิมเลยไหมคะ?`,
    btnResumeNow: '▶ สแกนต่อจากจุดเดิม',
    btnStartFresh: 'เริ่มใหม่',
    listening: 'กำลังฟังอยู่ค่ะ... พูดคำถามได้เลยนะคะ 🎙️',
    voiceUnsupported: 'เบราว์เซอร์นี้ยังไม่รองรับการรับเสียงพูดค่ะ พิมพ์คำถามในช่องค้นหาได้เลยนะคะ',
    savedTitle: '💾 พื้นที่จัดเก็บที่ประหยัดได้ (Storage Saved)',
    savedSub: (b, d) => `เบลอ/หลับตา ${b} • ภาพซ้ำ ${d}`,
    trashSaved: (s) => `💾 ประหยัดพื้นที่ได้เพิ่มจากรูปเบลอ/ซ้ำ: ${s}`,
    groupingLbl: '🗂️ จัดกลุ่มอัลบั้มอัตโนมัติตามช่วงเวลาและทริป (Export Subfolders)',
  },
  en: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 AI Secretary (${n})`,
    toggleOn: '👩‍💼 Secretary: ON',
    toggleOff: '👩‍💼 Secretary: OFF',
    muteOn: '🔇 Voice: OFF',
    muteOff: '🔊 Voice: ON',
    settingsTitle: '👩‍💼 AI Secretary Name & Voice Settings',
    namePlaceholder: 'e.g. Mina, Aria, Luna...',
    btnSaveName: '💾 Save Name',
    btnResetName: '↺ Reset',
    muteSettingLbl: '🔇 Mute AI Secretary voice (keep animations & text)',
    btnSpeechSettings: '⚙️ Speech Settings (TTS)',
    btnRenameShort: '✏️ Rename',
    renameInlineLbl: '✏️ Rename your AI Secretary:',
    renameSaved: (n) => `Nice to meet you! My new name is "${n}". Always ready to help!`,
    guideSearchWelcome: 'Welcome to AI Search! What would you like to find? Tap the search box to type or use voice command anytime.',
    trashMoved: (c, sz) => `Moved ${c} photo(s) to the 30-day Trash, freeing up ${sz} of storage!`,
    deletedPerm: (c, sz) => `Permanently deleted ${c} file(s), freeing up ${sz} of storage!`,
    trashEmptied: (c, sz) => `Emptied the Trash and permanently deleted ${c} file(s)${sz ? ', freeing up ' + sz : ''}!`,
    restored: (c) => `Restored ${c} photo(s) back to the original album!`,
    securityAlert: (detail) => `Security warning! Detected an unsafe update package or SHA-256 mismatch. Installation has been blocked for your safety. ${detail || ''}`,
    tapForSound: '🔊 Tap to enable greeting voice',
    missingVoiceMsg: '⚠️ English TTS voice pack is missing (using fallback voice). Tap to open Speech Settings.',
    btnInstallVoice: '⚙️ Install / Open Speech Settings',
    welcome: (n) => `Hello! ${n} is ready to assist you! Which photo folder would you like ${n} to organize today? Always happy to help!`,
    updateCongrats: (n, ver) => `Congratulations! PhotoOrganizerAI has been updated to version ${ver}! ${n} wishes you a wonderful time enjoying the new version!`,
    start_inplace: 'Got it! Starting smart photo scan right away.',
    start_copy: 'Got it! Starting scan and copying organized photos to your output folder.',
    start_move: 'Got it! Starting scan and safely moving organized photos for you.',
    start_trash: 'On it! Moving selected photos to the 30-day Trash. You can restore them anytime.',
    progress: (pct, sorted, eta) => `Progress update! ${pct}% complete, ${sorted} photos sorted so far${eta ? ', about ' + eta + ' remaining' : ''}.`,
    pause: 'Paused politely! Your progress is safely saved to disk.',
    stop: 'Stopped and saved your checkpoint safely.',
    complete: (total, best, dup, blur, saved) => `All done, 100% complete! Scanned ${total} photos: ${best} Best Picks, ${dup} Duplicates, and ${blur} Blurry shots, saving up to ${saved} of storage! Thank you for using PhotoOrganizerAI!`,
    resumePrompt: (folder, done, total) => `I found an unfinished scan for "${folder}" (${done}/${total || '?'} photos). Would you like me to resume right where we left off?`,
    btnResumeNow: '▶ Resume Scan',
    btnStartFresh: 'Dismiss',
    listening: 'Listening... go ahead and ask your question! 🎙️',
    voiceUnsupported: 'Speech recognition is not supported in this browser. You can type your question in the Guide search box!',
    savedTitle: '💾 Estimated Storage Saved',
    savedSub: (b, d) => `Blurry/Eyes ${b} • Duplicates ${d}`,
    trashSaved: (s) => `💾 Additional space reclaimable from blurry/duplicates: ${s}`,
    groupingLbl: '🗂️ Smart Trip & Event Grouping (Export Subfolders)',
  },
  zh: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 AI 秘书 (${n})`,
    toggleOn: '👩‍💼 AI 秘书: 开',
    toggleOff: '👩‍💼 AI 秘书: 关',
    muteOn: '🔇 语音: 关',
    muteOff: '🔊 语音: 开',
    settingsTitle: '👩‍💼 AI 秘书名称与语音设置',
    namePlaceholder: '例如：小美、Mina...',
    btnSaveName: '💾 保存名称',
    btnResetName: '↺ 重置',
    muteSettingLbl: '🔇 关闭 AI 秘书语音（保留动画和文字气泡）',
    btnSpeechSettings: '⚙️ 语音设置 (TTS)',
    btnRenameShort: '✏️ 改名',
    renameInlineLbl: '✏️ 为您的 AI 秘书取名：',
    renameSaved: (n) => `已将我的名字更改为「${n}」！随时为您效劳！`,
    guideSearchWelcome: '欢迎使用程序内 AI 搜索！请问您想查找什么内容？点击搜索框即可输入文字或语音提问哦。',
    trashMoved: (c, sz) => `已将 ${c} 张照片移入回收站，释放空间 ${sz}！`,
    deletedPerm: (c, sz) => `已永久删除 ${c} 个文件，释放空间 ${sz}！`,
    trashEmptied: (c, sz) => `已清空回收站并永久删除 ${c} 个文件${sz ? '，释放空间 ' + sz : ''}！`,
    restored: (c) => `已成功将 ${c} 张照片恢复至原相册！`,
    securityAlert: (detail) => `安全警告！检测到不安全的更新文件或 SHA-256 校验不匹配，已拦截安装以保护您的设备。${detail || ''}`,
    tapForSound: '🔊 点击播放欢迎语音',
    missingVoiceMsg: '⚠️ 未检测到中文语音包（已启用备用语音），点击打开语音设置安装。',
    btnInstallVoice: '⚙️ 打开语音设置',
    welcome: (n) => `您好！${n} 已准备就绪！今天想让 ${n} 帮您整理哪个照片文件夹呢？随时为您效劳！`,
    updateCongrats: (n, ver) => `恭喜您！PhotoOrganizerAI 已成功更新至版本 ${ver}！${n}祝您尽情享受全新版本的各项功能！`,
    start_inplace: '收到指令！马上开始为您智能扫描照片。',
    start_copy: '收到！正在开始扫描并复制整理照片到目标文件夹。',
    start_move: '收到！正在开始扫描并安全移动整理照片。',
    start_trash: '好的！正在将选中的照片移入30天回收站，随时可以恢复哦。',
    progress: (pct, sorted, eta) => `进度汇报！已完成 ${pct}%，已分类 ${sorted} 张照片${eta ? '，预计还需 ' + eta : ''}。`,
    pause: '已为您暂停扫描，进度已安全保存。',
    stop: '已停止扫描并保存当前进度。',
    complete: (total, best, dup, blur, saved) => `整理 100% 完成啦！共扫描 ${total} 张照片，精选 ${best} 张、重复 ${dup} 张、模糊 ${blur} 张，最多可节省 ${saved} 存储空间！感谢您的使用！`,
    resumePrompt: (folder, done, total) => `发现文件夹「${folder}」有未完成的扫描进度（已完成 ${done}/${total || '?'} 张），要从上次的位置继续吗？`,
    btnResumeNow: '▶ 继续扫描',
    btnStartFresh: '忽略',
    listening: '正在聆听……请说出您的问题！🎙️',
    voiceUnsupported: '当前浏览器不支持语音输入，请直接在指南搜索框输入问题哦。',
    savedTitle: '💾 预计可节省空间 (Storage Saved)',
    savedSub: (b, d) => `模糊/闭眼 ${b} • 重复照片 ${d}`,
    trashSaved: (s) => `💾 模糊与重复照片可额外释放：${s}`,
    groupingLbl: '🗂️ 智能行程与日期分组 (导出子文件夹)',
  },
  ja: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 AI秘書 (${n})`,
    toggleOn: '👩‍💼 AI秘書: ON',
    toggleOff: '👩‍💼 AI秘書: OFF',
    muteOn: '🔇 音声: OFF',
    muteOff: '🔊 音声: ON',
    settingsTitle: '👩‍💼 AI秘書の名付け・音声設定',
    namePlaceholder: '例: ミナ、さくら...',
    btnSaveName: '💾 名前を保存',
    btnResetName: '↺ 初期値',
    muteSettingLbl: '🔇 AI秘書の音声をミュート（キャラと字幕は表示）',
    btnSpeechSettings: '⚙️ 音声設定 (TTS)',
    btnRenameShort: '✏️ 名前変更',
    renameInlineLbl: '✏️ AI秘書の名前を変更：',
    renameSaved: (n) => `名前を「${n}」に変更しました！いつでもお手伝いしますね！`,
    guideSearchWelcome: 'AI検索へようこそ！何をお探しですか？検索欄をタップして入力するか、音声で話しかけてくださいね。',
    trashMoved: (c, sz) => `${c} 枚の写真をゴミ箱へ移動しました。${sz} の容量を節約できます！`,
    deletedPerm: (c, sz) => `${c} 件のファイルを完全に削除しました。${sz} の空き容量を確保しました！`,
    trashEmptied: (c, sz) => `ゴミ箱を空にして ${c} 件のファイルを完全削除しました${sz ? '（' + sz + ' 解放）' : ''}！`,
    restored: (c) => `${c} 枚の写真を元のアルバムへ復元しました！`,
    securityAlert: (detail) => `セキュリティ警告です！安全でない更新ファイルまたは SHA-256 不一致を検出したため、インストールをブロックしました。${detail || ''}`,
    tapForSound: '🔊 タップして挨拶音声を再生',
    missingVoiceMsg: '⚠️ 日本語の音声データが見つかりません（代替音声を使用中）。設定から追加できます。',
    btnInstallVoice: '⚙️ 音声設定を開く',
    welcome: (n) => `こんにちは！${n}の準備ができました！今日はどの写真フォルダを整理しましょうか？いつでもお手伝いしますね！`,
    updateCongrats: (n, ver) => `おめでとうございます！PhotoOrganizerAI をバージョン ${ver} にアップデートしました！${n}と一緒に新しいバージョンを楽しんでくださいね！`,
    start_inplace: 'かしこまりました！写真のスマートスキャンを開始しますね。',
    start_copy: 'かしこまりました！スキャンして出力フォルダへコピー整理しますね。',
    start_move: 'かしこまりました！スキャンして安全に移動整理しますね。',
    start_trash: '了解です！選択した写真を30日間ゴミ箱へ移動しますね。いつでも復元できますよ。',
    progress: (pct, sorted, eta) => `進捗報告です！現在 ${pct}% 完了、${sorted} 枚を分類済み${eta ? '、残り約 ' + eta : ''}です。`,
    pause: '一時停止しました。進捗は安全に保存されていますよ。',
    stop: 'スキャンを停止し、進捗を保存しました。',
    complete: (total, best, dup, blur, saved) => `100% 完了しました！全 ${total} 枚をスキャンし、ベスト ${best} 枚、重複 ${dup} 枚、ピンボケ ${blur} 枚を検出。最大 ${saved} の容量を節約できます！ご利用ありがとうございます！`,
    resumePrompt: (folder, done, total) => `フォルダ「${folder}」の途中スキャン（${done}/${total || '?'} 枚）が見つかりました。続きから再開しますか？`,
    btnResumeNow: '▶ 続きから再開',
    btnStartFresh: '閉じる',
    listening: '聞き取り中です…質問してくださいね！🎙️',
    voiceUnsupported: 'このブラウザは音声入力に対応していません。ガイド検索欄に入力してください。',
    savedTitle: '💾 節約できるストレージ容量',
    savedSub: (b, d) => `ピンボケ ${b} • 重複 ${d}`,
    trashSaved: (s) => `💾 ピンボケ・重複からさらに節約可能: ${s}`,
    groupingLbl: '🗂️ 旅行・日付ごとの自動フォルダ分け (エクスポート)',
  },
  ko: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 AI 비서 (${n})`,
    toggleOn: '👩‍💼 AI 비서: ON',
    toggleOff: '👩‍💼 AI 비서: OFF',
    muteOn: '🔇 음성: OFF',
    muteOff: '🔊 음성: ON',
    settingsTitle: '👩‍💼 AI 비서 이름 및 음성 설정',
    namePlaceholder: '예: 미나, 하윤...',
    btnSaveName: '💾 이름 저장',
    btnResetName: '↺ 초기화',
    muteSettingLbl: '🔇 AI 비서 음성 음소거 (애니메이션 및 말풍선 유지)',
    btnSpeechSettings: '⚙️ 음성 설정 (TTS)',
    btnRenameShort: '✏️ 이름 변경',
    renameInlineLbl: '✏️ AI 비서 이름 지정:',
    renameSaved: (n) => `이제 제 이름은 "${n}"이에요! 언제든 불러주세요!`,
    guideSearchWelcome: 'AI 검색에 오신 것을 환영합니다! 무엇을 찾아드릴까요? 검색창을 눌러 입력하거나 음성으로 말씀해 주세요.',
    trashMoved: (c, sz) => `사진 ${c}장을 휴지통으로 이동했습니다! ${sz}의 저장 공간을 절약했어요.`,
    deletedPerm: (c, sz) => `파일 ${c}개를 영구 삭제했습니다! ${sz}의 공간을 확보했어요.`,
    trashEmptied: (c, sz) => `휴지통을 비워 ${c}개의 파일을 영구 삭제했습니다${sz ? ' (' + sz + ' 확보)' : ''}!`,
    restored: (c) => `사진 ${c}장을 원래 앨범으로 안전하게 복원했습니다!`,
    securityAlert: (detail) => `보안 경고! 안전하지 않은 업데이트 파일 또는 SHA-256 불일치가 감지되어 설치를 차단했습니다. ${detail || ''}`,
    tapForSound: '🔊 탭하여 인사 음성 듣기',
    missingVoiceMsg: '⚠️ 한국어 음성 팩이 설치되어 있지 않습니다 (대체 음성 사용 중). 설정에서 설치하세요.',
    btnInstallVoice: '⚙️ 음성 설정 열기',
    welcome: (n) => `안녕하세요! ${n}가 준비되었습니다! 오늘은 어떤 사진 폴더를 정리해 드릴까요? 언제든 도와드릴게요!`,
    updateCongrats: (n, ver) => `축하합니다! PhotoOrganizerAI가 버전 ${ver}로 성공적으로 업데이트되었습니다! ${n}가 새 버전을 즐겁게 사용하시길 바랄게요!`,
    start_inplace: '알겠습니다! 지금 바로 스마트 사진 스캔을 시작할게요.',
    start_copy: '알겠습니다! 스캔 후 결과 폴더로 복사 정리를 시작합니다.',
    start_move: '알겠습니다! 스캔 후 안전하게 이동 정리를 시작합니다.',
    start_trash: '네! 선택한 사진을 30일 휴지통으로 옮길게요. 언제든 복원할 수 있어요.',
    progress: (pct, sorted, eta) => `진행 상황이에요! 현재 ${pct}% 완료, ${sorted}장 분류됨${eta ? ', 예상 남은 시간 ' + eta : ''}.`,
    pause: '잠시 일시정지했어요. 진행 상태는 안전하게 저장되었습니다.',
    stop: '작업을 중지하고 현재 진행 상태를 저장했습니다.',
    complete: (total, best, dup, blur, saved) => `정리가 100% 완료되었어요! 총 ${total}장 스캔, 베스트 ${best}장, 중복 ${dup}장, 흐림 ${blur}장, 최대 ${saved} 공간을 절약할 수 있어요! 이용해 주셔서 감사합니다!`,
    resumePrompt: (folder, done, total) => `"${folder}" 폴더의 중단된 스캔(${done}/${total || '?'}장)이 있어요. 이어서 바로 진행할까요?`,
    btnResumeNow: '▶ 이어서 스캔',
    btnStartFresh: '닫기',
    listening: '듣고 있어요... 질문해 주세요! 🎙️',
    voiceUnsupported: '이 브라우저는 음성 인식을 지원하지 않아요. 가이드 검색창에 입력해 주세요.',
    savedTitle: '💾 절약 가능한 저장 공간',
    savedSub: (b, d) => `흐림/눈감음 ${b} • 중복 ${d}`,
    trashSaved: (s) => `💾 흐림/중복 사진으로 추가 절약 가능: ${s}`,
    groupingLbl: '🗂️ 날짜 및 여행별 자동 폴더 분류 (내보내기)',
  },
  es: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 Secretaria IA (${n})`,
    toggleOn: '👩‍💼 Secretaria: ON',
    toggleOff: '👩‍💼 Secretaria: OFF',
    muteOn: '🔇 Voz: OFF',
    muteOff: '🔊 Voz: ON',
    settingsTitle: '👩‍💼 Nombre y Voz de la Secretaria IA',
    namePlaceholder: 'ej. Mina, Sofía...',
    btnSaveName: '💾 Guardar',
    btnResetName: '↺ Restablecer',
    muteSettingLbl: '🔇 Silenciar voz (mantener personaje y texto)',
    btnSpeechSettings: '⚙️ Ajustes de voz (TTS)',
    btnRenameShort: '✏️ Renombrar',
    renameInlineLbl: '✏️ Cambia el nombre de tu Secretaria IA:',
    renameSaved: (n) => `¡Encantada! Mi nuevo nombre es "${n}". ¡Siempre lista para ayudarte!`,
    guideSearchWelcome: '¡Bienvenido a la búsqueda con IA! ¿Qué deseas buscar? Toca el cuadro para escribir o usa comandos de voz.',
    trashMoved: (c, sz) => `Se movieron ${c} foto(s) a la papelera, ahorrando ${sz} de espacio.`,
    deletedPerm: (c, sz) => `Se eliminaron permanentemente ${c} archivo(s), liberando ${sz}.`,
    trashEmptied: (c, sz) => `Papelera vaciada: ${c} archivo(s) eliminados permanentemente${sz ? ', liberando ' + sz : ''}.`,
    restored: (c) => `Se restauraron ${c} foto(s) a su álbum original.`,
    securityAlert: (detail) => `¡Alerta de seguridad! Paquete de actualización no seguro o SHA-256 no coincide. Instalación bloqueada. ${detail || ''}`,
    tapForSound: '🔊 Toca para activar el saludo de voz',
    missingVoiceMsg: '⚠️ Falta el paquete de voz en español (usando voz alternativa). Toca para abrir ajustes.',
    btnInstallVoice: '⚙️ Ajustes de voz',
    welcome: (n) => `¡Hola! ¡${n} está lista para ayudarte! ¿Qué carpeta de fotos organizamos hoy? ¡Siempre a tu servicio!`,
    updateCongrats: (n, ver) => `¡Felicidades! PhotoOrganizerAI se ha actualizado a la versión ${ver}. ¡${n} te desea que disfrutes mucho esta nueva versión!`,
    start_inplace: '¡Entendido! Iniciando el escaneo inteligente ahora mismo.',
    start_copy: '¡Entendido! Escaneando y copiando las fotos organizadas.',
    start_move: '¡Entendido! Escaneando y moviendo tus fotos de forma segura.',
    start_trash: '¡Listo! Moviendo las fotos seleccionadas a la papelera de 30 días.',
    progress: (pct, sorted, eta) => `¡Actualización! ${pct}% completado, ${sorted} fotos clasificadas${eta ? ', aprox. ' + eta + ' restantes' : ''}.`,
    pause: 'Pausado con seguridad. Tu progreso quedó guardado.',
    stop: 'Escaneo detenido y punto de control guardado.',
    complete: (total, best, dup, blur, saved) => `¡100% completado! ${total} fotos analizadas: ${best} mejores, ${dup} duplicadas y ${blur} borrosas. ¡Ahorras hasta ${saved} de espacio! ¡Gracias!`,
    resumePrompt: (folder, done, total) => `Encontré un escaneo pendiente de "${folder}" (${done}/${total || '?'} fotos). ¿Continuamos donde lo dejaste?`,
    btnResumeNow: '▶ Reanudar',
    btnStartFresh: 'Descartar',
    listening: 'Escuchando... ¡haz tu pregunta! 🎙️',
    voiceUnsupported: 'Este navegador no admite voz. Escribe tu pregunta en la guía.',
    savedTitle: '💾 Espacio Ahorrado Estimado',
    savedSub: (b, d) => `Borrosas ${b} • Duplicadas ${d}`,
    trashSaved: (s) => `💾 Espacio adicional recuperable: ${s}`,
    groupingLbl: '🗂️ Agrupación por Fecha o Viaje (Subcarpetas)',
  },
  fr: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 Secrétaire IA (${n})`,
    toggleOn: '👩‍💼 Secrétaire : ON',
    toggleOff: '👩‍💼 Secrétaire : OFF',
    muteOn: '🔇 Voix : OFF',
    muteOff: '🔊 Voix : ON',
    settingsTitle: '👩‍💼 Nom et Voix de la Secrétaire IA',
    namePlaceholder: 'ex. Mina, Claire...',
    btnSaveName: '💾 Enregistrer',
    btnResetName: '↺ Réinitialiser',
    muteSettingLbl: '🔇 Couper la voix (garder l\'avatar et les bulles)',
    btnSpeechSettings: '⚙️ Paramètres vocaux (TTS)',
    btnRenameShort: '✏️ Renommer',
    renameInlineLbl: '✏️ Renommer votre Secrétaire IA :',
    renameSaved: (n) => `Enchantée ! Je m'appelle désormais « ${n} ». Toujours prête à vous aider !`,
    guideSearchWelcome: 'Bienvenue dans la recherche IA ! Que souhaitez-vous trouver ? Touchez la barre pour écrire ou parler.',
    trashMoved: (c, sz) => `${c} photo(s) déplacée(s) dans la corbeille, libérant ${sz} d'espace.`,
    deletedPerm: (c, sz) => `${c} fichier(s) supprimé(s) définitivement, libérant ${sz}.`,
    trashEmptied: (c, sz) => `Corbeille vidée : ${c} fichier(s) supprimé(s) définitivement${sz ? ', ' + sz + ' libérés' : ''}.`,
    restored: (c) => `${c} photo(s) restaurée(s) dans leur album d'origine.`,
    securityAlert: (detail) => `Alerte de sécurité ! Fichier de mise à jour non fiable ou SHA-256 invalide. Installation bloquée. ${detail || ''}`,
    tapForSound: '🔊 Touchez pour activer la voix',
    missingVoiceMsg: '⚠️ Pack vocal français absent (voix de secours utilisée). Touchez pour ouvrir les paramètres.',
    btnInstallVoice: '⚙️ Paramètres vocaux',
    welcome: (n) => `Bonjour ! ${n} est prête ! Quel dossier photo souhaitez-vous organiser aujourd'hui ? Toujours ravie de vous aider !`,
    updateCongrats: (n, ver) => `Félicitations ! PhotoOrganizerAI a bien été mis à jour vers la version ${ver} ! ${n} vous souhaite de bien profiter de cette nouvelle version !`,
    start_inplace: 'Compris ! Je lance l\'analyse intelligente tout de suite.',
    start_copy: 'Compris ! Analyse et copie des photos organisées en cours.',
    start_move: 'Compris ! Analyse et déplacement sécurisé des photos en cours.',
    start_trash: 'C\'est noté ! Déplacement vers la corbeille 30 jours.',
    progress: (pct, sorted, eta) => `Mise à jour : ${pct}% terminé, ${sorted} photos triées${eta ? ', environ ' + eta + ' restantes' : ''}.`,
    pause: 'Mise en pause effectuée. Votre progression est sauvegardée.',
    stop: 'Analyse arrêtée et point de reprise enregistré.',
    complete: (total, best, dup, blur, saved) => `Terminé à 100% ! ${total} photos analysées : ${best} meilleures, ${dup} doublons et ${blur} floues, économisant jusqu'à ${saved} ! Merci !`,
    resumePrompt: (folder, done, total) => `J'ai trouvé une analyse inachevée pour « ${folder} » (${done}/${total || '?'}). Voulez-vous reprendre ?`,
    btnResumeNow: '▶ Reprendre',
    btnStartFresh: 'Ignorer',
    listening: 'J\'écoute... posez votre question ! 🎙️',
    voiceUnsupported: 'La reconnaissance vocale n\'est pas disponible ici. Tapez votre question dans le guide.',
    savedTitle: '💾 Espace Économisé Estimé',
    savedSub: (b, d) => `Floues ${b} • Doublons ${d}`,
    trashSaved: (s) => `💾 Espace supplémentaire récupérable : ${s}`,
    groupingLbl: '🗂️ Regroupement par Date / Voyage (Sous-dossiers)',
  },
  de: {
    defaultName: 'Mina',
    nameTpl: (n) => `👩‍💼 KI-Assistentin (${n})`,
    toggleOn: '👩‍💼 Assistentin: AN',
    toggleOff: '👩‍💼 Assistentin: AUS',
    muteOn: '🔇 Stimme: AUS',
    muteOff: '🔊 Stimme: AN',
    settingsTitle: '👩‍💼 Name & Stimme der KI-Assistentin',
    namePlaceholder: 'z.B. Mina, Lena...',
    btnSaveName: '💾 Speichern',
    btnResetName: '↺ Zurücksetzen',
    muteSettingLbl: '🔇 Stimme stummschalten (Avatar & Text bleiben aktiv)',
    btnSpeechSettings: '⚙️ Spracheinstellungen (TTS)',
    btnRenameShort: '✏️ Umbenennen',
    renameInlineLbl: '✏️ Name deiner KI-Assistentin:',
    renameSaved: (n) => `Freut mich! Mein neuer Name ist „${n}“. Immer gern für dich da!`,
    guideSearchWelcome: 'Willkommen bei der KI-Suche! Wonach möchtest du suchen? Tippe in das Suchfeld oder nutze die Spracheingabe.',
    trashMoved: (c, sz) => `${c} Foto(s) in den Papierkorb verschoben, ${sz} Speicherplatz gespart!`,
    deletedPerm: (c, sz) => `${c} Datei(en) dauerhaft gelöscht, ${sz} Speicherplatz freigegeben!`,
    trashEmptied: (c, sz) => `Papierkorb geleert: ${c} Datei(en) dauerhaft gelöscht${sz ? ' (' + sz + ' frei)' : ''}!`,
    restored: (c) => `${c} Foto(s) erfolgreich im ursprünglichen Album wiederhergestellt!`,
    securityAlert: (detail) => `Sicherheitswarnung! Unsicheres Update-Paket oder SHA-256-Abweichung erkannt. Installation blockiert. ${detail || ''}`,
    tapForSound: '🔊 Tippen, um Begrüßung zu hören',
    missingVoiceMsg: '⚠️ Deutsches Sprachpaket fehlt (Ersatzstimme aktiv). Tippe für Spracheinstellungen.',
    btnInstallVoice: '⚙️ Spracheinstellungen',
    welcome: (n) => `Hallo! ${n} ist bereit! Welchen Fotoordner soll ${n} heute für dich ordnen? Immer gern zu Diensten!`,
    updateCongrats: (n, ver) => `Herzlichen Glückwunsch! PhotoOrganizerAI wurde erfolgreich auf Version ${ver} aktualisiert! ${n} wünscht dir viel Spaß mit der neuen Version!`,
    start_inplace: 'Verstanden! Ich starte sofort den intelligenten Scan.',
    start_copy: 'Verstanden! Scanne und kopiere die sortierten Fotos.',
    start_move: 'Verstanden! Scanne und verschiebe die Fotos sicher.',
    start_trash: 'Wird erledigt! Verschiebe die Auswahl in den 30-Tage-Papierkorb.',
    progress: (pct, sorted, eta) => `Fortschritt: ${pct}% fertig, ${sorted} Fotos sortiert${eta ? ', noch ca. ' + eta : ''}.`,
    pause: 'Sicher pausiert! Dein Fortschritt wurde gespeichert.',
    stop: 'Gestoppt und Fortschritt sicher gespeichert.',
    complete: (total, best, dup, blur, saved) => `100% fertig! ${total} Fotos geprüft: ${best} Beste, ${dup} Duplikate, ${blur} unscharf – bis zu ${saved} Speicherplatz gespart! Vielen Dank!`,
    resumePrompt: (folder, done, total) => `Ich habe einen unvollständigen Scan für „${folder}“ gefunden (${done}/${total || '?'}). Direkt fortsetzen?`,
    btnResumeNow: '▶ Fortsetzen',
    btnStartFresh: 'Verwerfen',
    listening: 'Ich höre zu... stell deine Frage! 🎙️',
    voiceUnsupported: 'Spracherkennung wird hier nicht unterstützt. Tippe deine Frage im Handbuch ein.',
    savedTitle: '💾 Geschätzter Speicherplatz gespart',
    savedSub: (b, d) => `Unscharf ${b} • Duplikate ${d}`,
    trashSaved: (s) => `💾 Zusätzlich freigebbar durch Unscharf/Duplikate: ${s}`,
    groupingLbl: '🗂️ Intelligente Reise- & Datums-Gruppierung',
  },
};

function getSecPack(lang) {
  const code = String(lang || currentLang || 'th').slice(0, 2).toLowerCase();
  return SEC_SCRIPTS[code] || SEC_SCRIPTS.en;
}

const TTS_PRE_SPEECH_DELAY_MS = 300;

window.AiSecretary = {
  enabled: localStorage.getItem('photoai_sec_enabled') !== '0',
  muted: localStorage.getItem('photoai_sec_muted') === '1',
  customName: (localStorage.getItem('photoai_sec_name') || '').trim(),
  _queue: [],
  _speaking: false,
  _pendingAutoplayText: null,
  _pendingAutoplayState: 'welcome',
  _autoplayUnlocked: false,
  _ttsWarmedUp: false,
  _preSpeechTimer: null,
  _startupSpoken: false,
  _dismissedVoiceBannerLangs: {},
  _lastVoiceFallback: false,
  _lastMilestone: 0,
  _lastProgressSpeakAt: 0,
  _promptedCheckpointKey: '',
  _bubbleTimer: null,

  isDefaultSecretaryName(name) {
    const t = String(name || '').trim();
    const low = t.toLowerCase();
    return !t || t === 'น้องแก้ว' || low === 'mina' || low === 'ai secretary';
  },

  getName(lang) {
    const activeLang = lang || currentLang;
    const raw = (this.customName || '').trim();
    if (raw && !this.isDefaultSecretaryName(raw)) {
      return raw;
    }
    const p = getSecPack(activeLang);
    return p.defaultName || (activeLang === 'th' ? 'น้องแก้ว' : 'Mina');
  },

  setCustomName(newName, silent) {
    const cleaned = String(newName || '').trim().slice(0, 28);
    this.customName = cleaned;
    if (cleaned) {
      localStorage.setItem('photoai_sec_name', cleaned);
    } else {
      localStorage.removeItem('photoai_sec_name');
    }
    this.syncUiLabels();
    if (!silent) {
      const p = getSecPack(currentLang);
      const activeName = this.getName(currentLang);
      this.speakNow(p.renameSaved ? p.renameSaved(activeName) : this.getWelcomeText(currentLang), 'welcome');
    }
  },

  resetCustomName() {
    this.setCustomName('', false);
  },

  getWelcomeText(lang) {
    const p = getSecPack(lang || currentLang);
    const nm = this.getName(lang || currentLang);
    return typeof p.welcome === 'function' ? p.welcome(nm) : String(p.welcome || '');
  },

  getUpdateCongratsText(lang, ver) {
    const p = getSecPack(lang || currentLang);
    const nm = this.getName(lang || currentLang);
    const v = ver || '__APP_VERSION__';
    if (typeof p.updateCongrats === 'function') return p.updateCongrats(nm, v);
    return `Congratulations! Updated to version ${v}!`;
  },

  _compareVersionStr(a, b) {
    const pa = String(a || '').replace(/^v/i, '').split('.').map(x => parseInt(x, 10) || 0);
    const pb = String(b || '').replace(/^v/i, '').split('.').map(x => parseInt(x, 10) || 0);
    const len = Math.max(pa.length, pb.length);
    for (let i = 0; i < len; i++) {
      const da = pa[i] || 0, db = pb[i] || 0;
      if (da !== db) return da - db;
    }
    return 0;
  },

  _detectPostUpdateLaunch() {
    const curVer = '__APP_VERSION__';
    const prevLocal = (localStorage.getItem('photoai_last_installed_ver') || '').trim();
    const isUpdated = !!(prevLocal && this._compareVersionStr(curVer, prevLocal) > 0);
    if (prevLocal !== curVer) {
      localStorage.setItem('photoai_last_installed_ver', curVer);
      try {
        const ackHdrs = { 'Content-Type': 'application/json' };
        if (typeof savedSessionToken !== 'undefined' && savedSessionToken) ackHdrs['X-Session-Token'] = savedSessionToken;
        fetch('/api/update/ack-version', {
          method: 'POST',
          headers: ackHdrs,
          body: JSON.stringify({ version_name: curVer }),
        }).catch(() => {});
      } catch (e) {}
    }
    return isUpdated ? curVer : '';
  },

  setMuted(isMuted, silent) {
    this.muted = !!isMuted;
    localStorage.setItem('photoai_sec_muted', this.muted ? '1' : '0');
    if (this.muted) {
      this._pendingAutoplayText = null;
      this._stopAudioOnly();
    }
    this.syncUiLabels();
    if (!silent && !this.muted && this.enabled) {
      this.warmUpTts();
    }
  },

  toggleMute() {
    this.setMuted(!this.muted);
  },

  ensureVisible() {
    const w = document.getElementById('aiSecWidget');
    if (!w) return;
    w.classList.toggle('sec-hidden', !this.enabled);
    if (this.enabled) {
      w.style.display = 'flex';
      w.style.visibility = 'visible';
    }
  },

  warmUpTts() {
    try {
      if (window.speechSynthesis && typeof window.speechSynthesis.getVoices === 'function') {
        window.speechSynthesis.getVoices();
      }
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        if (!this._audioCtx) this._audioCtx = new AC();
        if (this._audioCtx.state === 'suspended') {
          this._audioCtx.resume().catch(() => {});
        }
        const buf = this._audioCtx.createBuffer(1, 1, 22050);
        const src = this._audioCtx.createBufferSource();
        src.buffer = buf;
        src.connect(this._audioCtx.destination);
        src.start(0);
      }
      this._ttsWarmedUp = true;
    } catch (e) {}
  },

  prepareSpeechText(text) {
    const clean = String(text || '').trim();
    if (!clean) return '';
    // Subtle leading space padding helps desktop/mobile TTS synthesizers avoid clipping the first syllable
    return '  ' + clean;
  },

  init() {
    this.syncUiLabels();
    this.ensureVisible();
    this.initDraggable();
    this.restorePosition();
    this.warmUpTts();
    this._justUpdatedTo = this._detectPostUpdateLaunch();

    const triggerStartupGreeting = () => {
      if (this._startupSpoken || !this.enabled) return;
      this._startupSpoken = true;
      if (this._justUpdatedTo) {
        const msg = this.getUpdateCongratsText(currentLang, this._justUpdatedTo);
        this.speakNow(msg, 'celebrate', { isWelcome: true });
      } else {
        this.welcome();
      }
      setTimeout(() => this.checkVoicePack(currentLang), 650);
    };

    // Immediately show smiling/waving avatar & welcome (or post-update congrats) text bubble on screen at app launch
    if (this.enabled) {
      if (this._justUpdatedTo) {
        this.setState('celebrate');
        this.showBubble(this.getUpdateCongratsText(currentLang, this._justUpdatedTo), '', 18000);
      } else {
        this.setState('welcome');
        this.showBubble(this.getWelcomeText(currentLang), '', 15000);
      }
    }

    if (window.speechSynthesis && window.speechSynthesis.onvoiceschanged !== undefined) {
      window.speechSynthesis.onvoiceschanged = () => {
        if (this.enabled && !this._startupSpoken) {
          triggerStartupGreeting();
        } else {
          this.checkVoicePack(currentLang);
        }
      };
    }
    setTimeout(() => {
      if (this.enabled && !this._startupSpoken) {
        triggerStartupGreeting();
      }
    }, 350);

    const unlock = () => {
      this._autoplayUnlocked = true;
      this.warmUpTts();
      if (this._pendingAutoplayText && this.enabled && !this.muted) {
        const pending = this._pendingAutoplayText;
        const st = this._pendingAutoplayState || 'welcome';
        this._pendingAutoplayText = null;
        this.speakNow(pending, st, { userTriggeredReply: true });
      }
      if (!this._pendingAutoplayText) {
        document.removeEventListener('pointerdown', unlock);
        document.removeEventListener('click', unlock);
        document.removeEventListener('touchstart', unlock);
        document.removeEventListener('keydown', unlock);
      }
    };
    document.addEventListener('pointerdown', unlock, { passive: true });
    document.addEventListener('click', unlock, { passive: true });
    document.addEventListener('touchstart', unlock, { passive: true });
    document.addEventListener('keydown', unlock, { passive: true });

    if (this.enabled) {
      const hasNativeAndroid = !!(window.AndroidBridge && typeof window.AndroidBridge.speakText === 'function');
      const voicesReady = !!(window.speechSynthesis && (window.speechSynthesis.getVoices() || []).length > 0);
      setTimeout(triggerStartupGreeting, (hasNativeAndroid || voicesReady) ? 180 : 420);
    }
  },

  syncUiLabels() {
    const p = getSecPack(currentLang);
    const nm = this.getName(currentLang);
    const btn = document.getElementById('btnSecToggle');
    if (btn) {
      btn.textContent = this.enabled ? p.toggleOn : p.toggleOff;
      btn.style.color = this.enabled ? '#6ee7b7' : 'var(--muted)';
    }
    const muteTop = document.getElementById('btnSecMuteTop');
    if (muteTop) {
      muteTop.textContent = this.muted ? p.muteOn : p.muteOff;
      muteTop.style.color = this.muted ? '#fca5a5' : '#93c5fd';
      muteTop.style.borderColor = this.muted ? 'rgba(248,113,113,0.55)' : 'rgba(96,165,250,0.45)';
    }
    const muteBubble = document.getElementById('btnSecMuteBubble');
    if (muteBubble) {
      muteBubble.textContent = this.muted ? '🔇' : '🔊';
      muteBubble.title = this.muted ? p.muteOn : p.muteOff;
    }
    const muteFab = document.getElementById('btnSecMuteFab');
    if (muteFab) {
      muteFab.textContent = this.muted ? '🔇' : '🔊';
      muteFab.classList.toggle('is-muted', this.muted);
      muteFab.title = this.muted ? p.muteOn : p.muteOff;
    }
    const chkMute = document.getElementById('chkSecVoiceMute');
    if (chkMute) chkMute.checked = this.muted;
    const nmEl = document.getElementById('aiSecName');
    if (nmEl) nmEl.textContent = typeof p.nameTpl === 'function' ? p.nameTpl(nm) : `👩‍💼 ${nm}`;
    const btnRen = document.getElementById('btnSecRename');
    if (btnRen && p.btnRenameShort) btnRen.textContent = p.btnRenameShort;
    const setTitle = document.getElementById('lblSecSettingsTitle');
    if (setTitle && p.settingsTitle) setTitle.textContent = p.settingsTitle;
    const inpSet = document.getElementById('secCustomNameInput');
    if (inpSet) {
      inpSet.placeholder = p.namePlaceholder || nm;
      if (document.activeElement !== inpSet) {
        inpSet.value = this.isDefaultSecretaryName(this.customName) ? nm : this.customName;
      }
    }
    const inpInline = document.getElementById('secInlineNameInput');
    if (inpInline) {
      inpInline.placeholder = nm;
      if (document.activeElement !== inpInline) {
        inpInline.value = this.isDefaultSecretaryName(this.customName) ? nm : this.customName;
      }
    }
    const inlineLbl = document.getElementById('secInlineRenameLbl');
    if (inlineLbl && p.renameInlineLbl) inlineLbl.textContent = p.renameInlineLbl;
    const btnSave = document.getElementById('btnSaveSecName');
    if (btnSave && p.btnSaveName) btnSave.textContent = p.btnSaveName;
    const btnReset = document.getElementById('btnResetSecName');
    if (btnReset && p.btnResetName) btnReset.textContent = p.btnResetName;
    const lblMuteSet = document.getElementById('lblSecMuteSetting');
    if (lblMuteSet && p.muteSettingLbl) lblMuteSet.textContent = p.muteSettingLbl;
    const btnSp = document.getElementById('btnOpenSpeechSettings');
    if (btnSp && p.btnSpeechSettings) btnSp.textContent = p.btnSpeechSettings;
    const btnTts = document.getElementById('btnTtsInstallPack');
    if (btnTts && p.btnInstallVoice) btnTts.textContent = p.btnInstallVoice;
    const stTitle = document.getElementById('lblStorageSavedTitle');
    if (stTitle) stTitle.textContent = p.savedTitle;
    const grpLbl = document.getElementById('lblExportGrouping');
    if (grpLbl) grpLbl.textContent = p.groupingLbl;
  },

  _applyEnabledClass() {
    this.ensureVisible();
  },

  setEnabled(on) {
    this.enabled = !!on;
    localStorage.setItem('photoai_sec_enabled', this.enabled ? '1' : '0');
    this.syncUiLabels();
    this.ensureVisible();
    if (!this.enabled) {
      this.stopSpeech();
      this.hideBubble();
      this.dismissVoiceBanner();
    } else {
      this.welcome();
    }
  },

  toggleInlineRename() {
    const wrap = document.getElementById('secInlineRenameWrap');
    if (!wrap) return;
    const opening = !wrap.classList.contains('open');
    wrap.classList.toggle('open', opening);
    if (opening) {
      const inp = document.getElementById('secInlineNameInput');
      if (inp) {
        inp.value = this.customName || '';
        setTimeout(() => inp.focus(), 40);
      }
    }
  },

  saveInlineRename() {
    const inp = document.getElementById('secInlineNameInput');
    if (!inp) return;
    const wrap = document.getElementById('secInlineRenameWrap');
    if (wrap) wrap.classList.remove('open');
    this.setCustomName(inp.value, false);
  },

  setState(stateName) {
    const w = document.getElementById('aiSecWidget');
    if (!w) return;
    w.classList.remove('sec-idle', 'sec-welcome', 'sec-speaking', 'sec-celebrate');
    w.classList.add('sec-' + (stateName || 'idle'));
  },

  showBubble(text, actionsHtml, autoHideMs) {
    const b = document.getElementById('aiSecBubble');
    const t = document.getElementById('aiSecText');
    const a = document.getElementById('aiSecActions');
    if (!b || !t) return;
    t.textContent = text || '';
    if (a) a.innerHTML = actionsHtml || '';
    b.classList.add('show');
    if (this._bubbleTimer) { clearTimeout(this._bubbleTimer); this._bubbleTimer = null; }
    if (autoHideMs && autoHideMs > 0) {
      this._bubbleTimer = setTimeout(() => {
        if (!this._speaking) {
          this.hideBubble();
          this.setState('idle');
        }
      }, autoHideMs);
    }
  },

  hideBubble() {
    const b = document.getElementById('aiSecBubble');
    if (b) b.classList.remove('show');
    const wrap = document.getElementById('secInlineRenameWrap');
    if (wrap) wrap.classList.remove('open');
  },

  checkVoicePack(langCode) {
    if (!this.enabled) return true;
    const shortLang = String(langCode || currentLang || 'th').slice(0, 2).toLowerCase();
    const locale = SEC_LOCALE_MAP[shortLang] || 'en-US';
    const banner = document.getElementById('ttsVoiceBanner');
    const txt = document.getElementById('ttsVoiceBannerText');
    if (!banner || !txt) return true;
    if (this._dismissedVoiceBannerLangs[shortLang]) {
      banner.classList.remove('show');
      return true;
    }

    let missing = false;
    if (window.AndroidBridge && typeof window.AndroidBridge.isTtsLanguageAvailable === 'function') {
      try {
        const ready = (typeof window.AndroidBridge.isTtsReady === 'function') ? window.AndroidBridge.isTtsReady() : true;
        if (ready && !window.AndroidBridge.isTtsLanguageAvailable(locale)) {
          missing = true;
        }
      } catch (e) {}
    } else if (window.speechSynthesis && typeof window.speechSynthesis.getVoices === 'function') {
      const voices = window.speechSynthesis.getVoices() || [];
      if (voices.length > 0) {
        const hasMatch = voices.some(v => (v.lang || '').toLowerCase().startsWith(shortLang));
        if (!hasMatch) missing = true;
      }
    }

    if (missing) {
      const p = getSecPack(shortLang);
      txt.textContent = p.missingVoiceMsg || 'TTS voice pack for this language is not installed (using fallback voice).';
      banner.classList.add('show');
      return false;
    }
    banner.classList.remove('show');
    return true;
  },

  dismissVoiceBanner() {
    const shortLang = String(currentLang || 'th').slice(0, 2).toLowerCase();
    this._dismissedVoiceBannerLangs[shortLang] = true;
    const banner = document.getElementById('ttsVoiceBanner');
    if (banner) banner.classList.remove('show');
  },

  async openSpeechSettings() {
    if (window.AndroidBridge && typeof window.AndroidBridge.openTtsSettings === 'function') {
      try {
        window.AndroidBridge.openTtsSettings();
        return;
      } catch (e) {}
    }
    try {
      const r = await api('/api/native/open-speech-settings', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' });
      if (r && r.ok) {
        toast('⚙️ Opened Windows Speech Settings (ms-settings:speech)');
        return;
      }
    } catch (e) {}
    toast('⚙️ Open OS Speech / TTS Settings to install language voice packs');
  },

  getVoiceProfile(langCode) {
    const shortLang = String(langCode || currentLang || 'th').slice(0, 2).toLowerCase();
    return SEC_YOUNG_FEMALE_PROFILES[shortLang] || SEC_YOUNG_FEMALE_PROFILES.en;
  },

  pickVoiceByGender(langCode, gender) {
    if (!window.speechSynthesis) return null;
    const voices = window.speechSynthesis.getVoices() || [];
    if (!voices.length) return null;
    const g = String(gender || localStorage.getItem('poai_tts_gender') || window._secVoiceGender || 'female').toLowerCase() === 'male' ? 'male' : 'female';
    if (g === 'female') return this.pickFemaleVoice(langCode);
    const shortLang = String(langCode || 'th').slice(0, 2).toLowerCase();
    const matching = voices.filter(v => (v.lang || '').toLowerCase().startsWith(shortLang));
    let pool = matching;
    this._lastVoiceFallback = false;
    if (!pool.length) {
      this._lastVoiceFallback = true;
      const enVoices = voices.filter(v => (v.lang || '').toLowerCase().startsWith('en'));
      pool = enVoices.length ? enVoices : voices;
    }
    const maleRe = /(นิวัฒน์|niwat|pattara|\bmale\b|\bman\b|david|mark|guy|christopher|roger|steffan|yunxi|yunjian|keita|daichi|injoon|alvaro|jorge|henri|paul|conrad|stefan)/i;
    const femRe = /(เปรมวดี|premwadee|achara|female|woman|zira|aria|jenny|ava|emma|sonia|sara|kanya|narisa|xiaoxiao|nanami|sunhi|elvira|denise|katja)/i;
    let best = pool[0];
    let bestScore = -999;
    pool.forEach(v => {
      const nl = (v.name || '').toLowerCase();
      let sc = 0;
      if ((v.lang || '').toLowerCase() === (SEC_LOCALE_MAP[shortLang] || '').toLowerCase()) sc += 5;
      if (maleRe.test(nl)) sc += 24;
      if (femRe.test(nl)) sc -= 30;
      if (nl.includes('natural') || nl.includes('neural') || nl.includes('online')) sc += 10;
      else if (nl.includes('google')) sc += 5;
      if (sc > bestScore) { bestScore = sc; best = v; }
    });
    return best;
  },

  pickFemaleVoice(langCode) {
    if (!window.speechSynthesis) return null;
    const voices = window.speechSynthesis.getVoices() || [];
    if (!voices.length) return null;
    const shortLang = String(langCode || 'th').slice(0, 2).toLowerCase();
    const prof = this.getVoiceProfile(shortLang);
    const prefList = (prof && prof.preferred) ? prof.preferred : [];
    const matching = voices.filter(v => (v.lang || '').toLowerCase().startsWith(shortLang));
    let pool = matching;
    this._lastVoiceFallback = false;
    if (!pool.length) {
      // TTS Fallback: prefer English young female voice or any available voice instead of silent failure
      this._lastVoiceFallback = true;
      const enVoices = voices.filter(v => (v.lang || '').toLowerCase().startsWith('en'));
      pool = enVoices.length ? enVoices : voices;
    }
    let best = pool[0];
    let bestScore = -999;
    pool.forEach(v => {
      const nl = (v.name || '').toLowerCase();
      let sc = 0;
      if ((v.lang || '').toLowerCase() === (SEC_LOCALE_MAP[shortLang] || '').toLowerCase()) sc += 5;
      // Priority score for 25-30yo bright natural female voices (earlier in preferred list = higher score)
      for (let i = 0; i < prefList.length; i++) {
        if (nl.includes(prefList[i])) {
          sc += (24 - Math.min(i * 2, 14));
          break;
        }
      }
      if (SEC_FEMALE_VOICE_HINTS.some(h => nl.includes(h))) sc += 10;
      if (SEC_MALE_AVOID.some(m => nl.includes(m))) sc -= 25;
      if (nl.includes('natural') || nl.includes('neural') || nl.includes('online')) sc += 10;
      else if (nl.includes('google')) sc += 5;
      // Slightly deprioritize older robotic SAPI5 voices like Zira/Hedda/Hortense when Neural voices exist
      if (nl.includes('zira') || nl.includes('hedda') || nl.includes('hortense')) sc -= 4;
      if (sc > bestScore) { bestScore = sc; best = v; }
    });
    return best;
  },

  _stopAudioOnly() {
    if (this._preSpeechTimer) { clearTimeout(this._preSpeechTimer); this._preSpeechTimer = null; }
    try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (e) {}
    try { if (window.AndroidBridge && window.AndroidBridge.stopSpeaking) window.AndroidBridge.stopSpeaking(); } catch (e) {}
  },

  stopSpeech() {
    this._queue = [];
    this._speaking = false;
    this._stopAudioOnly();
    this.setState('idle');
  },

  enqueue(text, stateName, opts) {
    if (!this.enabled || !text) return;
    this._queue.push({ text: String(text), state: stateName || 'speaking', opts: opts || {} });
    if (!this._speaking) this._drainQueue();
  },

  speakNow(text, stateName, opts) {
    if (!this.enabled || !text) return;
    this._queue = [];
    this._speaking = false;
    this._stopAudioOnly();
    this.enqueue(text, stateName, opts);
  },

  _drainQueue() {
    if (!this._queue.length || !this.enabled) {
      this._speaking = false;
      setTimeout(() => { if (!this._speaking) this.setState('idle'); }, 1800);
      return;
    }
    const item = this._queue.shift();
    this._speaking = true;
    this.setState(item.state || 'speaking');
    this.showBubble(item.text, item.opts.actionsHtml || '', item.opts.keepOpen ? 0 : 12000);

    const locale = SEC_LOCALE_MAP[String(currentLang || 'th').slice(0, 2).toLowerCase()] || 'en-US';
    const doneCb = () => {
      this._speaking = false;
      if (item.state === 'celebrate') {
        setTimeout(() => { if (!this._speaking) { this.setState('idle'); } }, 2800);
      }
      this._drainQueue();
    };

    // If user muted voice, still animate character & display speech bubble without audio!
    if (this.muted) {
      const estMuteMs = Math.max(2200, Math.min(8000, item.text.length * 55));
      setTimeout(doneCb, estMuteMs);
      return;
    }

    const voiceProf = this.getVoiceProfile(currentLang);
    const activeGender = String(localStorage.getItem('poai_tts_gender') || window._secVoiceGender || 'female').toLowerCase() === 'male' ? 'male' : 'female';
    const vPitch = activeGender === 'male' ? 0.90 : ((voiceProf && voiceProf.pitch) ? voiceProf.pitch : 1.08);
    const vRate = (voiceProf && voiceProf.rate) ? voiceProf.rate : 1.04;

    // Native Android TTS Bridge (guarantees locale-aware speech + 300ms pre-padding inside Android WebView)
    if (window.AndroidBridge && typeof window.AndroidBridge.speakText === 'function') {
      try {
        window.AndroidBridge.speakText(item.text, locale, vPitch, vRate);
        const estMs = Math.max(2600, Math.min(12500, item.text.length * 75 + TTS_PRE_SPEECH_DELAY_MS));
        setTimeout(doneCb, estMs);
        return;
      } catch (e) {}
    }

    if (!window.speechSynthesis || typeof SpeechSynthesisUtterance === 'undefined') {
      setTimeout(doneCb, 3500);
      return;
    }

    this.warmUpTts();
    const paddedText = this.prepareSpeechText(item.text);
    const utt = new SpeechSynthesisUtterance(paddedText);
    utt.lang = locale;
    utt.pitch = vPitch;
    utt.rate = vRate;
    const voice = this.pickVoiceByGender(currentLang, activeGender);
    if (voice) {
      utt.voice = voice;
      if (this._lastVoiceFallback && voice.lang) {
        utt.lang = voice.lang;
      }
    }

    let started = false;
    let finished = false;
    const safeDone = () => {
      if (finished) return;
      finished = true;
      doneCb();
    };
    const isDesktopAppMode = () => {
      try {
        if (window.location.search.includes('desktop=1')) return true;
        if (typeof lastStatus === 'object' && lastStatus && lastStatus.desktop_mode) return true;
        return (location.hostname === '127.0.0.1' || location.hostname === 'localhost') && !('ontouchstart' in window);
      } catch (e) { return false; }
    };
    const markPendingAutoplay = () => {
      if (started || this._autoplayUnlocked || this.muted) return;
      this._pendingAutoplayText = item.text;
      this._pendingAutoplayState = item.state || 'welcome';
      if (item.opts.isWelcome) {
        if (isDesktopAppMode()) {
          this.showBubble(item.text, '', 0);
        } else {
          const p = getSecPack(currentLang);
          const btnHtml = `<button type="button" class="btn btn-primary" style="padding:5px 10px;font-size:0.73rem;" onclick="AiSecretary.playPendingGreeting()">${p.tapForSound || '🔊 Tap for voice'}</button>`;
          this.showBubble(item.text, btnHtml, 0);
        }
      }
    };

    utt.onstart = () => {
      started = true;
      this._autoplayUnlocked = true;
      if (this._pendingAutoplayText === item.text) this._pendingAutoplayText = null;
    };
    utt.onend = safeDone;
    utt.onerror = () => {
      if (!started && item.opts.isWelcome && !this._autoplayUnlocked) {
        markPendingAutoplay();
      }
      safeDone();
    };

    // Pre-speech warm-up delay (~300ms) prevents OS TTS engines from clipping the first word
    if (this._preSpeechTimer) clearTimeout(this._preSpeechTimer);
    this._preSpeechTimer = setTimeout(() => {
      this._preSpeechTimer = null;
      if (!this.enabled || this.muted) { safeDone(); return; }
      try {
        window.speechSynthesis.speak(utt);
        if (item.opts.isWelcome && !this._autoplayUnlocked) {
          setTimeout(() => {
            if (!started && !this._autoplayUnlocked && !(window.speechSynthesis && window.speechSynthesis.speaking)) {
              markPendingAutoplay();
            }
          }, 1500);
        }
      } catch (e) {
        if (item.opts.isWelcome) markPendingAutoplay();
        safeDone();
      }
    }, TTS_PRE_SPEECH_DELAY_MS);
  },

  playPendingGreeting() {
    this._autoplayUnlocked = true;
    const txt = this._pendingAutoplayText || this.getWelcomeText(currentLang);
    const st = this._pendingAutoplayState || 'welcome';
    this._pendingAutoplayText = null;
    if (this.muted) this.setMuted(false, true);
    this.speakNow(txt, st);
  },

  welcome() {
    this.speakNow(this.getWelcomeText(currentLang), 'welcome', { isWelcome: true, autoHideMs: 4200 });
  },

  resetSession() {
    this._startupSpoken = false;
    this._pendingAutoplayText = null;
    try { _topSearchSession = 'top_' + Date.now(); } catch (e) {}
    if (this.enabled && !this.muted) {
      this._startupSpoken = true;
      this.welcome();
    }
  },

  clampAndApplyPosition(left, top, persist) {
    const w = document.getElementById('aiSecWidget');
    if (!w || typeof w.getBoundingClientRect !== 'function') return;
    const dock = typeof w.querySelector === 'function' ? w.querySelector('.sec-avatar-dock') : null;
    const rect = (dock || w).getBoundingClientRect();
    const wRect = w.getBoundingClientRect();
    const boxW = Math.max(rect.width || 74, wRect.width || 74);
    const boxH = Math.max(rect.height || 74, 74);
    const pad = 8;
    const maxLeft = Math.max(pad, window.innerWidth - boxW - pad);
    const maxTop = Math.max(pad, window.innerHeight - boxH - pad);
    const clampedLeft = Math.round(Math.max(pad, Math.min(Number(left) || 0, maxLeft)));
    const clampedTop = Math.round(Math.max(pad, Math.min(Number(top) || 0, maxTop)));
    w.style.left = clampedLeft + 'px';
    w.style.top = clampedTop + 'px';
    w.style.right = 'auto';
    w.style.bottom = 'auto';
    w.classList.toggle('sec-align-left', (clampedLeft + boxW / 2) < (window.innerWidth / 2));
    w.classList.toggle('sec-dock-bottom', clampedTop > (window.innerHeight * 0.58));
    if (persist) {
      try {
        localStorage.setItem('photoai_sec_pos', JSON.stringify({ left: clampedLeft, top: clampedTop }));
      } catch (e) {}
    }
  },

  restorePosition() {
    try {
      const raw = localStorage.getItem('photoai_sec_pos') || localStorage.getItem('poai_secretary_pos');
      if (!raw) return;
      const pos = JSON.parse(raw);
      if (pos && typeof pos.left === 'number' && typeof pos.top === 'number') {
        this.clampAndApplyPosition(pos.left, pos.top, false);
      }
    } catch (e) {}
  },

  initDraggable() {
    const w = document.getElementById('aiSecWidget');
    if (!w || w._dragInitialized || typeof w.querySelector !== 'function') return;
    const dock = w.querySelector('.sec-avatar-dock');
    if (!dock || typeof dock.addEventListener !== 'function') return;
    w._dragInitialized = true;

    let dragging = false;
    let moved = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;

    dock.addEventListener('pointerdown', (ev) => {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      dragging = true;
      moved = false;
      startX = ev.clientX;
      startY = ev.clientY;
      const rect = w.getBoundingClientRect();
      origLeft = rect.left;
      origTop = rect.top;
    });

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('pointermove', (ev) => {
        if (!dragging) return;
        const dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (!moved && (dx * dx + dy * dy) > 36) {
          moved = true;
          w.classList.add('sec-dragging');
        }
        if (moved) {
          ev.preventDefault();
          this.clampAndApplyPosition(origLeft + dx, origTop + dy, false);
        }
      }, { passive: false });

      const finishDrag = () => {
        if (!dragging) return;
        dragging = false;
        w.classList.remove('sec-dragging');
        if (moved) {
          this._justDraggedAt = Date.now();
          const rect = w.getBoundingClientRect();
          this.clampAndApplyPosition(rect.left, rect.top, true);
        }
      };
      window.addEventListener('pointerup', finishDrag);
      window.addEventListener('pointercancel', finishDrag);
      window.addEventListener('resize', () => {
        if (w.style.left && w.style.top) {
          this.clampAndApplyPosition(parseFloat(w.style.left), parseFloat(w.style.top), false);
        }
      });
    }
  },

  onAvatarClick() {
    if (!this.enabled) return;
    if (this._justDraggedAt && (Date.now() - this._justDraggedAt) < 300) return;
    const b = document.getElementById('aiSecBubble');
    if (b && b.classList.contains('show')) {
      this.hideBubble();
      this.setState('idle');
    } else {
      this.welcome();
    }
  },

  announceCommandStart(mode) {
    const p = getSecPack(currentLang);
    this._lastMilestone = 0;
    this._lastProgressSpeakAt = Date.now();
    const key = mode === 'copy' ? 'start_copy' : (mode === 'move' ? 'start_move' : (mode === 'trash' ? 'start_trash' : 'start_inplace'));
    this.speakNow(p[key] || p.start_inplace, 'speaking');
  },

  announcePause() {
    this.speakNow(getSecPack(currentLang).pause, 'speaking');
  },

  announceStop() {
    this.speakNow(getSecPack(currentLang).stop, 'speaking');
  },

  announceTrashMoved(count, sizeStr) {
    if (!this.enabled) return;
    this.ensureVisible();
    const p = getSecPack(currentLang);
    const msg = typeof p.trashMoved === 'function' ? p.trashMoved(count, sizeStr || '0 B') : '';
    if (msg) this.speakNow(msg, 'celebrate');
  },

  announceDeletedPerm(count, sizeStr) {
    if (!this.enabled) return;
    this.ensureVisible();
    const p = getSecPack(currentLang);
    const msg = typeof p.deletedPerm === 'function' ? p.deletedPerm(count, sizeStr || '0 B') : '';
    if (msg) this.speakNow(msg, 'celebrate');
  },

  announceTrashEmptied(count, sizeStr) {
    if (!this.enabled) return;
    this.ensureVisible();
    const p = getSecPack(currentLang);
    const msg = typeof p.trashEmptied === 'function' ? p.trashEmptied(count, sizeStr || '') : '';
    if (msg) this.speakNow(msg, 'celebrate');
  },

  announceRestored(count) {
    if (!this.enabled) return;
    this.ensureVisible();
    const p = getSecPack(currentLang);
    const msg = typeof p.restored === 'function' ? p.restored(count) : '';
    if (msg) this.speakNow(msg, 'celebrate');
  },

  announceSecurityAlert(detail) {
    this.ensureVisible();
    const p = getSecPack(currentLang);
    const msg = typeof p.securityAlert === 'function' ? p.securityAlert(detail || '') : String(detail || 'Security Alert');
    if (this.enabled) {
      this.speakNow(msg, 'speaking', { keepOpen: true });
    } else {
      this.showBubble(msg, '', 0);
    }
  },

  onStatusPoll(s, prevRunState) {
    if (!this.enabled || !s) return;
    const p = getSecPack(currentLang);

    // 1. Smart Resume startup prompt if unfinished checkpoint exists on disk
    if (s.run_state === 'idle' && s.unfinished_checkpoint && s.unfinished_checkpoint.input_dir) {
      const cp = s.unfinished_checkpoint;
      const cpKey = cp.input_dir + '|' + (cp.updated_at || '');
      if (this._promptedCheckpointKey !== cpKey) {
        this._promptedCheckpointKey = cpKey;
        const folderName = cp.input_dir.split(/[\\/]/).filter(Boolean).pop() || cp.input_dir;
        const msg = p.resumePrompt(folderName, cp.processed_files || cp.cached_count || 0, cp.total_files || 0);
        const safeDir = cp.input_dir.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
        const acts = `<button type="button" class="btn btn-green" style="padding:5px 10px;font-size:0.74rem;" onclick="resumeUnfinishedCheckpoint('${safeDir}')">${p.btnResumeNow}</button>`
          + `<button type="button" class="btn btn-soft" style="padding:5px 10px;font-size:0.74rem;" onclick="dismissUnfinishedCheckpoint('${safeDir}')">${p.btnStartFresh}</button>`;
        if (!this._startupSpoken) {
          this._startupSpoken = true;
          this.speakNow(this.getWelcomeText(currentLang), 'welcome', { isWelcome: true, autoHideMs: 4200 });
        }
        this.enqueue(msg, 'welcome', { actionsHtml: acts, keepOpen: true });
      }
    }

    // 2. Progress reporting every 25% (25/50/75) OR every 2.5 minutes (150s)
    if (s.run_state === 'running') {
      const pct = Math.round((s.progress || 0) * 100);
      const c = s.counts || {};
      const sorted = (c.best || 0) + (c.set || 0) + (c.dup || 0) + (c.blurry || 0);
      const eta = (s.telemetry && s.telemetry.remaining_human) ? s.telemetry.remaining_human : '';
      const milestone = pct >= 75 ? 75 : (pct >= 50 ? 50 : (pct >= 25 ? 25 : 0));
      const elapsedSinceLast = Date.now() - (this._lastProgressSpeakAt || 0);
      if ((milestone > this._lastMilestone && milestone < 100) || (pct > 5 && pct < 98 && elapsedSinceLast >= 150000)) {
        if (milestone > this._lastMilestone) this._lastMilestone = milestone;
        this._lastProgressSpeakAt = Date.now();
        this.enqueue(p.progress(pct, sorted, eta), 'speaking');
      }
    }

    // 3. Celebrate at 100% completion with Storage Saved summary
    if (prevRunState === 'running' && s.run_state === 'idle' && !s.last_error && (s.progress || 0) >= 0.99) {
      const c = s.counts || {};
      const total = (c.best || 0) + (c.set || 0) + (c.dup || 0) + (c.blurry || 0);
      const savedHuman = (s.storage_saved && s.storage_saved.total_human) ? s.storage_saved.total_human : '0 B';
      this.speakNow(p.complete(total, c.best || 0, c.dup || 0, c.blurry || 0, savedHuman), 'celebrate');
    }
  },

  respondToGuideResult(res, inpEl) {
    if (!res) return;
    const speech = res.secretary_speech || res.answer || '';
    if (!speech) return;
    let acts = '';
    if (res.response_case === 'no_exact_match' && res.closest_topic && res.closest_topic.title) {
      const safeQ = String(res.closest_topic.query || res.closest_topic.title).replace(/'/g, "\\'");
      acts = `<button type="button" class="btn btn-amber" style="padding:5px 10px;font-size:0.73rem;" onclick="askGuideTopic('${safeQ}')">💡 ${res.closest_topic.title}</button>`;
    }
    this.speakNow(speech, res.response_case === 'match_found' ? 'speaking' : 'welcome', { actionsHtml: acts });
  },
};

function toggleAiSecretary() {
  AiSecretary.setEnabled(!AiSecretary.enabled);
}

function toggleAiSecretaryMute() {
  AiSecretary.toggleMute();
}

function saveSecretaryNameFromSettings() {
  const inp = document.getElementById('secCustomNameInput');
  if (!inp) return;
  AiSecretary.setCustomName(inp.value, false);
}

function resetSecretaryNameFromSettings() {
  AiSecretary.resetCustomName();
}

function askGuideTopic(topicQuery) {
  const inp = document.getElementById('guideSearchInput');
  if (inp) inp.value = topicQuery;
  openUserGuide();
  openFloatingGuideSearch({ preserveQuery: true });
  runGuideAiSearch({ fromVoice: true });
}

async function resumeUnfinishedCheckpoint(inputDir) {
  const inp = document.getElementById('inputDir');
  if (inp && inputDir) inp.value = inputDir;
  AiSecretary.hideBubble();
  await checkFolderResume();
  await startScan();
}

async function dismissUnfinishedCheckpoint(inputDir) {
  AiSecretary.hideBubble();
  AiSecretary.setState('idle');
  try {
    await api('/api/resume/dismiss', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ input_dir: inputDir })
    });
  } catch (e) {}
}

// Storage Saved Estimator UI updater
function updateStorageSavedUi(est) {
  if (!est) return;
  const p = getSecPack(currentLang);
  const totEl = document.getElementById('storageSavedTotal');
  const subEl = document.getElementById('storageSavedBreakdown');
  const trEl = document.getElementById('trashStorageSavedHint');
  if (totEl) totEl.textContent = est.total_human || '0 B';
  if (subEl) subEl.textContent = p.savedSub(est.blurry_human || '0 B', est.duplicate_human || '0 B');
  if (trEl) trEl.textContent = p.trashSaved(est.total_human || '0 B');
}

// 2-Way Voice Ask: origin 'top' | 'secretary' | 'guide'. Waits for the user to finish speaking
// (750ms silence settle) before searching / answering, so the Secretary never talks over the user.
let _activeRecognition = null;
let _voiceOrigin = 'guide';
let _voiceSettleTimer = null;
let _voiceSafetyTimer = null;
function _setMicListeningUi(on) {
  ['btnGuideVoiceAsk', 'btnSecMic', 'btnTopSearchMic'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('mic-listening', !!on);
  });
}

function _voiceInputEl(origin) {
  return document.getElementById('topSearchInput');
}

function _endVoiceSession() {
  AiSecretary._voiceListening = false;
  if (_voiceSettleTimer) { clearTimeout(_voiceSettleTimer); _voiceSettleTimer = null; }
  if (_voiceSafetyTimer) { clearTimeout(_voiceSafetyTimer); _voiceSafetyTimer = null; }
  _setMicListeningUi(false);
}

function _dispatchVoiceQuery(q) {
  _endVoiceSession();
  AiSecretary.noteUserSubmitted();
  const inp = document.getElementById('topSearchInput');
  if (inp) inp.value = q;
  submitTopSearch(q);
}

function _scheduleVoiceDispatch(q, delayMs) {
  const inp = _voiceInputEl(_voiceOrigin);
  if (inp) inp.value = q;
  if (_voiceSettleTimer) clearTimeout(_voiceSettleTimer);
  _voiceSettleTimer = setTimeout(() => { _voiceSettleTimer = null; _dispatchVoiceQuery(q); }, delayMs == null ? 750 : delayMs);
}

window.__onAndroidVoiceResult = function(transcript) {
  const q = String(transcript || '').trim();
  if (!q) { _endVoiceSession(); return; }
  _scheduleVoiceDispatch(q, 750);
};

function startVoiceAsk(origin) {
  _voiceOrigin = (origin === 'top' || origin === 'secretary') ? origin : 'guide';
  const p = getSecPack(currentLang);
  const locale = SEC_LOCALE_MAP[String(currentLang || 'th').slice(0, 2).toLowerCase()] || 'en-US';

  // Toggle off if already listening
  if (_activeRecognition) {
    try { _activeRecognition.stop(); } catch (e) {}
    _activeRecognition = null;
    _endVoiceSession();
    return;
  }

  // Silence the Secretary immediately: never speak while the user is talking.
  AiSecretary._voiceListening = true;
  AiSecretary._silenceForUser();
  _voiceSafetyTimer = setTimeout(_endVoiceSession, 30000);

  // Native Android RecognizerIntent bridge
  if (window.AndroidBridge && typeof window.AndroidBridge.startVoiceInput === 'function') {
    _setMicListeningUi(true);
    try { window.AndroidBridge.startVoiceInput(locale); return; } catch (e) { _endVoiceSession(); }
  }

  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    _endVoiceSession();
    toast(p.voiceUnsupported);
    AiSecretary.speakNow(p.voiceUnsupported, 'speaking', { userTriggeredReply: true });
    return;
  }
  const rec = new SpeechRec();
  rec.lang = locale;
  rec.interimResults = true;
  rec.continuous = false;
  rec.maxAlternatives = 1;
  _activeRecognition = rec;
  _setMicListeningUi(true);
  let finalText = '';
  let interimText = '';

  rec.onresult = (ev) => {
    interimText = '';
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      const r = ev.results[i];
      const t = (r[0] && r[0].transcript) || '';
      if (r.isFinal) finalText += t; else interimText += t;
    }
    const shown = (finalText + ' ' + interimText).trim();
    const inp = _voiceInputEl(_voiceOrigin);
    if (inp && shown) inp.value = shown;
    if (_voiceSettleTimer) { clearTimeout(_voiceSettleTimer); _voiceSettleTimer = null; }
    if (finalText.trim() && !interimText.trim()) _scheduleVoiceDispatch(finalText.trim(), 750);
  };
  rec.onerror = () => { _activeRecognition = null; if (!finalText.trim()) _endVoiceSession(); };
  rec.onend = () => {
    _activeRecognition = null;
    const q = (finalText || interimText || '').trim();
    if (q && !_voiceSettleTimer) _scheduleVoiceDispatch(q, 750);
    else if (!q) _endVoiceSession();
  };
  try { rec.start(); } catch (e) {
    _activeRecognition = null;
    _endVoiceSession();
  }
}

// Feature Wishlist helpers
function saveLocalWishlistFallback(query, lang) {
  try {
    const list = JSON.parse(localStorage.getItem('photoai_wishlist') || '[]');
    if (!list.some(x => (x.query || '').toLowerCase() === query.toLowerCase())) {
      list.unshift({ id: Date.now(), query, lang, created_at: new Date().toISOString().slice(0, 19) });
      localStorage.setItem('photoai_wishlist', JSON.stringify(list.slice(0, 100)));
    }
  } catch (e) {}
}

async function loadFeatureWishlist() {
  const wrap = document.getElementById('guideWishlistList');
  if (!wrap) return;
  let items = [];
  try {
    const r = await api('/api/wishlist');
    if (r && r.ok && Array.isArray(r.items)) items = r.items;
  } catch (e) {
    try { items = JSON.parse(localStorage.getItem('photoai_wishlist') || '[]'); } catch (_) {}
  }
  if (!items.length) {
    wrap.innerHTML = `<div style="opacity:0.75;">${currentLang === 'th' ? 'ยังไม่มีรายการคำขอฟีเจอร์ที่บันทึกไว้ค่ะ' : 'No feature requests saved yet.'}</div>`;
    return;
  }
  wrap.innerHTML = items.map(it => `
    <div class="guide-wishlist-item">
      <div><strong>${escapeHtml(it.query || '')}</strong> <span style="opacity:0.65;font-size:0.68rem;">(${escapeHtml(it.created_at || '')})</span></div>
      <button type="button" class="btn btn-soft" style="padding:3px 7px;font-size:0.68rem;" onclick="deleteWishlistItem(${Number(it.id)})">✕</button>
    </div>
  `).join('');
}

async function deleteWishlistItem(id) {
  try {
    await api('/api/wishlist/delete', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id })
    });
  } catch (e) {}
  try {
    const list = JSON.parse(localStorage.getItem('photoai_wishlist') || '[]').filter(x => x.id !== id);
    localStorage.setItem('photoai_wishlist', JSON.stringify(list));
  } catch (e) {}
  loadFeatureWishlist();
}

// One-Handed Speed Review Mode in Gallery
let galFocusIdx = 0;
function highlightGalFocus() {
  const cards = document.querySelectorAll('#photoGrid .pcard');
  if (!cards.length) return;
  galFocusIdx = Math.max(0, Math.min(cards.length - 1, galFocusIdx));
  cards.forEach((c, idx) => c.classList.toggle('kbd-focus', idx === galFocusIdx));
  const target = cards[galFocusIdx];
  if (target) target.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function moveGalFocus(delta) {
  if (!galItems.length) return;
  galFocusIdx = Math.max(0, Math.min(galItems.length - 1, galFocusIdx + delta));
  highlightGalFocus();
}

async function speedReviewToggleBest(idx) {
  const it = galItems[idx];
  if (!it) return;
  const r = await api('/api/gallery/speed-review', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ action: 'toggle_best', category: activeCat, key: it.key })
  });
  if (r && r.ok) {
    toast(r.action === 'promoted_to_best' ? '⭐ เลือกเก็บเป็น Best Pick แล้ว (กด Z เพื่อย้อนกลับ)' : '↩ ย้ายออกจาก Best Pick แล้ว');
    const btnUndo = document.getElementById('btnSpeedUndo');
    if (btnUndo) btnUndo.disabled = !r.can_undo;
    await loadGallery();
    highlightGalFocus();
    pollStatus();
  }
}

async function speedReviewTrash(idx, fromZoom) {
  const it = galItems[idx];
  if (!it) return;
  const r = await api('/api/gallery/speed-review', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ action: 'trash_one', category: activeCat, key: it.key })
  });
  if (r && r.ok) {
    toast(`🗑 ย้ายลงถังขยะ 30 วันแล้ว (${r.bytes_fmt || ''}) • กด Z / Ctrl+Z เพื่อย้อนกลับ`);
    const btnUndo = document.getElementById('btnSpeedUndo');
    if (btnUndo) btnUndo.disabled = !r.can_undo;
    await loadGallery();
    if (fromZoom) {
      if (galItems.length) {
        zoomIndex = Math.min(idx, galItems.length - 1);
        openZoom(zoomIndex);
      } else {
        closeZoom();
      }
    } else {
      highlightGalFocus();
    }
    pollStatus();
  }
}

async function speedReviewUndo() {
  const r = await api('/api/gallery/speed-review', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ action: 'undo' })
  });
  if (r && r.ok) {
    toast('↩ ย้อนกลับเรียบร้อยแล้ว!');
    const btnUndo = document.getElementById('btnSpeedUndo');
    if (btnUndo) btnUndo.disabled = !r.can_undo;
    await loadGallery();
    pollStatus();
  } else {
    toast('ไม่มีรายการให้ย้อนกลับ');
  }
}

// Keep AI Secretary labels & Feature Wishlist synced when language changes or Guide opens
const _origSetLanguage = setLanguage;
setLanguage = function(lang, silent) {
  _origSetLanguage(lang, silent);
  if (window.AiSecretary) AiSecretary.syncUiLabels();
};
const _origOpenUserGuide = openUserGuide;
openUserGuide = function() {
  _origOpenUserGuide();
  loadFeatureWishlist();
};


// =========================================================================
// v1.8.0.89: AI Secretary personalization (name + avatar), audio-driven lip-sync,
// anti-interruption, non-intrusive Top Search Bar, Memories & Collections (Google Photos style)
// =========================================================================
(function installSecretaryV89() {
  const S = window.AiSecretary;
  if (!S) return;
  const hasDoc = () => typeof document !== 'undefined' && document && typeof document.getElementById === 'function';
  const byId = (id) => (hasDoc() ? document.getElementById(id) : null);
  const AVATAR_RE = /^data:image\/(jpeg|png|webp);base64,/i;

  Object.assign(S, {
    customAvatar: (function () { try { return localStorage.getItem('photoai_sec_avatar') || ''; } catch (e) { return ''; } })(),
    _typingAt: 0,
    _composing: false,
    _voiceListening: false,
    _activeUploads: 0,
    _suppressedCount: 0,
    _noPersist: false,
    _lipTimer: null,
    _lipActive: false,
    _lipText: '',
    _lipAnalyser: null,
    _lipBuf: null,
    _lipFreq: null,
    _lipBoundarySeen: false,
    _lipLastBoundaryAt: 0,
    lipState: { viseme: 'closed', amp: 0 },

    // ---------- Anti-interruption ----------
    isUserBusy() {
      if (this._composing || this._voiceListening || this._activeUploads > 0) return true;
      return (Date.now() - (this._typingAt || 0)) < 2500;
    },
    noteUserTyping() {
      this._typingAt = Date.now();
      this._silenceForUser();
    },
    noteUserSubmitted() {
      this._typingAt = 0;
    },
    beginUpload() {
      this._activeUploads = (this._activeUploads || 0) + 1;
      this._silenceForUser();
    },
    endUpload() {
      this._activeUploads = Math.max(0, (this._activeUploads || 0) - 1);
    },
    _silenceForUser() {
      this._queue = [];
      this._speaking = false;
      try { this._stopAudioOnly(); } catch (e) {}
      this.stopLipSync();
      try { this.setState('idle'); } catch (e) {}
    },

    // ---------- Personalization (name + avatar) ----------
    syncAvatarDom() {
      if (!hasDoc()) return;
      const url = this.customAvatar || '';
      const wrap = byId('aiSecAvatarBtn');
      if (wrap && wrap.classList) wrap.classList.toggle('has-custom-avatar', !!url);
      const img = byId('secCustomAvatarImg');
      if (img) { if (url) img.src = url; else if (img.removeAttribute) img.removeAttribute('src'); }
      ['secSettingsAvatarPreview', 'secModalAvatarPreview', 'topSecMiniAvatar'].forEach((id) => {
        const el = byId(id);
        if (!el) return;
        el.textContent = '';
        if (url && typeof document.createElement === 'function') {
          const im = document.createElement('img');
          im.src = url;
          im.alt = 'avatar';
          im.style.cssText = 'width:100%;height:100%;object-fit:cover;display:block;border-radius:50%;';
          el.appendChild(im);
        } else {
          el.textContent = '\uD83D\uDC69\u200D\uD83D\uDCBC';
        }
      });
      const pill = byId('topSecPillName');
      if (pill) pill.textContent = this.getName(currentLang);
    },
    setCustomAvatar(dataUrl, silent) {
      const u = String(dataUrl || '');
      if (!AVATAR_RE.test(u)) return false;
      this.customAvatar = u;
      try { localStorage.setItem('photoai_sec_avatar', u); } catch (e) {}
      this.syncAvatarDom();
      if (!silent) this.persistProfile({ avatar: u });
      return true;
    },
    resetCustomAvatar(silent) {
      this.customAvatar = '';
      try { localStorage.removeItem('photoai_sec_avatar'); } catch (e) {}
      this.syncAvatarDom();
      if (!silent) this.persistProfile({ reset_avatar: true });
    },
    persistProfile(payload) {
      if (this._noPersist || typeof fetch !== 'function') return Promise.resolve(null);
      const headers = { 'Content-Type': 'application/json' };
      try { if (typeof savedPin !== 'undefined' && savedPin) headers['X-App-Pin'] = savedPin; } catch (e) {}
      try { if (typeof savedSessionToken !== 'undefined' && savedSessionToken) headers['X-Session-Token'] = savedSessionToken; } catch (e) {}
      return fetch('/api/secretary/profile', { method: 'POST', headers, body: JSON.stringify(payload) })
        .then((r) => r.json()).catch(() => null);
    },
    async loadProfileFromServer() {
      if (typeof fetch !== 'function') return;
      try {
        const headers = {};
        try { if (typeof savedPin !== 'undefined' && savedPin) headers['X-App-Pin'] = savedPin; } catch (e) {}
        try { if (typeof savedSessionToken !== 'undefined' && savedSessionToken) headers['X-Session-Token'] = savedSessionToken; } catch (e) {}
        const r = await (await fetch('/api/secretary/profile', { headers })).json();
        if (!r || !r.ok) return;
        this._noPersist = true;
        try {
          if (r.name) this.setCustomName(r.name, true);
          if (r.avatar) this.setCustomAvatar(r.avatar, true);
        } finally { this._noPersist = false; }
        // Migrate any locally saved profile that the server does not have yet
        const mig = {};
        if (!r.name && this.customName) mig.name = this.customName;
        if (!r.avatar && this.customAvatar) mig.avatar = this.customAvatar;
        if (mig.name || mig.avatar) this.persistProfile(mig);
        this.syncAvatarDom();
      } catch (e) {}
    },

    // ---------- Audio-driven lip-sync ----------
    visemeForChar(ch) {
      const c = String(ch || '');
      if (!c || ' .,!?;:-\n\t\u3002\u3001'.indexOf(c) >= 0) return 'closed';
      if ('mbpMBP\u0e21\u0e1a\u0e1b\u0e1e\u0e20\u0e1c'.indexOf(c) >= 0) return 'closed';
      if ('aA\u0e32\u0e41\u0e30'.indexOf(c) >= 0) return 'open';
      if ('oOuU\u0e42\u0e2d\u0e38\u0e39\u0e27'.indexOf(c) >= 0) return 'round';
      if ('eEiI\u0e40\u0e44\u0e43\u0e35\u0e34\u0e36\u0e37'.indexOf(c) >= 0) return 'half';
      return 'half';
    },
    setMouth(viseme, amp) {
      const a = Math.max(0, Math.min(1, Number(amp) || 0));
      this.lipState = { viseme, amp: a };
      const w = byId('aiSecWidget');
      if (!w) return;
      if (w.setAttribute) w.setAttribute('data-viseme', viseme);
      if (w.style && w.style.setProperty) {
        w.style.setProperty('--sec-mouth-amp', a.toFixed(2));
        w.style.setProperty('--sec-mouth-scale', (1 + a * 0.45).toFixed(2));
      }
    },
    connectAudioSource(sourceNode) {
      const AC = (typeof window !== 'undefined') && (window.AudioContext || window.webkitAudioContext);
      if (!AC || !sourceNode) return false;
      try {
        if (!this._audioCtx) this._audioCtx = new AC();
        const an = this._audioCtx.createAnalyser();
        an.fftSize = 256;
        sourceNode.connect(an);
        this._lipAnalyser = an;
        this._lipBuf = new Uint8Array(an.fftSize);
        this._lipFreq = new Uint8Array(an.frequencyBinCount);
        return true;
      } catch (e) { return false; }
    },
    readAnalyserAmp() {
      const an = this._lipAnalyser;
      if (!an) return -1;
      try {
        an.getByteTimeDomainData(this._lipBuf);
        let sum = 0;
        for (let i = 0; i < this._lipBuf.length; i++) { const v = (this._lipBuf[i] - 128) / 128; sum += v * v; }
        const rms = Math.sqrt(sum / this._lipBuf.length);
        an.getByteFrequencyData(this._lipFreq);
        const sr = (this._audioCtx && this._audioCtx.sampleRate) || 44100;
        const binHz = sr / an.fftSize;
        let band = 0, n = 0;
        for (let i = 0; i < this._lipFreq.length; i++) {
          const hz = i * binHz;
          if (hz >= 300 && hz <= 3400) { band += this._lipFreq[i] / 255; n++; }
        }
        band = n ? band / n : 0;
        return Math.min(1, Math.max(rms * 3.2, band * 1.4));
      } catch (e) { return -1; }
    },
    startUtteranceLipSync(text, utt, durMs) {
      this._lipText = String(text || '');
      this._lipActive = true;
      this._lipBoundarySeen = false;
      this._lipStartAt = Date.now();
      this._lipDur = Math.max(1200, Number(durMs) || (this._lipText.length * 70));
      if (this._lipTimer) clearInterval(this._lipTimer);
      this._lipTimer = setInterval(() => this._lipTick(), 70);
      if (utt) this.hookUtterance(utt);
    },
    _lipTick() {
      if (!this._lipActive) return;
      const elapsed = Date.now() - this._lipStartAt;
      if (elapsed > this._lipDur + 400) { this.stopLipSync(); return; }
      const ampReal = this.readAnalyserAmp();
      if (ampReal >= 0) {
        this.setMouth(ampReal < 0.12 ? 'closed' : (ampReal < 0.3 ? 'half' : (ampReal < 0.55 ? 'open' : 'round')), ampReal);
        return;
      }
      if (this._lipBoundarySeen && (Date.now() - this._lipLastBoundaryAt) < 260) return;
      const len = this._lipText.length || 1;
      const idx = Math.min(len - 1, Math.floor((elapsed / this._lipDur) * len));
      const v = this.visemeForChar(this._lipText.charAt(idx));
      const amp = v === 'closed' ? 0.04 : (0.35 + 0.5 * Math.abs(Math.sin(idx * 1.7)));
      this.setMouth(v, amp);
    },
    onNativeTtsEvent(type, start, end) {
      if (type === 'start') {
        if (!this._lipActive) this.startUtteranceLipSync(this._lipText || '', null);
      } else if (type === 'range' || type === 'boundary') {
        this._lipBoundarySeen = true;
        this._lipLastBoundaryAt = Date.now();
        const ch = this._lipText.charAt(Math.max(0, Number(start) || 0));
        const v = this.visemeForChar(ch);
        this.setMouth(v, v === 'closed' ? 0.04 : 0.7);
      } else if (type === 'done' || type === 'error' || type === 'end') {
        this.stopLipSync();
      }
    },
    hookUtterance(utt) {
      if (!utt || utt.__poaiHooked) return;
      utt.__poaiHooked = true;
      const self = this;
      const prevB = utt.onboundary, prevE = utt.onend, prevX = utt.onerror;
      utt.onboundary = function (ev) {
        try { if (prevB) prevB.call(this, ev); } catch (e) {}
        const ci = (ev && ev.charIndex) || 0;
        self._lipText = utt.text || self._lipText;
        self.onNativeTtsEvent('boundary', ci, ci + ((ev && ev.charLength) || 1));
      };
      utt.onend = function (ev) { try { if (prevE) prevE.call(this, ev); } finally { self.stopLipSync(); } };
      utt.onerror = function (ev) { try { if (prevX) prevX.call(this, ev); } finally { self.stopLipSync(); } };
    },
    stopLipSync() {
      this._lipActive = false;
      if (this._lipTimer) { clearInterval(this._lipTimer); this._lipTimer = null; }
      this.setMouth('closed', 0);
    },
  });

  // ---- Guard speech while user is busy; explicit replies pass { userTriggeredReply: true } ----
  const origEnqueue = S.enqueue;
  S.enqueue = function (text, stateName, opts) {
    const o = opts || {};
    if (this.isUserBusy() && !o.userTriggeredReply) { this._suppressedCount++; return; }
    return origEnqueue.call(this, text, stateName, o);
  };
  const origSpeakNow = S.speakNow;
  S.speakNow = function (text, stateName, opts) {
    const o = opts || {};
    if (this.isUserBusy() && !o.userTriggeredReply) { this._suppressedCount++; return; }
    return origSpeakNow.call(this, text, stateName, o);
  };
  const origDrain = S._drainQueue;
  S._drainQueue = function () {
    const next = this._queue && this._queue[0];
    origDrain.call(this);
    if (next && this._speaking) {
      this.startUtteranceLipSync(next.text, null, Math.max(1800, next.text.length * 70));
    } else if (!next) {
      this.stopLipSync();
    }
  };
  const origStop = S.stopSpeech;
  S.stopSpeech = function () { origStop.call(this); this.stopLipSync(); };
  const origSetName = S.setCustomName;
  S.setCustomName = function (newName, silent) {
    origSetName.call(this, newName, silent);
    const cleaned = String(newName || '').trim();
    this.persistProfile(cleaned ? { name: cleaned.slice(0, 28) } : { reset_name: true });
    this.syncAvatarDom();
  };

  // ---- Hook Web Speech synthesis so mouth follows real boundary events ----
  try {
    const ss = (typeof window !== 'undefined') ? window.speechSynthesis : null;
    if (ss && typeof ss.speak === 'function' && !ss.__poaiLipWrapped) {
      const origSpeak = ss.speak.bind(ss);
      ss.speak = function (u) { try { S.hookUtterance(u); } catch (e) {} return origSpeak(u); };
      ss.__poaiLipWrapped = true;
    }
  } catch (e) {}
})();

// ---------- Personalize modal helpers ----------
function openSecPersonalizeModal() {
  const m = document.getElementById('secPersonalizeModal');
  if (!m) return;
  const inp = document.getElementById('secModalNameInput');
  if (inp) inp.value = AiSecretary.isDefaultSecretaryName(AiSecretary.customName) ? AiSecretary.getName(currentLang) : AiSecretary.customName;
  AiSecretary.syncAvatarDom();
  m.classList.add('open');
}
function closeSecPersonalizeModal() {
  const m = document.getElementById('secPersonalizeModal');
  if (m) m.classList.remove('open');
  if (window.AiSecretary) {
    AiSecretary.hideBubble();
    AiSecretary.setState('idle');
  }
}
function saveSecPersonalizeModal() {
  const inp = document.getElementById('secModalNameInput');
  if (inp) AiSecretary.setCustomName(inp.value, false);
  closeSecPersonalizeModal();
  toast('บันทึกการตั้งค่าเลขา AI แล้ว');
}
// Auto-hide AI Secretary bubble when clicking outside #aiSecWidget
document.addEventListener('click', (ev) => {
  try {
    const b = document.getElementById('aiSecBubble');
    if (!b || !b.classList.contains('show')) return;
    const w = document.getElementById('aiSecWidget');
    const modal = document.getElementById('secPersonalizeModal');
    const topBtn = document.getElementById('btnTopOpenSecChat');
    if (w && w.contains(ev.target)) return;
    if (modal && modal.classList.contains('open')) return;
    if (topBtn && topBtn.contains(ev.target)) return;
    if (window.AiSecretary && !AiSecretary._speaking) {
      AiSecretary.hideBubble();
      AiSecretary.setState('idle');
    }
  } catch (e) {}
});
function resetSecretaryAvatar() {
  AiSecretary.resetCustomAvatar(false);
  toast('คืนค่ารูป Avatar เริ่มต้นแล้ว');
}
function handleSecAvatarFileChange(inputEl) {
  const file = inputEl && inputEl.files && inputEl.files[0];
  if (inputEl) { try { inputEl.value = ''; } catch (e) {} }
  if (!file) return;
  const okType = /^image\/(jpeg|png|webp)$/i.test(file.type || '');
  if (!okType) { toast('รองรับเฉพาะ JPG / PNG / WebP'); return; }
  if (file.size > 8 * 1024 * 1024) { toast('ไฟล์ใหญ่เกิน 8 MB'); return; }
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const size = 256;
      const cv = document.createElement('canvas');
      cv.width = size; cv.height = size;
      const ctx = cv.getContext('2d');
      const side = Math.min(img.width, img.height);
      const sx = (img.width - side) / 2, sy = (img.height - side) / 2;
      ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
      let url = cv.toDataURL('image/webp', 0.86);
      if (!/^data:image\/webp/i.test(url)) url = cv.toDataURL('image/png');
      if (AiSecretary.setCustomAvatar(url, false)) toast('อัปเดตรูป Avatar เลขา AI แล้ว');
    };
    img.onerror = () => toast('ไม่สามารถอ่านรูปภาพนี้ได้');
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}
function testSecretaryLipSync() {
  const nm = AiSecretary.getName(currentLang);
  const txt = currentLang === 'th'
    ? `สวัสดีค่ะ ${nm} กำลังทดสอบเสียงพูดและการขยับปากให้ตรงจังหวะค่ะ`
    : `Hello! ${nm} is testing synchronized speech and mouth movement.`;
  AiSecretary.noteUserSubmitted();
  const was = AiSecretary.enabled;
  if (!was) AiSecretary.enabled = true;
  AiSecretary.speakNow(txt, 'speaking', { userTriggeredReply: true, keepOpen: true });
  if (!was) AiSecretary.enabled = false;
}

// ---------- Top Search Bar (explicit submit only; never pops up while typing/speaking) ----------
let _topSearchSession = 'top_' + Date.now();
function onTopSearchInput() {
  AiSecretary.noteUserTyping();
  const inp = document.getElementById('topSearchInput');
  const clr = document.getElementById('btnTopSearchClear');
  if (clr) clr.classList.toggle('visible', !!(inp && inp.value));
}
function onTopSearchKeydown(ev) {
  AiSecretary.noteUserTyping();
  if (ev && ev.key === 'Enter' && !ev.isComposing) {
    ev.preventDefault();
    submitTopSearch();
  }
}
function clearTopSearch() {
  const inp = document.getElementById('topSearchInput');
  if (inp) { inp.value = ''; try { inp.focus(); } catch (e) {} }
  const clr = document.getElementById('btnTopSearchClear');
  if (clr) clr.classList.remove('visible');
  closeTopSearchResults();
}
function closeTopSearchResults() {
  const p = document.getElementById('topSearchResultsPanel');
  if (p) p.classList.remove('open');
}
function _mkEl(tag, cls, text, css) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  if (css) el.style.cssText = css;
  return el;
}
let _topSearchAbort = null;
let _topSearchSeq = 0;

async function submitTopSearch(overrideQ) {
  const inp = document.getElementById('topSearchInput');
  const q = (overrideQ != null ? String(overrideQ) : (inp ? inp.value : '')).trim();
  if (!q) { toast(tr('top_search_empty_q')); return; }
  if (inp && overrideQ != null) inp.value = q;
  AiSecretary.noteUserSubmitted();
  if (_topSearchAbort) {
    try { _topSearchAbort.abort(); } catch (e) {}
    _topSearchAbort = null;
  }
  const reqSeq = ++_topSearchSeq;
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  _topSearchAbort = controller;
  const timeoutId = controller ? setTimeout(() => { try { controller.abort(); } catch (e) {} }, 12000) : null;

  const inEl = document.getElementById('inputDir');
  const activeIn = inEl ? (inEl.value || '').trim() : '';
  const panel = document.getElementById('topSearchResultsPanel');
  const body = document.getElementById('topSearchResultsBody');
  const badge = document.getElementById('topSearchQueryBadge');
  if (badge) badge.textContent = q;
  if (body) { body.textContent = tr('top_search_loading'); }
  if (panel) panel.classList.add('open');
  try {
    const fetchOpts = {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ query: q, session_key: _topSearchSession, active_input_dir: activeIn, lang: currentLang }),
    };
    if (controller) fetchOpts.signal = controller.signal;
    const data = await api('/api/secretary/search', fetchOpts);
    if (timeoutId) clearTimeout(timeoutId);
    if (reqSeq !== _topSearchSeq) return;
    renderTopSearchResults(data);
    if (data && data.reply && AiSecretary.enabled) {
      AiSecretary.speakNow(data.reply, 'speaking', { userTriggeredReply: true });
    }
  } catch (e) {
    if (timeoutId) clearTimeout(timeoutId);
    if (reqSeq !== _topSearchSeq) return;
    if (e && e.name === 'AbortError') {
      if (body) body.textContent = tr('top_search_err') + 'Timeout (12s)';
    } else {
      if (body) body.textContent = tr('top_search_err') + (e && e.message ? e.message : e);
    }
  } finally {
    if (_topSearchAbort === controller) _topSearchAbort = null;
  }
}
function renderTopSearchResults(data) {
  const body = document.getElementById('topSearchResultsBody');
  if (!body) return;
  body.textContent = '';
  const items = (data && data.items) || [];
  const folders = (data && data.folders) || [];
  _secLastSearchItems = items;
  if (data && data.reply) body.appendChild(_mkEl('div', '', data.reply, 'font-size:0.82rem;color:#38BDF8;margin-bottom:8px;line-height:1.45;'));
  folders.slice(0, 6).forEach((f) => {
    const path = f.input_dir || f.folder || '';
    const extra = f.blurry_count != null
      ? tr('sec_folder_blur_tpl').replace('{blur}', f.blurry_count).replace('{total}', f.total_count)
      : tr('sec_folder_total_tpl').replace('{total}', f.total_count);
    const b = _mkEl('button', 'btn btn-soft', '📂 ' + path + '  •  ' + extra, 'display:block;width:100%;text-align:left;margin-bottom:5px;padding:7px 10px;font-size:0.76rem;');
    b.type = 'button';
    b.onclick = () => { closeTopSearchResults(); openSecretaryFolder(path); };
    body.appendChild(b);
  });
  if (items.length) {
    const _topPerPage = 80;
    const _topTotalPages = Math.max(1, Math.ceil(items.length / _topPerPage));
    const grid = _mkEl('div', '', null, 'display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px;');
    const pager = _mkEl('div', '', null, 'display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin:10px 0 4px 0;');
    const _renderTopPage = (pg) => {
      const cur = Math.min(Math.max(1, pg), _topTotalPages);
      const start = (cur - 1) * _topPerPage;
      grid.innerHTML = '';
      items.slice(start, start + _topPerPage).forEach((it, _i) => {
        const idx = start + _i;
        const card = _mkEl('div', '', null, 'cursor:pointer;border-radius:14px;overflow:hidden;border:1px solid var(--border);background:var(--surface2);');
        const im = document.createElement('img');
        im.loading = 'lazy';
        im.src = withPin('/api/thumb?size=240&path=' + encodeURIComponent(it.active_path || it.path));
        im.style.cssText = 'width:100%;height:92px;object-fit:cover;display:block;';
        card.appendChild(im);
        card.appendChild(_mkEl('div', '', it.filename || '', 'font-size:0.66rem;padding:3px 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'));
        card.onclick = () => previewSecretaryItem(idx);
        grid.appendChild(card);
      });
      if (_topTotalPages > 1) {
        pager.innerHTML = '';
        const prevBtn = _mkEl('button', 'btn btn-soft', tr('pg_prev'), 'padding:4px 10px;font-size:0.74rem;');
        prevBtn.type = 'button';
        prevBtn.disabled = cur <= 1;
        prevBtn.onclick = () => { _renderTopPage(cur - 1); grid.scrollIntoView({behavior:'smooth', block:'start'}); };
        pager.appendChild(prevBtn);
        for (let _p = 1; _p <= _topTotalPages; _p++) {
          const pBtn = _mkEl('button', _p === cur ? 'btn btn-amber' : 'btn btn-soft', String(_p), 'padding:4px 9px;font-size:0.74rem;min-width:28px;');
          pBtn.type = 'button';
          pBtn.onclick = () => { _renderTopPage(_p); grid.scrollIntoView({behavior:'smooth', block:'start'}); };
          pager.appendChild(pBtn);
        }
        const nextBtn = _mkEl('button', 'btn btn-soft', tr('pg_next'), 'padding:4px 10px;font-size:0.74rem;');
        nextBtn.type = 'button';
        nextBtn.disabled = cur >= _topTotalPages;
        nextBtn.onclick = () => { _renderTopPage(cur + 1); grid.scrollIntoView({behavior:'smooth', block:'start'}); };
        pager.appendChild(nextBtn);
        pager.appendChild(_mkEl('span', '', tr('pg_info_tpl').replace('{cur}', cur).replace('{tot}', _topTotalPages).replace('{n}', items.length), 'font-size:0.72rem;opacity:0.85;margin-left:6px;'));
      }
    };
    body.appendChild(grid);
    if (_topTotalPages > 1) body.appendChild(pager);
    _renderTopPage(1);
  }
  if (!items.length && !folders.length) body.appendChild(_mkEl('div', '', tr('top_search_not_found'), 'color:var(--muted);font-size:0.8rem;'));
  const qActions = (data && data.quick_actions) || [];
  if (qActions.length) {
    const actRow = _mkEl('div', '', null, 'display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;padding-top:8px;border-top:1px solid rgba(148,163,184,0.2);');
    qActions.forEach((act) => {
      const ab = _mkEl('button', 'btn btn-soft', act.label || act.id, 'padding:5px 10px;font-size:0.74rem;width:auto;');
      ab.type = 'button';
      ab.onclick = async () => {
        if (act.id === 'open_folder' && act.folder) { closeTopSearchResults(); openSecretaryFolder(act.folder); return; }
        if (act.id === 'compare_preview' && _secLastSearchItems.length) { previewSecretaryItem(0); return; }
        if (act.id === 'return_to_source') { closeTopSearchResults(); finalizeOutputToSource(); return; }
        let targetFolder = act.target_folder || '';
        if (!targetFolder && act.id === 'move_to_new_folder') {
          const name = prompt(tr('top_search_prompt_folder'), 'Best_Selection');
          if (!name || !name.trim()) return;
          const base = (document.getElementById('inputDir') && document.getElementById('inputDir').value.trim()) || (_secLastSearchItems[0] && _secLastSearchItems[0].folder) || '';
          targetFolder = base ? (base.replace(/[\\/]$/, '') + '/' + name.trim()) : name.trim();
        }
        const r = await api('/api/secretary/action', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            action: act.id,
            paths: act.paths || _secLastSearchItems.map(x => x.active_path || x.path),
            target_folder: targetFolder,
            action_mode: act.action_mode || 'copy',
            session_key: _topSearchSession,
          }),
        });
        toast((r && r.message) || tr('top_search_action_done'));
      };
      actRow.appendChild(ab);
    });
    body.appendChild(actRow);
  }
}
function openSecretaryChatFromTop() {
  AiSecretary.noteUserSubmitted();
  openSecPersonalizeModal();
  if (window.AiSecretary && AiSecretary.enabled && !AiSecretary.muted && !AiSecretary._speaking) {
    AiSecretary.welcome();
  }
  const si = document.getElementById('topSearchInput');
  if (si) { try { si.focus(); } catch (e) {} }
}

function _buildFeedbackDiagnostics() {
  const verEl = document.getElementById('appVersionBadge');
  const st = (typeof lastStatus === 'object' && lastStatus) ? lastStatus : {};
  return {
    app_version: verEl ? verEl.textContent.trim() : 'unknown',
    language: typeof currentLang !== 'undefined' ? currentLang : 'th',
    run_state: st.run_state || 'idle',
    active_mode: st.active_mode || 'copy',
    platform: st.platform || navigator.platform || '',
    total_files: st.total_files || 0,
    processed_files: st.processed_files || 0,
    counts: st.counts || {},
    input_dir: (document.getElementById('inputDir') && document.getElementById('inputDir').value) || '',
    user_agent: navigator.userAgent || '',
    timestamp: new Date().toISOString(),
  };
}
function openFeedbackModal() {
  const m = document.getElementById('feedbackModal');
  if (!m) return;
  m.classList.add('open');
}
function closeFeedbackModal() {
  const m = document.getElementById('feedbackModal');
  if (m) m.classList.remove('open');
}
function _collectFeedbackPayload() {
  const cat = (document.getElementById('fbCategory') && document.getElementById('fbCategory').value) || 'bug';
  const title = (document.getElementById('fbSubject') && document.getElementById('fbSubject').value || '').trim();
  const description = (document.getElementById('fbDesc') && document.getElementById('fbDesc').value || '').trim();
  const includeDiag = !!(document.getElementById('fbIncludeSys') && document.getElementById('fbIncludeSys').checked);
  return {
    category: cat,
    title,
    description,
    include_diagnostics: includeDiag,
    diagnostics: includeDiag ? _buildFeedbackDiagnostics() : null,
  };
}
async function copyFeedbackReport() {
  const p = _collectFeedbackPayload();
  const txt = `[PhotoOrganizerAI Feedback]\nCategory: ${p.category}\nSubject: ${p.title || '(none)'}\nDetails:\n${p.description || '(none)'}` +
    (p.diagnostics ? `\n\nSystem Diagnostics:\n${JSON.stringify(p.diagnostics, null, 2)}` : '');
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(txt);
    } else {
      const ta = document.createElement('textarea');
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast(tr('fb_copied_toast'));
  } catch (e) {
    toast('Copy failed: ' + (e && e.message ? e.message : e));
  }
}
function sendFeedbackByEmail() {
  const p = _collectFeedbackPayload();
  const devEmail = 'kaew957@gmail.com';
  const subj = encodeURIComponent(`[PhotoOrganizerAI ${p.category}] ${p.title || 'Feedback'}`);
  const diagTxt = p.diagnostics ? `\n\n---\nVersion: ${p.diagnostics.app_version}\nLang: ${p.diagnostics.language}\nPlatform: ${p.diagnostics.platform}\nState: ${p.diagnostics.run_state}` : '';
  const body = encodeURIComponent(`${p.description || ''}${diagTxt}`);
  window.location.href = `mailto:${devEmail}?subject=${subj}&body=${body}`;
}
async function saveFeedbackReport() {
  const p = _collectFeedbackPayload();
  try {
    const r = await api('/api/feedback/send', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(p),
    });
    if (r && r.ok) {
      if (r.delivered_via === 'webhook' || r.delivered_via === 'gdrive_inbox') {
        toast(`${tr('fb_saved_toast')} (${r.delivered_via})`);
      } else {
        toast(r.message || tr('fb_saved_toast'));
        if (r.mailto_url && confirm('ไม่สามารถเชื่อมต่อเซิร์ฟเวอร์กลางได้ ต้องการเปิดอีเมลเพื่อส่งถึงผู้พัฒนาโดยตรงหรือไม่?')) {
          window.location.href = r.mailto_url;
        }
      }
      closeFeedbackModal();
      return;
    }
  } catch (e) {}
  sendFeedbackByEmail();
}
function focusTopSearchOrAssistant() {
  closeQuickNavMenu();
  try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, 0); }
  const inp = document.getElementById('topSearchInput');
  if (inp) { try { inp.focus(); } catch (e) {} }
}
function onTopQuickAddClick() {
  switchView('scan');
  const inEl = document.getElementById('inputDir');
  if (inEl && !inEl.value.trim()) pickFolderSmart('input');
  else toast('เลือกโฟลเดอร์แล้วกด Start เพื่อสแกนรูปภาพ');
}
function toggleTopNotifications() {
  const p = document.getElementById('topNotifPopover');
  if (!p) return;
  const open = !p.classList.contains('open');
  p.classList.toggle('open', open);
  const dot = document.getElementById('topBellDot');
  if (open && dot) dot.style.display = 'none';
  if (open) renderTopNotifications();
}
function closeTopNotifications() {
  const p = document.getElementById('topNotifPopover');
  if (p) p.classList.remove('open');
}
function renderTopNotifications() {
  const list = document.getElementById('topNotifList');
  if (!list) return;
  list.textContent = '';
  list.appendChild(_mkEl('div', '', '✨ พร้อมใช้งาน PhotoOrganizerAI v' + '__APP_VERSION__'));
  const c = window._lastGalleryCounts || {};
  const sum = Object.keys(c).map((k) => k + ': ' + c[k]).join(' • ');
  if (sum) list.appendChild(_mkEl('div', '', '📊 ' + sum));
  if (window._lastRawStatusMessage) list.appendChild(_mkEl('div', '', '🤖 ' + window._lastRawStatusMessage));
}
function onHistSearchInput() {
  AiSecretary.noteUserTyping();
  if (window._histDebounce) clearTimeout(window._histDebounce);
  window._histDebounce = setTimeout(() => { if (!AiSecretary._composing) loadHistory(); }, 450);
}

// ---------- Memories carousel & Collections ----------
let _memoriesData = [];
let _collectionsData = {};
function applyCollectionsSubtitles() {
  const setSub = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
  const C = _collectionsData || {};
  if (C.pinned) setSub('colSubPinned', tr('col_sub_pinned_tpl').replace('{n}', C.pinned.count || 0));
  if (C.on_device) setSub('colSubOnDevice', tr('col_sub_ondevice_tpl').replace('{n}', C.on_device.count || 0));
  if (C.places) setSub('colSubPlaces', tr('col_sub_places_tpl').replace('{n}', C.places.count || 0).replace('{p}', C.places.photo_count || 0));
  if (C.albums) setSub('colSubAlbums', tr('col_sub_albums_tpl').replace('{n}', C.albums.count || 0));
  if (C.people_pets) setSub('colSubPeople', tr('col_sub_people_tpl').replace('{n}', C.people_pets.count || 0).replace('{p}', C.people_pets.photo_count || 0));
  if (C.documents) setSub('colSubDocs', tr('col_sub_docs_tpl').replace('{n}', C.documents.count || 0));
}
async function loadCollectionsView() {
  try {
    const d = await api('/api/collections/overview');
    if (!d || !d.ok) return;
    _memoriesData = d.memories || [];
    _collectionsData = d.collections || {};
    renderMemoriesCarousel(_memoriesData);
    applyCollectionsSubtitles();
  } catch (e) {}
}
async function refreshCollectionsIndex() {
  const btn = document.getElementById('btnRefreshColIndex');
  if (btn) { btn.disabled = true; btn.textContent = tr('col_refresh_idx_busy'); }
  try {
    const d = await api('/api/collections/refresh-index', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ lang: currentLang }),
    });
    if (d && d.ok) {
      if (d.overview && d.overview.ok) {
        _memoriesData = d.overview.memories || [];
        _collectionsData = d.overview.collections || {};
        renderMemoriesCarousel(_memoriesData);
        applyCollectionsSubtitles();
      } else {
        await loadCollectionsView();
      }
      toast(tr('col_refresh_idx_done')
        .replace('{places}', d.places_photo_count || 0)
        .replace('{people}', d.people_photo_count || 0));
    }
  } catch (e) {
    toast(tr('top_search_err') + (e && e.message ? e.message : e));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = tr('col_refresh_idx_btn'); }
  }
}
function renderMemoriesCarousel(memories) {
  window._lastMemoriesData = memories;
  const wrap = document.getElementById('memoriesCarousel');
  if (!wrap || !memories || !memories.length) return;
  wrap.textContent = '';
  const memKeyMap = {
    best_picks: ['mem_best_title', 'mem_best_sub'],
    golden_hour: ['mem_golden_title', 'mem_golden_sub'],
    selfies: ['mem_selfie_title', 'mem_selfie_sub'],
    bokeh: ['mem_bokeh_title', 'mem_bokeh_sub'],
    recent_places: ['mem_places_title', 'mem_places_sub'],
  };
  memories.forEach((m) => {
    const card = _mkEl('div', 'memory-card' + (m.cover_path ? ' has-cover' : ''), null, 'background:' + (m.gradient || '#2563EB') + ';');
    if (m.cover_path) {
      const im = document.createElement('img');
      im.loading = 'lazy';
      im.src = withPin('/api/thumb?size=360&path=' + encodeURIComponent(m.cover_path));
      im.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;object-fit:cover;z-index:0;';
      card.appendChild(im);
    }
    const ov = _mkEl('div', 'memory-card-overlay', null, 'background:' + (m.gradient || '#2563EB') + ';');
    card.appendChild(ov);
    const ct = _mkEl('div', 'memory-card-content');
    const th = currentLang === 'th';
    const keys = memKeyMap[m.id];
    const titleTxt = keys ? tr(keys[0]) : (th ? m.title_th : m.title_en);
    let subTxt = keys ? tr(keys[1]) : (th ? m.subtitle_th : m.subtitle_en);
    if (m.id === 'recent_places' && subTxt.includes('{n}')) {
      const nPlaces = parseInt(m.subtitle_en || m.subtitle_th || '0', 10) || 0;
      subTxt = subTxt.replace('{n}', nPlaces);
    }
    ct.appendChild(_mkEl('div', 'memory-badge', titleTxt + ' • ' + (m.count || 0)));
    ct.appendChild(_mkEl('div', 'memory-sub', subTxt));
    card.appendChild(ct);
    card.onclick = () => openMemoryHighlight(m.id);
    wrap.appendChild(card);
  });
}
function _showCollectionDetail(title, buildFn) {
  switchView('collections');
  const panel = document.getElementById('collectionDetailPanel');
  const t = document.getElementById('collectionDetailTitle');
  const body = document.getElementById('collectionDetailBody');
  if (!panel || !body) return;
  if (t) t.textContent = title;
  body.textContent = '';
  buildFn(body);
  panel.style.display = 'block';
  try { panel.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {}
}
function previewCollectionItem(path, name, sub) {
  const zi = document.getElementById('zoomImg');
  if (!zi) return;
  document.getElementById('zoomTitle').textContent = name || '';
  document.getElementById('zoomSub').textContent = sub || '';
  zi.src = withPin('/api/thumb?size=1280&path=' + encodeURIComponent(path));
  document.getElementById('zoomModal').classList.add('open');
}
function _photoGrid(body, items) {
  if (!items || !items.length) { body.appendChild(_mkEl('div', 'empty', tr('col_empty_photos'))); return; }
  const grid = _mkEl('div', '', null, 'display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:10px;');
  items.forEach((it) => {
    const card = _mkEl('div', '', null, 'cursor:pointer;border-radius:16px;overflow:hidden;border:1px solid var(--border);');
    const im = document.createElement('img');
    im.loading = 'lazy';
    im.src = withPin('/api/thumb?size=240&path=' + encodeURIComponent(it.path));
    im.style.cssText = 'width:100%;height:110px;object-fit:cover;display:block;';
    card.appendChild(im);
    card.appendChild(_mkEl('div', '', it.filename || '', 'font-size:0.68rem;padding:4px 7px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'));
    card.onclick = () => previewCollectionItem(it.path, it.filename, (it.location_name || '') + ' ' + (it.captured_at || ''));
    grid.appendChild(card);
  });
  body.appendChild(grid);
}
function _groupList(body, groups) {
  if (!groups || !groups.length) { body.appendChild(_mkEl('div', 'empty', tr('col_empty_groups'))); return; }
  groups.forEach((g) => {
    const row = _mkEl('div', 'list-row', null, 'cursor:pointer;');
    if (g.cover_path) {
      const im = document.createElement('img');
      im.className = 'list-thumb';
      im.loading = 'lazy';
      im.src = withPin('/api/thumb?size=160&path=' + encodeURIComponent(g.cover_path));
      row.appendChild(im);
    }
    const b = _mkEl('div', 'list-body');
    b.appendChild(_mkEl('div', 'list-title', g.name));
    b.appendChild(_mkEl('div', 'list-sub', g.count + ' ' + tr('col_photos_unit')));
    row.appendChild(b);
    row.onclick = () => _showCollectionDetail(g.name, (bd) => _photoGrid(bd, g.items));
    body.appendChild(row);
  });
}
function openMemoryHighlight(id) {
  const m = (_memoriesData || []).find((x) => x.id === id);
  if (!m) {
    switchView('collections');
    loadCollectionsView().then(() => { if ((_memoriesData || []).some((x) => x.id === id)) openMemoryHighlight(id); });
    return;
  }
  const memKeyMap = {
    best_picks: 'mem_best_title',
    golden_hour: 'mem_golden_title',
    selfies: 'mem_selfie_title',
    bokeh: 'mem_bokeh_title',
    recent_places: 'mem_places_title',
  };
  const titleTxt = memKeyMap[m.id] ? tr(memKeyMap[m.id]) : (currentLang === 'th' ? m.title_th : m.title_en);
  _showCollectionDetail(titleTxt, (bd) => _photoGrid(bd, m.items));
}
function openCollectionCategory(key) {
  const C = _collectionsData || {};
  const titles = {
    pinned: '📌 ' + tr('col_pinned_title'),
    on_device: '📱 ' + tr('col_ondevice_title'),
    places: '📍 ' + tr('col_places_title'),
    albums: '📚 ' + tr('col_albums_title'),
    people_pets: '👥 ' + tr('col_people_title'),
    documents: '📄 ' + tr('col_docs_title'),
  };
  const build = (bd) => {
    const c = C[key] || {};
    if (key === 'pinned') {
      if (c.pinned_folder) {
        const b = _mkEl('button', 'btn btn-soft', '📂 ' + c.pinned_folder, 'display:block;width:100%;text-align:left;margin-bottom:8px;');
        b.type = 'button';
        b.onclick = () => openSecretaryFolder(c.pinned_folder);
        bd.appendChild(b);
      }
      _photoGrid(bd, c.items);
    } else if (key === 'on_device') {
      (c.folders || []).forEach((f) => {
        const row = _mkEl('div', 'list-row', null, 'cursor:pointer;');
        const b = _mkEl('div', 'list-body');
        b.appendChild(_mkEl('div', 'list-title', f.label || f.path));
        b.appendChild(_mkEl('div', 'list-sub', (f.photo_count || 0) + ' ' + tr('col_photos_unit') + ' • ' + f.path));
        row.appendChild(b);
        row.onclick = () => openSecretaryFolder(f.path);
        bd.appendChild(row);
      });
      if (!(c.folders || []).length) bd.appendChild(_mkEl('div', 'empty', tr('col_empty_folders')));
    } else if (key === 'places' || key === 'people_pets') {
      _groupList(bd, c.groups);
    } else if (key === 'albums') {
      (c.sessions || []).forEach((s) => {
        const row = _mkEl('div', 'list-row', null, 'cursor:pointer;');
        const b = _mkEl('div', 'list-body');
        b.appendChild(_mkEl('div', 'list-title', s.title));
        b.appendChild(_mkEl('div', 'list-sub', s.total_files + ' ' + tr('col_photos_unit') + ' • Best ' + s.best_count + ' • ' + s.timestamp));
        row.appendChild(b);
        row.onclick = () => loadSessionById(s.session_id, true);
        bd.appendChild(row);
      });
      if (!(c.sessions || []).length) bd.appendChild(_mkEl('div', 'empty', tr('col_empty_albums')));
    } else if (key === 'documents') {
      _photoGrid(bd, c.items);
    }
  };
  if (!Object.keys(C).length) {
    loadCollectionsView().then(() => openCollectionCategory(key));
    return;
  }
  _showCollectionDetail(titles[key] || key, build);
}

// ---------- Wrappers: keep Secretary silent during uploads, load Collections on tab switch ----------
const _origSwitchView89 = switchView;
switchView = function (name, opts) {
  _origSwitchView89(name, opts);
  if (name === 'collections') loadCollectionsView();
};
['uploadSelectedFiles', 'uploadGooglePhotosFiles'].forEach((fname) => {
  const orig = window[fname];
  if (typeof orig !== 'function') return;
  const wrapped = async function (el) {
    AiSecretary.beginUpload();
    try { return await orig(el); } finally { AiSecretary.endUpload(); }
  };
  try { window[fname] = wrapped; } catch (e) {}
});

function bootV89Ui() {
  const inp = document.getElementById('topSearchInput');
  if (inp) {
    inp.addEventListener('compositionstart', () => { AiSecretary._composing = true; AiSecretary.noteUserTyping(); });
    inp.addEventListener('compositionend', () => { AiSecretary._composing = false; AiSecretary.noteUserTyping(); });
  }
  document.addEventListener('click', (ev) => {
    const p = document.getElementById('topNotifPopover');
    if (p && p.classList.contains('open') && !p.contains(ev.target) && !(ev.target.closest && ev.target.closest('#btnTopBell'))) closeTopNotifications();
  });
  AiSecretary.syncAvatarDom();
  AiSecretary.loadProfileFromServer();
  loadCollectionsView();
  setTimeout(() => {
    const sp = document.getElementById('appSplashScreen');
    if (sp) sp.classList.add('hide');
  }, 900);
}

init();
AiSecretary.init();
bootV89Ui();
</script>

<style id="v1890-secretary-style">
/* --- v1.8.0.90 secretary voice & draggable patch --- */
#secretaryFloating, .secretary-panel, .ai-secretary-panel {
  min-width: 310px !important;
  max-width: 380px !important;
  resize: both;
  overflow: auto;
  z-index: 9500 !important;
  box-shadow: 0 12px 32px rgba(0,0,0,0.45) !important;
}
#secretaryDragHandle, .secretary-header {
  cursor: move !important;
  user-select: none;
}
.v1890-gender-bar {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  margin-left: 6px;
}
.v1890-gender-btn {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid rgba(255,255,255,0.28);
  background: rgba(15,23,42,0.55);
  color: #fff;
  font-size: 12px;
  cursor: pointer;
}
.v1890-gender-btn.active {
  background: #3b82f6;
  border-color: #60a5fa;
  font-weight: 600;
}
</style>
<script id="v1890-secretary-script">
(function() {
  const GENDER_KEY = "poai_tts_gender";
  const POS_KEY = "poai_secretary_pos";
  if (!localStorage.getItem(GENDER_KEY)) localStorage.setItem(GENDER_KEY, "female");

  function pickVoiceByGender(gender, langCode) {
    const voices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
    if (!voices || !voices.length) return null;
    const prefix = String(langCode || (typeof currentLang !== "undefined" && currentLang) || "th").slice(0, 2).toLowerCase();
    const matching = voices.filter(v => (v.lang || "").toLowerCase().startsWith(prefix));
    const pool = matching.length ? matching : voices;
    const femRe = /(เปรมวดี|premwadee|achara|female|woman|zira|aria|jenny|ava|emma|sonia|sara|kanya|narisa|xiaoxiao|nanami|sunhi|elvira|denise|katja|กานต)/i;
    const maleRe = /(นิวัฒน์|niwat|pattara|\bmale\b|\bman\b|david|mark|guy|christopher|roger|steffan|yunxi|yunjian|keita|injoon|alvaro|henri|conrad)/i;
    if (gender === "male") {
      return pool.find(v => maleRe.test(v.name) && !femRe.test(v.name)) || pool[0];
    }
    return pool.find(v => femRe.test(v.name) && !maleRe.test(v.name)) || pool[0];
  }

  window.__poaiSpeakLocked = function(text) {
    if (!window.speechSynthesis || !text) return;
    const doSpeak = () => {
      try {
        const g = (localStorage.getItem(GENDER_KEY) || "female").toLowerCase() === "male" ? "male" : "female";
        const uiLang = (typeof currentLang !== "undefined" && currentLang) ? String(currentLang).slice(0, 2).toLowerCase() : "th";
        const u = new SpeechSynthesisUtterance(String(text));
        const v = pickVoiceByGender(g, uiLang);
        const fallbackLocale = (typeof SEC_LOCALE_MAP !== "undefined" && SEC_LOCALE_MAP[uiLang]) ? SEC_LOCALE_MAP[uiLang] : "en-US";
        if (v) { u.voice = v; u.lang = v.lang || fallbackLocale; } else { u.lang = fallbackLocale; }
        u.rate = 1.0;
        u.pitch = g === "male" ? 0.92 : 1.08;
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(u);
      } catch (e) {}
    };
    if (window.speechSynthesis.getVoices().length) doSpeak();
    else window.speechSynthesis.onvoiceschanged = doSpeak;
  };

  function setupGenderButtons() {
    const searchBar = document.querySelector("header, .top-search-bar, #topSearchBar") || document.body;
    if (document.getElementById("v1890GenderBar")) return;
    const bar = document.createElement("span");
    bar.id = "v1890GenderBar";
    bar.className = "v1890-gender-bar";
    bar.innerHTML = '<button type="button" class="v1890-gender-btn" data-g="female"></button><button type="button" class="v1890-gender-btn" data-g="male"></button>';
    searchBar.appendChild(bar);
    const syncLabels = () => {
      const fBtn = bar.querySelector('.v1890-gender-btn[data-g="female"]');
      const mBtn = bar.querySelector('.v1890-gender-btn[data-g="male"]');
      if (fBtn) fBtn.textContent = (typeof tr === "function") ? tr("gender_female") : "👩 หญิง";
      if (mBtn) mBtn.textContent = (typeof tr === "function") ? tr("gender_male") : "👨 ชาย";
    };
    window._syncGenderBarLabels = syncLabels;
    const sync = () => {
      const cur = localStorage.getItem(GENDER_KEY) || "female";
      bar.querySelectorAll(".v1890-gender-btn").forEach(b => b.classList.toggle("active", b.dataset.g === cur));
    };
    bar.querySelectorAll(".v1890-gender-btn").forEach(b => {
      b.addEventListener("click", () => {
        const g = b.dataset.g === "male" ? "male" : "female";
        localStorage.setItem(GENDER_KEY, g);
        window._secVoiceGender = g;
        sync();
        const lang = (typeof currentLang !== "undefined" && currentLang) ? String(currentLang).toLowerCase() : "th";
        const msg = lang.startsWith("th")
          ? (g === "male" ? "สลับเป็นเสียงเลขาชายเรียบร้อยครับ" : "สลับเป็นเสียงเลขาหญิงเรียบร้อยค่ะ")
          : (g === "male" ? "Switched to male assistant voice." : "Switched to female assistant voice.");
        window.__poaiSpeakLocked(msg);
      });
    });
    syncLabels();
    sync();
  }

  function makeDraggable(el) {
    if (!el || el.dataset.poaiDraggable) return;
    el.dataset.poaiDraggable = "1";
    const saved = localStorage.getItem(POS_KEY);
    if (saved) {
      try {
        const p = JSON.parse(saved);
        el.style.position = "fixed";
        el.style.setProperty("position", "fixed", "important");
        el.style.setProperty("right", "auto", "important");
        el.style.setProperty("bottom", "auto", "important");
        el.style.setProperty("transform", "none", "important");
        el.style.setProperty("left", p.left + "px", "important");
        el.style.setProperty("top", p.top + "px", "important");
      } catch (e) {}
    }
    const handle = el.querySelector("#secretaryDragHandle, .secretary-header, h3, h4") || el;
    let dragging = false, sx = 0, sy = 0, ox = 0, oy = 0;
    handle.addEventListener("pointerdown", (ev) => {
      if (["BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(ev.target.tagName)) return;
      dragging = true;
      const r = el.getBoundingClientRect();
      sx = ev.clientX; sy = ev.clientY; ox = r.left; oy = r.top;
      el.style.position = "fixed";
      el.style.right = "auto";
      el.style.bottom = "auto";
      el.style.left = ox + "px";
      el.style.top = oy + "px";
    });
    window.addEventListener("pointermove", (ev) => {
      if (!dragging) return;
      const nx = Math.max(0, Math.min(window.innerWidth - 120, ox + (ev.clientX - sx)));
      const ny = Math.max(0, Math.min(window.innerHeight - 60, oy + (ev.clientY - sy)));
      el.style.setProperty("position", "fixed", "important");
      el.style.setProperty("right", "auto", "important");
      el.style.setProperty("bottom", "auto", "important");
      el.style.setProperty("transform", "none", "important");
      el.style.setProperty("left", nx + "px", "important");
      el.style.setProperty("top", ny + "px", "important");
    });
    window.addEventListener("pointerup", () => {
      if (!dragging) return;
      dragging = false;
      const r = el.getBoundingClientRect();
      localStorage.setItem(POS_KEY, JSON.stringify({ left: Math.round(r.left), top: Math.round(r.top) }));
    });
  }

  function init() {
    setupGenderButtons();
    const panel = document.querySelector("#secretaryFloating, .secretary-panel, .ai-secretary-panel");
    if (panel) makeDraggable(panel);
    document.addEventListener("click", (ev) => {
      const txt = (ev.target && ev.target.textContent || "").trim();
      if (panel && (txt.includes("ค่มือ") || txt.includes("Guide"))) {
        panel.style.display = "none";
      }
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
</script>


<style id="v1890-g3-style">
/* --- v1.8.0.90 group 3 modal & agy inbox patch --- */
/* 1) จัดหน้าต่าง Finalize / คืนฟลเดอร ให้อย่กึ่งกลางหน้าจอ ไม่ดนเมน้ายตัดขอบ */
#finalizeModal, .finalize-modal, #restoreModal, .modal-backdrop {
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  margin: 0 !important;
  display: flex;
  align-items: center !important;
  justify-content: center !important;
  z-index: 9999 !important;
  padding: 16px !important;
  box-sizing: border-box !important;
}
#finalizeModal > .modal-content,
#finalizeModal > div,
.finalize-modal > div {
  max-width: min(720px, 92vw) !important;
  max-height: 88vh !important;
  overflow-y: auto !important;
  margin: 0 auto !important;
}
/* 2) ย้ายปุ่ม AGY Inbox ไปมุมขวาบน ไม่ให้บังปุ่มล้างแคช */
#agyInboxBtn, .agy-inbox-btn, .agy-inbox-fab {
  position: fixed !important;
  top: 12px !important;
  right: 16px !important;
  bottom: auto !important;
  z-index: 9600 !important;
}
.v1890-cat-preview {
  margin: 10px 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgba(15, 23, 42, 0.55);
  border: 1px solid rgba(148, 163, 184, 0.35);
  font-size: 13px;
  color: #e2e8f0;
}
.v1890-cat-preview label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-right: 14px;
  cursor: pointer;
}
</style>
<script id="v1890-g3-script">
(function() {
  function injectFinalizeCategories() {
    const modal = document.querySelector("#finalizeModal, .finalize-modal");
    if (!modal || modal.querySelector(".v1890-cat-preview")) return;
    const box = document.createElement("div");
    box.className = "v1890-cat-preview";
    box.innerHTML =
      '<div style="font-weight:600;margin-bottom:6px;">📂 โฟลเดอร์ที่คัดแยกแล้ว (ตรวจสอบก่อนคืนรูป):</div>' +
      '<label><input type="checkbox" checked data-cat="travel"> ✈️ ท่องเที่ยว</label>' +
      '<label><input type="checkbox" checked data-cat="people"> 👤 บุคคล</label>' +
      '<label><input type="checkbox" checked data-cat="other"> 📁 อื่น ๆ</label>';
    const body = modal.querySelector(".modal-body, .modal-content") || modal;
    body.appendChild(box);
  }
  function init() {
    injectFinalizeCategories();
    const obs = new MutationObserver(() => injectFinalizeCategories());
    obs.observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
</script>





<script id="v1895-edge-tts-hook">
/* --- Unified Neural TTS hook (edge-tts /api/tts primary, Web Speech API fallback, autoplay queue) --- */
(function() {
  if (!window.speechSynthesis || window.__poaiUnifiedEdgeHooked) return;
  window.__poaiUnifiedEdgeHooked = true;

  const origSpeak = window.__poaiOrigSpeak || window.speechSynthesis.speak.bind(window.speechSynthesis);
  const origCancel = window.__poaiOrigCancel || window.speechSynthesis.cancel.bind(window.speechSynthesis);
  window.__poaiOrigSpeak = origSpeak;
  window.__poaiOrigCancel = origCancel;

  const GENDER_KEY = "poai_tts_gender";
  let currentAudio = null;
  let currentAbort = null;
  let currentObjectUrl = null;
  let speakSeq = 0;
  let _bubbleTimer = null;

  function _autoHideBubble(durationMs) {
    const b = document.getElementById("aiSecBubble");
    if (!b) return;
    clearTimeout(_bubbleTimer);
    _bubbleTimer = setTimeout(() => {
      b.style.display = "none";
      b.classList.remove("show", "active", "open");
    }, Math.max(1500, durationMs));
  }

  function stopAllAudio() {
    speakSeq += 1;
    clearTimeout(_bubbleTimer);
    if (currentAbort) {
      try { currentAbort.abort(); } catch (e) {}
      currentAbort = null;
    }
    if (currentAudio) {
      try {
        currentAudio.onended = null;
        currentAudio.onerror = null;
        currentAudio.pause();
        currentAudio.currentTime = 0;
      } catch (e) {}
      currentAudio = null;
    }
    if (currentObjectUrl) {
      try { URL.revokeObjectURL(currentObjectUrl); } catch (e) {}
      currentObjectUrl = null;
    }
    try { origCancel(); } catch (e) {}
  }

  function resolveGender() {
    const raw = String(localStorage.getItem(GENDER_KEY) || window._secVoiceGender || "female").toLowerCase();
    return raw === "male" ? "male" : "female";
  }

  function resolveLang(text) {
    const uiLang = (typeof currentLang !== "undefined" && currentLang)
      ? String(currentLang)
      : (localStorage.getItem("photoai_lang_v2") || "th");
    const base = uiLang.trim().toLowerCase().split("-")[0].split("_")[0] || "th";
    const hasThai = /[\u0E00-\u0E7F]/.test(text || "");
    if (hasThai) return "th";
    if (base === "th" && /^[A-Za-z0-9\s.,!?'"():;\-\/]+$/.test((text || "").trim())) return "en";
    return base;
  }

  function fixThaiPronunciation(t) {
    return String(t || "")
      .replace(/ผู้หญิง/g, "หญิง")
      .replace(/ผู้ชาย/g, "ชาย");
  }

  function pickFallbackVoice(langCode, gender) {
    const voices = window.speechSynthesis.getVoices() || [];
    if (!voices.length) return null;
    const prefix = langCode === "th" ? "th" : (langCode || "en");
    const pool = voices.filter(v => (v.lang || "").toLowerCase().startsWith(prefix));
    const candidates = pool.length ? pool : voices;
    const femRe = /(เปรมวดี|premwadee|achara|female|woman|zira|aria|jenny|ava|emma|sonia|sara|kanya|narisa|xiaoxiao|nanami|sunhi|elvira|denise|katja)/i;
    const maleRe = /(นิวัฒน์|niwat|pattara|\bmale\b|\bman\b|david|mark|guy|christopher|roger|steffan|yunxi|yunjian|keita|injoon|alvaro|henri|conrad)/i;
    if (gender === "male") {
      return candidates.find(v => maleRe.test(v.name) && !femRe.test(v.name)) || candidates[0];
    }
    return candidates.find(v => femRe.test(v.name) && !maleRe.test(v.name)) || candidates[0];
  }

  function fallbackWebSpeech(utterance, langCode, gender, reason) {
    console.warn("[EDGE-TTS FALLBACK]", reason);
    try {
      const v = pickFallbackVoice(langCode, gender);
      if (v) {
        utterance.voice = v;
        utterance.lang = v.lang || (langCode === "th" ? "th-TH" : "en-US");
      } else {
        utterance.lang = langCode === "th" ? "th-TH" : "en-US";
      }
      utterance.pitch = gender === "male" ? 0.90 : 1.08;
      utterance.rate = 1.02;
      if (window.speechSynthesis.paused) window.speechSynthesis.resume();
      origSpeak(utterance);
    } catch (e) {
      if (utterance && typeof utterance.onerror === "function") {
        try { utterance.onerror({ error: "fallback-failed" }); } catch (_) {}
      }
    }
  }

  window.speechSynthesis.cancel = stopAllAudio;

  window.speechSynthesis.speak = function(utterance) {
    if (!utterance) return;
    stopAllAudio();
    const mySeq = speakSeq;

    try {
      if (utterance.text) {
        utterance.text = fixThaiPronunciation(utterance.text);
      }
      const text = (utterance.text ? String(utterance.text) : "").trim();
      if (!text) return;

      const gender = resolveGender();
      const lang = resolveLang(text);

      if (typeof navigator !== "undefined" && navigator.onLine === false) {
        return fallbackWebSpeech(utterance, lang, gender, "navigator.onLine=false");
      }

      const ttsHeaders = {};
      try { if (typeof savedSessionToken !== 'undefined' && savedSessionToken) ttsHeaders['X-Session-Token'] = savedSessionToken; } catch (e) {}
      const url = "/api/tts?lang=" + encodeURIComponent(lang) + "&gender=" + encodeURIComponent(gender) + "&text=" + encodeURIComponent(text);
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      currentAbort = controller;
      const timer = controller ? setTimeout(() => controller.abort(), 4500) : null;

      fetch(url, controller ? { signal: controller.signal, headers: ttsHeaders } : { headers: ttsHeaders })
        .then(resp => {
          if (timer) clearTimeout(timer);
          if (mySeq !== speakSeq) return null;
          if (!resp.ok) throw new Error("TTS HTTP " + resp.status);
          return resp.blob();
        })
        .then(blob => {
          if (!blob || mySeq !== speakSeq) return;
          if (blob.size === 0) throw new Error("Empty TTS audio");
          const objUrl = URL.createObjectURL(blob);
          currentObjectUrl = objUrl;
          const audio = new Audio(objUrl);
          currentAudio = audio;

          const cleanup = () => {
            if (currentObjectUrl === objUrl) {
              try { URL.revokeObjectURL(objUrl); } catch (e) {}
              currentObjectUrl = null;
            }
            if (currentAudio === audio) currentAudio = null;
          };

          audio.onended = () => {
            cleanup();
            _autoHideBubble(1200);
            if (mySeq === speakSeq && typeof utterance.onend === "function") {
              try { utterance.onend({}); } catch (e) {}
            }
          };
          audio.onerror = () => {
            cleanup();
            if (mySeq === speakSeq) {
              fallbackWebSpeech(utterance, lang, gender, "HTMLAudioElement error");
            }
          };

          return audio.play().then(() => {
            if (mySeq !== speakSeq) {
              try { audio.pause(); } catch (e) {}
              cleanup();
              return;
            }
            if (typeof utterance.onstart === "function") {
              try { utterance.onstart({}); } catch (e) {}
            }
          });
        })
        .catch(err => {
          if (timer) clearTimeout(timer);
          if (mySeq !== speakSeq) return;
          if (err && err.name === "AbortError" && currentAbort !== controller) return;
          if (err && err.name === "NotAllowedError") {
            console.info("[EDGE-TTS] Autoplay blocked until first user gesture; queuing greeting.");
            const isDesktopApp = (window.location.search.includes("desktop=1") || ((location.hostname === "127.0.0.1" || location.hostname === "localhost") && !("ontouchstart" in window)));
            if (typeof AiSecretary !== "undefined" && AiSecretary) {
              AiSecretary._pendingAutoplayText = text;
              AiSecretary._pendingAutoplayState = AiSecretary._pendingAutoplayState || "welcome";
              if (typeof AiSecretary.showBubble === "function") {
                if (isDesktopApp) {
                  AiSecretary.showBubble(text, "", 0);
                } else {
                  const p = (typeof getSecPack === "function") ? getSecPack(lang) : null;
                  const btnLabel = (p && p.tapForSound) ? p.tapForSound : (lang === "th" ? "🔊 แตะเพื่อเปิดเสียง" : "🔊 Tap for voice");
                  const btnHtml = `<button type="button" class="btn btn-primary" style="padding:5px 10px;font-size:0.73rem;" onclick="AiSecretary.playPendingGreeting()">${btnLabel}</button>`;
                  AiSecretary.showBubble(text, btnHtml, 0);
                }
              }
            }
            if (typeof utterance.onerror === "function") {
              try { utterance.onerror({ error: "not-allowed" }); } catch (e) {}
            }
            return;
          }
          fallbackWebSpeech(utterance, lang, gender, err && err.message ? err.message : err);
        });
      return;
    } catch (e) {
      fallbackWebSpeech(utterance, resolveLang(utterance.text || ""), resolveGender(), e);
    }
  };
})();
</script>


<script>
// Real-time search under the top search box
(function() {
  let _rtTimer = null;
  document.addEventListener("input", function(e) {
    const el = e.target;
    if (!el || el.tagName !== "INPUT") return;
    const ph = (el.getAttribute("placeholder") || "").toLowerCase();
    const isSearchBox = (el.id && el.id.toLowerCase().includes("search")) || ph.includes("ค้นหา") || ph.includes("บเก้");
    if (!isSearchBox) return;
    const q = (el.value || "").trim();
    clearTimeout(_rtTimer);
    if (!q) {
      const box = document.getElementById("aiSecSearchResults");
      if (box) box.style.display = "none";
      return;
    }
    _rtTimer = setTimeout(() => {
      if (typeof window.runSecretarySearch === "function") {
        window.runSecretarySearch(q);
      } else if (typeof window.askSecretarySearch === "function") {
        window.askSecretarySearch(q);
      }
    }, 350);
  });
})();
</script>

</body>
</html>
""".replace("__CATEGORIES_JSON__", json.dumps(CATEGORY_META, ensure_ascii=False)).replace(
    "__GUIDE_TOPBAR_LABELS_JSON__", json.dumps(get_guide_topbar_labels(), ensure_ascii=False)
).replace(
    "__GUIDE_SYNONYMS_JSON__", json.dumps(GUIDE_SYNONYMS, ensure_ascii=False)
).replace(
    "__APP_VERSION__", config.APP_VERSION_NAME
).replace(
    "__APP_EDITION__",
    "Windows 32-bit" if config.IS_32BIT else ("Windows 64-bit" if os.name == "nt" else "Desktop Edition"),
)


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


def _open_speech_settings_native() -> tuple[bool, str]:
    """Open OS Speech / TTS voice settings (ms-settings:speech on Windows)."""
    try:
        if os.name == "nt":
            os.startfile("ms-settings:speech")  # type: ignore[attr-defined]
            return True, "Opened Windows Speech Settings (ms-settings:speech)"
        if sys.platform == "darwin":
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.universalaccess?SpokenContent"])
            return True, "Opened macOS Spoken Content Settings"
        return False, "Speech settings shortcut is only supported on Windows/macOS desktop"
    except Exception as exc:
        return False, f"Cannot open speech settings: {exc}"


def make_handler(state: MobileAppState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_security_headers(self) -> None:
            for hdr_name, hdr_val in SECURITY_HTTP_HEADERS.items():
                self.send_header(hdr_name, hdr_val)

        def _send_json(self, obj: Any, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200, cache_control: str = "no-store") -> None:
            self.send_response(status)
            self._send_security_headers()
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

        def _server_port(self) -> int:
            return int(getattr(self.server, "server_port", 0) or getattr(state, "port", 8080) or 8080)

        def _is_valid_host_header(self) -> bool:
            host_hdr = str(self.headers.get("Host") or "").strip().lower()
            if not host_hdr:
                return False
            p = self._server_port()
            allowed = {f"127.0.0.1:{p}", f"localhost:{p}", f"[::1]:{p}"}
            if p == 80:
                allowed.update({"127.0.0.1", "localhost", "[::1]"})
            return host_hdr in allowed

        def _is_valid_origin_header(self) -> bool:
            origin = str(self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True
            p = self._server_port()
            allowed = {f"http://127.0.0.1:{p}", f"http://localhost:{p}", f"http://[::1]:{p}"}
            if p == 80:
                allowed.update({"http://127.0.0.1", "http://localhost", "http://[::1]"})
            return origin in allowed

        def _extract_session_token(self, parsed: Any) -> str:
            tok = str(self.headers.get("X-Session-Token") or "").strip()
            if tok:
                return tok
            auth = str(self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            qs = parse_qs(parsed.query)
            qtok = qs.get("token", [""])[0]
            return str(qtok or "").strip()

        def _require_security_checks(self, parsed: Any, *, check_origin: bool = False, require_token: bool = True) -> bool:
            if not self._is_valid_host_header():
                self._send_json({"ok": False, "error": "forbidden_host", "message": "Invalid Host header"}, status=HTTPStatus.FORBIDDEN)
                return False
            if check_origin and not self._is_valid_origin_header():
                self._send_json({"ok": False, "error": "forbidden_origin", "message": "Cross-origin POST blocked"}, status=HTTPStatus.FORBIDDEN)
                return False
            if require_token:
                expected = str(getattr(state, "session_token", "") or "")
                provided = self._extract_session_token(parsed)
                if not expected or not provided or not secrets.compare_digest(provided, expected):
                    self._send_json({"ok": False, "error": "unauthorized", "message": "Invalid or missing session token"}, status=HTTPStatus.UNAUTHORIZED)
                    return False
            return True

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            is_api = path.startswith("/api/")
            if not self._require_security_checks(parsed, check_origin=False, require_token=(is_api and path != "/api/health")):
                return

            if path == "/" or path == "/index.html":
                html = _render_mobile_html(session_token=state.session_token)
                self._send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/locales":
                self._send_json({"ok": True, "locales": _load_external_locales()})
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
            if path == "/api/tts":
                tts_lang = "th"
                tts_gender = "female"
                try:
                    tts_text = (qs.get("text", [""])[0] or "").strip()
                    tts_lang = (qs.get("lang", ["th"])[0] or "th").strip()
                    tts_gender = (qs.get("gender", ["female"])[0] or "female").strip()
                    if not tts_text:
                        self.send_response(400)
                        self.end_headers()
                        return
                    mp3_bytes = _generate_edge_tts_mp3(tts_text, gender=tts_gender, lang=tts_lang)
                    if not mp3_bytes:
                        print(f"[TTS API WARN] empty mp3 for lang={tts_lang!r} gender={tts_gender!r}")
                        self._send_json({"ok": False, "fallback": "web_speech", "error": "empty_mp3"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(mp3_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(mp3_bytes)
                except Exception as e:
                    print(f"[TTS API ERR] lang={tts_lang!r} gender={tts_gender!r} err={e!r}")
                    self._send_json({"ok": False, "fallback": "web_speech", "error": str(e)}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            if path == "/api/health":
                self._send_json({
                    "ok": True,
                    "service": "PhotoOrganizerAI-Mobile",
                    "version": config.APP_VERSION_NAME,
                    "arch": "32bit" if config.IS_32BIT else "64bit",
                })
                return
            if path == "/api/quick-folders":
                self._send_json({
                    "folders": _discover_quick_folders(),
                    "default_output_dir": _default_output_dir(),
                    "is_desktop": state.is_desktop,
                })
                return
            if path == "/api/secretary/profile":
                self._send_json(state.get_secretary_profile_payload())
                return
            if path == "/api/collections/overview":
                self._send_json(state.get_collections_overview_payload())
                return
            if path == "/api/folder/full-count":
                req_path = unquote(qs.get("path", [""])[0]).strip()
                p = Path(req_path) if req_path else None
                if p is None or not p.exists() or not p.is_dir():
                    self._send_json({"ok": False, "error": "ไม่พบโฟลเดอร์ที่ระบุ"}, status=404)
                    return
                t0 = time.monotonic()
                direct_cnt = 0
                try:
                    for entry in p.iterdir():
                        if not entry.name.startswith(".") and entry.is_file() and is_supported_image_file(entry):
                            direct_cnt += 1
                except OSError:
                    pass
                rec_cnt, _ = _count_images_with_status(
                    p, 0, max_depth=None, time_budget_sec=0.0, max_count=10_000_000
                )
                elapsed_ms = int(round((time.monotonic() - t0) * 1000.0))
                self._send_json({
                    "ok": True,
                    "path": str(p),
                    "photo_count": direct_cnt,
                    "recursive_photo_count": max(direct_cnt, rec_cnt),
                    "recursive_count_approx": False,
                    "elapsed_ms": elapsed_ms,
                })
                return
            if path == "/api/browse":
                req_path = unquote(qs.get("path", ["__ROOT__" if os.name == "nt" else "__ROOT__"])[0])
                full_count_req = qs.get("full_count", ["0"])[0] in ("1", "true", "yes")
                if req_path in ("__ROOT__", "__ALBUMS__"):
                    if os.name == "nt":
                        subdirs = _list_windows_drives_and_standard_folders()
                        self._send_json({
                            "path": "__ROOT__",
                            "subdirs": subdirs,
                            "photo_count": 0,
                            "recursive_photo_count": 0,
                            "recursive_count_approx": False,
                            "sample_photos": [],
                            "other_files_count": 0,
                            "is_desktop": True,
                        })
                        return
                    else:
                        albums = _discover_quick_folders()
                        any_approx = any(bool(a.get("photo_count_approx")) for a in albums)
                        subdirs = [
                            {
                                "name": a.get("label") or Path(a["path"]).name,
                                "path": a["path"],
                                "icon": "🖼",
                                "sub": _format_photo_count(int(a.get("photo_count", 0)), bool(a.get("photo_count_approx"))),
                                "photo_count": int(a.get("photo_count", 0)),
                                "photo_count_approx": bool(a.get("photo_count_approx")),
                            }
                            for a in albums
                        ]
                        self._send_json({
                            "path": "__ROOT__",
                            "subdirs": subdirs,
                            "photo_count": 0,
                            "recursive_photo_count": sum(int(a.get("photo_count", 0)) for a in albums),
                            "recursive_count_approx": any_approx,
                            "sample_photos": [],
                            "other_files_count": 0,
                            "is_desktop": False,
                        })
                        return
                p = Path(req_path)
                if not p.exists() or not p.is_dir():
                    if os.name == "nt":
                        subdirs = _list_windows_drives_and_standard_folders()
                        self._send_json({"path": "__ROOT__", "subdirs": subdirs, "photo_count": 0, "recursive_photo_count": 0, "recursive_count_approx": False, "sample_photos": [], "other_files_count": 0, "is_desktop": True})
                        return
                    p = Path("/storage/emulated/0") if Path("/storage/emulated/0").exists() else Path.home()
                subdirs = []
                sample_photos: list[dict[str, str]] = []
                state.register_browsed_dir(p)
                photo_count = 0
                other_files_count = 0
                try:
                    for entry in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                        if entry.name.startswith("."):
                            continue
                        if entry.is_dir():
                            if entry.name.lower() in _SKIP_SCAN_DIR_NAMES:
                                continue
                            subdirs.append({"name": entry.name, "path": str(entry)})
                        elif entry.is_file():
                            if is_supported_image_file(entry):
                                photo_count += 1
                                if len(sample_photos) < 24:
                                    sample_photos.append({"name": entry.name, "path": str(entry)})
                            else:
                                other_files_count += 1
                except OSError:
                    pass
                rec_cnt, rec_approx = _count_images_with_status(
                    p,
                    0,
                    max_depth=None,
                    time_budget_sec=0.0 if full_count_req else 0.35,
                    max_count=10_000_000 if full_count_req else 99999,
                )
                recursive_photo_count = max(photo_count, rec_cnt)
                self._send_json({
                    "path": str(p),
                    "subdirs": subdirs,
                    "photo_count": photo_count,
                    "recursive_photo_count": recursive_photo_count,
                    "recursive_count_approx": False if full_count_req else bool(rec_approx),
                    "sample_photos": sample_photos,
                    "other_files_count": other_files_count,
                    "is_desktop": state.is_desktop,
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
            if path == "/api/resume/latest":
                self._send_json(state.get_latest_unfinished_checkpoint_payload())
                return
            if path == "/api/wishlist":
                self._send_json(state.get_wishlist_payload())
                return
            if path == "/api/gallery":
                cat = qs.get("category", [config.FOLDER_BLURRY_OR_CLOSED_EYES])[0]
                page = int(qs.get("page", ["1"])[0])
                page_size = int(qs.get("page_size", ["60"])[0])
                blur_type = qs.get("blur_type", ["all"])[0]
                month_filter = qs.get("month", ["all"])[0]
                self._send_json(state.get_gallery_payload(cat, page=page, page_size=page_size, blur_type=blur_type, month_filter=month_filter))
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
            if path == "/api/events":
                q: queue.Queue = queue.Queue(maxsize=32)
                with state._sse_lock:
                    state._sse_clients.append(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    hello = json.dumps({"ok": True, "sync_ver": state.sync_ver}, ensure_ascii=False)
                    self.wfile.write(f"event: connected\ndata: {hello}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            ev_type, ev_payload = q.get(timeout=15)
                            raw_ev = json.dumps(ev_payload, ensure_ascii=False)
                            self.wfile.write(f"event: {ev_type}\ndata: {raw_ev}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with state._sse_lock:
                        try:
                            state._sse_clients.remove(q)
                        except ValueError:
                            pass
                return
            if path == "/api/thumb":
                fp = unquote(qs.get("path", [""])[0])
                size = max(80, min(1600, int(qs.get("size", ["320"])[0])))
                if state.is_allowed_media_path(fp, allow_video=False) is None:
                    self._send_json({"error": "forbidden or not found"}, status=HTTPStatus.FORBIDDEN if Path(fp).is_file() else HTTPStatus.NOT_FOUND)
                    return
                data = state.get_thumbnail_bytes(fp, size=size)
                if data is None:
                    self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(data, "image/jpeg", cache_control="private, max-age=300")
                return
            if path == "/api/download":
                fp = unquote(qs.get("path", [""])[0])
                p = state.is_allowed_media_path(fp, allow_video=True)
                if p is None:
                    self._send_json({"error": "forbidden or not found"}, status=HTTPStatus.FORBIDDEN if Path(fp).is_file() else HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                file_len = p.stat().st_size
                self.send_response(200)
                self._send_security_headers()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
                self.send_header("Content-Length", str(file_len))
                self.end_headers()
                with p.open("rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return
            if path == "/api/download-apk":
                manifest_apk_name = ""
                manifest_ver = config.APP_VERSION_NAME
                for mf_c in (config.BASE_DIR / "update.json", config.RESOURCE_DIR / "update.json"):
                    if mf_c.is_file():
                        try:
                            mf_doc = json.loads(mf_c.read_text(encoding="utf-8"))
                            manifest_apk_name = str(mf_doc.get("apkFileName") or "").strip()
                            if mf_doc.get("versionName"):
                                manifest_ver = str(mf_doc["versionName"]).lstrip("vV").strip()
                            break
                        except Exception:
                            pass
                dist_dir = config.BASE_DIR / "android-app" / "dist"
                dl_dir = Path("/storage/emulated/0/Download")
                apk_candidates: list[Path] = []
                if manifest_apk_name:
                    apk_candidates.extend([dist_dir / manifest_apk_name, dl_dir / manifest_apk_name])
                for scan_dir in (dist_dir, dl_dir):
                    if scan_dir.is_dir():
                        versioned = sorted(
                            scan_dir.glob("PhotoOrganizerAI-v*.apk"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True,
                        )
                        apk_candidates.extend(versioned)
                apk_candidates.extend([
                    dist_dir / "PhotoOrganizerAI.apk",
                    dl_dir / "PhotoOrganizerAI.apk",
                ])
                apk_file = next((c for c in apk_candidates if c.is_file()), None)
                if apk_file is None:
                    self._send_json({"error": "APK not built yet"}, status=HTTPStatus.NOT_FOUND)
                    return
                if apk_file.name.startswith("PhotoOrganizerAI-v") and apk_file.name.endswith(".apk"):
                    download_name = apk_file.name
                elif manifest_apk_name and manifest_apk_name.endswith(".apk"):
                    download_name = manifest_apk_name
                else:
                    clean_ver = re.sub(r"[^0-9A-Za-z._-]", "", manifest_ver or config.APP_VERSION_NAME)
                    download_name = f"PhotoOrganizerAI-v{clean_ver}.apk" if clean_ver else "PhotoOrganizerAI.apk"
                data = apk_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.android.package-archive")
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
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
                        "apkFileName": f"PhotoOrganizerAI-v{config.APP_VERSION_NAME}.apk",
                        "downloadUrl": config.UPDATE_REPO_URL,
                        "requires_reinstall": True,
                        "min_compatible_version_code": config.MIN_COMPATIBLE_VERSION_CODE,
                        "reinstall_notice": config.REINSTALL_NOTICE,
                        "notes": f"PhotoOrganizerAI v{config.APP_VERSION_NAME}",
                    })
                return
            if path == "/api/update/status":
                req_plat = _detect_client_platform_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_platform=(qs.get("platform", [""])[0] or ""),
                    fallback_host=_detect_host_platform(),
                )
                req_arch = _detect_client_arch_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_arch=(qs.get("arch", [""])[0] or ""),
                    fallback_arch=_detect_windows_os_arch(),
                )
                client_ip = (self.client_address[0] if self.client_address else "")
                is_remote = client_ip not in ("127.0.0.1", "::1", "localhost", "")
                self._send_json(state.get_update_status(client_platform=req_plat, is_remote_client=is_remote, client_arch=req_arch))
                return
            if path == "/api/geo-lang":
                self._send_json(state.get_geo_language())
                return
            if path == "/api/external/drives":
                self._send_json({"drives": _discover_external_drives(state.session_imported_paths), "has_android_saf": False})
                return
            if path == "/api/external/connect-info":
                self._send_json(state.get_connect_info())
                return
            if path == "/api/cloud/status":
                self._send_json(state.get_cloud_status())
                return
            if path == "/api/cloud/google-oauth":
                self._send_json(state.get_google_oauth_config())
                return
            if path == "/api/cloud/remotes":
                self._send_json(state.get_cloud_remotes())
                return
            if path == "/api/guide/content":
                lang = unquote(qs.get("lang", ["th"])[0])
                self._send_json(state.get_user_guide(lang=lang))
                return
            if path == "/api/guide/search":
                q = unquote(qs.get("q", [""])[0])
                lang = unquote(qs.get("lang", ["th"])[0])
                self._send_json(state.search_user_guide(query=q, lang=lang))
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
            is_api = path.startswith("/api/")
            if not self._require_security_checks(parsed, check_origin=True, require_token=(is_api and path != "/api/health")):
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if 0 < length <= 65536:
                        self.rfile.read(length)
                except Exception:
                    pass
                return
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
                ctype = str(self.headers.get("Content-Type", "") or "")
                res = state.save_uploaded_photo(device, folder, filename, raw, content_type=ctype)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            body = self._read_json()

            if path == "/api/cloud/install-rclone":
                try:
                    res = state.install_rclone()
                except Exception as exc:
                    detail = redact_secrets(f"{type(exc).__name__}: {exc}")
                    res = {
                        "ok": False,
                        "installed": False,
                        "binary_path": "",
                        "version": "",
                        "error": detail,
                        "message": f"ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: {detail}",
                    }
                if not res.get("ok") and not str(res.get("message") or "").strip():
                    detail = str(res.get("error") or "ไม่ทราบสาเหตุ")
                    res["error"] = detail
                    res["message"] = f"ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: {detail}"
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/cloud/google-oauth":
                res = state.save_google_oauth_config(body)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/cloud/remotes/connect":
                res = state.connect_cloud_remote(body)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/cloud/remotes/delete":
                res = state.delete_cloud_remote(body)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/cloud/scan":
                res = state.scan_cloud_remote(
                    remote_name=str(body.get("remote", "") or ""),
                    subpath=str(body.get("subpath", "") or ""),
                    max_files=int(body.get("max_files", 2000) or 2000),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/cloud/stop-server":
                res = state.stop_cloud_server(body)
                self._send_json(res, status=200)
                return
            if path == "/api/cloud/google-photos/takeout-inspect":
                res = state.inspect_google_takeout_folder(str(body.get("path", "") or ""))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/guide/search":
                q = str(body.get("query", body.get("q", "")) or "")
                lang = str(body.get("lang", "th") or "th")
                use_ai = bool(body.get("use_ai_api", True))
                res = state.search_user_guide(query=q, lang=lang, use_ai_api=use_ai)
                self._send_json(res, status=200)
                return
            if path == "/api/wishlist":
                q = str(body.get("query", "") or "")
                lang = str(body.get("lang", "th") or "th")
                res = state.add_wishlist_payload(query=q, lang=lang)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/wishlist/delete":
                res = state.delete_wishlist_payload(
                    item_id=int(body.get("id", -1)),
                    clear_all=bool(body.get("clear_all", False)),
                )
                self._send_json(res, status=200)
                return
            if path == "/api/resume/dismiss":
                res = state.dismiss_checkpoint_payload(str(body.get("input_dir", "") or ""))
                self._send_json(res, status=200)
                return
            if path == "/api/gallery/speed-review":
                res = state.perform_speed_review_action(body)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/external/lan-toggle":
                res = state.set_lan_enabled(bool(body.get("enabled", False)))
                self._send_json(res)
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
            if path == "/api/gallery/action-preview":
                res = state.preview_gallery_action(
                    str(body.get("category", "")),
                    str(body.get("action", "")),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/gallery/action":
                res = state.perform_gallery_action(
                    str(body.get("category", "")),
                    str(body.get("action", "")),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/collections/refresh-index":
                _req_lang = str(body.get("lang", "") or "th").strip() or "th"
                _allow_net = bool(body.get("allow_network_geocode", True))
                res = state.refresh_collections_index(
                    max_gps=350,
                    max_faces=200,
                    allow_network_geocode=False,
                    lang=_req_lang,
                    time_budget_sec=3.0,
                )
                bg_started = False
                if _allow_net:
                    bg_started = state.start_background_geocode_enrich(
                        lang=_req_lang,
                        max_unique_coords=25,
                        time_budget_sec=10.0,
                    )
                res["network_enrich_started"] = bg_started
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/secretary/profile":
                res = state.save_secretary_profile_payload(body)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/secretary/search":
                _raw_q = str(body.get("query", "") or "")
                _sess = str(body.get("session_key", "default") or "default")
                _act_dir = str(body.get("active_input_dir", "") or state.current_input_dir or "")
                _lim = int(body.get("limit", 5000) or 5000)
                _req_lang = str(body.get("lang", "") or "").strip() or None
                res = state.secretary_search.search(
                    query=_raw_q,
                    session_key=_sess,
                    active_input_dir=_act_dir,
                    limit=_lim,
                    lang=_req_lang,
                )
                if not res.get("items"):
                    try:
                        from smart_search_helper import generate_candidate_queries, learn_alias, log_unmatched_query
                        _found_alt = False
                        for _cand in generate_candidate_queries(_raw_q, allow_online=False)[:2]:
                            _alt = state.secretary_search.search(
                                query=_cand,
                                session_key=_sess,
                                active_input_dir=_act_dir,
                                limit=_lim,
                                lang=_req_lang,
                                allow_siglip=False,
                                allow_fs_fallback=False,
                            )
                            if _alt.get("items"):
                                learn_alias(_raw_q, _cand)
                                res = _alt
                                _found_alt = True
                                break
                        if not _found_alt:
                            log_unmatched_query(_raw_q)
                    except Exception:
                        pass
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/secretary/action":
                res = state.secretary_search.execute_action(
                    action=str(body.get("action", "") or ""),
                    paths=body.get("paths"),
                    target_folder=str(body.get("target_folder", "") or ""),
                    action_mode=str(body.get("action_mode", "copy") or "copy"),
                    session_key=str(body.get("session_key", "default") or "default"),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/organize/finalize-preview":
                res = state.preview_finalize_output(
                    input_dir=str(body.get("input_dir", "") or ""),
                    output_dir=str(body.get("output_dir", "") or ""),
                    strategy=str(body.get("strategy", "return_all") or "return_all"),
                    split_categories=body.get("split_categories"),
                    target_new_folder=body.get("target_new_folder"),
                    use_date=bool(body.get("use_date", False)),
                    use_location=bool(body.get("use_location", False)),
                    use_person=bool(body.get("use_person", False)),
                    multi_face_mode=str(body.get("multi_face_mode", "family_group") or "family_group"),
                    file_action=str(body.get("file_action", "move") or "move"),
                    return_unselected=bool(body.get("return_unselected", True)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/organize/finalize":
                res = state.finalize_output_to_source(
                    input_dir=str(body.get("input_dir", "") or ""),
                    output_dir=str(body.get("output_dir", "") or ""),
                    strategy=str(body.get("strategy", "return_all") or "return_all"),
                    split_categories=body.get("split_categories"),
                    target_new_folder=body.get("target_new_folder"),
                    use_date=bool(body.get("use_date", False)),
                    use_location=bool(body.get("use_location", False)),
                    use_person=bool(body.get("use_person", False)),
                    multi_face_mode=str(body.get("multi_face_mode", "family_group") or "family_group"),
                    file_action=str(body.get("file_action", "move") or "move"),
                    return_unselected=bool(body.get("return_unselected", True)),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/action/undo":
                res = state.undo_last_action()
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/organize/last-transaction":
                tx = load_last_organize_transaction()
                self._send_json({
                    "ok": True,
                    "has_transaction": bool(tx and tx.get("ops")),
                    "transaction": {
                        "timestamp": tx.get("timestamp", ""),
                        "strategy": tx.get("strategy", ""),
                        "op_count": len(tx.get("ops") or []),
                    } if tx else None,
                })
                return
            if path in ("/api/feedback/save", "/api/feedback/send"):
                try:
                    import re as _fb_re
                    import urllib.parse as _fb_parse
                    import urllib.request as _fb_req

                    def _clean_fb_text(val: Any, max_len: int) -> str:
                        s = str(val or "")
                        s = _fb_re.sub(r"<\s*script[^>]*>.*?<\s*/\s*script\s*>", "", s, flags=_fb_re.IGNORECASE | _fb_re.DOTALL)
                        s = _fb_re.sub(r"<[^>]+>", "", s)
                        return s.strip()[:max_len]

                    ts = time.strftime("%Y%m%d_%H%M%S")
                    raw_cat = str(body.get("category", "bug") or "bug").strip().lower()
                    safe_cat = raw_cat if raw_cat in ("bug", "feature", "other") else "other"
                    include_diag = bool(body.get("include_diagnostics", True))
                    safe_diag = None
                    if include_diag and isinstance(body.get("diagnostics"), dict):
                        raw_d = body["diagnostics"]
                        safe_diag = {
                            "app_version": _clean_fb_text(raw_d.get("app_version", config.APP_VERSION), 32),
                            "language": _clean_fb_text(raw_d.get("language", "th"), 16),
                            "run_state": _clean_fb_text(raw_d.get("run_state", "idle"), 32),
                            "active_mode": _clean_fb_text(raw_d.get("active_mode", "copy"), 32),
                            "platform": _clean_fb_text(raw_d.get("platform", ""), 64),
                            "total_files": int(raw_d.get("total_files", 0) or 0),
                            "processed_files": int(raw_d.get("processed_files", 0) or 0),
                            "timestamp": _clean_fb_text(raw_d.get("timestamp", ""), 48),
                        }
                    payload = {
                        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "app_version": config.APP_VERSION,
                        "category": safe_cat,
                        "title": _clean_fb_text(body.get("title", ""), 200),
                        "description": _clean_fb_text(body.get("description", ""), 4000),
                        "include_diagnostics": include_diag,
                        "diagnostics": safe_diag,
                    }

                    delivered_via = "local_queue"
                    # 1. Try Developer Webhook if configured
                    webhook_url = str(getattr(config, "FEEDBACK_WEBHOOK_URL", "") or "").strip()
                    if webhook_url.startswith("https://"):
                        try:
                            req = _fb_req.Request(
                                webhook_url,
                                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                headers={"Content-Type": "application/json", "User-Agent": "PhotoOrganizerAI"},
                                method="POST",
                            )
                            with _fb_req.urlopen(req, timeout=6) as resp:
                                if 200 <= getattr(resp, "status", 200) < 300:
                                    delivered_via = "webhook"
                        except Exception:
                            pass

                    # 2. Try Google Drive Developer Feedback Inbox if mounted
                    if delivered_via == "local_queue":
                        for gd_root in (Path("G:/ไดรฟ์ของฉัน/PhotoOrganizerAI_Feedback"), Path("G:/My Drive/PhotoOrganizerAI_Feedback")):
                            if gd_root.parent.exists():
                                try:
                                    gd_root.mkdir(parents=True, exist_ok=True)
                                    (gd_root / f"feedback_{ts}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                                    delivered_via = "gdrive_inbox"
                                    break
                                except Exception:
                                    pass

                    # 3. Always keep internal queue copy + build mailto fallback
                    fb_dir = (getattr(config, "APP_PROFILE_DIR", None) or (Path.cwd() / "_app_profile")) / "feedback"
                    fb_dir.mkdir(parents=True, exist_ok=True)
                    out_file = fb_dir / f"feedback_{ts}.json"
                    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

                    dev_email = str(getattr(config, "FEEDBACK_DEVELOPER_EMAIL", "kaew957@gmail.com") or "kaew957@gmail.com")
                    subj = _fb_parse.quote(f"[PhotoOrganizerAI {safe_cat}] {payload['title'] or 'Feedback'}")
                    body_txt = _fb_parse.quote(f"{payload['description']}\n\nVersion: {payload['app_version']}")
                    mailto_url = f"mailto:{dev_email}?subject={subj}&body={body_txt}"

                    self._send_json({
                        "ok": True,
                        "delivered_via": delivered_via,
                        "filename": out_file.name,
                        "mailto_url": mailto_url,
                        "message": "ส่งข้อเสนอแนะถึงผู้พัฒนาเรียบร้อยแล้ว" if delivered_via != "local_queue" else "บันทึกคิวส่งข้อเสนอแนะแล้ว (สามารถกดส่งอีเมลเพิ่มเติมได้)",
                    })
                except Exception as exc:
                    self._send_json({"ok": False, "message": str(exc)}, status=500)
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
                rows_before = state.cache_manager.get_trash_rows_by_ids(ids)
                res = state.trash_manager.restore_items(ids)
                cloud_restored = 0
                for row in rows_before:
                    orig_p = str(row.get("original_path") or "")
                    if orig_p:
                        cres = state.cloud_manager.restore_cloud_file(orig_p, restored_local_path=orig_p)
                        if cres and cres.get("ok"):
                            cloud_restored += 1
                msg = f"กู้คืนสำเร็จ {res.succeeded_count} ไฟล์"
                if cloud_restored > 0:
                    msg += f" • ☁️ กู้คืนบนคลาวด์แล้ว {cloud_restored} ไฟล์"
                state.broadcast_sync("trash_update", "all", msg)
                self._send_json({
                    "ok": True,
                    "succeeded": res.succeeded_count,
                    "cloud_restored": cloud_restored,
                    "message": msg,
                })
                return
            if path == "/api/trash/empty":
                res = state.trash_manager.empty_trash()
                summary = state.trash_manager.get_trash_summary()
                bytes_fmt = format_bytes(res.bytes_affected)
                deleted_on_disk = max(0, res.succeeded_count - res.missing_count)
                if res.missing_count > 0:
                    msg = f"ล้างถังขยะแล้ว {res.succeeded_count} รายการ (ลบไฟล์จริง {deleted_on_disk} • ไม่พบไฟล์ต้นฉบับ/ไดรฟ์ไม่เชื่อมต่อ {res.missing_count} รายการ • {bytes_fmt})"
                else:
                    msg = f"ล้างถังขยะแล้ว {res.succeeded_count} ไฟล์ ({bytes_fmt})"
                if res.errors:
                    msg += f" • ข้าม {len(res.errors)} รายการ"
                state.broadcast_sync("trash_update", "all", msg)
                self._send_json({
                    "ok": True,
                    "succeeded": res.succeeded_count,
                    "missing_count": res.missing_count,
                    "errors": list(res.errors),
                    "bytes_fmt": bytes_fmt,
                    "trash_summary": {
                        "item_count": summary.item_count,
                        "total_bytes": summary.total_bytes,
                    },
                    "message": msg,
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
            if path == "/api/native/open-speech-settings":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "message": "Local desktop only"}, status=403)
                    return
                ok, msg = _open_speech_settings_native()
                self._send_json({"ok": ok, "message": msg, "uri": "ms-settings:speech"}, status=200 if ok else 400)
                return
            if path == "/api/update/check":
                req_plat = _detect_client_platform_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_platform=str(body.get("platform", "") or ""),
                    fallback_host=_detect_host_platform(),
                )
                req_arch = _detect_client_arch_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_arch=str(body.get("arch", "") or ""),
                    fallback_arch=_detect_windows_os_arch(),
                )
                client_ip = (self.client_address[0] if self.client_address else "")
                is_remote = client_ip not in ("127.0.0.1", "::1", "localhost", "")
                res = state.check_for_updates(
                    str(body.get("source_url", "") or ""),
                    client_platform=req_plat,
                    is_remote_client=is_remote,
                    client_arch=req_arch,
                )
                self._send_json(res, status=200)
                return
            if path == "/api/update/ack-version":
                res = state.save_profile_installed_version(str(body.get("version_name", "") or ""))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/update/settings":
                res = state.save_update_settings(body)
                self._send_json(res, status=200)
                return
            if path == "/api/update/install":
                req_mode = str(body.get("mode", "") or "").strip().lower()
                req_plat = _detect_client_platform_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_platform=str(body.get("platform", "") or ""),
                    fallback_host=_detect_host_platform(),
                )
                req_arch = _detect_client_arch_from_ua(
                    self.headers.get("User-Agent", ""),
                    explicit_arch=str(body.get("arch", "") or ""),
                    fallback_arch=_detect_windows_os_arch(),
                )
                res = state.trigger_update_action(mode=req_mode, client_platform=req_plat, client_arch=req_arch)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/update/recover-arch":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "message": "Architecture auto-recovery is allowed from local machine only"}, status=403)
                    return
                res = state.recover_architecture_package(
                    target_arch=str(body.get("target_arch", "") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return
            if path == "/api/update/source":
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "localhost"):
                    self._send_json({"ok": False, "message": "Windows/PC source update is allowed from local machine only"}, status=403)
                    return
                res = state.update_windows_source(
                    source_zip_url=str(body.get("source_zip_url", "") or ""),
                )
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
    state.port = int(server.server_address[1])
    return server, state


def main() -> None:
    parser = argparse.ArgumentParser(description="PhotoOrganizerAI Mobile Web App")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default 8080)")
    args = parser.parse_args()

    server, state = create_server(host=args.host, port=args.port)
    print(f"PhotoOrganizerAI Mobile App listening on http://{args.host}:{args.port}", flush=True)

    def _auto_sync_startup():
        import os, sqlite3, time
        time.sleep(2)
        db_path = 'cache.db'

        def _sync_gps():
            if not os.path.exists(db_path):
                return []
            try:
                con = sqlite3.connect(db_path)
                cur = con.cursor()
                cur.execute("""
                    UPDATE photo_cache
                    SET lat = gps_lat, lon = gps_lon
                    WHERE (lat IS NULL OR lon IS NULL)
                      AND gps_lat IS NOT NULL AND gps_lon IS NOT NULL
                """)
                synced = cur.rowcount
                con.commit()
                dirs = [r[0] for r in cur.execute(
                    "SELECT DISTINCT input_dir FROM photo_cache WHERE input_dir IS NOT NULL AND input_dir != ''"
                ).fetchall()]
                con.close()
                if synced:
                    print(f"[AUTO-SYNC] Synced GPS coordinates (gps_lat/gps_lon -> lat/lon) for {synced} photos", flush=True)
                return dirs
            except Exception as e:
                print(f"[AUTO-SYNC] GPS sync error: {e}", flush=True)
                return []

        # 1. Sync existing GPS coordinates first
        dirs = _sync_gps()

        # 2. Include user's Pictures folder & existing registered directories (deduplicated)
        candidate_dirs = []
        seen = set()
        default_pics = os.path.join(os.path.expanduser('~'), 'Pictures')
        for d in [default_pics] + dirs:
            if not d:
                continue
            norm = os.path.normcase(os.path.abspath(d))
            if os.path.isdir(d) and norm not in seen:
                seen.add(norm)
                candidate_dirs.append(d)

        # 3. Sequentially auto-scan every folder so new photos/folders are indexed automatically
        for d in candidate_dirs:
            try:
                ok, msg = state.start_scan({"input_dir": d, "recursive": True})
                print(f"[AUTO-SYNC] Auto-scan '{d}': {ok} ({msg})", flush=True)
                if ok:
                    # Wait briefly until current scan finishes before starting next folder
                    for _ in range(1800):
                        time.sleep(2)
                        worker = getattr(state, 'worker_thread', None)
                        if worker is None or not worker.is_alive():
                            break
                    _sync_gps()
            except Exception as e:
                print(f"[AUTO-SYNC] Scan error for '{d}': {e}", flush=True)

        # 4. Auto-enrich missing EXIF GPS & location_name for newly added photos
        def _enrich_exif_gps():
            try:
                from pathlib import Path
                from core.smart_organizer import extract_exif_gps, reverse_geocode_location
                from core.cache_manager import CacheManager
                cm = CacheManager(db_path)
                con = sqlite3.connect(db_path)
                cur = con.cursor()
                rows = cur.execute("""
                    SELECT rowid, file_path
                    FROM photo_cache
                    WHERE (lat IS NULL OR lon IS NULL OR COALESCE(location_name, '') = '')
                      AND file_path IS NOT NULL
                """).fetchall()
                if not rows:
                    con.close()
                    return
                updated = 0
                for rid, fp_str in rows:
                    fp = Path(fp_str)
                    if not fp.is_file():
                        continue
                    gps = extract_exif_gps(fp)
                    if gps is None:
                        continue
                    lat, lon = gps
                    loc_name = reverse_geocode_location(lat, lon, cache_manager=cm, allow_network=True) or ""
                    cur.execute("""
                        UPDATE photo_cache
                        SET lat = ?, lon = ?, gps_lat = ?, gps_lon = ?,
                            location_name = CASE WHEN ? != '' THEN ? ELSE location_name END
                        WHERE rowid = ?
                    """, (lat, lon, lat, lon, loc_name, loc_name, rid))
                    updated += 1
                    if updated % 50 == 0:
                        con.commit()
                        print(f"[AUTO-SYNC] Enriched GPS & location for {updated} photos...", flush=True)
                con.commit()
                con.close()
                if updated:
                    print(f"[AUTO-SYNC] Finished enriching GPS & location for {updated} photos.", flush=True)
            except Exception as e:
                print(f"[AUTO-SYNC] GPS enrich error: {e}", flush=True)

        _enrich_exif_gps()
        print("[AUTO-SYNC] All folders checked & synced.", flush=True)

    # [DISABLED AUTO-SYNC] threading.Thread(target=_auto_sync_startup, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.cloud_manager.close()
        server.server_close()


if __name__ == "__main__":
    main()
