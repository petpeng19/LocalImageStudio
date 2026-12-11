# -*- coding: utf-8 -*-
"""LocalImageStudio 서버 (표준 라이브러리 HTTP + 내부 엔진 ComfyUI 관리).

- 접속은 127.0.0.1 로만 받는다. 공개 공유 링크를 만들지 않는다.
- 중복 실행 시 새 서버를 띄우지 않고 기존 창을 연다.
- 종료 시 이 앱이 시작한 프로세스(작업 개체에 묶인 ComfyUI)만 정리한다.
"""
import io
import json
import mimetypes
import os
import shutil
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import library  # noqa: E402
import auto_curate_api  # noqa: E402  선별 갤러리 '자동 선별' 버튼
import loras  # noqa: E402
import nukki  # noqa: E402  선별 갤러리 '누끼 따기'
import censor_auto  # noqa: E402  선별 갤러리 '자동 검열'
import detailer  # noqa: E402  얼굴·손 후보정(생성 옵션·선별 갤러리)
import llm  # noqa: E402  ☰ → 로컬 LLM 추가 다운로드
import imgmodels  # noqa: E402  ☰ → 이미지 모델 받기·지우기
import llm_run  # noqa: E402  LLM 도우미(llama-server 켜기·지시)
import llm_plan  # noqa: E402  LLM 명령줄(지시 → 할 일 계획)
import llm_chat  # noqa: E402  LLM 채팅 탭(대화 저장·장기 기억)
import llm_tags  # noqa: E402  LLM 이 쓴 프롬프트를 단부루 태그 목록에 맞추기
import llm_terms  # noqa: E402  한국어 낱말 → 단부루 태그 풀이
import llm_learn  # noqa: E402  내 라이브러리·생성 기록에서 비슷한 씬·자주 쓰는 태그
llm_tags.usage_fn = llm_learn.usage
import trainer  # noqa: E402
library.lora_set_restore()  # 마지막으로 고른 LoRA 데이터셋 폴더
import winutil  # noqa: E402
import workflows  # noqa: E402
from comfy import PROFILES, ComfyProcess, find_free_port, port_free  # noqa: E402
from jobs import JobManager  # noqa: E402
from lis_paths import (APP_NAME, APP_VERSION, COMFY_DIR, DATA_DIR, DEFAULT_APP_PORT, INSTANCE_FILE,  # noqa: E402
                       LOCK_FILE, LOGS_DIR, MODELS_DIR, OUTPUT_DIR, ROOT, RUN_DIR, SETTINGS_FILE, STATIC_DIR,
                       UPLOADS_DIR)

TOKEN = uuid.uuid4().hex
STATE = {"comfy": None, "jobs": None, "port": None, "started": time.time(), "shutdown": False}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def load_settings():
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"profile": "default"}


def save_settings(s):
    SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def store_upload(data, orig_name):
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:
        raise ValueError("이미지로 인식할 수 없는 파일입니다(PNG/JPG/WebP 지원).")
    uid = uuid.uuid4().hex[:16]
    # 알파 채널은 RGB 로 합성하지 않고 PNG 로 보존(LoadImage 가 마스크로 분리)
    fmt_ok = im.mode in ("RGB", "RGBA", "L")
    if not fmt_ok:
        im = im.convert("RGBA" if "A" in im.mode else "RGB")
    path = UPLOADS_DIR / f"{uid}.png"
    im.save(path, "PNG")
    thumb = UPLOADS_DIR / f"{uid}_thumb.jpg"
    t = im.convert("RGB")
    t.thumbnail((320, 320))
    t.save(thumb, "JPEG", quality=85)
    return {"id": path.name, "url": f"/uploads/{path.name}", "thumb": f"/uploads/{thumb.name}",
            "width": im.size[0], "height": im.size[1], "orig_name": orig_name}


def memory_status():
    g = winutil.NVML.memory()
    m = winutil.system_memory()
    c = STATE["comfy"]
    pm = winutil.process_memory(c.pid) if c and c.pid else {}
    return {"vram_used": g.get("vram_used"), "vram_total": g.get("vram_total"), "gpu_util": g.get("gpu_util"),
            "ram_used": m.get("ram_used"), "ram_total": m.get("ram_total"),
            "commit_total": m.get("commit_total"), "commit_limit": m.get("commit_limit"),
            "engine_rss": pm.get("rss"), "engine_private": pm.get("private"),
            "external": NET_WATCH.snapshot()}


class NetWatch:
    """앱 서버·내부 엔진 프로세스의 외부(127.0.0.1 이외) 연결을 2초마다 확인하고 기록한다."""

    def __init__(self):
        self.current = []
        self.seen = {}
        self.checked = 0
        self.lock = threading.Lock()

    def loop(self):
        while not STATE["shutdown"]:
            c = STATE["comfy"]
            conns = winutil.external_connections([os.getpid(), c.pid if c else None])
            with self.lock:
                self.checked += 1
                self.current = conns or []
                for x in self.current:
                    if x["remote"] not in self.seen:
                        self.seen[x["remote"]] = time.strftime("%H:%M:%S")
                        try:
                            with open(LOGS_DIR / "external_connections.log", "a", encoding="utf-8") as f:
                                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} pid={x['pid']} {x.get('name', '')} {x['remote']} {x['status']}\n")
                        except Exception:
                            pass
            time.sleep(2)

    def snapshot(self):
        with self.lock:
            return {"current": self.current, "seen": self.seen, "checks": self.checked}


NET_WATCH = NetWatch()


def model_files_status():
    out = {}
    for fam, f in workflows.CONFIG["families"].items():
        items = {}
        for vk, v in f["variants"].items():
            items[f"diffusion_models/{v['unet']}"] = (MODELS_DIR / "diffusion_models" / v["unet"]).exists()
        items[f"text_encoders/{f['text_encoder']}"] = (MODELS_DIR / "text_encoders" / f["text_encoder"]).exists()
        items[f"vae/{f['vae']}"] = (MODELS_DIR / "vae" / f["vae"]).exists()
        if fam == "krea2":
            items["loras/krea2_style_reference.safetensors"] = (MODELS_DIR / "loras" /
                                                                "krea2_style_reference.safetensors").exists()
        out[fam] = items
    return out


def model_missing(p):
    """고른 모델·변형의 파일이 없으면 안내 문구, 다 있으면 None."""
    fam = (p or {}).get("family")
    f = workflows.CONFIG["families"].get(fam)
    im = STATE.get("imgmodels")
    if not f or not im:
        return None
    var = p.get("variant") or next(iter(f["variants"]))
    if var not in f["variants"]:
        return None
    miss = im.missing(fam, var)
    if not miss and p.get("mode") not in ("inpaint", "edit") and detailer.norm_opts(p.get("detailer")):
        if not detailer.model_ready():
            return ("얼굴·손 후보정을 켰는데 찾기 모델을 아직 받지 않았습니다. ☰ → '이미지 모델 받기·지우기' 에서 "
                    "'얼굴·손 보정'을 받거나, 생성 파라미터의 후보정을 끄세요.")
        if detailer.runtime_error():
            return "얼굴·손 후보정에 쓰는 실행 패키지(onnxruntime)를 쓸 수 없습니다. 설치.bat 을 다시 실행하거나 후보정을 끄세요."
    assist = p.get("prompt_assist") or "none"
    if not miss and (assist == "translate" or (assist == "krea_enhance" and fam == "krea2")) \
            and not (MODELS_DIR / workflows.ASSIST_ENCODER).is_file():
        return ("프롬프트 도우미(영어로 번역·보강)는 Krea 2 의 텍스트 인코더를 씁니다. ☰ → '이미지 모델 받기·지우기' 에서 "
                "Krea 2 를 받거나, 생성 파라미터의 프롬프트 도우미를 '사용 안 함'으로 바꾸세요.")
    if not miss:
        return None
    return (f"{f['label']} {f['variants'][var]['label'].split(' — ')[0]} 모델 파일을 받지 않았습니다({', '.join(miss)}). "
            "☰ → '이미지 모델 받기·지우기' 에서 받은 뒤 다시 시도하세요.")


def detail_status():
    return {"model_ready": detailer.model_ready(), "runtime_error": detailer.runtime_error(),
            "kinds": [{"id": k, "label": v["label"], "src": v["src"]} for k, v in detailer.KINDS.items()],
            "defaults": detailer.DEFAULTS, "family": detailer.FAMILY}


DETAIL_MAX = 5000


