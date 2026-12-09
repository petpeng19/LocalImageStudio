# -*- coding: utf-8 -*-
"""프롬프트 라이브러리(고정 프롬프트·캐릭터·씬), 프롬프트 조합, NAIS3 백업 가져오기, 선별(큐레이션) 저장소.

데이터는 data/library.json, data/curation.json 에 저장한다(이 PC 안에만 저장, 외부 전송 없음).
"""
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from lis_paths import DATA_DIR, OUTPUT_DIR

LIB_FILE = DATA_DIR / "library.json"
CUR_FILE = DATA_DIR / "curation.json"
_lock = threading.RLock()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _id():
    return uuid.uuid4().hex[:10]


def _atomic_write(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ====================================================================== 라이브러리
# backgrounds / outfits = 모든 캐릭터가 함께 쓰는 공유 배경·의상. 캐릭터 안의 backgrounds/outfits 는 그 캐릭터 전용.
EMPTY = {"version": 1, "fixed": [], "char_folders": [], "characters": [], "scene_groups": [], "scenes": [],
         "backgrounds": [], "outfits": [], "presets": []}


def load():
    with _lock:
        if LIB_FILE.exists():
            try:
                d = json.loads(LIB_FILE.read_text(encoding="utf-8"))
                for k, v in EMPTY.items():
                    d.setdefault(k, json.loads(json.dumps(v)))
                return d
            except Exception:
                bak = LIB_FILE.with_name(f"library_broken_{time.strftime('%Y%m%d_%H%M%S')}.json")
                shutil.copy2(LIB_FILE, bak)
        return json.loads(json.dumps(EMPTY))


def save(d):
    with _lock:
        if LIB_FILE.exists():
            bdir = DATA_DIR / "library_backups"
            bdir.mkdir(exist_ok=True)
            shutil.copy2(LIB_FILE, bdir / f"library_{time.strftime('%Y%m%d_%H%M%S')}.json")
            olds = sorted(bdir.glob("library_*.json"))
            for o in olds[:-30]:
                try:
                    o.unlink()
                except OSError:
                    pass
        _atomic_write(LIB_FILE, d)


KINDS = {
    "fixed": ("fixed", ["name", "front", "back", "negative", "note"]),
    "char_folder": ("char_folders", ["name", "color", "collapsed", "parent_id"]),
    "character": ("characters", ["name", "folder_id", "prompt", "negative", "note",
                                 "backgrounds", "bg_id", "outfits", "outfit_ids", "ref", "ref_on", "lora"]),
    "scene_group": ("scene_groups", ["name", "width", "height", "bg_id"]),
    "scene": ("scenes", ["name", "group_id", "prompt", "negative", "width", "height", "count", "regions", "loras", "char_lora", "alias", "char_ids"]),
    "background": ("backgrounds", ["name", "prompt", "negative"]),
    "outfit": ("outfits", ["name", "prompt", "negative"]),
    "preset": ("presets", ["name", "data"]),
}
SHARED_KIND = {"bg": ("background", "backgrounds"), "outfit": ("outfit", "outfits")}


def upsert(kind, item):
    if kind not in KINDS:
        raise ValueError("알 수 없는 항목 종류")
    key, fields = KINDS[kind]
    with _lock:
        d = load()
        lst = d[key]
        iid = item.get("id")
        cur = next((x for x in lst if x["id"] == iid), None) if iid else None
        if cur is None:
            # 공유 배경·의상은 캐릭터 전용 항목에서 옮겨 올 때 id 를 유지해야 선택이 끊기지 않는다
            keep = iid if (iid and kind in ("background", "outfit")) else None
            cur = {"id": keep or _id(), "created": _now(), "sort": (max([x.get("sort", 0) for x in lst], default=0) + 1)}
            lst.append(cur)
        for f in fields:
            if f in item:
                v = item[f]
                if f in ("width", "height", "count", "sort"):
                    v = int(v) if v not in (None, "") else None
                if f in ("backgrounds", "outfits"):
                    v = _clean_options(v)
                if f == "outfit_ids":
                    v = [str(x) for x in (v or []) if x]
                if f == "lora":
                    v = _clean_char_lora(v)
                if f == "regions":
                    v = _clean_regions(v)
                if f == "loras" and kind == "scene":
                    v = _clean_scene_loras(v)
                if f == "char_lora":
                    v = _clean_scene_char_lora(v)
                if f == "data" and kind == "preset":
                    if not isinstance(v, dict) or len(json.dumps(v, ensure_ascii=False)) > 20000:
                        raise ValueError("프리셋 내용이 올바르지 않습니다")
                if f == "char_ids":
                    v = list(dict.fromkeys(str(x) for x in (v or []) if x))[:4] or None
                if f == "parent_id" and v:
                    if v == cur["id"] or v in _descendant_folders(d, cur["id"]):
                        raise ValueError("폴더를 자기 자신이나 하위 폴더 안으로 옮길 수 없습니다")
                cur[f] = v or None if f in ("parent_id", "bg_id", "folder_id") else v
        if not (cur.get("name") or "").strip():
            cur["name"] = "이름 없음"
        cur["updated"] = _now()
        save(d)
        return cur


def _clean_char_lora(v):
    """캐릭터 전용 LoRA: {file, weight, trigger}. 파일이 비면 없음(None)."""
    if not isinstance(v, dict) or not str(v.get("file") or "").strip():
        return None
    try:
        w = float(v.get("weight", 0.8))
    except (TypeError, ValueError):
        w = 0.8
    return {"file": str(v["file"]).strip(), "weight": round(max(-2.0, min(2.0, w)), 3),
            "trigger": str(v.get("trigger") or "").strip()}


def _clean_regions(v):
    """씬 영역: 캐릭터 1·2·3·4번 자리의 사각형 [{x, y, w, h}] (화면 비율 0~1). 2개 미만이면 없음(기본 좌우 나누기)."""
    out = []
    for b in (v or [])[:4]:
        try:
            x, y, w, h = (max(0.0, min(1.0, float(b.get(k, 0)))) for k in ("x", "y", "w", "h"))
        except (TypeError, ValueError, AttributeError):
            continue
        w, h = min(w, 1.0 - x), min(h, 1.0 - y)
        if w < 0.03 or h < 0.03:
            continue
        out.append({"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)})
    return out if len(out) >= 2 else None


def _clean_scene_loras(v):
    """씬 LoRA: [{file, weight, target}] — target 0 = 그림 전체, 1~4 = 그 번호 캐릭터 영역(영역 나누기 중일 때)"""
    out = []
    for it in (v or [])[:6]:
        if not isinstance(it, dict) or not str(it.get("file") or "").strip():
            continue
        try:
            w = float(it.get("weight", 1.0))
        except (TypeError, ValueError):
            w = 1.0
        try:
            t = int(it.get("target") or 0)
        except (TypeError, ValueError):
            t = 0
        out.append({"file": str(it["file"]).strip(), "weight": round(max(-2.0, min(2.0, w)), 3),
                    "target": max(0, min(4, t)), "on": it.get("on") is not False})
    return out or None


def _clean_scene_char_lora(v):
    """씬에서 캐릭터 전용 LoRA 다루기: {mode: on|off|weight, weight}"""
    if not isinstance(v, dict) or v.get("mode") not in ("off", "weight"):
        return None
    if v["mode"] == "off":
        return {"mode": "off"}
    try:
        w = float(v.get("weight", 0.8))
    except (TypeError, ValueError):
        w = 0.8
    return {"mode": "weight", "weight": round(max(-2.0, min(2.0, w)), 3)}


def _scene_char_lora(c, scene):
    """이 씬에서 실제로 쓸 캐릭터 전용 LoRA(씬 설정으로 끄거나 가중치를 바꿈)"""
    lo = c.get("lora")
    cl = (scene or {}).get("char_lora") or {}
    if not lo or cl.get("mode") == "off":
        return None
    if cl.get("mode") == "weight":
        return dict(lo, weight=cl["weight"])
    return lo


def _char_text(c, lo=None):
    """캐릭터 프롬프트 + (전용 LoRA 트리거가 있으면 맨 앞에)"""
    t = (c.get("prompt") or "").strip()
    trg = ((lo or {}).get("trigger") or "").strip()
    return clean_join([trg, t]) if trg else t


def _clean_options(v):
    """캐릭터별 배경·의상 선택지: [{id, name, prompt, negative}]"""
    out = []
    for o in v or []:
        if not isinstance(o, dict):
            continue
        out.append({"id": str(o.get("id") or _id()), "name": (o.get("name") or "").strip() or "이름 없음",
                    "prompt": o.get("prompt") or "", "negative": o.get("negative") or ""})
    return out


def _descendant_folders(d, fid):
    kids = {}
    for f in d["char_folders"]:
        kids.setdefault(f.get("parent_id"), []).append(f["id"])
    out, stack = set(), list(kids.get(fid, []))
    while stack:
        x = stack.pop()
        if x in out:
            continue
        out.add(x)
        stack.extend(kids.get(x, []))
    return out


def delete(kind, iid):
    key, _ = KINDS[kind]
    with _lock:
        d = load()
        gone = next((x for x in d[key] if x["id"] == iid), None)
        d[key] = [x for x in d[key] if x["id"] != iid]
        if kind == "char_folder":
            # 안의 캐릭터·하위 폴더는 지운 폴더의 상위 폴더로 올린다(지우지 않음)
            up = (gone or {}).get("parent_id")
            for c in d["characters"]:
                if c.get("folder_id") == iid:
                    c["folder_id"] = up
            for f in d["char_folders"]:
                if f.get("parent_id") == iid:
                    f["parent_id"] = up
        if kind == "scene_group":
            d["scenes"] = [s for s in d["scenes"] if s.get("group_id") != iid]
        if kind in ("background", "outfit"):
            # 공유 항목을 지우면 그 항목을 고른 모든 캐릭터에서 선택을 푼다
            for c in d["characters"]:
                if c.get("bg_id") == iid:
                    c["bg_id"] = None
            for g in d.get("scene_groups") or []:  # 씬 그룹에 고른 배경도 푼다
                if g.get("bg_id") == iid:
                    g["bg_id"] = None
                if iid in (c.get("outfit_ids") or []):
                    c["outfit_ids"] = [x for x in c["outfit_ids"] if x != iid]
        save(d)


def option_users(d, oid):
    return [c["name"] for c in d["characters"] if c.get("bg_id") == oid or oid in (c.get("outfit_ids") or [])]


def share_option(kind, opt, shared, char_id=None):
    """배경·의상을 공유(모든 캐릭터) ↔ 캐릭터 전용으로 옮긴다. id 는 그대로 둬서 선택이 유지된다.
    공유를 끌 때 그 항목을 고른 다른 캐릭터가 있으면 각 캐릭터에 전용 사본을 남긴다(선택이 끊기지 않게)."""
    if kind not in SHARED_KIND:
        raise ValueError("알 수 없는 종류")
    _, pool_key = SHARED_KIND[kind]
    priv_key = "backgrounds" if kind == "bg" else "outfits"
    oid = (opt or {}).get("id")
    if not oid:
        raise ValueError("항목 id 가 없습니다")
    with _lock:
        d = load()
        pool = d.setdefault(pool_key, [])
        data = {"id": oid, "name": (opt.get("name") or "").strip() or "이름 없음", "prompt": opt.get("prompt") or "",
                "negative": opt.get("negative") or ""}
        if shared:
            item = next((x for x in pool if x["id"] == oid), None)
            if item is None:
                item = {"created": _now(), "sort": max([x.get("sort", 0) for x in pool], default=0) + 1}
                pool.append(item)
            item.update(data)
            item["updated"] = _now()
            for c in d["characters"]:  # 전용 목록에 남은 같은 항목은 지운다(공유 쪽 하나만)
                if c.get(priv_key):
                    c[priv_key] = [o for o in c[priv_key] if o.get("id") != oid]
            copied = []
        else:
            d[pool_key] = [x for x in pool if x["id"] != oid]
            copied = []
            for c in d["characters"]:
                uses = c.get("bg_id") == oid if kind == "bg" else oid in (c.get("outfit_ids") or [])
                if uses or c["id"] == char_id:
                    lst = c.setdefault(priv_key, [])
                    if not any(o.get("id") == oid for o in lst):
                        lst.append(dict(data))
                    if c["id"] != char_id:
                        copied.append(c["name"])
        save(d)
        return {"ok": True, "shared": bool(shared), "copied_to": copied}


def reorder(kind, ids):
    key, _ = KINDS[kind]
    with _lock:
        d = load()
        pos = {i: n for n, i in enumerate(ids)}
        for x in d[key]:
            if x["id"] in pos:
                x["sort"] = pos[x["id"]]
        save(d)


# ====================================================================== 프롬프트 조합
_WEIGHT_GROUP = re.compile(r"\((?:[^()\\]|\\.)*:\s*-?\d+(?:\.\d+)?\s*\)")


def escape_literal_parens(text):
    """'(태그:1.2)' 가중치 구문은 그대로 두고, 그 밖의 괄호(예: 'hatsune miku (vocaloid)')는 \\( \\) 로 바꿔
    ComfyUI 가 가중치로 해석하지 않게 한다."""
    out = []
    i = 0
    for m in _WEIGHT_GROUP.finditer(text):
        out.append(_esc(text[i:m.start()]))
        out.append(m.group(0))
        i = m.end()
    out.append(_esc(text[i:]))
    return "".join(out)


def _esc(s):
    return re.sub(r"(?<!\\)([()])", r"\\\1", s)


_WEIGHT_GROUP_CAP = re.compile(r"\(((?:[^()\\]|\\.)*):\s*(-?\d+(?:\.\d+)?)\s*\)")
ANIMA_WEIGHT_WARN = 2.0  # 모델 카드: SDXL 보다 큰 값이 필요(예: (chibi:2)). 이보다 크면 안내


def split_nonpositive_weights(text):
    """'(태그:-2)' 처럼 0 이하 가중치 묶음을 떼어 낸다.
    NovelAI 의 음수 가중치는 '그 요소를 빼라'는 뜻이지만 ComfyUI 는 그 값을 조건 값에 그대로 곱한다.
    Anima 에서 -2·-3 이 들어가자 이미지 전체가 파란 노이즈로 무너졌다(2026-11-10 실측)."""
    moved = []

    def rep(m):
        w = float(m.group(2))
        if w <= 0:
            moved.append({"text": m.group(1).strip(), "weight": w})
            return ""
        return m.group(0)

    out = _WEIGHT_GROUP_CAP.sub(rep, text or "")
    return (clean_join([out]) if moved else (text or "")), moved


def high_weights(text, limit):
    return [{"text": m.group(1).strip(), "weight": float(m.group(2))}
            for m in _WEIGHT_GROUP_CAP.finditer(text or "") if float(m.group(2)) > limit]


def clean_join(parts):
    items = []
    for p in parts:
        p = (p or "").strip()
        p = re.sub(r"[\s,]+$", "", p)
        p = re.sub(r"^[\s,]+", "", p)
        if p:
            items.append(p)
    s = ", ".join(items)
    s = re.sub(r"\s*,\s*(,\s*)+", ", ", s)
    return s



# ---------------------------------------------------------------- 2명 이상 영역 분할 (2026-11-16)
# 캐릭터를 2명 이상 켜고 '영역 나누기'를 쓰면 화면을 왼쪽→오른쪽으로 나눠 영역마다 그 캐릭터 프롬프트만 넣는다.
_COUNT_TAG = re.compile(r"^\(?\s*(?:\d+\s*(?:girls?|boys?|others?)|solo|solo focus|male focus|multiple girls|multiple boys)\s*(?::\s*[\d.]+)?\s*\)?$", re.I)


def _split_tags(s):
    out, depth, buf, i = [], 0, "", 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            buf += s[i:i + 2]; i += 2; continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            if buf.strip():
                out.append(buf.strip())
            buf = ""
        else:
            buf += ch
        i += 1
    if buf.strip():
        out.append(buf.strip())
    return out


def _drop_count_tags(text):
    return ", ".join(t for t in _split_tags(text) if not _COUNT_TAG.match(t))


def _is_male(text):
    low = text.lower()
    if re.search(r"\b1girl\b|\bgirl\b|\bfemale\b|\bwoman\b", low):
        return False
    return bool(re.search(r"\b1boy\b|\bboy\b|\bmale\b|\bman\b", low))


def compose(family, sel, lib=None, escape_parens=False):
    """sel = {fixed_id, character_ids[], scene_id, extra, extra_negative}
    반환: {prompt, negative, parts:[{kind,name,text}], neg_parts, scene, size}"""
    lib = lib or load()
    fixed = next((f for f in lib["fixed"] if f["id"] == sel.get("fixed_id")), None)
    chars = []
    for cid in sel.get("character_ids") or []:
        c = next((x for x in lib["characters"] if x["id"] == cid), None)
        if c:
            chars.append(c)
    scene = next((s for s in lib["scenes"] if s["id"] == sel.get("scene_id")), None)
    # 씬 추가 캐릭터: 켠 캐릭터 뒤에 이어 붙인다(이미 켠 캐릭터는 건너뜀). 영역 번호도 이 순서
    scene_added = []
    for cid in (scene or {}).get("char_ids") or []:
        c = next((x for x in lib["characters"] if x["id"] == cid), None)
        if c and all(x["id"] != cid for x in chars):
            chars.append(c)
            scene_added.append(c["name"])
    clora = {c["id"]: _scene_char_lora(c, scene) for c in chars}
    parts = []
    # 캐릭터마다 고른 의상(여러 개)·배경(하나)
    outfit_sel, bg_sel, seen_outfit = {}, [], set()
    ovr = sel.get("outfit_override")   # LLM 명령줄: 이번 생성에만 쓸 의상 id 목록(캐릭터 설정은 바꾸지 않음)
    for c in chars:
        # 목록 = 모든 캐릭터에 같은 의상, {캐릭터 id: 목록} = 그 캐릭터만(적히지 않은 캐릭터 — 씬에 붙은 캐릭터 등 — 는 설정대로)
        if isinstance(ovr, dict):
            oids = ovr[c["id"]] if isinstance(ovr.get(c["id"]), list) else (c.get("outfit_ids") or [])
        else:
            oids = ovr if isinstance(ovr, list) else (c.get("outfit_ids") or [])
        avail = (lib.get("outfits") or []) + (c.get("outfits") or [])  # 공유 의상 + 이 캐릭터 전용
        sel_o = []
        for o in avail:
            t = (o.get("prompt") or "").strip()
            if o.get("id") in oids and t not in seen_outfit:  # 여러 캐릭터가 같은 의상을 고르면 한 번만
                seen_outfit.add(t)
                sel_o.append(o)
        outfit_sel[c["id"]] = sel_o
        b = next((o for o in (lib.get("backgrounds") or []) + (c.get("backgrounds") or []) if o.get("id") == c.get("bg_id")), None)
        if b and not any((x["text"] == (b.get("prompt") or "").strip()) for _, x in bg_sel):
            bg_sel.append((c, {"kind": "background", "name": f"{c['name']}: {b['name']}", "text": (b.get("prompt") or "").strip(),
                               "negative": (b.get("negative") or "").strip(), "label": b["name"]}))
    # 배경 우선순위: 씬 목록에서 고른 배경 > 씬 그룹 배경 > 캐릭터에 고른 배경 ("none" = 배경 없음)
    bgo = str(sel.get("bg_override") or "")
    bg_src = "씬 목록 배경"
    grp = next((g for g in (lib.get("scene_groups") or []) if scene and g.get("id") == scene.get("group_id")), None)
    if not bgo and grp and grp.get("bg_id"):
        bgo, bg_src = str(grp["bg_id"]), f"씬 그룹 배경({grp.get('name') or ''})"
    if bgo:
        bg_sel = []
        if bgo != "none":
            pool = (lib.get("backgrounds") or []) + [o for c in lib["characters"] for o in (c.get("backgrounds") or [])]
            b = next((o for o in pool if o.get("id") == bgo), None)
            if b and (b.get("prompt") or "").strip():
                bg_sel.append((None, {"kind": "background", "name": f"{bg_src}: {b['name']}", "text": (b.get("prompt") or "").strip(),
                                      "negative": (b.get("negative") or "").strip(), "label": b["name"]}))
    if fixed and (fixed.get("front") or "").strip():
        parts.append({"kind": "fixed_front", "name": fixed["name"], "text": fixed["front"].strip()})
    for c in chars:
        if _char_text(c, clora[c["id"]]):
            parts.append({"kind": "character", "name": c["name"], "text": _char_text(c, clora[c["id"]])})
        for o in outfit_sel.get(c["id"], []):
            if (o.get("prompt") or "").strip():
                parts.append({"kind": "outfit", "name": f"{c['name']}: {o['name']}", "text": o["prompt"].strip()})
    if fixed and (fixed.get("back") or "").strip():
        parts.append({"kind": "fixed_back", "name": fixed["name"], "text": fixed["back"].strip()})
    for _, b in bg_sel:
        if b["text"]:
            parts.append({k: b[k] for k in ("kind", "name", "text")})
    if scene and (scene.get("prompt") or "").strip():
        parts.append({"kind": "scene", "name": scene["name"], "text": scene["prompt"].strip()})
    if (sel.get("extra") or "").strip():
        parts.append({"kind": "extra", "name": "추가 프롬프트", "text": sel["extra"].strip()})
    neg_parts = []
    if fixed and (fixed.get("negative") or "").strip():
        neg_parts.append({"kind": "fixed", "name": fixed["name"], "text": fixed["negative"].strip()})
    for c in chars:
        if (c.get("negative") or "").strip():
            neg_parts.append({"kind": "character", "name": c["name"], "text": c["negative"].strip()})
        for o in outfit_sel.get(c["id"], []):
            if (o.get("negative") or "").strip():
                neg_parts.append({"kind": "outfit", "name": f"{c['name']}: {o['name']}", "text": o["negative"].strip()})
    for _, b in bg_sel:
        if b["negative"]:
            neg_parts.append({"kind": "background", "name": b["name"], "text": b["negative"]})
    if scene and (scene.get("negative") or "").strip():
        neg_parts.append({"kind": "scene", "name": scene["name"], "text": scene["negative"].strip()})
    if (sel.get("extra_negative") or "").strip():
        neg_parts.append({"kind": "extra", "name": "추가 네거티브", "text": sel["extra_negative"].strip()})
    prompt = clean_join([p["text"] for p in parts])
    negative = clean_join([p["text"] for p in neg_parts])
    notes = []
    prompt, moved = split_nonpositive_weights(prompt)
    negative, dropped = split_nonpositive_weights(negative)
    if moved:
        negative = clean_join([negative] + [m["text"] for m in moved])
        lst = ", ".join("(%s:%g)" % (m["text"], m["weight"]) for m in moved)
        notes.append({"level": "warn", "text": (
            f"음수·0 가중치 {len(moved)}개 {lst} 를 프롬프트에서 빼고 가중치 없이 네거티브로 옮겼습니다. "
            "NovelAI 와 달리 ComfyUI 는 음수 가중치를 '빼기'로 처리하지 않고 조건 값에 그대로 곱해 "
            "이미지가 노이즈로 무너집니다. CFG 1 인 변형(Turbo)은 네거티브를 쓰지 않으므로 이 태그들은 빠지기만 합니다.")})
    if dropped:
        notes.append({"level": "warn", "text": f"네거티브 안의 음수·0 가중치 묶음 {len(dropped)}개는 뺐습니다."})
    if family == "anima":
        hi = high_weights(prompt, ANIMA_WEIGHT_WARN)
        if hi:
            lst = ", ".join("(%s:%g)" % (h["text"], h["weight"]) for h in hi)
            notes.append({"level": "info", "text": (
                f"Anima 모델 카드는 SDXL 보다 큰 가중치(예: 2)가 필요하다고 안내합니다. {ANIMA_WEIGHT_WARN:g} 를 넘는 가중치 {lst} 는 "
                "구도가 흐트러질 수 있으니 같은 시드로 비교해 보세요.")})
    refs_on = [c for c in chars if isinstance(c.get("ref"), dict) and c["ref"].get("id") and c.get("ref_on", True)]
    if refs_on:
        if family == "anima":
            names = ", ".join(c["name"] for c in refs_on)
            notes.append({"level": "info", "text": (
                f"캐릭터 참조 이미지 {len(refs_on)}장({names})을 Anima Ref Adapter 로 씁니다."
                + (" 여러 장은 왼쪽부터 이 순서로 나란히 붙여 넣으니, 프롬프트에 왼쪽·오른쪽 인물을 적어 주면 더 잘 맞습니다."
                   if len(refs_on) > 1 else ""))})
        else:
            notes.append({"level": "info", "text": "캐릭터 참조 이미지는 Anima 에서만 씁니다(이 모델에서는 무시)."})
    regions = None
    if len(chars) >= 2 and sel.get("region_split"):
        ctexts = []
        for c in chars:
            t = clean_join([_char_text(c, clora[c["id"]])] + [(o.get("prompt") or "").strip() for o in outfit_sel.get(c["id"], [])])
            ctexts.append(_drop_count_tags(split_nonpositive_weights(t)[0]))
        n_m = sum(1 for t in ctexts if _is_male(t))
        n_f = len(ctexts) - n_m
        cnt = ", ".join(x for x in [("1girl" if n_f == 1 else f"{n_f}girls") if n_f else "", ("1boy" if n_m == 1 else f"{n_m}boys") if n_m else ""] if x)
        base_txt = clean_join([cnt] + [_drop_count_tags(p["text"]) for p in parts if p["kind"] not in ("character", "outfit")])
        base_txt = split_nonpositive_weights(base_txt)[0]
        sl = [x for x in ((scene or {}).get("loras") or []) if x.get("on", True)]
        regions = {"base": base_txt, "chars": [
            {"name": c["name"], "text": t,
             "loras": ([dict(clora[c["id"]], src="캐릭터")] if clora[c["id"]] else [])
             + [{"file": x["file"], "weight": x["weight"], "src": "씬"} for x in sl if x["target"] == i + 1]}
            for i, (c, t) in enumerate(zip(chars, ctexts))]}
        boxes = (scene or {}).get("regions") or None
        if boxes and len(boxes) >= len(chars):
            regions["boxes"] = boxes[:len(chars)]
            regions["boxes_from"] = scene["name"]
        if escape_parens:
            regions["base"] = escape_literal_parens(regions["base"])
            for r in regions["chars"]:
                r["text"] = escape_literal_parens(r["text"])
        if regions.get("boxes"):
            notes.append({"level": "info", "text": f"영역 나누기: 씬 '{scene['name']}'에 지정한 영역에 "
                          + ", ".join(f"{i + 1}번 {c['name']}" for i, c in enumerate(chars)) + " 을(를) 넣습니다."})
        else:
            if scene and scene.get("regions"):
                notes.append({"level": "warn", "text": f"씬 '{scene['name']}'에 지정한 영역은 {len(scene['regions'])}개인데 캐릭터는 {len(chars)}명이라 기본 좌우 나누기를 씁니다."})
            notes.append({"level": "info", "text": f"영역 나누기: 캐릭터 {len(chars)}명을 왼쪽부터 {', '.join(c['name'] for c in chars)} 순서로 화면에 나눠 넣습니다."})
    if scene_added:
        notes.append({"level": "info", "text": f"씬 '{scene.get('alias') or scene['name']}' 추가 캐릭터: {', '.join(scene_added)}"
                      + f" (영역 번호 {len(chars) - len(scene_added) + 1}번부터)"})
    if scene and scene.get("char_lora") and any(c.get("lora") for c in chars):
        notes.append({"level": "info", "text": "씬 설정: 캐릭터 전용 LoRA " + ("끔" if scene["char_lora"]["mode"] == "off" else f"가중치 {scene['char_lora']['weight']:g}")})
    for x in ((scene or {}).get("loras") or []):
        if x.get("on", True) and x["target"] and not regions:
            notes.append({"level": "warn", "text": f"씬 LoRA '{x['file']}' 은(는) {x['target']}번 영역용이라 영역 나누기가 꺼져 있으면 쓰지 않습니다."})
        elif x.get("on", True) and x["target"] and regions and x["target"] > len(chars):
            notes.append({"level": "warn", "text": f"씬 LoRA '{x['file']}' 의 대상 {x['target']}번 캐릭터가 없어 쓰지 않습니다."})
    if escape_parens:
        prompt = escape_literal_parens(prompt)
        negative = escape_literal_parens(negative)
    size = None
    if scene and scene.get("width") and scene.get("height"):
        size = [scene["width"], scene["height"]]
    else:
        grp = next((g for g in lib["scene_groups"] if scene and g["id"] == scene.get("group_id")), None)
        if grp and grp.get("width") and grp.get("height"):
            size = [grp["width"], grp["height"]]
    return {"prompt": prompt, "negative": negative, "parts": parts, "neg_parts": neg_parts,
            "fixed": fixed and fixed["name"], "characters": [c["name"] for c in chars], "scene_characters": scene_added,
            "outfits": [o["name"] for c in chars for o in outfit_sel.get(c["id"], [])],
            # 캐릭터별 참조 이미지(Anima 캐릭터 참조에 씀). 조합 순서 = 이미지를 붙이는 왼쪽→오른쪽 순서
            "char_refs": [{"id": c["ref"]["id"], "name": c["name"]} for c in chars
                          if isinstance(c.get("ref"), dict) and c["ref"].get("id") and c.get("ref_on", True)],
            "backgrounds": [b["label"] for _, b in bg_sel],
            "scene": scene and scene["name"], "scene_id": scene and scene["id"],
            "scene_group_id": scene and scene.get("group_id"), "scene_size": size,
            "escape_parens": escape_parens, "notes": notes, "moved_to_negative": moved, "regions": regions,
            # 캐릭터 전용 LoRA(영역 나누기가 꺼져 있으면 서버가 일반 LoRA 로 그림 전체에 건다)
            "char_loras": [dict(clora[c["id"]], name=c["name"]) for c in chars if clora[c["id"]]],
            # 씬 LoRA: 그림 전체(target 0)는 서버가 일반 LoRA 로 붙인다. 영역 대상은 regions 안에 들어간다
            "scene_loras": [x for x in ((scene or {}).get("loras") or []) if x.get("on", True) and (x["target"] == 0 or not regions)]}


# ====================================================================== NAIS3 가져오기
def nai_convert(text, opts):
    """NovelAI(NAIS3) 프롬프트 문법을 ComfyUI/Anima 용으로 바꾼다. opts 로 켠 변환만 적용."""
    if not text:
        return text
    s = text
    if opts.get("newlines", True):
        s = re.sub(r"\s*\n+\s*", ", ", s)
    if opts.get("weights", True):
        # 1.2::태그::  →  (태그:1.2)   /  닫힘 없는 'n::' 은 숫자만 제거
        s = re.sub(r"(-?\d+(?:\.\d+)?)::(.*?)::", lambda m: f"({m.group(2).strip()}:{float(m.group(1)):g})", s)
        s = re.sub(r"(-?\d+(?:\.\d+)?)::", "", s)
        # {태그} → (태그:1.05^n), [태그] → (태그:0.95^n)
        for _ in range(6):
            s2 = re.sub(r"(\{+)([^{}]*?)(\}+)", lambda m: f"({m.group(2)}:{1.05 ** min(len(m.group(1)), len(m.group(3))):.3g})", s)
            s2 = re.sub(r"(\[+)([^\[\]]*?)(\]+)", lambda m: f"({m.group(2)}:{0.95 ** min(len(m.group(1)), len(m.group(3))):.3g})", s2)
            if s2 == s:
                break
            s = s2
    if opts.get("artist_at", True):
        s = re.sub(r"\bartist:\s*", "@", s)
    if opts.get("underscores", False):
        s = re.sub(r"(?<!score)_(?!\d)", " ", s)
    s = re.sub(r"\s*,\s*(,\s*)+", ", ", s).strip().strip(",").strip()
    return s


def find_nais3_backups(base):
    out = []
    try:
        for p in Path(base).glob("*.json"):
            if "nais" in p.name.lower():
                out.append(str(p))
    except OSError:
        pass
    return out


def import_nais3(path, opts, dry_run=True):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if raw.get("_app") is None or "tables" not in raw:
        raise ValueError("NAIS3 백업 형식이 아닙니다(tables 항목 없음).")
    t = raw["tables"]
    lib = load()
    src = f"NAIS3 ({Path(path).name})"
    stamp = _now()
    new = {"fixed": [], "char_folders": [], "characters": [], "scene_groups": [], "scenes": []}
    samples = []
    fmap = {}
    for f in t.get("character_folders", []):
        nf = {"id": _id(), "name": f.get("name") or "폴더", "color": f.get("color"), "collapsed": bool(f.get("collapsed")),
              "sort": f.get("sort_order", 0), "source": src, "created": stamp}
        fmap[f["id"]] = nf["id"]
        new["char_folders"].append(nf)
    for c in t.get("character_prompts", []):
        conv = nai_convert(c.get("prompt") or "", opts)
        nc = {"id": _id(), "name": c.get("name") or "캐릭터", "folder_id": fmap.get(c.get("folder_id")),
              "prompt": conv, "negative": nai_convert(c.get("negative_prompt") or "", opts),
              "original_prompt": c.get("prompt"), "original_negative": c.get("negative_prompt"),
              "sort": c.get("sort_order", 0), "source": src, "created": stamp,
              "nai_enabled": bool(c.get("enabled"))}
        new["characters"].append(nc)
        if len(samples) < 3 and c.get("prompt") and conv != c.get("prompt"):
            samples.append({"kind": "캐릭터", "name": nc["name"], "before": c["prompt"][:160], "after": conv[:160]})
    gmap = {}
    for g in t.get("scene_presets", []):
        ng = {"id": _id(), "name": g.get("name") or "씬 그룹", "width": g.get("default_width"),
              "height": g.get("default_height"), "sort": g.get("sort_order", 0), "source": src, "created": stamp}
        gmap[g["id"]] = ng["id"]
        new["scene_groups"].append(ng)
    for s in t.get("gen_scenes", []):
        gid = gmap.get(s.get("preset_id"))
        if gid is None:
            if "_orphan" not in gmap:
                og = {"id": _id(), "name": "NAIS3 그룹 없음", "width": None, "height": None, "sort": 999,
                      "source": src, "created": stamp}
                gmap["_orphan"] = og["id"]
                new["scene_groups"].append(og)
            gid = gmap["_orphan"]
        conv = nai_convert(s.get("prompt") or "", opts)
        ns = {"id": _id(), "name": s.get("name") or "씬", "group_id": gid, "prompt": conv,
              "negative": nai_convert(s.get("negative_prompt") or "", opts),
              "original_prompt": s.get("prompt"), "width": s.get("width"), "height": s.get("height"),
              "count": max(1, int(s.get("reserve_count") or 1)), "sort": s.get("sort_order", 0),
              "source": src, "created": stamp}
        new["scenes"].append(ns)
        if len([x for x in samples if x["kind"] == "씬"]) < 2 and s.get("prompt") and conv != s.get("prompt"):
            samples.append({"kind": "씬", "name": ns["name"], "before": s["prompt"][:160], "after": conv[:160]})
    for p in t.get("prompt_presets", []):
        conv = nai_convert(p.get("prompt") or "", opts)
        nf = {"id": _id(), "name": p.get("name") or "고정 프롬프트", "front": conv, "back": "",
              "negative": nai_convert(p.get("negative_prompt") or "", opts),
              "original_prompt": p.get("prompt"), "original_negative": p.get("negative_prompt"),
              "sort": p.get("sort_order", 0), "source": src, "created": stamp,
              "note": "NAIS3 프리셋에서 가져옴. Anima 권장 순서(작가 태그는 캐릭터 뒤)를 원하면 작가 태그를 '뒤 고정' 칸으로 옮기세요."}
        new["fixed"].append(nf)
        if len([x for x in samples if x["kind"] == "고정"]) < 2 and p.get("prompt") and conv != p.get("prompt"):
            samples.append({"kind": "고정", "name": nf["name"], "before": p["prompt"][:160], "after": conv[:160]})
    summary = {k: len(v) for k, v in new.items()}
    summary["character_refs_skipped"] = len(t.get("charref_images", []))
    summary["vibes_skipped"] = len(t.get("vibe_images", []))
    summary["fragments_skipped"] = len(t.get("fragments", []))
    res = {"summary": summary, "samples": samples, "source": src, "dry_run": dry_run,
           "notes": ["NovelAI 전용 캐릭터 위치(center_x/y)·캐릭터 참조 이미지·바이브 이미지는 로컬 모델에 대응 기능이 없어 가져오지 않습니다.",
                     "원본 문장은 original_prompt 로 함께 보관합니다."]}
    if not dry_run:
        with _lock:
            lib = load()
            for k, v in new.items():
                lib[k].extend(v)
            save(lib)
    return res


def export_library():
    return load()


# ====================================================================== 선별(큐레이션)
STATUSES = ("pick", "hold", "reject")


def cur_load():
    with _lock:
        if CUR_FILE.exists():
            try:
                return json.loads(CUR_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"items": {}, "moved": {}}


_CUR_VIEW = {"sig": None, "data": None}


def cur_view():
    """읽기 전용 선별 상태. 파일이 바뀌지 않았으면 다시 읽지 않는다(수 MB 를 요청마다 파싱하지 않게).
    돌려준 값은 여러 요청이 함께 쓰므로 절대 고치지 말 것 — 고칠 때는 cur_load() 로 새로 읽는다."""
    try:
        st = CUR_FILE.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {"items": {}, "moved": {}}
    v = _CUR_VIEW
    if v["sig"] == sig and v["data"] is not None:
        return v["data"]
    data = cur_load()
    _CUR_VIEW.update(sig=sig, data=data)
    return data


def cur_save(c):
    with _lock:
        # 들여쓰기 없이 저장: 들여쓰기를 켜면 파이썬 인코더(느림)를 써서 ★ 한 번 누를 때마다 수 MB 를 느리게 다시 쓴다
        tmp = CUR_FILE.with_suffix(CUR_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(c, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, CUR_FILE)
        _CUR_VIEW.update(sig=None, data=None)


def curate(rels, status):
    if status not in STATUSES + ("none",):
        raise ValueError("알 수 없는 선별 상태")
    with _lock:
        c = cur_load()
        for r in rels:
            if status == "none":
                c["items"].pop(r, None)
            else:
                c["items"][r] = {"status": status, "updated": _now()}
        cur_save(c)
        return len(rels)


def resolve_rel(rel, c=None):
    c = c or cur_load()
    return c.get("moved", {}).get(rel, rel)


def _export_copies(src):
    """정확한 규격 내보내기 사본('<이름>_export_1080x1920.png' 등)."""
    return sorted(src.parent.glob(src.stem + "_export_*" + src.suffix))


def export_status(status, folder_name):
    """선별 상태 이미지들을 '출력 이미지/선별/<이름>' 으로 복사(원본은 그대로)."""
    safe = re.sub(r'[\\/:*?"<>|]+', "_", (folder_name or "").strip()) or time.strftime("%Y-%m-%d_%H%M%S")
    dst = OUTPUT_DIR / "선별" / safe
    dst.mkdir(parents=True, exist_ok=True)
    c = cur_load()
    n = 0
    for rel, v in c["items"].items():
        if v.get("status") != status:
            continue
        src = OUTPUT_DIR / resolve_rel(rel, c)
        if src.exists():
            shutil.copy2(src, dst / src.name)
            meta = src.with_suffix(".json")
            if meta.exists():
                shutil.copy2(meta, dst / meta.name)
            for ex in _export_copies(src):
                shutil.copy2(ex, dst / ex.name)
            n += 1
    return {"copied": n, "folder": str(dst)}


def move_rejected():
    """'제외' 이미지를 '출력 이미지/_제외됨' 으로 옮긴다(삭제하지 않음)."""
    dst_root = OUTPUT_DIR / "_제외됨"
    c = cur_load()
    n = 0
    for rel, v in list(c["items"].items()):
        if v.get("status") != "reject":
            continue
        cur_rel = resolve_rel(rel, c)
        if cur_rel.startswith("_제외됨/"):
            # 이전 판에서 옮길 때 남겨 둔 내보내기 사본이 있으면 마저 옮긴다
            for ex in _export_copies(OUTPUT_DIR / rel):
                ex_rel = ex.relative_to(OUTPUT_DIR).as_posix()
                (dst_root / ex_rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(ex), str(dst_root / ex_rel))
                c["moved"][ex_rel] = "_제외됨/" + ex_rel
            continue
        src = OUTPUT_DIR / cur_rel
        if not src.exists():
            continue
        dst = dst_root / cur_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        exports = _export_copies(src)
        shutil.move(str(src), str(dst))
        meta = src.with_suffix(".json")
        if meta.exists():
            shutil.move(str(meta), str(dst.with_suffix(".json")))
        for ex in exports:  # 내보내기 사본도 함께 옮기고, 원래 경로로 찾을 수 있게 기록
            ex_rel = ex.relative_to(OUTPUT_DIR).as_posix()
            shutil.move(str(ex), str(dst.parent / ex.name))
            c["moved"][ex_rel] = "_제외됨/" + ex_rel
        c["moved"][rel] = "_제외됨/" + cur_rel
        n += 1
    cur_save(c)
    return {"moved": n, "folder": str(dst_root)}


# ====================================================================== 숨기기 · 휴지통 · ZIP
def hidden_sets(c=None):
    """히스토리에서 숨긴 작업(파일은 그대로)과 휴지통으로 보낸 출력 경로.
    휴지통에서 원래 자리로 되살린 파일은 다시 있으므로 '삭제됨' 에서 빼서 저절로 다시 보이게 한다."""
    c = c or cur_load()
    hidden = set(c.get("hidden_jobs", {}))
    now = time.time()
    g = _GONE
    if g["data"] is c and now - g["at"] < _DIR_TTL:
        return hidden, g["set"]
    moved = c.get("moved", {})
    root = str(OUTPUT_DIR)
    listing = {}
    gone = set()
    for r in c.get("deleted", {}):
        d, _, name = str(moved.get(r, r)).replace("\\", "/").rpartition("/")
        names = listing.get(d)
        if names is None:
            names = listing[d] = _dir_names(os.path.join(root, d) if d else root)
        if os.path.normcase(name) not in names:
            gone.add(r)
    if _PENDING:
        gone.update(_PENDING)
    if c is _CUR_VIEW["data"]:
        _GONE.update(data=c, set=gone, at=now)
    return hidden, gone


# 휴지통으로 보낸 파일이 정말 없는지 확인할 때 쓰는 폴더 목록 캐시.
# 예전엔 요청마다 '삭제됨' 기록 전부(수만 개)를 파일 하나씩 확인해서 갤러리·히스토리가 1초 넘게 걸렸다.
_DIR_TTL = 15.0  # 초. Windows 휴지통에서 되살린 파일은 늦어도 이 시간 뒤에 다시 보인다
_DIR_CACHE = {}
_GONE = {"data": None, "set": None, "at": 0.0}


def _dir_names(d):
    now = time.time()
    hit = _DIR_CACHE.get(d)
    if hit and now - hit[0] < _DIR_TTL:
        return hit[1]
    try:
        with os.scandir(d) as it:
            names = frozenset(os.path.normcase(e.name) for e in it)
    except OSError:
        names = frozenset()  # 폴더가 없으면 그 안의 파일도 없다
    _DIR_CACHE[d] = (now, names)
    return names


def forget_recycled(live_rels, live_jobs):
    """기록 정리 뒤: 기록이 없어진 이미지의 '삭제됨'·'갤러리 숨김'·'숨긴 작업' 표시도 지운다. 남은 삭제 표시 수를 돌려준다."""
    with _lock:
        if CUR_FILE.exists():  # 정리 전 상태를 하나 남겨 둔다
            shutil.copy2(CUR_FILE, CUR_FILE.with_name("curation.before_cleanup.json"))
        c = cur_load()
        for key, live in (("deleted", live_rels), ("gal_hidden", live_rels), ("hidden_jobs", live_jobs)):
            if isinstance(c.get(key), dict):
                c[key] = {k: v for k, v in c[key].items() if k in live}
        cur_save(c)
        invalidate_file_cache()
        return len(c.get("deleted") or {})


def invalidate_file_cache():
    """앱이 출력 파일을 지우거나 옮긴 직후에 부른다(바로 반영되게)."""
    _DIR_CACHE.clear()
    _GONE.update(data=None, set=None, at=0.0)


def gal_hidden(c=None):
    """선별 갤러리에서만 숨긴 출력 경로(파일·★선별 표시·LoRA 데이터셋은 그대로)."""
    c = c or cur_load()
    return set(c.get("gal_hidden", {}))


def hide_gallery(rels, hidden=True):
    with _lock:
        c = cur_load()
        h = c.setdefault("gal_hidden", {})
        n = 0
        for r in rels or []:
            if not isinstance(r, str) or not r or ".." in r:
                continue
            if hidden and r not in h:
                h[r] = _now()
                n += 1
            elif not hidden and r in h:
                h.pop(r)
                n += 1
        cur_save(c)
        return n


def unhide_gallery_all():
    with _lock:
        c = cur_load()
        n = len(c.get("gal_hidden", {}))
        c["gal_hidden"] = {}
        cur_save(c)
        return n


def hide_jobs(ids, hidden=True):
    with _lock:
        c = cur_load()
        h = c.setdefault("hidden_jobs", {})
        n = 0
        for i in ids or []:
            if hidden and i not in h:
                h[i] = _now()
                n += 1
            elif not hidden and i in h:
                h.pop(i)
                n += 1
        cur_save(c)
        return n


def clear_history_view(ts):
    """히스토리 전체 숨기기: 이 시각까지 끝난 기록을 히스토리 패널에서만 숨긴다(파일·선별 갤러리는 그대로)."""
    with _lock:
        c = cur_load()
        c["history_cleared_at"] = ts
        cur_save(c)


def unhide_all():
    with _lock:
        c = cur_load()
        n = len(c.get("hidden_jobs", {}))
        c["hidden_jobs"] = {}
        c.pop("history_cleared_at", None)
        cur_save(c)
        return n


def _send_to_recycle_bin(paths):
    """Windows 휴지통으로 보낸다(되살릴 수 있음). Windows 가 아니면 출력 폴더의 _삭제됨 으로 옮긴다."""
    paths = [str(p) for p in paths if Path(p).exists()]
    if not paths:
        return 0
    if os.name != "nt":
        root = OUTPUT_DIR / "_삭제됨"
        for p in paths:
            rel = Path(p).resolve().relative_to(OUTPUT_DIR.resolve())
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(p, str(root / rel))
        return len(paths)
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    done = 0
    for i in range(0, len(paths), 100):
        chunk = [str(Path(p).resolve()) for p in paths[i:i + 100]]
        s = "\0".join(chunk) + "\0\0"
        buf = (ctypes.c_wchar * len(s))(*s)
        op = SHFILEOPSTRUCTW(None, FO_DELETE, ctypes.cast(buf, wintypes.LPCWSTR), None,
                             FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
        r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if r != 0 or op.fAnyOperationsAborted:
            raise OSError(f"휴지통으로 보내지 못했습니다(코드 {r})")
        done += len(chunk)
    return done


# ====================================================================== LoRA 학습 데이터셋 (출력 이미지/선별/LoRA)
LORA_SET_DIR = OUTPUT_DIR / "선별" / "LoRA"
# 여러 LoRA 데이터셋 (2026-11-16): 이름이 비면 '선별/LoRA', 있으면 '선별/LoRA_<이름>'. 고른 세트는 data/lora_set.json 에 기억
_LORA_SET_STATE = DATA_DIR / "lora_set.json"


def lora_set_dir(name):
    name = re.sub(r"[^0-9A-Za-z가-힣_\-]", "", str(name or ""))[:40]
    return (OUTPUT_DIR / "선별" / ("LoRA_" + name if name else "LoRA")), name


def lora_set_switch(name):
    """학습 데이터셋 폴더를 바꾼다(기존 폴더는 그대로 둠). trainer 의 폴더도 같이 바꾼다."""
    global LORA_SET_DIR
    d, name = lora_set_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    LORA_SET_DIR = d
    try:
        import trainer
        trainer.DATASET_DIR = d
    except Exception:
        pass
    _atomic_write(_LORA_SET_STATE, {"name": name})
    return {"name": name, "folder": str(d), "sets": lora_set_list()}


def lora_set_list():
    base = OUTPUT_DIR / "선별"
    out = []
    if base.is_dir():
        for f in sorted(base.iterdir()):
            if f.is_dir() and (f.name == "LoRA" or f.name.startswith("LoRA_")):
                n = len([x for x in f.iterdir() if x.suffix.lower() in (".png", ".webp", ".jpg", ".jpeg")])
                out.append({"name": "" if f.name == "LoRA" else f.name[5:], "folder": str(f), "images": n})
    return out


def lora_set_restore():
    try:
        st = json.loads(_LORA_SET_STATE.read_text(encoding="utf-8"))
        if st.get("name"):
            lora_set_switch(st["name"])
    except Exception:
        pass
_TAG_GROUPS = {
    "배경": [("흰·단색 배경", ("white background", "simple background", "grey background", "gray background",
                              "transparent background", "black background", "gradient background")),
             ("배경 있음", None)],
    "구도": [("얼굴·초상", ("portrait", "close-up", "face focus")), ("상반신", ("upper body",)),
             ("카우보이 샷", ("cowboy shot",)), ("전신", ("full body",)), ("구도 태그 없음", None)],
    "자세": [("서기", ("standing",)), ("앉기", ("sitting", "seiza", "kneeling", "squatting")),
             ("눕기", ("lying", "on back", "on stomach")), ("뒷모습·옆모습", ("from behind", "from side")),
             ("위·아래에서", ("from above", "from below")), ("자세 태그 없음", None)],
    "체형": [("납작·작음", ("flat chest", "small breasts")), ("보통", ("medium breasts",)),
             ("큼", ("large breasts", "huge breasts", "gigantic breasts")), ("체형 태그 없음", None)],
}


def lora_names():
    """LoRA 폴더에 있는 이미지 파일 이름(소문자). 사용자가 직접 넣거나 뺀 것도 그대로 반영된다."""
    if not LORA_SET_DIR.is_dir():
        return set()
    return {f.name.lower() for f in LORA_SET_DIR.iterdir() if f.suffix.lower() in (".png", ".webp", ".jpg", ".jpeg")}


def lora_add(rels):
    """고른 이미지를 LoRA 폴더로 복사(원본은 그대로). 같은 이름이 이미 있으면 건너뛴다."""
    LORA_SET_DIR.mkdir(parents=True, exist_ok=True)
    c = cur_load()
    added, already, missing = 0, 0, 0
    for rel in rels:
        src = OUTPUT_DIR / resolve_rel(rel, c)
        if not src.exists():
            missing += 1
            continue
        dst = LORA_SET_DIR / src.name
        if dst.exists():
            already += 1
            continue
        shutil.copy2(src, dst)
        meta = src.with_suffix(".json")
        if meta.exists():
            shutil.copy2(meta, dst.with_suffix(".json"))
        added += 1
    return {"added": added, "already": already, "missing": missing, "folder": str(LORA_SET_DIR),
            "total": len(lora_names())}


def lora_remove(rels):
    """LoRA 폴더의 사본(이미지·.json·캡션 .txt)만 휴지통으로 보낸다. 원본은 건드리지 않는다."""
    c = cur_load()
    files = []
    for rel in rels:
        name = Path(resolve_rel(rel, c)).name
        d = LORA_SET_DIR / name
        files += [x for x in (d, d.with_suffix(".json"), d.with_suffix(".txt")) if x.exists()]
    n = _send_to_recycle_bin(files)
    return {"removed_files": n, "total": len(lora_names())}


_CAP_DROP = {"lineless", "anime coloring", "masterpiece", "best quality", "newest", "highres", "absurdres",
             "very aesthetic", "character focus"}
_CAP_FIX = {"1 girl": "1girl", "1 boy": "1boy", "tow-tone hair": "two-tone hair"}


def caption_from_prompt(prompt, trigger):
    """생성 프롬프트 → 학습 캡션: 화가(@)·화질·스타일 태그와 가중치 괄호를 빼고 트리거를 맨 앞에 붙인다."""
    p = re.sub(r"\\([()])", r"\1", prompt or "")
    # 가중치 0.7 이하로 살짝만 넣은 태그(예: (narrow eyes:0.5))는 그림에 뚜렷이 드러나지 않거나 화풍으로 배워야 할 특징이라 캡션에서 뺀다
    p = re.sub(r"\(([^()]*):\s*0?\.(?:[0-6]\d*|70*)\s*\)", "", p)
    p = re.sub(r":\s*[\d.]+\s*\)", ")", p)
    p = re.sub(r"[()\[\]{}]", "", p)
    out = []
    for t in p.split(","):
        t = re.sub(r"\s+", " ", t.strip().lower())
        if (not t or t.startswith("@") or t in _CAP_DROP or t.startswith("score_") or t.startswith("year ")
                or t == trigger):
            continue
        t = _CAP_FIX.get(t, t).replace("tow-tone", "two-tone")
        if t not in out:
            out.append(t)
    if "upper body" in out and "close-up" in out and "portrait" not in out:
        out.remove("close-up")
    if "apron" in out and any(x.endswith(" apron") for x in out):
        out.remove("apron")
    if not any(x in out for x in ("1girl", "1boy", "2girls", "multiple girls")):
        out.insert(0, "1girl")
    if "solo" not in out:
        out.insert(1, "solo")
    return ", ".join([trigger] + out)


def _caption_source(j):
    """캡션 재료: 고정 프롬프트(화가·화풍·눈매 블록)는 빼고 씬·캐릭터 등 나머지 조각만 쓴다.
    고정 블록이 캡션에 들어가면 화풍이 트리거가 아닌 그 태그들로 흩어진다. (2026-11-29 수정)"""
    req = j.get("request") or {}
    parts = (req.get("compose_info") or {}).get("parts") or []
    if parts:
        keep = [str(x.get("text") or "") for x in parts if not str(x.get("kind") or "").startswith("fixed")]
        if any(t.strip() for t in keep):
            return ", ".join(keep)
    prompt = (j.get("effective") or {}).get("prompt_original") or ""
    # 조각 정보가 없는 옛 기록: 라이브러리의 고정 블록 문구를 프롬프트에서 지운다
    try:
        for f in load().get("fixed") or []:
            for k in ("front", "back"):
                t = (f.get(k) or "").strip().rstrip(",").strip()
                if t and t in prompt:
                    prompt = prompt.replace(t, "")
    except Exception:
        pass
    return prompt


def lora_captions(trigger, overwrite=False):
    """LoRA 폴더 이미지마다 같은 이름 .txt 캡션을 만든다(.json 의 원래 프롬프트 기준). 기존 캡션은 overwrite 일 때만 바꾼다."""
    trigger = re.sub(r"[^A-Za-z0-9_\-]", "", trigger or "") or "lora"
    made, kept, no_meta = 0, 0, []
    for n in sorted(lora_names()):
        img = next((f for f in LORA_SET_DIR.iterdir() if f.name.lower() == n), None)
        if not img:
            continue
        txt = img.with_suffix(".txt")
        if txt.exists() and not overwrite:
            kept += 1
            continue
        meta = img.with_suffix(".json")
        try:
            j = json.loads(meta.read_text(encoding="utf-8"))
            prompt = _caption_source(j)
        except Exception:
            no_meta.append(img.name)
            continue
        cap = caption_from_prompt(prompt, trigger)
        # 생성 때 쓴 다른 LoRA 트리거(예: illust_v10)는 캡션에서 뺀다
        old_trg = {str(l.get("name") or "").strip().lower() for l in ((j.get("request") or {}).get("loras") or [])}
        old_trg |= {str(l.get("trigger") or "").strip().lower() for l in ((j.get("request") or {}).get("loras") or [])}
        old_trg.discard(trigger.lower()); old_trg.discard("")
        if old_trg:
            cap = ", ".join(t for t in cap.split(", ") if t.lower() not in old_trg)
        txt.write_text(cap, encoding="utf-8")
        made += 1
    return {"made": made, "kept": kept, "no_meta": no_meta, "trigger": trigger}


def _tags(prompt):
    t = re.sub(r"\\[()]", "", prompt or "")
    t = re.sub(r"[()\[\]{}]", ",", t)
    t = re.sub(r":[\d.]+", "", t)
    return {x.strip().lower().replace("_", " ") for x in t.split(",") if x.strip()}


_LORA_SUM = {}


def lora_summary():
    """LoRA 폴더 이미지의 다양성 요약: 배경·구도·자세·체형·캐릭터 분포와 쏠림 경고."""
    names = sorted(lora_names())
    metas = {}
    sig = [str(LORA_SET_DIR), tuple(names)]
    if LORA_SET_DIR.is_dir():
        with os.scandir(LORA_SET_DIR) as it:
            for e in it:
                if e.name.lower().endswith(".json"):
                    metas[e.name.lower()] = Path(e.path)
                    try:
                        s = e.stat()
                        sig.append((e.name, s.st_mtime_ns, s.st_size))
                    except OSError:
                        pass
    sig = (sig[0], sig[1], tuple(sorted(sig[2:])))
    if _LORA_SUM.get("sig") == sig:
        return _LORA_SUM["data"]
    groups = {g: {lab: 0 for lab, _ in opts} for g, opts in _TAG_GROUPS.items()}
    chars, no_meta = {}, 0
    for n in names:
        real = metas.get((Path(n).stem + ".json").lower())
        if not real:
            no_meta += 1
            continue
        try:
            j = json.loads(real.read_text(encoding="utf-8"))
        except Exception:
            no_meta += 1
            continue
        e = j.get("effective") or {}
        tags = _tags(e.get("prompt_original") or e.get("prompt_effective") or "")
        for g, opts in _TAG_GROUPS.items():
            hit = None
            for lab, keys in opts:
                if keys and any(k in tags for k in keys):
                    hit = lab
                    break
            groups[g][hit or opts[-1][0]] += 1
        for ch in ((j.get("request") or {}).get("compose_info") or {}).get("characters") or ["(캐릭터 없음)"]:
            chars[ch] = chars.get(ch, 0) + 1
    total, known = len(names), len(names) - no_meta
    warn = []
    if total < 20:
        warn.append(f"{total}장: 스타일 LoRA 는 보통 30~50장 이상 권장")
    if known:
        if groups["배경"]["흰·단색 배경"] / known > 0.6:
            warn.append(f"흰·단색 배경 {groups['배경']['흰·단색 배경']}/{known}: 배경 있는 장을 더 넣으세요(배경까지 학습됨)")
        for g in ("구도", "자세", "체형"):
            lab, cnt = max(((k, v) for k, v in groups[g].items() if not k.endswith("없음")), key=lambda x: x[1], default=(None, 0))
            if lab and cnt / known > 0.6:
                warn.append(f"{g}{'이' if g == '체형' else '가'} '{lab}' 에 쏠림 ({cnt}/{known})")
        if len(chars) > 1:
            top, cnt = max(chars.items(), key=lambda x: x[1])
            if cnt / known > 0.3:
                warn.append(f"'{top}' 이(가) {cnt}/{known}장: 캐릭터 하나가 너무 많으면 그 캐릭터 특징까지 굳습니다")
    out = {"folder": str(LORA_SET_DIR), "total": total, "no_meta": no_meta, "groups": groups,
           "characters": dict(sorted(chars.items(), key=lambda x: -x[1])), "warnings": warn}
    _LORA_SUM.update(sig=sig, data=out)
    return out


_PENDING = set()  # 휴지통으로 보내는 중인 출력(파일이 아직 남아 있을 수 있음). 화면에서는 이미 지운 것으로 본다
_RECYCLE_LOCK = threading.Lock()


def recycle_outputs(rels, thumb_dir=None, wait=False):
    """출력 이미지(+ .json, 내보내기 사본)를 휴지통으로 보내고 '삭제됨' 으로 기록한다.
    '삭제됨' 기록만 바로 남기고 돌아가며, 파일을 실제로 휴지통에 넣는 일(수백~수천 개면 오래 걸림)은 뒤에서 한다."""
    rels = list(dict.fromkeys(rels))
    with _lock:
        c = cur_load()
        moved = c.get("moved", {})
        real = {rel: moved.get(rel, rel) for rel in rels}
        dl = c.setdefault("deleted", {})
        for rel in rels:
            dl[rel] = _now()
            c["items"].pop(rel, None)
        _PENDING.update(rels)
        cur_save(c)
        _GONE.update(data=None, set=None, at=0.0)
    t = threading.Thread(target=_recycle_worker, args=(real, thumb_dir), daemon=True)
    t.start()
    if wait:
        t.join()
    return {"images": len(rels), "background": not wait}


def _recycle_worker(real, thumb_dir):
    with _RECYCLE_LOCK:  # 한 번에 한 묶음씩
        try:
            listing = {}
            files = []
            for rr in real.values():
                src = OUTPUT_DIR / rr
                info = listing.get(src.parent)
                if info is None:
                    try:
                        names = os.listdir(src.parent)
                    except OSError:
                        names = []
                    exports = {}  # (원본 이름 앞부분, 확장자) → 내보내기 사본들
                    for n in names:
                        low = n.lower()
                        ext = os.path.splitext(low)[1]
                        pos = low.find("_export_")
                        while pos >= 0:
                            exports.setdefault((low[:pos], ext), []).append(n)
                            pos = low.find("_export_", pos + 1)
                    info = listing[src.parent] = ({n.lower() for n in names}, exports)
                have, exports = info
                group = [p for p in (src, src.with_suffix(".json")) if p.name.lower() in have]
                group += [src.parent / n for n in exports.get((src.stem.lower(), src.suffix.lower()), [])]
                files.extend(group)
            _send_to_recycle_bin(files)
            if thumb_dir:
                for rr in real.values():
                    try:
                        (Path(thumb_dir) / (rr + ".jpg")).unlink()
                    except OSError:
                        pass
        except Exception as e:
            # 휴지통으로 못 보낸 파일은 '삭제됨' 표시를 풀어 갤러리에 다시 보이게 한다(파일은 그대로 있음)
            print(f"[휴지통] 일부 파일을 보내지 못했습니다: {e}")
            try:
                with _lock:
                    c = cur_load()
                    dl = c.get("deleted", {})
                    for rel, rr in real.items():
                        if (OUTPUT_DIR / rr).exists():
                            dl.pop(rel, None)
                    cur_save(c)
            except Exception:
                pass
        finally:
            _PENDING.difference_update(real)
            invalidate_file_cache()


IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def strip_image_meta(path):
    """이미지 메타데이터를 뺀 사본(bytes)을 만든다. 원본 파일은 건드리지 않는다.
    - PNG: 텍스트 청크(ComfyUI prompt·workflow, NAI Comment 등)·EXIF·XMP 제거, 알파 채널 최하위 비트(NAI stealth_pnginfo) 지움
    - JPEG: EXIF·XMP·IPTC·주석 제거(quality='keep' 으로 화질 그대로, ICC 색 프로필만 유지)
    - WebP: EXIF·XMP 제거, 무손실로 다시 저장
    픽셀은 알파 최하위 비트 말고는 바뀌지 않는다."""
    import io
    from PIL import Image
    with Image.open(path) as im:
        fmt = im.format
        im.load()
        icc = im.info.get("icc_profile")
        if fmt in ("PNG", "WEBP"):
            im = _strip_alpha_lsb(im)
        else:
            im = im.copy()
        im.info = {}  # 원본에서 딸려 온 정보(텍스트·주석·XMP 등)를 저장에 넘기지 않는다
        buf = io.BytesIO()
        kw = {"icc_profile": icc} if icc else {}
        if fmt == "PNG":
            im.save(buf, "PNG", compress_level=9, **kw)
        elif fmt == "JPEG":
            try:
                im.save(buf, "JPEG", quality="keep", **kw)
            except (ValueError, OSError):  # 'keep' 을 못 쓰는 드문 경우(그림이 이미 다시 그려진 경우 등)
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=95, subsampling=0, **kw)
        elif fmt == "WEBP":
            im.save(buf, "WEBP", lossless=True, quality=100, **kw)
        else:
            raise ValueError(f"지원하지 않는 형식: {fmt}")
        return buf.getvalue()


def _strip_alpha_lsb(im):
    """알파 채널에 숨긴 정보(최하위 비트) 지우기. 알파가 전부 같은 값이면 알파를 아예 뺀다."""
    from PIL import Image
    if im.mode == "RGBA":
        a = im.getchannel("A")
        lo, hi = a.getextrema()
        if lo == hi:
            return im.convert("RGB")
        r, g, b, _ = im.split()
        return Image.merge("RGBA", (r, g, b, a.point(lambda x: x & 254)))
    if im.mode == "LA":
        l, a = im.split()
        lo, hi = a.getextrema()
        if lo == hi:
            return im.convert("L")
        return Image.merge("LA", (l, a.point(lambda x: x & 254)))
    if im.mode == "P" and "transparency" in im.info:
        return im.convert("RGB")
    return im.copy()


def export_zip(rels, name, include_json=False, strip_meta=True, scene_names=None):
    """골라 둔 이미지를 '출력 이미지/선별/<이름>.zip' 으로 묶는다(PNG 는 이미 압축돼 있어 저장 방식).
    strip_meta: ZIP 에 넣는 이미지 사본에서 메타데이터(EXIF·프롬프트·워크플로·알파 숨김 정보)를 뺀다. 원본은 그대로.
    scene_names: {rel: 씬 이름} 이 있으면 ZIP 안 파일 이름을 '<씬 이름>_<번호>' 로 바꾼다(씬마다 1부터, 오래된 것부터).
    씬이 없는 이미지는 원래 파일 이름 그대로."""
    import zipfile
    safe = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()) or time.strftime("%Y-%m-%d_%H%M%S")
    dst_dir = OUTPUT_DIR / "선별"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"{safe}.zip"
    k = 1
    while dst.exists():
        dst = dst_dir / f"{safe}_{k}.zip"
        k += 1
    c = cur_load()
    used, n = set(), 0
    stripped, failed = 0, []
    seq = {}
    tmp = dst.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
        for rel in rels:
            src = OUTPUT_DIR / resolve_rel(rel, c)
            if not src.exists():
                continue
            group = [src] + _export_copies(src) + ([src.with_suffix(".json")] if include_json else [])
            base = None
            sname = re.sub(r'[\\/:*?"<>|]+', "_", ((scene_names or {}).get(rel) or "").strip()).strip(". ")
            if sname:
                k = seq.get(sname, 0) + 1
                while any(u.startswith(f"{sname}_{k}.") or u.startswith(f"{sname}_{k}_export_") for u in used):
                    k += 1
                seq[sname] = k
                base = f"{sname}_{k}"
            for f in group:
                if not f.exists():
                    continue
                # 같은 묶음(원본·규격 사본·생성 정보)은 원본 이름 부분만 바꾼다: X.png→aaa_1.png, X_export_1080x1920.png→aaa_1_export_1080x1920.png
                arc = (base + f.name[len(src.stem):]) if base and f.name.startswith(src.stem) else f.name
                if arc in used:
                    arc = f"{src.parent.name}_{arc}"
                used.add(arc)
                if strip_meta and f.suffix.lower() in IMG_EXTS:
                    try:
                        zi = zipfile.ZipInfo(arc, time.localtime(f.stat().st_mtime)[:6])
                        z.writestr(zi, strip_image_meta(f), compress_type=zipfile.ZIP_STORED)
                        stripped += 1
                        continue
                    except Exception as e:  # 실패한 파일은 넣지 않는다(메타데이터가 남은 원본이 섞이지 않게)
                        failed.append(f"{f.name}: {e}")
                        continue
                z.write(f, arc)
            n += 1
    os.replace(tmp, dst)
    return {"count": n, "file": str(dst), "rel": dst.relative_to(OUTPUT_DIR).as_posix(),
            "bytes": dst.stat().st_size, "strip_meta": bool(strip_meta), "stripped": stripped,
            "strip_failed": failed[:20], "strip_failed_n": len(failed)}
