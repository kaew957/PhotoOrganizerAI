"""Cloud Storage integration powered by rclone (Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud, Box) plus Google Photos Picker / Takeout workflow."""

from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Optional

import config

CLOUD_MANIFEST_NAME = ".cloud_origin.json"
CLOUD_TRASH_PREFIX = "_PhotoOrganizerAI_Trash"
RCLONE_ANDROID_ARM64_URL = "https://downloads.rclone.org/rclone-current-linux-arm64.zip"
_NOEXEC_ANDROID_PREFIXES = (
    "/storage/emulated/",
    "/storage/self/",
    "/sdcard/",
    "/mnt/sdcard/",
    "/mnt/user/",
    "/mnt/runtime/",
)
_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")

GOOGLE_PHOTOS_PICKER_URL = "https://photos.google.com/"
GOOGLE_PHOTOS_TAKEOUT_URL = "https://takeout.google.com/"

CLOUD_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "drive",
        "name": "Google Drive",
        "icon": "🟢",
        "auth_mode": "oauth",
        "default_remote": "google_drive",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "เชื่อมต่อผ่าน Google OAuth (เบราว์เซอร์)",
    },
    {
        "id": "googlephotos",
        "name": "Google Photos",
        "icon": "🖼️",
        "auth_mode": "picker_takeout",
        "badge": "โหมด Picker / Takeout",
        "default_remote": "google_photos",
        "supports_rclone_connect": False,
        "supports_remote_delete": False,
        "picker_url": GOOGLE_PHOTOS_PICKER_URL,
        "takeout_url": GOOGLE_PHOTOS_TAKEOUT_URL,
        "hint": "โหมด Picker / Takeout (Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ)",
        "delete_policy_note": "Google ไม่อนุญาตให้แอปภายนอกสั่งลบไฟล์ใน Google Photos โดยตรง ต้องกดลบในแอป Google Photos เอง",
    },
    {
        "id": "onedrive",
        "name": "OneDrive",
        "icon": "🔵",
        "auth_mode": "oauth",
        "default_remote": "onedrive",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "เชื่อมต่อผ่าน Microsoft OAuth (เบราว์เซอร์)",
    },
    {
        "id": "iclouddrive",
        "name": "iCloud Drive",
        "icon": "🍎",
        "auth_mode": "credentials",
        "default_remote": "icloud_drive",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "ใช้ Apple ID + รหัสผ่าน (รองรับ 2FA / App-Specific Password)",
    },
    {
        "id": "dropbox",
        "name": "Dropbox",
        "icon": "📦",
        "auth_mode": "oauth",
        "default_remote": "dropbox",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "เชื่อมต่อผ่าน Dropbox OAuth (เบราว์เซอร์)",
    },
    {
        "id": "pcloud",
        "name": "pCloud",
        "icon": "☁️",
        "auth_mode": "oauth",
        "default_remote": "pcloud",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "เชื่อมต่อผ่าน pCloud OAuth (เบราว์เซอร์)",
    },
    {
        "id": "box",
        "name": "Box",
        "icon": "📁",
        "auth_mode": "oauth",
        "default_remote": "box",
        "supports_rclone_connect": True,
        "supports_remote_delete": True,
        "hint": "เชื่อมต่อผ่าน Box OAuth (เบราว์เซอร์)",
    },
]

CLOUD_PROVIDER_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in CLOUD_PROVIDERS}


def _is_noexec_android_storage(path: Path | str) -> bool:
    """Return True if path resides on Android shared storage mounted with noexec."""
    if os.name == "nt":
        return False
    raw = str(path).replace("\\", "/")
    candidates = [raw]
    try:
        resolved = str(Path(path).resolve()).replace("\\", "/")
        if resolved not in candidates:
            candidates.append(resolved)
    except OSError:
        pass
    for p in candidates:
        for prefix in _NOEXEC_ANDROID_PREFIXES:
            bare = prefix.rstrip("/")
            if p == bare or p.startswith(prefix):
                return True
    return False


