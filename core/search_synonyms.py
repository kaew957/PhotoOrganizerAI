# core/search_synonyms.py
import re

LOCATION_SYNONYMS = {
    # ฮ่องกง
    "จิมซาจุ่ย": ["tsim sha tsui", "tsimshatsui", "yau tsim mong", "tst", "anita mui"],
    "tsim sha tsui": ["จิมซาจุ่ย", "tsimshatsui", "yau tsim mong", "tst", "anita mui"],
    "tsimshatsui": ["จิมซาจุ่ย", "tsim sha tsui", "yau tsim mong", "tst", "anita mui"],
    "วิคตอเรียพีค": ["victoria peak", "the peak", "central and western"],
    "victoria peak": ["วิคตอเรียพีค", "the peak", "central and western"],
    "เดอะพีค": ["victoria peak", "the peak"],
    "เซ็นทรัล": ["central", "hong kong"],
    "เซ็นทรัลเวิลด์": ["centralworld", "central world", "ctw"],
    "centralworld": ["เซ็นทรัลเวิลด์", "central world", "ctw"],
    "มงก๊ก": ["mong kok", "yau tsim mong"],
    "ฮ่องกง": ["hong kong", "hongkong", "ฮ่องกง", "kowloon", "yau tsim mong", "tsim sha tsui"],
    "hong kong": ["ฮ่องกง", "hongkong"],
    "hongkong": ["ฮ่องกง", "hong kong"],
    "เกาลูน": ["kowloon", "yau tsim mong", "tsim sha tsui"],

    # ไทย
    "โคราช": ["นครราชสีมา", "korat", "nakhon ratchasima"],
    "นครราชสีมา": ["โคราช", "korat", "nakhon ratchasima"],
    "korat": ["โคราช", "นครราชสีมา", "nakhon ratchasima"],
    "nakhon ratchasima": ["โคราช", "นครราชสีมา", "korat"],
    "บางปู": ["bangpoo", "bangpu", "bamgpoo", "bang poo", "bamg poo"],
    "bangpoo": ["บางปู", "bangpu", "bamgpoo", "bang poo", "bamg poo"],
    "bamgpoo": ["บางปู", "bangpoo", "bangpu", "bang poo", "bamg poo"],
    "bangpu": ["บางปู", "bangpoo", "bamgpoo", "bang poo", "bamg poo"],
    "สมุทรปราการ": ["samut prakan", "samutprakan"],
    "samut prakan": ["สมุทรปราการ", "samutprakan"],
    "samutprakan": ["สมุทรปราการ", "samut prakan"],

    # เวียดนาม
    "โฮจิมินห์": ["ho chi minh", "saigon", "ไซ่ง่อน", "โฮจิมินห์"],
    "ไซ่ง่อน": ["ho chi minh", "saigon", "โฮจิมินห์"],

    # มาเลเซีย
    "ปีนัง": ["penang", "george town", "จอร์จทาวน์", "ปีนัง"],
    "จอร์จทาวน์": ["george town", "penang", "จอร์จทาวน์"],

    # สิงคโปร์
    "สิงคโปร์": ["singapore", "สิงคโปร์"],
}

INTENT_SYNONYMS = {
    "blur": {
        "keywords": ["เบลอ", "มัว", "สั่น", "ไม่ชัด", "หลุดโฟกัส", "blur", "soft"],
        "sql": "blur_type IN ('motion_blur', 'back_focus', 'soft_blur')",
    },
    "sharp_bokeh": {
        "keywords": ["หน้าชัดหลังเบลอ", "โบเก้", "bokeh", "ละลายหลัง", "พอร์ตเทรต"],
        "sql": "(blur_type IN ('bokeh', 'portrait_dof') OR bokeh_score >= 0.5)",
    },
    "best_sharp": {
        "keywords": ["ชัด", "สวย", "คม", "คัดพิเศษ", "best pick", "sharp"],
        "sql": "blur_type = 'sharp'",
    },
    "landscape": {
        "keywords": ["วิว", "ภูเขา", "ทะเล", "ท้องฟ้า", "ธรรมชาติ", "landscape"],
        "sql": "is_landscape_scene = 1",
    },
    "smile_squint": {
        "keywords": ["ยิ้มตาหยี", "รูปยิ้มตาหยี", "รูปตาหยี", "ตาหยี", "รูปยิ้ม", "รอยยิ้ม", "ยิ้ม", "smile", "smiling", "squint"],
        "sql": "(COALESCE(is_smiling_squint, 0) = 1 OR COALESCE(smile_score, 0.0) >= 0.45 OR (faces_detected >= 1 AND COALESCE(eyes_closed, 0) = 0 AND (blur_type IS NULL OR blur_type IN ('sharp', 'bokeh', 'portrait_dof'))))",
    },
}

def expand_location_terms(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    q_th = re.sub(r"(?<=[\u0E00-\u0E7F])\s+(?=[\u0E00-\u0E7F])", "", q)
    terms = {q}
    if q_th != q:
        terms.add(q_th)
    for key, synonyms in LOCATION_SYNONYMS.items():
        if key in q or q in key or key in q_th or q_th in key:
            terms.add(key)
            for s in synonyms:
                terms.add(s.lower())
    return sorted(terms)

def detect_intent_sql(query: str) -> list[str]:
    q = (query or "").strip().lower()
    # เช็ก sharp_bokeh ก่อน เพราะคำว่า "หน้าชัดหลังเบลอ" มีทั้งคำว่า "ชัด" และ "เบลอ" ปนอยู่
    if any(kw in q for kw in INTENT_SYNONYMS["sharp_bokeh"]["keywords"]):
        return [INTENT_SYNONYMS["sharp_bokeh"]["sql"]]

    conditions = []
    for name, cfg in INTENT_SYNONYMS.items():
        if name == "sharp_bokeh":
            continue
        if any(kw in q for kw in cfg["keywords"]):
            conditions.append(cfg["sql"])
    return conditions