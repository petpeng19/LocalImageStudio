@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\venv\Scripts\python.exe"
echo 미분류 이미지를 자동 선별해서 앱에 ★선별 / ✕제외를 표시해요.
echo (특정 씬만 하려면: 자동 선별 실행.bat --scene 001 014)
echo.
"%PY%" -X utf8 "%~dp0auto_curate.py" %*
echo.
pause
