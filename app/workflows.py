# -*- coding: utf-8 -*-
"""모델별 ComfyUI API 워크플로 생성 (ComfyUI 0.44.0 공식 템플릿 기준으로 확정).

근거 템플릿(diag/templates): image_anima_base_v1, image_krea2_turbo_t2i,
image_krea2_turbo_int8_image_style_reference, image_qwen_image_2_1_(turbo_)t2i,
image_qwen_image_2_1_(turbo_)image_edit.

사용자는 노드를 직접 연결하지 않는다. 입력 이미지가 필요한 모드는 반드시 LoadImage 로 이미지를 그래프에
넣는다. 이미지 설명문만 뽑아 T2I 로 돌리는 방식은 쓰지 않는다.
"""
import json
from pathlib import Path
import math
import random

from lis_paths import APP_DIR

CONFIG = json.loads((APP_DIR / "models_config.json").read_text(encoding="utf-8"))
KREA_ENHANCE_PROMPT = (APP_DIR / "krea2_official_enhance_prompt.txt").read_text(encoding="utf-8")

# Qwen-Image-2.1-Turbo 공식 8스텝 시그마 (템플릿 ManualSigmas 값 그대로)
QWEN_TURBO_SIGMAS = "1.0, 0.978453, 0.95418, 0.926626, 0.89508, 0.845148, 0.704534, 0.414568, 0"

# 내용을 바꾸지 않는 번역 전용 지시문(이 앱이 작성). 공식 보강 지시문과 달리 내용 추가·순화를 요구하지 않는다.
TRANSLATE_PROMPT = (
    "Translate the following image-generation prompt into natural English. "
    "Keep every subject, attribute, action, style word, tag and number exactly as given. "
    "Do not add, remove, soften, or reinterpret anything. Keep comma-separated tags as comma-separated tags. "
    "If it is already English, return it unchanged. Output only the translated prompt, nothing else.\n\n"
    "Prompt:\n")

SEED_MAX = 2 ** 48 - 1


class ParamError(ValueError):
    pass


class Graph:
    def __init__(self):
        self.nodes = {}
        self._n = 0

    def add(self, class_type, title=None, **inputs):
        self._n += 1
        nid = str(self._n)
        node = {"class_type": class_type, "inputs": inputs}
        if title:
            node["_meta"] = {"title": title}
        self.nodes[nid] = node
        return nid

    @staticmethod
    def out(nid, idx=0):
        return [nid, idx]


def snap(v, mult, lo, hi):
    v = int(round(v / mult) * mult)
    return max(lo, min(hi, v))


def dims_for(family, ratio, megapixels):
    f = CONFIG["families"][family]
    m, lo, hi = f["size_multiple"], f["min_side"], f["max_side"]
    rw, rh = ratio
    r = rw / rh
    area = megapixels * 1024 * 1024
    h = math.sqrt(area / r)
    w = h * r
    w, h = snap(w, m, lo, hi), snap(h, m, lo, hi)
    while w * h > f["max_pixels"]:
        if w >= h:
            w -= m
        else:
            h -= m
    return w, h


