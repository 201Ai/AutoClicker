"""View preferences and short, volume-adjustable status tones."""
from functools import lru_cache
from array import array
import io
import logging
import math
from pathlib import Path
import threading
import queue
from core.updates import latest_message
import time
import tkinter as tk
from tkinter import ttk
import wave
import webbrowser
import winsound

from ui.appearance import hint, integer_slider, show_dialog
from core.storage import VERSION, MIN_OPACITY, KEY_LABELS, PROTECTION_RANGES
from core.windows_input import show_key


# Original UI cues: (duration in ms, start Hz, end Hz, gain). Zero gain is a gap.
CUES = {
    "开始": ((92, 480, 850, .55),),
    "停止": ((100, 640, 340, .52),),
    "采集": ((42, 1150, 970, .40),),
    "完成": ((53, 690, 740, .45), (24, 0, 0, 0), (95, 920, 960, .52)),
    "异常提示音": ((86, 665, 638, .60), (18, 0, 0, 0), (236, 442, 430, .62)),
}
RATE = 16000
_last_played = {}


@lru_cache(maxsize=24)
def tone(name, volume):
    samples = array("h")
    for ms, start, end, gain in CUES[name]:
        count = RATE * ms // 1000
        for i in range(count):
            t = i / (count - 1)
            phase = math.tau * i / RATE * (start + (end - start) * t / 2)
            # Smooth edges keep short sounds free of clicks.
            envelope = math.sin(math.pi / 2 * min(1, t * 6, (1 - t) * 2)) ** 2
            signal = math.sin(phase)
            if name == "异常提示音":
                # A rounded, resonant error chime with a short attack and a lower tail.
                envelope = (1 - math.exp(-i / 45)) * (1 - t) ** 1.6
                signal = (.68 * math.sin(phase) + .19 * math.sin(phase * 1.504)
                          + .13 * math.sin(phase * 2.02) * (1 - t))
            samples.append(round(32767 * volume / 100 * gain * envelope * signal))
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", ""))
        wav.writeframes(samples.tobytes())
    return out.getvalue()


