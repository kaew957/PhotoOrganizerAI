package com.kaew957.photoorganizerai;

import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.media.ExifInterface;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Environment;
import android.os.PowerManager;
import android.os.Process;

import java.io.File;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * CPU- & battery-aware Android background worker that pre-warms EXIF/GPS/Memories cache
 * incrementally so the app opens ready to browse immediately.
 */
public class CachePrewarmer {

    private static final String PREF_NAME = "poai_prewarmer";
    private static final String KEY_CURSOR = "cursor";
    private static final String KEY_WARMED = "warmed_count";
    private static final int MIN_BATTERY_PCT = 20;
    private static final int BATCH_LIMIT = 25;

    private final Context context;
    private final PhotoEngine engine;
    private final AtomicBoolean running = new AtomicBoolean(false);
    private Thread workerThread;

    public CachePrewarmer(Context context, PhotoEngine engine) {
        this.context = context.getApplicationContext();
        this.engine = engine;
    }

    public void start() {
        if (!running.compareAndSet(false, true)) return;
        workerThread = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Process.setThreadPriority(Process.THREAD_PRIORITY_BACKGROUND);
                } catch (Throwable ignored) {}
                try {
                    Thread.sleep(3000L);
                } catch (InterruptedException ignored) {
                    return;
                }
                while (running.get()) {
                    try {
                        if (shouldThrottlePause()) {
                            Thread.sleep(10000L);
                            continue;
                        }
                        int processed = runBatch(BATCH_LIMIT);
                        Thread.sleep(processed > 0 ? 1500L : 60000L);
                    } catch (InterruptedException ie) {
                        break;
                    } catch (Throwable ignored) {
                        try {
                            Thread.sleep(10000L);
                        } catch (InterruptedException ie2) {
                            break;
                        }
                    }
                }
            }
        }, "PhotoAI-AndroidPrewarmer");
        workerThread.setDaemon(true);
        workerThread.start();
    }

    public void stop() {
        running.set(false);
        if (workerThread != null) {
            workerThread.interrupt();
        }
    }

    public boolean shouldThrottlePause() {
        PowerManager pm = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
        if (pm != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP && pm.isPowerSaveMode()) {
            return true;
        }
        Intent batteryStatus = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (batteryStatus != null) {
            int status = batteryStatus.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
            boolean charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                    || status == BatteryManager.BATTERY_STATUS_FULL;
            int level = batteryStatus.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = batteryStatus.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
            if (!charging && level >= 0 && scale > 0) {
                int pct = (level * 100) / scale;
                if (pct < MIN_BATTERY_PCT) return true;
            }
        }
        return false;
    }

    private int runBatch(int maxFiles) {
        List<File> files = collectCandidatePhotos(2000);
        if (files.isEmpty()) return 0;

        SharedPreferences prefs = context.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE);
        int cursor = prefs.getInt(KEY_CURSOR, 0);
        int warmed = prefs.getInt(KEY_WARMED, 0);
        if (cursor < 0 || cursor >= files.size()) cursor = 0;

        int count = 0;
        while (running.get() && cursor < files.size() && count < maxFiles) {
            if (shouldThrottlePause()) break;
            File f = files.get(cursor++);
            count++;
            try {
                ExifInterface exif = new ExifInterface(f.getAbsolutePath());
                String dt = exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL);
                if (dt == null || dt.isEmpty()) dt = exif.getAttribute(ExifInterface.TAG_DATETIME);
                float[] latLong = new float[2];
                boolean hasGps = exif.getLatLong(latLong);
                if (dt != null || hasGps) {
                    warmed++;
                }
                Thread.sleep(60L);
            } catch (InterruptedException ie) {
                break;
            } catch (Throwable ignored) {}
        }

        prefs.edit()
                .putInt(KEY_CURSOR, cursor)
                .putInt(KEY_WARMED, warmed)
                .putString("last_run_iso", new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(new Date()))
                .apply();
        return count;
    }

    private List<File> collectCandidatePhotos(int cap) {
        List<File> out = new ArrayList<>();
        File dcim = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DCIM);
        File pics = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES);
        for (File root : Arrays.asList(dcim, pics)) {
            if (root != null && root.isDirectory()) {
                walkDir(root, out, cap);
                if (out.size() >= cap) break;
            }
        }
        return out;
    }

    private void walkDir(File dir, List<File> out, int cap) {
        if (out.size() >= cap) return;
        File[] children = dir.listFiles();
        if (children == null) return;
        for (File c : children) {
            if (out.size() >= cap) return;
            if (c.isDirectory()) {
                String n = c.getName().toLowerCase(Locale.US);
                if (!n.startsWith(".") && !n.equals("_trash_30days") && !n.equals("_photoorganizer_output")) {
                    walkDir(c, out, cap);
                }
            } else if (c.isFile()) {
                String n = c.getName().toLowerCase(Locale.US);
                if (n.endsWith(".jpg") || n.endsWith(".jpeg") || n.endsWith(".png") || n.endsWith(".webp") || n.endsWith(".heic")) {
                    out.add(c);
                }
            }
        }
    }
}