def _is_dir_writable(path: Path) -> bool:
    """Return True if directory exists (or can be created) and accepts file writes."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".poai_rclone_probe"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _detect_android_package_files_dir() -> Optional[Path]:
    """Best-effort lookup of Android Context.getFilesDir() from /proc/self/cmdline."""
    if os.name == "nt":
        return None
    try:
        cmdline_path = Path("/proc/self/cmdline")
        if not cmdline_path.is_file():
            return None
        raw = cmdline_path.read_bytes().split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
        pkg = raw.split(":", 1)[0].strip()
        if not pkg or "/" in pkg or "." not in pkg:
            return None
        for root in (Path("/data/user/0"), Path("/data/data")):
            cand = root / pkg / "files"
            if cand.exists() and _is_dir_writable(cand):
                return cand
    except OSError:
        pass
    return None


def is_android_environment() -> bool:
    """Return True when running on Android (APK sandbox, Chaquopy, AGY, or Termux)."""
    if os.name == "nt":
        return False
    env_markers = (
        "ANDROID_ROOT",
        "ANDROID_DATA",
        "ANDROID_PRIVATE",
        "ANDROID_ARGUMENT",
        "ANDROID_FILES_DIR",
        "FILES_DIR",
        "APP_PRIVATE_DIR",
        "PHOTO_ORGANIZER_APP_PRIVATE_DIR",
        "TERMUX_VERSION",
    )
    if any(os.environ.get(k) for k in env_markers):
        return True
    try:
        base_str = str(config.BASE_DIR).replace("\\", "/")
        if base_str.startswith(("/data/user/", "/data/data/", "/storage/emulated/")):
            return True
    except Exception:
        pass
    if (
        Path("/system/build.prop").exists()
        or Path("/data/data/com.termux").exists()
        or Path("/data/user/0/com.agy").exists()
    ):
        return True
    return False


def detect_platform_kind() -> str:
    """Return 'windows', 'android', 'macos', or 'linux'."""
    if os.name == "nt":
        return "windows"
    if is_android_environment():
        return "android"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def get_app_private_dir() -> Path:
    """Return an app-private writable/executable directory (e.g. Android filesDir or app DB dir).

    Explicitly avoids Android shared storage (/storage/emulated/0, /sdcard) which is mounted noexec,
    and never depends on cross-app Termux paths blocked by Android SELinux.
    """
    for env_key in (
        "PHOTO_ORGANIZER_APP_PRIVATE_DIR",
        "APP_PRIVATE_DIR",
        "ANDROID_FILES_DIR",
        "FILES_DIR",
        "ANDROID_PRIVATE",
        "ANDROID_APP_PATH",
    ):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            cand = Path(val)
            if not _is_noexec_android_storage(cand):
                return cand

    if is_android_environment():
        android_candidates: list[Path] = []
        try:
            android_candidates.append(Path(config.CACHE_DB_PATH).resolve().parent)
        except Exception:
            pass
        try:
            android_candidates.append(Path(config.BASE_DIR))
        except Exception:
            pass
        pkg_files = _detect_android_package_files_dir()
        if pkg_files is not None:
            android_candidates.append(pkg_files)
        home_env = (os.environ.get("HOME") or "").strip()
        if home_env and home_env != "/":
            android_candidates.append(Path(home_env))
        try:
            home_path = Path.home()
            if str(home_path) != "/":
                android_candidates.append(home_path)
        except Exception:
            pass
        try:
            android_candidates.append(Path(tempfile.gettempdir()) / "PhotoOrganizerAI")
        except Exception:
            pass

        seen: set[str] = set()
        for cand in android_candidates:
            key = str(cand)
            if key in seen:
                continue
            seen.add(key)
            if _is_noexec_android_storage(cand):
                continue
            if _is_dir_writable(cand):
                return cand

    return Path(config.BASE_DIR)


def get_rclone_install_dir(create: bool = True) -> Path:
    """Return `os.path.join(app_private_dir, 'bin')` where the rclone executable is stored."""
    d = Path(os.path.join(str(get_app_private_dir()), "bin"))
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _default_rclone_install_dir() -> Path:
    return get_rclone_install_dir(create=True)


def _is_usable_rclone_binary(path: Path | str) -> bool:
    """Return True if path points to a non-empty executable rclone binary outside noexec storage."""
    try:
        cand = Path(path)
        if _is_noexec_android_storage(cand):
            return False
        if not cand.is_file():
            return False
        if cand.stat().st_size <= 0:
            return False
        if os.name != "nt" and not os.access(cand, os.X_OK):
            return False
        return True
    except OSError:
        return False


def validate_remote_name(name: str) -> str:
    """Validate and return a safe rclone remote name (no colons, spaces, or shell metacharacters)."""
    cleaned = (name or "").strip().rstrip(":")
    if not _REMOTE_NAME_RE.match(cleaned):
        raise ValueError("ชื่อบัญชีคลาวด์ต้องขึ้นต้นด้วยตัวอักษร/ตัวเลข และใช้ได้เฉพาะ A-Z, 0-9, _ หรือ - (ไม่เกิน 48 ตัวอักษร)")
    return cleaned


def allocate_free_local_port() -> int:
    """Allocate an available TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp_ready(host: str, port: int, timeout: float = 6.0, proc: Optional[subprocess.Popen] = None) -> bool:
    deadline = time.time() + max(0.5, timeout)
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with socket.create_connection((host, port), timeout=0.35):
                return True
        except OSError:
            time.sleep(0.12)
    return False


def find_rclone_binary() -> Optional[str]:
    """Locate the rclone executable in App Sandbox private bin, system PATH, or safe local bin paths."""
    exe_name = "rclone.exe" if os.name == "nt" else "rclone"

    # 1. Check App Sandbox private bin first (e.g. filesDir/bin/rclone)
    try:
        sandbox_bin = Path(os.path.join(str(get_app_private_dir()), "bin", exe_name))
        if _is_usable_rclone_binary(sandbox_bin):
            return str(sandbox_bin)
    except OSError:
        pass

    # 2. Check system PATH
    found = shutil.which("rclone")
    if found and _is_usable_rclone_binary(found):
        return found

    # 3. Check additional app-private and standard executable directories
    candidates: list[Path] = []
    try:
        candidates.append(Path(config.CACHE_DB_PATH).resolve().parent / "bin" / exe_name)
    except Exception:
        pass
    candidates.append(Path(config.BASE_DIR) / "bin" / exe_name)
    try:
        candidates.append(Path.home() / ".local" / "bin" / exe_name)
    except Exception:
        pass

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "PhotoOrganizerAI" / "bin" / "rclone.exe")
            candidates.append(Path(local_app) / "Microsoft" / "WinGet" / "Links" / "rclone.exe")
        candidates.append(Path("C:/Program Files/rclone/rclone.exe"))
        candidates.append(Path("C:/rclone/rclone.exe"))
    else:
        prefix_env = (os.environ.get("PREFIX") or "").strip()
        if prefix_env:
            candidates.append(Path(prefix_env) / "bin" / "rclone")
        if os.environ.get("TERMUX_VERSION"):
            candidates.append(Path("/data/data/com.termux/files/usr/bin/rclone"))
        candidates.extend([
            Path("/opt/homebrew/bin/rclone"),
            Path("/usr/local/bin/rclone"),
            Path("/usr/bin/rclone"),
        ])

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if _is_usable_rclone_binary(cand):
            return str(cand)
    return None


