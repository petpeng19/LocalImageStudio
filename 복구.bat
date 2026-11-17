@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title LocalImageStudio Recover
"%~dp0venv\Scripts\python.exe" -X utf8 "%~dp0app\recover.py"
pause
