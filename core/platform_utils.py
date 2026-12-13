"""Cross-platform OS utilities for opening files and revealing paths in the system file manager."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def open_path(path: str | Path) -> None:
    """Open a file or folder with the default OS application (Windows, macOS, Linux)."""
    target = str(Path(path).resolve())
    if sys.platform.startswith("win"):
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def reveal_in_file_manager(path: str | Path) -> None:
    """Reveal/select a file in the OS file manager, or open the folder on Linux."""
    target = Path(path).resolve()
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", str(target)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(target)])
    else:
        open_path(target.parent if target.is_file() else target)
