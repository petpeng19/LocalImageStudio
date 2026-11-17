# -*- coding: utf-8 -*-
"""PC 사양·기존 환경 조사. 결과: diag/system_report.json, diag/system_report.md

공유 GPU 메모리는 전용 VRAM 과 따로 기록하며 합산하지 않는다.
"""
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lis_common import (DIAG_DIR, ROOT, decode_bytes, human, is_windows, log, powershell_json, run,
                        write_json)


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def memory_status():
    if not is_windows():
        return {}
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return {
        "ram_total_bytes": m.ullTotalPhys,
        "ram_available_bytes": m.ullAvailPhys,
        "memory_load_percent": m.dwMemoryLoad,
        # TotalPageFile = 커밋 한도(물리 RAM + 페이지 파일), AvailPageFile = 남은 커밋 여유
        "commit_limit_bytes": m.ullTotalPageFile,
        "commit_available_bytes": m.ullAvailPageFile,
    }


def registry_values():
    info = {}
    if not is_windows():
        return info
    import winreg
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
        for name in ("ProductName", "DisplayVersion", "CurrentBuild", "UBR", "EditionID"):
            try:
                info[name] = winreg.QueryValueEx(k, name)[0]
            except OSError:
                pass
    except OSError:
        pass
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        info["CPU"] = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        pass
    # 디스플레이 어댑터별 전용 메모리(64비트 값) - Win32_VideoController.AdapterRAM 은 4GB 에서 잘림
    adapters = []
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            if not sub.isdigit():
                continue
            try:
                k = winreg.OpenKey(root, sub)
                a = {"key": sub}
                for name in ("DriverDesc", "DriverVersion", "HardwareInformation.qwMemorySize",
                             "HardwareInformation.MemorySize", "MatchingDeviceId"):
                    try:
                        v = winreg.QueryValueEx(k, name)[0]
                        if isinstance(v, bytes):
                            v = int.from_bytes(v[:8], "little")
                        a[name] = v
                    except OSError:
                        pass
                if "DriverDesc" in a:
                    adapters.append(a)
            except OSError:
                pass
    except OSError:
        pass
    info["display_adapters_registry"] = adapters
    return info


def nvidia_smi():
    out = {}
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    rc, txt = run([exe, "--query-gpu=index,name,uuid,memory.total,memory.used,memory.free,"
                   "driver_version,pci.bus_id,compute_cap,pstate,temperature.gpu,power.limit",
                   "--format=csv,noheader,nounits"], timeout=60, log_name="sysinfo_raw")
    out["query_rc"] = rc
    gpus = []
    if rc == 0:
        keys = ["index", "name", "uuid", "memory_total_mib", "memory_used_mib", "memory_free_mib",
                "driver_version", "pci_bus_id", "compute_cap", "pstate", "temperature_c",
                "power_limit_w"]
        for line in txt.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= len(keys):
                gpus.append(dict(zip(keys, parts)))
    out["gpus"] = gpus
    rc2, txt2 = run([exe], timeout=60, log_name="sysinfo_raw")
    out["summary_text"] = txt2[:4000]
    for line in txt2.splitlines():
        if "CUDA Version" in line:
            out["driver_cuda_version"] = line.split("CUDA Version:")[-1].strip(" |")
    return out


