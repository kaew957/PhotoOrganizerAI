from __future__ import annotations

import errno
import hashlib
import io
import json
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

import config
import web_app
from core.cache_manager import CacheManager
from core.models import PhotoRecord
from core.platform_utils import open_path, reveal_in_file_manager
from core.search_synonyms import (
    build_poi_alias_clusters,
    generate_voice_search_candidates,
    match_poi_clusters,
    parse_core_area_category_query,
    phonetic_skeleton,
)
from core.secretary_search import SecretaryActionRouter, SecretarySearchEngine
from core.security import SecurityPolicyError, is_safe_local_browse_path, validate_remote_pull_url
from core.smart_organizer import canonical_place_group_name, safe_move_file


ROOT = Path(__file__).resolve().parent.parent


def _make_solid_jpg(path: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (120, 90)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(path, "JPEG")


def _make_text_doc_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (240, 320), (248, 248, 248))
    draw = ImageDraw.Draw(im)
    for y in range(24, 290, 22):
        draw.rectangle([24, y, 210, y + 6], fill=(25, 25, 25))
    im.save(path, "JPEG")


# ---------------------------------------------------------------------------
# 1. Memories, People & Pets, Strict Documents, Places & Cover Checks
# ---------------------------------------------------------------------------


def test_people_pets_from_face_embeddings_and_cover_filters(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path)
    try:
        # 1) Photos with stored face_embeddings but empty person_labels & faces_detected=0
        p1 = tmp_path / "album_a" / "IMG_person1.jpg"
        p2 = tmp_path / "album_a" / "IMG_person2.jpg"
        p_pet = tmp_path / "album_a" / "my_dog_buddy.jpg"
        p_food = tmp_path / "album_a" / "lunch_food_ramen.jpg"
        p_scenic = tmp_path / "album_a" / "mountain_view.jpg"
        for p, col in (
            (p1, (190, 150, 130)),
            (p2, (185, 145, 125)),
            (p_pet, (170, 140, 100)),
            (p_food, (220, 130, 60)),
            (p_scenic, (80, 150, 220)),
        ):
            _make_solid_jpg(p, col)

        emb_a = [[0.9] + [0.05] * 127]
        emb_b = [[0.05] * 64 + [0.9] + [0.05] * 63]
        for idx, (fp, sharp, faces, is_land, lbl, emb, loc) in enumerate([
            (p1, 260.0, 0, False, "", emb_a, "แขวงปทุมวัน, เขตปทุมวัน, กรุงเทพมหานคร"),
            (p2, 240.0, 1, False, "วิวและสิ่งของ", emb_b, "ตำบลบางปูใหม่, เทศบาลตำบลบางปู, สมุทรปราการ"),
            (p_pet, 220.0, 0, False, "", None, "เขตปทุมวัน, กรุงเทพมหานคร"),
            (p_food, 999.0, 0, False, "", None, "แขวงลุมพินี, เขตปทุมวัน, กรุงเทพมหานคร"),
            (p_scenic, 350.0, 0, True, "", None, "ตำบลบางปู, อำเภอเมืองสมุทรปราการ, สมุทรปราการ"),
        ], start=1):
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 3, idx, 10, 0, 0),
                timestamp_source="exif",
                width=1200,
                height=900,
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                faces_detected=faces,
                is_landscape_scene=is_land,
                category=config.FOLDER_BEST_PICKS,
                blur_type="sharp",
                effective_sharpness=sharp,
                location_name=loc,
            )
            cm.upsert_scan_metadata(tmp_path / "album_a", rec)
            cm.save_blur_result(tmp_path / "album_a", rec)
            if lbl:
                cm.save_photo_metadata_tags(tmp_path / "album_a", fp, person_labels=[lbl])
            if emb:
                cm.save_face_embeddings(tmp_path / "album_a", fp, emb, tier="mediapipe_128d", version=1)

        # Duplicate-named albums across two sessions ("เพื่อนและครอบครัว")
        dir_f1 = tmp_path / "เพื่อนและครอบครัว"
        dir_f2 = tmp_path / "sub" / "เพื่อนและครอบครัว"
        dir_f1.mkdir(parents=True, exist_ok=True)
        dir_f2.mkdir(parents=True, exist_ok=True)
        cm.create_scan_session(str(dir_f1), str(dir_f1 / "_out"), "blur", "copy", total_files=5)
        cm.create_scan_session(str(dir_f2), str(dir_f2 / "_out"), "blur", "copy", total_files=7)

        st = web_app.MobileAppState()
        st.cache_manager = cm
        ov = st.get_collections_overview_payload(lang="th")
        cols = ov["collections"]

        # People & Pets must NOT be 0 groups; must ignore "วิวและสิ่งของ" and include face clusters + pets
        ppl_groups = {g["name"]: g for g in cols["people_pets"]["groups"]}
        assert "วิวและสิ่งของ" not in ppl_groups
        assert cols["people_pets"]["count"] >= 2
        assert cols["people_pets"]["photo_count"] >= 3
        assert any("Pets" in k or "สัตว์เลี้ยง" in k for k in ppl_groups)

        # Duplicate-named albums ("เพื่อนและครอบครัว") merged into one entry
        album_titles = [a["title"] for a in cols["albums"]["sessions"]]
        assert album_titles.count("เพื่อนและครอบครัว") == 1
        merged_alb = next(a for a in cols["albums"]["sessions"] if a["title"] == "เพื่อนและครอบครัว")
        assert merged_alb["total_files"] == 12

        # Places sub-districts (แขวง/ตำบล/เทศบาล) reduced so Pathum Wan merges cleanly
        place_names = [g["name"] for g in cols["places"]["groups"]]
        assert all("แขวง" not in pn and "เทศบาล" not in pn for pn in place_names)
        assert any("ปทุมวัน" in pn for pn in place_names)

        # Category covers must avoid food photo (even though p_food has highest sharpness=999)
        for m in ov["memories"]:
            assert "lunch_food_ramen" not in str(m.get("cover_path") or "")
        for g in cols["places"]["groups"]:
            assert "lunch_food_ramen" not in str(g.get("cover_path") or "")
        # Places cover should prefer scenic over portrait face when scenic exists
        samut_grp = next((g for g in cols["places"]["groups"] if "สมุทรปราการ" in g["name"]), None)
        if samut_grp:
            assert "IMG_person2" not in samut_grp["cover_path"]
    finally:
        cm.close()


