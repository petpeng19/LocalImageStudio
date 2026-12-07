# -*- coding: utf-8 -*-
"""LLM 채팅 탭 — 대화 저장, 장기 기억, 앱 상황을 넣은 대화 메시지 만들기.

- 대화는 data/llm_chats.json, 기억·사용자 지시는 data/llm_memory.json 에만 저장한다(이 PC 밖으로 안 나감).
- 파일이 깨져 있으면 지우지 않고 '...broken-시각.json' 으로 옮겨 두고 빈 상태로 시작한다.
- 모델이 한 번에 읽는 길이(llm_run.CTX)를 넘지 않게, 오래된 대화부터 빼고 보낸다.
"""
import datetime
import difflib
import json
import math
import os
import re
import threading
import time
import uuid

from lis_paths import DATA_DIR

CHATS = DATA_DIR / "llm_chats.json"
MEMORY = DATA_DIR / "llm_memory.json"
MAX_CHATS = 2000
MAX_MSGS = 5000
MAX_MSG_CHARS = 30000
MAX_MEM = 300
MEM_CHARS = 300
CUSTOM_CHARS = 2000
_lock = threading.Lock()
_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


# ---------------------------------------------------------------- 파일
NOTICE = []   # 깨진 파일을 옮겼을 때 화면에 한 번 알린다


def _read(p, default):
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return default
    except OSError as e:   # 잠깐 잠긴 파일(백신 검사 등)은 깨진 것으로 보지 않는다 — 저장도 막아 덮어쓰지 않게
        raise RuntimeError(f"{p.name} 을 읽지 못했습니다. 잠시 뒤 다시 하세요 ({e})")
    try:
        v = json.loads(raw.decode("utf-8"))
    except ValueError:
        v = None
    if isinstance(v, dict):
        return v
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = p.with_name(f"{p.stem}.broken-{stamp}.json")
    try:
        p.replace(dest)
    except OSError as e:
        raise RuntimeError(f"{p.name} 이 깨져 있는데 옮기지도 못했습니다: {e}")
    NOTICE.append(f"{p.name} 이 깨져 있어 {dest.name} 로 옮겨 두고 새로 시작했습니다(지우지 않았음)")
    return default


def _write(p, v):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _new_id():
    return uuid.uuid4().hex[:12]


# ---------------------------------------------------------------- 대화
def _chats():
    d = _read(CHATS, {"chats": []})
    cs = d.get("chats")
    return [c for c in cs if isinstance(c, dict) and isinstance(c.get("id"), str)] if isinstance(cs, list) else []


def chat_list():
    with _lock:
        out = [{"id": c["id"], "title": c.get("title") or "새 대화", "updated": c.get("updated") or 0,
                "n": len(c.get("msgs") or []), "pin": bool(c.get("pin"))} for c in _chats()]
    out.sort(key=lambda x: (not x["pin"], -(x["updated"] or 0)))
    return out


def pop_notice():
    out = " / ".join(NOTICE)
    NOTICE.clear()
    return out


def chat_get(cid):
    with _lock:
        for c in _chats():
            if c["id"] == cid:
                return c
    raise LookupError("대화를 찾지 못했습니다")


