from __future__ import annotations

import logging
import re

from core.i18n import t

logger = logging.getLogger(__name__)


def _compact_thai_spaces(s: str) -> str:
    """Remove whitespace between adjacent Thai, CJK, or Hangul characters without altering mixed-script spaces."""
    txt = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", s or "")
    return re.sub(r"(?<=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])\s+(?=[\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF])", "", txt)


def _norm_thai_place(s: str) -> str:
    """Normalize multilingual place names: lowercase, strip Latin diacritics, spaces, dots, hyphens, and Thai tones."""
    try:
        from core.search_synonyms import normalize_multilingual_text
    except ImportError:
        from search_synonyms import normalize_multilingual_text
    norm = normalize_multilingual_text(s or "")
    return re.sub(r"[\s\.\-_่้]+", "", norm)


# --- Multilingual Year / Month / Day Normalizer ---
import re as _re_date

_MONTH_MAP = {
    # ไทย
    "มกราคม": 1, "ม.ค.": 1, "มค": 1,
    "กุมภาพันธ์": 2, "ก.พ.": 2, "กพ": 2,
    "มีนาคม": 3, "มี.ค.": 3, "มีค": 3,
    "เมษายน": 4, "เม.ย.": 4, "เมย": 4,
    "พฤษภาคม": 5, "พ.ค.": 5, "พค": 5,
    "มิถุนายน": 6, "มิ.ย.": 6, "มิย": 6,
    "กรกฎาคม": 7, "ก.ค.": 7, "กค": 7,
    "สิงหาคม": 8, "ส.ค.": 8, "สค": 8,
    "กันยายน": 9, "ก.ย.": 9, "กย": 9,
    "ตุลาคม": 10, "ต.ค.": 10, "ตค": 10,
    "พฤศจิกายน": 11, "พ.ย.": 11, "พย": 11,
    "ธันวาคม": 12, "ธ.ค.": 12, "ธค": 12,
    # อังกฤษ
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

def normalize_year_token(text: str):
    """แปลงปีจากหลายระบบ (พ.ศ., ค.ศ., ศักราชญี่ปุ่น, ไต้หวัน, ทันกุน) เป็นลิสต์ปี ค.ศ."""
    years = set()
    t = text.lower()
    for m in _re_date.finditer(r'(?<!\d)(24\d{2}|25\d{2}|26\d{2})(?!\d)', t):
        years.add(int(m.group(1)) - 543)
    for m in _re_date.finditer(r'(?<!\d)(19\d{2}|20\d{2}|21\d{2})(?!\d)', t):
        years.add(int(m.group(1)))
    for m in _re_date.finditer(r'(?:令和|เรวะ|reiwa|\br)\s*(\d{1,2})(?!\d)', t):
        years.add(2018 + int(m.group(1)))
    for m in _re_date.finditer(r'(?:平成|เฮเ|heisei|\bh)\s*(\d{1,2})(?!\d)', t):
        years.add(1988 + int(m.group(1)))
    for m in _re_date.finditer(r'(?:昭和|ชวะ|showa|\bs)\s*(\d{1,2})(?!\d)', t):
        years.add(1925 + int(m.group(1)))
    for m in _re_date.finditer(r'(?:民國|民国|roc|minguo)\s*(\d{2,3})(?!\d)', t):
        years.add(1911 + int(m.group(1)))
    for m in _re_date.finditer(r'(?:단기|dangi)\s*(4\d{3})(?!\d)', t):
        years.add(int(m.group(1)) - 2333)
    return sorted(years)

def parse_date_parts(text: str):
    """ดึงเดือนและวันจากคำค้นหลายภาษา (ไทย/อังกฤษ/จีน/ญี่ปุ่น/เกาหลี/ตัวเลข)"""
    t = text.strip().lower()
    result = {"month": None, "day": None}
    m_cjk = _re_date.search(r'(\d{1,2})\s*(?:月|월)\s*(?:(\d{1,2})\s*(?:日|일))?', t)
    if m_cjk:
        mo = int(m_cjk.group(1))
        if 1 <= mo <= 12:
            result["month"] = mo
        if m_cjk.group(2):
            dy = int(m_cjk.group(2))
            if 1 <= dy <= 31:
                result["day"] = dy
        return result
    m_iso = _re_date.search(r'(?<!\d)(?:19|20|24|25)\d{2}[-/](\d{1,2})[-/](\d{1,2})(?!\d)', t)
    if m_iso:
        mo, dy = int(m_iso.group(1)), int(m_iso.group(2))
        if 1 <= mo <= 12 and 1 <= dy <= 31:
            result["month"], result["day"] = mo, dy
            return result
    m_dmy = _re_date.search(r'(?<!\d)(\d{1,2})[-/](\d{1,2})[-/](?:19|20|24|25)\d{2}(?!\d)', t)
    if m_dmy:
        a, b = int(m_dmy.group(1)), int(m_dmy.group(2))
        if b > 12 and 1 <= a <= 12:
            result["month"], result["day"] = a, b
        elif 1 <= b <= 12 and 1 <= a <= 31:
            result["day"], result["month"] = a, b
        return result
    for name, num in sorted(_MONTH_MAP.items(), key=lambda x: -len(x[0])):
        if name in t:
            result["month"] = num
            m_day = _re_date.search(rf'(?:(\d{{1,2}})\s*{_re_date.escape(name)}|{_re_date.escape(name)}\s*(\d{{1,2}}))', t)
            if m_day:
                dy = int(m_day.group(1) or m_day.group(2))
                if 1 <= dy <= 31:
                    result["day"] = dy
            break
    return result
# --- End Multilingual Date Normalizer ---

def _parse_hybrid_intent(q: str):
    """Offline Multi-Faceted Intent Parser: extracts landmark, year/range, month, and visual traits."""
    intent = {
        "gps": None,          # (lat, lon, radius, kw_fallback_list)
        "gps_boxes": [],      # [(min_lat, max_lat, min_lon, max_lon), ...]
        "gps_boxes_kw": [],   # keyword fallback for region_bboxes
        "district_kw": None,  # list of district/keyword aliases
        "years": [],          # list of A.D. year ints
        "month": None,        # '01'..'12'
        "bokeh": False,
        "sharp": False,
        "person": False,
    }
    q_low = (q or "").lower()
    q_norm = _norm_thai_place(q_low)

    # 1. Exact GPS-radius Landmarks (with Thai normalization + keyword fallback)
    try:
        from core.search_synonyms import expand_location_terms, load_places_data, match_location_gps_boxes
        _places = load_places_data()
    except ImportError:
        from search_synonyms import expand_location_terms, load_places_data, match_location_gps_boxes
        _places = load_places_data()

    gps_landmarks = {
        k: (float(v[0]), float(v[1]), float(v[2]), list(v[3]) if len(v) > 3 and isinstance(v[3], list) else [])
        for k, v in _places.get("gps_landmarks", {}).items()
        if isinstance(v, (list, tuple)) and len(v) >= 3
    }
    for lm_name, spec in sorted(gps_landmarks.items(), key=lambda kv: len(_norm_thai_place(kv[0])), reverse=True):
        if _norm_thai_place(lm_name) in q_norm:
            intent["gps"] = spec
            break
    if not intent["gps"]:
        gps_exact = {
            k: (float(v[0]), float(v[1]), float(v[2]), list(v[3]) if len(v) > 3 and isinstance(v[3], list) else [k])
            for k, v in _places.get("gps_landmarks_exact", {}).items()
            if isinstance(v, (list, tuple)) and len(v) >= 3
        }
        for lm_name, spec in sorted(gps_exact.items(), key=lambda kv: len(_norm_thai_place(kv[0])), reverse=True):
            if _norm_thai_place(lm_name) in q_norm:
                intent["gps"] = spec
                break

    if not intent["gps"]:
        matched_boxes = match_location_gps_boxes(q)
        if matched_boxes:
            intent["gps_boxes"] = matched_boxes
            intent["gps_boxes_kw"] = expand_location_terms(q)

    # 2. Broad District / Province Aliases (if no exact GPS landmark/region matched)
    if not intent["gps"] and not intent["gps_boxes"]:
        district_aliases = {
            k: list(v) for k, v in _places.get("district_aliases", {}).items()
        }
        for d_name, kws in district_aliases.items():
            if _norm_thai_place(d_name) in q_norm:
                intent["district_kw"] = kws
                break

    # 3. Year Range (e.g. 2565-2569, 2020-2023, 2565 ถึง 2567) or Single Year
    m_range = re.search(r"(25\d{2}|20\d{2}|19\d{2})\s*(?:-|–|ถึง|to)\s*(25\d{2}|20\d{2}|19\d{2})", q_low)
    if m_range:
        y1, y2 = int(m_range.group(1)), int(m_range.group(2))
        y1 = y1 - 543 if y1 >= 2400 else y1
        y2 = y2 - 543 if y2 >= 2400 else y2
        intent["years"] = list(range(min(y1, y2), max(y1, y2) + 1))
    else:
        m_yr = re.search(r"(25\d{2}|20\d{2}|19\d{2})", q_low)
        if m_yr:
            yr = int(m_yr.group(1))
            yr = yr - 543 if yr >= 2400 else yr
            intent["years"] = [yr]

    # 4. Month (Thai full/short)
    thai_months = {
        "มกราคม": "01", "ม.ค.": "01", "มค": "01",
        "กุมภาพันธ์": "02", "ก.พ.": "02", "กพ": "02",
        "มีนาคม": "03", "มี.ค.": "03", "มีค": "03",
        "เมษายน": "04", "เม.ย.": "04", "เมย": "04",
        "พฤษภาคม": "05", "พ.ค.": "05", "พค": "05",
        "มิถุนายน": "06", "มิ.ย.": "06", "มิย": "06",
        "กรกฎาคม": "07", "ก.ค.": "07", "กค": "07",
        "สิงหาคม": "08", "ส.ค.": "08", "สค": "08",
        "กันยายน": "09", "ก.ย.": "09", "กย": "09",
        "ตุลาคม": "10", "ต.ค.": "10", "ตค": "10",
        "พฤศจิกายน": "11", "พ.ย.": "11", "พย": "11",
        "ธันวาคม": "12", "ธ.ค.": "12", "ธค": "12",
    }
    for m_name, m_num in thai_months.items():
        if m_name in q_low:
            intent["month"] = m_num
            break

    # 5. Visual Traits
    if any(k in q_low for k in ["โบเก้", "หลังเบลอ", "หน้าชัดหลังเบลอ", "หน้าชัดหลังละลาย", "ละลายหลัง", "bokeh"]):
        intent["bokeh"] = True
    if any(k in q_low for k in ["คมชัด", "รูปชัด", "คัดพิเศษ", "best", "sharp"]):
        intent["sharp"] = True
    if any(k in q_low for k in ["เซลฟี่", "คน", "บุคคล", "portrait", "selfie", "รอยยิ้ม"]):
        intent["person"] = True

    return intent

def _run_hybrid_query(cur, q: str, limit: int):
    # Hybrid-level alias normalization loaded from places_data.json (Single Source of Truth)
    try:
        from core.search_synonyms import load_places_data
        _places = load_places_data()
    except ImportError:
        from search_synonyms import load_places_data
        _places = load_places_data()

    q = str(q or "")
    for _src, _dst in sorted(_places.get("hybrid_query_replacements", {}).items(), key=lambda kv: len(kv[0]), reverse=True):
        if _src in q:
            q = q.replace(_src, _dst)
    intent = _parse_hybrid_intent(q)
    has_any = any([intent["gps"], intent["gps_boxes"], intent["district_kw"], intent["years"], intent["month"], intent["bokeh"], intent["sharp"], intent["person"]])
    if not has_any:
        return None  # Fall through to normal search

    cols = [r[1] for r in cur.execute("PRAGMA table_info(photo_cache)").fetchall()]
    where = []
    params = []

    # Location filter (GPS radius / region bbox OR district keyword)
    gps_clause_idx = None
    if intent["gps"]:
        t_lat, t_lon, radius, kw_fb = intent["gps"]
        gps_clause_idx = len(where)
        where.append("(gps_lat IS NOT NULL AND gps_lon IS NOT NULL AND abs(gps_lat - ?) <= ? AND abs(gps_lon - ?) <= ?)")
        params.extend([t_lat, radius, t_lon, radius])
    elif intent["gps_boxes"]:
        box_sub = []
        for min_lat, max_lat, min_lon, max_lon in intent["gps_boxes"][:6]:
            box_sub.append("(gps_lat IS NOT NULL AND gps_lon IS NOT NULL AND gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)")
            params.extend([min_lat, max_lat, min_lon, max_lon])
        for kw in (intent.get("gps_boxes_kw") or [])[:12]:
            lk = f"%{str(kw).lower()}%"
            box_sub.append("(lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ?)")
            params.extend([lk, lk])
        where.append(f"({' OR '.join(box_sub)})")
    elif intent["district_kw"]:
        d_sub = []
        for a in intent["district_kw"]:
            la = f"%{a.lower()}%"
            d_sub.append("(lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ?)")
            params.extend([la, la])
        where.append(f"({' OR '.join(d_sub)})")

    else:
        _q_loc = re.sub(r'\b\d{1,2}[-/]\d{1,2}[-/](?:19|20|25|26)\d{2}\b', '', str(q or ''))
        _q_loc = re.sub(r'\b(?:19|20|25|26)\d{2}[-/]\d{1,2}(?:[-/]\d{1,2})?\b', '', _q_loc)
        _q_loc = re.sub(r'\b(19|20|25|26)\d{2}(\s*[-–]\s*(19|20|25|26)\d{2})?\b', '', _q_loc)
        for _trait_kw in (
            "หน้าชัดหลังเบลอ", "หน้าชัดหลังละลาย", "หลังชัดหน้าเบลอ", "ละลายหลัง",
            "โบเก้", "bokeh", "คมชัด", "รูปชัด", "คัดพิเศษ", "best", "sharp",
            "เซลฟี่", "บุคคล", "portrait", "selfie", "รอยยิ้ม", "รูปคน", "ภาพคน", "คน",
            "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
            "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม",
            "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.",
        ):
            _q_loc = re.sub(re.escape(_trait_kw), '', _q_loc, flags=re.IGNORECASE)
        _q_loc_raw = _q_loc.strip()
        _q_loc = _q_loc_raw.replace(' ', '').lower()
        if _q_loc:
            try:
                from core.search_synonyms import expand_location_terms
                _loc_syns = expand_location_terms(_q_loc_raw)
            except Exception:
                _loc_syns = [_q_loc_raw]
            _loc_terms = list(dict.fromkeys([_q_loc] + [s.replace(' ', '').lower() for s in (_loc_syns or []) if s]))[:12]
            _loc_sub = []
            for _lt in _loc_terms:
                _lk = f"%{_lt}%"
                _loc_sub.append("(replace(lower(coalesce(location_name,'')),' ','') LIKE ? OR replace(lower(coalesce(file_path,'')),' ','') LIKE ? OR replace(lower(coalesce(destination_path,'')),' ','') LIKE ?)")
                params.extend([_lk, _lk, _lk])
            where.append(f"({' OR '.join(_loc_sub)})")

    # Year, Month & Day filter (Multilingual)
    _norm_years = intent.get('years') or []
    _dp = parse_date_parts(q) if 'q' in locals() else {'month': None, 'day': None}
    _m_val = intent.get('month')
    _m_str = f"{int(_dp['month']):02d}" if _dp.get('month') else (_m_val if _m_val else None)
    _d_str = f"{int(_dp['day']):02d}" if _dp.get('day') else None

    if _norm_years and _m_str and _d_str:
        ymd_sub = []
        for yr in _norm_years:
            p1, p2 = f'%{yr}{_m_str}{_d_str}%', f'%{yr}-{_m_str}-{_d_str}%'
            ymd_sub.append("(file_path LIKE ? OR file_path LIKE ? OR coalesce(captured_at, '') LIKE ?)")
            params.extend([p1, p2, p2])
        where.append(f"({' OR '.join(ymd_sub)})")
    elif _norm_years and _m_str:
        ym_sub = []
        for yr in _norm_years:
            ym1, ym2 = f'%{yr}{_m_str}%', f'%{yr}-{_m_str}%'
            ym_sub.append("(file_path LIKE ? OR file_path LIKE ? OR coalesce(captured_at, '') LIKE ?)")
            params.extend([ym1, ym2, ym2])
        where.append(f"({' OR '.join(ym_sub)})")
    elif _norm_years:
        y_sub = []
        for yr in _norm_years:
            ly = f'%{yr}%'
            y_sub.append("(file_path LIKE ? OR coalesce(captured_at, '') LIKE ?)")
            params.extend([ly, ly])
        where.append(f"({' OR '.join(y_sub)})")
    elif _m_str:
        where.append("coalesce(captured_at, '') LIKE ?")
        params.append(f"%-{_m_str}-%")

    if intent.get("person") and ("faces_detected" in cols or "person_labels" in cols):
        where.append("(COALESCE(faces_detected, 0) > 0 OR COALESCE(TRIM(person_labels), '') != '')")

    # Visual traits filter
    if intent["bokeh"]:
        bokeh_parts = []
        if "has_bokeh_subject" in cols:
            bokeh_parts.append("COALESCE(has_bokeh_subject, 0) = 1")
        if "bokeh_score" in cols:
            bokeh_parts.append("COALESCE(bokeh_score, 0.0) >= 0.5")
        if "blur_type" in cols:
            bokeh_parts.append("LOWER(COALESCE(blur_type, '')) IN ('bokeh', 'portrait_dof')")
        if bokeh_parts:
            where.append(f"({' OR '.join(bokeh_parts)})")
    if intent["sharp"] and "quality_score" in cols:
        where.append("quality_score >= 60")

    if not where:
        return None

    order_col = "quality_score DESC" if "quality_score" in cols else "rowid DESC"
    sql = f"SELECT * FROM photo_cache WHERE {' AND '.join(where)} ORDER BY {order_col} LIMIT ?"
    try:
        rows = [dict(r) for r in cur.execute(sql, params + [limit]).fetchall()]
        if rows:
            return rows
    except Exception:
        pass

    # Fallback: if GPS radius returned 0 rows, retry with keyword fallback for that landmark
    if intent["gps"] and gps_clause_idx is not None:
        _, _, _, kw_fb = intent["gps"]
        fb_sub = []
        fb_params = []
        for kw in kw_fb:
            lk = f"%{kw.lower()}%"
            fb_sub.append("(lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ?)")
            fb_params.extend([lk, lk])
        where_fb = where.copy()
        where_fb[gps_clause_idx] = f"({' OR '.join(fb_sub)})"
        # Rebuild params cleanly
        p_rest = params[4:]
        sql_fb = f"SELECT * FROM photo_cache WHERE {' AND '.join(where_fb)} ORDER BY {order_col} LIMIT ?"
        try:
            rows = [dict(r) for r in cur.execute(sql_fb, fb_params + p_rest + [limit]).fetchall()]
            if rows:
                return rows
        except Exception:
            pass
    return []

"""Interactive Local Folder Search Assistant for AI Secretary (v1.8.0.88).

Connects to `cache.db` (photo_cache) and local filesystem folders to support:
- Natural-language Thai & English photo/folder search (filename, date, location, person/face, blur/bokeh type, category, unmoved)
- Folder blur ranking ("แสดงโฟลเดอร์ที่มีรูปเบลอเยอะที่สุด")
- Multi-turn conversational follow-ups ("คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ ตามชื่อที่ค้นหา")
- Quick interactive actions (open folder, compare preview, copy/move to new folder, return to source)
"""

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import config
from core.blur_detector import BLUR_TYPE_LABELS
from core.scanner import is_supported_image_file
from core.smart_organizer import sanitize_folder_segment

if TYPE_CHECKING:
    from core.cache_manager import CacheManager


_SHARP_BLUR_TYPES = {"sharp", "bokeh", "portrait_dof"}
_BLURRY_BLUR_TYPES = {"back_focus", "motion_blur", "soft_blur"}


def parse_secretary_query(query: str, now: Optional[datetime] = None) -> dict[str, Any]:
    """Parse a Thai or English natural-language photo/folder search query into structured filters."""
    q_raw = str(query or "").strip()
    q_low = q_raw.lower()
    ref_now = now or datetime.now()

    parsed: dict[str, Any] = {
        "raw_query": q_raw,
        "intent": "photo_search",
        "text_query": "",
        "folder_filter": "",
        "date_from": "",
        "date_to": "",
        "month_filter": "",
        "location_filter": "",
        "person_filter": "",
        "people_only": False,
        "blur_types": [],
        "categories": [],
        "unmoved_only": False,
        "sharp_only": False,
        "use_previous_results": False,
        "create_folder_name": "",
        "action_mode": "copy",
    }

    # 0. Undo intent
    if any(
        tok in q_low
        for tok in (
            "undo",
            "ย้อนกลับ",
            "เลิกทำ",
            "กู้คืนล่าสุด",
            "เอาคืน",
            "revert",
        )
    ):
        parsed["intent"] = "undo"
        return parsed

    # 0b. Guided assistant & real-time scan status intents
    if any(
        tok in q_low
        for tok in (
            "สถานะ",
            "ถึงไหน",
            "เหลือเท่าไหร่",
            "เหลืออีก",
            "เหลือกี่รูป",
            "สแกนไปได้",
            "สรุปผล",
            "scan status",
            "progress",
            "how many left",
            "remaining",
            "summary",
        )
    ):
        parsed["intent"] = "scan_status"
        return parsed

    if any(
        tok in q_low
        for tok in (
            "แนะนำการใช",
            "วิธีใช้",
            "เริ่มต้นยังไง",
            "เริ่มต้นใช้งาน",
            "ทำยังไง",
            "ขั้นตอนต่อไป",
            "ทำอะไรต่อ",
            "ช่วยด้วย",
            "how to use",
            "guide",
            "tutorial",
            "next step",
            "what should i do",
            "help",
        )
    ):
        parsed["intent"] = "guided_assistant"
        return parsed

    # 1. Folder blur ranking intent
    if (
        ("โฟลเดอร์" in q_raw or "folder" in q_low)
        and ("เบลอ" in q_raw or "blur" in q_low)
        and ("เยอะที่สุด" in q_raw or "มากที่สุด" in q_raw or "เยอะสุด" in q_raw or "most" in q_low or "top" in q_low)
    ):
        parsed["intent"] = "folder_blur_ranking"
        return parsed

    # 2. Multi-turn follow-up detection
    if any(
        tok in q_low
        for tok in (
            "จากผลค้นหานี้",
            "จากรายการนี้",
            "จากผลลัพธ์นี้",
            "จากกลุ่มนี้",
            "จากชุดนี้",
            "ผลค้นหานี้",
            "from these",
            "from results",
            "from this list",
        )
    ):
        parsed["use_previous_results"] = True

    # 3. Create / Move to new folder intent (e.g. "สร้างโฟลเดอร์ชื่อ ตามชื่อที่ค้นหา")
    m_create = re.search(
        r"(?:สร้างโฟลเดอร์(?:ชื่อ)?|ย้ายไปโฟลเดอร์(?:ชื่อ)?|โฟลเดอร์ชื่อ|folder\s+(?:named|called))\s*[\"']?([A-Za-z0-9ก-๙_\- ]{1,50})[\"']?",
        q_raw,
        flags=re.IGNORECASE,
    )
    if m_create:
        parsed["create_folder_name"] = sanitize_folder_segment(m_create.group(1).strip(), fallback="Best_Selection")
        if "ย้าย" in q_raw or "move" in q_low:
            parsed["action_mode"] = "move"
        else:
            parsed["action_mode"] = "copy"
        if parsed["use_previous_results"]:
            parsed["intent"] = "followup_filter_and_export"

    # 4. Date filters
    if "ปีที่แล้ว" in q_raw or "last year" in q_low:
        yr = ref_now.year - 1
        parsed["date_from"] = f"{yr}-01-01"
        parsed["date_to"] = f"{yr}-12-31"
    elif "ปีนี้" in q_raw or "this year" in q_low:
        yr = ref_now.year
        parsed["date_from"] = f"{yr}-01-01"
        parsed["date_to"] = f"{yr}-12-31"
    elif "เดือนที่แล้ว" in q_raw or "last month" in q_low:
        y, m = (ref_now.year - 1, 12) if ref_now.month == 1 else (ref_now.year, ref_now.month - 1)
        parsed["date_from"] = f"{y:04d}-{m:02d}-01"
        parsed["date_to"] = f"{y:04d}-{m:02d}-31"
    else:
        m_ymd = re.search(r"\b(20\d{2}|25\d{2})[-/](\d{1,2})(?:[-/](\d{1,2}))?\b", q_raw)
        m_dmy = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2}|25\d{2})\b", q_raw)
        if m_ymd:
            yr_val = int(m_ymd.group(1))
            if yr_val >= 2500:
                yr_val -= 543
            mm = int(m_ymd.group(2))
            if m_ymd.group(3):
                dd = int(m_ymd.group(3))
                d = f"{yr_val:04d}-{mm:02d}-{dd:02d}"
                parsed["date_from"] = d
                parsed["date_to"] = d
            else:
                parsed["date_from"] = f"{yr_val:04d}-{mm:02d}-01"
                parsed["date_to"] = f"{yr_val:04d}-{mm:02d}-31"
        elif m_dmy:
            dd, mm, yr_val = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
            if yr_val >= 2500:
                yr_val -= 543
            d = f"{yr_val:04d}-{mm:02d}-{dd:02d}"
            parsed["date_from"] = d
            parsed["date_to"] = d
        else:
            m_yr = re.search(r"\b(20\d{2}|25\d{2})\b", q_raw)
            dp = parse_date_parts(q_raw)
            if m_yr:
                yr_val = int(m_yr.group(1))
                if yr_val >= 2500:
                    yr_val -= 543  # Thai Buddhist Era -> Gregorian
                if dp.get("month") and dp.get("day"):
                    d = f"{yr_val:04d}-{int(dp['month']):02d}-{int(dp['day']):02d}"
                    parsed["date_from"] = d
                    parsed["date_to"] = d
                elif dp.get("month"):
                    mm = int(dp["month"])
                    parsed["date_from"] = f"{yr_val:04d}-{mm:02d}-01"
                    parsed["date_to"] = f"{yr_val:04d}-{mm:02d}-31"
                else:
                    parsed["date_from"] = f"{yr_val}-01-01"
                    parsed["date_to"] = f"{yr_val}-12-31"
            elif dp.get("month"):
                parsed["month_filter"] = f"{int(dp['month']):02d}"

    # 5. Folder filter (e.g. "ในโฟลเดอร์ Downloads", "in folder Pictures")
    m_folder = re.search(
        r"(?:ในโฟลเดอร์|โฟลเดอร์|in\s+folder)\s+[\"']?([A-Za-z0-9ก-๙_\-\\/:\.]+)[\"']?",
        q_raw,
        flags=re.IGNORECASE,
    )
    if m_folder:
        cand_folder = m_folder.group(1).strip()
        if cand_folder and cand_folder != parsed["create_folder_name"] and not cand_folder.startswith("ชื่อ"):
            parsed["folder_filter"] = cand_folder

    # 6. Person / Face filter (e.g. "ที่มีหน้าแม่", "หน้าพ่อ", "Person_01")
    m_person = re.search(
        r"(?:ที่มีหน้า|หน้าของ|หน้า|person\s*[:=]?|face\s+of\s+)([A-Za-z0-9ก-๙_]+)",
        q_raw,
        flags=re.IGNORECASE,
    )
    if m_person:
        p_val = m_person.group(1).strip()
        # Strip trailing Thai prepositions like "ในโฟลเดอร์..."
        for stop in ("ในโฟลเดอร์", "ใน", "ที่", "เมื่อ", "จาก", "แล้ว", "โฟลเดอร์"):
            if stop in p_val and not p_val.startswith(stop):
                p_val = p_val.split(stop, 1)[0].strip()
        if p_val and p_val not in ("ชัด", "เบลอ", "ชัดหลังเบลอ", "เบลอหลังชัด"):
            parsed["person_filter"] = p_val
    elif "กลุ่มครอบครัว" in q_raw or "family" in q_low:
        parsed["person_filter"] = "กลุ่มครอบครัว"
    elif any(
        tok in q_low
        for tok in (
            "รูปคน",
            "ภาพคน",
            "ภาพบุคคล",
            "บุคคล",
            "people",
            "portrait",
            "portraits",
            "เซลฟี่",
            "selfie",
            "selfies",
        )
    ):
        parsed["people_only"] = True

    # 7. Location filter (e.g. "ไปเที่ยวเขาใหญ่", "เที่ยวเชียงใหม่", "at Khao Yai")
    m_loc = re.search(
        r"(?:ไปเที่ยว|เที่ยว|สถานที่|at\s+)([A-Za-z0-9ก-๙_]+)",
        q_raw,
        flags=re.IGNORECASE,
    )
    if m_loc:
        l_val = m_loc.group(1).strip()
        for stop in ("เมื่อ", "ปีที่แล้ว", "ปีนี้", "เดือนที่แล้ว", "ในโฟลเดอร์", "จาก", "แล้ว"):
            if stop in l_val and not l_val.startswith(stop):
                l_val = l_val.split(stop, 1)[0].strip()
        if l_val:
            parsed["location_filter"] = l_val

    # 8. Blur / Bokeh type filter
    if "หลังชัดหน้าเบลอ" in q_raw or "back_focus" in q_low or "back focus" in q_low:
        parsed["blur_types"] = ["back_focus"]
    elif "โบเก้" in q_raw or "bokeh" in q_low or "หน้าชัดหลังเบลอ" in q_raw or "หน้าชัดหลังละลาย" in q_raw:
        parsed["blur_types"] = ["bokeh", "portrait_dof"]
    elif "สั่น" in q_raw or "motion_blur" in q_low or "motion blur" in q_low:
        parsed["blur_types"] = ["motion_blur"]
    elif "เฉพาะรูปที่ชัด" in q_raw or "รูปที่ชัด" in q_raw or "คมชัด" in q_raw or "sharp" in q_low:
        parsed["blur_types"] = ["sharp", "bokeh", "portrait_dof"]
        parsed["sharp_only"] = True
    elif "เบลอ" in q_raw or "blur" in q_low:
        parsed["blur_types"] = ["back_focus", "motion_blur", "soft_blur"]

    # 9. Category filter
    if "รูปซ้ำ" in q_raw or "ภาพซ้ำ" in q_raw or q_low in ("ซ้ำ", "duplicate", "duplicates") or "duplicate" in q_low:
        parsed["categories"] = [config.FOLDER_DUPLICATES]
    elif "ดีที่สุด" in q_raw or "best pick" in q_low:
        parsed["categories"] = [config.FOLDER_BEST_PICKS]
    elif "ชุดภาพ" in q_raw or "review set" in q_low:
        parsed["categories"] = [config.FOLDER_REVIEW_SETS]

    # 9b. Pets filter
    if any(tok in q_low for tok in ("สัตว์เลี้ยง", "น้องหมา", "น้องแมว", "หมา", "สุนัข", "แมว", "pet", "pets", "dog", "cat")):
        if not parsed["text_query"]:
            parsed["text_query"] = q_raw

    # 10. Unmoved filter
    if "ยังไม่เคยย้าย" in q_raw or "ยังไม่ย้าย" in q_raw or "unmoved" in q_low or "not moved" in q_low:
        parsed["unmoved_only"] = True

    # 11. Fallback text query if no structured filter matched, OR preserve leftover text when only date was extracted
    has_structured = any(
        [
            parsed["folder_filter"],
            parsed["date_from"],
            parsed["month_filter"],
            parsed["location_filter"],
            parsed["person_filter"],
            parsed["people_only"],
            parsed["blur_types"],
            parsed["categories"],
            parsed["unmoved_only"],
            parsed["use_previous_results"],
            parsed["create_folder_name"],
        ]
    )
    if not has_structured and q_raw:
        cleaned = re.sub(r"^(?:หารูป|ค้นหารูป|หาภาพ|ค้นหา|แสดงรูป|find|search|show)\s*", "", q_raw, flags=re.IGNORECASE).strip()
        parsed["text_query"] = cleaned or q_raw
    elif (parsed["date_from"] or parsed["month_filter"]) and not any([
        parsed["folder_filter"], parsed["location_filter"], parsed["person_filter"],
        parsed["people_only"], parsed["blur_types"], parsed["categories"], parsed["text_query"],
    ]):
        rem = re.sub(r"\b(20\d{2}|25\d{2})(?:[-/]\d{1,2}(?:[-/]\d{1,2})?)?\b", "", q_raw)
        rem = re.sub(r"\b\d{1,2}[-/]\d{1,2}[-/](?:20\d{2}|25\d{2})\b", "", rem)
        rem = re.sub(r"^(?:หารูป|ค้นหารูป|หาภาพ|ค้นหา|แสดงรูป|find|search|show)\s*", "", rem, flags=re.IGNORECASE)
        for _dt_w in ("ปีที่แล้ว", "ปีนี้", "เดือนที่แล้ว", "last year", "this year", "last month", "เมื่อ", "ในปี", "ปี", "เดือน"):
            rem = rem.replace(_dt_w, " ")
        for _mn in _MONTH_MAP.keys():
            rem = re.sub(re.escape(_mn), " ", rem, flags=re.IGNORECASE)
        rem = re.sub(r"\s+", " ", rem).strip()
        if len(rem) >= 2:
            parsed["text_query"] = rem

    return parsed


