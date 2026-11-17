"""LocalImageStudio: Anima 캐릭터별 따로 인코딩 (2026-11-16)

공통 프롬프트와 캐릭터 프롬프트를 각각 따로 텍스트 인코더(Qwen3)와 Anima LLM 어댑터에 통과시킨 뒤,
결과(DiT 가 읽는 문맥)를 이어 붙인다. ComfyUI 기본 ConditioningConcat 은 Anima 의 t5xxl_ids 를 이어 붙이지 않아
뒤 조각이 어댑터에서 빠지므로, 어댑터 출력 단계에서 직접 잇는다.
"""
import torch
import comfy.model_management as mm


class LISAnimaSeparateConcat:
    @classmethod
    def INPUT_TYPES(cls):
        opt = {f"char{i}": ("CONDITIONING",) for i in range(1, 7)}
        return {"required": {"model": ("MODEL",), "base": ("CONDITIONING",)}, "optional": opt}

    RETURN_TYPES = ("CONDITIONING",)
    FUNCTION = "run"
    CATEGORY = "LocalImageStudio"

    def run(self, model, base, **chars):
        mm.load_models_gpu([model])
        mb = model.model
        dm = mb.diffusion_model
        dev = mm.get_torch_device()
        dt = mb.get_dtype_inference() if hasattr(mb, "get_dtype_inference") else mb.get_dtype()

        def proc(c):
            cond, d = c[0][0], c[0][1]
            ids, w = d.get("t5xxl_ids"), d.get("t5xxl_weights")
            if ids is None or not hasattr(dm, "llm_adapter"):
                return cond.to(dev, dt)
            with torch.inference_mode():
                out = dm.llm_adapter(cond.to(dev, dt), ids.unsqueeze(0).to(dev))
                if w is not None:
                    out = out * w.unsqueeze(0).unsqueeze(-1).to(dev, dt)
            return out

        parts = [proc(base)] + [proc(chars[k]) for k in sorted(chars) if chars.get(k) is not None]
        ctx = torch.cat(parts, 1)
        if ctx.shape[1] < 512:
            ctx = torch.nn.functional.pad(ctx, (0, 0, 0, 512 - ctx.shape[1]))
        d = dict(base[0][1])
        d.pop("t5xxl_ids", None)
        d.pop("t5xxl_weights", None)
        d.pop("attention_mask", None)
        return ([[ctx.detach().cpu().clone(), d]],)


NODE_CLASS_MAPPINGS = {"LISAnimaSeparateConcat": LISAnimaSeparateConcat}
NODE_DISPLAY_NAME_MAPPINGS = {"LISAnimaSeparateConcat": "LIS Anima 캐릭터별 따로 인코딩"}
