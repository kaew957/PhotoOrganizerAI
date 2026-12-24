"""Interactive Multilingual Visual User Guide, SVG Diagrams, and AI/Offline Help Search."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Optional

SUPPORTED_GUIDE_LANGS: tuple[str, ...] = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")

from core.i18n import load_guide_locale as _load_guide_locale

def _load_all_guide_locales() -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    ui_map: dict[str, dict[str, Any]] = {}
    sec_map: dict[str, list[dict[str, Any]]] = {}
    for _lc in SUPPORTED_GUIDE_LANGS:
        _data = _load_guide_locale(_lc)
        ui_map[_lc] = dict(_data.get("ui") or {})
        sec_map[_lc] = list(_data.get("sections") or [])
    return ui_map, sec_map

GUIDE_UI_STRINGS, GUIDE_SECTIONS_I18N = _load_all_guide_locales()


def _svg_diagram_scan_modes() -> str:
    return (
        '<svg viewBox="0 0 640 164" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Folder and Scan Modes Diagram">'
        '<defs>'
        '<linearGradient id="gScanBg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#0f172a"/><stop offset="100%" stop-color="#1e293b"/>'
        '</linearGradient>'
        '</defs>'
        '<rect x="2" y="2" width="636" height="160" rx="14" fill="url(#gScanBg)" stroke="#334155" stroke-width="1.5"/>'
        # Box 1: Source Folder
        '<rect x="18" y="24" width="150" height="116" rx="12" fill="#172554" stroke="#3b82f6" stroke-width="1.5"/>'
        '<text x="93" y="54" text-anchor="middle" font-size="22">📁</text>'
        '<text x="93" y="78" text-anchor="middle" fill="#e0f2fe" font-size="12" font-weight="700">1. Source Folder</text>'
        '<text x="93" y="96" text-anchor="middle" fill="#93c5fd" font-size="10">DCIM / USB / Cloud</text>'
        '<text x="93" y="114" text-anchor="middle" fill="#86efac" font-size="9.5">Image-Only Filter</text>'
        '<text x="93" y="128" text-anchor="middle" fill="#94a3b8" font-size="9">(Skips Videos)</text>'
        # Arrow 1
        '<path d="M174 82 L202 82 M196 76 L204 82 L196 88" stroke="#60a5fa" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
        # Box 2: 3 Modes
        '<rect x="210" y="16" width="218" height="132" rx="12" fill="#0b1220" stroke="#475569" stroke-width="1.4"/>'
        '<text x="319" y="36" text-anchor="middle" fill="#f8fafc" font-size="11.5" font-weight="700">2. Choose Scan Mode</text>'
        '<rect x="222" y="45" width="194" height="28" rx="7" fill="#14532d" stroke="#22c55e" stroke-width="1.2"/>'
        '<text x="319" y="63" text-anchor="middle" fill="#dcfce7" font-size="10.5" font-weight="700">⚡ In-Place (Zero Copy • Safe)</text>'
        '<rect x="222" y="79" width="194" height="28" rx="7" fill="#1e3a8a" stroke="#60a5fa" stroke-width="1.2"/>'
        '<text x="319" y="97" text-anchor="middle" fill="#dbeafe" font-size="10.5" font-weight="700">📋 Copy (Keep Originals)</text>'
        '<rect x="222" y="113" width="194" height="28" rx="7" fill="#451a03" stroke="#f59e0b" stroke-width="1.2"/>'
        '<text x="319" y="131" text-anchor="middle" fill="#fef3c7" font-size="10.5" font-weight="700">📦 Move (Organize Folders)</text>'
        # Arrow 2
        '<path d="M434 82 L462 82 M456 76 L464 82 L456 88" stroke="#22c55e" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
        # Box 3: Pause/Resume SQLite Cache
        '<rect x="470" y="24" width="152" height="116" rx="12" fill="#064e3b" stroke="#10b981" stroke-width="1.5"/>'
        '<text x="546" y="54" text-anchor="middle" font-size="22">▶️</text>'
        '<text x="546" y="78" text-anchor="middle" fill="#ecfdf5" font-size="12" font-weight="700">3. Live AI Scan</text>'
        '<text x="546" y="96" text-anchor="middle" fill="#a7f3d0" font-size="10">Pause / Resume</text>'
        '<text x="546" y="113" text-anchor="middle" fill="#6ee7b7" font-size="9.5">SQLite Cache</text>'
        '<text x="546" y="128" text-anchor="middle" fill="#d1fae5" font-size="9">Auto-Saved Progress</text>'
        '</svg>'
    )


def _svg_diagram_ai_settings() -> str:
    return (
        '<svg viewBox="0 0 640 168" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="AI Detection and Bokeh Protection Diagram">'
        '<rect x="2" y="2" width="636" height="164" rx="14" fill="#0f172a" stroke="#334155" stroke-width="1.5"/>'
        # Task 1: Blur + Eyes + Bokeh
        '<rect x="16" y="18" width="194" height="132" rx="12" fill="#2e1065" stroke="#a855f7" stroke-width="1.5"/>'
        '<text x="113" y="42" text-anchor="middle" fill="#f3e8ff" font-size="11.5" font-weight="700">🎯 Task 1: Blur &amp; Eyes</text>'
        '<circle cx="64" cy="84" r="24" fill="#4c1d95" stroke="#c084fc" stroke-width="1.2" stroke-dasharray="3 2"/>'
        '<circle cx="64" cy="84" r="12" fill="#22c55e" stroke="#dcfce7" stroke-width="1.6"/>'
        '<text x="64" y="88" text-anchor="middle" fill="#052e16" font-size="10" font-weight="800">OK</text>'
        '<text x="144" y="75" text-anchor="middle" fill="#e9d5ff" font-size="10" font-weight="700">Bokeh Safe</text>'
        '<text x="144" y="90" text-anchor="middle" fill="#cbd5e1" font-size="9">Sharp Subject</text>'
        '<text x="144" y="103" text-anchor="middle" fill="#cbd5e1" font-size="9">+ Soft BG = Keep</text>'
        '<text x="113" y="134" text-anchor="middle" fill="#fde68a" font-size="9.5">🎚 Blur Slider • 😌 Closed Eyes</text>'
        # Task 2: Duplicates
        '<rect x="223" y="18" width="194" height="132" rx="12" fill="#172554" stroke="#3b82f6" stroke-width="1.5"/>'
        '<text x="320" y="42" text-anchor="middle" fill="#dbeafe" font-size="11.5" font-weight="700">♊ Task 2: Duplicates</text>'
        '<rect x="252" y="60" width="44" height="44" rx="8" fill="#1d4ed8" stroke="#93c5fd" stroke-width="1.4"/>'
        '<rect x="276" y="70" width="44" height="44" rx="8" fill="#2563eb" stroke="#bfdbfe" stroke-width="1.4"/>'
        '<text x="298" y="96" text-anchor="middle" fill="#fff" font-size="12" font-weight="800">==</text>'
        '<text x="362" y="80" text-anchor="middle" fill="#93c5fd" font-size="10" font-weight="700">Exact + Near</text>'
        '<text x="362" y="95" text-anchor="middle" fill="#cbd5e1" font-size="9">dHash / pHash</text>'
        '<text x="320" y="134" text-anchor="middle" fill="#bfdbfe" font-size="9.5">Keeps Sharpest High-Res Copy</text>'
        # Task 3: Burst Sets & Best Pick
        '<rect x="430" y="18" width="194" height="132" rx="12" fill="#064e3b" stroke="#10b981" stroke-width="1.5"/>'
        '<text x="527" y="42" text-anchor="middle" fill="#d1fae5" font-size="11.5" font-weight="700">⭐ Task 3: Burst Sets</text>'
        '<rect x="454" y="64" width="38" height="42" rx="6" fill="#065f46" stroke="#34d399"/>'
        '<rect x="502" y="58" width="48" height="52" rx="8" fill="#15803d" stroke="#fde047" stroke-width="2"/>'
        '<text x="526" y="89" text-anchor="middle" fill="#fef08a" font-size="16">⭐</text>'
        '<rect x="560" y="64" width="38" height="42" rx="6" fill="#065f46" stroke="#34d399"/>'
        '<text x="527" y="134" text-anchor="middle" fill="#a7f3d0" font-size="9.5">Hybrid MUSIQ + MediaPipe Best Pick</text>'
        '</svg>'
    )


def _svg_diagram_gallery_trash() -> str:
    return (
        '<svg viewBox="0 0 640 164" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Gallery Review and 30-Day Trash Diagram">'
        '<rect x="2" y="2" width="636" height="160" rx="14" fill="#0f172a" stroke="#334155" stroke-width="1.5"/>'
        # Gallery Categories
        '<rect x="16" y="18" width="204" height="128" rx="12" fill="#1e293b" stroke="#64748b" stroke-width="1.4"/>'
        '<text x="118" y="39" text-anchor="middle" fill="#f8fafc" font-size="11.5" font-weight="700">🖼 Gallery Categories</text>'
        '<rect x="28" y="49" width="84" height="22" rx="6" fill="#7f1d1d"/><text x="70" y="64" text-anchor="middle" fill="#fecaca" font-size="9.5">😵 Blurry</text>'
        '<rect x="122" y="49" width="86" height="22" rx="6" fill="#78350f"/><text x="165" y="64" text-anchor="middle" fill="#fde68a" font-size="9.5">♊ Duplicates</text>'
        '<rect x="28" y="79" width="84" height="22" rx="6" fill="#1e3a8a"/><text x="70" y="94" text-anchor="middle" fill="#bfdbfe" font-size="9.5">🎞 Sets</text>'
        '<rect x="122" y="79" width="86" height="22" rx="6" fill="#14532d"/><text x="165" y="94" text-anchor="middle" fill="#bbf7d0" font-size="9.5">⭐ Best Picks</text>'
        '<text x="118" y="128" text-anchor="middle" fill="#94a3b8" font-size="9.5">Zoom: ← / → / Space / ☑ Check</text>'
        # Arrow 1
        '<path d="M226 82 L254 82 M248 76 L256 82 L248 88" stroke="#f59e0b" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
        # 30-Day Safe Trash
        '<rect x="262" y="18" width="186" height="128" rx="12" fill="#451a03" stroke="#f59e0b" stroke-width="1.5"/>'
        '<text x="355" y="44" text-anchor="middle" font-size="20">🗑</text>'
        '<text x="355" y="68" text-anchor="middle" fill="#fef3c7" font-size="12" font-weight="700">30-Day Safe Trash</text>'
        '<text x="355" y="88" text-anchor="middle" fill="#fde68a" font-size="10">♻️ 1-Click Restore</text>'
        '<text x="355" y="106" text-anchor="middle" fill="#fcd34d" font-size="9.5">Auto-Purge After 30 Days</text>'
        '<text x="355" y="126" text-anchor="middle" fill="#fed7aa" font-size="9">Syncs Cloud Trash Safely</text>'
        # Arrow 2
        '<path d="M454 82 L480 82 M474 76 L482 82 L474 88" stroke="#ef4444" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
        # Permanent / iOS / History
        '<rect x="488" y="18" width="136" height="128" rx="12" fill="#1f2937" stroke="#ef4444" stroke-width="1.4"/>'
        '<text x="556" y="46" text-anchor="middle" fill="#fecaca" font-size="11" font-weight="700">❌ Permanent</text>'
        '<text x="556" y="64" text-anchor="middle" fill="#fca5a5" font-size="9.5">Free Disk Space</text>'
        '<line x1="504" y1="80" x2="608" y2="80" stroke="#374151"/>'
        '<text x="556" y="100" text-anchor="middle" fill="#93c5fd" font-size="10.5" font-weight="700">🍎 iOS Shortcut</text>'
        '<text x="556" y="116" text-anchor="middle" fill="#cbd5e1" font-size="9">Delete from iPhone</text>'
        '<text x="556" y="131" text-anchor="middle" fill="#cbd5e1" font-size="9">🕘 Scan History</text>'
        '</svg>'
    )


def _svg_diagram_connect_cloud() -> str:
    return (
        '<svg viewBox="0 0 640 176" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Multi-Device and Cloud Connect Hub Diagram">'
        '<rect x="2" y="2" width="636" height="172" rx="14" fill="#0f172a" stroke="#334155" stroke-width="1.5"/>'
        # Left column: iPhone/iPad & USB/SSD
        '<rect x="18" y="18" width="176" height="62" rx="11" fill="#172554" stroke="#60a5fa" stroke-width="1.4"/>'
        '<text x="106" y="42" text-anchor="middle" fill="#e0f2fe" font-size="11" font-weight="700">📱 iPhone / iPad</text>'
        '<text x="106" y="60" text-anchor="middle" fill="#93c5fd" font-size="9.5">PhotoAI Send • QR / PIN</text>'
        '<rect x="18" y="96" width="176" height="62" rx="11" fill="#064e3b" stroke="#34d399" stroke-width="1.4"/>'
        '<text x="106" y="120" text-anchor="middle" fill="#ecfdf5" font-size="11" font-weight="700">🔌 USB / SSD / SD</text>'
        '<text x="106" y="138" text-anchor="middle" fill="#a7f3d0" font-size="9.5">Direct OTG / Drive Picker</text>'
        # Center Hub
        '<rect x="242" y="42" width="156" height="92" rx="16" fill="#1e1b4b" stroke="#818cf8" stroke-width="2"/>'
        '<text x="320" y="75" text-anchor="middle" font-size="22">📸</text>'
        '<text x="320" y="98" text-anchor="middle" fill="#eef2ff" font-size="11.5" font-weight="800">PhotoOrganizerAI</text>'
        '<text x="320" y="116" text-anchor="middle" fill="#c7d2fe" font-size="9.5">Connect Hub (Image-Only)</text>'
        # Connector lines left -> center
        '<path d="M196 49 L240 74 M196 127 L240 102" stroke="#60a5fa" stroke-width="2" fill="none"/>'
        # Connector lines right -> center
        '<path d="M444 49 L400 74 M444 127 L400 102" stroke="#34d399" stroke-width="2" fill="none"/>'
        # Right column: Wi-Fi/BT/WebDAV & Cloud Storage
        '<rect x="446" y="18" width="176" height="62" rx="11" fill="#3b0764" stroke="#c084fc" stroke-width="1.4"/>'
        '<text x="534" y="42" text-anchor="middle" fill="#f3e8ff" font-size="11" font-weight="700">📡 Wi-Fi • BT • WebDAV</text>'
        '<text x="534" y="60" text-anchor="middle" fill="#d8b4fe" font-size="9.5">LAN 6-Digit PIN • PC/Mac/NAS</text>'
        '<rect x="446" y="96" width="176" height="62" rx="11" fill="#1e293b" stroke="#fbbf24" stroke-width="1.4"/>'
        '<text x="534" y="120" text-anchor="middle" fill="#fef3c7" font-size="11" font-weight="700">☁️ Cloud Storage</text>'
        '<text x="534" y="138" text-anchor="middle" fill="#fde68a" font-size="9">Drive • OneDrive • Google Photos</text>'
        '</svg>'
    )


SECTION_DIAGRAMS: dict[str, str] = {
    "scan_modes": _svg_diagram_scan_modes(),
    "ai_settings": _svg_diagram_ai_settings(),
    "gallery_trash": _svg_diagram_gallery_trash(),
    "connect_cloud": _svg_diagram_connect_cloud(),
}

SECTION_META: dict[str, dict[str, Any]] = {
    "scan_modes": {
        "order": 1,
        "icon": "✨",
        "target_view": "scan",
        "target_element": "inputDir",
    },
    "ai_settings": {
        "order": 2,
        "icon": "🤖",
        "target_view": "scan",
        "target_element": "blurRange",
    },
    "gallery_trash": {
        "order": 3,
        "icon": "🖼",
        "target_view": "gallery",
        "target_element": "galCats",
        "secondary_view": "trash",
        "secondary_element": "trashList",
    },
    "connect_cloud": {
        "order": 4,
        "icon": "🔗",
        "target_view": "connect",
        "target_element": "cloudStorageCard",
    },
}


# Cross-Language Thai <-> English Synonym Dictionary for instant & backend guide search
GUIDE_SYNONYMS: dict[str, list[str]] = {
    "ลบรูปถาวร": ["permanently delete", "empty trash", "permanent delete", "delete permanently", "trash", "ถังขยะ", "ลบถาวร", "ล้างถังขยะ"],
    "ลบถาวร": ["permanently delete", "empty trash", "permanent delete", "delete permanently", "trash", "ถังขยะ", "ลบรูปถาวร", "ล้างถังขยะ"],
    "ลบออกถาวร": ["permanently delete", "empty trash", "permanent delete", "trash", "ถังขยะ", "ลบรูปถาวร"],
    "ลบจริง": ["permanently delete", "empty trash", "delete permanently", "trash", "ลบรูปถาวร"],
    "ล้างถังขยะ": ["empty trash", "permanently delete", "trash", "30-day trash", "ลบถาวร", "ลบรูปถาวร"],
    "ถังขยะ": ["trash", "30-day trash", "empty trash", "restore", "permanently delete"],
    "กู้คืน": ["restore", "recover", "undo", "trash", "30-day trash", "กู้รูป"],
    "กู้รูป": ["restore", "recover", "undo", "trash", "30-day trash", "กู้คืน"],
    "ลบผิด": ["restore", "undo", "recover", "trash", "กู้คืน"],
    "เบลอ": ["blur", "blurry", "soft blur", "motion blur", "bokeh", "closed eyes", "strictness"],
    "ภาพเบลอ": ["blur", "blurry", "closed eyes", "bokeh", "portrait"],
    "ไม่ชัด": ["blur", "blurry", "out of focus", "sharpness"],
    "หลับตา": ["closed eyes", "blur", "blurry", "portrait", "mediapipe"],
    "หน้าชัดหลังเบลอ": ["bokeh", "portrait", "blur", "depth of field"],
    "ซ้ำ": ["duplicate", "duplicates", "exact duplicate", "near duplicate", "burst"],
    "ภาพซ้ำ": ["duplicate", "duplicates", "burst", "best pick"],
    "รูปซ้ำ": ["duplicate", "duplicates", "burst", "best pick"],
    "ช็อตต่อเนื่อง": ["burst", "burst sets", "review sets", "best pick", "star"],
    "ถ่ายรัว": ["burst", "burst sets", "review sets", "best pick"],
    "รูปดีที่สุด": ["best pick", "best picks", "star", "musiq", "burst"],
    "คลาวด์": ["cloud", "cloud storage", "google drive", "onedrive", "icloud drive", "dropbox", "pcloud", "box", "rclone"],
    "ไดรฟ์": ["google drive", "gdrive", "onedrive", "icloud drive", "cloud", "rclone"],
    "กูเกิลไดรฟ์": ["google drive", "gdrive", "cloud", "rclone", "oauth"],
    "วันไดรฟ์": ["onedrive", "cloud", "rclone"],
    "ดรอปบ็อกซ์": ["dropbox", "cloud", "rclone"],
    "ไอคลาวด์": ["icloud", "icloud drive", "cloud", "rclone"],
    "กูเกิลโฟโต้": ["google photos", "takeout", "picker"],
    "กูเกิล โฟโต้": ["google photos", "takeout", "picker"],
    "ไอโฟน": ["iphone", "ipad", "ios", "apple photos", "photoai send", "shortcuts"],
    "ไอแพด": ["ipad", "iphone", "ios", "photoai send", "shortcuts"],
    "ทางลัด": ["shortcut", "shortcuts", "photoai send", "iphone"],
    "แฟลชไดรฟ์": ["usb", "ssd", "otg", "external", "sd card"],
    "ฮาร์ดดิสก์": ["ssd", "usb", "external", "drive"],
    "ไวไฟ": ["wifi", "wi-fi", "lan", "pin", "qr"],
    "บลูทูธ": ["bluetooth", "bt", "direct"],
    "สแกน": ["scan", "in-place", "copy", "move", "folder", "resume"],
    "รูปหาย": ["will scan delete", "safe", "originals", "in-place", "copy", "lose photos"],
    "หายไหม": ["will scan delete", "safe", "originals", "in-place", "copy"],
    "ปลอดภัย": ["safe", "in-place", "30-day trash", "originals"],
    "แกลเลอรี": ["gallery", "review", "lightbox", "zoom", "category"],
    "ประวัติ": ["history", "sessions", "resume", "cache"],
    "หยุดชั่วคราว": ["pause", "resume", "cache"],
    "ทำต่อ": ["resume", "pause", "cache"],
    "พิมพ์คู่มือ": ["pdf", "print", "save pdf"],
    "บันทึก pdf": ["pdf", "print", "save pdf"],
    "วิดีโอ": ["video", "skip video", "image-only", "recursive"],
    "permanently delete": ["ลบรูปถาวร", "ลบถาวร", "ล้างถังขยะ", "empty trash", "trash", "permanent delete"],
    "permanent delete": ["ลบรูปถาวร", "ลบถาวร", "ล้างถังขยะ", "empty trash", "permanently delete"],
    "empty trash": ["ล้างถังขยะ", "ลบรูปถาวร", "ลบถาวร", "permanently delete", "trash"],
    "restore": ["กู้คืน", "กู้รูป", "ลบผิด", "recover", "undo", "trash"],
    "blurry": ["เบลอ", "ภาพเบลอ", "หลับตา", "blur", "bokeh"],
    "blur": ["เบลอ", "ภาพเบลอ", "หน้าชัดหลังเบลอ", "blurry", "bokeh"],
    "duplicate": ["ซ้ำ", "ภาพซ้ำ", "รูปซ้ำ", "duplicates", "burst"],
    "duplicates": ["ซ้ำ", "ภาพซ้ำ", "รูปซ้ำ", "duplicate", "burst"],
    "cloud": ["คลาวด์", "ไดรฟ์", "google drive", "rclone", "onedrive", "dropbox"],
    "google drive": ["คลาวด์", "ไดรฟ์", "กูเกิลไดรฟ์", "cloud", "rclone", "gdrive"],
}

# Multilingual Smart Intent & Synonym Knowledge Base for fast offline AI Help Search
GUIDE_INTENTS: list[dict[str, Any]] = [
    {
        "id": "iphone_delete",
        "section_id": "connect_cloud",
        "target_view": "connect",
        "target_element": "btnInstallSendShortcut",
        "secondary_view": "gallery",
        "keywords": [
            "iphone", "ipad", "ios", "apple photos", "photoai send", "shortcut", "shortcuts", "icloud shortcut",
            "ลบรูป iphone", "ลบ iphone", "ไอโฟน", "ไอแพด", "ทางลัด", "ส่งรูป iphone",
            "删除 iphone", "苹果", "捷径", "iPhone 削除", "ショートカット", "iPhone 삭제", "단축어",
            "borrar fotos iphone", "supprimer photos iphone", "iphone fotos löschen",
        ],
        "answers": {
            "th": "วิธีนำเข้าและลบรูปบน iPhone/iPad: (1) ไปที่แท็บ 'เชื่อมต่อ (Connect)' → เปิด Wi-Fi/LAN เพื่อรับ PIN 6 หลัก แล้วใช้ทางลัด 'PhotoAI Send' ส่งรูปเข้ามาสแกน (2) เมื่อคัดแยกเสร็จในแท็บ 'แกลเลอรี (Gallery)' ให้ติ๊กเลือกรูปที่ไม่ต้องการแล้วกดปุ่ม '🍎 ลบออกจากคลัง iPhone (Shortcuts)' เพื่อลบไฟล์ต้นฉบับใน Apple Photos ได้อย่างปลอดภัย",
            "en": "To scan and delete iPhone/iPad photos: (1) Open the 'Connect' tab, enable Wi-Fi/LAN for your 6-digit PIN, and import photos using the 'PhotoAI Send' iOS Shortcut. (2) After scanning, select unwanted photos in 'Gallery' and tap '🍎 Delete from iPhone Library (Shortcuts)' to remove originals in Apple Photos.",
            "zh": "在 iPhone/iPad 上扫描并删除照片：(1) 打开「连接」页开启局域网分享，使用 PhotoAI Send 快捷指令导入照片；(2) 扫描后在「图库」勾选不需要的照片，点击「🍎 从 iPhone 图库删除」即可同步清理 Apple 照片原图。",
            "ja": "iPhone/iPadの写真を整理・削除するには：(1)「接続」タブでWi-Fi/LAN共有をオンにし、PhotoAI Sendショートカットで写真を取り込みます。(2) スキャン後「ギャラリー」で不要な写真を選び「🍎 iPhoneライブラリから削除」を押してApple写真から削除します。",
            "ko": "iPhone/iPad 사진 스캔 및 삭제 방법: (1) '연결' 탭에서 Wi-Fi/LAN 공유를 켜고 PhotoAI Send 단축어로 사진을 가져옵니다. (2) 스캔 후 '갤러리'에서 불필요한 사진을 선택해 '🍎 iPhone 보관함에서 삭제'를 누르세요.",
            "es": "Para escanear y borrar fotos de iPhone/iPad: (1) En 'Conectar', activa Wi-Fi/LAN y envía fotos con el atajo 'PhotoAI Send'. (2) En 'Galería', selecciona las fotos no deseadas y pulsa '🍎 Eliminar de la fototeca del iPhone'.",
            "fr": "Pour analyser et supprimer des photos iPhone/iPad : (1) Dans « Connecter », activez le partage Wi-Fi/LAN et envoyez les photos avec « PhotoAI Send ». (2) Dans « Galerie », sélectionnez les photos puis cliquez sur « 🍎 Supprimer de la photothèque iPhone ».",
            "de": "So scannen und löschen Sie iPhone/iPad-Fotos: (1) Aktivieren Sie im Tab „Verbinden“ WLAN/LAN und senden Sie Fotos über den Kurzbefehl „PhotoAI Send“. (2) Wählen Sie danach in der „Galerie“ unerwünschte Fotos aus und tippen Sie auf „🍎 Aus iPhone-Mediathek löschen“.",
        },
    },
    {
        "id": "cloud_connect",
        "section_id": "connect_cloud",
        "target_view": "connect",
        "target_element": "cloudStorageCard",
        "keywords": [
            "google drive", "gdrive", "onedrive", "icloud drive", "dropbox", "pcloud", "box", "rclone", "cloud", "oauth",
            "เชื่อม google drive", "เชื่อมต่อคลาวด์", "คลาวด์", "ไดรฟ์", "วันไดรฟ์", "ดรอปบ็อกซ์",
            "连接 google drive", "云盘", "云存储", "Google Drive 接続", "クラウド", "Google Drive 연결", "클라우드",
            "conectar google drive", "nube", "connecter google drive", "google drive verbinden",
        ],
        "answers": {
            "th": "วิธีเชื่อม Google Drive / OneDrive / iCloud Drive / Dropbox / pCloud / Box: ไปที่แท็บ 'เชื่อมต่อ (Connect)' → การ์ด '☁️ เชื่อมต่อ Cloud Storage' → กดติดตั้ง rclone อัตโนมัติ (ถ้ายังไม่มี) → เลือกผู้ให้บริการและกดเชื่อมต่อผ่าน OAuth จากนั้นกด '🔍 สแกนทุกโฟลเดอร์รูปภาพบนคลาวด์นี้' ระบบจะข้ามวิดีโอและซิงก์ย้ายลงถังขยะ/ลบบนคลาวด์ให้ทันที",
            "en": "To connect Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud, or Box: Open the 'Connect' tab → '☁️ Cloud Storage' card → click auto-install rclone (if needed) → select your provider and authenticate via OAuth/Credentials → click '🔍 Scan all image folders on this cloud'. Trash and delete actions sync back to your cloud automatically.",
            "zh": "连接 Google Drive / OneDrive / iCloud Drive / Dropbox / pCloud / Box：进入「连接」页 → 「☁️ 云存储」卡片 → 一键安装 rclone → 选择服务商并通过 OAuth 登录 → 点击扫描云盘图片，移入回收站或删除操作会同步到云端。",
            "ja": "Google Drive・OneDrive・iCloud Drive・Dropbox・pCloud・Boxの接続：「接続」タブの「☁️ クラウドストレージ」カードでrcloneを自動インストールし、プロバイダーを選んでOAuth認証後にスキャンします。ゴミ箱移動や削除もクラウドに同期されます。",
            "ko": "Google Drive / OneDrive / iCloud Drive / Dropbox / pCloud / Box 연결: '연결' 탭의 '☁️ Cloud Storage' 카드에서 rclone을 자동 설치하고 제공업체를 선택해 OAuth 연결 후 스캔하세요. 휴지통 이동과 삭제도 클라우드에 동기화됩니다.",
            "es": "Para conectar Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud o Box: ve a 'Conectar' → tarjeta '☁️ Cloud Storage' → instala rclone en 1 clic → elige tu proveedor e inicia sesión con OAuth → escanea las imágenes (la papelera y borrado se sincronizan en la nube).",
            "fr": "Pour connecter Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud ou Box : ouvrez « Connecter » → carte « ☁️ Cloud Storage » → installez rclone en 1 clic → connectez votre compte OAuth → lancez l'analyse. La corbeille et la suppression sont synchronisées dans le cloud.",
            "de": "Google Drive, OneDrive, iCloud Drive, Dropbox, pCloud oder Box verbinden: Öffnen Sie „Verbinden“ → „☁️ Cloud Storage“ → rclone per 1 Klick installieren → Anbieter wählen & per OAuth anmelden → Ordner scannen. Papierkorb und Löschen werden synchronisiert.",
        },
    },
    {
        "id": "google_photos",
        "section_id": "connect_cloud",
        "target_view": "connect",
        "target_element": "cloudProviderSelect",
        "keywords": [
            "google photos", "takeout", "picker", "กูเกิลโฟโต้", "กูเกิล โฟโต้", "google photo",
            "ลบรูป google photos", "takeout.google.com", "photos.google.com",
            "谷歌相册", "グーグルフォト", "구글 포토", "fotos de google",
        ],
        "answers": {
            "th": "วิธีใช้ร่วมกับ Google Photos (โหมด Picker / Takeout): ไปที่แท็บ 'เชื่อมต่อ' → เลือก '🖼️ Google Photos' ในช่องผู้ให้บริการคลาวด์ จะมี 2 ช่องทางคือ (1) เลือกรูปด่วนผ่าน Google Photos Web/Picker แล้วนำเข้ามาสแกนทันที หรือ (2) ดาวน์โหลดทั้งคลังจาก Google Takeout แล้วเลือกโฟลเดอร์มาสแกนแบบ Recursive Image-Only (หมายเหตุ: Google ไม่อนุญาตให้แอปภายนอกลบไฟล์ใน Google Photos โดยตรง ต้องกดลบในแอป Google Photos เอง)",
            "en": "To use Google Photos (Picker / Takeout mode): In the 'Connect' tab, pick '🖼️ Google Photos' under Cloud Storage. Choose either (1) Quick Picker / Web import or (2) Full-library scan from a downloaded Google Takeout folder in Recursive Image-Only mode. Note: Google blocks third-party direct deletion, so delete originals directly inside the Google Photos app.",
            "zh": "使用 Google Photos（Picker / Takeout 模式）：在「连接」页的云服务商中选择「🖼️ Google Photos」，支持 (1) 通过 Google Photos 网页/选择器快速导入，或 (2) 选择 Google Takeout 下载目录进行全库纯图片递归扫描（注意：需在 Google Photos 应用中手动删除云端原图）。",
            "ja": "Google Photos（Picker / Takeoutモード）の使い方：「接続」タブのクラウド選択で「🖼️ Google Photos」を選び、(1) Web/Pickerから素早く写真を取り込むか、(2) Google Takeoutフォルダを画像のみ再帰スキャンします（※クラウド上の削除はGoogle Photosアプリ内で行ってください）。",
            "ko": "Google Photos(Picker / Takeout 모드) 사용법: '연결' 탭의 클라우드 제공업체에서 '🖼️ Google Photos'를 선택하세요. (1) 웹/피커로 빠르게 사진을 가져오거나 (2) Google Takeout 폴더를 이미지 전용 재귀 스캔할 수 있습니다. (Google 정책상 원본 삭제는 Google Photos 앱에서 직접 진행해야 합니다.)",
            "es": "Para usar Google Photos (Modo Picker / Takeout): en 'Conectar', selecciona '🖼️ Google Photos'. Puedes (1) importar fotos rápidas desde Google Photos Web/Picker o (2) escanear tu carpeta de Google Takeout en modo Recursive Image-Only. Nota: la eliminación debe hacerse en la app de Google Photos.",
            "fr": "Pour utiliser Google Photos (Mode Picker / Takeout) : dans « Connecter », choisissez « 🖼️ Google Photos ». Utilisez (1) l'import rapide Google Photos Web/Picker ou (2) l'analyse d'un dossier Google Takeout en mode Images uniquement. Note : supprimez les originaux directement dans l'application Google Photos.",
            "de": "Google Photos (Picker- / Takeout-Modus): Wählen Sie im Tab „Verbinden“ unter Cloud Storage „🖼️ Google Photos“. Nutzen Sie (1) schnellen Import über Google Photos Web/Picker oder (2) den rekursiven Nur-Bilder-Scan eines Google-Takeout-Ordners. Hinweis: Das Löschen erfolgt direkt in der Google-Photos-App.",
        },
    },
    {
        "id": "scan_safety",
        "section_id": "scan_modes",
        "target_view": "scan",
        "target_element": "inputDir",
        "keywords": [
            "หายไหม", "รูปหาย", "สแกนแล้วรูปหายไหม", "ปลอดภัย", "ลบอัตโนมัติ", "in-place", "copy", "move",
            "will scan delete", "delete my photos", "safe", "originals", "lose photos", "in place",
            "会删原图吗", "安全", "照片会丢失吗", "写真は消える", "消えますか", "사진이 삭제", "안전",
            "se borran", "efface-t-il", "löscht der scan", "original",
        ],
        "answers": {
            "th": "สแกนแล้วรูปไม่หายแน่นอนครับ! ในโหมด 'In-Place (แนะนำ)' และ 'Copy' แอปจะวิเคราะห์และจัดหมวดหมู่เพื่อแสดงในหน้า Gallery เท่านั้น โดยไม่ลบหรือแก้ไขไฟล์ต้นฉบับของคุณจนกว่าคุณจะตรวจดูและกดยืนยันย้ายลงถังขยะ 30 วันด้วยตัวเอง",
            "en": "No — scanning never deletes your photos! In 'In-Place (Recommended)' and 'Copy' modes, PhotoOrganizerAI only analyzes and previews categories in Gallery. Original files stay 100% untouched until you explicitly review and confirm moving them to 30-Day Trash.",
            "zh": "放心，扫描绝不会导致照片丢失！在「原地扫描 (In-Place)」和「复制 (Copy)」模式下，程序仅分析并在图库展示分类结果，在您手动确认移入 30 天回收站之前绝不会改动或删除任何原图。",
            "ja": "いいえ、スキャンだけで写真が消えることはありません！「In-Place（推奨）」および「Copy」モードでは解析と分類表示のみを行い、ご自身で30日間ゴミ箱への移動を確定するまで元ファイルは一切削除されません。",
            "ko": "아니요, 스캔만으로는 사진이 절대 사라지지 않습니다! 'In-Place(권장)' 및 'Copy' 모드에서는 분석 결과만 갤러리에 보여주며, 사용자가 직접 확인하고 30일 휴지통으로 옮기기 전까지 원본은 100% 안전하게 유지됩니다.",
            "es": "¡No! Escanear nunca borra tus fotos. En los modos 'In-Place' y 'Copy', la app solo analiza y clasifica en la Galería; tus originales permanecen 100 % intactos hasta que confirmes enviarlos a la Papelera de 30 días.",
            "fr": "Non ! L'analyse ne supprime jamais vos photos. En modes « Sur place » et « Copier », vos originaux restent intacts à 100 % tant que vous ne confirmez pas leur envoi dans la Corbeille 30 jours.",
            "de": "Nein! Beim Scannen gehen keine Fotos verloren. In den Modi „In-Place“ und „Kopieren“ bleiben Ihre Originale zu 100 % unverändert, bis Sie Dateien manuell in den 30-Tage-Papierkorb verschieben.",
        },
    },
    {
        "id": "permanent_delete",
        "section_id": "gallery_trash",
        "target_view": "trash",
        "target_element": "trashList",
        "secondary_view": "gallery",
        "keywords": [
            "ลบรูปถาวร", "ลบถาวร", "ลบออกถาวร", "ลบจริง", "ล้างถังขยะ", "ลบถาวรทันที",
            "permanently delete", "permanent delete", "delete permanently", "empty trash", "wipe trash", "hard delete",
            "永久删除", "清空回收站", "完全削除", "ゴミ箱を空", "영구 삭제", "휴지통 비우기",
            "eliminar permanentemente", "vaciar papelera", "supprimer définitivement", "vider la corbeille", "dauerhaft löschen", "papierkorb leeren",
        ],
        "answers": {
            "th": "วิธีลบรูปถาวร (Permanent Delete / Empty Trash): (1) แนะนำให้ย้ายรูปลง '🗑 ถังขยะ 30 วัน' ก่อนเพื่อความปลอดภัย จากนั้นเปิดแท็บ '🗑 ถังขยะ (Trash)' แล้วกด 'ลบถาวร' หรือ 'ล้างถังขยะ (Empty Trash)' เพื่อคืนพื้นที่ทันที (2) หรือในหน้า 'แกลเลอรี (Gallery)' เลือกรูปแล้วกดลบถาวรโดยตรง (ไม่สามารถกู้คืนได้ หากเป็นไฟล์ Cloud Storage ที่เชื่อมผ่าน rclone จะสั่งลบไฟล์จริงบนคลาวด์ให้ด้วย)",
            "en": "To permanently delete photos (Permanent Delete / Empty Trash): (1) Open the '🗑 Trash' tab to permanently delete specific items or tap 'Empty Trash' to reclaim storage immediately. (2) You can also select photos in 'Gallery' and choose Permanent Delete directly (cannot be undone; for rclone Cloud Storage files, the remote cloud file is deleted as well).",
            "zh": "永久删除照片 / 清空回收站：(1) 打开「🗑 回收站」标签页，点击永久删除指定项目或「清空回收站」立即释放空间；(2) 也可在「图库」中勾选照片后直接选择永久删除（不可恢复；rclone 云盘文件会同步从云端删除）。",
            "ja": "写真を完全削除 / ゴミ箱を空にするには：(1)「🗑 ゴミ箱」タブで項目を完全削除または「ゴミ箱を空にする」を押して空き容量を確保します。(2)「ギャラリー」から直接完全削除することもできます（復元不可。rcloneクラウドのファイルも同期削除されます）。",
            "ko": "사진 영구 삭제 / 휴지통 비우기: (1) '🗑 휴지통' 탭에서 항목을 영구 삭제하거나 '휴지통 비우기'를 눌러 즉시 저장 공간을 확보하세요. (2) '갤러리'에서 사진을 선택해 바로 영구 삭제할 수도 있습니다(복구 불가, rclone 클라우드 파일도 함께 삭제됨).",
            "es": "Para eliminar fotos permanentemente o vaciar la papelera: (1) Abre '🗑 Papelera' y pulsa 'Eliminar permanentemente' o 'Vaciar papelera' para liberar espacio al instante. (2) También puedes seleccionar fotos en 'Galería' y borrarlas permanentemente (no se puede deshacer; también borra en la nube rclone).",
            "fr": "Pour supprimer définitivement des photos ou vider la corbeille : (1) Ouvrez « 🗑 Corbeille » et choisissez « Supprimer définitivement » ou « Vider la corbeille ». (2) Vous pouvez aussi supprimer définitivement directement depuis la « Galerie » (irréversible ; synchronisé avec le cloud rclone).",
            "de": "Fotos dauerhaft löschen / Papierkorb leeren: (1) Öffnen Sie „🗑 Papierkorb“ und wählen Sie „Dauerhaft löschen“ oder „Papierkorb leeren“. (2) Alternativ können Sie Fotos direkt in der „Galerie“ dauerhaft löschen (nicht rückgängig machbar; synchronisiert auch mit rclone-Cloud-Speichern).",
        },
    },
    {
        "id": "trash_restore",
        "section_id": "gallery_trash",
        "target_view": "trash",
        "target_element": "trashList",
        "keywords": [
            "ถังขยะ", "กู้คืน", "กู้รูป", "ลบผิด", "30 วัน", "trash", "restore", "undo", "recover", "permanent", "empty trash",
            "回收站", "恢复", "误删", "ゴミ箱", "復元", "휴지통", "복원", "papelera", "restaurar", "corbeille", "restaurer", "papierkorb", "wiederherstellen",
        ],
        "answers": {
            "th": "กู้คืนรูปที่ลบผิดได้ภายใน 30 วัน: ไปที่แท็บ '🗑 ถังขยะ (Trash)' เลือกรูปที่ต้องการแล้วกด 'กู้คืน (Restore)' รูปจะกลับไปยังโฟลเดอร์เดิมทันที (รวมถึงกู้คืนไฟล์บน Cloud Storage ให้อัตโนมัติหากลบมาจากคลาวด์)",
            "en": "Recover accidentally deleted photos within 30 days: Open the '🗑 Trash' tab and tap 'Restore' on any item. Files return to their original folders immediately (including automatic cloud restore for rclone Cloud Storage files).",
            "zh": "误删照片可在 30 天内恢复：打开「🗑 回收站」标签页，点击「恢复」即可将照片还原回原文件夹（云盘文件也会同步还原）。",
            "ja": "誤って削除した写真は30日以内なら復元できます：「🗑 ゴミ箱」タブを開いて「復元」を押すと元のフォルダへ戻ります（rcloneクラウドのファイルも自動復元されます）。",
            "ko": "실수로 삭제한 사진은 30일 이내에 복원할 수 있습니다. '🗑 휴지통' 탭에서 '복원'을 누르면 원래 폴더로 돌아가며 클라우드 파일도 자동 복원됩니다.",
            "es": "Recupera fotos borradas en un plazo de 30 días: abre la pestaña '🗑 Papelera' y pulsa 'Restaurar' para devolverlas a su carpeta original (también en la nube).",
            "fr": "Restaurez vos photos sous 30 jours : ouvrez l'onglet « 🗑 Corbeille » et cliquez sur « Restaurer » pour les remettre dans leur dossier d'origine (y compris sur le cloud).",
            "de": "Versehentlich gelöschte Fotos innerhalb von 30 Tagen wiederherstellen: Öffnen Sie „🗑 Papierkorb“ und tippen Sie auf „Wiederherstellen“ (auch für Cloud-Dateien).",
        },
    },
    {
        "id": "blur_bokeh",
        "section_id": "ai_settings",
        "target_view": "scan",
        "target_element": "blurRange",
        "keywords": [
            "เบลอ", "ภาพเบลอ", "หลับตา", "หน้าชัดหลังเบลอ", "bokeh", "blur", "blurry", "closed eyes", "portrait", "strictness", "slider",
            "模糊", "闭眼", "虚化", "人像", "ブレ", "ボケ", "目つぶり", "흐림", "눈감음", "보케",
            "borrosas", "ojos cerrados", "flou", "yeux fermés", "unscharf", "geschlossene augen",
        ],
        "answers": {
            "th": "การตั้งค่าตรวจภาพเบลอ/หลับตาและปกป้องหน้าชัดหลังเบลอ (Bokeh): ในแท็บ 'คัดแยก (Scan)' เปิดงานที่ 1 แล้วปรับแถบ 'ความเข้มงวดของภาพเบลอ' (ค่าน้อย = อ่อนโยน, ค่ามาก = เข้มงวด) ระบบปกป้อง Bokeh จะตรวจสอบความคมชัดบริเวณใบหน้าและตัวแบบ ทำให้ภาพ Portrait หลังละลายสวยๆ ไม่ถูกจัดเป็นภาพเบลอ",
            "en": "Blur, Closed-Eyes & Bokeh Protection: In the 'Scan' tab, enable Task 1 and adjust the 'Blur Strictness' slider. Built-in Bokeh protection focuses on subject/face sharpness so portrait photos with blurred backgrounds are safely preserved.",
            "zh": "模糊/闭眼与背景虚化 (Bokeh) 保护：在「扫描」页勾选任务 1 并调节模糊严格度滑块；内置 Bokeh 保护会优先检测主体与人脸清晰度，避免误删虚化背景的人像照。",
            "ja": "ブレ・目つぶり検出とボケ保護：「スキャン」タブでタスク1を有効にし、ブレ厳しさスライダーを調整します。ボケ保護により被写体や顔がシャープなポートレート写真は誤検出されません。",
            "ko": "흐림/눈감음 감지 및 보케 보호: '스캔' 탭에서 작업 1을 켜고 흐림 민감도 슬라이더를 조절하세요. 보케 보호 기능이 피사체와 얼굴 선명도를 우선 평가해 아웃포커싱 인물 사진을 안전하게 유지합니다.",
            "es": "Desenfoque, ojos cerrados y protección Bokeh: en 'Escanear', activa la Tarea 1 y ajusta el deslizador de desenfoque. La protección Bokeh evalúa la nitidez del rostro/sujeto para conservar retratos.",
            "fr": "Flou, yeux fermés et protection Bokeh : dans « Scanner », activez la Tâche 1 et ajustez le curseur de flou. La protection Bokeh vérifie la netteté du sujet/visage pour garder vos portraits.",
            "de": "Unschärfe, geschlossene Augen & Bokeh-Schutz: Aktivieren Sie im Tab „Scannen“ Aufgabe 1 und stellen Sie den Unschärfe-Regler ein. Der Bokeh-Schutz bewahrt Porträts mit scharfem Motiv.",
        },
    },
    {
        "id": "duplicates_burst",
        "section_id": "ai_settings",
        "target_view": "scan",
        "target_element": "chkTaskDup",
        "keywords": [
            "ซ้ำ", "ภาพซ้ำ", "ช็อตต่อเนื่อง", "รูปดีที่สุด", "duplicate", "duplicates", "burst", "best pick", "sets", "musiq", "star",
            "重复", "连拍", "最佳", "重複", "連写", "ベスト", "중복", "연사", "베스트", "duplicados", "doublons", "duplikate",
        ],
        "answers": {
            "th": "หาภาพซ้ำและเลือกรูปดีที่สุดในช็อตต่อเนื่อง (Burst Sets): ในแท็บ 'คัดแยก (Scan)' เปิดงานที่ 2 (ตรวจภาพซ้ำ) และงานที่ 3 (จัดกลุ่มช็อตต่อเนื่อง) AI จะเก็บภาพที่คมชัดและละเอียดที่สุดไว้พร้อมติดดาว ⭐ Best Pick และคัดภาพซ้ำ/ภาพรองให้คุณตรวจลบง่ายๆ ในหน้า Gallery",
            "en": "Duplicates & Burst Best Pick: In the 'Scan' tab, enable Task 2 (Duplicates) and Task 3 (Burst Sets). AI keeps the sharpest highest-resolution photo, stars ⭐ the Best Pick in each burst, and groups extras for easy cleanup in Gallery.",
            "zh": "重复图与连拍选最佳：在「扫描」页开启任务 2（重复检测）和任务 3（连拍分组），AI 会保留最清晰高分辨率照片并为每组最佳照片标记 ⭐。",
            "ja": "重複写真と連写ベスト選定：「スキャン」タブでタスク2（重複）とタスク3（連写セット）を有効にすると、最も鮮明な写真に ⭐ を付けて残りを整理しやすく分類します。",
            "ko": "중복 사진 및 연사 베스트 컷: '스캔' 탭에서 작업 2(중복)와 작업 3(연사 세트)을 켜면 AI가 가장 선명한 사진에 ⭐ 표시를 하고 나머지를 갤러리에서 쉽게 정리할 수 있게 분류합니다.",
            "es": "Duplicados y mejor foto de ráfaga: activa la Tarea 2 y la Tarea 3 en 'Escanear'. La IA conserva la versión más nítida y marca con ⭐ la mejor toma de cada ráfaga.",
            "fr": "Doublons et meilleur cliché en rafale : activez les Tâches 2 et 3 dans « Scanner ». L'IA garde la meilleure résolution et ajoute une étoile ⭐ au meilleur cliché.",
            "de": "Duplikate & Beste Serienaufnahme: Aktivieren Sie Aufgabe 2 und 3 unter „Scannen“. Die KI behält die schärfste Aufnahme und markiert den Favoriten mit ⭐.",
        },
    },
    {
        "id": "usb_wifi_webdav",
        "section_id": "connect_cloud",
        "target_view": "connect",
        "target_element": "btnPickUsb",
        "keywords": [
            "usb", "ssd", "otg", "sd card", "external", "wifi", "wi-fi", "lan", "pin", "bluetooth", "webdav", "nas", "pc", "mac",
            "แฟลชไดรฟ์", "ฮาร์ดดิสก์", "การ์ด", "ไวไฟ", "บลูทูธ", "คอม",
            "移动硬盘", "蓝牙", "外付け", "외장하드", "블루투스", "disco externo", "disque externe", "festplatte",
        ],
        "answers": {
            "th": "เชื่อมต่อ USB/SSD, Wi-Fi LAN, Bluetooth หรือ PC/Mac/NAS: ไปที่แท็บ 'เชื่อมต่อ (Connect)' คุณสามารถ (1) เสียบ USB-C/SSD แล้วกดเลือกไดรฟ์ภายนอก (2) เปิดแชร์ Wi-Fi/LAN เพื่อรับลิงก์/QR และ PIN 6 หลัก (3) รับส่งผ่าน Bluetooth Direct หรือ (4) กรอก URL WebDAV/HTTP เพื่อดึงรูปจาก PC/Mac/NAS เข้ามาสแกนได้ทันที",
            "en": "Connect USB/SSD, Wi-Fi LAN, Bluetooth, or PC/Mac/NAS: Open the 'Connect' tab to (1) browse USB-C/SSD drives directly, (2) enable Wi-Fi/LAN with a 6-digit PIN & QR code, (3) use Bluetooth Direct, or (4) pull photos from a PC/Mac/NAS WebDAV/HTTP URL.",
            "zh": "连接 USB/SSD、Wi-Fi、蓝牙或 PC/Mac/NAS：打开「连接」页即可直接读取外接 USB/SSD、开启 Wi-Fi 6 位 PIN/二维码传输、使用蓝牙直连，或通过 WebDAV/HTTP 拉取电脑/NAS 照片。",
            "ja": "USB/SSD・Wi-Fi・Bluetooth・PC/Mac/NAS連携：「接続」タブから外付けUSB/SSDの直接選択、6桁PIN＆QRによるWi-Fi共有、Bluetoothダイレクト、またはWebDAV/HTTPでの取得が行えます。",
            "ko": "USB/SSD, Wi-Fi, 블루투스 및 PC/Mac/NAS 연결: '연결' 탭에서 외장 USB/SSD를 직접 선택하거나 6자리 PIN/QR Wi-Fi 공유, 블루투스 직접 전송, WebDAV/HTTP 가져오기를 사용할 수 있습니다.",
            "es": "Conecta USB/SSD, Wi-Fi, Bluetooth o PC/Mac/NAS desde la pestaña 'Conectar' mediante lector de discos externos, PIN de 6 dígitos/QR, Bluetooth Direct o URL WebDAV/HTTP.",
            "fr": "Connectez USB/SSD, Wi-Fi, Bluetooth ou PC/Mac/NAS dans l'onglet « Connecter » via lecteur externe, PIN à 6 chiffres/QR, Bluetooth Direct ou URL WebDAV/HTTP.",
            "de": "Verbinden Sie USB/SSD, WLAN, Bluetooth oder PC/Mac/NAS im Tab „Verbinden“ über Laufwerksauswahl, 6-stellige PIN/QR, Bluetooth Direct oder WebDAV/HTTP.",
        },
    },
    {
        "id": "pdf_history_resume",
        "section_id": "scan_modes",
        "target_view": "history",
        "target_element": "historyList",
        "keywords": [
            "pdf", "print", "พิมพ์คู่มือ", "บันทึก pdf", "pause", "resume", "history", "cache",
            "หยุดชั่วคราว", "ทำต่อ", "ประวัติ", "แคช", "导出 pdf", "打印", "历史", "履歴", "印刷", "기록", "인쇄", "imprimir", "imprimer", "drucken",
        ],
        "answers": {
            "th": "บันทึกคู่มือเป็น PDF / หยุดชั่วคราวและดูประวัติ: กดปุ่ม '📄 บันทึกเป็น PDF / พิมพ์คู่มือ' ด้านบนของหน้าคู่มือนี้เพื่อบันทึกไฟล์ PDF ที่มีภาพประกอบครบทุกหน้า ส่วนการสแกนสามารถกด '⏸ หยุดชั่วคราว' แล้วกลับมา '▶ ทำต่อ' หรือเปิดดูผลการสแกนย้อนหลังได้ที่แท็บ '🕘 ประวัติ (History)'",
            "en": "Save Guide as PDF, Pause/Resume & History: Click '📄 Save PDF / Print Guide' at the top of this guide to save a print-ready PDF with all diagrams. For scans, use '⏸ Pause' / '▶ Resume' anytime or open past sessions in the '🕘 History' tab.",
            "zh": "导出 PDF / 暂停续扫与历史：点击本指南顶部的「📄 导出 PDF / 打印指南」即可保存带图解的 PDF；扫描支持随时暂停与继续，并可在「🕘 历史记录」查看过往结果。",
            "ja": "PDF保存・一時停止/再開・履歴：このガイド上部の「📄 PDF保存 / 印刷」で図解付きPDFを保存できます。スキャンはいつでも一時停止・再開でき、「🕘 履歴」から過去の結果を開けます。",
            "ko": "PDF 저장 및 일시정지/기록: 이 가이드 상단의 '📄 PDF 저장 / 인쇄' 버튼으로 도표가 포함된 PDF를 저장할 수 있습니다. 스캔은 언제든 일시정지/재개 가능하며 '🕘 기록' 탭에서 이전 결과를 확인할 수 있습니다.",
            "es": "Guardar PDF, pausar e historial: pulsa '📄 Guardar PDF / Imprimir' arriba para guardar esta guía con diagramas. Puedes pausar/reanudar escaneos y ver sesiones pasadas en '🕘 Historial'.",
            "fr": "Export PDF, pause et historique : cliquez sur « 📄 Enregistrer PDF / Imprimer » en haut du guide. Vous pouvez mettre en pause/reprendre vos analyses et consulter l'onglet « 🕘 Historique ».",
            "de": "PDF speichern, Pause & Verlauf: Klicken Sie oben auf „📄 Als PDF speichern / Drucken“. Scans lassen sich jederzeit pausieren/fortsetzen und im Tab „🕘 Verlauf“ wieder öffnen.",
        },
    },
]


def normalize_guide_lang(lang: Optional[str]) -> str:
    raw = (lang or "th").strip().lower()
    if raw in GUIDE_UI_STRINGS:
        return raw
    short = raw.split("-")[0].split("_")[0]
    if short in GUIDE_UI_STRINGS:
        return short
    return "en"


_SECTION_SEARCH_CORPUS_CACHE: dict[str, str] = {}


def _get_section_all_langs_corpus(section_id: str) -> str:
    """Build combined lowercase searchable text across ALL 8 languages + intent keywords for instant cross-lang search."""
    cached = _SECTION_SEARCH_CORPUS_CACHE.get(section_id)
    if cached is not None:
        return cached
    parts: list[str] = []
    for lang_code in SUPPORTED_GUIDE_LANGS:
        for sec in GUIDE_SECTIONS_I18N.get(lang_code, []):
            if sec.get("id") != section_id:
                continue
            parts.append(str(sec.get("badge", "")))
            parts.append(str(sec.get("title", "")))
            parts.append(str(sec.get("summary", "")))
            parts.append(str(sec.get("tip", "")))
            for st in sec.get("steps", []):
                parts.append(str(st.get("title", "")))
                parts.append(str(st.get("desc", "")))
    for intent in GUIDE_INTENTS:
        if intent.get("section_id") == section_id:
            parts.extend(str(k) for k in intent.get("keywords", []))
    corpus = " ".join(p for p in parts if p).lower()
    _SECTION_SEARCH_CORPUS_CACHE[section_id] = corpus
    return corpus


def get_guide_content(lang: str = "th") -> dict[str, Any]:
    """Return full localized visual user guide payload including inline SVG diagrams & cross-language search index."""
    code = normalize_guide_lang(lang)
    ui = GUIDE_UI_STRINGS.get(code, GUIDE_UI_STRINGS["en"])
    raw_sections = GUIDE_SECTIONS_I18N.get(code, GUIDE_SECTIONS_I18N["en"])
    sections: list[dict[str, Any]] = []
    for sec in raw_sections:
        sid = sec["id"]
        meta = SECTION_META.get(sid, {})
        enriched = dict(sec)
        enriched["order"] = int(meta.get("order", len(sections) + 1))
        enriched["icon"] = meta.get("icon", "📘")
        enriched["target_view"] = meta.get("target_view", "scan")
        enriched["target_element"] = meta.get("target_element", "")
        if meta.get("secondary_view"):
            enriched["secondary_view"] = meta["secondary_view"]
            enriched["secondary_element"] = meta.get("secondary_element", "")
        enriched["diagram_svg"] = SECTION_DIAGRAMS.get(sid, "")
        enriched["search_text_all_langs"] = _get_section_all_langs_corpus(sid)
        sections.append(enriched)
    return {
        "ok": True,
        "lang": code,
        "supported_langs": list(SUPPORTED_GUIDE_LANGS),
        "ui": ui,
        "sections": sections,
    }


def _tokenize_query(text: str) -> list[str]:
    low = (text or "").strip().lower()
    if not low:
        return []
    # Keep Thai, CJK, Hangul, Latin/European alphanumeric chunks (including accented letters)
    tokens = re.findall(r"[a-z0-9\u00c0-\u024f\u1e00-\u1eff]+|[\u0e00-\u0e7f]+|[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", low)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for tok in tokens:
        if tok not in seen and len(tok) >= 1:
            seen.add(tok)
            out.append(tok)
    return out


def _expand_query_terms(query_low: str, tokens: list[str]) -> tuple[list[str], list[str]]:
    """Expand query with Thai <-> English cross-language synonyms."""
    expanded_phrases: list[str] = []
    seen_phrases: set[str] = set()
    expanded_tokens: list[str] = []
    seen_tokens: set[str] = set(tokens)

    def _add_phrase(p: str) -> None:
        pl = p.strip().lower()
        if not pl or pl == query_low:
            return
        if pl not in seen_phrases:
            seen_phrases.add(pl)
            expanded_phrases.append(pl)
        for tok in _tokenize_query(pl):
            if len(tok) >= 2 and tok not in seen_tokens:
                seen_tokens.add(tok)
                expanded_tokens.append(tok)

    for key, syns in GUIDE_SYNONYMS.items():
        k_low = key.strip().lower()
        if not k_low:
            continue
        matched = (k_low in query_low) or any((len(t) >= 2 and (t == k_low or k_low in t)) for t in tokens)
        if matched:
            for syn in syns:
                _add_phrase(syn)

    return expanded_phrases, expanded_tokens


def _score_intent(
    query_low: str,
    tokens: list[str],
    intent: dict[str, Any],
    expanded_phrases: Optional[list[str]] = None,
    expanded_tokens: Optional[list[str]] = None,
) -> float:
    score = 0.0
    exp_phrases = expanded_phrases or []
    exp_tokens = expanded_tokens or []
    for kw in intent.get("keywords", []):
        kw_low = kw.lower().strip()
        if not kw_low:
            continue
        if kw_low in query_low:
            # Longer exact phrase matches score higher
            score += 6.0 + min(len(kw_low), 20) * 0.25
        elif any(kw_low == ep or kw_low in ep or (len(ep) >= 3 and ep in kw_low) for ep in exp_phrases):
            score += 4.5 + min(len(kw_low), 16) * 0.15
        else:
            kw_toks = _tokenize_query(kw_low)
            for t in tokens:
                if len(t) >= 2 and (t in kw_low or any(t == kt for kt in kw_toks)):
                    score += 2.2
            for et in exp_tokens:
                if len(et) >= 2 and (et == kw_low or any(et == kt for kt in kw_toks)):
                    score += 1.4
    return score


def _score_section(
    query_low: str,
    tokens: list[str],
    sec: dict[str, Any],
    intent_boost: float = 0.0,
    expanded_phrases: Optional[list[str]] = None,
    expanded_tokens: Optional[list[str]] = None,
) -> float:
    score = intent_boost
    title_low = str(sec.get("title", "")).lower()
    summary_low = str(sec.get("summary", "")).lower()
    tip_low = str(sec.get("tip", "")).lower()
    steps_low = " ".join(
        f"{st.get('title', '')} {st.get('desc', '')}".lower()
        for st in sec.get("steps", [])
    )
    if query_low and query_low in title_low:
        score += 10.0
    if query_low and query_low in summary_low:
        score += 6.0
    if query_low and query_low in steps_low:
        score += 4.5
    for tok in tokens:
        if len(tok) < 2:
            continue
        if tok in title_low:
            score += 3.5
        if tok in summary_low:
            score += 2.2
        if tok in steps_low:
            score += 1.6
        if tok in tip_low:
            score += 1.2
    for ep in (expanded_phrases or []):
        if len(ep) < 2:
            continue
        if ep in title_low:
            score += 5.5
        if ep in summary_low:
            score += 3.5
        if ep in steps_low:
            score += 2.8
        if ep in tip_low:
            score += 1.8
    for et in (expanded_tokens or []):
        if len(et) < 2:
            continue
        if et in title_low:
            score += 2.0
        if et in summary_low:
            score += 1.3
        if et in steps_low:
            score += 1.0
        if et in tip_low:
            score += 0.7
    return round(score, 2)


def _try_external_ai_answer(
    query: str,
    lang: str,
    context_summary: str,
    timeout: float = 5.5,
) -> Optional[str]:
    """Optional AI API call when user configures GEMINI_API_KEY or OPENAI_API_KEY in environment."""
    gemini_key = (os.environ.get("PHOTOAI_GUIDE_GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    openai_key = (os.environ.get("PHOTOAI_GUIDE_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not gemini_key and not openai_key:
        return None

    prompt = (
        f"You are the built-in help assistant for PhotoOrganizerAI. "
        f"Answer the user's question concisely in language '{lang}' (2-4 sentences, practical steps) "
        f"using ONLY the app facts below.\n\n"
        f"App Facts:\n{context_summary}\n\n"
        f"User Question: {query}"
    )

    if gemini_key:
        model = (os.environ.get("PHOTOAI_GUIDE_GEMINI_MODEL") or "gemini-2.0-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 240},
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cands = data.get("candidates") or []
            if cands:
                parts = (cands[0].get("content") or {}).get("parts") or []
                text = "".join(str(p.get("text", "")) for p in parts).strip()
                if text:
                    return text
        except Exception:
            pass

    if openai_key:
        base_url = (os.environ.get("PHOTOAI_GUIDE_OPENAI_URL") or "https://api.openai.com/v1/chat/completions").strip()
        model = (os.environ.get("PHOTOAI_GUIDE_OPENAI_MODEL") or "gpt-4o-mini").strip()
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 240,
            "messages": [
                {"role": "system", "content": "You are PhotoOrganizerAI's concise help assistant."},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            req = urllib.request.Request(
                base_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {openai_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            if choices:
                text = str((choices[0].get("message") or {}).get("content", "")).strip()
                if text:
                    return text
        except Exception:
            pass

    return None


# ---------------------------------------------------------------------------
# 2-Way Interactive Secretary Guide: 3-Case Classification & 8-Language Scripts
# ---------------------------------------------------------------------------
SECRETARY_GUIDE_SCRIPTS: dict[str, dict[str, str]] = {
    "th": {
        "found_prefix": "ค้นพบคำตอบดังนี้ค่ะ! ",
        "no_match_tpl": "เอ๊ะ... หนูค้นหาคำตอบเรื่องนี้ในคู่มือไม่พบค่ะ แต่มีหัวข้อใกล้เคียงอย่าง '{topic}' ใช่เรื่องที่ต้องการไหมคะ?",
        "feature_request": "สำหรับฟังก์ชันนี้ตอนนี้โปรแกรมของเรายังไม่มีให้บริการค่ะ แต่หนูจดบันทึกไว้ให้แล้วนะคะ เดี๋ยวทีมพัฒนาจะนำไปพิจารณาเพิ่มให้ในอนาคตแน่นอนค่ะ!",
        "wishlist_title": "📝 รายการคำขอฟีเจอร์ที่จดบันทึกไว้ (Feature Wishlist)",
        "wishlist_empty": "ยังไม่มีรายการคำขอฟีเจอร์ที่บันทึกไว้ค่ะ",
        "voice_btn": "🎙️ ถามด้วยเสียง",
        "voice_listening": "กำลังฟังอยู่ค่ะ... พูดคำถามได้เลยนะคะ",
    },
    "en": {
        "found_prefix": "Here is what I found! ",
        "no_match_tpl": "Hmm... I couldn't find an exact answer in the guide, but there's a close topic '{topic}'. Is that what you're looking for?",
        "feature_request": "This feature isn't available in our app yet, but I've noted it down in your Feature Wishlist! Our dev team will definitely consider adding it in the future!",
        "wishlist_title": "📝 Saved Feature Wishlist",
        "wishlist_empty": "No feature requests saved yet.",
        "voice_btn": "🎙️ Voice Ask",
        "voice_listening": "Listening... go ahead and ask your question!",
    },
    "zh": {
        "found_prefix": "为您找到以下解答啦！",
        "no_match_tpl": "哎呀……我在指南里没找到完全匹配的答案，不过有个相近的主题「{topic}」，是您想了解的吗？",
        "feature_request": "这个功能目前软件里还没有提供呢，不过我已经帮您记在愿望清单里啦！开发团队以后一定会认真考虑加入的！",
        "wishlist_title": "📝 已记录的功能愿望清单",
        "wishlist_empty": "暂时还没有记录的功能建议。",
        "voice_btn": "🎙️ 语音提问",
        "voice_listening": "正在聆听……请说出您的问题！",
    },
    "ja": {
        "found_prefix": "こちらの回答が見つかりましたよ！",
        "no_match_tpl": "あれれ…ガイドにぴったりの答えが見つかりませんでした。近いトピックに「{topic}」がありますが、こちらでしょうか？",
        "feature_request": "この機能はまだアプリに搭載されていませんが、しっかりメモしておきましたよ！開発チームに伝えて今後のアップデートで検討してもらいますね！",
        "wishlist_title": "📝 保存された機能リクエスト",
        "wishlist_empty": "保存された機能リクエストはまだありません。",
        "voice_btn": "🎙️ 音声で質問",
        "voice_listening": "聞き取り中です…そのまま質問してくださいね！",
    },
    "ko": {
        "found_prefix": "찾으신 답변이에요! ",
        "no_match_tpl": "어라... 가이드에서 정확한 답을 못 찾았어요. 대신 비슷한 주제인 '{topic}'이 있는데, 찾으시던 내용인가요?",
        "feature_request": "이 기능은 아직 앱에 없지만 제가 위시리스트에 꼼꼼히 메모해 두었어요! 개발팀에서 앞으로 추가할 수 있도록 꼭 검토할게요!",
        "wishlist_title": "📝 저장된 기능 위시리스트",
        "wishlist_empty": "아직 저장된 기능 요청이 없어요.",
        "voice_btn": "🎙️ 음성 질문",
        "voice_listening": "듣고 있어요... 편하게 질문해 주세요!",
    },
    "es": {
        "found_prefix": "¡Encontré esta respuesta para ti! ",
        "no_match_tpl": "Mmm... no encontré una respuesta exacta en la guía, pero hay un tema cercano llamado '{topic}'. ¿Es lo que buscas?",
        "feature_request": "Esta función aún no está disponible en la app, ¡pero ya la anoté en tu lista de deseos! Nuestro equipo de desarrollo la tendrá muy en cuenta para futuras versiones.",
        "wishlist_title": "📝 Lista de deseos de funciones",
        "wishlist_empty": "Aún no hay solicitudes guardadas.",
        "voice_btn": "🎙️ Preguntar por voz",
        "voice_listening": "Escuchando... ¡haz tu pregunta!",
    },
    "fr": {
        "found_prefix": "Voici la réponse que j'ai trouvée ! ",
        "no_match_tpl": "Oh... je n'ai pas trouvé de réponse exacte dans le guide, mais il y a un sujet proche « {topic} ». Est-ce ce que vous cherchez ?",
        "feature_request": "Cette fonctionnalité n'est pas encore disponible dans l'application, mais je l'ai bien notée dans votre liste d'envies ! Notre équipe l'étudiera pour une prochaine mise à jour.",
        "wishlist_title": "📝 Liste d'envies de fonctionnalités",
        "wishlist_empty": "Aucune demande enregistrée pour le moment.",
        "voice_btn": "🎙️ Question vocale",
        "voice_listening": "J'écoute... posez votre question !",
    },
    "de": {
        "found_prefix": "Hier ist die Antwort, die ich gefunden habe! ",
        "no_match_tpl": "Hmm... ich habe keine genaue Antwort im Handbuch gefunden, aber es gibt ein ähnliches Thema „{topic}“. Meinst du das?",
        "feature_request": "Diese Funktion gibt es in unserer App noch nicht, aber ich habe sie auf deiner Wunschliste notiert! Unser Entwicklerteam wird sie für zukünftige Updates definitiv berücksichtigen.",
        "wishlist_title": "📝 Gespeicherte Funktionswünsche",
        "wishlist_empty": "Noch keine Funktionswünsche gespeichert.",
        "voice_btn": "🎙️ Sprachfrage",
        "voice_listening": "Ich höre zu... stell einfach deine Frage!",
    },
}

UNIMPLEMENTED_FEATURE_KEYWORDS: tuple[str, ...] = (
    # Video editing / media conversion (excluding plain 'video' which is answered by image-only guide)
    "ตัดต่อวิดีโอ", "แต่งวิดีโอ", "บีบอัดวิดีโอ", "แปลงวิดีโอ", "edit video", "trim video", "compress video",
    "video editor", "video editing", "動画編集", "视频剪辑", "비디오 편집",
    # Photo editing / retouch / AI generation / background removal / watermark
    "แต่งรูป", "รีทัช", "ลบพื้นหลัง", "ตัดพื้นหลัง", "ใส่ลายน้ำ", "ลายน้ำ", "ใส่ฟิลเตอร์", "ฟิลเตอร์",
    "ปรับแสง", "ครอปรูป", "ตัดรูป", "ทำคอลลาจ", "สไลด์โชว์", "เพิ่มความชัด", "ขยายภาพ", "สร้างภาพ",
    "remove background", "background removal", "watermark", "upscale", "super resolution", "retouch",
    "photo editor", "filter", "lut", "collage", "slideshow", "crop photo", "color grading", "hdr merge",
    "remove object", "magic eraser", "ลบคน", "ลบวัตถุ", "背景透過", "透かし", "去背景", "水印", "배경 제거",
    # Face recognition / naming / GPS map / Vault / Social upload
    "แท็กชื่อคน", "จดจำใบหน้าแยกคน", "แยกตามชื่อคน", "แผนที่ gps", "ดูแผนที่", "ซ่อนรูป", "ล็อครหัสผ่าน",
    "โพสต์ลง", "อัปโหลดลงเฟส", "อัปโหลดลงไอจี", "ส่งเข้าไลน์",
    "face recognition", "tag people", "person album", "gps map", "map view", "password vault", "encrypt photos",
    "post to instagram", "upload to facebook", "tiktok", "line album", "print photobook", "พิมพ์อัลบั้ม",
)

FEATURE_REQUEST_PHRASES: tuple[str, ...] = (
    "อยากให้เพิ่ม", "ช่วยเพิ่ม", "ขอฟีเจอร์", "อยากได้ฟีเจอร์", "อยากได้ฟังก์ชัน", "เพิ่มฟังก์ชัน",
    "มีฟีเจอร์", "มีฟังก์ชัน", "รองรับไหม", "ทำได้ไหม", "สามารถทำ",
    "feature request", "please add", "add feature", "wish it had", "can you add", "does it have",
    "can it edit", "can it remove", "support for",
    "機能を追加", "してほしい", "功能建议", "希望增加", "기능 추가",
)


def _is_explicit_unimplemented_feature(q_low: str) -> bool:
    """Return True if the query explicitly asks for a known unimplemented capability."""
    if not q_low:
        return False
    return any(kw in q_low for kw in UNIMPLEMENTED_FEATURE_KEYWORDS)


def _is_feature_request_query(q_low: str) -> bool:
    """Return True if the unmatched query asks for an unimplemented/future feature."""
    if not q_low:
        return False
    if _is_explicit_unimplemented_feature(q_low):
        return True
    for phrase in FEATURE_REQUEST_PHRASES:
        if phrase in q_low:
            return True
    return False


def _short_spoken_summary(text: str, max_len: int = 220) -> str:
    """Trim markdown/symbols for clean natural TTS reading."""
    clean = re.sub(r"[*_`#\[\]()]+", " ", text or "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) <= max_len:
        return clean
    cut = clean[:max_len]
    last_sp = max(cut.rfind(" "), cut.rfind("।"), cut.rfind("。"), cut.rfind("."), cut.rfind("!"))
    if last_sp > max_len // 2:
        cut = cut[:last_sp]
    return cut.strip() + "..."


def search_guide(
    query: str,
    lang: str = "th",
    use_ai_api: bool = True,
) -> dict[str, Any]:
    """Search the multilingual user guide using Smart Intent & Synonym Ranking + 3-case AI Secretary response."""
    code = normalize_guide_lang(lang)
    guide = get_guide_content(code)
    ui = guide["ui"]
    sections = guide["sections"]
    scripts = SECRETARY_GUIDE_SCRIPTS.get(code, SECRETARY_GUIDE_SCRIPTS["en"])
    q_clean = (query or "").strip()

    if not q_clean:
        return {
            "ok": True,
            "query": "",
            "lang": code,
            "source": "offline_semantic",
            "response_case": "empty",
            "answer": "",
            "secretary_speech": "",
            "closest_topic": None,
            "wishlist_suggested": False,
            "matched_intents": [],
            "results": sections,
            "total_matches": len(sections),
            "expanded_terms": [],
            "quick_actions": [],
            "suggested_queries": ui.get("suggested_queries", []),
        }

    q_low = q_clean.lower()
    tokens = _tokenize_query(q_clean)
    expanded_phrases, expanded_tokens = _expand_query_terms(q_low, tokens)

    # 1. Rank multilingual intents (works across ALL languages + Thai/English synonyms)
    scored_intents: list[tuple[float, dict[str, Any]]] = []
    section_boosts: dict[str, float] = {}
    for intent in GUIDE_INTENTS:
        sc = _score_intent(
            q_low,
            tokens,
            intent,
            expanded_phrases=expanded_phrases,
            expanded_tokens=expanded_tokens,
        )
        if sc > 0:
            scored_intents.append((sc, intent))
            sid = intent["section_id"]
            section_boosts[sid] = max(section_boosts.get(sid, 0.0), sc)
    scored_intents.sort(key=lambda pair: pair[0], reverse=True)

    # 2. Score all localized sections across ALL supported languages simultaneously
    lang_section_maps: dict[str, dict[str, dict[str, Any]]] = {
        lc: {s["id"]: s for s in GUIDE_SECTIONS_I18N.get(lc, [])}
        for lc in SUPPORTED_GUIDE_LANGS
    }
    scored_sections: list[tuple[float, dict[str, Any]]] = []
    for sec in sections:
        sid = sec["id"]
        boost = section_boosts.get(sid, 0.0)
        sc_local = _score_section(
            q_low,
            tokens,
            sec,
            intent_boost=boost,
            expanded_phrases=expanded_phrases,
            expanded_tokens=expanded_tokens,
        )
        best_cross = 0.0
        for other_lang, sec_map in lang_section_maps.items():
            if other_lang == code:
                continue
            other_sec = sec_map.get(sid)
            if other_sec is None:
                continue
            sc_other = _score_section(
                q_low,
                tokens,
                other_sec,
                intent_boost=0.0,
                expanded_phrases=expanded_phrases,
                expanded_tokens=expanded_tokens,
            ) * 0.78
            if sc_other > best_cross:
                best_cross = sc_other
        total_sc = round(max(sc_local, boost + best_cross), 2)
        if total_sc > 0:
            item = dict(sec)
            item["score"] = total_sc
            scored_sections.append((total_sc, item))
    scored_sections.sort(key=lambda pair: pair[0], reverse=True)

    matched_results = [item for _, item in scored_sections]
    top_intent = scored_intents[0][1] if scored_intents else None

    # 3. Synthesize concise offline answer
    if top_intent is not None:
        answers_map = top_intent.get("answers", {})
        offline_answer = answers_map.get(code) or answers_map.get("en") or ""
    elif matched_results:
        best = matched_results[0]
        first_step = best["steps"][0]["desc"] if best.get("steps") else ""
        offline_answer = f"{best['title']} — {best['summary']} {first_step}".strip()
    else:
        offline_answer = ui.get("no_results", "")

    # 4. Build quick deep-link actions to jump straight to the relevant tab/control
    quick_actions: list[dict[str, str]] = []
    seen_targets: set[tuple[str, str]] = set()
    if top_intent is not None:
        tv = str(top_intent.get("target_view") or "scan")
        te = str(top_intent.get("target_element") or "")
        sec_for_intent = next((s for s in sections if s["id"] == top_intent["section_id"]), None)
        lbl = (sec_for_intent or {}).get("jump_label") or tv.title()
        quick_actions.append({"label": lbl, "target_view": tv, "target_element": te})
        seen_targets.add((tv, te))
        if top_intent.get("secondary_view"):
            sv = str(top_intent["secondary_view"])
            if (sv, "") not in seen_targets:
                sec_lbl = next((s.get("jump_label") for s in sections if s.get("target_view") == sv), sv.title())
                quick_actions.append({"label": str(sec_lbl), "target_view": sv, "target_element": ""})
                seen_targets.add((sv, ""))
    for res in matched_results[:2]:
        key = (str(res.get("target_view") or ""), str(res.get("target_element") or ""))
        if key not in seen_targets and key[0]:
            quick_actions.append({
                "label": str(res.get("jump_label") or key[0].title()),
                "target_view": key[0],
                "target_element": key[1],
            })
            seen_targets.add(key)

    # 5. Optional AI API enhancement (only if API key configured in environment)
    top_section_score = float(matched_results[0].get("score", 0.0)) if matched_results else 0.0
    has_strong_match = (top_intent is not None) or (top_section_score >= 4.0)

    final_answer = offline_answer
    source = "offline_semantic"
    if use_ai_api and has_strong_match:
        ctx_lines = [offline_answer]
        for r in matched_results[:2]:
            ctx_lines.append(f"- {r['title']}: {r['summary']}")
            for st in r.get("steps", [])[:3]:
                ctx_lines.append(f"  * {st['title']}: {st['desc']}")
        ai_txt = _try_external_ai_answer(q_clean, code, "\n".join(ctx_lines))
        if ai_txt:
            final_answer = ai_txt
            source = "ai_api"

    # 6. Classify into 3 interactive AI Secretary response cases
    closest_topic: Optional[dict[str, str]] = None
    wishlist_suggested = False
    if _is_explicit_unimplemented_feature(q_low) or (not has_strong_match and _is_feature_request_query(q_low)):
        response_case = "feature_request"
        wishlist_suggested = True
        final_answer = scripts["feature_request"]
        secretary_speech = scripts["feature_request"]
        matched_results = []
        quick_actions = []
    elif has_strong_match:
        response_case = "match_found"
        secretary_speech = f"{scripts['found_prefix']}{_short_spoken_summary(final_answer)}"
    else:
        response_case = "no_exact_match"
        if matched_results:
            top_sec = matched_results[0]
            closest_topic = {
                "title": str(top_sec.get("title", "")),
                "section_id": str(top_sec.get("id", "")),
                "query": str(top_sec.get("title", "")),
            }
        elif sections:
            sug = ui.get("suggested_queries") or []
            fallback_title = str(sug[0]) if sug else str(sections[0].get("title", ""))
            closest_topic = {
                "title": fallback_title,
                "section_id": str(sections[0].get("id", "")),
                "query": fallback_title,
            }
        topic_label = (closest_topic or {}).get("title") or "Quick Start"
        secretary_speech = scripts["no_match_tpl"].format(topic=topic_label)
        final_answer = secretary_speech

    return {
        "ok": True,
        "query": q_clean,
        "lang": code,
        "source": source,
        "response_case": response_case,
        "answer": final_answer,
        "secretary_speech": secretary_speech,
        "closest_topic": closest_topic,
        "wishlist_suggested": wishlist_suggested,
        "matched_intents": [it["id"] for _, it in scored_intents[:3]],
        "results": matched_results,
        "total_matches": len(matched_results),
        "expanded_terms": expanded_phrases[:8],
        "quick_actions": quick_actions,
        "suggested_queries": ui.get("suggested_queries", []),
    }


def get_guide_topbar_labels() -> dict[str, str]:
    """Return map of lang_code -> short topbar button label."""
    return {code: str(pack["topbar_btn"]) for code, pack in GUIDE_UI_STRINGS.items()}
