# -*- coding: utf-8 -*-
"""로컬 스튜디오 — 이전 버전 갱신.

새 설치본(--src)에 들어 있는 앱 파일로 기존 설치 폴더(--dst)를 최신 버전으로 바꾼다.
  - 바꾸는 것: 이 설치본에 들어 있는 파일(앱 코드·설치 스크립트·안내문)만. 내용이 같은 파일은 건드리지 않는다.
  - 건드리지 않는 것: data(라이브러리·생성 기록·선별 상태), 출력 이미지, models, venv, comfyui 엔진,
    LoRA 학습 결과(trainer), 로그. 자동선별\\설정.yaml 처럼 사용자가 고쳐 쓰는 설정 파일도 그대로 둔다.
  - 덮어쓰기 전 파일은 기존 폴더의 _갱신_백업\\<날짜> 에 같은 경로로 보관한다(되돌리기용).
  - 자동 검열 실행기(onnxruntime)가 venv 에 없으면 넣는다(다른 패키지는 건드리지 않음).
  - 이미지 모델은 앱의 ☰ → '이미지 모델 받기·지우기' 에서 받는다(--moss yes 면 여기서 MOSS-Image 를 받음).
기존 Python·GPU 드라이버·다른 AI 앱은 건드리지 않는다.
"""
import argparse
import filecmp
import subprocess
import json
import os
import shutil
import socket
import sys
import time
from pathlib import Path

# 설치본에 없어야 하는(=절대 덮어쓰지 않는) 사용자 데이터·내려받은 파일 폴더
PROTECTED_TOP = {"data", "출력 이미지", "models", "venv", "comfyui", "trainer", "tools", "logs", "lock",
                 "diag", "테스트 입력", "R2업로드", "_갱신_백업", "llm_runtime"}
PROTECTED_FILES = {"setup_state.json"}
# 패치 묶음에만 있는 안내 파일: 설치 폴더로 복사하지 않는다
PATCH_INFO = "patch.json"
SKIP_ROOT = {PATCH_INFO, "패치_읽어주세요.txt"}
FULL_URL = "https://github.com/petpeng19/LocalImageStudio"
# 사용자가 직접 고쳐 쓰는 설정: 기존 폴더에 있으면 그대로 둔다
KEEP_IF_EXISTS = {"자동선별/설정.yaml"}
SKIP_PARTS = {"__pycache__", ".venv"}
ONNX = "onnxruntime==1.32.0"
APP_PORT = 7865


class UpdateError(RuntimeError):
    pass


def is_install(p: Path) -> bool:
    return (p / "실행.bat").exists() and (p / "app" / "server.py").exists() and \
        (p / "venv" / "Scripts" / "python.exe").exists()


def app_running(port=APP_PORT):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def read_version(root: Path):
    try:
        return json.loads((root / "app" / "version.json").read_text(encoding="utf-8")).get("version")
    except Exception:
        return None


def package_files(src: Path):
    """설치본 안의 파일 목록(상대 경로, / 구분)."""
    out = []
    for p in sorted(src.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src)
        if any(part in SKIP_PARTS for part in rel.parts) or p.suffix == ".pyc":
            continue
        r = rel.as_posix()
        if r in SKIP_ROOT:
            continue
        if rel.parts[0] in PROTECTED_TOP or r in PROTECTED_FILES:
            raise UpdateError(f"설치본에 사용자 데이터 폴더가 들어 있어요({r}). 설치본이 손상됐을 수 있어 멈춥니다.")
        out.append(r)
    return out


def plan(src: Path, dst: Path, files):
    """각 파일을 new(새 파일) / changed(바뀜) / same(같음) / kept(사용자 설정이라 유지) 로 나눈다."""
    res = []
    for r in files:
        s, d = src / r, dst / r
        if not d.exists():
            res.append((r, "new"))
        elif r in KEEP_IF_EXISTS:
            res.append((r, "kept" if not filecmp.cmp(s, d, shallow=False) else "same"))
        elif filecmp.cmp(s, d, shallow=False):
            res.append((r, "same"))
        else:
            res.append((r, "changed"))
    return res


