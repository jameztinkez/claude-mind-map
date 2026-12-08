import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import mindmap.hooks as hooks
from mindmap import procs
from mindmap.db import connect

ROOT = Path(__file__).resolve().parent.parent
SID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    monkeypatch.delenv("MINDMAP_DB", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.setattr(hooks, "find_claude_pid", lambda: os.getpid())
    return tmp_path


def test_session_start_writes_file_and_row(home):
    out = hooks.session_start({"session_id": SID, "cwd": "/w/p", "transcript_path": "/t.jsonl",
                               "source": "startup"})
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "record" in out["hookSpecificOutput"]["additionalContext"]
    f = home / "sessions" / f"{os.getpid()}.json"
    data = json.loads(f.read_text())
    assert data["session_id"] == SID and data["cwd"] == "/w/p"
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    row = connect(home / "graph.db").execute("SELECT * FROM sessions").fetchone()
    assert row["session_id"] == SID and row["transcript_path"] == "/t.jsonl"


def test_stale_session_files_removed(home):
    (home / "sessions").mkdir()
    dead = home / "sessions" / "999999.json"
    dead.write_text("{}")
    hooks.session_start({"session_id": SID})
    assert not dead.exists()


def test_session_end(home):
    hooks.session_start({"session_id": SID})
    conn = connect(home / "graph.db")
    conn.execute("INSERT INTO chats(id, source, started_at, updated_at) VALUES (?, 'claude-code', 'x', 'x')",
                 (f"cc:{SID}",))
    hooks.session_end({"session_id": SID, "reason": "logout"})
    assert conn.execute("SELECT ended_at FROM chats").fetchone()[0]
    assert conn.execute("SELECT end_reason FROM sessions").fetchone()[0] == "logout"
    assert not (home / "sessions" / f"{os.getpid()}.json").exists()


def test_session_end_keeps_file_of_newer_session(home):
    hooks.session_start({"session_id": "ffffffff-1111-2222-3333-444444444444"})
    hooks.session_end({"session_id": SID})
    assert (home / "sessions" / f"{os.getpid()}.json").exists()


@pytest.mark.parametrize("payload", ["not json", "[]", json.dumps({"session_id": "../../etc/passwd"})])
def test_bad_input_never_fails(home, payload):
    env = {**os.environ, "MINDMAP_HOME": str(home)}
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    for event in ("session-start", "session-end", "bogus"):
        r = subprocess.run([sys.executable, str(ROOT / "hooks/run.py"), event], input=payload,
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0
        assert r.stdout == ""
    assert "invalid session_id" in (home / "hooks.log").read_text()


def test_hook_entry_point_end_to_end(home):
    env = {**os.environ, "MINDMAP_HOME": str(home)}
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    r = subprocess.run([sys.executable, str(ROOT / "hooks/run.py"), "session-start"],
                       input=json.dumps({"session_id": SID, "cwd": "/w"}), capture_output=True, text=True, env=env)
    assert r.returncode == 0
    assert json.loads(r.stdout)["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def test_is_claude_process():
    assert procs.is_claude_process("/Users/x/Library/Application Support/Claude/claude.app/Contents/MacOS/claude",
                                   "/Users/x/Library/Application Support/Claude/... --output-format stream-json")
    assert procs.is_claude_process("/opt/homebrew/bin/claude", "claude")
    assert procs.is_claude_process("/usr/local/bin/node", "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js")
    assert not procs.is_claude_process("/Applications/Claude.app/Contents/MacOS/Claude", "/Applications/Claude.app")
    assert not procs.is_claude_process("/usr/bin/python3", "python3 claude.py")


def test_requirements_match_pyproject():
    import tomllib
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    reqs = [l.strip() for l in (ROOT / "requirements.txt").read_text().splitlines()
            if l.strip() and not l.startswith("#")]
    assert sorted(deps) == sorted(reqs)


def test_plugin_manifest_points_at_real_files():
    manifest = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    args = manifest["mcpServers"]["mind-map"]["args"]
    assert (ROOT / args[0].replace("${CLAUDE_PLUGIN_ROOT}/", "")).exists()
    hooks_cfg = json.loads((ROOT / "hooks/hooks.json").read_text())
    for event in ("SessionStart", "SessionEnd"):
        cmd = hooks_cfg["hooks"][event][0]["hooks"][0]["command"]
        assert "${CLAUDE_PLUGIN_ROOT}/hooks/run.py" in cmd


def test_app_requirements_match_pyproject():
    import tomllib
    extra = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["app"]
    reqs = [l.strip() for l in (ROOT / "requirements-app.txt").read_text().splitlines()
            if l.strip() and not l.startswith("#")]
    assert sorted(extra) == sorted(reqs)
