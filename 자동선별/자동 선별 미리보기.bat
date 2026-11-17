@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\venv\Scripts\python.exe"
echo 미리보기: 앱에는 아무것도 표시하지 않고 결과 보고서만 만들어요.
echo.
"%PY%" -X utf8 "%~dp0auto_curate.py" --dry-run %*
echo.
pause
