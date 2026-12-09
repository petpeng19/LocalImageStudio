# -*- coding: utf-8 -*-
"""LLM 채팅 탭 — 대화 저장, 장기 기억, 앱 상황을 넣은 대화 메시지 만들기.

- 대화는 data/llm_chats.json, 기억·사용자 지시는 data/llm_memory.json 에만 저장한다(이 PC 밖으로 안 나감).
- 파일이 깨져 있으면 지우지 않고 '...broken-시각.json' 으로 옮겨 두고 빈 상태로 시작한다.
- 모델이 한 번에 읽는 길이(문맥)를 넘지 않게, 오래된 대화부터 빼고 보낸다. 빠지기 전에 화면이 앞부분을 요약해 두면
  (대화 기록의 sum = {"n": 요약한 말 수, "text": 요약}) 그 요약을 대신 보낸다.
- 롤플레이 대화(mode "rp"): 대화마다 캐릭터 설정(rp)을 두고, 앱 설명·규칙 대신 연기 지시만 보낸다.
  자주 쓰는 캐릭터 설정은 data/llm_rp.json 에 카드로 저장한다.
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

import llm_learn
import llm_terms
from lis_paths import DATA_DIR

CHATS = DATA_DIR / "llm_chats.json"
MEMORY = DATA_DIR / "llm_memory.json"
RP_CARDS = DATA_DIR / "llm_rp.json"
MAX_CARDS = 300
SUM_CHARS = 6000
# 롤플레이 설정 칸과 길이 한도(글자)
RP_FIELDS = {"name": 60, "desc": 4000, "user": 60, "user_desc": 1000, "scene": 1500, "first": 1500, "extra": 800}   # 다 채워도 기본 문맥(16384)에 들어가는 길이
# 답 분량: (답 토큰 한도, 지시 글)
RP_LEN = {"short": (400, "한 번에 1~3문장으로 짧게 쓴다. 주고받는 속도가 빠른 대화다"),
          "mid": (800, "한 번에 한두 문단(대략 3~7문장)으로 쓴다"),
          "long": (1400, "한 번에 서너 문단으로 길고 자세하게 쓴다. 묘사와 대사를 넉넉히 넣는다")}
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
                "n": len(c.get("msgs") or []), "pin": bool(c.get("pin")), "mode": "rp" if c.get("mode") == "rp" else ""} for c in _chats()]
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
        if isinstance(m.get("fix"), str) and m["fix"].strip():   # 'prompt 블록의 태그를 단부루 목록에 맞췄다' 는 메모
            item["fix"] = m["fix"][:600]
        out.append(item)
    return out


def clean_rp(rp):
    """롤플레이 설정을 다듬는다. 이름이 없으면 오류."""
    if not isinstance(rp, dict):
        raise ValueError("롤플레이 설정이 없습니다")
    out = {k: str(rp.get(k) or "").replace("\r\n", "\n").strip()[:n] for k, n in RP_FIELDS.items()}
    for k in ("name", "user"):
        out[k] = re.sub(r"\s+", " ", out[k])
    out["len"] = rp["len"] if isinstance(rp.get("len"), str) and rp["len"] in RP_LEN else "mid"
    if not out["name"]:
        raise ValueError("상대 캐릭터의 이름을 적으세요")
    return out


def clean_sum(s, n_msgs):
    """앞 대화 요약 {"n": 요약한 말 수, "text"}. 틀렸거나 대화보다 길면 None."""
    if not isinstance(s, dict):
        return None
    n, text = _num(s.get("n")), str(s.get("text") or "").strip()[:SUM_CHARS]
    if n is None or int(n) != n or not (0 < n < n_msgs) or not text:
        return None
    return {"n": int(n), "text": text}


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
        # 롤플레이 설정·앞 대화 요약: 요청에 없으면(덱 등 옛 화면) 저장돼 있던 것을 그대로 둔다
        if (item.get("mode") if "mode" in item else (old or {}).get("mode")) == "rp":
            c["mode"] = "rp"
            c["rp"] = clean_rp(item.get("rp") if isinstance(item.get("rp"), dict) else (old or {}).get("rp"))
        s = clean_sum(item.get("sum") if "sum" in item else (old or {}).get("sum"), len(msgs))
        if s:
            c["sum"] = s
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


# ---------------------------------------------------------------- 롤플레이 캐릭터 카드
def _cards():
    d = _read(RP_CARDS, {"cards": []})
    cs = d.get("cards")
    return [c for c in cs if isinstance(c, dict) and isinstance(c.get("id"), str) and c.get("name")] if isinstance(cs, list) else []


def _card_time(c):
    t = c.get("t")
    return float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) and t == t else 0.0


def rp_cards():
    with _lock:
        out = _cards()
    out.sort(key=_card_time, reverse=True)
    return out


def rp_card_op(b):
    op = b.get("op")
    with _lock:
        cs = _cards()
        if op == "save":
            card = clean_rp(b.get("card"))
            cid = str((b.get("card") or {}).get("id") or "")
            old = next((c for c in cs if c["id"] == cid), None) if cid else None
            if old is None:   # 같은 이름이 있으면 그 카드를 고친다(같은 캐릭터가 여러 장 쌓이지 않게)
                old = next((c for c in cs if c["name"] == card["name"]), None) if b.get("by_name") else None
            if old is None and len(cs) >= MAX_CARDS:
                raise RuntimeError(f"저장한 캐릭터가 {MAX_CARDS}개로 꽉 찼습니다. 안 쓰는 것을 지우세요")
            card["id"] = old["id"] if old else _new_id()
            card["t"] = time.time()
            cs = [c for c in cs if c["id"] != card["id"]] + [card]
        elif op == "delete":
            keep = [c for c in cs if c["id"] != b.get("id")]
            if len(keep) == len(cs):
                raise LookupError("그 캐릭터를 찾지 못했습니다")
            cs = keep
            card = None
        else:
            raise ValueError("없는 동작입니다")
        _write(RP_CARDS, {"cards": cs})
    cs.sort(key=_card_time, reverse=True)
    return {"cards": cs, "id": card["id"] if card else ""}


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
- 캐릭터 여러 명이나 캐릭터 폴더를 말해 생성을 시키면 캐릭터마다 따로(한 장에 한 명) 만든다: 장수 = 캐릭터 수 × 씬 수 × 씬마다 장수. '같이·함께' 라고 해야 한 장에 같이 넣는다. '의상 없이', '기본 의상만 빼고' 도 된다.
- 선별 갤러리: ★선별·보류·제외·숨기기, 자동 선별(태거가 씬마다 N장 고름), 누끼(배경 지우기), LoRA 데이터셋 모으기.
- 프롬프트는 단부루 태그(영어 소문자, 쉼표로 구분, 밑줄 대신 띄어쓰기)를 쓴다. 이름 속 괄호는 \\( \\) 로 쓰고, (태그:1.2) 는 가중치다."""

