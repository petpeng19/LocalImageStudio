# -*- coding: utf-8 -*-
"""자동 검열 — 그림에서 가릴 자리(성기·유두)를 찾아 가린 사본을 만든다.

- 찾기: 애니 그림용 검출 모델(YOLOv8 ONNX, Hugging Face deepghs/anime_censor_detection, MIT)을 onnxruntime 으로
  CPU 에서만 돌린다. GPU 를 쓰지 않으므로 생성 중에도 생성 속도·VRAM 에 영향을 주지 않는다.
  찾는 부위는 세 가지뿐이다: nipple_f(유두) · penis(남성 성기) · pussy(여성 성기). 항문 등 다른 부위는 못 찾는다.
- 가리기: 찾은 상자를 조금 넓혀 흰색·검정·모자이크·블러로 덮는다.
- 저장: 손으로 칠하는 '흰색 검열'과 같다. 원본은 건드리지 않고 '<원본 이름>_검열.png' 사본을 만들어 갤러리에 올린다.
  고른 부위가 하나도 안 잡힌 그림은 사본을 만들지 않고 '검출 없음'으로 돌려준다(사람이 확인해야 한다).
- 모델 파일(models/censor_detect)은 ☰ → 이미지 모델 받기·지우기 의 받기 코드로 받는다(revision 고정·sha256 확인).
- 이미지는 이 PC 안에서만 처리한다(외부로 보내지 않음).
"""
import json
import math
import re
import threading
import time
import traceback
import unicodedata
import uuid

from lis_paths import MODELS_DIR, OUTPUT_DIR

MODEL_DIR = MODELS_DIR / "censor_detect"
MODEL_NAME = "anime_censor_detect_v1.0_s.onnx"
FAMILY = "censor"                       # setup/models_manifest.json 의 model 이름
LABELS = ("nipple_f", "penis", "pussy")  # 모델의 출력 순서
PART_KO = {"pussy": "여성 성기", "penis": "남성 성기", "nipple_f": "유두"}
DEFAULT_PARTS = ("pussy", "penis")       # 유두는 기본으로 빼 둔다(창에서 켤 수 있음)
METHODS = ("white", "black", "mosaic", "blur")
METHOD_KO = {"white": "흰색", "black": "검정", "mosaic": "모자이크", "blur": "블러"}
SHAPES = ("rect", "ellipse")
CONF = 0.238            # 모델과 같이 배포된 문턱값(threshold.json)
CONF_MIN, CONF_MAX = 0.05, 0.9
PAD = 0.15              # 상자를 사방으로 이만큼(상자 크기 대비) 넓혀 덮는다
PAD_MAX = 0.6
IOU = 0.7
SIZES = (640, 1024)     # 두 크기로 찾아 합친다: 작게 나온 부위는 큰 쪽에서, 화면을 채운 부위는 작은 쪽에서 잡힌다
STRIDE = 32
THREADS = 2             # 생성 중인 엔진의 CPU 를 뺏지 않게 적게 쓴다
MAX_BATCH = 5000        # 요청 한 번에 받는 장수(화면이 이만큼씩 나눠 보낸다 — 한 번에 돌릴 수 있는 장수의 한도는 아니다)
LIST_CAP = 50000        # '확인 필요'·'검출 없음' 목록에 적어 두는 장수
SQRT2 = math.sqrt(2.0)
# 프롬프트에 이 낱말이 있으면 그 부위가 그림에 나왔을 가능성이 높다. 검출 모델이 놓친 장을 '확인 필요'로 걸러 내는 데 쓴다
# (검출 모델은 남성 성기를 특히 자주 놓친다 — 2026-12-09 시험에서 프롬프트에 penis 가 있는 120장 중 63%만 잡음).
# 일부러 넓게 잡는다: 잘못 걸리면 '확인 필요'가 한 장 늘 뿐이지만, 못 걸리면 덜 가린 사본이 '가린 것'처럼 저장된다.
# 낱말은 밑줄을 공백으로 바꾼 소문자 글에서 찾고, 뒤에 s·es 가 붙은 꼴도 같이 본다(large_penis, penises, pussy_juice).
IMPLY = {
    "penis": ("penis", "cock", "dick", "erection", "testicles", "genitals", "futanari", "futa", "fellatio", "blowjob", "oral",
              "deepthroat", "irrumatio", "handjob", "paizuri", "titjob", "footjob", "thigh sex", "buttjob", "grinding", "sex",
              "vaginal", "anal", "penetration", "ejaculation", "cumshot", "precum", "missionary", "doggystyle",
              "cowgirl position", "mating press", "girl on top", "boy on top", "음경", "남근", "성기"),
    "pussy": ("pussy", "pussies", "vagina", "vaginal", "vulva", "clitoris", "clit", "genitals", "cunnilingus", "fingering",
              "female masturbation", "penetration", "insertion", "creampie", "cumdrip", "bottomless", "음부", "성기"),
    "nipple_f": ("nipple", "areola", "areolae", "topless", "nude", "naked", "breasts out", "bare breasts", "유두", "젖꼭지"),
}
# 낱말 둘이 같이 있을 때만 그 부위로 본다: 알몸 + 다리 벌림 → 여성 성기
_COMBO = {"pussy": (("nude", "naked"), ("spread legs", "legs apart", "m legs"))}


