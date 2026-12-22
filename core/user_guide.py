"""Interactive Multilingual Visual User Guide, SVG Diagrams, and AI/Offline Help Search."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Optional

SUPPORTED_GUIDE_LANGS: tuple[str, ...] = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")

GUIDE_UI_STRINGS: dict[str, dict[str, Any]] = {
    "th": {
        "topbar_btn": "📖 คู่มือ",
        "title": "📖 คู่มือการใช้งาน PhotoOrganizerAI",
        "subtitle": "คู่มือแบบภาพประกอบครบทุกขั้นตอน • รองรับทุกภาษา • บันทึก PDF และค้นหาด้วย AI",
        "search_placeholder": "ถาม AI เช่น \"ลบรูป iPhone\", \"เชื่อม Google Drive\", \"สแกนแล้วรูปหายไหม\"...",
        "search_btn": "✨ ค้นหา AI",
        "floating_search_btn": "🔍 ค้นหา AI",
        "floating_search_title": "✨ ค้นหาคู่มือด้วย AI (ไทย / English)",
        "matches_count_tpl": "พบ {n} หัวข้อ",
        "collapse_btn": "พับเก็บ",
        "search_clear": "ล้าง",
        "pdf_btn": "📄 บันทึกเป็น PDF / พิมพ์คู่มือ",
        "close_btn": "ปิด",
        "toc_title": "สารบัญด่วน",
        "ai_answer_title": "🤖 คำตอบสรุปจากผู้ช่วย AI",
        "ai_source_api": "AI API",
        "ai_source_offline": "Smart Intent ออฟไลน์",
        "matched_sections": "ขั้นตอนที่เกี่ยวข้อง",
        "no_results": "ไม่พบหัวข้อที่ตรงกับคำค้นหา — ลองใช้คำสั้นๆ เช่น iPhone, Google Drive, เบลอ, ถังขยะ หรือ USB",
        "jump_prefix": "ไปยังเมนู: ",
        "tip_label": "💡 เคล็ดลับ",
        "print_footer": "PhotoOrganizerAI — คู่มือการใช้งานฉบับสมบูรณ์ (พร้อมภาพประกอบ)",
        "suggested_queries": [
            "ลบรูป iPhone",
            "เชื่อม Google Drive",
            "สแกนแล้วรูปหายไหม",
            "หน้าชัดหลังเบลอ",
            "Google Photos Takeout",
            "กู้คืนรูปจากถังขยะ",
        ],
    },
    "en": {
        "topbar_btn": "📖 Guide",
        "title": "📖 PhotoOrganizerAI User Guide",
        "subtitle": "Interactive visual step-by-step guide • Multilingual • PDF Export & AI Search",
        "search_placeholder": "Ask AI e.g. \"delete iPhone photos\", \"connect Google Drive\", \"will scan delete photos?\"...",
        "search_btn": "✨ AI Search",
        "floating_search_btn": "🔍 AI Search",
        "floating_search_title": "✨ AI Guide Search (Cross-Language)",
        "matches_count_tpl": "{n} matches",
        "collapse_btn": "Minimize",
        "search_clear": "Clear",
        "pdf_btn": "📄 Save PDF / Print Guide",
        "close_btn": "Close",
        "toc_title": "Quick Contents",
        "ai_answer_title": "🤖 AI Help Summary",
        "ai_source_api": "AI API",
        "ai_source_offline": "Offline Smart Intent",
        "matched_sections": "Relevant Guide Sections",
        "no_results": "No exact match found — try keywords like iPhone, Google Drive, blur, trash, or USB.",
        "jump_prefix": "Open: ",
        "tip_label": "💡 Pro Tip",
        "print_footer": "PhotoOrganizerAI — Interactive Visual User Guide",
        "suggested_queries": [
            "delete iPhone photos",
            "connect Google Drive",
            "will scan delete photos",
            "bokeh portrait protection",
            "Google Photos Takeout",
            "restore from trash",
        ],
    },
    "zh": {
        "topbar_btn": "📖 指南",
        "title": "📖 PhotoOrganizerAI 使用指南",
        "subtitle": "图文分步教程 • 多语言同步 • 导出 PDF 与 AI 智能搜索",
        "search_placeholder": "向 AI 提问，例如「删除 iPhone 照片」「连接 Google Drive」「扫描会删原图吗」...",
        "search_btn": "✨ AI 搜索",
        "floating_search_btn": "🔍 AI 搜索",
        "floating_search_title": "✨ AI 指南搜索（跨语言）",
        "matches_count_tpl": "找到 {n} 项",
        "collapse_btn": "收起",
        "search_clear": "清除",
        "pdf_btn": "📄 导出 PDF / 打印指南",
        "close_btn": "关闭",
        "toc_title": "快速目录",
        "ai_answer_title": "🤖 AI 智能解答",
        "ai_source_api": "AI API",
        "ai_source_offline": "离线语义匹配",
        "matched_sections": "相关教程步骤",
        "no_results": "未找到匹配结果 — 可尝试搜索 iPhone、Google Drive、模糊、回收站或 USB。",
        "jump_prefix": "前往：",
        "tip_label": "💡 小贴士",
        "print_footer": "PhotoOrganizerAI — 图文使用指南",
        "suggested_queries": [
            "删除 iPhone 照片",
            "连接 Google Drive",
            "扫描会删原图吗",
            "人像背景虚化保护",
            "Google Photos Takeout",
            "回收站恢复照片",
        ],
    },
    "ja": {
        "topbar_btn": "📖 ガイド",
        "title": "📖 PhotoOrganizerAI 使い方ガイド",
        "subtitle": "図解ステップバイステップ • 多言語対応 • PDF保存＆AI検索",
        "search_placeholder": "AIに質問（例：「iPhone 写真を削除」「Google Drive 接続」「スキャンで写真は消える？」）...",
        "search_btn": "✨ AI検索",
        "floating_search_btn": "🔍 AI検索",
        "floating_search_title": "✨ AIガイド検索（多言語対応）",
        "matches_count_tpl": "{n}件一致",
        "collapse_btn": "折りたたむ",
        "search_clear": "クリア",
        "pdf_btn": "📄 PDF保存 / 印刷",
        "close_btn": "閉じる",
        "toc_title": "目次",
        "ai_answer_title": "🤖 AIヘルプ回答",
        "ai_source_api": "AI API",
        "ai_source_offline": "オフライン意図検索",
        "matched_sections": "関連ガイド手順",
        "no_results": "一致する項目が見つかりません — iPhone、Google Drive、ブレ、ゴミ箱、USBなどでお試しください。",
        "jump_prefix": "移動：",
        "tip_label": "💡 ヒント",
        "print_footer": "PhotoOrganizerAI — ビジュアルユーザーガイド",
        "suggested_queries": [
            "iPhone 写真を削除",
            "Google Drive 接続",
            "スキャンで写真は消える",
            "ボケ保護 ポートレート",
            "Google Photos Takeout",
            "ゴミ箱から復元",
        ],
    },
    "ko": {
        "topbar_btn": "📖 가이드",
        "title": "📖 PhotoOrganizerAI 사용 가이드",
        "subtitle": "시각적 단계별 안내 • 다국어 지원 • PDF 저장 및 AI 검색",
        "search_placeholder": "AI에게 질문하세요 (예: \"iPhone 사진 삭제\", \"Google Drive 연결\", \"스캔하면 사진이 삭제되나요?\")...",
        "search_btn": "✨ AI 검색",
        "floating_search_btn": "🔍 AI 검색",
        "floating_search_title": "✨ AI 가이드 검색 (다국어)",
        "matches_count_tpl": "{n}개 일치",
        "collapse_btn": "접기",
        "search_clear": "지우기",
        "pdf_btn": "📄 PDF 저장 / 인쇄",
        "close_btn": "닫기",
        "toc_title": "빠른 목차",
        "ai_answer_title": "🤖 AI 도우미 요약",
        "ai_source_api": "AI API",
        "ai_source_offline": "오프라인 스마트 검색",
        "matched_sections": "관련 단계",
        "no_results": "일치하는 항목이 없습니다 — iPhone, Google Drive, 흐림, 휴지통, USB 등으로 검색해 보세요.",
        "jump_prefix": "이동: ",
        "tip_label": "💡 팁",
        "print_footer": "PhotoOrganizerAI — 비주얼 사용자 가이드",
        "suggested_queries": [
            "iPhone 사진 삭제",
            "Google Drive 연결",
            "스캔하면 사진이 삭제되나요",
            "보케 인물 보호",
            "Google Photos Takeout",
            "휴지통 복원",
        ],
    },
    "es": {
        "topbar_btn": "📖 Guía",
        "title": "📖 Guía visual de PhotoOrganizerAI",
        "subtitle": "Guía paso a paso con diagramas • Multilingüe • Exportar PDF y Búsqueda IA",
        "search_placeholder": "Pregunta a la IA (ej. \"borrar fotos iPhone\", \"conectar Google Drive\", \"¿se borran fotos al escanear?\")...",
        "search_btn": "✨ Buscar IA",
        "floating_search_btn": "🔍 Buscar IA",
        "floating_search_title": "✨ Búsqueda IA (Multilingüe)",
        "matches_count_tpl": "{n} coincidencias",
        "collapse_btn": "Minimizar",
        "search_clear": "Limpiar",
        "pdf_btn": "📄 Guardar PDF / Imprimir",
        "close_btn": "Cerrar",
        "toc_title": "Índice rápido",
        "ai_answer_title": "🤖 Respuesta del asistente IA",
        "ai_source_api": "API IA",
        "ai_source_offline": "Búsqueda inteligente sin conexión",
        "matched_sections": "Secciones relacionadas",
        "no_results": "No se encontraron resultados — prueba con iPhone, Google Drive, borrosas, papelera o USB.",
        "jump_prefix": "Ir a: ",
        "tip_label": "💡 Consejo",
        "print_footer": "PhotoOrganizerAI — Guía visual de usuario",
        "suggested_queries": [
            "borrar fotos iPhone",
            "conectar Google Drive",
            "se borran fotos al escanear",
            "proteccion bokeh",
            "Google Photos Takeout",
            "restaurar papelera",
        ],
    },
    "fr": {
        "topbar_btn": "📖 Guide",
        "title": "📖 Guide visuel PhotoOrganizerAI",
        "subtitle": "Guide illustré étape par étape • Multilingue • Export PDF et Recherche IA",
        "search_placeholder": "Demandez à l'IA (ex. \"supprimer photos iPhone\", \"connecter Google Drive\", \"le scan efface-t-il mes photos ?\")...",
        "search_btn": "✨ Recherche IA",
        "floating_search_btn": "🔍 Recherche IA",
        "floating_search_title": "✨ Recherche IA (Multilingue)",
        "matches_count_tpl": "{n} résultats",
        "collapse_btn": "Réduire",
        "search_clear": "Effacer",
        "pdf_btn": "📄 Enregistrer PDF / Imprimer",
        "close_btn": "Fermer",
        "toc_title": "Sommaire rapide",
        "ai_answer_title": "🤖 Réponse de l'assistant IA",
        "ai_source_api": "API IA",
        "ai_source_offline": "Recherche sémantique hors ligne",
        "matched_sections": "Étapes correspondantes",
        "no_results": "Aucun résultat exact — essayez iPhone, Google Drive, flou, corbeille ou USB.",
        "jump_prefix": "Aller à : ",
        "tip_label": "💡 Astuce",
        "print_footer": "PhotoOrganizerAI — Guide utilisateur illustré",
        "suggested_queries": [
            "supprimer photos iPhone",
            "connecter Google Drive",
            "le scan efface-t-il mes photos",
            "protection bokeh",
            "Google Photos Takeout",
            "restaurer corbeille",
        ],
    },
    "de": {
        "topbar_btn": "📖 Anleitung",
        "title": "📖 PhotoOrganizerAI Benutzerhandbuch",
        "subtitle": "Visuelle Schritt-für-Schritt-Anleitung • Mehrsprachig • PDF-Export & KI-Suche",
        "search_placeholder": "KI fragen (z. B. \"iPhone Fotos löschen\", \"Google Drive verbinden\", \"löscht der Scan meine Fotos?\")...",
        "search_btn": "✨ KI-Suche",
        "floating_search_btn": "🔍 KI-Suche",
        "floating_search_title": "✨ KI-Suche (Mehrsprachig)",
        "matches_count_tpl": "{n} Treffer",
        "collapse_btn": "Minimieren",
        "search_clear": "Leeren",
        "pdf_btn": "📄 Als PDF speichern / Drucken",
        "close_btn": "Schließen",
        "toc_title": "Schnellübersicht",
        "ai_answer_title": "🤖 KI-Hilfe Zusammenfassung",
        "ai_source_api": "KI-API",
        "ai_source_offline": "Offline-Intelligenzsuche",
        "matched_sections": "Passende Abschnitte",
        "no_results": "Keine Treffer — versuchen Sie iPhone, Google Drive, unscharf, Papierkorb oder USB.",
        "jump_prefix": "Öffnen: ",
        "tip_label": "💡 Tipp",
        "print_footer": "PhotoOrganizerAI — Visuelles Benutzerhandbuch",
        "suggested_queries": [
            "iPhone Fotos löschen",
            "Google Drive verbinden",
            "löscht der Scan meine Fotos",
            "Bokeh Schutz",
            "Google Photos Takeout",
            "Papierkorb wiederherstellen",
        ],
    },
}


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

GUIDE_SECTIONS_I18N: dict[str, list[dict[str, Any]]] = {
    "th": [
        {
            "id": "scan_modes",
            "badge": "ขั้นตอนที่ 1",
            "title": "การเลือกโฟลเดอร์และโหมดสแกน (In-Place / Copy / Move)",
            "summary": "เลือกโฟลเดอร์รูปภาพในเครื่อง, USB/SSD หรือคลาวด์ และเลือกโหมดการจัดการไฟล์ที่ปลอดภัยที่สุดตามความต้องการ",
            "jump_label": "ไปที่แท็บคัดแยก (Scan)",
            "steps": [
                {"num": "1", "title": "เลือกโฟลเดอร์รูปภาพ", "desc": "กดปุ่ม '📂 เลือก' หรือแตะโฟลเดอร์ด่วน (กล้อง, ภาพหน้าจอ, ดาวน์โหลด) ระบบจะสแกนรูปในโฟลเดอร์ย่อยทั้งหมดและข้ามไฟล์วิดีโอทุกสกุลอัตโนมัติ"},
                {"num": "2", "title": "เลือกโหมดสแกนให้เหมาะกับงาน", "desc": "• In-Place (แนะนำ): สแกนตรงที่เดิม ไม่กินพื้นที่เพิ่ม ไม่แตะไฟล์ต้นฉบับจนกว่าคุณจะกดลบ\n• Copy: คัดลอกรูปที่คัดแยกไปยังโฟลเดอร์ปลายทาง โดยเก็บต้นฉบับไว้ครบ 100%\n• Move: ย้ายไฟล์ไปยังโฟลเดอร์หมวดหมู่ปลายทางโดยตรง"},
                {"num": "3", "title": "เริ่มสแกน หยุดชั่วคราว และทำต่อได้ตลอด", "desc": "กด '▶ เริ่มสแกน' ระบบจะบันทึกแคชลง SQLite (cache.db) แบบเรียลไทม์ หากหยุดชั่วคราวหรือปิดแอป สามารถกด '▶ ทำต่อ' ได้ทันทีโดยไม่ต้องวิเคราะห์รูปเดิมซ้ำ"},
            ],
            "tip": "สแกนในโหมด In-Place หรือ Copy จะไม่ลบไฟล์ต้นฉบับของคุณโดยอัตโนมัติ ปลอดภัย 100%!",
        },
        {
            "id": "ai_settings",
            "badge": "ขั้นตอนที่ 2",
            "title": "ตั้งค่า AI ตรวจภาพเบลอ / หลับตา / ภาพซ้ำ / Burst Sets & ปกป้อง Bokeh",
            "summary": "เลือกเปิดเฉพาะงาน AI ที่ต้องการ ปรับระดับความเข้มงวดของภาพเบลอ และให้ AI ช่วยเลือกรูปที่ดีที่สุดในแต่ละช็อต",
            "jump_label": "ปรับตั้งค่า AI",
            "steps": [
                {"num": "1", "title": "เลือกงาน AI แบบแยกส่วนได้ (Modular Tasks)", "desc": "ติ๊กเลือกเฉพาะงานที่ต้องการ: (1) ตรวจภาพเบลอและหลับตา, (2) หาภาพซ้ำเป๊ะ/ใกล้เคียง, (3) จัดกลุ่มช็อตต่อเนื่อง (Burst Sets) และเลือกรูปที่ดีที่สุด ⭐"},
                {"num": "2", "title": "ปรับความเข้มงวดของภาพเบลอและโหมดปกป้อง Bokeh", "desc": "เลื่อนแถบระดับความเข้มงวด (อ่อนโยน → เข้มงวด) ระบบปกป้อง Bokeh (หน้าชัดหลังเบลอ) จะตรวจโฟกัสที่ตัวแบบ/ใบหน้า เพื่อไม่ให้เผลอคัดภาพ Portrait สวยๆ เป็นภาพเบลอ"},
                {"num": "3", "title": "AI เลือกรูปดีที่สุด (Best Pick ⭐)", "desc": "สำหรับภาพที่ถ่ายรัวหลายใบในมุมเดียวกัน AI (Hybrid MUSIQ + MediaPipe) จะให้คะแนนความคมชัด ใบหน้า ดวงตา และองค์ประกอบ แล้วติดดาว ⭐ ให้ภาพที่ดีที่สุดโดยอัตโนมัติ"},
            ],
            "tip": "หากต้องการสแกนเร็วสุดๆ สำหรับหาภาพซ้ำอย่างเดียว ให้ติ๊กเฉพาะงานที่ 2 เพื่อข้ามโมเดลใบหน้าและจัดกลุ่ม",
        },
        {
            "id": "gallery_trash",
            "badge": "ขั้นตอนที่ 3",
            "title": "ตรวจผลใน Gallery และระบบถังขยะปลอดภัย 30 วัน",
            "summary": "ดูผลคัดแยกแบบเรียลไทม์ ซูมเปรียบเทียบภาพด้วยคีย์ลัด แล้วย้ายลงถังขยะ 30 วันหรือกู้คืนได้ทุกเมื่อ",
            "jump_label": "เปิดหน้าแกลเลอรี (Gallery)",
            "secondary_jump_label": "เปิดถังขยะ 30 วัน",
            "steps": [
                {"num": "1", "title": "ตรวจดูผลตามหมวดหมู่", "desc": "สลับดู 4 หมวดหลัก: 😵 เบลอ/หลับตา, ♊ ภาพซ้ำ, 🎞 กลุ่มช็อต (Review Sets) และ ⭐ รูปดีที่สุด (Best Picks) พร้อมติ๊กเลือก/ยกเลิกได้อิสระ"},
                {"num": "2", "title": "ซูมเต็มจอและคีย์ลัดบนคอมพิวเตอร์", "desc": "แตะที่รูปเพื่อซูมตรวจสอบรายละเอียด บน PC/Mac ใช้ลูกศร ← / → เลื่อนรูป, กด Space เพื่อติ๊กเลือก และ Esc เพื่อปิด"},
                {"num": "3", "title": "ถังขยะปลอดภัย 30 วัน และกู้คืนในคลิกเดียว", "desc": "ปุ่ม '🗑 ย้ายลงถังขยะ 30 วัน' จะเก็บรูปไว้ให้กู้คืนได้ 30 วันก่อนลบอัตโนมัติ หากเป็นไฟล์จาก Cloud Storage (rclone) ระบบจะย้ายลงถังขยะบนคลาวด์และกู้คืนให้ตรงกันด้วย"},
            ],
            "tip": "สามารถย้อนดูประวัติการสแกนเก่าทั้งหมดได้ที่แท็บ '🕘 ประวัติ (History)' และโหลดกลับมาตรวจต่อได้ทันที",
        },
        {
            "id": "connect_cloud",
            "badge": "ขั้นตอนที่ 4",
            "title": "เชื่อมต่อ iPhone/iPad (PhotoAI Send), USB/SSD, Wi-Fi/BT, WebDAV และ Cloud Storage",
            "summary": "ดึงรูปภาพจากทุกอุปกรณ์และคลาวด์เข้ามาสแกนในที่เดียว พร้อมรองรับการลบกลับไปยังอุปกรณ์และคลาวด์อย่างปลอดภัย",
            "jump_label": "เปิดแท็บเชื่อมต่อ (Connect)",
            "steps": [
                {"num": "1", "title": "iPhone / iPad ผ่าน PhotoAI Send & ทางลัดลบภาพ", "desc": "เปิดสวิตช์แชร์ Wi-Fi/LAN เพื่อรับรหัส PIN 6 หลักและ QR Code ใช้ทางลัด 'PhotoAI Send' ส่งรูปจาก iPhone/iPad เข้ามาสแกน และหลังคัดแยกเสร็จใช้ปุ่ม '🍎 ลบออกจากคลัง iPhone' เพื่อลบไฟล์ต้นฉบับใน Apple Photos"},
                {"num": "2", "title": "USB / SSD / Wi-Fi / Bluetooth & WebDAV (PC/Mac/NAS)", "desc": "เสียบแฟลชไดรฟ์ USB-C / External SSD แล้วเลือกไดรฟ์โดยตรง หรือดึงรูปข้ามเครื่องผ่าน Wi-Fi LAN, Bluetooth Direct และลิงก์ WebDAV/HTTP ของ PC/Mac/NAS"},
                {"num": "3", "title": "Cloud Storage (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "ติดตั้ง rclone อัตโนมัติใน 1 คลิก เชื่อมต่อบัญชีคลาวด์ผ่าน OAuth/Credentials เพื่อสแกนรูปทุกโฟลเดอร์ย่อย (ข้ามวิดีโอ) และซิงก์ย้ายลงถังขยะ/ลบไฟล์จริงบนคลาวด์ให้ทันที"},
                {"num": "4", "title": "Google Photos (โหมด Picker / Takeout)", "desc": "เนื่องจาก Google ยกเลิก Library API แบบอ่านทั้งคลังอัตโนมัติ ให้เลือก Google Photos เพื่อใช้ (1) ช่องทางเลือกรูปด่วนผ่าน Google Photos Web/Picker หรือ (2) ดาวน์โหลดทั้งคลังจาก Google Takeout แล้วเลือกโฟลเดอร์มาสแกนแบบ Recursive Image-Only (หมายเหตุ: ต้องกดลบในแอป Google Photos เอง)"},
            ],
            "tip": "ทุกระบบเชื่อมต่อจะกรองเฉพาะไฟล์รูปภาพ (JPG, PNG, HEIC, WebP, RAW ฯลฯ) และข้ามไฟล์วิดีโอทุกสกุลเพื่อประหยัดเวลาและพื้นที่",
        },
    ],
    "en": [
        {
            "id": "scan_modes",
            "badge": "Step 1",
            "title": "Folder Selection & Scan Modes (In-Place / Copy / Move)",
            "summary": "Choose any local, USB/SSD, or cloud folder and pick the safest file handling mode for your workflow.",
            "jump_label": "Go to Scan Tab",
            "steps": [
                {"num": "1", "title": "Pick Your Photo Folder", "desc": "Tap '📂 Choose' or a quick folder chip (Camera, Screenshots, Downloads). Subfolders are scanned recursively in Image-Only mode (all video formats are skipped automatically)."},
                {"num": "2", "title": "Choose a Safe Scan Mode", "desc": "• In-Place (Recommended): Scans directly with zero extra disk usage; originals stay untouched until you confirm delete.\n• Copy: Copies sorted photos into an output folder while keeping 100% of originals.\n• Move: Moves sorted files directly into output category folders."},
                {"num": "3", "title": "Start, Pause & Resume Anytime", "desc": "Tap '▶ Start'. Progress is continuously cached in SQLite (cache.db) so you can pause or restart the app and hit '▶ Resume' without re-analyzing processed photos."},
            ],
            "tip": "Scanning in In-Place or Copy mode never deletes your original photos automatically — you stay in full control!",
        },
        {
            "id": "ai_settings",
            "badge": "Step 2",
            "title": "AI Detection Settings (Blur / Closed Eyes / Duplicates / Burst Sets & Bokeh)",
            "summary": "Enable only the AI tasks you need, tune blur strictness, protect bokeh portraits, and let AI pick the sharpest shot.",
            "jump_label": "Open AI Settings",
            "steps": [
                {"num": "1", "title": "Modular AI Tasks", "desc": "Toggle individual tasks: (1) Blurry & Closed-Eyes detection, (2) Exact & Near Duplicate detection, (3) Burst Set grouping with automatic Best Pick ⭐."},
                {"num": "2", "title": "Blur Strictness & Bokeh Protection", "desc": "Adjust the Blur Strictness slider (Gentle → Strict). Built-in Bokeh protection checks subject/face sharpness so portraits with creamy blurred backgrounds are kept safely."},
                {"num": "3", "title": "Hybrid AI Best Pick ⭐", "desc": "For burst shots taken seconds apart, Hybrid MUSIQ + MediaPipe scoring evaluates focus, faces, eyes, and framing to star ⭐ the winning shot automatically."},
            ],
            "tip": "Need the fastest duplicate cleanup? Enable only Task 2 to skip face and burst models.",
        },
        {
            "id": "gallery_trash",
            "badge": "Step 3",
            "title": "Gallery Review & 30-Day Safe Trash",
            "summary": "Inspect AI results in real time, zoom with keyboard shortcuts, and safely move unwanted photos to 30-Day Trash.",
            "jump_label": "Open Gallery",
            "secondary_jump_label": "Open 30-Day Trash",
            "steps": [
                {"num": "1", "title": "Review by Category", "desc": "Switch between 4 categories: 😵 Blurry/Closed Eyes, ♊ Duplicates, 🎞 Review Sets, and ⭐ Best Picks. Check or uncheck any photo before taking action."},
                {"num": "2", "title": "Fullscreen Lightbox & Shortcuts", "desc": "Click any photo to zoom in. On desktop, use ← / → to step, Space to toggle selection, and Esc to close."},
                {"num": "3", "title": "30-Day Safe Trash & 1-Click Restore", "desc": "Tap '🗑 Move to 30-Day Trash' to keep deleted files recoverable for 30 days. For rclone Cloud Storage files, trash and restore sync directly with your cloud."},
            ],
            "tip": "Visit the '🕘 History' tab anytime to search past scan sessions and reload results immediately.",
        },
        {
            "id": "connect_cloud",
            "badge": "Step 4",
            "title": "Connect iPhone/iPad (PhotoAI Send), USB/SSD, Wi-Fi/BT, WebDAV & Cloud Storage",
            "summary": "Bring photos from every device and cloud provider into one unified workflow.",
            "jump_label": "Open Connect Tab",
            "steps": [
                {"num": "1", "title": "iPhone / iPad via PhotoAI Send & iOS Delete Shortcut", "desc": "Enable Wi-Fi/LAN sharing to get your 6-digit PIN & QR code. Send photos with the 'PhotoAI Send' shortcut, then use '🍎 Delete from iPhone Library' in Gallery to remove unwanted originals from Apple Photos."},
                {"num": "2", "title": "USB / SSD, Wi-Fi LAN, Bluetooth & PC/Mac/NAS WebDAV", "desc": "Connect USB-C drives/SSDs directly, pair nearby devices over Wi-Fi/Bluetooth Direct, or pull folders from PC/Mac/NAS via WebDAV/HTTP."},
                {"num": "3", "title": "Cloud Storage (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "Auto-install rclone in 1 click, sign in via OAuth/Credentials, scan all image subfolders recursively (skipping videos), and sync Trash/Delete directly to the cloud."},
                {"num": "4", "title": "Google Photos (Picker / Takeout Mode)", "desc": "Because Google deprecated automatic full-library read via Library API, use Google Photos in Connect via (1) Quick Picker / Web import or (2) full-library Google Takeout folder scan in Recursive Image-Only mode. Note: Google blocks third-party direct deletion — delete originals in the Google Photos app."},
            ],
            "tip": "Every connection channel uses the Recursive Image-Only filter (JPG, PNG, HEIC, WebP, RAW, etc.) and automatically skips all video files.",
        },
    ],
    "zh": [
        {
            "id": "scan_modes",
            "badge": "步骤 1",
            "title": "选择文件夹与扫描模式（原地 / 复制 / 移动）",
            "summary": "选择本地、USB/SSD 或云端文件夹，并选择最安全的文件整理方式。",
            "jump_label": "前往扫描页 (Scan)",
            "steps": [
                {"num": "1", "title": "选择照片文件夹", "desc": "点击「📂 选择」或快捷文件夹标签，系统会自动递归扫描所有子文件夹中的图片，并跳过全部视频文件。"},
                {"num": "2", "title": "选择整理模式", "desc": "• 原地扫描 (In-Place，推荐)：不占额外空间，未确认删除前不改动原图。\n• 复制 (Copy)：将分类结果复制到输出目录，100% 保留原图。\n• 移动 (Move)：直接将照片移动到分类输出目录。"},
                {"num": "3", "title": "随时暂停与续扫", "desc": "点击「▶ 开始」后进度实时写入 SQLite 缓存，暂停或重启应用后点击「▶ 继续」即可无缝续扫。"},
            ],
            "tip": "使用原地或复制模式扫描绝不会自动删除原图，完全安全！",
        },
        {
            "id": "ai_settings",
            "badge": "步骤 2",
            "title": "AI 模糊/闭眼/重复/连拍分组与背景虚化保护设置",
            "summary": "按需勾选 AI 任务、调节模糊检测严格度，并自动保护人像虚化 (Bokeh) 照片。",
            "jump_label": "调整 AI 设置",
            "steps": [
                {"num": "1", "title": "模块化 AI 任务", "desc": "可自由勾选：(1) 模糊与闭眼检测，(2) 完全/相似重复图检测，(3) 连拍分组与最佳照片 ⭐ 推荐。"},
                {"num": "2", "title": "模糊严格度与虚化保护", "desc": "拖动严格度滑块调节阈值；内置 Bokeh 保护会检测主体与人脸清晰度，避免误判背景虚化人像。"},
                {"num": "3", "title": "AI 智能选最佳 ⭐", "desc": "通过混合 MUSIQ + MediaPipe 综合评估清晰度、表情与睁眼状态，自动为连拍组标出最佳照片 ⭐。"},
            ],
            "tip": "只想快速去重时，仅勾选任务 2 即可大幅提速。",
        },
        {
            "id": "gallery_trash",
            "badge": "步骤 3",
            "title": "图库审核与 30 天安全回收站",
            "summary": "实时预览分类结果，大图缩放对比，支持 30 天内一键恢复误删照片。",
            "jump_label": "打开图库 (Gallery)",
            "secondary_jump_label": "打开 30 天回收站",
            "steps": [
                {"num": "1", "title": "按分类审核照片", "desc": "在 😵 模糊/闭眼、♊ 重复、🎞 连拍组、⭐ 最佳照片四个分类间切换并勾选处理。"},
                {"num": "2", "title": "全屏缩放与快捷键", "desc": "点击图片放大查看细节；电脑端支持 ← / → 切换、空格键勾选、Esc 关闭。"},
                {"num": "3", "title": "30 天安全回收站", "desc": "移入回收站的照片可保留 30 天随时一键还原；云盘 (rclone) 文件同样支持云端回收与还原同步。"},
            ],
            "tip": "可在「🕘 历史记录」随时搜索并重新打开以往扫描结果。",
        },
        {
            "id": "connect_cloud",
            "badge": "步骤 4",
            "title": "连接 iPhone/iPad (PhotoAI Send)、USB/SSD、Wi-Fi/蓝牙、WebDAV 与云存储",
            "summary": "跨设备与多云盘一站式导入扫描照片，并安全同步清理。",
            "jump_label": "打开连接页 (Connect)",
            "steps": [
                {"num": "1", "title": "iPhone / iPad（PhotoAI Send 快捷指令）", "desc": "开启局域网分享获取 6 位 PIN 与二维码，用 PhotoAI Send 快捷指令传图扫描；完成后在图库点击「🍎 从 iPhone 图库删除」同步清理原图。"},
                {"num": "2", "title": "USB/SSD、Wi-Fi、蓝牙与 WebDAV", "desc": "支持直接读取 USB-C 移动硬盘、Wi-Fi/蓝牙直连传输，以及通过 WebDAV/HTTP 拉取 PC/Mac/NAS 照片。"},
                {"num": "3", "title": "多云盘直连（Google Drive / OneDrive / iCloud / Dropbox / pCloud / Box）", "desc": "一键安装 rclone 并通过 OAuth 登录，递归扫描云盘图片并同步移入回收站或删除。"},
                {"num": "4", "title": "Google Photos（Picker / Takeout 模式）", "desc": "因 Google 已停用全库自动读取 Library API，可通过 (1) Google Photos 网页/选择器快速导入，或 (2) 选择 Google Takeout 导出文件夹进行全库纯图片递归扫描（注意：Google 不允许第三方直接删云端原图，需在 Google Photos 应用内手动删除）。"},
            ],
            "tip": "所有连接方式均自动启用纯图片过滤，自动跳过所有视频格式。",
        },
    ],
    "ja": [
        {
            "id": "scan_modes",
            "badge": "ステップ 1",
            "title": "フォルダ選択とスキャンモード（そのまま / コピー / 移動）",
            "summary": "端末内・USB/SSD・クラウドのフォルダを選び、安全な整理モードでスキャンします。",
            "jump_label": "スキャンタブを開く",
            "steps": [
                {"num": "1", "title": "写真フォルダを選択", "desc": "「📂 選択」またはクイックフォルダから指定します。サブフォルダも含め画像のみを再帰スキャンし、動画はすべて自動スキップされます。"},
                {"num": "2", "title": "スキャンモードを選択", "desc": "• In-Place（推奨）：容量を消費せず元の場所で解析。削除を確定するまで元ファイルは安全です。\n• Copy：元写真を100%残したまま出力先へコピー。\n• Move：分類フォルダへ直接移動します。"},
                {"num": "3", "title": "一時停止と再開（SQLiteキャッシュ）", "desc": "「▶ 開始」で解析結果がリアルタイム保存され、中断しても「▶ 再開」から続きを実行できます。"},
            ],
            "tip": "In-Place または Copy モードでは、確認なしに元写真が消えることはありません。",
        },
        {
            "id": "ai_settings",
            "badge": "ステップ 2",
            "title": "AI設定（ブレ / 目つぶり / 重複 / 連写セット＆ボケ保護）",
            "summary": "必要なAI機能だけを有効にし、ブレ判定の厳しさやポートレートのボケ保護を調整できます。",
            "jump_label": "AI設定を開く",
            "steps": [
                {"num": "1", "title": "必要なAIタスクを選択", "desc": "(1) ブレ・目つぶり検出、(2) 完全・類似重複検出、(3) 連写グループ化＆ベストショット ⭐ 選定を個別にオン/オフ可能。"},
                {"num": "2", "title": "ブレ強度とボケ（Bokeh）保護", "desc": "スライダーで厳しさを調整できます。ボケ保護により背景がぼけたポートレート写真の誤検出を防ぎます。"},
                {"num": "3", "title": "AIベストショット選定 ⭐", "desc": "ハイブリッド MUSIQ + MediaPipe 評価でピント・表情・構図を判定し、最良の1枚に ⭐ を付けます。"},
            ],
            "tip": "重複削除だけを高速に行いたい場合は、タスク2のみオンにしてください。",
        },
        {
            "id": "gallery_trash",
            "badge": "ステップ 3",
            "title": "ギャラリー確認と30日間安全ゴミ箱",
            "summary": "結果をリアルタイムで確認し、拡大比較のうえ30日間復元可能なゴミ箱へ移動できます。",
            "jump_label": "ギャラリーを開く",
            "secondary_jump_label": "30日間ゴミ箱を開く",
            "steps": [
                {"num": "1", "title": "カテゴリ別に確認", "desc": "😵 ブレ/目つぶり、♊ 重複、🎞 連写セット、⭐ ベストショットを切り替えてチェック選択できます。"},
                {"num": "2", "title": "全画面ズーム＆ショートカット", "desc": "写真をタップして拡大。PCでは ← / → で移動、Space で選択、Esc で閉じられます。"},
                {"num": "3", "title": "30日間ゴミ箱とワンクリック復元", "desc": "削除前に30日間安全に保管され、いつでも元に戻せます。rclone クラウドのファイルもクラウド側ゴミ箱と同期します。"},
            ],
            "tip": "「🕘 履歴」タブから過去のスキャン結果をいつでも検索・再表示できます。",
        },
        {
            "id": "connect_cloud",
            "badge": "ステップ 4",
            "title": "iPhone/iPad (PhotoAI Send)・USB/SSD・Wi-Fi/BT・WebDAV・クラウド連携",
            "summary": "あらゆるデバイスやクラウドストレージの写真をまとめて安全に整理できます。",
            "jump_label": "接続タブを開く",
            "steps": [
                {"num": "1", "title": "iPhone / iPad（PhotoAI Send＆削除ショートカット）", "desc": "Wi-Fi/LAN共有をオンにして6桁PINとQRコードを表示。PhotoAI Sendで写真を取り込み、整理後は「🍎 iPhoneライブラリから削除」で元写真を削除できます。"},
                {"num": "2", "title": "USB/SSD・Wi-Fi・Bluetooth・WebDAV", "desc": "USB-C外付けSSDの直接選択、Wi-Fi/Bluetoothダイレクト転送、PC/Mac/NASのWebDAV取得に対応します。"},
                {"num": "3", "title": "クラウドストレージ（Google Drive / OneDrive / iCloud / Dropbox / pCloud / Box）", "desc": "rcloneをワンクリック導入し、OAuth連携で全サブフォルダの画像をスキャン＆ゴミ箱/削除を同期できます。"},
                {"num": "4", "title": "Google Photos（Picker / Takeout モード）", "desc": "GoogleのLibrary API全庫自動読取廃止に伴い、(1) Google Photos Web/Pickerから素早く選択取込、または (2) Google Takeoutフォルダの画像のみ再帰スキャンに対応します（※Google Photos上の削除はGoogle Photosアプリから手動で行ってください）。"},
            ],
            "tip": "すべての連携経路で動画は自動除外され、静止画（JPG/PNG/HEIC/RAW等）のみ処理されます。",
        },
    ],
    "ko": [
        {
            "id": "scan_modes",
            "badge": "1단계",
            "title": "폴더 선택 및 스캔 모드 (제자리 / 복사 / 이동)",
            "summary": "기기, USB/SSD 또는 클라우드 폴더를 선택하고 가장 안전한 정리 모드를 고르세요.",
            "jump_label": "스캔 탭으로 이동",
            "steps": [
                {"num": "1", "title": "사진 폴더 선택", "desc": "'📂 선택' 또는 빠른 폴더 칩을 누르세요. 모든 하위 폴더에서 이미지만 재귀 스캔하며 동영상은 자동으로 건너뜁니다."},
                {"num": "2", "title": "스캔 모드 선택", "desc": "• In-Place (권장): 추가 저장공간 없이 원본 위치에서 안전하게 스캔합니다.\n• Copy: 원본을 100% 유지하면서 분류 폴더로 복사합니다.\n• Move: 분류 폴더로 직접 이동합니다."},
                {"num": "3", "title": "언제든 일시정지 및 이어하기", "desc": "SQLite 캐시에 진행 상황이 실시간 저장되어 앱을 닫아도 '▶ 재개'로 바로 이어서 스캔할 수 있습니다."},
            ],
            "tip": "In-Place 또는 Copy 모드에서는 사용자가 직접 확인하기 전까지 원본 사진이 삭제되지 않습니다.",
        },
        {
            "id": "ai_settings",
            "badge": "2단계",
            "title": "AI 감지 설정 (흐림 / 눈감음 / 중복 / 연사 그룹 & 보케 보호)",
            "summary": "원하는 AI 작업만 켜고 흐림 민감도와 인물 보케 보호 기능을 조정하세요.",
            "jump_label": "AI 설정 열기",
            "steps": [
                {"num": "1", "title": "모듈형 AI 작업", "desc": "(1) 흐림/눈감음 감지, (2) 완전/유사 중복 감지, (3) 연사 묶음 및 베스트 컷 ⭐ 선정을 개별 선택할 수 있습니다."},
                {"num": "2", "title": "흐림 강도 및 보케(Bokeh) 보호", "desc": "슬라이더로 민감도를 조절하세요. 보케 보호 기능이 피사체/얼굴 선명도를 확인해 배경 흐림 인물 사진을 안전하게 지켜줍니다."},
                {"num": "3", "title": "AI 베스트 컷 추천 ⭐", "desc": "하이브리드 MUSIQ + MediaPipe 점수로 초점과 표정을 평가해 최고의 사진에 ⭐ 표시를 자동으로 붙입니다."},
            ],
            "tip": "중복 사진만 빠르게 정리하려면 작업 2만 선택하면 훨씬 빠르게 완료됩니다.",
        },
        {
            "id": "gallery_trash",
            "badge": "3단계",
            "title": "갤러리 검토 및 30일 안전 휴지통",
            "summary": "실시간 분류 결과를 확대 비교하고, 30일간 복원 가능한 휴지통으로 안전하게 정리하세요.",
            "jump_label": "갤러리 열기",
            "secondary_jump_label": "30일 휴지통 열기",
            "steps": [
                {"num": "1", "title": "카테고리별 검토", "desc": "😵 흐림/눈감음, ♊ 중복, 🎞 연사 세트, ⭐ 베스트 컷 탭을 오가며 원하는 사진만 체크하세요."},
                {"num": "2", "title": "전체화면 줌 및 단축키", "desc": "사진을 눌러 확대할 수 있으며, PC에서는 ← / → 이동, Space 선택, Esc 닫기를 지원합니다."},
                {"num": "3", "title": "30일 휴지통 및 원클릭 복원", "desc": "휴지통으로 보낸 사진은 30일간 언제든 복원할 수 있으며 rclone 클라우드 파일도 클라우드 휴지통과 동기화됩니다."},
            ],
            "tip": "'🕘 기록' 탭에서 이전 스캔 내역을 검색하고 즉시 다시 불러올 수 있습니다.",
        },
        {
            "id": "connect_cloud",
            "badge": "4단계",
            "title": "iPhone/iPad (PhotoAI Send), USB/SSD, Wi-Fi/BT, WebDAV 및 클라우드 연결",
            "summary": "모든 기기와 클라우드 저장소의 사진을 한곳에서 불러와 스캔하세요.",
            "jump_label": "연결 탭 열기",
            "steps": [
                {"num": "1", "title": "iPhone / iPad (PhotoAI Send & 삭제 단축어)", "desc": "Wi-Fi/LAN 공유를 켜 6자리 PIN과 QR 코드를 확인하고 PhotoAI Send로 사진을 전송하세요. 정리 후 갤러리에서 '🍎 iPhone 보관함에서 삭제' 버튼으로 원본을 정리할 수 있습니다."},
                {"num": "2", "title": "USB/SSD, Wi-Fi, 블루투스 & WebDAV", "desc": "USB-C 외장 SSD를 바로 선택하거나 Wi-Fi/블루투스 직접 전송 및 PC/Mac/NAS WebDAV를 지원합니다."},
                {"num": "3", "title": "클라우드 스토리지 (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "원클릭으로 rclone을 설치하고 OAuth 연결 후 모든 하위 폴더 이미지를 스캔 및 휴지통/삭제 동기화할 수 있습니다."},
                {"num": "4", "title": "Google Photos (Picker / Takeout 모드)", "desc": "Google이 전체 라이브러리 자동 읽기 Library API를 중단했으므로 (1) 웹/피커 빠른 가져오기 또는 (2) Google Takeout 폴더의 이미지 전용 재귀 스캔을 사용하세요. (참고: Google Photos 원본 삭제는 Google Photos 앱에서 직접 해야 합니다.)"},
            ],
            "tip": "모든 연결 방식에서 동영상은 자동 제외되고 이미지 파일만 안전하게 처리됩니다.",
        },
    ],
    "es": [
        {
            "id": "scan_modes",
            "badge": "Paso 1",
            "title": "Selección de carpeta y modos de escaneo (In-Place / Copiar / Mover)",
            "summary": "Elige cualquier carpeta local, USB/SSD o en la nube y selecciona el modo más seguro.",
            "jump_label": "Ir a Escanear",
            "steps": [
                {"num": "1", "title": "Elige tu carpeta de fotos", "desc": "Pulsa '📂 Elegir' o un acceso rápido. Todas las subcarpetas se escanean en modo Solo Imágenes (omite todos los vídeos)."},
                {"num": "2", "title": "Selecciona el modo de escaneo", "desc": "• In-Place (Recomendado): Sin copiar archivos ni usar espacio extra; los originales no se tocan.\n• Copy: Copia las fotos clasificadas conservando el 100% de originales.\n• Move: Mueve directamente a las carpetas de salida."},
                {"num": "3", "title": "Pausar y reanudar cuando quieras", "desc": "El progreso se guarda en caché SQLite para reanudar sin volver a analizar fotos ya procesadas."},
            ],
            "tip": "Los modos In-Place y Copy nunca eliminan tus fotos originales automáticamente.",
        },
        {
            "id": "ai_settings",
            "badge": "Paso 2",
            "title": "Ajustes de IA (Desenfoque / Ojos cerrados / Duplicados / Ráfagas y Bokeh)",
            "summary": "Activa solo las tareas de IA necesarias y protege tus retratos con fondo desenfocado (Bokeh).",
            "jump_label": "Abrir ajustes de IA",
            "steps": [
                {"num": "1", "title": "Tareas modulares de IA", "desc": "Activa (1) Borrosas/Ojos cerrados, (2) Duplicados exactos y similares, (3) Grupos de ráfaga y Mejor Toma ⭐."},
                {"num": "2", "title": "Nivel de desenfoque y protección Bokeh", "desc": "Ajusta el deslizador de rigor. La protección Bokeh verifica nitidez en sujeto/rostro para conservar retratos con bokeh."},
                {"num": "3", "title": "Mejor Foto automática ⭐", "desc": "La puntuación híbrida MUSIQ + MediaPipe elige y marca con ⭐ la mejor toma de cada ráfaga."},
            ],
            "tip": "Para limpiar solo duplicados a máxima velocidad, activa únicamente la Tarea 2.",
        },
        {
            "id": "gallery_trash",
            "badge": "Paso 3",
            "title": "Revisión en Galería y Papelera Segura de 30 días",
            "summary": "Compara fotos con zoom y envíalas a la papelera de 30 días con restauración en 1 clic.",
            "jump_label": "Abrir Galería",
            "secondary_jump_label": "Abrir Papelera 30 días",
            "steps": [
                {"num": "1", "title": "Revisa por categoría", "desc": "Cambia entre 😵 Borrosas, ♊ Duplicados, 🎞 Ráfagas y ⭐ Mejores Tomas y marca solo lo que desees limpiar."},
                {"num": "2", "title": "Zoom y atajos de teclado", "desc": "Toca una foto para ampliar. En PC/Mac usa ← / → para navegar, Espacio para seleccionar y Esc para cerrar."},
                {"num": "3", "title": "Papelera de 30 días y restauración", "desc": "Mueve archivos a la Papelera de 30 días para recuperarlos en cualquier momento; también sincroniza la papelera en la nube (rclone)."},
            ],
            "tip": "Consulta la pestaña '🕘 Historial' para reabrir escaneos anteriores al instante.",
        },
        {
            "id": "connect_cloud",
            "badge": "Paso 4",
            "title": "Conectar iPhone/iPad (PhotoAI Send), USB/SSD, Wi-Fi/BT, WebDAV y Nube",
            "summary": "Importa y analiza fotos desde cualquier dispositivo o servicio en la nube.",
            "jump_label": "Abrir Conectar",
            "steps": [
                {"num": "1", "title": "iPhone / iPad con PhotoAI Send", "desc": "Activa compartir Wi-Fi/LAN para obtener PIN de 6 dígitos y QR. Envía fotos con PhotoAI Send y borra originales en Apple Photos desde el botón '🍎 Eliminar de iPhone'."},
                {"num": "2", "title": "USB/SSD, Wi-Fi, Bluetooth y WebDAV", "desc": "Conecta discos USB-C/SSD o importa desde PC/Mac/NAS mediante Wi-Fi, Bluetooth Direct o WebDAV/HTTP."},
                {"num": "3", "title": "Cloud Storage (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "Instala rclone en 1 clic, conecta por OAuth y sincroniza escaneo, papelera y borrado real en la nube."},
                {"num": "4", "title": "Google Photos (Modo Picker / Takeout)", "desc": "Debido a que Google retiró la lectura automática total por Library API, usa (1) Google Photos Web/Picker para importar fotos rápidas o (2) selecciona tu carpeta descargada de Google Takeout para escanear en modo Recursive Image-Only (la eliminación en Google Photos debe hacerse desde la app de Google Photos)."},
            ],
            "tip": "Todas las fuentes omiten automáticamente los vídeos para ahorrar tiempo y espacio.",
        },
    ],
    "fr": [
        {
            "id": "scan_modes",
            "badge": "Étape 1",
            "title": "Choix du dossier et modes d'analyse (Sur place / Copier / Déplacer)",
            "summary": "Sélectionnez un dossier local, USB/SSD ou cloud et choisissez le mode le plus sûr.",
            "jump_label": "Aller à Scanner",
            "steps": [
                {"num": "1", "title": "Choisir le dossier photo", "desc": "Cliquez sur « 📂 Choisir » ou un dossier rapide. Les sous-dossiers sont analysés en mode Images uniquement (toutes les vidéos sont ignorées)."},
                {"num": "2", "title": "Choisir le mode d'analyse", "desc": "• Sur place (Recommandé) : zéro copie, aucun espace supplémentaire, originaux intacts.\n• Copier : copie les résultats triés tout en gardant 100 % des originaux.\n• Déplacer : déplace les fichiers vers les dossiers de catégories."},
                {"num": "3", "title": "Pause et reprise à tout moment", "desc": "La progression est enregistrée dans le cache SQLite pour reprendre sans tout recalculer."},
            ],
            "tip": "Les modes Sur place et Copier ne suppriment jamais automatiquement vos photos originales.",
        },
        {
            "id": "ai_settings",
            "badge": "Étape 2",
            "title": "Réglages IA (Flou / Yeux fermés / Doublons / Rafales et Bokeh)",
            "summary": "Activez uniquement les tâches IA utiles et protégez vos portraits avec flou d'arrière-plan (Bokeh).",
            "jump_label": "Ouvrir les réglages IA",
            "steps": [
                {"num": "1", "title": "Tâches IA modulaires", "desc": "Activez séparément (1) Flou & yeux fermés, (2) Doublons exacts/similaires, (3) Groupes de rafales et Meilleur Cliché ⭐."},
                {"num": "2", "title": "Sensibilité au flou et protection Bokeh", "desc": "Réglez le curseur de sévérité. La protection Bokeh vérifie la netteté du sujet/visage afin de conserver vos portraits."},
                {"num": "3", "title": "Sélection du meilleur cliché ⭐", "desc": "Le score hybride MUSIQ + MediaPipe attribue automatiquement une étoile ⭐ à la photo la plus nette de chaque rafale."},
            ],
            "tip": "Pour un nettoyage ultra-rapide des doublons uniquement, cochez seulement la Tâche 2.",
        },
        {
            "id": "gallery_trash",
            "badge": "Étape 3",
            "title": "Vérification dans la Galerie et Corbeille 30 jours",
            "summary": "Comparez les résultats en plein écran et supprimez en toute sécurité avec restauration sous 30 jours.",
            "jump_label": "Ouvrir la Galerie",
            "secondary_jump_label": "Ouvrir la Corbeille 30 jours",
            "steps": [
                {"num": "1", "title": "Vérifier par catégorie", "desc": "Parcourez 😵 Flou/Yeux fermés, ♊ Doublons, 🎞 Rafales et ⭐ Meilleurs Clichés puis cochez les photos à nettoyer."},
                {"num": "2", "title": "Zoom plein écran et raccourcis", "desc": "Touchez une photo pour zoomer. Sur ordinateur : ← / → naviguer, Espace sélectionner, Échap fermer."},
                {"num": "3", "title": "Corbeille 30 jours et restauration en 1 clic", "desc": "Les photos envoyées à la corbeille restent restaurables 30 jours ; la corbeille cloud (rclone) est synchronisée automatiquement."},
            ],
            "tip": "Retrouvez toutes vos analyses précédentes dans l'onglet « 🕘 Historique ».",
        },
        {
            "id": "connect_cloud",
            "badge": "Étape 4",
            "title": "Connecter iPhone/iPad (PhotoAI Send), USB/SSD, Wi-Fi/BT, WebDAV & Cloud",
            "summary": "Centralisez les photos de tous vos appareils et clouds dans un seul flux.",
            "jump_label": "Ouvrir Connecter",
            "steps": [
                {"num": "1", "title": "iPhone / iPad via PhotoAI Send", "desc": "Activez le partage Wi-Fi/LAN pour obtenir le code PIN à 6 chiffres et le QR. Envoyez via PhotoAI Send, puis supprimez sur Apple Photos avec le bouton « 🍎 Supprimer de l'iPhone »."},
                {"num": "2", "title": "USB/SSD, Wi-Fi, Bluetooth & WebDAV", "desc": "Branchez un SSD USB-C ou importez depuis PC/Mac/NAS en Wi-Fi, Bluetooth Direct ou WebDAV/HTTP."},
                {"num": "3", "title": "Cloud Storage (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "Installez rclone en 1 clic, connectez-vous en OAuth et synchronisez analyse, corbeille et suppression cloud."},
                {"num": "4", "title": "Google Photos (Mode Picker / Takeout)", "desc": "Google ayant retiré la lecture automatique complète de Library API, utilisez (1) l'import rapide Google Photos Web/Picker ou (2) l'analyse récursive Images uniquement d'un dossier Google Takeout (la suppression sur Google Photos doit être effectuée dans l'app Google Photos)."},
            ],
            "tip": "Tous les canaux filtrent uniquement les images et ignorent automatiquement les vidéos.",
        },
    ],
    "de": [
        {
            "id": "scan_modes",
            "badge": "Schritt 1",
            "title": "Ordnerwahl & Scan-Modi (In-Place / Kopieren / Verschieben)",
            "summary": "Wählen Sie einen lokalen, USB/SSD- oder Cloud-Ordner und den sichersten Dateimodus.",
            "jump_label": "Zum Scan-Tab",
            "steps": [
                {"num": "1", "title": "Foto-Ordner auswählen", "desc": "Klicken Sie auf „📂 Wählen“ oder einen Schnellordner. Unterordner werden im Nur-Bilder-Modus gescannt (alle Videos werden übersprungen)."},
                {"num": "2", "title": "Scan-Modus festlegen", "desc": "• In-Place (Empfohlen): Kein zusätzlicher Speicherbedarf, Originale bleiben unangetastet.\n• Kopieren: Kopiert sortierte Fotos und behält 100 % der Originale.\n• Verschieben: Verschiebt Dateien direkt in Zielordner."},
                {"num": "3", "title": "Jederzeit pausieren & fortsetzen", "desc": "Der Fortschritt wird im SQLite-Cache gespeichert, sodass Sie jederzeit nahtlos fortfahren können."},
            ],
            "tip": "Im In-Place- oder Kopier-Modus werden Ihre Originalfotos niemals automatisch gelöscht.",
        },
        {
            "id": "ai_settings",
            "badge": "Schritt 2",
            "title": "KI-Einstellungen (Unschärfe / Geschlossene Augen / Duplikate / Serien & Bokeh)",
            "summary": "Aktivieren Sie gezielt einzelne KI-Aufgaben und schützen Sie Porträts mit Hintergrundunschärfe (Bokeh).",
            "jump_label": "KI-Einstellungen öffnen",
            "steps": [
                {"num": "1", "title": "Modulare KI-Aufgaben", "desc": "Wählen Sie einzeln: (1) Unschärfe & geschlossene Augen, (2) Exakte & ähnliche Duplikate, (3) Serienbilder & Beste Aufnahme ⭐."},
                {"num": "2", "title": "Unschärfe-Strenge & Bokeh-Schutz", "desc": "Passen Sie den Regler an. Der Bokeh-Schutz prüft Motiv- und Gesichtsschärfe, damit Porträts erhalten bleiben."},
                {"num": "3", "title": "KI Best-Pick-Auswahl ⭐", "desc": "Hybrid MUSIQ + MediaPipe bewertet Schärfe, Gesichter und Augen und markiert das beste Foto automatisch mit ⭐."},
            ],
            "tip": "Für ultraschnelle Duplikatbereinigung aktivieren Sie einfach nur Aufgabe 2.",
        },
        {
            "id": "gallery_trash",
            "badge": "Schritt 3",
            "title": "Galerie-Prüfung & 30-Tage-Papierkorb",
            "summary": "Prüfen Sie Ergebnisse im Vollbild und nutzen Sie den 30-Tage-Papierkorb mit 1-Klick-Wiederherstellung.",
            "jump_label": "Galerie öffnen",
            "secondary_jump_label": "30-Tage-Papierkorb öffnen",
            "steps": [
                {"num": "1", "title": "Nach Kategorien prüfen", "desc": "Wechseln Sie zwischen 😵 Unscharf, ♊ Duplikate, 🎞 Serien und ⭐ Beste Aufnahmen und wählen Sie Dateien aus."},
                {"num": "2", "title": "Vollbild-Zoom & Tastenkürzel", "desc": "Tippen zum Zoomen. Am Desktop: ← / → blättern, Leertaste auswählen, Esc schließen."},
                {"num": "3", "title": "30-Tage-Papierkorb & Wiederherstellung", "desc": "Verschobene Fotos bleiben 30 Tage lang wiederherstellbar; Cloud-Dateien (rclone) werden synchronisiert."},
            ],
            "tip": "Im Tab „🕘 Verlauf“ können Sie frühere Scans jederzeit durchsuchen und erneut laden.",
        },
        {
            "id": "connect_cloud",
            "badge": "Schritt 4",
            "title": "iPhone/iPad (PhotoAI Send), USB/SSD, WLAN/BT, WebDAV & Cloud verbinden",
            "summary": "Importieren und scannen Sie Fotos von allen Geräten und Cloud-Diensten.",
            "jump_label": "Verbinden-Tab öffnen",
            "steps": [
                {"num": "1", "title": "iPhone / iPad via PhotoAI Send", "desc": "WLAN/LAN-Freigabe aktivieren für 6-stellige PIN & QR-Code. Fotos per PhotoAI Send übertragen und danach über „🍎 Aus iPhone-Mediathek löschen“ bereinigen."},
                {"num": "2", "title": "USB/SSD, WLAN, Bluetooth & WebDAV", "desc": "USB-C-Laufwerke direkt wählen oder Fotos von PC/Mac/NAS per WLAN, Bluetooth Direct oder WebDAV/HTTP abrufen."},
                {"num": "3", "title": "Cloud Storage (Google Drive, OneDrive, iCloud, Dropbox, pCloud, Box)", "desc": "rclone mit 1 Klick installieren, per OAuth verbinden und Scan sowie Papierkorb/Löschen direkt mit der Cloud synchronisieren."},
                {"num": "4", "title": "Google Photos (Picker- / Takeout-Modus)", "desc": "Da Google das automatische Auslesen der gesamten Bibliothek über die Library API eingestellt hat, nutzen Sie (1) Google Photos Web/Picker oder (2) den rekursiven Nur-Bilder-Scan eines Google-Takeout-Ordners (Löschen erfolgt direkt in der Google-Photos-App)."},
            ],
            "tip": "Alle Kanäle filtern strikt nach Bildern und überspringen sämtliche Videoformate.",
        },
    ],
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
