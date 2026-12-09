# -*- coding: utf-8 -*-
"""Windows 전용 도구: 작업 개체(자식 프로세스 동반 종료), NVML GPU 메모리, 커밋 메모리."""
import ctypes
import os
import subprocess
import threading
import time

IS_WIN = os.name == "nt"


# ------------------------------------------------------------ Job Object
class _JobManager:
    """이 앱이 시작한 프로세스를 작업 개체에 묶어, 앱이 비정상 종료돼도 함께 종료되게 한다."""

    def __init__(self):
        self.job = None
        if not IS_WIN:
            return
        k32 = ctypes.windll.kernel32
        self.k32 = k32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        self.job = k32.CreateJobObjectW(None, None)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                        ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", ctypes.c_ulong),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", ctypes.c_ulong),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", ctypes.c_ulong),
                        ("SchedulingClass", ctypes.c_ulong)]

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        info = EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(ctypes.c_void_p(self.job), 9, ctypes.byref(info),
                                    ctypes.sizeof(info))

    def add(self, pid):
        if not self.job:
            return False
        PROCESS_ALL = 0x1F0FFF
        self.k32.OpenProcess.restype = ctypes.c_void_p
        h = self.k32.OpenProcess(PROCESS_ALL, False, pid)
        if not h:
            return False
        ok = self.k32.AssignProcessToJobObject(ctypes.c_void_p(self.job), ctypes.c_void_p(h))
        self.k32.CloseHandle(ctypes.c_void_p(h))
        return bool(ok)


JOB = _JobManager()


# ------------------------------------------------------------ memory
class PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t), ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t), ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t), ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t), ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t), ("HandleCount", ctypes.c_ulong),
                ("ProcessCount", ctypes.c_ulong), ("ThreadCount", ctypes.c_ulong)]


def system_memory():
    if not IS_WIN:
        try:
            import psutil
            vm = psutil.virtual_memory()
            return {"ram_total": vm.total, "ram_available": vm.available, "ram_used": vm.total - vm.available,
                    "commit_total": None, "commit_limit": None}
        except Exception:
            return {}
    pi = PERFORMANCE_INFORMATION()
    pi.cb = ctypes.sizeof(pi)
    ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb)
    ps = pi.PageSize
    return {"ram_total": pi.PhysicalTotal * ps, "ram_available": pi.PhysicalAvailable * ps,
            "ram_used": (pi.PhysicalTotal - pi.PhysicalAvailable) * ps,
            "commit_total": pi.CommitTotal * ps, "commit_limit": pi.CommitLimit * ps,
            "commit_peak": pi.CommitPeak * ps}


_KIDS = {"pid": None, "until": 0.0, "kids": []}   # 자식 프로세스 목록을 잠깐 기억해 둔다
KIDS_TTL = 10.0


def _children(p):
    """자식 프로세스 목록. children() 은 PC 의 모든 프로세스를 훑어서 느리다(2026-12-07 실측: 서버 CPU 의 약 30%).
    0.5초마다 재는 메모리 측정이 매번 훑지 않게 10초 동안 다시 쓴다."""
    now = time.monotonic()
    c = _KIDS
    if c["pid"] == p.pid and c["until"] > now:
        return c["kids"]
    kids = p.children(recursive=True)
    # 빈 목록은 기억하지 않는다(엔진이 막 켜져 자식이 아직 안 뜬 때를 10초 동안 믿지 않게)
    _KIDS.update(pid=p.pid, kids=kids, until=now + KIDS_TTL if kids else 0.0)
    return kids


def process_memory(pid):
    try:
        import psutil
        p = psutil.Process(pid)
        mi = p.memory_info()
        out = {"rss": mi.rss}
        if hasattr(mi, "private"):
            out["private"] = mi.private  # Windows: 커밋(전용 바이트)
        for c in _children(p):
            try:
                cm = c.memory_info()
                out["rss"] += cm.rss
                if hasattr(cm, "private"):
                    out["private"] = out.get("private", 0) + cm.private
            except Exception:
                _KIDS["until"] = 0.0   # 자식이 사라졌다: 다음에 다시 훑는다
        return out
    except Exception:
        return {}