# 낱말 목록으로 못 적는 꼴(정규식 조각). 'sex' 는 여성 성기를 뜻하지만 breast sex(파이즈리)·thigh sex·oral sex·anal sex·
# armpit sex·foot sex 처럼 다른 부위를 쓰는 것과 sex toy 는 뺀다(실제 프롬프트에 breast sex 가 많다)
_EXTRA = {"pussy": r"(?<!breast )(?<!thigh )(?<!oral )(?<!anal )(?<!armpit )(?<!foot )sex(?! toy)"}


def _rx(words, extra=None):
    alt = [re.escape(w) for w in words] + ([extra] if extra else [])
    return re.compile(r"(?<![a-z])(?:" + "|".join(alt) + r")(?:e?s)?(?![a-z])")


_IMPLY_RX = {k: _rx(v, _EXTRA.get(k)) for k, v in IMPLY.items()}
_COMBO_RX = {k: tuple(_rx(g) for g in groups) for k, groups in _COMBO.items()}
# 노출 장면일 수 있는 프롬프트인지. 이런 낱말이 하나도 없는 프롬프트에서 낮은 점수로 잡힌 것은 잘못 잡은 것일 가능성이 높다
# (2026-12-09 시험: 깨끗한 프롬프트 120장 중 7장에서 성기가 잘못 잡혔고, 그중 5장이 점수 0.5 미만).
_NSFW_RX = _rx(("nude", "naked", "nudity", "bottomless", "topless", "no panties", "no bra", "nsfw", "explicit", "uncensored",
                "pubic hair", "cameltoe", "undressing", "see-through", "wardrobe malfunction", "areola slip", "nipple slip",
                "cum", "spread legs", "presenting", "breasts out", "clothes lift", "shirt lift", "skirt lift", "clothes pull",
                "panties aside", "panty pull"))
UNSURE = 0.5


def _norm(prompt):
    """낱말 찾기용: 전각 글자를 펴고 소문자로, 밑줄·줄바꿈·겹친 공백은 공백 하나로."""
    t = unicodedata.normalize("NFKC", str(prompt or "")).lower()
    t = re.sub("[​-‏⁠﻿­]", "", t)      # 보이지 않는 글자(낱말 가운데 끼면 못 읽는다)
    return re.sub(r"[_\s]+", " ", t)


def implied(prompt, parts):
    """프롬프트(네거티브 제외)가 가리키는 부위 가운데 parts 에 든 것."""
    t = _norm(prompt)
    return [p for p in parts if _IMPLY_RX[p].search(t) or (p in _COMBO_RX and all(rx.search(t) for rx in _COMBO_RX[p]))]


def exposed(prompt):
    """노출 장면일 수 있는 프롬프트인지(부위 낱말이나 노출 낱말이 하나라도 있음)."""
    t = _norm(prompt)
    return bool(_NSFW_RX.search(t) or any(rx.search(t) for rx in _IMPLY_RX.values()))


def unsure_labels(prompt, found):
    """노출을 뜻하는 낱말이 전혀 없는 프롬프트인데 낮은 점수로 잡힌 부위들(잘못 잡았을 가능성이 높음)."""
    if exposed(prompt):
        return []
    return sorted({f["label"] for f in found if f["score"] < UNSURE})


class NeedModel(LookupError):
    """검출 모델 파일이 아직 없다(화면이 받기를 권한다)."""


