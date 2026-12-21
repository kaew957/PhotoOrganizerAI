import difflib
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ALIAS_FILE = BASE_DIR / "smart_aliases.json"
UNMATCHED_FILE = BASE_DIR / "unmatched_queries.json"

BASE_ALIASES = {
    "จิมทอมป์สัน": "jim thompson",
    "จิม ทอมป์สัน": "jim thompson",
    "จิมทอมสัน": "jim thompson",
    "จิม ทอมสัน": "jim thompson",
    "บางปู": "bangpoo",
    "บาง ปู": "bangpoo",
    "สถานตากอากาศบางปู": "bangpoo",
    "bang poo": "bangpoo",
    "bamg poo": "bamgpoo",
    "เซ็นทรัลเวิลด์": "centralworld",
    "เซ็นทรัล เวิลด์": "centralworld",
    "เซ็นทรัลเวิล์ด": "centralworld",
    "เซ็นทรัล": "central",
    "สมุทรปราการ": "samut prakan",
    "สมุทร ปราการ": "samut prakan",
    "โคราช": "นครราชสีมา",
    "นคร ราชสีมา": "นครราชสีมา",
    "korat": "นครราชสีมา",
    "nakhon ratchasima": "นครราชสีมา",
    "nakhon ratchasima province": "นครราชสีมา",
    "ฮ่องกง": "hong kong",
    "ฮ่อง กง": "hong kong",
    "จิมซาจุ่ย": "tsim sha tsui",
    "จิม ซา จุ่ย": "tsim sha tsui",
    "เบลอ": "blur",
    "ภาพเบลอ": "blur",
}

ALIAS_GROUPS: list[list[str]] = [
    ["บางปู", "บาง ปู", "bangpoo", "bang poo", "bamgpoo", "bamg poo", "bangpu"],
    ["จิมซาจุ่ย", "จิม ซา จุ่ย", "tsim sha tsui", "tsimshatsui", "yau tsim mong", "tst", "anita mui"],
    ["ฮ่องกง", "ฮ่อง กง", "hong kong", "hongkong"],
    ["สมุทรปราการ", "สมุทร ปราการ", "samut prakan", "samutprakan"],
    ["โคราช", "นครราชสีมา", "นคร ราชสีมา", "korat", "nakhon ratchasima"],
    ["เซ็นทรัลเวิลด์", "เซ็นทรัล เวิลด์", "เซ็นทรัลเวิล์ด", "centralworld", "central world", "ctw"],
    ["จิมทอมป์สัน", "จิม ทอมป์สัน", "จิมทอมสัน", "จิม ทอมสัน", "jim thompson", "jim thompson farm"],
]

KNOWN_KEYWORDS = [
    "blur", "blurred", "blurry", "sharp", "best", "picks",
    "central", "centralworld", "bangpoo", "bangpu", "bamgpoo",
    "jim thompson", "jim", "thompson", "selfie", "portrait",
    "golden hour", "sunset", "sunrise", "bokeh", "food",
    "บางปู", "สมุทรปราการ", "เซ็นทรัลเวิลด์", "จิมทอมป์สัน",
    "โคราช", "นครราชสีมา", "ฮ่องกง", "จิมซาจุ่ย",
]

TH_CHARS = "ๅ/-ภถุึคตจขชๆไำพะัีรนยบลฃฟหกดเ้่าสวงผปแอิืทมใฝ+๑๒๓๔ู฿๕๖๗๘๙๐\"ฎฑธํ๊ณฯญฐ,ฅฤฆฏโฌ็๋ษศซ.()ฉฮฺ์?ฒฬฦ"
EN_CHARS = "1234567890-=qwertyuiop[]\\asdfghjkl;'zxcvbnm,./!@#$%^&*()_+QWERTYUIOP{}|ASDFGHJKL:\"ZXCVBNM<>?"
TH_TO_EN = str.maketrans(TH_CHARS, EN_CHARS)
EN_TO_TH = str.maketrans(EN_CHARS, TH_CHARS)


