# -*- coding: utf-8 -*-
"""누끼(배경 제거).

ComfyUI 에 들어 있는 배경 제거 노드(BiRefNet: LoadBackgroundRemovalModel → RemoveBackground)로 전경 마스크를 받아
원본 옆에 투명 배경 PNG('<원본 이름>_누끼.png')로 저장하고 선별 갤러리에 새 이미지로 올린다.
  - 원본 파일과 원본의 선별 상태는 건드리지 않는다. 새 이미지는 '미분류'로 들어온다.
  - 생성 대기열과 따로 돈다. 엔진 대기열에 바로 넣으므로 지금 그리는 1장이 끝나면 곧바로 처리된다.
  - 모델 파일(models/background_removal/birefnet.safetensors)은 처음 쓸 때 사용자가 확인하면 이 PC 로 받는다
    (Hugging Face Comfy-Org/BiRefNet, MIT 라이선스, 크기·sha256 확인 — 설치 프로그램과 같은 다운로드 코드).
  - 이미지는 이 PC 의 내부 엔진에서만 처리한다(외부로 보내지 않음).
"""
import json
import shutil
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

from lis_paths import COMFY_INPUT, COMFY_OUTPUT, MODELS_DIR, OUTPUT_DIR, ROOT

MODEL_DIR = MODELS_DIR / "background_removal"
MODEL_NAME = "birefnet.safetensors"
MANIFEST = ROOT / "setup" / "models_manifest.json"
CHUNK = 6          # 한 번에 엔진 대기열에 넣는 장수(생성이 너무 오래 밀리지 않게)
WAIT_SEC = 600     # 한 장 최대 대기


def build_graph(image_name, prefix):
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": MODEL_NAME}},
        "3": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "MaskToImage", "inputs": {"mask": ["3", 0]}},
        "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": prefix}},
    }


def compose_rgba(src, mask_path, dst, png_level):
    """원본 픽셀은 그대로 두고 마스크를 알파 채널로 붙인다. 원본의 PNG 정보(생성 설정)·색 프로필도 옮긴다."""
    from PIL import Image, PngImagePlugin
    with Image.open(src) as o:
        o.load()
        text = dict(getattr(o, "text", None) or {})
        icc = o.info.get("icc_profile")
        rgb = o.convert("RGB")
    with Image.open(mask_path) as m:
        m.load()
        a = m.convert("L")
    if a.size != rgb.size:
        a = a.resize(rgb.size, Image.LANCZOS)
    rgba = rgb.copy()
    rgba.putalpha(a)
    pi = PngImagePlugin.PngInfo()
    for k, v in text.items():
        pi.add_text(k, v)
    kw = {"pnginfo": pi, "compress_level": png_level}
    if icc:
        kw["icc_profile"] = icc
    rgba.save(dst, "PNG", **kw)
    hist = a.histogram()
    total = sum(hist) or 1
    return {"foreground": round(sum(hist[128:]) / total, 3)}


def unique_dst(src):
    base = src.stem + "_누끼"
    dst, n = src.with_name(base + ".png"), 2
    while dst.exists():
        dst, n = src.with_name(f"{base}_{n}.png"), n + 1
    return dst


