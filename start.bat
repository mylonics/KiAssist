@echo off
REM Start KiAssist from a source checkout (Windows).
REM   start.bat [--debug]    extra arguments are passed to the app
REM Dependencies and the frontend are only rebuilt when they changed.
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    echo No virtual environment found - running first-time setup...
    call setup_env.bat
    if errorlevel 1 goto :fail
)
set "VPY=%CD%\venv\Scripts\python.exe"

"%VPY%" -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)"
if errorlevel 1 (
    echo ERROR: The venv does not use Python 3.12. Delete the venv folder and run setup_env.bat.
    goto :fail
)

"%VPY%" scripts\dev_env.py ensure-all
if errorlevel 1 goto :fail

echo Launching KiAssist...
"%VPY%" -m kiassist_utils.main %*
if errorlevel 1 goto :fail
exit /b 0

:fail
echo.
echo KiAssist did not start correctly. See the messages above.
echo Application log: %USERPROFILE%\.kiassist\logs\kiassist.log
pause
exit /b 1
