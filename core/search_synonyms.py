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
    if re.fullmatch(r"(?:u\.?s\.?a?\.?)", q_norm):
        return True
    data = load_places_data()
    q_compact = q_norm.replace(" ", "")
    for section in ("location_synonyms", "gps_landmarks", "gps_landmarks_exact", "district_aliases", "location_aliases", "region_bboxes"):
        mapping = data.get(section, {})
        if not isinstance(mapping, dict):
            continue
        for k in mapping.keys():
            kn = normalize_multilingual_text(k)
            if kn and (kn == q_norm or kn.replace(" ", "") == q_compact):
                return True
    for entry in data.get("global_pois") or []:
        if not isinstance(entry, dict):
            continue
        for fld in ("en", "th", "local"):
            vn = normalize_multilingual_text(str(entry.get(fld) or ""))
            if vn and (vn == q_norm or vn.replace(" ", "") == q_compact):
                return True
        for al in entry.get("aliases") or []:
            aln = normalize_multilingual_text(str(al))
            if aln and (aln == q_norm or aln.replace(" ", "") == q_compact):
                return True
    return False


def _term_in_query(q_norm: str, key_norm: str) -> bool:
    """Safe phrase/word matching: whole-word for ASCII/short keys, substring for Thai/CJK."""
    if not key_norm or not q_norm:
        return False
    if _LATIN_RE.search(key_norm) and re.fullmatch(r"[a-z0-9\s\.\-]+", key_norm):
        if len(key_norm) <= 4:
            return bool(re.search(rf"(?<!\w){re.escape(key_norm)}(?!\w)", q_norm))
        return bool(re.search(rf"(?<!\w){re.escape(key_norm)}(?!\w)", q_norm))
    return key_norm in q_norm or key_norm.replace(" ", "") == q_norm.replace(" ", "")


