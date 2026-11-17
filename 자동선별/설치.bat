@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [오류] 로컬 이미지 스튜디오가 아직 설치되지 않았어요. 앱의 설치.bat 을 먼저 실행해 주세요.
  pause
  exit /b 1
)
echo [1/2] 태거 실행에 필요한 timm 설치 (앱의 다른 패키지는 건드리지 않음)
"%PY%" -m pip install --no-deps "timm>=1.0.9,<2"
if errorlevel 1 (
  echo [오류] timm 설치에 실패했어요. 인터넷 연결을 확인해 주세요.
  pause
  exit /b 1
)
echo.
echo [2/2] 태거 모델 내려받기 (약 1.3GB, 처음 한 번만)
"%PY%" -X utf8 "%~dp0auto_curate.py" --setup
if errorlevel 1 (
  echo [오류] 모델 준비에 실패했어요. 위의 메시지를 확인해 주세요.
  pause
  exit /b 1
)
echo.
echo 설치 완료! 이제 '자동 선별 미리보기.bat' 또는 '자동 선별 실행.bat' 을 쓰면 돼요.
pause