def notify(settings, name):
    sounds = settings["sounds"]
    group = "alert" if name == "异常提示音" else "normal"
    if sounds["muted"] or not sounds[group]:
        return
    volume = sounds["volume"]
    if volume:
        now = time.monotonic()
        # Do not interrupt a warning with a routine cue or repeat it on rapid retries.
        if now - _last_played.get("异常提示音", -1) < (.55 if group == "alert" else .30):
            return
        if now - _last_played.get(name, -1) < .12:
            return
        _last_played[name] = now

        def play():
            try:
                winsound.PlaySound(tone(name, volume), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except (RuntimeError, OSError, ValueError):
                logging.warning("提示音播放失败", exc_info=True)
        try:
            threading.Thread(target=play, daemon=True).start()
        except RuntimeError:
            logging.warning("提示音线程无法启动", exc_info=True)


def show_license(parent):
    dialog = tk.Toplevel(parent)
    dialog.withdraw()
    dialog.title("AutoClicker 非商业许可协议")
    body = ttk.Frame(dialog, padding=12)
    body.pack(fill="both", expand=True)
    text = tk.Text(body, width=60, height=15, wrap="char", font="TkDefaultFont",
                   padx=12, pady=8, spacing3=5, borderwidth=0)
    bar = ttk.Scrollbar(body, command=text.yview)
    bar.pack(side="right", fill="y")
    text.configure(yscrollcommand=bar.set)
    text.pack(fill="both", expand=True)
    try:
        content = Path(__file__).resolve().parent.parent.joinpath("LICENSE").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        content = "未能读取许可协议，请检查安装目录中的 LICENSE 文件。"
    text.insert("1.0", content)
    text.configure(state="disabled")
    ttk.Button(dialog, text="关闭", command=dialog.destroy).pack(pady=(0, 12))
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    show_dialog(dialog, parent, text)


def preference_locks(app):
    """Return the unavailable settings and their reasons for the current view."""
    locks = {}
    if not app._can_edit_points():
        locks["f2_hotkey"] = "请展开主窗口，切到高级模式下的「固定点位」。"
    if app.mode != "fixed":
        for name in ("fixed_safety", "stop_on_move", "move_px"):
            locks[name] = "仅在「固定点位」模式下可调整。"
    else:
        for name in ("edge_px", "edge_ms", "wait_return"):
            locks[name] = "仅在「跟随鼠标」模式下可调整。"
    if app.mini:
        locks["minimize"] = "展开主窗口后可设置最小化行为。"
    else:
        locks["mini_opacity"] = "请在迷你窗中调节透明度并预览效果。"
    return locks


class Preferences(tk.Toplevel):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.withdraw()
        self.attributes("-alpha", 0)
        self.title("设置")
        self.configure(background=app.root.cget("background"))
        self.transient(parent)
        self.resizable(False, False)
        tabs = ttk.Notebook(self)
        tabs.pack(padx=10, pady=(10, 5))
        general, advanced, about = [ttk.Frame(tabs, padding=8) for _ in range(3)]
        for tab, label in ((general, "常规"), (advanced, "高级"), (about, "关于")):
            tabs.add(tab, text=label)

        def group(page, label):
            section = ttk.LabelFrame(page, text=label, padding=(8, 4))
            section.pack(fill="x", pady=(0, 5))
            return section

        def note(section, message):
            ttk.Label(section, text=message, style="Muted.TLabel",
                      justify="left").pack(anchor="w", pady=(1, 3))

        window = group(general, "界面与窗口")
        shortcuts = group(general, "快捷键")
        audio = group(general, "提示音")
        advanced_fields = ttk.Frame(advanced)
        advanced_fields.grid(sticky="nsew")
        ordinary = group(advanced_fields, "普通点击")
        input_safety = group(advanced_fields, "输入与未绑定窗口")
        protection_tabs = ttk.Notebook(advanced_fields)
        protection_tabs.pack(fill="both", expand=True)
        fixed, bound, follow = [ttk.Frame(protection_tabs, padding=8) for _ in range(3)]
        for page, label in ((fixed, "固定点位"), (bound, "绑定窗口"), (follow, "绑定跟随鼠标")):
            protection_tabs.add(page, text=label)
        if app.mode == "follow":
            protection_tabs.select(follow)
        number_pages = {}
        locks = preference_locks(app)
        keys = app.keys.copy()
        fields = {}

        def apply_lock(row, key):
            if key not in locks:
                return
            for widget in row.winfo_children():
                widget.state(["disabled"])
                hint(widget, locks[key])

        def choices(section, label, key, values):
            row = ttk.Frame(section)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=12).pack(side="left")
            fields[key] = tk.StringVar(value=app.settings[key])
            for value in values:
                ttk.Radiobutton(row, text=value, variable=fields[key], value=value).pack(side="left", padx=(0, 8))
            apply_lock(row, key)

        choices(window, "主题", "theme", ("跟随系统", "浅色", "深色"))
        choices(window, "最小化时", "minimize", ("保留任务栏图标", "最小化到托盘"))
        choices(shortcuts, "启停方式", "trigger", ("切换", "按住"))

        self.key_buttons = {}

        def change(action):
            if action in locks:
                return
            value = app._record(action, self, app._all_keys(keys), trigger=fields["trigger"].get())
            if value:
                keys[action] = value
                self.key_buttons[action].configure(text=show_key(value))
                dirty()

        for action, label in KEY_LABELS.items():
            row = ttk.Frame(shortcuts)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=12).pack(side="left")
            button = ttk.Button(row, text=show_key(keys[action]), command=lambda k=action: change(k))
            button.pack(side="left", fill="x", expand=True)
            self.key_buttons[action] = button
            apply_lock(row, action)
        note(shortcuts, "按住模式仅支持单键。方案热键在「方案管理」中设置。")

        choices(ordinary, "发送方式", "backend", ("PyAutoGUI", "Windows 原生"))
        note(ordinary, "默认使用 PyAutoGUI。点击异常时可尝试 Windows 原生。")
        note(ordinary, "绑定跟随鼠标的发送方式由「兼容点击」控制。")

        self.protection_fields = {}

        def toggle(section, key, label):
            row = ttk.Frame(section)
            row.pack(fill="x", pady=1)
            fields[key] = self.protection_fields[key] = tk.BooleanVar(value=app.settings[key])
            box = ttk.Checkbutton(row, text=label, variable=fields[key])
            box.pack(side="left")
            apply_lock(row, key)
            return box

        def number(section, key, *, switch=None, enabled_when=True):
            label, low, high = PROTECTION_RANGES[key]
            if section.master is protection_tabs:
                number_pages[key] = section
            row = ttk.Frame(section)
            row.pack(fill="x", pady=2)
            fields[key] = self.protection_fields[key] = tk.StringVar(value=str(app.settings[key]))
            ttk.Label(row, text=label, width=17).pack(side="left")
            box = ttk.Spinbox(row, textvariable=fields[key], from_=low, to=high, width=7)
            box.pack(side="left")
            unit = "秒" if key == "modifier_seconds" else ("毫秒" if key.endswith("_ms") else "像素")
            ttk.Label(row, text=f"{unit}（{low}～{high}）").pack(side="left", padx=(6, 0))
            apply_lock(row, key)
            if switch and key not in locks:
                def lock_value(*_):
                    box.state(["!disabled" if fields[switch].get() == enabled_when else "disabled"])
                fields[switch].trace_add("write", lock_value)
                lock_value()
            return box

        number(input_safety, "modifier_seconds")
        toggle(input_safety, "stop_on_focus", "未绑定时启用失焦保护")
        number(input_safety, "focus_ms", switch="stop_on_focus")
        note(input_safety, "窗口失焦时，等待 0 毫秒会立即停止。关闭保护可能点到其他窗口。")

        note(input_safety, "保护等待不计入运行时长。")
        toggle(fixed, "fixed_safety", "固定点位安全模式")
        legacy_move = toggle(fixed, "stop_on_move", "关闭安全模式时仍检查鼠标偏移")
        move_limit = number(fixed, "move_px")
        if "fixed_safety" not in locks:
            def update_move_controls(*_):
                safety = fields["fixed_safety"].get()
                legacy_move.state(["disabled" if safety else "!disabled"])
                move_limit.state(["!disabled" if safety or fields["stop_on_move"].get() else "disabled"])
            for key in ("fixed_safety", "stop_on_move"):
                fields[key].trace_add("write", update_move_controls)
            update_move_controls()
        note(fixed, "从点位表核对坐标，按启动即确认。安全模式下按住鼠标键会等待松开。")
        note(fixed, "检查偏移时，超限即停止。")
        for key in ("bound_focus_ms", "cover_ms", "move_ms"):
            number(bound, key)
        toggle(follow, "wait_return", "越界后一直等待返回")
        for key in ("edge_px", "edge_ms"):
            number(follow, key, switch="wait_return", enabled_when=False)
        note(follow, "限时模式下，距离或时间为 0 时越界即停。")

        def slider(tab, label, initial, minimum=0, key=None):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=12).pack(side="left")
            value = integer_slider(row, label, initial, minimum, 100)
            if key:
                apply_lock(row, key)
            return value

        self.opacity = slider(window, "迷你窗透明度", app.settings["mini_opacity"], MIN_OPACITY, "mini_opacity")
        if app.mini:
            self.opacity.trace_add("write", lambda *_: parent.attributes("-alpha", self.opacity.get() / 100))
        sounds = app.settings["sounds"]
        self.muted = sounds["muted"]
        header = ttk.Frame(audio)
        header.pack(fill="x")
        status = ttk.Label(header, style="Accent.TLabel")
        status.pack(side="left")

        def toggle_mute():
            self.muted = not self.muted
            refresh_audio()
            dirty()

        self.mute_btn = ttk.Button(header, width=11, command=toggle_mute)
        self.mute_btn.pack(side="right")
        controls = ttk.Frame(audio)
        controls.pack(fill="x")
        self.volume = slider(controls, "音效音量", sounds["volume"])
        self.switches = {}
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=2)
        for key, label, description in (("normal", "普通音效", "启动、停止、采集点位和完成"),
                                        ("alert", "异常提示音", "异常停止或自动纠正输入")):
            var = self.switches[key] = tk.BooleanVar(self, sounds[key])
            control = ttk.Checkbutton(row, text=label, variable=var)
            control.pack(side="left", padx=(0, 22))
            hint(control, description)

        def refresh_audio(*_):
            self.mute_btn.configure(text="解除静音" if self.muted else "全部静音")
            if self.muted:
                title = "已静音"
            elif not any(v.get() for v in self.switches.values()):
                title = "提示音均已关闭"
            elif not self.volume.get():
                title = "音量为 0%"
            else:
                title = "提示音已开启"
            status.configure(text=title)
            for row in controls.winfo_children():
                for widget in row.winfo_children():
                    widget.state(["disabled" if self.muted else "!disabled"])

        for var in (*self.switches.values(), self.volume):
            var.trace_add("write", refresh_audio)
        refresh_audio()

        ttk.Label(about, text=f"AutoClicker  连点器  v{VERSION}", style="Accent.TLabel").pack(pady=16)
        url = "https://github.com/201Ai/AutoClicker"
        ttk.Label(about, text="© 201Ai", style="Muted.TLabel").pack()
        links = ttk.Frame(about)
        links.pack(pady=16)
        ttk.Button(links, text="项目主页", width=15, command=lambda: webbrowser.open(url)).pack(side="left", padx=5)
        ttk.Button(links, text="非商业许可协议", width=15, command=lambda: show_license(self)).pack(side="left", padx=5)

        feedback = ttk.Label(about, wraplength=370)
        results = queue.SimpleQueue()

        def fetch():
            try:
                results.put(latest_message())
            except Exception:
                results.put("检查失败，请稍后重试或访问项目主页。")

        def receive():
            try:
                feedback.configure(text=results.get_nowait())
            except queue.Empty:
                self.after(100, receive)
            else:
                check.state(["!disabled"])

        def check_now():
            check.state(["disabled"])
            feedback.configure(text="正在检查…")
            threading.Thread(target=fetch, daemon=True).start()
            self.after(100, receive)

        check = ttk.Button(about, text="检查更新", command=check_now)
        check.pack()
        feedback.pack(pady=6)

        validation = ttk.Label(self, style="Accent.TLabel", anchor="w", wraplength=420)
        validation.pack(fill="x", padx=14, pady=(0, 5))

        def snapshot():
            sounds = {key: var.get() for key, var in self.switches.items()}
            sounds.update(muted=self.muted, volume=self.volume.get())
            values = {key: var.get() for key, var in fields.items() if key not in locks}
            values.update({key: value for key, value in keys.items() if key not in locks})
            if "mini_opacity" not in locks:
                values["mini_opacity"] = self.opacity.get()
            return dict(values, sounds=sounds)

        baseline = snapshot()

        def dirty(*_):
            validation.configure(text="")
            self.apply_btn.configure(state="normal" if snapshot() != baseline else "disabled")

        def apply(close=False):
            nonlocal baseline
            values = snapshot()
            if values != baseline:
                if values["trigger"] == "按住" and "+" in keys["f4_hotkey"]:
                    validation.configure(text="按住模式的启动/停止快捷键须为单键")
                    tabs.select(general)
                    notify(app.settings, "异常提示音")
                    return
                try:
                    normalized = values.copy()
                    for key, (label, low, high) in PROTECTION_RANGES.items():
                        if key not in values:
                            continue
                        text = values[key].strip()
                        if not (text.isascii() and text.isdecimal() and len(text) <= 5 and low <= int(text) <= high):
                            tabs.select(advanced)
                            if key in number_pages:
                                protection_tabs.select(number_pages[key])
                            validation.configure(text=f"{label}须为 {low}～{high} 的整数")
                            return
                        normalized[key] = int(text)
                    app.apply_preferences(normalized)
                    self.configure(background=app.root.cget("background"))
                except (OSError, ValueError) as exc:
                    validation.configure(text=f"未应用，{exc}")
                    if keys != app.keys:
                        tabs.select(general)
                    return
                baseline = values
                dirty()
                validation.configure(text="已应用")
            if close:
                self.destroy()

        self.apply_btn = ttk.Button(self, text="应用", command=apply, state="disabled")
        self.apply_btn.pack(side="right", padx=12, pady=(0, 12))
        ttk.Button(self, text="取消", command=self.destroy).pack(side="right", pady=(0, 12))
        ttk.Button(self, text="确定", command=lambda: apply(True)).pack(side="right", padx=12, pady=(0, 12))
        for var in (*fields.values(), *self.switches.values(), self.volume, self.opacity):
            var.trace_add("write", dirty)
        self.bind("<Escape>", lambda _: self.destroy())
        notice = ttk.Frame(advanced, padding=16)
        notice_card = ttk.Frame(notice, padding=20, borderwidth=1, relief="solid")
        notice_card.place(relx=0.5, rely=0.5, anchor="center")
        ttk.Label(notice_card, text="高级设置通常无需调整，遇到使用问题时再修改。",
                  wraplength=300, justify="left").pack(anchor="w")
        skip_notice = tk.BooleanVar(self, False)
        ttk.Checkbutton(notice_card, text="本次运行不再提醒", variable=skip_notice).pack(
            anchor="w", pady=(12, 8))

        def acknowledge():
            app.skip_advanced_notice = skip_notice.get()
            notice.grid_remove()
            advanced_fields.grid()
            tabs.focus_set()

        confirm = ttk.Button(notice_card, text="确认", command=acknowledge)
        confirm.pack(anchor="e")
        self.update_idletasks()
        advanced.rowconfigure(0, weight=1, minsize=advanced_fields.winfo_reqheight())
        advanced.columnconfigure(0, weight=1, minsize=advanced_fields.winfo_reqwidth())

        def on_tab_change(_):
            if tabs.select() != str(advanced):
                if not app.skip_advanced_notice:
                    advanced_fields.grid_remove()
                    notice.grid(row=0, column=0, sticky="nsew")
            elif not app.skip_advanced_notice and notice.winfo_manager():
                skip_notice.set(False)
                confirm.focus_set()

        tabs.bind("<<NotebookTabChanged>>", on_tab_change)
        on_tab_change(None)
        show_dialog(self, parent, beside=parent is app.mini)
