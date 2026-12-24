#!/usr/bin/env bash
# Start KiAssist against the Vite dev server (live reload) (Linux / macOS).
# Edit Vue/TS files and the window updates instantly. The Vite server is
# stopped when the app closes.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x venv/bin/python ]]; then
    bash setup_env.sh --skip-npm
fi
VPY="$PWD/venv/bin/python"

"$VPY" scripts/dev_env.py ensure-python --dev
"$VPY" scripts/dev_env.py ensure-node
"$VPY" scripts/dev_env.py kill-port 1420 --name node

echo "Starting the Vite dev server on http://localhost:1420 ..."
npm run dev &
trap '"$VPY" scripts/dev_env.py kill-port 1420 --name node >/dev/null 2>&1 || true' EXIT
"$VPY" scripts/dev_env.py wait-url http://localhost:1420 90

echo "Launching KiAssist (dev mode)..."
"$VPY" -m kiassist_utils.main --dev --debug "$@"
