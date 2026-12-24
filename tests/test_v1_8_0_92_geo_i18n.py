"""Unit tests for v1.8.0.92:
1. Language-keyed geocode_cache & cross-language place search / GPS radius / intent isolation
2. Centralized locales/*.json & locales/guide_*.json i18n with strict lang -> en -> key fallback
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest

from core.cache_manager import CacheManager
from core.i18n import (
    SUPPORTED_LANGS,
    get_language,
    load_guide_locale,
    load_locale,
    reload_locales,
    set_language,
    t,
)
from core.search_synonyms import (
    detect_intent_sql,
    expand_location_terms,
    load_places_data,
    normalize_multilingual_text,
)
from core.smart_organizer import reverse_geocode_location
from core.user_guide import get_guide_content

ROOT = Path(__file__).resolve().parent.parent
LOCALES_DIR = ROOT / "locales"
THAI_CHAR_RE = re.compile(r"[\u0e00-\u0e7f]")


def test_geocode_cache_separates_by_language_and_migrates_legacy(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.db"

    # Simulate a legacy database with geocode_cache lacking the `lang` column
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE geocode_cache (
            lat_key TEXT NOT NULL,
            lon_key TEXT NOT NULL,
            location_name TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (lat_key, lon_key)
        )
        """
    )
    conn.execute(
        "INSERT INTO geocode_cache (lat_key, lon_key, location_name, updated_at) VALUES (?, ?, ?, ?)",
        ("13.747", "100.539", "กรุงเทพมหานคร_ปทุมวัน", "2026-01-01T00:00:00"),
    )
    conn.commit()
    conn.close()

    cm = CacheManager(db_path=db_path)
    # Migrated legacy row should be preserved under 'th'
    assert cm.get_cached_geocode(13.7466, 100.5393, lang="th") == "กรุงเทพมหานคร_ปทุมวัน"
    assert cm.get_cached_geocode(13.7466, 100.5393, lang="en") is None

    # Saving 'en' and 'ja' must not overwrite 'th'
    cm.save_cached_geocode(13.7466, 100.5393, "Bangkok_PathumWan", lang="en")
    cm.save_cached_geocode(13.7466, 100.5393, "バンコク_パトゥムワン", lang="ja")

    assert cm.get_cached_geocode(13.7466, 100.5393, lang="th") == "กรุงเทพมหานคร_ปทุมวัน"
    assert cm.get_cached_geocode(13.7466, 100.5393, lang="en") == "Bangkok_PathumWan"
    assert cm.get_cached_geocode(13.7466, 100.5393, lang="ja") == "バンコク_パトゥムワン"

    # reverse_geocode_location uses lang-specific cache & accept-language
    calls: list[str] = []

    def fake_fetch(url: str) -> dict:
        calls.append(url)
        if "accept-language=fr" in url:
            return {"address": {"city": "Bangkok", "suburb": "Pathum Wan"}}
        return {"address": {"city": "Bangkok", "suburb": "Siam"}}

    loc_fr = reverse_geocode_location(13.7466, 100.5393, cache_manager=cm, http_fetcher=fake_fetch, lang="fr")
    assert loc_fr == "Bangkok_Pathum Wan"
    assert len(calls) == 1
    assert "accept-language=fr%2Cen" in calls[0]
    # Second call in 'fr' hits cache (no extra network call)
    assert reverse_geocode_location(13.7466, 100.5393, cache_manager=cm, http_fetcher=fake_fetch, lang="fr") == "Bangkok_Pathum Wan"
    assert len(calls) == 1
    cm.close()


