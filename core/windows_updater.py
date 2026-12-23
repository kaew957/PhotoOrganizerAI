"""Windows external self-updater helper for PhotoOrganizerAI.

Runs an external PowerShell script in %TEMP% that waits for the running
PhotoOrganizerAI.exe process to exit completely, extracts the downloaded
onedir .zip (unwrapping any single top-level folder so files never nest),
copies updated files over the app directory while strictly preserving
cache.db* and _app_profile, logs to %TEMP%\\photoorganizer_update.log,
and relaunches the updated executable.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

PROTECTED_TOP_NAMES = (
    "cache.db",
    "cache.db-wal",
    "cache.db-shm",
    "_app_profile",
    "_trash_30days",
    "models",
    "rclone",
    "rclone.conf",
    "google_oauth.json",
    "launcher_error.log",
)


def is_protected_update_relpath(rel_path: str) -> bool:
    """Return True if a relative archive path must never be overwritten or deleted."""
    norm = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    top = parts[0].lower()
    if top in PROTECTED_TOP_NAMES:
        return True
    lower = norm.lower()
    if lower.endswith((".db", ".db-wal", ".db-shm")):
        return True
    return False


def unwrap_zip_root_dir(extract_dir: Path) -> Path:
    """Return the effective root folder inside an extracted archive.

    If `extract_dir` contains a single subdirectory (e.g. `PhotoOrganizerAI/`),
    return that subdirectory so copying does not create nested folders.
    """
    try:
        items = list(extract_dir.iterdir())
    except OSError:
        return extract_dir
    if len(items) == 1 and items[0].is_dir():
        return items[0]
    return extract_dir


def _ps_quote(value: str) -> str:
    """Escape a string for single-quoted PowerShell literal."""
    return "'" + str(value or "").replace("'", "''") + "'"


def build_windows_updater_script(
    zip_path: Path,
    app_dir: Path,
    exe_path: Path,
    target_pid: int,
    release_url: str,
    log_path: Optional[Path] = None,
    timeout_seconds: int = 30,
) -> str:
    """Generate the PowerShell self-update script content."""
    resolved_log = log_path or (Path(tempfile.gettempdir()) / "photoorganizer_update.log")
    protected_ps = ", ".join(_ps_quote(name) for name in PROTECTED_TOP_NAMES)

    return f"""$ErrorActionPreference = "Stop"
$LogPath = {_ps_quote(str(resolved_log))}
$ZipPath = {_ps_quote(str(zip_path))}
$AppDir = {_ps_quote(str(app_dir))}
$ExePath = {_ps_quote(str(exe_path))}
$ReleaseUrl = {_ps_quote(str(release_url))}
$TargetPid = {int(target_pid)}
$TimeoutSec = {max(5, int(timeout_seconds))}
$ProtectedTop = @({protected_ps})

function Write-UpdateLog([string]$Msg) {{
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] $Msg"
    try {{
        Add-Content -Path $LogPath -Value $line -Encoding UTF8
    }} catch {{}}
}}

function Show-UpdateError([string]$ErrText) {{
    Write-UpdateLog "ERROR: $ErrText"
    $msg = "PhotoOrganizerAI auto-update failed:`n`n$ErrText`n`nLog: $LogPath`n`nOpening GitHub Releases page for manual download."
    try {{
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        [System.Windows.Forms.MessageBox]::Show($msg, "PhotoOrganizerAI Update Error", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Error) | Out-Null
    }} catch {{
        try {{
            $ws = New-Object -ComObject WScript.Shell
            $ws.Popup($msg, 0, "PhotoOrganizerAI Update Error", 16) | Out-Null
        }} catch {{}}
    }}
    if ($ReleaseUrl) {{
        try {{ Start-Process $ReleaseUrl }} catch {{}}
    }}
}}

Write-UpdateLog "=== Starting PhotoOrganizerAI Windows Self-Update ==="
Write-UpdateLog "PID=$TargetPid AppDir=$AppDir ExePath=$ExePath ZipPath=$ZipPath"

$ExtractDir = Join-Path ([IO.Path]::GetTempPath()) ("poai_upd_extract_" + [Guid]::NewGuid().ToString("N"))

