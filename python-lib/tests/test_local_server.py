"""Tests for the llama-server lifecycle in kiassist_utils.local_llm."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import List

import pytest

from kiassist_utils import local_llm
from kiassist_utils.local_llm import LocalModelManager

MODEL_ID = "gemma4-e2b-q4_k_m"


class _FakeEngine:
    def __init__(self, binary):
        self.binary = binary

    def find_server_binary(self, backend=None):
        return (self.binary, "installed") if self.binary else None


class _FakeProc:
    _next_pid = 40000

    def __init__(self, cmd, **kwargs):
        self.cmd = cmd
        self.kwargs = kwargs
        _FakeProc._next_pid += 1
        self.pid = _FakeProc._next_pid
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    (models / "google_gemma-4-E2B-it-Q4_K_M.gguf").write_bytes(b"gguf")
    binary = tmp_path / "llama-server.exe"
    binary.write_bytes(b"")
    launched: List[_FakeProc] = []

    def fake_popen(cmd, **kwargs):
        proc = _FakeProc(cmd, **kwargs)
        launched.append(proc)
        return proc

    monkeypatch.setattr(local_llm.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(local_llm, "bind_child_lifetime", lambda proc: None)
    monkeypatch.setattr(LocalModelManager, "_query_n_ctx", staticmethod(lambda port: 24576))
    monkeypatch.setattr(LocalModelManager, "_is_port_in_use", staticmethod(lambda port: False))
    manager = LocalModelManager(models_dir=models, engine=_FakeEngine(binary), log_dir=tmp_path / "logs")
    manager.launched = launched  # type: ignore[attr-defined]
    return manager


def _ready_after(delay: float):
    def _wait(self, proc, port, timeout):
        time.sleep(delay)
        return proc.poll() is None
    return _wait


class TestStartServer:
    def test_command_line_uses_llama_server_flags(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0))
        result = mgr.start_server(MODEL_ID)
        assert result["success"] is True
        assert result["n_ctx"] == 24576  # effective value read back from /props
        cmd = mgr.launched[0].cmd
        for flag in ("--jinja", "--no-webui", "--fit"):
            assert flag in cmd
        assert cmd[cmd.index("--parallel") + 1] == "1"
        assert cmd[cmd.index("--ctx-size") + 1] == "32768"
        assert "--n-gpu-layers" not in cmd  # let --fit decide
        info = json.loads((mgr.models_dir / "server.json").read_text())
        assert info["model_id"] == MODEL_ID and info["n_ctx"] == 24576

    def test_auto_context_omits_ctx_size(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0))
        mgr.start_server(MODEL_ID, n_ctx=0)
        assert "--ctx-size" not in mgr.launched[0].cmd

    def test_engine_missing_is_reported(self, tmp_path):
        models = tmp_path / "m"
        models.mkdir()
        (models / "google_gemma-4-E2B-it-Q4_K_M.gguf").write_bytes(b"x")
        m = LocalModelManager(models_dir=models, engine=_FakeEngine(None), log_dir=tmp_path / "l")
        result = m.start_server(MODEL_ID)
        assert result["success"] is False
        assert result["code"] == "engine_missing"

    def test_not_downloaded_is_reported(self, mgr):
        result = mgr.start_server("gemma4-e4b-q4_k_m")
        assert result["success"] is False
        assert result["code"] == "not_downloaded"

    def test_concurrent_starts_share_one_launch(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0.3))
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(mgr.start_server(MODEL_ID)))
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        time.sleep(0.1)
        # While loading, status stays responsive and reports "starting".
        t0 = time.monotonic()
        status = mgr.get_server_status()
        assert time.monotonic() - t0 < 0.2
        assert status["state"] == "starting"
        for t in threads:
            t.join(5)
        assert all(r["success"] for r in results)
        assert len(mgr.launched) == 1

    def test_same_model_is_a_noop_when_running(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0))
        mgr.start_server(MODEL_ID)
        mgr.start_server(MODEL_ID)
        assert len(mgr.launched) == 1

    def test_failed_start_reports_log_and_cleans_up(self, mgr, monkeypatch):
        def dies(self, proc, port, timeout):
            proc.returncode = 1
            return False
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", dies)
        result = mgr.start_server(MODEL_ID)
        assert result["success"] is False
        assert "exited during startup" in result["error"]
        status = mgr.get_server_status()
        assert status["running"] is False
        assert status["last_error"] == result["error"]
        assert not (mgr.models_dir / "server.json").exists()

    def test_stop_terminates_process_and_clears_info(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0))
        mgr.start_server(MODEL_ID)
        proc = mgr.launched[0]
        assert mgr.stop_server()["success"] is True
        assert proc.terminated
        assert mgr.get_server_status()["running"] is False
        assert not (mgr.models_dir / "server.json").exists()


class TestAdoption:
    def test_adopts_server_from_previous_session(self, mgr, monkeypatch):
        (mgr.models_dir / "server.json").write_text(json.dumps({
            "pid": 4242, "model_id": MODEL_ID, "n_ctx": 16384, "port": 8799,
        }))
        monkeypatch.setattr(local_llm, "process_name", lambda pid: "llama-server.exe")
        monkeypatch.setattr(local_llm, "pid_alive", lambda pid: True)
        monkeypatch.setattr(LocalModelManager, "_is_port_in_use", staticmethod(lambda port: port == 8799))
        killed = []
        monkeypatch.setattr(local_llm, "kill_pid", lambda pid: killed.append(pid) or True)

        status = mgr.get_server_status()
        assert status["running"] and status["adopted"]
        assert status["model_id"] == MODEL_ID and status["n_ctx"] == 16384
        assert status["url"] == "http://127.0.0.1:8799/v1"

        mgr.stop_server()
        assert killed == [4242]

    def test_ignores_stale_info_for_reused_pid(self, mgr, monkeypatch):
        (mgr.models_dir / "server.json").write_text(json.dumps({
            "pid": 4242, "model_id": MODEL_ID, "n_ctx": 16384, "port": 8799,
        }))
        monkeypatch.setattr(local_llm, "process_name", lambda pid: "notepad.exe")
        assert mgr.get_server_status()["running"] is False
        assert not (mgr.models_dir / "server.json").exists()


class TestStray:
    def test_reports_foreign_process_on_default_port(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_is_port_in_use", staticmethod(lambda port: True))
        monkeypatch.setattr(local_llm, "find_listening_pid", lambda port: 777)
        monkeypatch.setattr(local_llm, "process_name", lambda pid: "python.exe")
        status = mgr.get_server_status()
        assert status["running"] is False
        assert status["stray"] == {"pid": 777, "name": "python.exe"}

    def test_start_uses_another_port_when_default_is_taken(self, mgr, monkeypatch):
        monkeypatch.setattr(LocalModelManager, "_wait_for_server", _ready_after(0))
        monkeypatch.setattr(LocalModelManager, "_is_port_in_use", staticmethod(lambda port: port == 8741))
        monkeypatch.setattr(LocalModelManager, "_free_port", staticmethod(lambda: 9123))
        result = mgr.start_server(MODEL_ID)
        assert result["port"] == 9123
        assert "9123" in mgr.launched[0].cmd
