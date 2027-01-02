"""Windows 多方案连点器。UI 与配置只在 Tk 主线程访问。"""
import logging
import os
from logging.handlers import RotatingFileHandler
from copy import deepcopy
from pathlib import Path
import queue
import re
import sys
import tempfile
import time
import tkinter as tk
from tkinter import messagebox, ttk
from ui.appearance import bind_row_drag, add_hints, ask_name, show_dialog

from ui.appearance import appearance, hint, ICON, dark_mode
from ui.profiles_ui import Manager
from ui.preferences_ui import Preferences, notify, preference_locks
from ui.tray import Tray
from ui.mini import Mini
from core import windows_input as win
from core.runner import End, Halt, Runner, Task, visible
from ui.backup_dialog import BackupDialog
from core import target_window
from core.clicker import covered, deliver
from core.session_events import SessionEvents
from core.plans import make_steps, stop_rules
from ui.point_editor import PointForm, MarkerForm, Form, Overlay, fmt, seconds, reorder
from ui.title_pin import TitlePin
from core.storage import point, read_count, limits, ACTIONS, Backups
from core.storage import AUTO_BACKUP_INTERVAL_SECONDS, AUTO_BACKUP_RETRY_SECONDS
from core.storage import KEY_LABELS, run_keys, protection, MAX_INTERVAL, MAX_LOOP, VERSION, Store, options, parameters

win.dpi_aware()
import pyautogui

pyautogui.PAUSE = 0
BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]


def data_dir(args):
    if "--user-data" not in args:
        return BASE_DIR
    location = os.environ.get("LOCALAPPDATA")
    if not location or not Path(location).is_absolute():
        raise OSError("无法确定用户数据目录")
    folder = Path(location) / "AutoClicker"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def click(point, button, event):
    deliver(point, button, event, pyautogui)


def parse_fields(interval, loops, button):
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", interval.strip()):
        raise ValueError("请以秒为单位填写「点击后暂停」")
    if not re.fullmatch(r"[0-9]{1,5}", loops.strip()):
        raise ValueError("方案循环次数须为 0 至 99999 的整数")
    return parameters(float(interval), int(loops), button)


def window_geometry(geo, area, minimum, border, *, preserve_size=False):
    match = re.fullmatch(r"(\d{1,5})x(\d{1,5})\+?(-?\d{1,6})\+(-?\d{1,6})", geo)
    left, top, right, bottom = area
    bw, bh = border
    if match:
        w, h, x, y = map(int, match.groups())
        w = max(minimum[0], w if preserve_size else min(w, right-left-bw))
        h = max(minimum[1], h if preserve_size else min(h, bottom-top-bh))
        x = max(left, min(x, right-w-bw))
        y = max(top, min(y, bottom-h-bh))
    else:
        w, h = minimum
        x, y = win.centered(area, (w+bw, h+bh), area)
    return f"{w}x{h}+{x}+{y}"


