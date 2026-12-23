"""Regression tests for v1.7.3 Multi-Device Sync, Thumbnail Security, HEIC/Live Photos, and Bluetooth Handover."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from PIL import Image

import config
from core.cache_manager import CacheManager
from core.image_loader import find_live_photo_companion, load_cv2_bgr
from core.models import PhotoRecord
from core.trash_manager import TrashManager
import web_app


class TestMultiDeviceSecurityAndSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.input_dir = self.root / "input"
        self.output_dir = self.root / "output"
        self.trash_dir = self.root / "_Trash_30Days"
        self.input_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = self.root / "cache.db"
        self.server, self.state = web_app.create_server(
            host="127.0.0.1",
            port=0,
            cache_db_path=self.db_path,
            trash_dir=self.trash_dir,
        )
        self.state.current_input_dir = str(self.input_dir)
        self.state.current_output_dir = str(self.output_dir)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.srv_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.state.cache_manager.close()
        self.tmp.cleanup()

    def test_1_thumbnail_downscaling_and_path_traversal_blocked(self) -> None:
        # Create a 1200x900 photo inside allowed input_dir
        photo = self.input_dir / "IMG_BIG.jpg"
        Image.new("RGB", (1200, 900), color=(40, 120, 200)).save(photo, format="JPEG", quality=92)

        # Secret non-image file outside allowed media types
        secret = self.root / "secret.token"
        secret.write_text("TOP_SECRET_KEY", encoding="utf-8")

        # 1a. Allowed thumbnail streams resized JPEG <= 300px
        url = f"{self.base_url}/api/thumb?size=300&path={urllib.parse.quote(str(photo))}"
        req_thumb = urllib.request.Request(url, headers={"X-Session-Token": self.state.session_token})
        with urllib.request.urlopen(req_thumb, timeout=20) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "image/jpeg")
            raw = resp.read()
        with Image.open(web_app.io.BytesIO(raw)) as thumb:
            self.assertLessEqual(max(thumb.size), 300)

        # 1b. Non-image secret file is blocked (403) on BOTH /api/thumb and /api/download
        for ep in ("/api/thumb", "/api/download"):
            bad_url = f"{self.base_url}{ep}?path={urllib.parse.quote(str(secret))}"
            req_bad = urllib.request.Request(bad_url, headers={"X-Session-Token": self.state.session_token})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_bad, timeout=20)
            self.assertEqual(ctx.exception.code, 403)

        # 1c. Streaming /api/download works for allowed photo
        dl_url = f"{self.base_url}/api/download?path={urllib.parse.quote(str(photo))}"
        req_dl = urllib.request.Request(dl_url, headers={"X-Session-Token": self.state.session_token})
        with urllib.request.urlopen(req_dl, timeout=20) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(len(resp.read()), photo.stat().st_size)

    def test_2_heic_extensions_loader_and_live_photo_trash_restore(self) -> None:
        self.assertIn(".heic", config.SUPPORTED_EXTENSIONS)
        self.assertIn(".heif", config.SUPPORTED_EXTENSIONS)

        # Verify OpenCV/PIL unified loader reads JPEG seamlessly
        img_path = self.input_dir / "IMG_1001.jpg"
        mov_path = self.input_dir / "IMG_1001.MOV"
        Image.new("RGB", (320, 240), color=(10, 200, 80)).save(img_path, format="JPEG")
        mov_path.write_bytes(b"FAKE_LIVE_PHOTO_MOV_DATA_123456")

        bgr = load_cv2_bgr(img_path)
        self.assertIsNotNone(bgr)
        self.assertEqual(bgr.shape[:2], (240, 320))

        # Live Photo companion discovery
        comp = find_live_photo_companion(img_path)
        self.assertIsNotNone(comp)
        self.assertEqual(comp.resolve(), mov_path.resolve())

        # Move to 30-day trash moves BOTH still image AND companion .MOV
        cm = CacheManager(self.root / "live_cache.db")
        tm = TrashManager(cm, trash_dir=self.root / "live_trash")
        rec = PhotoRecord(path=img_path, captured_at=datetime.now(), category=config.FOLDER_BLURRY_OR_CLOSED_EYES)
        res = tm.move_to_trash([rec])
        self.assertEqual(res.succeeded_count, 1)
        self.assertFalse(img_path.exists())
        self.assertFalse(mov_path.exists())
        trashed_rows = cm.get_active_trash_rows()
        self.assertEqual(len(trashed_rows), 1)
        trashed_still = Path(trashed_rows[0]["trash_path"])
        trashed_mov = trashed_still.with_suffix(".MOV")
        self.assertTrue(trashed_still.is_file())
        self.assertTrue(trashed_mov.is_file())

        # Restore restores BOTH still image AND companion .MOV
        rest = tm.restore_items([int(trashed_rows[0]["trash_id"])])
        self.assertEqual(rest.succeeded_count, 1)
        self.assertTrue(img_path.is_file())
        self.assertTrue(mov_path.is_file())
        self.assertFalse(trashed_mov.exists())
        cm.close()

    def test_3_bluetooth_restricted_to_wifi_handover(self) -> None:
        bt_java = Path(config.BASE_DIR) / "android-app" / "src" / "com" / "kaew957" / "photoorganizerai" / "BluetoothHelper.java"
        code = bt_java.read_text(encoding="utf-8")
        self.assertIn("GET_WIFI_INFO", code)
        self.assertIn("wifi_handover", code)
        self.assertNotIn('"PULL_PHOTOS"', code)

    def test_4_two_way_trash_safety_and_realtime_sse_sync(self) -> None:
        # Frontend uses action: 'trash' (30-day trash) for two-way iOS/Android deletion
        self.assertIn("action: 'trash'", web_app.MOBILE_HTML)
        self.assertIn("/api/events", web_app.MOBILE_HTML)
        self.assertIn('loading="lazy" decoding="async"', web_app.MOBILE_HTML)

        # Populate a gallery item and connect a live SSE listener
        photo = self.input_dir / "IMG_SYNC.jpg"
        Image.new("RGB", (200, 200), color=(200, 50, 50)).save(photo, format="JPEG")
        rec = PhotoRecord(path=photo, captured_at=datetime.now(), category=config.FOLDER_BLURRY_OR_CLOSED_EYES)
        key = web_app.normalize_path_key(photo)
        self.state.gallery_items[config.FOLDER_BLURRY_OR_CLOSED_EYES][key] = rec
        self.state.checked_keys[config.FOLDER_BLURRY_OR_CLOSED_EYES].add(key)

        received_events: list[str] = []

        def sse_reader() -> None:
            try:
                req_sse = urllib.request.Request(
                    f"{self.base_url}/api/events",
                    headers={"X-Session-Token": self.state.session_token},
                )
                with urllib.request.urlopen(req_sse, timeout=5) as resp:
                    for raw in resp:
                        line = raw.decode("utf-8", errors="ignore").strip()
                        if line.startswith("event:"):
                            ev = line[6:].strip()
                            received_events.append(ev)
                            if ev == "gallery_action":
                                break
            except Exception:
                pass

        t = threading.Thread(target=sse_reader, daemon=True)
        t.start()
        time.sleep(0.25)

        v_before = self.state.sync_ver
        req = urllib.request.Request(
            f"{self.base_url}/api/gallery/action",
            data=json.dumps({"category": config.FOLDER_BLURRY_OR_CLOSED_EYES, "action": "trash"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Token": self.state.session_token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["ok"])

        t.join(timeout=3)
        self.assertGreater(self.state.sync_ver, v_before)
        self.assertIn("connected", received_events)
        self.assertIn("gallery_action", received_events)
        self.assertFalse(photo.exists())
        self.assertEqual(self.state.trash_manager.get_trash_summary().item_count, 1)


if __name__ == "__main__":
    unittest.main()