try {{
    # 1. Wait for main process to exit completely (prevents Windows File Lock)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $forced = $false
    while ((Get-Date) -lt $deadline) {{
        $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
        if (-not $proc) {{
            break
        }}
        if (-not $forced -and ((Get-Date) -ge $deadline.AddSeconds(-[Math]::Floor($TimeoutSec / 2)))) {{
            Write-UpdateLog "Process PID=$TargetPid still alive; sending Stop-Process..."
            Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
            $forced = $true
        }}
        Start-Sleep -Milliseconds 500
    }}
    if (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue) {{
        throw "Timed out waiting for PhotoOrganizerAI (PID $TargetPid) to exit."
    }}
    Start-Sleep -Milliseconds 400
    Write-UpdateLog "Target process exited cleanly."

    if (-not (Test-Path $ZipPath)) {{
        throw "Update archive not found: $ZipPath"
    }}

    # 2. Extract ZIP into temp folder and unwrap single top-level folder if present
    New-Item -ItemType Directory -Path $ExtractDir -Force | Out-Null
    Write-UpdateLog "Extracting archive to $ExtractDir..."
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force

    $TopItems = @(Get-ChildItem -Path $ExtractDir)
    $SourceDir = if ($TopItems.Count -eq 1 -and $TopItems[0].PSIsContainer) {{ $TopItems[0].FullName }} else {{ $ExtractDir }}
    Write-UpdateLog "Resolved source root: $SourceDir"

    # 3. Copy files over AppDir, strictly skipping cache.db* and _app_profile
    New-Item -ItemType Directory -Path $AppDir -Force | Out-Null
    $SourceResolved = (Resolve-Path $SourceDir).Path.TrimEnd('\\', '/')

    Get-ChildItem -Path $SourceDir -Recurse -Force | ForEach-Object {{
        $rel = $_.FullName.Substring($SourceResolved.Length).TrimStart('\\', '/')
        if (-not $rel) {{ return }}
        $firstSeg = ($rel -split '[\\\\/]')[0].ToLowerInvariant()
        if ($ProtectedTop -contains $firstSeg) {{
            Write-UpdateLog "Skipped protected item: $rel"
            return
        }}
        if ($rel.ToLowerInvariant() -match '\\.(db|db-wal|db-shm)$') {{
            Write-UpdateLog "Skipped protected database file: $rel"
            return
        }}
        $dest = Join-Path $AppDir $rel
        if ($_.PSIsContainer) {{
            if (-not (Test-Path $dest)) {{
                New-Item -ItemType Directory -Path $dest -Force | Out-Null
            }}
        }} else {{
            $destParent = Split-Path -Parent $dest
            if (-not (Test-Path $destParent)) {{
                New-Item -ItemType Directory -Path $destParent -Force | Out-Null
            }}
            $copied = $false
            for ($attempt = 1; $attempt -le 5; $attempt++) {{
                try {{
                    Copy-Item -Path $_.FullName -Destination $dest -Force
                    $copied = $true
                    break
                }} catch {{
                    if ($attempt -eq 5) {{ throw }}
                    Start-Sleep -Milliseconds 500
                }}
            }}
        }}
    }}
    Write-UpdateLog "Files copied successfully (cache.db preserved)."

    # 4. Cleanup temp files
    Remove-Item -Path $ExtractDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $ZipPath -Force -ErrorAction SilentlyContinue

    # 5. Relaunch updated executable
    if (-not (Test-Path $ExePath)) {{
        throw "Updated executable not found after extraction: $ExePath"
    }}
    Write-UpdateLog "Launching updated executable: $ExePath"
    Start-Process -FilePath $ExePath -WorkingDirectory $AppDir
    Write-UpdateLog "=== Self-Update Completed Successfully ==="
}} catch {{
    Remove-Item -Path $ExtractDir -Recurse -Force -ErrorAction SilentlyContinue
    Show-UpdateError $_.Exception.Message
    exit 1
}}
"""


def write_and_launch_windows_updater(
    zip_path: Path,
    app_dir: Path,
    exe_path: Path,
    target_pid: int,
    release_url: str,
    script_path: Optional[Path] = None,
    log_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Write the external PowerShell updater script and launch it detached."""
    tmp_dir = Path(tempfile.gettempdir())
    ps_path = script_path or (tmp_dir / "photoorganizer_self_update.ps1")
    resolved_log = log_path or (tmp_dir / "photoorganizer_update.log")

    script_text = build_windows_updater_script(
        zip_path=zip_path,
        app_dir=app_dir,
        exe_path=exe_path,
        target_pid=target_pid,
        release_url=release_url,
        log_path=resolved_log,
    )
    # Write with CRLF for Windows PowerShell compatibility
    ps_path.write_text(script_text.replace("\r\n", "\n").replace("\n", "\r\n"), encoding="utf-8")

    creationflags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(ps_path),
    ]
    subprocess.Popen(
        cmd,
        cwd=str(tmp_dir),
        close_fds=True,
        creationflags=creationflags,
    )
    return {
        "ok": True,
        "script_path": str(ps_path),
        "log_path": str(resolved_log),
    }