class AutoClickerApp:
    def __init__(self, root, folder=BASE_DIR, hotkeys=win.Hotkeys, action=click):
        self.root = root
        self.mini = None
        self.skip_advanced_notice = False
        self.next_desktop = 0
        self.last_message = ("已停止", "#475569")
        self.dark = False
        self.root.withdraw()
        self.root.iconbitmap(default=str(ICON))
        self.root.title(f"连点器  v{VERSION}")
        self.root.report_callback_exception = self._error
        self.runner = Runner(action, win.monitors)
        self.runner.covered = covered
        self.key_warning = ""
        self.closing = self.minimized = self.modal = False
        self.revision = None
        self.poll_id = None
        self.ignore_before = 0
        self.panic_until = 0
        self.record_error = None
        self.current = ""
        self.mode = "fixed"
        self.profile_store = Store(folder, "profiles")
        self.settings_store = Store(folder, "settings")
        self.stores = {"profiles": self.profile_store, "settings": self.settings_store}
        self.backups = Backups(folder)
        self.retry_backup_at = 0
        self.profiles, self.settings = self._load()
        self.keys = run_keys(self.settings)
        self.mode = self.settings["mode"]
        name = self.settings["current_profile"]
        self.current = name if name in self.profiles else next(iter(self.profiles), "")
        self._build_ui()
        appearance(self)
        self._layout_view()
        self._statistics()
        self._refresh()
        self._resize()
        root.attributes("-topmost", self.topmost.get())
        root.deiconify()
        root.update_idletasks()
        if (self.profile_store.needs_conversion(self.profiles)
                or self.settings_store.needs_conversion(self.settings)):
            try:
                self.backups.save(self.profiles, self._settings())
            except (OSError, ValueError, RecursionError) as exc:
                root.withdraw()
                raise ValueError("升级前全量备份失败，未写入配置。请检查备份目录权限和磁盘空间。") from exc
        self.events = queue.SimpleQueue()
        self.tray = Tray(self.events)
        self.hotkeys = hotkeys(self.events.put, self._emergency)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind("<Unmap>", self._unmap)
        root.bind("<Map>", self._map)
        self.pin = TitlePin(root, self.topmost, self._toggle_topmost)
        self._bind()
        self._poll()

    def _preferences(self):
        if self.runner.busy or self.modal:
            return
        try:
            self._dialog(Preferences, self)
        finally:
            if self.mini:
                self.mini.attributes("-alpha", self.settings["mini_opacity"] / 100)

    def _register_candidate(self, keys):
        try:
            win.check_keys(keys)
            self.hotkeys.configure(self._mini_keys(keys) if self.mini else keys)
        except (ValueError, RuntimeError) as exc:
            notify(self.settings, "异常提示音")
            raise ValueError(str(exc)) from exc

    def apply_preferences(self, result):
        locks = preference_locks(self)
        values = self._settings()
        values.update({key: value for key, value in result.items() if key not in locks})
        keys = run_keys(values)
        changed = keys != self.keys
        if changed:
            self._register_candidate(self._all_keys(keys))
        try:
            self.settings_store.save(values)
            self.keys = keys
            self.settings = values
        finally:
            if changed:
                self._bind()
        appearance(self)
        self._labels()
        self._status("设置已应用")
        if self.mini:
            self.mini.attributes("-alpha", values["mini_opacity"] / 100)
            self.mini.refresh()
        else:
            self._resize()

    def validate_import(self, profiles, settings):
        keys = run_keys(settings)
        try:
            win.check_keys({**keys, **self._scheme_keys(profiles)})
        except ValueError:
            notify(getattr(self, "settings", settings), "异常提示音")
            raise

    def _manage(self):
        if self.settings["view"] == "简洁" or self.runner.busy or not self._commit():
            return
        self._hide()
        self._dialog(Manager, self)
        self._refresh()

    def _view(self):
        if not self._commit():
            return
        mode = "简洁" if self.settings["view"] == "高级" else "高级"
        values = dict(self._settings(), view=mode)
        if self._save(self.settings_store, values):
            size = None
            if self.mode == "fixed" and self.root.state() in ("normal", "zoomed"):
                # Hold the table at its current height while Tk measures the
                # changed controls and Windows applies the new client size.
                size = self.root.winfo_width(), self.point_table.winfo_height()
                self.point_table.configure(height=size[1])
                self.point_table.pack_configure(fill="x", expand=False)
            try:
                self.settings = values
                self._bind()
                self._layout_view()
                self._labels()
                self._summary()
                self._resize(size)
                self.root.update_idletasks()
            finally:
                if size:
                    self._fit()
                    self.root.update_idletasks()
                    self.point_table.configure(height=self.tree.winfo_reqheight())
                    self.point_table.pack_configure(fill="both", expand=True)
                    self.root.update_idletasks()

    def _editor_height_delta(self):
        # Only full rows affect the available height. The hidden buttons
        # and cursor readout share rows whose height stays constant.
        if self.mode != "fixed" or self.settings["view"] != "简洁":
            return 0
        height = 0
        for widget, info, _ in self.advanced:
            if widget.master in (self.content, self.fixed_container):
                pad = info["pady"]
                height += widget.winfo_reqheight() + (sum(pad) if isinstance(pad, tuple) else 2*pad)
        return max(0, height - self.digest.winfo_reqheight())

    def _fit(self, event=None):
        width = max(self.canvas.winfo_width(), self.content.winfo_reqwidth())
        # On Windows the canvas Configure event can lag the actual window resize.
        client = self.root.winfo_height()
        if self.hscroll.winfo_manager():
            client -= self.hscroll.winfo_reqheight()
        if self.root.state() == "zoomed":
            # A maximized window cannot shrink by the height of the editor.
            client -= self._editor_height_delta()
        height = max(client, self.content.winfo_reqheight())
        self.canvas.itemconfigure(self.panel, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))

    def _required_height(self):
        # Measure both states identically. The expanding point list uses the
        # spare space while the progress row is unpacked.
        height = self.content.winfo_reqheight()
        if self.mode == "fixed":
            # The live table may be taller than its minimum during a view switch.
            height += self.tree.winfo_reqheight() - self.point_table.winfo_reqheight()
        if not self.progress_row.winfo_manager():
            height += self.progress_row.winfo_reqheight()
        return height

    def _size_status_space(self):
        beside_buttons = self.status_label.pack_info()["side"] == "left"
        self.status_space.configure(height=self.status_measure.winfo_reqheight() if beside_buttons else 1)

    def _resize(self, table_size=None):
        root = self.root
        for spacer in self.header_heights:
            spacer.configure(height=self.btn_new.winfo_reqheight())
        self._size_status_space()
        root.update_idletasks()
        bounds = win.frame_rect(root)
        area = win.work_area(bounds)
        if root.state() == "withdrawn" and not self.mini:
            saved = re.search(r"x\d+\+?(-?\d+)\+(-?\d+)$", self.settings["geo"])
            if saved:
                x, y = map(int, saved.groups())
                area = win.work_area((x, y, x+1, y+1))
        border_w = max(16, bounds[2]-bounds[0]-root.winfo_width()) if root.winfo_ismapped() else 20
        border_h = max(50, bounds[3]-bounds[1]-root.winfo_height()) if root.winfo_ismapped() else 65
        span, room = area[2]-area[0]-border_w, area[3]-area[1]-border_h
        width = self.content.winfo_reqwidth()+4
        if self.mode == "fixed":
            # Use the same natural width even when the parameter rows are hidden.
            editor_width = max(row.winfo_reqwidth() for row in self.parameter_rows)
            width = max(width, editor_width + 2 * self.panel_padding + 4)
            extra = self._editor_height_delta()
            for rows in range(5, 0, -1):
                if int(self.tree.cget("height")) != rows:
                    self.tree.configure(height=rows)
                if not table_size:
                    self.point_table.configure(height=self.tree.winfo_reqheight())
                root.update_idletasks()
                if self._required_height()+extra+4 <= room:
                    break
        height = self._required_height()+4
        # Use the full content minimum unless even one row cannot fit the work area.
        vertical = height > room
        horizontal = width + (self.scroll.winfo_reqwidth() if vertical else 0) > span
        if horizontal:
            height += self.hscroll.winfo_reqheight()
            vertical = height > room
        if vertical:
            width += self.scroll.winfo_reqwidth()
        for bar, side, fill, needed in ((self.hscroll, "bottom", "x", horizontal),
                                         (self.scroll, "right", "y", vertical)):
            if needed:
                bar.pack(before=self.canvas, side=side, fill=fill)
            else:
                bar.pack_forget()
        minimum = min(width, span), min(height, room)
        root.minsize(*minimum)
        self._layout_size = (self.content.winfo_reqwidth(), self._required_height(), area)
        if root.state() != "zoomed":
            geo = self.settings["geo"] if root.state() == "withdrawn" else root.geometry()
            if table_size:
                old_width, old_height = table_size
                desired = self.content.winfo_reqheight() - self.point_table.winfo_reqheight() + old_height
                geo = re.sub(r"^[0-9]+x[0-9]+", f"{old_width}x{max(1, desired)}", geo)
            elif self.settings["view"] == "简洁":
                geo = re.sub(r"^[0-9]+x[0-9]+", f"{minimum[0]}x{minimum[1]}", geo)
            # Keep the table's displayed size during a view switch. The client
            # size Windows already granted may exceed the work area minus borders.
            root.geometry(window_geometry(geo, area, minimum, (border_w, border_h),
                                          preserve_size=table_size is not None))
        self._fit()

    def _check_size(self):
        if self.root.state() in ("normal", "zoomed") and not self.mini:
            size = (self.content.winfo_reqwidth(), self._required_height(),
                    win.work_area(win.frame_rect(self.root)))
            if size != self._layout_size:
                self._resize()

    def _loop_state(self):
        editable = self.mode == "fixed" and self.settings["view"] == "高级" and self.current
        self.loop_spin.configure(state="normal" if editable else "disabled")

    def _layout_view(self):
        compact = self.settings["view"] == "简洁"
        self._loop_state()
        self.view_btn.configure(text="高级模式" if compact else "简洁模式")
        if compact:
            self.compat_row.pack_forget()
            self.compat_note.pack_forget()
        else:
            self.compat_row.pack(pady=(14, 6))
            self.compat_note.pack()
        if compact and self.mode == "follow":
            self.profile_row.pack_forget()
        elif not self.profile_row.winfo_manager():
            self.profile_row.pack(before=self.points_frame, fill="x", pady=(0, 8))
        if compact:
            for widget, _, _ in self.advanced:
                widget.pack_forget()
            self.digest.pack(before=self.stats, fill="x")
        else:
            self.digest.pack_forget()
            for widget, info, following in reversed(self.advanced):
                if not widget.winfo_manager():
                    if following:
                        widget.pack(before=following[0], **info)
                    else:
                        widget.pack(**info)

    def _collapse(self):
        self._hide()
        if not self.runner.busy and not self._commit():
            return
        self.settings.update(self._settings())
        self.was_zoomed = self.root.state() == "zoomed"
        mini = Mini(self)
        try:
            if not mini.place_clear():
                raise Halt("迷你窗会遮挡点位，请调整点位后重试")
        except (Halt, OSError) as exc:
            mini.destroy()
            self._status(str(exc), "red")
            return
        self.mini = mini
        self._bind()
        self.runner.excluded_window = win.user.GetAncestor(mini.winfo_id(), 2)
        self.root.withdraw()
        mini.refresh()
        mini.deiconify()

    def _expand(self):
        bounds = win.frame_rect(self.mini)
        alpha = self.root.attributes("-alpha")
        self.root.attributes("-alpha", 0)
        try:
            self.root.state("normal")
            self.root.update_idletasks()
            self._resize()
            self.root.update_idletasks()
            win.align_window(self.root, bounds)
            if self.was_zoomed:
                self.root.state("zoomed")
        finally:
            self.root.attributes("-alpha", alpha)
        self.runner.excluded_window = None
        self.mini.destroy()
        self.mini = None
        self._bind()
        self.root.lift()

    def _tray_action(self, action):
        if action == "ready":
            if self.minimized and self.settings["minimize"] == "最小化到托盘":
                self.root.withdraw()
            return
        if self.modal:
            window = self.root.grab_current()
            if window:
                window.winfo_toplevel().lift()
            return
        if action == "quit":
            self._on_close()
        elif action == "show":
            window = self.mini or self.root
            if self.minimized:
                window.deiconify()
                window.state("normal")
            window.lift()
            window.focus_force()

    def _desktop(self):
        now = time.monotonic()
        if now < self.next_desktop or self.modal or self.minimized:
            return
        self.next_desktop = now + .15
        if self.mini:
            self.mini.refresh()
            return
        try:
            x, y = target_window.cursor_position()
            monitors = win.monitors()
            for index, (l, t, r, b, *_) in enumerate(monitors, 1):
                if l <= x < r and t <= y < b:
                    self.cursor_label.config(text=f"显示器 {index}    X {x}   Y {y}")
                    break
        except (OSError, Halt):
            self.cursor_label.config(text="无法读取坐标")
        except tk.TclError:
            logging.warning("坐标标签刷新失败", exc_info=True)
        if not self.runner.busy and self._point_preview_offset() != self.point_preview_offset:
            self._points(self._selected())
        self._check_size()
        if self.dark != dark_mode(self.settings["theme"]):
            appearance(self)
            self._resize()

    def _toggle_topmost(self):
        self.topmost.set(not self.topmost.get())
        self.root.attributes("-topmost", self.topmost.get())
        if self._save(self.settings_store, self._settings()):
            self._status("窗口已置顶" if self.topmost.get() else "已取消窗口置顶")
        else:
            self.topmost.set(not self.topmost.get())
            self.root.attributes("-topmost", self.topmost.get())

    def _system_stop(self, reason):
        self.ignore_before = self.panic_until = time.monotonic() + .35
        self.runner.stop(reason, End.PROTECTION)

    def _emergency(self, failed=False):
        if failed:
            self.runner.stop("热键服务异常退出，连点已停止", End.FAILURE)
            self.events.put(("service", "failed", time.monotonic()))
            return
        self.panic_until = self.ignore_before = time.monotonic() + 0.35
        self.runner.stop("已紧急停止", End.EMERGENCY)

    def _error(self, kind, error, trace):
        self.runner.stop("程序异常，已停止", End.FAILURE)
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
        self.validate_import(data["profiles"], data["settings"])
        if not recovery:
            keys = run_keys(data["settings"])
            self._register_candidate({**keys, **self._scheme_keys(data["profiles"])})
        try:
            self.backups.restore(data, self.stores, recovery=recovery)
        except (OSError, ValueError):
            if not recovery:
                self._bind()
            raise
        return data

    def _status(self, text, color="#225c96"):
        self.last_message = text, color
        if self.dark:
            color = {"red": "#ff9797", "#087257": "#73e7b8", "#475569": "#bdcde3"}.get(color, "#98cbff")
        icon = "⚠" if color in ("red", "#ff9797") else "●"
        try:
            self.status_label.config(text=f"{icon} {text}", foreground=color)
        except tk.TclError:
            if not self.root.winfo_exists() or not self.start_btn.winfo_exists():
                raise
            logging.warning("状态文字刷新失败", exc_info=True)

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
            with win.center_native_dialogs():
                return fn(*args, parent=self.mini or self.root, **kwargs)
        finally:
            self.modal = False
            if not self.closing:
                self._bind()

    def _build_ui(self):
        self.undo, self.targets = {}, {}
        self.overlay = Overlay()
        self.last_stats = 0
        self.marker_preview = None
        self.mode_var = tk.StringVar(value="fixed")
        self.profile_var = tk.StringVar()
        self.topmost = tk.BooleanVar(value=self.settings["topmost"])
        self.interval_var, self.loop_var = tk.StringVar(), tk.StringVar()
        self.click_type_var = tk.StringVar()
        self.canvas = tk.Canvas(self.root, highlightthickness=0, borderwidth=0)
        self.scroll = ttk.Scrollbar(self.root, command=self.canvas.yview)
        self.hscroll = ttk.Scrollbar(self.root, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.scroll.set, xscrollcommand=self.hscroll.set)
        self.canvas.pack(fill="both", expand=True)
        self.panel_padding = 12
        main = self.content = ttk.Frame(self.canvas, padding=self.panel_padding)
        self.panel = self.canvas.create_window(0, 0, window=main, anchor="nw")
        self.canvas.bind("<Configure>", self._fit)
        main.bind("<Configure>", self._fit)

        def line(parent, gap=6):
            row = ttk.Frame(parent)
            row.pack(fill="x", pady=(0, gap))
            return row

        def button(parent, text, command, width=7, side="left"):
            b = ttk.Button(parent, text=text, width=width, command=command)
            b.pack(side=side, padx=3)
            return b

        self.upper_buttons = []

        def upper_button(parent, text, command):
            slot = ttk.Frame(parent)
            slot.pack(side="right", padx=3)
            slot.pack_propagate(False)
            control = ttk.Button(slot, text=text, command=command, width=-1)
            control.pack(fill="both", expand=True)
            self.upper_buttons.append(control)
            return control

        tools = line(main)
        self.view_btn = button(tools, "简洁模式", self._view, 10)
        self.mini_btn = button(tools, "迷你窗", self._collapse, 10)
        self.pref_btn = upper_button(tools, "设置", self._preferences)
        self.cursor_label = ttk.Label(tools, width=32, anchor="e", style="Muted.TLabel")
        self.cursor_label.pack(side="right", padx=8)
        row = line(main)
        self.mode_row = row
        self.mode_fixed_rb = ttk.Radiobutton(row, text="固定点位", value="fixed",
                                            variable=self.mode_var, command=self._change_mode)
        self.mode_fixed_rb.pack(side="left", padx=6)
        self.mode_follow_rb = ttk.Radiobutton(row, text="跟随鼠标", value="follow",
                                             variable=self.mode_var, command=self._change_mode)
        self.mode_follow_rb.pack(side="left", padx=6)
        self.backup_btn = upper_button(row, "备份管理", self._restore_backup)
        self.save_backup_btn = upper_button(row, "保存备份", self._save_backup)
        ttk.Label(row, text="方案循环次数").pack(side="left", padx=(14, 4))
        self.loop_spin = ttk.Spinbox(row, from_=0, to=MAX_LOOP, textvariable=self.loop_var, width=7)
        self.loop_spin.pack(side="left")
        ttk.Label(row, text="0 为无限", style="Muted.TLabel").pack(side="left", padx=5)
        row = line(main, 8)
        self.profile_row = row
        self.profile_cb = ttk.Combobox(row, textvariable=self.profile_var, state="readonly", width=15)
        self.profile_cb.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.profile_cb.bind("<<ComboboxSelected>>", self._select)
        ttk.Label(row, text="方案热键", style="Muted.TLabel").pack(side="left", padx=(5, 4))
        self.shortcut = ttk.Label(row, style="Accent.TLabel", anchor="center", width=16)
        self.shortcut.pack(side="left", padx=(0, 6))
        self.manage_btn = upper_button(row, "方案管理", self._manage)
        self.btn_new = upper_button(row, "新建方案", self._new_profile)
        self.points_frame = ttk.LabelFrame(main, padding=8)
        self.points_frame.pack(fill="both", expand=True, pady=(0, 8))
        self.follow_panel = ttk.Frame(self.points_frame)
        center = ttk.Frame(self.follow_panel)
        center.pack(expand=True)
        ttk.Label(center, text="每轮点击鼠标当前位置一次。绑定窗口后，仅在其内容区域内点击。").pack()
        self.compat_row = ttk.Frame(center)
        self.compat_var = tk.BooleanVar()
        self.compat_switch = ttk.Checkbutton(self.compat_row, text="兼容点击", variable=self.compat_var,
                                             command=self._change_compat)
        self.compat_switch.pack(side="left", padx=(0, 10))
        ttk.Label(self.compat_row, text="仅用于部分特殊应用，非必要请勿开启。可能影响兼容性或性能。",
                  style="Muted.TLabel", wraplength=550).pack(side="left")
        self.compat_note = ttk.Label(center, style="Accent.TLabel",
                                     text="开启后使用系统鼠标输入，请先绑定窗口并保持目标在前台。")
        self.fixed_container = ttk.Frame(self.points_frame)
        self.fixed_container.pack(fill="both", expand=True)
        # Treeview recomputes column widths when stretched. Do not feed that
        # expanded width back into the next minimum size calculation.
        table = self.point_table = ttk.Frame(self.fixed_container, width=710)
        table.pack_propagate(False)
        table.pack(fill="both", expand=True, pady=(0, 6))
        columns = ["序号", "X", "Y", "按键方式", "点击次数", "点击后暂停"]
        self.tree = ttk.Treeview(table, columns=columns, show="headings", height=5,
                                 selectmode="extended", style="Points.Treeview")
        for col, width in zip(columns, [58, 91, 91, 166, 108, 170]):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=width, anchor="center", minwidth=40)
        bar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.edit_selection = ()
        self.tree.bind("<Double-1>", self._double_click)
        bind_row_drag(self.tree, self._drag_start, self._drop)
        self.point_hint = ttk.Label(self.fixed_container, style="Muted.TLabel")
        self.point_hint.pack(anchor="w", pady=(0, 4))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._draw() if self.overlay.windows else None)
        for key, cmd in [("<Delete>", "delete"), ("<Control-z>", "undo"), ("<Control-a>", "all")]:
            self.tree.bind(key, lambda e, name=cmd: self._edit(name))
        row = line(self.fixed_container, 0)
        self.point_tools = row
        for title, op in [("上移", "up"), ("下移", "down"),
                          ("删除", "delete"), ("清空", "clear"), ("撤销", "undo")]:
            button(row, title, lambda name=op: self._edit(name), 8)
        button(row, "标记设置", self._markers, 10, "right")
        self.preview_btn = button(row, "显示点位", self._preview, 10, "right")

        cfg = ttk.LabelFrame(main, text="点位参数设置", padding=(9, 4))
        cfg.pack(fill="x")
        row = line(cfg, 0)
        ttk.Label(row, text="点击后暂停（秒）").pack(side="left")
        self.interval_spin = ttk.Spinbox(row, textvariable=self.interval_var, width=7,
                                         from_=.05, to=MAX_INTERVAL, increment=.05)
        self.interval_spin.pack(side="left", padx=(6, 0))
        ttk.Label(row, text="点击次数").pack(side="left", padx=(16, 6))
        self.count_var = tk.StringVar()
        self.count_spin = ttk.Spinbox(row, from_=1, to=MAX_LOOP, textvariable=self.count_var, width=7)
        self.count_spin.pack(side="left")
        ttk.Label(row, text="按键方式").pack(side="left", padx=(16, 6))
        self.action_box = ttk.Combobox(row, state="readonly", width=8)
        self.action_box.pack(side="left", padx=(0, 10))
        self.click_type_var.trace_add("write", lambda *_: self.action_box.set(ACTIONS[self.click_type_var.get()]))
        self.action_box.bind("<<ComboboxSelected>>",
                             lambda _: self.click_type_var.set(tuple(ACTIONS)[self.action_box.current()]))
        hint(self.action_box, lambda: "新点位默认长按 0.5 秒，已有点位保留各自时长。双击点位可调整。"
             if self.click_type_var.get() == "hold" else "")
        self.apply_btn = button(row, "应用到选中点位", self._apply_selected, 13, "right")

        self.rule_vars = {key: tk.StringVar() for key in ("delay", "duration", "max_clicks", "until")}
        groups = line(main, 4)
        start = ttk.LabelFrame(groups, text="启动倒计时", padding=(8, 4))
        start.pack(side="left", padx=(0, 8))
        stop = ttk.LabelFrame(groups, text="停止条件", padding=(8, 4))
        stop.pack(side="left", fill="x", expand=True)
        delay = ttk.Entry(start, textvariable=self.rule_vars["delay"], width=7)
        delay.pack(side="left", padx=3)
        hint(delay, "启动前等待 0～86400 秒，0 表示立即开始")
        ttk.Label(start, text="秒").pack(side="left")
        for col, (label, key) in enumerate((("运行时间（秒）", "duration"), ("点击次数", "max_clicks"),
                                             ("今日停止时间", "until"))):
            stop.columnconfigure(col*2+1, weight=1, uniform="limit")
            ttk.Label(stop, text=label).grid(row=0, column=col*2, padx=(12 if col else 0, 6))
            entry = ttk.Entry(stop, textvariable=self.rule_vars[key], width=9)
            entry.grid(row=0, column=col*2+1, sticky="ew")
            hint(entry, {"duration": "倒计时结束后运行 0～86400 秒，0 表示不限",
                         "max_clicks": "累计点击 0～999999999 次，限整数，0 表示不限",
                         "until": "今日 00:00:00～23:59:59，可省略秒，留空关闭"}[key])
            if key == "until":
                self.until_entry = entry
                self.time_hint = tk.Label(entry, text="HH:MM:SS", fg="#9ca3af", bg="white",
                                          borderwidth=0, padx=0, pady=0, cursor="xterm")
                self.time_hint.bind("<Button-1>", lambda event: self._focus_time())
                self.time_hint.bind("<Enter>", lambda event: self.until_entry.event_generate("<Enter>", state=event.state))
                self.time_hint.bind("<Leave>", lambda event: self.until_entry.event_generate("<Leave>"))
                entry.bind("<FocusIn>", self._time_hint)
                entry.bind("<FocusOut>", self._time_hint)
                self.rule_vars[key].trace_add("write", self._time_hint)
        row = line(main, 0)
        button(row, "绑定窗口", self._choose_window, 10)
        self.unbind_btn = button(row, "解除绑定", self._unbind_window, 10)
        self.window_text = ttk.Label(row, width=38)
        self.window_text.pack(side="left", padx=10)
        self.parameter_rows = (cfg, groups, row)
        self.digest = ttk.Label(main, style="Accent.TLabel", wraplength=720, padding=4)
        self.stats = ttk.Label(main, width=1, style="Accent.TLabel", padding=(3, 8), anchor="w")
        self.stats.pack(fill="x")
        self.progress_row = ttk.Frame(main, padding=(0, 0, 0, 7))
        self.progress_label = ttk.Label(self.progress_row, width=15, style="Accent.TLabel")
        self.progress_label.pack(side="left")
        self.progress = ttk.Progressbar(self.progress_row, maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)
        row = self.run_controls = line(main, 0)
        self.start_btn = button(row, "启动", self._toggle, 14, "right")
        self.emergency_btn = button(row, "紧急停止", self._emergency, 14, "right")
        self.status_label = ttk.Label(row, text="已停止", foreground="#475569", anchor="w", width=1, wraplength=490)
        self.status_label.pack(before=self.start_btn, side="left", padx=8, fill="x", expand=True)
        self.status_label.bind("<Configure>", lambda e: self.status_label.configure(wraplength=max(180, e.width)))
        # Keep room for two status lines so a protection wait does not resize the window.
        self.status_measure = ttk.Label(row, text="等待\n等待")
        self.status_space = ttk.Frame(row, width=1)
        self.status_space.pack(before=self.status_label, side="left")
        # Keep the two rows above the table at button height in either view.
        self.header_heights = [ttk.Frame(row, width=1) for row in (self.mode_row, self.profile_row)]
        self.advanced = []
        for parent, hidden in (
                (main, self.parameter_rows),
                (tools, (self.cursor_label,)),
                (self.mode_row, (self.backup_btn.master, self.save_backup_btn.master)),
                (self.profile_row, (self.btn_new.master, self.manage_btn.master)),
                (self.fixed_container, (self.point_hint, self.point_tools))):
            order = parent.pack_slaves()
            for index, widget in enumerate(order):
                if widget in hidden:
                    info = widget.pack_info()
                    info.pop("in")
                    self.advanced.append((widget, info, order[index+1:index+2]))

        for spacer in self.header_heights:
            spacer.pack(side="right")
        add_hints(main)
        for widget, text in [
            (self.manage_btn, "搜索、分组、收藏、排序和导入导出方案"),
            (self.pref_btn, "界面、快捷键、提示音和运行保护"),
            (self.emergency_btn, "立即停止当前连点，倒计时和等待期间也可使用"),
            (self.start_btn, "启动连点，运行时点击可停止"),
            (self.view_btn, "切换视图，所有运行条件持续生效"),
            (self.shortcut, "按下方案热键只切换方案。编辑方案请切换到高级模式。"),
            (self.interval_spin, "每次点击后暂停 0.05～9999 秒"),
            (self.loop_spin, "整张列表执行 0～99999 轮，限整数，0 表示无限"),
            (self.count_spin, "每轮在此点位执行 1～99999 次，限整数")]:
            hint(widget, text)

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
        if target is not None and self.settings["view"] == "高级":
            try:
                target.update(self._read_fields())
            except ValueError:
                # Automatic snapshots keep the last valid values while a number is being typed.
                if manual:
                    raise
        self.backups.save(profiles, settings, manual=manual)
        if not manual:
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
        path = self._dialog(lambda parent: BackupDialog(parent, self.backups, self.validate_import).result)
        if not path or self.closing:
            return
        try:
            data = self._restore_files(path)
        except (OSError, ValueError, RecursionError) as exc:
            self._dialog(messagebox.showerror, "恢复失败", str(exc))
            return
        self._apply_restore(data)

    def _apply_restore(self, data):
        self.profiles, self.settings = data["profiles"], data["settings"]
        self.undo.clear()
        self.targets.clear()
        self.keys = run_keys(self.settings)
        self.current = self.settings["current_profile"]
        if self.current not in self.profiles:
            self.current = next(iter(self.profiles), "")
        self.mode = self.settings["mode"]
        self.topmost.set(self.settings["topmost"])
        self.root.attributes("-topmost", self.topmost.get())
        self.pin.paint()
        appearance(self)
        self._layout_view()
        self._refresh()
        self._resize()
        if self._bind():
            self._status("配置已恢复，未启动连点")

    def _target(self):
        return self.settings["follow"] if self.mode == "follow" else self.profiles.get(self.current)

    def _fields(self, data):
        self.interval_var.set(fmt(data["interval"]))
        self.loop_var.set(str(data["loop_count"]))
        self.count_var.set(str(data.get("point_count", 1)))
        self.action_box.configure(values=list(ACTIONS.values()) if self.mode == "fixed" else list(ACTIONS.values())[:2])
        self.click_type_var.set(data["button"])
        for key, value in self.rule_vars.items():
            value.set(str(data.get(key, "" if key == "until" else 0)))

    def _commit(self):
        if self.settings["view"] == "简洁":
            return True
        target = self._target()
        if target is None:
            return True
        try:
            values = self._read_fields()
        except ValueError as exc:
            self._fields(target)
            self._status(f"{exc}，已还原", "red")
            notify(self.settings, "异常提示音")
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

    def _refresh(self, *, resize=True):
        self._hide()
        fixed = self.mode == "fixed"
        self.mode_var.set(self.mode)
        self.profile_cb.configure(values=list(self.profiles), state="readonly" if fixed else "disabled")
        self.profile_var.set(self.current if fixed else "")
        if self.settings["view"] == "简洁":
            if fixed and not self.profile_row.winfo_manager():
                self.profile_row.pack(before=self.points_frame, fill="x", pady=(0, 8))
            elif not fixed:
                self.profile_row.pack_forget()
        self._loop_state()
        self.count_spin.configure(state="normal" if fixed and self.current else "disabled")
        self.apply_btn.configure(state="normal" if fixed and self.current else "disabled")
        self.btn_new.configure(state="normal" if fixed else "disabled")
        if fixed:
            self.follow_panel.pack_forget()
            self.fixed_container.pack(fill="both", expand=True)
        else:
            self.fixed_container.pack_forget()
            self.follow_panel.pack(fill="both", expand=True)
        self._fields(self._target() or options({}))
        self._points()
        self._summary()
        self._labels()
        if resize and self.root.state() in ("normal", "zoomed") and not self.mini:
            self._resize()

    def _labels(self):
        capture = win.show_key(self.keys["f2_hotkey"])
        toggle = win.show_key(self.keys["f4_hotkey"])
        title = "点位列表" if self.mode == "fixed" else "跟随鼠标"
        compact = self.settings["view"] == "简洁"
        if not compact and self.mode == "fixed":
            self.point_hint.config(text=f"按 {capture} 采集点位，双击编辑点位参数，拖动排序，Ctrl / Shift 多选。")
        self.points_frame.config(text=title)
        panic = win.show_key(self.keys["panic_hotkey"])
        running = self.runner.busy
        stopping = running and self.runner.event.is_set()
        label = "正在停止…" if stopping else ("停止" if running else "启动")
        if self.settings["trigger"] == "按住" and not running:
            toggle = "按住 " + toggle
        width = max(14, len(toggle) + 10, len(panic) + 10)
        # Long shortcuts need the full row. Keep status messages readable above them.
        side = "top" if width > 20 else "left"
        if self.status_label.pack_info()["side"] != side:
            self.status_label.pack_configure(side=side, expand=side == "left", pady=(0, 4) if side == "top" else 0)
            self._size_status_space()
        self.start_btn.configure(text=f"{label} ({toggle})", width=width, compound="left",
                                 image=self.icons["stop" if running else "play"],
                                 state="disabled" if stopping else "normal")
        self.emergency_btn.configure(text=f"紧急停止 ({panic})", width=width,
                                     image=self.icons["emergency"], compound="left",
                                     state="normal" if running and not stopping else "disabled")

    def _points(self, selected=()):
        self.edit_selection = ()
        self.tree.delete(*self.tree.get_children())
        rows = self.profiles.get(self.current, {}).get("points", [])
        dx, dy = self._point_preview_offset()
        self.point_preview_offset = (dx, dy)
        for i, raw in enumerate(rows):
            p = point(raw)
            label = ACTIONS[p["button"]]
            if p["button"] == "hold":
                label += f' {p["hold"]:g} 秒'
            delay = fmt(p["interval"]) + " 秒"
            self.tree.insert("", "end", iid=str(i), values=(i+1, p["x"] + dx, p["y"] + dy, label, p["count"], delay),
                             tags=("alt",) if i % 2 else ())
        if selected:
            self.tree.selection_set([str(i) for i in selected])
            self.tree.see(str(selected[-1]))
        if self.overlay.windows:
            self._draw()

    def _point_preview_offset(self):
        if self.mode == "fixed" and self.settings["fixed_safety"]:
            binding = self.targets.get(self.current)
            if binding:
                try:
                    return binding.translate((0, 0))
                except Halt:
                    pass
        return 0, 0

    def _selected(self):
        return sorted(int(item) for item in self.tree.selection())

    def _select(self, event=None):
        name = self.profile_var.get()
        if not self.runner.busy and name in self.profiles and self._commit():
            self.current = name
            self.profiles[name]["used"] = time.time_ns()
        self._refresh()

    def _change_mode(self):
        if not self.runner.busy and self._commit():
            self.mode = self.mode_var.get()
        self._refresh()
        self._bind()

    def _new_profile(self):
        if self.runner.busy or not self._can_edit_points() or not self._commit():
            return
        name = self._dialog(ask_name, "新建方案", "请输入方案名称")
        if name is None:
            return
        name = name.strip()
        if not name or name in self.profiles:
            self._status("请填写方案名称，并避免与已有方案重名", "red")
            return
        values = self.profiles.copy()
        values[name] = dict(points=[], point_count=1, **options({}), **limits({}))
        if self._save(self.profile_store, values):
            self.current, self.profiles = name, values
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

    def _recaptured(self, xy):
        guard = self._guard()
        if guard:
            guard.check_location(xy)
            return guard.translate(xy, to_base=True)
        return xy

    def _can_edit_points(self):
        return self.mode == "fixed" and self.settings["view"] == "高级" and self.mini is None

    def _capture(self, xy=None):
        if self.runner.busy or not self._can_edit_points() or self.minimized:
            return
        if not self.current:
            self._status("请先选择方案，或点击「新建方案」", "red")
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
            notify(self.settings, "采集")
            self._status(f"已采集点位（{x}, {y}），点击次数 {data['point_count']}")

    def _apply_selected(self):
        if self.runner.busy or not self._can_edit_points() or not self.current:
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
            self._status(f"已更新 {len(selected)} 个点位的点击后暂停、按键方式和点击次数")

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
        self._summary()
        return True

    def _double_click(self, event):
        item = self.tree.identify_row(event.y)
        if item and self._can_edit_points() and not self.runner.busy:
            # The first click collapses a multi-selection before Tk sees the second.
            selected = self.edit_selection
            self.tree.selection_set(selected if item in selected else (item,))
            return self._edit()

    def _drag_start(self, item):
        if self._can_edit_points() and not self.runner.busy:
            self.edit_selection = self.tree.selection()
            selected = self._selected()
            return selected if int(item) in selected else [int(item)]

    def _drop(self, group, before):
        if not self._can_edit_points() or self.runner.busy or not self.current:
            return
        rows = self._target()["points"]
        ordered, picked = reorder(rows, group, before)
        if rows != ordered:
            self._replace(ordered, picked)
        return "break"

    def _edit(self, action="edit"):
        if self.runner.busy or not self._can_edit_points() or not self.current:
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
            restore = bool(self.overlay.windows) and len(sel) == 1
            if restore:
                self._hide()
            marker = Overlay()

            def preview(xy, number):
                try:
                    coord = self._absolute(xy) if xy else None
                    if coord and visible(coord, win.monitors()):
                        marker.show(self.root, [coord], [0], self.settings, first=number)
                        return
                except Halt as exc:
                    self._status(str(exc), "red")
                marker.hide()

            try:
                form = self._dialog(lambda parent: PointForm(parent, [rows[i] for i in sel],
                                      self._recaptured, sel[0]+1, len(rows), preview))
                if form.result:
                    for i, value in zip(sel, form.result):
                        rows[i] = value
                    if len(sel) == 1:
                        rows.insert(form.position-1, rows.pop(sel[0]))
                        sel = [form.position-1]
                    self._replace(rows, sel)
            finally:
                marker.hide()
                if restore:
                    self._draw()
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

    def _preview_markers(self, values):
        self.marker_preview = values
        if self.overlay.windows:
            self._draw()

    def _markers(self):
        try:
            result = self._dialog(lambda parent: MarkerForm(parent, self.settings, self._preview_markers).result)
            if result and self._save(self.settings_store, {**self._settings(), **result}):
                self.settings.update(result)
                self._status("标记设置已保存")
        finally:
            self.marker_preview = None
            if self.overlay.windows:
                self._draw()

    def _change_compat(self):
        if self.mode != "follow" or self.runner.busy:
            self._summary()
            return
        values = self._settings()
        values["follow"] = dict(values["follow"], compat_click=self.compat_var.get())
        try:
            self.settings_store.save(values)
        except (OSError, ValueError):
            self._status("兼容点击设置保存失败，已恢复原设置", "red")
        else:
            self.settings["follow"] = values["follow"]
            self._status("已保存跟随鼠标的点击方式")
        self._summary()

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
            text = "兼容点击需先绑定窗口" if data["compat_click"] else "未绑定，点击鼠标当前位置"
        else:
            text = "未绑定，使用屏幕坐标"
        self.unbind_btn.config(state="normal" if rules["origin"] is not None else "disabled")
        self.window_text.config(text=guard.title[:32] if guard else text)
        key = data.get("hotkey")
        label = win.show_key(key) if key else "未设置"
        if self.mode == "follow":
            label = "不适用"
        elif not self.current:
            label = "未选择方案"
        self.shortcut.config(text=label, width=max(14, len(label)+1))
        action = f"共 {len(data.get('points', []))} 个点位" if self.mode == "fixed" else (
            f"{ACTIONS[data['button']]} · 点击后暂停 {data['interval']:g} 秒")
        if self.mode == "fixed" and not self.current:
            action = "请切换到高级模式新建方案"
        parts = [action]
        compat = self.mode == "follow" and data.get("compat_click", False)
        self.compat_var.set(compat)
        if compat:
            parts.append("兼容点击" if guard else "兼容点击需绑定窗口")
        for key, title, unit in (("delay", "倒计时", " 秒"), ("duration", "运行时间", " 秒"),
                                 ("max_clicks", "累计点击", " 次"), ("until", "今日停止", "")):
            if rules[key]:
                parts.append(f"{title} {rules[key]}{unit}")
        if guard or rules["origin"] is not None:
            parts.append(self.window_text.cget("text"))
        self.digest.config(text=" · ".join(parts))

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
                hint = ("仅点击目标窗口的内容区域。越界时禁止点击，\n按「设置 → 高级」中的选项等待返回或超限停止。" if follow else
                        "请先将点位对准目标窗口。安全模式下，运行中窗口移动会停止连点。")
                ttk.Label(d.panel, text=hint + "\n目标窗口需保持在前台。重启后请重新绑定窗口。").pack(pady=8)

            def values(d):
                if d.title_.get() not in choices:
                    raise ValueError("请选择目标窗口")
                return choices[d.title_.get()]
        hwnd = self._dialog(lambda parent: Select(parent, "绑定窗口").result)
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
            if self.mode == "fixed":
                self._points(self._selected())
            self._summary()
            self._status("请切到目标窗口后使用启动/停止快捷键")
        else:
            data["origin"] = old

    def _unbind_window(self):
        data = self._target()
        if not data or data.get("origin") is None:
            return
        prompt = "确定解除窗口绑定吗？"
        if self.mode == "fixed":
            prompt += "固定点位将恢复绑定前保存的屏幕坐标。"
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

    def _switch(self, name):
        if not self.runner.busy and name in self.profiles and self._commit():
            self.current, self.mode = name, "fixed"
            self.profiles[name]["used"] = time.time_ns()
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
        if not re.fullmatch(r"[0-9]{1,9}", raw["max_clicks"]):
            raise ValueError("停止条件中的点击次数须为 0 至 999999999 的整数")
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
        show = bool(fractions) and r.busy
        if show:
            percent = min(100, 100 * max(fractions))
            self.progress_label.configure(text=f"运行进度  {int(percent)}%")
            self.progress.configure(value=percent)
        if show != bool(self.progress_row.winfo_manager()):
            if show:
                self.progress_row.pack(before=self.run_controls, fill="x")
            else:
                self.progress_row.pack_forget()
        point_info = f"点位 {r.index}/{total}    " if r.task and r.task.points else ""
        self.stats.config(text=f"{name[:12]}    {point_info}完成 {r.cycles} 轮    "
                          f"点击 {r.count} 次    {elapsed}    {speed:.1f} 次/秒{remaining}")
        if r.busy:
            message = f"启动倒计时 {r.remaining:.1f} 秒" if r.remaining else "运行中"
            if r.waiting_for:
                message = r.waiting_for
            if r.task.compat_click:
                message = "兼容点击 · " + message
            if not r.waiting_for:
                message = self.key_warning or r.notice or message
            self._status(message, "#087257")
            self._labels()

    def _editing(self, enabled):
        def children(frame):
            for child in frame.winfo_children():
                if isinstance(child, (ttk.Button, ttk.Checkbutton, ttk.Radiobutton, ttk.Spinbox, ttk.Entry, ttk.Combobox)):
                    child.state(["!disabled" if enabled else "disabled"])
                children(child)
        children(self.root)
        if enabled:
            self._refresh(resize=False)
        else:
            self.start_btn.state(["!disabled"])
            self.mini_btn.state(["!disabled"])
            self._labels()

    @staticmethod
    def _mini_keys(keys):
        return {name: keys[name] for name in ("panic_hotkey", "f4_hotkey")}

    def _active_keys(self, keys):
        if self.modal or self.minimized:
            return {"panic_hotkey": keys["panic_hotkey"]}
        if self.mini:
            return self._mini_keys(keys)
        active = self._all_keys(keys)
        if not self._can_edit_points():
            active.pop("f2_hotkey")
        return active

    def _bind(self):
        active = self._active_keys(self.keys)
        self.key_warning = ""
        try:
            win.check_keys(self._all_keys(self.keys))
            try:
                self.revision = self.hotkeys.configure(active)
            except ValueError as exc:
                if "f4_hotkey" not in active or len(active) <= 2:
                    raise
                self.revision = self.hotkeys.configure(self._mini_keys(active))
                self.key_warning = "部分热键冲突，仅启停和紧急键可用"
                logging.warning("可选热键注册失败：%s", exc)
                self._status(self.key_warning, "red")
            self.ready = True
        except (ValueError, RuntimeError) as exc:
            reason = ("热键服务无响应，连点已停止" if isinstance(exc, RuntimeError)
                      else f"热键注册失败，连点已停止。{exc}")
            self.runner.stop(reason, End.FAILURE)
            self.ready = False
            self.revision = None
            self._status(str(exc), "red")
            try:
                self.hotkeys.configure({"panic_hotkey": self.keys["panic_hotkey"]})
            except (ValueError, RuntimeError):
                logging.warning("紧急键注册失败")
        self._labels()
        return self.ready

    def _record(self, action, parent, keys, *, trigger=None):
        if action in preference_locks(self):
            return None
        if action.startswith("switch:") and (self.mini or self.settings["view"] == "简洁"):
            return None
        dialog = tk.Toplevel(parent)
        dialog.withdraw()
        title = (f"热键 · {action[7:]}" if action.startswith("switch:")
                 else f"快捷键 · {KEY_LABELS[action]}")
        dialog.title(title)
        dialog.transient(parent)
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        prompt = "请按功能键或组合键"
        display = ttk.Label(dialog, text=prompt, width=38, wraplength=390, anchor="center", justify="center")
        display.pack(padx=18, pady=18)
        row = ttk.Frame(dialog)
        row.pack(pady=(0, 14))
        choice = result = timer = None
        modifiers = {16, 17, 18, 91, 92}
        modifier_only = False

        def reset():
            nonlocal timer
            if timer is not None:
                dialog.after_cancel(timer)
                timer = None
            display.configure(text=prompt, style="TLabel")

        def reject(message="该按键暂不支持"):
            nonlocal choice, timer
            reset()
            choice = None
            display.configure(text=message, style="Accent.TLabel")
            timer = dialog.after(1500, reset)
            notify(self.settings, "异常提示音")

        def record(event):
            nonlocal choice, modifier_only
            reset()
            choice = None
            modifier_only = event.keycode in modifiers
            if modifier_only:
                return "break"
            bits = sum(bit for vk, bit in [(17, 2), (18, 1), (16, 4), (91, 8)]
                       if win.user.GetKeyState(vk) & 0x8000)
            if win.user.GetKeyState(92) & 0x8000:
                bits |= 8
            try:
                if not bits and not 112 <= event.keycode <= 135:
                    raise ValueError("该按键暂不支持")
                if action == "f4_hotkey" and trigger == "按住" and bits:
                    raise ValueError("按住模式请使用单个功能键")
                name = win.key_name((bits, event.keycode))
                if keys.get(action) and win.key_code(keys[action]) == (bits, event.keycode):
                    raise ValueError("已绑定此键，请换一个按键")
                win.check_keys({**keys, action: name})
                display.configure(text=win.show_key(name))
                choice = name
            except (StopIteration, ValueError) as exc:
                reject(str(exc) or "该按键暂不支持")
            return "break"

        def release(event):
            nonlocal modifier_only
            if modifier_only and event.keycode in modifiers:
                modifier_only = False
                reject()

        def confirm():
            nonlocal result
            if not choice:
                reject()
                return
            system_keys = {"ctrl+shift+esc", "ctrl+esc", "ctrl+alt+delete", "alt+tab",
                           "alt+shift+tab", "alt+esc", "alt+space", "alt+f4", "ctrl+space", "f12"}
            if choice in system_keys or win.key_code(choice)[0] & win.MODS["win"]:
                if not messagebox.askyesno("系统快捷键冲突",
                        f"{win.show_key(choice)} 可能被 Windows 占用或影响系统操作。仍要尝试注册吗？",
                        parent=dialog, default="no"):
                    return
            try:
                self.hotkeys.configure({"panic_hotkey": self.keys["panic_hotkey"], action: choice})
            except (ValueError, RuntimeError) as exc:
                reject(str(exc))
                return
            self._bind()
            result = choice
            dialog.destroy()

        def cleanup(event):
            if event.widget is dialog and timer is not None:
                dialog.after_cancel(timer)

        for label, command in (("确定", confirm), ("取消", dialog.destroy)):
            ttk.Button(row, text=label, command=command, takefocus=False).pack(side="left", padx=4)
        dialog.bind("<KeyPress>", record)
        dialog.bind("<KeyRelease>", release)
        dialog.bind("<Destroy>", cleanup)
        self.record_error = reject
        try:
            show_dialog(dialog, parent)
        finally:
            self.record_error = None
        return result

    def _unmap(self, event):
        if event.widget is self.root and not self.closing and not self.mini and not self.minimized:
            self.settings["geo"] = self.root.geometry()
            self._hide()
            self.minimized = True
            self.runner.stop("窗口已最小化，连点已停止", End.SYSTEM)
            if self.settings["minimize"] == "最小化到托盘" and self.tray.ready:
                self.root.withdraw()
            self._bind()

    def _map(self, event):
        if event.widget is self.root and self.minimized and not self.closing:
            self.minimized = False
            self._bind()

    @staticmethod
    def _check_corner(xy, label):
        if pyautogui.FAILSAFE and tuple(xy) in pyautogui.FAILSAFE_POINTS:
            raise Halt(f"{label}位于屏幕保护角落，请调整点位后启动")

    @staticmethod
    def _fixed_guards(coords, bound):
        windows = {}
        guards = []
        for index, xy in enumerate(coords, 1):
            hwnd = bound.hwnd if bound else win.window_at(xy)
            if not hwnd or target_window.pid(hwnd) == os.getpid():
                raise Halt(f"第 {index} 个点位无法确认目标窗口，请核对坐标和遮挡")
            if hwnd not in windows:
                windows[hwnd] = bound or target_window.Target(hwnd, "")
            guards.append(target_window.FixedPointGuard(windows[hwnd], xy, index))
        for guard in guards:
            guard.check(guard.xy)
        return tuple(guards)

    def _toggle(self, held=False, when=None):
        if self.runner.busy:
            self.runner.stop()
            self._labels()
            return
        if self.closing or self.modal or self.minimized or (not self.mini and self.root.state() not in ("normal", "zoomed")):
            return
        self._hide()
        if not self._bind() or not self._commit():
            return
        target = self._target()
        compat = self.mode == "follow" and target["compat_click"]
        if compat and not self.targets.get(None):
            self._status("请先绑定目标窗口，或在高级模式中关闭兼容点击", "red")
            return
        if self.mode == "fixed" and (not target or not target["points"]):
            self._status("请选择包含点位的方案", "red")
            return
        layout = win.monitors()
        try:
            guard = self._guard()
            if self.mini and not self.mini.place_clear():
                raise Halt("迷你窗遮挡点位，请展开后启动")
            steps = make_steps(target) if self.mode == "fixed" else ()
            coords = tuple(self._absolute(step.xy) for step in steps)
            for i, xy in enumerate(coords, 1):
                self._check_corner(xy, f"第 {i} 个点位")
                if not visible(xy, layout):
                    raise Halt(f"第 {i} 个点位已超出屏幕，未启动")
            fixed_guards = self._fixed_guards(coords, guard) if coords and self.settings["fixed_safety"] else ()
            rules = stop_rules(target)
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
        if (not self.ready or self.minimized or self.closing or (not self.mini and self.root.state() not in ("normal", "zoomed"))
                or time.monotonic() < self.panic_until):
            return
        config = options(target)
        self.run_name = self.current if self.mode == "fixed" else "跟随鼠标"
        release = None
        if held:
            vk = win.key_code(self.keys["f4_hotkey"])[1]
            def release():
                return not win.user.GetAsyncKeyState(vk) & 0x8000
        if compat:
            self.run_name = "跟随鼠标 · 兼容点击"
        start_keys = win.shortcut_pressed(self.keys["f4_hotkey"]) if when is not None else None
        safeguards = protection(self.settings)
        if fixed_guards:
            safeguards["stop_on_move"] = True
        if self.runner.start(Task(steps, layout=layout, guard=guard, released=release,
                                  fixed_guards=fixed_guards,
                                  mouse_buttons=target_window.check_mouse_buttons if fixed_guards else None,
                                  start_keys_down=start_keys,
                                  compat_click=compat, native=self.settings["backend"] == "Windows 原生",
                                  **safeguards, **config, **rules)):
            if when is not None:
                self.runner.started_at = when
            if self.mode == "fixed":
                target["used"] = time.time_ns()
            notify(self.settings, "开始")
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
                if revision == "service":
                    self.ready = False
                    self._status("热键服务异常退出，请重新启动程序", "red")
                    continue
                if revision == "tray":
                    self._tray_action(action)
                    if self.closing:
                        return
                    continue
                if action == "panic_hotkey":
                    if self.record_error:
                        self.record_error("该组合键已用于紧急停止")
                    self.ignore_before = max(self.ignore_before, when + 0.35)
                    if self.runner.busy and when >= self.runner.started_at and not self.runner.result:
                        self.runner.stop("已紧急停止", End.EMERGENCY)
                elif revision == self.revision and action in self._active_keys(self.keys):
                    if action == "f4_hotkey" and self.runner.busy:
                        if when < self.runner.started_at:
                            continue
                        self.runner.stop()
                        self.ignore_before = max(self.ignore_before, when + 0.15)
                        self._labels()
                        continue
                    if when < self.ignore_before or time.monotonic() - when >= 0.5:
                        continue
                    if action == "f4_hotkey":
                        self._toggle(held=self.settings["trigger"] == "按住", when=when)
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
                sound = self.runner.kind.sound
                if self.runner.notice:
                    done += " · " + self.runner.notice
                notify(self.settings, sound)
                self._status(done, "red" if sound == "异常提示音" else "#225c96")
            self._desktop()
            self._auto_backup()
        finally:
            if not self.closing:
                self.poll_id = self.root.after(15, self._poll)

    def _on_close(self):
        if self.closing:
            return
        self.closing = True
        self.tray.close()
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
            if target is not None and self.settings["view"] == "高级":
                try:
                    target.update(self._read_fields())
                except ValueError:
                    pass  # Keep the last valid values.
            ok = self._save(self.profile_store, self.profiles)
            if not self._save(self.settings_store, self._settings()) or not ok:
                messagebox.showwarning("保存失败", "部分更改未保存。请检查目录权限和配置文件。", parent=self.root)
        finally:
            self.pin.close()
            self.root.destroy()


