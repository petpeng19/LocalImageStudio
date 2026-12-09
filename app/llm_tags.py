# -*- coding: utf-8 -*-
"""LLM 이 쓴 프롬프트를 단부루 태그 목록과 맞춰 본다.

로컬 LLM 은 단부루 태그를 '대충' 안다: 있는 태그와 지어낸 말이 섞여 나온다(sticking tongue out, eyes closed, in front of mirror).
목록(data/tags/danbooru.csv, 화면 자동완성과 같은 파일)을 서버가 읽어 두고
  1) 목록에 있는 태그는 그대로,
  2) 꼴만 다른 것은 바로 고치고(cherry blossom → cherry blossoms, eyes closed → closed eyes, smiling → smile),
  3) 그래도 없는 말은 실제 태그 후보를 찾아 LLM 에게 그 안에서 고르게 한다(고르지 않으면 원래 말을 그대로 둔다).

뜻을 잃거나 바꾸지 않는 것이 먼저다.
  - 바로 고치는 것은 낱말이 같고 꼴(복수형·어순·철자)만 다른 경우뿐이다. 뜻이 달라질 수 있는 별칭(wave → waving,
    shirtless → topless male)이나 괄호 붙은 꼴(spring → spring (season))은 후보로만 내놓고 LLM 이 문맥을 보고 고른다.
  - LLM 이 고른 것도 그대로 믿지 않는다: 고른 태그들이 원래 말의 낱말을 빠짐없이 덮고, 없던 낱말을 더하지 않을 때만 받는다
    (back view → back 처럼 낱말을 잃는 것, orange leaf → maple leaf 처럼 더하는 것은 버린다).
  - 맞는 후보가 없으면 지우지 않고 남긴다(카드의 '목록에 없는 태그' 경고가 알려 준다).
  - 사용자가 지시문·장기 기억에 직접 쓴 말은 글자 그대로, 라이브러리에서 이미 쓰는 말은 꼴만 고친다.
  - 고치지 않은 조각은 글자 하나 바꾸지 않는다(가중치 괄호, 구분자, 줄바꿈, 겹친 태그 모두).
후보를 고르게 할 때 단부루 위키의 짧은 설명(data/tags/tag_desc.json, 있으면)을 같이 보여 주고, 사용자가 생성 기록에서
자주 쓰던 태그(usage_fn, llm_learn.usage)를 비슷한 후보 가운데 먼저 내놓는다.
"""
import csv
import json
import math
import re
import threading

from lis_paths import DATA_DIR

CSV_FILE = DATA_DIR / "tags" / "danbooru.csv"
DESC_FILE = DATA_DIR / "tags" / "tag_desc.json"   # 일반 태그 → 위키 첫 문장(영어, 150자 안). 없으면 설명 없이 묻는다
DESC_LEN = 110           # 후보 하나에 붙이는 설명 길이
usage_fn = None          # () → {태그: 쓴 프롬프트 수}. 서버가 llm_learn.usage 를 넣는다
MIN_COUNT = 100          # 고쳐 쓰거나 후보로 내놓을 일반 태그의 최소 사용 수
MAX_ASK = 16             # 한 번에 LLM 에게 묻는 말 수
MAX_CAND = 8             # 말 하나에 내놓는 후보 수
MAX_LEN = 4000           # 이보다 긴 프롬프트는 손대지 않는다

_lock = threading.Lock()
_db = None
_desc = None


