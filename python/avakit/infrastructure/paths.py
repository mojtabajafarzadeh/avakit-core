"""User data paths: ~/.local/share/avakit (or $XDG_DATA_HOME/avakit)."""
from __future__ import annotations

import os
from pathlib import Path


def data_root() -> Path:
    base = os.environ.get("AVAKIT_DATA_DIR") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "avakit"
    return Path.home() / ".local" / "share" / "avakit"


def engines_dir() -> Path:
    return data_root() / "engines"


def models_dir() -> Path:
    return data_root() / "models"


def artifacts_dir() -> Path:
    return data_root() / "artifacts"


def logs_dir() -> Path:
    return data_root() / "logs"


def db_path() -> Path:
    return data_root() / "avakit.db"