def test_strict_documents_filter_excludes_scenic_and_keeps_docs(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path)
    try:
        scenic = tmp_path / "IMG_20250101_sky_view.jpg"
        _make_solid_jpg(scenic, (70, 145, 235), size=(320, 180))  # 16:9 blue sky, mtime, flat border

        doc_visual = tmp_path / "IMG_9999.jpg"
        _make_text_doc_png(doc_visual)  # non-keyword filename, but actual black-on-white text lines

        receipt = tmp_path / "receipt_store_01.jpg"
        _make_solid_jpg(receipt, (245, 245, 245), size=(180, 260))

        screenshot = tmp_path / "Screenshot_20250505_101010.png"
        _make_solid_jpg(screenshot, (240, 240, 240), size=(1080, 2400))

        for fp, is_land in ((scenic, True), (doc_visual, False), (receipt, False), (screenshot, False)):
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 5, 5, 10, 10, 0),
                timestamp_source="mtime",
                width=Image.open(fp).size[0],
                height=Image.open(fp).size[1],
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                border_flat_ratio=0.75,
                border_white_ratio=0.50 if fp != scenic else 0.05,
                border_std=3.0,
                is_landscape_scene=is_land,
                category=config.FOLDER_BEST_PICKS,
                blur_type="sharp",
                effective_sharpness=200.0,
            )
            cm.upsert_scan_metadata(tmp_path, rec)
            cm.save_blur_result(tmp_path, rec)

        st = web_app.MobileAppState()
        st.cache_manager = cm
        ov = st.get_collections_overview_payload(lang="en")
        doc_names = {it["filename"].lower() for it in ov["collections"]["documents"]["items"]}
        assert "img_20250101_sky_view.jpg" not in doc_names
        assert "receipt_store_01.jpg" in doc_names
        assert "screenshot_20250505_101010.png" in doc_names
        assert "img_9999.jpg" in doc_names
    finally:
        cm.close()


