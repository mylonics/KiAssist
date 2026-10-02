@echo off
REM Start KiAssist with verbose logging and browser DevTools (Windows).
REM Right-click in the window and choose Inspect to open DevTools.
cd /d "%~dp0"
call start.bat --debug %*
echo.
echo Application log: %USERPROFILE%\.kiassist\logs\kiassist.log
echo Local model server log: %USERPROFILE%\.kiassist\logs\llama-server.log
pause
