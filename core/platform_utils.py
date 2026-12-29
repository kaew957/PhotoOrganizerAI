"""Cross-platform OS utilities, platform/architecture detection, and release asset resolution."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Optional


_FORBIDDEN_OPEN_EXTS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".msi", ".msp", ".scr", ".pif", ".com", ".reg",
    ".hta", ".lnk", ".cpl", ".sh", ".command",
})


def open_path(path: str | Path, allowed_roots: Optional[list[Path | str]] = None) -> None:
    """Open a validated local file or folder with the default OS application (never executes scripts/URLs)."""
    from core.security import SecurityPolicyError, is_safe_local_browse_path

    raw = str(path or "").strip()
    if not is_safe_local_browse_path(raw, extra_allowed_roots=allowed_roots):
        raise SecurityPolicyError(f"Blocked unsafe or restricted path for open_path: {raw!r}")

    target_p = Path(raw).resolve(strict=False)
    if not target_p.exists():
        raise FileNotFoundError(f"Target path does not exist: {target_p}")
    if target_p.is_file() and target_p.suffix.lower() in _FORBIDDEN_OPEN_EXTS:
        raise SecurityPolicyError(f"Blocked opening executable/script file: {target_p.name}")

    target = str(target_p)
    if sys.platform.startswith("win"):
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def reveal_in_file_manager(path: str | Path, allowed_roots: Optional[list[Path | str]] = None) -> None:
    """Reveal/select a validated local file in the OS file manager, or open the folder on Linux."""
    from core.security import SecurityPolicyError, is_safe_local_browse_path

    raw = str(path or "").strip()
    if not is_safe_local_browse_path(raw, extra_allowed_roots=allowed_roots):
        raise SecurityPolicyError(f"Blocked unsafe or restricted path for reveal_in_file_manager: {raw!r}")

    target = Path(raw).resolve(strict=False)
    if not target.exists():
        raise FileNotFoundError(f"Target path does not exist: {target}")
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", str(target)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(target)])
    else:
        open_path(target.parent if target.is_file() else target, allowed_roots=allowed_roots)


def normalize_os(raw: str = "") -> str:
    """Normalize an OS string into one of: windows, macos, linux, android, ios, or ''."""
    val = str(raw or "").strip().lower()
    if not val:
        return ""
    if val in ("windows", "win", "win32", "win64", "nt") or val.startswith(("win", "msys", "cygwin")):
        return "windows"
    if val in ("android", "apk"):
        return "android"
    if val in ("macos", "mac", "darwin", "osx", "os x") or val.startswith("darwin"):
        return "macos"
    if val in ("ios", "iphone", "ipad", "ipados", "ipod"):
        return "ios"
    if val in ("linux", "linux2", "unix") or val.startswith("linux"):
        return "linux"
    return ""


def normalize_arch(raw: str = "") -> str:
    """Normalize CPU architecture into canonical form: x64, x86, arm64, or ''."""
    val = str(raw or "").strip().lower()
    if not val:
        return ""
    if val in ("arm64", "aarch64", "armv8", "armv8l", "armv8b", "apple_silicon", "apple-silicon"):
        return "arm64"
    if val in ("x86_64", "amd64", "x64", "win64", "64bit", "64", "ia64"):
        return "x64"
    if val in ("x86", "i386", "i486", "i586", "i686", "win32", "32bit", "32"):
        return "x86"
    if "arm64" in val or "aarch64" in val:
        return "arm64"
    if any(tok in val for tok in ("x86_64", "amd64", "x64", "win64", "64")):
        return "x64"
    if any(tok in val for tok in ("x86", "i386", "i686", "win32", "32")):
        return "x86"
    return ""


def detect_platform_info(
    sys_platform: Optional[str] = None,
    os_name: Optional[str] = None,
    machine: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Detect OS + CPU architecture and map to canonical release platform_key.

    Returns dict with keys:
      - os: 'windows' | 'linux' | 'macos' | 'android'
      - arch: 'x64' | 'x86' | 'arm64'
      - arch_bits: '64bit' | '32bit'
      - platform_key: 'win64' | 'win32' | 'linux-x64' | 'linux-arm64' | 'macos-arm64' | 'macos-x64' | 'android'
      - is_desktop: bool (True for Windows, macOS, and Linux; False for Android/iOS)
      - label: human-readable platform + CPU label
    """
    eff_env = env if env is not None else os.environ
    eff_sys_plat = str(sys_platform if sys_platform is not None else sys.platform).lower()
    eff_os_name = str(os_name if os_name is not None else os.name).lower()
    eff_machine = str(machine if machine is not None else (platform.machine() or ""))

    # 1. Determine OS
    if eff_os_name == "nt" or eff_sys_plat.startswith("win"):
        detected_os = "windows"
    elif eff_sys_plat.startswith("darwin") or eff_sys_plat == "macos":
        detected_os = "macos"
    elif "ANDROID_ROOT" in eff_env or "ANDROID_DATA" in eff_env or eff_sys_plat == "android":
        detected_os = "android"
    else:
        detected_os = normalize_os(eff_sys_plat) or "linux"

    # 2. Determine CPU Architecture
    detected_arch = ""
    if detected_os == "windows":
        # Check WOW64 true host arch first so a 32-bit process on 64-bit Windows still detects 64-bit host
        for env_key in ("PROCESSOR_ARCHITEW6432", "PROCESSOR_ARCHITECTURE"):
            raw_env_arch = str(eff_env.get(env_key, "") or "").strip()
            if raw_env_arch:
                detected_arch = normalize_arch(raw_env_arch)
                if detected_arch:
                    break
        if not detected_arch:
            detected_arch = normalize_arch(eff_machine)
        if not detected_arch:
            detected_arch = "x86" if (platform.architecture()[0] == "32bit") else "x64"
    else:
        detected_arch = normalize_arch(eff_machine)
        if not detected_arch:
            detected_arch = "arm64" if detected_os == "android" else "x64"

    arch_bits = "32bit" if detected_arch == "x86" else "64bit"

    # 3. Map to canonical platform_key & human label
    if detected_os == "windows":
        if detected_arch == "x86":
            platform_key = "win32"
            label = "Windows 32-bit (x86 Lite)"
        elif detected_arch == "arm64":
            platform_key = "win64"
            label = "Windows 64-bit (ARM64 / x64)"
        else:
            platform_key = "win64"
            label = "Windows 64-bit (x64)"
    elif detected_os == "macos":
        if detected_arch == "arm64":
            platform_key = "macos-arm64"
            label = "macOS Apple Silicon (arm64)"
        else:
            platform_key = "macos-x64"
            label = "macOS Intel (x64)"
    elif detected_os == "linux":
        if detected_arch == "arm64":
            platform_key = "linux-arm64"
            label = "Linux (arm64)"
        else:
            platform_key = "linux-x64"
            label = "Linux (x64)"
    elif detected_os == "android":
        platform_key = "android"
        label = f"Android ({detected_arch})"
    else:
        platform_key = f"{detected_os}-{detected_arch}"
        label = f"{detected_os} ({detected_arch})"

    is_desktop = detected_os in ("windows", "macos", "linux")

    return {
        "os": detected_os,
        "arch": detected_arch,
        "arch_bits": arch_bits,
        "platform_key": platform_key,
        "is_desktop": is_desktop,
        "label": label,
    }


