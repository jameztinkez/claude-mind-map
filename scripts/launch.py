"""Plugin launcher: keeps a private virtualenv up to date and starts the MCP server.

    python3 scripts/launch.py mcp         # (default) run the MCP server over stdio
    python3 scripts/launch.py app [port]  # run the Streamlit mind map on http://localhost:<port>
    python3 scripts/launch.py bootstrap   # just create/update the virtualenv

Runs under whatever ``python3`` is on PATH (standard library only), then finds a
Python >= 3.11 for the virtualenv. The virtualenv lives in ~/.claude-mind-map/venv
(or $MINDMAP_HOME/venv) and only holds dependencies: the code is run from the
plugin directory, so plugin updates take effect without a reinstall.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 11)


def log(msg: str) -> None:
    # stderr only: stdout belongs to the MCP protocol.
    print(f"[mind-map] {msg}", file=sys.stderr, flush=True)


def home_dir() -> Path:
    return Path(os.environ.get("MINDMAP_HOME", Path.home() / ".claude-mind-map")).expanduser()


def python_version(exe: str) -> tuple[int, int] | None:
    try:
        out = subprocess.run([exe, "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"],
                             capture_output=True, text=True, timeout=10)
        major, minor = out.stdout.split()
        return int(major), int(minor)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def find_python() -> str:
    candidates = [os.environ.get("MINDMAP_PYTHON", "")]
    candidates += [f"python3.{m}" for m in range(20, MIN_PYTHON[1] - 1, -1)]
    candidates += ["python3", sys.executable]
    for name in candidates:
        exe = shutil.which(name) if name and not os.path.isabs(name) else name
        if exe and os.path.exists(exe):
            v = python_version(exe)
            if v and v >= MIN_PYTHON:
                return exe
    raise SystemExit(f"[mind-map] Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required; "
                     "install it or set MINDMAP_PYTHON to its path")


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def requirement_files(with_app: bool) -> list[Path]:
    files = [ROOT / "requirements.txt"]
    if with_app:
        files.append(ROOT / "requirements-app.txt")
    return files


def stamp_for(python: str, files: list[Path]) -> str:
    h = hashlib.sha256()
    for f in files:
        h.update(f.read_bytes())
    h.update(repr(python_version(python)).encode())
    return h.hexdigest()


def ensure_venv(with_app: bool = False) -> Path:
    home = home_dir()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    venv = home / "venv"
    files = requirement_files(with_app)
    stamp_file = venv / (".mind-map-stamp-app" if with_app else ".mind-map-stamp")
    py = venv_python(venv)

    def current() -> bool:
        return py.exists() and stamp_file.exists() and stamp_file.read_text() == stamp_for(str(py), files)

    if current():
        return py
    with open(home / "venv.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # another session may be installing
        if current():
            return py
        if not py.exists():
            base = find_python()
            log(f"creating virtualenv with {base}")
            subprocess.run([base, "-m", "venv", str(venv)], check=True, stdout=sys.stderr)
        log("installing dependencies" + (" for the app" if with_app else "") + " (first run only)")
        cmd = [str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
        for f in files:
            cmd += ["-r", str(f)]
        subprocess.run(cmd, check=True, stdout=sys.stderr)
        stamp_file.write_text(stamp_for(str(py), files))
    return py


def run_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), env.get("PYTHONPATH")]))
    return env


def main(argv: list[str]) -> None:
    mode = argv[1] if len(argv) > 1 else "mcp"
    if mode == "bootstrap":
        ensure_venv()
        return
    if mode == "mcp":
        py = ensure_venv()
        os.execve(str(py), [str(py), "-m", "mindmap.server"], run_env())
    if mode == "app":
        port = argv[2] if len(argv) > 2 else os.environ.get("MINDMAP_PORT", "8501")
        if not port.isdigit():
            raise SystemExit("[mind-map] port must be a number")
        py = ensure_venv(with_app=True)
        app = ROOT / "src" / "mindmap" / "app" / "main.py"
        if os.environ.get("MINDMAP_NO_BROWSER") != "1":
            # Headless mode (below) skips Streamlit's interactive first-run prompt,
            # so open the browser ourselves once the server has had a moment to start.
            url = f"http://localhost:{port}"
            subprocess.Popen([sys.executable, "-c", f"import time, webbrowser; time.sleep(3); webbrowser.open({url!r})"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        log(f"starting the mind map at http://localhost:{port}")
        os.execve(str(py), [
            str(py), "-m", "streamlit", "run", str(app),
            "--server.address", "127.0.0.1",          # local only
            "--server.port", port,
            "--server.headless", "true",
            "--browser.serverAddress", "localhost",
            "--browser.gatherUsageStats", "false",
            "--server.fileWatcherType", "none",
            "--theme.base", "dark",
            "--theme.primaryColor", "#ff9900",
            "--theme.backgroundColor", "#000000",
            "--theme.secondaryBackgroundColor", "#120d08",
            "--theme.textColor", "#f7e3c4",
        ], run_env())
    raise SystemExit(f"[mind-map] unknown mode {mode!r} (use mcp, app or bootstrap)")


if __name__ == "__main__":
    main(sys.argv)
