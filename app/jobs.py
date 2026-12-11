# -*- coding: utf-8 -*-
"""작업 대기열, 실행, 결과 저장, 시간·메모리 측정."""
import datetime
import hashlib
import json
import os
import queue
import shutil
import threading
import time
import traceback
import uuid
from collections import deque
from pathlib import Path

import winutil
import workflows
from lis_paths import COMFY_INPUT, COMFY_OUTPUT, HISTORY_FILE, OUTPUT_DIR, UPLOADS_DIR

LOADER_NODES = {"UNETLoader", "CLIPLoader", "DualCLIPLoader", "VAELoader", "LoraLoaderModelOnly",
                "CheckpointLoaderSimple"}
ENCODE_HINT = ("TextEncode", "CLIPTextEncode")


class _Cancelled(Exception):
    """후보정(얼굴·손) 중에 취소를 눌렀을 때."""


def ko_error(msg, exc_type="", node_type=""):
    """ComfyUI 오류를 이해하기 쉬운 한국어 안내로 바꾼다. (원문은 따로 보존)"""
    m = (msg or "") + " " + (exc_type or "")
    low = m.lower()
    if "엔진 결과 파일이 없습니다" in m:
        return ("엔진이 결과 파일을 새로 저장하지 않았습니다. 같은 설정을 다시 생성할 때 엔진이 이전 결과를 재사용하면서 생긴 문제입니다. "
                "앱을 최신으로 바꾼 뒤에는 생기지 않으며, 지금은 시드를 바꾸거나 다시 시도하면 됩니다.")
    if "out of memory" in low or "outofmemory" in low or "cuda error: out of memory" in low:
        return ("GPU 메모리(VRAM)가 부족합니다. 해상도를 낮추거나 '저메모리' 프리셋, 또는 "
                "실행 프로필 '저메모리' 로 바꾼 뒤 다시 시도하세요. 다른 GPU 사용 프로그램(게임 등)을 닫으면 도움이 됩니다.")
    if "1455" in m or "paging file" in low or "페이징 파일" in m or "commit" in low and "memory" in low:
        return ("시스템 가상 메모리(커밋 한도)가 부족합니다. 페이지 파일이 작아(현재 약 2GB) 대형 모델을 RAM 에 "
                "올리지 못했습니다. 다른 프로그램을 닫거나 페이지 파일을 늘린 뒤 다시 시도하세요(설명서 참고).")
    if "defaultcpuallocator" in low or "not enough memory" in low or "can't allocate memory" in low \
            or "memoryerror" in low:
        return "시스템 RAM 이 부족합니다. 다른 프로그램을 닫거나 저메모리 프리셋을 사용하세요."
    if "value not in list" in low or "not in list" in low or "no such file" in low or "filenotfound" in low:
        return "필요한 모델 파일이 없거나 이름이 다릅니다. ☰ → '이미지 모델 받기·지우기' 에서 그 모델을 받으세요(LoRA 파일이면 models/loras 폴더에 있는지 확인)."
    if "invalid quantization" in low or "quant" in low and "unsupported" in low:
        return "이 PC 의 실행 환경이 해당 양자화 형식을 지원하지 않습니다. 설명서의 대체 설정을 확인하세요."
    if "interrupted" in low:
        return "작업이 취소되었습니다."
    if "connection refused" in low or "urlopen error" in low or "10061" in m:
        return "내부 엔진(ComfyUI)에 연결할 수 없습니다. 자동 재시작을 기다리거나 '엔진 재시작' 을 누르세요."
    if "image" in low and ("cannot identify" in low or "truncated" in low):
        return "참조 이미지 파일을 읽을 수 없습니다. PNG/JPG/WebP 이미지를 사용하세요."
    return f"생성 중 오류가 발생했습니다({node_type or '알 수 없는 단계'}). 아래 원문 오류와 로그를 확인하세요."


def image_check(path):
    """검은 이미지·단색·깨짐 의심 여부를 간단히 확인."""
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as im:
            im.load()
            w, h = im.size
            rgb = im.convert("RGB")
            st = ImageStat.Stat(rgb)
            mean = sum(st.mean) / 3
            std = sum(st.stddev) / 3
            ext = rgb.getextrema()
            # 형태 없이 잔무늬(노이즈)만 있는지: 16×16 으로 줄였을 때 밝기 차이가 거의 사라지면 큰 형태가 없는 것
            gray = rgb.convert("L")
            full_sd = ImageStat.Stat(gray).stddev[0]
            low_sd = ImageStat.Stat(gray.resize((16, 16), Image.BOX)).stddev[0]
            structure = low_sd / full_sd if full_sd > 0 else 0
            alpha = None
            with Image.open(path) as im2:
                if im2.mode in ("RGBA", "LA"):
                    alpha = ImageStat.Stat(im2.getchannel("A")).mean[0]
        flags = []
        if mean < 3:
            flags.append("거의 검은 이미지")
        if std < 2:
            flags.append("단색에 가까움(생성 실패 의심)")
        if full_sd > 10 and structure < 0.55:
            flags.append(f"형태 없이 잔무늬만 있는 이미지 의심(구조 지수 {structure:.2f}) — 프롬프트의 음수·과도한 가중치를 확인하세요")
        if alpha is not None and alpha < 250:
            flags.append(f"투명 영역 있음(알파 평균 {alpha:.0f}/255)")
        return {"ok": not flags, "width": w, "height": h, "mean": round(mean, 2), "std": round(std, 2),
                "extrema": ext, "alpha_mean": None if alpha is None else round(alpha, 1), "flags": flags,
                "structure": round(structure, 3),
                "mode_saved": "RGBA" if alpha is not None else "RGB"}
    except Exception as e:
        return {"ok": False, "flags": [f"이미지를 열 수 없음: {e}"]}


def flatten_opaque_alpha(path, level=9):
    """Qwen-Image 2.1 VAE 는 RGBA 로 출력한다. 의도한 투명 영역이 없는데 알파가 246~255 처럼
    살짝 비는 경우(실측) 다른 프로그램에서 희미하게 비쳐 보이지 않도록 알파를 떼고 RGB 로 저장한다.
    알파 200 미만 픽셀이 0.5% 이상이면 '투명 배경 이미지'로 보고 RGBA 를 그대로 둔다."""
    from PIL import Image
    with Image.open(path) as im:
        if im.mode != "RGBA":
            return None
        a = im.getchannel("A")
        amin, amax = a.getextrema()
        hist = a.histogram()
        n = im.width * im.height
        low = sum(hist[:200]) / n
        info = {"alpha_min": amin, "alpha_max": amax, "alpha_below_200_ratio": round(low, 4)}
        if low >= 0.005:
            info["kept_rgba"] = True
            return info
        rgb = im.convert("RGB")
    rgb.save(path, "PNG", compress_level=level)
    info["kept_rgba"] = False
    info["note"] = "의도한 투명 영역이 없어 알파 채널을 제거하고 RGB 로 저장"
    return info


