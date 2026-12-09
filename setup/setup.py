# -*- coding: utf-8 -*-
"""LocalImageStudio 설치 본체. bootstrap.ps1 이 만든 venv 의 Python 으로 실행된다.

단계(이미 끝난 단계는 건너뜀, 실패해도 독립 단계는 계속 진행):
  1 sysinfo      PC 사양·기존 환경 조사
  2 comfyui      ComfyUI 최신 릴리스 소스 설치(기존 ComfyUI 데스크톱 앱과 별도)
  3 torch        CUDA 빌드 PyTorch 설치
  4 reqs         ComfyUI 의존성 설치
  5 triton       triton-windows (INT8 고속 커널용, 실패해도 계속)
  6 gpucheck     실제 GPU 연산 백엔드 시험
  7 lock         패키지 버전 잠금 파일 작성
  8 models       모델 다운로드(이어받기·sha256 검증)
  9 diag         ComfyUI 시험 기동 → 노드 정보·템플릿 수집
 10 ref_adapter  캐릭터 참조 노드·LoRA (검토해 고정한 커밋만, 파일 해시 확인 후 설치)
 11 autocurate   자동 선별 태거(timm + 태거 모델)
 12 trainer      LoRA 학습 도구(sd-scripts + 전용 가상환경)
 13 censor_rt    자동 검열 실행기(onnxruntime, CPU 로만 돎 — 검출 모델은 앱에서 처음 쓸 때 받음)
 14 shortcut     바탕화면 바로가기 생성
 받을 이미지 모델은 설치를 시작할 때 한 번 묻는다(setup/choose_models.py, --only-models 로 미리 정할 수 있음).
 10~13 은 선택 기능이라 실패해도 앱 설치는 끝난 것으로 보고, 설치.bat 를 다시 실행하면 이어서 시도한다.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lis_common import (COMFY_DIR, DIAG_DIR, DL_DIR, LOCK_DIR, LOG_FILE, LOGS_DIR, MODELS_DIR, ROOT,
                        UV_EXE, VENV_PY, http_get_json, human, load_state, log, run, run_stream,
                        save_state, write_json)

PINNED_COMFY_TAG = "v0.44.2"   # 조사 시점 최신 안정판. GitHub API 조회가 되면 그 시점 최신 릴리스 사용
MIN_COMFY = (0, 40, 0)          # Qwen-Image 2.1 Turbo / 저VRAM 모드가 들어간 버전 이상
TORCH_INDEXES = ["https://download.pytorch.org/whl/cu130", "https://download.pytorch.org/whl/cu128"]
OUTPUT_DIR = ROOT / "출력 이미지"
DATA_DIR = ROOT / "data"


def ver_tuple(tag):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", tag or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def uv(*args, log_name="uv", stream=True):
    cmd = [UV_EXE, *args]
    if stream:
        return run_stream(cmd, log_name)
    return run(cmd, log_name=log_name)[0]


# ---------------------------------------------------------------- steps
def step_sysinfo(state):
    import sysinfo
    rep = sysinfo.collect()
    mem = rep.get("memory", {})
    state["sysinfo"] = {"commit_limit": mem.get("commit_limit_bytes"),
                        "ram_total": mem.get("ram_total_bytes"),
                        "gpus": rep.get("nvidia_smi", {}).get("gpus", [])}
    if mem.get("commit_limit_bytes") and mem.get("ram_total_bytes"):
        pagefile = mem["commit_limit_bytes"] - mem["ram_total_bytes"]
        if pagefile < 8 * 1024 ** 3:
            log(f"주의: 페이지 파일이 약 {human(pagefile)} 로 작습니다. 대형 모델(Krea 2, Qwen-Image 2.1) "
                f"적재 중 '페이징 파일이 너무 작습니다' 오류가 날 수 있습니다. 자세한 내용은 설명서 참고.", "WARN")
    return True



def install_lis_nodes():
    """앱 전용 ComfyUI 노드(setup/custom_nodes/*.py)를 comfyui/custom_nodes 로 복사."""
    src = Path(__file__).resolve().parent / "custom_nodes"
    dst = COMFY_DIR / "custom_nodes"
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.glob("*.py")):
        shutil.copy2(f, dst / f.name)
        log(f"앱 전용 노드 설치: {f.name}")


def step_comfyui(state):
    tag = None
    try:
        rel = http_get_json("https://api.github.com/repos/comfyanonymous/ComfyUI/releases/latest")
        tag = rel.get("tag_name")
        log(f"GitHub 최신 ComfyUI 릴리스: {tag} ({rel.get('published_at')})")
    except Exception as e:
        log(f"GitHub API 조회 실패({e}) → 고정 버전 {PINNED_COMFY_TAG} 사용", "WARN")
    if not tag or ver_tuple(tag) < MIN_COMFY:
        tag = PINNED_COMFY_TAG
    marker = COMFY_DIR / ".lis_version.json"
    if marker.exists():
        cur = json.loads(marker.read_text(encoding="utf-8"))
        if cur.get("tag") == tag and (COMFY_DIR / "main.py").exists():
            log(f"ComfyUI {tag} 이미 설치됨 — 건너뜀")
            state["comfyui_tag"] = tag
            install_lis_nodes()
            return True
    from download import download_url, sha256_file
    url = f"https://github.com/comfyanonymous/ComfyUI/archive/refs/tags/{tag}.zip"
    zpath = DL_DIR / f"ComfyUI-{tag}.zip"
    if not zpath.exists():
        download_url(url, zpath, name=zpath.name)
    zsha = sha256_file(zpath)
    with zipfile.ZipFile(zpath) as z:
        bad = z.testzip()
        if bad:
            zpath.unlink()
            raise RuntimeError(f"ComfyUI 압축 파일 손상: {bad}")
        top = z.namelist()[0].split("/")[0]
        tmp = ROOT / "_comfy_extract"
        if tmp.exists():
            shutil.rmtree(tmp)
        z.extractall(tmp)
    src = tmp / top
    if COMFY_DIR.exists():
        old = ROOT / f"comfyui_old_{time.strftime('%Y%m%d_%H%M%S')}"
        log(f"기존 comfyui 폴더를 {old.name} 로 보관합니다")
        os.replace(COMFY_DIR, old)
    os.replace(src, COMFY_DIR)
    shutil.rmtree(tmp, ignore_errors=True)
    write_extra_model_paths()
    marker.write_text(json.dumps({"tag": tag, "zip_sha256_local": zsha, "source": url,
                                  "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                 ensure_ascii=False, indent=2), encoding="utf-8")
    state["comfyui_tag"] = tag
    log(f"ComfyUI {tag} 설치 완료 (소스 zip 로컬 sha256 {zsha})")
    install_lis_nodes()
    return True


def write_extra_model_paths():
    base = str(MODELS_DIR).replace("\\", "/")
    for sub in ("diffusion_models", "text_encoders", "vae", "loras", "upscale_models", "background_removal"):
        (MODELS_DIR / sub).mkdir(parents=True, exist_ok=True)
    yaml = ("# LocalImageStudio 가 관리하는 모델 폴더 (ComfyUI 업데이트와 분리)\n"
            "local_image_studio:\n"
            f"  base_path: \"{base}\"\n"
            "  is_default: true\n"
            "  diffusion_models: diffusion_models\n"
            "  text_encoders: text_encoders\n"
            "  vae: vae\n"
            "  loras: loras\n"
            "  upscale_models: upscale_models\n"
            "  background_removal: background_removal\n")
    (COMFY_DIR / "extra_model_paths.yaml").write_text(yaml, encoding="utf-8")


def torch_status():
    rc, out = run([VENV_PY, "-c",
                   "import json,torch;print('LISJSON'+json.dumps({'v':torch.__version__,'cuda':torch.version.cuda,"
                   "'avail':torch.cuda.is_available(),'name':torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}))"],
                  timeout=300, log_name="torch_check")
    for line in out.splitlines():
        if line.startswith("LISJSON"):
            return json.loads(line[7:])
    return None


def step_torch(state):
    st = torch_status()
    if st and st.get("avail") and st.get("cuda"):
        log(f"PyTorch {st['v']} (CUDA {st['cuda']}) 이미 설치됨, GPU 인식: {st['name']}")
        state["torch"] = st
        return True
    for idx in TORCH_INDEXES:
        log(f"PyTorch 설치 시도: {idx}")
        rc = uv("pip", "install", "--python", VENV_PY, "--reinstall-package", "torch",
                "torch", "torchvision", "torchaudio", "--index-url", idx, log_name="pip_torch")
        st = torch_status()
        if rc == 0 and st and st.get("avail"):
            log(f"PyTorch {st['v']} 설치 완료, CUDA {st['cuda']}, GPU: {st['name']}")
            state["torch"] = st
            state["torch_index"] = idx
            return True
        log(f"{idx} 로 설치했지만 GPU 사용 불가: {st}", "WARN")
    raise RuntimeError("CUDA 지원 PyTorch 를 설치하지 못했습니다. logs/pip_torch.log 확인")


def step_reqs(state):
    req = COMFY_DIR / "requirements.txt"
    rc = uv("pip", "install", "--python", VENV_PY, "-r", req, log_name="pip_requirements")
    if rc != 0:
        raise RuntimeError("ComfyUI 의존성 설치 실패. logs/pip_requirements.log 확인")
    st = torch_status()
    if not (st and st.get("avail")):
        log("의존성 설치 중 PyTorch 가 CPU 판으로 바뀌었습니다 → CUDA 판으로 복구", "WARN")
        idx = state.get("torch_index", TORCH_INDEXES[0])
        uv("pip", "install", "--python", VENV_PY, "--reinstall-package", "torch", "torch", "torchvision",
           "torchaudio", "--index-url", idx, log_name="pip_torch")
        st = torch_status()
        if not (st and st.get("avail")):
            raise RuntimeError("PyTorch CUDA 복구 실패")
    state["torch"] = st
    return True


def step_triton(state):
    # ComfyUI 0.44.0: comfy-kitchen 의 triton 백엔드는 --enable-triton-backend 로만 켜지는 선택 기능이고,
    # INT8/FP8 은 comfy-kitchen 에 포함된 컴파일된 CUDA 백엔드로 실행된다(comfy/quant_ops.py 확인).
    # 커뮤니티 패키지(triton-windows)는 기본 설치하지 않는다. 필요할 때만 --with-triton 으로 설치.
    if "--with-triton" not in sys.argv:
        log("triton-windows: 필요 없음(ComfyUI 기본은 CUDA 백엔드) — 설치하지 않음")
        state["triton"] = "not_installed_by_design"
        return True
    st = state.get("torch") or torch_status() or {}
    m = re.match(r"(\d+)\.(\d+)", st.get("v", ""))
    if not m:
        log("torch 버전을 알 수 없어 triton-windows 설치를 건너뜀", "WARN")
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    if major != 2 or minor < 6:
        log("이 torch 버전에 맞는 triton-windows 대응표가 없어 건너뜀", "WARN")
        return False
    spec = f"triton-windows>=3.{minor - 4},<3.{minor - 3}"
    rc = uv("pip", "install", "--python", VENV_PY, spec, log_name="pip_triton")
    if rc != 0:
        log("triton-windows 설치 실패 — INT8 고속 커널 없이 진행(속도 저하 가능). logs/pip_triton.log", "WARN")
        state["triton"] = None
        return False
    rc, out = run([VENV_PY, "-c", "import triton;print(triton.__version__)"], timeout=120,
                  log_name="pip_triton")
    state["triton"] = out.strip().splitlines()[-1] if rc == 0 else None
    log(f"triton-windows: {state['triton']}")
    return rc == 0


def step_gpucheck(state):
    rc, out = run([VENV_PY, ROOT / "setup" / "gpu_check.py"], timeout=600, log_name="gpu_check")
    p = DIAG_DIR / "gpu_check.json"
    if p.exists():
        g = json.loads(p.read_text(encoding="utf-8"))
        for k, v in (g.get("tests") or {}).items():
            log(f"  GPU 시험 {k}: {'성공' if v.get('ok') else '실패'} {v.get('info') or v.get('error')}")
        state["gpucheck"] = {k: v.get("ok") for k, v in (g.get("tests") or {}).items()}
    return rc == 0


def step_lock(state):
    rc, out = run([UV_EXE, "pip", "freeze", "--python", VENV_PY], log_name="uv")
    if rc == 0:
        (LOCK_DIR / "requirements.lock.txt").write_text(out.strip() + "\n", encoding="utf-8")
    rc2, uvv = run([UV_EXE, "--version"], log_name="uv")
    rc3, pyv = run([VENV_PY, "--version"], log_name="uv")
    write_json(LOCK_DIR / "versions.json", {
        "comfyui_tag": state.get("comfyui_tag"), "torch": state.get("torch"),
        "torch_index": state.get("torch_index"), "triton_windows": state.get("triton"),
        "uv": uvv.strip(), "python": pyv.strip(), "written_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    log("잠금 파일 작성: lock/requirements.lock.txt, lock/versions.json")
    return rc == 0


def step_models(state, only=None):
    from download import process_manifest
    home = Path.home()
    reuse = [home / "Documents" / "ComfyUI" / "models"]
    import choose_models  # 처음에 고른 모델만 받는다(나머지는 앱의 '이미지 모델 받기·지우기' 창에서)
    man, only = choose_models.prepare(ROOT / "setup" / "models_manifest.json", only, state)
    res = process_manifest(man, only, reuse_dirs=reuse)
    ok = [r for r in res if r.get("status") in ("downloaded", "already_present", "reused_copy")]
    bad = [r for r in res if r not in ok]
    log(f"모델 파일: 성공 {len(ok)}개, 실패/보류 {len(bad)}개")
    for b in bad:
        log(f"  - {b['file']}: {b.get('status')} {b.get('error', '')}", "ERROR")
    state["models"] = {r["file"]: r.get("status") for r in res}
    return not bad


def free_port(start):
    for p in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("빈 포트 없음")


def step_diag(state):
    port = free_port(8290)
    (DATA_DIR / "comfy_output").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "comfy_input").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "comfy_temp").mkdir(parents=True, exist_ok=True)
    logf = open(LOGS_DIR / "comfyui_diag_start.log", "w", encoding="utf-8")
    cmd = [str(VENV_PY), "-X", "utf8", str(COMFY_DIR / "main.py"), "--listen", "127.0.0.1", "--port",
           str(port), "--disable-auto-launch", "--offline", "--disable-product-tips",
           "--output-directory", str(DATA_DIR / "comfy_output"),
           "--input-directory", str(DATA_DIR / "comfy_input"),
           "--temp-directory", str(DATA_DIR / "comfy_temp")]
    log("ComfyUI 시험 기동: " + " ".join(cmd))
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.Popen(cmd, cwd=str(COMFY_DIR), stdout=logf, stderr=subprocess.STDOUT, env=env)
    base = f"http://127.0.0.1:{port}"
    ok = False
    try:
        t0 = time.time()
        while time.time() - t0 < 600:
            if p.poll() is not None:
                break
            try:
                ss = http_get_json(base + "/system_stats", timeout=5)
                ok = True
                break
            except Exception:
                time.sleep(2)
        if not ok:
            log("ComfyUI 가 시간 내에 준비되지 않았습니다. logs/comfyui_diag_start.log 확인", "ERROR")
            return False
        log(f"ComfyUI 준비 완료 ({time.time() - t0:.1f}s)")
        write_json(DIAG_DIR / "system_stats.json", ss)
        oi = http_get_json(base + "/object_info", timeout=120)
        write_json(DIAG_DIR / "object_info.json", oi)
        keys = sorted(oi.keys())
        (DIAG_DIR / "node_list.txt").write_text("\n".join(keys), encoding="utf-8")
        for folder in ("diffusion_models", "text_encoders", "vae", "loras"):
            try:
                write_json(DIAG_DIR / f"models_{folder}.json", http_get_json(base + f"/models/{folder}"))
            except Exception:
                pass
        try:
            write_json(DIAG_DIR / "features.json", http_get_json(base + "/features"))
        except Exception:
            pass
        log(f"노드 {len(keys)}개 정보를 diag/object_info.json 에 저장")
    finally:
        p.terminate()
        try:
            p.wait(30)
        except Exception:
            p.kill()
        logf.close()
    copy_templates()
    return ok


def copy_templates():
    rc, out = run([VENV_PY, "-c", "import site,sys;print('\\n'.join(site.getsitepackages()))"],
                  log_name="uv")
    dst = DIAG_DIR / "templates"
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    pat = re.compile(r"(anima|krea|qwen_image_2_1|qwen-image-2\.1|moss)", re.I)
    for sp in out.strip().splitlines():
        spp = Path(sp.strip())
        if not spp.exists():
            continue
        for d in spp.glob("comfyui_workflow_templates*"):
            for f in d.rglob("*.json"):
                if pat.search(f.name):
                    shutil.copy2(f, dst / f.name)
                    n += 1
    log(f"공식 워크플로 템플릿 {n}개 복사 → diag/templates")


def step_ref_adapter(state):
    """캐릭터 참조(Anima Ref Adapter): 검토해 고정한 커밋의 노드 코드와 LoRA 를 받아 해시가 같을 때만 설치."""
    rc = run_stream([VENV_PY, "-X", "utf8", Path(__file__).resolve().parent / "ref_adapter.py", "pinned"], "ref_adapter")
    return rc == 0


def step_autocurate(state):
    """자동 선별: 태거 실행용 timm(다른 패키지는 건드리지 않음) + 태거 모델(약 1.3GB)."""
    if run_stream([VENV_PY, "-m", "pip", "install", "--no-deps", "timm>=1.0.9,<2"], "autocurate") != 0:
        log("timm 설치 실패", "WARN")
        return False
    rc = run_stream([VENV_PY, "-X", "utf8", ROOT / "자동선별" / "auto_curate.py", "--setup"], "autocurate",
                    cwd=str(ROOT / "자동선별"))
    return rc == 0


def step_trainer(state):
    """LoRA 학습 도구: 앱 안의 학습 화면이 처음 쓸 때 하는 준비를 미리 해 둔다."""
    sys.path.insert(0, str(ROOT / "app"))
    import trainer  # noqa: E402
    if trainer.SETUP_MARK.exists():
        log("학습 도구가 이미 준비돼 있습니다")
        return True
    with open(LOGS_DIR / "trainer_setup.log", "a", encoding="utf-8") as fh:
        trainer._setup(fh)
    log("LoRA 학습 도구 준비 완료")
    return True


def step_shortcut(state):
    target = ROOT / "실행.bat"
    icon = ROOT / "app" / "static" / "icon.ico"
    ps = ROOT / "tools" / "make_shortcut.ps1"
    ps.write_text(
        "$ErrorActionPreference='Stop'\n"
        "$desk=[Environment]::GetFolderPath('Desktop')\n"
        "$lnk=Join-Path $desk '로컬 스튜디오.lnk'\n"
        "$old=Join-Path $desk '로컬 이미지 스튜디오.lnk'\n"
        "$sh=New-Object -ComObject WScript.Shell\n"
        f"if((Test-Path -LiteralPath $old) -and -not (Test-Path -LiteralPath $lnk) -and ($sh.CreateShortcut($old).TargetPath -eq '{target}'))"
        "{ Move-Item -LiteralPath $old -Destination $lnk }\n"
        "$s=$sh.CreateShortcut($lnk)\n"
        f"$s.TargetPath='{target}'\n"
        f"$s.WorkingDirectory='{ROOT}'\n"
        + (f"$s.IconLocation='{icon},0'\n" if icon.exists() else "")
        + "$s.Description='Anima / Krea 2 / Qwen-Image 2.1 / MOSS-Image 로컬 이미지 생성'\n"
        "$s.Save()\n"
        "Write-Output $lnk\n", encoding="utf-8-sig")
    rc, out = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps], timeout=60,
                  log_name="shortcut")
    log(f"바탕화면 바로가기: {out.strip()}" if rc == 0 else "바로가기 생성 실패", "INFO" if rc == 0 else "WARN")
    return rc == 0


def step_censor_rt(state):
    """자동 검열: 검출 모델을 CPU 로 돌릴 onnxruntime(다른 패키지는 건드리지 않음). 모델 파일은 앱에서 처음 쓸 때 받는다."""
    rc = uv("pip", "install", "--python", VENV_PY, "--no-deps", "onnxruntime==1.32.0", log_name="pip_onnxruntime")
    return rc == 0


STEPS = [("sysinfo", step_sysinfo), ("comfyui", step_comfyui), ("torch", step_torch),
         ("reqs", step_reqs), ("triton", step_triton), ("gpucheck", step_gpucheck), ("lock", step_lock),
         ("diag", step_diag), ("models", step_models), ("ref_adapter", step_ref_adapter),
         ("autocurate", step_autocurate), ("trainer", step_trainer), ("censor_rt", step_censor_rt),
         ("shortcut", step_shortcut)]
OPTIONAL = {"triton", "ref_adapter", "autocurate", "trainer", "censor_rt"}  # 실패해도 앱은 쓸 수 있는 선택 기능
ALWAYS_RERUN = {"sysinfo", "gpucheck", "lock", "models", "diag", "shortcut"}
DEPENDS = {"torch": ["comfyui"], "reqs": ["comfyui", "torch"], "triton": ["torch"],
           "gpucheck": ["torch"], "diag": ["reqs"], "ref_adapter": ["reqs"], "autocurate": ["reqs"],
           "trainer": ["torch"], "censor_rt": ["reqs"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", nargs="*", help="실행할 단계만 지정")
    ap.add_argument("--skip", nargs="*", default=[])
    ap.add_argument("--only-models", nargs="*")
    ap.add_argument("--with-triton", action="store_true")
    a = ap.parse_args()
    log(f"LocalImageStudio 설치 시작 — 설치 폴더: {ROOT}")
    log(f"로그 파일: {LOG_FILE}")
    state = load_state()
    state.setdefault("done", {})
    if (not a.steps or "models" in a.steps) and "models" not in a.skip:
        import choose_models  # 받을 이미지 모델은 설치를 시작할 때 한 번만 묻는다
        choose_models.ask(ROOT / "setup" / "models_manifest.json", a.only_models, state)
    results = {}
    for name, fn in STEPS:
        if a.steps and name not in a.steps:
            continue
        if name in a.skip:
            continue
        if any(results.get(d) is False for d in DEPENDS.get(name, [])):
            log(f"[{name}] 선행 단계 실패로 건너뜀", "WARN")
            results[name] = False
            continue
        if state["done"].get(name) and name not in ALWAYS_RERUN and not a.steps:
            log(f"[{name}] 이전에 완료됨 — 건너뜀")
            results[name] = True
            continue
        log(f"========== [{name}] 시작 ==========")
        t0 = time.time()
        try:
            ok = fn(state, a.only_models) if name == "models" else fn(state)
        except Exception as e:
            log(f"[{name}] 오류: {type(e).__name__}: {e}", "ERROR")
            ok = False
        results[name] = bool(ok)
        state["done"][name] = bool(ok)
        state.setdefault("timing", {})[name] = round(time.time() - t0, 1)
        save_state(state)
        log(f"========== [{name}] {'완료' if ok else '실패/부분 완료'} ({time.time() - t0:.0f}s) ==========")
    write_json(DIAG_DIR / "setup_result.json", {"results": results, "state": state,
                                                "log": str(LOG_FILE)})
    log("설치 결과 요약: " + ", ".join(f"{k}={'OK' if v else 'FAIL'}" for k, v in results.items()))
    opt_failed = [k for k, v in results.items() if not v and k in OPTIONAL and k != "triton"]
    if opt_failed:
        names = {"ref_adapter": "캐릭터 참조", "autocurate": "자동 선별", "trainer": "LoRA 학습 도구",
                 "censor_rt": "자동 검열 실행기"}
        log("선택 기능 중 설치하지 못한 것: " + ", ".join(names.get(k, k) for k in opt_failed)
            + " — 앱은 그대로 쓸 수 있고, 설치.bat 를 다시 실행하면 이어서 시도합니다.", "WARN")
    failed = [k for k, v in results.items() if not v and k not in OPTIONAL]
    if failed:
        log(f"실패한 단계: {failed}. 원인을 해결한 뒤 설치.bat 를 다시 실행하면 이어서 진행합니다.", "ERROR")
        return 1
    log("설치가 끝났습니다. 바탕화면의 '로컬 스튜디오' 로 실행하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
