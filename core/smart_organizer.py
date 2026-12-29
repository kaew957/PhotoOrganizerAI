"""Smart Metadata Folder Organizer & Interactive Finalize Planner (v1.8.0.88).

Supports:
1. EXIF Date extraction (DateTimeOriginal -> fallback file mtime) -> `[YYYY-MM-DD]`
2. EXIF GPS extraction + Reverse Geocoding with SQLite `geocode_cache` -> `[Location]` or `ไม่ระบุสถานที่`
3. Lightweight Face Clustering -> `[Person_01]`, `กลุ่มครอบครัว`, multi-person copy, or `วิวและสิ่งของ`
4. Interactive Finalize Plan Preview & Execution:
   - `return_all`: Return all remaining files in Output back to source folder & clean redundant copies
   - `split_new_folder`: Split selected categories into a new folder (by category or `[Date]/[Location]/[Person]`)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

import cv2
import numpy as np
from PIL import Image

import config
from core.i18n import t
from core.image_loader import load_cv2_bgr

if TYPE_CHECKING:
    from core.cache_manager import CacheManager
    from core.models import PhotoRecord

DEFAULT_UNKNOWN_LOCATION = "ไม่ระบุสถานที่"
DEFAULT_SCENERY_FOLDER = "วิวและสิ่งของ"
DEFAULT_FAMILY_GROUP_FOLDER = "กลุ่มครอบครัว"

_SAFE_FOLDER_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sanitize_folder_segment(name: str, fallback: str = "Other") -> str:
    """Sanitize a single folder name segment for Windows/macOS/Linux filesystems."""
    cleaned = _SAFE_FOLDER_RE.sub("_", str(name or "")).strip(" .")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned[:80]


def _rational_to_float(val: Any) -> float:
    """Convert PIL EXIF IFDRational / tuple / numeric value to float."""
    try:
        if isinstance(val, tuple) and len(val) == 2:
            num, den = float(val[0]), float(val[1])
            return num / den if den != 0 else 0.0
        return float(val)
    except Exception:
        return 0.0


def _dms_to_decimal(dms: Any, ref: str) -> Optional[float]:
    """Convert GPS (degrees, minutes, seconds) + ref ('N'/'S'/'E'/'W') to signed decimal degrees."""
    try:
        if not dms or len(dms) < 3:
            return None
        d = _rational_to_float(dms[0])
        m = _rational_to_float(dms[1])
        s = _rational_to_float(dms[2])
        dec = d + (m / 60.0) + (s / 3600.0)
        if str(ref or "").strip().upper() in ("S", "W"):
            dec = -abs(dec)
        return round(dec, 6)
    except Exception:
        return None


def extract_photo_date(image_path: Path) -> tuple[str, str]:
    """Extract capture date `YYYY-MM-DD` from EXIF DateTimeOriginal, falling back to file mtime."""
    try:
        with Image.open(image_path) as img:
            exif = img.getexif()
            if exif:
                # 36867=DateTimeOriginal, 36868=DateTimeDigitized, 306=DateTime
                raw = None
                try:
                    exif_ifd = exif.get_ifd(0x8769)
                    if exif_ifd:
                        raw = exif_ifd.get(36867) or exif_ifd.get(36868)
                except Exception:
                    pass
                if not raw:
                    raw = exif.get(36867) or exif.get(36868) or exif.get(306)
                if raw:
                    txt = str(raw).strip().replace("\x00", "")
                    m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})", txt)
                    if m:
                        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "exif"
    except Exception:
        pass

    try:
        dt = datetime.fromtimestamp(image_path.stat().st_mtime)
        return dt.strftime("%Y-%m-%d"), "mtime"
    except Exception:
        return datetime.now().strftime("%Y-%m-%d"), "mtime"


def extract_exif_gps(image_path: Path) -> Optional[tuple[float, float]]:
    """Extract decimal (latitude, longitude) from EXIF GPSInfo IFD if available."""
    try:
        with Image.open(image_path) as img:
            exif = img.getexif()
            if not exif:
                return None
            gps_ifd = None
            try:
                gps_ifd = exif.get_ifd(0x8825)
            except Exception:
                gps_ifd = exif.get(34853)
            if not isinstance(gps_ifd, dict) or not gps_ifd:
                return None
            lat_ref = gps_ifd.get(1)
            lat_dms = gps_ifd.get(2)
            lon_ref = gps_ifd.get(3)
            lon_dms = gps_ifd.get(4)
            lat = _dms_to_decimal(lat_dms, str(lat_ref or "N"))
            lon = _dms_to_decimal(lon_dms, str(lon_ref or "E"))
            if lat is None or lon is None:
                return None
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return (lat, lon)
    except Exception:
        return None
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    r = 6371.0088
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * (math.sin(dl / 2.0) ** 2)
    return 2.0 * r * math.asin(min(1.0, math.sqrt(max(0.0, a))))


def is_in_china_mainland(lat: float, lon: float) -> bool:
    """Return True if coordinate falls inside China mainland GCJ-02 coverage (excluding HK/MO/TW/KR/JP)."""
    if not (18.15 <= lat <= 53.56 and 73.50 <= lon <= 135.09):
        return False
    # Exclude Hong Kong / Macau / Taiwan where WGS84 is standard
    if 22.10 <= lat <= 22.60 and 113.45 <= lon <= 114.50:
        return False
    if 21.85 <= lat <= 25.35 and 119.95 <= lon <= 122.05:
        return False
    # Exclude Korean Peninsula & Japan
    if 33.0 <= lat <= 38.7 and 124.5 <= lon <= 131.9:
        return False
    if 24.0 <= lat <= 45.6 and 129.5 <= lon <= 146.0:
        return False
    return True


def _gcj_transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _gcj_transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    """Convert WGS84 coordinates to China GCJ-02 (Mars coordinates) when inside China mainland."""
    if not is_in_china_mainland(lat, lon):
        return (lat, lon)
    a = 6378245.0
    ee = 0.00669342162296594323
    d_lat = _gcj_transform_lat(lon - 105.0, lat - 35.0)
    d_lon = _gcj_transform_lon(lon - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1.0 - ee * magic * magic
    sqrt_magic = math.sqrt(magic)
    d_lat = (d_lat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrt_magic) * math.pi)
    d_lon = (d_lon * 180.0) / (a / sqrt_magic * math.cos(rad_lat) * math.pi)
    return (lat + d_lat, lon + d_lon)


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """Convert GCJ-02 coordinates back to WGS84 (approximate inverse)."""
    if not is_in_china_mainland(lat, lon):
        return (lat, lon)
    g_lat, g_lon = wgs84_to_gcj02(lat, lon)
    return (lat * 2.0 - g_lat, lon * 2.0 - g_lon)


def gcj02_to_bd09(lat: float, lon: float) -> tuple[float, float]:
    """Convert GCJ-02 coordinates to Baidu BD-09."""
    x_pi = math.pi * 3000.0 / 180.0
    z = math.sqrt(lon * lon + lat * lat) + 0.00002 * math.sin(lat * x_pi)
    theta = math.atan2(lat, lon) + 0.000003 * math.cos(lon * x_pi)
    return (z * math.sin(theta) + 0.006, z * math.cos(theta) + 0.0065)


def detect_geocode_region(lat: float, lon: float) -> str:
    """Detect geocode routing region ('cn', 'jp', 'kr', 'th', or 'global') from coordinates."""
    if 33.0 <= lat <= 38.7 and 124.5 <= lon <= 131.9:
        return "kr"
    if 24.0 <= lat <= 45.6 and 129.5 <= lon <= 146.0:
        return "jp"
    if is_in_china_mainland(lat, lon):
        return "cn"
    if 5.5 <= lat <= 20.6 and 97.3 <= lon <= 105.7:
        return "th"
    return "global"


_PLACE_SUBADMIN_RE = re.compile(
    r"^(?:แขวง|ตำบล|ต\.|เทศบาลนคร|เทศบาลเมือง|เทศบาลตำบล|เทศบาล|องค์การบริหารส่วนตำบล|อบต\.|"
    r"khwaeng|tambon|sub-?district|municipality)\s*",
    flags=re.IGNORECASE,
)
_PLACE_ADMIN_PREFIX_RE = re.compile(
    r"^(?:เขต|อำเภอ|อ\.|จังหวัด|จ\.|amphoe|district|khet|province|city of)\s+",
    flags=re.IGNORECASE,
)


def canonical_place_group_name(location_name: str, lang: str = "th") -> str:
    """Collapse redundant Thai/EN sub-district/municipality prefixes (แขวง/ตำบล/เทศบาล) for Places grouping."""
    raw = str(location_name or "").strip()
    if not raw or raw == DEFAULT_UNKNOWN_LOCATION or raw.upper().startswith("GPS "):
        return raw

    # Support both comma-separated and underscore-joined hierarchy strings
    raw_parts = [p.strip() for p in re.split(r"\s*,\s*", raw) if p.strip()]
    if len(raw_parts) == 1 and "_" in raw_parts[0] and not raw_parts[0].startswith("GPS "):
        cand_u = [p.strip() for p in raw_parts[0].split("_") if p.strip()]
        if len(cand_u) >= 2:
            raw_parts = cand_u

    if len(raw_parts) <= 1:
        cleaned = _PLACE_SUBADMIN_RE.sub("", raw).strip()
        return cleaned or raw

    kept: list[str] = []
    seen_core: set[str] = set()
    has_higher_admin = len(raw_parts) >= 2

    for idx, part in enumerate(raw_parts):
        is_subadmin = bool(_PLACE_SUBADMIN_RE.match(part))
        # Drop pure sub-district/municipality tier when a broader district/city/province exists
        if is_subadmin and has_higher_admin and idx < len(raw_parts) - 1:
            stripped_sub = _PLACE_SUBADMIN_RE.sub("", part).strip()
            # Also skip if its stem duplicates the following district/city part (e.g. แขวงปทุมวัน, เขตปทุมวัน)
            rest_joined = " ".join(raw_parts[idx + 1 :]).casefold()
            if not stripped_sub or stripped_sub.casefold() in rest_joined or len(raw_parts) >= 3:
                continue
        cleaned = _PLACE_SUBADMIN_RE.sub("", part).strip() if is_subadmin else part
        # Normalize "เมืองสมุทรปราการ" vs "สมุทรปราการ" / "กรุงเทพมหานคร" vs "กรุงเทพ"
        core = _PLACE_ADMIN_PREFIX_RE.sub("", cleaned).strip()
        core_cf = core.casefold()
        if not core_cf:
            continue
        if core_cf in seen_core or any(core_cf in prev or prev in core_cf for prev in seen_core if len(prev) >= 4 and len(core_cf) >= 4):
            continue
        seen_core.add(core_cf)
        kept.append(cleaned)

    if not kept:
        return raw
    # Keep at most 3 clean tiers (e.g. POI / District / Province or City / Province)
    if len(kept) > 3:
        kept = [kept[0], kept[-2], kept[-1]]
    return ", ".join(kept)


def format_poi_hierarchy(
    poi: str = "",
    city: str = "",
    state: str = "",
    country: str = "",
    local_name: str = "",
    lang: str = "th",
) -> str:
    """Format POI + City/District + State/Province + Country cleanly without duplicates."""
    parts: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        s = str(val or "").strip()
        if not s or s.upper().startswith("GPS "):
            return
        k = s.casefold()
        if k not in seen:
            seen.add(k)
            parts.append(s)

    poi_clean = str(poi or "").strip()
    local_clean = str(local_name or "").strip()
    if poi_clean and local_clean and local_clean.casefold() not in poi_clean.casefold() and poi_clean.casefold() not in local_clean.casefold():
        _add(f"{poi_clean} ({local_clean})")
    else:
        _add(poi_clean or local_clean)
    _add(city)
    _add(state)
    _add(country)
    return ", ".join(parts)


def offline_reverse_geocode_from_places(
    lat: float,
    lon: float,
    lang: str = "th",
) -> str:
    """Resolve (lat, lon) offline against core/places_data.json global POIs, landmarks, and regions."""
    try:
        from core.search_synonyms import load_places_data
    except ImportError:
        try:
            from search_synonyms import load_places_data
        except ImportError:
            return DEFAULT_UNKNOWN_LOCATION

    data = load_places_data() or {}
    lang_code = str(lang or "th").strip().lower().split("-")[0].split("_")[0] or "th"

    # 1. Structured global_pois (accurate haversine radius + POI/City/State/Country hierarchy)
    global_pois = data.get("global_pois")
    if isinstance(global_pois, list):
        poi_hits: list[tuple[float, float, str]] = []
        for entry in global_pois:
            if not isinstance(entry, dict):
                continue
            try:
                p_lat = float(entry["lat"])
                p_lon = float(entry["lon"])
                r_km = float(entry.get("radius_km", 2.0))
            except (KeyError, TypeError, ValueError):
                continue
            if r_km <= 0:
                continue
            dist_km = haversine_km(lat, lon, p_lat, p_lon)
            if dist_km <= r_km:
                poi_name = str(entry.get("th") if lang_code == "th" else entry.get("en") or entry.get("th") or "").strip()
                local_nm = str(entry.get("local") or "").strip()
                city_nm = str(entry.get("city_th") if lang_code == "th" else entry.get("city") or "").strip() or str(entry.get("city") or "").strip()
                state_nm = str(entry.get("state_th") if lang_code == "th" else entry.get("state") or "").strip() or str(entry.get("state") or "").strip()
                country_nm = str(entry.get("country_th") if lang_code == "th" else entry.get("country") or "").strip() or str(entry.get("country") or "").strip()
                formatted = format_poi_hierarchy(
                    poi=poi_name,
                    city=city_nm,
                    state=state_nm,
                    country=country_nm,
                    local_name=local_nm if local_nm and any(ord(c) > 127 for c in local_nm) and lang_code != "th" else "",
                    lang=lang_code,
                )
                if formatted:
                    poi_hits.append((r_km, dist_km, formatted))
        if poi_hits:
            poi_hits.sort(key=lambda item: (round(item[0], 3), round(item[1], 4)))
            return poi_hits[0][2]

    candidates: list[tuple[float, float, int, str]] = []
    for section in ("gps_landmarks_exact", "gps_landmarks"):
        mapping = data.get(section)
        if not isinstance(mapping, dict):
            continue
        for name, spec in mapping.items():
            if not isinstance(spec, (list, tuple)) or len(spec) < 3:
                continue
            try:
                lm_lat = float(spec[0])
                lm_lon = float(spec[1])
                radius = float(spec[2])
            except (TypeError, ValueError):
                continue
            if radius <= 0:
                continue
            if abs(lat - lm_lat) <= radius and abs(lon - lm_lon) <= radius:
                dist = ((lat - lm_lat) ** 2 + (lon - lm_lon) ** 2) ** 0.5
                is_thai = any("\u0E00" <= ch <= "\u0E7F" for ch in name)
                is_ascii = all(ord(ch) < 128 for ch in name)
                if lang_code == "th":
                    lang_pref = 0 if is_thai else (1 if is_ascii else 2)
                else:
                    lang_pref = 0 if is_ascii else (1 if is_thai else 2)
                candidates.append(((2.0 * radius) ** 2, dist, lang_pref, str(name).strip()))
    reg_map = data.get("region_bboxes")
    if isinstance(reg_map, dict):
        for name, spec in reg_map.items():
            if not isinstance(spec, dict):
                continue
            raw_boxes = spec.get("boxes") or []
            matched_box = None
            for b in raw_boxes:
                if not isinstance(b, (list, tuple)) or len(b) < 4:
                    continue
                b0, b1, b2, b3 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
                if b0 <= lat <= b1 and b2 <= lon <= b3:
                    matched_box = (b0, b1, b2, b3)
                    break
            if not matched_box:
                continue
            area = abs(matched_box[1] - matched_box[0]) * abs(matched_box[3] - matched_box[2])
            mid_lat = 0.5 * (matched_box[0] + matched_box[1])
            mid_lon = 0.5 * (matched_box[2] + matched_box[3])
            dist = ((lat - mid_lat) ** 2 + (lon - mid_lon) ** 2) ** 0.5
            label = str((spec.get("th") or spec.get("en") or name) if lang_code == "th" else (spec.get("en") or spec.get("th") or name)).strip()
            if label:
                candidates.append((area, dist, 0, label))

    if not candidates:
        return DEFAULT_UNKNOWN_LOCATION

    candidates.sort(key=lambda item: (round(item[0], 5), item[2], round(item[1], 6), -len(item[3])))
    best_name = candidates[0][3]
    return best_name or DEFAULT_UNKNOWN_LOCATION


def _offline_geocode_fallback(
    lat: float,
    lon: float,
    lang_code: str,
    cache_manager: Optional["CacheManager"] = None,
) -> str:
    """Resolve (lat, lon) via offline places_data.json and cache only non-GPS, non-unknown names."""
    offline_loc = offline_reverse_geocode_from_places(float(lat), float(lon), lang=lang_code)
    if offline_loc and offline_loc != DEFAULT_UNKNOWN_LOCATION and not offline_loc.upper().startswith("GPS "):
        clean = sanitize_folder_segment(offline_loc, fallback=DEFAULT_UNKNOWN_LOCATION)
        if cache_manager is not None and clean != DEFAULT_UNKNOWN_LOCATION and not clean.upper().startswith("GPS "):
            try:
                cache_manager.save_cached_geocode(lat, lon, clean, lang=lang_code)
            except Exception:
                pass
        return clean
    return DEFAULT_UNKNOWN_LOCATION


def reverse_geocode_location(
    lat: Optional[float],
    lon: Optional[float],
    cache_manager: Optional["CacheManager"] = None,
    allow_network: bool = True,
    http_fetcher: Optional[Callable[[str], dict]] = None,
    lang: str = "th",
) -> str:
    """Resolve (lat, lon) to a clean Province/District/Landmark folder name with SQLite caching per language."""
    if lat is None or lon is None:
        return DEFAULT_UNKNOWN_LOCATION

    lang_code = str(lang or "th").strip().lower().split("-")[0].split("_")[0] or "th"

    if cache_manager is not None:
        try:
            cached = cache_manager.get_cached_geocode(lat, lon, lang=lang_code)
            if cached and not str(cached).strip().upper().startswith("GPS "):
                return sanitize_folder_segment(cached, fallback=DEFAULT_UNKNOWN_LOCATION)
        except Exception:
            pass

    if not allow_network and http_fetcher is None:
        return _offline_geocode_fallback(float(lat), float(lon), lang_code, cache_manager=cache_manager)

    region = detect_geocode_region(float(lat), float(lon))
    if region == "cn":
        accept_lang = f"{lang_code},zh-CN,en" if lang_code not in ("zh", "en") else ("zh-CN,en" if lang_code == "zh" else "en,zh-CN")
    elif region == "jp":
        accept_lang = f"{lang_code},ja,en" if lang_code not in ("ja", "en") else ("ja,en" if lang_code == "ja" else "en,ja")
    elif region == "kr":
        accept_lang = f"{lang_code},ko,en" if lang_code not in ("ko", "en") else ("ko,en" if lang_code == "ko" else "en,ko")
    else:
        accept_lang = f"{lang_code},en" if lang_code != "en" else "en"

    # For China, optional Amap (Gaode) REST API if configured, else Nominatim with GCJ-02/WGS84 fallback
    amap_key = os.environ.get("PHOTOAI_AMAP_KEY", "").strip()
    if region == "cn" and amap_key and http_fetcher is None:
        try:
            g_lat, g_lon = wgs84_to_gcj02(float(lat), float(lon))
            amap_url = (
                "https://restapi.amap.com/v3/geocode/regeo?"
                + urllib.parse.urlencode(
                    {
                        "key": amap_key,
                        "location": f"{g_lon:.6f},{g_lat:.6f}",
                        "extensions": "all",
                        "radius": "1000",
                    }
                )
            )
            req = urllib.request.Request(amap_url, headers={"User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                amap_data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(amap_data, dict) and str(amap_data.get("status")) == "1":
                regeo = amap_data.get("regeocode") or {}
                ac = regeo.get("addressComponent") or {}
                pois = regeo.get("pois") or []
                poi_name = str(pois[0].get("name") or "").strip() if pois and isinstance(pois[0], dict) else ""
                city_val = str(ac.get("city") if isinstance(ac.get("city"), str) else ac.get("district") or "").strip()
                prov_val = str(ac.get("province") or "").strip()
                country_val = str(ac.get("country") or "China").strip()
                loc_str = format_poi_hierarchy(poi=poi_name, city=city_val, state=prov_val, country=country_val, lang=lang_code)
                if loc_str:
                    loc_clean = sanitize_folder_segment(loc_str, fallback=DEFAULT_UNKNOWN_LOCATION)
                    if cache_manager is not None and loc_clean != DEFAULT_UNKNOWN_LOCATION:
                        try:
                            cache_manager.save_cached_geocode(lat, lon, loc_clean, lang=lang_code)
                        except Exception:
                            pass
                    return loc_clean
        except Exception:
            pass

    url = (
        "https://nominatim.openstreetmap.org/reverse?"
        + urllib.parse.urlencode(
            {
                "format": "jsonv2",
                "lat": f"{float(lat):.5f}",
                "lon": f"{float(lon):.5f}",
                "zoom": "16",
                "namedetails": "1",
                "accept-language": accept_lang,
            }
        )
    )
    data: Optional[dict] = None
    if http_fetcher is not None:
        try:
            data = http_fetcher(url)
        except Exception:
            data = None
    else:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"PhotoOrganizerAI/{config.APP_VERSION_NAME}"},
        )
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=6.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                break
            except Exception:
                data = None
                if attempt == 0:
                    time.sleep(0.25)

    if not isinstance(data, dict):
        return _offline_geocode_fallback(float(lat), float(lon), lang_code, cache_manager=cache_manager)

    addr = data.get("address") if isinstance(data.get("address"), dict) else {}
    poi_val = (
        addr.get("tourism")
        or addr.get("attraction")
        or addr.get("national_park")
        or addr.get("historic")
        or addr.get("place_of_worship")
        or addr.get("amenity")
        or addr.get("natural")
        or addr.get("leisure")
        or addr.get("park")
        or ""
    )
    state_val = (
        addr.get("province")
        or addr.get("state")
        or addr.get("region")
        or ""
    )
    city_val = (
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or ""
    )
    local_val = (
        poi_val
        or addr.get("suburb")
        or addr.get("city_district")
        or addr.get("district")
        or addr.get("county")
        or ""
    )
    country_val = addr.get("country") or ""
    namedetails = data.get("namedetails") if isinstance(data.get("namedetails"), dict) else {}
    local_nd = (
        namedetails.get("name:zh")
        or namedetails.get("name:ja")
        or namedetails.get("name:ko")
        or namedetails.get("name:th")
        or namedetails.get("name")
        or ""
    )

    parts: list[str] = []
    seen_parts: set[str] = set()

    def _add_part(val: Any) -> None:
        s = str(val or "").strip()
        if s and not s.upper().startswith("GPS ") and s.casefold() not in seen_parts:
            seen_parts.add(s.casefold())
            parts.append(s)

    if state_val:
        if city_val and city_val.strip().casefold() != str(state_val).strip().casefold():
            _add_part(poi_val)
            _add_part(city_val)
            _add_part(state_val)
        else:
            _add_part(state_val)
            _add_part(local_val)
    else:
        _add_part(poi_val)
        _add_part(city_val)
        _add_part(local_val)
    _add_part(country_val)
    if not parts and data.get("name"):
        _add_part(data["name"])
    if region in ("cn", "jp", "kr") and local_nd and str(local_nd).strip().casefold() not in seen_parts and parts:
        parts[0] = f"{parts[0]} ({str(local_nd).strip()})"

    loc_name = sanitize_folder_segment("_".join(parts), fallback=DEFAULT_UNKNOWN_LOCATION) if parts else DEFAULT_UNKNOWN_LOCATION
    if loc_name == DEFAULT_UNKNOWN_LOCATION or loc_name.upper().startswith("GPS "):
        return _offline_geocode_fallback(float(lat), float(lon), lang_code, cache_manager=cache_manager)
    if cache_manager is not None:
        try:
            cache_manager.save_cached_geocode(lat, lon, loc_name, lang=lang_code)
        except Exception:
            pass
    return loc_name


def _extract_face_descriptors(
    image_path: Path,
    cache_manager: Optional["CacheManager"] = None,
    input_dir: Optional[Path | str] = None,
) -> list[np.ndarray]:
    """Extract normalized 128D/512D face embeddings via MediaPipe/SFace with OpenCV Haar fallback."""
    try:
        from core.face_embedder import extract_face_embeddings

        vecs, _backend = extract_face_embeddings(
            image_path,
            cache_manager=cache_manager,
            input_dir=input_dir,
        )
        if vecs:
            return vecs
    except Exception:
        pass

    bgr = load_cv2_bgr(image_path)
    if bgr is None or bgr.size == 0:
        return []
    h, w = bgr.shape[:2]
    max_dim = 800
    if max(h, w) > max_dim:
        scale = max_dim / float(max(h, w))
        bgr = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    boxes: list[tuple[int, int, int, int]] = []
    for xml_name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        try:
            cascade_path = os.path.join(cv2.data.haarcascades, xml_name)
            if not os.path.isfile(cascade_path):
                continue
            cascade = cv2.CascadeClassifier(cascade_path)
            detected = cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(32, 32))
            for (x, y, fw, fh) in detected:
                boxes.append((int(x), int(y), int(fw), int(fh)))
            if boxes:
                break
        except Exception:
            continue
    if not boxes:
        return []

    descriptors: list[np.ndarray] = []
    for (x, y, fw, fh) in boxes:
        crop = bgr[y : y + fh, x : x + fw]
        if crop.size == 0:
            continue
        small_gray = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (24, 24), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [12, 8], [0, 180, 0, 256]).ravel()
        vec = np.concatenate([small_gray.astype(np.float32).ravel() / 255.0, hist.astype(np.float32)])
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            vec = vec / norm
        descriptors.append(vec)
    return descriptors


def cluster_face_labels(
    items: list[dict[str, Any]],
    multi_face_mode: str = "family_group",
    similarity_threshold: float = 0.84,
    descriptor_extractor: Optional[Callable[[Path], list[np.ndarray]]] = None,
) -> dict[str, list[str]]:
    """Assign person/face folder labels to each photo path using lightweight face clustering.

    - If a photo already has `person_labels`, those are respected.
    - No face detected -> `[วิวและสิ่งของ]`.
    - 1 face -> `[Person_01]` (clustered by cosine similarity across photos).
    - >= 2 faces:
      * `multi_face_mode == "family_group"` -> `[กลุ่มครอบครัว]`
      * `multi_face_mode == "copy_per_person"` -> list of unique person labels in that photo
    """
    extractor = descriptor_extractor or _extract_face_descriptors
    centroids: list[np.ndarray] = []
    cluster_counts: list[int] = []
    result: dict[str, list[str]] = {}

    for item in items:
        path = Path(item["path"])
        key = os.path.normcase(os.path.abspath(str(path)))
        preset = item.get("person_labels")
        if preset:
            clean_preset = [sanitize_folder_segment(p, fallback="Person") for p in preset if str(p).strip()]
            if len(clean_preset) >= 2 and multi_face_mode == "family_group":
                result[key] = [DEFAULT_FAMILY_GROUP_FOLDER]
            elif clean_preset:
                result[key] = list(dict.fromkeys(clean_preset))
            else:
                result[key] = [DEFAULT_SCENERY_FOLDER]
            continue

        descs = extractor(path) if path.is_file() else []
        if not descs:
            # Respect cached faces_detected if Haar missed a profile face
            known_faces = int(item.get("faces_detected") or 0)
            if known_faces >= 2 and multi_face_mode == "family_group":
                result[key] = [DEFAULT_FAMILY_GROUP_FOLDER]
            elif known_faces >= 1:
                result[key] = ["Person_01"]
            else:
                result[key] = [DEFAULT_SCENERY_FOLDER]
            continue

        labels_in_photo: list[str] = []
        for vec in descs:
            best_idx = -1
            best_sim = -1.0
            for idx, centroid in enumerate(centroids):
                if centroid.shape == vec.shape:
                    sim = float(np.dot(centroid, vec))
                    if sim > best_sim:
                        best_sim = sim
                        best_idx = idx
            if best_idx >= 0 and best_sim >= similarity_threshold:
                n = cluster_counts[best_idx]
                updated = (centroids[best_idx] * n + vec) / float(n + 1)
                norm = float(np.linalg.norm(updated))
                centroids[best_idx] = updated / norm if norm > 1e-6 else updated
                cluster_counts[best_idx] = n + 1
                lbl = f"Person_{best_idx + 1:02d}"
            else:
                centroids.append(vec.copy())
                cluster_counts.append(1)
                lbl = f"Person_{len(centroids):02d}"
            if lbl not in labels_in_photo:
                labels_in_photo.append(lbl)

        if len(labels_in_photo) >= 2 and multi_face_mode == "family_group":
            result[key] = [DEFAULT_FAMILY_GROUP_FOLDER]
        else:
            result[key] = labels_in_photo

    return result


def _unique_dest_path(dest_dir: Path, filename: str, reserved: set[str]) -> Path:
    """Compute a collision-free destination path, tracking reserved paths during preview."""
    safe_name = sanitize_folder_segment(Path(filename).name, fallback="photo.jpg")
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    cand = dest_dir / safe_name
    cand_key = os.path.normcase(os.path.abspath(str(cand)))
    if not cand.exists() and cand_key not in reserved:
        reserved.add(cand_key)
        return cand
    counter = 1
    while True:
        cand = dest_dir / f"{stem}_{counter}{suffix}"
        cand_key = os.path.normcase(os.path.abspath(str(cand)))
        if not cand.exists() and cand_key not in reserved:
            reserved.add(cand_key)
            return cand
        counter += 1


def build_finalize_plan(
    output_roots: list[Path],
    dest_to_orig: dict[str, Path],
    fallback_input: Optional[Path] = None,
    strategy: str = "return_all",
    split_categories: Optional[list[str]] = None,
    target_new_folder: Optional[Path | str] = None,
    use_date: bool = False,
    use_location: bool = False,
    use_person: bool = False,
    multi_face_mode: str = "family_group",
    file_action: str = "move",
    return_unselected: bool = True,
    record_lookup: Optional[dict[str, Any]] = None,
    cache_manager: Optional["CacheManager"] = None,
    allow_geocode_network: bool = True,
    http_fetcher: Optional[Callable[[str], dict]] = None,
    descriptor_extractor: Optional[Callable[[Path], list[np.ndarray]]] = None,
    lang: str = "th",
) -> dict[str, Any]:
    """Build a complete dry-run preview plan for finalizing outputs to source or splitting into new folders."""
    norm_strategy = (strategy or "return_all").strip().lower()
    if norm_strategy not in ("return_all", "split_new_folder"):
        norm_strategy = "return_all"
    norm_action = "copy" if str(file_action or "move").strip().lower() == "copy" else "move"
    norm_face_mode = "copy_per_person" if str(multi_face_mode or "").strip().lower() == "copy_per_person" else "family_group"
    split_cat_set = set(split_categories) if split_categories is not None else set(config.OUTPUT_FOLDERS)

    # Discover all active files under output_roots
    discovered: list[dict[str, Any]] = []
    for root in output_roots:
        if root is None or not Path(root).is_dir():
            continue
        root_p = Path(root)
        for cat in config.OUTPUT_FOLDERS:
            cat_dir = root_p / cat
            if not cat_dir.is_dir():
                continue
            for dirpath, _dnames, fnames in os.walk(cat_dir):
                for fn in fnames:
                    fp = Path(dirpath) / fn
                    if not fp.is_file() or fp.is_symlink():
                        continue
                    try:
                        sz = fp.stat().st_size
                    except OSError:
                        continue
                    fp_norm = os.path.normcase(os.path.abspath(str(fp)))
                    orig = dest_to_orig.get(fp_norm)
                    from_fallback = False
                    if orig is None and fallback_input is not None and Path(fallback_input).is_dir():
                        orig = Path(fallback_input) / fn
                        from_fallback = True
                    rec_map = record_lookup or {}
                    rec_info = (
                        rec_map.get(fp_norm)
                        or rec_map.get(fp_norm.lower())
                        or rec_map.get(str(fp.resolve()).lower())
                        or {}
                    )
                    if not rec_info and orig is not None:
                        orig_norm = os.path.normcase(os.path.abspath(str(orig)))
                        rec_info = (
                            rec_map.get(orig_norm)
                            or rec_map.get(orig_norm.lower())
                            or {}
                        )
                    discovered.append(
                        {
                            "path": fp,
                            "fp_norm": fp_norm,
                            "filename": fn,
                            "size": sz,
                            "category": cat,
                            "orig": orig,
                            "from_fallback": from_fallback,
                            "faces_detected": rec_info.get("faces_detected", 0),
                            "person_labels": rec_info.get("person_labels") or [],
                            "location_name": rec_info.get("location_name") or "",
                            "gps_lat": rec_info.get("gps_lat"),
                            "gps_lon": rec_info.get("gps_lon"),
                        }
                    )

    # Determine target root when splitting to new folder
    split_root: Optional[Path] = None
    if norm_strategy == "split_new_folder":
        if target_new_folder and str(target_new_folder).strip():
            split_root = Path(str(target_new_folder).strip())
        elif fallback_input is not None:
            split_root = Path(fallback_input) / "Organized_Export"
        elif output_roots:
            split_root = Path(output_roots[0]).parent / "Organized_Export"

    # Pre-cluster faces once for items being split with use_person=True
    person_map: dict[str, list[str]] = {}
    if norm_strategy == "split_new_folder" and use_person:
        split_items = [it for it in discovered if it["category"] in split_cat_set]
        person_map = cluster_face_labels(
            split_items,
            multi_face_mode=norm_face_mode,
            descriptor_extractor=descriptor_extractor,
        )

    planned_ops: list[dict[str, Any]] = []
    folder_buckets: dict[str, list[str]] = {}
    conflicts: list[dict[str, Any]] = []
    reserved: set[str] = set()
    return_count = 0
    redundant_count = 0
    split_count = 0
    total_bytes = 0

    for item in discovered:
        fp: Path = item["path"]
        cat: str = item["category"]
        orig: Optional[Path] = item["orig"]
        sz: int = item["size"]
        total_bytes += sz

        if norm_strategy == "split_new_folder" and cat in split_cat_set and split_root is not None:
            sub_segments: list[str] = []
            if not (use_date or use_location or use_person):
                sub_segments.append(cat)
            if use_date:
                date_str, _src = extract_photo_date(fp)
                sub_segments.append(date_str)
            if use_location:
                loc_name = item.get("location_name") or ""
                if not loc_name:
                    lat, lon = item.get("gps_lat"), item.get("gps_lon")
                    if lat is None or lon is None:
                        gps = extract_exif_gps(fp)
                        if gps is not None:
                            lat, lon = gps
                    loc_name = reverse_geocode_location(
                        lat,
                        lon,
                        cache_manager=cache_manager,
                        allow_network=allow_geocode_network,
                        http_fetcher=http_fetcher,
                        lang=lang,
                    )
                sub_segments.append(sanitize_folder_segment(loc_name, fallback=DEFAULT_UNKNOWN_LOCATION))

            person_folders: list[str] = (
                person_map.get(item["fp_norm"], [DEFAULT_SCENERY_FOLDER]) if use_person else [""]
            )
            for idx_p, pf in enumerate(person_folders):
                target_dir = split_root
                for seg in sub_segments:
                    target_dir = target_dir / seg
                if pf:
                    target_dir = target_dir / sanitize_folder_segment(pf, fallback=DEFAULT_SCENERY_FOLDER)
                dst = _unique_dest_path(target_dir, item["filename"], reserved)
                has_conflict = dst.name != item["filename"]
                if has_conflict:
                    conflicts.append({
                        "filename": item["filename"],
                        "resolved_name": dst.name,
                        "src": str(fp),
                        "dst": str(dst),
                        "reason": "filename_collision",
                    })
                # For multi-person copy_per_person: copy for all except last (or copy for all if file_action=='copy')
                op_kind = "copy" if (norm_action == "copy" or idx_p < len(person_folders) - 1) else "move"
                planned_ops.append(
                    {
                        "src": str(fp),
                        "dst": str(dst),
                        "op": op_kind,
                        "category": cat,
                        "size": sz,
                        "conflict": has_conflict,
                        "resolved_name": dst.name,
                    }
                )
                folder_key = str(target_dir)
                folder_buckets.setdefault(folder_key, []).append(item["filename"])
                split_count += 1
        elif norm_strategy == "return_all" or return_unselected:
            if orig is not None and orig.is_file():
                if item["from_fallback"]:
                    try:
                        if orig.stat().st_size != sz:
                            conflicts.append({
                                "filename": item["filename"],
                                "resolved_name": item["filename"],
                                "src": str(fp),
                                "dst": str(orig),
                                "reason": "different_size_exists",
                            })
                            continue
                    except OSError:
                        continue
                planned_ops.append(
                    {
                        "src": str(fp),
                        "dst": str(orig),
                        "op": "delete_redundant",
                        "category": cat,
                        "size": sz,
                        "conflict": False,
                    }
                )
                redundant_count += 1
            elif orig is not None:
                planned_ops.append(
                    {
                        "src": str(fp),
                        "dst": str(orig),
                        "op": "move",
                        "category": cat,
                        "size": sz,
                        "conflict": False,
                    }
                )
                folder_key = str(orig.parent)
                folder_buckets.setdefault(folder_key, []).append(item["filename"])
                return_count += 1

    folders_summary = [
        {
            "folder": fk,
            "count": len(fnames),
            "sample_files": fnames[:5],
        }
        for fk, fnames in sorted(folder_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:30]
    ]

    if norm_strategy == "split_new_folder":
        mode_desc = t("org_mode_split_new", lang=lang)
        msg = t(
            "org_plan_summary_split",
            lang=lang,
            mode_desc=mode_desc,
            split_count=f"{split_count:,}",
            folder_count=f"{len(folder_buckets):,}",
        )
        if return_count:
            msg += t("org_plan_return_suffix", lang=lang, return_count=f"{return_count:,}")
        if redundant_count:
            msg += t("org_plan_redundant_suffix", lang=lang, redundant_count=f"{redundant_count:,}")
    else:
        msg = t(
            "org_plan_summary_return",
            lang=lang,
            return_count=f"{return_count:,}",
            redundant_count=f"{redundant_count:,}",
        )

    return {
        "ok": True,
        "strategy": norm_strategy,
        "total_files": len(discovered),
        "total_bytes": total_bytes,
        "return_count": return_count,
        "redundant_delete_count": redundant_count,
        "split_count": split_count,
        "target_folder_count": len(folder_buckets),
        "target_folders_summary": folders_summary,
        "conflict_count": len(conflicts),
        "conflicts": conflicts[:50],
        "planned_operations": planned_ops,
        "output_roots": [str(Path(r)) for r in output_roots if r is not None],
        "message": msg,
    }


def _file_sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def safe_move_file(src: Path | str, dst: Path | str) -> Path:
    """Move a file safely, supporting cross-filesystem/cross-drive moves.

    Attempts ``shutil.move`` first. If that fails (e.g. EXDEV / cross-drive error),
    computes source SHA-256, falls back to ``shutil.copy2``, verifies destination
    existence, byte size, and constant-time SHA-256 digest, and only then removes
    the source file.
    """
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(src_p), str(dst_p))
        return dst_p
    except (OSError, shutil.Error):
        src_size = src_p.stat().st_size
        src_sha = _file_sha256_hex(src_p)
        shutil.copy2(str(src_p), str(dst_p))
        dst_ok = dst_p.is_file() and dst_p.stat().st_size == src_size
        if dst_ok:
            dst_sha = _file_sha256_hex(dst_p)
            dst_ok = hmac.compare_digest(src_sha, dst_sha)
        if not dst_ok:
            try:
                if dst_p.exists():
                    dst_p.unlink()
            except OSError:
                pass
            raise OSError(f"Cross-filesystem copy SHA-256/size verification failed for {src_p.name}")
        os.remove(str(src_p))
        return dst_p


def _default_tx_log_path() -> Path:
    base = getattr(config, "APP_PROFILE_DIR", None) or (Path.cwd() / "_app_profile")
    return Path(base) / "last_organize_tx.json"


def save_organize_transaction(
    tx_data: dict[str, Any],
    tx_log_path: Optional[Path] = None,
) -> Path:
    """Persist the most recent organize/finalize transaction log for temporary Undo."""
    p = Path(tx_log_path) if tx_log_path else _default_tx_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        **tx_data,
    }
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load_last_organize_transaction(
    tx_log_path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """Load the persisted last organize transaction log if present."""
    p = Path(tx_log_path) if tx_log_path else _default_tx_log_path()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_organize_transaction(tx_log_path: Optional[Path] = None) -> None:
    """Remove the persisted transaction log after Undo or expiration."""
    p = Path(tx_log_path) if tx_log_path else _default_tx_log_path()
    try:
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def undo_organize_transaction(
    tx_data: dict[str, Any],
    tx_log_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Revert reversible operations (move / copy) recorded in an organize transaction."""
    ops = list(tx_data.get("ops") or [])
    restored = 0
    removed_copies = 0
    skipped = 0
    permission_errors: list[str] = []
    errors: list[str] = []
    touched_parents: set[Path] = set()

    for item in reversed(ops):
        op = str(item.get("op") or "move")
        src = Path(item["src"])
        dst = Path(item["dst"])
        try:
            if op == "move":
                if not dst.is_file():
                    skipped += 1
                    errors.append(t("org_undo_missing_dst", name=dst.name))
                    continue
                touched_parents.add(dst.parent)
                safe_move_file(dst, src)
                restored += 1
            elif op == "copy":
                if dst.is_file():
                    touched_parents.add(dst.parent)
                    os.remove(str(dst))
                    removed_copies += 1
        except PermissionError as exc:
            skipped += 1
            pe = t("org_undo_permission_error", name=dst.name, exc=exc)
            permission_errors.append(pe)
            errors.append(pe)
        except OSError as exc:
            skipped += 1
            errors.append(t("org_undo_failed", name=dst.name, exc=exc))

    for pdir in sorted(touched_parents, key=lambda d: len(str(d)), reverse=True):
        try:
            if pdir.is_dir() and not any(pdir.iterdir()):
                pdir.rmdir()
        except OSError:
            pass

    clear_organize_transaction(tx_log_path=tx_log_path)
    undo_msg = t("org_undo_success", restored=f"{restored:,}")
    if removed_copies:
        undo_msg += t("org_undo_removed_copies_suffix", removed_copies=f"{removed_copies:,}")
    if skipped:
        undo_msg += t("org_undo_skipped_suffix", skipped=f"{skipped:,}")
    return {
        "ok": True,
        "restored": restored,
        "removed_copies": removed_copies,
        "skipped_count": skipped,
        "permission_errors": permission_errors,
        "errors": errors,
        "message": undo_msg,
    }


