"""Point and marker editors with non-activating desktop overlays."""
import ctypes as c
import math
import tkinter as tk
from tkinter import ttk, messagebox
from ui.appearance import Dialog, hint, integer_slider
from decimal import Decimal, InvalidOperation

from core import windows_input as win
from core.storage import ACTIONS, COLORS, MAX_INTERVAL, MAX_RADIUS, MIN_OPACITY, MIN_RADIUS, point, read_count
from core.runner import Halt

KEEP = "不修改"


def fmt(n):
    return format(Decimal(str(n)).normalize(), "f")


def seconds(text):
    try:
        value = float(Decimal(text.strip()))
    except (InvalidOperation, OverflowError):
        raise ValueError("请以秒为单位填写「点击后暂停」") from None
    if not math.isfinite(value):
        raise ValueError("请以秒为单位填写「点击后暂停」")
    return value


def reorder(rows, selected, before):
    picked = set(selected)
    rest = [v for i, v in enumerate(rows) if i not in picked]
    dest = sum(i not in picked for i in range(before))
    rest[dest:dest] = [rows[i] for i in sorted(picked)]
    return rest, list(range(dest, dest + len(picked)))


class Form(Dialog):
    field_width = None
    label_width = 17

    def field(self, title, value, choices=None, spin=False):
        row = ttk.Frame(self.panel)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=title, width=self.label_width).pack(side="left")
        var = tk.StringVar(row, str(value))
        if choices:
            widget = ttk.Combobox(row, textvariable=var, values=list(choices), state="readonly")
        elif spin:
            widget = ttk.Spinbox(row, textvariable=var, from_=-(2**31), to=2**31-1)
        else:
            widget = ttk.Entry(row, textvariable=var)
        if self.field_width:
            widget.configure(width=self.field_width)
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
        ttk.Button(row, text="确定", command=self.ok).pack(side="left", padx=5)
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


def pick_position(parent):
    """Consume the entire click on a transparent surface, including button-up."""
    screens = win.monitors()
    left, top = min(m[0] for m in screens), min(m[1] for m in screens)
    width = max(m[2] for m in screens) - left
    height = max(m[3] for m in screens) - top
    shield = tk.Toplevel(parent, cursor="crosshair", bg="black")
    shield.withdraw()
    shield.overrideredirect(True)
    shield.attributes("-topmost", True, "-alpha", .01)
    shield.geometry(f"{width}x{height}+{left}+{top}")
    tip = tk.Toplevel(shield)
    tip.withdraw()
    tip.overrideredirect(True)
    tip.attributes("-topmost", True)
    ttk.Label(tip, text="左键选点，ESC 或右键取消", padding=(10, 6)).pack()
    tip.update_idletasks()
    w, h = tip.winfo_reqwidth(), tip.winfo_reqheight()
    result = None
    pressed = None

    def move(x, y):
        for l, t, r, b, *_ in screens:
            if l <= x < r and t <= y < b:
                tx = x + 18 if x + 18 + w <= r else x - 18 - w
                ty = y + 22 if y + 22 + h <= b else y - 18 - h
                tip.geometry(f"+{max(l, tx)}+{max(t, ty)}")
                tip.deiconify()
                tip.lift()
                break

    def press(event):
        nonlocal pressed
        pressed = event.x_root, event.y_root

    def finish(event):
        nonlocal result
        if pressed is not None:
            result = pressed
            shield.destroy()

    for window in (shield, tip):
        window.bind("<Motion>", lambda e: move(e.x_root, e.y_root))
        window.bind("<ButtonPress-1>", press)
        window.bind("<ButtonRelease-1>", finish)
        window.bind("<ButtonRelease-3>", lambda _: shield.destroy())
        window.bind("<Escape>", lambda _: shield.destroy())
    shield.deiconify()
    shield.wait_visibility()
    shield.grab_set()
    shield.focus_force()
    move(*shield.winfo_pointerxy())
    parent.wait_window(shield)
    return result


