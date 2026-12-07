# -*- coding: utf-8 -*-
"""이어받기·체크섬 검증을 지원하는 다운로더 (표준 라이브러리만 사용).

- Hugging Face API 로 저장소 리비전(sha)과 파일별 LFS sha256/크기를 조회한다.
- .part 파일에 이어받기(Range) 하고, 완료 후 sha256 을 계산해 원격 값과 비교한다.
- 원격이 체크섬을 주지 않으면 크기·형식(safetensors 헤더)을 확인하고 로컬 해시를 기록한다.
- 토큰은 환경 변수 HF_TOKEN 또는 ~/.cache/huggingface/token 에서만 읽고, 화면·로그에 출력하지 않는다.
- 재시도는 파일당 최대 6회. 무한 재시도하지 않는다.
"""
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lis_common import LOCK_DIR, MODELS_DIR, ROOT, UA, human, log, write_json

HASH_CACHE = MODELS_DIR / ".hash_cache.json"
MAX_ATTEMPTS = 6
CHUNK = 8 * 1024 * 1024


class AuthRequired(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ssl_context():
    """Windows 인증서 저장소 + certifi 묶음을 함께 믿는다.
    Windows 는 루트 인증서를 처음 쓸 때 받아 오므로(파이썬은 그걸 못 함), 아직 안 받은 루트로 서명된
    서버(예: GitHub 릴리스 파일 서버)에서 CERTIFICATE_VERIFY_FAILED 가 날 수 있다. certifi 가 없으면 기본만."""
    import ssl
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context()))


def hf_token():
    t = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    if not t:
        home = os.environ.get("HF_HOME") or str(Path.home() / ".cache" / "huggingface")
        p = Path(home) / "token"
        if p.exists():
            try:
                t = p.read_text(encoding="utf-8").strip()
            except OSError:
                t = None
    return t or None


def open_url(url, headers, timeout=60, max_redirects=10):
    """리다이렉트를 직접 따라가며, 다른 호스트로 넘어가면 Authorization 헤더를 제거한다."""
    host0 = urllib.parse.urlparse(url).hostname
    h = dict(headers)
    for _ in range(max_redirects):
        req = urllib.request.Request(url, headers=h)
        try:
            return _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                e.close()
                if not loc:
                    raise
                url = urllib.parse.urljoin(url, loc)
                if urllib.parse.urlparse(url).hostname != host0:
                    h = {k: v for k, v in h.items() if k.lower() != "authorization"}
                continue
            raise
    raise RuntimeError("리다이렉트가 너무 많습니다")


def api_json(url, token=None, timeout=30):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    last = None
    for attempt in range(4):
        try:
            with open_url(url, h, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthRequired(f"HTTP {e.code}: {url}")
            if e.code == 404:
                raise
            last = e
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
            last = e
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"API 요청 실패: {url} ({last})")


