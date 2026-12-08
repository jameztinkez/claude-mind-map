"""Claude Code hook handlers. Standard library only: hooks run under the system python3.

A hook must never break a session, so every handler swallows its own errors,
logs a one-line reason (never the payload) and exits 0.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import db_path, home_dir
from .procs import find_claude_pid, pid_alive

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9\-]{8,64}$")

CONTEXT = """\
The mind-map plugin is active. As this conversation goes, record the things worth \
remembering with the mind-map `record` tool: topics, tickets (e.g. JIRA keys, with \
their URLs), repositories, PRs, services, libraries, decisions and bugs, plus clear \
relationships between them. Search before creating new labels. Use `related` when \
the user asks about past work. Never record credentials. Follow the mind-map skill \
for details."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(message: str) -> None:
    try:
        path = home_dir() / "hooks.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(f"{_now()} {message}\n")
    except OSError:
        pass


def _read_input() -> dict:
    try:
        data = json.load(sys.stdin)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def _str(data: dict, key: str) -> str | None:
    v = data.get(key)
    return v if isinstance(v, str) and v else None


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _cleanup_stale(sessions_dir: Path) -> None:
    for f in sessions_dir.glob("*.json"):
        if f.stem.isdigit() and not pid_alive(int(f.stem)):
            f.unlink(missing_ok=True)


def _db():
    # Imported lazily: the db module is cheap, but keep hook start-up minimal.
    from .db import connect
    return connect(db_path())


def session_start(data: dict) -> dict | None:
    sid = _str(data, "session_id")
    if not sid or not SESSION_ID_RE.match(sid):
        _log("session-start: missing or invalid session_id")
        return None
    cwd = _str(data, "cwd")
    transcript = _str(data, "transcript_path")

    claude_pid = find_claude_pid()
    sessions_dir = home_dir() / "sessions"
    if claude_pid is not None:
        _write_private(sessions_dir / f"{claude_pid}.json", json.dumps({
            "session_id": sid, "cwd": cwd, "transcript_path": transcript,
            "source": _str(data, "source"), "at": _now(),
        }))
    else:
        _log("session-start: could not find the Claude Code process")
    _cleanup_stale(sessions_dir)

    conn = _db()
    try:
        conn.execute(
            """INSERT INTO sessions(session_id, cwd, transcript_path, started_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET ended_at = NULL, end_reason = NULL,
                   cwd = COALESCE(excluded.cwd, cwd),
                   transcript_path = COALESCE(excluded.transcript_path, transcript_path)""",
            (sid, cwd, transcript, _now()),
        )
    finally:
        conn.close()

    _bootstrap_in_background()
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": CONTEXT}}


def session_end(data: dict) -> None:
    sid = _str(data, "session_id")
    if not sid or not SESSION_ID_RE.match(sid):
        _log("session-end: missing or invalid session_id")
        return
    reason = _str(data, "reason")
    ts = _now()
    conn = _db()
    try:
        conn.execute("UPDATE sessions SET ended_at = ?, end_reason = ? WHERE session_id = ?",
                     (ts, (reason or "")[:40] or None, sid))
        conn.execute("UPDATE chats SET ended_at = ? WHERE id = ?", (ts, f"cc:{sid}"))
    finally:
        conn.close()

    claude_pid = find_claude_pid()
    if claude_pid is not None:
        f = home_dir() / "sessions" / f"{claude_pid}.json"
        try:
            if json.loads(f.read_text()).get("session_id") == sid:
                f.unlink()
        except (OSError, ValueError):
            pass


def _bootstrap_in_background() -> None:
    """Prepare the MCP server's virtualenv so the next server start is quick."""
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if not root:
        return
    launcher = Path(root) / "scripts" / "launch.py"
    if not launcher.exists():
        return
    try:
        subprocess.Popen(
            [sys.executable, str(launcher), "bootstrap"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        _log(f"bootstrap: could not start ({e.__class__.__name__})")


HANDLERS = {"session-start": session_start, "session-end": session_end}


def main(argv: list[str]) -> int:
    handler = HANDLERS.get(argv[1] if len(argv) > 1 else "")
    if handler is None:
        _log(f"unknown hook {argv[1:]!r}")
        return 0
    try:
        out = handler(_read_input())
        if out:
            print(json.dumps(out))
    except Exception as e:  # never fail the session
        _log(f"{argv[1]}: {e.__class__.__name__}: {e}")
    return 0
