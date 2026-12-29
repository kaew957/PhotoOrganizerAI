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

import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

public class ScanService extends Service {

    public static final int PORT = 18080;
    private static final String CHANNEL_ID = "photo_organizer_scan";
    private static final int NOTIF_ID = 1001;
    private static final int MAX_SSE_CLIENTS = 8;
    private static final int PIN_MAX_FAILURES = 5;
    private static final long PIN_LOCKOUT_MS = 60_000L;
    private static volatile String sessionToken = "";

    public static synchronized String getOrCreateSessionToken() {
        if (sessionToken == null || sessionToken.isEmpty()) {
            byte[] buf = new byte[24];
            new SecureRandom().nextBytes(buf);
            sessionToken = Base64.encodeToString(buf, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
        }
        return sessionToken;
    }

    private PhotoEngine engine;
    private CachePrewarmer cachePrewarmer;
    private CloudManager cloudManager;
    private GuideHelper guideHelper;
    private BluetoothHelper btHelper;
    private WifiDiscoveryHelper wifiDiscovery;
    private UpdateManager updateManager;
    private ServerSocket serverSocket;
    private ExecutorService pool;
    private Thread acceptThread;
    private volatile boolean running = false;
    private volatile boolean lanEnabled = false;
    private final AtomicInteger activeSseClients = new AtomicInteger(0);
    private final String lanPin = String.format(Locale.US, "%06d", new SecureRandom().nextInt(1000000));
    private final ConcurrentHashMap<String, long[]> pinFailures = new ConcurrentHashMap<>();
    private PowerManager.WakeLock wakeLock;
    private byte[] cachedIndexHtml;
    private byte[] cachedAppleIcon;
    private long lastNotifMs = 0L;

    @Override
    public void onCreate() {
        super.onCreate();
        getOrCreateSessionToken();
        createNotificationChannel();
        cachedIndexHtml = readAssetBytes("index.html");
        cachedAppleIcon = readAssetBytes("apple-touch-icon.png");
        engine = new PhotoEngine(this);
        cloudManager = new CloudManager(this);
        guideHelper = new GuideHelper(this);
        engine.setCloudManager(cloudManager);
        btHelper = new BluetoothHelper(this);
        wifiDiscovery = new WifiDiscoveryHelper(this);
        updateManager = new UpdateManager(this);
        wifiDiscovery.startDiscovery();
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
        cachePrewarmer = new CachePrewarmer(this, engine);
        cachePrewarmer.start();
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
        if (cachePrewarmer != null) cachePrewarmer.stop();
        updateWakeLock(false);
        if (cloudManager != null) cloudManager.close();
        if (btHelper != null) btHelper.stopServer();
        if (wifiDiscovery != null) wifiDiscovery.shutdown();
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

    private synchronized void startHttpServer() {
        stopHttpServerOnly();
        running = true;
        if (pool == null || pool.isShutdown()) {
            pool = Executors.newCachedThreadPool();
        }
        final String bindHost = lanEnabled ? "0.0.0.0" : "127.0.0.1";
        acceptThread = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    ServerSocket ss = new ServerSocket();
                    ss.setReuseAddress(true);
                    ss.bind(new java.net.InetSocketAddress(InetAddress.getByName(bindHost), PORT), 64);
                    serverSocket = ss;
                    while (running) {
                        final Socket sock = ss.accept();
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

    private synchronized void stopHttpServerOnly() {
        running = false;
        if (cachePrewarmer != null) cachePrewarmer.stop();
        try {
            if (serverSocket != null) {
                serverSocket.close();
                serverSocket = null;
            }
        } catch (IOException ignored) {}
    }

    private JSONObject buildConnectInfoJson() throws Exception {
        String wifiIp = "";
        String tsIp = "";
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            while (ifaces != null && ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                if (!nif.isUp() || nif.isLoopback()) continue;
                Enumeration<InetAddress> addrs = nif.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress addr = addrs.nextElement();
                    if (!(addr instanceof Inet4Address)) continue;
                    String ip = addr.getHostAddress();
                    if (ip == null || ip.startsWith("127.")) continue;
                    if (ip.startsWith("100.")) {
                        if (tsIp.isEmpty()) tsIp = ip;
                    } else if (ip.startsWith("192.168.") || ip.startsWith("10.") || ip.startsWith("172.")) {
                        if (wifiIp.isEmpty()) wifiIp = ip;
                    }
                }
            }
        } catch (Exception ignored) {}

        JSONArray urls = new JSONArray();
        if (!wifiIp.isEmpty()) urls.put("http://" + wifiIp + ":" + PORT);
        if (!tsIp.isEmpty()) urls.put("http://" + tsIp + ":" + PORT);

        JSONObject o = new JSONObject();
        o.put("lan_enabled", lanEnabled);
        o.put("port", PORT);
        o.put("pin", lanPin);
        o.put("wifi_ip", wifiIp);
        o.put("tailscale_ip", tsIp);
        o.put("urls", urls);
        o.put("upload_dir", PhotoEngine.externalImportRoot().getAbsolutePath());
        return o;
    }

    private void handleClient(Socket sock) {
        try (Socket s = sock) {
            s.setSoTimeout(30000);
            BufferedInputStream in = new BufferedInputStream(s.getInputStream());
            OutputStream out = s.getOutputStream();

            String requestLine = readLine(in);
            if (requestLine == null || requestLine.isEmpty()) return;
            int sp1 = requestLine.indexOf(' ');
            if (sp1 <= 0) return;
            int sp2 = requestLine.lastIndexOf(' ');
            String method = requestLine.substring(0, sp1).toUpperCase(Locale.US);
            String fullTarget = (sp2 > sp1) ? requestLine.substring(sp1 + 1, sp2) : requestLine.substring(sp1 + 1);

            int contentLength = 0;
            boolean isChunked = false;
            boolean expectContinue = false;
            String reqPin = "";
            String cookiePin = "";
            String reqSessionToken = "";
            String hostHeader = "";
            String originHeader = "";
            String headerLine;
            while ((headerLine = readLine(in)) != null && !headerLine.isEmpty()) {
                int colon = headerLine.indexOf(':');
                if (colon > 0) {
                    String k = headerLine.substring(0, colon).trim().toLowerCase(Locale.US);
                    String v = headerLine.substring(colon + 1).trim();
                    if ("content-length".equals(k)) {
                        try { contentLength = Integer.parseInt(v); } catch (Exception ignored) {}
                    } else if ("transfer-encoding".equals(k)) {
                        if (v.toLowerCase(Locale.US).contains("chunked")) isChunked = true;
                    } else if ("expect".equals(k)) {
                        if (v.toLowerCase(Locale.US).contains("100-continue")) expectContinue = true;
                    } else if ("x-app-pin".equals(k)) {
                        reqPin = v;
                    } else if ("x-session-token".equals(k)) {
                        reqSessionToken = v;
                    } else if ("host".equals(k)) {
                        hostHeader = v;
                    } else if ("origin".equals(k)) {
                        originHeader = v;
                    } else if ("cookie".equals(k)) {
                        for (String part : v.split(";")) {
                            String kv = part.trim();
                            if (kv.startsWith("photoai_pin=")) {
                                cookiePin = kv.substring("photoai_pin=".length()).trim();
                            }
                        }
                    }
                }
            }

            if (hostHeader.isEmpty() || !isAllowedHost(hostHeader)) {
                sendJson(out, 403, new JSONObject().put("ok", false).put("error", "forbidden host"));
                return;
            }
            if ("POST".equals(method) && !originHeader.isEmpty() && !isAllowedOrigin(originHeader)) {
                sendJson(out, 403, new JSONObject().put("ok", false).put("error", "forbidden origin"));
                return;
            }

            String path = fullTarget;
            String query = "";
            int qIdx = fullTarget.indexOf('?');
            if (qIdx >= 0) {
                path = fullTarget.substring(0, qIdx);
                query = fullTarget.substring(qIdx + 1);
            }
            Map<String, String> qs = parseQuery(query);
            if (reqPin.isEmpty() && qs.containsKey("pin")) {
                reqPin = qs.get("pin");
            }
            if (reqPin.isEmpty() && !cookiePin.isEmpty()) {
                reqPin = cookiePin;
            }
            if (reqSessionToken.isEmpty() && qs.containsKey("token")) {
                reqSessionToken = qs.get("token");
            }

            // Loopback (127.0.0.1) API requests require per-process Session Token; remote LAN devices require 6-digit PIN with rate limiting
            InetAddress remoteAddr = s.getInetAddress();
            boolean isLocal = remoteAddr != null && remoteAddr.isLoopbackAddress();
            if (path.startsWith("/api/") && !"/api/health".equals(path)) {
                if (isLocal) {
                    if (!constantTimeEquals(getOrCreateSessionToken(), reqSessionToken)) {
                        sendJson(out, 401, new JSONObject().put("ok", false).put("error", "unauthorized"));
                        return;
                    }
                } else {
                    String clientIp = remoteAddr != null ? remoteAddr.getHostAddress() : "unknown";
                    long nowMs = System.currentTimeMillis();
                    if (isPinRateLimited(clientIp, nowMs)) {
                        sendJson(out, 429, new JSONObject().put("ok", false).put("error", "too many failed PIN attempts, try again later"));
                        return;
                    }
                    if (!constantTimeEquals(lanPin, reqPin)) {
                        boolean lockedNow = recordPinFailure(clientIp, reqPin, nowMs);
                        if (lockedNow) {
                            sendJson(out, 429, new JSONObject().put("ok", false).put("error", "too many failed PIN attempts, try again later"));
                        } else {
                            sendJson(out, 401, new JSONObject().put("ok", false).put("pin_required", true));
                        }
                        return;
                    }
                    pinFailures.remove(clientIp);
                }
            }

            if (expectContinue) {
                out.write("HTTP/1.1 100 Continue\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
                out.flush();
            }

            byte[] bodyBytes = new byte[0];
            if (isChunked) {
                bodyBytes = readChunkedBody(in, 80 * 1024 * 1024);
            } else if (contentLength > 0 && contentLength <= 80 * 1024 * 1024) {
                bodyBytes = new byte[contentLength];
                int read = 0;
                while (read < contentLength) {
                    int n = in.read(bodyBytes, read, contentLength - read);
                    if (n < 0) break;
                    read += n;
                }
                if (read < contentLength) {
                    byte[] trimmed = new byte[read];
                    System.arraycopy(bodyBytes, 0, trimmed, 0, read);
                    bodyBytes = trimmed;
                }
            }

            if ("GET".equals(method)) {
                handleGet(path, qs, out);
            } else if ("POST".equals(method)) {
                if ("/api/external/upload".equals(path)) {
                    if (bodyBytes.length == 0) {
                        sendJson(out, 400, new JSONObject().put("ok", false).put("message", "ไม่พบข้อมูลไฟล์รูปภาพ (0 bytes)"));
                        return;
                    }
                    JSONObject r = engine.saveUploadedPhoto(
                        qs.get("device"),
                        qs.get("folder"),
                        qs.get("filename"),
                        bodyBytes
                    );
                    sendJson(out, 200, r);
                    return;
                }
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
            String extraHeaders = null;
            if (lanPin.equals(qs.get("pin"))) {
                extraHeaders = "Set-Cookie: photoai_pin=" + lanPin + "; Path=/; SameSite=Lax\r\n";
            }
            sendBytes(out, 200, "text/html; charset=utf-8", cachedIndexHtml, "no-store", extraHeaders);
            return;
        }
        if ("/apple-touch-icon.png".equals(path)) {
            sendBytes(out, 200, "image/png", cachedAppleIcon, "public, max-age=86400");
            return;
        }
        if ("/icon.svg".equals(path)) {
            byte[] svg = (
                "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 128 128\">" +
                "<defs>" +
                "<linearGradient id=\"g1\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\"><stop offset=\"0%\" stop-color=\"#2563EB\"/><stop offset=\"100%\" stop-color=\"#38BDF8\"/></linearGradient>" +
                "<linearGradient id=\"g2\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\"><stop offset=\"0%\" stop-color=\"#7C3AED\"/><stop offset=\"100%\" stop-color=\"#EC4899\"/></linearGradient>" +
                "<linearGradient id=\"g3\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\"><stop offset=\"0%\" stop-color=\"#F59E0B\"/><stop offset=\"100%\" stop-color=\"#EF4444\"/></linearGradient>" +
                "<linearGradient id=\"g4\" x1=\"0\" y1=\"0\" x2=\"1\" y2=\"1\"><stop offset=\"0%\" stop-color=\"#10B981\"/><stop offset=\"100%\" stop-color=\"#06B6D4\"/></linearGradient>" +
                "</defs>" +
                "<rect width=\"128\" height=\"128\" rx=\"30\" fill=\"#0F172A\"/>" +
                "<path d=\"M64 16 C82 16 96 30 96 48 C96 58 88 64 76 64 L64 64 L64 28 Z\" fill=\"url(#g1)\"/>" +
                "<path d=\"M112 64 C112 82 98 96 80 96 C70 96 64 88 64 76 L64 64 L100 64 Z\" fill=\"url(#g2)\"/>" +
                "<path d=\"M64 112 C46 112 32 98 32 80 C32 70 40 64 52 64 L64 64 L64 100 Z\" fill=\"url(#g3)\"/>" +
                "<path d=\"M16 64 C16 46 30 32 48 32 C58 32 64 40 64 52 L64 64 L28 64 Z\" fill=\"url(#g4)\"/>" +
                "<circle cx=\"64\" cy=\"64\" r=\"18\" fill=\"#0F172A\" opacity=\"0.82\"/>" +
                "<path d=\"M64 43 L68.8 59.2 L85 64 L68.8 68.8 L64 85 L59.2 68.8 L43 64 L59.2 59.2 Z\" fill=\"#FFFFFF\"/>" +
                "</svg>"
            ).getBytes(StandardCharsets.UTF_8);
            sendBytes(out, 200, "image/svg+xml; charset=utf-8", svg, "public, max-age=86400");
            return;
        }
        if ("/manifest.json".equals(path)) {
            byte[] mf = ("{\"name\":\"PhotoOrganizerAI\",\"short_name\":\"PhotoAI\",\"start_url\":\"/\",\"display\":\"standalone\",\"background_color\":\"#0F172A\",\"theme_color\":\"#2563EB\",\"icons\":[{\"src\":\"/icon.svg\",\"sizes\":\"any\",\"type\":\"image/svg+xml\"},{\"src\":\"/apple-touch-icon.png\",\"sizes\":\"180x180\",\"type\":\"image/png\"}]}").getBytes(StandardCharsets.UTF_8);
            sendBytes(out, 200, "application/manifest+json; charset=utf-8", mf, "public, max-age=3600");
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
        if ("/api/folder/full-count".equals(path)) {
            JSONObject res = engine.getFullFolderCountJson(qs.get("path"));
            int st = res.optBoolean("ok", false) ? 200 : ("forbidden_path".equals(res.optString("error")) ? 403 : 404);
            sendJson(out, st, res);
            return;
        }
        if ("/api/browse".equals(path)) {
            String fc = qs.get("full_count");
            boolean fullCount = "1".equals(fc) || "true".equalsIgnoreCase(fc) || "yes".equalsIgnoreCase(fc);
            JSONObject res = engine.browseJson(qs.get("path"), fullCount);
            int st = "forbidden_path".equals(res.optString("error")) ? 403 : 200;
            sendJson(out, st, res);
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
        if ("/api/resume/latest".equals(path)) {
            sendJson(out, 200, engine.getLatestUnfinishedCheckpointJson());
            return;
        }
        if ("/api/wishlist".equals(path)) {
            sendJson(out, 200, getWishlistJson());
            return;
        }
        if ("/api/secretary/profile".equals(path)) {
            sendJson(out, 200, getSecretaryProfileJson());
            return;
        }
        if ("/api/collections/overview".equals(path)) {
            String colLang = qs.containsKey("lang") ? qs.get("lang") : "en";
            sendJson(out, 200, engine.buildCollectionsOverviewJson(colLang));
            return;
        }
        if ("/api/gallery".equals(path)) {
            String cat = qs.containsKey("category") ? qs.get("category") : PhotoEngine.CAT_BLUR;
            int page = parseInt(qs.get("page"), 1);
            int pageSize = parseInt(qs.get("page_size"), 60);
            String blurType = qs.containsKey("blur_type") ? qs.get("blur_type") : "all";
            sendJson(out, 200, engine.getGalleryJson(cat, page, pageSize, blurType));
            return;
        }
        if ("/api/gallery/checked".equals(path)) {
            String cat = qs.containsKey("category") ? qs.get("category") : PhotoEngine.CAT_BLUR;
            sendJson(out, 200, engine.getCheckedFilenamesJson(cat));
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
        if ("/api/events".equals(path)) {
            if (activeSseClients.incrementAndGet() > MAX_SSE_CLIENTS) {
                activeSseClients.decrementAndGet();
                sendJson(out, 429, new JSONObject().put("ok", false).put("error", "too many event stream clients"));
                return;
            }
            try {
                String headers =
                    "HTTP/1.1 200 OK\r\n" +
                    "Content-Type: text/event-stream; charset=utf-8\r\n" +
                    "Cache-Control: no-cache\r\n" +
                    "Connection: keep-alive\r\n\r\n";
                out.write(headers.getBytes(StandardCharsets.US_ASCII));
                long lastVer = PhotoEngine.getSyncVersion();
                out.write(("event: connected\ndata: {\"ok\":true,\"sync_ver\":" + lastVer + "}\n\n").getBytes(StandardCharsets.UTF_8));
                out.flush();
                try {
                    int ticks = 0;
                    while (running) {
                        Thread.sleep(450);
                        long cur = PhotoEngine.getSyncVersion();
                        if (cur != lastVer) {
                            lastVer = cur;
                            out.write(("event: sync\ndata: {\"event\":\"sync\",\"sync_ver\":" + cur + "}\n\n").getBytes(StandardCharsets.UTF_8));
                            out.flush();
                            ticks = 0;
                        } else if (++ticks >= 30) {
                            out.write(": keepalive\n\n".getBytes(StandardCharsets.US_ASCII));
                            out.flush();
                            ticks = 0;
                        }
                    }
                } catch (Exception ignored) {}
            } finally {
                activeSseClients.decrementAndGet();
            }
            return;
        }
        if ("/api/thumb".equals(path)) {
            String fp = qs.get("path");
            if (!engine.isAllowedMediaPath(fp, false)) {
                sendJson(out, 403, new JSONObject().put("error", "forbidden or not found"));
                return;
            }
            int size = Math.max(80, Math.min(1600, parseInt(qs.get("size"), 320)));
            byte[] jpeg = engine.getThumbnailBytes(fp, size);
            if (jpeg == null) {
                sendJson(out, 404, new JSONObject().put("error", "not found"));
            } else {
                sendBytes(out, 200, "image/jpeg", jpeg, "private, max-age=300");
            }
            return;
        }
        if ("/api/download".equals(path)) {
            String fp = qs.get("path");
            if (!engine.isAllowedMediaPath(fp, true)) {
                sendJson(out, 403, new JSONObject().put("error", "forbidden or not found"));
                return;
            }
            File f = new File(fp);
            if (!f.isFile()) {
                sendJson(out, 404, new JSONObject().put("error", "not found"));
                return;
            }
            String headers =
                "HTTP/1.1 200 OK\r\n" +
                "Content-Type: application/octet-stream\r\n" +
                "Content-Disposition: attachment; filename=\"" + f.getName().replace("\"", "_") + "\"\r\n" +
                "Content-Length: " + f.length() + "\r\n" +
                "Connection: close\r\n\r\n";
            out.write(headers.getBytes(StandardCharsets.US_ASCII));
            try (FileInputStream fis = new FileInputStream(f)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = fis.read(buf)) > 0) out.write(buf, 0, n);
            }
            out.flush();
            return;
        }
        if ("/api/download-apk".equals(path)) {
            File apk = new File(getApplicationInfo().sourceDir);
            if (!apk.isFile()) {
                sendJson(out, 404, new JSONObject().put("error", "apk not found"));
                return;
            }
            String verApkName = UpdateManager.buildVersionedApkName(updateManager.getCurrentVersionName());
            String headers =
                "HTTP/1.1 200 OK\r\n" +
                "Content-Type: application/vnd.android.package-archive\r\n" +
                "Content-Disposition: attachment; filename=\"" + verApkName + "\"\r\n" +
                "Content-Length: " + apk.length() + "\r\n" +
                "Connection: close\r\n\r\n";
            out.write(headers.getBytes(StandardCharsets.US_ASCII));
            try (FileInputStream fis = new FileInputStream(apk)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = fis.read(buf)) > 0) out.write(buf, 0, n);
            }
            out.flush();
            return;
        }
        if ("/api/external/drives".equals(path)) {
            sendJson(out, 200, engine.getExternalDrivesJson());
            return;
        }
        if ("/api/external/connect-info".equals(path)) {
            sendJson(out, 200, buildConnectInfoJson());
            return;
        }
        if ("/api/external/qr.svg".equals(path)) {
            String txt = qs.containsKey("text") ? qs.get("text") : ("http://127.0.0.1:" + PORT);
            byte[] svg = QrSvg.toSvg(txt).getBytes(StandardCharsets.UTF_8);
            sendBytes(out, 200, "image/svg+xml; charset=utf-8", svg, "no-store");
            return;
        }
        if ("/api/external/wifi-peers".equals(path)) {
            JSONObject o = new JSONObject();
            o.put("peers", wifiDiscovery != null ? wifiDiscovery.getPeersJson() : new JSONArray());
            sendJson(out, 200, o);
            return;
        }
        if ("/api/external/bt-status".equals(path)) {
            sendJson(out, 200, btHelper.getBluetoothStatusJson());
            return;
        }
        if ("/api/cloud/status".equals(path)) {
            sendJson(out, 200, cloudManager.getStatusJson());
            return;
        }
        if ("/api/cloud/google-oauth".equals(path)) {
            sendJson(out, 200, cloudManager.getGoogleOauthJson());
            return;
        }
        if ("/api/cloud/remotes".equals(path)) {
            sendJson(out, 200, cloudManager.getRemotesJson());
            return;
        }
        if ("/api/guide/content".equals(path)) {
            String lang = qs.containsKey("lang") ? qs.get("lang") : "th";
            sendJson(out, 200, guideHelper.getGuideContentJson(lang));
            return;
        }
        if ("/api/guide/search".equals(path)) {
            String q = qs.containsKey("q") ? qs.get("q") : (qs.containsKey("query") ? qs.get("query") : "");
            String lang = qs.containsKey("lang") ? qs.get("lang") : "th";
            sendJson(out, 200, guideHelper.searchGuideJson(q, lang, true));
            return;
        }
        if ("/api/update/status".equals(path)) {
            sendJson(out, 200, updateManager.getSettingsJson());
            return;
        }
        if ("/api/update-manifest".equals(path)) {
            JSONObject m = new JSONObject();
            String curVer = updateManager.getCurrentVersionName();
            m.put("versionCode", updateManager.getCurrentVersionCode());
            m.put("versionName", curVer);
            m.put("apkFileName", UpdateManager.buildVersionedApkName(curVer));
            m.put("downloadUrl", "/api/download-apk");
            m.put("requires_reinstall", false);
            m.put("min_compatible_version_code", UpdateManager.MIN_COMPATIBLE_VERSION_CODE);
            m.put("reinstall_notice", UpdateManager.DEFAULT_REINSTALL_NOTICE);
            m.put("notes", "PhotoOrganizerAI v" + updateManager.getCurrentVersionName());
            sendJson(out, 200, m);
            return;
        }
        sendJson(out, 404, new JSONObject().put("error", "not found"));
    }

    private void handlePost(String path, JSONObject body, OutputStream out) throws Exception {
        if ("/api/external/lan-toggle".equals(path)) {
            final boolean wantLan = body.optBoolean("enabled", false);
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("lan_enabled", wantLan);
            resp.put("message", wantLan
                ? "เปิดรับเชื่อมต่อ Wi-Fi / Tailscale แล้ว (PIN: " + lanPin + ")"
                : "ปิดรับเชื่อมต่อจากภายนอกแล้ว");
            sendJson(out, 200, resp);
            if (wantLan != lanEnabled) {
                lanEnabled = wantLan;
                if (wifiDiscovery != null) {
                    if (wantLan) wifiDiscovery.startAdvertising(PORT);
                    else wifiDiscovery.stopAdvertising();
                }
                new Thread(new Runnable() {
                    @Override
                    public void run() {
                        try { Thread.sleep(150); } catch (InterruptedException ignored) {}
                        startHttpServer();
                    }
                }, "RebindHttpServer").start();
            }
            return;
        }
        if ("/api/external/bt-server".equals(path)) {
            JSONObject connInfo = buildConnectInfoJson();
            JSONArray urls = connInfo.optJSONArray("urls");
            String wifiUrl = (urls != null && urls.length() > 0) ? urls.optString(0, "") : "";
            JSONObject r = btHelper.toggleBtServer(body.optBoolean("enabled", false), wifiUrl);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/external/bt-pull".equals(path)) {
            JSONObject r = btHelper.pullPhotosViaBluetooth(
                body.optString("address", ""),
                body.optString("name", "BT_Device"),
                body.optInt("max_count", 100)
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/update/settings".equals(path)) {
            sendJson(out, 200, updateManager.saveSettings(body));
            return;
        }
        if ("/api/update/check".equals(path)) {
            JSONObject r = updateManager.checkForUpdate(body.optString("source_url", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/update/install".equals(path)) {
            JSONObject r = updateManager.downloadAndInstall(
                body.optString("download_url", ""),
                body.optString("sha256", "")
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/external/webdav-pull".equals(path)) {
            JSONObject r = engine.pullFromRemoteHttp(
                body.optString("url", ""),
                body.optString("username", ""),
                body.optString("password", ""),
                body.optString("device_name", "PC_Mac")
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/install-rclone".equals(path)) {
            JSONObject r;
            try {
                r = cloudManager.installRcloneJson();
            } catch (Exception exc) {
                String detail = exc.getClass().getSimpleName() + ": " + (exc.getMessage() != null ? exc.getMessage() : exc.toString());
                r = new JSONObject()
                    .put("ok", false)
                    .put("installed", false)
                    .put("binary_path", "")
                    .put("version", "")
                    .put("error", detail)
                    .put("message", "ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: " + detail);
            }
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/google-oauth".equals(path)) {
            JSONObject r = cloudManager.saveGoogleOauthJson(body);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/remotes/connect".equals(path)) {
            JSONObject r = cloudManager.connectRemoteJson(body);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/remotes/delete".equals(path)) {
            JSONObject r = cloudManager.deleteRemoteJson(body);
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/scan".equals(path)) {
            JSONObject r = cloudManager.scanCloudRemoteJson(
                body.optString("remote", ""),
                body.optString("subpath", ""),
                body.optInt("max_files", 2000)
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/cloud/stop-server".equals(path)) {
            JSONObject r = cloudManager.stopWebdavServer(body.optString("remote", ""));
            sendJson(out, 200, r);
            return;
        }
        if ("/api/cloud/google-photos/takeout-inspect".equals(path)) {
            JSONObject r = cloudManager.inspectGoogleTakeoutFolderJson(body.optString("path", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/guide/search".equals(path)) {
            String q = body.has("query") ? body.optString("query", "") : body.optString("q", "");
            String lang = body.optString("lang", "th");
            boolean useAi = body.optBoolean("use_ai_api", true);
            JSONObject gRes = guideHelper.searchGuideJson(q, lang, useAi);
            if ("feature_request".equals(gRes.optString("response_case")) && !q.trim().isEmpty()) {
                addWishlistItem(q.trim(), lang);
                gRes.put("wishlist_saved", true);
            }
            sendJson(out, 200, gRes);
            return;
        }
        if ("/api/wishlist".equals(path)) {
            String q = body.optString("query", "").trim();
            String lang = body.optString("lang", "th");
            if (!q.isEmpty()) addWishlistItem(q, lang);
            sendJson(out, 200, getWishlistJson());
            return;
        }
        if ("/api/wishlist/delete".equals(path)) {
            deleteWishlistItem(body.optLong("id", -1L), body.optBoolean("clear_all", false));
            sendJson(out, 200, getWishlistJson());
            return;
        }
        if ("/api/secretary/profile".equals(path)) {
            JSONObject r = saveSecretaryProfileJson(body);
            sendJson(out, r.optBoolean("ok", true) ? 200 : 400, r);
            return;
        }
        if ("/api/resume/dismiss".equals(path)) {
            engine.dismissCheckpoint(body.optString("input_dir", ""));
            sendJson(out, 200, new JSONObject().put("ok", true));
            return;
        }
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
            JSONObject r = engine.toggleSelection(body.optString("category", ""), keys, body.optBoolean("checked", true));
            PhotoEngine.bumpSyncVersion();
            sendJson(out, 200, r);
            return;
        }
        if ("/api/gallery/select-all".equals(path)) {
            JSONObject r = engine.selectAllCategory(body.optString("category", ""), body.optBoolean("select", true));
            PhotoEngine.bumpSyncVersion();
            sendJson(out, 200, r);
            return;
        }
        if ("/api/gallery/action-preview".equals(path)) {
            JSONObject r = engine.previewGalleryActionJson(body.optString("category", ""), body.optString("action", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/gallery/action".equals(path)) {
            JSONObject r = engine.performGalleryAction(body.optString("category", ""), body.optString("action", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/organize/finalize-preview".equals(path)) {
            JSONObject r = engine.previewFinalizeOutputJson(
                body.optString("input_dir", ""),
                body.optString("output_dir", "")
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/organize/finalize".equals(path)) {
            JSONObject r = engine.finalizeOutputToSource(
                body.optString("input_dir", ""),
                body.optString("output_dir", "")
            );
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/action/undo".equals(path)) {
            JSONObject r = engine.undoLastActionJson();
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/external/clear-imports".equals(path)) {
            JSONObject r = engine.clearImportedFolder(body.optString("path", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/external/dismiss-import".equals(path)) {
            JSONObject r = engine.dismissSessionImport(body.optString("path", ""));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/history/delete".equals(path)) {
            JSONObject r = engine.deleteHistorySessionJson(body.optLong("session_id", -1L), body.optBoolean("clear_all", false));
            sendJson(out, r.optBoolean("ok") ? 200 : 400, r);
            return;
        }
        if ("/api/trash/restore".equals(path)) {
            JSONArray ids = body.optJSONArray("trash_ids");
            if (ids == null) ids = new JSONArray();
            JSONObject res = engine.restoreTrash(ids);
            PhotoEngine.bumpSyncVersion();
            sendJson(out, 200, res);
            return;
        }
        if ("/api/trash/empty".equals(path)) {
            JSONObject res = engine.emptyTrash();
            PhotoEngine.bumpSyncVersion();
            sendJson(out, 200, res);
            return;
        }
        if ("/api/collections/refresh-index".equals(path)) {
            String lang = body.optString("lang", "en");
            JSONObject res = engine.refreshCollectionsIndexJson(350, 200, lang);
            sendJson(out, res.optBoolean("ok", false) ? 200 : 400, res);
            return;
        }
        if ("/api/geocode/confirm-poi".equals(path)) {
            if (!body.has("lat") || !body.has("lon")) {
                sendJson(out, 400, new JSONObject().put("ok", false).put("error", "Missing lat/lon"));
                return;
            }
            double lat = body.optDouble("lat", 0.0);
            double lon = body.optDouble("lon", 0.0);
            String poi = body.optString("poi_name", "");
            String lang = body.optString("lang", "en");
            String inDir = body.optString("input_dir", "");
            String fp = body.optString("file_path", "");
            JSONObject res = engine.confirmPoiJson(lat, lon, poi, lang, inDir, fp);
            sendJson(out, res.optBoolean("ok", false) ? 200 : 400, res);
            return;
        }
        if ("/api/secretary/search".equals(path) || "/api/secretary/route".equals(path)) {
            String q = body.optString("query", body.optString("command", ""));
            String lang = body.optString("lang", "en");
            int lim = body.optInt("limit", 5000);
            JSONObject res = engine.searchSecretaryJson(q, lang, lim);
            sendJson(out, res.optBoolean("ok", false) ? 200 : 400, res);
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

    private static byte[] readChunkedBody(InputStream in, int maxBytes) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        while (true) {
            String sizeLine = readLine(in);
            if (sizeLine == null) break;
            int semi = sizeLine.indexOf(';');
            if (semi >= 0) sizeLine = sizeLine.substring(0, semi);
            sizeLine = sizeLine.trim();
            if (sizeLine.isEmpty()) continue;
            int chunkSize;
            try {
                chunkSize = Integer.parseInt(sizeLine, 16);
            } catch (NumberFormatException e) {
                break;
            }
            if (chunkSize <= 0) {
                while (true) {
                    String tr = readLine(in);
                    if (tr == null || tr.isEmpty()) break;
                }
                break;
            }
            if (baos.size() + chunkSize > maxBytes) {
                throw new IOException("Upload too large");
            }
            byte[] buf = new byte[Math.min(chunkSize, 32768)];
            int remaining = chunkSize;
            while (remaining > 0) {
                int n = in.read(buf, 0, Math.min(buf.length, remaining));
                if (n < 0) break;
                baos.write(buf, 0, n);
                remaining -= n;
            }
            readLine(in);
        }
        return baos.toByteArray();
    }

    private static Map<String, String> parseQuery(String q) {
        Map<String, String> map = new HashMap<>();
        if (q == null || q.isEmpty()) return map;
        for (String pair : q.split("&")) {
            int eq = pair.indexOf('=');
            if (eq > 0) {
                String rawK = pair.substring(0, eq);
                String rawV = pair.substring(eq + 1);
                String k = rawK;
                String v = rawV;
                try { k = URLDecoder.decode(rawK, "UTF-8"); } catch (Exception ignored) {}
                try { v = URLDecoder.decode(rawV, "UTF-8"); } catch (Exception ignored) {}
                map.put(k, v);
            } else if (!pair.isEmpty()) {
                String k = pair;
                try { k = URLDecoder.decode(pair, "UTF-8"); } catch (Exception ignored) {}
                map.put(k, "");
            }
        }
        return map;
    }

    private JSONObject getWishlistJson() throws Exception {
        android.content.SharedPreferences sp = getSharedPreferences("poai_wishlist", MODE_PRIVATE);
        org.json.JSONArray arr;
        try {
            arr = new org.json.JSONArray(sp.getString("items", "[]"));
        } catch (Exception e) {
            arr = new org.json.JSONArray();
        }
        return new JSONObject().put("ok", true).put("items", arr);
    }

    private void addWishlistItem(String query, String lang) {
        try {
            android.content.SharedPreferences sp = getSharedPreferences("poai_wishlist", MODE_PRIVATE);
            org.json.JSONArray arr = new org.json.JSONArray(sp.getString("items", "[]"));
            for (int i = 0; i < arr.length(); i++) {
                JSONObject it = arr.optJSONObject(i);
                if (it != null && query.equalsIgnoreCase(it.optString("query", ""))) return;
            }
            org.json.JSONArray next = new org.json.JSONArray();
            next.put(new JSONObject()
                .put("id", System.currentTimeMillis())
                .put("query", query)
                .put("lang", lang)
                .put("created_at", new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", java.util.Locale.US).format(new java.util.Date())));
            for (int i = 0; i < Math.min(99, arr.length()); i++) next.put(arr.get(i));
            sp.edit().putString("items", next.toString()).apply();
        } catch (Exception ignored) {}
    }

    private void deleteWishlistItem(long id, boolean clearAll) {
        try {
            android.content.SharedPreferences sp = getSharedPreferences("poai_wishlist", MODE_PRIVATE);
            if (clearAll) {
                sp.edit().putString("items", "[]").apply();
                return;
            }
            org.json.JSONArray arr = new org.json.JSONArray(sp.getString("items", "[]"));
            org.json.JSONArray next = new org.json.JSONArray();
            for (int i = 0; i < arr.length(); i++) {
                JSONObject it = arr.optJSONObject(i);
                if (it != null && it.optLong("id", -1L) != id) next.put(it);
            }
            sp.edit().putString("items", next.toString()).apply();
        } catch (Exception ignored) {}
    }

    private JSONObject getSecretaryProfileJson() throws Exception {
        android.content.SharedPreferences sp = getSharedPreferences("poai_sec_profile", MODE_PRIVATE);
        return new JSONObject()
            .put("ok", true)
            .put("name", sp.getString("sec_name", ""))
            .put("avatar", sp.getString("sec_avatar", ""));
    }

    private JSONObject saveSecretaryProfileJson(JSONObject body) throws Exception {
        android.content.SharedPreferences sp = getSharedPreferences("poai_sec_profile", MODE_PRIVATE);
        android.content.SharedPreferences.Editor ed = sp.edit();
        if (body.optBoolean("reset_name", false)) {
            ed.remove("sec_name");
        } else if (body.has("name")) {
            String nm = body.optString("name", "").trim();
            if (nm.length() > 28) nm = nm.substring(0, 28);
            if (nm.isEmpty()) ed.remove("sec_name");
            else ed.putString("sec_name", nm);
        }
        if (body.optBoolean("reset_avatar", false)) {
            ed.remove("sec_avatar");
        } else if (body.has("avatar")) {
            String av = body.optString("avatar", "").trim();
            if (av.isEmpty()) {
                ed.remove("sec_avatar");
            } else {
                String low = av.toLowerCase(Locale.US);
                boolean okMime = low.startsWith("data:image/jpeg;base64,")
                    || low.startsWith("data:image/jpg;base64,")
                    || low.startsWith("data:image/png;base64,")
                    || low.startsWith("data:image/webp;base64,");
                if (!okMime || av.length() > 2800000) {
                    return new JSONObject()
                        .put("ok", false)
                        .put("message", "รองรับเฉพาะไฟล์รูปภาพ JPG, PNG หรือ WebP ขนาดไม่เกิน 2 MB");
                }
                ed.putString("sec_avatar", av);
            }
        }
        ed.apply();
        return getSecretaryProfileJson().put("message", "บันทึกการตั้งค่าตัวตนเลขา AI เรียบร้อยแล้ว");
    }

    private static boolean constantTimeEquals(String a, String b) {
        if (a == null || b == null) return false;
        return MessageDigest.isEqual(a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8));
    }

    private static String extractHostname(String hostVal) {
        if (hostVal == null) return "";
        String h = hostVal.trim().toLowerCase(Locale.US);
        if (h.startsWith("[")) {
            int end = h.indexOf(']');
            if (end > 1) {
                return h.substring(1, end);
            }
            return "";
        }
        int colon = h.indexOf(':');
        if (colon > 0) {
            return h.substring(0, colon);
        }
        return h;
    }

    private boolean isAllowedHost(String hostHeader) {
        String host = extractHostname(hostHeader);
        if (host.isEmpty()) return false;
        if ("127.0.0.1".equals(host) || "localhost".equals(host) || "::1".equals(host)) {
            return true;
        }
        if (!lanEnabled) {
            return false;
        }
        return getActiveLocalIpSet().contains(host);
    }

    private boolean isAllowedOrigin(String originHeader) {
        try {
            URI uri = new URI(originHeader.trim());
            String scheme = uri.getScheme();
            if (scheme == null) return false;
            String lowScheme = scheme.toLowerCase(Locale.US);
            if (!"http".equals(lowScheme) && !"https".equals(lowScheme)) return false;
            String host = uri.getHost();
            if (host == null || host.isEmpty()) return false;
            int port = uri.getPort();
            if (port != -1 && port != PORT) return false;
            return isAllowedHost(host);
        } catch (Exception e) {
            return false;
        }
    }

    private static Set<String> getActiveLocalIpSet() {
        Set<String> ips = new HashSet<>();
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            while (ifaces != null && ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                if (!nif.isUp() || nif.isLoopback()) continue;
                Enumeration<InetAddress> addrs = nif.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress addr = addrs.nextElement();
                    String ip = addr.getHostAddress();
                    if (ip == null || ip.isEmpty()) continue;
                    int pct = ip.indexOf('%');
                    if (pct > 0) ip = ip.substring(0, pct);
                    ips.add(ip.toLowerCase(Locale.US));
                }
            }
        } catch (Exception ignored) {}
        return ips;
    }

    private boolean isPinRateLimited(String clientIp, long nowMs) {
        long[] state = pinFailures.get(clientIp);
        if (state == null) return false;
        synchronized (state) {
            if (state[1] > nowMs) return true;
            if (state[1] > 0 && state[1] <= nowMs) {
                state[0] = 0;
                state[1] = 0;
            }
            return false;
        }
    }

    private boolean recordPinFailure(String clientIp, String reqPin, long nowMs) {
        if (reqPin == null || reqPin.trim().isEmpty()) {
            return false;
        }
        if (pinFailures.size() > 512) {
            pinFailures.clear();
        }
        long[] state = pinFailures.get(clientIp);
        if (state == null) {
            long[] fresh = new long[]{0L, 0L};
            long[] prev = pinFailures.putIfAbsent(clientIp, fresh);
            state = (prev != null) ? prev : fresh;
        }
        synchronized (state) {
            if (state[1] > nowMs) return true;
            if (state[1] > 0 && state[1] <= nowMs) {
                state[0] = 0;
                state[1] = 0;
            }
            state[0] += 1;
            if (state[0] > PIN_MAX_FAILURES) {
                state[1] = nowMs + PIN_LOCKOUT_MS;
                return true;
            }
            return false;
        }
    }

    private static int parseInt(String s, int def) {
        if (s == null || s.isEmpty()) return def;
        try { return Integer.parseInt(s); } catch (Exception e) { return def; }
    }

    private static void sendJson(OutputStream out, int code, JSONObject obj) throws IOException {
        sendBytes(out, code, "application/json; charset=utf-8", obj.toString().getBytes(StandardCharsets.UTF_8), "no-store");
    }

    private static void sendBytes(OutputStream out, int code, String contentType, byte[] data, String cacheControl) throws IOException {
        sendBytes(out, code, contentType, data, cacheControl, null);
    }

    private static void sendBytes(OutputStream out, int code, String contentType, byte[] data, String cacheControl, String extraHeaders) throws IOException {
        String reason = (code == 200) ? "OK" : (code == 400 ? "Bad Request" : (code == 401 ? "Unauthorized" : (code == 403 ? "Forbidden" : (code == 404 ? "Not Found" : (code == 405 ? "Method Not Allowed" : (code == 429 ? "Too Many Requests" : "Error"))))));
        String headers =
            "HTTP/1.1 " + code + " " + reason + "\r\n" +
            SecurityHelper.SECURITY_HTTP_HEADERS +
            "Content-Type: " + contentType + "\r\n" +
            "Content-Length: " + data.length + "\r\n" +
            "Cache-Control: " + cacheControl + "\r\n" +
            (extraHeaders != null ? extraHeaders : "") +
            "Connection: close\r\n\r\n";
        out.write(headers.getBytes(StandardCharsets.US_ASCII));
        out.write(data);
        out.flush();
    }
}
