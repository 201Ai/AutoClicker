"""Foreground-only target checks. Native window handles never leave this process."""
import ctypes as c
from ctypes import wintypes as w
import os

from core.runner import End, Halt, RetryBeforeSend, FOLLOW_EDGE_PX
from core.windows_input import user

for func in ("GetForegroundWindow", "GetAncestor", "WindowFromPoint"):
    getattr(user, func).restype = w.HWND
user.WindowFromPoint.argtypes = [w.POINT]
user.GetAncestor.argtypes = [w.HWND, w.UINT]
user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]


class MouseInput(c.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class Input(c.Structure):
    # MOUSEINPUT is the largest member of the Windows INPUT union.
    _fields_ = [("type", w.DWORD), ("mouse", MouseInput)]


class GuiThreadInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND),
                ("focus", w.HWND), ("capture", w.HWND), ("menu", w.HWND),
                ("move", w.HWND), ("caret", w.HWND), ("rect", w.RECT)]


user.SendInput.argtypes = [w.UINT, c.POINTER(Input), c.c_int]
user.SendInput.restype = w.UINT


def send_left(pressed):
    event = Input()
    event.mouse.flags = 2 if pressed else 4
    if user.SendInput(1, c.byref(event), c.sizeof(Input)) != 1:
        if pressed:
            raise Halt("系统未接受鼠标按下操作")
        user.mouse_event(4, 0, 0, 0, 0)
        raise Halt("原生释放失败，已尝试备用释放，请检查鼠标状态", End.RELEASE_FAILURE)


def send_mouse_pair(button, *, compat=False):
    label = "兼容点击" if compat else "Windows 原生点击"
    down, up = {"left": (0x02, 0x04), "right": (0x08, 0x10), "middle": (0x20, 0x40)}[button]
    events = (Input * 2)()
    events[0].mouse.flags = down
    events[1].mouse.flags = up
    sent = user.SendInput(2, events, c.sizeof(Input))
    if sent == 1:
        # Only release a partially injected press. Never repeat a click.
        if not user.SendInput(1, c.byref(events[1]), c.sizeof(Input)):
            raise Halt(f"{label}未能释放鼠标，请手动按下并松开鼠标键", End.RELEASE_FAILURE)
        raise Halt(f"{label}发送不完整，已释放鼠标", End.FAILURE)
    if sent != 2:
        raise Halt(f"系统未接受{label}，请检查目标窗口权限", End.FAILURE)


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
        raise Halt("目标窗口不可见")
    box, pt = w.RECT(), w.POINT()
    if not user.GetClientRect(h, c.byref(box)) or not user.ClientToScreen(h, c.byref(pt)):
        raise Halt("无法读取窗口位置")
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
            self.position()  # Hidden, resized or destroyed targets are not recoverable.
            raise RetryBeforeSend("目标窗口失焦", 1, policy="bound_focus_ms")
        return self.position()

    def position(self):
        self.alive()
        current, size = geometry(self.hwnd)
        if self.size != size:
            raise Halt("窗口大小或缩放比例已变化")
        return current

    def translate(self, point, to_base=False):
        cur = self.position()
        sign = -1 if to_base else 1
        return tuple(v + sign * (n - old) for v, n, old in zip(point, cur, self.origin))

    def resolve(self, point):
        self.check_focus()
        self.expected = point
        return self.translate(point)

    def confirm(self, xy):
        if self.translate(self.expected) != xy:
            raise RetryBeforeSend("目标窗口位置已变化", .1, policy="move_ms")
        self.check_point(xy)

    def _hit_window(self, xy):
        child = user.WindowFromPoint(w.POINT(*xy))
        if not child or user.GetAncestor(child, 2) != self.hwnd:
            raise RetryBeforeSend("目标位置被其他窗口遮挡", policy="cover_ms")
        return child

    def check_point(self, xy):
        self.check_location(xy, require_focus=True)

    def check_location(self, xy, *, require_focus=False):
        left, top = self.check_focus() if require_focus else self.position()
        x, y = xy
        if not (left <= x < left + self.size[0] and top <= y < top + self.size[1]):
            raise Halt("点位超出目标窗口的内容区域")
        self._hit_window(xy)

    def follow_hit(self, edge_px=FOLLOW_EDGE_PX):
        """None means a near miss. Never turn an outside point into a click."""
        left, top = self.check_focus()
        xy = cursor_position()
        x, y = xy
        width, height, _ = self.size
        if width <= 0 or height <= 0:
            raise Halt("目标窗口没有可点击的内容区域")
        dx = max(left - x, 0, x - (left + width - 1))
        dy = max(top - y, 0, y - (top + height - 1))
        if edge_px is not None and dx * dx + dy * dy > edge_px ** 2:
            raise Halt(f"鼠标越界，偏离绑定窗口内容区域超过 {edge_px} 像素")
        if dx or dy:
            return None
        return self._hit_window(xy), xy

    def check_capture(self):
        info = GuiThreadInfo()
        info.size = c.sizeof(info)
        if not user.GetGUIThreadInfo(0, c.byref(info)) or info.active != self.hwnd:
            raise Halt("无法确认兼容点击的前台窗口")
        if info.capture or info.menu or info.move:
            raise RetryBeforeSend("窗口正在捕获鼠标、显示菜单或移动", float("inf"))

    def click_client(self, hit, button, *, compat=False, edge_px=FOLLOW_EDGE_PX):
        """Validate the same live target for both delivery methods."""
        child, xy = hit
        hwnd = w.HWND(child)
        origin = w.POINT()
        if not user.ClientToScreen(hwnd, c.byref(origin)):
            raise Halt("无法读取控件原点")
        local = w.POINT(*xy)
        rect = w.RECT()
        if not user.ScreenToClient(hwnd, c.byref(local)) or not user.GetClientRect(hwnd, c.byref(rect)):
            raise Halt("无法确认鼠标所在控件的位置")
        if not (0 <= local.x < min(rect.right, 32768) and 0 <= local.y < min(rect.bottom, 32768)):
            raise RetryBeforeSend("鼠标位于控件的非内容区域")
        if not user.IsWindowEnabled(hwnd):
            raise RetryBeforeSend("鼠标所在控件已禁用")
        if compat:
            self.check_capture()
            if any(user.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 5, 6, 16, 17, 18, 91, 92)):
                raise RetryBeforeSend("检测到鼠标键或修饰键按下", float("inf"))
        # Windows scales posted mouse coordinates for the receiving window.
        # A physical pixel can round-trip to its neighbour at fractional DPI.
        # Check origin and pointer separately to avoid discarding valid clicks.
        if self.follow_hit(edge_px) != hit:
            return False
        current = w.POINT()
        if not user.ClientToScreen(hwnd, c.byref(current)) or (current.x, current.y) != (origin.x, origin.y):
            return False
        if compat:
            if cursor_position() != xy:
                return False
            send_mouse_pair(button, compat=True)
            return True
        down, up, key = {"left": (0x0201, 0x0202, 1), "right": (0x0204, 0x0205, 2)}[button]
        pos = local.x | (local.y << 16)
        for message, flags in ((down, key), (up, 0)):
            if not user.PostMessageW(hwnd, message, flags, pos):
                if c.get_last_error() == 5:
                    raise Halt("绑定窗口拒绝点击，请检查两个程序的权限是否一致", End.FAILURE)
                raise Halt("发送点击失败，请检查绑定窗口是否仍可用", End.FAILURE)
        return True