def _row_to_search_item(row: dict[str, Any]) -> dict[str, Any]:
    fp = str(row.get("file_path") or "")
    p = Path(fp)
    btype = str(row.get("blur_type") or "sharp")
    dest = str(row.get("destination_path") or "")
    active = dest if (dest and Path(dest).is_file()) else fp
    return {
        "path": fp,
        "active_path": active,
        "filename": p.name,
        "folder": str(p.parent),
        "input_dir": str(row.get("input_dir") or p.parent),
        "captured_at": str(row.get("captured_at") or "")[:16].replace("T", " "),
        "file_size": int(row.get("file_size") or 0),
        "width": int(row.get("width") or 0),
        "height": int(row.get("height") or 0),
        "sharpness": round(float(row.get("effective_sharpness") or row.get("laplacian_var") or 0.0), 1),
        "center_sharpness": round(float(row.get("center_sharpness") or 0.0), 1),
        "border_sharpness": round(float(row.get("border_sharpness") or 0.0), 1),
        "max_patch_lap": round(float(row.get("max_patch_lap") or 0.0), 1),
        "motion_ratio": round(float(row.get("motion_ratio") or 1.0), 2),
        "edge_sharpness": round(float(row.get("edge_sharpness") or 0.0), 1),
        "blur_type": btype,
        "blur_type_label": BLUR_TYPE_LABELS.get(btype, btype),
        "category": str(row.get("category") or ""),
        "destination_path": dest,
        "location_name": str(row.get("location_name") or ""),
        "person_labels": [x.strip() for x in str(row.get("person_labels") or "").split(",") if x.strip()],
        "phash": str(row.get("phash") or ""),
        "dup_group_id": row.get("dup_group_id"),
        "set_id": row.get("set_id"),
    }