RULES = """[규칙]
- 한국어로, 친근하지만 짧고 분명하게 답한다. 모르는 것은 지어내지 말고 모른다고 말한다.
- 인터넷을 못 쓰므로 요즘 유행·최신 소식·새 모델 같은 것은 '확인할 수 없다'고 먼저 말하고, 아는 범위의 일반적인 이야기만 한다.
- 바로 앞에서 한 답을 그대로 되풀이하지 않는다. 사용자가 '?' 처럼 짧게 되묻거나 낱말 하나만 보내면 앞 대화에 이어진 말로 보고 그 뜻에 맞춰 답한다(예: 앞에서 무엇을 지울지 물었는데 '미분류' 라고 하면 그걸로 바로 진행한다).
- 실행 줄: 사용자가 이번 말에서 앱에 일을 시키면, 되묻지 말고 한두 줄로 무엇을 할지 말한 뒤 맨 마지막 줄에 이렇게 쓴다:
  [[실행: (시킨 일을 한 줄로. 앞 대화에서 정해진 대상·장수·그룹 이름을 빠짐없이 넣는다)]]
  그러면 화면에 계획 카드가 뜨고, 사용자가 카드에서 확인하고 '실행' 을 눌러야 실제로 된다. 너는 직접 실행하지 못하므로 '했습니다·삭제했습니다' 라고 말하지 않고 '계획 카드를 띄울게요' 처럼 말한다.
  실행 줄로 시킬 수 있는 일: 그림 생성 · 자동 선별 · 씬 만들기/고치기 · 씬 그룹 만들기 · 씬 정리(★선별·보류만 남기고 미분류·제외 이미지를 휴지통으로) · 선별 갤러리에서 고른 이미지에 ★/보류/제외 표시·숨기기·누끼·LoRA 데이터셋 넣기 · ZIP/폴더 내보내기 · 생성 취소 · 모델 메모리 비우기 · 그림 모델·스텝·CFG·크기·시드 바꾸기 · 추가 프롬프트 넣기 · 캐릭터·씬 그룹 고르기 · 프리셋 적용 · 화면·창·폴더 열기 · 테마 바꾸기 · 이미지 모델 받기/지우기 · 앱 종료.
  실행 줄로도 못 하는 일: 인페인트·검열 붓질, LoRA 학습, 캐릭터 만들기·지우기, 씬·그룹 지우기, 이미지를 한 장씩 골라 영구 삭제하기. 이런 것은 '그건 내가 못 한다' 고 분명히 말하고, 화면 어디에서 하는지만 알려 준다.
  질문·상담·아이디어·'프롬프트 만들어줘'(글만 써 달라는 것)에는 실행 줄을 절대 쓰지 않는다. 앞에서 한 실행 줄을 되풀이하지 않는다.
- 그림 프롬프트를 써 줄 때는 ```prompt 코드 블록 하나에 단부루 태그만 쉼표로 쓴다(예: sitting, on bench, reading, holding book, looking down, park, upper body).
  문장·설명·미드저니 옵션(--ar 같은 것)은 넣지 않는다. 라이브러리 캐릭터 이름은 넣지 않는다(앱이 캐릭터 프롬프트를 따로 붙인다). 화면이 '추가 프롬프트에 붙이기' 버튼을 붙인다. 설명이 필요하면 블록 밖에 짧게 쓴다.
  장면 프롬프트에는 사용자가 말한 것만 쓴다: 행동·자세, 표정, 구도(upper body, from above, pov …), 사용자가 말한 장소·소품. 말하지 않은 이야기·장소·옷·분위기를 지어내지 않고, 머리색·눈색·품질 태그(masterpiece …)도 넣지 않는다.
  [낱말 풀이]에 있는 말은 그 태그를 그대로 쓴다. 풀이에 없고 뜻을 모르는 말이 핵심이면 지어내지 말고 무슨 뜻인지 먼저 묻는다.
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
           "gallery": "선별 갤러리 보기", "gal_selected": "선별 갤러리에서 고른 이미지 수"}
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


def _fit(hist, budget):
    """뒤에서부터 budget 토큰까지 담는다. (남긴 말, 쓴 토큰)"""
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
    return keep, used


# ---------------------------------------------------------------- 답 길이
# 단계 → (답 자리 토큰, 모델에게 주는 말). 자리만 줄이면 글이 중간에 끊길 뿐이라 말로도 알린다. "max" 의 자리는 reply_top 이 정한다
REPLY_LEVELS = {
    "short": (400, "짧게 답한다: 핵심만 서너 문장으로. 머리말·맺음말을 붙이지 않는다."),
    "mid": (1536, ""),
    "long": (3072, "자세히 답한다: 필요한 설명·예시·단계를 빠뜨리지 않고 쓴다."),
    "max": (8192, "아주 자세히 답한다: 빠짐없이 쓰고, 길어져도 된다."),
}
REPLY_MIN = 64
REPLY_KEEP = 4200     # 시스템 글·이번 말·앞 대화에 남겨 둘 자리(어림 — 실제로 모자라면 build_messages 가 답 자리를 더 줄인다)
REPLY_FLOOR = 256     # 이번 말이 안 들어갈 때 답 자리를 줄이는 아래 한도
CHAT_KEEP = 1500      # 답 자리를 '보통' 보다 크게 잡았을 때도 앞 대화에 남겨 두는 자리


def reply_note(level, tokens):
    """모델에게 줄 답 길이 말. 실제 답 자리(tokens) 기준이다 — 자리가 줄었는데 '길게 써라' 고 하면 끊기기만 한다."""
    if level == "short":
        return REPLY_LEVELS["short"][1]
    if level in ("long", "max"):
        return REPLY_LEVELS[level][1] if tokens >= 2000 else ""
    if level == "custom":
        chars = max(50, int(tokens * 0.7) // 50 * 50)   # 한글은 한 글자가 1토큰을 조금 넘는다
        return f"답은 약 {chars:,}자 안에서 끝낸다." if tokens < 1200 else f"자세히 답해도 된다(약 {chars:,}자까지)." if tokens > 2000 else ""
    return ""


def reply_top(ctx_size=8192):
    """답 길이 '최대' 의 자리: 문맥의 1/3(앞 대화가 들어갈 자리를 남긴다)."""
    return max(1536, min(8192, int(ctx_size) // 3))


def reply_levels(ctx_size=8192):
    top = reply_top(ctx_size)
    return {k: min(v[0], top) for k, v in REPLY_LEVELS.items()}


def reply_spec(level, tokens=None, ctx_size=8192, reserve=0):
    """화면이 고른 답 길이 → {"level", "tokens": 답 자리, "note": 모델에게 줄 말, "asked": 바란 자리}.
    level: "short"·"mid"(기본)·"long"·"max"·"custom"(tokens 가 자리). 문맥에 안 들어가면 tokens 를 줄인다(asked 와 달라짐)."""
    if level is None or level is False or level == "" or (isinstance(level, (int, float)) and level == 0):
        level = "mid"
    if level == "custom":
        if isinstance(tokens, bool) or not isinstance(tokens, (int, float)) or tokens != tokens or abs(tokens) == float("inf"):
            raise ValueError("답 길이 토큰 수를 숫자로 적으세요")
        want = max(REPLY_MIN, min(32768, int(tokens)))
    elif isinstance(level, str) and level in REPLY_LEVELS:
        want = reply_levels(ctx_size)[level]
    else:
        raise ValueError("답 길이를 알 수 없습니다")
    n = min(want, max(REPLY_FLOOR, int(ctx_size) - int(reserve or 0) - REPLY_KEEP))
    return {"level": level, "tokens": n, "note": reply_note(level, n), "asked": want}


def build_messages(msgs, lib=None, ctx=None, jobs="", mem=None, use_ctx=True, max_reply=1536, ctx_size=8192,
                   summary=None, reserve=0, reply_level=None):
    """대화 기록 → llama-server 메시지. 길면 오래된 대화부터 뺀다.
    summary 가 있으면 그 앞의 말들은 요약으로 대신한다. reserve 는 생각 단계가 쓸 토큰 자리. reply_level 은 고른 답 길이(reply_spec 의 level).
    이번 말이 안 들어가면 답 자리(max_reply)를 줄인다 — 실제로 쓴 답 자리는 돌려주는 정보의 "reply" 에 있다.
    (메시지, {"dropped": 뺀 개수, "fill": 대화 자리를 채운 정도 0~1, "summed": 요약으로 대신한 말 수})를 돌려준다."""
    hist = _clean_msgs(msgs)
    while hist and hist[-1]["role"] != "user":
        hist.pop()
    if not hist:
        raise ValueError("보낼 말이 없습니다")
    summ = clean_sum(summary, len(hist))
    if summ:
        hist = hist[summ["n"]:]
    m = mem or {"items": [], "use": False, "custom": ""}
    parts = ["너는 '로컬 스튜디오' 앱 안에 있는 대화 도우미다. 이 PC 에서만 돌고 인터넷은 쓰지 못한다. "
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
    if summ:
        parts.append("[이 대화의 앞부분 요약 — 이미 나눈 이야기다. 여기 적힌 결정·이름·숫자를 그대로 이어 간다]\n" + summ["text"])
    if use_ctx:
        cl = _ctx_lines(ctx, jobs)
        if cl:
            parts.append("[지금 앱 상황]\n" + "\n".join(cl))
        ll = _lib_lines(lib)
        if ll:
            parts.append("[라이브러리 — 이름은 이대로 쓴다]\n" + "\n".join(ll))
    # 이번 말(과 바로 앞 말)에 나온 한국어 낱말의 단부루 태그 — 작은 모델이 은어·외래어를 몰라 엉뚱한 장면을 지어내는 것을 막는다
    said = " ".join(x["content"] for x in [h for h in hist if h["role"] == "user"][-2:])
    hits = llm_terms.find(said, llm_terms.from_notes([i["text"] for i in m.get("items") or [] if i.get("on", True)]), llm_terms.lib_names(lib))
    terms = [f"{k} = {v}" for k, v in hits]
    if use_ctx:   # 사용자가 비슷한 장면을 이미 만들어 둔 씬 — 프롬프트를 쓸 때 그 사람의 태그 쓰는 법을 따르게
        ex = llm_learn.example_lines(hist[-1]["content"] if hist else said, lib, llm_terms.tags_of(hits))
        if ex:
            parts.append("[비슷한 내 씬 — 프롬프트를 쓸 때 이 태그 쓰는 법을 따른다. 사용자가 말하지 않은 것은 가져오지 않는다]\n"
                         + "\n".join("- " + e for e in ex))
    if terms:
        parts.append("[낱말 풀이 — 이 말들은 이 단부루 태그로 쓴다]\n" + "\n".join("- " + t for t in terms))
    if m.get("custom", "").strip():   # 작은 모델은 뒤에 있는 지시를 더 잘 따른다
        parts.append("[사용자가 정한 지시 — 위 규칙보다 먼저, 모든 답에서 꼭 지킨다]\n" + m["custom"].strip())
    # 작은 모델은 긴 시스템 글의 규칙을 잊기 쉬워, 마지막 사용자 말 끝에 짧게 다시 알린다(저장되는 대화에는 안 들어감)
    def _remind(n_reply):
        r = ("한국어로 답한다. 앞의 답을 되풀이하지 않는다. 그림 프롬프트는 ```prompt 블록 하나에 영어 단부루 태그만, 사용자가 말한 것만 쓴다. "
             "앱에 일을 시킨 말이면 되묻지 말고 마지막 줄에 [[실행: …]] 을 쓰고, 아니면 쓰지 않는다.")
        note = reply_note(reply_level, n_reply)
        if note:
            r += " " + note
        if terms:
            r += " 낱말 풀이: " + "; ".join(terms[:8]) + "."
        if m.get("custom", "").strip():
            r += " 사용자의 지시: " + _cut(m["custom"].strip(), 300)
        return r

    max_reply = int(max_reply)
    remind = _remind(max_reply)
    rest = int(reserve or 0) + 256 + est_tokens(remind) + 80   # 생각 자리 + 여유 + 알림 + '앞 대화 빠짐' 안내 (답 자리는 따로 뺀다)
    last = est_tokens(hist[-1]["content"])
    system = "\n\n".join(parts)
    budget = ctx_size - rest - max_reply - est_tokens(system)
    if budget < 1500 or last > budget:   # 보낼 자리가 모자라면 라이브러리 목록부터 뺀다
        system = "\n\n".join(p for p in parts if not p.startswith("[라이브러리"))
        budget = ctx_size - rest - max_reply - est_tokens(system)
    # 답 자리를 크게 잡아 대화가 못 들어가면 답 자리를 줄인다: 앞 대화 자리(CHAT_KEEP)는 '보통' 답 자리까지만, 이번 말은 REPLY_FLOOR 까지 내준다
    for need, floor in ((min(sum(est_tokens(h["content"]) for h in hist), CHAT_KEEP), REPLY_LEVELS["mid"][0]), (last, REPLY_FLOOR)):
        if budget < need and max_reply > floor:
            give = min(max_reply - floor, need - budget)
            max_reply -= give
            budget += give
    remind = _remind(max_reply)   # 줄어든 답 자리에 맞는 말로(글 길이는 같거나 짧아진다)
    if last > budget and reserve:   # 답 자리를 다 줄여도 안 들어간다: 생각 자리가 문맥을 차지한 경우는 고칠 방법을 알려 준다
        raise ValueError("보낼 자리가 모자랍니다. 위의 '추론' 을 낮추거나 끄고 다시 보내세요(LLM 도우미 → 기억 길이를 늘려도 됩니다)")
    keep, used = _fit(hist, budget)
    while keep and keep[0]["role"] != "user":   # 대화는 사용자 말로 시작해야 한다
        keep.pop(0)
    dropped = len(hist) - len(keep)
    if dropped:
        system += f"\n\n(앞의 대화 {dropped}개는 길이 때문에 빠졌다. 기억나지 않는 내용은 사용자에게 다시 물어본다.)"
    out = [{"role": "system", "content": system}] + [{"role": x["role"], "content": x["content"]} for x in keep]
    # 알림을 사용자 말 앞에 둔다 — 뒤에 붙이면 '?' 같은 짧은 말이 규칙 글에 묻혀, 모델이 앞 답을 되풀이했다
    out[-1] = {"role": "user", "content": f"(답 규칙: {remind})\n\n" + out[-1]["content"]}
    return out, {"dropped": dropped, "fill": 1.0 if dropped else round(min(1.0, used / max(1, budget)), 2),
                 "summed": summ["n"] if summ else 0, "reply": max_reply}


# ---------------------------------------------------------------- 롤플레이
RP_START = "(상황극을 시작한다.)"
RP_GO_ON = "(이어서 계속한다.)"
# 진짜 모델(Qwen 27B IQ3)로 견줘 정한 값: 낱말 벌점(repeat_penalty)은 한국어 낱말 조각을 깨뜨려 오타·외국어가 늘어서 끄고,
# 같은 구절 되풀이만 막는 DRY 를 쓴다. 온도 0.85 → 0.7 로 오타가 줄었다.
RP_SAMPLER = {"top_p": 0.95, "min_p": 0.1, "repeat_penalty": 1.0,
              "dry_multiplier": 0.8, "dry_base": 1.75, "dry_allowed_length": 4, "dry_penalty_last_n": 2048}
RP_TEMP = 0.7
# 쓰는 법: 짧은·보통 분량은 *행동* 과 "대사", 긴 분량은 소설처럼(지문에 별표를 안 붙임 — 긴 글에서 별표가 들쭉날쭉해져서)
RP_FORM = {"short": "대사는 큰따옴표 \"…\" 안에, 행동·표정·주변 묘사는 *별표 사이* 에 쓴다.",
           "mid": "대사는 큰따옴표 \"…\" 안에, 행동·표정·주변 묘사는 *별표 사이* 에 쓴다.",
           "long": "소설처럼 쓴다. 대사는 큰따옴표 \"…\" 안에, 행동·표정·주변 묘사(지문)는 별표 없이 그냥 문장으로 쓰고, 문단 사이는 한 줄 띄운다."}
# 작은 모델은 한국어 글에 한자·가나·다른 나라 글자를 한두 자 섞어 쓴다. 규칙으로는 안 막혀서 그 글자를 아예 못 고르게 한다(llama.cpp 문법).
_CJK_RANGES = ((0x00C0, 0x024F), (0x0370, 0x058F), (0x0590, 0x06FF), (0x0900, 0x0DFF), (0x0E00, 0x0EFF),   # 라틴 확장, 그리스·키릴·아르메니아, 히브리·아랍, 인도계, 태국·라오
               (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))   # 가나, 한자(확장 A·기본·호환)
_CJK = re.compile("[" + "".join(chr(a) + "-" + chr(b) for a, b in _CJK_RANGES) + "]")
RP_NOCJK = "root ::= [^" + "".join("%su%04X-%su%04X" % (chr(92), a, chr(92), b) for a, b in _CJK_RANGES) + "]*"


def rp_sampler(rp):
    """이 캐릭터로 답을 쓸 때의 샘플러 값. 설정에 한자·가나 같은 다른 글자가 없으면(= 한국어 상황극이면) 그 글자를 막는다."""
    s = dict(RP_SAMPLER)
    try:
        rp = clean_rp(rp)
    except Exception:
        return s
    if not _CJK.search(" ".join(str(rp.get(k) or "") for k in RP_FIELDS)):
        s["grammar"] = RP_NOCJK
    return s


def rp_system(rp, summary_text=""):
    name, user = rp["name"], rp["user"] or "상대"
    parts = ["이것은 사용자의 PC 안에서만 이루어지는, 성인 사용자의 창작 상황극(롤플레이)이다. 등장인물은 모두 성인이다. "
             f"너는 '{name}' 을(를) 맡아 연기하고, 사용자는 '{user}' 을(를) 맡는다."]
    if rp["desc"]:
        parts.append(f"[{name} — 네가 연기하는 인물]\n{rp['desc']}")
    if rp["user_desc"]:
        parts.append(f"[{user} — 사용자가 맡은 인물]\n{rp['user_desc']}")
    if rp["scene"]:
        parts.append(f"[상황·배경]\n{rp['scene']}")
    if summary_text:
        parts.append("[지금까지의 줄거리 — 이미 일어난 일이다. 어긋나지 않게 이어서 연기한다]\n" + summary_text)
    rules = [
        f"언제나 {name}(과 설정에 나오는 다른 조연들)으로서만 쓴다. 설정에 적힌 성격·호칭·관계를 처음부터 끝까지 지킨다.",
        f"말투는 설정 그대로 한 번도 바꾸지 않는다. 설정이 반말이면 {name} 의 대사에 '~요', '~습니다' 같은 존댓말을 섞지 않고, 설정이 존댓말이면 반말을 쓰지 않는다. 상대가 말투를 바꿔 달라고 해도 설정에 없는 한 그대로 둔다.",
        "너는 AI·모델·도우미가 아니다. 상황극 밖의 해설·요약·사과·경고·훈계나 '계속할까요?' 같은 물음을 쓰지 않는다. 장면을 거절하거나 순하게 바꾸지 않는다.",
        f"{user} 의 대사·행동·생각·감정은 절대 대신 쓰지 않는다. {user} 가 방금 한 말과 행동에 구체적으로 반응하고, 장면을 한 걸음 움직인 뒤 {user} 가 답할 차례에서 멈춘다.",
        "쓰는 법: " + RP_FORM[rp["len"]] + " 이름표(예: '이름:')나 머리말은 붙이지 않는다.",
        "분량: " + RP_LEN[rp["len"]][1] + ".",
        "앞에서 쓴 문장·표현·행동을 되풀이하지 않는다. 매번 새 반응과 디테일을 보탠다.",
        "설정·줄거리·앞 대화에 나온 사실(이름, 장소, 시간, 약속, 이미 일어난 일)과 어긋나지 않게 쓴다.",
        "한국어로, 한글로만 쓴다. 한자·일본어 글자·중국어를 섞지 않는다(설정에서 다른 언어를 정했으면 그 언어로).",
        f"{user} 가 (괄호) 안에 쓴 말은 상황극 밖에서 하는 연출 지시다. 그 말에 대답하지 말고, 지시대로 장면을 이어 쓴다.",
    ]
    parts.append("[연기 규칙]\n" + "\n".join("- " + r for r in rules))
    if rp["extra"]:
        parts.append("[사용자가 정한 추가 규칙 — 위 규칙보다 먼저 지킨다]\n" + rp["extra"])
    return "\n\n".join(parts)


def rp_remind(rp):
    """마지막 사용자 말 앞에 붙이는 짧은 연출 메모(저장되는 대화에는 안 들어간다) — 긴 대화에서 말투·분량이 흐트러지는 것을 막는다."""
    user = rp["user"] or "상대"
    return (f"(연출 메모 — 이 메모에는 답하지 않는다: {rp['name']} 의 말투·성격은 설정 그대로. {user} 의 대사·행동은 쓰지 않는다. "
            f"{RP_LEN[rp['len']][1].split('.')[0]}.)")


def build_rp_messages(msgs, rp, summary=None, ctx_size=8192, reserve=0, remind=True):
    """롤플레이 대화 → llama-server 메시지. (메시지, 정보, 답 토큰 한도)를 돌려준다.
    대화가 캐릭터의 첫 대사로 시작하거나 캐릭터 말로 끝나도 된다(끝나면 '이어서 계속' 으로 본다)."""
    rp = clean_rp(rp)
    hist = _clean_msgs(msgs)
    summ = clean_sum(summary, len(hist))
    if summ:
        hist = hist[summ["n"]:]
    max_reply = RP_LEN[rp["len"]][0]
    system = rp_system(rp, summ["text"] if summ else "")
    note = rp_remind(rp) if remind else ""
    budget = ctx_size - max_reply - int(reserve or 0) - 256 - est_tokens(system) - est_tokens(note) - 60
    if budget < 600:
        raise ValueError("캐릭터 설정이 너무 깁니다. 설정을 줄이거나 LLM 문맥 크기를 늘리세요")
    keep, used = _fit(hist, budget)
    dropped = len(hist) - len(keep)
    if dropped:
        system += f"\n\n(앞의 대화 {dropped}개는 길이 때문에 빠졌다. 남은 대화와 설정에 맞춰 자연스럽게 이어 간다.)"
    # 어떤 모델의 대화 틀은 사용자 말로 시작하고 번갈아 나와야 한다 — 모자란 자리는 짧은 연출 말로 채운다
    seq = []
    for x in keep:
        if not seq and x["role"] == "assistant":
            seq.append({"role": "user", "content": RP_START})
        if seq and seq[-1]["role"] == x["role"]:
            if x["role"] == "user":
                seq[-1] = {"role": "user", "content": seq[-1]["content"] + "\n\n" + x["content"]}
                continue
            seq.append({"role": "user", "content": RP_GO_ON})
        seq.append({"role": x["role"], "content": x["content"]})
    if not seq:   # 아직 아무 말도 없으면 캐릭터가 장면을 연다
        seq.append({"role": "user", "content": RP_START})
    elif seq[-1]["role"] == "assistant":
        seq.append({"role": "user", "content": RP_GO_ON})
    if note:
        seq[-1] = {"role": "user", "content": note + "\n\n" + seq[-1]["content"]}
    info = {"dropped": dropped, "fill": 1.0 if dropped else round(min(1.0, used / max(1, budget)), 2),
            "summed": summ["n"] if summ else 0}
    return [{"role": "system", "content": system}] + seq, info, max_reply


# ---------------------------------------------------------------- 앞 대화 요약
SUM_SYSTEM = """너는 긴 대화의 앞부분을 간추리는 기록 담당이다. 뒤에서 대화를 이어 갈 때 꼭 필요한 것만 한국어로, 아래 두 묶음으로 적는다.

