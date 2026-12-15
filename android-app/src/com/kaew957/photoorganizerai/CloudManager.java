package com.kaew957.photoorganizerai;

import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.URL;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Native Android Cloud Storage manager powered by rclone ARM64 binary inside app-private filesDir/bin/rclone.
 * Supports Google Drive, Google Photos (Picker/Takeout), OneDrive, iCloud Drive, Dropbox, pCloud, Box,
 * recursive Image-Only scanning (excluding all videos), and real Cloud Trash / Delete / Restore sync.
 */
public class CloudManager {

    public static final String CLOUD_MANIFEST_NAME = ".cloud_origin.json";
    public static final String CLOUD_TRASH_PREFIX = "_PhotoOrganizerAI_Trash";
    public static final String RCLONE_ANDROID_ARM64_URL = "https://downloads.rclone.org/rclone-current-linux-arm64.zip";
    public static final String GOOGLE_PHOTOS_PICKER_URL = "https://photos.google.com/";
    public static final String GOOGLE_PHOTOS_TAKEOUT_URL = "https://takeout.google.com/";

    private static final Pattern REMOTE_NAME_RE = Pattern.compile("^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$");
    private static final Pattern OAUTH_AUTH_URL_RE = Pattern.compile("https?://(?:127\\.0\\.0\\.1|localhost)(?::\\d+)?/auth[^\\s\"'<>]*");
    private static final Pattern URL_RE = Pattern.compile("https?://[^\\s\"'<>]+");
    private static final Pattern DAV_RESPONSE_RE = Pattern.compile("<(?:[A-Za-z0-9_]+:)?response\\b[^>]*>(.*?)</(?:[A-Za-z0-9_]+:)?response>", Pattern.CASE_INSENSITIVE | Pattern.DOTALL);
    private static final Pattern DAV_HREF_RE = Pattern.compile("<(?:[A-Za-z0-9_]+:)?href\\b[^>]*>([^<]+)</(?:[A-Za-z0-9_]+:)?href>", Pattern.CASE_INSENSITIVE);
    private static final Pattern DAV_COLLECTION_RE = Pattern.compile("<(?:[A-Za-z0-9_]+:)?collection\\s*/?>", Pattern.CASE_INSENSITIVE);
    private static final Pattern DAV_CONTENT_TYPE_RE = Pattern.compile("<(?:[A-Za-z0-9_]+:)?getcontenttype\\b[^>]*>([^<]+)</(?:[A-Za-z0-9_]+:)?getcontenttype>", Pattern.CASE_INSENSITIVE);
    private static final Pattern HTML_HREF_RE = Pattern.compile("href=[\"']([^\"']+)[\"']", Pattern.CASE_INSENSITIVE);

    private static final String[] NOEXEC_PREFIXES = new String[]{
        "/storage/emulated/",
        "/storage/self/",
        "/sdcard/",
        "/mnt/sdcard/",
        "/mnt/user/",
        "/mnt/runtime/"
    };

