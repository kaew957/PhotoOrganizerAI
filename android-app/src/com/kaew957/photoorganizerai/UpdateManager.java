package com.kaew957.photoorganizerai;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;

/**
 * In-app self-updater supporting:
 * - GitHub Releases API (public or private repo with optional token)
 * - Custom JSON update manifest URL (e.g. home PC web_app.py /api/update-manifest over Wi-Fi/Tailscale)
 * - Manual or automatic check on startup & optional auto-download + installer launch
 * - Optional SHA-256 verification before launching Android Package Installer
 */
public class UpdateManager {

    private static final String PREFS = "photoai_updater";
    private static final String KEY_SOURCE_URL = "source_url";
    private static final String KEY_TOKEN = "auth_token";
    private static final String KEY_AUTO_CHECK = "auto_check";
    private static final String KEY_AUTO_DOWNLOAD = "auto_download";

    public static final String DEFAULT_SOURCE_URL =
        "https://api.github.com/repos/kaew957/PhotoOrganizerAI/releases/latest";

    public static final int MIN_COMPATIBLE_VERSION_CODE = 50;
    public static final String DEFAULT_REINSTALL_NOTICE =
        "เวอร์ชันนี้เปลี่ยนมาใช้ลายเซ็นดิจิทัล (Keystore) มาตรฐานใหม่ร่วมกันทั้งมือถือและ Windows — "
        + "กรุณาดาวน์โหลดไฟล์ APK ก่อน แล้วถอนการติดตั้งแอปเวอร์ชันเก่าออก 1 ครั้ง "
        + "จากนั้นเปิดไฟล์ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่ (หลังจากนี้จะอัปเดตทับได้ทันที)\n"
        + "This release migrates to a unified signing keystore across Android and Windows. "
        + "Please download the APK first, uninstall the previous version once, then open the downloaded APK "
        + "to install (future updates will install seamlessly in-place).";

    public static String buildVersionedApkName(String versionName) {
        String clean = (versionName != null)
            ? versionName.trim().replaceFirst("^[vV]", "").replaceAll("[^0-9A-Za-z._-]", "")
            : "";
        return clean.isEmpty() ? "PhotoOrganizerAI-update.apk" : ("PhotoOrganizerAI-v" + clean + ".apk");
    }

    public static boolean isReinstallRequired(int currentCode, int remoteCode, boolean requiresReinstall, int minCompatibleCode) {
        if (minCompatibleCode > 0) {
            return currentCode > 0 && currentCode < minCompatibleCode;
        }
        if (requiresReinstall) {
            return remoteCode <= 0 || (currentCode > 0 && currentCode < remoteCode);
        }
        return false;
    }

    private final Context context;
    private final SharedPreferences prefs;

    private volatile String downloadState = "idle"; // idle | downloading | ready | error
    private volatile int downloadPct = 0;
    private volatile String lastMessage = "";
    private volatile JSONObject latestRemote;