class FixedPointGuard:
    """A point and the exact window geometry the user saw during preview."""

    def __init__(self, target, xy, index):
        self.target = target
        self.xy = xy
        self.index = index
        self.origin = target.position()
        self.check(xy)

    def check(self, xy):
        try:
            if self.target.position() != self.origin:
                raise Halt("目标窗口已移动")
            if xy != self.xy:
                raise Halt("实际点击坐标已变化")
            x, y = self.xy
            left, top = self.origin
            width, height, _ = self.target.size
            margin = MOUSE_STOP_RADIUS_PX
            if not (left + margin <= x < left + width - margin
                    and top + margin <= y < top + height - margin):
                raise Halt(f"点位距目标窗口内容区边缘不足 {margin} 像素")
            self.target.check_location(self.xy)
        except Halt as exc:
            raise Halt(f"第 {self.index} 个点位：{exc}，请重新核对点位") from exc


def cursor_position():
    cursor = w.POINT()
    if not user.GetCursorPos(c.byref(cursor)):
        raise Halt("无法读取鼠标位置")
    return cursor.x, cursor.y


def check_mouse_buttons(holding):
    # The runner owns the synthetic left press until its finally block releases it.
    buttons = (2, 4, 5, 6) if holding else (1, 2, 4, 5, 6)
    if any(user.GetAsyncKeyState(button) & 0x8000 for button in buttons):
        raise RetryBeforeSend("等待松开鼠标键", float("inf"))


MOUSE_STOP_RADIUS_PX = 8


def moved_too_far(actual, expected, radius=MOUSE_STOP_RADIUS_PX):
    dx, dy = actual[0] - expected[0], actual[1] - expected[1]
    return dx * dx + dy * dy > radius ** 2


class InputCheck:
    """Poll between clicks and during holds, excluding the program's own moves."""
    def __init__(self, fixed_xy, bound, *, radius=MOUSE_STOP_RADIUS_PX, focus=True, focus_ms=0,
                 movement_first=False):
        self.xy = fixed_xy
        self.radius = radius
        self.focus_ms = focus_ms
        self.movement_first = movement_first
        self.foreground = None if bound or not focus else user.GetForegroundWindow()

    def __call__(self):
        unfocused = self.foreground and self.foreground != user.GetForegroundWindow()
        if self.xy is not None and (not unfocused or self.movement_first):
            if moved_too_far(cursor_position(), self.xy, self.radius):
                raise Halt(f"检测到鼠标移动，偏离固定点位超过 {self.radius} 像素")
        if unfocused:
            raise RetryBeforeSend("前台窗口已失焦", self.focus_ms / 1000)