def resolve_platform_key(os_name: str = "", arch: str = "") -> str:
    """Resolve canonical platform_key from an OS name and CPU architecture string."""
    norm_os = normalize_os(os_name)
    norm_arch = normalize_arch(arch)
    if not norm_os:
        info = detect_platform_info()
        norm_os = info["os"]
        if not norm_arch:
            norm_arch = info["arch"]
    if norm_os == "windows":
        return "win32" if norm_arch == "x86" else "win64"
    if norm_os == "macos":
        return "macos-x64" if norm_arch == "x64" else "macos-arm64"
    if norm_os == "linux":
        return "linux-arm64" if norm_arch == "arm64" else "linux-x64"
    if norm_os == "android":
        return "android"
    if norm_os == "ios":
        return "ios"
    return f"{norm_os}-{norm_arch}" if norm_arch else norm_os


def resolve_release_asset(
    version_name: str,
    os_name: str = "",
    arch: str = "",
    platform_key: str = "",
) -> dict[str, str]:
    """Return expected GitHub Release filename and install mode for the given OS/CPU."""
    ver = str(version_name or "").lstrip("vV").strip()
    key = str(platform_key or "").strip().lower() or resolve_platform_key(os_name, arch)

    mapping: dict[str, tuple[str, str]] = {
        "win64": (f"PhotoOrganizerAI-v{ver}-win64.zip", "windows_zip"),
        "win32": (f"PhotoOrganizerAI-v{ver}-win32.zip", "windows_zip"),
        "linux-x64": (f"PhotoOrganizerAI-v{ver}-linux-x64.tar.gz", "linux_tarball"),
        "linux-arm64": (f"PhotoOrganizerAI-v{ver}-linux-arm64.tar.gz", "linux_tarball"),
        "macos-arm64": (f"PhotoOrganizerAI-v{ver}-macos-arm64.zip", "macos_bundle"),
        "macos-x64": (f"PhotoOrganizerAI-v{ver}-macos-x64.zip", "macos_bundle"),
        "android": (f"PhotoOrganizerAI-v{ver}.apk", "android_apk"),
    }
    file_name, install_mode = mapping.get(key, (f"PhotoOrganizerAI-v{ver}.zip", "source_zip"))
    base_url = f"https://github.com/kaew957/PhotoOrganizerAI/releases/download/v{ver}" if ver else "https://github.com/kaew957/PhotoOrganizerAI/releases/latest"
    download_url = f"{base_url}/{file_name}" if ver else base_url
    return {
        "platform_key": key,
        "file_name": file_name,
        "download_url": download_url,
        "install_mode": install_mode,
    }


