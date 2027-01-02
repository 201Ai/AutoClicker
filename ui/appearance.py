"""Appearance and transient hints for the desktop UI."""
from pathlib import Path
from math import cos, pi, sin
from PIL import Image, ImageDraw, ImageTk
import logging
import tkinter as tk
from tkinter import ttk, simpledialog
from core import windows_input as win
import winreg

ICON = Path(__file__).resolve().parent.parent.joinpath("AutoClicker.ico")


def button_icons(root, dark):
    """Draw the shared button symbols independently of the system font."""
    color = "#edf3fc" if dark else "#162334"
    size = max(14, round(root.winfo_fpixels("11p")))
    icons = {}
    for name in ("play", "stop", "settings", "expand", "emergency"):
        image = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(image)
        if name == "play":
            draw.polygon([(16, 9), (51, 32), (16, 55)], fill=color)
        elif name == "stop":
            draw.rectangle((13, 13, 50, 50), fill=color)
        elif name == "expand":
            draw.rectangle((4, 11, 59, 22), fill=color)
            draw.polygon([(19, 32), (45, 32), (32, 53)], fill=color)
        elif name == "emergency":
            draw.ellipse((4, 4, 59, 59), fill=color)
            draw.rectangle((13, 27, 50, 36), fill=(0, 0, 0, 0))
        elif name == "settings":
            teeth = []
            for tooth in range(8):
                for offset, radius in ((-0.50, 23), (-0.28, 29), (0.28, 29), (0.50, 23)):
                    angle = (tooth + offset) * pi / 4
                    teeth.append((32 + radius * cos(angle), 32 + radius * sin(angle)))
            draw.polygon(teeth, fill=color)
            draw.ellipse((22, 22, 42, 42), fill=(0, 0, 0, 0))
        icons[name] = ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=root)
    return icons


def dark_mode(theme):
    if theme != "跟随系统":
        return theme == "深色"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
    except OSError:
        return False


def appearance(app):
    dark = app.dark = dark_mode(app.settings["theme"])
    root = app.root
    style = ttk.Style(root)
    if "night" not in style.theme_names():
        style.theme_use("vista")
        layout = style.layout("Horizontal.TScale")
        style.theme_create("night", parent="clam")
        style.theme_use("night")
        for element in ("Scale.focus", "Horizontal.Scale.trough", "Horizontal.Scale.track",
                        "Horizontal.Scale.slider"):
            style.element_create(element, "from", "vista")
        style.layout("Horizontal.TScale", layout)
    style.theme_use("night" if dark else "vista")
    paper = "#202632" if dark else "SystemButtonFace"
    ink = "#edf3fc" if dark else "#162334"
    field = "#151c27" if dark else "white"
    muted = "#a9bed9" if dark else "#526781"
    root.configure(background=paper)
    root.option_add("*TCombobox*Listbox.background", field)
    root.option_add("*TCombobox*Listbox.foreground", ink)
    if dark:
        style.configure(".", background=paper, foreground=ink, fieldbackground=field,
                        bordercolor="#495970", lightcolor=paper, darkcolor=paper,
                        arrowcolor=ink, insertcolor=ink, selectbackground="#235eb0",
                        selectforeground="white", troughcolor="#121a26")
        style.map(".", foreground=[("disabled", "#8793a6")])
        style.configure("TButton", anchor="center", background="#31425b", borderwidth=1, relief="raised", padding=(4, 5))
        style.configure("TRadiobutton", indicatormargin=(1, 3, 5, 3), indicatorsize=13)
        style.map("TRadiobutton", indicatorbackground=[("selected", "#65aeff"), ("!selected", "#728299")])
        for name in ("TButton", "TCheckbutton", "TRadiobutton", "TMenubutton"):
            style.map(name, background=[("pressed", "#24599f"), ("active", "#384760")])
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            style.map(name, fieldbackground=[("disabled", "#313b4b"), ("readonly", field)],
                      foreground=[("disabled", "#a3aebe"), ("readonly", ink)])
        style.configure("Treeview", background=field, fieldbackground=field)
        style.map("Treeview", background=[("selected", "#24599f")], foreground=[("selected", "white")])
        style.configure("Treeview.Heading", background="#344156", foreground=ink)
        style.configure("Horizontal.TProgressbar", background="#438ee9")
    style.configure("Muted.TLabel", foreground=muted)
    style.configure("Accent.TLabel", foreground="#91c7ff" if dark else "#164988")
    style.configure("Points.Treeview", rowheight=max(26, round(root.winfo_fpixels("0.22i"))))
    app.tree.tag_configure("alt", background="#283448" if dark else "#edf4fe")
    app.time_hint.configure(bg=field)
    if hasattr(app, "canvas"):
        app.canvas.configure(bg=paper)
    if not hasattr(app, "_icons_by_theme"):
        app._icons_by_theme = {theme: button_icons(root, theme) for theme in (False, True)}
    app.icons = app._icons_by_theme[dark]
    app.pref_btn.configure(image=app.icons["settings"], compound="left")
    # Size the cells independently of their content so plain captions stay centered.
    root.update_idletasks()
    width = max(round(root.winfo_fpixels("0.8i")), *(button.winfo_reqwidth() for button in app.upper_buttons))
    height = max(button.winfo_reqheight() for button in app.upper_buttons)
    for button in app.upper_buttons:
        button.master.configure(width=width, height=height)
    app._status(*app.last_message)


