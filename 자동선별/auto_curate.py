# -*- coding: utf-8 -*-
"""로컬 이미지 스튜디오 자동 선별 도구.

흐름
  1) 켜져 있는 로컬 이미지 스튜디오(127.0.0.1:7865)에서 이미지 목록·씬·선별 상태를 받는다.
  2) 미분류 이미지에 애니 태거(WD v3, 이 PC 의 GPU 에서 실행)로 단부루 태그 확률을 붙인다.
  3) 규칙(금지 태그·캐릭터별 필수 태그)에 걸린 이미지는 탈락시킨다.
  4) 씬 프롬프트와 맞는 정도(표정 점수)로 순위를 매기고, 비슷한 컷은 겹치지 않게 씬마다 N장 고른다.
  5) 앱의 선별 기능으로 ★선별 / ✕제외를 표시하고, 결과 보고서(HTML)를 연다.

이미지·프롬프트는 이 PC 밖으로 나가지 않는다(처음 설치할 때 태거 모델 파일만 내려받음).
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
ROOT = TOOL_DIR.parent
CONFIG_FILE = TOOL_DIR / "설정.yaml"
MODEL_DIR = TOOL_DIR / "model"
CACHE_DIR = TOOL_DIR / "cache"
REPORT_DIR = TOOL_DIR / "결과"
APP_URL = "http://127.0.0.1:7865"

# 어려 보이는 이미지는 설정과 상관없이 절대 고르지 않는다(끌 수 없음).
CHILD_TAGS = ("loli", "shota", "child", "aged_down")
CHILD_THRESHOLD = 0.30

DEFAULT_CONFIG = {
    "씬마다_선별_장수": 5,
    "태그_인식_기준": 0.35,
    "규칙위반_제외표시": True,
    "나머지_제외표시": False,
    "비슷한컷_기준": 0.92,
    "대상_씬그룹": [],
    "제외_씬그룹": [],
    "모델": "SmilingWolf/wd-eva02-large-tagger-v3",
    "배치_크기": 8,
    "공통_금지_태그": {},
    "공통_감점_태그": {},
    "캐릭터별": {},
}


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ 설정
def load_config(path: Path = CONFIG_FILE) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path.exists():
        import yaml
        with open(path, encoding="utf-8") as f:
            user = yaml.safe_load(f) or {}
        for k, v in user.items():
            cfg[k] = v if v is not None else cfg.get(k)
    for k in ("공통_금지_태그", "공통_감점_태그", "캐릭터별"):
        if not isinstance(cfg.get(k), dict):
            cfg[k] = {}
    for k in ("대상_씬그룹", "제외_씬그룹"):
        if not isinstance(cfg.get(k), list):
            cfg[k] = []
    return cfg


def norm_tag(t: str) -> str:
    """프롬프트 조각 → 단부루 태그 이름(소문자, 공백→밑줄, 이스케이프 괄호 복원)."""
    t = t.strip().lower()
    t = t.replace("\\(", "\x00").replace("\\)", "\x01")
    t = re.sub(r"[(){}\[\]]", "", t)
    t = t.replace("\x00", "(").replace("\x01", ")")
    t = re.sub(r"\s+", " ", t).strip()
    return t.replace(" ", "_")


def parse_prompt_tags(prompt: str) -> dict[str, float]:
    """'(puffy cheeks:1.2), smile' → {'puffy_cheeks': 1.2, 'smile': 1.0}. 작가(@)·LoRA 태그는 뺀다."""
    out: dict[str, float] = {}
    if not prompt:
        return out
    # (a, b:1.3) 처럼 묶음 가중치는 묶음 안 모든 태그에 적용
    pos = 0
    text = prompt
    for m in re.finditer(r"\(([^()]*?):\s*([0-9.]+)\s*\)", text):
        w = float(m.group(2)) if m.group(2).replace(".", "", 1).isdigit() else 1.0
        for part in m.group(1).split(","):
            tg = norm_tag(part)
            if tg and not tg.startswith("@"):
                out[tg] = max(out.get(tg, 0), w)
        pos = m.end()
    rest = re.sub(r"\(([^()]*?):\s*([0-9.]+)\s*\)", ",", text)
    for part in rest.split(","):
        tg = norm_tag(part)
        if tg and not tg.startswith("@") and ":" not in tg:
            out.setdefault(tg, 1.0)
    return out


# ------------------------------------------------------------------ 앱 연결
class App:
    def __init__(self, base=APP_URL):
        import requests
        self.r = requests
        self.base = base
        self.token = None
        self.output_dir = None

    def connect(self):
        try:
            h = self.r.get(self.base + "/api/health", timeout=5).json()
        except Exception:
            raise SystemExit("[오류] 로컬 이미지 스튜디오가 꺼져 있어요. 먼저 '로컬 이미지 스튜디오'를 실행한 뒤 다시 해 주세요.")
        cfg = self.r.get(self.base + "/api/config", timeout=10).json()
        self.token = cfg.get("token")
        self.output_dir = Path(cfg.get("output_dir") or (ROOT / "출력 이미지"))
        return h

    def gallery(self):
        return self.r.get(self.base + "/api/gallery", params={"status": "all", "full": "1"}, timeout=120).json()

    def library(self):
        return self.r.get(self.base + "/api/library", timeout=30).json()

    def curate(self, rels, status):
        if not rels:
            return 0
        res = self.r.post(self.base + "/api/curate", json={"rels": list(rels), "status": status},
                          headers={"X-LIS-Token": self.token}, timeout=60)
        j = res.json()
        if res.status_code != 200 or not j.get("ok"):
            raise RuntimeError(f"선별 표시 실패: {j}")
        return j.get("count", 0)


# ------------------------------------------------------------------ 태거
def model_paths(repo: str):
    d = MODEL_DIR / repo.replace("/", "__")
    return d, d / "config.json", d / "model.safetensors", d / "selected_tags.csv"


def download_model(repo: str):
    import requests
    d, *files = model_paths(repo)
    d.mkdir(parents=True, exist_ok=True)
    for f in files:
        if f.exists() and f.stat().st_size > 0:
            log(f"  있음: {f.name}")
            continue
        url = f"https://huggingface.co/{repo}/resolve/main/{f.name}"
        log(f"  내려받는 중: {f.name}")
        tmp = f.with_suffix(f.suffix + ".part")
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            got, last = 0, 0
            with open(tmp, "wb") as out:
                for chunk in r.iter_content(1 << 20):
                    out.write(chunk)
                    got += len(chunk)
                    if total and (got - last > (50 << 20) or got == total):
                        last = got
                        log(f"    {got / 2**20:,.0f} / {total / 2**20:,.0f} MB")
        tmp.replace(f)


class Tagger:
    """WD v3 태거(timm 형식). GPU 가 있으면 GPU, 없으면 CPU."""

    def __init__(self, repo: str, batch: int = 8):
        import csv
        import torch
        import timm
        from safetensors.torch import load_file
        d, cfg_p, w_p, tags_p = model_paths(repo)
        if not w_p.exists():
            raise SystemExit("[오류] 태거 모델이 없어요. '설치.bat' 을 먼저 실행해 주세요.")
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        arch = cfg["architecture"]
        n = cfg.get("num_classes") or cfg.get("pretrained_cfg", {}).get("num_classes")
        model = timm.create_model(arch, pretrained=False, num_classes=n, **(cfg.get("model_args") or {}))
        sd = load_file(str(w_p))
        missing, unexpected = model.load_state_dict(sd, strict=False)
        if len(missing) > 2 or len(unexpected) > 2:
            raise SystemExit(f"[오류] 태거 가중치가 모델과 맞지 않아요 (빠짐 {len(missing)}, 남음 {len(unexpected)}).")
        pc = cfg.get("pretrained_cfg") or {}
        self.size = int((pc.get("input_size") or [3, 448, 448])[-1])
        self.mean = pc.get("mean") or [0.5, 0.5, 0.5]
        self.std = pc.get("std") or [0.5, 0.5, 0.5]
        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.half = self.device == "cuda"
        self.model = model.eval().to(self.device)
        if self.half:
            self.model = self.model.half()
        self.batch = max(1, int(batch))
        names, cats = [], []
        with open(tags_p, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                names.append(row["name"])
                cats.append(int(row["category"]))
        self.names = names
        self.cats = cats
        self.vocab = set(names)

    def _prep(self, path: Path):
        import numpy as np
        from PIL import Image
        im = Image.open(path)
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg
        im = im.convert("RGB")
        w, h = im.size
        s = max(w, h)
        sq = Image.new("RGB", (s, s), (255, 255, 255))
        sq.paste(im, ((s - w) // 2, (s - h) // 2))
        sq = sq.resize((self.size, self.size), Image.BICUBIC)
        a = np.asarray(sq, dtype=np.float32) / 255.0
        a = (a - np.array(self.mean, dtype=np.float32)) / np.array(self.std, dtype=np.float32)
        a = a.transpose(2, 0, 1)[[2, 1, 0]]  # RGB→BGR (WD 태거 학습 형식)
        return a

    def tag(self, paths, min_keep=0.05, progress=None):
        import numpy as np
        torch = self.torch
        out = []
        for i in range(0, len(paths), self.batch):
            chunk = paths[i:i + self.batch]
            arr = np.stack([self._prep(p) for p in chunk])
            x = torch.from_numpy(arr).to(self.device)
            if self.half:
                x = x.half()
            with torch.inference_mode():
                y = torch.sigmoid(self.model(x).float()).cpu().numpy()
            for row in y:
                idx = np.nonzero(row >= min_keep)[0]
                out.append({self.names[j]: round(float(row[j]), 4) for j in idx if self.cats[j] in (0, 4)})
            if progress:
                progress(min(i + self.batch, len(paths)), len(paths))
        return out


# ------------------------------------------------------------------ 태그 캐시
class TagCache:
    def __init__(self, repo: str):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.path = CACHE_DIR / f"tags_{repo.replace('/', '__')}.jsonl"
        self.d = {}
        if self.path.exists():
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        self.d[r["k"]] = r["t"]
                    except Exception:
                        pass

    @staticmethod
    def key(p: Path):
        st = p.stat()
        return f"{p}|{int(st.st_mtime)}|{st.st_size}"

    def get(self, p):
        return self.d.get(self.key(p))

    def put_many(self, pairs):
        with open(self.path, "a", encoding="utf-8") as f:
            for p, t in pairs:
                k = self.key(p)
                self.d[k] = t
                f.write(json.dumps({"k": k, "t": t}, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ 판정
def scene_lookup(lib: dict):
    """씬 이름 → [(그룹 이름, 씬 프롬프트)]. 이름이 같은 씬이 여러 그룹에 있을 수 있다."""
    groups = {g["id"]: g.get("name", "") for g in lib.get("scene_groups") or []}
    m: dict[str, list] = {}
    for s in lib.get("scenes") or []:
        m.setdefault(s.get("name") or "", []).append((groups.get(s.get("group_id"), ""), s.get("prompt") or ""))
    return m


def resolve_scene(name, item_prompt, lookup):
    """이미지 프롬프트에 가장 많이 들어 있는 같은 이름의 씬을 고른다 → (그룹, 씬 태그)."""
    cands = lookup.get(name) or []
    if not cands:
        return "", {}
    ip = set(parse_prompt_tags(item_prompt or ""))
    best, best_s = cands[0], -1
    for g, pr in cands:
        t = parse_prompt_tags(pr)
        s = len(set(t) & ip) / max(1, len(t))
        if s > best_s:
            best, best_s = (g, pr), s
    return best[0], parse_prompt_tags(best[1])


CHILD_PROMPT_WORDS = ("loli", "shota", "child", "kid", "aged_down", "toddler", "young_girl", "young_boy",
                      "little_girl", "little_boy", "elementary_school", "middle_school")


def evaluate(tags: dict, scene_tags: dict, characters, cfg: dict, vocab=None, prompt_tags=None):
    """이미지 하나 판정 → (탈락 사유 목록, 점수, 설명).
    prompt_tags: 이 이미지 실제 프롬프트의 태그. 프롬프트에 일부러 넣은 태그는 금지·감점하지 않는다."""
    th = float(cfg["태그_인식_기준"])
    prompt_tags = prompt_tags or {}
    intended = set(scene_tags) | set(prompt_tags)
    reasons = []
    for t in CHILD_TAGS:
        if tags.get(t, 0) >= CHILD_THRESHOLD:
            reasons.append(f"어려 보임({t} {tags[t]:.2f})")
    kid_words = [t for t in prompt_tags if any(w in t for w in CHILD_PROMPT_WORDS)]
    if kid_words:
        reasons.append(f"어려 보임(프롬프트: {', '.join(kid_words[:3])})")
    for t, why in (cfg["공통_금지_태그"] or {}).items():
        if t in intended:
            continue
        if tags.get(t, 0) >= th:
            reasons.append(f"{why or t}({t} {tags[t]:.2f})")
    req_scores = []
    for ch in characters or []:
        rule = (cfg["캐릭터별"] or {}).get(ch)
        if not isinstance(rule, dict):
            continue
        need = rule.get("필수_태그") or []
        if need:
            best = max((tags.get(t, 0) for t in need), default=0)
            req_scores.append(best)
            if best < th:
                reasons.append(f"{ch}: 필수 태그 없음({', '.join(need)})")
        forb = rule.get("금지_태그") or {}
        if isinstance(forb, list):
            forb = {t: t for t in forb}
        for t, why in forb.items():
            if tags.get(t, 0) >= th:
                reasons.append(f"{ch}: {why or t}({t} {tags[t]:.2f})")
    # 표정(씬) 점수: 씬 프롬프트 태그의 태거 확률 가중 평균
    st = {t: w for t, w in scene_tags.items() if (vocab is None or t in vocab)}
    if st:
        match = sum(tags.get(t, 0) * w for t, w in st.items()) / sum(st.values())
    else:
        match = 0.5
    pen = 0.0
    pen_notes = []
    for t, w in (cfg["공통_감점_태그"] or {}).items():
        if t in intended:
            continue
        p = tags.get(t, 0)
        if p >= th:
            pen += float(w) * p
            pen_notes.append(t)
    bonus = 0.1 * (sum(req_scores) / len(req_scores)) if req_scores else 0.0
    score = match + bonus - pen
    top = sorted(((t, tags.get(t, 0)) for t in st), key=lambda x: -x[1])[:6]
    note = {"표정": round(match, 3), "감점": pen_notes, "씬태그": top}
    return reasons, round(score, 4), note


def cosine(a: dict, b: dict):
    keys = set(a) | set(b)
    if not keys:
        return 0.0
    dot = sum(a.get(k, 0) * b.get(k, 0) for k in keys)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def choose(cands, need, sim_th):
    """점수 순으로 고르되, 이미 고른 것과 너무 비슷하면 건너뛴다. 모자라면 비슷한 것도 채운다."""
    order = sorted(cands, key=lambda c: -c["score"])
    picked = []
    for c in order:
        if len(picked) >= need:
            break
        if all(cosine(c["tags"], p["tags"]) < sim_th for p in picked):
            picked.append(c)
    for c in order:
        if len(picked) >= need:
            break
        if c not in picked:
            c["note"]["비슷함"] = True
            picked.append(c)
    return picked


# ------------------------------------------------------------------ 보고서
def write_report(results, out_dir: Path, dry: bool, app_links: bool = False) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    p = REPORT_DIR / f"{stamp}{'_미리보기' if dry else ''}.html"

    def img(c, label, cls):
        # 앱 버튼에서 열 때는 앱의 썸네일 주소, 더블클릭으로 열 때는 파일 경로
        src = ("/thumbs/" + urllib.parse.quote(c["path"].replace("\\", "/"))) if app_links \
            else (out_dir / c["path"]).resolve().as_uri()
        tip = html.escape(json.dumps(c["note"], ensure_ascii=False))
        return (f'<figure class="{cls}" title="{tip}"><img loading="lazy" src="{src}">'
                f'<figcaption>{html.escape(label)}</figcaption></figure>')

    parts = [f"""<!doctype html><meta charset="utf-8"><title>자동 선별 결과 {stamp}</title>
