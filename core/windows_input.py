"""Small Win32 adapters. No keyboard hook or global keystroke recording."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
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


class MonitorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("screen", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


user.MonitorFromRect.restype = w.HANDLE


def frame_rect(window):
    rect = w.RECT()
    hwnd = user.GetAncestor(window.winfo_id(), 2)
    if not hwnd or not user.GetWindowRect(w.HWND(hwnd), c.byref(rect)):
        raise c.WinError()
    return rect.left, rect.top, rect.right, rect.bottom


def work_area(bounds):
    monitor = user.MonitorFromRect(c.byref(w.RECT(*bounds)), 2)
    info = MonitorInfo()
    info.size = c.sizeof(info)
    if not user.GetMonitorInfoW(w.HANDLE(monitor), c.byref(info)):
        raise c.WinError()
    return info.work.left, info.work.top, info.work.right, info.work.bottom


def centered(bounds, size, area):
    left, top, right, bottom = bounds
    width, height = size
    x = (left + right - width) // 2
    y = (top + bottom - height) // 2
    return max(area[0], min(x, area[2]-width)), max(area[1], min(y, area[3]-height))


def beside(bounds, size, area):
    """Prefer below, right, above, then left, on the owner's monitor."""
    l, t, r, b = bounds
    w, h = size
    x, y = centered(bounds, size, area)
    for gap in (10, 0):
        for px, py in ((x, b+gap), (r+gap, y), (x, t-h-gap), (l-w-gap, y)):
            if area[0] <= px and area[1] <= py and px+w <= area[2] and py+h <= area[3]:
                return px, py
    # A very small work area may not fit both windows. Minimize the overlap.
    def overlap(pos):
        px, py = pos
        return max(0, min(px+w, r)-max(px, l)) * max(0, min(py+h, b)-max(py, t))
    return min(((x, max(area[1], area[3]-h)), (max(area[0], area[2]-w), y),
                (x, area[1]), (area[0], y)), key=overlap)


def clear_dialog(owner, dialog, area):
    """Shift the mini panel only if neither side had enough free space."""
    l, t, r, b = owner
    x, y, right, bottom = dialog
    if r <= x or l >= right or b <= y or t >= bottom:
        return None
    w, h = r-l, b-t
    options = [(l, y-h), (l, bottom), (x-w, t), (right, t)]
    valid = [(a, c) for a, c in options if area[0] <= a <= area[2]-w and area[1] <= c <= area[3]-h]
    return min(valid, key=lambda pos: abs(pos[0]-l) + abs(pos[1]-t), default=None)


def align_window(window, bounds, position=centered):
    # Use actual outer dimensions after Windows has applied the destination DPI.
    left, top, right, bottom = frame_rect(window)
    area = work_area(bounds)
    x, y = position(bounds, (right-left, bottom-top), area)
    if (x, y) != (left, top):
        window.geometry(f"+{x}+{y}")
        window.update_idletasks()


@contextmanager
def center_native_dialogs():
    """Position standard Windows dialogs owned by this UI thread only."""
    callback = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, w.WPARAM, w.LPARAM)
    user.SetWindowsHookExW.restype = w.HANDLE
    user.CallNextHookEx.restype = c.c_ssize_t
    user.GetWindow.restype = w.HWND

    @callback
    def on_activate(code, handle, data):
        if code == 5:  # HCBT_ACTIVATE
            hwnd = w.HWND(handle)
            name = c.create_unicode_buffer(32)
            user.GetClassNameW(hwnd, name, len(name))
            if name.value == "#32770":
                owner = w.HWND(user.GetWindow(hwnd, 4))  # GW_OWNER
                outer, rect = w.RECT(), w.RECT()
                if (owner.value and user.IsWindowVisible(owner)
                        and user.GetWindowRect(owner, c.byref(outer))
                        and user.GetWindowRect(hwnd, c.byref(rect))):
                    bounds = outer.left, outer.top, outer.right, outer.bottom
                    size = rect.right - rect.left, rect.bottom - rect.top
                    x, y = centered(bounds, size, work_area(bounds))
                    user.SetWindowPos(hwnd, None, x, y, 0, 0, 0x15)
        return user.CallNextHookEx(None, code, w.WPARAM(handle), w.LPARAM(data))

    hook = user.SetWindowsHookExW(5, on_activate, None, kernel.GetCurrentThreadId())
    try:
        yield
    finally:
        if hook:
            user.UnhookWindowsHookEx(w.HANDLE(hook))


def window_at(xy):
    return user.GetAncestor(user.WindowFromPoint(w.POINT(*xy)), 2)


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


def show_key(key):
    return "+".join(k.strip().capitalize() for k in key.split("+"))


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


def shortcut_pressed(key):
    mods, vk = key_code(key)
    if not mods:
        return None
    keys = [vk]
    for name, code in (("ctrl", 17), ("alt", 18), ("shift", 16), ("win", 91), ("win", 92)):
        if mods & MODS[name]:
            keys.append(code)
    return lambda: any(user.GetAsyncKeyState(code) & 0x8000 for code in keys)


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
        if not self.thread.is_alive():
            raise RuntimeError("热键服务异常退出，请重新启动程序")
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
                return f"{show_key(key_name(code))} 被占用或系统拒绝注册，请换键"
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
        normal_close = False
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
                    normal_close = True
                    break
                codes, reply = req
                reply.put((self._apply(codes), self.revision))
        finally:
            if not normal_close:
                self.cancel(failed=True)
            for ident in self.bound.values():
                user.UnregisterHotKey(None, ident)

    def close(self):
        self.requests.put(None)
        self.thread.join(2)
