@echo off
REM Build the KiAssist distributable (Windows) -> dist\KiAssist\KiAssist.exe
REM Then package it with Inno Setup:  ISCC.exe installer.iss
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    call setup_env.bat --skip-npm
    if errorlevel 1 goto :fail
)
set "VPY=%CD%\venv\Scripts\python.exe"

echo Step 1: Python and Node dependencies...
"%VPY%" scripts\dev_env.py ensure-python --dev
if errorlevel 1 goto :fail
"%VPY%" scripts\dev_env.py ensure-node
if errorlevel 1 goto :fail

echo Step 2: Type-checking and building the frontend...
call npm run build
if errorlevel 1 goto :fail

echo Step 3: Building the executable with PyInstaller...
"%VPY%" -m PyInstaller kiassist.spec --clean --noconfirm
if errorlevel 1 goto :fail

echo.
echo Build complete: dist\KiAssist\KiAssist.exe
echo To create the installer run:
echo   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss
exit /b 0

:fail
echo.
echo ERROR: The build failed. See the messages above.
exit /b 1