def execute_finalize_plan(
    plan: dict[str, Any],
    cache_manager: Optional["CacheManager"] = None,
    tx_log_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Execute a previously previewed finalize plan safely and clean up empty output folders."""
    ops = list(plan.get("planned_operations") or [])
    moved = 0
    copied = 0
    redundant_deleted = 0
    bytes_freed = 0
    skipped = 0
    errors: list[str] = []
    permission_errors: list[str] = []
    created_folders: set[str] = set()
    executed_ops: list[dict[str, Any]] = []

    for op_item in ops:
        src = Path(op_item["src"])
        dst = Path(op_item["dst"])
        op = str(op_item.get("op") or "move")
        sz = int(op_item.get("size") or 0)
        if not src.is_file() or src.is_symlink():
            skipped += 1
            continue
        try:
            if op == "delete_redundant":
                os.remove(str(src))
                redundant_deleted += 1
                bytes_freed += sz
            elif op == "copy":
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(dst))
                copied += 1
                created_folders.add(str(dst.parent))
                executed_ops.append({"op": "copy", "src": str(src), "dst": str(dst)})
            else:
                safe_move_file(src, dst)
                moved += 1
                created_folders.add(str(dst.parent))
                executed_ops.append({"op": "move", "src": str(src), "dst": str(dst)})
        except PermissionError as exc:
            skipped += 1
            pe = f"Permission Error ({src.name}): {exc}"
            permission_errors.append(pe)
            errors.append(pe)
        except OSError as exc:
            skipped += 1
            errors.append(f"{op} failed ({src.name}): {exc}")

    # Clean empty directories inside output_roots
    for root_str in plan.get("output_roots") or []:
        root_p = Path(root_str)
        if not root_p.is_dir():
            continue
        for cat in config.OUTPUT_FOLDERS:
            cat_dir = root_p / cat
            if not cat_dir.is_dir():
                continue
            for dirpath, _dn, _fn in os.walk(cat_dir, topdown=False):
                try:
                    if not any(Path(dirpath).iterdir()):
                        Path(dirpath).rmdir()
                except OSError:
                    pass
        try:
            if not any(root_p.iterdir()):
                root_p.rmdir()
        except OSError:
            pass

    if cache_manager is not None and plan.get("output_roots"):
        try:
            cache_manager.mark_outputs_finalized([str(r) for r in plan["output_roots"]])
            cache_manager.flush()
        except Exception:
            pass

    if executed_ops:
        try:
            save_organize_transaction(
                {
                    "type": "finalize_split" if plan.get("strategy") == "split_new_folder" else "finalize",
                    "strategy": plan.get("strategy", "return_all"),
                    "ops": executed_ops,
                },
                tx_log_path=tx_log_path,
            )
        except Exception:
            pass

    return {
        "ok": True,
        "strategy": plan.get("strategy", "return_all"),
        "moved": moved,
        "copied": copied,
        "redundant_deleted": redundant_deleted,
        "bytes_freed": bytes_freed,
        "skipped": skipped,
        "created_folders": sorted(created_folders),
        "executed_ops": executed_ops,
        "undo_available": bool(executed_ops),
        "permission_errors": permission_errors,
        "errors": errors,
        "message": t(
            "org_execute_done",
            moved=f"{moved:,}",
            copied=f"{copied:,}",
            redundant_deleted=f"{redundant_deleted:,}",
        ),
    }
