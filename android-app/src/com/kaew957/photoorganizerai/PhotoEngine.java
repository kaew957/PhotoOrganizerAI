package com.kaew957.photoorganizerai;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Matrix;
import android.location.Address;
import android.location.Geocoder;
import android.media.ExifInterface;
import android.media.FaceDetector;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.StatFs;
import android.os.storage.StorageManager;
import android.os.storage.StorageVolume;
import android.provider.DocumentsContract;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

public class PhotoEngine {

    public static final String CAT_BEST = "1_Best_Picks";
    public static final String CAT_SET = "2_Review_Sets";
    public static final String CAT_DUP = "3_Duplicates";
    public static final String CAT_BLUR = "4_Blurry_or_ClosedEyes";
    public static final String[] ALL_CATS = new String[]{CAT_BLUR, CAT_DUP, CAT_SET, CAT_BEST};

    private static final Set<String> SUPPORTED_EXT = CloudManager.SUPPORTED_IMAGE_EXT;
    private static final long TRASH_RETENTION_MS = 30L * 24L * 3600L * 1000L;
    private static final int PHASH_MAX_DISTANCE = 3;
    private static final double DUP_SIMILARITY_THRESHOLD = 0.96;
    private static final double DUP_MAX_AR_DIFF = 0.06;
    private static final double SIMILARITY_THRESHOLD = 0.90;
    private static final long DEFAULT_MAX_TIME_GAP_MS = 20L * 60L * 1000L; // 20 minutes default
    private static final long PER_FILE_TIMEOUT_MS = 12_000L; // 12s per-file guard for 108MP/200MP/corrupt files

    public interface ProgressListener {
        void onNotificationUpdate(String title, String text, int progressPct, boolean ongoing);
    }

    public static class PhotoItem {
        public String path;
        public String filename;
        public long fileSize;
        public long mtimeMs;
        public long capturedMs;
        public int width;
        public int height;
        public boolean blurDone;
        public double sharpness;
        public double centerSharpness;
        public double borderSharpness;
        public double subjectSharpness;
        public double edgeSharpness;
        public double motionRatio = 1.0;
        public double bokehScore;
        public double borderFlatRatio;
        public double borderWhiteRatio;
        public double borderStd = 25.0;
        public boolean nightBokehOrbs;
        public boolean hasBokehSubject;
        public boolean isLandscapeScene;
        public String blurType = "sharp";
        public String blurTypeLabel = "";
        public double exposureScore;
        public double contrastScore;
        public String phash;
        public float[] embedding;
        public String category = "";
        public String destinationPath = "";
        public String rejectReason = "";
        public Integer setId;
        public int setRank;
        public int setSize;
        public Integer dupGroupId;
        public int dupGroupSize;
        public String duplicateOf = "";
        public int starRating;
        public String recommendNote = "";
        public String bestInSetName = "";
        public Double similarityToBest;
        public double qualityScore;
        public Double gpsLat;
        public Double gpsLon;
        public String locationName = "";
        public int facesDetected = 0;
        public String personLabels = "";
        public String timestampSource = "";

        public String activePath() {
            if (destinationPath != null && !destinationPath.isEmpty() && new File(destinationPath).isFile()) {
                return destinationPath;
            }
            return path;
        }
    }

    private final Context appContext;
    private final CacheDb db;
    private final File trashDir;
    private final Object stateLock = new Object();
    private ProgressListener progressListener;
    private CloudManager cloudManager;

    public void setCloudManager(CloudManager cm) {
        this.cloudManager = cm;
    }

    // Live scan state
    private volatile String runState = "idle"; // idle | running | paused | stopping
    private volatile double progress = 0.0;
    private volatile String statusMessage = "Ready — select a photo folder and tap Start";
    private volatile String lastError = "";
    private volatile String currentInputDir = "";
    private volatile String currentOutputDir = defaultOutputDir();
    private final AtomicBoolean pauseFlag = new AtomicBoolean(false);
    private final AtomicBoolean stopFlag = new AtomicBoolean(false);
    private Thread workerThread;
    private volatile JSONObject lastScanParams = null;
    private final ExecutorService fileTaskPool = Executors.newCachedThreadPool(new ThreadFactory() {
        @Override
        public Thread newThread(Runnable r) {
            Thread t = new Thread(r, "PhotoFileTask");
            t.setDaemon(true);
            return t;
        }
    });

    private <T> T runWithFileTimeout(Callable<T> task, long timeoutMs, T fallback) {
        Future<T> fut = null;
        try {
            fut = fileTaskPool.submit(task);
            return fut.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (TimeoutException te) {
            if (fut != null) fut.cancel(true);
            return fallback;
        } catch (Throwable err) {
            if (fut != null) fut.cancel(true);
            return fallback;
        }
    }

    private int cntBest = 0, cntSet = 0, cntDup = 0, cntBlur = 0;
    private final List<PhotoItem> recentSortedLog = new ArrayList<>();

    // Real-time scan telemetry (pause-aware elapsed time + EMA speed + ETA + finish time)
    private boolean teleActive = false;
    private boolean telePaused = false;
    private boolean teleCompleted = false;
    private boolean teleCancelled = false;
    private double teleAccumSec = 0.0;
    private long teleRunStartNs = 0L;
    private int teleTotalItems = 0;
    private double teleProcessed = 0.0;
    private double teleEmaSpeed = -1.0;
    private double teleLastSampleSec = 0.0;
    private double teleLastSampleProc = 0.0;
    private double teleFinishedWallSec = 0.0;
    private static final double TELE_EMA_ALPHA = 0.25;
    private static final double TELE_MIN_SAMPLE_SEC = 0.5;
    private final java.util.concurrent.atomic.AtomicLong galleryVersion = new java.util.concurrent.atomic.AtomicLong(0);

    // Non-blocking background bulk delete/trash progress
    private volatile boolean bulkActive = false;
    private volatile int bulkProcessed = 0;
    private volatile int bulkTotal = 0;
    private volatile String bulkMessage = "";
    private volatile long bulkDoneId = 0;
    private volatile String bulkDoneMessage = "";

    private final Map<String, LinkedHashMap<String, PhotoItem>> galleryItems = new HashMap<>();
    private final Map<String, Set<String>> checkedKeys = new HashMap<>();
    private String lastUndoType = "";
    private String lastUndoLabel = "";
    private final List<Long> lastUndoTrashIds = new ArrayList<>();
    private final List<String[]> lastUndoMoves = new ArrayList<>();
    // Only folders imported during the CURRENT app session show up as quick chips on Scan screen;
    // automatically cleared whenever MainActivity opens fresh (past scans remain in History!).
    private static final Set<String> sessionImportedPaths = Collections.synchronizedSet(new HashSet<String>());
    private static final java.util.concurrent.atomic.AtomicLong externalImportVersion = new java.util.concurrent.atomic.AtomicLong(0);
    private static final java.util.concurrent.atomic.AtomicLong syncVersion = new java.util.concurrent.atomic.AtomicLong(0);

    public static long bumpSyncVersion() {
        return syncVersion.incrementAndGet();
    }

    public static long getSyncVersion() {
        return syncVersion.get();
    }

    public boolean isAllowedMediaPath(String filePath, boolean allowVideo) {
        if (filePath == null || filePath.trim().isEmpty() || filePath.indexOf('\0') >= 0) return false;
        try {
            File f = new File(filePath).getCanonicalFile();
            if (!f.isFile()) return false;
            String lower = f.getName().toLowerCase(Locale.US);
            boolean okExt = isSupportedImage(f) || (allowVideo && (lower.endsWith(".mov") || lower.endsWith(".mp4")));
            if (!okExt) return false;
            String canonical = f.getAbsolutePath();
            // Block app-private / system directories (e.g. /data/data, /etc, /proc, /.ssh)
            if (canonical.startsWith("/data/") || canonical.startsWith("/etc/") || canonical.startsWith("/proc/")
                || canonical.startsWith("/sys/") || canonical.contains("/.ssh/")) {
                return false;
            }
            return canonical.startsWith("/storage/") || canonical.startsWith("/sdcard/")
                || (trashDir != null && canonical.startsWith(trashDir.getCanonicalPath()));
        } catch (Exception e) {
            return false;
        }
    }
    private static volatile String lastImportedPath = "";
    private static volatile String lastImportedLabel = "";

    public static void markSessionImport(File dir) {
        if (dir != null) {
            sessionImportedPaths.add(dir.getAbsolutePath());
            lastImportedPath = dir.getAbsolutePath();
            lastImportedLabel = dir.getName();
            externalImportVersion.incrementAndGet();
        }
    }

    public static void clearSessionImports() {
        sessionImportedPaths.clear();
        lastImportedPath = "";
        lastImportedLabel = "";
        externalImportVersion.incrementAndGet();
    }

    public JSONObject dismissSessionImport(String path) throws Exception {
        if (path != null && !path.trim().isEmpty()) {
            sessionImportedPaths.remove(path.trim());
        } else {
            sessionImportedPaths.clear();
        }
        externalImportVersion.incrementAndGet();
        return new JSONObject().put("ok", true).put("message", "ซ่อนป้ายนำเข้าแล้ว");
    }

    // Bounded LRU JPEG thumbnail cache
    private final LinkedHashMap<String, byte[]> thumbCache = new LinkedHashMap<String, byte[]>(120, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, byte[]> eldest) {
            return size() > 140;
        }
    };

    public PhotoEngine(Context context) {
        this.appContext = context.getApplicationContext();
        this.db = new CacheDb(this.appContext);
        File docs = new File(Environment.getExternalStorageDirectory(), "Documents");
        this.trashDir = new File(docs, "PhotoOrganizerAI_Trash");
        for (String cat : ALL_CATS) {
            galleryItems.put(cat, new LinkedHashMap<String, PhotoItem>());
            checkedKeys.put(cat, new HashSet<String>());
        }
        int purged = purgeExpiredTrash();
        if (purged > 0) {
            statusMessage = "ล้างไฟล์ในถังขยะที่ครบ 30 วันอัตโนมัติแล้ว " + purged + " ไฟล์";
        }
    }

    public void setProgressListener(ProgressListener listener) {
        this.progressListener = listener;
    }

    public static String defaultOutputDir() {
        File docs = new File(Environment.getExternalStorageDirectory(), "Documents");
        return new File(docs, "PhotoOrganizerAI_Output").getAbsolutePath();
    }

    public static File externalImportRoot() {
        File docs = new File(Environment.getExternalStorageDirectory(), "Documents");
        File root = new File(docs, "PhotoOrganizerAI_External");
        if (!root.exists()) root.mkdirs();
        return root;
    }

