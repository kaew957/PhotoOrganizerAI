package com.kaew957.photoorganizerai;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.speech.RecognizerIntent;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.JsResult;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

public class MainActivity extends Activity {

    private static final int REQ_SAF_TREE = 301;
    private static final int REQ_FILE_CHOOSER = 302;
    private static final int REQ_VOICE_ASK = 303;

    private WebView webView;
    private boolean pageLoaded = false;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private ValueCallback<Uri[]> fileChooserCallback;
    private TextToSpeech tts;
    private volatile boolean ttsReady = false;
    private volatile String pendingSpeechText = null;
    private volatile String pendingSpeechLocale = null;
    private volatile float pendingSpeechPitch = 1.08f;
    private volatile float pendingSpeechRate = 1.04f;
    private volatile String pendingSpeechGender = "female";

    private boolean isMaleVoiceName(final String vn) {
        if (vn == null) return false;
        return vn.contains("niwat") || vn.contains("iom") || vn.contains("iog") || vn.contains("iol")
            || vn.contains("tpd") || vn.contains("sfb") || vn.contains("guy") || vn.contains("yunxi")
            || vn.contains("yunjian") || vn.contains("keita") || vn.contains("injoon")
            || vn.contains("alvaro") || vn.contains("henri") || vn.contains("conrad")
            || (vn.contains("male") && !vn.contains("female"));
    }

    private boolean isFemaleVoiceName(final String vn) {
        if (vn == null) return false;
        return vn.contains("premwadee") || vn.contains("th-th-x-mol") || vn.contains("thf")
            || vn.contains("aria") || vn.contains("jenny") || vn.contains("sfg") || vn.contains("tpc")
            || vn.contains("xiaoxiao") || vn.contains("nanami") || vn.contains("sunhi")
            || vn.contains("elvira") || vn.contains("denise") || vn.contains("katja")
            || vn.contains("kanya") || vn.contains("helena") || vn.contains("female");
    }

    private void speakInternal(final String text, final String localeTag, final float pitch, final float rate) {
        speakInternal(text, localeTag, pitch, rate, pitch < 0.96f ? "male" : "female");
    }

