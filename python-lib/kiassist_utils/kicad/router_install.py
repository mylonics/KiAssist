"""Install the autorouter: KiCadRoutingTools, with a Python of its own.

`KiCadRoutingTools <https://github.com/drandyhaas/KiCadRoutingTools>`_ (MIT) is
a program of its own that KiAssist runs, not a part of KiAssist.  It needs
numpy, scipy and shapely, which KiAssist does not, and the packaged app has no
Python that could run it.  So everything goes into one folder below
:func:`~kiassist_utils.config_store.kiassist_home` that can simply be deleted.

Every download has a fixed version and is compared with its checksum here
before anything of it runs.  Change them only together, and try the new version
on real boards: :mod:`~kiassist_utils.kicad.router` reads what it writes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, NamedTuple, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..config_store import kiassist_home
from ..proc_utils import bind_child_lifetime, child_popen_kwargs, kill_pid
from ..progress import say
from .session import KiCadError

__all__ = [
    "ROUTER_NAME", "ROUTER_VERSION", "Router", "find_router", "install_router", "remove_router", "router_folder",
    "router_status", "run_program",
]

logger = logging.getLogger(__name__)

ROUTER_NAME = "KiCadRoutingTools"
ROUTER_VERSION = "0.24.19"


class Download(NamedTuple):
    url: str
    sha256: str
    size: int


_ROUTER = Download(
    f"https://github.com/drandyhaas/KiCadRoutingTools/releases/download/v{ROUTER_VERSION}/"
    f"KiCadRoutingTools-{ROUTER_VERSION}.zip",
    "4f059c2faf3142e216d2ab1b9fccfc2b28ca20db49445c1b17b547f411f83032", 16_780_137,
)

_PYTHON = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
    "cpython-3.12.16+20261215-{}-install_only_stripped.tar.gz"
)
#: By system and processor: the Python to download, and the router's compiled part for it.
_PLATFORMS: Dict[Tuple[str, str], Tuple[Download, str]] = {
    ("darwin", "arm64"): (Download(
        _PYTHON.format("aarch64-apple-darwin"),
        "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255", 22_754_654,
    ), "grid_router-macos-arm64.so"),
    ("darwin", "x86_64"): (Download(
        _PYTHON.format("x86_64-apple-darwin"),
        "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995", 22_298_272,
    ), "grid_router-macos-x86_64.so"),
    ("win32", "x86_64"): (Download(
        _PYTHON.format("x86_64-pc-windows-msvc"),
        "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da", 22_404_750,
    ), "grid_router-windows-x86_64.pyd"),
    ("linux", "x86_64"): (Download(
        _PYTHON.format("x86_64-unknown-linux-gnu"),
        "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad", 31_010_528,
    ), "grid_router-linux-x86_64.so"),
}

#: With the checksums of the packages for every platform above.
_PACKAGES = """\
numpy==2.5.5 \\
    --hash=sha256:7da9a248f149cfbb220c6da964a59c8d051d516704f7758acfb81eb382a05d97 \\
    --hash=sha256:b96e9ee49ccbdb5676359f852a4497f7a9c5df6c377d8877f5330d6fd3ff42e4 \\
    --hash=sha256:a3856a97e48ed8371c680fb04120b99fbcc29f2076ebe6dc3deb34f77947c5ca \\
    --hash=sha256:f5e8603f0892d1b848e12124863b5b29af72383ee9b25ddc6fe4967d4c1ee6ef \\
    --hash=sha256:704d819265e5d1064d932968e9ee85fff2103ccc78c05b878c06943ba27b8507 \\
    --hash=sha256:919eb420662b0b4ba34889df503f3d5329775b0c1d5f7e5f5af4fba8315b1e30
scipy==1.18.1 \\
    --hash=sha256:457fd7a2a8edeb044ab6ffbc0aa03ff6cd18491356e5e0c834d76ce621b916d1 \\
    --hash=sha256:e708533e8b2ae2497d65346538a7dcc92814410b25b81432eac66de0f2af8265 \\
    --hash=sha256:7bbf207c4453ce1ad2e00b17313852b33310b83090c2311bdaf97f93c0380d12 \\
    --hash=sha256:78c0665edead396b1abb4897c41a5c1d9bf090c8a637a4c20a61678e0a264e66 \\
    --hash=sha256:f55fa87b6c612ecd6b058f167c53231b1d14e412efe361d3d6e38b3631c73218 \\
    --hash=sha256:5e4d44984abc0020154ea81b247adeddcc3ac5527b975ff798bd1ba0adc513c2