def norm_opts(o):
    """화면에서 온 설정을 검사해 고친다. 모르는 값은 기본값으로 두지 않고 오류로 알린다."""
    if o is None:
        o = {}
    if not isinstance(o, dict):
        raise ValueError("설정 형식이 틀렸습니다")
    parts = o.get("parts")
    if parts is None:
        parts = list(DEFAULT_PARTS)
    if not isinstance(parts, (list, tuple)) or any(not isinstance(p, str) or p not in LABELS for p in parts):
        raise ValueError("가릴 부위를 알 수 없습니다")
    parts = [p for p in LABELS if p in parts]
    if not parts:
        raise ValueError("가릴 부위를 하나 이상 고르세요")

    def pick(key, dflt, allowed, what):
        v = o.get(key)
        if v is None:
            return dflt
        if not isinstance(v, str) or v not in allowed:
            raise ValueError(what + " 알 수 없습니다")
        return v

    def num(key, dflt, lo, hi):
        v = o.get(key)
        if v is None or v == "":
            return dflt
        if isinstance(v, bool):
            raise ValueError("숫자가 아닙니다")
        try:
            v = float(v)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("숫자가 아닙니다")
        if not math.isfinite(v):
            raise ValueError("숫자가 아닙니다")
        return min(hi, max(lo, v))

    def flag(key, dflt):
        # 켜고 끄는 값은 true/false 만 받는다: 빈 값·문자열을 '끔'으로 읽으면 안전장치(strict)가 조용히 풀린다
        v = o.get(key)
        if v is None:
            return dflt
        if not isinstance(v, bool):
            raise ValueError("켜고 끄는 값은 true/false 여야 합니다")
        return v

    return {"parts": parts, "method": pick("method", "white", METHODS, "가리는 방식을"),
            "shape": pick("shape", "rect", SHAPES, "가리는 모양을"),
            "pad": round(num("pad", PAD, 0.0, PAD_MAX), 3), "conf": round(num("conf", CONF, CONF_MIN, CONF_MAX), 3),
            "move_status": flag("move_status", True), "strict": flag("strict", True), "redo": flag("redo", False)}


# ---------------------------------------------------------------- 찾기
def _nms(boxes, scores, iou):
    import numpy as np
    order = scores.argsort()[::-1]
    keep = []
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order.size:
        i = order[0]
        keep.append(int(i))
        if order.size == 1:
            break
        rest = order[1:]
        xx0 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy0 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx1 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy1 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx1 - xx0, 0, None) * np.clip(yy1 - yy0, 0, None)
        ov = inter / (area[i] + area[rest] - inter + 1e-9)
        order = rest[ov <= iou]
    return keep


def _infer(sess, rgb, size, conf):
    """한 크기로 찾기 → [(label, score, x0, y0, x1, y1)] (원본 좌표)."""
    import numpy as np
    from PIL import Image
    w, h = rgb.size
    r = min(size / w, size / h)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    pw, ph = int(math.ceil(nw / STRIDE) * STRIDE), int(math.ceil(nh / STRIDE) * STRIDE)
    canvas = Image.new("RGB", (pw, ph), (114, 114, 114))
    canvas.paste(rgb.resize((nw, nh), Image.BILINEAR), (0, 0))
    x = (np.asarray(canvas, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0].T      # (anchors, 4 + 클래스)
    cls = out[:, 4:]
    ci = cls.argmax(1)
    sc = cls[np.arange(len(ci)), ci]
    m = sc >= conf
    if not m.any():
        return []
    out, ci, sc = out[m], ci[m], sc[m]
    cx, cy, bw, bh = out[:, 0], out[:, 1], out[:, 2], out[:, 3]
    boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1) / r
    res = []
    for c in range(len(LABELS)):
        idx = np.where(ci == c)[0]
        if not idx.size:
            continue
        for k in _nms(boxes[idx], sc[idx], IOU):
            b = boxes[idx[k]]
            res.append((LABELS[c], float(sc[idx[k]]), float(max(0, b[0])), float(max(0, b[1])),
                        float(min(w, b[2])), float(min(h, b[3]))))
    return res


def _merge(found):
    """여러 크기로 찾은 것을 합친다: 같은 부위끼리 많이 겹치면 한 상자로(둘을 다 덮게 합침)."""
    out = []
    for lab, sc, x0, y0, x1, y1 in sorted(found, key=lambda t: -t[1]):
        hit = None
        for o in out:
            if o["label"] != lab:
                continue
            bx0, by0, bx1, by1 = o["box"]
            iw, ih = min(x1, bx1) - max(x0, bx0), min(y1, by1) - max(y0, by0)
            if iw <= 0 or ih <= 0:
                continue
            inter = iw * ih
            small = min((x1 - x0) * (y1 - y0), (bx1 - bx0) * (by1 - by0))
            if small > 0 and inter / small >= 0.5:
                hit = o
                break
        if hit:
            bx0, by0, bx1, by1 = hit["box"]
            hit["box"] = [min(x0, bx0), min(y0, by0), max(x1, bx1), max(y1, by1)]
        elif x1 - x0 >= 2 and y1 - y0 >= 2:
            out.append({"label": lab, "score": round(sc, 3), "box": [x0, y0, x1, y1]})
    for o in out:
        o["box"] = [round(v, 1) for v in o["box"]]
    return out


