package com.kaew957.photoorganizerai;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class ScanService extends Service {

    public static final int PORT = 18080;
    private static final String CHANNEL_ID = "photo_organizer_scan";
    private static final int NOTIF_ID = 1001;

    private PhotoEngine engine;
    private ServerSocket serverSocket;
    private ExecutorService pool;
    private Thread acceptThread;
    private volatile boolean running = false;
    private PowerManager.WakeLock wakeLock;
    private byte[] cachedIndexHtml;
    private long lastNotifMs = 0L;

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
        cachedIndexHtml = readAssetBytes("index.html");
        engine = new PhotoEngine(this);
        engine.setProgressListener(new PhotoEngine.ProgressListener() {
            @Override
            public void onNotificationUpdate(String title, String text, int progressPct, boolean ongoing) {
                updateWakeLock(ongoing);
                long now = System.currentTimeMillis();
                if (!ongoing || (now - lastNotifMs) >= 700) {
                    lastNotifMs = now;
                    NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
                    if (nm != null) {
                        nm.notify(NOTIF_ID, buildNotification(title, text, progressPct, ongoing));
                    }
                }
            }
        });
        startAsForeground("พร้อมใช้งาน — แตะเพื่อเปิดแอป", 0, false);
        startHttpServer();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (!running) startHttpServer();
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onDestroy() {
        running = false;
        updateWakeLock(false);
        try {
            if (serverSocket != null) serverSocket.close();
        } catch (IOException ignored) {}
        if (pool != null) pool.shutdownNow();
        super.onDestroy();
    }

    private void updateWakeLock(boolean acquire) {
        try {
            if (acquire) {
                if (wakeLock == null) {
                    PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
                    if (pm != null) {
                        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PhotoOrganizerAI:ScanLock");
                    }
                }
                if (wakeLock != null && !wakeLock.isHeld()) {
                    wakeLock.acquire(60 * 60 * 1000L);
                }
            } else if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
        } catch (Exception ignored) {}
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(
                CHANNEL_ID,
                "PhotoOrganizerAI Background Scan",
                NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("แสดงสถานะการสแกนรูปภาพเบื้องหลังไม่ให้ระบบปิดแอป");
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification(String title, String text, int pct, boolean ongoing) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) piFlags |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent pi = PendingIntent.getActivity(this, 0, openIntent, piFlags);

        Notification.Builder b = (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
            ? new Notification.Builder(this, CHANNEL_ID)
            : new Notification.Builder(this);

        b.setContentTitle(title)
         .setContentText(text)
         .setSmallIcon(android.R.drawable.ic_menu_gallery)
         .setContentIntent(pi)
         .setOnlyAlertOnce(true)
         .setOngoing(ongoing);
        if (ongoing) {
            b.setProgress(100, pct, pct <= 0);
        }
        return b.build();
    }

    private void startAsForeground(String text, int pct, boolean ongoing) {
        Notification n = buildNotification("PhotoOrganizerAI", text, pct, ongoing);
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIF_ID, n);
        }
    }

    private byte[] readAssetBytes(String name) {
        try (InputStream is = getAssets().open(name);
             ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
            byte[] buf = new byte[16384];
            int n;
            while ((n = is.read(buf)) > 0) baos.write(buf, 0, n);
            return baos.toByteArray();
        } catch (IOException e) {
            return ("<h1>Error loading UI: " + e.getMessage() + "</h1>").getBytes(StandardCharsets.UTF_8);
        }
    }

    private void startHttpServer() {
        running = true;
        pool = Executors.newFixedThreadPool(8);
        acceptThread = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    serverSocket = new ServerSocket(PORT, 64, InetAddress.getByName("127.0.0.1"));
                    while (running) {
                        final Socket sock = serverSocket.accept();
                        pool.submit(new Runnable() {
                            @Override
                            public void run() {
                                handleClient(sock);
                            }
                        });
                    }
                } catch (IOException ignored) {}
            }
        }, "LocalHttpAccept");
        acceptThread.start();
    }

    private void handleClient(Socket sock) {
        try (Socket s = sock) {
            s.setSoTimeout(15000);
            BufferedInputStream in = new BufferedInputStream(s.getInputStream());
            OutputStream out = s.getOutputStream();

            String requestLine = readLine(in);
            if (requestLine == null || requestLine.isEmpty()) return;
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) return;
            String method = parts[0].toUpperCase(Locale.US);
            String fullTarget = parts[1];

            int contentLength = 0;
            String headerLine;
            while ((headerLine = readLine(in)) != null && !headerLine.isEmpty()) {
                int colon = headerLine.indexOf(':');
                if (colon > 0) {
                    String k = headerLine.substring(0, colon).trim().toLowerCase(Locale.US);
                    String v = headerLine.substring(colon + 1).trim();
                    if ("content-length".equals(k)) {
                        try { contentLength = Integer.parseInt(v); } catch (Exception ignored) {}
                    }
                }
            }

            byte[] bodyBytes = new byte[0];
            if (contentLength > 0 && contentLength < 10 * 1024 * 1024) {
                bodyBytes = new byte[contentLength];
                int read = 0;
                while (read < contentLength) {
                    int n = in.read(bodyBytes, read, contentLength - read);
                    if (n < 0) break;
                    read += n;
                }
            }

            String path = fullTarget;
            String query = "";
            int qIdx = fullTarget.indexOf('?');
            if (qIdx >= 0) {
                path = fullTarget.substring(0, qIdx);
                query = fullTarget.substring(qIdx + 1);
            }
            Map<String, String> qs = parseQuery(query);

            if ("GET".equals(method)) {
                handleGet(path, qs, out);
            } else if ("POST".equals(method)) {
                String bodyStr = new String(bodyBytes, StandardCharsets.UTF_8);
                JSONObject json = bodyStr.trim().isEmpty() ? new JSONObject() : new JSONObject(bodyStr);
                handlePost(path, json, out);
            } else {
                sendJson(out, 405, new JSONObject().put("error", "method not allowed"));
            }
        } catch (Exception e) {
            try {
                OutputStream out = sock.getOutputStream();
                JSONObject err = new JSONObject();
                err.put("ok", false);
                err.put("error", e.getMessage() != null ? e.getMessage() : e.toString());
                sendJson(out, 500, err);
            } catch (Exception ignored) {}
        }
    }

    private void handleGet(String path, Map<String, String> qs, OutputStream out) throws Exception {
        if ("/".equals(path) || "/index.html".equals(path)) {
            sendBytes(out, 200, "text/html; charset=utf-8", cachedIndexHtml, "no-store");
            return;
        }
        if ("/api/health".equals(path)) {
            sendJson(out, 200, new JSONObject().put("ok", true).put("service", "PhotoOrganizerAI-Android"));
            return;
        }
        if ("/api/quick-folders".equals(path)) {
            sendJson(out, 200, engine.getQuickFoldersJson());
            return;
        }
        if ("/api/browse".equals(path)) {
            sendJson(out, 200, engine.browseJson(qs.get("path")));
            return;
        }
        if ("/api/status".equals(path)) {
            sendJson(out, 200, engine.getStatusJson());
            return;
        }
        if ("/api/resume".equals(path)) {
            sendJson(out, 200, engine.getResumeJson(qs.get("input_dir")));
            return;
        }
        if ("/api/gallery".equals(path)) {
            String cat = qs.containsKey("category") ? qs.get("category") : PhotoEngine.CAT_BLUR;
            int page = parseInt(qs.get("page"), 1);
            int pageSize = parseInt(qs.get("page_size"), 60);
            sendJson(out, 200, engine.getGalleryJson(cat, page, pageSize));
            return;
        }
        if ("/api/trash".equals(path)) {
            sendJson(out, 200, engine.getTrashJson());
            return;
        }
        if ("/api/history".equals(path)) {
            sendJson(out, 200, engine.getHistoryJson(qs.get("q")));
            return;
        }
        if ("/api/thumb".equals(path)) {
            String fp = qs.get("path");
            int size = parseInt(qs.get("size"), 320);
            byte[] jpeg = engine.getThumbnailBytes(fp, size);
            if (jpeg == null) {
                sendJson(out, 404, new JSONObject().put("error", "not found"));
            } else {
                sendBytes(out, 200, "image/jpeg", jpeg, "private, max-age=300");
            }
            return;
        }
        sendJson(out, 404, new JSONObject().put("error", "not found"));
    }

    private void handlePost(String path, JSONObject body, OutputStream out) throws Exception {
        if ("/api/scan/start".equals(path)) {
            JSONObject r = engine.startScan(body);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/scan/pause".equals(path)) {
            engine.pauseScan();
            sendJson(out, 200, new JSONObject().put("ok", true));
            return;
        }
        if ("/api/scan/resume".equals(path)) {
            engine.resumeScan();
            sendJson(out, 200, new JSONObject().put("ok", true));
            return;
        }
        if ("/api/scan/stop".equals(path)) {
            engine.stopScan();
            sendJson(out, 200, new JSONObject().put("ok", true));
            return;
        }
        if ("/api/scan/rescan".equals(path)) {
            JSONObject r = engine.rescan(body);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cache/clear".equals(path)) {
            JSONObject r = engine.clearCacheJson(body.optString("input_dir", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/history/load".equals(path)) {
            JSONObject r = engine.loadSessionIntoWorkspace(body.optLong("session_id", 0));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/gallery/select".equals(path)) {
            JSONArray keys = body.optJSONArray("keys");
            if (keys == null) keys = new JSONArray();
            sendJson(out, 200, engine.toggleSelection(body.optString("category", ""), keys, body.optBoolean("checked", true)));
            return;
        }
        if ("/api/gallery/select-all".equals(path)) {
            sendJson(out, 200, engine.selectAllCategory(body.optString("category", ""), body.optBoolean("select", true)));
            return;
        }
        if ("/api/gallery/action".equals(path)) {
            JSONObject r = engine.performGalleryAction(body.optString("category", ""), body.optString("action", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/trash/restore".equals(path)) {
            JSONArray ids = body.optJSONArray("trash_ids");
            if (ids == null) ids = new JSONArray();
            sendJson(out, 200, engine.restoreTrash(ids));
            return;
        }
        if ("/api/trash/empty".equals(path)) {
            sendJson(out, 200, engine.emptyTrash());
            return;
        }
        sendJson(out, 404, new JSONObject().put("error", "not found"));
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        int prev = -1, cur;
        while ((cur = in.read()) != -1) {
            if (cur == '\n') break;
            if (prev == '\r') baos.write('\r');
            if (cur != '\r') baos.write(cur);
            prev = cur;
        }
        if (cur == -1 && baos.size() == 0) return null;
        return baos.toString("UTF-8");
    }

    private static Map<String, String> parseQuery(String q) {
        Map<String, String> map = new HashMap<>();
        if (q == null || q.isEmpty()) return map;
        for (String pair : q.split("&")) {
            int eq = pair.indexOf('=');
            try {
                if (eq > 0) {
                    String k = URLDecoder.decode(pair.substring(0, eq), "UTF-8");
                    String v = URLDecoder.decode(pair.substring(eq + 1), "UTF-8");
                    map.put(k, v);
                } else if (!pair.isEmpty()) {
                    map.put(URLDecoder.decode(pair, "UTF-8"), "");
                }
            } catch (Exception ignored) {}
        }
        return map;
    }

    private static int parseInt(String s, int def) {
        if (s == null || s.isEmpty()) return def;
        try { return Integer.parseInt(s); } catch (Exception e) { return def; }
    }

    private static void sendJson(OutputStream out, int code, JSONObject obj) throws IOException {
        sendBytes(out, code, "application/json; charset=utf-8", obj.toString().getBytes(StandardCharsets.UTF_8), "no-store");
    }

    private static void sendBytes(OutputStream out, int code, String contentType, byte[] data, String cacheControl) throws IOException {
        String reason = (code == 200) ? "OK" : (code == 400 ? "Bad Request" : (code == 404 ? "Not Found" : "Error"));
        String headers =
            "HTTP/1.1 " + code + " " + reason + "\r\n" +
            "Content-Type: " + contentType + "\r\n" +
            "Content-Length: " + data.length + "\r\n" +
            "Cache-Control: " + cacheControl + "\r\n" +
            "Connection: close\r\n\r\n";
        out.write(headers.getBytes(StandardCharsets.US_ASCII));
        out.write(data);
        out.flush();
    }
}