    // ------------------------------------------------------------------
    // External Storage (USB OTG / SSD / Flash Drive / HDD / SD Card)
    // & Cross-Device Import (iPhone / iPad / PC / Mac / WebDAV)
    // ------------------------------------------------------------------
    public JSONObject getExternalDrivesJson() throws Exception {
        JSONArray arr = new JSONArray();
        Set<String> seen = new HashSet<>();

        // 1. Discover mounted removable volumes via StorageManager (API 24+) or /storage fallback (API 23)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                StorageManager sm = (StorageManager) appContext.getSystemService(Context.STORAGE_SERVICE);
                if (sm != null) {
                    List<StorageVolume> vols = sm.getStorageVolumes();
                    for (StorageVolume vol : vols) {
                        if (vol == null || !vol.isRemovable()) continue;
                        File dir = null;
                        if (Build.VERSION.SDK_INT >= 30) {
                            dir = vol.getDirectory();
                        } else if (vol.getUuid() != null) {
                            dir = new File("/storage/" + vol.getUuid());
                        }
                        if (dir == null || !dir.isDirectory()) continue;
                        String abs = dir.getAbsolutePath();
                        if (!seen.add(abs)) continue;
                        String desc = vol.getDescription(appContext);
                        if (desc == null || desc.trim().isEmpty()) desc = "USB / SSD (" + dir.getName() + ")";
                        arr.put(buildDriveJson(desc, dir, true, "usb"));
                    }
                }
            } else {
                File storageRoot = new File("/storage");
                File[] entries = storageRoot.listFiles();
                if (entries != null) {
                    for (File dir : entries) {
                        String n = dir.getName();
                        if (!dir.isDirectory() || "emulated".equals(n) || "self".equals(n) || n.startsWith(".")) continue;
                        if (seen.add(dir.getAbsolutePath())) {
                            arr.put(buildDriveJson("USB / SD (" + n + ")", dir, true, "usb"));
                        }
                    }
                }
            }
        } catch (Exception ignored) {}

        // 2. Also list imported cross-device folders (including per-batch subfolders under each device!)
        File impRoot = externalImportRoot();
        File[] impDirs = impRoot.listFiles();
        if (impDirs != null) {
            Arrays.sort(impDirs, new Comparator<File>() {
                @Override
                public int compare(File a, File b) {
                    return Long.compare(b.lastModified(), a.lastModified());
                }
            });
            for (File d : impDirs) {
                if (!d.isDirectory() || d.getName().startsWith(".")) continue;
                // Check if device folder has timestamped batch subfolders (e.g. iPad/20261211_2150)
                File[] subDirs = d.listFiles();
                List<File> batchSubs = new ArrayList<>();
                if (subDirs != null) {
                    for (File sd : subDirs) {
                        if (sd.isDirectory() && !sd.getName().startsWith(".") && countImagesQuick(sd, 0) > 0) {
                            batchSubs.add(sd);
                        }
                    }
                }
                if (!batchSubs.isEmpty()) {
                    Collections.sort(batchSubs, new Comparator<File>() {
                        @Override
                        public int compare(File a, File b) {
                            return Long.compare(b.lastModified(), a.lastModified());
                        }
                    });
                    for (File sd : batchSubs) {
                        if (seen.add(sd.getAbsolutePath())) {
                            arr.put(buildDriveJson("นำเข้า: " + d.getName() + "/" + sd.getName(), sd, false, "imported"));
                        }
                    }
                } else if (countImagesQuick(d, 0) > 0 && seen.add(d.getAbsolutePath())) {
                    arr.put(buildDriveJson("นำเข้า: " + d.getName(), d, false, "imported"));
                }
            }
        }

        JSONObject out = new JSONObject();
        out.put("drives", arr);
        out.put("has_android_saf", true);
        return out;
    }

    private JSONObject buildDriveJson(String name, File dir, boolean removable, String sourceType) throws Exception {
        String freeFmt = "";
        String totalFmt = "";
        try {
            StatFs sf = new StatFs(dir.getAbsolutePath());
            freeFmt = formatBytes(sf.getAvailableBytes());
            totalFmt = formatBytes(sf.getTotalBytes());
        } catch (Exception ignored) {}
        int cnt = countImagesQuick(dir, 0);
        JSONObject o = new JSONObject();
        o.put("name", name);
        o.put("path", dir.getAbsolutePath());
        o.put("removable", removable);
        o.put("source_type", sourceType);
        o.put("active_in_session", removable || sessionImportedPaths.contains(dir.getAbsolutePath()));
        o.put("free_fmt", freeFmt);
        o.put("total_fmt", totalFmt);
        o.put("photo_count", cnt);
        return o;
    }

    public JSONObject clearImportedFolder(String reqPath) throws Exception {
        JSONObject resp = new JSONObject();
        File impRoot = externalImportRoot();
        String rootCanon = impRoot.getCanonicalPath();
        int removedDirs = 0;
        if (reqPath != null && !reqPath.trim().isEmpty()) {
            File target = new File(reqPath.trim());
            if (target.exists() && target.getCanonicalPath().startsWith(rootCanon + File.separator)) {
                deleteRecursive(target);
                sessionImportedPaths.remove(target.getAbsolutePath());
                removedDirs = 1;
            }
        } else {
            File[] children = impRoot.listFiles();
            if (children != null) {
                for (File c : children) {
                    if (c.isDirectory() && !c.getName().startsWith(".")) {
                        deleteRecursive(c);
                        removedDirs++;
                    }
                }
            }
            sessionImportedPaths.clear();
        }
        resp.put("ok", true);
        resp.put("removed", removedDirs);
        resp.put("message", removedDirs > 0 ? ("ล้างโฟลเดอร์นำเข้าแล้ว " + removedDirs + " รายการ") : "ไม่มีโฟลเดอร์นำเข้าค้างอยู่");
        return resp;
    }

    private static void deleteRecursive(File f) {
        if (f == null || !f.exists()) return;
        if (f.isDirectory()) {
            File[] ch = f.listFiles();
            if (ch != null) {
                for (File c : ch) deleteRecursive(c);
            }
        }
        f.delete();
    }

    private static final class CountResult {
        int count;
        boolean approx;
    }

    private static String formatPhotoCountLabel(int count, boolean approx) {
        String num = String.format(Locale.US, "%,d", Math.max(0, count));
        return approx ? ("~" + num + "+ photos") : (num + " photos");
    }

    private static CountResult countImagesWithBudget(File dir, int depth, int maxDepth, long deadlineMs, int maxCount) {
        CountResult res = new CountResult();
        countImagesRecursive(dir, depth, maxDepth, deadlineMs, maxCount, res);
        return res;
    }

    private static void countImagesRecursive(File dir, int depth, int maxDepth, long deadlineMs, int maxCount, CountResult res) {
        if (dir == null || !dir.isDirectory()) return;
        if (deadlineMs > 0 && System.currentTimeMillis() > deadlineMs) {
            res.approx = true;
            return;
        }
        File[] children = dir.listFiles();
        if (children == null) return;
        for (File c : children) {
            if (deadlineMs > 0 && (res.count & 63) == 63 && System.currentTimeMillis() > deadlineMs) {
                res.approx = true;
                return;
            }
            String n = c.getName();
            if (n.startsWith(".")) continue;
            String nl = n.toLowerCase(Locale.US);
            if ("_photoorganizer_output".equals(nl) || "_trash_30days".equals(nl)
                || "photoorganizerai_output".equals(nl) || "photoorganizerai_trash".equals(nl)) continue;
            if (c.isFile() && isSupportedImage(c)) {
                res.count++;
                if (res.count >= maxCount) {
                    res.approx = true;
                    return;
                }
            } else if (c.isDirectory()) {
                if (depth < maxDepth) {
                    countImagesRecursive(c, depth + 1, maxDepth, deadlineMs, maxCount, res);
                    if (res.count >= maxCount || (deadlineMs > 0 && System.currentTimeMillis() > deadlineMs)) {
                        res.approx = true;
                        return;
                    }
                } else {
                    res.approx = true;
                }
            }
        }
    }

    private static int countImagesQuick(File dir, int depth) {
        return countImagesWithBudget(dir, depth, 6, System.currentTimeMillis() + 200L, 99999).count;
    }

    public static String resolveDirectPathFromTreeUri(Uri treeUri) {
        try {
            String docId = DocumentsContract.getTreeDocumentId(treeUri);
            if (docId == null) return null;
            int colon = docId.indexOf(':');
            if (colon <= 0) return null;
            String volId = docId.substring(0, colon);
            String rel = docId.substring(colon + 1);
            File base;
            if ("primary".equalsIgnoreCase(volId)) {
                base = Environment.getExternalStorageDirectory();
            } else {
                base = new File("/storage/" + volId);
            }
            File target = rel.isEmpty() ? base : new File(base, rel);
            if (target.isDirectory() && target.canRead() && target.listFiles() != null) {
                return target.getAbsolutePath();
            }
        } catch (Exception ignored) {}
        return null;
    }

    public static int importSafTreeToFolder(Context ctx, Uri treeUri, File targetDir, int maxFiles) {
        if (!targetDir.exists()) targetDir.mkdirs();
        ContentResolver cr = ctx.getContentResolver();
        String rootDocId = DocumentsContract.getTreeDocumentId(treeUri);
        return copySafChildrenRecursive(cr, treeUri, rootDocId, targetDir, 0, maxFiles);
    }

    private static int copySafChildrenRecursive(ContentResolver cr, Uri treeUri, String parentDocId,
                                                File targetDir, int importedSoFar, int maxFiles) {
        if (importedSoFar >= maxFiles) return importedSoFar;
        Uri childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, parentDocId);
        String[] proj = new String[]{
            DocumentsContract.Document.COLUMN_DOCUMENT_ID,
            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE
        };
        Cursor c = null;
        try {
            c = cr.query(childrenUri, proj, null, null, null);
            if (c == null) return importedSoFar;
            while (c.moveToNext() && importedSoFar < maxFiles) {
                String docId = c.getString(0);
                String name = c.getString(1);
                String mime = c.getString(2);
                if (name == null || name.startsWith(".")) continue;
                if (DocumentsContract.Document.MIME_TYPE_DIR.equals(mime)) {
                    importedSoFar = copySafChildrenRecursive(cr, treeUri, docId, targetDir, importedSoFar, maxFiles);
                } else {
                    String lower = name.toLowerCase(Locale.US);
                    if (lower.endsWith(".jpg") || lower.endsWith(".jpeg") || lower.endsWith(".png") || lower.endsWith(".webp")) {
                        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, docId);
                        File dest = new File(targetDir, sanitizeName(name));
                        if (!dest.exists()) {
                            try (InputStream in = cr.openInputStream(docUri);
                                 FileOutputStream out = new FileOutputStream(dest)) {
                                if (in != null) {
                                    byte[] buf = new byte[65536];
                                    int n;
                                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                                    importedSoFar++;
                                }
                            } catch (Exception ignored) {}
                        } else {
                            importedSoFar++;
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) c.close();
        }
        return importedSoFar;
    }

    public JSONObject saveUploadedPhoto(String device, String folder, String filename, byte[] data) throws Exception {
        File importRootCanon = externalImportRoot().getCanonicalFile();
        String importRootPath = importRootCanon.getPath();
        String importRootPrefix = importRootPath.endsWith(File.separator) ? importRootPath : (importRootPath + File.separator);

        String safeDev = sanitizeName(device == null || device.trim().isEmpty() ? "External" : device.trim());
        File topDevDir = new File(importRootCanon, safeDev);
        File topDevCanon = topDevDir.getCanonicalFile();
        if (!topDevCanon.getPath().startsWith(importRootPrefix)) {
            throw new SecurityException("Invalid device path");
        }
        File targetDir = topDevCanon;
        if (folder != null && !folder.trim().isEmpty()) {
            targetDir = new File(targetDir, sanitizeName(folder.trim()));
        }
        File targetCanon = targetDir.getCanonicalFile();
        String targetCanonPath = targetCanon.getPath();
        if (!targetCanonPath.startsWith(importRootPrefix)) {
            throw new SecurityException("Invalid folder path");
        }
        if (!targetCanon.exists()) targetCanon.mkdirs();
        markSessionImport(targetCanon);
        if (!targetCanonPath.equals(topDevCanon.getPath())) {
            sessionImportedPaths.add(topDevCanon.getPath());
        }
        String safeName = sanitizeName(filename == null || filename.trim().isEmpty() ? ("photo_" + System.currentTimeMillis() + ".jpg") : new File(filename).getName());
        safeName = ensureImageExtension(safeName, data);
        File dest = uniqueFile(targetCanon, safeName);
        String targetPrefix = targetCanonPath.endsWith(File.separator) ? targetCanonPath : (targetCanonPath + File.separator);
        if (!dest.getCanonicalPath().startsWith(targetPrefix)) {
            throw new SecurityException("Invalid upload file path");
        }
        try (FileOutputStream fos = new FileOutputStream(dest)) {
            fos.write(data);
        }
        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("saved_path", dest.getCanonicalPath());
        resp.put("folder_path", targetCanonPath);
        return resp;
    }

    private static String ensureImageExtension(String name, byte[] data) {
        int dot = name.lastIndexOf('.');
        if (dot > 0 && SUPPORTED_EXT.contains(name.substring(dot).toLowerCase(Locale.US))) {
            return name;
        }
        String ext = ".jpg";
        if (data != null && data.length >= 12) {
            if ((data[0] & 0xFF) == 0x89 && data[1] == 0x50 && data[2] == 0x4E && data[3] == 0x47) {
                ext = ".png";
            } else if (data[0] == 'R' && data[1] == 'I' && data[2] == 'F' && data[3] == 'F'
                && data[8] == 'W' && data[9] == 'E' && data[10] == 'B' && data[11] == 'P') {
                ext = ".webp";
            } else if (data[4] == 'f' && data[5] == 't' && data[6] == 'y' && data[7] == 'p') {
                String brand = new String(data, 8, 4, StandardCharsets.US_ASCII).toLowerCase(Locale.US);
                if (brand.startsWith("hei") || brand.startsWith("mif") || brand.startsWith("msf")) {
                    ext = ".heic";
                }
            }
        }
        return name + ext;
    }

    private static boolean isSsrfBlockedAddress(InetAddress addr) {
        if (addr == null) return true;
        if (addr.isLoopbackAddress() || addr.isAnyLocalAddress() || addr.isLinkLocalAddress() || addr.isMulticastAddress()) {
            return true;
        }
        String ip = addr.getHostAddress();
        if (ip != null) {
            int pct = ip.indexOf('%');
            if (pct >= 0) ip = ip.substring(0, pct);
            if ("169.254.169.254".equals(ip) || "169.254.170.2".equals(ip) || "100.100.100.200".equals(ip)) {
                return true;
            }
        }
        return false;
    }

    public static String validateRemotePullUrl(String rawUrl) throws Exception {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            throw new SecurityException("URL ว่างเปล่า");
        }
        String trimmed = rawUrl.trim();
        URL u = new URL(trimmed);
        String scheme = u.getProtocol() != null ? u.getProtocol().toLowerCase(Locale.US) : "";
        if (!"http".equals(scheme) && !"https".equals(scheme)) {
            throw new SecurityException("URL ต้องขึ้นต้นด้วย http:// หรือ https://");
        }
        if (u.getUserInfo() != null && !u.getUserInfo().isEmpty()) {
            throw new SecurityException("บล็อก URL ที่มีข้อมูลรับรองฝังอยู่");
        }
        String host = u.getHost() != null ? u.getHost().trim().toLowerCase(Locale.US) : "";
        if (host.isEmpty() || "localhost".equals(host) || host.endsWith(".localhost") || host.endsWith(".internal")
                || "metadata.google.internal".equals(host) || "metadata".equals(host)) {
            throw new SecurityException("บล็อกโฮสต์ภายใน/metadata เพื่อป้องกัน SSRF: " + host);
        }
        InetAddress[] addrs = InetAddress.getAllByName(host);
        if (addrs == null || addrs.length == 0) {
            throw new SecurityException("ไม่พบ IP ของโฮสต์: " + host);
        }
        for (InetAddress addr : addrs) {
            if (isSsrfBlockedAddress(addr)) {
                throw new SecurityException("บล็อก IP ภายใน/metadata เพื่อป้องกัน SSRF: " + addr.getHostAddress());
            }
        }
        return trimmed;
    }

    private static boolean isSameOriginUrl(URL baseObj, URL cand) {
        if (baseObj == null || cand == null) return false;
        String s1 = baseObj.getProtocol() != null ? baseObj.getProtocol().toLowerCase(Locale.US) : "";
        String s2 = cand.getProtocol() != null ? cand.getProtocol().toLowerCase(Locale.US) : "";
        String h1 = baseObj.getHost() != null ? baseObj.getHost().toLowerCase(Locale.US) : "";
        String h2 = cand.getHost() != null ? cand.getHost().toLowerCase(Locale.US) : "";
        int p1 = baseObj.getPort() > 0 ? baseObj.getPort() : baseObj.getDefaultPort();
        int p2 = cand.getPort() > 0 ? cand.getPort() : cand.getDefaultPort();
        return s1.equals(s2) && h1.equals(h2) && p1 == p2;
    }

    public JSONObject pullFromRemoteHttp(String baseUrl, String username, String password, String deviceName) throws Exception {
        JSONObject resp = new JSONObject();
        try {
            baseUrl = validateRemotePullUrl(baseUrl);
        } catch (Exception secExc) {
            resp.put("ok", false);
            resp.put("security_alert", true);
            resp.put("message", secExc.getMessage() != null ? secExc.getMessage() : "Blocked unsafe URL");
            return resp;
        }
        if (!baseUrl.endsWith("/")) baseUrl = baseUrl + "/";

        String authHeader = null;
        if (username != null && !username.isEmpty()) {
            String raw = username + ":" + (password == null ? "" : password);
            authHeader = "Basic " + Base64.encodeToString(raw.getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
        }

        List<String[]> imageUrls = new ArrayList<>();
        URL baseObj = new URL(baseUrl);

        // Try WebDAV PROPFIND first, then fallback to standard HTTP GET HTML index (redirects disabled for SSRF defense)
        boolean listed = false;
        try {
            HttpURLConnection conn = (HttpURLConnection) baseObj.openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setRequestMethod("PROPFIND");
            conn.setRequestProperty("Depth", "1");
            conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.1");
            if (authHeader != null) conn.setRequestProperty("Authorization", authHeader);
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(12000);
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                String xml = readStreamToString(conn.getInputStream());
                Matcher m = Pattern.compile("<[^>]*href[^>]*>([^<]+)</[^>]*href>", Pattern.CASE_INSENSITIVE).matcher(xml);
                while (m.find()) {
                    addRemoteImageCandidate(baseObj, m.group(1).trim(), imageUrls);
                }
                listed = true;
            }
            conn.disconnect();
        } catch (Exception ignored) {}

        if (!listed) {
            try {
                HttpURLConnection conn = (HttpURLConnection) baseObj.openConnection();
                conn.setInstanceFollowRedirects(false);
                conn.setRequestMethod("GET");
                conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.1");
                if (authHeader != null) conn.setRequestProperty("Authorization", authHeader);
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(12000);
                int code = conn.getResponseCode();
                if (code >= 200 && code < 300) {
                    String html = readStreamToString(conn.getInputStream());
                    Matcher m = Pattern.compile("href=[\"']([^\"']+)[\"']", Pattern.CASE_INSENSITIVE).matcher(html);
                    while (m.find()) {
                        addRemoteImageCandidate(baseObj, m.group(1).trim(), imageUrls);
                    }
                } else {
                    resp.put("ok", false);
                    resp.put("message", "เซิร์ฟเวอร์ตอบกลับ HTTP " + code);
                    return resp;
                }
                conn.disconnect();
            } catch (Exception exc) {
                resp.put("ok", false);
                resp.put("message", "เชื่อมต่อไม่สำเร็จ: " + exc.getMessage());
                return resp;
            }
        }

        if (imageUrls.isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "ไม่พบไฟล์รูปภาพที่ URL นี้ (ตรวจสอบว่าเปิดแชร์ WebDAV หรือ HTTP directory แล้ว)");
            return resp;
        }

        String safeDev = SecurityHelper.sanitizeFilename(deviceName == null || deviceName.trim().isEmpty() ? "PC_Mac" : deviceName.trim(), "PC_Mac");
        File targetDir = new File(externalImportRoot(), safeDev);
        if (!targetDir.exists()) targetDir.mkdirs();
        markSessionImport(targetDir);

        int downloaded = 0;
        int limit = Math.min(500, imageUrls.size());
        for (int i = 0; i < limit; i++) {
            String[] pair = imageUrls.get(i);
            try {
                URL itemUrl = new URL(pair[0]);
                if (!isSameOriginUrl(baseObj, itemUrl)) continue;
                HttpURLConnection c = (HttpURLConnection) itemUrl.openConnection();
                c.setInstanceFollowRedirects(false);
                c.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.1");
                if (authHeader != null) c.setRequestProperty("Authorization", authHeader);
                c.setConnectTimeout(10000);
                c.setReadTimeout(20000);
                if (c.getResponseCode() == 200) {
                    long contentLen = c.getContentLengthLong();
                    if (contentLen > SecurityHelper.MAX_IMAGE_FILE_BYTES) {
                        c.disconnect();
                        continue;
                    }
                    String cleanFile = SecurityHelper.sanitizeFilename(pair[1], "remote_" + i + ".jpg");
                    File dest = new File(targetDir, cleanFile);
                    byte[] header = new byte[32];
                    int hdrRead = 0;
                    long totalBytes = 0L;
                    boolean validImg = false;
                    try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(dest)) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = in.read(buf)) > 0) {
                            if (hdrRead < header.length) {
                                int cpLen = Math.min(n, header.length - hdrRead);
                                System.arraycopy(buf, 0, header, hdrRead, cpLen);
                                hdrRead += cpLen;
                                if (hdrRead >= 12) {
                                    validImg = SecurityHelper.isValidImageMagicBytes(header);
                                    if (!validImg) break;
                                }
                            }
                            totalBytes += n;
                            if (totalBytes > SecurityHelper.MAX_IMAGE_FILE_BYTES) {
                                validImg = false;
                                break;
                            }
                            out.write(buf, 0, n);
                        }
                    }
                    if (!validImg || totalBytes <= 0) {
                        dest.delete();
                    } else {
                        downloaded++;
                    }
                }
                c.disconnect();
            } catch (Exception ignored) {}
        }

        resp.put("ok", true);
        resp.put("downloaded", downloaded);
        resp.put("folder_path", targetDir.getAbsolutePath());
        resp.put("message", "ดึงรูปจาก " + safeDev + " สำเร็จ " + downloaded + " รูป");
        return resp;
    }

    private static void addRemoteImageCandidate(URL baseUrl, String href, List<String[]> out) {
        try {
            URL full = new URL(baseUrl, href);
            if (!isSameOriginUrl(baseUrl, full)) return;
            String path = URLDecoder.decode(full.getPath(), "UTF-8");
            String name = new File(path).getName();
            if (CloudManager.isSupportedImageName(name)) {
                out.add(new String[]{full.toString(), name});
            }
        } catch (Exception ignored) {}
    }

    private static String readStreamToString(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) baos.write(buf, 0, n);
        return baos.toString("UTF-8");
    }

    private static String sanitizeName(String s) {
        if (s == null) return "item";
        String clean = s.replaceAll("[\\\\/:*?\"<>|]", "_").trim();
        if (clean.isEmpty() || ".".equals(clean) || "..".equals(clean)) {
            clean = "item";
        }
        return clean.length() > 80 ? clean.substring(0, 80) : clean;
    }

    public static String formatBytes(long bytes) {
        double v = Math.max(0, bytes);
        String[] units = {"B", "KB", "MB", "GB", "TB"};
        for (String u : units) {
            if (v < 1024.0 || "TB".equals(u)) {
                if ("B".equals(u)) return ((long) v) + " B";
                return String.format(Locale.US, "%.2f %s", v, u);
            }
            v /= 1024.0;
        }
        return String.format(Locale.US, "%.2f TB", v);
    }

    private static final Pattern RENAMED_IMG_PREFIX_RE = Pattern.compile("^(?:img|pxl|photo)[_-]?\\d{8}", Pattern.CASE_INSENSITIVE);
    private static final Set<Integer> COMMON_SCREEN_SHORT_SIDES = new HashSet<>(Arrays.asList(
        480, 540, 640, 720, 750, 828, 900, 1080, 1125, 1170, 1179,
        1200, 1220, 1242, 1280, 1284, 1290, 1320, 1440, 1600, 2160
    ));

    public static boolean isLikelyScreenshotByMetadata(File f, int width, int height) {
        if (isExcludedScreenshot(f)) return true;
        if (f == null || !f.isFile()) return false;
        String name = f.getName();
        String nameLow = name.toLowerCase(Locale.US);
        boolean hasCameraExif = false;
        try {
            ExifInterface exif = new ExifInterface(f.getAbsolutePath());
            String sw = exif.getAttribute(ExifInterface.TAG_SOFTWARE);
            String desc = exif.getAttribute(ExifInterface.TAG_IMAGE_DESCRIPTION);
            String uc = exif.getAttribute(ExifInterface.TAG_USER_COMMENT);
            String metaJoined = ((sw == null ? "" : sw) + " " + (desc == null ? "" : desc) + " " + (uc == null ? "" : uc)).toLowerCase(Locale.US);
            if (metaJoined.contains("screenshot") || metaJoined.contains("screencap")
                    || metaJoined.contains("screen_shot") || metaJoined.contains("systemui")
                    || metaJoined.contains("snip")) {
                return true;
            }
            String make = exif.getAttribute(ExifInterface.TAG_MAKE);
            String model = exif.getAttribute(ExifInterface.TAG_MODEL);
            String exp = exif.getAttribute(ExifInterface.TAG_EXPOSURE_TIME);
            String fnum = exif.getAttribute(ExifInterface.TAG_F_NUMBER);
            String iso = exif.getAttribute(ExifInterface.TAG_ISO_SPEED_RATINGS);
            String focal = exif.getAttribute(ExifInterface.TAG_FOCAL_LENGTH);
            if ((make != null && !make.trim().isEmpty())
                    || (model != null && !model.trim().isEmpty())
                    || (exp != null && !exp.trim().isEmpty() && !"0".equals(exp.trim()))
                    || (fnum != null && !fnum.trim().isEmpty() && !"0".equals(fnum.trim()))
                    || (iso != null && !iso.trim().isEmpty() && !"0".equals(iso.trim()))
                    || (focal != null && !focal.trim().isEmpty() && !"0".equals(focal.trim()))) {
                hasCameraExif = true;
            }
        } catch (Exception ignored) {}
        if (hasCameraExif) return false;
        if (width > 0 && height > 0) {
            int longSide = Math.max(width, height);
            int shortSide = Math.min(width, height);
            if (shortSide > 0) {
                double aspect = (double) longSide / (double) shortSide;
                boolean isRenamedImg = RENAMED_IMG_PREFIX_RE.matcher(name).find();
                boolean isScreenWidth = COMMON_SCREEN_SHORT_SIDES.contains(shortSide);
                boolean isPng = nameLow.endsWith(".png");
                if (aspect >= 1.72 && (isRenamedImg || isScreenWidth || isPng)) {
                    return true;
                }
                if (isPng && isScreenWidth && aspect >= 1.55) {
                    return true;
                }
            }
        }
        return false;
    }

    public static boolean isExcludedScreenshot(File f) {
        if (f == null) return false;
        String name = f.getName().toLowerCase(Locale.US);
        if (name.contains("screenshot") || name.contains("screen_shot") || name.contains("screen-shot")
                || name.contains("screenrecord") || name.contains("screen_record")
                || name.contains("ภาพหน้าจอ") || name.contains("สกรีนช็อต")) {
            return true;
        }
        String pathLow = f.getAbsolutePath().replace('\\', '/').toLowerCase(Locale.US);
        return pathLow.contains("/screenshots/") || pathLow.contains("/screenshot/")
                || pathLow.contains("/screen_shot/") || pathLow.contains("/screen captures/");
    }

    public static boolean isSupportedImage(File f) {
        if (f == null || !f.isFile()) return false;
        String name = f.getName();
        if (name.startsWith(".")) return false;
        if (isExcludedScreenshot(f)) return false;
        int dot = name.lastIndexOf('.');
        if (dot < 0) return false;
        return SUPPORTED_EXT.contains(name.substring(dot).toLowerCase(Locale.US));
    }

    private void notifyService(String text, double frac, boolean ongoing) {
        ProgressListener l = this.progressListener;
        if (l != null) {
            int pct = Math.max(0, Math.min(100, (int) Math.round(frac * 100.0)));
            l.onNotificationUpdate("PhotoOrganizerAI", text, pct, ongoing);
        }
    }

    // ------------------------------------------------------------------
    // Quick Folders & Browser (All Device Albums on Android)
    // ------------------------------------------------------------------
    private static void discoverMediaSubfolders(File dir, int depth, int maxDepth, Set<String> skipNames, LinkedHashMap<String, File> out) {
        if (depth > maxDepth || dir == null || !dir.isDirectory()) return;
        File[] children = dir.listFiles();
        if (children == null) return;
        boolean hasDirectImg = false;
        List<File> subDirs = new ArrayList<>();
        for (File c : children) {
            String n = c.getName();
            if (n.startsWith(".")) continue;
            String nl = n.toLowerCase(Locale.US);
            if (skipNames.contains(nl)) continue;
            if (c.isFile() && isSupportedImage(c)) {
                hasDirectImg = true;
            } else if (c.isDirectory()) {
                subDirs.add(c);
            }
        }
        if (hasDirectImg) {
            out.put(dir.getAbsolutePath(), dir);
        }
        if (depth < maxDepth) {
            for (File sd : subDirs) {
                discoverMediaSubfolders(sd, depth + 1, maxDepth, skipNames, out);
            }
        }
    }

    public JSONObject getQuickFoldersJson() throws Exception {
        File ext = Environment.getExternalStorageDirectory();
        String extAbs = ext.getAbsolutePath();
        final Set<String> skipNames = new HashSet<>(Arrays.asList(
            "photoorganizerai_output", "photoorganizerai_external", "photoorganizerai_imports",
            "photoorganizerai_trash", "photoorganizerai", "_photoorganizer_output", "_trash_30days",
            ".thumbnails", ".trash", "cache", "tmp", "temp"
        ));

        // 1. Dynamically discover ALL photo albums across DCIM, Pictures (LINE, Instagram, Facebook, Messenger, ...),
        //    Download, Movies, Documents, and Android/media
        LinkedHashMap<String, File> discovered = new LinkedHashMap<>();
        String[] priorityPaths = new String[]{
            "DCIM/Camera", "DCIM/Screenshots", "Pictures/Screenshots",
            "Pictures/LINE", "Pictures/Instagram", "Pictures/Facebook", "Pictures/Messenger",
            "Pictures", "DCIM", "Download", "Movies", "Documents"
        };
        for (String rel : priorityPaths) {
            File d = new File(ext, rel);
            if (d.isDirectory()) discovered.put(d.getAbsolutePath(), d);
        }

        String[] scanRoots = new String[]{"DCIM", "Pictures", "Download", "Movies", "Documents"};
        for (String rootRel : scanRoots) {
            File rootDir = new File(ext, rootRel);
            if (!rootDir.isDirectory()) continue;
            File[] subs = rootDir.listFiles();
            if (subs == null) continue;
            Arrays.sort(subs, new Comparator<File>() {
                @Override
                public int compare(File a, File b) {
                    return a.getName().compareToIgnoreCase(b.getName());
                }
            });
            for (File sub : subs) {
                if (!sub.isDirectory()) continue;
                String nameL = sub.getName().toLowerCase(Locale.US);
                if (nameL.startsWith(".") || skipNames.contains(nameL)) continue;
                if (countImagesQuick(sub, 0) > 0) {
                    discovered.put(sub.getAbsolutePath(), sub);
                }
            }
        }

        // Also discover media folders inside /storage/emulated/0/Android/media (e.g. WhatsApp, Telegram, LINE)
        File androidMedia = new File(ext, "Android/media");
        if (androidMedia.isDirectory()) {
            discoverMediaSubfolders(androidMedia, 0, 4, skipNames, discovered);
        }

        // 2. Count recursive photos & duplicate folder basenames so e.g. DCIM/Facebook & Pictures/Facebook BOTH show clearly
        Map<String, Integer> nameFreq = new HashMap<>();
        List<File> keptDirs = new ArrayList<>();
        final Map<String, Integer> counts = new HashMap<>();
        final Map<String, Boolean> approxMap = new HashMap<>();
        for (File dir : discovered.values()) {
            CountResult cr = countImagesWithBudget(dir, 0, 6, System.currentTimeMillis() + 200L, 99999);
            int deepCnt = cr.count;
            String rel = dir.getAbsolutePath().startsWith(extAbs + "/")
                ? dir.getAbsolutePath().substring(extAbs.length() + 1)
                : dir.getName();
            boolean isCore = "DCIM/Camera".equalsIgnoreCase(rel) || "Pictures".equalsIgnoreCase(rel)
                || "DCIM".equalsIgnoreCase(rel) || "Download".equalsIgnoreCase(rel)
                || "Movies".equalsIgnoreCase(rel) || "Documents".equalsIgnoreCase(rel);
            if (!isCore && deepCnt == 0) continue;
            keptDirs.add(dir);
            counts.put(dir.getAbsolutePath(), deepCnt);
            approxMap.put(dir.getAbsolutePath(), cr.approx);
            String bn = dir.getName().toLowerCase(Locale.US);
            nameFreq.put(bn, (nameFreq.containsKey(bn) ? nameFreq.get(bn) : 0) + 1);
        }

        // 3. Sort: Camera first, Screenshots next, then albums by photo count descending
        Collections.sort(keptDirs, new Comparator<File>() {
            @Override
            public int compare(File a, File b) {
                int pa = folderPriority(a, extAbs);
                int pb = folderPriority(b, extAbs);
                if (pa != pb) return Integer.compare(pa, pb);
                int ca = counts.containsKey(a.getAbsolutePath()) ? counts.get(a.getAbsolutePath()) : 0;
                int cb = counts.containsKey(b.getAbsolutePath()) ? counts.get(b.getAbsolutePath()) : 0;
                if (ca != cb) return Integer.compare(cb, ca);
                return a.getAbsolutePath().compareToIgnoreCase(b.getAbsolutePath());
            }
        });

        JSONArray arr = new JSONArray();
        for (File dir : keptDirs) {
            String abs = dir.getAbsolutePath();
            String rel = abs.startsWith(extAbs + "/") ? abs.substring(extAbs.length() + 1) : dir.getName();
            String bn = dir.getName();
            boolean isDupName = (nameFreq.containsKey(bn.toLowerCase(Locale.US)) && nameFreq.get(bn.toLowerCase(Locale.US)) > 1);
            String label;
            if ("DCIM/Camera".equalsIgnoreCase(rel)) {
                label = "Camera (DCIM/Camera)";
            } else if ("Screenshots".equalsIgnoreCase(bn)) {
                label = "Screenshots (" + rel + ")";
            } else if (isDupName || rel.contains("/")) {
                label = bn + " (" + rel + ")";
            } else {
                label = bn;
            }
            JSONObject o = new JSONObject();
            o.put("label", label);
            o.put("path", abs);
            o.put("photo_count", counts.containsKey(abs) ? counts.get(abs) : 0);
            o.put("photo_count_approx", Boolean.TRUE.equals(approxMap.get(abs)));
            arr.put(o);
        }
        JSONObject out = new JSONObject();
        out.put("folders", arr);
        out.put("default_output_dir", defaultOutputDir());
        out.put("is_desktop", false);
        return out;
    }

    private static int countDirectImages(File dir) {
        File[] children = dir.listFiles();
        if (children == null) return 0;
        int cnt = 0;
        for (File c : children) {
            if (c.isFile() && isSupportedImage(c)) {
                cnt++;
                if (cnt >= 99999) break;
            }
        }
        return cnt;
    }

    private static int folderPriority(File dir, String extAbs) {
        String rel = dir.getAbsolutePath().startsWith(extAbs + "/")
            ? dir.getAbsolutePath().substring(extAbs.length() + 1)
            : dir.getName();
        if ("DCIM/Camera".equalsIgnoreCase(rel)) return 0;
        if ("DCIM/Screenshots".equalsIgnoreCase(rel)) return 1;
        if ("Pictures/Screenshots".equalsIgnoreCase(rel)) return 2;
        if (rel.contains("/")) return 3;
        return 4;
    }

    private boolean isAllowedBrowsePath(File dir) {
        if (dir == null) return false;
        try {
            String canon = dir.getCanonicalPath();
            String low = canon.toLowerCase(Locale.US);
            String[] blockedPrefixes = new String[]{
                "/system", "/data/data", "/data/system", "/data/user", "/proc", "/sys", "/etc", "/dev", "/root", "/vendor", "/sbin", "/bin", "/acct"
            };
            for (String bp : blockedPrefixes) {
                if (low.equals(bp) || low.startsWith(bp + "/")) {
                    return false;
                }
            }
            if (low.contains("/.ssh") || low.contains("/.gnupg") || low.contains("/.aws")) {
                return false;
            }
            List<String> allowedRoots = new ArrayList<>();
            File ext = Environment.getExternalStorageDirectory();
            if (ext != null) allowedRoots.add(ext.getCanonicalPath());
            allowedRoots.add("/storage/emulated/0");
            allowedRoots.add("/sdcard");
            allowedRoots.add("/storage");
            if (appContext != null) {
                File extApp = appContext.getExternalFilesDir(null);
                if (extApp != null) allowedRoots.add(extApp.getCanonicalPath());
            }
            allowedRoots.add(externalImportRoot().getCanonicalPath());
            for (String root : allowedRoots) {
                if (root == null || root.isEmpty()) continue;
                if (canon.equals(root) || canon.startsWith(root + File.separator) || ("/storage".equals(root) && canon.startsWith("/storage/"))) {
                    return true;
                }
            }
            return false;
        } catch (Exception e) {
            return false;
        }
    }

    public JSONObject getFullFolderCountJson(String reqPath) throws Exception {
        JSONObject out = new JSONObject();
        if (reqPath == null || reqPath.trim().isEmpty()) {
            out.put("ok", false);
            out.put("error", "ไม่พบโฟลเดอร์ที่ระบุ");
            return out;
        }
        File dir = new File(reqPath.trim());
        if (!isAllowedBrowsePath(dir)) {
            out.put("ok", false);
            out.put("error", "forbidden_path");
            out.put("message", "เส้นทางไม่ได้รับอนุญาต");
            return out;
        }
        if (!dir.isDirectory()) {
            out.put("ok", false);
            out.put("error", "ไม่พบโฟลเดอร์ที่ระบุ");
            return out;
        }
        long t0 = System.currentTimeMillis();
        int directCnt = countDirectImages(dir);
        CountResult fullRes = countImagesWithBudget(dir, 0, 32, 0L, Integer.MAX_VALUE);
        long elapsedMs = Math.max(0L, System.currentTimeMillis() - t0);
        out.put("ok", true);
        out.put("path", dir.getAbsolutePath());
        out.put("photo_count", directCnt);
        out.put("recursive_photo_count", Math.max(directCnt, fullRes.count));
        out.put("recursive_count_approx", false);
        out.put("elapsed_ms", elapsedMs);
        return out;
    }

    public JSONObject browseJson(String reqPath) throws Exception {
        return browseJson(reqPath, false);
    }

    public JSONObject browseJson(String reqPath, boolean fullCount) throws Exception {
        if (reqPath == null || reqPath.isEmpty() || "__ROOT__".equals(reqPath) || "__ALBUMS__".equals(reqPath)) {
            JSONObject qf = getQuickFoldersJson();
            JSONArray folders = qf.optJSONArray("folders");
            JSONArray arr = new JSONArray();
            int totalAlbumsPhotos = 0;
            boolean anyApprox = false;
            if (folders != null) {
                for (int i = 0; i < folders.length(); i++) {
                    JSONObject f = folders.getJSONObject(i);
                    int cnt = f.optInt("photo_count", 0);
                    boolean approx = f.optBoolean("photo_count_approx", false);
                    if (approx) anyApprox = true;
                    totalAlbumsPhotos += cnt;
                    JSONObject o = new JSONObject();
                    o.put("name", f.optString("label", ""));
                    o.put("path", f.optString("path", ""));
                    o.put("icon", "🖼");
                    o.put("sub", formatPhotoCountLabel(cnt, approx));
                    o.put("photo_count", cnt);
                    o.put("photo_count_approx", approx);
                    arr.put(o);
                }
            }
            // Also include Internal Storage root so user can manually navigate anywhere on device
            File ext = Environment.getExternalStorageDirectory();
            JSONObject extObj = new JSONObject();
            extObj.put("name", "Internal Storage");
            extObj.put("path", ext.getAbsolutePath());
            extObj.put("icon", "📱");
            extObj.put("sub", ext.getAbsolutePath());
            arr.put(extObj);

            JSONObject out = new JSONObject();
            out.put("path", "__ROOT__");
            out.put("subdirs", arr);
            out.put("photo_count", 0);
            out.put("recursive_photo_count", totalAlbumsPhotos);
            out.put("recursive_count_approx", anyApprox);
            out.put("is_desktop", false);
            return out;
        }
        File dir = new File(reqPath);
        if (!isAllowedBrowsePath(dir)) {
            JSONObject err = new JSONObject();
            err.put("ok", false);
            err.put("error", "forbidden_path");
            err.put("message", "เส้นทางไม่ได้รับอนุญาต");
            return err;
        }
        if (!dir.isDirectory()) dir = Environment.getExternalStorageDirectory();
        File[] children = dir.listFiles();
        List<File> subdirs = new ArrayList<>();
        int photoCount = 0;
        JSONArray samplePhotos = new JSONArray();
        if (children != null) {
            for (File c : children) {
                if (c.getName().startsWith(".")) continue;
                if (c.isDirectory()) subdirs.add(c);
                else if (isSupportedImage(c)) {
                    photoCount++;
                    if (samplePhotos.length() < 24) {
                        JSONObject sp = new JSONObject();
                        sp.put("name", c.getName());
                        sp.put("path", c.getAbsolutePath());
                        samplePhotos.put(sp);
                    }
                }
            }
        }
        Collections.sort(subdirs, new Comparator<File>() {
            @Override
            public int compare(File a, File b) {
                return a.getName().compareToIgnoreCase(b.getName());
            }
        });
        JSONArray arr = new JSONArray();
        for (File s : subdirs) {
            CountResult subRes = countImagesWithBudget(s, 0, 6, System.currentTimeMillis() + 120L, 99999);
            JSONObject o = new JSONObject();
            o.put("name", s.getName());
            o.put("path", s.getAbsolutePath());
            o.put("icon", "📁");
            if (subRes.count > 0 || subRes.approx) {
                o.put("sub", formatPhotoCountLabel(subRes.count, subRes.approx));
            }
            o.put("photo_count", subRes.count);
            o.put("photo_count_approx", subRes.approx);
            arr.put(o);
        }
        CountResult recRes = fullCount
            ? countImagesWithBudget(dir, 0, 32, 0L, Integer.MAX_VALUE)
            : countImagesWithBudget(dir, 0, 6, System.currentTimeMillis() + 300L, 99999);
        int recCount = Math.max(photoCount, recRes.count);
        JSONObject out = new JSONObject();
        out.put("path", dir.getAbsolutePath());
        out.put("subdirs", arr);
        out.put("photo_count", photoCount);
        out.put("recursive_photo_count", recCount);
        out.put("recursive_count_approx", !fullCount && recRes.approx);
        out.put("sample_photos", samplePhotos);
        out.put("is_desktop", false);
        return out;
    }

    // ------------------------------------------------------------------
    // Status & Resume
    // ------------------------------------------------------------------
    private static JSONObject checkpointToJson(CacheDb.ResumeInfo r) throws Exception {
        if (r == null || r.inputDir == null || r.inputDir.isEmpty()) return null;
        JSONObject cp = new JSONObject();
        cp.put("input_dir", r.inputDir);
        cp.put("folder_name", new File(r.inputDir).getName());
        cp.put("output_dir", r.outputDir != null ? r.outputDir : "");
        cp.put("status", r.status != null ? r.status : "none");
        cp.put("last_stage", r.lastStage != null ? r.lastStage : "");
        cp.put("total_files", r.totalFiles);
        cp.put("processed_files", r.processedFiles);
        cp.put("cached_count", r.cachedCount);
        cp.put("blur_threshold", r.blurThreshold);
        cp.put("mode", r.mode != null ? r.mode : "inplace");
        cp.put("updated_at", r.updatedAt != null ? r.updatedAt : "");
        return cp;
    }

    public JSONObject getLatestUnfinishedCheckpointJson() throws Exception {
        CacheDb.ResumeInfo r = db.getLatestUnfinishedCheckpoint();
        JSONObject cp = checkpointToJson(r);
        return new JSONObject()
            .put("ok", true)
            .put("checkpoint", cp != null ? cp : JSONObject.NULL);
    }

    public void dismissCheckpoint(String inputDir) {
        db.dismissCheckpoint(inputDir);
    }

    private JSONArray buildRecentSortedJsonLocked() throws Exception {
        JSONArray arr = new JSONArray();
        List<PhotoItem> src = new ArrayList<>();
        if (!recentSortedLog.isEmpty()) {
            int start = Math.max(0, recentSortedLog.size() - 8);
            for (int i = start; i < recentSortedLog.size(); i++) {
                src.add(recentSortedLog.get(i));
            }
        } else {
            for (String cat : ALL_CATS) {
                LinkedHashMap<String, PhotoItem> m = galleryItems.get(cat);
                if (m == null) continue;
                for (PhotoItem it : m.values()) {
                    if (it != null) {
                        src.add(it);
                        if (src.size() >= 8) break;
                    }
                }
                if (src.size() >= 8) break;
            }
        }
        for (PhotoItem it : src) {
            if (it == null) continue;
            arr.put(new JSONObject()
                .put("filename", it.filename != null ? it.filename : "")
                .put("path", it.path != null ? it.path : "")
                .put("active_path", it.activePath())
                .put("category", it.category != null ? it.category : ""));
        }
        return arr;
    }

    public JSONObject getStatusJson() throws Exception {
        synchronized (stateLock) {
            JSONObject out = new JSONObject();
            out.put("run_state", runState);
            out.put("progress", progress);
            out.put("status_message", statusMessage);
            out.put("last_error", lastError);
            out.put("input_dir", currentInputDir);
            out.put("output_dir", currentOutputDir);
            out.put("grouping_engine", "Native Android Engine");
            int knownTotal = Math.max(teleTotalItems, cntBest + cntSet + cntDup + cntBlur);
            int knownDone = Math.max((int) Math.round(teleProcessed), cntBest + cntSet + cntDup + cntBlur);
            out.put("total_files", knownTotal);
            out.put("processed_files", knownDone);

            JSONObject counts = new JSONObject();
            counts.put("best", cntBest);
            counts.put("set", cntSet);
            counts.put("dup", cntDup);
            counts.put("blurry", cntBlur);
            out.put("counts", counts);

            JSONObject gCounts = new JSONObject();
            JSONObject cCounts = new JSONObject();
            for (String cat : ALL_CATS) {
                gCounts.put(cat, galleryItems.get(cat).size());
                cCounts.put(cat, checkedKeys.get(cat).size());
            }
            if (!"running".equals(runState) && !"paused".equals(runState)) {
                int gBest = galleryItems.get(CAT_BEST).size();
                int gSet = galleryItems.get(CAT_SET).size();
                int gDup = galleryItems.get(CAT_DUP).size();
                int gBlur = galleryItems.get(CAT_BLUR).size();
                if ((gBest + gSet + gDup + gBlur) > 0) {
                    cntBest = Math.max(cntBest, gBest);
                    cntSet = Math.max(cntSet, gSet);
                    cntDup = Math.max(cntDup, gDup);
                    cntBlur = Math.max(cntBlur, gBlur);
                    counts.put("best", cntBest);
                    counts.put("set", cntSet);
                    counts.put("dup", cntDup);
                    counts.put("blurry", cntBlur);
                }
            }
            out.put("gallery_counts", gCounts);
            out.put("checked_counts", cCounts);
            out.put("trash_summary", buildTrashSummaryJson());

            long dupBytes = 0L;
            long blurBytes = 0L;
            for (PhotoItem it : galleryItems.get(CAT_DUP).values()) {
                if (it != null) dupBytes += Math.max(0L, it.fileSize);
            }
            for (PhotoItem it : galleryItems.get(CAT_BLUR).values()) {
                if (it != null) blurBytes += Math.max(0L, it.fileSize);
            }
            long savedTotal = dupBytes + blurBytes;
            JSONObject savedObj = new JSONObject();
            savedObj.put("duplicate_bytes", dupBytes);
            savedObj.put("blurry_bytes", blurBytes);
            savedObj.put("total_bytes", savedTotal);
            savedObj.put("duplicate_human", formatBytes(dupBytes));
            savedObj.put("blurry_human", formatBytes(blurBytes));
            savedObj.put("total_human", formatBytes(savedTotal));
            out.put("storage_saved", savedObj);

            JSONObject bulk = new JSONObject();
            bulk.put("active", bulkActive);
            bulk.put("processed", bulkProcessed);
            bulk.put("total", bulkTotal);
            bulk.put("message", bulkMessage);
            bulk.put("done_id", bulkDoneId);
            bulk.put("done_message", bulkDoneMessage);
            out.put("bulk_op", bulk);
            out.put("external_import_ver", externalImportVersion.get());
            out.put("sync_ver", syncVersion.get());
            out.put("gallery_ver", galleryVersion.get());
            out.put("telemetry", buildTelemetryJsonLocked());
            out.put("last_imported_path", lastImportedPath);
            out.put("last_imported_label", lastImportedLabel);

            List<CacheDb.SessionInfo> latest = db.listScanSessions("", 1);
            if (!latest.isEmpty()) {
                CacheDb.SessionInfo s = latest.get(0);
                int lsBest = s.bestCount, lsSet = s.setCount, lsDup = s.duplicateCount, lsBlur = s.blurryCount;
                if ((lsBest + lsSet + lsDup + lsBlur) == 0 && s.inputFolder != null && !s.inputFolder.isEmpty()) {
                    try {
                        List<CacheDb.CachedPhoto> cpRows = db.queryCachedPhotosForDir(s.inputFolder);
                        for (CacheDb.CachedPhoto cp : cpRows) {
                            if (cp == null) continue;
                            if (CAT_BEST.equals(cp.category)) lsBest++;
                            else if (CAT_SET.equals(cp.category)) lsSet++;
                            else if (CAT_DUP.equals(cp.category)) lsDup++;
                            else if (CAT_BLUR.equals(cp.category)) lsBlur++;
                        }
                    } catch (Throwable ignored) {}
                }
                JSONObject ls = new JSONObject();
                ls.put("session_id", s.sessionId);
                ls.put("input_folder", s.inputFolder);
                ls.put("output_folder", s.outputFolder);
                ls.put("folder_name", new File(s.inputFolder).getName());
                ls.put("status", s.status);
                ls.put("total_files", Math.max(s.totalFiles, lsBest + lsSet + lsDup + lsBlur));
                ls.put("best_count", lsBest);
                ls.put("set_count", lsSet);
                ls.put("duplicate_count", lsDup);
                ls.put("blurry_count", lsBlur);
                ls.put("timestamp", s.timestamp);
                out.put("latest_session", ls);
            } else {
                out.put("latest_session", JSONObject.NULL);
            }

            CacheDb.ResumeInfo unfin = null;
            if (!currentInputDir.isEmpty()) {
                CacheDb.ResumeInfo rCur = db.getResumeInfo(currentInputDir);
                if (rCur.isUnfinished) unfin = rCur;
            }
            if (unfin == null) {
                unfin = db.getLatestUnfinishedCheckpoint();
            }
            JSONObject cpJson = checkpointToJson(unfin);
            out.put("unfinished_checkpoint", cpJson != null ? cpJson : JSONObject.NULL);
            out.put("recent_sorted", buildRecentSortedJsonLocked());
            return out;
        }
    }

    public JSONObject getResumeJson(String inputDir) throws Exception {
        JSONObject o = new JSONObject();
        if (inputDir == null || inputDir.trim().isEmpty() || !new File(inputDir.trim()).isDirectory()) {
            o.put("has_cache", false);
            o.put("is_unfinished", false);
            o.put("cached_count", 0);
            o.put("total_files", 0);
            o.put("processed_files", 0);
            o.put("status", "none");
            return o;
        }
        CacheDb.ResumeInfo r = db.getResumeInfo(new File(inputDir.trim()).getAbsolutePath());
        o.put("has_cache", r.hasCache);
        o.put("is_unfinished", r.isUnfinished);
        o.put("cached_count", r.cachedCount);
        o.put("total_files", r.totalFiles);
        o.put("processed_files", r.processedFiles);
        o.put("status", r.status);
        o.put("last_stage", r.lastStage);
        o.put("output_dir", r.outputDir);
        return o;
    }

    // ------------------------------------------------------------------
    // Start / Pause / Resume / Stop / Rescan / Clear Cache
    // ------------------------------------------------------------------
    public JSONObject startScan(JSONObject params) throws Exception {
        JSONObject resp = new JSONObject();
        synchronized (stateLock) {
            if ("running".equals(runState) || "paused".equals(runState)) {
                resp.put("ok", false);
                resp.put("message", "กำลังสแกนอยู่ กรุณารอหรือหยุดงานเดิมก่อน");
                return resp;
            }
            if (bulkActive) {
                resp.put("ok", false);
                resp.put("message", "กำลังดำเนินการลบ/ย้ายไฟล์อยู่ (" + bulkProcessed + "/" + bulkTotal + ") กรุณารอสักครู่");
                return resp;
            }
            String inDirStr = params.optString("input_dir", "").trim();
            String outDirStr = params.optString("output_dir", "").trim();
            if (outDirStr.isEmpty()) outDirStr = defaultOutputDir();
            File inDir = new File(inDirStr);
            if (inDirStr.isEmpty() || !inDir.isDirectory()) {
                resp.put("ok", false);
                resp.put("message", "ไม่พบโฟลเดอร์ Input ที่เลือก");
                return resp;
            }
            final boolean runBlur = params.optBoolean("run_blur", true);
            final boolean runDup = params.optBoolean("run_duplicates", true);
            final boolean runGroup = params.optBoolean("run_grouping", true);
            if (!runBlur && !runDup && !runGroup) {
                resp.put("ok", false);
                resp.put("message", "กรุณาเลือกอย่างน้อย 1 ขั้นตอนการทำงาน");
                return resp;
            }
            final double blurThreshold = params.optDouble("blur_threshold", 100.0);
            final String blurMode = params.optString("blur_mode", "protect_bokeh");
            double gapMin = params.optDouble("set_time_gap_minutes", 20.0);
            if (Double.isNaN(gapMin) || gapMin < 1.0) gapMin = 20.0;
            if (gapMin > 1440.0) gapMin = 1440.0;
            final long maxTimeGapMs = (long) (gapMin * 60_000.0);
            String rawMode = params.optString("mode", "inplace").trim().toLowerCase(Locale.US);
            final String mode = ("move".equals(rawMode) || "copy".equals(rawMode) || "inplace".equals(rawMode)) ? rawMode : "inplace";

            currentInputDir = inDir.getAbsolutePath();
            currentOutputDir = new File(outDirStr).getAbsolutePath();
            try { lastScanParams = new JSONObject(params.toString()); } catch (Throwable ignored) {}
            final boolean isRescan = params.optBoolean("is_rescan", false);
            CacheDb.ResumeInfo resumeCp = (!isRescan) ? db.getResumeInfo(currentInputDir) : null;
            boolean hasResumeCp = (resumeCp != null && resumeCp.isUnfinished && resumeCp.totalFiles > 0);
            runState = "running";
            progress = hasResumeCp ? Math.max(0.0, Math.min(0.95, (double) resumeCp.processedFiles / Math.max(1, resumeCp.totalFiles))) : 0.0;
            lastError = "";
            cntBest = cntSet = cntDup = cntBlur = 0;
            teleStartLocked(hasResumeCp ? resumeCp.totalFiles : 0);
            galleryVersion.incrementAndGet();
            pauseFlag.set(false);
            stopFlag.set(false);
            for (String cat : ALL_CATS) {
                galleryItems.get(cat).clear();
                checkedKeys.get(cat).clear();
            }
            recentSortedLog.clear();

            List<String> tParts = new ArrayList<>();
            if (runBlur) tParts.add("Blur");
            if (runDup) tParts.add("Duplicates");
            if (runGroup) tParts.add("Set/BestPick");
            final String tasksLabel = joinStrings(tParts, " + ");
            statusMessage = "กำลังเริ่มต้น (" + tasksLabel + ")...";
            notifyService(statusMessage, 0.0, true);

            workerThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    runPipelineWorker(currentInputDir, currentOutputDir, blurThreshold, blurMode, mode,
                        runBlur, runDup, runGroup, tasksLabel, maxTimeGapMs);
                }
            }, "PhotoOrganizerWorker");
            workerThread.start();

            resp.put("ok", true);
            resp.put("message", "เริ่มการสแกนแล้ว");
            return resp;
        }
    }

    public void pauseScan() {
        synchronized (stateLock) {
            if ("running".equals(runState)) {
                pauseFlag.set(true);
                runState = "paused";
                telePauseLocked();
                statusMessage = "หยุดชั่วคราว — บันทึกความคืบหน้าลงแคชแล้ว";
                notifyService("หยุดชั่วคราว (กดเปิดแอปเพื่อทำต่อ)", progress, true);
            }
        }
    }

    public void resumeScan() {
        JSONObject restartParams = null;
        synchronized (stateLock) {
            if ("paused".equals(runState)) {
                pauseFlag.set(false);
                runState = "running";
                teleResumeLocked();
                statusMessage = "กำลังสแกนต่อจากจุดที่ค้างไว้...";
                notifyService(statusMessage, progress, true);
                return;
            }
            if ("idle".equals(runState)) {
                CacheDb.ResumeInfo cp = !currentInputDir.isEmpty() ? db.getResumeInfo(currentInputDir) : db.getLatestUnfinishedCheckpoint();
                if (cp != null && cp.isUnfinished && cp.inputDir != null && new File(cp.inputDir).isDirectory()) {
                    try {
                        restartParams = (lastScanParams != null) ? new JSONObject(lastScanParams.toString()) : new JSONObject();
                        restartParams.put("input_dir", cp.inputDir);
                        if (cp.outputDir != null && !cp.outputDir.isEmpty()) restartParams.put("output_dir", cp.outputDir);
                        restartParams.put("blur_threshold", cp.blurThreshold > 0 ? cp.blurThreshold : 100.0);
                        if (cp.mode != null && !cp.mode.isEmpty()) restartParams.put("mode", cp.mode);
                        restartParams.put("is_rescan", false);
                    } catch (Throwable ignored) {}
                }
            }
        }
        if (restartParams != null) {
            try { startScan(restartParams); } catch (Throwable ignored) {}
        }
    }

    public void stopScan() {
        synchronized (stateLock) {
            if ("running".equals(runState) || "paused".equals(runState)) {
                stopFlag.set(true);
                pauseFlag.set(false);
                runState = "stopping";
                statusMessage = "กำลังหยุดและบันทึกความคืบหน้า...";
            }
        }
    }

    public JSONObject clearCacheJson(String inputDir) throws Exception {
        JSONObject resp = new JSONObject();
        synchronized (stateLock) {
            if ("running".equals(runState) || "paused".equals(runState)) {
                resp.put("ok", false);
                resp.put("message", "กรุณาหยุดการสแกนก่อนล้างแคช");
                return resp;
            }
            String target = (inputDir != null && !inputDir.trim().isEmpty()) ? new File(inputDir.trim()).getAbsolutePath() : null;
            int deleted = db.clearCache(target);
            for (String cat : ALL_CATS) {
                galleryItems.get(cat).clear();
                checkedKeys.get(cat).clear();
            }
            recentSortedLog.clear();
            cntBest = cntSet = cntDup = cntBlur = 0;
            progress = 0.0;
            lastError = "";
            statusMessage = "ล้างแคชเรียบร้อยแล้ว (" + deleted + " รายการ) — พร้อมสแกนใหม่ทั้งหมด";
            resp.put("ok", true);
            resp.put("deleted", deleted);
            resp.put("message", statusMessage);
            return resp;
        }
    }

    public JSONObject rescan(JSONObject params) throws Exception {
        synchronized (stateLock) {
            if ("running".equals(runState) || "paused".equals(runState)) {
                JSONObject r = new JSONObject();
                r.put("ok", false);
                r.put("message", "กรุณาหยุดการสแกนปัจจุบันก่อนกดสแกนใหม่");
                return r;
            }
            String inDirStr = params.optString("input_dir", "").trim();
            if (!inDirStr.isEmpty()) {
                db.clearCache(new File(inDirStr).getAbsolutePath());
            }
            try { params.put("is_rescan", true); } catch (Throwable ignored) {}
            return startScan(params);
        }
    }

    private boolean checkPauseOrStop(String inputDir, String outputDir, double blurThresh,
                                     String mode, String stage, int total, int processed, long sessionId) {
        if (stopFlag.get()) {
            db.updateCheckpoint(inputDir, outputDir, blurThresh, mode, "stopped", stage, total, processed);
            db.updateScanSession(sessionId, "Stopped", total, cntBest, cntSet, cntDup, cntBlur);
            return true;
        }
        if (pauseFlag.get()) {
            db.updateCheckpoint(inputDir, outputDir, blurThresh, mode, "paused", stage, total, processed);
            db.updateScanSession(sessionId, "Paused", total, cntBest, cntSet, cntDup, cntBlur);
            while (pauseFlag.get() && !stopFlag.get()) {
                try { Thread.sleep(80); } catch (InterruptedException ignored) {}
            }
            if (stopFlag.get()) {
                db.updateCheckpoint(inputDir, outputDir, blurThresh, mode, "stopped", stage, total, processed);
                db.updateScanSession(sessionId, "Stopped", total, cntBest, cntSet, cntDup, cntBlur);
                return true;
            }
            db.updateCheckpoint(inputDir, outputDir, blurThresh, mode, "running", stage, total, processed);
            db.updateScanSession(sessionId, "Running", total, cntBest, cntSet, cntDup, cntBlur);
        }
        return stopFlag.get();
    }

    private double teleActiveElapsedLocked(long nowNs) {
        double el = teleAccumSec;
        if (teleActive && !telePaused && teleRunStartNs > 0L) {
            el += Math.max(0.0, (nowNs - teleRunStartNs) / 1_000_000_000.0);
        }
        return el;
    }

    private void teleStartLocked(int total) {
        teleActive = true;
        telePaused = false;
        teleCompleted = false;
        teleCancelled = false;
        teleAccumSec = 0.0;
        teleRunStartNs = System.nanoTime();
        teleTotalItems = Math.max(0, total);
        teleProcessed = 0.0;
        teleEmaSpeed = -1.0;
        teleLastSampleSec = 0.0;
        teleLastSampleProc = 0.0;
        teleFinishedWallSec = 0.0;
    }

    private void telePauseLocked() {
        if (!teleActive || telePaused) return;
        long now = System.nanoTime();
        if (teleRunStartNs > 0L) {
            teleAccumSec += Math.max(0.0, (now - teleRunStartNs) / 1_000_000_000.0);
        }
        teleRunStartNs = 0L;
        telePaused = true;
    }

    private void teleResumeLocked() {
        if (!teleActive || !telePaused) return;
        telePaused = false;
        teleRunStartNs = System.nanoTime();
        teleLastSampleSec = teleAccumSec;
        teleLastSampleProc = teleProcessed;
    }

    private void teleUpdate(double prog, int total) {
        long now = System.nanoTime();
        synchronized (stateLock) {
            if (!teleActive) return;
            if (total > 0) teleTotalItems = total;
            double clamped = Math.max(0.0, Math.min(1.0, prog));
            if (teleTotalItems > 0) {
                double derived = clamped * teleTotalItems;
                if (derived > teleProcessed) {
                    teleProcessed = Math.min(teleTotalItems, derived);
                }
            }
            if (telePaused) return;
            double activeSec = teleActiveElapsedLocked(now);
            double dt = activeSec - teleLastSampleSec;
            double dp = teleProcessed - teleLastSampleProc;
            if (dt >= TELE_MIN_SAMPLE_SEC && dp > 0.0) {
                double inst = dp / dt;
                teleEmaSpeed = (teleEmaSpeed < 0.0) ? inst : (TELE_EMA_ALPHA * inst + (1.0 - TELE_EMA_ALPHA) * teleEmaSpeed);
                teleLastSampleSec = activeSec;
                teleLastSampleProc = teleProcessed;
            } else if (teleEmaSpeed < 0.0 && activeSec >= 0.15 && teleProcessed > 0.0) {
                teleEmaSpeed = teleProcessed / activeSec;
            }
        }
    }

    private void teleFinishLocked(int total, boolean cancelled) {
        long nowNs = System.nanoTime();
        double nowWall = System.currentTimeMillis() / 1000.0;
        if (teleActive && !telePaused && teleRunStartNs > 0L) {
            teleAccumSec += Math.max(0.0, (nowNs - teleRunStartNs) / 1_000_000_000.0);
        }
        teleRunStartNs = 0L;
        teleActive = false;
        telePaused = false;
        teleCancelled = cancelled;
        teleCompleted = !cancelled;
        if (total >= 0) teleTotalItems = total;
        if (teleCompleted && teleTotalItems > 0) teleProcessed = teleTotalItems;
        teleFinishedWallSec = nowWall;
        if (teleAccumSec > 0.0 && teleProcessed > 0.0) {
            teleEmaSpeed = teleProcessed / teleAccumSec;
        }
    }

    private JSONObject buildTelemetryJsonLocked() throws Exception {
        long nowNs = System.nanoTime();
        double nowWall = System.currentTimeMillis() / 1000.0;
        double elapsed = teleActiveElapsedLocked(nowNs);
        double avgSpeed = (elapsed > 0.0 && teleProcessed > 0.0) ? (teleProcessed / elapsed) : 0.0;
        JSONObject t = new JSONObject();
        t.put("active", teleActive);
        t.put("paused", telePaused);
        t.put("completed", teleCompleted);
        t.put("cancelled", teleCancelled);
        t.put("has_data", teleActive || teleCompleted || teleCancelled);
        t.put("elapsed_sec", Math.round(elapsed * 100.0) / 100.0);
        t.put("processed_items", (int) Math.round(teleProcessed));
        t.put("total_items", teleTotalItems);
        t.put("avg_speed_pps", Math.round(avgSpeed * 100.0) / 100.0);

        if (teleCompleted) {
            t.put("speed_pps", Math.round(avgSpeed * 100.0) / 100.0);
            t.put("remaining_sec", 0.0);
            t.put("est_total_sec", Math.round(elapsed * 100.0) / 100.0);
            t.put("finish_timestamp", Math.round((teleFinishedWallSec > 0.0 ? teleFinishedWallSec : nowWall) * 100.0) / 100.0);
        } else if (teleActive) {
            double spd = (teleEmaSpeed >= 0.0) ? teleEmaSpeed : avgSpeed;
            t.put("speed_pps", Math.round(spd * 100.0) / 100.0);
            double remItems = teleTotalItems > 0 ? Math.max(0.0, teleTotalItems - teleProcessed) : 0.0;
            if (teleTotalItems > 0 && spd > 1e-6) {
                double remSec = remItems / spd;
                t.put("remaining_sec", Math.round(remSec * 100.0) / 100.0);
                t.put("est_total_sec", Math.round((elapsed + remSec) * 100.0) / 100.0);
                t.put("finish_timestamp", Math.round((nowWall + remSec) * 100.0) / 100.0);
            } else {
                t.put("remaining_sec", JSONObject.NULL);
                t.put("est_total_sec", JSONObject.NULL);
                t.put("finish_timestamp", JSONObject.NULL);
            }
        } else {
            double spd = (teleEmaSpeed >= 0.0) ? teleEmaSpeed : avgSpeed;
            t.put("speed_pps", Math.round(spd * 100.0) / 100.0);
            t.put("remaining_sec", JSONObject.NULL);
            t.put("est_total_sec", JSONObject.NULL);
            t.put("finish_timestamp", JSONObject.NULL);
        }
        return t;
    }

    private void addGalleryItem(PhotoItem item) {
        if (item.category == null || !galleryItems.containsKey(item.category)) return;
        synchronized (stateLock) {
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(item.category);
            boolean isNew = !map.containsKey(item.path);
            map.put(item.path, item);
            if (isNew && (CAT_BLUR.equals(item.category) || CAT_DUP.equals(item.category))) {
                checkedKeys.get(item.category).add(item.path);
            }
            cntBlur = galleryItems.get(CAT_BLUR).size();
            cntDup = galleryItems.get(CAT_DUP).size();
            cntSet = galleryItems.get(CAT_SET).size();
            cntBest = galleryItems.get(CAT_BEST).size();
            if (isNew) {
                recentSortedLog.add(item);
                if (recentSortedLog.size() > 16) {
                    recentSortedLog.remove(0);
                }
            }
            galleryVersion.incrementAndGet();
        }
    }

    // ------------------------------------------------------------------
    // Native Android Photo Processing Pipeline
    // ------------------------------------------------------------------
    private void runPipelineWorker(String inputDir, String outputDir, double blurThreshold,
                                   String blurMode, String mode, boolean runBlur, boolean runDup, boolean runGroup,
                                   String tasksLabel, long maxTimeGapMs) {
        long sessionId = db.createScanSession(inputDir, outputDir, tasksLabel, mode, 0);
        CacheDb.ResumeInfo resumeCp = db.getResumeInfo(inputDir);
        final String resumeStage = (resumeCp != null && resumeCp.isUnfinished && resumeCp.lastStage != null) ? resumeCp.lastStage : "";
        final int resumeOffset = (resumeCp != null && resumeCp.isUnfinished) ? Math.max(0, resumeCp.processedFiles) : 0;
        List<PhotoItem> records = new ArrayList<>();
        int total = 0;
        String activeStage = "scanning";
        int activeProcessed = 0;
        try {
            db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "scanning", 0, 0);

            // Stage 0: Scan images recursively (excluding outputDir and trashDir)
            List<File> files = new ArrayList<>();
            File outRoot = new File(outputDir);
            collectImages(new File(inputDir), outRoot, trashDir, files);
            int rawTotal = files.size();
            if (rawTotal == 0) {
                db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "completed", "done", 0, 0);
                db.updateScanSession(sessionId, "Completed", 0, 0, 0, 0, 0);
                synchronized (stateLock) {
                    runState = "idle";
                    progress = 1.0;
                    teleFinishLocked(0, false);
                    statusMessage = "No image files found in selected folder";
                }
                notifyService("No images found in folder", 1.0, false);
                return;
            }

            records = new ArrayList<>(rawTotal);
            int cacheBlurHits = 0, cachePhashHits = 0, cacheEmbHits = 0;

            for (int i = 0; i < rawTotal; i++) {
                activeProcessed = i;
                if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "scanning", rawTotal, i, sessionId)) {
                    finishCancelled(sessionId, records);
                    return;
                }
                File f = files.get(i);
                PhotoItem item = new PhotoItem();
                item.path = f.getAbsolutePath();
                item.filename = f.getName();
                item.fileSize = f.length();
                item.mtimeMs = f.lastModified();

                CacheDb.CachedPhoto cp = db.getCachedPhoto(inputDir, item.path, item.fileSize, item.mtimeMs);
                if (cp != null) {
                    item.capturedMs = cp.capturedMs > 0 ? cp.capturedMs : item.mtimeMs;
                    item.width = cp.width;
                    item.height = cp.height;
                    // Recompute blur once if cached by old DB v1 without multi-level blur metrics
                    item.blurDone = cp.blurDone && cp.blurType != null && !cp.blurType.isEmpty();
                    item.sharpness = cp.sharpness;
                    item.centerSharpness = cp.centerSharpness;
                    item.borderSharpness = cp.borderSharpness;
                    item.subjectSharpness = Math.max(cp.centerSharpness, cp.sharpness);
                    item.motionRatio = cp.motionRatio > 0 ? cp.motionRatio : 1.0;
                    item.bokehScore = cp.bokehScore;
                    item.borderFlatRatio = cp.borderFlatRatio;
                    item.borderWhiteRatio = cp.borderWhiteRatio;
                    item.borderStd = cp.borderStd;
                    item.edgeSharpness = cp.edgeSharpness;
                    item.hasBokehSubject = cp.hasBokehSubject;
                    item.nightBokehOrbs = cp.nightBokehOrbs;
                    item.isLandscapeScene = cp.isLandscapeScene;
                    item.blurType = (cp.blurType != null && !cp.blurType.isEmpty()) ? cp.blurType : "sharp";
                    item.exposureScore = cp.exposureScore;
                    item.contrastScore = cp.contrastScore;
                    item.phash = cp.phash;
                    item.embedding = cp.embedding;
                    item.gpsLat = cp.gpsLat;
                    item.gpsLon = cp.gpsLon;
                    item.locationName = cp.locationName == null ? "" : cp.locationName;
                    item.facesDetected = cp.facesDetected;
                    item.personLabels = cp.personLabels == null ? "" : cp.personLabels;
                    item.timestampSource = cp.timestampSource == null ? "" : cp.timestampSource;
                } else {
                    item.capturedMs = readCaptureTimeMs(f);
                    try {
                        BitmapFactory.Options bounds = new BitmapFactory.Options();
                        bounds.inJustDecodeBounds = true;
                        BitmapFactory.decodeFile(item.path, bounds);
                        item.width = Math.max(0, bounds.outWidth);
                        item.height = Math.max(0, bounds.outHeight);
                    } catch (Throwable ignored) {}
                    try {
                        ExifInterface exif = new ExifInterface(item.path);
                        float[] ll = new float[2];
                        if (exif.getLatLong(ll)) {
                            item.gpsLat = (double) ll[0];
                            item.gpsLon = (double) ll[1];
                        }
                        String dt = exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL);
                        item.timestampSource = (dt != null && !dt.trim().isEmpty()) ? "exif" : "mtime";
                    } catch (Throwable ignored) {
                        item.timestampSource = "mtime";
                    }
                }
                if (isLikelyScreenshotByMetadata(f, item.width, item.height)) {
                    continue;
                }
                records.add(item);

                if (i % 25 == 0 || i == rawTotal - 1) {
                    double p = 0.12 * ((double) (i + 1) / rawTotal);
                    progress = p;
                    teleUpdate(p, rawTotal);
                    statusMessage = "Scanning photos (" + (i + 1) + "/" + rawTotal + ")...";
                    notifyService(statusMessage, p, true);
                }
            }

            // Recompute exact count AFTER excluding screenshots/non-photos so Stage 1..4 never go out of bounds!
            total = records.size();
            if (total == 0) {
                db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "completed", "done", 0, 0);
                db.updateScanSession(sessionId, "Completed", 0, 0, 0, 0, 0);
                synchronized (stateLock) {
                    runState = "idle";
                    progress = 1.0;
                    teleFinishLocked(0, false);
                    statusMessage = "No camera photos found in selected folder";
                }
                notifyService("No camera photos found", 1.0, false);
                return;
            }
            activeStage = "blur";
            activeProcessed = 0;
            db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "blur", total, 0);
            db.updateScanSession(sessionId, "Running", total, 0, 0, 0, 0);

            // Stage 1: Blur / Sharpness detection
            List<PhotoItem> survivors = new ArrayList<>();
            if (runBlur) {
                for (int i = 0; i < total; i++) {
                    activeProcessed = i;
                    if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "blur", total, i, sessionId)) {
                        finishCancelled(sessionId, records);
                        return;
                    }
                    PhotoItem it = records.get(i);
                    boolean wasCachedBlur = it.blurDone;
                    if (wasCachedBlur) {
                        cacheBlurHits++;
                    } else {
                        final PhotoItem targetIt = it;
                        runWithFileTimeout(new Callable<Boolean>() {
                            @Override
                            public Boolean call() {
                                try {
                                    computeSharpnessAndQuality(targetIt);
                                } catch (Throwable perItemErr) {
                                    targetIt.sharpness = 0.0;
                                }
                                return Boolean.TRUE;
                            }
                        }, PER_FILE_TIMEOUT_MS, Boolean.FALSE);
                        it.blurDone = true;
                        classifyBlurType(it, blurThreshold, blurMode);
                        if (!CAT_BLUR.equals(it.category) && it.facesDetected <= 0 && !isDocumentOrScreenshotPhoto(new File(it.path), null)) {
                            try {
                                it.facesDetected = detectFacesInFile(new File(it.path));
                            } catch (Throwable ignored) {}
                        }
                        db.upsertPhotoCache(inputDir, it);
                    }
                    boolean rejectedBlur = classifyBlurType(it, blurThreshold, blurMode);
                    if (rejectedBlur) {
                        it.category = CAT_BLUR;
                        addGalleryItem(it);
                        if (wasCachedBlur) {
                            db.upsertPhotoCache(inputDir, it);
                        }
                    } else {
                        survivors.add(it);
                    }
                    if (i % 5 == 0 || i == total - 1) {
                        double p = 0.12 + 0.30 * ((double) (i + 1) / total);
                        if (!"blur".equals(resumeStage) || i >= resumeOffset) {
                            progress = Math.max(progress, p);
                        }
                        teleUpdate(progress, total);
                        statusMessage = "Analyzing sharpness (" + (i + 1) + "/" + total + "): " + it.filename;
                        notifyService(statusMessage, progress, true);
                    }
                    if (i > 0 && (i % 25 == 0 || i == total - 1)) {
                        db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "blur", total, i + 1);
                    }
                }
            } else {
                survivors.addAll(records);
            }

            // Stage 2: Duplicate detection via 64-bit Perceptual Hash
            activeStage = "phash";
            activeProcessed = 0;
            db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "phash", total, 0);
            List<PhotoItem> nonDups = new ArrayList<>();
            if (runDup) {
                int nSurv = survivors.size();
                for (int i = 0; i < nSurv; i++) {
                    activeProcessed = i;
                    if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "phash", nSurv, i, sessionId)) {
                        finishCancelled(sessionId, records);
                        return;
                    }
                    PhotoItem it = survivors.get(i);
                    if (it.phash != null && !it.phash.isEmpty()) {
                        cachePhashHits++;
                    } else {
                        final String pPath = it.path;
                        String computed = runWithFileTimeout(new Callable<String>() {
                            @Override
                            public String call() {
                                return computeDHashHex(pPath);
                            }
                        }, PER_FILE_TIMEOUT_MS, "");
                        it.phash = (computed != null && !computed.isEmpty()) ? computed : ("err_" + Integer.toHexString(pPath.hashCode()));
                        db.upsertPhotoCache(inputDir, it);
                    }
                    if (i % 5 == 0 || i == nSurv - 1) {
                        double p = 0.42 + 0.11 * ((double) (i + 1) / Math.max(1, nSurv));
                        progress = Math.max(progress, p);
                        teleUpdate(progress, total);
                        statusMessage = "Computing hashes (" + (i + 1) + "/" + nSurv + "): " + it.filename;
                        notifyService(statusMessage, progress, true);
                    }
                    if (i > 0 && (i % 25 == 0 || i == nSurv - 1)) {
                        db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "phash", total, i + 1);
                    }
                }
                // Keep best (highest sharpness or largest file) among strict duplicates:
                // O(1) Size-Indexed Lazy SHA-256 + 4-band 16-bit pHash/Aspect-Ratio Bucketing (100% exact recall)
                List<PhotoItem> ordered = new ArrayList<>(survivors);
                Collections.sort(ordered, new Comparator<PhotoItem>() {
                    @Override
                    public int compare(PhotoItem a, PhotoItem b) {
                        int c = Double.compare(b.sharpness, a.sharpness);
                        if (c != 0) return c;
                        return Long.compare(b.fileSize, a.fileSize);
                    }
                });
                List<Long> keptHashes = new ArrayList<>();
                List<String> keptSha256 = new ArrayList<>();
                List<PhotoItem> keptItems = new ArrayList<>();
                // O(N) exact-duplicate indexes:
                // - seenSizes: file sizes seen so far (unique-sized files skip SHA-256 completely)
                // - sizePendingSha: indices not yet hashed (each file hashed at most once, zero O(N^2) loop)
                // - shaGroups: sha256 -> list of keptItems indices for O(1) exact lookup
                Set<Long> seenSizes = new HashSet<>();
                Map<Long, List<Integer>> sizePendingSha = new HashMap<>();
                Map<String, List<Integer>> shaGroups = new HashMap<>();
                // Pigeonhole 4-band (16-bit each) + Aspect-Ratio bucket index for PHASH_MAX_DISTANCE = 3
                final int numBands = PHASH_MAX_DISTANCE + 1; // 4 bands x 16 bits = 64 bits
                Map<Long, List<Integer>> bandBuckets = new HashMap<>();
                Set<Integer> seenArBins = new HashSet<>();
                Map<Integer, List<PhotoItem>> dupGroupsMap = new HashMap<>();
                int nextDupGroupId = 1;
                activeStage = "duplicates";
                activeProcessed = 0;
                int nOrd = ordered.size();
                int dupMatchIdx = 0;
                for (PhotoItem it : ordered) {
                    activeProcessed = dupMatchIdx;
                    if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "duplicates", nOrd, dupMatchIdx, sessionId)) {
                        finishCancelled(sessionId, records);
                        return;
                    }
                    dupMatchIdx++;
                    boolean hasHash = (it.phash != null && !it.phash.isEmpty() && !it.phash.startsWith("err_"));
                    long h = hasHash ? parseHex64(it.phash) : 0L;
                    int arBin = computeAspectRatioBin(it);
                    String sha = "";
                    int matchedIdx = -1;
                    int matchedDist = PHASH_MAX_DISTANCE + 1;

                    // 1) O(N) Size-indexed SHA-256 Hash Grouping (each same-size file hashed at most once)
                    if (it.fileSize > 0 && seenSizes.contains(it.fileSize)) {
                        List<Integer> pending = sizePendingSha.remove(it.fileSize);
                        if (pending != null) {
                            for (int prevIdx : pending) {
                                String prevSha = keptSha256.get(prevIdx);
                                if (prevSha.isEmpty()) {
                                    prevSha = computeFileSha256(keptItems.get(prevIdx).path);
                                    keptSha256.set(prevIdx, prevSha);
                                    if (!prevSha.isEmpty()) {
                                        List<Integer> grp = shaGroups.get(prevSha);
                                        if (grp == null) {
                                            grp = new ArrayList<>();
                                            shaGroups.put(prevSha, grp);
                                        }
                                        grp.add(prevIdx);
                                    }
                                }
                            }
                        }
                        sha = computeFileSha256(it.path);
                        if (!sha.isEmpty()) {
                            List<Integer> existingGrp = shaGroups.get(sha);
                            if (existingGrp != null && !existingGrp.isEmpty()) {
                                matchedIdx = existingGrp.get(0);
                                matchedDist = 0;
                            }
                        }
                    }

                    // 2) Multi-Band pHash + Aspect-Ratio Bucketed Perceptual Match (100% exact recall)
                    if (matchedIdx < 0 && hasHash) {
                        Set<Integer> candidates = new HashSet<>();
                        int[] queryArBins;
                        if (arBin == UNKNOWN_AR_BIN) {
                            queryArBins = new int[seenArBins.size()];
                            int qi = 0;
                            for (Integer b : seenArBins) queryArBins[qi++] = b;
                        } else {
                            queryArBins = new int[]{arBin - 1, arBin, arBin + 1, UNKNOWN_AR_BIN};
                        }
                        for (int b = 0; b < numBands; b++) {
                            int seg = (int) ((h >>> (b * 16)) & 0xFFFFL);
                            for (int qAr : queryArBins) {
                                List<Integer> bucket = bandBuckets.get(packBandKey(b, seg, qAr));
                                if (bucket != null) candidates.addAll(bucket);
                            }
                        }
                        for (int k : candidates) {
                            PhotoItem kept = keptItems.get(k);
                            if (kept.phash == null || kept.phash.isEmpty()) continue;
                            int dist = Long.bitCount(h ^ keptHashes.get(k));
                            if (dist <= PHASH_MAX_DISTANCE && dist < matchedDist) {
                                if (!aspectRatiosClose(it, kept)) continue;
                                if (it.embedding == null || it.embedding.length == 0) {
                                    try { it.embedding = computeVisualEmbedding(it.path); } catch (Throwable ignored) {}
                                }
                                if (kept.embedding == null || kept.embedding.length == 0) {
                                    try { kept.embedding = computeVisualEmbedding(kept.path); } catch (Throwable ignored) {}
                                }
                                double sim = cosineSim(it.embedding, kept.embedding);
                                if (sim >= DUP_SIMILARITY_THRESHOLD) {
                                    matchedDist = dist;
                                    matchedIdx = k;
                                }
                            }
                        }
                    }
                    if (matchedIdx >= 0) {
                        PhotoItem orig = keptItems.get(matchedIdx);
                        Integer gid = orig.dupGroupId;
                        if (gid == null) {
                            gid = nextDupGroupId++;
                            orig.dupGroupId = gid;
                            List<PhotoItem> grp = new ArrayList<>();
                            grp.add(orig);
                            dupGroupsMap.put(gid, grp);
                        }
                        it.dupGroupId = gid;
                        it.duplicateOf = orig.path;
                        dupGroupsMap.get(gid).add(it);
                        it.category = CAT_DUP;
                        it.rejectReason = "Duplicate (Set #" + gid + ")";
                        addGalleryItem(it);
                    } else {
                        int newIdx = keptItems.size();
                        keptHashes.add(h);
                        keptSha256.add(sha);
                        keptItems.add(it);
                        nonDups.add(it);
                        seenArBins.add(arBin);
                        if (it.fileSize > 0) {
                            seenSizes.add(it.fileSize);
                            if (!sha.isEmpty()) {
                                List<Integer> grp = shaGroups.get(sha);
                                if (grp == null) {
                                    grp = new ArrayList<>();
                                    shaGroups.put(sha, grp);
                                }
                                grp.add(newIdx);
                            } else {
                                List<Integer> sb = sizePendingSha.get(it.fileSize);
                                if (sb == null) {
                                    sb = new ArrayList<>();
                                    sizePendingSha.put(it.fileSize, sb);
                                }
                                sb.add(newIdx);
                            }
                        } else if (!sha.isEmpty()) {
                            List<Integer> grp = shaGroups.get(sha);
                            if (grp == null) {
                                grp = new ArrayList<>();
                                shaGroups.put(sha, grp);
                            }
                            grp.add(newIdx);
                        }
                        if (hasHash) {
                            for (int b = 0; b < numBands; b++) {
                                int seg = (int) ((h >>> (b * 16)) & 0xFFFFL);
                                long bKey = packBandKey(b, seg, arBin);
                                List<Integer> bucket = bandBuckets.get(bKey);
                                if (bucket == null) {
                                    bucket = new ArrayList<>();
                                    bandBuckets.put(bKey, bucket);
                                }
                                bucket.add(newIdx);
                            }
                        }
                    }
                    if (dupMatchIdx % 10 == 0 || dupMatchIdx == nOrd) {
                        double p = 0.53 + 0.11 * ((double) dupMatchIdx / Math.max(1, nOrd));
                        progress = Math.max(progress, p);
                        teleUpdate(progress, total);
                        statusMessage = "Matching duplicates (" + dupMatchIdx + "/" + nOrd + "): " + it.filename;
                        notifyService(statusMessage, progress, true);
                    }
                    if (dupMatchIdx > 0 && (dupMatchIdx % 25 == 0 || dupMatchIdx == nOrd)) {
                        db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "duplicates", total, dupMatchIdx);
                    }
                }
                for (List<PhotoItem> grp : dupGroupsMap.values()) {
                    int sz = grp.size();
                    for (PhotoItem m : grp) m.dupGroupSize = sz;
                }
            } else {
                nonDups.addAll(survivors);
            }

            // Stage 3: Burst / Set Grouping & Best Pick
            activeStage = "grouping";
            activeProcessed = 0;
            db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "grouping", total, 0);
            if (runGroup) {
                int nGrp = nonDups.size();
                for (int i = 0; i < nGrp; i++) {
                    activeProcessed = i;
                    if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "grouping", nGrp, i, sessionId)) {
                        finishCancelled(sessionId, records);
                        return;
                    }
                    PhotoItem it = nonDups.get(i);
                    boolean changed = false;
                    if (!it.blurDone) {
                        try { computeSharpnessAndQuality(it); } catch (Throwable ignored) {}
                        it.blurDone = true;
                        changed = true;
                    }
                    if (it.embedding != null && it.embedding.length > 0) {
                        cacheEmbHits++;
                    } else {
                        try { it.embedding = computeVisualEmbedding(it.path); } catch (Throwable ignored) {}
                        changed = true;
                    }
                    if (changed) db.upsertPhotoCache(inputDir, it);

                    if (i % 5 == 0 || i == nGrp - 1) {
                        double p = 0.64 + 0.24 * ((double) (i + 1) / Math.max(1, nGrp));
                        progress = p;
                        teleUpdate(p, total);
                        statusMessage = "Grouping photo sets (" + (i + 1) + "/" + nGrp + "): " + it.filename;
                        notifyService(statusMessage, p, true);
                    }
                    if (i > 0 && (i % 25 == 0 || i == nGrp - 1)) {
                        db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "running", "grouping", total, i + 1);
                    }
                }

                // Sort chronologically and partition into EXIF Time-Indexed Windows before similarity comparison
                Collections.sort(nonDups, new Comparator<PhotoItem>() {
                    @Override
                    public int compare(PhotoItem a, PhotoItem b) {
                        return Long.compare(a.capturedMs, b.capturedMs);
                    }
                });
                List<List<PhotoItem>> timeWindows = new ArrayList<>();
                for (PhotoItem it : nonDups) {
                    if (timeWindows.isEmpty()) {
                        List<PhotoItem> w = new ArrayList<>();
                        w.add(it);
                        timeWindows.add(w);
                    } else {
                        List<PhotoItem> lastW = timeWindows.get(timeWindows.size() - 1);
                        PhotoItem prev = lastW.get(lastW.size() - 1);
                        if (Math.abs(it.capturedMs - prev.capturedMs) <= maxTimeGapMs) {
                            lastW.add(it);
                        } else {
                            List<PhotoItem> w = new ArrayList<>();
                            w.add(it);
                            timeWindows.add(w);
                        }
                    }
                }
                int nextSetId = 1;
                List<List<PhotoItem>> sets = new ArrayList<>();
                for (List<PhotoItem> window : timeWindows) {
                    if (window.size() == 1) {
                        sets.add(window);
                        continue;
                    }
                    PhotoItem first = window.get(0);
                    List<PhotoItem> curGroup = new ArrayList<>();
                    curGroup.add(first);
                    float[] lastEmb = first.embedding;
                    float[] runningSum = (lastEmb != null && lastEmb.length > 0) ? Arrays.copyOf(lastEmb, lastEmb.length) : null;
                    for (int wi = 1; wi < window.size(); wi++) {
                        PhotoItem it = window.get(wi);
                        double prevSim = cosineSim(lastEmb, it.embedding);
                        double meanSim = prevSim;
                        if (runningSum != null && it.embedding != null && runningSum.length == it.embedding.length) {
                            double normSq = 0.0;
                            double dot = 0.0;
                            for (int d = 0; d < runningSum.length; d++) {
                                normSq += (double) runningSum[d] * runningSum[d];
                                dot += (double) runningSum[d] * it.embedding[d];
                            }
                            if (normSq > 1e-12) meanSim = dot / Math.sqrt(normSq);
                        }
                        double sim = Math.max(prevSim, meanSim);
                        if (sim >= SIMILARITY_THRESHOLD) {
                            curGroup.add(it);
                            lastEmb = it.embedding;
                            if (runningSum != null && it.embedding != null && runningSum.length == it.embedding.length) {
                                for (int d = 0; d < runningSum.length; d++) runningSum[d] += it.embedding[d];
                            }
                        } else {
                            sets.add(curGroup);
                            curGroup = new ArrayList<>();
                            curGroup.add(it);
                            lastEmb = it.embedding;
                            runningSum = (lastEmb != null && lastEmb.length > 0) ? Arrays.copyOf(lastEmb, lastEmb.length) : null;
                        }
                    }
                    if (!curGroup.isEmpty()) sets.add(curGroup);
                }
                for (List<PhotoItem> group : sets) {
                    int sid = nextSetId++;
                    int groupSize = group.size();
                    for (PhotoItem it : group) {
                        it.setId = sid;
                        double subjSharp = Math.max(it.subjectSharpness, it.sharpness);
                        double styleBonus = ("bokeh".equals(it.blurType) || "portrait_dof".equals(it.blurType)) ? 1.12 : 1.0;
                        it.qualityScore = (subjSharp * 0.7 + it.contrastScore * 0.2 + it.exposureScore * 0.1) * styleBonus;
                    }
                    Collections.sort(group, new Comparator<PhotoItem>() {
                        @Override
                        public int compare(PhotoItem a, PhotoItem b) {
                            int c = Double.compare(b.qualityScore, a.qualityScore);
                            if (c != 0) return c;
                            return Double.compare(b.sharpness, a.sharpness);
                        }
                    });
                    PhotoItem best = group.isEmpty() ? null : group.get(0);
                    if (best != null) {
                        double bestScore = Math.max(1.0, best.qualityScore);
                        best.category = CAT_BEST;
                        best.setRank = 1;
                        best.setSize = groupSize;
                        best.bestInSetName = best.filename;
                        best.similarityToBest = 1.0;
                        best.starRating = (Math.max(best.subjectSharpness, best.sharpness) >= blurThreshold * 1.3 && best.exposureScore >= 55.0) ? 5 : 4;
                        if (groupSize > 1) {
                            PhotoItem second = group.get(1);
                            int diffPct = (int) Math.round(Math.max(0.0, (best.qualityScore - second.qualityScore) / Math.max(1.0, second.qualityScore) * 100.0));
                            best.recommendNote = (diffPct >= 5)
                                ? ("⭐ แนะนำดีที่สุดในชุด #" + sid + " (ดีกว่าอันดับ 2 +" + diffPct + "%)")
                                : ("⭐ แนะนำดีที่สุดในชุด #" + sid + " (คมชัดและแสงสมดุลสุด)");
                        } else {
                            best.recommendNote = "⭐ ภาพเดี่ยวคมชัดแนะนำเก็บไว้";
                        }
                        addGalleryItem(best);

                        for (int rIdx = 1; rIdx < groupSize; rIdx++) {
                            PhotoItem it = group.get(rIdx);
                            it.category = CAT_SET;
                            it.setRank = rIdx + 1;
                            it.setSize = groupSize;
                            it.bestInSetName = best.filename;
                            it.similarityToBest = cosineSim(best.embedding, it.embedding);
                            double ratio = it.qualityScore / bestScore;
                            int gapPct = (int) Math.round(Math.max(0.0, (1.0 - ratio) * 100.0));
                            if (ratio >= 0.92) {
                                it.starRating = 4;
                                it.recommendNote = "ใกล้เคียงภาพแนะนำ (" + best.filename + ") ต่างเพียง " + gapPct + "% • เก็บสำรองได้";
                            } else if (ratio >= 0.78) {
                                it.starRating = 3;
                                it.recommendNote = "รองจาก " + best.filename + " (-" + gapPct + "%) • พิจารณาคัดออก";
                            } else if (ratio >= 0.60) {
                                it.starRating = 2;
                                it.recommendNote = "คมชัด/แสงน้อยกว่า " + best.filename + " (-" + gapPct + "%) • แนะนำลบ";
                            } else {
                                it.starRating = 1;
                                it.recommendNote = "ด้อยสุดในชุดเทียบกับ " + best.filename + " (-" + gapPct + "%) • แนะนำลบ";
                            }
                            addGalleryItem(it);
                        }
                    }
                }
            }

            // Stage 4: Copy / Move into output folders (skipped completely in "inplace" mode -> 0 extra space!)
            if (!"inplace".equals(mode)) {
                List<PhotoItem> toOrganize = new ArrayList<>();
                for (PhotoItem it : records) {
                    if (it.category != null && !it.category.isEmpty()) toOrganize.add(it);
                }
                int nOrg = toOrganize.size();
                for (int i = 0; i < nOrg; i++) {
                    if (checkPauseOrStop(inputDir, outputDir, blurThreshold, mode, "organize", nOrg, i, sessionId)) {
                        finishCancelled(sessionId, records);
                        return;
                    }
                    PhotoItem it = toOrganize.get(i);
                    File targetDir = new File(outputDir, it.category);
                    if (CAT_SET.equals(it.category) && it.setId != null) {
                        targetDir = new File(targetDir, String.format(Locale.US, "Set_%03d", it.setId));
                    }
                    File src = new File(it.path);
                    if (src.isFile()) {
                        File dest = uniqueFile(targetDir, src.getName());
                        if ("move".equals(mode)) {
                            moveFile(src, dest);
                        } else {
                            copyFile(src, dest);
                        }
                        it.destinationPath = dest.getAbsolutePath();
                        db.upsertPhotoCache(inputDir, it);
                    }
                    if (i % 10 == 0 || i == nOrg - 1) {
                        double p = 0.88 + 0.12 * ((double) (i + 1) / Math.max(1, nOrg));
                        progress = p;
                        teleUpdate(p, total);
                        statusMessage = "จัดเก็บไฟล์ (" + (i + 1) + "/" + nOrg + "): " + it.filename;
                        notifyService(statusMessage, p, true);
                    }
                }
            }

            // Persist assigned categories/dup groups/set ids into photo_cache across all modes (including inplace)
            db.upsertPhotoCacheBatch(inputDir, records);
            db.upsertSessionFiles(sessionId, records);
            db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "completed", "done", total, total);
            db.updateScanSession(sessionId, "Completed", total, cntBest, cntSet, cntDup, cntBlur);

            StringBuilder cacheNote = new StringBuilder();
            List<String> cParts = new ArrayList<>();
            if (cacheBlurHits > 0) cParts.add("Blur " + cacheBlurHits);
            if (cachePhashHits > 0) cParts.add("pHash " + cachePhashHits);
            if (cacheEmbHits > 0) cParts.add("Group " + cacheEmbHits);
            if (!cParts.isEmpty()) cacheNote.append(" (Cache: ").append(joinStrings(cParts, ", ")).append(")");

            synchronized (stateLock) {
                runState = "idle";
                progress = 1.0;
                teleFinishLocked(total, false);
                statusMessage = "Completed! Scanned " + total + " photos" + cacheNote;
                syncVersion.incrementAndGet();
            }
            notifyService("Scan complete (" + total + " photos)", 1.0, false);

        } catch (Throwable exc) {
            int errTotal = Math.max(total, records.size());
            int errDone = Math.max(0, Math.min(errTotal, activeProcessed));
            try { db.upsertPhotoCacheBatch(inputDir, records); } catch (Throwable ignored) {}
            try { db.upsertSessionFiles(sessionId, records); } catch (Throwable ignored) {}
            try { db.updateCheckpoint(inputDir, outputDir, blurThreshold, mode, "stopped", activeStage, errTotal, errDone); } catch (Throwable ignored) {}
            try { db.updateScanSession(sessionId, "Stopped", errTotal, cntBest, cntSet, cntDup, cntBlur); } catch (Throwable ignored) {}
            synchronized (stateLock) {
                runState = "idle";
                teleFinishLocked(teleTotalItems, true);
                lastError = exc.getMessage() != null ? exc.getMessage() : exc.toString();
                statusMessage = "Scan interrupted: " + lastError;
                galleryVersion.incrementAndGet();
                syncVersion.incrementAndGet();
            }
            notifyService("Scan interrupted", progress, false);
        } finally {
            releaseScanMemory();
        }
    }

    /** Release temporary visual embedding buffers and reclaim RAM immediately after scan completes/stops. */
    private void releaseScanMemory() {
        synchronized (stateLock) {
            for (LinkedHashMap<String, PhotoItem> bucket : galleryItems.values()) {
                if (bucket == null) continue;
                for (PhotoItem it : bucket.values()) {
                    if (it != null) {
                        it.embedding = null;
                    }
                }
            }
        }
        try {
            System.gc();
        } catch (Throwable ignored) {
        }
    }

    private void finishCancelled(long sessionId, List<PhotoItem> records) {
        db.upsertSessionFiles(sessionId, records);
        synchronized (stateLock) {
            runState = "idle";
            teleFinishLocked(teleTotalItems, true);
            statusMessage = "หยุดการสแกนแล้ว (บันทึกความคืบหน้าลงแคชเรียบร้อย)";
        }
        notifyService("หยุดการสแกนแล้ว", progress, false);
        releaseScanMemory();
    }

    // ------------------------------------------------------------------
    // Fast Low-Memory Image Analysis Helpers
    // ------------------------------------------------------------------
    private static void collectImages(File dir, File excludeOut, File excludeTrash, List<File> acc) {
        File[] children = dir.listFiles();
        if (children == null) return;
        String outAbs = excludeOut.getAbsolutePath();
        String trashAbs = excludeTrash.getAbsolutePath();
        for (File f : children) {
            String abs = f.getAbsolutePath();
            if (abs.equals(outAbs) || abs.equals(trashAbs)) continue;
            if (f.getName().startsWith(".")) continue;
            if (f.isDirectory()) {
                collectImages(f, excludeOut, excludeTrash, acc);
            } else if (isSupportedImage(f)) {
                acc.add(f);
            }
        }
    }

    private static long readCaptureTimeMs(File file) {
        try {
            ExifInterface exif = new ExifInterface(file.getAbsolutePath());
            String dt = exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL);
            if (dt == null || dt.isEmpty()) dt = exif.getAttribute(ExifInterface.TAG_DATETIME);
            if (dt != null && !dt.isEmpty()) {
                SimpleDateFormat sdf = new SimpleDateFormat("yyyy:MM:dd HH:mm:ss", Locale.US);
                Date parsed = sdf.parse(dt);
                if (parsed != null) return parsed.getTime();
            }
        } catch (Exception ignored) {}
        return file.lastModified();
    }

    private static Bitmap decodeSampled(String path, int targetSize) {
        try {
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(path, opts);
            int w = opts.outWidth;
            int h = opts.outHeight;
            if (w <= 0 || h <= 0) return null;
            int maxDim = Math.max(targetSize * 3, 768);
            int sample = 1;
            while (((w / (sample * 2)) >= targetSize && (h / (sample * 2)) >= targetSize)
                || (((w / sample) > maxDim || (h / sample) > maxDim)
                    && (w / (sample * 2)) >= 16 && (h / (sample * 2)) >= 16)) {
                sample *= 2;
            }
            for (int attempt = 0; attempt < 3; attempt++) {
                try {
                    opts.inJustDecodeBounds = false;
                    opts.inSampleSize = sample;
                    opts.inPreferredConfig = Bitmap.Config.RGB_565;
                    return BitmapFactory.decodeFile(path, opts);
                } catch (OutOfMemoryError oom) {
                    sample *= 2;
                    try { System.gc(); } catch (Throwable ignored) {}
                }
            }
            return null;
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static void computeSharpnessAndQuality(PhotoItem item) {
        Bitmap bmp = decodeSampled(item.path, 256);
        if (bmp == null) {
            item.sharpness = 0.0;
            return;
        }
        try {
            int w = bmp.getWidth();
            int h = bmp.getHeight();
            if (w < 3 || h < 3) {
                item.sharpness = 0.0;
                return;
            }
            int[] px = new int[w * h];
            bmp.getPixels(px, 0, w, 0, 0, w, h);
            double[] gray = new double[w * h];
            double sumG = 0.0, sumG2 = 0.0;
            for (int i = 0; i < px.length; i++) {
                int c = px[i];
                double g = 0.299 * ((c >> 16) & 0xFF) + 0.587 * ((c >> 8) & 0xFF) + 0.114 * (c & 0xFF);
                gray[i] = g;
                sumG += g;
                sumG2 += g * g;
            }
            double meanG = sumG / px.length;
            double stdG = Math.sqrt(Math.max(0.0, (sumG2 / px.length) - meanG * meanG));
            item.exposureScore = Math.max(0.0, 100.0 - Math.abs(meanG - 128.0) * 0.8);
            item.contrastScore = Math.min(100.0, stdG * 1.4);

            // Multi-region Laplacian variance (Global, Center/Subject, Border/Background, 3x3 patches),
            // directional motion shake anisotropy, and bokeh highlight orb detection.
            int cx1 = Math.max(1, (int) (w * 0.28));
            int cx2 = Math.min(w - 1, (int) (w * 0.72));
            int cy1 = Math.max(1, (int) (h * 0.22));
            int cy2 = Math.min(h - 1, (int) (h * 0.78));

            double sumL = 0.0, sumL2 = 0.0;
            int cnt = 0;
            double sumC = 0.0, sumC2 = 0.0;
            int cntC = 0;
            double sumB = 0.0, sumB2 = 0.0;
            double sumBG = 0.0, sumBG2 = 0.0;
            int cntB = 0;
            int bokehBrightSmooth = 0;
            int borderFlatCnt = 0;
            int borderWhiteCnt = 0;
            double sumGx = 0.0, sumGy = 0.0;
            int borderDarkCnt = 0;
            int borderSkySeaCnt = 0;
            int borderFogMistCnt = 0;
            int topH = Math.max(2, (int) (h * 0.25));
            double topLapSum = 0.0, topLapSum2 = 0.0, topLumaSum = 0.0;
            int topCnt = 0, topEdgeCnt = 0;
            int centerSkinCnt = 0;
            int centerFloralCnt = 0;
            int centerEdgeCnt = 0;
            int borderEdgeCnt = 0;
            double centerSatSum = 0.0;
            double borderSatSum = 0.0;
            float[] hsvTmp = new float[3];
            double[] edgeLaps = new double[Math.max(1, (w - 2) * (h - 2))];
            int edgeLapLen = 0;

            double[] pSum = new double[9];
            double[] pSum2 = new double[9];
            int[] pCnt = new int[9];

            for (int y = 1; y < h - 1; y++) {
                int row = y * w;
                int py = Math.min(2, (y * 3) / h);
                for (int x = 1; x < w - 1; x++) {
                    int idx = row + x;
                    double lap = 4.0 * gray[idx] - gray[idx - 1] - gray[idx + 1] - gray[idx - w] - gray[idx + w];
                    double lap2 = lap * lap;
                    double absLap = Math.abs(lap);
                    sumL += lap;
                    sumL2 += lap2;
                    cnt++;

                    double gxVal = Math.abs(gray[idx + 1] - gray[idx - 1]);
                    double gyVal = Math.abs(gray[idx + w] - gray[idx - w]);
                    double gMag = gxVal + gyVal;
                    sumGx += gxVal;
                    sumGy += gyVal;
                    if (gMag >= 24.0 && edgeLapLen < edgeLaps.length) {
                        edgeLaps[edgeLapLen++] = lap2;
                    }
                    if (y < topH) {
                        topLapSum += lap;
                        topLapSum2 += lap2;
                        topLumaSum += gray[idx];
                        topCnt++;
                        if (gMag > 30.0) topEdgeCnt++;
                    }

                    int pxIdx = Math.min(2, (x * 3) / w);
                    int pId = py * 3 + pxIdx;
                    pSum[pId] += lap;
                    pSum2[pId] += lap2;
                    pCnt[pId]++;

                    android.graphics.Color.colorToHSV(px[idx], hsvTmp);
                    float hue = hsvTmp[0];
                    float sat = hsvTmp[1];
                    float val = hsvTmp[2];

                    boolean inCenter = (x >= cx1 && x < cx2 && y >= cy1 && y < cy2);
                    if (inCenter) {
                        sumC += lap;
                        sumC2 += lap2;
                        cntC++;
                        centerSatSum += sat;
                        if (gMag > 35.0) centerEdgeCnt++;
                        if ((hue <= 50.0f || hue >= 335.0f) && sat >= 0.11f && sat <= 0.69f && val >= 0.24f) {
                            centerSkinCnt++;
                        }
                        if (sat >= 0.45f && val >= 0.28f && (hue <= 70.0f || hue >= 250.0f)) {
                            centerFloralCnt++;
                        }
                    } else {
                        sumB += lap;
                        sumB2 += lap2;
                        double gv = gray[idx];
                        sumBG += gv;
                        sumBG2 += gv * gv;
                        cntB++;
                        borderSatSum += sat;
                        if (gMag > 35.0) borderEdgeCnt++;
                        if (gv < 75.0) borderDarkCnt++;
                        if (absLap < 1.5) borderFlatCnt++;
                        if (gv >= 246.0) borderWhiteCnt++;
                        // Detect open sea / blue sky / fog / mist in border
                        if (hue >= 170.0f && hue <= 270.0f && sat >= 0.07f && val >= 0.24f && gMag < 28.0) {
                            borderSkySeaCnt++;
                        }
                        if (sat < 0.18f && val >= 0.43f && gMag < 24.0) {
                            borderFogMistCnt++;
                        }
                        // True optical bokeh highlight orb: bright glowing smooth circle (175..245), not flat white graphic paper
                        if (gv >= 175.0 && gv <= 245.0 && absLap >= 1.5 && absLap < 20.0) {
                            bokehBrightSmooth++;
                        }
                    }
                }
            }
            if (cnt > 0) {
                double meanL = sumL / cnt;
                item.sharpness = Math.max(0.0, (sumL2 / cnt) - meanL * meanL);
            }
            if (edgeLapLen > 16) {
                double eSum = 0.0;
                for (int i = 0; i < edgeLapLen; i++) eSum += edgeLaps[i];
                item.edgeSharpness = eSum / edgeLapLen;
            } else {
                item.edgeSharpness = item.sharpness;
            }
            if (cntC > 16) {
                double m = sumC / cntC;
                item.centerSharpness = Math.max(0.0, (sumC2 / cntC) - m * m);
            } else {
                item.centerSharpness = item.sharpness;
            }
            double borderMeanLuma = 128.0;
            double borderDarkRatio = 0.0;
            if (cntB > 16) {
                double m = sumB / cntB;
                item.borderSharpness = Math.max(0.0, (sumB2 / cntB) - m * m);
                double mG = sumBG / cntB;
                borderMeanLuma = mG;
                borderDarkRatio = (double) borderDarkCnt / (double) cntB;
                item.borderStd = Math.sqrt(Math.max(0.0, (sumBG2 / cntB) - mG * mG));
                item.borderFlatRatio = (double) borderFlatCnt / (double) cntB;
                item.borderWhiteRatio = (double) borderWhiteCnt / (double) cntB;
                item.bokehScore = (double) bokehBrightSmooth / (double) cntB;
            } else {
                item.borderSharpness = item.sharpness;
                item.borderStd = 25.0;
                item.borderFlatRatio = 0.0;
                item.borderWhiteRatio = 0.0;
                item.bokehScore = 0.0;
            }
            double maxPatch = item.centerSharpness;
            for (int p = 0; p < 9; p++) {
                if (pCnt[p] > 16) {
                    double m = pSum[p] / pCnt[p];
                    double v = Math.max(0.0, (pSum2[p] / pCnt[p]) - m * m);
                    if (v > maxPatch) maxPatch = v;
                }
            }
            item.subjectSharpness = Math.max(item.centerSharpness, Math.max(maxPatch * 0.90, 0.70 * item.centerSharpness + 0.30 * item.borderSharpness));
            double ex = (sumGx / Math.max(1, cnt)) + 1e-6;
            double ey = (sumGy / Math.max(1, cnt)) + 1e-6;
            item.motionRatio = Math.max(ex / ey, ey / ex);

            // Strict Bokeh Gate (v1.8.0.82):
            // (a) Night Bokeh: MUST have dark background + genuine bright specular orbs
            item.nightBokehOrbs = (borderMeanLuma < 80.0 && borderDarkRatio >= 0.45)
                && item.bokehScore >= 0.012 && item.bokehScore <= 0.22
                && item.borderSharpness < 95.0 && item.borderStd >= 18.0;

            // (b) Landscape / Open Sea / Sky / Fog / Wide Scene Guard
            double borderSkySeaRatio = (cntB > 0) ? ((double) borderSkySeaCnt / cntB) : 0.0;
            double borderFogMistRatio = (cntB > 0) ? ((double) borderFogMistCnt / cntB) : 0.0;
            double topLapVar = 999.0;
            double topEdgeDens = 1.0;
            double topMeanLuma = 0.0;
            if (topCnt > 16) {
                double tm = topLapSum / topCnt;
                topLapVar = Math.max(0.0, (topLapSum2 / topCnt) - tm * tm);
                topEdgeDens = (double) topEdgeCnt / topCnt;
                topMeanLuma = topLumaSum / topCnt;
            }
            boolean topStripSmooth = (topLapVar < 38.0 && topEdgeDens < 0.045 && topMeanLuma >= 95.0);
            item.isLandscapeScene = (borderSkySeaRatio >= 0.36 && item.borderSharpness < 65.0)
                || (borderFogMistRatio >= 0.42 && item.borderSharpness < 65.0)
                || ((borderSkySeaRatio + borderFogMistRatio) >= 0.52 && item.borderSharpness < 75.0)
                || (topStripSmooth && (borderSkySeaRatio + borderFogMistRatio) >= 0.28);

            // (c) Portrait / Macro Flower / Animal foreground subject cue (must be crisp close-up & NOT wide sea/fog)
            double skinRatio = (cntC > 0) ? ((double) centerSkinCnt / cntC) : 0.0;
            double floralRatio = (cntC > 0) ? ((double) centerFloralCnt / cntC) : 0.0;
            double cSatMean = (cntC > 0) ? (centerSatSum / cntC) : 0.0;
            double bSatMean = (cntB > 0) ? (borderSatSum / cntB) : 0.0;
            double cEdgeDens = (cntC > 0) ? ((double) centerEdgeCnt / cntC) : 0.0;
            double bEdgeDens = (cntB > 0) ? ((double) borderEdgeCnt / cntB) : 1e-6;
            boolean centerCrispEnough = (item.centerSharpness >= 145.0 && cEdgeDens >= 0.11);
            if (!item.isLandscapeScene) {
                boolean isPortraitSkin = (skinRatio >= 0.10 && skinRatio <= 0.65 && centerCrispEnough);
                boolean isFlowerSubj = (floralRatio >= 0.16 && cSatMean >= 0.35 && cSatMean > bSatMean + 0.10 && centerCrispEnough);
                boolean isAnimalFocus = (item.centerSharpness >= 200.0
                    && item.centerSharpness >= item.borderSharpness * 6.0
                    && cEdgeDens >= 0.14 && (cEdgeDens / Math.max(1e-6, bEdgeDens)) >= 3.0
                    && item.borderSharpness < 70.0 && item.borderStd >= 20.0);
                item.hasBokehSubject = isPortraitSkin || isFlowerSubj || isAnimalFocus;
            } else {
                item.hasBokehSubject = false;
            }
        } finally {
            bmp.recycle();
        }
    }

    private static String blurTypeLabelFor(String blurType) {
        if ("bokeh".equals(blurType)) return "✨ โบเก้ (หน้าชัดหลังละลาย)";
        if ("portrait_dof".equals(blurType)) return "🎯 หน้าชัดหลังเบลอ";
        if ("back_focus".equals(blurType)) return "🔄 หลังชัดหน้าเบลอ";
        if ("motion_blur".equals(blurType)) return "💨 เบลอเพราะสั่นไหว";
        if ("soft_blur".equals(blurType)) return "🌫 หลุดโฟกัส / เบลอทั้งภาพ";
        return "✅ คมชัดทั้งภาพ";
    }

    private static boolean classifyBlurType(PhotoItem it, double threshold, String blurMode) {
        double t = Math.max(10.0, threshold);
        double cLap = it.centerSharpness > 0 ? it.centerSharpness : it.sharpness;
        double bLap = it.borderSharpness > 0 ? it.borderSharpness : it.sharpness;
        double subj = Math.max(cLap, it.subjectSharpness);
        double edgeSh = it.edgeSharpness > 0 ? it.edgeSharpness : it.sharpness;

        // Guard against white-background product shots, maps, news thumbnails, and screenshots
        boolean isFlatGraphicBg = (it.borderFlatRatio >= 0.35) || (it.borderWhiteRatio >= 0.25) || (bLap < 4.0);
        double borderCap = Math.min(t * 1.4, 120.0);
        boolean bgTrulyBlurred = (bLap < borderCap) && (bLap < subj * 0.30);

        double minSubjectSharpness = Math.max(t * 1.35, 140.0);
        boolean isNightBokeh = it.nightBokehOrbs && !isFlatGraphicBg && subj >= t * 1.05
            && bgTrulyBlurred && it.bokehScore >= 0.012 && it.bokehScore <= 0.25 && it.borderStd >= 18.0;
        boolean isSubjectBokeh = !it.isLandscapeScene && it.hasBokehSubject && !isFlatGraphicBg
            && cLap >= minSubjectSharpness && subj >= minSubjectSharpness
            && bgTrulyBlurred && bLap < subj * 0.25 && it.borderStd >= 20.0 && it.borderFlatRatio < 0.30;

        String btype;
        if (!isFlatGraphicBg && bLap >= Math.max(t * 1.2, 40.0) && it.borderStd >= 18.0 && cLap < t * 0.60 && cLap < bLap * 0.40 && subj < bLap * 0.80) {
            btype = "back_focus";
        } else if (isNightBokeh || isSubjectBokeh) {
            btype = "bokeh";
        } else if (!it.isLandscapeScene && !isFlatGraphicBg && it.hasBokehSubject && cLap >= Math.max(t * 1.15, 120.0) && subj >= Math.max(t * 1.15, 120.0) && bgTrulyBlurred) {
            btype = "portrait_dof";
        } else if (it.sharpness >= t || subj >= t || (cLap >= t * 0.85 && bLap >= t * 0.55)
            || (edgeSh >= t * 1.15 && subj >= t * 0.65) || (isFlatGraphicBg && subj >= t * 0.85)) {
            btype = "sharp";
        } else if (it.motionRatio >= 1.32) {
            btype = "motion_blur";
        } else {
            btype = "soft_blur";
        }
        it.blurType = btype;
        it.blurTypeLabel = blurTypeLabelFor(btype);

        boolean rejected;
        if ("strict".equals(blurMode)) {
            rejected = (it.sharpness < t) || "back_focus".equals(btype) || "motion_blur".equals(btype) || "soft_blur".equals(btype);
        } else if ("shake_only".equals(blurMode)) {
            rejected = "motion_blur".equals(btype) || "soft_blur".equals(btype);
        } else {
            // protect_bokeh (default)
            rejected = "back_focus".equals(btype) || "motion_blur".equals(btype) || "soft_blur".equals(btype);
        }
        if (rejected) {
            if ("back_focus".equals(btype)) {
                it.rejectReason = String.format(Locale.US, "%s (หน้า %.0f / หลัง %.0f)", it.blurTypeLabel, cLap, bLap);
            } else {
                it.rejectReason = String.format(Locale.US, "%s (คม %.0f < %.0f)", it.blurTypeLabel, it.sharpness, t);
            }
        }
        return rejected;
    }

    private static String computeFileSha256(String path) {
        try (FileInputStream fis = new FileInputStream(path)) {
            java.security.MessageDigest md = java.security.MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[65536];
            int n;
            while ((n = fis.read(buf)) > 0) md.update(buf, 0, n);
            byte[] digest = md.digest();
            StringBuilder sb = new StringBuilder(digest.length * 2);
            for (byte b : digest) sb.append(String.format(Locale.US, "%02x", b & 0xff));
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private static final int UNKNOWN_AR_BIN = Integer.MIN_VALUE;

    private static int computeAspectRatioBin(PhotoItem item) {
        if (item.width > 0 && item.height > 0) {
            double d = Math.max(DUP_MAX_AR_DIFF, 1e-4);
            if (d >= 1.0) return 0;
            double ar = (double) item.width / (double) item.height;
            // Step strictly larger than -log(1 - d) guarantees |bin1 - bin2| <= 1 for all pairs
            // passing aspectRatiosClose() (|ar1 - ar2| / max(ar1, ar2) <= d) -> 100% exact recall.
            double step = -Math.log(Math.max(1.0 - d, 1e-6)) * (1.0 + 1e-9);
            return (int) Math.floor(Math.log(Math.max(ar, 1e-6)) / step);
        }
        return UNKNOWN_AR_BIN;
    }

    private static long packBandKey(int bandIdx, int seg16, int arBin) {
        long arPart = (arBin == UNKNOWN_AR_BIN) ? 0x7FFFFFL : ((long) (arBin + 0x400000) & 0x7FFFFFL);
        return (((long) bandIdx & 0xFL) << 40) | (((long) seg16 & 0xFFFFL) << 24) | arPart;
    }

    private static boolean aspectRatiosClose(PhotoItem a, PhotoItem b) {
        if (a.width > 0 && a.height > 0 && b.width > 0 && b.height > 0) {
            double ar1 = (double) a.width / (double) a.height;
            double ar2 = (double) b.width / (double) b.height;
            double denom = Math.max(Math.max(ar1, ar2), 1e-6);
            return (Math.abs(ar1 - ar2) / denom) <= DUP_MAX_AR_DIFF;
        }
        return true;
    }

    private static String computeDHashHex(String path) {
        Bitmap bmp = decodeSampled(path, 32);
        if (bmp == null) return "";
        Bitmap scaled = null;
        try {
            scaled = Bitmap.createScaledBitmap(bmp, 9, 8, true);
            long hash = 0L;
            int bit = 0;
            for (int y = 0; y < 8; y++) {
                for (int x = 0; x < 8; x++) {
                    int c1 = scaled.getPixel(x, y);
                    int c2 = scaled.getPixel(x + 1, y);
                    int g1 = (((c1 >> 16) & 0xFF) * 30 + ((c1 >> 8) & 0xFF) * 59 + (c1 & 0xFF) * 11);
                    int g2 = (((c2 >> 16) & 0xFF) * 30 + ((c2 >> 8) & 0xFF) * 59 + (c2 & 0xFF) * 11);
                    if (g1 > g2) hash |= (1L << bit);
                    bit++;
                }
            }
            return String.format(Locale.US, "%016x", hash);
        } finally {
            if (scaled != null && scaled != bmp) scaled.recycle();
            bmp.recycle();
        }
    }

    private static long parseHex64(String hex) {
        if (hex == null || hex.isEmpty()) return 0L;
        long result = 0L;
        for (int i = 0; i < hex.length(); i++) {
            int d = Character.digit(hex.charAt(i), 16);
            if (d < 0) return 0L;
            result = (result << 4) | (d & 0xFL);
        }
        return result;
    }

    private static float[] computeVisualEmbedding(String path) {
        Bitmap bmp = decodeSampled(path, 64);
        if (bmp == null) return new float[80];
        Bitmap small = null;
        Bitmap spatialBmp = null;
        try {
            small = Bitmap.createScaledBitmap(bmp, 64, 64, true);
            float[] hist = new float[32]; // 16 H + 8 S + 8 V
            float[] hsv = new float[3];
            int[] px = new int[64 * 64];
            small.getPixels(px, 0, 64, 0, 0, 64, 64);
            for (int c : px) {
                android.graphics.Color.colorToHSV(c, hsv);
                int hb = Math.min(15, Math.max(0, (int) (hsv[0] / 360.0f * 16.0f)));
                int sb = Math.min(7, Math.max(0, (int) (hsv[1] * 8.0f)));
                int vb = Math.min(7, Math.max(0, (int) (hsv[2] * 8.0f)));
                hist[hb] += 1f;
                hist[16 + sb] += 1f;
                hist[24 + vb] += 1f;
            }
            normalizeInPlace(hist);

            spatialBmp = Bitmap.createScaledBitmap(small, 4, 4, true);
            float[] spatial = new float[48];
            int k = 0;
            for (int y = 0; y < 4; y++) {
                for (int x = 0; x < 4; x++) {
                    int c = spatialBmp.getPixel(x, y);
                    spatial[k++] = ((c >> 16) & 0xFF) / 255.0f;
                    spatial[k++] = ((c >> 8) & 0xFF) / 255.0f;
                    spatial[k++] = (c & 0xFF) / 255.0f;
                }
            }
            normalizeInPlace(spatial);

            float[] vec = new float[80];
            for (int i = 0; i < 32; i++) vec[i] = hist[i] * 0.65f;
            for (int i = 0; i < 48; i++) vec[32 + i] = spatial[i] * 0.75f;
            normalizeInPlace(vec);
            return vec;
        } finally {
            if (spatialBmp != null) spatialBmp.recycle();
            if (small != null && small != bmp) small.recycle();
            bmp.recycle();
        }
    }

    private static void normalizeInPlace(float[] v) {
        double sum = 0.0;
        for (float x : v) sum += x * x;
        float norm = (float) Math.sqrt(sum);
        if (norm > 1e-8f) {
            for (int i = 0; i < v.length; i++) v[i] /= norm;
        }
    }

    private static double cosineSim(float[] a, float[] b) {
        if (a == null || b == null || a.length != b.length) return 0.0;
        double dot = 0.0;
        for (int i = 0; i < a.length; i++) dot += a[i] * b[i];
        return dot;
    }

    // ------------------------------------------------------------------
    // Gallery, Selection, Trash & History APIs
    // ------------------------------------------------------------------
    public JSONObject getGalleryJson(String category, int page, int pageSize) throws Exception {
        return getGalleryJson(category, page, pageSize, "all");
    }

    public JSONObject getGalleryJson(String category, int page, int pageSize, String blurFilter) throws Exception {
        synchronized (stateLock) {
            if (!galleryItems.containsKey(category)) category = CAT_BLUR;
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(category);
            Set<String> checked = checkedKeys.get(category);
            // In Review Sets (CAT_SET), ALSO include each multi-photo set's #1 Best Pick right beside #2..#N
            // so users can directly compare #1 against the rest of the set!
            List<PhotoItem> rawAll = new ArrayList<>(map.values());
            if (rawAll.isEmpty() && ("running".equals(runState) || "paused".equals(runState)) && !currentInputDir.isEmpty()) {
                try {
                    List<CacheDb.CachedPhoto> cachedReady = db.queryCachedPhotosForDir(currentInputDir);
                    for (CacheDb.CachedPhoto cp : cachedReady) {
                        if (cp == null || !category.equals(cp.category)) continue;
                        File f = new File(cp.filePath);
                        if (!f.isFile()) continue;
                        PhotoItem it = new PhotoItem();
                        it.path = cp.filePath;
                        it.filename = f.getName();
                        it.destinationPath = cp.destinationPath != null ? cp.destinationPath : "";
                        it.category = cp.category;
                        it.sharpness = cp.sharpness;
                        it.blurType = (cp.blurType != null && !cp.blurType.isEmpty()) ? cp.blurType : "sharp";
                        it.dupGroupId = cp.dupGroupId;
                        it.duplicateOf = cp.duplicateOf != null ? cp.duplicateOf : "";
                        it.setId = cp.setId;
                        it.setRank = cp.setRank;
                        it.width = cp.width;
                        it.height = cp.height;
                        it.fileSize = f.length();
                        it.mtimeMs = f.lastModified();
                        it.capturedMs = cp.capturedMs > 0 ? cp.capturedMs : it.mtimeMs;
                        it.gpsLat = cp.gpsLat;
                        it.gpsLon = cp.gpsLon;
                        it.locationName = cp.locationName != null ? cp.locationName : "";
                        rawAll.add(it);
                    }
                } catch (Throwable ignored) {}
            }
            LinkedHashMap<String, PhotoItem> bestMap = galleryItems.get(CAT_BEST);
            LinkedHashMap<String, PhotoItem> setMap = galleryItems.get(CAT_SET);
            if (CAT_SET.equals(category) && !rawAll.isEmpty()) {
                Set<Integer> activeSetIds = new HashSet<>();
                for (PhotoItem pi : rawAll) {
                    if (pi.setId != null) activeSetIds.add(pi.setId);
                }
                if (bestMap != null) {
                    for (PhotoItem b : bestMap.values()) {
                        if (b.setId != null && activeSetIds.contains(b.setId) && !map.containsKey(b.path)) {
                            rawAll.add(b);
                        }
                    }
                }
            }

            // In Duplicates (CAT_DUP), group each duplicate with its kept original and enforce >= 2 photos per group!
            final Set<String> dupOrigKeys = new HashSet<>();
            final List<PhotoItem> legacyUngroupedDups = new ArrayList<>();
            if (CAT_DUP.equals(category) && !rawAll.isEmpty()) {
                Map<String, PhotoItem> nonDupLookup = new HashMap<>();
                if (bestMap != null) nonDupLookup.putAll(bestMap);
                if (setMap != null) nonDupLookup.putAll(setMap);
                LinkedHashMap<String, List<PhotoItem>> dupGroups = new LinkedHashMap<>();
                Set<String> origAdded = new HashSet<>();
                for (PhotoItem d : rawAll) {
                    if (d.dupGroupId == null && (d.duplicateOf == null || d.duplicateOf.isEmpty())) {
                        legacyUngroupedDups.add(d);
                        continue;
                    }
                    String gkey = (d.dupGroupId != null)
                        ? ("g:" + d.dupGroupId)
                        : ("p:" + d.duplicateOf);
                    List<PhotoItem> grp = dupGroups.get(gkey);
                    if (grp == null) {
                        grp = new ArrayList<>();
                        dupGroups.put(gkey, grp);
                    }
                    grp.add(d);
                    PhotoItem orig = null;
                    if (d.duplicateOf != null && !d.duplicateOf.isEmpty()) {
                        orig = nonDupLookup.get(d.duplicateOf);
                        if (orig == null) {
                            File origFile = new File(d.duplicateOf);
                            if (origFile.isFile()) {
                                orig = new PhotoItem();
                                orig.path = origFile.getAbsolutePath();
                                orig.filename = origFile.getName();
                                orig.fileSize = origFile.length();
                                orig.mtimeMs = origFile.lastModified();
                                orig.capturedMs = orig.mtimeMs;
                                orig.dupGroupId = d.dupGroupId;
                                orig.category = CAT_BEST;
                                nonDupLookup.put(orig.path, orig);
                            }
                        }
                    }
                    if (orig == null && d.dupGroupId != null) {
                        for (PhotoItem cand : nonDupLookup.values()) {
                            if (d.dupGroupId.equals(cand.dupGroupId)) {
                                orig = cand;
                                break;
                            }
                        }
                    }
                    if (orig != null && !map.containsKey(orig.path) && origAdded.add(orig.path)) {
                        dupOrigKeys.add(orig.path);
                        grp.add(0, orig);
                    }
                }
                List<PhotoItem> groupedDups = new ArrayList<>();
                int seqGid = 1;
                for (List<PhotoItem> grp : dupGroups.values()) {
                    if (grp.size() < 2) continue;
                    Integer gidVal = null;
                    for (PhotoItem m : grp) {
                        if (m.dupGroupId != null) { gidVal = m.dupGroupId; break; }
                    }
                    if (gidVal == null) gidVal = seqGid;
                    seqGid++;
                    for (PhotoItem m : grp) {
                        if (m.dupGroupId == null) m.dupGroupId = gidVal;
                        m.dupGroupSize = grp.size();
                        groupedDups.add(m);
                    }
                }
                for (PhotoItem leg : legacyUngroupedDups) {
                    leg.dupGroupSize = 1;
                    groupedDups.add(leg);
                }
                rawAll = groupedDups;
            } else if (CAT_BEST.equals(category) && !rawAll.isEmpty()) {
                List<PhotoItem> nonShots = new ArrayList<>();
                for (PhotoItem pi : rawAll) {
                    if (pi != null && !isLikelyScreenshotByMetadata(new File(pi.path), pi.width, pi.height)) {
                        nonShots.add(pi);
                    }
                }
                rawAll = nonShots;
            }

            JSONObject blurCounts = new JSONObject();
            for (PhotoItem pi : rawAll) {
                String bt = (pi.blurType != null && !pi.blurType.isEmpty()) ? pi.blurType : "sharp";
                blurCounts.put(bt, blurCounts.optInt(bt, 0) + 1);
            }

            List<PhotoItem> all = new ArrayList<>();
            boolean filterActive = blurFilter != null && !blurFilter.isEmpty() && !"all".equalsIgnoreCase(blurFilter);
            for (PhotoItem pi : rawAll) {
                if (filterActive && !blurFilter.equalsIgnoreCase(pi.blurType)) continue;
                all.add(pi);
            }

            // Sort Review Sets grouped by setId & rank (#1 Best Pick first) and hide any set with < 2 photos
            if (CAT_SET.equals(category)) {
                Map<Integer, Integer> sidCounts = new HashMap<>();
                for (PhotoItem pi : all) {
                    if (pi.setId != null) {
                        Integer cur = sidCounts.get(pi.setId);
                        sidCounts.put(pi.setId, (cur == null ? 0 : cur) + 1);
                    }
                }
                List<PhotoItem> validSets = new ArrayList<>();
                for (PhotoItem pi : all) {
                    if (pi.setId != null) {
                        Integer c = sidCounts.get(pi.setId);
                        if (c != null && c >= 2) {
                            pi.setSize = c;
                            validSets.add(pi);
                        }
                    }
                }
                all = validSets;
                Collections.sort(all, new Comparator<PhotoItem>() {
                    @Override
                    public int compare(PhotoItem a, PhotoItem b) {
                        int sa = a.setId == null ? 999999 : a.setId;
                        int sb = b.setId == null ? 999999 : b.setId;
                        if (sa != sb) return Integer.compare(sa, sb);
                        return Integer.compare(a.setRank, b.setRank);
                    }
                });
            } else if (CAT_DUP.equals(category)) {
                Map<Integer, Integer> dgCounts = new HashMap<>();
                for (PhotoItem pi : all) {
                    if (pi.dupGroupId != null) {
                        Integer cur = dgCounts.get(pi.dupGroupId);
                        dgCounts.put(pi.dupGroupId, (cur == null ? 0 : cur) + 1);
                    }
                }
                List<PhotoItem> validDups = new ArrayList<>();
                for (PhotoItem pi : all) {
                    if (pi.dupGroupId == null && (pi.duplicateOf == null || pi.duplicateOf.isEmpty())) {
                        pi.dupGroupSize = 1;
                        validDups.add(pi);
                    } else if (pi.dupGroupId != null) {
                        Integer c = dgCounts.get(pi.dupGroupId);
                        if (c != null && c >= 2) {
                            pi.dupGroupSize = c;
                            validDups.add(pi);
                        }
                    }
                }
                all = validDups;
                Collections.sort(all, new Comparator<PhotoItem>() {
                    @Override
                    public int compare(PhotoItem a, PhotoItem b) {
                        int ga = a.dupGroupId == null ? 999999 : a.dupGroupId;
                        int gb = b.dupGroupId == null ? 999999 : b.dupGroupId;
                        if (ga != gb) return Integer.compare(ga, gb);
                        int oa = dupOrigKeys.contains(a.path) ? 0 : 1;
                        int ob = dupOrigKeys.contains(b.path) ? 0 : 1;
                        return Integer.compare(oa, ob);
                    }
                });
            }

            int total = all.size();
            page = Math.max(1, page);
            pageSize = Math.max(12, Math.min(120, pageSize));
            int start = (page - 1) * pageSize;
            int end = Math.min(total, start + pageSize);

            long estBytes = 0;
            int checkedCount = 0;
            boolean hasImported = false;
            for (PhotoItem pi : rawAll) {
                if (pi.path != null && (pi.path.contains("PhotoOrganizerAI_Imports") || pi.path.contains("PhotoOrganizerAI_External"))) {
                    hasImported = true;
                    break;
                }
            }
            Set<String> visibleKeys = new HashSet<>();
            for (PhotoItem pi : all) {
                if (pi != null && pi.path != null) visibleKeys.add(pi.path);
            }
            LinkedHashMap<String, PhotoItem> bestLookup = galleryItems.get(CAT_BEST);
            for (String k : checked) {
                if (!visibleKeys.contains(k)) continue;
                PhotoItem pi = map.get(k);
                if (pi == null && CAT_SET.equals(category) && bestLookup != null) {
                    pi = bestLookup.get(k);
                }
                if (pi != null) {
                    checkedCount++;
                    estBytes += Math.max(0, pi.fileSize);
                }
            }

            JSONArray arr = new JSONArray();
            SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US);
            for (int i = start; i < end; i++) {
                PhotoItem r = all.get(i);
                JSONObject o = new JSONObject();
                o.put("key", r.path);
                o.put("filename", r.filename);
                o.put("path", r.path);
                o.put("active_path", r.activePath());
                o.put("destination_path", r.destinationPath == null ? "" : r.destinationPath);
                o.put("category", r.category);
                o.put("is_set_best", CAT_SET.equals(category) && CAT_BEST.equals(r.category));
                o.put("is_dup_original", CAT_DUP.equals(category) && dupOrigKeys.contains(r.path));
                o.put("dup_group_id", r.dupGroupId == null ? JSONObject.NULL : r.dupGroupId);
                o.put("dup_group_size", r.dupGroupSize);
                o.put("sharpness", Math.round(r.sharpness * 10.0) / 10.0);
                o.put("center_sharpness", Math.round(r.centerSharpness * 10.0) / 10.0);
                o.put("border_sharpness", Math.round(r.borderSharpness * 10.0) / 10.0);
                o.put("blur_type", r.blurType == null ? "" : r.blurType);
                o.put("blur_type_label", (r.blurTypeLabel != null && !r.blurTypeLabel.isEmpty()) ? r.blurTypeLabel : blurTypeLabelFor(r.blurType));
                o.put("set_id", r.setId == null ? JSONObject.NULL : r.setId);
                o.put("set_rank", r.setRank);
                o.put("set_size", r.setSize);
                o.put("star_rating", r.starRating);
                o.put("recommend_note", r.recommendNote == null ? "" : r.recommendNote);
                o.put("best_in_set_name", r.bestInSetName == null ? "" : r.bestInSetName);
                o.put("file_size", r.fileSize);
                o.put("file_size_fmt", formatBytes(r.fileSize));
                o.put("width", r.width);
                o.put("height", r.height);
                o.put("captured_at", r.capturedMs > 0 ? sdf.format(new Date(r.capturedMs)) : "");
                o.put("reject_reason", r.rejectReason == null ? "" : r.rejectReason);
                o.put("checked", checked.contains(r.path));
                arr.put(o);
            }

            JSONObject out = new JSONObject();
            out.put("category", category);
            out.put("total", total);
            out.put("total_unfiltered", rawAll.size());
            out.put("page", page);
            out.put("page_size", pageSize);
            out.put("checked_count", checkedCount);
            out.put("checked_bytes_fmt", formatBytes(estBytes));
            out.put("has_imported", hasImported);
            out.put("blur_counts", blurCounts);
            out.put("items", arr);
            return out;
        }
    }

    public JSONObject getCheckedFilenamesJson(String category) throws Exception {
        synchronized (stateLock) {
            if (!galleryItems.containsKey(category)) category = CAT_BLUR;
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(category);
            Set<String> checked = checkedKeys.get(category);
            JSONArray filenames = new JSONArray();
            JSONArray stems = new JSONArray();
            LinkedHashSet<String> seenStems = new LinkedHashSet<>();
            boolean hasImported = false;
            for (Map.Entry<String, PhotoItem> en : map.entrySet()) {
                if (!checked.contains(en.getKey())) continue;
                PhotoItem pi = en.getValue();
                if (pi == null) continue;
                if (pi.path != null && (pi.path.contains("PhotoOrganizerAI_Imports") || pi.path.contains("PhotoOrganizerAI_External"))) {
                    hasImported = true;
                }
                String fn = pi.filename != null ? pi.filename : "";
                if (fn.isEmpty()) continue;
                filenames.put(fn);
                int dot = fn.lastIndexOf('.');
                String stem = (dot > 0) ? fn.substring(0, dot) : fn;
                // Strip duplicate upload suffix like IMG_3930_1 -> IMG_3930
                stem = stem.replaceFirst("^(IMG_E?\\d{4,})_\\d+$", "$1");
                if (!stem.isEmpty() && seenStems.add(stem)) {
                    stems.put(stem);
                }
            }
            JSONObject out = new JSONObject();
            out.put("category", category);
            out.put("count", filenames.length());
            out.put("has_imported", hasImported);
            out.put("filenames", filenames);
            out.put("stems", stems);
            return out;
        }
    }

    public JSONObject toggleSelection(String category, JSONArray keys, boolean checked) throws Exception {
        synchronized (stateLock) {
            if (!galleryItems.containsKey(category)) return new JSONObject().put("ok", false);
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(category);
            LinkedHashMap<String, PhotoItem> bestMap = galleryItems.get(CAT_BEST);
            Set<String> set = checkedKeys.get(category);
            for (int i = 0; i < keys.length(); i++) {
                String k = keys.optString(i, "");
                if (checked) {
                    if (map.containsKey(k) || (CAT_SET.equals(category) && bestMap != null && bestMap.containsKey(k))) {
                        set.add(k);
                    }
                } else {
                    set.remove(k);
                }
            }
            return getGalleryJson(category, 1, 60);
        }
    }

    public JSONObject selectAllCategory(String category, boolean select) throws Exception {
        synchronized (stateLock) {
            if (!galleryItems.containsKey(category)) return new JSONObject().put("ok", false);
            Set<String> set = checkedKeys.get(category);
            set.clear();
            if (select) set.addAll(galleryItems.get(category).keySet());
            return getGalleryJson(category, 1, 60);
        }
    }

    public JSONObject previewGalleryActionJson(final String category, final String action) throws Exception {
        JSONObject resp = new JSONObject();
        if (!"trash".equals(action) && !"delete".equals(action)) {
            resp.put("ok", false);
            resp.put("message", "คำสั่งไม่ถูกต้อง");
            return resp;
        }
        List<PhotoItem> selected = new ArrayList<>();
        synchronized (stateLock) {
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(category);
            LinkedHashMap<String, PhotoItem> bestMap = galleryItems.get(CAT_BEST);
            Set<String> ch = checkedKeys.get(category);
            if (map == null || ch == null || ch.isEmpty()) {
                resp.put("ok", false);
                resp.put("message", "ยังไม่ได้เลือกรูปภาพ");
                return resp;
            }
            for (String k : ch) {
                PhotoItem pi = map.get(k);
                if (pi == null && CAT_SET.equals(category) && bestMap != null) pi = bestMap.get(k);
                if (pi != null) selected.add(pi);
            }
        }
        if (selected.isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "ยังไม่ได้เลือกรูปภาพ");
            return resp;
        }
        long totalBytes = 0;
        int skippedPreview = 0;
        JSONArray permWarnings = new JSONArray();
        JSONArray samples = new JSONArray();
        for (PhotoItem rec : selected) {
            File orig = new File(rec.path);
            File dest = (rec.destinationPath != null && !rec.destinationPath.isEmpty()) ? new File(rec.destinationPath) : null;
            File primary = orig.isFile() ? orig : (dest != null && dest.isFile() ? dest : null);
            String warn = "";
            long sz = rec.fileSize;
            if (primary == null) {
                warn = "ไม่พบไฟล์บนดิสก์ (จะถูกข้าม)";
                permWarnings.put(rec.filename + ": " + warn);
                skippedPreview++;
            } else {
                sz = primary.length();
                if (!primary.canWrite()) {
                    warn = "ติดสิทธิ์การเข้าถึง (Permission Error)";
                    permWarnings.put(rec.filename + ": " + warn);
                }
            }
            totalBytes += Math.max(0L, sz);
            if (samples.length() < 12) {
                JSONObject s = new JSONObject();
                s.put("name", rec.filename);
                s.put("path", primary != null ? primary.getAbsolutePath() : rec.path);
                s.put("size_fmt", formatBytes(sz));
                s.put("warning", warn);
                samples.put(s);
            }
        }
        resp.put("ok", true);
        resp.put("action", action);
        resp.put("category", category);
        resp.put("file_count", selected.size());
        resp.put("total_bytes", totalBytes);
        resp.put("bytes_fmt", formatBytes(totalBytes));
        resp.put("skipped_count", skippedPreview);
        resp.put("permission_warnings", permWarnings);
        resp.put("sample_files", samples);
        resp.put("can_undo", "trash".equals(action));
        return resp;
    }

    public JSONObject performGalleryAction(final String category, final String action) throws Exception {
        final JSONObject resp = new JSONObject();
        final List<PhotoItem> snapshot = new ArrayList<>();
        final String outputSnapshot;

        synchronized (stateLock) {
            if (bulkActive) {
                resp.put("ok", false);
                resp.put("message", "กำลังดำเนินการลบ/ย้ายไฟล์ชุดก่อนหน้าอยู่ (" + bulkProcessed + "/" + bulkTotal + ") กรุณารอสักครู่");
                return resp;
            }
            if (!galleryItems.containsKey(category)) {
                resp.put("ok", false);
                resp.put("message", "หมวดหมู่ไม่ถูกต้อง");
                return resp;
            }
            LinkedHashMap<String, PhotoItem> map = galleryItems.get(category);
            LinkedHashMap<String, PhotoItem> bestMap = galleryItems.get(CAT_BEST);
            Set<String> set = checkedKeys.get(category);
            for (String k : set) {
                PhotoItem rec = map.get(k);
                if (rec == null && CAT_SET.equals(category) && bestMap != null) {
                    rec = bestMap.get(k);
                }
                if (rec != null) snapshot.add(rec);
            }
            if (snapshot.isEmpty()) {
                resp.put("ok", false);
                resp.put("message", "ยังไม่ได้เลือกรูปภาพ");
                return resp;
            }
            outputSnapshot = currentOutputDir;
            bulkActive = true;
            bulkProcessed = 0;
            bulkTotal = snapshot.size();
            bulkMessage = ("trash".equals(action) ? "กำลังย้ายลงถังขยะ" : "กำลังลบถาวร") + " (0/" + snapshot.size() + ")...";
        }

        // Small batches (<= 20): execute immediately outside stateLock (<50ms) so UI updates instantly.
        // Large batches (> 20): run on background thread so HTTP/WebView NEVER freezes or times out!
        if (snapshot.size() <= 20) {
            return executeBulkGalleryAction(snapshot, action, outputSnapshot);
        }

        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    executeBulkGalleryAction(snapshot, action, outputSnapshot);
                } catch (Exception e) {
                    bulkDoneMessage = "เกิดข้อผิดพลาดระหว่างลบไฟล์: " + e.getMessage();
                    bulkDoneId++;
                    bulkActive = false;
                }
            }
        }, "BulkDeleteWorker");
        t.start();

        String verb = "trash".equals(action) ? "กำลังย้ายลงถังขยะ 30 วัน" : "กำลังลบถาวร";
        resp.put("ok", true);
        resp.put("async", true);
        resp.put("total", snapshot.size());
        resp.put("message", verb + " " + snapshot.size() + " ไฟล์ในเบื้องหลัง...");
        return resp;
    }

    private JSONObject executeBulkGalleryAction(List<PhotoItem> items, String action, String outputSnapshot) throws Exception {
        int okCount = 0;
        int extraCopiesCleaned = 0;
        int cloudAffected = 0;
        int skippedCount = 0;
        JSONArray cloudErrors = new JSONArray();
        JSONArray permErrors = new JSONArray();
        JSONArray allErrors = new JSONArray();
        Set<String> createdTrashPaths = new HashSet<>();
        long totalBytes = 0;
        long expiresAtMs = System.currentTimeMillis() + TRASH_RETENTION_MS;
        String tsPrefix = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
        String verb = "trash".equals(action) ? "ย้ายลงถังขยะ 30 วัน" : "ลบถาวร";
        String dbCat = "trash".equals(action) ? "Trashed" : "Deleted";

        try {
            // 1. Collect all output roots and build ONE single-pass O(M) index (never O(N*M)!)
            LinkedHashSet<String> outputRoots = new LinkedHashSet<>();
            if (outputSnapshot != null && !outputSnapshot.isEmpty()) outputRoots.add(outputSnapshot);
            outputRoots.add(new File(Environment.getExternalStorageDirectory(), "Documents/PhotoOrganizerAI_Output").getAbsolutePath());
            for (String od : db.getDistinctOutputFolders()) {
                if (od != null && !od.isEmpty()) outputRoots.add(od);
            }
            Map<String, List<File>> subfolderIndex = buildOutputSubfolderIndex(outputRoots);

            List<String> chunkRemovedKeys = new ArrayList<>(64);
            List<String> chunkDbPaths = new ArrayList<>(64);
            List<CacheDb.TrashInsert> chunkTrash = new ArrayList<>(64);

            int total = items.size();
            for (int idx = 0; idx < total; idx++) {
                PhotoItem rec = items.get(idx);
                File orig = new File(rec.path);
                File dest = (rec.destinationPath != null && !rec.destinationPath.isEmpty()) ? new File(rec.destinationPath) : null;
                File primary = orig.isFile() ? orig : ((dest != null && dest.isFile()) ? dest : null);

                if (primary == null) {
                    skippedCount++;
                    allErrors.put("ไม่พบไฟล์บนดิสก์: " + rec.filename);
                    extraCopiesCleaned += purgeIndexedCopies(rec.filename, rec.fileSize, subfolderIndex, null);
                    chunkRemovedKeys.add(rec.path);
                } else {
                    long imgSz = primary.length();
                    long sz = imgSz;
                    try {
                        if ("trash".equals(action)) {
                            File companion = findLivePhotoCompanion(primary);
                            File tDest = uniqueFile(trashDir, tsPrefix + "_" + idx + "_" + primary.getName());
                            moveFile(primary, tDest);
                            if (companion != null && companion.isFile()) {
                                try {
                                    long compSz = companion.length();
                                    File compTrash = withSameStemExtension(tDest, companion);
                                    moveFile(companion, compTrash);
                                    sz += compSz;
                                } catch (Exception ignored) {}
                            }
                            if (dest != null && dest.isFile() && !dest.getAbsolutePath().equals(primary.getAbsolutePath())) {
                                File destComp = findLivePhotoCompanion(dest);
                                if (dest.delete()) extraCopiesCleaned++;
                                if (destComp != null && destComp.isFile() && destComp.delete()) extraCopiesCleaned++;
                            }
                            extraCopiesCleaned += purgeIndexedCopies(rec.filename, imgSz, subfolderIndex, tDest.getAbsolutePath());
                            CacheDb.TrashInsert ti = new CacheDb.TrashInsert();
                            ti.filename = rec.filename;
                            ti.originalPath = rec.path;
                            ti.trashPath = tDest.getAbsolutePath();
                            ti.category = rec.category;
                            ti.fileSize = sz;
                            ti.expiresAtMs = expiresAtMs;
                            chunkTrash.add(ti);
                            createdTrashPaths.add(ti.trashPath);
                            chunkDbPaths.add(rec.path);
                            chunkRemovedKeys.add(rec.path);
                            okCount++;
                            totalBytes += sz;
                            if (cloudManager != null) {
                                JSONObject cres = cloudManager.trashCloudFile(rec.path);
                                if (cres != null) {
                                    if (cres.optBoolean("ok")) {
                                        cloudAffected++;
                                    } else if (!cres.optString("error", "").isEmpty()) {
                                        cloudErrors.put("Cloud (" + cres.optString("remote") + ":" + cres.optString("remote_path") + "): " + cres.optString("error"));
                                    }
                                }
                            }
                        } else if ("delete".equals(action)) {
                            File companion = findLivePhotoCompanion(primary);
                            if (primary.delete()) {
                                if (companion != null && companion.isFile()) {
                                    try {
                                        long compSz = companion.length();
                                        if (companion.delete()) sz += compSz;
                                    } catch (Exception ignored) {}
                                }
                                if (dest != null && dest.isFile() && !dest.getAbsolutePath().equals(primary.getAbsolutePath())) {
                                    File destComp = findLivePhotoCompanion(dest);
                                    if (dest.delete()) extraCopiesCleaned++;
                                    if (destComp != null && destComp.isFile() && destComp.delete()) extraCopiesCleaned++;
                                }
                                extraCopiesCleaned += purgeIndexedCopies(rec.filename, imgSz, subfolderIndex, null);
                                chunkDbPaths.add(rec.path);
                                chunkRemovedKeys.add(rec.path);
                                okCount++;
                                totalBytes += sz;
                                if (cloudManager != null) {
                                    JSONObject cres = cloudManager.deleteCloudFile(rec.path);
                                    if (cres != null) {
                                        if (cres.optBoolean("ok")) {
                                            cloudAffected++;
                                        } else if (!cres.optString("error", "").isEmpty()) {
                                            cloudErrors.put("Cloud (" + cres.optString("remote") + ":" + cres.optString("remote_path") + "): " + cres.optString("error"));
                                        }
                                    }
                                }
                            } else {
                                skippedCount++;
                                String pe = "ติดสิทธิ์การเข้าถึง (Permission Error): " + rec.filename;
                                permErrors.put(pe);
                                allErrors.put(pe);
                            }
                        }
                    } catch (SecurityException se) {
                        skippedCount++;
                        String pe = "ติดสิทธิ์การเข้าถึง (Permission Error) (" + rec.filename + "): " + se.getMessage();
                        permErrors.put(pe);
                        allErrors.put(pe);
                    } catch (Exception ex) {
                        skippedCount++;
                        String em = verb + "ไม่สำเร็จ (" + rec.filename + "): " + ex.getMessage();
                        if (!primary.canWrite()) permErrors.put(em);
                        allErrors.put(em);
                    }
                }

                bulkProcessed = idx + 1;
                if ((idx + 1) % 15 == 0 || idx == total - 1) {
                    bulkMessage = verb + " (" + (idx + 1) + "/" + total + ")...";
                    if (total > 20) {
                        notifyService(bulkMessage, (double) (idx + 1) / Math.max(1, total), true);
                    }
                }

                // Commit SQLite & prune memory state in batches of 50 (single fast transaction!)
                if (chunkRemovedKeys.size() >= 50 || idx == total - 1) {
                    db.commitRemovalBatch(chunkDbPaths, dbCat, chunkTrash);
                    synchronized (stateLock) {
                        for (String rk : chunkRemovedKeys) {
                            removeKeyFromAllCategories(rk);
                        }
                        cntBlur = galleryItems.get(CAT_BLUR).size();
                        cntDup = galleryItems.get(CAT_DUP).size();
                        cntSet = galleryItems.get(CAT_SET).size();
                        cntBest = galleryItems.get(CAT_BEST).size();
                    }
                    syncVersion.incrementAndGet();
                    chunkRemovedKeys.clear();
                    chunkDbPaths.clear();
                    chunkTrash.clear();
                }
            }

            cleanupEmptySetSubfolders(outputRoots);

            String extraMsg = extraCopiesCleaned > 0 ? (" • ลบสำเนาในโฟลเดอร์ย่อยอื่นอีก " + extraCopiesCleaned + " ไฟล์") : "";
            String skipMsg = (skippedCount > 0 || permErrors.length() > 0) ? (" • ⚠️ ข้าม/ติดสิทธิ์ " + skippedCount + " ไฟล์") : "";
            String cloudMsg = "";
            if (cloudAffected > 0) {
                String cVerb = "trash".equals(action) ? "ย้ายลงถังขยะบนคลาวด์" : "ลบไฟล์จริงบนคลาวด์";
                cloudMsg = " • ☁️ " + cVerb + "แล้ว " + cloudAffected + " ไฟล์";
            }
            String finalMsg = verb + "สำเร็จ " + okCount + " ไฟล์ (" + formatBytes(totalBytes) + ")" + skipMsg + extraMsg + cloudMsg;
            if (total > 20) {
                notifyService(finalMsg, 1.0, false);
            }

            boolean undoAvailable = false;
            String undoLabel = "";
            if ("trash".equals(action) && !createdTrashPaths.isEmpty()) {
                List<Long> newTrashIds = new ArrayList<>();
                for (CacheDb.TrashRow tr : db.getActiveTrashRows()) {
                    if (tr.trashPath != null && createdTrashPaths.contains(tr.trashPath)) {
                        newTrashIds.add(tr.trashId);
                    }
                }
                if (!newTrashIds.isEmpty()) {
                    synchronized (stateLock) {
                        lastUndoType = "trash";
                        lastUndoLabel = "ย้ายลงถังขยะ " + newTrashIds.size() + " ไฟล์";
                        lastUndoTrashIds.clear();
                        lastUndoTrashIds.addAll(newTrashIds);
                        lastUndoMoves.clear();
                        undoAvailable = true;
                        undoLabel = lastUndoLabel;
                    }
                }
            }

            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("async", false);
            resp.put("succeeded", okCount);
            resp.put("skipped_count", skippedCount);
            resp.put("permission_errors", permErrors);
            resp.put("errors", allErrors);
            resp.put("extra_copies_cleaned", extraCopiesCleaned);
            resp.put("cloud_affected", cloudAffected);
            resp.put("cloud_errors", cloudErrors);
            resp.put("undo_available", undoAvailable);
            resp.put("undo_label", undoLabel);
            resp.put("bytes_fmt", formatBytes(totalBytes));
            resp.put("message", finalMsg);
            bulkDoneMessage = finalMsg;
            bulkDoneId++;
            return resp;
        } finally {
            bulkActive = false;
        }
    }

    private void removeKeyFromAllCategories(String key) {
        for (String cat : ALL_CATS) {
            galleryItems.get(cat).remove(key);
            checkedKeys.get(cat).remove(key);
        }
    }

    private static Map<String, List<File>> buildOutputSubfolderIndex(Set<String> outputRoots) {
        Map<String, List<File>> index = new HashMap<>();
        if (outputRoots == null) return index;
        for (String rootStr : outputRoots) {
            File root = new File(rootStr);
            if (!root.isDirectory()) continue;
            for (String cat : ALL_CATS) {
                File catDir = new File(root, cat);
                if (catDir.isDirectory()) {
                    indexDirRecursive(catDir, index);
                }
            }
        }
        return index;
    }

    private static void indexDirRecursive(File dir, Map<String, List<File>> index) {
        File[] children = dir.listFiles();
        if (children == null) return;
        for (File f : children) {
            if (f.isDirectory()) {
                indexDirRecursive(f, index);
            } else if (f.isFile()) {
                String fn = f.getName();
                int dot = fn.lastIndexOf('.');
                String stemL = ((dot > 0) ? fn.substring(0, dot) : fn).toLowerCase(Locale.US);
                addIndexEntry(index, stemL, f);
                int us = stemL.lastIndexOf('_');
                if (us > 0 && us < stemL.length() - 1) {
                    String tail = stemL.substring(us + 1);
                    if (isAllDigits(tail)) {
                        String baseL = stemL.substring(0, us);
                        if (!baseL.equals(stemL)) addIndexEntry(index, baseL, f);
                    }
                }
            }
        }
    }

    private static boolean isAllDigits(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') return false;
        }
        return !s.isEmpty();
    }

    private static void addIndexEntry(Map<String, List<File>> index, String key, File f) {
        List<File> list = index.get(key);
        if (list == null) {
            list = new ArrayList<>(2);
            index.put(key, list);
        }
        list.add(f);
    }

    private static int purgeIndexedCopies(String filename, long expectedSize, Map<String, List<File>> index, String excludePath) {
        if (filename == null || filename.isEmpty() || index == null || index.isEmpty()) return 0;
        int dot = filename.lastIndexOf('.');
        String stem = (dot > 0) ? filename.substring(0, dot) : filename;
        String stemL = stem.toLowerCase(Locale.US);
        String ext = (dot > 0) ? filename.substring(dot).toLowerCase(Locale.US) : "";
        List<File> cands = index.get(stemL);
        if (cands == null || cands.isEmpty()) return 0;
        int removed = 0;
        for (File f : cands) {
            if (!f.isFile()) continue;
            if (excludePath != null && excludePath.equals(f.getAbsolutePath())) continue;
            String fn = f.getName();
            boolean exact = fn.equalsIgnoreCase(filename);
            boolean suffixed = false;
            if (!exact && !ext.isEmpty() && fn.toLowerCase(Locale.US).endsWith(ext)) {
                String fStemL = fn.substring(0, fn.length() - ext.length()).toLowerCase(Locale.US);
                if (fStemL.startsWith(stemL + "_")) {
                    String tail = fStemL.substring(stemL.length() + 1);
                    if (isAllDigits(tail)) {
                        suffixed = (expectedSize <= 0 || f.length() == expectedSize);
                    }
                }
            }
            if ((exact || suffixed) && f.delete()) {
                removed++;
            }
        }
        return removed;
    }

    private static void cleanupEmptySetSubfolders(Set<String> outputRoots) {
        if (outputRoots == null) return;
        for (String rootStr : outputRoots) {
            File reviewDir = new File(rootStr, CAT_SET);
            File[] subs = reviewDir.listFiles();
            if (subs == null) continue;
            for (File sub : subs) {
                if (sub.isDirectory() && sub.getName().startsWith("Set_")) {
                    String[] inside = sub.list();
                    if (inside != null && inside.length == 0) {
                        sub.delete();
                    }
                }
            }
        }
    }

    /**
     * Return remaining photos back to original source folder and purge redundant Output copies
     * so users never waste duplicate storage space after reviewing/deleting photos.
     */
    public JSONObject previewFinalizeOutputJson(String reqInputDir, String reqOutputDir) throws Exception {
        String outRootStr;
        String inRootStr;
        synchronized (stateLock) {
            String inCand = (reqInputDir != null && !reqInputDir.trim().isEmpty()) ? reqInputDir.trim() : currentInputDir;
            String outCand = (reqOutputDir != null && !reqOutputDir.trim().isEmpty()) ? reqOutputDir.trim() : currentOutputDir;
            if ((outCand == null || outCand.isEmpty()) && inCand != null && !inCand.isEmpty()) {
                outCand = new File(inCand, "_PhotoOrganizer_Output").getAbsolutePath();
            }
            inRootStr = inCand != null ? inCand : "";
            outRootStr = outCand != null ? outCand : "";
        }
        JSONObject resp = new JSONObject();
        if (outRootStr.isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "กรุณาเลือกโฟลเดอร์ที่ใช้งานอยู่ก่อนกดเก็บงาน");
            return resp;
        }
        List<File> outFiles = new ArrayList<>();
        File activeRoot = new File(outRootStr);
        if (activeRoot.isDirectory()) {
            for (String cat : ALL_CATS) {
                File catDir = new File(activeRoot, cat);
                if (catDir.isDirectory()) collectAllFilesRecursive(catDir, outFiles);
            }
        }
        Map<String, String> destToOrig = new HashMap<>();
        synchronized (stateLock) {
            for (String cat : ALL_CATS) {
                for (PhotoItem pi : galleryItems.get(cat).values()) {
                    if (pi.destinationPath != null && !pi.destinationPath.isEmpty()
                        && (pi.destinationPath.equals(outRootStr) || pi.destinationPath.startsWith(outRootStr + File.separator))) {
                        destToOrig.put(pi.destinationPath, pi.path);
                    }
                }
            }
        }
        int movedBackCnt = 0;
        int redundantDelCnt = 0;
        long bytesFreed = 0;
        int skippedCnt = 0;
        JSONArray permWarns = new JSONArray();
        JSONArray samples = new JSONArray();
        File fallbackDir = (!inRootStr.isEmpty()) ? new File(inRootStr) : null;
        for (File f : outFiles) {
            if (!f.isFile()) continue;
            long sz = f.length();
            String origStr = destToOrig.get(f.getAbsolutePath());
            File origFile = (origStr != null && !origStr.isEmpty()) ? new File(origStr) : null;
            if (origFile == null && fallbackDir != null && fallbackDir.isDirectory()) {
                origFile = new File(fallbackDir, f.getName());
            }
            String warn = "";
            if (!f.canWrite()) {
                warn = "ติดสิทธิ์การเข้าถึง (Permission Error)";
                permWarns.put(f.getName() + ": " + warn);
            }
            if (origFile != null && origFile.isFile()) {
                redundantDelCnt++;
                bytesFreed += sz;
                if (samples.length() < 12) {
                    JSONObject s = new JSONObject();
                    s.put("name", f.getName());
                    s.put("path", f.getAbsolutePath());
                    s.put("action_type", "delete_copy");
                    s.put("size_fmt", formatBytes(sz));
                    s.put("warning", warn);
                    samples.put(s);
                }
            } else if (origFile != null) {
                movedBackCnt++;
                if (samples.length() < 12) {
                    JSONObject s = new JSONObject();
                    s.put("name", f.getName());
                    s.put("path", origFile.getAbsolutePath());
                    s.put("action_type", "move_back");
                    s.put("size_fmt", formatBytes(sz));
                    s.put("warning", warn);
                    samples.put(s);
                }
            } else {
                skippedCnt++;
            }
        }
        resp.put("ok", true);
        resp.put("action", "finalize");
        resp.put("file_count", movedBackCnt + redundantDelCnt);
        resp.put("moved_back_count", movedBackCnt);
        resp.put("redundant_delete_count", redundantDelCnt);
        resp.put("bytes_freed", bytesFreed);
        resp.put("bytes_fmt", formatBytes(bytesFreed));
        resp.put("skipped_count", skippedCnt);
        resp.put("permission_warnings", permWarns);
        resp.put("sample_files", samples);
        resp.put("can_undo", movedBackCnt > 0);
        resp.put("input_dir", inRootStr);
        resp.put("output_dir", outRootStr);
        return resp;
    }

    public JSONObject undoLastActionJson() throws Exception {
        String uType;
        List<Long> trashIds;
        List<String[]> moves;
        synchronized (stateLock) {
            uType = lastUndoType;
            trashIds = new ArrayList<>(lastUndoTrashIds);
            moves = new ArrayList<>(lastUndoMoves);
        }
        JSONObject resp = new JSONObject();
        if (uType == null || uType.isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "ไม่มีรายการล่าสุดที่สามารถเลิกทำ (Undo) ได้");
            return resp;
        }
        if ("trash".equals(uType)) {
            JSONArray arr = new JSONArray();
            for (Long id : trashIds) arr.put(id);
            JSONObject r = restoreTrash(arr);
            synchronized (stateLock) {
                lastUndoType = "";
                lastUndoLabel = "";
                lastUndoTrashIds.clear();
            }
            r.put("message", "↩️ เลิกทำสำเร็จ! " + r.optString("message", ""));
            return r;
        } else if ("finalize".equals(uType)) {
            int restored = 0;
            int skipped = 0;
            JSONArray permErrs = new JSONArray();
            JSONArray errs = new JSONArray();
            for (String[] pair : moves) {
                File src = new File(pair[0]);
                File dst = new File(pair[1]);
                if (!src.isFile()) {
                    skipped++;
                    errs.put("ไม่พบไฟล์ต้นทางเพื่อย้อนกลับ: " + src.getName());
                    continue;
                }
                try {
                    File parent = dst.getParentFile();
                    if (parent != null && !parent.exists()) parent.mkdirs();
                    safeMoveForRestore(src, parent != null ? parent : new File("."), dst.getName());
                    restored++;
                } catch (SecurityException se) {
                    skipped++;
                    String pe = "ติดสิทธิ์การเข้าถึง (Permission Error) (" + src.getName() + "): " + se.getMessage();
                    permErrs.put(pe);
                    errs.put(pe);
                } catch (Exception ex) {
                    skipped++;
                    errs.put("ย้อนกลับไม่สำเร็จ (" + src.getName() + "): " + ex.getMessage());
                }
            }
            synchronized (stateLock) {
                lastUndoType = "";
                lastUndoLabel = "";
                lastUndoMoves.clear();
            }
            String msg = "↩️ เลิกทำการเก็บงานสำเร็จ! ย้ายไฟล์กลับโฟลเดอร์ Output " + restored + " ไฟล์"
                + (skipped > 0 ? (" • ⚠️ ข้าม/ติดสิทธิ์ " + skipped + " ไฟล์") : "");
            resp.put("ok", true);
            resp.put("restored", restored);
            resp.put("skipped_count", skipped);
            resp.put("permission_errors", permErrs);
            resp.put("errors", errs);
            resp.put("message", msg);
            return resp;
        }
        resp.put("ok", false);
        resp.put("message", "ไม่รองรับการเลิกทำสำหรับคำสั่งนี้");
        return resp;
    }

    public JSONObject finalizeOutputToSource() throws Exception {
        return finalizeOutputToSource("", "");
    }

    public JSONObject finalizeOutputToSource(String reqInputDir, String reqOutputDir) throws Exception {
        final String outRootStr;
        final String inRootStr;
        synchronized (stateLock) {
            if (bulkActive) {
                JSONObject r = new JSONObject();
                r.put("ok", false);
                r.put("message", "กำลังดำเนินการลบ/ย้ายไฟล์อื่นอยู่ กรุณารอสักครู่");
                return r;
            }
            String inCand = (reqInputDir != null && !reqInputDir.trim().isEmpty()) ? reqInputDir.trim() : currentInputDir;
            String outCand = (reqOutputDir != null && !reqOutputDir.trim().isEmpty()) ? reqOutputDir.trim() : currentOutputDir;
            if ((outCand == null || outCand.isEmpty()) && inCand != null && !inCand.isEmpty()) {
                outCand = new File(inCand, "_PhotoOrganizer_Output").getAbsolutePath();
            }
            inRootStr = inCand != null ? inCand : "";
            outRootStr = outCand != null ? outCand : "";
        }

        if (outRootStr.isEmpty()) {
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("async", false);
            resp.put("message", "กรุณาเลือกโฟลเดอร์ที่ใช้งานอยู่ก่อนกดเก็บงาน");
            return resp;
        }

        // STRICT SCOPE: operate ONLY on the Current Active Input/Output Folder (never historical folders)
        final List<File> outFiles = new ArrayList<>();
        final LinkedHashSet<String> roots = new LinkedHashSet<>();
        roots.add(outRootStr);
        File activeRoot = new File(outRootStr);
        if (activeRoot.isDirectory()) {
            for (String cat : ALL_CATS) {
                File catDir = new File(activeRoot, cat);
                if (catDir.isDirectory()) {
                    collectAllFilesRecursive(catDir, outFiles);
                }
            }
        }

        // Build lookup from destinationPath -> original path ONLY within active output root
        final Map<String, String> destToOrig = new HashMap<>();
        synchronized (stateLock) {
            for (String cat : ALL_CATS) {
                for (PhotoItem pi : galleryItems.get(cat).values()) {
                    if (pi.destinationPath != null && !pi.destinationPath.isEmpty()
                        && (pi.destinationPath.equals(outRootStr) || pi.destinationPath.startsWith(outRootStr + File.separator))) {
                        destToOrig.put(pi.destinationPath, pi.path);
                    }
                }
            }
            if (!outFiles.isEmpty()) {
                bulkActive = true;
                bulkProcessed = 0;
                bulkTotal = outFiles.size();
                bulkMessage = "กำลังคืนไฟล์กลับต้นทางและล้างสำเนา (0/" + outFiles.size() + ")...";
            }
        }

        if (outFiles.size() <= 25) {
            return executeFinalizeOutput(outFiles, destToOrig, inRootStr, roots);
        }

        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    executeFinalizeOutput(outFiles, destToOrig, inRootStr, roots);
                } catch (Exception e) {
                    bulkDoneMessage = "เกิดข้อผิดพลาดระหว่างคืนไฟล์: " + e.getMessage();
                    bulkDoneId++;
                    bulkActive = false;
                }
            }
        }, "FinalizeOutputWorker");
        t.start();

        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("async", true);
        resp.put("total", outFiles.size());
        resp.put("message", "กำลังคืนไฟล์กลับต้นทาง & ล้างโฟลเดอร์สำเนา " + outFiles.size() + " ไฟล์...");
        return resp;
    }

    private JSONObject executeFinalizeOutput(List<File> outFiles, Map<String, String> destToOrig,
                                             String fallbackInputDir, Set<String> roots) throws Exception {
        int movedBack = 0;
        int redundantDeleted = 0;
        int skippedCount = 0;
        long bytesFreed = 0;
        JSONArray permErrors = new JSONArray();
        JSONArray allErrors = new JSONArray();
        List<String[]> movedPairs = new ArrayList<>();
        try {
            int total = outFiles.size();
            File fallbackDir = (fallbackInputDir != null && !fallbackInputDir.isEmpty()) ? new File(fallbackInputDir) : null;
            for (int i = 0; i < total; i++) {
                File f = outFiles.get(i);
                if (!f.isFile()) continue;
                long sz = f.length();
                String origStr = destToOrig.get(f.getAbsolutePath());
                File origFile = (origStr != null && !origStr.isEmpty()) ? new File(origStr) : null;
                if (origFile == null && fallbackDir != null && fallbackDir.isDirectory()) {
                    origFile = new File(fallbackDir, f.getName());
                }
                if (origFile != null && origFile.isFile()) {
                    // Original still exists in source folder (Copy mode) -> delete redundant copy!
                    if (f.delete()) {
                        redundantDeleted++;
                        bytesFreed += sz;
                    } else {
                        skippedCount++;
                        String pe = "ติดสิทธิ์การเข้าถึง (Permission Error): " + f.getName();
                        permErrors.put(pe);
                        allErrors.put(pe);
                    }
                } else if (origFile != null) {
                    // Original was moved out (Move mode) -> move remaining good photo BACK to original source folder!
                    try {
                        File parent = origFile.getParentFile();
                        if (parent != null && !parent.exists()) parent.mkdirs();
                        moveFile(f, origFile);
                        movedBack++;
                        movedPairs.add(new String[]{origFile.getAbsolutePath(), f.getAbsolutePath()});
                    } catch (SecurityException se) {
                        skippedCount++;
                        String pe = "ติดสิทธิ์การเข้าถึง (Permission Error) (" + f.getName() + "): " + se.getMessage();
                        permErrors.put(pe);
                        allErrors.put(pe);
                    } catch (Exception ex) {
                        skippedCount++;
                        allErrors.put("ย้ายไฟล์กลับไม่สำเร็จ (" + f.getName() + "): " + ex.getMessage());
                    }
                }
                bulkProcessed = i + 1;
                if ((i + 1) % 20 == 0 || i == total - 1) {
                    bulkMessage = "กำลังคืนไฟล์และล้างสำเนา (" + (i + 1) + "/" + total + ")...";
                }
            }

            // Real-time Sync: remove ONLY active folder's items from gallery & cache.db and bump galleryVersion
            List<String> affectedPaths = new ArrayList<>();
            String activeOut = roots.isEmpty() ? "" : roots.iterator().next();
            JSONObject galCounts = new JSONObject();
            synchronized (stateLock) {
                for (String cat : ALL_CATS) {
                    Map<String, PhotoItem> catMap = galleryItems.get(cat);
                    List<String> toRemove = new ArrayList<>();
                    for (Map.Entry<String, PhotoItem> e : catMap.entrySet()) {
                        PhotoItem pi = e.getValue();
                        boolean inActiveOut = (activeOut != null && !activeOut.isEmpty()
                            && pi.destinationPath != null
                            && (pi.destinationPath.equals(activeOut) || pi.destinationPath.startsWith(activeOut + File.separator)));
                        boolean inActiveIn = (fallbackInputDir != null && !fallbackInputDir.isEmpty()
                            && pi.path != null
                            && (pi.path.equals(fallbackInputDir) || pi.path.startsWith(fallbackInputDir + File.separator)));
                        if (inActiveOut || inActiveIn) {
                            toRemove.add(e.getKey());
                            if (pi.path != null) affectedPaths.add(pi.path);
                        }
                    }
                    for (String k : toRemove) {
                        catMap.remove(k);
                        checkedKeys.get(cat).remove(k);
                    }
                    galCounts.put(cat, catMap.size());
                }
                galleryVersion.incrementAndGet();
            }

            try {
                db.markOutputsFinalizedForFolder(fallbackInputDir, activeOut, affectedPaths);
            } catch (Exception ignored) {}

            // Delete empty category/set subfolders inside Active Output root
            for (String rStr : roots) {
                File root = new File(rStr);
                if (!root.isDirectory()) continue;
                for (String cat : ALL_CATS) {
                    deleteEmptyDirsRecursive(new File(root, cat));
                }
                deleteEmptyDirsRecursive(root);
            }

            boolean undoAvailable = false;
            String undoLabel = "";
            if (!movedPairs.isEmpty()) {
                synchronized (stateLock) {
                    lastUndoType = "finalize";
                    lastUndoLabel = "เก็บงานคืนต้นทาง " + movedPairs.size() + " ไฟล์";
                    lastUndoMoves.clear();
                    lastUndoMoves.addAll(movedPairs);
                    lastUndoTrashIds.clear();
                    undoAvailable = true;
                    undoLabel = lastUndoLabel;
                }
            }

            String msg = "เก็บงานเสร็จแล้ว! คืนไฟล์กลับต้นทาง " + movedBack + " ไฟล์ • ลบสำเนาซ้ำซ้อน "
                + redundantDeleted + " ไฟล์ (ประหยัดพื้นที่ " + formatBytes(bytesFreed) + ")"
                + (skippedCount > 0 ? (" • ⚠️ ข้าม/ติดสิทธิ์ " + skippedCount + " ไฟล์") : "");
            bulkDoneMessage = msg;
            bulkDoneId++;
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("async", false);
            resp.put("moved_back", movedBack);
            resp.put("redundant_deleted", redundantDeleted);
            resp.put("skipped_count", skippedCount);
            resp.put("permission_errors", permErrors);
            resp.put("errors", allErrors);
            resp.put("undo_available", undoAvailable);
            resp.put("undo_label", undoLabel);
            resp.put("bytes_freed_fmt", formatBytes(bytesFreed));
            resp.put("gallery_counts", galCounts);
            resp.put("message", msg);
            return resp;
        } finally {
            bulkActive = false;
        }
    }

    private static void collectAllFilesRecursive(File dir, List<File> out) {
        File[] children = dir.listFiles();
        if (children == null) return;
        for (File f : children) {
            if (f.isDirectory()) collectAllFilesRecursive(f, out);
            else if (f.isFile()) out.add(f);
        }
    }

    private static void deleteEmptyDirsRecursive(File dir) {
        if (dir == null || !dir.isDirectory()) return;
        File[] children = dir.listFiles();
        if (children != null) {
            for (File c : children) {
                if (c.isDirectory()) deleteEmptyDirsRecursive(c);
            }
        }
        String[] rem = dir.list();
        if (rem != null && rem.length == 0) {
            dir.delete();
        }
    }

    private JSONObject buildTrashSummaryJson() throws Exception {
        List<CacheDb.TrashRow> rows = db.getActiveTrashRows();
        long now = System.currentTimeMillis();
        long totalBytes = 0;
        Integer minDays = null;
        for (CacheDb.TrashRow r : rows) {
            totalBytes += r.fileSize;
            int days = (int) Math.max(0, Math.ceil((r.expiresAtMs - now) / 86400000.0));
            if (minDays == null || days < minDays) minDays = days;
        }
        JSONObject s = new JSONObject();
        s.put("item_count", rows.size());
        s.put("total_bytes", totalBytes);
        s.put("total_bytes_fmt", formatBytes(totalBytes));
        s.put("min_days_remaining", minDays == null ? JSONObject.NULL : minDays);
        return s;
    }

    public JSONObject getTrashJson() throws Exception {
        List<CacheDb.TrashRow> rows = db.getActiveTrashRows();
        long now = System.currentTimeMillis();
        JSONArray arr = new JSONArray();
        for (CacheDb.TrashRow r : rows) {
            int days = (int) Math.max(0, Math.ceil((r.expiresAtMs - now) / 86400000.0));
            JSONObject o = new JSONObject();
            o.put("trash_id", r.trashId);
            o.put("filename", r.originalFilename);
            o.put("original_path", r.originalPath);
            o.put("trash_path", r.trashPath);
            o.put("category", r.category);
            o.put("file_size_fmt", formatBytes(r.fileSize));
            o.put("trashed_at", r.trashedAt);
            o.put("days_remaining", days);
            arr.put(o);
        }
        JSONObject out = new JSONObject();
        out.put("summary", buildTrashSummaryJson());
        out.put("items", arr);
        return out;
    }

    public int purgeExpiredTrash() {
        List<CacheDb.TrashRow> rows = db.getActiveTrashRows();
        long now = System.currentTimeMillis();
        int purged = 0;
        for (CacheDb.TrashRow r : rows) {
            if (now >= r.expiresAtMs) {
                File f = new File(r.trashPath);
                if (f.isFile()) {
                    File comp = findLivePhotoCompanion(f);
                    f.delete();
                    if (comp != null && comp.isFile()) comp.delete();
                }
                db.updateTrashStatus(r.trashId, "purged");
                purged++;
            }
        }
        return purged;
    }

    public JSONObject restoreTrash(JSONArray ids) throws Exception {
        int ok = 0;
        int cloudRestored = 0;
        for (int i = 0; i < ids.length(); i++) {
            long id = ids.optLong(i, -1);
            CacheDb.TrashRow r = db.getTrashRowById(id);
            if (r == null) continue;
            File tf = new File(r.trashPath);
            if (!tf.isFile()) {
                db.updateTrashStatus(id, "purged");
                continue;
            }
            File orig = new File(r.originalPath);
            try {
                File comp = findLivePhotoCompanion(tf);
                File dest = safeMoveForRestore(tf, orig.getParentFile(), orig.getName());
                if (comp != null && comp.isFile()) {
                    try {
                        File compRestore = withSameStemExtension(dest, comp);
                        safeMoveForRestore(comp, compRestore.getParentFile(), compRestore.getName());
                    } catch (Exception ignored) {}
                }
                db.updateTrashStatus(id, "restored");
                ok++;
                if (cloudManager != null) {
                    JSONObject cres = cloudManager.restoreCloudFile(r.originalPath, dest.getAbsolutePath());
                    if (cres != null && cres.optBoolean("ok")) {
                        cloudRestored++;
                    }
                }
            } catch (Exception ignored) {}
        }
        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("succeeded", ok);
        resp.put("cloud_restored", cloudRestored);
        resp.put("message", "กู้คืนสำเร็จ " + ok + " ไฟล์" + (cloudRestored > 0 ? (" • ☁️ กู้คืนบนคลาวด์ " + cloudRestored + " ไฟล์") : ""));
        return resp;
    }

    public JSONObject emptyTrash() throws Exception {
        final List<CacheDb.TrashRow> rows = db.getActiveTrashRows();
        if (rows.size() <= 25) {
            return executeEmptyTrash(rows);
        }
        synchronized (stateLock) {
            if (bulkActive) {
                JSONObject r = new JSONObject();
                r.put("ok", false);
                r.put("message", "กำลังดำเนินการลบไฟล์อื่นอยู่ กรุณารอสักครู่");
                return r;
            }
            bulkActive = true;
            bulkProcessed = 0;
            bulkTotal = rows.size();
            bulkMessage = "กำลังล้างถังขยะ (0/" + rows.size() + ")...";
        }
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    executeEmptyTrash(rows);
                } catch (Exception e) {
                    bulkDoneMessage = "ล้างถังขยะไม่สำเร็จ: " + e.getMessage();
                    bulkDoneId++;
                    bulkActive = false;
                }
            }
        }, "EmptyTrashWorker");
        t.start();
        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("async", true);
        resp.put("total", rows.size());
        resp.put("message", "กำลังล้างถังขยะ " + rows.size() + " ไฟล์ในเบื้องหลัง...");
        return resp;
    }

    private JSONObject executeEmptyTrash(List<CacheDb.TrashRow> rows) throws Exception {
        int ok = 0;
        long bytes = 0;
        List<Long> batchIds = new ArrayList<>(64);
        try {
            int total = rows.size();
            for (int i = 0; i < total; i++) {
                CacheDb.TrashRow r = rows.get(i);
                File f = new File(r.trashPath);
                if (f.isFile()) {
                    File comp = findLivePhotoCompanion(f);
                    bytes += f.length();
                    f.delete();
                    if (comp != null && comp.isFile()) {
                        bytes += comp.length();
                        comp.delete();
                    }
                }
                batchIds.add(r.trashId);
                ok++;
                bulkProcessed = i + 1;
                if (batchIds.size() >= 50 || i == total - 1) {
                    db.updateTrashStatusBatch(batchIds, "purged");
                    batchIds.clear();
                    bulkMessage = "กำลังล้างถังขยะ (" + (i + 1) + "/" + total + ")...";
                }
            }
            String msg = "ล้างถังขยะแล้ว " + ok + " ไฟล์ (" + formatBytes(bytes) + ")";
            bulkDoneMessage = msg;
            bulkDoneId++;
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("async", false);
            resp.put("succeeded", ok);
            resp.put("bytes_fmt", formatBytes(bytes));
            resp.put("message", msg);
            return resp;
        } finally {
            bulkActive = false;
        }
    }

    public JSONObject getHistoryJson(String query) throws Exception {
        List<CacheDb.SessionInfo> sessions = db.listScanSessions(query, 50);
        JSONArray arr = new JSONArray();
        for (CacheDb.SessionInfo s : sessions) {
            JSONObject o = new JSONObject();
            o.put("session_id", s.sessionId);
            o.put("timestamp", s.timestamp);
            o.put("input_folder", s.inputFolder);
            o.put("output_folder", s.outputFolder);
            o.put("tasks_run", s.tasksRun);
            o.put("mode", s.mode);
            o.put("total_files", s.totalFiles);
            o.put("best_count", s.bestCount);
            o.put("set_count", s.setCount);
            o.put("duplicate_count", s.duplicateCount);
            o.put("blurry_count", s.blurryCount);
            o.put("status", s.status);
            arr.put(o);
        }
        JSONObject out = new JSONObject();
        out.put("sessions", arr);
        out.put("files", new JSONArray());
        return out;
    }

    public JSONObject deleteHistorySessionJson(long sessionId, boolean clearAll) throws Exception {
        int deleted;
        String msg;
        if (clearAll) {
            deleted = db.clearAllScanSessions();
            msg = "ล้างประวัติการสแกนทั้งหมดแล้ว (" + deleted + " รายการ)";
        } else {
            deleted = db.deleteScanSession(sessionId);
            msg = deleted > 0 ? ("ลบประวัติ #" + sessionId + " แล้ว") : "ไม่พบประวัติที่ต้องการลบ";
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("deleted", deleted);
        out.put("message", msg);
        return out;
    }

    public JSONObject loadSessionIntoWorkspace(long sessionId) throws Exception {
        JSONObject resp = new JSONObject();
        synchronized (stateLock) {
            if ("running".equals(runState) || "paused".equals(runState)) {
                resp.put("ok", false);
                resp.put("message", "กรุณาหยุดการสแกนปัจจุบันก่อนโหลดประวัติ");
                return resp;
            }
            List<CacheDb.SessionInfo> all = db.listScanSessions("", 200);
            CacheDb.SessionInfo sess = null;
            for (CacheDb.SessionInfo s : all) {
                if (s.sessionId == sessionId) { sess = s; break; }
            }
            if (sess == null) {
                resp.put("ok", false);
                resp.put("message", "ไม่พบประวัติรอบที่ #" + sessionId);
                return resp;
            }
            List<CacheDb.SessionFileRow> rows = db.getSessionFiles(sessionId);
            List<CacheDb.CachedPhoto> cachedRows = db.queryCachedPhotosForDir(sess.inputFolder);
            Map<String, CacheDb.CachedPhoto> cachedByPath = new HashMap<>();
            for (CacheDb.CachedPhoto cp : cachedRows) {
                if (cp != null && cp.filePath != null) cachedByPath.put(cp.filePath, cp);
            }
            for (String cat : ALL_CATS) {
                galleryItems.get(cat).clear();
                checkedKeys.get(cat).clear();
            }
            recentSortedLog.clear();
            int loaded = 0;
            if (!rows.isEmpty()) {
                for (CacheDb.SessionFileRow r : rows) {
                    if (!galleryItems.containsKey(r.category)) continue;
                    File orig = new File(r.originalPath);
                    File dest = (r.destinationPath != null && !r.destinationPath.isEmpty()) ? new File(r.destinationPath) : null;
                    File active = (dest != null && dest.isFile()) ? dest : (orig.isFile() ? orig : null);
                    if (active == null) continue;
                    PhotoItem it = new PhotoItem();
                    it.path = r.originalPath;
                    it.filename = r.originalFilename;
                    it.destinationPath = r.destinationPath;
                    it.category = r.category;
                    it.sharpness = r.blurScore;
                    it.setId = r.setGroupId;
                    it.fileSize = active.length();
                    it.mtimeMs = active.lastModified();
                    it.capturedMs = active.lastModified();
                    CacheDb.CachedPhoto cp = cachedByPath.get(it.path);
                    if (cp != null) {
                        it.capturedMs = cp.capturedMs > 0 ? cp.capturedMs : it.mtimeMs;
                        it.width = cp.width;
                        it.height = cp.height;
                        it.blurType = (cp.blurType != null && !cp.blurType.isEmpty()) ? cp.blurType : "sharp";
                        it.sharpness = cp.sharpness > 0 ? cp.sharpness : it.sharpness;
                        it.dupGroupId = cp.dupGroupId;
                        it.duplicateOf = cp.duplicateOf != null ? cp.duplicateOf : "";
                        if (it.setId == null) it.setId = cp.setId;
                        it.setRank = cp.setRank;
                        it.gpsLat = cp.gpsLat;
                        it.gpsLon = cp.gpsLon;
                        it.locationName = cp.locationName != null ? cp.locationName : "";
                        it.facesDetected = cp.facesDetected;
                        it.personLabels = cp.personLabels != null ? cp.personLabels : "";
                    }
                    if (CAT_BEST.equals(it.category) && isLikelyScreenshotByMetadata(active, it.width, it.height)) {
                        continue;
                    }
                    galleryItems.get(r.category).put(it.path, it);
                    if (CAT_BLUR.equals(r.category) || CAT_DUP.equals(r.category)) {
                        checkedKeys.get(r.category).add(it.path);
                    }
                    loaded++;
                }
            }
            if (loaded == 0 && !cachedRows.isEmpty()) {
                for (CacheDb.CachedPhoto cp : cachedRows) {
                    if (cp == null || !galleryItems.containsKey(cp.category)) continue;
                    File orig = new File(cp.filePath);
                    File dest = (cp.destinationPath != null && !cp.destinationPath.isEmpty()) ? new File(cp.destinationPath) : null;
                    File active = (dest != null && dest.isFile()) ? dest : (orig.isFile() ? orig : null);
                    if (active == null) continue;
                    if (CAT_BEST.equals(cp.category) && isLikelyScreenshotByMetadata(active, cp.width, cp.height)) {
                        continue;
                    }
                    PhotoItem it = new PhotoItem();
                    it.path = cp.filePath;
                    it.filename = orig.getName();
                    it.destinationPath = cp.destinationPath != null ? cp.destinationPath : "";
                    it.category = cp.category;
                    it.sharpness = cp.sharpness;
                    it.blurType = (cp.blurType != null && !cp.blurType.isEmpty()) ? cp.blurType : "sharp";
                    it.dupGroupId = cp.dupGroupId;
                    it.duplicateOf = cp.duplicateOf != null ? cp.duplicateOf : "";
                    it.setId = cp.setId;
                    it.setRank = cp.setRank;
                    it.width = cp.width;
                    it.height = cp.height;
                    it.fileSize = active.length();
                    it.mtimeMs = active.lastModified();
                    it.capturedMs = cp.capturedMs > 0 ? cp.capturedMs : it.mtimeMs;
                    it.gpsLat = cp.gpsLat;
                    it.gpsLon = cp.gpsLon;
                    it.locationName = cp.locationName != null ? cp.locationName : "";
                    it.facesDetected = cp.facesDetected;
                    it.personLabels = cp.personLabels != null ? cp.personLabels : "";
                    galleryItems.get(cp.category).put(it.path, it);
                    if (CAT_BLUR.equals(cp.category) || CAT_DUP.equals(cp.category)) {
                        checkedKeys.get(cp.category).add(it.path);
                    }
                    loaded++;
                }
            }
            currentInputDir = sess.inputFolder;
            currentOutputDir = (sess.outputFolder != null && !sess.outputFolder.isEmpty()) ? sess.outputFolder : defaultOutputDir();
            cntBlur = galleryItems.get(CAT_BLUR).size();
            cntDup = galleryItems.get(CAT_DUP).size();
            cntSet = galleryItems.get(CAT_SET).size();
            cntBest = galleryItems.get(CAT_BEST).size();
            if (loaded > 0 && sess.totalFiles <= 0) {
                db.updateScanSession(sess.sessionId, "Completed", loaded, cntBest, cntSet, cntDup, cntBlur);
            }
            galleryVersion.incrementAndGet();
            syncVersion.incrementAndGet();
            progress = ("Completed".equals(sess.status) || loaded > 0) ? 1.0 : 0.0;
            lastError = "";
            String fname = new File(sess.inputFolder).getName();
            statusMessage = "Loaded session #" + sess.sessionId + " (" + fname + "): " + loaded + " photos";

            JSONObject counts = new JSONObject();
            counts.put("best", cntBest);
            counts.put("set", cntSet);
            counts.put("dup", cntDup);
            counts.put("blurry", cntBlur);

            resp.put("ok", true);
            resp.put("session_id", sess.sessionId);
            resp.put("input_folder", sess.inputFolder);
            resp.put("output_folder", currentOutputDir);
            resp.put("loaded_count", loaded);
            resp.put("counts", counts);
            resp.put("message", statusMessage);
            return resp;
        }
    }

    // ------------------------------------------------------------------
    // Fast Orientation-Aware JPEG Thumbnails
    // ------------------------------------------------------------------
    public byte[] getThumbnailBytes(String path, int size) {
        if (path == null || path.isEmpty()) return null;
        File f = new File(path);
        if (!f.isFile()) return null;
        int clamped = Math.max(80, Math.min(1400, size));
        String key = f.getAbsolutePath() + "|" + f.lastModified() + "|" + clamped;
        synchronized (thumbCache) {
            byte[] cached = thumbCache.get(key);
            if (cached != null) return cached;
        }
        Bitmap bmp = decodeSampled(f.getAbsolutePath(), clamped);
        if (bmp == null) return null;
        Bitmap rotated = bmp;
        try {
            int rot = readExifRotationDegrees(f.getAbsolutePath());
            if (rot != 0) {
                Matrix m = new Matrix();
                m.postRotate(rot);
                rotated = Bitmap.createBitmap(bmp, 0, 0, bmp.getWidth(), bmp.getHeight(), m, true);
            }
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            rotated.compress(Bitmap.CompressFormat.JPEG, 82, baos);
            byte[] data = baos.toByteArray();
            synchronized (thumbCache) {
                thumbCache.put(key, data);
            }
            return data;
        } catch (Exception e) {
            return null;
        } finally {
            if (rotated != bmp) rotated.recycle();
            bmp.recycle();
        }
    }

    private static int readExifRotationDegrees(String path) {
        try {
            ExifInterface exif = new ExifInterface(path);
            int ori = exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL);
            if (ori == ExifInterface.ORIENTATION_ROTATE_90) return 90;
            if (ori == ExifInterface.ORIENTATION_ROTATE_180) return 180;
            if (ori == ExifInterface.ORIENTATION_ROTATE_270) return 270;
        } catch (Exception ignored) {}
        return 0;
    }

    // ------------------------------------------------------------------
    // File Helpers
    // ------------------------------------------------------------------
    private static File findLivePhotoCompanion(File imageFile) {
        if (imageFile == null) return null;
        String name = imageFile.getName();
        if (name.startsWith(".")) return null;
        int dot = name.lastIndexOf('.');
        if (dot <= 0) return null;
        String ext = name.substring(dot).toLowerCase(Locale.US);
        if (!SUPPORTED_EXT.contains(ext)) return null;
        File parent = imageFile.getParentFile();
        if (parent == null || !parent.isDirectory()) return null;
        String stem = name.substring(0, dot);
        String stemLower = stem.toLowerCase(Locale.US);
        File candUpper = new File(parent, stem + ".MOV");
        if (candUpper.isFile()) return candUpper;
        File candLower = new File(parent, stem + ".mov");
        if (candLower.isFile()) return candLower;
        File[] children = parent.listFiles();
        if (children != null) {
            for (File child : children) {
                if (!child.isFile()) continue;
                String cn = child.getName();
                int cdot = cn.lastIndexOf('.');
                if (cdot <= 0) continue;
                if (".mov".equals(cn.substring(cdot).toLowerCase(Locale.US))
                    && stemLower.equals(cn.substring(0, cdot).toLowerCase(Locale.US))) {
                    return child;
                }
            }
        }
        return null;
    }

    private static File withSameStemExtension(File targetFile, File companionFile) {
        String targetName = targetFile.getName();
        int tDot = targetName.lastIndexOf('.');
        String stem = (tDot > 0) ? targetName.substring(0, tDot) : targetName;
        String compName = companionFile.getName();
        int cDot = compName.lastIndexOf('.');
        String compExt = (cDot >= 0) ? compName.substring(cDot) : ".MOV";
        return new File(targetFile.getParentFile(), stem + compExt);
    }

    private static File uniqueFile(File dir, String filename) {
        if (!dir.exists()) dir.mkdirs();
        File cand = new File(dir, filename);
        if (!cand.exists()) return cand;
        int dot = filename.lastIndexOf('.');
        String stem = dot > 0 ? filename.substring(0, dot) : filename;
        String ext = dot > 0 ? filename.substring(dot) : "";
        int i = 1;
        while (true) {
            cand = new File(dir, stem + "_" + i + ext);
            if (!cand.exists()) return cand;
            i++;
        }
    }

    private static void copyFile(File src, File dst) throws IOException {
        if (dst.getParentFile() != null && !dst.getParentFile().exists()) dst.getParentFile().mkdirs();
        try (FileInputStream in = new FileInputStream(src); FileOutputStream out = new FileOutputStream(dst)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        }
        dst.setLastModified(src.lastModified());
    }

    private static File uniqueRestoreFile(File dir, String name) {
        if (dir != null && !dir.exists()) dir.mkdirs();
        File candidate = new File(dir, name);
        if (!candidate.exists()) return candidate;
        int dot = name.lastIndexOf('.');
        String stem = (dot > 0) ? name.substring(0, dot) : name;
        String ext = (dot > 0) ? name.substring(dot) : "";
        candidate = new File(dir, stem + "_restored" + ext);
        if (!candidate.exists()) return candidate;
        int idx = 2;
        while (true) {
            candidate = new File(dir, stem + "_restored_" + idx + ext);
            if (!candidate.exists()) return candidate;
            idx++;
        }
    }

    private static File safeMoveForRestore(File src, File targetDir, String targetName) throws IOException {
        if (targetDir != null && !targetDir.exists()) targetDir.mkdirs();
        File dst = uniqueRestoreFile(targetDir, targetName);
        long srcLen = src.length();
        if (!dst.exists() && src.renameTo(dst)) {
            return dst;
        }
        // Re-check collision before copy fallback
        if (dst.exists()) {
            dst = uniqueRestoreFile(targetDir, targetName);
        }
        try {
            copyFile(src, dst);
            if (!dst.isFile() || dst.length() != srcLen) {
                throw new IOException("Restore verification failed (size mismatch): " + dst.getAbsolutePath());
            }
            if (srcLen > 0) {
                String srcSha = computeFileSha256(src.getAbsolutePath());
                String dstSha = computeFileSha256(dst.getAbsolutePath());
                if (srcSha.isEmpty() || !srcSha.equals(dstSha)) {
                    throw new IOException("Restore verification failed (SHA-256 mismatch): " + dst.getAbsolutePath());
                }
            }
        } catch (IOException ex) {
            if (dst.exists()) {
                dst.delete();
            }
            throw ex;
        }
        if (!src.delete()) {
            throw new IOException("Cannot remove source after verified copy: " + src.getAbsolutePath());
        }
        return dst;
    }

    private static void moveFile(File src, File dst) throws IOException {
        if (dst.getParentFile() != null && !dst.getParentFile().exists()) dst.getParentFile().mkdirs();
        if (src.renameTo(dst)) return;
        long srcLen = src.length();
        copyFile(src, dst);
        if (!dst.isFile() || dst.length() != srcLen) {
            if (dst.exists()) dst.delete();
            throw new IOException("Move verification failed (size mismatch): " + dst.getAbsolutePath());
        }
        if (!src.delete()) {
            throw new IOException("Cannot remove source after copy: " + src.getAbsolutePath());
        }
    }

    private static String joinStrings(List<String> parts, String sep) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < parts.size(); i++) {
            if (i > 0) sb.append(sep);
            sb.append(parts.get(i));
        }
        return sb.toString();
    }

    // ------------------------------------------------------------------
    // Cross-Folder AI Secretary Search, Collections Overview & Refresh Index
    // ------------------------------------------------------------------
    private static final String[][] TH_EN_LOCATION_PAIRS = new String[][]{
        {"กรุงเทพ", "bangkok"}, {"กทม", "bangkok"}, {"bkk", "bangkok"},
        {"เชียงใหม่", "chiang mai"}, {"เชียงราย", "chiang rai"},
        {"ภูเก็ต", "phuket"}, {"พัทยา", "pattaya"}, {"ชลบุรี", "chonburi"},
        {"บางแสน", "bang saen"}, {"หัวหิน", "hua hin"}, {"กระบี่", "krabi"},
        {"สมุย", "samui"}, {"เขาใหญ่", "khao yai"}, {"นครราชสีมา", "nakhon ratchasima"},
        {"โคราช", "nakhon ratchasima"}, {"อยุธยา", "ayutthaya"}, {"ขอนแก่น", "khon kaen"},
        {"อุดรธานี", "udon thani"}, {"หาดใหญ่", "hat yai"}, {"สงขลา", "songkhla"},
        {"นนทบุรี", "nonthaburi"}, {"ปทุมธานี", "pathum thani"}, {"สมุทรปราการ", "samut prakan"},
        {"บางปู", "bang pu"}, {"สุวรรณภูมิ", "suvarnabhumi"}, {"ดอนเมือง", "don mueang"},
        {"สยาม", "siam"}, {"เซ็นทรัลเวิลด์", "centralworld"}, {"จตุจักร", "chatuchak"},
        {"ทะเล", "beach"}, {"ชายหาด", "beach"}, {"ภูเขา", "mountain"}, {"ดอย", "mountain"},
        {"วัด", "temple"}, {"คาเฟ่", "cafe"}, {"ญี่ปุ่น", "japan"}, {"โตเกียว", "tokyo"},
        {"โอซาก้า", "osaka"}, {"เกียวโต", "kyoto"}, {"เกาหลี", "korea"}, {"โซล", "seoul"},
        {"สิงคโปร์", "singapore"}, {"ลอนดอน", "london"}, {"ปารีส", "paris"},
        {"สหรัฐอเมริกา", "united states"}, {"สหรัฐ", "united states"}, {"อเมริกา", "united states"},
        {"usa", "united states"}, {"u.s.a.", "united states"}, {"america", "united states"},
        {"แคลิฟอร์เนีย", "california"}, {"เนวาดา", "nevada"}, {"ยูทาห์", "utah"},
        {"เท็กซัส", "texas"}, {"แอริโซนา", "arizona"}, {"นิวยอร์ก", "new york"},
        {"ฟลอริดา", "florida"}, {"โอเรกอน", "oregon"}, {"วอชิงตัน", "washington"},
        {"โคโลราโด", "colorado"}, {"อลาสก้า", "alaska"}, {"ฮาวาย", "hawaii"},
        {"ลอสแอนเจลิส", "los angeles"}, {"ซานฟรานซิสโก", "san francisco"},
        {"ซานดิเอโก", "san diego"}, {"ลาสเวกัส", "las vegas"},
        {"ซอลต์เลกซิตี", "salt lake city"}, {"ไซออน", "zion"},
        {"ไบรซ์แคนยอน", "bryce canyon"}, {"แกรนด์แคนยอน", "grand canyon"},
        {"ฮิวสตัน", "houston"}, {"ดัลลาส", "dallas"}, {"ออสติน", "austin"},
        {"ซานอันโตนิโอ", "san antonio"}, {"ซีแอตเทิล", "seattle"},
        {"ไมอามี", "miami"}, {"โยเซมิตี", "yosemite"}
    };

    private static final Map<String, String> GEOCODE_MEM_CACHE =
        Collections.synchronizedMap(new LinkedHashMap<String, String>(256, 0.75f, true) {
            @Override
            protected boolean removeEldestEntry(Map.Entry<String, String> eldest) {
                return size() > 512;
            }
        });

    private static final class RegionBox {
        final String key;
        final String labelEn;
        final String labelTh;
        final double[][] boxes; // {minLat, maxLat, minLon, maxLon}
        final String[] aliases;
        final double area;

        RegionBox(String key, String labelEn, String labelTh, double[][] boxes, String... aliases) {
            this.key = key;
            this.labelEn = labelEn;
            this.labelTh = labelTh;
            this.boxes = boxes;
            this.aliases = aliases;
            double sum = 0.0;
            for (double[] b : boxes) {
                sum += Math.abs(b[1] - b[0]) * Math.abs(b[3] - b[2]);
            }
            this.area = sum;
        }

        boolean contains(double lat, double lon) {
            for (double[] b : boxes) {
                if (lat >= b[0] && lat <= b[1] && lon >= b[2] && lon <= b[3]) return true;
            }
            return false;
        }
    }

    private static final RegionBox[] OFFLINE_REGION_BOXES = new RegionBox[]{
        new RegionBox("los angeles", "Los Angeles, California, United States", "ลอสแอนเจลิส, แคลิฟอร์เนีย, สหรัฐอเมริกา",
            new double[][]{{33.70, 34.35, -118.67, -118.15}}, "ลอสแอนเจลิส", "los angeles", "hollywood", "santa monica"),
        new RegionBox("san francisco", "San Francisco, California, United States", "ซานฟรานซิสโก, แคลิฟอร์เนีย, สหรัฐอเมริกา",
            new double[][]{{37.65, 37.85, -122.52, -122.34}}, "ซานฟรานซิสโก", "san francisco"),
        new RegionBox("san diego", "San Diego, California, United States", "ซานดิเอโก, แคลิฟอร์เนีย, สหรัฐอเมริกา",
            new double[][]{{32.53, 33.12, -117.31, -116.90}}, "ซานดิเอโก", "san diego"),
        new RegionBox("yosemite", "Yosemite, California, United States", "โยเซมิตี, แคลิฟอร์เนีย, สหรัฐอเมริกา",
            new double[][]{{37.49, 38.19, -119.89, -119.19}}, "โยเซมิตี", "yosemite", "yosemite national park"),
        new RegionBox("las vegas", "Las Vegas, Nevada, United States", "ลาสเวกัส, เนวาดา, สหรัฐอเมริกา",
            new double[][]{{35.95, 36.38, -115.38, -114.95}}, "ลาสเวกัส", "las vegas", "vegas"),
        new RegionBox("salt lake city", "Salt Lake City, Utah, United States", "ซอลต์เลกซิตี, ยูทาห์, สหรัฐอเมริกา",
            new double[][]{{40.50, 40.90, -112.15, -111.70}}, "ซอลต์เลกซิตี", "salt lake city"),
        new RegionBox("zion", "Zion National Park, Utah, United States", "ไซออน, ยูทาห์, สหรัฐอเมริกา",
            new double[][]{{37.14, 37.51, -113.22, -112.82}}, "ไซออน", "zion", "zion national park"),
        new RegionBox("bryce canyon", "Bryce Canyon, Utah, United States", "ไบรซ์แคนยอน, ยูทาห์, สหรัฐอเมริกา",
            new double[][]{{37.43, 37.72, -112.32, -112.06}}, "ไบรซ์แคนยอน", "bryce canyon"),
        new RegionBox("grand canyon", "Grand Canyon, Arizona, United States", "แกรนด์แคนยอน, แอริโซนา, สหรัฐอเมริกา",
            new double[][]{{35.95, 36.45, -112.50, -111.75}}, "แกรนด์แคนยอน", "grand canyon"),
        new RegionBox("phoenix", "Phoenix, Arizona, United States", "ฟีนิกซ์, แอริโซนา, สหรัฐอเมริกา",
            new double[][]{{33.25, 33.80, -112.35, -111.75}}, "ฟีนิกซ์", "phoenix"),
        new RegionBox("houston", "Houston, Texas, United States", "ฮิวสตัน, เท็กซัส, สหรัฐอเมริกา",
            new double[][]{{29.52, 30.11, -95.79, -95.01}}, "ฮิวสตัน", "houston"),
        new RegionBox("dallas", "Dallas, Texas, United States", "ดัลลาส, เท็กซัส, สหรัฐอเมริกา",
            new double[][]{{32.61, 33.02, -97.00, -96.46}}, "ดัลลาส", "dallas"),
        new RegionBox("austin", "Austin, Texas, United States", "ออสติน, เท็กซัส, สหรัฐอเมริกา",
            new double[][]{{30.09, 30.52, -97.94, -97.56}}, "ออสติน", "austin"),
        new RegionBox("san antonio", "San Antonio, Texas, United States", "ซานอันโตนิโอ, เท็กซัส, สหรัฐอเมริกา",
            new double[][]{{29.22, 29.70, -98.76, -98.29}}, "ซานอันโตนิโอ", "san antonio"),
        new RegionBox("new york city", "New York, United States", "นิวยอร์ก, สหรัฐอเมริกา",
            new double[][]{{40.48, 40.92, -74.26, -73.70}}, "nyc", "manhattan", "new york city"),
        new RegionBox("seattle", "Seattle, Washington, United States", "ซีแอตเทิล, วอชิงตัน, สหรัฐอเมริกา",
            new double[][]{{47.48, 47.74, -122.44, -122.22}}, "ซีแอตเทิล", "seattle"),
        new RegionBox("miami", "Miami, Florida, United States", "ไมอามี, ฟลอริดา, สหรัฐอเมริกา",
            new double[][]{{25.60, 25.95, -80.42, -80.11}}, "ไมอามี", "miami"),
        new RegionBox("california", "California, United States", "แคลิฟอร์เนีย, สหรัฐอเมริกา",
            new double[][]{{35.20, 42.05, -124.50, -115.50}, {32.50, 35.50, -121.00, -114.10}}, "แคลิฟอร์เนีย", "california"),
        new RegionBox("nevada", "Nevada, United States", "เนวาดา, สหรัฐอเมริกา",
            new double[][]{{35.00, 42.00, -120.00, -114.00}}, "เนวาดา", "nevada"),
        new RegionBox("utah", "Utah, United States", "ยูทาห์, สหรัฐอเมริกา",
            new double[][]{{37.00, 42.00, -114.05, -109.04}}, "ยูทาห์", "utah"),
        new RegionBox("texas", "Texas, United States", "เท็กซัส, สหรัฐอเมริกา",
            new double[][]{{25.80, 36.50, -106.65, -93.50}}, "เท็กซัส", "texas"),
        new RegionBox("arizona", "Arizona, United States", "แอริโซนา, สหรัฐอเมริกา",
            new double[][]{{31.33, 37.00, -114.82, -109.04}}, "แอริโซนา", "arizona"),
        new RegionBox("new york", "New York, United States", "นิวยอร์ก, สหรัฐอเมริกา",
            new double[][]{{40.47, 45.02, -79.77, -71.85}}, "นิวยอร์ก", "new york"),
        new RegionBox("florida", "Florida, United States", "ฟลอริดา, สหรัฐอเมริกา",
            new double[][]{{24.40, 31.00, -87.64, -80.00}}, "ฟลอริดา", "florida"),
        new RegionBox("oregon", "Oregon, United States", "โอเรกอน, สหรัฐอเมริกา",
            new double[][]{{41.99, 46.30, -124.60, -116.46}}, "โอเรกอน", "oregon"),
        new RegionBox("washington", "Washington, United States", "วอชิงตัน, สหรัฐอเมริกา",
            new double[][]{{45.54, 49.01, -124.85, -116.91}}, "วอชิงตัน", "washington"),
        new RegionBox("colorado", "Colorado, United States", "โคโลราโด, สหรัฐอเมริกา",
            new double[][]{{36.99, 41.00, -109.06, -102.04}}, "โคโลราโด", "colorado"),
        new RegionBox("alaska", "Alaska, United States", "อลาสก้า, สหรัฐอเมริกา",
            new double[][]{{51.00, 71.50, -179.50, -129.90}}, "อลาสก้า", "alaska"),
        new RegionBox("hawaii", "Hawaii, United States", "ฮาวาย, สหรัฐอเมริกา",
            new double[][]{{18.80, 22.40, -160.50, -154.70}}, "ฮาวาย", "hawaii"),
        new RegionBox("united states", "United States", "สหรัฐอเมริกา",
            new double[][]{{24.30, 49.50, -125.00, -66.50}, {51.00, 71.50, -179.50, -129.90}, {18.80, 22.40, -160.50, -154.70}},
            "united states", "united states of america", "usa", "u.s.a.", "u.s.", "america", "สหรัฐอเมริกา", "สหรัฐ", "อเมริกา"),
        new RegionBox("centralworld", "CentralWorld, Bangkok, Thailand", "เซ็นทรัลเวิลด์, กรุงเทพ",
            new double[][]{{13.7446, 13.7486, 100.5373, 100.5413}}, "centralworld", "ctw", "เซ็นทรัลเวิลด์"),
        new RegionBox("siam paragon", "Siam Paragon, Bangkok, Thailand", "สยามพารากอน, กรุงเทพ",
            new double[][]{{13.7441, 13.7481, 100.5327, 100.5367}}, "siam paragon", "paragon", "สยามพารากอน", "พารากอน"),
        new RegionBox("bangpu", "Bangpu, Samut Prakan, Thailand", "บางปู, สมุทรปราการ",
            new double[][]{{13.4989, 13.5349, 100.6364, 100.6724}}, "bangpu", "bangpoo", "bamgpoo", "บางปู"),
        new RegionBox("bangkok", "Bangkok, Thailand", "กรุงเทพมหานคร, ไทย",
            new double[][]{{13.40, 14.10, 100.15, 100.95}}, "bangkok", "bkk", "กรุงเทพ", "กทม", "krung thep"),
        new RegionBox("chiang mai", "Chiang Mai, Thailand", "เชียงใหม่, ไทย",
            new double[][]{{18.30, 19.30, 98.40, 99.45}}, "chiang mai", "เชียงใหม่"),
        new RegionBox("phuket", "Phuket, Thailand", "ภูเก็ต, ไทย",
            new double[][]{{7.70, 8.22, 98.25, 98.48}}, "phuket", "ภูเก็ต"),
        new RegionBox("hokkaido", "Hokkaido, Japan", "ฮอกไกโด, ญี่ปุ่น",
            new double[][]{{41.35, 45.55, 139.30, 145.85}}, "hokkaido", "sapporo", "ฮอกไกโด", "ซัปโปโร"),
        new RegionBox("japan", "Japan", "ญี่ปุ่น",
            new double[][]{{24.00, 45.60, 122.90, 146.00}}, "japan", "tokyo", "osaka", "kyoto", "ญี่ปุ่น", "โตเกียว")
    };

    private static boolean termMatchesQuery(String qLow, String term) {
        if (qLow == null || term == null) return false;
        String kn = term.trim().toLowerCase(Locale.US);
        if (kn.isEmpty()) return false;
        boolean ascii = true;
        for (int i = 0; i < kn.length(); i++) {
            if (kn.charAt(i) > 127) { ascii = false; break; }
        }
        if (ascii && kn.matches("[a-z0-9\\s.\\-]+")) {
            return Pattern.compile("(?<!\\w)" + Pattern.quote(kn) + "(?!\\w)").matcher(qLow).find();
        }
        return qLow.contains(kn) || qLow.replace(" ", "").equals(kn.replace(" ", ""));
    }

    private static List<RegionBox> matchRegionsForQuery(String query) {
        String qLow = query == null ? "" : query.trim().toLowerCase(Locale.US);
        if (qLow.isEmpty()) return new ArrayList<>();
        boolean hasUsWord = Pattern.compile("(?<!\\w)u\\.?s\\.?(?!\\w)").matcher(qLow).find();
        List<RegionBox> hits = new ArrayList<>();
        for (RegionBox rb : OFFLINE_REGION_BOXES) {
            boolean matched = termMatchesQuery(qLow, rb.key) || (hasUsWord && "united states".equals(rb.key));
            if (!matched) {
                for (String al : rb.aliases) {
                    if (termMatchesQuery(qLow, al)) {
                        matched = true;
                        break;
                    }
                }
            }
            if (matched) hits.add(rb);
        }
        if (hits.size() > 1) {
            Collections.sort(hits, (a, b) -> {
                int c = Double.compare(a.area, b.area);
                return c != 0 ? c : Integer.compare(b.key.length(), a.key.length());
            });
            List<RegionBox> narrow = new ArrayList<>();
            narrow.add(hits.get(0));
            return narrow;
        }
        return hits;
    }

    private static final class OfflinePoi {
        final double lat, lon, radiusKm;
        final String en, th, local;
        OfflinePoi(double lat, double lon, double radiusKm, String en, String th, String local) {
            this.lat = lat;
            this.lon = lon;
            this.radiusKm = radiusKm;
            this.en = en;
            this.th = th;
            this.local = local;
        }
    }

    private static final List<OfflinePoi> OFFLINE_POIS = Arrays.asList(
        new OfflinePoi(14.3458, 100.5920, 1.5, "Wat Yai Chai Mongkhon, Phra Nakhon Si Ayutthaya, Thailand", "วัดใหญ่ชัยมงคล, พระนครศรีอยุธยา, ประเทศไทย", "วัดใหญ่ชัยมงคล"),
        new OfflinePoi(13.7515, 100.4927, 1.2, "Wat Phra Kaew, Bangkok, Thailand", "วัดพระแก้ว, กรุงเทพมหานคร, ประเทศไทย", "วัดพระแก้ว"),
        new OfflinePoi(13.7437, 100.4889, 1.0, "Wat Arun, Bangkok, Thailand", "วัดอรุณราชวราราม, กรุงเทพมหานคร, ประเทศไทย", "วัดอรุณ"),
        new OfflinePoi(13.7466, 100.5393, 0.8, "centralwOrld, Pathum Wan, Bangkok, Thailand", "เซ็นทรัลเวิลด์, ปทุมวัน, กรุงเทพมหานคร, ประเทศไทย", "เซ็นทรัลเวิลด์"),
        new OfflinePoi(13.6873, 100.6637, 1.8, "Suan Luang Rama IX Park, Bangkok, Thailand", "สวนหลวง ร.9, กรุงเทพมหานคร, ประเทศไทย", "สวนหลวง ร.9"),
        new OfflinePoi(13.5169, 100.6544, 2.0, "Bangpu Recreation Center, Samut Prakan, Thailand", "สถานตากอากาศบางปู, สมุทรปราการ, ประเทศไทย", "บางปู"),
        new OfflinePoi(18.5883, 98.4867, 12.0, "Doi Inthanon National Park, Chiang Mai, Thailand", "อุทยานแห่งชาติดอยอินทนนท์, เชียงใหม่, ประเทศไทย", "ดอยอินทนนท์"),
        new OfflinePoi(37.2982, -113.0263, 22.0, "Zion National Park, Springdale, Utah, United States", "อุทยานแห่งชาติไซออน, สปริงเดล, ยูทาห์, สหรัฐอเมริกา", "Zion National Park"),
        new OfflinePoi(37.5930, -112.1871, 18.0, "Bryce Canyon National Park, Utah, United States", "อุทยานแห่งชาติไบรซ์แคนยอน, ยูทาห์, สหรัฐอเมริกา", "Bryce Canyon"),
        new OfflinePoi(36.1069, -112.1129, 25.0, "Grand Canyon National Park, Arizona, United States", "แกรนด์แคนยอน, แอริโซนา, สหรัฐอเมริกา", "Grand Canyon"),
        new OfflinePoi(37.8651, -119.5383, 25.0, "Yosemite National Park, California, United States", "อุทยานแห่งชาติโยเซมิตี, แคลิฟอร์เนีย, สหรัฐอเมริกา", "Yosemite"),
        new OfflinePoi(37.8199, -122.4783, 2.0, "Golden Gate Bridge, San Francisco, California, United States", "สะพานโกลเดนเกต, ซานฟรานซิสโก, แคลิฟอร์เนีย, สหรัฐอเมริกา", "Golden Gate Bridge"),
        new OfflinePoi(39.9163, 116.3972, 1.8, "Forbidden City (故宫博物院), Beijing, China", "พระราชวังต้องห้าม (กู้กง), ปักกิ่ง, จีน", "故宫博物院"),
        new OfflinePoi(40.3598, 116.0170, 4.0, "Great Wall Badaling (八达岭长城), Beijing, China", "กำแพงเมืองจีน (ปาต๋าหลิ่ง), ปักกิ่ง, จีน", "八达岭长城"),
        new OfflinePoi(31.2400, 121.4900, 2.0, "The Bund (外滩), Shanghai, China", "เดอะบันด์ (ไว่ทาน), เซี่ยงไฮ้, จีน", "外滩"),
        new OfflinePoi(30.2431, 120.1400, 4.5, "West Lake (西湖), Hangzhou, Zhejiang, China", "ทะเลสาบซีหู, หางโจว, เจ้อเจียง, จีน", "西湖"),
        new OfflinePoi(29.3250, 110.4340, 15.0, "Zhangjiajie National Forest Park (张家界), Hunan, China", "อุทยานแห่งชาติจางเจียเจี้ย, หูหนาน, จีน", "张家界"),
        new OfflinePoi(35.7148, 139.7967, 1.2, "Senso-ji Temple (浅草寺), Tokyo, Japan", "วัดอาซากุสะ (เซ็นโซจิ), โตเกียว, ญี่ปุ่น", "浅草寺"),
        new OfflinePoi(35.3606, 138.7274, 18.0, "Mount Fuji (富士山), Japan", "ภูเขาไฟฟูจิ, ญี่ปุ่น", "富士山"),
        new OfflinePoi(34.9671, 135.7727, 1.5, "Fushimi Inari Taisha (伏見稲荷大社), Kyoto, Japan", "ศาลเจ้าฟูชิมิอินาริ, เกียวโต, ญี่ปุ่น", "伏見稲荷大社"),
        new OfflinePoi(37.5796, 126.9770, 1.2, "Gyeongbokgung Palace (경복궁), Seoul, South Korea", "พระราชวังเคียงบกกุง, โซล, เกาหลีใต้", "경복궁"),
        new OfflinePoi(37.5512, 126.9882, 1.2, "N Seoul Tower (N서울타워), Seoul, South Korea", "เอ็นโซลทาวเวอร์, โซล, เกาหลีใต้", "N서울타워"),
        new OfflinePoi(35.1587, 129.1604, 2.0, "Haeundae Beach (해운대), Busan, South Korea", "หาดแฮอุนแด, ปูซาน, เกาหลีใต้", "해운대"),
        new OfflinePoi(48.8584, 2.2945, 1.2, "Eiffel Tower (Tour Eiffel), Paris, France", "หอไอเฟล, ปารีส, ฝรั่งเศส", "Tour Eiffel"),
        new OfflinePoi(1.2834, 103.8607, 1.2, "Marina Bay Sands, Singapore", "มารีน่าเบย์แซนด์ส, สิงคโปร์", "Marina Bay Sands"),
        new OfflinePoi(13.4125, 103.8670, 4.0, "Angkor Wat, Siem Reap, Cambodia", "นครวัด, เสียมราฐ, กัมพูชา", "អង្គរវត្ត")
    );

    private static double haversineKm(double lat1, double lon1, double lat2, double lon2) {
        double r = 6371.0088;
        double p1 = Math.toRadians(lat1);
        double p2 = Math.toRadians(lat2);
        double dp = Math.toRadians(lat2 - lat1);
        double dl = Math.toRadians(lon2 - lon1);
        double a = Math.sin(dp / 2.0) * Math.sin(dp / 2.0)
            + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2.0) * Math.sin(dl / 2.0);
        return 2.0 * r * Math.asin(Math.min(1.0, Math.sqrt(Math.max(0.0, a))));
    }

    private static boolean isInChinaMainland(double lat, double lon) {
        if (lat < 18.15 || lat > 53.56 || lon < 73.50 || lon > 135.09) return false;
        if (lat >= 22.10 && lat <= 22.60 && lon >= 113.45 && lon <= 114.50) return false; // HK/MO
        if (lat >= 21.85 && lat <= 25.35 && lon >= 119.95 && lon <= 122.05) return false; // TW
        return true;
    }

    private static double[] wgs84ToGcj02(double lat, double lon) {
        if (!isInChinaMainland(lat, lon)) return new double[]{lat, lon};
        double a = 6378245.0;
        double ee = 0.00669342162296594323;
        double x = lon - 105.0, y = lat - 35.0;
        double dLat = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x))
            + (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0
            + (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0
            + (160.0 * Math.sin(y / 12.0 * Math.PI) + 320.0 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
        double dLon = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x))
            + (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0
            + (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0
            + (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
        double radLat = lat / 180.0 * Math.PI;
        double magic = Math.sin(radLat);
        magic = 1.0 - ee * magic * magic;
        double sqrtMagic = Math.sqrt(magic);
        dLat = (dLat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrtMagic) * Math.PI);
        dLon = (dLon * 180.0) / (a / sqrtMagic * Math.cos(radLat) * Math.PI);
        return new double[]{lat + dLat, lon + dLon};
    }

    private static String offlineResolveAddress(Double lat, Double lon, String lang) {
        if (lat == null || lon == null || (lat == 0.0 && lon == 0.0)) return "";
        boolean isTh = lang != null && lang.toLowerCase(Locale.US).startsWith("th");
        OfflinePoi bestPoi = null;
        double bestDist = Double.MAX_VALUE;
        for (OfflinePoi p : OFFLINE_POIS) {
            double d = haversineKm(lat, lon, p.lat, p.lon);
            if (d <= p.radiusKm) {
                if (bestPoi == null || p.radiusKm < bestPoi.radiusKm || (Math.abs(p.radiusKm - bestPoi.radiusKm) < 1e-6 && d < bestDist)) {
                    bestPoi = p;
                    bestDist = d;
                }
            }
        }
        if (bestPoi != null) {
            return isTh ? bestPoi.th : bestPoi.en;
        }
        RegionBox best = null;
        for (RegionBox rb : OFFLINE_REGION_BOXES) {
            if (rb.contains(lat, lon)) {
                if (best == null || rb.area < best.area) best = rb;
            }
        }
        if (best != null) return isTh ? best.labelTh : best.labelEn;
        return "";
    }

    private static List<String> expandSearchTerms(String rawToken) {
        LinkedHashSet<String> out = new LinkedHashSet<>();
        String t = rawToken == null ? "" : rawToken.trim().toLowerCase(Locale.US);
        if (t.isEmpty()) return new ArrayList<>();
        out.add(t);
        String tNoSpace = t.replace(" ", "");
        if (!tNoSpace.isEmpty()) out.add(tNoSpace);
        if (Pattern.compile("(?<!\\w)u\\.?s\\.?a?\\.?(?!\\w)").matcher(t).find()) {
            out.add("united states");
            out.add("usa");
            out.add("america");
            out.add("สหรัฐอเมริกา");
            out.add("อเมริกา");
        }
        for (String[] pair : TH_EN_LOCATION_PAIRS) {
            if (termMatchesQuery(t, pair[0]) || termMatchesQuery(t, pair[1])) {
                out.add(pair[0]);
                out.add(pair[1]);
            }
        }
        // Normalize YYYYMMDD -> YYYY-MM-DD
        Matcher m8 = Pattern.compile("(20\\d{2}|19\\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\\d|3[01])").matcher(t);
        if (m8.find()) {
            out.add(m8.group(1) + "-" + m8.group(2) + "-" + m8.group(3));
        }
        Matcher m6 = Pattern.compile("(20\\d{2}|19\\d{2})(0[1-9]|1[0-2])").matcher(t);
        if (m6.find()) {
            out.add(m6.group(1) + "-" + m6.group(2));
        }
        // Buddhist Era 25xx -> 20xx
        Matcher mBe = Pattern.compile("\\b(25\\d{2})\\b").matcher(t);
        if (mBe.find()) {
            try {
                int ad = Integer.parseInt(mBe.group(1)) - 543;
                out.add(String.valueOf(ad));
            } catch (Exception ignored) {}
        }
        return new ArrayList<>(out);
    }

    private String resolveAddressName(double lat, double lon, String lang) {
        String langKey = (lang != null && lang.toLowerCase(Locale.US).startsWith("th")) ? "th" : "en";
        String cacheKey = String.format(Locale.US, "%.3f,%.3f,%s", lat, lon, langKey);
        String cached = GEOCODE_MEM_CACHE.get(cacheKey);
        if (cached != null && !cached.isEmpty() && !cached.toUpperCase(Locale.US).startsWith("GPS ")) {
            return cached;
        }
        String dbCached = db.getCachedGeocode(lat, lon, langKey);
        if (dbCached != null && !dbCached.isEmpty() && !dbCached.toUpperCase(Locale.US).startsWith("GPS ")) {
            GEOCODE_MEM_CACHE.put(cacheKey, dbCached);
            return dbCached;
        }
        String offlineFirst = offlineResolveAddress(lat, lon, langKey);
        try {
            Locale loc;
            if (isInChinaMainland(lat, lon) && !"th".equals(langKey) && !"en".equals(langKey)) {
                loc = Locale.SIMPLIFIED_CHINESE;
            } else {
                loc = "th".equals(langKey) ? new Locale("th", "TH") : Locale.ENGLISH;
            }
            Geocoder geo = new Geocoder(appContext, loc);
            List<Address> list = geo.getFromLocation(lat, lon, 1);
            if (list != null && !list.isEmpty()) {
                Address a = list.get(0);
                String feature = a.getFeatureName();
                String sub = a.getSubAdminArea();
                String admin = a.getAdminArea();
                String locality = a.getLocality();
                String country = a.getCountryName();
                List<String> parts = new ArrayList<>();
                if (feature != null && !feature.trim().isEmpty()
                        && !feature.trim().matches("^\\d+[\\d\\-/]*$")
                        && (locality == null || !feature.trim().equalsIgnoreCase(locality.trim()))) {
                    parts.add(feature.trim());
                }
                if (locality != null && !locality.trim().isEmpty() && !parts.contains(locality.trim())) {
                    parts.add(locality.trim());
                } else if (sub != null && !sub.trim().isEmpty() && !parts.contains(sub.trim())) {
                    parts.add(sub.trim());
                }
                if (admin != null && !admin.trim().isEmpty() && !parts.contains(admin.trim())) {
                    parts.add(admin.trim());
                }
                if (country != null && !country.trim().isEmpty() && !parts.contains(country.trim())) {
                    parts.add(country.trim());
                }
                if (!parts.isEmpty()) {
                    String resolved = joinStrings(parts, ", ");
                    if (!resolved.toUpperCase(Locale.US).startsWith("GPS ")) {
                        GEOCODE_MEM_CACHE.put(cacheKey, resolved);
                        db.saveCachedGeocode(lat, lon, resolved, langKey);
                    }
                    return resolved;
                }
            }
        } catch (Exception ignored) {}
        if (!offlineFirst.isEmpty() && !offlineFirst.toUpperCase(Locale.US).startsWith("GPS ")) {
            GEOCODE_MEM_CACHE.put(cacheKey, offlineFirst);
            db.saveCachedGeocode(lat, lon, offlineFirst, langKey);
            return offlineFirst;
        }
        return String.format(Locale.US, "GPS %.2f, %.2f", lat, lon);
    }

    public JSONObject confirmPoiJson(double lat, double lon, String poiName, String lang, String inputDir, String filePath) {
        try {
            boolean ok = db.confirmPoiGeocode(lat, lon, poiName, lang, inputDir, filePath);
            if (ok) {
                String langKey = (lang != null && lang.toLowerCase(Locale.US).startsWith("th")) ? "th" : "en";
                String cacheKey = String.format(Locale.US, "%.3f,%.3f,%s", lat, lon, langKey);
                GEOCODE_MEM_CACHE.put(cacheKey, poiName.trim());
                bumpSyncVersion();
            }
            return new JSONObject().put("ok", ok).put("poi_name", ok ? poiName.trim() : "").put("lat", lat).put("lon", lon);
        } catch (Exception e) {
            JSONObject err = new JSONObject();
            try {
                err.put("ok", false).put("error", e.getMessage() != null ? e.getMessage() : e.toString());
            } catch (Exception ignored) {}
            return err;
        }
    }

    private static boolean hasDocumentTextSignal(File f) {
        if (f == null || !f.isFile()) return false;
        try {
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(f.getAbsolutePath(), opts);
            if (opts.outWidth <= 0 || opts.outHeight <= 0) return false;
            int sample = 1;
            while (Math.max(opts.outWidth / sample, opts.outHeight / sample) > 128) sample *= 2;
            BitmapFactory.Options dec = new BitmapFactory.Options();
            dec.inSampleSize = sample;
            dec.inPreferredConfig = Bitmap.Config.RGB_565;
            Bitmap raw = BitmapFactory.decodeFile(f.getAbsolutePath(), dec);
            if (raw == null) return false;
            Bitmap scaled = Bitmap.createScaledBitmap(raw, 64, 64, true);
            if (scaled != raw) raw.recycle();
            int[] px = new int[64 * 64];
            scaled.getPixels(px, 0, 64, 0, 0, 64, 64);
            scaled.recycle();
            int neutral = 0, light = 0, dark = 0, activeRows = 0, rowEdges = 0;
            double satSum = 0.0;
            int[] lumas = new int[64 * 64];
            for (int i = 0; i < px.length; i++) {
                int c = px[i];
                int r = (c >> 16) & 0xFF, g = (c >> 8) & 0xFF, b = c & 0xFF;
                int mx = Math.max(r, Math.max(g, b));
                int mn = Math.min(r, Math.min(g, b));
                int luma = (299 * r + 587 * g + 114 * b) / 1000;
                lumas[i] = luma;
                if (mx - mn <= 26) neutral++;
                if (mx > 0) satSum += (mx - mn) / (double) mx;
                if (luma >= 210) light++;
                else if (luma <= 95) dark++;
            }
            for (int y = 0; y < 64; y++) {
                int off = y * 64, rTrans = 0;
                for (int x = 1; x < 64; x++) {
                    if (Math.abs(lumas[off + x] - lumas[off + x - 1]) >= 55) rTrans++;
                }
                rowEdges += rTrans;
                if (rTrans >= 3) activeRows++;
            }
            double n = px.length;
            return (satSum / n) <= 0.24 && (neutral / n) >= 0.55
                && ((light / n >= 0.45 && dark / n >= 0.015 && activeRows >= 4)
                    || (dark / n >= 0.45 && light / n >= 0.015 && activeRows >= 4)
                    || (light / n >= 0.85 && rowEdges >= 14));
        } catch (Exception ignored) {
            return false;
        }
    }

    private boolean isDocumentOrScreenshotPhoto(File f, CacheDb.CachedPhoto cp) {
        String nameLow = f.getName().toLowerCase(Locale.US);
        String fullLow = f.getAbsolutePath().toLowerCase(Locale.US);
        if (fullLow.contains("screenshot") || fullLow.contains("screen_shot")
                || fullLow.contains("screenrecord") || fullLow.contains("screen_record")
                || fullLow.contains("screencap") || fullLow.contains("ภาพหน้าจอ") || fullLow.contains("สกรีนช็อต")
                || fullLow.contains("/documents/") || fullLow.contains("/receipts/") || fullLow.contains("/slips/") || fullLow.contains("/scans/")) {
            return true;
        }
        if (nameLow.matches(".*(?:^|[_\\-\\s])(document|doc|receipt|slip|invoice|scanned|scan|pdf|ppt|slide|qr)(?:[_\\-\\s.]|$).*")
                || nameLow.contains("ใบเสร็จ") || nameLow.contains("สลิป") || nameLow.contains("เอกสาร")
                || nameLow.contains("บัตรประชาชน") || nameLow.contains("พาสปอร์ต")) {
            return true;
        }
        boolean hasGps = cp != null && cp.gpsLat != null && cp.gpsLon != null && (cp.gpsLat != 0.0 || cp.gpsLon != 0.0);
        boolean hasCameraSignal = cp != null && (cp.facesDetected > 0
            || cp.isLandscapeScene
            || cp.hasBokehSubject
            || "bokeh".equalsIgnoreCase(cp.blurType)
            || "portrait_dof".equalsIgnoreCase(cp.blurType)
            || hasGps
            || "exif".equalsIgnoreCase(cp.timestampSource));
        if (hasCameraSignal) return false;
        if (isLikelyScreenshotByMetadata(f, cp != null ? cp.width : 0, cp != null ? cp.height : 0)) {
            if (nameLow.endsWith(".png")) return true;
            return hasDocumentTextSignal(f);
        }
        if (cp != null && (cp.borderFlatRatio >= 0.48 || cp.borderWhiteRatio >= 0.38 || (cp.borderStd < 7.0 && cp.borderFlatRatio >= 0.25))) {
            return hasDocumentTextSignal(f);
        }
        return false;
    }

    private int detectFacesInFile(File f) {
        try {
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(f.getAbsolutePath(), opts);
            int w = opts.outWidth;
            int h = opts.outHeight;
            if (w <= 0 || h <= 0) return 0;
            int sample = 1;
            while (Math.max(w / sample, h / sample) > 360) sample *= 2;
            BitmapFactory.Options dec = new BitmapFactory.Options();
            dec.inSampleSize = sample;
            dec.inPreferredConfig = Bitmap.Config.RGB_565;
            Bitmap bmp = BitmapFactory.decodeFile(f.getAbsolutePath(), dec);
            if (bmp == null) return 0;
            if (bmp.getConfig() != Bitmap.Config.RGB_565) {
                Bitmap conv = bmp.copy(Bitmap.Config.RGB_565, false);
                bmp.recycle();
                bmp = conv;
            }
            if (bmp == null) return 0;
            // FaceDetector requires even width
            int bw = bmp.getWidth();
            int bh = bmp.getHeight();
            if ((bw & 1) == 1 && bw > 1) {
                Bitmap cropped = Bitmap.createBitmap(bmp, 0, 0, bw - 1, bh);
                bmp.recycle();
                bmp = cropped;
                bw = bmp.getWidth();
            }
            FaceDetector fd = new FaceDetector(bw, bh, 5);
            FaceDetector.Face[] faces = new FaceDetector.Face[5];
            int count = fd.findFaces(bmp, faces);
            bmp.recycle();
            int valid = 0;
            for (int i = 0; i < count; i++) {
                if (faces[i] != null && faces[i].confidence() >= 0.30f) valid++;
            }
            return valid;
        } catch (Exception ignored) {
            return 0;
        }
    }

    public JSONObject refreshCollectionsIndexJson(int maxGps, int maxFaces, String lang) {
        int gpsUpdated = 0;
        int peopleUpdated = 0;
        int facesScanned = 0;
        String langNorm = (lang != null && lang.toLowerCase(Locale.US).startsWith("th")) ? "th" : "en";
        boolean isTh = "th".equals(langNorm);
        long start = System.currentTimeMillis();
        long gpsDeadline = start + 2500L;
        long faceDeadline = System.currentTimeMillis() + 5500L;
        try {
            List<CacheDb.CachedPhoto> rows = db.queryAllCachedPhotos(2500);
            int gpsChecked = 0;
            for (CacheDb.CachedPhoto cp : rows) {
                if (gpsChecked >= maxGps || System.currentTimeMillis() > gpsDeadline) break;
                if (CAT_BLUR.equals(cp.category) || CAT_DUP.equals(cp.category)) continue;
                String activeP = (cp.destinationPath != null && !cp.destinationPath.isEmpty() && new File(cp.destinationPath).isFile())
                    ? cp.destinationPath : cp.filePath;
                File f = new File(activeP);
                if (!f.isFile() || isDocumentOrScreenshotPhoto(f, cp)) continue;
                String locTrim = cp.locationName == null ? "" : cp.locationName.trim();
                boolean needLoc = (locTrim.isEmpty()
                    || "ไม่ระบุสถานที่".equals(locTrim)
                    || "Unknown Location".equalsIgnoreCase(locTrim)
                    || locTrim.toUpperCase(Locale.US).startsWith("GPS ")
                    || !locTrim.contains(","));
                if (cp.gpsLat == null || cp.gpsLon == null || needLoc) {
                    gpsChecked++;
                    Double lat = cp.gpsLat;
                    Double lon = cp.gpsLon;
                    if (lat == null || lon == null) {
                        try {
                            ExifInterface exif = new ExifInterface(f.getAbsolutePath());
                            float[] ll = new float[2];
                            if (exif.getLatLong(ll)) {
                                lat = (double) ll[0];
                                lon = (double) ll[1];
                            }
                        } catch (Exception ignored) {}
                    }
                    if (lat != null && lon != null && (lat != 0.0 || lon != 0.0)) {
                        String loc = resolveAddressName(lat, lon, langNorm);
                        db.updatePhotoMetadataTags(cp.inputDir, cp.filePath, lat, lon, loc, null, null);
                        gpsUpdated++;
                    }
                }
            }
            faceDeadline = System.currentTimeMillis() + 5000L;
            int faceChecked = 0;
            for (CacheDb.CachedPhoto cp : rows) {
                if (faceChecked >= maxFaces || System.currentTimeMillis() > faceDeadline) break;
                if (CAT_BLUR.equals(cp.category) || CAT_DUP.equals(cp.category)) continue;
                String activeP = (cp.destinationPath != null && !cp.destinationPath.isEmpty() && new File(cp.destinationPath).isFile())
                    ? cp.destinationPath : cp.filePath;
                File f = new File(activeP);
                if (!f.isFile() || isDocumentOrScreenshotPhoto(f, cp)) continue;
                if (cp.personLabels == null || cp.personLabels.trim().isEmpty() || "วิวและสิ่งของ".equals(cp.personLabels.trim())) {
                    faceChecked++;
                    facesScanned++;
                    int faces = cp.facesDetected > 0 ? cp.facesDetected : detectFacesInFile(f);
                    if (faces > 0) {
                        String lbl = (faces == 1)
                            ? (isTh ? "ภาพบุคคล (Portraits)" : "Portraits")
                            : (isTh ? "เพื่อนและครอบครัว" : "Group & Family");
                        db.updatePhotoMetadataTags(cp.inputDir, cp.filePath, null, null, null, faces, lbl);
                        peopleUpdated++;
                    }
                }
            }
            JSONObject overview = buildCollectionsOverviewJson(langNorm);
            JSONObject cols = overview.optJSONObject("collections");
            int placesPhotoCount = cols != null && cols.optJSONObject("places") != null ? cols.getJSONObject("places").optInt("photo_count", 0) : 0;
            int peoplePhotoCount = cols != null && cols.optJSONObject("people_pets") != null ? cols.getJSONObject("people_pets").optInt("photo_count", 0) : 0;
            return new JSONObject()
                .put("ok", true)
                .put("gps_updated", gpsUpdated)
                .put("people_updated", peopleUpdated)
                .put("faces_scanned", facesScanned)
                .put("places_photo_count", placesPhotoCount)
                .put("people_photo_count", peoplePhotoCount)
                .put("people_status", peoplePhotoCount > 0 ? "grouped" : "no_faces_detected")
                .put("overview", overview);
        } catch (Exception e) {
            try {
                return new JSONObject().put("ok", false).put("error", String.valueOf(e.getMessage()));
            } catch (Exception ignored) {
                return new JSONObject();
            }
        }
    }

    public JSONObject buildCollectionsOverviewJson() throws Exception {
        return buildCollectionsOverviewJson("en");
    }

    public JSONObject buildCollectionsOverviewJson(String lang) throws Exception {
        boolean isTh = lang != null && lang.toLowerCase(Locale.US).startsWith("th");
        JSONObject status = getStatusJson();
        JSONObject counts = status.optJSONObject("counts");
        int bestCnt = counts != null ? counts.optInt("best", 0) : 0;
        JSONObject qfObj = getQuickFoldersJson();
        JSONArray folders = qfObj != null ? qfObj.optJSONArray("folders") : null;
        if (folders == null) folders = new JSONArray();
        JSONObject histObj = getHistoryJson("");
        JSONArray sessions = histObj != null ? histObj.optJSONArray("sessions") : null;
        if (sessions == null) sessions = new JSONArray();

        List<CacheDb.CachedPhoto> rows = db.queryAllCachedPhotos(2500);
        SimpleDateFormat dayFmt = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        SimpleDateFormat hmFmt = new SimpleDateFormat("HH:mm", Locale.US);

        List<JSONObject> bestList = new ArrayList<>();
        List<JSONObject> goldenList = new ArrayList<>();
        List<JSONObject> selfieList = new ArrayList<>();
        List<JSONObject> bokehList = new ArrayList<>();
        List<JSONObject> docList = new ArrayList<>();
        LinkedHashMap<String, List<JSONObject>> placeGroups = new LinkedHashMap<>();
        LinkedHashMap<String, List<JSONObject>> dateGroups = new LinkedHashMap<>();
        LinkedHashMap<String, List<JSONObject>> yearGroups = new LinkedHashMap<>();
        LinkedHashMap<String, List<JSONObject>> personGroups = new LinkedHashMap<>();

        for (CacheDb.CachedPhoto cp : rows) {
            String activeP = (cp.destinationPath != null && !cp.destinationPath.isEmpty() && new File(cp.destinationPath).isFile())
                ? cp.destinationPath : cp.filePath;
            File f = new File(activeP);
            if (!f.isFile()) continue;
            String fname = f.getName();
            long ts = cp.capturedMs > 0 ? cp.capturedMs : f.lastModified();
            String dateStr = ts > 0 ? dayFmt.format(new Date(ts)) : "";
            String locStr = cp.locationName == null ? "" : cp.locationName.trim();
            boolean isMissingOrGps = locStr.isEmpty()
                || "ไม่ระบุสถานที่".equals(locStr)
                || "Unknown Location".equalsIgnoreCase(locStr)
                || locStr.toUpperCase(Locale.US).startsWith("GPS ");
            if (isMissingOrGps && cp.gpsLat != null && cp.gpsLon != null && (cp.gpsLat != 0.0 || cp.gpsLon != 0.0)) {
                String off = offlineResolveAddress(cp.gpsLat, cp.gpsLon, lang);
                if (!off.isEmpty()) {
                    locStr = off;
                } else if (!locStr.toUpperCase(Locale.US).startsWith("GPS ")) {
                    locStr = String.format(Locale.US, "GPS %.2f, %.2f", cp.gpsLat, cp.gpsLon);
                }
            }
            JSONObject entry = new JSONObject()
                .put("filename", fname)
                .put("path", activeP)
                .put("category", cp.category == null ? "" : cp.category)
                .put("blur_type", cp.blurType == null || cp.blurType.isEmpty() ? "sharp" : cp.blurType)
                .put("faces_detected", cp.facesDetected)
                .put("is_landscape_scene", cp.isLandscapeScene)
                .put("has_bokeh_subject", cp.hasBokehSubject)
                .put("location_name", locStr)
                .put("captured_at", dateStr);

            if (isDocumentOrScreenshotPhoto(f, cp)) {
                if (docList.size() < 500) docList.add(entry);
                continue;
            }
            if (CAT_BLUR.equals(cp.category) || CAT_DUP.equals(cp.category)) continue;

            if (CAT_BEST.equals(cp.category) && bestList.size() < 2000) bestList.add(entry);
            if (("bokeh".equals(cp.blurType) || "portrait_dof".equals(cp.blurType) || cp.hasBokehSubject) && bokehList.size() < 2000) {
                bokehList.add(entry);
            }
            if (cp.facesDetected > 0 && selfieList.size() < 2000) selfieList.add(entry);
            if ("exif".equalsIgnoreCase(cp.timestampSource) && ts > 0 && goldenList.size() < 2000) {
                String hm = hmFmt.format(new Date(ts));
                int mins = Integer.parseInt(hm.substring(0, 2)) * 60 + Integer.parseInt(hm.substring(3, 5));
                if ((mins >= 330 && mins <= 480) || (mins >= 990 && mins <= 1155)) goldenList.add(entry);
            }
            if (!locStr.isEmpty() && !"ไม่ระบุสถานที่".equals(locStr) && !"Unknown Location".equalsIgnoreCase(locStr)) {
                String placeKey = canonicalPlaceGroupName(locStr);
                placeGroups.computeIfAbsent(placeKey.isEmpty() ? locStr : placeKey, k -> new ArrayList<>()).add(entry);
            }
            if (dateStr.length() >= 10) {
                dateGroups.computeIfAbsent(dateStr, k -> new ArrayList<>()).add(entry);
                yearGroups.computeIfAbsent(dateStr.substring(0, 4), k -> new ArrayList<>()).add(entry);
            }
            String familyLbl = isTh ? "เพื่อนและครอบครัว" : "Group & Family";
            boolean addedPerson = false;
            if (cp.personLabels != null && !cp.personLabels.trim().isEmpty()) {
                for (String pl : cp.personLabels.split(",")) {
                    String pTrim = pl.trim();
                    if (pTrim.isEmpty() || "วิวและสิ่งของ".equals(pTrim)) continue;
                    String normLbl = ("กลุ่มครอบครัว".equals(pTrim) || "เพื่อนและครอบครัว".equals(pTrim)
                        || "เพื่อน & ครอบครัว".equals(pTrim) || "group & family".equalsIgnoreCase(pTrim)
                        || "friends & family".equalsIgnoreCase(pTrim)) ? familyLbl : pTrim;
                    personGroups.computeIfAbsent(normLbl, k -> new ArrayList<>()).add(entry);
                    addedPerson = true;
                }
            }
            if (!addedPerson && cp.facesDetected > 0) {
                String lbl = (cp.facesDetected == 1)
                    ? (isTh ? "ภาพบุคคล (Portraits)" : "Portraits")
                    : familyLbl;
                personGroups.computeIfAbsent(lbl, k -> new ArrayList<>()).add(entry);
            }
            String lowPet = (fname + " " + activeP).toLowerCase(Locale.US);
            if (lowPet.matches(".*(?<![a-z0-9])(dog|cat|pet|pets|puppy|kitten)(?![a-z0-9]).*")
                    || lowPet.contains("หมา") || lowPet.contains("สุนัข") || lowPet.contains("แมว") || lowPet.contains("สัตว์เลี้ยง")) {
                personGroups.computeIfAbsent(isTh ? "สัตว์เลี้ยง (Pets)" : "Pets", k -> new ArrayList<>()).add(entry);
            }
        }

        if (bestList.isEmpty()) {
            JSONObject bestGal = getGalleryJson(CAT_BEST, 1, 500, "all");
            JSONArray rawBestItems = bestGal != null ? bestGal.optJSONArray("items") : null;
            if (rawBestItems != null) {
                for (int i = 0; i < rawBestItems.length(); i++) {
                    JSONObject it = rawBestItems.optJSONObject(i);
                    if (it == null) continue;
                    String p = it.optString("active_path", it.optString("path", ""));
                    if (p.isEmpty()) continue;
                    File bf = new File(p);
                    if (isLikelyScreenshotByMetadata(bf, 0, 0)) continue;
                    bestList.add(new JSONObject().put("filename", it.optString("filename", "")).put("path", p).put("category", CAT_BEST));
                }
            }
        }

        List<JSONObject> recentPlaceItems = new ArrayList<>();
        for (Map.Entry<String, List<JSONObject>> pe : sortGroupsByCount(placeGroups)) {
            for (JSONObject item : pe.getValue()) {
                recentPlaceItems.add(item);
                if (recentPlaceItems.size() >= 500) break;
            }
            if (recentPlaceItems.size() >= 500) break;
        }
        List<Map.Entry<String, List<JSONObject>>> sortedDates = new ArrayList<>(dateGroups.entrySet());
        Collections.sort(sortedDates, (a, b) -> b.getKey().compareTo(a.getKey()));
        List<JSONObject> recentDateItems = new ArrayList<>();
        for (int i = 0; i < sortedDates.size() && recentDateItems.size() < 500; i++) {
            for (JSONObject item : sortedDates.get(i).getValue()) {
                recentDateItems.add(item);
                if (recentDateItems.size() >= 500) break;
            }
        }
        List<Map.Entry<String, List<JSONObject>>> sortedYears = new ArrayList<>(yearGroups.entrySet());
        Collections.sort(sortedYears, (a, b) -> b.getKey().compareTo(a.getKey()));
        List<JSONObject> recentYearItems = new ArrayList<>();
        for (int i = 0; i < sortedYears.size() && recentYearItems.size() < 500; i++) {
            for (JSONObject item : sortedYears.get(i).getValue()) {
                recentYearItems.add(item);
                if (recentYearItems.size() >= 500) break;
            }
        }

        JSONArray memories = new JSONArray();
        memories.put(makeMemoryCard("best_picks", "Best Picks คัดพิเศษ", "Best Picks", "ภาพคมชัดที่สุดที่ AI คัดให้", "Sharpest AI-curated shots", Math.max(bestCnt, bestList.size()), "linear-gradient(135deg, #2563EB, #38BDF8)", bestList));
        memories.put(makeMemoryCard("golden_hour", "แสงสีทอง (Golden Hour)", "Golden Hour", "ช่วงเช้าตรู่และยามเย็นแสนอบอุ่น", "Warm sunrise & sunset moments", goldenList.size(), "linear-gradient(135deg, #F59E0B, #EF4444)", goldenList));
        memories.put(makeMemoryCard("selfies", "เซลฟี่ & รอยยิ้ม", "Selfies & Faces", "ภาพบุคคลตาเปิดคมชัด", "Crisp portraits with open eyes", selfieList.size(), "linear-gradient(135deg, #F43F5E, #FB7185)", selfieList));
        memories.put(makeMemoryCard("bokeh", "หน้าชัดหลังเบลอ (Bokeh)", "Bokeh & Portrait DOF", "โบเก้ละลายหลังสวยงาม", "Artistic shallow depth of field", bokehList.size(), "linear-gradient(135deg, #7C3AED, #EC4899)", bokehList));
        memories.put(makeMemoryCard("recent_places", "สถานที่ล่าสุด", "Recent Places", placeGroups.size() + " พิกัดสถานที่ในคลัง", placeGroups.size() + " mapped locations", sumGroupCounts(placeGroups), "linear-gradient(135deg, #10B981, #06B6D4)", recentPlaceItems));
        memories.put(makeMemoryCard("dates_trips", "วันที่ & ทริป (Dates & Trips)", "Dates & Trips", sortedDates.size() + " วัน/ทริปในความทรงจำ", sortedDates.size() + " memory days & trips", sumGroupCounts(dateGroups), "linear-gradient(135deg, #0EA5E9, #6366F1)", recentDateItems));
        memories.put(makeMemoryCard("years", "ความทรงจำรายปี (Years)", "Years", sortedYears.size() + " ปีในคลังภาพ", sortedYears.size() + " years of memories", sumGroupCounts(yearGroups), "linear-gradient(135deg, #8B5CF6, #3B82F6)", recentYearItems));

        String curIn = status.optString("input_dir", "");
        JSONArray albumSessions = new JSONArray();
        LinkedHashMap<String, JSONObject> mergedAlbumMap = new LinkedHashMap<>();
        LinkedHashMap<String, Set<String>> albumFoldersSeen = new LinkedHashMap<>();
        for (int i = 0; i < Math.min(64, sessions.length()); i++) {
            JSONObject s = sessions.optJSONObject(i);
            if (s == null) continue;
            String inFolder = s.optString("input_folder", "");
            String title = new File(inFolder).getName();
            if (title.isEmpty()) title = inFolder;
            String key = title.trim().replaceAll("\\s+", " ").toLowerCase(Locale.US);
            if (key.isEmpty()) continue;
            String folderNorm = inFolder.trim().toLowerCase(Locale.US);
            if (!mergedAlbumMap.containsKey(key)) {
                JSONObject alb = new JSONObject()
                    .put("session_id", s.optLong("session_id", 0L))
                    .put("title", title)
                    .put("input_folder", inFolder)
                    .put("total_files", s.optInt("total_files", 0))
                    .put("best_count", s.optInt("best_count", 0))
                    .put("timestamp", s.optString("timestamp", ""));
                mergedAlbumMap.put(key, alb);
                Set<String> fset = new HashSet<>();
                fset.add(folderNorm);
                albumFoldersSeen.put(key, fset);
            } else {
                Set<String> fset = albumFoldersSeen.get(key);
                if (fset != null && !fset.contains(folderNorm)) {
                    fset.add(folderNorm);
                    JSONObject existing = mergedAlbumMap.get(key);
                    existing.put("total_files", existing.optInt("total_files", 0) + s.optInt("total_files", 0));
                    existing.put("best_count", existing.optInt("best_count", 0) + s.optInt("best_count", 0));
                }
            }
        }
        for (JSONObject alb : mergedAlbumMap.values()) {
            if (albumSessions.length() >= 32) break;
            albumSessions.put(alb);
        }

        JSONObject cols = new JSONObject();
        cols.put("pinned", new JSONObject().put("count", bestList.size() + (curIn.isEmpty() ? 0 : 1)).put("items", toJsonArraySlice(bestList, 2000)).put("pinned_folder", curIn));
        cols.put("on_device", new JSONObject().put("count", folders.length()).put("folders", folders));
        cols.put("places", buildGroupCollectionJson(sortGroupsByCount(placeGroups), 200, "places"));
        cols.put("dates", buildDateCollectionJson(sortedDates, 200));
        cols.put("years", buildYearCollectionJson(sortedYears, 100));
        cols.put("albums", new JSONObject().put("count", albumSessions.length()).put("sessions", albumSessions));
        cols.put("people_pets", buildGroupCollectionJson(sortGroupsByCount(personGroups), 200, "people_pets"));
        cols.put("documents", new JSONObject().put("count", docList.size()).put("items", toJsonArraySlice(docList, 500)));

        return new JSONObject().put("ok", true).put("memories", memories).put("collections", cols);
    }

    private static final Pattern PLACE_SUBADMIN_RE = Pattern.compile(
        "^(?:แขวง|ตำบล|ต\\.|เทศบาลนคร|เทศบาลเมือง|เทศบาลตำบล|เทศบาล|องค์การบริหารส่วนตำบล|อบต\\.|khwaeng|tambon|sub-?district|municipality)\\s*",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern PLACE_ADMIN_PREFIX_RE = Pattern.compile(
        "^(?:เขต|อำเภอ|อ\\.|จังหวัด|จ\\.|amphoe|district|khet|province|city of)\\s+",
        Pattern.CASE_INSENSITIVE
    );

    private static String canonicalPlaceGroupName(String rawLoc) {
        if (rawLoc == null) return "";
        String raw = rawLoc.trim();
        if (raw.isEmpty() || "ไม่ระบุสถานที่".equals(raw) || raw.toUpperCase(Locale.US).startsWith("GPS ")) {
            return raw;
        }
        String[] parts = raw.split("\\s*,\\s*");
        if (parts.length <= 1 && raw.contains("_")) {
            String[] u = raw.split("_");
            if (u.length >= 2) parts = u;
        }
        if (parts.length <= 1) {
            String cleaned = PLACE_SUBADMIN_RE.matcher(raw).replaceFirst("").trim();
            return cleaned.isEmpty() ? raw : cleaned;
        }
        List<String> kept = new ArrayList<>();
        Set<String> seenCore = new HashSet<>();
        for (int i = 0; i < parts.length; i++) {
            String p = parts[i].trim();
            if (p.isEmpty()) continue;
            boolean isSub = PLACE_SUBADMIN_RE.matcher(p).find();
            if (isSub && i < parts.length - 1) {
                String stripped = PLACE_SUBADMIN_RE.matcher(p).replaceFirst("").trim();
                StringBuilder rest = new StringBuilder();
                for (int j = i + 1; j < parts.length; j++) rest.append(parts[j]).append(' ');
                if (stripped.isEmpty() || rest.toString().toLowerCase(Locale.US).contains(stripped.toLowerCase(Locale.US)) || parts.length >= 3) {
                    continue;
                }
            }
            String cleaned = isSub ? PLACE_SUBADMIN_RE.matcher(p).replaceFirst("").trim() : p;
            String core = PLACE_ADMIN_PREFIX_RE.matcher(cleaned).replaceFirst("").trim().toLowerCase(Locale.US);
            if (core.isEmpty() || seenCore.contains(core)) continue;
            seenCore.add(core);
            kept.add(cleaned);
        }
        if (kept.isEmpty()) return raw;
        if (kept.size() > 3) {
            return kept.get(0) + ", " + kept.get(kept.size() - 2) + ", " + kept.get(kept.size() - 1);
        }
        return joinStrings(kept, ", ");
    }

    private static boolean isFoodEntry(JSONObject it) {
        if (it == null) return false;
        String joined = (it.optString("filename", "") + " " + it.optString("path", "") + " " + it.optString("location_name", "")).toLowerCase(Locale.US);
        return joined.matches(".*(?:(?<![a-z0-9])(?:food|meal|dish|lunch|dinner|breakfast|brunch|cafe|coffee|espresso|latte|dessert|cake|bakery|ramen|sushi|pizza|burger|noodle|steak|salad)(?![a-z0-9])|อาหาร|กับข้าว|ก๋วยเตี๋ยว|ข้าวผัด|ส้มตำ|ชาบู|หมูกระทะ|กาแฟ|ขนม|ของหวาน|ของกิน|คาเฟ่).*");
    }

    private static String selectCategoryCover(List<JSONObject> items, String categoryKind) {
        if (items == null || items.isEmpty()) return "";
        boolean isPeople = "people_pets".equals(categoryKind) || "selfies".equals(categoryKind);
        JSONObject best = items.get(0);
        int bestScore = Integer.MIN_VALUE;
        for (int i = 0; i < Math.min(80, items.size()); i++) {
            JSONObject it = items.get(i);
            int faces = it.optInt("faces_detected", 0);
            boolean landscape = it.optBoolean("is_landscape_scene", false);
            boolean bokeh = it.optBoolean("has_bokeh_subject", false);
            boolean food = isFoodEntry(it);
            int sc = 0;
            if (isPeople) {
                if (food) sc -= 100;
                sc += (faces > 0 ? 50 : -30);
                if (faces == 1) sc += 15;
            } else if ("bokeh".equals(categoryKind)) {
                if (food) sc -= 40;
                if (bokeh) sc += 30;
                if (faces == 0) sc += 5;
            } else {
                if (food) sc -= 80;
                sc += (faces == 0 ? 30 : -20);
                if (landscape) sc += 20;
            }
            if (sc > bestScore) {
                bestScore = sc;
                best = it;
            }
        }
        return best.optString("path", "");
    }

    private static JSONObject makeMemoryCard(String id, String th, String en, String subTh, String subEn, int count, String grad, List<JSONObject> items) throws Exception {
        String cover = selectCategoryCover(items, id);
        return new JSONObject()
            .put("id", id).put("title_th", th).put("title_en", en)
            .put("subtitle_th", subTh).put("subtitle_en", subEn)
            .put("count", count).put("gradient", grad)
            .put("cover_path", cover).put("items", toJsonArraySlice(items, 2000));
    }

    private static JSONArray toJsonArraySlice(List<JSONObject> items, int max) {
        JSONArray arr = new JSONArray();
        for (int i = 0; i < Math.min(max, items.size()); i++) arr.put(items.get(i));
        return arr;
    }

    private static int sumGroupCounts(Map<String, List<JSONObject>> groups) {
        int s = 0;
        for (List<JSONObject> v : groups.values()) s += v.size();
        return s;
    }

    private static List<Map.Entry<String, List<JSONObject>>> sortGroupsByCount(Map<String, List<JSONObject>> groups) {
        List<Map.Entry<String, List<JSONObject>>> list = new ArrayList<>(groups.entrySet());
        Collections.sort(list, (a, b) -> Integer.compare(b.getValue().size(), a.getValue().size()));
        return list;
    }

    private static JSONObject buildGroupCollectionJson(List<Map.Entry<String, List<JSONObject>>> sorted, int maxGroups, String kind) throws Exception {
        JSONArray arr = new JSONArray();
        int photoTotal = 0;
        for (Map.Entry<String, List<JSONObject>> e : sorted) photoTotal += e.getValue().size();
        for (int i = 0; i < Math.min(maxGroups, sorted.size()); i++) {
            Map.Entry<String, List<JSONObject>> e = sorted.get(i);
            List<JSONObject> v = e.getValue();
            arr.put(new JSONObject()
                .put("name", e.getKey())
                .put("count", v.size())
                .put("cover_path", selectCategoryCover(v, kind))
                .put("items", toJsonArraySlice(v, 500)));
        }
        return new JSONObject().put("count", sorted.size()).put("photo_count", photoTotal).put("groups", arr);
    }

    private static JSONObject buildDateCollectionJson(List<Map.Entry<String, List<JSONObject>>> sorted, int maxGroups) throws Exception {
        JSONArray arr = new JSONArray();
        int photoTotal = 0;
        for (Map.Entry<String, List<JSONObject>> e : sorted) photoTotal += e.getValue().size();
        for (int i = 0; i < Math.min(maxGroups, sorted.size()); i++) {
            Map.Entry<String, List<JSONObject>> e = sorted.get(i);
            List<JSONObject> v = e.getValue();
            String label = e.getKey();
            for (JSONObject it : v) {
                String loc = canonicalPlaceGroupName(it.optString("location_name", "").trim());
                if (!loc.isEmpty()) { label = e.getKey() + " • " + loc; break; }
            }
            arr.put(new JSONObject()
                .put("name", label)
                .put("date", e.getKey())
                .put("count", v.size())
                .put("cover_path", selectCategoryCover(v, "dates_trips"))
                .put("items", toJsonArraySlice(v, 500)));
        }
        return new JSONObject().put("count", sorted.size()).put("photo_count", photoTotal).put("groups", arr);
    }

    private static JSONObject buildYearCollectionJson(List<Map.Entry<String, List<JSONObject>>> sorted, int maxGroups) throws Exception {
        JSONArray arr = new JSONArray();
        int photoTotal = 0;
        for (Map.Entry<String, List<JSONObject>> e : sorted) photoTotal += e.getValue().size();
        for (int i = 0; i < Math.min(maxGroups, sorted.size()); i++) {
            Map.Entry<String, List<JSONObject>> e = sorted.get(i);
            List<JSONObject> v = e.getValue();
            arr.put(new JSONObject()
                .put("name", e.getKey())
                .put("year", e.getKey())
                .put("count", v.size())
                .put("cover_path", selectCategoryCover(v, "years"))
                .put("items", toJsonArraySlice(v, 500)));
        }
        return new JSONObject().put("count", sorted.size()).put("photo_count", photoTotal).put("groups", arr);
    }

    public JSONObject searchSecretaryJson(String query, String lang, int limit) {
        try {
            String q = query == null ? "" : query.trim();
            boolean isTh = lang != null && lang.toLowerCase(Locale.US).startsWith("th");
            List<CacheDb.CachedPhoto> rows = db.queryAllCachedPhotos(Math.max(1000, limit));
            SimpleDateFormat dtFmt = new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US);
            String[] rawTokens = q.isEmpty() ? new String[0] : q.split("\\s+");
            boolean matchAll = q.isEmpty() || "ทั้งหมด".equals(q) || "รูปทั้งหมด".equals(q) || "all".equalsIgnoreCase(q) || "all photos".equalsIgnoreCase(q);
            List<RegionBox> queryRegions = matchRegionsForQuery(q);
            List<String> fullPhraseTerms = expandSearchTerms(q);

            List<JSONObject> items = new ArrayList<>();
            LinkedHashMap<String, Integer> folderCounts = new LinkedHashMap<>();
            for (CacheDb.CachedPhoto cp : rows) {
                String activeP = (cp.destinationPath != null && !cp.destinationPath.isEmpty() && new File(cp.destinationPath).isFile())
                    ? cp.destinationPath : cp.filePath;
                File f = new File(activeP);
                String fname = f.getName();
                String dateStr = cp.capturedMs > 0 ? dtFmt.format(new Date(cp.capturedMs)) : "";
                String effLoc = cp.locationName == null ? "" : cp.locationName;
                if ((effLoc.trim().isEmpty() || effLoc.toUpperCase(Locale.US).startsWith("GPS "))
                        && cp.gpsLat != null && cp.gpsLon != null) {
                    String off = offlineResolveAddress(cp.gpsLat, cp.gpsLon, lang);
                    if (!off.isEmpty()) effLoc = off + " " + effLoc;
                }
                String haystack = (
                    cp.filePath + " " + cp.inputDir + " " + (cp.destinationPath == null ? "" : cp.destinationPath) + " "
                    + effLoc + " " + (cp.personLabels == null ? "" : cp.personLabels) + " "
                    + (cp.category == null ? "" : cp.category) + " " + (cp.blurType == null ? "" : cp.blurType) + " " + dateStr
                ).toLowerCase(Locale.US);

                boolean matched = matchAll;
                if (!matchAll) {
                    boolean gpsRegionHit = false;
                    if (!queryRegions.isEmpty() && cp.gpsLat != null && cp.gpsLon != null && (cp.gpsLat != 0.0 || cp.gpsLon != 0.0)) {
                        for (RegionBox rb : queryRegions) {
                            if (rb.contains(cp.gpsLat, cp.gpsLon)) {
                                gpsRegionHit = true;
                                break;
                            }
                        }
                    }
                    boolean phraseHit = gpsRegionHit;
                    if (!phraseHit && !queryRegions.isEmpty()) {
                        for (RegionBox rb : queryRegions) {
                            for (String al : rb.aliases) {
                                if (haystack.contains(al.toLowerCase(Locale.US))) {
                                    phraseHit = true;
                                    break;
                                }
                            }
                            if (phraseHit) break;
                        }
                    }
                    if (!phraseHit && fullPhraseTerms.size() > 1) {
                        for (String alt : fullPhraseTerms) {
                            if (haystack.contains(alt.toLowerCase(Locale.US))) {
                                phraseHit = true;
                                break;
                            }
                        }
                    }
                    // For multi-word queries matching a region + date/year (e.g. "California 2025"), verify non-location date tokens too
                    if (phraseHit && rawTokens.length > 1) {
                        for (String tok : rawTokens) {
                            if (tok.matches("(?:19|20|25)\\d{2}")) {
                                List<String> dtAlts = expandSearchTerms(tok);
                                boolean dtHit = false;
                                for (String da : dtAlts) {
                                    if (haystack.contains(da.toLowerCase(Locale.US))) { dtHit = true; break; }
                                }
                                if (!dtHit) { phraseHit = false; break; }
                            }
                        }
                    }
                    if (phraseHit) {
                        matched = true;
                    } else if (queryRegions.isEmpty()) {
                        matched = true;
                        for (String tok : rawTokens) {
                            if (tok.trim().isEmpty()) continue;
                            List<String> alts = expandSearchTerms(tok);
                            boolean tokHit = false;
                            for (String alt : alts) {
                                if (haystack.contains(alt.toLowerCase(Locale.US))) {
                                    tokHit = true;
                                    break;
                                }
                            }
                            if (!tokHit) { matched = false; break; }
                        }
                    }
                }
                if (!matched) continue;

                String folder = f.getParent() == null ? cp.inputDir : f.getParent();
                folderCounts.put(folder, folderCounts.getOrDefault(folder, 0) + 1);
                JSONObject itemJson = new JSONObject()
                    .put("path", cp.filePath)
                    .put("active_path", activeP)
                    .put("filename", fname)
                    .put("folder", folder)
                    .put("input_dir", cp.inputDir)
                    .put("captured_at", dateStr)
                    .put("file_size", cp.fileSize)
                    .put("width", cp.width)
                    .put("height", cp.height)
                    .put("sharpness", Math.round(cp.sharpness * 10.0) / 10.0)
                    .put("blur_type", cp.blurType == null || cp.blurType.isEmpty() ? "sharp" : cp.blurType)
                    .put("category", cp.category == null ? "" : cp.category)
                    .put("destination_path", cp.destinationPath == null ? "" : cp.destinationPath)
                    .put("location_name", cp.locationName == null ? "" : cp.locationName)
                    .put("person_labels", cp.personLabels == null || cp.personLabels.isEmpty() ? new JSONArray() : new JSONArray(Arrays.asList(cp.personLabels.split("\\s*,\\s*"))));
                if (cp.gpsLat != null) itemJson.put("gps_lat", cp.gpsLat);
                if (cp.gpsLon != null) itemJson.put("gps_lon", cp.gpsLon);
                items.add(itemJson);
                if (items.size() >= limit) break;
            }

            JSONArray foldersArr = new JSONArray();
            for (Map.Entry<String, Integer> e : folderCounts.entrySet()) {
                foldersArr.put(new JSONObject().put("folder", e.getKey()).put("total_count", e.getValue()));
                if (foldersArr.length() >= 10) break;
            }
            String reply;
            if (!items.isEmpty()) {
                reply = isTh
                    ? String.format(Locale.US, "พบ %d รูป จาก %d โฟลเดอร์ในคลังค่ะ", items.size(), folderCounts.size())
                    : String.format(Locale.US, "Found %d photos across %d folders.", items.size(), folderCounts.size());
            } else {
                reply = isTh
                    ? "ยังไม่พบรูปที่ตรงกับ \"" + q + "\" ในคลังที่สแกนไว้ค่ะ"
                    : "No indexed photos matched \"" + q + "\".";
            }
            return new JSONObject()
                .put("ok", true)
                .put("result_type", "photos")
                .put("reply", reply)
                .put("items", new JSONArray(items))
                .put("folders", foldersArr)
                .put("total", items.size())
                .put("quick_actions", new JSONArray());
        } catch (Exception e) {
            try {
                return new JSONObject().put("ok", false).put("error", String.valueOf(e.getMessage())).put("items", new JSONArray());
            } catch (Exception ignored) {
                return new JSONObject();
            }
        }
    }
}
