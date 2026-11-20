# -*- coding: utf-8 -*-
"""로컬 이미지 스튜디오 — MOSS-Image 추가 패치.

하는 일 (이미 적용된 부분은 건너뜀, 다시 실행해도 안전):
  1. 이 앱의 ComfyUI 에 MOSS-Image 기본 지원(노드·텍스트 인코더)이 있는지 확인
  2. 바꿀 파일을 app/_backup_moss_<날짜> 에 백업
  3. 앱 코드에 MOSS-Image 계열 추가 (models_config.json, workflows.py, loras.py, loras.js)
     설치 스크립트에 MOSS 모델 목록 추가 (models_manifest.json, download.py: 기본 설치에서는 받지 않는 '선택 모델')
  4. MOSS 모델 파일 다운로드 (Comfy-Org/MOSS-Image, 이어받기·sha256 검증, 약 15.5GB)

기존 Python·GPU 드라이버·다른 AI 앱은 건드리지 않고, 이 앱 폴더 안의 파일만 바꾼다.
"""
import json
import shutil
import socket
import sys
import time
from pathlib import Path

MARK = "MOSS-Image 추가 패치"

# ------------------------------------------------------------------ 추가할 내용
FAMILY = {
    "label": "MOSS-Image",
    "subtitle": "5B DiT, 그림 속 글자·레이아웃에 강함 (OpenMOSS, Comfy-Org 재패키징)",
    "license": "Apache-2.0 (MOSS-Image). 텍스트 인코더 Qwen3.5-9B 와 FLUX.2 VAE 는 각 원 저작자의 라이선스를 따릅니다",
    "text_encoder": "qwen3.5_9b_int8_convrot.safetensors",
    "vae": "flux2-vae.safetensors",
    "size_multiple": 16,
    "min_side": 512,
    "max_side": 2048,
    "max_pixels": 4194304,
    "prompt_hint": "자세한 자연어 문장 권장(영어가 가장 안정적). 그림 속에 넣을 글자는 큰따옴표로 감싸세요. 예: a cafe sign that says \"OPEN\"",
    "variants": {
        "sft": {
            "label": "SFT INT8 — 25스텝 (기본)",
            "unet": "moss_image_sft_int8_convrot.safetensors",
            "steps": 25,
            "steps_min": 8,
            "steps_max": 60,
            "cfg": 2.5,
            "cfg_min": 1.0,
            "cfg_max": 6.0,
            "sampler": "er_sde",
            "scheduler": "simple",
            "shift": 5.0,
            "negative_note": "CFG 가 1 보다 크면 네거티브 프롬프트가 적용됩니다. 공식 기본값은 빈 네거티브입니다."
        }
    },
    "modes": {
        "t2i": {"supported": True, "label": "텍스트→이미지"},
        "img2img": {"supported": True, "label": "일반 이미지 변환 (denoise)",
                    "note": "VAE 인코딩 + denoise 일반 확산 방식입니다. MOSS 공식 편집 기능은 아닙니다."},
        "edit": {"supported": False, "label": "지시문 편집",
                 "reason": "MOSS-Image 편집은 별도 편집 LoRA 가 필요해 이 앱에서는 아직 지원하지 않습니다."},
        "reference": {"supported": False, "label": "참조 생성",
                      "reason": "MOSS-Image 는 참조 이미지 생성을 공개하지 않았습니다."}
    },
    "presets": {
        "default": {"variant": "sft", "megapixels": 1.0},
        "lowmem": {"variant": "sft", "megapixels": 0.6},
        "high": {"variant": "sft", "megapixels": 2.0}
    }
}