# ------------------------------------------------------------ NVML
class _NVML:
    def __init__(self):
        self.ok = False
        self.lib = None
        self.handle = None
        self.lock = threading.Lock()
        if not IS_WIN:
            return
        for cand in ("nvml.dll", os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                              "nvml.dll"),
                     r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll"):
            try:
                self.lib = ctypes.CDLL(cand)
                break
            except OSError:
                continue
        if not self.lib:
            return
        try:
            if self.lib.nvmlInit_v2() != 0:
                return
            h = ctypes.c_void_p()
            if self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
                return
            self.handle = h
            self.ok = True
        except Exception:
            self.ok = False

    def memory(self):
        if not self.ok:
            return smi_memory()

        class MEM(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("used", ctypes.c_ulonglong)]

        class UTIL(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        m = MEM()
        u = UTIL()
        with self.lock:
            if self.lib.nvmlDeviceGetMemoryInfo(self.handle, ctypes.byref(m)) != 0:
                return smi_memory()
            self.lib.nvmlDeviceGetUtilizationRates(self.handle, ctypes.byref(u))
        return {"vram_total": m.total, "vram_used": m.used, "vram_free": m.free, "gpu_util": u.gpu,
                "source": "nvml"}


def smi_memory():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, timeout=10,
                             creationflags=0x08000000 if IS_WIN else 0).stdout.decode()
        t, u, f, g = [float(x) for x in out.strip().splitlines()[0].split(",")]
        mib = 1024 * 1024
        return {"vram_total": int(t * mib), "vram_used": int(u * mib), "vram_free": int(f * mib),
                "gpu_util": g, "source": "nvidia-smi"}
    except Exception:
        return {}


NVML = _NVML()


# 앱이 webbrowser.open 으로 띄운 브라우저는 앱 프로세스의 자식으로 잡히지만 앱이 아니라 사용자 브라우저다(인터넷 접속이 정상)
BROWSER_EXES = {"chrome.exe", "msedge.exe", "msedgewebview2.exe", "firefox.exe", "whale.exe", "brave.exe", "opera.exe",
                "vivaldi.exe", "iexplore.exe", "chrome", "firefox", "msedge"}


def external_connections(pids):
    """지정한 프로세스(와 자식)가 127.0.0.1/::1 이외의 주소에 연결한 내역을 돌려준다.
    앱이 연 웹 브라우저(자식으로 잡힘)는 앱의 통신이 아니므로 뺀다."""
    out = []
    try:
        import psutil
    except Exception:
        return None
    seen = set()
    for pid in pids:
        if not pid:
            continue
        try:
            p = psutil.Process(pid)
            procs = [p] + p.children(recursive=True)
        except Exception:
            continue
        for pr in procs:
            if pr.pid in seen:
                continue
            seen.add(pr.pid)
            try:
                name = (pr.name() or "").lower()
            except Exception:
                name = ""
            if name in BROWSER_EXES:
                continue
            try:
                conns = pr.net_connections(kind="inet")
            except Exception:
                continue
            for c in conns:
                if not c.raddr:
                    continue
                ip = c.raddr.ip
                if ip.startswith("127.") or ip in ("::1", "0.0.0.0", "::") or ip.startswith("::ffff:127."):
                    continue
                out.append({"pid": pr.pid, "name": name, "remote": f"{ip}:{c.raddr.port}", "status": c.status})
    return out


def pid_alive(pid):
    try:
        import psutil
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != "zombie"
    except Exception:
        return False


def pid_cmdline_contains(pid, needle):
    try:
        import psutil
        cl = " ".join(psutil.Process(pid).cmdline()).lower()
        return needle.lower() in cl
    except Exception:
        return False


def kill_tree(pid, timeout=10):
    try:
        import psutil
        p = psutil.Process(pid)
        procs = p.children(recursive=True) + [p]

        def _is_browser(x):
            try:
                return (x.name() or "").lower() in BROWSER_EXES
            except Exception:
                return False
        # 앱이 띄운 웹 브라우저(사용자가 계속 쓰는 창)는 앱 프로세스의 자식으로 잡혀도 끄지 않는다
        procs = [c for c in procs if c is p or not _is_browser(c)]
        for c in procs:
            try:
                c.terminate()
            except Exception:
                pass
        gone, alive = psutil.wait_procs(procs, timeout=timeout)
        for c in alive:
            try:
                c.kill()
            except Exception:
                pass
        return True
    except Exception:
        return False