def match_location_gps_boxes(query: str) -> list[tuple[float, float, float, float]]:
    """Return matching GPS bounding boxes [(min_lat, max_lat, min_lon, max_lon), ...] for location terms."""
    q_norm = normalize_multilingual_text(query)
    if not q_norm:
        return []
    q_compact = q_norm.replace(" ", "")
    data = load_places_data() or {}

    region_matches: list[tuple[float, int, list[tuple[float, float, float, float]]]] = []
    reg_map = data.get("region_bboxes", {})
    if isinstance(reg_map, dict):
        # Support explicit standalone "us" / "u.s." token mapping to "united states"
        has_us_token = bool(re.search(r"(?<!\w)u\.?s\.?(?!\w)", q_norm))
        for k, spec in reg_map.items():
            kn = normalize_multilingual_text(k)
            matched = _term_in_query(q_norm, kn) or (has_us_token and kn == "united states")
            if not matched:
                aliases = spec.get("aliases", []) if isinstance(spec, dict) else []
                for al in aliases:
                    aln = normalize_multilingual_text(str(al))
                    if _term_in_query(q_norm, aln):
                        matched = True
                        break
            if not matched:
                continue
            raw_boxes = spec.get("boxes", []) if isinstance(spec, dict) else (
                [spec[:4]] if isinstance(spec, (list, tuple)) and len(spec) >= 4 else []
            )
            boxes: list[tuple[float, float, float, float]] = []
            total_area = 0.0
            for b in raw_boxes:
                if isinstance(b, (list, tuple)) and len(b) >= 4:
                    b_t = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                    boxes.append(b_t)
                    total_area += abs(b_t[1] - b_t[0]) * abs(b_t[3] - b_t[2])
            if boxes:
                region_matches.append((total_area, -len(kn), boxes))

    for section in ("gps_landmarks_exact", "gps_landmarks"):
        lm_map = data.get(section, {})
        if not isinstance(lm_map, dict):
            continue
        for k, v in lm_map.items():
            if not isinstance(v, (list, tuple)) or len(v) < 3:
                continue
            kn = normalize_multilingual_text(k)
            if not kn:
                continue
            if _term_in_query(q_norm, kn) or kn.replace(" ", "") == q_compact:
                lat, lon, r = float(v[0]), float(v[1]), float(v[2])
                area = (2.0 * r) * (2.0 * r)
                region_matches.append((area, -len(kn), [(lat - r, lat + r, lon - r, lon + r)]))

    if not region_matches:
        return []
    # Pick the most specific (smallest total area) matching region/city so e.g. "Las Vegas Nevada USA"
    # narrows to Las Vegas rather than widening to the whole United States.
    region_matches.sort(key=lambda item: (item[0], item[1]))
    seen: list[tuple[float, float, float, float]] = []
    for box in region_matches[0][2]:
        if box not in seen:
            seen.append(box)
    return seen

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
            "รูปเบลอ", "ภาพเบลอ", "เบลอ", "มัว", "สั่น", "ไม่ชัด", "หลุดโฟกัส", "blur", "blurry", "soft",
            "模糊", "虚焦", "手抖", "ぼけ", "ピンボケ", "ぶれ", "ブレ",
            "흐림", "흔들림", "borroso", "borrosa", "desenfocado",
            "flou", "floue", "unscharf", "verwackelt",
        ],
        "sql": "blur_type IN ('motion_blur', 'back_focus', 'soft_blur', 'blurry')",
        "sql_param": "blur_type IN (?, ?, ?, ?)",
        "params": ["motion_blur", "back_focus", "soft_blur", "blurry"],
    },
    "duplicate": {
        "keywords": [
            "รูปซ้ำ", "ภาพซ้ำ", "ซ้ำ", "duplicate", "duplicates", "dup",
        ],
        "sql": "(category = '3_Duplicates' OR dup_group_id IS NOT NULL OR COALESCE(duplicate_of, '') != '')",
        "sql_param": "(category = ? OR dup_group_id IS NOT NULL OR COALESCE(duplicate_of, '') != ?)",
        "params": ["3_Duplicates", ""],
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

_LOC_TERM_INDEX: Optional[list[tuple[str, str, str, str, list[str]]]] = None


def _get_loc_term_index() -> list[tuple[str, str, str, str, list[str]]]:
    global _LOC_TERM_INDEX
    if _LOC_TERM_INDEX is not None:
        return _LOC_TERM_INDEX
    places = load_places_data()
    idx: list[tuple[str, str, str, str, list[str]]] = []
    for mapping in (
        places.get("location_synonyms", {}),
        places.get("location_aliases", {}),
        places.get("district_aliases", {}),
    ):
        if not isinstance(mapping, dict):
            continue
        for key, synonyms in mapping.items():
            key_norm = normalize_multilingual_text(key)
            if not key_norm:
                continue
            key_compact = key_norm.replace(" ", "")
            key_phon = phonetic_skeleton(key_compact) if len(key_compact) >= 5 else ""
            syn_list: list[str] = []
            if isinstance(synonyms, list):
                for s in synonyms:
                    s_str = str(s).strip()
                    if s_str:
                        syn_list.append(s_str.lower())
                        syn_list.append(normalize_multilingual_text(s_str))
            idx.append((key.lower(), key_norm, key_compact, key_phon, syn_list))
    _LOC_TERM_INDEX = idx
    return idx


def expand_location_terms(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    q_norm = normalize_multilingual_text(q)
    q_compact = q_norm.replace(" ", "")
    q_phon = phonetic_skeleton(q_compact) if len(q_compact) >= 4 else ""
    terms = {q, q_norm}
    if re.search(r"(?<!\w)u\.?s\.?(?!\w)", q_norm):
        terms.update(["united states", "united states of america", "usa", "america", "สหรัฐอเมริกา", "สหรัฐ", "อเมริกา"])
    for key_low, key_norm, key_compact, key_phon, syn_list in _get_loc_term_index():
        if (
            key_norm in q_norm
            or q_norm in key_norm
            or key_compact == q_compact
            or (len(q_compact) >= 4 and (q_compact in key_compact or (q_phon and key_phon and abs(len(key_compact) - len(q_compact)) <= 3 and key_phon == q_phon)))
        ):
            terms.add(key_low)
            terms.add(key_norm)
            terms.update(syn_list)
    return sorted(t for t in terms if t)


def strip_thai_tone_marks(text: str) -> str:
    """Strip Thai tone marks and diacritics (่ ้ ๊ ๋ ์ ็) for tolerant voice-to-search matching."""
    return re.sub(r"[\u0E47-\u0E4E]", "", text or "")


_THAI_PHONETIC_TRANS = str.maketrans({
    "ศ": "ส", "ษ": "ส",
    "ธ": "ท", "ฑ": "ท", "ฒ": "ท", "ถ": "ท", "ฐ": "ท",
    "ภ": "พ", "ผ": "พ", "ฝ": "ฟ",
    "ข": "ค", "ฆ": "ค", "ฃ": "ค", "ฅ": "ค",
    "ฉ": "ช", "ฌ": "ช",
    "ณ": "น", "ญ": "ย",
    "ฬ": "ร", "ล": "ร",
    "ฎ": "ด", "ฏ": "ต",
    "ซ": "ส",
})


def phonetic_skeleton(text: str) -> str:
    """Compute a cross-script phonetic/transliteration skeleton for fuzzy STT & transliteration matching."""
    s = normalize_multilingual_text(text or "")
    if not s:
        return ""
    # Drop silent Thai trailing consonant + karan (์) sequences (e.g. เวิลด์ -> เวิล, อินทนนท์ -> อินทนน)
    s = re.sub(r"[\u0E01-\u0E2E]\u0E4C", "", s)
    s = strip_thai_tone_marks(s)
    s = s.translate(_THAI_PHONETIC_TRANS)
    # Collapse common Thai vowel-length / silent-h variations
    s = s.replace("ะ", "า").replace("ิ", "ี").replace("ึ", "ือ").replace("ุ", "ู")
    # Romanization / English phonetic normalization
    s = re.sub(r"ph", "p", s)
    s = re.sub(r"th", "t", s)
    s = re.sub(r"kh", "k", s)
    s = re.sub(r"ch", "c", s)
    s = re.sub(r"oo", "u", s)
    s = re.sub(r"ee", "i", s)
    s = re.sub(r"ae", "a", s)
    s = re.sub(r"ck", "k", s)
    s = re.sub(r"qu", "k", s)
    s = s.replace("v", "w").replace("z", "s")
    s = re.sub(r"([a-z\u0E00-\u0E7F])\1+", r"\1", s)
    s = re.sub(r"[\s\-_.,'\"()]+", "", s)
    return s


_POI_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "temple": ("วัด", "ศาลเจ้า", "โบสถ์", "temple", "shrine", "wat", "pagoda", "神社", "寺"),
    "mall": ("ห้าง", "ศูนย์การค้า", "ช้อปปิ้ง", "mall", "shopping", "plaza", "department store"),
    "park": ("สวน", "อุทยาน", "ป่า", "ภูเขา", "ดอย", "น้ำตก", "park", "garden", "national park", "mountain"),
    "airport": ("สนามบิน", "ท่าอากาศยาน", "airport", "terminal"),
    "market": ("ตลาด", "ตลาดนัด", "market", "bazaar"),
    "landmark": ("พระราชวัง", "วัง", "สะพาน", "หอคอย", "ทาวเวอร์", "พิพิธภัณฑ์", "palace", "bridge", "tower", "museum", "landmark"),
    "beach": ("ทะเล", "หาด", "ชายหาด", "เกาะ", "อ่าว", "beach", "sea", "island", "bay"),
    "cafe": ("คาเฟ่", "ร้านกาแฟ", "กาแฟ", "ร้านอาหาร", "อาหาร", "cafe", "coffee", "restaurant", "food"),
}

_POI_CLUSTERS_CACHE: Optional[list[dict[str, Any]]] = None
_AREA_CANDIDATES_CACHE: Optional[list[str]] = None
_AREA_SET_CACHE: Optional[set[str]] = None


def _get_area_candidates() -> tuple[list[str], set[str]]:
    global _AREA_CANDIDATES_CACHE, _AREA_SET_CACHE
    if _AREA_CANDIDATES_CACHE is not None and _AREA_SET_CACHE is not None:
        return _AREA_CANDIDATES_CACHE, _AREA_SET_CACHE
    data = load_places_data() or {}
    raw_areas: list[str] = []
    reg_map = data.get("region_bboxes") or {}
    if isinstance(reg_map, dict):
        for rk, spec in reg_map.items():
            raw_areas.append(rk)
            if isinstance(spec, dict):
                for fld in ("en", "th", "local"):
                    if spec.get(fld):
                        raw_areas.append(str(spec[fld]))
                raw_areas.extend(str(a) for a in (spec.get("aliases") or []))
    for dk in (data.get("district_aliases") or {}).keys():
        raw_areas.append(str(dk))
    dedup = sorted({normalize_multilingual_text(a) for a in raw_areas if len(normalize_multilingual_text(a)) >= 2}, key=len, reverse=True)
    _AREA_CANDIDATES_CACHE = dedup
    _AREA_SET_CACHE = {a.replace(" ", "") for a in dedup} | set(dedup)
    return _AREA_CANDIDATES_CACHE, _AREA_SET_CACHE


def build_poi_alias_clusters() -> list[dict[str, Any]]:
    """Build unified POI alias clusters keyed by place_id from places_data.json."""
    global _POI_CLUSTERS_CACHE
    if _POI_CLUSTERS_CACHE is not None:
        return _POI_CLUSTERS_CACHE
    data = load_places_data() or {}
    _, broad_area_set = _get_area_candidates()
    clusters: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    def _collect_names(raw_names: list[Any], exclude_areas: Optional[set[str]] = None) -> tuple[list[str], list[str], list[str]]:
        names: list[str] = []
        norm_names: list[str] = []
        phonetics: list[str] = []
        seen_n: set[str] = set()
        seen_p: set[str] = set()
        excl = exclude_areas or set()
        for rn in raw_names:
            s = str(rn or "").strip()
            if not s:
                continue
            sn = normalize_multilingual_text(s)
            if not sn or sn in excl or sn.replace(" ", "") in excl:
                continue
            if sn not in seen_n:
                seen_n.add(sn)
                names.append(s)
                norm_names.append(sn)
            pk = phonetic_skeleton(s)
            if pk and len(pk) >= 2 and pk not in seen_p:
                seen_p.add(pk)
                phonetics.append(pk)
        return names, norm_names, phonetics

    for entry in data.get("global_pois") or []:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("id") or "").strip()
        if not pid:
            continue
        try:
            lat = float(entry["lat"])
            lon = float(entry["lon"])
            radius_km = max(0.5, float(entry.get("radius_km", 2.0)))
        except (KeyError, TypeError, ValueError):
            continue
        kind_val = str(entry.get("kind") or "landmark").strip().lower()
        area_vals = [
            entry.get("city"), entry.get("city_th"),
            entry.get("state"), entry.get("state_th"),
            entry.get("country"), entry.get("country_th"),
        ]
        _, area_norms, _ = _collect_names(area_vals)
        area_excl = set(area_norms) | {a.replace(" ", "") for a in area_norms} | broad_area_set
        if kind_val in ("city", "region", "country"):
            area_excl = set()
        raw_names = [entry.get("en"), entry.get("th"), entry.get("local")] + list(entry.get("aliases") or [])
        names, norm_names, phonetics = _collect_names(raw_names, exclude_areas=area_excl)
        if not norm_names:
            continue
        cl = {
            "place_id": pid,
            "lat": lat,
            "lon": lon,
            "radius_km": radius_km,
            "kind": kind_val,
            "areas": area_norms,
            "names": names,
            "norm_names": norm_names,
            "phonetic_keys": phonetics,
            "en": str(entry.get("en") or ""),
            "th": str(entry.get("th") or ""),
        }
        by_id[pid] = cl
        clusters.append(cl)

    # Also merge gps_landmarks entries that are not already covered by a close global_poi
    for section in ("gps_landmarks_exact", "gps_landmarks"):
        lm_map = data.get(section) or {}
        if not isinstance(lm_map, dict):
            continue
        for k, v in lm_map.items():
            if not isinstance(v, (list, tuple)) or len(v) < 3:
                continue
            lat, lon, r_deg = float(v[0]), float(v[1]), float(v[2])
            r_km = max(0.8, min(50.0, r_deg * 111.0))
            kn = normalize_multilingual_text(str(k))
            if kn in broad_area_set or kn.replace(" ", "") in broad_area_set:
                continue
            extra_kw = list(v[3]) if len(v) > 3 and isinstance(v[3], list) else []
            matched_cl = None
            for cl in clusters:
                if abs(cl["lat"] - lat) <= 0.025 and abs(cl["lon"] - lon) <= 0.025:
                    if kn in cl["norm_names"] or any(kn in nn or nn in kn for nn in cl["norm_names"]):
                        matched_cl = cl
                        break
            if matched_cl is not None:
                names, norm_names, phonetics = _collect_names([k] + extra_kw, exclude_areas=broad_area_set)
                for n, nn in zip(names, norm_names):
                    if nn not in matched_cl["norm_names"]:
                        matched_cl["names"].append(n)
                        matched_cl["norm_names"].append(nn)
                for pk in phonetics:
                    if pk not in matched_cl["phonetic_keys"]:
                        matched_cl["phonetic_keys"].append(pk)
            else:
                pid = "lm_" + re.sub(r"[^a-z0-9]+", "_", kn).strip("_")
                if not pid or pid == "lm_":
                    pid = f"lm_{round(lat * 1000)}_{round(lon * 1000)}"
                if pid not in by_id:
                    names, norm_names, phonetics = _collect_names([k] + extra_kw, exclude_areas=broad_area_set)
                    if not norm_names:
                        continue
                    cl = {
                        "place_id": pid,
                        "lat": lat,
                        "lon": lon,
                        "radius_km": r_km,
                        "kind": "landmark",
                        "areas": [],
                        "names": names,
                        "norm_names": norm_names,
                        "phonetic_keys": phonetics,
                        "en": str(k),
                        "th": str(k),
                    }
                    by_id[pid] = cl
                    clusters.append(cl)

    _POI_CLUSTERS_CACHE = clusters
    return _POI_CLUSTERS_CACHE