def detect(sess, im, conf=CONF, sizes=SIZES):
    """PIL 이미지 → [{"label", "score", "box": [x0, y0, x1, y1]}] (세 부위 모두, 원본 좌표)."""
    from PIL import Image
    if im.mode in ("RGBA", "LA", "P"):
        a = im.convert("RGBA")
        rgb = Image.new("RGB", a.size, (255, 255, 255))
        rgb.paste(a, mask=a.split()[3])
    else:
        rgb = im.convert("RGB")
    found = []
    for s in sizes:
        found.extend(_infer(sess, rgb, s, conf))
    return _merge(found)


# ---------------------------------------------------------------- 가리기
def region(box, pad, W, H, shape="rect"):
    """가릴 자리 → ((x0, y0, x1, y1) 그림 안의 정수 상자, 타원이면 (cx, cy, rx, ry) 아니면 None).

    상자를 사방으로 pad 만큼 넓힌다(너무 작은 상자도 최소 4px). 타원은 넓힌 상자에 내접하면 검출 상자의 모서리가
    드러나므로, 검출 상자를 다 덮는 크기(외접)보다 작아지지 않게 잡고 그림 밖으로 나간 부분만 잘라 낸다.
    """
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    dx = dy = 0.0
    if pad > 0:
        dx, dy = max(4.0, w * pad), max(4.0, h * pad)
    ell = None
    if shape == "ellipse":
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        rx, ry = max(w / 2 * SQRT2 + 1, w / 2 + dx), max(h / 2 * SQRT2 + 1, h / 2 + dy)
        ell = (cx, cy, rx, ry)
        x0, y0, x1, y1 = cx - rx, cy - ry, cx + rx, cy + ry
    else:
        x0, y0, x1, y1 = x0 - dx, y0 - dy, x1 + dx, y1 + dy
    return (max(0, int(math.floor(x0))), max(0, int(math.floor(y0))),
            min(W, int(math.ceil(x1))), min(H, int(math.ceil(y1)))), ell


def grow(box, pad, W, H):
    """상자를 넓혀 정수 좌표로(바깥으로 올림). 사각형으로 가릴 때의 자리."""
    return region(box, pad, W, H, "rect")[0]