def _is_search_row_doc_or_screen(rd: dict[str, Any]) -> bool:
    """Detect screenshots, code-screen photos, receipts, and documents so place searches demote them."""
    fp = str(rd.get("destination_path") or rd.get("file_path") or rd.get("path") or "").lower()
    cat = str(rd.get("category") or "").lower()
    if cat in ("documents", "screenshots"):
        return True
    if any(k in fp for k in (
        "screenshot", "screen_shot", "screenrecord", "screencap",
        "ภาพหน้าจอ", "สกรีนช็อต", "receipt", "invoice", "slip", "ใบเสร็จ", "สลิป",
    )):
        return True
    flat_r = float(rd.get("border_flat_ratio") or 0.0)
    white_r = float(rd.get("border_white_ratio") or 0.0)
    b_std = rd.get("border_std")
    if flat_r >= 0.48 or white_r >= 0.38 or (b_std is not None and float(b_std) < 7.0 and flat_r >= 0.25):
        return True
    return False


def _deduplicate_search_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicate copies (same active path, phash, or filename+size) while preserving rank order."""
    import os as _os
    seen_paths: set[str] = set()
    seen_phashes: set[str] = set()
    seen_name_size: set[tuple[str, int]] = set()
    out: list[dict[str, Any]] = []
    for it in items:
        ap = str(it.get("active_path") or it.get("path") or "").strip()
        np_key = _os.path.normcase(ap) if ap else ""
        if np_key and np_key in seen_paths:
            continue
        ph = str(it.get("phash") or "").strip()
        if ph and ph in seen_phashes:
            continue
        fn = str(it.get("filename") or "").strip().lower()
        fsz = int(it.get("file_size") or 0)
        if fn and fsz > 0 and (fn, fsz) in seen_name_size:
            continue
        if np_key:
            seen_paths.add(np_key)
        if ph:
            seen_phashes.add(ph)
        if fn and fsz > 0:
            seen_name_size.add((fn, fsz))
        out.append(it)
    return out



_SIGLIP_TEXT_CACHE = {"model": None, "processor": None, "model_name": None, "failed": False}

def _get_siglip_text_vec(prompt: str, model_name: str):
    if _SIGLIP_TEXT_CACHE["failed"]:
        return None
    try:
        import torch, numpy as np
        from transformers import AutoProcessor, AutoModel
        if _SIGLIP_TEXT_CACHE["model"] is None or _SIGLIP_TEXT_CACHE["model_name"] != model_name:
            proc = AutoProcessor.from_pretrained(model_name)
            mdl = AutoModel.from_pretrained(model_name)
            mdl.eval()
            _SIGLIP_TEXT_CACHE["processor"] = proc
            _SIGLIP_TEXT_CACHE["model"] = mdl
            _SIGLIP_TEXT_CACHE["model_name"] = model_name
        proc = _SIGLIP_TEXT_CACHE["processor"]
        mdl = _SIGLIP_TEXT_CACHE["model"]
        inputs = proc(text=[prompt], padding="max_length", truncation=True, return_tensors="pt")
        with torch.no_grad():
            feat = mdl.get_text_features(**inputs)
        if hasattr(feat, "pooler_output") and feat.pooler_output is not None:
            vec = feat.pooler_output[0].detach().cpu().numpy().astype(np.float32)
        else:
            vec = feat[0].detach().cpu().numpy().astype(np.float32)
        return vec
    except Exception:
        _SIGLIP_TEXT_CACHE["failed"] = True
        return None

class _BorrowedConnProxy:
    """Proxy wrapping CacheManager._conn so keyword helpers reuse the shared connection."""
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return self._conn.cursor()

    def close(self):
        return None


def _query_photo_cache_keywords(cache_manager, query_text: str, limit: int = 5000, allow_siglip: bool = True):
    import sqlite3, numpy as np
    from pathlib import Path
    q = (query_text or "").strip().lower()
    if not q:
        return []
    shared_conn = getattr(cache_manager, "_conn", None)
    shared_lock = getattr(cache_manager, "_lock", None)
    if shared_conn is not None:
        if shared_lock is not None:
            with shared_lock:
                return _query_photo_cache_keywords_inner(_BorrowedConnProxy(shared_conn), query_text, q, limit, allow_siglip)
        return _query_photo_cache_keywords_inner(_BorrowedConnProxy(shared_conn), query_text, q, limit, allow_siglip)

    db_path = getattr(cache_manager, "db_path", "cache.db")
    if not Path(db_path).exists():
        return []
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        return _query_photo_cache_keywords_inner(con, query_text, q, limit, allow_siglip)
    finally:
        try:
            con.close()
        except Exception:
            pass


def _query_photo_cache_keywords_inner(con, query_text: str, q: str, limit: int = 5000, allow_siglip: bool = True):
    import numpy as np
    cur = con.cursor()
    # 00. Hybrid Multi-Faceted Intent Search (combines location + year/month + traits with AND)
    _hybrid_res = _run_hybrid_query(cur, query_text, limit)
    if _hybrid_res is not None:
        con.close()
        return _hybrid_res


    # 0b. Exact GPS-radius Landmarks (separates CentralWorld vs Siam Paragon, IMPACT, Suan Luang R.9)
    try:
        from core.search_synonyms import load_places_data
        _places = load_places_data()
    except ImportError:
        from search_synonyms import load_places_data
        _places = load_places_data()

    gps_landmarks = {
        k: (float(v[0]), float(v[1]), float(v[2]))
        for k, v in _places.get("gps_landmarks_exact", {}).items()
    }
    q_norm = _norm_thai_place(q)
    for lm_name, (t_lat, t_lon, radius) in sorted(gps_landmarks.items(), key=lambda kv: len(_norm_thai_place(kv[0])), reverse=True):
        if _norm_thai_place(lm_name) in q_norm:
            try:
                rows = [dict(r) for r in cur.execute(
                    "SELECT * FROM photo_cache WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL AND abs(gps_lat - ?) <= ? AND abs(gps_lon - ?) <= ? ORDER BY quality_score DESC LIMIT ?",
                    (t_lat, radius, t_lon, radius, limit)
                ).fetchall()]
                con.close()
                return rows
            except Exception:
                pass

    # 0c. Popular Thai Landmarks & Location Aliases (loaded from places_data.json)
    landmark_aliases = _places.get("landmark_aliases", {})
    q_norm = q.replace(" ", "").lower()
    for landmark, aliases in landmark_aliases.items():
        if landmark.replace(" ", "").lower() in q_norm:
            clauses = []
            params = []
            for a in aliases:
                like_a = f"%{a.lower()}%"
                clauses.append("(lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ?)")
                params.extend([like_a, like_a])
            sql_lm = f"SELECT * FROM photo_cache WHERE {' OR '.join(clauses)} ORDER BY quality_score DESC LIMIT ?"
            params.append(limit)
            try:
                rows = [dict(r) for r in cur.execute(sql_lm, params).fetchall()]
                con.close()
                return rows
            except Exception:
                pass

    # 0a. Year Range search (e.g. 2555-2569, 2020-2023, 2565 ถึง 2567)
    m_range = re.search(r"(25\d{2}|20\d{2}|19\d{2})\s*(?:-|–|ถึง|to)\s*(25\d{2}|20\d{2}|19\d{2})", q)
    if m_range:
        y1 = int(m_range.group(1))
        y2 = int(m_range.group(2))
        y1 = y1 - 543 if y1 >= 2400 else y1
        y2 = y2 - 543 if y2 >= 2400 else y2
        y_start, y_end = min(y1, y2), max(y1, y2)
        clauses = []
        params = []
        for yr in range(y_start, y_end + 1):
            clauses.append("(file_path LIKE ? OR coalesce(captured_at,'') LIKE ? OR coalesce(created_at,'') LIKE ?)")
            like_yr = f"%{yr}%"
            params.extend([like_yr, like_yr, like_yr])
        sql_rng = f"SELECT * FROM photo_cache WHERE {' OR '.join(clauses)} ORDER BY quality_score DESC LIMIT ?"
        params.append(limit)
        try:
            rows = [dict(r) for r in cur.execute(sql_rng, params).fetchall()]
            con.close()
            return rows
        except Exception:
            try:
                c2 = ["file_path LIKE ?" for _ in range(y_start, y_end + 1)]
                p2 = [f"%{yr}%" for yr in range(y_start, y_end + 1)] + [limit]
                rows = [dict(r) for r in cur.execute(f"SELECT * FROM photo_cache WHERE {' OR '.join(c2)} ORDER BY quality_score DESC LIMIT ?", p2).fetchall()]
                con.close()
                return rows
            except Exception:
                pass

    # 0. Flexible Date/Month/Year search (Thai BE/CE, any order: วัน-เดือน-ปี, ปี-เดือน-วัน, เดือน ปี, etc.)
    thai_months = {
        "มกราคม": 1, "ม.ค.": 1, "มค": 1, "jan": 1, "january": 1,
        "กุมภาพันธ์": 2, "ก.พ.": 2, "กพ": 2, "feb": 2, "february": 2,
        "มีนาคม": 3, "มี.ค.": 3, "มีค": 3, "mar": 3, "march": 3,
        "เมษายน": 4, "เม.ย.": 4, "เมย": 4, "apr": 4, "april": 4,
        "พฤษภาคม": 5, "พ.ค.": 5, "พค": 5, "may": 5,
        "มิถุนายน": 6, "มิ.ย.": 6, "มิย": 6, "jun": 6, "june": 6,
        "กรกฎาคม": 7, "ก.ค.": 7, "กค": 7, "jul": 7, "july": 7,
        "สิงหาคม": 8, "ส.ค.": 8, "สค": 8, "aug": 8, "august": 8,
        "กันยายน": 9, "ก.ย.": 9, "กย": 9, "sep": 9, "september": 9,
        "ตุลาคม": 10, "ต.ค.": 10, "ตค": 10, "oct": 10, "october": 10,
        "พฤศจิกายน": 11, "พ.ย.": 11, "พย": 11, "nov": 11, "november": 11,
        "ธันวาคม": 12, "ธ.ค.": 12, "ธค": 12, "dec": 12, "december": 12,
    }
    found_year = None
    found_month = None
    found_day = None

    # Pattern A: numeric dates like 2023-01-12, 2023/01/12, 12/01/2566, 12-01-2023
    m_num_ymd = re.search(r"\b(25\d{2}|20\d{2}|19\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})\b", q)
    m_num_dmy = re.search(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](25\d{2}|20\d{2}|19\d{2})\b", q)
    if m_num_ymd:
        yr = int(m_num_ymd.group(1))
        found_year = yr - 543 if yr >= 2400 else yr
        found_month = int(m_num_ymd.group(2))
        found_day = int(m_num_ymd.group(3))
    elif m_num_dmy:
        found_day = int(m_num_dmy.group(1))
        found_month = int(m_num_dmy.group(2))
        yr = int(m_num_dmy.group(3))
        found_year = yr - 543 if yr >= 2400 else yr
    else:
        # Pattern B: free-order text (Thai/English month names + optional day + optional year)
        m_yr = re.search(r"(?:ปี\s*)?(25\d{2}|20\d{2}|19\d{2})", q)
        if m_yr:
            yr = int(m_yr.group(1))
            found_year = yr - 543 if yr >= 2400 else yr
        for m_name, m_val in thai_months.items():
            if m_name in q:
                found_month = m_val
                break
        if found_month or found_year:
            # Remove year and month name before looking for a 1-2 digit day
            q_rem = re.sub(r"(?:ปี\s*)?(25\d{2}|20\d{2}|19\d{2})", " ", q)
            for m_name in thai_months:
                if m_name in q_rem:
                    q_rem = q_rem.replace(m_name, " ")
            m_day = re.search(r"(?:วันที่\s*|วัน\s*)?\b(0?[1-9]|[12]\d|3[01])\b", q_rem)
            if m_day and (found_month is not None):
                found_day = int(m_day.group(1))

    if found_year or found_month or found_day:
        if found_year and found_month and found_day:
            pat_fn = f"%{found_year}{found_month:02d}{found_day:02d}%"
            pat_iso = f"%{found_year}-{found_month:02d}-{found_day:02d}%"
        elif found_year and found_month:
            pat_fn = f"%{found_year}{found_month:02d}%"
            pat_iso = f"%{found_year}-{found_month:02d}%"
        elif found_year:
            pat_fn = f"%{found_year}%"
            pat_iso = f"%{found_year}%"
        elif found_month and found_day:
            pat_fn = f"%_____{found_month:02d}{found_day:02d}%"
            pat_iso = f"%-{found_month:02d}-{found_day:02d}%"
        else:
            pat_fn = f"%_____{found_month:02d}%"
            pat_iso = f"%-{found_month:02d}-%"
        try:
            rows = [dict(r) for r in cur.execute(
                "SELECT * FROM photo_cache WHERE (file_path LIKE ? OR coalesce(captured_at,'') LIKE ? OR coalesce(created_at,'') LIKE ?) ORDER BY quality_score DESC LIMIT ?",
                (pat_fn, pat_iso, pat_iso, limit)
            ).fetchall()]
            con.close()
            return rows
        except Exception:
            try:
                rows = [dict(r) for r in cur.execute(
                    "SELECT * FROM photo_cache WHERE file_path LIKE ? ORDER BY quality_score DESC LIMIT ?",
                    (pat_fn, limit)
                ).fetchall()]
                con.close()
                return rows
            except Exception:
                pass

    # 1. Exact metadata queries for Bokeh & People (far more accurate than text guessing)
    if any(k in q for k in ("โบเก้", "bokeh", "หน้าชัดหลังเบลอ", "หน้าชัดหลังละลาย", "ละลายหลัง")):
        try:
            rows = [dict(r) for r in cur.execute(
                "SELECT * FROM photo_cache WHERE (COALESCE(has_bokeh_subject, 0) = 1 OR COALESCE(bokeh_score, 0.0) >= 0.5 OR LOWER(COALESCE(blur_type, '')) IN ('bokeh', 'portrait_dof')) ORDER BY COALESCE(bokeh_score, 0.0) DESC, quality_score DESC LIMIT ?",
                (limit,)
            ).fetchall()]
            con.close()
            return rows
        except Exception:
            pass

    if any(k in q for k in ("ยิ้มตาหยี", "รูปยิ้มตาหยี", "รูปตาหยี", "ตาหยี", "รูปยิ้ม", "รอยยิ้ม", "ยิ้ม", "smile", "smiling", "squint")):
        try:
            cols = {r[1] for r in cur.execute("PRAGMA table_info(photo_cache)").fetchall()}
            has_smile = "smile_score" in cols and "is_smiling_squint" in cols
            if has_smile:
                rows = [dict(r) for r in cur.execute(
                    "SELECT * FROM photo_cache WHERE COALESCE(is_smiling_squint, 0) = 1 OR COALESCE(smile_score, 0.0) >= 0.45 "
                    "ORDER BY COALESCE(is_smiling_squint, 0) DESC, COALESCE(smile_score, 0.0) DESC, quality_score DESC LIMIT ?",
                    (limit,),
                ).fetchall()]
                if not rows:
                    # Fallback for legacy cache.db rows without smile_score/is_smiling_squint
                    rows = [dict(r) for r in cur.execute(
                        "SELECT * FROM photo_cache WHERE faces_detected >= 1 AND COALESCE(eyes_closed, 0) = 0 "
                        "AND (blur_type IS NULL OR blur_type IN ('sharp', 'bokeh', 'portrait_dof')) "
                        "ORDER BY quality_score DESC, faces_detected DESC LIMIT ?",
                        (limit,),
                    ).fetchall()]
            else:
                rows = [dict(r) for r in cur.execute(
                    "SELECT * FROM photo_cache WHERE faces_detected >= 1 AND COALESCE(eyes_closed, 0) = 0 "
                    "AND (blur_type IS NULL OR blur_type IN ('sharp', 'bokeh', 'portrait_dof')) "
                    "ORDER BY quality_score DESC, faces_detected DESC LIMIT ?",
                    (limit,),
                ).fetchall()]
            con.close()
            return rows
        except Exception:
            pass

    if any(k in q for k in ("บุคคล", "คน", "เซลฟี่", "selfie", "portrait")):
        try:
            rows = [dict(r) for r in cur.execute(
                "SELECT * FROM photo_cache WHERE faces_detected >= 1 ORDER BY faces_detected DESC, quality_score DESC LIMIT ?",
                (limit,)
            ).fetchall()]
            con.close()
            return rows
        except Exception:
            pass

    # 2. Location-first check: match location_name or folder/file_path directly for place names
    q_raw = str(q or '').lower()
    q_raw = q_raw.replace('bamg poo', 'bamgpoo')
    q_raw = q_raw.replace('จิม ทอมป์สัน ฟาร์ม', 'jim thompson farm').replace('จิมทอมป์สันฟาร์ม', 'jim thompson farm').replace('จิม ทอมป์สัน', 'jim thompson').replace('จิมทอมป์สัน', 'jim thompson')
    q_raw = q_raw.replace('bang poo', 'bamgpoo').replace('bangpoo', 'bamgpoo').replace('bamg poo', 'bamgpoo').replace('ko rat', 'นครราชสีมา').replace('korat', 'นครราชสีมา')
    q = q_raw
    location_aliases = {
        k: list(v) for k, v in _places.get("location_aliases", {}).items()
    }
  # รวมคำพ้องจาก location_aliases เดิม + core/search_synonyms.py
  # 2.5 Intent-based SQL filtering (เช่น "หน้าชัดหลังเบลอ", "รูปวิว", "คมชัด", "เบลอ")
    try:
        from search_synonyms import detect_intent_sql
    except ImportError:
        try:
            from core.search_synonyms import detect_intent_sql
        except ImportError:
            detect_intent_sql = None

    if detect_intent_sql:
        intent_clauses = detect_intent_sql(q)
        if intent_clauses:
            sql_intent = f"SELECT * FROM photo_cache WHERE {' AND '.join(intent_clauses)} ORDER BY quality_score DESC LIMIT ?"
            try:
                intent_rows = [dict(r) for r in cur.execute(sql_intent, [limit]).fetchall()]
                con.close()
                return intent_rows
            except Exception:
                pass
    terms = []
    if q in location_aliases:
        terms.extend(location_aliases[q])
    try:
        from search_synonyms import expand_location_terms
    except ImportError:
        try:
            from core.search_synonyms import expand_location_terms
        except ImportError:
            expand_location_terms = None

    if expand_location_terms:
        syn_terms = expand_location_terms(q)
        if len(syn_terms) > 1:
            for t in syn_terms:
                if t not in terms:
                    terms.append(t)

    if terms:
        clauses = []
        params = []
        for t in terms:
            like_t = f"%{t}%"
            clauses.append("(lower(coalesce(location_name, '')) LIKE ? OR lower(file_path) LIKE ? OR lower(coalesce(input_dir, '')) LIKE ? OR lower(coalesce(destination_path, '')) LIKE ?)")
            params.extend([like_t, like_t, like_t, like_t])
        sql_loc = f"SELECT * FROM photo_cache WHERE {' OR '.join(clauses)} ORDER BY quality_score DESC LIMIT ?"
        params.append(limit)
        try:
            loc_rows = [dict(r) for r in cur.execute(sql_loc, params).fetchall()]
            con.close()
            return loc_rows
        except Exception:
            con.close()
            return []


    # 3. Map Thai object/scene keywords to descriptive English prompts for SigLIP
    thai_to_en = {
        "ดอกไม้": "a photo of flowers, blossoms, petals",
        "นก": "a photo of a bird or birds",
        "วิว": "a scenic landscape view of nature",
        "ธรรมชาติ": "a photo of nature, trees, plants, forest",
        "ทะเล": "a photo of a beach, sea, ocean",
        "ภูเขา": "a photo of mountains and hills",
        "อาหาร": "a photo of food, dish, meal",
        "แมว": "a photo of a cat",
        "หมา": "a photo of a dog",
    }
    if q in thai_to_en:
        en_prompt = thai_to_en[q]
    elif any("\u0e00" <= ch <= "\u0e7f" for ch in q):
        # Raw Thai word not in dictionary (likely a place name/province not yet GPS-tagged):
        # do exact metadata lookup only so SigLIP won't return random poster/outdoor photos
        like_q = f"%{q}%"
        try:
            rows = [dict(r) for r in cur.execute(
                "SELECT * FROM photo_cache WHERE (lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ? OR lower(coalesce(category,'')) LIKE ? OR lower(coalesce(person_labels,'')) LIKE ?) ORDER BY quality_score DESC LIMIT ?",
                (like_q, like_q, like_q, like_q, limit)
            ).fetchall()]
        except Exception:
            rows = []
        con.close()
        return rows
    else:
        en_prompt = f"a photo of {q}"

    # 4. Real SigLIP semantic search against photo_cache.siglip_embedding
    if allow_siglip:
        try:
            rows_emb = cur.execute(
                "SELECT * FROM photo_cache WHERE siglip_embedding IS NOT NULL AND length(siglip_embedding) > 0"
            ).fetchall()
            if rows_emb:
                raw_name = (rows_emb[0]["embedding_model"] or "google/siglip-base-patch16-224")
                base_model_name = raw_name.split("::")[0]
                q_vec = _get_siglip_text_vec(en_prompt, base_model_name)
                if q_vec is not None:
                    q_norm = float(np.linalg.norm(q_vec)) + 1e-8
                    scored = []
                    for r in rows_emb:
                        emb = np.frombuffer(r["siglip_embedding"], dtype=np.float32)
                        if emb.shape[0] == q_vec.shape[0]:
                            sim = float(np.dot(emb, q_vec) / ((float(np.linalg.norm(emb)) + 1e-8) * q_norm))
                            scored.append((sim, dict(r)))
                    if scored:
                        scored.sort(key=lambda x: x[0], reverse=True)
                        best = [d for s, d in scored if s >= 0.18][:limit]
                        if best:
                            con.close()
                            return best
        except Exception:
            pass

    # 5. Fallback: metadata search across all indexed fields
    try:
        from core.search_synonyms import expand_location_terms
        syns = expand_location_terms(q)
    except Exception:
        syns = [q]
    terms = list(dict.fromkeys([q] + [s for s in (syns or []) if s]))[:12]
    like_clauses = []
    like_params: list[object] = []
    for term in terms:
        like_q = f"%{term}%"
        like_clauses.append(
            "(lower(file_path) LIKE ? OR lower(coalesce(input_dir,'')) LIKE ? "
            "OR lower(coalesce(destination_path,'')) LIKE ? OR lower(coalesce(category,'')) LIKE ? "
            "OR lower(coalesce(location_name,'')) LIKE ? OR lower(coalesce(person_labels,'')) LIKE ? "
            "OR lower(coalesce(captured_at,'')) LIKE ?)"
        )
        like_params.extend([like_q, like_q, like_q, like_q, like_q, like_q, like_q])
    sql = f"SELECT * FROM photo_cache WHERE ({' OR '.join(like_clauses)}) ORDER BY COALESCE(quality_score, effective_sharpness, 0) DESC LIMIT ?"
    like_params.append(limit)
    try:
        rows = [dict(r) for r in cur.execute(sql, tuple(like_params)).fetchall()]
    except Exception:
        rows = []
    con.close()
    return rows


def _score_and_rank_poi_rows(
    rows: list[dict[str, Any]],
    query: str,
    heard_transcript: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Rank candidate rows using additive POI Alias Cluster, GPS place_id, phonetic, and core+area/category bonuses.

    Never drops candidates prematurely; returns (ranked_rows, best_match_tier).
    """
    if not rows:
        return [], "none"
    try:
        from difflib import SequenceMatcher
        from core.search_synonyms import (
            _POI_CATEGORY_KEYWORDS,
            match_poi_clusters,
            normalize_multilingual_text,
            parse_core_area_category_query,
            phonetic_skeleton,
            strip_thai_tone_marks,
        )
    except Exception:
        return rows, "exact"

    q_norm = normalize_multilingual_text(query)
    q_compact = q_norm.replace(" ", "")
    q_notone = strip_thai_tone_marks(q_compact)
    q_phon = phonetic_skeleton(query)
    ht_norm = normalize_multilingual_text(heard_transcript or "")
    ht_phon = phonetic_skeleton(heard_transcript or "")

    parts = parse_core_area_category_query(query)
    core_norm = parts.get("core") or q_norm
    core_compact = core_norm.replace(" ", "")
    core_phon = phonetic_skeleton(core_norm)
    areas = parts.get("areas") or []
    cat_terms = parts.get("category_terms") or []
    cat_kinds = parts.get("categories") or []
    extra_cat_kws: list[str] = list(cat_terms)
    for ck in cat_kinds:
        extra_cat_kws.extend(_POI_CATEGORY_KEYWORDS.get(ck, ()))

    clusters = match_poi_clusters(query, heard_transcript=heard_transcript)[:5]

    scored: list[tuple[float, str, int, dict[str, Any]]] = []
    best_overall_tier = "close"

    for idx, rd in enumerate(rows):
        loc_raw = str(rd.get("location_name") or "")
        fp_raw = str(rd.get("file_path") or "")
        dst_raw = str(rd.get("destination_path") or "")
        cat_raw = str(rd.get("category") or "")
        pers_raw = str(rd.get("person_labels") or "")
        hay_norm = normalize_multilingual_text(f"{loc_raw} {fp_raw} {dst_raw} {cat_raw} {pers_raw}")
        hay_compact = hay_norm.replace(" ", "")
        hay_notone = strip_thai_tone_marks(hay_compact)
        loc_norm = normalize_multilingual_text(loc_raw)
        loc_phon = phonetic_skeleton(loc_raw)
        fname_stem = normalize_multilingual_text(Path(fp_raw).stem) if fp_raw else ""
        fname_phon = phonetic_skeleton(fname_stem)

        score = 0.0
        row_tier = "close"

        # 1. Direct query / core-name match
        if q_compact and q_compact in hay_compact:
            score += 50.0
            row_tier = "exact"
        elif q_notone and q_notone in hay_notone:
            score += 42.0
            row_tier = "exact"
        elif core_compact and len(core_compact) >= 2 and core_compact in hay_compact:
            score += 36.0
            row_tier = "exact"

        # 2. POI Alias Cluster & same place_id / GPS coordinate bonus (additive, never drops!)
        glat = rd.get("gps_lat")
        glon = rd.get("gps_lon")
        has_gps = glat is not None and glon is not None and (float(glat or 0.0) != 0.0 or float(glon or 0.0) != 0.0)
        for cl in clusters:
            cl_bonus = 0.0
            if has_gps:
                try:
                    from core.smart_organizer import haversine_km
                    dist_km = haversine_km(float(glat), float(glon), float(cl["lat"]), float(cl["lon"]))
                    r_km = float(cl["radius_km"])
                    if dist_km <= r_km:
                        cl_bonus += 45.0
                        if cl.get("match_tier") in ("exact", "alias"):
                            row_tier = "exact"
                    elif dist_km <= r_km * 2.5:
                        cl_bonus += 22.0
                except Exception:
                    pass
            for al_norm in cl.get("norm_names") or []:
                al_c = al_norm.replace(" ", "")
                if al_c and len(al_c) >= 2 and al_c in hay_compact:
                    cl_bonus += 35.0 if cl.get("match_tier") in ("exact", "alias") else 24.0
                    if cl.get("match_tier") in ("exact", "alias"):
                        row_tier = "exact"
                    break
            if cl_bonus > 0.0:
                score += cl_bonus
                break

        # 3. Phonetic / heard_transcript similarity bonus
        for p_sk in (q_phon, core_phon, ht_phon):
            if not p_sk or len(p_sk) < 3:
                continue
            if p_sk in loc_phon or p_sk in fname_phon:
                score += 24.0
                break
            if loc_phon:
                sim = SequenceMatcher(None, p_sk, loc_phon[: len(p_sk) + 6]).ratio()
                if sim >= 0.72:
                    score += 18.0 * sim
                    break
            if fname_phon:
                sim = SequenceMatcher(None, p_sk, fname_phon[: len(p_sk) + 6]).ratio()
                if sim >= 0.72:
                    score += 14.0 * sim
                    break

        if ht_norm and ht_norm != q_norm and ht_norm.replace(" ", "") in hay_compact:
            score += 20.0

        # 4. Core + Area / Category additive bonuses
        if areas:
            for ar in areas:
                if ar.replace(" ", "") in hay_compact:
                    score += 14.0
                    break
        if extra_cat_kws:
            for kw in extra_cat_kws:
                k_c = normalize_multilingual_text(kw).replace(" ", "")
                if k_c and k_c in hay_compact:
                    score += 10.0
                    break

        # 5. Small quality tie-breaker & demote screenshots/code-screens for place/city queries
        q_val = float(rd.get("quality_score") or rd.get("effective_sharpness") or 0.0)
        score += min(5.0, max(0.0, q_val / 50.0))
        if _is_search_row_doc_or_screen(rd):
            score -= 85.0
            row_tier = "close"

        if row_tier == "exact":
            best_overall_tier = "exact"
        scored.append((score, row_tier, -idx, rd))

    scored.sort(key=lambda item: (item[0], 1 if item[1] == "exact" else 0, item[2]), reverse=True)
    return [item[3] for item in scored], best_overall_tier


