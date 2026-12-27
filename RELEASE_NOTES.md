# AutoClicker v1.2.2

发布日期为 2026 年 12 月 28 日（北京时间）。[下载 Windows x64 便携版](https://github.com/201Ai/AutoClicker/releases/download/v1.2.2/AutoClicker-v1.2.2-windows-x64.zip) · [SHA-256 校验文件](https://github.com/201Ai/AutoClicker/releases/download/v1.2.2/SHA256SUMS.txt)

## 汇总版本范围

上次公开发布为 v1.1.0（提交 a54dbc7）。本次发布 v1.2.2，涵盖以下三个本地版本的改动。[查看源码差异](https://github.com/201Ai/AutoClicker/compare/v1.1.0...v1.2.2)

| 本地版本 | 纳入本次发布的改动 |
| --- | --- |
| v1.2.0 | 多方案重命名与复制、方案热键、独立点位动作与间隔、批量编辑与排序、显示点位与定位、窗口绑定、倒计时与停止条件、运行统计 |
| v1.2.1 | 移除暂停和反转，意外打断后直接停止。移除重复的预览入口，长按时长仅在适用动作下可编辑，加入手动备份和备份管理 |
| v1.2.2 | 启动和定时全量备份、全量恢复、备份轮换与清理。标记样式加入配置，方案热键移至方案名称旁 |

v1.2.0 和 v1.2.1 为本地迭代，未形成独立的 Git 提交或 tag。v1.2.2 包含两版延续的功能，并用直接停止和全量备份替代了中间版本的暂停和局部备份流程。此次集中发布一套可验证的源码和安装包。

## 安装和使用

1. 完整解压 ZIP 到可写目录，保留 EXE 旁的 `_internal` 文件夹，双击 `AutoClicker.exe`。便携版无需安装 Python。
2. 从旧版升级时，先退出旧程序并保留原始配置，将 `profiles.json` 与 `settings.json` 复制到新版 EXE 旁。
3. 默认使用 **F2** 采集点位、**F4** 启停、**Ctrl + Alt + Esc** 紧急停止。首次使用可把循环次数设为 1，在空白文档中试跑一轮。方案热键只切换方案。
4. 程序每次启动备份一次，此后距上次成功备份满 30 分钟再备份。手动保存后重新计时。恢复前可用「保存备份」保存当前配置。

## 兼容性变更

- 配置写入采用格式 3，可读取 v1.0、v1.1.0 配置。降级时请使用对应旧版配置。
- 可恢复的备份包含全部方案与设置。新版成功保存并校验后，会清理旧版的局部备份。自动备份保留最近 5 份，并按 7 天期限清理，同时保护最新有效备份。手动备份可在列表中主动删除。
- v1.2.0 本地版的 F6 暂停与继续、点位反转已移除。移鼠（固定模式）、失焦或最小化会停止任务。重新启动从头执行。

## 构建与验证

构建环境为 Windows 11 x64、CPython 3.12.14、Tcl/Tk 8.6.12、PyInstaller 6.22.3。依赖版本见源码中的 `requirements.txt` 和 `requirements-dev.txt`。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m PyInstaller --windowed --onedir --name AutoClicker auto_clicker.py
Copy-Item .\docs\使用说明.txt .\dist\AutoClicker\
```

发布 ZIP 采用目录型构建，另附 README、CHANGELOG、发布说明、第三方许可和离线文档。使用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 计算 ZIP 的摘要，与校验文件比对。

## 已知限制

- 发布包为 Windows x64 构建。验证在 Windows 11 x64 上完成。
- 重启后需要重新选择要绑定的窗口。显示器布局或缩放发生变化后，运行前请重新核对点位。
