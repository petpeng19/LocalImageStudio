# -*- coding: utf-8 -*-
"""선별 갤러리의 '자동 선별' 버튼 ↔ 자동선별\\auto_curate.py 연결.

버튼을 누르면 자동 선별 도구를 별도 프로세스로 돌리고(앱이 멈추지 않게), 진행 로그를 모아 둔다.
도구는 앱의 /api/gallery · /api/curate 를 그대로 써서 ★선별/✕제외를 표시한다.
"""
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from lis_paths import ROOT, VENV_PY

TOOL_DIR = ROOT / "자동선별"
TOOL = TOOL_DIR / "auto_curate.py"
REPORT_DIR = TOOL_DIR / "결과"

_lock = threading.Lock()
ST = {"running": False, "log": [], "code": None, "report": None, "started": None, "finished": None, "dry": False,
      "scene": ""}


def installed():
    return TOOL.exists() and any((TOOL_DIR / "model").glob("*/model.safetensors"))


def status():
    with _lock:
        d = dict(ST)
        d["log"] = ST["log"][-300:]
    d["installed"] = installed()
    d["tool_exists"] = TOOL.exists()
    return d


def _reader(proc):
    rep = None
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        m = re.search(r"결과 보고서:\s*(.+\.html)\s*$", line)
        if m:
            rep = re.split(r"[\\/]", m.group(1).strip())[-1]
        with _lock:
            ST["log"].append(line)
    code = proc.wait()
    with _lock:
        ST.update(running=False, code=code, report=rep, finished=time.time())


def start(body):
    if not TOOL.exists():
        return {"error": "자동선별 도구가 없습니다 (설치 폴더\\자동선별\\auto_curate.py)"}
    if not installed():
        return {"error": "태거 모델이 아직 없습니다. '자동선별\\설치.bat' 을 먼저 실행해 주세요."}
    with _lock:
        if ST["running"]:
            return {"error": "자동 선별이 이미 실행 중입니다"}
        dry = bool(body.get("dry_run"))
        scene = str(body.get("scene") or "")
        ST.update(running=True, log=[], code=None, report=None, started=time.time(), finished=None, dry=dry,
                  scene=scene)
    py = str(VENV_PY) if VENV_PY.exists() else sys.executable
    args = [py, "-X", "utf8", str(TOOL), "--no-open", "--app-report"]
    if dry:
        args.append("--dry-run")
    if scene and scene != "__none__":
        args += ["--scene", scene]
    cnt = body.get("count")
    if cnt:
        args += ["--count", str(max(1, min(50, int(cnt))))]
    grp = [str(g) for g in (body.get("groups") or []) if str(g).strip()][:50]
    if grp:
        args += ["--group", *grp]
    ban = [str(t).strip().replace(" ", "_") for t in (body.get("ban") or [])]
    ban = [t for t in ban if re.fullmatch(r"[\w()'\-:.]{1,60}", t)][:30]
    if ban:
        args += ["--ban", *ban]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(args, cwd=str(TOOL_DIR), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env, creationflags=flags)
    except Exception as e:
        with _lock:
            ST.update(running=False, code=-1, finished=time.time())
            ST["log"].append(f"[오류] 실행하지 못했습니다: {e}")
        return {"error": f"실행하지 못했습니다: {e}"}
    threading.Thread(target=_reader, args=(proc,), daemon=True).start()
    return {"ok": True}


def report_file(name):
    """결과 보고서 HTML 경로(결과 폴더 밖은 막음)."""
    name = Path(str(name or "")).name
    if not name.endswith(".html"):
        return None
    p = (REPORT_DIR / name).resolve()
    try:
        p.relative_to(REPORT_DIR.resolve())
    except ValueError:
        return None
    return p if p.exists() else None