MANIFEST_FILES = [
    {"model": "moss", "optional": True, "role": "확산 모델 (MOSS-Image SFT INT8 ConvRot, 약 5.4GB)",
     "repo": "Comfy-Org/MOSS-Image", "path": "diffusion_models/moss_image_sft_int8_convrot.safetensors",
     "dest_dir": "diffusion_models"},
    {"model": "moss", "optional": True, "role": "텍스트 인코더 (Qwen3.5 9B INT8 ConvRot, 약 9.8GB)",
     "repo": "Comfy-Org/MOSS-Image", "path": "text_encoders/qwen3.5_9b_int8_convrot.safetensors",
     "dest_dir": "text_encoders"},
    {"model": "moss", "optional": True, "role": "VAE (FLUX.2 VAE, 약 336MB)",
     "repo": "Comfy-Org/MOSS-Image", "path": "vae/flux2-vae.safetensors", "dest_dir": "vae"},
]

BUILD_MOSS = '''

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
'''


class PatchError(RuntimeError):
    pass


def _sub(text, old, new, where):
    if text.count(old) != 1:
        raise PatchError(f"{where}: 고칠 위치를 찾지 못했습니다. 이 패치와 맞지 않는 버전일 수 있어요.")
    return text.replace(old, new)


def _dump_like(orig, data):
    """원래 파일과 같은 들여쓰기·끝 줄바꿈으로 다시 쓴다(바뀐 부분만 diff 에 보이게)."""
    import json as _j
    src = _j.loads(orig)
    ind = next((i for i in (1, 2, 4) if _j.dumps(src, ensure_ascii=False, indent=i) == orig.rstrip("\n")), 2)
    return _j.dumps(data, ensure_ascii=False, indent=ind) + ("\n" if orig.endswith("\n") else "")


# ------------------------------------------------------------------ 파일별 변경 (텍스트 → 텍스트)
def patch_models_config(text):
    cfg = json.loads(text)
    if "moss" in cfg["families"]:
        return text
    cfg["families"]["moss"] = FAMILY
    return _dump_like(text, cfg)


def patch_workflows(text):
    if "def build_moss(" in text:
        return text
    text = _sub(text, '"qwen21": "Qwen-Image 2.1", "sdxl"', '"qwen21": "Qwen-Image 2.1", "moss": "MOSS-Image", "sdxl"', "workflows.py 모델 이름표")
    text = _sub(text, '''    if fam == "qwen21":
        return build_qwen21(q, ref_files)
    raise ParamError("알 수 없는 모델")''', '''    if fam == "qwen21":
        return build_qwen21(q, ref_files)
    if fam == "moss":
        return build_moss(q, ref_files)
    raise ParamError("알 수 없는 모델")''', "workflows.py 모델 분기")
    anchor = "\n\n# ------------------------------------------------------------------ 선택 기능: 프롬프트 번역·보강"
    text = _sub(text, anchor, BUILD_MOSS.rstrip("\n") + anchor, "workflows.py 생성 함수 위치")
    return text


def patch_loras_py(text):
    if '"moss"' in text:
        return text
    text = _sub(text, 'FAMILIES = ("anima", "krea2", "qwen21")', 'FAMILIES = ("anima", "krea2", "qwen21", "moss")', "loras.py 모델 목록")
    text = _sub(text, '''    if "anima" in text or "cosmos" in text:
        return "anima"
''', '''    if "anima" in text or "cosmos" in text:
        return "anima"
    if "moss" in text:
        return "moss"
''', "loras.py 기반 모델 추정")
    return text


def patch_loras_js(text):
    if "moss:" in text:
        return text
    return _sub(text, 'qwen21: "Qwen-Image 2.1", sdxl:', 'qwen21: "Qwen-Image 2.1", moss: "MOSS-Image", sdxl:', "loras.js 모델 이름표")


def patch_manifest(text):
    m = json.loads(text)
    have = {(x["repo"], x["path"]) for x in m["files"]}
    add = [x for x in MANIFEST_FILES if (x["repo"], x["path"]) not in have]
    if not add:
        return text
    m["files"] += add
    return _dump_like(text, m)


def patch_download(text):
    if 'item.get("optional")' in text:
        return text
    return _sub(text, '''        if only_models and item["model"] not in only_models:
            continue
''', '''        if only_models and item["model"] not in only_models:
            continue
        if item.get("optional") and not (only_models and item["model"] in only_models):
            continue  # 선택 모델(예: MOSS)은 이름을 지정했을 때만 받는다
''', "download.py 선택 모델")