def validate(p):
    fam = p.get("family")
    if fam not in CONFIG["families"]:
        raise ParamError("알 수 없는 모델입니다.")
    f = CONFIG["families"][fam]
    var = p.get("variant") or next(iter(f["variants"]))
    if var not in f["variants"]:
        raise ParamError("이 모델에 없는 변형입니다.")
    v = f["variants"][var]
    mode = p.get("mode") or "t2i"
    # 인페인트는 선별 화면에서만 쓰는 내부 모드: 일반 이미지 변환(denoise)에 마스크를 더한 것
    md = {"supported": f["modes"]["img2img"].get("supported"), "label": "인페인트",
          "reason": f["modes"]["img2img"].get("reason", "")} if mode == "inpaint" else f["modes"].get(mode)
    if not md:
        raise ParamError("알 수 없는 모드입니다.")
    if not md.get("supported"):
        raise ParamError(f"{f['label']} 은(는) '{md['label']}' 을(를) 지원하지 않습니다: {md.get('reason', '')}")
    q = dict(p)
    q["family"], q["variant"], q["mode"] = fam, var, mode
    q["prompt"] = (p.get("prompt") or "").strip()
    if not q["prompt"]:
        raise ParamError("프롬프트가 비어 있습니다. 고정 프롬프트·캐릭터·씬을 고르거나 추가 프롬프트를 입력하세요.")
    q["negative"] = (p.get("negative") or "")
    steps = int(p.get("steps") or v["steps"])
    q["steps"] = max(v["steps_min"], min(v["steps_max"], steps))
    cfg = float(p.get("cfg") if p.get("cfg") not in (None, "") else v["cfg"])
    q["cfg"] = max(v["cfg_min"], min(v["cfg_max"], cfg))
    q["sampler"] = p.get("sampler") or v["sampler"]
    q["scheduler"] = p.get("scheduler") or v["scheduler"]
    if v["scheduler"] == "manual_turbo":
        q["sampler"], q["scheduler"], q["steps"] = v["sampler"], "manual_turbo", v["steps"]
    seed = p.get("seed")
    if seed in (None, "", -1, "-1") or p.get("random_seed"):
        seed = random.randint(0, 2 ** 32 - 1)
    q["seed"] = int(seed) % (SEED_MAX + 1)
    m, lo, hi = f["size_multiple"], f["min_side"], f["max_side"]
    w = int(p.get("width") or 1024)
    h = int(p.get("height") or 1024)
    q["width"], q["height"] = snap(w, m, lo, hi), snap(h, m, lo, hi)
    if q["width"] * q["height"] > f["max_pixels"]:
        raise ParamError(f"해상도가 너무 큽니다(최대 약 {f['max_pixels'] / 1e6:.1f}MP).")
    q["requested_size"] = [w, h]
    q["denoise"] = max(0.05, min(1.0, float(p.get("denoise") or 0.6)))
    refs = p.get("refs") or []
    if mode != "t2i" and len(refs) < 1:
        raise ParamError("이 모드는 참조 이미지가 1장 이상 필요합니다.")
    maxrefs = {"img2img": 1, "inpaint": 1, "edit": 4, "reference": 4 if fam == "qwen21" else 3}.get(mode, 0)
    q["refs"] = refs[:maxrefs]
    if mode == "inpaint":
        if not p.get("mask"):
            raise ParamError("인페인트 마스크가 없습니다. 다시 그릴 부분을 칠해 주세요.")
        q["mask"] = str(p["mask"]).replace("\\", "/").split("/")[-1]
    q["style_strength"] = max(0.0, min(1.5, float(p.get("style_strength") or 1.0)))
    if fam == "anima":
        # Anima 캐릭터 참조: '캐릭터 참조' 모드의 참조 이미지 + 켠 캐릭터에 붙인 참조 이미지(캐릭터별)
        ra = f.get("ref_adapter") or {}
        imgs = (list(q["refs"]) if mode == "reference" else []) + [str(x) for x in (p.get("char_refs") or [])]
        imgs = list(dict.fromkeys(Path(x.replace("\\", "/")).name for x in imgs if x))[: ra.get("max_refs", 3)]
        q["anima_refs"] = imgs
        q["ref_guidance"] = max(0.0, min(10.0, float(p.get("ref_guidance") if p.get("ref_guidance") not in (None, "")
                                                     else v.get("ref_guidance", 4.5))))
        def _f(k, d, lo, hi):
            try:
                x = p.get(k)
                return max(lo, min(hi, float(d if x in (None, "") else x)))
            except (TypeError, ValueError):
                return d
        q["ref_strength"] = _f("ref_strength", 1.0, 0.0, 2.0)
        q["ref_end"] = _f("ref_end", 1.0, 0.0, 1.0)
        if imgs:
            from lis_paths import COMFY_DIR, MODELS_DIR
            if not (MODELS_DIR / "loras" / ra["lora"]).exists() or not (COMFY_DIR / "custom_nodes" / ra["node_dir"] / "__init__.py").exists():
                raise ParamError("Anima 캐릭터 참조 어댑터가 설치되지 않았습니다. 앱 폴더의 setup_ref_adapter.bat 를 실행하세요.")
    _validate_loras(p, q, fam)
    q["quality_prefix"] = bool(p.get("quality_prefix"))
    assist = p.get("prompt_assist") or "none"
    if assist not in ("none", "translate", "krea_enhance"):
        assist = "none"
    if assist == "krea_enhance" and fam != "krea2":
        assist = "none"
    q["prompt_assist"] = assist
    return q


FAM_LABEL = {"anima": "Anima", "krea2": "Krea 2", "qwen21": "Qwen-Image 2.1", "moss": "MOSS-Image", "sdxl": "SD1.5/SDXL"}


