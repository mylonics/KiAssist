"""Install and locate the upstream llama.cpp ``llama-server`` binary.

KiAssist runs local GGUF models (Gemma 4) through the official
`llama.cpp <https://github.com/ggml-org/llama.cpp>`_ ``llama-server``
executable.  Pre-built binaries are published for every llama.cpp build as
GitHub release assets named::

    llama-<build>-bin-<platform>-<backend>-<arch>.{zip,tar.gz}

plus ``cudart-*`` archives holding the CUDA runtime libraries for the CUDA
builds.  This module picks the right asset(s) for the current machine,
downloads and extracts them into ``~/.kiassist/llama.cpp/<build>-<backend>/``
and resolves the binary at runtime.

Binary resolution order (:meth:`EngineManager.find_server_binary`):

1. ``KIASSIST_LLAMA_SERVER`` environment variable (explicit path).
2. An engine installed by KiAssist (``engine.json`` manifest).
3. ``llama-server`` on ``PATH``.

The build tag is pinned (:data:`LLAMA_CPP_BUILD`) so installs are
reproducible; bump it deliberately after checking the asset names still
match :func:`plan_assets`.

Command-line usage (used by the setup scripts)::

    python -m kiassist_utils.llama_engine status
    python -m kiassist_utils.llama_engine install [--backend auto|cpu|vulkan|cuda|metal]
"""

from __future__ import annotations

import ctypes.util
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config_store import kiassist_home

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

#: Pinned llama.cpp build.  Asset names in :func:`plan_assets` were verified
#: against this tag.
LLAMA_CPP_BUILD = "b11256"

_RELEASE_URL = "https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{asset}"


_MANIFEST_NAME = "engine.json"

BACKENDS: Tuple[str, ...] = ("auto", "cpu", "vulkan", "cuda", "metal")

# CUDA runtime versions published per (platform, arch), newest first.
_CUDA_VERSIONS: Dict[Tuple[str, str], List[str]] = {
    ("win", "x64"): ["13.4", "12.4"],
    ("win", "arm64"): ["13.4"],
    ("ubuntu", "x64"): ["13.4", "12.8"],
    ("ubuntu", "arm64"): ["13.4"],
}

_USER_AGENT = "KiAssist-llama-engine/1.0"


class EngineError(RuntimeError):
    """Raised when no suitable llama.cpp build exists for this machine."""


# ---------------------------------------------------------------------------
# Hardware / platform detection
# ---------------------------------------------------------------------------

@dataclass
class GpuInfo:
    """What we know about the local GPU(s)."""

    nvidia: bool = False
    nvidia_name: str = ""
    #: Highest CUDA version the installed NVIDIA driver supports, e.g. (13, 2).
    cuda_driver_version: Optional[Tuple[int, int]] = None
    vulkan: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["cuda_driver_version"] = (
            ".".join(str(p) for p in self.cuda_driver_version)
            if self.cuda_driver_version else None
        )
        return d


