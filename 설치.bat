@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title 로컬 스튜디오 설치
echo ============================================================
echo  로컬 스튜디오 한 번에 설치
echo   - Python, ComfyUI 엔진, PyTorch(GPU)
echo   - 이미지 모델: Anima / Krea 2 / Qwen-Image 2.1 / MOSS-Image 중 처음에 고른 것
echo     (그냥 Enter = Anima Turbo 약 5GB, 전부 받으면 약 70GB. 나머지는 앱에서 더 받거나 지워요)
echo   - 캐릭터 참조, 자동 선별 태거, LoRA 학습 도구, 자동 검열 실행기
echo  이 폴더 안에만 설치하고 기존 Python, 드라이버, 다른 앱은 건드리지 않아요.
echo  관리자 권한은 필요 없어요. 중간에 끊기면 다시 실행하면 이어서 받아요.
echo  (묻지 않고 정하려면: 설치.bat --only-models anima/turbo krea2   전부는 --only-models all)
echo  이미 설치해 쓰던 버전을 최신으로 바꾸려면 설치.bat 대신 '이전 버전 갱신.bat' 을 실행하세요.
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\bootstrap.ps1" %*
set "ERR=%ERRORLEVEL%"
echo.
if "%ERR%"=="3" (
  echo [취소] 설치하지 않았어요.
) else if not "%ERR%"=="0" (
  echo [오류] 설치가 끝나지 않았어요. 코드 %ERR%. logs 폴더의 기록을 확인하고 설치.bat 를 다시 실행해 주세요.
) else (
  echo [완료] 설치가 끝났어요. 바탕화면의 '로컬 스튜디오' 또는 실행.bat 으로 켜세요.
)
pause
exit /b %ERR%