def _validate_loras(p, q, fam):
    """사용자 LoRA: [{file, weight}] 최대 6개. 없는 파일·다른 모델용으로 표시한 LoRA 는 빼고 알린다."""
    import loras
    out, notes = [], []
    for it in (p.get("loras") or [])[:6]:
        if not isinstance(it, dict) or it.get("on") is False:
            continue
        f = str(it.get("file") or "")
        try:
            w = float(it.get("weight", 1.0))
        except (TypeError, ValueError):
            w = 1.0
        w = max(-2.0, min(2.0, w))
        if abs(w) < 1e-3:
            continue
        path = loras.resolve(f)
        if not path:
            notes.append(f"LoRA 파일이 없습니다: {f}")
            continue
        lf = loras.family_of(f)
        if lf and lf != fam:
            notes.append(f"'{path.stem}' 은(는) {FAM_LABEL.get(lf, lf)}용으로 표시되어 {FAM_LABEL.get(fam, fam)} 생성에서 뺐습니다")
            continue
        rel = path.relative_to(loras.LORA_DIR.resolve()).as_posix()
        out.append({"file": rel, "name": path.stem, "weight": round(w, 3)})
    q["loras"] = out
    q["lora_notes"] = notes
    # 영역(캐릭터)별 LoRA: 같은 규칙으로 확인하고, 그림 전체 LoRA 목록에 같은 파일이 있으면 거기서는 뺀다(이중 적용 방지)
    reg = p.get("region_prompts")
    if fam == "anima" and isinstance(reg, dict) and len(reg.get("chars") or []) >= 2:
        for ch in reg["chars"]:
            src = ch.get("loras")
            if src is None and isinstance(ch.get("lora"), dict):
                src = [ch["lora"]]
            ok = []
            for lo in (src or [])[:4]:
                if not isinstance(lo, dict) or not lo.get("file"):
                    continue
                path = loras.resolve(str(lo["file"]))
                lf = loras.family_of(str(lo["file"])) if path else None
                if not path or (lf and lf != fam):
                    notes.append(f"{ch.get('name')} 영역 LoRA 를 쓸 수 없습니다: {lo['file']}")
                    continue
                rel = path.relative_to(loras.LORA_DIR.resolve()).as_posix()
                try:
                    w = float(lo.get("weight", 0.8))
                except (TypeError, ValueError):
                    w = 0.8
                if abs(w) < 1e-3 or any(x["file"] == rel for x in ok):
                    continue
                ok.append({"file": rel, "name": path.stem, "weight": round(max(-2.0, min(2.0, w)), 3), "src": lo.get("src") or ""})
                q["loras"] = [x for x in q["loras"] if x["file"] != rel]
            ch["loras"] = ok
            ch.pop("lora", None)
        q["region_prompts"] = reg


def _apply_loras(g, model, q):
    """확산 모델 바로 뒤에 LoraLoaderModelOnly 를 줄줄이 붙인다(텍스트 인코더 쪽 LoRA 는 쓰지 않음)."""
    import os
    for i, it in enumerate(q.get("loras") or []):
        model = g.add("LoraLoaderModelOnly", f"LoRA {i + 1}: {it['name']}", model=Graph.out(model),
                      lora_name=os.path.join(*it["file"].split("/")), strength_model=it["weight"])
    return model


def _lora_info(q):
    if not q.get("loras") and not q.get("lora_notes"):
        return None
    return {"applied": [{"name": x["name"], "weight": x["weight"]} for x in q.get("loras") or []],
            "notes": q.get("lora_notes") or []}


def effective_prompt(q):
    f = CONFIG["families"][q["family"]]
    text = q.get("assisted_prompt") or q["prompt"]
    v = f["variants"].get(q.get("variant"), {})
    prefix = v.get("quality_prefix", f.get("quality_prefix"))  # 변형마다 권장 품질 태그가 다름(Aesthetic 은 score_ 금지)
    if q.get("quality_prefix") and prefix:
        text = prefix + text
    return text


def build(q, ref_files):
    fam = q["family"]
    if fam == "anima":
        return build_anima(q, ref_files)
    if fam == "krea2":
        return build_krea2(q, ref_files)
    if fam == "qwen21":
        return build_qwen21(q, ref_files)
    if fam == "moss":
        return build_moss(q, ref_files)
    raise ParamError("알 수 없는 모델")


def _effective(q, extra):
    f = CONFIG["families"][q["family"]]
    v = f["variants"][q["variant"]]
    e = {
        "family": q["family"], "model_label": f["label"], "variant": q["variant"],
        "variant_label": v["label"], "diffusion_model": v["unet"], "text_encoder": f["text_encoder"],
        "vae": f["vae"], "mode": q["mode"], "width": q["width"], "height": q["height"],
        "steps": q["steps"], "cfg": q["cfg"], "sampler": q["sampler"], "scheduler": q["scheduler"],
        "seed": q["seed"], "prompt_original": q["prompt"], "prompt_effective": effective_prompt(q),
        "prompt_assist": q.get("prompt_assist"),
        "negative_effective": q.get("negative") if extra.get("negative_used") else None,
        "reference_images": len(q.get("refs") or []),
    }
    e.update(extra)
    return e


