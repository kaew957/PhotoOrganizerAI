"""Unit tests for Local Server Security (Token, Host, Origin, CORS) and Windows Updater (HTTPS & Zip-Slip)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import web_app
from core.windows_updater import (
    build_windows_updater_script,
    safe_extract_zip,
    validate_https_update_url,
    validate_zip_members,
    write_and_launch_windows_updater,
)


class TestLocalServerSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="poai_sec_srv_"))
        self.server, self.state = web_app.create_server(
            host="127.0.0.1",
            port=0,
            cache_db_path=self.tmp / "cache.db",
            trash_dir=self.tmp / "trash",
        )
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.state.cloud_manager.close()
        self.state.cache_manager.close()
        for p in sorted(self.tmp.rglob("*"), reverse=True):
            try:
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    p.rmdir()
            except OSError:
                pass
        try:
            self.tmp.rmdir()
        except OSError:
            pass

    def test_health_exempt_from_token_but_requires_valid_host(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/health")
        r = conn.getresponse()
        body = json.loads(r.read().decode("utf-8"))
        self.assertEqual(r.status, 200)
        self.assertTrue(body["ok"])
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
        conn.close()

        # DNS Rebinding attempt via evil Host header must be rejected with 403
        conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn2.request("GET", "/api/health", headers={"Host": "evil.attacker.com:8080"})
        r2 = conn2.getresponse()
        r2.read()
        self.assertEqual(r2.status, 403)
        conn2.close()

    def test_api_requires_valid_session_token(self) -> None:
        self.assertGreaterEqual(len(self.state.session_token), 32)

        # Missing token -> 401
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/status")
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 401)
        conn.close()

        # Wrong token -> 401
        conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn2.request("GET", "/api/status", headers={"X-Session-Token": "wrong-token"})
        r2 = conn2.getresponse()
        r2.read()
        self.assertEqual(r2.status, 401)
        conn2.close()

        # Valid token in header -> 200
        conn3 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn3.request("GET", "/api/status", headers={"X-Session-Token": self.state.session_token})
        r3 = conn3.getresponse()
        data3 = json.loads(r3.read().decode("utf-8"))
        self.assertEqual(r3.status, 200)
        self.assertIn("run_state", data3)
        conn3.close()

        # Valid token in query param (for <img>/<audio>/EventSource) -> 200
        conn4 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn4.request("GET", f"/api/status?token={self.state.session_token}")
        r4 = conn4.getresponse()
        r4.read()
        self.assertEqual(r4.status, 200)
        conn4.close()

    def test_post_origin_check_blocks_cross_origin(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(
            "POST",
            "/api/scan/stop",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "X-Session-Token": self.state.session_token,
            },
        )
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 403)
        conn.close()

        # Matching localhost Origin + valid token -> allowed
        conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn2.request(
            "POST",
            "/api/scan/stop",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://localhost:{self.port}",
                "Host": f"localhost:{self.port}",
                "X-Session-Token": self.state.session_token,
            },
        )
        r2 = conn2.getresponse()
        r2.read()
        self.assertEqual(r2.status, 200)
        conn2.close()


class TestWindowsUpdaterSecurity(unittest.TestCase):
    def test_https_only_validation(self) -> None:
        self.assertEqual(
            validate_https_update_url("https://github.com/kaew957/PhotoOrganizerAI/releases"),
            "https://github.com/kaew957/PhotoOrganizerAI/releases",
        )
        for bad in (
            "http://github.com/kaew957/PhotoOrganizerAI/releases",
            "file:///C:/evil.zip",
            "ftp://example.com/app.zip",
            "",
        ):
            with self.assertRaises(ValueError):
                validate_https_update_url(bad)

    def test_zip_path_traversal_blocked_and_safe_zip_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dest = root / "extract"
            dest.mkdir()

            evil_zip = root / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../../outside.txt", "pwned")

            with self.assertRaises(ValueError):
                validate_zip_members(evil_zip, dest)
            with self.assertRaises(ValueError):
                safe_extract_zip(evil_zip, dest)
            self.assertFalse((root / "outside.txt").exists())

            abs_zip = root / "abs.zip"
            with zipfile.ZipFile(abs_zip, "w") as zf:
                zf.writestr("C:/Windows/System32/evil.dll", "pwned")
            with self.assertRaises(ValueError):
                validate_zip_members(abs_zip, dest)

            # write_and_launch_windows_updater must reject HTTP release_url and traversal zip
            with self.assertRaises(ValueError):
                write_and_launch_windows_updater(
                    zip_path=evil_zip,
                    app_dir=dest,
                    exe_path=dest / "PhotoOrganizerAI.exe",
                    target_pid=999999,
                    release_url="http://insecure.example/release",
                )

            good_zip = root / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("PhotoOrganizerAI/app.txt", "ok")
            extracted = safe_extract_zip(good_zip, dest)
            self.assertEqual(extracted, ["PhotoOrganizerAI/app.txt"])
            self.assertEqual((dest / "PhotoOrganizerAI" / "app.txt").read_text(encoding="utf-8"), "ok")

            ps_script = build_windows_updater_script(
                zip_path=good_zip,
                app_dir=dest,
                exe_path=dest / "PhotoOrganizerAI.exe",
                target_pid=999999,
                release_url="https://github.com/kaew957/PhotoOrganizerAI/releases",
            )
            self.assertIn("Blocked zip path traversal entry", ps_script)
            self.assertIn("ZipFile]::OpenRead", ps_script)


if __name__ == "__main__":
    unittest.main()