    public static final Set<String> SUPPORTED_IMAGE_EXT = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        ".jpg", ".jpeg", ".jfif", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
        ".heic", ".heif", ".avif", ".jxl", ".raw", ".cr2", ".cr3", ".nef", ".arw",
        ".dng", ".orf", ".rw2", ".raf", ".srw"
    )));

    public static final Set<String> EXCLUDED_VIDEO_EXT = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".m4v", ".3gp",
        ".3g2", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".vob", ".ogv", ".rm",
        ".rmvb", ".asf"
    )));

    private static final Set<String> ALLOWED_CRED_KEYS = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        "apple_id", "password", "cookies", "trust_token", "token",
        "client_id", "client_secret", "drive_type", "region",
        "root_folder_id", "box_sub_type"
    )));

    private static class WebDavServerEntry {
        String remote;
        String subpath;
        int port;
        String url;
        Process proc;
        String localSyncDir = "";
    }

    private static class ExecResult {
        int exitCode;
        String stdout;
        String stderr;
    }

    /**
     * Lightweight local HTTP/HTTPS CONNECT proxy bound to 127.0.0.1:<ephemeral-port>.
     * Routes Go-based librclone.so outbound traffic through Android's Java network stack
     * (InetAddress.getAllByName / java.net.Socket), bypassing Go's pure-Go /etc/resolv.conf
     * DNS lookup failure on Android API 29+.
     */
    static final class LocalProxyServer {
        private static final int CONNECT_TIMEOUT_MS = 15000;
        private static final int HEADER_SO_TIMEOUT_MS = 30000;
        private static final int MAX_HEADER_BYTES = 65536;

        private final Object stateLock = new Object();
        private ServerSocket serverSocket;
        private int port = -1;
        private volatile boolean running = false;
        private Thread acceptThread;
        private ExecutorService workers;

        public int start() throws IOException {
            synchronized (stateLock) {
                if (running && serverSocket != null && !serverSocket.isClosed() && port > 0) {
                    return port;
                }
                stopInternal();
                ServerSocket ss = new ServerSocket();
                ss.setReuseAddress(true);
                ss.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 64);
                this.serverSocket = ss;
                this.port = ss.getLocalPort();
                this.running = true;
                this.workers = Executors.newCachedThreadPool(new ThreadFactory() {
                    private int seq = 1;
                    @Override
                    public synchronized Thread newThread(Runnable r) {
                        Thread t = new Thread(r, "RcloneProxyWorker-" + (seq++));
                        t.setDaemon(true);
                        return t;
                    }
                });
                final ServerSocket bound = ss;
                Thread t = new Thread(new Runnable() {
                    @Override
                    public void run() {
                        acceptLoop(bound);
                    }
                }, "RcloneLocalProxy-" + this.port);
                t.setDaemon(true);
                this.acceptThread = t;
                t.start();
                return this.port;
            }
        }

        public int getPort() {
            synchronized (stateLock) {
                return (running && serverSocket != null && !serverSocket.isClosed()) ? port : -1;
            }
        }

        public void stop() {
            synchronized (stateLock) {
                stopInternal();
            }
        }

        private void stopInternal() {
            running = false;
            port = -1;
            if (serverSocket != null) {
                try { serverSocket.close(); } catch (IOException ignored) {}
                serverSocket = null;
            }
            if (workers != null) {
                try { workers.shutdownNow(); } catch (Exception ignored) {}
                workers = null;
            }
            acceptThread = null;
        }

        private void acceptLoop(ServerSocket ss) {
            while (running && !ss.isClosed()) {
                try {
                    final Socket client = ss.accept();
                    ExecutorService pool = workers;
                    if (pool != null && !pool.isShutdown()) {
                        pool.execute(new Runnable() {
                            @Override
                            public void run() {
                                handleClient(client);
                            }
                        });
                    } else {
                        closeQuietly(client);
                    }
                } catch (IOException e) {
                    if (!running || ss.isClosed()) break;
                }
            }
        }

        private void handleClient(Socket client) {
            Socket remote = null;
            try {
                client.setTcpNoDelay(true);
                client.setSoTimeout(HEADER_SO_TIMEOUT_MS);
                BufferedInputStream clientIn = new BufferedInputStream(client.getInputStream(), 16384);
                OutputStream clientOut = client.getOutputStream();

                byte[] headerBytes = readHeaderBlock(clientIn);
                if (headerBytes == null || headerBytes.length == 0) {
                    return;
                }
                String headerText = new String(headerBytes, StandardCharsets.ISO_8859_1);
                String[] lines = headerText.split("\\r?\\n");
                if (lines.length == 0 || lines[0].trim().isEmpty()) {
                    sendError(clientOut, 400, "Bad Request");
                    return;
                }

                String[] reqParts = lines[0].trim().split("\\s+");
                if (reqParts.length < 2) {
                    sendError(clientOut, 400, "Bad Request");
                    return;
                }
                String method = reqParts[0].trim();
                String target = reqParts[1].trim();
                String httpVersion = (reqParts.length >= 3 && reqParts[2].startsWith("HTTP/")) ? reqParts[2].trim() : "HTTP/1.1";

                if ("CONNECT".equalsIgnoreCase(method)) {
                    HostPort hp = parseHostPort(target, 443);
                    if (hp == null) {
                        sendError(clientOut, 400, "Bad Request");
                        return;
                    }
                    try {
                        remote = connectViaAndroidDns(hp.host, hp.port);
                    } catch (IOException e) {
                        sendError(clientOut, 502, "Bad Gateway");
                        return;
                    }
                    clientOut.write("HTTP/1.1 200 Connection Established\r\n\r\n".getBytes(StandardCharsets.ISO_8859_1));
                    clientOut.flush();
                    client.setSoTimeout(0);
                    remote.setSoTimeout(0);
                    relayBidirectional(client, clientIn, clientOut, remote);
                } else {
                    String hostHeader = "";
                    for (int i = 1; i < lines.length; i++) {
                        int colon = lines[i].indexOf(':');
                        if (colon > 0 && "host".equalsIgnoreCase(lines[i].substring(0, colon).trim())) {
                            hostHeader = lines[i].substring(colon + 1).trim();
                            break;
                        }
                    }

                    HostPort hp = null;
                    String forwardPath = target;
                    if (target.startsWith("http://") || target.startsWith("https://")) {
                        try {
                            URI uri = URI.create(target);
                            String h = uri.getHost();
                            int p = uri.getPort();
                            int defPort = target.startsWith("https://") ? 443 : 80;
                            if (h != null && !h.isEmpty()) {
                                hp = new HostPort(h, p > 0 ? p : defPort);
                            } else if (uri.getRawAuthority() != null) {
                                hp = parseHostPort(uri.getRawAuthority(), defPort);
                            }
                            String rawPath = uri.getRawPath();
                            if (rawPath == null || rawPath.isEmpty()) rawPath = "/";
                            String rawQuery = uri.getRawQuery();
                            forwardPath = (rawQuery != null && !rawQuery.isEmpty()) ? (rawPath + "?" + rawQuery) : rawPath;
                        } catch (Exception ignored) {}
                    }
                    if (hp == null && !hostHeader.isEmpty()) {
                        hp = parseHostPort(hostHeader, 80);
                    }
                    if (hp == null) {
                        sendError(clientOut, 400, "Bad Request");
                        return;
                    }
                    if (!forwardPath.startsWith("/")) {
                        forwardPath = "/" + forwardPath;
                    }

                    try {
                        remote = connectViaAndroidDns(hp.host, hp.port);
                    } catch (IOException e) {
                        sendError(clientOut, 502, "Bad Gateway");
                        return;
                    }

                    StringBuilder reqOut = new StringBuilder();
                    reqOut.append(method).append(' ').append(forwardPath).append(' ').append(httpVersion).append("\r\n");
                    boolean hasHost = false;
                    for (int i = 1; i < lines.length; i++) {
                        String line = lines[i];
                        if (line.isEmpty()) continue;
                        int colon = line.indexOf(':');
                        if (colon <= 0) continue;
                        String k = line.substring(0, colon).trim();
                        if ("proxy-connection".equalsIgnoreCase(k)
                                || "proxy-authorization".equalsIgnoreCase(k)
                                || "connection".equalsIgnoreCase(k)
                                || "keep-alive".equalsIgnoreCase(k)) {
                            continue;
                        }
                        if ("host".equalsIgnoreCase(k)) hasHost = true;
                        reqOut.append(line).append("\r\n");
                    }
                    if (!hasHost) {
                        String hostFmt = hp.host.contains(":") ? ("[" + hp.host + "]") : hp.host;
                        reqOut.append("Host: ").append(hostFmt);
                        if (hp.port != 80) reqOut.append(':').append(hp.port);
                        reqOut.append("\r\n");
                    }
                    reqOut.append("Connection: close\r\n\r\n");

                    client.setSoTimeout(0);
                    remote.setSoTimeout(0);
                    OutputStream remoteOut = remote.getOutputStream();
                    remoteOut.write(reqOut.toString().getBytes(StandardCharsets.ISO_8859_1));
                    remoteOut.flush();

                    relayHttpForward(client, clientIn, clientOut, remote);
                }
            } catch (Exception ignored) {
            } finally {
                closeQuietly(remote);
                closeQuietly(client);
            }
        }

        private void relayBidirectional(final Socket client, final InputStream clientIn, final OutputStream clientOut, final Socket remote) {
            final InputStream remoteIn;
            final OutputStream remoteOut;
            try {
                remoteIn = remote.getInputStream();
                remoteOut = remote.getOutputStream();
            } catch (IOException e) {
                return;
            }
            final CountDownLatch done = new CountDownLatch(1);
            Runnable c2r = new Runnable() {
                @Override
                public void run() {
                    try {
                        copyStream(clientIn, remoteOut);
                        try { remote.shutdownOutput(); } catch (IOException ignored) {}
                    } catch (IOException ignored) {
                        closeQuietly(remote);
                    } finally {
                        done.countDown();
                    }
                }
            };
            ExecutorService pool = workers;
            if (pool != null && !pool.isShutdown()) {
                pool.execute(c2r);
            } else {
                Thread t = new Thread(c2r, "RcloneProxyPump");
                t.setDaemon(true);
                t.start();
            }
            try {
                copyStream(remoteIn, clientOut);
                try { client.shutdownOutput(); } catch (IOException ignored) {}
            } catch (IOException ignored) {
                closeQuietly(client);
            }
            try {
                done.await(5L, TimeUnit.SECONDS);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }

        private void relayHttpForward(final Socket client, final InputStream clientIn, final OutputStream clientOut, final Socket remote) {
            final InputStream remoteIn;
            final OutputStream remoteOut;
            try {
                remoteIn = remote.getInputStream();
                remoteOut = remote.getOutputStream();
            } catch (IOException e) {
                return;
            }
            Runnable c2r = new Runnable() {
                @Override
                public void run() {
                    try {
                        copyStream(clientIn, remoteOut);
                    } catch (IOException ignored) {}
                }
            };
            ExecutorService pool = workers;
            if (pool != null && !pool.isShutdown()) {
                pool.execute(c2r);
            } else {
                Thread t = new Thread(c2r, "RcloneProxyHttpBody");
                t.setDaemon(true);
                t.start();
            }
            try {
                copyStream(remoteIn, clientOut);
            } catch (IOException ignored) {
            } finally {
                closeQuietly(remote);
                closeQuietly(client);
            }
        }

        private static byte[] readHeaderBlock(InputStream in) throws IOException {
            ByteArrayOutputStream baos = new ByteArrayOutputStream(512);
            int state = 0; // matches \r\n\r\n
            int lfCount = 0; // fallback for bare \n\n
            int b;
            while ((b = in.read()) != -1) {
                baos.write(b);
                if (baos.size() > MAX_HEADER_BYTES) {
                    throw new IOException("HTTP proxy header too large");
                }
                if (state == 0 && b == '\r') state = 1;
                else if (state == 1 && b == '\n') state = 2;
                else if (state == 2 && b == '\r') state = 3;
                else if (state == 3 && b == '\n') return baos.toByteArray();
                else state = (b == '\r') ? 1 : 0;

                if (b == '\n') {
                    lfCount++;
                    if (lfCount >= 2 && state == 0) {
                        return baos.toByteArray();
                    }
                } else if (b != '\r') {
                    lfCount = 0;
                }
            }
            return baos.size() > 0 ? baos.toByteArray() : null;
        }

        private static void copyStream(InputStream in, OutputStream out) throws IOException {
            byte[] buf = new byte[16384];
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
                out.flush();
            }
        }

        private static void sendError(OutputStream out, int code, String reason) {
            try {
                String msg = "HTTP/1.1 " + code + " " + reason + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                out.write(msg.getBytes(StandardCharsets.ISO_8859_1));
                out.flush();
            } catch (IOException ignored) {}
        }

        private static Socket connectViaAndroidDns(String host, int port) throws IOException {
            InetAddress[] addrs;
            try {
                addrs = InetAddress.getAllByName(host);
            } catch (Exception e) {
                addrs = new InetAddress[]{ InetAddress.getByName(host) };
            }
            if (addrs == null || addrs.length == 0) {
                throw new IOException("DNS lookup failed for " + host);
            }
            List<InetAddress> ordered = new ArrayList<>(addrs.length);
            for (InetAddress a : addrs) {
                if (a instanceof Inet4Address) ordered.add(a);
            }
            for (InetAddress a : addrs) {
                if (!(a instanceof Inet4Address)) ordered.add(a);
            }
            IOException lastErr = null;
            int timeoutMs = ordered.size() > 1 ? 8000 : CONNECT_TIMEOUT_MS;
            for (InetAddress addr : ordered) {
                Socket s = new Socket();
                try {
                    s.setTcpNoDelay(true);
                    s.connect(new InetSocketAddress(addr, port), timeoutMs);
                    return s;
                } catch (IOException ioe) {
                    closeQuietly(s);
                    lastErr = ioe;
                }
            }
            throw (lastErr != null) ? lastErr : new IOException("Unable to connect to " + host + ":" + port);
        }

        private static class HostPort {
            final String host;
            final int port;
            HostPort(String host, int port) {
                this.host = host;
                this.port = port;
            }
        }

        private static HostPort parseHostPort(String authority, int defaultPort) {
            if (authority == null) return null;
            String s = authority.trim();
            if (s.isEmpty()) return null;
            int at = s.lastIndexOf('@');
            if (at >= 0) s = s.substring(at + 1);
            String host;
            int port = defaultPort;
            if (s.startsWith("[")) {
                int end = s.indexOf(']');
                if (end <= 1) return null;
                host = s.substring(1, end);
                if (end + 1 < s.length() && s.charAt(end + 1) == ':') {
                    try {
                        port = Integer.parseInt(s.substring(end + 2));
                    } catch (NumberFormatException e) {
                        return null;
                    }
                }
            } else {
                int colon = s.lastIndexOf(':');
                if (colon > 0 && s.indexOf(':') == colon) {
                    host = s.substring(0, colon);
                    try {
                        port = Integer.parseInt(s.substring(colon + 1));
                    } catch (NumberFormatException e) {
                        return null;
                    }
                } else {
                    host = s;
                }
            }
            if (host.isEmpty() || port <= 0 || port > 65535) return null;
            return new HostPort(host, port);
        }

        private static void closeQuietly(Socket s) {
            if (s != null) {
                try { s.close(); } catch (IOException ignored) {}
            }
        }
    }

    private final Context appContext;
    private final Object lock = new Object();
    private final Object configLock = new Object();
    private final LocalProxyServer localProxy = new LocalProxyServer();
    private final Map<String, WebDavServerEntry> activeServers = new LinkedHashMap<>();
    private final Map<String, JSONObject> originCache = new HashMap<>();

    private String oauthStatus = "idle"; // idle | pending | success | failed
    private String oauthRemote = "";
    private String oauthProvider = "";
    private String oauthAuthUrl = "";
    private String oauthMessage = "";
    private long oauthUpdatedAt = 0L;

    public CloudManager(Context context) {
        this.appContext = context.getApplicationContext();
    }

    public static boolean isExcludedVideoName(String filename) {
        if (filename == null) return false;
        String ext = getExtensionLower(filename);
        return !ext.isEmpty() && EXCLUDED_VIDEO_EXT.contains(ext);
    }

    public static boolean isSupportedImageName(String filename) {
        if (filename == null) return false;
        String ext = getExtensionLower(filename);
        if (ext.isEmpty() || EXCLUDED_VIDEO_EXT.contains(ext)) return false;
        return SUPPORTED_IMAGE_EXT.contains(ext);
    }

    private static String getExtensionLower(String name) {
        if (name == null) return "";
        int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        String base = (slash >= 0) ? name.substring(slash + 1) : name;
        int dot = base.lastIndexOf('.');
        if (dot <= 0 || dot == base.length() - 1) return "";
        return base.substring(dot).toLowerCase(Locale.US);
    }

    private static boolean isNoexecAndroidStorage(File f) {
        if (f == null) return false;
        String raw = f.getAbsolutePath().replace('\\', '/');
        String canon = raw;
        try {
            canon = f.getCanonicalPath().replace('\\', '/');
        } catch (IOException ignored) {}
        for (String pref : NOEXEC_PREFIXES) {
            String bare = pref.endsWith("/") ? pref.substring(0, pref.length() - 1) : pref;
            if (raw.equals(bare) || raw.startsWith(pref) || canon.equals(bare) || canon.startsWith(pref)) {
                return true;
            }
        }
        return false;
    }

    public File getRcloneBinDir() {
        return new File(appContext.getFilesDir(), "bin");
    }

    public File getRcloneTargetFile() {
        return new File(getRcloneBinDir(), "rclone");
    }

    public File getRcloneConfigFile() {
        File cfgDir = new File(appContext.getFilesDir(), "rclone");
        if (!cfgDir.exists()) cfgDir.mkdirs();
        return new File(cfgDir, "rclone.conf");
    }

    public File getGoogleOauthProfileFile() {
        File profDir = new File(appContext.getFilesDir(), "_app_profile");
        if (!profDir.exists()) profDir.mkdirs();
        return new File(profDir, "google_oauth.json");
    }

    private static boolean isGoogleRcloneType(String rtype) {
        if (rtype == null) return false;
        String low = rtype.trim().toLowerCase(Locale.US);
        return "drive".equals(low) || "google photos".equals(low) || "googlephotos".equals(low);
    }

    private static String maskOauthSecret(String secret) {
        String s = secret == null ? "" : secret.trim();
        if (s.isEmpty()) return "";
        if (s.length() <= 8) {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < s.length(); i++) sb.append('•');
            return sb.toString();
        }
        return s.substring(0, 4) + "••••" + s.substring(s.length() - 4);
    }

    private String[] loadRawGoogleOauthPair() {
        synchronized (configLock) {
            File f = getGoogleOauthProfileFile();
            if (!f.isFile()) return new String[]{"", ""};
            try {
                JSONObject doc = new JSONObject(readFileUtf8(f));
                String encSec = doc.optString("client_secret_enc", "").trim();
                String plainSec = !encSec.isEmpty()
                    ? SecurityHelper.unprotectSecret(encSec)
                    : SecurityHelper.unprotectSecret(doc.optString("client_secret", "").trim());
                return new String[]{
                    doc.optString("client_id", "").trim(),
                    plainSec
                };
            } catch (Exception ignored) {
                return new String[]{"", ""};
            }
        }
    }

    public JSONObject getGoogleOauthJson() throws Exception {
        String[] pair = loadRawGoogleOauthPair();
        String cid = pair[0];
        String csec = pair[1];
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("configured", !cid.isEmpty() && !csec.isEmpty());
        o.put("client_id", cid);
        o.put("has_client_secret", !csec.isEmpty());
        o.put("masked_secret", maskOauthSecret(csec));
        o.put("profile_path", getGoogleOauthProfileFile().getAbsolutePath());
        o.put("rclone_config_path", getRcloneConfigFile().getAbsolutePath());
        return o;
    }

    public List<String> syncGoogleOauthToRcloneConf(String clientId, String clientSecret) {
        String cid = clientId == null ? "" : clientId.trim();
        String csec = clientSecret == null ? "" : clientSecret.trim();
        List<String> updatedRemotes = new ArrayList<>();
        synchronized (configLock) {
            File cfgFile = getRcloneConfigFile();
            if (!cfgFile.isFile()) return updatedRemotes;
            try {
                String raw = readFileUtf8(cfgFile);
                String[] lines = raw.split("\\r?\\n", -1);
                List<String> preamble = new ArrayList<>();
                List<String> secNames = new ArrayList<>();
                List<List<String>> secBlocks = new ArrayList<>();
                String curName = null;
                List<String> curBlock = null;
                for (String ln : lines) {
                    String st = ln == null ? "" : ln.trim();
                    if (st.startsWith("[") && st.endsWith("]") && st.length() > 2) {
                        if (curName != null) {
                            secNames.add(curName);
                            secBlocks.add(curBlock);
                        }
                        curName = st.substring(1, st.length() - 1).trim();
                        curBlock = new ArrayList<>();
                        curBlock.add(ln);
                    } else if (curName == null) {
                        preamble.add(ln);
                    } else {
                        curBlock.add(ln);
                    }
                }
                if (curName != null) {
                    secNames.add(curName);
                    secBlocks.add(curBlock);
                }

                List<String> outLines = new ArrayList<>(preamble);
                for (int idx = 0; idx < secNames.size(); idx++) {
                    String sName = secNames.get(idx);
                    List<String> block = secBlocks.get(idx);
                    String secType = "";
                    for (int j = 1; j < block.size(); j++) {
                        String st = block.get(j) == null ? "" : block.get(j).trim();
                        if (st.isEmpty() || st.startsWith("#") || st.startsWith(";")) continue;
                        int eq = st.indexOf('=');
                        if (eq > 0 && "type".equalsIgnoreCase(st.substring(0, eq).trim())) {
                            secType = st.substring(eq + 1).trim().toLowerCase(Locale.US);
                            break;
                        }
                    }
                    if (!isGoogleRcloneType(secType)) {
                        outLines.addAll(block);
                        continue;
                    }

                    List<String> newSec = new ArrayList<>();
                    newSec.add(block.get(0));
                    boolean seenCid = false;
                    boolean seenCsec = false;
                    int typeIdx = -1;
                    for (int j = 1; j < block.size(); j++) {
                        String sln = block.get(j);
                        String st = sln == null ? "" : sln.trim();
                        if (!st.isEmpty() && !st.startsWith("#") && !st.startsWith(";")) {
                            int eq = st.indexOf('=');
                            if (eq > 0) {
                                String kl = st.substring(0, eq).trim().toLowerCase(Locale.US);
                                if ("type".equals(kl) && typeIdx < 0) {
                                    newSec.add(sln);
                                    typeIdx = newSec.size() - 1;
                                    continue;
                                }
                                if ("client_id".equals(kl)) {
                                    if (!seenCid) {
                                        newSec.add(cid.isEmpty() ? "client_id = " : ("client_id = " + cid));
                                        seenCid = true;
                                    }
                                    continue;
                                }
                                if ("client_secret".equals(kl)) {
                                    if (!seenCsec) {
                                        newSec.add(csec.isEmpty() ? "client_secret = " : ("client_secret = " + csec));
                                        seenCsec = true;
                                    }
                                    continue;
                                }
                            }
                        }
                        newSec.add(sln);
                    }
                    int insPos = typeIdx >= 1 ? (typeIdx + 1) : 1;
                    if (!seenCsec) {
                        newSec.add(insPos, csec.isEmpty() ? "client_secret = " : ("client_secret = " + csec));
                    }
                    if (!seenCid) {
                        newSec.add(insPos, cid.isEmpty() ? "client_id = " : ("client_id = " + cid));
                    }
                    outLines.addAll(newSec);
                    updatedRemotes.add(sName);
                }

                if (!updatedRemotes.isEmpty()) {
                    StringBuilder sb = new StringBuilder();
                    for (int i = 0; i < outLines.size(); i++) {
                        if (i > 0) sb.append('\n');
                        sb.append(outLines.get(i));
                    }
                    String updated = sb.toString();
                    if (!updated.endsWith("\n")) updated += "\n";
                    File tmpFile = new File(cfgFile.getParentFile(), cfgFile.getName() + ".tmp");
                    writeFileUtf8(tmpFile, updated);
                    if (!tmpFile.renameTo(cfgFile)) {
                        writeFileUtf8(cfgFile, updated);
                        tmpFile.delete();
                    }
                }
            } catch (Exception ignored) {}
        }
        return updatedRemotes;
    }

    public JSONObject saveGoogleOauthJson(JSONObject body) throws Exception {
        boolean clear = body != null && body.optBoolean("clear", false);
        String[] existing = loadRawGoogleOauthPair();
        String existingMasked = maskOauthSecret(existing[1]);
        String cid;
        String csec;
        if (clear) {
            cid = "";
            csec = "";
        } else {
            cid = body != null ? body.optString("client_id", "").trim() : "";
            String rawSec = body != null ? body.optString("client_secret", "").trim() : "";
            if (rawSec.isEmpty() || (!existingMasked.isEmpty() && existingMasked.equals(rawSec))) {
                csec = !cid.isEmpty() ? existing[1] : "";
            } else {
                csec = rawSec;
            }
            if (!cid.isEmpty() && csec.isEmpty()) {
                return new JSONObject().put("ok", false)
                    .put("message", "กรุณากรอก Google Client Secret คู่กับ Google Client ID ด้วย");
            }
            if (!csec.isEmpty() && cid.isEmpty()) {
                return new JSONObject().put("ok", false)
                    .put("message", "กรุณากรอก Google Client ID คู่กับ Google Client Secret ด้วย");
            }
        }

        synchronized (configLock) {
            File f = getGoogleOauthProfileFile();
            JSONObject doc = new JSONObject();
            String encSec = csec.isEmpty() ? "" : SecurityHelper.protectSecret(csec);
            doc.put("client_id", cid);
            doc.put("client_secret_enc", encSec);
            doc.put("encrypted", !encSec.isEmpty());
            doc.put("updated_at", System.currentTimeMillis() / 1000.0);
            File tmp = new File(f.getParentFile(), f.getName() + ".tmp");
            writeFileUtf8(tmp, doc.toString(2) + "\n");
            if (!tmp.renameTo(f)) {
                writeFileUtf8(f, doc.toString(2) + "\n");
                tmp.delete();
            }
        }

        List<String> updated = syncGoogleOauthToRcloneConf(cid, csec);
        JSONObject resp = getGoogleOauthJson();
        JSONArray updArr = new JSONArray();
        for (String r : updated) updArr.put(r);
        resp.put("updated_remotes", updArr);
        if (clear || (cid.isEmpty() && csec.isEmpty())) {
            resp.put("message", "ล้างค่า Custom Google OAuth ในเครื่องและอัปเดต rclone.conf เรียบร้อยแล้ว");
        } else {
            String note = updated.isEmpty() ? "" : (" (อัปเดต " + updated.size() + " บัญชีใน rclone.conf)");
            resp.put("message", "✅ บันทึก Custom Google OAuth ลง _app_profile เรียบร้อยแล้ว" + note);
        }
        return resp;
    }

    public String getDownloadUrl() {
        try {
            String[] abis = (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) ? Build.SUPPORTED_ABIS : new String[]{Build.CPU_ABI};
            if (abis != null && abis.length > 0) {
                for (String abi : abis) {
                    if (abi == null) continue;
                    String low = abi.toLowerCase(Locale.US);
                    if (low.contains("arm64") || low.contains("aarch64")) {
                        return RCLONE_ANDROID_ARM64_URL;
                    }
                }
                String primary = abis[0] != null ? abis[0].toLowerCase(Locale.US) : "";
                if (primary.contains("x86_64")) {
                    return "https://downloads.rclone.org/rclone-current-linux-amd64.zip";
                }
                if (primary.equals("x86") || primary.contains("i686")) {
                    return "https://downloads.rclone.org/rclone-current-linux-386.zip";
                }
                if (primary.contains("armeabi")) {
                    return "https://downloads.rclone.org/rclone-current-linux-arm-v7.zip";
                }
            }
        } catch (Exception ignored) {}
        return RCLONE_ANDROID_ARM64_URL;
    }

    private static boolean isUsableBinary(File f) {
        try {
            return f != null && !isNoexecAndroidStorage(f) && f.isFile() && f.length() > 0 && f.canExecute();
        } catch (Exception e) {
            return false;
        }
    }

    public File getNativeLibraryDir() {
        try {
            String nativeDir = appContext.getApplicationInfo().nativeLibraryDir;
            if (nativeDir != null && !nativeDir.trim().isEmpty()) {
                return new File(nativeDir.trim());
            }
        } catch (Exception ignored) {}
        return null;
    }

    public File getNativeRcloneFile() {
        File nativeDir = getNativeLibraryDir();
        return nativeDir != null ? new File(nativeDir, "librclone.so") : null;
    }

    public File getRcloneBinary() {
        return findRcloneBinary();
    }

    public File findRcloneBinary() {
        // 1. Primary (Android API 29+ W^X / SELinux compliant): bundled nativeLibraryDir/librclone.so
        File nativeBin = getNativeRcloneFile();
        if (isUsableBinary(nativeBin)) {
            return nativeBin;
        }
        // 2. Fallback for Android < API 29: app-private filesDir/bin/rclone
        if (Build.VERSION.SDK_INT < 29) {
            File privateBin = getRcloneTargetFile();
            if (isUsableBinary(privateBin)) {
                return privateBin;
            }
        }
        // 3. Fallback: system PATH (skipping noexec shared storage)
        String pathEnv = System.getenv("PATH");
        if (pathEnv != null && !pathEnv.isEmpty()) {
            for (String dir : pathEnv.split(File.pathSeparator)) {
                if (dir == null || dir.trim().isEmpty()) continue;
                File cand = new File(dir.trim(), "rclone");
                if (isUsableBinary(cand)) return cand;
            }
        }
        return null;
    }

    private int ensureLocalProxyStarted() {
        try {
            return localProxy.start();
        } catch (IOException ignored) {
            return localProxy.getPort();
        }
    }

    public int getLocalProxyPort() {
        return localProxy.getPort();
    }

    private ProcessBuilder buildRcloneProcess(File rcloneBin, List<String> args) {
        List<String> cmd = new ArrayList<>();
        cmd.add(rcloneBin.getAbsolutePath());
        cmd.addAll(args);
        ProcessBuilder pb = new ProcessBuilder(cmd);
        Map<String, String> env = pb.environment();
        File filesDir = appContext.getFilesDir();
        File cfgFile = getRcloneConfigFile();
        File xdgCfg = new File(filesDir, ".config");
        File xdgCache = new File(filesDir, ".cache");
        if (!xdgCfg.exists()) xdgCfg.mkdirs();
        if (!xdgCache.exists()) xdgCache.mkdirs();

        env.put("HOME", filesDir.getAbsolutePath());
        env.put("RCLONE_CONFIG", cfgFile.getAbsolutePath());
        env.put("XDG_CONFIG_HOME", xdgCfg.getAbsolutePath());
        env.put("XDG_CACHE_HOME", xdgCache.getAbsolutePath());
        env.put("TMPDIR", appContext.getCacheDir().getAbsolutePath());

        // Route all rclone outbound HTTP/HTTPS connections through our local Java CONNECT proxy
        // so DNS resolution uses Android's Java network stack (fixes Go /etc/resolv.conf failure on API 29+).
        int proxyPort = ensureLocalProxyStarted();
        if (proxyPort > 0) {
            String proxyUrl = "http://127.0.0.1:" + proxyPort;
            env.put("HTTP_PROXY", proxyUrl);
            env.put("HTTPS_PROXY", proxyUrl);
            env.put("http_proxy", proxyUrl);
            env.put("https_proxy", proxyUrl);
            env.put("NO_PROXY", "127.0.0.1,localhost");
            env.put("no_proxy", "127.0.0.1,localhost");
        }

        // Ensure Go's crypto/x509 can locate Android system CA certificates (including Android 14+ Conscrypt APEX).
        if (!env.containsKey("SSL_CERT_DIR") || env.get("SSL_CERT_DIR") == null || env.get("SSL_CERT_DIR").trim().isEmpty()) {
            StringBuilder certDirs = new StringBuilder();
            String[] candidates = new String[]{
                "/apex/com.android.conscrypt/cacerts",
                "/system/etc/security/cacerts"
            };
            for (String dir : candidates) {
                File f = new File(dir);
                if (f.isDirectory() && f.canRead()) {
                    if (certDirs.length() > 0) certDirs.append(File.pathSeparator);
                    certDirs.append(dir);
                }
            }
            if (certDirs.length() > 0) {
                env.put("SSL_CERT_DIR", certDirs.toString());
            }
        }

        String binDirPath = getRcloneBinDir().getAbsolutePath();
        String curPath = env.get("PATH");
        if (curPath == null || curPath.isEmpty()) {
            env.put("PATH", binDirPath);
        } else if (!curPath.contains(binDirPath)) {
            env.put("PATH", binDirPath + File.pathSeparator + curPath);
        }
        pb.directory(filesDir);
        return pb;
    }

    private static boolean isProcessAlive(Process p) {
        if (p == null) return false;
        try {
            p.exitValue();
            return false;
        } catch (IllegalThreadStateException e) {
            return true;
        }
    }

    private static boolean waitForProcess(Process p, long timeoutMs) {
        long deadline = System.currentTimeMillis() + Math.max(200L, timeoutMs);
        while (System.currentTimeMillis() < deadline) {
            if (!isProcessAlive(p)) return true;
            try {
                Thread.sleep(40L);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return !isProcessAlive(p);
            }
        }
        return !isProcessAlive(p);
    }

    private ExecResult runRclone(List<String> args, long timeoutMs) throws IOException {
        File rcloneBin = findRcloneBinary();
        if (rcloneBin == null) {
            throw new IOException("ยังไม่ได้ติดตั้ง rclone");
        }
        ProcessBuilder pb = buildRcloneProcess(rcloneBin, args);
        final Process proc = pb.start();
        final ByteArrayOutputStream outBuf = new ByteArrayOutputStream();
        final ByteArrayOutputStream errBuf = new ByteArrayOutputStream();
        Thread tOut = new Thread(new Runnable() {
            @Override
            public void run() {
                drainStream(proc.getInputStream(), outBuf);
            }
        }, "RcloneStdout");
        Thread tErr = new Thread(new Runnable() {
            @Override
            public void run() {
                drainStream(proc.getErrorStream(), errBuf);
            }
        }, "RcloneStderr");
        tOut.start();
        tErr.start();
        boolean finished = waitForProcess(proc, timeoutMs);
        if (!finished) {
            proc.destroy();
            throw new IOException("คำสั่ง rclone หมดเวลา (timeout " + (timeoutMs / 1000L) + "s)");
        }
        try { tOut.join(1000L); } catch (InterruptedException ignored) {}
        try { tErr.join(1000L); } catch (InterruptedException ignored) {}
        ExecResult r = new ExecResult();
        r.exitCode = proc.exitValue();
        r.stdout = outBuf.toString("UTF-8");
        r.stderr = errBuf.toString("UTF-8");
        return r;
    }

    private static void drainStream(InputStream is, ByteArrayOutputStream target) {
        if (is == null) return;
        byte[] buf = new byte[8192];
        int n;
        try {
            while ((n = is.read(buf)) > 0) {
                target.write(buf, 0, n);
            }
        } catch (IOException ignored) {}
    }

    public String getRcloneVersion() {
        if (findRcloneBinary() == null) return "";
        try {
            ExecResult res = runRclone(Collections.singletonList("version"), 6000L);
            if (res.exitCode == 0 && res.stdout != null && !res.stdout.trim().isEmpty()) {
                String[] lines = res.stdout.trim().split("\\r?\\n");
                return lines.length > 0 ? lines[0].trim() : "";
            }
        } catch (Exception ignored) {}
        return "";
    }

    public static JSONArray buildProvidersArray() {
        JSONArray arr = new JSONArray();
        try {
            arr.put(makeProvider("drive", "Google Drive", "🟢", "oauth", "google_drive", true, true,
                "เชื่อมต่อผ่าน Google OAuth (เบราว์เซอร์)", null, null, null, null));
            arr.put(makeProvider("googlephotos", "Google Photos", "🖼️", "picker_takeout", "google_photos", false, false,
                "โหมด Picker / Takeout (Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ)",
                "โหมด Picker / Takeout", GOOGLE_PHOTOS_PICKER_URL, GOOGLE_PHOTOS_TAKEOUT_URL,
                "Google ไม่อนุญาตให้แอปภายนอกสั่งลบไฟล์ใน Google Photos โดยตรง ต้องกดลบในแอป Google Photos เอง"));
            arr.put(makeProvider("onedrive", "OneDrive", "🔵", "oauth", "onedrive", true, true,
                "เชื่อมต่อผ่าน Microsoft OAuth (เบราว์เซอร์)", null, null, null, null));
            arr.put(makeProvider("iclouddrive", "iCloud Drive", "🍎", "credentials", "icloud_drive", true, true,
                "ใช้ Apple ID + รหัสผ่าน (รองรับ 2FA / App-Specific Password)", null, null, null, null));
            arr.put(makeProvider("dropbox", "Dropbox", "📦", "oauth", "dropbox", true, true,
                "เชื่อมต่อผ่าน Dropbox OAuth (เบราว์เซอร์)", null, null, null, null));
            arr.put(makeProvider("pcloud", "pCloud", "☁️", "oauth", "pcloud", true, true,
                "เชื่อมต่อผ่าน pCloud OAuth (เบราว์เซอร์)", null, null, null, null));
            arr.put(makeProvider("box", "Box", "📁", "oauth", "box", true, true,
                "เชื่อมต่อผ่าน Box OAuth (เบราว์เซอร์)", null, null, null, null));
        } catch (Exception ignored) {}
        return arr;
    }

    private static JSONObject makeProvider(
        String id, String name, String icon, String authMode, String defaultRemote,
        boolean supportsConnect, boolean supportsDelete, String hint,
        String badge, String pickerUrl, String takeoutUrl, String deletePolicyNote
    ) throws Exception {
        JSONObject p = new JSONObject();
        p.put("id", id);
        p.put("name", name);
        p.put("icon", icon);
        p.put("auth_mode", authMode);
        p.put("default_remote", defaultRemote);
        p.put("supports_rclone_connect", supportsConnect);
        p.put("supports_remote_delete", supportsDelete);
        p.put("hint", hint);
        if (badge != null) p.put("badge", badge);
        if (pickerUrl != null) p.put("picker_url", pickerUrl);
        if (takeoutUrl != null) p.put("takeout_url", takeoutUrl);
        if (deletePolicyNote != null) p.put("delete_policy_note", deletePolicyNote);
        return p;
    }

    private static JSONObject findProviderMeta(String providerId) {
        JSONArray arr = buildProvidersArray();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject p = arr.optJSONObject(i);
            if (p != null && providerId.equals(p.optString("id"))) {
                return p;
            }
        }
        return null;
    }

    private static String validateRemoteName(String raw) {
        String cleaned = (raw == null ? "" : raw.trim());
        while (cleaned.endsWith(":")) {
            cleaned = cleaned.substring(0, cleaned.length() - 1);
        }
        if (!REMOTE_NAME_RE.matcher(cleaned).matches()) {
            throw new IllegalArgumentException("ชื่อบัญชีคลาวด์ต้องขึ้นต้นด้วยตัวอักษร/ตัวเลข และใช้ได้เฉพาะ A-Z, 0-9, _ หรือ - (ไม่เกิน 48 ตัวอักษร)");
        }
        return cleaned;
    }

    private JSONObject getOauthJobSnapshot() throws Exception {
        JSONObject o = new JSONObject();
        synchronized (lock) {
            o.put("status", oauthStatus);
            o.put("remote", oauthRemote);
            o.put("provider", oauthProvider);
            o.put("auth_url", oauthAuthUrl);
            o.put("message", oauthMessage);
            o.put("updated_at", oauthUpdatedAt / 1000.0);
        }
        return o;
    }

    private Map<String, Map<String, String>> parseRcloneConfigSections() {
        Map<String, Map<String, String>> sections = new LinkedHashMap<>();
        synchronized (configLock) {
            File cfgFile = getRcloneConfigFile();
            if (!cfgFile.isFile()) return sections;
            try {
                String content = readFileUtf8(cfgFile);
                String[] lines = content.split("\\r?\\n");
                String curSection = null;
                Map<String, String> curProps = null;
                for (String rawLine : lines) {
                    String trimmed = rawLine == null ? "" : rawLine.trim();
                    if (trimmed.isEmpty() || trimmed.startsWith("#") || trimmed.startsWith(";")) {
                        continue;
                    }
                    if (trimmed.startsWith("[") && trimmed.endsWith("]") && trimmed.length() > 2) {
                        curSection = trimmed.substring(1, trimmed.length() - 1).trim();
                        if (!curSection.isEmpty()) {
                            curProps = sections.get(curSection);
                            if (curProps == null) {
                                curProps = new LinkedHashMap<>();
                                sections.put(curSection, curProps);
                            }
                        } else {
                            curSection = null;
                            curProps = null;
                        }
                        continue;
                    }
                    if (curProps != null) {
                        int eq = trimmed.indexOf('=');
                        if (eq > 0) {
                            String k = trimmed.substring(0, eq).trim().toLowerCase(Locale.US);
                            String v = trimmed.substring(eq + 1).trim();
                            if (!k.isEmpty()) {
                                curProps.put(k, v);
                            }
                        }
                    }
                }
            } catch (Exception ignored) {}
        }
        return sections;
    }

    private static boolean hasNonEmptyProp(Map<String, String> props, String key) {
        if (props == null || key == null) return false;
        String val = props.get(key);
        if (val == null) return false;
        val = val.trim();
        return !val.isEmpty() && !"{}".equals(val) && !"null".equalsIgnoreCase(val);
    }

    private static boolean hasValidToken(Map<String, String> props) {
        if (props == null) return false;
        String tok = props.get("token");
        if (tok == null) return false;
        tok = tok.trim();
        if (tok.isEmpty() || "{}".equals(tok) || "null".equalsIgnoreCase(tok)) return false;
        if (tok.startsWith("{")) {
            try {
                JSONObject obj = new JSONObject(tok);
                return !obj.optString("access_token", "").trim().isEmpty()
                    || !obj.optString("refresh_token", "").trim().isEmpty()
                    || !obj.optString("token", "").trim().isEmpty()
                    || !obj.optString("oauth_token", "").trim().isEmpty();
            } catch (Exception e) {
                return false;
            }
        }
        return true;
    }

    private static boolean isRemoteConfigComplete(String remoteType, Map<String, String> props) {
        if (props == null || props.isEmpty()) return false;
        String type = props.get("type");
        if (type == null || type.trim().isEmpty()) {
            type = remoteType == null ? "" : remoteType.trim();
        }
        type = type.trim().toLowerCase(Locale.US);
        if (type.isEmpty() || "unknown".equals(type)) return false;

        if (hasValidToken(props)) {
            return true;
        }
        if ("iclouddrive".equals(type)) {
            return hasNonEmptyProp(props, "apple_id")
                && (hasNonEmptyProp(props, "password")
                    || hasNonEmptyProp(props, "cookies")
                    || hasNonEmptyProp(props, "trust_token"));
        }
        if ("drive".equals(type)) {
            return hasNonEmptyProp(props, "service_account_file")
                || hasNonEmptyProp(props, "service_account_credentials");
        }
        if ("onedrive".equals(type) || "dropbox".equals(type) || "pcloud".equals(type)
                || "box".equals(type) || "googlephotos".equals(type)) {
            return false;
        }
        if ("http".equals(type)) {
            return hasNonEmptyProp(props, "url");
        }
        if (hasNonEmptyProp(props, "url")
                && (hasNonEmptyProp(props, "user") || hasNonEmptyProp(props, "bearer_token") || hasNonEmptyProp(props, "pass"))) {
            return true;
        }
        if (hasNonEmptyProp(props, "host")
                && (hasNonEmptyProp(props, "user") || hasNonEmptyProp(props, "key_file") || hasNonEmptyProp(props, "pass"))) {
            return true;
        }
        if (hasNonEmptyProp(props, "access_key_id") && hasNonEmptyProp(props, "secret_access_key")) {
            return true;
        }
        if (hasNonEmptyProp(props, "account") && hasNonEmptyProp(props, "key")) {
            return true;
        }
        return false;
    }

    private boolean isRemoteCompleteInConfig(String remoteName) {
        if (remoteName == null || remoteName.trim().isEmpty()) return false;
        Map<String, Map<String, String>> sections = parseRcloneConfigSections();
        Map<String, String> props = sections.get(remoteName.trim());
        return isRemoteConfigComplete(props != null ? props.get("type") : "", props);
    }

    private boolean removeRemoteSectionFromConfig(String remoteName) {
        if (remoteName == null || remoteName.trim().isEmpty()) return false;
        String target = remoteName.trim();
        synchronized (configLock) {
            File cfgFile = getRcloneConfigFile();
            if (!cfgFile.isFile()) return false;
            try {
                String content = readFileUtf8(cfgFile);
                String[] lines = content.split("\\r?\\n", -1);
                List<String> kept = new ArrayList<>(lines.length);
                boolean skipping = false;
                boolean removed = false;
                for (String rawLine : lines) {
                    String trimmed = rawLine == null ? "" : rawLine.trim();
                    if (trimmed.startsWith("[") && trimmed.endsWith("]") && trimmed.length() > 2) {
                        String secName = trimmed.substring(1, trimmed.length() - 1).trim();
                        if (target.equals(secName)) {
                            skipping = true;
                            removed = true;
                            continue;
                        } else {
                            skipping = false;
                        }
                    }
                    if (!skipping) {
                        kept.add(rawLine);
                    }
                }
                if (!removed) return false;

                // Clean up leading/trailing/double blank lines left behind after section removal
                StringBuilder sb = new StringBuilder();
                boolean prevBlank = true;
                for (String line : kept) {
                    boolean blank = (line == null || line.trim().isEmpty());
                    if (blank) {
                        if (!prevBlank) {
                            sb.append('\n');
                            prevBlank = true;
                        }
                    } else {
                        sb.append(line).append('\n');
                        prevBlank = false;
                    }
                }
                String updated = sb.toString().trim();
                if (!updated.isEmpty()) updated += "\n";

                File tmpFile = new File(cfgFile.getParentFile(), cfgFile.getName() + ".tmp");
                writeFileUtf8(tmpFile, updated);
                if (!tmpFile.renameTo(cfgFile)) {
                    writeFileUtf8(cfgFile, updated);
                    tmpFile.delete();
                }
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }
    }

    private void cleanupIncompleteRemote(String remoteName) {
        if (remoteName == null || remoteName.trim().isEmpty()) return;
        String target = remoteName.trim();
        try {
            if (findRcloneBinary() != null) {
                runRclone(Arrays.asList("config", "delete", target), 8000L);
            }
        } catch (Exception ignored) {}
        removeRemoteSectionFromConfig(target);
    }

    public JSONArray listRemotes() throws Exception {
        return listRemotesArray();
    }

    public JSONArray listRemotesArray() throws Exception {
        JSONArray out = new JSONArray();
        if (findRcloneBinary() == null) return out;

        List<String> lines = new ArrayList<>();
        try {
            ExecResult r = runRclone(Arrays.asList("listremotes", "--long"), 10000L);
            if (r.exitCode == 0 && r.stdout != null && !r.stdout.trim().isEmpty()) {
                lines.addAll(Arrays.asList(r.stdout.split("\\r?\\n")));
            } else {
                ExecResult r2 = runRclone(Collections.singletonList("listremotes"), 10000L);
                if (r2.exitCode == 0 && r2.stdout != null) {
                    lines.addAll(Arrays.asList(r2.stdout.split("\\r?\\n")));
                }
            }
        } catch (Exception ignored) {
            return out;
        }

        Map<String, Map<String, String>> configSections = parseRcloneConfigSections();
        Map<String, WebDavServerEntry> snap;
        String activePendingRemote = "";
        synchronized (lock) {
            snap = new HashMap<>(activeServers);
            if ("pending".equals(oauthStatus) && oauthRemote != null) {
                activePendingRemote = oauthRemote;
            }
        }

        List<String> staleIncomplete = new ArrayList<>();
        for (String raw : lines) {
            String line = raw == null ? "" : raw.trim();
            int colon = line.indexOf(':');
            if (colon <= 0) continue;
            String rname = line.substring(0, colon).trim();
            String rest = line.substring(colon + 1).trim();
            String rtype = rest.isEmpty() ? "unknown" : rest.split("\\s+")[0].toLowerCase(Locale.US);
            if (rname.isEmpty()) continue;

            Map<String, String> props = configSections.get(rname);
            if (!isRemoteConfigComplete(rtype, props)) {
                if (!rname.equals(activePendingRemote)) {
                    staleIncomplete.add(rname);
                }
                continue;
            }

            JSONObject pmeta = findProviderMeta(rtype);
            WebDavServerEntry srv = snap.get(rname);
            boolean alive = (srv != null && isProcessAlive(srv.proc));

            JSONObject item = new JSONObject();
            item.put("name", rname);
            item.put("provider", rtype);
            item.put("provider_name", pmeta != null ? pmeta.optString("name", rtype.toUpperCase(Locale.US)) : ("unknown".equals(rtype) ? "Cloud Remote" : rtype.toUpperCase(Locale.US)));
            item.put("icon", pmeta != null ? pmeta.optString("icon", "☁️") : "☁️");
            item.put("webdav_active", alive);
            item.put("webdav_url", alive ? srv.url : "");
            item.put("webdav_port", alive ? srv.port : 0);
            item.put("local_sync_dir", alive ? srv.localSyncDir : "");
            out.put(item);
        }

        // Clean up any orphaned incomplete sections left in rclone.conf when no OAuth is pending for them
        for (String stale : staleIncomplete) {
            removeRemoteSectionFromConfig(stale);
        }
        return out;
    }

    public JSONObject getCloudStatus() throws Exception {
        return getStatusJson();
    }

    public JSONObject getStatusJson() throws Exception {
        File bin = getRcloneBinary();
        File nativeBin = getNativeRcloneFile();
        boolean bundledNative = isUsableBinary(nativeBin) && bin != null && bin.getAbsolutePath().equals(nativeBin.getAbsolutePath());
        boolean installed = (bin != null);
        JSONArray remotes = installed ? listRemotesArray() : new JSONArray();
        JSONArray activeList = new JSONArray();
        synchronized (lock) {
            Iterator<Map.Entry<String, WebDavServerEntry>> it = activeServers.entrySet().iterator();
            while (it.hasNext()) {
                Map.Entry<String, WebDavServerEntry> e = it.next();
                WebDavServerEntry srv = e.getValue();
                if (isProcessAlive(srv.proc)) {
                    JSONObject s = new JSONObject();
                    s.put("remote", srv.remote);
                    s.put("url", srv.url);
                    s.put("port", srv.port);
                    s.put("local_sync_dir", srv.localSyncDir);
                    activeList.put(s);
                } else {
                    it.remove();
                }
            }
        }
        File nativeDir = getNativeLibraryDir();
        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("installed", installed);
        resp.put("bundled_native_lib", bundledNative);
        resp.put("binary_path", installed ? bin.getAbsolutePath() : "");
        resp.put("native_lib_dir", nativeDir != null ? nativeDir.getAbsolutePath() : "");
        resp.put("install_dir", nativeDir != null ? nativeDir.getAbsolutePath() : getRcloneBinDir().getAbsolutePath());
        resp.put("download_url", getDownloadUrl());
        resp.put("version", installed ? getRcloneVersion() : "");
        resp.put("platform", "android");
        resp.put("install_hint", bundledNative
            ? "พร้อมใช้งานจาก Native Library ในตัวแอป (librclone.so)"
            : "ติดตั้ง APK เวอร์ชันล่าสุดที่มี librclone.so ในตัว (ไม่ต้องใช้ Termux)");
        resp.put("providers", buildProvidersArray());
        resp.put("remotes", remotes);
        resp.put("active_servers", activeList);
        resp.put("oauth_job", getOauthJobSnapshot());
        resp.put("google_oauth", getGoogleOauthJson());
        resp.put("local_proxy_port", localProxy.getPort());
        return resp;
    }

    public JSONObject getRemotesJson() throws Exception {
        JSONObject st = getStatusJson();
        JSONObject resp = new JSONObject();
        resp.put("ok", true);
        resp.put("installed", st.optBoolean("installed", false));
        resp.put("version", st.optString("version", ""));
        resp.put("platform", "android");
        resp.put("providers", st.optJSONArray("providers"));
        resp.put("remotes", st.optJSONArray("remotes"));
        resp.put("active_servers", st.optJSONArray("active_servers"));
        resp.put("oauth_job", st.optJSONObject("oauth_job"));
        return resp;
    }

    public JSONObject installRclone() throws Exception {
        return installRcloneJson();
    }

    public JSONObject installRcloneJson() throws Exception {
        // 1. Prefer bundled SELinux/W^X-compliant nativeLibraryDir/librclone.so immediately
        File nativeBin = getNativeRcloneFile();
        if (isUsableBinary(nativeBin)) {
            String ver = getRcloneVersion();
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("installed", true);
            resp.put("bundled_native_lib", true);
            resp.put("binary_path", nativeBin.getAbsolutePath());
            resp.put("install_dir", nativeBin.getParent());
            resp.put("version", ver);
            resp.put("message", "rclone พร้อมใช้งานแล้วจาก Native Library ของแอป (" + (!ver.isEmpty() ? ver : nativeBin.getAbsolutePath()) + ")");
            return resp;
        }

        File existing = getRcloneBinary();
        if (existing != null) {
            String ver = getRcloneVersion();
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("installed", true);
            resp.put("binary_path", existing.getAbsolutePath());
            resp.put("install_dir", existing.getParent());
            resp.put("version", ver);
            resp.put("message", "ติดตั้ง rclone ไว้แล้ว (" + (!ver.isEmpty() ? ver : existing.getAbsolutePath()) + ")");
            return resp;
        }

        // On Android 10+ (API 29+), SELinux W^X blocks executing downloaded binaries in files/bin/rclone.
        // Require bundled nativeLibraryDir/librclone.so instead of writing an unexecutable file.
        if (Build.VERSION.SDK_INT >= 29) {
            File nativeDir = getNativeLibraryDir();
            String nativeLoc = nativeBin != null ? nativeBin.getAbsolutePath() : "nativeLibraryDir/librclone.so";
            return buildInstallError(
                "ไม่พบไฟล์ Native Library 'librclone.so' ที่ " + nativeLoc
                    + " (Android 10+ บล็อกการรันไฟล์ที่ดาวน์โหลดลง files/bin ด้วยนโยบาย W^X/SELinux — กรุณาอัปเดต APK เวอร์ชันที่มี librclone.so ในตัว)",
                nativeDir != null ? nativeDir : getRcloneBinDir(),
                getDownloadUrl()
            );
        }

        String url = getDownloadUrl();
        File binDir = getRcloneBinDir();
        File targetBin = getRcloneTargetFile();
        File tmpBin = new File(binDir, ".rclone.tmp");

        try {
            if (!binDir.exists() && !binDir.mkdirs()) {
                return buildInstallError("ไม่สามารถสร้างโฟลเดอร์ " + binDir.getAbsolutePath() + " ภายใน App Sandbox ได้", binDir, url);
            }
            if (isNoexecAndroidStorage(binDir)) {
                return buildInstallError("โฟลเดอร์เป้าหมาย " + binDir.getAbsolutePath() + " อยู่บนพื้นที่ noexec ไม่สามารถรันไฟล์ไบนารีได้", binDir, url);
            }

            // 1. Download official Linux ARM64 zip via HttpURLConnection (follow redirects up to 5 hops)
            HttpURLConnection conn = openWithRedirects(url, 5);
            int httpCode = conn.getResponseCode();
            if (httpCode != 200) {
                String msg = conn.getResponseMessage();
                conn.disconnect();
                return buildInstallError("ดาวน์โหลด rclone ไม่สำเร็จ (HTTP " + httpCode + " " + (msg == null ? "" : msg) + ") จาก " + url, binDir, url);
            }

            // 2. Stream ZIP directly through ZipInputStream and extract ONLY the rclone binary
            boolean foundBinary = false;
            List<String> seenEntries = new ArrayList<>();
            try (InputStream rawIn = new BufferedInputStream(conn.getInputStream(), 32768);
                 ZipInputStream zis = new ZipInputStream(rawIn)) {
                ZipEntry entry;
                while ((entry = zis.getNextEntry()) != null) {
                    if (entry.isDirectory()) {
                        zis.closeEntry();
                        continue;
                    }
                    String entryName = entry.getName();
                    if (seenEntries.size() < 6) seenEntries.add(entryName);
                    String baseName = new File(entryName).getName();
                    if ("rclone".equalsIgnoreCase(baseName)) {
                        try (FileOutputStream fos = new FileOutputStream(tmpBin)) {
                            byte[] buf = new byte[65536];
                            int n;
                            while ((n = zis.read(buf)) > 0) {
                                fos.write(buf, 0, n);
                            }
                            fos.flush();
                        }
                        foundBinary = true;
                        zis.closeEntry();
                        break;
                    }
                    zis.closeEntry();
                }
            } finally {
                conn.disconnect();
            }

            if (!foundBinary || !tmpBin.isFile() || tmpBin.length() <= 0) {
                if (tmpBin.exists()) tmpBin.delete();
                return buildInstallError("ไม่พบไฟล์ไบนารี 'rclone' ภายในไฟล์ ZIP จาก " + url + " (พบไฟล์: " + seenEntries + ")", binDir, url);
            }

            // 3. Set executable permissions (chmod 0755 equivalent) and move atomically to filesDir/bin/rclone
            tmpBin.setReadable(true, false);
            tmpBin.setWritable(true, true);
            boolean execSetTmp = tmpBin.setExecutable(true, false);
            if (targetBin.exists()) {
                targetBin.delete();
            }
            if (!tmpBin.renameTo(targetBin)) {
                // Fallback copy if renameTo fails across filesystems
                try (FileInputStream fis = new FileInputStream(tmpBin);
                     FileOutputStream fos = new FileOutputStream(targetBin)) {
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = fis.read(buf)) > 0) fos.write(buf, 0, n);
                } finally {
                    tmpBin.delete();
                }
            }
            targetBin.setReadable(true, false);
            targetBin.setWritable(true, true);
            boolean execSetFinal = targetBin.setExecutable(true, false);

            if (!targetBin.isFile() || targetBin.length() <= 0) {
                return buildInstallError("ไฟล์ปลายทาง " + targetBin.getAbsolutePath() + " ว่างเปล่าหรือไม่พบหลังแตกไฟล์", binDir, url);
            }
            if (!targetBin.canExecute()) {
                return buildInstallError(
                    "บันทึกไฟล์ที่ " + targetBin.getAbsolutePath() + " แล้ว แต่ตั้งสิทธิ์รันไฟล์ไม่สำเร็จ (setExecutable="
                        + (execSetTmp || execSetFinal) + ", canExecute=false)",
                    binDir, url
                );
            }

            String ver = getRcloneVersion();
            JSONObject resp = new JSONObject();
            resp.put("ok", true);
            resp.put("installed", true);
            resp.put("binary_path", targetBin.getAbsolutePath());
            resp.put("install_dir", binDir.getAbsolutePath());
            resp.put("download_url", url);
            resp.put("version", ver);
            resp.put("message", "ดาวน์โหลดและติดตั้ง rclone สำเร็จที่ " + targetBin.getAbsolutePath() + (!ver.isEmpty() ? (" (" + ver + ")") : ""));
            return resp;
        } catch (Exception exc) {
            if (tmpBin.exists()) tmpBin.delete();
            String detail = exc.getClass().getSimpleName() + ": " + (exc.getMessage() != null ? exc.getMessage() : exc.toString()) + " (URL: " + url + ")";
            return buildInstallError(detail, binDir, url);
        }
    }

    private static JSONObject buildInstallError(String detail, File binDir, String url) throws Exception {
        JSONObject resp = new JSONObject();
        resp.put("ok", false);
        resp.put("installed", false);
        resp.put("binary_path", "");
        resp.put("install_dir", binDir != null ? binDir.getAbsolutePath() : "");
        resp.put("download_url", url != null ? url : "");
        resp.put("version", "");
        resp.put("error", detail);
        resp.put("message", "ติดตั้ง rclone อัตโนมัติไม่สำเร็จ: " + detail);
        return resp;
    }

    private static HttpURLConnection openWithRedirects(String urlStr, int maxRedirects) throws IOException {
        String current = urlStr;
        for (int i = 0; i <= maxRedirects; i++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(20000);
            conn.setReadTimeout(90000);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.8 (Android)");
            int code = conn.getResponseCode();
            if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (loc == null || loc.trim().isEmpty()) {
                    throw new IOException("HTTP " + code + " redirect without Location header");
                }
                current = new URL(new URL(current), loc.trim()).toString();
                continue;
            }
            return conn;
        }
        throw new IOException("Too many redirects downloading " + urlStr);
    }

    private static String extractOauthAuthUrl(String line) {
        if (line == null || line.isEmpty()) return null;
        if (line.contains("Redirect URL is set to")) return null;
        Matcher mAuth = OAUTH_AUTH_URL_RE.matcher(line);
        if (mAuth.find()) {
            return mAuth.group(0).replaceAll("[.,);\\]]+$", "");
        }
        String low = line.toLowerCase(Locale.US);
        if (low.contains("following link") || low.contains("authorize") || low.contains("oauth")) {
            Matcher m = URL_RE.matcher(line);
            if (m.find()) {
                return m.group(0).replaceAll("[.,);\\]]+$", "");
            }
        }
        return null;
    }

    private void openUrlInExternalBrowser(String url) {
        if (url == null || url.trim().isEmpty()) return;
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url.trim()));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            appContext.startActivity(intent);
        } catch (Exception ignored) {}
    }

    public JSONObject connectRemoteJson(JSONObject body) throws Exception {
        final String provRaw = body.optString("provider", "").trim().toLowerCase(Locale.US);
        final boolean useRcloneFlag = body.optBoolean("use_rclone", false);
        final boolean explicitGphotosRclone = "google photos".equals(provRaw) || ("googlephotos".equals(provRaw) && useRcloneFlag);
        final String prov = "google photos".equals(provRaw) ? "googlephotos" : provRaw;
        final JSONObject provMeta = findProviderMeta(prov);
        if (provMeta == null) {
            return new JSONObject().put("ok", false)
                .put("message", "ไม่รองรับผู้ให้บริการคลาวด์ '" + prov + "' (รองรับ: drive, googlephotos, onedrive, iclouddrive, dropbox, pcloud, box)");
        }
        if (!explicitGphotosRclone && ("picker_takeout".equals(provMeta.optString("auth_mode")) || !provMeta.optBoolean("supports_rclone_connect", true))) {
            JSONObject r = new JSONObject();
            r.put("ok", false);
            r.put("mode", "picker_takeout");
            r.put("provider", prov);
            r.put("picker_url", provMeta.optString("picker_url", GOOGLE_PHOTOS_PICKER_URL));
            r.put("takeout_url", provMeta.optString("takeout_url", GOOGLE_PHOTOS_TAKEOUT_URL));
            r.put("supports_remote_delete", false);
            r.put("message", "Google Photos ใช้โหมด Picker / Takeout (Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ) — กรุณาเลือกรูปผ่าน Google Photos Web / Picker หรือสแกนโฟลเดอร์ Google Takeout ในแท็บ Connect");
            return r;
        }
        final String rcloneType = explicitGphotosRclone ? "google photos" : prov;

        final File rcloneBin = findRcloneBinary();
        if (rcloneBin == null) {
            return new JSONObject().put("ok", false)
                .put("message", "ยังไม่ได้ติดตั้ง rclone กรุณากดปุ่มติดตั้ง rclone อัตโนมัติก่อน");
        }

        final String safeName;
        try {
            String rawName = body.optString("name", "").trim();
            if (rawName.isEmpty()) rawName = provMeta.optString("default_remote", prov);
            safeName = validateRemoteName(rawName);
        } catch (IllegalArgumentException exc) {
            return new JSONObject().put("ok", false).put("message", exc.getMessage());
        }

        JSONObject rawCreds = body.optJSONObject("credentials");
        if (rawCreds == null) rawCreds = body;
        JSONObject creds = new JSONObject(rawCreds.toString());

        String effGoogleCid = "";
        String effGoogleCsec = "";
        if (isGoogleRcloneType(rcloneType)) {
            String reqCid = creds.optString("client_id", "").trim();
            String reqCsec = creds.optString("client_secret", "").trim();
            String[] savedPair = loadRawGoogleOauthPair();
            if (!reqCid.isEmpty() && (!reqCsec.isEmpty() || !savedPair[1].isEmpty())) {
                JSONObject saveReq = new JSONObject();
                saveReq.put("client_id", reqCid);
                saveReq.put("client_secret", !reqCsec.isEmpty() ? reqCsec : savedPair[1]);
                saveReq.put("clear", false);
                JSONObject savedRes = saveGoogleOauthJson(saveReq);
                if (savedRes.optBoolean("ok")) {
                    savedPair = loadRawGoogleOauthPair();
                }
            }
            effGoogleCid = !reqCid.isEmpty() ? reqCid : savedPair[0];
            effGoogleCsec = !reqCsec.isEmpty() ? reqCsec : savedPair[1];
            if (!effGoogleCid.isEmpty()) creds.put("client_id", effGoogleCid);
            if (!effGoogleCsec.isEmpty()) creds.put("client_secret", effGoogleCsec);
            if (!effGoogleCid.isEmpty() && !effGoogleCsec.isEmpty()) {
                syncGoogleOauthToRcloneConf(effGoogleCid, effGoogleCsec);
            }
        }
        final String finalGoogleCid = effGoogleCid;
        final String finalGoogleCsec = effGoogleCsec;

        final List<String> kvArgs = new ArrayList<>();
        boolean hasToken = false;
        boolean hasAppleId = false;
        Iterator<String> kit = creds.keys();
        while (kit.hasNext()) {
            String k = kit.next();
            String keyClean = k == null ? "" : k.trim().toLowerCase(Locale.US);
            if (!ALLOWED_CRED_KEYS.contains(keyClean)) continue;
            String valClean = creds.optString(k, "").trim();
            if (!valClean.isEmpty()) {
                kvArgs.add(keyClean + "=" + valClean);
                if ("token".equals(keyClean)) hasToken = true;
                if ("apple_id".equals(keyClean)) hasAppleId = true;
            }
        }

        boolean useOauth = body.optBoolean("use_oauth", true);
        boolean needsCredsOnly = "credentials".equals(provMeta.optString("auth_mode")) || !useOauth || hasToken;

        if (needsCredsOnly) {
            if ("iclouddrive".equals(prov) && !hasAppleId) {
                return new JSONObject().put("ok", false).put("message", "กรุณาระบุ Apple ID และรหัสผ่านสำหรับ iCloud Drive");
            }
            try {
                List<String> args = new ArrayList<>();
                args.add("config");
                args.add("create");
                args.add(safeName);
                args.add(rcloneType);
                args.addAll(kvArgs);
                args.add("--non-interactive");
                ExecResult res = runRclone(args, 30000L);
                if (res.exitCode == 0 && isRemoteCompleteInConfig(safeName)) {
                    if (isGoogleRcloneType(rcloneType) && !finalGoogleCid.isEmpty() && !finalGoogleCsec.isEmpty()) {
                        syncGoogleOauthToRcloneConf(finalGoogleCid, finalGoogleCsec);
                    }
                    return new JSONObject()
                        .put("ok", true)
                        .put("pending", false)
                        .put("remote", safeName)
                        .put("provider", prov)
                        .put("used_custom_google_oauth", !finalGoogleCid.isEmpty() && !finalGoogleCsec.isEmpty())
                        .put("message", "เชื่อมต่อ " + provMeta.optString("name", prov) + " (" + safeName + ") สำเร็จแล้ว");
                }
                cleanupIncompleteRemote(safeName);
                String err = (res.stderr != null && !res.stderr.trim().isEmpty()) ? res.stderr.trim() : (res.stdout == null ? "" : res.stdout.trim());
                if (err.length() > 260) err = err.substring(0, 260);
                if (err.isEmpty() && res.exitCode == 0) {
                    err = "ข้อมูลการเชื่อมต่อหรือ Token ไม่สมบูรณ์";
                }
                return new JSONObject().put("ok", false)
                    .put("message", "เชื่อมต่อ " + provMeta.optString("name", prov) + " ไม่สำเร็จ: " + (err.isEmpty() ? ("rclone exit " + res.exitCode) : err));
            } catch (Exception exc) {
                if (!isRemoteCompleteInConfig(safeName)) {
                    cleanupIncompleteRemote(safeName);
                }
                return new JSONObject().put("ok", false)
                    .put("message", "เชื่อมต่อ " + provMeta.optString("name", prov) + " ไม่สำเร็จ: " + exc.getClass().getSimpleName() + ": " + exc.getMessage());
            }
        }

        // Interactive OAuth flow in background so HTTP response returns immediately with auth_url & opens Android browser
        final String provName = provMeta.optString("name", prov);
        synchronized (lock) {
            oauthStatus = "pending";
            oauthRemote = safeName;
            oauthProvider = prov;
            oauthAuthUrl = "";
            oauthMessage = "กำลังเปิดหน้าล็อกอิน OAuth ของ " + provName + "...";
            oauthUpdatedAt = System.currentTimeMillis();
        }
        final CountDownLatch authReady = new CountDownLatch(1);

        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    List<String> args = new ArrayList<>();
                    args.add("config");
                    args.add("create");
                    args.add(safeName);
                    args.add(rcloneType);
                    args.addAll(kvArgs);
                    ProcessBuilder pb = buildRcloneProcess(rcloneBin, args);
                    pb.redirectErrorStream(true);
                    Process proc = pb.start();
                    List<String> captured = new ArrayList<>();
                    boolean openedBrowser = false;
                    try (BufferedReader br = new BufferedReader(new InputStreamReader(proc.getInputStream(), StandardCharsets.UTF_8))) {
                        String line;
                        while ((line = br.readLine()) != null) {
                            String trimmed = line.trim();
                            if (!trimmed.isEmpty()) {
                                captured.add(trimmed);
                                if (captured.size() > 30) captured.remove(0);
                            }
                            String foundUrl = extractOauthAuthUrl(trimmed);
                            if (foundUrl != null) {
                                synchronized (lock) {
                                    oauthAuthUrl = foundUrl;
                                    oauthMessage = "กรุณาล็อกอิน " + provName + " ในเบราว์เซอร์";
                                    oauthUpdatedAt = System.currentTimeMillis();
                                }
                                if (!openedBrowser) {
                                    openedBrowser = true;
                                    openUrlInExternalBrowser(foundUrl);
                                }
                                authReady.countDown();
                            }
                        }
                    }
                    boolean done = waitForProcess(proc, 180000L);
                    int rc = done ? proc.exitValue() : -1;
                    if (!done) proc.destroy();
                    boolean configComplete = (rc == 0) && isRemoteCompleteInConfig(safeName);
                    if (configComplete && isGoogleRcloneType(rcloneType) && !finalGoogleCid.isEmpty() && !finalGoogleCsec.isEmpty()) {
                        syncGoogleOauthToRcloneConf(finalGoogleCid, finalGoogleCsec);
                    }
                    if (!configComplete) {
                        // Remove incomplete/empty remote section immediately so no broken entry remains in rclone.conf
                        cleanupIncompleteRemote(safeName);
                    }
                    synchronized (lock) {
                        if (configComplete) {
                            oauthStatus = "success";
                            oauthMessage = "เชื่อมต่อ " + provName + " (" + safeName + ") สำเร็จแล้ว!";
                            oauthUpdatedAt = System.currentTimeMillis();
                        } else {
                            StringBuilder tail = new StringBuilder();
                            int start = Math.max(0, captured.size() - 3);
                            for (int i = start; i < captured.size(); i++) {
                                if (tail.length() > 0) tail.append(" ");
                                tail.append(captured.get(i));
                            }
                            String tailStr = tail.toString();
                            if (tailStr.length() > 240) tailStr = tailStr.substring(0, 240);
                            oauthStatus = "failed";
                            if (rc == 0) {
                                oauthMessage = "เชื่อมต่อ OAuth ไม่สำเร็จ: ไม่ได้รับ Token จาก " + provName + (!tailStr.isEmpty() ? (" (" + tailStr + ")") : "");
                            } else {
                                oauthMessage = "เชื่อมต่อ OAuth ไม่สำเร็จ: " + (!tailStr.isEmpty() ? tailStr : ("exit code " + rc));
                            }
                            oauthUpdatedAt = System.currentTimeMillis();
                        }
                    }
                } catch (Exception exc) {
                    if (!isRemoteCompleteInConfig(safeName)) {
                        cleanupIncompleteRemote(safeName);
                    }
                    synchronized (lock) {
                        oauthStatus = "failed";
                        oauthMessage = "เกิดข้อผิดพลาดระหว่าง OAuth: " + exc.getClass().getSimpleName() + ": " + exc.getMessage();
                        oauthUpdatedAt = System.currentTimeMillis();
                    }
                } finally {
                    authReady.countDown();
                }
            }
        }, "RcloneOAuthWorker").start();

        try {
            authReady.await(2800L, TimeUnit.MILLISECONDS);
        } catch (InterruptedException ignored) {}

        JSONObject snap = getOauthJobSnapshot();
        JSONObject resp = new JSONObject();
        resp.put("ok", !"failed".equals(snap.optString("status")));
        resp.put("pending", "pending".equals(snap.optString("status")));
        resp.put("remote", safeName);
        resp.put("provider", prov);
        resp.put("auth_url", snap.optString("auth_url", ""));
        resp.put("message", snap.optString("message", "กำลังเริ่มเชื่อมต่อ " + provName + "..."));
        return resp;
    }

    public JSONObject deleteRemoteJson(JSONObject body) throws Exception {
        String safeName;
        try {
            String rawName = body.optString("name", "").trim();
            if (rawName.isEmpty()) rawName = body.optString("remote", "").trim();
            safeName = validateRemoteName(rawName);
        } catch (IllegalArgumentException exc) {
            return new JSONObject().put("ok", false).put("message", exc.getMessage());
        }
        stopWebdavServer(safeName);
        String rcloneErr = "";
        boolean rcloneOk = false;
        try {
            if (findRcloneBinary() != null) {
                ExecResult res = runRclone(Arrays.asList("config", "delete", safeName), 15000L);
                rcloneOk = (res.exitCode == 0);
                if (!rcloneOk) {
                    rcloneErr = (res.stderr != null && !res.stderr.trim().isEmpty()) ? res.stderr.trim() : (res.stdout == null ? "" : res.stdout.trim());
                }
            }
        } catch (Exception exc) {
            rcloneErr = exc.getMessage() != null ? exc.getMessage() : exc.toString();
        }
        // Always ensure the [safeName] section is stripped directly from rclone.conf as well
        removeRemoteSectionFromConfig(safeName);
        boolean stillExists = parseRcloneConfigSections().containsKey(safeName);
        if (!stillExists) {
            return new JSONObject().put("ok", true).put("message", "ลบบัญชีคลาวด์ " + safeName + " แล้ว");
        }
        if (rcloneErr.length() > 200) rcloneErr = rcloneErr.substring(0, 200);
        return new JSONObject().put("ok", false).put("message", "ลบบัญชี " + safeName + " ไม่สำเร็จ: " + (rcloneErr.isEmpty() ? "ไม่สามารถลบออกจาก rclone.conf ได้" : rcloneErr));
    }

    private static int allocateFreeLocalPort() throws IOException {
        try (ServerSocket ss = new ServerSocket(0)) {
            return ss.getLocalPort();
        }
    }

    private static boolean waitTcpReady(String host, int port, long timeoutMs, Process proc) {
        long deadline = System.currentTimeMillis() + Math.max(500L, timeoutMs);
        while (System.currentTimeMillis() < deadline) {
            if (proc != null && !isProcessAlive(proc)) return false;
            try (Socket s = new Socket()) {
                s.connect(new InetSocketAddress(host, port), 350);
                return true;
            } catch (IOException ignored) {
                try { Thread.sleep(120L); } catch (InterruptedException ie) { return false; }
            }
        }
        return false;
    }

    public JSONObject startWebdavServer(String remoteName, String subpath) throws Exception {
        File rcloneBin = findRcloneBinary();
        if (rcloneBin == null) {
            return new JSONObject().put("ok", false).put("message", "ยังไม่ได้ติดตั้ง rclone");
        }
        String safeName;
        try {
            safeName = validateRemoteName(remoteName);
        } catch (IllegalArgumentException exc) {
            return new JSONObject().put("ok", false).put("message", exc.getMessage());
        }
        String cleanSub = subpath == null ? "" : subpath.trim();
        while (cleanSub.startsWith("/")) cleanSub = cleanSub.substring(1);
        for (String seg : cleanSub.split("/")) {
            if ("..".equals(seg)) {
                return new JSONObject().put("ok", false).put("message", "พาธบนคลาวด์ไม่ถูกต้อง");
            }
        }

        synchronized (lock) {
            WebDavServerEntry existing = activeServers.get(safeName);
            if (existing != null && isProcessAlive(existing.proc) && cleanSub.equals(existing.subpath)) {
                return new JSONObject()
                    .put("ok", true)
                    .put("remote", safeName)
                    .put("port", existing.port)
                    .put("url", existing.url)
                    .put("reused", true)
                    .put("message", "WebDAV สำหรับ " + safeName + " กำลังทำงานอยู่แล้ว (" + existing.url + ")");
            }
            stopWebdavServer(safeName);
        }

        int freePort = allocateFreeLocalPort();
        String addr = "127.0.0.1:" + freePort;
        String remoteSpec = cleanSub.isEmpty() ? (safeName + ":") : (safeName + ":" + cleanSub);
        Process proc;
        try {
            ProcessBuilder pb = buildRcloneProcess(rcloneBin, Arrays.asList("serve", "webdav", remoteSpec, "--addr", addr));
            pb.redirectErrorStream(true);
            proc = pb.start();
        } catch (Exception exc) {
            return new JSONObject().put("ok", false).put("message", "เปิด rclone serve webdav ไม่สำเร็จ: " + exc.getClass().getSimpleName() + ": " + exc.getMessage());
        }

        if (!waitTcpReady("127.0.0.1", freePort, 7000L, proc)) {
            String errTail = "";
            try {
                if (isProcessAlive(proc)) proc.destroy();
                ByteArrayOutputStream baos = new ByteArrayOutputStream();
                drainStream(proc.getInputStream(), baos);
                errTail = baos.toString("UTF-8").trim();
                if (errTail.length() > 240) errTail = errTail.substring(0, 240);
            } catch (Exception ignored) {}
            return new JSONObject().put("ok", false)
                .put("message", "ไม่สามารถเปิด WebDAV bridge สำหรับ " + safeName + ": " + (errTail.isEmpty() ? "timeout" : errTail));
        }

        // Drain stdout in background so process buffer never fills
        final Process bgProc = proc;
        new Thread(new Runnable() {
            @Override
            public void run() {
                drainStream(bgProc.getInputStream(), new ByteArrayOutputStream());
            }
        }, "RcloneWebDavDrain-" + safeName).start();

        String url = "http://127.0.0.1:" + freePort + "/";
        WebDavServerEntry entry = new WebDavServerEntry();
        entry.remote = safeName;
        entry.subpath = cleanSub;
        entry.port = freePort;
        entry.url = url;
        entry.proc = proc;
        synchronized (lock) {
            activeServers.put(safeName, entry);
        }
        return new JSONObject()
            .put("ok", true)
            .put("remote", safeName)
            .put("port", freePort)
            .put("url", url)
            .put("reused", false)
            .put("message", "เชื่อมต่อ WebDAV สำหรับ " + safeName + " ที่ " + url);
    }

    public JSONObject stopWebdavServer(String remoteName) throws Exception {
        int stopped = 0;
        synchronized (lock) {
            List<String> targets = (remoteName != null && !remoteName.trim().isEmpty())
                ? Collections.singletonList(remoteName.trim())
                : new ArrayList<>(activeServers.keySet());
            for (String rname : targets) {
                WebDavServerEntry srv = activeServers.remove(rname);
                if (srv == null) continue;
                if (isProcessAlive(srv.proc)) {
                    try {
                        srv.proc.destroy();
                        waitForProcess(srv.proc, 2000L);
                    } catch (Exception ignored) {}
                }
                stopped++;
            }
        }
        return new JSONObject().put("ok", true).put("stopped", stopped);
    }

    public void close() {
        try {
            stopWebdavServer("");
        } catch (Exception ignored) {}
        try {
            localProxy.stop();
        } catch (Exception ignored) {}
    }

    // ------------------------------------------------------------------
    // Recursive Image-Only Cloud Scan (via rclone serve webdav)
    // ------------------------------------------------------------------

    public JSONObject scanCloudRemoteJson(String remoteName, String subpath, int maxFiles) throws Exception {
        String rname = (remoteName == null ? "" : remoteName.trim());
        while (rname.endsWith(":")) rname = rname.substring(0, rname.length() - 1);
        if (rname.isEmpty()) {
            return new JSONObject().put("ok", false).put("message", "กรุณาเลือกบัญชีคลาวด์ที่ต้องการสแกน");
        }

        String provider = "cloud";
        JSONArray remotes = listRemotesArray();
        for (int i = 0; i < remotes.length(); i++) {
            JSONObject r = remotes.optJSONObject(i);
            if (r != null && rname.equals(r.optString("name"))) {
                provider = r.optString("provider", "cloud");
                break;
            }
        }

        JSONObject srv = startWebdavServer(rname, subpath);
        if (!srv.optBoolean("ok")) {
            return srv;
        }

        String baseUrl = srv.optString("url");
        int limit = Math.max(1, Math.min(5000, maxFiles > 0 ? maxFiles : 2000));
        String safeDev = sanitizeSegment("Cloud_" + rname);
        File targetDir = new File(PhotoEngine.externalImportRoot(), safeDev);
        if (!targetDir.exists()) targetDir.mkdirs();

        // BFS recursive crawl over WebDAV (Depth: 1), filtering strictly to images and skipping all videos
        Deque<String> dirQueue = new ArrayDeque<>();
        Set<String> visitedDirs = new HashSet<>();
        Set<String> seenFileUrls = new HashSet<>();
        List<String[]> imageEntries = new ArrayList<>(); // [fullUrl, relPath]
        int skippedVideos = 0;

        String rootNorm = baseUrl.endsWith("/") ? baseUrl : (baseUrl + "/");
        dirQueue.add(rootNorm);
        visitedDirs.add(rootNorm);
        String rootPath = new URL(rootNorm).getPath();

        int maxDirs = 600;
        int dirsProcessed = 0;
        while (!dirQueue.isEmpty() && dirsProcessed < maxDirs && imageEntries.size() < limit) {
            String curDirUrl = dirQueue.poll();
            dirsProcessed++;
            URL curUrlObj = new URL(curDirUrl);
            String curPathNorm = normalizeUrlPath(curUrlObj.getPath(), true);

            List<DavEntry> entries = listWebdavDirectory(curDirUrl);
            for (DavEntry ent : entries) {
                try {
                    URL fullUrl = new URL(curUrlObj, ent.href);
                    if (!curUrlObj.getHost().equalsIgnoreCase(fullUrl.getHost()) || curUrlObj.getPort() != fullUrl.getPort()) {
                        continue;
                    }
                    String entPath = URLDecoder.decode(fullUrl.getPath(), "UTF-8");
                    String entPathNormDir = normalizeUrlPath(entPath, true);
                    if (entPathNormDir.equals(curPathNorm)) continue; // skip self
                    if (!entPath.startsWith(rootPath)) continue;

                    String rel = entPath.substring(rootPath.length());
                    while (rel.startsWith("/")) rel = rel.substring(1);
                    while (rel.endsWith("/")) rel = rel.substring(0, rel.length() - 1);
                    if (rel.isEmpty() || rel.contains("..")) continue;
                    // Never scan our own cloud trash folder
                    if (rel.equals(CLOUD_TRASH_PREFIX) || rel.startsWith(CLOUD_TRASH_PREFIX + "/")) continue;

                    if (ent.isDir) {
                        String nextUrl = fullUrl.toString();
                        if (!nextUrl.endsWith("/")) nextUrl += "/";
                        if (visitedDirs.add(nextUrl)) {
                            dirQueue.add(nextUrl);
                        }
                        continue;
                    }

                    String ctypeLow = ent.contentType == null ? "" : ent.contentType.toLowerCase(Locale.US);
                    if (ctypeLow.startsWith("video/") || isExcludedVideoName(rel)) {
                        skippedVideos++;
                        continue;
                    }
                    if (!isSupportedImageName(rel)) {
                        continue;
                    }
                    String fUrlStr = fullUrl.toString();
                    if (seenFileUrls.add(fUrlStr)) {
                        imageEntries.add(new String[]{fUrlStr, rel});
                        if (imageEntries.size() >= limit) break;
                    }
                } catch (Exception ignored) {}
            }
        }

        if (imageEntries.isEmpty()) {
            JSONObject fail = new JSONObject();
            fail.put("ok", false);
            fail.put("remote", rname);
            fail.put("webdav_url", baseUrl);
            fail.put("port", srv.optInt("port", 0));
            fail.put("skipped_videos", skippedVideos);
            fail.put("message", "ไม่พบไฟล์รูปภาพบนคลาวด์ " + rname + (skippedVideos > 0 ? (" (ข้ามวิดีโอ " + skippedVideos + " ไฟล์)") : ""));
            return fail;
        }

        PhotoEngine.markSessionImport(targetDir);
        String subPrefix = subpath == null ? "" : subpath.trim();
        while (subPrefix.startsWith("/")) subPrefix = subPrefix.substring(1);
        while (subPrefix.endsWith("/")) subPrefix = subPrefix.substring(0, subPrefix.length() - 1);

        int downloaded = 0;
        JSONObject originFiles = new JSONObject();
        for (String[] pair : imageEntries) {
            String fUrl = pair[0];
            String rel = pair[1];
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(fUrl).openConnection();
                c.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.8");
                c.setConnectTimeout(15000);
                c.setReadTimeout(30000);
                int code = c.getResponseCode();
                String respType = c.getContentType() == null ? "" : c.getContentType().toLowerCase(Locale.US);
                if (respType.startsWith("video/")) {
                    skippedVideos++;
                    c.disconnect();
                    continue;
                }
                if (code == 200) {
                    String safeRel = sanitizeRelativePath(rel);
                    File dest = new File(targetDir, safeRel);
                    File parent = dest.getParentFile();
                    if (parent != null && !parent.exists()) parent.mkdirs();
                    try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(dest)) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                    }
                    String remotePath = subPrefix.isEmpty() ? rel : (subPrefix + "/" + rel);
                    JSONObject meta = new JSONObject();
                    meta.put("remote", rname);
                    meta.put("provider", provider);
                    meta.put("remote_path", remotePath);
                    meta.put("webdav_url", fUrl);
                    originFiles.put(safeRel.replace('\\', '/'), meta);
                    downloaded++;
                }
                c.disconnect();
            } catch (Exception ignored) {}
        }

        if (downloaded == 0) {
            return new JSONObject()
                .put("ok", false)
                .put("remote", rname)
                .put("webdav_url", baseUrl)
                .put("skipped_videos", skippedVideos)
                .put("message", "ดาวน์โหลดรูปภาพจากคลาวด์ " + rname + " ไม่สำเร็จ");
        }

        synchronized (lock) {
            WebDavServerEntry e = activeServers.get(rname);
            if (e != null) e.localSyncDir = targetDir.getAbsolutePath();
        }
        registerCloudFiles(targetDir, rname, provider, subPrefix, baseUrl, originFiles);

        JSONObject okResp = new JSONObject();
        okResp.put("ok", true);
        okResp.put("remote", rname);
        okResp.put("provider", provider);
        okResp.put("webdav_url", baseUrl);
        okResp.put("port", srv.optInt("port", 0));
        okResp.put("folder_path", targetDir.getAbsolutePath());
        okResp.put("downloaded", downloaded);
        okResp.put("skipped_videos", skippedVideos);
        okResp.put("message", "☁️ เชื่อมต่อ " + rname + ": ผ่าน WebDAV (" + baseUrl + ") และดึงรูปภาพทั้งหมด " + downloaded + " รูปแล้ว"
            + (skippedVideos > 0 ? (" (ข้ามวิดีโอ " + skippedVideos + " ไฟล์)") : ""));
        return okResp;
    }

    private static class DavEntry {
        String href;
        boolean isDir;
        String contentType;
    }

    private static List<DavEntry> listWebdavDirectory(String dirUrl) {
        List<DavEntry> result = new ArrayList<>();
        boolean davOk = false;
        try {
            HttpURLConnection conn = (HttpURLConnection) new URL(dirUrl).openConnection();
            conn.setRequestMethod("PROPFIND");
            conn.setRequestProperty("Depth", "1");
            conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.8");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(20000);
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                ByteArrayOutputStream baos = new ByteArrayOutputStream();
                drainStream(conn.getInputStream(), baos);
                String xml = baos.toString("UTF-8");
                Matcher rm = DAV_RESPONSE_RE.matcher(xml);
                while (rm.find()) {
                    String block = rm.group(1);
                    Matcher hm = DAV_HREF_RE.matcher(block);
                    if (!hm.find()) continue;
                    DavEntry e = new DavEntry();
                    e.href = hm.group(1).trim();
                    e.isDir = DAV_COLLECTION_RE.matcher(block).find() || e.href.endsWith("/");
                    Matcher cm = DAV_CONTENT_TYPE_RE.matcher(block);
                    e.contentType = cm.find() ? cm.group(1).trim() : "";
                    result.add(e);
                }
                davOk = true;
            }
            conn.disconnect();
        } catch (Exception ignored) {}

        if (!davOk) {
            try {
                HttpURLConnection conn = (HttpURLConnection) new URL(dirUrl).openConnection();
                conn.setRequestMethod("GET");
                conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.8");
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(20000);
                if (conn.getResponseCode() >= 200 && conn.getResponseCode() < 300) {
                    ByteArrayOutputStream baos = new ByteArrayOutputStream();
                    drainStream(conn.getInputStream(), baos);
                    String html = baos.toString("UTF-8");
                    Matcher hm = HTML_HREF_RE.matcher(html);
                    while (hm.find()) {
                        String href = hm.group(1).trim();
                        if (href.isEmpty() || href.startsWith("#") || href.startsWith("?")) continue;
                        DavEntry e = new DavEntry();
                        e.href = href;
                        e.isDir = href.endsWith("/");
                        e.contentType = "";
                        result.add(e);
                    }
                }
                conn.disconnect();
            } catch (Exception ignored) {}
        }
        return result;
    }

    private static String normalizeUrlPath(String p, boolean trailingSlash) {
        String s = p == null ? "/" : p;
        try { s = URLDecoder.decode(s, "UTF-8"); } catch (Exception ignored) {}
        if (!s.startsWith("/")) s = "/" + s;
        if (trailingSlash && !s.endsWith("/")) s += "/";
        return s;
    }

    private static String sanitizeSegment(String s) {
        if (s == null) return "item";
        String clean = s.replaceAll("[\\\\/:*?\"<>|]", "_").trim();
        if (clean.isEmpty() || ".".equals(clean) || "..".equals(clean)) clean = "item";
        return clean.length() > 96 ? clean.substring(0, 96) : clean;
    }

    private static String sanitizeRelativePath(String rel) {
        String[] parts = rel.replace('\\', '/').split("/");
        StringBuilder sb = new StringBuilder();
        for (String p : parts) {
            if (p == null || p.isEmpty() || ".".equals(p) || "..".equals(p)) continue;
            if (sb.length() > 0) sb.append(File.separator);
            sb.append(sanitizeSegment(p));
        }
        return sb.length() > 0 ? sb.toString() : "photo.jpg";
    }

    // ------------------------------------------------------------------
    // Google Photos Takeout Recursive Image-Only Inspector
    // ------------------------------------------------------------------

    public JSONObject inspectGoogleTakeoutFolderJson(String folderPath) throws Exception {
        String raw = folderPath == null ? "" : folderPath.trim();
        if (raw.isEmpty()) {
            return new JSONObject().put("ok", false).put("message", "กรุณาเลือกโฟลเดอร์ Google Takeout ในเครื่องหรือ USB/SSD ก่อน");
        }
        File root = new File(raw);
        if (!root.exists() || !root.isDirectory()) {
            return new JSONObject().put("ok", false).put("message", "ไม่พบโฟลเดอร์: " + raw);
        }
        String rootCanon = root.getCanonicalPath();
        String rootPrefix = rootCanon.endsWith(File.separator) ? rootCanon : (rootCanon + File.separator);

        int[] counts = new int[4]; // [images, skippedVideos, skippedJson, subfolders]
        Deque<File> stack = new ArrayDeque<>();
        stack.push(root);
        while (!stack.isEmpty()) {
            File cur = stack.pop();
            File[] children = cur.listFiles();
            if (children == null) continue;
            for (File f : children) {
                try {
                    String canon = f.getCanonicalPath();
                    if (!canon.equals(rootCanon) && !canon.startsWith(rootPrefix)) continue;
                    if (f.isDirectory()) {
                        counts[3]++;
                        stack.push(f);
                    } else if (f.isFile()) {
                        String name = f.getName();
                        if (isExcludedVideoName(name)) {
                            counts[1]++;
                        } else if (isSupportedImageName(name)) {
                            counts[0]++;
                        } else if (name.toLowerCase(Locale.US).endsWith(".json")) {
                            counts[2]++;
                        }
                    }
                } catch (Exception ignored) {}
            }
        }

        if (counts[0] == 0) {
            String extra = counts[1] > 0 ? (" (ข้ามวิดีโอ " + counts[1] + " ไฟล์)") : "";
            return new JSONObject()
                .put("ok", false)
                .put("folder_path", rootCanon)
                .put("image_count", 0)
                .put("skipped_videos", counts[1])
                .put("skipped_metadata", counts[2])
                .put("subfolder_count", counts[3])
                .put("mode", "recursive_image_only")
                .put("message", "ไม่พบไฟล์รูปภาพในโฟลเดอร์ Takeout นี้" + extra + " — กรุณาตรวจสอบว่าแตกไฟล์ ZIP จาก Google Takeout แล้ว");
        }

        List<String> parts = new ArrayList<>();
        parts.add(String.format(Locale.US, "พบ %,d รูปภาพในโฟลเดอร์ Takeout", counts[0]));
        if (counts[1] > 0) parts.add(String.format(Locale.US, "ข้ามวิดีโอ %,d ไฟล์", counts[1]));
        if (counts[2] > 0) parts.add(String.format(Locale.US, "ข้ามเมตาดาต้า .json %,d ไฟล์", counts[2]));
        StringBuilder msg = new StringBuilder();
        for (int i = 0; i < parts.size(); i++) {
            if (i > 0) msg.append(" • ");
            msg.append(parts.get(i));
        }
        msg.append(" (โหมด Recursive Image-Only)");

        return new JSONObject()
            .put("ok", true)
            .put("folder_path", rootCanon)
            .put("image_count", counts[0])
            .put("skipped_videos", counts[1])
            .put("skipped_metadata", counts[2])
            .put("subfolder_count", counts[3])
            .put("mode", "recursive_image_only")
            .put("message", msg.toString());
    }

    // ------------------------------------------------------------------
    // Cloud Origin Tracking & Real Cloud Trash / Delete / Restore Sync
    // ------------------------------------------------------------------

    public void registerCloudFiles(File syncRoot, String remoteName, String provider, String subpath, String webdavBaseUrl, JSONObject relEntries) {
        try {
            File root = syncRoot.getCanonicalFile();
            File mf = new File(root, CLOUD_MANIFEST_NAME);
            JSONObject existingFiles = new JSONObject();
            if (mf.isFile()) {
                try {
                    JSONObject oldDoc = new JSONObject(readFileUtf8(mf));
                    JSONObject oldFiles = oldDoc.optJSONObject("files");
                    if (oldFiles != null) existingFiles = oldFiles;
                } catch (Exception ignored) {}
            }
            Iterator<String> it = relEntries.keys();
            while (it.hasNext()) {
                String k = it.next();
                existingFiles.put(k, relEntries.getJSONObject(k));
            }
            JSONObject doc = new JSONObject();
            doc.put("remote", remoteName);
            doc.put("provider", provider);
            doc.put("subpath", subpath);
            doc.put("webdav_base_url", webdavBaseUrl);
            doc.put("updated_at", System.currentTimeMillis() / 1000.0);
            doc.put("files", existingFiles);
            writeFileUtf8(mf, doc.toString(2));

            synchronized (lock) {
                Iterator<String> fit = existingFiles.keys();
                while (fit.hasNext()) {
                    String relKey = fit.next();
                    JSONObject meta = existingFiles.optJSONObject(relKey);
                    if (meta == null) continue;
                    JSONObject entry = new JSONObject(meta.toString());
                    if (!entry.has("remote")) entry.put("remote", remoteName);
                    if (!entry.has("provider")) entry.put("provider", provider);
                    entry.put("sync_root", root.getAbsolutePath());
                    entry.put("rel_key", relKey);
                    File localP = new File(root, relKey).getCanonicalFile();
                    originCache.put(localP.getAbsolutePath(), entry);
                }
            }
        } catch (Exception ignored) {}
    }

    public JSONObject lookupCloudOrigin(String localPath) {
        if (localPath == null || localPath.trim().isEmpty()) return null;
        File resolved;
        try {
            resolved = new File(localPath).getCanonicalFile();
        } catch (IOException e) {
            resolved = new File(localPath).getAbsoluteFile();
        }
        String abs = resolved.getAbsolutePath();
        synchronized (lock) {
            JSONObject hit = originCache.get(abs);
            if (hit != null) {
                try { return new JSONObject(hit.toString()); } catch (Exception ignored) {}
            }
        }

        File cur = resolved.getParentFile();
        for (int depth = 0; depth < 8 && cur != null; depth++) {
            File mf = new File(cur, CLOUD_MANIFEST_NAME);
            if (mf.isFile()) {
                try {
                    JSONObject doc = new JSONObject(readFileUtf8(mf));
                    String rootPath = cur.getCanonicalPath();
                    String prefix = rootPath.endsWith(File.separator) ? rootPath : (rootPath + File.separator);
                    if (abs.startsWith(prefix)) {
                        String relPosix = abs.substring(prefix.length()).replace('\\', '/');
                        JSONObject filesMap = doc.optJSONObject("files");
                        if (filesMap != null && filesMap.has(relPosix)) {
                            JSONObject meta = filesMap.getJSONObject(relPosix);
                            JSONObject entry = new JSONObject(meta.toString());
                            if (!entry.has("remote")) entry.put("remote", doc.optString("remote", ""));
                            if (!entry.has("provider")) entry.put("provider", doc.optString("provider", ""));
                            entry.put("sync_root", rootPath);
                            entry.put("rel_key", relPosix);
                            synchronized (lock) {
                                originCache.put(abs, entry);
                            }
                            return entry;
                        }
                    }
                } catch (Exception ignored) {}
                break;
            }
            cur = cur.getParentFile();
        }
        return null;
    }

    private static boolean deleteViaWebdav(String webdavUrl) {
        if (webdavUrl == null || (!webdavUrl.startsWith("http://127.0.0.1:") && !webdavUrl.startsWith("http://localhost:"))) {
            return false;
        }
        try {
            HttpURLConnection conn = (HttpURLConnection) new URL(webdavUrl).openConnection();
            conn.setRequestMethod("DELETE");
            conn.setRequestProperty("User-Agent", "PhotoOrganizerAI/1.8");
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(15000);
            int code = conn.getResponseCode();
            conn.disconnect();
            return code >= 200 && code < 300;
        } catch (Exception ignored) {
            return false;
        }
    }

    public JSONObject trashCloudFile(String localPath) {
        JSONObject origin = lookupCloudOrigin(localPath);
        if (origin == null) return null;
        String remote = origin.optString("remote", "").trim();
        String remotePath = origin.optString("remote_path", "");
        while (remotePath.startsWith("/")) remotePath = remotePath.substring(1);
        if (remote.isEmpty() || remotePath.isEmpty()) return null;

        String srcSpec = remote + ":" + remotePath;
        String trashRel = CLOUD_TRASH_PREFIX + "/" + remotePath;
        String trashSpec = remote + ":" + trashRel;
        try {
            if (findRcloneBinary() != null) {
                ExecResult r = runRclone(Arrays.asList("moveto", srcSpec, trashSpec), 30000L);
                if (r.exitCode == 0) {
                    recordCloudTrashPath(origin, trashRel);
                    return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath).put("cloud_trash_path", trashRel);
                }
                ExecResult r2 = runRclone(Arrays.asList("deletefile", srcSpec), 30000L);
                if (r2.exitCode == 0) {
                    return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath).put("cloud_trash_path", "");
                }
                String err = (r.stderr != null && !r.stderr.trim().isEmpty()) ? r.stderr.trim() : (r2.stderr == null ? "" : r2.stderr.trim());
                if (err.length() > 180) err = err.substring(0, 180);
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", err);
            }
            if (deleteViaWebdav(origin.optString("webdav_url", ""))) {
                return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath).put("cloud_trash_path", "");
            }
            return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", "ไม่พบ rclone หรือ WebDAV bridge");
        } catch (Exception exc) {
            try {
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", exc.getMessage());
            } catch (Exception ignored) {
                return null;
            }
        }
    }

    public JSONObject deleteCloudFile(String localPath) {
        JSONObject origin = lookupCloudOrigin(localPath);
        if (origin == null) return null;
        String remote = origin.optString("remote", "").trim();
        String remotePath = origin.optString("remote_path", "");
        while (remotePath.startsWith("/")) remotePath = remotePath.substring(1);
        if (remote.isEmpty() || remotePath.isEmpty()) return null;

        String srcSpec = remote + ":" + remotePath;
        try {
            if (findRcloneBinary() != null) {
                ExecResult r = runRclone(Arrays.asList("deletefile", srcSpec), 30000L);
                if (r.exitCode == 0) {
                    return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath);
                }
                if (deleteViaWebdav(origin.optString("webdav_url", ""))) {
                    return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath);
                }
                String err = (r.stderr != null && !r.stderr.trim().isEmpty()) ? r.stderr.trim() : (r.stdout == null ? "" : r.stdout.trim());
                if (err.length() > 180) err = err.substring(0, 180);
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", err);
            }
            if (deleteViaWebdav(origin.optString("webdav_url", ""))) {
                return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath);
            }
            return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", "ไม่พบ rclone หรือ WebDAV bridge");
        } catch (Exception exc) {
            try {
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", exc.getMessage());
            } catch (Exception ignored) {
                return null;
            }
        }
    }

    public JSONObject restoreCloudFile(String originalLocalPath, String restoredLocalPath) {
        JSONObject origin = lookupCloudOrigin(originalLocalPath);
        if (origin == null) return null;
        String remote = origin.optString("remote", "").trim();
        String remotePath = origin.optString("remote_path", "");
        while (remotePath.startsWith("/")) remotePath = remotePath.substring(1);
        String trashRel = origin.optString("cloud_trash_path", CLOUD_TRASH_PREFIX + "/" + remotePath);
        while (trashRel.startsWith("/")) trashRel = trashRel.substring(1);
        if (remote.isEmpty() || remotePath.isEmpty()) return null;

        try {
            if (findRcloneBinary() == null) {
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", "ไม่พบ rclone");
            }
            ExecResult r = runRclone(Arrays.asList("moveto", remote + ":" + trashRel, remote + ":" + remotePath), 30000L);
            if (r.exitCode == 0) {
                return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath);
            }
            if (restoredLocalPath != null && new File(restoredLocalPath).isFile()) {
                ExecResult r2 = runRclone(Arrays.asList("copyto", restoredLocalPath, remote + ":" + remotePath), 45000L);
                if (r2.exitCode == 0) {
                    return new JSONObject().put("ok", true).put("remote", remote).put("remote_path", remotePath);
                }
            }
            String err = r.stderr == null ? "" : r.stderr.trim();
            if (err.length() > 180) err = err.substring(0, 180);
            return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", err);
        } catch (Exception exc) {
            try {
                return new JSONObject().put("ok", false).put("remote", remote).put("remote_path", remotePath).put("error", exc.getMessage());
            } catch (Exception ignored) {
                return null;
            }
        }
    }

    private void recordCloudTrashPath(JSONObject origin, String trashRel) {
        try {
            String syncRoot = origin.optString("sync_root", "");
            String relKey = origin.optString("rel_key", "");
            if (syncRoot.isEmpty() || relKey.isEmpty()) return;
            File mf = new File(syncRoot, CLOUD_MANIFEST_NAME);
            if (mf.isFile()) {
                JSONObject doc = new JSONObject(readFileUtf8(mf));
                JSONObject filesMap = doc.optJSONObject("files");
                if (filesMap != null && filesMap.has(relKey)) {
                    filesMap.getJSONObject(relKey).put("cloud_trash_path", trashRel);
                    writeFileUtf8(mf, doc.toString(2));
                }
            }
            String abs = new File(syncRoot, relKey).getCanonicalPath();
            synchronized (lock) {
                JSONObject cached = originCache.get(abs);
                if (cached != null) cached.put("cloud_trash_path", trashRel);
            }
        } catch (Exception ignored) {}
    }

    private static String readFileUtf8(File f) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        try (FileInputStream fis = new FileInputStream(f)) {
            byte[] buf = new byte[16384];
            int n;
            while ((n = fis.read(buf)) > 0) baos.write(buf, 0, n);
        }
        return baos.toString("UTF-8");
    }

    private static void writeFileUtf8(File f, String text) throws IOException {
        try (FileOutputStream fos = new FileOutputStream(f)) {
            fos.write(text.getBytes(StandardCharsets.UTF_8));
        }
    }
}
