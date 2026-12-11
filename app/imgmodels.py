# -*- coding: utf-8 -*-
"""이미지 모델 받기·지우기 — ☰ → '이미지 모델 받기·지우기' 창에서 고른 것만 받고, 안 쓰는 것은 지운다.

- 목록: setup/models_manifest.json (설치 스크립트와 같이 쓴다). 적힌 revision 으로 고정해 받고, 받은 뒤 sha256 을 확인한다.
- 단위: (모델, 변형). 변형의 확산 모델 파일 + 그 모델의 공통 파일(텍스트 인코더·VAE 등) 가운데 없는 것만 받는다.
- 저장: models/<종류>/<파일>. 받는 중에는 <파일>.part 에 이어 쓴다(취소해도 남겨 두어 다음에 이어받는다).
- 지우기: Windows 휴지통으로 보낸다(되살릴 수 있음). 그 모델의 마지막 변형을 지우면 공통 파일도 같이 보내되,
  받아 둔 다른 모델이 같이 쓰는 파일(예: Anima·Krea 2 의 VAE)은 남긴다.
- 대기열에 그 모델을 쓰는 생성 작업이 있으면 지우지 않는다.
- 연결하는 곳은 huggingface.co(와 그 파일 서버)뿐이고, 토큰은 보내지 않는다(공개 저장소만 쓴다).
"""
import json
import os
import shutil
import threading
import time

import llm
import workflows
from lis_paths import MODELS_DIR, ROOT

MANIFEST = ROOT / "setup" / "models_manifest.json"
EXTRA_LABEL = {"bgremove": "누끼(배경 제거)", "censor": "자동 검열(가릴 자리 찾기)", "detailer": "얼굴·손 보정(자리 찾기)"}
EXTRA_SUB = {"bgremove": "선별 갤러리의 누끼 따기(B 키)에 쓰는 BiRefNet",
             "censor": "선별 갤러리의 자동 검열에 쓰는 검출 모델(성기·유두 위치, CPU 로 돎)",
             "detailer": "얼굴·손 후보정(ADetailer 방식)에 쓰는 검출 모델 2개(얼굴·손 위치, CPU 로 돎)"}