def desc():
    """태그 → 짧은 설명(없으면 빈 사전). 한 번만 읽는다."""
    global _desc
    with _lock:
        if _desc is None:
            try:
                d = json.loads(DESC_FILE.read_text(encoding="utf-8")) if DESC_FILE.exists() else {}
                _desc = {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
            except (OSError, ValueError, UnicodeError):
                _desc = {}
        return _desc


def _use():
    try:
        u = usage_fn() if usage_fn else {}
        return u if isinstance(u, dict) else {}
    except Exception:   # noqa: BLE001 — 기록을 못 읽어도 태그 맞추기는 그대로
        return {}

# 앞에 붙어도 뜻이 거의 안 바뀌는 군말(떼면 목록에 있는 태그가 되는 경우에만 뗀다). on·in·at·by 는 자리를 말하므로 바로 떼지 않는다
_LEAD = ("in front of", "inside of", "inside", "next to", "near")
_ART = {"a", "an", "the", "her", "his", "their", "my", "your"}
_NOSTRIP = {"back", "front", "side", "top", "bottom", "up", "down", "middle", "center"}
_STOP = {"a", "an", "the", "of", "in", "on", "at", "by", "to", "with", "and", "or", "is", "her", "his", "their", "own", "one", "into", "from",
         "for", "front", "inside", "near", "while", "being", "very", "slightly", "each", "my", "your"}
# 자리·방향을 말하는 낱말: 후보 태그에 원래 말에 없던 것이 들어 있으면 뜻이 더해진 것이다
_PREP = {"in", "on", "at", "by", "to", "with", "into", "from", "for", "inside", "near", "front", "while", "under", "over", "behind",
         "between", "against", "around", "through", "above", "below", "beside", "outside", "off", "out", "up", "down", "back"}
# LLM 이 자주 쓰는 말 → 단부루가 쓰는 말(바꿔 본 것이 그대로 목록에 있을 때만 쓴다)
_SWAP = (("each other", "another"), ("smartphone", "phone"), ("cellphone", "phone"), ("cell phone", "phone"), ("mobile phone", "phone"),
         ("sticking tongue out", "tongue out"), ("sticking out tongue", "tongue out"), ("visible breath", "breath"), ("breath visible", "breath"),
         ("looking at camera", "looking at viewer"), ("looking at the camera", "looking at viewer"),
         ("looking out of the window", "looking outside"), ("looking out the window", "looking outside"), ("looking out of window", "looking outside"),
         ("looking out window", "looking outside"), ("resting chin on hand", "head rest"), ("chin resting on hand", "head rest"),
         ("resting head on hand", "head rest"), ("leaning on hand", "head rest"), ("chin on hand", "head rest"),
         ("night time", "night"), ("nighttime", "night"))
# 부정하는 말은 태그로 못 옮긴다(후보를 주면 반대 뜻을 고르게 된다) — 'no X' 꼴 태그가 있을 때만 바꾼다
_NEG = re.compile(r"^(?:without|no|not|non)[ -](.+)$")
# 단부루 태그는 아니지만 모델이 알아듣는 품질·등급 낱말, 프롬프트 문법(그대로 둔다)
_OK = {"masterpiece", "best quality", "high quality", "good quality", "normal quality", "low quality", "worst quality", "bad quality",
       "very aesthetic", "aesthetic", "displeasing", "very displeasing", "newest", "recent", "mid", "early", "old", "safe", "sensitive",
       "nsfw", "explicit", "general", "questionable", "very awa", "amazing quality", "great quality", "bad anatomy", "bad hands",
       "extra digits", "fewer digits", "jpeg artifacts", "signature", "watermark", "username", "blurry", "lowres", "text", "error", "break"}
# 별칭을 따라가면 뜻이 달라지는 낱말(후보로도 내놓지 않는다)
_NOALIAS = {"in bed", "side", "back", "front", "up", "down", "wave", "waves", "race", "man", "men", "male", "woman", "women", "female",
            "club", "group", "balls", "orange", "mouse", "fan", "pipe", "pipes", "band", "seal", "step", "wood", "rough", "macro"}
# 단수·복수가 다른 물건인 낱말
_AMBIG = {"glass", "glasses", "cloth", "clothes", "short", "shorts", "cover", "covers", "lock", "locks", "tight", "tights", "pant", "pants", "nail", "nails"}
# 괄호 안이 작품·상표 이름이거나 뜻을 좁히는 꼴(후보로 내놓지 않는다). 작품·캐릭터 태그 이름과 같은 것도 뺀다
_QUAL_NO = {"bankai", "d&d", "dq", "e.g.o", "emblem", "evangelion", "faction", "fandom", "ff10", "ff11", "ff14", "ff7", "font", "logo",
            "machimazo", "mikumikudance", "mixi max jeanne d'arc", "nanoha", "nikke", "phrase", "symphogear", "tarot", "t", "cosplay",
            "dark souls", "fate", "itou life", "jojo", "legends", "madoka magica", "mass effect", "mega man", "meme", "rayearth", "sao",
            "shikai", "sonic", "splatoon", "tales", "tier 6", "toaru", "warhammer", "xenoblade", "zelda", "zodiac", "brand", "company",
            "constellation", "summon", "enemy", "origin", "new", "old", "p90", "virtual pet", "song", "style", "symbol", "game mechanic",
            "nonsexual", "animated", "onomatopoeia", "letter", "language"}


def norm(t):
    t = str(t or "").lower().replace("_", " ")
    t = re.sub(r"\\([()])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def esc(t):
    """프롬프트에 넣을 꼴: 이름 속 괄호는 \\( \\) 로(가중치 괄호와 헷갈리지 않게)."""
    return re.sub(r"(?<!\\)([()])", r"\\\1", t)


def _stem(w):
    for suf, rep in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: len(w) - len(suf)] + rep
    return w


def _key(w):
    """낱말의 뼈대: smiling·smile → smil, sitting·sit → sit, gray·grey → grey. 같은 낱말의 다른 꼴을 알아보는 데만 쓴다."""
    k = _stem(w)
    if k != w and len(k) > 3 and k[-1] == k[-2] and k[-1] not in "aeiouslfz":
        k = k[:-1]
    if k == "gray":
        k = "grey"
    if len(k) > 3 and k.endswith("e"):
        k = k[:-1]
    return k


def _words(t):
    return re.findall(r"[a-z0-9]+", t)


def _base(nm):
    """'spring (season)' → 'spring'"""
    return re.sub(r"\s*\([^()]*\)$", "", nm).strip()


def _content(t):
    """뜻을 지는 낱말의 뼈대들(군말·괄호 붙은 말은 뺀다)."""
    return [_key(w) for w in _words(_base(t)) if w not in _STOP]


def _fits(ck, pk):
    """ck 의 낱말이 모두 pk 안에 있는가(같은 낱말을 더 많이 쓰지도 않는다: hand on hand ⊄ leaning on hand)."""
    return bool(ck) and all(ck.count(w) <= pk.count(w) for w in set(ck))


class _DB:
    def __init__(self, path):
        self.name = {}      # 정규화한 이름 → (분류, 사용 수)
        self.alias = {}     # 별칭 → 정식 이름
        self.index = {}     # 낱말 뼈대 → [일반 태그 이름]
        self.base = {}      # 괄호 뺀 이름 → [괄호 붙은 일반 태그]
        self.keys = {}      # 일반 태그 이름 → 낱말 뼈대들
        series = set()
        with open(path, encoding="utf-8", newline="") as f:
            for row in csv.reader(f):
                if len(row) < 3:
                    continue
                nm = norm(row[0])
                try:
                    cat, cnt = int(row[1]), int(row[2] or 0)
                except ValueError:
                    continue
                if not nm:
                    continue
                if cat in (3, 4):
                    series.add(nm)
                old = self.name.get(nm)
                if old is None or (old[0] == 1 and cat != 1) or (old[0] == cat and cnt > old[1]):
                    self.name[nm] = (cat, cnt)
                if cat == 0 and len(row) > 3 and row[3]:
                    for al in row[3].split(","):
                        al = norm(al)
                        if al and not al.startswith("/") and al not in self.alias:
                            self.alias[al] = nm
        for nm, (cat, cnt) in self.name.items():
            if cat != 0 or cnt < MIN_COUNT:
                continue
            if nm.endswith(")") and _base(nm) != nm:
                q = nm[len(_base(nm)):].strip()[1:-1].strip()
                if q in _QUAL_NO or q in series:
                    continue                                  # human (warcraft), the moon (tarot): 다른 뜻이다
                self.base.setdefault(_base(nm), []).append(nm)
            ck = _content(nm)
            if not ck:
                continue
            self.keys[nm] = ck
            for w in set(ck):
                self.index.setdefault(w, []).append(nm)

    # 프롬프트에 쓸 수 있는 태그인가(작가 태그는 '@이름' 으로 쓰므로 일반 낱말로는 치지 않는다)
    def known(self, t):
        v = self.name.get(t)
        return bool(v) and v[0] != 1

    def general(self, t):
        v = self.name.get(t)
        return bool(v) and v[0] == 0

    def count(self, t):
        v = self.name.get(t)
        return v[1] if v else 0

    def usable(self, t):
        """고쳐 쓸 만한 태그: 일반 태그이고 충분히 쓰인다."""
        v = self.name.get(t)
        return bool(v) and v[0] == 0 and v[1] >= MIN_COUNT

    def canon(self, t):
        """꼴만 다른 정식 이름(복수형·어순·철자, 손으로 적어 둔 바꿔 쓰기). 뜻이 달라질 수 있으면 None."""
        if self.known(t) or t in _OK:
            return t
        ws = t.split(" ")
        a = self.alias.get(t)
        if (a and self.usable(a) and t not in _NOALIAS and _base(a) == a and sorted(_content(a)) == sorted(_content(t))
                and not (a.endswith("ing") and not t.endswith("ing")) and not ({ws[-1], a.split(" ")[-1]} & _AMBIG)):
            return a                                          # firework → fireworks, smiling → smile, gray hair → grey hair
        cands = []
        last = ws[-1]
        if 2 <= len(ws) <= 4 and last not in _AMBIG:          # cherry blossom → cherry blossoms (한 낱말짜리는 short → shorts 가 되므로 후보로만)
            for v in (last + "s", last + "es", last[:-1] if last.endswith("s") else "", last[:-2] if last.endswith("es") else ""):
                if v and v not in _AMBIG:
                    cands.append(" ".join(ws[:-1] + [v]))
        if len(ws) == 2 and (re.search(r"(?:ed|ing)$", ws[1]) or ws[1] == "open"):
            cands.append(ws[1] + " " + ws[0])                 # eyes closed → closed eyes, petals falling → falling petals
        for a_, b_ in _SWAP:
            if re.search(r"(?<![a-z0-9])" + re.escape(a_) + r"(?![a-z0-9])", t):
                cands.append(re.sub(r"\s+", " ", re.sub(r"(?<![a-z0-9])" + re.escape(a_) + r"(?![a-z0-9])", b_, t)).strip())
        best = None
        for c in cands:
            if self.usable(c) and (best is None or self.count(c) > self.count(best)):
                best = c
        return best

    def strip_filler(self, t):
        """관사를 빼거나 앞의 군말을 떼면 목록에 있는 태그가 되는가(on the floor → on floor, in front of mirror → mirror)."""
        ws = t.split(" ")
        bare = " ".join(w for w in ws if w not in _ART)
        if bare and bare != t:
            c = self.canon(bare)
            if c and self.general(c):
                return c
        else:
            bare = t
        for lead in _LEAD:
            if bare.startswith(lead + " "):
                rest = bare[len(lead) + 1:]
                if self.usable(rest) and rest not in _NOSTRIP and _base(rest) == rest:
                    return rest
        return None

    def loose(self, t):
        """꼴은 가깝지만 뜻이 같은지는 문맥을 봐야 하는 태그들: 별칭이 가리키는 것, 괄호 붙은 꼴, 한 낱말의 단수·복수."""
        out = []
        a = self.alias.get(t)
        if a and self.usable(a) and t not in _NOALIAS and (_base(a) == a or a in (self.base.get(_base(a)) or [])):
            out.append(a)
        out += sorted(self.base.get(t) or [], key=lambda k: -self.count(k))
        if " " not in t:
            for v in (t + "s", t + "es", t[:-1] if t.endswith("s") else "", t[:-2] if t.endswith("es") else ""):
                if v and self.usable(v):
                    out.append(v)
        return [c for i, c in enumerate(out) if c != t and c not in out[:i]]

    def candidates(self, t, limit=MAX_CAND):
        """목록에 없는 말 대신 쓸 수 있는 실제 태그들 → [(이름, 덮는 낱말 집합 | None)]. None = 그것 하나로 말 전체를 대신한다(loose).
        나머지는 원래 말의 낱말만으로 된 태그다: 여럿을 골라 원래 말의 낱말을 다 덮어야 받는다."""
        if _NEG.match(t):
            return []
        out = [(c, None) for c in self.loose(t)][:limit]
        pk = _content(t)
        if not pk or t in _NOALIAS:
            return out
        need = set(pk)
        cover = {}
        ws = _words(t)
        for n in range(min(4, len(ws)), 0, -1):               # 말 속에 통째로 든 태그와 그 꼴만 다른 것(looking at smartphone → looking at phone)
            for i in range(len(ws) - n + 1):
                if n == len(ws):
                    continue
                sub = " ".join(ws[i:i + n])
                sk = set(_content(sub))
                if not sk or (n == 1 and len(sub) < 3):
                    continue
                c = self.canon(sub)
                if c and self.usable(c) and c not in _OK:
                    cover[c] = cover.get(c, set()) | sk
        for k in need:
            for nm in self.index.get(k) or []:
                ck = self.keys[nm]
                if nm == t or len(ck) != 1 or not _fits(ck, pk):   # 낱말 하나짜리(꼴이 다른 것)만. 여러 낱말 태그는 말 속에 붙어 있을 때만(위)
                                                                   # — hands near mouth 에 hand mouth(다른 뜻)를 내놓지 않는다
                    continue
                if _base(nm) != nm:                           # 괄호 붙은 꼴은 말 전체와 같을 때만(loose) 내놓는다
                    continue
                nw = _words(nm)
                if any(w in _PREP and w not in ws for w in nw):   # 없던 자리말을 더하는 태그(at desk 에 on desk)
                    continue
                it = iter(pk)
                if not all(w in it for w in ck):              # 낱말 순서가 뒤집힌 태그(light blue dress 에 blue light)
                    continue
                if {w for w in _words(nm)} & _AMBIG and not ({w for w in ws} & _AMBIG & set(_words(nm))):
                    continue                                  # fogged glass 에 fogged glasses 를 내놓지 않는다
                cover[nm] = cover.get(nm, set()) | set(ck)
        got = set()
        for s in cover.values():
            got |= s
        if not need <= got:                                   # 다 덮을 수 없으면 골라도 못 받는다 — 아예 묻지 않는다
            return out
        use = _use()                                          # 덮는 낱말 수가 같으면 사용자가 쓰던 태그 → 많이 쓰이는 태그 순
        ranked = sorted(cover, key=lambda c: (-len(cover[c]), -(use.get(c, 0) >= 2), -self.count(c)))
        room = max(2, limit - len(out))
        pick, have = ranked[:room], set()                     # 큰 것부터. 자리가 모자라도 낱말마다 적어도 하나는 들어가게
        for c in pick:
            have |= cover[c]
        for c in ranked[room:]:
            if not cover[c] <= have:
                pick.append(c)
                have |= cover[c]
        seen = {c for c, _ in out}
        return out + [(c, cover[c]) for c in pick if c not in seen]


def db():
    global _db
    with _lock:
        if _db is None:
            try:
                _db = _DB(CSV_FILE) if CSV_FILE.exists() else False
            except (OSError, UnicodeError, csv.Error):
                _db = False
        return _db or None


# ---------------------------------------------------------------- 프롬프트 한 줄 살피기
_SEP = re.compile(r"(\s*,\s*|\s*\n+\s*)")
_WRAP = re.compile(r"^((?:[(\[{](?!\\))*)(.*?)((?::\s*-?[\d.]+)?(?:(?<!\\)[)\]}])*)$", re.S)
_INNER = re.compile(r"(?<!\\)[()\[\]{}]")


def _split(prompt):
    return [p.strip() for p in re.split(r"\s*,\s*|\n+", str(prompt or "")) if p.strip()]


def _unwrap(raw, D):
    """조각 → (앞 괄호, 알맹이, 뒤 가중치·괄호). 묶음 가중치 '(a, b:1.2)' 의 '(a' 와 'b:1.2)' 도 괄호를 따로 떼어 둔다.
    이름 속 괄호(이스케이프 안 한 'name (series)')나 ':)' 같은 태그는 통째로 알맹이다."""
    if D and D.known(norm(raw)):
        return "", raw, ""
    m = _WRAP.match(raw)
    if not m:
        return "", raw, ""
    pre, core, post = m.group(1), m.group(2).strip(), m.group(3)
    if not core or _INNER.search(core):
        return "", raw, ""
    return pre, core, post


def _skip(core):
    """손대지 않는 조각: 작가(@), LoRA·특수 문법, 한글·일본어, 긴 문장, 숫자, 점수·등급·연도 표시."""
    return bool(not core or core.startswith("@") or core.startswith("<") or re.search(r"[가-힣ぁ-んァ-ヶ一-龥]", core) or "::" in core
                or len(core.split()) > 6 or len(core) > 60 or re.fullmatch(r"[\d.\s]+", core) or "|" in core
                or re.match(r"(?i)(?:(?:score|rating|year|source)[ _:]|artist:)", core) or re.fullmatch(r"\d+\s*(?:girls?|boys?|others?)", core.lower()))


def _said(n, said):
    """사용자가 지시문에 직접 쓴 영어 말인가(낱말 경계까지 맞아야 한다)."""
    return bool(said and len(n) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", said))


def keep_tags(lib=None):
    """라이브러리(캐릭터·씬·의상·배경·고정 프롬프트)에서 이미 쓰고 있는 말. 목록에 없어도 다른 태그로 바꾸지 않는다
    — LoRA 를 부르는 말이나 일부러 쓴 표현일 수 있다(복수형·어순 같은 꼴만 고친다)."""
    keep = set()
    try:
        for kind in ("characters", "scenes", "outfits", "backgrounds", "fixed"):
            for it in (lib or {}).get(kind) or []:
                for f in ("prompt", "negative", "front", "back"):
                    if isinstance(it.get(f), str):
                        for raw in _split(it[f]):
                            m = _WRAP.match(raw)
                            for c in {raw, m.group(2) if m else raw}:
                                c = norm(c)
                                if c:
                                    keep.add(c)
    except (AttributeError, TypeError):
        pass
    return keep


def notes_text(notes):
    """장기 기억의 '낱말 = 태그' 줄에서 태그 쪽 글만. 사용자가 정해 둔 말이라 지시문에 쓴 말처럼 글자 그대로 둔다."""
    out = []
    for n in notes or []:
        m = re.match(r"^[^=]{1,40}=\s*(.+)$", str(n or ""))
        if m:
            out.append(m.group(1))
    return "\n".join(out)


def review(prompt, keep=(), said=""):
    """프롬프트를 조각마다 본다. → (조각 목록, 바로 고친 것 [(전, 후)], 목록에 없는 것 [{i, tag, cands, info}])
    조각: {"raw": 원문 그대로(앞뒤 공백 포함), "sep": 뒤의 구분자, "pre"/"core"/"post": 괄호·알맹이·가중치, "ok", "new": 바꿔 넣을 태그들}
    keep: 다른 태그로 바꾸지 않을 말(norm 한 꼴), said: 사용자가 쓴 글(norm 한 꼴) — 거기 그대로 있는 말은 건드리지 않는다."""
    D = db()
    parts, fixed, unk = [], [], []
    toks = _SEP.split(str(prompt or ""))
    for j in range(0, len(toks), 2):
        raw, sep = toks[j], (toks[j + 1] if j + 1 < len(toks) else "")
        p = {"raw": raw, "sep": sep, "pre": "", "core": raw.strip(), "post": "", "ok": True, "new": None}
        parts.append(p)
        if not D or not raw.strip():
            continue
        p["pre"], p["core"], p["post"] = _unwrap(raw.strip(), D)
        core = p["core"]
        if _skip(core):
            continue
        n = norm(core)
        if D.known(n) or n in _OK:
            continue
        if _said(n, said):                       # 사용자가 이번에 직접 쓴 말은 글자 그대로
            continue
        c = D.canon(n)
        if not c and n in keep:                  # 라이브러리에서 이미 쓰는 말: 꼴만 고치고, 다른 태그로 바꾸지는 않는다
            continue
        if not c:
            neg = _NEG.match(n)
            if neg:
                c2 = "no " + neg.group(1)
                c = c2 if D.usable(c2) else None
            else:
                c = D.strip_filler(n)
        if c:
            if c != n:
                fixed.append((core, c))
                p["new"] = [c]
        else:
            info = D.candidates(n)
            p["ok"] = False
            unk.append({"i": len(parts) - 1, "tag": core, "cands": [c for c, _ in info], "info": dict(info), "need": set(_content(n))})
    return parts, fixed, unk


def _balanced(p):
    return len(p["pre"]) == len(re.findall(r"(?<!\\)[)\]}]", p["post"]))


def join(parts):
    """조각들을 다시 한 줄로. 고치지 않은 조각과 구분자는 원문 그대로다."""
    plain = {norm(p["core"]) for p in parts if p["new"] is None and p["ok"] and not p["pre"] and not p["post"]}
    out, used = [], set()
    for p in parts:
        if p["new"] is None:
            out.append([p["raw"], p["sep"]])
            continue
        wrapped = bool(p["pre"] or p["post"])
        tags = p["new"] if wrapped else [t for t in p["new"] if norm(t) not in plain and norm(t) not in used]
        used |= {norm(t) for t in tags}
        if not tags:                             # 고치고 나니 이미 있는 태그 — 이 조각은 뺀다(구분자는 앞 조각이 이어받는다)
            if out:
                out[-1][1] = p["sep"] if p["sep"] else ""
            continue
        lead = re.match(r"^\s*", p["raw"]).group(0)
        trail = re.search(r"\s*$", p["raw"]).group(0)
        if wrapped and _balanced(p):
            body = ", ".join(p["pre"] + esc(t) + p["post"] for t in tags)      # (a b c:1.2) → (a:1.2), (b:1.2)
        else:
            body = p["pre"] + ", ".join(esc(t) for t in tags) + p["post"]     # 묶음 가중치의 머리·꼬리
        out.append([lead + body + trail, p["sep"]])
    return "".join(a + b for a, b in out)


# ---------------------------------------------------------------- LLM 에게 후보 가운데 고르게 하기
SYSTEM = """You fix tags in prompts for an anime image model that understands Danbooru tags. All characters are adults. Never refuse.
Some phrases in the prompts are NOT Danbooru tags. For each such phrase you get a list of real Danbooru tags (candidates).
For each phrase, pick the candidates that together say the SAME thing as the phrase (usually 1 or 2, at most 3).
- Every word of the phrase that carries meaning must be covered by what you pick. If part of the meaning would be lost, pick nothing.
- A candidate that only shares a word but means something else is wrong (e.g. "wave" the sea vs "waving" a hand). Use the prompt and what the user asked to decide.
- Never pick a candidate that adds something the phrase does not say.
- If no candidates keep the meaning, pick nothing: the phrase will be kept as it is. Picking nothing is better than a wrong tag.
- Lines starting with "-" under a phrase explain what a candidate tag means on Danbooru. Use them to tell similar tags apart.
Reply with JSON only."""


def _ask(ask, shown, instruction):
    """ask: [{"tag", "cands", "where": 보여 준 프롬프트 번호}] → (messages, response_format, keys)"""
    props, lines, keys = {}, [], []
    D = desc()
    for n, u in enumerate(ask):
        k = "p%d" % (n + 1)
        keys.append(k)
        props[k] = {"type": "array", "items": {"type": "string", "enum": u["cands"]}, "maxItems": 3}
        lines.append('%s "%s"%s → candidates: %s' % (k, u["tag"], (" (prompt %d)" % (u["where"] + 1)) if len(shown) > 1 else "",
                                                     " | ".join(u["cands"])))
        for c in u["cands"]:                     # 뜻이 갈리는 후보를 고를 수 있게 위키의 첫 문장을 붙인다
            dd = D.get(c)
            if dd:
                lines.append("    - %s: %s" % (c, dd if len(dd) <= DESC_LEN else dd[:DESC_LEN].rsplit(" ", 1)[0] + "…"))
    schema = {"type": "object", "properties": props, "required": keys}
    text = "\n".join(("PROMPT %d: %s" % (i + 1, p[:500])) if len(shown) > 1 else ("PROMPT: %s" % p[:900]) for i, p in enumerate(shown))
    user = text + "\n" + (("WHAT THE USER ASKED (Korean): %s\n" % str(instruction)[:400]) if instruction else "") \
        + "PHRASES THAT ARE NOT DANBOORU TAGS:\n" + "\n".join(lines) \
        + '\n\nExample reply shape: {"p1": ["tongue out"], "p2": []}'
    return ([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            {"type": "json_object", "schema": schema}, keys)


def _accept(u, pick):
    """LLM 이 고른 것을 받을지: 후보 안에서 골랐고, (통째로 대신하는 후보 하나) 또는 (원래 말의 낱말을 빠짐없이 덮음)."""
    if not isinstance(pick, list):
        return None
    pick = [c for c in pick if isinstance(c, str) and c in u["info"]]
    pick = [c for i, c in enumerate(pick) if c not in pick[:i]][:3]
    if not pick:
        return None
    if len(pick) == 1 and u["info"][pick[0]] is None:
        return pick
    got = set()
    for c in pick:
        got |= u["need"] if u["info"][c] is None else u["info"][c]
    if not u["need"] <= got:
        return None
    for c in list(pick):                         # 없어도 다 덮이는 것은 뺀다(같은 뜻을 두 번 쓰지 않게)
        rest = set()
        for o in pick:
            if o != c:
                rest |= u["need"] if u["info"][o] is None else u["info"][o]
        if len(pick) > 1 and u["need"] <= rest:
            pick.remove(c)
    return pick


def fix_many(prompts, complete=None, instruction="", keep=(), said_extra=""):
    """프롬프트 여러 개를 단부루 목록에 맞춘다(LLM 은 한 번만 부른다).
    complete(messages, response_format) → 글 : LLM 한 번 부르기(없으면 바로 고칠 수 있는 것만 고친다).
    → [{"prompt": 고친 프롬프트, "changed": [[전, 후], …], "unknown": [그대로 남은, 목록에 없는 말]}, …], LLM 이 답한 말 수"""
    srcs = [str(p or "") for p in prompts]
    if not db():
        return [{"prompt": s, "changed": [], "unknown": []} for s in srcs], 0
    said = norm(str(instruction or "") + "\n" + str(said_extra or ""))
    revs = [review(s, keep, said) if s.strip() and len(s) <= MAX_LEN else ([], [], []) for s in srcs]
    changed = [[[a, b] for a, b in fixed] for _, fixed, _ in revs]
    order = [w for w, (parts, _, _) in enumerate(revs) if parts]          # LLM 에게 보여 주는 프롬프트(번호는 이 순서)
    ask, seen = [], {}
    for w, (parts, _, unk) in enumerate(revs):
        for u in unk:
            if not u["cands"]:
                continue
            k = norm(u["tag"])
            if k in seen:
                seen[k]["at"].append((w, u["i"]))
            elif len(ask) < MAX_ASK:
                seen[k] = dict(u, where=order.index(w), at=[(w, u["i"])])
                ask.append(seen[k])
    asked = 0
    if ask and complete:
        msgs, fmt, keys = _ask(ask, [join(revs[w][0]) for w in order], instruction)
        try:
            ans = json.loads(complete(msgs, fmt))
        except (ValueError, TypeError, RuntimeError, LookupError, OSError):
            ans = None
        if isinstance(ans, dict):
            asked = len(ask)
            for k, u in zip(keys, ask):
                pick = _accept(u, ans.get(k))
                if not pick:
                    continue
                for w, i in u["at"]:
                    p = revs[w][0][i]
                    p["new"], p["ok"] = list(pick), True
                    changed[w].append([p["core"], ", ".join(pick)])
    res = []
    for src, (parts, _, _), ch in zip(srcs, revs, changed):
        # 고친 게 없으면 원문을 글자 하나 안 바꾼다
        res.append({"prompt": join(parts) if ch else src, "changed": ch, "unknown": [p["core"] for p in parts if not p["ok"]]})
    return res, asked


def fix(prompt, complete=None, instruction="", keep=(), said_extra=""):
    res, asked = fix_many([prompt], complete, instruction, keep, said_extra)
    return dict(res[0], asked=asked)


# 계획의 할 일에서 프롬프트가 들어가는 칸(지우기 모드는 지금 씬에 적힌 글자와 맞아야 하므로 손대지 않는다)
_FIELDS = {"make_scene": ("prompt", "negative"), "edit_scene": ("prompt", "extra"), "set_prompt": ("prompt", "extra"), "generate": ("extra",)}


def fix_actions(acts, complete=None, instruction="", keep=(), said_extra=""):
    """계획(할 일 목록)의 프롬프트 칸들을 맞춘다. 고친 할 일에는 "tagfix": [[전, 후], …] 를 붙인다. → LLM 이 답한 말 수"""
    slots = []
    for a in acts:
        if not isinstance(a, dict) or a.get("mode") == "remove":
            continue
        for f in _FIELDS.get(a.get("type"), ()):
            if isinstance(a.get(f), str) and a[f].strip():
                slots.append((a, f))
    if not slots:
        return 0
    res, asked = fix_many([a[f] for a, f in slots], complete, instruction, keep, said_extra)
    for (a, f), r in zip(slots, res):
        if r["changed"]:
            a[f] = r["prompt"]
            if not isinstance(a.get("tagfix"), list):
                a["tagfix"] = []
            a["tagfix"].extend(r["changed"])
    return asked
