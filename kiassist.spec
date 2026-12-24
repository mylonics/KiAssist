# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for KiAssist (one-folder build).

Build with ``build.bat`` / ``build.sh`` (or ``pyinstaller kiassist.spec``
after ``npm run build``).  Output: ``dist/KiAssist/`` (``dist/KiAssist.app``
on macOS).
"""

import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

repo_root = Path(SPECPATH)
python_lib_dir = repo_root / "python-lib"
ui_dist = repo_root / "dist"

version = tomllib.loads((python_lib_dir / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

if not (ui_dist / "index.html").is_file():
    raise SystemExit("The frontend is not built: run `npm run build` first.")

# ---------------------------------------------------------------- data
# dist/ holds the Vite build *and* PyInstaller's own output (dist/KiAssist,
# portable archives).  Bundle only the frontend, or every rebuild would
# nest the previous build inside the new one.
_BUILD_OUTPUTS = {"KiAssist", "KiAssist.app"}
datas = []
for entry in ui_dist.iterdir():
    if entry.name in _BUILD_OUTPUTS or entry.name.startswith("KiAssist_Portable"):
        continue
    datas.append((str(entry), f"dist/{entry.name}" if entry.is_dir() else "dist"))

for folder in ("blocks", "kicad"):
    datas.append((str(python_lib_dir / "kiassist_utils" / folder / "data"), f"kiassist_utils/{folder}/data"))
datas.append((str(repo_root / "LICENSE"), "."))

# ------------------------------------------------------------- imports
binaries = []
hiddenimports = collect_submodules("kiassist_utils") + collect_submodules("keyring.backends")

# Packages imported lazily (inside functions) or shipping data files that
# static analysis would miss.
for package in ("mcp", "google.genai", "anthropic", "openai", "kipy", "easyeda2kicad", "cloudscraper", "uvicorn", "websockets",
                "pypdfium2", "pypdfium2_raw"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    except Exception as exc:  # optional package not installed
        print(f"kiassist.spec: skipping {package}: {exc}")
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# PyInstaller converts a PNG icon to .ico/.icns when Pillow is available.
icon = None
try:
    import PIL  # noqa: F401
    if (repo_root / "kiassist.png").is_file():
        icon = str(repo_root / "kiassist.png")
except ImportError:
    print("kiassist.spec: Pillow not installed; building without an icon.")

a = Analysis(
    [str(repo_root / "run_kiassist.py")],
    pathex=[str(python_lib_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Test/dev tooling never needed at runtime.
    excludes=["pytest", "debugpy", "pyinstaller"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # one-folder mode (fast start-up)
    name="KiAssist",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX corrupts some DLLs and triggers antivirus false positives.
    upx=False,
    console=False,  # no console window; logs go to ~/.kiassist/logs/
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="KiAssist",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="KiAssist.app",
        icon=icon,
        bundle_identifier="com.mylonics.kiassist",
        info_plist={
            "NSPrincipalClass": "NSApplication",
            "NSHighResolutionCapable": "True",
            "CFBundleVersion": version,
            "CFBundleShortVersionString": version,
        },
    )
