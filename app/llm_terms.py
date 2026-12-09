# -*- coding: utf-8 -*-
"""한국어 낱말 → 단부루 태그 풀이.

작은 로컬 LLM 은 한국어 은어·외래어(예: '림잡')를 몰라서 엉뚱한 장면을 지어내곤 한다.
지시문에 들어 있는 낱말만 골라 "이 말은 이 태그"라고 LLM 에게 알려 준다(전부 넣으면 글이 길어져 더 헷갈린다).
모든 캐릭터는 성인이다. 사용자가 장기 기억에 '낱말 = 태그' 꼴로 적어 둔 것도 같이 쓴다.

풀이는 두 곳에서 온다: 아래 TERMS(손으로 고른 것, 다른 낱말 속에 있어도 맞음 — 예외는 _START·_EXCEPT)와
tag_ko.tsv(큰 풀이 수천 개). tsv 의 낱말은 뒤에 조사·띄어쓰기·문장부호·끝이 올 때만 맞는다('모자' 는 '모자라' 에서 안 맞음).
셋째 칸이 '~' 인 것(동사·형용사 어간)은 뒤에 무엇이 와도 맞는다. 같은 낱말이면 TERMS·장기 기억이 이긴다.
"""
import re
from pathlib import Path

KO_FILE = Path(__file__).resolve().parent / "tag_ko.tsv"
MAX_HITS = 30

TERMS = {
    # 구도·시점
    "상반신": "upper body", "전신": "full body", "클로즈업": "close-up", "얼굴만": "portrait, close-up",
    "뒷모습": "from behind", "뒤에서": "from behind", "옆모습": "from side, profile", "옆에서 본": "from side", "옆에서 찍": "from side",
    "위에서 본": "from above", "위에서 찍": "from above", "위에서 내려다": "from above", "하이앵글": "from above", "아래에서 본": "from below", "아래에서 찍": "from below", "아래에서 올려다": "from below", "밑에서 올려다": "from below", "로우앵글": "from below",
    "1인칭": "pov", "시점샷": "pov", "셀카": "selfie", "거울": "mirror, reflection", "더치앵글": "dutch angle",
    # 표정·몸짓
    "윙크": "one eye closed", "메롱": "tongue out", "하품": "yawning", "기지개": "stretching", "우는": "crying, tears",
    "웃는": "smile", "화난": "angry", "부끄러": "blush, embarrassed", "삐진": "pout", "졸린": "sleepy, half-closed eyes",
    "브이": "v", "하트 손": "heart hands", "손하트": "heart hands", "팔짱": "crossed arms", "다리 꼬": "crossed legs",
    "무릎 꿇": "kneeling", "쪼그려": "squatting", "엎드려": "lying, on stomach", "엎드린": "lying, on stomach",
    "누워": "lying, on back", "누운": "lying, on back", "네 발": "all fours", "네발": "all fours", "앉아": "sitting",
    "서 있": "standing", "달리는": "running", "달리기": "running", "달려": "running", "점프": "jumping", "잠자는": "sleeping", "자는": "sleeping",
    # 둘이서
    "공주님 안기": "princess carry", "무릎베개": "lap pillow", "손 잡고": "holding hands", "손을 잡": "holding hands", "손 잡은": "holding hands", "포옹": "hug", "껴안": "hug",
    "백허그": "hug from behind", "키스": "kiss", "어부바": "piggyback", "카베동": "kabedon", "벽치기": "kabedon",
    "머리 쓰다듬": "headpat",
    # 옷·차림
    "치마 들": "skirt lift", "치마 올": "skirt lift", "옷 들": "clothes lift", "셔츠 들": "shirt lift",
    "젖은": "wet, wet clothes", "시스루": "see-through clothes", "비치는 옷": "see-through clothes", "속이 비치": "see-through clothes", "수영복": "swimsuit", "비키니": "bikini",
    "속옷": "underwear", "란제리": "lingerie", "알몸 앞치마": "naked apron", "앞치마": "apron", "알몸": "completely nude",
    "전라": "completely nude", "누드": "nude", "토플리스": "topless", "노팬티": "no panties", "노브라": "no bra",
    "팬티스타킹": "pantyhose", "니삭스": "thighhighs", "사이하이": "thighhighs", "가터벨트": "garter belt",
    "메이드": "maid", "바니걸": "playboy bunny", "간호사": "nurse", "고양이귀": "cat ears", "맨발": "barefoot",
    # 장소
    "침대": "bed, on bed", "목욕": "bathing, bathtub", "샤워": "showering", "온천": "onsen", "해변": "beach", "바닷가": "beach",
    "교실": "classroom", "사무실": "office", "부엌": "kitchen", "골목": "alley", "옥상": "rooftop",
    # 몸
    "겨드랑이": "armpits", "발바닥": "soles", "엉덩이": "ass", "허벅지": "thighs", "배꼽": "navel", "가슴골": "cleavage",
    "다리 벌": "spread legs", "M자": "m legs",
    # 성인 장면
    "아헤가오": "ahegao", "펠라": "fellatio", "사까시": "fellatio", "오랄": "oral", "딥스롯": "deepthroat",
    "파이즈리": "paizuri", "대딸": "handjob", "핸드잡": "handjob", "풋잡": "footjob", "림잡": "anilingus",
    "쿤닐링구스": "cunnilingus", "보빨": "cunnilingus", "식스나인": "69", "역기승위": "reverse cowgirl position",
    "리버스 카우걸": "reverse cowgirl position", "기승위": "cowgirl position", "카우걸": "cowgirl position",
    "정상위": "missionary", "미셔너리": "missionary", "후배위": "doggystyle", "뒤치기": "doggystyle", "도기 스타일": "doggystyle",
    "들박": "suspended congress", "서서 하는": "standing sex", "메이팅 프레스": "mating press", "교배 프레스": "mating press",
    "자위": "masturbation", "핑거링": "fingering", "애널": "anal", "가위치기": "tribadism", "시저링": "tribadism",
    "질내사정": "cum in pussy", "질싸": "cum in pussy", "얼싸": "facial", "입싸": "cum in mouth", "딜도": "dildo",
    "바이브": "vibrator", "본디지": "bondage", "구속": "bondage, restrained", "묶인": "bound", "눈가리개": "blindfold",
    "목줄": "leash, collar", "촉수": "tentacles", "모유": "lactation", "착의": "clothed sex", "핥": "licking",
    "유두": "nipples", "젖꼭지": "nipples",
}

