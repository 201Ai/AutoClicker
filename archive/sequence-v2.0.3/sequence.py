"""Session-only sequence editor. The application's poll loop owns completion."""
from copy import deepcopy
import time
import tkinter as tk
from tkinter import messagebox, ttk

from core import windows_input as win
from core.plans import sequence
from core.runner import End, Halt
from core.storage import protection
from ui.appearance import show_dialog
from ui.preferences_ui import notify


def positive(text):
    if not text.isascii() or not text.isdecimal() or len(text) > 5 or int(text) == 0:
        raise ValueError("请填写 1 至 99999 的整数")
    return int(text)


class SequenceDialog(tk.Toplevel):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.title("任务列表")
        self.app = app
        self.rows = app.sequence_rows
        self.running = False
        self.closing = False
        self.space_down = False
        self.bind("<KeyRelease-space>", self.release_space)
        self.bind("<FocusOut>", self.release_space)
        self.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="仅限未绑定窗口的方案，退出程序后清空。列表覆盖方案轮数，停止条件仍生效。").pack(anchor="w")
        top = ttk.Frame(body)
        top.pack(fill="x", pady=8)
        self.profile = ttk.Combobox(top, state="readonly", values=list(app.profiles), width=19)
        self.profile.set(app.current)
        self.mode = ttk.Combobox(top, state="readonly", values=("轮数", "运行秒数", "等待秒数"), width=10)
        self.mode.current(0)
        self.amount = ttk.Entry(top, width=7)
        self.amount.insert(0, "1")
        add = ttk.Button(top, text="添加", command=self.add)
        remove = ttk.Button(top, text="移除", command=self.remove)
        self.controls = [self.profile, self.mode, self.amount, add, remove]
        for widget in self.controls:
            widget.pack(side="left", padx=3)
        self.table = ttk.Treeview(body, columns=("n", "name", "type", "value"),
                                  show="headings", height=7, selectmode="browse")
        for key, label, width in zip(self.table["columns"], ("顺序", "方案", "条件", "数值"), (55, 220, 110, 80)):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, anchor="center")
        self.table.pack(fill="both", expand=True)
        self.refresh()
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=9)
        ttk.Label(actions, text="整表重复次数").pack(side="left")
        self.repeats = ttk.Entry(actions, width=7)
        self.repeats.insert(0, app.sequence_repeats)
        self.controls.append(self.repeats)
        self.repeats.pack(side="left", padx=6)
        self.start_btn = ttk.Button(actions, text="启动列表", command=self.start)
        self.controls.append(self.start_btn)
        self.pause_btn = ttk.Button(actions, text="暂停", command=self.pause, state="disabled")
        self.stop_btn = ttk.Button(actions, text="停止", command=app.runner.stop, state="disabled")
        for button in (self.stop_btn, self.pause_btn, self.start_btn):
            button.pack(side="right", padx=3)
        self.space_conflict = any(win.key_code(value) == (0, 32) for key, value in app.keys.items()
                                  if key in ("f4_hotkey", "panic_hotkey", "pause_hotkey"))
        tip = "空格已用于全局热键，请使用暂停按钮。" if self.space_conflict else "弹窗内按空格暂停或继续。"
        if app.keys.get("pause_hotkey"):
            tip += "全局暂停/继续 " + win.show_key(app.keys["pause_hotkey"]) + "。"
        ttk.Label(body, text=tip + "启停键可停止整表。", wraplength=460,
                  style="Muted.TLabel").pack(anchor="w")
        self.status = ttk.Label(body, wraplength=460, style="Accent.TLabel")
        self.status.pack(fill="x", pady=5)
        for widget in [self, self.table, *self.controls, self.pause_btn, self.stop_btn]:
            widget.bind("<space>", self.space)
        show_dialog(self, parent)

    def refresh(self):
        self.table.delete(*self.table.get_children())
        for i, (name, mode, amount, _) in enumerate(self.rows):
            self.table.insert("", "end", iid=str(i), values=(i+1, name, mode, amount))
        if self.rows:
            self.table.see(str(len(self.rows)-1))

    def add(self):
        try:
            amount = positive(self.amount.get())
            mode = self.mode.get()
            name = "" if mode == "等待秒数" else self.profile.get()
            profile = self.app.profiles.get(name)
            row = (name, mode, amount, deepcopy(profile))
            sequence([row], self.app.profiles, self.app.targets, win.monitors(), False)
            self.rows.append(row)
            self.refresh()
            self.status.configure(text="")
        except (ValueError, Halt) as exc:
            self.status.configure(text=str(exc))

    def remove(self):
        if self.table.selection():
            self.rows.pop(int(self.table.selection()[0]))
            self.refresh()

    def start(self):
        app = self.app
        if self.closing or app.runner.busy or app.minimized or app.closing:
            return
        try:
            repeats = positive(self.repeats.get())
            entries = sequence(self.rows, app.profiles, app.targets, win.monitors(),
                               app.settings["backend"] == "Windows 原生", protection(app.settings))
            for entry in entries:
                for index, step in enumerate(entry.task.points, 1):
                    app._check_corner(step.xy, f"「{entry.name}」第 {index} 个点位")
            app.sequence_active = True
            if not app._bind() or time.monotonic() < app.panic_until:
                raise Halt("请检查快捷键或稍后重试")
            app.runner.excluded_window = win.user.GetAncestor(self.winfo_id(), 2)
            app.run_name = "任务列表"
            app.runner.start_sequence(entries, repeats)
        except (Halt, ValueError, RuntimeError) as exc:
            app.sequence_active = False
            app.runner.excluded_window = None
            app._bind()
            self.status.configure(text=str(exc))
            return
        notify(app.settings, "开始")
        self.running = True
        self.table.focus_set()
        for widget in self.controls:
            widget.state(["disabled"])
        self.pause_btn.state(["!disabled"])
        self.stop_btn.state(["!disabled"])
        self.watch()

    def watch(self):
        runner = self.app.runner
        if runner.busy:
            self.pause_btn.configure(text="继续" if runner.paused.is_set() else "暂停")
            state = runner.resume_notice or ("暂停中" if runner.paused.is_set() else runner.waiting_for or "运行中")
            if self.app.key_warning:
                state += " · " + self.app.key_warning
            self.status.configure(text=f"{state} · {runner.stage} · 本项点击 {runner.count} 次")
            self.after(80, self.watch)
            return
        self.running = False
        for widget in self.controls:
            widget.state(["!disabled"])
        self.pause_btn.configure(text="暂停", state="disabled")
        self.stop_btn.state(["disabled"])
        result = "任务列表已执行完成" if runner.kind is End.COMPLETE else runner.reason or runner.result
        self.status.configure(text=result + (" · " + runner.notice if runner.notice else ""))

    def space(self, event):
        if self.running:
            if not self.space_conflict and not self.space_down:
                self.space_down = True
                self.pause()
            return "break"

    def release_space(self, event):
        self.space_down = False

    def pause(self):
        if not self.app.sequence_confirming:
            self.app.runner.toggle_pause()
            self.pause_btn.configure(text="继续" if self.app.runner.paused.is_set() else "暂停")

    def close(self):
        if self.app.sequence_confirming:
            return
        runner = self.app.runner
        if runner.busy and not runner.event.is_set() and not runner.result:
            self.app.sequence_confirming = True
            was_paused = runner.paused.is_set()
            runner.paused.set()
            self.after(15, self.confirm_close, was_paused)
            return
        self.finish_close()

    def confirm_close(self, was_paused):
        runner = self.app.runner
        if runner.busy and not runner.event.is_set() and not runner.result:
            if not runner.pause_ready.is_set():
                self.after(15, self.confirm_close, was_paused)
                return
            try:
                confirmed = messagebox.askyesno("关闭任务列表",
                    "任务列表尚未结束，关闭将停止当前任务。是否停止并关闭？",
                    parent=self, default="no")
            finally:
                self.app.sequence_confirming = False
            if not confirmed:
                if not was_paused:
                    runner.paused.clear()
                return
            runner.stop("已关闭任务列表，连点已停止")
        self.app.sequence_confirming = False
        self.finish_close()

    def finish_close(self):
        self.closing = True
        if self.app.runner.busy:
            self.after(50, self.finish_close)
            return
        self.app.sequence_repeats = self.repeats.get()
        self.destroy()
