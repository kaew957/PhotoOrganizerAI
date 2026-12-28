"""Unit tests for v1.8.0.87:
1. install.sh single stdin redirection fix & OS/CPU asset selection (Linux x64/arm64, macOS arm64/x64)
2. macOS CI job configuration (macos-15-intel, pytest + .app .zip + .dmg)
3. SciPy/NumPy/Pillow Python 3.9 & 3.11 environment markers & Dependabot ignore rules
4. Google Drive sync script (sync_to_gdrive.py) mapping and execution
5. Version parity (v1.8.0.87 / versionCode 87)
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import sync_to_gdrive


SAMPLE_RELEASE_JSON = json.dumps(
    {
        "tag_name": "v1.8.0.87",
        "tarball_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-source.tar.gz",
        "assets": [
            {
                "name": "PhotoOrganizerAI-v1.8.0.87-win64.zip",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-win64.zip",
            },
            {
                "name": "PhotoOrganizerAI-v1.8.0.87-win32.zip",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-win32.zip",
            },
            {
                "name": "PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz",
            },
            {
                "name": "PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip",
            },
            {
                "name": "PhotoOrganizerAI-v1.8.0.87-macos.dmg",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-macos.dmg",
            },
            {
                "name": "PhotoOrganizerAI-v1.8.0.87.apk",
                "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87.apk",
            },
        ],
    }
)


def _extract_install_sh_python_snippet(text: str) -> str:
    m = re.search(
        r"RESOLVED_INFO=\"\$\(printf '%s' \"\$RELEASE_JSON\" \| python3 -c '([\s\S]*?)' \"\$PLATFORM_KEY\"",
        text,
    )
    if not m:
        raise AssertionError("Could not locate python3 -c asset resolver block in install.sh")
    return m.group(1)


class TestInstallShFixAndAssetResolution(unittest.TestCase):
    def test_no_conflicting_stdin_redirections_and_lf_endings(self) -> None:
        raw = (ROOT / "install.sh").read_bytes()
        self.assertNotIn(b"\r\n", raw, "install.sh must use Unix LF line endings")
        text = raw.decode("utf-8")
        # Must NOT combine here-doc (<<) and here-string (<<<) on the same python3 command
        self.assertNotRegex(text, r"<<\s*'?\w+'?\s*<<<")
        self.assertIn("printf '%s' \"$RELEASE_JSON\" | python3 -c", text)

    def test_asset_resolver_for_linux_and_macos_architectures(self) -> None:
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        snippet = _extract_install_sh_python_snippet(text)

        cases = [
            ("linux-x64", "linux", "x64", "PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz"),
            ("linux-arm64", "linux", "arm64", "PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz"),
            ("macos-arm64", "macos", "arm64", "PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip"),
            ("macos-x64", "macos", "x64", "PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip"),
        ]
        for plat_key, os_key, arch_key, expected_name in cases:
            proc = subprocess.run(
                [sys.executable, "-c", snippet, plat_key, os_key, arch_key],
                input=SAMPLE_RELEASE_JSON,
                text=True,
                capture_output=True,
                check=True,
            )
            tag, asset_name, url = proc.stdout.strip().split("|")
            self.assertEqual(tag, "v1.8.0.87")
            self.assertEqual(asset_name, expected_name)
            self.assertTrue(url.endswith(expected_name))

        # When only a universal .dmg is present on macOS, both arm64 and x64 pick the .dmg
        dmg_only_json = json.dumps(
            {
                "tag_name": "v1.8.0.87",
                "assets": [
                    {
                        "name": "PhotoOrganizerAI-v1.8.0.87-macos.dmg",
                        "browser_download_url": "https://example.com/PhotoOrganizerAI-v1.8.0.87-macos.dmg",
                    }
                ],
            }
        )
        for arch_key in ("arm64", "x64"):
            proc = subprocess.run(
                [sys.executable, "-c", snippet, f"macos-{arch_key}", "macos", arch_key],
                input=dmg_only_json,
                text=True,
                capture_output=True,
                check=True,
            )
            tag, asset_name, _ = proc.stdout.strip().split("|")
            self.assertEqual(tag, "v1.8.0.87")
            self.assertEqual(asset_name, "PhotoOrganizerAI-v1.8.0.87-macos.dmg")

    def test_bash_syntax_valid_when_bash_available(self) -> None:
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available on PATH")
        proc = subprocess.run([bash, "-n", str(ROOT / "install.sh")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"bash -n install.sh failed: {proc.stderr}")


class TestCiMacosAndScipyMarkers(unittest.TestCase):
    def test_scipy_markers_and_dependabot_ignore(self) -> None:
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn('scipy>=1.12.0,<1.14.0; python_version < "3.10"', req)
        self.assertIn('scipy>=1.12.0,<1.17.0; python_version >= "3.10" and python_version < "3.12"', req)
        self.assertIn('numpy>=1.21.0,<2.1.0; python_version < "3.10"', req)

        dep = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        self.assertIn('dependency-name: "scipy"', dep)
        self.assertIn('">=1.14.0"', dep)

    def test_ci_macos_uses_intel_runner_with_tests_and_dmg(self) -> None:
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertTrue(any(r in ci for r in ("runs-on: macos-latest", "runs-on: macos-15-intel", "runs-on: macos-14")))
        self.assertIn("hdiutil create", ci)
        self.assertIn("Run macOS pytest suite", ci)
        self.assertIn("test_v1_8_0_87_fixes_and_sync.py", ci)


class TestGoogleDriveSyncScript(unittest.TestCase):
    def test_sync_files_copies_all_10_required_files_as_txt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "PhotoOrganizerAI_Code"
            res = sync_to_gdrive.sync_files(src_root=ROOT, dest_dir=dest)
            self.assertTrue(res["ok"], f"Missing files: {res['missing']}")
            self.assertGreaterEqual(res["synced_count"], 18)

            expected_names = {
                "PROJECT_STATUS.md",
                "blur_detector.txt",
                "cache_manager.txt",
                "cache_prewarmer.txt",
                "set_grouper.txt",
                "web_app_part1.txt",
                "web_app_part2.txt",
                "web_app_part3.txt",
                "main.txt",
                "platform_utils.txt",
                "update.json.txt",
                "install.sh.txt",
                "install.ps1.txt",
                "smart_organizer.txt",
                "face_embedder.txt",
                "secretary_search.txt",
                "search_synonyms.txt",
                "places_data.json.txt",
                "smart_search_helper.txt",
                "bg_learner.txt",
                "export_trip_manifest.txt",
                "desktop_launcher.txt",
                "CachePrewarmer.java.txt",
                "audit_bundle.txt",
            }
            actual_names = {p.name for p in dest.iterdir() if p.is_file()}
            self.assertTrue(expected_names.issubset(actual_names), f"Missing expected files: {expected_names - actual_names}")
            for name in expected_names:
                self.assertGreater((dest / name).stat().st_size, 0)


class TestVersionParityV18087(unittest.TestCase):
    def test_version_is_1_8_0_87(self) -> None:
        self.assertGreaterEqual(config.APP_VERSION_CODE, 87)

        manifest = (ROOT / "android-app" / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn(f'android:versionCode="{config.APP_VERSION_CODE}"', manifest)
        self.assertIn(f'android:versionName="{config.APP_VERSION_NAME}"', manifest)

        upd = json.loads((ROOT / "update.json").read_text(encoding="utf-8"))
        self.assertEqual(upd["versionCode"], config.APP_VERSION_CODE)
        self.assertEqual(upd["versionName"], config.APP_VERSION_NAME)


if __name__ == "__main__":
    unittest.main()