# 낱말 첫머리에서만 맞는 것 — 다른 낱말 속에 들어 있으면 뜻이 다르다(싸'우는', 여'자는', 교실에'서 있'었던, 비'웃는')
_START = {"우는", "자는", "웃는", "서 있", "브이"}
# 이 모양 안에 들어 있으면 그 낱말이 아니다(점프수트, 전신거울, 브이넥, 목욕가운, 자위대, 핸드메이드, 다리 꼬리)
_EXCEPT = {
    "점프": r"점프\s*(?:수트|슈트)", "전신": r"전신\s*거울", "브이": r"브이\s*(?:넥|로그|알)", "목욕": r"목욕\s*(?:가운|타월|수건)",
    "자위": r"자위대", "메이드": r"핸드\s*메이드|메이드\s*인", "다리 꼬": r"다리\s*꼬리", "구속": r"불구속|구속\s*영장",
    "달려": r"달려\s*있|매달려", "골목": r"골목\s*대장", "키스": r"키스\s*마크",
}

# 장기 기억의 '낱말 = 태그' 줄. '=' 나 화살표로 적은 것만 읽는다('아리는 best girl', '스텝: 28' 같은 메모는 풀이가 아니다)
_NOTE = re.compile(r"^\s*['\"“‘]?([^=→\n'\"”’]{1,24}?)['\"”’]?\s*(?:=|→|->)\s*([A-Za-z0-9(][A-Za-z0-9 ,_()\\:.\-]{1,120})\s*$")


