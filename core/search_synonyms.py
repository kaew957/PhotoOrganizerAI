# core/search_synonyms.py
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Optional

_LATIN_RE = re.compile(r"[a-zA-Z\u00C0-\u024F]")


def strip_latin_diacritics(text: str) -> str:
    """Strip combining diacritical marks from Latin characters while keeping Thai/CJK/Hangul intact."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFC", text or ""):
        if "\u00C0" <= ch <= "\u024F":
            decomposed = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in decomposed if unicodedata.category(c) != "Mn"))
        elif ch == "ß":
            out.append("ss")
        else:
            out.append(ch)
    return "".join(out)


def normalize_multilingual_text(text: str) -> str:
    """Lowercase, strip Latin diacritics (EN/FR/ES/DE), and compact intra-Thai/CJK/Hangul spaces."""
    s = strip_latin_diacritics((text or "").strip()).lower()
    s = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", s)
    s = re.sub(r"(?<=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])\s+(?=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _keyword_matches(q_norm: str, kw: str) -> bool:
    """Match intent keyword safely: word-boundary for Latin terms, substring for non-Latin scripts."""
    kw_norm = normalize_multilingual_text(kw)
    if not kw_norm:
        return False
    if _LATIN_RE.search(kw_norm) and re.fullmatch(r"[a-z0-9\s\-]+", kw_norm):
        return bool(re.search(rf"(?<!\w){re.escape(kw_norm)}(?!\w)", q_norm))
    return kw_norm in q_norm


def _is_pure_location_query(q_norm: str) -> bool:
    """Return True when the query matches a known place/landmark in places_data.json."""
    if not q_norm:
        return False
    data = load_places_data()
    q_compact = q_norm.replace(" ", "")
    for section in ("location_synonyms", "gps_landmarks", "gps_landmarks_exact", "district_aliases", "location_aliases"):
        mapping = data.get(section, {})
        if not isinstance(mapping, dict):
            continue
        for k in mapping.keys():
            kn = normalize_multilingual_text(k)
            if kn and (kn == q_norm or kn.replace(" ", "") == q_compact):
                return True
    return False

_PLACES_CACHE: Optional[dict[str, Any]] = None


def _resolve_places_data_path() -> Path:
    here = Path(__file__).resolve().parent / "places_data.json"
    if here.is_file():
        return here
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "core" / "places_data.json"
        if bundled.is_file():
            return bundled
    return here


def load_places_data() -> dict[str, Any]:
    global _PLACES_CACHE
    if _PLACES_CACHE is not None:
        return _PLACES_CACHE
    path = _resolve_places_data_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _PLACES_CACHE = data
            return _PLACES_CACHE
    except Exception:
        pass
    _PLACES_CACHE = {}
    return _PLACES_CACHE


LOCATION_SYNONYMS: dict[str, list[str]] = load_places_data().get("location_synonyms", {})

INTENT_SYNONYMS = {
    "blur": {
        "keywords": [
            "เบลอ", "มัว", "สั่น", "ไม่ชัด", "หลุดโฟกัส", "blur", "soft",
            "模糊", "虚焦", "手抖", "ぼけ", "ピンボケ", "ぶれ", "ブレ",
            "흐림", "흔들림", "borroso", "borrosa", "desenfocado",
            "flou", "floue", "unscharf", "verwackelt",
        ],
        "sql": "blur_type IN ('motion_blur', 'back_focus', 'soft_blur')",
        "sql_param": "blur_type IN (?, ?, ?)",
        "params": ["motion_blur", "back_focus", "soft_blur"],
    },
    "sharp_bokeh": {
        "keywords": [
            "หน้าชัดหลังเบลอ", "โบเก้", "bokeh", "ละลายหลัง", "พอร์ตเทรต",
            "背景虚化", "大光圈", "人像虚化", "ボケ", "背景ボケ", "玉ボケ",
            "아웃포커싱", "보케", "desenfocado fondo", "arrière-plan flou", "tiefenschärfe",
        ],
        "sql": "(blur_type IN ('bokeh', 'portrait_dof') OR bokeh_score >= 0.5)",
        "sql_param": "(blur_type IN (?, ?) OR bokeh_score >= ?)",
        "params": ["bokeh", "portrait_dof", 0.5],
    },
    "best_sharp": {
        "keywords": [
            "ชัด", "สวย", "คม", "คัดพิเศษ", "best pick", "sharp",
            "清晰", "锐利", "精选", "くっきり", "鮮明", "ベスト",
            "선명", "선명한", "베스트", "nítido", "nítida", "enfoque",
            "net", "nette", "précis", "scharf", "gestochen scharf",
        ],
        "sql": "blur_type = 'sharp'",
        "sql_param": "blur_type = ?",
        "params": ["sharp"],
    },
    "landscape": {
        "keywords": ["วิว", "ภูเขา", "ทะเล", "ท้องฟ้า", "ธรรมชาติ", "landscape", "风景", "風景", "풍경", "paisaje", "paysage", "landschaft"],
        "sql": "is_landscape_scene = 1",
        "sql_param": "is_landscape_scene = ?",
        "params": [1],
    },
    "smile_squint": {
        "keywords": [
            "ยิ้มตาหยี", "รูปยิ้มตาหยี", "รูปตาหยี", "ตาหยี", "รูปยิ้ม", "รอยยิ้ม", "ยิ้ม",
            "smile", "smiling", "squint", "微笑", "笑脸", "笑容",
            "笑顔", "スマイル", "미소", "웃음", "sonrisa", "sonriendo",
            "sourire", "souriant", "lächeln", "lächelnd",
        ],
        "sql": "(COALESCE(is_smiling_squint, 0) = 1 OR COALESCE(smile_score, 0.0) >= 0.45 OR (faces_detected >= 1 AND COALESCE(eyes_closed, 0) = 0 AND (blur_type IS NULL OR blur_type IN ('sharp', 'bokeh', 'portrait_dof'))))",
        "sql_param": "(COALESCE(is_smiling_squint, ?) = ? OR COALESCE(smile_score, ?) >= ? OR (faces_detected >= ? AND COALESCE(eyes_closed, ?) = ? AND (blur_type IS NULL OR blur_type IN (?, ?, ?))))",
        "params": [0, 1, 0.0, 0.45, 1, 0, 0, "sharp", "bokeh", "portrait_dof"],
    },
    "closed_eye": {
        "keywords": [
            "หลับตา", "ตาปิด", "closed eye", "eyes closed", "blink",
            "闭眼", "眨眼", "目つぶり", "目を閉じた", "눈 감음", "눈감은",
            "ojos cerrados", "yeux fermés", "geschlossene augen",
        ],
        "sql": "COALESCE(eyes_closed, 0) = 1",
        "sql_param": "COALESCE(eyes_closed, ?) = ?",
        "params": [0, 1],
    },
}

_NEGATIVE_FOCUS_KEYWORDS = ("ไม่ชัด", "ไม่คม", "ไม่สวย", "ไม่โฟกัส", "不清晰", "ピントが合っていない", "흐릿", "no nítido", "pas net", "nicht scharf")

def expand_location_terms(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    q_norm = normalize_multilingual_text(q)
    q_compact = q_norm.replace(" ", "")
    terms = {q, q_norm}
    places = load_places_data()
    all_maps: list[dict[str, Any]] = [
        places.get("location_synonyms", {}),
        places.get("location_aliases", {}),
        places.get("district_aliases", {}),
    ]
    for mapping in all_maps:
        if not isinstance(mapping, dict):
            continue
        for key, synonyms in mapping.items():
            key_norm = normalize_multilingual_text(key)
            if not key_norm:
                continue
            key_compact = key_norm.replace(" ", "")
            if (
                key_norm in q_norm
                or q_norm in key_norm
                or key_compact == q_compact
            ):
                terms.add(key.lower())
                terms.add(key_norm)
                if isinstance(synonyms, list):
                    for s in synonyms:
                        s_str = str(s).strip()
                        if s_str:
                            terms.add(s_str.lower())
                            terms.add(normalize_multilingual_text(s_str))
    return sorted(t for t in terms if t)

def _match_intent_keys(query: str) -> list[str]:
    q_norm = normalize_multilingual_text(query)
    if not q_norm or _is_pure_location_query(q_norm):
        return []
    # 1) เช็ก sharp_bokeh ก่อน เพราะคำว่า "หน้าชัดหลังเบลอ" มีทั้ง "ชัด" และ "เบลอ"
    if any(_keyword_matches(q_norm, kw) for kw in INTENT_SYNONYMS["sharp_bokeh"]["keywords"]):
        return ["sharp_bokeh"]

    matched: list[str] = []
    # 2) เช็ก blur และ negative keywords ก่อน best_sharp เพื่อไม่ให้ "ไม่ชัด" ชนกับ "ชัด"
    blur_matched = any(_keyword_matches(q_norm, kw) for kw in INTENT_SYNONYMS["blur"]["keywords"])
    has_negative_focus = blur_matched or any(_keyword_matches(q_norm, neg) for neg in _NEGATIVE_FOCUS_KEYWORDS)
    if blur_matched:
        matched.append("blur")

    for name, cfg in INTENT_SYNONYMS.items():
        if name in ("sharp_bokeh", "blur"):
            continue
        if name == "best_sharp" and has_negative_focus:
            continue
        if any(_keyword_matches(q_norm, kw) for kw in cfg["keywords"]):
            matched.append(name)
    return matched


def detect_intent_sql(query: str) -> list[str]:
    return [INTENT_SYNONYMS[name]["sql"] for name in _match_intent_keys(query)]


def detect_intent_sql_with_params(query: str) -> tuple[list[str], list]:
    clauses: list[str] = []
    params: list = []
    for name in _match_intent_keys(query):
        cfg = INTENT_SYNONYMS[name]
        clauses.append(cfg["sql_param"])
        params.extend(cfg["params"])
    return clauses, params