def dxdiag():
    """dxdiag 로 전용/공유 메모리 확인(지역화된 라벨 모두 처리)."""
    if not is_windows():
        return {}
    tmp = Path(tempfile.gettempdir()) / "lis_dxdiag.txt"
    try:
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass
    try:
        subprocess.run(["dxdiag", "/whql:off", "/t", str(tmp)], timeout=120)
    except Exception as e:
        return {"error": repr(e)}
    for _ in range(60):
        if tmp.exists() and tmp.stat().st_size > 1000:
            break
        time.sleep(1)
    if not tmp.exists():
        return {"error": "dxdiag 출력 없음"}
    time.sleep(1)
    text = decode_bytes(tmp.read_bytes())
    (DIAG_DIR / "dxdiag.txt").write_text(text, encoding="utf-8")
    devices = []
    cur = None
    labels = {
        "card": ("Card name:", "카드 이름:"),
        "dedicated": ("Dedicated Memory:", "전용 메모리:"),
        "shared": ("Shared Memory:", "공유 메모리:"),
        "display_mem": ("Display Memory:", "디스플레이 메모리:"),
        "driver_version": ("Driver Version:", "드라이버 버전:"),
    }
    for raw in text.splitlines():
        line = raw.strip()
        for key, labs in labels.items():
            for lab in labs:
                if line.startswith(lab):
                    val = line[len(lab):].strip()
                    if key == "card":
                        cur = {"card": val}
                        devices.append(cur)
                    elif cur is not None and key not in cur:
                        cur[key] = val
    return {"display_devices": devices}


def ps_info():
    data = {}
    data["video_controllers"] = powershell_json(
        "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,DriverDate,"
        "AdapterRAM,PNPDeviceID,Status,VideoProcessor | ConvertTo-Json -Depth 3")
    data["pnp_display"] = powershell_json(
        "Get-PnpDevice -Class Display | Select-Object FriendlyName,Status,Present,InstanceId | "
        "ConvertTo-Json -Depth 3")
    data["physical_disks"] = powershell_json(
        "Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,MediaType,BusType,Size,HealthStatus |"
        " ConvertTo-Json -Depth 3")
    data["partitions"] = powershell_json(
        "Get-Partition | Where-Object DriveLetter | Select-Object DiskNumber,DriveLetter,Size | "
        "ConvertTo-Json -Depth 3")
    data["volumes"] = powershell_json(
        "Get-Volume | Where-Object DriveLetter | Select-Object DriveLetter,FileSystemLabel,FileSystem,"
        "DriveType,Size,SizeRemaining | ConvertTo-Json -Depth 3")
    data["pagefile_usage"] = powershell_json(
        "Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize,CurrentUsage,"
        "PeakUsage | ConvertTo-Json -Depth 3")
    data["pagefile_setting"] = powershell_json(
        "Get-CimInstance Win32_PageFileSetting | Select-Object Name,InitialSize,MaximumSize | "
        "ConvertTo-Json -Depth 3")
    data["computer_system"] = powershell_json(
        "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,"
        "AutomaticManagedPagefile,TotalPhysicalMemory,NumberOfLogicalProcessors,"
        "NumberOfProcessors | ConvertTo-Json -Depth 3")
    data["processor"] = powershell_json(
        "Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,"
        "NumberOfLogicalProcessors,MaxClockSpeed | ConvertTo-Json -Depth 3")
    data["memory_modules"] = powershell_json(
        "Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,Speed,ConfiguredClockSpeed,"
        "Manufacturer,PartNumber | ConvertTo-Json -Depth 3")
    data["hags"] = powershell_json(
        "Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\GraphicsDrivers' | "
        "Select-Object HwSchMode | ConvertTo-Json")
    return data


def dir_size(path, limit_files=200000):
    total = 0
    n = 0
    for dp, dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
            n += 1
            if n > limit_files:
                return total, n, True
    return total, n, False


def list_model_files(path, exts=(".safetensors", ".ckpt", ".pt", ".pth", ".gguf", ".bin")):
    out = []
    p = Path(path)
    if not p.exists():
        return out
    for dp, dn, fn in os.walk(p):
        for f in fn:
            if f.lower().endswith(exts):
                fp = Path(dp) / f
                try:
                    out.append({"path": str(fp), "size": fp.stat().st_size})
                except OSError:
                    pass
    return out