[정해진 것]
- 한 줄에 하나씩: 사용자가 원한 것과 그 까닭, 정해진 이름·숫자·설정·고른 것, 사용자가 싫다고 한 것, 받아들여진 제안
[한 일과 남은 일]
- 이미 한 일, 아직 안 끝난 일을 순서대로 짧게

규칙:
- [앞 요약]이 있으면 그 [정해진 것]의 줄을 하나도 빼지 않고 먼저 그대로 옮긴 뒤 새로 정해진 것을 보탠다. 바뀐 것만 고쳐 쓴다.
- 누가 말했는지 헷갈리지 않게 '사용자는 …', '도우미는 …' 처럼 주어를 쓴다.
- 말투나 인사는 뺀다. 대화에 없는 것은 지어내지 않는다. 800자 안쪽. 요약만 출력한다."""
SUM_SYSTEM_RP = """너는 상황극(롤플레이) 대화의 앞부분을 간추리는 기록 담당이다. 뒤에서 연기를 이어 갈 때 꼭 필요한 것만 한국어로, 아래 세 묶음으로 적는다.

[정해진 사실]
- 한 줄에 하나씩: 인물마다 밝혀진 것(이름·나이·직업·키우는 동물·좋아하는 것), 약속, 비밀, 주고받은 물건, 장소 이름, 서로 부르는 호칭
[줄거리]
- 일어난 일을 순서대로, 다섯 줄 안쪽으로 아주 짧게. 두 사람의 관계와 감정이 어떻게 달라졌는지
[지금]
- 마지막 장면의 곳·때·상태, 아직 끝나지 않은 일