def copy_atomic(s: Path, d: Path):
    d.parent.mkdir(parents=True, exist_ok=True)
    tmp = d.with_name(d.name + ".lis_new")
    if tmp.is_dir() or d.is_dir():
        raise OSError(f"{d} 자리에 폴더가 있어 파일을 쓸 수 없어요")
    shutil.copyfile(s, tmp)
    shutil.copystat(s, tmp)
    os.replace(tmp, d)


def apply(src: Path, dst: Path, steps, log):
    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak = dst / "_갱신_백업" / stamp
    changed = [r for r, a in steps if a == "changed"]
    new = [r for r, a in steps if a == "new"]
    # 1) 바뀌는 파일을 먼저 전부 백업한 뒤 2) 복사한다 (백업이 하나라도 실패하면 아무것도 바꾸지 않음)
    try:
        for r in changed:
            b = bak / r
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst / r, b)
    except Exception as e:
        raise UpdateError(f"바꾸기 전 파일을 백업하지 못해 아무것도 바꾸지 않았어요({e}). "
                          "앱이 완전히 꺼졌는지, 디스크 공간이 있는지 확인하고 다시 실행해 주세요.")
    done = []
    try:
        for r in changed + new:
            copy_atomic(src / r, dst / r)
            done.append(r)
    except Exception as e:
        log(f"[오류] 복사 중 문제가 생겼어요: {e}. 이미 바꾼 {len(done)}개 파일을 백업에서 되돌립니다.")
        for r in done:
            if (bak / r).exists():
                copy_atomic(bak / r, dst / r)
            else:
                try:
                    (dst / r).unlink()
                except OSError:
                    pass
        raise UpdateError("갱신하지 못했어요. 기존 버전은 그대로예요. 앱이 완전히 꺼졌는지 확인하고 다시 실행해 주세요.")
    return bak if changed else None


def install_lis_nodes(dst: Path, bak_root: Path, log):
    """앱 전용 ComfyUI 노드(setup/custom_nodes/*.py)를 엔진 폴더에 맞춰 둔다(설치.bat 와 같은 동작)."""
    src = dst / "setup" / "custom_nodes"
    cn = dst / "comfyui" / "custom_nodes"
    if not src.exists() or not cn.exists():
        return
    for f in sorted(src.glob("*.py")):
        d = cn / f.name
        if d.exists() and filecmp.cmp(f, d, shallow=False):
            continue
        if d.exists():
            b = bak_root / "comfyui" / "custom_nodes" / f.name
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d, b)
        copy_atomic(f, d)
        log(f"  앱 전용 엔진 노드 맞춤: {f.name}")