<style>body{{font-family:'Malgun Gothic',sans-serif;background:#111;color:#ddd;margin:16px}}
h2{{margin:28px 0 6px;font-size:18px}} .meta{{color:#999;font-size:13px}}
.row{{display:flex;flex-wrap:wrap;gap:8px;margin:6px 0}}
figure{{margin:0;width:180px}} img{{width:180px;height:180px;object-fit:cover;border-radius:6px;border:3px solid #333}}
.pick img{{border-color:#f5c518}} .rej img{{border-color:#c0392b;opacity:.75}} .rest img{{opacity:.6}}
figcaption{{font-size:11px;line-height:1.3;word-break:break-all}} details{{margin:4px 0}}</style>
<h1>자동 선별 결과 {'(미리보기 — 앱에는 표시 안 함)' if dry else ''}</h1>
<p class="meta">노란 테두리 = ★선별, 빨간 테두리 = 규칙 탈락. 이미지에 마우스를 올리면 판정 근거가 보여요.</p>"""]
    for r in results:
        parts.append(f'<h2>{html.escape(r["scene"])} <span class="meta">{html.escape(r["group"])} · 미분류 {r["n"]}장 · '
                     f'기존 ★{r["existing"]} · 이번 ★{len(r["picks"])} · 탈락 {len(r["rejects"])}</span></h2>')
        if r.get("short"):
            parts.append(f'<p class="meta">⚠ 규칙을 통과한 이미지가 모자라서 {len(r["picks"])}장만 골랐어요.</p>')
        parts.append('<div class="row">' + "".join(
            img(c, f'★ {c["score"]:.2f} ' + ("(비슷한 컷)" if c["note"].get("비슷함") else ""), "pick") for c in r["picks"]) + "</div>")
        if r["rejects"]:
            parts.append(f'<details><summary>탈락 {len(r["rejects"])}장</summary><div class="row">' + "".join(
                img(c, " / ".join(c["reasons"]), "rej") for c in r["rejects"]) + "</div></details>")
        if r["rest"]:
            parts.append(f'<details><summary>나머지 {len(r["rest"])}장(점수순)</summary><div class="row">' + "".join(
                img(c, f'{c["score"]:.2f}', "rest") for c in sorted(r["rest"], key=lambda c: -c["score"])) + "</div></details>")
    p.write_text("\n".join(parts), encoding="utf-8")
    return p


# ------------------------------------------------------------------ 실행
def run(args):
    cfg = load_config()
    app = App()
    app.connect()
    gal = app.gallery()
    lib = app.library()
    lookup = scene_lookup(lib)
    items = gal.get("items") or []

    # 씬별로 묶기
    by_scene: dict[str, list] = {}
    for it in items:
        sc = it.get("scene")
        if not sc:
            continue
        by_scene.setdefault(sc, []).append(it)
    for t in (getattr(args, "ban", None) or []):
        cfg["공통_금지_태그"] = dict(cfg["공통_금지_태그"] or {})
        cfg["공통_금지_태그"].setdefault(t, "지시로 뺌(" + t + ")")
    want = set(args.scene or [])
    groups_in = set(getattr(args, "group", None) or cfg["대상_씬그룹"] or [])
    groups_out = set(cfg["제외_씬그룹"] or [])
    target = int(args.count or cfg["씬마다_선별_장수"])

    jobs = []
    for sc, its in sorted(by_scene.items()):
        if want and sc not in want:
            continue
        none = [i for i in its if i.get("status") == "none"]
        if not none:
            continue
        g, stags = resolve_scene(sc, none[0].get("prompt"), lookup)
        if groups_in and g not in groups_in:
            continue
        if g in groups_out:
            continue
        existing = sum(1 for i in its if i.get("status") == "pick")
        jobs.append((sc, g, stags, none, existing))
    if not jobs:
        log("미분류 이미지가 있는 씬이 없어요. 할 일이 없습니다.")
        return
    total = sum(len(j[3]) for j in jobs)
    log(f"대상: 씬 {len(jobs)}개, 미분류 이미지 {total}장 (씬마다 ★{target}장까지)")

    # 태깅(캐시 우선)
    cache = TagCache(cfg["모델"])
    paths = {}
    todo = []
    for _, _, _, none, _ in jobs:
        for it in none:
            p = (app.output_dir / it["path"]).resolve()
            paths[it["rel"]] = p
            if p.exists() and cache.get(p) is None:
                todo.append(p)
    tagger = None
    vocab = None
    if todo:
        log(f"태그 인식 중: {len(todo)}장 (처음 한 번만, 다음부터는 저장된 결과를 씀)")
        tagger = Tagger(cfg["모델"], cfg["배치_크기"])
        log(f"  장치: {tagger.device.upper()}")
        t0 = time.time()

        def prog(i, n):
            if i == n or i % (tagger.batch * 5) == 0:
                log(f"  {i}/{n}  ({time.time() - t0:.0f}초)")
        res = tagger.tag(todo, progress=prog)
        cache.put_many(zip(todo, res))
        vocab = tagger.vocab
    else:
        _, _, _, tags_p = model_paths(cfg["모델"])
        if tags_p.exists():
            import csv
            with open(tags_p, encoding="utf-8") as f:
                vocab = {r["name"] for r in csv.DictReader(f)}

    # 설정에 적은 태그 중 태거가 모르는 것 알려 주기
    if vocab:
        unknown = [t for t in list(cfg["공통_금지_태그"]) + list(cfg["공통_감점_태그"]) if t not in vocab]
        for rule in (cfg["캐릭터별"] or {}).values():
            if isinstance(rule, dict):
                f = rule.get("금지_태그") or []
                unknown += [t for t in (rule.get("필수_태그") or []) + list(f if isinstance(f, list) else f.keys()) if t not in vocab]
        if unknown:
            log(f"[알림] 설정의 이 태그들은 태거가 모르는 이름이라 무시돼요: {', '.join(sorted(set(unknown)))}")

    results = []
    pick_rels, rej_rels, rest_rels = [], [], []
    for sc, g, stags, none, existing in jobs:
        need = max(0, target - existing)
        cands, rejects = [], []
        for it in none:
            p = paths[it["rel"]]
            if not p.exists():
                continue
            tags = cache.get(p) or {}
            reasons, score, note = evaluate(tags, stags, it.get("characters"), cfg, vocab,
                                            parse_prompt_tags(it.get("prompt") or ""))
            c = {"rel": it["rel"], "path": it["path"], "tags": tags, "score": score, "note": note, "reasons": reasons}
            (rejects if reasons else cands).append(c)
        picks = choose(cands, need, float(cfg["비슷한컷_기준"])) if need else []
        rest = [c for c in cands if c not in picks]
        results.append({"scene": sc, "group": g, "n": len(none), "existing": existing, "picks": picks,
                        "rejects": rejects, "rest": rest, "short": len(picks) < need})
        pick_rels += [c["rel"] for c in picks]
        rej_rels += [c["rel"] for c in rejects]
        rest_rels += [c["rel"] for c in rest]
        log(f"  {sc:>12} [{g}] 미분류 {len(none):>3} → ★{len(picks)} 탈락 {len(rejects)}"
            + ("  (통과 이미지 부족)" if len(picks) < need else ""))

    dry = bool(args.dry_run)
    if not dry:
        n1 = app.curate(pick_rels, "pick")
        n2 = app.curate(rej_rels, "reject") if cfg["규칙위반_제외표시"] else 0
        n3 = app.curate(rest_rels, "reject") if cfg["나머지_제외표시"] else 0
        log(f"앱에 표시했어요: ★선별 {n1}장, ✕제외 {n2 + n3}장. 선별 갤러리를 새로고침하면 보여요.")
    else:
        log("미리보기라서 앱에는 아무것도 표시하지 않았어요.")
    rp = write_report(results, app.output_dir, dry, bool(getattr(args, "app_report", False)))
    log(f"결과 보고서: {rp}")
    if not args.no_open:
        try:
            os.startfile(str(rp))  # type: ignore[attr-defined]
        except Exception:
            pass


def setup(args):
    cfg = load_config()
    log(f"태거 모델 준비: {cfg['모델']}")
    download_model(cfg["모델"])
    log("모델 불러오기 확인 중…")
    t = Tagger(cfg["모델"], 1)
    log(f"  완료. 장치: {t.device.upper()}, 태그 {len(t.names):,}개")


def main():
    ap = argparse.ArgumentParser(description="로컬 이미지 스튜디오 자동 선별")
    ap.add_argument("--setup", action="store_true", help="태거 모델 내려받기·확인")
    ap.add_argument("--dry-run", action="store_true", help="앱에 표시하지 않고 보고서만 만들기")
    ap.add_argument("--scene", nargs="*", help="이 씬만 (예: --scene 001 014)")
    ap.add_argument("--count", type=int, help="씬마다 고를 장수(설정보다 우선)")
    ap.add_argument("--group", nargs="*", help="이 씬 그룹만(설정의 대상_씬그룹보다 우선, 이번 실행만)")
    ap.add_argument("--ban", nargs="*", help="이번 실행에만 더할 금지 태그(예: bad_hands fewer_digits)")
    ap.add_argument("--no-open", action="store_true", help="보고서를 자동으로 열지 않음")
    ap.add_argument("--app-report", action="store_true", help="보고서 이미지를 앱 썸네일 주소로(앱 버튼용)")
    args = ap.parse_args()
    setup(args) if args.setup else run(args)


if __name__ == "__main__":
    main()
