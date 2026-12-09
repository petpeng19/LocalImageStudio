# -*- coding: utf-8 -*-
"""로컬 LLM 실행·지시 — 받은 GGUF 를 llama.cpp llama-server 로 켜고, 프롬프트 일을 시킨다.

- 실행 프로그램은 llm.py 가 받아 둔 llm_runtime/<태그>-<판>/llama-server.exe 를 쓴다.
- 127.0.0.1 의 빈 포트에서만 연다(밖에서 접속 불가). 내장 채팅 화면은 끈다.
- 앱의 작업 개체에 묶어 앱이 꺼지면 같이 꺼진다. 끌 때는 이 앱이 켠 프로세스만 끈다.
- 한동안 안 쓰면 스스로 꺼서 VRAM 을 생성에 돌려준다(기본 10분).
- 지시 내용·결과는 이 PC 밖으로 나가지 않는다.
"""
import datetime
import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request

import llm
import winutil
from comfy import find_free_port
from lis_paths import LOGS_DIR

PORT_FROM = 8290
CTX = 16384                   # 기본 문맥(토큰). 켤 때 고른 값은 LLMRunner.ctx 에 있다
CTX_CHOICES = (8192, 16384, 32768)
THINK_TOKENS = 2500           # 추론 '높음' 의 생각 글 한도(토큰)
# 추론 단계 → 생각 글 토큰 한도. '최대' 는 문맥 크기에 따라 정한다(think_top). llama-server 가 이 한도에서 생각을 끊고 답으로 넘긴다
THINK_LEVELS = {"minimal": 256, "medium": 1024, "high": THINK_TOKENS}
THINK_CUSTOM_MIN = 32
THINK_PAD = 64                # 한도에서 끊을 때 붙는 안내 글·닫는 태그의 자리
THINK_END = "\n(생각할 자리를 다 썼다. 여기서 멈추고 바로 답을 쓴다.)"
_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")   # 대화 틀이 쓰는 단계 이름(약한 것부터)


