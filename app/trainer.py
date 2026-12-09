# -*- coding: utf-8 -*-
"""Anima LoRA 학습 (kohya-ss sd-scripts 를 이 앱 폴더 안에 따로 설치해 실행).

- 학습 도구는 trainer/ 아래에만 둔다: sd-scripts 원본(태그 고정)과 전용 가상환경 trainer/venv.
  시스템 Python·앱 본체 venv·다른 AI 앱은 건드리지 않는다. Python 은 앱이 이미 받아 둔 tools/python 을 쓴다.
- 학습 데이터는 '출력 이미지/선별/LoRA' 의 이미지 + 같은 이름 .txt 캡션. 잠재·텍스트 캐시는 메모리에만 두어
  사용자 폴더에 캐시 파일을 만들지 않는다.
- 학습 프로세스는 앱의 작업 개체에 묶여 앱이 꺼지면 같이 꺼진다. 멈추기는 이 앱이 띄운 프로세스만 정리한다.
- 끝나면 ComfyUI 형식으로 변환해 models/loras 에 넣고 LoRA 정보(Anima·트리거)를 기록한다.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from lis_paths import LOGS_DIR, MODELS_DIR, OUTPUT_DIR, ROOT

SDS_TAG = "v0.12.3"
SDS_ZIP = f"https://codeload.github.com/kohya-ss/sd-scripts/zip/refs/tags/{SDS_TAG}"
TRAIN_DIR = ROOT / "trainer"
SDS_DIR = TRAIN_DIR / "sd-scripts"
TVENV = TRAIN_DIR / "venv"
TPY = TVENV / "Scripts" / "python.exe"
RUNS_DIR = TRAIN_DIR / "runs"
UV_EXE = ROOT / "tools" / "uv" / "uv.exe"
DATASET_DIR = OUTPUT_DIR / "선별" / "LoRA"
SETUP_MARK = TRAIN_DIR / "setup_ok.json"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DIT = MODELS_DIR / "diffusion_models" / "anima-base-v1.0.safetensors"
QWEN3 = MODELS_DIR / "text_encoders" / "qwen_3_06b_base.safetensors"
VAE = MODELS_DIR / "vae" / "qwen_image_vae.safetensors"

DEFAULTS = {"name": "my_lora", "dim": 32, "alpha": 16, "lr": 1e-4, "epochs": 16, "save_every": 4,
            "batch": 2, "repeats": 1, "resolution": 1024, "warmup": 30, "seed": 42,
            "trigger": "", "timestep": "sigmoid"}
TIMESTEPS = ("sigmoid", "uniform", "shift", "sigma")

_lock = threading.Lock()
ST = {"phase": "idle", "message": "", "pid": None, "started": None, "ended": None, "step": 0, "total": 0,
      "epoch": 0, "epochs": 0, "loss": None, "speed": None, "eta": None, "outputs": [], "run_dir": None,
      "params": None, "error": None, "log": None}
_proc = {"p": None, "stop": False}


def _now():
    return datetime.datetime.now().strftime("%H:%M:%S")


def _set(**kw):
    with _lock:
        ST.update(kw)


def status():
    with _lock:
        s = dict(ST)
    s["installed"] = SETUP_MARK.exists() and TPY.exists()
    s["dataset"] = dataset_info()
    s["running"] = s["phase"] in ("setup", "caching", "training", "converting")
    s["log_tail"] = _tail(s.get("log"), 30)
    return s


def running():
    return ST["phase"] in ("setup", "caching", "training", "converting")


def _tail(path, n):
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 24000))
            txt = f.read().decode("utf-8", "replace")
        lines = [ln for ln in re.split(r"[\r\n]+", txt) if ln.strip()]
        return lines[-n:]
    except Exception:
        return []


def dataset_info():
    imgs = [p for p in DATASET_DIR.glob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")] \
        if DATASET_DIR.is_dir() else []
    caps = sum(1 for p in imgs if p.with_suffix(".txt").exists())
    return {"dir": str(DATASET_DIR), "images": len(imgs), "captions": caps}


def _log(fh, msg):
    line = f"[{_now()}] {msg}"
    fh.write(line + "\n")
    fh.flush()


def _env():
    e = os.environ.copy()
    e.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1",
              "UV_PYTHON_INSTALL_DIR": str(ROOT / "tools" / "python"), "UV_PYTHON_PREFERENCE": "only-managed",
              "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"})
    e.pop("PYTHONPATH", None)
    return e


def _run(fh, cmd, cwd=None, env=None, register=False):
    """명령을 실행하며 출력(\\r 진행 막대 포함)을 그대로 로그에 쓴다. 반환: 종료 코드."""
    cmd = [str(c) for c in cmd]
    _log(fh, "실행: " + " ".join(cmd))
    p = subprocess.Popen(cmd, cwd=cwd, env=env or _env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         creationflags=NO_WINDOW)
    try:
        import winutil
        winutil.JOB.add(p.pid)
    except Exception:
        pass
    if register:
        _proc["p"] = p
        _set(pid=p.pid)
    buf = b""
    while True:
        ch = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(1)
        if not ch:
            break
        fh.write(ch.decode("utf-8", "replace"))
        fh.flush()
        if register:
            buf = (buf + ch)[-4000:]
            _parse_progress(buf.decode("utf-8", "replace"))
    p.wait()
    if register:
        _proc["p"] = None
        _set(pid=None)
    _log(fh, f"종료 코드 {p.returncode}")
    return p.returncode


_RX_STEP = re.compile(r"steps:\s*\d+%\|[^|]*\|\s*(\d+)/(\d+)\s*\[([\d:]+)<([\d:?]+),\s*([\d.]+)(s/it|it/s)"
                      r"(?:.*?avr_loss=([\d.eE+-]+))?")
_RX_EPOCH = re.compile(r"epoch (\d+)/(\d+)")


def _parse_progress(text):
    m = None
    for m in _RX_STEP.finditer(text):
        pass
    if m:
        step, total = int(m.group(1)), int(m.group(2))
        spd = float(m.group(5))
        sec_per_it = spd if m.group(6) == "s/it" else (1.0 / spd if spd else None)
        kw = {"step": step, "total": total, "eta": m.group(4), "phase": "training", "message": "학습 중",
              "speed": round(sec_per_it, 2) if sec_per_it else None}
        if m.group(7):
            try:
                kw["loss"] = round(float(m.group(7)), 4)
            except ValueError:
                pass
        _set(**kw)
    e = None
    for e in _RX_EPOCH.finditer(text):
        pass
    if e:
        _set(epoch=int(e.group(1)), epochs=int(e.group(2)))
    if "caching latents" in text.lower() or "caching text encoder" in text.lower():
        if ST["phase"] != "training":
            _set(phase="caching")


# ------------------------------------------------------------------ 설치
def _download(fh, url, dest):
    """certifi 인증서 묶음 → Windows 인증서 저장소(curl.exe, schannel) 순으로 시도."""
    import ssl
    errs = []
    ctxs = []
    try:
        import certifi
        ctxs.append(("certifi", ssl.create_default_context(cafile=certifi.where())))
    except Exception as e:
        errs.append(f"certifi 없음: {e}")
    ctxs.append(("기본", ssl.create_default_context()))
    for name, ctx in ctxs:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "LocalImageStudio-trainer/1.0"})
            with urllib.request.urlopen(req, timeout=300, context=ctx) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            _log(fh, f"다운로드 완료({name}): {dest.stat().st_size:,} bytes")
            return
        except Exception as e:
            errs.append(f"{name}: {e}")
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if curl and _run(fh, [curl, "-L", "--fail", "-sS", "-o", dest, url]) == 0 and dest.exists():
        _log(fh, f"다운로드 완료(curl): {dest.stat().st_size:,} bytes")
        return
    raise RuntimeError("sd-scripts 를 내려받지 못했습니다: " + " / ".join(errs))


def _torch_spec():
    """앱 본체와 같은 torch 빌드를 쓴다(uv 캐시를 그대로 재사용해 다시 받지 않음)."""
    try:
        st = json.loads((ROOT / "setup_state.json").read_text(encoding="utf-8"))
        v = (st.get("torch") or {}).get("v") or ""
        idx = st.get("torch_index") or "https://download.pytorch.org/whl/cu130"
        base = v.split("+")[0]
        return (f"torch=={base}" if base else "torch"), idx
    except Exception:
        return "torch", "https://download.pytorch.org/whl/cu130"


def _setup(fh):
    TRAIN_DIR.mkdir(parents=True, exist_ok=True)
    if not (SDS_DIR / "anima_train_network.py").exists():
        _set(message=f"sd-scripts {SDS_TAG} 내려받는 중")
        zpath = TRAIN_DIR / f"sd-scripts-{SDS_TAG}.zip"
        _log(fh, f"다운로드: {SDS_ZIP}")
        _download(fh, SDS_ZIP, zpath)
        tmp = TRAIN_DIR / "_extract"
        if tmp.exists():
            shutil.rmtree(tmp)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(tmp)
        inner = next(tmp.iterdir())
        if SDS_DIR.exists():
            shutil.rmtree(SDS_DIR)
        inner.rename(SDS_DIR)
        shutil.rmtree(tmp, ignore_errors=True)
        zpath.unlink(missing_ok=True)
        _log(fh, f"sd-scripts 준비: {SDS_DIR}")
    if not TPY.exists():
        _set(message="학습용 가상환경 만드는 중")
        if _run(fh, [UV_EXE, "venv", TVENV, "--python", "3.12", "--seed"]) != 0:
            raise RuntimeError("학습용 가상환경을 만들지 못했습니다")
    torch_spec, idx = _torch_spec()
    _set(message=f"PyTorch 설치 중 ({torch_spec})")
    if _run(fh, [UV_EXE, "pip", "install", "--python", TPY, torch_spec, "torchvision", "--index-url", idx]) != 0:
        raise RuntimeError("학습용 PyTorch 설치 실패")
    _set(message="sd-scripts 의존 패키지 설치 중")
    if _run(fh, [UV_EXE, "pip", "install", "--python", TPY, "-r", "requirements.txt"], cwd=SDS_DIR) != 0:
        raise RuntimeError("sd-scripts 의존 패키지 설치 실패")
    _set(message="설치 확인 중")
    chk = ("import json,torch,accelerate,transformers,diffusers,safetensors;"
           "print('LISJSON'+json.dumps({'torch':torch.__version__,'cuda':torch.cuda.is_available(),"
           "'accelerate':accelerate.__version__,'transformers':transformers.__version__}))")
    out = subprocess.run([str(TPY), "-c", chk], capture_output=True, env=_env(), creationflags=NO_WINDOW)
    txt = (out.stdout or b"").decode("utf-8", "replace") + (out.stderr or b"").decode("utf-8", "replace")
    _log(fh, txt.strip()[-2000:])
    m = re.search(r"LISJSON(\{.*\})", txt)
    info = json.loads(m.group(1)) if m else None
    if not info or not info.get("cuda"):
        raise RuntimeError("학습 환경에서 GPU(CUDA)를 인식하지 못했습니다")
    SETUP_MARK.write_text(json.dumps({"tag": SDS_TAG, **info, "at": time.time()}, ensure_ascii=False),
                          encoding="utf-8")
    _log(fh, "학습 환경 준비 완료: " + json.dumps(info, ensure_ascii=False))


# ------------------------------------------------------------------ 학습
# 텍스트 인코더 출력을 캐시하므로 shuffle_caption 은 쓸 수 없다(sd-scripts 제약). 캡션 순서는 고정.
def _toml_str(p):
    return json.dumps(str(p).replace("\\", "/"), ensure_ascii=False)


def _write_dataset(run_dir, prm):
    t = f"""[general]
