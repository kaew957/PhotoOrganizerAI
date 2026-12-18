#!/usr/bin/env python3
"""Sync key PhotoOrganizerAI source files and PROJECT_STATUS.md to Google Drive.

Converts code/config files to `.txt` so Gemini, NotebookLM / Gemini Notebook,
and other AI tools can read them directly from Google Drive.

Usage:
    python sync_to_gdrive.py
    python sync_to_gdrive.py --dest "G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Code"
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Ordered mapping of (source relative path, destination filename on Google Drive)
SYNC_FILE_MAP: List[Tuple[str, str]] = [
    ("PROJECT_STATUS.md", "PROJECT_STATUS.md"),
    ("core/blur_detector.py", "blur_detector.txt"),
    ("core/cache_manager.py", "cache_manager.txt"),
    ("core/set_grouper.py", "set_grouper.txt"),
    ("web_app.py", "web_app.txt"),
    ("main.py", "main.txt"),
    ("core/platform_utils.py", "platform_utils.txt"),
    ("update.json", "update.json.txt"),
    ("install.sh", "install.sh.txt"),
    ("install.ps1", "install.ps1.txt"),
]

DEFAULT_GDRIVE_CANDIDATES: Tuple[Path, ...] = (
    Path(r"G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code"),
    Path(r"G:\My Drive\PhotoOrganizerAI_Code"),
)


def resolve_gdrive_dest(explicit_dest: Optional[str] = None) -> Path:
    """Resolve the destination Google Drive folder path.

    Priority:
    1. Explicit `--dest` argument or `PHOTOAI_GDRIVE_DIR` environment variable
    2. First existing parent Google Drive root among Thai/English mount paths
    3. Default Thai Google Drive path (`G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Code`)
    """
    if explicit_dest:
        return Path(explicit_dest)
    env_dest = os.environ.get("PHOTOAI_GDRIVE_DIR", "").strip()
    if env_dest:
        return Path(env_dest)
    for candidate in DEFAULT_GDRIVE_CANDIDATES:
        if candidate.exists() or candidate.parent.exists():
            return candidate
    return DEFAULT_GDRIVE_CANDIDATES[0]


def sync_files(
    src_root: Optional[Path] = None,
    dest_dir: Optional[Path] = None,
) -> Dict[str, object]:
    """Copy and overwrite all mapped project files into `dest_dir`."""
    root = Path(src_root) if src_root is not None else Path(__file__).resolve().parent
    target_dir = Path(dest_dir) if dest_dir is not None else resolve_gdrive_dest()

    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)

    synced: List[Dict[str, object]] = []
    missing: List[str] = []

    for rel_src, dst_name in SYNC_FILE_MAP:
        src_path = root / rel_src
        if not src_path.is_file():
            missing.append(rel_src)
            continue
        dst_path = target_dir / dst_name
        shutil.copy2(src_path, dst_path)
        synced.append(
            {
                "src": rel_src,
                "dst": str(dst_path),
                "dst_name": dst_name,
                "size": dst_path.stat().st_size,
            }
        )

    return {
        "ok": len(missing) == 0,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "src_root": str(root),
        "dest_dir": str(target_dir),
        "synced_count": len(synced),
        "synced": synced,
        "missing": missing,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync PhotoOrganizerAI status and key source files (.txt) to Google Drive."
    )
    parser.add_argument(
        "--dest",
        default=None,
        help="Destination folder on Google Drive (defaults to G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Code or G:\\My Drive\\PhotoOrganizerAI_Code).",
    )
    args = parser.parse_args(argv)

    dest = resolve_gdrive_dest(args.dest)
    result = sync_files(dest_dir=dest)

    print(f"=== PhotoOrganizerAI -> Google Drive Sync ({result['timestamp']}) ===")
    print(f"Destination: {result['dest_dir']}")
    for item in result["synced"]:
        print(f"  [OK] {item['src']} -> {item['dst_name']} ({item['size']:,} bytes)")
    for rel_missing in result["missing"]:
        print(f"  [MISSING] {rel_missing}", file=sys.stderr)
    print(f"Synced {result['synced_count']}/{len(SYNC_FILE_MAP)} files.")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