def _scaled_input(g, refs, q, vae):
    img = g.add("LoadImage", "입력 이미지", image=refs[0])
    sc = g.add("ImageScale", "입력 크기 맞춤", upscale_method="lanczos", width=q["width"], height=q["height"],
               crop="center", image=Graph.out(img))
    lat = g.add("VAEEncode", "입력 이미지 인코딩", pixels=Graph.out(sc), vae=Graph.out(vae))
    if q["mode"] == "inpaint":
        # 칠한 곳(흰색)만 다시 샘플링한다. 바깥은 저장할 때 원본 픽셀로 다시 합성한다(jobs.composite_inpaint).
        mk = g.add("LoadImageMask", "인페인트 마스크", image=q["mask_file"], channel="red")
        lat = g.add("SetLatentNoiseMask", "마스크 영역만 다시 그리기", samples=Graph.out(lat), mask=Graph.out(mk))
    return lat


I2I = ("img2img", "inpaint")
INPAINT_NOTE = "입력 이미지 VAE 인코딩 + SetLatentNoiseMask(칠한 곳만 denoise) + 저장 때 마스크 바깥은 원본 픽셀로 합성"


# ------------------------------------------------------------------ 영역 분할 (2인 이상)
REGION_GLOBAL_WEIGHT = 0.4   # 화면 전체에 깔리는 공통 프롬프트의 비중(낮을수록 영역 프롬프트가 셈)
REGION_OVERLAP = 0.06        # 영역끼리 겹치는 폭(가로의 비율) — 경계가 끊기지 않게