def match_release_asset_from_list(
    assets: list[dict[str, Any]],
    platform_key: str,
) -> Optional[dict[str, Any]]:
    """Select the best matching GitHub Release asset dict for `platform_key`, strictly preventing cross-OS mismatches."""
    key = str(platform_key or "").strip().lower()
    if not assets or not key:
        return None

    def _name(asset: dict[str, Any]) -> str:
        return str(asset.get("name") or "").strip().lower()

    if key == "android":
        for a in assets:
            if _name(a).endswith(".apk"):
                return a
        return None

    if key == "win32":
        for a in assets:
            n = _name(a)
            if (n.endswith((".zip", ".exe", ".msi")) and any(t in n for t in ("win32", "32bit", "x86"))):
                return a
        return None

    if key in ("win64", "windows"):
        for a in assets:
            n = _name(a)
            if n.endswith((".zip", ".exe", ".msi")) and "win64" in n:
                return a
        for a in assets:
            n = _name(a)
            if n.endswith((".zip", ".exe", ".msi")) and "win" in n and not any(t in n for t in ("win32", "32bit", "x86")):
                return a
        return None

    if key == "linux-arm64":
        for a in assets:
            n = _name(a)
            if "linux" in n and ("arm64" in n or "aarch64" in n) and n.endswith((".tar.gz", ".tgz", ".appimage", ".deb", ".zip")):
                return a
        # Fallback to generic linux tarball if arm64-specific build is not uploaded
        for a in assets:
            n = _name(a)
            if "linux" in n and n.endswith((".tar.gz", ".tgz", ".appimage", ".deb", ".zip")):
                return a
        return None

    if key in ("linux-x64", "linux"):
        for a in assets:
            n = _name(a)
            if "linux" in n and ("x64" in n or "amd64" in n or "x86_64" in n) and n.endswith((".tar.gz", ".tgz", ".appimage", ".deb", ".zip")):
                return a
        for a in assets:
            n = _name(a)
            if "linux" in n and not any(t in n for t in ("arm64", "aarch64")) and n.endswith((".tar.gz", ".tgz", ".appimage", ".deb", ".zip")):
                return a
        return None

    if key == "macos-arm64":
        for a in assets:
            n = _name(a)
            if ("mac" in n or "darwin" in n) and ("arm64" in n or "aarch64" in n) and n.endswith((".dmg", ".pkg", ".zip")):
                return a
        for a in assets:
            n = _name(a)
            if ("mac" in n or "darwin" in n) and not any(t in n for t in ("x64", "intel", "x86_64")) and n.endswith((".dmg", ".pkg", ".zip")):
                return a
        return None

    if key in ("macos-x64", "macos"):
        for a in assets:
            n = _name(a)
            if ("mac" in n or "darwin" in n) and ("x64" in n or "intel" in n or "x86_64" in n) and n.endswith((".dmg", ".pkg", ".zip")):
                return a
        for a in assets:
            n = _name(a)
            if ("mac" in n or "darwin" in n) and n.endswith((".dmg", ".pkg", ".zip")):
                return a
        return None

    return None
