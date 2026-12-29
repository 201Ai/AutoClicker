"""Appearance and transient hints for the desktop UI."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, simpledialog
import windows_input as win
import winreg

ICON = Path(__file__).with_name("AutoClicker.ico")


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
    app._status(*app.last_message)


def integer_slider(row, title, initial, low, high, suffix="%"):
    value = tk.IntVar(row, initial)
    number = ttk.Label(row, width=6, anchor="e")
    def update(raw):
        value.set(round(float(raw)))
    def display(*_):
        number.config(text=f"{value.get()}{suffix}")
        if float(control.get()) != value.get():
            position.set(value.get())
    position = tk.DoubleVar(row, initial)
    control = ttk.Scale(row, from_=low, to=high, length=200, variable=position, command=update)
    control.position = position
    control.pack(side="left", fill="x", expand=True)
    number.pack(side="left", padx=6)
    hint(control, f"{title}，范围 {low}～{high}{suffix}")
    value.trace_add("write", display)
    display()
    return value


def show_dialog(dialog, parent, focus=None):
    """Position all app-owned dialogs against their visible owner."""
    previous = parent.grab_current()
    dialog.withdraw()
    dialog.transient(parent)
    dialog.attributes("-alpha", 0)
    add_hints(dialog)
    dialog.update_idletasks()
    bounds = win.frame_rect(parent)
    size = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x, y = win.centered(bounds, size, win.work_area(bounds))
    dialog.geometry(f"+{x}+{y}")
    dialog.deiconify()
    dialog.wait_visibility()
    win.align_window(dialog, bounds)
    dialog.attributes("-alpha", 1)
    dialog.grab_set()
    (focus or dialog).focus_set()
    dialog.wait_window()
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
        hint(entry, self.prompt)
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
    "固定点位": "按方案中的点位顺序点击", "跟随鼠标": "在鼠标当前位置点击",
    "新建方案": "创建一个空的固定点位方案", "保存备份": "立即备份所有方案和设置",
    "备份管理": "导入、导出、恢复或清理备份", "编辑": "修改选中点位的参数",
    "上移": "将选中点位向前移动", "下移": "将选中点位向后移动",
    "删除": "删除选中的点位", "清空": "移除当前方案的所有点位",
    "撤销": "撤销上一次点位修改", "标记设置": "调整屏幕标记的外观和显示内容",
    "绑定窗口": "限制点击范围并在目标失焦时停止", "解除绑定": "取消当前模式的窗口限制",
    "应用到选中点位": "更新所选点位的按键、次数和运行后暂停时间",
    "兼容点击": "绑定窗口后通过系统输入点击", "左键": "使用鼠标左键", "右键": "使用鼠标右键",
    "确定": "确认当前选择", "保存": "保存更改并关闭窗口", "取消": "放弃本次编辑并关闭",
    "关闭": "返回主窗口", "清除": "取消当前方案热键", "全部关闭": "将所有提示音音量设为零",
    "设置": "打开主题、启停方式与提示音设置", "展开": "在迷你窗当前位置展开主窗口",
    "恢复所选备份": "用所选备份替换全部方案和设置", "清理旧备份": "清理超期或超量的自动备份",
    "删除所选备份": "确认后删除所选备份文件", "3 秒后重新采集": "三秒后记录鼠标位置",
    "设置分组": "批量指定分组，留空可取消分组", "重命名": "修改所选方案的名称",
    "删除方案": "确认后删除所选方案及全部点位", "收藏": "收藏选中的方案", "取消收藏": "从收藏中移除所选方案",
    "导入方案": "合并方案，点击保存后生效", "导出所选": "将所选方案写入 JSON 文件",
    "导入备份": "添加一份手动备份，不更改当前配置", "导出备份": "将所选备份另存为 JSON 文件",
    "切换": "按一次启动，再按一次停止", "按住": "按住单键运行，松开停止",
    "跟随系统": "使用 Windows 应用主题", "深色": "使用深色界面", "浅色": "使用浅色界面",
}


def add_hints(parent):
    for widget in parent.winfo_children():
        if isinstance(widget, (ttk.Button, ttk.Checkbutton, ttk.Radiobutton)):
            label = widget.cget("text")
            if label in TIPS:
                hint(widget, lambda w=widget: TIPS.get(w.cget("text"), ""))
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
