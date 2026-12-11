# -*- coding: utf-8 -*-
"""얼굴·손 후보정 — A1111 의 ADetailer, ComfyUI 의 FaceDetailer 와 같은 방식.

1) 그림에서 얼굴(손)을 검출 모델로 찾는다: deepghs anime_face_detection v1.4_s(MIT)·anime_hand_detection v1.0_s
   (OpenRAIL). 둘 다 YOLOv8 ONNX 라 자동 검열과 같은 onnxruntime 으로 CPU 에서 돈다(GPU 를 쓰지 않음).
2) 찾은 자리를 둘레와 함께 잘라 모델이 잘 그리는 크기(긴 변 1024)로 키운 뒤, 같은 모델·프롬프트·LoRA 로 그 자리만
   약하게 다시 그린다(앱의 인페인트 그래프 그대로: VAE 인코딩 + SetLatentNoiseMask + KSampler denoise).
3) 다시 그린 것을 원래 크기로 줄여 가장자리를 흐린 마스크로 붙인다. 마스크 바깥 픽셀은 원본 그대로다.

작은 얼굴(전신 그림)일수록 크게 키워 다시 그리므로 효과가 크다. 이미 큰 얼굴은 키울 수 없어 건너뛴다.
"""
import math
from pathlib import Path
import threading
import time

from lis_paths import MODELS_DIR

FAMILY = "detailer"                       # setup/models_manifest.json 의 model 이름
MODEL_DIR = MODELS_DIR / "detail_detect"
KINDS = {
    # conf: 모델과 같이 배포된 문턱값(얼굴 0.307·손 0.395)보다 조금 높여 엉뚱한 자리를 덜 고치게 한다. ratio: 이보다 길쭉하면 건너뜀
    "face": {"file": "anime_face_detect_v1.4_s.onnx", "conf": 0.4, "ratio": 2.2, "label": "얼굴",
             "src": "deepghs/anime_face_detection face_detect_v1.4_s (MIT)"},
    "hand": {"file": "anime_hand_detect_v1.0_s.onnx", "conf": 0.45, "ratio": 3.5, "label": "손",
             "src": "deepghs/anime_hand_detection hand_detect_v1.0_s (OpenRAIL)"},
}
SIZES = (640, 1024)       # 두 크기로 찾아 합친다(전신 그림의 작은 얼굴은 큰 쪽에서 잡힌다)
STRIDE = 32
IOU = 0.6
THREADS = 2               # 생성 중인 엔진의 CPU 를 뺏지 않게 적게 쓴다
TARGET = 1024             # 잘라 낸 자리를 이 크기(긴 변)로 키워 다시 그린다
MIN_PX = 24               # 이보다 작게 잡힌 것은 건너뛴다(잘못 잡힌 것일 때가 많고 키워도 뭉개진다)
MIN_SCALE = 1.5           # 적어도 이만큼 키워 다시 그린다(같은 크기로 다시 그리면 시간만 들고 나아지지 않는다)
MIN_CROP = 1.4            # 둘레를 줄여도 상자의 이 배수까지는 남긴다(너무 붙여 자르면 이어 붙인 자리가 어색해진다)
DEFAULTS = {"face": False, "hand": False, "denoise": 0.4, "crop": 2.5, "max": 4, "dilate": 0.1,
            "face_prompt": "", "hand_prompt": ""}
PROMPT_MAX = 600


class NeedModel(RuntimeError):
    pass


def model_ready(kind=None):
    ks = [kind] if kind else list(KINDS)
    for k in ks:
        p = MODEL_DIR / KINDS[k]["file"]
        if not p.is_file() or (MODEL_DIR / (KINDS[k]["file"] + ".part")).exists():
            return False
    return True


def runtime_error():
    try:
        import onnxruntime  # noqa: F401
        return None
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def norm_opts(o):
    """요청의 후보정 설정 → 정리한 dict. 얼굴·손 둘 다 끄면 None(후보정 안 함). 틀린 꼴은 기본값으로."""
    if not isinstance(o, dict):
        return None

    def flag(k):
        v = o.get(k, False)   # 켜기는 true 일 때만(틀린 꼴·0·null·"false" 는 끔 — 끄려던 값이 켜지지 않게)
        return v is True

    def num(k, lo, hi):
        v0 = o.get(k, DEFAULTS[k])
        if isinstance(v0, bool):
            return DEFAULTS[k]
        try:
            v = float(v0)
        except (TypeError, ValueError, OverflowError):
            return DEFAULTS[k]
        return DEFAULTS[k] if not math.isfinite(v) else max(lo, min(hi, v))

    def text(k):
        v = o.get(k)
        return v.strip()[:PROMPT_MAX] if isinstance(v, str) else ""

    out = {"face": flag("face"), "hand": flag("hand"), "denoise": round(num("denoise", 0.1, 0.8), 3),
           "crop": round(num("crop", 1.5, 4.0), 2), "max": int(num("max", 1, 10)), "dilate": round(num("dilate", 0.0, 0.4), 3),
           "face_prompt": text("face_prompt"), "hand_prompt": text("hand_prompt")}
    if not (out["face"] or out["hand"]):
        return None
    return out


