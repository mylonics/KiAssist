# /// script
# requires-python = ">=3.12,<3.13"
# # What the tools need from python-lib/pyproject.toml, without the app's window
# # and AI models, and what kicad-python-nightly needs.  A test compares them.
# dependencies = [
#     "mcp>=1.19.0,<2.0.0",
#     "charset-normalizer>=3.0,<3.4.2",
#     "easyeda2kicad>=0.0.1",
#     "cloudscraper>=1.2.0",
#     "keyring>=24.0.0",
#     "pypdfium2>=5.0,<6",
#     "protobuf>=5.29.6,<6",
#     "pynng>=0.9.0,<0.10.0",
#     "jsonschema>=4.23.0,<5",
#     "typing_extensions>=4.13.2",
#     "zstandard>=0.25.0,<0.26.0",
#     "pip",
# ]
# ///
"""Starts KiAssist's tools for Claude Code and other agents.

Run it with ``uv run --no-project --script server.py``.  uv installs the
packages above, but cannot read the long version numbers of KiCad's nightly
Python package, so pip installs that one.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

KICAD_PYTHON = "kicad-python-nightly==0.10.0.dev2026122319170900000384"


def kicad_python() -> Path:
    """Return the folder with KiCad's Python package; the first call installs it."""
    home = os.environ.get("CLAUDE_PLUGIN_DATA") or os.environ.get("KIASSIST_HOME") or Path.home() / ".kiassist"
    folder = Path(home) / "kicad-python" / KICAD_PYTHON.partition("==")[2]
    if folder.is_dir():
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(dir=folder.parent))
    try:
        # Standard output belongs to the connection with the agent.
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--only-binary", ":all:",
             "--disable-pip-version-check", "--target", str(fresh), KICAD_PYTHON],
            check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr,
        )
        try:
            fresh.rename(folder)
        except OSError:
            if not folder.is_dir():  # else another session was faster
                raise
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return folder


if __name__ == "__main__":
    sys.dont_write_bytecode = True  # this folder belongs to the agent
    sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "python-lib"), str(kicad_python())]

    from kiassist_utils.mcp_server import main

    main()
