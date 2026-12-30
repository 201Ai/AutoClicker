"""Local backup selection and confirmed cleanup."""
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from ui.appearance import Dialog

from core.storage import AUTO_BACKUP_COUNT, AUTO_BACKUP_DAYS


class BackupDialog(Dialog):
    def __init__(self, parent, manager, validate_import):
        self.validate_import = validate_import
        self.manager = manager
        super().__init__(parent, "备份管理")

    def body(self, master):
        self.attributes("-topmost", True)
        body = ttk.Frame(master, padding=12)
        body.pack(fill="both", expand=True)
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, show="headings", selectmode="browse", height=9,
                                 columns=("时间", "类型", "大小", "保留"))
        for label, width in zip(self.tree["columns"], (230, 90, 110, 125)):
            self.tree.heading(label, text=label)
            self.tree.column(label, width=width, anchor="center")
        self.tree.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        bar.pack(side="right", fill="y")
        self.tree.config(yscrollcommand=bar.set)
        ttk.Label(body, text=f"自动备份合计最多 {AUTO_BACKUP_COUNT} 份，超过 {AUTO_BACKUP_DAYS} 天自动清理。"
                  "手动备份需自行删除。").pack(anchor="w", pady=(10, 0))
        self.feedback = ttk.Label(body, wraplength=540, foreground="#225c96")
        self.feedback.pack(anchor="w", pady=(4, 0))
        return self.tree

    def buttonbox(self):
        files = ttk.Frame(self, padding=(15, 0, 15, 10))
        files.pack(fill="x")
        ttk.Button(files, text="导入备份", command=self.import_backup).pack(side="left")
        self.export_btn = ttk.Button(files, text="导出备份", command=self.export_backup)
        self.export_btn.pack(side="left", padx=6)
        ttk.Label(files, text="导入仅添加备份，恢复后才会替换当前配置。", style="Muted.TLabel").pack(side="left")
        row = ttk.Frame(self, padding=(15, 0, 15, 15))
        row.pack(fill="x")
        self.delete_btn = ttk.Button(row, text="删除所选备份", command=self.delete_selected)
        self.delete_btn.pack(side="left")
        self.clean_btn = ttk.Button(row, text="清理旧备份", command=self.cleanup)
        self.clean_btn.pack(side="left", padx=6)
        ttk.Button(row, text="关闭", command=self.cancel).pack(side="right")
        self.restore_btn = ttk.Button(row, text="恢复所选备份", command=self.ok)
        self.restore_btn.pack(side="right", padx=6)
        self.bind("<Escape>", self.cancel)
        self.tree.bind("<<TreeviewSelect>>", self._selection)
        self.refresh()

    def refresh(self, note=""):
        self.tree.delete(*self.tree.get_children())
        self.files = {}
        self.stale = []
        try:
            files, self.stale = self.manager.scan()
            for path in files:
                manual = path.name.startswith("manual-")
                stat = path.stat()
                stamp = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                badge = "手动保留" if manual else ("待清理" if path in self.stale else "有效期内")
                iid = self.tree.insert("", "end", values=(
                    stamp, "手动" if manual else "自动", f"{stat.st_size/1024:.1f} KB", badge))
                self.files[iid] = path
        except OSError as exc:
            note = f"读取列表失败，{exc}"
        self.feedback.config(text=note or ("请选择要管理的备份" if self.files else "暂无备份，请先在主界面点击“保存备份”"))
        self.clean_btn.config(state="normal" if self.stale else "disabled")
        self._selection()

    def _selection(self, event=None):
        state = "normal" if self.tree.selection() else "disabled"
        self.export_btn.config(state=state)
        self.delete_btn.config(state=state)
        self.restore_btn.config(state=state)

    def import_backup(self):
        source = filedialog.askopenfilename(parent=self, title="导入备份", filetypes=[("JSON", "*.json")])
        if not source:
            return
        try:
            path = self.manager.import_backup(Path(source), self.validate_import)
        except (OSError, ValueError, RecursionError) as exc:
            self.feedback.config(text=f"导入失败，{exc}")
            return
        self.refresh("已加入手动备份，当前配置未更改")
        for item, file in self.files.items():
            if file == path:
                self.tree.selection_set(item)
                self.tree.see(item)
                self._selection()
                break

    def export_backup(self):
        selected = self.tree.selection()
        if not selected:
            return
        path = self.files[selected[0]]
        try:
            stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
            dest = filedialog.asksaveasfilename(
                parent=self, title="导出备份", initialfile=f"AutoClicker-备份-{stamp}.json",
                defaultextension=".json", filetypes=[("JSON", "*.json")])
            if dest:
                self.manager.export_backup(path, Path(dest))
                self.feedback.config(text="已导出所选备份")
        except (OSError, ValueError, RecursionError) as exc:
            self.feedback.config(text=f"导出失败，{exc}")

    def _confirm(self, title, question):
        return messagebox.askyesno(title, question, parent=self, default="no")

    def _delete(self, paths):
        try:
            for path in paths:
                self.manager.delete(path)
            self.refresh(f"已删除 {len(paths)} 份备份")
        except (OSError, ValueError) as exc:
            self.refresh(f"删除失败，{exc}")

    def delete_selected(self):
        selected = self.tree.selection()
        if selected:
            item = selected[0]
            stamp, kind, *_ = self.tree.item(item, "values")
            if self._confirm("确认删除", f"删除 {stamp} 的{kind}备份？\n删除后无法撤销。"):
                self._delete([self.files[item]])

    def cleanup(self):
        if self.stale and self._confirm("确认清理", f"确定删除 {len(self.stale)} 份过期、超出保留数量或不完整的备份吗？\n删除后无法撤销。"):
            try:
                _, stale = self.manager.scan()
            except OSError as exc:
                self.refresh(f"读取列表失败，{exc}")
                return
            self._delete([path for path in self.stale if path in stale])

    def validate(self):
        selected = self.tree.selection()
        if not selected:
            return False
        item = selected[0]
        stamp, *_ = self.tree.item(item, "values")
        if not self._confirm("确认恢复", f"使用 {stamp} 的备份替换当前配置？\n建议先使用主界面的「保存备份」。"):
            return False
        self.result = self.files[item]
        return True
