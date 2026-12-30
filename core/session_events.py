"""Receive Windows broadcasts on a stable, invisible top-level window on the Tk thread."""
import ctypes as c
from ctypes import wintypes as w
import logging

from core.windows_input import user

WM_POWERBROADCAST = 0x218
WM_WTSSESSION_CHANGE = 0x2B1
SESSION_STOPS = {
    2: "本机会话已断开", 4: "远程会话已断开", 6: "用户已注销", 7: "系统已锁定",
}
POWER_STOPS = {4: "系统即将挂起", 7: "系统已唤醒", 18: "系统已恢复"}

wts = c.WinDLL("wtsapi32", use_last_error=True)
controls = c.WinDLL("comctl32", use_last_error=True)
Proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM, c.c_size_t, c.c_size_t)
controls.DefSubclassProc.restype = c.c_ssize_t
controls.DefSubclassProc.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
controls.SetWindowSubclass.argtypes = [w.HWND, Proc, c.c_size_t, c.c_size_t]
controls.RemoveWindowSubclass.argtypes = [w.HWND, Proc, c.c_size_t]
user.CreateWindowExW.restype = w.HWND
wts.WTSRegisterSessionNotification.argtypes = [w.HWND, w.DWORD]
wts.WTSUnRegisterSessionNotification.argtypes = [w.HWND]


class SessionEvents:
    def __init__(self, stop):
        self.stop = stop
        self.proc = Proc(self._dispatch)
        self.hwnd = user.CreateWindowExW(0x80, "STATIC", "", 0x80000000,
                                        0, 0, 0, 0, None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        if not controls.SetWindowSubclass(self.hwnd, self.proc, 1, 0):
            error = c.WinError(c.get_last_error())
            user.DestroyWindow(w.HWND(self.hwnd))
            raise error
        self.registered = bool(wts.WTSRegisterSessionNotification(self.hwnd, 0))
        if not self.registered:
            logging.warning("会话通知注册失败，错误码 %s", c.get_last_error())

    def _dispatch(self, hwnd, msg, code, data, ident, ref):
        if msg in (WM_WTSSESSION_CHANGE, WM_POWERBROADCAST):
            reasons = SESSION_STOPS if msg == WM_WTSSESSION_CHANGE else POWER_STOPS
            if code in reasons:
                self.stop(reasons[code] + "，连点已停止")
            return int(msg == WM_POWERBROADCAST)
        return controls.DefSubclassProc(hwnd, msg, code, data)

    def close(self):
        if self.hwnd:
            if self.registered:
                wts.WTSUnRegisterSessionNotification(self.hwnd)
            controls.RemoveWindowSubclass(self.hwnd, self.proc, 1)
            user.DestroyWindow(w.HWND(self.hwnd))
            self.hwnd = None
