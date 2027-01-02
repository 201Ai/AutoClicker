"""Visible compact controller. Keep fixed click positions clear."""
import tkinter as tk
from tkinter import ttk
from core import windows_input as win
from ui.appearance import hint


class Mini(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.withdraw()
        self.overrideredirect(True)
        self.resizable(False, False)
        self.attributes("-topmost", True, "-alpha", app.settings["mini_opacity"] / 100)
        frame = ttk.Frame(self, padding=7, borderwidth=1, relief="solid")
        frame.pack()
        self.caption = ttk.Label(frame, cursor="fleur", width=36, style="Accent.TLabel")
        self.caption.pack(pady=(0, 6))
        self.caption.bind("<ButtonPress-1>", self.begin)
        self.caption.bind("<B1-Motion>", self.drag)
        self.caption.bind("<ButtonRelease-1>", lambda e: self.place_clear(snap=True))
        controls = ttk.Frame(frame)
        controls.pack(fill="x")
        self.toggle = ttk.Button(controls, width=5, command=app._toggle)
        self.toggle.pack(side="left", expand=True, fill="x", padx=2)
        self.emergency_btn = ttk.Button(controls, width=5, command=app._emergency)
        self.emergency_btn.pack(side="left", expand=True, fill="x", padx=2)
        self.settings_btn = ttk.Button(controls, width=5, command=app._preferences)
        self.settings_btn.pack(side="left", expand=True, fill="x", padx=2)
        self.expand_btn = ttk.Button(controls, width=5, command=app._expand)
        self.expand_btn.pack(side="left", expand=True, fill="x", padx=2)
        for button, label in ((self.toggle, "启动或停止"), (self.emergency_btn, "紧急停止"),
                              (self.settings_btn, "设置"), (self.expand_btn, "展开主窗口")):
            hint(button, label)
        hint(self.caption, "拖动移动迷你窗，采集请展开并切换到高级模式")
        self.refresh()
        bounds = win.frame_rect(app.root)
        self.move(*win.centered(bounds, (self.winfo_reqwidth(), self.winfo_reqheight()), win.work_area(bounds)))

    def begin(self, event):
        self.offset = event.x_root - self.winfo_x(), event.y_root - self.winfo_y()

    def drag(self, event):
        self.move(event.x_root - self.offset[0], event.y_root - self.offset[1])

    def move(self, x, y):
        self.position = x, y
        self.geometry(f"+{x}+{y}")
        self.update_idletasks()

    def place_clear(self, snap=False):
        app = self.app
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        x, y = self.position
        bounds = (x, y, x+w, y+h)
        left, top, right, bottom = win.work_area(bounds)
        right -= w
        bottom -= h
        def clamp(a, b):
            return max(left, min(a, right)), max(top, min(b, bottom))
        x, y = clamp(x, y)
        if snap:
            x = left if x-left < 16 else right if right-x < 16 else x
            y = top if y-top < 16 else bottom if bottom-y < 16 else y
        points = []
        if app.mode == "fixed" and app.current:
            guard = app.targets.get(app.current)
            dx = dy = 0
            if guard:
                a, b = guard.position()
                dx, dy = a-guard.origin[0], b-guard.origin[1]
            points = [(p["x"] + dx, p["y"] + dy) for p in app._target()["points"]]
        # Prefer short local moves around the original centre over a jump to a corner.
        candidates = [(x, y)]
        for radius in range(12, max(w, h) + 24, 12):
            candidates.extend(clamp(x+dx, y+dy) for dx, dy in (
                (0, radius), (0, -radius), (radius, 0), (-radius, 0),
                (radius, radius), (-radius, radius), (radius, -radius), (-radius, -radius)))
        for a, b in candidates:
            if not any(a-4 <= px < a+w+4 and b-4 <= py < b+h+4 for px, py in points):
                self.move(a, b)
                return True
        return False

    def refresh(self):
        app = self.app
        old_size = self.winfo_reqwidth(), self.winfo_reqheight()
        label = app.current if app.mode == "fixed" else "跟随鼠标"
        status = app.status_label.cget("text")
        if app.runner.busy:
            status += f" · {int(app.runner.elapsed)} 秒"
        self.caption.configure(text=f"{label[:10]}  {status}", wraplength=265)
        self.settings_btn.configure(state="disabled" if app.runner.busy else "normal")
        self.settings_btn.configure(image=app.icons["settings"])
        self.expand_btn.configure(image=app.icons["expand"])
        self.toggle.configure(image=app.icons["stop" if app.runner.busy else "play"],
                              state=app.start_btn.cget("state"))
        self.emergency_btn.configure(image=app.icons["emergency"], state=app.emergency_btn.cget("state"))
        self.update_idletasks()
        if self.winfo_ismapped() and old_size != (self.winfo_reqwidth(), self.winfo_reqheight()):
            win.align_window(self, win.frame_rect(self))
            self.position = self.winfo_x(), self.winfo_y()