def _rclone_download_url() -> str:
    plat = detect_platform_kind()
    mach = platform.machine().lower()
    if plat == "windows":
        if "arm" in mach or "aarch64" in mach:
            arch = "arm64"
        elif config.IS_32BIT:
            arch = "386"
        else:
            arch = "amd64"
        return f"https://downloads.rclone.org/rclone-current-windows-{arch}.zip"
    if plat == "macos":
        arch = "arm64" if ("arm" in mach or "aarch64" in mach) else "amd64"
        return f"https://downloads.rclone.org/rclone-current-osx-{arch}.zip"
    if plat == "android":
        if "x86_64" in mach or "amd64" in mach:
            return "https://downloads.rclone.org/rclone-current-linux-amd64.zip"
        if "i686" in mach or "i386" in mach or mach == "x86":
            return "https://downloads.rclone.org/rclone-current-linux-386.zip"
        if ("armv7" in mach or "armeabi" in mach) and "64" not in mach:
            return "https://downloads.rclone.org/rclone-current-linux-arm-v7.zip"
        return RCLONE_ANDROID_ARM64_URL
    # linux
    if "aarch64" in mach or "arm64" in mach:
        arch = "arm64"
    elif "arm" in mach:
        arch = "arm-v7"
    elif "386" in mach or "i686" in mach:
        arch = "386"
    else:
        arch = "amd64"
    return f"https://downloads.rclone.org/rclone-current-linux-{arch}.zip"


def _download_rclone_portable() -> tuple[bool, str, str]:
    """Download official rclone binary zip into app private bin using pure Python urllib + zipfile."""
    url = _rclone_download_url()
    exe_name = "rclone.exe" if os.name == "nt" else "rclone"
    try:
        dest_dir = _default_rclone_install_dir()
    except Exception as exc:
        return (
            False,
            "",
            f"ไม่สามารถสร้างโฟลเดอร์ติดตั้ง rclone ภายใน App Sandbox ได้ ({type(exc).__name__}: {exc})",
        )

    if _is_noexec_android_storage(dest_dir):
        return (
            False,
            "",
            f"โฟลเดอร์เป้าหมาย {dest_dir} อยู่บนพื้นที่จัดเก็บที่ติด noexec ไม่สามารถรันไฟล์ไบนารีได้ (ต้องใช้โฟลเดอร์ภายใน App Sandbox เช่น filesDir/bin)",
        )

    dest_bin = dest_dir / exe_name
    tmp_bin = dest_dir / f".{exe_name}.tmp"

    # 1. Download zip archive via Python urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "PhotoOrganizerAI/1.8"})
        try:
            resp_ctx = urllib.request.urlopen(req, timeout=60)
        except urllib.error.URLError as url_exc:
            if isinstance(getattr(url_exc, "reason", None), ssl.SSLError):
                try:
                    import certifi  # type: ignore[import-not-found]
                    ssl_ctx = ssl.create_default_context(cafile=certifi.where())
                    resp_ctx = urllib.request.urlopen(req, timeout=60, context=ssl_ctx)
                except Exception:
                    raise url_exc
            else:
                raise
        with resp_ctx as resp:
            raw_zip = resp.read()
        if not raw_zip:
            return False, "", f"ดาวน์โหลดไฟล์จาก {url} ได้ข้อมูลว่างเปล่า (0 bytes)"
    except urllib.error.HTTPError as exc:
        return False, "", f"ดาวน์โหลด rclone ไม่สำเร็จ (HTTP {exc.code} {exc.reason}) จาก {url}"
    except urllib.error.URLError as exc:
        return False, "", f"เชื่อมต่อเซิร์ฟเวอร์ดาวน์โหลด rclone ไม่สำเร็จ ({exc.reason}) จาก {url}"
    except (TimeoutError, socket.timeout) as exc:
        return False, "", f"ดาวน์โหลด rclone หมดเวลาเชื่อมต่อ (timeout: {exc}) จาก {url}"
    except Exception as exc:
        return False, "", f"ดาวน์โหลด rclone ไม่สำเร็จ ({type(exc).__name__}: {exc}) จาก {url}"

    # 2. Extract only the rclone binary using Python's built-in zipfile module
    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
            target_info = None
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if Path(info.filename).name.lower() == exe_name.lower():
                    target_info = info
                    break
            if target_info is None:
                sample = ", ".join(zf.namelist()[:5]) or "(empty)"
                return False, "", f"ไม่พบไฟล์ไบนารี '{exe_name}' ในไฟล์ ZIP จาก {url} (พบไฟล์: {sample})"
            with zf.open(target_info, "r") as src_fp, open(tmp_bin, "wb") as dst_fp:
                shutil.copyfileobj(src_fp, dst_fp)
    except zipfile.BadZipFile as exc:
        tmp_bin.unlink(missing_ok=True)
        return False, "", f"ไฟล์ ZIP ที่ดาวน์โหลดจาก {url} เสียหายหรือไม่สมบูรณ์ (BadZipFile: {exc})"
    except OSError as exc:
        tmp_bin.unlink(missing_ok=True)
        return False, "", f"แตกไฟล์และเขียนไบนารีไปที่ {dest_bin} ไม่สำเร็จ ({type(exc).__name__}: {exc})"
    except Exception as exc:
        tmp_bin.unlink(missing_ok=True)
        return False, "", f"แตกไฟล์ ZIP rclone ไม่สำเร็จ ({type(exc).__name__}: {exc})"

    # 3. Apply executable permissions (0o755) and atomically move into place
    try:
        if os.name != "nt":
            os.chmod(tmp_bin, 0o755)
        os.replace(tmp_bin, dest_bin)
        if os.name != "nt":
            os.chmod(dest_bin, 0o755)
            if not os.access(dest_bin, os.X_OK):
                return (
                    False,
                    "",
                    f"บันทึกไฟล์ที่ {dest_bin} แล้ว แต่ตั้งสิทธิ์รันไฟล์ไม่สำเร็จ (chmod 0755 / X_OK=False — พาธอาจติด noexec)",
                )
        if not dest_bin.is_file() or dest_bin.stat().st_size <= 0:
            return False, "", f"ไฟล์ไบนารีปลายทาง {dest_bin} ว่างเปล่าหรือไม่พบหลังการติดตั้ง"
    except OSError as exc:
        tmp_bin.unlink(missing_ok=True)
        return False, "", f"ตั้งสิทธิ์รันไฟล์ (chmod 0755) หรือบันทึกที่ {dest_bin} ไม่สำเร็จ ({type(exc).__name__}: {exc})"

    return True, str(dest_bin), f"ดาวน์โหลดและติดตั้ง rclone สำเร็จที่ {dest_bin}"