def detail_submit(b):
    """선별 갤러리 '얼굴·손 보정': 고른 그림마다 그 그림을 만든 설정(모델·프롬프트·LoRA·시드)으로 보정 작업을 대기열에 넣는다."""
    o = detailer.norm_opts(b.get("opts"))
    if not o:
        raise ValueError("얼굴과 손 가운데 하나 이상 고르세요")
    if not detailer.model_ready():
        raise detailer.NeedModel("얼굴·손 보정 찾기 모델이 아직 없습니다. ☰ → 이미지 모델 받기·지우기 에서 '얼굴·손 보정'을 받으세요")
    if detailer.runtime_error():
        raise ValueError("실행 패키지(onnxruntime)를 쓸 수 없습니다: " + detailer.runtime_error())
    rels = b.get("rels")
    if not isinstance(rels, list) or not rels or not all(isinstance(r, str) and r for r in rels):
        raise ValueError("보정할 이미지를 고르세요")
    if len(rels) > DETAIL_MAX:
        raise ValueError(f"한 번에 {DETAIL_MAX}장까지 넣을 수 있습니다")
    cur = library.cur_view()
    by_rel = {}
    for h in STATE["jobs"].history:
        if h.get("status") == "done":
            for x in h.get("outputs") or []:
                if x.get("rel"):
                    by_rel[x["rel"]] = h
    prio = bool(b.get("priority"))
    move = b.get("move_status") is True
    jobs, skipped, errors = [], [], []
    for rel in dict.fromkeys(rels):
        h = by_rel.get(rel)
        if not h:
            skipped.append({"rel": rel, "why": "만든 기록이 없음"})
            continue
        p0 = h.get("params") or {}
        if p0.get("censor_of") or p0.get("nukki_of"):
            skipped.append({"rel": rel, "why": "검열본·누끼는 보정하지 않음"})
            continue
        if p0.get("mode") == "edit":
            skipped.append({"rel": rel, "why": "편집 모드 그림은 프롬프트가 지시문이라 보정하지 않음"})
            continue
        try:
            f = OUTPUT_DIR / library.resolve_rel(rel, cur)
            f.resolve().relative_to(OUTPUT_DIR.resolve())
        except Exception:  # noqa: BLE001
            skipped.append({"rel": rel, "why": "출력 폴더 밖"})
            continue
        if not f.is_file():
            skipped.append({"rel": rel, "why": "파일 없음"})
            continue
        eff = h.get("effective") or {}
        p = {k: v for k, v in p0.items() if k not in (
            "refs", "refs_info", "mask", "mask_file", "anima_ref_file", "anima_refs", "char_refs", "detailer", "detail_src",
            "detail_src_file", "detail_move", "export", "priority", "count")}
        p["prompt_assist"] = "none"
        if not p.get("assisted_prompt") and (h.get("assist") or {}).get("result"):
            p["assisted_prompt"] = h["assist"]["result"]
        p["mode"] = "t2i"
        p["random_seed"] = False
        p["seed"] = eff.get("seed") if eff.get("seed") is not None else p0.get("seed")
        if eff.get("prompt_effective") and not p.get("prompt"):
            p["prompt"] = eff["prompt_effective"]
        p.update(detailer=o, detail_src=rel, detail_src_file=str(f), detail_move=move)
        miss = model_missing(p)
        if miss:
            errors.append({"rel": rel, "error": miss})
            continue
        try:
            j = STATE["jobs"].submit(p, front=len(jobs) if prio else None)
        except workflows.ParamError as e:
            errors.append({"rel": rel, "error": str(e)})
            continue
        jobs.append(j["id"])
    return {"queued": len(jobs), "jobs": jobs, "skipped": skipped[:200], "n_skipped": len(skipped),
            "errors": errors[:50], "n_errors": len(errors)}


THUMB_DIR = DATA_DIR / "thumbs"


def thumb_for(rel):
    """출력 이미지의 미리보기(JPEG 384px)를 data/thumbs 에 만들어 경로를 돌려준다."""
    from PIL import Image
    src = (OUTPUT_DIR / rel)
    if not src.exists():
        return None
    dst = THUMB_DIR / (rel + ".jpg")
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            # 투명 배경(누끼)은 그대로 RGB 로 바꾸면 지워진 배경이 다시 보이므로 체크무늬 위에 얹는다
            im = im.convert("RGBA")
            im.thumbnail((384, 384))
            bg = Image.new("RGB", im.size, (236, 236, 236))
            tile = Image.new("RGB", (12, 12), (200, 200, 200))
            for y in range(0, im.size[1], 24):
                for x in range(0, im.size[0], 24):
                    bg.paste(tile, (x, y)); bg.paste(tile, (x + 12, y + 12))
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        else:
            im = im.convert("RGB")
            im.thumbnail((384, 384))
        im.save(dst, "JPEG", quality=82)
    return dst


def apply_compose(body):
    """요청에 프롬프트 라이브러리 선택(compose)이 있으면 서버에서 최종 프롬프트를 조합한다."""
    sel = body.get("compose")
    if not sel:
        return body
    fam = body.get("family")
    c = library.compose(fam, sel, escape_parens=bool(body.get("escape_parens")))
    body["prompt"] = c["prompt"]
    body["negative"] = c["negative"]
    body["compose_info"] = c
    regional = fam == "anima" and bool(c.get("regions"))
    if regional:
        body["region_prompts"] = c["regions"]
    # 캐릭터 전용 LoRA: 영역 나누기 중이면 그 캐릭터 영역에만(workflows 가 hook 으로), 아니면 그림 전체에
    add = ([x for x in c.get("char_loras") or []] if not regional else []) + [x for x in c.get("scene_loras") or [] if not x.get("target")]
    if add:
        have = {str(x.get("file")) for x in (body.get("loras") or []) if isinstance(x, dict)}
        body["loras"] = list(body.get("loras") or []) + [
            {"file": x["file"], "weight": x["weight"]} for x in add if x["file"] not in have]
    if fam == "anima" and c.get("char_refs") and not body.get("no_char_refs"):
        body["char_refs"] = [x["id"] for x in c["char_refs"]]
    return body


def _visible_outputs(hidden_jobs, deleted):
    """숨기지 않았고 휴지통으로 보내지 않은 (작업, 출력) 목록 — 최신순."""
    for h in reversed(STATE["jobs"].history):
        if h.get("status") != "done" or h.get("id") in hidden_jobs:
            continue
        for o in h.get("outputs") or []:
            if o.get("rel") and o["rel"] not in deleted:
                yield h, o


def gallery_items(qs):
    cur = library.cur_view()
    hidden_jobs, deleted = library.hidden_sets(cur)
    status = (qs.get("status") or ["all"])[0]
    fam = (qs.get("family") or [""])[0]
    scene = (qs.get("scene") or [""])[0]
    char = (qs.get("char") or [""])[0]
    text = (qs.get("q") or [""])[0].strip().lower()
    # 목록에는 기본으로 프롬프트를 싣지 않는다(이미지가 수천 장이면 응답이 수 MB 가 되어 화면이 느려짐). full=1 이면 싣는다
    full = (qs.get("full") or ["0"])[0] == "1"
    # hidden=1 이면 갤러리에서 숨긴 이미지만, 아니면 숨긴 이미지는 빼고 보여 준다
    ghid = library.gal_hidden(cur)
    show_hidden = (qs.get("hidden") or ["0"])[0] == "1"
    n_hidden = 0
    items = []
    counts = {"pick": 0, "hold": 0, "reject": 0, "none": 0, "lora": 0}
    scene_counts = {}
    char_counts = {}
    lora_set = library.lora_names()
    for h, o in _visible_outputs(hidden_jobs, deleted):
        p = h.get("params") or {}
        ci = p.get("compose_info") or {}
        rel = o.get("rel")
        is_h = rel in ghid
        n_hidden += is_h
        if is_h != show_hidden:
            continue
        st = (cur["items"].get(rel) or {}).get("status", "none")
        counts[st] = counts.get(st, 0) + 1
        in_lora = Path(library.resolve_rel(rel, cur)).name.lower() in lora_set
        counts["lora"] += in_lora
        if fam and p.get("family") != fam:
            continue
        ck = _char_group(ci.get("characters"))
        char_counts[ck] = char_counts.get(ck, 0) + 1
        if char and ck != char:
            continue
        sk = ci.get("scene") or "__none__"
        sc = scene_counts.setdefault(sk, {"total": 0, "pick": 0, "hold": 0, "reject": 0, "none": 0})
        sc["total"] += 1
        sc[st] = sc.get(st, 0) + 1
        if status == "lora":
            if not in_lora:
                continue
        elif status != "all" and st != status:
            continue
        if scene and sk != scene:
            continue
        eff = h.get("effective") or {}
        if text and text not in (eff.get("prompt_effective") or "").lower() and text not in (ci.get("scene") or "").lower() \
                and not any(text in (c or "").lower() for c in ci.get("characters") or []):
            continue
        items.append({"rel": rel, "path": library.resolve_rel(rel, cur), "status": st, "job": h.get("id"),
                      "family": p.get("family"), "variant": p.get("variant"), "mode": p.get("mode"),
                      "seed": eff.get("seed"), "scene": ci.get("scene"), "characters": ci.get("characters"),
                      "fixed": ci.get("fixed"), "created": h.get("finished"), "size": [eff.get("width"), eff.get("height")],
                      **({"prompt": eff.get("prompt_effective"),
                          "negative": eff.get("negative_effective") or p.get("negative") or ""} if full else {}),
                      "steps": eff.get("steps"), "cfg": eff.get("cfg"), "sampler": eff.get("sampler"),
                      "scheduler": eff.get("scheduler"), "inpaint": bool(p.get("mode") == "inpaint"), "lora": in_lora,
                      "censor": bool(p.get("censor_of")), "nukki": bool(p.get("nukki_of")), "char": ck,
                      "detail": bool(p.get("detail_src"))})
    scenes = sorted(k for k in scene_counts if k != "__none__")
    chars = sorted(char_counts, key=lambda k: (k == "캐릭터 없음", k))
    return {"items": items, "counts": counts, "scenes": scenes, "scene_counts": scene_counts,
            "chars": chars, "char_counts": char_counts,
            "hidden_jobs": len(hidden_jobs), "deleted": len(deleted), "gal_hidden": n_hidden}


def _char_group(chars):
    """캐릭터별 ZIP 묶음 이름: '{{user}}' 는 빼고, '아리(옷X)' 처럼 괄호로 붙인 옷·버전 표기는 떼서 같은 캐릭터로 묶는다.
    캐릭터가 여럿이면 '이름A+이름B'."""
    import re as _re
    names = []
    for c in chars or []:
        n = _re.sub(r"\s*[(（\[][^)）\]]*[)）\]]\s*$", "", str(c or "")).strip()
        if not n or n.startswith("{{"):
            continue
        if n not in names:
            names.append(n)
    return "+".join(sorted(names)) or "캐릭터 없음"


