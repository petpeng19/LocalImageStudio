# -*- coding: utf-8 -*-
"""로컬 LLM(GGUF) 받기 — ☰ → '로컬 LLM 추가 다운로드' 창에서 누른 것만 받는다.

- 목록: static/llm_catalog.json (화면과 같이 쓴다). 저장소 revision 으로 고정해 받고, 받은 뒤 sha256 을 확인한다.
- 저장: models/llm/<파일 이름>. 받는 중에는 <파일>.part 에 이어 쓴다(취소해도 남겨 두어 다음에 이어받는다).
- 한 번에 하나씩 받고, 나머지는 차례를 기다린다. 대기열은 메모리에만 있다.
- 지우기는 Windows 휴지통으로 보낸다(되살릴 수 있음).
- 연결하는 곳은 huggingface.co(와 그 파일 서버)뿐이고, 토큰은 보내지 않는다(공개 저장소만 쓴다).
"""
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
from pathlib import Path

from lis_paths import MODELS_DIR, ROOT, STATIC_DIR

CATALOG_FILE = STATIC_DIR / "llm_catalog.json"
CHUNK = 4 * 1024 * 1024
MAX_ATTEMPTS = 6
DISK_MARGIN = 5 * 1024 ** 3      # 받고 나서도 이만큼은 남아 있어야 시작한다
RUNTIME_DIR = ROOT / "llm_runtime"   # llama.cpp 실행 프로그램(앱이 받아 풀어 둔다)
RUNTIME_ID = "_runtime"             # 받기 대기열에서 실행 프로그램을 가리키는 id (quant 자리에 판 이름)
MAX_UNZIP = 4 * 1024 ** 3


class Cancelled(Exception):
    pass


def _setup_mod():
    sp = str(ROOT / "setup")
    if sp not in sys.path:
        sys.path.insert(0, sp)
    import download  # setup/download.py — 리다이렉트를 따라가며 다른 호스트로 넘어갈 때 인증 헤더를 지우는 open_url
    return download


def _safe_extract(zpath, dest, cancelled=lambda: False):
    """zip 을 dest 아래로만 푼다(../ 나 절대 경로로 밖에 쓰는 항목은 거부, 지나치게 큰 압축도 거부)."""
    import zipfile
    root = dest.resolve()
    with zipfile.ZipFile(zpath) as z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_UNZIP:
            raise RuntimeError(f"{zpath.name} 을 풀면 너무 큽니다")
        for i in infos:
            if cancelled():
                raise Cancelled()
            name = i.filename.replace("\\", "/")
            target = (root / name).resolve()
            if target != root and root not in target.parents:
                raise RuntimeError(f"{zpath.name} 안에 폴더 밖으로 나가는 항목이 있어 풀지 않았습니다: {i.filename}")
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)


_GPU = {}


def gpu_info():
    """nvidia-smi 로 그래픽카드 이름·연산 능력·드라이버 판을 읽는다(한 번만). NVIDIA 가 없으면 {}."""
    if "v" in _GPU and (_GPU["v"] or time.time() - _GPU.get("t", 0) < 60):
        return _GPU["v"]
    v = {}
    try:
        import subprocess
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,compute_cap,driver_version,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, timeout=10,
                             creationflags=0x08000000 if os.name == "nt" else 0).stdout.decode("utf-8", "replace")
        name, cc, drv, mem = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        v = {"vendor": "nvidia", "name": name, "cc": float(cc), "driver": drv, "vram_mb": int(float(mem))}
    except Exception:  # noqa: BLE001 — NVIDIA 가 아니거나 nvidia-smi 가 없음
        v = {}
    _GPU["v"], _GPU["t"] = v, time.time()
    return v


def _drv(v):
    try:
        a = v.split(".")
        return float(f"{int(a[0])}.{a[1] if len(a) > 1 else 0}")
    except (ValueError, AttributeError):
        return 0.0