class CloudStorageManager:
    """Manages rclone binary, cloud remotes, local WebDAV bridges, and cloud file trash/delete."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_servers: dict[str, dict[str, Any]] = {}
        self._oauth_job: dict[str, Any] = {
            "status": "idle",  # idle | pending | success | failed
            "remote": "",
            "provider": "",
            "auth_url": "",
            "message": "",
            "updated_at": 0.0,
        }
        # In-memory cache: normcase(local_path) -> origin metadata dict
        self._origin_cache: dict[str, dict[str, Any]] = {}
        self._manifest_roots: set[str] = set()

    def _build_rclone_env(self) -> dict[str, str]:
        """Build subprocess environment ensuring private bin is on PATH and config is writable on Android."""
        env = os.environ.copy()
        try:
            bin_dir = str(get_rclone_install_dir(create=False))
            cur_path = env.get("PATH", "")
            parts = cur_path.split(os.pathsep) if cur_path else []
            if bin_dir and bin_dir not in parts:
                env["PATH"] = f"{bin_dir}{os.pathsep}{cur_path}" if cur_path else bin_dir
        except Exception:
            pass

        if is_android_environment() and not env.get("RCLONE_CONFIG"):
            try:
                app_dir = get_app_private_dir()
                cur_home = (env.get("HOME") or "").strip()
                home_usable = bool(cur_home and cur_home != "/" and not _is_noexec_android_storage(cur_home))
                if not home_usable:
                    env["HOME"] = str(app_dir)
                default_conf = Path(env["HOME"]) / ".config" / "rclone" / "rclone.conf"
                if not default_conf.is_file():
                    cfg_dir = app_dir / "rclone"
                    if _is_dir_writable(cfg_dir):
                        env["RCLONE_CONFIG"] = str(cfg_dir / "rclone.conf")
                env.setdefault("XDG_CONFIG_HOME", str(app_dir / ".config"))
                env.setdefault("XDG_CACHE_HOME", str(app_dir / ".cache"))
            except Exception:
                pass
        return env

    def _run_rclone(self, args: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            raise FileNotFoundError("ยังไม่ได้ติดตั้ง rclone")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        return subprocess.run(
            [rclone_bin, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            env=self._build_rclone_env(),
            creationflags=creationflags,
        )

    def get_rclone_version(self) -> str:
        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            return ""
        try:
            proc = self._run_rclone(["version"], timeout=5.0)
            if proc.returncode == 0 and proc.stdout:
                first_line = proc.stdout.strip().splitlines()[0].strip()
                return first_line
        except Exception:
            pass
        return ""

    def install_rclone(self) -> dict[str, Any]:
        """Auto-install rclone for Android APK (direct ARM64 zip into app private bin), Windows, macOS, or Linux."""
        existing = find_rclone_binary()
        if existing:
            ver = self.get_rclone_version()
            return {
                "ok": True,
                "installed": True,
                "binary_path": existing,
                "install_dir": str(Path(existing).parent),
                "version": ver,
                "message": f"ติดตั้ง rclone ไว้แล้ว ({ver or existing})",
            }

        plat = detect_platform_kind()
        download_url = _rclone_download_url()
        install_dir_str = ""
        try:
            install_dir_str = str(get_rclone_install_dir(create=False))
        except Exception:
            pass
        errors: list[str] = []

        if plat == "windows":
            winget = shutil.which("winget")
            if winget:
                try:
                    proc = subprocess.run(
                        [
                            winget,
                            "install",
                            "-e",
                            "--id",
                            "Rclone.Rclone",
                            "--accept-source-agreements",
                            "--accept-package-agreements",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=120,
                        shell=False,
                    )
                    if proc.returncode == 0:
                        found = find_rclone_binary()
                        if found:
                            ver = self.get_rclone_version()
                            return {
                                "ok": True,
                                "installed": True,
                                "binary_path": found,
                                "install_dir": str(Path(found).parent),
                                "version": ver,
                                "message": f"ติดตั้ง rclone ผ่าน winget สำเร็จ ({ver})",
                            }
                except Exception as exc:
                    errors.append(f"winget: {type(exc).__name__}: {exc}")

        # Pure Python download + zipfile extract + chmod 0755 directly into App Sandbox private bin
        # (works on Android APK ARM64 without Termux/pkg/unzip, as well as Windows/macOS/Linux)
        ok, bin_path, dl_msg = _download_rclone_portable()
        if ok:
            ver = self.get_rclone_version()
            msg = f"{dl_msg} ({ver})" if ver and ver not in dl_msg else dl_msg
            return {
                "ok": True,
                "installed": True,
                "binary_path": bin_path,
                "install_dir": str(Path(bin_path).parent),
                "download_url": download_url,
                "version": ver,
                "message": msg,
            }
        errors.append(dl_msg)
        detail = " | ".join(e for e in errors if e) or "ไม่ทราบสาเหตุ"
        return {
            "ok": False,
            "installed": False,
            "binary_path": "",
            "install_dir": install_dir_str,
            "download_url": download_url,
            "version": "",
            "error": detail,
            "message": f"ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: {detail}",
        }

    def list_remotes(self) -> list[dict[str, Any]]:
        """List all configured rclone remotes with provider metadata & live WebDAV server state."""
        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            return []

        remotes: list[dict[str, Any]] = []
        try:
            proc = self._run_rclone(["listremotes", "--long"], timeout=10.0)
            lines = proc.stdout.splitlines() if proc.returncode == 0 else []
            if not lines:
                proc2 = self._run_rclone(["listremotes"], timeout=10.0)
                lines = proc2.stdout.splitlines() if proc2.returncode == 0 else []
        except Exception:
            return []

        with self._lock:
            active_copy = {k: dict(v) for k, v in self._active_servers.items()}

        for raw_line in lines:
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            parts = line.split(":", 1)
            rname = parts[0].strip()
            rtype = parts[1].strip().split()[0].lower() if parts[1].strip() else "unknown"
            if not rname:
                continue
            pinfo = CLOUD_PROVIDER_MAP.get(rtype, {})
            srv = active_copy.get(rname)
            srv_running = False
            if srv and srv.get("proc") is not None:
                srv_running = srv["proc"].poll() is None
            remotes.append({
                "name": rname,
                "provider": rtype,
                "provider_name": pinfo.get("name", rtype.upper() if rtype != "unknown" else "Cloud Remote"),
                "icon": pinfo.get("icon", "☁️"),
                "webdav_active": srv_running,
                "webdav_url": srv.get("url", "") if srv_running else "",
                "webdav_port": int(srv.get("port", 0)) if srv_running else 0,
                "local_sync_dir": srv.get("local_sync_dir", "") if srv_running else "",
            })
        return remotes

    def get_status(self) -> dict[str, Any]:
        """Return full Cloud Storage & rclone status payload for UI."""
        rclone_bin = find_rclone_binary()
        installed = bool(rclone_bin)
        plat = detect_platform_kind()
        install_hint = (
            "winget install Rclone.Rclone"
            if plat == "windows"
            else (
                "กดปุ่มติดตั้งอัตโนมัติ (ดาวน์โหลดไบนารี rclone ARM64 เข้า App Sandbox โดยไม่ต้องใช้ Termux)"
                if plat == "android"
                else "curl https://rclone.org/install.sh | sudo bash"
            )
        )
        install_dir_str = ""
        try:
            install_dir_str = str(get_rclone_install_dir(create=False))
        except Exception:
            pass
        remotes = self.list_remotes() if installed else []
        with self._lock:
            oauth_job = dict(self._oauth_job)
            active_servers = []
            for rname, srv in list(self._active_servers.items()):
                proc = srv.get("proc")
                if proc is not None and proc.poll() is None:
                    active_servers.append({
                        "remote": rname,
                        "url": srv.get("url", ""),
                        "port": int(srv.get("port", 0)),
                        "local_sync_dir": srv.get("local_sync_dir", ""),
                    })
                else:
                    self._active_servers.pop(rname, None)

        return {
            "ok": True,
            "installed": installed,
            "binary_path": rclone_bin or "",
            "install_dir": install_dir_str,
            "download_url": _rclone_download_url(),
            "version": self.get_rclone_version() if installed else "",
            "platform": plat,
            "install_hint": install_hint,
            "providers": CLOUD_PROVIDERS,
            "remotes": remotes,
            "active_servers": active_servers,
            "oauth_job": oauth_job,
        }

    def connect_remote(
        self,
        name: str,
        provider: str,
        credentials: Optional[dict[str, Any]] = None,
        use_oauth: bool = True,
    ) -> dict[str, Any]:
        """Create/connect a new rclone remote via credentials/token or browser OAuth."""
        prov = (provider or "").strip().lower()
        if prov not in CLOUD_PROVIDER_MAP:
            return {
                "ok": False,
                "message": f"ไม่รองรับผู้ให้บริการคลาวด์ '{prov}' (รองรับ: {', '.join(CLOUD_PROVIDER_MAP.keys())})",
            }

        prov_meta = CLOUD_PROVIDER_MAP[prov]
        if prov_meta.get("auth_mode") == "picker_takeout" or not prov_meta.get("supports_rclone_connect", True):
            return {
                "ok": False,
                "mode": "picker_takeout",
                "provider": prov,
                "picker_url": prov_meta.get("picker_url", GOOGLE_PHOTOS_PICKER_URL),
                "takeout_url": prov_meta.get("takeout_url", GOOGLE_PHOTOS_TAKEOUT_URL),
                "supports_remote_delete": False,
                "message": (
                    "Google Photos ใช้โหมด Picker / Takeout (Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ) "
                    "— กรุณาเลือกรูปผ่าน Google Photos Web / Picker หรือสแกนโฟลเดอร์ Google Takeout ในแท็บ Connect"
                ),
            }

        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            return {"ok": False, "message": "ยังไม่ได้ติดตั้ง rclone กรุณากดปุ่มติดตั้ง rclone อัตโนมัติก่อน"}

        try:
            safe_name = validate_remote_name(name or prov_meta["default_remote"])
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

        creds = credentials or {}
        kv_args: list[str] = []
        # Map known safe credential keys (values passed directly as argv, never shell-interpolated)
        allowed_keys = {
            "apple_id",
            "password",
            "cookies",
            "trust_token",
            "token",
            "client_id",
            "client_secret",
            "drive_type",
            "region",
            "root_folder_id",
            "box_sub_type",
        }
        for k, v in creds.items():
            key_clean = str(k).strip().lower()
            val_clean = str(v or "").strip()
            if key_clean in allowed_keys and val_clean:
                kv_args.append(f"{key_clean}={val_clean}")

        needs_creds_only = (prov_meta["auth_mode"] == "credentials") or (not use_oauth) or ("token" in {k.lower() for k, v in creds.items() if str(v or "").strip()})

        if needs_creds_only:
            if prov == "iclouddrive" and not any(a.startswith("apple_id=") for a in kv_args):
                return {"ok": False, "message": "กรุณาระบุ Apple ID และรหัสผ่านสำหรับ iCloud Drive"}
            try:
                proc = self._run_rclone(["config", "create", safe_name, prov, *kv_args, "--non-interactive"], timeout=30.0)
                if proc.returncode == 0:
                    return {
                        "ok": True,
                        "pending": False,
                        "remote": safe_name,
                        "provider": prov,
                        "message": f"เชื่อมต่อ {prov_meta['name']} ({safe_name}) สำเร็จแล้ว",
                    }
                err_txt = (proc.stderr or proc.stdout or "").strip()
                return {
                    "ok": False,
                    "message": f"เชื่อมต่อ {prov_meta['name']} ไม่สำเร็จ: {err_txt[:240] or 'rclone error'}",
                }
            except Exception as exc:
                return {"ok": False, "message": f"เชื่อมต่อ {prov_meta['name']} ไม่สำเร็จ: {exc}"}

        # Interactive OAuth flow in background so HTTP request returns immediately with auth URL
        with self._lock:
            self._oauth_job = {
                "status": "pending",
                "remote": safe_name,
                "provider": prov,
                "auth_url": "",
                "message": f"กำลังเปิดหน้าล็อกอิน OAuth ของ {prov_meta['name']}...",
                "updated_at": time.time(),
            }

        auth_url_ready = threading.Event()

        def _oauth_worker() -> None:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                cmd = [rclone_bin, "config", "create", safe_name, prov, *kv_args]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    shell=False,
                    env=self._build_rclone_env(),
                    creationflags=creationflags,
                )
                captured_lines: list[str] = []
                assert proc.stdout is not None
                for raw_ln in proc.stdout:
                    ln = raw_ln.strip()
                    if ln:
                        captured_lines.append(ln)
                    if "Redirect URL is set to" in ln:
                        continue
                    m_auth = re.search(r"https?://(?:127\.0\.0\.1|localhost)(?::\d+)?/auth[^\s\"'<>]*", ln)
                    m = m_auth or (_URL_RE.search(ln) if ("following link" in ln.lower() or "oauth" in ln.lower() or "authorize" in ln.lower()) else None)
                    if m:
                        found_url = m.group(0).rstrip(".,);]")
                        with self._lock:
                            self._oauth_job["auth_url"] = found_url
                            self._oauth_job["message"] = f"กรุณาล็อกอิน {prov_meta['name']} ในเบราว์เซอร์"
                            self._oauth_job["updated_at"] = time.time()
                        auth_url_ready.set()
                rc = proc.wait(timeout=180)
                with self._lock:
                    if rc == 0:
                        self._oauth_job.update({
                            "status": "success",
                            "message": f"เชื่อมต่อ {prov_meta['name']} ({safe_name}) สำเร็จแล้ว!",
                            "updated_at": time.time(),
                        })
                    else:
                        tail = " ".join(captured_lines[-3:])[:220]
                        self._oauth_job.update({
                            "status": "failed",
                            "message": f"เชื่อมต่อ OAuth ไม่สำเร็จ: {tail or f'exit code {rc}'}",
                            "updated_at": time.time(),
                        })
            except Exception as exc:
                with self._lock:
                    self._oauth_job.update({
                        "status": "failed",
                        "message": f"เกิดข้อผิดพลาดระหว่าง OAuth: {exc}",
                        "updated_at": time.time(),
                    })
            finally:
                auth_url_ready.set()

        threading.Thread(target=_oauth_worker, daemon=True).start()
        auth_url_ready.wait(timeout=2.5)
        with self._lock:
            job_snap = dict(self._oauth_job)
        return {
            "ok": job_snap["status"] != "failed",
            "pending": job_snap["status"] == "pending",
            "remote": safe_name,
            "provider": prov,
            "auth_url": job_snap.get("auth_url", ""),
            "message": job_snap.get("message", f"กำลังเริ่มเชื่อมต่อ {prov_meta['name']}..."),
        }

    def delete_remote(self, name: str) -> dict[str, Any]:
        """Disconnect & delete a configured rclone remote."""
        try:
            safe_name = validate_remote_name(name)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

        self.stop_webdav_server(safe_name)
        try:
            proc = self._run_rclone(["config", "delete", safe_name], timeout=15.0)
            if proc.returncode == 0:
                return {"ok": True, "message": f"ลบบัญชีคลาวด์ {safe_name} แล้ว"}
            err = (proc.stderr or proc.stdout or "").strip()
            return {"ok": False, "message": f"ลบบัญชี {safe_name} ไม่สำเร็จ: {err[:180]}"}
        except Exception as exc:
            return {"ok": False, "message": f"ลบบัญชี {safe_name} ไม่สำเร็จ: {exc}"}

    def start_webdav_server(self, remote_name: str, subpath: str = "") -> dict[str, Any]:
        """Start `rclone serve webdav <remote>:<subpath> --addr 127.0.0.1:<free_port>`."""
        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            return {"ok": False, "message": "ยังไม่ได้ติดตั้ง rclone"}

        try:
            safe_name = validate_remote_name(remote_name)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

        clean_sub = (subpath or "").strip().lstrip("/")
        if ".." in clean_sub.split("/"):
            return {"ok": False, "message": "พาธบนคลาวด์ไม่ถูกต้อง"}

        with self._lock:
            existing = self._active_servers.get(safe_name)
            if existing and existing.get("proc") is not None and existing["proc"].poll() is None:
                if existing.get("subpath", "") == clean_sub:
                    return {
                        "ok": True,
                        "remote": safe_name,
                        "port": int(existing["port"]),
                        "url": existing["url"],
                        "reused": True,
                        "message": f"WebDAV สำหรับ {safe_name} กำลังทำงานอยู่แล้ว ({existing['url']})",
                    }
            # Replace old server for same remote if subpath changed or dead
            self.stop_webdav_server(safe_name)

        free_port = allocate_free_local_port()
        addr = f"127.0.0.1:{free_port}"
        remote_spec = f"{safe_name}:{clean_sub}" if clean_sub else f"{safe_name}:"
        cmd = [rclone_bin, "serve", "webdav", remote_spec, "--addr", addr]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                shell=False,
                env=self._build_rclone_env(),
                creationflags=creationflags,
            )
        except Exception as exc:
            return {"ok": False, "message": f"เปิด rclone serve webdav ไม่สำเร็จ: {exc}"}

        if not _wait_tcp_ready("127.0.0.1", free_port, timeout=6.0, proc=proc):
            err_tail = ""
            try:
                if proc.poll() is None:
                    proc.terminate()
                _, err = proc.communicate(timeout=2)
                err_tail = (err or "").strip()[:220]
            except Exception:
                pass
            return {
                "ok": False,
                "message": f"ไม่สามารถเปิด WebDAV bridge สำหรับ {safe_name}: {err_tail or 'timeout'}",
            }

        url = f"http://127.0.0.1:{free_port}/"
        with self._lock:
            self._active_servers[safe_name] = {
                "remote": safe_name,
                "subpath": clean_sub,
                "port": free_port,
                "url": url,
                "proc": proc,
                "local_sync_dir": "",
            }
        return {
            "ok": True,
            "remote": safe_name,
            "port": free_port,
            "url": url,
            "reused": False,
            "message": f"เชื่อมต่อ WebDAV สำหรับ {safe_name} ที่ {url}",
        }

    def set_server_sync_dir(self, remote_name: str, sync_dir: Path | str) -> None:
        with self._lock:
            srv = self._active_servers.get(remote_name)
            if srv is not None:
                srv["local_sync_dir"] = str(sync_dir)

    def stop_webdav_server(self, remote_name: str = "") -> dict[str, Any]:
        """Terminate one or all managed `rclone serve webdav` subprocesses."""
        stopped = 0
        with self._lock:
            targets = [remote_name] if remote_name else list(self._active_servers.keys())
            for rname in targets:
                srv = self._active_servers.pop(rname, None)
                if not srv:
                    continue
                proc = srv.get("proc")
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                stopped += 1
        return {"ok": True, "stopped": stopped}

    def close(self) -> None:
        self.stop_webdav_server("")

    # ------------------------------------------------------------------
    # Cloud origin tracking & real cloud Trash / Delete / Restore
    # ------------------------------------------------------------------

    def register_cloud_files(
        self,
        sync_root: Path | str,
        remote_name: str,
        provider: str,
        rel_entries: dict[str, dict[str, Any]],
        subpath: str = "",
        webdav_base_url: str = "",
    ) -> None:
        """Persist `.cloud_origin.json` inside sync_root and warm in-memory origin map."""
        root = Path(sync_root).resolve()
        manifest_path = root / CLOUD_MANIFEST_NAME
        existing_files: dict[str, dict[str, Any]] = {}
        if manifest_path.is_file():
            try:
                old_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(old_doc.get("files"), dict):
                    existing_files.update(old_doc["files"])
            except Exception:
                pass
        existing_files.update(rel_entries)
        doc = {
            "remote": remote_name,
            "provider": provider,
            "subpath": subpath.strip("/"),
            "webdav_base_url": webdav_base_url,
            "updated_at": time.time(),
            "files": existing_files,
        }
        try:
            manifest_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

        with self._lock:
            self._manifest_roots.add(str(root))
            for rel_key, meta in existing_files.items():
                local_p = (root / rel_key).resolve()
                norm_k = os.path.normcase(str(local_p))
                entry = dict(meta)
                entry.setdefault("remote", remote_name)
                entry.setdefault("provider", provider)
                entry.setdefault("sync_root", str(root))
                entry.setdefault("rel_key", rel_key)
                self._origin_cache[norm_k] = entry

    def lookup_cloud_origin(self, local_path: Path | str) -> Optional[dict[str, Any]]:
        """Resolve a local synced file back to its Cloud remote + remote_path (survives restarts)."""
        try:
            resolved = Path(local_path).resolve()
        except Exception:
            resolved = Path(local_path)
        norm_k = os.path.normcase(str(resolved))
        with self._lock:
            hit = self._origin_cache.get(norm_k)
            if hit is not None:
                return dict(hit)

        # Search ancestor directories for .cloud_origin.json
        cur = resolved.parent
        for _ in range(8):
            mf = cur / CLOUD_MANIFEST_NAME
            if mf.is_file():
                try:
                    doc = json.loads(mf.read_text(encoding="utf-8"))
                    rel_posix = resolved.relative_to(cur).as_posix()
                    files_map = doc.get("files") or {}
                    meta = files_map.get(rel_posix)
                    if meta is not None:
                        entry = dict(meta)
                        entry.setdefault("remote", doc.get("remote", ""))
                        entry.setdefault("provider", doc.get("provider", ""))
                        entry.setdefault("sync_root", str(cur))
                        entry.setdefault("rel_key", rel_posix)
                        with self._lock:
                            self._origin_cache[norm_k] = entry
                        return dict(entry)
                except Exception:
                    pass
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        return None

    def _delete_via_webdav(self, webdav_url: str) -> bool:
        if not webdav_url or not webdav_url.startswith(("http://127.0.0.1:", "http://localhost:")):
            return False
        try:
            req = urllib.request.Request(webdav_url, method="DELETE", headers={"User-Agent": "PhotoOrganizerAI/1.8"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except Exception:
            return False

    def trash_cloud_file(self, local_path: Path | str) -> Optional[dict[str, Any]]:
        """Move the real image on Cloud Storage to _PhotoOrganizerAI_Trash (or provider trash)."""
        origin = self.lookup_cloud_origin(local_path)
        if not origin:
            return None
        remote = str(origin.get("remote") or "").strip()
        remote_path = str(origin.get("remote_path") or "").lstrip("/")
        if not remote or not remote_path:
            return None

        src_spec = f"{remote}:{remote_path}"
        trash_rel = f"{CLOUD_TRASH_PREFIX}/{remote_path}"
        trash_spec = f"{remote}:{trash_rel}"

        rclone_bin = find_rclone_binary()
        if rclone_bin:
            try:
                proc = self._run_rclone(["moveto", src_spec, trash_spec], timeout=30.0)
                if proc.returncode == 0:
                    self._record_cloud_trash_path(origin, trash_rel)
                    return {"ok": True, "remote": remote, "remote_path": remote_path, "cloud_trash_path": trash_rel}
                # Fallback: deletefile (on Google Drive/OneDrive/Dropbox this goes to native cloud trash)
                proc2 = self._run_rclone(["deletefile", src_spec], timeout=30.0)
                if proc2.returncode == 0:
                    return {"ok": True, "remote": remote, "remote_path": remote_path, "cloud_trash_path": ""}
                err = (proc.stderr or proc2.stderr or "").strip()[:180]
                return {"ok": False, "remote": remote, "remote_path": remote_path, "error": err}
            except Exception as exc:
                return {"ok": False, "remote": remote, "remote_path": remote_path, "error": str(exc)}

        if self._delete_via_webdav(str(origin.get("webdav_url") or "")):
            return {"ok": True, "remote": remote, "remote_path": remote_path, "cloud_trash_path": ""}
        return {"ok": False, "remote": remote, "remote_path": remote_path, "error": "ไม่พบ rclone หรือ WebDAV bridge"}

    def delete_cloud_file(self, local_path: Path | str) -> Optional[dict[str, Any]]:
        """Permanently delete the actual image file on Cloud Storage."""
        origin = self.lookup_cloud_origin(local_path)
        if not origin:
            return None
        remote = str(origin.get("remote") or "").strip()
        remote_path = str(origin.get("remote_path") or "").lstrip("/")
        if not remote or not remote_path:
            return None

        src_spec = f"{remote}:{remote_path}"
        rclone_bin = find_rclone_binary()
        if rclone_bin:
            try:
                proc = self._run_rclone(["deletefile", src_spec], timeout=30.0)
                if proc.returncode == 0:
                    return {"ok": True, "remote": remote, "remote_path": remote_path}
                err = (proc.stderr or proc.stdout or "").strip()[:180]
                if self._delete_via_webdav(str(origin.get("webdav_url") or "")):
                    return {"ok": True, "remote": remote, "remote_path": remote_path}
                return {"ok": False, "remote": remote, "remote_path": remote_path, "error": err}
            except Exception as exc:
                return {"ok": False, "remote": remote, "remote_path": remote_path, "error": str(exc)}

        if self._delete_via_webdav(str(origin.get("webdav_url") or "")):
            return {"ok": True, "remote": remote, "remote_path": remote_path}
        return {"ok": False, "remote": remote, "remote_path": remote_path, "error": "ไม่พบ rclone หรือ WebDAV bridge"}

    def restore_cloud_file(self, original_local_path: Path | str, restored_local_path: Optional[Path | str] = None) -> Optional[dict[str, Any]]:
        """Restore a trashed cloud file back to its original location on the cloud."""
        origin = self.lookup_cloud_origin(original_local_path)
        if not origin:
            return None
        remote = str(origin.get("remote") or "").strip()
        remote_path = str(origin.get("remote_path") or "").lstrip("/")
        trash_rel = str(origin.get("cloud_trash_path") or f"{CLOUD_TRASH_PREFIX}/{remote_path}").lstrip("/")
        if not remote or not remote_path:
            return None

        rclone_bin = find_rclone_binary()
        if not rclone_bin:
            return {"ok": False, "remote": remote, "remote_path": remote_path, "error": "ไม่พบ rclone"}
        try:
            proc = self._run_rclone(["moveto", f"{remote}:{trash_rel}", f"{remote}:{remote_path}"], timeout=30.0)
            if proc.returncode == 0:
                return {"ok": True, "remote": remote, "remote_path": remote_path}
            if restored_local_path and Path(restored_local_path).is_file():
                proc2 = self._run_rclone(["copyto", str(restored_local_path), f"{remote}:{remote_path}"], timeout=45.0)
                if proc2.returncode == 0:
                    return {"ok": True, "remote": remote, "remote_path": remote_path}
            return {"ok": False, "remote": remote, "remote_path": remote_path, "error": (proc.stderr or "").strip()[:180]}
        except Exception as exc:
            return {"ok": False, "remote": remote, "remote_path": remote_path, "error": str(exc)}

    def _record_cloud_trash_path(self, origin: dict[str, Any], trash_rel: str) -> None:
        sync_root = origin.get("sync_root")
        rel_key = origin.get("rel_key")
        if not sync_root or not rel_key:
            return
        mf = Path(sync_root) / CLOUD_MANIFEST_NAME
        if not mf.is_file():
            return
        try:
            doc = json.loads(mf.read_text(encoding="utf-8"))
            files_map = doc.get("files") or {}
            if rel_key in files_map:
                files_map[rel_key]["cloud_trash_path"] = trash_rel
                mf.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        local_p = (Path(sync_root) / rel_key).resolve()
        norm_k = os.path.normcase(str(local_p))
        with self._lock:
            if norm_k in self._origin_cache:
                self._origin_cache[norm_k]["cloud_trash_path"] = trash_rel