def parse_core_area_category_query(query: str) -> dict[str, Any]:
    """Split a query into Core POI name + Area(s) + Category/Kind (แกนชื่อ + พื้นที่/หมวด)."""
    raw = str(query or "").strip()
    q_norm = normalize_multilingual_text(raw)
    if not q_norm:
        return {"raw": raw, "core": "", "areas": [], "categories": [], "category_terms": []}

    area_candidates, _ = _get_area_candidates()
    matched_areas: list[str] = []
    rem = q_norm
    for area in area_candidates:
        if _term_in_query(rem, area):
            if area not in matched_areas:
                matched_areas.append(area)
            rem_candidate = re.sub(re.escape(area), " ", rem).strip()
            if len(rem_candidate.replace(" ", "")) >= 2:
                rem = rem_candidate

    matched_cats: list[str] = []
    matched_cat_terms: list[str] = []
    clusters = build_poi_alias_clusters()
    for cat_kind, kws in _POI_CATEGORY_KEYWORDS.items():
        for kw in sorted(kws, key=len, reverse=True):
            kn = normalize_multilingual_text(kw)
            if kn and _term_in_query(q_norm, kn):
                if cat_kind not in matched_cats:
                    matched_cats.append(cat_kind)
                if kn not in matched_cat_terms:
                    matched_cat_terms.append(kn)
                stripped = re.sub(re.escape(kn), " ", rem).strip()
                if len(stripped.replace(" ", "")) >= 3 and not any(
                    _term_in_query(q_norm, cl_n)
                    for cl in clusters
                    for cl_n in cl["norm_names"]
                    if kn in cl_n
                ):
                    rem = stripped

    core = re.sub(r"\s+", " ", rem).strip() or q_norm
    return {
        "raw": raw,
        "core": core,
        "areas": matched_areas,
        "categories": matched_cats,
        "category_terms": matched_cat_terms,
    }


