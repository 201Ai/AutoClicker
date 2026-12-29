"""Foreground-only target checks. Native window handles never leave this process."""
import ctypes as c
from ctypes import wintypes as w
import os

from runner import Halt, Pause
from windows_input import user

for func in ("GetForegroundWindow", "GetAncestor", "WindowFromPoint"):
    getattr(user, func).restype = w.HWND
user.WindowFromPoint.argtypes = [w.POINT]
user.GetAncestor.argtypes = [w.HWND, w.UINT]


def pid(hwnd):
    value = w.DWORD()
    user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(value))
    return value.value


def windows():
    result = {}
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    @callback
    def add(hwnd, _):
        h = w.HWND(hwnd)
        if user.IsWindowVisible(h) and pid(hwnd) != os.getpid() and user.GetWindowTextLengthW(h):
            title = c.create_unicode_buffer(256)
            user.GetWindowTextW(h, title, 256)
            result[hwnd] = title.value
        return True

    user.EnumWindows(add, 0)
    return result


def geometry(hwnd):
    h = w.HWND(hwnd)
    if user.IsIconic(h) or not user.IsWindowVisible(h):
        raise Pause("目标窗口不可见")
    box, pt = w.RECT(), w.POINT()
    if not user.GetClientRect(h, c.byref(box)) or not user.ClientToScreen(h, c.byref(pt)):
        raise Pause("无法读取窗口位置")
    dpi = user.GetDpiForWindow(h) if hasattr(user, "GetDpiForWindow") else 96
    return (pt.x, pt.y), (box.right, box.bottom, dpi)


class Target:
    def __init__(self, hwnd, title, origin=None):
        self.hwnd, self.title, self.pid = hwnd, title, pid(hwnd)
        current, self.size = geometry(hwnd)
        self.origin = tuple(origin) if origin is not None else current

    def alive(self):
        if not self.pid or pid(self.hwnd) != self.pid:
            raise Halt("目标窗口已关闭")

    def check_focus(self):
        self.alive()
        if user.GetForegroundWindow() != self.hwnd:
            raise Pause("目标窗口失焦")
        return self.position()

    def position(self):
        self.alive()
        current, size = geometry(self.hwnd)
        if self.size != size:
            raise Pause("窗口尺寸或缩放变化")
        return current

    def translate(self, point, reverse=False):
        cur = self.position()
        sign = -1 if reverse else 1
        return tuple(v + sign * (n - old) for v, n, old in zip(point, cur, self.origin))

    def resolve(self, point):
        self.check_focus()
        if point is None:
            pt = w.POINT()
            if not user.GetCursorPos(c.byref(pt)):
                raise Pause("无法读取鼠标位置")
            xy = (pt.x, pt.y)
        else:
            xy = self.translate(point)
        self.expected = (point, xy)
        return xy

    def confirm(self, xy):
        left, top = self.check_focus()
        x, y = xy
        if self.expected[0] is not None and self.translate(self.expected[0]) != xy:
            raise Pause("目标位置变化")
        if not (left <= x < left + self.size[0] and top <= y < top + self.size[1]):
            raise Pause("点位不在目标客户区")
        child = user.WindowFromPoint(w.POINT(x, y))
        if not child or user.GetAncestor(child, 2) != self.hwnd:
            raise Pause("目标点位被遮挡")
