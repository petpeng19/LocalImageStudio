@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem 로컬 스튜디오 덱 설치: 덱 전용 .venv 를 만들고 필요한 패키지를 받는다(시스템 Python 은 건드리지 않음)
if exist ".venv\Scripts\python.exe" goto pip
set "PY="
for /d %%D in ("..\tools\python\cpython-3.12*") do if exist "%%~fD\python.exe" set "PY=%%~fD\python.exe"
if defined PY (
    "%PY%" -m venv ".venv"
) else (
    py -3.12 -m venv ".venv" 2>nul || py -3.13 -m venv ".venv"
)
if not exist ".venv\Scripts\python.exe" (
    echo 파이썬 3.12 를 찾지 못했습니다. 로컬 스튜디오를 먼저 설치하세요.
    exit /b 1
)
:pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
exit /b %errorlevel%