def llm_tagfix(R, prompts=None, acts=None, instruction="", notes=None, ask=True):
    """LLM 이 쓴 프롬프트를 단부루 태그 목록에 맞춘다(llm_tags). 별칭·어순은 바로 고치고, 목록에 없는 말은
    실제 태그 후보를 LLM 에게 주고 그 안에서 고르게 한다. 잘못되면 원래 것을 그대로 둔다(이 일 때문에 계획·답이 깨지면 안 된다).
    → {"res": [{"prompt", "changed", "unknown"}…](prompts 를 줬을 때), "sec": LLM 에 쓴 초, "asked": 물은 태그 수}"""
    used = {"sec": 0.0}

    def complete(msgs, fmt):
        r = R.complete(msgs, max_tokens=500, temperature=0.0, response_format=fmt)
        used["sec"] += r.get("sec") or 0
        return r["text"]

    out = {"res": None, "sec": 0, "asked": 0}
    try:
        keep, said = llm_tags.keep_tags(library.load()), llm_tags.notes_text(notes)
        go = complete if ask and R.status().get("state") == "ready" else None   # 모델이 꺼져 있으면 바로 고칠 수 있는 것만
        if acts is not None:
            out["asked"] = llm_tags.fix_actions(acts, go, instruction, keep, said)
        else:
            out["res"], out["asked"] = llm_tags.fix_many(prompts or [], go, instruction, keep, said)
    except Exception as e:   # noqa: BLE001 — 태그 맞추기는 덤이다
        print(f"[llm_tags] 태그 맞추기를 건너뜀: {e!r}", flush=True)
        if acts is None:
            out["res"] = [{"prompt": str(p or ""), "changed": [], "unknown": []} for p in (prompts or [])]
    out["sec"] = round(used["sec"], 1)
    return out


def make_censor(rel, upload, move_status=True):
    """흰색 검열본: 화면에서 흰색으로 칠한 결과(원본과 같은 크기)를 원본 옆에 새 이미지로 저장하고 갤러리에 올린다.
    원본 파일은 건드리지 않는다. move_status 면 원본의 선별 상태를 검열본으로 옮기고 원본은 '제외'로 둔다."""
    from PIL import Image, PngImagePlugin
    import jobs as jobsmod
    jm = STATE["jobs"]
    cur = library.cur_load()
    src_h = next((h for h in reversed(jm.history) if h.get("status") == "done"
                  and any(o.get("rel") == rel for o in h.get("outputs") or [])), None)
    if not src_h:
        raise ValueError("원본 기록을 찾을 수 없습니다")
    src = OUTPUT_DIR / library.resolve_rel(rel, cur)
    if not src.exists():
        raise ValueError("원본 파일이 없습니다")
    up = UPLOADS_DIR / Path(upload or "x").name
    if not upload or not up.exists():
        raise ValueError("칠한 이미지가 올라오지 않았습니다")
    with Image.open(src) as o:
        o.load()
        size, mode, icc = o.size, o.mode, o.info.get("icc_profile")
        text = dict(getattr(o, "text", None) or {})
    with Image.open(up) as u:
        u.load()
        im = u.convert("RGBA" if mode == "RGBA" else "RGB")
    if im.size != size:
        raise ValueError(f"칠한 이미지 크기가 원본과 다릅니다 ({im.size[0]}x{im.size[1]} / 원본 {size[0]}x{size[1]})")
    base = src.stem + "_검열"
    dst, n = src.with_name(base + ".png"), 2
    while dst.exists():
        dst, n = src.with_name(f"{base}_{n}.png"), n + 1
    pi = PngImagePlugin.PngInfo()
    for k, v in text.items():
        pi.add_text(k, v)
    kw = {"pnginfo": pi, "compress_level": jobsmod.PNG_LEVEL}
    if icc:
        kw["icc_profile"] = icc
    im.save(dst, "PNG", **kw)
    try:
        up.unlink()
    except OSError:
        pass
    meta_src = src.with_suffix(".json")
    try:
        meta = json.loads(meta_src.read_text(encoding="utf-8")) if meta_src.exists() else {}
    except Exception:
        meta = {}
    meta["censor_of"] = rel
    dst.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    new_rel = str(dst.relative_to(OUTPUT_DIR)).replace("\\", "/")
    now = time.time()
    params = dict(src_h.get("params") or {})
    params["censor_of"] = {"rel": rel, "job": src_h.get("id")}
    rec = {"id": uuid.uuid4().hex[:12], "status": "done", "created": now, "finished": now,
           "params": params, "effective": src_h.get("effective"),
           "outputs": [{"file": str(dst), "rel": new_rel, "check": jobsmod.image_check(dst), "censor_of": rel}],
           "censor": True}
    with jm.lock:
        jm._append_history(rec)
    st = (cur["items"].get(rel) or {}).get("status", "none")
    moved = False
    if move_status and st != "none":
        library.curate([new_rel], st)
        library.curate([rel], "reject")
        moved = True
    return {"ok": True, "rel": new_rel, "job": rec["id"], "status": st if moved else "none",
            "orig_status": "reject" if moved else st}


def gallery_detail(rel):
    """이미지 하나의 프롬프트·네거티브(크게 보기·인페인트용)."""
    cur = library.cur_view()
    for h in reversed(STATE["jobs"].history):
        for o in h.get("outputs") or []:
            if o.get("rel") == rel:
                eff = h.get("effective") or {}
                p = h.get("params") or {}
                return {"prompt": eff.get("prompt_effective") or "",
                        "negative": eff.get("negative_effective") or p.get("negative") or ""}
    return {"prompt": "", "negative": ""}


def scene_stats():
    """씬 카드용: 씬마다 장수와 대표 썸네일 하나(제외 이미지는 대표로 안 씀). 목록 전체를 보내지 않는다."""
    cur = library.cur_view()
    hidden_jobs, deleted = library.hidden_sets(cur)
    m = {}
    ghid = library.gal_hidden(cur)
    for h, o in _visible_outputs(hidden_jobs, deleted):
        sc = ((h.get("params") or {}).get("compose_info") or {}).get("scene")
        if not sc or o["rel"] in ghid:
            continue
        x = m.setdefault(sc, {"n": 0, "path": None})
        x["n"] += 1
        if not x["path"] and (cur["items"].get(o["rel"]) or {}).get("status", "none") != "reject":
            x["path"] = library.resolve_rel(o["rel"], cur)
    return m


