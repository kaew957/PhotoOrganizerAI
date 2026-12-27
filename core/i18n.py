"""Centralized i18n loader and translator for PhotoOrganizerAI.

Fallback order is strictly:
    selected_lang -> "en" -> key
Never falls back to "th".
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any, Optional

SUPPORTED_LANGS: tuple[str, ...] = ("th", "en", "zh", "ja", "ko", "es", "fr", "de")

_LOCK = threading.RLock()
_CURRENT_LANG: str = "th"
_LOCALE_CACHE: dict[str, dict[str, Any]] = {}
_GUIDE_CACHE: dict[str, dict[str, Any]] = {}


def _resolve_locales_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "locales"
        if bundled.is_dir():
            return bundled
    return Path(__file__).resolve().parent.parent / "locales"


def normalize_lang(lang: Optional[str], default: str = "en") -> str:
    raw = str(lang or default).strip().lower()
    if not raw:
        return default
    if raw in SUPPORTED_LANGS:
        return raw
    short = raw.split("-")[0].split("_")[0]
    if short in SUPPORTED_LANGS:
        return short
    return default


def set_language(lang: Optional[str]) -> str:
    global _CURRENT_LANG
    norm = normalize_lang(lang, default="en")
    with _LOCK:
        _CURRENT_LANG = norm
    return norm


def get_language() -> str:
    with _LOCK:
        return _CURRENT_LANG


def reload_locales() -> None:
    with _LOCK:
        _LOCALE_CACHE.clear()
        _GUIDE_CACHE.clear()


def load_locale(lang: Optional[str] = None, locales_dir: Optional[Path] = None) -> dict[str, Any]:
    code = normalize_lang(lang or get_language(), default="en")
    use_cache = locales_dir is None
    with _LOCK:
        if use_cache and code in _LOCALE_CACHE:
            return _LOCALE_CACHE[code]
    base_dir = Path(locales_dir) if locales_dir is not None else _resolve_locales_dir()
    path = base_dir / f"{code}.json"
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception:
            data = {}
    if use_cache:
        with _LOCK:
            _LOCALE_CACHE[code] = data
    return data


def _guard_fallback_key(key: str, target_lang: str, kwargs: dict[str, Any]) -> str:
    """Prevent raw i18n keys (*_tpl, *_not_found) from leaking to the UI."""
    k = str(key or "").strip()
    is_th = str(target_lang or "").lower().startswith("th")
    if k.endswith("_not_found"):
        return "ไม่พบข้อมูลที่ค้นหา" if is_th else "No matching items found"
    if k.endswith("_tpl"):
        if kwargs:
            parts = [str(v) for v in kwargs.values() if v is not None and str(v) != ""]
            if parts:
                return " • ".join(parts)
        cleaned = k[:-4]
        for prefix in ("col_sub_", "gal_sel_", "gal_", "sec_folder_", "pg_", "swipe_", "top_search_"):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix):]
                break
        return cleaned.replace("_", " ").strip().capitalize() or ""
    return k


def t(key: str, lang: Optional[str] = None, **kwargs: Any) -> str:
    """Translate `key` using fallback order: selected_lang -> 'en' -> guarded fallback."""
    target_lang = normalize_lang(lang or get_language(), default="en")
    val: Any = load_locale(target_lang).get(key)
    if val is None and target_lang != "en":
        val = load_locale("en").get(key)
    if val is None:
        return _guard_fallback_key(key, target_lang, kwargs)
    text = str(val)
    if text == key and key.endswith(("_tpl", "_not_found")):
        return _guard_fallback_key(key, target_lang, kwargs)
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def load_guide_locale(lang: Optional[str] = None, locales_dir: Optional[Path] = None) -> dict[str, Any]:
    """Load `locales/guide_{lang}.json` with strict fallback: selected_lang -> 'en'."""
    code = normalize_lang(lang or get_language(), default="en")
    use_cache = locales_dir is None
    with _LOCK:
        if use_cache and code in _GUIDE_CACHE:
            return _GUIDE_CACHE[code]
    base_dir = Path(locales_dir) if locales_dir is not None else _resolve_locales_dir()
    for candidate in ([code, "en"] if code != "en" else ["en"]):
        path = base_dir / f"guide_{candidate}.json"
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if use_cache and candidate == code:
                        with _LOCK:
                            _GUIDE_CACHE[code] = raw
                    return raw
            except Exception:
                continue
    return {"ui": {}, "sections": []}
