"""Interactive Local Folder Search Assistant for AI Secretary (v1.8.0.88).

Connects to `cache.db` (photo_cache) and local filesystem folders to support:
- Natural-language Thai & English photo/folder search (filename, date, location, person/face, blur/bokeh type, category, unmoved)
- Folder blur ranking ("แสดงโฟลเดอร์ที่มีรูปเบลอเยอะที่สุด")
- Multi-turn conversational follow-ups ("คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ Best_Trip")
- Quick interactive actions (open folder, compare preview, copy/move to new folder, return to source)
"""

from __future__ import annotations

import os
import re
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

    # 3. Create / Move to new folder intent (e.g. "สร้างโฟลเดอร์ชื่อ Best_Trip")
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


def _scan_local_folder_fallback(
    folder_hint: str,
    text_hint: str = "",
    date_from: str = "",
    date_to: str = "",
    extra_roots: Optional[list[Path]] = None,
    limit: int = 80,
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
        limit: int = 80,
    ) -> dict[str, Any]:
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
        items = [_row_to_search_item(r) for r in rows]

        # Local filesystem fallback when cache.db has no matches and user specified a folder/text query
        if not items and (parsed["folder_filter"] or parsed["text_query"] or parsed["location_filter"] or parsed["person_filter"]):
            extra_roots = [Path(active_input_dir)] if active_input_dir else []
            hint = parsed["location_filter"] or parsed["person_filter"] or parsed["text_query"]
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
                f"คลิกดูรูปหรือถามต่อได้เลย เช่น \"คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ Best_Trip\""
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