def kinds_of(o):
    return [k for k in KINDS if o and o.get(k)]


# ---------------------------------------------------------------- 찾기
_sess = {}
_lock = threading.Lock()


def _session(kind):
    with _lock:
        s = _sess.get(kind)
        if s is None:
            if not model_ready(kind):
                raise NeedModel("얼굴·손 보정 모델이 아직 없습니다. ☰ → 이미지 모델 받기·지우기 에서 '얼굴·손 보정'을 받으세요")
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = THREADS
            so.inter_op_num_threads = 1
            try:
                s = ort.InferenceSession(str(MODEL_DIR / KINDS[kind]["file"]), sess_options=so,
                                         providers=["CPUExecutionProvider"])
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"{KINDS[kind]['label']} 찾기 모델 파일을 읽을 수 없습니다. ☰ → 이미지 모델 받기·지우기 에서 "
                                   f"'얼굴·손 보정'을 지우고 다시 받으세요 ({type(e).__name__})")
            _sess[kind] = s
        return s


def unload():
    """모델 파일을 지우기 전에 부른다(파일을 잡고 있지 않게)."""
    with _lock:
        _sess.clear()


def _infer(sess, rgb, size, conf):
    """한 크기로 찾기(클래스 하나짜리 YOLOv8) → [(score, x0, y0, x1, y1)] 원본 좌표."""
    import numpy as np
    from PIL import Image
    from censor_auto import _nms
    w, h = rgb.size
    r = min(size / w, size / h)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    pw, ph = int(math.ceil(nw / STRIDE) * STRIDE), int(math.ceil(nh / STRIDE) * STRIDE)
    canvas = Image.new("RGB", (pw, ph), (114, 114, 114))
    canvas.paste(rgb.resize((nw, nh), Image.BILINEAR), (0, 0))
    x = (np.asarray(canvas, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0].T      # (anchors, 4 + 1)
    sc = out[:, 4:].max(1)
    m = sc >= conf
    if not m.any():
        return []
    out, sc = out[m], sc[m]
    cx, cy, bw, bh = out[:, 0], out[:, 1], out[:, 2], out[:, 3]
    boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1) / r
    res = []
    for k in _nms(boxes, sc, IOU):
        b = boxes[k]
        res.append((float(sc[k]), float(max(0, b[0])), float(max(0, b[1])), float(min(w, b[2])), float(min(h, b[3]))))
    return res


def _merge(found):
    """두 크기에서 찾은 것 합치기: 작은 쪽의 절반 넘게 겹치면 같은 것으로 보고 점수 높은 상자를 남긴다."""
    out = []
    for sc, x0, y0, x1, y1 in sorted(found, key=lambda t: -t[0]):
        dup = False
        for o in out:
            bx0, by0, bx1, by1 = o[1:]
            iw, ih = min(x1, bx1) - max(x0, bx0), min(y1, by1) - max(y0, by0)
            if iw > 0 and ih > 0:
                small = min((x1 - x0) * (y1 - y0), (bx1 - bx0) * (by1 - by0))
                if small > 0 and iw * ih / small >= 0.5:
                    dup = True
                    break
        if not dup:
            out.append((sc, x0, y0, x1, y1))
    return out


def detect(im, kinds):
    """PIL 이미지 → [{"kind", "score", "box": [x0, y0, x1, y1]}] (원본 좌표, 큰 것부터)."""
    from PIL import Image
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):   # 16비트 흑백: 8비트로 줄여 읽는다(그대로 바꾸면 하얗게 됨)
        im = im.point(lambda v: v / 256).convert("L")
    if im.mode in ("RGBA", "LA", "PA", "P"):
        a = im.convert("RGBA")
        rgb = Image.new("RGB", a.size, (255, 255, 255))
        rgb.paste(a, mask=a.split()[3])
    else:
        rgb = im.convert("RGB")
    res = []
    for kind in kinds:
        sess = _session(kind)
        found = []
        with _lock:   # 찾기는 한 번에 하나(CPU 를 적게 쓰게)
            for s in SIZES:
                found.extend(_infer(sess, rgb, s, KINDS[kind]["conf"]))
        for sc, x0, y0, x1, y1 in _merge(found):
            res.append({"kind": kind, "score": round(sc, 3), "box": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]})
    res.sort(key=lambda f: -(f["box"][2] - f["box"][0]) * (f["box"][3] - f["box"][1]))
    return res


