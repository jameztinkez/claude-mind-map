"""Start, find and stop the local Streamlit mind map app.

The app runs as its own detached process (``scripts/launch.py app``) so it
outlives the MCP server that started it. Its pid and port are kept in
``~/.claude-mind-map/app.json``.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from .config import home_dir
from .procs import pid_alive

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts" / "launch.py"
DEFAULT_PORT = 8501


def state_file() -> Path:
    return home_dir() / "app.json"


def log_file() -> Path:
    return home_dir() / "app.log"


def _read() -> dict | None:
    try:
        data = json.loads(state_file().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("pid"), int) or not isinstance(data.get("port"), int):
        return None
    return data


def _alive(pid: int) -> bool:
    # Reap the app if this process started it and it has exited, so it isn't left a zombie.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except ChildProcessError:
        pass
    return pid_alive(pid)


def _healthy(port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=timeout) as r:
            return r.status == 200
    except OSError:
        return False


def _port_free(port: int) -> bool:
    # Anything accepting connections (on any address) means busy.
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return False
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        # Like Streamlit's own server, so connections lingering in TIME_WAIT after
        # the app stops don't make the port look busy.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        if _port_free(port):
            return port
    raise RuntimeError(f"no free port between {preferred} and {preferred + 19}")


def url_for(port: int) -> str:
    return f"http://localhost:{port}"


def status() -> dict:
    data = _read()
    if not data or not _alive(data["pid"]):
        if data:
            state_file().unlink(missing_ok=True)
        return {"running": False}
    return {"running": True, "pid": data["pid"], "url": url_for(data["port"]),
            "ready": _healthy(data["port"])}


def open_app(port: int | None = None, browser: bool = True, wait: float = 20.0) -> dict:
    """Start the app if it isn't running, and open it in the browser."""
    current = status()
    if current["running"]:
        if browser:
            webbrowser.open(current["url"])
        return {**current, "started": False}

    port = _pick_port(port or DEFAULT_PORT)
    env = dict(os.environ)
    env["MINDMAP_NO_BROWSER"] = "0" if browser else "1"
    home_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    log = open(log_file(), "ab")
    os.chmod(log_file(), 0o600)
    proc = subprocess.Popen([sys.executable, str(LAUNCHER), "app", str(port)], env=env,
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                            cwd=str(ROOT))
    log.close()
    state_file().write_text(json.dumps({"pid": proc.pid, "port": port}))
    os.chmod(state_file(), 0o600)

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            state_file().unlink(missing_ok=True)
            raise RuntimeError(f"the app exited during start-up; see {log_file()}")
        if _healthy(port, timeout=0.5):
            return {"running": True, "started": True, "ready": True, "pid": proc.pid, "url": url_for(port)}
        time.sleep(0.5)
    # First run installs Streamlit, which can take a minute; the browser opens when it's up.
    return {"running": True, "started": True, "ready": False, "pid": proc.pid, "url": url_for(port),
            "note": f"Still starting (the first run installs Streamlit). Progress: {log_file()}"}


def close_app() -> dict:
    data = _read()
    if not data or not _alive(data["pid"]):
        state_file().unlink(missing_ok=True)
        return {"running": False, "stopped": False}
    try:
        os.killpg(data["pid"], signal.SIGTERM)   # the launcher started its own session
    except (ProcessLookupError, PermissionError):
        os.kill(data["pid"], signal.SIGTERM)
    for _ in range(20):
        if not _alive(data["pid"]):
            break
        time.sleep(0.25)
    state_file().unlink(missing_ok=True)
    return {"running": False, "stopped": True}


def quit_self(delay: float = 0.6) -> None:
    """Called from inside the app: forget the state file and stop this server shortly."""
    data = _read()
    if data and data["pid"] == os.getpid():
        state_file().unlink(missing_ok=True)

    def stop():
        time.sleep(delay)
        os.kill(os.getpid(), signal.SIGTERM)

    import threading
    threading.Thread(target=stop, daemon=True).start()