def prepare_anima_ref(ids):
    """Anima 캐릭터 참조 이미지를 엔진 입력 폴더에 둔다. 여러 장이면 높이를 맞춰 흰 여백을 두고 나란히 붙인다
    (어댑터 안내: 두 캐릭터는 이미지를 옆으로 이어 붙이고 프롬프트에 왼쪽·오른쪽을 적는다)."""
    from PIL import Image
    srcs = []
    for i, ref in enumerate(ids):
        src = UPLOADS_DIR / Path(ref).name
        if not src.exists():
            raise workflows.ParamError(f"캐릭터 참조 이미지 {i + 1} 파일을 찾을 수 없습니다. 캐릭터 편집 창에서 다시 올려 주세요.")
        srcs.append(src)
    if len(srcs) == 1:
        name = f"lis_{srcs[0].name}"
        if not (COMFY_INPUT / name).exists():
            shutil.copy2(srcs[0], COMFY_INPUT / name)
        return name
    key = hashlib.sha1("|".join(s.name for s in srcs).encode()).hexdigest()[:16]
    name = f"lis_refmix_{key}.png"
    dst = COMFY_INPUT / name
    if not dst.exists():
        ims = []
        for s in srcs:
            with Image.open(s) as im:
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, mask=im.getchannel("A"))
                ims.append(bg)
        H = min(1024, max(im.height for im in ims))
        ims = [im.resize((max(1, round(im.width * H / im.height)), H), Image.LANCZOS) for im in ims]
        gap = 24
        out = Image.new("RGB", (sum(im.width for im in ims) + gap * (len(ims) - 1), H), (255, 255, 255))
        x = 0
        for im in ims:
            out.paste(im, (x, 0))
            x += im.width + gap
        out.save(dst, "PNG", compress_level=PNG_LEVEL)
    return name



PNG_LEVEL = 9  # PNG 최대 압축(무손실 — 화질은 같고 용량만 줄어듦)
PNG_QUICK = 4  # 먼저 빨리 저장할 때(엔진 기본과 같음). 최대 압축은 뒤에서 다시 한다


def recompress_png(path):
    """엔진(ComfyUI)이 기본 압축(4)으로 쓴 PNG 를 최대 압축으로 다시 저장. 픽셀·텍스트 정보·색 프로필은 그대로."""
    from PIL import Image, PngImagePlugin
    path = Path(path)
    st0 = path.stat()
    before = st0.st_size
    # 임시 파일 이름은 .png 로 끝나지 않게(중간에 앱이 꺼져도 갤러리에 그림으로 잡히지 않는다)
    tmp = path.with_name(path.name + ".recompress.tmp")
    try:
        with Image.open(path) as im:
            im.load()
            pi = PngImagePlugin.PngInfo()
            for k, v in (getattr(im, "text", None) or {}).items():
                pi.add_text(k, v)
            kw = {"pnginfo": pi, "compress_level": PNG_LEVEL}
            if im.info.get("icc_profile"):
                kw["icc_profile"] = im.info["icc_profile"]
            im.save(tmp, "PNG", **kw)
        after = tmp.stat().st_size
        if after >= before:
            return {"png_level": PNG_LEVEL, "bytes_before": before, "bytes_after": before}
        # 파일 날짜는 그대로 둔다(미리보기를 다시 만들거나 정렬이 바뀌지 않게)
        os.utime(tmp, ns=(st0.st_atime_ns, st0.st_mtime_ns))
        # 뒤에서 도는 동안 사용자가 그 그림을 옮기거나 지우거나 고쳤으면 건드리지 않는다
        for _ in range(6):
            try:
                st1 = path.stat()
            except OSError:
                return {"png_level": PNG_LEVEL, "skipped": "파일이 옮겨졌거나 지워짐"}
            if (st1.st_size, st1.st_mtime_ns) != (before, st0.st_mtime_ns):
                return {"png_level": PNG_LEVEL, "skipped": "그 사이 파일이 바뀜"}
            try:
                os.replace(tmp, path)
                return {"png_level": PNG_LEVEL, "bytes_before": before, "bytes_after": after}
            except PermissionError:   # 다른 곳에서 읽는 중: 잠깐 뒤 다시
                time.sleep(0.5)
        return {"png_level": PNG_LEVEL, "skipped": "다른 프로그램이 파일을 쓰는 중"}
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass

def composite_inpaint(result_path, orig_path, mask_path):
    """마스크 바깥은 원본 픽셀 그대로 두고 칠한 곳만 새 결과로 바꾼다(VAE 를 거치며 생기는 미세한 색 변화 방지).
    마스크의 흐린 가장자리(화면에서 '가장자리 부드럽게')가 그대로 섞임 정도가 된다."""
    from PIL import Image
    with Image.open(result_path) as r:
        r.load()
        res = r.copy()
    with Image.open(orig_path) as o:
        orig = o.convert(res.mode)
    with Image.open(mask_path) as m:
        mask = m.convert("RGB").getchannel("R")
    if orig.size != res.size:
        orig = orig.resize(res.size, Image.LANCZOS)
    if mask.size != res.size:
        mask = mask.resize(res.size, Image.BILINEAR)
    out = Image.composite(res, orig, mask)
    out.save(result_path, "PNG", compress_level=PNG_LEVEL)
    hist = mask.histogram()
    painted = sum(hist[128:]) / (mask.width * mask.height)
    return {"composited": True, "mask_area_ratio": round(painted, 4)}