def _gather_poi_cluster_rows(
    cache_manager: "CacheManager",
    query: str,
    heard_transcript: str = "",
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Collect candidate rows from photo_cache matching any resolved POI cluster (GPS or aliases)."""
    try:
        from core.search_synonyms import match_poi_clusters
    except Exception:
        return []
    clusters = match_poi_clusters(query, heard_transcript=heard_transcript)[:3]
    if not clusters:
        return []

    clauses: list[str] = []
    params: list[object] = []
    for cl in clusters:
        r_deg = max(0.01, float(cl["radius_km"]) / 111.0)
        lat = float(cl["lat"])
        lon = float(cl["lon"])
        clauses.append(
            "(gps_lat IS NOT NULL AND gps_lon IS NOT NULL "
            "AND gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)"
        )
        params.extend([lat - r_deg, lat + r_deg, lon - r_deg, lon + r_deg])
        for al in (cl.get("aliases") or [])[:8]:
            al_s = str(al or "").strip()
            if len(al_s) >= 2:
                pat = f"%{al_s}%"
                clauses.append(
                    "(COALESCE(location_name, '') LIKE ? COLLATE NOCASE "
                    "OR file_path LIKE ? COLLATE NOCASE "
                    "OR COALESCE(destination_path, '') LIKE ? COLLATE NOCASE)"
                )
                params.extend([pat, pat, pat])
    if not clauses:
        return []
    sql = f"SELECT * FROM photo_cache WHERE ({' OR '.join(clauses)}) ORDER BY COALESCE(quality_score, effective_sharpness, 0) DESC LIMIT ?"
    params.append(int(limit))
    try:
        with cache_manager._lock:
            return [dict(r) for r in cache_manager._conn.execute(sql, tuple(params)).fetchall()]
    except Exception:
        return []


def _scan_local_folder_fallback(
    folder_hint: str,
    text_hint: str = "",
    date_from: str = "",
    date_to: str = "",
    extra_roots: Optional[list[Path]] = None,
    limit: int = 5000,
    max_seconds: float = 1.5,
) -> list[dict[str, Any]]:
    """Scan local filesystem folders when cache.db has no indexed rows matching folder_hint."""
    import time as _time
    deadline = _time.monotonic() + max(0.2, float(max_seconds or 1.5))
    candidates: list[Path] = []
    if folder_hint:
        p_direct = Path(folder_hint)
        if p_direct.is_dir():
            candidates.append(p_direct)
        home = Path.home()
        for sub in (home / folder_hint, home / "Downloads", home / "Pictures", home / "Desktop"):
            if sub.is_dir() and folder_hint.lower() in sub.name.lower() and sub not in candidates:
                candidates.append(sub)
    for r in (extra_roots or []):
        if r and Path(r).is_dir():
            rp = Path(r)
            if not folder_hint or folder_hint.lower() in str(rp).lower():
                if rp not in candidates:
                    candidates.append(rp)

    items: list[dict[str, Any]] = []
    hint_low = (text_hint or "").strip().lower()
    for root in candidates:
        if _time.monotonic() > deadline:
            break
        for dirpath, dnames, fnames in os.walk(root):
            if _time.monotonic() > deadline:
                break
            # Skip hidden/output/venv folders
            dnames[:] = [d for d in dnames if not d.startswith(".") and d not in ("venv", "__pycache__", config.OUTPUT_SUBDIR_NAME)]
            for fn in fnames:
                if _time.monotonic() > deadline:
                    return items
                fp = Path(dirpath) / fn
                if not is_supported_image_file(fp):
                    continue
                if hint_low and hint_low not in str(fp).lower():
                    continue
                try:
                    st = fp.stat()
                    dt_str = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
                    if date_from and dt_str < date_from:
                        continue
                    if date_to and dt_str > date_to:
                        continue
                    items.append(
                        {
                            "path": str(fp),
                            "active_path": str(fp),
                            "filename": fn,
                            "folder": str(fp.parent),
                            "input_dir": str(root),
                            "captured_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                            "file_size": int(st.st_size),
                            "width": 0,
                            "height": 0,
                            "sharpness": 0.0,
                            "center_sharpness": 0.0,
                            "border_sharpness": 0.0,
                            "max_patch_lap": 0.0,
                            "motion_ratio": 1.0,
                            "edge_sharpness": 0.0,
                            "blur_type": "sharp",
                            "blur_type_label": BLUR_TYPE_LABELS["sharp"],
                            "category": "",
                            "destination_path": "",
                            "location_name": "",
                            "person_labels": [],
                        }
                    )
                    if len(items) >= limit:
                        return items
                except OSError:
                    continue
    return items


class SecretarySearchEngine:
    """Stateful multi-turn Interactive Local Folder Search Assistant backed by cache.db + filesystem."""

    def __init__(self, cache_manager: "CacheManager") -> None:
        self.cache_manager = cache_manager
        self._sessions: dict[str, dict[str, Any]] = {}

    def _get_session(self, session_key: str) -> dict[str, Any]:
        key = (session_key or "default").strip() or "default"
        return self._sessions.setdefault(
            key,
            {"last_results": [], "last_query": "", "history": [], "undo_stack": []},
        )

    def search(
        self,
        query: str,
        session_key: str = "default",
        active_input_dir: Optional[str] = None,
        now: Optional[datetime] = None,
        limit: int = 5000,
        lang: Optional[str] = None,
        allow_siglip: bool = True,
        allow_fs_fallback: bool = True,
        status_snapshot: Optional[dict[str, Any]] = None,
        candidate_queries: Optional[list[str]] = None,
        source: str = "text",
        mic_lang: Optional[str] = None,
        heard_transcript: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute a natural-language search or multi-turn follow-up filter (with Multi-Alias Union Search)."""
        q_str = str(query or "").strip()
        q_compact = _compact_thai_spaces(q_str)
        parsed_probe = parse_secretary_query(q_compact or q_str, now=now)
        if parsed_probe.get("intent") == "undo":
            return self.execute_action(
                action="undo",
                session_key=session_key,
                lang=lang,
            )
        if parsed_probe.get("intent") in ("guided_assistant", "scan_status"):
            return self._handle_assistant_or_status(
                intent=parsed_probe["intent"],
                query=q_str,
                parsed=parsed_probe,
                session_key=session_key,
                lang=lang,
                status_snapshot=status_snapshot or {},
            )
        if (
            parsed_probe.get("intent") == "photo_search"
            and not parsed_probe.get("use_previous_results")
            and not parsed_probe.get("folder_filter")
            and not parsed_probe.get("create_folder_name")
        ):
            alias_candidates: list[str] = []
            seen_cand_low: set[str] = set()

            def _add_cand(c: str) -> None:
                cs = str(c or "").strip()
                if cs and cs.lower() not in seen_cand_low:
                    seen_cand_low.add(cs.lower())
                    alias_candidates.append(cs)

            _add_cand(q_str)
            if q_compact and q_compact != q_str:
                _add_cand(q_compact)
            for cq in (candidate_queries or []):
                _add_cand(cq)
            try:
                from smart_search_helper import get_alias_group
                for a in get_alias_group(q_str):
                    _add_cand(a)
            except Exception:
                pass
            if source == "voice" or (heard_transcript and str(heard_transcript).strip()):
                try:
                    from core.search_synonyms import generate_voice_search_candidates
                    for vc in generate_voice_search_candidates(q_str, heard_transcript=str(heard_transcript or ""))[:10]:
                        _add_cand(vc)
                except Exception:
                    pass
            has_date_constraint = bool(parsed_probe.get("date_from") or parsed_probe.get("month_filter"))
            if not has_date_constraint:
                try:
                    from core.search_synonyms import match_poi_clusters, parse_core_area_category_query
                    _parts = parse_core_area_category_query(q_str)
                    _poi_hits = match_poi_clusters(q_str, heard_transcript=str(heard_transcript or ""))[:2]
                    if _poi_hits:
                        if _parts.get("core") and _parts["core"] != q_str.lower() and not _parts["core"].isdigit():
                            _add_cand(_parts["core"])
                        for _cl in _poi_hits:
                            for _al in (_cl.get("aliases") or [])[:6]:
                                _add_cand(_al)
                except Exception:
                    pass
            if len(alias_candidates) > 1:
                seen_paths: set[str] = set()
                merged_items: list[dict[str, Any]] = []
                raw_rows_by_path: dict[str, dict[str, Any]] = {}
                last_res: dict[str, Any] | None = None
                for idx, cand_q in enumerate(alias_candidates[:10]):
                    sub_res = self._search_single(
                        cand_q,
                        session_key=f"__union_{session_key}_{idx}",
                        active_input_dir=active_input_dir,
                        now=now,
                        limit=limit,
                        allow_siglip=False,
                        lang=lang,
                        allow_fs_fallback=(allow_fs_fallback if idx == 0 else False),
                        heard_transcript=str(heard_transcript or ""),
                    )
                    if last_res is None:
                        last_res = sub_res
                    for it in sub_res.get("items") or []:
                        dedup_key = str(it.get("path") or it.get("active_path") or "")
                        if dedup_key and dedup_key not in seen_paths:
                            seen_paths.add(dedup_key)
                            merged_items.append(it)
                            raw_rows_by_path[dedup_key] = {
                                "file_path": it.get("path", ""),
                                "destination_path": it.get("destination_path", ""),
                                "location_name": it.get("location_name", ""),
                                "category": it.get("category", ""),
                                "person_labels": ",".join(it.get("person_labels") or []),
                                "effective_sharpness": it.get("sharpness", 0.0),
                                "gps_lat": it.get("gps_lat"),
                                "gps_lon": it.get("gps_lon"),
                            }
                    if idx >= 1 and len(merged_items) >= limit:
                        break
                # Additive POI cluster & phonetic ranking (never drops candidates)
                match_tier = "exact"
                if merged_items:
                    for extra_r in _gather_poi_cluster_rows(
                        self.cache_manager,
                        q_str,
                        heard_transcript=str(heard_transcript or ""),
                        limit=min(limit, 250),
                    ):
                        ep = str(extra_r.get("file_path") or "")
                        if ep and ep not in seen_paths:
                            seen_paths.add(ep)
                            it_extra = _row_to_search_item(extra_r)
                            it_extra["gps_lat"] = extra_r.get("gps_lat")
                            it_extra["gps_lon"] = extra_r.get("gps_lon")
                            merged_items.append(it_extra)
                            raw_rows_by_path[ep] = extra_r
                    ranked_raw, match_tier = _score_and_rank_poi_rows(
                        list(raw_rows_by_path.values()),
                        q_str,
                        heard_transcript=str(heard_transcript or ""),
                    )
                    item_by_p = {str(it.get("path") or it.get("active_path") or ""): it for it in merged_items}
                    merged_items = [
                        item_by_p[str(rr.get("file_path") or "")]
                        for rr in ranked_raw
                        if str(rr.get("file_path") or "") in item_by_p
                    ]
                merged_items = _deduplicate_search_items(merged_items)
                sess = self._get_session(session_key)
                sess["last_results"] = merged_items
                sess["last_query"] = query
                sess["history"].append({"query": query, "intent": "photo_search", "count": len(merged_items)})
                folder_counts: dict[str, int] = {}
                for it in merged_items:
                    folder_counts[it["folder"]] = folder_counts.get(it["folder"], 0) + 1
                found_folders = [
                    {"folder": fk, "total_count": cnt}
                    for fk, cnt in sorted(folder_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
                ]
                quick_actions = []
                is_close_only = bool(merged_items) and (match_tier != "exact") and bool(last_res and last_res.get("fallback_used"))
                if merged_items:
                    quick_actions = [
                        {"id": "open_folder", "label": t("sec_act_open_folder", lang=lang), "folder": merged_items[0]["folder"]},
                        {"id": "compare_preview", "label": t("sec_act_compare_preview", lang=lang)},
                        {"id": "move_to_new_folder", "label": t("sec_act_move_to_new_folder", lang=lang)},
                        {"id": "return_to_source", "label": t("sec_act_return_to_source", lang=lang)},
                    ]
                    if is_close_only:
                        _is_th = str(lang or "th").lower().startswith("th")
                        reply = (
                            f"ไม่พบตรงตัว 100% สำหรับ \"{query}\" แต่พบผลใกล้เคียง {len(merged_items):,} รูปจากคลังของคุณค่ะ"
                            if _is_th
                            else f"No 100% exact match for \"{query}\", showing {len(merged_items):,} close match(es) from your library."
                        )
                    else:
                        reply = t("sec_reply_found_photos", lang=lang, count=f"{len(merged_items):,}", folders=f"{len(found_folders):,}")
                else:
                    reply = t("sec_reply_not_found", lang=lang, query=query)
                return {
                    "ok": True,
                    "session_key": session_key,
                    "result_type": "photos",
                    "fallback_used": is_close_only,
                    "match_tier": match_tier if merged_items else "none",
                    "reply": reply,
                    "parsed": parsed_probe,
                    "items": merged_items[:limit],
                    "folders": found_folders,
                    "total": len(merged_items),
                    "quick_actions": quick_actions,
                    "candidate_queries": alias_candidates[:12],
                    "heard_transcript": heard_transcript or (q_str if source == "voice" else ""),
                    "mic_lang": mic_lang or "",
                }
        single_res = self._search_single(
            query=query,
            session_key=session_key,
            active_input_dir=active_input_dir,
            now=now,
            limit=limit,
            allow_siglip=allow_siglip,
            lang=lang,
            allow_fs_fallback=allow_fs_fallback,
            heard_transcript=str(heard_transcript or ""),
        )
        single_res["candidate_queries"] = candidate_queries or [q_str] if q_str else []
        single_res["heard_transcript"] = heard_transcript or (q_str if source == "voice" else "")
        single_res["mic_lang"] = mic_lang or ""
        return single_res

    def _handle_assistant_or_status(
        self,
        intent: str,
        query: str,
        parsed: dict[str, Any],
        session_key: str,
        lang: Optional[str],
        status_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Provide step-by-step guided usage instructions or real-time scan progress & summary."""
        is_th = str(lang or "th").lower().startswith("th")
        run_state = str(status_snapshot.get("run_state") or "idle")
        total_files = int(status_snapshot.get("total_files") or 0)
        processed = int(status_snapshot.get("processed_files") or 0)
        progress = float(status_snapshot.get("progress") or 0.0)
        pct = int(round(progress * 100))
        counts = status_snapshot.get("counts") or {}
        best_c = int(counts.get("best") or 0)
        dup_c = int(counts.get("dup") or 0)
        blur_c = int(counts.get("blurry") or 0)
        set_c = int(counts.get("set") or 0)
        sorted_total = best_c + dup_c + blur_c + set_c
        remaining = max(0, total_files - processed)
        telem = status_snapshot.get("telemetry") or {}
        eta = str(telem.get("remaining_human") or "").strip()
        saved_human = str((status_snapshot.get("storage_saved") or {}).get("total_human") or "0 B")

        if intent == "scan_status":
            if run_state in ("running", "paused"):
                if is_th:
                    reply = (
                        f"กำลัง{'สแกน' if run_state == 'running' else 'พักการสแกน'}: "
                        f"คืบหน้า {pct}% ({processed:,}/{total_files:,} รูป, ยังเหลืออีก {remaining:,} รูป"
                        f"{f', เหลือเวลาประมาณ {eta}' if eta else ''}) • "
                        f"Best Picks: {best_c:,}, ซ้ำ: {dup_c:,}, เบลอ: {blur_c:,}, รอตรวจ: {set_c:,} "
                        f"(หมายเหตุ: ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ)"
                    )
                else:
                    reply = (
                        f"Scan {run_state}: {pct}% complete ({processed:,}/{total_files:,} photos, {remaining:,} remaining"
                        f"{f', ~{eta} left' if eta else ''}) • "
                        f"Best Picks: {best_c:,}, Duplicates: {dup_c:,}, Blurry: {blur_c:,}, Review Sets: {set_c:,} "
                        f"(Note: Screenshots and videos are excluded from scanning)"
                    )
            elif sorted_total > 0:
                if is_th:
                    reply = (
                        f"สแกนเสร็จแล้วค่ะ! สรุปผลทั้งหมด {sorted_total:,} รูป: "
                        f"Best Picks {best_c:,} รูป, รูปซ้ำ {dup_c:,} รูป, รูปเบลอ {blur_c:,} รูป, ชุดภาพรอตรวจ {set_c:,} รูป "
                        f"(ประหยัดพื้นที่ได้ {saved_human}) • ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ • "
                        f"ขั้นตอนต่อไป: แนะนำให้ตรวจสอบรูปซ้ำ/เบลอ หรือส่งออก Best Picks ค่ะ"
                    )
                else:
                    reply = (
                        f"Scan complete! Summary of {sorted_total:,} photos: "
                        f"{best_c:,} Best Picks, {dup_c:,} Duplicates, {blur_c:,} Blurry, {set_c:,} Review Sets "
                        f"(est. {saved_human} saved). Note: Screenshots and videos are excluded from scanning. "
                        f"Next step: review Duplicates/Blurry photos or export Best Picks."
                    )
            else:
                reply = (
                    "ยังไม่ได้เริ่มสแกนค่ะ ขั้นตอนต่อไป: เลือกโฟลเดอร์รูปภาพในแท็บสแกน แล้วกดปุ่ม Start ได้เลยค่ะ (ระบบไม่สแกนรูปแคปเจอร์หน้าจอ (Screenshot) และไม่สแกนวิดีโอ)"
                    if is_th
                    else "No scan is currently running. Next step: select a photo folder on the Scan tab and press Start (Note: Screenshots and videos are excluded from scanning)."
                )
            steps = []
        else:
            if is_th:
                steps = [
                    "1) เลือกโฟลเดอร์รูปภาพต้นทางในแท็บสแกน (หรือเชื่อมต่อ iPhone/USB)",
                    "2) เลือกโหมดจัดระเบียบ (คัดลอก / ย้าย / จัดในโฟลเดอร์เดิม) แล้วกด Start",
                    "3) ตรวจสอบผลในแกลเลอรี: Best Picks, รูปซ้ำ, รูปเบลอ และชุดภาพรอตรวจ (Review Sets)",
                    "4) ลบรูปเบลอ/ซ้ำลงถังขยะ 30 วัน หรือกดส่งออก/คืนโฟลเดอร์ และสำรวจความทรงจำในแท็บ Collections",
                ]
                if run_state == "running":
                    next_hint = f"ตอนนี้กำลังสแกนอยู่ ({pct}%, เหลืออีก {remaining:,} รูป) รอสักครู่นะคะ"
                elif sorted_total > 0:
                    next_hint = f"ตอนนี้มีผลสแกนแล้ว {sorted_total:,} รูป แนะนำขั้นตอนต่อไป: เปิดดู Best Picks หรือตรวจรูปซ้ำ ({dup_c:,} รูป) และรูปเบลอ ({blur_c:,} รูป) ค่ะ"
                else:
                    next_hint = "เริ่มต้นได้โดยเลือกโฟลเดอร์รูปภาพแล้วกดปุ่ม Start ค่ะ"
                reply = f"คำแนะนำการใช้งานทีละขั้นตอน: {next_hint}"
            else:
                steps = [
                    "1) Select your source photo folder on the Scan tab (or connect iPhone/USB).",
                    "2) Choose an organization mode (Copy / Move / In-place) and press Start.",
                    "3) Review results in Gallery: Best Picks, Duplicates, Blurry, and Review Sets.",
                    "4) Move unwanted blurry/duplicate shots to 30-day Trash or export Best Picks, and browse Memories.",
                ]
                if run_state == "running":
                    next_hint = f"Scan is running ({pct}%, {remaining:,} remaining)."
                elif sorted_total > 0:
                    next_hint = f"You have {sorted_total:,} analyzed photos. Next step: review Best Picks or clean up Duplicates ({dup_c:,}) and Blurry ({blur_c:,})."
                else:
                    next_hint = "Start by choosing a photo folder and clicking Start."
                reply = f"Step-by-step guide: {next_hint}"

        sess = self._get_session(session_key)
        sess["last_query"] = query
        sess["history"].append({"query": query, "intent": intent, "count": 0})
        action_name = "guide"
        if intent == "scan_status":
            action_name = "report_progress" if run_state in ("running", "paused") else "report_summary"
        return {
            "ok": True,
            "action": action_name,
            "session_key": session_key,
            "result_type": "assistant",
            "reply": reply,
            "steps": steps,
            "progress_pct": pct,
            "processed_files": processed,
            "total_files": total_files,
            "remaining_files": remaining,
            "next_step": steps[0] if steps else "",
            "parsed": parsed,
            "items": [],
            "folders": [],
            "total": 0,
            "quick_actions": [],
        }

    def _search_single(
        self,
        query: str,
        session_key: str = "default",
        active_input_dir: Optional[str] = None,
        now: Optional[datetime] = None,
        limit: int = 5000,
        allow_siglip: bool = True,
        lang: Optional[str] = None,
        allow_fs_fallback: bool = True,
        heard_transcript: str = "",
    ) -> dict[str, Any]:
        # Top-level Thai -> English landmark alias normalization
        _TH_ALIAS_TOP = {
            "เซ็นทรัลเวิลด์": "centralworld",
            "เซ็นทรัลเวิล": "centralworld",
        }
        if isinstance(query, str):
            for _th, _en in _TH_ALIAS_TOP.items():
                if _th in query:
                    query = query.replace(_th, _en)
        """Execute a natural-language search or multi-turn follow-up filter."""
        sess = self._get_session(session_key)
        parsed = parse_secretary_query(query, now=now)
        intent = parsed["intent"]

        # Case 1: Folder blur ranking
        if intent == "folder_blur_ranking":
            folders = self.cache_manager.get_folder_blur_stats(limit=15)
            if folders:
                top = folders[0]
                reply = t(
                    "sec_reply_blur_ranking",
                    lang=lang,
                    folder_name=Path(top["input_dir"]).name,
                    blurry_count=f"{int(top['blurry_count']):,}",
                    total_count=f"{int(top['total_count']):,}",
                    folder_count=len(folders),
                )
            else:
                reply = t("sec_reply_no_cache_folders", lang=lang)
            sess["last_query"] = query
            sess["history"].append({"query": query, "intent": intent, "count": len(folders)})
            return {
                "ok": True,
                "session_key": session_key,
                "result_type": "folders",
                "reply": reply,
                "parsed": parsed,
                "folders": folders,
                "items": [],
                "total": len(folders),
                "quick_actions": [
                    {"id": "open_folder", "label": t("sec_act_open_top_folder", lang=lang), "folder": folders[0]["input_dir"]}
                ] if folders else [],
            }

        # Case 2: Multi-turn follow-up on previous results
        if parsed["use_previous_results"] and sess["last_results"]:
            filtered = list(sess["last_results"])
            if parsed["sharp_only"] or (parsed["blur_types"] and set(parsed["blur_types"]) <= _SHARP_BLUR_TYPES):
                allowed = set(parsed["blur_types"] or _SHARP_BLUR_TYPES)
                filtered = [
                    it for it in filtered
                    if it.get("blur_type", "sharp") in allowed
                    and it.get("category") != config.FOLDER_BLURRY_OR_CLOSED_EYES
                ]
            elif parsed["blur_types"]:
                allowed = set(parsed["blur_types"])
                filtered = [it for it in filtered if it.get("blur_type", "sharp") in allowed]
            if parsed["unmoved_only"]:
                filtered = [it for it in filtered if not it.get("destination_path")]
            if parsed["location_filter"]:
                lf = parsed["location_filter"].lower()
                filtered = [
                    it for it in filtered
                    if lf in (it.get("location_name") or "").lower() or lf in (it.get("path") or "").lower()
                ]
            if parsed["person_filter"]:
                pf = parsed["person_filter"].lower()
                filtered = [
                    it for it in filtered
                    if any(pf in p.lower() for p in (it.get("person_labels") or []))
                    or pf in (it.get("path") or "").lower()
                ]

            sess["last_results"] = filtered
            sess["last_query"] = query
            sess["history"].append({"query": query, "intent": intent, "count": len(filtered)})

            target_name = parsed["create_folder_name"]
            base_dir = Path(active_input_dir) if active_input_dir else (Path(filtered[0]["folder"]) if filtered else Path.cwd())
            quick_actions: list[dict[str, Any]] = []
            if target_name and filtered:
                target_path = str(base_dir / target_name)
                quick_actions.append(
                    {
                        "id": "create_and_copy",
                        "label": t("sec_act_create_folder", lang=lang, target_name=target_name, count=len(filtered)),
                        "target_folder": target_path,
                        "action_mode": parsed["action_mode"],
                        "paths": [it["active_path"] for it in filtered],
                    }
                )
                reply = t(
                    "sec_reply_followup_ready",
                    lang=lang,
                    count=f"{len(filtered):,}",
                    target_name=target_name,
                    target_path=target_path,
                )
            else:
                reply = t("sec_reply_followup_filtered", lang=lang, count=f"{len(filtered):,}")
                if filtered:
                    quick_actions.extend(
                        [
                            {"id": "move_to_new_folder", "label": t("sec_act_move_to_new_folder", lang=lang)},
                            {"id": "open_folder", "label": t("sec_act_open_folder", lang=lang), "folder": filtered[0]["folder"]},
                        ]
                    )

            return {
                "ok": True,
                "session_key": session_key,
                "result_type": "photos",
                "reply": reply,
                "parsed": parsed,
                "items": filtered[:limit],
                "folders": [],
                "total": len(filtered),
                "quick_actions": quick_actions,
            }

        # Case 3: Cross-folder indexed search in cache.db (+ local filesystem fallback)
        # Quick Thai -> English landmark alias normalization
        _TH_ALIAS = {
            "เซ็นทรัลเวิลด์": "centralworld",
            "เซ็นทรัลเวิล": "centralworld",
            
        }
        _tq = parsed.get("text_query") or ""
        for _th, _en in _TH_ALIAS.items():
            if _th in _tq:
                _tq = _tq.replace(_th, _en)
        parsed["text_query"] = _tq
        rows = self.cache_manager.search_indexed_photos(
            query=parsed["text_query"],
            folder_filter=parsed["folder_filter"],
            date_from=parsed["date_from"],
            date_to=parsed["date_to"],
            month_filter=parsed.get("month_filter", ""),
            location_filter=parsed["location_filter"],
            person_filter=parsed["person_filter"],
            people_only=parsed.get("people_only", False),
            blur_types=parsed["blur_types"] or None,
            categories=parsed["categories"] or None,
            unmoved_only=parsed["unmoved_only"],
            limit=limit,
        )
        # 00. Hybrid Multi-Faceted Offline Search (landmark / year / range / bokeh)
        try:
            _q_hybrid = query
            with self.cache_manager._lock:
                _hrows = _run_hybrid_query(self.cache_manager._conn.cursor(), _q_hybrid, limit)
            logger.debug("HYBRID q=%r -> %s rows", _q_hybrid, len(_hrows) if _hrows is not None else None)
            if _hrows:
                rows = _hrows
        except Exception as _he:
            logger.warning("HYBRID query failed: %s", _he, exc_info=True)
        # Merge in POI cluster matches (place_id / coordinates / aliases) as additive candidates when not date/folder scoped
        if query.strip() and not parsed.get("folder_filter") and not parsed.get("date_from") and not parsed.get("month_filter"):
            _poi_extra = _gather_poi_cluster_rows(
                self.cache_manager,
                query,
                heard_transcript=heard_transcript,
                limit=min(limit, 250),
            )
            if _poi_extra:
                _seen_fp = {str(r.get("file_path") or "") for r in rows}
                for _pr in _poi_extra:
                    _fp = str(_pr.get("file_path") or "")
                    if _fp and _fp not in _seen_fp:
                        _seen_fp.add(_fp)
                        rows.append(_pr)
        match_tier = "exact"
        if rows and query.strip():
            rows, match_tier = _score_and_rank_poi_rows(rows, query, heard_transcript=heard_transcript)
        items = [_row_to_search_item(r) for r in rows]

        # Local filesystem fallback when cache.db has no matches and user specified a folder/text query
        if not items and (parsed["folder_filter"] or parsed["text_query"] or parsed["location_filter"] or parsed["person_filter"] or parsed["blur_types"] or query.strip()):
            home = Path.home()
            default_roots = [
                home / "Pictures",
                home / "Desktop",
                home / "Downloads",
                home / "Documents",
            ]
            extra_roots = ([Path(active_input_dir)] if active_input_dir else []) + [r for r in default_roots if r.exists()]
            hint = parsed["location_filter"] or parsed["person_filter"] or parsed["text_query"] or query.strip()
            # Try candidate normalization (tone-stripped / transliteration / synonyms) across cache.db
            fallback_used = False
            if not rows and query.strip():
                try:
                    from core.search_synonyms import generate_voice_search_candidates
                    _cands = generate_voice_search_candidates(query.strip())
                except Exception:
                    _cands = []
                for _cand in _cands[:8]:
                    if _cand.lower() == (parsed.get("text_query") or "").lower():
                        continue
                    _cand_rows = self.cache_manager.search_indexed_photos(query=_cand, limit=limit)
                    if _cand_rows:
                        rows = _cand_rows
                        items = [_row_to_search_item(r) for r in rows]
                        fallback_used = True
                        break
            # Try smart photo_cache lookup first when cache.db has indexed rows
            if not rows:
                _kw_rows = _query_photo_cache_keywords(self.cache_manager, hint or query, limit=limit, allow_siglip=allow_siglip)
                if _kw_rows:
                    rows = _kw_rows
                    items = [_row_to_search_item(r) for r in rows]
                    fallback_used = True
            # Anti-dead-end fallback across Places, Dates & Trips, Albums, POI phonetics, and filenames in cache.db
            if not rows and query.strip():
                try:
                    from difflib import SequenceMatcher
                    from core.search_synonyms import (
                        normalize_multilingual_text,
                        parse_core_area_category_query,
                        phonetic_skeleton,
                        strip_thai_tone_marks,
                    )
                    _q_nt = strip_thai_tone_marks(normalize_multilingual_text(query.strip()))
                    _parts_fb = parse_core_area_category_query(query.strip())
                    _core_fb = strip_thai_tone_marks(normalize_multilingual_text(_parts_fb.get("core") or ""))
                    _q_ph = phonetic_skeleton(heard_transcript or query.strip())
                    _core_ph = phonetic_skeleton(_parts_fb.get("core") or "")
                    _q_toks = [
                        t for t in re.split(r"\s+", _q_nt)
                        if len(t) >= 2 or any(ord(c) > 127 for c in t)
                    ]
                    if _core_fb and _core_fb not in _q_toks:
                        _q_toks.append(_core_fb)
                    with self.cache_manager._lock:
                        _pool = self.cache_manager._conn.execute(
                            """
                            SELECT input_dir, file_path, file_size, captured_at, width, height,
                                   laplacian_var, center_sharpness, border_sharpness, max_patch_lap,
                                   motion_ratio, edge_sharpness, effective_sharpness,
                                   blur_type, subject_zone_source, faces_detected, eyes_closed,
                                   category, reject_reason, destination_path,
                                   gps_lat, gps_lon, location_name, person_labels, updated_at
                            FROM photo_cache
                            WHERE COALESCE(location_name, '') != ''
                               OR COALESCE(captured_at, '') != ''
                               OR COALESCE(category, '') != ''
                               OR COALESCE(file_path, '') != ''
                            ORDER BY captured_at DESC, updated_at DESC
                            LIMIT 500
                            """
                        ).fetchall()
                    _close_hits: list[tuple[float, dict]] = []
                    for _pr in _pool:
                        _rd = dict(_pr)
                        _hay = strip_thai_tone_marks(normalize_multilingual_text(
                            f"{_rd.get('location_name', '')} {_rd.get('captured_at', '')} {_rd.get('category', '')} {_rd.get('file_path', '')} {_rd.get('person_labels', '')}"
                        ))
                        _hits = float(sum(2 for _tk in _q_toks if _tk in _hay))
                        _fname = strip_thai_tone_marks(normalize_multilingual_text(Path(str(_rd.get("file_path") or "")).stem))
                        _loc_n = strip_thai_tone_marks(normalize_multilingual_text(str(_rd.get("location_name") or "")))
                        _loc_ph = phonetic_skeleton(str(_rd.get("location_name") or ""))
                        _fn_ph = phonetic_skeleton(Path(str(_rd.get("file_path") or "")).stem)
                        if _hits == 0 and len(_q_nt) >= 3:
                            for probe_s in (_q_nt, _core_fb):
                                if not probe_s or len(probe_s) < 3:
                                    continue
                                if (
                                    SequenceMatcher(None, probe_s, _fname[:len(probe_s) + 6]).ratio() >= 0.68
                                    or SequenceMatcher(None, probe_s, _loc_n[:len(probe_s) + 6]).ratio() >= 0.68
                                ):
                                    _hits += 1.5
                        for p_sk in (_q_ph, _core_ph):
                            if not p_sk or len(p_sk) < 3:
                                continue
                            if p_sk in _loc_ph or p_sk in _fn_ph:
                                _hits += 2.5
                                break
                            if _loc_ph and SequenceMatcher(None, p_sk, _loc_ph[:len(p_sk) + 6]).ratio() >= 0.72:
                                _hits += 1.8
                                break
                            if _fn_ph and SequenceMatcher(None, p_sk, _fn_ph[:len(p_sk) + 6]).ratio() >= 0.72:
                                _hits += 1.5
                                break
                        if _hits > 0:
                            _close_hits.append((_hits, _rd))
                    if _close_hits:
                        _close_hits.sort(key=lambda x: -x[0])
                        rows, match_tier = _score_and_rank_poi_rows(
                            [x[1] for x in _close_hits[:min(limit, 48)]],
                            query,
                            heard_transcript=heard_transcript,
                        )
                        items = [_row_to_search_item(r) for r in rows]
                        fallback_used = True
                except Exception:
                    pass
            if not rows and allow_fs_fallback and (parsed["folder_filter"] or parsed["text_query"] or parsed["location_filter"] or parsed["person_filter"]):
                items = _scan_local_folder_fallback(
                folder_hint=parsed["folder_filter"],
                text_hint=hint,
                date_from=parsed["date_from"],
                date_to=parsed["date_to"],
                extra_roots=extra_roots,
                limit=limit,
            )
        else:
            fallback_used = False

        items = _deduplicate_search_items(items)
        sess["last_results"] = items
        sess["last_query"] = query
        sess["history"].append({"query": query, "intent": intent, "count": len(items)})

        # Group unique folders found
        folder_counts: dict[str, int] = {}
        for it in items:
            folder_counts[it["folder"]] = folder_counts.get(it["folder"], 0) + 1
        found_folders = [
            {"folder": fk, "total_count": cnt}
            for fk, cnt in sorted(folder_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        ]

        quick_actions = []
        if items:
            quick_actions = [
                {"id": "open_folder", "label": t("sec_act_open_folder", lang=lang), "folder": items[0]["folder"]},
                {"id": "compare_preview", "label": t("sec_act_compare_preview", lang=lang)},
                {"id": "move_to_new_folder", "label": t("sec_act_move_to_new_folder", lang=lang)},
                {"id": "return_to_source", "label": t("sec_act_return_to_source", lang=lang)},
            ]
            if fallback_used:
                _is_th = str(lang or "th").lower().startswith("th")
                reply = (
                    f"ไม่พบตรงตัวสำหรับ \"{query}\" แต่พบผลใกล้เคียง {len(items):,} รูปจากคลังของคุณค่ะ"
                    if _is_th
                    else f"No exact match for \"{query}\", showing {len(items):,} close match(es) from your library."
                )
            else:
                reply = t("sec_reply_found_photos", lang=lang, count=f"{len(items):,}", folders=f"{len(found_folders):,}")
        else:
            reply = t("sec_reply_not_found", lang=lang, query=query)

        return {
            "ok": True,
            "session_key": session_key,
            "result_type": "photos",
            "fallback_used": fallback_used,
            "match_tier": match_tier if items else "none",
            "reply": reply,
            "parsed": parsed,
            "items": items[:limit],
            "folders": found_folders,
            "total": len(items),
            "quick_actions": quick_actions,
        }

    def execute_action(
        self,
        action: str,
        paths: Optional[list[str]] = None,
        target_folder: str = "",
        action_mode: str = "copy",
        session_key: str = "default",
        lang: Optional[str] = None,
        undo_callback: Optional[Callable[[], dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Execute an interactive chat action (copy/move/undo) headlessly."""
        sess = self._get_session(session_key)
        act = str(action or "").strip().lower()
        is_th = str(lang or "th").lower().startswith("th")

        if act == "undo":
            stack = sess.setdefault("undo_stack", [])
            if stack:
                op = stack.pop()
                reverted = 0
                errors: list[str] = []
                mode = op.get("mode", "copy")
                for src_str, dst_str in reversed(op.get("records") or []):
                    src = Path(src_str)
                    dst = Path(dst_str)
                    try:
                        if mode == "move" and dst.is_file():
                            src.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(dst), str(src))
                            reverted += 1
                        elif mode == "copy" and dst.is_file():
                            dst.unlink()
                            reverted += 1
                    except OSError as exc:
                        errors.append(f"{dst.name}: {exc}")
                msg = (
                    f"ย้อนกลับคำสั่งล่าสุดเรียบร้อยแล้ว ({reverted:,} ไฟล์)"
                    if is_th
                    else f"Undid last action ({reverted:,} file(s) reverted)."
                )
                return {
                    "ok": True,
                    "action": "undo",
                    "result_type": "assistant",
                    "reverted": reverted,
                    "errors": errors,
                    "reply": msg,
                    "message": msg,
                    "items": [],
                    "folders": [],
                    "total": 0,
                }
            if undo_callback is not None:
                cb_res = undo_callback()
                ok = bool(cb_res.get("ok"))
                msg = str(
                    cb_res.get("message")
                    or ("ย้อนกลับการลบรายการล่าสุดเรียบร้อยแล้ว" if ok and is_th else "Undid last trash action." if ok else "Nothing to undo.")
                )
                return {
                    "ok": ok,
                    "action": "undo",
                    "result_type": "assistant",
                    "reply": msg,
                    "message": msg,
                    "items": [],
                    "folders": [],
                    "total": 0,
                }
            msg = "ยังไม่มีคำสั่งล่าสุดให้ย้อนกลับค่ะ" if is_th else "Nothing to undo yet."
            return {
                "ok": False,
                "action": "undo",
                "result_type": "assistant",
                "reply": msg,
                "message": msg,
                "items": [],
                "folders": [],
                "total": 0,
            }

        target_paths = list(paths or [])
        if not target_paths and sess.get("last_results"):
            target_paths = [it["active_path"] for it in sess["last_results"]]

        if act in ("create_and_copy", "move_to_new_folder", "export_folder"):
            if not target_folder.strip():
                return {"ok": False, "message": t("sec_err_missing_target_folder")}
            dest_dir = Path(target_folder.strip())
            dest_dir.mkdir(parents=True, exist_ok=True)
            mode = "move" if str(action_mode or "copy").strip().lower() == "move" else "copy"
            done = 0
            skipped = 0
            errors: list[str] = []
            op_records: list[tuple[str, str]] = []
            for p_str in target_paths:
                src = Path(p_str)
                if not src.is_file() or src.is_symlink():
                    skipped += 1
                    continue
                dst = dest_dir / src.name
                counter = 1
                while dst.exists():
                    dst = dest_dir / f"{src.stem}_{counter}{src.suffix}"
                    counter += 1
                try:
                    if mode == "move":
                        shutil.move(str(src), str(dst))
                    else:
                        shutil.copy2(str(src), str(dst))
                    op_records.append((str(src), str(dst)))
                    done += 1
                except OSError as exc:
                    skipped += 1
                    errors.append(f"{src.name}: {exc}")
            if op_records:
                sess.setdefault("undo_stack", []).append({"mode": mode, "records": op_records})
            verb = t("sec_verb_move") if mode == "move" else t("sec_verb_copy")
            return {
                "ok": True,
                "action": act,
                "target_folder": str(dest_dir),
                "processed": done,
                "skipped": skipped,
                "errors": errors,
                "message": t("sec_act_done_msg", verb=verb, folder_name=dest_dir.name, count=f"{done:,}"),
            }

        return {"ok": False, "message": t("sec_err_unsupported_action", action=action)}


class SecretaryActionRouter:
    """Headless background Action Router for voice and typed Secretary commands (no UI widget coupling)."""

    def __init__(self, engine: SecretarySearchEngine) -> None:
        self.engine = engine

    def route(
        self,
        command: str,
        source: str = "text",
        session_key: str = "default",
        active_input_dir: Optional[str] = None,
        lang: Optional[str] = None,
        status_snapshot: Optional[dict[str, Any]] = None,
        undo_callback: Optional[Callable[[], dict[str, Any]]] = None,
        allow_siglip: bool = True,
        allow_fs_fallback: bool = True,
        candidate_queries: Optional[list[str]] = None,
        mic_lang: Optional[str] = None,
        heard_transcript: Optional[str] = None,
    ) -> dict[str, Any]:
        """Route a voice or typed command to search, progress, summary+next-step, or undo."""
        q_str = str(command or "").strip()
        src = "voice" if str(source or "text").strip().lower() == "voice" else "text"
        parsed = parse_secretary_query(_compact_thai_spaces(q_str) or q_str)
        intent = parsed.get("intent")

        if intent == "undo":
            res = self.engine.execute_action(
                action="undo",
                session_key=session_key,
                lang=lang,
                undo_callback=undo_callback,
            )
            res["source"] = src
            res["intent"] = "undo"
            return res

        res = self.engine.search(
            query=q_str,
            session_key=session_key,
            active_input_dir=active_input_dir,
            lang=lang,
            allow_siglip=allow_siglip,
            allow_fs_fallback=allow_fs_fallback,
            status_snapshot=status_snapshot,
            candidate_queries=candidate_queries,
            source=src,
            mic_lang=mic_lang,
            heard_transcript=heard_transcript,
        )
        res["source"] = src
        res.setdefault("action", "search" if res.get("result_type") == "photos" else intent or "search")
        return res
