package com.kaew957.photoorganizerai;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class CacheDb extends SQLiteOpenHelper {

    public static final String DB_NAME = "photo_organizer_cache.db";
    public static final int DB_VERSION = 8;

    private final Object lock = new Object();

    public CacheDb(Context context) {
        super(context, DB_NAME, null, DB_VERSION);
        backupDbBeforeUpgradeIfNeeded(context);
    }

    private static void backupDbBeforeUpgradeIfNeeded(Context context) {
        try {
            java.io.File dbFile = context.getDatabasePath(DB_NAME);
            if (dbFile == null || !dbFile.isFile() || dbFile.length() <= 0L) return;
            android.database.sqlite.SQLiteDatabase ro = android.database.sqlite.SQLiteDatabase.openDatabase(
                dbFile.getAbsolutePath(), null, android.database.sqlite.SQLiteDatabase.OPEN_READONLY
            );
            int curVer = ro.getVersion();
            ro.close();
            if (curVer > 0 && curVer < DB_VERSION) {
                java.io.File bak = new java.io.File(dbFile.getParentFile(), DB_NAME + ".pre_migrate_v" + curVer + ".bak");
                try (java.io.FileInputStream in = new java.io.FileInputStream(dbFile);
                     java.io.FileOutputStream out = new java.io.FileOutputStream(bak)) {
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                }
            }
        } catch (Exception ignored) {}
    }

    public static String nowIso() {
        return new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(new Date());
    }

    @Override
    public void onConfigure(SQLiteDatabase db) {
        super.onConfigure(db);
        db.enableWriteAheadLogging();
        db.setForeignKeyConstraintsEnabled(true);
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS photo_cache (" +
            "  input_dir TEXT NOT NULL," +
            "  file_path TEXT NOT NULL," +
            "  file_size INTEGER NOT NULL," +
            "  mtime_ms INTEGER NOT NULL," +
            "  captured_ms INTEGER DEFAULT 0," +
            "  width INTEGER DEFAULT 0," +
            "  height INTEGER DEFAULT 0," +
            "  blur_done INTEGER DEFAULT 0," +
            "  sharpness REAL DEFAULT 0," +
            "  center_sharpness REAL DEFAULT 0," +
            "  border_sharpness REAL DEFAULT 0," +
            "  motion_ratio REAL DEFAULT 1," +
            "  bokeh_score REAL DEFAULT 0," +
            "  border_flat_ratio REAL DEFAULT 0," +
            "  border_white_ratio REAL DEFAULT 0," +
            "  border_std REAL DEFAULT 25," +
            "  edge_sharpness REAL DEFAULT 0," +
            "  has_bokeh_subject INTEGER DEFAULT 0," +
            "  night_bokeh_orbs INTEGER DEFAULT 0," +
            "  is_landscape_scene INTEGER DEFAULT 0," +
            "  blur_type TEXT DEFAULT ''," +
            "  exposure_score REAL DEFAULT 0," +
            "  contrast_score REAL DEFAULT 0," +
            "  phash TEXT," +
            "  embedding BLOB," +
            "  category TEXT," +
            "  destination_path TEXT," +
            "  gps_lat REAL," +
            "  gps_lon REAL," +
            "  location_name TEXT DEFAULT ''," +
            "  faces_detected INTEGER DEFAULT 0," +
            "  person_labels TEXT DEFAULT ''," +
            "  timestamp_source TEXT DEFAULT ''," +
            "  dup_group_id INTEGER," +
            "  duplicate_of TEXT DEFAULT ''," +
            "  set_id INTEGER," +
            "  set_rank INTEGER DEFAULT 0," +
            "  face_embedding_tier TEXT DEFAULT 'android_fd'," +
            "  face_embedding_version INTEGER DEFAULT 1," +
            "  updated_at TEXT NOT NULL," +
            "  PRIMARY KEY (input_dir, file_path)" +
            ");"
        );
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_pc_dir ON photo_cache (input_dir);");

        db.execSQL(
            "CREATE TABLE IF NOT EXISTS job_checkpoints (" +
            "  input_dir TEXT PRIMARY KEY," +
            "  output_dir TEXT," +
            "  blur_threshold REAL," +
            "  mode TEXT," +
            "  status TEXT NOT NULL," +
            "  last_stage TEXT," +
            "  total_files INTEGER DEFAULT 0," +
            "  processed_files INTEGER DEFAULT 0," +
            "  updated_at TEXT NOT NULL" +
            ");"
        );

        db.execSQL(
            "CREATE TABLE IF NOT EXISTS scan_sessions (" +
            "  session_id INTEGER PRIMARY KEY AUTOINCREMENT," +
            "  timestamp TEXT NOT NULL," +
            "  input_folder TEXT NOT NULL," +
            "  output_folder TEXT NOT NULL," +
            "  tasks_run TEXT NOT NULL," +
            "  mode TEXT NOT NULL," +
            "  total_files INTEGER DEFAULT 0," +
            "  best_count INTEGER DEFAULT 0," +
            "  set_count INTEGER DEFAULT 0," +
            "  duplicate_count INTEGER DEFAULT 0," +
            "  blurry_count INTEGER DEFAULT 0," +
            "  status TEXT NOT NULL," +
            "  updated_at TEXT NOT NULL" +
            ");"
        );

        db.execSQL(
            "CREATE TABLE IF NOT EXISTS scan_session_files (" +
            "  id INTEGER PRIMARY KEY AUTOINCREMENT," +
            "  session_id INTEGER NOT NULL," +
            "  original_filename TEXT NOT NULL," +
            "  original_path TEXT NOT NULL," +
            "  destination_path TEXT DEFAULT ''," +
            "  category TEXT NOT NULL," +
            "  blur_score REAL DEFAULT 0," +
            "  set_group_id INTEGER," +
            "  scanned_at TEXT NOT NULL," +
            "  UNIQUE(session_id, original_path)," +
            "  FOREIGN KEY (session_id) REFERENCES scan_sessions(session_id) ON DELETE CASCADE" +
            ");"
        );
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_ssf_sess ON scan_session_files (session_id);");

        db.execSQL(
            "CREATE TABLE IF NOT EXISTS trash_items (" +
            "  trash_id INTEGER PRIMARY KEY AUTOINCREMENT," +
            "  original_filename TEXT NOT NULL," +
            "  original_path TEXT NOT NULL," +
            "  trash_path TEXT NOT NULL," +
            "  category TEXT NOT NULL," +
            "  file_size INTEGER DEFAULT 0," +
            "  trashed_at TEXT NOT NULL," +
            "  expires_at_ms INTEGER NOT NULL," +
            "  status TEXT NOT NULL DEFAULT 'trashed'" +
            ");"
        );
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_trash_status ON trash_items (status);");

        db.execSQL(
            "CREATE TABLE IF NOT EXISTS geocode_cache (" +
            "  lat_key TEXT NOT NULL," +
            "  lon_key TEXT NOT NULL," +
            "  lang TEXT NOT NULL DEFAULT 'en'," +
            "  location_name TEXT NOT NULL," +
            "  tier TEXT NOT NULL DEFAULT 'standard'," +
            "  version INTEGER NOT NULL DEFAULT 1," +
            "  updated_at TEXT NOT NULL," +
            "  PRIMARY KEY (lat_key, lon_key, lang)" +
            ");"
        );
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        db.beginTransaction();
        try {
            if (oldVersion < 2) {
                String[] alters = new String[]{
                    "ALTER TABLE photo_cache ADD COLUMN center_sharpness REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN border_sharpness REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN motion_ratio REAL DEFAULT 1",
                    "ALTER TABLE photo_cache ADD COLUMN bokeh_score REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN blur_type TEXT DEFAULT ''"
                };
                for (String sql : alters) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
            }
            if (oldVersion < 3) {
                String[] alters3 = new String[]{
                    "ALTER TABLE photo_cache ADD COLUMN border_flat_ratio REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN border_white_ratio REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN border_std REAL DEFAULT 25",
                    "UPDATE photo_cache SET blur_type=''"
                };
                for (String sql : alters3) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
            }
            if (oldVersion < 4) {
                String[] alters4 = new String[]{
                    "ALTER TABLE photo_cache ADD COLUMN edge_sharpness REAL DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN has_bokeh_subject INTEGER DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN night_bokeh_orbs INTEGER DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN is_landscape_scene INTEGER DEFAULT 0",
                    "UPDATE photo_cache SET blur_type=''"
                };
                for (String sql : alters4) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
            }
            if (oldVersion < 5) {
                String[] alters5 = new String[]{
                    "ALTER TABLE photo_cache ADD COLUMN gps_lat REAL",
                    "ALTER TABLE photo_cache ADD COLUMN gps_lon REAL",
                    "ALTER TABLE photo_cache ADD COLUMN location_name TEXT DEFAULT ''",
                    "ALTER TABLE photo_cache ADD COLUMN faces_detected INTEGER DEFAULT 0",
                    "ALTER TABLE photo_cache ADD COLUMN person_labels TEXT DEFAULT ''",
                    "ALTER TABLE photo_cache ADD COLUMN timestamp_source TEXT DEFAULT ''"
                };
                for (String sql : alters5) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
            }
            if (oldVersion < 6) {
                String[] alters6 = new String[]{
                    "ALTER TABLE photo_cache ADD COLUMN dup_group_id INTEGER",
                    "ALTER TABLE photo_cache ADD COLUMN duplicate_of TEXT DEFAULT ''",
                    "ALTER TABLE photo_cache ADD COLUMN set_id INTEGER",
                    "ALTER TABLE photo_cache ADD COLUMN set_rank INTEGER DEFAULT 0"
                };
                for (String sql : alters6) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
            }
            if (oldVersion < 7) {
                db.execSQL(
                    "CREATE TABLE IF NOT EXISTS geocode_cache (" +
                    "  lat_key TEXT NOT NULL," +
                    "  lon_key TEXT NOT NULL," +
                    "  lang TEXT NOT NULL DEFAULT 'en'," +
                    "  location_name TEXT NOT NULL," +
                    "  tier TEXT NOT NULL DEFAULT 'standard'," +
                    "  version INTEGER NOT NULL DEFAULT 1," +
                    "  updated_at TEXT NOT NULL," +
                    "  PRIMARY KEY (lat_key, lon_key, lang)" +
                    ");"
                );
            }
            if (oldVersion < 8) {
                String[] alters8 = new String[]{
                    "ALTER TABLE geocode_cache ADD COLUMN tier TEXT NOT NULL DEFAULT 'standard'",
                    "ALTER TABLE geocode_cache ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
                    "ALTER TABLE photo_cache ADD COLUMN face_embedding_tier TEXT DEFAULT 'android_fd'",
                    "ALTER TABLE photo_cache ADD COLUMN face_embedding_version INTEGER DEFAULT 1"
                };
                for (String sql : alters8) {
                    try { db.execSQL(sql); } catch (Exception ignored) {}
                }
                try {
                    db.execSQL(
                        "DELETE FROM geocode_cache WHERE TRIM(COALESCE(location_name,''))='' " +
                        "OR UPPER(TRIM(location_name)) LIKE 'GPS %' " +
                        "OR LOWER(TRIM(location_name)) IN ('ไม่ระบุสถานที่','unknown location','unknown')"
                    );
                } catch (Exception ignored) {}
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    public static byte[] floatsToBytes(float[] arr) {
        if (arr == null) return null;
        ByteBuffer buf = ByteBuffer.allocate(arr.length * 4).order(ByteOrder.LITTLE_ENDIAN);
        for (float v : arr) buf.putFloat(v);
        return buf.array();
    }

    public static float[] bytesToFloats(byte[] bytes) {
        if (bytes == null || bytes.length == 0 || (bytes.length % 4) != 0) return null;
        ByteBuffer buf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
        int n = bytes.length / 4;
        float[] arr = new float[n];
        for (int i = 0; i < n; i++) arr[i] = buf.getFloat();
        return arr;
    }

    public static class CachedPhoto {
        public long fileSize;
        public long mtimeMs;
        public long capturedMs;
        public int width;
        public int height;
        public boolean blurDone;
        public double sharpness;
        public double centerSharpness;
        public double borderSharpness;
        public double motionRatio = 1.0;
        public double bokehScore;
        public double borderFlatRatio;
        public double borderWhiteRatio;
        public double borderStd = 25.0;
        public double edgeSharpness;
        public boolean hasBokehSubject;
        public boolean nightBokehOrbs;
        public boolean isLandscapeScene;
        public String blurType = "";
        public double exposureScore;
        public double contrastScore;
        public String phash;
        public float[] embedding;
        public String category;
        public String destinationPath;
        public String inputDir = "";
        public String filePath = "";
        public Double gpsLat;
        public Double gpsLon;
        public String locationName = "";
        public int facesDetected = 0;
        public String personLabels = "";
        public String timestampSource = "";
        public Integer dupGroupId;
        public String duplicateOf = "";
        public Integer setId;
        public int setRank = 0;
    }

    public static class ResumeInfo {
        public boolean hasCache;
        public boolean isUnfinished;
        public int cachedCount;
        public int totalFiles;
        public int processedFiles;
        public String status = "none";
        public String lastStage = "";
        public String inputDir = "";
        public String outputDir = "";
        public double blurThreshold = 100.0;
        public String mode = "inplace";
        public String updatedAt = "";
    }

    public static class SessionInfo {
        public long sessionId;
        public String timestamp;
        public String inputFolder;
        public String outputFolder;
        public String tasksRun;
        public String mode;
        public int totalFiles;
        public int bestCount;
        public int setCount;
        public int duplicateCount;
        public int blurryCount;
        public String status;
    }

    public static class SessionFileRow {
        public long id;
        public long sessionId;
        public String originalFilename;
        public String originalPath;
        public String destinationPath;
        public String category;
        public double blurScore;
        public Integer setGroupId;
        public String scannedAt;
    }

    public static class TrashRow {
        public long trashId;
        public String originalFilename;
        public String originalPath;
        public String trashPath;
        public String category;
        public long fileSize;
        public String trashedAt;
        public long expiresAtMs;
        public String status;
    }

    private static final String PHOTO_CACHE_COLS =
        "input_dir, file_path, file_size, mtime_ms, captured_ms, width, height, blur_done, sharpness, " +
        "exposure_score, contrast_score, phash, embedding, category, destination_path, " +
        "center_sharpness, border_sharpness, motion_ratio, bokeh_score, blur_type, " +
        "border_flat_ratio, border_white_ratio, border_std, " +
        "edge_sharpness, has_bokeh_subject, night_bokeh_orbs, is_landscape_scene, " +
        "gps_lat, gps_lon, location_name, faces_detected, person_labels, timestamp_source, " +
        "dup_group_id, duplicate_of, set_id, set_rank";

    private static CachedPhoto readCachedPhotoRow(Cursor c) {
        CachedPhoto cp = new CachedPhoto();
        cp.inputDir = c.isNull(0) ? "" : c.getString(0);
        cp.filePath = c.isNull(1) ? "" : c.getString(1);
        cp.fileSize = c.getLong(2);
        cp.mtimeMs = c.getLong(3);
        cp.capturedMs = c.getLong(4);
        cp.width = c.getInt(5);
        cp.height = c.getInt(6);
        cp.blurDone = c.getInt(7) != 0;
        cp.sharpness = c.getDouble(8);
        cp.exposureScore = c.getDouble(9);
        cp.contrastScore = c.getDouble(10);
        cp.phash = c.isNull(11) ? null : c.getString(11);
        cp.embedding = c.isNull(12) ? null : bytesToFloats(c.getBlob(12));
        cp.category = c.isNull(13) ? "" : c.getString(13);
        cp.destinationPath = c.isNull(14) ? "" : c.getString(14);
        cp.centerSharpness = c.isNull(15) ? 0.0 : c.getDouble(15);
        cp.borderSharpness = c.isNull(16) ? 0.0 : c.getDouble(16);
        cp.motionRatio = c.isNull(17) ? 1.0 : c.getDouble(17);
        cp.bokehScore = c.isNull(18) ? 0.0 : c.getDouble(18);
        cp.blurType = c.isNull(19) ? "" : c.getString(19);
        cp.borderFlatRatio = c.isNull(20) ? 0.0 : c.getDouble(20);
        cp.borderWhiteRatio = c.isNull(21) ? 0.0 : c.getDouble(21);
        cp.borderStd = c.isNull(22) ? 25.0 : c.getDouble(22);
        cp.edgeSharpness = c.isNull(23) ? 0.0 : c.getDouble(23);
        cp.hasBokehSubject = !c.isNull(24) && c.getInt(24) != 0;
        cp.nightBokehOrbs = !c.isNull(25) && c.getInt(25) != 0;
        cp.isLandscapeScene = !c.isNull(26) && c.getInt(26) != 0;
        cp.gpsLat = c.isNull(27) ? null : c.getDouble(27);
        cp.gpsLon = c.isNull(28) ? null : c.getDouble(28);
        cp.locationName = c.isNull(29) ? "" : c.getString(29);
        cp.facesDetected = c.isNull(30) ? 0 : c.getInt(30);
        cp.personLabels = c.isNull(31) ? "" : c.getString(31);
        cp.timestampSource = c.isNull(32) ? "" : c.getString(32);
        cp.dupGroupId = c.isNull(33) ? null : c.getInt(33);
        cp.duplicateOf = c.isNull(34) ? "" : c.getString(34);
        cp.setId = c.isNull(35) ? null : c.getInt(35);
        cp.setRank = c.isNull(36) ? 0 : c.getInt(36);
        return cp;
    }

    public CachedPhoto getCachedPhoto(String inputDir, String filePath, long fileSize, long mtimeMs) {
        synchronized (lock) {
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT " + PHOTO_CACHE_COLS + " FROM photo_cache WHERE input_dir=? AND file_path=?",
                new String[]{inputDir, filePath}
            );
            try {
                if (!c.moveToFirst()) return null;
                CachedPhoto cp = readCachedPhotoRow(c);
                if (cp.fileSize != fileSize || cp.mtimeMs != mtimeMs) return null;
                return cp;
            } finally {
                c.close();
            }
        }
    }

    public List<String> getDistinctOutputFolders() {
        synchronized (lock) {
            List<String> out = new ArrayList<>();
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT DISTINCT output_folder FROM scan_sessions WHERE output_folder IS NOT NULL AND output_folder != '' ORDER BY session_id DESC LIMIT 20",
                null
            );
            try {
                while (c.moveToNext()) {
                    String s = c.getString(0);
                    if (s != null && !s.isEmpty()) out.add(s);
                }
            } finally {
                c.close();
            }
            return out;
        }
    }

    private static ContentValues buildPhotoCacheContentValues(String inputDir, PhotoEngine.PhotoItem item, String now) {
        ContentValues cv = new ContentValues();
        cv.put("input_dir", inputDir);
        cv.put("file_path", item.path);
        cv.put("file_size", item.fileSize);
        cv.put("mtime_ms", item.mtimeMs);
        cv.put("captured_ms", item.capturedMs);
        cv.put("width", item.width);
        cv.put("height", item.height);
        cv.put("blur_done", item.blurDone ? 1 : 0);
        cv.put("sharpness", item.sharpness);
        cv.put("center_sharpness", item.centerSharpness);
        cv.put("border_sharpness", item.borderSharpness);
        cv.put("motion_ratio", item.motionRatio);
        cv.put("bokeh_score", item.bokehScore);
        cv.put("border_flat_ratio", item.borderFlatRatio);
        cv.put("border_white_ratio", item.borderWhiteRatio);
        cv.put("border_std", item.borderStd);
        cv.put("edge_sharpness", item.edgeSharpness);
        cv.put("has_bokeh_subject", item.hasBokehSubject ? 1 : 0);
        cv.put("night_bokeh_orbs", item.nightBokehOrbs ? 1 : 0);
        cv.put("is_landscape_scene", item.isLandscapeScene ? 1 : 0);
        cv.put("blur_type", item.blurType == null ? "" : item.blurType);
        cv.put("exposure_score", item.exposureScore);
        cv.put("contrast_score", item.contrastScore);
        if (item.phash != null) cv.put("phash", item.phash);
        if (item.embedding != null) cv.put("embedding", floatsToBytes(item.embedding));
        cv.put("category", item.category == null ? "" : item.category);
        cv.put("destination_path", item.destinationPath == null ? "" : item.destinationPath);
        if (item.gpsLat != null) cv.put("gps_lat", item.gpsLat);
        if (item.gpsLon != null) cv.put("gps_lon", item.gpsLon);
        cv.put("location_name", item.locationName == null ? "" : item.locationName);
        cv.put("faces_detected", item.facesDetected);
        cv.put("person_labels", item.personLabels == null ? "" : item.personLabels);
        cv.put("timestamp_source", item.timestampSource == null ? "" : item.timestampSource);
        if (item.dupGroupId != null) cv.put("dup_group_id", item.dupGroupId);
        else cv.putNull("dup_group_id");
        cv.put("duplicate_of", item.duplicateOf == null ? "" : item.duplicateOf);
        if (item.setId != null) cv.put("set_id", item.setId);
        else cv.putNull("set_id");
        cv.put("set_rank", item.setRank);
        cv.put("updated_at", now);
        return cv;
    }

    public void upsertPhotoCache(String inputDir, PhotoEngine.PhotoItem item) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = buildPhotoCacheContentValues(inputDir, item, nowIso());
            db.insertWithOnConflict("photo_cache", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
        }
    }

    public void upsertPhotoCacheBatch(String inputDir, List<PhotoEngine.PhotoItem> items) {
        if (items == null || items.isEmpty()) return;
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            String now = nowIso();
            db.beginTransaction();
            try {
                for (PhotoEngine.PhotoItem item : items) {
                    if (item == null || item.path == null || item.path.isEmpty()) continue;
                    ContentValues cv = buildPhotoCacheContentValues(inputDir, item, now);
                    db.insertWithOnConflict("photo_cache", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
                }
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
        }
    }

    public void updateCheckpoint(String inputDir, String outputDir, double blurThreshold,
                                 String mode, String status, String lastStage,
                                 int totalFiles, int processedFiles) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("input_dir", inputDir);
            cv.put("output_dir", outputDir == null ? "" : outputDir);
            cv.put("blur_threshold", blurThreshold);
            cv.put("mode", mode);
            cv.put("status", status);
            cv.put("last_stage", lastStage);
            cv.put("total_files", totalFiles);
            cv.put("processed_files", processedFiles);
            cv.put("updated_at", nowIso());
            db.insertWithOnConflict("job_checkpoints", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
        }
    }

    public ResumeInfo getResumeInfo(String inputDir) {
        synchronized (lock) {
            ResumeInfo info = new ResumeInfo();
            info.inputDir = inputDir;
            SQLiteDatabase db = getReadableDatabase();
            Cursor c1 = db.rawQuery("SELECT COUNT(*) FROM photo_cache WHERE input_dir=?", new String[]{inputDir});
            try {
                if (c1.moveToFirst()) info.cachedCount = c1.getInt(0);
            } finally {
                c1.close();
            }
            info.hasCache = info.cachedCount > 0;

            Cursor c2 = db.rawQuery(
                "SELECT output_dir, status, last_stage, total_files, processed_files, blur_threshold, mode, updated_at " +
                "FROM job_checkpoints WHERE input_dir=?",
                new String[]{inputDir}
            );
            try {
                if (c2.moveToFirst()) {
                    info.outputDir = c2.isNull(0) ? "" : c2.getString(0);
                    info.status = c2.isNull(1) ? "none" : c2.getString(1);
                    info.lastStage = c2.isNull(2) ? "" : c2.getString(2);
                    info.totalFiles = c2.getInt(3);
                    info.processedFiles = c2.getInt(4);
                    info.blurThreshold = c2.isNull(5) ? 100.0 : c2.getDouble(5);
                    info.mode = c2.isNull(6) ? "inplace" : c2.getString(6);
                    info.updatedAt = c2.isNull(7) ? "" : c2.getString(7);
                    info.isUnfinished = "paused".equals(info.status)
                        || "stopped".equals(info.status)
                        || "running".equals(info.status);
                }
            } finally {
                c2.close();
            }
            return info;
        }
    }

    public ResumeInfo getLatestUnfinishedCheckpoint() {
        synchronized (lock) {
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT input_dir, output_dir, status, last_stage, total_files, processed_files, blur_threshold, mode, updated_at " +
                "FROM job_checkpoints WHERE status IN ('paused','stopped','running') " +
                "ORDER BY updated_at DESC LIMIT 1",
                null
            );
            try {
                if (!c.moveToFirst()) return null;
                ResumeInfo info = new ResumeInfo();
                info.inputDir = c.isNull(0) ? "" : c.getString(0);
                info.outputDir = c.isNull(1) ? "" : c.getString(1);
                info.status = c.isNull(2) ? "none" : c.getString(2);
                info.lastStage = c.isNull(3) ? "" : c.getString(3);
                info.totalFiles = c.getInt(4);
                info.processedFiles = c.getInt(5);
                info.blurThreshold = c.isNull(6) ? 100.0 : c.getDouble(6);
                info.mode = c.isNull(7) ? "inplace" : c.getString(7);
                info.updatedAt = c.isNull(8) ? "" : c.getString(8);
                info.isUnfinished = true;
                Cursor c1 = db.rawQuery("SELECT COUNT(*) FROM photo_cache WHERE input_dir=?", new String[]{info.inputDir});
                try {
                    if (c1.moveToFirst()) info.cachedCount = c1.getInt(0);
                } finally {
                    c1.close();
                }
                info.hasCache = info.cachedCount > 0;
                return info;
            } finally {
                c.close();
            }
        }
    }

    public void dismissCheckpoint(String inputDir) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("status", "dismissed");
            cv.put("updated_at", nowIso());
            if (inputDir != null && !inputDir.isEmpty()) {
                db.update("job_checkpoints", cv, "input_dir=?", new String[]{inputDir});
            } else {
                db.update("job_checkpoints", cv, "status IN ('paused','stopped','running')", null);
            }
        }
    }

    public int clearCache(String inputDir) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            if (inputDir != null && !inputDir.isEmpty()) {
                int n = db.delete("photo_cache", "input_dir=?", new String[]{inputDir});
                db.delete("job_checkpoints", "input_dir=?", new String[]{inputDir});
                return n;
            } else {
                int n = db.delete("photo_cache", null, null);
                db.delete("job_checkpoints", null, null);
                return n;
            }
        }
    }

    public long createScanSession(String inputDir, String outputDir, String tasksRun, String mode, int totalFiles) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            String now = nowIso();
            ContentValues cv = new ContentValues();
            cv.put("timestamp", now);
            cv.put("input_folder", inputDir);
            cv.put("output_folder", outputDir);
            cv.put("tasks_run", tasksRun);
            cv.put("mode", mode);
            cv.put("total_files", totalFiles);
            cv.put("status", "Running");
            cv.put("updated_at", now);
            return db.insert("scan_sessions", null, cv);
        }
    }

    public void updateScanSession(long sessionId, String status, int totalFiles,
                                  int bestCount, int setCount, int dupCount, int blurryCount) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("status", status);
            cv.put("total_files", totalFiles);
            cv.put("best_count", bestCount);
            cv.put("set_count", setCount);
            cv.put("duplicate_count", dupCount);
            cv.put("blurry_count", blurryCount);
            cv.put("updated_at", nowIso());
            db.update("scan_sessions", cv, "session_id=?", new String[]{String.valueOf(sessionId)});
        }
    }

    public void upsertSessionFiles(long sessionId, List<PhotoEngine.PhotoItem> items) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            String now = nowIso();
            db.beginTransaction();
            try {
                for (PhotoEngine.PhotoItem it : items) {
                    if (it.category == null || it.category.isEmpty()) continue;
                    ContentValues cv = new ContentValues();
                    cv.put("session_id", sessionId);
                    cv.put("original_filename", it.filename);
                    cv.put("original_path", it.path);
                    cv.put("destination_path", it.destinationPath == null ? "" : it.destinationPath);
                    cv.put("category", it.category);
                    cv.put("blur_score", it.sharpness);
                    if (it.setId != null) cv.put("set_group_id", it.setId);
                    else cv.putNull("set_group_id");
                    cv.put("scanned_at", now);
                    db.insertWithOnConflict("scan_session_files", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
                }
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
        }
    }

    public List<SessionInfo> listScanSessions(String query, int limit) {
        synchronized (lock) {
            List<SessionInfo> list = new ArrayList<>();
            SQLiteDatabase db = getReadableDatabase();
            Cursor c;
            String q = query == null ? "" : query.trim();
            if (!q.isEmpty()) {
                String pat = "%" + q + "%";
                c = db.rawQuery(
                    "SELECT session_id, timestamp, input_folder, output_folder, tasks_run, mode, " +
                    "total_files, best_count, set_count, duplicate_count, blurry_count, status " +
                    "FROM scan_sessions WHERE input_folder LIKE ? OR output_folder LIKE ? OR tasks_run LIKE ? " +
                    "ORDER BY session_id DESC LIMIT ?",
                    new String[]{pat, pat, pat, String.valueOf(limit)}
                );
            } else {
                c = db.rawQuery(
                    "SELECT session_id, timestamp, input_folder, output_folder, tasks_run, mode, " +
                    "total_files, best_count, set_count, duplicate_count, blurry_count, status " +
                    "FROM scan_sessions ORDER BY session_id DESC LIMIT ?",
                    new String[]{String.valueOf(limit)}
                );
            }
            try {
                while (c.moveToNext()) {
                    SessionInfo s = new SessionInfo();
                    s.sessionId = c.getLong(0);
                    s.timestamp = c.getString(1);
                    s.inputFolder = c.getString(2);
                    s.outputFolder = c.getString(3);
                    s.tasksRun = c.getString(4);
                    s.mode = c.getString(5);
                    s.totalFiles = c.getInt(6);
                    s.bestCount = c.getInt(7);
                    s.setCount = c.getInt(8);
                    s.duplicateCount = c.getInt(9);
                    s.blurryCount = c.getInt(10);
                    s.status = c.getString(11);
                    list.add(s);
                }
            } finally {
                c.close();
            }
            return list;
        }
    }

    public List<SessionFileRow> getSessionFiles(long sessionId) {
        synchronized (lock) {
            List<SessionFileRow> list = new ArrayList<>();
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT id, session_id, original_filename, original_path, destination_path, category, " +
                "blur_score, set_group_id, scanned_at FROM scan_session_files WHERE session_id=? ORDER BY id ASC",
                new String[]{String.valueOf(sessionId)}
            );
            try {
                while (c.moveToNext()) {
                    SessionFileRow r = new SessionFileRow();
                    r.id = c.getLong(0);
                    r.sessionId = c.getLong(1);
                    r.originalFilename = c.getString(2);
                    r.originalPath = c.getString(3);
                    r.destinationPath = c.isNull(4) ? "" : c.getString(4);
                    r.category = c.getString(5);
                    r.blurScore = c.getDouble(6);
                    r.setGroupId = c.isNull(7) ? null : c.getInt(7);
                    r.scannedAt = c.getString(8);
                    list.add(r);
                }
            } finally {
                c.close();
            }
            return list;
        }
    }

    public int deleteScanSession(long sessionId) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            db.delete("scan_session_files", "session_id=?", new String[]{String.valueOf(sessionId)});
            return db.delete("scan_sessions", "session_id=?", new String[]{String.valueOf(sessionId)});
        }
    }

    public int clearAllScanSessions() {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            db.delete("scan_session_files", null, null);
            return db.delete("scan_sessions", null, null);
        }
    }

    public void markFileRemoved(String originalPath, String newCategory) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("category", newCategory);
            db.update("scan_session_files", cv, "original_path=?", new String[]{originalPath});
            db.delete("photo_cache", "file_path=?", new String[]{originalPath});
        }
    }

    public static class TrashInsert {
        public String filename;
        public String originalPath;
        public String trashPath;
        public String category;
        public long fileSize;
        public long expiresAtMs;
    }

    public void commitRemovalBatch(List<String> removedPaths, String newCategory, List<TrashInsert> trashInserts) {
        if ((removedPaths == null || removedPaths.isEmpty()) && (trashInserts == null || trashInserts.isEmpty())) {
            return;
        }
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransaction();
            try {
                String now = nowIso();
                if (trashInserts != null) {
                    for (TrashInsert t : trashInserts) {
                        ContentValues cv = new ContentValues();
                        cv.put("original_filename", t.filename);
                        cv.put("original_path", t.originalPath);
                        cv.put("trash_path", t.trashPath);
                        cv.put("category", t.category == null ? "" : t.category);
                        cv.put("file_size", t.fileSize);
                        cv.put("trashed_at", now);
                        cv.put("expires_at_ms", t.expiresAtMs);
                        cv.put("status", "trashed");
                        db.insert("trash_items", null, cv);
                    }
                }
                if (removedPaths != null) {
                    ContentValues cv = new ContentValues();
                    cv.put("category", newCategory);
                    for (String p : removedPaths) {
                        db.update("scan_session_files", cv, "original_path=?", new String[]{p});
                        db.delete("photo_cache", "file_path=?", new String[]{p});
                    }
                }
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
        }
    }

    public void updateTrashStatusBatch(List<Long> trashIds, String status) {
        if (trashIds == null || trashIds.isEmpty()) return;
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransaction();
            try {
                ContentValues cv = new ContentValues();
                cv.put("status", status);
                for (Long id : trashIds) {
                    db.update("trash_items", cv, "trash_id=?", new String[]{String.valueOf(id)});
                }
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
        }
    }

    public long insertTrashItem(String filename, String originalPath, String trashPath,
                                String category, long fileSize, long expiresAtMs) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("original_filename", filename);
            cv.put("original_path", originalPath);
            cv.put("trash_path", trashPath);
            cv.put("category", category == null ? "" : category);
            cv.put("file_size", fileSize);
            cv.put("trashed_at", nowIso());
            cv.put("expires_at_ms", expiresAtMs);
            cv.put("status", "trashed");
            return db.insert("trash_items", null, cv);
        }
    }

    public List<TrashRow> getActiveTrashRows() {
        synchronized (lock) {
            List<TrashRow> list = new ArrayList<>();
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT trash_id, original_filename, original_path, trash_path, category, " +
                "file_size, trashed_at, expires_at_ms, status FROM trash_items WHERE status='trashed' ORDER BY trash_id DESC",
                null
            );
            try {
                while (c.moveToNext()) {
                    TrashRow r = new TrashRow();
                    r.trashId = c.getLong(0);
                    r.originalFilename = c.getString(1);
                    r.originalPath = c.getString(2);
                    r.trashPath = c.getString(3);
                    r.category = c.getString(4);
                    r.fileSize = c.getLong(5);
                    r.trashedAt = c.getString(6);
                    r.expiresAtMs = c.getLong(7);
                    r.status = c.getString(8);
                    list.add(r);
                }
            } finally {
                c.close();
            }
            return list;
        }
    }

    public TrashRow getTrashRowById(long trashId) {
        synchronized (lock) {
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT trash_id, original_filename, original_path, trash_path, category, " +
                "file_size, trashed_at, expires_at_ms, status FROM trash_items WHERE trash_id=?",
                new String[]{String.valueOf(trashId)}
            );
            try {
                if (!c.moveToFirst()) return null;
                TrashRow r = new TrashRow();
                r.trashId = c.getLong(0);
                r.originalFilename = c.getString(1);
                r.originalPath = c.getString(2);
                r.trashPath = c.getString(3);
                r.category = c.getString(4);
                r.fileSize = c.getLong(5);
                r.trashedAt = c.getString(6);
                r.expiresAtMs = c.getLong(7);
                r.status = c.getString(8);
                return r;
            } finally {
                c.close();
            }
        }
    }

    public void updateTrashStatus(long trashId, String status) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("status", status);
            db.update("trash_items", cv, "trash_id=?", new String[]{String.valueOf(trashId)});
        }
    }

    public void markOutputsFinalizedForFolder(String inputDir, String outputDir, List<String> filePaths) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransaction();
            try {
                if (outputDir != null && !outputDir.isEmpty()) {
                    ContentValues cv = new ContentValues();
                    cv.put("destination_path", "");
                    cv.put("category", "Finalized");
                    db.update(
                        "scan_session_files",
                        cv,
                        "category != 'Finalized' AND session_id IN (SELECT session_id FROM scan_sessions WHERE output_folder=?)",
                        new String[]{outputDir}
                    );
                }
                if (inputDir != null && !inputDir.isEmpty()) {
                    db.delete("photo_cache", "input_dir=?", new String[]{inputDir});
                    db.delete("job_checkpoints", "input_dir=?", new String[]{inputDir});
                }
                if (filePaths != null) {
                    for (String p : filePaths) {
                        if (p != null && !p.isEmpty()) {
                            db.delete("photo_cache", "file_path=?", new String[]{p});
                        }
                    }
                }
                db.setTransactionSuccessful();
            } catch (Exception ignored) {
            } finally {
                db.endTransaction();
            }
        }
    }

    public List<CachedPhoto> queryAllCachedPhotos(int limit) {
        synchronized (lock) {
            List<CachedPhoto> out = new ArrayList<>();
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT " + PHOTO_CACHE_COLS + " " +
                "FROM photo_cache ORDER BY captured_ms DESC, updated_at DESC LIMIT ?",
                new String[]{String.valueOf(Math.max(1, limit))}
            );
            try {
                while (c.moveToNext()) {
                    out.add(readCachedPhotoRow(c));
                }
            } finally {
                c.close();
            }
            return out;
        }
    }

    public List<CachedPhoto> queryCachedPhotosForDir(String inputDir) {
        synchronized (lock) {
            List<CachedPhoto> out = new ArrayList<>();
            if (inputDir == null || inputDir.isEmpty()) return out;
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT " + PHOTO_CACHE_COLS + " FROM photo_cache WHERE input_dir=? ORDER BY captured_ms ASC, file_path ASC",
                new String[]{inputDir}
            );
            try {
                while (c.moveToNext()) {
                    out.add(readCachedPhotoRow(c));
                }
            } finally {
                c.close();
            }
            return out;
        }
    }

    public void updatePhotoMetadataTags(String inputDir, String filePath,
                                        Double gpsLat, Double gpsLon, String locationName,
                                        Integer facesDetected, String personLabels) {
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            if (gpsLat != null) cv.put("gps_lat", gpsLat);
            if (gpsLon != null) cv.put("gps_lon", gpsLon);
            if (locationName != null) cv.put("location_name", locationName);
            if (facesDetected != null) cv.put("faces_detected", facesDetected);
            if (personLabels != null) cv.put("person_labels", personLabels);
            if (cv.size() == 0) return;
            cv.put("updated_at", nowIso());
            db.update("photo_cache", cv, "input_dir=? AND file_path=?", new String[]{inputDir, filePath});
        }
    }

    private static boolean isInvalidGeocodeName(String name) {
        if (name == null) return true;
        String s = name.trim();
        if (s.isEmpty()) return true;
        String up = s.toUpperCase(Locale.US);
        return up.startsWith("GPS ")
            || "ไม่ระบุสถานที่".equals(s)
            || "UNKNOWN LOCATION".equals(up)
            || "UNKNOWN".equals(up);
    }

    public String getCachedGeocode(double lat, double lon, String lang) {
        String latK = String.format(Locale.US, "%.3f", lat);
        String lonK = String.format(Locale.US, "%.3f", lon);
        String langK = (lang != null && lang.toLowerCase(Locale.US).startsWith("th")) ? "th" : "en";
        synchronized (lock) {
            SQLiteDatabase db = getReadableDatabase();
            Cursor c = db.rawQuery(
                "SELECT location_name FROM geocode_cache WHERE lat_key=? AND lon_key=? AND lang=? LIMIT 1",
                new String[]{latK, lonK, langK}
            );
            try {
                if (c.moveToFirst()) {
                    String val = c.getString(0);
                    if (!isInvalidGeocodeName(val)) return val.trim();
                }
            } finally {
                c.close();
            }
        }
        return null;
    }

    public void saveCachedGeocode(double lat, double lon, String locationName, String lang) {
        if (isInvalidGeocodeName(locationName)) return;
        String latK = String.format(Locale.US, "%.3f", lat);
        String lonK = String.format(Locale.US, "%.3f", lon);
        String langK = (lang != null && lang.toLowerCase(Locale.US).startsWith("th")) ? "th" : "en";
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("lat_key", latK);
            cv.put("lon_key", lonK);
            cv.put("lang", langK);
            cv.put("location_name", locationName.trim());
            cv.put("tier", "standard");
            cv.put("version", 1);
            cv.put("updated_at", nowIso());
            db.insertWithOnConflict("geocode_cache", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
        }
    }

    public boolean confirmPoiGeocode(double lat, double lon, String poiName, String lang, String inputDir, String filePath) {
        if (isInvalidGeocodeName(poiName)) return false;
        String clean = poiName.trim();
        saveCachedGeocode(lat, lon, clean, lang);
        synchronized (lock) {
            SQLiteDatabase db = getWritableDatabase();
            String now = nowIso();
            ContentValues cv = new ContentValues();
            cv.put("location_name", clean);
            cv.put("updated_at", now);
            if (inputDir != null && !inputDir.isEmpty() && filePath != null && !filePath.isEmpty()) {
                db.update("photo_cache", cv, "input_dir=? AND file_path=?", new String[]{inputDir, filePath});
            }
            db.update(
                "photo_cache",
                cv,
                "gps_lat IS NOT NULL AND gps_lon IS NOT NULL AND ABS(gps_lat - ?) <= 0.0012 AND ABS(gps_lon - ?) <= 0.0012",
                new String[]{String.valueOf(lat), String.valueOf(lon)}
            );
        }
        return true;
    }
}
