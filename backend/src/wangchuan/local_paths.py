"""Shared data paths; standard library only so Conda can build the DB directly."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def default_data_dir() -> Path:
    configured = os.environ.get("WANGCHUAN_DATA_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    project = Path(__file__).resolve().parents[3]
    if (project / "start.py").is_file() and (project / "backend/pyproject.toml").is_file():
        return project / "runtime-data"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/WangchuanAssistant"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "WangchuanAssistant"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "WangchuanAssistant"