def export_resize(src, dst, w, h):
    from PIL import Image
    with Image.open(src) as im:
        im = im.convert("RGB")
        sw, sh = im.size
        scale = max(w / sw, h / sh)
        nw, nh = max(w, round(sw * scale)), max(h, round(sh * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        left, top = (nw - w) // 2, (nh - h) // 2
        im = im.crop((left, top, left + w, top + h))
        im.save(dst, "PNG", compress_level=PNG_LEVEL)
    return {"export_size": [w, h], "method": f"LANCZOS 확대/축소 후 중앙 자르기 (원본 {sw}x{sh})"}


class MemSampler:
    """작업 중 0.5초 간격으로 VRAM·RAM·커밋 최대값을 기록."""

    def __init__(self, comfy_pid_fn):
        self.pid_fn = comfy_pid_fn
        self._stop = threading.Event()
        self.peak = {}
        self.baseline = {}
        self.t = None

    def start(self):
        self.baseline = self.sample()
        self.peak = dict(self.baseline)
        self._stop.clear()
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def sample(self):
        s = {}
        g = winutil.NVML.memory()
        s["vram_used"] = g.get("vram_used")
        s["vram_total"] = g.get("vram_total")
        m = winutil.system_memory()
        s["ram_used"] = m.get("ram_used")
        s["ram_total"] = m.get("ram_total")
        s["commit_total"] = m.get("commit_total")
        s["commit_limit"] = m.get("commit_limit")
        pid = self.pid_fn()
        if pid:
            pm = winutil.process_memory(pid)
            s["engine_rss"] = pm.get("rss")
            s["engine_private"] = pm.get("private")
        return s

    def _loop(self):
        while not self._stop.wait(0.5):
            s = self.sample()
            for k, v in s.items():
                if v is not None and (self.peak.get(k) is None or v > self.peak[k]):
                    self.peak[k] = v

    def stop(self):
        self._stop.set()
        if self.t:
            self.t.join(2)
        return {"baseline": self.baseline, "peak": self.peak}


class JobManager:
    def __init__(self, comfy):
        self.comfy = comfy
        self.queue = deque()
        self.jobs = {}
        self.current = None
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.loaded_family = None
        self.loaded_desc = None
        self.events = deque(maxlen=200)
        self.history = self._load_history()
        self.first_run_done = set()
        self._wait = {}
        # 이번 묶음(대기열이 비어 있다가 새로 채워진 뒤부터) 진행 현황: 완료/전체, 장당 시간
        self.batch = {"total": 0, "done": 0, "failed": 0, "start": None, "durs": []}
        self._png_q = queue.Queue()   # 뒤에서 최대 압축할 결과 파일
        threading.Thread(target=self._png_worker, daemon=True).start()
        threading.Thread(target=self._worker, daemon=True).start()

    # ------------------------------------------------------------ PNG 최대 압축(뒤에서)
    def _png_worker(self):
        while True:
            path = self._png_q.get()
            try:
                recompress_png(path)
            except Exception as e:   # 압축에 실패해도 원본(빠른 압축)은 그대로 남는다
                print(f"[PNG 압축] {Path(path).name}: {type(e).__name__}: {e}")
            finally:
                self._png_q.task_done()

    def png_flush(self, timeout=8.0):
        """남은 압축이 끝나길 잠깐 기다린다(앱 종료 직전). 다 끝났으면 True."""
        end = time.time() + timeout
        while self._png_q.unfinished_tasks and time.time() < end:
            time.sleep(0.05)
        return not self._png_q.unfinished_tasks

    # ------------------------------------------------------------ history
    def _load_history(self):
        out = []
        if HISTORY_FILE.exists():
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        pass
        try:
            out = self._compact_history_file(out)
        except Exception as e:  # 정리에 실패해도 앱은 그대로 켠다(기록 파일은 건드리지 않은 상태)
            print(f"[기록 정리 건너뜀] {e}")
        # 선별 갤러리가 이 기록으로 이미지를 보여 주므로 넉넉히 남긴다(예전엔 500건만 남겨 앱을 다시 켜면 오래된 선별 이미지가 갤러리에서 사라졌다)
        return out[-50000:]

    @staticmethod
    def _recycled(h, gone):
        """휴지통으로 보내서 출력 파일이 하나도 안 남은 완료 기록인가."""
        outs = h.get("outputs")
        return h.get("status") == "done" and bool(outs) and all(o.get("rel") in gone for o in outs)

    def _compact_history_file(self, recs):
        """앱을 켤 때: 휴지통으로 보낸 이미지의 기록을 기록 파일에서 덜어낸다(이미지가 없는 기록이 수만 건 쌓여
        시작과 갤러리가 느려지는 것을 막음). 덜어내기 전 파일은 history.before_cleanup.jsonl 로 하나만 남긴다."""
        import library
        _, gone = library.hidden_sets(library.cur_load())
        keep = [h for h in recs if not self._recycled(h, gone)]
        dropped = len(recs) - len(keep)
        if not dropped:
            return recs
        tmp = HISTORY_FILE.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for h in keep:
                f.write(json.dumps(h, ensure_ascii=False) + "\n")
        os.replace(HISTORY_FILE, HISTORY_FILE.with_name("history.before_cleanup.jsonl"))
        os.replace(tmp, HISTORY_FILE)
        left = library.forget_recycled({o.get("rel") for h in keep for o in h.get("outputs") or []},
                                       {h.get("id") for h in keep})
        print(f"[기록 정리] 휴지통으로 보낸 이미지 기록 {dropped}건을 덜어냈습니다 (남은 기록 {len(keep)}건, 삭제 표시 {left}건)")
        return keep

    def forget_recycled(self):
        """이미지를 휴지통으로 보낸 직후: 그 기록을 메모리에서 바로 뺀다(파일에서는 다음에 앱을 켤 때 덜어냄)."""
        import library
        _, gone = library.hidden_sets(library.cur_view())
        with self.lock:
            keep = [h for h in self.history if not self._recycled(h, gone)]
            n = len(self.history) - len(keep)
            if n:
                self.history = keep
        return n

    def _append_history(self, rec):
        with self.lock:
            self.history.append(rec)
            with open(HISTORY_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------ queue api
    def submit(self, params, front=None):
        """front 가 숫자면 대기열 그 자리(0 = 맨 앞)에 넣는다(우선 예약)."""
        q = workflows.validate(params)
        import detailer
        # 인페인트·편집(지시문 프롬프트)에서는 후보정을 쓰지 않는다
        q["detailer"] = None if q["mode"] in ("inpaint", "edit") else detailer.norm_opts(params.get("detailer"))
        if params.get("detail_src") and not q["detailer"]:
            raise workflows.ParamError("보정할 자리(얼굴·손)를 고르세요")
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "params": q, "status": "queued", "created": time.time(),
               "message": "대기 중", "progress": None, "events": []}
        with self.cv:
            if not self.queue and not self.current:
                self.batch = {"total": 0, "done": 0, "failed": 0, "start": time.time(), "durs": []}
            self.batch["total"] += 1
            self.jobs[jid] = job
            if front is None:
                self.queue.append(jid)
            else:
                job["priority"] = True
                self.queue.insert(max(0, min(int(front), len(self.queue))), jid)
            self.cv.notify()
        return job

    def move(self, jid, where):
        """대기 중인 작업 순서 바꾸기: front(맨 앞) / back(맨 뒤) / up / down."""
        with self.cv:
            if jid not in self.queue:
                return False, "대기 중인 작업이 아닙니다(이미 시작했거나 끝났습니다)"
            q = list(self.queue)
            i = q.index(jid)
            q.pop(i)
            j = {"front": 0, "back": len(q), "up": max(0, i - 1), "down": min(len(q), i + 1)}.get(where, i)
            q.insert(j, jid)
            self.queue.clear()
            self.queue.extend(q)
            return True, "순서를 바꿨습니다"

    def _log_pos(self):
        try:
            lp = self.comfy.log_path
            return (lp, lp.stat().st_size) if lp and lp.exists() else (None, 0)
        except Exception:
            return (None, 0)

    def _check_lora_log(self, job, log_pos):
        # LoRA 가 이 모델과 맞지 않으면 ComfyUI 가 'lora key not loaded' 를 남기고 그냥 넘어간다 → 알려 준다
        lp, pos = log_pos
        if not lp:
            return
        try:
            with open(lp, "r", encoding="utf-8", errors="replace") as f:
                f.seek(pos)
                txt = f.read()
        except Exception:
            return
        n = txt.count("lora key not loaded")
        if n:
            eff = job.get("effective") or {}
            ul = eff.get("user_loras") or {}
            ul["mismatch_keys"] = n
            ul.setdefault("notes", []).append(
                f"LoRA 키 {n}개를 이 모델에 넣지 못했습니다. 다른 모델(예: SDXL)용 LoRA 이면 효과가 없거나 일부만 적용됩니다.")
            eff["user_loras"] = ul
            job["effective"] = eff

    def _batch_finish(self, job):
        # 작업 하나가 끝날 때 묶음 현황을 갱신한다. 취소한 작업은 전체 장수에서 뺀다
        b = self.batch
        st = job.get("status")
        if st == "done":
            b["done"] += 1
            if job.get("started") and job.get("finished"):
                b["durs"] = (b["durs"] + [job["finished"] - job["started"]])[-8:]
        elif st == "failed":
            b["failed"] += 1
        elif st == "cancelled":
            b["total"] = max(0, b["total"] - 1)

    def batch_info(self):
        b = self.batch
        now = time.time()
        processed = b["done"] + b["failed"]
        remaining = max(0, b["total"] - processed)
        cur = self.jobs.get(self.current) if self.current else None
        cur_el = (now - cur["started"]) if cur and cur.get("started") else 0
        avg = None
        if b["durs"]:
            avg = sum(b["durs"]) / len(b["durs"])
        elif cur and cur.get("progress") and cur_el > 3:
            # 아직 끝난 장이 없으면 지금 장의 스텝 진행률로 한 장 시간을 어림한다
            pr = cur["progress"]
            frac = (pr.get("value") or 0) / max(1, pr.get("max") or 1)
            if frac >= 0.15:
                avg = cur_el / frac
        eta = None
        if avg and remaining:
            eta = max(0.0, remaining * avg - (min(cur_el, avg * 0.95) if cur else 0))
        return {"total": b["total"], "done": b["done"], "failed": b["failed"], "remaining": remaining,
                "per_min": round(60.0 / avg, 2) if avg else None, "sec_per_image": round(avg, 1) if avg else None,
                "eta_sec": round(eta) if eta is not None else None,
                "elapsed": round(now - b["start"]) if b["start"] else 0, "estimated": not b["durs"]}

    def cancel(self, jid):
        running = False
        pid = None
        with self.lock:
            job = self.jobs.get(jid)
            if not job:
                return False, "작업을 찾을 수 없습니다"
            if job["status"] == "queued":
                try:
                    self.queue.remove(jid)
                except ValueError:
                    pass
                job["status"] = "cancelled"
                job["message"] = "대기 중 취소됨"
                job["finished"] = time.time()
                self._batch_finish(job)
                return True, "대기 중인 작업을 취소했습니다"
            if job["status"] == "running":
                job["cancel_requested"] = True
                pid = job.get("prompt_id")
                running = True
        if running:
            try:
                if pid:
                    self.comfy.delete_from_queue(pid)
                self.comfy.interrupt(pid)
            except Exception as e:
                return False, f"취소 요청 실패: {e}"
            return True, "실행 중인 작업에 취소를 요청했습니다"
        return False, "이미 끝난 작업입니다"

    def snapshot(self):
        with self.lock:
            cur = self.jobs.get(self.current) if self.current else None
            return {"current": _job_public(cur) if cur else None,
                    "queue": [_job_public(self.jobs[j]) for j in self.queue],
                    "batch": self.batch_info(),
                    "loaded_family": self.loaded_family, "loaded_desc": self.loaded_desc}

    def get(self, jid):
        j = self.jobs.get(jid)
        return _job_public(j, full=True) if j else None

    # ------------------------------------------------------------ comfy events
    def on_event(self, msg):
        t = msg.get("type")
        data = msg.get("data") or {}
        pid = data.get("prompt_id")
        if t == "_engine_exit":
            with self.lock:
                if self.current:
                    w = self._wait.get(self.jobs[self.current].get("prompt_id"))
                    if w:
                        w["error"] = {"exception_message": "내부 엔진 프로세스가 종료되었습니다",
                                      "exception_type": "EngineExit"}
                        w["done"].set()
            self.loaded_family = None
            self.loaded_desc = None
            return
        if not pid or pid not in self._wait:
            return
        w = self._wait[pid]
        now = msg.get("_t", time.time())
        if t == "executing":
            node = data.get("node")
            if node is None:
                w["done"].set()
                return
            w["node_times"].append((node, now))
            w["current_node"] = node
        elif t == "progress":
            w["progress"].append((data.get("value"), data.get("max"), now, data.get("node")))
        elif t == "execution_cached":
            w["cached"] = data.get("nodes") or []
        elif t == "executed":
            # 노드 출력(UI 결과). --cache-none 에서는 /history 의 outputs 가 비므로 여기서도 모아 둔다.
            out = data.get("output") or {}
            if out:
                w.setdefault("ws_outputs", {})[str(data.get("node"))] = out
        elif t == "execution_error":
            w["error"] = data
            w["done"].set()
        elif t == "execution_interrupted":
            w["interrupted"] = True
            w["done"].set()
        elif t == "execution_success":
            w["success"] = True
            w["done"].set()

    # ------------------------------------------------------------ worker
    def _worker(self):
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                jid = self.queue.popleft()
                job = self.jobs[jid]
                if job["status"] != "queued":
                    continue
                self.current = jid
                job["status"] = "running"
                job["started"] = time.time()
            try:
                self._run(job)
            except Exception as e:
                job["status"] = "failed"
                job["error_raw"] = f"{type(e).__name__}: {e}"
                job["error_ko"] = ko_error(str(e), type(e).__name__)
                job["message"] = job["error_ko"]
                job["traceback"] = traceback.format_exc()[-4000:]
            finally:
                job["finished"] = time.time()
                with self.lock:
                    self.current = None
                    self._batch_finish(job)
                # 취소한 작업은 히스토리에 남기지 않는다(2026-11-10 요청)
                if job["status"] != "cancelled":
                    self._record(job)

    def _wait_engine(self, job, timeout=900):
        t0 = time.time()
        while self.comfy.state != "ready":
            if self.comfy.state in ("error", "stopped") and time.time() - t0 > 5:
                if self.comfy.restart_count < 3:
                    job["message"] = "내부 엔진을 다시 시작하는 중"
                    self.comfy.restart()
                else:
                    raise RuntimeError("내부 엔진을 시작할 수 없습니다. logs 폴더의 comfyui 로그를 확인하세요.")
            job["message"] = "내부 엔진 준비 중"
            if time.time() - t0 > timeout:
                raise RuntimeError("내부 엔진 준비 시간 초과")
            time.sleep(1)

    def _prepare_refs(self, q):
        if q.get("mode") == "inpaint":
            src = UPLOADS_DIR / Path(q["mask"]).name
            if not src.exists():
                raise workflows.ParamError("인페인트 마스크 파일을 찾을 수 없습니다. 다시 칠해 주세요.")
            q["mask_file"] = f"lis_{src.name}"
            if not (COMFY_INPUT / q["mask_file"]).exists():
                shutil.copy2(src, COMFY_INPUT / q["mask_file"])
        if q.get("anima_refs"):
            q["anima_ref_file"] = prepare_anima_ref(q["anima_refs"])
        files = []
        for i, ref in enumerate(q.get("refs") or []):
            src = UPLOADS_DIR / Path(ref).name
            if not src.exists():
                raise workflows.ParamError(f"참조 이미지 {i + 1} 파일을 찾을 수 없습니다. 다시 올려 주세요.")
            dst_name = f"lis_{src.name}"
            dst = COMFY_INPUT / dst_name
            if not dst.exists():
                shutil.copy2(src, dst)
            files.append(dst_name)
        return files

    def _run_assist(self, job, q):
        """선택 기능: 로컬 LLM(Krea 2 텍스트 인코더)으로 번역·보강. 결과는 원문과 함께 기록한다."""
        label = "영어 번역" if q["prompt_assist"] == "translate" else "Krea 공식 프롬프트 보강"
        job["message"] = f"{label} 중 (로컬 Qwen3-VL-4B)"
        graph = workflows.build_prompt_assist(q)
        t0 = time.time()
        code, resp = self.comfy.queue_prompt(graph)
        if code != 200 or "prompt_id" not in resp:
            raise RuntimeError("프롬프트 도우미 워크플로 검증 실패: " + json.dumps(resp, ensure_ascii=False)[:800])
        pid = resp["prompt_id"]
        job["prompt_id"] = pid
        w = {"done": threading.Event(), "node_times": [], "progress": [], "cached": [], "error": None,
             "interrupted": False, "success": False, "current_node": None, "ws_outputs": {}}
        self._wait[pid] = w
        while not w["done"].wait(0.5):
            if not self.comfy.alive():
                break
        self._wait.pop(pid, None)
        if w.get("interrupted") or job.get("cancel_requested"):
            job["cancel_requested"] = True
            return
        if w.get("error"):
            e = w["error"]
            raise RuntimeError(f"프롬프트 도우미 실패: {e.get('exception_type', '')}: {e.get('exception_message', '')}")
        hist = self.comfy.history(pid).get(pid, {})
        text = None
        for out in list((hist.get("outputs") or {}).values()) + list(w.get("ws_outputs", {}).values()):
            t = out.get("text")
            if t:
                text = t[0] if isinstance(t, list) else t
        text = (text or "").strip().strip('"').strip()
        if not text:
            raise RuntimeError("프롬프트 도우미가 빈 결과를 돌려줬습니다. 원문으로 다시 시도하세요.")
        q["assisted_prompt"] = text
        job["assist"] = {"mode": q["prompt_assist"], "label": label, "original": q["prompt"], "result": text,
                         "sec": round(time.time() - t0, 2),
                         "llm": "qwen3vl_4b_fp8_scaled.safetensors (ComfyUI TextGenerate, 로컬)"}

    def _run(self, job):
        q = job["params"]
        self._wait_engine(job)
        fam = q["family"]
        desc = f"{workflows.CONFIG['families'][fam]['label']} / {q['variant']}"
        switch = None
        if self.loaded_family and self.loaded_family != fam:
            job["message"] = f"이전 모델({self.loaded_family}) 메모리 해제 중"
            t0 = time.time()
            before = winutil.NVML.memory().get("vram_used")
            self.comfy.free(True, True)
            time.sleep(2)
            after = winutil.NVML.memory().get("vram_used")
            switch = {"from": self.loaded_family, "to": fam, "vram_before": before, "vram_after": after,
                      "sec": round(time.time() - t0, 1)}
        if q.get("detail_src"):
            return self._run_detail_src(job, q, switch, desc)
        ref_files = self._prepare_refs(q)
        if q.get("prompt_assist", "none") != "none":
            self._run_assist(job, q)
            if job.get("cancel_requested"):
                job["status"] = "cancelled"
                job["message"] = "취소됨"
                return
        graph, eff = workflows.build(q, ref_files)
        # 저장 파일 이름에 작업 id 를 넣는다. 설정이 완전히 같은 재생성이면 ComfyUI 가 모든 노드를 캐시로 건너뛰고
        # 이전 결과 파일 이름을 돌려주는데, 그 파일은 이미 출력 폴더로 옮겨 없어서 실패했다(2026-11-10).
        # 저장 노드 입력이 달라지면 저장만 다시 실행되어(앞 단계는 캐시 그대로) 새 파일이 생긴다.
        for node in graph.values():
            if node.get("class_type") == "SaveImage":
                node["inputs"]["filename_prefix"] = f"{node['inputs'].get('filename_prefix', 'lis')}_{job['id']}"
        job["effective"] = eff
        job["graph"] = graph
        first_run = fam + ":" + q["variant"] not in self.first_run_done
        sampler = MemSampler(lambda: self.comfy.pid)
        sampler.start()
        t_submit = time.time()
        log_pos = self._log_pos()
        code, resp = self.comfy.queue_prompt(graph)
        if code != 200 or "prompt_id" not in resp:
            mem = sampler.stop()
            ne = resp.get("node_errors") or {}
            detail = json.dumps(resp.get("error") or resp, ensure_ascii=False)[:1500]
            details = []
            for nid, e in ne.items():
                for err in e.get("errors", []):
                    details.append(f"{e.get('class_type')}: {err.get('message')} {err.get('details', '')}")
            raise RuntimeError("워크플로 검증 실패: " + ("; ".join(details) or detail))
        pid = resp["prompt_id"]
        job["prompt_id"] = pid
        w = {"done": threading.Event(), "node_times": [], "progress": [], "cached": [], "error": None,
             "interrupted": False, "success": False, "current_node": None, "ws_outputs": {}}
        self._wait[pid] = w
        self.loaded_family = fam
        self.loaded_desc = desc + " (적재 중)"
        job["message"] = "생성 중"
        while not w["done"].wait(0.5):
            cn = w.get("current_node")
            ct = graph.get(cn, {}).get("class_type") if cn else None
            if w["progress"]:
                v, mx, _, _ = w["progress"][-1]
                job["progress"] = {"value": v, "max": mx}
            if ct in LOADER_NODES:
                job["message"] = "모델 파일 읽는 중"
            elif ct and any(h in ct for h in ENCODE_HINT):
                job["message"] = "프롬프트 인코딩(텍스트 인코더 적재 포함)"
            elif ct and ct.startswith("KSampler") or ct == "SamplerCustomAdvanced":
                job["message"] = (f"샘플링 {job['progress']['value']}/{job['progress']['max']}"
                                  if job.get("progress") else "확산 모델을 GPU 에 적재하는 중")
            elif ct and "VAEDecode" in ct:
                job["message"] = "VAE 디코딩"
            elif ct and "VAEEncode" in ct:
                job["message"] = "입력 이미지 인코딩"
            if not self.comfy.alive() and not w["done"].is_set():
                w["error"] = {"exception_message": "내부 엔진 프로세스가 종료되었습니다",
                              "exception_type": "EngineExit"}
                break
        t_done = time.time()
        mem = sampler.stop()
        self._wait.pop(pid, None)
        if q.get("loras"):
            self._check_lora_log(job, log_pos)
        timing = self._timing(graph, w, t_submit, t_done)
        job["timing"] = timing
        job["memory"] = mem
        job["first_run"] = first_run
        job["model_switch"] = switch
        if w.get("interrupted") or job.get("cancel_requested"):
            job["status"] = "cancelled"
            job["message"] = "취소됨"
            return
        if w.get("error"):
            e = w["error"]
            job["status"] = "failed"
            job["error_raw"] = f"{e.get('exception_type', '')}: {e.get('exception_message', '')}".strip()
            job["error_node"] = e.get("node_type")
            job["error_ko"] = ko_error(e.get("exception_message", ""), e.get("exception_type", ""),
                                       e.get("node_type", ""))
            job["traceback"] = "".join(e.get("traceback") or [])[-4000:]
            job["message"] = job["error_ko"]
            if e.get("exception_type") == "EngineExit":
                self.loaded_family = None
                self.loaded_desc = None
            return
        hist = self.comfy.history(pid).get(pid, {})
        outs = hist.get("outputs") or {}
        if not outs:
            # 캐시를 끈 실행 프로필(--cache-none)에서는 기록(history)에 결과가 남지 않아 실시간 이벤트로 받은 결과를 쓴다
            outs = w.get("ws_outputs") or {}
        images = []
        for nid, out in outs.items():
            for im in out.get("images", []):
                if im.get("type", "output") == "output":
                    images.append(im)
        if not images:
            raise RuntimeError("결과 이미지가 만들어지지 않았습니다")
        det = q.get("detailer")
        if det and q["mode"] not in ("inpaint", "edit"):
            # 얼굴·손 후보정: 생성한 그림을 저장하기 전에 고친다. 실패하면 고치기 전 그림을 그대로 저장한다
            infos = []
            try:
                for k, im in enumerate(images):
                    src = COMFY_OUTPUT / (im.get("subfolder") or "") / im["filename"]
                    infos.append(self._detail_one(job, q, det, src, f"det_{job['id']}_{k}"))
            except _Cancelled:
                # 생성은 끝났으니 그림을 잃지 않게 저장한다(후보정한 앞 장은 고친 채, 나머지는 고치기 전 그대로)
                infos += [{"error": "취소해서 후보정하지 않음", "cancelled": True}] * (len(images) - len(infos))
                job["detail_cancelled"] = True
            job["detailer"] = infos
            if job.get("effective") is not None:
                import detailer
                job["effective"]["detailer"] = {"opts": det, "summary": [detailer.summary(x) for x in infos]}
        self.first_run_done.add(fam + ":" + q["variant"])
        self.loaded_desc = desc + " (GPU/RAM 캐시)"
        job["outputs"] = self._store_outputs(job, images)
        if job.get("detailer"):
            if job.get("detail_cancelled"):
                job["detail_note"] = "후보정 취소됨 — 고치기 전 그림을 저장함"
            elif any(x.get("error") for x in job["detailer"]):
                job["detail_note"] = "후보정 실패 — 고치기 전 그림을 저장함"
        job["status"] = "done"
        bad = [o for o in job["outputs"] if not o["check"]["ok"]]
        job["message"] = "완료" if not bad else "완료(결과 이미지 이상 의심: " + ", ".join(bad[0]["check"]["flags"]) + ")"
        if job.get("detail_note"):
            job["message"] += f" ({job['detail_note']})"

    # ------------------------------------------------------------ 얼굴·손 후보정
    def _redraw(self, job, q2, label):
        """후보정 한 자리: 잘라 낸 그림을 엔진에서 다시 그리고(인페인트 그래프) 결과 파일 경로를 돌려준다."""
        if job.get("cancel_requested"):
            raise _Cancelled()
        graph, _ = workflows.build(q2, q2["refs"])
        for node in graph.values():
            if node.get("class_type") == "SaveImage":   # 같은 그래프가 캐시로 옛 파일 이름을 돌려주지 않게 매번 다르게
                node["inputs"]["filename_prefix"] = f"lis_detail_{job['id']}_{uuid.uuid4().hex[:6]}"
        code, resp = self.comfy.queue_prompt(graph)
        if code != 200 or "prompt_id" not in resp:
            raise RuntimeError("후보정 워크플로 검증 실패: " + json.dumps(resp.get("error") or resp, ensure_ascii=False)[:600])
        pid = resp["prompt_id"]
        w = {"done": threading.Event(), "node_times": [], "progress": [], "cached": [], "error": None,
             "interrupted": False, "success": False, "current_node": None, "ws_outputs": {}}
        self._wait[pid] = w
        with self.lock:
            job["prompt_id"] = pid
            cancel = job.get("cancel_requested")
        if cancel:   # 넣는 사이에 취소를 눌렀다(취소는 옛 prompt_id 로 갔다)
            try:
                self.comfy.delete_from_queue(pid)
                self.comfy.interrupt(pid)
            except Exception:  # noqa: BLE001
                pass
        try:
            while not w["done"].wait(0.5):
                if w["progress"]:
                    v, mx, _, _ = w["progress"][-1]
                    job["progress"] = {"value": v, "max": mx}
                    job["message"] = f"{label} {v}/{mx}"
                if not self.comfy.alive() and not w["done"].is_set():
                    w["error"] = {"exception_message": "내부 엔진 프로세스가 종료되었습니다", "exception_type": "EngineExit"}
                    break
        finally:
            self._wait.pop(pid, None)
        if w.get("interrupted") or job.get("cancel_requested"):
            raise _Cancelled()
        if w.get("error"):
            e = w["error"]
            raw = (e.get("exception_message") or "").strip()
            ko = ko_error(raw, e.get("exception_type", ""), e.get("node_type", ""))
            raise RuntimeError(ko + (f" (원문: {raw[:200]})" if raw and raw not in ko else ""))
        outs = (self.comfy.history(pid).get(pid, {}) or {}).get("outputs") or w.get("ws_outputs") or {}
        for out in outs.values():
            for im in out.get("images", []):
                if im.get("type", "output") == "output":
                    return COMFY_OUTPUT / (im.get("subfolder") or "") / im["filename"]
        raise RuntimeError("후보정 결과 이미지가 만들어지지 않았습니다")

    def _detail_one(self, job, q, det, src, tag):
        """그림 한 장 후보정. 취소는 _Cancelled 로 올리고, 그 밖의 실패는 기록에 남기고 고치기 전 그림을 둔다."""
        import detailer
        lab = {"t": "후보정"}

        def progress(i, n, kind):
            lab["t"] = f"후보정({kind}) {i + 1}/{n}"
            job["message"] = lab["t"]
            job["progress"] = None

        job["message"] = "후보정: 얼굴·손 찾는 중"
        try:
            return detailer.process(src, q, det, lambda q2, c, m: self._redraw(job, q2, lab["t"]), progress, tag)
        except _Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, (RuntimeError, ValueError)) else f"{type(e).__name__}: {e}"
            return {"error": msg[:400]}

    def _run_detail_src(self, job, q, switch, desc):
        """선별 갤러리의 '얼굴·손 보정': 이미 만든 그림을 고쳐 '원본이름_보정.png' 사본으로 저장한다(원본은 그대로)."""
        import detailer
        fam = q["family"]
        job["model_switch"] = switch
        srcf = Path(q.get("detail_src_file") or "")
        try:
            srcf.resolve().relative_to(OUTPUT_DIR.resolve())
        except Exception:  # noqa: BLE001
            raise workflows.ParamError("출력 폴더 안의 그림만 보정할 수 있습니다")
        if not srcf.is_file():
            raise workflows.ParamError("원본 그림 파일이 없습니다(옮겼거나 지웠을 수 있습니다)")
        rel = q["detail_src"]
        src_h = next((h for h in reversed(self.history) if h.get("status") == "done"
                      and any(o.get("rel") == rel for o in h.get("outputs") or [])), None)
        job["effective"] = dict((src_h or {}).get("effective") or {}, detail_of=rel)
        COMFY_OUTPUT.mkdir(parents=True, exist_ok=True)
        tmp = COMFY_OUTPUT / f"lis_detailsrc_{job['id']}.png"
        shutil.copy2(srcf, tmp)
        self.loaded_family = fam
        self.loaded_desc = desc + " (적재 중)"
        try:
            info = self._detail_one(job, q, q["detailer"], tmp, f"dsrc_{job['id']}")
        except _Cancelled:
            tmp.unlink(missing_ok=True)
            job["status"] = "cancelled"
            job["message"] = "취소됨"
            return
        self.loaded_desc = desc + " (GPU/RAM 캐시)"
        job["detailer"] = [info]
        job["effective"]["detailer"] = {"opts": q["detailer"], "summary": [detailer.summary(info)]}
        if info.get("error") or not info.get("done"):
            tmp.unlink(missing_ok=True)
            job["outputs"] = []
            if info.get("error"):
                raise RuntimeError(info["error"])
            job["status"] = "done"
            job["message"] = "고칠 얼굴·손을 찾지 못해 사본을 만들지 않았습니다"
            return
        base = srcf.stem + "_보정"
        dst, n = srcf.with_name(base + ".png"), 2
        while dst.exists() or dst.with_suffix(".json").exists():
            dst, n = srcf.with_name(f"{base}_{n}.png"), n + 1
        shutil.move(str(tmp), str(dst))
        new_rel = str(dst.relative_to(OUTPUT_DIR)).replace("\\", "/")
        try:
            meta = json.loads(srcf.with_suffix(".json").read_text(encoding="utf-8")) if srcf.with_suffix(".json").exists() else {}
        except Exception:  # noqa: BLE001
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta.update({"detail_of": rel, "detailer": info, "detail_job": job["id"],
                     "detail_created": datetime.datetime.now().isoformat(timespec="seconds")})
        dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        rec = {"file": str(dst), "rel": new_rel, "check": image_check(dst), "detail_of": rel, "detailer": info,
               "png": {"png_level": PNG_LEVEL, "deferred": True}}
        job["outputs"] = [rec]
        self._png_q.put(dst)
        job["status"] = "done"
        job["message"] = "완료 — " + detailer.summary(info)
        if q.get("detail_move"):
            try:
                import library
                st = (library.cur_view()["items"].get(rel) or {}).get("status", "none")
                if st != "none":
                    library.curate([new_rel], st)
                    library.curate([rel], "reject")
            except Exception as e:  # noqa: BLE001
                job["message"] += f" (선별 상태를 옮기지 못함: {type(e).__name__})"

    def _timing(self, graph, w, t_submit, t_done):
        nt = w["node_times"]
        per = {}
        for i, (nid, ts) in enumerate(nt):
            end = nt[i + 1][1] if i + 1 < len(nt) else t_done
            ct = graph.get(nid, {}).get("class_type", nid)
            per[f"{nid}:{ct}"] = round(end - ts, 3)
        load = sum(v for k, v in per.items() if k.split(":", 1)[1] in LOADER_NODES)
        enc = sum(v for k, v in per.items() if any(h in k for h in ENCODE_HINT))
        prog = [p for p in w["progress"]]
        sampling = None
        gpu_load = None
        sampler_total = sum(v for k, v in per.items() if "KSampler" in k or "SamplerCustom" in k)
        if prog:
            first = prog[0][2]
            last = prog[-1][2]
            n = len(prog)
            sampler_start = None
            for nid, ts in nt:
                ct = graph.get(nid, {}).get("class_type", "")
                if "KSampler" in ct or "SamplerCustom" in ct:
                    sampler_start = ts
            if sampler_start:
                per_step = (last - first) / (n - 1) if n > 1 else None
                sampling = round(last - sampler_start, 2)
                if per_step:
                    gpu_load = round(max(0.0, (first - sampler_start) - per_step), 2)
            steps_per_sec = round((n - 1) / (last - first), 3) if n > 1 and last > first else None
        else:
            steps_per_sec = None
        return {"total_sec": round(t_done - t_submit, 2), "per_node_sec": per,
                "loader_nodes_sec": round(load, 2), "text_encode_sec": round(enc, 2),
                "sampler_node_sec": round(sampler_total, 2), "sampling_sec_est": sampling,
                "diffusion_to_gpu_sec_est": gpu_load, "steps_per_sec": steps_per_sec,
                "cached_nodes": w.get("cached")}

    def _store_outputs(self, job, images):
        from lis_paths import COMFY_OUTPUT
        q = job["params"]
        day = datetime.datetime.now().strftime("%Y-%m-%d")
        outdir = OUTPUT_DIR / day
        outdir.mkdir(parents=True, exist_ok=True)
        res = []
        for i, im in enumerate(images):
            src = COMFY_OUTPUT / (im.get("subfolder") or "") / im["filename"]
            if not src.exists():
                raise RuntimeError(f"엔진 결과 파일이 없습니다: {src}")
            stamp = datetime.datetime.now().strftime("%H%M%S")
            name = f"{stamp}_{q['family']}_{q['variant']}_{q['mode']}_{q['seed']}" + (f"_{i}" if i else "")
            dst = outdir / f"{name}.png"
            n = 1
            while dst.exists():
                dst = outdir / f"{name}_{n}.png"
                n += 1
            shutil.move(str(src), str(dst))
            inpaint_info = None
            if q.get("mode") == "inpaint":
                try:
                    inpaint_info = composite_inpaint(dst, UPLOADS_DIR / Path(q["refs"][0]).name, UPLOADS_DIR / Path(q["mask"]).name)
                except Exception as e:
                    inpaint_info = {"error": f"원본 합성 실패(결과는 그대로 저장): {e}"}
            try:
                alpha_info = flatten_opaque_alpha(dst, level=PNG_QUICK)
            except Exception as e:  # 후처리 실패는 결과 저장을 막지 않는다
                alpha_info = {"error": str(e)}
            # 최대 압축(장당 약 0.6초)은 뒤에서 한다. 그동안 GPU 가 쉬지 않게 다음 장을 바로 시작한다(2026-12-07 실측)
            png_info = {"png_level": PNG_LEVEL, "deferred": True}
            rec = {"file": str(dst), "rel": str(dst.relative_to(OUTPUT_DIR)).replace("\\", "/"),
                   "check": image_check(dst)}
            if alpha_info:
                rec["alpha"] = alpha_info
            if inpaint_info:
                rec["inpaint"] = inpaint_info
            if png_info:
                rec["png"] = png_info
            dinfo = (job.get("detailer") or [None] * (i + 1))[i] if i < len(job.get("detailer") or []) else None
            if dinfo:
                rec["detailer"] = dinfo
            exp = job["params"].get("export")
            if exp and exp.get("w") and exp.get("h"):
                edst = dst.with_name(dst.stem + f"_export_{exp['w']}x{exp['h']}.png")
                rec["export"] = export_resize(dst, edst, int(exp["w"]), int(exp["h"]))
                rec["export"]["file"] = str(edst)
                rec["export"]["rel"] = str(edst.relative_to(OUTPUT_DIR)).replace("\\", "/")
            meta = {"job_id": job["id"], "created": datetime.datetime.now().isoformat(timespec="seconds"),
                    "effective": job.get("effective"), "request": _strip(job["params"]),
                    "generated_size": [rec["check"].get("width"), rec["check"].get("height")],
                    "export": rec.get("export"), "timing": job.get("timing"),
                    "memory": job.get("memory"), "first_run": job.get("first_run"),
                    "assist": job.get("assist"), "model_switch": job.get("model_switch"),
                    "engine_profile": self.comfy.profile, "image_check": rec["check"],
                    "detailer": rec.get("detailer"), "workflow_api": job.get("graph")}
            dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            res.append(rec)
            self._png_q.put(dst)
        return res

    def _record(self, job):
        rec = {"id": job["id"], "status": job["status"], "created": job["created"],
               "finished": job.get("finished"), "params": _strip(job["params"]),
               "effective": job.get("effective"), "outputs": job.get("outputs"),
               "timing": job.get("timing"), "memory": job.get("memory"), "first_run": job.get("first_run"),
               "model_switch": job.get("model_switch"), "error_ko": job.get("error_ko"),
               "error_raw": job.get("error_raw"), "error_node": job.get("error_node"),
               "assist": job.get("assist"), "engine_profile": self.comfy.profile}
        self._append_history(rec)


def _strip(q):
    return {k: v for k, v in q.items() if k not in ("graph",)}


def _job_public(j, full=False):
    if not j:
        return None
    keys = ["id", "status", "message", "progress", "created", "started", "finished", "outputs",
            "error_ko", "error_raw", "error_node", "effective", "timing", "memory", "first_run",
            "model_switch", "assist", "priority"]
    out = {k: j.get(k) for k in keys}
    out["params"] = _strip(j["params"])
    if full:
        out["traceback"] = j.get("traceback")
    return out
