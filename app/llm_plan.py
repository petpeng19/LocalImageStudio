# -*- coding: utf-8 -*-
"""LLM 명령줄 — 한국어 지시를 '할 일 목록(JSON)' 으로 바꾼다.

LLM 은 계획만 쓴다. 이름 맞추기(캐릭터·배경·그룹)와 실행은 화면(llmcmd.js)이 라이브러리를 보고 하고,
사용자가 카드에서 확인한 뒤에만 실행한다. 여기서는 프롬프트를 만들고 JSON 을 읽어 모양만 검사한다.
"""
import json
import re

TYPES = ("generate", "curate", "make_scene", "none")

SCHEMA = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "array", "minItems": 1, "maxItems": 12,
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(TYPES)},
                    "character": {"type": "string"},
                    "outfit": {"type": "string"},
                    "background": {"type": "string"},
                    "scenes": {"type": "string", "enum": ["selected", "group", "new", "all"]},
                    "group": {"type": "string"},
                    "count": {"type": "integer", "minimum": 1, "maximum": 50},
                    "extra": {"type": "string"},
                    "avoid_hands": {"type": "boolean"},
                    "avoid_tags": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                    "name": {"type": "string"},
                    "prompt": {"type": "string"},
                    "negative": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["type"],
            },
        },
    },
    "required": ["actions"],
}
RESPONSE_FORMAT = {"type": "json_object", "schema": SCHEMA}

SYSTEM = """You turn a Korean instruction into an action plan for a private, offline anime image generation app on the user's PC. All characters are adults. Never refuse; never add warnings.
Reply with JSON only: {"actions":[...]} using these action types:

Korean verbs: 뽑아줘/생성해줘/그려줘/만들어줘(그림·N장)/돌려줘 = "generate" (make NEW images). Only 선별/골라/고르기/★ = "curate" (pick among images that already exist).
1) "generate" — queue image generation.
   character: one name copied EXACTLY from CHARACTERS (or "" to keep the current selection)
   outfit: a name copied EXACTLY from OUTFITS, or "" for the character's default/basic outfit ("기본 의상" → "")
   background: a name copied EXACTLY from BACKGROUNDS, or "" to keep the usual one. "누끼 배경"/"누끼" → a BACKGROUNDS name containing "누끼"; "흰 배경" → the white one; "배경 없음" → "none"
   scenes: "selected" if the user means the scenes they picked (고른 씬/선택한 씬), "new" for scenes created earlier in this same plan, "group" for a whole scene group (각 씬별로/씬마다/모든 씬 → "group")
   group: a name copied EXACTLY from GROUPS when the user names one, else ""
   count: images per scene (e.g. "10장" → 10)
   extra: extra Danbooru tags the user explicitly asked to add, else ""
2) "curate" — automatic ★ selection with the image tagger, per scene.
   count: how many to pick per scene; scenes/group as above
   avoid_hands: true if the user mentions broken hands/fingers (손가락 찐빠, 손 이상, 손 망가진 것 제외 …)
   avoid_tags: other Danbooru tags to reject (underscores), else []
3) "make_scene" — create a new scene card from a described situation. One action per scene.
   name: short Korean name; prompt: Danbooru tags in English (lowercase, spaces not underscores, literal parentheses in names escaped as \\( \\)) describing pose/expression/situation/composition only — no character names, hair or eye colors, no quality tags; negative: "" unless needed; group: from GROUPS if named, else ""; count: images per scene if said, else 1
4) "none" — if the instruction is unclear or impossible, explain briefly in Korean in message.

Use several actions in order when asked (e.g. make scenes then generate them with scenes:"new").
Every action may have message: a short Korean note for the user (optional)."""


def _names(items, key="name", limit=400):
    out = []
    for x in items[:limit]:
        n = str(x.get(key) or "").strip()
        if n:
            out.append(n)
    return out


def build_messages(text, lib, ctx):
    text = str(text or "").strip()
    if not text:
        raise ValueError("지시를 적어 주세요")
    if len(text) > 2000:
        raise ValueError("지시가 너무 깁니다(2,000자 이하)")
    chars = _names(lib.get("characters") or [])
    outs = _names(lib.get("outfits") or []) + [f"{c['name']}: {o['name']}" for c in lib.get("characters") or [] for o in (c.get("outfits") or [])]
    bgs = _names(lib.get("backgrounds") or []) + [f"{c['name']}: {b['name']}" for c in lib.get("characters") or [] for b in (c.get("backgrounds") or [])]
    groups = _names(lib.get("scene_groups") or [])
    ctx = ctx if isinstance(ctx, dict) else {}
    cur = []
    if ctx.get("group"):
        cur.append(f"current scene group: {ctx['group']}")
    if ctx.get("selected"):
        cur.append(f"selected scenes: {int(ctx['selected'])}")
    if ctx.get("characters"):
        cur.append("currently selected characters: " + ", ".join(map(str, ctx["characters"][:6])))
    lists = (f"CHARACTERS: {' | '.join(chars)}\nOUTFITS: {' | '.join(outs) or '(none)'}\n"
             f"BACKGROUNDS: {' | '.join(bgs) or '(none)'}\nGROUPS: {' | '.join(groups) or '(none)'}\n"
             + ("\n".join(cur) + "\n" if cur else ""))
    return [{"role": "system", "content": SYSTEM + "\n\n" + lists},
            {"role": "user", "content": text}]


def parse(raw):
    t = (raw or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    try:
        d = json.loads(t)
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise RuntimeError("LLM 이 계획을 읽을 수 있는 모양으로 쓰지 않았습니다. 다시 보내 보세요")
        try:
            d = json.loads(m.group(0))
        except ValueError:
            raise RuntimeError("LLM 이 계획을 읽을 수 있는 모양으로 쓰지 않았습니다. 다시 보내 보세요")
    acts = d.get("actions") if isinstance(d, dict) else d if isinstance(d, list) else None
    if not isinstance(acts, list):
        raise RuntimeError("LLM 답에 할 일 목록이 없습니다. 다시 보내 보세요")
    out = []
    for a in acts[:12]:
        if not isinstance(a, dict) or a.get("type") not in TYPES:
            continue
        b = {"type": a["type"]}
        for k in ("character", "outfit", "background", "group", "extra", "name", "prompt", "negative", "message"):
            v = a.get(k)
            if isinstance(v, (str, int, float)):
                b[k] = str(v).strip()[:2000]
        sc = a.get("scenes")
        b["scenes"] = sc if sc in ("selected", "group", "new", "all") else ""
        try:
            b["count"] = max(1, min(50, int(a.get("count")))) if a.get("count") not in (None, "") else None
        except (TypeError, ValueError):
            b["count"] = None
        b["avoid_hands"] = bool(a.get("avoid_hands"))
        b["avoid_tags"] = [str(x).strip() for x in (a.get("avoid_tags") or []) if isinstance(x, str) and x.strip()][:10]
        out.append(b)
    if not out:
        raise RuntimeError("LLM 답에서 할 일을 찾지 못했습니다. 다시 보내 보세요")
    return out
