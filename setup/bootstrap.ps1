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