def test_canonical_place_group_name_reduces_subdistricts() -> None:
    a = canonical_place_group_name("แขวงลุมพินี, เขตปทุมวัน, กรุงเทพมหานคร")
    b = canonical_place_group_name("แขวงรองเมือง, เขตปทุมวัน, กรุงเทพมหานคร")
    assert a == b
    assert "แขวง" not in a
    c = canonical_place_group_name("ตำบลสุเทพ, เทศบาลนครเชียงใหม่, เชียงใหม่")
    assert "ตำบล" not in c and "เทศบาล" not in c


# ---------------------------------------------------------------------------
# 2. Cross-lingual POI Alias Cluster, Phonetic Expansion & Core+Area/Cat
# ---------------------------------------------------------------------------


def test_poi_alias_cluster_phonetic_and_heard_transcript_ranking(tmp_path: Path) -> None:
    clusters = build_poi_alias_clusters()
    assert any(c["place_id"] == "wat_phra_kaew" for c in clusters)
    assert phonetic_skeleton("เซ็นทรัลเวิลด์") == phonetic_skeleton("เซ็นทรัลเวิล")

    parsed_combo = parse_core_area_category_query("วัดพระแก้ว กรุงเทพ")
    assert "วัดพระแก้ว" in parsed_combo["core"]
    assert "temple" in parsed_combo["categories"]
    assert any("กรุงเทพ" in a or "bangkok" in a for a in parsed_combo["areas"])

    cands = generate_voice_search_candidates("วัดพะแก้ว", heard_transcript="วัดพะแก้ว กรุงเทพ")
    assert any("Wat Phra Kaew" in c or "วัดพระแก้ว" in c for c in cands)

    db_path = tmp_path / "cache.db"
    cm = CacheManager(db_path)
    try:
        # Photo A: matches exact place_id GPS coordinates + English location_name
        p_gps = tmp_path / "trip" / "IMG_temple_01.jpg"
        # Photo B: matches local/old name without GPS
        p_old = tmp_path / "trip" / "IMG_old_name.jpg"
        # Photo C: unrelated area photo
        p_other = tmp_path / "trip" / "IMG_bangkok_street.jpg"
        for p in (p_gps, p_old, p_other):
            _make_solid_jpg(p, (180, 180, 180))

        for fp, lat, lon, loc in (
            (p_gps, 13.7515, 100.4927, "Wat Phra Kaew, Bangkok"),
            (p_old, None, None, "วัดพระศรีรัตนศาสดาราม"),
            (p_other, 13.7300, 100.5800, "Bangkok"),
        ):
            rec = PhotoRecord(
                path=fp,
                captured_at=datetime(2025, 2, 1, 10, 0, 0),
                timestamp_source="exif",
                file_size=fp.stat().st_size,
                mtime_ns=fp.stat().st_mtime_ns,
                gps_lat=lat,
                gps_lon=lon,
                location_name=loc,
                category=config.FOLDER_BEST_PICKS,
                blur_type="sharp",
                effective_sharpness=250.0,
            )
            cm.upsert_scan_metadata(tmp_path / "trip", rec)
            cm.save_blur_result(tmp_path / "trip", rec)

        engine = SecretarySearchEngine(cm)
        router = SecretaryActionRouter(engine)

        # Voice search with STT error ("วัดพะแก้ว") + area ("กรุงเทพ"): must find both place_id/GPS and alias without dropping!
        res = router.route(
            "วัดพะแก้ว กรุงเทพ",
            source="voice",
            heard_transcript="วัดพะแก้ว กรุงเทพ",
            allow_siglip=False,
            allow_fs_fallback=False,
        )
        assert res["ok"] is True
        found_names = [it["filename"].lower() for it in res["items"]]
        assert "img_temple_01.jpg" in found_names
        assert "img_old_name.jpg" in found_names
        # place_id GPS + area match ranks first
        assert found_names[0] == "img_temple_01.jpg"

        # Close-match fallback when query has minor typo not 100% matching
        res_close = engine.search(
            "วัดพะแกว",
            allow_siglip=False,
            allow_fs_fallback=False,
        )
        assert res_close["total"] >= 1
    finally:
        cm.close()


