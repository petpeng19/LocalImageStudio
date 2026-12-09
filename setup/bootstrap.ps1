# LocalImageStudio 설치 부트스트랩 (Windows PowerShell 5.1 호환)
# - uv(파이썬·패키지 관리자) 를 이 폴더의 tools\uv 에 받고 SHA256 을 검증한다.
# - uv 가 관리하는 Python 3.12 를 tools\python 에 설치하고, 전용 가상환경 venv 를 만든다.
# - 시스템 Python, 기존 ComfyUI 데스크톱 앱, 다른 AI 앱은 건드리지 않는다.
param([Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Root  = Split-Path -Parent $PSScriptRoot
$Logs  = Join-Path $Root 'logs'
$Tools = Join-Path $Root 'tools'
New-Item -ItemType Directory -Force -Path $Logs, $Tools | Out-Null
$Stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$LogFile = Join-Path $Logs "bootstrap_$Stamp.log"

function Log([string]$m) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $m
    Write-Host $line
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

function Get-WithRetry([string]$Uri, [string]$OutFile) {
    for ($i = 1; $i -le 4; $i++) {
        try {
            Invoke-WebRequest -Uri $Uri -OutFile $OutFile -UseBasicParsing -TimeoutSec 300
            return
        } catch {
            Log "다운로드 실패($i/4): $Uri - $($_.Exception.Message)"
            Start-Sleep -Seconds (5 * $i)
        }
    }
    throw "다운로드 실패: $Uri"
}

Log "설치 폴더: $Root"

# 다른 폴더에 이미 설치돼 있으면(바탕화면 바로가기 기준) 새로 설치하기 전에 확인한다.
# 기존 데이터를 두고 최신 버전으로 바꾸는 건 '이전 버전 갱신.bat' 이 한다.
if (-not (Test-Path -LiteralPath (Join-Path $Root 'venv\Scripts\python.exe'))) {
    $Old = $null
    try {
        $desk = [Environment]::GetFolderPath('Desktop')
        $lnk = Join-Path $desk '로컬 스튜디오.lnk'
        if (-not (Test-Path -LiteralPath $lnk)) { $lnk = Join-Path $desk '로컬 이미지 스튜디오.lnk' }   # 2026.12.07 판까지의 이름
        if (Test-Path -LiteralPath $lnk) {
            $Old = Split-Path -Parent ((New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath)
        }
    } catch { $Old = $null }
    if ($Old -and ($Old -ne $Root) -and (Test-Path -LiteralPath (Join-Path $Old 'venv\Scripts\python.exe'))) {
        Write-Host ''
        Write-Host "이미 설치된 로컬 스튜디오가 있어요: $Old"
        Write-Host "기존 라이브러리·기록·이미지를 그대로 두고 최신 버전으로 바꾸려면 이 창을 닫고 '이전 버전 갱신.bat' 을 실행하세요."
        $ans = Read-Host '그래도 이 폴더에 따로 새로 설치할까요? (고른 모델을 새로 받아요) [y/N]'
        if (-not ($ans -match '^\s*([Yy]|ㅛ|예|네|응)')) {
            Log '새 설치 취소 (기존 설치가 있음)'
            exit 3
        }
    }
}
$UvDir = Join-Path $Tools 'uv'
$UvExe = Join-Path $UvDir 'uv.exe'
if (-not (Test-Path $UvExe)) {
    $zip = Join-Path $Tools 'uv-x86_64-pc-windows-msvc.zip'
    $base = 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip'
    Log "uv 다운로드: $base"
    Get-WithRetry $base $zip
    Get-WithRetry "$base.sha256" "$zip.sha256"
    $expected = ((Get-Content "$zip.sha256" -Raw).Trim() -split '\s+')[0].ToLower()
    $actual = (Get-FileHash -Algorithm SHA256 -Path $zip).Hash.ToLower()
    Log "uv zip SHA256 원격=$expected 로컬=$actual"
    if ($expected -ne $actual) { throw 'uv 체크섬 불일치 - 설치를 중단합니다.' }
    New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
    Expand-Archive -Path $zip -DestinationPath $UvDir -Force
    if (-not (Test-Path $UvExe)) {
        $found = Get-ChildItem -Path $UvDir -Recurse -Filter 'uv.exe' | Select-Object -First 1
        if ($found) { Copy-Item $found.FullName $UvExe } else { throw 'uv.exe 를 찾지 못했습니다.' }
    }
}
$uvver = & $UvExe --version
Log "uv 준비 완료: $uvver"

# uv 가 관리하는 Python 은 이 폴더 안에만 설치 (시스템 Python 사용 안 함)
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools 'python'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_PYTHON_DOWNLOADS = 'automatic'

Log 'Python 3.12 설치(이미 있으면 건너뜀)'
& $UvExe python install 3.12
if ($LASTEXITCODE -ne 0) { throw "Python 설치 실패 (code $LASTEXITCODE)" }

$Venv = Join-Path $Root 'venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $Py)) {
    Log "가상환경 생성: $Venv"
    & $UvExe venv $Venv --python 3.12 --seed
    if ($LASTEXITCODE -ne 0) { throw "가상환경 생성 실패 (code $LASTEXITCODE)" }
}
$pyver = & $Py --version
Log "가상환경 Python: $pyver"

Log '설치 본체(setup.py) 실행'
$SetupPy = Join-Path $PSScriptRoot 'setup.py'
if ($Rest) { & $Py -X utf8 $SetupPy @Rest } else { & $Py -X utf8 $SetupPy }
$code = $LASTEXITCODE
Log "setup.py 종료 코드: $code"
exit $code
