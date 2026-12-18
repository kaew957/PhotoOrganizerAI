"""Unit tests for v1.8.0.86:
- Auto Platform & CPU Architecture Detection (win64, win32, linux-x64, linux-arm64, macos-arm64, macos-x64, android)
- Persistent lan_pin & Wi-Fi Share state in _app_profile/lan_profile.json
- Linux Desktop is_desktop=True vs Android is_desktop=False
- Realtime gallery & storage_saved clear on finalize_output_to_source()
- Pillow Python 3.9 marker & Dependabot ignore rules
- Universal installer scripts (install.sh, install.ps1, start_linux.sh) and CI jobs
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
from core.models import PhotoRecord
from core.platform_utils import (
    detect_platform_info,
    match_release_asset_from_list,
    normalize_arch,
    normalize_os,
    resolve_platform_key,
    resolve_release_asset,
)
import web_app


class TestAutoPlatformAndArchDetection(unittest.TestCase):
    def test_detect_all_target_os_and_cpu_architectures(self) -> None:
        # 1. Windows 64-bit (x64)
        win64 = detect_platform_info(
            sys_platform="win32",
            os_name="nt",
            machine="AMD64",
            env={"PROCESSOR_ARCHITECTURE": "AMD64"},
        )
        self.assertEqual(win64["os"], "windows")
        self.assertEqual(win64["arch"], "x64")
        self.assertEqual(win64["arch_bits"], "64bit")
        self.assertEqual(win64["platform_key"], "win64")
        self.assertTrue(win64["is_desktop"])

        # 1b. Windows WOW64 (32-bit process on 64-bit Windows host)
        win64_wow = detect_platform_info(
            sys_platform="win32",
            os_name="nt",
            machine="x86",
            env={"PROCESSOR_ARCHITECTURE": "x86", "PROCESSOR_ARCHITEW6432": "AMD64"},
        )
        self.assertEqual(win64_wow["platform_key"], "win64")
        self.assertEqual(win64_wow["arch_bits"], "64bit")

        # 2. Windows 32-bit (x86)
        win32 = detect_platform_info(
            sys_platform="win32",
            os_name="nt",
            machine="i686",
            env={"PROCESSOR_ARCHITECTURE": "x86"},
        )
        self.assertEqual(win32["os"], "windows")
        self.assertEqual(win32["arch"], "x86")
        self.assertEqual(win32["arch_bits"], "32bit")
        self.assertEqual(win32["platform_key"], "win32")
        self.assertTrue(win32["is_desktop"])

        # 3. Linux x64
        lin64 = detect_platform_info(
            sys_platform="linux",
            os_name="posix",
            machine="x86_64",
            env={},
        )
        self.assertEqual(lin64["os"], "linux")
        self.assertEqual(lin64["arch"], "x64")
        self.assertEqual(lin64["platform_key"], "linux-x64")
        self.assertTrue(lin64["is_desktop"])

        # 4. Linux arm64
        lin_arm = detect_platform_info(
            sys_platform="linux",
            os_name="posix",
            machine="aarch64",
            env={},
        )
        self.assertEqual(lin_arm["os"], "linux")
        self.assertEqual(lin_arm["arch"], "arm64")
        self.assertEqual(lin_arm["platform_key"], "linux-arm64")
        self.assertTrue(lin_arm["is_desktop"])

        # 5. macOS Apple Silicon (arm64)
        mac_arm = detect_platform_info(
            sys_platform="darwin",
            os_name="posix",
            machine="arm64",
            env={},
        )
        self.assertEqual(mac_arm["os"], "macos")
        self.assertEqual(mac_arm["arch"], "arm64")
        self.assertEqual(mac_arm["platform_key"], "macos-arm64")
        self.assertTrue(mac_arm["is_desktop"])

        # 6. macOS Intel (x64)
        mac_x64 = detect_platform_info(
            sys_platform="darwin",
            os_name="posix",
            machine="x86_64",
            env={},
        )
        self.assertEqual(mac_x64["os"], "macos")
        self.assertEqual(mac_x64["arch"], "x64")
        self.assertEqual(mac_x64["platform_key"], "macos-x64")
        self.assertTrue(mac_x64["is_desktop"])

        # 7. Android (must NOT be classified as desktop)
        android = detect_platform_info(
            sys_platform="linux",
            os_name="posix",
            machine="aarch64",
            env={"ANDROID_ROOT": "/system", "ANDROID_DATA": "/data"},
        )
        self.assertEqual(android["os"], "android")
        self.assertEqual(android["arch"], "arm64")
        self.assertEqual(android["platform_key"], "android")
        self.assertFalse(android["is_desktop"])

    def test_release_asset_resolution_and_matching(self) -> None:
        ver = "1.8.0.86"
        expected = {
            "win64": f"PhotoOrganizerAI-v{ver}-win64.zip",
            "win32": f"PhotoOrganizerAI-v{ver}-win32.zip",
            "linux-x64": f"PhotoOrganizerAI-v{ver}-linux-x64.tar.gz",
            "linux-arm64": f"PhotoOrganizerAI-v{ver}-linux-arm64.tar.gz",
            "macos-arm64": f"PhotoOrganizerAI-v{ver}-macos-arm64.zip",
            "macos-x64": f"PhotoOrganizerAI-v{ver}-macos-x64.zip",
            "android": f"PhotoOrganizerAI-v{ver}.apk",
        }
        for key, fname in expected.items():
            res = resolve_release_asset(ver, platform_key=key)
            self.assertEqual(res["file_name"], fname)
            self.assertTrue(res["download_url"].endswith(fname))

        assets = [
            {"name": f"PhotoOrganizerAI-v{ver}-win64.zip", "browser_download_url": f"https://example.com/PhotoOrganizerAI-v{ver}-win64.zip", "size": 100},
            {"name": f"PhotoOrganizerAI-v{ver}-win32.zip", "browser_download_url": f"https://example.com/PhotoOrganizerAI-v{ver}-win32.zip", "size": 90},
            {"name": f"PhotoOrganizerAI-v{ver}-linux-x64.tar.gz", "browser_download_url": f"https://example.com/PhotoOrganizerAI-v{ver}-linux-x64.tar.gz", "size": 80},
            {"name": f"PhotoOrganizerAI-v{ver}-macos-arm64.zip", "browser_download_url": f"https://example.com/PhotoOrganizerAI-v{ver}-macos-arm64.zip", "size": 85},
            {"name": f"PhotoOrganizerAI-v{ver}.apk", "browser_download_url": f"https://example.com/PhotoOrganizerAI-v{ver}.apk", "size": 70},
        ]
        self.assertEqual(match_release_asset_from_list(assets, "win64")["name"], f"PhotoOrganizerAI-v{ver}-win64.zip")
        self.assertEqual(match_release_asset_from_list(assets, "win32")["name"], f"PhotoOrganizerAI-v{ver}-win32.zip")
        self.assertEqual(match_release_asset_from_list(assets, "linux-x64")["name"], f"PhotoOrganizerAI-v{ver}-linux-x64.tar.gz")
        self.assertEqual(match_release_asset_from_list(assets, "linux-arm64")["name"], f"PhotoOrganizerAI-v{ver}-linux-x64.tar.gz")
        self.assertEqual(match_release_asset_from_list(assets, "macos-arm64")["name"], f"PhotoOrganizerAI-v{ver}-macos-arm64.zip")
        self.assertEqual(match_release_asset_from_list(assets, "android")["name"], f"PhotoOrganizerAI-v{ver}.apk")

        # Verify web_app._build_platforms_from_github_release + _resolve_platform_update_info
        plats = web_app._build_platforms_from_github_release({"assets": assets}, "https://example.com/releases/tag/v1.8.0.86")
        latest = {"version_name": ver, "release_url": "https://example.com/releases/tag/v1.8.0.86", "platforms": plats}
        for os_arg, arch_arg, exp_suffix in (
            ("windows", "64bit", "-win64.zip"),
            ("windows", "32bit", "-win32.zip"),
            ("linux", "x64", "-linux-x64.tar.gz"),
            ("macos", "arm64", "-macos-arm64.zip"),
            ("android", "arm64", ".apk"),
        ):
            resolved = web_app._resolve_platform_update_info(latest, os_arg, target_arch=arch_arg)
            self.assertTrue(
                resolved["download_url"].endswith(exp_suffix),
                f"Expected {os_arg}/{arch_arg} -> {exp_suffix}, got {resolved}",
            )


class TestLanPinPersistenceAndFinalize(unittest.TestCase):
    def test_lan_pin_and_wifi_share_persist_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", tmp_path), \
                 mock.patch.object(config, "CACHE_DB_PATH", tmp_path / "cache.db"), \
                 mock.patch.object(config, "TRASH_DIR", tmp_path / "_Trash_30Days"):
                s1 = web_app.MobileAppState()
                pin1 = s1.lan_pin
                self.assertEqual(len(pin1), 6)
                self.assertTrue(pin1.isdigit())
                self.assertFalse(s1.lan_enabled)

                res = s1.set_lan_enabled(True)
                self.assertTrue(res["ok"])
                self.assertTrue(res["lan_enabled"])
                self.assertEqual(res["pin"], pin1)

                # Restart MobileAppState: must restore exact same PIN and lan_enabled=True
                s2 = web_app.MobileAppState()
                self.assertEqual(s2.lan_pin, pin1)
                self.assertTrue(s2.lan_enabled)

                # Verify profile file content
                prof_file = tmp_path / "_app_profile" / "lan_profile.json"
                self.assertTrue(prof_file.is_file())
                saved = json.loads(prof_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["lan_pin"], pin1)
                self.assertTrue(saved["lan_enabled"])

    def test_linux_desktop_is_desktop_true_and_android_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", tmp_path), \
                 mock.patch.object(config, "CACHE_DB_PATH", tmp_path / "cache.db"), \
                 mock.patch.object(config, "TRASH_DIR", tmp_path / "_Trash_30Days"):
                with mock.patch.object(
                    web_app,
                    "detect_platform_info",
                    return_value=detect_platform_info(sys_platform="linux", os_name="posix", machine="x86_64", env={}),
                ):
                    st_linux = web_app.MobileAppState()
                    self.assertTrue(st_linux.is_desktop)
                with mock.patch.object(
                    web_app,
                    "detect_platform_info",
                    return_value=detect_platform_info(
                        sys_platform="linux", os_name="posix", machine="aarch64", env={"ANDROID_ROOT": "/system"}
                    ),
                ):
                    st_android = web_app.MobileAppState()
                    self.assertFalse(st_android.is_desktop)

    def test_finalize_output_to_source_clears_gallery_realtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            in_dir = tmp_path / "photos"
            out_dir = in_dir / config.OUTPUT_SUBDIR_NAME
            cat_key = config.OUTPUT_FOLDERS[0]
            best_dir = out_dir / cat_key
            best_dir.mkdir(parents=True)

            orig_file = in_dir / "img01.jpg"
            copy_file = best_dir / "img01.jpg"
            orig_file.write_bytes(b"\xff\xd8\xff\xd9" + b"0" * 64)
            copy_file.write_bytes(b"\xff\xd8\xff\xd9" + b"0" * 64)

            with mock.patch.object(config, "BASE_DIR", tmp_path), \
                 mock.patch.object(config, "CACHE_DB_PATH", tmp_path / "cache.db"), \
                 mock.patch.object(config, "TRASH_DIR", tmp_path / "_Trash_30Days"):
                st = web_app.MobileAppState()
                st.current_input_dir = str(in_dir)
                st.current_output_dir = str(out_dir)
                rec = PhotoRecord(path=orig_file, captured_at=None, destination_path=copy_file, category=cat_key)
                st.gallery_items[cat_key]["k1"] = rec
                st.counts[cat_key] = 1
                ver_before = st.gallery_ver

                res = st.finalize_output_to_source(str(in_dir), str(out_dir))
                self.assertTrue(res["ok"])
                self.assertEqual(res["redundant_deleted"], 1)
                self.assertEqual(res["cleared_count"], 1)
                self.assertEqual(len(st.gallery_items[cat_key]), 0)
                self.assertEqual(st.counts[cat_key], 0)
                self.assertGreater(st.gallery_ver, ver_before)


class TestPackagingAndDependencies(unittest.TestCase):
    def test_requirements_win32_and_dependabot_python39_safety(self) -> None:
        root = Path(__file__).resolve().parent.parent
        req32 = (root / "requirements_win32.txt").read_text(encoding="utf-8")
        self.assertIn('python_version < "3.10"', req32)
        self.assertIn('Pillow>=9.5.0,<12.0.0; python_version < "3.10"', req32)
        self.assertIn('Pillow>=12.3.0; python_version >= "3.10"', req32)

        dep_yml = (root / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        self.assertIn('dependency-name: "Pillow"', dep_yml)
        self.assertIn('>=12.0.0', dep_yml)

    def test_universal_installers_and_linux_launcher_exist(self) -> None:
        root = Path(__file__).resolve().parent.parent
        for fname in ("start_linux.sh", "install.sh", "install.ps1"):
            p = root / fname
            self.assertTrue(p.is_file(), f"Missing {fname}")
            txt = p.read_text(encoding="utf-8")
            self.assertGreater(len(txt), 200)
        self.assertIn("tailscale", (root / "start_linux.sh").read_text(encoding="utf-8").lower())
        self.assertIn("uname -s", (root / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("uname -m", (root / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("PROCESSOR_ARCHITECTURE", (root / "install.ps1").read_text(encoding="utf-8"))
        self.assertIn("_app_profile", (root / "install.ps1").read_text(encoding="utf-8"))
        self.assertIn("cache.db", (root / "install.ps1").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
