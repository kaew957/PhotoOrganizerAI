package com.kaew957.photoorganizerai;

import android.annotation.SuppressLint;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothServerSocket;
import android.bluetooth.BluetoothSocket;
import android.content.Context;
import android.os.Environment;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.UUID;

/**
 * Native Bluetooth manager supporting:
 * 1. Listing paired devices (other Android phones, Tablets, Windows PC, Mac, etc.)
 * 2. Detecting standard OS Bluetooth OPP received folders (from PC, Mac, Android, Tablet)
 * 3. Direct Bluetooth RFCOMM photo server & client for phone-to-phone/tablet photo pull without Wi-Fi
 */
public class BluetoothHelper {

    public static final UUID APP_UUID = UUID.fromString("a7e3b9c1-4d2e-4f8a-9b1c-8e5d2a1f3c6b");
    private static final String SERVICE_NAME = "PhotoOrganizerAI_BT";

    private final Context context;
    private BluetoothServerSocket serverSocket;
    private Thread serverThread;
    private volatile boolean serverRunning = false;

    public BluetoothHelper(Context context) {
        this.context = context.getApplicationContext();
    }

    @SuppressLint("MissingPermission")
    public JSONObject getBluetoothStatusJson() throws Exception {
        JSONObject out = new JSONObject();
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        if (adapter == null) {
            out.put("supported", false);
            out.put("enabled", false);
            out.put("server_running", false);
            out.put("devices", new JSONArray());
            out.put("received_folders", findBluetoothReceiveFoldersJson());
            return out;
        }
        out.put("supported", true);
        boolean enabled = false;
        try { enabled = adapter.isEnabled(); } catch (SecurityException ignored) {}
        out.put("enabled", enabled);
        out.put("server_running", serverRunning);
        try {
            out.put("local_name", adapter.getName() != null ? adapter.getName() : "Android");
        } catch (SecurityException e) {
            out.put("local_name", "Android");
        }

        JSONArray devices = new JSONArray();
        if (enabled) {
            try {
                Set<BluetoothDevice> bonded = adapter.getBondedDevices();
                if (bonded != null) {
                    for (BluetoothDevice d : bonded) {
                        JSONObject o = new JSONObject();
                        o.put("name", d.getName() != null ? d.getName() : d.getAddress());
                        o.put("address", d.getAddress());
                        int major = d.getBluetoothClass() != null ? d.getBluetoothClass().getMajorDeviceClass() : 0;
                        String kind = "device";
                        if (major == 0x0100) kind = "pc_mac";
                        else if (major == 0x0200) kind = "phone";
                        o.put("kind", kind);
                        devices.put(o);
                    }
                }
            } catch (SecurityException e) {
                out.put("permission_needed", true);
            }
        }
        out.put("devices", devices);
        out.put("received_folders", findBluetoothReceiveFoldersJson());
        return out;
    }

    public JSONArray findBluetoothReceiveFoldersJson() throws Exception {
        File ext = Environment.getExternalStorageDirectory();
        List<File> candidates = Arrays.asList(
            new File(ext, "Download/Bluetooth"),
            new File(ext, "Bluetooth"),
            new File(ext, "bluetooth"),
            new File(ext, "Download/Quick Share"),
            new File(ext, "Download/Nearby Share"),
            new File(PhotoEngine.externalImportRoot(), "Bluetooth_Share")
        );
        JSONArray arr = new JSONArray();
        for (File dir : candidates) {
            if (!dir.isDirectory()) continue;
            int cnt = 0;
            File[] files = dir.listFiles();
            if (files != null) {
                for (File f : files) {
                    if (PhotoEngine.isSupportedImage(f)) cnt++;
                }
            }
            JSONObject o = new JSONObject();
            o.put("name", dir.getName());
            o.put("path", dir.getAbsolutePath());
            o.put("photo_count", cnt);
            arr.put(o);
        }
        return arr;
    }

