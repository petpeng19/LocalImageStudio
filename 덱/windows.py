import ctypes as ct
from ctypes import wintypes
import os
import subprocess
import sys
import winreg
from pathlib import Path

user32 = ct.windll.user32
user32.RegisterHotKey.argtypes = (wintypes.HWND, ct.c_int, wintypes.UINT, wintypes.UINT)
user32.UnregisterHotKey.argtypes = (wintypes.HWND, ct.c_int)
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ct.c_int, ct.c_int,
                                ct.c_int, ct.c_int, wintypes.UINT)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
shell32 = ct.windll.shell32
shell32.ShellExecuteW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.LPCWSTR, wintypes.LPCWSTR, ct.c_int)
shell32.ShellExecuteW.restype = wintypes.HINSTANCE
user32.SendMessageTimeoutW.argtypes = (ct.c_void_p, ct.c_uint, ct.c_size_t, ct.c_ssize_t,
                                       ct.c_uint, ct.c_uint, ct.POINTER(ct.c_size_t))
MODIFIERS = {"alt": (1, 0x12), "ctrl": (2, 0x11), "shift": (4, 0x10), "win": (8, 0x5B)}
TASK = "LocalStudioDeck"   # 원본 ComfyDeck 시작 작업과 겹치지 않게
KEYS = {"space": 32, "enter": 13, "esc": 27, "tab": 9, "left": 37, "up": 38,
        "right": 39, "down": 40, "delete": 46, **{f"f{i}": 111 + i for i in range(1, 25)}}


def place_dialog(handle, pinned):
    # Apply the native z-order after Qt creates the dialog HWND.
    user32.SetWindowPos(handle, -1 if pinned else -2, 0, 0, 0, 0, 0x13)


def keys(spec):
    *mods, key = [part.strip().lower() for part in spec.split("+")]
    if len(key) == 1 and key.isascii() and key.isalnum():
        code = ord(key.upper())
    else:
        code = KEYS.get(key)
    if not code or any(mod not in MODIFIERS for mod in mods) or len(set(mods)) != len(mods):
        raise ValueError("단축키 형식 예시 · Ctrl+Alt+D")
    return [MODIFIERS[mod] for mod in mods], code


def press(spec):
    mods, key = keys(spec)
    codes = [code for _, code in mods] + [key]
    for code in codes:
        user32.keybd_event(code, 0, 0, 0)
    for code in reversed(codes):
        user32.keybd_event(code, 0, 2, 0)


def launch(path, kind="", args=()):
    file = Path(path).expanduser().resolve(strict=True)
    if kind == "python":
        interpreter = sys.executable if not getattr(sys, "frozen", False) else "pyw"
        subprocess.Popen([interpreter, str(file), *args], cwd=file.parent)
    elif file.suffix.lower() in {".bat", ".cmd"} or not args:
        os.startfile(file, cwd=str(file.parent))
    else:
        subprocess.Popen([str(file), *args], cwd=file.parent)


def app_command():
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [str(Path(sys.executable).with_name("pythonw.exe")), str(Path(__file__).with_name("main.py"))]


def elevate():
    if shell32.IsUserAnAdmin():
        return False
    executable, *args = app_command()
    result = shell32.ShellExecuteW(None, "runas", executable,
                                   subprocess.list2cmdline([*args, *sys.argv[1:]]), None, 1)
    if (result or 0) <= 32:
        raise OSError("관리자 권한으로 시작하려면 Windows UAC 요청을 승인하세요.")
    return True


def startup(enabled):
    task = ["schtasks.exe"]
    if enabled:
        task.extend(["/create", "/f", "/tn", TASK, "/sc", "onlogon", "/rl", "limited",
                     "/ru", os.environ["USERDOMAIN"] + "\\" + os.environ["USERNAME"], "/it",
                     "/tr", subprocess.list2cmdline(app_command())])
        subprocess.run(task, check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        task.extend(["/delete", "/f", "/tn", TASK])
        subprocess.run(task, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    remove_legacy_startup()


def remove_legacy_startup():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                        0, winreg.KEY_SET_VALUE) as key:
        try:
            winreg.DeleteValue(key, TASK)
        except FileNotFoundError:
            pass


def audio(value=None):
    from pycaw.pycaw import AudioUtilities
    endpoint = AudioUtilities.GetSpeakers().EndpointVolume
    if value == "mute":
        endpoint.SetMute(not endpoint.GetMute(), None)
    elif value is not None:
        endpoint.SetMasterVolumeLevelScalar(value / 100, None)
    return round(endpoint.GetMasterVolumeLevelScalar() * 100)


def microphone(device_name, *, toggle=False):
    from comtypes import COMError
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    try:
        if device_name:
            devices = AudioUtilities.GetAllDevices(EDataFlow.eCapture.value, DEVICE_STATE.ACTIVE.value)
            device = next((device for device in devices if device_name.casefold() in device.FriendlyName.casefold()), None)
        else:
            device = AudioUtilities.GetMicrophone()
            if device is not None and not hasattr(device, "EndpointVolume"):
                device = AudioUtilities.CreateDevice(device)   # 새 pycaw 는 날 장치를 돌려준다
        if device is None:
            raise ValueError(f"Windows에서 사용할 수 있는 마이크를 찾지 못했습니다. ({device_name or '기본 마이크'})")
        endpoint = device.EndpointVolume
        if toggle:
            endpoint.SetMute(not endpoint.GetMute(), None)
        return bool(endpoint.GetMute())
    except COMError as error:
        raise OSError("Windows 마이크 상태를 읽거나 변경할 수 없습니다.") from error


def system(action):
    if action in {"shutdown", "restart"}:
        subprocess.Popen(["shutdown.exe", "/s" if action == "shutdown" else "/r", "/t", "0"],
                         creationflags=subprocess.CREATE_NO_WINDOW)
    elif action == "screen":
        user32.SendMessageTimeoutW(0xFFFF, 0x0112, 0xF170, 2, 2, 100, None)
    elif action == "capture":
        press("Win+Shift+S")
    elif action == "mute":
        audio("mute")
    else:
        raise ValueError("알 수 없는 시스템 동작")