class PointForm(Form):
    field_width = 19
    label_width = 15

    def __init__(self, parent, rows, capture, position=1, total=1, preview=None):
        self.position, self.total = position, total
        self.rows, self.capture = rows, capture
        self.batch = len(rows) > 1
        self.preview = preview
        self.picking = False
        super().__init__(parent, f"批量编辑点位参数（{len(rows)} 个）" if self.batch else "编辑点位参数")

    def fields(self):
        p = self.rows[0]
        if not self.batch:
            header = ttk.Frame(self.panel)
            header.pack(fill="x", pady=(0, 5))
            ttk.Label(header, text="顺序与坐标", style="Accent.TLabel").pack(side="left")
            if self.capture:
                self.capture_btn = ttk.Button(header, text="重新采集点位", command=self.recapture)
                self.capture_btn.pack(side="right")
            self.order = self.field("序号", self.position, spin=True)
            order = self.inputs[str(self.order)]
            order.configure(from_=1, to=self.total)
            hint(order, f"输入 1～{self.total} 的整数，保存后移到该序号，其余点位依次补位")
            self.x = self.field("X 坐标", p["x"], spin=True)
            self.y = self.field("Y 坐标", p["y"], spin=True)
            for var in (self.x, self.y):
                hint(self.inputs[str(var)], "像素坐标，整数 −2147483648～2147483647，支持负坐标")
            ttk.Separator(self.panel).pack(fill="x", pady=8)
            ttk.Label(self.panel, text="点击参数", style="Accent.TLabel").pack(anchor="w", pady=(0, 4))
            for var in (self.x, self.y, self.order):
                var.trace_add("write", self.update_marker)
            self.after_idle(self.update_marker)
        choices = list(ACTIONS.values())
        if self.batch:
            choices.insert(0, KEEP)
        self.action = self.field("按键方式", KEEP if self.batch else ACTIONS[p["button"]], choices)
        self.count = self.field("点击次数", "" if self.batch else p["count"])
        default = fmt(p["interval"])
        self.interval = self.field("点击后暂停（秒）", "" if self.batch else default)
        self.hold = self.field("长按时长（秒）", "" if self.batch else p["hold"])
        hint(self.inputs[str(self.count)], "每轮在此点位执行 1～99999 次，限整数")
        hint(self.inputs[str(self.interval)], "每次点击后暂停 0.05～9999 秒")
        self.hold_entry = self.inputs[str(self.hold)]
        hint(self.hold_entry, "左键长按 0.05～9999 秒")
        self.action.trace_add("write", self._hold_state)
        self._hold_state()
        text = "数值留空时保留各点位原值。" if self.batch else "选择“左键长按”后可设置长按时长。"
        ttk.Label(self.panel, text=text, style="Muted.TLabel").pack(pady=(8, 0))

    def _hold_state(self, *_):
        action = self.action.get()
        enabled = action == ACTIONS["hold"] or (
            action == KEEP and all(row["button"] == "hold" for row in self.rows)
        )
        self.hold_entry.config(state="normal" if enabled else "disabled")

    def update_marker(self, *_):
        if self.preview and not self.picking:
            try:
                xy = int(self.x.get()), int(self.y.get())
                number = int(self.order.get())
                if not 1 <= number <= self.total:
                    number = self.position
            except ValueError:
                self.preview(None, self.position)
                return
            self.preview(xy, number)

    def recapture(self):
        if self.picking:
            return
        self.picking = True
        if self.preview:
            self.preview(None, self.position)
        self.withdraw()
        try:
            xy = pick_position(self)
            if xy is not None:
                x, y = self.capture(xy)
                self.x.set(x)
                self.y.set(y)
        except Halt as exc:
            messagebox.showwarning("采集失败", str(exc), parent=self.parent)
        finally:
            self.deiconify()
            self.grab_set()
            self.focus_force()
            self.picking = False
            self.update_marker()

    def values(self):
        if self.picking:
            raise ValueError("请等待重新采集完成")
        changes = {}
        if not self.batch:
            raw = self.order.get().strip()
            if not raw.isdecimal() or len(raw) > len(str(self.total)) or not 1 <= int(raw) <= self.total:
                raise ValueError(f"序号须为 1 至 {self.total} 的整数")
            self.position = int(raw)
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
            choice = ttk.Radiobutton(colors, text=name, image=image, compound="left", variable=color,
                            value=name)
            choice.pack(side="left", padx=(0, 16))
            hint(choice, f"将标记改为{name}")

        self._slider("透明度", "marker_opacity", MIN_OPACITY, 100, "%")
        self._slider("半径（像素）", "radius", MIN_RADIUS, MAX_RADIUS, "")
        for label, key in (("顺序箭头", "arrows"), ("屏幕坐标", "coords")):
            row = self._row(label)
            var = tk.BooleanVar(self, self.settings[key])
            self.variables[key] = var
            for text, state in (("显示", True), ("隐藏", False)):
                choice = ttk.Radiobutton(row, text=text, variable=var, value=state)
                choice.pack(side="left", padx=(0, 24))
        for var in self.variables.values():
            var.trace_add("write", self._changed)

    def _row(self, label):
        row = ttk.Frame(self.panel)
        row.pack(fill="x", pady=7)
        ttk.Label(row, text=label, width=13).pack(side="left")
        return row

    def _slider(self, label, key, low, high, suffix):
        row = self._row(label)
        self.variables[key] = integer_slider(row, label, self.settings[key], low, high, suffix)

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

    def show(self, root, coords, selected, settings, first=1):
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
                canvas.create_text(x, y, text=str(i+first), fill="white",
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