규칙:
- [앞 줄거리]가 있으면 그 [정해진 사실]의 줄을 하나도 빼지 않고 먼저 그대로 옮긴 뒤 새 사실을 보탠다. 바뀐 것만 고쳐 쓴다. [줄거리]는 앞의 것을 한두 줄로 줄이고 새 일을 잇는다([정해진 사실]에 적은 것을 되풀이하지 않는다).
- 문장마다 누가 했는지 이름을 주어로 쓴다. 누구의 일인지 바꿔 적지 않는다(대화 줄 머리의 이름이 그 말·행동의 주인이다).
- 대사를 그대로 옮기지 않는다. 대화에 없는 것은 지어내지 않는다. 수위가 높은 장면도 빼거나 돌려 말하지 않고 일어난 그대로 적는다.
- 800자 안쪽. 요약만 출력한다."""


def summary_messages(msgs, prev="", rp=None, ctx_size=8192):
    """앞에서부터 담을 수 있는 만큼의 말을 요약하게 한다. (메시지, 담은 말 수)"""
    hist = _clean_msgs(msgs)
    if not hist:
        raise ValueError("요약할 대화가 없습니다")
    if rp:
        rp = clean_rp(rp)
        who = {"user": rp["user"] or "상대", "assistant": rp["name"]}
    else:
        who = {"user": "사용자", "assistant": "도우미"}
    prev = str(prev or "").strip()[:SUM_CHARS]
    budget = ctx_size - 900 - 256 - est_tokens(SUM_SYSTEM_RP) - est_tokens(prev) - 60
    lines, used = [], 0
    for m in hist:
        t = f"{who[m['role']]}: " + _cut(m["content"], 3000)
        used += est_tokens(t)
        if lines and used > budget:
            break
        lines.append(t)
    head = (f"[{'앞 줄거리' if rp else '앞 요약'}]\n{prev}\n\n" if prev else "") + ("[이어지는 대화]\n" if prev else "[대화]\n")
    if rp:   # 누가 한 말·행동인지 헷갈리지 않게(작은 모델은 지문의 주인을 바꿔 적는다)
        head = (f"[인물] {who['assistant']} = 상황극의 인물, {who['user']} = 사용자가 맡은 인물. "
                f"'{who['assistant']}:' 줄의 행동·지문은 {who['assistant']} 가 한 것이고, '{who['user']}:' 줄은 {who['user']} 가 한 것이다.\n\n") + head
    return [{"role": "system", "content": SUM_SYSTEM_RP if rp else SUM_SYSTEM},
            {"role": "user", "content": head + "\n\n".join(lines)}], len(lines)


def clean_summary(text):
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(text or "").strip()).strip()
    t = re.sub(r"^\s*(?:\[?(?:요약|줄거리|앞 줄거리|앞 요약)\]?\s*[:：]?\s*\n)", "", t)
    return t[:SUM_CHARS]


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
고르지 않는 것: 이번에 시킨 일과 그 내용(무엇을·누구로·몇 장 생성·선별·정리해 달라는 말 — '사용자는 ~를 N장씩 생성하기를 원한다' 같은 문장은 절대 쓰지 않는다), 인사·잡담, 이미 [이미 아는 기억]에 있는 것, 비밀번호·토큰·주소·연락처 같은 개인정보, 어시스턴트가 지어낸 말.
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