# ---------------------------------------------------------------------------
# 3. Cache Migration Backup + Single-Transaction Rollback & Consistency
# ---------------------------------------------------------------------------


def test_cache_migration_backup_and_transactional_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"
    # Build a legacy v0 SQLite DB lacking lang/tier/version in geocode_cache & new photo_cache cols
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE photo_cache (
            input_dir TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (input_dir, file_path)
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE geocode_cache (
            lat_key TEXT NOT NULL,
            lon_key TEXT NOT NULL,
            location_name TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (lat_key, lon_key)
        );
        """
    )
    conn.execute("INSERT INTO geocode_cache VALUES ('13.750', '100.500', 'Bangkok', '2025-01-01T00:00:00')")
    conn.execute("INSERT INTO geocode_cache VALUES ('13.800', '100.600', 'GPS 13.80, 100.60', '2025-01-01T00:00:00')")
    conn.commit()
    conn.close()

    # 1) Simulate mid-migration failure -> single transaction MUST roll back completely & backup must exist!
    orig_apply = CacheManager._apply_schema_and_migrations_tx

    def _failing_migrate(self, cur):
        orig_apply(self, cur)
        raise sqlite3.OperationalError("simulated mid-migration disk error")

    with patch.object(CacheManager, "_apply_schema_and_migrations_tx", _failing_migrate):
        with pytest.raises(sqlite3.OperationalError):
            CacheManager(db_path)

    # Verify backup created & DB rolled back cleanly to legacy schema (no partial tier/version/user_version)
    baks = list(tmp_path.glob("cache.db.pre_migrate_*.bak"))
    assert len(baks) == 1
    check_conn = sqlite3.connect(str(db_path))
    assert check_conn.execute("PRAGMA user_version").fetchone()[0] == 0
    geo_cols_after_fail = {r[1] for r in check_conn.execute("PRAGMA table_info(geocode_cache)").fetchall()}
    assert "lang" not in geo_cols_after_fail
    assert check_conn.execute("SELECT COUNT(*) FROM geocode_cache").fetchone()[0] == 2
    check_conn.close()

    # 2) Normal migration succeeds: cleans GPS placeholder, sets lang/tier/version & validates face embeddings
    cm = CacheManager(db_path)
    try:
        assert cm.last_migration_backup_path is not None and cm.last_migration_backup_path.is_file()
        assert cm.get_cached_geocode(13.750, 100.500, lang="th") == "Bangkok"
        # Poisoned "GPS ..." entry was purged during migration
        assert cm._conn.execute("SELECT COUNT(*) FROM geocode_cache WHERE location_name LIKE 'GPS %'").fetchone()[0] == 0

        # Tier & version consistency check on geocode_cache and face_embeddings
        cm.save_cached_geocode(18.788, 98.985, "Chiang Mai", lang="en-US", tier="nominatim", version=2)
        assert cm.get_cached_geocode(18.788, 98.985, lang="en", expected_tier="nominatim", min_version=2) == "Chiang Mai"
        assert cm.get_cached_geocode(18.788, 98.985, lang="en", expected_tier="offline", min_version=2) is None

        img = tmp_path / "face.jpg"
        _make_solid_jpg(img, (180, 150, 140))
        rec = PhotoRecord(
            path=img,
            captured_at=datetime(2025, 1, 1, 12, 0, 0),
            file_size=img.stat().st_size,
            mtime_ns=img.stat().st_mtime_ns,
        )
        cm.upsert_scan_metadata(tmp_path, rec)
        cm.save_face_embeddings(tmp_path, img, [[0.1, 0.2, 0.3, 0.4]], tier="mediapipe_128d", version=2)
        assert cm.get_face_embeddings(tmp_path, img, expected_tier="mediapipe_128d", expected_version=2) is not None
        assert cm.get_face_embeddings(tmp_path, img, expected_tier="sface_128d", expected_version=2) is None
        assert cm.get_face_embeddings(tmp_path, img, expected_tier="mediapipe_128d", expected_version=1) is None
    finally:
        cm.close()


# ---------------------------------------------------------------------------
# 4. SHA-256 Gate, Atomic Install/Rollback, Bridge/Browse/SSRF & Cross-Drive Hash
# ---------------------------------------------------------------------------


def test_source_zip_update_sha256_gate_and_atomic_rollback(tmp_path: Path) -> None:
    target = tmp_path / "repo"
    target.mkdir()
    (target / "_app_profile").mkdir()
    (target / "_app_profile" / "secrets.json").write_text('{"keep":true}', encoding="utf-8")
    (target / "cache.db").write_bytes(b"USER_CACHE")
    (target / "app.py").write_text("v1", encoding="utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("PhotoOrganizerAI-main/app.py", b"v2")
        zf.writestr("PhotoOrganizerAI-main/new_mod.py", b"new")
        zf.writestr("PhotoOrganizerAI-main/_app_profile/secrets.json", b"WIPED")
    zip_bytes = buf.getvalue()
    good_sha = hashlib.sha256(zip_bytes).hexdigest()

    # Release mode MUST reject null/empty SHA-256
    with pytest.raises(SecurityPolicyError):
        web_app._apply_source_zip_update(zip_bytes, target, expected_sha256="", release_mode=True)
    with pytest.raises(SecurityPolicyError):
        web_app._apply_source_zip_update(zip_bytes, target, expected_sha256="null", release_mode=True)  # type: ignore[arg-type]
    with pytest.raises(SecurityPolicyError):
        web_app._apply_source_zip_update(zip_bytes, target, expected_sha256="0" * 64, release_mode=True)
    assert (target / "app.py").read_text(encoding="utf-8") == "v1"

    # Simulated failure mid-write MUST roll back app.py and clean up new_mod.py, preserving _app_profile
    orig_replace = web_app.os.replace
    call_n = {"n": 0}

    def _fail_second_replace(src: str, dst: str) -> None:
        call_n["n"] += 1
        if call_n["n"] == 2:
            raise OSError("disk full")
        orig_replace(src, dst)

    with patch("web_app.os.replace", side_effect=_fail_second_replace):
        with pytest.raises(RuntimeError, match="rolled back"):
            web_app._apply_source_zip_update(zip_bytes, target, expected_sha256=good_sha, release_mode=True)

    assert (target / "app.py").read_text(encoding="utf-8") == "v1"
    assert not (target / "new_mod.py").exists()
    assert (target / "_app_profile" / "secrets.json").read_text(encoding="utf-8") == '{"keep":true}'

    # Valid SHA-256 applies cleanly while keeping _app_profile & cache.db
    res = web_app._apply_source_zip_update(zip_bytes, target, expected_sha256=good_sha, release_mode=True)
    assert res["updated_count"] == 2
    assert (target / "app.py").read_text(encoding="utf-8") == "v2"
    assert (target / "_app_profile" / "secrets.json").read_text(encoding="utf-8") == '{"keep":true}'
    assert (target / "cache.db").read_bytes() == b"USER_CACHE"

    # Installers enforce SHA-256 & atomic rollback
    ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
    sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "Get-FileHash" in ps1 and "RollbackDir" in ps1 and "AllowUnverified" in ps1
    assert "ACTUAL_SHA256" in sh and "ROLLBACK_DIR" in sh and "cleanup_install" in sh


def test_ssrf_open_path_browse_and_cross_drive_hash_guards(tmp_path: Path) -> None:
    # SSRF guard blocks metadata, loopback, embedded credentials; allows LAN NAS IP
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/api/status",
        "http://localhost:8080/",
        "http://[::1]:8080/",
        "http://100.100.100.200/",
        "http://metadata.google.internal/",
        "http://user:pass@192.168.1.10/photos",
        "file:///etc/passwd",
    ):
        with pytest.raises(SecurityPolicyError):
            validate_remote_pull_url(bad_url, resolve_dns=False)
    assert validate_remote_pull_url("http://192.168.1.50:8080/photos/", resolve_dns=False).startswith("http://192.168.1.50")

    # Path restrictions for open_path and /api/browse
    assert is_safe_local_browse_path(tmp_path) is True
    assert is_safe_local_browse_path("http://evil.example/calc") is False
    assert is_safe_local_browse_path("\\\\attacker\\share\\x") is False
    assert is_safe_local_browse_path(str(tmp_path / ".ssh" / "id_rsa")) is False
    if config.IS_32BIT or web_app.os.name == "nt":
        assert is_safe_local_browse_path(r"C:\Windows\System32") is False
    else:
        assert is_safe_local_browse_path("/etc/passwd") is False

    bad_exe = tmp_path / "payload.bat"
    bad_exe.write_text("echo hi", encoding="utf-8")
    with pytest.raises(SecurityPolicyError):
        open_path(bad_exe)
    with pytest.raises(SecurityPolicyError):
        reveal_in_file_manager("http://127.0.0.1:8080/")

    # safe_move_file verifies SHA-256 across drives (not just byte length!)
    src = tmp_path / "src.jpg"
    dst = tmp_path / "dst.jpg"
    src.write_bytes(b"ABCD1234EFGH5678")

    def _same_size_corrupt_copy(_s: str, d: str) -> None:
        # Same length (16 bytes) but corrupted content!
        Path(d).write_bytes(b"ZZZZ1234EFGH5678")

    with patch("core.smart_organizer.shutil.move", side_effect=OSError(errno.EXDEV, "Cross-device")), \
         patch("core.smart_organizer.shutil.copy2", side_effect=_same_size_corrupt_copy):
        with pytest.raises(OSError, match="SHA-256"):
            safe_move_file(src, dst)
    assert src.is_file()
    assert not dst.exists()

    # Android security parity checks
    ma = (ROOT / "android-app/src/com/kaew957/photoorganizerai/MainActivity.java").read_text(encoding="utf-8")
    pe = (ROOT / "android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java").read_text(encoding="utf-8")
    assert "isTrustedBridgeOrigin" in ma
    assert "isAllowedExternalBrowserUrl" in ma
    assert "validateRemotePullUrl" in pe
    assert "isAllowedBrowsePath" in pe
    assert "setInstanceFollowRedirects(false)" in pe


def test_http_browse_path_restriction_preserves_v1_8_1_03_session_token(tmp_path: Path) -> None:
    import urllib.error
    import urllib.parse
    import urllib.request
    from http.server import ThreadingHTTPServer

    st = web_app.MobileAppState()
    st.cache_manager = CacheManager(tmp_path / "cache.db")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web_app.make_handler(st))
    st.port = srv.server_address[1]
    import threading
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{st.port}"
        # 1) Missing session token -> 401 (v1.8.1.03 session_token preserved)
        with pytest.raises(urllib.error.HTTPError) as exc_401:
            urllib.request.urlopen(f"{base}/api/browse?path={urllib.parse.quote(str(tmp_path))}", timeout=5)
        assert exc_401.value.code == 401

        # 2) Valid session token + restricted system path -> 403 forbidden_path
        bad_path = r"C:\Windows\System32" if web_app.os.name == "nt" else "/etc"
        req = urllib.request.Request(
            f"{base}/api/browse?path={urllib.parse.quote(bad_path)}",
            headers={"X-Session-Token": st.session_token},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_403:
            urllib.request.urlopen(req, timeout=5)
        assert exc_403.value.code == 403

        # 3) Valid session token + allowed tmp_path -> 200
        req_ok = urllib.request.Request(
            f"{base}/api/browse?path={urllib.parse.quote(str(tmp_path))}",
            headers={"X-Session-Token": st.session_token},
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert Path(data["path"]).resolve() == tmp_path.resolve()
    finally:
        srv.shutdown()
        srv.server_close()
        st.cache_manager.close()