caption_extension = ".txt"

[[datasets]]
resolution = {prm['resolution']}
batch_size = {prm['batch']}
enable_bucket = true
bucket_no_upscale = true
min_bucket_reso = 512
max_bucket_reso = 1536

  [[datasets.subsets]]
  image_dir = {_toml_str(DATASET_DIR)}
  num_repeats = {prm['repeats']}
"""
    p = run_dir / "dataset.toml"
    p.write_text(t, encoding="utf-8")
    return p


def _train_cmd(run_dir, prm, dataset):
    return [TPY, "-u", SDS_DIR / "anima_train_network.py",
            "--pretrained_model_name_or_path", DIT, "--qwen3", QWEN3, "--vae", VAE,
            "--dataset_config", dataset, "--output_dir", run_dir, "--output_name", prm["name"],
            "--save_model_as", "safetensors", "--save_precision", "bf16",
            "--network_module", "networks.lora_anima", "--network_dim", prm["dim"],
            "--network_alpha", prm["alpha"], "--network_train_unet_only",
            "--learning_rate", prm["lr"], "--optimizer_type", "AdamW",
            "--lr_scheduler", "constant_with_warmup", "--lr_warmup_steps", prm["warmup"],
            "--max_train_epochs", prm["epochs"], "--save_every_n_epochs", prm["save_every"],
            "--mixed_precision", "bf16", "--gradient_checkpointing",
            "--cache_latents", "--cache_text_encoder_outputs", "--qwen_image_vae_2d",
            "--timestep_sampling", prm["timestep"], "--seed", prm["seed"],
            "--max_data_loader_n_workers", "0"]


def _convert_outputs(fh, run_dir, prm):
    import loras
    dst_dir = loras.LORA_DIR
    dst_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for src in sorted(run_dir.glob(f"{prm['name']}*.safetensors")):
        m = re.search(r"-(\d{6})$", src.stem)
        dst_name = f"{prm['name']}_e{int(m.group(1)):02d}.safetensors" if m else f"{prm['name']}.safetensors"
        dst = dst_dir / dst_name
        rc = _run(fh, [TPY, SDS_DIR / "networks" / "convert_anima_lora_to_comfy.py", src, dst], cwd=SDS_DIR)
        if rc != 0 or not dst.exists():
            _log(fh, f"변환 실패, 원본을 그대로 복사: {src.name}")
            shutil.copy2(src, dst)
        loras.save_meta(dst_name, family="anima", trigger=prm["trigger"], weight=1.0)
        made.append(dst_name)
    return made


def _worker(prm, do_train, free_engine):
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOGS_DIR / f"train_{stamp}.log"
    _set(log=str(log_path), error=None, started=time.time(), ended=None, step=0, total=0, epoch=0, epochs=0,
         loss=None, speed=None, eta=None, outputs=[], params=prm)
    try:
        with open(log_path, "a", encoding="utf-8", newline="") as fh:
            if not (SETUP_MARK.exists() and TPY.exists()):
                _set(phase="setup", message="학습 도구 설치 중")
                _setup(fh)
            if not do_train:
                _set(phase="idle", message="학습 도구 설치 완료", ended=time.time())
                return
            for f in (DIT, QWEN3, VAE):
                if not f.exists():
                    raise RuntimeError(f"모델 파일이 없습니다: {f.name} — ☰ → '이미지 모델 받기·지우기' 에서 Anima Base 를 받으세요")
            info = dataset_info()
            if info["captions"] < info["images"]:
                import library
                r = library.lora_captions(prm["trigger"])
                _log(fh, f"빠진 캡션 {r['made']}개를 만들었습니다(트리거 {r['trigger']})")
                info = dataset_info()
            if info["images"] < 10 or info["captions"] < info["images"]:
                raise RuntimeError(f"데이터셋 확인 필요: 이미지 {info['images']}장, 캡션 {info['captions']}개")
            if free_engine:
                _set(message="내부 엔진의 모델을 GPU 에서 내리는 중")
                free_engine()
            run_dir = RUNS_DIR / f"{prm['name']}_{stamp}"
            run_dir.mkdir(parents=True, exist_ok=True)
            ds = _write_dataset(run_dir, prm)
            (run_dir / "params.json").write_text(json.dumps(prm, ensure_ascii=False, indent=2), encoding="utf-8")
            _set(phase="caching", message="모델 불러오기·캐시 만드는 중", run_dir=str(run_dir))
            rc = _run(fh, _train_cmd(run_dir, prm, ds), cwd=SDS_DIR, register=True)
            if _proc["stop"]:
                _set(phase="stopped", message="학습을 멈췄습니다", ended=time.time())
                return
            if rc != 0:
                raise RuntimeError(f"학습 프로세스가 오류로 끝났습니다(코드 {rc}). 로그 확인: {log_path.name}")
            _set(phase="converting", message="ComfyUI 형식으로 변환 중")
            made = _convert_outputs(fh, run_dir, prm)
            if not made:
                raise RuntimeError("학습 결과 파일을 찾지 못했습니다")
            _set(phase="done", outputs=made, ended=time.time(),
                 message=f"학습 완료: {', '.join(made)} (models/loras)")
            _log(fh, "완료: " + ", ".join(made))
    except Exception as e:
        _set(phase="failed", error=f"{type(e).__name__}: {e}", message=str(e), ended=time.time())
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                _log(fh, f"실패: {type(e).__name__}: {e}")
        except Exception:
            pass
    finally:
        _proc["stop"] = False


def start(params=None, do_train=True, free_engine=None):
    if running():
        raise RuntimeError("이미 학습 작업이 진행 중입니다")
    prm = dict(DEFAULTS)
    for k, v in (params or {}).items():
        if k in DEFAULTS and v not in (None, ""):
            prm[k] = type(DEFAULTS[k])(v)
    prm["name"] = re.sub(r"[^A-Za-z0-9_\-]", "", prm["name"]) or "lora"
    # 트리거는 캡션 맨 앞 단어 — 이름만 바꿔 다시 학습할 때 기존 캡션의 트리거를 그대로 쓰게 따로 받는다
    prm["trigger"] = re.sub(r"[^A-Za-z0-9_\-]", "", prm["trigger"]) or prm["name"]
    if prm["timestep"] not in TIMESTEPS:
        prm["timestep"] = "sigmoid"
    prm["dim"] = max(1, min(128, prm["dim"]))
    prm["alpha"] = max(1, min(prm["dim"], prm["alpha"]))
    prm["epochs"] = max(1, min(100, prm["epochs"]))
    prm["batch"] = max(1, min(8, prm["batch"]))
    prm["save_every"] = max(1, min(prm["epochs"], prm["save_every"]))
    _proc["stop"] = False
    _set(phase="setup" if not SETUP_MARK.exists() else "caching", message="시작하는 중")
    threading.Thread(target=_worker, args=(prm, do_train, free_engine), daemon=True).start()
    return prm


def stop():
    p = _proc.get("p")
    if not p:
        return False
    _proc["stop"] = True
    try:
        import winutil
        winutil.kill_tree(p.pid)
    except Exception:
        p.terminate()
    return True