class Nukki:
    def __init__(self, jobs, library):
        self.jm = jobs
        self.lib = library
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.queue = []
        self.run = {"total": 0, "done": 0, "failed": 0, "current": None, "errors": [], "results": [],
                    "started": None, "finished": None}
        self.dl = {"state": "idle", "error": None, "total": None, "part": 0}
        try:
            MODEL_DIR.mkdir(parents=True, exist_ok=True)  # 엔진이 시작할 때 이 폴더를 등록해 두도록
        except OSError:
            pass
        threading.Thread(target=self._worker, daemon=True).start()

    # ------------------------------------------------------------ 상태
    def model_ready(self):
        # 받는 중에는(받은 뒤 sha256 확인이 끝나기 전까지) 아직 준비 안 된 것으로 본다
        return self.dl.get("state") != "downloading" and (MODEL_DIR / MODEL_NAME).exists()

    def status(self):
        with self.lock:
            dl = dict(self.dl)
            part = MODEL_DIR / (MODEL_NAME + ".part")
            if dl["state"] == "downloading":
                try:
                    dl["part"] = part.stat().st_size if part.exists() else 0
                except OSError:
                    pass
            run = {k: (list(v) if isinstance(v, list) else v) for k, v in self.run.items()}
            run["results"] = run["results"][-50:]
            run["errors"] = run["errors"][-20:]
            run["queued"] = len(self.queue)
            run["busy"] = bool(self.queue) or self.run["current"] is not None
            return {"model_ready": self.model_ready(), "model": f"background_removal/{MODEL_NAME}",
                    "download": dl, "run": run}

    # ------------------------------------------------------------ 모델 받기 (사용자가 누른 경우에만)
    def start_download(self):
        with self.lock:
            if self.model_ready():
                return {"ok": True, "already": True}
            if self.dl["state"] == "downloading":
                return {"ok": True, "running": True}
            self.dl = {"state": "downloading", "error": None, "total": None, "part": 0}
        threading.Thread(target=self._download, daemon=True).start()
        return {"ok": True, "started": True}

    def _download(self):
        try:
            sp = str(ROOT / "setup")
            if sp not in sys.path:
                sys.path.insert(0, sp)
            import download  # setup/download.py — 이어받기, 크기·sha256 검증, lock/models.lock.json 기록
            try:
                repo = "Comfy-Org/BiRefNet"
                info = download.resolve_hf_repo(repo, None)
                meta = download.hf_file_meta(repo, info.get("sha") or "main", f"background_removal/{MODEL_NAME}", None)
                with self.lock:
                    self.dl["total"] = (meta or {}).get("size")
            except Exception:
                pass
            res = download.process_manifest(MANIFEST, ["bgremove"])
            bad = [r for r in res if r.get("status") not in ("downloaded", "already_present", "reused_copy")]
            if not res:
                raise RuntimeError("모델 목록(setup/models_manifest.json)에 누끼 모델이 없습니다")
            if bad or not (MODEL_DIR / MODEL_NAME).exists():
                raise RuntimeError("; ".join(f"{r.get('file')}: {r.get('status')} {r.get('error', '')}" for r in bad)
                                   or "파일을 받지 못했습니다")
            with self.lock:
                self.dl["state"] = "done"
        except Exception as e:
            with self.lock:
                self.dl.update({"state": "error", "error": f"{type(e).__name__}: {e}"})

    # ------------------------------------------------------------ 작업
    def submit(self, rels):
        rels = [r for r in dict.fromkeys(rels or []) if r]
        if not rels:
            raise ValueError("누끼를 딸 이미지를 고르세요")
        if not self.model_ready():
            raise LookupError("누끼 모델이 아직 없습니다")
        with self.cv:
            if not self.queue and self.run["current"] is None:
                self.run = {"total": 0, "done": 0, "failed": 0, "current": None, "errors": [], "results": [],
                            "started": time.time(), "finished": None}
            new = [r for r in rels if r not in self.queue]
            self.queue.extend(new)
            self.run["total"] += len(new)
            self.cv.notify()
        return {"ok": True, "queued": len(new), "total": self.run["total"]}

    def _worker(self):
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                chunk, self.queue = self.queue[:CHUNK], self.queue[CHUNK:]
                self.run["current"] = chunk[0]
            try:
                self._process(chunk)
            except Exception as e:  # 묶음 전체 실패
                with self.lock:
                    for r in chunk:
                        self.run["failed"] += 1
                        self.run["errors"].append({"rel": r, "error": f"{type(e).__name__}: {e}"})
                traceback.print_exc()
            finally:
                with self.lock:
                    self.run["current"] = None
                    if not self.queue:
                        self.run["finished"] = time.time()

    def _wait_engine(self):
        t0 = time.time()
        c = self.jm.comfy
        while c.state != "ready":
            if time.time() - t0 > 900:
                raise RuntimeError("내부 엔진이 준비되지 않았습니다")
            time.sleep(1)

    def _fail(self, rel, msg):
        with self.lock:
            self.run["failed"] += 1
            self.run["errors"].append({"rel": rel, "error": msg})

    def _process(self, chunk):
        self._wait_engine()
        cur = self.lib.cur_view()
        hist = self.jm.history
        pending = []
        # 1) 입력 복사 + 엔진 대기열에 한꺼번에 넣기(그리는 중인 1장 뒤에 바로 이어서 처리됨)
        for rel in chunk:
            try:
                src = OUTPUT_DIR / self.lib.resolve_rel(rel, cur)
                if not src.exists():
                    self._fail(rel, "원본 파일이 없습니다")
                    continue
                src_h = next((h for h in reversed(hist) if h.get("status") == "done"
                              and any(o.get("rel") == rel for o in h.get("outputs") or [])), None)
                uid = uuid.uuid4().hex[:10]
                in_name = f"lis_nukki_{uid}{src.suffix.lower()}"
                shutil.copy2(src, COMFY_INPUT / in_name)
                graph = build_graph(in_name, f"lis_nukki_{uid}")
                code, resp = self.jm.comfy.queue_prompt(graph)
                if code != 200 or "prompt_id" not in resp:
                    (COMFY_INPUT / in_name).unlink(missing_ok=True)
                    ne = resp.get("node_errors") or {}
                    msg = "; ".join(f"{e.get('class_type')}: {x.get('message')} {x.get('details', '')}"
                                    for e in ne.values() for x in e.get("errors", [])) \
                        or json.dumps(resp.get("error") or resp, ensure_ascii=False)[:400]
                    self._fail(rel, "엔진이 작업을 받지 않았습니다: " + msg)
                    continue
                pid = resp["prompt_id"]
                w = {"done": threading.Event(), "node_times": [], "progress": [], "cached": [], "error": None,
                     "interrupted": False, "success": False, "current_node": None, "ws_outputs": {}}
                self.jm._wait[pid] = w
                pending.append((rel, src, src_h, in_name, pid, w, time.time()))
            except Exception as e:
                self._fail(rel, f"{type(e).__name__}: {e}")
        # 2) 하나씩 결과 받아 투명 PNG 로 저장
        import jobs as jobsmod
        for rel, src, src_h, in_name, pid, w, t0 in pending:
            with self.lock:
                self.run["current"] = rel
            try:
                if not w["done"].wait(WAIT_SEC):
                    try:
                        self.jm.comfy.delete_from_queue(pid)
                    except Exception:
                        pass
                    raise RuntimeError("시간 초과")
                if w.get("error"):
                    e = w["error"]
                    raise RuntimeError(f"{e.get('node_type', '')} {e.get('exception_message', '')}".strip())
                if w.get("interrupted"):
                    raise RuntimeError("엔진에서 중단됨")
                imgs = (w.get("ws_outputs", {}).get("5") or {}).get("images") or []
                if not imgs:
                    try:
                        imgs = (((self.jm.comfy.history(pid) or {}).get(pid) or {}).get("outputs", {}).get("5") or {}).get("images") or []
                    except Exception:
                        imgs = []
                if not imgs:
                    raise RuntimeError("엔진 결과(마스크)가 없습니다")
                mpath = COMFY_OUTPUT / (imgs[0].get("subfolder") or "") / imgs[0]["filename"]
                dst = unique_dst(src)
                info = compose_rgba(src, mpath, dst, jobsmod.PNG_LEVEL)
                try:
                    mpath.unlink()
                except OSError:
                    pass
                self._record(rel, src, src_h, dst, info, round(time.time() - t0, 2))
            except Exception as e:
                self._fail(rel, f"{e}")
            finally:
                self.jm._wait.pop(pid, None)
                try:
                    (COMFY_INPUT / in_name).unlink(missing_ok=True)
                except OSError:
                    pass

    def _record(self, rel, src, src_h, dst, info, sec):
        import jobs as jobsmod
        meta_src = src.with_suffix(".json")
        try:
            meta = json.loads(meta_src.read_text(encoding="utf-8")) if meta_src.exists() else {}
        except Exception:
            meta = {}
        meta["nukki_of"] = rel
        meta["nukki"] = {"model": f"background_removal/{MODEL_NAME}", "sec": sec, **info}
        dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        new_rel = str(dst.relative_to(OUTPUT_DIR)).replace("\\", "/")
        check = jobsmod.image_check(dst)
        # 누끼는 일부러 투명하게 만든 것이라 '투명 영역 있음'은 이상으로 보지 않는다
        check["flags"] = [f for f in check.get("flags") or [] if not f.startswith("투명 영역")]
        check["ok"] = not check["flags"]
        now = time.time()
        params = dict((src_h or {}).get("params") or {})
        params["nukki_of"] = {"rel": rel, "job": (src_h or {}).get("id")}
        rec = {"id": uuid.uuid4().hex[:12], "status": "done", "created": now, "finished": now,
               "params": params, "effective": (src_h or {}).get("effective"),
               "outputs": [{"file": str(dst), "rel": new_rel, "check": check, "nukki_of": rel}],
               "nukki": True}
        with self.jm.lock:
            self.jm._append_history(rec)
        with self.lock:
            self.run["done"] += 1
            self.run["results"].append({"rel": rel, "new": new_rel, "sec": sec, **info})