def scene_cleanup_targets(scene, fam="", char=""):
    """씬 정리 대상: 그 씬의 이미지 중 ★선별·보류가 아닌 것(미분류·제외). scene='__all__' 이면 모든 씬."""
    cur = library.cur_view()
    hidden_jobs, deleted = library.hidden_sets(cur)
    out, keep = [], 0
    ghid = library.gal_hidden(cur)  # 갤러리에서 숨긴 이미지는 씬 정리에서도 건드리지 않는다
    for h, o in _visible_outputs(hidden_jobs, deleted):
        if o["rel"] in ghid:
            continue
        p = h.get("params") or {}
        ci = p.get("compose_info") or {}
        key = ci.get("scene") or "__none__"
        if (scene != "__all__" and (key not in scene if isinstance(scene, list) else key != scene)) or (fam and p.get("family") != fam):
            continue
        if char and _char_group(ci.get("characters")) != char:
            continue
        st = (cur["items"].get(o["rel"]) or {}).get("status", "none")
        if st in ("pick", "hold"):
            keep += 1
        else:
            out.append(o["rel"])
    return out, keep


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalImageStudio/1.0"

    def log_message(self, fmt, *args):
        pass

    # -------------------------------------------------------------- helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype=None, cache=False):
        if not path.exists() or not path.is_file():
            return self._json({"error": "파일 없음"}, 404)
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or
                                                  ctype.endswith("javascript") else ""))
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        if path.suffix.lower() == ".zip":
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(path.name))
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, 1024 * 1024)

    def _body(self, limit=64 * 1024 * 1024):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("요청이 너무 큽니다(최대 64MB)")
        return self.rfile.read(n) if n else b""

    def _jbody(self):
        raw = self._body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _llm_talk(self):
        """LLM 채팅 한 번. 머리글을 먼저 보내고 {"state"} → {"d": 글조각}… → {"done"} 또는 {"error"} 를 한 줄씩 보낸다.
        화면이 연결을 끊으면(멈추기) 생성도 멈춘다."""
        b = self._jbody()
        if not isinstance(b, dict):
            return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
        R = STATE["llm_run"]
        try:
            J = STATE["jobs"]
            with J.lock:
                qn, running = len(J.queue), bool(J.current)
            jobs = f"{'생성 중, ' if running else ''}대기 {qn:,}장" if (qn or running) else "비어 있음"
            ctx_size = R.ctx_for(b.get("n_ctx"), bool(b.get("id") and b.get("quant")))
            rp_mode = str(b.get("mode") or "").lower() == "rp"   # 롤플레이 대화: 앱 설명·규칙·장기 기억 없이 캐릭터 설정만 보낸다
            # 추론 단계(끔·최소·중간·높음·최대·커스텀)와 답 길이는 화면에서 고른다. 롤플레이는 생각 없이, 답 분량은 캐릭터 설정을 따른다
            think = None if rp_mode else llm_run.think_spec(b.get("think"), b.get("think_tokens"), ctx_size)
            reserve = think["budget"] + llm_run.THINK_PAD if think else 0
            reply = None
            sampler, temp0, n_mem = None, 0.5, 0
            if rp_mode:
                msgs, info, max_reply = llm_chat.build_rp_messages(b.get("msgs"), b.get("rp"), b.get("sum"), ctx_size, reserve)
                sampler, temp0 = llm_chat.rp_sampler(b.get("rp")), llm_chat.RP_TEMP
            else:
                mem = llm_chat.memory_get()
                n_mem = sum(1 for i in mem["items"] if i.get("on", True)) if mem["use"] else 0
                reply = llm_chat.reply_spec(b.get("reply"), b.get("reply_tokens"), ctx_size, reserve)
                max_reply = reply["tokens"]
                msgs, info = llm_chat.build_messages(b.get("msgs"), library.load(), b.get("ctx"), jobs, mem,
                                                     use_ctx=b.get("use_ctx", True) is not False, max_reply=max_reply,
                                                     ctx_size=ctx_size, summary=b.get("sum"), reserve=reserve,
                                                     reply_level=reply["level"])
                max_reply = info["reply"]   # 이번 말이 안 들어가면 build_messages 가 답 자리를 더 줄인다
            info = {**info, "reply": max_reply, "think": think["budget"] if think else 0}
            if reply and max_reply < reply["asked"]:
                info["reply_asked"] = reply["asked"]   # 문맥이 모자라 답 자리를 줄였다
            if think and "asked" in think and think["asked"] != think["budget"]:
                info["think_asked"] = think["asked"]
        except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
            return self._json({"error": str(e)}, 400)

        class Gone(Exception):
            pass

        def emit(o):
            try:
                self.wfile.write((json.dumps(o, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as e:
                raise Gone() from e

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True
        g = None
        try:
            if b.get("id") and b.get("quant"):
                R.start(str(b["id"]), str(b["quant"]), b.get("build") or None, b.get("n_ctx"))
            if R.status()["state"] == "starting":
                emit({"state": "starting"})
            R.wait_ready()
            emit({"state": "ready", **info, "memory": n_mem, "ctx": R.ctx_for()})
            t = b.get("temperature")
            g = R.stream(msgs, max_tokens=max_reply, think=think, sampler=sampler,
                         temperature=min(1.5, max(0.0, float(t))) if isinstance(t, (int, float)) and not isinstance(t, bool) else temp0)
            for piece in g:
                if isinstance(piece, dict) and "think" in piece:   # 생각 글(답과 따로 보낸다)
                    emit({"t": piece["think"]})
                else:
                    emit({"done": True, **piece} if isinstance(piece, dict) else {"d": piece})
        except Gone:
            pass
        except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
            try:
                emit({"error": str(e)})
            except Gone:
                pass
        finally:
            if g is not None:
                g.close()

    def _local_only(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self._json({"error": "로컬 접속만 허용됩니다"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin:
            oh = urllib.parse.urlparse(origin).hostname
            if oh not in ("127.0.0.1", "localhost"):
                self._json({"error": "다른 사이트에서 온 요청은 거부됩니다"}, 403)
                return False
        return True

    @staticmethod
    def _safe_join(base, rel):
        p = (base / urllib.parse.unquote(rel)).resolve()
        if base.resolve() not in p.parents and p != base.resolve():
            return None
        return p

    # -------------------------------------------------------------- GET
    def do_GET(self):
        if not self._local_only():
            return
        u = urllib.parse.urlparse(self.path)
        path = u.path
        qs = urllib.parse.parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                return self._file(STATIC_DIR / "index.html", "text/html")
            if path.startswith("/static/"):
                p = self._safe_join(STATIC_DIR, path[len("/static/"):])
                return self._file(p) if p else self._json({"error": "잘못된 경로"}, 400)
            if path.startswith("/outputs/"):
                p = self._safe_join(OUTPUT_DIR, path[len("/outputs/"):])
                return self._file(p) if p else self._json({"error": "잘못된 경로"}, 400)
            if path.startswith("/uploads/"):
                p = self._safe_join(UPLOADS_DIR, path[len("/uploads/"):])
                return self._file(p, cache=True) if p else self._json({"error": "잘못된 경로"}, 400)
            if path.startswith("/thumbs/"):
                rel = urllib.parse.unquote(path[len("/thumbs/"):])
                p = self._safe_join(OUTPUT_DIR, rel)
                if not p:
                    return self._json({"error": "잘못된 경로"}, 400)
                t = thumb_for(str(p.relative_to(OUTPUT_DIR.resolve())).replace("\\", "/"))
                return self._file(t, "image/jpeg", cache=True) if t else self._json({"error": "파일 없음"}, 404)
            if path == "/api/library":
                return self._json(library.load())
            if path == "/api/lora_set/summary":
                return self._json(library.lora_summary())
            if path == "/api/nukki/status":
                return self._json(STATE["nukki"].status())
            if path == "/api/censor/auto/status":
                return self._json(STATE["censor_auto"].status())
            if path == "/api/detail/status":
                return self._json(detail_status())
            if path == "/api/imgmodels/status":
                return self._json(STATE["imgmodels"].status())
            if path == "/api/llm/status":
                st = STATE["llm"].status()
                st["run"] = run = STATE["llm_run"].status()
                run["reply_levels"] = llm_chat.reply_levels(run["ctx"] if run["state"] in ("starting", "ready") else run["ctx_want"])
                run["reply_min"] = llm_chat.REPLY_MIN
                run["reply_max"] = max(llm_chat.REPLY_FLOOR, (run["ctx"] if run["state"] in ("starting", "ready") else run["ctx_want"]) - llm_chat.REPLY_KEEP)
                return self._json(st)
            if path == "/api/llm/chats":   # LLM 채팅 탭: 대화 목록, ?id= 이면 그 대화 전체
                cid = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id") or [""])[0]
                try:
                    if cid:
                        return self._json(llm_chat.chat_get(cid))
                    return self._json({"chats": llm_chat.chat_list(), "notice": llm_chat.pop_notice()})
                except LookupError as e:
                    return self._json({"error": str(e)}, 404)
                except RuntimeError as e:
                    return self._json({"error": str(e)}, 503)
            if path == "/api/llm/memory":
                try:
                    return self._json({**llm_chat.memory_get(), "notice": llm_chat.pop_notice()})
                except RuntimeError as e:
                    return self._json({"error": str(e)}, 503)
            if path == "/api/llm/rp_cards":   # 저장해 둔 롤플레이 캐릭터 설정
                try:
                    return self._json({"cards": llm_chat.rp_cards(), "notice": llm_chat.pop_notice()})
                except RuntimeError as e:
                    return self._json({"error": str(e)}, 503)
            if path == "/api/train/status":
                return self._json(trainer.status())
            if path == "/api/loras":
                return self._json(loras.list_loras())
            if path == "/api/tags":
                # 단부루 태그 자동완성 목록(reForge 의 a1111-sd-webui-tagcomplete 에서 복사한 danbooru.csv)
                from lis_paths import DATA_DIR
                return self._file(DATA_DIR / "tags" / "danbooru.csv", "text/csv", cache=True)
            if path == "/api/library/export":
                body = json.dumps(library.export_library(), ensure_ascii=False, indent=1).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" +
                                 urllib.parse.quote(f"로컬이미지스튜디오_라이브러리_{time.strftime('%Y%m%d')}.json"))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/nais3/find":
                return self._json({"candidates": library.find_nais3_backups(ROOT.parent)})
            if path == "/api/gallery":
                return self._json(gallery_items(qs))
            if path == "/api/gallery/detail":
                return self._json(gallery_detail((qs.get("rel") or [""])[0]))
            if path == "/api/gallery/scene_stats":
                return self._json({"scenes": scene_stats()})
            if path == "/api/auto_curate/status":
                return self._json(auto_curate_api.status())
            if path == "/api/auto_curate/report":
                p = auto_curate_api.report_file((qs.get("name") or [""])[0])
                return self._file(p, "text/html") if p else self._json({"error": "보고서 없음"}, 404)
            if path == "/api/health":
                return self._json({"app": APP_NAME, "version": APP_VERSION, "pid": os.getpid(),
                                   "root": str(ROOT)})
            if path == "/api/config":
                return self._json({"config": workflows.public_config(), "profiles":
                                   {k: v["label"] for k, v in PROFILES.items()},
                                   "token": TOKEN, "output_dir": str(OUTPUT_DIR),
                                   "model_files": model_files_status()})
            if path == "/api/status":
                c = STATE["comfy"]
                snap = STATE["jobs"].snapshot()
                if (qs.get("lite") or [""])[0]:   # 덱 등 가벼운 상태 읽기: 대기열은 앞 40개와 개수만(전체는 수 MB)
                    snap["queue_count"] = len(snap["queue"])
                    snap["queue"] = snap["queue"][:40]
                return self._json({"engine": {"state": c.state, "detail": c.state_detail, "port": c.port,
                                              "profile": c.profile, "profile_label": PROFILES[c.profile]["label"],
                                              "ready_seconds": c.ready_seconds, "pid": c.pid,
                                              "restart_count": c.restart_count},
                                   "jobs": snap, "memory": memory_status()})
            if path.startswith("/api/job/"):
                j = STATE["jobs"].get(path.rsplit("/", 1)[-1])
                return self._json(j or {"error": "작업 없음"}, 200 if j else 404)
            if path == "/api/history":
                lim = int((qs.get("limit") or ["60"])[0])
                cur = library.cur_view()
                hidden_jobs, deleted = library.hidden_sets(cur)
                cleared = float(cur.get("history_cleared_at") or 0)
                base = [x for x in STATE["jobs"].history if x.get("status") in ("done", "failed")
                        and not (x.get("status") == "done" and x.get("outputs")
                                 and all(o.get("rel") in deleted for o in x["outputs"]))]
                h = [x for x in base if x.get("id") not in hidden_jobs
                     and float(x.get("finished") or x.get("created") or 0) > cleared]
                hidden_n = len(base) - len(h)
                out = []
                for x in reversed(h[-lim:]):
                    x = json.loads(json.dumps(x, default=str))
                    for o in x.get("outputs") or []:
                        o["rel_current"] = library.resolve_rel(o.get("rel"), cur)
                        o["curation"] = (cur["items"].get(o.get("rel")) or {}).get("status", "none")
                        if isinstance(o.get("export"), dict) and o["export"].get("rel"):
                            o["export"]["rel_current"] = library.resolve_rel(o["export"]["rel"], cur)
                    out.append(x)
                return self._json({"items": out, "hidden_count": hidden_n})
            if path == "/api/engine_log":
                c = STATE["comfy"]
                txt = ""
                if c.log_path and Path(c.log_path).exists():
                    txt = Path(c.log_path).read_text(encoding="utf-8", errors="replace")[-12000:]
                return self._json({"log": txt, "path": str(c.log_path)})
            return self._json({"error": "없는 주소"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    # -------------------------------------------------------------- POST
    def do_POST(self):
        if not self._local_only():
            return
        if self.headers.get("X-LIS-Token") != TOKEN:
            return self._json({"error": "앱 화면에서 보낸 요청이 아닙니다(새로고침 후 다시 시도)"}, 403)
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/upload":
                name = urllib.parse.unquote(self.headers.get("X-Filename") or "image")
                return self._json(store_upload(self._body(), name))
            if path == "/api/upload_path":
                b = self._jbody()
                p = Path((b.get("path") or "").strip().strip('"'))
                if not p.exists() or not p.is_file():
                    return self._json({"error": f"파일이 없습니다: {p}"}, 400)
                if p.suffix.lower() not in IMG_EXT:
                    return self._json({"error": "이미지 파일(PNG/JPG/WebP/BMP)만 불러올 수 있습니다"}, 400)
                info = store_upload(p.read_bytes(), p.name)
                info["source_path"] = str(p)
                return self._json(info)
            if path == "/api/nukki/download":
                if STATE["imgmodels"].busy_with("bgremove"):
                    return self._json({"error": "누끼 모델은 '이미지 모델 받기·지우기' 창에서 이미 받는 중입니다"}, 409)
                return self._json(STATE["nukki"].start_download())
            if path in ("/api/imgmodels/download", "/api/imgmodels/cancel", "/api/imgmodels/delete"):
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                M = STATE["imgmodels"]
                fam = str(b["family"]) if isinstance(b.get("family"), str) and b["family"] else None
                var = b["variant"] if isinstance(b.get("variant"), str) else None
                try:
                    if path == "/api/imgmodels/download":
                        return self._json(M.start(b.get("items") or []))
                    if path == "/api/imgmodels/cancel":
                        if not fam and ("family" in b or "variant" in b):   # 전부 취소는 둘 다 안 적었을 때만
                            return self._json({"error": "취소할 모델을 고르지 않았습니다"}, 400)
                        return self._json(M.cancel(fam, var))
                    if not fam:
                        return self._json({"error": "지울 모델을 고르지 않았습니다"}, 400)
                    return self._json(M.remove(fam, var, dry=bool(b.get("dry"))))
                except (LookupError, RuntimeError, OSError) as e:
                    return self._json({"error": str(e)}, 400)
            if path in ("/api/llm/download", "/api/llm/cancel", "/api/llm/remove"):
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                L = STATE["llm"]
                try:
                    if path == "/api/llm/download":
                        return self._json(L.start(b.get("items") or []))
                    if path == "/api/llm/cancel":
                        return self._json(L.cancel(str(b["id"]) if b.get("id") else None, str(b["quant"]) if b.get("quant") else None))
                    return self._json(L.remove(str(b.get("id") or ""), str(b.get("quant") or "")))
                except (LookupError, RuntimeError, OSError) as e:
                    return self._json({"error": str(e)}, 400)
            if path in ("/api/llm/run", "/api/llm/chat", "/api/llm/plan", "/api/llm/tags"):
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                R = STATE["llm_run"]
                try:
                    if path == "/api/llm/run":
                        act = b.get("action")
                        if act == "start":
                            return self._json(R.start(str(b.get("id") or ""), str(b.get("quant") or ""), b.get("build") or None, b.get("n_ctx")))
                        if act == "stop":
                            return self._json(R.stop("껐습니다"))
                        if act == "idle":
                            return self._json(R.set_idle(b.get("minutes", 10)))
                        return self._json({"error": "없는 동작입니다"}, 400)
                    if path == "/api/llm/tags":   # 프롬프트들을 단부루 목록에 맞춰 돌려준다(채팅의 prompt 블록)
                        ps = b.get("prompts")
                        if not isinstance(ps, list) or len(ps) > 24:
                            return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                        ps = [str(p or "") for p in ps]   # 자르지 않는다(너무 긴 것은 llm_tags 가 손대지 않고 그대로 돌려준다)
                        mem = llm_chat.memory_get()
                        notes = [i["text"] for i in mem["items"] if i.get("on", True)] if mem.get("use") else []
                        f = llm_tagfix(R, prompts=ps, instruction=str(b.get("instruction") or "")[:2000], notes=notes,
                                       ask=b.get("ask") is not False)
                        return self._json({"prompts": f["res"], "sec": f["sec"], "asked": f["asked"]})
                    if path == "/api/llm/plan":   # 명령줄: 계획만 돌려주고 실행은 화면이 확인을 받은 뒤 한다
                        mem = llm_chat.memory_get()   # 장기 기억(켜 둔 것)도 알려 준다 — '낱말 = 태그' 풀이 포함
                        notes = [i["text"] for i in sorted(mem["items"], key=lambda i: (not i.get("pin"), -(i.get("t") or 0)))
                                 if i.get("on", True)] if mem.get("use") else []
                        lib_now = library.load()
                        # 이번 지시와 낱말이 겹치는 기억만(먼저 거르고 20개로 자른다)
                        notes = llm_plan.relevant_notes(notes, f"{b.get('text') or ''} " + " ".join(
                            str(m.get("content") or "")[:300] for m in (b.get("history") or [])[-4:] if isinstance(m, dict) and m.get("role") == "user"), lib_now)[:20]
                        msgs = llm_plan.build_messages(b.get("text"), lib_now, b.get("ctx"), b.get("history"), notes)
                        if b.get("id") and b.get("quant"):
                            R.start(str(b["id"]), str(b["quant"]), b.get("build") or None, b.get("n_ctx"))
                        R.wait_ready()
                        think = b.get("think") if b.get("think") in (True, "low") else False   # 답을 쓰기 전에 지시를 따져 보게 한다(느려짐)
                        r = R.complete(msgs, max_tokens=1200, temperature=0.2, response_format=llm_plan.RESPONSE_FORMAT, think=think)
                        try:
                            acts = llm_plan.parse(r["text"])
                        except RuntimeError:   # 가끔 모양이 깨진다 — 한 번만 다시 쓰게 한다
                            sec = r.get("sec") or 0
                            r = R.complete(msgs, max_tokens=1200, temperature=0.5, response_format=llm_plan.RESPONSE_FORMAT)
                            r["sec"] = round(sec + (r.get("sec") or 0), 1)
                            acts = llm_plan.parse(r["text"])
                        r["actions"] = llm_plan.normalize(acts, b.get("text"), b.get("history"), library.load())
                        if b.get("tagfix") is not False:   # 프롬프트 칸의 태그를 단부루 목록에 맞춘다(고친 것은 카드에 보인다)
                            f = llm_tagfix(R, acts=r["actions"], instruction=str(b.get("text") or ""), notes=notes)
                            r["sec"] = round((r.get("sec") or 0) + f["sec"], 1)
                        r["terms"] = llm_plan.terms_used(b.get("text"), b.get("history"), notes, lib_now)   # 카드에 '이 말은 이 태그로 풀었다' 를 보여 준다
                        r["examples"] = llm_plan.examples_used(b.get("text"), lib_now, b.get("history"), notes)   # 참고로 보여 준 내 씬 이름
                        return self._json(r)
                    task, style = str(b.get("task") or ""), ("nl" if b.get("style") == "nl" else "tags")
                    said = f"{b.get('text') or ''}\n{b.get('instruction') or ''}"[:16000]
                    lib_now = library.load()
                    hits = llm_terms.find(said, None, llm_terms.lib_names(lib_now)) if task in ("ko2tag", "free") else []   # 한국어로 쓴 설명·지시에만 낱말 풀이와 비슷한 씬을 붙인다
                    exs = llm_learn.example_lines(said, lib_now, llm_terms.tags_of(hits)) if task == "ko2tag" else []
                    msgs = llm_run.build_messages(task, b.get("text") or "", b.get("instruction") or "", style,
                                                  [f"{k} = {v}" for k, v in hits], exs)
                    if b.get("id") and b.get("quant"):
                        R.start(str(b["id"]), str(b["quant"]), b.get("build") or None, b.get("n_ctx"))   # 꺼져 있으면 켠다(같은 모델이면 그대로)
                    R.wait_ready()
                    r = R.complete(msgs, max_tokens=1500 if task == "free" else 800,
                                   temperature=0.6 if task == "free" else 0.3)
                    r["raw"] = r["text"]
                    r["text"] = llm_run.clean_output(task, r["text"], style)
                    if style == "tags" and task != "free" and b.get("tagfix") is not False and r["text"].strip():
                        f = llm_tagfix(R, prompts=[r["text"]], instruction=f"{b.get('text') or ''}\n{b.get('instruction') or ''}")
                        if f["res"] and f["res"][0]["changed"]:
                            r["text"], r["tagfix"] = f["res"][0]["prompt"], f["res"][0]["changed"]
                            r["sec"] = round((r.get("sec") or 0) + f["sec"], 1)
                    return self._json(r)
                except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
            if path in ("/api/llm/chat_save", "/api/llm/chat_meta", "/api/llm/chat_delete", "/api/llm/memory", "/api/llm/rp_card"):
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                try:
                    if path == "/api/llm/rp_card":
                        return self._json(llm_chat.rp_card_op(b))
                    if path == "/api/llm/chat_save":
                        return self._json(llm_chat.chat_save(b.get("chat")))
                    if path == "/api/llm/chat_meta":
                        return self._json(llm_chat.chat_meta(str(b.get("id") or ""), b.get("title"), b.get("pin"), b.get("mem_at")))
                    if path == "/api/llm/chat_delete":
                        return self._json(llm_chat.chat_delete(str(b.get("id") or "")))
                    return self._json(llm_chat.memory_op(b))
                except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
            if path == "/api/llm/memorize":   # 대화에서 장기 기억 뽑기(겹치지 않는 것만 저장)
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                R = STATE["llm_run"]
                try:
                    msgs = llm_chat.memorize_messages(b.get("msgs"), llm_chat.memory_get())
                    if b.get("id") and b.get("quant"):
                        R.start(str(b["id"]), str(b["quant"]), b.get("build") or None, b.get("n_ctx"))
                    R.wait_ready()
                    r = R.complete(msgs, max_tokens=500, temperature=0.2, response_format=llm_chat.MEM_FORMAT)
                    found = llm_chat.parse_memory(r["text"])
                    added = llm_chat.memory_add_auto(found, str(b.get("chat") or "")[:40])
                    return self._json({"found": found, "added": added, "sec": r["sec"]})
                except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
            if path == "/api/llm/summarize":   # 긴 대화의 앞부분을 요약한다(저장은 화면이 대화 기록에 한다)
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                R = STATE["llm_run"]
                try:
                    rp_sum = str(b.get("mode") or "").lower() == "rp"
                    if rp_sum and not isinstance(b.get("rp"), dict):
                        raise ValueError("롤플레이 설정이 없습니다")
                    msgs, n = llm_chat.summary_messages(b.get("msgs"), b.get("prev"), b.get("rp") if rp_sum else None,
                                                        R.ctx_for(b.get("n_ctx"), bool(b.get("id") and b.get("quant"))))
                    if b.get("id") and b.get("quant"):
                        R.start(str(b["id"]), str(b["quant"]), b.get("build") or None, b.get("n_ctx"))
                    R.wait_ready()
                    r = R.complete(msgs, max_tokens=900, temperature=0.3)
                    text = llm_chat.clean_summary(r["text"])
                    if not text:
                        raise RuntimeError("요약을 만들지 못했습니다")
                    return self._json({"text": text, "n": n, "sec": r["sec"]})
                except (LookupError, RuntimeError, OSError, ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
            if path == "/api/llm/talk":   # LLM 채팅: 답을 한 줄짜리 JSON 조각으로 흘려보낸다
                return self._llm_talk()
            if path == "/api/nukki":
                b = self._jbody()
                try:
                    return self._json(STATE["nukki"].submit(b.get("rels") or []))
                except LookupError as e:
                    return self._json({"error": str(e), "need_model": True}, 409)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if path in ("/api/censor/auto", "/api/censor/auto/cancel", "/api/censor/detect"):
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                A = STATE["censor_auto"]
                try:
                    if path == "/api/censor/auto/cancel":
                        return self._json(A.cancel())
                    if path == "/api/censor/detect":
                        rel = b.get("rel")
                        if not isinstance(rel, str) or not rel:
                            return self._json({"error": "이미지를 고르세요"}, 400)
                        return self._json(A.detect_rel(rel, b.get("opts")))
                    rels = b.get("rels")
                    if not isinstance(rels, list):
                        return self._json({"error": "자동 검열할 이미지를 고르세요"}, 400)
                    return self._json(A.submit(rels, b.get("opts")))
                except censor_auto.NeedModel as e:
                    return self._json({"error": str(e), "need_model": True}, 409)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                except RuntimeError as e:
                    return self._json({"error": str(e)}, 500)
                except Exception as e:  # noqa: BLE001  뜻밖의 오류: 영어 예외 글 대신 종류만 알린다(자세한 것은 콘솔)
                    traceback.print_exc()
                    return self._json({"error": f"자동 검열 중 오류가 났습니다 ({type(e).__name__})"}, 500)
            if path == "/api/detail":
                b = self._jbody()
                if not isinstance(b, dict):
                    return self._json({"error": "요청 형식이 틀렸습니다"}, 400)
                if trainer.ST["phase"] in ("caching", "training", "converting"):
                    return self._json({"error": "LoRA 학습 중에는 GPU 를 학습이 쓰고 있어 보정할 수 없습니다"}, 409)
                try:
                    return self._json(detail_submit(b))
                except detailer.NeedModel as e:
                    return self._json({"error": str(e), "need_model": True}, 409)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if path == "/api/censor":
                b = self._jbody()
                try:
                    return self._json(make_censor(b.get("rel") or "", b.get("upload") or "", bool(b.get("move_status", True))))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if path == "/api/upload_from_output":
                b = self._jbody()
                p = self._safe_join(OUTPUT_DIR, library.resolve_rel(b.get("rel") or ""))
                if not p or not p.exists():
                    return self._json({"error": "결과 파일을 찾을 수 없습니다"}, 400)
                info = store_upload(p.read_bytes(), p.name)
                info["source_path"] = str(p)
                return self._json(info)
            if path == "/api/library/upsert":
                b = self._jbody()
                return self._json(library.upsert(b.get("kind"), b.get("item") or {}))
            if path == "/api/library/share_option":
                b = self._jbody()
                return self._json(library.share_option(b.get("kind"), b.get("item") or {}, bool(b.get("shared")), b.get("char_id")))
            if path == "/api/library/delete":
                b = self._jbody()
                library.delete(b.get("kind"), b.get("id"))
                return self._json({"ok": True})
            if path == "/api/library/reorder":
                b = self._jbody()
                library.reorder(b.get("kind"), b.get("ids") or [])
                return self._json({"ok": True})
            if path == "/api/compose":
                b = self._jbody()
                return self._json(library.compose(b.get("family"), b.get("compose") or {},
                                                  escape_parens=bool(b.get("escape_parens"))))
            if path == "/api/nais3/import":
                b = self._jbody()
                p = Path((b.get("path") or "").strip().strip('"'))
                if not p.exists():
                    return self._json({"error": f"파일이 없습니다: {p}"}, 400)
                return self._json(library.import_nais3(p, b.get("options") or {}, dry_run=bool(b.get("dry_run", True))))
            if path == "/api/curate":
                b = self._jbody()
                n = library.curate(b.get("rels") or [], b.get("status"))
                return self._json({"ok": True, "count": n})
            if path == "/api/auto_curate":
                r = auto_curate_api.start(self._jbody())
                return self._json(r, 200 if r.get("ok") else 409)
            if path == "/api/curate/export":
                b = self._jbody()
                return self._json(library.export_status(b.get("status") or "pick", b.get("name") or ""))
            if path == "/api/curate/move_rejected":
                return self._json(library.move_rejected())
            if path == "/api/history/hide":
                b = self._jbody()
                return self._json({"ok": True, "count": library.hide_jobs(b.get("ids") or [], bool(b.get("hidden", True)))})
            if path == "/api/history/hide_all":
                library.clear_history_view(time.time())
                return self._json({"ok": True})
            if path == "/api/gallery/hide":
                b = self._jbody()
                rels = [r for r in (b.get("rels") or []) if isinstance(r, str)]
                if not rels:
                    return self._json({"error": "숨길 이미지를 고르세요"}, 400)
                return self._json({"ok": True, "count": library.hide_gallery(rels, bool(b.get("hidden", True)))})
            if path == "/api/gallery/unhide_all":
                return self._json({"ok": True, "count": library.unhide_gallery_all()})
            if path == "/api/history/unhide_all":
                return self._json({"ok": True, "count": library.unhide_all()})
            if path == "/api/curate/recycle":
                # 고른 출력 이미지만 Windows 휴지통으로 — 자동 선별 작업에서 불합격 이미지를 지울 때 쓴다. 생성 기록도 같이 지운다
                rels = [r for r in (self._jbody().get("rels") or []) if isinstance(r, str) and r and ".." not in r]
                if not rels:
                    return self._json({"error": "지울 이미지를 고르세요"}, 400)
                r = library.recycle_outputs(rels, THUMB_DIR)
                STATE["jobs"].forget_recycled()
                return self._json(r)
            if path == "/api/curate/scene_cleanup":
                b = self._jbody()
                scene = b.get("scene") or ""
                if isinstance(b.get("scenes"), list):   # 여러 씬을 한 번에(LLM 계획의 '그룹 정리')
                    scene = [str(x) for x in b["scenes"] if isinstance(x, str) and x][:2000]
                if not scene:
                    return self._json({"error": "씬을 먼저 고르세요"}, 400)
                rels, keep = scene_cleanup_targets(scene, b.get("family") or "", b.get("char") or "")
                if b.get("dry_run", True):
                    return self._json({"count": len(rels), "keep": keep})
                # 확인 창을 띄운 뒤 새 이미지가 생기거나 상태가 바뀌었으면 지우지 않는다
                if b.get("expect") is not None and int(b["expect"]) != len(rels):
                    return self._json({"error": f"확인한 뒤 대상이 바뀌었습니다({b['expect']}장 → {len(rels)}장). 다시 눌러 확인해 주세요."}, 409)
                r = library.recycle_outputs(rels, THUMB_DIR)
                STATE["jobs"].forget_recycled()
                r["keep"] = keep
                return self._json(r)
            if path == "/api/lora_set/switch":
                if trainer.ST["phase"] in ("caching", "training", "converting"):
                    return self._json({"error": "학습 중에는 데이터셋을 바꿀 수 없습니다"}, 409)
                return self._json(library.lora_set_switch(self._jbody().get("name") or ""))
            if path == "/api/lora_set/list":
                return self._json({"current": str(library.LORA_SET_DIR), "sets": library.lora_set_list()})
            if path == "/api/lora_set/add":
                rels = [r for r in (self._jbody().get("rels") or []) if isinstance(r, str)]
                if not rels:
                    return self._json({"error": "먼저 이미지를 고르세요"}, 400)
                return self._json(library.lora_add(rels))
            if path == "/api/lora_set/captions":
                b = self._jbody()
                return self._json(library.lora_captions(b.get("trigger") or "", bool(b.get("overwrite"))))
            if path == "/api/lora_set/remove":
                rels = [r for r in (self._jbody().get("rels") or []) if isinstance(r, str)]
                return self._json(library.lora_remove(rels))
            if path == "/api/lora_set/open":
                library.LORA_SET_DIR.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    os.startfile(str(library.LORA_SET_DIR))
                return self._json({"ok": True, "path": str(library.LORA_SET_DIR)})
            if path == "/api/curate/zip":
                b = self._jbody()
                cur = library.cur_view()
                hidden_jobs, deleted = library.hidden_sets(cur)
                scene, fam, zchar = b.get("scene") or "", b.get("family") or "", b.get("char") or ""
                ghid = library.gal_hidden(cur)  # 선별 갤러리에서 숨긴 이미지는 ZIP 에 넣지 않는다
                rels, n_skip_hidden, snames, cmap = [], 0, {}, {}
                for h, o in _visible_outputs(hidden_jobs, deleted):
                    p = h.get("params") or {}
                    ci = p.get("compose_info") or {}
                    if (cur["items"].get(o["rel"]) or {}).get("status") != (b.get("status") or "pick"):
                        continue
                    if o["rel"] in ghid:
                        n_skip_hidden += 1
                        continue
                    if scene and (ci.get("scene") or "__none__") != scene:
                        continue
                    if fam and p.get("family") != fam:
                        continue
                    if zchar and _char_group(ci.get("characters")) != zchar:
                        continue
                    rels.append(o["rel"])
                    cmap[o["rel"]] = ci.get("characters") or []
                    if ci.get("scene"):
                        snames[o["rel"]] = ci["scene"]
                if not rels:
                    return self._json({"error": "내보낼 ★선별 이미지가 없습니다" + (f"(숨긴 이미지 {n_skip_hidden}장은 뺐습니다)" if n_skip_hidden else "")}, 400)
                opts = dict(include_json=bool(b.get("include_json")), strip_meta=b.get("strip_meta") is not False,
                            scene_names=snames if b.get("scene_names") is not False else None)
                if b.get("by_character"):
                    groups = {}
                    for rel in reversed(rels):  # 오래된 것부터
                        groups.setdefault(_char_group(cmap.get(rel)), []).append(rel)
                    zips = []
                    for key in sorted(groups, key=lambda k: (k == "캐릭터 없음", k)):
                        base = (b.get("name") or "").strip() or time.strftime("%Y-%m-%d_%H%M%S")
                        z = library.export_zip(groups[key], f"{base}_{key}", **opts)
                        z["character"] = key
                        zips.append(z)
                    return self._json({"zips": zips, "count": sum(z["count"] for z in zips),
                                       "bytes": sum(z["bytes"] for z in zips), "skipped_hidden": n_skip_hidden,
                                       "strip_meta": opts["strip_meta"], "stripped": sum(z["stripped"] for z in zips),
                                       "strip_failed_n": sum(z["strip_failed_n"] for z in zips),
                                       "strip_failed": [x for z in zips for x in z["strip_failed"]][:20]})
                r = library.export_zip(list(reversed(rels)), b.get("name") or "", **opts)
                r["skipped_hidden"] = n_skip_hidden
                return self._json(r)
            if path in ("/api/generate", "/api/generate_scenes") and trainer.ST["phase"] in ("caching", "training", "converting"):
                return self._json({"error": "LoRA 학습 중에는 GPU 를 학습이 쓰고 있어 생성할 수 없습니다. 학습이 끝나거나 멈춘 뒤 다시 시도하세요."}, 409)
            if path == "/api/train/setup":
                if trainer.running():
                    return self._json({"error": "이미 학습 작업이 진행 중입니다"}, 409)
                trainer.start(do_train=False)
                return self._json({"ok": True, "message": "학습 도구 설치를 시작했습니다"})
            if path == "/api/train/start":
                jm = STATE["jobs"]
                if jm.current or jm.queue:
                    return self._json({"error": "생성 대기열이 비어 있을 때만 학습을 시작할 수 있습니다"}, 409)
                if trainer.running():
                    return self._json({"error": "이미 학습 작업이 진행 중입니다"}, 409)

                def _free_engine():
                    try:
                        STATE["comfy"].free(True, True)
                    except Exception:
                        pass
                    jm.loaded_family = None
                    jm.loaded_desc = None
                prm = trainer.start(self._jbody().get("params") or {}, do_train=True, free_engine=_free_engine)
                return self._json({"ok": True, "params": prm, "message": "LoRA 학습을 시작했습니다"})
            if path == "/api/train/stop":
                ok = trainer.stop()
                return self._json({"ok": ok, "message": "학습을 멈추는 중" if ok else "멈출 학습 프로세스가 없습니다"})
            if path == "/api/generate_scenes":
                b = self._jbody()
                lib = library.load()
                gid = b.get("group_id")
                if b.get("scene_ids"):  # 고른 씬들(그룹이 달라도 됨), 고른 순서대로
                    by_id = {x["id"]: x for x in lib["scenes"]}
                    scenes = [by_id[i] for i in b["scene_ids"] if i in by_id]
                else:
                    scenes = sorted([x for x in lib["scenes"] if x.get("group_id") == gid], key=lambda x: x.get("sort", 0))
                if not scenes:
                    return self._json({"error": "고른 씬이 없습니다" if b.get("scene_ids") else "이 그룹에 씬이 없습니다"}, 400)
                miss = model_missing(b)
                if miss:
                    return self._json({"error": miss, "need_model": True}, 400)
                each = int(b["count_each"]) if b.get("count_each") else None  # 왼쪽 '생성' 에서 여러 씬: 씬마다 같은 개수
                keep_seed = bool(b.get("keep_seed")) and b.get("seed") not in (None, "")
                n_of = lambda x: max(1, min(50, each)) if each else max(1, int(x.get("count") or 1))
                total = sum(n_of(x) for x in scenes)
                if total > 5000:  # 실수로 지나치게 많이 넣는 것만 막는다(300장 넘으면 화면에서 한 번 더 묻는다)
                    return self._json({"error": f"한 번에 {total}장은 너무 많습니다(최대 5000장)"}, 400)
                jobs = []
                for sc in scenes:
                    for i in range(n_of(sc)):
                        p = json.loads(json.dumps(b))
                        for k in ("group_id", "scene_ids", "count_each", "keep_seed", "priority"):
                            p.pop(k, None)
                        p["count"] = 1
                        p["compose"] = dict(p.get("compose") or {}, scene_id=sc["id"])
                        p = apply_compose(p)
                        ss = p["compose_info"].get("scene_size")
                        if b.get("use_scene_size") and ss:
                            p["width"], p["height"] = ss
                        if keep_seed:  # 시드 고정: 씬마다 같은 시드(같은 씬 안에서 여러 장이면 +i)
                            p["random_seed"], p["seed"] = False, int(b["seed"]) + i
                        else:
                            p["random_seed"], p["seed"] = True, None
                        try:
                            j = STATE["jobs"].submit(p, front=len(jobs) if b.get("priority") else None)
                        except workflows.ParamError as e:
                            return self._json({"error": f"씬 '{sc['name']}': {e}", "queued": jobs}, 400)
                        jobs.append({"id": j["id"], "scene": sc["name"], "seed": j["params"]["seed"]})
                return self._json({"jobs": jobs, "scenes": len(scenes)})
            if path == "/api/generate":
                b = apply_compose(self._jbody())
                miss = model_missing(b)
                if miss:
                    return self._json({"error": miss, "need_model": True}, 400)
                if b.get("mode") == "inpaint":
                    # 인페인트 결과도 원본과 같은 씬·캐릭터로 묶이게 원본 작업의 조합 정보를 이어받는다
                    src = (b.get("inpaint_of") or {}).get("job")
                    orig = next((x for x in reversed(STATE["jobs"].history) if x.get("id") == src), None)
                    ci = dict(((orig or {}).get("params") or {}).get("compose_info") or {})
                    ci["inpaint_of"] = (b.get("inpaint_of") or {}).get("rel")
                    b["compose_info"] = ci
                    b["compose"] = None
                count = max(1, min(8, int(b.pop("count", 1) or 1)))
                prio = bool(b.pop("priority", False))
                jobs = []
                base_seed = b.get("seed")
                for i in range(count):
                    p = dict(b)
                    if not b.get("random_seed") and base_seed not in (None, "", -1, "-1"):
                        p["seed"] = int(base_seed) + i
                    try:
                        j = STATE["jobs"].submit(p, front=i if prio else None)
                    except workflows.ParamError as e:
                        return self._json({"error": str(e)}, 400)
                    jobs.append({"id": j["id"], "seed": j["params"]["seed"],
                                 "width": j["params"]["width"], "height": j["params"]["height"]})
                return self._json({"jobs": jobs})
            if path == "/api/queue/move":
                b = self._jbody()
                ok, msg = STATE["jobs"].move(b.get("id"), b.get("where") or "front")
                return self._json({"ok": ok, "message": msg}, 200 if ok else 400)
            if path == "/api/loras/meta":
                b = self._jbody()
                if not loras.resolve(b.get("file")):
                    return self._json({"error": "LoRA 파일이 없습니다"}, 400)
                fam = b.get("family")
                if fam not in (None, "", *loras.FAMILIES, "sdxl"):
                    return self._json({"error": "알 수 없는 모델 구분입니다"}, 400)
                fields = {}
                if "family" in b:
                    fields["family"] = fam or None
                if "trigger" in b:
                    fields["trigger"] = str(b.get("trigger") or "")[:500] or None
                if "weight" in b:
                    fields["weight"] = max(-2.0, min(2.0, float(b.get("weight") or 1.0)))
                return self._json({"ok": True, "meta": loras.save_meta(str(b["file"]).replace("\\", "/"), **fields)})
            if path == "/api/loras/open":
                loras.LORA_DIR.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    os.startfile(str(loras.LORA_DIR))
                return self._json({"ok": True, "path": str(loras.LORA_DIR)})
            if path == "/api/cancel":
                ok, msg = STATE["jobs"].cancel(self._jbody().get("id"))
                return self._json({"ok": ok, "message": msg})
            if path == "/api/cancel_all":
                jm = STATE["jobs"]
                n = 0
                for jid in list(jm.queue):
                    ok, _ = jm.cancel(jid)
                    n += ok
                if jm.current:
                    jm.cancel(jm.current)
                    n += 1
                return self._json({"ok": True, "message": f"{n}개 작업 취소 요청"})
            if path == "/api/free":
                c = STATE["comfy"]
                code, r = c.free(True, True)
                STATE["jobs"].loaded_family = None
                STATE["jobs"].loaded_desc = None
                return self._json({"ok": code == 200, "message": "모델을 GPU·RAM 에서 내렸습니다"})
            if path == "/api/restart_engine":
                b = self._jbody()
                prof = b.get("profile") or STATE["comfy"].profile
                if prof not in PROFILES:
                    return self._json({"error": "알 수 없는 프로필"}, 400)
                if STATE["jobs"].current:
                    return self._json({"error": "생성 중에는 재시작할 수 없습니다. 먼저 취소하세요."}, 409)
                s = load_settings()
                s["profile"] = prof
                save_settings(s)
                STATE["jobs"].loaded_family = None
                STATE["jobs"].loaded_desc = None
                threading.Thread(target=STATE["comfy"].restart, kwargs={"profile": prof}, daemon=True).start()
                return self._json({"ok": True, "message": f"내부 엔진을 '{PROFILES[prof]['label']}' 로 재시작합니다"})
            if path == "/api/open_folder":
                b = self._jbody()
                target = OUTPUT_DIR
                if b.get("rel"):
                    p = self._safe_join(OUTPUT_DIR, library.resolve_rel(b["rel"]))
                    if p and p.exists():
                        if os.name == "nt":
                            import subprocess
                            subprocess.Popen(["explorer", "/select,", str(p)])
                            return self._json({"ok": True})
                        target = p.parent
                if os.name == "nt":
                    os.startfile(str(target))
                return self._json({"ok": True, "path": str(target)})
            if path == "/api/open_folder_path":
                b = self._jbody()
                p = Path(b.get("path") or "")
                try:
                    p.resolve().relative_to(OUTPUT_DIR.resolve())
                except ValueError:
                    return self._json({"error": "출력 폴더 안의 경로만 열 수 있습니다"}, 400)
                if os.name == "nt" and p.exists():
                    os.startfile(str(p))
                return self._json({"ok": True})
            if path == "/api/shutdown":
                threading.Thread(target=shutdown, daemon=True).start()
                return self._json({"ok": True, "message": "앱을 종료합니다"})
            return self._json({"error": "없는 주소"}, 404)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)


# ------------------------------------------------------------------ instance management
def existing_instance():
    if not INSTANCE_FILE.exists():
        return None
    try:
        info = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/api/health", timeout=3) as r:
            h = json.loads(r.read().decode("utf-8"))
        if h.get("app") == APP_NAME and h.get("pid") == info.get("pid"):
            return info
    except Exception:
        pass
    return {"stale": True, **info}


def cleanup_stale(info):
    """이전 실행이 비정상 종료돼 남은, 이 앱이 시작한 ComfyUI 만 정리한다."""
    cpid = info.get("comfy_pid")
    if cpid and winutil.pid_alive(cpid) and winutil.pid_cmdline_contains(cpid, str(COMFY_DIR / "main.py")):
        print(f"[정리] 이전 실행에서 남은 내부 엔진 프로세스(PID {cpid})를 종료합니다")
        winutil.kill_tree(cpid)
    apid = info.get("pid")
    if apid and apid != os.getpid() and winutil.pid_alive(apid) and \
            winutil.pid_cmdline_contains(apid, str(ROOT / "app" / "server.py")):
        print(f"[정리] 응답하지 않는 이전 앱 서버(PID {apid})를 종료합니다")
        winutil.kill_tree(apid)


def write_instance():
    c = STATE["comfy"]
    INSTANCE_FILE.write_text(json.dumps({"pid": os.getpid(), "port": STATE["port"],
                                         "comfy_pid": c.pid, "comfy_port": c.port,
                                         "started": time.strftime("%Y-%m-%d %H:%M:%S")},
                                        ensure_ascii=False), encoding="utf-8")


def instance_watch():
    last = None
    while not STATE["shutdown"]:
        c = STATE["comfy"]
        if c.pid != last:
            write_instance()
            last = c.pid
        time.sleep(2)


def shutdown():
    STATE["shutdown"] = True
    try:
        trainer.stop()
    except Exception:
        pass
    try:
        if STATE.get("llm_run"):
            STATE["llm_run"].stop()
    except Exception:
        pass
    time.sleep(0.5)
    try:
        STATE["jobs"].png_flush(8)   # 뒤에서 하던 PNG 압축이 끝나길 잠깐 기다린다
    except Exception:
        pass
    try:
        STATE["comfy"].stop()
    except Exception:
        pass
    try:
        INSTANCE_FILE.unlink()
    except Exception:
        pass
    print("[종료] 앱과 내부 엔진을 종료했습니다.")
    os._exit(0)


def acquire_lock():
    """동시 더블클릭으로 두 서버가 뜨는 경쟁을 막는 파일 잠금."""
    import msvcrt
    f = open(LOCK_FILE, "a+")
    for _ in range(30):
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return f
        except OSError:
            time.sleep(1)
    return None


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--port", type=int, default=DEFAULT_APP_PORT)
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(f"=== {APP_NAME} {APP_VERSION} ===")
    lockf = acquire_lock() if os.name == "nt" else True
    info = existing_instance()
    if info and not info.get("stale"):
        url = f"http://127.0.0.1:{info['port']}/"
        print(f"이미 실행 중입니다 → 기존 창을 엽니다: {url}")
        if not a.no_browser:
            webbrowser.open(url)
        return 0
    if lockf is None:
        print("다른 실행이 시작 중입니다. 잠시 후 다시 실행하세요.")
        return 1
    if info and info.get("stale"):
        cleanup_stale(info)
    port = a.port if port_free(a.port) else find_free_port(a.port + 1)
    if port != a.port:
        print(f"[알림] 포트 {a.port} 가 다른 프로그램에서 사용 중이라 {port} 를 사용합니다")
    STATE["port"] = port
    settings = load_settings()
    jm_holder = {}

    def on_event(msg):
        jm = jm_holder.get("jm")
        if jm:
            jm.on_event(msg)

    comfy = ComfyProcess(on_event)
    STATE["comfy"] = comfy
    jm = JobManager(comfy)
    jm_holder["jm"] = jm
    STATE["jobs"] = jm
    STATE["nukki"] = nukki.Nukki(jm, library)
    STATE["llm"] = llm.LLMDownloads()
    STATE["censor_auto"] = censor_auto.AutoCensor(jm, library)
    STATE["imgmodels"] = imgmodels.ImageModels(jm, comfy, STATE["nukki"], STATE["censor_auto"])
    STATE["llm_run"] = llm_run.LLMRunner(STATE["llm"])
    class LISServer(ThreadingHTTPServer):
        # Windows 의 SO_REUSEADDR 는 다른 프로그램 포트를 함께 점유할 수 있어 끈다
        allow_reuse_address = os.name != "nt"
    httpd = LISServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    comfy.start(profile=settings.get("profile", "default"))
    write_instance()
    threading.Thread(target=instance_watch, daemon=True).start()
    threading.Thread(target=NET_WATCH.loop, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"앱 주소: {url}  (이 PC 에서만 접속 가능)")
    print(f"내부 엔진 포트: {comfy.port}, 로그: {comfy.log_path}")
    print("이 창을 닫으면 앱과 내부 엔진이 함께 종료됩니다.")
    if not a.no_browser:
        def _open():
            t0 = time.time()
            while comfy.state != "ready" and time.time() - t0 < 120:
                time.sleep(1)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown()


if __name__ == "__main__":
    sys.exit(main() or 0)
