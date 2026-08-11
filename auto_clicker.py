"""
多方案连点器
功能：固定点位连点 / 跟随鼠标连点、多方案管理、快捷键切换
"""
import tkinter as tk
from tkinter import ttk, messagebox
import pyautogui
import threading
import time
import json
import os
import sys
import keyboard

pyautogui.PAUSE = 0

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "profiles.json")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")


class ClickerModel:
    def __init__(self):
        self.profiles = {}
        self.current_profile = None
        self.running = False
        self.stop_flag = False
        self.load()

    def load(self):
        try:
            if os.path.exists(CONFIG_FILE):
                with open(CONFIG_FILE, "r") as f:
                    self.profiles = json.load(f)
        except:
            self.profiles = {}

    def save(self):
        with open(CONFIG_FILE, "w") as f:
            json.dump(self.profiles, f)


def load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r") as f:
                return json.load(f)
    except:
        pass
    return {}


def save_settings(geo_str, mode, current_profile, **kwargs):
    try:
        data = {"geo": geo_str, "mode": mode, "current_profile": current_profile}
        data.update(kwargs)
        with open(SETTINGS_FILE, "w") as f:
            json.dump(data, f)
    except:
        pass


LABEL_WIDTH = 18
MAX_INTERVAL = 9999
MAX_LOOP = 99999


