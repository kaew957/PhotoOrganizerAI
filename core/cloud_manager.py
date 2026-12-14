"""Cloud Storage integration powered by rclone (Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud, Box) plus Google Photos Picker / Takeout workflow."""

from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Optional

import config

CLOUD_MANIFEST_NAME = ".cloud_origin.json"
CLOUD_TRASH_PREFIX = "_PhotoOrganizerAI_Trash"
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


def detect_platform_kind() -> str:
    """Return 'windows', 'android_termux', 'macos', or 'linux'."""
    if os.name == "nt":
        return "windows"
    if (
        os.environ.get("ANDROID_ROOT")
        or os.environ.get("TERMUX_VERSION")
        or Path("/data/data/com.termux").exists()
        or Path("/data/user/0/com.agy").exists()
    ):
        return "android_termux"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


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


def _default_rclone_install_dir() -> Path:
    d = config.BASE_DIR / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_rclone_binary() -> Optional[str]:
    """Locate the rclone executable in PATH or common Windows/Termux/Android/local bin paths."""
    found = shutil.which("rclone")
    if found:
        return found

    exe_name = "rclone.exe" if os.name == "nt" else "rclone"
    candidates: list[Path] = [
        config.BASE_DIR / "bin" / exe_name,
        Path.home() / ".local" / "bin" / exe_name,
    ]
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "PhotoOrganizerAI" / "bin" / "rclone.exe")
            candidates.append(Path(local_app) / "Microsoft" / "WinGet" / "Links" / "rclone.exe")
        candidates.append(Path("C:/Program Files/rclone/rclone.exe"))
        candidates.append(Path("C:/rclone/rclone.exe"))
    else:
        candidates.extend([
            Path("/data/user/0/com.agy/files/usr/bin/rclone"),
            Path("/data/data/com.termux/files/usr/bin/rclone"),
            Path("/opt/homebrew/bin/rclone"),
            Path("/usr/local/bin/rclone"),
            Path("/usr/bin/rclone"),
        ])

    for cand in candidates:
        try:
            if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                return str(cand)
        except OSError:
            continue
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
    # linux / android_termux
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
    """Download official rclone binary zip into config.BASE_DIR/bin without needing admin rights."""
    url = _rclone_download_url()
    dest_dir = _default_rclone_install_dir()
    exe_name = "rclone.exe" if os.name == "nt" else "rclone"
    dest_bin = dest_dir / exe_name
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "PhotoOrganizerAI/1.8"})
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw_zip = resp.read()
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
            target_member = None
            for member in zf.namelist():
                base = Path(member).name.lower()
                if base == exe_name.lower():
                    target_member = member
                    break
            if not target_member:
                return False, "", f"ไม่พบไฟล์ {exe_name} ในแพ็กเกจที่ดาวน์โหลด"
            dest_bin.write_bytes(zf.read(target_member))
        if os.name != "nt":
            st = dest_bin.stat().st_mode
            dest_bin.chmod(st | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return True, str(dest_bin), f"ดาวน์โหลดและติดตั้ง rclone สำเร็จที่ {dest_bin}"
    except Exception as exc:
        return False, "", f"ดาวน์โหลด rclone ไม่สำเร็จ: {exc}"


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
        """Auto-install rclone for Windows (winget / portable zip) or Termux/Android (pkg / ARM64 binary)."""
        existing = find_rclone_binary()
        if existing:
            ver = self.get_rclone_version()
            return {
                "ok": True,
                "installed": True,
                "binary_path": existing,
                "version": ver,
                "message": f"ติดตั้ง rclone ไว้แล้ว ({ver or existing})",
            }

        plat = detect_platform_kind()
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
                                "version": ver,
                                "message": f"ติดตั้ง rclone ผ่าน winget สำเร็จ ({ver})",
                            }
                except Exception as exc:
                    errors.append(f"winget: {exc}")

        elif plat == "android_termux":
            pkg_bin = shutil.which("pkg")
            if pkg_bin:
                # AGY pkg does NOT accept -y; standard Termux pkg accepts -y
                is_agy = Path("/data/user/0/com.agy").exists() and "/com.agy/" in pkg_bin
                cmd = [pkg_bin, "install", "rclone"] if is_agy else [pkg_bin, "install", "-y", "rclone"]
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
                    if proc.returncode == 0:
                        found = find_rclone_binary()
                        if found:
                            ver = self.get_rclone_version()
                            return {
                                "ok": True,
                                "installed": True,
                                "binary_path": found,
                                "version": ver,
                                "message": f"ติดตั้ง rclone ผ่าน pkg สำเร็จ ({ver})",
                            }
                    else:
                        errors.append(f"pkg: {(proc.stderr or proc.stdout or '').strip()[:160]}")
                except Exception as exc:
                    errors.append(f"pkg: {exc}")

        # Portable direct download fallback (works on Windows, Termux/Android ARM64, macOS, Linux)
        ok, bin_path, dl_msg = _download_rclone_portable()
        if ok:
            ver = self.get_rclone_version()
            return {
                "ok": True,
                "installed": True,
                "binary_path": bin_path,
                "version": ver,
                "message": dl_msg,
            }
        errors.append(dl_msg)
        return {
            "ok": False,
            "installed": False,
            "binary_path": "",
            "version": "",
            "message": "ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: " + " | ".join(errors),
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
            else ("pkg install rclone" if plat == "android_termux" else "curl https://rclone.org/install.sh | sudo bash")
        )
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
                    creationflags=creationflags,
                )
                captured_lines: list[str] = []
                assert proc.stdout is not None
                for raw_ln in proc.stdout:
                    ln = raw_ln.strip()
                    if ln:
                        captured_lines.append(ln)
                    m = _URL_RE.search(ln)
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
