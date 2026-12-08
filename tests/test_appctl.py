import json
import os
import subprocess
import sys

from mindmap import appctl


def test_status_cleans_stale_state(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    appctl.state_file().write_text(json.dumps({"pid": proc.pid, "port": 8599}))
    assert appctl.status() == {"running": False}
    assert not appctl.state_file().exists()
    assert appctl.close_app() == {"running": False, "stopped": False}


def test_bad_state_file_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    appctl.state_file().write_text('{"pid": "x"}')
    assert appctl.status() == {"running": False}


def test_close_stops_running_app(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    appctl.state_file().write_text(json.dumps({"pid": proc.pid, "port": 8599}))
    st = appctl.status()
    assert st["running"] and st["url"] == "http://localhost:8599" and st["ready"] is False
    assert appctl.close_app() == {"running": False, "stopped": True}
    proc.wait(timeout=5)  # already reaped by appctl; must not hang


def test_pick_port_skips_busy(monkeypatch):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    busy = s.getsockname()[1]
    try:
        assert appctl._pick_port(busy) == busy + 1 or appctl._pick_port(busy) > busy
    finally:
        s.close()
