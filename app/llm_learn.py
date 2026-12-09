# -*- coding: utf-8 -*-
"""사용자 라이브러리·생성 기록에서 배우기 — 이 PC 안에서만 읽고, 어디에도 보내지 않는다.

1) 비슷한 씬 예시: 지시문의 한국어 낱말이 사용자가 이름 붙인 씬(예: '카페에서 독서')과 겹치거나, 낱말 풀이로 나온 태그가
   그 씬의 프롬프트와 겹치면 그 씬의 프롬프트를 '이 사용자가 비슷한 장면을 쓰는 법' 으로 LLM 에게 보여 준다(최대 3개).
2) 자주 쓰는 태그: 생성 기록(history.jsonl)의 서로 다른 프롬프트에서 태그마다 몇 번 썼는지 센다. 태그 맞추기에서 후보가
   비슷하면 사용자가 쓰던 태그를 먼저 내놓는다. 기록은 뒤 스레드에서 한 번 읽고(약 1초), 파일이 바뀌면 다시 읽는다.
"""
import json
import math
import re
import threading
import time

from lis_paths import DATA_DIR

HISTORY = DATA_DIR / "history.jsonl"

# 씬 이름에서 낱말로 치지 않을 말(장면이 아니라 일·형식을 가리킨다)
_STOP = {"씬", "장면", "그룹", "만들어", "만들기", "만들어줘", "뽑아", "뽑아줘", "생성", "생성해", "생성해줘", "그려", "그려줘", "이미지", "그림",
         "캐릭터", "프롬프트", "넣어", "넣어줘", "해줘", "주세요", "하나", "새로", "새", "추가", "기본", "버전", "기타", "같은", "비슷한",
         "느낌", "이런", "그런", "저런", "어떤", "모든", "전부", "전체", "각각", "정도", "그리고", "에서", "으로", "있는", "없는", "하는", "nsfw",
         "수정", "테스트", "얼굴", "거대", "전투", "표정", "다시", "고쳐", "바꿔", "공격"}
_JOSA = ("에서는", "에서도", "에서", "으로는", "으로", "처럼", "까지", "부터", "하고", "이랑", "랑", "에게", "한테", "의", "을", "를", "이", "가",
         "은", "는", "에", "도", "만", "와", "과", "로")
_TOK = re.compile(r"[가-힣]{2,}|[a-z][a-z0-9]{2,}")


def _tokens(text):
    out = set()
    for w in _TOK.findall(str(text or "").lower()):
        if re.match(r"[가-힣]", w):
            for j in _JOSA:
                if w.endswith(j) and len(w) - len(j) >= 2:
                    w = w[: -len(j)]
                    break
        if w not in _STOP:
            out.add(w)
    return out


def _tags(prompt):
    """프롬프트 → 태그 집합. 가중치 괄호·':1.3' 은 떼고, 이름 속 '\\(fate\\)' 는 글자 괄호로 둔다."""
    out = set()
    for x in re.split(r"[,\n]", str(prompt or "")):
        x = x.replace("\\(", "\x00").replace("\\)", "\x01")
        x = re.sub(r"[()\[\]{}]", "", x)
        x = re.sub(r":\s*-?[\d.]+\s*$", "", x.strip())
        x = x.replace("\x00", "(").replace("\x01", ")").strip().lower().replace("_", " ")
        x = re.sub(r"\s+", " ", x)
        if x and not x.startswith(("@", "<")) and len(x) <= 60:
            out.add(x)
    return out


_cache = {"key": None, "scenes": [], "df": {}, "n": 0}
_lock = threading.Lock()


def _index(lib):
    """씬 → (이름 낱말, 이름 글자(띄어쓰기 뺌), 태그). 라이브러리가 바뀌면 다시 만든다."""
    scenes = [s for s in (lib or {}).get("scenes") or [] if isinstance(s, dict) and s.get("name") and s.get("prompt")]
    key = hash(tuple((str(s.get("name")), str(s.get("prompt")), str(s.get("group_id"))) for s in scenes))
    with _lock:
        if _cache["key"] == key:
            return _cache
        groups = {g.get("id"): g.get("name") for g in (lib or {}).get("scene_groups") or [] if isinstance(g, dict)}
        rows, df = [], {}
        for s in scenes:
            nm = str(s["name"])
            if not re.search(r"[가-힣]", nm):            # '001' 같은 번호 이름은 뜻이 없다
                continue
            toks = _tokens(nm)
            rows.append({"name": nm, "flat": re.sub(r"\s+", "", nm), "toks": toks, "tags": _tags(s["prompt"]),
                         "prompt": str(s["prompt"]), "group": groups.get(s.get("group_id")) or ""})
            for t in toks:
                df[t] = df.get(t, 0) + 1
        _cache.update(key=key, scenes=rows, df=df, n=len(rows))
        return _cache