# ---------------------------------------------------------------- 자를 자리·크기
def _snap(v, mult, lo, hi):
    return int(max(lo, min(hi, round(v / mult) * mult)))


def plan(W, H, box, crop, fam_cfg, target=TARGET, ratio=None):
    """찾은 상자 → 자를 자리 (l, t, r, b) 와 다시 그릴 크기 (w, h). 고칠 수 없으면 None, 이유.

    자를 크기는 '상자 × crop' 이 기본이고, 다시 그릴 때 적어도 MIN_SCALE 배로 키워지게 둘레를 줄인다(상자의 MIN_CROP 배까지).
    그래도 못 키우는 큰 얼굴(그림의 절반쯤)은 이미 자세히 그려져 있으니 건너뛴다."""
    mult, lo, hi = fam_cfg["size_multiple"], fam_cfg["min_side"], fam_cfg["max_side"]
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    if min(bw, bh) < MIN_PX:
        return None, "너무 작음"
    if ratio and max(bw, bh) / max(1.0, min(bw, bh)) > ratio:
        return None, "모양이 달라 잘못 찾은 것으로 봄"
    big = max(bw, bh)
    if big * MIN_CROP > target / MIN_SCALE:
        return None, "이미 충분히 큼"
    side = max(big * MIN_CROP, min(big * crop, target / MIN_SCALE))
    cw, ch = min(W, side), min(H, side)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = max(0.0, min(W - cw, cx - cw / 2))
    top = max(0.0, min(H - ch, cy - ch / 2))
    l, t = int(round(left)), int(round(top))
    r, b = min(W, l + int(round(cw))), min(H, t + int(round(ch)))
    cw, ch = r - l, b - t
    s = max(1.0, target / max(cw, ch))
    if min(cw, ch) * s < lo:
        s = lo / min(cw, ch)
    w, h = _snap(cw * s, mult, lo, hi), _snap(ch * s, mult, lo, hi)
    return (l, t, r, b, w, h), None


def mask_for(box, crop_box, size, dilate):
    """다시 그릴 자리(상자를 조금 넓힌 둥근 사각형, 가장자리 흐림) — 다시 그릴 크기(size) 기준의 L 마스크."""
    from PIL import Image, ImageDraw, ImageFilter
    l, t, r, b = crop_box
    w, h = size
    sx, sy = w / (r - l), h / (b - t)
    x0, y0, x1, y1 = box
    d = max(x1 - x0, y1 - y0) * dilate
    mx0, my0 = (x0 - d - l) * sx, (y0 - d - t) * sy
    mx1, my1 = (x1 + d - l) * sx, (y1 + d - t) * sy
    m = Image.new("L", (w, h), 0)
    rad = int(min(mx1 - mx0, my1 - my0) * 0.2)
    ImageDraw.Draw(m).rounded_rectangle([mx0, my0, mx1, my1], radius=max(0, rad), fill=255)
    blur = max(2.0, min(mx1 - mx0, my1 - my0) * 0.06)
    m = m.filter(ImageFilter.GaussianBlur(blur))
    # 자른 사각형 가장자리에서는 0 이 되게 감쇠를 곱한다(안 그러면 붙인 자리에 네모 경계가 남는다)
    e = max(4, int(min(w, h) * 0.06))
    win = Image.new("L", (w, h), 0)
    ImageDraw.Draw(win).rectangle([e, e, w - 1 - e, h - 1 - e], fill=255)
    win = win.filter(ImageFilter.GaussianBlur(e / 2.5))
    from PIL import ImageChops
    return ImageChops.multiply(m, win)


