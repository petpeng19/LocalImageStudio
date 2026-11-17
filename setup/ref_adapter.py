# -*- coding: utf-8 -*-
"""Anima Reference Adapter v2 (ElectronGirl) 추가 설치 — 두 단계로 나눈다.

  fetch   : LoRA 가중치(Hugging Face)를 models/loras 에 받고(sha256 검증·lock 기록),
            ComfyUI 노드 코드(GitHub, 특정 커밋 zip)는 data/quarantine 에만 풀어 둔다. 엔진에는 넣지 않는다.
  install : 검토가 끝난 커밋의 격리 폴더를, 검토 때 기록한 파일 해시와 똑같은지 확인한 뒤
            comfyui/custom_nodes/ComfyUI-Anima-Ref-Adapter 로 복사한다. pip 설치는 하지 않는다.

이 앱의 comfyui 폴더만 바꾸며 다른 ComfyUI·Python 은 건드리지 않는다. 토큰은 출력하지 않는다.
"""
import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lis_common import COMFY_DIR, LOCK_DIR, ROOT, log, write_json  # noqa: E402
import download  # noqa: E402

HF_REPO = "ElectronGirl/anima-ref-adapter"
GH_REPO = "ElectronGirl/ComfyUI-Anima-Ref-Adapter"
WANT = "anima_ref_adapter_v2_r64.safetensors"
QDIR = ROOT / "data" / "quarantine" / "anima_ref_adapter"
NODE_DIR = COMFY_DIR / "custom_nodes" / "ComfyUI-Anima-Ref-Adapter"
LOCK = LOCK_DIR / "ref_adapter.lock.json"


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_hashes(root):
    return {p.relative_to(root).as_posix(): sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def fetch():
    QDIR.mkdir(parents=True, exist_ok=True)
    lock = {"fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    # 1) LoRA 가중치: 저장소 파일 목록에서 v2 파일을 찾아 기존 다운로더(이어받기·sha256 검증)로 받는다
    info = download.resolve_hf_repo(HF_REPO, None)
    rev = info["sha"] or "main"
    files = download.api_json(f"https://huggingface.co/api/models/{HF_REPO}/tree/{rev}?recursive=1")
    names = [f["path"] for f in files if f.get("type") == "file"]
    log(f"Hugging Face {HF_REPO}@{rev} 파일: {', '.join(names)}")
    path = next((n for n in names if n.split("/")[-1] == WANT), None) or \
        next((n for n in names if n.split("/")[-1].startswith("anima_ref_adapter_v2") and n.endswith(".safetensors")), None)
    if not path:
        raise SystemExit(f"[오류] {WANT} 를 저장소에서 찾지 못했습니다")
    for n in names:  # 모델 카드·예시 워크플로는 검토용으로 격리 폴더에 받는다
        if n.lower().endswith((".md", ".json", ".txt")) or n.upper().startswith("LICENSE"):
            download.download_url(f"https://huggingface.co/{HF_REPO}/resolve/{rev}/{n}?download=true",
                                  QDIR / "hf" / n, name=n)
    man = {"files": [{"model": "anima_ref_adapter", "role": "Anima 캐릭터 레퍼런스 LoRA (v2, rank 64)",
                      "repo": HF_REPO, "path": path, "dest_dir": "loras"}]}
    mp = QDIR / "manifest.json"
    write_json(mp, man)
    res = download.process_manifest(mp)
    if any(r.get("status") in ("failed", "auth_required") for r in res):
        raise SystemExit("[오류] LoRA 다운로드 실패 — 위 로그를 확인하세요")
    lock["weights"] = res[0]
    # 2) 노드 코드: 최신 커밋을 고정해 zip 으로 받고 격리 폴더에만 푼다
    c = download.api_json(f"https://api.github.com/repos/{GH_REPO}/commits?per_page=1")[0]
    sha = c["sha"]
    log(f"GitHub {GH_REPO} 최신 커밋 {sha} ({c['commit']['committer']['date']}) {c['commit']['message'][:80]!r}")
    zp = QDIR / f"{sha}.zip"
    if not zp.exists():
        download.download_url(f"https://codeload.github.com/{GH_REPO}/zip/{sha}", zp, name=zp.name)
    out = QDIR / sha
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with zipfile.ZipFile(zp) as z:
        for m in z.infolist():
            parts = Path(m.filename).parts[1:]  # 최상위 '<repo>-<sha>/' 제거
            if not parts or m.is_dir():
                continue
            if any(p in ("..", "") or ":" in p for p in parts) or Path(m.filename).is_absolute():
                raise SystemExit(f"[오류] zip 안에 위험한 경로: {m.filename}")
            dst = out.joinpath(*parts)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as s, open(dst, "wb") as d:
                shutil.copyfileobj(s, d)
    hashes = tree_hashes(out)
    write_json(QDIR / f"{sha}.files.json", hashes)
    lock["node"] = {"repo": GH_REPO, "commit": sha, "zip_sha256": sha256(zp), "files": len(hashes),
                    "quarantine": str(out), "installed": False}
    write_json(LOCK, lock)
    log(f"[완료] 노드 코드 {len(hashes)}개 파일을 격리 폴더에 풀었습니다(엔진에는 아직 설치하지 않음): {out}")
    log("검토가 끝나면 바탕화면의 '레퍼런스 어댑터 설치.bat'(또는 setup_ref_adapter.bat)를 다시 실행해 install 단계를 진행합니다.")


def install():
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    sha = lock["node"]["commit"]
    reviewed = QDIR / f"{sha}.reviewed.json"
    if not reviewed.exists():
        raise SystemExit("[중단] 검토 기록이 없습니다. 검토 전에는 설치하지 않습니다.")
    want = json.loads(reviewed.read_text(encoding="utf-8"))
    src = QDIR / sha
    now = tree_hashes(src)
    if now != want:
        raise SystemExit("[중단] 격리 폴더 파일이 검토 때와 다릅니다. 설치하지 않습니다.")
    if NODE_DIR.exists():
        bak = NODE_DIR.with_name(NODE_DIR.name + time.strftime(".old_%Y%m%d_%H%M%S"))
        NODE_DIR.rename(bak)
        log(f"기존 폴더는 {bak.name} 으로 옮겨 두었습니다")
    shutil.copytree(src, NODE_DIR)
    lock["node"].update({"installed": True, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                         "path": str(NODE_DIR)})
    write_json(LOCK, lock)
    log(f"[완료] {NODE_DIR} 에 설치했습니다. 앱을 다시 시작하면 엔진이 노드를 불러옵니다.")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if step == "auto":
        step = "install" if (LOCK.exists() and (QDIR / (json.loads(LOCK.read_text(encoding='utf-8'))
                                                         .get("node", {}).get("commit", "x") + ".reviewed.json")).exists()
                             and not json.loads(LOCK.read_text(encoding="utf-8"))["node"].get("installed")) else "fetch"
    log(f"단계: {step}")
    fetch() if step == "fetch" else install()
