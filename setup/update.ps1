# 로컬 스튜디오 — 이전 버전 갱신 (Windows PowerShell 5.1 호환)
# 기존 설치 폴더를 찾아 그 폴더의 venv Python 으로 setup\update.py 를 실행한다.
#  찾는 순서: bat 에 끌어다 놓은 폴더 → 이 설치본을 기존 폴더에 바로 푼 경우 → 바탕화면 바로가기 → 폴더 고르기 창
param([Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$Src = Split-Path -Parent $PSScriptRoot

function Test-Install([string]$p) {
    if (-not $p) { return $false }
    $a = Test-Path -LiteralPath (Join-Path $p '실행.bat')
    $b = Test-Path -LiteralPath (Join-Path $p 'app\server.py')
    $c = Test-Path -LiteralPath (Join-Path $p 'venv\Scripts\python.exe')
    return ($a -and $b -and $c)
}
function Test-Yes([string]$a) { return (-not $a) -or ($a -match '^\s*([Yy]|ㅛ|예|네|응)') }

$Dst = $null
$Extra = @()
foreach ($a in @($Rest)) {
    if (-not $a) { continue }
    if ("$a".StartsWith('--')) { $Extra += "$a"; continue }
    if ((-not $Dst) -and (Test-Install "$a")) { $Dst = (Resolve-Path -LiteralPath "$a").Path }
}
if (-not $Dst -and (Test-Install $Src)) { $Dst = $Src }
if (-not $Dst) {
    try {
        $desk = [Environment]::GetFolderPath('Desktop')
        $lnk = Join-Path $desk '로컬 스튜디오.lnk'
        if (-not (Test-Path -LiteralPath $lnk)) { $lnk = Join-Path $desk '로컬 이미지 스튜디오.lnk' }   # 2026.12.07 판까지의 이름
        if (Test-Path -LiteralPath $lnk) {
            $t = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath
            $cand = Split-Path -Parent $t
            if (Test-Install $cand) {
                Write-Host ''
                Write-Host "바탕화면 바로가기에서 찾은 기존 설치 폴더: $cand"
                if (Test-Yes (Read-Host '이 폴더를 갱신할까요? [Y/n]')) { $Dst = $cand }
            }
        }
    } catch {}
}
if (-not $Dst) {
    Write-Host ''
    Write-Host '갱신할 기존 LocalImageStudio 폴더(실행.bat 이 있는 폴더)를 골라 주세요. 창이 안 보이면 작업 표시줄을 확인하세요.'
    Add-Type -AssemblyName System.Windows.Forms
    $owner = New-Object System.Windows.Forms.Form
    $owner.TopMost = $true
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = '갱신할 기존 LocalImageStudio 폴더를 골라 주세요 (실행.bat · app · venv 가 있는 폴더)'
    $dlg.ShowNewFolderButton = $false
    while (-not $Dst) {
        if ($dlg.ShowDialog($owner) -ne [System.Windows.Forms.DialogResult]::OK) {
            Write-Host '[취소] 폴더를 고르지 않아 갱신하지 않았어요.'
            exit 3
        }
        if (Test-Install $dlg.SelectedPath) { $Dst = $dlg.SelectedPath }
        else { Write-Host "[안내] $($dlg.SelectedPath) 는 설치 폴더가 아니에요(실행.bat · app · venv 가 있어야 해요). 다시 골라 주세요." }
    }
    $owner.Dispose()
}

$Py = Join-Path $Dst 'venv\Scripts\python.exe'
& $Py -X utf8 (Join-Path $PSScriptRoot 'update.py') --src $Src --dst $Dst @Extra
exit $LASTEXITCODE
