"""Windows 多方案连点器。UI 与配置只在 Tk 主线程访问。"""
import logging
from logging.handlers import RotatingFileHandler
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import queue
import re
import sys
import tempfile
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import windows_input as win
from runner import Halt, Runner, Task, Step, visible
from backup_dialog import BackupDialog
import target_window
from point_editor import PointForm, MarkerForm, Form, Overlay, fmt, seconds, reorder
from title_pin import TitlePin
from storage import point, read_count, limits, ACTIONS, Backups
from storage import AUTO_BACKUP_INTERVAL_SECONDS, AUTO_BACKUP_RETRY_SECONDS
from storage import DEFAULT_KEYS, MAX_INTERVAL, MAX_LOOP, VERSION, Store, options, parameters

win.dpi_aware()
import pyautogui

pyautogui.PAUSE = 0
BASE_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


def click(point, button, event):
    try:
        # Do not turn a hotkey's held modifiers into Ctrl/Alt/Shift-clicks.
        deadline = time.monotonic() + 1
        while any(win.user.GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92)):
            event.wait(0.01)
            if time.monotonic() >= deadline:
                raise Halt("修饰键未松开，已停止")
        if point is None and not event.task.points and event.task.guard:
            while True:
                hit = event.wait_for_hit()
                pyautogui.failSafeCheck()
                if event.task.guard.click_client(hit, button):
                    return
                event.wait(.005)
        # Validate the previous position before moving the pointer ourselves.
        if event.check_input:
            event.check_input()
        event.check_input = None
        if point is not None:
            pyautogui.moveTo(*point)
            if target_window.moved_too_far(pyautogui.position(), point):
                raise Halt("鼠标未到达指定点位，已停止")
        event.confirm(point)
        if point is not None and target_window.moved_too_far(pyautogui.position(), point):
            raise Halt(f"检测到鼠标移动，偏离固定点位超过 {target_window.MOUSE_STOP_RADIUS_PX} 像素")
        # Send the checked coordinates even when a small drift is tolerated.
        coords = point if point is not None else ()
        fixed_xy = point if event.task.points else None
        if button == "hold":
            pyautogui.mouseDown(*coords, button="left")
            try:
                event.check_input = target_window.InputCheck(fixed_xy, event.task.guard)
                event.wait(event.hold)
            finally:
                # Release even if the cursor moves into a fail-safe corner.
                win.user.mouse_event(4, 0, 0, 0, 0)
        else:
            pyautogui.click(*coords, button=button)
            event.check_input = target_window.InputCheck(fixed_xy, event.task.guard)
    except pyautogui.FailSafeException:
        raise Halt("触发屏幕角落保护，已停止") from None


def show_key(key):
    return "+".join(k.capitalize() for k in key.split("+"))


def parse_fields(interval, loops, button):
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", interval.strip()):
        raise ValueError("请用秒填写有效的运行后暂停时间")
    if not re.fullmatch(r"[0-9]{1,5}", loops.strip()):
        raise ValueError("方案循环次数须为 0 至 99999 的整数")
    return parameters(float(interval), int(loops), button)


def window_geometry(geo, layout, minimum):
    match = re.fullmatch(r"(\d{1,5})x(\d{1,5})\+?(-?\d{1,6})\+(-?\d{1,6})", geo)
    if match:
        w, h, x, y = map(int, match.groups())
        for left, top, right, bottom, *_ in layout:
            if left <= x < right and top <= y < bottom:
                w, h = max(w, minimum[0]), max(h, minimum[1])
                w, h = min(w, right-left-16), min(h, bottom-top-70)
                x = max(left, min(x, right-w-16))
                y = max(top, min(y, bottom-h-70))
                return f"{w}x{h}+{x}+{y}"
    return f"{minimum[0]}x{minimum[1]}"


