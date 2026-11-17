# -*- coding: utf-8 -*-
"""설치된 PyTorch 로 실제 사용 가능한 GPU 연산 백엔드를 시험한다. 결과: diag/gpu_check.json"""
import json
import sys
import time
import traceback
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "diag" / "gpu_check.json"


def main():
    r = {"python": sys.version}
    try:
        import torch
    except Exception as e:
        r["torch_import_error"] = repr(e)
        OUT.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 1
    r["torch"] = torch.__version__
    r["torch_cuda_build"] = torch.version.cuda
    r["cudnn"] = torch.backends.cudnn.version() if torch.backends.cudnn.is_available() else None
    r["cuda_available"] = torch.cuda.is_available()
    if not r["cuda_available"]:
        OUT.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 2
    devs = []
    for i in range(torch.cuda.device_count()):
        p = torch.cuda.get_device_properties(i)
        free, total = torch.cuda.mem_get_info(i)
        devs.append({"index": i, "name": p.name, "capability": f"{p.major}.{p.minor}",
                     "total_memory_bytes": p.total_memory, "sm_count": p.multi_processor_count,
                     "mem_get_info_free": free, "mem_get_info_total": total})
    r["devices"] = devs
    r["bf16_supported"] = torch.cuda.is_bf16_supported()
    dev = "cuda:0"
    tests = {}

    def t(name, fn):
        try:
            t0 = time.perf_counter()
            val = fn()
            torch.cuda.synchronize()
            tests[name] = {"ok": True, "sec": round(time.perf_counter() - t0, 4), "info": val}
        except Exception as e:
            tests[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}

    def bf16_matmul():
        a = torch.randn(4096, 4096, device=dev, dtype=torch.bfloat16)
        b = torch.randn(4096, 4096, device=dev, dtype=torch.bfloat16)
        for _ in range(3):
            a @ b
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        n = 20
        for _ in range(n):
            a @ b
        torch.cuda.synchronize()
        dt = time.perf_counter() - t0
        return {"tflops": round(2 * 4096 ** 3 * n / dt / 1e12, 1)}

    def fp8_scaled_mm():
        a = torch.randn(256, 256, device=dev).to(torch.float8_e4m3fn)
        b = torch.randn(256, 256, device=dev).to(torch.float8_e4m3fn).t()
        one = torch.tensor(1.0, device=dev)
        out = torch._scaled_mm(a, b, scale_a=one, scale_b=one, out_dtype=torch.bfloat16)
        return {"shape": list(out.shape)}

    def int8_mm():
        a = torch.randint(-128, 127, (256, 256), dtype=torch.int8, device=dev)
        b = torch.randint(-128, 127, (256, 256), dtype=torch.int8, device=dev)
        out = torch._int_mm(a, b)
        return {"dtype": str(out.dtype)}

    def sdpa():
        import torch.nn.functional as F
        q = torch.randn(1, 24, 4096, 128, device=dev, dtype=torch.bfloat16)
        out = F.scaled_dot_product_attention(q, q, q)
        return {"flash_enabled": torch.backends.cuda.flash_sdp_enabled(),
                "mem_efficient_enabled": torch.backends.cuda.mem_efficient_sdp_enabled(),
                "shape": list(out.shape)}

    def triton_kernel():
        import triton
        import triton.language as tl

        @triton.jit
        def add_kernel(x_ptr, y_ptr, o_ptr, n, BLOCK: tl.constexpr):
            pid = tl.program_id(0)
            offs = pid * BLOCK + tl.arange(0, BLOCK)
            mask = offs < n
            tl.store(o_ptr + offs, tl.load(x_ptr + offs, mask=mask) + tl.load(y_ptr + offs, mask=mask),
                     mask=mask)

        x = torch.randn(4096, device=dev)
        y = torch.randn(4096, device=dev)
        o = torch.empty_like(x)
        add_kernel[(4,)](x, y, o, 4096, BLOCK=1024)
        torch.cuda.synchronize()
        return {"triton": triton.__version__, "max_err": float((o - (x + y)).abs().max())}

    t("bf16_matmul_4096", bf16_matmul)
    t("fp8_e4m3_scaled_mm", fp8_scaled_mm)
    t("int8_int_mm", int8_mm)
    t("sdpa_bf16", sdpa)
    t("triton_kernel", triton_kernel)
    r["tests"] = tests
    r["peak_allocated_bytes"] = torch.cuda.max_memory_allocated()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(3)