def match_poi_clusters(
    query: str,
    heard_transcript: str = "",
) -> list[dict[str, Any]]:
    """Match query & optional voice heard_transcript against POI Alias Clusters with phonetic & fuzzy scoring."""
    from difflib import SequenceMatcher

    clusters = build_poi_alias_clusters()
    _, broad_area_set = _get_area_candidates()
    parts = parse_core_area_category_query(query)
    core_q = (parts.get("core") or "").strip()
    # Do not match a specific landmark POI when query is purely a broad region/area or a bare year/number
    if not core_q or core_q.isdigit() or core_q in broad_area_set or core_q.replace(" ", "") in broad_area_set:
        if not heard_transcript.strip():
            return []

    probes_raw = []
    if core_q and not core_q.isdigit() and core_q not in broad_area_set:
        probes_raw.append(core_q)
    q_norm_full = normalize_multilingual_text(query)
    if q_norm_full and q_norm_full not in broad_area_set and not q_norm_full.isdigit() and q_norm_full not in probes_raw:
        probes_raw.append(q_norm_full)
    if heard_transcript and heard_transcript.strip():
        ht_parts = parse_core_area_category_query(heard_transcript.strip())
        ht_core = (ht_parts.get("core") or "").strip()
        if ht_core and not ht_core.isdigit() and ht_core not in broad_area_set:
            probes_raw.append(ht_core)

    probes: list[tuple[str, str, str]] = []
    seen_probe: set[str] = set()
    for p in probes_raw:
        pn = normalize_multilingual_text(str(p or ""))
        if not pn or pn in seen_probe:
            continue
        seen_probe.add(pn)
        probes.append((pn, pn.replace(" ", ""), phonetic_skeleton(pn)))

    if not probes:
        return []

    matches: list[dict[str, Any]] = []
    for cl in clusters:
        best_score = 0.0
        best_tier = ""
        for pn, pn_c, pn_ph in probes:
            len_pn = len(pn_c)
            for nn in cl["norm_names"]:
                nn_c = nn.replace(" ", "")
                len_nn = len(nn_c)
                if not nn_c:
                    continue
                if pn == nn or pn_c == nn_c:
                    sc = 100.0 + min(20.0, float(len_nn))
                    if sc > best_score:
                        best_score = sc
                        best_tier = "exact"
                elif len_pn >= 3 and (pn_c in nn_c or nn_c in pn_c) and nn_c not in cl["areas"]:
                    ratio = min(len_pn, len_nn) / float(max(len_pn, len_nn))
                    if ratio >= 0.45:
                        sc = 72.0 + 18.0 * ratio
                        if sc > best_score:
                            best_score = sc
                            best_tier = "alias"
                elif len_pn >= 3 and len_nn >= 3 and nn_c not in cl["areas"]:
                    if abs(len_pn - len_nn) <= int(max(len_pn, len_nn) * 0.30) + 1:
                        sim = SequenceMatcher(None, pn_c, nn_c).ratio()
                        if sim >= 0.72:
                            sc = 50.0 + 25.0 * sim
                            if sc > best_score:
                                best_score = sc
                                best_tier = "fuzzy"

            if pn_ph and len(pn_ph) >= 3:
                len_pph = len(pn_ph)
                for pk in cl["phonetic_keys"]:
                    len_pk = len(pk)
                    if pn_ph == pk:
                        sc = 82.0 + min(12.0, float(len_pk))
                        if sc > best_score:
                            best_score = sc
                            best_tier = best_tier or "phonetic"
                    elif len_pk >= 3 and abs(len_pph - len_pk) <= int(max(len_pph, len_pk) * 0.28) + 1:
                        psim = SequenceMatcher(None, pn_ph, pk).ratio()
                        if psim >= 0.76:
                            sc = 58.0 + 22.0 * psim
                            if sc > best_score:
                                best_score = sc
                                best_tier = best_tier or "phonetic"

        if best_score > 0.0:
            area_bonus = 0.0
            for ar in parts.get("areas") or []:
                if any(ar in ca or ca in ar for ca in cl["areas"]) or any(ar in nn for nn in cl["norm_names"]):
                    area_bonus += 14.0
            cat_bonus = 0.0
            if cl["kind"] in (parts.get("categories") or []):
                cat_bonus += 10.0
            matches.append({
                "place_id": cl["place_id"],
                "lat": cl["lat"],
                "lon": cl["lon"],
                "radius_km": cl["radius_km"],
                "kind": cl["kind"],
                "areas": cl["areas"],
                "aliases": cl["names"],
                "norm_names": cl["norm_names"],
                "match_tier": best_tier,
                "score": round(best_score + area_bonus + cat_bonus, 2),
                "core_query": parts.get("core", ""),
                "query_areas": parts.get("areas", []),
                "query_categories": parts.get("categories", []),
            })

    matches.sort(key=lambda m: (-m["score"], m["radius_km"]))
    return matches