class AutoClickerApp:
    def __init__(self, root, folder=BASE_DIR, hotkeys=win.Hotkeys, action=click):
        self.root = root
        self.root.withdraw()
        self.root.title(f"连点器  v{VERSION}")
        self.root.report_callback_exception = self._error
        self.runner = Runner(action, win.monitors)
        self.closing = self.minimized = self.modal = False
        self.revision = None
        self.poll_id = None
        self.ignore_before = 0
        self.panic_until = 0
        self.current = ""
        self.mode = "fixed"
        self.profile_store = Store(folder, "profiles")
        self.settings_store = Store(folder, "settings")
        self.stores = {"profiles": self.profile_store, "settings": self.settings_store}
        self.backups = Backups(folder)
        self.retry_backup_at = 0
        self.profiles, self.settings = self._load()
        self.keys = {k: self.settings[k] for k in DEFAULT_KEYS}
        self.mode = self.settings["mode"]
        name = self.settings["current_profile"]
        self.current = name if name in self.profiles else next(iter(self.profiles), "")
        self._build_ui()
        self._statistics()
        self._refresh()
        self.root.update_idletasks()
        size = (max(770, root.winfo_reqwidth()), max(735, root.winfo_reqheight()))
        root.minsize(*size)
        root.geometry(window_geometry(self.settings["geo"], win.monitors(), size))
        root.attributes("-topmost", self.topmost.get())
        self.events = queue.SimpleQueue()
        self.hotkeys = hotkeys(self.events.put, self._emergency)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<Unmap>", self._unmap)
        root.bind("<Map>", self._map)
        root.deiconify()
        root.update_idletasks()
        self.pin = TitlePin(root, self.topmost, self._toggle_topmost)
        self._bind()
        self._poll()

    def _toggle_topmost(self):
        self.topmost.set(not self.topmost.get())
        self.root.attributes("-topmost", self.topmost.get())
        if self._save(self.settings_store, self._settings()):
            self._status("窗口已置顶" if self.topmost.get() else "已取消窗口置顶")
        else:
            self.topmost.set(not self.topmost.get())
            self.root.attributes("-topmost", self.topmost.get())

    def _emergency(self):
        self.panic_until = self.ignore_before = time.monotonic() + 0.35
        self.runner.stop("已紧急停止")

    def _error(self, kind, error, trace):
        self.runner.stop("程序异常，已停止")
        logging.error("界面异常", exc_info=(kind, error, trace))
        if not self.closing:
            self._status("操作失败，请查看 autoclicker.log", "red")

    def _load(self):
        data = {}
        for kind, store in self.stores.items():
            try:
                data[kind] = store.load()
            except (ValueError, RecursionError):
                logging.warning("无法读取 %s", store.path.name, exc_info=True)
        if len(data) != len(self.stores):
            files, _ = self.backups.scan()
            if not files or not messagebox.askyesno(
                    "恢复配置", f"配置损坏。使用最近的有效备份 {files[0].name} 替换当前配置？",
                    parent=self.root, default="no"):
                raise ValueError("配置读取失败，未覆盖原文件。请检查 backups 目录。")
            data = self._restore_files(files[0], recovery=True)
        return data["profiles"], data["settings"]

    def _restore_files(self, path, *, recovery=False):
        data = self.backups.read(path)
        keys = {k: data["settings"][k] for k in DEFAULT_KEYS}
        win.check_keys({**keys, **self._scheme_keys(data["profiles"])})
        self.backups.restore(data, self.stores, recovery=recovery)
        return data

    def _status(self, text, color="#225c96"):
        self.status_label.config(text=text, foreground=color)

    def _save(self, store, data):
        try:
            store.save(data)
            return True
        except (OSError, ValueError) as exc:
            logging.warning("无法保存 %s", store.path.name, exc_info=True)
            self._status("保存失败，请检查配置文件和文件夹写入权限", "red")
            if not self.closing:
                self._dialog(messagebox.showerror, "保存失败", f"{store.path.name}\n{exc}")
            return False

    def _settings(self):
        geo = self.settings["geo"]
        if self.root.state() == "normal":
            geo = self.root.geometry()
        return {**self.settings, **self.keys, "geo": geo, "mode": self.mode,
                "current_profile": self.current, "topmost": self.topmost.get()}

    def _dialog(self, fn, *args, **kwargs):
        self.modal = True
        self._bind()
        try:
            return fn(*args, parent=self.root, **kwargs)
        finally:
            self.modal = False
            if not self.closing:
                self._bind()

    def _build_ui(self):
        self.undo, self.targets = {}, {}
        self.overlay = Overlay()
        self.drag = None
        self.last_stats = 0
        self.marker_preview = None
        self.mode_var = tk.StringVar(value="fixed")
        self.profile_var = tk.StringVar()
        self.topmost = tk.BooleanVar(value=self.settings["topmost"])
        self.interval_var, self.loop_var = tk.StringVar(), tk.StringVar()
        self.click_type_var = tk.StringVar()
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)

        def line(parent, gap=6):
            row = ttk.Frame(parent)
            row.pack(fill="x", pady=(0, gap))
            return row

        def button(parent, text, command, width=7, side="left"):
            b = ttk.Button(parent, text=text, width=width, command=command)
            b.pack(side=side, padx=2)
            return b

        def hotkey(parent, label, command, width):
            ttk.Label(parent, text=label).pack(side="left", padx=(5, 2))
            return button(parent, "", command, width)

        row = line(main)
        self.mode_fixed_rb = ttk.Radiobutton(row, text="固定点位", value="fixed",
                                            variable=self.mode_var, command=self._change_mode)
        self.mode_fixed_rb.pack(side="left", padx=6)
        self.mode_follow_rb = ttk.Radiobutton(row, text="跟随鼠标", value="follow",
                                             variable=self.mode_var, command=self._change_mode)
        self.mode_follow_rb.pack(side="left", padx=6)
        button(row, "恢复备份", self._restore_backup, 10, "right")
        button(row, "保存备份", self._save_backup, 10, "right")
        ttk.Label(row, text="方案循环次数").pack(side="left", padx=(14, 4))
        self.loop_spin = ttk.Spinbox(row, from_=0, to=MAX_LOOP, textvariable=self.loop_var, width=6)
        self.loop_spin.pack(side="left")
        ttk.Label(row, text="0 为无限", foreground="#526781").pack(side="left", padx=5)
        row = line(main, 8)
        self.profile_cb = ttk.Combobox(row, textvariable=self.profile_var, state="readonly", width=15)
        self.profile_cb.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.profile_cb.bind("<<ComboboxSelected>>", self._select)
        self.shortcut = hotkey(row, "方案热键", self._shortcut, 14)
        self.btn_new = button(row, "新建", self._new_profile, 6)
        self.rename = button(row, "重命名", lambda: self._profile("rename"), 7)
        self.btn_del = button(row, "删除", self._del_profile, 6)
        self.points_frame = ttk.LabelFrame(main, padding=8)
        self.points_frame.pack(fill="both", expand=True, pady=(0, 8))
        self.follow_label = ttk.Label(self.points_frame, text="每轮点击鼠标当前位置一次。绑定窗口后，仅在其内容区域内点击。", anchor="center")
        self.fixed_container = ttk.Frame(self.points_frame)
        self.fixed_container.pack(fill="both", expand=True)
        table = ttk.Frame(self.fixed_container)
        table.pack(fill="both", expand=True, pady=(0, 6))
        columns = ["序号", "X", "Y", "左键/右键", "点击次数", "运行后暂停时间"]
        style = ttk.Style(self.root)
        style.configure("Points.Treeview", rowheight=max(26, int(self.root.winfo_fpixels("0.22i"))))
        self.tree = ttk.Treeview(table, columns=columns, show="headings", height=5,
                                 selectmode="extended", style="Points.Treeview")
        for col, width in zip(columns, [58, 91, 91, 166, 108, 170]):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=width, anchor="center", minwidth=40)
        self.tree.tag_configure("alt", background="#edf4fe")
        bar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self._edit())
        self.tree.bind("<ButtonPress-1>", self._drag_start)
        self.tree.bind("<ButtonRelease-1>", self._drop)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._draw() if self.overlay.windows else None)
        for key, cmd in [("<Delete>", "delete"), ("<Control-z>", "undo"), ("<Control-a>", "all")]:
            self.tree.bind(key, lambda e, name=cmd: self._edit(name))
        row = line(self.fixed_container, 0)
        for title, op in [("编辑", "edit"), ("上移", "up"), ("下移", "down"),
                          ("删除", "delete"), ("清空", "clear"), ("撤销", "undo")]:
            button(row, title, lambda name=op: self._edit(name), 6)
        self.preview_btn = button(row, "显示点位", self._preview, 10)
        button(row, "标记设置", self._markers, 10)

        cfg = ttk.LabelFrame(main, text="点位参数设置", padding=(9, 4))
        cfg.pack(fill="x")
        row = line(cfg, 0)
        ttk.Label(row, text="运行后暂停时间（秒）").pack(side="left")
        self.interval_spin = ttk.Spinbox(row, textvariable=self.interval_var, width=8,
                                         from_=.05, to=MAX_INTERVAL, increment=.05)
        self.interval_spin.pack(side="left", padx=5)
        ttk.Label(row, text="点击次数").pack(side="left", padx=(8, 4))
        self.count_var = tk.StringVar()
        self.count_spin = ttk.Spinbox(row, from_=1, to=MAX_LOOP, textvariable=self.count_var, width=6)
        self.count_spin.pack(side="left")
        for label, key in [("左键", "left"), ("右键", "right")]:
            ttk.Radiobutton(row, variable=self.click_type_var, value=key, text=label).pack(side="left", padx=6)
        self.apply_btn = button(row, "应用到选中点位", self._apply_selected, 13, "right")

        self.rule_vars = {key: tk.StringVar() for key in ("delay", "duration", "max_clicks", "until")}
        groups = line(main, 4)
        start = ttk.LabelFrame(groups, text="启动倒计时", padding=(8, 4))
        start.pack(side="left", padx=(0, 6))
        stop = ttk.LabelFrame(groups, text="停止条件", padding=(8, 4))
        stop.pack(side="left", fill="x", expand=True)
        ttk.Entry(start, textvariable=self.rule_vars["delay"], width=7).pack(side="left", padx=3)
        ttk.Label(start, text="秒").pack(side="left")
        for label, key, width in (("运行时间（秒）", "duration", 7), ("点击次数", "max_clicks", 9),
                                  ("今日停止时间", "until", 9)):
            ttk.Label(stop, text=label).pack(side="left", padx=(4, 2))
            entry = ttk.Entry(stop, textvariable=self.rule_vars[key], width=width)
            entry.pack(side="left", padx=3)
            if key == "until":
                self.until_entry = entry
                self.time_hint = tk.Label(entry, text="HH:MM:SS", fg="#9ca3af", bg="white",
                                          borderwidth=0, padx=0, pady=0, cursor="xterm")
                self.time_hint.bind("<Button-1>", lambda event: self._focus_time())
                entry.bind("<FocusIn>", self._time_hint)
                entry.bind("<FocusOut>", self._time_hint)
                self.rule_vars[key].trace_add("write", self._time_hint)
        row = line(main, 0)
        button(row, "绑定窗口", self._choose_window, 10)
        self.unbind_btn = button(row, "解除绑定", self._unbind_window, 10)
        self.window_text = ttk.Label(row, width=38)
        self.window_text.pack(side="left", padx=10)
        self.stats = ttk.Label(main, foreground="#164988", padding=(3, 8), anchor="w")
        self.stats.pack(fill="x")
        self.progress = ttk.Progressbar(main, maximum=100)
        self.progress.pack(fill="x", pady=(0, 7))
        row = line(main, 9)
        self.start_btn = button(row, "开始", self._toggle, 20)
        self.status_label = ttk.Label(row, text="已停止", foreground="#475569", wraplength=490)
        self.status_label.pack(side="left", padx=8)
        ttk.Separator(main).pack(fill="x", pady=(0, 8))
        row = line(main, 0)
        self.key_buttons = {}
        for action, label in zip(DEFAULT_KEYS, ("采集", "启停", "紧急停止")):
            width = 14 if action == "panic_hotkey" else 8
            self.key_buttons[action] = hotkey(row, label, lambda k=action: self._change_key(k), width)
        ttk.Label(main, text="每次操作后等待，再执行下一次。停止条件按累计点击计算，填 0 不限次数。",
                  foreground="#526781").pack(anchor="w", pady=(6, 0))

    def _focus_time(self):
        if not self.until_entry.instate(["disabled"]):
            self.until_entry.focus_set()

    def _time_hint(self, *_):
        # Keep the format hint out of the input value and all saved settings.
        if self.rule_vars["until"].get() or self.until_entry.focus_get() is self.until_entry:
            self.time_hint.place_forget()
        else:
            self.time_hint.place(x=4, rely=.5, anchor="w")

    def _snapshot(self, *, manual):
        # Include valid in-progress edits without writing either live file.
        profiles = deepcopy(self.profiles)
        settings = deepcopy(self._settings())
        target = settings["follow"] if self.mode == "follow" else profiles.get(self.current)
        if target is not None:
            try:
                target.update(self._read_fields())
            except ValueError:
                # Automatic snapshots keep the last valid values while a number is being typed.
                if manual:
                    raise
        self.backups.save(profiles, settings, manual=manual)
        self.retry_backup_at = 0

    def _auto_backup(self):
        now = time.monotonic()
        last = self.backups.last_backup
        if now < self.retry_backup_at or (last is not None and now - last < AUTO_BACKUP_INTERVAL_SECONDS):
            return
        try:
            self._snapshot(manual=False)
        except (OSError, ValueError, RecursionError):
            self.retry_backup_at = time.monotonic() + AUTO_BACKUP_RETRY_SECONDS
            logging.warning("自动备份失败", exc_info=True)
            self._status("自动备份失败，稍后重试", "red")

    def _save_backup(self):
        if self.runner.busy:
            return
        try:
            self._snapshot(manual=True)
        except (OSError, ValueError, RecursionError) as exc:
            self._dialog(messagebox.showerror, "保存备份失败", str(exc))
            return
        self._status("备份已保存")

    def _restore_backup(self):
        if self.runner.busy:
            return
        self._hide()
        path = self._dialog(lambda parent: BackupDialog(parent, self.backups).result)
        if not path or self.closing:
            return
        try:
            data = self._restore_files(path)
        except (OSError, ValueError, RecursionError) as exc:
            self._dialog(messagebox.showerror, "恢复失败", str(exc))
            return
        self.profiles, self.settings = data["profiles"], data["settings"]
        self.undo.clear()
        self.targets.clear()
        self.keys = {k: self.settings[k] for k in DEFAULT_KEYS}
        self.current = self.settings["current_profile"]
        if self.current not in self.profiles:
            self.current = next(iter(self.profiles), "")
        self.mode = self.settings["mode"]
        self.topmost.set(self.settings["topmost"])
        self.root.attributes("-topmost", self.topmost.get())
        self.pin.paint()
        self.root.geometry(window_geometry(self.settings["geo"], win.monitors(), self.root.minsize()))
        self._refresh()
        if self._bind():
            self._status("备份已恢复，未启动连点")

    def _target(self):
        return self.settings["follow"] if self.mode == "follow" else self.profiles.get(self.current)

    def _fields(self, data):
        self.interval_var.set(fmt(data["interval"]))
        self.loop_var.set(str(data["loop_count"]))
        self.count_var.set(str(data.get("point_count", 1)))
        self.click_type_var.set(data["button"])
        for key, value in self.rule_vars.items():
            value.set(str(data.get(key, "" if key == "until" else 0)))

    def _commit(self):
        target = self._target()
        if target is None:
            return True
        try:
            values = self._read_fields()
        except ValueError as exc:
            self._fields(target)
            self._status(f"{exc}，已还原", "red")
            return False
        if all(target[key] == value for key, value in values.items()):
            return True
        old = {key: target[key] for key in values}
        target.update(values)
        if self.mode == "fixed":
            ok = self._save(self.profile_store, self.profiles)
        else:
            ok = self._save(self.settings_store, self._settings())
        if not ok:
            target.update(old)
        return ok

    def _refresh(self):
        self._hide()
        fixed = self.mode == "fixed"
        self.mode_var.set(self.mode)
        self.profile_cb.configure(values=list(self.profiles), state="readonly" if fixed else "disabled")
        self.profile_var.set(self.current if fixed else "")
        self.loop_spin.configure(state="normal" if fixed else "disabled")
        self.count_spin.configure(state="normal" if fixed and self.current else "disabled")
        self.apply_btn.configure(state="normal" if fixed and self.current else "disabled")
        self.btn_new.configure(state="normal" if fixed else "disabled")
        self.btn_del.configure(state="normal" if fixed and self.current else "disabled")
        if fixed:
            self.follow_label.pack_forget()
            self.fixed_container.pack(fill="both", expand=True)
        else:
            self.fixed_container.pack_forget()
            self.follow_label.pack(fill="both", expand=True)
        self._fields(self._target() or options({}))
        self._points()
        for button in (self.rename, self.shortcut):
            button.config(state="normal" if fixed and self.current else "disabled")
        self._summary()
        self._labels()

    def _labels(self):
        for key, btn in self.key_buttons.items():
            btn.config(text=show_key(self.keys[key]))
        capture = show_key(self.keys["f2_hotkey"])
        toggle = show_key(self.keys["f4_hotkey"])
        title = f"点位列表（按 {capture} 采集鼠标位置，Ctrl / Shift 多选）" if self.mode == "fixed" else "跟随鼠标"
        self.points_frame.config(text=title)
        self.key_buttons["f2_hotkey"].config(state="normal" if self.mode == "fixed" and not self.runner.busy else "disabled")
        running = self.runner.busy
        stopping = running and self.runner.event.is_set()
        label = "正在停止…" if stopping else ("■ 停止连点" if running else "▶ 开始连点")
        self.start_btn.config(text=f"{label} ({toggle})", state="disabled" if stopping else "normal")

    def _points(self, selected=()):
        self.tree.delete(*self.tree.get_children())
        rows = self.profiles.get(self.current, {}).get("points", [])
        for i, raw in enumerate(rows):
            p = point(raw)
            label = ACTIONS[p["button"]]
            if p["button"] == "hold":
                label += f' {p["hold"]:g} 秒'
            delay = fmt(p["interval"]) + " 秒"
            self.tree.insert("", "end", iid=str(i), values=(i+1, p["x"], p["y"], label, p["count"], delay),
                             tags=("alt",) if i % 2 else ())
        if selected:
            self.tree.selection_set([str(i) for i in selected])
            self.tree.see(str(selected[-1]))
        if self.overlay.windows:
            self._draw()

    def _selected(self):
        return sorted(int(item) for item in self.tree.selection())

    def _select(self, event=None):
        name = self.profile_var.get()
        if not self.runner.busy and name in self.profiles and self._commit():
            self.current = name
        self._refresh()

    def _change_mode(self):
        if not self.runner.busy and self._commit():
            self.mode = self.mode_var.get()
        self._refresh()
        self._bind()

    def _new_profile(self):
        self._profile("new")

    def _profile(self, action):
        if self.runner.busy or self.mode != "fixed" or not self._commit():
            return
        old = self.current
        title = {"new": "新建方案", "rename": "重命名"}[action]
        initial = {"new": "", "rename": old}[action]
        name = self._dialog(simpledialog.askstring, title, "请输入方案名称", initialvalue=initial)
        if name is None:
            return
        name = name.strip()
        if not name or name in self.profiles:
            self._status("请填写方案名称，并避免与已有方案重名", "red")
            return
        values = self.profiles.copy()
        if action == "rename":
            values = {name if k == old else k: v for k, v in values.items()}
        else:
            values[name] = dict(points=[], point_count=1, **options({}), **limits({}))
        if self._save(self.profile_store, values):
            if action == "rename":
                self.undo[name] = self.undo.pop(old, [])
                if old in self.targets:
                    self.targets[name] = self.targets.pop(old)
            self.current, self.profiles = name, values
            self._refresh()
            self._bind()

    def _del_profile(self):
        if self.runner.busy or not self.current:
            return
        if self._dialog(messagebox.askyesno, "确认删除", f"确定删除方案「{self.current}」及其全部点位吗？"):
            values = self.profiles.copy()
            del values[self.current]
            if self._save(self.profile_store, values):
                self.undo.pop(self.current, None)
                self.targets.pop(self.current, None)
                self.profiles = values
                self.current = next(iter(values), "")
                self._refresh()
                self._bind()

    def _guard(self):
        data = self._target() or {}
        binding = self.targets.get(self.current if self.mode == "fixed" else None)
        if data.get("origin") is not None and not binding:
            raise Halt("请重新选择目标窗口或解除绑定")
        return binding

    def _absolute(self, xy):
        guard = self._guard()
        return guard.translate(xy) if guard else xy

    def _position(self, xy=None):
        xy = tuple(xy or pyautogui.position())
        guard = self._guard()
        if guard:
            guard.check_point(xy)
            return guard.translate(xy, to_base=True)
        return xy

    def _capture(self, xy=None):
        if self.runner.busy or self.mode != "fixed" or self.minimized:
            return
        if not self.current:
            self._status("请先新建或选择方案", "red")
            return
        try:
            x, y = self._position(xy)
            if not visible(self._absolute((x, y)), win.monitors()):
                raise Halt("点位不在显示器内")
        except Halt as exc:
            self._status(str(exc), "red")
            return
        if not self._commit():
            return
        data = self._target()
        rows = data["points"] + [point(dict(x=x, y=y, count=data["point_count"]), data)]
        if self._replace(rows, [len(rows)-1]):
            self._status(f"已采集点位（{x}, {y}），点击次数 {data['point_count']}")

    def _apply_selected(self):
        if self.runner.busy or self.mode != "fixed" or not self.current:
            return
        selected = self._selected()
        if not selected:
            self._status("请先选择要修改的点位")
            return
        if not self._commit():
            return
        data = self._target()
        rows = list(data["points"])
        for i in selected:
            rows[i] = dict(rows[i], interval=data["interval"], button=data["button"], count=data["point_count"])
        if self._replace(rows, selected):
            self._status(f"已更新 {len(selected)} 个点位的运行后暂停时间、按键和点击次数")

    def _replace(self, rows, selected=(), undo=False):
        data = self._target()
        old = data["points"]
        previous = data.copy()
        data["points"] = rows
        if not old and rows and not undo:
            data["layout"] = [list(r) for r in win.monitors()]
        if not self._save(self.profile_store, self.profiles):
            data.clear()
            data.update(previous)
            return False
        stack = self.undo.setdefault(self.current, [])
        if undo:
            stack.pop()
        else:
            stack.append(old)
            del stack[:-30]
        self._points(selected)
        return True

    def _drag_start(self, event):
        item = self.tree.identify_row(event.y)
        self.drag = None
        if item and not event.state & 5 and not self.runner.busy:
            group = self._selected() if int(item) in self._selected() else [int(item)]
            self.drag = (event.y, group)

    def _drop(self, event):
        drag, self.drag = self.drag, None
        if not drag or self.runner.busy or not self.current or abs(event.y - drag[0]) < 8:
            return
        rows = self._target()["points"]
        item = self.tree.identify_row(event.y)
        before = int(item) + (event.y > drag[0]) if item else (len(rows) if event.y > drag[0] else 0)
        ordered, picked = reorder(rows, drag[1], before)
        if rows != ordered:
            self._replace(ordered, picked)
        return "break"

    def _edit(self, action="edit"):
        if self.runner.busy or self.mode != "fixed" or not self.current:
            return "break"
        rows = list(self._target()["points"])
        sel = self._selected()
        if action == "all":
            self.tree.selection_set(self.tree.get_children())
        elif action == "undo":
            stack = self.undo.get(self.current)
            if stack:
                self._replace(stack[-1], undo=True)
            else:
                self._status("暂无可撤销操作")
        elif action == "clear":
            if rows and self._dialog(messagebox.askyesno, "清空点位", "确定清空当前方案的全部点位吗？"):
                self._replace([])
        elif not sel:
            self._status("请先选择点位")
        elif action == "delete":
            self._replace([v for i, v in enumerate(rows) if i not in sel])
        elif action in ("up", "down"):
            direction = -1 if action == "up" else 1
            if 0 <= sel[0]+direction and sel[-1]+direction < len(rows):
                for i in (sel if direction < 0 else reversed(sel)):
                    rows[i], rows[i+direction] = rows[i+direction], rows[i]
                self._replace(rows, [i+direction for i in sel])
        else:
            changes = self._dialog(lambda parent: PointForm(parent, [rows[i] for i in sel],
                                                           self._position).result)
            if changes:
                for i, value in zip(sel, changes):
                    rows[i] = value
                self._replace(rows, sel)
        return "break"

    def _hide(self):
        self.overlay.hide()
        self.preview_origin = None
        self.preview_btn.config(text="显示点位")

    def _draw(self):
        try:
            coords = [self._absolute((p["x"], p["y"])) for p in (self._target() or {}).get("points", [])]
            if not coords:
                self._hide()
                self._status("暂无点位")
                return
            self.overlay.show(self.root, coords, self._selected(), self.marker_preview or self.settings)
            guard = self._guard()
            self.preview_origin = guard.position() if guard else None
            self.preview_btn.config(text="隐藏点位")
        except Halt as exc:
            self._hide()
            self._status(str(exc), "red")

    def _preview(self):
        if self.overlay.windows:
            self._hide()
        else:
            self._draw()
            if self.overlay.windows and not self.settings["marker_opacity"]:
                self._status("透明度为 0%，请在标记设置中调高透明度")

    def _preview_markers(self, values):
        self.marker_preview = values
        if self.overlay.windows:
            self._draw()

    def _markers(self):
        try:
            result = self._dialog(lambda parent: MarkerForm(parent, self.settings, self._preview_markers).result)
            if result and self._save(self.settings_store, {**self._settings(), **result}):
                self.settings.update(result)
                self._status("标记设置已保存" if result["marker_opacity"] else "透明度为 0%，点位标记已隐藏")
        finally:
            self.marker_preview = None
            if self.overlay.windows:
                self._draw()

    def _save_target(self):
        if self.mode == "fixed":
            return self._save(self.profile_store, self.profiles)
        return self._save(self.settings_store, self._settings())

    def _summary(self):
        data = self._target() or {}
        rules = limits(data)
        guard = self.targets.get(self.current if self.mode == "fixed" else None)
        if rules["origin"] is not None:
            text = "请重新选择窗口或解除绑定"
        elif self.mode == "follow":
            text = "未绑定，点击鼠标当前位置"
        else:
            text = "未绑定，使用屏幕坐标"
        self.unbind_btn.config(state="normal" if rules["origin"] is not None else "disabled")
        self.window_text.config(text=guard.title[:32] if guard else text)
        key = data.get("hotkey")
        label = show_key(key) if key else "点击添加热键"
        if self.mode == "follow":
            label = "仅固定点位可设"
        elif not self.current:
            label = "未选择方案"
        self.shortcut.config(text=label)

    def _choose_window(self):
        if self._target() is None:
            self._status("请先选择方案")
            return
        windows = target_window.windows()
        choices = {f"{title[:55]}  [{hwnd}]": hwnd for hwnd, title in windows.items()}
        if not choices:
            self._status("没有可绑定的窗口")
            return

        follow = self.mode == "follow"

        class Select(Form):
            def fields(d):
                d.title_ = d.field("目标窗口", "", choices)
                d.panel.winfo_children()[0].winfo_children()[1].config(width=48)
                hint = ("仅点击目标窗口的内容区域。短暂轻微越界时不点击，\n明显或持续越界时停止。" if follow else
                        "请先将点位对准目标窗口，点位会随窗口移动。")
                ttk.Label(d.panel, text=hint + "\n目标窗口需保持在前台。重启后请重新绑定窗口。").pack(pady=8)

            def values(d):
                if d.title_.get() not in choices:
                    raise ValueError("请选择目标窗口")
                return choices[d.title_.get()]
        hwnd = self._dialog(lambda parent: Select(parent, "绑定前台窗口").result)
        if not hwnd:
            return
        data = self._target()
        old = data.get("origin")
        try:
            binding = target_window.Target(hwnd, windows[hwnd], old)
        except Halt as exc:
            self._status(str(exc), "red")
            return
        data["origin"] = list(binding.origin)
        if self._save_target():
            self.targets[self.current if self.mode == "fixed" else None] = binding
            self._hide()
            self._summary()
            self._status("请切到目标窗口后按启停键")
        else:
            data["origin"] = old

    def _unbind_window(self):
        data = self._target()
        if not data or data.get("origin") is None:
            return
        prompt = "确定解除窗口绑定吗？"
        if self.mode == "fixed":
            prompt += "固定点位将使用表格中的屏幕坐标。"
        if not self._dialog(messagebox.askyesno, "解除绑定", prompt):
            return
        old = data.pop("origin")
        if self._save_target():
            self.targets.pop(self.current if self.mode == "fixed" else None, None)
            self._hide()
            self._summary()
        else:
            data["origin"] = old

    @staticmethod
    def _scheme_keys(profiles):
        return {"switch:"+n: p["hotkey"] for n, p in profiles.items() if p.get("hotkey")}

    def _all_keys(self, keys):
        return {**keys, **self._scheme_keys(self.profiles)}

    def _shortcut(self):
        if self.mode != "fixed" or not self.current or self.runner.busy:
            return
        data = self._target()
        name = self._dialog(self._record, "switch:"+self.current)
        if name is None:
            return
        old = data.get("hotkey", "")
        data["hotkey"] = name
        if not self._bind() or not self._save_target():
            data["hotkey"] = old
            self._bind()
        else:
            self._status("方案热键已更新，按下时只切换方案")
        self._summary()

    def _switch(self, name):
        if not self.runner.busy and name in self.profiles and self._commit():
            self.current, self.mode = name, "fixed"
            self._refresh()
            self._bind()
            if self.ready:
                self._status(f"已切换至 {name}，未启动")

    def _read_fields(self):
        loops = self.loop_var.get() if self.mode == "fixed" else "0"
        values = parse_fields(fmt(seconds(self.interval_var.get())), loops, self.click_type_var.get())
        if self.mode == "fixed":
            values["point_count"] = read_count(self.count_var.get())
        raw = {k: v.get().strip() for k, v in self.rule_vars.items()}
        try:
            rules = dict(delay=float(raw["delay"]), duration=float(raw["duration"]),
                         max_clicks=int(raw["max_clicks"]), until=raw["until"])
        except ValueError:
            raise ValueError("启动倒计时和运行时间请填秒数，停止条件的点击次数请填整数") from None
        limits(rules)
        return {**values, **rules}

    def _statistics(self):
        r = self.runner
        duration = int(r.elapsed)
        elapsed = f"{duration//3600:02}:{duration//60%60:02}:{duration%60:02}"
        speed = r.count / r.elapsed if r.elapsed >= .25 else 0
        total = max(1, len(r.task.points)) if r.task else 0
        name = getattr(self, "run_name", "尚未运行")
        remaining = ""
        if r.task and r.task.duration and r.busy:
            remaining = f"   剩余 {max(0,r.task.duration-r.elapsed):.1f} 秒"
        fractions = []
        if r.task:
            for value, cap in ((r.elapsed, r.task.duration), (r.cycles, r.task.loop_count),
                               (r.count, r.task.max_clicks)):
                if cap:
                    fractions.append(value / cap)
        self.progress.config(value=min(100, 100 * max(fractions, default=0)))
        point_info = f"点位 {r.index}/{total}    " if r.task and r.task.points else ""
        self.stats.config(text=f"{name[:12]}    {point_info}完成 {r.cycles} 轮    "
                          f"点击 {r.count} 次    {elapsed}    {speed:.1f} 次/秒{remaining}")
        if r.busy:
            message = f"启动倒计时 {r.remaining:.1f} 秒" if r.remaining else "运行中"
            self._status(message, "#087257")
            self._labels()

    def _editing(self, enabled):
        def children(frame):
            for child in frame.winfo_children():
                if isinstance(child, (ttk.Button, ttk.Radiobutton, ttk.Spinbox, ttk.Entry, ttk.Combobox)):
                    child.state(["!disabled" if enabled else "disabled"])
                children(child)
        children(self.root)
        if enabled:
            self._refresh()
        else:
            self.start_btn.state(["!disabled"])
            self._labels()

    def _active_keys(self, keys):
        active = {"panic_hotkey": keys["panic_hotkey"]}
        if not self.modal and not self.minimized:
            active = self._all_keys(keys)
            if self.mode != "fixed":
                active.pop("f2_hotkey")
        return active

    def _bind(self):
        try:
            win.check_keys(self._all_keys(self.keys))
            self.revision = self.hotkeys.configure(self._active_keys(self.keys))
            self.ready = True
        except (ValueError, RuntimeError) as exc:
            self.runner.stop()
            self.ready = False
            self.revision = None
            self._status(str(exc), "red")
            try:
                self.hotkeys.configure({"panic_hotkey": self.keys["panic_hotkey"]})
            except (ValueError, RuntimeError):
                logging.warning("紧急键注册失败")
        self._labels()
        return self.ready

    def _record(self, action, parent):
        dialog = tk.Toplevel(parent)
        dialog.title("设置热键")
        dialog.transient(parent)
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        value = tk.StringVar(dialog, "请按功能键或组合键")
        result = []
        ttk.Label(dialog, textvariable=value, width=36, wraplength=370, anchor="center", justify="center").pack(padx=18, pady=18)
        row = ttk.Frame(dialog)
        row.pack(pady=(0, 14))
        choice = [None]

        def record(event):
            if event.keycode in (16, 17, 18, 91, 92):
                return "break"
            bits = sum(bit for vk, bit in [(17, 2), (18, 1), (16, 4), (91, 8)]
                       if win.user.GetKeyState(vk) & 0x8000)
            if win.user.GetKeyState(92) & 0x8000:
                bits |= 8
            try:
                name = win.key_name((bits, event.keycode))
                win.check_keys({**self._all_keys(self.keys), action: name})
                value.set(show_key(name))
                choice[0] = name
            except (StopIteration, ValueError) as exc:
                value.set(str(exc) or "该按键暂不支持")
                choice[0] = None
            return "break"

        def confirm():
            if choice[0]:
                result.append(choice[0])
                dialog.destroy()

        ttk.Button(row, text="确定", command=confirm).pack(side="left")
        if action.startswith("switch:"):
            def clear():
                result.append("")
                dialog.destroy()
            ttk.Button(row, text="清除", command=clear).pack(side="left")
        ttk.Button(row, text="取消", command=dialog.destroy).pack(side="left")
        dialog.bind("<KeyPress>", record)
        dialog.update_idletasks()
        dialog.geometry(f"+{parent.winfo_rootx()+40}+{parent.winfo_rooty()+80}")
        dialog.grab_set()
        dialog.focus_set()
        parent.wait_window(dialog)
        return result[0] if result else None

    def _change_key(self, action):
        if self.runner.busy:
            return
        name = self._dialog(self._record, action)
        if not name or self.closing:
            return
        old = self.keys
        self.keys = {**old, action: name}
        if not self._bind() or not self._save(self.settings_store, self._settings()):
            self.keys = old
            self._bind()
        else:
            self._status("热键已更新")

    def _unmap(self, event):
        if event.widget is self.root and not self.closing:
            self._hide()
            self.minimized = True
            self.runner.stop("窗口已最小化，连点已停止")
            self._bind()

    def _map(self, event):
        if event.widget is self.root and self.minimized and not self.closing:
            self.minimized = False
            self._bind()

    def _toggle(self):
        if self.runner.busy:
            self.runner.stop()
            self._labels()
            return
        if self.closing or self.modal or self.minimized or self.root.state() not in ("normal", "zoomed"):
            return
        self._hide()
        if not self._bind() or not self._commit():
            return
        target = self._target()
        if self.mode == "fixed" and (not target or not target["points"]):
            self._status("请先选择方案并采集点位", "red")
            return
        layout = win.monitors()
        try:
            guard = self._guard()
            rows = [point(p) for p in target["points"]] if self.mode == "fixed" else []
            steps = tuple(Step((p["x"], p["y"]), p["interval"],
                               p["button"], p["count"], p["hold"]) for p in rows)
            for i, step in enumerate(steps, 1):
                if not visible(self._absolute(step.xy), layout):
                    raise Halt(f"第 {i} 个点位已超出屏幕，未启动")
            rules = limits(target)
            rules.pop("origin")
            until = rules.pop("until")
            if until:
                values = [int(i) for i in until.split(":")]
                deadline = datetime.now().replace(hour=values[0], minute=values[1],
                                                  second=values[2] if len(values)>2 else 0,
                                                  microsecond=0)
                if deadline <= datetime.now():
                    raise Halt("今日停止时间已过，请重新设置")
                rules["deadline"] = deadline.timestamp()
        except (Halt, ValueError) as exc:
            self._status(str(exc), "red")
            return
        if self.mode == "fixed":
            signature = [list(r) for r in layout]
            if target.get("layout") != signature:
                if "layout" in target and not self._dialog(
                    messagebox.askyesno, "显示器布局或缩放已更改",
                    "请核对本方案的所有坐标。确认这些位置仍正确并按当前布局运行？",
                    default="no"
                ):
                    return
                previous = target.get("layout")
                target["layout"] = signature
                if not self._save(self.profile_store, self.profiles):
                    if previous is None:
                        target.pop("layout", None)
                    else:
                        target["layout"] = previous
                    return
        if (not self.ready or self.minimized or self.closing or self.root.state() not in ("normal", "zoomed")
                or time.monotonic() < self.panic_until):
            return
        config = options(target)
        self.run_name = self.current if self.mode == "fixed" else "跟随鼠标"
        if self.runner.start(Task(steps, layout=layout, guard=guard, **config, **rules)):
            self._editing(False)
            self._statistics()

    def _poll(self):
        self.poll_id = None
        if self.closing:
            return
        try:
            # Handle pending stop requests before releasing a completed task.
            while not self.events.empty():
                revision, action, when = self.events.get_nowait()
                if action == "panic_hotkey":
                    self.runner.stop("已紧急停止")
                    self.ignore_before = max(self.ignore_before, when + 0.35)
                    self._status("已紧急停止", "red")
                elif revision == self.revision and not self.modal and not self.minimized:
                    if action == "f4_hotkey" and self.runner.busy:
                        self.runner.stop()
                        self.ignore_before = max(self.ignore_before, when + 0.15)
                        self._labels()
                        continue
                    if when < self.ignore_before or time.monotonic() - when >= 0.5:
                        continue
                    if action == "f4_hotkey":
                        self._toggle()
                    elif action.startswith("switch:"):
                        self._switch(action[7:])
                    elif action == "f2_hotkey":
                        self._capture()
            if self.runner.busy and time.monotonic() - self.last_stats > .1:
                self.last_stats = time.monotonic()
                self._statistics()
            elif self.overlay.windows and self.preview_origin and time.monotonic() - self.last_stats > .25:
                self.last_stats = time.monotonic()
                try:
                    if self._guard().position() != self.preview_origin:
                        self._draw()
                except Halt as exc:
                    self._hide()
                    self._status(str(exc), "red")
            done = self.runner.finish()
            if done:
                self._editing(True)
                self._statistics()
                self._status(done, "red")
            self._auto_backup()
        finally:
            if not self.closing:
                self.poll_id = self.root.after(15, self._poll)

    def _on_close(self):
        if self.closing:
            return
        self.closing = True
        self._hide()
        self.runner.stop()
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
        self.hotkeys.close()
        self._finish_close()

    def _finish_close(self):
        self.runner.finish()
        if self.runner.busy:
            self.root.after(15, self._finish_close)
            return
        try:
            target = self._target()
            if target is not None:
                try:
                    target.update(self._read_fields())
                except ValueError:
                    pass  # Keep the last valid values.
            ok = self._save(self.profile_store, self.profiles)
            if not self._save(self.settings_store, self._settings()) or not ok:
                messagebox.showwarning("保存失败", "部分更改未保存。请检查目录权限和配置文件。", parent=self.root)
        finally:
            self.root.destroy()


def main():
    handle = win.instance()
    if not handle:
        win.user.MessageBoxW(None, "连点器已在运行，请从任务栏打开。", "连点器", 0x40)
        return
    app = None
    try:
        root = tk.Tk()
        root.withdraw()
        with tempfile.TemporaryFile(dir=BASE_DIR):
            pass
        log = RotatingFileHandler(BASE_DIR / "autoclicker.log", maxBytes=256*1024,
                                  backupCount=3, encoding="utf-8", delay=True)
        logging.basicConfig(handlers=[log], level=logging.WARNING,
                            format="%(asctime)s %(levelname)s %(message)s")
        app = AutoClickerApp(root)
        root.mainloop()
    except (OSError, ValueError, tk.TclError, RuntimeError) as exc:
        logging.exception("启动失败")
        win.user.MessageBoxW(None, f"请检查程序目录权限和配置文件。\n{exc}", "无法启动连点器", 0x10)
    finally:
        if app and not app.closing:
            app.runner.stop()
            app.hotkeys.close()
        win.kernel.CloseHandle(handle)


if __name__ == "__main__":
    main()