def test_multilingual_normalization_cross_lang_search_and_gps_radii() -> None:
    # Latin diacritics stripped (FR/ES/DE) while CJK/Hangul/Thai preserved
    assert normalize_multilingual_text("Arrière-Plan Flou") == "arriere-plan flou"
    assert normalize_multilingual_text("Nítido") == "nitido"
    assert normalize_multilingual_text("กรุงเทพ มหานคร") == "กรุงเทพมหานคร"
    assert normalize_multilingual_text("東 京") == "東京"

    # Cross-language location expansion (CJK/KR/TH/EN)
    for q in ("曼谷", "バンコク", "방콕", "bangkok", "กรุงเทพ"):
        terms = expand_location_terms(q)
        assert "bangkok" in terms and "กรุงเทพ" in terms, f"Missing cross-lang terms for {q}: {terms}"

    # Diacritic-insensitive intent detection (FR/ES)
    assert detect_intent_sql("arriere-plan flou") == detect_intent_sql("arrière-plan flou")
    assert detect_intent_sql("nitido") == detect_intent_sql("nítido")

    # Location queries and words containing short ASCII substrings ('net' in 'monet'/'internet')
    # must NOT trigger visual intent SQL filters
    for loc_q in ("monet", "internet", "west lake", "centralworld", "บางปู", "ซีหู", "สยามพารากอน"):
        assert detect_intent_sql(loc_q) == [], f"Unexpected intent SQL for location query {loc_q}"

    # GPS radii: CentralWorld and Siam Paragon bounding boxes must NOT overlap
    places = load_places_data()
    for section in ("gps_landmarks", "gps_landmarks_exact"):
        cw = places[section]["centralworld"]
        sp = places[section]["paragon"]
        lon_dist = abs(float(cw[1]) - float(sp[1]))
        assert float(cw[2]) + float(sp[2]) < lon_dist, (
            f"{section}: CentralWorld radius {cw[2]} + Paragon radius {sp[2]} overlaps (lon_dist={lon_dist})"
        )


def test_locales_completeness_and_strict_non_thai_fallback() -> None:
    reload_locales()
    prev_lang = get_language()
    try:
        th_data = json.loads((LOCALES_DIR / "th.json").read_text(encoding="utf-8"))
        en_data = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))

        # Key parity between th.json and en.json
        missing_in_en = set(th_data.keys()) - set(en_data.keys())
        missing_in_th = set(en_data.keys()) - set(th_data.keys())
        assert not missing_in_en, f"Keys missing in en.json: {sorted(missing_in_en)}"
        assert not missing_in_th, f"Keys missing in th.json: {sorted(missing_in_th)}"

        # en.json must NOT contain any Thai characters
        thai_leaks = {k: v for k, v in en_data.items() if isinstance(v, str) and THAI_CHAR_RE.search(v)}
        assert not thai_leaks, f"Thai text leaked into en.json: {thai_leaks}"

        # Strict fallback: selected_lang -> en -> key (never th)
        set_language("en")
        assert t("best_note_single_sharp") == en_data["best_note_single_sharp"]
        assert not THAI_CHAR_RE.search(t("org_mode_split_new"))

        # Non-EN/non-TH language missing a backend key falls back to EN, never TH
        fr_val = t("org_mode_split_new", lang="fr")
        assert fr_val == en_data["org_mode_split_new"]
        assert not THAI_CHAR_RE.search(fr_val)

        # Unknown key returns the key itself
        assert t("nonexistent_i18n_key_xyz", lang="de") == "nonexistent_i18n_key_xyz"

        # Guide locale files exist for all 8 languages and guide_en has no Thai leaks
        for lc in SUPPORTED_LANGS:
            gp = LOCALES_DIR / f"guide_{lc}.json"
            assert gp.is_file(), f"Missing {gp}"
            g_data = load_guide_locale(lc)
            assert g_data.get("ui") and g_data.get("sections")

        guide_en_text = (LOCALES_DIR / "guide_en.json").read_text(encoding="utf-8")
        assert not THAI_CHAR_RE.search(guide_en_text), "Thai text leaked into guide_en.json"

        # get_guide_content('en') returns English guide content without Thai
        en_guide = get_guide_content("en")
        assert en_guide["lang"] == "en"
        assert not THAI_CHAR_RE.search(json.dumps(en_guide["ui"], ensure_ascii=False))
    finally:
        set_language(prev_lang)