def from_notes(notes):
    """장기 기억 줄에서 '낱말 = 영어 태그' 꼴만 골라 사전으로."""
    out = {}
    for n in notes or []:
        m = _NOTE.match(str(n or ""))
        if m and re.search(r"[가-힣]", m.group(1)):
            out[m.group(1).strip()] = m.group(2).strip()
    return out


# 낱말 뒤에 붙어도 되는 말. 한 글자 조사는 그 뒤가 끝·한글 아닌 글자일 때만('모자이크' 의 모자+이, '카페인' 의 카페+인은 아니다)
_AFTER1 = set("을를이가은는의에도만와과로랑나들요")
# 그 뒤에 무엇이 와도 되는 말: 여러 글자 조사, 'X하는·X해' 처럼 명사 뒤에 붙는 '하다', '입은·신고' 처럼 붙여 쓰는 옷 동사
_AFTER = ("에서", "으로", "처럼", "까지", "부터", "하고", "이랑", "이나", "같은", "같이", "에게", "한테", "이에요", "이야", "입니다", "보다", "만큼",
          "들이", "들을", "들은", "들과", "들도", "들의", "들에",
          "하는", "하며", "하면", "하던", "하기", "하다", "하여", "하자", "하게", "한 ", "해서", "해 ", "해주", "했", "할 ", "합",
          "입은", "입고", "입혀", "신은", "신고", "쓴 ", "쓰고", "낀 ", "끼고", "든 ", "들고", "찬 ", "차고", "두른", "두르고", "걸친", "걸치고")
def _load_ko():
    """tag_ko.tsv → {낱말: (태그, 어간인가)}. 파일이 없거나 깨졌으면 빈 사전(TERMS 만 쓴다)."""
    out = {}
    try:
        lines = KO_FILE.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return out
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        c = line.split("\t")
        if len(c) < 2:
            continue
        k, v = re.sub(r"\s+", " ", c[0]).strip(), c[1].strip()
        if len(k.replace(" ", "")) >= 1 and v and k not in out:   # 한 글자(빵·책·칼)는 따로 쓴 낱말일 때만 맞는다(아래 find)
            out[k] = (v, len(c) > 2 and c[2].strip() == "~")
    return out


KO = _load_ko()
# 몇 명인지·성별을 모르는 말(1girl·1boy 로 풀면 인원이 틀린다), 앱 기능 이름과 겹치는 말
_NOKO = {"여자", "남자", "여성", "남성", "사람", "인물", "소녀", "소년", "미소녀", "미소년", "여캐", "남캐", "여자애", "남자애",
         "모자이크", "검열", "무검열", "학습", "카드", "엔진", "모델", "그룹", "버전", "테스트", "수정", "한국어", "한글"}
for _k in _NOKO:
    KO.pop(_k, None)


def lib_names(lib):
    """라이브러리의 캐릭터·캐릭터 폴더 이름 — 이 이름(통째로)은 큰 풀이로 풀지 않는다('윤하늘' 의 하늘, '토리').
    뒤의 '(옷X)'·' 옷X' 같은 꼬리는 떼고, 이름 속 낱말 조각은 3글자 이상이면서 풀이에 없는 것만 더한다."""
    out = set()
    try:
        for kind in ("characters", "char_folders"):
            for it in (lib or {}).get(kind) or []:
                nm = re.sub(r"\s*[(\[].*$|\s+옷\s*X$", "", str(it.get("name") or "")).strip()
                if len(nm.replace(" ", "")) >= 2:
                    out.add(nm)
                    out.update(w for w in re.split(r"[\s·,/]+", nm)
                               if len(w) >= 3 and re.fullmatch(r"[가-힣]+", w) and w not in KO and w not in TERMS)
    except (AttributeError, TypeError):
        pass
    return out