def integer_slider(row, title, initial, low, high, suffix="%"):
    value = tk.IntVar(row, initial)
    number = ttk.Label(row, width=6, anchor="e")
    def update(raw):
        value.set(max(low, min(high, round(float(raw)))))
    def display(*_):
        number.config(text=f"{value.get()}{suffix}")
        if float(control.get()) != value.get():
            position.set(value.get())
    position = tk.DoubleVar(row, initial)
    control = ttk.Scale(row, from_=low, to=high, length=200, variable=position, command=update)
    def step(delta):
        if not control.instate(["disabled"]):
            control.set(value.get() + delta)
        return "break"
    control.bind("<Left>", lambda _: step(-1))
    control.bind("<Right>", lambda _: step(1))
    control.position = position
    control.pack(side="left", fill="x", expand=True)
    number.pack(side="left", padx=6)
    hint(control, f"{title}，范围 {low}～{high}{suffix}")
    value.trace_add("write", display)
    display()
    return value


def show_dialog(dialog, parent, focus=None, *, beside=False):
    """Position all app-owned dialogs against their visible owner."""
    previous = parent.grab_current()
    dialog.withdraw()
    dialog.transient(parent)
    dialog.attributes("-alpha", 0)
    add_hints(dialog)
    dialog.update_idletasks()
    bounds = win.frame_rect(parent)
    area = win.work_area(bounds)
    # Reduce list rows first, retaining built-in list scrolling and the action area.
    def fit_lists(parent):
        for child in parent.winfo_children():
            if isinstance(child, (ttk.Treeview, tk.Text)):
                while dialog.winfo_reqheight() > area[3]-area[1]-68 and int(child.cget("height")) > 2:
                    child.configure(height=int(child.cget("height"))-1)
                    dialog.update_idletasks()
            elif isinstance(child, ttk.Frame):
                fit_lists(child)
    fit_lists(dialog)
    size = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    dialog.minsize(*size)
    position = win.beside if beside else win.centered
    x, y = position(bounds, size, win.work_area(bounds))
    dialog.geometry(f"+{x}+{y}")
    dialog.deiconify()
    dialog.wait_visibility()
    win.align_window(dialog, bounds, position)
    if dialog.resizable()[0]:
        def minimum(event):
            if event.widget is dialog and dialog.winfo_exists():
                requested = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
                if dialog.minsize() != requested:
                    dialog.minsize(*requested)
        dialog.bind("<Configure>", minimum, add="+")
    shift = win.clear_dialog(bounds, win.frame_rect(dialog), win.work_area(bounds)) if beside else None
    if shift:
        parent.move(*shift)
    dialog.attributes("-alpha", 1)
    dialog.grab_set()
    (focus or dialog).focus_set()
    try:
        dialog.wait_window()
    finally:
        if shift and parent.winfo_exists():
            parent.move(*bounds[:2])
    if previous and previous.winfo_exists():
        previous.grab_set()
    if parent.winfo_viewable():
        parent.focus_set()


class Dialog(simpledialog.Dialog):
    def __init__(self, parent, title):
        tk.Toplevel.__init__(self, parent)
        self.withdraw()
        self.parent = parent
        self.result = None
        self.title(title)
        body = ttk.Frame(self)
        self.initial_focus = self.body(body) or self
        body.pack(padx=5, pady=5)
        self.buttonbox()
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        show_dialog(self, parent, self.initial_focus)


class NameDialog(Dialog):
    def body(self, master):
        ttk.Label(master, text=self.prompt).pack(anchor="w", pady=6)
        entry = ttk.Entry(master, width=32)
        entry.pack(pady=4)
        entry.insert(0, self.initial)
        entry.selection_range(0, "end")
        return entry

    def buttonbox(self):
        row = ttk.Frame(self)
        row.pack(pady=8)
        ttk.Button(row, text="确定", command=self.ok).pack(side="left", padx=4)
        ttk.Button(row, text="取消", command=self.cancel).pack(side="left")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = self.initial_focus.get()

    def __init__(self, parent, title, prompt, initial):
        self.prompt, self.initial = prompt, initial
        super().__init__(parent, title)


def ask_name(title, prompt, *, parent, initialvalue=""):
    return NameDialog(parent, title, prompt, initialvalue).result


