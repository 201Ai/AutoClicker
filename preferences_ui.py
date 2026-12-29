"""View preferences and short, volume-adjustable status tones."""
from functools import lru_cache
import io
import math
import threading
import tkinter as tk
from tkinter import ttk
import wave
import webbrowser
import winsound

from appearance import integer_slider, show_dialog
from storage import VERSION, SOUNDS


@lru_cache(maxsize=24)
def tone(name, volume):
    hz = {"开始": 740, "停止": 390, "采集": 980, "完成": 880, "异常停止": 245}[name]
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 1, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(round(128 + volume * math.sin(math.pi*i/1920)
                                   * math.sin(math.tau*hz*i/16000)) for i in range(1920)))
    return out.getvalue()


def notify(settings, name):
    volume = settings["sounds"][name]
    if volume:
        def play():
            try:
                winsound.PlaySound(tone(name, volume), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except RuntimeError:
                pass
        threading.Thread(target=play, daemon=True).start()


class Preferences(tk.Toplevel):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.withdraw()
        self.attributes("-alpha", 0)
        self.title("设置")
        self.transient(parent)
        self.resizable(False, False)
        self.result = None
        tabs = ttk.Notebook(self)
        tabs.pack(padx=12, pady=12)
        general, audio, about = [ttk.Frame(tabs, padding=16) for _ in range(3)]
        for tab, label in zip((general, audio, about), ("常规", "提示音", "关于")):
            tabs.add(tab, text=label)
        fields = {}
        for label, key, choices in [("主题", "theme", ("跟随系统", "浅色", "深色")),
                                    ("启停热键", "trigger", ("切换", "按住"))]:
            row = ttk.Frame(general)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=12).pack(side="left")
            fields[key] = tk.StringVar(value=app.settings[key])
            for value in choices:
                ttk.Radiobutton(row, text=value, variable=fields[key], value=value).pack(side="left", padx=6)
        ttk.Label(general, text="按住模式仅支持单键，松开即停止。按钮仍可点击启停。", style="Muted.TLabel").pack(pady=6)

        def slider(tab, label, initial, minimum=0):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=13).pack(side="left")
            return integer_slider(row, label, initial, minimum, 100)

        opacity = slider(general, "迷你窗透明度", app.settings["mini_opacity"], 30)
        volumes = {name: slider(audio, name, app.settings["sounds"][name]) for name in SOUNDS}
        ttk.Label(audio, text="音量设为 0% 即可关闭对应提示音。").pack(anchor="w")
        def mute():
            for control in volumes.values():
                control.set(0)
        ttk.Button(audio, text="全部关闭", command=mute).pack(anchor="e")
        ttk.Label(about, text=f"AutoClicker  连点器  v{VERSION}", style="Accent.TLabel").pack(pady=16)
        url = "https://github.com/201Ai/AutoClicker"
        ttk.Button(about, text=url, command=lambda: webbrowser.open(url)).pack()
        def save():
            self.result = dict(theme=fields["theme"].get(), trigger=fields["trigger"].get(),
                               mini_opacity=opacity.get(), sounds={k: v.get() for k, v in volumes.items()})
            self.destroy()
        ttk.Button(self, text="保存", command=save).pack(side="right", padx=12, pady=(0, 12))
        ttk.Button(self, text="取消", command=self.destroy).pack(side="right", pady=(0, 12))
        show_dialog(self, parent)