# ------------------------------------------------------------------ 자동 검열 실행기
def has_onnx(dst: Path):
    py = dst / "venv" / "Scripts" / "python.exe"
    try:
        r = subprocess.run([str(py), "-c", "import onnxruntime"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def step_onnx(dst: Path, log):
    """자동 검열(선별 갤러리)이 검출 모델을 CPU 로 돌릴 때 쓰는 onnxruntime. 없을 때만, 의존성은 건드리지 않고 넣는다."""
    if has_onnx(dst):
        log("[자동 검열] 실행기(onnxruntime)가 이미 있어요 — 건너뜀")
        return True
    py = dst / "venv" / "Scripts" / "python.exe"
    uv = dst / "tools" / "uv" / "uv.exe"
    cmd = ([str(uv), "pip", "install", "--python", str(py), "--no-deps", ONNX] if uv.exists()
           else [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-deps", ONNX])
    log(f"[자동 검열] 실행기 설치: {ONNX} (약 15MB, 다른 패키지는 그대로)")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        rc, out = r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        rc, out = -1, f"{type(e).__name__}: {e}"
    if rc != 0 or not has_onnx(dst):
        log("[자동 검열] 실행기를 넣지 못했어요. 앱은 그대로 쓸 수 있고, 자동 검열만 안 돼요. 인터넷 연결을 확인하고 이 갱신을 다시 실행하세요.")
        log("   " + out.strip()[-400:])
        return False
    log("[자동 검열] 실행기 설치 완료")
    return True


# ------------------------------------------------------------------ MOSS-Image
def moss_files(dst: Path):
    m = json.loads((dst / "setup" / "models_manifest.json").read_text(encoding="utf-8"))
    return [x for x in m["files"] if x.get("model") == "moss"]


def moss_missing(dst: Path):
    return [x for x in moss_files(dst)
            if not (dst / "models" / x["dest_dir"] / Path(x["path"]).name).exists()]


def comfy_has_moss(dst: Path):
    c = dst / "comfyui" / "comfy"
    return (c / "ldm" / "moss_image" / "model.py").exists() and (c / "text_encoders" / "moss_image.py").exists()


def ask_yes(q, default=True):
    try:
        a = input(q).strip().lower()
    except EOFError:
        return default
    if not a:
        return default
    return a[0] in ("y", "ㅛ", "예", "네", "응")


def step_moss(dst: Path, mode, log):
    missing = moss_missing(dst)
    if not missing:
        log("[MOSS-Image] 모델 파일이 이미 다 있어요 — 건너뜀")
        return True
    if mode == "no":
        log("[MOSS-Image] 받지 않음 — 쓰려면 앱의 ☰ → '이미지 모델 받기·지우기' 에서 받으세요.")
        return True
    if not comfy_has_moss(dst):
        log("[MOSS-Image] 이 설치의 ComfyUI 엔진이 MOSS-Image 를 지원하지 않는 예전 버전이에요.")
        log("             기존 폴더의 설치.bat 을 다시 실행하면 엔진을 최신으로 바꿔요(처음 묻는 목록에서 MOSS 를 고르면 모델도 받아요).")
        return True
    if (mode == "ask" and not ask_yes(
            "\nMOSS-Image 모델(글자·레이아웃에 강한 5B 모델, 약 15.5GB)을 지금 받을까요? [Y/n] ")):
        log("[MOSS-Image] 받지 않음 — 쓰려면 앱의 ☰ → '이미지 모델 받기·지우기' 에서 받으세요.")
        return True
    log("[MOSS-Image] 모델 다운로드 시작 (끊기면 다시 실행하면 이어받아요)")
    sys.path.insert(0, str(dst / "setup"))
    import download  # noqa: E402  (갱신된 기존 폴더의 download.py)
    res = download.process_manifest(dst / "setup" / "models_manifest.json", ["moss"],
                                    reuse_dirs=[Path.home() / "Documents" / "ComfyUI" / "models"])
    ok = [r for r in res if r.get("status") in ("downloaded", "already_present", "reused_copy")]
    for r in res:
        log(f"   - {r['file']}: {r.get('status')} {r.get('error', '')}")
    if len(ok) != len(res) or not res:
        log("[MOSS-Image] 일부 파일을 받지 못했어요. 인터넷 연결과 디스크 공간을 확인하고 다시 실행하면 이어서 받아요.")
        return False
    return True


# ------------------------------------------------------------------ 실행
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--moss", choices=["ask", "yes", "no"], default="no")   # 이제 모델은 앱에서 골라 받는다
    a = ap.parse_args()
    src, dst = Path(a.src).resolve(), Path(a.dst).resolve()

    (dst / "logs").mkdir(parents=True, exist_ok=True)
    logf = open(dst / "logs" / time.strftime("update_%Y%m%d_%H%M%S.log"), "a", encoding="utf-8")

    def log(m):
        print(m, flush=True)
        logf.write(time.strftime("[%H:%M:%S] ") + m + "\n")
        logf.flush()

    if not is_install(dst):
        raise UpdateError(f"{dst} 는 로컬 스튜디오 설치 폴더가 아니에요(실행.bat · app · venv 가 있어야 해요).")
    if not (src / "app" / "server.py").exists() or not (src / "setup" / "update.py").exists():
        raise UpdateError("설치본 폴더를 찾지 못했어요. 압축을 모두 푼 뒤 그 안의 '이전 버전 갱신.bat' 을 실행해 주세요.")
    if app_running():
        raise UpdateError("로컬 스튜디오가 켜져 있어요. 앱(검은 창)을 닫은 뒤 다시 실행해 주세요.")

    # 패치 묶음(바뀐 파일만 든 것)은 정해진 이전 버전에만 쓴다. 더 옛날 버전은 전체 설치본으로 갱신해야 파일이 맞는다
    pinfo = src / PATCH_INFO
    if pinfo.exists():
        p = json.loads(pinfo.read_text(encoding="utf-8"))
        cur = read_version(dst)
        if cur != p.get("to") and cur not in (p.get("from") or []):
            raise UpdateError(
                f"이 패치는 {', '.join(p.get('from') or [])} 버전에서 {p.get('to')} 로 바꾸는 패치예요. "
                f"지금 설치는 {cur or '그보다 이전 버전'}이라 이 패치로는 갱신할 수 없어요.\n"
                f"       {FULL_URL} 에서 Code → Download ZIP 으로 전체 설치본을 받아 압축을 풀고, "
                "그 안의 '이전 버전 갱신.bat' 을 실행하세요(데이터는 그대로 둬요).")

    old_v, new_v = read_version(dst) or "이전 버전", read_version(src) or "?"
    log(f"갱신할 폴더: {dst}")
    log(f"버전: {old_v} → {new_v}")
    log("건드리지 않는 것: data(라이브러리·기록·선별·LLM 대화), 출력 이미지, models, venv, comfyui 엔진, LoRA 학습 결과, LLM 실행 프로그램")

    bak = None
    if src == dst:
        log("[1/3] 설치본을 기존 폴더에 바로 풀어 놓은 상태라 파일 복사는 건너뜀")
    else:
        steps = plan(src, dst, package_files(src))
        n = {k: sum(1 for _, x in steps if x == k) for k in ("changed", "new", "same", "kept")}
        log(f"[1/3] 앱 파일: 바뀜 {n['changed']}개, 새 파일 {n['new']}개, 같음 {n['same']}개, 사용자 설정 유지 {n['kept']}개")
        for r, x in steps:
            if x in ("changed", "new", "kept"):
                log(f"   {'바뀜' if x == 'changed' else '새 파일' if x == 'new' else '유지(사용자 설정)'}  {r}")
        bak = apply(src, dst, steps, log)
        if bak:
            log(f"   바꾸기 전 파일 보관: {bak}")
    install_lis_nodes(dst, bak or dst / "_갱신_백업" / time.strftime("%Y%m%d_%H%M%S"), log)

    log("[2/3] 자동 검열 실행기 확인")
    onnx_ok = step_onnx(dst, log)
    log("[3/3] MOSS-Image 확인")
    moss_ok = step_moss(dst, a.moss, log)

    log("")
    log(f"[완료] {new_v} 버전으로 갱신했어요. 실행.bat(또는 바탕화면 바로가기)으로 앱을 켜세요.")
    if bak:
        log(f"       되돌리려면 {bak} 안의 파일을 같은 위치에 다시 복사하면 돼요.")
    logf.close()
    return 0 if moss_ok and onnx_ok else 4


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UpdateError as e:
        print(f"\n[중단] {e}")
        sys.exit(2)
    except KeyboardInterrupt:
        print("\n[중단] 사용자가 멈췄어요. 다시 실행하면 이어서 해요.")
        sys.exit(2)
    except Exception as e:
        print(f"\n[오류] 예상하지 못한 문제가 생겼어요: {type(e).__name__}: {e}")
        print("       logs 폴더의 update_*.log 를 확인하고 다시 실행해 주세요.")
        sys.exit(1)
