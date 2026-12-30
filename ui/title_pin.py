"""Pin control anchored to the native Windows caption buttons."""
import ctypes as c
from ctypes import wintypes as w
import tkinter as tk

from core.windows_input import user


class TitleBarInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("rect", w.RECT),
                ("states", w.DWORD * 6), ("buttons", w.RECT * 6)]


def minimize_rect(root):
    # WM_GETTITLEBARINFOEX returns screen coordinates, also on secondary monitors.
    hwnd = w.HWND(user.GetParent(root.winfo_id()))
    info = TitleBarInfo()
    info.size = c.sizeof(info)
    user.SendMessageW(hwnd, 0x033F, 0, c.byref(info))
    button = info.buttons[2]
    if button.right > button.left and button.bottom > button.top:
        return button
    # Fallback for window themes without individual accessibility rectangles.
    scale = root.winfo_fpixels("1i") / 96
    right = root.winfo_rootx() + root.winfo_width() - round(3 * 46 * scale)
    bottom = root.winfo_rooty()
    return w.RECT(right, bottom - round(28 * scale), right + round(46 * scale), bottom)


class TitlePin:
    """Use an owned, non-activating window so Windows keeps the native caption."""
    def __init__(self, root, active, command):
        self.root = root
        self.active = active
        self.command = command
        self.geometry = None
        self.position_timer = None
        self.hover = False
        self.tip_timer = None
        self.tip = None
        self.window = self._popup()
        self.icon = tk.Canvas(self.window, highlightthickness=0, cursor="hand2")
        self.icon.pack(fill="both", expand=True)
        self.icon.bind("<Enter>", self._enter)
        self.icon.bind("<Leave>", self._leave)
        self.icon.bind("<ButtonRelease-1>", self._click)
        root.bind("<Configure>", self._schedule, add="+")
        root.bind("<Map>", self._schedule, add="+")
        root.bind("<Unmap>", self._hide, add="+")
        self._position()

    def _popup(self):
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-alpha", self.root.attributes("-alpha"))
        window.bind("<Map>", self._attach)
        return window

    def _attach(self, event):
        # Tk may recreate the native wrapper on restore. Attach after mapping.
        if not isinstance(event.widget, tk.Toplevel):
            return
        hwnd = w.HWND(user.GetParent(event.widget.winfo_id()))
        owner = w.HWND(user.GetParent(self.root.winfo_id()))
        user.SetWindowLongPtrW(hwnd, -8, owner)  # GWLP_HWNDPARENT
        style = user.GetWindowLongW(hwnd, -20)
        user.SetWindowLongW(hwnd, -20, style | 0x08000000)  # WS_EX_NOACTIVATE
        self._sync_level(hwnd)

    def _sync_level(self, hwnd):
        # HWND_TOPMOST / HWND_NOTOPMOST, without changing focus or geometry.
        user.SetWindowPos(hwnd, w.HWND(-1 if self.active.get() else -2), 0, 0, 0, 0, 0x13)

    def _schedule(self, event):
        if event.widget is self.root and self.position_timer is None:
            # Windows updates the native caption after the client Configure event.
            self.position_timer = self.root.after_idle(self._position)

    def _position(self):
        self.position_timer = None
        if self.root.state() not in ("normal", "zoomed"):
            return
        rect = minimize_rect(self.root)
        height = rect.bottom - rect.top
        self.size = max(18, round(height * .82))
        x = rect.left - self.size - max(3, height // 6)
        y = rect.top + (height - self.size) // 2
        geometry = f"{self.size}x{self.size}+{x}+{y}"
        if self.geometry == geometry and self.window.winfo_ismapped():
            return
        self.geometry = geometry
        self._dismiss()
        self.window.geometry(geometry)
        if self.window.state() == "withdrawn":
            self.window.deiconify()
        self.paint()

    def paint(self):
        pinned = self.active.get()
        if self.window.winfo_ismapped():
            hwnd = w.HWND(user.GetParent(self.window.winfo_id()))
            if bool(user.GetWindowLongW(hwnd, -20) & 8) != pinned:
                self._sync_level(hwnd)
        bg = ("#09579f" if self.hover else "#1668ba") if pinned else (
            "#ddeaf7" if self.hover else "#f1f3f5")
        ink = "white" if pinned else "#475569"
        self.icon.configure(background=bg)
        self.icon.delete("all")
        scale = self.size / 32
        width = max(1, round(1.6 * scale))
        shape = (11, 7, 21, 7, 21, 9, 20, 10, 20, 15, 23, 18, 23, 19,
                 9, 19, 9, 18, 12, 15, 12, 10, 11, 9)
        self.icon.create_polygon(*(v * scale for v in shape), outline=ink,
                                 fill=ink if pinned else bg, width=width)
        self.icon.create_line(16 * scale, 19 * scale, 16 * scale, 26 * scale,
                              fill=ink, width=width)

    def _click(self, event):
        if 0 <= event.x < self.size and 0 <= event.y < self.size:
            self._dismiss()
            self.command()
            self.paint()

    def _enter(self, event):
        self.hover = True
        self.paint()
        self._dismiss()
        self.tip_timer = self.window.after(450, self._show_tip)

    def _show_tip(self):
        self.tip_timer = None
        self.tip = self._popup()
        text = "取消窗口置顶" if self.active.get() else "将窗口置顶"
        tk.Label(self.tip, text=text, bg="#263747", fg="white", padx=8, pady=4).pack()
        x = self.window.winfo_rootx()
        y = self.window.winfo_rooty() + self.size + 5
        self.tip.geometry(f"+{x}+{y}")
        self.tip.deiconify()

    def _dismiss(self):
        if self.tip_timer:
            self.window.after_cancel(self.tip_timer)
            self.tip_timer = None
        if self.tip:
            self.tip.destroy()
            self.tip = None

    def _leave(self, event):
        self.hover = False
        self._dismiss()
        self.paint()

    def close(self):
        self._dismiss()
        if self.position_timer is not None:
            self.root.after_cancel(self.position_timer)
            self.position_timer = None

    def _hide(self, event):
        if event.widget is self.root:
            self._dismiss()
            self.window.withdraw()