def _num(v):
    """유한한 숫자만(NaN·무한대는 브라우저가 읽지 못하는 JSON 이 된다)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return v


def _clean_msgs(msgs):
    if not isinstance(msgs, list):
        raise ValueError("대화 내용 형식이 틀렸습니다")
    out = []
    for m in msgs[-MAX_MSGS:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        t = str(m.get("content") or "")[:MAX_MSG_CHARS]
        item = {"role": m["role"], "content": t, "t": _num(m.get("t")) or time.time()}
        for k in ("sec", "tokens"):
            if _num(m.get(k)) is not None:
                item[k] = _num(m[k])
        if isinstance(m.get("stopped"), bool):
            item["stopped"] = m["stopped"]
        out.append(item)
    return out


def chat_save(item):
    if not isinstance(item, dict):
        raise ValueError("요청 형식이 틀렸습니다")
    cid = str(item.get("id") or "") or _new_id()
    if not _ID.match(cid):
        raise ValueError("대화 id 가 틀렸습니다")
    msgs = _clean_msgs(item.get("msgs") or [])
    title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:80] or "새 대화"
    with _lock:
        cs = _chats()
        old = next((c for c in cs if c["id"] == cid), None)
        if old is None and len(cs) >= MAX_CHATS:
            raise RuntimeError(f"대화가 {MAX_CHATS}개를 넘었습니다. 안 쓰는 대화를 지운 뒤 다시 하세요")
        now = time.time()
        c = {"id": cid, "title": title, "created": (old or {}).get("created") or now, "updated": now,
             "pin": bool(item.get("pin", (old or {}).get("pin"))), "msgs": msgs,
             "mem_at": int(item.get("mem_at") or (old or {}).get("mem_at") or 0)}
        cs = [x for x in cs if x["id"] != cid] + [c]
        _write(CHATS, {"chats": cs})
    return {"id": cid, "title": title, "updated": c["updated"]}


def chat_meta(cid, title=None, pin=None, mem_at=None):
    with _lock:
        cs = _chats()
        c = next((x for x in cs if x["id"] == cid), None)
        if not c:
            raise LookupError("대화를 찾지 못했습니다")
        if title is not None:
            c["title"] = re.sub(r"\s+", " ", str(title)).strip()[:80] or "새 대화"
        if pin is not None:
            c["pin"] = bool(pin)
        if mem_at is not None:
            c["mem_at"] = int(mem_at)
        _write(CHATS, {"chats": cs})
    return {"ok": True}


def chat_delete(cid):
    with _lock:
        cs = _chats()
        keep = [c for c in cs if c["id"] != cid]
        if len(keep) == len(cs):
            raise LookupError("대화를 찾지 못했습니다")
        _write(CHATS, {"chats": keep})
    return {"ok": True}


# ---------------------------------------------------------------- 장기 기억
def _mem():
    d = _read(MEMORY, {})
    items = d.get("items") if isinstance(d.get("items"), list) else []
    items = [i for i in items if isinstance(i, dict) and isinstance(i.get("text"), str) and isinstance(i.get("id"), str)]
    return {"items": items, "auto": d.get("auto", True) is not False, "use": d.get("use", True) is not False,
            "custom": str(d.get("custom") or "")[:CUSTOM_CHARS]}


def memory_get():
    with _lock:
        return _mem()


def _key(s):
    return re.sub(r"[\s.,!?·'\"()\[\]{}~\-]+", "", s).lower()


def _dup(text, items):
    k = _key(text)
    if not k:
        return True
    for i in items:
        o = _key(i["text"])
        if k == o or (len(k) >= 6 and (k in o or o in k)) or difflib.SequenceMatcher(None, k, o).ratio() > 0.85:
            return True
    return False


def memory_op(b):
    op = b.get("op")
    with _lock:
        m = _mem()
        items = m["items"]
        if op == "add":
            text = re.sub(r"\s+", " ", str(b.get("text") or "")).strip()[:MEM_CHARS]
            if not text:
                raise ValueError("기억할 내용을 적으세요")
            if len(items) >= MAX_MEM:
                raise RuntimeError(f"기억이 {MAX_MEM}개로 꽉 찼습니다. 필요 없는 것을 지우세요")
            items.append({"id": _new_id(), "text": text, "on": True, "src": "manual", "t": time.time()})
        elif op in ("update", "delete"):
            it = next((i for i in items if i["id"] == b.get("id")), None)
            if not it:
                raise LookupError("그 기억을 찾지 못했습니다")
            if op == "delete":
                items.remove(it)
            else:
                if "text" in b:
                    t = re.sub(r"\s+", " ", str(b.get("text") or "")).strip()[:MEM_CHARS]
                    if not t:
                        raise ValueError("내용이 비었습니다. 지우려면 휴지통 버튼을 누르세요")
                    it["text"] = t
                if "on" in b:
                    it["on"] = bool(b["on"])
                if "pin" in b:
                    it["pin"] = bool(b["pin"])
        elif op == "settings":
            for k in ("auto", "use"):
                if k in b:
                    m[k] = bool(b[k])
            if "custom" in b:
                m["custom"] = str(b.get("custom") or "")[:CUSTOM_CHARS]
        else:
            raise ValueError("없는 동작입니다")
        m["items"] = items
        _write(MEMORY, m)
        return m


def memory_add_auto(texts, chat_id=""):
    """자동으로 뽑은 기억을 겹치지 않는 것만 더한다. 더한 항목을 돌려준다."""
    added = []
    with _lock:
        m = _mem()
        for t in texts:
            t = re.sub(r"\s+", " ", str(t or "")).strip()[:MEM_CHARS]
            if len(t) < 4 or len(m["items"]) >= MAX_MEM or _dup(t, m["items"]):
                continue
            it = {"id": _new_id(), "text": t, "on": True, "src": "auto", "chat": chat_id, "t": time.time()}
            m["items"].append(it)
            added.append(it)
        if added:
            _write(MEMORY, m)
    return added


# ---------------------------------------------------------------- 길이 어림
def est_tokens(s):
    """넉넉하게 어림한다: 한글·한자 1.3, 그 밖의 ASCII 아닌 글자(이모지 등) 3, ASCII 는 2.8자에 1."""
    s = str(s or "")
    wide = len(re.findall(r"[ᄀ-ᇿ㄰-㆏가-힣぀-ヿ一-鿿]", s))
    other = sum(1 for ch in s if ord(ch) > 127) - wide
    ascii_n = len(s) - wide - other
    return int(wide * 1.3 + other * 3 + ascii_n / 2.8) + 4


def _cut(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[:n] + "…"


# ---------------------------------------------------------------- 대화 메시지
APP_INFO = """[이 앱이 하는 일]
- 생성 탭: 모델(Anima Turbo/Base/Aesthetic, Krea 2, Qwen-Image 2.1, MOSS-Image)로 그림을 만든다. 고정 프롬프트 + 캐릭터 + 씬 + 추가 프롬프트를 이어 붙이고, LoRA 를 건다. Ctrl+Enter 로 생성.
- 씬 탭: 씬(장면 프롬프트)을 그룹으로 묶어 두고 씬마다 N장씩 한꺼번에 만든다. 캐릭터마다 의상·배경을 고를 수 있다.
- 선별 갤러리: ★선별·보류·제외·숨기기, 자동 선별(태거가 씬마다 N장 고름), 누끼(배경 지우기), LoRA 데이터셋 모으기.
- 프롬프트는 단부루 태그(영어 소문자, 쉼표로 구분, 밑줄 대신 띄어쓰기)를 쓴다. 이름 속 괄호는 \\( \\) 로 쓰고, (태그:1.2) 는 가중치다."""

RULES = """[규칙]
- 한국어로, 친근하지만 짧고 분명하게 답한다. 모르는 것은 지어내지 말고 모른다고 말한다.
- 인터넷을 못 쓰므로 요즘 유행·최신 소식·새 모델 같은 것은 '확인할 수 없다'고 먼저 말하고, 아는 범위의 일반적인 이야기만 한다.
- 너는 앱을 직접 조작하지 못한다. 하지 않은 일을 했다고 말하지 않는다.
- 실행 줄: 사용자가 이번 말에서 앱에 일을 시킬 때만(그림을 '뽑아줘/생성해줘', '선별해줘', '씬으로 만들어줘') 한두 줄로 무엇을 할지 말하고 맨 마지막 줄에 이렇게 쓴다:
  [[실행: (사용자가 시킨 일을 사용자 말 그대로 한 줄로)]]
  그러면 화면에 계획 카드가 뜨고, 사용자가 확인한 뒤 실행한다.
  질문·상담·아이디어·'프롬프트 만들어줘'(글만 써 달라는 것)에는 실행 줄을 절대 쓰지 않는다. 앞에서 한 실행 줄을 되풀이하지 않는다.
