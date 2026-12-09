# -*- coding: utf-8 -*-
"""설치할 때 받을 이미지 모델 고르기.

예전에는 설치.bat 가 모든 모델(약 70 GB)을 한꺼번에 받았다. 이제는 맨 처음에 한 번 묻고 고른 것만 받는다.
나머지는 앱의 ☰ → '이미지 모델 받기·지우기' 에서 언제든 더 받거나 지울 수 있다.

- 단위: "모델/변형"(예: anima/turbo). 변형을 고르면 그 모델의 공통 파일(텍스트 인코더·VAE 등)도 같이 받는다.
- 그냥 Enter: 지난번에 고른 것 → 없으면 이미 받아 둔 것 → 없으면 Anima Turbo 하나.
- 묻지 않는 경우: --only-models 를 준 때(all = 전부, anima = 그 모델 전부, anima/turbo = 그 변형만),
  또는 입력을 받을 수 없는 때(자동 실행). 이때는 위의 '그냥 Enter' 와 같게 고른다.
- 고르지 않은 모델의 파일은 건드리지 않는다(지우지 않는다).
"""
import json
import shutil
import sys
from pathlib import Path

from lis_common import LOCK_DIR, MODELS_DIR, ROOT, log

DEFAULT = ["anima/turbo"]
GB = 1024 ** 3
_CHOSEN = {}


def _gb(n):
    return f"{n / GB:.1f} GB"


def _dest(it):
    return MODELS_DIR / it["dest_dir"] / (it.get("dest_name") or it["path"].rsplit("/", 1)[-1])


def _labels():
    try:
        cfg = json.loads((ROOT / "app" / "models_config.json").read_text(encoding="utf-8"))
        return cfg.get("families") or {}
    except (OSError, ValueError):
        return {}


def load(manifest_path):
    """모델 목록을 고르기 단위로 묶는다: [{"fam", "label", "sub", "shared": [항목], "units": [{"key", "label", "file"}]}]."""
    man = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    fams, lab = {}, _labels()
    for it in man["files"]:
        if it.get("optional"):      # 누끼 모델 등: 앱에서 처음 쓸 때 받는다
            continue
        f = fams.setdefault(it["model"], {"fam": it["model"], "shared": [], "units": []})
        cf = lab.get(it["model"]) or {}
        f["label"], f["sub"] = cf.get("label") or it["model"], cf.get("subtitle") or ""
        if it.get("variant"):
            v = (cf.get("variants") or {}).get(it["variant"]) or {}
            f["units"].append({"key": f"{it['model']}/{it['variant']}", "label": v.get("label") or it["variant"], "file": it})
        else:
            f["shared"].append(it)
    out = []
    for f in fams.values():
        if not f["units"]:          # 변형 표시가 없는 옛 목록: 모델 전체를 한 단위로 본다
            f["units"] = [{"key": f["fam"], "label": "전체", "file": None}]
        order = list(((lab.get(f["fam"]) or {}).get("variants") or {}))   # 앱 화면과 같은 순서
        f["units"].sort(key=lambda u: order.index(u["key"].split("/")[-1]) if u["key"].split("/")[-1] in order else len(order))
        out.append(f)
    return man, out


def _files_of(fams, keys):
    """고른 단위들이 필요로 하는 목록 항목(공통 파일은 한 번만)."""
    out, seen = [], set()
    for f in fams:
        picked = [u for u in f["units"] if u["key"] in keys]
        if not picked:
            continue
        for it in f["shared"] + [u["file"] for u in picked if u["file"]]:
            if id(it) not in seen:
                seen.add(id(it))
                out.append(it)
    return out


def _need(items):
    """새로 받아야 하는 바이트(같은 자리에 놓이는 파일은 한 번만 센다)."""
    n, seen = 0, set()
    for it in items:
        d = _dest(it)
        if str(d) in seen or d.exists():
            continue
        seen.add(str(d))
        n += int(it.get("size") or 0)
    return n


def _installed(fams):
    return [u["key"] for f in fams for u in f["units"] if u["file"] and _dest(u["file"]).exists()]


def _parse_only(only, fams, man=None):
    """--only-models 값 → (단위 목록, 그 밖의 모델 이름들). 모르는 이름은 알리고 넘어간다."""
    keys, extra = [], []
    optional = {it["model"] for it in (man or {}).get("files", []) if it.get("optional")}
    every = [u["key"] for f in fams for u in f["units"]]
    by_fam = {f["fam"]: [u["key"] for u in f["units"]] for f in fams}
    for tok in only:
        t = tok.strip().lower()
        if t in ("all", "전부", "전체"):
            keys += every
        elif t in by_fam:
            keys += by_fam[t]
        elif t in every:
            keys.append(t)
        elif "/" in t:
            log(f"모르는 모델·변형이라 건너뜁니다: {tok} (쓸 수 있는 값: {', '.join(every)})", "WARN")
        elif t in optional:
            extra.append(t)         # 목록의 선택 모델(예: bgremove)을 이름으로 지정한 경우
        else:
            log(f"모르는 모델 이름이라 건너뜁니다: {tok} (쓸 수 있는 값: all, {', '.join(list(by_fam) + sorted(optional))}, "
                f"{', '.join(every)})", "WARN")
    return list(dict.fromkeys(keys)), extra


