# core/search_synonyms.py

LOCATION_SYNONYMS = {
    # ฮ่องกง
    "จิมซาจุ่ย": ["tsim sha tsui", "yau tsim mong", "tst", "anita mui"],
    "tsim sha tsui": ["จิมซาจุ่ย", "yau tsim mong", "tst"],
    "วิคตอเรียพีค": ["victoria peak", "the peak", "central and western"],
    "victoria peak": ["วิคตอเรียพีค", "the peak", "central and western"],
    "เดอะพีค": ["victoria peak", "the peak"],
    "เซ็นทรัล": ["central", "hong kong"],
    "มงก๊ก": ["mong kok", "yau tsim mong"],
    "ฮ่องกง": ["hong kong", "ฮ่องกง", "kowloon", "yau tsim mong", "tsim sha tsui"],
    "เกาลูน": ["kowloon", "yau tsim mong", "tsim sha tsui"],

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
        "sql": "blur_type IN ('motion_blur', 'out_of_focus', 'soft_blur')",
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
}

def expand_location_terms(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    terms = {q}
    for key, synonyms in LOCATION_SYNONYMS.items():
        if key in q or q in key:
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