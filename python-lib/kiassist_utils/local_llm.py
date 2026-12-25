"""Local LLM model manager for downloading and serving Gemma 4 GGUF models.

This module provides:

* Discovery of available Gemma 4 model variants from Hugging Face Hub.
* Download management with progress tracking.
* Lifecycle control for the upstream llama.cpp ``llama-server`` binary
  (installed via :mod:`kiassist_utils.llama_engine`), which exposes an
  OpenAI-compatible ``/v1`` API with native tool calling so
  :class:`~kiassist_utils.ai.ollama.OllamaProvider` can connect seamlessly.

Models are downloaded from Hugging Face (public GGUF repos) and stored
under ``~/.kiassist/models/`` by default.  The storage directory can be
overridden via the ``KIASSIST_MODELS_DIR`` environment variable.

Usage example::

    from kiassist_utils.local_llm import LocalModelManager

    mgr = LocalModelManager()

    # List what's available
    for m in mgr.get_available_models():
        print(m["id"], m["size_label"], m["downloaded"])

    # Download a model (blocks, updates progress)
    mgr.download_model("gemma4-4b-q4_k_m")

    # Start serving
    mgr.start_server("gemma4-4b-q4_k_m")
    print(mgr.get_server_status())  # {"running": True, "url": "...", ...}

    # Stop when done
    mgr.stop_server()
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config_store import kiassist_home
from .llama_engine import EngineManager
from .proc_utils import (
    bind_child_lifetime,
    child_popen_kwargs,
    find_listening_pid,
    kill_pid,
    pid_alive,
    process_name,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _default_models_dir() -> Path:
    """``$KIASSIST_MODELS_DIR`` or ``<kiassist home>/models``."""
    override = os.environ.get("KIASSIST_MODELS_DIR")
    return Path(override) if override else kiassist_home() / "models"

# Hugging Face Hub base URL for resolving model downloads.
# Models are fetched from: https://huggingface.co/{repo_id}/resolve/main/{filename}
_HF_BASE_URL = "https://huggingface.co"

# Preferred port for llama-server (a free port is used if it is taken)
_DEFAULT_SERVER_PORT = 8741

# Default context size.  KiCad's tools alone take ~6K tokens, so
# anything much smaller leaves no room for the conversation.
_DEFAULT_N_CTX = 32_768

# Smallest context llama.cpp's --fit may shrink to when memory is tight.
_MIN_FIT_CTX = 8_192

# Records the running server (pid/model/port/n_ctx) for adoption after a
# crash or restart.
_SERVER_INFO_FILE = "server.json"

# How often to poll download progress (bytes between updates)
_PROGRESS_UPDATE_INTERVAL = 1024 * 1024  # 1 MiB


# ---------------------------------------------------------------------------
# Model variant definitions
# ---------------------------------------------------------------------------

# These define the *known* Gemma 4 model variants that KiAssist can download
# and serve.  Each entry points to a public GGUF file on Hugging Face Hub.
# Additional variants discovered at runtime in the models directory are merged in.

_KNOWN_MODEL_VARIANTS: List[Dict[str, Any]] = [
    {
        "id": "gemma4-e2b-q4_k_m",
        "name": "Gemma 4 E2B (Q4_K_M)",
        "filename": "google_gemma-4-E2B-it-Q4_K_M.gguf",
        "hf_repo": "bartowski/google_gemma-4-E2B-it-GGUF",
        "size_label": "~3.5 GB",
        "size_bytes": 3_462_673_376,
        "description": "Smallest variant (5B params) — fast, low memory. Good for quick prototyping.",
        "context_window": 32_768,
        "n_layers": 34,
        "n_vocab": 262_144,
    },
    {
        "id": "gemma4-e4b-q4_k_m",
        "name": "Gemma 4 E4B (Q4_K_M)",
        "filename": "google_gemma-4-E4B-it-Q4_K_M.gguf",
        "hf_repo": "bartowski/google_gemma-4-E4B-it-GGUF",
        "size_label": "~5.4 GB",
        "size_bytes": 5_405_163_520,
        "description": "Balanced quality and speed (8B params) — recommended for most use cases.",
        "context_window": 32_768,
        "n_layers": 34,
        "n_vocab": 262_144,
    },
    {
        "id": "gemma4-26b-a4b-q4_k_m",
        "name": "Gemma 4 26B-A4B (Q4_K_M)",
        "filename": "google_gemma-4-26B-A4B-it-Q4_K_M.gguf",
        "hf_repo": "bartowski/google_gemma-4-26B-A4B-it-GGUF",
        "size_label": "~17.0 GB",
        "size_bytes": 17_035_033_216,
        "description": "MoE variant (25B params, 4B active) — strong quality, efficient inference.",
        "context_window": 32_768,
        "n_layers": 30,
        "n_vocab": 262_144,
    },
    {
        "id": "gemma4-31b-q4_k_m",
        "name": "Gemma 4 31B (Q4_K_M)",
        "filename": "google_gemma-4-31B-it-Q4_K_M.gguf",
        "hf_repo": "bartowski/google_gemma-4-31B-it-GGUF",
        "size_label": "~19.6 GB",
        "size_bytes": 19_598_483_328,
        "description": "Largest variant (31B params) — best quality, requires 24+ GB RAM.",
        "context_window": 32_768,
        "n_layers": 46,
        "n_vocab": 262_144,
    },
]


# ---------------------------------------------------------------------------
# Download progress tracking
# ---------------------------------------------------------------------------

@dataclass
class DownloadProgress:
    """Tracks the progress of a model download."""

    model_id: str = ""
    filename: str = ""
    total_bytes: int = 0
    downloaded_bytes: int = 0
    speed_bytes_per_sec: float = 0.0
    eta_seconds: float = 0.0
    status: str = "idle"  # idle | downloading | completed | error | cancelled
    error: str = ""

    @property
    def percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.downloaded_bytes / self.total_bytes) * 100)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["percent"] = round(self.percent, 1)
        return d


# ---------------------------------------------------------------------------
# Local Model Manager
# ---------------------------------------------------------------------------

class LocalModelManager:
    """Manages downloading, storing, and serving local Gemma 4 GGUF models.

    Thread-safe.  All public methods are safe to call from any thread.
    """

    def __init__(
        self,
        models_dir: Optional[Path] = None,
        server_port: int = _DEFAULT_SERVER_PORT,
        engine: Optional[EngineManager] = None,
        log_dir: Optional[Path] = None,
        changed: Callable[[], None] = lambda: None,  # a model was downloaded or deleted
    ) -> None:
        self._changed = changed
        self._models_dir = Path(models_dir) if models_dir else _default_models_dir()
        self._server_port = server_port
        self._engine = engine or EngineManager()
        self._preferred_backend = "auto"
        self._log_dir = Path(log_dir) if log_dir else self._models_dir.parent / "logs"

        # Ensure models directory exists
        self._models_dir.mkdir(parents=True, exist_ok=True)

        # Download state
        self._download_lock = threading.Lock()
        self._download_progress = DownloadProgress()
        self._download_thread: Optional[threading.Thread] = None
        self._download_cancel = threading.Event()

        # Server state.  ``_state`` is one of stopped / starting / running.
        # All fields are guarded by ``_server_lock``; the lock is never held
        # while waiting for a model to load.
        self._server_lock = threading.Lock()
        self._state = "stopped"
        self._starting_model_id: Optional[str] = None
        self._start_done = threading.Event()
        self._start_done.set()
        self._server_process: Optional[subprocess.Popen] = None
        self._server_job: Any = None
        self._adopted_pid: Optional[int] = None
        self._server_model_id: Optional[str] = None
        self._server_port_active = server_port
        self._server_log_file: Optional[Path] = None
        self._last_log_file: Optional[Path] = None
        self._requested_n_ctx: Optional[int] = None
        # Effective context size reported by the server (GET /props); may
        # be smaller than requested when --fit shrinks it to fit memory.
        self._server_n_ctx: Optional[int] = None
        self._stray_cache: tuple = (0.0, None)
        # Error from the most recent failed start (shown by the UI, which
        # starts servers asynchronously and polls get_server_status()).
        self._last_error: Optional[str] = None

    # ------------------------------------------------------------------
    # Model discovery
    # ------------------------------------------------------------------

    def get_available_models(self) -> List[Dict[str, Any]]:
        """Return all known model variants with download status.

        Each entry contains:

        * ``id`` – unique identifier (e.g. ``"gemma4-4b-q4_k_m"``)
        * ``name`` – human-readable name
        * ``filename`` – GGUF filename on disk / in the release
        * ``size_label`` – human-readable size string
        * ``description`` – one-liner describing the variant
        * ``downloaded`` – whether the file exists locally
        * ``path`` – full path to the local file (may not exist yet)

        This merges the built-in variant list with any extra models
        discovered in the models directory.
        """
        models: List[Dict[str, Any]] = []

        for variant in _KNOWN_MODEL_VARIANTS:
            entry = dict(variant)
            local_path = self._models_dir / variant["filename"]
            entry["downloaded"] = local_path.is_file()
            entry["path"] = str(local_path)
            models.append(entry)

        # Also discover any extra .gguf files in the models directory that
        # are not part of the known variants
        known_filenames = {v["filename"] for v in _KNOWN_MODEL_VARIANTS}
        for gguf_file in sorted(self._models_dir.glob("*.gguf")):
            if gguf_file.name not in known_filenames:
                st = gguf_file.stat()
                models.append({
                    "id": gguf_file.stem,
                    "name": gguf_file.stem,
                    "filename": gguf_file.name,
                    "size_label": _human_readable_size(st.st_size),
                    "size_bytes": st.st_size,
                    "description": "Manually added model.",
                    "context_window": 32_768,
                    "hf_repo": "",
                    "downloaded": True,
                    "path": str(gguf_file),
                })

        return models

    def get_downloaded_models(self) -> List[Dict[str, Any]]:
        """Return only models that have been downloaded."""
        return [m for m in self.get_available_models() if m.get("downloaded")]

    def _find_variant(self, model_id: str) -> Optional[Dict[str, Any]]:
        """Look up a model variant by ID."""
        for v in _KNOWN_MODEL_VARIANTS:
            if v["id"] == model_id:
                return dict(v)
        # Check extra models on disk
        for gguf_file in self._models_dir.glob("*.gguf"):
            if gguf_file.stem == model_id:
                return {
                    "id": model_id,
                    "filename": gguf_file.name,
                    "hf_repo": "",
                }
        return None

    # ------------------------------------------------------------------
    # Hugging Face download URL resolution
    # ------------------------------------------------------------------

    def _resolve_download_url(self, variant: Dict[str, Any]) -> Optional[str]:
        """Resolve the download URL for a model variant from Hugging Face Hub.

        Uses the standard HF ``/resolve/main/`` endpoint which works for
        public repos without authentication and is backed by a global CDN.

        Returns:
            Direct download URL, or ``None`` if ``hf_repo`` is empty.
        """
        hf_repo = variant.get("hf_repo", "")
        filename = variant["filename"]

        if not hf_repo:
            logger.warning("No hf_repo configured for variant %r", variant.get("id"))
            return None

        url = f"{_HF_BASE_URL}/{hf_repo}/resolve/main/{filename}"
        return url

    # ------------------------------------------------------------------
    # Download management
    # ------------------------------------------------------------------

    def download_model(
        self,
        model_id: str,
        progress_callback: Optional[Callable[[DownloadProgress], None]] = None,
    ) -> Dict[str, Any]:
        """Start downloading a model variant in the background.

        Args:
            model_id: The variant ID to download.
            progress_callback: Optional callback invoked periodically with
                :class:`DownloadProgress`.

        Returns:
            Result dict with ``success`` and optional ``error``.
        """
        variant = self._find_variant(model_id)
        if not variant:
            return {"success": False, "error": f"Unknown model: {model_id}"}

        local_path = self._models_dir / variant["filename"]
        if local_path.is_file():
            return {"success": True, "message": "Model already downloaded."}

        with self._download_lock:
            if (
                self._download_thread is not None
                and self._download_thread.is_alive()
            ):
                return {
                    "success": False,
                    "error": "Another download is already in progress.",
                }

            self._download_cancel.clear()
            self._download_progress = DownloadProgress(
                model_id=model_id,
                filename=variant["filename"],
                total_bytes=variant.get("size_bytes", 0),
                status="downloading",
            )
            self._download_thread = threading.Thread(
                target=self._download_worker,
                args=(variant, local_path, progress_callback),
                daemon=True,
            )
            self._download_thread.start()

        return {"success": True, "message": "Download started."}

    def _download_worker(
        self,
        variant: Dict[str, Any],
        local_path: Path,
        callback: Optional[Callable[[DownloadProgress], None]],
    ) -> None:
        """Background worker that downloads a GGUF file."""
        url = self._resolve_download_url(variant)
        if not url:
            self._download_progress.status = "error"
            self._download_progress.error = "Could not resolve download URL."
            return

        tmp_path = local_path.with_suffix(".gguf.part")
        start_time = time.monotonic()

        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=30) as resp:
                total = int(resp.headers.get("Content-Length", 0))
                if total > 0:
                    self._download_progress.total_bytes = total

                downloaded = 0
                last_update = 0

                with open(tmp_path, "wb") as f:
                    while True:
                        if self._download_cancel.is_set():
                            self._download_progress.status = "cancelled"
                            tmp_path.unlink(missing_ok=True)
                            return

                        chunk = resp.read(64 * 1024)  # 64 KiB chunks
                        if not chunk:
                            break

                        f.write(chunk)
                        downloaded += len(chunk)

                        # Update progress
                        self._download_progress.downloaded_bytes = downloaded
                        elapsed = time.monotonic() - start_time
                        if elapsed > 0:
                            speed = downloaded / elapsed
                            self._download_progress.speed_bytes_per_sec = speed
                            if speed > 0 and total > 0:
                                remaining = total - downloaded
                                self._download_progress.eta_seconds = (
                                    remaining / speed
                                )

                        # Invoke callback periodically
                        if callback and (downloaded - last_update) >= _PROGRESS_UPDATE_INTERVAL:
                            last_update = downloaded
                            callback(self._download_progress)

            # Rename tmp -> final
            shutil.move(str(tmp_path), str(local_path))
            self._download_progress.downloaded_bytes = (
                self._download_progress.total_bytes or downloaded
            )
            self._download_progress.status = "completed"
            if callback:
                callback(self._download_progress)

            logger.info("Downloaded model %s to %s", variant["id"], local_path)
            self._changed()

        except Exception as exc:
            self._download_progress.status = "error"
            self._download_progress.error = str(exc)
            tmp_path.unlink(missing_ok=True)
            logger.error("Download failed for %s: %s", variant["id"], exc)

    def cancel_download(self) -> Dict[str, Any]:
        """Cancel an in-progress download."""
        self._download_cancel.set()
        return {"success": True, "message": "Download cancellation requested."}

    def get_download_progress(self) -> Dict[str, Any]:
        """Return the current download progress."""
        return self._download_progress.to_dict()

    def delete_model(self, model_id: str) -> Dict[str, Any]:
        """Delete a downloaded model file.

        Args:
            model_id: The variant ID to delete.

        Returns:
            Result dict.
        """
        variant = self._find_variant(model_id)
        if not variant:
            return {"success": False, "error": f"Unknown model: {model_id}"}

        local_path = self._models_dir / variant["filename"]
        if not local_path.is_file():
            return {"success": False, "error": "Model file not found."}

        # Don't delete a model that's currently being served
        with self._server_lock:
            if self._server_model_id == model_id and self._server_process:
                return {
                    "success": False,
                    "error": "Cannot delete a model that is currently being served. Stop the server first.",
                }

        try:
            local_path.unlink()
            self._changed()
            return {"success": True}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Server lifecycle
    # ------------------------------------------------------------------

    @property
    def engine(self) -> EngineManager:
        """The llama.cpp engine manager used to locate ``llama-server``."""
        return self._engine

    def set_preferred_backend(self, backend: str) -> None:
        """Prefer an installed engine of *backend* flavour when launching."""
        self._preferred_backend = backend or "auto"

    @staticmethod
    def _is_port_in_use(port: int) -> bool:
        """Check whether *port* is already bound on localhost.

        Tries to bind rather than connect: on Windows a refused loopback
        connect() stalls for ~0.5 s, which made every status query slow.
        """
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                return True
            return False

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _timeout_for_model(self, variant: Dict[str, Any]) -> int:
        """Return a sensible startup timeout (seconds) based on model size."""
        size_bytes = variant.get("size_bytes", 0)
        if size_bytes > 15_000_000_000:  # >15 GB
            return 300
        if size_bytes > 5_000_000_000:   # >5 GB
            return 180
        return 120

    def _resolve_binary(self) -> Optional[Path]:
        backend = None
        if self._preferred_backend and self._preferred_backend != "auto":
            backend = self._preferred_backend
        found = self._engine.find_server_binary(backend)
        return found[0] if found else None

    def start_server(
        self,
        model_id: str,
        n_ctx: Optional[int] = None,
        n_gpu_layers: Optional[int] = None,
        _retry: bool = True,
    ) -> Dict[str, Any]:
        """Start ``llama-server`` for *model_id* and wait until it is ready.

        Only one model is served at a time; starting a different model stops
        the current one.  Concurrent calls for the same model share a single
        launch (the second caller waits for the first).  The server lock is
        *not* held while the model loads, so status queries stay responsive.

        Args:
            model_id: The variant ID to serve (must be downloaded).
            n_ctx: Context size in tokens.  ``None`` uses the default
                (32K, capped at the model's maximum); ``0`` lets llama.cpp's
                ``--fit`` pick the largest context that fits in memory.
            n_gpu_layers: Layers to offload.  ``None``/negative lets
                ``--fit`` decide.

        Returns:
            Result dict with ``url``, ``n_ctx`` and ``port`` on success.  On
            failure ``code`` may be ``"engine_missing"`` or
            ``"not_downloaded"``.
        """
        variant = self._find_variant(model_id)
        if not variant:
            return {"success": False, "error": f"Unknown model: {model_id}"}
        model_path = self._models_dir / variant["filename"]
        if not model_path.is_file():
            return {
                "success": False,
                "code": "not_downloaded",
                "error": f"Model not downloaded: {model_id}. Download it first.",
            }
        binary = self._resolve_binary()
        if binary is None:
            return {
                "success": False,
                "code": "engine_missing",
                "error": (
                    "The llama.cpp inference engine (llama-server) is not installed. "
                    "Install it in Settings, under Assistant."
                ),
            }

        with self._server_lock:
            if self._state == "starting":
                wait_for_other = True
            else:
                wait_for_other = False
                if (
                    self._state == "running"
                    and self._server_model_id == model_id
                    and self._server_alive_locked()
                    and (n_ctx is None or n_ctx == self._requested_n_ctx)
                ):
                    return self._ready_result_locked()
                self._stop_server_locked()
                self._state = "starting"
                self._starting_model_id = model_id
                self._start_done.clear()

        if wait_for_other:
            self._start_done.wait(self._timeout_for_model(variant) + 30)
            with self._server_lock:
                if self._state == "running" and self._server_model_id == model_id:
                    return self._ready_result_locked()
            if _retry:
                return self.start_server(model_id, n_ctx, n_gpu_layers, _retry=False)
            return {"success": False, "error": "Another model is still loading; try again."}

        result: Dict[str, Any] = {"success": False, "error": "Server start aborted."}
        try:
            result = self._launch(variant, model_path, binary, n_ctx, n_gpu_layers)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            logger.exception("Failed to launch llama-server")
            result = {"success": False, "error": str(exc)}
        finally:
            with self._server_lock:
                if not result.get("success"):
                    self._stop_server_locked()
                self._state = "running" if result.get("success") else "stopped"
                self._starting_model_id = None
                self._last_error = None if result.get("success") else result.get("error")
                self._start_done.set()
        return result

    def _launch(
        self,
        variant: Dict[str, Any],
        model_path: Path,
        binary: Path,
        n_ctx: Optional[int],
        n_gpu_layers: Optional[int],
    ) -> Dict[str, Any]:
        model_id = variant["id"]
        port = self._server_port
        if self._is_port_in_use(port):
            port = self._free_port()
            logger.info("Port %s busy; serving on %s instead.", self._server_port, port)

        requested_ctx = n_ctx
        if requested_ctx is None:
            requested_ctx = min(_DEFAULT_N_CTX, int(variant.get("context_window", _DEFAULT_N_CTX)))

        cmd = [
            str(binary),
            "-m", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--alias", model_id,
            "--parallel", "1",
            "--no-webui",
            "--jinja",
            "--flash-attn", "auto",
            "--fit", "on",
            "--fit-ctx", str(_MIN_FIT_CTX),
        ]
        if requested_ctx and requested_ctx > 0:
            cmd += ["--ctx-size", str(requested_ctx)]
        if n_gpu_layers is not None and n_gpu_layers >= 0:
            cmd += ["--n-gpu-layers", str(n_gpu_layers)]

        env = dict(os.environ)
        if sys.platform.startswith("linux"):
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                p for p in (str(binary.parent), env.get("LD_LIBRARY_PATH", "")) if p
            )

        self._log_dir.mkdir(parents=True, exist_ok=True)
        log_file = self._log_dir / "llama-server.log"
        logger.info("Starting llama-server: %s", " ".join(cmd))
        # Output goes to a file, never a pipe: a full pipe buffer would
        # block the server on Windows.
        with open(log_file, "w", encoding="utf-8", errors="replace") as log_fh:
            proc = subprocess.Popen(
                cmd,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(binary.parent),
                env=env,
                **child_popen_kwargs(),
            )
        job = bind_child_lifetime(proc)

        with self._server_lock:
            self._server_process = proc
            self._server_job = job
            self._server_port_active = port
            self._server_model_id = model_id
            self._server_log_file = log_file
            self._last_log_file = log_file
            self._requested_n_ctx = n_ctx

        timeout = self._timeout_for_model(variant)
        if not self._wait_for_server(proc, port, timeout):
            tail = self._read_server_stderr(max_lines=30)
            if proc.poll() is not None:
                reason = f"llama-server exited during startup (code {proc.returncode})."
            else:
                reason = f"llama-server did not become ready within {timeout} seconds."
            detail = f"\nServer log (last lines):\n{tail}" if tail else ""
            return {
                "success": False,
                "error": (
                    f"{reason} The model may not fit in memory; try a smaller "
                    f"context size or a smaller model.{detail}"
                ),
            }

        actual_ctx = self._query_n_ctx(port) or (requested_ctx if requested_ctx > 0 else None)
        with self._server_lock:
            self._server_n_ctx = actual_ctx
            self._write_server_info(proc.pid, model_id, actual_ctx, port, binary)
            return self._ready_result_locked()

    def _ready_result_locked(self) -> Dict[str, Any]:
        port = self._server_port_active
        return {
            "success": True,
            "url": f"http://127.0.0.1:{port}/v1",
            "model_id": self._server_model_id,
            "n_ctx": self._server_n_ctx,
            "port": port,
        }

    def _wait_for_server(self, proc: subprocess.Popen, port: int, timeout: float) -> bool:
        """Poll ``/health`` until it returns 200, the process dies or *timeout*."""
        url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                logger.error("llama-server exited early:\n%s", self._read_server_stderr())
                return False
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    if resp.status == 200:
                        return True
            except Exception:  # 503 while loading, or not listening yet
                pass
            time.sleep(0.5)
        logger.warning("llama-server not ready after %ss on port %s", timeout, port)
        return False

    @staticmethod
    def _query_n_ctx(port: int) -> Optional[int]:
        """Read the effective context size from ``GET /props``."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/props", timeout=5) as resp:
                props = json.loads(resp.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        settings = props.get("default_generation_settings") or {}
        for value in (settings.get("n_ctx"), props.get("n_ctx")):
            if isinstance(value, int) and value > 0:
                return value
        return None

    def _read_server_stderr(self, max_lines: int = 30) -> str:
        """Return up to *max_lines* of the most recent llama-server log."""
        log_file = self._server_log_file or self._last_log_file
        if not log_file or not log_file.is_file():
            return ""
        try:
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-max_lines:])
        except OSError:
            return ""

    # -- server bookkeeping (server.json) ---------------------------------

    @property
    def _server_info_path(self) -> Path:
        return self._models_dir / _SERVER_INFO_FILE

    def _write_server_info(
        self, pid: int, model_id: str, n_ctx: Optional[int], port: int, binary: Path,
    ) -> None:
        info = {
            "pid": pid, "model_id": model_id, "n_ctx": n_ctx, "port": port,
            "binary": str(binary), "started_at": time.time(),
        }
        try:
            self._server_info_path.write_text(json.dumps(info, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.debug("Could not write %s: %s", self._server_info_path, exc)

    def _read_server_info(self) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self._server_info_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _clear_server_info(self) -> None:
        try:
            self._server_info_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _server_alive_locked(self) -> bool:
        if self._server_process is not None:
            return self._server_process.poll() is None
        if self._adopted_pid:
            return pid_alive(self._adopted_pid)
        return False

    def _try_adopt_locked(self) -> bool:
        """Adopt a llama-server we launched in an earlier session."""
        info = self._read_server_info()
        if not info:
            return False
        pid = int(info.get("pid") or 0)
        port = int(info.get("port") or 0)
        name = (process_name(pid) or "").lower()
        if "llama-server" not in name or not port or not self._is_port_in_use(port):
            self._clear_server_info()
            return False
        self._adopted_pid = pid
        self._server_port_active = port
        self._server_model_id = info.get("model_id")
        self._server_n_ctx = info.get("n_ctx")
        self._state = "running"
        logger.info("Adopted llama-server from a previous session (pid %s, port %s)", pid, port)
        return True

    # -- stop / status ------------------------------------------------------

    def stop_server(self) -> Dict[str, Any]:
        """Stop the server we started (or adopted), if any."""
        with self._server_lock:
            return self._stop_server_locked()

    def _stop_server_locked(self) -> Dict[str, Any]:
        """Stop the server (caller must hold ``_server_lock``)."""
        proc, adopted = self._server_process, self._adopted_pid
        if proc is None and not adopted:
            return {"success": True, "message": "No server running."}
        try:
            if proc is not None:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
            elif adopted:
                kill_pid(adopted)
            logger.info("llama-server stopped.")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Error stopping llama-server: %s", exc)
        finally:
            if self._server_job is not None:
                self._server_job.close()
            self._server_process = None
            self._server_job = None
            self._adopted_pid = None
            self._server_model_id = None
            self._server_n_ctx = None
            self._server_log_file = None
            self._server_port_active = self._server_port
            if self._state != "starting":
                self._state = "stopped"
            self._clear_server_info()
        return {"success": True}

    def get_server_status(self) -> Dict[str, Any]:
        """Return the current server status.

        Keys: ``running``, ``state`` (``stopped``/``starting``/``running``),
        ``url``, ``model_id``, ``starting_model_id``, ``port``, ``n_ctx``,
        ``adopted`` and ``stray`` (a foreign process occupying the default
        port, as ``{"pid", "name"}``, or ``None``).
        """
        with self._server_lock:
            if self._server_process is not None and self._server_process.poll() is not None:
                logger.warning(
                    "llama-server exited unexpectedly (code %s):\n%s",
                    self._server_process.returncode, self._read_server_stderr(15),
                )
                self._stop_server_locked()
            if self._adopted_pid and not pid_alive(self._adopted_pid):
                self._stop_server_locked()
            if self._state == "stopped" and self._server_process is None:
                self._try_adopt_locked()
            running = self._state == "running" and self._server_alive_locked()
            port = self._server_port_active
            status = {
                "running": running,
                "state": self._state if (running or self._state == "starting") else "stopped",
                "url": f"http://127.0.0.1:{port}/v1" if running else None,
                "model_id": self._server_model_id if running else None,
                "starting_model_id": self._starting_model_id,
                "port": port,
                "n_ctx": self._server_n_ctx if running else None,
                "adopted": bool(running and self._adopted_pid),
                "last_error": self._last_error,
            }
        status["stray"] = None if running else self._detect_stray()
        return status

    def _detect_stray(self) -> Optional[Dict[str, Any]]:
        """Identify a foreign process on the default port (cached 10 s)."""
        now = time.monotonic()
        if now - self._stray_cache[0] < 10:
            return self._stray_cache[1]
        stray = None
        if self._is_port_in_use(self._server_port):
            pid = find_listening_pid(self._server_port)
            stray = {"pid": pid, "name": process_name(pid) if pid else None}
        self._stray_cache = (now, stray)
        return stray

    def stop_stray_server(self) -> Dict[str, Any]:
        """Kill the foreign process occupying the default server port.

        Only called on explicit user request (e.g. a server orphaned by an
        older KiAssist version that used llama-cpp-python).
        """
        pid = find_listening_pid(self._server_port)
        if not pid:
            self._stray_cache = (0.0, None)
            return {"success": True, "message": "Nothing is listening on the port."}
        if pid == os.getpid():
            return {"success": False, "error": "Refusing to stop KiAssist itself."}
        ok = kill_pid(pid)
        self._stray_cache = (0.0, None)
        return {"success": ok, "pid": pid} if ok else {
            "success": False, "error": f"Could not stop process {pid}.",
        }

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    @property
    def models_dir(self) -> Path:
        """Path to the local models directory."""
        return self._models_dir

    @property
    def server_port(self) -> int:
        """Port the local server listens on (may differ from the default)."""
        return self._server_port_active


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _human_readable_size(size_bytes: int) -> str:
    """Convert byte count to human-readable string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size_bytes) < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024  # type: ignore[assignment]
    return f"{size_bytes:.1f} PB"
