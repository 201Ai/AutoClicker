"""Small Win32 adapters. No keyboard hook or global keystroke recording."""
import ctypes as c
from ctypes import wintypes as w
import queue
import threading
import time

user = c.WinDLL("user32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.argtypes = (c.c_void_p, w.BOOL, w.LPCWSTR)
kernel.CreateMutexW.restype = w.HANDLE
kernel.CloseHandle.argtypes = (w.HANDLE,)
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
MODS = {"ctrl": 2, "alt": 1, "shift": 4, "win": 8}
SPECIAL = {"esc": 27, "space": 32, "insert": 45, "delete": 46, "home": 36,
           "end": 35, "page up": 33, "page down": 34, "pause": 19, "tab": 9,
           "enter": 13, "backspace": 8, "left": 37, "right": 39, "up": 38, "down": 40,
           **{f"f{i}": 111 + i for i in range(1, 25)}}
VK = {**SPECIAL, **{k: ord(k.upper()) for k in "abcdefghijklmnopqrstuvwxyz0123456789"}}


def instance():
    handle = kernel.CreateMutexW(None, False, r"Local\AutoClicker.201Ai")
    error = c.get_last_error()
    if not handle:
        raise c.WinError(error)
    if error == 183:
        kernel.CloseHandle(handle)
        return None
    return handle


def dpi_aware():
    # Use the same physical desktop coordinates in Tk, Win32 and PyAutoGUI.
    try:
        if user.SetProcessDpiAwarenessContext(c.c_void_p(-4)):
            return
    except AttributeError:
        pass
    user.SetProcessDPIAware()


def monitors():
    result = []
    callback = c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)

    @callback
    def collect(handle, dc, rect, extra):
        r = rect.contents
        x, y = w.UINT(96), w.UINT(96)
        try:
            c.windll.shcore.GetDpiForMonitor(w.HANDLE(handle), 0, c.byref(x), c.byref(y))
        except (OSError, AttributeError):
            pass
        result.append((r.left, r.top, r.right, r.bottom, x.value, y.value))
        return True

    if not user.EnumDisplayMonitors(None, None, collect, 0) or not result:
        raise OSError("无法获取显示器布局")
    return tuple(sorted(result))


def key_code(text):
    *mods, key = [s.strip() for s in text.lower().split("+")]
    if key not in VK or len(set(mods)) != len(mods) or not set(mods) <= MODS.keys():
        raise ValueError("请选择一个功能键或有效的组合键")
    if not mods and len(key) == 1:
        raise ValueError("字母或数字需搭配 Ctrl、Alt、Shift 或 Win 使用")
    return sum(MODS[m] for m in mods), VK[key]


def key_name(code):
    mods, vk = code
    return "+".join([m for m, bit in MODS.items() if mods & bit] +
                    [next(k for k, v in VK.items() if v == vk)])


def check_keys(keys):
    codes = {action: key_code(key) for action, key in keys.items()}
    if len(set(codes.values())) != len(codes):
        raise ValueError("热键已占用，请选择其他按键")
    return codes


class Hotkeys:
    """Register and receive keys on the same thread. Apply each map transactionally."""
    def __init__(self, send, cancel):
        self.send, self.cancel = send, cancel
        self.requests = queue.Queue()
        self.bound = {}
        self.revision = 0
        self.active = None
        self.serial = 0
        self.thread = threading.Thread(target=self._listen, name="hotkeys", daemon=True)
        self.thread.start()

    def configure(self, keys):
        codes = check_keys(keys)
        reply = queue.Queue()
        self.requests.put((codes, reply))
        try:
            error, revision = reply.get(timeout=2)
        except queue.Empty:
            raise RuntimeError("热键服务无响应") from None
        if error:
            raise ValueError(error)
        return revision

    def _apply(self, codes):
        if self.active == codes:
            return None
        added = {}
        for code in codes.values():
            if code in self.bound:
                continue
            self.serial = self.serial % 0xBFFF + 1
            mods, vk = code
            if not user.RegisterHotKey(None, self.serial, MOD_NOREPEAT | mods, vk):
                for ident in added.values():
                    user.UnregisterHotKey(None, ident)
                return f"{key_name(code).upper()} 设置失败，请检查该热键是否被占用"
            added[code] = self.serial
        for code in self.bound.keys() - set(codes.values()):
            user.UnregisterHotKey(None, self.bound.pop(code))
        self.bound.update(added)
        self.active = codes
        self.actions = {self.bound[code]: action for action, code in codes.items()}
        self.revision += 1
        return None

    def _listen(self):
        msg = w.MSG()
        self.actions = {}
        try:
            while True:
                while user.PeekMessageW(c.byref(msg), None, WM_HOTKEY, WM_HOTKEY, 1):
                    action = self.actions.get(msg.wParam)
                    if action == "panic_hotkey":
                        self.cancel()
                    if action:
                        self.send((self.revision, action, time.monotonic()))
                try:
                    req = self.requests.get(timeout=0.01)
                except queue.Empty:
                    continue
                if req is None:
                    break
                codes, reply = req
                reply.put((self._apply(codes), self.revision))
        finally:
            for ident in self.bound.values():
                user.UnregisterHotKey(None, ident)
            self.cancel()

    def close(self):
        self.requests.put(None)
        self.thread.join(2)