- 그림 프롬프트를 써 줄 때는 ```prompt 코드 블록 하나에 단부루 태그만 쉼표로 쓴다(예: 1girl, silver hair, holding umbrella, rain, night, alley).
  문장·설명·미드저니 옵션(--ar 같은 것)은 넣지 않는다. 라이브러리 캐릭터 이름은 넣지 않는다(앱이 캐릭터 프롬프트를 따로 붙인다). 화면이 '추가 프롬프트에 붙이기' 버튼을 붙인다. 설명이 필요하면 블록 밖에 짧게 쓴다.
- 코드는 언어 이름을 붙인 코드 블록에 쓴다."""


def _lib_lines(lib, limit=1400):
    if not isinstance(lib, dict):
        return []
    chars = [c.get("name") for c in lib.get("characters") or [] if isinstance(c, dict) and c.get("name")]
    scenes = [s for s in lib.get("scenes") or [] if isinstance(s, dict)]
    groups = [g for g in lib.get("scene_groups") or [] if isinstance(g, dict)]
    cnt = {}
    for s in scenes:
        cnt[s.get("group_id")] = cnt.get(s.get("group_id"), 0) + 1
    names = ", ".join(chars)
    out = [f"- 캐릭터 {len(chars)}명: {_cut(names, limit)}",
           f"- 씬 {len(scenes)}개, 그룹: " + _cut(", ".join(f"{g.get('name')}({cnt.get(g.get('id'), 0)})" for g in groups), 600)]
    outs = [o.get("name") for o in lib.get("outfits") or [] if isinstance(o, dict) and o.get("name")]
    if outs:
        out.append("- 공용 의상: " + _cut(", ".join(outs), 300))
    bgs = [b.get("name") for b in lib.get("backgrounds") or [] if isinstance(b, dict) and b.get("name")]
    if bgs:
        short = [b for b in bgs if not re.search(r"H\d", b)]   # '흰 배경 H1.05' 같은 변형은 줄인다
        out.append("- 공용 배경: " + _cut(", ".join(short), 300) + (f" 외 변형 {len(bgs) - len(short)}개" if len(short) < len(bgs) else ""))
    return out


def _ctx_lines(ctx, jobs):
    c = ctx if isinstance(ctx, dict) else {}
    lab = {"view": "보고 있는 화면", "model": "고른 모델", "fixed": "고정 프롬프트", "characters": "켠 캐릭터",
           "group": "씬 그룹", "selected": "고른 씬 수", "prompt": "추가 프롬프트 칸", "negative": "추가 네거티브 칸",
           "gallery": "선별 갤러리 보기"}
    out = []
    for k, l in lab.items():
        v = c.get(k)
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v[:20])
        if v not in (None, "", []):
            out.append(f"- {l}: {_cut(v, 400)}")
    if jobs:
        out.append(f"- 생성 대기열: {jobs}")
    return out


def build_messages(msgs, lib=None, ctx=None, jobs="", mem=None, use_ctx=True, max_reply=1536, ctx_size=8192):
    """대화 기록 → llama-server 메시지. 길면 오래된 대화부터 뺀다. (메시지, 뺀 개수)를 돌려준다."""
    hist = _clean_msgs(msgs)
    while hist and hist[-1]["role"] != "user":
        hist.pop()
    if not hist:
        raise ValueError("보낼 말이 없습니다")
    m = mem or {"items": [], "use": False, "custom": ""}
    parts = ["너는 '로컬 이미지 스튜디오' 앱 안에 있는 대화 도우미다. 이 PC 에서만 돌고 인터넷은 쓰지 못한다. "
             "사용자는 이 앱으로 애니메이션·일러스트 그림을 만드는 사람이다.", APP_INFO, RULES]
    if m.get("use"):
        mem_items = [i for i in m.get("items") or [] if i.get("on", True)]
        mem_items.sort(key=lambda i: (not i.get("pin"), -(i.get("t") or 0)))
        lines, used = [], 0
        for i in mem_items:
            used += est_tokens(i["text"])
            if used > 900:
                break
            lines.append("- " + i["text"])
        if lines:
            parts.append("[사용자에 대한 장기 기억 — 대화에 자연스럽게 활용한다]\n" + "\n".join(lines))
    if use_ctx:
        cl = _ctx_lines(ctx, jobs)
        if cl:
            parts.append("[지금 앱 상황]\n" + "\n".join(cl))
        ll = _lib_lines(lib)
        if ll:
            parts.append("[라이브러리 — 이름은 이대로 쓴다]\n" + "\n".join(ll))
    if m.get("custom", "").strip():   # 작은 모델은 뒤에 있는 지시를 더 잘 따른다
        parts.append("[사용자가 정한 지시 — 위 규칙보다 먼저, 모든 답에서 꼭 지킨다]\n" + m["custom"].strip())
    # 작은 모델은 긴 시스템 글의 규칙을 잊기 쉬워, 마지막 사용자 말 끝에 짧게 다시 알린다(저장되는 대화에는 안 들어감)
    remind = ("한국어로 답한다. 그림 프롬프트를 써 줄 때는 ```prompt 블록 하나에 영어 단부루 태그만 쓴다. "
              "이번 말이 앱에 일을 시킨 것이 아니면 [[실행: …]] 줄을 쓰지 않는다.")
    if m.get("custom", "").strip():
        remind += " 사용자의 지시: " + _cut(m["custom"].strip(), 300)
    fixed = max_reply + 256 + est_tokens(remind) + 80   # 답 자리 + 여유 + 알림 + '앞 대화 빠짐' 안내
    system = "\n\n".join(parts)
    budget = ctx_size - fixed - est_tokens(system)
    if budget < 1500 or est_tokens(hist[-1]["content"]) > budget:   # 보낼 자리가 모자라면 라이브러리 목록부터 뺀다
        system = "\n\n".join(p for p in parts if not p.startswith("[라이브러리"))
        budget = ctx_size - fixed - est_tokens(system)
    keep, used = [], 0
    for msg in reversed(hist):
        n = est_tokens(msg["content"])
        if keep and used + n > budget:
            break
        if not keep and n > budget:
            raise ValueError("보낸 글이 너무 깁니다. LLM 이 한 번에 읽을 수 있는 길이를 넘었습니다. 나눠서 보내세요")
        keep.append(msg)
        used += n
    keep.reverse()
    while keep and keep[0]["role"] != "user":   # 대화는 사용자 말로 시작해야 한다
        keep.pop(0)
    dropped = len(hist) - len(keep)
    if dropped:
        system += f"\n\n(앞의 대화 {dropped}개는 길이 때문에 빠졌다. 기억나지 않는 내용은 사용자에게 다시 물어본다.)"
    out = [{"role": "system", "content": system}] + [{"role": x["role"], "content": x["content"]} for x in keep]
    out[-1] = {"role": "user", "content": out[-1]["content"] + f"\n\n(답 규칙: {remind})"}
    return out, dropped


