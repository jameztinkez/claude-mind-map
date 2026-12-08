"""Work out which conversation the MCP server is serving.

Claude Code: the session id comes from a per-process file written by the
SessionStart hook (phase 2; it tracks /clear and /resume), falling back to the
CLAUDE_CODE_SESSION_ID environment variable inherited at spawn.

Anything else (e.g. Claude Desktop chat): there is no session id, so Claude
passes back the ``chat_id`` returned by its first call.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass

from .config import home_dir

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9\-]{8,64}$")


@dataclass
class SessionInfo:
    session_id: str
    project: str | None

    @property
    def chat_id(self) -> str:
        return f"cc:{self.session_id}"

    @property
    def resume_cmd(self) -> str:
        cmd = f"claude --resume {self.session_id}"
        return f"cd {shlex.quote(self.project)} && {cmd}" if self.project else cmd


def _from_hook_file() -> SessionInfo | None:
    path = home_dir() / "sessions" / f"{os.getppid()}.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    sid = data.get("session_id")
    if isinstance(sid, str) and SESSION_ID_RE.match(sid):
        cwd = data.get("cwd")
        return SessionInfo(sid, cwd if isinstance(cwd, str) else None)
    return None


def current_session() -> SessionInfo | None:
    info = _from_hook_file()
    if info:
        return info
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if SESSION_ID_RE.match(sid):
        project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        return SessionInfo(sid, project)
    return None


def default_source() -> str:
    """Source for chats with no Claude Code session (set MINDMAP_SOURCE to override)."""
    src = os.environ.get("MINDMAP_SOURCE", "claude-desktop")
    return src if src in {"claude-code", "claude-desktop", "claude-ai"} else "claude-desktop"
