# -*- coding: utf-8 -*-
"""LocalImageStudio 설치 공용 도구 (표준 라이브러리만 사용)."""
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETUP_DIR = ROOT / "setup"
COMFY_DIR = ROOT / "comfyui"
MODELS_DIR = ROOT / "models"
VENV_DIR = ROOT / "venv"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"
UV_EXE = ROOT / "tools" / "uv" / "uv.exe"
LOGS_DIR = ROOT / "logs"
DIAG_DIR = ROOT / "diag"
LOCK_DIR = ROOT / "lock"
DL_DIR = ROOT / "tools" / "downloads"
STATE_FILE = ROOT / "setup_state.json"

UA = "LocalImageStudio-setup/1.0"

for _d in (LOGS_DIR, DIAG_DIR, LOCK_DIR, DL_DIR, MODELS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

_STAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_FILE = LOGS_DIR / f"setup_{_STAMP}.log"


def log(msg, level="INFO"):
    line = f"[{datetime.datetime.now().strftime('%H:%M:%S')}] [{level}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def run(cmd, timeout=None, log_name=None, env=None, cwd=None, check=False):
    """명령 실행. 출력은 logs/<log_name>.log 에 저장하고 (returncode, 출력) 반환."""
    cmd = [str(c) for c in cmd]
    log("실행: " + " ".join(cmd if len(" ".join(cmd)) < 400 else cmd[:6] + ["..."]))
    e = os.environ.copy()
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    if env:
        e.update(env)
    creation = 0
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=e, cwd=cwd,
                           creationflags=creation)
        out = (p.stdout or b"") + (b"\n" + p.stderr if p.stderr else b"")
        text = decode_bytes(out)
        rc = p.returncode
    except subprocess.TimeoutExpired as ex:
        text = decode_bytes((ex.stdout or b"") + (ex.stderr or b"")) + "\n[TIMEOUT]"
        rc = -999
    except FileNotFoundError as ex:
        text = f"[NOT FOUND] {ex}"
        rc = -998
    if log_name:
        with open(LOGS_DIR / f"{log_name}.log", "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.datetime.now().isoformat()} :: {' '.join(cmd)}\n")
            f.write(text)
            f.write(f"\n===== returncode={rc}\n")
    if check and rc != 0:
        raise RuntimeError(f"명령 실패(rc={rc}): {' '.join(cmd[:4])} ...\n{text[-2000:]}")
    return rc, text


def run_stream(cmd, log_name, env=None, cwd=None):
    """출력이 긴 명령(패키지 설치 등)을 실시간으로 화면과 로그에 함께 표시."""
    cmd = [str(c) for c in cmd]
    log("실행: " + " ".join(cmd))
    e = os.environ.copy()
    e["PYTHONIOENCODING"] = "utf-8"
    if env:
        e.update(env)
    with open(LOGS_DIR / f"{log_name}.log", "a", encoding="utf-8") as lf:
        lf.write(f"\n===== {datetime.datetime.now().isoformat()} :: {' '.join(cmd)}\n")
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=e, cwd=cwd)
        for raw in iter(p.stdout.readline, b""):
            line = decode_bytes(raw).rstrip()
            try:
                print("   " + line, flush=True)
            except UnicodeEncodeError:
                pass
            lf.write(line + "\n")
        p.wait()
        lf.write(f"===== returncode={p.returncode}\n")
    return p.returncode


def decode_bytes(b):
    if not b:
        return ""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return b.decode("utf-16")
        except Exception:
            pass
    for enc in ("utf-8", "cp949"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace")


def powershell_json(script, timeout=120):
    """PowerShell 스크립트를 실행하고 JSON 출력을 파싱."""
    full = ("$ErrorActionPreference='SilentlyContinue';"
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;" + script)
    rc, out = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-Command", full], timeout=timeout, log_name="sysinfo_raw")
    out = out.strip()
    start = min([i for i in (out.find("{"), out.find("[")) if i >= 0], default=-1)
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except Exception:
        # 뒤쪽 stderr 가 붙은 경우를 대비해 마지막 닫는 괄호까지 자름
        end = max(out.rfind("}"), out.rfind("]"))
        try:
            return json.loads(out[start:end + 1])
        except Exception:
            return None


def http_get_json(url, headers=None, timeout=30):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.2f} TB"


def is_windows():
    return os.name == "nt"