# ---------------------------------------------------------------- 기억 뽑기
MEM_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "maxItems": 5,
                             "items": {"type": "string", "minLength": 4, "maxLength": 160}}},
    "required": ["items"],
}
MEM_FORMAT = {"type": "json_object", "schema": MEM_SCHEMA}
MEM_SYSTEM = """너는 대화에서 '오래 기억해 둘 만한 사실'만 골라 적는 기록 담당이다.
사용자에 대해 다음 대화에서도 쓸모 있는 것만 고른다:
- 좋아하는 화풍·태그·모델·설정, 싫어하는 것
- 자주 쓰는 캐릭터와 그 특징, 진행 중인 작업이나 목표
- 사용자가 '기억해', '앞으로는 ~해' 라고 한 것
고르지 않는 것: 한 번만 시킨 일, 인사·잡담, 이미 [이미 아는 기억]에 있는 것, 비밀번호·토큰·주소·연락처 같은 개인정보, 어시스턴트가 지어낸 말.
각 항목은 한국어 한 문장(80자 안쪽)으로, '사용자는 ~' 처럼 주어를 밝혀 쓴다. 새로 기억할 것이 없으면 items 를 빈 배열로 둔다.
JSON 만 출력한다: {"items": ["...", "..."]}"""


def memorize_messages(msgs, mem):
    hist = _clean_msgs(msgs)[-16:]
    if not any(m["role"] == "user" for m in hist):
        raise ValueError("기억을 뽑을 대화가 없습니다")
    lines, used = [], 0
    for m in reversed(hist):
        t = ("사용자: " if m["role"] == "user" else "도우미: ") + _cut(m["content"], 1500)
        used += est_tokens(t)
        if used > 4500:
            break
        lines.append(t)
    lines.reverse()
    known = "\n".join("- " + i["text"] for i in (mem or {}).get("items", [])[-60:]) or "(없음)"
    user = f"[이미 아는 기억]\n{_cut(known, 3000)}\n\n[대화]\n" + "\n\n".join(lines)
    return [{"role": "system", "content": MEM_SYSTEM}, {"role": "user", "content": user}]


def parse_memory(raw):
    try:
        d = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw or "", re.S)
        if not m:
            return []
        try:
            d = json.loads(m.group(0))
        except ValueError:
            return []
    items = d.get("items") if isinstance(d, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for t in items[:5]:
        if isinstance(t, dict):
            t = t.get("text")
        if isinstance(t, str) and t.strip():
            out.append(t.strip())
    return out
