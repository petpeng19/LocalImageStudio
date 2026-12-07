# -*- coding: utf-8 -*-
"""내부 엔진(ComfyUI) 프로세스 관리와 API 클라이언트."""
import datetime
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid

import winutil
from lis_paths import (COMFY_DIR, COMFY_INPUT, COMFY_OUTPUT, COMFY_TEMP, DEFAULT_COMFY_PORT, LOGS_DIR, ROOT,
                       VENV_PY)
from wsclient import WebSocket, WSClosed

# 메모리 실행 프로필(ComfyUI 시작 옵션). 실측 결과에 따라 기본값을 정한다.
# ComfyUI 0.44.0 은 NVIDIA 에서 동적 VRAM(comfy-aimdo)이 기본이며, 이때 --lowvram 은 효과가 없다(cli_args 확인).
PROFILES = {
    "default": {"label": "기본 (동적 VRAM 자동 관리)", "args": []},
    # --cache-none 은 결과 기록(history)이 비고 매번 텍스트 인코더를 다시 돌려서 뺐다(2026-11-10 실측).
    # 실측(Krea 2, 1MP): 기본 대비 엔진 메모리 18.9→18.3GB, 커밋 40.6→40.2GB 로 감소 폭이 작다.
    "lowmem": {"label": "저메모리 (디스크 직접 적재·고정 메모리 끔, 효과 작음)",
               "args": ["--fast-disk", "--disable-pinned-memory"]},
    "gpu_resident": {"label": "GPU 상주 --gpu-only (작은 모델 비교 시험용)", "args": ["--gpu-only"]},
}


def ensure_extra_model_paths():
    """예전에 설치한 extra_model_paths.yaml 에 나중에 생긴 모델 폴더(배경 제거=누끼)를 더한다. 엔진 시작 전에 부른다."""
    y = COMFY_DIR / "extra_model_paths.yaml"
    try:
        s = y.read_text(encoding="utf-8")
    except OSError:
        return
    if "background_removal:" in s or "  upscale_models: upscale_models" not in s:
        return
    try:
        y.write_text(s.replace("  upscale_models: upscale_models",
                               "  upscale_models: upscale_models\n  background_removal: background_removal", 1),
                     encoding="utf-8")
    except OSError:
        pass


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # 리눅스 TIME_WAIT 오판 방지
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def find_free_port(start, avoid=()):
    for p in range(start, start + 100):
        if p in avoid:
            continue
        if port_free(p):
            return p
    raise RuntimeError("사용 가능한 포트를 찾지 못했습니다")


