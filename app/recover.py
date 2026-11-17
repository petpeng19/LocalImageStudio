# -*- coding: utf-8 -*-
"""복구: 이 앱이 시작한 프로세스만 찾아 종료하고 실행 잠금을 정리한다.

다른 Python 프로그램, 기존 ComfyUI 데스크톱 앱, reForge 등은 명령줄 경로로 구분해 건드리지 않는다.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lis_paths import COMFY_DIR, INSTANCE_FILE, LOCK_FILE, ROOT  # noqa: E402


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    import psutil
    import winutil
    ours_comfy = str((COMFY_DIR / "main.py")).lower()
    ours_server = str((ROOT / "app" / "server.py")).lower()
    me = psutil.Process().pid
    killed = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cl = " ".join(p.info.get("cmdline") or []).lower()
        except Exception:
            continue
        if p.info["pid"] == me:
            continue
        if ours_comfy in cl or ours_server in cl:
            try:
                for c in p.children(recursive=True):
                    # 앱이 띄운 웹 브라우저는 사용자가 쓰는 창이라 끄지 않는다
                    try:
                        if (c.name() or "").lower() in winutil.BROWSER_EXES:
                            continue
                    except Exception:
                        pass
                    c.kill()
                p.kill()
                killed.append((p.info["pid"], "내부 엔진" if ours_comfy in cl else "앱 서버"))
            except Exception as e:
                print(f"PID {p.info['pid']} 종료 실패: {e}")
    for f in (INSTANCE_FILE, LOCK_FILE):
        try:
            f.unlink()
        except Exception:
            pass
    if killed:
        for pid, kind in killed:
            print(f"종료함: {kind} (PID {pid})")
    else:
        print("정리할 프로세스가 없었습니다(이미 종료됨).")
    print("실행 잠금 파일을 정리했습니다. 이제 '로컬 이미지 스튜디오' 를 다시 실행하세요.")


if __name__ == "__main__":
    main()