def _region_conditioning(g, q, clip, reg):
    """공통 프롬프트(전체, 약하게) + 캐릭터마다 세로 띠 영역(공통 + 그 캐릭터)을 마스크 조건으로 합친다."""
    W, H = q["width"], q["height"]
    n = len(reg["chars"])
    full = g.add("SolidMask", "전체 마스크", value=REGION_GLOBAL_WEIGHT, width=W, height=H)
    base = g.add("CLIPTextEncode", "프롬프트(공통)", text=effective_prompt(dict(q, prompt=reg["base"])), clip=Graph.out(clip))
    pos = g.add("ConditioningSetMask", "공통(화면 전체)", conditioning=Graph.out(base), mask=Graph.out(full),
                strength=1.0, set_cond_area="default")
    ov = int(W * REGION_OVERLAP)
    boxes = reg.get("boxes") if len(reg.get("boxes") or []) >= n else None
    for i, ch in enumerate(reg["chars"]):
        if boxes:
            # 씬에 지정한 사각형(비율) 그대로
            b = boxes[i]
            x0, y0 = int(W * b["x"]), int(H * b["y"])
            x1, y1 = min(W, x0 + max(8, int(W * b["w"]))), min(H, y0 + max(8, int(H * b["h"])))
        else:
            x0, y0, y1 = max(0, int(W * i / n) - ov // 2), 0, H
            x1 = min(W, int(W * (i + 1) / n) + ov // 2)
        zero = g.add("SolidMask", f"영역 {i + 1} 바탕", value=0.0, width=W, height=H)
        one = g.add("SolidMask", f"영역 {i + 1} 사각형", value=1.0, width=max(8, x1 - x0), height=max(8, y1 - y0))
        m = g.add("MaskComposite", f"영역 {i + 1} 마스크", destination=Graph.out(zero), source=Graph.out(one), x=x0, y=y0, operation="add")
        txt = reg["base"] + ", " + ch["text"] if ch["text"] else reg["base"]
        e = g.add("CLIPTextEncode", f"영역 {i + 1}: {ch['name']}", text=effective_prompt(dict(q, prompt=txt)), clip=Graph.out(clip))
        los = ch.get("loras") or []
        if los:
            # 이 영역 조건에만 LoRA 를 건다(ComfyUI hooks): 다른 캐릭터·공통·네거티브 계산에는 LoRA 가 안 들어간다
            import os
            hk = None
            for j, lo in enumerate(los):
                kw = {"prev_hooks": Graph.out(hk)} if hk else {}
                hk = g.add("CreateHookLoraModelOnly", f"영역 {i + 1} LoRA {j + 1}: {lo['name']}",
                           lora_name=os.path.join(*lo["file"].split("/")), strength_model=lo["weight"], **kw)
            sc = g.add("ConditioningSetProperties", f"영역 {i + 1} 적용(+전용 LoRA)", cond_NEW=Graph.out(e), mask=Graph.out(m),
                       hooks=Graph.out(hk), strength=1.0, set_cond_area="default")
        else:
            sc = g.add("ConditioningSetMask", f"영역 {i + 1} 적용", conditioning=Graph.out(e), mask=Graph.out(m),
                       strength=1.0, set_cond_area="default")
        pos = g.add("ConditioningCombine", f"영역 {i + 1} 합치기", conditioning_1=Graph.out(pos), conditioning_2=Graph.out(sc))
    return pos


# ------------------------------------------------------------------ Anima
def build_anima(q, refs):
    f = CONFIG["families"]["anima"]
    v = f["variants"][q["variant"]]
    g = Graph()
    unet = g.add("UNETLoader", "모델", unet_name=v["unet"], weight_dtype="default")
    clip = g.add("CLIPLoader", "텍스트 인코더", clip_name=f["text_encoder"], type="stable_diffusion",
                 device="default")
    vae = g.add("VAELoader", "VAE", vae_name=f["vae"])
    reg = q.get("region_prompts") if not q.get("assisted_prompt") else None
    if reg and len(reg.get("chars") or []) >= 2:
        pos = _region_conditioning(g, q, clip, reg)
    else:
        reg = None
        pos = g.add("CLIPTextEncode", "프롬프트", text=effective_prompt(q), clip=Graph.out(clip))
    neg_used = q["cfg"] > 1.0 and bool(q["negative"].strip())
    neg = g.add("CLIPTextEncode", "네거티브", text=q["negative"] if neg_used else "", clip=Graph.out(clip))
    denoise = 1.0
    unet = _apply_loras(g, unet, q)
    model = unet
    ref_info = None
    if q.get("anima_ref_file"):
        # Anima Reference Adapter v2: 참조 이미지를 깨끗한 추가 프레임으로 넣고 LoRA 가 그걸 읽는다(포즈는 복사하지 않음)
        ra = f["ref_adapter"]
        ri = g.add("LoadImage", "캐릭터 참조 이미지", image=q["anima_ref_file"])
        model = g.add("AnimaRefAdapter", "캐릭터 참조(Anima Ref Adapter v2)", model=Graph.out(unet), vae=Graph.out(vae),
                      image=Graph.out(ri), lora_name=ra["lora"], ref_guidance=q["ref_guidance"],
                      correction=ra.get("correction", "apg"), strength=q.get("ref_strength", 1.0),
                      ref_end=q.get("ref_end", 1.0), ref_megapixels=1.0)
        ref_info = {"adapter": "ElectronGirl/anima-ref-adapter v2 (r64)", "images": len(q.get("anima_refs") or []),
                    "ref_guidance": q["ref_guidance"], "strength": q.get("ref_strength", 1.0), "ref_end": q.get("ref_end", 1.0),
                    "correction": ra.get("correction", "apg"),
                    "stitched": len(q.get("anima_refs") or []) > 1}
    if q["mode"] in I2I:
        lat = _scaled_input(g, refs, q, vae)
        denoise = q["denoise"]
    else:
        lat = g.add("EmptyLatentImage", width=q["width"], height=q["height"], batch_size=1)
    ks = g.add("KSampler", "샘플러", model=Graph.out(model), positive=Graph.out(pos), negative=Graph.out(neg),
               latent_image=Graph.out(lat), seed=q["seed"], steps=q["steps"], cfg=q["cfg"],
               sampler_name=q["sampler"], scheduler=q["scheduler"], denoise=denoise)
    dec = g.add("VAEDecode", samples=Graph.out(ks), vae=Graph.out(vae))
    g.add("SaveImage", images=Graph.out(dec), filename_prefix="lis_anima")
    return g.nodes, _effective(q, {
        "negative_used": neg_used, "denoise": denoise if q["mode"] in I2I else None,
        "i2i_method": INPAINT_NOTE if q["mode"] == "inpaint" else
        ("입력 이미지 VAE 인코딩 + KSampler denoise" if q["mode"] == "img2img" else None),
        "character_reference": ref_info, "user_loras": _lora_info(q),
        "region_split": ({"layout": (f"씬 지정({reg.get('boxes_from') or ''})" if reg.get("boxes") else "왼쪽→오른쪽"),
                          "boxes": reg.get("boxes"), "global_weight": REGION_GLOBAL_WEIGHT, "overlap": REGION_OVERLAP,
                          "base": reg["base"], "chars": reg["chars"],
                          "region_loras": [{"char": c["name"], "slot": i + 1, **lo} for i, c in enumerate(reg["chars"]) for lo in c.get("loras") or []]} if reg else None),
        "workflow_basis": "공식 템플릿 image_anima_base_v1 (UNETLoader/CLIPLoader stable_diffusion/EmptyLatentImage/KSampler)"
        + (" + AnimaRefAdapter(제3자, 커밋 99c222e)" if ref_info else "")})


# ------------------------------------------------------------------ Krea 2
def build_krea2(q, refs):
    f = CONFIG["families"]["krea2"]
    v = f["variants"][q["variant"]]
    g = Graph()
    unet = g.add("UNETLoader", "모델", unet_name=v["unet"], weight_dtype="default")
    unet = _apply_loras(g, unet, q)
    clip = g.add("CLIPLoader", "텍스트 인코더", clip_name=f["text_encoder"], type="krea2", device="default")
    vae = g.add("VAELoader", "VAE", vae_name=f["vae"])
    extra = {"negative_used": False, "user_loras": _lora_info(q)}
    if q["mode"] == "reference":
        lora = g.add("LoraLoaderModelOnly", "스타일 참조 LoRA", model=Graph.out(unet),
                     lora_name="krea2_style_reference.safetensors", strength_model=q["style_strength"])
        ms = g.add("ModelSamplingFlux", max_shift=1.15, base_shift=0.5, width=q["width"], height=q["height"],
                   model=Graph.out(lora))
        enc_in = {"clip": Graph.out(clip), "prompt": effective_prompt(q), "vae": Graph.out(vae)}
        for i, r in enumerate(refs[:3]):
            li = g.add("LoadImage", f"참조 이미지 {i + 1}", image=r)
            enc_in[f"image{i + 1}"] = Graph.out(li)
        enc = g.add("TextEncodeQwenImageEditPlus", "프롬프트+참조 인코딩", **enc_in)
        pos = g.add("FluxKontextMultiReferenceLatentMethod", conditioning=Graph.out(enc),
                    reference_latents_method="index_timestep_zero")
        neg = g.add("ConditioningZeroOut", conditioning=Graph.out(pos))
        guider = g.add("CFGGuider", model=Graph.out(ms), positive=Graph.out(pos), negative=Graph.out(neg),
                       cfg=q["cfg"])
        sched = g.add("BasicScheduler", model=Graph.out(ms), scheduler=q["scheduler"], steps=q["steps"],
                      denoise=1.0)
        samp = g.add("KSamplerSelect", sampler_name=q["sampler"])
        noise = g.add("RandomNoise", noise_seed=q["seed"])
        lat = g.add("EmptyLatentImage", width=q["width"], height=q["height"], batch_size=1)
        out = g.add("SamplerCustomAdvanced", noise=Graph.out(noise), guider=Graph.out(guider),
                    sampler=Graph.out(samp), sigmas=Graph.out(sched), latent_image=Graph.out(lat))
        extra.update({"lora": {"krea2_style_reference.safetensors": q["style_strength"]},
                      "i2i_method": "참조 이미지를 TextEncodeQwenImageEditPlus 로 인코딩(Kontext 참조 잠재, "
                                    "index_timestep_zero) + 스타일 참조 LoRA",
                      "workflow_basis": "공식 템플릿 image_krea2_turbo_int8_image_style_reference "
                                        "(확산 모델만 INT8 대신 설치한 FP8 사용)"})
    else:
        pos = g.add("CLIPTextEncode", "프롬프트", text=effective_prompt(q), clip=Graph.out(clip))
        neg = g.add("ConditioningZeroOut", "네거티브(미사용: 0 조건)", conditioning=Graph.out(pos))
        denoise = 1.0
        if q["mode"] in I2I:
            lat = _scaled_input(g, refs, q, vae)
            denoise = q["denoise"]
            extra.update({"denoise": denoise, "i2i_method": INPAINT_NOTE if q["mode"] == "inpaint"
                          else "입력 이미지 VAE 인코딩 + KSampler denoise"})
        else:
            lat = g.add("EmptyLatentImage", width=q["width"], height=q["height"], batch_size=1)
        out = g.add("KSampler", "샘플러", model=Graph.out(unet), positive=Graph.out(pos), negative=Graph.out(neg),
                    latent_image=Graph.out(lat), seed=q["seed"], steps=q["steps"], cfg=q["cfg"],
                    sampler_name=q["sampler"], scheduler=q["scheduler"], denoise=denoise)
        extra["workflow_basis"] = "공식 템플릿 image_krea2_turbo_t2i (CLIPLoader krea2, ConditioningZeroOut, KSampler)"
    dec = g.add("VAEDecode", samples=Graph.out(out), vae=Graph.out(vae))
    g.add("SaveImage", images=Graph.out(dec), filename_prefix="lis_krea2")
    return g.nodes, _effective(q, extra)


# ------------------------------------------------------------------ Qwen-Image 2.1
def build_qwen21(q, refs):
    f = CONFIG["families"]["qwen21"]
    v = f["variants"][q["variant"]]
    turbo = v["scheduler"] == "manual_turbo"
    g = Graph()
    unet = g.add("UNETLoader", "모델", unet_name=v["unet"], weight_dtype="default")
    unet = _apply_loras(g, unet, q)
    cache = g.add("QwenImage21Cache", "KV 캐시", model=Graph.out(unet), device="auto", dtype="default")
    clip = g.add("CLIPLoader", "텍스트 인코더", clip_name=f["text_encoder"], type="qwen_image", device="default")
    vae = g.add("VAELoader", "VAE", vae_name=f["vae"])
    neg_used = q["cfg"] > 1.0 and bool(q["negative"].strip())
    res = int(round(math.sqrt(q["width"] * q["height"]) / 32) * 32)
    enc_in = {"clip": Graph.out(clip), "prompt": effective_prompt(q),
              "negative_prompt": q["negative"] if neg_used else "", "resolution": res}
    extra = {"negative_used": neg_used, "user_loras": _lora_info(q)}
    if q["mode"] in ("edit", "reference"):
        enc_in["vae"] = Graph.out(vae)
        for i, r in enumerate(refs[:4]):
            li = g.add("LoadImage", f"참조 이미지 {i + 1}", image=r)
            enc_in[f"images.image_{i + 1}"] = Graph.out(li)
        extra.update({"reference_resolution": res,
                      "i2i_method": ("지시문 편집: image1 을 편집 대상으로 TextEncodeQwenImage21 에 입력"
                                     if q["mode"] == "edit" else
                                     "다중 참조: 참조 이미지들을 TextEncodeQwenImage21 에 입력"),
                      "workflow_basis": "공식 템플릿 image_qwen_image_2_1_" + ("turbo_" if turbo else "") + "image_edit"})
    else:
        extra["workflow_basis"] = "공식 템플릿 image_qwen_image_2_1_" + ("turbo_" if turbo else "") + "t2i"
    enc = g.add("TextEncodeQwenImage21", "프롬프트 인코딩", **enc_in)
    pos, neg = Graph.out(enc, 0), Graph.out(enc, 1)
    if q["mode"] in I2I:
        lat = _scaled_input(g, refs, q, vae)
        extra.update({"denoise": q["denoise"], "i2i_method": (INPAINT_NOTE if q["mode"] == "inpaint"
                                                              else "입력 이미지 VAE 인코딩 + denoise")
                      + (" (Turbo 공식 시그마를 SplitSigmasDenoise 로 잘라 사용)" if turbo else "")})
    else:
        lat = g.add("EmptyLatentImage", width=q["width"], height=q["height"], batch_size=1)
    if turbo:
        sig = g.add("ManualSigmas", "Turbo 8스텝 공식 시그마", sigmas=QWEN_TURBO_SIGMAS)
        sig_out = Graph.out(sig)
        if q["mode"] in I2I:
            split = g.add("SplitSigmasDenoise", sigmas=sig_out, denoise=q["denoise"])
            sig_out = Graph.out(split, 1)
        guider = g.add("CFGGuider", model=Graph.out(cache), positive=pos, negative=neg, cfg=q["cfg"])
        samp = g.add("KSamplerSelect", sampler_name=q["sampler"])
        noise = g.add("RandomNoise", noise_seed=q["seed"])
        out = g.add("SamplerCustomAdvanced", "샘플러", noise=Graph.out(noise), guider=Graph.out(guider),
                    sampler=Graph.out(samp), sigmas=sig_out, latent_image=Graph.out(lat))
    else:
        out = g.add("KSampler", "샘플러", model=Graph.out(cache), positive=pos, negative=neg,
                    latent_image=Graph.out(lat), seed=q["seed"], steps=q["steps"], cfg=q["cfg"],
                    sampler_name=q["sampler"], scheduler=q["scheduler"],
                    denoise=q["denoise"] if q["mode"] in I2I else 1.0)
    dec = g.add("VAEDecode", samples=Graph.out(out), vae=Graph.out(vae))
    g.add("SaveImage", images=Graph.out(dec), filename_prefix="lis_qwen21")
    return g.nodes, _effective(q, extra)


# ------------------------------------------------------------------ MOSS-Image (MOSS-Image 추가 패치)
def build_moss(q, refs):
    """ComfyUI 기본 지원 구성: UNETLoader + CLIPLoader(moss_image) + ModelSamplingSD3(shift 5) + FLUX.2 잠재."""
    f = CONFIG["families"]["moss"]
    v = f["variants"][q["variant"]]
    g = Graph()
    unet = g.add("UNETLoader", "모델", unet_name=v["unet"], weight_dtype="default")
    unet = _apply_loras(g, unet, q)
    ms = g.add("ModelSamplingSD3", "샘플링 시프트", model=Graph.out(unet), shift=float(v.get("shift", 5.0)))
    clip = g.add("CLIPLoader", "텍스트 인코더", clip_name=f["text_encoder"], type="moss_image", device="default")
    vae = g.add("VAELoader", "VAE", vae_name=f["vae"])
    neg_used = q["cfg"] > 1.0 and bool(q["negative"].strip())
    pos = g.add("CLIPTextEncode", "프롬프트", text=effective_prompt(q), clip=Graph.out(clip))
    neg = g.add("CLIPTextEncode", "네거티브" if neg_used else "네거티브(빈 문장, 공식 기본값)",
                text=q["negative"] if neg_used else "", clip=Graph.out(clip))
    extra = {"negative_used": neg_used, "user_loras": _lora_info(q), "shift": float(v.get("shift", 5.0)),
             "workflow_basis": "ComfyUI 기본 MOSS-Image 지원(PR 17095): CLIPLoader moss_image, ModelSamplingSD3 shift 5, "
                               "EmptyFlux2LatentImage, KSampler"}
    denoise = 1.0
    if q["mode"] in I2I:
        lat = _scaled_input(g, refs, q, vae)
        denoise = q["denoise"]
        extra.update({"denoise": denoise, "i2i_method": INPAINT_NOTE if q["mode"] == "inpaint"
                      else "입력 이미지 VAE 인코딩 + KSampler denoise"})
    else:
        lat = g.add("EmptyFlux2LatentImage", "빈 잠재", width=q["width"], height=q["height"], batch_size=1)
    out = g.add("KSampler", "샘플러", model=Graph.out(ms), positive=Graph.out(pos), negative=Graph.out(neg),
                latent_image=Graph.out(lat), seed=q["seed"], steps=q["steps"], cfg=q["cfg"],
                sampler_name=q["sampler"], scheduler=q["scheduler"], denoise=denoise)
    dec = g.add("VAEDecode", samples=Graph.out(out), vae=Graph.out(vae))
    g.add("SaveImage", images=Graph.out(dec), filename_prefix="lis_moss")
    return g.nodes, _effective(q, extra)

# ------------------------------------------------------------------ 선택 기능: 프롬프트 번역·보강 (로컬 LLM)
ASSIST_ENCODER_NAME = "qwen3vl_4b_fp8_scaled.safetensors"   # 프롬프트 도우미가 쓰는 Krea 2 텍스트 인코더
ASSIST_ENCODER = "text_encoders/" + ASSIST_ENCODER_NAME


def build_prompt_assist(q):
    """Krea 2 텍스트 인코더(Qwen3-VL-4B-Instruct FP8)를 ComfyUI TextGenerate 로 로컬 실행."""
    g = Graph()
    clip = g.add("CLIPLoader", "보강용 LLM", clip_name=ASSIST_ENCODER_NAME, type="krea2",
                 device="default")
    if q["prompt_assist"] == "krea_enhance":
        text = KREA_ENHANCE_PROMPT + q["prompt"]
        tg = {"sampling_mode": "on", "sampling_mode.temperature": 0.7, "sampling_mode.top_k": 64,
              "sampling_mode.top_p": 0.95, "sampling_mode.min_p": 0.05,
              "sampling_mode.repetition_penalty": 1.05, "sampling_mode.seed": q["seed"] % (2 ** 32),
              "sampling_mode.presence_penalty": 0.0}
        max_len = 512
    else:
        text = TRANSLATE_PROMPT + q["prompt"]
        tg = {"sampling_mode": "off"}
        max_len = 1024
    gen = g.add("TextGenerate", "로컬 LLM", clip=Graph.out(clip), prompt=text, max_length=max_len,
                thinking=False, use_default_template=True, **tg)
    g.add("PreviewAny", "결과", source=Graph.out(gen, 0))
    return g.nodes


def public_config():
    return CONFIG