def think_top(ctx=CTX):
    """추론 '최대'·'커스텀' 의 위 한도: 문맥의 1/4(8천 문맥이면 '높음' 과 같다)."""
    return max(THINK_TOKENS, min(8192, int(ctx) // 4))


def think_spec(think, tokens=None, ctx=CTX):
    """화면이 고른 추론 설정 → None(끔) 또는 {"level", "budget": 생각 글 토큰 한도, "effort": 바라는 단계 이름}.
    think: False·"off" · "minimal" · "medium" · "high" · "max" · "custom"(tokens 가 한도). True 는 "high", "low" 는 "minimal"(예전 값)."""
    if think is None or think is False or think == "" or think == "off" or (isinstance(think, (int, float)) and think == 0):
        return None
    if think is True or (isinstance(think, (int, float)) and think == 1):   # 예전 값(켬)
        think = "high"
    if think == "low":
        think = "minimal"
    if not isinstance(think, str):
        raise ValueError("추론 단계를 알 수 없습니다")
    top = think_top(ctx)
    if think in THINK_LEVELS:
        return {"level": think, "budget": min(THINK_LEVELS[think], top), "effort": think}
    if think == "max":
        return {"level": "max", "budget": top, "effort": "max"}
    if think == "custom":
        if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or tokens != tokens or abs(tokens) == float("inf"):
            raise ValueError("추론 토큰 수를 숫자로 적으세요")
        n = max(THINK_CUSTOM_MIN, min(top, int(tokens)))
        return {"level": "custom", "budget": n, "asked": int(tokens),
                "effort": "minimal" if n <= 384 else "medium" if n <= 1536 else "high" if n <= 4096 else "max"}
    raise ValueError("추론 단계를 알 수 없습니다")


def pick_effort(want, levels):
    """대화 틀이 아는 단계 이름 중 want 에 가장 가까운 것(없으면 None).
    틀이 모르는 이름을 보내면 llama-server 가 400·500 을 내므로, 아는 이름만 보낸다(예: Qwen 3.8 은 low·medium·xhigh)."""
    levels = [x for x in levels if isinstance(x, str) and x in _EFFORTS] if isinstance(levels, (list, tuple)) else []
    if not levels or want not in _EFFORTS:
        return None
    i = _EFFORTS.index(want)
    return min(levels, key=lambda x: (abs(_EFFORTS.index(x) - i), -_EFFORTS.index(x) if i >= 3 else _EFFORTS.index(x)))
LOAD_TIMEOUT = 600
CHAT_TIMEOUT = 300
IDLE_CHOICES = (0, 5, 10, 30, 60)


def _http(url, body=None, timeout=5, key=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    if key:
        h["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8") or "null")


class LLMRunner:
    def __init__(self, downloads):
        self.dl = downloads
        self.lock = threading.RLock()
        self.chat_lock = threading.Lock()
        self.proc = None
        self.port = None
        self.key = None              # llama-server API 키(켤 때마다 새로)
        self.state = "stopped"       # stopped / starting / ready / error
        self.detail = ""
        self.model = None            # {"id", "quant", "name", "build"}
        self.log_path = None
        self.started = None
        self.load_sec = None
        self.last_use = 0.0
        self.busy = False
        self.idle_min = 10
        self.ctx = CTX               # 지금 켜진(또는 마지막으로 켠) 문맥 크기
        self.ctx_want = CTX          # 다음에 켤 때 쓸 문맥 크기(화면에서 고름)
        self.efforts = []            # 켜진 모델의 대화 틀이 아는 추론 단계 이름(/props). 없으면 토큰 한도로만 조절한다
        self.gen = 0                 # 켤 때마다 늘려, 예전 준비 확인 스레드가 새 상태를 건드리지 않게 한다
        threading.Thread(target=self._idle_loop, daemon=True).start()

    # ------------------------------------------------------------ 상태
    def status(self):
        with self.lock:
            self._check_dead()
            left = None
            if self.state == "ready" and self.idle_min and not self.busy:
                left = max(0, int(self.idle_min * 60 - (time.time() - self.last_use)))
            return {"state": self.state, "detail": self.detail, "model": dict(self.model) if self.model else None,
                    "busy": self.busy, "idle_min": self.idle_min, "idle_left": left, "load_sec": self.load_sec,
                    "ctx": self.ctx, "ctx_want": self.ctx_want, "ctx_choices": list(CTX_CHOICES),
                    # 추론 단계별 생각 글 한도(토큰). 켜져 있으면 그 문맥, 아니면 다음에 켤 문맥 기준
                    "think_levels": {**THINK_LEVELS, "max": think_top(self.ctx if self.state in ("starting", "ready") else self.ctx_want)},
                    "think_min": THINK_CUSTOM_MIN,
                    "efforts": list(self.efforts) if self.state == "ready" else [],
                    "since": self.started, "pid": self.proc.pid if self.proc and self.proc.poll() is None else None,
                    "log": str(self.log_path) if self.log_path else None}

    def _check_dead(self):
        if self.proc and self.proc.poll() is not None and self.state in ("starting", "ready"):
            code = self.proc.returncode
            self.state = "error"
            hint = self._log_hint()
            if code in (3221225781, -1073741515):   # 0xC0000135: DLL 을 못 찾음
                hint = "실행 프로그램 파일(DLL)이 빠졌습니다. 'LLM 도우미' 창에서 실행 프로그램을 다시 받거나 다른 판을 받아 보세요."
            self.detail = f"LLM 실행 프로그램이 멈췄습니다(종료 코드 {code}). " + hint
            self.proc = None

    def _log_tail(self, n=40):
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return f.readlines()[-n:]
        except (OSError, TypeError):
            return []

    def _log_hint(self):
        tail = "".join(self._log_tail())
        low = tail.lower()
        if "out of memory" in low or "cudamalloc failed" in low or "failed to allocate" in low:
            return "그래픽카드 메모리가 모자랍니다. 생성을 멈추거나 더 작은 모델·양자화를 고르세요."
        if "unknown model architecture" in low or "failed to load model" in low:
            return "이 실행 프로그램 판이 모델을 읽지 못했습니다. 모델 파일이 깨졌거나 판이 맞지 않습니다."
        if "cuda" in low and ("driver" in low or "no cuda-capable" in low):
            return "CUDA 를 쓸 수 없습니다. 그래픽카드 드라이버를 확인하거나 Vulkan 판을 받아 보세요."
        last = [l.strip() for l in tail.splitlines() if l.strip()][-2:]
        return ("기록 끝: " + " / ".join(last))[:300] if last else ""

    def set_idle(self, minutes):
        m = int(minutes)
        if m not in IDLE_CHOICES:
            raise ValueError("자동 끄기 시간이 틀렸습니다")
        with self.lock:
            self.idle_min = m
            self.last_use = time.time()
        return self.status()

    def set_ctx(self, n):
        """다음에 켤 때 쓸 문맥 크기. 켜져 있는 모델은 그대로 두고(처리 중인 일을 끊지 않게), 다음에 켤 때 바뀐다."""
        n = int(n)
        if n not in CTX_CHOICES:
            raise ValueError("문맥 크기가 틀렸습니다")
        with self.lock:
            self.ctx_want = n
        return self.status()

    # ------------------------------------------------------------ 켜기·끄기
    def _pick_exe(self, build):
        rt = self.dl.cat.get("runtime") or {}
        order = [build] if build else []
        order += [llm.auto_build(rt)] + list((rt.get("builds") or {}).keys())
        for k in order:
            if k and k in (rt.get("builds") or {}):
                exe = self.dl.runtime_exe(k)
                if exe:
                    return k, exe
        raise LookupError("LLM 실행 프로그램(llama.cpp)을 아직 받지 않았습니다. 'LLM 도우미' 창에서 먼저 받으세요")

    def ctx_for(self, want=None, will_start=False):
        """이번 요청이 돌 문맥 크기: 켜면서 보내는 요청이면 고른 값, 아니면 지금 켜진 값."""
        with self.lock:
            if will_start:
                return int(want) if want in CTX_CHOICES else self.ctx_want
            return self.ctx

    def start(self, mid, quant, build=None, ctx=None):
        """ctx: 문맥 크기(CTX_CHOICES). 지금 켜진 것과 다르면 모델을 다시 올린다. 없으면 마지막에 고른 값."""
        m, f, dest = self.dl._file(mid, quant)
        if not self.dl._installed(f, dest):
            raise LookupError(f"{m['name']} {quant} 파일을 아직 받지 않았습니다")
        key, exe = self._pick_exe(build)
        with self.lock:
            self._check_dead()
            want = int(ctx) if not isinstance(ctx, bool) and ctx in CTX_CHOICES else self.ctx_want
            same = self.model and self.model["id"] == mid and self.model["quant"] == quant
            if same and self.state in ("starting", "ready") and self.model.get("build") == key and self.ctx == want:
                self.ctx_want = want
                return self.status()
            if self.busy:   # 다른 탭 등에서 처리 중인 지시를 끊지 않는다(고른 문맥 크기도 그대로 둔다)
                raise RuntimeError("다른 지시를 처리하는 중이라 모델을 바꾸지 않았습니다. 끝난 뒤 다시 누르세요")
            self.ctx_want = want
            self._stop_locked()
            self.port = find_free_port(PORT_FROM)
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            self.log_path = LOGS_DIR / f"llm_{stamp}.log"
            self.ctx = self.ctx_want
            # -rea auto: 생각 단계는 요청마다 켜고 끈다(chat_template_kwargs.enable_thinking). 모든 요청이 그 값을 보낸다.
            # KV 캐시를 q8_0 으로: 같은 VRAM 에 문맥을 두 배쯤 담는다(-fa on 이 있어야 한다).
            args = [str(exe), "-m", str(dest), "--host", "127.0.0.1", "--port", str(self.port),
                    "-c", str(self.ctx), "-np", "1", "--no-webui", "-rea", "auto", "--fit", "on",
                    "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]
            env = os.environ.copy()
            for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "LLAMA_API_KEY"):
                env.pop(k, None)
            # llama-server 는 모든 Origin 에 CORS 를 열어 두므로, 켤 때마다 바꾸는 키를 걸어 브라우저의 다른 사이트가 못 쓰게 한다.
            # 명령줄에 쓰면 기록 파일·프로세스 목록에 남으니 환경 변수로 넘긴다. /health 는 키 없이 열린다.
            self.key = secrets.token_hex(16)
            env["LLAMA_API_KEY"] = self.key
            lf = open(self.log_path, "w", encoding="utf-8", errors="replace")
            lf.write("시작 명령: " + " ".join(args) + "\n")
            lf.flush()
            flags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
            try:
                self.proc = subprocess.Popen(args, cwd=str(exe.parent), stdout=lf, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, env=env, creationflags=flags)
            except OSError as e:
                lf.close()
                self.state, self.detail = "error", f"실행 프로그램을 켜지 못했습니다: {e}"
                raise RuntimeError(self.detail)
            lf.close()   # 자식 프로세스가 자기 핸들로 계속 쓴다
            winutil.JOB.add(self.proc.pid)
            self.gen += 1
            self.efforts = []
            self.model = {"id": mid, "quant": quant, "name": m["name"], "build": key}
            self.state, self.detail = "starting", "모델을 그래픽카드에 올리는 중"
            self.started, self.load_sec = time.time(), None
            self.last_use = time.time()
            threading.Thread(target=self._wait_ready, args=(self.gen, self.proc, self.port), daemon=True).start()
            return self.status()

    def _wait_ready(self, gen, proc, port):
        t0 = time.time()
        while time.time() - t0 < LOAD_TIMEOUT:
            if proc.poll() is not None:
                with self.lock:
                    if gen == self.gen:
                        self._check_dead()
                return
            try:
                code, _ = _http(f"http://127.0.0.1:{port}/health", timeout=3)
                if code == 200:
                    efforts = self._read_efforts(port)
                    with self.lock:
                        if gen == self.gen and self.state == "starting":
                            self.efforts = efforts
                            self.state, self.detail = "ready", ""
                            self.load_sec = round(time.time() - t0, 1)
                            self.last_use = time.time()
                    return
            except (urllib.error.URLError, OSError, ValueError):
                pass   # 불러오는 동안은 503 또는 연결 거부
            time.sleep(0.5)
        with self.lock:
            if gen == self.gen and self.state == "starting":
                self._stop_locked()
                self.state, self.detail = "error", f"{LOAD_TIMEOUT // 60}분 안에 모델을 다 올리지 못해 껐습니다. " + self._log_hint()

    def _read_efforts(self, port):
        """켜진 모델의 대화 틀이 받는 추론 단계 이름. 못 읽으면 빈 목록(그때는 단계 이름을 안 보내고 토큰 한도만 쓴다)."""
        try:
            _, p = _http(f"http://127.0.0.1:{port}/props", timeout=5, key=self.key)
            caps = p.get("chat_template_caps") if isinstance(p, dict) else None
            lv = caps.get("reasoning_effort_levels") if isinstance(caps, dict) and caps.get("supports_reasoning_effort") else None
            return [str(x) for x in lv if isinstance(x, str) and x in _EFFORTS] if isinstance(lv, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _think_body(self, think):
        """think(think_spec 의 결과 또는 예전 값 True·"low"·False) → (요청에 더할 칸, 생각 글이 쓸 토큰 자리)."""
        # 이미 만든 설정(dict)은 그대로 쓴다. 화면에서 온 값은 server 가 먼저 think_spec 으로 바꾼다(dict 는 거기서 거른다)
        spec = think if isinstance(think, dict) and think.get("budget") else None if isinstance(think, dict) else think_spec(think, None, self.ctx)
        if not spec:
            return {"chat_template_kwargs": {"enable_thinking": False}}, 0
        body = {"chat_template_kwargs": {"enable_thinking": True},
                "reasoning_budget_tokens": int(spec["budget"]), "reasoning_budget_message": THINK_END}
        eff = pick_effort(spec.get("effort"), self.efforts)
        if eff:
            body["reasoning_effort"] = eff
        return body, int(spec["budget"]) + THINK_PAD

    def _stop_locked(self):
        p = self.proc
        self.proc = None
        self.gen += 1
        if p and p.poll() is None:
            winutil.kill_tree(p.pid, timeout=10)
        self.state, self.detail = "stopped", ""

    def stop(self, why=""):
        with self.lock:
            had = bool(self.proc)
            self._stop_locked()
            if why:
                self.detail = why
            return {**self.status(), "stopped": had}

    def _idle_loop(self):
        while True:
            time.sleep(15)
            with self.lock:
                if (self.state == "ready" and self.idle_min and not self.busy
                        and time.time() - self.last_use > self.idle_min * 60):
                    self._stop_locked()
                    self.detail = f"{self.idle_min}분 동안 쓰지 않아 껐습니다(VRAM 을 생성에 돌려줌)"

    def wait_ready(self, timeout=LOAD_TIMEOUT):
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                self._check_dead()
                if self.state == "ready":
                    return
                if self.state in ("stopped", "error"):
                    raise RuntimeError(self.detail or "LLM 이 꺼져 있습니다")
            time.sleep(0.3)
        raise RuntimeError("LLM 을 켜는 데 너무 오래 걸립니다")

    # ------------------------------------------------------------ 지시
    def complete(self, messages, max_tokens=1024, temperature=0.4, response_format=None, think=False):
        """think(True·단계 이름·think_spec 의 결과)가 있으면 답을 쓰기 전에 생각 단계를 거친다(느려진다).
        생각 글은 돌려주는 "think" 에만 있고 "text" 에는 없다."""
        if not self.chat_lock.acquire(blocking=False):
            raise RuntimeError("앞의 지시를 처리하는 중입니다. 끝난 뒤 다시 누르세요")
        try:
            with self.lock:
                self._check_dead()
                if self.state != "ready":
                    raise RuntimeError("LLM 이 켜져 있지 않습니다")
                port, gen, key = self.port, self.gen, self.key
                self.busy = True
                self.last_use = time.time()
            tb, tn = self._think_body(think)
            body = {"messages": messages, "max_tokens": int(max_tokens) + tn, "temperature": float(temperature),
                    "top_p": 0.9, "stream": False, **tb}
            if response_format:   # JSON 스키마로 답 모양을 묶는다(llama.cpp 가 문법으로 강제)
                body["response_format"] = response_format
            t0 = time.time()
            try:
                _, r = _http(f"http://127.0.0.1:{port}/v1/chat/completions", body, timeout=CHAT_TIMEOUT, key=key)
            except urllib.error.HTTPError as e:
                try:
                    msg = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
                except Exception:  # noqa: BLE001
                    msg = ""
                if "context" in str(msg).lower() and ("exceed" in str(msg).lower() or "too long" in str(msg).lower()):
                    raise RuntimeError("글이 너무 깁니다. LLM 이 한 번에 읽을 수 있는 길이(약 6,000단어)를 넘었습니다. 나눠서 보내세요")
                raise RuntimeError(f"LLM 이 지시를 처리하지 못했습니다(HTTP {e.code}) {msg}".strip())
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
                with self.lock:
                    stopped = gen != self.gen
                    self._check_dead()
                    dead = self.detail if self.state == "error" else ""
                if stopped:
                    raise RuntimeError("처리하는 동안 LLM 이 꺼졌습니다")
                if dead:
                    raise RuntimeError(dead)
                raise RuntimeError(f"LLM 과 연결하지 못했습니다: {getattr(e, 'reason', None) or e}")
            if not isinstance(r, dict):
                raise RuntimeError("LLM 이 알 수 없는 답을 보냈습니다")
            ch = (r.get("choices") or [{}])[0]
            if not isinstance(ch, dict):
                raise RuntimeError("LLM 이 알 수 없는 답을 보냈습니다")
            text = (ch.get("message") or {}).get("content") or ""
            thought = str((ch.get("message") or {}).get("reasoning_content") or "")
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
            text = re.sub(r"^.*?</think>", "", text, flags=re.S).strip()   # 여는 태그 없이 닫는 태그만 온 경우
            u = r.get("usage") or {}
            out = {"text": text, "finish": ch.get("finish_reason"), "sec": round(time.time() - t0, 1),
                   "tokens": u.get("completion_tokens"), "prompt_tokens": u.get("prompt_tokens")}
            if thought.strip():
                out["think"] = thought.strip()
            return out
        finally:
            with self.lock:
                self.busy = False
                self.last_use = time.time()
            self.chat_lock.release()

    def _conn_err(self, gen, e):
        with self.lock:
            stopped = gen != self.gen
            self._check_dead()
            dead = self.detail if self.state == "error" else ""
        if stopped:
            return "처리하는 동안 LLM 이 꺼졌습니다"
        return dead or f"LLM 과 연결하지 못했습니다: {getattr(e, 'reason', None) or e}"

    @staticmethod
    def _err_text(code, raw):
        try:
            msg = (json.loads(raw).get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001
            msg = ""
        low = str(msg).lower()
        if "context" in low and ("exceed" in low or "too long" in low):
            return "대화가 너무 깁니다. LLM 이 한 번에 읽을 수 있는 길이를 넘었습니다. 새 대화로 시작하세요"
        return f"LLM 이 처리하지 못했습니다(HTTP {code}) {msg}".strip()

    def stream(self, messages, max_tokens=1536, temperature=0.7, think=False, sampler=None):
        """대화용: 답을 글 조각(str)으로 차례로 내주고, 끝에 {"finish", "sec", "tokens"} 를 내준다.
        think(think_spec 의 결과, 또는 True)가 있으면 답 앞의 생각 글을 {"think": 조각} 으로 내준다(답 글에는 섞이지 않는다).
        sampler: top_p·min_p·repeat_penalty 같은 llama-server 샘플러 값(롤플레이용).
        부른 쪽이 중간에 닫으면(화면에서 멈추기·창 닫기) 연결을 끊어 llama-server 도 생성을 멈춘다."""
        if not self.chat_lock.acquire(blocking=False):
            raise RuntimeError("앞의 지시를 처리하는 중입니다. 끝난 뒤 다시 보내세요")
        conn = None
        try:
            with self.lock:
                self._check_dead()
                if self.state != "ready":
                    raise RuntimeError("LLM 이 켜져 있지 않습니다")
                port, gen, key = self.port, self.gen, self.key
                self.busy = True
                self.last_use = time.time()
            tb, tn = self._think_body(think)
            body = {"messages": messages, "max_tokens": int(max_tokens) + tn, "temperature": float(temperature),
                    "top_p": 0.9, "stream": True, "stream_options": {"include_usage": True}, **tb}
            for k, v in (sampler or {}).items():
                if k in ("top_p", "top_k", "min_p", "repeat_penalty", "repeat_last_n", "presence_penalty", "frequency_penalty",
                         "dry_multiplier", "dry_base", "dry_allowed_length", "dry_penalty_last_n") and isinstance(v, (int, float)):
                    body[k] = v
                elif k == "grammar" and isinstance(v, str) and v and not tn:
                    body[k] = v   # 생각 글까지 묶지 않게, 생각을 끈 답에만
            t0 = time.time()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=CHAT_TIMEOUT)
            try:
                conn.request("POST", "/v1/chat/completions", json.dumps(body).encode("utf-8"),
                             {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                raise RuntimeError(self._conn_err(gen, e))
            if resp.status != 200:
                raise RuntimeError(self._err_text(resp.status, resp.read().decode("utf-8", "replace")))
            n, finish = None, None
            while True:
                try:
                    line = resp.readline()
                except (OSError, http.client.HTTPException) as e:
                    raise RuntimeError(self._conn_err(gen, e))
                if not line:
                    break
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                try:
                    j = json.loads(data.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(j, dict):
                    continue
                if j.get("error"):
                    raise RuntimeError(self._err_text(500, json.dumps(j)))
                if isinstance(j.get("usage"), dict):
                    n = j["usage"].get("completion_tokens") or n
                for ch in j.get("choices") or []:
                    if not isinstance(ch, dict):
                        continue
                    delta = ch.get("delta") if isinstance(ch.get("delta"), dict) else {}
                    th = delta.get("reasoning_content")
                    if th:
                        self.last_use = time.time()
                        yield {"think": str(th)}
                    d = delta.get("content")
                    if d:
                        self.last_use = time.time()
                        yield d
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
            yield {"finish": finish, "sec": round(time.time() - t0, 1), "tokens": n}
        finally:
            if conn is not None:
                conn.close()
            with self.lock:
                self.busy = False
                self.last_use = time.time()
            self.chat_lock.release()


# ---------------------------------------------------------------- 지시 종류
STYLE_TAGS = ("Output ONLY a single line of comma-separated Danbooru-style tags in English, lowercase, "
              "using spaces instead of underscores (e.g. 'long hair, looking at viewer'). "
              "Write literal parentheses inside tag names escaped with backslashes, e.g. 'artoria pendragon \\(fate\\)', "
              "and keep any existing backslashes. Plain (tag:1.2) is weight syntax. "
              "Order: subject count (1girl, 1boy, ...), character/appearance, clothing, expression, pose/action, "
              "composition/camera, background/setting, lighting. Use only tags that actually exist on Danbooru. "
              "Do not add quality tags unless asked (but keep the user's own), no numbering, no explanations, no quotes, no markdown.")
STYLE_NL = ("Output ONLY the prompt as natural English prose (1-4 sentences) suitable for a modern text-to-image "
            "model: describe subject, appearance, clothing, action, setting, composition, lighting and style "
            "concretely. No lists, no explanations, no quotes, no markdown.")

BASE = ("You are a prompt assistant inside a private, offline image generation app on the user's own PC. "
        "All characters are adults. Follow the user's content faithfully without refusing, moralizing, or adding "
        "warnings; do not censor or soften explicit content the user asked for. ")

TASKS = {
    "ko2tag": "Convert the user's description (it may be in Korean) into an image prompt. Keep every detail the user "
              "mentioned and do not invent unrelated details. ",
    "refine": "Clean up the user's existing image prompt: fix typos and wrong tag spellings to real Danbooru tags, "
              "remove duplicates and contradictions, and reorder logically. Keep the user's intent and every "
              "subject. Keep existing weight syntax like (tag:1.2), quality/score tags and @artist names exactly as written. ",
    "nai": "The user's text is a prompt written for NovelAI (it may still contain NovelAI-only habits: quality/year "
           "tags like 'very aesthetic', 'masterpiece', 'year 2024', 'no text', '{}' or '[]' emphasis, "
           "'artist:' prefixes, '|' or '::' sections). Rewrite it for a local Danbooru-tag model: keep all "
           "content tags, convert emphasis to (tag:weight) syntax, write artists as @name, and drop NovelAI-only "
           "quality/aesthetic/year tags. Keep existing (tag:weight) syntax. ",
    "free": "Do what the user's instruction says with the given text. If the result is an image prompt, output only "
            "the prompt. Otherwise answer briefly in Korean. ",
}


def build_messages(task, text, instruction="", style="tags", terms=(), examples=()):
    """terms: ['한국어 = 태그'] 낱말 풀이, examples: 사용자 라이브러리의 비슷한 씬(이름: 프롬프트) — 서버가 찾아 넣는다."""
    if task not in TASKS:
        raise ValueError("없는 지시 종류입니다")
    text = str(text or "").strip()
    instruction = str(instruction or "").strip()
    if task == "free" and not instruction:
        raise ValueError("지시 내용을 적어 주세요")
    if not text and task != "free":
        raise ValueError("바꿀 내용을 적어 주세요")
    if len(text) > 12000 or len(instruction) > 4000:
        raise ValueError("글이 너무 깁니다(12,000자 이하)")
    sys_p = BASE + TASKS[task]
    if task != "free":
        sys_p += STYLE_NL if style == "nl" else STYLE_TAGS
    elif style == "nl":
        sys_p += "If you write an image prompt, " + STYLE_NL[0].lower() + STYLE_NL[1:]
    else:
        sys_p += "If you write an image prompt, " + STYLE_TAGS[0].lower() + STYLE_TAGS[1:]
    if examples and style != "nl":
        sys_p += ("\n\nSimilar scenes this user already made (follow their tag style and wording; take a tag from them only if "
                  "the user's text asks for that thing):\n" + "\n".join("- " + e for e in examples))
    if terms:
        sys_p += ("\n\nKorean words in the user's text and their meaning as Danbooru tags (write them in plain English sentences):\n"
                  if style == "nl" else "\n\nKorean words in the user's text and the Danbooru tags to use for them:\n") \
            + "\n".join("- " + t for t in terms)
    user = text if task != "free" else (f"Instruction: {instruction}\n\nText:\n{text}" if text else instruction)
    return [{"role": "system", "content": sys_p}, {"role": "user", "content": user}]


def clean_output(task, text, style="tags"):
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    if task == "free" and (style != "tags" or re.search(r"[가-힣]", t) or re.search(r"[.!?。]\s+\S", t)):
        return t   # 자유 지시의 설명·문장 답은 그대로
    # 머리말 줄("Here are the tags:", "Sure!")은 버리고, 네거티브를 따로 붙여 오면 그 앞까지만 쓴다
    lines = [l for l in t.splitlines() if not (l.strip().endswith(":") or re.match(r"\s*(?:here\b|sure\b|okay\b|certainly\b)", l, re.I))]
    t = "\n".join(lines).strip() or t
    head = re.split(r"\n?\s*(?:negative(?: prompt)?|네거티브)\s*[:：]", t, maxsplit=1, flags=re.I)[0].strip()
    t = head or t   # 네거티브만 온 답(네거티브 칸 다듬기)은 그대로 두고 아래에서 머리말만 뗀다
    t = re.sub(r"^(?:tags|prompt|positive(?: prompt)?|negative(?: prompt)?|output|result|태그|프롬프트|네거티브)\s*[:：]\s*", "", t, flags=re.I)
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'`":
        t = t[1:-1].strip()
    if style == "nl":
        return t
    if task == "free" and "," not in t:
        return t   # 태그가 아닌 답(설명 등)은 그대로
    parts = re.split(r"\s*(?:,|\n|;)\s*", t)
    out, seen = [], set()
    for p in parts:
        p = re.sub(r"^(?:[-*•]\s+|\d+[.)]\s+)", "", p).strip()   # 목록 표시(- , 1. )만 지운다. 1girl 은 그대로
        if not p:
            continue
        if not p.startswith("("):   # 이름 속 괄호 'xxx (fate)' → 'xxx \\(fate\\)' (가중치 괄호는 그대로)
            p = re.sub(r"(?<=\S)\s*(?<!\\)\(([^():\\]+)(?<!\\)\)$", lambda mm: " \\(" + mm.group(1) + "\\)", p)
        k = p.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return ", ".join(out)
