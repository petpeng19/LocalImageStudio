@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title LocalImageStudio - Anima Reference Adapter
echo ============================================================
echo  Anima Reference Adapter v2 (ElectronGirl)
echo  1st run: download LoRA + node code to data\quarantine (not installed)
echo  2nd run (after review): copy reviewed code into this app's comfyui only
echo ============================================================
"%~dp0venv\Scripts\python.exe" -X utf8 "%~dp0setup\ref_adapter.py" %*
set "ERR=%ERRORLEVEL%"
echo.
if not "%ERR%"=="0" (echo [ERROR] code %ERR%) else (echo [OK])
pause
exit /b %ERR%
