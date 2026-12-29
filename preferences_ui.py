"""View preferences and short, volume-adjustable status tones."""
from functools import lru_cache
from array import array
import io
import math
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk
import wave
import webbrowser
import winsound

from appearance import integer_slider, show_dialog
from storage import VERSION, MIN_OPACITY, KEY_LABELS
from windows_input import show_key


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
            except RuntimeError:
                pass
        threading.Thread(target=play, daemon=True).start()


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
        content = Path(__file__).with_name("LICENSE").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        content = "未能读取许可协议，请检查安装目录中的 LICENSE 文件。"
    text.insert("1.0", content)
    text.configure(state="disabled")
    ttk.Button(dialog, text="关闭", command=dialog.destroy).pack(pady=(0, 12))
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    show_dialog(dialog, parent, text)


class Preferences(tk.Toplevel):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.withdraw()
        self.attributes("-alpha", 0)
        self.title("设置")
        self.transient(parent)
        self.resizable(False, False)
        tabs = ttk.Notebook(self)
        tabs.pack(padx=12, pady=12)
        general, audio, shortcuts, about = [ttk.Frame(tabs, padding=16) for _ in range(4)]
        for tab, label in zip((general, shortcuts, audio, about), ("常规", "快捷键", "提示音", "关于")):
            tabs.add(tab, text=label)
        compact = app.settings["view"] == "简洁"
        keys = app.keys.copy()
        self.key_buttons = {}

        def change(action):
            if compact:
                return
            value = app._record(action, self, app._all_keys(keys), trigger=fields["trigger"].get())
            if value:
                keys[action] = value
                self.key_buttons[action].configure(text=show_key(value))
                dirty()

        for action, label in KEY_LABELS.items():
            row = ttk.Frame(shortcuts)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=13).pack(side="left")
            button = ttk.Button(row, text=show_key(keys[action]), command=lambda k=action: change(k),
                                state="disabled" if compact else "normal")
            button.pack(side="left", fill="x", expand=True)
            self.key_buttons[action] = button
        note = "简洁模式下仅供查看，切换到高级模式后可修改。" if compact else "方案热键请在「方案管理」中设置。"
        ttk.Label(shortcuts, text=note, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        fields = {}
        for label, key, choices in [("主题", "theme", ("跟随系统", "浅色", "深色")),
                                    ("最小化时", "minimize", ("保留任务栏图标", "最小化到托盘")),
                                    ("开始/停止", "trigger", ("切换", "按住"))]:
            row = ttk.Frame(general)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=12).pack(side="left")
            fields[key] = tk.StringVar(value=app.settings[key])
            for value in choices:
                ttk.Radiobutton(row, text=value, variable=fields[key], value=value,
                                state="disabled" if compact and key == "trigger" else "normal").pack(side="left", padx=6)
        ttk.Label(general, text="按住模式仅支持单键，松开即停止。也可使用主界面按钮。", style="Muted.TLabel").pack(pady=6)

        def slider(tab, label, initial, minimum=0):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=13).pack(side="left")
            return integer_slider(row, label, initial, minimum, 100)

        self.opacity = slider(general, "迷你窗透明度", app.settings["mini_opacity"], MIN_OPACITY)
        if app.mini:
            self.opacity.trace_add("write", lambda *_: parent.attributes("-alpha", self.opacity.get() / 100))
        sounds = app.settings["sounds"]
        self.muted = sounds["muted"]
        header = ttk.Frame(audio)
        header.pack(fill="x", pady=(0, 8))
        status = ttk.Label(header, style="Accent.TLabel")
        status.pack(side="left")

        def toggle_mute():
            self.muted = not self.muted
            refresh_audio()
            dirty()

        self.mute_btn = ttk.Button(header, width=11, command=toggle_mute)
        self.mute_btn.pack(side="right")
        ttk.Separator(audio).pack(fill="x", pady=(0, 6))
        controls = ttk.Frame(audio)
        controls.pack(fill="x")
        self.volume = slider(controls, "音效音量", sounds["volume"])
        self.switches = {}
        for key, label, note in (("normal", "普通音效", "开始、停止、采集点位和完成"),
                                  ("alert", "异常提示音", "异常停止或自动纠正输入")):
            row = ttk.Frame(controls)
            row.pack(fill="x", pady=6)
            var = self.switches[key] = tk.BooleanVar(self, sounds[key])
            ttk.Checkbutton(row, text=label, variable=var, width=13).pack(side="left")
            ttk.Label(row, text=note, style="Muted.TLabel").pack(side="left", padx=6)

        def refresh_audio(*_):
            self.mute_btn.configure(text="恢复音量" if self.muted else "全部静音")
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

        validation = ttk.Label(self, style="Accent.TLabel", anchor="w", wraplength=420)
        validation.pack(fill="x", padx=14, pady=(0, 5))

        def snapshot():
            sounds = {key: var.get() for key, var in self.switches.items()}
            sounds.update(muted=self.muted, volume=self.volume.get())
            return dict(minimize=fields["minimize"].get(), theme=fields["theme"].get(), trigger=fields["trigger"].get(),
                        mini_opacity=self.opacity.get(), sounds=sounds, **keys)

        baseline = snapshot()

        def dirty(*_):
            validation.configure(text="")
            self.apply_btn.configure(state="normal" if snapshot() != baseline else "disabled")

        def apply(close=False):
            nonlocal baseline
            values = snapshot()
            if values != baseline:
                if values["trigger"] == "按住" and "+" in keys["f4_hotkey"]:
                    validation.configure(text="按住模式的开始/停止快捷键须为单键")
                    tabs.select(shortcuts)
                    notify(app.settings, "异常提示音")
                    return
                try:
                    app.apply_preferences(values)
                except (OSError, ValueError) as exc:
                    validation.configure(text=f"未应用，{exc}")
                    if keys != app.keys:
                        tabs.select(shortcuts)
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
        show_dialog(self, parent, beside=parent is app.mini)
