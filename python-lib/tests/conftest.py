"""Pytest configuration and shared fixtures.

This conftest stubs out optional heavy dependencies (pywebview) so that modules
like ``kiassist_utils.main`` can be imported in the CI environment where those
packages are not installed.
"""

from __future__ import annotations

import sys
import types


def _make_stub_module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


# ---------------------------------------------------------------------------
# Stub out pywebview before any test module imports kiassist_utils.main.
# webview is only needed at runtime (to open a browser window); tests mock
# it away entirely.
# ---------------------------------------------------------------------------
if "webview" not in sys.modules:
    _webview = _make_stub_module(
        "webview",
        Window=type("Window", (), {}),
        create_window=lambda *a, **kw: None,
        start=lambda *a, **kw: None,
    )
    sys.modules["webview"] = _webview

# Force-import kiassist_utils.main so that sys.modules["kiassist_utils.main"]
# is populated before test_main_api.py is collected (it accesses the module
# via sys.modules at collection time).
import kiassist_utils  # noqa: E402 -- must come after stub setup
_ = kiassist_utils.KiAssistAPI  # trigger lazy load

import pytest  # noqa: E402

from kiassist_utils.kicad import cli, session  # noqa: E402
from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli  # noqa: E402
from kiassist_utils.kicad_parser import library  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_kiassist_home(tmp_path_factory, monkeypatch):
    """Never let a test read or write the developer's real ~/.kiassist.

    KIASSIST_HOME redirects config.json, models, the llama.cpp engine, logs,
    the global chat history and the app-data dir (see
    kiassist_utils.config_store and recent_projects.get_config_dir).
    """
    home = tmp_path_factory.mktemp("kiassist-home")
    monkeypatch.setenv("KIASSIST_HOME", str(home))
    for var in ("KIASSIST_MODELS_DIR", "KIASSIST_ENGINE_DIR", "KIASSIST_LLAMA_SERVER"):
        monkeypatch.delenv(var, raising=False)
    # Nor use the Claude Code or Codex that is installed, and signed in, here.
    for var in ("KIASSIST_CLAUDE", "KIASSIST_CODEX"):
        monkeypatch.setenv(var, str(home / "not-installed"))
    yield home


@pytest.fixture(autouse=True)
def _no_shop(monkeypatch):
    """Let no test ask JLCPCB: what is in its catalogue changes every day."""
    try:
        from easyeda2kicad.easyeda.easyeda_api import EasyedaApi
    except ImportError:
        return
    monkeypatch.setattr(EasyedaApi, "search_jlcpcb_components", lambda *_a, **_k: {"total": 0, "results": []})


def pytest_configure(config):
    config.addinivalue_line("markers", "kicad: runs the installed KiCad 11 without a window")


#: Looked up once, before the tests hide it.
_KICAD = find_kicad_cli(MIN_API_VERSION)


@pytest.fixture(scope="session")
def _kicad_settings(tmp_path_factory):
    """Settings for KiCad with a few of its own libraries, instead of the user's."""
    home = tmp_path_factory.mktemp("kicad-settings")
    share = next(
        (folder for folder in (_KICAD.path.parents[1] / "SharedSupport", _KICAD.path.parents[1] / "share" / "kicad")
         if (folder / "symbols").is_dir()), None,
    )
    if share is None:
        pytest.skip("KiCad's libraries are not installed")
    tables = {
        "sym-lib-table": ("sym_lib_table", "symbols", ".kicad_sym", ("Device", "power", "Amplifier_Operational")),
        "fp-lib-table": ("fp_lib_table", "footprints", ".pretty", ("Resistor_SMD", "Capacitor_SMD", "MountingHole")),
    }
    folder = home / ".".join(str(part) for part in _KICAD.version[:2])
    folder.mkdir()
    (folder / "kicad_common.json").write_text("{}", encoding="utf-8")  # KiCad was opened before
    for file, (tag, kind, suffix, names) in tables.items():
        rows = "".join(
            f'(lib (name "{name}") (type "KiCad") (uri "{(share / kind / (name + suffix)).as_posix()}") (options "") (descr ""))'
            for name in names
        )
        (folder / file).write_text(f"({tag} (version 7) {rows})", encoding="utf-8")
    return home


@pytest.fixture(autouse=True)
def _which_kicad(request, monkeypatch, tmp_path_factory):
    """Hide a KiCad that is installed or open, so that results do not depend on it.

    Its settings are hidden too: saving a part adds a library to KiCad's list.

    Tests marked ``kicad`` use the installed one, but never one that is open.
    """
    monkeypatch.setattr(session, "editor_sockets", lambda: [])
    monkeypatch.delenv("KICAD_CLI", raising=False)
    if request.node.get_closest_marker("kicad"):
        if _KICAD is None:
            pytest.skip("KiCad 11 is not installed")
        monkeypatch.setenv("KICAD_CONFIG_HOME", str(request.getfixturevalue("_kicad_settings")))
        return
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path_factory.mktemp("no-kicad")))
    monkeypatch.setattr(library, "stock_library_table", lambda _name: None)
    monkeypatch.setattr(cli, "shutil", types.SimpleNamespace(which=lambda _name: None))
    monkeypatch.setattr(cli, "_install_locations", lambda: [])