    public UpdateManager(Context context) {
        this.context = context.getApplicationContext();
        this.prefs = this.context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public int getCurrentVersionCode() {
        try {
            PackageInfo pi = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            if (Build.VERSION.SDK_INT >= 28) return (int) pi.getLongVersionCode();
            return pi.versionCode;
        } catch (Exception e) {
            return 1;
        }
    }

    public String getCurrentVersionName() {
        try {
            PackageInfo pi = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            return pi.versionName != null ? pi.versionName : "1.0.0";
        } catch (Exception e) {
            return "1.0.0";
        }
    }

    public boolean canInstallPackages() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            return context.getPackageManager().canRequestPackageInstalls();
        }
        return true;
    }

    public JSONObject getSettingsJson() throws Exception {
        JSONObject o = new JSONObject();
        o.put("current_version_code", getCurrentVersionCode());
        o.put("current_version_name", getCurrentVersionName());
        o.put("can_install_packages", canInstallPackages());
        o.put("source_url", prefs.getString(KEY_SOURCE_URL, DEFAULT_SOURCE_URL));
        o.put("has_token", !prefs.getString(KEY_TOKEN, "").isEmpty());
        o.put("auto_check", prefs.getBoolean(KEY_AUTO_CHECK, true));
        o.put("auto_download", prefs.getBoolean(KEY_AUTO_DOWNLOAD, false));
        o.put("download_state", downloadState);
        o.put("download_pct", downloadPct);
        o.put("last_message", lastMessage);
        o.put("latest", latestRemote != null ? latestRemote : JSONObject.NULL);
        boolean needsReinstall = false;
        if (latestRemote != null) {
            needsReinstall = isReinstallRequired(
                getCurrentVersionCode(),
                latestRemote.optInt("version_code", 0),
                latestRemote.optBoolean("requires_reinstall", false),
                latestRemote.optInt("min_compatible_version_code", 0)
            );
        }
        o.put("needs_reinstall", needsReinstall);
        return o;
    }

    public JSONObject saveSettings(JSONObject body) throws Exception {
        SharedPreferences.Editor ed = prefs.edit();
        if (body.has("source_url")) {
            String u = body.optString("source_url", "").trim();
            ed.putString(KEY_SOURCE_URL, u.isEmpty() ? DEFAULT_SOURCE_URL : u);
        }
        if (body.has("auth_token")) {
            String tok = body.optString("auth_token", "").trim();
            if (!"__KEEP__".equals(tok)) ed.putString(KEY_TOKEN, SecurityHelper.protectSecret(tok));
        }
        if (body.has("auto_check")) ed.putBoolean(KEY_AUTO_CHECK, body.optBoolean("auto_check", true));
        if (body.has("auto_download")) ed.putBoolean(KEY_AUTO_DOWNLOAD, body.optBoolean("auto_download", false));
        ed.apply();
        JSONObject r = getSettingsJson();
        r.put("ok", true);
        r.put("message", "บันทึกการตั้งค่าอัปเดตเรียบร้อย");
        return r;
    }

    public JSONObject checkForUpdate(String overrideUrl) throws Exception {
        JSONObject resp = new JSONObject();
        String urlStr = (overrideUrl != null && !overrideUrl.trim().isEmpty())
            ? overrideUrl.trim()
            : prefs.getString(KEY_SOURCE_URL, DEFAULT_SOURCE_URL);
        String token = SecurityHelper.unprotectSecret(prefs.getString(KEY_TOKEN, "")).trim();

        try {
            HttpURLConnection conn;
            if (urlStr.startsWith("https://")) {
                conn = SecurityHelper.openTrustedHttpsFollowingRedirects(
                    urlStr,
                    "PhotoOrganizerAI-Android/" + getCurrentVersionName(),
                    "application/vnd.github+json, application/json",
                    token,
                    10000,
                    12000
                );
            } else {
                conn = (HttpURLConnection) new URL(urlStr).openConnection();
                conn.setRequestMethod("GET");
                conn.setRequestProperty("User-Agent", "PhotoOrganizerAI-Android/" + getCurrentVersionName());
                conn.setRequestProperty("Accept", "application/vnd.github+json, application/json");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(12000);
            }

            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                String hint = (code == 404 && urlStr.contains("api.github.com"))
                    ? " (ยังไม่มี GitHub Release หรือ repo เป็น Private — ใส่ GitHub Token หรือใช้ URL จากโน้ตบุ้คบ้าน http://IP:8080/api/update-manifest แทนได้)"
                    : "";
                lastMessage = "เช็กอัปเดตไม่สำเร็จ (HTTP " + code + ")" + hint;
                resp.put("ok", false);
                resp.put("message", lastMessage);
                return resp;
            }

            String raw = readAll(conn.getInputStream());
            conn.disconnect();
            JSONObject doc = new JSONObject(raw);

            int remoteCode = 0;
            boolean hasExplicitVersionCode = false;
            String remoteName = "";
            String downloadUrl = "";
            String sha256 = "";
            String notes = "";
            boolean requiresReinstall = false;
            int minCompatibleVersionCode = 0;
            String reinstallNotice = "";

            if (doc.has("versionCode") || doc.has("version_code")) {
                // Direct PhotoOrganizerAI update-manifest JSON
                remoteCode = doc.optInt("versionCode", doc.optInt("version_code", 0));
                hasExplicitVersionCode = remoteCode > 0;
                remoteName = doc.optString("versionName", doc.optString("version_name", "")).replaceFirst("^v", "");
                downloadUrl = doc.optString("apkDownloadUrl", doc.optString("downloadUrl", doc.optString("download_url", "")));
                if (downloadUrl.startsWith("/")) {
                    URL base = new URL(urlStr);
                    downloadUrl = new URL(base, downloadUrl).toString();
                }
                sha256 = doc.optString("sha256", "");
                notes = doc.optString("notes", doc.optString("releaseNotes", ""));
                requiresReinstall = doc.optBoolean("requires_reinstall", doc.optBoolean("requiresReinstall", false));
                minCompatibleVersionCode = doc.optInt("min_compatible_version_code", doc.optInt("minCompatibleVersionCode", 0));
                reinstallNotice = doc.optString("reinstall_notice", doc.optString("reinstallNotice", ""));
            } else if (doc.has("tag_name")) {
                // GitHub Releases API JSON (compare strictly by semantic version!)
                remoteName = doc.optString("tag_name", "").replaceFirst("^v", "");
                notes = doc.optString("body", "");
                JSONArray assets = doc.optJSONArray("assets");
                if (assets != null) {
                    for (int i = 0; i < assets.length(); i++) {
                        JSONObject a = assets.getJSONObject(i);
                        String aname = a.optString("name", "").toLowerCase(Locale.US);
                        if (aname.endsWith(".apk")) {
                            downloadUrl = a.optString("browser_download_url", "");
                            if (!token.isEmpty()) {
                                // Private repo asset download requires API asset URL with Accept: application/octet-stream
                                downloadUrl = a.optString("url", downloadUrl);
                            }
                            break;
                        }
                    }
                }
            }

            int curCode = getCurrentVersionCode();
            String curName = getCurrentVersionName().replaceFirst("^v", "");
            int semverCmp = !remoteName.isEmpty() ? compareSemver(remoteName, curName) : 0;
            boolean hasUpdate;
            if (!remoteName.isEmpty()) {
                if (semverCmp > 0) {
                    hasUpdate = true;
                } else if (semverCmp < 0) {
                    hasUpdate = false;
                } else {
                    // Same versionName: only flag update if manifest has an explicit higher versionCode
                    hasUpdate = hasExplicitVersionCode && (remoteCode > curCode);
                }
            } else {
                hasUpdate = hasExplicitVersionCode && (remoteCode > curCode);
            }

            boolean needsReinstall = hasUpdate && isReinstallRequired(
                curCode,
                remoteCode,
                requiresReinstall,
                minCompatibleVersionCode
            );
            if (needsReinstall && reinstallNotice.trim().isEmpty()) {
                reinstallNotice = DEFAULT_REINSTALL_NOTICE;
            }

            JSONObject info = new JSONObject();
            info.put("version_code", remoteCode);
            info.put("version_name", remoteName);
            String apkFileName = doc.optString("apkFileName", doc.optString("apk_filename", "")).trim();
            if (apkFileName.isEmpty()) apkFileName = buildVersionedApkName(remoteName);
            info.put("apk_filename", apkFileName);
            info.put("download_url", downloadUrl);
            info.put("sha256", sha256);
            info.put("notes", notes);
            info.put("has_update", hasUpdate);
            info.put("requires_reinstall", requiresReinstall);
            info.put("min_compatible_version_code", minCompatibleVersionCode);
            info.put("reinstall_notice", reinstallNotice);
            info.put("needs_reinstall", needsReinstall);
            latestRemote = info;

            if (hasUpdate) {
                lastMessage = needsReinstall
                    ? "⚠️ พบเวอร์ชันใหม่ v" + remoteName + " (ปัจจุบัน v" + curName + ") — กรุณาดาวน์โหลด APK แล้วถอนการติดตั้งตัวเก่า 1 ครั้งก่อนติดตั้งใหม่"
                    : "พบเวอร์ชันใหม่ v" + remoteName + " (ปัจจุบัน v" + curName + ")";
            } else {
                lastMessage = "แอปเป็นเวอร์ชันล่าสุดแล้ว (v" + curName + ")";
            }

            resp.put("ok", true);
            resp.put("has_update", hasUpdate);
            resp.put("needs_reinstall", needsReinstall);
            resp.put("requires_reinstall", requiresReinstall);
            resp.put("min_compatible_version_code", minCompatibleVersionCode);
            resp.put("reinstall_notice", reinstallNotice);
            resp.put("current_version_code", curCode);
            resp.put("current_version_name", curName);
            resp.put("latest", info);
            resp.put("can_install_packages", canInstallPackages());
            resp.put("message", lastMessage);
            return resp;

        } catch (Exception exc) {
            lastMessage = "เช็กอัปเดตไม่สำเร็จ: " + SecurityHelper.redactSecrets(exc.getMessage());
            resp.put("ok", false);
            resp.put("message", lastMessage);
            return resp;
        }
    }

    public JSONObject downloadAndInstall(String overrideDownloadUrl, String expectedSha256) throws Exception {
        JSONObject resp = new JSONObject();
        String dlUrl = (overrideDownloadUrl != null && !overrideDownloadUrl.trim().isEmpty())
            ? overrideDownloadUrl.trim()
            : (latestRemote != null ? latestRemote.optString("download_url", "") : "");
        String wantSha = (expectedSha256 != null && !expectedSha256.trim().isEmpty())
            ? expectedSha256.trim().toLowerCase(Locale.US)
            : (latestRemote != null ? latestRemote.optString("sha256", "").trim().toLowerCase(Locale.US) : "");

        if (dlUrl.isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "ไม่พบลิงก์ดาวน์โหลด APK กรุณากดเช็กอัปเดตก่อน");
            return resp;
        }
        boolean needsReinstall = latestRemote != null && isReinstallRequired(
            getCurrentVersionCode(),
            latestRemote.optInt("version_code", 0),
            latestRemote.optBoolean("requires_reinstall", false),
            latestRemote.optInt("min_compatible_version_code", 0)
        );
        if (!needsReinstall && !canInstallPackages()) {
            resp.put("ok", false);
            resp.put("need_install_permission", true);
            resp.put("message", "กรุณาอนุญาตสิทธิ์ 'ติดตั้งแอปที่ไม่รู้จัก' ให้ PhotoOrganizerAI ก่อนครับ");
            return resp;
        }

        downloadState = "downloading";
        downloadPct = 0;
        lastMessage = "กำลังดาวน์โหลดไฟล์อัปเดต APK...";

        String token = SecurityHelper.unprotectSecret(prefs.getString(KEY_TOKEN, "")).trim();
        File outFile = ApkFileProvider.getUpdateApkFile(context);
        File tmpFile = new File(outFile.getParentFile(), "update.tmp.apk");

        try {
            HttpURLConnection conn = SecurityHelper.openTrustedHttpsFollowingRedirects(
                dlUrl,
                "PhotoOrganizerAI-Android/" + getCurrentVersionName(),
                dlUrl.contains("api.github.com") ? "application/octet-stream" : "*/*",
                token,
                15000,
                30000
            );

            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                downloadState = "error";
                lastMessage = "ดาวน์โหลด APK ไม่สำเร็จ (HTTP " + code + ")";
                resp.put("ok", false);
                resp.put("message", lastMessage);
                return resp;
            }

            long total = conn.getContentLengthLong();
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            long downloaded = 0;
            byte[] header4 = new byte[4];
            int headerRead = 0;

            try (InputStream in = conn.getInputStream(); FileOutputStream fos = new FileOutputStream(tmpFile)) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = in.read(buf)) > 0) {
                    if (headerRead < 4) {
                        int take = Math.min(4 - headerRead, n);
                        System.arraycopy(buf, 0, header4, headerRead, take);
                        headerRead += take;
                    }
                    md.update(buf, 0, n);
                    fos.write(buf, 0, n);
                    downloaded += n;
                    if (total > 0) {
                        downloadPct = (int) Math.min(100, (downloaded * 100L) / total);
                    }
                }
            }
            conn.disconnect();

            // Verify ZIP/APK magic bytes ("PK\x03\x04")
            if (headerRead < 4 || header4[0] != 0x50 || header4[1] != 0x4B || header4[2] != 0x03 || header4[3] != 0x04) {
                tmpFile.delete();
                downloadState = "error";
                lastMessage = "ไฟล์ที่ดาวน์โหลดไม่ใช่ไฟล์ APK ที่ถูกต้อง (บล็อกเพื่อความปลอดภัย)";
                resp.put("ok", false);
                resp.put("security_alert", true);
                resp.put("message", lastMessage);
                return resp;
            }

            String actualSha = bytesToHex(md.digest());
            if (!wantSha.isEmpty() && !wantSha.equals(actualSha)) {
                tmpFile.delete();
                downloadState = "error";
                lastMessage = "ตรวจสอบ SHA-256 ไม่ผ่าน (ไฟล์อาจเสียหายหรือถูกดัดแปลง)";
                resp.put("ok", false);
                resp.put("security_alert", true);
                resp.put("message", lastMessage);
                return resp;
            }

            if (outFile.exists()) outFile.delete();
            if (!tmpFile.renameTo(outFile)) {
                throw new Exception("ย้ายไฟล์ APK ไม่สำเร็จ");
            }

            downloadPct = 100;
            if (needsReinstall) {
                // Copy APK into public Download/ folder with versioned filename so it survives uninstalling the legacy-signed app
                String verFileName = (latestRemote != null && !latestRemote.optString("apk_filename", "").trim().isEmpty())
                    ? latestRemote.optString("apk_filename", "").trim()
                    : buildVersionedApkName(latestRemote != null ? latestRemote.optString("version_name", "") : "");
                String savedPath = copyToPublicDownloads(outFile, verFileName);
                String notice = (latestRemote != null && !latestRemote.optString("reinstall_notice", "").trim().isEmpty())
                    ? latestRemote.optString("reinstall_notice", "")
                    : DEFAULT_REINSTALL_NOTICE;
                downloadState = "ready_reinstall";
                lastMessage = "ดาวน์โหลด APK เรียบร้อยแล้วที่ " + savedPath
                    + " — กรุณากดเปิด App Info เพื่อถอนการติดตั้งตัวเก่า 1 ครั้ง แล้วเปิดไฟล์นี้เพื่อติดตั้งใหม่";
                resp.put("ok", true);
                resp.put("requires_reinstall", true);
                resp.put("needs_reinstall", true);
                resp.put("apk_filename", verFileName);
                resp.put("saved_path", savedPath);
                resp.put("reinstall_notice", notice);
                resp.put("sha256", actualSha);
                resp.put("message", lastMessage);
                return resp;
            }

            downloadState = "ready";
            lastMessage = "ดาวน์โหลดเรียบร้อย กำลังเปิดหน้าติดตั้งอัปเดต...";

            launchApkInstaller();

            resp.put("ok", true);
            resp.put("requires_reinstall", false);
            resp.put("needs_reinstall", false);
            resp.put("sha256", actualSha);
            resp.put("message", lastMessage);
            return resp;

        } catch (SecurityException sexc) {
            if (tmpFile.exists()) tmpFile.delete();
            downloadState = "error";
            lastMessage = "บล็อกการอัปเดตที่ไม่ปลอดภัย: " + SecurityHelper.redactSecrets(sexc.getMessage());
            resp.put("ok", false);
            resp.put("security_alert", true);
            resp.put("message", lastMessage);
            return resp;
        } catch (Exception exc) {
            if (tmpFile.exists()) tmpFile.delete();
            downloadState = "error";
            lastMessage = "อัปเดตไม่สำเร็จ: " + SecurityHelper.redactSecrets(exc.getMessage());
            resp.put("ok", false);
            resp.put("message", lastMessage);
            return resp;
        }
    }

    private String copyToPublicDownloads(File srcApk, String fileName) {
        // Prefer direct write to public Download folder when accessible
        try {
            File pubDir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (pubDir != null && (pubDir.exists() || pubDir.mkdirs())) {
                File dest = new File(pubDir, fileName);
                try (FileInputStream in = new FileInputStream(srcApk);
                     FileOutputStream out = new FileOutputStream(dest)) {
                    byte[] buf = new byte[32768];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                }
                return dest.getAbsolutePath();
            }
        } catch (Exception ignored) {}

        // Fallback to MediaStore.Downloads on Android 10+ (API 29+)
        if (Build.VERSION.SDK_INT >= 29) {
            try {
                ContentResolver resolver = context.getContentResolver();
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
                values.put(MediaStore.Downloads.MIME_TYPE, "application/vnd.android.package-archive");
                values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri != null) {
                    try (FileInputStream in = new FileInputStream(srcApk);
                         OutputStream out = resolver.openOutputStream(uri)) {
                        if (out != null) {
                            byte[] buf = new byte[32768];
                            int n;
                            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                        }
                    }
                    return "Download/" + fileName;
                }
            } catch (Exception ignored) {}
        }
        return srcApk.getAbsolutePath();
    }

    public void launchApkInstaller() {
        Intent intent = new Intent(Intent.ACTION_VIEW);
        Uri apkUri;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            apkUri = ApkFileProvider.UPDATE_APK_URI;
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } else {
            apkUri = Uri.fromFile(ApkFileProvider.getUpdateApkFile(context));
        }
        intent.setDataAndType(apkUri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        context.startActivity(intent);
    }

    private static String readAll(InputStream in) throws Exception {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) baos.write(buf, 0, n);
        return baos.toString("UTF-8");
    }

    private static String bytesToHex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) sb.append(String.format(Locale.US, "%02x", x & 0xFF));
        return sb.toString();
    }

    private static int parseVersionCodeFromSemver(String v) {
        try {
            String[] p = v.split("\\.");
            int major = p.length > 0 ? Integer.parseInt(p[0].replaceAll("[^0-9]", "")) : 0;
            int minor = p.length > 1 ? Integer.parseInt(p[1].replaceAll("[^0-9]", "")) : 0;
            int patch = p.length > 2 ? Integer.parseInt(p[2].replaceAll("[^0-9]", "")) : 0;
            return major * 10000 + minor * 100 + patch;
        } catch (Exception e) {
            return 0;
        }
    }

    private static int compareSemver(String a, String b) {
        String[] pa = a.split("\\.");
        String[] pb = b.split("\\.");
        int n = Math.max(pa.length, pb.length);
        for (int i = 0; i < n; i++) {
            int va = i < pa.length ? parseIntSafe(pa[i]) : 0;
            int vb = i < pb.length ? parseIntSafe(pb[i]) : 0;
            if (va != vb) return Integer.compare(va, vb);
        }
        return 0;
    }

    private static int parseIntSafe(String s) {
        try { return Integer.parseInt(s.replaceAll("[^0-9]", "")); } catch (Exception e) { return 0; }
    }
}
