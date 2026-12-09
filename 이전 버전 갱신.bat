@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title 로컬 스튜디오 - 이전 버전 갱신
echo ============================================================
echo  이전 버전 갱신
echo   - 이미 설치된 로컬 스튜디오를 이 설치본의 최신 버전으로 바꿔요
echo   - 캐릭터·씬 라이브러리, 생성 기록, 선별 상태, 출력 이미지, 모델, LoRA 는 그대로 둬요
echo   - 바뀌는 파일은 바꾸기 전 것을 기존 폴더의 _갱신_백업 에 보관해요
echo   - 자동 검열 실행기(onnxruntime, 약 15MB)가 없으면 넣어요
echo   - 이미지 모델은 앱의 메뉴 - '이미지 모델 받기·지우기' 에서 받아요
echo   - 앱(검은 창)을 닫은 뒤 실행하세요
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\update.ps1" %*
set "ERR=%ERRORLEVEL%"
echo.
pause
exit /b %ERR%
