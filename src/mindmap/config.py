"""Configuration: where the database lives."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_HOME = Path.home() / ".claude-mind-map"


def home_dir() -> Path:
    """Directory for the database and runtime files (override with MINDMAP_HOME)."""
    return Path(os.environ.get("MINDMAP_HOME", DEFAULT_HOME)).expanduser()


def db_path() -> Path:
    """Path of the SQLite database (override with MINDMAP_DB)."""
    override = os.environ.get("MINDMAP_DB")
    return Path(override).expanduser() if override else home_dir() / "graph.db"