def compact_thai_spaces(s: str) -> str:
    """Remove whitespace between adjacent Thai characters without altering Thai-English or multi-term spaces."""
    return re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", s or "")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def get_alias_group(raw_query: str) -> list[str]:
    """Return all normalized synonyms in the matching alias group for Multi-Alias Union Search."""
    q = _norm(raw_query)
    q_th = _norm(compact_thai_spaces(q))
    q_nospace = q_th.replace(" ", "")
    for group in ALIAS_GROUPS:
        for alias in group:
            an = _norm(alias)
            if q == an or q_th == _norm(compact_thai_spaces(an)) or q_nospace == an.replace(" ", ""):
                return list(dict.fromkeys(_norm(a) for a in group))
    return []


def load_aliases() -> dict[str, str]:
    merged = dict(BASE_ALIASES)
    if ALIAS_FILE.exists():
        try:
            saved = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                merged.update(saved)
        except Exception:
            pass
    return merged


def learn_alias(raw_query: str, resolved_query: str) -> None:
    rq = _norm(raw_query)
    res_q = _norm(resolved_query)
    if not rq or not res_q or rq == res_q:
        return
    try:
        saved = {}
        if ALIAS_FILE.exists():
            saved = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                saved = {}
        if saved.get(rq) != res_q:
            saved[rq] = res_q
            ALIAS_FILE.write_text(
                json.dumps(saved, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    except Exception:
        pass


def log_unmatched_query(raw_query: str) -> None:
    q = _norm(raw_query)
    if not q or len(q) > 60:
        return
    try:
        items = []
        if UNMATCHED_FILE.exists():
            items = json.loads(UNMATCHED_FILE.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        if q not in items:
            items.append(q)
            UNMATCHED_FILE.write_text(
                json.dumps(items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    except Exception:
        pass


def online_translate_fallback(raw_query: str, timeout: float = 2.5) -> str:
    q = _norm(raw_query)
    if not q or len(q) > 60:
        return ""
    try:
        has_thai = any("\u0e00" <= ch <= "\u0e7f" for ch in q)
        langpair = "th|en" if has_thai else "en|th"
        url = (
            "https://api.mymemory.translated.net/get?q="
            + urllib.parse.quote(q)
            + "&langpair="
            + langpair
        )
        req = urllib.request.Request(url, headers={"User-Agent": "PhotoOrganizerAI/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            translated = _norm(data.get("responseData", {}).get("translatedText", ""))
            if translated and translated != q:
                return translated
    except Exception:
        pass
    return ""


def generate_candidate_queries(raw_query: str, allow_online: bool = True) -> list[str]:
    q = _norm(raw_query)
    if not q:
        return []
    candidates = []
    aliases = load_aliases()

    def add(v: str):
        v = _norm(v)
        if v and v != q and v not in candidates:
            candidates.append(v)

    q_th_compact = _norm(compact_thai_spaces(q))
    add(q_th_compact)

    for grp_alias in get_alias_group(q):
        add(grp_alias)

    q_nospace = q_th_compact.replace(" ", "")
    for k, v in aliases.items():
        kn = _norm(k)
        if q == kn or q_th_compact == kn or q_nospace == kn.replace(" ", ""):
            add(v)

    en_mapped = q.translate(TH_TO_EN)
    th_mapped = q.translate(EN_TO_TH)
    add(en_mapped)
    add(th_mapped)

    for target in (q, q_th_compact, en_mapped, th_mapped):
        matches = difflib.get_close_matches(target, KNOWN_KEYWORDS, n=2, cutoff=0.72)
        for m in matches:
            add(m)
            if m in aliases:
                add(aliases[m])

    if allow_online and not candidates:
        tr = online_translate_fallback(q)
        if tr:
            add(tr)
            add(tr.replace(" ", ""))

    return candidates
