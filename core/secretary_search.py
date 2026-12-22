from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)


def _compact_thai_spaces(s: str) -> str:
    """Remove whitespace between adjacent Thai characters without altering Thai-English or multi-term spaces."""
    return re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", s or "")


def _norm_thai_place(s: str) -> str:
    """Strip spaces, dots, hyphens, and Thai tone/cancellation marks for flexible matching."""
    return re.sub(r"[\s\.\-_่้]+", "", (s or "").lower())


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
    gps_landmarks = {
        "เซ็นทรัลเวิลด์": (13.7466, 100.5393, 0.0040, ["centralworld", "ctw", "ราชดำริ"]),
        "เซ็นทรัลเวิล": (13.7466, 100.5393, 0.0040, ["centralworld", "ctw", "ราชดำริ"]),
        "centralworld": (13.7466, 100.5393, 0.0040, ["centralworld", "ctw", "ราชดำริ"]),
        "ctw": (13.7466, 100.5393, 0.0040, ["centralworld", "ctw", "ราชดำริ"]),
        "สยามพารากอน": (13.7461, 100.5347, 0.0025, ["siam paragon", "paragon"]),
        "พารากอน": (13.7461, 100.5347, 0.0025, ["siam paragon", "paragon"]),
        "siamparagon": (13.7461, 100.5347, 0.0025, ["siam paragon", "paragon"]),
        "paragon": (13.7461, 100.5347, 0.0025, ["siam paragon", "paragon"]),
        "สวนหลวงร9": (13.6873, 100.6637, 0.0120, ["สวนหลวง", "ประเวศ", "หนองบอน", "suan luang", "rama ix"]),
        "อิมแพ็ค": (13.9116, 100.5480, 0.0100, ["impact", "muang thong", "เมืองทอง", "ปากเกร็ด"]),
        "อิมแพค": (13.9116, 100.5480, 0.0100, ["impact", "muang thong", "เมืองทอง", "ปากเกร็ด"]),
        "เมืองทอง": (13.9116, 100.5480, 0.0100, ["impact", "muang thong", "เมืองทอง", "ปากเกร็ด"]),
        "impact": (13.9116, 100.5480, 0.0100, ["impact", "muang thong", "เมืองทอง", "ปากเกร็ด"]),
    }
    for lm_name, spec in gps_landmarks.items():
        if _norm_thai_place(lm_name) in q_norm:
            intent["gps"] = spec
            break

    # 2. Broad District / Province Aliases (if no exact GPS landmark matched)
    if not intent["gps"]:
        district_aliases = {
            "บางปู": ["bangpu", "bamgpoo", "สมุทรปราการ", "บางปูใหม่", "samut prakan"],
            "ไอคอนสยาม": ["คลองสาน", "เจริญนคร", "iconsiam", "khlong san"],
            "จตุจักร": ["chatuchak", "จตุจักร"],
            "ดอนเมือง": ["don mueang", "ดอนเมือง"],
            "สุวรรณภูมิ": ["บางพลี", "หนองปรือ", "suvarnabhumi", "bang phli"],
            "เขาใหญ่": ["ปากช่อง", "นครราชสีมา", "หมูสี", "khao yai", "pak chong"],
            "พัทยา": ["บางละมุง", "ชลบุรี", "pattaya", "bang lamung", "chonburi"],
            "หัวหิน": ["ประจวบ", "hua hin"],
            "เชียงใหม่": ["chiang mai", "เชียงใหม่"],
            "ลาดพร้าว": ["ลาดพร้าว", "lat phrao"],
            "ปทุมวัน": ["ปทุมวัน", "pathum wan"],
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
    if any(k in q_low for k in ["โบเก้", "หลังเบลอ", "หน้าชัดหลังเบลอ", "bokeh"]):
        intent["bokeh"] = True
    if any(k in q_low for k in ["คมชัด", "รูปชัด", "คัดพิเศษ", "best", "sharp"]):
        intent["sharp"] = True
    if any(k in q_low for k in ["เซลฟี่", "คน", "บุคคล", "portrait", "selfie", "รอยยิ้ม"]):
        intent["person"] = True

    return intent

def _run_hybrid_query(cur, q: str, limit: int):
    # Hybrid-level Thai -> English landmark alias normalization
    _TH_ALIAS_H = {
        "เซ็นทรัลเวิลด์": "centralworld",
        "เซ็นทรัลเวิล": "centralworld",
    }
    if isinstance(q, str):
        for _th, _en in _TH_ALIAS_H.items():
            if _th in q:
                q = q.replace(_th, _en)
    q = q.replace('เซ็นทรัลเวิลด์', 'centralworld')
    q = q.replace('เซ็นทรัล เวิลด์', 'centralworld')
    q = q.replace('โคราช', 'นครราชสีมา')
    q = str(q or '').replace('จิม ทอมป์สัน ฟาร์ม', 'jim thompson farm').replace('จิมทอมป์สันฟาร์ม', 'jim thompson farm').replace('จิม ทอมป์สัน', 'jim thompson').replace('จิมทอมป์สัน', 'jim thompson')
    q = q.replace('bang poo', 'bamgpoo').replace('bangpoo', 'bamgpoo').replace('bamg poo', 'bamgpoo').replace('ko rat', 'นครราชสีมา').replace('korat', 'นครราชสีมา')
    intent = _parse_hybrid_intent(q)
    has_any = any([intent["gps"], intent["district_kw"], intent["years"], intent["month"], intent["bokeh"], intent["sharp"]])
    if not has_any:
        return None  # Fall through to normal search

    cols = [r[1] for r in cur.execute("PRAGMA table_info(photo_cache)").fetchall()]
    where = []
    params = []

    # Location filter (GPS radius OR district keyword)
    gps_clause_idx = None
    if intent["gps"]:
        t_lat, t_lon, radius, kw_fb = intent["gps"]
        gps_clause_idx = len(where)
        where.append("(lat IS NOT NULL AND lon IS NOT NULL AND abs(lat - ?) <= ? AND abs(lon - ?) <= ?)")
        params.extend([t_lat, radius, t_lon, radius])
    elif intent["district_kw"]:
        d_sub = []
        for a in intent["district_kw"]:
            la = f"%{a.lower()}%"
            d_sub.append("(lower(coalesce(location_name,'')) LIKE ? OR lower(file_path) LIKE ?)")
            params.extend([la, la])
        where.append(f"({' OR '.join(d_sub)})")

    else:
        _q_loc = re.sub(r'\b(19|20|25|26)\d{2}(\s*[-–]\s*(19|20|25|26)\d{2})?\b', '', str(q or ''))
        _q_loc = _q_loc.replace(' ', '').strip().lower()
        if _q_loc:
            _lk = f"%{_q_loc}%"
            where.append("(replace(lower(coalesce(location_name,'')),' ','') LIKE ? OR replace(lower(coalesce(file_path,'')),' ','') LIKE ? OR replace(lower(coalesce(destination_path,'')),' ','') LIKE ?)")
            params.extend([_lk, _lk, _lk])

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

    # Visual traits filter
    if intent["bokeh"] and "has_bokeh_subject" in cols:
        where.append("has_bokeh_subject = 1")
    if intent["sharp"] and "quality_score" in cols:
        where.append("quality_score >= 60")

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
        "location_filter": "",
        "person_filter": "",
        "blur_types": [],
        "categories": [],
        "unmoved_only": False,
        "sharp_only": False,
        "use_previous_results": False,
        "create_folder_name": "",
        "action_mode": "copy",
    }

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
        m_ymd = re.search(r"\b(20\d{2})-(\d{2})(?:-(\d{2}))?\b", q_raw)
        if m_ymd:
            if m_ymd.group(3):
                d = f"{m_ymd.group(1)}-{m_ymd.group(2)}-{m_ymd.group(3)}"
                parsed["date_from"] = d
                parsed["date_to"] = d
            else:
                parsed["date_from"] = f"{m_ymd.group(1)}-{m_ymd.group(2)}-01"
                parsed["date_to"] = f"{m_ymd.group(1)}-{m_ymd.group(2)}-31"
        else:
            m_yr = re.search(r"\b(20\d{2}|25\d{2})\b", q_raw)
            if m_yr:
                yr_val = int(m_yr.group(1))
                if yr_val >= 2500:
                    yr_val -= 543  # Thai Buddhist Era -> Gregorian
                parsed["date_from"] = f"{yr_val}-01-01"
                parsed["date_to"] = f"{yr_val}-12-31"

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
    if "รูปซ้ำ" in q_raw or "ภาพซ้ำ" in q_raw or "duplicate" in q_low:
        parsed["categories"] = [config.FOLDER_DUPLICATES]
    elif "ดีที่สุด" in q_raw or "best pick" in q_low:
        parsed["categories"] = [config.FOLDER_BEST_PICKS]
    elif "ชุดภาพ" in q_raw or "review set" in q_low:
        parsed["categories"] = [config.FOLDER_REVIEW_SETS]

    # 10. Unmoved filter
    if "ยังไม่เคยย้าย" in q_raw or "ยังไม่ย้าย" in q_raw or "unmoved" in q_low or "not moved" in q_low:
        parsed["unmoved_only"] = True

    # 11. Fallback text query if no structured filter matched
    has_structured = any(
        [
            parsed["folder_filter"],
            parsed["date_from"],
            parsed["location_filter"],
            parsed["person_filter"],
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
    }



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

def _query_photo_cache_keywords(cache_manager, query_text: str, limit: int = 5000, allow_siglip: bool = True):
    import sqlite3, numpy as np
    from pathlib import Path
    q = (query_text or "").strip().lower()
    if not q:
        return []
    db_path = getattr(cache_manager, "db_path", "cache.db")
    if not Path(db_path).exists():
        return []
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    # 00. Hybrid Multi-Faceted Intent Search (combines location + year/month + traits with AND)
    _hybrid_res = _run_hybrid_query(cur, query_text, limit)
    if _hybrid_res is not None:
        con.close()
        return _hybrid_res


    # 0b. Exact GPS-radius Landmarks (separates CentralWorld vs Siam Paragon, IMPACT, Suan Luang R.9)
    gps_landmarks = {
        "เซ็นทรัลเวิลด์": (13.7466, 100.5393, 0.0030),
        "เซ็นทรัลเวิล": (13.7466, 100.5393, 0.0030),
        "centralworld": (13.7466, 100.5393, 0.0030),
        "สยามพารากอน": (13.7461, 100.5347, 0.0025),
        "พารากอน": (13.7461, 100.5347, 0.0025),
        "siam paragon": (13.7461, 100.5347, 0.0025),
        "paragon": (13.7461, 100.5347, 0.0025),
        "สวนหลวงร.9": (13.6873, 100.6637, 0.0120),
        "สวนหลวง ร.9": (13.6873, 100.6637, 0.0120),
        "อิมแพ็ค": (13.9116, 100.5480, 0.0100),
        "อิมแพค": (13.9116, 100.5480, 0.0100),
        "เมืองทอง": (13.9116, 100.5480, 0.0100),
        "impact": (13.9116, 100.5480, 0.0100),
        "หางโจว": (30.2741, 120.1551, 0.3500),
        "hangzhou": (30.2741, 120.1551, 0.3500),
        "杭州": (30.2741, 120.1551, 0.3500),
        "ซีหู": (30.2431, 120.1400, 0.1500),
        "west lake": (30.2431, 120.1400, 0.1500),
        "บางปู": (13.5169, 100.6544, 0.0250),
        "bangpu": (13.5169, 100.6544, 0.0250),
        "bangpoo": (13.5169, 100.6544, 0.0250),
        "bamgpoo": (13.5169, 100.6544, 0.0250),
        "จิมทอมป์สัน": (14.5515, 101.7347, 0.0300),
        "จิมทอมสัน": (14.5515, 101.7347, 0.0300),
        "jim thompson farm": (14.5515, 101.7347, 0.0300),
        "jimthompson": (14.5515, 101.7347, 0.0300),
    }
    q_norm = q.replace(" ", "").lower()
    for lm_name, (t_lat, t_lon, radius) in gps_landmarks.items():
        if lm_name.replace(" ", "").lower() in q_norm:
            try:
                rows = [dict(r) for r in cur.execute(
                    "SELECT * FROM photo_cache WHERE lat IS NOT NULL AND lon IS NOT NULL AND abs(lat - ?) <= ? AND abs(lon - ?) <= ? ORDER BY quality_score DESC LIMIT ?",
                    (t_lat, radius, t_lon, radius, limit)
                ).fetchall()]
                con.close()
                return rows
            except Exception:
                pass

    # 0c. Popular Thai Landmarks & Location Aliases (district/subdistrict fallback)
    landmark_aliases = {
        "สวนหลวงร.9": ["สวนหลวง", "ประเวศ", "หนองบอน", "suan luang", "rama ix", "prawet"],
        "สวนหลวง ร.9": ["สวนหลวง", "ประเวศ", "หนองบอน", "suan luang", "rama ix", "prawet"],
        "อิมแพ็ค": ["อิมแพ็ค", "อิมแพค", "เมืองทอง", "ปากเกร็ด", "บ้านใหม่", "นนทบุรี", "impact", "muang thong", "pak kret", "nonthaburi"],
        "เมืองทอง": ["อิมแพ็ค", "อิมแพค", "ปากเกร็ด", "บ้านใหม่", "muang thong", "impact", "pak kret"],
        "สยามพารากอน": ["พารากอน", "ปทุมวัน", "สยาม", "siam paragon", "paragon", "pathum wan"],
        "พารากอน": ["สยามพารากอน", "ปทุมวัน", "สยาม", "paragon", "pathum wan"],
        "สยาม": ["ปทุมวัน", "siam", "pathum wan"],
        "บางปู": ["bangpu", "bamgpoo", "สมุทรปราการ", "บางปูใหม่", "samut prakan"],
        "เซ็นทรัลเวิลด์": ["ปทุมวัน", "ราชดำริ", "centralworld", "pathum wan"],
        "ไอคอนสยาม": ["คลองสาน", "เจริญนคร", "iconsiam", "khlong san"],
        "จตุจักร": ["chatuchak", "จตุจักร"],
        "ดอนเมือง": ["don mueang", "ดอนเมือง"],
        "สุวรรณภูมิ": ["บางพลี", "หนองปรือ", "suvarnabhumi", "bang phli"],
        "เขาใหญ่": ["ปากช่อง", "นครราชสีมา", "หมูสี", "khao yai", "pak chong"],
        "พัทยา": ["บางละมุง", "ชลบุรี", "pattaya", "bang lamung", "chonburi"],
        "หัวหิน": ["ประจวบ", "hua hin"],
        "เชียงใหม่": ["chiang mai", "เชียงใหม่"],
    }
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
                c2 = [f"file_path LIKE '%{yr}%'" for yr in range(y_start, y_end + 1)]
                rows = [dict(r) for r in cur.execute(f"SELECT * FROM photo_cache WHERE {' OR '.join(c2)} ORDER BY quality_score DESC LIMIT ?", (limit,)).fetchall()]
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
    if any(k in q for k in ("โบเก้", "bokeh", "หน้าชัดหลังเบลอ")):
        try:
            rows = [dict(r) for r in cur.execute(
                "SELECT * FROM photo_cache WHERE (has_bokeh_subject = 1 OR bokeh_score >= 0.65) ORDER BY bokeh_score DESC LIMIT ?",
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
        'bamgpoo': ['bamgpoo'],
        'jim thompson': ['jim thompson'],
        'jim thompson farm': ['jim thompson'],

        'bangpoo': ['bamgpoo'],
        'bang poo': ['bamgpoo'],
        'bamg poo': ['bamgpoo'],
        'จิมทอมป์สัน': ['jim thompson'],
        'จิม ทอมป์สัน': ['jim thompson'],

        "กรุงเทพ": ["กรุงเทพ", "bangkok", "bkk", "krung thep"],
        "กรุงเทพมหานคร": ["กรุงเทพ", "bangkok", "bkk", "krung thep"],
        "บางปู": ["บางปู", "bangpu", "bamgpoo", "bang pu"],
        "สมุทรปราการ": ["สมุทรปราการ", "samut prakan", "samutprakan", "bamgpoo", "bangpu"],
        "เชียงใหม่": ["เชียงใหม่", "chiang mai", "chiangmai"],
        "ระยอง": ["ระยอง", "rayong"],
        "โคราช": ["โคราช", "นครราชสีมา", "korat", "nakhon ratchasima"],
        "นครราชสีมา": ["โคราช", "นครราชสีมา", "korat", "nakhon ratchasima"],
        "ภูเก็ต": ["ภูเก็ต", "phuket"],
        "พัทยา": ["พัทยา", "pattaya"],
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
            clauses.append("(lower(coalesce(location_name, '')) LIKE ? OR lower(file_path) LIKE ?)")
            params.extend([like_t, like_t])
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

    # 5. Fallback: metadata search
    like_q = f"%{q}%"
    sql = "SELECT * FROM photo_cache WHERE (lower(file_path) LIKE ? OR lower(category) LIKE ? OR lower(location_name) LIKE ? OR lower(person_labels) LIKE ?) ORDER BY quality_score DESC LIMIT ?"
    params = (like_q, like_q, like_q, like_q, limit)
    try:
        rows = [dict(r) for r in cur.execute(sql, params).fetchall()]
    except Exception:
        rows = []
    con.close()
    return rows


def _scan_local_folder_fallback(
    folder_hint: str,
    text_hint: str = "",
    date_from: str = "",
    date_to: str = "",
    extra_roots: Optional[list[Path]] = None,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    """Scan local filesystem folders when cache.db has no indexed rows matching folder_hint."""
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
        for dirpath, dnames, fnames in os.walk(root):
            # Skip hidden/output/venv folders
            dnames[:] = [d for d in dnames if not d.startswith(".") and d not in ("venv", "__pycache__", config.OUTPUT_SUBDIR_NAME)]
            for fn in fnames:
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
        return self._sessions.setdefault(key, {"last_results": [], "last_query": "", "history": []})

    def search(
        self,
        query: str,
        session_key: str = "default",
        active_input_dir: Optional[str] = None,
        now: Optional[datetime] = None,
        limit: int = 5000,
    ) -> dict[str, Any]:
        """Execute a natural-language search or multi-turn follow-up filter (with Multi-Alias Union Search)."""
        q_str = str(query or "").strip()
        q_compact = _compact_thai_spaces(q_str)
        parsed_probe = parse_secretary_query(q_compact or q_str, now=now)
        if (
            parsed_probe.get("intent") == "photo_search"
            and not parsed_probe.get("use_previous_results")
            and not parsed_probe.get("folder_filter")
            and not parsed_probe.get("create_folder_name")
        ):
            alias_candidates: list[str] = [q_str]
            if q_compact and q_compact != q_str:
                alias_candidates.append(q_compact)
            try:
                from smart_search_helper import get_alias_group
                for a in get_alias_group(q_str):
                    if a not in alias_candidates:
                        alias_candidates.append(a)
            except Exception:
                pass
            if len(alias_candidates) > 1:
                seen_paths: set[str] = set()
                merged_items: list[dict[str, Any]] = []
                last_res: dict[str, Any] | None = None
                for idx, cand_q in enumerate(alias_candidates):
                    sub_res = self._search_single(
                        cand_q,
                        session_key=f"__union_{session_key}_{idx}",
                        active_input_dir=active_input_dir,
                        now=now,
                        limit=limit,
                        allow_siglip=False,
                    )
                    if last_res is None:
                        last_res = sub_res
                    for it in sub_res.get("items") or []:
                        dedup_key = str(it.get("path") or it.get("active_path") or "")
                        if dedup_key and dedup_key not in seen_paths:
                            seen_paths.add(dedup_key)
                            merged_items.append(it)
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
                if merged_items:
                    quick_actions = [
                        {"id": "open_folder", "label": "📂 เปิดโฟลเดอร์", "folder": merged_items[0]["folder"]},
                        {"id": "compare_preview", "label": "🔍 พรีวิวเปรียบเทียบ"},
                        {"id": "move_to_new_folder", "label": "📁 ย้าย/คัดลอกไปโฟลเดอร์ใหม่"},
                        {"id": "return_to_source", "label": "🧹 ส่งคืนโฟลเดอร์เดิม"},
                    ]
                    reply = (
                        f"พบทั้งหมด {len(merged_items):,} รูป จาก {len(found_folders):,} โฟลเดอร์ค่ะ — "
                        f"คลิกดูรูปหรือถามต่อได้เลย เช่น \"คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ ตามชื่อที่ค้นหา\""
                    )
                else:
                    reply = (
                        f"ไม่พบรูปภาพที่ตรงกับ \"{query}\" ในดัชนี cache.db หรือโฟลเดอร์ที่ค้นหาค่ะ "
                        "ลองเปลี่ยนคำค้นหา หรือสแกนโฟลเดอร์เป้าหมายเพิ่มเติมนะคะ"
                    )
                return {
                    "ok": True,
                    "session_key": session_key,
                    "result_type": "photos",
                    "reply": reply,
                    "parsed": parsed_probe,
                    "items": merged_items[:limit],
                    "folders": found_folders,
                    "total": len(merged_items),
                    "quick_actions": quick_actions,
                }
        return self._search_single(
            query=query,
            session_key=session_key,
            active_input_dir=active_input_dir,
            now=now,
            limit=limit,
        )

    def _search_single(
        self,
        query: str,
        session_key: str = "default",
        active_input_dir: Optional[str] = None,
        now: Optional[datetime] = None,
        limit: int = 5000,
        allow_siglip: bool = True,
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
                reply = (
                    f"พบโฟลเดอร์ที่มีรูปเบลอมากที่สุดคือ {Path(top['input_dir']).name} "
                    f"({int(top['blurry_count']):,} รูปเบลอ จากทั้งหมด {int(top['total_count']):,} รูป) "
                    f"— แสดงอันดับทั้งหมด {len(folders)} โฟลเดอร์ด้านล่างค่ะ"
                )
            else:
                reply = "ยังไม่มีข้อมูลดัชนีโฟลเดอร์ใน cache.db ค่ะ ลองสแกนโฟลเดอร์รูปภาพก่อนนะคะ"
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
                    {"id": "open_folder", "label": "📂 เปิดโฟลเดอร์อันดับ 1", "folder": folders[0]["input_dir"]}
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
                        "label": f"📁 สร้างโฟลเดอร์ '{target_name}' ({len(filtered)} รูป)",
                        "target_folder": target_path,
                        "action_mode": parsed["action_mode"],
                        "paths": [it["active_path"] for it in filtered],
                    }
                )
                reply = (
                    f"คัดกรองจากผลค้นหาเดิมได้ {len(filtered):,} รูปแล้วค่ะ — "
                    f"พร้อมสร้างโฟลเดอร์ \"{target_name}\" ที่ {target_path} กดปุ่มยืนยันด้านล่างได้เลยค่ะ"
                )
            else:
                reply = f"คัดกรองต่อจากผลค้นหาเดิมเรียบร้อย เหลือ {len(filtered):,} รูปค่ะ"
                if filtered:
                    quick_actions.extend(
                        [
                            {"id": "move_to_new_folder", "label": "📁 ย้าย/คัดลอกไปโฟลเดอร์ใหม่"},
                            {"id": "open_folder", "label": "📂 เปิดโฟลเดอร์", "folder": filtered[0]["folder"]},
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
            location_filter=parsed["location_filter"],
            person_filter=parsed["person_filter"],
            blur_types=parsed["blur_types"] or None,
            categories=parsed["categories"] or None,
            unmoved_only=parsed["unmoved_only"],
            limit=limit,
        )
        # 00. Hybrid Multi-Faceted Offline Search (landmark / year / range / bokeh)
        try:
            import sqlite3 as _sq
            _q_hybrid = query
            _con = _sq.connect(self.cache_manager.db_path)
            _con.row_factory = _sq.Row
            _hrows = _run_hybrid_query(_con.cursor(), _q_hybrid, limit)
            _con.close()
            logger.debug("HYBRID q=%r -> %s rows", _q_hybrid, len(_hrows) if _hrows is not None else None)
            if _hrows:
                rows = _hrows
        except Exception as _he:
            logger.warning("HYBRID query failed: %s", _he, exc_info=True)
        items = [_row_to_search_item(r) for r in rows]

        # Local filesystem fallback when cache.db has no matches and user specified a folder/text query
        if not items and (parsed["folder_filter"] or parsed["text_query"] or parsed["location_filter"] or parsed["person_filter"]):
            home = Path.home()
            default_roots = [
                home / "Pictures",
                home / "Desktop",
                home / "Downloads",
                home / "Documents",
            ]
            extra_roots = ([Path(active_input_dir)] if active_input_dir else []) + [r for r in default_roots if r.exists()]
            hint = parsed["location_filter"] or parsed["person_filter"] or parsed["text_query"]
            # Try smart photo_cache lookup first when cache.db has indexed rows
            if not rows:
                _kw_rows = _query_photo_cache_keywords(self.cache_manager, hint or query, limit=limit, allow_siglip=allow_siglip)
                if _kw_rows:
                    rows = _kw_rows
                    items = [_row_to_search_item(r) for r in rows]
            if not rows:
                items = _scan_local_folder_fallback(
                folder_hint=parsed["folder_filter"],
                text_hint=hint,
                date_from=parsed["date_from"],
                date_to=parsed["date_to"],
                extra_roots=extra_roots,
                limit=limit,
            )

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
                {"id": "open_folder", "label": "📂 เปิดโฟลเดอร์", "folder": items[0]["folder"]},
                {"id": "compare_preview", "label": "🔍 พรีวิวเปรียบเทียบ"},
                {"id": "move_to_new_folder", "label": "📁 ย้าย/คัดลอกไปโฟลเดอร์ใหม่"},
                {"id": "return_to_source", "label": "🧹 ส่งคืนโฟลเดอร์เดิม"},
            ]
            reply = (
                f"พบทั้งหมด {len(items):,} รูป จาก {len(found_folders):,} โฟลเดอร์ค่ะ — "
                f"คลิกดูรูปหรือถามต่อได้เลย เช่น \"คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ ตามชื่อที่ค้นหา\""
            )
        else:
            reply = (
                f"ไม่พบรูปภาพที่ตรงกับ \"{query}\" ในดัชนี cache.db หรือโฟลเดอร์ที่ค้นหาค่ะ "
                "ลองเปลี่ยนคำค้นหา หรือสแกนโฟลเดอร์เป้าหมายเพิ่มเติมนะคะ"
            )

        return {
            "ok": True,
            "session_key": session_key,
            "result_type": "photos",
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
    ) -> dict[str, Any]:
        """Execute an interactive chat action (copy/move found photos to a new folder)."""
        sess = self._get_session(session_key)
        act = str(action or "").strip().lower()
        target_paths = list(paths or [])
        if not target_paths and sess.get("last_results"):
            target_paths = [it["active_path"] for it in sess["last_results"]]

        if act in ("create_and_copy", "move_to_new_folder", "export_folder"):
            if not target_folder.strip():
                return {"ok": False, "message": "กรุณาระบุชื่อหรือพาธโฟลเดอร์ปลายทาง"}
            dest_dir = Path(target_folder.strip())
            dest_dir.mkdir(parents=True, exist_ok=True)
            mode = "move" if str(action_mode or "copy").strip().lower() == "move" else "copy"
            done = 0
            skipped = 0
            errors: list[str] = []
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
                    done += 1
                except OSError as exc:
                    skipped += 1
                    errors.append(f"{src.name}: {exc}")
            verb = "ย้าย" if mode == "move" else "คัดลอก"
            return {
                "ok": True,
                "action": act,
                "target_folder": str(dest_dir),
                "processed": done,
                "skipped": skipped,
                "errors": errors,
                "message": f"เรียบร้อยแล้วค่ะ! {verb}รูปเข้าโฟลเดอร์ {dest_dir.name} จำนวน {done:,} รูป",
            }

        return {"ok": False, "message": f"ไม่รองรับคำสั่ง: {action}"}
