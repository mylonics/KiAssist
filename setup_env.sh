#!/usr/bin/env bash
# =============================================================
#  KiAssist – development environment setup (Linux / macOS)
#
#   1. Finds Python 3.12.
#   2. Creates ./venv and installs python-lib (editable) with the
#      AI-provider and developer extras.
#   3. Installs Node dependencies and builds the frontend.
#   4. Optionally downloads the llama.cpp engine used for local
#      models (otherwise KiAssist offers it in Settings).
#
#  Usage:
#    bash setup_env.sh                  full setup
#    bash setup_env.sh --skip-npm       skip Node install / frontend build
#    bash setup_env.sh --with-engine    also download llama-server now
# =============================================================
set -euo pipefail
cd "$(dirname "$0")"

SKIP_NPM=0
WITH_ENGINE=0
for arg in "$@"; do
    case "$arg" in
        --skip-npm) SKIP_NPM=1 ;;
        --with-engine) WITH_ENGINE=1 ;;
    esac
done

echo ""
echo "============================================"
echo " KiAssist – Environment Setup"
echo "============================================"
echo ""

# ---- 1. Find Python 3.12 ---------------------------------------
PY=""
for candidate in python3.12 python3 python; do
    if command -v "$candidate" &>/dev/null; then
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)' 2>/dev/null; then
            PY="$candidate"
            break
        fi
    fi
done
if [[ -z "$PY" ]]; then
    echo "ERROR: Python 3.12 was not found."
    echo "       Install it (e.g. from https://www.python.org/downloads/) and run this script again."
    exit 1
fi
echo "Using Python: $PY"

# ---- 2. Virtual environment + Python dependencies --------------
if [[ ! -x venv/bin/python ]]; then
    echo "Creating virtual environment in ./venv ..."
    "$PY" -m venv venv
fi
VPY="$PWD/venv/bin/python"
"$VPY" -m pip install --upgrade pip setuptools wheel --disable-pip-version-check -q
"$VPY" scripts/dev_env.py ensure-python --dev --force
"$VPY" -c 'from kiassist_utils.main import KiAssistAPI'

# ---- 3. Node dependencies + frontend ---------------------------
if [[ "$SKIP_NPM" -eq 1 ]]; then
    echo "Skipping Node dependencies and the frontend build."
else
    "$VPY" scripts/dev_env.py ensure-node
    "$VPY" scripts/dev_env.py ensure-frontend --force
fi

# ---- 4. Optional: llama.cpp engine for local models ------------
if [[ "$WITH_ENGINE" -eq 1 ]]; then
    "$VPY" -m kiassist_utils.llama_engine install || \
        echo "WARNING: The engine download failed; you can install it later from Settings."
fi

echo ""
echo "============================================"
echo " Setup complete."
echo "============================================"
echo ""
echo " Run the app:            ./start.sh"
echo " Live-reload dev mode:   ./start_dev.sh"
echo " Verbose logs/DevTools:  ./start.sh --debug"
echo " Build the executable:   ./build.sh"
echo ""