    private void speakInternal(final String text, final String localeTag, final float pitch, final float rate, final String gender) {
        if (text == null || text.trim().isEmpty()) return;
        final String g = "male".equalsIgnoreCase(gender) ? "male" : "female";
        if (tts == null || !ttsReady) {
            pendingSpeechText = text;
            pendingSpeechLocale = localeTag;
            pendingSpeechPitch = pitch;
            pendingSpeechRate = rate;
            pendingSpeechGender = g;
            return;
        }
        try {
            Locale requested = (localeTag != null && !localeTag.trim().isEmpty())
                ? Locale.forLanguageTag(localeTag.trim())
                : Locale.getDefault();
            int avail = tts.isLanguageAvailable(requested);
            if (avail == TextToSpeech.LANG_MISSING_DATA || avail == TextToSpeech.LANG_NOT_SUPPORTED) {
                // Never silently fall back across languages; notify WebView so it can show status / use /api/tts
                final String reqTag = requested.toLanguageTag();
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        if (webView != null) {
                            webView.evaluateJavascript(
                                "if(window.__onAndroidTtsStatus){window.__onAndroidTtsStatus({ok:false,reason:'missing_local_voice',locale:" + JSONObject.quote(reqTag) + "});}",
                                null
                            );
                        }
                    }
                });
                return;
            }
            Locale activeLoc = requested;
            tts.setLanguage(activeLoc);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                try {
                    String langPrefix = activeLoc.getLanguage().toLowerCase(Locale.US);
                    Voice bestVoice = null;
                    int bestScore = -999;
                    boolean wantMale = "male".equals(g);
                    for (Voice v : tts.getVoices()) {
                        if (v == null || v.getLocale() == null) continue;
                        if (!v.getLocale().getLanguage().toLowerCase(Locale.US).equals(langPrefix)) continue;
                        String vn = v.getName() != null ? v.getName().toLowerCase(Locale.US) : "";
                        int sc = 0;
                        if (v.getLocale().getCountry().equalsIgnoreCase(activeLoc.getCountry())) sc += 4;
                        if (wantMale) {
                            if (isMaleVoiceName(vn)) sc += 22;
                            if (isFemaleVoiceName(vn)) sc -= 30;
                        } else {
                            if (isFemaleVoiceName(vn)) sc += 18;
                            if (isMaleVoiceName(vn)) sc -= 25;
                        }
                        if (vn.contains("neural") || vn.contains("network") || vn.contains("wavenet")) sc += 6;
                        if (v.getQuality() >= Voice.QUALITY_HIGH) sc += 4;
                        if (sc > bestScore) {
                            bestScore = sc;
                            bestVoice = v;
                        }
                    }
                    if (wantMale && (bestVoice == null || !isMaleVoiceName(bestVoice.getName() != null ? bestVoice.getName().toLowerCase(Locale.US) : ""))) {
                        // Never fall back to a female system voice when Male was explicitly requested
                        return;
                    }
                    if (bestVoice != null) {
                        tts.setVoice(bestVoice);
                    }
                } catch (Exception ignored) {}
            }
            float defaultPitch = "male".equals(g) ? 0.88f : 1.08f;
            tts.setPitch(pitch > 0.5f ? pitch : defaultPitch);
            tts.setSpeechRate(rate > 0.5f ? rate : 1.04f);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                // 300ms silent pre-padding prevents clipped first syllables on Android/Bluetooth audio
                tts.playSilentUtterance(300L, TextToSpeech.QUEUE_FLUSH, "poai_prepad");
                tts.speak(text.trim(), TextToSpeech.QUEUE_ADD, null, "poai_sec");
            } else {
                tts.speak(text.trim(), TextToSpeech.QUEUE_FLUSH, null);
            }
        } catch (Exception ignored) {}
    }

    public class AndroidJsBridge {
        @JavascriptInterface
        public boolean isAndroidApp() {
            return true;
        }

        @JavascriptInterface
        public void clearWebCache() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        if (webView != null) {
                            // Clear transient HTTP/UI WebView cache only (never touches cache.db or _app_profile)
                            webView.clearCache(false);
                        }
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public boolean isTtsReady() {
            return ttsReady;
        }

        @JavascriptInterface
        public boolean isTtsLanguageAvailable(final String localeTag) {
            if (tts == null || !ttsReady) return false;
            try {
                Locale loc = (localeTag != null && !localeTag.trim().isEmpty())
                    ? Locale.forLanguageTag(localeTag.trim())
                    : Locale.getDefault();
                int avail = tts.isLanguageAvailable(loc);
                return avail >= TextToSpeech.LANG_AVAILABLE;
            } catch (Exception e) {
                return false;
            }
        }

        @JavascriptInterface
        public String getTtsStatusJson(final String localeTag) {
            try {
                String tag = (localeTag != null && !localeTag.trim().isEmpty()) ? localeTag.trim() : Locale.getDefault().toLanguageTag();
                boolean avail = isTtsLanguageAvailable(tag);
                boolean male = hasMaleVoice(tag);
                return new JSONObject()
                    .put("ready", ttsReady)
                    .put("available", avail)
                    .put("hasMaleVoice", male)
                    .put("locale", tag)
                    .toString();
            } catch (Exception e) {
                return "{\"ready\":false,\"available\":false,\"hasMaleVoice\":false,\"locale\":\"\"}";
            }
        }

        @JavascriptInterface
        public void openTtsSettings() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent installIntent = new Intent(TextToSpeech.Engine.ACTION_INSTALL_TTS_DATA);
                        installIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(installIntent);
                    } catch (Exception e1) {
                        try {
                            Intent settingsIntent = new Intent("com.android.settings.TTS_SETTINGS");
                            settingsIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(settingsIntent);
                        } catch (Exception ignored) {}
                    }
                }
            });
        }

        @JavascriptInterface
        public boolean hasMaleVoice(final String localeTag) {
            if (tts == null || !ttsReady || Build.VERSION.SDK_INT < Build.VERSION_CODES.LOLLIPOP) return false;
            try {
                Locale loc = (localeTag != null && !localeTag.trim().isEmpty())
                    ? Locale.forLanguageTag(localeTag.trim())
                    : Locale.getDefault();
                String langPrefix = loc.getLanguage().toLowerCase(Locale.US);
                for (Voice v : tts.getVoices()) {
                    if (v == null || v.getLocale() == null) continue;
                    if (!v.getLocale().getLanguage().toLowerCase(Locale.US).equals(langPrefix)) continue;
                    String vn = v.getName() != null ? v.getName().toLowerCase(Locale.US) : "";
                    if (isMaleVoiceName(vn)) return true;
                }
            } catch (Exception ignored) {}
            return false;
        }

        @JavascriptInterface
        public void speakText(final String text, final String localeTag, final float pitch, final float rate) {
            speakText(text, localeTag, pitch, rate, pitch < 0.96f ? "male" : "female");
        }

        @JavascriptInterface
        public void speakText(final String text, final String localeTag, final float pitch, final float rate, final String gender) {
            if (text == null || text.trim().isEmpty()) return;
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    speakInternal(text, localeTag, pitch, rate, gender);
                }
            });
        }

        @JavascriptInterface
        public void stopSpeaking() {
            pendingSpeechText = null;
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        if (tts != null) tts.stop();
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void startVoiceInput(final String localeTag) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                        String loc = (localeTag != null && !localeTag.trim().isEmpty()) ? localeTag.trim() : "th-TH";
                        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, loc);
                        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, loc);
                        intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5);
                        intent.putExtra(RecognizerIntent.EXTRA_PROMPT, "PhotoOrganizerAI Voice (" + loc + ")");
                        startActivityForResult(intent, REQ_VOICE_ASK);
                    } catch (Exception ignored) {
                        if (webView != null) {
                            webView.evaluateJavascript("if(window.__onAndroidVoiceResult){window.__onAndroidVoiceResult('');}", null);
                        }
                    }
                }
            });
        }

        @JavascriptInterface
        public void openMapPicker(final double lat, final double lon, final String label) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        String safeLabel = (label != null && !label.trim().isEmpty())
                            ? label.trim()
                            : String.format(Locale.US, "%.5f,%.5f", lat, lon);
                        String encLabel = Uri.encode(safeLabel);
                        boolean inChina = (lat >= 18.15 && lat <= 53.56 && lon >= 73.50 && lon <= 135.09)
                            && !(lat >= 22.10 && lat <= 22.60 && lon >= 113.45 && lon <= 114.50)
                            && !(lat >= 21.85 && lat <= 25.35 && lon >= 119.95 && lon <= 122.05);
                        boolean inKorea = (lat >= 33.0 && lat <= 38.7 && lon >= 124.5 && lon <= 131.9);

                        List<Intent> targeted = new ArrayList<>();
                        android.content.pm.PackageManager pm = getPackageManager();
                        if (inChina) {
                            // Amap (Gaode) & Baidu Maps URI schemes
                            Intent amap = new Intent(Intent.ACTION_VIEW, Uri.parse(
                                "androidamap://viewMap?sourceApplication=PhotoOrganizerAI&poiname=" + encLabel + "&lat=" + lat + "&lon=" + lon + "&dev=1"
                            ));
                            if (amap.resolveActivity(pm) != null) targeted.add(amap);
                            Intent baidu = new Intent(Intent.ACTION_VIEW, Uri.parse(
                                "baidumap://map/marker?location=" + lat + "," + lon + "&title=" + encLabel + "&coord_type=wgs84&src=PhotoOrganizerAI"
                            ));
                            if (baidu.resolveActivity(pm) != null) targeted.add(baidu);
                        } else if (inKorea) {
                            Intent naver = new Intent(Intent.ACTION_VIEW, Uri.parse(
                                "nmap://place?lat=" + lat + "&lng=" + lon + "&name=" + encLabel + "&appname=com.kaew957.photoorganizerai"
                            ));
                            if (naver.resolveActivity(pm) != null) targeted.add(naver);
                            Intent kakao = new Intent(Intent.ACTION_VIEW, Uri.parse(
                                "kakaomap://look?p=" + lat + "," + lon
                            ));
                            if (kakao.resolveActivity(pm) != null) targeted.add(kakao);
                        }

                        Intent geoIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(
                            "geo:" + lat + "," + lon + "?q=" + lat + "," + lon + "(" + encLabel + ")"
                        ));
                        if (!targeted.isEmpty()) {
                            Intent chooser = Intent.createChooser(geoIntent, "Open Map (" + safeLabel + ")");
                            chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, targeted.toArray(new Intent[0]));
                            chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(chooser);
                        } else if (geoIntent.resolveActivity(pm) != null) {
                            Intent chooser = Intent.createChooser(geoIntent, "Open Map (" + safeLabel + ")");
                            chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(chooser);
                        } else {
                            String webUrl = inChina
                                ? ("https://uri.amap.com/marker?position=" + lon + "," + lat + "&name=" + encLabel)
                                : ("https://www.openstreetmap.org/?mlat=" + lat + "&mlon=" + lon + "#map=16/" + lat + "/" + lon);
                            Intent webIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(webUrl));
                            webIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                            startActivity(webIntent);
                        }
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void pickExternalFolder() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                    intent.addFlags(
                        Intent.FLAG_GRANT_READ_URI_PERMISSION |
                        Intent.FLAG_GRANT_WRITE_URI_PERMISSION |
                        Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION |
                        Intent.FLAG_GRANT_PREFIX_URI_PERMISSION
                    );
                    try {
                        startActivityForResult(intent, REQ_SAF_TREE);
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void requestBluetoothPermissions() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (Build.VERSION.SDK_INT >= 31) {
                        requestPermissions(new String[]{
                            Manifest.permission.BLUETOOTH_CONNECT,
                            Manifest.permission.BLUETOOTH_SCAN,
                            Manifest.permission.BLUETOOTH_ADVERTISE
                        }, 205);
                    }
                }
            });
        }

        @JavascriptInterface
        public void makeBluetoothDiscoverable() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (Build.VERSION.SDK_INT >= 31 &&
                        checkSelfPermission(Manifest.permission.BLUETOOTH_ADVERTISE) != PackageManager.PERMISSION_GRANTED) {
                        requestPermissions(new String[]{
                            Manifest.permission.BLUETOOTH_CONNECT,
                            Manifest.permission.BLUETOOTH_SCAN,
                            Manifest.permission.BLUETOOTH_ADVERTISE
                        }, 206);
                        return;
                    }
                    try {
                        Intent i = new Intent(BluetoothAdapter.ACTION_REQUEST_DISCOVERABLE);
                        i.putExtra(BluetoothAdapter.EXTRA_DISCOVERABLE_DURATION, 300);
                        startActivity(i);
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void requestInstallPermission() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        try {
                            Intent i = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES);
                            i.setData(Uri.parse("package:" + getPackageName()));
                            startActivity(i);
                        } catch (Exception ignored) {}
                    }
                }
            });
        }

        @JavascriptInterface
        public void openAppInfoSettings() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    openOwnAppInfoSettings();
                }
            });
        }

        @JavascriptInterface
        public void openExternalUrl(final String url) {
            if (url == null || url.trim().isEmpty()) return;
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent browserIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(url.trim()));
                        browserIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(browserIntent);
                    } catch (Exception ignored) {}
                }
            });
        }

        @JavascriptInterface
        public void showReinstallDialog(final String versionName, final String savedPath, final String notice) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (isFinishing()) return;
                    String verLabel = (versionName != null && !versionName.trim().isEmpty()) ? ("v" + versionName.trim()) : "เวอร์ชันใหม่";
                    String defaultApkName = UpdateManager.buildVersionedApkName(versionName);
                    String apkLocation = (savedPath != null && !savedPath.trim().isEmpty())
                        ? savedPath.trim()
                        : ("/storage/emulated/0/Download/" + defaultApkName);
                    String extraNotice = (notice != null && !notice.trim().isEmpty())
                        ? ("\n\n" + notice.trim())
                        : "";
                    String msg = "ดาวน์โหลดไฟล์ APK (" + verLabel + ") เรียบร้อยแล้ว\n"
                        + "ตำแหน่งไฟล์: " + apkLocation + "\n\n"
                        + "ขั้นตอนการอัปเดต (เฉพาะครั้งนี้ครั้งเดียว):\n"
                        + "1. กดปุ่ม \"เปิด App Info\" ด้านล่าง แล้วกด ถอนการติดตั้ง (Uninstall) แอปเวอร์ชันเก่า 1 ครั้ง\n"
                        + "2. เปิดแอปไฟล์ (My Files / Files) ไปที่โฟลเดอร์ Download แล้วแตะไฟล์ APK ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่\n"
                        + "3. หลังจากนี้จะสามารถกดอัปเดตทับได้ทันทีโดยไม่ต้องลบแอปอีก"
                        + extraNotice;
                    new AlertDialog.Builder(MainActivity.this)
                        .setTitle("⚠️ ต้องถอนการติดตั้งเวอร์ชันเก่า 1 ครั้ง")
                        .setMessage(msg)
                        .setPositiveButton("⚙ เปิด App Info เพื่อถอนการติดตั้ง", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                openOwnAppInfoSettings();
                            }
                        })
                        .setNegativeButton("ไว้ทีหลัง", null)
                        .show();
                }
            });
        }
    }

    private void openOwnAppInfoSettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            intent.setData(Uri.parse("package:" + getPackageName()));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (Exception ignored) {
            try {
                Intent fallback = new Intent(Settings.ACTION_MANAGE_APPLICATIONS_SETTINGS);
                fallback.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(fallback);
            } catch (Exception ignored2) {}
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Start independent Foreground Service
        Intent svc = new Intent(this, ScanService.class);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(svc);
        } else {
            startService(svc);
        }

        // Clear transient WebView HTTP cache & session cookies on launch without wiping active ScanService imports
        try {
            CookieManager.getInstance().removeSessionCookies(null);
            CookieManager.getInstance().flush();
        } catch (Exception ignored) {}
        initWebView();
        try {
            tts = new TextToSpeech(this, new TextToSpeech.OnInitListener() {
                @Override
                public void onInit(int status) {
                    ttsReady = (status == TextToSpeech.SUCCESS);
                    if (ttsReady) {
                        try {
                            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                                private void emitLipSync(final String evtType, final int start, final int end) {
                                    handler.post(new Runnable() {
                                        @Override
                                        public void run() {
                                            if (webView != null) {
                                                try {
                                                    webView.evaluateJavascript(
                                                        "if(window.AiSecretary&&AiSecretary.onNativeTtsEvent){AiSecretary.onNativeTtsEvent('"
                                                            + evtType + "'," + start + "," + end + ");}",
                                                        null
                                                    );
                                                } catch (Exception ignored) {}
                                            }
                                        }
                                    });
                                }

                                @Override
                                public void onStart(String utteranceId) {
                                    if ("poai_sec".equals(utteranceId)) {
                                        emitLipSync("start", 0, 0);
                                    }
                                }

                                @Override
                                public void onRangeStart(String utteranceId, int start, int end, int frame) {
                                    if ("poai_sec".equals(utteranceId)) {
                                        emitLipSync("range", start, end);
                                    }
                                }

                                @Override
                                public void onDone(String utteranceId) {
                                    if ("poai_sec".equals(utteranceId)) {
                                        emitLipSync("done", 0, 0);
                                    }
                                }

                                @Override
                                public void onError(String utteranceId) {
                                    if ("poai_sec".equals(utteranceId)) {
                                        emitLipSync("error", 0, 0);
                                    }
                                }
                            });
                        } catch (Exception ignored) {}
                        // Warm up audio synthesizer on startup
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                            try { tts.playSilentUtterance(120L, TextToSpeech.QUEUE_ADD, "poai_warmup"); } catch (Exception ignored) {}
                        }
                        final String pText = pendingSpeechText;
                        final String pLoc = pendingSpeechLocale;
                        final float pPitch = pendingSpeechPitch;
                        final float pRate = pendingSpeechRate;
                        final String pGender = pendingSpeechGender;
                        if (pText != null && !pText.trim().isEmpty()) {
                            pendingSpeechText = null;
                            handler.postDelayed(new Runnable() {
                                @Override
                                public void run() {
                                    speakInternal(pText, pLoc, pPitch, pRate, pGender);
                                }
                            }, 180L);
                        }
                    }
                }
            });
        } catch (Exception ignored) {}
        try { webView.clearCache(false); } catch (Exception ignored) {}
        requestRequiredPermissions();
        loadAppWhenReady(0);
        handleShareIntent(getIntent());
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void initWebView() {
        if (webView != null) {
            try {
                ViewGroup parent = (ViewGroup) webView.getParent();
                if (parent != null) parent.removeView(webView);
                webView.destroy();
            } catch (Exception ignored) {}
        }
        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#F8FAFC"));
        webView.setLayoutParams(new ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        ));
        webView.setVerticalScrollBarEnabled(true);
        webView.setHorizontalScrollBarEnabled(false);
        webView.setScrollbarFadingEnabled(true);
        webView.setOverScrollMode(View.OVER_SCROLL_IF_CONTENT_SCROLLS);
        webView.setNestedScrollingEnabled(true);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.JELLY_BEAN_MR1) {
            settings.setMediaPlaybackRequiresUserGesture(false);
        }
        webView.addJavascriptInterface(new AndroidJsBridge(), "AndroidBridge");

        webView.setWebViewClient(new WebViewClient() {
            private boolean handleCustomUrlScheme(String url) {
                if (url == null) return false;
                String lower = url.toLowerCase(Locale.US);
                if (lower.startsWith("shortcuts://")) {
                    // Guard against iOS Apple Shortcuts links in Android WebView to prevent net::ERR_UNKNOWN_URL_SCHEME
                    return true;
                }
                if ((lower.startsWith("http://") || lower.startsWith("https://"))
                    && !lower.startsWith("http://127.0.0.1:" + ScanService.PORT)
                    && !lower.startsWith("http://localhost:" + ScanService.PORT)) {
                    // Open OAuth login pages (rclone 127.0.0.1:53682, Google/Microsoft/Dropbox OAuth),
                    // Google Photos Web, and Google Takeout in the real Android browser.
                    try {
                        Intent browserIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                        browserIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(browserIntent);
                        return true;
                    } catch (Exception ignored) {}
                }
                return false;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (request != null && request.getUrl() != null) {
                    return handleCustomUrlScheme(request.getUrl().toString());
                }
                return false;
            }

            @Override
            @SuppressWarnings("deprecation")
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return handleCustomUrlScheme(url);
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                // Auto-recover from Android WebView renderer OOM/crash instead of showing a blank white screen
                handler.post(new Runnable() {
                    @Override
                    public void run() {
                        pageLoaded = false;
                        initWebView();
                        loadAppWhenReady(0);
                    }
                });
                return true;
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> filePathCallback, FileChooserParams fileChooserParams) {
                if (fileChooserCallback != null) fileChooserCallback.onReceiveValue(null);
                fileChooserCallback = filePathCallback;
                try {
                    Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("image/*");
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                    startActivityForResult(Intent.createChooser(intent, "เลือกรูปภาพ"), REQ_FILE_CHOOSER);
                    return true;
                } catch (Exception e) {
                    fileChooserCallback = null;
                    return false;
                }
            }
            @Override
            public boolean onJsConfirm(WebView view, String url, String message, final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                    .setTitle("ยืนยันการทำงาน")
                    .setMessage(message)
                    .setPositiveButton("ตกลง", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dialog, int which) {
                            result.confirm();
                        }
                    })
                    .setNegativeButton("ยกเลิก", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dialog, int which) {
                            result.cancel();
                        }
                    })
                    .setOnCancelListener(new DialogInterface.OnCancelListener() {
                        @Override
                        public void onCancel(DialogInterface dialog) {
                            result.cancel();
                        }
                    })
                    .show();
                return true;
            }

            @Override
            public boolean onJsAlert(WebView view, String url, String message, final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                    .setTitle("PhotoOrganizerAI")
                    .setMessage(message)
                    .setPositiveButton("ตกลง", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dialog, int which) {
                            result.confirm();
                        }
                    })
                    .setOnCancelListener(new DialogInterface.OnCancelListener() {
                        @Override
                        public void onCancel(DialogInterface dialog) {
                            result.confirm();
                        }
                    })
                    .show();
                return true;
            }
        });

        setContentView(webView);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShareIntent(intent);
    }

    private void handleShareIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        final List<Uri> uris = new ArrayList<>();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri u = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (u != null) uris.add(u);
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> list = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (list != null) uris.addAll(list);
        }
        if (uris.isEmpty()) return;

        new Thread(new Runnable() {
            @Override
            public void run() {
                File destDir = new File(PhotoEngine.externalImportRoot(), "Bluetooth_Share");
                if (!destDir.exists()) destDir.mkdirs();
                PhotoEngine.markSessionImport(destDir);
                int saved = 0;
                for (int i = 0; i < uris.size(); i++) {
                    Uri u = uris.get(i);
                    String name = queryDisplayName(u);
                    if (name == null || name.trim().isEmpty()) {
                        name = "shared_" + System.currentTimeMillis() + "_" + i + ".jpg";
                    }
                    name = name.replaceAll("[\\\\/:*?\"<>|]", "_");
                    File out = new File(destDir, name);
                    try (InputStream in = getContentResolver().openInputStream(u);
                         FileOutputStream fos = new FileOutputStream(out)) {
                        if (in != null) {
                            byte[] buf = new byte[65536];
                            int n;
                            while ((n = in.read(buf)) > 0) fos.write(buf, 0, n);
                            saved++;
                        }
                    } catch (Exception ignored) {}
                }
                final int totalSaved = saved;
                handler.postDelayed(new Runnable() {
                    @Override
                    public void run() {
                        notifyExternalPicked(destDir.getAbsolutePath(), "Bluetooth/Share", totalSaved);
                    }
                }, 900);
            }
        }, "ShareIntentImporter").start();
    }

    private String queryDisplayName(Uri uri) {
        Cursor c = null;
        try {
            c = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null);
            if (c != null && c.moveToFirst()) return c.getString(0);
        } catch (Exception ignored) {
        } finally {
            if (c != null) c.close();
        }
        return null;
    }

    private void loadAppWhenReady(final int attempt) {
        handler.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (pageLoaded) return;
                pageLoaded = true;
                String tok = ScanService.getOrCreateSessionToken();
                webView.loadUrl("http://127.0.0.1:" + ScanService.PORT + "/#token=" + Uri.encode(tok));
            }
        }, attempt == 0 ? 350 : 600);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_VOICE_ASK) {
            String spoken = "";
            if (resultCode == RESULT_OK && data != null) {
                ArrayList<String> matches = data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
                if (matches != null && !matches.isEmpty() && matches.get(0) != null) {
                    spoken = matches.get(0).trim();
                }
            }
            final String finalSpoken = spoken;
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    if (webView != null) {
                        webView.evaluateJavascript("if(window.__onAndroidVoiceResult){window.__onAndroidVoiceResult(" + JSONObject.quote(finalSpoken) + ");}", null);
                    }
                }
            });
            return;
        }
        if (requestCode == REQ_FILE_CHOOSER) {
            if (fileChooserCallback != null) {
                Uri[] results = null;
                if (resultCode == RESULT_OK && data != null) {
                    if (data.getClipData() != null) {
                        int n = data.getClipData().getItemCount();
                        results = new Uri[n];
                        for (int i = 0; i < n; i++) results[i] = data.getClipData().getItemAt(i).getUri();
                    } else if (data.getData() != null) {
                        results = new Uri[]{data.getData()};
                    }
                }
                fileChooserCallback.onReceiveValue(results);
                fileChooserCallback = null;
            }
            return;
        }
        if (requestCode == REQ_SAF_TREE && resultCode == RESULT_OK && data != null && data.getData() != null) {
            final Uri treeUri = data.getData();
            try {
                getContentResolver().takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                );
            } catch (Exception ignored) {}

            // First try direct POSIX path (/storage/<UUID>/...) for full USB 3.0 speed
            final String directPath = PhotoEngine.resolveDirectPathFromTreeUri(treeUri);
            if (directPath != null) {
                File dir = new File(directPath);
                int cnt = 0;
                File[] files = dir.listFiles();
                if (files != null) {
                    for (File f : files) if (PhotoEngine.isSupportedImage(f)) cnt++;
                }
                notifyExternalPicked(directPath, "USB/SSD (" + dir.getName() + ")", cnt);
            } else {
                // Fallback for SAF-only USB OTG / MTP / cloud providers: import into External folder in background
                notifyImportProgress("กำลังดึงรูปจาก USB / External Drive...");
                new Thread(new Runnable() {
                    @Override
                    public void run() {
                        String seg = treeUri.getLastPathSegment();
                        String cleanName = (seg != null ? seg : "USB_Drive").replaceAll("[^A-Za-z0-9._-]", "_");
                        if (cleanName.length() > 36) cleanName = cleanName.substring(0, 36);
                        File destDir = new File(PhotoEngine.externalImportRoot(), "USB_" + cleanName);
                        PhotoEngine.markSessionImport(destDir);
                        int count = PhotoEngine.importSafTreeToFolder(MainActivity.this, treeUri, destDir, 3000);
                        notifyExternalPicked(destDir.getAbsolutePath(), "USB/External (" + cleanName + ")", count);
                    }
                }, "SafUsbImporter").start();
            }
        }
    }

    private void notifyImportProgress(final String msg) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView != null) {
                    webView.evaluateJavascript("if(window.onExternalImportProgress){window.onExternalImportProgress(" + JSONObject.quote(msg) + ");}", null);
                }
            }
        });
    }

    private void notifyExternalPicked(final String path, final String label, final int count) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (webView != null) {
                    String js = "if(window.onExternalFolderPicked){window.onExternalFolderPicked(" +
                        JSONObject.quote(path) + "," + JSONObject.quote(label) + "," + count + ");}";
                    webView.evaluateJavascript(js, null);
                }
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pageLoaded && webView != null) {
            // Refresh quick folders in case storage permission was just granted
            webView.evaluateJavascript("if (typeof init === 'function' && !document.getElementById('inputDir').value) { init(); }", null);
        }
    }

    private void requestRequiredPermissions() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 201);
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            if (!Environment.isExternalStorageManager()) {
                new AlertDialog.Builder(this)
                    .setTitle("อนุญาตเข้าถึงไฟล์รูปภาพทั้งหมด")
                    .setMessage("PhotoOrganizerAI ต้องการสิทธิ์เข้าถึงไฟล์ทั้งหมด (All Files Access) เพื่อสแกน คัดแยก และย้ายรูปภาพในเครื่องโดยตรงครับ")
                    .setPositiveButton("เปิดหน้าตั้งค่าสิทธิ์", new DialogInterface.OnClickListener() {
                        @Override
                        public void onClick(DialogInterface dialog, int which) {
                            try {
                                Intent i = new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION);
                                i.setData(Uri.parse("package:" + getPackageName()));
                                startActivity(i);
                            } catch (Exception e) {
                                Intent i = new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION);
                                startActivity(i);
                            }
                        }
                    })
                    .setNegativeButton("ไว้ทีหลัง", null)
                    .show();
            }
        } else {
            if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{
                    Manifest.permission.READ_EXTERNAL_STORAGE,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE
                }, 202);
            }
        }
    }

    @Override
    protected void onDestroy() {
        try {
            if (tts != null) {
                tts.stop();
                tts.shutdown();
                tts = null;
                ttsReady = false;
            }
        } catch (Exception ignored) {}
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (webView != null) {
            webView.evaluateJavascript(
                "(function(){" +
                "var sp=document.getElementById('secPersonalizeModal');" +
                "if(sp && sp.classList.contains('open')){closeSecPersonalizeModal();return 'handled';}" +
                "var um=document.getElementById('updateAlertModal');" +
                "if(um && um.classList.contains('open')){closeUpdateAlertModal();return 'handled';}" +
                "var im=document.getElementById('installModal');" +
                "if(im && im.classList.contains('open')){closeInstallModal();return 'handled';}" +
                "var zm=document.getElementById('zoomModal');" +
                "if(zm && zm.classList.contains('open')){closeZoom();return 'handled';}" +
                "var bm=document.getElementById('browserModal');" +
                "if(bm && bm.classList.contains('open')){closeBrowser();return 'handled';}" +
                "if(typeof currentView!=='undefined' && currentView!=='scan'){switchView('scan');return 'handled';}" +
                "return 'exit';" +
                "})()",
                new android.webkit.ValueCallback<String>() {
                    @Override
                    public void onReceiveValue(String value) {
                        if (value == null || !value.contains("handled")) {
                            moveTaskToBack(true);
                        }
                    }
                }
            );
        } else {
            moveTaskToBack(true);
        }
    }
}