TIPS = {
    "保存备份": "保存所有方案和设置",
    "备份管理": "导入、导出、恢复或清理备份",
    "撤销": "撤销上一次点位修改",
    "绑定窗口": "仅在目标窗口内点击，失焦等待时间可在「设置 → 高级」中调整",
    "应用到选中点位": "更新所选点位的按键方式、次数和点击后暂停",
    "清除热键": "立即移除所选方案的热键",
    "恢复所选备份": "替换全部方案和设置",
    "设置分组": "可批量设置，留空取消分组",
    "删除方案": "同时删除方案内的所有点位",
    "导入方案": "同名方案可选择覆盖、保留两者或跳过",
    "导出方案": "仅导出所选方案及方案热键",
    "导入备份": "添加一份手动备份，不更改当前配置",
    "导出备份": "将所选备份另存为 JSON 文件",
    "切换": "按一次启动，再按一次停止",
}


def add_hints(parent):
    for widget in parent.winfo_children():
        if isinstance(widget, (ttk.Button, ttk.Checkbutton, ttk.Radiobutton)):
            label = widget.cget("text")
            if label in TIPS:
                hint(widget, TIPS[label])
            elif label.startswith("https://"):
                hint(widget, "在浏览器中打开项目主页")
        elif isinstance(widget, (ttk.Frame, ttk.LabelFrame, ttk.Notebook)):
            add_hints(widget)


def hint(widget, text):
    if hasattr(widget, "_hint"):
        widget._hint = text
        return
    widget._hint = text
    timer = popup = None

    def hide(event=None):
        nonlocal timer, popup
        if timer:
            widget.after_cancel(timer)
            timer = None
        if popup:
            popup.destroy()
            popup = None

    def show():
        try:
            show_hint()
        except (tk.TclError, OSError):
            logging.warning("悬停提示不可用", exc_info=True)
            hide()

    def show_hint():
        nonlocal popup, timer
        timer = None
        if not widget.winfo_viewable():
            return
        label = widget._hint() if callable(widget._hint) else widget._hint
        if not label:
            return
        popup = tk.Toplevel(widget)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        ttk.Label(popup, text=label, padding=6, wraplength=340, relief="solid", borderwidth=1).pack()
        popup.update_idletasks()
        x, y = widget.winfo_rootx(), widget.winfo_rooty()
        left, top, right, bottom = win.work_area((x, y, x+widget.winfo_width(), y+widget.winfo_height()))
        width, height = popup.winfo_reqwidth(), popup.winfo_reqheight()
        x = max(left, min(x, right-width))
        below = y + widget.winfo_height() + 5
        y = below if below+height <= bottom else max(top, y-height-5)
        popup.geometry(f"+{x}+{y}")
        popup.deiconify()
        timer = widget.after(3500, hide)

    def enter(event):
        nonlocal timer
        hide()
        if not event.state & 0x700:
            timer = widget.after(550, show)

    widget.bind("<Enter>", enter, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<KeyPress>", "<FocusOut>", "<Unmap>", "<Destroy>"):
        widget.bind(event, hide, add="+")

def bind_row_drag(tree, begin, drop):
    """Use the same row boundary for the guide and the final insertion."""
    bar = tk.Frame(tree, bg="#2386ed", height=4)
    source = None
    start = 0

    def reset(event=None):
        nonlocal source
        source = None
        bar.place_forget()

    def press(event):
        nonlocal source, start
        reset()
        item = tree.identify_row(event.y)
        if item and not event.state & 5:
            source = begin(item)
            start = event.y

    def boundary(event):
        if source is None or abs(event.y - start) < 6:
            return None
        item = tree.identify_row(event.y)
        if not item:
            children = tree.get_children()
            if not children:
                return None
            visible = (name for name in (children if event.y < start else reversed(children)) if tree.bbox(name))
            item = next(visible, None)
            if item is None:
                return None
        box = tree.bbox(item)
        if not box:
            return None
        _, y, _, h = box
        after = event.y >= y + h / 2
        return tree.index(item) + after, y + h * after

    def motion(event):
        if source is not None and (event.y < 0 or event.y >= tree.winfo_height()):
            tree.yview_scroll(-1 if event.y < 0 else 1, "units")
            tree.update_idletasks()
        target = boundary(event)
        if target is None:
            bar.place_forget()
            return
        y = min(target[1] - 2, tree.winfo_height() - 4)
        bar.place(x=2, y=max(0, y), relwidth=1, width=-4)
        bar.lift()
        return "break"

    def release(event):
        target, picked = boundary(event), source
        reset()
        if target is not None:
            drop(picked, target[0])
            return "break"

    tree.bind("<ButtonPress-1>", press)
    tree.bind("<B1-Motion>", motion)
    tree.bind("<ButtonRelease-1>", release)
    tree.bind("<Escape>", reset)
    tree.bind("<Unmap>", reset)