TECHNICAL_SEARCH_SYNONYMS: dict[str, list[str]] = {
    "raw": [".raw", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf", ".srw"],
    "heic": [".heic", ".heif"],
    "heif": [".heic", ".heif"],
    "exif": ["exif"],
    "dof": ["bokeh", "dof", "portrait"],
    "eos": ["eos", "canon", ".cr2", ".cr3", "img_"],
    "iso": ["iso"],
}


def match_location_gps_radii(query: str) -> list[tuple[float, float, float, str]]:
    """Return matching (lat, lon, radius_km, label) tuples from global_pois and landmarks."""
    q_norm = normalize_multilingual_text(query)
    if not q_norm:
        return []
    q_compact = q_norm.replace(" ", "")
    q_notone = strip_thai_tone_marks(q_compact)
    data = load_places_data() or {}
    hits: list[tuple[float, float, float, str]] = []
    seen_coords: set[tuple[int, int]] = set()

    for entry in data.get("global_pois") or []:
        if not isinstance(entry, dict):
            continue
        try:
            lat = float(entry["lat"])
            lon = float(entry["lon"])
            r_km = float(entry.get("radius_km", 2.0))
        except (KeyError, TypeError, ValueError):
            continue
        cand_names = [entry.get("en", ""), entry.get("th", ""), entry.get("local", ""), entry.get("city", ""), entry.get("state", "")] + list(entry.get("aliases") or [])
        matched = False
        for nm in cand_names:
            nn = normalize_multilingual_text(str(nm))
            if not nn:
                continue
            nn_c = nn.replace(" ", "")
            if _term_in_query(q_norm, nn) or nn_c == q_compact or (q_notone and strip_thai_tone_marks(nn_c) == q_notone):
                matched = True
                break
        if matched:
            key = (round(lat * 1000), round(lon * 1000))
            if key not in seen_coords:
                seen_coords.add(key)
                hits.append((lat, lon, max(0.5, r_km), str(entry.get("en") or entry.get("th") or "")))

    for section in ("gps_landmarks_exact", "gps_landmarks"):
        lm_map = data.get(section) or {}
        if not isinstance(lm_map, dict):
            continue
        for k, v in lm_map.items():
            if not isinstance(v, (list, tuple)) or len(v) < 3:
                continue
            kn = normalize_multilingual_text(str(k))
            if not kn:
                continue
            kn_c = kn.replace(" ", "")
            if _term_in_query(q_norm, kn) or kn_c == q_compact or (q_notone and strip_thai_tone_marks(kn_c) == q_notone):
                lat, lon, r_deg = float(v[0]), float(v[1]), float(v[2])
                r_km = max(0.8, min(25.0, r_deg * 111.0))
                key = (round(lat * 1000), round(lon * 1000))
                if key not in seen_coords:
                    seen_coords.add(key)
                    hits.append((lat, lon, r_km, str(k)))

    for m_cl in match_poi_clusters(query):
        key = (round(m_cl["lat"] * 1000), round(m_cl["lon"] * 1000))
        if key not in seen_coords:
            seen_coords.add(key)
            hits.append((m_cl["lat"], m_cl["lon"], m_cl["radius_km"], m_cl["place_id"]))

    hits.sort(key=lambda item: item[2])
    return hits


def generate_voice_search_candidates(query: str, heard_transcript: str = "") -> list[str]:
    """Generate ordered candidate queries for STT/voice-to-search normalization + POI/phonetic expansion."""
    raw = str(query or "").strip()
    ht = str(heard_transcript or "").strip()
    if not raw and not ht:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _push(val: str) -> None:
        s = re.sub(r"\s+", " ", str(val or "")).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)

    for seed in (raw, ht):
        if not seed:
            continue
        _push(seed)
        compacted = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", seed)
        compacted = re.sub(r"(?<=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])\s+(?=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])", "", compacted)
        _push(compacted)
        norm_multi = normalize_multilingual_text(seed)
        _push(norm_multi)
        no_tone = strip_thai_tone_marks(compacted)
        _push(no_tone)
        no_tone_compact = no_tone.replace(" ", "")
        if no_tone_compact and len(no_tone_compact) >= 2:
            _push(no_tone_compact)

        parts = parse_core_area_category_query(seed)
        if parts.get("core") and parts["core"] != norm_multi:
            _push(parts["core"])

        for base in (seed, compacted, no_tone, parts.get("core", "")):
            if base:
                for syn in expand_location_terms(base):
                    _push(syn)

        for tok in re.split(r"\s+", norm_multi):
            if tok in TECHNICAL_SEARCH_SYNONYMS:
                for alt in TECHNICAL_SEARCH_SYNONYMS[tok]:
                    _push(alt)

    # Expand with matched POI Alias Clusters (local transliterations, old names, cross-lingual)
    for cl in match_poi_clusters(raw or ht, heard_transcript=ht)[:3]:
        for al in cl.get("aliases") or []:
            _push(al)

    return out[:32]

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