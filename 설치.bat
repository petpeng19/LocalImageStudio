@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title LocalImageStudio Setup
echo ============================================================
echo  LocalImageStudio setup (Anima / Krea 2 / Qwen-Image 2.1)
echo  Installs into this folder only. Existing apps are not changed.
echo  Large downloads (about 55 GB). Re-run to resume if interrupted.
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\bootstrap.ps1" %*
set "ERR=%ERRORLEVEL%"
echo.
if not "%ERR%"=="0" (
  echo [ERROR] Setup did not finish. Code %ERR%. See the logs folder.
) else (
  echo [OK] Setup finished.
)
pause
exit /b %ERR%