TARGETS = [
    ("app/models_config.json", patch_models_config),
    ("app/workflows.py", patch_workflows),
    ("app/loras.py", patch_loras_py),
    ("app/static/loras.js", patch_loras_js),
    ("setup/models_manifest.json", patch_manifest),
    ("setup/download.py", patch_download),
]


def apply_source(root: Path):
    """root 아래 앱 파일에 MOSS 변경을 적용. 하나라도 위치를 못 찾으면 아무것도 쓰지 않는다."""
    new = {}
    for rel, fn in TARGETS:
        p = root / rel
        if not p.exists():
            raise PatchError(f"{rel} 파일이 없습니다. 로컬 이미지 스튜디오 폴더가 맞는지 확인하세요.")
        old = p.read_text(encoding="utf-8")
        out = fn(old)
        if out != old:
            new[rel] = out
    return new


# ------------------------------------------------------------------ 실행
def find_root():
    here = Path(__file__).resolve().parent
    for c in (here, *here.parents):
        if (c / "실행.bat").exists() and (c / "app" / "workflows.py").exists():
            return c
    raise PatchError("로컬 이미지 스튜디오 폴더를 찾지 못했습니다. 이 패치 폴더를 LocalImageStudio 폴더 안에 넣고 실행하세요.")


def app_running(port=7865):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    root = find_root()
    print(f"[{MARK}] 앱 폴더: {root}")
    if app_running():
        raise PatchError("로컬 이미지 스튜디오가 켜져 있어요. 앱(검은 창)을 닫은 뒤 다시 실행해 주세요.")
    comfy = root / "comfyui"
    need = [comfy / "comfy" / "ldm" / "moss_image" / "model.py", comfy / "comfy" / "text_encoders" / "moss_image.py"]
    if not all(p.exists() for p in need):
        raise PatchError("이 앱의 ComfyUI 에 MOSS-Image 지원이 없습니다(2026년 10월 이후 버전 필요). "
                         "설치.bat 으로 엔진을 최신으로 다시 설치한 뒤 이 패치를 실행해 주세요.")
    print("[1/3] ComfyUI MOSS-Image 지원 확인: 있음")

    new = apply_source(root)
    if new:
        bak = root / "app" / time.strftime("_backup_moss_%Y%m%d_%H%M%S")
        for rel in new:
            dst = bak / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, dst)
        for rel, text in new.items():
            (root / rel).write_text(text, encoding="utf-8")
        print(f"[2/3] 앱에 MOSS-Image 추가: {', '.join(new)}  (바꾸기 전 파일: {bak})")
    else:
        print("[2/3] 앱에는 이미 MOSS-Image 가 들어 있어요 — 건너뜀")

    print("[3/3] MOSS 모델 다운로드 (약 15.5GB, 끊기면 이 패치를 다시 실행하면 이어받기)")
    sys.path.insert(0, str(root / "setup"))
    import download  # noqa: E402  (패치가 고친 download.py 를 불러온다)
    reuse = [Path.home() / "Documents" / "ComfyUI" / "models"]
    res = download.process_manifest(root / "setup" / "models_manifest.json", ["moss"], reuse_dirs=reuse)
    ok = [r for r in res if r.get("status") in ("downloaded", "already_present", "reused_copy")]
    bad = [r for r in res if r not in ok]
    for r in res:
        print(f"   - {r['file']}: {r.get('status')} {r.get('error', '')}")
    if bad or not res:
        raise PatchError("모델 파일 일부를 받지 못했어요. 인터넷 연결을 확인하고 패치를 다시 실행하면 이어서 받아요.")
    print(f"\n[완료] MOSS-Image 를 추가했어요. 앱을 켜면 모델 목록에 'MOSS-Image' 가 보여요.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PatchError as e:
        print(f"\n[중단] {e}")
        sys.exit(2)
