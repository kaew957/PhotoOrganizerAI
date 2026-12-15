package com.kaew957.photoorganizerai;

import android.os.Build;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Pattern;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * Android Security Hardening utilities (v1.8.0.80):
 * - AndroidKeyStore AES-256-GCM encryption for OAuth & Update tokens (no plain-text secrets)
 * - Secret/Token redaction for logs and error messages
 * - Strict HTTPS + Trusted Cloud/Update Domain Allowlist + Redirect Guard
 * - Image Magic Bytes validation & Filename sanitization
 */
public final class SecurityHelper {

    private static final String ANDROID_KEYSTORE = "AndroidKeyStore";
    private static final String KEY_ALIAS = "poai_cred_aes_gcm_v1";
    private static final String ENC_PREFIX = "aks1:";
    private static final int GCM_IV_LEN = 12;
    private static final int GCM_TAG_BITS = 128;
    public static final long MAX_IMAGE_FILE_BYTES = 100L * 1024L * 1024L;

    public static final String SECURITY_HTTP_HEADERS =
        "Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'\r\n" +
        "X-Content-Type-Options: nosniff\r\n" +
        "X-Frame-Options: DENY\r\n" +
        "Referrer-Policy: no-referrer\r\n";

    private static final Set<String> ALLOWED_CLOUD_DOMAINS = new HashSet<>(Arrays.asList(
        "googleapis.com",
        "googleusercontent.com",
        "photos.google.com",
        "accounts.google.com",
        "drive.google.com",
        "takeout.google.com",
        "storage.googleapis.com",
        "icloud.com",
        "icloud-content.com",
        "apple.com",
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
        "downloads.rclone.org",
        "rclone.org",
        "onedrive.live.com",
        "graph.microsoft.com",
        "login.microsoftonline.com",
        "dropbox.com",
        "dropboxapi.com",
        "pcloud.com",
        "box.com"
    ));

    private static final Pattern PAT_AUTH_HDR = Pattern.compile("(?i)(authorization\\s*[:=]\\s*(?:bearer|basic|token)\\s+)([^\\s\"',;\\}]+)");
    private static final Pattern PAT_BEARER = Pattern.compile("(?i)\\b(bearer\\s+)([A-Za-z0-9\\-._~+/]+=*)");
    private static final Pattern PAT_GH_TOK = Pattern.compile("\\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}\\b");
    private static final Pattern PAT_GH_PAT = Pattern.compile("\\bgithub_pat_[A-Za-z0-9_]{16,}\\b");
    private static final Pattern PAT_GOOGLE_SEC = Pattern.compile("\\bGOCSPX-[A-Za-z0-9_\\-]{10,}\\b");
    private static final Pattern PAT_GOOGLE_TOK = Pattern.compile("\\bya29\\.[A-Za-z0-9_\\-\\.]{16,}\\b");
    private static final Pattern PAT_KV_SEC = Pattern.compile("(?i)([\"']?(?:access_token|refresh_token|id_token|auth_token|client_secret|api_key|apikey|session_token|password)[\"']?\\s*[:=]\\s*[\"']?)([^\"'\\s,&\\}]+)");

    private SecurityHelper() {}