# ---------------------------------------------------------------- 한 장 처리
def process(src, q, o, redraw, progress=None, tag="det"):
    """src(그림 파일)를 후보정해 같은 파일에 다시 쓴다.

    q: 원래 작업의 검증된 파라미터. o: norm_opts 결과.
    redraw(q2, crop_png, mask_png) → 다시 그린 그림 파일 경로(작업 관리자가 엔진에 넣고 기다린다).
    돌려주는 값: 기록에 남길 정보. 찾은 것이 없으면 그림은 그대로다.
    """
    import workflows
    from PIL import Image, PngImagePlugin
    from lis_paths import COMFY_INPUT
    t0 = time.time()
    with Image.open(src) as f:
        f.load()
        im = f.copy()
        text = dict(getattr(f, "text", None) or {})
        icc = f.info.get("icc_profile")
    kinds = kinds_of(o)
    found = detect(im, kinds)
    fam_cfg = workflows.CONFIG["families"][q["family"]]
    mode0 = im.mode
    alpha = im.getchannel("A") if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info) else None
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):
        im = im.point(lambda v: v / 256).convert("L")
        mode0 = "L"
    full = im.convert("RGB")
    W, H = full.size
    todo, skipped, per = [], [], {}
    for f in found:
        per[f["kind"]] = per.get(f["kind"], 0) + 1
        if per[f["kind"]] > o["max"]:
            skipped.append({**f, "why": "개수 한도"})
            continue
        p, why = plan(W, H, f["box"], o["crop"], fam_cfg, ratio=KINDS[f["kind"]].get("ratio"))
        if not p:
            skipped.append({**f, "why": why})
            continue
        todo.append((f, p))
    done = []
    for i, (f, (l, t, r, b, w, h)) in enumerate(todo):
        if progress:
            progress(i, len(todo), KINDS[f["kind"]]["label"])
        ts = time.time()
        crop = full.crop((l, t, r, b)).resize((w, h), Image.LANCZOS)
        mask = mask_for(f["box"], (l, t, r, b), (w, h), o["dilate"])
        cname, mname = f"lis_{tag}_{i}.png", f"lis_{tag}_{i}_mask.png"
        crop.save(COMFY_INPUT / cname, "PNG", compress_level=1)
        mask.convert("RGB").save(COMFY_INPUT / mname, "PNG", compress_level=1)
        kp = o.get(f["kind"] + "_prompt") or ""
        q2 = dict(q, mode="inpaint", refs=[cname], mask_file=mname, width=w, height=h, denoise=o["denoise"],
                  seed=(int(q["seed"]) + i + 1) % (workflows.SEED_MAX + 1), region_prompts=None,
                  anima_refs=[], anima_ref_file=None, export=None)
        if kp:
            q2["prompt"], q2["assisted_prompt"] = kp, None
        out = None
        try:
            out = redraw(q2, cname, mname)
            with Image.open(out) as rr:
                res = rr.convert("RGB").resize((r - l, b - t), Image.LANCZOS)
            m = mask.resize((r - l, b - t), Image.BILINEAR)
            full.paste(Image.composite(res, full.crop((l, t, r, b)), m), (l, t))
            done.append({**f, "crop": [l, t, r, b], "size": [w, h], "sec": round(time.time() - ts, 2)})
        finally:
            for n in (cname, mname):
                try:
                    (COMFY_INPUT / n).unlink()
                except OSError:
                    pass
            if out is not None:   # 엔진 결과 폴더에 잘라 낸 조각이 쌓이지 않게(실패했을 때도)
                try:
                    Path(out).unlink()
                except OSError:
                    pass
    if done:
        if mode0 in ("L", "LA"):
            full = full.convert("L")
        if alpha is not None:
            full.putalpha(alpha)
        pi = PngImagePlugin.PngInfo()
        for k, v in text.items():
            if isinstance(v, str):
                pi.add_text(k, v)
        kw = {"pnginfo": pi, "compress_level": 4}
        if icc:
            kw["icc_profile"] = icc
        tmp = src.with_name(src.name + ".detail.tmp")
        try:
            full.save(tmp, "PNG", **kw)
            tmp.replace(src)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
    return {"kinds": kinds, "denoise": o["denoise"], "crop": o["crop"], "found": len(found), "done": done,
            "skipped": skipped, "prompts": {k: o[k + "_prompt"] for k in kinds if o.get(k + "_prompt")},
            "models": [KINDS[k]["src"] for k in kinds], "sec": round(time.time() - t0, 2)}


def summary(info):
    """기록·화면에 쓰는 한 줄: '얼굴 2·손 1 보정'."""
    if not info:
        return ""
    if info.get("error"):
        return "후보정 실패: " + info["error"]
    c = {}
    for d in info.get("done") or []:
        c[d["kind"]] = c.get(d["kind"], 0) + 1
    if not c:
        return "후보정: 고칠 자리 없음"
    return "후보정: " + "·".join(f"{KINDS[k]['label']} {n}" for k, n in c.items())