def examples(text, lib, term_tags=(), k=3):
    """지시문과 비슷한 사용자 씬 → [(씬 이름, 그룹 이름, 프롬프트)] (점수 높은 순, 없으면 빈 목록)."""
    try:
        idx = _index(lib)
    except (AttributeError, TypeError):
        return []
    n = idx["n"]
    if not n:
        return []
    words = _tokens(text)
    flat = re.sub(r"\s+", "", str(text or ""))
    want = {str(t).strip().lower() for t in term_tags or () if str(t).strip()}
    scored = []
    for r in idx["scenes"]:
        s, hit, strong = 0.0, 0, False
        for t in r["toks"]:
            df = idx["df"].get(t, 1)
            if df > max(3, n * 0.03):                   # 씬 이름에 흔한 말(전투·기본 …)은 세지 않는다
                continue
            exact = t in words
            # 붙여 쓴 말 속에서 찾는 것은 세 글자 이상이 낱말 첫머리에 있을 때만('모래사장' 의 모래, '식사하는' 의 사하는 아니다)
            if exact or (len(t) >= 3 and re.search(r"(?<![가-힣])" + re.escape(t), flat)):
                s += math.log(1 + n / df)
                hit += 1
                strong = strong or (exact and len(t) >= 3)
        common = want & r["tags"]
        s += 0.8 * len(common)
        # 낱말 하나만 맞았으면 태그도 하나는 겹치거나, 그 낱말이 세 글자 이상 그대로 쓰였어야 한다
        if len(common) >= 2 or (s >= 2.0 and (hit >= 2 or (hit == 1 and (common or strong)))):
            scored.append((s, r))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], set()
    for s, r in scored:
        if r["prompt"] in seen:
            continue
        seen.add(r["prompt"])
        out.append((r["name"], r["group"], r["prompt"]))
        if len(out) >= k:
            break
    return out


def example_lines(text, lib, term_tags=(), k=3, width=260):
    out = []
    for nm, grp, p in examples(text, lib, term_tags, k):
        p = re.sub(r"\s+", " ", p).strip().rstrip(",")
        if len(p) > width:
            p = p[:width].rsplit(",", 1)[0] + ", …"
        out.append(f"'{nm}'" + (f" ({grp})" if grp else "") + f": {p}")
    return out


# ---------------------------------------------------------------- 생성 기록에서 자주 쓰는 태그
_use = {"key": None, "count": {}, "busy": False, "t": 0.0}
REREAD = 600   # 생성 중에는 장마다 기록이 늘어나므로 10분에 한 번만 다시 읽는다


def _read_history(key):
    seen, cnt = set(), {}
    try:
        _read_into(seen, cnt)
    except Exception:   # noqa: BLE001 — 기록 한 줄이 이상해도 다음에 다시 읽을 수 있게(busy 를 꼭 푼다)
        pass
    finally:
        with _lock:
            _use.update(key=key, count=cnt, busy=False, t=time.time())


def _read_into(seen, cnt):
    try:
        with open(HISTORY, "rb") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("status") != "done":
                    continue
                pr = d.get("params")
                p = pr.get("prompt") if isinstance(pr, dict) else None
                if not isinstance(p, str) or p in seen:
                    continue
                seen.add(p)
                for t in _tags(p):
                    cnt[t] = cnt.get(t, 0) + 1
    except OSError:
        cnt.clear()


def usage():
    """태그 → 그 태그를 쓴 서로 다른 프롬프트 수. 아직 다 못 읽었으면 지난 값(처음엔 빈 사전)을 돌려주고 뒤에서 읽는다."""
    try:
        st = HISTORY.stat()
        key = (st.st_size, st.st_mtime_ns)
    except OSError:
        return {}
    with _lock:
        if _use["key"] != key and not _use["busy"] and (not _use["key"] or time.time() - _use["t"] > REREAD):
            _use["busy"] = True
            threading.Thread(target=_read_history, args=(key,), daemon=True, name="llm_learn_history").start()
        return _use["count"]
