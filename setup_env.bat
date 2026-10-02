@echo off
REM =============================================================
REM  KiAssist - development environment setup (Windows)
REM
REM   1. Finds Python 3.12 (py launcher, or python on PATH).
REM   2. Creates .\venv and installs python-lib (editable) with the
REM      AI-provider and developer extras.
REM   3. Installs Node dependencies and builds the frontend.
REM   4. Optionally downloads the llama.cpp engine used for local
REM      models (otherwise KiAssist offers it in Settings).
REM
REM  Usage:
REM    setup_env.bat                  full setup
REM    setup_env.bat --skip-npm       skip Node install / frontend build
REM    setup_env.bat --with-engine    also download llama-server now
REM =============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "SKIP_NPM=0"
set "WITH_ENGINE=0"
for %%A in (%*) do (
    if /i "%%~A"=="--skip-npm" set "SKIP_NPM=1"
    if /i "%%~A"=="--with-engine" set "WITH_ENGINE=1"
)

echo.
echo ============================================
echo  KiAssist - Environment Setup
echo ============================================
echo.

REM ---- 1. Find Python 3.12 --------------------------------------
set "PY="
py -3.12 -c "import sys" >nul 2>&1
if !errorlevel!==0 set "PY=py -3.12"
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)" >nul 2>&1
    if !errorlevel!==0 set "PY=python"
)
if not defined PY (
    echo ERROR: Python 3.12 was not found.
    echo        Install it from https://www.python.org/downloads/ and run this script again.
    exit /b 1
)
echo Using Python: %PY%

REM ---- 2. Virtual environment + Python dependencies -------------
if not exist "venv\Scripts\python.exe" (
    echo Creating virtual environment in .\venv ...
    %PY% -m venv venv
    if errorlevel 1 (
        echo ERROR: Failed to create the virtual environment.
        exit /b 1
    )
)
set "VPY=%CD%\venv\Scripts\python.exe"

"%VPY%" -m pip install --upgrade pip setuptools wheel --disable-pip-version-check -q
if errorlevel 1 (
    echo ERROR: Failed to upgrade pip.
    exit /b 1
)
"%VPY%" scripts\dev_env.py ensure-python --dev --force
if errorlevel 1 (
    echo ERROR: Failed to install the Python dependencies - see the errors above.
    exit /b 1
)
"%VPY%" -c "from kiassist_utils.main import KiAssistAPI"
if errorlevel 1 (
    echo ERROR: kiassist_utils failed to import - see the errors above.
    exit /b 1
)

REM ---- 3. Node dependencies + frontend --------------------------
if "%SKIP_NPM%"=="1" (
    echo Skipping Node dependencies and the frontend build.
) else (
    "%VPY%" scripts\dev_env.py ensure-node
    if errorlevel 1 (
        echo ERROR: npm install failed. Is Node.js 20 or newer installed?
        exit /b 1
    )
    "%VPY%" scripts\dev_env.py ensure-frontend --force
    if errorlevel 1 (
        echo ERROR: The frontend build failed.
        exit /b 1
    )
)

REM ---- 4. Optional: llama.cpp engine for local models -----------
if "%WITH_ENGINE%"=="1" (
    "%VPY%" -m kiassist_utils.llama_engine install
    if errorlevel 1 echo WARNING: The engine download failed; you can install it later from Settings.
)

echo.
echo ============================================
echo  Setup complete.
echo ============================================
echo.
echo  Run the app:            start.bat
echo  Live-reload dev mode:   start_dev.bat
echo  Verbose logs/DevTools:  start_debug.bat
echo  Build the executable:   build.bat
echo.
endlocal
exit /b 0
