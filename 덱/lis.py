"""로컬 스튜디오(127.0.0.1:7865) 상태를 읽고 명령을 보내는 덱 백엔드.

ComfyDeck 의 backend.Comfy 자리를 대신한다. ComfyUI 를 직접 건드리지 않고
로컬 스튜디오 앱의 대기열·API 만 쓴다(앱이 엔진·대기열을 관리하므로).
"""
import json
import logging
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import pynvml as nv
import requests

import llmtalk
from cpu_sensor import CpuSensor

ROOT = Path(__file__).resolve().parent
APP_ROOT = ROOT.parent   # 덱 폴더는 로컬 스튜디오 폴더 안에 있다
DATA = Path(os.environ.get("LISDECK_DATA", Path(os.environ["LOCALAPPDATA"]) / "LocalStudioDeck"))
DATA.mkdir(parents=True, exist_ok=True)
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def read(path, fallback=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        if path.exists():
            logging.exception("Could not read %s", path)
        return fallback


def save(path, content):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def slim(job):
    """대기열 항목에서 덱이 쓰는 것만 남긴다(전체 상태는 수 MB 가 될 수 있다)."""
    if not job:
        return None
    eff = job.get("effective") or {}
    par = job.get("params") or {}
    prompt = str(par.get("prompt") or eff.get("prompt_original") or "").replace("\n", " ")
    w, h = eff.get("width") or par.get("width"), eff.get("height") or par.get("height")
    return {"id": job.get("id"), "status": job.get("status"), "message": job.get("message") or "",
            "progress": job.get("progress") or {}, "started": job.get("started"),
            "model": eff.get("model_label") or job.get("model") or par.get("family") or "",
            "size": f"{w}×{h}" if w and h else job.get("size") or "",
            "prompt": prompt[:160] if prompt else job.get("prompt") or ""}


class LisError(RuntimeError):
    pass


class Lis:
    def __init__(self, settings):
        self.settings = settings
        self.http = requests.Session()
        self.http.trust_env = False
        self.cpu_sensor = CpuSensor(ROOT)
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.connected = False
        self.token = None
        self.output_dir = None
        self.info = {}
        self.llm = {}
        self.curate = {}
        self.train = {}
        self.message = ""
        self.notice = None
        self.next_poll = 0
        self.next_side = 0
        self.last_sensor = 0
        self.sensors = {}
        self.gpu = None
        self.slow = False
        self.watch = None   # 대기열이 돌기 시작한 뒤의 배치 숫자(끝 알림용)

    # ------------------------------------------------------------ HTTP
    def base(self):
        address = str(self.settings["server"]).strip()
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or parts.hostname not in LOCAL_HOSTS:
            raise ValueError("로컬 스튜디오 주소는 이 PC(127.0.0.1) 주소여야 합니다.")
        return address.rstrip("/")

    @staticmethod
    def _error(response):
        try:
            data = response.json()
            text = data.get("error") or data.get("message") or ""
        except ValueError:
            text = response.text[:300]
            if text.lstrip().startswith("<"):
                text = ""
        return LisError(text or f"로컬 스튜디오 오류 {response.status_code}")

    def get(self, route, timeout=(2, 10)):
        response = self.http.get(self.base() + route, timeout=timeout)
        if not response.ok:
            raise self._error(response)
        return response.json()

    def fetch_config(self):
        config = self.get("/api/config", timeout=(2, 20))
        with self.lock:
            self.token = config.get("token")
            self.output_dir = config.get("output_dir")
        return config

    def post(self, route, payload=None, timeout=(2, 20)):
        for attempt in (0, 1):
            if not self.token:
                self.fetch_config()
            response = self.http.post(self.base() + route, json=payload or {}, timeout=timeout,
                                      headers={"X-LIS-Token": self.token or ""})
            if response.status_code == 403 and attempt == 0:
                self.token = None   # 앱을 다시 켜면 토큰이 바뀐다
                continue
            if not response.ok:
                raise self._error(response)
            data = response.json() if response.content else {}
            if isinstance(data, dict) and data.get("error"):
                raise LisError(data["error"])
            self.wake.set()
            return data
        raise LisError("로컬 스튜디오가 덱의 요청을 거부했습니다(토큰 불일치). 앱을 방금 다시 켰다면 잠시 뒤 다시 누르세요.")

    # ------------------------------------------------------------ 상태
    def poll(self):
        response = self.http.get(self.base() + "/api/status?lite=1", timeout=(2, 20))
        if not response.ok:
            raise self._error(response)
        data = response.json()
        jobs = data.get("jobs") or {}
        self.slow = "queue_count" not in jobs   # 예전 서버는 lite 를 몰라 대기열 전체(수 MB)를 보낸다
        queue = jobs.get("queue") or []
        count = jobs.get("queue_count", len(queue))
        current = slim(jobs.get("current"))
        busy = bool(current) or count > 0
        info = {"engine": data.get("engine") or {}, "current": current, "queue_count": count,
                "queue_head": [slim(job) for job in queue[:40]], "batch": jobs.get("batch") or {},
                "loaded": jobs.get("loaded_desc") or "", "busy": busy}
        self.track(info)
        return info

    def track(self, info):
        """대기열이 끝나면 한 번 알린다."""
        batch = info["batch"]
        if info["busy"]:
            self.watch = dict(done=batch.get("done", 0), failed=batch.get("failed", 0), total=batch.get("total", 0))
            return
        if self.watch is None:
            return
        done, failed = batch.get("done", 0), batch.get("failed", 0)
        self.watch = None
        if self.settings.get("notify"):
            tail = f" · 실패 {failed:,}장" if failed else ""
            self.notice = f"대기열이 모두 끝났습니다 · 완료 {done:,}장{tail}"

    def side(self):
        """LLM·자동 선별 상태(10초마다, 자동 종료를 걸었으면 더 자주)."""
        try:
            self.llm = (self.get("/api/llm/status") or {}).get("run") or {}
        except (requests.RequestException, LisError, ValueError):
            self.llm = {}
        try:
            self.curate = self.get("/api/auto_curate/status") or {}
        except (requests.RequestException, LisError, ValueError):
            self.curate = {}
        try:
            self.train = self.get("/api/train/status") or {}
        except (requests.RequestException, LisError, ValueError):
            self.train = {}

    def busy_reasons(self, fresh=False):
        """끄거나 비우면 잃는 일을 한국어로 돌려준다. fresh=True 면 지금 서버에 다시 묻는다."""
        if fresh:
            info = self.poll()
            try:
                curate = self.get("/api/auto_curate/status") or {}
            except LisError:   # 아주 옛 서버는 이 주소가 없다
                curate = {}
            try:
                train = self.get("/api/train/status") or {}
            except LisError:
                train = {}
        else:
            info, curate, train = self.info, self.curate, self.train
        reasons = []
        count = (info.get("queue_count") or 0) + (1 if info.get("current") else 0)
        if count:
            reasons.append(f"생성 대기열 {count:,}개")
        if curate.get("running"):
            reasons.append("자동 선별")
        if train.get("phase") in ("setup", "caching", "training", "converting"):
            reasons.append("LoRA 학습")
        return reasons

    def monitor(self):
        ram = psutil.virtual_memory()
        readings = {"cpu": psutil.cpu_percent(), "ram_percent": ram.percent,
                    "ram": (ram.total - ram.available, ram.total)}
        local_cpu = self.cpu_sensor.value(max(8, self.settings["interval"] * 3)) if self.settings.get("cpu_temp") else None
        if local_cpu is not None:
            readings["cpu_temp"] = local_cpu
        if not self.gpu:
            try:
                nv.nvmlInit()
                self.gpu = nv.nvmlDeviceGetHandleByIndex(0)
            except nv.NVMLError:
                pass
        if self.gpu:
            methods = {
                "gpu_temp": lambda: nv.nvmlDeviceGetTemperature(self.gpu, nv.NVML_TEMPERATURE_GPU),
                "gpu": lambda: nv.nvmlDeviceGetUtilizationRates(self.gpu).gpu,
                "power": lambda: nv.nvmlDeviceGetPowerUsage(self.gpu) / 1000,
                "fan": lambda: nv.nvmlDeviceGetFanSpeed(self.gpu),
                "vram": lambda: (lambda mem: (mem.used, mem.total))(nv.nvmlDeviceGetMemoryInfo(self.gpu)),
            }
            for name, measure in methods.items():
                try:
                    readings[name] = measure()
                except nv.NVMLError:
                    pass
        endpoint = self.settings.get("cpu_url")
        if endpoint and local_cpu is None:
            try:
                if urlsplit(endpoint).hostname not in LOCAL_HOSTS:
                    raise ValueError("Sensor endpoint must be local")
                tree = self.http.get(endpoint.rstrip("/") + "/data.json", timeout=1).json()
                stack, temperatures = [(tree, ())], []
                while stack:
                    node, parents = stack.pop()
                    names = (*parents, str(node.get("Text", "")))
                    label = " ".join(names).lower()
                    if "cpu package" in label or "tctl/tdie" in label:
                        value = str(node.get("Value", ""))
                        if "°C" in value:
                            temperatures.append(float(value.split("°")[0].strip().replace(",", ".")))
                    stack.extend((child, names) for child in node.get("Children", []))
                if temperatures:
                    readings["cpu_temp"] = max(temperatures)
            except (requests.RequestException, ValueError, TypeError, AttributeError):
                logging.debug("CPU sensor unavailable", exc_info=True)
        self.sensors = readings

    def tick(self):
        now = time.monotonic()
        if now - self.last_sensor >= self.settings["interval"]:
            self.last_sensor = now
            self.monitor()
        if now >= self.next_poll or self.wake.is_set():
            self.wake.clear()
            try:
                self.info = self.poll()
                if not self.connected:
                    self.next_side = 0
                self.connected = True
            except (requests.RequestException, LisError, ValueError, AttributeError, TypeError, KeyError):
                if self.connected:
                    self.token = None
                self.connected = False
                self.info = {}
                logging.debug("Status unavailable", exc_info=True)
            # 대기열 전체를 보내는 예전 서버면 덜 자주 묻는다
            self.next_poll = now + (2 if self.connected and not self.slow else 6 if self.connected else 4)
        if self.connected and now >= self.next_side:
            self.side()
            self.next_side = now + (3 if self.curate.get("running") or self.settings.get("_auto") else 10)
        notice, self.notice = self.notice, None
        return self.connected, dict(self.info), dict(self.sensors), dict(self.llm), dict(self.curate), notice

    # ------------------------------------------------------------ 명령
    def history_images(self, limit=40):
        if not self.output_dir:
            self.fetch_config()
        items = self.get(f"/api/history?limit={int(limit)}", timeout=(2, 30)).get("items") or []
        root = Path(self.output_dir or "")
        paths = []
        for item in items:
            for out in item.get("outputs") or []:
                rel = out.get("rel_current") or out.get("rel")
                if rel:
                    path = root / rel
                    if path.is_file():
                        paths.append(path)
        return paths[:limit]

    def refresh_side(self):
        """LLM·자동 선별 상태를 다음 틱에 바로 다시 읽게 한다."""
        self.next_side = 0
        self.wake.set()

    # ------------------------------------------------------------ 덱 입력칸(LLM 대화) — 실제 통신은 llmtalk.py
    def llm_pick(self):
        return llmtalk.pick(self, LisError)

    def talk(self, msgs, model, holder):
        return llmtalk.talk(self, msgs, model, holder, LisError)

    @staticmethod
    def stop_talk(holder):
        if holder is not None:
            holder["stop"] = True

    def save_chat(self, chat):
        return llmtalk.save_chat(self, chat)
