"""Native Windows Desktop App Launcher for PhotoOrganizerAI (.exe entry point).

Designed for broad Windows compatibility (older Windows installations through
Windows 10, Windows 11, and future Windows versions):
- Safe DPI awareness fallback chain (PerMonitorV2 -> PerMonitor -> System DPI)
- Automatic browser discovery via Registry App Paths + standard install folders
  (Edge, Chrome, Brave, Vivaldi, Chromium) with clean default-browser + mini
  control-window fallback when no Chromium browser is installed
- Portable or read-only Program Files support via config.BASE_DIR
- Clean shutdown with zero zombie background processes
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

import config
from core.security import redact_secrets
import web_app


def _enable_dpi_awareness() -> None:
    """Safely enable best available DPI awareness across old & future Windows versions."""
    if os.name != "nt":
        return
    try:
        # Windows 10 1703+ / Windows 11 / future Windows: DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        # Windows 8.1+
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        # Windows Vista / 7 / 8
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _lookup_registry_app_path(exe_name: str) -> Optional[Path]:
    """Query Windows Registry App Paths so custom or future browser locations are found."""
    if os.name != "nt":
        return None
    try:
        import winreg

        subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for flags in (winreg.KEY_READ, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_32KEY", 0)):
                try:
                    with winreg.OpenKey(hive, subkey, 0, flags) as key:
                        val, _ = winreg.QueryValueEx(key, None)
                        if val:
                            p = Path(str(val).strip().strip('"'))
                            if p.is_file():
                                return p
                except OSError:
                    continue
    except Exception:
        pass
    return None


def _find_chromium_app_browser() -> Optional[Path]:
    """Locate Edge, Chrome, Brave, Vivaldi, or Chromium for native --app window mode."""
    # 1. Registry App Paths (resilient across future Windows versions & custom installs)
    for exe_name in ("msedge.exe", "chrome.exe", "brave.exe", "vivaldi.exe"):
        found = _lookup_registry_app_path(exe_name)
        if found is not None:
            return found

    # 2. Standard Windows directories
    pf_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_app = os.environ.get("LOCALAPPDATA", "")

    candidates: list[Path] = [
        Path(pf_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(pf_x86) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(pf) / "Vivaldi" / "Application" / "vivaldi.exe",
    ]
    if local_app:
        candidates.extend([
            Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            Path(local_app) / "Vivaldi" / "Application" / "vivaldi.exe",
            Path(local_app) / "Chromium" / "Application" / "chrome.exe",
        ])

    for exe in candidates:
        if exe.is_file():
            return exe
    return None


def _is_photoai_running(port: int, match_arch: bool = False) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not (bool(data.get("ok")) and "PhotoOrganizerAI" in str(data.get("service", ""))):
                return False
            if match_arch:
                my_arch = "32bit" if config.IS_32BIT else "64bit"
                return str(data.get("arch", "")) == my_arch
            return True
    except Exception:
        return False


def _pick_free_port(start: int = 8080, end: int = 8099) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_clean_browser_profile(profile_dir: Path) -> None:
    """Pre-configure dedicated Edge/Chrome app profile to suppress Translate & Sign-In/Sync popups."""
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
        first_run = profile_dir / "First Run"
        if not first_run.exists():
            first_run.write_text("", encoding="utf-8")

        default_dir = profile_dir / "Default"
        default_dir.mkdir(parents=True, exist_ok=True)
        prefs_path = default_dir / "Preferences"
        prefs: dict = {}
        if prefs_path.is_file():
            try:
                prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                if not isinstance(prefs, dict):
                    prefs = {}
            except Exception:
                prefs = {}

        prefs.setdefault("translate", {})["enabled"] = False
        signin = prefs.setdefault("signin", {})
        signin["allowed"] = False
        signin["allowed_on_next_startup"] = False
        prefs.setdefault("sync", {})["suppress_start"] = True
        browser_cfg = prefs.setdefault("browser", {})
        browser_cfg["has_seen_welcome_page"] = True
        prefs.setdefault("edge", {})["first_run_completed"] = True

        prefs_path.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _launch_app_window(url: str) -> Optional[subprocess.Popen]:
    browser = _find_chromium_app_browser()
    if browser is not None:
        profile_dir = config.BASE_DIR / "_app_profile"
        _seed_clean_browser_profile(profile_dir)
        disabled_features = [
            "Translate",
            "TranslateUI",
            "msEdgeSidebarV2",
            "msImplicitSignIn",
            "msAccountConsistency",
            "msEdgeFirstRunExperience",
        ]
        cmd = [
            str(browser),
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1360,860",
            "--autoplay-policy=no-user-gesture-required",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-fre",
            "--disable-sync",
            "--disable-component-update",
            f"--disable-features={','.join(disabled_features)}",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return subprocess.Popen(cmd, creationflags=creationflags)
        except Exception:
            pass

    webbrowser.open(url)
    return None


def _run_fallback_control_window(url: str, shutdown_event: threading.Event) -> bool:
    """Friendly mini control window when no Chromium --app browser is installed (e.g. legacy Windows)."""
    try:
        import tkinter as tk

        root = tk.Tk()
        root.title("PhotoOrganizerAI")
        root.geometry("420x210")
        root.resizable(False, False)
        root.configure(bg="#0f172a")

        ico = config.RESOURCE_DIR / "PhotoOrganizerAI.ico"
        if ico.is_file():
            try:
                root.iconbitmap(str(ico))
            except Exception:
                pass

        tk.Label(
            root,
            text="PhotoOrganizerAI กำลังทำงานอยู่",
            font=("Segoe UI", 13, "bold"),
            fg="#f8fafc",
            bg="#0f172a",
        ).pack(pady=(22, 6))

        tk.Label(
            root,
            text=f"เปิดใช้งานได้ที่ {url}",
            font=("Segoe UI", 9),
            fg="#94a3b8",
            bg="#0f172a",
        ).pack(pady=(0, 18))

        btn_frame = tk.Frame(root, bg="#0f172a")
        btn_frame.pack(pady=4)

        tk.Button(
            btn_frame,
            text="เปิดหน้าต่างโปรแกรม",
            font=("Segoe UI", 10, "bold"),
            bg="#3b82f6",
            fg="#ffffff",
            activebackground="#2563eb",
            activeforeground="#ffffff",
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
            command=lambda: webbrowser.open(url),
        ).pack(side="left", padx=6)

        def on_close() -> None:
            shutdown_event.set()
            root.destroy()

        tk.Button(
            btn_frame,
            text="ปิดโปรแกรม",
            font=("Segoe UI", 10, "bold"),
            bg="#dc2626",
            fg="#ffffff",
            activebackground="#b91c1c",
            activeforeground="#ffffff",
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
            command=on_close,
        ).pack(side="left", padx=6)

        root.protocol("WM_DELETE_WINDOW", on_close)

        def poll_shutdown() -> None:
            try:
                if not root.winfo_exists():
                    return
                if shutdown_event.is_set():
                    root.destroy()
                else:
                    root.after(400, poll_shutdown)
            except Exception:
                pass

        root.after(400, poll_shutdown)
        root.mainloop()
        return True
    except Exception:
        return False


def _show_error_dialog(message: str) -> None:
    safe_msg = redact_secrets(message)
    try:
        log_path = config.BASE_DIR / "launcher_error.log"
        log_path.write_text(safe_msg, encoding="utf-8")
    except Exception:
        pass
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"ไม่สามารถเปิด PhotoOrganizerAI ได้:\n\n{safe_msg[:900]}",
                "PhotoOrganizerAI — Error",
                0x10,
            )
        except Exception:
            pass


def main() -> None:
    _enable_dpi_awareness()

    # Ensure standard streams exist in PyInstaller --windowed mode
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    # If the SAME architecture edition is already running on 8080-8085, reopen its window;
    # if the OTHER edition (e.g. 64-bit vs 32-bit) is on 8080, run side-by-side on the next free port!
    for existing_port in range(8080, 8086):
        if _is_photoai_running(existing_port, match_arch=True):
            _launch_app_window(f"http://127.0.0.1:{existing_port}")
            return

    port = _pick_free_port(8080, 8099)
    # Security Hardening: bind Web UI strictly to 127.0.0.1 (localhost-only)
    server, state = web_app.create_server(host="127.0.0.1", port=port)
    state.port = port

    shutdown_event = threading.Event()
    state.shutdown_callback = shutdown_event.set

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    # Wait briefly until HTTP endpoint responds
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if _is_photoai_running(port):
            break
        time.sleep(0.08)

    url = f"http://127.0.0.1:{port}/#token={state.session_token}"
    proc = _launch_app_window(url)

    # Track whether the launched Chromium --app process stays attached to the window
    proc_attached = False
    if proc is not None:
        time.sleep(2.0)
        proc_attached = proc.poll() is None

    try:
        if proc is None:
            # No Chromium --app browser found (e.g. older Windows with only Firefox/default browser):
            # show a clean mini control window so the user can reopen or close cleanly.
            if _run_fallback_control_window(url, shutdown_event):
                return

        while not shutdown_event.is_set():
            if proc_attached and proc is not None and proc.poll() is not None:
                time.sleep(0.6)
                break
            if not proc_attached:
                idle_secs = time.time() - state.last_heartbeat
                if state.client_connected and state.run_state == "idle" and idle_secs > 25.0:
                    break
            time.sleep(0.4)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        try:
            state.cache_manager.close()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _show_error_dialog(traceback.format_exc())
        sys.exit(1)