shapely==2.2.0 \\
    --hash=sha256:626fe4c0d32860a98e75ecffabf5a62254c6168eac96b633ad313cd62a38bb2b \\
    --hash=sha256:c36ccbff5c3374c349c370bfdac22c7676b268b4a707c98e9031f498965aa02d \\
    --hash=sha256:650a5f4d8a8e3c96982079d8c99b6ddbe6602bbd1e34c75c2b95dbc0d28ac997 \\
    --hash=sha256:90895df6542ae039fc6557dec6194e3509e883fbd6f5788e3c3e7a38fe46b257
"""

#: About, for the question to the user: with the packages, and once unpacked.
_DOWNLOAD_MB, _DISK_MB = 80, 270

_MANIFEST = "router.json"
_CHUNK = 256 * 1024
_MOST_UNPACKED = 1_000_000_000
_PIP_TIMEOUT_S = 900.0

#: What a program needs to run and to reach the network; nothing else is
#: passed on, above all no API keys and nothing that changes its Python.
_KEPT = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)
_NETWORK = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR")


@dataclass(frozen=True)
class Router:
    """The installed router."""

    folder: Path
    python: Path

    @property
    def scripts(self) -> Path:
        return self.folder / "plugins" / "py_router"


def _platform() -> Tuple[str, str]:
    machine = platform.machine().lower()
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    return system, {"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine)


def router_folder() -> Path:
    return kiassist_home() / "router"


def _python_of(folder: Path) -> Path:
    return folder / "python" / ("python.exe" if sys.platform == "win32" else "bin/python3")


def find_router() -> Optional[Router]:
    """Return the router if this version of it is installed."""
    folder = router_folder() / ROUTER_VERSION
    router = Router(folder, _python_of(folder))
    complete = (folder / _MANIFEST).is_file() and router.python.is_file() and (router.scripts / "autoroute.py").is_file()
    return router if complete else None


def router_status() -> Dict[str, Any]:
    """Say if the router is there, and what installing it means."""
    router = find_router()
    status: Dict[str, Any] = {
        "installed": router is not None, "name": ROUTER_NAME, "version": ROUTER_VERSION, "licence": "MIT",
        "website": "https://github.com/drandyhaas/KiCadRoutingTools", "folder": str(router_folder()),
        "supported": _platform() in _PLATFORMS, "installing": _installing.locked(),
    }
    if router is None:
        status.update(download_mb=_DOWNLOAD_MB, disk_mb=_DISK_MB)
    return status


# ------------------------------------------------------------ running it


def run_program(
    command: Sequence[str], *, log: Path, folder: Path, timeout_s: float, network: bool = False,
    extra: Optional[Mapping[str, str]] = None,
) -> int:
    """Run *command* in *folder* with a clean environment and return its exit code.

    What it prints goes to *log*.  It ends, with everything it started, when
    the user presses Stop or *timeout_s* is over.

    Raises:
        Cancelled: The user asked to stop.
        TimeoutError: It took too long.
    """
    kept = (*_KEPT, *_NETWORK) if network else _KEPT
    environment = {name: value for name, value in os.environ.items() if name.upper() in kept}
    # Whatever it wants to remember goes where the caller cleans up.
    environment.update(HOME=str(folder), USERPROFILE=str(folder), XDG_CACHE_HOME=str(folder), PYTHONUTF8="1")
    environment.update(extra or {})
    kwargs = child_popen_kwargs()
    if sys.platform != "win32":
        kwargs["start_new_session"] = True  # so that its children can be ended with it
    with open(log, "wb") as output:
        process = subprocess.Popen(
            list(command), cwd=folder, env=environment, stdin=subprocess.DEVNULL, stdout=output,
            stderr=subprocess.STDOUT, **kwargs,
        )
        job = bind_child_lifetime(process)
        deadline = time.monotonic() + timeout_s
        try:
            while True:
                try:
                    return process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    if is_cancelled():
                        raise Cancelled("Stopped by the user.") from None
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"{Path(command[0]).name} took longer than {timeout_s:g} s.") from None
        finally:
            if process.poll() is None:
                _end(process)
            if job is not None:
                job.close()


def _end(process: "subprocess.Popen[bytes]") -> None:
    import signal

    if sys.platform == "win32":
        kill_pid(process.pid)
    else:
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, number)
            except (ProcessLookupError, PermissionError):
                break
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                continue
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning("Process %d did not end.", process.pid)


# ------------------------------------------------------------- installing


def _certificates() -> ssl.SSLContext:
    context = ssl.create_default_context()
    try:
        import certifi  # the packaged app finds no other certificates on some systems

        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return context


def _download(what: Download, target: Path) -> None:
    """Fetch a file and make sure that it is the expected one."""
    request = urllib.request.Request(what.url, headers={"User-Agent": "KiAssist"})
    digest, size = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(request, timeout=60, context=_certificates()) as answer, open(target, "wb") as file:
            while chunk := answer.read(_CHUNK):
                if is_cancelled():
                    raise Cancelled("Stopped by the user.")
                size += len(chunk)
                if size > what.size:
                    break
                digest.update(chunk)
                file.write(chunk)
    except (OSError, ValueError) as exc:
        raise KiCadError(f"The download from {what.url.split('/')[2]} failed: {exc}") from exc
    if size != what.size or digest.hexdigest() != what.sha256:
        raise KiCadError(
            f"{what.url.rsplit('/', 1)[-1]} is not the file that KiAssist knows. Nothing of it was installed."
        )


def _unpack(archive: Path, folder: Path) -> None:
    """Unpack *archive* below *folder*, and nothing beside it."""
    folder.mkdir(parents=True, exist_ok=True)
    root = folder.resolve()
    if archive.suffix != ".zip":
        with tarfile.open(archive, "r:gz") as packed:
            packed.extractall(root, filter="data")
        return
    with zipfile.ZipFile(archive) as packed:
        entries = packed.infolist()
        if sum(entry.file_size for entry in entries) > _MOST_UNPACKED:
            raise KiCadError(f"{archive.name} is far larger than expected.")
        for entry in entries:
            if not (root / entry.filename).resolve().is_relative_to(root):
                raise KiCadError(f"{archive.name} has a file with an unsafe path.")
        packed.extractall(root)


def _last_lines(log: Path, count: int = 4) -> str:
    lines = [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    return " ".join(lines[-count:])[:600]


_installing = threading.Lock()


def install_router() -> Dict[str, Any]:
    """Download and install the router; takes a minute or two.

    Only call this when the user has agreed: it downloads programs.
    """
    if find_router():
        return {**router_status(), "note": "It was already installed."}
    if _platform() not in _PLATFORMS:
        raise KiCadError(
            f"{ROUTER_NAME} is not made for this computer ({' '.join(_platform())}). There is no other router in KiAssist."
        )
    if not _installing.acquire(blocking=False):
        raise KiCadError("The router is being installed already.")
    root = router_folder()
    staging = root / f".new-{uuid.uuid4().hex[:8]}"
    try:
        staging.mkdir(parents=True)
        _fill(staging)
        final = root / ROUTER_VERSION
        shutil.rmtree(final, ignore_errors=True)  # an incomplete one
        os.replace(staging, final)
    except OSError as exc:
        raise KiCadError(f"The router could not be installed: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        _installing.release()
    for older in root.iterdir():
        if older.is_dir() and older.name != ROUTER_VERSION and not older.name.startswith("."):
            shutil.rmtree(older, ignore_errors=True)
    return {**router_status(), "note": "The board edit route works now."}


def _fill(folder: Path) -> None:
    python_download, compiled = _PLATFORMS[_platform()]
    for what, name in ((_ROUTER, "router.zip"), (python_download, "python.tar.gz")):
        archive = folder / name
        say(f"Downloading {'the router' if what is _ROUTER else 'Python for it'}, {what.size / 1e6:.0f} MB")
        _download(what, archive)
        _unpack(archive, folder)
        archive.unlink()

    # The release has the compiled part for every platform, under other names than it is imported by.
    parts = folder / "plugins" / "rust_router"
    shutil.copyfile(parts / compiled, parts / ("grid_router.pyd" if sys.platform == "win32" else "grid_router.so"))

    python, log, home = _python_of(folder), folder / "install.log", folder / "home"
    home.mkdir()
    say("Installing its packages")
    wanted = folder / "packages.txt"
    wanted.write_text(_PACKAGES, encoding="utf-8")
    try:
        code = run_program(
            [
                str(python), "-I", "-m", "pip", "--isolated", "install", "--require-hashes", "--only-binary=:all:",
                "--no-deps", "--no-input", "--no-cache-dir", "--disable-pip-version-check", "-r", str(wanted),
            ],
            log=log, folder=home, timeout_s=_PIP_TIMEOUT_S, network=True,
        )
        if code:
            raise KiCadError(f"The packages of the router could not be installed. {_last_lines(log)}")
        check = "import sys; sys.path.insert(0, sys.argv[1]); import grid_router, numpy, scipy.spatial, shapely"
        code = run_program([str(python), "-I", "-c", check, str(parts)], log=log, folder=home, timeout_s=120)
        if code:
            raise KiCadError(f"The router does not run on this computer. {_last_lines(log)}")
    except TimeoutError as exc:
        raise KiCadError(f"The router could not be installed: {exc}") from exc
    shutil.rmtree(home, ignore_errors=True)
    (folder / _MANIFEST).write_text(
        json.dumps({"name": ROUTER_NAME, "version": ROUTER_VERSION, "installed_at": round(time.time())}), encoding="utf-8",
    )


def remove_router() -> Dict[str, Any]:
    """Delete the router with everything that was installed for it."""
    with _installing:
        shutil.rmtree(router_folder(), ignore_errors=True)
    return router_status()