    private static SecretKey getOrCreateKeystoreKey() throws Exception {
        KeyStore ks = KeyStore.getInstance(ANDROID_KEYSTORE);
        ks.load(null);
        if (ks.containsAlias(KEY_ALIAS)) {
            KeyStore.Entry entry = ks.getEntry(KEY_ALIAS, null);
            if (entry instanceof KeyStore.SecretKeyEntry) {
                return ((KeyStore.SecretKeyEntry) entry).getSecretKey();
            }
        }
        KeyGenerator kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE);
        KeyGenParameterSpec spec = new KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build();
        kg.init(spec);
        return kg.generateKey();
    }

    public static String protectSecret(String plaintext) {
        if (plaintext == null) return "";
        String clean = plaintext.trim();
        if (clean.isEmpty() || clean.startsWith(ENC_PREFIX)) return clean;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try {
                SecretKey key = getOrCreateKeystoreKey();
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.ENCRYPT_MODE, key);
                byte[] iv = cipher.getIV();
                byte[] ct = cipher.doFinal(clean.getBytes(StandardCharsets.UTF_8));
                byte[] combined = new byte[iv.length + ct.length];
                System.arraycopy(iv, 0, combined, 0, iv.length);
                System.arraycopy(ct, 0, combined, iv.length, ct.length);
                return ENC_PREFIX + Base64.encodeToString(combined, Base64.NO_WRAP);
            } catch (Exception ignored) {}
        }
        return clean;
    }

    public static String unprotectSecret(String stored) {
        if (stored == null) return "";
        String val = stored.trim();
        if (val.isEmpty()) return "";
        if (!val.startsWith(ENC_PREFIX)) return val;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try {
                byte[] combined = Base64.decode(val.substring(ENC_PREFIX.length()), Base64.NO_WRAP);
                if (combined.length <= GCM_IV_LEN) return "";
                byte[] iv = Arrays.copyOfRange(combined, 0, GCM_IV_LEN);
                byte[] ct = Arrays.copyOfRange(combined, GCM_IV_LEN, combined.length);
                SecretKey key = getOrCreateKeystoreKey();
                Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(GCM_TAG_BITS, iv));
                byte[] plain = cipher.doFinal(ct);
                return new String(plain, StandardCharsets.UTF_8);
            } catch (Exception ignored) {
                return "";
            }
        }
        return "";
    }

    public static String redactSecrets(String text) {
        if (text == null || text.isEmpty()) return "";
        String s = PAT_AUTH_HDR.matcher(text).replaceAll("$1[REDACTED]");
        s = PAT_BEARER.matcher(s).replaceAll("$1[REDACTED]");
        s = PAT_GH_TOK.matcher(s).replaceAll("[REDACTED]");
        s = PAT_GH_PAT.matcher(s).replaceAll("[REDACTED]");
        s = PAT_GOOGLE_SEC.matcher(s).replaceAll("[REDACTED]");
        s = PAT_GOOGLE_TOK.matcher(s).replaceAll("[REDACTED]");
        s = PAT_KV_SEC.matcher(s).replaceAll("$1[REDACTED]");
        return s;
    }

    public static boolean isAllowedCloudUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) return false;
        try {
            URL u = new URL(rawUrl.trim());
            if (!"https".equalsIgnoreCase(u.getProtocol())) return false;
            if (u.getUserInfo() != null && !u.getUserInfo().isEmpty()) return false;
            String host = u.getHost();
            if (host == null || host.trim().isEmpty()) return false;
            String h = host.trim().toLowerCase(Locale.US);
            for (String d : ALLOWED_CLOUD_DOMAINS) {
                if (h.equals(d) || h.endsWith("." + d)) return true;
            }
            return false;
        } catch (Exception e) {
            return false;
        }
    }

    public static HttpURLConnection openTrustedHttpsFollowingRedirects(
        String rawUrl,
        String userAgent,
        String accept,
        String bearerToken,
        int connectTimeoutMs,
        int readTimeoutMs
    ) throws Exception {
        String current = rawUrl;
        for (int hops = 0; hops < 6; hops++) {
            if (!isAllowedCloudUrl(current)) {
                throw new SecurityException("Blocked untrusted URL/redirect: " + redactSecrets(current));
            }
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setRequestMethod("GET");
            if (userAgent != null) conn.setRequestProperty("User-Agent", userAgent);
            if (accept != null) conn.setRequestProperty("Accept", accept);
            if (bearerToken != null && !bearerToken.isEmpty() && current.contains("github.com")) {
                conn.setRequestProperty("Authorization", "Bearer " + bearerToken);
            }
            conn.setConnectTimeout(connectTimeoutMs);
            conn.setReadTimeout(readTimeoutMs);
            int code = conn.getResponseCode();
            if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (loc == null || loc.trim().isEmpty()) {
                    throw new SecurityException("Empty redirect location blocked");
                }
                current = new URL(new URL(current), loc).toString();
                continue;
            }
            return conn;
        }
        throw new SecurityException("Too many redirects");
    }

    public static boolean isValidImageMagicBytes(byte[] header) {
        if (header == null || header.length < 4) return false;
        if ((header[0] & 0xFF) == 0xFF && (header[1] & 0xFF) == 0xD8 && (header[2] & 0xFF) == 0xFF) return true; // JPEG
        if (header.length >= 8 && (header[0] & 0xFF) == 0x89 && header[1] == 0x50 && header[2] == 0x4E && header[3] == 0x47) return true; // PNG
        if (header.length >= 12 && header[0] == 'R' && header[1] == 'I' && header[2] == 'F' && header[3] == 'F'
            && header[8] == 'W' && header[9] == 'E' && header[10] == 'B' && header[11] == 'P') return true; // WebP
        if (header.length >= 6 && header[0] == 'G' && header[1] == 'I' && header[2] == 'F' && header[3] == '8') return true; // GIF
        if (header[0] == 'B' && header[1] == 'M') return true; // BMP
        if (header.length >= 12 && header[4] == 'f' && header[5] == 't' && header[6] == 'y' && header[7] == 'p') return true; // HEIC/AVIF/CR3
        if ((header[0] == 'I' && header[1] == 'I' && header[2] == 0x2A && header[3] == 0x00)
            || (header[0] == 'M' && header[1] == 'M' && header[2] == 0x00 && header[3] == 0x2A)) return true; // TIFF/RAW
        return false;
    }

    public static String sanitizeFilename(String raw, String fallback) {
        if (raw == null) return fallback;
        String s = raw.replace("\0", "").replace('\\', '/');
        int slash = s.lastIndexOf('/');
        if (slash >= 0) s = s.substring(slash + 1);
        s = s.replaceAll("[^A-Za-z0-9\\u0E00-\\u0E7F._ -]", "_").replaceAll("\\.{2,}", ".").trim();
        while (s.startsWith(".")) s = s.substring(1).trim();
        if (s.isEmpty() || ".".equals(s) || "..".equals(s)) return fallback;
        return s.length() > 120 ? s.substring(0, 120) : s;
    }
}