def apply(im, boxes, method="white", shape="rect", pad=PAD):
    """boxes(원본 좌표 상자들)를 가린 새 이미지를 돌려준다. 크기·모드(RGB/RGBA)는 원본과 같다."""
    from PIL import Image, ImageDraw, ImageFilter
    alpha = im.split()[3] if im.mode == "RGBA" else None
    out = im.convert("RGB")
    W, H = out.size
    for b in boxes:
        (x0, y0, x1, y1), ell = region(b, pad, W, H, shape)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        mask = None
        if ell:
            cx, cy, rx, ry = ell
            mask = Image.new("L", (x1 - x0, y1 - y0), 0)
            ImageDraw.Draw(mask).ellipse((cx - rx - x0, cy - ry - y0, cx + rx - x0, cy + ry - y0), fill=255)
        if method in ("white", "black"):
            patch = Image.new("RGB", (x1 - x0, y1 - y0), (255, 255, 255) if method == "white" else (0, 0, 0))
        elif method == "mosaic":
            blk = max(8, round(max(W, H) / 64), round(min(x1 - x0, y1 - y0) / 4))
            reg = out.crop((x0, y0, x1, y1))
            small = reg.resize((max(1, (x1 - x0) // blk), max(1, (y1 - y0) // blk)), Image.BOX)
            patch = small.resize(reg.size, Image.NEAREST)
        else:  # blur — 가장자리 밖의 색이 번져 들어오도록 넉넉히 잘라 흐린 뒤 가운데만 쓴다
            rad = max(8.0, min(x1 - x0, y1 - y0) / 4)
            m = int(rad * 2)
            ex0, ey0, ex1, ey1 = max(0, x0 - m), max(0, y0 - m), min(W, x1 + m), min(H, y1 + m)
            reg = out.crop((ex0, ey0, ex1, ey1)).filter(ImageFilter.GaussianBlur(rad))
            patch = reg.crop((x0 - ex0, y0 - ey0, x1 - ex0, y1 - ey0))
        out.paste(patch, (x0, y0), mask)
    if alpha is not None:
        out.putalpha(alpha)
    return out


def unique_dst(src):
    base = src.stem + "_검열"
    dst, n = src.with_name(base + ".png"), 2
    while dst.exists() or dst.with_suffix(".json").exists():
        dst, n = src.with_name(f"{base}_{n}.png"), n + 1
    return dst


def _errtext(e):
    """화면에 보일 오류 글. 파일 오류의 글에는 전체 경로가 들어 있어 이유만 남긴다(자세한 것은 콘솔)."""
    if isinstance(e, (ValueError, LookupError, RuntimeError)):
        return str(e)
    if isinstance(e, OSError):
        return f"파일을 쓰지 못했습니다 ({e.strerror or type(e).__name__})"
    return f"{type(e).__name__}: {str(e)[:200]}"


class AutoCensor:
    def __init__(self, jobs, library):
        self.jm = jobs
        self.lib = library
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.infer_lock = threading.Lock()   # 검출은 한 번에 하나(CPU 를 적게 쓰게)
        self.sess = None
        self.rt_error = None
        self.queue = []                      # [(rel, opts, 원본 기록)]
        self.seen = set()                    # 이번 실행에서 이미 다룬 그림(같은 그림을 다시 넣어도 두 번 하지 않는다)
        self.run = self._fresh()
        threading.Thread(target=self._worker, daemon=True).start()

    @staticmethod
    def _fresh():
        return {"total": 0, "done": 0, "none": 0, "none_nsfw": 0, "check": 0, "failed": 0, "skip": 0, "current": None,
                "errors": [], "warns": [], "results": [], "none_rels": [], "check_rels": [], "started": None,
                "finished": None, "cancelled": False, "id": uuid.uuid4().hex[:8]}

    # ------------------------------------------------------------ 상태
    @staticmethod
    def model_ready():
        p = MODEL_DIR / MODEL_NAME
        return p.exists() and not (MODEL_DIR / (MODEL_NAME + ".part")).exists()

    def runtime_ready(self):
        """onnxruntime 을 쓸 수 있는지. 못 쓰면 이유를 rt_error 에 둔다."""
        if self.sess is not None:
            return True
        try:
            import onnxruntime  # noqa: F401
            self.rt_error = None
            return True
        except Exception as e:  # noqa: BLE001
            self.rt_error = f"{type(e).__name__}: {e}"
            return False

    def status(self):
        rt = self.runtime_ready()
        with self.lock:
            busy = bool(self.queue) or self.run["current"] is not None
            run = {k: v for k, v in self.run.items() if not isinstance(v, list)}
            run["results"] = self.run["results"][-50:]
            run["errors"] = self.run["errors"][-20:]
            run["warns"] = self.run["warns"][-20:]
            # 목록은 수천 장이면 수백 KB 다: 도는 동안(0.7초마다 묻는다)은 개수만 주고, 끝난 뒤에만 싣는다
            run["check_rels"] = [] if busy else list(self.run["check_rels"])
            run["none_rels"] = [] if busy else list(self.run["none_rels"])
            run["queued"] = len(self.queue)
            run["busy"] = busy
        return {"model_ready": self.model_ready(), "model": f"censor_detect/{MODEL_NAME}", "family": FAMILY,
                "runtime_ready": rt, "runtime_error": self.rt_error,
                "parts": [{"id": p, "label": PART_KO[p], "default": p in DEFAULT_PARTS} for p in ("pussy", "penis", "nipple_f")],
                "methods": [{"id": m, "label": METHOD_KO[m]} for m in METHODS],
                "defaults": {"pad": PAD, "conf": CONF, "pad_max": PAD_MAX, "conf_min": CONF_MIN, "conf_max": CONF_MAX},
                "max": MAX_BATCH, "run": run}

    def busy(self):
        with self.lock:
            return bool(self.queue) or self.run["current"] is not None

    def _need(self):
        if not self.model_ready():
            raise NeedModel("자동 검열 모델이 아직 없습니다. ☰ → 이미지 모델 받기·지우기 에서 '자동 검열'을 받으세요")
        if not self.runtime_ready():
            raise RuntimeError("실행 패키지(onnxruntime)를 쓸 수 없습니다: " + (self.rt_error or ""))

    def _session(self):
        with self.infer_lock:
            if self.sess is None:
                import onnxruntime as ort
                so = ort.SessionOptions()
                so.intra_op_num_threads = THREADS
                so.inter_op_num_threads = 1
                try:
                    self.sess = ort.InferenceSession(str(MODEL_DIR / MODEL_NAME), sess_options=so,
                                                     providers=["CPUExecutionProvider"])
                except Exception as e:  # noqa: BLE001  깨진 모델 파일 등(onnxruntime 의 예외는 Exception 직계다)
                    raise RuntimeError("자동 검열 모델 파일을 읽을 수 없습니다. ☰ → 이미지 모델 받기·지우기 에서 '자동 검열'을 "
                                       f"지우고 다시 받으세요 ({type(e).__name__})")
            return self.sess

    def unload(self):
        """모델 파일을 지우기 전에 부른다(파일을 잡고 있지 않게)."""
        with self.infer_lock:
            self.sess = None

    # ------------------------------------------------------------ 한 장 찾기(검열 창의 '자동으로 찾기')
    def _path(self, rel, cur):
        """rel → 출력 폴더 안의 실제 파일. 폴더 밖을 가리키면 거부한다."""
        try:
            src = OUTPUT_DIR / self.lib.resolve_rel(rel, cur)
            src.resolve().relative_to(OUTPUT_DIR.resolve())
        except Exception:  # noqa: BLE001
            raise ValueError("출력 폴더 안의 이미지만 자동 검열할 수 있습니다")
        return src

    def _open(self, rel, cur=None):
        from PIL import Image
        cur = cur or self.lib.cur_view()
        src = self._path(rel, cur)
        if not src.is_file():
            raise ValueError("원본 파일이 없습니다")
        try:
            with Image.open(src) as o:
                o.load()
                im = o.copy()
                im.info = dict(o.info)
                im.text = dict(getattr(o, "text", None) or {})
        except Exception:  # noqa: BLE001  그림이 아니거나 깨진 파일(오류 글에 전체 경로가 들어 있어 그대로 보이지 않게 한다)
            raise ValueError("그림 파일을 읽을 수 없습니다(깨졌거나 그림이 아님)")
        return src, im

    def _detect(self, im, conf):
        sess = self._session()
        with self.infer_lock:
            return detect(sess, im, conf)

    def _history(self, rel):
        return next((h for h in reversed(self.jm.history) if h.get("status") == "done"
                     and any(x.get("rel") == rel for x in h.get("outputs") or [])), None)

    def _prompt(self, rel, src_h=None, src=None):
        """그 그림의 프롬프트(네거티브 제외). 기록에 없으면 그림 옆의 json 에서 읽는다."""
        def of(d):
            p = (d.get("effective") or {}).get("prompt_effective") or (d.get("params") or {}).get("prompt")
            return p if isinstance(p, str) else ""
        p = of(src_h or self._history(rel) or {})
        if not p.strip() and src is not None:
            try:
                d = json.loads(src.with_suffix(".json").read_text(encoding="utf-8"))
                p = of(d) if isinstance(d, dict) else ""
            except Exception:  # noqa: BLE001
                p = ""
        return p

    def detect_rel(self, rel, opts=None):
        o = norm_opts(opts)
        self._need()
        src, im = self._open(rel)
        found = self._detect(im, o["conf"])
        W, H = im.size
        boxes = []
        for f in found:
            if f["label"] not in o["parts"]:
                continue
            rect, ell = region(f["box"], o["pad"], W, H, o["shape"])
            boxes.append(dict(f, grown=list(rect), ell=[round(v, 1) for v in ell] if ell else None, name=PART_KO[f["label"]]))
        have = {b["label"] for b in boxes}
        prompt = self._prompt(rel, None, src)
        miss = [p for p in implied(prompt, o["parts"]) if p not in have]
        return {"ok": True, "rel": rel, "size": [W, H], "boxes": boxes,
                "missing": [{"id": p, "label": PART_KO[p]} for p in miss],
                "unsure": [{"id": p, "label": PART_KO[p]} for p in unsure_labels(prompt, boxes)],
                "others": sorted({f["label"] for f in found if f["label"] not in o["parts"]}), "opts": o}

    # ------------------------------------------------------------ 여러 장
    def _index(self):
        """기록을 한 번 훑는다 → (rel → 그 그림의 기록, 검열 사본인 rel 들, 원본 rel → 그 사본 rel 들)."""
        by_rel, copies, has = {}, set(), {}
        for h in list(self.jm.history):
            if h.get("status") != "done":
                continue
            cz = bool(h.get("censor"))
            of0 = ((h.get("params") or {}).get("censor_of") or {}).get("rel") if cz else None
            for x in h.get("outputs") or []:
                r = x.get("rel")
                if not r:
                    continue
                by_rel[r] = h
                if cz:
                    copies.add(r)
                    of = x.get("censor_of") or of0
                    if of:
                        has.setdefault(of, []).append(r)
        return by_rel, copies, has

    def submit(self, rels, opts=None):
        if not isinstance(rels, (list, tuple)):
            raise ValueError("자동 검열할 이미지를 고르세요")
        rels = list(dict.fromkeys(r for r in rels if isinstance(r, str) and r))
        if not rels:
            raise ValueError("자동 검열할 이미지를 고르세요")
        if len(rels) > MAX_BATCH:
            raise ValueError(f"한 번에 {MAX_BATCH:,}장까지 넣을 수 있습니다")
        o = norm_opts(opts)
        self._need()
        by_rel, copies, has = self._index()
        cur = self.lib.cur_view()

        def has_copy(r):
            for c in has.get(r) or ():
                try:
                    if self._path(c, cur).is_file():
                        return True
                except ValueError:
                    pass
            return False

        # 이미 검열본인 그림은 다시 가리지 않는다('…_검열_검열.png' 가 됨). 검열 사본이 이미 있는 원본도 건너뛴다
        # (다시 만들려면 redo — 그때는 '…_검열_2.png' 가 생긴다. 사본을 휴지통에 보냈으면 건너뛰지 않는다)
        skip = {r for r in rels if r in copies or (not o["redo"] and has_copy(r))}
        with self.cv:
            if not self.queue and self.run["current"] is None:
                self.run = self._fresh()
                self.run["started"] = time.time()
                self.seen = set()
            have = {q[0] for q in self.queue}
            new = [r for r in rels if r not in skip and r not in have and r != self.run["current"] and r not in self.seen]
            fresh_skip = [r for r in skip if r not in self.seen]
            self.seen.update(fresh_skip)
            self.queue.extend((r, o, by_rel.get(r)) for r in new)
            self.run["total"] += len(new)
            self.run["skip"] += len(fresh_skip)
            self.run["opts"] = o
            if new:
                self.run["cancelled"] = False
                self.run["finished"] = None
            elif not self.queue and self.run["current"] is None:
                self.run["finished"] = time.time()
            self.cv.notify()
            return {"ok": True, "queued": len(new), "skipped": len(fresh_skip), "total": self.run["total"],
                    "id": self.run["id"]}

    def cancel(self):
        with self.cv:
            n = len(self.queue)
            self.queue = []
            self.run["total"] -= n
            if n or self.run["current"] is not None:
                self.run["cancelled"] = True
            return {"ok": True, "removed": n}

    def _worker(self):
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                rel, o, src_h = self.queue.pop(0)
                self.run["current"] = rel
                self.seen.add(rel)
            try:
                self._one(rel, o, src_h)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.run["failed"] += 1
                    self.run["errors"].append({"rel": rel, "error": _errtext(e)})
                if not isinstance(e, (ValueError, LookupError)):
                    traceback.print_exc()
            finally:
                with self.lock:
                    self.run["current"] = None
                    if not self.queue:
                        self.run["finished"] = time.time()

    def _one(self, rel, o, src_h=None):
        t0 = time.time()
        cur = self.lib.cur_view()
        src_h = src_h or self._history(rel)
        if not src_h:
            raise ValueError("원본 기록을 찾을 수 없습니다")
        src, im = self._open(rel, cur)
        found = [f for f in self._detect(im, o["conf"]) if f["label"] in o["parts"]]
        have = {f["label"] for f in found}
        prompt = self._prompt(rel, src_h, src)
        miss = [p for p in implied(prompt, o["parts"]) if p not in have]
        unsure = unsure_labels(prompt, found)
        blind = not prompt.strip() and not found      # 프롬프트를 몰라 '없어서 못 찾은 것'인지 알 수 없다
        if (miss and (o["strict"] or not found)) or ((unsure or blind) and o["strict"]):
            # 프롬프트에는 있는데 못 찾은 부위가 있거나(덜 가린 사본이 됨), 깨끗한 프롬프트인데 애매하게 잡혔다(엉뚱한 곳을
            # 가린 사본이 됨): 사본을 만들지 않고 사람이 보게 남긴다
            with self.lock:
                self.run["check"] += 1
                if len(self.run["check_rels"]) < LIST_CAP:
                    self.run["check_rels"].append({"rel": rel, "missing": miss, "unsure": unsure, "found": sorted(have),
                                                   "noprompt": blind})
            return
        if not found:
            with self.lock:
                self.run["none"] += 1
                if exposed(prompt):
                    self.run["none_nsfw"] += 1       # 노출 낱말은 있는데 고른 부위는 안 보인 그림(사본이 없으니 사람이 본다)
                if len(self.run["none_rels"]) < LIST_CAP:
                    self.run["none_rels"].append(rel)
            return
        out = apply(im, [f["box"] for f in found], o["method"], o["shape"], o["pad"])
        info = {"model": f"censor_detect/{MODEL_NAME}", "parts": o["parts"], "method": o["method"], "shape": o["shape"],
                "pad": o["pad"], "conf": o["conf"], "found": found, "missing": miss, "sec": round(time.time() - t0, 2)}
        res = self._save(rel, src, src_h, im, out, info, o["move_status"], cur)
        counts = {}
        for f in found:
            counts[f["label"]] = counts.get(f["label"], 0) + 1
        with self.lock:
            self.run["done"] += 1
            self.run["results"].append({"rel": rel, "new": res["rel"], "found": counts, "missing": miss,
                                        "sec": round(time.time() - t0, 2)})
            if res.get("warn"):
                self.run["warns"].append({"rel": rel, "warn": res["warn"]})

    def _save(self, rel, src, src_h, im, out, info, move_status, cur):
        """손으로 칠한 흰색 검열(server.make_censor)과 같은 방식으로 사본을 저장하고 갤러리에 올린다.

        그림·json·기록 가운데 하나라도 실패하면 이번에 만든 파일을 치우고 실패로 돌려준다(반쯤 된 사본이 남으면
        갤러리에는 안 보이는데 다시 돌릴 때 '…_검열_2' 가 생긴다). 선별 상태 옮기기만 실패한 것은 저장된 것으로 치고 알린다.
        """
        from PIL import PngImagePlugin
        import jobs as jobsmod
        dst = unique_dst(src)
        jdst = dst.with_suffix(".json")
        pi = PngImagePlugin.PngInfo()
        for k, v in (getattr(im, "text", None) or {}).items():
            pi.add_text(k, v)
        kw = {"pnginfo": pi, "compress_level": jobsmod.PNG_LEVEL}
        icc = im.info.get("icc_profile")
        if icc:
            kw["icc_profile"] = icc
        meta_src = src.with_suffix(".json")
        try:
            meta = json.loads(meta_src.read_text(encoding="utf-8")) if meta_src.exists() else {}
        except Exception:  # noqa: BLE001
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta["censor_of"] = rel
        meta["censor_auto"] = info
        tmp, jtmp = dst.with_name(dst.name + ".tmp"), jdst.with_name(jdst.name + ".tmp")
        made = []
        try:
            out.save(tmp, "PNG", **kw)
            jtmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(dst)
            made.append(dst)
            jtmp.replace(jdst)
            made.append(jdst)
            new_rel = str(dst.relative_to(OUTPUT_DIR)).replace("\\", "/")
            now = time.time()
            params = dict(src_h.get("params") or {})
            params["censor_of"] = {"rel": rel, "job": src_h.get("id"), "auto": True}
            rec = {"id": uuid.uuid4().hex[:12], "status": "done", "created": now, "finished": now,
                   "params": params, "effective": src_h.get("effective"),
                   "outputs": [{"file": str(dst), "rel": new_rel, "check": jobsmod.image_check(dst), "censor_of": rel}],
                   "censor": True}
            with self.jm.lock:
                self.jm._append_history(rec)
        except BaseException:
            for p in (tmp, jtmp, *made):    # 이번 호출이 방금 만든 파일만 치운다(원본·다른 사본은 건드리지 않는다)
                try:
                    p.unlink()
                except OSError:
                    pass
            raise
        warn = None
        st = (cur["items"].get(rel) or {}).get("status", "none")
        if move_status and st != "none":
            try:
                self.lib.curate([new_rel], st)
                self.lib.curate([rel], "reject")
            except Exception as e:  # noqa: BLE001
                warn = f"사본은 저장했지만 선별 상태를 옮기지 못했습니다({type(e).__name__}) — 원본·사본의 상태를 직접 확인하세요"
        return {"rel": new_rel, "job": rec["id"], "warn": warn}
