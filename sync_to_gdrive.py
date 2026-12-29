#!/usr/bin/env python3
"""Sync key PhotoOrganizerAI source files and PROJECT_STATUS.md to Google Drive.

Converts code/config files to `.txt` so Gemini, NotebookLM / Gemini Notebook,
and other AI tools can read them directly from Google Drive.

Large files (`web_app.py`, >600 KB) are automatically split into 3 clean,
line-aligned parts (`web_app_part1.txt`, `web_app_part2.txt`, `web_app_part3.txt`)
under ~320 KB each so Google Drive / AI readers never truncate middle or tail code.

Usage:
    python sync_to_gdrive.py
    python sync_to_gdrive.py --dest "G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Code"
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Ordered mapping of single-file (source relative path, destination filename on Google Drive)
SYNC_FILE_MAP: List[Tuple[str, str]] = [
    ("PROJECT_STATUS.md", "PROJECT_STATUS.md"),
    ("config.py", "config.txt"),
    ("version_info.txt", "version_info.txt"),
    ("core/blur_detector.py", "blur_detector.txt"),
    ("core/cache_manager.py", "cache_manager.txt"),
    ("core/cache_prewarmer.py", "cache_prewarmer.txt"),
    ("core/pipeline.py", "pipeline.txt"),
    ("core/scanner.py", "scanner.txt"),
    ("core/set_grouper.py", "set_grouper.txt"),
    ("core/smart_organizer.py", "smart_organizer.txt"),
    ("core/face_embedder.py", "face_embedder.txt"),
    ("core/secretary_search.py", "secretary_search.txt"),
    ("core/search_synonyms.py", "search_synonyms.txt"),
    ("core/places_data.json", "places_data.json.txt"),
    ("smart_search_helper.py", "smart_search_helper.txt"),
    ("bg_learner.py", "bg_learner.txt"),
    ("export_trip_manifest.py", "export_trip_manifest.txt"),
    ("desktop_launcher.py", "desktop_launcher.txt"),
    ("main.py", "main.txt"),
    ("core/platform_utils.py", "platform_utils.txt"),
    ("update.json", "update.json.txt"),
    ("install.sh", "install.sh.txt"),
    ("install.ps1", "install.ps1.txt"),
    ("tests/test_v1_8_1_01_fixes_and_release.py", "test_v1_8_1_01_fixes_and_release.txt"),
    ("tests/test_v1_8_1_02_poi_search_voice.py", "test_v1_8_1_02_poi_search_voice.txt"),
    ("android-app/src/com/kaew957/photoorganizerai/CachePrewarmer.java", "CachePrewarmer.java.txt"),
    ("android-app/src/com/kaew957/photoorganizerai/MainActivity.java", "MainActivity.java.txt"),
    ("android-app/src/com/kaew957/photoorganizerai/PhotoEngine.java", "PhotoEngine.java.txt"),
    ("android-app/src/com/kaew957/photoorganizerai/ScanService.java", "ScanService.java.txt"),
    ("android-app/src/com/kaew957/photoorganizerai/CacheDb.java", "CacheDb.java.txt"),
    ("android-app/res/values/styles.xml", "styles.xml.txt"),
    ("android-app/AndroidManifest.xml", "AndroidManifest.xml.txt"),
]

# Large multi-part source files: (source relative path, destination part filenames)
SPLIT_SYNC_FILES: List[Tuple[str, Tuple[str, ...]]] = [
    (
        "web_app.py",
        (
            "web_app_part1.txt",
            "web_app_part2.txt",
            "web_app_part3.txt",
        ),
    ),
]

# Legacy oversized single-file dumps removed on sync so Drive readers don't open truncated files
LEGACY_OBSOLETE_DEST_FILES: Tuple[str, ...] = ("web_app.txt",)

DEFAULT_GDRIVE_CANDIDATES: Tuple[Path, ...] = (
    Path(r"G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code"),
    Path(r"G:\My Drive\PhotoOrganizerAI_Code"),
)

DEFAULT_AUDIT_SHARE_CANDIDATES: Tuple[Path, ...] = (
    Path(r"G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Audit_Share"),
    Path(r"G:\My Drive\PhotoOrganizerAI_Audit_Share"),
)

AUDIT_SHARE_MAX_BYTES: int = 600 * 1024  # 614,400 bytes

# Strictly allowlisted source -> .txt destination mapping for the AI audit share folder
AUDIT_SHARE_FILE_MAP: List[Tuple[str, str]] = [
    ("PROJECT_STATUS.md", "PROJECT_STATUS.txt"),
    ("requirements.txt", "requirements.txt"),
    ("requirements_win32.txt", "requirements_win32.txt"),
    ("PhotoOrganizerAI_32bit.spec", "PhotoOrganizerAI_32bit.spec.txt"),
    ("desktop_launcher.py", "desktop_launcher.py.txt"),
]

# Strictly allowlisted files for the external AI audit share folder
AUDIT_SHARE_ALLOWED_FILES: Tuple[str, ...] = (
    "audit_bundle.txt",
    *(dst for _, dst in AUDIT_SHARE_FILE_MAP),
)

_SECRET_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    # Private key blocks
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |)PRIVATE KEY-----[\s\S]*?-----END [^\n]+-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Google / Gemini API keys
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_GOOGLE_API_KEY]"),
    # GitHub tokens
    (
        re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,})\b"),
        "[REDACTED_GITHUB_TOKEN]",
    ),
    # OpenAI / Anthropic / Stripe-style sk- keys
    (re.compile(r"\bsk-(?:proj-|ant-)?[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    # AWS Access Key ID
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    # Slack tokens
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    # Bearer tokens
    (
        re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-_.+/=]{16,})"),
        r"\1[REDACTED_TOKEN]",
    ),
    # Key-value secret assignments (api_key, token, password, secret, etc.)
    (
        re.compile(
            r"(?i)\b((?:api_?key|secret_?key|access_?token|auth_?token|client_?secret|password|passwd|pwd)\s*[:=]\s*[\"']?)([A-Za-z0-9\-_.+/=]{8,})([\"']?)"
        ),
        r"\1[REDACTED]\3",
    ),
)


def redact_secrets(text: str) -> Tuple[str, int]:
    """Scan text and redact API keys, tokens, passwords, and private keys."""
    redacted = text
    total_hits = 0
    for pattern, replacement in _SECRET_PATTERNS:
        redacted, count = pattern.subn(replacement, redacted)
        total_hits += count
    return redacted, total_hits


_SHA256_HEX_LINE_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")


def strip_sha256_hash_lines(text: str) -> Tuple[str, int]:
    """Remove lines containing 64-hex SHA-256 digests so AI safety filters don't block the text."""
    kept: List[str] = []
    removed = 0
    for line in text.splitlines(keepends=True):
        if _SHA256_HEX_LINE_RE.search(line):
            removed += 1
            continue
        kept.append(line)
    return "".join(kept), removed


