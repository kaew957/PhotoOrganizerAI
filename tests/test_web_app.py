"""End-to-end tests for the PhotoOrganizerAI Mobile Web App (web_app.py)."""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import web_app


def _make_sharp_image(path: Path, seed: int = 1) -> None:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, size=(180, 180, 3), dtype=np.uint8)
    cv2.rectangle(img, (20, 20), (160, 160), (255, 255, 255), 3)
    cv2.imwrite(str(path), img)


def _make_blurry_image(path: Path) -> None:
    img = np.full((180, 180, 3), 120, dtype=np.uint8)
    cv2.GaussianBlur(img, (21, 21), 10, dst=img)
    cv2.imwrite(str(path), img)


class TestMobileWebApp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="poai_web_test_"))
        self.input_dir = self.tmp / "in"
        self.output_dir = self.tmp / "out"
        self.input_dir.mkdir()
        self.db_path = self.tmp / "cache.db"
        self.trash_dir = self.tmp / "trash"

        _make_sharp_image(self.input_dir / "sharp_1.jpg", seed=10)
        _make_sharp_image(self.input_dir / "sharp_2.jpg", seed=99)
        _make_blurry_image(self.input_dir / "blurry_1.jpg")

        self.server, self.state = web_app.create_server(
            host="127.0.0.1",
            port=0,
            cache_db_path=self.db_path,
            trash_dir=self.trash_dir,
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.state.cloud_manager.close()
        self.state.cache_manager.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _get(self, path: str) -> bytes:
        req = urllib.request.Request(
            self.base_url + path,
            headers={"X-Session-Token": self.state.session_token},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.read()

    def _get_json(self, path: str) -> dict:
        return json.loads(self._get(path).decode("utf-8"))

    def _post_json(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Session-Token": self.state.session_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_mobile_pwa_shell_and_full_scan_trash_restore_flow(self) -> None:
        html = self._get("/").decode("utf-8")
        self.assertIn("PhotoOrganizerAI", html)
        self.assertIn("bottom-nav", html)

        manifest = self._get_json("/manifest.json")
        self.assertEqual(manifest["display"], "standalone")

        health = self._get_json("/api/health")
        self.assertTrue(health["ok"])

        # Start full 3-task scan via API
        started = self._post_json(
            "/api/scan/start",
            {
                "input_dir": str(self.input_dir),
                "output_dir": str(self.output_dir),
                "blur_threshold": 100.0,
                "mode": "copy",
                "run_blur": True,
                "run_duplicates": True,
                "run_grouping": True,
            },
        )
        self.assertTrue(started["ok"])

        # Wait for scan to finish (allow enough time for cold CLIP weight loading on CPU)
        deadline = time.time() + 120.0
        status = {}
        while time.time() < deadline:
            status = self._get_json("/api/status")
            if status["run_state"] == "idle" and status["progress"] >= 1.0:
                break
            time.sleep(0.1)

        self.assertEqual(status["run_state"], "idle")
        self.assertEqual(status["last_error"], "")
        self.assertIn("เสร็จสิ้น!", status["status_message"])
        self.assertEqual(status["counts"]["blurry"], 1)

        # Gallery should auto-check the blurry image
        gal = self._get_json(
            "/api/gallery?category=" + urllib.parse.quote(config.FOLDER_BLURRY_OR_CLOSED_EYES)
        )
        self.assertEqual(gal["total"], 1)
        self.assertEqual(gal["checked_count"], 1)

        # Checked filenames endpoint (used by iPhone Shortcuts remote delete)
        chk = self._get_json(
            "/api/gallery/checked?category=" + urllib.parse.quote(config.FOLDER_BLURRY_OR_CLOSED_EYES)
        )
        self.assertEqual(chk["count"], 1)
        self.assertEqual(chk["stems"], ["blurry_1"])

        # Thumbnail endpoint returns valid JPEG bytes
        thumb = self._get("/api/thumb?size=160&path=" + urllib.parse.quote(gal["items"][0]["active_path"]))
        self.assertTrue(thumb.startswith(b"\xff\xd8"))

        # Move checked blurry photo to 30-day trash
        trashed = self._post_json(
            "/api/gallery/action",
            {"category": config.FOLDER_BLURRY_OR_CLOSED_EYES, "action": "trash"},
        )
        self.assertTrue(trashed["ok"])
        self.assertEqual(trashed["succeeded"], 1)
        self.assertFalse((self.input_dir / "blurry_1.jpg").exists())

        # Verify trash lists 1 item and restore brings it back
        trash_data = self._get_json("/api/trash")
        self.assertEqual(trash_data["summary"]["item_count"], 1)
        tid = trash_data["items"][0]["trash_id"]

        restored = self._post_json("/api/trash/restore", {"trash_ids": [tid]})
        self.assertEqual(restored["succeeded"], 1)
        self.assertTrue((self.input_dir / "blurry_1.jpg").exists())

        # Verify history recorded the session
        hist = self._get_json("/api/history")
        self.assertGreaterEqual(len(hist["sessions"]), 1)
        sid = hist["sessions"][0]["session_id"]

        # Simulate app restart / power outage by clearing RAM state and restoring from cache.db via /api/history/load
        for cat in self.state.gallery_items:
            self.state.gallery_items[cat].clear()
            self.state.checked_keys[cat].clear()
        self.state.counts = {"best": 0, "set": 0, "dup": 0, "blurry": 0}

        loaded = self._post_json("/api/history/load", {"session_id": sid})
        self.assertTrue(loaded["ok"])
        self.assertGreaterEqual(loaded["loaded_count"], 1)
        st_loaded = self._get_json("/api/status")
        self.assertIsNotNone(st_loaded["latest_session"])
        self.assertEqual(st_loaded["latest_session"]["session_id"], sid)

        # Verify /api/resume shows cached files, then /api/cache/clear removes them, then /api/scan/rescan works
        res_info = self._get_json("/api/resume?input_dir=" + urllib.parse.quote(str(self.input_dir)))
        self.assertTrue(res_info["has_cache"])

        # Verify external sources APIs (drives, connect-info, upload, download)
        drives = self._get_json("/api/external/drives")
        self.assertIn("drives", drives)
        cinfo = self._get_json("/api/external/connect-info")
        self.assertIn("pin", cinfo)
        self.assertEqual(len(cinfo["pin"]), 6)
        up_req = urllib.request.Request(
            self.base_url + "/api/external/upload?device=TestIPhone&filename=test_up.jpg",
            data=(self.input_dir / "sharp_1.jpg").read_bytes(),
            headers={"Content-Type": "application/octet-stream", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=5) as resp:
            up_res = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(up_res["ok"])
        saved_p = Path(up_res["saved_path"])
        self.assertTrue(saved_p.is_file())
        dl_bytes = self._get("/api/download?path=" + urllib.parse.quote(str(saved_p)))
        self.assertTrue(dl_bytes.startswith(b"\xff\xd8"))
        shutil.rmtree(saved_p.parent, ignore_errors=True)

        cleared = self._post_json("/api/cache/clear", {"input_dir": str(self.input_dir)})
        self.assertTrue(cleared["ok"])
        res_after = self._get_json("/api/resume?input_dir=" + urllib.parse.quote(str(self.input_dir)))
        self.assertFalse(res_after["has_cache"])

        rescanned = self._post_json(
            "/api/scan/rescan",
            {
                "input_dir": str(self.input_dir),
                "output_dir": str(self.output_dir),
                "blur_threshold": 100.0,
                "mode": "copy",
                "run_blur": True,
                "run_duplicates": True,
                "run_grouping": True,
            },
        )
        self.assertTrue(rescanned["ok"])
        deadline = time.time() + 15.0
        while time.time() < deadline:
            st2 = self._get_json("/api/status")
            if st2["run_state"] == "idle" and st2["progress"] >= 1.0:
                self.assertEqual(st2["last_error"], "")
                break
            time.sleep(0.1)

    def test_v160_blur_levels_cross_subfolder_delete_and_set_stars(self) -> None:
        from core.blur_detector import classify_blur_type
        from core.best_picker import pick_best_in_sets
        from core.models import PhotoRecord, PhotoSet
        from datetime import datetime

        # 1. Verify all 6 photography blur classifications + flat/white graphic guard
        self.assertEqual(classify_blur_type(300, 320, 280, 320, 1.05, 0.0, 100)[0], "sharp")
        self.assertEqual(classify_blur_type(80, 220, 40, 220, 1.05, 0.08, 100, 0.05, 0.02, 35.0)[0], "bokeh")
        self.assertEqual(classify_blur_type(80, 220, 40, 220, 1.05, 0.0, 100, 0.05, 0.02, 22.0)[0], "portrait_dof")
        # White-background map / bottle / news graphic must NOT be misclassified as bokeh or portrait_dof!
        self.assertEqual(classify_blur_type(110, 260, 15, 260, 1.05, 0.65, 100, 0.70, 0.65, 8.0)[0], "sharp")
        self.assertEqual(classify_blur_type(95, 35, 220, 35, 1.05, 0.0, 100, 0.05, 0.02, 30.0)[0], "back_focus")
        self.assertEqual(classify_blur_type(40, 35, 42, 38, 1.55, 0.0, 100, 0.10, 0.0, 20.0)[0], "motion_blur")
        self.assertEqual(classify_blur_type(40, 35, 42, 38, 1.05, 0.0, 100, 0.10, 0.0, 20.0)[0], "soft_blur")

        # 2. Verify set star ratings & recommendation notes + #1 Best Pick shown in Review Sets
        p1 = self.input_dir / "sharp_1.jpg"
        p2 = self.input_dir / "sharp_2.jpg"
        r1 = PhotoRecord(path=p1, captured_at=datetime.now(), effective_sharpness=450.0, laplacian_var=450.0, width=100, height=100, set_id=1)
        r2 = PhotoRecord(path=p2, captured_at=datetime.now(), effective_sharpness=140.0, laplacian_var=140.0, width=100, height=100, set_id=1)
        best_list, rev_list, _ = pick_best_in_sets([PhotoSet(set_id=1, photos=[r1, r2])], [], [])
        self.assertEqual(len(best_list), 1)
        self.assertEqual(len(rev_list), 1)
        self.assertGreaterEqual(best_list[0].star_rating, 4)
        self.assertEqual(best_list[0].set_rank, 1)
        self.assertIn("แนะนำ", best_list[0].recommend_note)
        self.assertEqual(rev_list[0].set_rank, 2)
        self.assertIn(best_list[0].path.name, rev_list[0].recommend_note)
        self.assertGreaterEqual(rev_list[0].star_rating, 1)

        # Inject into state gallery and confirm Review Sets includes #1 Best Pick right ahead of #2
        from core.cache_manager import normalize_path_key
        self.state.gallery_items[config.FOLDER_BEST_PICKS][normalize_path_key(r1.path)] = r1
        self.state.gallery_items[config.FOLDER_REVIEW_SETS][normalize_path_key(r2.path)] = r2
        rev_gal = self._get_json("/api/gallery?category=" + urllib.parse.quote(config.FOLDER_REVIEW_SETS))
        self.assertGreaterEqual(len(rev_gal["items"]), 2)
        set1_items = [x for x in rev_gal["items"] if x["set_id"] == 1]
        self.assertEqual([x["set_rank"] for x in set1_items], [1, 2])
        self.assertTrue(set1_items[0]["is_set_best"])

        # 3. Verify cross-subfolder deletion cleans copies across ALL output subfolders
        stale_set_dir = self.output_dir / config.FOLDER_REVIEW_SETS / "Set_001"
        stale_best_dir = self.output_dir / config.FOLDER_BEST_PICKS
        stale_set_dir.mkdir(parents=True, exist_ok=True)
        stale_best_dir.mkdir(parents=True, exist_ok=True)
        orig_copy = self.input_dir / "cross_test.jpg"
        shutil.copy2(p1, orig_copy)
        c1 = stale_set_dir / "cross_test.jpg"
        c2 = stale_best_dir / "cross_test.jpg"
        shutil.copy2(orig_copy, c1)
        shutil.copy2(orig_copy, c2)
        rec_del = PhotoRecord(
            path=orig_copy,
            captured_at=datetime.now(),
            category=config.FOLDER_BLURRY_OR_CLOSED_EYES,
            destination_path=c2,
        )
        res = self.state.trash_manager.delete_permanently([rec_del], extra_search_roots=[self.output_dir])
        self.assertEqual(res.succeeded_count, 1)
        self.assertFalse(orig_copy.exists())
        self.assertFalse(c1.exists())
        self.assertFalse(c2.exists())
        self.assertFalse(stale_set_dir.exists())

        # 4. Verify finalize_output_to_source: deletes redundant Copy-mode copies & returns Move-mode files back to source
        self.state.current_input_dir = str(self.input_dir)
        self.state.current_output_dir = str(self.output_dir)
        redundant_copy = stale_best_dir / "sharp_1.jpg"
        moved_only = stale_best_dir / "moved_back_photo.jpg"
        stale_best_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p1, redundant_copy)
        shutil.copy2(p1, moved_only)
        fin = self._post_json("/api/organize/finalize", {})
        self.assertTrue(fin["ok"])
        self.assertGreaterEqual(fin["redundant_deleted"], 1)
        self.assertEqual(fin["moved_back"], 1)
        self.assertFalse(redundant_copy.exists())
        self.assertFalse(moved_only.exists())
        self.assertTrue((self.input_dir / "moved_back_photo.jpg").exists())
        self.assertTrue(p1.exists())

    def test_v163_duplicate_folder_names_and_session_import_reset(self) -> None:
        from web_app import _discover_quick_folders

        # 1. Duplicate folder names (DCIM/Facebook & Pictures/Facebook) must BOTH appear with distinct labels
        sim_root = self.input_dir.parent / "sim_android"
        fb1 = sim_root / "DCIM" / "Facebook"
        fb2 = sim_root / "Pictures" / "Facebook"
        fb1.mkdir(parents=True)
        fb2.mkdir(parents=True)
        shutil.copy2(self.input_dir / "sharp_1.jpg", fb1 / "fb_a.jpg")
        shutil.copy2(self.input_dir / "sharp_2.jpg", fb2 / "fb_b.jpg")

        folders = _discover_quick_folders(base_root=sim_root)
        labels = [f["label"] for f in folders]
        paths = [f["path"] for f in folders]
        self.assertIn(str(fb1.resolve()), paths)
        self.assertIn(str(fb2.resolve()), paths)
        self.assertIn("Facebook (DCIM/Facebook)", labels)
        self.assertIn("Facebook (Pictures/Facebook)", labels)

        # 2. Imported folder is active_in_session only during the current session (cleared when session resets)
        self.state.session_imported_paths.clear()
        up_req = urllib.request.Request(
            self.base_url + "/api/external/upload?device=TestResetDev&filename=img1.jpg",
            data=(self.input_dir / "sharp_1.jpg").read_bytes(),
            headers={"Content-Type": "application/octet-stream", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=5) as resp:
            up_res = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(up_res["ok"])
        saved_dir = Path(up_res["folder_path"]).resolve()

        drives_now = self._get_json("/api/external/drives")["drives"]
        match_now = [d for d in drives_now if d["path"] == str(saved_dir)]
        self.assertEqual(len(match_now), 1)
        self.assertTrue(match_now[0]["active_in_session"])

        # Simulate app reopen (session_imported_paths cleared) -> active_in_session becomes False
        self.state.session_imported_paths.clear()
        drives_reopen = self._get_json("/api/external/drives")["drives"]
        match_reopen = [d for d in drives_reopen if d["path"] == str(saved_dir)]
        self.assertEqual(len(match_reopen), 1)
        self.assertFalse(match_reopen[0]["active_in_session"])

        # Clean up test imported folder via new clear-imports endpoint
        cl = self._post_json("/api/external/clear-imports", {"path": str(saved_dir)})
        self.assertTrue(cl["ok"])
        self.assertFalse(saved_dir.exists())

    def test_v164_history_delete_and_multi_device_iphone_ipad_isolation(self) -> None:
        # 1. History delete single & clear_all
        s1 = self.state.cache_manager.create_scan_session(str(self.input_dir), str(self.output_dir), "Blur", "inplace", 3)
        s2 = self.state.cache_manager.create_scan_session(str(self.input_dir), str(self.output_dir), "Blur", "inplace", 5)
        h0 = self._get_json("/api/history")["sessions"]
        self.assertGreaterEqual(len(h0), 2)
        del1 = self._post_json("/api/history/delete", {"session_id": s1})
        self.assertTrue(del1["ok"])
        self.assertEqual(del1["deleted"], 1)
        h1_ids = [s["session_id"] for s in self._get_json("/api/history")["sessions"]]
        self.assertNotIn(s1, h1_ids)
        self.assertIn(s2, h1_ids)
        del_all = self._post_json("/api/history/delete", {"clear_all": True})
        self.assertTrue(del_all["ok"])
        self.assertEqual(len(self._get_json("/api/history")["sessions"]), 0)

        # 2. Switching from iPhone to iPad uploads into separate per-device/per-batch folders and bumps external_import_ver
        v0 = self._get_json("/api/status")["external_import_ver"]
        r_iphone = urllib.request.Request(
            self.base_url + "/api/external/upload?device=iPhone&folder=100101&filename=ip1.jpg",
            data=(self.input_dir / "sharp_1.jpg").read_bytes(),
            headers={"Content-Type": "application/octet-stream", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with urllib.request.urlopen(r_iphone, timeout=5) as resp:
            j_ip = json.loads(resp.read().decode("utf-8"))
        r_ipad = urllib.request.Request(
            self.base_url + "/api/external/upload?device=iPad&folder=100202&filename=pad1.jpg",
            data=(self.input_dir / "sharp_2.jpg").read_bytes(),
            headers={"Content-Type": "application/octet-stream", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with urllib.request.urlopen(r_ipad, timeout=5) as resp:
            j_pad = json.loads(resp.read().decode("utf-8"))
        self.assertNotEqual(j_ip["folder_path"], j_pad["folder_path"])
        st = self._get_json("/api/status")
        self.assertGreater(st["external_import_ver"], v0)
        self.assertEqual(st["last_imported_path"], str(Path(j_pad["folder_path"]).resolve()))

        # Dismiss iPhone chip -> iPad remains active_in_session
        dis = self._post_json("/api/external/dismiss-import", {"path": j_ip["folder_path"]})
        self.assertTrue(dis["ok"])
        drives = self._get_json("/api/external/drives")["drives"]
        pad_match = [d for d in drives if d["path"] == str(Path(j_pad["folder_path"]).resolve())]
        self.assertEqual(len(pad_match), 1)
        self.assertTrue(pad_match[0]["active_in_session"])

        # Clean up test folders
        self._post_json("/api/external/clear-imports", {"path": str(Path(j_ip["folder_path"]).parent)})
        self._post_json("/api/external/clear-imports", {"path": str(Path(j_pad["folder_path"]).parent)})

    def test_ios_delete_shortcut_button_only_on_ios_and_android_scheme_guard(self) -> None:
        html = self._get("/").decode("utf-8")
        # Must gate #btnIosDelete strictly on isIOSClient (never OR galHasImported)
        self.assertIn("if (btnIos) btnIos.style.display = isIOSClient ? 'flex' : 'none';", html)
        self.assertNotIn("(isIOSClient || galHasImported)", html)
        self.assertIn("!/Android|Windows|Linux/i.test(navigator.userAgent || '')", html)
        self.assertIn("!window.AndroidBridge", html)

        # Android MainActivity must intercept shortcuts:// in shouldOverrideUrlLoading
        main_java = (PROJECT_ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("shouldOverrideUrlLoading", main_java)
        self.assertIn('lower.startsWith("shortcuts://")', main_java)

    def test_legacy_keystore_reinstall_warning_and_android_shortcut(self) -> None:
        # 1. Verify update.json contains migration fields with Thai + English reinstall_notice
        manifest_path = PROJECT_ROOT / "update.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIn("requires_reinstall", manifest)
        self.assertIsInstance(manifest.get("requires_reinstall"), bool)
        min_compat = int(manifest.get("min_compatible_version_code") or 0)
        self.assertEqual(min_compat, 50)
        notice = str(manifest.get("reinstall_notice") or "")
        self.assertIn("ถอนการติดตั้ง", notice)
        self.assertIn("uninstall", notice.lower())

        # 2. Verify /api/update-manifest serves the migration fields
        served = self._get_json("/api/update-manifest")
        self.assertIn("requires_reinstall", served)
        self.assertIsInstance(served.get("requires_reinstall"), bool)
        self.assertEqual(served.get("min_compatible_version_code"), 50)
        self.assertIn("ถอนการติดตั้ง", served.get("reinstall_notice", ""))

        # 3. Verify compatibility helper: legacy (< 50) needs reinstall; migrated (>= 50) does NOT
        self.assertTrue(web_app._needs_reinstall_for_update(25, True, min_compat, 51))
        self.assertTrue(web_app._needs_reinstall_for_update(49, True, min_compat, 51))
        self.assertFalse(web_app._needs_reinstall_for_update(50, True, min_compat, 51))
        self.assertFalse(web_app._needs_reinstall_for_update(min_compat + 5, True, min_compat, min_compat + 10))
        self.assertTrue(web_app._needs_reinstall_for_update(25, True, 0, 50))
        self.assertFalse(web_app._needs_reinstall_for_update(50, False, 0, 51))

        # 4. Verify check_for_updates() against local /api/update-manifest for legacy vs migrated versionCode
        orig_code = config.APP_VERSION_CODE
        orig_name = config.APP_VERSION_NAME
        try:
            config.APP_VERSION_CODE = 25
            config.APP_VERSION_NAME = "1.8.0"
            r_legacy = self.state.check_for_updates(self.base_url + f"/api/update-manifest?token={self.state.session_token}")
            self.assertTrue(r_legacy["ok"])
            self.assertTrue(r_legacy["has_update"])
            self.assertTrue(r_legacy["needs_reinstall"])
            self.assertTrue(r_legacy["latest"]["needs_reinstall"])
            self.assertEqual(r_legacy["min_compatible_version_code"], min_compat)

            config.APP_VERSION_CODE = min_compat
            config.APP_VERSION_NAME = "1.8.0"
            r_migrated = self.state.check_for_updates(self.base_url + f"/api/update-manifest?token={self.state.session_token}")
            self.assertTrue(r_migrated["ok"])
            self.assertFalse(r_migrated["needs_reinstall"])
            self.assertFalse(r_migrated["latest"]["needs_reinstall"])
        finally:
            config.APP_VERSION_CODE = orig_code
            config.APP_VERSION_NAME = orig_name

        # 5. Verify Web UI includes first-screen version badge, reinstall warning box, conditional logic, and App Info shortcut
        html = self._get("/").decode("utf-8")
        self.assertIn('id="appVersionBadge"', html)
        self.assertIn("updAlertReinstallBox", html)
        self.assertIn("isReinstallRequired", html)
        self.assertIn("openAndroidAppInfo", html)
        self.assertIn("openAppInfoSettings", html)
        self.assertIn("showReinstallDialog", html)

        # 5b. Verify /api/download-apk includes version in Content-Disposition filename when APK exists
        apk_dist_dir = PROJECT_ROOT / "android-app" / "dist"
        existing_apks = list(apk_dist_dir.glob("*.apk")) if apk_dist_dir.is_dir() else []
        temp_apk = None
        created_dist_dir = False
        if not existing_apks:
            if not apk_dist_dir.exists():
                apk_dist_dir.mkdir(parents=True, exist_ok=True)
                created_dist_dir = True
            temp_apk = apk_dist_dir / f"PhotoOrganizerAI-v{config.APP_VERSION_NAME}.apk"
            temp_apk.write_bytes(b"PK\x03\x04dummy-apk-for-ci")
        try:
            dl_req = urllib.request.Request(self.base_url + "/api/download-apk", headers={"X-Session-Token": self.state.session_token})
            with urllib.request.urlopen(dl_req, timeout=5) as dl_resp:
                cd = dl_resp.headers.get("Content-Disposition", "")
                self.assertRegex(cd, r'filename="PhotoOrganizerAI-v[0-9.]+\.apk"')
        finally:
            if temp_apk is not None and temp_apk.exists():
                temp_apk.unlink()
            if created_dist_dir and apk_dist_dir.exists() and not any(apk_dist_dir.iterdir()):
                apk_dist_dir.rmdir()

        # 6. Verify Android Java sources implement App Info shortcut, versioned APK naming & native reinstall dialog
        main_java = (PROJECT_ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java").read_text(encoding="utf-8")
        upd_java = (PROJECT_ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "UpdateManager.java").read_text(encoding="utf-8")
        self.assertIn("Settings.ACTION_APPLICATION_DETAILS_SETTINGS", main_java)
        self.assertIn("openAppInfoSettings", main_java)
        self.assertIn("showReinstallDialog", main_java)
        self.assertIn("min_compatible_version_code", upd_java)
        self.assertIn("requires_reinstall", upd_java)
        self.assertIn("copyToPublicDownloads", upd_java)
        self.assertIn("buildVersionedApkName", upd_java)

        # 7. Verify README.md documents the one-time legacy uninstall instruction
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("ถอนการติดตั้ง", readme)
        self.assertIn("photoorganizer_dev.jks", readme)

    def test_recursive_image_only_filter_all_extensions_and_excludes_all_videos(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from core.scanner import is_excluded_video_file, is_supported_image_file, scan_photos

        required_image_exts = [
            ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
            ".heic", ".heif", ".avif", ".jxl", ".raw", ".cr2", ".cr3", ".nef",
            ".arw", ".dng", ".orf", ".rw2", ".raf", ".srw",
        ]
        required_video_exts = [
            ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".m4v",
            ".3gp", ".3g2", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".vob",
            ".ogv", ".rm", ".rmvb", ".asf",
        ]

        # 1. Verify config & helper cover all extensions (case-insensitive) and video/* MIME guard
        for ext in required_image_exts:
            self.assertIn(ext, config.SUPPORTED_EXTENSIONS)
            self.assertTrue(is_supported_image_file(f"photo{ext}"))
            self.assertTrue(is_supported_image_file(f"PHOTO{ext.upper()}"))
            # Explicit video/* MIME type must immediately exclude even an image extension
            self.assertFalse(is_supported_image_file(f"fake{ext}", mime_type="video/mp4"))
            self.assertTrue(is_excluded_video_file(f"fake{ext}", mime_type="video/quicktime"))

        for vext in required_video_exts:
            self.assertIn(vext, config.EXCLUDED_VIDEO_EXTENSIONS)
            self.assertFalse(is_supported_image_file(f"clip{vext}"))
            self.assertFalse(is_supported_image_file(f"CLIP{vext.upper()}"))
            self.assertTrue(is_excluded_video_file(f"clip{vext}"))

        # 2. Create multi-level nested subdirectories with ALL 22 image types + ALL 20 video types
        scan_root = self.tmp / "recursive_filter_root"
        subdirs = [
            scan_root / "2024" / "Trip_Japan",
            scan_root / "2024" / "RAW_Camera" / "Day2",
            scan_root / "2025" / "Phone" / "Nested" / "Deep",
        ]
        for sd in subdirs:
            sd.mkdir(parents=True, exist_ok=True)

        sample_jpg_bytes = (self.input_dir / "sharp_1.jpg").read_bytes()
        expected_image_names: set[str] = set()
        for idx, ext in enumerate(required_image_exts):
            target_dir = subdirs[idx % len(subdirs)]
            # Mix lowercase and uppercase extensions
            actual_ext = ext.upper() if idx % 2 == 1 else ext
            fname = f"img_{idx:02d}{actual_ext}"
            (target_dir / fname).write_bytes(sample_jpg_bytes)
            expected_image_names.add(fname)

        for idx, vext in enumerate(required_video_exts):
            target_dir = subdirs[idx % len(subdirs)]
            actual_vext = vext.upper() if idx % 2 == 1 else vext
            (target_dir / f"vid_{idx:02d}{actual_vext}").write_bytes(b"\x00\x00\x00\x18ftypmp42")

        # Also add non-media document files that must be skipped
        (subdirs[0] / "notes.txt").write_text("hello", encoding="utf-8")
        (subdirs[1] / "archive.zip").write_bytes(b"PK\x03\x04")

        records = scan_photos(scan_root)
        found_names = {r.path.name for r in records}
        self.assertEqual(found_names, expected_image_names)
        self.assertEqual(len(records), len(required_image_exts))

        # 3. Verify recursive WebDAV PROPFIND (Depth: infinity AND Depth: 1 fallback) + video/MIME filtering
        depth_seen: list[str] = []
        reject_infinity = {"flag": False}

        class MockWebDAVHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_PROPFIND(self) -> None:
                depth = str(self.headers.get("Depth", "1")).lower()
                depth_seen.append(depth)
                if depth == "infinity" and reject_infinity["flag"]:
                    self.send_response(403)
                    self.end_headers()
                    return
                if depth == "infinity":
                    xml = """<?xml version="1.0" encoding="utf-8"?>
                    <D:multistatus xmlns:D="DAV:">
                      <D:response><D:href>/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/root_pic.JPG</D:href><D:propstat><D:prop><D:getcontenttype>image/jpeg</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/deep_raw.CR3</D:href><D:propstat><D:prop><D:getcontenttype>image/x-canon-cr3</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/modern.avif</D:href><D:propstat><D:prop><D:getcontenttype>image/avif</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/movie.mp4</D:href><D:propstat><D:prop><D:getcontenttype>video/mp4</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/clip.M2TS</D:href><D:propstat><D:prop><D:getcontenttype>application/octet-stream</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/disguised_video.jpg</D:href><D:propstat><D:prop><D:getcontenttype>video/mp4</D:getcontenttype></D:prop></D:propstat></D:response>
                    </D:multistatus>"""
                elif self.path.rstrip("/") == "":
                    xml = """<?xml version="1.0" encoding="utf-8"?>
                    <D:multistatus xmlns:D="DAV:">
                      <D:response><D:href>/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/root_pic.JPG</D:href><D:propstat><D:prop><D:getcontenttype>image/jpeg</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                    </D:multistatus>"""
                else:
                    xml = """<?xml version="1.0" encoding="utf-8"?>
                    <D:multistatus xmlns:D="DAV:">
                      <D:response><D:href>/sub/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/deep_raw.CR3</D:href><D:propstat><D:prop><D:getcontenttype>image/x-canon-cr3</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/modern.avif</D:href><D:propstat><D:prop><D:getcontenttype>image/avif</D:getcontenttype></D:prop></D:propstat></D:response>
                      <D:response><D:href>/sub/movie.mkv</D:href><D:propstat><D:prop><D:getcontenttype>video/x-matroska</D:getcontenttype></D:prop></D:propstat></D:response>
                    </D:multistatus>"""
                raw = xml.encode("utf-8")
                self.send_response(207)
                self.send_header("Content-Type", "application/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(sample_jpg_bytes)))
                self.end_headers()
                self.wfile.write(sample_jpg_bytes)

        dav_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockWebDAVHandler)
        dav_port = dav_srv.server_address[1]
        dav_thread = threading.Thread(target=dav_srv.serve_forever, daemon=True)
        dav_thread.start()
        try:
            # 3a. Depth: infinity mode
            res_inf = self.state.pull_from_remote_http(f"http://127.0.0.1:{dav_port}/", device_name="TestDAV_Inf")
            self.assertTrue(res_inf["ok"])
            self.assertEqual(res_inf["downloaded"], 3)
            self.assertEqual(res_inf["skipped_videos"], 3)  # movie.mp4 + clip.M2TS + disguised_video.jpg (video/mp4)
            self.assertIn("infinity", depth_seen)
            inf_root = Path(res_inf["folder_path"])
            self.assertTrue((inf_root / "root_pic.JPG").is_file())
            self.assertTrue((inf_root / "sub" / "deep_raw.CR3").is_file())
            self.assertTrue((inf_root / "sub" / "modern.avif").is_file())
            self.assertFalse((inf_root / "sub" / "movie.mp4").exists())
            self.assertFalse((inf_root / "sub" / "disguised_video.jpg").exists())
            shutil.rmtree(inf_root, ignore_errors=True)

            # 3b. Depth: 1 recursive BFS fallback when server forbids Depth: infinity
            reject_infinity["flag"] = True
            depth_seen.clear()
            res_d1 = self.state.pull_from_remote_http(f"http://127.0.0.1:{dav_port}/", device_name="TestDAV_D1")
            self.assertTrue(res_d1["ok"])
            self.assertEqual(res_d1["downloaded"], 3)
            self.assertEqual(res_d1["skipped_videos"], 1)
            self.assertIn("infinity", depth_seen)
            self.assertIn("1", depth_seen)
            shutil.rmtree(Path(res_d1["folder_path"]), ignore_errors=True)
        finally:
            dav_srv.shutdown()
            dav_srv.server_close()

        # 4. Verify /api/external/upload rejects video files and video/* Content-Type
        vid_req = urllib.request.Request(
            self.base_url + "/api/external/upload?device=TestVid&filename=clip.mp4",
            data=b"\x00\x00\x00\x18ftypmp42",
            headers={"Content-Type": "video/mp4", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(vid_req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        err_payload = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertFalse(err_payload["ok"])
        self.assertTrue(err_payload.get("skipped"))

    def test_cloud_storage_endpoints_ui_scan_and_remote_delete(self) -> None:
        from datetime import datetime
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest.mock import MagicMock, patch
        import core.cloud_manager as cloud_mod
        from core.cache_manager import normalize_path_key
        from core.models import PhotoRecord

        # 1. Verify Connect tab HTML contains Cloud Storage card, rclone controls, Google Photos option, and scan button
        html = self._get("/").decode("utf-8")
        self.assertIn("☁️ เชื่อมต่อ Cloud Storage (Google Drive, Google Photos, OneDrive, iCloud, Dropbox, pCloud)", html)
        self.assertIn("btnInstallRclone", html)
        self.assertIn("สแกนทุกโฟลเดอร์รูปภาพบนคลาวด์นี้", html)
        for prov_id in ("drive", "googlephotos", "onedrive", "iclouddrive", "dropbox", "pcloud", "box"):
            self.assertIn(f'value="{prov_id}"', html)

        # 2. Verify /api/cloud/status when rclone is NOT installed
        with patch.object(cloud_mod, "find_rclone_binary", return_value=None):
            st_missing = self._get_json("/api/cloud/status")
            self.assertTrue(st_missing["ok"])
            self.assertFalse(st_missing["installed"])
            self.assertEqual(st_missing["remotes"], [])
            self.assertEqual(len(st_missing["providers"]), 7)
            gp_meta = next((p for p in st_missing["providers"] if p["id"] == "googlephotos"), None)
            self.assertIsNotNone(gp_meta)
            self.assertEqual(gp_meta["auth_mode"], "picker_takeout")
            self.assertFalse(gp_meta["supports_rclone_connect"])
            self.assertFalse(gp_meta["supports_remote_delete"])

        # 3. Verify /api/cloud/install-rclone endpoint (mocked auto-install)
        with patch.object(cloud_mod, "find_rclone_binary", side_effect=[None, "/usr/bin/rclone", "/usr/bin/rclone"]), \
             patch.object(cloud_mod, "_download_rclone_portable", return_value=(True, "/usr/bin/rclone", "installed")), \
             patch.object(cloud_mod.shutil, "which", return_value=None), \
             patch.object(self.state.cloud_manager, "get_rclone_version", return_value="rclone v1.68.2"):
            inst_res = self._post_json("/api/cloud/install-rclone", {})
            self.assertTrue(inst_res["ok"])
            self.assertTrue(inst_res["installed"])
            self.assertEqual(inst_res["version"], "rclone v1.68.2")

        # 4. Verify /api/cloud/remotes, /api/cloud/remotes/connect, and /api/cloud/remotes/delete
        rclone_calls: list[list[str]] = []

        def fake_run_rclone(args: list[str], timeout: float = 20.0):
            rclone_calls.append(list(args))
            cp = MagicMock()
            cp.returncode = 0
            cp.stderr = ""
            if args == ["version"]:
                cp.stdout = "rclone v1.68.2\n- os/arch: linux/arm64\n"
            elif args[:1] == ["listremotes"]:
                cp.stdout = "my_gdrive:   drive\nmy_onedrive: onedrive\nmy_icloud:   iclouddrive\n"
            else:
                cp.stdout = "ok\n"
            return cp

        with patch.object(cloud_mod, "find_rclone_binary", return_value="/usr/bin/rclone"), \
             patch.object(self.state.cloud_manager, "_run_rclone", side_effect=fake_run_rclone):
            rem = self._get_json("/api/cloud/remotes")
            self.assertTrue(rem["ok"])
            self.assertTrue(rem["installed"])
            names = [r["name"] for r in rem["remotes"]]
            self.assertEqual(names, ["my_gdrive", "my_onedrive", "my_icloud"])

            # Connect new iCloud remote via credentials
            conn = self._post_json("/api/cloud/remotes/connect", {
                "name": "my_icloud_2",
                "provider": "iclouddrive",
                "credentials": {"apple_id": "user@icloud.com", "password": "app-password-123"},
                "use_oauth": False,
            })
            self.assertTrue(conn["ok"])
            self.assertEqual(conn["remote"], "my_icloud_2")
            self.assertTrue(any(c[:4] == ["config", "create", "my_icloud_2", "iclouddrive"] for c in rclone_calls))

            # Reject invalid remote name (path/shell injection guard)
            req_bad = urllib.request.Request(
                self.base_url + "/api/cloud/remotes/connect",
                data=json.dumps({"name": "bad;rm -rf", "provider": "drive", "use_oauth": False}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Session-Token": self.state.session_token},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_bad:
                urllib.request.urlopen(req_bad, timeout=5)
            self.assertEqual(ctx_bad.exception.code, 400)

            # Delete remote
            del_rem = self._post_json("/api/cloud/remotes/delete", {"name": "my_icloud_2"})
            self.assertTrue(del_rem["ok"])
            self.assertIn(["config", "delete", "my_icloud_2"], rclone_calls)

        # 5. Verify start_webdav_server builds exact `rclone serve webdav <remote>: --addr 127.0.0.1:<free_port>`
        popen_cmds: list[list[str]] = []
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        with patch.object(cloud_mod, "find_rclone_binary", return_value="/usr/bin/rclone"), \
             patch.object(cloud_mod, "allocate_free_local_port", return_value=49123), \
             patch.object(cloud_mod, "_wait_tcp_ready", return_value=True), \
             patch.object(cloud_mod.subprocess, "Popen", side_effect=lambda cmd, **kw: (popen_cmds.append(cmd), fake_proc)[1]):
            srv_res = self.state.cloud_manager.start_webdav_server("my_gdrive")
            self.assertTrue(srv_res["ok"])
            self.assertEqual(srv_res["url"], "http://127.0.0.1:49123/")
            self.assertEqual(popen_cmds[0], ["/usr/bin/rclone", "serve", "webdav", "my_gdrive:", "--addr", "127.0.0.1:49123"])
            self.state.cloud_manager.stop_webdav_server("my_gdrive")

        # 6. End-to-end Cloud Scan + Gallery Trash/Delete + Trash Restore syncing to real cloud remote
        sample_jpg = (self.input_dir / "sharp_1.jpg").read_bytes()

        class CloudMockDAV(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_PROPFIND(self) -> None:
                xml = """<?xml version="1.0" encoding="utf-8"?>
                <D:multistatus xmlns:D="DAV:">
                  <D:response><D:href>/</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
                  <D:response><D:href>/Vacation/beach_blur.jpg</D:href><D:propstat><D:prop><D:getcontenttype>image/jpeg</D:getcontenttype></D:prop></D:propstat></D:response>
                  <D:response><D:href>/Vacation/dup_shot.png</D:href><D:propstat><D:prop><D:getcontenttype>image/png</D:getcontenttype></D:prop></D:propstat></D:response>
                  <D:response><D:href>/Vacation/holiday_clip.mov</D:href><D:propstat><D:prop><D:getcontenttype>video/quicktime</D:getcontenttype></D:prop></D:propstat></D:response>
                </D:multistatus>"""
                raw = xml.encode("utf-8")
                self.send_response(207)
                self.send_header("Content-Type", "application/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(sample_jpg)))
                self.end_headers()
                self.wfile.write(sample_jpg)

        cdav = ThreadingHTTPServer(("127.0.0.1", 0), CloudMockDAV)
        cdav_port = cdav.server_address[1]
        cdav_url = f"http://127.0.0.1:{cdav_port}/"
        threading.Thread(target=cdav.serve_forever, daemon=True).start()
        cloud_sync_dir: Path | None = None
        try:
            rclone_calls.clear()
            with patch.object(cloud_mod, "find_rclone_binary", return_value="/usr/bin/rclone"), \
                 patch.object(self.state.cloud_manager, "_run_rclone", side_effect=fake_run_rclone), \
                 patch.object(
                     self.state.cloud_manager,
                     "start_webdav_server",
                     return_value={"ok": True, "remote": "my_gdrive", "port": cdav_port, "url": cdav_url},
                 ):
                scan_res = self._post_json("/api/cloud/scan", {"remote": "my_gdrive"})
                self.assertTrue(scan_res["ok"])
                self.assertEqual(scan_res["downloaded"], 2)
                self.assertEqual(scan_res["skipped_videos"], 1)
                cloud_sync_dir = Path(scan_res["folder_path"])
                p_blur = cloud_sync_dir / "Vacation" / "beach_blur.jpg"
                p_dup = cloud_sync_dir / "Vacation" / "dup_shot.png"
                self.assertTrue(p_blur.is_file())
                self.assertTrue(p_dup.is_file())
                self.assertTrue((cloud_sync_dir / cloud_mod.CLOUD_MANIFEST_NAME).is_file())

                # Inject into Gallery and confirm Trash -> moves real cloud file to _PhotoOrganizerAI_Trash
                rec_blur = PhotoRecord(path=p_blur, captured_at=datetime.now(), category=config.FOLDER_BLURRY_OR_CLOSED_EYES)
                k_blur = normalize_path_key(p_blur)
                self.state.gallery_items[config.FOLDER_BLURRY_OR_CLOSED_EYES][k_blur] = rec_blur
                self.state.checked_keys[config.FOLDER_BLURRY_OR_CLOSED_EYES].add(k_blur)

                trash_res = self._post_json(
                    "/api/gallery/action",
                    {"category": config.FOLDER_BLURRY_OR_CLOSED_EYES, "action": "trash"},
                )
                self.assertTrue(trash_res["ok"])
                self.assertEqual(trash_res["cloud_affected"], 1)
                self.assertIn(
                    ["moveto", "my_gdrive:Vacation/beach_blur.jpg", "my_gdrive:_PhotoOrganizerAI_Trash/Vacation/beach_blur.jpg"],
                    rclone_calls,
                )

                # Restore from Trash -> restores real cloud file back
                trash_list = self._get_json("/api/trash")["items"]
                tid = next(it["trash_id"] for it in trash_list if it["filename"] == "beach_blur.jpg")
                rest_res = self._post_json("/api/trash/restore", {"trash_ids": [tid]})
                self.assertTrue(rest_res["ok"])
                self.assertEqual(rest_res["cloud_restored"], 1)
                self.assertIn(
                    ["moveto", "my_gdrive:_PhotoOrganizerAI_Trash/Vacation/beach_blur.jpg", "my_gdrive:Vacation/beach_blur.jpg"],
                    rclone_calls,
                )

                # Confirm Permanent Delete in Gallery -> calls `rclone deletefile` on actual cloud file
                rec_dup = PhotoRecord(path=p_dup, captured_at=datetime.now(), category=config.FOLDER_DUPLICATES)
                k_dup = normalize_path_key(p_dup)
                self.state.gallery_items[config.FOLDER_DUPLICATES][k_dup] = rec_dup
                self.state.checked_keys[config.FOLDER_DUPLICATES].add(k_dup)

                del_res = self._post_json(
                    "/api/gallery/action",
                    {"category": config.FOLDER_DUPLICATES, "action": "delete"},
                )
                self.assertTrue(del_res["ok"])
                self.assertEqual(del_res["cloud_affected"], 1)
                self.assertIn(["deletefile", "my_gdrive:Vacation/dup_shot.png"], rclone_calls)
                self.assertFalse(p_dup.exists())
        finally:
            cdav.shutdown()
            cdav.server_close()
            if cloud_sync_dir and cloud_sync_dir.exists():
                shutil.rmtree(cloud_sync_dir, ignore_errors=True)

    def test_connect_tab_google_photos_picker_and_takeout_workflow(self) -> None:
        """Verify Google Photos Picker/Takeout UI in Connect tab, API guard, and recursive Takeout folder inspection."""
        import urllib.error
        import urllib.request

        # 1. Verify Connect tab HTML shows Google Photos option, mode badge, both channels, and delete warning (EN default + TH i18n)
        html = self._get("/").decode("utf-8")
        self.assertIn('<option value="googlephotos">🖼️ Google Photos (Picker / Takeout)</option>', html)
        self.assertIn('id="cloudGooglePhotosPanel"', html)
        self.assertIn('id="gphotosModeBadge"', html)
        self.assertIn("Picker / Takeout Mode", html)
        self.assertIn("โหมด Picker / Takeout", html)
        self.assertIn("Library API", html)

        # Channel 1: Quick Picker + direct upload + clear no-direct-delete warning
        self.assertIn('id="gphotosChannelPicker"', html)
        self.assertIn('id="btnOpenGooglePhotosWeb"', html)
        self.assertIn('href="https://photos.google.com/"', html)
        self.assertIn('id="btnGooglePhotosPickFiles"', html)
        self.assertIn('id="googlePhotosFileInput"', html)
        self.assertIn('id="gphotosDeleteWarning"', html)
        self.assertIn("Google does not allow external apps to delete items inside Google Photos remotely", html)
        self.assertIn("การลบในแอปจะลบเฉพาะไฟล์ที่นำเข้ามาในเครื่องเท่านั้น", html)

        # Channel 2: Google Takeout link + local/USB folder picker + Recursive Image-Only scan
        self.assertIn('id="gphotosChannelTakeout"', html)
        self.assertIn('id="btnOpenGoogleTakeout"', html)
        self.assertIn('href="https://takeout.google.com"', html)
        self.assertIn('id="btnPickTakeoutFolder"', html)
        self.assertIn('id="googleTakeoutDirInput"', html)
        self.assertIn('id="btnScanTakeoutFolder"', html)
        self.assertIn("Recursive Image-Only", html)
        self.assertIn("ข้ามไฟล์วิดีโอทุกสกุล", html)

        # 2. Verify /api/cloud/remotes/connect cleanly redirects Google Photos to Picker / Takeout mode
        req_gp = urllib.request.Request(
            self.base_url + "/api/cloud/remotes/connect",
            data=json.dumps({"name": "google_photos", "provider": "googlephotos"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_gp:
            urllib.request.urlopen(req_gp, timeout=5)
        self.assertEqual(ctx_gp.exception.code, 400)
        gp_err_payload = json.loads(ctx_gp.exception.read().decode("utf-8"))
        ctx_gp.exception.close()
        self.assertFalse(gp_err_payload["ok"])
        self.assertEqual(gp_err_payload["mode"], "picker_takeout")
        self.assertEqual(gp_err_payload["takeout_url"], "https://takeout.google.com/")
        self.assertFalse(gp_err_payload["supports_remote_delete"])

        # 3. Verify /api/cloud/google-photos/takeout-inspect recursively counts images and skips all videos & .json metadata
        takeout_root = self.tmp / "Takeout_USB"
        album_2025 = takeout_root / "Google Photos" / "Photos from 2025"
        album_trip = takeout_root / "Google Photos" / "Japan Trip"
        album_2025.mkdir(parents=True, exist_ok=True)
        album_trip.mkdir(parents=True, exist_ok=True)
        sample_jpg = (self.input_dir / "sharp_1.jpg").read_bytes()
        (album_2025 / "IMG_001.jpg").write_bytes(sample_jpg)
        (album_2025 / "IMG_001.jpg.json").write_text('{"title":"IMG_001.jpg"}', encoding="utf-8")
        (album_2025 / "VID_001.mp4").write_bytes(b"fake-mp4-video")
        (album_trip / "DSC_002.png").write_bytes(sample_jpg)
        (album_trip / "CLIP_002.MOV").write_bytes(b"fake-mov-video")
        (album_trip / "metadata.json").write_text('{"album":"Japan Trip"}', encoding="utf-8")

        insp = self._post_json("/api/cloud/google-photos/takeout-inspect", {"path": str(takeout_root)})
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["mode"], "recursive_image_only")
        self.assertEqual(insp["image_count"], 2)
        self.assertEqual(insp["skipped_videos"], 2)
        self.assertEqual(insp["skipped_metadata"], 2)
        self.assertEqual(Path(insp["folder_path"]).resolve(), takeout_root.resolve())

        # Video-only Takeout folder should return 400 with skipped_videos count
        vid_only_dir = self.tmp / "Takeout_Videos_Only"
        vid_only_dir.mkdir(parents=True, exist_ok=True)
        (vid_only_dir / "only_clip.mkv").write_bytes(b"fake-mkv")
        req_vo = urllib.request.Request(
            self.base_url + "/api/cloud/google-photos/takeout-inspect",
            data=json.dumps({"path": str(vid_only_dir)}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_vo:
            urllib.request.urlopen(req_vo, timeout=5)
        self.assertEqual(ctx_vo.exception.code, 400)
        vo_payload = json.loads(ctx_vo.exception.read().decode("utf-8"))
        ctx_vo.exception.close()
        self.assertFalse(vo_payload["ok"])
        self.assertEqual(vo_payload["image_count"], 0)
        self.assertEqual(vo_payload["skipped_videos"], 1)

    def test_multilingual_visual_user_guide_pdf_and_ai_search(self) -> None:
        """Verify topbar Guide button (hidden modal by default), 8-language visual guide, print PDF CSS, and AI search."""
        from unittest.mock import patch
        import core.user_guide as guide_mod

        # 1. Verify Topbar Guide button next to langSelect, hidden modal by default, and @media print PDF styles
        html = self._get("/").decode("utf-8")
        self.assertIn('id="btnTopGuide"', html)
        self.assertIn("📖 คู่มือ", html)
        self.assertIn('onclick="closeTopSettingsDropdown();toggleUserGuide()"', html)
        self.assertLess(html.index('id="langSelect"'), html.index('id="btnTopGuide"'))
        self.assertIn('<div class="modal" id="guideModal" aria-hidden="true">', html)
        self.assertNotIn('class="modal open" id="guideModal"', html)
        self.assertIn('id="btnGuideExportPdf"', html)
        self.assertIn("exportGuidePdf()", html)
        self.assertIn("@media print", html)
        self.assertIn("body.printing-guide", html)
        self.assertIn('id="topSearchInput"', html)
        self.assertIn('id="guideLangSelect"', html)
        self.assertIn("syncUserGuideLanguage", html)

        # 2. Verify GET /api/guide/content for all 8 supported languages with inline SVG diagrams
        expected_langs = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")
        titles_by_lang: dict[str, str] = {}
        for lang in expected_langs:
            payload = self._get_json(f"/api/guide/content?lang={lang}")
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["lang"], lang)
            self.assertEqual(tuple(payload["supported_langs"]), expected_langs)
            titles_by_lang[lang] = payload["ui"]["title"]
            sec_ids = [s["id"] for s in payload["sections"]]
            self.assertEqual(sec_ids, ["scan_modes", "ai_settings", "gallery_trash", "connect_cloud"])
            for sec in payload["sections"]:
                self.assertIn("<svg", sec["diagram_svg"])
                self.assertIn("</svg>", sec["diagram_svg"])
                self.assertGreaterEqual(len(sec["steps"]), 3)
                self.assertTrue(sec["target_view"])
                self.assertTrue(sec["tip"])

        # Ensure genuine localization across key languages
        self.assertNotEqual(titles_by_lang["th"], titles_by_lang["en"])
        self.assertNotEqual(titles_by_lang["zh"], titles_by_lang["ja"])
        self.assertNotEqual(titles_by_lang["ko"], titles_by_lang["de"])

        # Fallback for unsupported language -> English
        fb = self._get_json("/api/guide/content?lang=xx-unknown")
        self.assertEqual(fb["lang"], "en")

        # 3. Verify POST /api/guide/search with natural-language multilingual queries (offline smart intent)
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "PHOTOAI_GUIDE_GEMINI_API_KEY": "", "PHOTOAI_GUIDE_OPENAI_API_KEY": ""}, clear=False):
            r_iphone = self._post_json("/api/guide/search", {"query": "ลบรูป iPhone", "lang": "th"})
            self.assertTrue(r_iphone["ok"])
            self.assertEqual(r_iphone["source"], "offline_semantic")
            self.assertIn("iphone_delete", r_iphone["matched_intents"])
            self.assertIn("PhotoAI Send", r_iphone["answer"])
            self.assertTrue(any(a["target_view"] == "connect" for a in r_iphone["quick_actions"]))

            r_gdrive = self._post_json("/api/guide/search", {"query": "เชื่อม Google Drive", "lang": "th"})
            self.assertTrue(r_gdrive["ok"])
            self.assertIn("cloud_connect", r_gdrive["matched_intents"])
            self.assertIn("rclone", r_gdrive["answer"])
            self.assertTrue(any(a["target_element"] == "cloudStorageCard" for a in r_gdrive["quick_actions"]))

            r_safe = self._post_json("/api/guide/search", {"query": "สแกนแล้วรูปหายไหม", "lang": "th"})
            self.assertTrue(r_safe["ok"])
            self.assertIn("scan_safety", r_safe["matched_intents"])
            self.assertIn("In-Place", r_safe["answer"])
            self.assertTrue(any(a["target_view"] == "scan" for a in r_safe["quick_actions"]))

            r_bokeh = self._post_json("/api/guide/search", {"query": "bokeh portrait blur", "lang": "en"})
            self.assertTrue(r_bokeh["ok"])
            self.assertIn("blur_bokeh", r_bokeh["matched_intents"])
            self.assertIn("Bokeh", r_bokeh["answer"])

            # GET /api/guide/search also works (with Japanese localization)
            r_gp_ja = self._get_json("/api/guide/search?q=Google%20Photos%20Takeout&lang=ja")
            self.assertTrue(r_gp_ja["ok"])
            self.assertEqual(r_gp_ja["lang"], "ja")
            self.assertIn("google_photos", r_gp_ja["matched_intents"])
            self.assertIn("Takeout", r_gp_ja["answer"])

        # 4. Verify optional AI API integration path returns source='ai_api' when available
        with patch.object(guide_mod, "_try_external_ai_answer", return_value="สรุปจาก AI API: เปิดแท็บ Connect แล้วเลือก Google Drive ได้ทันที"):
            r_ai = self._post_json("/api/guide/search", {"query": "เชื่อม Google Drive", "lang": "th"})
            self.assertTrue(r_ai["ok"])
            self.assertEqual(r_ai["source"], "ai_api")
            self.assertIn("สรุปจาก AI API", r_ai["answer"])

    def test_android_rclone_private_bin_install_detection_and_detailed_errors(self) -> None:
        """Verify pure-Python Android ARM64 rclone download/unzip/chmod 0755 into app private bin & detailed errors."""
        import io
        import os
        import stat
        import zipfile
        from unittest.mock import patch
        import core.cloud_manager as cloud_mod

        # 1. Verify UI includes dedicated detailed error element and Android/Windows auto-install button
        html = self._get("/").decode("utf-8")
        self.assertIn('id="rcloneInstallError"', html)
        self.assertIn("ติดตั้ง rclone อัตโนมัติ (Android / Windows)", html)

        # 2. Verify noexec Android storage detection & app private dir resolution skipping /storage/emulated/0
        if os.name != "nt":
            self.assertTrue(cloud_mod._is_noexec_android_storage("/storage/emulated/0/Documents/PhotoOrganizerAI/bin/rclone"))
            self.assertTrue(cloud_mod._is_noexec_android_storage("/sdcard/bin/rclone"))

        app_private_dir = self.tmp / "android_filesDir"
        app_private_dir.mkdir(parents=True, exist_ok=True)
        expected_exe = "rclone.exe" if os.name == "nt" else "rclone"
        expected_target = os.path.join(str(app_private_dir), "bin", expected_exe)

        # Verify fallback to app DB dir when BASE_DIR is on noexec /storage/emulated/0 and env vars are unset
        if os.name != "nt":
            cleared_env = {
                "PHOTO_ORGANIZER_APP_PRIVATE_DIR": "",
                "APP_PRIVATE_DIR": "",
                "ANDROID_FILES_DIR": "",
                "FILES_DIR": "",
                "ANDROID_PRIVATE": "",
                "ANDROID_APP_PATH": "",
                "ANDROID_ROOT": "/system",
            }
            with patch.dict(os.environ, cleared_env, clear=False), \
                 patch.object(cloud_mod, "is_android_environment", return_value=True), \
                 patch.object(cloud_mod.config, "BASE_DIR", Path("/storage/emulated/0/Documents/PhotoOrganizerAI")), \
                 patch.object(cloud_mod.config, "CACHE_DB_PATH", app_private_dir / "cache.db"):
                resolved_priv = cloud_mod.get_app_private_dir()
                self.assertEqual(resolved_priv.resolve(), app_private_dir.resolve())

        # Build a realistic rclone-current-linux-arm64.zip in memory
        zip_buf = io.BytesIO()
        fake_binary_bytes = b"#!/bin/sh\necho 'rclone v1.69.0'\n"
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("rclone-v1.69.0-linux-arm64/README.txt", "readme")
            zf.writestr(f"rclone-v1.69.0-linux-arm64/{expected_exe}", fake_binary_bytes)
        valid_zip_bytes = zip_buf.getvalue()

        real_urlopen = urllib.request.urlopen
        downloaded_urls: list[str] = []

        class _FakeResp:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            def read(self) -> bytes:
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        def _fake_urlopen_ok(req, *args, **kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.startswith("https://downloads.rclone.org/"):
                downloaded_urls.append(url)
                return _FakeResp(valid_zip_bytes)
            return real_urlopen(req, *args, **kwargs)

        # Simulate Android ARM64 APK sandbox without Termux / pkg / unzip in PATH
        env_patch = {
            "APP_PRIVATE_DIR": str(app_private_dir),
            "ANDROID_ROOT": "/system",
            "TERMUX_VERSION": "",
            "PREFIX": "",
        }
        with patch.dict(os.environ, env_patch, clear=False), \
             patch.object(cloud_mod, "detect_platform_kind", return_value="android"), \
             patch.object(cloud_mod, "is_android_environment", return_value=True), \
             patch.object(cloud_mod.platform, "machine", return_value="aarch64"), \
             patch.object(cloud_mod.shutil, "which", return_value=None), \
             patch.object(cloud_mod.config, "BASE_DIR", Path("/storage/emulated/0/Documents/PhotoOrganizerAI")), \
             patch.object(cloud_mod.config, "CACHE_DB_PATH", app_private_dir / "cache.db"), \
             patch.object(cloud_mod, "secure_urlopen", side_effect=_fake_urlopen_ok), \
             patch.object(self.state.cloud_manager, "get_rclone_version", return_value="rclone v1.69.0"):

            # Confirm download URL targets Linux ARM64 zip
            self.assertEqual(
                cloud_mod._rclone_download_url(),
                "https://downloads.rclone.org/rclone-current-linux-arm64.zip",
            )
            # Before install: binary not yet present in app private bin or PATH
            self.assertIsNone(cloud_mod.find_rclone_binary())
            st_before = self._get_json("/api/cloud/status")
            self.assertTrue(st_before["ok"])
            self.assertFalse(st_before["installed"])
            self.assertEqual(st_before["platform"], "android")
            self.assertEqual(st_before["install_dir"], os.path.join(str(app_private_dir), "bin"))

            # Trigger auto-install via API (pure Python urllib + zipfile + chmod 0755, no pkg/unzip)
            inst_ok = self._post_json("/api/cloud/install-rclone", {})
            self.assertTrue(inst_ok["ok"])
            self.assertTrue(inst_ok["installed"])
            self.assertEqual(inst_ok["binary_path"], expected_target)
            self.assertEqual(inst_ok["version"], "rclone v1.69.0")
            self.assertEqual(downloaded_urls, ["https://downloads.rclone.org/rclone-current-linux-arm64.zip"])

            # Verify binary extracted cleanly into app_private_dir/bin/rclone with 0o755 & no README extracted
            self.assertTrue(os.path.isfile(expected_target))
            self.assertEqual(Path(expected_target).read_bytes(), fake_binary_bytes)
            self.assertFalse((app_private_dir / "bin" / "README.txt").exists())
            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(expected_target).st_mode)
                self.assertEqual(mode, 0o755)
                self.assertTrue(os.access(expected_target, os.X_OK))

            # Verify find_rclone_binary() & /api/cloud/status now discover the app-sandbox binary
            self.assertEqual(cloud_mod.find_rclone_binary(), expected_target)
            st_after = self._get_json("/api/cloud/status")
            self.assertTrue(st_after["installed"])
            self.assertEqual(st_after["binary_path"], expected_target)

        # 3. Verify detailed error messages are returned on failure (instead of terse "ติดตั้งไม่สำเร็จ")
        err_private_dir = self.tmp / "android_filesDir_err"
        err_private_dir.mkdir(parents=True, exist_ok=True)
        env_err = {
            "APP_PRIVATE_DIR": str(err_private_dir),
            "ANDROID_ROOT": "/system",
            "TERMUX_VERSION": "",
            "PREFIX": "",
        }

        def _post_install_expect_400() -> dict:
            req = urllib.request.Request(
                self.base_url + "/api/cloud/install-rclone",
                data=b"{}",
                headers={"Content-Type": "application/json", "X-Session-Token": self.state.session_token},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                real_urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
            payload = json.loads(ctx.exception.read().decode("utf-8"))
            ctx.exception.close()
            return payload

        # 3a. Network / DNS error
        def _fake_urlopen_net_err(req, *args, **kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.startswith("https://downloads.rclone.org/"):
                raise urllib.error.URLError("DNS lookup failed: Temporary failure in name resolution")
            return real_urlopen(req, *args, **kwargs)

        with patch.dict(os.environ, env_err, clear=False), \
             patch.object(cloud_mod, "detect_platform_kind", return_value="android"), \
             patch.object(cloud_mod, "is_android_environment", return_value=True), \
             patch.object(cloud_mod.platform, "machine", return_value="aarch64"), \
             patch.object(cloud_mod.shutil, "which", return_value=None), \
             patch.object(cloud_mod.config, "BASE_DIR", Path("/storage/emulated/0/Documents/PhotoOrganizerAI")), \
             patch.object(cloud_mod.config, "CACHE_DB_PATH", err_private_dir / "cache.db"), \
             patch.object(cloud_mod, "secure_urlopen", side_effect=_fake_urlopen_net_err):
            res_net = _post_install_expect_400()
            self.assertFalse(res_net["ok"])
            self.assertFalse(res_net["installed"])
            self.assertIn("DNS lookup failed", res_net["message"])
            self.assertIn("DNS lookup failed", res_net.get("error", ""))
            self.assertIn("rclone-current-linux-arm64.zip", res_net["message"])

        # 3b. Corrupt ZIP file error (BadZipFile)
        def _fake_urlopen_bad_zip(req, *args, **kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.startswith("https://downloads.rclone.org/"):
                return _FakeResp(b"not-a-valid-zip-payload")
            return real_urlopen(req, *args, **kwargs)

        with patch.dict(os.environ, env_err, clear=False), \
             patch.object(cloud_mod, "detect_platform_kind", return_value="android"), \
             patch.object(cloud_mod, "is_android_environment", return_value=True), \
             patch.object(cloud_mod.platform, "machine", return_value="aarch64"), \
             patch.object(cloud_mod.shutil, "which", return_value=None), \
             patch.object(cloud_mod.config, "BASE_DIR", Path("/storage/emulated/0/Documents/PhotoOrganizerAI")), \
             patch.object(cloud_mod.config, "CACHE_DB_PATH", err_private_dir / "cache.db"), \
             patch.object(cloud_mod, "secure_urlopen", side_effect=_fake_urlopen_bad_zip):
            res_zip = _post_install_expect_400()
            self.assertFalse(res_zip["ok"])
            self.assertIn("BadZipFile", res_zip["message"])
            self.assertIn("BadZipFile", res_zip.get("error", ""))

        # 3c. chmod PermissionError detail
        if os.name != "nt":
            with patch.dict(os.environ, env_err, clear=False), \
                 patch.object(cloud_mod, "detect_platform_kind", return_value="android"), \
                 patch.object(cloud_mod, "is_android_environment", return_value=True), \
                 patch.object(cloud_mod.platform, "machine", return_value="aarch64"), \
                 patch.object(cloud_mod.shutil, "which", return_value=None), \
                 patch.object(cloud_mod.config, "BASE_DIR", Path("/storage/emulated/0/Documents/PhotoOrganizerAI")), \
                 patch.object(cloud_mod.config, "CACHE_DB_PATH", err_private_dir / "cache.db"), \
                 patch.object(cloud_mod, "secure_urlopen", side_effect=_fake_urlopen_ok), \
                 patch.object(cloud_mod.os, "chmod", side_effect=PermissionError(13, "Operation not permitted")):
                res_perm = _post_install_expect_400()
                self.assertFalse(res_perm["ok"])
                self.assertIn("PermissionError", res_perm["message"])
                self.assertIn("Operation not permitted", res_perm["message"])

    def test_accessibility_font_size_zoom_controls_and_css_scaling(self) -> None:
        html = self._get("/").decode("utf-8")

        # 1. CSS root font-size scaling & anti-overflow wrapping rules
        self.assertIn("--font-scale: 1;", html)
        self.assertIn("font-size: calc(16px * var(--font-scale, 1));", html)
        self.assertIn("flex-wrap: wrap;", html)
        self.assertIn("word-break: break-word;", html)

        # 2. Topbar A- / 100% / A+ controls & Guide Modal synced controls
        self.assertIn('id="fontZoomGroup"', html)
        self.assertIn('id="btnFontDec"', html)
        self.assertIn('id="btnFontReset"', html)
        self.assertIn('id="btnFontInc"', html)
        self.assertIn('>A-</button>', html)
        self.assertIn('>100%</button>', html)
        self.assertIn('>A+</button>', html)
        self.assertIn('onclick="stepFontScale(-1)"', html)
        self.assertIn('onclick="resetFontScale()"', html)
        self.assertIn('onclick="stepFontScale(1)"', html)
        self.assertIn('id="guideFontZoomGroup"', html)
        self.assertIn('id="btnGuideFontDec"', html)
        self.assertIn('id="btnGuideFontReset"', html)
        self.assertIn('id="btnGuideFontInc"', html)

        # 3. 4 zoom levels + localStorage persistence key
        self.assertIn("photoai_font_scale", html)
        self.assertIn("{ scale: 1.0,  pct: 100, key: 'font_lvl_100' }", html)
        self.assertIn("{ scale: 1.15, pct: 115, key: 'font_lvl_115' }", html)
        self.assertIn("{ scale: 1.3,  pct: 130, key: 'font_lvl_130' }", html)
        self.assertIn("{ scale: 1.5,  pct: 150, key: 'font_lvl_150' }", html)

        # 4. All 8 languages carry font size translations (en, th, zh, ja, ko, es, fr, de)
        for sample_label in (
            "font_group_label: 'Font Size'",
            "font_group_label: 'ขนาดตัวอักษร'",
            "font_group_label: '字体大小'",
            "font_group_label: '文字サイズ'",
            "font_group_label: '글자 크기'",
            "font_group_label: 'Tamaño de texto'",
            "font_group_label: 'Taille du texte'",
            "font_group_label: 'Schriftgröße'",
        ):
            self.assertIn(sample_label, html)
        self.assertEqual(html.count("font_lvl_150:"), 8)
        self.assertEqual(html.count("font_reset_title:"), 8)

    def test_vertical_scroll_not_locked_on_body_and_main_containers(self) -> None:
        html = self._get("/").decode("utf-8")
        style_match = re.search(r"<style>(.*?)</style>", html, flags=re.S | re.I)
        self.assertIsNotNone(style_match)
        css = style_match.group(1)

        # 1. html, body must explicitly allow smooth vertical scrolling on Android WebView & Desktop
        hb_match = re.search(r"html,\s*body\s*\{([^}]*)\}", css, flags=re.S)
        self.assertIsNotNone(hb_match, "Expected html, body CSS block")
        hb_rules = hb_match.group(1)
        self.assertIn("overflow-x: hidden", hb_rules)
        self.assertIn("overflow-y: auto !important", hb_rules)
        self.assertIn("height: auto !important", hb_rules)
        self.assertIn("min-height: 100vh", hb_rules)
        self.assertIn("position: static !important", hb_rules)
        self.assertIn("touch-action: pan-y pinch-zoom", hb_rules)
        self.assertIn("-webkit-overflow-scrolling: touch", hb_rules)
        self.assertNotIn("overflow-y: hidden", hb_rules)
        self.assertNotIn("overscroll-behavior-y: contain", hb_rules)

        # 2. Main/wrapper containers must never lock vertical scrolling and must clear the bottom nav bar
        self.assertIn("overflow-y: visible !important", css)
        self.assertIn("calc(132px + env(safe-area-inset-bottom, 0px))", css)
        for sel_pattern in (
            r"(?:^|[\s,}])body\s*\{[^}]*overflow(?:-y)?\s*:\s*hidden",
            r"(?:^|[\s,}])main\s*\{[^}]*overflow(?:-y)?\s*:\s*hidden",
            r"\.(?:app-shell|container|main-content|tab-content|tab-panel|view)\s*\{[^}]*overflow(?:-y)?\s*:\s*hidden",
        ):
            self.assertIsNone(re.search(sel_pattern, css, flags=re.S | re.I), f"Scroll lock found for {sel_pattern}")

        # 3. Android WebView must enable vertical scroll bar and not block vertical touch scrolling
        main_act = (PROJECT_ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("webView.setVerticalScrollBarEnabled(true);", main_act)
        self.assertNotIn("setOnTouchListener", main_act)

    def test_floating_guide_search_autocollapse_and_cross_language_synonyms(self) -> None:
        """Verify floating auto-collapse #floatingGuideSearch UI and cross-language Thai/English synonym search."""
        from unittest.mock import patch

        html = self._get("/").decode("utf-8")

        # 1. Compact Guide header without bulky top search bar; unified #topSearchInput replaces duplicate floating guide search
        self.assertNotIn('<div class="guide-search-bar">', html)
        self.assertNotIn('id="btnFloatingGuideSearch"', html)
        self.assertNotIn('id="floatingGuideSearch"', html)
        self.assertIn('id="topSearchInput"', html)
        self.assertIn("flex-wrap: nowrap; overflow-x: auto;", html)

        # 2. Floating guide search logic hooks (auto-collapse disabled per v1.8.0.80, guideBody scroll, result tap & highlight)
        self.assertIn("const GUIDE_AUTOCOLLAPSE_DISABLED = true;", html)
        self.assertIn("function openFloatingGuideSearch(", html)
        self.assertIn("function collapseFloatingGuideSearch()", html)
        self.assertIn("function selectGuideSearchResult(secId)", html)
        self.assertIn("body.addEventListener('scroll'", html)
        self.assertIn("expandGuideQueryClient", html)
        self.assertIn("search_text_all_langs", html)
        self.assertIn("ลบรูปถาวร", html)

        # 3. /api/guide/content includes all-language search index per section for instant JS search
        en_content = self._get_json("/api/guide/content?lang=en")
        self.assertTrue(en_content["ok"])
        for sec in en_content["sections"]:
            self.assertIn("search_text_all_langs", sec)
            self.assertIn("ถังขยะ", next(s["search_text_all_langs"] for s in en_content["sections"] if s["id"] == "gallery_trash"))

        # 4. Cross-language /api/guide/search with Thai query "ลบรูปถาวร" while UI is English AND Thai
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "PHOTOAI_GUIDE_GEMINI_API_KEY": "", "PHOTOAI_GUIDE_OPENAI_API_KEY": ""}, clear=False):
            r_perm_en = self._post_json("/api/guide/search", {"query": "ลบรูปถาวร", "lang": "en"})
            self.assertTrue(r_perm_en["ok"])
            self.assertEqual(r_perm_en["lang"], "en")
            self.assertGreaterEqual(len(r_perm_en["results"]), 1)
            self.assertEqual(r_perm_en["results"][0]["id"], "gallery_trash")
            self.assertIn("permanent_delete", r_perm_en["matched_intents"])
            self.assertIn("permanently delete", r_perm_en["expanded_terms"])
            self.assertIn("empty trash", r_perm_en["expanded_terms"])
            self.assertIn("Trash", r_perm_en["answer"])
            self.assertTrue(any(a["target_view"] == "trash" for a in r_perm_en["quick_actions"]))

            r_perm_th = self._post_json("/api/guide/search", {"query": "ลบรูปถาวร", "lang": "th"})
            self.assertTrue(r_perm_th["ok"])
            self.assertEqual(r_perm_th["results"][0]["id"], "gallery_trash")
            self.assertIn("ถังขยะ", r_perm_th["answer"])

            # Additional Thai <-> English cross-language synonym checks while viewing English guide
            cross_cases = [
                ("ลบถาวร", "gallery_trash"),
                ("กู้คืน", "gallery_trash"),
                ("เบลอ", "ai_settings"),
                ("ซ้ำ", "ai_settings"),
                ("คลาวด์", "connect_cloud"),
                ("ไดรฟ์", "connect_cloud"),
            ]
            for q_th, expected_sec in cross_cases:
                res = self._post_json("/api/guide/search", {"query": q_th, "lang": "en"})
                self.assertTrue(res["ok"], f"Query {q_th} failed")
                self.assertGreaterEqual(len(res["results"]), 1, f"Query {q_th} returned no results in English UI")
                self.assertEqual(res["results"][0]["id"], expected_sec, f"Query {q_th} top section mismatch")

        # 5. Verify Android GuideHelper.java includes cross-language synonym expansion & all-language search
        guide_java = (PROJECT_ROOT / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "GuideHelper.java").read_text(encoding="utf-8")
        self.assertIn("BUILTIN_SYNONYMS", guide_java)
        self.assertIn("ลบรูปถาวร", guide_java)
        self.assertIn("permanently delete", guide_java)
        self.assertIn("expandQueryTerms", guide_java)
        self.assertIn("getAllSupportedLangs", guide_java)

    def test_guide_mobile_portrait_card_head_and_step_layout(self) -> None:
        """Verify Guide Modal card header stacks vertically on mobile portrait (<=768px) with 100% width text and wrapped actions."""
        html = self._get("/").decode("utf-8")
        style_match = re.search(r"<style>(.*?)</style>", html, flags=re.S | re.I)
        self.assertIsNotNone(style_match)
        css = style_match.group(1)

        # 1. Verify @media (max-width: 768px) block stacks .guide-card-head vertically and prevents word squeezing
        mq_start = css.find("@media (max-width: 768px)")
        self.assertGreaterEqual(mq_start, 0, "Expected @media (max-width: 768px) block for Guide mobile layout")
        brace_open = css.find("{", mq_start)
        depth = 0
        mq_end = -1
        for idx in range(brace_open, len(css)):
            if css[idx] == "{":
                depth += 1
            elif css[idx] == "}":
                depth -= 1
                if depth == 0:
                    mq_end = idx
                    break
        self.assertGreater(mq_end, brace_open, "Unclosed @media (max-width: 768px) block")
        mq_body = css[brace_open + 1:mq_end]

        self.assertIn("#guideBody .guide-card-head", mq_body)
        self.assertIn("flex-direction: column !important;", mq_body)
        self.assertIn("align-items: stretch !important;", mq_body)
        self.assertIn("#guideBody .guide-card-head-text", mq_body)
        self.assertIn("#guideBody .guide-step-card", mq_body)
        self.assertIn("width: 100% !important;", mq_body)
        self.assertIn("min-width: 0;", mq_body)
        self.assertIn("max-width: 100%;", mq_body)
        self.assertIn("overflow-wrap: break-word;", mq_body)
        self.assertIn("word-break: normal;", mq_body)
        self.assertNotIn("word-break: break-all", mq_body)

        # 2. Verify action buttons stack underneath with full width and wrap
        self.assertIn("#guideBody .guide-card-actions", mq_body)
        self.assertIn("flex-wrap: wrap;", mq_body)
        self.assertIn("gap: 0.5rem;", mq_body)
        self.assertIn("width: 100%;", mq_body)
        self.assertIn("margin-top: 0.6rem;", mq_body)

        # 3. Verify renderGuideSections uses semantic classes instead of inline squeezed flex styles
        self.assertIn("head.className = 'guide-sec-head guide-card-head';", html)
        self.assertIn("left.className = 'guide-card-head-text';", html)
        self.assertIn("actions.className = 'guide-card-actions';", html)

    def test_platform_aware_updater_windows_source_and_bat_crlf(self) -> None:
        import io
        import zipfile
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        # 1. Verify /api/update/status returns platform detection & Windows source update metadata
        status = self._get_json("/api/update/status")
        self.assertIn("host_platform", status)
        self.assertIn("arch_bits", status)
        self.assertIn("edition_label", status)
        self.assertIn("project_dir", status)
        self.assertIn("can_update_source", status)
        self.assertIn("source_zip_url", status)
        self.assertIn("github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip", status["source_zip_url"])
        self.assertIn("build_commands", status)
        self.assertEqual(status["build_commands"]["win64_bat"], "build_win64.bat")
        self.assertEqual(status["build_commands"]["win32_bat"], "build_win32.bat")
        self.assertTrue(status["build_steps"])

        # 2. Verify rendered web UI includes OS platform detection & separate Android vs Windows/PC update flows
        html = self._get("/").decode("utf-8")
        self.assertIn("function detectClientPlatform()", html)
        self.assertIn("function isAndroidUpdatePlatform()", html)
        self.assertIn("function isWindowsOrPcUpdatePlatform()", html)
        self.assertIn("function triggerWindowsSourceUpdate(", html)
        self.assertIn('id="updAlertWindowsBox"', html)
        self.assertIn('id="updAlertWindowsResult"', html)
        self.assertIn("/api/update/source", html)
        self.assertIn("build_win64.bat", html)
        self.assertIn("build_win32.bat", html)
        self.assertIn("ไม่ต้องใช้ git.exe", html)

        # 3. Verify direct GitHub main ZIP source updater (no git.exe required) + safety protections + CRLF enforcement
        mock_target = self.tmp / "mock_win_project"
        mock_target.mkdir(parents=True, exist_ok=True)
        (mock_target / "web_app.py").write_text("# old web_app\n", encoding="utf-8")
        (mock_target / "config.py").write_text('APP_VERSION_NAME = "1.8.0.70"\n', encoding="utf-8")
        (mock_target / "cache.db").write_bytes(b"KEEP_USER_CACHE_DB")
        (mock_target / "models").mkdir(exist_ok=True)
        (mock_target / "models" / "face_landmarker.task").write_bytes(b"KEEP_MODEL")
        (mock_target / "android-app" / "keystore").mkdir(parents=True, exist_ok=True)
        (mock_target / "android-app" / "keystore" / "photoorganizer_dev.jks").write_bytes(b"KEEP_KEYSTORE")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("PhotoOrganizerAI-main/web_app.py", "# updated from main\n")
            zf.writestr("PhotoOrganizerAI-main/config.py", 'APP_VERSION_NAME = "1.8.0.74"\nAPP_VERSION_CODE = 74\n')
            # Deliberately put LF-only .bat inside ZIP to verify automatic CRLF normalization
            zf.writestr("PhotoOrganizerAI-main/build_win64.bat", "@echo off\nfor /f %%A in ('echo ok') do echo %%A\n")
            # Protected/unsafe entries that MUST be skipped
            zf.writestr("PhotoOrganizerAI-main/cache.db", b"OVERWRITTEN_BAD")
            zf.writestr("PhotoOrganizerAI-main/models/face_landmarker.task", b"OVERWRITTEN_BAD")
            zf.writestr("PhotoOrganizerAI-main/android-app/keystore/photoorganizer_dev.jks", b"OVERWRITTEN_BAD")
            zf.writestr("PhotoOrganizerAI-main/../escaped.txt", b"EVIL")
        zip_bytes = buf.getvalue()

        class ZipHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(zip_bytes)))
                self.end_headers()
                self.wfile.write(zip_bytes)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        zip_srv = ThreadingHTTPServer(("127.0.0.1", 0), ZipHandler)
        zip_port = zip_srv.server_address[1]
        t = threading.Thread(target=zip_srv.serve_forever, daemon=True)
        t.start()
        from unittest.mock import patch

        real_secure_urlopen = web_app.secure_urlopen

        def _loopback_aware_secure_urlopen(url_or_req, *args, **kwargs):
            target_url = url_or_req.full_url if hasattr(url_or_req, "full_url") else str(url_or_req)
            parsed = urllib.parse.urlparse(target_url)
            if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
                return urllib.request.urlopen(url_or_req, timeout=kwargs.get("timeout", 30.0))
            return real_secure_urlopen(url_or_req, *args, **kwargs)

        try:
            with patch.object(web_app, "secure_urlopen", side_effect=_loopback_aware_secure_urlopen):
                res = self.state.update_windows_source(
                    source_zip_url=f"http://127.0.0.1:{zip_port}/main.zip",
                    target_dir=mock_target,
                )
        finally:
            zip_srv.shutdown()
            zip_srv.server_close()

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["updated_files"], 3)
        self.assertEqual(res["new_version"], "1.8.0.74")
        self.assertEqual((mock_target / "web_app.py").read_text(encoding="utf-8"), "# updated from main\n")
        # Extracted .bat must have strictly CRLF line endings
        bat_raw = (mock_target / "build_win64.bat").read_bytes()
        self.assertIn(b"\r\n", bat_raw)
        self.assertEqual(bat_raw.count(b"\n"), bat_raw.count(b"\r\n"))
        # Protected user/runtime files & path traversal must stay untouched
        self.assertEqual((mock_target / "cache.db").read_bytes(), b"KEEP_USER_CACHE_DB")
        self.assertEqual((mock_target / "models" / "face_landmarker.task").read_bytes(), b"KEEP_MODEL")
        self.assertEqual(
            (mock_target / "android-app" / "keystore" / "photoorganizer_dev.jks").read_bytes(),
            b"KEEP_KEYSTORE",
        )
        self.assertFalse((mock_target.parent / "escaped.txt").exists())

        # 4. Verify all .bat files in repo use CRLF and .gitattributes enforces *.bat text eol=crlf
        gitattrs = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.bat text eol=crlf", gitattrs)
        bat_files = [
            p for p in PROJECT_ROOT.rglob("*.bat")
            if not any(part in (".git", "venv", ".venv", "dist", "build") for part in p.parts)
        ]
        self.assertGreaterEqual(len(bat_files), 3)
        for bf in bat_files:
            raw = bf.read_bytes()
            crlf = raw.count(b"\r\n")
            lf_only = raw.count(b"\n") - crlf
            self.assertGreater(crlf, 0, f"{bf} should contain CRLF line endings")
            self.assertEqual(lf_only, 0, f"{bf} has {lf_only} bare LF line endings")

    def test_custom_google_oauth_profile_persistence_and_rclone_conf_injection(self) -> None:
        """Verify Custom Google OAuth UI, _app_profile/google_oauth.json persistence, rclone.conf sync, and auto-injection."""
        from unittest.mock import MagicMock, patch
        import core.cloud_manager as cloud_mod

        html = self._get("/").decode("utf-8")
        self.assertIn('id="googleOauthConfigBox"', html)
        self.assertIn('id="googleClientIdInput"', html)
        self.assertIn('id="googleClientSecretInput"', html)
        self.assertIn('id="btnSaveGoogleOauth"', html)
        self.assertIn('id="btnClearGoogleOauth"', html)
        self.assertIn('id="gphotosChannelRclone"', html)
        self.assertIn("/api/cloud/google-oauth", html)

        sandbox_base = self.tmp / "oauth_sandbox_app"
        sandbox_base.mkdir(parents=True, exist_ok=True)
        fake_rclone_conf = sandbox_base / "rclone.conf"
        fake_rclone_conf.write_text(
            "[google_drive]\n"
            "type = drive\n"
            "client_id = \n"
            "client_secret = \n"
            "token = {\"access_token\":\"tok1\"}\n\n"
            "[my_gphotos]\n"
            "type = google photos\n\n"
            "[my_onedrive]\n"
            "type = onedrive\n"
            "token = {\"access_token\":\"od1\"}\n",
            encoding="utf-8",
        )

        dummy_cid = "111222333444-dummytestoauthid.apps.googleusercontent.com"
        dummy_csec = "GOCSPX-DummyUnitTestSecret9876"
        rclone_calls: list[list[str]] = []

        def fake_run_rclone(args: list[str], timeout: float = 20.0):
            rclone_calls.append(list(args))
            cp = MagicMock()
            cp.returncode = 0
            cp.stderr = ""
            cp.stdout = "ok\n"
            return cp

        with patch.dict("os.environ", {"RCLONE_CONFIG": str(fake_rclone_conf)}, clear=False), \
             patch.object(cloud_mod.config, "BASE_DIR", sandbox_base), \
             patch.object(cloud_mod, "get_app_private_dir", return_value=sandbox_base), \
             patch.object(cloud_mod, "find_rclone_binary", return_value="/usr/bin/rclone"), \
             patch.object(self.state.cloud_manager, "_run_rclone", side_effect=fake_run_rclone):

            # 1. Initially unconfigured
            init_st = self._get_json("/api/cloud/google-oauth")
            self.assertTrue(init_st["ok"])
            self.assertFalse(init_st["configured"])

            # 2. Save custom Google OAuth -> persists in _app_profile/google_oauth.json & updates rclone.conf
            saved = self._post_json("/api/cloud/google-oauth", {
                "client_id": dummy_cid,
                "client_secret": dummy_csec,
            })
            self.assertTrue(saved["ok"])
            self.assertTrue(saved["configured"])
            self.assertEqual(saved["client_id"], dummy_cid)
            self.assertTrue(saved["has_client_secret"])
            self.assertNotIn(dummy_csec, json.dumps(saved))
            self.assertEqual(set(saved["updated_remotes"]), {"google_drive", "my_gphotos"})

            from core.security import is_protected_secret, unprotect_secret

            prof_json = sandbox_base / "_app_profile" / "google_oauth.json"
            self.assertTrue(prof_json.is_file())
            raw_prof = json.loads(prof_json.read_text(encoding="utf-8"))
            self.assertEqual(raw_prof["client_id"], dummy_cid)
            self.assertNotIn("client_secret", raw_prof)
            self.assertTrue(is_protected_secret(raw_prof["client_secret_enc"]))
            self.assertEqual(unprotect_secret(raw_prof["client_secret_enc"], key_dir=prof_json.parent), dummy_csec)

            updated_conf = fake_rclone_conf.read_text(encoding="utf-8")
            self.assertEqual(updated_conf.count(f"client_id = {dummy_cid}"), 2)
            self.assertEqual(updated_conf.count(f"client_secret = {dummy_csec}"), 2)
            # Non-Google section must not gain Google client_id
            onedrive_part = updated_conf.split("[my_onedrive]", 1)[1]
            self.assertNotIn(dummy_cid, onedrive_part)

            # 3. Updating client_id with empty client_secret preserves existing secret
            dummy_cid_2 = "999888777666-updatedtestoauth.apps.googleusercontent.com"
            saved2 = self._post_json("/api/cloud/google-oauth", {
                "client_id": dummy_cid_2,
                "client_secret": "",
            })
            self.assertTrue(saved2["ok"])
            raw_prof2 = json.loads(prof_json.read_text(encoding="utf-8"))
            self.assertEqual(raw_prof2["client_id"], dummy_cid_2)
            self.assertNotIn("client_secret", raw_prof2)
            self.assertTrue(is_protected_secret(raw_prof2["client_secret_enc"]))
            self.assertEqual(unprotect_secret(raw_prof2["client_secret_enc"], key_dir=prof_json.parent), dummy_csec)

            # 4. Connecting Google Drive & Google Photos (use_rclone=True) auto-injects saved client_id & client_secret
            rclone_calls.clear()
            conn_gd = self._post_json("/api/cloud/remotes/connect", {
                "name": "gdrive_auto",
                "provider": "drive",
                "credentials": {"token": '{"access_token":"xyz"}'},
                "use_oauth": False,
            })
            self.assertTrue(conn_gd["ok"])
            self.assertTrue(conn_gd["used_custom_google_oauth"])
            gd_cmd = next(c for c in rclone_calls if c[:4] == ["config", "create", "gdrive_auto", "drive"])
            self.assertIn(f"client_id={dummy_cid_2}", gd_cmd)
            self.assertIn(f"client_secret={dummy_csec}", gd_cmd)

            rclone_calls.clear()
            conn_gp = self._post_json("/api/cloud/remotes/connect", {
                "name": "gphotos_auto",
                "provider": "googlephotos",
                "credentials": {"token": '{"access_token":"gp_xyz"}'},
                "use_oauth": False,
                "use_rclone": True,
            })
            self.assertTrue(conn_gp["ok"])
            self.assertTrue(conn_gp["used_custom_google_oauth"])
            gp_cmd = next(c for c in rclone_calls if c[:4] == ["config", "create", "gphotos_auto", "google photos"])
            self.assertIn(f"client_id={dummy_cid_2}", gp_cmd)
            self.assertIn(f"client_secret={dummy_csec}", gp_cmd)

            # 5. Clear config resets both _app_profile/google_oauth.json and rclone.conf
            cleared = self._post_json("/api/cloud/google-oauth", {"clear": True})
            self.assertTrue(cleared["ok"])
            self.assertFalse(cleared["configured"])

    def test_cross_os_update_detection_and_platform_download_urls(self) -> None:
        """Verify OS detection across Windows/Android/macOS/iOS (incl. Tailscale/LAN) and strict non-APK guard on Windows."""
        from unittest.mock import patch

        # 1. User-Agent & explicit platform detection
        self.assertEqual(
            web_app._detect_client_platform_from_ua("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"),
            "windows",
        )
        self.assertEqual(
            web_app._detect_client_platform_from_ua("Mozilla/5.0 (Linux; Android 14; RMX3771) AppleWebKit/537.36"),
            "android",
        )
        self.assertEqual(
            web_app._detect_client_platform_from_ua("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15"),
            "macos",
        )
        self.assertEqual(
            web_app._detect_client_platform_from_ua("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15"),
            "ios",
        )
        self.assertEqual(
            web_app._detect_client_platform_from_ua("Mozilla/5.0 (Windows NT 10.0)", explicit_platform="android"),
            "android",
        )

        # 2. Manifest with separated platforms -> each OS resolves strictly to its own package
        sample_manifest = {
            "versionCode": 99,
            "versionName": "1.9.0.99",
            "releaseUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v1.9.0.99",
            "apkFileName": "PhotoOrganizerAI-v1.9.0.99.apk",
            "apkDownloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99.apk",
            "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99.apk",
            "windowsFileName": "PhotoOrganizerAI-v1.9.0.99-win64.zip",
            "windowsDownloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99-win64.zip",
            "windowsSha256": "winhash123",
            "windowsSizeBytes": 123456789,
            "platforms": {
                "windows": {
                    "fileName": "PhotoOrganizerAI-v1.9.0.99-win64.zip",
                    "exeFileName": "PhotoOrganizerAI.exe",
                    "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99-win64.zip",
                    "sha256": "winhash123",
                    "sizeBytes": 123456789,
                },
                "android": {
                    "fileName": "PhotoOrganizerAI-v1.9.0.99.apk",
                    "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99.apk",
                    "sha256": "apkhash456",
                    "sizeBytes": 55000000,
                },
                "macos": {
                    "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip",
                },
                "ios": {
                    "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v1.9.0.99",
                },
            },
        }
        with patch.object(web_app, "_fetch_json_url", return_value=sample_manifest):
            r_win = self.state.check_for_updates("https://example.com/update.json", client_platform="windows")
            self.assertTrue(r_win["ok"])
            self.assertEqual(r_win["client_platform"], "windows")
            self.assertTrue(r_win["resolved_update"]["download_url"].endswith("-win64.zip"))
            self.assertFalse(r_win["resolved_update"]["download_url"].endswith(".apk"))
            self.assertFalse(r_win["latest"]["download_url"].endswith(".apk"))

            r_and = self.state.check_for_updates("https://example.com/update.json", client_platform="android")
            self.assertTrue(r_and["ok"])
            self.assertEqual(r_and["client_platform"], "android")
            self.assertTrue(r_and["resolved_update"]["download_url"].endswith(".apk"))

            r_mac = self.state.check_for_updates("https://example.com/update.json", client_platform="macos")
            self.assertEqual(r_mac["client_platform"], "macos")
            self.assertFalse(r_mac["resolved_update"]["download_url"].endswith(".apk"))
            self.assertFalse(r_mac["resolved_update"]["download_url"].endswith("-win64.zip"))

            r_ios = self.state.check_for_updates("https://example.com/update.json", client_platform="ios")
            self.assertEqual(r_ios["client_platform"], "ios")
            self.assertFalse(r_ios["resolved_update"]["download_url"].endswith(".apk"))
            self.assertFalse(r_ios["resolved_update"]["download_url"].endswith("-win64.zip"))

        # 3. Legacy APK-only manifest MUST NEVER return .apk for Windows
        legacy_apk_only = {
            "versionCode": 99,
            "versionName": "1.9.0.99",
            "apkFileName": "PhotoOrganizerAI-v1.9.0.99.apk",
            "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99.apk",
            "apkDownloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/releases/download/v1.9.0.99/PhotoOrganizerAI-v1.9.0.99.apk",
        }
        with patch.object(web_app, "_fetch_json_url", return_value=legacy_apk_only):
            r_win_leg = self.state.check_for_updates("https://example.com/update.json", client_platform="windows")
            self.assertFalse(r_win_leg["resolved_update"]["download_url"].endswith(".apk"))
            self.assertFalse(r_win_leg["latest"]["download_url"].endswith(".apk"))

        # 4. Frontend HTML includes OS-aware download helper
        html = self._get("/").decode("utf-8")
        self.assertIn("function getPlatformUpdateInfo(", html)
        self.assertIn("function triggerPlatformDownload(", html)

    def test_session_thumb_allowed_after_restart_and_meta_token_priority(self) -> None:
        """Thumbnails from past scan_sessions folders must remain accessible after restart."""
        import urllib.parse
        from PIL import Image

        custom_dir = self.tmp / "dell_custom_drive_folder"
        custom_dir.mkdir(parents=True, exist_ok=True)
        img_path = custom_dir / "memory_cover.jpg"
        Image.new("RGB", (64, 64), (10, 120, 220)).save(img_path, format="JPEG")

        # Record a scan session for custom_dir while current_input_dir is empty (simulating fresh restart)
        self.state.cache_manager.create_scan_session(
            str(custom_dir), str(self.output_dir), "Full", "inplace", 1
        )
        self.state.current_input_dir = ""
        self.state.current_output_dir = ""

        allowed = self.state.is_allowed_media_path(str(img_path))
        self.assertIsNotNone(allowed)

        thumb_bytes = self._get(
            "/api/thumb?size=160&path=" + urllib.parse.quote(str(img_path))
        )
        self.assertTrue(thumb_bytes.startswith(b"\xff\xd8\xff"))

        # HTML must read fresh <meta name="poai-session-token"> before stale sessionStorage
        html = self._get("/").decode("utf-8")
        meta_idx = html.index("document.querySelector('meta[name=\"poai-session-token\"]')")
        stored_idx = html.index("sessionStorage.getItem('poai_session_token')")
        self.assertLess(meta_idx, stored_idx)

    def test_lightbox_zindex_switchview_and_draggable_secretary(self) -> None:
        """Lightbox must sit above AI Secretary, close on switchView, and AI Secretary must be draggable."""
        html = self._get("/").decode("utf-8")
        self.assertIn("#zoomModal { z-index: 9450; }", html)
        self.assertIn("z-index: 9480;", html)
        self.assertIn('id="btnZoomClose"', html)
        self.assertIn("if (typeof closeZoom === 'function') closeZoom();", html)
        self.assertIn("initDraggable()", html)
        self.assertIn("restorePosition()", html)
        self.assertIn("clampAndApplyPosition(", html)
        self.assertIn("localStorage.setItem('photoai_sec_pos'", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