def main():
    handle = win.instance()
    if not handle:
        win.user.MessageBoxW(None, "连点器已在运行，请从任务栏打开。", "连点器", 0x40)
        return
    app = monitor = None
    try:
        root = tk.Tk()
        root.withdraw()
        folder = data_dir(sys.argv[1:])
        with tempfile.TemporaryFile(dir=folder):
            pass
        log = RotatingFileHandler(folder / "autoclicker.log", maxBytes=256*1024,
                                  backupCount=3, encoding="utf-8", delay=True)
        logging.basicConfig(handlers=[log], level=logging.WARNING,
                            format="%(asctime)s %(levelname)s %(message)s")
        app = AutoClickerApp(root, folder)
        monitor = SessionEvents(app._system_stop)
        if not monitor.registered:
            app._status("无法监听会话切换，锁屏前请手动停止", "red")
        root.mainloop()
    except (OSError, ValueError, tk.TclError, RuntimeError) as exc:
        logging.exception("启动失败")
        win.user.MessageBoxW(None, f"请检查数据目录权限和配置文件。\n{exc}", "无法启动连点器", 0x10)
    finally:
        if monitor:
            monitor.close()
        if app and not app.closing:
            app.runner.stop()
            app.hotkeys.close()
        win.kernel.CloseHandle(handle)
