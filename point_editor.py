"""Point and marker editors with non-activating desktop overlays."""
import ctypes as c
import math
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox
from decimal import Decimal, InvalidOperation

import windows_input as win
from storage import ACTIONS, COLORS, MAX_INTERVAL, MAX_RADIUS, MIN_RADIUS, point, read_count
from runner import Halt

KEEP = "不修改"


def fmt(n):
    return format(Decimal(str(n)).normalize(), "f")


def seconds(text):
    try:
        value = float(Decimal(text.strip()))
    except (InvalidOperation, OverflowError):
        raise ValueError("请用秒填写有效的运行后暂停时间") from None
    if not math.isfinite(value):
        raise ValueError("请用秒填写有效的运行后暂停时间")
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
    def __init__(self, parent, rows, capture):
        self.rows, self.capture = rows, capture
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
        self.action = self.field("左键/右键", KEEP if self.batch else ACTIONS[p["button"]], choices)
        self.count = self.field("点击次数", "" if self.batch else p["count"])
        default = fmt(p["interval"])
        self.interval = self.field("运行后暂停时间（秒）", "" if self.batch else default)
        self.hold = self.field("长按时长（秒）", "" if self.batch else p["hold"])
        self.hold_entry = self.inputs[str(self.hold)]
        self.action.trace_add("write", self._hold_state)
        self._hold_state()
        text = "数值留空时保留各点位原值。" if self.batch else "选择“左键长按”后可设置长按时长。"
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
            try:
                changes.update(x=int(self.x.get()), y=int(self.y.get()))
            except ValueError:
                raise ValueError("X、Y 坐标须为整数") from None
        if self.action.get() != KEEP:
            changes["button"] = next(k for k, v in ACTIONS.items() if v == self.action.get())
        if self.count.get().strip() or not self.batch:
            changes["count"] = read_count(self.count.get())
        if not self.hold_entry.instate(["disabled"]) and (self.hold.get().strip() or not self.batch):
            try:
                changes["hold"] = float(self.hold.get())
            except ValueError:
                raise ValueError("长按时长请填写秒数") from None
            if not .05 <= changes["hold"] <= MAX_INTERVAL:
                raise ValueError("长按时长须在 0.05 至 9999 秒之间")
        raw = self.interval.get().strip()
        if raw or not self.batch:
            changes["interval"] = seconds(raw)
        return [point({**row, **changes}) for row in self.rows]


class MarkerForm(Form):
    def __init__(self, parent, settings, preview):
        self.settings = settings
        self.preview = preview
        self.pending = None
        super().__init__(parent, "标记设置")

    def fields(self):
        self.variables = {}
        self.swatches = []
        colors = self._row("标记颜色")
        color = tk.StringVar(self, self.settings["marker_color"])
        self.variables["marker_color"] = color
        side = round(self.winfo_fpixels("0.14i"))
        for name, hex_color in COLORS.items():
            image = tk.PhotoImage(master=self, width=side, height=side)
            image.put(hex_color, to=(0, 0, side, side))
            self.swatches.append(image)
            ttk.Radiobutton(colors, text=name, image=image, compound="left", variable=color,
                            value=name).pack(side="left", padx=(0, 16))

        self._slider("透明度", "marker_opacity", 0, 100, "%")
        self._slider("半径（像素）", "radius", MIN_RADIUS, MAX_RADIUS, "")
        for label, key in (("顺序箭头", "arrows"), ("屏幕坐标", "coords")):
            row = self._row(label)
            var = tk.BooleanVar(self, self.settings[key])
            self.variables[key] = var
            for text, state in (("显示", True), ("隐藏", False)):
                ttk.Radiobutton(row, text=text, variable=var, value=state).pack(side="left", padx=(0, 24))
        for var in self.variables.values():
            var.trace_add("write", self._changed)

    def _row(self, label):
        row = ttk.Frame(self.panel)
        row.pack(fill="x", pady=7)
        ttk.Label(row, text=label, width=13).pack(side="left")
        return row

    def _slider(self, label, key, low, high, suffix):
        row = self._row(label)
        var = tk.IntVar(self, self.settings[key])
        self.variables[key] = var
        value = ttk.Label(row, width=5, anchor="e")
        value.pack(side="right")
        tk.Scale(row, from_=low, to=high, resolution=1, orient="horizontal", showvalue=False,
                 variable=var, highlightthickness=0, borderwidth=0).pack(fill="x", expand=True)
        def refresh(*_):
            value.config(text=f"{var.get()}{suffix}")
        refresh()
        var.trace_add("write", refresh)

    def values(self):
        return {k: var.get() for k, var in self.variables.items()}

    def _changed(self, *_):
        if self.pending is None:
            self.pending = self.after(30, self._preview)

    def _preview(self):
        self.pending = None
        self.preview(self.values())

    def destroy(self):
        if self.pending is not None:
            self.after_cancel(self.pending)
        super().destroy()


class Overlay:
    def __init__(self):
        self.windows = []

    def hide(self):
        for item in self.windows:
            item.destroy()
        self.windows.clear()

    def show(self, root, coords, selected, settings):
        color = COLORS[settings["marker_color"]]
        radius = settings["radius"]
        monitors = win.monitors()
        if len(self.windows) != len(monitors):
            self.hide()
        for index, (l, t, r, b, *_) in enumerate(monitors):
            if index == len(self.windows):
                overlay = tk.Toplevel(root)
                self.windows.append(overlay)
                overlay.withdraw()
                overlay.overrideredirect(True)
                overlay.attributes("-topmost", True, "-transparentcolor", "#010203")
                canvas = tk.Canvas(overlay, bg="#010203", highlightthickness=0)
                canvas.pack(fill="both", expand=True)
            else:
                overlay = self.windows[index]
                canvas = overlay.winfo_children()[0]
                canvas.delete("all")
            overlay.attributes("-alpha", settings["marker_opacity"] / 100)
            overlay.geometry(f"{r-l}x{b-t}+{l}+{t}")
            if settings["arrows"]:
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
                if settings["coords"] and 0 <= x < r-l and 0 <= y < b-t:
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
            if overlay.state() == "withdrawn":
                overlay.deiconify()
            win.user.SetWindowPos(hwnd, -1, l, t, r-l, b-t, 0x0010)
