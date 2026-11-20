@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title 로컬 이미지 스튜디오 - MOSS-Image 추가 패치
echo ============================================================
echo  MOSS-Image 추가 패치
echo   - 앱에 MOSS-Image 모델을 추가하고 모델 파일(약 15.5GB)을 받아요
echo   - 이 앱 폴더 안의 파일만 바꾸고, 바꾸기 전 파일은 app\_backup_moss_날짜 에 백업해요
echo   - 앱(검은 창)을 닫은 뒤 실행하세요. 끊기면 다시 실행하면 이어서 받아요
echo ============================================================
set "PY="
for %%R in ("%~dp0.." "%~dp0..\.." "%~dp0") do (
  if not defined PY if exist "%%~R\venv\Scripts\python.exe" if exist "%%~R\실행.bat" set "PY=%%~R\venv\Scripts\python.exe"
)
if not defined PY (
  echo [오류] 로컬 이미지 스튜디오 폴더를 찾지 못했어요.
  echo        이 'MOSS 추가 패치' 폴더를 LocalImageStudio 폴더 안에 넣고 다시 실행해 주세요.
  echo        아직 설치 전이라면 설치.bat 을 먼저 실행해 주세요.
  pause
  exit /b 1
)
"%PY%" -X utf8 "%~dp0moss_patch.py"
set "ERR=%ERRORLEVEL%"
echo.
pause
exit /b %ERR%
