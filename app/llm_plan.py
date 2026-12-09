# -*- coding: utf-8 -*-
"""LLM 명령줄 — 한국어 지시를 '할 일 목록(JSON)' 으로 바꾼다.

LLM 은 계획만 쓴다. 이름 맞추기(캐릭터·배경·그룹·모델·프리셋)와 실행은 화면(llmcmd.js)이 라이브러리를 보고 하고,
사용자가 카드에서 확인한 뒤에만 실행한다. 여기서는 프롬프트를 만들고 JSON 을 읽어 모양만 검사한다.

할 일 종류를 늘릴 때: TYPES · SCHEMA · SYSTEM · parse 와 llmcmd.js 의 resolve/card/run 을 같이 고친다.
"""
import json
import re

import llm_learn
import llm_terms

TYPES = ("generate", "curate", "make_scene", "edit_scene", "make_group", "cleanup", "mark", "hide", "nukki", "lora_add",
         "export", "cancel", "free", "set_model", "set_params", "set_prompt", "select", "preset", "open", "theme",
         "model_get", "model_remove", "quit", "none")
SCREENS = ("gen", "scene", "gallery", "chat", "history", "characters", "output_folder", "image_models", "llm_models",
           "llm_helper", "auto_curate", "hidden_images", "nais_import")
STR_FIELDS = ("character", "outfit", "background", "group", "extra", "name", "prompt", "negative", "message", "target")
NUM_FIELDS = {"steps": (1, 100), "cfg": (0, 10), "width": (256, 4096), "height": (256, 4096), "seed": (0, 4294967295), "batch": (1, 8)}

SCHEMA = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "array", "minItems": 1, "maxItems": 12,
            "items": {
                "type": "object",
                # 순서가 중요하다: llama.cpp 문법은 이 순서대로만 쓰게 하므로, 모델이 쓰고 싶어 하는 순서(무엇을 → 어떻게 → 내용)로 둔다.
                # 글 길이도 묶는다 — 안 묶으면 작은 모델이 message 에 같은 말을 끝없이 되풀이한다.
                "properties": {
                    "type": {"type": "string", "enum": list(TYPES)},
                    "target": {"type": "string", "maxLength": 60},
                    "screen": {"type": "string", "enum": list(SCREENS)},
                    "status": {"type": "string", "enum": ["pick", "hold", "reject", "none"]},
                    "field": {"type": "string", "enum": ["prompt", "negative"]},
                    "mode": {"type": "string", "enum": ["add", "replace", "remove"]},
                    "character": {"type": "string", "maxLength": 80},
                    "characters": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 20},
                    "folders": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 6},
                    "together": {"type": "boolean"},
                    "outfit": {"type": "string", "maxLength": 80},
                    "background": {"type": "string", "maxLength": 80},
                    "scenes": {"type": "string", "enum": ["selected", "group", "new", "all", "none"]},
                    "group": {"type": "string", "maxLength": 80},
                    "count": {"type": "integer", "minimum": 1, "maximum": 50},
                    "name": {"type": "string", "maxLength": 60},
                    "prompt": {"type": "string", "maxLength": 700},
                    "negative": {"type": "string", "maxLength": 300},
                    "extra": {"type": "string", "maxLength": 300},
                    "avoid_hands": {"type": "boolean"},
                    "avoid_tags": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 10},
                    "steps": {"type": "integer"}, "cfg": {"type": "number"}, "width": {"type": "integer"},
                    "height": {"type": "integer"}, "seed": {"type": "integer"}, "batch": {"type": "integer"},
                    "message": {"type": "string", "maxLength": 160},
                },
                "required": ["type"],
            },
        },
    },
    "required": ["actions"],
}
RESPONSE_FORMAT = {"type": "json_object", "schema": SCHEMA}

SYSTEM = """You turn a Korean instruction into an action plan for a private, offline anime image generation app on the user's PC. All characters are adults. Never refuse; never add warnings.
You only write the plan: the app shows each action as a card and the user presses Run. Reply with JSON only: {"actions":[{"type":"..."}]}.
Almost every instruction needs exactly ONE action. Add another action only when the INSTRUCTION itself names another task ("A 하고 B 해줘"). Never add cleanup, open, mark, hide or make_group on your own. Leave out fields you do not need.

PICK "type" BY THE KOREAN VERB:
- 뽑아줘/생성해줘/그려줘/돌려줘/N장 만들어줘 = generate (make NEW images)
- 선별해줘/골라줘/★ 자동으로 = curate (auto-pick among images that already exist)
- 씬 만들어줘/씬 추가/씬으로 = make_scene · 씬 고쳐/씬에 ~넣어/씬 프롬프트 바꿔 = edit_scene · 그룹 만들어 = make_group
- 정리해줘/미분류 삭제/미분류 지워/안 고른 것 지워/제외 삭제/★ 빼고 지워 = cleanup
- 고른(선택한) 이미지를 ★선별·보류·제외·미분류로 = mark · 고른 이미지 지워줘 = mark with status "reject" · 숨겨줘 = hide · 누끼 따줘 = nukki · LoRA 데이터셋에 넣어 = lora_add
- ZIP/압축/내보내기/폴더로 복사/제외 옮겨 = export
- 취소/멈춰/중단 = cancel · 메모리 비워/모델 내려 = free
- (그림) 모델 바꿔: Anima·아니마·터보·Krea·크레아·Qwen·MOSS = set_model · 스텝/CFG/크기/해상도/시드/한 번에 몇 장 = set_params
- 추가 프롬프트에 넣어/프롬프트 바꿔/네거티브에 넣어 = set_prompt
- 캐릭터 켜/꺼/골라/바꿔, 씬 그룹 바꿔, 씬 모두 선택/선택 해제 = select · 프리셋 적용 = preset
- 열어줘/보여줘/가줘(탭·창·폴더) = open · 테마 바꿔 = theme
- 모델 받아줘/다운로드 = model_get · 모델 지워줘/삭제 = model_remove
- 앱 꺼줘/종료 = quit
- unclear, impossible, or not in this list (인페인트 붓질, LoRA 학습, 캐릭터 만들기·지우기, 씬·그룹 지우기) = none, and say in message (Korean) where the user can do it by hand.

FIELDS:
generate — character: one name copied EXACTLY from CHARACTERS ("" = keep the current selection). Two or more characters → characters: [names copied EXACTLY from CHARACTERS]. A character FOLDER ("X 폴더", "X 캐릭터들", "X 캐릭터 전부", "A - B와 C 캐릭터") → folders: [names copied EXACTLY from FOLDERS]; never list a folder's characters yourself and never write the word "캐릭터" as a name. Write ONE generate action for all of them: the app makes every character separately (one character per image; total = characters × scenes × count). together: true ONLY if the user says they must be in the SAME image (같이/함께/한 장에/투샷). Never use select for a 생성/뽑아 request. outfit: a name copied EXACTLY from OUTFITS; "" = the character's own setting ("기본 의상으로" → ""); "none" = no outfit at all (의상 없이/의상 빼고/옷 없이/의상 칸 비우고/의상은 아무 설정 없이); "no default" = only the default outfit turned off (기본 의상 제외/기본 의상 빼고). Outfit words never go into extra. background: a name copied EXACTLY from BACKGROUNDS, "" = keep; "누끼 배경"/"누끼" → the BACKGROUNDS name containing "누끼"; "흰 배경" → the white one; "배경 없음" → "none". scenes: "selected" (고른 씬/선택한 씬), "new" (scenes made earlier in this same plan), "group" (각 씬별로/씬마다/모든 씬). group: a name copied EXACTLY from GROUPS if the user names one, else "". count: images per scene ("10장" → 10). name: ONLY when the user names specific scenes to generate ("001 씬만 10장" → "001"; "001이랑 024 씬 5장씩" → "001, 024") — the scene name(s) exactly as the user wrote them, comma separated; otherwise leave it out. extra: extra Danbooru tags the user explicitly asked to add, else "".
curate — count: how many to pick per scene. scenes/group as above ("all" = every scene). avoid_hands: true if the user mentions broken hands/fingers (손가락 찐빠, 손 이상). avoid_tags: other Danbooru tags to reject (underscores), else [].
make_scene — one action per scene. name: short Korean name. prompt (required): see SCENE PROMPT RULES. negative: "" unless needed. group: from GROUPS if named, else "". count: images per scene if said, else 1.
edit_scene — name: the scene's name as the user wrote it. prompt: tags to add, or the whole new prompt. mode: "add" (default), "replace" (whole prompt), "remove" (take these tags out).
make_group — name: the new scene group's name.
cleanup — sends unpicked images (미분류 + 제외) to the Windows recycle bin; ★선별 and 보류 stay. scenes: "all" (모든 씬/전체) or "group"; group: a GROUPS name if named; name: one scene's name if the user names a single scene.
mark — status: "pick" (★선별), "hold" (보류), "reject" (제외), "none" (미분류). Applies to the images selected in the gallery.
hide — mode: "add" = hide the selected images (default), "remove" = show all hidden images again.
nukki, lora_add — no fields (apply to the images selected in the gallery).
export — target: "zip" (ZIP 으로 묶기), "folder" (★선별을 폴더로 복사), "rejected" (제외 이미지를 따로 옮기기).
cancel — target: "current" (지금 만드는 장만) or "all" (대기열 전체).
free, quit — no fields.
set_model — target: the model name as the user said it (e.g. "Krea 2", "아니마 터보").
set_params — only the ones the user gave: steps, cfg, width, height, seed, batch (images per run).
set_prompt — field: "prompt" (추가 프롬프트) or "negative". mode: "add" (default) or "replace". prompt (required): what the user said, translated into Danbooru tags.
select — characters: names copied EXACTLY from CHARACTERS; mode: "replace" (default: only these), "add" (켜줘/추가), "remove" (꺼줘/빼줘). group: a GROUPS name to switch the scene tab to. scenes: "group" = select every scene of that group, "none" = clear the scene selection.
preset — target: the preset name as the user said it.
open — screen: gen (생성), scene (씬), gallery (선별 갤러리), chat (LLM 채팅), history (기록), characters (캐릭터), output_folder (출력 폴더), image_models (이미지 모델 받기·지우기), llm_models (로컬 LLM 받기), llm_helper (LLM 도우미), auto_curate (자동 선별 창), hidden_images (숨긴 이미지), nais_import (NAIS3 가져오기). For gallery you may add name (a scene's name to show) and status (pick/hold/reject/none to filter).
theme — target: the theme name as the user said it (어두운, 밝은, 암실, 스튜디오 그레이, 서재, 한지, 팝, 시스템).
model_get, model_remove — target: the image model name as the user said it.
Write message only for type none.

SCENE PROMPT RULES (prompt of make_scene / edit_scene / set_prompt):
- English Danbooru tags only: lowercase, comma separated, spaces instead of underscores, 5 to 15 tags. Literal parentheses in names are escaped as \\( \\).
- Write ONLY what the user asked for: the act or pose, the expression, the framing/camera angle (upper body, full body, from above, pov …), and a place or props only if the user mentioned them. Do NOT invent a story, a place, clothes or a mood the user did not ask for.
- Never write character names, hair or eye colors, body type, or quality tags (masterpiece, best quality …). The app adds the character and quality tags by itself.
- If TERMS gives tags for a Korean word, use exactly those tags as the core of the scene.
- If the main word of the request is not in TERMS and you are not sure what it means, do NOT guess: return a single "none" action whose message asks in Korean what that word means.
- Several scenes asked → several make_scene actions that differ in pose or angle.
Examples: "벤치에 앉아 책 읽는 씬" → sitting, on bench, reading, holding book, looking down, park, upper body
"위에서 본 윙크하는 셀카" → selfie, from above, one eye closed, smile, looking at viewer, upper body

EXAMPLES (instruction → reply):
"대기 중인 거 다 취소해" → {"actions":[{"type":"cancel","target":"all"}]}
"안 고른 건 싹 정리해줘" → {"actions":[{"type":"cleanup","scenes":"all"}]}
"씬마다 8장씩 돌려줘" → {"actions":[{"type":"generate","scenes":"group","count":8}]}
"캐릭터에서 판타지 - 주인공들과 악당 캐릭터 전부 기본의상 제외하고 해변 그룹 씬 20장씩 생성해줘" (FOLDERS has "판타지 > 주인공들", "판타지 > 악당") → {"actions":[{"type":"generate","folders":["판타지 > 주인공들","판타지 > 악당"],"outfit":"no default","scenes":"group","group":"해변","count":20}]}
"민지랑 서연 각각 기본 그룹 3장씩, 의상 없이" → {"actions":[{"type":"generate","characters":["민지","서연"],"outfit":"none","scenes":"group","group":"기본","count":3}]}
"민지랑 서연 같이 나오게 5장씩 뽑아줘" → {"actions":[{"type":"generate","characters":["민지","서연"],"together":true,"scenes":"group","count":5}]}
"네거티브에 흐릿한 거 넣어줘" → {"actions":[{"type":"set_prompt","field":"negative","mode":"add","prompt":"blurry"}]}
"선택한 그림들 LoRA 데이터셋으로" → {"actions":[{"type":"lora_add"}]}
"보류만 갤러리에서 보여줘" → {"actions":[{"type":"open","screen":"gallery","status":"hold"}]}
"해변 씬에 미소 넣어줘" → {"actions":[{"type":"edit_scene","mode":"add","name":"해변","prompt":"smile"}]}
"해변 씬에 윙크 넣고 4장 다시 뽑아줘" → {"actions":[{"type":"edit_scene","mode":"add","name":"해변","prompt":"one eye closed"},{"type":"generate","count":4,"name":"해변"}]}
"교실 씬만 열두 장 뽑아줘" → {"actions":[{"type":"generate","count":12,"name":"교실"}]}
"크레아로 바꾸고 스텝 8 로 해줘" → {"actions":[{"type":"set_model","target":"크레아"},{"type":"set_params","steps":8}]}
"우산 쓰고 걷는 씬 하나랑 비 맞는 씬 하나 만들고 3장씩 뽑아줘" → {"actions":[{"type":"make_scene","name":"우산 쓰고 걷기","prompt":"walking, holding umbrella, rain, looking ahead, full body"},{"type":"make_scene","name":"비 맞기","prompt":"standing, rain, wet, wet clothes, looking up, upper body"},{"type":"generate","scenes":"new","count":3}]}
"뿅뿅이 씬 만들어줘" (a word you do not know and TERMS does not explain) → {"actions":[{"type":"none","message":"'뿅뿅이' 가 어떤 장면인지 알려 주세요."}]}"""

