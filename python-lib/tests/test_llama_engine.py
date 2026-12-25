"""Tests for kiassist_utils.llama_engine (llama-server install/resolution)."""

from __future__ import annotations

import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from kiassist_utils import llama_engine as le
from kiassist_utils.llama_engine import (
    EngineError,
    EngineManager,
    GpuInfo,
    plan_assets,
    resolve_backend,
)

B = "b11256"
NVIDIA_13_2 = GpuInfo(nvidia=True, cuda_driver_version=(13, 2), vulkan=True)
NVIDIA_13_4 = GpuInfo(nvidia=True, cuda_driver_version=(13, 4), vulkan=True)
NVIDIA_OLD = GpuInfo(nvidia=True, cuda_driver_version=(11, 8), vulkan=True)
NO_GPU = GpuInfo()
VULKAN_ONLY = GpuInfo(vulkan=True)


class TestPlanAssets:
    def test_windows_cpu(self):
        assert plan_assets("cpu", B, ("win", "x64")) == [f"llama-{B}-bin-win-cpu-x64.zip"]

    def test_windows_vulkan(self):
        assert plan_assets("vulkan", B, ("win", "x64")) == [f"llama-{B}-bin-win-vulkan-x64.zip"]

    def test_windows_cuda_picks_newest_version_the_driver_supports(self):
        # A 13.2 driver cannot run the 13.4 build -> 12.4 plus its runtime.
        assert plan_assets("cuda", B, ("win", "x64"), NVIDIA_13_2) == [
            f"llama-{B}-bin-win-cuda-12.4-x64.zip",
            "cudart-llama-bin-win-cuda-12.4-x64.zip",
        ]
        assert plan_assets("cuda", B, ("win", "x64"), NVIDIA_13_4)[0] == (
            f"llama-{B}-bin-win-cuda-13.4-x64.zip"
        )

    def test_linux_cuda_runtime_asset_name(self):
        assert plan_assets("cuda", B, ("ubuntu", "x64"), NVIDIA_13_2) == [
            f"llama-{B}-bin-ubuntu-cuda-12.8-x64.tar.gz",
            f"cudart-llama-{B}-bin-ubuntu-cuda-12.8-x64.tar.gz",
        ]

    def test_linux_cpu_and_vulkan(self):
        assert plan_assets("cpu", B, ("ubuntu", "x64")) == [f"llama-{B}-bin-ubuntu-x64.tar.gz"]
        assert plan_assets("vulkan", B, ("ubuntu", "x64")) == [
            f"llama-{B}-bin-ubuntu-vulkan-x64.tar.gz"
        ]

    def test_macos_always_single_metal_build(self):
        assert plan_assets("metal", B, ("macos", "arm64")) == [f"llama-{B}-bin-macos-arm64.tar.gz"]

    def test_old_driver_cannot_use_cuda(self):
        with pytest.raises(EngineError, match="driver"):
            plan_assets("cuda", B, ("win", "x64"), NVIDIA_OLD)


class TestResolveBackend:
    def test_auto_prefers_cuda_when_driver_supported(self):
        assert resolve_backend("auto", NVIDIA_13_2, ("win", "x64")) == "cuda"

    def test_auto_falls_back_to_vulkan_then_cpu(self):
        assert resolve_backend("auto", NVIDIA_OLD, ("win", "x64")) == "vulkan"
        assert resolve_backend("auto", VULKAN_ONLY, ("ubuntu", "x64")) == "vulkan"
        assert resolve_backend("auto", NO_GPU, ("win", "x64")) == "cpu"

    def test_macos_is_metal(self):
        assert resolve_backend("auto", NO_GPU, ("macos", "arm64")) == "metal"
        assert resolve_backend("cpu", NO_GPU, ("macos", "arm64")) == "metal"

    def test_explicit_choice_is_respected(self):
        assert resolve_backend("cpu", NVIDIA_13_4, ("win", "x64")) == "cpu"

    def test_rejects_unknown_and_metal_off_mac(self):
        with pytest.raises(EngineError):
            resolve_backend("rocm-nightly", NO_GPU, ("win", "x64"))
        with pytest.raises(EngineError):
            resolve_backend("metal", NO_GPU, ("win", "x64"))