def existing_env():
    home = Path.home()
    env = {}
    rc, txt = run(["where", "python"], timeout=20, log_name="sysinfo_raw")
    env["where_python"] = txt.strip().splitlines() if rc == 0 else []
    rc, txt = run(["py", "-0p"], timeout=20, log_name="sysinfo_raw")
    env["py_launcher"] = txt.strip().splitlines() if rc == 0 else []
    rc, txt = run(["where", "git"], timeout=20, log_name="sysinfo_raw")
    env["where_git"] = txt.strip().splitlines() if rc == 0 else []
    if rc == 0:
        _, v = run(["git", "--version"], timeout=20, log_name="sysinfo_raw")
        env["git_version"] = v.strip()
    known = {
        "comfyui_desktop_base": home / "Documents" / "ComfyUI",
        "comfyui_desktop_app": Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ComfyUI",
        "reforge": ROOT.parent / "stable-diffusion-webui-reForge",
        "hf_cache": home / ".cache" / "huggingface",
        "uv_cache": Path(os.environ.get("LOCALAPPDATA", "")) / "uv" / "cache",
        "pip_cache": Path(os.environ.get("LOCALAPPDATA", "")) / "pip" / "cache",
    }
    found = {}
    for k, p in known.items():
        item = {"path": str(p), "exists": p.exists()}
        if p.exists() and k in ("hf_cache", "uv_cache", "pip_cache"):
            size, n, trunc = dir_size(p)
            item.update({"size": size, "size_h": human(size), "files": n, "truncated": trunc})
        found[k] = item
    found["comfyui_desktop_models"] = list_model_files(home / "Documents" / "ComfyUI" / "models")
    found["reforge_models"] = list_model_files(ROOT.parent / "stable-diffusion-webui-reForge" / "models")
    found["hf_hub_entries"] = [d.name for d in (home / ".cache" / "huggingface" / "hub").glob("*")] \
        if (home / ".cache" / "huggingface" / "hub").exists() else []
    env["known_locations"] = found
    return env


def drives():
    out = []
    if not is_windows():
        return out
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        p = f"{letter}:\\"
        if os.path.exists(p):
            try:
                u = shutil.disk_usage(p)
                out.append({"drive": letter, "total": u.total, "free": u.free,
                            "total_h": human(u.total), "free_h": human(u.free)})
            except OSError:
                pass
    return out


def collect():
    log("PC 사양·기존 환경 조사 시작")
    rep = {"collected_at": time.strftime("%Y-%m-%d %H:%M:%S"), "platform": platform.platform(),
           "python_running_setup": sys.version}
    rep["registry"] = registry_values()
    rep["memory"] = memory_status()
    rep["nvidia_smi"] = nvidia_smi()
    rep["powershell"] = ps_info()
    rep["dxdiag"] = dxdiag()
    rep["drives"] = drives()
    rep["existing_env"] = existing_env()
    write_json(DIAG_DIR / "system_report.json", rep)
    md = render_md(rep)
    (DIAG_DIR / "system_report.md").write_text(md, encoding="utf-8")
    log("사양 조사 완료 → diag/system_report.md")
    print(md)
    return rep


