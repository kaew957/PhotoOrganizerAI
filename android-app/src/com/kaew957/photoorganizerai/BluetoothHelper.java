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
 * Native Bluetooth manager strictly restricted to Device Discovery, Pairing & Wi-Fi Handover:
 * 1. Listing paired devices (other Android phones, Tablets, Windows PC, Mac, etc.)
 * 2. Detecting standard OS Bluetooth/Quick Share received folders
 * 3. Lightweight Bluetooth RFCOMM Handshake (GET_WIFI_INFO) that exchanges only the local Wi-Fi
 *    HTTP endpoint URL — actual photo transfer always occurs over high-speed Wi-Fi HTTP.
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
     * Start lightweight Bluetooth RFCOMM Handshake server.
     * Bluetooth is strictly used for discovery/pairing handover (sharing Wi-Fi HTTP URL);
     * raw photo files are NEVER transferred over Bluetooth RFCOMM.
     */
    @SuppressLint("MissingPermission")
    public synchronized JSONObject toggleBtServer(boolean enable, final String wifiUrlHint) throws Exception {
        JSONObject resp = new JSONObject();
        if (!enable) {
            stopServer();
            resp.put("ok", true);
            resp.put("server_running", false);
            resp.put("message", "ปิดโหมดจับคู่ Bluetooth Handover แล้ว");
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
            final String advertisedWifiUrl = (wifiUrlHint != null) ? wifiUrlHint.trim() : "";
            String tmpName = "Android";
            try { if (adapter.getName() != null) tmpName = adapter.getName(); } catch (SecurityException ignored) {}
            final String localDevName = tmpName;

            serverThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    while (serverRunning && serverSocket != null) {
                        try {
                            final BluetoothSocket sock = serverSocket.accept();
                            new Thread(new Runnable() {
                                @Override
                                public void run() {
                                    handleIncomingBtHandshake(sock, advertisedWifiUrl, localDevName);
                                }
                            }, "PhotoAI_BT_Handshake").start();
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
            resp.put("mode", "wifi_handover");
            resp.put("message", "เปิดโหมดจับคู่ Bluetooth → ส่งต่อ Wi-Fi HTTP แล้ว (ถ่ายโอนรูปผ่าน Wi-Fi เท่านั้น)");
        } catch (SecurityException se) {
            resp.put("ok", false);
            resp.put("message", "ยังไม่ได้รับสิทธิ์ Bluetooth Connect กรุณากดอนุญาตสิทธิ์ก่อน");
        } catch (IOException ioe) {
            resp.put("ok", false);
            resp.put("message", "เปิด Bluetooth Handover ไม่สำเร็จ: " + ioe.getMessage());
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

    private void handleIncomingBtHandshake(BluetoothSocket sock, String wifiUrl, String localName) {
        try (BluetoothSocket s = sock;
             DataInputStream in = new DataInputStream(new BufferedInputStream(s.getInputStream()));
             DataOutputStream out = new DataOutputStream(new BufferedOutputStream(s.getOutputStream()))) {

            String cmd = in.readUTF();
            if ("GET_WIFI_INFO".equals(cmd)) {
                JSONObject info = new JSONObject();
                info.put("protocol", "photoai-wifi-handover-v1");
                info.put("device_name", localName);
                info.put("wifi_url", wifiUrl);
                info.put("transfer_transport", "wifi_http");
                out.writeUTF(info.toString());
                out.flush();
            } else {
                // Explicitly reject legacy raw BT photo streaming for security & stability
                JSONObject err = new JSONObject();
                err.put("ok", false);
                err.put("error", "Bluetooth is restricted to discovery/handshake; use Wi-Fi HTTP for photo transfer.");
                out.writeUTF(err.toString());
                out.flush();
            }
        } catch (Exception ignored) {}
    }

    /**
     * Perform Bluetooth Discovery/Handshake ONLY to obtain the peer's Wi-Fi HTTP URL,
     * then hand off all photo browsing/transfer to local Wi-Fi HTTP (20-50x faster).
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

                out.writeUTF("GET_WIFI_INFO");
                out.flush();

                String raw = in.readUTF();
                JSONObject info = new JSONObject(raw);
                String wifiUrl = info.optString("wifi_url", "").trim();
                String peerName = info.optString("device_name", deviceName != null ? deviceName : "Peer");

                resp.put("ok", !wifiUrl.isEmpty());
                resp.put("mode", "wifi_handover");
                resp.put("wifi_url", wifiUrl);
                resp.put("peer_name", peerName);
                resp.put("message", !wifiUrl.isEmpty()
                    ? ("จับคู่ผ่าน Bluetooth กับ " + peerName + " สำเร็จ! เชื่อมต่อ Wi-Fi HTTP ที่ " + wifiUrl + " เพื่อถ่ายโอนรูปความเร็วสูง")
                    : ("พบอุปกรณ์ " + peerName + " แล้ว แต่ยังไม่ได้เปิดโหมด Wi-Fi Sharing (กรุณาเปิดสวิตช์ Wi-Fi บนเครื่องปลายทาง)"));
                return resp;
            }
        } catch (SecurityException se) {
            resp.put("ok", false);
            resp.put("message", "ไม่ได้รับสิทธิ์ Bluetooth Connect กรุณาอนุญาตสิทธิ์ก่อน");
            return resp;
        } catch (IOException ioe) {
            resp.put("ok", false);
            resp.put("message", "จับคู่ Bluetooth Handover ไม่สำเร็จ — กรุณาเปิดสวิตช์ Bluetooth Handover และเชื่อมต่อ Wi-Fi วงเดียวกัน (หรือสแกน QR Code ด้านบน)");
            return resp;
        }
    }
}
