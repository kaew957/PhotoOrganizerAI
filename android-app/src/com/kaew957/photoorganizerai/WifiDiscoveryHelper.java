package com.kaew957.photoorganizerai;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.InetAddress;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Local Wi-Fi mDNS/NSD discovery for finding nearby phones, tablets, PCs, and Macs
 * running PhotoOrganizerAI on the same Wi-Fi network without typing IP addresses.
 */
public class WifiDiscoveryHelper {

    public static final String SERVICE_TYPE = "_photoai._tcp.";

    private final NsdManager nsdManager;
    private final String localServiceName;
    private NsdManager.RegistrationListener regListener;
    private NsdManager.DiscoveryListener discListener;
    private final Map<String, JSONObject> peers = new LinkedHashMap<>();

    public WifiDiscoveryHelper(Context context) {
        this.nsdManager = (NsdManager) context.getSystemService(Context.NSD_SERVICE);
        String model = Build.MODEL != null ? Build.MODEL.replaceAll("[^A-Za-z0-9 _-]", "") : "Android";
        this.localServiceName = "PhotoAI-" + model;
    }

    public synchronized void startAdvertising(int port) {
        if (nsdManager == null) return;
        stopAdvertising();
        try {
            NsdServiceInfo info = new NsdServiceInfo();
            info.setServiceName(localServiceName);
            info.setServiceType(SERVICE_TYPE);
            info.setPort(port);
            regListener = new NsdManager.RegistrationListener() {
                @Override public void onServiceRegistered(NsdServiceInfo si) {}
                @Override public void onRegistrationFailed(NsdServiceInfo si, int err) {}
                @Override public void onServiceUnregistered(NsdServiceInfo si) {}
                @Override public void onUnregistrationFailed(NsdServiceInfo si, int err) {}
            };
            nsdManager.registerService(info, NsdManager.PROTOCOL_DNS_SD, regListener);
        } catch (Exception ignored) {}
    }

    public synchronized void stopAdvertising() {
        if (nsdManager != null && regListener != null) {
            try { nsdManager.unregisterService(regListener); } catch (Exception ignored) {}
            regListener = null;
        }
    }

    public synchronized void startDiscovery() {
        if (nsdManager == null || discListener != null) return;
        try {
            discListener = new NsdManager.DiscoveryListener() {
                @Override public void onDiscoveryStarted(String regType) {}
                @Override public void onServiceFound(NsdServiceInfo service) {
                    if (service.getServiceName() == null || service.getServiceName().equals(localServiceName)) return;
                    try {
                        nsdManager.resolveService(service, new NsdManager.ResolveListener() {
                            @Override public void onResolveFailed(NsdServiceInfo si, int err) {}
                            @Override public void onServiceResolved(NsdServiceInfo si) {
                                InetAddress host = si.getHost();
                                if (host == null) return;
                                String url = "http://" + host.getHostAddress() + ":" + si.getPort();
                                synchronized (peers) {
                                    try {
                                        JSONObject o = new JSONObject();
                                        o.put("name", si.getServiceName());
                                        o.put("host", host.getHostAddress());
                                        o.put("port", si.getPort());
                                        o.put("url", url);
                                        peers.put(si.getServiceName(), o);
                                    } catch (Exception ignored) {}
                                }
                            }
                        });
                    } catch (Exception ignored) {}
                }
                @Override public void onServiceLost(NsdServiceInfo service) {
                    synchronized (peers) {
                        if (service.getServiceName() != null) peers.remove(service.getServiceName());
                    }
                }
                @Override public void onDiscoveryStopped(String serviceType) {}
                @Override public void onStartDiscoveryFailed(String serviceType, int err) { stopDiscovery(); }
                @Override public void onStopDiscoveryFailed(String serviceType, int err) { stopDiscovery(); }
            };
            nsdManager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discListener);
        } catch (Exception ignored) {}
    }

    public synchronized void stopDiscovery() {
        if (nsdManager != null && discListener != null) {
            try { nsdManager.stopServiceDiscovery(discListener); } catch (Exception ignored) {}
            discListener = null;
        }
    }

    public JSONArray getPeersJson() {
        JSONArray arr = new JSONArray();
        synchronized (peers) {
            for (JSONObject o : peers.values()) arr.put(o);
        }
        return arr;
    }

    public void shutdown() {
        stopAdvertising();
        stopDiscovery();
    }
}
