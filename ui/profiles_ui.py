"""Profile organization and validated JSON exchange."""
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from ui.appearance import bind_row_drag, ask_name, hint, show_dialog

from core.storage import SCHEMA, atomic_write, decode
from core.windows_input import show_key
from ui.preferences_ui import notify
from ui.point_editor import reorder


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
        self.profiles = app.profiles
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(0, 8))
        self.query = tk.StringVar()
        ttk.Label(row, text="搜索").pack(side="left")
        search = ttk.Entry(row, textvariable=self.query)
        search.pack(side="left", fill="x", expand=True, padx=6)
        hint(search, "输入方案名称或分组中的文字进行筛选")
        self.filter = ttk.Combobox(row, values=("全部", "已收藏", "最近使用"), width=10, state="readonly")
        self.filter.current(0)
        self.filter.pack(side="left")
        self.filter.bind("<<ComboboxSelected>>", self.refresh)
        self.query.trace_add("write", self.refresh)
        self.sort_column = None
        self.descending = False
        self.manual_btn = ttk.Button(row, text="手动顺序", command=self.manual, width=9)
        self.manual_btn.pack(side="left", padx=(6, 0))
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("分组", "名称", "热键", "点位数", "收藏"), show="headings")
        for name, width in zip(self.tree["columns"], (125, 180, 180, 84, 78)):
            self.tree.heading(name, text=name)
            if name in ("分组", "名称", "收藏"):
                self.tree.heading(name, command=lambda key=name: self.sort_by(key))
            self.tree.column(name, width=width, anchor="center")
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        bind_row_drag(self.tree, self.begin, self.drop)
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        self.guide = ttk.Label(body, style="Muted.TLabel")
        self.guide.pack(anchor="w", pady=8)

        def section(label):
            row = ttk.Frame(body)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=5, style="Muted.TLabel").pack(side="left")
            return row

        def button(row, label, command):
            control = ttk.Button(row, text=label, command=command, width=10)
            control.pack(side="left", expand=True, fill="x", padx=3)
            return control

        edit = section("方案")
        grid = ttk.Frame(edit)
        grid.pack(fill="x", expand=True)
        grid.columnconfigure((0, 1, 2), weight=1, uniform="action")
        def action(label, command, column, row):
            control = ttk.Button(grid, text=label, command=command)
            control.grid(row=row, column=column, padx=3, pady=3, sticky="ew")
            return control
        self.rename_btn = action("重命名", self.rename, 0, 0)
        self.group_btn = action("设置分组", self.group, 1, 0)
        self.favorite_btn = action("收藏", self.favorite, 2, 0)
        self.key_btn = action("修改热键", self.change_key, 0, 1)
        self.clear_btn = action("清除热键", lambda: self.change_key(clear=True), 1, 1)
        self.delete_btn = action("删除", self.delete, 2, 1)
        ttk.Separator(body).pack(fill="x", pady=5)
        files = section("文件")
        button(files, "导入方案", self.load)
        self.export_btn = button(files, "导出方案", self.export)
        self.bind("<Escape>", lambda _: self.destroy())
        self.refresh()
        if app.current in self.profiles:
            self.tree.selection_set(app.current)
            self.tree.see(app.current)
        self.selection_changed()
        show_dialog(self, parent, search)

    def selection_changed(self, event=None):
        names = self.tree.selection()
        single = len(names) == 1
        key = self.profiles[names[0]].get("hotkey", "") if single else ""
        self.key_btn.configure(state="normal" if single else "disabled")
        self.clear_btn.configure(state="normal" if key else "disabled")
        self.rename_btn.configure(state="normal" if single else "disabled")
        self.delete_btn.configure(state="normal" if single else "disabled")
        self.favorite_btn.configure(state="normal" if names else "disabled")
        for button in (self.group_btn, self.export_btn):
            button.configure(state="normal" if names else "disabled")
        all_favorites = names and all(self.profiles[n].get("favorite") for n in names)
        self.favorite_btn.configure(text="取消收藏" if all_favorites else "收藏")

    def change_key(self, clear=False):
        selected = self.tree.selection()
        if len(selected) != 1:
            return
        name = selected[0]
        keys = {**self.app.keys, **self.app._scheme_keys(self.profiles)}
        value = "" if clear else self.app._record("switch:" + name, self, keys)
        if value is not None:
            self.persist({**self.profiles, name: dict(self.profiles[name], hotkey=value)})

    def persist(self, values, *, rename=None):
        app = self.app
        old = self.profiles
        changed = app._scheme_keys(values) != app._scheme_keys(old)
        try:
            if changed:
                app._register_candidate({**app.keys, **app._scheme_keys(values)})
            try:
                app.profile_store.save(values)
            finally:
                if changed:
                    app._bind()
        except (OSError, ValueError) as exc:
            messagebox.showerror("方案未更改", str(exc), parent=self)
            return False
        if rename:
            source, dest = rename
            if app.current == source:
                app.current = dest
            for cache in (app.undo, app.targets):
                if source in cache:
                    cache[dest] = cache.pop(source)
        for name, data in old.items():
            if name not in values or any(values[name].get(k) != data.get(k) for k in ("points", "origin")):
                app.targets.pop(name, None)
                app.undo.pop(name, None)
        self.profiles = app.profiles = values
        if app.current not in values:
            app.current = next(iter(values), "")
        self.refresh()
        app._refresh()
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

        values = {name if k == old else k: v for k, v in self.profiles.items()}
        if not self.persist(values, rename=(old, name)):
            return
        if self.tree.exists(name):
            self.tree.selection_set(name)
            self.tree.see(name)

    def delete(self):
        name, = self.tree.selection()
        if not messagebox.askyesno("删除方案", f"确定删除方案「{name}」及其全部点位吗？",
                                   parent=self, default="no"):
            return
        self.persist({k: v for k, v in self.profiles.items() if k != name})

    def sort_by(self, column):
        self.descending = self.sort_column == column and not self.descending
        self.sort_column = column
        self.refresh()

    def manual(self):
        self.sort_column = None
        self.filter.current(0)
        self.query.set("")

    def can_drag(self):
        return self.sort_column is None and not self.query.get() and self.filter.current() == 0

    def refresh(self, *_):
        manual = self.can_drag()
        self.manual_btn.configure(state="disabled" if manual else "normal")
        self.guide.configure(text="可拖动排序，Ctrl / Shift 多选。点击分组、名称或收藏可排序。" if manual
                             else "Ctrl / Shift 多选。点击「手动顺序」清除筛选和排序后可拖动。")
        for column in ("分组", "名称", "收藏"):
            arrow = (" ▼" if self.descending else " ▲") if column == self.sort_column else ""
            self.tree.heading(column, text=column+arrow)
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        rows = list(self.profiles.items())
        if self.filter.current() == 2:
            rows.sort(key=lambda item: item[1].get("used", 0), reverse=True)
        if self.sort_column:
            keys = {"分组": lambda row: row[1].get("group", "").casefold(),
                    "名称": lambda row: row[0].casefold(),
                    "收藏": lambda row: bool(row[1].get("favorite"))}
            rows.sort(key=keys[self.sort_column], reverse=self.descending)
        for name, data in rows:
            group = data.get("group", "")
            fav = data.get("favorite")
            if self.filter.current() == 1 and not fav or self.filter.current() == 2 and not data.get("used"):
                continue
            if self.query.get().casefold() in (name + " " + group).casefold():
                self.tree.insert("", "end", iid=name, values=(group, name, show_key(data.get("hotkey", "")) or "未设置",
                                                                     len(data["points"]), "★" if fav else ""))
        self.tree.selection_set([n for n in selected if self.tree.exists(n)])
        self.selection_changed()

    def begin(self, item):
        if self.can_drag():
            selected = self.tree.selection()
            return selected if item in selected else (item,)

    def drop(self, selected, before):
        if not self.can_drag() or not all(name in self.profiles for name in selected):
            return
        original = list(self.profiles)
        indices = [i for i, name in enumerate(original) if name in selected]
        names, _ = reorder(original, indices, before)
        if names != original and not self.persist({n: self.profiles[n] for n in names}):
            return
        self.tree.selection_set(selected)
        self.tree.see(selected[0])

    def group(self):
        if self.tree.selection():
            group = ask_name("设置分组", "输入分组名称，留空可取消分组", parent=self)
            if group is not None:
                self.update_selected(group=group.strip())

    def update_selected(self, **changes):
        values = self.profiles.copy()
        for name in self.tree.selection():
            values[name] = dict(values[name], **changes)
        self.persist(values)

    def favorite(self):
        self.update_selected(favorite=not all(self.profiles[n].get("favorite") for n in self.tree.selection()))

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
            try:
                incoming = decode("profiles", doc)
            except ValueError as exc:
                if "热键" in str(exc):
                    notify(self.app.settings, "异常提示音")
                raise

            def choose(name):
                return messagebox.askyesnocancel("同名方案", f"「{name}」已存在。\n是：覆盖\n否：保留两者，清除新副本热键\n取消：跳过此方案",
                                                 default="cancel", parent=self)
            merged = merge_profiles(self.profiles, incoming, choose)
            if merged != self.profiles and self.persist(merged):
                messagebox.showinfo("导入方案", "方案已导入并生效。", parent=self)
        except (ValueError, OSError, RecursionError) as exc:
            messagebox.showerror("导入失败", str(exc).replace("方案热键", "热键"), parent=self)
