#!/usr/bin/env bash
# Start KiAssist from a source checkout (Linux / macOS).
#   ./start.sh [--debug]    extra arguments are passed to the app
# Dependencies and the frontend are only rebuilt when they changed.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x venv/bin/python ]]; then
    echo "No virtual environment found – running first-time setup..."
    bash setup_env.sh
fi
VPY="$PWD/venv/bin/python"

"$VPY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)' || {
    echo "ERROR: The venv does not use Python 3.12. Delete venv/ and run setup_env.sh."
    exit 1
}

"$VPY" scripts/dev_env.py ensure-all

echo "Launching KiAssist..."
exec "$VPY" -m kiassist_utils.main "$@"
