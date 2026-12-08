"""Plugin launcher: keeps a private virtualenv up to date and starts the MCP server.

    python3 scripts/launch.py mcp         # (default) run the MCP server over stdio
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


def stamp_for(python: str) -> str:
    h = hashlib.sha256((ROOT / "requirements.txt").read_bytes())
    h.update(repr(python_version(python)).encode())
    return h.hexdigest()


def ensure_venv() -> Path:
    home = home_dir()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    venv = home / "venv"
    stamp_file = venv / ".mind-map-stamp"
    py = venv_python(venv)

    def current() -> bool:
        return py.exists() and stamp_file.exists() and stamp_file.read_text() == stamp_for(str(py))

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
        log("installing dependencies (first run only)")
        subprocess.run([str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "-r", str(ROOT / "requirements.txt")], check=True, stdout=sys.stderr)
        stamp_file.write_text(stamp_for(str(py)))
    return py


def main(argv: list[str]) -> None:
    mode = argv[1] if len(argv) > 1 else "mcp"
    py = ensure_venv()
    if mode == "bootstrap":
        return
    if mode != "mcp":
        raise SystemExit(f"[mind-map] unknown mode {mode!r}")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), env.get("PYTHONPATH")]))
    os.execve(str(py), [str(py), "-m", "mindmap.server"], env)


if __name__ == "__main__":
    main(sys.argv)