class ImageModels:
    _fetch = llm.LLMDownloads._fetch   # 이어받기·크기 확인·sha256 확인(self.cancel_flag 와 self._set 만 쓴다)

    def __init__(self, jobs=None, comfy=None, nukki=None, censor=None):
        self.jm, self.comfy, self.nukki, self.censor = jobs, comfy, nukki, censor
        self.lock = threading.Lock()
        self.queue = []          # [{"family", "variant"}]
        self.cur = None
        self.results = {}        # "family/variant" → {"state": done|error|cancelled, "error", "at"}
        self.cancel_flag = threading.Event()
        self.running = False
        self.op_lock = threading.Lock()   # 받기 시작과 지우기가 겹치지 않게(지우는 동안 시작한 받기는 잠깐 기다린다)
        self.error = None
        self.files = []
        self.order = []
        try:
            self._load()
        except Exception as e:  # noqa: BLE001 — 목록이 어떻게 깨졌든 앱은 켜져야 한다
            self.files = []
            self.order = []
            self.error = f"모델 목록(setup\\models_manifest.json)을 읽지 못했습니다: {e}"

    # ------------------------------------------------------------ 목록
    def _load(self):
        with open(MANIFEST, encoding="utf-8") as f:
            man = json.load(f)
        fams = workflows.CONFIG["families"]
        seen = {}
        for it in man["files"]:
            name = it.get("dest_name") or it["path"].rsplit("/", 1)[-1]
            key = f"{it['dest_dir']}/{name}"
            fam = it["model"]
            var = it.get("variant") or ""
            if var and (fam not in fams or var not in fams[fam]["variants"]):
                continue         # 설정(models_config.json)에 없는 변형: 앱이 쓸 수 없으니 받지도 않는다
            if key in seen:      # 여러 모델이 같이 쓰는 파일(같은 자리·같은 이름)
                if fam not in seen[key]["models"]:
                    seen[key]["models"].append(fam)
                continue
            rec = {"key": key, "name": name, "dir": it["dest_dir"], "dest": MODELS_DIR / it["dest_dir"] / name,
                   "models": [fam], "variant": var, "repo": it["repo"], "path": it["path"],
                   "revision": it.get("revision") or "", "size": int(it.get("size") or 0),
                   "sha": (it.get("expected_sha256") or "").lower(), "role": it.get("role") or ""}
            seen[key] = rec
            self.files.append(rec)
        self.order = [k for k in fams] + [m for m in dict.fromkeys(i["model"] for i in man["files"]) if m not in fams]

    def _variants(self, fam):
        f = workflows.CONFIG["families"].get(fam)
        return list(f["variants"]) if f else [""]

    def _shared(self, fam):
        if fam in workflows.CONFIG["families"]:
            return [f for f in self.files if fam in f["models"] and not f["variant"]]
        return [f for f in self.files if fam in f["models"]][1:]   # 변형 없는 묶음: 첫 파일이 본체, 나머지는 딸린 파일

    def _unet(self, fam, var):
        if fam not in workflows.CONFIG["families"]:   # 변형이 없는 묶음(누끼)은 그 파일 하나가 본체
            return next((f for f in self.files if fam in f["models"]), None)
        return next((f for f in self.files if f["models"][0] == fam and f["variant"] == var), None)

    def _check(self, fam, var):
        if fam not in self.order:
            raise LookupError(f"목록에 없는 모델입니다: {fam}")
        if var not in self._variants(fam):
            raise LookupError(f"{self._label(fam)} 에 없는 변형입니다: {var or '(없음)'}")
        u = self._unet(fam, var)
        if not u:
            raise LookupError(f"모델 목록에 {self._label(fam)} {var} 파일이 없습니다(setup\\models_manifest.json)")
        return u

    def _files_for(self, fam, var):
        return self._shared(fam) + [self._check(fam, var)]

    @staticmethod
    def _label(fam, var=None):
        f = workflows.CONFIG["families"].get(fam)
        if not f:
            return EXTRA_LABEL.get(fam, fam)
        if var:
            return f"{f['label']} {f['variants'][var]['label'].split(' — ')[0]}"
        return f["label"]

    @staticmethod
    def _has(f):
        try:
            return f["dest"].is_file()
        except OSError:
            return False

    @staticmethod
    def _part(f):
        try:
            p = f["dest"].with_name(f["name"] + ".part")
            return p.stat().st_size if p.is_file() else 0
        except OSError:
            return 0

    def _fam_installed(self, fam, skip=None):
        """이 모델에 받아 둔 변형이 하나라도 있는지(skip 에 든 변형은 빼고 센다)."""
        for v in self._variants(fam):
            if skip is not None and v in skip:
                continue
            u = self._unet(fam, v)
            if u and self._has(u):
                return True
        return False

    def _wanted(self, fam):
        """받는 중(멈추는 중 포함)이거나 받으려고 기다리는 변형이 있는지(잠금 안에서 부른다)."""
        if self.cur and self.cur["family"] == fam:
            return True
        return any(k["family"] == fam for k in self.queue)

    def _job_counts(self):
        """대기 중·생성 중인 작업이 쓰는 모델: {(family, variant): 개수}."""
        out = {}
        jm = self.jm
        if not jm:
            return out
        with jm.lock:
            ids = list(jm.queue) + ([jm.current] if jm.current else [])
            for j in ids:
                p = (jm.jobs.get(j) or {}).get("params") or {}
                k = (p.get("family"), p.get("variant"))
                out[k] = out.get(k, 0) + 1
        return out

    def _assist_jobs(self):
        """프롬프트 도우미(번역·보강)를 켠 대기·생성 중 작업 수 — 이 작업들은 Krea 2 텍스트 인코더를 쓴다."""
        jm, n = self.jm, 0
        if not jm:
            return 0
        with jm.lock:
            for j in list(jm.queue) + ([jm.current] if jm.current else []):
                p = (jm.jobs.get(j) or {}).get("params") or {}
                if (p.get("prompt_assist") or "none") != "none":
                    n += 1
        return n

    # ------------------------------------------------------------ 상태
    def model_files(self):
        """/api/config 의 model_files 와 같은 꼴: {family: {"종류/파일": 있음}}."""
        out = {}
        for fam in workflows.CONFIG["families"]:
            out[fam] = {f["key"]: self._has(f) for f in self.files if fam in f["models"]}
        return out

    def missing(self, fam, var):
        """생성에 꼭 필요한데(확산 모델·텍스트 인코더·VAE) 없는 파일 이름들. 참조용 LoRA 같은 덤은 따지지 않는다."""
        f = workflows.CONFIG["families"].get(fam) or {}
        v = (f.get("variants") or {}).get(var)
        if not v:
            return []
        need = [("diffusion_models", v["unet"]), ("text_encoders", f["text_encoder"]), ("vae", f["vae"])]
        return [f"{d}/{n}" for d, n in need if not (MODELS_DIR / d / n).is_file()]

    def _file_pub(self, f, fam):
        d = {"key": f["key"], "name": f["name"], "dir": f["dir"], "size": f["size"], "role": f["role"],
             "installed": self._has(f), "part": self._part(f)}
        others = [self._label(m) for m in f["models"] if m != fam]
        if others:
            d["also"] = others
        return d

    def status(self):
        fams = workflows.CONFIG["families"]
        counts = self._job_counts()
        loaded = getattr(self.jm, "loaded_family", None)
        packs = []
        for fam in getattr(self, "order", []):
            cf = fams.get(fam)
            shared = [self._file_pub(f, fam) for f in self._shared(fam)]
            sh_ok = all(s["installed"] for s in shared)
            sh_need = sum(max(0, s["size"] - s["part"]) for s in shared if not s["installed"])
            vs = []
            for v in self._variants(fam):
                u = self._unet(fam, v)
                if not u:
                    continue
                fp = self._file_pub(u, fam)
                vs.append({"id": v, "label": cf["variants"][v]["label"] if cf else EXTRA_LABEL.get(fam, fam),
                           "file": fp, "installed": fp["installed"], "ready": fp["installed"] and sh_ok,
                           "need": (0 if fp["installed"] else max(0, fp["size"] - fp["part"])) + sh_need,
                           "jobs": sum(n for (a, b), n in counts.items() if a == fam and (b == v or not cf))})
            used, got = 0, any(v["installed"] for v in vs)
            for f in self.files:   # 받은 변형이 없으면 다른 모델 몫으로 받아 둔 공통 파일은 세지 않는다
                if fam in f["models"] and self._has(f) and (got or f["variant"] or not cf):
                    try:
                        used += f["dest"].stat().st_size
                    except OSError:
                        pass
            try:
                gone, _k = self.plan_remove(fam, None if cf else "")
                removable = any(self._has(f) or self._part(f) for f in gone)
            except LookupError:
                removable = False
            packs.append({"id": fam, "label": self._label(fam),
                          "subtitle": (cf or {}).get("subtitle") or EXTRA_SUB.get(fam, ""),
                          "extra": cf is None, "shared": shared, "variants": vs, "bytes": used, "removable": removable,
                          "total": sum(f["size"] for f in self.files if fam in f["models"]),
                          "loaded": bool(cf) and loaded == fam})
        with self.lock:
            cur = dict(self.cur) if self.cur else None
            if cur and self.cancel_flag.is_set():
                cur["stopping"] = True
            queue, results = [dict(k) for k in self.queue], dict(self.results)
        try:
            free = shutil.disk_usage(MODELS_DIR if MODELS_DIR.exists() else ROOT).free
        except OSError:
            free = None
        return {"dir": str(MODELS_DIR), "packs": packs, "current": cur, "queue": queue, "results": results,
                "free": free, "error": self.error, "model_files": self.model_files()}

    # ------------------------------------------------------------ 받기·취소
    def start(self, items):
        if self.error:
            raise RuntimeError(self.error)
        with self.op_lock:
            return self._start(items)

    def _start(self, items):
        if not isinstance(items, list) or not items:
            raise LookupError("받을 모델 목록이 비었거나 형식이 틀렸습니다")
        keys, pre = [], []
        for it in items:
            if not isinstance(it, dict):
                raise LookupError("받을 모델 목록 형식이 틀렸습니다")
            fam, var = str(it.get("family") or ""), str(it.get("variant") or "")
            if fam in self.order and fam not in workflows.CONFIG["families"]:
                var = ""
            for f in self._files_for(fam, var):   # 목록에 없으면 LookupError
                if not self._has(f) and not f["size"]:
                    raise RuntimeError(f"모델 목록에 {f['name']} 의 크기 정보가 없어 앱에서 받을 수 없습니다. 설치.bat 로 받으세요")
            key = {"family": fam, "variant": var}
            if fam == "bgremove" and self.nukki and self.nukki.status()["download"].get("state") == "downloading":
                pre.append({**key, "why": "누끼 창에서 이미 받는 중"})
                continue
            if key not in keys:
                keys.append(key)
        added, skipped = [], pre
        with self.lock:
            for key in keys:
                fam, var = key["family"], key["variant"]
                have = all(self._has(f) for f in self._files_for(fam, var))
                running = self.cur and self.cur["family"] == fam and self.cur["variant"] == var
                if have:
                    skipped.append({**key, "why": "이미 받음"})
                elif key in self.queue or (running and not self.cancel_flag.is_set()):
                    skipped.append({**key, "why": "이미 대기 중"})
                else:   # 취소하는 중인 것을 다시 누르면 멈춘 뒤 이어받도록 대기열 맨 뒤에 넣는다
                    self.queue.append(key)
                    self.results.pop(f"{fam}/{var}", None)
                    added.append(key)
            if added and not self.running:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()
        return {"ok": True, "added": added, "skipped": skipped}

    def busy_with(self, fam):
        with self.lock:
            return bool(self.cur and self.cur["family"] == fam) or any(k["family"] == fam for k in self.queue)

    def cancel(self, fam=None, var=None):
        """fam 이 없으면 전부 취소. 받던 파일의 .part 는 남겨 다음에 이어받는다."""
        with self.lock:
            if fam is None:
                n = len(self.queue)
                self.queue.clear()
                if self.cur:
                    self.cancel_flag.set()
                return {"ok": True, "removed": n, "stopping": bool(self.cur)}
            hit = lambda k: k["family"] == fam and (var is None or k["variant"] == var)  # noqa: E731
            before = len(self.queue)
            self.queue = [k for k in self.queue if not hit(k)]
            stopping = bool(self.cur and hit(self.cur))
            if stopping:
                self.cancel_flag.set()
            return {"ok": True, "removed": before - len(self.queue), "stopping": stopping}

    def _run(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.cur = None
                    self.running = False   # 잠금 안에서 내려야 start() 가 새 일꾼을 빠뜨리지 않는다
                    return
                key = self.queue.pop(0)
                self.cancel_flag.clear()
                self.cur = {**key, "state": "downloading", "file": "", "step": "", "done": 0, "total": None,
                            "speed": 0, "base": 0, "all": None, "started": time.time()}
            rk = f"{key['family']}/{key['variant']}"
            try:
                self._download(key["family"], key["variant"])
                res = {"state": "done", "error": None}
            except llm.Cancelled:
                res = {"state": "cancelled", "error": None}
            except (RuntimeError, LookupError) as e:   # 우리가 만든 안내 문구
                res = {"state": "error", "error": str(e)}
            except Exception as e:  # noqa: BLE001 — 예상 못 한 오류는 종류도 같이 보여 준다
                res = {"state": "error", "error": f"{type(e).__name__}: {e}"}
            with self.lock:
                self.results[rk] = {**res, "at": time.time()}
                self.cur = None

    def _set(self, **kw):
        with self.lock:
            if self.cur:
                self.cur.update(kw)

    def _download(self, fam, var):
        todo = [f for f in self._files_for(fam, var) if not self._has(f)]
        if not todo:
            return
        need = sum(max(0, f["size"] - self._part(f)) for f in todo)
        try:
            free = shutil.disk_usage(MODELS_DIR if MODELS_DIR.exists() else ROOT).free
        except OSError:
            free = None
        if free is not None and free < need + llm.DISK_MARGIN:
            raise RuntimeError(f"디스크 여유 공간이 모자랍니다: 필요 {need / 1024 ** 3:.1f} GB + 여유 "
                               f"{llm.DISK_MARGIN / 1024 ** 3:.0f} GB, 지금 {free / 1024 ** 3:.1f} GB")
        total, base = sum(f["size"] for f in todo), 0
        for i, f in enumerate(todo):
            if self.cancel_flag.is_set():
                raise llm.Cancelled()
            self._set(state="downloading", file=f["name"], step=f"{i + 1}/{len(todo)}", done=min(self._part(f), f["size"]),
                      total=f["size"], speed=0, base=base, all=total)
            url = f"https://huggingface.co/{f['repo']}/resolve/{f['revision'] or 'main'}/{f['path']}"
            self._fetch(url, f["dest"], f["size"], f["sha"], "Hugging Face")
            base += f["size"]

    # ------------------------------------------------------------ 지우기
    def plan_remove(self, fam, var=None):
        """지울 파일과 남길 파일을 정한다. var 가 None 이면 그 모델 전부."""
        if fam not in self.order:
            raise LookupError(f"목록에 없는 모델입니다: {fam}")
        is_fam = fam in workflows.CONFIG["families"]
        if not is_fam:
            return [f for f in self.files if fam in f["models"]], []
        if var is not None:
            self._check(fam, var)
        vs = self._variants(fam) if var is None else [var]
        gone, kept = [], []
        for v in vs:
            u = self._unet(fam, v)
            if u:
                gone.append(u)
        last = var is None or any(self._has(u) for u in gone)   # 받다 만 변형만 지울 때는 공통 파일을 그대로 둔다
        if is_fam and last and not self._fam_installed(fam, skip=set(vs)):
            with self.lock:
                wanted = self._wanted(fam) and var is not None
            for f in self._shared(fam):
                users = [m for m in f["models"] if m != fam and (self._fam_installed(m) or self.busy_with(m))]
                if wanted:
                    kept.append({"key": f["key"], "why": "이 모델의 다른 변형을 받는 중"})
                elif users:
                    if self._has(f):
                        kept.append({"key": f["key"], "why": self._label(users[0]) + " 도 쓰는 파일"})
                else:
                    gone.append(f)
        return gone, kept

    def remove(self, fam, var=None, dry=False):
        """받은 파일(과 받다 만 .part)을 휴지통으로 보낸다. dry 면 지울 수 있는지와 지울 파일만 알려 준다."""
        if self.error:
            raise RuntimeError(self.error)
        if fam not in self.order:
            raise LookupError(f"목록에 없는 모델입니다: {fam}")
        if fam not in workflows.CONFIG["families"]:
            if var not in (None, ""):
                raise LookupError(f"{self._label(fam)} 에는 변형이 없습니다")
            var = ""
        elif var == "":
            var = None
        with self.op_lock:   # 지우는 동안에는 새 받기가 시작되지 않는다(시작 쪽이 잠깐 기다림)
            return self._remove(fam, var, dry)

    def _remove(self, fam, var, dry):
        hit = lambda k: k["family"] == fam and (var is None or k["variant"] == var)  # noqa: E731
        with self.lock:   # 거부할 때는 아무것도 바꾸지 않는다(받기 대기도 그대로)
            if self.cur and hit(self.cur):
                raise RuntimeError("받는 중인 모델입니다. 먼저 취소하세요")
            if any(hit(k) for k in self.queue):
                raise RuntimeError("받으려고 기다리는 중인 모델입니다. 먼저 대기에서 빼세요('빼기' 또는 '모두 멈추기')")
        gone, kept = self.plan_remove(fam, var)
        jm = self.jm
        n_jobs = sum(n for (a, b), n in self._job_counts().items()
                     if a == fam and (var is None or b == var))
        if n_jobs:
            raise RuntimeError(f"생성 대기열에 {self._label(fam, var or None)} 을(를) 쓰는 작업이 {n_jobs}개 있습니다. "
                               "끝나거나 취소한 뒤에 지우세요")
        if any(f["key"] == workflows.ASSIST_ENCODER for f in gone if self._has(f)):
            n_as = self._assist_jobs()
            if n_as:
                raise RuntimeError(f"생성 대기열에 프롬프트 도우미(번역·보강)를 켠 작업이 {n_as}개 있습니다. 도우미가 Krea 2 의 "
                                   "텍스트 인코더를 쓰므로, 끝나거나 취소한 뒤에 지우세요")
        import trainer
        if trainer.running():
            raise RuntimeError("LoRA 학습(또는 학습 도구 설치) 중에는 모델을 지울 수 없습니다")
        if fam == "bgremove" and self.nukki:
            ns = self.nukki.status()
            if ns["run"].get("busy") or ns["download"].get("state") == "downloading":
                raise RuntimeError("누끼를 따는 중이거나 누끼 모델을 받는 중입니다. 끝난 뒤에 지우세요")
        if fam == "detailer" and jm:
            with jm.lock:
                n_det = sum(1 for j in list(jm.queue) + ([jm.current] if jm.current else [])
                            if ((jm.jobs.get(j) or {}).get("params") or {}).get("detailer"))
            if n_det:
                raise RuntimeError(f"생성 대기열에 얼굴·손 후보정을 켠 작업이 {n_det}개 있습니다. 끝나거나 취소한 뒤에 지우세요")
            if not dry:
                import detailer
                detailer.unload()   # 모델 파일을 잡고 있으면 휴지통으로 못 보낸다
        if fam == "censor" and self.censor:
            if self.censor.busy():
                raise RuntimeError("자동 검열을 하는 중입니다. 끝난 뒤에 지우세요")
            if not dry:
                self.censor.unload()   # 모델 파일을 잡고 있으면 휴지통으로 못 보낸다
        paths = []
        for f in gone:
            paths += [p for p in (f["dest"], f["dest"].with_name(f["name"] + ".part")) if p.exists()]
        if dry:
            files = []
            for p in paths:
                try:
                    files.append({"key": f"{p.parent.name}/{p.name}", "size": p.stat().st_size})
                except OSError:
                    pass
            return {"ok": True, "dry": True, "files": files, "bytes": sum(x["size"] for x in files), "kept": kept}
        if not paths:
            return {"ok": True, "removed": 0, "bytes": 0, "kept": kept}
        if os.name != "nt":
            raise RuntimeError("휴지통 보내기는 Windows 에서만 됩니다. 폴더에서 직접 지우세요: " + str(MODELS_DIR))
        size = 0
        for p in paths:
            try:
                size += p.stat().st_size
            except OSError:
                pass
        idle = bool(jm) and jm.current is None
        # 자동 검열 모델은 엔진이 아니라 앱(onnxruntime)이 쓰고 파일을 잡고 있지 않다: 엔진 메모리를 내릴 이유가 없다
        if idle and self.comfy and fam not in ("censor", "detailer") and (getattr(jm, "loaded_family", None) == fam
                                                        or fam not in workflows.CONFIG["families"]):
            self._free()   # 엔진이 올려 둔 모델 파일은 잠겨 있을 수 있어 먼저 내린다
        import library  # Windows 휴지통 보내기(되살릴 수 있음)
        try:
            n = library._send_to_recycle_bin(paths)
        except OSError as e:
            if not (idle and self.comfy):
                raise RuntimeError(f"파일을 쓰는 중이라 지우지 못했습니다({e}). 생성이 끝난 뒤 다시 누르세요")
            self._free()
            time.sleep(1.5)
            try:
                n = library._send_to_recycle_bin([p for p in paths if p.exists()])
            except OSError as e2:
                raise RuntimeError(f"파일을 쓰는 중이라 지우지 못했습니다({e2}). ☰ → 모델 메모리 해제 뒤에 다시 누르세요")
        with self.lock:
            for v in (self._variants(fam) if var is None else [var]):
                self.results.pop(f"{fam}/{v}", None)
        return {"ok": True, "removed": n, "bytes": size, "kept": kept}

    def _free(self):
        try:
            self.comfy.free(True, True)
        except Exception:  # noqa: BLE001 — 엔진이 꺼져 있으면 잠긴 파일도 없다
            pass
        if self.jm:
            self.jm.loaded_family = None
            self.jm.loaded_desc = None
