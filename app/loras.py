# -*- coding: utf-8 -*-
"""사용자 LoRA 목록·정보.

- models/loras 아래(하위 폴더 포함)의 .safetensors 를 LoRA 로 본다. 앱이 내부에서 쓰는 LoRA(캐릭터 참조 어댑터,
  Krea 스타일 참조)는 목록에서 뺀다.
- 파일 머리(safetensors 헤더)만 읽어 학습 메타데이터(트리거 후보·기반 모델)와 키 이름으로 어느 모델용인지 어림한다.
  가중치 자체는 읽지 않는다.
- 사용자가 고친 모델 구분·트리거·기본 가중치는 data/loras.json 에 저장한다.
"""
import json
import os
import re
import threading
from pathlib import Path

from lis_paths import DATA_DIR, MODELS_DIR

LORA_DIR = MODELS_DIR / "loras"
META_FILE = DATA_DIR / "loras.json"
SYSTEM = {"anima_ref_adapter_v2_r64.safetensors", "krea2_style_reference.safetensors"}
FAMILIES = ("anima", "krea2", "qwen21", "moss")
_lock = threading.Lock()
_cache = {}  # rel -> (mtime, size, info)


def _rel(p: Path) -> str:
    return p.relative_to(LORA_DIR).as_posix()


def _read_header(path: Path):
    with open(path, "rb") as f:
        n = int.from_bytes(f.read(8), "little")
        if n <= 0 or n > 100 * 1024 * 1024:
            raise ValueError("safetensors 헤더 크기가 이상합니다")
        return json.loads(f.read(n).decode("utf-8", "replace"))


def _guess_family(meta: dict, keys):
    """기반 모델 어림. 확실하지 않으면 None."""
    text = " ".join(str(meta.get(k, "")) for k in
                    ("ss_base_model_version", "modelspec.architecture", "ss_sd_model_name", "base_model",
                     "ss_network_args", "modelspec.title")).lower()
    if "anima" in text or "cosmos" in text:
        return "anima"
    if "moss" in text:
        return "moss"
    if "qwen" in text:
        return "qwen21"
    if "krea" in text:
        return "krea2"
    ks = " ".join(keys[:400]).lower()
    if "llm_adapter" in ks or "adaln_modulation" in ks or "x_embedder.proj" in ks:
        return "anima"
    if "img_mlp" in ks and "txt_mlp" in ks:
        return "qwen21"
    if re.search(r"(lora_unet_|lora_te\d?_|input_blocks|down_blocks)", ks):
        return "sdxl"  # SD1.5/SDXL 용: 이 앱의 모델과 맞지 않음
    return None


def _triggers(meta: dict, limit=8):
    out = []
    for k in ("ss_trigger_words", "trigger_words", "modelspec.trigger_phrase", "ss_activation_text"):
        v = meta.get(k)
        if v:
            out += [t.strip() for t in re.split(r"[,\n]", str(v)) if t.strip()]
    tf = meta.get("ss_tag_frequency")
    if tf:
        try:
            freq = {}
            for d in (json.loads(tf) if isinstance(tf, str) else tf).values():
                for t, c in d.items():
                    freq[t.strip()] = freq.get(t.strip(), 0) + int(c)
            out += [t for t, _ in sorted(freq.items(), key=lambda x: -x[1])[:limit]]
        except Exception:
            pass
    return list(dict.fromkeys(t for t in out if t))[:limit]


def _info(path: Path):
    st = path.stat()
    rel = _rel(path)
    c = _cache.get(rel)
    if c and c[0] == st.st_mtime and c[1] == st.st_size:
        return c[2]
    info = {"file": rel, "name": path.stem, "size": st.st_size, "guess": None, "tags": [], "error": None}
    try:
        h = _read_header(path)
        meta = h.pop("__metadata__", {}) or {}
        info["guess"] = _guess_family(meta, list(h.keys()))
        info["tags"] = _triggers(meta)
        info["title"] = meta.get("modelspec.title") or meta.get("ss_output_name") or None
        info["rank"] = meta.get("ss_network_dim") or None
    except Exception as e:
        info["error"] = f"파일 머리를 읽지 못했습니다: {e}"
    _cache[rel] = (st.st_mtime, st.st_size, info)
    return info


def load_meta():
    try:
        return json.loads(META_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_meta(file, **fields):
    with _lock:
        m = load_meta()
        cur = m.get(file, {})
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        m[file] = cur
        tmp = META_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, META_FILE)
        return cur


def list_loras():
    LORA_DIR.mkdir(parents=True, exist_ok=True)
    meta = load_meta()
    out = []
    for p in sorted(LORA_DIR.rglob("*.safetensors"), key=lambda x: x.as_posix().lower()):
        if p.name in SYSTEM:
            continue
        i = dict(_info(p))
        m = meta.get(i["file"], {})
        i["family"] = m.get("family") or (i["guess"] if i["guess"] in FAMILIES or i["guess"] == "sdxl" else None)
        i["family_set"] = bool(m.get("family"))
        i["trigger"] = m.get("trigger", "")
        i["weight"] = m.get("weight", 1.0)
        out.append(i)
    return {"dir": str(LORA_DIR), "items": out}


def resolve(file):
    """요청에 온 LoRA 이름을 실제 파일(models/loras 아래)로. 폴더 밖·없는 파일은 None."""
    if not file:
        return None
    rel = str(file).replace("\\", "/").lstrip("/")
    p = (LORA_DIR / rel).resolve()
    try:
        p.relative_to(LORA_DIR.resolve())
    except ValueError:
        return None
    if p.suffix.lower() != ".safetensors" or not p.is_file():
        return None
    return p


def family_of(file):
    p = resolve(file)
    if not p:
        return None
    m = load_meta().get(_rel(p), {})
    return m.get("family") or _info(p).get("guess")