def _run_quiet(cmd: List[str], timeout: float = 10) -> Optional[str]:
    kwargs: Dict[str, Any] = {"capture_output": True, "text": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    try:
        result = subprocess.run(cmd, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def detect_gpu() -> GpuInfo:
    """Probe for an NVIDIA driver (via ``nvidia-smi``) and a Vulkan loader."""
    info = GpuInfo()
    out = _run_quiet(["nvidia-smi"])
    if out:
        info.nvidia = True
        m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", out)
        if m:
            info.cuda_driver_version = (int(m.group(1)), int(m.group(2)))
        names = _run_quiet(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"])
        if names:
            info.nvidia_name = names.strip().splitlines()[0].strip()
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        info.vulkan = (Path(system_root) / "System32" / "vulkan-1.dll").is_file()
    elif sys.platform.startswith("linux"):
        info.vulkan = ctypes.util.find_library("vulkan") is not None
    return info


def platform_key() -> Tuple[str, str]:
    """Return ``(platform, arch)`` using llama.cpp's asset vocabulary."""
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if sys.platform == "win32":
        return "win", arch
    if sys.platform == "darwin":
        return "macos", arch
    return "ubuntu", arch


def _pick_cuda_version(plat: str, arch: str, gpu: GpuInfo) -> Optional[str]:
    """Return the newest published CUDA build the driver can run."""
    candidates = _CUDA_VERSIONS.get((plat, arch), [])
    if not gpu.cuda_driver_version:
        return None
    for ver in candidates:
        major, minor = (int(x) for x in ver.split("."))
        if (major, minor) <= gpu.cuda_driver_version:
            return ver
    return None


def resolve_backend(
    preferred: str = "auto",
    gpu: Optional[GpuInfo] = None,
    plat: Optional[Tuple[str, str]] = None,
) -> str:
    """Map a user preference (``auto`` or explicit) to a concrete backend."""
    plat_name, arch = plat or platform_key()
    if plat_name == "macos":
        return "metal"  # macOS builds always include Metal (and CPU)
    preferred = (preferred or "auto").lower()
    if preferred not in BACKENDS:
        raise EngineError(f"Unknown backend {preferred!r}; choose one of {', '.join(BACKENDS)}.")
    if preferred == "metal":
        raise EngineError("The Metal backend is only available on macOS.")
    if preferred != "auto":
        return preferred
    gpu = gpu or detect_gpu()
    if gpu.nvidia and _pick_cuda_version(plat_name, arch, gpu):
        return "cuda"
    if gpu.vulkan and arch == "x64":
        return "vulkan"
    return "cpu"


def plan_assets(
    backend: str,
    build: str = LLAMA_CPP_BUILD,
    plat: Optional[Tuple[str, str]] = None,
    gpu: Optional[GpuInfo] = None,
) -> List[str]:
    """Return the release asset file names needed for *backend*.

    Raises:
        EngineError: when the combination is not published upstream.
    """
    plat_name, arch = plat or platform_key()
    ext = "zip" if plat_name == "win" else "tar.gz"
    prefix = f"llama-{build}-bin"

    if plat_name == "macos":
        return [f"{prefix}-macos-{arch}.{ext}"]

    if backend == "cpu":
        if plat_name == "win":
            return [f"{prefix}-win-cpu-{arch}.{ext}"]
        return [f"{prefix}-ubuntu-{arch}.{ext}"]

    if backend == "vulkan":
        if plat_name == "win" and arch != "x64":
            raise EngineError("Vulkan builds are only published for x64 Windows.")
        return [f"{prefix}-{plat_name}-vulkan-{arch}.{ext}"]

    if backend == "cuda":
        ver = _pick_cuda_version(plat_name, arch, gpu or detect_gpu())
        if ver is None:
            raise EngineError(
                "No CUDA build matches this NVIDIA driver. Update the driver, "
                "or choose the Vulkan or CPU backend."
            )
        main = f"{prefix}-{plat_name}-cuda-{ver}-{arch}.{ext}"
        if plat_name == "win":
            runtime = f"cudart-llama-bin-win-cuda-{ver}-{arch}.zip"
        else:
            runtime = f"cudart-{prefix}-ubuntu-cuda-{ver}-{arch}.tar.gz"
        return [main, runtime]

    raise EngineError(f"Backend {backend!r} is not available on {plat_name}.")


def server_binary_name() -> str:
    return "llama-server.exe" if sys.platform == "win32" else "llama-server"


# ---------------------------------------------------------------------------
# Install progress
# ---------------------------------------------------------------------------

@dataclass
class InstallProgress:
    status: str = "idle"  # idle | downloading | extracting | completed | error | cancelled
    backend: str = ""
    build: str = ""
    asset: str = ""
    asset_index: int = 0
    asset_count: int = 0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_bytes_per_sec: float = 0.0
    error: str = ""
    assets: List[str] = field(default_factory=list)

    @property
    def percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, self.downloaded_bytes * 100.0 / self.total_bytes)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["percent"] = round(self.percent, 1)
        return d


class _Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# Safe archive extraction
# ---------------------------------------------------------------------------

def _extract_archive(archive: Path, dest: Path) -> None:
    """Extract *archive* into *dest*, refusing paths that escape *dest*."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                target = (dest / member.filename).resolve()
                if target != root and root not in target.parents:
                    raise EngineError(f"Unsafe path in archive: {member.filename}")
            zf.extractall(dest)
    else:
        with tarfile.open(archive, "r:*") as tf:
            # The "data" filter rejects absolute paths, traversal and
            # links pointing outside *dest*.
            tf.extractall(dest, filter="data")


def _find_binary_dir(root: Path) -> Optional[Path]:
    name = server_binary_name()
    for path in sorted(root.rglob(name), key=lambda p: len(p.parts)):
        if path.is_file():
            return path.parent
    return None


def _merge_runtime_libraries(root: Path, bin_dir: Path) -> None:
    """Copy shared libraries found outside *bin_dir* next to the binary.

    The CUDA runtime archive extracts separately from the main archive; the
    DLLs / ``.so`` files have to sit beside ``llama-server`` to be found.
    """
    patterns = ("*.dll",) if sys.platform == "win32" else ("*.so", "*.so.*", "*.dylib")
    for pattern in patterns:
        for lib in root.rglob(pattern):
            if lib.parent == bin_dir or not lib.is_file():
                continue
            target = bin_dir / lib.name
            if not target.exists():
                shutil.copy2(lib, target)


# ---------------------------------------------------------------------------
# Engine manager
# ---------------------------------------------------------------------------

class EngineManager:
    """Locate, install and describe the ``llama-server`` engine.

    Thread-safe; installs run on a background thread and report progress via
    :meth:`get_install_progress`.
    """

    def __init__(self, root: Optional[Path] = None, build: str = LLAMA_CPP_BUILD,
                 changed: Callable[[], None] = lambda: None) -> None:
        self._changed = changed  # called when an engine was installed
        default_root = os.environ.get("KIASSIST_ENGINE_DIR") or (kiassist_home() / "llama.cpp")
        self._root = Path(root or default_root)
        self._build = build
        self._lock = threading.Lock()
        self._progress = InstallProgress()
        self._thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._gpu: Optional[GpuInfo] = None

    # -- discovery -------------------------------------------------------

    @property
    def root(self) -> Path:
        return self._root

    @property
    def build(self) -> str:
        return self._build

    def gpu_info(self, refresh: bool = False) -> GpuInfo:
        if self._gpu is None or refresh:
            self._gpu = detect_gpu()
        return self._gpu

    def installed_engines(self) -> List[Dict[str, Any]]:
        """Return manifests of every engine installed under the root."""
        engines: List[Dict[str, Any]] = []
        if not self._root.is_dir():
            return engines
        for manifest in self._root.glob(f"*/{_MANIFEST_NAME}"):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            binary = manifest.parent / data.get("binary", server_binary_name())
            if binary.is_file():
                data["binary_path"] = str(binary)
                data["dir"] = str(manifest.parent)
                engines.append(data)
        engines.sort(key=lambda d: d.get("installed_at", 0), reverse=True)
        return engines

    def find_server_binary(self, backend: Optional[str] = None) -> Optional[Tuple[Path, str]]:
        """Return ``(path, source)`` for the binary to launch, or ``None``.

        *backend* (a concrete backend name) prefers an installed engine of
        that flavour when several are installed.
        """
        env = os.environ.get("KIASSIST_LLAMA_SERVER")
        if env and Path(env).is_file():
            return Path(env), "env"
        engines = self.installed_engines()
        if backend:
            for eng in engines:
                if eng.get("backend") == backend:
                    return Path(eng["binary_path"]), "installed"
        if engines:
            return Path(engines[0]["binary_path"]), "installed"
        on_path = shutil.which("llama-server")
        if on_path:
            return Path(on_path), "path"
        return None

    def status(self, preferred_backend: str = "auto") -> Dict[str, Any]:
        """Describe the installed engine and what an install would fetch."""
        gpu = self.gpu_info()
        try:
            recommended = resolve_backend(preferred_backend, gpu)
            assets = plan_assets(recommended, self._build, gpu=gpu)
            plan_error = ""
        except EngineError as exc:
            recommended, assets, plan_error = "", [], str(exc)
        found = self.find_server_binary(recommended or None)
        installed = self.installed_engines()
        active = None
        if found:
            path, source = found
            active = {"binary": str(path), "source": source}
            for eng in installed:
                if eng["binary_path"] == str(path):
                    active.update(build=eng.get("build"), backend=eng.get("backend"))
                    break
        with self._lock:
            progress = self._progress.to_dict()
        return {
            "installed": found is not None,
            "active": active,
            "engines": [
                {k: e.get(k) for k in ("build", "backend", "dir", "installed_at")}
                for e in installed
            ],
            "pinned_build": self._build,
            "preferred_backend": preferred_backend,
            "recommended_backend": recommended,
            "planned_assets": assets,
            "plan_error": plan_error,
            "update_available": bool(
                active and active.get("build") and active.get("build") != self._build
            ),
            "gpu": gpu.to_dict(),
            "platform": "-".join(platform_key()),
            "install": progress,
        }

    # -- install ---------------------------------------------------------

    def install(self, backend: str = "auto") -> Dict[str, Any]:
        """Start downloading and installing an engine in the background."""
        try:
            concrete = resolve_backend(backend, self.gpu_info())
            assets = plan_assets(concrete, self._build, gpu=self.gpu_info())
        except EngineError as exc:
            return {"success": False, "error": str(exc)}
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return {"success": False, "error": "An engine install is already in progress."}
            self._cancel.clear()
            self._progress = InstallProgress(
                status="downloading", backend=concrete, build=self._build,
                asset_count=len(assets), assets=list(assets),
            )
            self._thread = threading.Thread(
                target=self._install_worker, args=(concrete, assets),
                daemon=True, name="llama-engine-install",
            )
            self._thread.start()
        return {"success": True, "backend": concrete, "assets": assets}

    def install_blocking(
        self,
        backend: str = "auto",
        on_progress: Optional[Callable[[InstallProgress], None]] = None,
        poll_interval: float = 0.5,
    ) -> Dict[str, Any]:
        """Install synchronously (for the CLI / setup scripts)."""
        start = self.install(backend)
        if not start.get("success"):
            return start
        assert self._thread is not None
        while self._thread.is_alive():
            self._thread.join(poll_interval)
            if on_progress:
                with self._lock:
                    on_progress(self._progress)
        with self._lock:
            prog = self._progress
        if prog.status == "completed":
            return {"success": True, "backend": prog.backend}
        return {"success": False, "error": prog.error or prog.status}

    def cancel_install(self) -> Dict[str, Any]:
        self._cancel.set()
        return {"success": True}

    def get_install_progress(self) -> Dict[str, Any]:
        with self._lock:
            return self._progress.to_dict()

    def uninstall(self, backend: Optional[str] = None) -> Dict[str, Any]:
        """Delete installed engines (all, or only those for *backend*)."""
        removed = 0
        for eng in self.installed_engines():
            if backend and eng.get("backend") != backend:
                continue
            shutil.rmtree(eng["dir"], ignore_errors=True)
            removed += 1
        return {"success": True, "removed": removed}

    def _set_progress(self, **kwargs: Any) -> None:
        with self._lock:
            for key, value in kwargs.items():
                setattr(self._progress, key, value)

    def _download(self, url: str, dest: Path) -> None:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=60) as resp:
            length = int(resp.headers.get("Content-Length", 0) or 0)
            if length:
                with self._lock:
                    self._progress.total_bytes += length
            tmp = dest.with_suffix(dest.suffix + ".part")
            done = 0
            with open(tmp, "wb") as fh:
                while True:
                    if self._cancel.is_set():
                        raise _Cancelled()
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    elapsed = max(time.monotonic() - started, 1e-6)
                    with self._lock:
                        self._progress.downloaded_bytes += len(chunk)
                        self._progress.speed_bytes_per_sec = done / elapsed
            os.replace(tmp, dest)

    def _install_worker(self, backend: str, assets: List[str]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        downloads = self._root / "_downloads"
        downloads.mkdir(exist_ok=True)
        staging = self._root / f".staging-{uuid.uuid4().hex[:8]}"
        final = self._root / f"{self._build}-{backend}"
        try:
            archives: List[Path] = []
            for idx, asset in enumerate(assets, start=1):
                self._set_progress(status="downloading", asset=asset, asset_index=idx)
                target = downloads / asset
                if not target.is_file():
                    url = _RELEASE_URL.format(tag=self._build, asset=asset)
                    logger.info("Downloading llama.cpp asset %s", url)
                    self._download(url, target)
                archives.append(target)

            self._set_progress(status="extracting")
            for archive in archives:
                if self._cancel.is_set():
                    raise _Cancelled()
                _extract_archive(archive, staging)

            bin_dir = _find_binary_dir(staging)
            if bin_dir is None:
                raise EngineError(f"{server_binary_name()} not found in the downloaded archive.")
            _merge_runtime_libraries(staging, bin_dir)
            binary = bin_dir / server_binary_name()
            if sys.platform != "win32":
                binary.chmod(binary.stat().st_mode | 0o755)

            manifest = {
                "build": self._build,
                "backend": backend,
                "binary": str(binary.relative_to(staging)),
                "assets": assets,
                "installed_at": time.time(),
            }
            (staging / _MANIFEST_NAME).write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            if final.exists():
                shutil.rmtree(final)
            os.replace(staging, final)
            for archive in archives:
                archive.unlink(missing_ok=True)
            self._set_progress(status="completed")
            logger.info("Installed llama.cpp %s (%s) to %s", self._build, backend, final)
            self._changed()
        except _Cancelled:
            self._set_progress(status="cancelled")
            for part in downloads.glob("*.part"):
                part.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            logger.error("llama.cpp engine install failed: %s", exc, exc_info=True)
            self._set_progress(status="error", error=str(exc))
        finally:
            shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Manage KiAssist's llama.cpp engine")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show the installed engine and the recommended backend")
    inst = sub.add_parser("install", help="Download and install llama-server")
    inst.add_argument("--backend", default="auto", choices=BACKENDS)
    args = parser.parse_args(argv)

    mgr = EngineManager()
    if args.cmd == "status":
        print(json.dumps(mgr.status(), indent=2))
        return 0

    last = [-1.0]

    def _report(p: InstallProgress) -> None:
        if p.percent - last[0] >= 5 or p.status != "downloading":
            last[0] = p.percent
            print(f"  [{p.status}] {p.asset} {p.percent:5.1f}%", flush=True)

    print(f"Installing llama.cpp {mgr.build} ({args.backend}) into {mgr.root} ...")
    result = mgr.install_blocking(args.backend, on_progress=_report)
    if result.get("success"):
        print(f"Installed llama-server ({result['backend']}).")
        return 0
    print(f"ERROR: {result.get('error')}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
