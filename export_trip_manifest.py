import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, "core")
from search_synonyms import expand_location_terms, detect_intent_sql_with_params


def export_manifest(
    location_query: str = "ฮ่องกง",
    intent_query: str = "",
    output_file: str = "trip_manifest.json",
    limit: int = 50,
    sort_by: str = "time",
):
    db_path = "cache.db"
    if not os.path.exists(db_path):
        print(f"ไม่พบฐานข้อมูล {db_path}")
        return

    terms = expand_location_terms(location_query)
    where_parts = []
    params = []

    if terms:
        loc_clauses = [
            "(lower(coalesce(location_name, '')) LIKE ? OR lower(file_path) LIKE ?)"
            for _ in terms
        ]
        where_parts.append(f"({' OR '.join(loc_clauses)})")
        for t in terms:
            like_t = f"%{t}%"
            params.extend([like_t, like_t])

    intent_sql, intent_params = (
        detect_intent_sql_with_params(intent_query) if intent_query else ([], [])
    )
    if intent_sql:
        where_parts.extend(intent_sql)
        params.extend(intent_params)

    where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
    order_sql = (
        "ORDER BY COALESCE(captured_at, file_path) ASC"
        if sort_by == "time"
        else "ORDER BY quality_score DESC"
    )

    sql = f"""
        SELECT file_path, location_name, captured_at, quality_score, blur_type, bokeh_score, is_landscape_scene
        FROM photo_cache
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    params.append(limit * 3)

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(sql, params).fetchall()
    con.close()

    selected = []
    skipped_missing = 0

    for r in rows:
        fp = r["file_path"] or ""
        if not fp or not os.path.exists(fp):
            skipped_missing += 1
            continue
        selected.append({
            "file_path": fp,
            "location_name": r["location_name"],
            "captured_at": r["captured_at"],
            "quality_score": r["quality_score"],
            "blur_type": r["blur_type"],
            "bokeh_score": r["bokeh_score"],
            "is_landscape_scene": bool(r["is_landscape_scene"]),
        })
        if len(selected) >= limit:
            break

    manifest = {
        "query": location_query,
        "intent": intent_query or None,
        "intent_sql": intent_sql,
        "sort_by": sort_by,
        "expanded_terms": terms,
        "total_exported": len(selected),
        "skipped_missing_files": skipped_missing,
        "photos": selected,
    }

    Path(output_file).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"ส่งออกสำเร็จ: {output_file}")
    print(f"จำนวนรูปที่ได้: {len(selected)} รูป (ข้ามไฟล์ที่หาไม่เจอ: {skipped_missing} ไฟล์)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export filtered trip photo manifest from cache.db")
    parser.add_argument("location", nargs="?", default="ฮ่องกง", help="ชื่อสถานที่หรือเมือง")
    parser.add_argument("--intent", default="", help="เงื่อนไข เช่น 'รูปวิว', 'หน้าชัดหลังเบลอ', 'คมชัด'")
    parser.add_argument("--limit", type=int, default=50, help="จำนวนรูปสูงสุดที่ต้องการส่งออก")
    parser.add_argument("--output", default="trip_manifest.json", help="ชื่อไฟล์ปลายทาง")
    parser.add_argument("--sort", choices=["time", "quality"], default="time", help="เรียงตามเวลาหรือคุณภาพ")
    args = parser.parse_args()

    export_manifest(
        location_query=args.location,
        intent_query=args.intent,
        output_file=args.output,
        limit=args.limit,
        sort_by=args.sort,
    )