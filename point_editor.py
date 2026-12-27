"""Editors for actions, stop rules and non-activating desktop markers."""
import ctypes as c
import math
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
from decimal import Decimal, InvalidOperation

import windows_input as win
from storage import ACTIONS, point, limits
from runner import Halt

KEEP = "不修改"


def fmt(n, unit):
    d = Decimal(str(n)) * (1000 if unit == "毫秒" else 1)
    return format(d.normalize(), "f")


def seconds(text, unit):
    try:
        value = float(Decimal(text.strip()) / (1000 if unit == "毫秒" else 1))
    except (InvalidOperation, OverflowError):
        raise ValueError("请输入有效的点击间隔") from None
    if not math.isfinite(value):
        raise ValueError("请输入有效的点击间隔")
    return value


def reorder(rows, selected, before):
    picked = set(selected)
    rest = [v for i, v in enumerate(rows) if i not in picked]
    dest = sum(i not in picked for i in range(before))
    rest[dest:dest] = [rows[i] for i in sorted(picked)]
    return rest, list(range(dest, dest + len(picked)))


class Form(simpledialog.Dialog):
    def field(self, title, value, choices=None, spin=False):
        row = ttk.Frame(self.panel)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=title, width=17).pack(side="left")
        var = tk.StringVar(row, str(value))
        if choices:
            widget = ttk.Combobox(row, textvariable=var, values=list(choices), state="readonly")
        elif spin:
            widget = ttk.Spinbox(row, textvariable=var, from_=-(2**31), to=2**31-1)
        else:
            widget = ttk.Entry(row, textvariable=var)
        widget.pack(side="left", fill="x", expand=True)
        self.inputs[str(var)] = widget
        return var

    def body(self, master):
        self.attributes("-topmost", True)
        self.panel = ttk.Frame(master, padding=12)
        self.panel.pack(fill="both", expand=True)
        self.inputs = {}
        self.fields()

    def buttonbox(self):
        row = ttk.Frame(self)
        row.pack(pady=(0, 14))
        ttk.Button(row, text="保存", command=self.ok).pack(side="left", padx=5)
        ttk.Button(row, text="取消", command=self.cancel).pack(side="left")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        try:
            self.result = self.values()
            return True
        except (ValueError, Halt) as exc:
            messagebox.showwarning("请检查设置", str(exc), parent=self)
            return False


class PointForm(Form):
    def __init__(self, parent, rows, unit, capture):
        self.rows, self.unit, self.capture = rows, unit, capture
        self.batch = len(rows) > 1
        self.pending = None
        super().__init__(parent, f"批量编辑 {len(rows)} 个点位" if self.batch else "编辑点位")

    def fields(self):
        p = self.rows[0]
        if not self.batch:
            self.x = self.field("X 坐标", p["x"], spin=True)
            self.y = self.field("Y 坐标", p["y"], spin=True)
            row = ttk.Frame(self.panel)
            row.pack(pady=5)
            self.capture_btn = ttk.Button(row, text="3 秒后重新采集", command=self.recapture)
            self.capture_btn.pack(side="left", padx=6)
        choices = list(ACTIONS.values())
        if self.batch:
            choices.insert(0, KEEP)
        self.action = self.field("动作", KEEP if self.batch else ACTIONS[p["button"]], choices)
        self.count = self.field("执行次数", "" if self.batch else p["count"])
        default = "" if p["interval"] is None else fmt(p["interval"], self.unit)
        self.interval = self.field("间隔（"+self.unit+"）", "" if self.batch else default)
        self.hold = self.field("长按时长（秒）", "" if self.batch else p["hold"])
        self.hold_entry = self.inputs[str(self.hold)]
        self.action.trace_add("write", self._hold_state)
        self._hold_state()
        text = "留空不修改。间隔填 0 可恢复跟随方案。" if self.batch else "间隔留空时跟随方案。长按仅适用于左键长按。"
        ttk.Label(self.panel, text=text, foreground="#475569").pack(pady=6)

    def _hold_state(self, *_):
        action = self.action.get()
        enabled = action == ACTIONS["hold"] or (
            action == KEEP and all(row["button"] == "hold" for row in self.rows)
        )
        self.hold_entry.config(state="normal" if enabled else "disabled")

    def recapture(self):
        def tick(left):
            if left:
                self.capture_btn.config(text=f"{left} 秒后采集", state="disabled")
                self.pending = self.after(1000, tick, left-1)
            else:
                self.pending = None
                self.capture_btn.config(text="3 秒后重新采集", state="normal")
                try:
                    x, y = self.capture()
                    self.x.set(x)
                    self.y.set(y)
                except Halt as exc:
                    messagebox.showwarning("采集失败", str(exc), parent=self)
        tick(3)

    def destroy(self):
        if self.pending:
            self.after_cancel(self.pending)
        super().destroy()

    def values(self):
        if self.pending:
            raise ValueError("请等待重新采集完成")
        changes = {}
        if not self.batch:
            changes.update(x=int(self.x.get()), y=int(self.y.get()))
        if self.action.get() != KEEP:
            changes["button"] = next(k for k, v in ACTIONS.items() if v == self.action.get())
        if self.count.get().strip() or not self.batch:
            changes["count"] = int(self.count.get())
        if not self.hold_entry.instate(["disabled"]) and (self.hold.get().strip() or not self.batch):
            changes["hold"] = float(self.hold.get())
        raw = self.interval.get().strip()
        if raw or not self.batch:
            changes["interval"] = None if not raw or (self.batch and raw == "0") else seconds(raw, self.unit)
        return [point({**row, **changes}) for row in self.rows]


