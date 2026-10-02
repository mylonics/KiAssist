#!/usr/bin/env bash
# Build the KiAssist distributable (Linux: dist/KiAssist/, macOS: dist/KiAssist.app)
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x venv/bin/python ]]; then
    bash setup_env.sh --skip-npm
fi
VPY="$PWD/venv/bin/python"

echo "Step 1: Python and Node dependencies..."
"$VPY" scripts/dev_env.py ensure-python --dev
"$VPY" scripts/dev_env.py ensure-node

echo "Step 2: Type-checking and building the frontend..."
npm run build

echo "Step 3: Building the executable with PyInstaller..."
"$VPY" -m PyInstaller kiassist.spec --clean --noconfirm

echo ""
echo "✓ Build complete — see the dist/ directory."