def _aslist(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def render_md(r):
    reg = r.get("registry", {})
    mem = r.get("memory", {})
    ps = r.get("powershell", {})
    L = ["# PC 사양 조사 결과", "", f"조사 시각: {r.get('collected_at')}", ""]
    L.append("## 운영체제")
    pname = reg.get("ProductName") or ""
    try:
        if int(reg.get("CurrentBuild") or 0) >= 22000 and pname.startswith("Windows 10"):
            # Windows 11 도 레지스트리 ProductName 은 'Windows 10' 으로 남아 있어 빌드 번호로 판별
            pname = "Windows 11" + pname[len("Windows 10"):] + " (레지스트리 표기 'Windows 10', 빌드로 판별)"
    except ValueError:
        pass
    L.append(f"- {pname} / 에디션 {reg.get('EditionID', '')} / 버전 {reg.get('DisplayVersion')} / "
             f"빌드 {reg.get('CurrentBuild')}.{reg.get('UBR')}")
    L.append("## CPU")
    for p in _aslist(ps.get("processor")):
        L.append(f"- {p.get('Name')} / 코어 {p.get('NumberOfCores')} / 논리 프로세서 "
                 f"{p.get('NumberOfLogicalProcessors')} / 최대 {p.get('MaxClockSpeed')} MHz")
    L.append("## 메모리")
    L.append(f"- 물리 RAM 합계: {human(mem.get('ram_total_bytes'))}, 조사 시점 사용 가능: "
             f"{human(mem.get('ram_available_bytes'))}")
    L.append(f"- 커밋 한도(RAM+페이지 파일): {human(mem.get('commit_limit_bytes'))}, 남은 커밋 여유: "
             f"{human(mem.get('commit_available_bytes'))}")
    for m in _aslist(ps.get("memory_modules")):
        L.append(f"  - 모듈 {human(m.get('Capacity'))} {m.get('ConfiguredClockSpeed')} MT/s "
                 f"{(m.get('PartNumber') or '').strip()}")
    cs = ps.get("computer_system") or {}
    L.append(f"- 페이지 파일 자동 관리: {cs.get('AutomaticManagedPagefile')}")
    for p in _aslist(ps.get("pagefile_usage")):
        L.append(f"- 페이지 파일 {p.get('Name')}: 할당 {p.get('AllocatedBaseSize')} MB, 현재 사용 "
                 f"{p.get('CurrentUsage')} MB, 최대 {p.get('PeakUsage')} MB")
    L.append("## GPU")
    smi = r.get("nvidia_smi", {})
    for g in smi.get("gpus", []):
        L.append(f"- [{g.get('index')}] {g.get('name')} / 전용 VRAM {g.get('memory_total_mib')} MiB "
                 f"(사용 {g.get('memory_used_mib')} MiB, 여유 {g.get('memory_free_mib')} MiB) / 드라이버 "
                 f"{g.get('driver_version')} / Compute {g.get('compute_cap')} / {g.get('pci_bus_id')}")
    if smi.get("driver_cuda_version"):
        L.append(f"- 드라이버가 지원하는 최대 CUDA 버전: {smi.get('driver_cuda_version')}")
    L.append("- Windows 가 인식한 디스플레이 어댑터(레지스트리 전용 메모리):")
    for a in r.get("registry", {}).get("display_adapters_registry", []):
        L.append(f"  - {a.get('DriverDesc')} / 드라이버 {a.get('DriverVersion')} / 전용 메모리 "
                 f"{human(a.get('HardwareInformation.qwMemorySize') or a.get('HardwareInformation.MemorySize'))}")
    for d in r.get("dxdiag", {}).get("display_devices", []):
        L.append(f"  - dxdiag: {d.get('card')} / 전용 {d.get('dedicated')} / 공유 {d.get('shared')} "
                 f"(공유 메모리는 시스템 RAM 을 빌려 쓰는 것으로 전용 VRAM 과 합산하지 않음)")
    for p in _aslist(ps.get("pnp_display")):
        L.append(f"  - PnP 디스플레이 장치: {p.get('FriendlyName')} / 상태 {p.get('Status')}")
    hags = ps.get("hags") or {}
    L.append(f"- 하드웨어 가속 GPU 스케줄링(HwSchMode, 2=켜짐): {hags.get('HwSchMode')}")
    L.append("## 저장 장치")
    for d in _aslist(ps.get("physical_disks")):
        L.append(f"- 디스크 {d.get('DeviceId')}: {d.get('FriendlyName')} / {d.get('MediaType')} / "
                 f"{d.get('BusType')} / {human(d.get('Size'))}")
    for d in r.get("drives", []):
        L.append(f"- {d['drive']}: 전체 {d['total_h']}, 여유 {d['free_h']}")
    L.append("## 기존 환경")
    env = r.get("existing_env", {})
    L.append(f"- python 경로(where): {env.get('where_python')}")
    L.append(f"- py 런처: {env.get('py_launcher')}")
    L.append(f"- git: {env.get('git_version') or '없음'}")
    for k, v in env.get("known_locations", {}).items():
        if isinstance(v, dict):
            L.append(f"- {k}: {v.get('path')} 존재={v.get('exists')} {v.get('size_h', '')}")
        elif isinstance(v, list):
            L.append(f"- {k}: {len(v)}개" + (f" (예: {v[:5]})" if v else ""))
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    collect()