class LimitsForm(Form):
    def __init__(self, parent, data):
        self.data = limits(data)
        super().__init__(parent, "启动及停止条件")

    def fields(self):
        self.delay = self.field("启动倒计时（秒）", self.data["delay"])
        self.duration = self.field("运行时长（秒）", self.data["duration"])
        self.count = self.field("累计点击上限", self.data["max_clicks"])
        self.until = self.field("今日停止时间", self.data["until"])
        ttk.Label(self.panel, text="数字填 0 关闭，时间留空关闭（HH:MM:SS）。\n倒计时不计入时长。最先达到的条件生效。").pack(pady=7)

    def values(self):
        return limits(dict(delay=float(self.delay.get()), duration=float(self.duration.get()),
                           max_clicks=int(self.count.get()), until=self.until.get().strip(),
                           origin=self.data["origin"]))


class Overlay:
    def __init__(self):
        self.windows = []

    def hide(self):
        for item in self.windows:
            item.destroy()
        self.windows.clear()

    def show(self, root, coords, selected, color, radius, arrows, labels=True):
        self.hide()
        for l, t, r, b, *_ in win.monitors():
            overlay = tk.Toplevel(root)
            self.windows.append(overlay)
            overlay.withdraw()
            overlay.overrideredirect(True)
            overlay.attributes("-topmost", True)
            bg = "#010203"
            overlay.attributes("-transparentcolor", bg)
            overlay.geometry(f"{r-l}x{b-t}+{l}+{t}")
            canvas = tk.Canvas(overlay, bg=bg, highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            if arrows:
                for (x, y), (xx, yy) in zip(coords, coords[1:]):
                    dist = math.hypot(xx-x, yy-y)
                    if dist > 2*radius:
                        dx, dy = (xx-x)*radius/dist, (yy-y)*radius/dist
                        canvas.create_line(x-l+dx, y-t+dy, xx-l-dx, yy-t-dy, arrow="last",
                                           arrowshape=(14, 17, 6), width=3, fill=color)
            for i, (x, y) in enumerate(coords):
                x, y = x-l, y-t
                canvas.create_oval(x-radius, y-radius, x+radius, y+radius, fill=color,
                                   outline="#ffd54a" if i in selected else "white",
                                   width=5 if i in selected else 2)
                canvas.create_text(x, y, text=str(i+1), fill="white",
                                   font=("Segoe UI", -radius, "bold"))
                if labels and 0 <= x < r-l and 0 <= y < b-t:
                    cy = y + radius + 17 if y + radius + 34 < b-t else y - radius - 17
                    tag = canvas.create_text(min(max(x, 70), r-l-70), cy,
                                             text=f"({x+l}, {y+t})", fill="white",
                                             font=("Consolas", -16, "bold"))
                    x0, y0, x1, y1 = canvas.bbox(tag)
                    bg_id = canvas.create_rectangle(x0-5, y0-2, x1+5, y1+2,
                                                    fill="#183350", outline="")
                    canvas.tag_lower(bg_id, tag)
            overlay.update_idletasks()
            hwnd = c.c_void_p(win.user.GetAncestor(overlay.winfo_id(), 2))
            style = win.user.GetWindowLongW(hwnd, -20)
            win.user.SetWindowLongW(hwnd, -20, style | 0x08080020)
            overlay.deiconify()
            win.user.SetWindowPos(hwnd, -1, l, t, r-l, b-t, 0x0010)
