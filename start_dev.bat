@echo off
REM Start KiAssist against the Vite dev server (live reload) (Windows).
REM Edit Vue/TS files and the window updates instantly. The Vite server is
REM stopped when the app closes.
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    call setup_env.bat --skip-npm
    if errorlevel 1 goto :fail
)
set "VPY=%CD%\venv\Scripts\python.exe"

"%VPY%" scripts\dev_env.py ensure-python --dev
if errorlevel 1 goto :fail
"%VPY%" scripts\dev_env.py ensure-node
if errorlevel 1 goto :fail

REM Stop a Vite server left over from an earlier run (node only).
"%VPY%" scripts\dev_env.py kill-port 1420 --name node

echo Starting the Vite dev server on http://localhost:1420 ...
start "KiAssist Vite dev server" /min cmd /c "npm run dev"
"%VPY%" scripts\dev_env.py wait-url http://localhost:1420 90
if errorlevel 1 goto :stop_fail

echo Launching KiAssist (dev mode)...
"%VPY%" -m kiassist_utils.main --dev --debug %*

"%VPY%" scripts\dev_env.py kill-port 1420 --name node
exit /b 0

:stop_fail
"%VPY%" scripts\dev_env.py kill-port 1420 --name node
:fail
echo.
echo Dev mode did not start. See the messages above.
pause
exit /b 1