def load_hash_cache():
    if HASH_CACHE.exists():
        try:
            return json.loads(HASH_CACHE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_hash_cache(c):
    write_json(HASH_CACHE, c)


def sha256_file(path, cache=None):
    path = Path(path)
    st = path.stat()
    key = str(path.resolve())
    if cache is not None:
        c = cache.get(key)
        if c and c.get("size") == st.st_size and c.get("mtime") == int(st.st_mtime):
            return c["sha256"]
    h = hashlib.sha256()
    t0 = time.time()
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    digest = h.hexdigest()
    log(f"  sha256 계산 {path.name}: {digest} ({time.time() - t0:.1f}s)")
    if cache is not None:
        cache[key] = {"size": st.st_size, "mtime": int(st.st_mtime), "sha256": digest}
        save_hash_cache(cache)
    return digest


def safetensors_header_ok(path):
    """safetensors 형식 확인: 앞 8바이트 = 헤더 길이, 이어서 JSON 헤더."""
    try:
        with open(path, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            if n <= 0 or n > 200 * 1024 * 1024:
                return False, "헤더 길이 비정상"
            hdr = json.loads(f.read(n).decode("utf-8"))
            tensors = [k for k in hdr if k != "__metadata__"]
            dtypes = sorted({v.get("dtype") for k, v in hdr.items() if k != "__metadata__"})
            return True, {"tensors": len(tensors), "dtypes": dtypes,
                          "metadata": hdr.get("__metadata__", {})}
    except Exception as e:
        return False, repr(e)


def _progress(name, done, total, t0, last):
    now = time.time()
    if now - last[0] < 5 and done != total:
        return
    last[0] = now
    el = max(now - t0, 1e-6)
    speed = (done - last[1]) / el if el > 0 else 0
    pct = f"{done / total * 100:5.1f}%" if total else "  ?  "
    eta = f"{(total - done) / speed / 60:.1f}분" if total and speed > 0 else "?"
    log(f"  {name}: {pct} {human(done)} / {human(total)}  {human(speed)}/s  남은 시간 {eta}")


def download_url(url, dest, expected_size=None, token=None, name=None):
    """이어받기 다운로드. 성공 시 dest 경로 반환."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    name = name or dest.name
    for attempt in range(1, MAX_ATTEMPTS + 1):
        have = part.stat().st_size if part.exists() else 0
        if expected_size and have > expected_size:
            log(f"  {name}: 부분 파일이 예상 크기보다 커서 삭제 후 다시 받습니다", "WARN")
            part.unlink()
            have = 0
        if expected_size and have == expected_size:
            break
        if expected_size:
            free = shutil.disk_usage(dest.parent).free
            if free < (expected_size - have) + 5 * 1024 ** 3:
                raise RuntimeError(f"디스크 여유 공간 부족: 필요 {human(expected_size - have)} + 여유 5GB, "
                                   f"현재 {human(free)}")
        h = {"User-Agent": UA}
        if token:
            h["Authorization"] = f"Bearer {token}"
        if have:
            h["Range"] = f"bytes={have}-"
            log(f"  {name}: {human(have)} 부터 이어받기 (시도 {attempt}/{MAX_ATTEMPTS})")
        else:
            log(f"  {name}: 다운로드 시작 (시도 {attempt}/{MAX_ATTEMPTS})")
        try:
            resp = open_url(url, h, timeout=60)
            code = resp.status
            total = expected_size
            if code == 200 and have:
                log(f"  {name}: 서버가 이어받기를 지원하지 않아 처음부터 받습니다", "WARN")
                have = 0
                mode = "wb"
            else:
                mode = "ab" if have else "wb"
            if not total:
                cl = resp.headers.get("Content-Length")
                if cl:
                    total = int(cl) + (have if code == 206 else 0)
            t0 = time.time()
            last = [0.0, have]
            done = have
            with open(part, mode) as f:
                while True:
                    b = resp.read(CHUNK)
                    if not b:
                        break
                    f.write(b)
                    done += len(b)
                    _progress(name, done, total, t0, last)
            resp.close()
            size_now = part.stat().st_size
            if expected_size and size_now != expected_size:
                log(f"  {name}: 연결이 중간에 끊김 ({human(size_now)}/{human(expected_size)})", "WARN")
                time.sleep(min(60, 5 * attempt))
                continue
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthRequired(f"HTTP {e.code}")
            if e.code == 416 and expected_size and part.exists() and part.stat().st_size == expected_size:
                break
            log(f"  {name}: HTTP 오류 {e.code} — {min(60, 5 * attempt)}초 후 재시도", "WARN")
        except (urllib.error.URLError, socket.timeout, ConnectionError, http.client.HTTPException,
                TimeoutError, OSError) as e:
            log(f"  {name}: 네트워크 오류 {type(e).__name__}: {e} — {min(60, 5 * attempt)}초 후 재시도",
                "WARN")
        time.sleep(min(60, 5 * attempt))
    else:
        raise RuntimeError(f"{name}: {MAX_ATTEMPTS}회 시도 후에도 다운로드 실패")
    if not part.exists():
        raise RuntimeError(f"{name}: 다운로드 파일이 없습니다")
    os.replace(part, dest)
    return dest


def resolve_hf_repo(repo, token):
    info = api_json(f"https://huggingface.co/api/models/{repo}", token)
    return {"sha": info.get("sha"), "gated": info.get("gated"), "private": info.get("private"),
            "lastModified": info.get("lastModified"),
            "license": (info.get("cardData") or {}).get("license")}


_tree_cache = {}


def hf_file_meta(repo, rev, path, token):
    d = path.rsplit("/", 1)[0] if "/" in path else ""
    key = (repo, rev, d)
    if key not in _tree_cache:
        url = f"https://huggingface.co/api/models/{repo}/tree/{rev}"
        if d:
            url += "/" + urllib.parse.quote(d)
        _tree_cache[key] = api_json(url, token)
    for e in _tree_cache[key]:
        if e.get("path") == path:
            lfs = e.get("lfs") or {}
            return {"size": e.get("size") or lfs.get("size"), "sha256": lfs.get("oid"),
                    "git_oid": e.get("oid"), "xet": e.get("xetHash")}
    return None


def find_reusable(fname, size, search_dirs):
    for d in search_dirs:
        d = Path(d)
        if not d.exists():
            continue
        for p in d.rglob(fname):
            try:
                if p.is_file() and p.stat().st_size == size:
                    return p
            except OSError:
                continue
    return None


def process_manifest(manifest_path, only_models=None, reuse_dirs=None):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    token = hf_token()
    log(f"Hugging Face 토큰: {'있음(내용은 표시하지 않음)' if token else '없음(공개 파일만 받음)'}")
    cache = load_hash_cache()
    lock_path = LOCK_DIR / "models.lock.json"
    lock = {}
    if lock_path.exists():
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
        except Exception:
            lock = {}
    lock.setdefault("files", {})
    repo_info = {}
    results = []
    verified = {}
    for item in manifest["files"]:
        if only_models and item["model"] not in only_models:
            continue
        if item.get("optional") and not (only_models and item["model"] in only_models):
            continue  # 선택 모델(예: MOSS)은 이름을 지정했을 때만 받는다
        repo, rpath = item["repo"], item["path"]
        dest = MODELS_DIR / item["dest_dir"] / (item.get("dest_name") or rpath.rsplit("/", 1)[-1])
        rel = str(dest.relative_to(ROOT)).replace("\\", "/")
        res = {"model": item["model"], "file": rel, "repo": repo, "path": rpath, "role": item.get("role")}
        try:
            if repo not in repo_info:
                repo_info[repo] = resolve_hf_repo(repo, token)
                log(f"저장소 {repo}: 리비전 {repo_info[repo]['sha']} gated={repo_info[repo]['gated']}")
            rev = repo_info[repo]["sha"] or "main"
            meta = hf_file_meta(repo, rev, rpath, token)
            if not meta:
                raise FileNotFoundError(f"원격 저장소에 파일이 없음: {repo}/{rpath}@{rev}")
            exp_sha = (meta.get("sha256") or "").lower() or None
            known = (item.get("expected_sha256") or "").lower() or None
            if known and exp_sha and known != exp_sha:
                log(f"  주의: {rpath} 원격 sha256 이 조사 당시 값과 다름 (원격 {exp_sha}, 조사 {known}). "
                    f"원격 최신 값으로 검증합니다.", "WARN")
            exp_sha = exp_sha or known
            size = meta.get("size")
            # 같은 이름을 다른 모델이 이미 사용(검증 완료)했는데 내용이 다르면 덮어쓰지 않고 별도 이름으로 저장
            prev = verified.get(str(dest))
            if prev and exp_sha and prev != exp_sha:
                dest = dest.with_name(f"{item['model']}_{dest.name}")
                rel = str(dest.relative_to(ROOT)).replace("\\", "/")
                res["file"] = rel
                log(f"  같은 이름의 다른 파일이 있어 {dest.name} 으로 저장합니다", "WARN")
            elif prev and exp_sha and prev == exp_sha:
                log(f"  {dest.name}: 다른 모델과 동일한 파일(sha256 일치) — 공유 사용")
            res.update({"revision": rev, "remote_size": size, "remote_sha256": exp_sha})
            if dest.exists() and dest.stat().st_size == size:
                local = sha256_file(dest, cache)
                if exp_sha and local != exp_sha:
                    log(f"  {dest.name}: 기존 파일 해시 불일치 → 다시 받습니다", "WARN")
                    bad = dest.with_name(dest.name + ".bad")
                    os.replace(dest, bad)
                else:
                    log(f"  {dest.name}: 이미 있음, 검증 통과 — 건너뜀")
                    res.update({"status": "already_present", "local_sha256": local})
            if res.get("status") is None and reuse_dirs:
                src = find_reusable(dest.name, size, reuse_dirs)
                if src:
                    local = sha256_file(src, cache)
                    if not exp_sha or local == exp_sha:
                        log(f"  {dest.name}: 기존 파일 재사용(복사) {src}")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dest)
                        res.update({"status": "reused_copy", "reused_from": str(src)})
            if res.get("status") is None:
                url = (f"https://huggingface.co/{repo}/resolve/{rev}/"
                       f"{urllib.parse.quote(rpath)}?download=true")
                log(f"[다운로드] {item['model']} / {rpath} ({human(size)})")
                download_url(url, dest, expected_size=size, token=token, name=dest.name)
                res["status"] = "downloaded"
            local = sha256_file(dest, cache)
            res["local_sha256"] = local
            res["local_size"] = dest.stat().st_size
            if exp_sha:
                res["sha256_verified"] = (local == exp_sha)
                if local != exp_sha:
                    bad = dest.with_name(dest.name + ".bad")
                    os.replace(dest, bad)
                    raise RuntimeError(f"sha256 불일치: {dest.name} (원격 {exp_sha}, 로컬 {local}) → .bad 로 격리")
            else:
                res["sha256_verified"] = None
            if dest.suffix == ".safetensors":
                ok, info = safetensors_header_ok(dest)
                res["format_check"] = {"ok": ok, "info": info if not ok else
                                       {"tensors": info["tensors"], "dtypes": info["dtypes"]}}
                if not ok:
                    raise RuntimeError(f"safetensors 형식 확인 실패: {dest.name} ({info})")
            verified[str(dest)] = res["local_sha256"]
            log(f"  완료: {dest.name} 검증={'일치' if res.get('sha256_verified') else '원격 체크섬 없음(로컬 해시 기록)'}")
        except AuthRequired as e:
            res["status"] = "auth_required"
            res["error"] = str(e)
            log(f"  {rpath}: 이 파일은 Hugging Face 로그인 또는 이용 약관 동의가 필요합니다. "
                f"https://huggingface.co/{repo} 에서 동의한 뒤, 'hf auth login' 으로 로그인하거나 "
                f"HF_TOKEN 환경 변수를 설정하고 설치.bat 를 다시 실행하세요.", "ERROR")
        except Exception as e:
            res["status"] = "failed"
            res["error"] = f"{type(e).__name__}: {e}"
            log(f"  실패: {rpath}: {res['error']}", "ERROR")
        results.append(res)
        lock["files"][res["file"]] = res
        lock["repos"] = repo_info
        lock["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        write_json(lock_path, lock)
    return results


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(Path(__file__).with_name("models_manifest.json")))
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    r = process_manifest(a.manifest, a.only)
    bad = [x for x in r if x.get("status") in ("failed", "auth_required")]
    sys.exit(1 if bad else 0)
