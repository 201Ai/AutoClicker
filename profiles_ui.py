"""Profile organization and validated JSON exchange."""
from copy import deepcopy
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from appearance import ask_name, hint, show_dialog

from storage import SCHEMA, atomic_write, decode
from windows_input import check_keys


def merge_profiles(existing, incoming, choose):
    merged = existing.copy()
    for name, profile in incoming.items():
        if name in merged:
            answer = choose(name)
            if answer is None:
                continue
            if not answer:
                index = 2
                while f"{name} ({index})" in merged or f"{name} ({index})" in incoming:
                    index += 1
                name = f"{name} ({index})"
                profile = dict(profile, hotkey="")
        merged[name] = profile
    return merged


class Manager(tk.Toplevel):
    def __init__(self, app, parent):
        super().__init__(parent)
        self.withdraw()
        self.app = app
        self.title("方案管理")
        self.transient(parent)
        self.profiles = deepcopy(app.profiles)
        self.result = None
        self.drag = None
        self.pending_imports = set()
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(0, 8))
        self.query = tk.StringVar()
        ttk.Label(row, text="名称或分组").pack(side="left")
        search = ttk.Entry(row, textvariable=self.query)
        search.pack(side="left", fill="x", expand=True, padx=6)
        hint(search, "输入方案名称或分组中的文字进行筛选")
        self.filter = ttk.Combobox(row, values=("全部", "已收藏", "最近使用"), width=10, state="readonly")
        hint(self.filter, "查看全部、已收藏或最近使用的方案")
        self.filter.current(0)
        self.filter.pack(side="left")
        self.filter.bind("<<ComboboxSelected>>", self.refresh)
        self.query.trace_add("write", self.refresh)
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("方案名称", "分组", "点位数", "收藏"), show="headings")
        for name, width in zip(self.tree["columns"], (230, 142, 84, 72)):
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor="center")
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Button-1>", self.begin)
        self.tree.bind("<ButtonRelease-1>", self.drop)
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        ttk.Label(body, text="全部视图可拖动排序，Ctrl / Shift 多选。收藏、重命名和删除立即保存。",
                  style="Muted.TLabel").pack(anchor="w", pady=8)

        def section(label):
            row = ttk.Frame(body)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=7, style="Muted.TLabel").pack(side="left")
            return row

        def button(row, label, command):
            control = ttk.Button(row, text=label, command=command, width=12)
            control.pack(side="left", expand=True, fill="x", padx=3)
            return control

        edit = section("方案")
        self.rename_btn = button(edit, "重命名", self.rename)
        self.group_btn = button(edit, "设置分组", self.group)
        self.favorite_btn = button(edit, "收藏", self.favorite)
        self.delete_btn = button(edit, "删除方案", self.delete)
        files = section("文件")
        button(files, "导入方案", self.load)
        self.export_btn = button(files, "导出所选", self.export)
        ttk.Separator(body).pack(fill="x", pady=8)
        row = ttk.Frame(body)
        row.pack(fill="x")
        ttk.Label(row, text="排序、分组和导入方案后请点击保存。", style="Muted.TLabel").pack(side="left")
        ttk.Button(row, text="保存", command=self.accept, default="active").pack(side="right")
        self.refresh()
        if app.current in self.profiles:
            self.tree.selection_set(app.current)
            self.tree.see(app.current)
        self.selection_changed()
        show_dialog(self, parent, search)

    def selection_changed(self, event=None):
        names = self.tree.selection()
        saved = names and self.pending_imports.isdisjoint(names)
        self.rename_btn.configure(state="normal" if saved and len(names) == 1 else "disabled")
        self.delete_btn.configure(state="normal" if saved and len(names) == 1 else "disabled")
        self.favorite_btn.configure(state="normal" if saved else "disabled")
        for button in (self.group_btn, self.export_btn):
            button.configure(state="normal" if names else "disabled")
        all_favorites = names and all(self.profiles[n].get("favorite") for n in names)
        self.favorite_btn.configure(text="取消收藏" if all_favorites else "收藏")

    def persist(self, values):
        try:
            self.app.profile_store.save(values)
        except (OSError, ValueError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return False
        self.app.profiles = values
        return True

    def rename(self):
        old, = self.tree.selection()
        name = ask_name("重命名方案", "请输入新的方案名称", parent=self, initialvalue=old)
        if name is None or name.strip() == old:
            return
        name = name.strip()
        if not name or name in self.profiles:
            messagebox.showwarning("无法重命名", "方案名称不能为空或与已有方案重名", parent=self)
            return

        def renamed(data):
            return {name if key == old else key: value for key, value in data.items()}

        if old in self.app.profiles:
            if not self.persist(renamed(self.app.profiles)):
                return
            if self.app.current == old:
                self.app.current = name
            for cache in (self.app.undo, self.app.targets):
                if old in cache:
                    cache[name] = cache.pop(old)
        self.profiles = renamed(self.profiles)
        self.refresh()
        if self.tree.exists(name):
            self.tree.selection_set(name)
            self.tree.see(name)

    def delete(self):
        name, = self.tree.selection()
        if not messagebox.askyesno("删除方案", f"确定删除方案「{name}」及其全部点位吗？",
                                   parent=self, default="no"):
            return
        if name in self.app.profiles:
            values = self.app.profiles.copy()
            del values[name]
            if not self.persist(values):
                return
            self.app.targets.pop(name, None)
            self.app.undo.pop(name, None)
            if self.app.current == name:
                self.app.current = next(iter(values), "")
        del self.profiles[name]
        self.refresh()

    def refresh(self, *_):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        rows = list(self.profiles.items())
        if self.filter.current() == 2:
            rows.sort(key=lambda item: item[1].get("used", 0), reverse=True)
        for name, data in rows:
            group = data.get("group", "")
            fav = data.get("favorite")
            if self.filter.current() == 1 and not fav or self.filter.current() == 2 and not data.get("used"):
                continue
            if self.query.get().casefold() in (name + " " + group).casefold():
                self.tree.insert("", "end", iid=name, values=(name, group, len(data["points"]), "★" if fav else ""))
        self.tree.selection_set([n for n in selected if self.tree.exists(n)])
        self.selection_changed()

    def begin(self, event):
        self.drag = self.tree.identify_row(event.y)

    def drop(self, event):
        end = self.tree.identify_row(event.y)
        if self.query.get() or self.filter.current() or not self.drag or not end or end == self.drag:
            return
        names = list(self.profiles)
        index = names.index(end)
        names.remove(self.drag)
        names.insert(index, self.drag)
        self.profiles = {n: self.profiles[n] for n in names}
        self.refresh()

    def group(self):
        if self.tree.selection():
            group = ask_name("设置分组", "输入分组名称，留空可取消分组", parent=self)
            if group is not None:
                for name in self.tree.selection():
                    self.profiles[name]["group"] = group.strip()
                self.refresh()

    def favorite(self):
        names = self.tree.selection()
        favorite = not all(self.profiles[name].get("favorite") for name in names)
        values = self.app.profiles.copy()
        for name in names:
            if name in values:
                values[name] = dict(values[name], favorite=favorite)
        if not self.persist(values):
            return
        for name in names:
            self.profiles[name]["favorite"] = favorite
        self.refresh()

    def export(self):
        names = self.tree.selection()
        if not names:
            messagebox.showinfo("导出", "请先选择要导出的方案", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            dest = Path(path).resolve()
            if dest in [store.path.resolve() for store in self.app.stores.values()] or dest.is_relative_to(self.app.backups.directory.resolve()):
                raise ValueError("请在当前配置和备份目录以外选择文件")
            doc = dict(version=SCHEMA, profiles={n: self.profiles[n] for n in names})
            atomic_write(dest, json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2).encode())
            messagebox.showinfo("导出", "文件已保存", parent=self)
        except (OSError, ValueError) as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)

    def load(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(doc, dict) or "version" not in doc:
                raise ValueError("请选择有效的方案文件")
            if "settings" in doc:
                raise ValueError("请在「备份管理」中导入完整备份")
            if not isinstance(doc.get("profiles"), dict):
                raise ValueError("文件中缺少方案")
            incoming = decode("profiles", doc)

            def choose(name):
                return messagebox.askyesnocancel("同名方案", f"「{name}」已存在。\n是：覆盖\n否：保留两者，清除新副本热键\n取消：跳过此方案",
                                                 default="cancel", parent=self)
            merged = merge_profiles(self.profiles, incoming, choose)
            check_keys({**self.app.keys, **self.app._scheme_keys(merged)})
            self.pending_imports.update(n for n, data in merged.items() if data is not self.profiles.get(n))
            self.profiles = merged
            self.refresh()
            messagebox.showinfo("导入方案", "请核对列表并点击「保存」。导入生效后可收藏、重命名或删除。", parent=self)
        except (ValueError, OSError, RecursionError) as exc:
            messagebox.showerror("导入失败", str(exc), parent=self)

    def accept(self):
        self.result = self.profiles
        self.destroy()