    /**
     * Start Bluetooth RFCOMM server so another phone/tablet running PhotoOrganizerAI
     * can pull photos directly from this device over Bluetooth (no Wi-Fi needed).
     */
    @SuppressLint("MissingPermission")
    public synchronized JSONObject toggleBtServer(boolean enable, final String shareFolder) throws Exception {
        JSONObject resp = new JSONObject();
        if (!enable) {
            stopServer();
            resp.put("ok", true);
            resp.put("server_running", false);
            resp.put("message", "ปิดโหมดส่ง/รับ Bluetooth Direct แล้ว");
            return resp;
        }
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        if (adapter == null || !adapter.isEnabled()) {
            resp.put("ok", false);
            resp.put("message", "กรุณาเปิด Bluetooth บนมือถือก่อนครับ");
            return resp;
        }
        stopServer();
        try {
            serverSocket = adapter.listenUsingRfcommWithServiceRecord(SERVICE_NAME, APP_UUID);
            serverRunning = true;
            final String folderToServe = (shareFolder != null && !shareFolder.trim().isEmpty() && new File(shareFolder).isDirectory())
                ? shareFolder.trim()
                : new File(Environment.getExternalStorageDirectory(), "DCIM/Camera").getAbsolutePath();

            serverThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    while (serverRunning && serverSocket != null) {
                        try {
                            BluetoothSocket sock = serverSocket.accept();
                            handleIncomingBtClient(sock, folderToServe);
                        } catch (IOException e) {
                            break;
                        }
                    }
                    serverRunning = false;
                }
            }, "PhotoAI_BT_Server");
            serverThread.start();
            resp.put("ok", true);
            resp.put("server_running", true);
            resp.put("message", "เปิดรับเชื่อมต่อ Bluetooth Direct แล้ว (แชร์โฟลเดอร์: " + new File(folderToServe).getName() + ")");
        } catch (SecurityException se) {
            resp.put("ok", false);
            resp.put("message", "ยังไม่ได้รับสิทธิ์ Bluetooth Connect กรุณากดอนุญาตสิทธิ์ก่อน");
        } catch (IOException ioe) {
            resp.put("ok", false);
            resp.put("message", "เปิด Bluetooth Server ไม่สำเร็จ: " + ioe.getMessage());
        }
        return resp;
    }

    public synchronized void stopServer() {
        serverRunning = false;
        try {
            if (serverSocket != null) {
                serverSocket.close();
                serverSocket = null;
            }
        } catch (IOException ignored) {}
    }

    private void handleIncomingBtClient(BluetoothSocket sock, String shareFolder) {
        try (BluetoothSocket s = sock;
             DataInputStream in = new DataInputStream(new BufferedInputStream(s.getInputStream()));
             DataOutputStream out = new DataOutputStream(new BufferedOutputStream(s.getOutputStream()))) {

            String cmd = in.readUTF();
            if ("PULL_PHOTOS".equals(cmd)) {
                int maxCount = Math.max(1, Math.min(200, in.readInt()));
                File dir = new File(shareFolder);
                List<File> images = new ArrayList<>();
                File[] children = dir.listFiles();
                if (children != null) {
                    for (File f : children) {
                        if (PhotoEngine.isSupportedImage(f)) {
                            images.add(f);
                            if (images.size() >= maxCount) break;
                        }
                    }
                }
                out.writeInt(images.size());
                byte[] buf = new byte[16384];
                for (File f : images) {
                    out.writeUTF(f.getName());
                    out.writeLong(f.length());
                    try (FileInputStream fis = new FileInputStream(f)) {
                        int n;
                        while ((n = fis.read(buf)) > 0) out.write(buf, 0, n);
                    }
                    out.flush();
                }
                out.flush();
            }
        } catch (Exception ignored) {}
    }

    /**
     * Pull photos directly over Bluetooth RFCOMM from a paired Android phone/tablet running PhotoOrganizerAI.
     */
    @SuppressLint("MissingPermission")
    public JSONObject pullPhotosViaBluetooth(String address, String deviceName, int maxCount) throws Exception {
        JSONObject resp = new JSONObject();
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        if (adapter == null || !adapter.isEnabled()) {
            resp.put("ok", false);
            resp.put("message", "กรุณาเปิด Bluetooth ก่อนเชื่อมต่อ");
            return resp;
        }
        if (address == null || address.trim().isEmpty()) {
            resp.put("ok", false);
            resp.put("message", "กรุณาเลือกอุปกรณ์ Bluetooth ที่จับคู่ไว้");
            return resp;
        }
        try {
            BluetoothDevice device = adapter.getRemoteDevice(address.trim());
            try { adapter.cancelDiscovery(); } catch (SecurityException ignored) {}
            try (BluetoothSocket sock = device.createRfcommSocketToServiceRecord(APP_UUID)) {
                sock.connect();
                DataOutputStream out = new DataOutputStream(new BufferedOutputStream(sock.getOutputStream()));
                DataInputStream in = new DataInputStream(new BufferedInputStream(sock.getInputStream()));

                out.writeUTF("PULL_PHOTOS");
                out.writeInt(Math.max(1, Math.min(200, maxCount)));
                out.flush();

                int count = in.readInt();
                String safeDev = (deviceName == null || deviceName.trim().isEmpty() ? "BT_Device" : deviceName.trim())
                    .replaceAll("[\\\\/:*?\"<>|]", "_");
                File targetDir = new File(PhotoEngine.externalImportRoot(), "BT_" + safeDev);
                if (!targetDir.exists()) targetDir.mkdirs();

                int received = 0;
                byte[] buf = new byte[16384];
                for (int i = 0; i < count; i++) {
                    String fname = in.readUTF().replaceAll("[\\\\/:*?\"<>|]", "_");
                    long size = in.readLong();
                    if (size <= 0 || size > 60L * 1024 * 1024) break;
                    File dest = new File(targetDir, fname);
                    try (FileOutputStream fos = new FileOutputStream(dest)) {
                        long rem = size;
                        while (rem > 0) {
                            int n = in.read(buf, 0, (int) Math.min(buf.length, rem));
                            if (n < 0) break;
                            fos.write(buf, 0, n);
                            rem -= n;
                        }
                    }
                    received++;
                }

                resp.put("ok", true);
                resp.put("downloaded", received);
                resp.put("folder_path", targetDir.getAbsolutePath());
                resp.put("message", "ดึงรูปผ่าน Bluetooth จาก " + safeDev + " สำเร็จ " + received + " รูป");
                return resp;
            }
        } catch (SecurityException se) {
            resp.put("ok", false);
            resp.put("message", "ไม่ได้รับสิทธิ์ Bluetooth Connect กรุณาอนุญาตสิทธิ์ก่อน");
            return resp;
        } catch (IOException ioe) {
            resp.put("ok", false);
            resp.put("message", "เชื่อมต่อ Bluetooth Direct ไม่สำเร็จ (ถ้าอีกฝั่งเป็น PC/Mac/มือถือที่ไม่มีแอป PhotoOrganizerAI ให้กด 'เปิดโหมดรับไฟล์ Bluetooth' แล้วส่งรูปจากเครื่องนั้นผ่าน Bluetooth Share แทนครับ)");
            return resp;
        }
    }
}
