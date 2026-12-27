"""Windows 多方案连点器。UI 与配置只在 Tk 主线程访问。"""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import windows_input as win
from runner import Halt, Runner, Task, visible
from storage import DEFAULT_KEYS, MAX_INTERVAL, MAX_LOOP, VERSION, Store, options, parameters

win.dpi_aware()
import pyautogui

pyautogui.PAUSE = 0
BASE_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
LABEL_WIDTH = 18


def click(point, button, event):
    try:
        # Do not turn a hotkey's held modifiers into Ctrl/Alt/Shift-clicks.
        deadline = time.monotonic() + 1
        while any(win.user.GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92)):
            if event.wait(0.01):
                return
            if time.monotonic() >= deadline:
                raise Halt("修饰键未松开，已停止")
        if point is not None:
            pyautogui.moveTo(*point)
            if tuple(pyautogui.position()) != point:
                raise Halt("未能定位鼠标，已停止")
        if not event.is_set():
            pyautogui.click(button=button)
    except pyautogui.FailSafeException:
        raise Halt("触发屏幕角落保护，已停止") from None


def show_key(key):
    return "+".join(k.capitalize() for k in key.split("+"))


def parse_fields(interval, loops, button):
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", interval.strip()):
        raise ValueError("请填写有效的秒数")
    if not re.fullmatch(r"[0-9]{1,5}", loops.strip()):
        raise ValueError("次数须为 0 至 99999 的整数")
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
        self.profiles = self._load(self.profile_store)
        self.settings = self._load(self.settings_store)
        self.keys = {k: self.settings[k] for k in DEFAULT_KEYS}
        self.mode = self.settings.get("mode", "fixed")
        name = self.settings.get("current_profile")
        self.current = name if name in self.profiles else next(iter(self.profiles), "")
        self._build_ui()
        self._refresh()
        self.root.update_idletasks()
        size = (max(640, root.winfo_reqwidth()), max(710, root.winfo_reqheight()))
        root.minsize(*size)
        root.geometry(window_geometry(self.settings.get("geo", ""), win.monitors(), size))
        root.attributes("-topmost", self.topmost.get())
        self.events = queue.SimpleQueue()
        self.hotkeys = hotkeys(self.events.put, self._emergency)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<Unmap>", self._unmap)
        root.bind("<Map>", self._map)
        root.deiconify()
        self._bind()
        self._poll()

    def _emergency(self):
        self.panic_until = self.ignore_before = time.monotonic() + 0.35
        self.runner.stop("已紧急停止")

    def _error(self, kind, error, trace):
        self.runner.stop("程序异常，已停止")
        logging.error("界面异常", exc_info=(kind, error, trace))
        if not self.closing:
            self._status("操作失败，请查看日志", "red")

    def _load(self, store):
        try:
            return store.load()
        except (ValueError, OSError, RecursionError) as exc:
            logging.warning("无法读取 %s", store.path.name, exc_info=True)
            for backup in store.history():
                try:
                    store.parse(backup.read_bytes())
                except (OSError, ValueError, RecursionError):
                    continue
                if messagebox.askyesno("恢复配置", f"{store.path.name} 无法读取。\n"
                                       f"保留原件并恢复最近的有效备份 {backup.name}？"):
                    return store.recover(backup)
                break
            raise ValueError(f"{store.path.name} 读取失败，未覆盖原文件。请检查 backups 目录。") from exc

    def _status(self, text, color="#225c96"):
        self.status_label.config(text=text, foreground=color)

    def _save(self, store, data):
        try:
            store.save(data)
            return True
        except (OSError, ValueError) as exc:
            logging.warning("无法保存 %s", store.path.name, exc_info=True)
            self._status("保存失败，请检查文件和权限", "red")
            if not self.closing:
                self._dialog(messagebox.showerror, "保存失败", f"{store.path.name}\n{exc}")
            return False

    def _settings(self):
        geo = self.settings.get("geo", "")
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
        main = ttk.Frame(self.root, padding=18)
        main.pack(fill="both", expand=True)

        # ===== 方案管理区 =====
        mgr = ttk.LabelFrame(main, text="方案管理", padding=12)
        mgr.pack(fill="x", pady=(0, 12))

        # 模式切换
        row0 = ttk.Frame(mgr)
        row0.pack(fill="x", pady=(0, 8))
        self.mode_var = tk.StringVar(value="fixed")
        self.mode_fixed_rb = ttk.Radiobutton(row0, text="固定点位", variable=self.mode_var,
                                              value="fixed", command=self._change_mode)
        self.mode_fixed_rb.pack(side="left", padx=(0, 8))
        self.mode_follow_rb = ttk.Radiobutton(row0, text="跟随鼠标", variable=self.mode_var,
                                               value="follow", command=self._change_mode)
        self.mode_follow_rb.pack(side="left")

        self.topmost = tk.BooleanVar(value=self.settings.get("topmost", True))
        ttk.Button(row0, text="恢复备份", command=self._restore_backup, width=10).pack(side="right")
        ttk.Checkbutton(row0, text="窗口置顶", variable=self.topmost,
                        command=lambda: self.root.attributes("-topmost", self.topmost.get())).pack(side="right")
        row1 = ttk.Frame(mgr)
        row1.pack(fill="x")
        self.profile_var = tk.StringVar()
        self.profile_cb = ttk.Combobox(row1, textvariable=self.profile_var, state="readonly", width=30)
        self.profile_cb.pack(side="left", padx=(0, 8))
        self.profile_cb.bind("<<ComboboxSelected>>", self._select)
        self.btn_new = ttk.Button(row1, text="新建", command=self._new_profile, width=7)
        self.btn_new.pack(side="left", padx=3)
        self.btn_del = ttk.Button(row1, text="删除", command=self._del_profile, width=7)
        self.btn_del.pack(side="left", padx=3)

        # ===== 点位 / 跟随模式区 =====
        self.points_frame = ttk.LabelFrame(main, text="点击点位  (按 F2 捕获鼠标当前位置)", padding=12)
        self.points_frame.pack(fill="both", expand=True, pady=(0, 12))

        # 跟随鼠标时的提示标签
        self.follow_label = ttk.Label(self.points_frame, text="跟随鼠标位置连点", font=("", 12))

        # 固定点位时的控件容器
        self.fixed_container = ttk.Frame(self.points_frame)
        self.fixed_container.pack(fill="both", expand=True)

        list_frame = ttk.Frame(self.fixed_container)
        list_frame.pack(fill="both", expand=True)

        list_left = ttk.Frame(list_frame)
        list_left.pack(side="left", fill="both", expand=True)

        self.point_scrollbar = tk.Scrollbar(list_left, orient="vertical")
        self.point_scrollbar.pack(side="right", fill="y")

        self.point_listbox = tk.Listbox(list_left, height=6, font=("Consolas", 11),
                                        yscrollcommand=self.point_scrollbar.set)
        self.point_listbox.pack(side="left", fill="both", expand=True)
        self.point_scrollbar.config(command=self.point_listbox.yview)

        self.points_btn_frame = ttk.Frame(list_frame)
        self.points_btn_frame.pack(side="right", padx=(10, 0))
        ttk.Button(self.points_btn_frame, text="删除点位", command=self._del_point, width=9).pack(fill="x", pady=3)
        ttk.Button(self.points_btn_frame, text="清空全部", command=self._clear_points, width=9).pack(fill="x", pady=3)
        ttk.Button(self.points_btn_frame, text="上移", command=lambda: self._move_point(-1), width=9).pack(fill="x", pady=3)
        ttk.Button(self.points_btn_frame, text="下移", command=lambda: self._move_point(1), width=9).pack(fill="x", pady=3)

        # ===== 设置区 =====
        cfg = ttk.LabelFrame(main, text="点击设置", padding=12)
        cfg.pack(fill="x", pady=(0, 12))

        cfg_row1 = ttk.Frame(cfg)
        cfg_row1.pack(fill="x", pady=(0, 6))
        ttk.Label(cfg_row1, text="点击间隔 (秒)：", font=("", 10),
                  width=LABEL_WIDTH).pack(side="left")
        self.interval_var = tk.StringVar(value="0.5")
        self.interval_spin = ttk.Spinbox(cfg_row1, from_=0.05, to=MAX_INTERVAL, increment=0.05,
                                         textvariable=self.interval_var, width=10)
        self.interval_spin.pack(side="left", padx=8)

        cfg_row2 = ttk.Frame(cfg)
        cfg_row2.pack(fill="x", pady=(0, 6))
        ttk.Label(cfg_row2, text="循环次数 (0=无限)：", font=("", 10),
                  width=LABEL_WIDTH).pack(side="left")
        self.loop_var = tk.StringVar(value="0")
        self.loop_spin = ttk.Spinbox(cfg_row2, from_=0, to=MAX_LOOP, increment=1,
                                     textvariable=self.loop_var, width=10)
        self.loop_spin.pack(side="left", padx=8)

        cfg_row3 = ttk.Frame(cfg)
        cfg_row3.pack(fill="x")
        ttk.Label(cfg_row3, text="按键：", font=("", 10),
                  width=LABEL_WIDTH).pack(side="left")
        self.click_type_var = tk.StringVar(value="left")
        ttk.Radiobutton(cfg_row3, text="左键", variable=self.click_type_var, value="left").pack(side="left", padx=6)
        ttk.Radiobutton(cfg_row3, text="右键", variable=self.click_type_var, value="right").pack(side="left", padx=6)

        # ===== 控制区 =====
        ctrl = ttk.Frame(main)
        ctrl.pack(fill="x", pady=(0, 8))

        self.start_btn = ttk.Button(ctrl, text="▶ 开始连点 (F4)", command=self._toggle, width=28)
        self.start_btn.pack(side="left", padx=(0, 14))

        self.status_label = ttk.Label(ctrl, text="状态：已停止", foreground="red", font=("", 10))
        self.status_label.config(wraplength=330)
        self.status_label.pack(side="left")


        self.key_buttons = {}
        tips = ttk.Frame(main)
        tips.pack(fill="x")
        for action, label in zip(DEFAULT_KEYS, ("采集", "启停", "紧急停止")):
            row = ttk.Frame(tips)
            row.pack(side="left", padx=(0, 10))
            ttk.Label(row, text=label).pack(side="left")
            btn = ttk.Button(row, command=lambda k=action: self._change_key(k))
            btn.pack(side="left", padx=(4, 0))
            self.key_buttons[action] = btn
        ttk.Label(main, text="点击键名改键  ·  最小化自动停止  ·  还原后请手动启动").pack(anchor="w", pady=(6, 0))

    def _restore_backup(self):
        if self.runner.busy:
            return
        if not self._commit():
            return
        store = self.profile_store
        files = store.history()
        if not files:
            self._status("暂无方案备份")
            return
        def choose(parent):
            dialog = tk.Toplevel(parent)
            dialog.transient(parent)
            dialog.title("恢复方案备份")
            dialog.attributes("-topmost", True)
            ttk.Label(dialog, text="恢复全部方案，当前文件会另外保留").pack(padx=18, pady=12)
            selector = ttk.Combobox(dialog, state="readonly", width=36, values=[
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime))
                + f"   第 {i} 份" for i, f in enumerate(files, 1)])
            selector.pack(padx=18)
            selector.current(0)
            result = []
            def confirm():
                result.append(files[selector.current()])
                dialog.destroy()
            ttk.Button(dialog, text="确认恢复", command=confirm).pack(pady=14)
            dialog.geometry(f"+{parent.winfo_rootx()+40}+{parent.winfo_rooty()+80}")
            dialog.grab_set()
            parent.wait_window(dialog)
            return result[0] if result else None
        backup = self._dialog(choose)
        if backup:
            try:
                self.profiles = store.recover(backup)
            except (OSError, ValueError, RecursionError) as exc:
                self._dialog(messagebox.showerror, "恢复失败", str(exc))
                return
            if self.current not in self.profiles:
                self.current = next(iter(self.profiles), "")
            self._refresh()
            self._status("已恢复方案备份")

    def _target(self):
        return self.settings["follow"] if self.mode == "follow" else self.profiles.get(self.current)

    def _fields(self, data):
        self.interval_var.set(str(data["interval"]))
        self.loop_var.set(str(data["loop_count"]))
        self.click_type_var.set(data["button"])

    def _commit(self):
        target = self._target()
        if target is None:
            return True
        try:
            values = parse_fields(self.interval_var.get(), self.loop_var.get(), self.click_type_var.get())
        except ValueError as exc:
            self._fields(target)
            self._status(f"{exc}，已还原", "red")
            return False
        if all(target[key] == value for key, value in values.items()):
            return True
        old = options(target)
        target.update(values)
        if self.mode == "fixed":
            ok = self._save(self.profile_store, self.profiles)
        else:
            ok = self._save(self.settings_store, self._settings())
        if not ok:
            target.update(old)
        return ok

    def _refresh(self):
        fixed = self.mode == "fixed"
        self.mode_var.set(self.mode)
        self.profile_cb.configure(values=list(self.profiles), state="readonly" if fixed else "disabled")
        self.profile_var.set(self.current if fixed else "")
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
        self._labels()

    def _labels(self):
        for key, btn in self.key_buttons.items():
            btn.config(text=show_key(self.keys[key]))
        capture = show_key(self.keys["f2_hotkey"])
        toggle = show_key(self.keys["f4_hotkey"])
        title = f"点击点位  (按 {capture} 捕获鼠标当前位置)" if self.mode == "fixed" else "跟随鼠标"
        self.points_frame.config(text=title)
        self.key_buttons["f2_hotkey"].config(state="normal" if self.mode == "fixed" else "disabled")
        running = self.runner.busy
        stopping = running and self.runner.event.is_set()
        label = "正在停止…" if stopping else ("■ 停止连点" if running else "▶ 开始连点")
        self.start_btn.config(text=f"{label} ({toggle})", state="disabled" if stopping else "normal")

    def _points(self, select=None):
        self.point_listbox.delete(0, tk.END)
        for i, (x, y) in enumerate(self.profiles.get(self.current, {}).get("points", []), 1):
            self.point_listbox.insert(tk.END, f"#{i}: ({x:>5}, {y:>5})")
        if select is not None:
            self.point_listbox.selection_set(select)
            self.point_listbox.see(select)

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
        if self.runner.busy or not self._commit():
            return
        name = self._dialog(simpledialog.askstring, "新建方案", "请输入方案名称")
        if name is None:
            return
        name = name.strip()
        if not name or name in self.profiles:
            self._status("名称为空或已存在", "red")
            return
        self.profiles[name] = dict(points=[], **options({}))
        self.current = name
        self._refresh()
        self._save(self.profile_store, self.profiles)

    def _del_profile(self):
        if self.runner.busy or not self.current:
            return
        if self._dialog(messagebox.askyesno, "确认删除", f"删除方案「{self.current}」？"):
            del self.profiles[self.current]
            self.current = next(iter(self.profiles), "")
            self._refresh()
            self._save(self.profile_store, self.profiles)

    def _capture(self, point=None):
        if self.runner.busy or self.mode != "fixed" or self.minimized:
            return
        if not self.current:
            self._status("请先新建或选择方案", "red")
            return
        x, y = point or pyautogui.position()
        layout = win.monitors()
        if not visible((x, y), layout):
            self._status("点位不在显示器内", "red")
            return
        data = self._target()
        if not data["points"]:
            data["layout"] = [list(r) for r in layout]
        data["points"].append([x, y])
        self._points(tk.END)
        if self._save(self.profile_store, self.profiles):
            self._status(f"已捕获 ({x}, {y})")

    def _del_point(self):
        sel = self.point_listbox.curselection()
        if not self.runner.busy and sel:
            del self._target()["points"][sel[0]]
            self._points()
            self._save(self.profile_store, self.profiles)

    def _clear_points(self):
        if self.runner.busy or not self.current or not self._target()["points"]:
            return
        if self._dialog(messagebox.askyesno, "清空点位", "确定清空当前方案的所有点位？"):
            self._target()["points"].clear()
            self._points()
            self._save(self.profile_store, self.profiles)

    def _move_point(self, direction):
        sel = self.point_listbox.curselection()
        if self.runner.busy or not sel:
            return
        pts = self._target()["points"]
        i, j = sel[0], sel[0] + direction
        if 0 <= j < len(pts):
            pts[i], pts[j] = pts[j], pts[i]
            self._points(j)
            self._save(self.profile_store, self.profiles)

    def _editing(self, enabled):
        def children(frame):
            for child in frame.winfo_children():
                if isinstance(child, (ttk.Button, ttk.Radiobutton, ttk.Spinbox, ttk.Combobox)):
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
            active["f4_hotkey"] = keys["f4_hotkey"]
            if self.mode == "fixed":
                active["f2_hotkey"] = keys["f2_hotkey"]
        return active

    def _bind(self):
        try:
            win.check_keys(self.keys)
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
        dialog.title("设置快捷键")
        dialog.transient(parent)
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        value = tk.StringVar(dialog, "请按功能键或组合键")
        result = []
        ttk.Label(dialog, textvariable=value, width=36, anchor="center").pack(padx=18, pady=18)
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
                win.check_keys({**self.keys, action: name})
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
            self._status("快捷键已更新")

    def _unmap(self, event):
        if event.widget is self.root and not self.closing:
            self.minimized = True
            self.runner.stop("最小化已停止")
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
        if not self._bind() or not self._commit():
            return
        target = self._target()
        if self.mode == "fixed" and (not target or not target["points"]):
            self._status("请先选择方案并采集点位", "red")
            return
        layout = win.monitors()
        if self.mode == "fixed":
            points = tuple(tuple(p) for p in target["points"])
            for i, p in enumerate(points, 1):
                if not visible(p, layout):
                    self._status(f"第 {i} 个点位已超出屏幕，未启动", "red")
                    return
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
        else:
            points = ()
        if (not self.ready or self.minimized or self.closing or self.root.state() not in ("normal", "zoomed")
                or time.monotonic() < self.panic_until):
            return
        if self.runner.start(Task(points, layout=layout, **options(target))):
            self._editing(False)
            self._status("状态：运行中", "green")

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
                    elif action == "f2_hotkey":
                        self._capture()
            done = self.runner.finish()
            if done:
                self._editing(True)
                self._status(done, "red")
        finally:
            if not self.closing:
                self.poll_id = self.root.after(15, self._poll)

    def _on_close(self):
        if self.closing:
            return
        self.closing = True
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
                    target.update(parse_fields(self.interval_var.get(), self.loop_var.get(),
                                               self.click_type_var.get()))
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
        win.user.MessageBoxW(None, "已有连点器在运行，请还原原窗口。", "连点器", 0x40)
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