def auto_build(rt):
    """이 PC 에 맞는 실행 프로그램 판. RTX 50(연산 능력 12 이상)은 CUDA 13, 그 밖의 NVIDIA 는 CUDA 12, 나머지는 Vulkan."""
    b = rt.get("builds") or {}
    g = gpu_info()
    if g.get("vendor") == "nvidia":
        d = _drv(g.get("driver"))
        if g.get("cc", 0) >= 12 and "cuda13" in b and d >= b["cuda13"].get("min_driver", 0):
            return "cuda13"
        if "cuda12" in b and d >= b["cuda12"].get("min_driver", 0):
            return "cuda12"
    return "vulkan" if "vulkan" in b else "cpu"


def load_catalog():
    with open(CATALOG_FILE, encoding="utf-8") as f:
        return json.load(f)


class LLMDownloads:
    def __init__(self):
        self.lock = threading.Lock()
        self.cat = load_catalog()
        self.dir = MODELS_DIR / self.cat.get("dest_dir", "llm")
        self.queue = []          # [{"id", "quant"}]
        self.cur = None          # {"id", "quant", "state": downloading|verifying, "done", "total", "speed", "started"}
        self.results = {}        # "id/quant" → {"state": done|error|cancelled, "error", "at"}
        self.cancel_flag = threading.Event()
        self.running = False     # 일꾼 스레드가 대기열을 맡고 있는지(잠금 안에서만 바꾼다)

    # ------------------------------------------------------------ 목록·경로
    def _model(self, mid):
        for m in self.cat["models"]:
            if m["id"] == mid:
                return m
        raise LookupError(f"목록에 없는 모델입니다: {mid}")

    def _file(self, mid, quant):
        m = self._model(mid)
        f = (m.get("files") or {}).get(quant)
        if not f:
            raise LookupError(f"{m['name']} 에는 {quant} 판이 없습니다")
        return m, f, self.dir / Path(f["path"]).name

    def _installed(self, f, dest):
        try:
            return dest.exists() and dest.stat().st_size == f["size"]
        except OSError:
            return False

    # ------------------------------------------------------------ 상태
    def status(self):
        with self.lock:
            files = []
            for m in self.cat["models"]:
                for q, f in (m.get("files") or {}).items():
                    dest = self.dir / Path(f["path"]).name
                    part = dest.with_name(dest.name + ".part")
                    inst = self._installed(f, dest)
                    try:
                        ps = part.stat().st_size if part.exists() else 0
                    except OSError:
                        ps = 0
                    if inst or ps:
                        files.append({"id": m["id"], "quant": q, "installed": inst, "part": ps, "size": f["size"]})
            cur = dict(self.cur) if self.cur else None
            try:
                free = shutil.disk_usage(self.dir if self.dir.exists() else MODELS_DIR).free
            except OSError:
                free = None
            st = {"dir": str(self.dir), "files": files, "current": cur, "queue": list(self.queue),
                  "results": dict(self.results), "free": free}
        st["runtime"] = self.runtime_status()
        return st

    # ------------------------------------------------------------ 받기·취소·지우기
    def start(self, items):
        # 먼저 전부 확인하고(하나라도 틀리면 아무것도 넣지 않음) 그다음 대기열에 넣는다
        if not isinstance(items, list) or not items:
            raise LookupError("받을 모델 목록이 비었거나 형식이 틀렸습니다")
        keys = []
        for it in items:
            if not isinstance(it, dict):
                raise LookupError("받을 모델 목록 형식이 틀렸습니다")
            mid, q = str(it.get("id") or ""), str(it.get("quant") or "")
            if mid == RUNTIME_ID:
                self._build(q)
            else:
                self._file(mid, q)   # 목록에 없으면 LookupError
            keys.append({"id": mid, "quant": q})
        added, skipped = [], []
        with self.lock:
            for key in keys:
                mid, q = key["id"], key["quant"]
                if mid == RUNTIME_ID:
                    have = self.runtime_exe(q) is not None
                else:
                    _, f, dest = self._file(mid, q)
                    have = self._installed(f, dest)
                running = self.cur and self.cur["id"] == mid and self.cur["quant"] == q
                if have:
                    skipped.append({**key, "why": "이미 받음"})
                elif key in self.queue or (running and not self.cancel_flag.is_set()):
                    skipped.append({**key, "why": "이미 대기 중"})
                else:   # 취소하는 중인 것을 다시 누르면 멈춘 뒤 이어받도록 대기열 맨 뒤에 넣는다
                    self.queue.append(key)
                    self.results.pop(f"{mid}/{q}", None)
                    added.append(key)
            if added and not self.running:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()
        return {"ok": True, "added": added, "skipped": skipped}

    def cancel(self, mid=None, quant=None):
        """mid 가 없으면 전부 취소. 받던 파일의 .part 는 남겨 다음에 이어받는다."""
        with self.lock:
            if mid is None:
                n = len(self.queue)
                self.queue.clear()
                if self.cur:
                    self.cancel_flag.set()
                return {"ok": True, "removed": n, "stopping": bool(self.cur)}
            before = len(self.queue)
            self.queue = [k for k in self.queue if not (k["id"] == mid and (quant is None or k["quant"] == quant))]
            stopping = bool(self.cur and self.cur["id"] == mid and (quant is None or self.cur["quant"] == quant))
            if stopping:
                self.cancel_flag.set()
            return {"ok": True, "removed": before - len(self.queue), "stopping": stopping}

    def remove(self, mid, quant):
        """받은 파일(또는 받다 만 .part)을 휴지통으로 보낸다."""
        m, f, dest = self._file(mid, quant)
        with self.lock:
            if self.cur and self.cur["id"] == mid and self.cur["quant"] == quant:
                raise RuntimeError("받는 중인 파일입니다. 먼저 취소하세요")
            self.queue = [k for k in self.queue if not (k["id"] == mid and k["quant"] == quant)]   # 기다리던 것도 뺀다
        paths = [p for p in (dest, dest.with_name(dest.name + ".part")) if p.exists()]
        if not paths:
            return {"ok": True, "removed": 0}
        import library  # Windows 휴지통 보내기(되살릴 수 있음)
        if os.name != "nt":
            raise RuntimeError("휴지통 보내기는 Windows 에서만 됩니다. 폴더에서 직접 지우세요: " + str(self.dir))
        n = library._send_to_recycle_bin(paths)
        with self.lock:
            self.results.pop(f"{mid}/{quant}", None)
        return {"ok": True, "removed": n}

    # ------------------------------------------------------------ 받는 일꾼
    def _run(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.cur = None
                    self.running = False   # 잠금 안에서 내려야 start() 가 새 일꾼을 빠뜨리지 않는다
                    return
                key = self.queue.pop(0)
                self.cancel_flag.clear()
                self.cur = {**key, "state": "downloading", "done": 0, "total": None, "speed": 0, "started": time.time()}
            rk = f"{key['id']}/{key['quant']}"
            try:
                self._download(key["id"], key["quant"])
                res = {"state": "done", "error": None}
            except Cancelled:
                res = {"state": "cancelled", "error": None}
            except RuntimeError as e:   # 우리가 만든 안내 문구
                res = {"state": "error", "error": str(e)}
            except Exception as e:  # noqa: BLE001 — 예상 못 한 오류는 종류도 같이 보여 준다
                res = {"state": "error", "error": f"{type(e).__name__}: {e}"}
            with self.lock:
                self.results[rk] = {**res, "at": time.time()}
                self.cur = None

    @staticmethod
    def _url(m, f):
        return f"https://huggingface.co/{m['repo']}/resolve/{m.get('revision') or 'main'}/{f['path']}"

    def _set(self, **kw):
        with self.lock:
            if self.cur:
                self.cur.update(kw)

    def _download(self, mid, quant):
        if mid == RUNTIME_ID:
            return self._install_runtime(quant)
        m, f, dest = self._file(mid, quant)
        if self._installed(f, dest):
            return
        self._fetch(self._url(m, f), dest, int(f["size"]), f.get("sha256"), "Hugging Face")

    # ------------------------------------------------------------ 실행 프로그램(llama.cpp)
    def _build(self, key):
        b = ((self.cat.get("runtime") or {}).get("builds") or {}).get(key)
        if not b:
            raise LookupError(f"없는 실행 프로그램 판입니다: {key}")
        return b

    def runtime_dir(self, key):
        return RUNTIME_DIR / f"{self.cat['runtime']['tag']}-{key}"

    def runtime_exe(self, key):
        """설치가 끝난(ok.json 이 있는) 판의 llama-server.exe 경로, 없으면 None."""
        try:
            d = self.runtime_dir(key)
            info = json.loads((d / "ok.json").read_text(encoding="utf-8"))
            p = (d / info["exe"]).resolve()
            if d.resolve() in p.parents and p.is_file():
                return p
        except (OSError, ValueError, KeyError, LookupError, TypeError):
            pass
        return None

    def runtime_status(self):
        rt = self.cat.get("runtime") or {}
        out = {"tag": rt.get("tag"), "auto": auto_build(rt), "builds": {}}
        for k, b in (rt.get("builds") or {}).items():
            part = 0
            for f in b["files"]:
                pp = RUNTIME_DIR / "_downloads" / (f["name"] + ".part")
                zp = RUNTIME_DIR / "_downloads" / f["name"]
                try:
                    part += zp.stat().st_size if zp.exists() else (pp.stat().st_size if pp.exists() else 0)
                except OSError:
                    pass
            out["builds"][k] = {"name": b["name"], "desc": b.get("desc", ""), "size": sum(f["size"] for f in b["files"]),
                                "installed": self.runtime_exe(k) is not None, "part": part}
        out["gpu"] = gpu_info()
        return out

    def _install_runtime(self, key):
        b = self._build(key)
        if self.runtime_exe(key):
            return
        zdir = RUNTIME_DIR / "_downloads"
        n = len(b["files"])
        for i, f in enumerate(b["files"]):
            self._set(step=f"{i + 1}/{n}", state="downloading", done=0, total=f["size"], speed=0)
            self._fetch(f["url"], zdir / f["name"], int(f["size"]), f["sha256"], "GitHub", margin=1024 ** 3)
        if self.cancel_flag.is_set():
            raise Cancelled()
        self._set(state="extracting", step="", done=0, total=None, speed=0)
        stage = RUNTIME_DIR / f"_extract_{key}"
        final = self.runtime_dir(key)
        for d in (stage, final):   # 앱이 만든 실행 프로그램 폴더(설치가 덜 끝난 것)만 다시 만든다
            if d.exists():
                shutil.rmtree(d)
        stage.mkdir(parents=True)
        try:
            for f in b["files"]:
                _safe_extract(zdir / f["name"], stage, self.cancel_flag.is_set)
            exes = sorted(stage.rglob("llama-server.exe"), key=lambda p: len(p.parts))
            if not exes:
                raise RuntimeError("받은 압축 파일 안에 llama-server.exe 가 없습니다. 릴리스 구성이 바뀌었을 수 있습니다")
            exe = exes[0]
            if exe.parent != stage:   # cudart 압축은 맨 위에 DLL 을 두므로 실행 파일 옆으로 옮긴다
                for dll in stage.glob("*.dll"):
                    os.replace(dll, exe.parent / dll.name)
            os.replace(stage, final)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)   # 풀다 만 임시 폴더(앱이 만든 것)
            raise
        rel = exe.relative_to(stage).as_posix()
        (final / "ok.json").write_text(json.dumps({"exe": rel, "tag": self.cat["runtime"]["tag"], "build": key,
                                                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False),
                                       encoding="utf-8")
        for f in b["files"]:   # 압축 파일은 풀었으니 정리(앱이 받은 임시 파일)
            try:
                (zdir / f["name"]).unlink()
            except OSError:
                pass

    def _fetch(self, url, dest, size, sha, host, margin=DISK_MARGIN):
        if dest.exists() and dest.stat().st_size == size:
            return
        dl = _setup_mod()
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        self._set(total=size)
        fails, last_err = 0, ""   # 연달아 진척 없이 실패한 횟수(조금이라도 받으면 0 으로)
        while True:
            if self.cancel_flag.is_set():
                raise Cancelled()
            have = part.stat().st_size if part.exists() else 0
            if have > size:
                part.unlink()
                have = 0
            if have == size:
                break
            free = shutil.disk_usage(dest.parent).free
            if free < (size - have) + margin:
                raise RuntimeError(f"디스크 여유 공간이 모자랍니다: 필요 {(size - have) / 1024 ** 3:.1f} GB + 여유 {margin / 1024 ** 3:.0f} GB, "
                                   f"지금 {free / 1024 ** 3:.1f} GB")
            h = {"User-Agent": dl.UA}
            if have:
                h["Range"] = f"bytes={have}-"
            done = have
            try:
                resp = dl.open_url(url, h, timeout=60)
                mode = "ab" if (have and resp.status == 206) else "wb"
                done = have if mode == "ab" else 0
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and done + int(cl) != size:
                    resp.close()
                    raise RuntimeError(f"{host} 가 알려 준 파일 크기({(done + int(cl)) / 1024 ** 3:.2f} GB)가 목록"
                                       f"({size / 1024 ** 3:.2f} GB)과 다릅니다. 저장소가 바뀌었을 수 있습니다")
                last_t, last_b = time.time(), done
                try:
                    out = open(part, mode)
                except OSError as e:
                    raise RuntimeError(f"받을 파일을 만들지 못했습니다({e.strerror or e}). 폴더 권한을 확인하세요: {dest.parent}")
                with out:
                    while True:
                        if self.cancel_flag.is_set():
                            resp.close()
                            raise Cancelled()
                        b = resp.read(CHUNK)
                        if not b:
                            break
                        if done + len(b) > size:
                            resp.close()
                            raise RuntimeError("목록에 적힌 크기보다 더 많이 내려왔습니다. 저장소가 바뀌었을 수 있습니다")
                        try:
                            out.write(b)
                        except OSError as e:   # 디스크 가득·권한 — 다시 해도 소용없으니 바로 알린다
                            raise RuntimeError(f"디스크에 쓰지 못했습니다({e.strerror or e}). 디스크 공간·권한을 확인하세요")
                        done += len(b)
                        now = time.time()
                        if now - last_t >= 1:
                            self._set(done=done, speed=(done - last_b) / (now - last_t), retry=0)
                            last_t, last_b = now, done
                resp.close()
                self._set(done=done)
                if part.stat().st_size == size:
                    break
                last_err = "연결이 중간에 끊겼습니다"
            except (Cancelled, RuntimeError):
                raise
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 404):
                    raise RuntimeError(f"{host} 가 파일을 내주지 않습니다(HTTP {e.code}). 저장소가 바뀌었을 수 있습니다")
                if e.code == 416 and part.exists() and part.stat().st_size == size:
                    break
                last_err = f"HTTP {e.code}"
            except OSError as e:   # 네트워크 끊김·시간 초과 등 — 잠깐 쉬고 이어받는다
                last_err = f"{type(e).__name__}: {getattr(e, 'reason', None) or e}"
            fails = 0 if done > have else fails + 1
            if fails >= MAX_ATTEMPTS:
                raise RuntimeError(f"네트워크 문제로 {MAX_ATTEMPTS}번 연달아 받지 못했습니다({last_err}). "
                                   "받은 부분은 남아 있으니 다시 누르면 이어받습니다")
            self._set(retry=max(1, fails), retry_max=MAX_ATTEMPTS, retry_why=last_err, speed=0)   # 화면: '다시 시도 중'
            for _ in range(min(60, 5 * max(1, fails))):
                if self.cancel_flag.is_set():
                    raise Cancelled()
                time.sleep(1)
        # 확인: sha256 (수 GB 라 시간이 걸린다)
        self._set(state="verifying", done=0, total=size, speed=0)
        hsh, n, last_t = hashlib.sha256(), 0, time.time()
        with open(part, "rb") as fp:
            while True:
                if self.cancel_flag.is_set():
                    raise Cancelled()
                b = fp.read(CHUNK)
                if not b:
                    break
                hsh.update(b)
                n += len(b)
                if time.time() - last_t >= 0.5:
                    self._set(done=n)
                    last_t = time.time()
        want = (sha or "").lower()
        if want and hsh.hexdigest() != want:
            where = "지웠습니다"
            try:
                import library
                library._send_to_recycle_bin([part])
                where = "휴지통으로 보냈습니다"
            except Exception:  # noqa: BLE001
                bad = part.with_name(part.name + ".bad")
                os.replace(part, bad)
                where = f"{bad.name} 로 남겨 두었습니다"
            raise RuntimeError(f"받은 파일의 sha256 이 맞지 않습니다(파일이 깨졌을 수 있음). 깨진 파일은 {where}. 다시 누르면 처음부터 받습니다")
        os.replace(part, dest)
