"""Find the Claude Code process that owns the current process.

The SessionStart hook and the MCP server are both descendants of the same
Claude Code process, so its pid is the key they share for the session file.
Standard library only (hooks run under the system python3).
"""

from __future__ import annotations

import os
import subprocess
from typing import Dict, Optional, Tuple

_cache: Optional[int] = None


def is_claude_process(executable: str, command: str) -> bool:
    """True for the Claude Code CLI (native binary or npm install).

    ``executable`` is the full executable path (it may contain spaces). The
    match is case-sensitive so the desktop app ("Claude") is not mistaken for
    the CLI ("claude") it hosts.
    """
    if os.path.basename(executable) in {"claude", "claude.exe"}:
        return True
    # npm installs run as `node .../@anthropic-ai/claude-code/cli.js`
    return os.path.basename(executable) in {"node", "node.exe"} and "@anthropic-ai/claude-code" in command


def _ps(column: str) -> Dict[int, Tuple[int, str]]:
    out = subprocess.run(
        ["ps", "-axo", f"pid=,ppid=,{column}="],
        capture_output=True, text=True, timeout=5, check=True,
    ).stdout
    table: Dict[int, Tuple[int, str]] = {}
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return table


def _process_table() -> Dict[int, Tuple[int, str, str]]:
    """pid -> (ppid, executable path, full command line)."""
    comm = _ps("comm")
    args = _ps("command")
    return {pid: (ppid, exe, args.get(pid, (0, ""))[1]) for pid, (ppid, exe) in comm.items()}


def find_claude_pid(start: Optional[int] = None) -> Optional[int]:
    """Nearest ancestor of ``start`` (default: this process) that is Claude Code."""
    global _cache
    if start is None and _cache is not None:
        return _cache
    try:
        table = _process_table()
    except (OSError, subprocess.SubprocessError):
        return None
    pid = start if start is not None else os.getpid()
    for _ in range(25):
        entry = table.get(pid)
        if entry is None:
            return None
        ppid, executable, command = entry
        if pid != os.getpid() and is_claude_process(executable, command):
            if start is None:
                _cache = pid
            return pid
        if ppid <= 1:
            return None
        pid = ppid
    return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
