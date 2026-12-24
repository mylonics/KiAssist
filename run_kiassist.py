#!/usr/bin/env python3
"""Entry point script for KiAssist application.

This script serves as the main entry point when running KiAssist
as a standalone executable. It properly initializes the package
and starts the application.
"""

import sys
from pathlib import Path

# When running as a PyInstaller executable, ensure the package is importable
if getattr(sys, 'frozen', False):
    # Running as compiled executable
    # Add the path where PyInstaller extracts files
    bundle_dir = Path(sys._MEIPASS)
else:
    # Running in normal Python environment
    # Add python-lib to the path if needed
    bundle_dir = Path(__file__).parent
    python_lib = bundle_dir / "python-lib"
    if python_lib.exists() and str(python_lib) not in sys.path:
        sys.path.insert(0, str(python_lib))

if __name__ == "__main__":
    # A PDF is read in a process of its own, since a broken one can crash it.
    if sys.argv[1:2] == ["--read-pdf"]:
        from kiassist_utils.pdf_text import main

        sys.exit(main(sys.argv[2:]))
    # So is a simulation, because ngspice cannot be stopped from outside.
    if sys.argv[1:2] == ["--ngspice-worker"]:
        from kiassist_utils.kicad.ngspice_worker import main as simulate

        sys.exit(simulate(sys.argv[2:]))

    from kiassist_utils.main import main

    main()
