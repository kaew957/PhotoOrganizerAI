import difflib
import json
import re
import time
import unicodedata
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
    "รูปยิ้ม": "smile",
    "ยิ้ม": "smile",
    "รอยยิ้ม": "smile",
    "รูปตาหยี": "smile squint",
    "ตาหยี": "smile squint",
    "รูปยิ้มตาหยี": "smile squint",
    "ยิ้มตาหยี": "smile squint",
}

ALIAS_GROUPS: list[list[str]] = [
    ["บางปู", "บาง ปู", "bangpoo", "bang poo", "bamgpoo", "bamg poo", "bangpu"],
    ["จิมซาจุ่ย", "จิม ซา จุ่ย", "tsim sha tsui", "tsimshatsui", "yau tsim mong", "tst", "anita mui"],
    ["ฮ่องกง", "ฮ่อง กง", "hong kong", "hongkong"],
    ["สมุทรปราการ", "สมุทร ปราการ", "samut prakan", "samutprakan"],
    ["โคราช", "นครราชสีมา", "นคร ราชสีมา", "korat", "nakhon ratchasima"],
    ["เซ็นทรัลเวิลด์", "เซ็นทรัล เวิลด์", "เซ็นทรัลเวิล์ด", "centralworld", "central world", "ctw"],
    ["จิมทอมป์สัน", "จิม ทอมป์สัน", "จิมทอมสัน", "จิม ทอมสัน", "jim thompson", "jim thompson farm"],
    ["รูปยิ้ม", "ยิ้ม", "รอยยิ้ม", "รูปตาหยี", "ตาหยี", "รูปยิ้มตาหยี", "ยิ้มตาหยี", "smile", "smiling", "squint"],
]

KNOWN_KEYWORDS = [
    "blur", "blurred", "blurry", "sharp", "best", "picks",
    "central", "centralworld", "bangpoo", "bangpu", "bamgpoo",
    "jim thompson", "jim", "thompson", "selfie", "portrait",
    "smile", "smiling", "squint", "รูปยิ้ม", "ยิ้มตาหยี", "ตาหยี",
    "golden hour", "sunset", "sunrise", "bokeh", "food",
    "บางปู", "สมุทรปราการ", "เซ็นทรัลเวิลด์", "จิมทอมป์สัน",
    "โคราช", "นครราชสีมา", "ฮ่องกง", "จิมซาจุ่ย",
]

TH_CHARS = "ๅ/-ภถุึคตจขชๆไำพะัีรนยบลฃฟหกดเ้่าสวงผปแอิืทมใฝ+๑๒๓๔ู฿๕๖๗๘๙๐\"ฎฑธํ๊ณฯญฐ,ฅฤฆฏโฌ็๋ษศซ.()ฉฮฺ์?ฒฬฦ"
EN_CHARS = "1234567890-=qwertyuiop[]\\asdfghjkl;'zxcvbnm,./!@#$%^&*()_+QWERTYUIOP{}|ASDFGHJKL:\"ZXCVBNM<>?"
TH_TO_EN = str.maketrans(TH_CHARS, EN_CHARS)
EN_TO_TH = str.maketrans(EN_CHARS, TH_CHARS)


_THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]")
_THAI_CONSONANT_RE = re.compile(r"[\u0E01-\u0E2E]")
_THAI_LEADING_MARK_RE = re.compile(r"(?:^|\s)[\u0E30-\u0E3A\u0E45-\u0E4E]")
_THAI_STACKED_VOWEL_RE = re.compile(r"[\u0E31\u0E34-\u0E3A]{2,}|[\u0E47-\u0E4E]{2,}")
_ASCII_WORD_RE = re.compile(r"^[a-zA-Z0-9\s\-_']+$")
_GIBBERISH_PUNCT_RE = re.compile(r"[\[\]{}|\\^~<>`@#$%*=+;:\"/]")


def has_thai(s: str) -> bool:
    return bool(_THAI_CHAR_RE.search(s or ""))


def is_pure_english_ascii(s: str) -> bool:
    txt = (s or "").strip()
    return bool(txt) and not has_thai(txt) and bool(re.search(r"[a-zA-Z]", txt)) and not bool(_GIBBERISH_PUNCT_RE.search(txt))