LIMITS = (("chars", 3200), ("outs", 2400), ("bgs", 2000), ("groups", 1200))


def _names(items, key="name", limit=400):
    out = []
    for x in items[:limit]:
        n = str(x.get(key) or "").strip()
        if n:
            out.append(n)
    return out


def _join(names, limit):
    out, used = [], 0
    for n in names:
        used += len(n) + 3
        if used > limit:
            out.append(f"… (+{len(names) - len(out)})")
            break
        out.append(n)
    return " | ".join(out)


def _cut(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n] + "…"


def _history(history, text):
    """채팅에서 넘어온 앞 대화(마지막 몇 마디). '그거·아까 그 씬' 같은 말을 풀 때만 쓴다."""
    if not isinstance(history, list):
        return []
    out = []
    for m in history[-6:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        c = re.sub(r"\[\[\s*실행\s*[:：][^\n]*?\]\]", "", str(m.get("content") or ""))
        c = _cut(c, 300 if m["role"] == "user" else 600)
        if c and c != text:
            out.append(("user: " if m["role"] == "user" else "assistant: ") + c)
    return out


_GENERIC = ("캐릭터", "캐릭", "인물", "전부", "모두", "character", "characters")


def folder_paths(lib):
    """캐릭터 폴더를 '부모 > 자식' 이름과 그 안(아래 폴더 포함)의 캐릭터 수로. 캐릭터가 없는 폴더는 뺀다."""
    fs = [f for f in (lib or {}).get("char_folders") or [] if isinstance(f, dict) and str(f.get("name") or "").strip()]
    by = {f.get("id"): f for f in fs}
    kids = {}
    for f in fs:
        kids.setdefault(f.get("parent_id") or None, []).append(f)
    direct = {}
    for c in (lib or {}).get("characters") or []:
        direct[c.get("folder_id")] = direct.get(c.get("folder_id"), 0) + 1

    def total(f, seen=()):
        return direct.get(f.get("id"), 0) + sum(total(k, seen + (f.get("id"),)) for k in kids.get(f.get("id"), []) if k.get("id") not in seen)

    def path(f):
        out, seen = [], set()
        while f and f.get("id") not in seen:
            seen.add(f.get("id"))
            out.append(str(f["name"]).strip())
            f = by.get(f.get("parent_id"))
        return " > ".join(reversed(out))
    return [(path(f), total(f)) for f in fs if total(f)]


def folder_members(lib, path):
    """폴더 경로('부모 > 자식') 안(아래 폴더 포함)의 캐릭터 이름."""
    fs = [f for f in (lib or {}).get("char_folders") or [] if isinstance(f, dict)]
    by = {f.get("id"): f for f in fs}

    def fpath(f):
        out, seen = [], set()
        while f and f.get("id") not in seen:
            seen.add(f.get("id"))
            out.append(str(f.get("name") or "").strip())
            f = by.get(f.get("parent_id"))
        return " > ".join(reversed(out))
    return [str(c.get("name") or "") for c in (lib or {}).get("characters") or []
            if c.get("folder_id") in by and (fpath(by[c["folder_id"]]) + " > ").startswith(path + " > ")]


_FSEP = r"[\s>\-·/()\[\]]*"
_FCUE_C = re.compile(r"\s*(?:의|에\s*있는|안의|안에\s*있는|속)?\s*(?:폴더|캐릭터|캐릭|전원|멤버)")       # 'X 캐릭터', 'X 폴더'
_FCUE_W = re.compile(r"\s*(?:전부|모두|전체|다\s|애들|들(?:[\s,.을를은는이가의도로]|$))")                  # 'X 전부' — 약한 단서(모델이 폴더라고 썼을 때만)
_FNEG = re.compile(r"(?:들)?\s*(?:쪽|애들)?\s*(?:은|는|만|도)?\s*(?:빼(?!지|앗)|제외(?!\s*하지)|말고)")
_FJOIN = re.compile(r"\s*(?:폴더)?\s*(?:과|와|랑|이랑|하고|및|그리고|,|·|/|-|>|&|\+)?\s*(?:의|안의)?\s*")
_BR = re.compile(r"[()\[\]]")


def _fpat(name):
    """띄어쓰기·'-'·'>'·괄호가 달라도 맞는 이름 패턴. '요정(인간화)' 는 '요정 인간화'·'인간화 요정' 으로도 맞춘다."""
    core = lambda s: _FSEP.join(re.escape(ch) for ch in re.sub(r"[\s()\[\]]+", "", s))   # noqa: E731
    p = core(name) + r"[)\]]?"
    m = re.fullmatch(r"\s*([^()\[\]]+?)\s*[(\[]\s*([^()\[\]]+?)\s*[)\]]\s*", name)
    if m:
        p = f"(?:{p}|{core(m.group(2))}{_FSEP}{core(m.group(1))})"
    return p


def _fkey(path):
    return _n(_BR.sub("", path.split(">")[-1]))


def folders_in_text(text, lib):
    """지시문에 나온 캐릭터 폴더 [(경로 '부모 > 자식', 어떻게 나왔나)] — 나온 순서대로.
    "char"  = 'X 캐릭터(들)', "folder" = 'X 폴더', "weak" = 'X 전부·X 들', "neg" = 'X (폴더는) 빼고·말고', "plain" = 이름만 나옴.
    긴 이름부터 찾고 찾은 자리는 가려서 '요정(인간화)' 를 '요정' 으로 또 읽지 않는다. 'X 그룹'·'X 씬' 으로 짚은 씬 그룹 이름은 먼저 가린다
    (씬 그룹 가운데 폴더와 이름이 같거나 폴더 이름으로 시작하는 것이 많다). 'A와 B 캐릭터' 처럼 이어 말한 앞 이름은 뒤 이름을 따른다."""
    text = str(text or "")
    paths = [p for p, n in folder_paths(lib) if n]
    if not paths:
        return []
    work = text
    for g in sorted({str(g.get("name") or "").strip() for g in (lib or {}).get("scene_groups") or []}, key=len, reverse=True):
        if len(_n(g)) >= 2:
            work = re.sub(_fpat(g) + r"(?=\s*(?:그룹|씬|장면))", lambda m: "\x00" * len(m.group(0)), work, flags=re.I)
    leafs = {}
    for p in paths:
        leafs.setdefault(_fkey(p), []).append(p)
    hits = []
    for leaf in sorted(leafs, key=len, reverse=True):
        if len(leaf) < 2 or leaf in _GENERIC:
            continue
        for m in list(re.finditer(_fpat(leafs[leaf][0].split(" > ")[-1]), work, re.I)):
            before = work[:m.start()]
            if "\x01" in work[m.start():m.end()] or re.match(r"\s*(?:그룹|씬|장면)", work[m.end():]):
                continue
            if re.search(r"[가-힣A-Za-z0-9]$", before) and not re.search(r"(?:에서|의|과|와|랑|하고|및)$", before):
                continue
            hits.append((m.start(), m.end(), leaf))
            work = work[:m.start()] + "\x01" * (m.end() - m.start()) + work[m.end():]
    hits.sort()

    def pick(i):   # 같은 이름의 폴더가 여럿이면: 위 폴더가 바로 앞에 나온 것 → 위 폴더가 지시문에 나온 것 → 띄어쓰기까지 같은 것 → 첫 번째
        s, e, leaf = hits[i]
        cands = leafs[leaf]
        if len(cands) == 1:
            return cands[0]
        par = lambda p: _fpat(p.split(" > ")[-2]) if " > " in p else None   # noqa: E731
        just = [p for p in cands if par(p) and re.search(par(p) + _FSEP + r"$", text[:s], re.I)]
        near = [p for p in cands if par(p) and re.search(par(p), text, re.I)]
        exact = [p for p in cands if p.split(" > ")[-1] == text[s:e]]
        return (just or (near if len(near) == 1 else []) or exact or near or cands)[0]
    res = [None] * len(hits)
    for i in range(len(hits) - 1, -1, -1):
        s, e, _leaf = hits[i]
        p, rest = pick(i), work[e:]
        m = _FCUE_C.match(rest)
        if m:
            st = "neg" if _FNEG.match(rest[m.end():]) else ("folder" if "폴더" in m.group(0) else "char")
        elif _FNEG.match(rest):
            st = "neg"
        elif i + 1 < len(hits) and _FJOIN.fullmatch(work[e:hits[i + 1][0]]) and res[i + 1][1] != "plain":
            nxt = res[i + 1]
            st = "plain" if nxt[1] == "neg" and nxt[0].startswith(p + " > ") else nxt[1]   # '작품 몬스터 폴더는 빼고' 의 앞 이름은 경로일 뿐
        elif _FCUE_W.match(rest):
            st = "weak"
        else:
            st = "plain"
        res[i] = (p, st)
    out, seen = [], set()
    for p, st in res:
        if p not in seen:
            seen.add(p)
            out.append((p, st))
    return out


# 의상을 어떻게 하라는 말인가: "none" = 의상 없이, "no default" = 기본 의상만 빼고, "" = 말 없음(캐릭터 설정대로)
_OUT_W = r"(?:의상|옷|복장|코스튬)"
_OUT_KEEP = re.compile(r"(?:빼|제외하|끄|꺼|없애|벗기|비우|지우)지\s*(?:는|도|좀)?\s*(?:말|마|않)\S*")       # '빼지 말고' = 빼지 않는다
_NO_DEFAULT = re.compile(r"기본\s*" + _OUT_W + r"\s*(?:은|는|을|를|만|도)?\s*(?:제외|빼(?!앗)|말고|끄|꺼(?!내)|없이|없애|해제)")
_NO_OUTFIT = re.compile(
    r"(?P<pre>\S*)\s*" + _OUT_W + r"\s*(?:칸|설정)?\s*(?:은|는|을|를|도)?\s*(?:전부\s*|다\s*|모두\s*)?"
    r"(?:없이|없게|없애|빼(?!앗)|제외|해제|비우|비워|끄(?!덕)|꺼(?!내)|안\s*입|아무\s*(?:설정|것|거)|설정\s*(?:없|안|하지)"
    r"|(?:입히|적용하|넣|쓰|설정하|고르)지\s*(?:는|도)?\s*(?:말|마|않))"
    r"|(?:알몸|나체|전라|누드)(?:로|으로)")
# 입힐 의상을 따로 말했으면 '의상 없이' 가 아니다('옷 안 입은 버전 말고 기본 의상으로', '수영복 의상 제외하고 나머지는 그대로')
_OUT_POS = re.compile(_OUT_W + r"\s*(?:으로|로)(?![가-힣])|입혀|입히(?!지)|입고\s|입은\s|입게|(?:의상|옷|복장|나머지)\S*\s*그대로")


def _outfit_words(lib):
    """의상 이름에만 있는 낱말('수영복', '맨발') — 'X 의상 빼고' 가 의상 하나를 가리키는지 볼 때 쓴다."""
    lib = lib or {}
    chars = {_n(w) for c in lib.get("characters") or [] for w in re.findall(r"[가-힣A-Za-z0-9]+", str(c.get("name") or ""))}
    names = [str(o.get("name") or "") for o in lib.get("outfits") or []]
    names += [str(o.get("name") or "") for c in lib.get("characters") or [] for o in (c.get("outfits") or [])]
    words = {_n(w) for n in names for w in re.findall(r"[가-힣A-Za-z0-9]+", n)}
    return {w for w in words if len(w) >= 2 and w not in chars and w not in ("기본", "의상", "옷", "복장", "코스튬")}


def outfit_mode(text, lib=None):
    t = _OUT_KEEP.sub(" ", str(text or ""))
    rest = _NO_DEFAULT.sub(" ", t)
    specific = _outfit_words(lib) if lib else set()
    for m in _NO_OUTFIT.finditer(rest):
        pre = _n(re.sub(r"[()\[\],.·:]", "", m.groupdict().get("pre") or ""))
        if pre and pre in specific:
            continue                                   # '수영복 의상 빼고' — 의상 하나를 가리킨다
        if _OUT_POS.search(rest[:m.start()] + " " + rest[m.end():]):
            continue
        return "none"
    return "no default" if rest != t else ""


_NOTE_STOP = ("사용자", "생성", "캐릭터", "씬", "그룹", "프롬프트", "설정", "의상", "이미지", "선별", "대상", "장씩", "원한", "선호", "좋아", "싫어",
              "표현", "이라는", "대응", "것을", "대신", "주요", "기본", "모든", "전부", "한꺼번", "분리", "사용", "경우", "항상", "때는")
_JOSA = "을를은는이가의에로과와도만"


def relevant_notes(notes, text, lib=None):
    """장기 기억 가운데 이번 지시와 낱말이 겹치는 것만(안 겹치는 기억의 태그가 계획에 끼어드는 것을 막는다: '림잡 = anilingus' 가 아무 생성에나 붙는 것).
    '낱말 = 태그' 메모는 왼쪽 낱말이 지시문에 있을 때, 따옴표로 짚은 말이 있는 메모는 그 말이 있을 때.
    그 밖의 메모는 겹치는 낱말이 있을 때 — 라이브러리 이름(그룹·폴더·캐릭터)은 흔히 겹치므로 둘 이상 겹쳐야 한다."""
    raw = str(text or "")
    t = _n(raw)
    lib = lib or {}
    libw = set()
    for k in ("scene_groups", "char_folders", "characters"):
        for x in lib.get(k) or []:
            libw |= {_n(w) for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", str(x.get("name") or ""))}

    def stem(w):
        return w[:-1] if re.fullmatch(r"[가-힣]{3,}", w) and w[-1] in _JOSA else w
    out = []
    for n in notes or []:
        s = str(n or "")
        if "=" in s:
            key = _n(re.sub(r"^[\s\-·*]+", "", s.split("=")[0]))
            if key and key in t:
                out.append(n)
            continue
        quoted = [_n(q) for q in re.findall(r"['‘’“”\"]([^'‘’“”\"]{1,20})['‘’“”\"]", s)]
        if any(q and q in t for q in quoted):
            out.append(n)
            continue
        own = named = 0
        for w in set(re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", s)):
            if any(w == x or (w.startswith(x) and len(w) - len(x) <= 2) for x in _NOTE_STOP):
                continue
            k = _n(stem(w))
            if re.fullmatch(r"[A-Za-z]+", w):
                ok = bool(re.search(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", raw, re.I))
            else:
                ok = len(k) >= 2 and k in t and (len(k) >= 3 or k in libw)
            if ok and k in libw:
                named += 1
            elif ok:
                own += 1
        if own or named >= 2:
            out.append(n)
    return out


# ---------------------------------------------------------------- 한글로 쓴 수 ('열여섯', '삼점오', '천이십사')
_NAT_TEN = {"열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50, "예순": 60, "일흔": 70, "여든": 80, "아흔": 90}
_NAT_ONE = {"하나": 1, "한": 1, "둘": 2, "두": 2, "셋": 3, "세": 3, "넷": 4, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9}
_SINO = {"영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_SINO_UNIT = {"십": 10, "백": 100, "천": 1000}
_NUM_AFTER = r"(?=\s*(?:장|개|명|번|스텝|컷|씩|으로|로|이|가|은|는|을|를|에|x|×|곱하기|,|\.|!|\?|\s|$))"
_NAT_RX = re.compile(r"(?<![가-힣])(" + "|".join(_NAT_TEN) + r")\s?(" + "|".join(_NAT_ONE) + r")?" + _NUM_AFTER)
_NAT1_RX = re.compile(r"(?<![가-힣])(?:(다섯|여섯|일곱|여덟|아홉)(?=\s*(?:장|개|명|번|스텝|컷))|(두|세|네)(?=\s*장(?:씩|만|을|은|이|으로|\s|,|\.|!|\?|$)))")
_SINO_RX = re.compile(r"(?<![가-힣])([영공일이삼사오육칠팔구십백천만점]{2,})" + _NUM_AFTER)
_NUM_STOP = {"만점", "백점", "천만", "이만", "오만", "구만", "만일", "일이", "이사", "사이", "오이", "구이", "일점", "이점", "만이", "천이", "백이", "십이지", "이천", "사천", "삼천", "구천"}
# 수로 읽는 자리: 뒤에 세는 말이 오거나, 앞에 설정 이름이 있거나, '가로 x 세로' 처럼 수끼리 이어질 때만
# ('천사 의상'·'백일 사진'·'열 받은'·'쉰 목소리' 같은 낱말을 수로 읽지 않게)
_CNT_AFTER = re.compile(r"\s*(?:(?:장|개|명|번|스텝|컷)(?:씩|만|을|를|은|는|이|가|도|으로|로|에|마다|짜리|\s|[,.!?~]|$)|씩)")
_KW_BEFORE = re.compile(r"(?:스텝|steps?|cfg|씨에프지|시드|seed|해상도|크기|사이즈|가로|세로|너비|높이|폭|장수)"
                        r"(?:\s*(?:수|값|스케일|scale|는|은|를|을|이|가|도|=|:))*\s*$", re.I)
_VAL_AFTER = re.compile(r"\s*(?:으로|로|이고|하고|정도|쯤|,|\.|!|$|x|×|곱하기|에\s|스텝|steps?|cfg|시드|seed|가로|세로|너비|높이|폭)", re.I)   # 값 자리 뒤(다음 설정 이름이 바로 와도 된다: '가로 천이십사 세로 …')
_PAIR_AFTER = re.compile(r"\s*(?:x|×|곱하기|에)\s*[\d영공일이삼사오육칠팔구십백천]", re.I)
_PAIR_BEFORE = re.compile(r"[\d영공일이삼사오육칠팔구십백천]\s*(?:x|×|곱하기|에)\s*$", re.I)


def _sino(tok):
    """'천이십사' → 1024, '삼점오' → 3.5. 수로 읽을 수 없으면 None."""
    if tok in _NUM_STOP or not re.search("[십백천만점]", tok):
        return None
    left, dot, right = tok.partition("점")
    if dot and (not left or not right or not all(c in _SINO for c in right) or "점" in right):
        return None
    total = sec = num = 0
    seen_digit = False
    for c in left:
        if c in _SINO:
            if seen_digit:        # '일이삼' 처럼 숫자가 이어지면 수가 아니다('삼점오' 의 왼쪽 한 글자는 된다)
                return None
            num, seen_digit = _SINO[c], True
        elif c in _SINO_UNIT:
            sec += (num if seen_digit else 1) * _SINO_UNIT[c]
            num, seen_digit = 0, False
        else:                     # 만
            total += ((sec + num) or 1) * 10000
            sec = num = 0
            seen_digit = False
    v = total + sec + num
    if dot:
        return float(f"{v}.{''.join(str(_SINO[c]) for c in right)}")
    return v if v >= 10 else None


def _num_spans(text):
    """지시문에서 한글로 쓴 수의 자리: [(시작, 끝, 값)]."""
    t, cand = str(text or ""), []
    for m in _NAT_RX.finditer(t):
        cand.append((m.start(), m.end(), _NAT_TEN[m.group(1)] + (_NAT_ONE.get(m.group(2), 0) if m.group(2) else 0), True))
    for m in _NAT1_RX.finditer(t):
        cand.append((m.start(), m.end(), _NAT_ONE[m.group(1) or m.group(2)], True))
    for m in _SINO_RX.finditer(t):
        v = _sino(m.group(1))
        if v is not None:
            cand.append((m.start(), m.end(), v, v <= 99))   # '백사장'·'천사 장' 같은 낱말: 큰 한자어 수는 세는 말만으로는 수로 안 본다
    out, last = [], -1
    for s, e, v, cnt_ok in sorted(cand):
        if s < last:
            continue
        before, after = t[:s], t[e:]
        if ((cnt_ok and _CNT_AFTER.match(after)) or (_KW_BEFORE.search(before) and _VAL_AFTER.match(after))
                or _PAIR_AFTER.match(after) or _PAIR_BEFORE.search(before)):
            out.append((s, e, v))
            last = e
    return out


def _fmt_num(v):
    return f"{v:g}" if isinstance(v, float) else str(v)


def ko_numbers(text):
    """지시문에 한글로 쓴 수를 찾아 ['열여섯 = 16', '삼점오 = 3.5'] 로 돌려준다(LLM 에게 풀이로만 알려 준다 — 지시문은 안 바꾼다)."""
    t, out = str(text or ""), {}
    for s, e, v in _num_spans(t):
        out.setdefault(re.sub(r"\s+", " ", t[s:e]).strip(), v)
    return [f"{k} = {_fmt_num(v)}" for k, v in list(out.items())[:8]]


def _digits(text):
    """한글로 쓴 수를 숫자로 바꾼 지시문(값을 찾을 때만 쓴다). 수로 읽은 그 자리만 바꾼다."""
    t, out, pos = str(text or ""), [], 0
    for s, e, v in _num_spans(t):
        out.append(t[pos:s] + " " + _fmt_num(v) + " ")
        pos = e
    return "".join(out) + t[pos:]


_JOSA = r"\s*(?:수|값|스케일|scale|번호)?\s*(?:은|는|을|를|이|가|도)?\s*(?:=|:)?\s*"
# 값 뒤에 이런 말이 오면 '그 값으로' 가 아니다: 2배·20%·4 정도 더·1 만 낮춰·16에서 24로·3장마다·16은 너무 …
_NOT_VALUE = r"(?!\s*(?:배|%|퍼센트|프로|만큼|정도|쯤|씩|장|개|번|에서|부터|보다|은|는|이|가|도|만(?![가-힣])|더|이상|이하|미만|넘|~|∼|-\s*\d|사이))"
_KEEP_AS_IS = re.compile(r"그대로|유지|놔두|냅두|두고|건드리지")   # '스텝 16 은 그대로 두고' — 바꾸라는 값이 아니다
_PARAM_RX = {"steps": re.compile(r"(?:스텝|steps?)" + _JOSA + r"(\d+)(?![.\d])" + _NOT_VALUE, re.I),
             "cfg": re.compile(r"(?:cfg|씨에프지)" + _JOSA + r"(\d+(?:\.\d+)?)(?![.\d])" + _NOT_VALUE, re.I),
             "seed": re.compile(r"(?:시드|seed)" + _JOSA + r"(\d+)(?![.\d])" + _NOT_VALUE, re.I),
             "batch": re.compile(r"한\s*번에\s*(\d+)\s*장")}


def params_in_text(text):
    """지시문이 숫자를 짚어 말한 설정값({'steps': 16, 'cfg': 3.5}). 문법이 칸 순서를 묶어서 모델이 값을 다른 칸에 쓰는 일이 있다 —
    모델이 그 칸을 비웠을 때만 이 값으로 채운다(모델이 쓴 값은 그대로 둔다: '16에서 24로', '2배로' 같은 말은 모델이 읽는다)."""
    t, out = _digits(text), {}
    for k, rx in _PARAM_RX.items():
        m = rx.search(t)
        if m and _KEEP_AS_IS.search(re.split(r"[,\n]|\.(?!\d)|(?<=[가-힣])고\s", t[m.end():], 1)[0][:40]):
            m = None
        if m:
            v, (lo, hi) = float(m.group(1)), NUM_FIELDS[k]
            if lo <= v <= hi:
                out[k] = v if k == "cfg" else int(v)
    return out


_NOT_GEN = re.compile(r"선별|골라|고르|고른|선택|남기|남겨|추려|뽑았|뽑던|생성했|했던|나온")
_PAST_GEN = re.compile(r"뽑은|만든|생성한|그린|돌린")
_CLAUSE_END = re.compile(r"[,.\n]|(?<=[가-힣])고\s|다음|뒤에|후에|\d")


def gen_counts(text):
    """지시문에서 생성 장수로 볼 수 있는 'N장' 들. 선별 장수('3장씩 골라'), 지난 일('아까 5장 뽑은 거'), '2장면' 은 뺀다."""
    t, out = _digits(text), []
    for m in re.finditer(r"(\d+)\s*장(?![면르소비난식갑미화])", t):
        if re.search(r"한\s*번에\s*$", t[:m.start()]):     # '한 번에 4장' 은 배치(한 번에 몇 장)지 씬마다 장수가 아니다
            continue
        rest = t[m.end():]
        b = _CLAUSE_END.search(rest)
        tail, delim = (rest[:b.start()], b.group(0)) if b else (rest, "")
        tail = tail[:30]
        if _NOT_GEN.search(tail) or (_PAST_GEN.search(tail) and delim not in ("다음", "뒤에", "후에")):
            continue
        n = int(m.group(1))
        if 1 <= n <= 50 and n not in out:
            out.append(n)
    return out


_GEN_REQ = re.compile(r"다시\s*(?:뽑|생성|그려|그리|돌려|돌리)|(?:뽑아|생성해|그려|돌려)\s*(?:줘|주세요|줄래|봐|보자|라(?![가-힣]))")


def build_messages(text, lib, ctx, history=None, notes=None):
    text = str(text or "").strip()
    if not text:
        raise ValueError("지시를 적어 주세요")
    if len(text) > 2000:
        raise ValueError("지시가 너무 깁니다(2,000자 이하)")
    chars = _names(lib.get("characters") or [])
    outs = _names(lib.get("outfits") or []) + [f"{c['name']}: {o['name']}" for c in lib.get("characters") or [] for o in (c.get("outfits") or [])]
    bgs = _names(lib.get("backgrounds") or []) + [f"{c['name']}: {b['name']}" for c in lib.get("characters") or [] for b in (c.get("backgrounds") or [])]
    groups = _names(lib.get("scene_groups") or [])
    folders = [f"{p} ({n}명)" for p, n in folder_paths(lib)]
    presets = _names(lib.get("presets") or [], limit=60)
    ctx = ctx if isinstance(ctx, dict) else {}
    cur = []
    for k, label in (("view", "screen the user is looking at"), ("model", "current image model"), ("group", "current scene group"),
                     ("gallery", "gallery"), ("queue", "queue")):
        if ctx.get(k):
            cur.append(f"{label}: {_cut(ctx[k], 200)}")
    def _cnt(v):   # 화면이 보낸 숫자(이상한 값이면 0)
        try:
            v = float(v)
            return int(v) if v == v and abs(v) < 1e9 else 0
        except (TypeError, ValueError):
            return 0
    if _cnt(ctx.get("selected")) > 0:
        cur.append(f"selected scenes: {_cnt(ctx['selected'])}")
    if _cnt(ctx.get("gal_selected")) > 0:
        cur.append(f"images selected in the gallery: {_cnt(ctx['gal_selected'])}")
    if isinstance(ctx.get("characters"), list) and ctx["characters"]:
        cur.append("currently selected characters: " + ", ".join(_cut(c, 60) for c in ctx["characters"][:6]))
    lim = dict(LIMITS)
    lists = (f"CHARACTERS: {_join(chars, lim['chars'])}\nOUTFITS: {_join(outs, lim['outs']) or '(none)'}\n"
             f"BACKGROUNDS: {_join(bgs, lim['bgs']) or '(none)'}\nGROUPS: {_join(groups, lim['groups']) or '(none)'}\n"
             + (f"FOLDERS (character folders, parent > child): {_join(folders, 1200)}\n" if folders else "")
             + (f"PRESETS: {_join(presets, 600)}\n" if presets else "")
             + ("NOW: " + " · ".join(cur) + "\n" if cur else ""))
    notes = [str(n) for n in (notes or []) if str(n or "").strip()]
    hist = _history(history, text)
    hits = llm_terms.find(_term_text(text, history), llm_terms.from_notes(notes), llm_terms.lib_names(lib))
    terms = [f"{k} = {v}" for k, v in hits]
    examples = llm_learn.example_lines(text, lib, llm_terms.tags_of(hits))
    user = ""
    if notes:
        user += "USER NOTES (the user's own words and preferences):\n" + "\n".join("- " + _cut(n, 200) for n in notes[:20]) + "\n\n"
    if hist:
        user += ("RECENT CHAT (background only — use it to understand words like 그거/아까 그 씬/그 프롬프트; "
                 "do NOT redo older requests):\n" + "\n".join(hist) + "\n\n")
    if examples:
        user += ("USER'S SIMILAR SCENES (scenes this user already made — when you write a prompt, follow their tag style and wording; "
                 "take a tag from them only if the instruction asks for that thing):\n" + "\n".join("- " + e for e in examples) + "\n\n")
    if terms:
        user += "TERMS (Korean word = Danbooru tags to use):\n" + "\n".join(terms) + "\n\n"
    nums = ko_numbers(text)
    if nums:
        user += "NUMBERS (Korean number words in the instruction, already converted): " + ", ".join(nums) + "\n\n"
    user += "INSTRUCTION: " + text
    return [{"role": "system", "content": SYSTEM + "\n\n" + lists},
            {"role": "user", "content": user}]


_MAXLEN = {k: int(v.get("maxLength") or 2000) for k, v in SCHEMA["properties"]["actions"]["items"]["properties"].items()
           if isinstance(v, dict) and v.get("type") == "string"}
_BAD = "LLM 이 계획을 읽을 수 있는 모양으로 쓰지 않았습니다. 다시 보내 보세요"


def _num(v):
    """숫자 또는 숫자로 읽히는 글 → float, 아니면 None(참/거짓·NaN·무한대는 버린다)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    if not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def _load(t):
    """글에서 계획 JSON 을 찾는다. 앞뒤에 다른 말이나 중괄호가 붙어 있어도 '{' 마다 읽어 본다."""
    try:
        return json.loads(t)
    except ValueError:
        pass
    dec, first = json.JSONDecoder(), None
    for m in re.finditer(r"[{\[]", t):
        try:
            d, _ = dec.raw_decode(t[m.start():])
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("actions"), list):
            return d
        if first is None and isinstance(d, list) and d and all(isinstance(x, dict) and x.get("type") for x in d):
            first = d
    if first is not None:
        return first
    raise RuntimeError(_BAD)


def parse(raw):
    t = (raw or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    d = _load(t)
    acts = d.get("actions") if isinstance(d, dict) else d if isinstance(d, list) else None
    if not isinstance(acts, list):
        raise RuntimeError("LLM 답에 할 일 목록이 없습니다. 다시 보내 보세요")
    out = []
    for a in acts[:12]:
        if not isinstance(a, dict) or a.get("type") not in TYPES:
            continue
        b = {"type": a["type"]}
        for k in STR_FIELDS:
            v = a.get(k)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                b[k] = str(v).strip()[:_MAXLEN.get(k, 2000)]
        sc = a.get("scenes")
        b["scenes"] = sc if sc in ("selected", "group", "new", "all", "none") else ""
        n = _num(a.get("count"))
        b["count"] = max(1, min(50, int(n))) if n is not None else None
        ah = a.get("avoid_hands")
        b["avoid_hands"] = ah is True or (isinstance(ah, str) and ah.strip().lower() in ("true", "yes", "1"))
        at = a.get("avoid_tags")
        if isinstance(at, str):
            at = re.split(r"\s*,\s*", at)
        b["avoid_tags"] = [x.strip()[:60] for x in (at if isinstance(at, list) else []) if isinstance(x, str) and x.strip()][:10]
        cs = a.get("characters")
        b["characters"] = [str(x).strip()[:80] for x in (cs if isinstance(cs, list) else [cs] if isinstance(cs, str) else []) if isinstance(x, str) and x.strip()][:20]
        fs = a.get("folders")
        b["folders"] = [str(x).strip()[:80] for x in (fs if isinstance(fs, list) else [fs] if isinstance(fs, str) else []) if isinstance(x, str) and x.strip()][:6]
        tg = a.get("together")
        b["together"] = tg is True or (isinstance(tg, str) and tg.strip().lower() in ("true", "yes", "1"))
        b["mode"] = a.get("mode") if a.get("mode") in ("add", "replace", "remove") else ""
        b["status"] = a.get("status") if a.get("status") in ("pick", "hold", "reject", "none") else ""
        b["field"] = a.get("field") if a.get("field") in ("prompt", "negative") else ""
        b["screen"] = a.get("screen") if a.get("screen") in SCREENS else ""
        for k, (lo, hi) in NUM_FIELDS.items():
            v = _num(a.get(k))
            if v is not None and lo <= v <= hi:
                b[k] = round(float(v), 2) if k == "cfg" else int(round(v))
        out.append(b)
    if not out:
        raise RuntimeError("LLM 답에서 할 일을 찾지 못했습니다. 다시 보내 보세요")
    return out


# ---------------------------------------------------------------- 계획 다듬기(작은 모델의 버릇을 서버에서 막는다)
# 실제 8B 모델로 돌려 보면 첫 할 일은 대개 맞지만, 시키지 않은 일(씬 정리·그룹 만들기·화면 열기)을 뒤에 덧붙이고,
# 지금 그룹·캐릭터 이름을 아무 데나 채워 넣고, 틀린 안내 말을 지어낸다. 이번 지시문에 근거가 있는 것만 남긴다.
# 근거는 '부정을 뺀 이번 지시문' 에서만 찾는다(앞 대화나 '~하지 말고' 속 낱말은 근거가 아니다).
def _rx(p):
    return re.compile(p, re.I)


MODEL_WORDS = r"(?:anima|아니마|애니마|krea|크레아|qwen|큐웬|퀜|큐엔|moss|모스|누끼\s*모델)"
_VARW = r"(?:\s*(?:터보|turbo|베이스|base|에스테틱|aesthetic|[0-9.]+|모델))*"
_THEN = r"\s*(?:다음|뒤|후)"   # '정리한 다음', '지운 뒤' — 이미 한 일이 아니라 순서를 말하는 꼴
_DEL = r"(?:삭제|지워|지우|없애|치워|날려|비워|버려|(?:지운|없앤|치운|날린|비운|버린)(?=" + _THEN + r"))"
EVIDENCE = {
    "generate": _rx(r"뽑|생성(?!\s*(?:탭|화면|기록|중|대기))|그려|그리(?!고)|(?<!되)돌려(?!놓)|\d+\s*장\s*씩|\d+\s*장\s*(?:만|더|정도)?\s*(?:만들|해\s*줘|부탁|$)|(?<!씬)(?<!씬 )(?<!그룹 )\d+\s*개\s*(?:만|더|정도)?\s*만들"),
    "curate": _rx(r"선별\s*(?:좀\s*)?(?:해|하고|한" + _THEN + r"|시켜|돌려|부탁)|자동\s*선별|골라\s*(?:줘|봐|주|내)|추려|\d+\s*장\s*씩?\s*(?:만\s*)?(?:골라|선별|남겨)"),
    "make_scene": _rx(r"(?:씬|장면)(?!에)[^,.\n]{0,10}(?:만들|추가|짜\s*줘)|(?:새|새로운)\s*(?:씬|장면)"),
    "edit_scene": _rx(r"(?:씬|장면).*(?:고쳐|수정|바꿔|넣어|추가|빼|더해)"),
    "make_group": _rx(r"그룹\s*(?:을|를|하나|도)?\s*(?:새로\s*)?(?:만들|만든" + _THEN + r"|추가|생성)|(?:새|새로운)\s*(?:씬\s*)?그룹|라는\s*(?:씬\s*)?그룹"),
    "cleanup": _rx(r"(?<!메모리)(?<!메모리 )(?<!머리 )정리\s*(?:좀\s*)?(?:해(?!도)|하자|할래|시켜|부탁|한" + _THEN + r"|하고\s*(?:나서|난|나면))"
                   r"|(?:미분류|제외|씬|그룹|갤러리|이미지|그림|나머지)\s*(?:을|를|들|는|은|만)?\s*(?:싹\s*|다\s*|전부\s*|모두\s*)?정리(?!된|하는|한\s(?!" + _THEN + r")|\s*기준)"
                   r"|휴지통\s*(?:으로|에)\s*(?:보내|버려|넣)"
                   r"|미분류.{0,12}" + _DEL + r"|" + _DEL + r".{0,12}미분류|안\s*고른"
                   r"|선별\s*(?:안\s*[한된]|되지\s*않|하지\s*않)|제외.{0,10}" + _DEL
                   + r"|(?:나머지|남은\s*것|쓸데없는|필요\s*없는).{0,10}" + _DEL),
    "mark": _rx(r"(?:고른|선택한|선택된|이\s*이미지|이것|이거|얘|얘네).{0,14}(?:★|별(?!로)|선별|보류|제외|미분류|지워|지우|삭제|빼)"
                r"|(?:★|선별|보류|제외|미분류)\s*(?:으로|로)\s*(?:해|표시|바꿔|돌려)|표시해"),
    "hide": _rx(r"숨겨|숨긴" + _THEN + r"|안\s*보이게|숨김\s*(?:해|처리|으로|풀|해제)|숨기(?!지)|다시\s*보이"
                r"|숨긴\s*(?:것|거|이미지|그림)?\s*(?:들)?\s*(?:을|를|은|는)?\s*(?:다\s*|모두\s*|전부\s*)?(?:풀|다시|되돌|복구)"),
    "nukki": _rx(r"누끼\s*(?:를|좀|도)?\s*(?:따|딴" + _THEN + r"|해|떠|쳐|$)|배경\s*(?:을|를)?\s*(?:지워|제거해|빼|날려|따)"),
    "lora_add": _rx(r"(?:lora|로라)\s*(?:학습\s*)?(?:용)?\s*(?:에|으로|로)\s*(?:넣|추가|보내|담)|(?:lora|로라)\s*(?:학습\s*)?데이터|데이터\s*셋\s*(?:에|으로)?\s*(?:넣|추가|보내|담)"),
    "export": _rx(r"zip|압축|내보내|(?:이미지|그림|것|거|장|★|선별)\s*(?:을|를|들|만)?\s*(?:폴더로\s*)?(?:묶어|복사|옮겨)|폴더로\s*(?:복사|옮겨)"),
    "cancel": _rx(r"대기열\s*(?:을|를|좀)?\s*(?:비워|날려|지워|없애)|취소(?!선)|멈춰|멈추|중단(?!발)|그만\s*(?:해|둬|두|뽑|만들|돌려|하자|$)|스톱|(?<![a-z])stop(?![a-z])(?!\s*motion)"),
    "free": _rx(r"(?:그래픽\s*카드|gpu|글카)\s*(?:를|좀|메모리)?.{0,4}(?:비워|정리해|내려)|메모리\s*(?:를|좀|도)?\s*(?:비워|비운" + _THEN + r"|정리|해제|내려|풀어|확보)|vram.{0,6}(?:비워|정리|해제|확보)|(?:모델|엔진)\s*(?:을|를|좀)?\s*(?:메모리에서\s*)?(?:내려|비워)"),
    "set_model": _rx(r"모델|" + MODEL_WORDS + r"|터보|turbo|베이스|aesthetic|에스테틱"),
    "set_params": _rx(r"스텝|step|cfg|크기|해상도|사이즈|시드|seed|가로|세로|\d+\s*[x×*]\s*\d+|한\s*번에"),
    "set_prompt": _rx(r"프롬프트|네거티브|negative|태그"),
    "select": _rx(r"캐릭터|켜|꺼|그룹|선택|해제|골라"),
    "preset": _rx(r"프리셋|preset"),
    "open": _rx(r"열어|열고|열자|보여|볼래|보자|보고\s*싶|띄워|이동|로\s*가|(?:탭|창|폴더|화면|갤러리)\s*(?:으로|로|을|를)?\s*(?:가|켜|$)"),
    "theme": _rx(r"(?:화면|배경색|색)\s*(?:을|를|좀)?\s*(?:어둡|밝|까맣|하얗)|테마|theme|(?:다크|라이트)\s*모드"),
    "model_get": _rx(r"받아|받자|받고|받은" + _THEN + r"|다운\s*로드|다운\s*받|설치"),
    "model_remove": _rx(r"(?:모델|" + MODEL_WORDS + r")(?:\s*(?:터보|turbo|베이스|base|에스테틱|aesthetic|[0-9.]+|모델|파일|은|는|을|를|도))*\s*(?:지워|지우|삭제|제거)"),
    "quit": _rx(r"(?:앱|프로그램|스튜디오)\s*(?:을|를|도|좀)?\s*(?:꺼(?!진|지)|끄(?!면)|종료(?!하면|해도|되면)|닫(?!으면|히))|종료\s*해(?!도)"),
}
# 근거가 없으면 버리는 종류: 되돌리기 어렵거나, 모델이 자주 덧붙이는 것
GUARDED = ("generate", "curate", "cleanup", "mark", "hide", "nukki", "lora_add", "export", "cancel", "free", "make_group", "open", "theme",
           "model_get", "model_remove", "quit", "preset")
# 묻는 말('~해도 돼?')에는 붙이지 않는 종류
DANGER = ("cleanup", "cancel", "quit", "model_remove", "hide", "mark", "free")
# 한 계획에 한 번이면 되는 종류(두 번째부터 버린다). set_params 는 합치고, cleanup 은 대상이 다르면 여러 개를 둔다
ONCE = ("mark", "hide", "nukki", "lora_add", "export", "cancel", "free", "open", "theme", "quit", "preset", "curate", "set_model")
# 실행 줄로 못 하는 일 — 어디서 하는지는 모델이 지어내지 않게 여기서 정해 둔다(모델이 다른 일로 바꿔 써도 이 안내가 이긴다)
CANNOT = (
    (_rx(r"인페인트|inpaint|검열\s*(?:해|처리|칠|좀)|모자이크\s*(?:해|처리|칠|씌|넣)"),
     "인페인트·검열은 붓으로 칠해야 해서 대신 할 수 없습니다. 선별 갤러리에서 이미지를 더블클릭해 크게 본 뒤 아래 '인페인트'·'검열' 버튼을 누르세요."),
    (_rx(r"(?:lora|로라)[^,.\n]{0,10}(?:학습|훈련|트레이닝)|학습\s*(?:시켜|해|돌려)"),
     "LoRA 학습은 설정이 많아 대신 시작하지 않습니다. 고른 이미지를 데이터셋에 넣는 것(LoRA 데이터셋에 넣어줘)까지만 할 수 있습니다."),
    (_rx(r"캐릭터\s*(?:를|을|도|하나|한\s*명|새로)*\s*(?:만들|추가해|추가\s*해|생성|지워|지우|삭제)|새\s*캐릭터"),
     "캐릭터를 만들거나 지우는 일은 대신 하지 않습니다. 오른쪽 패널의 '캐릭터' 탭에서 직접 하세요."),
    (_rx(r"(?:씬|그룹)\s*(?:을|를|은|는|도|자체를?|통째로)?\s*(?:삭제|지워|지우|없애)"),
     "씬이나 그룹 자체를 지우는 일은 되돌릴 수 없어 대신 하지 않습니다. 씬 탭에서 직접 지우세요. 이미지만 치우려면 '미분류 정리해줘' 처럼 말하세요."),
)
_NEG1 = re.compile(r"\S*지\s*(?:는|도|좀)?\s*(?:말고|말아\S*|말자|마라|마세요|마요|마(?![가-힣]))")
_NEG2 = re.compile(r"\S+\s*말고(?![가-힣])")
_KEEP = re.compile(r"(?:★|선별|별표?|고른\s*것?|보류)\s*(?:한\s*것?|된\s*것?)?\s*(?:만\s*)?(?:빼고|말고|제외하고|아닌|남기고)")
_POLITE_Q = re.compile(r"(?:줄래|주라|줘|주세요|할래|볼래|될까|줄까|주겠어|있어|있을까|줘요|줄래요|주실래요)\s*[?？]\s*$")
_ALL_CANCEL = re.compile(r"(?:전체|모두|전부|싹\s*다?|다|대기열|대기\s*중인?\s*(?:거|것)?)\s*(?:을|를|도)?\s*(?:취소|멈|중단|빼|비워)"
                         r"|대기열\s*(?:을|를)?\s*(?:비워|취소|멈)|(?:취소|멈춰|중단).{0,6}(?:전체|모두|전부)|남은\s*(?:거|것)?\s*(?:다|전부|모두)")
_ALL_CLEAN = re.compile(r"모든\s*(?:씬|그룹|이미지|것|거)|전체|모두|전부|싹|다\s*(?:지워|정리|삭제|날려|치워)")
_BACKREF = re.compile(r"그거|그걸|그것|그런|아까|방금|위의|저거|저걸|이거|이걸|그\s*(?:씬|장면|프롬프트|그림|이미지)")
_FAMILIES = (("anima", "아니마", "애니마"), ("krea", "크레아"), ("qwen", "큐웬", "퀜", "큐엔"), ("moss", "모스"), ("누끼", "bgremove", "birefnet"))


def deneg(t):
    """'~하지 말고', 'X 말고' 처럼 하지 말라는 부분을 뺀 글."""
    return _NEG2.sub(" ", _NEG1.sub(" ", str(t or "")))


def _is_question(t):
    t = str(t or "").strip()
    return bool(re.search(r"[?？]\s*$", t)) and not _POLITE_Q.search(t)


def _n(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


def evidence(text, lib=None):
    """이번 지시문이 근거를 대는 할 일 종류들과, 부정을 뺀 지시문."""
    raw = str(text or "")
    dn = deneg(raw)
    presets = sorted({str(p.get("name") or "").strip() for p in (lib or {}).get("presets") or [] if len(_n(p.get("name"))) >= 2}, key=len, reverse=True)
    gen_src = dn
    for p in presets:   # 프리셋 이름 속 낱말('에셋뽑기용' 의 '뽑')은 생성하라는 말이 아니다
        gen_src = re.sub(re.escape(p), " ", gen_src, flags=re.I)
    have = {t for t, rx in EVIDENCE.items() if rx.search(gen_src if t == "generate" else dn)}
    if any(_n(p) in _n(dn) for p in presets):
        have.add("preset")
    if _KEEP.search(raw) and re.search(_DEL + r"|정리", raw):   # '★ 말고 다 지워줘' — 여기의 '말고' 는 남길 것을 말한다
        have.add("cleanup")
    if _is_question(raw):
        have -= set(DANGER)
    return have, dn


def _blank(t):
    return {"type": t, "scenes": "", "count": None, "avoid_hands": False, "avoid_tags": [], "characters": [], "folders": [], "together": False,
            "mode": "", "status": "", "field": "", "screen": ""}


def _grams(s):
    s = re.sub(r"[^0-9a-z가-힣]+", " ", str(s or "").lower())
    out = set()
    for w in s.split():
        out.update(w[i:i + 2] for i in range(len(w) - 1))
    return out


def _named(name, said):
    """이름의 두 글자 조각이 지시문에 하나라도 있나(작은 모델이 목록의 이름을 아무 데나 넣는 것을 거른다)."""
    g = _grams(name)
    return bool(g & said) if g else str(name or "").strip().lower() in said


def _fix(name, pool, text, said, suffix=None):
    """모델이 쓴 이름을 지시문과 맞춰 본다: 지시문에 그대로 있으면 둔다 → 지시문에 다른 목록 이름이 그대로 있으면 그것으로 →
    두 글자 조각이라도 겹치면 둔다 → 아니면 지운다. suffix 를 주면 목록 이름은 그 말이 붙었을 때만 친다('NSFW 그룹')."""
    name = str(name or "").strip()
    if not name:
        return ""
    t = _n(text)
    if _n(name) in t:
        return name
    if suffix:
        found = [p for p in pool if p and re.search(re.escape(p) + suffix, text, re.I)]
    else:
        found = [p for p in pool if len(_n(p)) >= 2 and _n(p) in t]
    if found:
        return max(found, key=len)
    return name if len(_n(name)) >= 2 and _named(name, said) else ""


def _model_named(target, text):
    """모델 이름(target)의 계열이 지시문에도 나오나. 계열을 알아볼 수 없는 이름은 그대로 둔다(화면이 다시 맞춘다)."""
    a, b = str(target or "").lower(), str(text or "").lower()
    fams = [f for f in _FAMILIES if any(w in a for w in f)]
    return not fams or any(any(w in b for w in f) for f in fams)


def normalize(acts, text, history=None, lib=None):
    raw = str(text or "")
    lib = lib or {}
    have, dn = evidence(raw, lib)
    cannot = next((msg for rx, msg in CANNOT if rx.search(dn)), "")
    if cannot:
        return [dict(_blank("none"), message=cannot)]
    # 이름을 맞출 때는 앞 대화도 본다('아까 그 캐릭터'). 근거로는 쓰지 않는다 — 예전 지시가 새 지시에 다시 붙지 않게
    name_text = raw
    if isinstance(history, list):
        name_text += " " + " ".join(str(m.get("content") or "")[:400] for m in history[-6:] if isinstance(m, dict))
    said = _grams(name_text) | set(name_text.lower().split())
    gnames = [str(g.get("name") or "").strip() for g in lib.get("scene_groups") or []]
    cnames = [str(c.get("name") or "").strip() for c in lib.get("characters") or []]
    snames = [str(s.get("name") or "").strip() for s in lib.get("scenes") or [] if str(s.get("name") or "").strip()]
    groups = {_n(g) for g in gnames}
    acts = [dict(a) for a in acts]
    if not any(a["type"] == "make_scene" for a in acts):
        if "make_scene" in have:   # '씬 만들고 뽑아줘' 를 generate 에 프롬프트를 넣어 쓰는 버릇 → 씬 만들기 + 그 씬 생성으로
            fixed, n, cnt, keep = [], 0, None, {}
            for a in acts:
                if a["type"] == "generate" and (a.get("prompt") or "").strip():
                    n += 1
                    cnt = cnt or a.get("count")
                    for k in ("character", "outfit", "background"):
                        keep.setdefault(k, a.get(k) or "")
                    b = _blank("make_scene")
                    b.update(name=(a.get("name") or f"새 씬 {n}"), prompt=a["prompt"], group=a.get("group") or "")
                    fixed.append(b)
                else:
                    fixed.append(a)
            if n:
                if "generate" in have:
                    g = _blank("generate")
                    g.update(scenes="new", count=cnt, **{k: v for k, v in keep.items() if v})
                    fixed.append(g)
                acts = fixed
        else:   # 씬을 만들라는 말이 없으면 그 태그는 '이번 생성에만 더할 태그' 다
            for a in acts:
                if a["type"] == "generate" and (a.get("prompt") or "").strip():
                    if not (a.get("extra") or "").strip():
                        a["extra"] = a["prompt"]
                    a["prompt"] = ""
    # '씬에 ~ 넣어줘' 를 추가 프롬프트 넣기로 잘못 읽는 버릇(추가 프롬프트·태그 칸을 짚어 말했으면 그대로 둔다)
    if re.search(r"(?:씬|장면)\s*(?:에|에다|에도|을|를)", dn) and not re.search(r"프롬프트|네거티브|추가\s*태그", raw):
        for a in acts:
            if a["type"] == "set_prompt":
                a["type"], a["mode"] = "edit_scene", (a.get("mode") or "add")
    # '아니마 터보로 바꾸고 …' 에서 모델 바꾸기를 빼먹는 버릇
    if (re.search(MODEL_WORDS + _VARW + r"\s*(?:으로|로)\s*(?:바꿔|바꾸|변경|전환|해\s*줘|쓸게|쓰자|갈아|가자)", dn, re.I)
            and not any(a["type"] in ("set_model", "model_get") for a in acts)):
        acts.insert(0, _blank("set_model"))
    # 생성을 시켰는데 '캐릭터·그룹 고르기' 를 따로 쓰거나 캐릭터마다 생성을 하나씩 쓰는 버릇 → 생성 하나로 합친다
    # (고르기를 따로 시킨 말 — 켜줘·골라줘·선택 — 이 있으면 그대로 둔다)
    gens = [a for a in acts if a["type"] == "generate"]
    if gens and "generate" in have:
        g0 = gens[0]
        if not re.search(r"켜\s*(?:줘|고|놓|둬)|골라|고르|선택", dn):
            for a in [x for x in acts if x["type"] == "select" and x.get("mode") != "remove"]:   # '~는 빼고'(remove)는 합치지 않는다
                g0["characters"] = list(g0.get("characters") or []) + list(a.get("characters") or [])
                g0["folders"] = list(g0.get("folders") or []) + list(a.get("folders") or [])
                if not g0.get("group") and a.get("group"):
                    g0["group"] = a["group"]
                    if not (g0.get("scenes") == "selected" and re.search("고른|선택한|선택된", dn)):
                        g0["scenes"] = "group"
                acts.remove(a)
        same = lambda a, b: all((a.get(k) or "") == (b.get(k) or "") for k in ("group", "scenes", "count", "background", "prompt", "outfit", "extra"))   # noqa: E731
        if len(gens) > 1 and all(a.get("character") and same(a, g0) for a in gens) and len({a["character"] for a in gens}) == len(gens):
            g0["characters"] = [a["character"] for a in gens] + list(g0.get("characters") or [])
            g0["character"] = ""
            for a in gens[1:]:
                g0["extra"] = g0.get("extra") or a.get("extra") or ""
                acts.remove(a)
    omode = outfit_mode(raw, lib)      # 부정('빼지 말고', '입히지 말고')은 여기서 따로 읽으므로 원문을 준다
    ftext = folders_in_text(raw, lib)
    f_ok = [p for p, s in ftext if s in ("char", "folder", "weak")]
    f_add = [p for p, s in ftext if s in ("char", "folder")]
    f_folder = [p for p, s in ftext if s == "folder"]
    f_neg = [p for p, s in ftext if s == "neg"]
    # 'X 그룹' 이라고 짚은 그룹(부정문과 'X 그룹은 빼고' 는 아님)
    explicit_groups = [g for g in gnames if g and re.search(re.escape(g) + r"\s*그룹(?!\s*(?:은|는|만|도)?\s*(?:빼|제외|말고))", dn, re.I)]
    out, seen, exists, params = [], set(), "", None
    for a in acts:
        t = a["type"]
        if t in GUARDED and t not in have:
            continue
        if t == "make_group":
            nm = a.get("name") or a.get("group") or ""
            if _n(nm) in groups:
                exists = nm   # 이미 있는 그룹
                continue
        if t == "set_params":   # 둘로 나눠 쓴 설정은 하나로 합친다
            if params is not None:
                for k in NUM_FIELDS:
                    if a.get(k) is not None and params.get(k) is None:
                        params[k] = a[k]
                continue
            params = a
            for k, v in params_in_text(dn).items():   # 모델이 비운 칸만 지시문의 값으로 채운다('스텝은 열여섯' 을 width 칸에 쓰는 일이 있다)
                if a.get(k) is None:
                    a[k] = v
        elif t == "cleanup":
            key = ("cleanup", a.get("scenes") or "", _n(a.get("name")), _n(a.get("group")))
            if key in seen or sum(1 for x in out if x["type"] == "cleanup") >= 6:
                continue
            seen.add(key)
        elif t in ONCE:
            if t in seen:
                continue
            seen.add(t)
        a["character"] = _fix(a.get("character"), cnames, name_text, said)
        a["group"] = _fix(a.get("group"), gnames, name_text, said, suffix=r"\s*그룹")
        a["characters"] = list(dict.fromkeys(c for c in (_fix(c, cnames, name_text, said) for c in a.get("characters") or []) if c))
        if t == "generate":
            a["characters"] = [c for c in a["characters"] if _n(c) in {_n(x) for x in cnames}]          # 목록에 있는 이름만
            # 폴더: 모델이 쓴 것은 지시문에 폴더로 나온 이름일 때만(앞 대화·그룹 이름·씬 묘사 속 낱말은 아님)
            keep = []
            for f in a.get("folders") or []:
                hit = next((p for p in f_ok if _n(p) == _n(f)), None) or next((p for p in f_ok if _fkey(p) == _fkey(f)), None)
                if hit:
                    keep.append(hit)
            # 모델이 빼먹은 폴더는 지시문에서: 'X 캐릭터'·'X 폴더'. 캐릭터 이름을 따로 댔으면 'X 폴더' 라고 한 것만
            who = [c for c in ([a.get("character")] + a["characters"]) if c and _n(c) not in _GENERIC]
            for p in (f_folder if who else f_add):
                if p not in keep:
                    keep.append(p)
            keep = [p for p in dict.fromkeys(keep) if p not in f_neg]
            keep = [p for p in keep if not any(q != p and q.startswith(p + " > ") for q in keep)]     # 아래 폴더를 짚었으면 위 폴더는 뺀다
            a["folders"] = keep
            a["nofolders"] = [p for p in f_neg if any(p.startswith(k + " > ") for k in keep)]        # '몬스터 폴더는 빼고'
            # '캐릭터' 처럼 흔한 낱말과 이름이 같은 캐릭터는 다른 대상(폴더·다른 이름)이 있으면 낱말로 본다
            plain = [c for c in a["characters"] if _n(c) not in _GENERIC]
            if a["folders"] or plain:
                a["characters"] = plain
            if _n(a.get("character")) in _GENERIC and (a["folders"] or a["characters"] or any(
                    _n(c) not in _GENERIC and len(_n(c)) >= 2 and _n(c) in _n(raw) for c in cnames)):
                a["character"] = ""
            if a.get("character") and (a["characters"] or a["folders"]):     # 한 명 + 여러 명·폴더 → 한 목록으로
                a["characters"] = list(dict.fromkeys([a["character"]] + a["characters"]))
                a["character"] = ""
            # 폴더 이름과 같은 그룹 이름에 끌려갔을 때만 'X 그룹' 이라고 짚은 것으로 바꾼다
            if (explicit_groups and a.get("group") and _n(a["group"]) in {_fkey(p) for p in a["folders"]}
                    and _n(a["group"]) not in {_n(g) for g in explicit_groups}):
                a["group"] = max(explicit_groups, key=len)
            # 'NSFW(야외) 그룹' 을 'NSFW' 로 줄여 쓴 것: 짚은 그룹 이름이 더 길면 그것으로
            longer = [g for g in explicit_groups if a.get("group") and _n(g) != _n(a["group"]) and _n(g).startswith(_n(a["group"]))]
            if longer and _n(a["group"]) not in {_n(g) for g in explicit_groups}:
                a["group"] = max(longer, key=len)
            # 'X는 빼고' 를 '-X' 같은 태그로 쓰는 버릇: '-' 로 시작하는 것은 태그가 아니다
            a["extra"] = ", ".join(x for x in re.split(r"\s*,\s*", a.get("extra") or "") if x.strip() and not re.match(r"[-−–]\s*\S", x.strip()))
            mo = str(a.get("outfit") or "")
            if omode:                                        # 의상을 빼라는 말은 지시문으로 정한다
                if not (omode == "no default" and mo and mo.lower() not in ("none", "no default") and _named(mo, said)):
                    a["outfit"] = omode                      # ('기본 의상 말고 수영복으로' 처럼 입힐 의상을 댔으면 그 의상)
                a["extra"] = ", ".join(x for x in re.split(r"\s*,\s*", a.get("extra") or "")   # 모델이 덧붙인 옷 벗기는 태그는 버린다(사용자가 쓴 말은 둔다)
                                       if x.strip() and not (re.search(r"outfit|nude|naked|cloth|undress|topless|bottomless", x, re.I)
                                                             and x.strip().lower() not in raw.lower()))
            elif mo.lower() in ("none", "no default"):
                a["outfit"] = ""
            # 씬 이름을 짚은 생성('001 씬만 10장'): 지시문에 나온 실제 씬 이름만 남긴다(새로 만들 씬·그룹 생성은 아님)
            names = []
            if a.get("scenes") != "new":
                for nm in re.split(r"\s*[,，、]\s*", a.get("name") or ""):
                    nm = nm.strip()
                    hit = next((s for s in snames if _n(s) == _n(nm)), None) if nm else None
                    as_scene = bool(nm) and bool(re.search(re.escape(nm) + r"\s*(?:번\s*)?(?:씬|장면)", raw))
                    if not hit and len(_n(nm)) >= 2 and as_scene:
                        hit = nm       # 없는 이름·이름 일부('카페 씬만'): 그룹 전체로 넓히지 않게 그대로 넘긴다
                    if hit and not as_scene and _n(hit) in ({_n(g) for g in explicit_groups} | {_n(a.get("group"))}):
                        hit = None     # 그룹 이름과 같은 씬 이름: '기본 그룹 5장씩' 은 그룹이다
                    if (hit and _n(hit) in _n(raw) and hit not in names     # 'A 씬 말고 B 씬만'·'A 씬은 빼고' 의 A 는 뺀다
                            and not re.search(re.escape(hit) + r"\s*(?:씬|장면)?\s*(?:은|는|만|도)?\s*(?:말고|빼(?:고|서|줘|\s줘|라)(?!\s*말)|제외|아니고|아니라)", raw)):
                        names.append(hit)
            a["names"], a["name"] = names, ""
            # 장수: 문법이 칸 순서를 묶어서, 씬 이름을 먼저 쓴 모델은 장수를 batch 칸에 쓴다('001 씬만 10장')
            gc = gen_counts(dn)            # 지시문의 생성 장수(선별 장수·지난 일은 아님)
            if not re.search(r"한\s*번에|배치|batch", raw, re.I):
                if a.get("count") is None and a.get("batch") is not None and int(a["batch"]) in gc:
                    a["count"] = int(a["batch"])
                a["batch"] = None
            if a.get("count") is None and len(gc) == 1:     # 지시문에 생성 장수가 한 가지뿐이면 그 수
                a["count"] = gc[0]
        else:
            if t == "select" and f_add:      # '악당 폴더 캐릭터 전부 켜줘': 폴더 안의 캐릭터 이름으로 풀어 쓴다
                inside = [n for p in f_add for n in folder_members(lib, p)]
                leafs = {_fkey(p) for p in f_add}
                a["characters"] = list(dict.fromkeys([c for c in a["characters"] if _n(c) not in leafs] + inside))[:80]
                if _n(a.get("group")) in leafs and not re.search(re.escape(a["group"]) + r"\s*(?:그룹|씬)", raw, re.I):
                    a["group"] = ""
            a["folders"], a["together"], a["nofolders"] = [], False, []
        for k in ("outfit", "background"):
            if a.get(k) and a[k].lower() not in ("none", "no default") and not _named(a[k], said):
                a[k] = ""
        if t in ("cleanup", "open", "edit_scene") and a.get("name") and not _named(a["name"], said):
            a["name"] = ""
        if t == "cleanup" and a.get("group") and not re.search(
                r"\s*".join(re.escape(w) for w in a["group"].split()) + r"\s*(?:그룹|씬|전체|전부)", name_text, re.I):
            a["group"] = ""
        if t in ("set_model", "model_get", "model_remove") and a.get("target") and not _model_named(a["target"], dn):
            a["target"] = ""
        if t == "cancel":   # 전체 취소는 지시문이 전체를 말했을 때만
            a["target"] = "all" if _ALL_CANCEL.search(dn) and str(a.get("target") or "").lower() != "current" else "current"
        if t == "cleanup" and a.get("scenes") == "all" and not _ALL_CLEAN.search(dn):
            a["scenes"] = ""   # '모든 씬' 은 지시문이 그렇게 말했을 때만(아니면 화면이 대상을 고르게 한다)
        if t != "none":
            a.pop("message", None)   # 카드가 정확한 안내를 보여 준다(모델이 쓴 안내는 틀릴 때가 많다)
        out.append(a)
    if any(a["type"] == "cleanup" and (a.get("name") or a.get("group")) for a in out):   # 씬·그룹을 짚은 정리가 있으면 대상 없는 정리는 뺀다
        out = [a for a in out if a["type"] != "cleanup" or a.get("name") or a.get("group")]
    # '001 씬에 미소 넣고 5장씩 다시 뽑아' 에서 생성을 빼먹는 버릇: 고친 씬을 대상으로 생성을 붙인다
    edited = [a.get("name") for a in out if a["type"] == "edit_scene" and a.get("name")]
    # 뽑아 달라는 말이 지금 시킨 것일 때만('3장씩 골라줘'·'아까 5장 뽑은 건' 은 아님), 다른 씬을 짚지 않았을 때만('A 고치고 B 뽑아' 는 대상이 갈린다)
    others = [s for s in snames if s and s not in edited and len(_n(s)) >= 2 and re.search(re.escape(s) + r"\s*씬", dn)]
    if (edited and "generate" in have and not any(a["type"] == "generate" for a in out)
            and _GEN_REQ.search(dn) and not others):
        gc = gen_counts(dn)
        g = _blank("generate")
        g.update(count=gc[0] if len(gc) == 1 else None, names=list(dict.fromkeys(edited)), nofolders=[])
        out.append(g)
    out.sort(key=lambda a: a["type"] == "quit")   # 앱 종료는 맨 뒤에
    if any(a["type"] != "none" for a in out):
        out = [a for a in out if a["type"] != "none"]
    if not out:
        only = [t for t in have if t in GUARDED and t != "make_group"]
        if exists:
            out = [dict(_blank("none"), message=f"'{exists}' 그룹은 이미 있습니다. 다른 이름으로 만들거나, 그 그룹에 씬을 넣어 달라고 말하세요.")]
        elif len(only) == 1:   # 모델은 엉뚱하게 썼지만 지시문이 한 가지 일을 분명히 말한 경우: 그 일의 빈 카드(대상은 화면에서 고른다)
            b = _blank(only[0])
            if only[0] == "cancel":
                b["target"] = "all" if _ALL_CANCEL.search(dn) else "current"
            elif only[0] == "cleanup" and _ALL_CLEAN.search(dn):
                b["scenes"] = "all"
            out = [b]
        else:
            msg = next((a.get("message") for a in acts if a["type"] == "none" and a.get("message")), "")
            if not msg and re.search(_DEL, dn):
                msg = ("무엇을 지울지 알려 주세요. 예: '모든 씬 미분류 정리해줘'(★선별·보류만 남기고 휴지통으로), "
                       "'고른 이미지 숨겨줘', '고른 이미지 제외로 해줘'.")
            out = [dict(_blank("none"), message=msg)]
    return out


def examples_used(text, lib, history=None, notes=None):
    """이번 지시에 참고로 보여 준 사용자 씬 이름(build_messages 와 같은 기준)."""
    hits = llm_terms.find(_term_text(text, history), llm_terms.from_notes([str(n) for n in (notes or [])]), llm_terms.lib_names(lib))
    return [nm for nm, _, _ in llm_learn.examples(text, lib, llm_terms.tags_of(hits))]


def terms_used(text, history=None, notes=None, lib=None):
    """이번 지시에 쓴 낱말 풀이(build_messages 와 같은 기준)."""
    return llm_terms.lines(_term_text(text, history), llm_terms.from_notes([str(n) for n in (notes or [])]), llm_terms.lib_names(lib))


def _term_text(text, history):
    """낱말 풀이를 찾을 글: 이번 지시문. '그거·아까 그 씬' 처럼 앞말을 가리킬 때만 앞 대화의 사용자 말도 본다."""
    text = str(text or "").strip()
    if not _BACKREF.search(text):
        return text
    return text + "\n" + "\n".join(h for h in _history(history, text) if h.startswith("user: "))