class ComfyProcess:
    def __init__(self, on_event):
        self.proc = None
        self.port = None
        self.profile = "default"
        self.state = "stopped"        # stopped / starting / ready / error / restarting
        self.state_detail = ""
        self.client_id = uuid.uuid4().hex
        self.on_event = on_event
        self.log_path = None
        self._ws_thread = None
        self._stop_ws = threading.Event()
        self.lock = threading.RLock()
        self.started_at = None
        self.ready_seconds = None
        self.restart_count = 0

    # ------------------------------------------------------------ process
    def start(self, profile=None, port=None):
        ensure_extra_model_paths()
        with self.lock:
            if profile:
                self.profile = profile
            if self.proc and self.proc.poll() is None:
                return
            self.port = port or find_free_port(DEFAULT_COMFY_PORT)
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            self.log_path = LOGS_DIR / f"comfyui_{stamp}.log"
            args = [str(VENV_PY), "-X", "utf8", str(COMFY_DIR / "main.py"),
                    "--listen", "127.0.0.1", "--port", str(self.port), "--disable-auto-launch",
                    "--output-directory", str(COMFY_OUTPUT), "--input-directory", str(COMFY_INPUT),
                    "--temp-directory", str(COMFY_TEMP), "--preview-method", "none",
                    # 유료 API(파트너) 노드·클라우드 배포 기능 비활성화, ComfyUI 웹화면의 외부 통신 차단
                    "--offline", "--disable-product-tips"]
            args += PROFILES.get(self.profile, PROFILES["default"])["args"]
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            env.pop("HF_TOKEN", None)
            # 엔진 안의 확장 노드(Anima Ref Adapter 등)가 Hugging Face 에서 몰래 받지 못하게 막는다
            env["HF_HUB_OFFLINE"] = "1"
            env["TRANSFORMERS_OFFLINE"] = "1"
            lf = open(self.log_path, "w", encoding="utf-8", errors="replace")
            lf.write("시작 명령: " + " ".join(args) + "\n")
            lf.flush()
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            self.proc = subprocess.Popen(args, cwd=str(COMFY_DIR), stdout=lf, stderr=subprocess.STDOUT,
                                         env=env, creationflags=flags)
            winutil.JOB.add(self.proc.pid)
            self.state = "starting"
            self.state_detail = "내부 엔진 시작 중"
            self.started_at = time.time()
            self.ready_seconds = None
            threading.Thread(target=self._wait_ready, daemon=True).start()

    def _wait_ready(self):
        t0 = time.time()
        while time.time() - t0 < 600:
            if self.proc is None or self.proc.poll() is not None:
                self.state = "error"
                self.state_detail = f"내부 엔진이 종료되었습니다(코드 {self.proc.returncode if self.proc else '?'}). 로그: {self.log_path}"
                self.on_event({"type": "_engine_exit"})
                return
            try:
                self.get("/system_stats", timeout=3)
                self.state = "ready"
                self.state_detail = "준비됨"
                self.ready_seconds = round(time.time() - t0, 1)
                self._start_ws()
                return
            except Exception:
                time.sleep(1)
        self.state = "error"
        self.state_detail = "내부 엔진이 10분 안에 준비되지 않았습니다"

    def stop(self):
        with self.lock:
            self._stop_ws.set()
            if self.proc and self.proc.poll() is None:
                winutil.kill_tree(self.proc.pid, timeout=15)
            self.proc = None
            self.state = "stopped"
            self.state_detail = "중지됨"

    def restart(self, profile=None):
        self.state = "restarting"
        self.stop()
        time.sleep(1)
        self.restart_count += 1
        self.start(profile=profile)

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self):
        return self.proc.pid if self.proc else None

    # ------------------------------------------------------------ http
    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path, timeout=30):
        with urllib.request.urlopen(self.url(path), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path, data, timeout=60):
        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(self.url(path), data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8")
                return r.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def queue_prompt(self, graph):
        return self.post("/prompt", {"prompt": graph, "client_id": self.client_id})

    def interrupt(self, prompt_id=None):
        data = {"prompt_id": prompt_id} if prompt_id else {}
        return self.post("/interrupt", data)

    def delete_from_queue(self, prompt_id):
        return self.post("/queue", {"delete": [prompt_id]})

    def free(self, unload=True, free_memory=True):
        return self.post("/free", {"unload_models": unload, "free_memory": free_memory})

    def history(self, prompt_id):
        return self.get(f"/history/{prompt_id}")

    def system_stats(self):
        return self.get("/system_stats", timeout=5)

    # ------------------------------------------------------------ websocket
    def _start_ws(self):
        self._stop_ws.clear()
        self._ws_thread = threading.Thread(target=self._ws_loop, daemon=True)
        self._ws_thread.start()

    def _ws_loop(self):
        while not self._stop_ws.is_set():
            try:
                ws = WebSocket(f"ws://127.0.0.1:{self.port}/ws?clientId={self.client_id}")
            except Exception:
                if not self.alive():
                    return
                time.sleep(1)
                continue
            try:
                while not self._stop_ws.is_set():
                    try:
                        op, payload = ws.recv(timeout=2)
                    except socket.timeout:
                        continue
                    if op == 1:
                        try:
                            msg = json.loads(payload.decode("utf-8"))
                        except Exception:
                            continue
                        msg["_t"] = time.time()
                        self.on_event(msg)
            except (WSClosed, OSError):
                pass
            finally:
                ws.close()
            if not self.alive():
                self.on_event({"type": "_engine_exit"})
                return
            time.sleep(0.5)