def split_text_to_max_bytes(
    text: str,
    dst_name: str,
    max_bytes: int = AUDIT_SHARE_MAX_BYTES,
) -> List[Tuple[str, str]]:
    """Split `text` along line boundaries so every part is <= `max_bytes` UTF-8 bytes."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [(dst_name, text)]

    stem = dst_name[:-4] if dst_name.endswith(".txt") else dst_name
    lines = text.splitlines(keepends=True)
    header_reserve = 128
    chunk_budget = max(1024, max_bytes - header_reserve)

    raw_chunks: List[Tuple[List[str], int, int]] = []
    cur_lines: List[str] = []
    cur_bytes = 0
    start_ln = 1

    for idx, line in enumerate(lines, start=1):
        line_bytes = len(line.encode("utf-8"))
        if cur_lines and cur_bytes + line_bytes > chunk_budget:
            raw_chunks.append((cur_lines, start_ln, idx - 1))
            cur_lines = [line]
            cur_bytes = line_bytes
            start_ln = idx
        else:
            cur_lines.append(line)
            cur_bytes += line_bytes

    if cur_lines:
        raw_chunks.append((cur_lines, start_ln, len(lines)))

    total_parts = len(raw_chunks)
    parts: List[Tuple[str, str]] = []
    for part_idx, (chunk_lines, s_ln, e_ln) in enumerate(raw_chunks, start=1):
        part_name = f"{stem}_part{part_idx}.txt"
        header = f"# === {dst_name} (Part {part_idx}/{total_parts}: lines {s_ln}-{e_ln}) ===\n"
        parts.append((part_name, header + "".join(chunk_lines)))
    return parts


def _run_git_cmd(root: Path, args: List[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def build_audit_bundle(src_root: Path, max_diff_bytes: int = 200_000) -> str:
    """Build a single UTF-8 audit_bundle.txt combining PROJECT_STATUS.md and latest git diff."""
    ts = datetime.now().isoformat(timespec="seconds")
    status_path = src_root / "PROJECT_STATUS.md"
    status_text = (
        status_path.read_text(encoding="utf-8")
        if status_path.is_file()
        else "(PROJECT_STATUS.md not found)"
    )

    git_status = _run_git_cmd(src_root, ["status", "--short"]) or "(clean or unavailable)"
    diff_stat = _run_git_cmd(src_root, ["diff", "--stat", "HEAD"])
    diff_body = _run_git_cmd(src_root, ["diff", "HEAD"])
    diff_label = "git diff HEAD"
    if not diff_body:
        diff_stat = _run_git_cmd(src_root, ["diff", "--stat", "HEAD~1", "HEAD"])
        diff_body = _run_git_cmd(src_root, ["diff", "HEAD~1", "HEAD"])
        diff_label = "git diff HEAD~1 HEAD"

    if not diff_body:
        diff_body = "(no git diff available)"
    else:
        diff_bytes = diff_body.encode("utf-8")
        if len(diff_bytes) > max_diff_bytes:
            diff_body = (
                diff_bytes[:max_diff_bytes].decode("utf-8", errors="ignore")
                + f"\n\n... [TRUNCATED after {max_diff_bytes:,} bytes] ..."
            )

    raw_bundle = "\n".join(
        [
            f"# PhotoOrganizerAI Audit Bundle ({ts})",
            "",
            "## 1. PROJECT_STATUS.md",
            status_text,
            "",
            "## 2. Git Working Tree Status",
            git_status,
            "",
            f"## 3. Diff Summary ({diff_label})",
            diff_stat or "(none)",
            "",
            f"## 4. Diff Details ({diff_label})",
            diff_body,
            "",
        ]
    )
    safe_bundle, redaction_count = redact_secrets(raw_bundle)
    if redaction_count > 0:
        safe_bundle = (
            f"<!-- Security scan: {redaction_count} potential secret(s) redacted -->\n"
            + safe_bundle
        )
    return safe_bundle


def resolve_gdrive_dest(explicit_dest: Optional[str] = None) -> Path:
    """Resolve the destination Google Drive folder path."""
    if explicit_dest:
        return Path(explicit_dest)
    env_dest = os.environ.get("PHOTOAI_GDRIVE_DIR", "").strip()
    if env_dest:
        return Path(env_dest)
    for candidate in DEFAULT_GDRIVE_CANDIDATES:
        if candidate.exists() or candidate.parent.exists():
            return candidate
    return DEFAULT_GDRIVE_CANDIDATES[0]


def resolve_audit_share_dest(explicit_dest: Optional[str] = None) -> Path:
    """Resolve the destination Google Drive folder for AI audit sharing."""
    if explicit_dest:
        return Path(explicit_dest)
    env_dest = os.environ.get("PHOTOAI_AUDIT_SHARE_DIR", "").strip()
    if env_dest:
        return Path(env_dest)
    for candidate in DEFAULT_AUDIT_SHARE_CANDIDATES:
        if candidate.exists() or candidate.parent.exists():
            return candidate
    return DEFAULT_AUDIT_SHARE_CANDIDATES[0]


def _collect_auditable_files(src_root: Path) -> List[Path]:
    """Collect sorted auditable text/source/config files in src_root (excluding binaries, caches, and Audit_Share)."""
    skip_dirs = {
        ".git", ".pytest_cache", "__pycache__", "venv", ".venv", "build", "dist",
        "_app_profile", "_Trash_30Days", "Audit_Share", "models", "external_imports",
    }
    text_exts = {
        ".py", ".java", ".xml", ".json", ".md", ".txt", ".sh", ".ps1", ".bat",
        ".yml", ".yaml", ".spec", ".html", ".css", ".js", ".command", ".manifest",
    }
    out: List[Path] = []
    for dirpath, dnames, fnames in os.walk(src_root):
        dnames[:] = sorted(d for d in dnames if d not in skip_dirs and not d.startswith("dist_"))
        for fn in sorted(fnames):
            if fn.endswith(".pyc") or fn in ("cache.db", "GEMINI.md"):
                continue
            p = Path(dirpath) / fn
            if p.suffix.lower() in text_exts or fn in (".gitignore", ".gitattributes"):
                out.append(p)
    return out


def refresh_full_audit_parts(src_root: Path) -> List[Path]:
    """Regenerate Audit_Share/audit_full_part*.txt (<= 600 KB) and Audit_Share/audit_index.txt."""
    audit_local = src_root / "Audit_Share"
    audit_local.mkdir(parents=True, exist_ok=True)
    for old in list(audit_local.iterdir()):
        if old.is_file() and (old.name.startswith("audit_full_part") or old.name == "audit_index.txt"):
            try:
                old.unlink()
            except OSError:
                pass

    files = _collect_auditable_files(src_root)
    max_part = AUDIT_SHARE_MAX_BYTES - 2048
    parts_meta: List[Tuple[str, List[str]]] = []
    cur_buf: List[str] = []
    cur_bytes = 0
    cur_files: List[str] = []
    part_idx = 1

    def _flush_part() -> None:
        nonlocal cur_buf, cur_bytes, cur_files, part_idx
        if not cur_buf:
            return
        pname = f"audit_full_part{part_idx:02d}.txt"
        (audit_local / pname).write_text("".join(cur_buf), encoding="utf-8", newline="\n")
        parts_meta.append((pname, list(cur_files)))
        part_idx += 1
        cur_buf = []
        cur_bytes = 0
        cur_files = []

    for fpath in files:
        rel = fpath.relative_to(src_root).as_posix()
        try:
            raw_txt = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        redacted_txt, _ = redact_secrets(raw_txt)
        safe_txt, _ = strip_sha256_hash_lines(redacted_txt)
        block = f"\n===== FILE: {rel} =====\n{safe_txt}\n"
        block_bytes = len(block.encode("utf-8"))
        if block_bytes > max_part:
            _flush_part()
            for sub_name, sub_txt in split_text_to_max_bytes(block, f"audit_full_part{part_idx:02d}.txt", max_bytes=max_part):
                pname = f"audit_full_part{part_idx:02d}.txt"
                (audit_local / pname).write_text(sub_txt, encoding="utf-8", newline="\n")
                parts_meta.append((pname, [f"{rel} ({sub_name})"]))
                part_idx += 1
            continue
        if cur_bytes + block_bytes > max_part and cur_buf:
            _flush_part()
        cur_buf.append(block)
        cur_bytes += block_bytes
        cur_files.append(rel)

    _flush_part()

    ver_str = ""
    try:
        import config as _cfg
        ver_str = f"v{_cfg.APP_VERSION_NAME} (versionCode {_cfg.APP_VERSION_CODE})"
    except Exception:
        pass

    idx_lines = [
        f"=== PhotoOrganizerAI Full Code Audit Index ({ver_str}) ===",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Total auditable source/config files in repo: {len(files)}",
        f"Total bundle part files: {len(parts_meta)}",
        f"Max size per part: 600 KB ({AUDIT_SHARE_MAX_BYTES:,} bytes)",
        "",
    ]
    created: List[Path] = []
    for pname, flist in parts_meta:
        pfile = audit_local / pname
        created.append(pfile)
        sz = pfile.stat().st_size
        idx_lines.append(f"--- {pname} ({sz / 1024:.1f} KB / {sz:,} bytes) ---")
        for rel in flist:
            idx_lines.append(f"  - {rel}")
        idx_lines.append("")

    idx_path = audit_local / "audit_index.txt"
    idx_path.write_text("\n".join(idx_lines), encoding="utf-8", newline="\n")
    created.append(idx_path)
    return created


def sync_audit_share(
    src_root: Path,
    audit_dir: Path,
    audit_content: Optional[str] = None,
) -> Dict[str, object]:
    """Copy strictly allowlisted safe `.txt` files (<= 600 KB each) to `audit_dir`."""
    if not audit_dir.exists():
        audit_dir.mkdir(parents=True, exist_ok=True)

    # Remove stale .txt / .md files before writing fresh snapshot
    for existing in list(audit_dir.iterdir()):
        if existing.is_file() and existing.suffix.lower() in (".txt", ".md"):
            try:
                existing.unlink()
            except OSError:
                pass

    synced: List[Dict[str, object]] = []
    missing: List[str] = []

    raw_bundle = audit_content if audit_content is not None else build_audit_bundle(src_root)
    safe_bundle, _ = strip_sha256_hash_lines(raw_bundle)
    for part_name, part_text in split_text_to_max_bytes(safe_bundle, "audit_bundle.txt"):
        part_path = audit_dir / part_name
        with part_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(part_text)
        synced.append(
            {
                "src": "PROJECT_STATUS.md + git diff (redacted, no SHA-256)",
                "dst": str(part_path),
                "dst_name": part_name,
                "size": part_path.stat().st_size,
            }
        )

    for rel_src, dst_name in AUDIT_SHARE_FILE_MAP:
        src_path = src_root / rel_src
        if not src_path.is_file():
            if rel_src == "PROJECT_STATUS.md":
                missing.append(rel_src)
            continue
        content = src_path.read_text(encoding="utf-8", errors="replace")
        if rel_src == "PROJECT_STATUS.md":
            content, _ = strip_sha256_hash_lines(content)
        for part_name, part_text in split_text_to_max_bytes(content, dst_name):
            part_path = audit_dir / part_name
            with part_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(part_text)
            synced.append(
                {
                    "src": rel_src,
                    "dst": str(part_path),
                    "dst_name": part_name,
                    "size": part_path.stat().st_size,
                }
            )

    if (src_root / "config.py").is_file():
        for local_part in refresh_full_audit_parts(src_root):
            dst_part = audit_dir / local_part.name
            shutil.copy2(local_part, dst_part)
            synced.append(
                {
                    "src": f"Audit_Share/{local_part.name}",
                    "dst": str(dst_part),
                    "dst_name": local_part.name,
                    "size": dst_part.stat().st_size,
                }
            )

    return {
        "ok": len(missing) == 0,
        "dest_dir": str(audit_dir),
        "synced_count": len(synced),
        "synced": synced,
        "missing": missing,
    }


def _is_clean_split_boundary(line: str) -> bool:
    stripped = line.strip()
    if stripped in ("<body>", "<script>", "</script>", ""):
        return True
    return line.startswith(
        (
            "def ",
            "class ",
            "function ",
            "async function ",
            "// ===",
            "// ---",
            "# ===",
            "# ---",
        )
    )


def split_source_into_parts(
    src_path: Path, part_names: Tuple[str, ...]
) -> List[Tuple[str, str, int, int, int]]:
    """Split `src_path` into `len(part_names)` line-preserving UTF-8 text parts.

    Returns a list of `(part_filename, text_with_header, start_line_1based, end_line_1based, total_lines)`.
    """
    raw_text = src_path.read_text(encoding="utf-8")
    lines = raw_text.splitlines(keepends=True)
    total_lines = len(lines)
    num_parts = len(part_names)
    if num_parts <= 1 or total_lines == 0:
        header = f"# === {src_path.name} (Part 1/1: lines 1-{total_lines} of {total_lines}) ===\n"
        return [(part_names[0], header + raw_text, 1, total_lines, total_lines)]

    line_bytes = [len(line.encode("utf-8")) for line in lines]
    total_bytes = sum(line_bytes)

    cut_indices: List[int] = [0]
    acc = 0
    next_part = 1
    target = (total_bytes * next_part) // num_parts

    for idx, b_len in enumerate(line_bytes):
        if next_part >= num_parts:
            break
        if acc >= target and idx > cut_indices[-1]:
            # Look ahead up to 120 lines for a clean top-level boundary
            chosen = idx
            lookahead_limit = min(total_lines - (num_parts - next_part), idx + 120)
            for cand in range(idx, lookahead_limit):
                if _is_clean_split_boundary(lines[cand]):
                    chosen = cand
                    break
            cut_indices.append(chosen)
            next_part += 1
            target = (total_bytes * next_part) // num_parts
        acc += b_len

    while len(cut_indices) < num_parts:
        fallback = min(total_lines, cut_indices[-1] + max(1, total_lines // num_parts))
        cut_indices.append(fallback)
    cut_indices.append(total_lines)

    out: List[Tuple[str, str, int, int, int]] = []
    for p_idx in range(num_parts):
        s_idx = cut_indices[p_idx]
        e_idx = cut_indices[p_idx + 1]
        start_ln = s_idx + 1
        end_ln = max(start_ln, e_idx)
        header = (
            f"# === {src_path.name} (Part {p_idx + 1}/{num_parts}: "
            f"lines {start_ln}-{end_ln} of {total_lines}) ===\n"
        )
        chunk = "".join(lines[s_idx:e_idx])
        out.append((part_names[p_idx], header + chunk, start_ln, end_ln, total_lines))
    return out


def sync_files(
    src_root: Optional[Path] = None,
    dest_dir: Optional[Path] = None,
    audit_dest_dir: Optional[Path] = None,
) -> Dict[str, object]:
    """Copy and overwrite all mapped project files (plus split web_app parts) into `dest_dir`."""
    root = Path(src_root) if src_root is not None else Path(__file__).resolve().parent
    target_dir = Path(dest_dir) if dest_dir is not None else resolve_gdrive_dest()

    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)

    for obsolete_name in LEGACY_OBSOLETE_DEST_FILES:
        obsolete_path = target_dir / obsolete_name
        if obsolete_path.is_file():
            try:
                obsolete_path.unlink()
            except OSError:
                pass

    synced: List[Dict[str, object]] = []
    missing: List[str] = []

    for rel_src, dst_name in SYNC_FILE_MAP:
        src_path = root / rel_src
        if not src_path.is_file():
            missing.append(rel_src)
            continue
        max_bytes = 580 * 1024
        src_size = src_path.stat().st_size
        if src_size > max_bytes and dst_name.endswith(".txt"):
            stem = dst_name[:-4]
            num_parts = max(2, (src_size + max_bytes - 1) // max_bytes)
            part_names = tuple(f"{stem}_part{i + 1}.txt" for i in range(num_parts))
            for p_dst, part_content, s_ln, e_ln, tot_ln in split_source_into_parts(
                src_path, part_names
            ):
                dst_path = target_dir / p_dst
                with dst_path.open("w", encoding="utf-8", newline="\n") as fh:
                    fh.write(part_content)
                synced.append(
                    {
                        "src": f"{rel_src} (lines {s_ln}-{e_ln}/{tot_ln})",
                        "dst": str(dst_path),
                        "dst_name": p_dst,
                        "size": dst_path.stat().st_size,
                    }
                )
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

    for rel_src, part_names in SPLIT_SYNC_FILES:
        src_path = root / rel_src
        if not src_path.is_file():
            missing.append(rel_src)
            continue
        for dst_name, part_content, s_ln, e_ln, tot_ln in split_source_into_parts(
            src_path, part_names
        ):
            dst_path = target_dir / dst_name
            with dst_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(part_content)
            synced.append(
                {
                    "src": f"{rel_src} (lines {s_ln}-{e_ln}/{tot_ln})",
                    "dst": str(dst_path),
                    "dst_name": dst_name,
                    "size": dst_path.stat().st_size,
                }
            )

    audit_content = build_audit_bundle(root)
    audit_path = target_dir / "audit_bundle.txt"
    with audit_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(audit_content)
    synced.append(
        {
            "src": "PROJECT_STATUS.md + git diff",
            "dst": str(audit_path),
            "dst_name": "audit_bundle.txt",
            "size": audit_path.stat().st_size,
        }
    )

    audit_share_result: Optional[Dict[str, object]] = None
    if audit_dest_dir is not None or dest_dir is None:
        audit_target = (
            Path(audit_dest_dir)
            if audit_dest_dir is not None
            else resolve_audit_share_dest()
        )
        audit_share_result = sync_audit_share(
            root, audit_target, audit_content=audit_content
        )

    audit_ok = True if audit_share_result is None else bool(audit_share_result["ok"])
    return {
        "ok": len(missing) == 0 and audit_ok,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "src_root": str(root),
        "dest_dir": str(target_dir),
        "synced_count": len(synced),
        "synced": synced,
        "missing": missing,
        "audit_share": audit_share_result,
    }


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(
        description="Sync PhotoOrganizerAI status and key source files (.txt) to Google Drive."
    )
    parser.add_argument(
        "--dest",
        default=None,
        help="Destination folder on Google Drive (defaults to G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Code or G:\\My Drive\\PhotoOrganizerAI_Code).",
    )
    parser.add_argument(
        "--audit-dest",
        default=None,
        help="Destination folder for AI audit sharing (defaults to G:\\ไดรฟ์ของฉัน\\PhotoOrganizerAI_Audit_Share or G:\\My Drive\\PhotoOrganizerAI_Audit_Share).",
    )
    args = parser.parse_args(argv)

    dest = resolve_gdrive_dest(args.dest)
    audit_dest = resolve_audit_share_dest(args.audit_dest)
    result = sync_files(dest_dir=dest, audit_dest_dir=audit_dest)

    expected_total = len(SYNC_FILE_MAP) + sum(len(p) for _, p in SPLIT_SYNC_FILES) + 1
    print(f"=== PhotoOrganizerAI -> Google Drive Sync ({result['timestamp']}) ===")
    print(f"Destination: {result['dest_dir']}")
    for item in result["synced"]:
        print(f"  [OK] {item['src']} -> {item['dst_name']} ({item['size']:,} bytes)")
    for rel_missing in result["missing"]:
        print(f"  [MISSING] {rel_missing}", file=sys.stderr)
    print(f"Synced {result['synced_count']}/{expected_total} files.")

    audit_res = result.get("audit_share")
    if isinstance(audit_res, dict):
        print(f"\n=== Audit Share Sync ===")
        print(f"Audit Share Destination: {audit_res['dest_dir']}")
        for item in audit_res["synced"]:
            print(f"  [OK] {item['src']} -> {item['dst_name']} ({item['size']:,} bytes)")
        for rel_missing in audit_res["missing"]:
            print(f"  [MISSING] {rel_missing}", file=sys.stderr)
        print(
            f"Audit Share synced {audit_res['synced_count']} file(s)."
        )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