def _noun_end(t, end):
    """낱말 뒤가 끝·한글 아닌 글자·조사·'하다'·옷 동사인가."""
    if end >= len(t) or not re.match(r"[가-힣]", t[end]):
        return True
    if t.startswith(_AFTER, end):
        return True
    return t[end] in _AFTER1 and (end + 1 >= len(t) or not re.match(r"[가-힣]", t[end + 1]))


def _word_start(t, i):
    return i <= 0 or not re.match(r"[가-힣]", t[i - 1])


# 어간 뒤에 오면 그 일을 하지 말라는 뜻('걱정하지 말고', '기다리지 마')
_NOT_AFTER = re.compile(r"\s*(?:하)?(?:지\s*(?:말|마|않|못)|기\s*싫)")


def find(text, extra=None, skip=()):
    """글에 들어 있는 낱말만 [(낱말, 태그)] 로. 긴 낱말이 먼저 맞고, 그 안의 짧은 낱말은 다시 세지 않는다.
    skip: 이 이름들(라이브러리 캐릭터 이름 등)은 큰 풀이로 풀지 않는다(이름이 낱말로 따로 쓰였을 때).
    MAX_HITS 를 넘으면 손으로 고른 풀이·장기 기억을 먼저 남긴다."""
    t = re.sub(r"\s+", " ", str(text or ""))
    masked = []
    for nm in sorted({str(x).strip() for x in skip or () if len(str(x).strip()) >= 2}, key=len, reverse=True):
        for e in re.finditer(re.escape(nm), t):
            if _word_start(t, e.start()) and _noun_end(t, e.end()):
                masked.append((e.start(), e.end()))
    flat = t.replace(" ", "").lower()
    extra = extra or {}
    table = {k: (v, s, "ko") for k, (v, s) in KO.items()}       # 큰 풀이(뒤 경계를 본다)
    table.update({k: (v, False, "terms") for k, v in TERMS.items()})
    table.update({k: (v, False, "note") for k, v in extra.items()})
    hits, used = [], []
    for k in sorted(table, key=lambda x: len(x.replace(" ", "")), reverse=True):
        key = k.strip()
        n = len(key.replace(" ", ""))
        tags, stem, src = table[k]
        if n < (1 if src == "ko" else 2) or key.replace(" ", "").lower() not in flat:
            continue
        pat = re.escape(key).replace(r"\ ", r"\s*")
        ex = [(e.start(), e.end()) for e in re.finditer(_EXCEPT[key], t, re.I)] if key in _EXCEPT and src == "terms" else []
        for m in re.finditer(pat, t, re.I):
            if any(m.start() < e and s < m.end() for s, e in used):
                continue
            if key in _START and src == "terms" and m.start() > 0 and re.match(r"[0-9A-Za-z가-힣]", t[m.start() - 1]):
                continue
            if any(m.start() < e and s < m.end() for s, e in ex):
                continue
            if src == "ko":
                if not stem and not _noun_end(t, m.end()):
                    continue
                if (n <= 2 or (stem and n <= 3 and " " not in key)) and not _word_start(t, m.start()):
                    continue                              # 짧은 낱말·어간은 낱말 첫머리에서만(모자라면 의 라면, 되돌아보 의 돌아보)
                if stem and _NOT_AFTER.match(t, m.end()):
                    continue                              # '걱정하지 말고'
                if any(m.start() < e and s < m.end() for s, e in masked):
                    continue
            used.append((m.start(), m.end()))
            hits.append((m.start(), key, tags, 0 if src != "ko" else 1))
            break
    if len(hits) > MAX_HITS:                              # 넘치면 손으로 고른 풀이·장기 기억 먼저, 그다음 앞쪽 낱말
        hits = sorted(hits, key=lambda h: (h[3], h[0]))[:MAX_HITS]
    hits.sort()
    return [(k, v) for _, k, v, _ in hits]


def tags_of(hits):
    """[(낱말, 태그)] → 태그 낱개 목록."""
    return [x.strip() for _, v in hits for x in str(v).split(",") if x.strip()]


def lines(text, extra=None, skip=()):
    return [f"{k} = {v}" for k, v in find(text, extra, skip)]