def _default(fams, state):
    every = [u["key"] for f in fams for u in f["units"]]
    prev = [k for k in (state.get("model_choice") or []) if k in every]
    if prev:
        return prev, "지난번에 고른 것"
    have = _installed(fams)
    if have:
        return have, "이미 받아 둔 것"
    return [k for k in DEFAULT if k in every] or every[:1], "기본"


def _menu(fams, default):
    rows, n = [], 0
    print("\n" + "=" * 64)
    print(" 받을 이미지 모델을 골라 주세요")
    print(" (나중에 앱의 ☰ → '이미지 모델 받기·지우기' 에서 더 받거나 지울 수 있어요)")
    print("-" * 64)
    for f in fams:
        sh = sum(int(x.get("size") or 0) for x in f["shared"])
        print(f" {f['label']}" + (f" — {f['sub']}" if f["sub"] else "") + (f"   [공통 파일 {_gb(sh)}]" if sh else ""))
        for u in f["units"]:
            n += 1
            rows.append(u["key"])
            size = int((u["file"] or {}).get("size") or 0) or sum(int(x.get("size") or 0) for x in f["shared"])
            marks = ("  * 기본" if u["key"] in default else "") + ("  (받음)" if u["file"] and _dest(u["file"]).exists() else "")
            print(f"   {n:>2}. {u['label']:<44} {(_gb(size) if size else '크기 모름'):>8}{marks}")
    total = _need(_files_of(fams, rows))
    print(f"    A. 전부 (새로 받을 양 약 {_gb(total)})")
    print("    0. 지금은 받지 않음")
    print("-" * 64)
    return rows


def ask(manifest_path, only, state):
    """받을 단위를 정해 state["model_choice"] 에 적고 돌려준다. 설치를 시작할 때 한 번만 묻는다."""
    if "keys" in _CHOSEN:
        return _CHOSEN["keys"]
    man, fams = load(manifest_path)
    extra = []
    if only:
        keys, extra = _parse_only(only, fams, man)
        log("받을 모델(--only-models): " + (", ".join(keys + extra) or "없음"))
    else:
        default, why = _default(fams, state)
        keys = default
        if sys.stdin and sys.stdin.isatty():
            rows = _menu(fams, default)
            for attempt in range(5):
                try:
                    s = input(f" 번호를 쉼표로 적어 주세요(예: 1,4). 그냥 Enter 는 * 표시({why}): ").strip().lower()
                except EOFError:
                    s = ""
                if not s:
                    break
                if s in ("a", "all", "전부"):
                    keys = list(rows)
                    break
                if s in ("0", "없음"):
                    keys = []
                    break
                nums = [x for x in s.replace(",", " ").split() if x]
                if nums and all(x.isascii() and x.isdigit() and 1 <= int(x) <= len(rows) for x in nums):
                    keys = list(dict.fromkeys(rows[int(x) - 1] for x in nums))
                    break
                print(f" 1~{len(rows)} 사이 번호, A, 0 중에서 적어 주세요.")
                if attempt == 4:
                    print(f" 입력을 알아듣지 못해 * 표시({why})로 진행합니다.")
        else:
            log(f"입력을 받을 수 없어 {why}만 받습니다: {', '.join(keys) or '없음'}")
    items = _files_of(fams, keys)
    need = _need(items)
    try:
        free = shutil.disk_usage(MODELS_DIR if MODELS_DIR.exists() else ROOT).free
    except OSError:
        free = None
    log(f"고른 모델: {', '.join(keys) or '없음'} — 새로 받을 양 약 {_gb(need)}"
        + (f", 디스크 여유 {_gb(free)}" if free is not None else ""))
    if free is not None and free < need:
        log("디스크 여유 공간이 모자랄 수 있습니다. 받다가 멈추면 공간을 비운 뒤 설치.bat 를 다시 실행하세요.", "WARN")
    if not only:
        state["model_choice"] = keys
    _CHOSEN.update(keys=keys, extra=extra, man=man, fams=fams)
    return keys


def prepare(manifest_path, only, state):
    """고른 것만 담은 목록 파일을 만들어 (경로, 모델 이름들)을 돌려준다 — download.process_manifest 에 그대로 넘긴다."""
    keys = ask(manifest_path, only, state)
    man, fams, extra = _CHOSEN["man"], _CHOSEN["fams"], _CHOSEN["extra"]
    items = _files_of(fams, keys) + [it for it in man["files"] if it.get("optional") and it["model"] in extra]
    out = dict(man, files=items)
    path = LOCK_DIR / "models_selected.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    if not items:
        log("받을 이미지 모델을 고르지 않았습니다. 앱의 ☰ → '이미지 모델 받기·지우기' 에서 받을 수 있습니다.", "WARN")
    return path, sorted({it["model"] for it in items})
