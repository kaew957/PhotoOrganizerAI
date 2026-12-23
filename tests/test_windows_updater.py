"""Unit tests for Windows Auto-Update asset matching, script generation, and flow."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.platform_utils import match_release_asset_from_list, resolve_release_asset
from core.windows_updater import (
    build_windows_updater_script,
    is_protected_update_relpath,
    unwrap_zip_root_dir,
)


def test_release_asset_matching_win64_and_win32():
    assets = [
        {"name": "PhotoOrganizerAI-v1.8.0.90.apk", "browser_download_url": "https://example.com/app.apk"},
        {"name": "PhotoOrganizerAI-v1.8.0.90-win64.zip", "browser_download_url": "https://example.com/win64.zip"},
        {"name": "PhotoOrganizerAI-v1.8.0.90-win32.zip", "browser_download_url": "https://example.com/win32.zip"},
        {"name": "PhotoOrganizerAI-v1.8.0.90-linux-x64.tar.gz", "browser_download_url": "https://example.com/linux.tar.gz"},
    ]

    w64 = match_release_asset_from_list(assets, "win64")
    assert w64 is not None
    assert w64["name"] == "PhotoOrganizerAI-v1.8.0.90-win64.zip"

    w32 = match_release_asset_from_list(assets, "win32")
    assert w32 is not None
    assert w32["name"] == "PhotoOrganizerAI-v1.8.0.90-win32.zip"

    resolved64 = resolve_release_asset("1.8.0.90", platform_key="win64")
    assert resolved64["file_name"] == "PhotoOrganizerAI-v1.8.0.90-win64.zip"
    assert resolved64["install_mode"] == "windows_zip"


def test_protected_relpath_and_unwrap_zip_root_dir(tmp_path: Path):
    assert is_protected_update_relpath("cache.db") is True
    assert is_protected_update_relpath("cache.db-wal") is True
    assert is_protected_update_relpath("cache.db-shm") is True
    assert is_protected_update_relpath("_app_profile/Default/Preferences") is True
    assert is_protected_update_relpath("sub/something.db") is True
    assert is_protected_update_relpath("PhotoOrganizerAI.exe") is False
    assert is_protected_update_relpath("_internal/python311.dll") is False

    # Nested single top-level folder should be unwrapped
    nested_root = tmp_path / "extract_nested"
    (nested_root / "PhotoOrganizerAI").mkdir(parents=True)
    (nested_root / "PhotoOrganizerAI" / "PhotoOrganizerAI.exe").write_text("exe", encoding="utf-8")
    assert unwrap_zip_root_dir(nested_root) == nested_root / "PhotoOrganizerAI"

    # Flat layout should stay as extract_dir
    flat_root = tmp_path / "extract_flat"
    flat_root.mkdir(parents=True)
    (flat_root / "PhotoOrganizerAI.exe").write_text("exe", encoding="utf-8")
    (flat_root / "_internal").mkdir()
    assert unwrap_zip_root_dir(flat_root) == flat_root


def test_build_windows_updater_script_contains_safety_guards(tmp_path: Path):
    log_path = tmp_path / "photoorganizer_update.log"
    script = build_windows_updater_script(
        zip_path=tmp_path / "update.zip",
        app_dir=tmp_path / "PhotoOrganizerAI",
        exe_path=tmp_path / "PhotoOrganizerAI" / "PhotoOrganizerAI.exe",
        target_pid=4242,
        release_url="https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v1.8.0.90",
        log_path=log_path,
        timeout_seconds=30,
    )

    assert "$TargetPid = 4242" in script
    assert "Get-Process -Id $TargetPid" in script
    assert "Stop-Process -Id $TargetPid -Force" in script
    assert "Expand-Archive" in script
    assert "$TopItems.Count -eq 1 -and $TopItems[0].PSIsContainer" in script
    assert "'cache.db'" in script
    assert "'cache.db-wal'" in script
    assert "'cache.db-shm'" in script
    assert "'_app_profile'" in script
    assert "photoorganizer_update.log" in script
    assert "Start-Process -FilePath $ExePath" in script
    assert "Show-UpdateError" in script
    assert "Start-Process $ReleaseUrl" in script


def test_app_state_windows_self_update_mock_flow(tmp_path: Path):
    import web_app

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("PhotoOrganizerAI/PhotoOrganizerAI.exe", b"new-exe-bytes")
    zip_bytes = buf.getvalue()
    expected_sha = hashlib.sha256(zip_bytes).hexdigest()

    state = web_app.MobileAppState()
    shutdown_mock = MagicMock()
    state.shutdown_callback = shutdown_mock
    state.update_latest = {
        "version_name": "1.8.0.90",
        "version_code": 90,
        "release_url": "https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v1.8.0.90",
        "platforms": {
            "win64": {
                "fileName": "PhotoOrganizerAI-v1.8.0.90-win64.zip",
                "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.8.0.90/PhotoOrganizerAI-v1.8.0.90-win64.zip",
                "sha256": expected_sha,
                "releaseUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v1.8.0.90",
            }
        },
    }

    class _FakeResp:
        def __init__(self, payload: bytes):
            self._stream = io.BytesIO(payload)

        def read(self, n: int = -1) -> bytes:
            return self._stream.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_app_dir = tmp_path / "PhotoOrganizerAI"
    fake_app_dir.mkdir(parents=True)
    fake_exe = fake_app_dir / "PhotoOrganizerAI.exe"

    with patch.object(web_app.os, "name", "nt"), \
         patch.object(web_app, "secure_urlopen", return_value=_FakeResp(zip_bytes)), \
         patch.object(web_app, "write_and_launch_windows_updater", return_value={"ok": True, "log_path": str(tmp_path / "photoorganizer_update.log")}) as mock_launch, \
         patch.object(web_app.threading, "Timer", side_effect=lambda _delay, fn: SimpleNamespace(start=fn)):
        res = state.windows_self_update(client_arch="64bit", app_dir=fake_app_dir, exe_path=fake_exe)

    assert res["ok"] is True
    assert res["mode"] == "windows_self_update"
    assert res["restarting"] is True
    assert mock_launch.called
    assert shutdown_mock.called
