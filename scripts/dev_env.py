#!/usr/bin/env python3
"""Keep a KiAssist development checkout ready to run (stdlib only).

Used by start.* / start_dev.* / build.* so Windows and Unix behave the same
and the slow steps only run when something actually changed:

    python scripts/dev_env.py ensure-python [--dev]   pip install -e python-lib[ai(,dev)]
                                                       when pyproject.toml changed
    python scripts/dev_env.py ensure-node              npm ci when package-lock.json changed
    python scripts/dev_env.py ensure-frontend          vite build when src/ is newer than dist/
    python scripts/dev_env.py ensure-all [--dev]       all of the above
    python scripts/dev_env.py wait-url URL [SECONDS]   wait for the Vite dev server
    python scripts/dev_env.py kill-port PORT [--name node]
                                                       stop the process listening on PORT
                                                       (only if its name matches)

Run it with the virtual environment's Python (the scripts activate it).
Pass --force to ignore the change stamps.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "python-lib" / "pyproject.toml"
LOCKFILE = ROOT / "package-lock.json"
NODE_MODULES = ROOT / "node_modules"
DIST_INDEX = ROOT / "dist" / "index.html"
FRONTEND_INPUTS = ["src", "public", "index.html", "dock.html", "vite.config.ts", "package.json", "tsconfig.json"]


def _digest(*paths: Path, extra: str = "") -> str:
    h = hashlib.sha256(extra.encode())
    for p in paths:
        h.update(p.read_bytes() if p.is_file() else b"")
    return h.hexdigest()


def _stamp_ok(stamp: Path, digest: str) -> bool:
    try:
        return stamp.read_text(encoding="utf-8").strip() == digest
    except OSError:
        return False


def _run(cmd: list, **kwargs) -> None:
    print("  >", " ".join(str(c) for c in cmd), flush=True)
    npm = cmd and cmd[0] == "npm"
    if npm and sys.platform == "win32":
        cmd = ["cmd", "/c", *cmd]  # npm is a .cmd shim on Windows
    subprocess.run(cmd, cwd=kwargs.pop("cwd", ROOT), check=True, **kwargs)


def ensure_python(dev: bool, force: bool) -> None:
    extras = "dev,ai" if dev else "ai"
    stamp = Path(sys.prefix) / f".kiassist-deps-{extras.replace(',', '-')}.sha256"
    digest = _digest(PYPROJECT, extra=f"{extras}|{sys.version}")
    if not force and _stamp_ok(stamp, digest):
        print("Python dependencies are up to date.")
        return
    print(f"Installing Python dependencies (python-lib[{extras}])...")
    _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-e", f".[{extras}]"],
         cwd=ROOT / "python-lib")
    stamp.write_text(digest, encoding="utf-8")


def ensure_node(force: bool) -> None:
    if shutil.which("npm") is None:
        sys.exit("ERROR: npm was not found. Install Node.js 20+ from https://nodejs.org/")
    stamp = NODE_MODULES / ".kiassist-lock.sha256"
    digest = _digest(LOCKFILE, ROOT / "package.json")
    if not force and NODE_MODULES.is_dir() and _stamp_ok(stamp, digest):
        print("Node dependencies are up to date.")
        return
    print("Installing Node dependencies...")
    _run(["npm", "ci" if LOCKFILE.is_file() else "install", "--no-audit", "--no-fund"])
    stamp.write_text(digest, encoding="utf-8")


def _newest_mtime(paths: list) -> float:
    newest = 0.0
    for name in paths:
        p = ROOT / name
        if p.is_file():
            newest = max(newest, p.stat().st_mtime)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    newest = max(newest, f.stat().st_mtime)
    return newest


def ensure_frontend(force: bool) -> None:
    if not force and DIST_INDEX.is_file() and DIST_INDEX.stat().st_mtime >= _newest_mtime(FRONTEND_INPUTS):
        print("Frontend build is up to date.")
        return
    print("Building the frontend...")
    _run(["npm", "run", "build:ui"])


def wait_url(url: str, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2):
                print(f"{url} is up.")
                return
        except OSError:
            time.sleep(0.5)
    sys.exit(f"ERROR: {url} did not come up within {seconds:.0f}s")


def kill_port(port: int, name: str = "") -> None:
    """Stop the process listening on *port* (only if its name contains *name*)."""
    sys.path.insert(0, str(ROOT / "python-lib"))
    from kiassist_utils.proc_utils import find_listening_pid, kill_pid, process_name

    pid = find_listening_pid(port)
    if not pid or pid == os.getpid():
        return
    proc = (process_name(pid) or "").lower()
    if name and name.lower() not in proc:
        print(f"Port {port} is used by {proc or pid}; leaving it alone.")
        return
    kill_pid(pid)
    print(f"Stopped {proc or 'process'} (pid {pid}) on port {port}.")


def main(argv: list) -> None:
    if not argv:
        sys.exit(__doc__)
    cmd, args = argv[0], argv[1:]
    force = "--force" in args
    dev = "--dev" in args
    name = ""
    if "--name" in args:
        i = args.index("--name")
        name = args[i + 1] if i + 1 < len(args) else ""
        args = args[:i] + args[i + 2:]
    positional = [a for a in args if not a.startswith("--")]
    try:
        if cmd == "ensure-python":
            ensure_python(dev, force)
        elif cmd == "ensure-node":
            ensure_node(force)
        elif cmd == "ensure-frontend":
            ensure_frontend(force)
        elif cmd == "ensure-all":
            ensure_python(dev, force)
            ensure_node(force)
            ensure_frontend(force)
        elif cmd == "wait-url":
            wait_url(positional[0], float(positional[1]) if len(positional) > 1 else 60)
        elif cmd == "kill-port":
            kill_port(int(positional[0]), name)
        else:
            sys.exit(f"Unknown command: {cmd}\n\n{__doc__}")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"ERROR: command failed with exit code {exc.returncode}")


if __name__ == "__main__":
    main(sys.argv[1:])