class TestSafeExtraction:
    def test_zip_path_traversal_rejected(self, tmp_path):
        archive = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../escape.txt", "x")
        with pytest.raises(EngineError, match="Unsafe"):
            le._extract_archive(archive, tmp_path / "out")
        assert not (tmp_path / "escape.txt").exists()

    def test_tar_path_traversal_rejected(self, tmp_path):
        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            data = b"x"
            info = tarfile.TarInfo("../escape.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        with pytest.raises(Exception):
            le._extract_archive(archive, tmp_path / "out")
        assert not (tmp_path / "escape.txt").exists()


def _fake_release(tmp_path: Path, monkeypatch, assets: dict) -> None:
    """Serve *assets* ({name: {member: bytes}}) from a file:// release URL."""
    release = tmp_path / "release"
    release.mkdir()
    for name, members in assets.items():
        target = release / name
        if name.endswith(".zip"):
            with zipfile.ZipFile(target, "w") as zf:
                for member, data in members.items():
                    zf.writestr(member, data)
        else:
            with tarfile.open(target, "w:gz") as tf:
                for member, data in members.items():
                    info = tarfile.TarInfo(member)
                    info.size = len(data)
                    info.mode = 0o755
                    tf.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(le, "_RELEASE_URL", release.as_uri() + "/{asset}")


class TestInstall:
    def test_install_cuda_merges_runtime_and_writes_manifest(self, tmp_path, monkeypatch):
        binary = le.server_binary_name()
        lib = "cudart64_12.dll" if sys.platform == "win32" else "libcudart.so.12"
        plat = ("win", "x64") if sys.platform == "win32" else ("ubuntu", "x64")
        monkeypatch.setattr(le, "platform_key", lambda: plat)
        assets = plan_assets("cuda", B, plat, NVIDIA_13_2)
        _fake_release(tmp_path, monkeypatch, {
            assets[0]: {f"llama-{B}/{binary}": b"exe", f"llama-{B}/ggml-cuda.dll": b"lib"},
            assets[1]: {f"cudart/{lib}": b"runtime"},
        })
        heard = []
        mgr = EngineManager(root=tmp_path / "engine", changed=lambda: heard.append(mgr.find_server_binary()))
        monkeypatch.setattr(mgr, "gpu_info", lambda refresh=False: NVIDIA_13_2)

        result = mgr.install_blocking("auto", poll_interval=0.05)

        assert result == {"success": True, "backend": "cuda"}
        mgr._thread.join(10)
        assert heard == [mgr.find_server_binary()] != [None]  # told once, when it can be used
        found = mgr.find_server_binary()
        assert found is not None and found[1] == "installed"
        bin_path = found[0]
        assert bin_path.name == binary
        # CUDA runtime copied next to the binary so it can be loaded.
        assert (bin_path.parent / lib).is_file()
        manifest = json.loads((tmp_path / "engine" / f"{B}-cuda" / "engine.json").read_text())
        assert manifest["backend"] == "cuda" and manifest["build"] == B
        # Downloads are cleaned up after a successful install.
        assert not any((tmp_path / "engine" / "_downloads").glob("*.zip"))

    def test_install_reports_missing_binary(self, tmp_path, monkeypatch):
        plat = ("win", "x64") if sys.platform == "win32" else ("ubuntu", "x64")
        monkeypatch.setattr(le, "platform_key", lambda: plat)
        (asset,) = plan_assets("cpu", B, plat)
        _fake_release(tmp_path, monkeypatch, {asset: {"README.md": b"no binary here"}})
        mgr = EngineManager(root=tmp_path / "engine")
        monkeypatch.setattr(mgr, "gpu_info", lambda refresh=False: NO_GPU)

        result = mgr.install_blocking("cpu", poll_interval=0.05)

        assert result["success"] is False
        assert "not found" in result["error"]
        assert mgr.find_server_binary() is None or mgr.find_server_binary()[1] == "path"

    def test_env_override_wins(self, tmp_path, monkeypatch):
        fake = tmp_path / le.server_binary_name()
        fake.write_bytes(b"")
        monkeypatch.setenv("KIASSIST_LLAMA_SERVER", str(fake))
        assert EngineManager(root=tmp_path / "engine").find_server_binary() == (fake, "env")

    def test_status_shape(self, tmp_path, monkeypatch):
        monkeypatch.delenv("KIASSIST_LLAMA_SERVER", raising=False)
        monkeypatch.setattr(le.shutil, "which", lambda name: None)
        mgr = EngineManager(root=tmp_path / "engine")
        monkeypatch.setattr(mgr, "gpu_info", lambda refresh=False: NO_GPU)
        status = mgr.status()
        assert status["installed"] is False
        assert status["pinned_build"] == le.LLAMA_CPP_BUILD
        assert status["planned_assets"]
        assert status["install"]["status"] == "idle"
