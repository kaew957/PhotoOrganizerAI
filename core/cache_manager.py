"""SQLite-backed Cache & Checkpoint manager for PhotoOrganizerAI."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

import config
from core.models import PhotoRecord, ResumeSummary, ScanSession, SessionFileRecord


def normalize_path_key(path: Path | str) -> str:
    """Return a canonical, case-normalized absolute path string for SQLite keys."""
    return os.path.normcase(str(Path(path).resolve()))


def _load_blur_extras(record: PhotoRecord, row: dict) -> None:
    """Copy cached region-sharpness / bokeh measurements onto a record (NULL-safe)."""
    for field, default in (
        ("center_sharpness", 0.0),
        ("border_sharpness", 0.0),
        ("edge_sharpness", 0.0),
        ("max_patch_lap", 0.0),
        ("motion_ratio", 1.0),
        ("bokeh_score", 0.0),
        ("border_flat_ratio", 0.0),
        ("border_white_ratio", 0.0),
        ("border_std", 25.0),
    ):
        val = row.get(field)
        setattr(record, field, float(val) if val is not None else default)
    if row.get("subject_zone_source"):
        record.subject_zone_source = str(row["subject_zone_source"])
    if row.get("blur_type"):
        record.blur_type = str(row["blur_type"])
    has_subj_val = row.get("has_bokeh_subject")
    record.has_bokeh_subject = bool(has_subj_val) if has_subj_val is not None else None
    night_orbs_val = row.get("night_bokeh_orbs")
    record.night_bokeh_orbs = bool(night_orbs_val) if night_orbs_val is not None else None
    landscape_val = row.get("is_landscape_scene")
    record.is_landscape_scene = bool(landscape_val) if landscape_val is not None else False
    if row.get("gps_lat") is not None:
        record.gps_lat = float(row["gps_lat"])
    if row.get("gps_lon") is not None:
        record.gps_lon = float(row["gps_lon"])
    if row.get("location_name"):
        record.location_name = str(row["location_name"])
    if row.get("person_labels"):
        raw_p = str(row["person_labels"]).strip()
        record.person_labels = [p.strip() for p in raw_p.split(",") if p.strip()] if raw_p else []
    if row.get("dup_group_id") is not None:
        try:
            record.dup_group_id = int(row["dup_group_id"])
        except (TypeError, ValueError):
            pass
    if row.get("duplicate_of"):
        record.duplicate_of = Path(str(row["duplicate_of"]))
    if row.get("set_id") is not None:
        try:
            record.set_id = int(row["set_id"])
        except (TypeError, ValueError):
            pass
    if row.get("set_rank") is not None:
        try:
            record.set_rank = int(row["set_rank"])
        except (TypeError, ValueError):
            pass


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class CacheManager:
    """Thread-safe SQLite cache storing per-photo analysis, SigLIP embeddings, and job checkpoints."""

    SCHEMA_VERSION = 2

    def __init__(self, db_path: Path | str = config.CACHE_DB_PATH) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.last_migration_backup_path: Optional[Path] = None
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _backup_before_migration(self, old_version: int) -> Optional[Path]:
        """Create an atomic SQLite online backup before running schema migrations on an existing DB."""
        if not self.db_path.is_file() or self.db_path.stat().st_size <= 0:
            return None
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak_path = self.db_path.with_name(f"{self.db_path.name}.pre_migrate_v{old_version}_{ts}.bak")
        tmp_bak = bak_path.with_suffix(".bak.tmp")
        bak_conn: Optional[sqlite3.Connection] = None
        try:
            bak_conn = sqlite3.connect(str(tmp_bak), timeout=15.0)
            self._conn.backup(bak_conn)
            bak_conn.commit()
            bak_conn.close()
            bak_conn = None
            os.replace(str(tmp_bak), str(bak_path))
            # Retain only the 2 newest pre-migration backups
            pattern = f"{self.db_path.name}.pre_migrate_*.bak"
            existing = sorted(self.db_path.parent.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in existing[2:]:
                try:
                    stale.unlink()
                except OSError:
                    pass
            self.last_migration_backup_path = bak_path
            return bak_path
        except Exception:
            if bak_conn is not None:
                try:
                    bak_conn.close()
                except Exception:
                    pass
            try:
                if tmp_bak.exists():
                    tmp_bak.unlink()
            except OSError:
                pass
            return None

    def _needs_schema_migration(self, cur: sqlite3.Cursor) -> tuple[bool, int]:
        """Detect whether an existing DB requires table creation, column alters, or v2 normalization."""
        tables = {
            r[0]
            for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        cur_ver = int(cur.execute("PRAGMA user_version").fetchone()[0] or 0)
        if not tables:
            return False, cur_ver
        if cur_ver < self.SCHEMA_VERSION:
            return True, cur_ver
        if "geocode_cache" in tables:
            geo_cols = {row[1] for row in cur.execute("PRAGMA table_info(geocode_cache)").fetchall()}
            if not {"lang", "tier", "version"} <= geo_cols:
                return True, cur_ver
        if "photo_cache" in tables:
            pc_cols = {row[1] for row in cur.execute("PRAGMA table_info(photo_cache)").fetchall()}
            if not {"face_embedding_tier", "face_embedding_version"} <= pc_cols:
                return True, cur_ver
        return False, cur_ver

    def _init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA temp_store=MEMORY;")
            cur.execute("PRAGMA foreign_keys=ON;")

            needs_migrate, old_ver = self._needs_schema_migration(cur)
            if needs_migrate:
                self._backup_before_migration(old_ver)

            # Execute entire schema creation & migration inside one true atomic transaction
            prev_iso = self._conn.isolation_level
            self._conn.isolation_level = None
            try:
                cur.execute("BEGIN IMMEDIATE;")
                self._apply_schema_and_migrations_tx(cur)
                cur.execute(f"PRAGMA user_version = {int(self.SCHEMA_VERSION)};")
                cur.execute("COMMIT;")
            except Exception:
                try:
                    cur.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
            finally:
                self._conn.isolation_level = prev_iso

    def _apply_schema_and_migrations_tx(self, cur: sqlite3.Cursor) -> None:
        """Apply all schema DDL and data-consistency migrations inside the caller's single transaction."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS photo_cache (
                input_dir TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                captured_at TEXT,
                timestamp_source TEXT,
                width INTEGER DEFAULT 0,
                height INTEGER DEFAULT 0,
                blur_done INTEGER DEFAULT 0,
                laplacian_var REAL,
                face_laplacian_var REAL,
                effective_sharpness REAL,
                faces_detected INTEGER DEFAULT 0,
                eyes_closed INTEGER DEFAULT 0,
                eye_blink_score REAL,
                phash TEXT,
                siglip_embedding BLOB,
                embedding_dim INTEGER,
                embedding_model TEXT,
                musiq_score REAL,
                quality_score REAL,
                exposure_score REAL,
                contrast_score REAL,
                category TEXT,
                reject_reason TEXT,
                destination_path TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (input_dir, file_path)
            );
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_photo_cache_input_dir
            ON photo_cache (input_dir);
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS job_checkpoints (
                input_dir TEXT PRIMARY KEY,
                output_dir TEXT,
                blur_threshold REAL,
                mode TEXT,
                status TEXT NOT NULL,
                last_stage TEXT,
                total_files INTEGER DEFAULT 0,
                processed_files INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS scan_sessions (
                session_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                input_folder TEXT NOT NULL,
                output_folder TEXT NOT NULL,
                tasks_run TEXT NOT NULL,
                mode TEXT NOT NULL,
                total_files INTEGER DEFAULT 0,
                best_count INTEGER DEFAULT 0,
                set_count INTEGER DEFAULT 0,
                duplicate_count INTEGER DEFAULT 0,
                blurry_count INTEGER DEFAULT 0,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS scan_session_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                original_filename TEXT NOT NULL,
                original_path TEXT NOT NULL,
                destination_path TEXT DEFAULT '',
                category TEXT NOT NULL,
                blur_score REAL DEFAULT 0.0,
                set_group_id INTEGER,
                scanned_at TEXT NOT NULL,
                UNIQUE(session_id, original_path),
                FOREIGN KEY (session_id) REFERENCES scan_sessions(session_id) ON DELETE CASCADE
            );
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_scan_session_files_session
            ON scan_session_files (session_id);
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_scan_session_files_filename
            ON scan_session_files (original_filename);
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_scan_session_files_category
            ON scan_session_files (category);
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS trash_items (
                trash_id INTEGER PRIMARY KEY AUTOINCREMENT,
                original_filename TEXT NOT NULL,
                original_path TEXT NOT NULL,
                trash_path TEXT NOT NULL,
                category TEXT NOT NULL,
                file_size INTEGER DEFAULT 0,
                trashed_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'trashed'
            );
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_trash_items_status
            ON trash_items (status);
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS feature_wishlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                lang TEXT NOT NULL DEFAULT 'th',
                created_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS geocode_cache (
                lat_key TEXT NOT NULL,
                lon_key TEXT NOT NULL,
                lang TEXT NOT NULL DEFAULT 'th',
                location_name TEXT NOT NULL,
                tier TEXT NOT NULL DEFAULT 'standard',
                version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (lat_key, lon_key, lang)
            );
            """
        )
        geo_cols = {
            row[1]
            for row in cur.execute("PRAGMA table_info(geocode_cache)").fetchall()
        }
        if "lang" not in geo_cols:
            cur.execute("ALTER TABLE geocode_cache RENAME TO geocode_cache_legacy;")
            cur.execute(
                """
                CREATE TABLE geocode_cache (
                    lat_key TEXT NOT NULL,
                    lon_key TEXT NOT NULL,
                    lang TEXT NOT NULL DEFAULT 'th',
                    location_name TEXT NOT NULL,
                    tier TEXT NOT NULL DEFAULT 'standard',
                    version INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (lat_key, lon_key, lang)
                );
                """
            )
            cur.execute(
                """
                INSERT OR IGNORE INTO geocode_cache (lat_key, lon_key, lang, location_name, tier, version, updated_at)
                SELECT lat_key, lon_key, 'th', location_name, 'legacy', 1, updated_at FROM geocode_cache_legacy;
                """
            )
            cur.execute("DROP TABLE geocode_cache_legacy;")
        else:
            if "tier" not in geo_cols:
                cur.execute("ALTER TABLE geocode_cache ADD COLUMN tier TEXT NOT NULL DEFAULT 'standard';")
            if "version" not in geo_cols:
                cur.execute("ALTER TABLE geocode_cache ADD COLUMN version INTEGER NOT NULL DEFAULT 1;")

        # Validate & clean geocode_cache consistency (lang normalization, tier/version non-null, purge invalid GPS placeholders)
        cur.execute(
            """
            DELETE FROM geocode_cache
            WHERE TRIM(COALESCE(location_name, '')) = ''
               OR UPPER(TRIM(location_name)) LIKE 'GPS %'
               OR LOWER(TRIM(location_name)) IN ('ไม่ระบุสถานที่', 'unknown location', 'unknown')
            """
        )
        geo_rows = cur.execute("SELECT rowid, lat_key, lon_key, lang, tier, version FROM geocode_cache").fetchall()
        for gr in geo_rows:
            norm_lang = self._normalize_geocode_lang(gr["lang"])
            norm_tier = str(gr["tier"] or "standard").strip().lower() or "standard"
            try:
                norm_ver = max(1, int(gr["version"] or 1))
            except (TypeError, ValueError):
                norm_ver = 1
            if norm_lang != gr["lang"] or norm_tier != gr["tier"] or norm_ver != gr["version"]:
                # Avoid PK collision if normalized lang already exists
                conflict = cur.execute(
                    "SELECT 1 FROM geocode_cache WHERE lat_key = ? AND lon_key = ? AND lang = ? AND rowid != ?",
                    (gr["lat_key"], gr["lon_key"], norm_lang, gr["rowid"]),
                ).fetchone()
                if conflict:
                    cur.execute("DELETE FROM geocode_cache WHERE rowid = ?", (gr["rowid"],))
                else:
                    cur.execute(
                        "UPDATE geocode_cache SET lang = ?, tier = ?, version = ? WHERE rowid = ?",
                        (norm_lang, norm_tier, norm_ver, gr["rowid"]),
                    )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        # Safe schema migration for existing cache.db files (backfill base + v1.8.x columns)
        existing_cols = {
            row[1]
            for row in cur.execute("PRAGMA table_info(photo_cache)").fetchall()
        }
        for col, col_type in (
            ("captured_at", "TEXT"),
            ("timestamp_source", "TEXT"),
            ("width", "INTEGER DEFAULT 0"),
            ("height", "INTEGER DEFAULT 0"),
            ("blur_done", "INTEGER DEFAULT 0"),
            ("laplacian_var", "REAL"),
            ("face_laplacian_var", "REAL"),
            ("effective_sharpness", "REAL"),
            ("faces_detected", "INTEGER DEFAULT 0"),
            ("eyes_closed", "INTEGER DEFAULT 0"),
            ("eye_blink_score", "REAL"),
            ("phash", "TEXT"),
            ("siglip_embedding", "BLOB"),
            ("embedding_dim", "INTEGER"),
            ("embedding_model", "TEXT"),
            ("musiq_score", "REAL"),
            ("quality_score", "REAL"),
            ("exposure_score", "REAL"),
            ("contrast_score", "REAL"),
            ("category", "TEXT"),
            ("reject_reason", "TEXT"),
            ("destination_path", "TEXT"),
            ("center_sharpness", "REAL"),
            ("border_sharpness", "REAL"),
            ("motion_ratio", "REAL"),
            ("bokeh_score", "REAL"),
            ("border_flat_ratio", "REAL"),
            ("border_white_ratio", "REAL"),
            ("border_std", "REAL"),
            ("edge_sharpness", "REAL"),
            ("has_bokeh_subject", "INTEGER"),
            ("night_bokeh_orbs", "INTEGER"),
            ("is_landscape_scene", "INTEGER"),
            ("max_patch_lap", "REAL"),
            ("subject_zone_source", "TEXT"),
            ("blur_type", "TEXT"),
            ("gps_lat", "REAL"),
            ("gps_lon", "REAL"),
            ("location_name", "TEXT"),
            ("person_labels", "TEXT"),
            ("smile_score", "REAL"),
            ("is_smiling_squint", "INTEGER"),
            ("face_embeddings", "TEXT"),
            ("face_embedding_tier", "TEXT"),
            ("face_embedding_version", "INTEGER"),
            ("dup_group_id", "INTEGER"),
            ("duplicate_of", "TEXT"),
            ("set_id", "INTEGER"),
            ("set_rank", "INTEGER"),
        ):
            if col not in existing_cols:
                cur.execute(f"ALTER TABLE photo_cache ADD COLUMN {col} {col_type};")

        # Validate existing face_embeddings consistency (uniform finite vectors + tier/version backfill)
        fe_rows = cur.execute(
            """
            SELECT rowid, face_embeddings, face_embedding_tier, face_embedding_version
            FROM photo_cache
            WHERE face_embeddings IS NOT NULL AND TRIM(face_embeddings) != ''
            """
        ).fetchall()
        for fr in fe_rows:
            cleaned_vecs = self._validate_face_embeddings_payload(fr["face_embeddings"])
            if cleaned_vecs is None:
                cur.execute(
                    "UPDATE photo_cache SET face_embeddings = NULL, face_embedding_tier = NULL, face_embedding_version = NULL WHERE rowid = ?",
                    (fr["rowid"],),
                )
                continue
            dim = len(cleaned_vecs[0])
            default_tier = "sface_or_mp_128d" if dim == 128 else f"emb_{dim}d"
            tier_val = str(fr["face_embedding_tier"] or "").strip() or default_tier
            try:
                ver_val = max(1, int(fr["face_embedding_version"] or 1))
            except (TypeError, ValueError):
                ver_val = 1
            if fr["face_embedding_tier"] != tier_val or fr["face_embedding_version"] != ver_val:
                cur.execute(
                    "UPDATE photo_cache SET face_embedding_tier = ?, face_embedding_version = ? WHERE rowid = ?",
                    (tier_val, ver_val, fr["rowid"]),
                )

    @staticmethod
    def _validate_face_embeddings_payload(raw_or_list: object) -> Optional[list[list[float]]]:
        """Validate face embedding vectors are non-empty, uniform-dimension, finite float lists."""
        try:
            parsed = json.loads(raw_or_list) if isinstance(raw_or_list, str) else raw_or_list
            if not isinstance(parsed, list) or not parsed:
                return None
            out: list[list[float]] = []
            expected_dim: Optional[int] = None
            for vec in parsed:
                if not isinstance(vec, list) or not vec:
                    return None
                fvec = [float(x) for x in vec]
                if not all(math.isfinite(x) for x in fvec):
                    return None
                if expected_dim is None:
                    expected_dim = len(fvec)
                elif len(fvec) != expected_dim:
                    return None
                out.append(fvec)
            return out
        except Exception:
            return None

    def save_face_embeddings(
        self,
        input_dir: Path | str,
        image_path: Path | str,
        embeddings: list[list[float]],
        tier: str = "mediapipe_128d",
        version: int = 1,
    ) -> None:
        """Persist extracted 128D/512D face embedding vectors with tier & version metadata."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(image_path)
        cleaned = self._validate_face_embeddings_payload(embeddings)
        if cleaned is None:
            return
        payload = json.dumps([[round(float(x), 5) for x in vec] for vec in cleaned])
        tier_clean = str(tier or "mediapipe_128d").strip() or "mediapipe_128d"
        ver_clean = max(1, int(version or 1))
        with self._lock:
            self._conn.execute(
                """
                UPDATE photo_cache
                SET face_embeddings = ?, face_embedding_tier = ?, face_embedding_version = ?, updated_at = ?
                WHERE input_dir = ? AND file_path = ?
                """,
                (payload, tier_clean, ver_clean, _now_iso(), in_key, file_key),
            )
            self._conn.commit()

    def get_face_embeddings(
        self,
        input_dir: Path | str,
        image_path: Path | str,
        expected_tier: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> Optional[list[list[float]]]:
        """Load cached face embedding vectors if valid and consistent with tier/version."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(image_path)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT face_embeddings, face_embedding_tier, face_embedding_version
                FROM photo_cache
                WHERE input_dir = ? AND file_path = ?
                """,
                (in_key, file_key),
            ).fetchone()
        if not row:
            return None
        if expected_tier is not None:
            row_tier = str(row["face_embedding_tier"] or "").strip()
            if row_tier and row_tier != str(expected_tier).strip():
                return None
        if expected_version is not None:
            row_ver = int(row["face_embedding_version"] or 1)
            if row_ver != int(expected_version):
                return None
        raw = row["face_embeddings"] if isinstance(row, sqlite3.Row) else row[0]
        if not raw:
            return None
        return self._validate_face_embeddings_payload(raw)

    def is_closed(self) -> bool:
        return bool(getattr(self, "_closed", False))

    def close(self) -> None:
        """Flush and close the SQLite connection cleanly."""
        with self._lock:
            self._closed = True
            try:
                self._conn.commit()
                self._conn.close()
            except Exception:
                pass

    def flush(self) -> None:
        """Force commit and WAL checkpoint so state is durable if app exits."""
        with self._lock:
            try:
                self._conn.commit()
                self._conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except Exception:
                pass

    def __enter__(self) -> "CacheManager":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Persistent App & AI Secretary Personalization Settings
    # ------------------------------------------------------------------
    def get_app_setting(self, key: str, default: str = "") -> str:
        """Retrieve a persistent setting from SQLite app_settings."""
        clean_key = str(key or "").strip()
        if not clean_key:
            return default
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                (clean_key,),
            ).fetchone()
            return str(row["value"]) if row is not None and row["value"] is not None else default

    def set_app_setting(self, key: str, value: Optional[str]) -> None:
        """Upsert or delete (when value is None or empty) a persistent setting in SQLite app_settings."""
        clean_key = str(key or "").strip()
        if not clean_key:
            return
        now = _now_iso()
        with self._lock:
            if value is None or value == "":
                self._conn.execute("DELETE FROM app_settings WHERE key = ?", (clean_key,))
            else:
                self._conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (clean_key, str(value), now),
                )
            self._conn.commit()

    def get_secretary_profile(self) -> dict[str, str]:
        """Return persistent AI Secretary custom name and custom avatar data URL."""
        return {
            "name": self.get_app_setting("secretary_custom_name", ""),
            "avatar": self.get_app_setting("secretary_avatar_data_url", ""),
        }

    def save_secretary_profile(
        self,
        name: Optional[str] = None,
        avatar: Optional[str] = None,
        reset_name: bool = False,
        reset_avatar: bool = False,
    ) -> dict[str, str]:
        """Persist AI Secretary personalization (name and/or custom avatar data URL) to cache.db."""
        if reset_name:
            self.set_app_setting("secretary_custom_name", "")
        elif name is not None:
            self.set_app_setting("secretary_custom_name", str(name).strip()[:28])

        if reset_avatar:
            self.set_app_setting("secretary_avatar_data_url", "")
        elif avatar is not None:
            self.set_app_setting("secretary_avatar_data_url", str(avatar).strip())

        return self.get_secretary_profile()

    # ------------------------------------------------------------------
    # Per-Photo Cache Operations
    # ------------------------------------------------------------------
    def get_cached_photo_row(
        self,
        input_dir: Path | str,
        file_path: Path | str,
        file_size: int,
        mtime_ns: int,
    ) -> Optional[dict]:
        """Return cached row dict if (input_dir, file_path, file_size, mtime_ns) match."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(file_path)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM photo_cache
                WHERE input_dir = ? AND file_path = ?
                """,
                (in_key, file_key),
            ).fetchone()
            if row is None:
                return None
            if int(row["file_size"]) != int(file_size) or int(row["mtime_ns"]) != int(mtime_ns):
                return None
            return dict(row)

    def upsert_scan_metadata(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Save/refresh scanned EXIF metadata; resets stale analysis if size/mtime changed."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()

        with self._lock:
            existing = self._conn.execute(
                "SELECT file_size, mtime_ns FROM photo_cache WHERE input_dir = ? AND file_path = ?",
                (in_key, file_key),
            ).fetchone()

            if existing is not None and (
                int(existing["file_size"]) != int(record.file_size)
                or int(existing["mtime_ns"]) != int(record.mtime_ns)
            ):
                # File changed on disk -> drop stale analysis row
                self._conn.execute(
                    "DELETE FROM photo_cache WHERE input_dir = ? AND file_path = ?",
                    (in_key, file_key),
                )

            self._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    captured_at, timestamp_source, width, height,
                    gps_lat, gps_lon, location_name, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir, file_path) DO UPDATE SET
                    captured_at = excluded.captured_at,
                    timestamp_source = excluded.timestamp_source,
                    width = excluded.width,
                    height = excluded.height,
                    gps_lat = COALESCE(excluded.gps_lat, photo_cache.gps_lat),
                    gps_lon = COALESCE(excluded.gps_lon, photo_cache.gps_lon),
                    location_name = CASE WHEN excluded.location_name != '' THEN excluded.location_name ELSE photo_cache.location_name END,
                    updated_at = excluded.updated_at
                """,
                (
                    in_key,
                    file_key,
                    int(record.file_size),
                    int(record.mtime_ns),
                    record.captured_at.isoformat(),
                    record.timestamp_source,
                    int(record.width),
                    int(record.height),
                    float(record.gps_lat) if getattr(record, "gps_lat", None) is not None else None,
                    float(record.gps_lon) if getattr(record, "gps_lon", None) is not None else None,
                    str(getattr(record, "location_name", "") or ""),
                    now,
                ),
            )
            self._conn.commit()

    def save_blur_result(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Immediately persist blur & eye detection results for a photo."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()

        raw_has_subj = getattr(record, "has_bokeh_subject", None)
        raw_night_orbs = getattr(record, "night_bokeh_orbs", None)
        raw_landscape = bool(getattr(record, "is_landscape_scene", False))

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    captured_at, timestamp_source, width, height,
                    blur_done, laplacian_var, face_laplacian_var, effective_sharpness,
                    faces_detected, eyes_closed, eye_blink_score,
                    category, reject_reason, updated_at,
                    center_sharpness, border_sharpness, motion_ratio, bokeh_score,
                    border_flat_ratio, border_white_ratio, border_std,
                    edge_sharpness, has_bokeh_subject, night_bokeh_orbs, is_landscape_scene,
                    max_patch_lap, subject_zone_source, blur_type,
                    smile_score, is_smiling_squint,
                    gps_lat, gps_lon, location_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir, file_path) DO UPDATE SET
                    file_size = excluded.file_size,
                    mtime_ns = excluded.mtime_ns,
                    blur_done = 1,
                    laplacian_var = excluded.laplacian_var,
                    face_laplacian_var = excluded.face_laplacian_var,
                    effective_sharpness = excluded.effective_sharpness,
                    faces_detected = excluded.faces_detected,
                    eyes_closed = excluded.eyes_closed,
                    eye_blink_score = excluded.eye_blink_score,
                    category = CASE
                        WHEN excluded.category != '' THEN excluded.category
                        WHEN photo_cache.category = ? THEN ''
                        ELSE photo_cache.category
                    END,
                    reject_reason = excluded.reject_reason,
                    updated_at = excluded.updated_at,
                    center_sharpness = excluded.center_sharpness,
                    border_sharpness = excluded.border_sharpness,
                    motion_ratio = excluded.motion_ratio,
                    bokeh_score = excluded.bokeh_score,
                    border_flat_ratio = excluded.border_flat_ratio,
                    border_white_ratio = excluded.border_white_ratio,
                    border_std = excluded.border_std,
                    edge_sharpness = excluded.edge_sharpness,
                    has_bokeh_subject = excluded.has_bokeh_subject,
                    night_bokeh_orbs = excluded.night_bokeh_orbs,
                    is_landscape_scene = excluded.is_landscape_scene,
                    max_patch_lap = excluded.max_patch_lap,
                    subject_zone_source = excluded.subject_zone_source,
                    blur_type = excluded.blur_type,
                    smile_score = excluded.smile_score,
                    is_smiling_squint = excluded.is_smiling_squint,
                    gps_lat = COALESCE(excluded.gps_lat, photo_cache.gps_lat),
                    gps_lon = COALESCE(excluded.gps_lon, photo_cache.gps_lon),
                    location_name = CASE WHEN COALESCE(excluded.location_name, '') != '' THEN excluded.location_name ELSE photo_cache.location_name END
                """,
                (
                    in_key,
                    file_key,
                    int(record.file_size),
                    int(record.mtime_ns),
                    record.captured_at.isoformat(),
                    record.timestamp_source,
                    int(record.width),
                    int(record.height),
                    float(record.laplacian_var),
                    float(record.face_laplacian_var) if record.face_laplacian_var is not None else None,
                    float(record.effective_sharpness),
                    int(record.faces_detected),
                    1 if record.eyes_closed else 0,
                    float(record.eye_blink_score) if record.eye_blink_score is not None else None,
                    record.category or "",
                    record.reject_reason or "",
                    now,
                    float(getattr(record, "center_sharpness", 0.0) or 0.0),
                    float(getattr(record, "border_sharpness", 0.0) or 0.0),
                    float(getattr(record, "motion_ratio", 0.0) or 0.0),
                    float(getattr(record, "bokeh_score", 0.0) or 0.0),
                    float(getattr(record, "border_flat_ratio", 0.0) or 0.0),
                    float(getattr(record, "border_white_ratio", 0.0) or 0.0),
                    float(getattr(record, "border_std", 25.0) or 0.0),
                    float(getattr(record, "edge_sharpness", 0.0) or 0.0),
                    (1 if raw_has_subj else 0) if raw_has_subj is not None else None,
                    (1 if raw_night_orbs else 0) if raw_night_orbs is not None else None,
                    1 if raw_landscape else 0,
                    float(getattr(record, "max_patch_lap", 0.0) or 0.0),
                    str(getattr(record, "subject_zone_source", "center_box") or "center_box"),
                    str(getattr(record, "blur_type", "sharp") or "sharp"),
                    float(record.smile_score) if getattr(record, "smile_score", None) is not None else None,
                    1 if getattr(record, "is_smiling_squint", False) else 0,
                    float(record.gps_lat) if getattr(record, "gps_lat", None) is not None else None,
                    float(record.gps_lon) if getattr(record, "gps_lon", None) is not None else None,
                    str(getattr(record, "location_name", "") or ""),
                    config.FOLDER_BLURRY_OR_CLOSED_EYES,
                ),
            )
            self._conn.commit()

    def save_phash(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Immediately persist perceptual hash (pHash) for a photo."""
        if not record.phash:
            return
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    captured_at, timestamp_source, width, height,
                    phash, category, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir, file_path) DO UPDATE SET
                    phash = excluded.phash,
                    category = CASE
                        WHEN excluded.category != '' THEN excluded.category
                        ELSE photo_cache.category
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    in_key,
                    file_key,
                    int(record.file_size),
                    int(record.mtime_ns),
                    record.captured_at.isoformat(),
                    record.timestamp_source,
                    int(record.width),
                    int(record.height),
                    record.phash,
                    record.category or "",
                    now,
                ),
            )
            self._conn.commit()

    def save_embedding(
        self,
        input_dir: Path | str,
        record: PhotoRecord,
        embedding: np.ndarray,
        model_name: str,
    ) -> None:
        """Immediately persist a float32 SigLIP vector embedding BLOB for a photo."""
        vec = np.asarray(embedding, dtype=np.float32).ravel()
        blob = vec.tobytes()
        dim = int(vec.shape[0])
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    captured_at, timestamp_source, width, height,
                    siglip_embedding, embedding_dim, embedding_model, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir, file_path) DO UPDATE SET
                    siglip_embedding = excluded.siglip_embedding,
                    embedding_dim = excluded.embedding_dim,
                    embedding_model = excluded.embedding_model,
                    updated_at = excluded.updated_at
                """,
                (
                    in_key,
                    file_key,
                    int(record.file_size),
                    int(record.mtime_ns),
                    record.captured_at.isoformat(),
                    record.timestamp_source,
                    int(record.width),
                    int(record.height),
                    sqlite3.Binary(blob),
                    dim,
                    model_name,
                    now,
                ),
            )
            self._conn.commit()

    def get_embedding(
        self,
        input_dir: Path | str,
        record: PhotoRecord,
        model_name: str,
    ) -> Optional[np.ndarray]:
        """Retrieve a valid cached float32 SigLIP embedding if present and matching fingerprint."""
        row = self.get_cached_photo_row(input_dir, record.path, record.file_size, record.mtime_ns)
        if row is None:
            return None
        blob = row.get("siglip_embedding")
        dim = row.get("embedding_dim")
        cached_model = row.get("embedding_model")
        if blob is None or not dim or cached_model != model_name:
            return None
        vec = np.frombuffer(blob, dtype=np.float32).copy()
        if vec.shape[0] != int(dim):
            return None
        return vec

    def save_duplicate_status(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Persist duplicate classification status (3_Duplicates + dup group metadata)."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()
        new_category = config.FOLDER_DUPLICATES if record.is_duplicate else ""
        dup_gid = int(record.dup_group_id) if record.dup_group_id is not None else None
        dup_of = str(record.duplicate_of) if getattr(record, "duplicate_of", None) else ""

        with self._lock:
            self._conn.execute(
                """
                UPDATE photo_cache
                SET category = CASE
                        WHEN ? != '' THEN ?
                        WHEN category = ? THEN ''
                        ELSE category
                    END,
                    dup_group_id = ?,
                    duplicate_of = ?,
                    updated_at = ?
                WHERE input_dir = ? AND file_path = ?
                """,
                (
                    new_category,
                    new_category,
                    config.FOLDER_DUPLICATES,
                    dup_gid if record.is_duplicate or dup_gid is not None else None,
                    dup_of if record.is_duplicate else "",
                    now,
                    in_key,
                    file_key,
                ),
            )
            self._conn.commit()

    def save_set_assignments(self, input_dir: Path | str, records: list[PhotoRecord]) -> None:
        """Persist Stage 3 Best/Set category, set_id, and set_rank in one transaction."""
        if not records:
            return
        in_key = normalize_path_key(input_dir)
        now = _now_iso()
        rows: list[tuple] = []
        for rec in records:
            rows.append((
                str(rec.category or ""),
                int(rec.set_id) if rec.set_id is not None else None,
                int(getattr(rec, "set_rank", 0) or 0),
                int(rec.dup_group_id) if rec.dup_group_id is not None else None,
                now,
                in_key,
                normalize_path_key(rec.path),
            ))
        with self._lock:
            if getattr(self, "_closed", False):
                return
            self._conn.executemany(
                """
                UPDATE photo_cache
                SET category = CASE WHEN ? != '' THEN ? ELSE category END,
                    set_id = COALESCE(?, set_id),
                    set_rank = CASE WHEN ? > 0 THEN ? ELSE set_rank END,
                    dup_group_id = COALESCE(?, dup_group_id),
                    updated_at = ?
                WHERE input_dir = ? AND file_path = ?
                """,
                [(c, c, sid, srk, srk, dgid, nw, ik, fk) for (c, sid, srk, dgid, nw, ik, fk) in rows],
            )
            self._conn.commit()

    def list_cached_photos_for_dir(self, input_dir: Path | str) -> list[dict]:
        """Return all cached photo_cache rows for a given input folder."""
        if not input_dir:
            return []
        in_key = normalize_path_key(input_dir)
        with self._lock:
            if getattr(self, "_closed", False):
                return []
            rows = self._conn.execute(
                "SELECT * FROM photo_cache WHERE input_dir = ? ORDER BY captured_at ASC, file_path ASC",
                (in_key,),
            ).fetchall()
        return [dict(r) for r in rows]

    def hydrate_cached_measurements(
        self,
        input_dir: Path | str,
        record: PhotoRecord,
    ) -> Optional[dict]:
        """Load cached blur/sharpness/category fields onto record if valid in SQLite.

        Returns the cached row dict (or None if missing/stale).
        """
        if record.file_size <= 0:
            return None
        row = self.get_cached_photo_row(input_dir, record.path, record.file_size, record.mtime_ns)
        if row is None:
            return None

        if int(row.get("blur_done") or 0) == 1:
            record.laplacian_var = float(row.get("laplacian_var") or 0.0)
            face_lap = row.get("face_laplacian_var")
            record.face_laplacian_var = float(face_lap) if face_lap is not None else None
            record.effective_sharpness = float(row.get("effective_sharpness") or record.laplacian_var)
            record.faces_detected = int(row.get("faces_detected") or 0)
            record.eyes_closed = bool(row.get("eyes_closed") or 0)
            blink = row.get("eye_blink_score")
            record.eye_blink_score = float(blink) if blink is not None else None
            smile = row.get("smile_score")
            record.smile_score = float(smile) if smile is not None else None
            record.is_smiling_squint = bool(row.get("is_smiling_squint") or 0)
            _load_blur_extras(record, row)
            record.blur_cached = True

        if row.get("phash"):
            record.phash = str(row["phash"])
            record.phash_cached = True

        if row.get("musiq_score") is not None:
            record.musiq_score = float(row["musiq_score"])
            record.musiq_cached = True

        cached_cat = str(row.get("category") or "")
        if cached_cat:
            record.category = cached_cat
            if cached_cat == config.FOLDER_BLURRY_OR_CLOSED_EYES:
                record.is_blurry_or_closed_eyes = True
            elif cached_cat == config.FOLDER_DUPLICATES:
                record.is_duplicate = True
        if row.get("reject_reason"):
            record.reject_reason = str(row["reject_reason"])
        return row

    def get_musiq_score(self, input_dir: Path | str, record: PhotoRecord) -> Optional[float]:
        """Retrieve a valid cached MUSIQ quality score if file fingerprint matches."""
        if record.file_size <= 0:
            return None
        row = self.get_cached_photo_row(input_dir, record.path, record.file_size, record.mtime_ns)
        if row is None or row.get("musiq_score") is None:
            return None
        return float(row["musiq_score"])

    def save_musiq_score(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Immediately persist a computed MUSIQ quality score for a photo."""
        if record.musiq_score is None:
            return
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO photo_cache (
                    input_dir, file_path, file_size, mtime_ns,
                    captured_at, timestamp_source, width, height,
                    musiq_score, quality_score, exposure_score, contrast_score, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir, file_path) DO UPDATE SET
                    musiq_score = excluded.musiq_score,
                    quality_score = excluded.quality_score,
                    exposure_score = excluded.exposure_score,
                    contrast_score = excluded.contrast_score,
                    updated_at = excluded.updated_at
                """,
                (
                    in_key,
                    file_key,
                    int(record.file_size),
                    int(record.mtime_ns),
                    record.captured_at.isoformat(),
                    record.timestamp_source,
                    int(record.width),
                    int(record.height),
                    float(record.musiq_score),
                    float(record.quality_score),
                    float(record.exposure_score),
                    float(record.contrast_score),
                    now,
                ),
            )
            self._conn.commit()

    def save_final_classification(self, input_dir: Path | str, record: PhotoRecord) -> None:
        """Persist final quality score, MUSIQ score, category, and destination path for a photo."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(record.path)
        now = _now_iso()
        dest_str = str(record.destination_path) if record.destination_path else None

        with self._lock:
            self._conn.execute(
                """
                UPDATE photo_cache
                SET musiq_score = COALESCE(?, musiq_score),
                    quality_score = ?,
                    exposure_score = ?,
                    contrast_score = ?,
                    category = ?,
                    reject_reason = ?,
                    destination_path = COALESCE(?, destination_path),
                    updated_at = ?
                WHERE input_dir = ? AND file_path = ?
                """,
                (
                    float(record.musiq_score) if record.musiq_score is not None else None,
                    float(record.quality_score),
                    float(record.exposure_score),
                    float(record.contrast_score),
                    record.category or "",
                    record.reject_reason or "",
                    dest_str,
                    now,
                    in_key,
                    file_key,
                ),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Job Checkpoints & Resume Summary
    # ------------------------------------------------------------------
    def update_checkpoint(
        self,
        input_dir: Path | str,
        output_dir: Path | str,
        blur_threshold: float,
        mode: str,
        status: str,
        last_stage: str,
        total_files: int,
        processed_files: int,
    ) -> None:
        """Upsert the job-level checkpoint state and commit immediately."""
        in_key = normalize_path_key(input_dir)
        out_str = str(Path(output_dir).resolve()) if output_dir else ""
        now = _now_iso()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_checkpoints (
                    input_dir, output_dir, blur_threshold, mode,
                    status, last_stage, total_files, processed_files, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(input_dir) DO UPDATE SET
                    output_dir = excluded.output_dir,
                    blur_threshold = excluded.blur_threshold,
                    mode = excluded.mode,
                    status = excluded.status,
                    last_stage = excluded.last_stage,
                    total_files = excluded.total_files,
                    processed_files = excluded.processed_files,
                    updated_at = excluded.updated_at
                """,
                (
                    in_key,
                    out_str,
                    float(blur_threshold),
                    mode,
                    status,
                    last_stage,
                    int(total_files),
                    int(processed_files),
                    now,
                ),
            )
            self._conn.commit()

    def get_resume_summary(self, input_dir: Path | str) -> ResumeSummary:
        """Inspect cached progress & job checkpoint for the given input directory."""
        if not input_dir:
            return ResumeSummary()
        try:
            in_key = normalize_path_key(input_dir)
        except Exception:
            return ResumeSummary()

        with self._lock:
            counts = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cached,
                    SUM(CASE WHEN blur_done = 1 THEN 1 ELSE 0 END) AS blur_done,
                    SUM(CASE WHEN phash IS NOT NULL AND phash != '' THEN 1 ELSE 0 END) AS phash_done,
                    SUM(CASE WHEN siglip_embedding IS NOT NULL THEN 1 ELSE 0 END) AS emb_done,
                    SUM(CASE WHEN destination_path IS NOT NULL AND destination_path != '' THEN 1 ELSE 0 END) AS org_done
                FROM photo_cache
                WHERE input_dir = ?
                """,
                (in_key,),
            ).fetchone()

            cp = self._conn.execute(
                "SELECT * FROM job_checkpoints WHERE input_dir = ?",
                (in_key,),
            ).fetchone()

        total_cached = int(counts["total_cached"] or 0) if counts else 0
        blur_done = int(counts["blur_done"] or 0) if counts else 0
        phash_done = int(counts["phash_done"] or 0) if counts else 0
        emb_done = int(counts["emb_done"] or 0) if counts else 0
        org_done = int(counts["org_done"] or 0) if counts else 0

        status = str(cp["status"]) if cp else ("paused" if total_cached > 0 else "none")
        last_stage = str(cp["last_stage"] or "") if cp else ""
        total_files = int(cp["total_files"] or total_cached) if cp else total_cached
        output_dir = str(cp["output_dir"] or "") if cp else ""
        updated_at = str(cp["updated_at"] or "") if cp else ""

        has_cache = total_cached > 0 or (cp is not None)
        is_unfinished = has_cache and status in ("running", "paused", "stopped")

        return ResumeSummary(
            has_cache=has_cache,
            is_unfinished=is_unfinished,
            cached_count=max(blur_done, total_cached),
            blur_done_count=blur_done,
            phash_done_count=phash_done,
            embedding_done_count=emb_done,
            organized_count=org_done,
            total_files=total_files,
            status=status,
            last_stage=last_stage,
            output_dir=output_dir,
            updated_at=updated_at,
        )

    def get_latest_unfinished_checkpoint(self) -> Optional[dict]:
        """Return the most recent interrupted (running/paused/stopped) job checkpoint, if any."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM job_checkpoints
                WHERE status IN ('running', 'paused', 'stopped')
                ORDER BY updated_at DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            in_dir = str(row["input_dir"] or "")
            if not in_dir or not Path(in_dir).exists():
                return None
            summary = self.get_resume_summary(in_dir)
            if not summary.is_unfinished:
                return None
            return {
                "input_dir": in_dir,
                "output_dir": str(row["output_dir"] or ""),
                "blur_threshold": float(row["blur_threshold"] or config.DEFAULT_BLUR_THRESHOLD),
                "mode": str(row["mode"] or config.DEFAULT_FILE_MODE),
                "status": summary.status,
                "last_stage": summary.last_stage,
                "total_files": summary.total_files,
                "processed_files": int(row["processed_files"] or summary.cached_count),
                "cached_count": summary.cached_count,
                "updated_at": summary.updated_at,
                "is_unfinished": True,
            }

    def dismiss_checkpoint(self, input_dir: Path | str) -> int:
        """Mark an unfinished checkpoint as dismissed/completed so it won't prompt again."""
        if not input_dir:
            return 0
        try:
            in_key = normalize_path_key(input_dir)
        except Exception:
            return 0
        with self._lock:
            cur = self._conn.execute(
                "UPDATE job_checkpoints SET status = 'dismissed', updated_at = ? WHERE input_dir = ?",
                (_now_iso(), in_key),
            )
            self._conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------------
    # Feature Wishlist (AI Secretary 2-Way Guide Case 3)
    # ------------------------------------------------------------------
    def add_wishlist_item(self, query: str, lang: str = "th") -> dict:
        """Save an unimplemented feature request to the local SQLite wishlist."""
        q_clean = (query or "").strip()
        if not q_clean:
            raise ValueError("Wishlist query cannot be empty")
        now = _now_iso()
        lang_clean = (lang or "th").strip().lower()[:8]
        with self._lock:
            # Avoid exact duplicate consecutive entries
            existing = self._conn.execute(
                "SELECT id, query, lang, created_at FROM feature_wishlist WHERE LOWER(TRIM(query)) = LOWER(?) ORDER BY id DESC LIMIT 1",
                (q_clean,),
            ).fetchone()
            if existing is not None:
                return dict(existing)
            cur = self._conn.execute(
                "INSERT INTO feature_wishlist (query, lang, created_at) VALUES (?, ?, ?)",
                (q_clean, lang_clean, now),
            )
            self._conn.commit()
            return {
                "id": int(cur.lastrowid),
                "query": q_clean,
                "lang": lang_clean,
                "created_at": now,
            }

    def list_wishlist_items(self, limit: int = 100) -> list[dict]:
        """Return saved feature wishlist items, newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, query, lang, created_at FROM feature_wishlist ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_wishlist_item(self, item_id: int) -> int:
        """Delete a single feature wishlist item by ID."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM feature_wishlist WHERE id = ?", (int(item_id),))
            self._conn.commit()
            return cur.rowcount

    def clear_wishlist(self) -> int:
        """Clear all feature wishlist items."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM feature_wishlist")
            self._conn.commit()
            return cur.rowcount

    def clear_cache(self, input_dir: Optional[Path | str] = None) -> int:
        """Clear cached photos and checkpoints for a specific input_dir, or all if None.

        Returns the number of photo_cache rows deleted.
        """
        with self._lock:
            if input_dir is not None and str(input_dir).strip():
                in_key = normalize_path_key(input_dir)
                cur = self._conn.execute("DELETE FROM photo_cache WHERE input_dir = ?", (in_key,))
                deleted = cur.rowcount
                self._conn.execute("DELETE FROM job_checkpoints WHERE input_dir = ?", (in_key,))
            else:
                cur = self._conn.execute("DELETE FROM photo_cache")
                deleted = cur.rowcount
                self._conn.execute("DELETE FROM job_checkpoints")
            self._conn.commit()
            return int(deleted if deleted is not None and deleted >= 0 else 0)

    # ------------------------------------------------------------------
    # Scan Sessions & Per-File History / Search
    # ------------------------------------------------------------------
    def create_scan_session(
        self,
        input_folder: Path | str,
        output_folder: Path | str,
        tasks_run: str,
        mode: str,
        total_files: int = 0,
        status: str = "Running",
    ) -> int:
        """Create a new scan_sessions entry and return its session_id."""
        now = _now_iso()
        in_str = str(Path(input_folder).resolve()) if input_folder else ""
        out_str = str(Path(output_folder).resolve()) if output_folder else ""
        mode_display = "Move" if mode.strip().lower() == "move" else "Copy"

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO scan_sessions (
                    timestamp, input_folder, output_folder, tasks_run, mode,
                    total_files, best_count, set_count, duplicate_count, blurry_count,
                    status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?)
                """,
                (now, in_str, out_str, tasks_run, mode_display, int(total_files), status, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_scan_session(
        self,
        session_id: int,
        status: Optional[str] = None,
        total_files: Optional[int] = None,
        best_count: Optional[int] = None,
        set_count: Optional[int] = None,
        duplicate_count: Optional[int] = None,
        blurry_count: Optional[int] = None,
    ) -> None:
        """Update counts and status of an existing scan_sessions row."""
        now = _now_iso()
        updates: list[str] = ["updated_at = ?"]
        params: list[object] = [now]

        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if total_files is not None:
            updates.append("total_files = ?")
            params.append(int(total_files))
        if best_count is not None:
            updates.append("best_count = ?")
            params.append(int(best_count))
        if set_count is not None:
            updates.append("set_count = ?")
            params.append(int(set_count))
        if duplicate_count is not None:
            updates.append("duplicate_count = ?")
            params.append(int(duplicate_count))
        if blurry_count is not None:
            updates.append("blurry_count = ?")
            params.append(int(blurry_count))

        params.append(int(session_id))
        with self._lock:
            self._conn.execute(
                f"UPDATE scan_sessions SET {', '.join(updates)} WHERE session_id = ?",
                tuple(params),
            )
            self._conn.commit()

    def upsert_session_files(
        self,
        session_id: int,
        records: list[PhotoRecord],
        default_category: str = "Passed",
    ) -> None:
        """Batch-upsert file results linked to session_id into scan_session_files."""
        if not records:
            return
        now = _now_iso()
        rows: list[tuple] = []
        for rec in records:
            orig_path = str(rec.path.resolve()) if rec.path else ""
            orig_name = rec.path.name if rec.path else ""
            dest_path = str(rec.destination_path) if rec.destination_path else ""
            cat = rec.category if rec.category else default_category
            blur_score = float(rec.effective_sharpness or rec.laplacian_var or 0.0)
            set_gid = int(rec.set_id) if rec.set_id is not None else None
            rows.append((int(session_id), orig_name, orig_path, dest_path, cat, blur_score, set_gid, now))

        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO scan_session_files (
                    session_id, original_filename, original_path, destination_path,
                    category, blur_score, set_group_id, scanned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, original_path) DO UPDATE SET
                    original_filename = excluded.original_filename,
                    destination_path = CASE
                        WHEN excluded.destination_path != '' THEN excluded.destination_path
                        ELSE scan_session_files.destination_path
                    END,
                    category = excluded.category,
                    blur_score = CASE
                        WHEN excluded.blur_score > 0 THEN excluded.blur_score
                        ELSE scan_session_files.blur_score
                    END,
                    set_group_id = COALESCE(excluded.set_group_id, scan_session_files.set_group_id),
                    scanned_at = excluded.scanned_at
                """,
                rows,
            )
            self._conn.commit()

    def list_scan_sessions(self, search_query: str = "", limit: int = 200) -> list[ScanSession]:
        """Return historical scan sessions ordered newest first, optionally filtered by query."""
        q = search_query.strip()
        with self._lock:
            if q:
                pattern = f"%{q}%"
                rows = self._conn.execute(
                    """
                    SELECT s.*
                    FROM scan_sessions s
                    WHERE s.input_folder LIKE ? COLLATE NOCASE
                       OR s.output_folder LIKE ? COLLATE NOCASE
                       OR s.tasks_run LIKE ? COLLATE NOCASE
                       OR EXISTS (
                           SELECT 1 FROM scan_session_files f
                           WHERE f.session_id = s.session_id
                             AND (
                                 f.original_filename LIKE ? COLLATE NOCASE
                                 OR f.original_path LIKE ? COLLATE NOCASE
                                 OR f.destination_path LIKE ? COLLATE NOCASE
                             )
                       )
                    ORDER BY s.session_id DESC
                    LIMIT ?
                    """,
                    (pattern, pattern, pattern, pattern, pattern, pattern, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM scan_sessions ORDER BY session_id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()

        return [
            ScanSession(
                session_id=int(r["session_id"]),
                timestamp=str(r["timestamp"]),
                input_folder=str(r["input_folder"]),
                output_folder=str(r["output_folder"]),
                tasks_run=str(r["tasks_run"]),
                mode=str(r["mode"]),
                total_files=int(r["total_files"] or 0),
                best_count=int(r["best_count"] or 0),
                set_count=int(r["set_count"] or 0),
                duplicate_count=int(r["duplicate_count"] or 0),
                blurry_count=int(r["blurry_count"] or 0),
                status=str(r["status"]),
                updated_at=str(r["updated_at"] or ""),
            )
            for r in rows
        ]

    def get_output_folder_history(self, limit: int = 50) -> list[str]:
        """Distinct Output folders used by previous scan sessions (most recent first)."""
        out: list[str] = []
        seen: set[str] = set()
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT output_folder FROM scan_sessions ORDER BY session_id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        except sqlite3.Error:
            return out
        for r in rows:
            od = str(r["output_folder"] or "").strip()
            if not od:
                continue
            key = os.path.normcase(od)
            if key not in seen:
                seen.add(key)
                out.append(od)
        return out

    def mark_outputs_finalized(
        self,
        output_folders: Optional[list[str]] = None,
        input_dir: Optional[Path | str] = None,
        file_paths: Optional[list[Path | str]] = None,
    ) -> int:
        """After 'finalize to source': delete finalized photo_cache rows for the active folder ONLY
        and mark its scan_session_files as 'Finalized' so nothing lingers or leaks into other folders.
        """
        folders = [str(f) for f in (output_folders or []) if f]
        updated = 0
        with self._lock:
            try:
                if folders:
                    # Include both raw and normalized folder strings for Windows case-insensitivity
                    folder_variants: list[str] = []
                    seen_f: set[str] = set()
                    for f in folders:
                        for v in (f, normalize_path_key(f)):
                            if v and v not in seen_f:
                                seen_f.add(v)
                                folder_variants.append(v)
                    ph = ",".join("?" for _ in folder_variants)
                    cur = self._conn.execute(
                        f"""
                        UPDATE scan_session_files
                        SET destination_path = '', category = 'Finalized'
                        WHERE category != 'Finalized'
                          AND session_id IN (
                              SELECT session_id FROM scan_sessions
                              WHERE output_folder IN ({ph}) OR LOWER(output_folder) IN ({ph})
                          )
                        """,
                        folder_variants + [v.lower() for v in folder_variants],
                    )
                    updated = cur.rowcount or 0

                # Delete photo_cache & checkpoint rows ONLY for the active finalized folder / files
                if input_dir is not None and str(input_dir).strip():
                    in_key = normalize_path_key(input_dir)
                    self._conn.execute(
                        "DELETE FROM photo_cache WHERE input_dir = ? OR LOWER(input_dir) = ?",
                        (in_key, in_key.lower()),
                    )
                    self._conn.execute(
                        "DELETE FROM job_checkpoints WHERE input_dir = ? OR LOWER(input_dir) = ?",
                        (in_key, in_key.lower()),
                    )
                if file_paths:
                    for fp in file_paths:
                        fk = normalize_path_key(fp)
                        self._conn.execute(
                            "DELETE FROM photo_cache WHERE file_path = ? OR LOWER(file_path) = ?",
                            (fk, fk.lower()),
                        )
                elif not input_dir and folders:
                    # Fallback when only output_folders were passed: delete matching destination_path rows only
                    for f in folders:
                        prefix = str(f).rstrip("\\/")
                        self._conn.execute(
                            "DELETE FROM photo_cache WHERE LOWER(COALESCE(destination_path, '')) LIKE ?",
                            (prefix.lower() + "%",),
                        )
                self._conn.commit()
            except sqlite3.Error:
                pass
        return updated

    def delete_scan_session(self, session_id: int) -> int:
        """Delete a single scan session and its per-file history rows."""
        with self._lock:
            self._conn.execute("DELETE FROM scan_session_files WHERE session_id = ?", (int(session_id),))
            cur = self._conn.execute("DELETE FROM scan_sessions WHERE session_id = ?", (int(session_id),))
            self._conn.commit()
            return int(cur.rowcount or 0)

    def clear_all_scan_sessions(self) -> int:
        """Delete all historical scan sessions and their per-file rows."""
        with self._lock:
            self._conn.execute("DELETE FROM scan_session_files")
            cur = self._conn.execute("DELETE FROM scan_sessions")
            self._conn.commit()
            return int(cur.rowcount or 0)

    def search_session_files(
        self,
        session_id: Optional[int] = None,
        search_query: str = "",
        category_filter: str = "ALL",
        limit: int = 1000,
    ) -> list[SessionFileRecord]:
        """Search per-file scan history by session, filename/folder query, and category."""
        clauses: list[str] = []
        params: list[object] = []

        if session_id is not None:
            clauses.append("f.session_id = ?")
            params.append(int(session_id))

        cat = (category_filter or "ALL").strip()
        if cat and cat.upper() != "ALL":
            clauses.append("f.category = ?")
            params.append(cat)

        q = search_query.strip()
        if q:
            pattern = f"%{q}%"
            clauses.append(
                "(f.original_filename LIKE ? COLLATE NOCASE "
                "OR f.original_path LIKE ? COLLATE NOCASE "
                "OR f.destination_path LIKE ? COLLATE NOCASE "
                "OR s.input_folder LIKE ? COLLATE NOCASE "
                "OR s.output_folder LIKE ? COLLATE NOCASE)"
            )
            params.extend([pattern, pattern, pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT f.*, s.input_folder AS session_input_folder
                FROM scan_session_files f
                JOIN scan_sessions s ON f.session_id = s.session_id
                {where_sql}
                ORDER BY f.session_id DESC, f.id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()

        return [
            SessionFileRecord(
                id=int(r["id"]),
                session_id=int(r["session_id"]),
                original_filename=str(r["original_filename"]),
                original_path=str(r["original_path"]),
                destination_path=str(r["destination_path"] or ""),
                category=str(r["category"]),
                blur_score=float(r["blur_score"] or 0.0),
                set_group_id=int(r["set_group_id"]) if r["set_group_id"] is not None else None,
                scanned_at=str(r["scanned_at"]),
                input_folder=str(r["session_input_folder"] or ""),
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Trash Table Helpers (used by core/trash_manager.py)
    # ------------------------------------------------------------------
    def insert_trash_item(
        self,
        original_filename: str,
        original_path: str,
        trash_path: str,
        category: str,
        file_size: int,
        trashed_at: str,
        expires_at: str,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO trash_items (
                    original_filename, original_path, trash_path,
                    category, file_size, trashed_at, expires_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'trashed')
                """,
                (
                    original_filename,
                    original_path,
                    trash_path,
                    category,
                    int(file_size),
                    trashed_at,
                    expires_at,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_active_trash_rows(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM trash_items WHERE status = 'trashed' ORDER BY trashed_at DESC, trash_id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_trash_rows_by_ids(self, trash_ids: list[int]) -> list[dict]:
        if not trash_ids:
            return []
        placeholders = ",".join("?" for _ in trash_ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM trash_items WHERE status = 'trashed' AND trash_id IN ({placeholders})",
                tuple(int(i) for i in trash_ids),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_trash_item_status(self, trash_id: int, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE trash_items SET status = ? WHERE trash_id = ?",
                (status, int(trash_id)),
            )
            self._conn.commit()

    def mark_file_removed(self, original_path: Path | str, new_category: str) -> None:
        """Remove stale photo_cache entry and mark scan_session_files row as Trashed/Deleted."""
        norm_key = normalize_path_key(original_path)
        resolved_str = str(Path(original_path).resolve())
        with self._lock:
            self._conn.execute("DELETE FROM photo_cache WHERE file_path = ?", (norm_key,))
            self._conn.execute(
                """
                UPDATE scan_session_files
                SET category = ?
                WHERE original_path = ? COLLATE NOCASE
                """,
                (new_category, resolved_str),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Geocode Cache & Extended Metadata / Cross-Folder AI Search (v1.8.0.88)
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_geocode_lang(lang: str = "th") -> str:
        code = str(lang or "th").strip().lower().split("-")[0].split("_")[0]
        return code or "th"

    def get_cached_geocode(
        self,
        lat: float,
        lon: float,
        lang: str = "th",
        expected_tier: Optional[str] = None,
        min_version: int = 1,
    ) -> Optional[str]:
        """Look up a cached reverse-geocoded location name (rounded to ~110m grid, keyed by language/tier/version)."""
        lat_k = f"{float(lat):.3f}"
        lon_k = f"{float(lon):.3f}"
        lang_k = self._normalize_geocode_lang(lang)
        with self._lock:
            row = self._conn.execute(
                "SELECT location_name, tier, version FROM geocode_cache WHERE lat_key = ? AND lon_key = ? AND lang = ?",
                (lat_k, lon_k, lang_k),
            ).fetchone()
            if not row:
                return None
            if expected_tier is not None:
                row_tier = str(row["tier"] or "standard").strip().lower()
                if row_tier != str(expected_tier).strip().lower():
                    return None
            if int(row["version"] or 1) < int(min_version or 1):
                return None
            val = str(row["location_name"] or "").strip()
            if not val or val.upper().startswith("GPS ") or val in ("ไม่ระบุสถานที่", "Unknown Location", "unknown"):
                return None
            return val

    def save_cached_geocode(
        self,
        lat: float,
        lon: float,
        location_name: str,
        lang: str = "th",
        tier: str = "standard",
        version: int = 1,
    ) -> None:
        """Persist a reverse-geocoded location name into SQLite cache keyed by (lat, lon, lang) with tier & version."""
        loc_clean = str(location_name or "").strip()
        if not loc_clean or loc_clean.upper().startswith("GPS ") or loc_clean in ("ไม่ระบุสถานที่", "Unknown Location", "unknown"):
            return
        lat_k = f"{float(lat):.3f}"
        lon_k = f"{float(lon):.3f}"
        lang_k = self._normalize_geocode_lang(lang)
        tier_k = str(tier or "standard").strip().lower() or "standard"
        ver_k = max(1, int(version or 1))
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO geocode_cache (lat_key, lon_key, lang, location_name, tier, version, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lat_key, lon_key, lang) DO UPDATE SET
                    location_name = excluded.location_name,
                    tier = excluded.tier,
                    version = excluded.version,
                    updated_at = excluded.updated_at
                """,
                (lat_k, lon_k, lang_k, loc_clean, tier_k, ver_k, now),
            )
            self._conn.commit()

    def confirm_poi_geocode(
        self,
        lat: float,
        lon: float,
        poi_name: str,
        lang: str = "th",
        input_dir: str = "",
        file_path: str = "",
    ) -> bool:
        """Persist a user-confirmed POI name into geocode_cache and update matching photo_cache rows."""
        loc_clean = str(poi_name or "").strip()
        if not loc_clean or loc_clean.upper().startswith("GPS ") or loc_clean in ("ไม่ระบุสถานที่", "Unknown Location", "unknown"):
            return False
        self.save_cached_geocode(float(lat), float(lon), loc_clean, lang=lang)
        now = _now_iso()
        with self._lock:
            if input_dir and file_path:
                self._conn.execute(
                    """
                    UPDATE photo_cache
                    SET location_name = ?, updated_at = ?
                    WHERE input_dir = ? AND file_path = ?
                    """,
                    (loc_clean, now, normalize_path_key(input_dir), normalize_path_key(file_path)),
                )
            self._conn.execute(
                """
                UPDATE photo_cache
                SET location_name = ?, updated_at = ?
                WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL
                  AND ABS(gps_lat - ?) <= 0.0012 AND ABS(gps_lon - ?) <= 0.0012
                """,
                (loc_clean, now, float(lat), float(lon)),
            )
            self._conn.commit()
        return True

    def save_photo_metadata_tags(
        self,
        input_dir: Path | str,
        file_path: Path | str,
        gps_lat: Optional[float] = None,
        gps_lon: Optional[float] = None,
        location_name: str = "",
        person_labels: Optional[list[str]] = None,
        faces_detected: Optional[int] = None,
    ) -> None:
        """Persist extracted GPS, reverse-geocoded location, and person/face cluster tags."""
        in_key = normalize_path_key(input_dir)
        file_key = normalize_path_key(file_path)
        now = _now_iso()
        persons_str = ",".join(p.strip() for p in (person_labels or []) if p and p.strip())
        with self._lock:
            self._conn.execute(
                """
                UPDATE photo_cache
                SET gps_lat = COALESCE(?, gps_lat),
                    gps_lon = COALESCE(?, gps_lon),
                    location_name = CASE WHEN ? != '' THEN ? ELSE location_name END,
                    person_labels = CASE WHEN ? != '' THEN ? ELSE person_labels END,
                    faces_detected = CASE WHEN ? IS NOT NULL THEN ? ELSE faces_detected END,
                    updated_at = ?
                WHERE input_dir = ? AND file_path = ?
                """,
                (
                    float(gps_lat) if gps_lat is not None else None,
                    float(gps_lon) if gps_lon is not None else None,
                    location_name,
                    location_name,
                    persons_str,
                    persons_str,
                    int(faces_detected) if faces_detected is not None else None,
                    int(faces_detected) if faces_detected is not None else None,
                    now,
                    in_key,
                    file_key,
                ),
            )
            self._conn.commit()

    def search_indexed_photos(
        self,
        query: str = "",
        folder_filter: str = "",
        date_from: str = "",
        date_to: str = "",
        month_filter: str = "",
        location_filter: str = "",
        person_filter: str = "",
        people_only: bool = False,
        blur_types: Optional[list[str]] = None,
        categories: Optional[list[str]] = None,
        unmoved_only: bool = False,
        min_sharpness: Optional[float] = None,
        limit: int = 200,
    ) -> list[dict]:
        """Cross-folder indexed search across photo_cache for the Interactive AI Secretary."""
        clauses: list[str] = []
        params: list[object] = []

        if query.strip():
            q_clean = query.strip()
            q_low = q_clean.lower()
            m_gps = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$", q_clean)
            if q_low in ("ทั้งหมด", "รูปทั้งหมด", "ภาพทั้งหมด", "all", "all photos"):
                pass
            elif m_gps:
                q_lat = float(m_gps.group(1))
                q_lon = float(m_gps.group(2))
                if -90.0 <= q_lat <= 90.0 and -180.0 <= q_lon <= 180.0:
                    clauses.append(
                        "(gps_lat IS NOT NULL AND gps_lon IS NOT NULL "
                        "AND gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)"
                    )
                    params.extend([q_lat - 0.05, q_lat + 0.05, q_lon - 0.05, q_lon + 0.05])
            else:
                q_compact = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", q_clean)
                try:
                    from core.search_synonyms import expand_location_terms
                    syn_terms = expand_location_terms(q_clean)
                except Exception:
                    syn_terms = [q_clean]
                _pet_map = {
                    "แมว": ["cat", "kitten", "kitty", "pet", "pets", "สัตว์เลี้ยง"],
                    "น้องแมว": ["แมว", "cat", "kitten", "pet", "pets"],
                    "cat": ["แมว", "kitten", "pet", "pets"],
                    "หมา": ["สุนัข", "dog", "puppy", "pet", "pets", "สัตว์เลี้ยง"],
                    "น้องหมา": ["หมา", "สุนัข", "dog", "puppy", "pet", "pets"],
                    "สุนัข": ["หมา", "dog", "puppy", "pet", "pets", "สัตว์เลี้ยง"],
                    "dog": ["หมา", "สุนัข", "puppy", "pet", "pets"],
                    "สัตว์เลี้ยง": ["pet", "pets", "dog", "cat", "หมา", "สุนัข", "แมว"],
                    "pet": ["pets", "สัตว์เลี้ยง", "dog", "cat", "หมา", "แมว"],
                    "pets": ["pet", "สัตว์เลี้ยง", "dog", "cat", "หมา", "แมว"],
                }

                def _build_token_clause(tok_str: str) -> tuple[str, list[object]]:
                    t_compact = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", tok_str)
                    t_gps_boxes: list[tuple[float, float, float, float]] = []
                    try:
                        from core.search_synonyms import (
                            TECHNICAL_SEARCH_SYNONYMS as _TECH_SYN,
                            expand_location_terms as _exp,
                            match_location_gps_boxes as _gps_match,
                            match_location_gps_radii as _gps_radii,
                            strip_thai_tone_marks as _strip_tones,
                        )
                        t_syns = _exp(tok_str)
                        t_gps_boxes = list(_gps_match(tok_str) or [])
                        for r_lat, r_lon, r_km, _r_lbl in (_gps_radii(tok_str) or []):
                            d_lat = r_km / 111.0
                            d_lon = r_km / max(20.0, 111.0 * abs(__import__("math").cos(__import__("math").radians(r_lat))))
                            t_gps_boxes.append((r_lat - d_lat, r_lat + d_lat, r_lon - d_lon, r_lon + d_lon))
                        t_tech = list(_TECH_SYN.get(tok_str.lower(), []))
                    except Exception:
                        t_syns = [tok_str]
                        t_tech = []
                        _strip_tones = lambda s: s
                    t_pets = _pet_map.get(tok_str.lower(), [])
                    t_dates: list[str] = []
                    m_d8 = re.search(r"(?<!\d)(20\d{2}|19\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", tok_str)
                    if m_d8:
                        t_dates.append(f"{m_d8.group(1)}-{m_d8.group(2)}-{m_d8.group(3)}")
                    m_d6 = re.search(r"(?<!\d)(20\d{2}|19\d{2})(0[1-9]|1[0-2])(?!\d)", tok_str)
                    if m_d6:
                        t_dates.append(f"{m_d6.group(1)}-{m_d6.group(2)}")
                    t_notone = _strip_tones(t_compact)
                    terms: list[str] = []
                    for cand in [tok_str, t_compact, t_notone] + list(t_syns or []) + t_tech + t_pets + t_dates:
                        c_str = str(cand or "").strip()
                        if c_str and c_str.lower() not in {s.lower() for s in terms}:
                            terms.append(c_str)
                    t_clauses: list[str] = []
                    t_params: list[object] = []
                    tok_low = tok_str.lower()
                    if tok_low == "exif":
                        t_clauses.append("(LOWER(COALESCE(timestamp_source, '')) = 'exif' OR (gps_lat IS NOT NULL AND gps_lon IS NOT NULL))")
                    elif tok_low == "dof":
                        t_clauses.append("(COALESCE(has_bokeh_subject, 0) = 1 OR COALESCE(bokeh_score, 0.0) >= 0.25)")
                    for min_lat, max_lat, min_lon, max_lon in t_gps_boxes[:8]:
                        t_clauses.append(
                            "(gps_lat IS NOT NULL AND gps_lon IS NOT NULL "
                            "AND gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)"
                        )
                        t_params.extend([min_lat, max_lat, min_lon, max_lon])
                    for term in terms[:24]:
                        pat = f"%{term}%"
                        t_clauses.append(
                            "(file_path LIKE ? COLLATE NOCASE "
                            "OR input_dir LIKE ? COLLATE NOCASE "
                            "OR COALESCE(destination_path, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(location_name, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(person_labels, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(category, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(blur_type, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(timestamp_source, '') LIKE ? COLLATE NOCASE "
                            "OR COALESCE(captured_at, '') LIKE ? COLLATE NOCASE)"
                        )
                        t_params.extend([pat, pat, pat, pat, pat, pat, pat, pat, pat])
                    return f"({' OR '.join(t_clauses)})", t_params

                is_pure_loc = False
                try:
                    from core.search_synonyms import _is_pure_location_query, normalize_multilingual_text
                    is_pure_loc = _is_pure_location_query(normalize_multilingual_text(q_clean))
                except Exception:
                    is_pure_loc = False

                tokens = [t for t in re.split(r"\s+", q_clean) if t.strip()]
                if is_pure_loc:
                    sc, sp = _build_token_clause(q_clean)
                    clauses.append(sc)
                    params.extend(sp)
                elif len(tokens) > 1 and len(syn_terms or []) <= 1:
                    sub_clauses: list[str] = []
                    for tok in tokens[:5]:
                        sc, sp = _build_token_clause(tok)
                        sub_clauses.append(sc)
                        params.extend(sp)
                    clauses.append(f"({' AND '.join(sub_clauses)})")
                else:
                    # Multi-word query containing both a location phrase and other tokens (e.g. "United States 2025")
                    try:
                        from core.search_synonyms import match_location_gps_boxes as _gps_match_q
                        q_boxes = _gps_match_q(q_clean)
                    except Exception:
                        q_boxes = []
                    sc, sp = _build_token_clause(q_clean)
                    if q_boxes and len(tokens) > 1:
                        clauses.append(sc)
                        params.extend(sp)
                        extra_non_loc = [
                            t for t in tokens
                            if re.fullmatch(r"(?:19|20|25)\d{2}(?:-\d{2})?", t)
                        ]
                        for dt_tok in extra_non_loc[:2]:
                            dc, dp = _build_token_clause(dt_tok)
                            clauses.append(dc)
                            params.extend(dp)
                    else:
                        clauses.append(sc)
                        params.extend(sp)

        if month_filter.strip():
            mm = month_filter.strip().zfill(2)
            clauses.append("COALESCE(captured_at, '') LIKE ?")
            params.append(f"%-{mm}-%")

        if folder_filter.strip():
            fpat = f"%{folder_filter.strip()}%"
            clauses.append("(input_dir LIKE ? COLLATE NOCASE OR file_path LIKE ? COLLATE NOCASE)")
            params.extend([fpat, fpat])

        if date_from.strip():
            clauses.append("COALESCE(captured_at, '') >= ?")
            params.append(date_from.strip())

        if date_to.strip():
            clauses.append("COALESCE(captured_at, '') <= ?")
            params.append(date_to.strip() + "T23:59:59")

        if location_filter.strip():
            l_clean = location_filter.strip()
            l_compact = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", l_clean)
            l_gps_boxes: list[tuple[float, float, float, float]] = []
            try:
                from core.search_synonyms import expand_location_terms, match_location_gps_boxes
                loc_syns = expand_location_terms(l_clean)
                l_gps_boxes = match_location_gps_boxes(l_clean)
            except Exception:
                loc_syns = [l_clean]
            loc_terms: list[str] = []
            for cand in [l_clean, l_compact] + list(loc_syns or []):
                c_str = str(cand or "").strip()
                if c_str and c_str.lower() not in {s.lower() for s in loc_terms}:
                    loc_terms.append(c_str)
            loc_clauses: list[str] = []
            for min_lat, max_lat, min_lon, max_lon in l_gps_boxes[:6]:
                loc_clauses.append(
                    "(gps_lat IS NOT NULL AND gps_lon IS NOT NULL "
                    "AND gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)"
                )
                params.extend([min_lat, max_lat, min_lon, max_lon])
            for term in loc_terms[:16]:
                lpat = f"%{term}%"
                loc_clauses.append(
                    "(COALESCE(location_name, '') LIKE ? COLLATE NOCASE "
                    "OR file_path LIKE ? COLLATE NOCASE "
                    "OR input_dir LIKE ? COLLATE NOCASE "
                    "OR COALESCE(destination_path, '') LIKE ? COLLATE NOCASE)"
                )
                params.extend([lpat, lpat, lpat, lpat])
            clauses.append(f"({' OR '.join(loc_clauses)})")

        if person_filter.strip():
            ppat = f"%{person_filter.strip()}%"
            clauses.append(
                "(COALESCE(person_labels, '') LIKE ? COLLATE NOCASE "
                "OR file_path LIKE ? COLLATE NOCASE)"
            )
            params.extend([ppat, ppat])

        if people_only:
            clauses.append(
                "(COALESCE(faces_detected, 0) > 0 OR COALESCE(TRIM(person_labels), '') != '')"
            )

        if blur_types:
            norm_b = [str(b).strip().lower() for b in blur_types]
            bph = ",".join("?" for _ in norm_b)
            if "bokeh" in norm_b or "portrait_dof" in norm_b:
                clauses.append(
                    f"(LOWER(COALESCE(blur_type, 'sharp')) IN ({bph}) "
                    "OR COALESCE(has_bokeh_subject, 0) = 1 "
                    "OR COALESCE(bokeh_score, 0.0) >= 0.5)"
                )
                params.extend(norm_b)
            elif "soft_blur" in norm_b or "motion_blur" in norm_b or "back_focus" in norm_b:
                clauses.append(
                    f"(LOWER(COALESCE(blur_type, 'sharp')) IN ({bph}) "
                    "OR LOWER(COALESCE(blur_type, '')) = 'blurry' "
                    "OR COALESCE(category, '') = ?)"
                )
                params.extend(norm_b)
                params.append(config.FOLDER_BLURRY_OR_CLOSED_EYES)
            else:
                clauses.append(f"LOWER(COALESCE(blur_type, 'sharp')) IN ({bph})")
                params.extend(norm_b)

        if categories:
            norm_cats = [str(c).strip() for c in categories]
            cph = ",".join("?" for _ in norm_cats)
            if config.FOLDER_DUPLICATES in norm_cats:
                clauses.append(
                    f"(COALESCE(category, '') IN ({cph}) "
                    "OR dup_group_id IS NOT NULL "
                    "OR COALESCE(duplicate_of, '') != '')"
                )
            else:
                clauses.append(f"COALESCE(category, '') IN ({cph})")
            params.extend(norm_cats)

        if unmoved_only:
            clauses.append("(destination_path IS NULL OR destination_path = '')")

        if min_sharpness is not None:
            clauses.append("COALESCE(effective_sharpness, laplacian_var, 0.0) >= ?")
            params.append(float(min_sharpness))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 10000)))

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT input_dir, file_path, file_size, captured_at, timestamp_source, width, height,
                       laplacian_var, center_sharpness, border_sharpness, max_patch_lap,
                       motion_ratio, edge_sharpness, effective_sharpness,
                       blur_type, subject_zone_source, faces_detected, eyes_closed,
                       category, reject_reason, destination_path,
                       gps_lat, gps_lon, location_name, person_labels, updated_at,
                       phash, dup_group_id, set_id, border_flat_ratio, border_white_ratio, border_std,
                       is_landscape_scene, has_bokeh_subject
                FROM photo_cache
                {where_sql}
                ORDER BY captured_at DESC, updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        result_rows = [dict(r) for r in rows]
        if not result_rows and query.strip():
            # Flexible multi-token OR + tone-stripped + GPS radius + fuzzy fallback
            try:
                from difflib import SequenceMatcher
                from core.search_synonyms import (
                    generate_voice_search_candidates,
                    match_location_gps_radii,
                    normalize_multilingual_text,
                    strip_thai_tone_marks,
                )
                from core.smart_organizer import haversine_km
            except Exception:
                return result_rows

            cands = generate_voice_search_candidates(query.strip())
            cand_norms = [strip_thai_tone_marks(normalize_multilingual_text(c)) for c in cands if c]
            cand_tokens = [
                strip_thai_tone_marks(normalize_multilingual_text(t))
                for t in re.split(r"\s+", query.strip())
                if len(t.strip()) >= 2 or any(ord(c) > 127 for c in t.strip())
            ]
            gps_radii = match_location_gps_radii(query.strip())

            with self._lock:
                pool = self._conn.execute(
                    """
                    SELECT input_dir, file_path, file_size, captured_at, width, height,
                           laplacian_var, center_sharpness, border_sharpness, max_patch_lap,
                           motion_ratio, edge_sharpness, effective_sharpness,
                           blur_type, subject_zone_source, faces_detected, eyes_closed,
                           category, reject_reason, destination_path,
                           gps_lat, gps_lon, location_name, person_labels, updated_at
                    FROM photo_cache
                    ORDER BY captured_at DESC, updated_at DESC
                    LIMIT 1500
                    """
                ).fetchall()

            scored: list[tuple[float, dict]] = []
            for pr in pool:
                rd = dict(pr)
                hay_raw = " ".join([
                    str(rd.get("file_path") or ""),
                    str(rd.get("input_dir") or ""),
                    str(rd.get("location_name") or ""),
                    str(rd.get("person_labels") or ""),
                    str(rd.get("category") or ""),
                    str(rd.get("blur_type") or ""),
                    str(rd.get("timestamp_source") or ""),
                    str(rd.get("captured_at") or ""),
                    str(rd.get("destination_path") or ""),
                ])
                hay_norm = strip_thai_tone_marks(normalize_multilingual_text(hay_raw))
                hay_compact = hay_norm.replace(" ", "")
                score = 0.0

                for cn in cand_norms:
                    cn_c = cn.replace(" ", "")
                    if cn and cn in hay_norm:
                        score += 10.0
                    elif cn_c and cn_c in hay_compact:
                        score += 8.0

                for tok in cand_tokens:
                    if tok in hay_norm or tok.replace(" ", "") in hay_compact:
                        score += 4.5

                r_lat = rd.get("gps_lat")
                r_lon = rd.get("gps_lon")
                if r_lat is not None and r_lon is not None and gps_radii:
                    for t_lat, t_lon, r_km, _ in gps_radii:
                        dkm = haversine_km(float(r_lat), float(r_lon), t_lat, t_lon)
                        if dkm <= max(r_km, 25.0):
                            score += max(2.0, 12.0 - (dkm / max(1.0, r_km)) * 4.0)
                            break

                if score == 0.0:
                    fname = Path(str(rd.get("file_path") or "")).stem
                    loc_s = str(rd.get("location_name") or "")
                    for fld_val in (fname, loc_s, str(rd.get("person_labels") or "")):
                        fn = strip_thai_tone_marks(normalize_multilingual_text(fld_val))
                        if not fn:
                            continue
                        for cn in cand_norms[:6]:
                            if len(cn) >= 2 and fn.startswith(cn):
                                score = max(score, 6.0)
                            elif len(cn) >= 3:
                                ratio = SequenceMatcher(None, cn, fn[:len(cn) + 8]).ratio()
                                if ratio >= 0.62:
                                    score = max(score, ratio * 5.0)
                if score > 0.0:
                    scored.append((score, rd))

            scored.sort(key=lambda item: (-item[0], str(item[1].get("captured_at") or "")), reverse=False)
            result_rows = [item[1] for item in scored[:max(1, min(int(limit), 10000))]]
        return result_rows

    def get_folder_blur_stats(self, limit: int = 20) -> list[dict]:
        """Aggregate per-folder total, blurry, bokeh, and sharp counts from photo_cache."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    input_dir,
                    COUNT(*) AS total_count,
                    SUM(CASE WHEN category = ? OR blur_type IN ('back_focus', 'motion_blur', 'soft_blur') THEN 1 ELSE 0 END) AS blurry_count,
                    SUM(CASE WHEN blur_type IN ('bokeh', 'portrait_dof') THEN 1 ELSE 0 END) AS bokeh_count,
                    SUM(CASE WHEN blur_type = 'sharp' THEN 1 ELSE 0 END) AS sharp_count,
                    SUM(COALESCE(file_size, 0)) AS total_bytes
                FROM photo_cache
                GROUP BY input_dir
                ORDER BY blurry_count DESC, total_count DESC
                LIMIT ?
                """,
                (config.FOLDER_BLURRY_OR_CLOSED_EYES, max(1, int(limit))),
            ).fetchall()
        return [dict(r) for r in rows]
