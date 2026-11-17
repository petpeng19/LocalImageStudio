@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title LocalImageStudio
if not exist "%~dp0venv\Scripts\python.exe" (
  echo [ERROR] Not installed yet. Run setup first.
  pause
  exit /b 1
)
"%~dp0venv\Scripts\python.exe" -X utf8 "%~dp0app\server.py" %*
if errorlevel 1 pause