def is_valid_thai_text(s: str) -> bool:
    """Return True only when Thai text has consonants and no orphaned/floating vowels or tone marks."""
    txt = (s or "").strip()
    if not txt or not _THAI_CONSONANT_RE.search(txt):
        return False
    if _THAI_LEADING_MARK_RE.search(txt):
        return False
    if _THAI_STACKED_VOWEL_RE.search(txt):
        return False
    if re.search(r"[a-zA-Z]", txt) or _GIBBERISH_PUNCT_RE.search(txt):
        return False
    # Every combining vowel/tone mark must follow a Thai character (consonant or vowel)
    for i, ch in enumerate(txt):
        if "\u0E31" <= ch <= "\u0E3A" or "\u0E47" <= ch <= "\u0E4E":
            if i == 0 or not ("\u0E01" <= txt[i - 1] <= "\u0E3A"):
                return False
    return True


def is_valid_english_text(s: str) -> bool:
    """Return True only for clean English/ASCII query text without Thai or keyboard gibberish."""
    txt = (s or "").strip()
    if not txt or has_thai(txt) or _GIBBERISH_PUNCT_RE.search(txt):
        return False
    if not _ASCII_WORD_RE.match(txt):
        return False
    letters = re.findall(r"[a-zA-Z]", txt)
    return len(letters) >= 2


def compact_thai_spaces(s: str) -> str:
    """Remove whitespace between adjacent Thai characters without altering Thai-English or multi-term spaces."""
    return re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", s or "")


_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_SPECIAL_SEP_RE = re.compile(r"[-_/.,!?;:\"'()\[\]{}]+")


def _norm(s: str) -> str:
    txt = unicodedata.normalize("NFC", s or "")
    txt = _ZERO_WIDTH_RE.sub("", txt)
    txt = _SPECIAL_SEP_RE.sub(" ", txt)
    return re.sub(r"\s+", " ", txt).strip().lower()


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
    if "mymemory warning" in res_q or "invalid language" in res_q:
        return
    if has_thai(res_q):
        if not is_valid_thai_text(res_q):
            return
    elif not is_valid_english_text(res_q):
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


def online_translate_fallback(raw_query: str, timeout: float = 6.0, retries: int = 1) -> str:
    q = _norm(raw_query)
    if not q or len(q) > 60:
        return ""
    if has_thai(q):
        langpair = "th|en"
    elif is_pure_english_ascii(q):
        langpair = "en|th"
    else:
        return ""
    url = (
        "https://api.mymemory.translated.net/get?q="
        + urllib.parse.quote(q)
        + "&langpair="
        + langpair
    )
    req = urllib.request.Request(url, headers={"User-Agent": "PhotoOrganizerAI/1.0"})
    attempts = max(1, int(retries) + 1)
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                translated = _norm(data.get("responseData", {}).get("translatedText", ""))
                if not translated or translated == q:
                    return ""
                if any(err in translated for err in ("mymemory warning", "invalid language", "please select")):
                    return ""
                if langpair == "th|en" and is_valid_english_text(translated):
                    return translated
                if langpair == "en|th" and is_valid_thai_text(translated):
                    return translated
                return ""
        except Exception:
            if attempt + 1 < attempts:
                time.sleep(0.2)
    return ""


def generate_candidate_queries(raw_query: str, allow_online: bool = True) -> list[str]:
    raw_preserved = re.sub(r"\s+", " ", (raw_query or "").strip())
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

    fuzzy_targets = [q, q_th_compact]
    if has_thai(raw_preserved):
        en_mapped = _norm(raw_preserved.translate(TH_TO_EN))
        if is_valid_english_text(en_mapped) and (re.search(r"[aeiouy]", en_mapped) or en_mapped in KNOWN_KEYWORDS):
            add(en_mapped)
            fuzzy_targets.append(en_mapped)
    elif not has_thai(raw_preserved) and bool(re.search(r"[a-zA-Z]", raw_preserved)):
        th_mapped = _norm(raw_preserved.translate(EN_TO_TH))
        if is_valid_thai_text(th_mapped):
            add(th_mapped)
            fuzzy_targets.append(th_mapped)

    for target in fuzzy_targets:
        matches = difflib.get_close_matches(target, KNOWN_KEYWORDS, n=2, cutoff=0.72)
        for m in matches:
            add(m)
            if m in aliases:
                add(aliases[m])

    if allow_online and not candidates:
        tr = online_translate_fallback(q)
        if tr:
            add(tr)
            if is_valid_english_text(tr):
                add(tr.replace(" ", ""))

    return candidates