class AutoClickerApp:
    def __init__(self):
        self.model = ClickerModel()
        self._clamping = False
        self.root = tk.Tk()
        self.root.title("连点器")
        self.root.minsize(580, 530)
        self.root.attributes("-topmost", True)

        saved_settings = load_settings()
        saved_geo = saved_settings.get("geo", "")
        if saved_geo and "x" in saved_geo:
            self.root.geometry(saved_geo)
        else:
            self.root.geometry("630x680")
            self.root.update_idletasks()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            self.root.geometry(f"+{(sw-w)//2}+{(sh-h)//2}")

        self.f2_key = saved_settings.get("f2_hotkey", "f2")
        self.f4_key = saved_settings.get("f4_hotkey", "f4")
        self._setup_hotkeys(saved_settings)
        self._build_ui()
        self._refresh_profile_list()
        self._restore_session(saved_settings)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._hotkeys_active = True
        self.root.bind("<Unmap>", self._on_unmap)
        self.root.bind("<Map>", self._on_map)

    def _setup_hotkeys(self, settings=None):
        """注册或重注册 F2 和 F4 热键"""
        if settings is None:
            settings = load_settings()

        # 先注销旧热键
        for attr in ("_f2_hid", "_f4_hid"):
            hid = getattr(self, attr, None)
            if hid is not None:
                try:
                    keyboard.remove_hotkey(hid)
                except:
                    pass

        f2_key = settings.get("f2_hotkey", "f2")
        f4_key = settings.get("f4_hotkey", "f4")
        self.f2_key = f2_key
        self.f4_key = f4_key

        try:
            self._f2_hid = keyboard.add_hotkey(f2_key, self._capture_point, suppress=True)
        except:
            self._f2_hid = None
        try:
            self._f4_hid = keyboard.add_hotkey(f4_key, self._toggle_clicking, suppress=True)
        except:
            self._f4_hid = None

        # 同步按钮显示
        if hasattr(self, "f2_btn"):
            self.f2_btn.config(text=self._format_key(f2_key))
        if hasattr(self, "f4_btn"):
            self.f4_btn.config(text=self._format_key(f4_key))
        if hasattr(self, "f4_btn2"):
            self.f4_btn2.config(text=self._format_key(f4_key))
        if hasattr(self, "start_btn"):
            self.start_btn.config(text=f"▶ 开始连点 ({self._format_key(f4_key)})")
        if hasattr(self, "points_frame"):
            self.points_frame.config(text=f"点击点位  (按 {self._format_key(f2_key)} 捕获鼠标当前位置)")

    def _restore_session(self, saved):
        saved_mode = saved.get("mode", "fixed")
        self.mode_var.set(saved_mode)
        self._on_mode_change()
        if saved_mode == "fixed":
            sp = saved.get("current_profile", "")
            if sp and sp in self.model.profiles:
                self.profile_var.set(sp)
                self.model.current_profile = sp
                self._on_profile_select()

    def _center_dialog(self, dialog):
        dialog.update_idletasks()
        dw, dh = dialog.winfo_width(), dialog.winfo_height()
        rx, ry = self.root.winfo_x(), self.root.winfo_y()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        dialog.geometry(f"+{rx+(rw-dw)//2}+{ry+(rh-dh)//2}")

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
                                              value="fixed", command=self._on_mode_change)
        self.mode_fixed_rb.pack(side="left", padx=(0, 8))
        self.mode_follow_rb = ttk.Radiobutton(row0, text="跟随鼠标", variable=self.mode_var,
                                               value="follow", command=self._on_mode_change)
        self.mode_follow_rb.pack(side="left")

        row1 = ttk.Frame(mgr)
        row1.pack(fill="x")
        self.profile_var = tk.StringVar()
        self.profile_cb = ttk.Combobox(row1, textvariable=self.profile_var, state="readonly", width=30)
        self.profile_cb.pack(side="left", padx=(0, 8))
        self.profile_cb.bind("<<ComboboxSelected>>", self._on_profile_select)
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
        self.interval_var = tk.DoubleVar(value=0.5)
        self.interval_spin = ttk.Spinbox(cfg_row1, from_=0.05, to=MAX_INTERVAL, increment=0.05,
                                         textvariable=self.interval_var, width=10)
        self.interval_spin.pack(side="left", padx=8)
        self.interval_spin.bind("<FocusOut>", self._on_interval_focus_out)
        self.interval_var.trace_add("write", self._on_interval_change)

        cfg_row2 = ttk.Frame(cfg)
        cfg_row2.pack(fill="x", pady=(0, 6))
        ttk.Label(cfg_row2, text="循环次数 (0=无限)：", font=("", 10),
                  width=LABEL_WIDTH).pack(side="left")
        self.loop_var = tk.IntVar(value=0)
        self.loop_spin = ttk.Spinbox(cfg_row2, from_=0, to=MAX_LOOP, increment=1,
                                     textvariable=self.loop_var, width=10)
        self.loop_spin.pack(side="left", padx=8)
        self.loop_var.trace_add("write", self._on_loop_change)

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

        self.start_btn = ttk.Button(ctrl, text="▶ 开始连点 (F4)", command=self._toggle_clicking, width=22)
        self.start_btn.pack(side="left", padx=(0, 14))

        self.status_label = ttk.Label(ctrl, text="状态：已停止", foreground="red", font=("", 10))
        self.status_label.pack(side="left")

        # ===== 快捷键配置区 =====
        self.tip_frame = ttk.Frame(main)
        self.tip_frame.pack(fill="x", pady=(4, 0))

        # 固定点位模式：F2 + F4
        self.tip_fixed = ttk.Frame(self.tip_frame)
        self.tip_fixed.pack(fill="x")
        self.f2_btn = ttk.Button(self.tip_fixed, text=self._format_key(self.f2_key), width=8,
                                 command=lambda: self._change_hotkey("f2"))
        self.f2_btn.pack(side="left")
        self.f2_label = ttk.Label(self.tip_fixed, text="— 捕获鼠标位置", font=("", 10))
        self.f2_label.pack(side="left", padx=(4, 16))
        self.f4_btn = ttk.Button(self.tip_fixed, text=self._format_key(self.f4_key), width=8,
                                 command=lambda: self._change_hotkey("f4"))
        self.f4_btn.pack(side="left")
        self.f4_label = ttk.Label(self.tip_fixed, text="— 开始 / 停止连点", font=("", 10))
        self.f4_label.pack(side="left", padx=(4, 0))

        # 跟随鼠标模式：仅 F4
        self.tip_follow = ttk.Frame(self.tip_frame)
        self.f4_btn2 = ttk.Button(self.tip_follow, text=self._format_key(self.f4_key), width=8,
                                  command=lambda: self._change_hotkey("f4"))
        self.f4_btn2.pack(side="left")
        self.f4_label2 = ttk.Label(self.tip_follow, text="— 开始 / 停止连点", font=("", 10))
        self.f4_label2.pack(side="left", padx=(4, 0))

        # 通用提示
        ttk.Label(main, text="点击上方按钮可修改快捷键，支持组合键如 Ctrl+Shift+X",
                  font=("", 10)).pack(anchor="w", pady=(6, 0))

        # 初始状态
        self._on_mode_change()

    # ---------- 模式切换 ----------

    def _on_mode_change(self):
        mode = self.mode_var.get()
        if mode == "follow":
            self.fixed_container.pack_forget()
            self.follow_label.pack(fill="both", expand=True)
            self.points_frame.config(text="跟随鼠标")
            self.tip_fixed.pack_forget()
            self.tip_follow.pack(fill="x")
            self.profile_cb.config(state="disabled")
            self.btn_new.config(state="disabled")
            self.btn_del.config(state="disabled")
            self.loop_spin.config(state="disabled")
        else:
            self.follow_label.pack_forget()
            self.fixed_container.pack(fill="both", expand=True)
            self.points_frame.config(text="点击点位  (按 F2 捕获鼠标当前位置)")
            self.tip_follow.pack_forget()
            self.tip_fixed.pack(fill="x")
            self.profile_cb.config(state="readonly")
            self.btn_new.config(state="normal")
            self.btn_del.config(state="normal")
            self.loop_spin.config(state="normal")

    # ---------- 点击控制 ----------

    def _toggle_clicking(self):
        if self.model.running:
            self._stop()
        else:
            self._start()

    def _start(self):
        mode = self.mode_var.get()

        if mode == "fixed":
            name = self.profile_var.get()
            if not name or name not in self.model.profiles:
                messagebox.showwarning("提示", "请先选择或创建一个方案")
                return
            pts = self.model.profiles[name].get("points", [])
            if not pts:
                messagebox.showwarning("提示", "该方案没有设置点击点位")
                return
            profile = self.model.profiles[name]
            profile["interval"] = self.interval_var.get()
            profile["loop_count"] = self.loop_var.get()

        interval = max(self.interval_var.get(), 0.05)
        loop_count = self.loop_var.get()
        self.model.stop_flag = False
        self.model.running = True
        self.start_btn.config(text="■ 停止连点 (F4)")
        self.status_label.config(text="状态：运行中", foreground="green")
        t = threading.Thread(target=self._click_loop, args=(mode, interval, loop_count), daemon=True)
        t.start()

    def _stop(self):
        self.model.stop_flag = True
        self.model.running = False
        self.start_btn.config(text="▶ 开始连点 (F4)")
        self.status_label.config(text="状态：已停止", foreground="red")

    def _click_loop(self, mode, interval, loop_count):
        btn = self.click_type_var.get()
        name = self.profile_var.get()
        profile = self.model.profiles.get(name, {})
        points = profile.get("points", []) if mode == "fixed" else []
        total_points = len(points)
        point_idx = 0
        cycle = 0

        while not self.model.stop_flag:
            if mode == "follow":
                x, y = pyautogui.position()
            else:
                x, y = points[point_idx]
                point_idx += 1

            pyautogui.click(x, y, button=btn)

            if mode == "fixed" and point_idx >= total_points:
                cycle += 1
                if loop_count > 0 and cycle >= loop_count:
                    break
                point_idx = 0
            elif mode == "follow":
                cycle += 1
                if loop_count > 0 and cycle >= loop_count:
                    break

            remaining = interval
            while remaining > 0 and not self.model.stop_flag:
                sleep_chunk = min(remaining, 0.01)
                time.sleep(sleep_chunk)
                remaining -= sleep_chunk

        # 停止后释放可能卡住的修饰键
        try:
            pyautogui.keyUp('alt')
            pyautogui.keyUp('ctrl')
            pyautogui.keyUp('shift')
        except:
            pass

        self.root.after(0, self._on_thread_stop)

    def _on_thread_stop(self):
        self._stop()

    # ---------- 点位操作 ----------

    def _capture_point(self):
        if self.mode_var.get() == "follow":
            return

        x, y = pyautogui.position()
        name = self.profile_var.get()
        if not name:
            messagebox.showwarning("提示", "请先创建或选择一个方案")
            return
        if name not in self.model.profiles:
            return
        self.model.profiles[name].setdefault("points", []).append([x, y])
        self.model.save()
        self._refresh_point_list(scroll_to_bottom=True)
        self.status_label.config(text=f"已捕获 ({x}, {y})", foreground="blue")
        self.root.after(2000, lambda: self.status_label.config(
            text="状态：运行中" if self.model.running else "状态：已停止",
            foreground="green" if self.model.running else "red"))

    def _refresh_point_list(self, scroll_to_bottom=False):
        self.point_listbox.delete(0, tk.END)
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            pts = self.model.profiles[name].get("points", [])
            for i, (x, y) in enumerate(pts):
                self.point_listbox.insert(tk.END, f"#{i+1}: ({x:>5}, {y:>5})")
            if scroll_to_bottom and pts:
                self.point_listbox.yview_moveto(1)

    def _del_point(self):
        sel = self.point_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            del self.model.profiles[name]["points"][idx]
            self.model.save()
            self._refresh_point_list()

    def _clear_points(self):
        name = self.profile_var.get()
        if not name or name not in self.model.profiles:
            return
        if not self.model.profiles[name].get("points"):
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("确认清空")
        dialog.geometry("320x130")
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        dialog.transient(self.root)
        dialog.grab_set()
        self._center_dialog(dialog)

        ttk.Label(dialog, text="确定清空当前方案的所有点位吗？", font=("", 10)).pack(pady=(20, 16))
        btn_row = ttk.Frame(dialog)
        btn_row.pack()
        ttk.Button(btn_row, text="确认清空", command=lambda: self._do_clear_points(dialog), width=12).pack(side="left", padx=8)
        ttk.Button(btn_row, text="取消", command=dialog.destroy, width=12).pack(side="left", padx=8)
        dialog.wait_window()

    def _do_clear_points(self, dialog):
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            self.model.profiles[name]["points"] = []
            self.model.save()
            self._refresh_point_list()
        dialog.destroy()

    def _move_point(self, direction):
        sel = self.point_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        name = self.profile_var.get()
        pts = self.model.profiles[name]["points"]
        new_idx = idx + direction
        if 0 <= new_idx < len(pts):
            pts[idx], pts[new_idx] = pts[new_idx], pts[idx]
            self.model.save()
            self._refresh_point_list()
            self.point_listbox.selection_set(new_idx)
            self.point_listbox.see(new_idx)

    # ---------- 方案管理 ----------

    def _refresh_profile_list(self):
        names = list(self.model.profiles.keys())
        self.profile_cb["values"] = names
        if self.model.current_profile and self.model.current_profile in names:
            self.profile_var.set(self.model.current_profile)
        elif names:
            self.profile_var.set(names[0])
            self.model.current_profile = names[0]
        else:
            self.profile_var.set("")
            self.model.current_profile = None
        self._refresh_point_list()
        self._refresh_settings()

    def _save_current_settings(self):
        name = self.model.current_profile
        if name and name in self.model.profiles:
            self.model.profiles[name]["interval"] = self.interval_var.get()
            self.model.profiles[name]["loop_count"] = self.loop_var.get()
            self.model.save()

    def _on_profile_select(self, event=None):
        self._save_current_settings()
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            self.model.current_profile = name
            self._refresh_point_list()
            self._refresh_settings()

    def _refresh_settings(self):
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            interval = self.model.profiles[name].get("interval", 0.5)
            self.interval_var.set(interval)
            loop_count = self.model.profiles[name].get("loop_count", 0)
            self.loop_var.set(loop_count)

    def _on_interval_change(self, *args):
        if self._clamping:
            return
        try:
            val = float(self.interval_var.get())
        except:
            return
        if val > MAX_INTERVAL:
            self._clamping = True
            self.interval_var.set(MAX_INTERVAL)
            self._clamping = False
            self.root.bell()

    def _on_interval_focus_out(self, event=None):
        try:
            val = float(self.interval_var.get())
        except:
            return
        if val < 0.05:
            self._clamping = True
            self.interval_var.set(0.05)
            self._clamping = False
            self.root.bell()

    def _on_loop_change(self, *args):
        if self._clamping:
            return
        try:
            val = int(float(self.loop_var.get()))
        except:
            return
        if val > MAX_LOOP:
            self._clamping = True
            self.loop_var.set(MAX_LOOP)
            self._clamping = False
            self.root.bell()
        elif val < 0:
            self._clamping = True
            self.loop_var.set(0)
            self._clamping = False

    def _new_profile(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("新建方案")
        dialog.geometry("360x150")
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        dialog.transient(self.root)
        dialog.grab_set()
        self._center_dialog(dialog)

        ttk.Label(dialog, text="请输入方案名称：", font=("", 11)).pack(pady=(16, 8))
        entry = ttk.Entry(dialog, width=32, font=("", 11))
        entry.pack(padx=20)
        entry.focus()

        def confirm():
            name = entry.get().strip()
            if not name:
                messagebox.showwarning("提示", "名称不能为空", parent=dialog)
                return
            if name in self.model.profiles:
                messagebox.showwarning("提示", "该方案已存在", parent=dialog)
                return
            self.model.profiles[name] = {"points": [], "interval": 0.5, "loop_count": 0}
            self.model.save()
            self.model.current_profile = name
            self._refresh_profile_list()
            self.profile_var.set(name)
            dialog.destroy()

        entry.bind("<Return>", lambda e: confirm())
        btn_frame = ttk.Frame(dialog)
        btn_frame.pack(pady=14)
        ttk.Button(btn_frame, text="确认创建", command=confirm, width=14).pack()
        dialog.wait_window()

    def _del_profile(self):
        name = self.profile_var.get()
        if not name:
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("确认删除")
        dialog.geometry("340x130")
        dialog.resizable(False, False)
        dialog.attributes("-topmost", True)
        dialog.transient(self.root)
        dialog.grab_set()
        self._center_dialog(dialog)

        ttk.Label(dialog, text=f"确定删除方案「{name}」吗？", font=("", 10)).pack(pady=(20, 16))
        btn_row = ttk.Frame(dialog)
        btn_row.pack()
        ttk.Button(btn_row, text="确认删除", command=lambda: self._do_del_profile(dialog), width=12).pack(side="left", padx=8)
        ttk.Button(btn_row, text="取消", command=dialog.destroy, width=12).pack(side="left", padx=8)
        dialog.wait_window()

    def _do_del_profile(self, dialog):
        name = self.profile_var.get()
        if name and name in self.model.profiles:
            del self.model.profiles[name]
            self.model.save()
            if self.model.current_profile == name:
                self.model.current_profile = None
            self._refresh_profile_list()
        dialog.destroy()

    # ---------- 快捷键配置 ----------

    @staticmethod
    def _format_key(key):
        """格式化按键显示名，如 ctrl+shift+f2 → Ctrl+Shift+F2"""
        parts = key.split("+")
        formatted = []
        for p in parts:
            p = p.strip()
            if p.startswith("f") and len(p) > 1 and p[1:].isdigit():
                formatted.append(p.upper())
            elif len(p) > 1:
                formatted.append(p.capitalize())
            else:
                formatted.append(p.upper())
        return "+".join(formatted)

    def _change_hotkey(self, which):
        """弹出对话框让用户按下新快捷键"""
        dialog = tk.Toplevel(self.root)
        dialog.title("设置快捷键")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        frame = ttk.Frame(dialog, padding=20)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="请按下需要的快捷键...", font=("", 11)).pack(pady=(0, 12))

        current_var = tk.StringVar(value="等待按键...")
        current_label = ttk.Label(frame, textvariable=current_var, font=("", 14, "bold"),
                                  foreground="#0066cc")
        current_label.pack(pady=(0, 12))

        ttk.Label(frame, text="支持组合键，如 Ctrl+Shift+X",
                  foreground="#999", font=("", 9)).pack()

        pressed = set()
        displayed = ""
        result = {"keys": None}

        def on_key(e):
            nonlocal displayed
            if e.event_type == "down":
                name = e.name
                name_map = {
                    "left windows": "win", "right windows": "win",
                    "left ctrl": "ctrl", "right ctrl": "ctrl",
                    "left alt": "alt", "right alt": "alt",
                    "left shift": "shift", "right shift": "shift",
                }
                name = name_map.get(name, name)
                if name not in pressed:
                    pressed.add(name)
                    # 排序：修饰键在前，普通键在后
                    mod_order = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}
                    sorted_keys = sorted(pressed, key=lambda k: mod_order.get(k, 99))
                    displayed = "+".join(sorted_keys)
                    dialog.after(0, lambda d=displayed: current_var.set(d))

        hook_id = keyboard.hook(on_key)

        def confirm():
            if pressed:
                result["keys"] = displayed
            dialog.destroy()

        def cancel():
            dialog.destroy()

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(pady=(12, 0))
        ttk.Button(btn_frame, text="确定", command=confirm, width=10).pack(side="left", padx=(0, 8))
        ttk.Button(btn_frame, text="取消", command=cancel, width=10).pack(side="left")

        dialog.bind("<Return>", lambda e: confirm())
        dialog.bind("<Escape>", lambda e: cancel())

        def cleanup():
            try:
                keyboard.unhook(hook_id)
            except:
                pass

        dialog.protocol("WM_DELETE_WINDOW", lambda: (cleanup(), dialog.destroy()))

        self._center_dialog(dialog)
        dialog.wait_window()
        cleanup()

        if result["keys"] is None or result["keys"] == "":
            return

        # 保存并重注册
        settings = load_settings()
        settings[f"{which}_hotkey"] = result["keys"]
        save_settings(self.root.geometry(), self.mode_var.get(), self.profile_var.get(),
                      **{f"{which}_hotkey": result["keys"]})
        self._setup_hotkeys(settings)

    # ---------- 最小化/恢复热键管理 ----------

    def _on_unmap(self, event):
        if not self._hotkeys_active:
            return
        for attr in ("_f2_hid", "_f4_hid"):
            hid = getattr(self, attr, None)
            if hid is not None:
                try:
                    keyboard.remove_hotkey(hid)
                except:
                    pass
        self._hotkeys_active = False

    def _on_map(self, event):
        if self._hotkeys_active:
            return
        self._setup_hotkeys()
        self._hotkeys_active = True

    # ---------- 关闭 ----------

    def _on_close(self):
        geo = self.root.geometry()
        save_settings(geo, self.mode_var.get(), self.profile_var.get(),
                      f2_hotkey=self.f2_key, f4_hotkey=self.f4_key)
        self._save_current_settings()
        self.model.save()
        self._stop()
        try:
            keyboard.unhook_all()
        except:
            pass
        self.root.destroy()
        os._exit(0)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = AutoClickerApp()
    app.run()
