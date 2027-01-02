# AutoClicker v2.0.7 · 固定点位安全模式与自动备份

Windows x64 · [便携版 ZIP](https://github.com/201Ai/AutoClicker/releases/download/v2.0.7/AutoClicker-v2.0.7-windows-x64.zip) · [SHA256SUMS.txt](https://github.com/201Ai/AutoClicker/releases/download/v2.0.7/SHA256SUMS.txt)

本版汇总 v2.0.2 至 v2.0.7，基于 v2.0.1（7f90fc6）。中间版本的实际改动见 [CHANGELOG](https://github.com/201Ai/AutoClicker/blob/v2.0.7/CHANGELOG.md) 和 [版本索引](https://github.com/201Ai/AutoClicker/blob/v2.0.7/VERSION_INDEX.md)。

- v2.0.2 改进组合热键、保护等待、失焦与遮挡检查，以及异常停止原因。
- v2.0.3 至 v2.0.5 重整设置和主窗布局，加入迷你窗紧急停止、页内高级设置提醒及中英双语许可。任务列表在 v2.0.4 退役，源码留档。
- v2.0.6 至 v2.0.7 新用户默认启用固定点位偏移保护与安全模式，阈值为 30 像素。核对列表坐标后启动，发送前校验目标窗口和坐标。旧配置沿用已保存的值，安全模式可在「设置 → 高级 → 固定点位」启用。
- 修正靠近工作区边界时切换高级和简洁视图导致点位表尺寸变化的问题。
- 启动及其后每小时自动备份。验证新自动备份后，清理超过 7 天且排在最近 5 份之外的自动备份。手动备份由用户管理。

升级前在旧版保存并导出全量备份，退出旧版。完整解压 ZIP 并保留 EXE 旁的 `_internal`。可在「备份管理」导入旧备份并确认恢复。配置格式仍为 3。默认读取便携目录，可使用 `--user-data` 改用独立用户目录。

Windows x64 回归使用临时配置和模拟输入，覆盖工作区边界下的视图切换。便携包验证包括隔离启动、首次默认值、启动备份和正常退出。特殊应用可能忽略定向点击。混合 DPI 跨屏、真实锁屏、休眠和远程会话断开仍待实机复核。

---

# AutoClicker v2.0.1 · 运行保护与任务列表

Windows x64 · [便携版 ZIP](https://github.com/201Ai/AutoClicker/releases/download/v2.0.1/AutoClicker-v2.0.1-windows-x64.zip) · [SHA256SUMS.txt](https://github.com/201Ai/AutoClicker/releases/download/v2.0.1/SHA256SUMS.txt)

本版汇总 v1.3.14 至 v2.0.1。中间版本使用同一工作树迭代，逐版改动见 [CHANGELOG](https://github.com/201Ai/AutoClicker/blob/v2.0.1/CHANGELOG.md) 和 [版本索引](https://github.com/201Ai/AutoClicker/blob/v2.0.1/VERSION_INDEX.md)。

- v1.3.14～v1.3.16 调整迷你窗热键注册、各模式设置权限及禁用项提示。
- v2.0.0 将核心与界面分层，新增会话任务列表、可选 Windows 原生点击、独立用户数据目录和手动更新检查。
- v2.0.1 增加运行保护设置、有限等待及发送前复检，可配置列表暂停键。关闭运行中的列表前需确认。收到锁屏、挂起或会话断开通知时停止，恢复后手动启动。
- 固定点位间隔偏移保护默认 20 像素，绑定跟随越界容差默认 16 像素、500 毫秒。应用最小化仍会停止。

升级前退出旧版并保存全量备份。完整解压 ZIP，保留 EXE 旁的 `_internal`，双击 `AutoClicker.exe`。可在「备份管理」导入并确认恢复。格式仍为 3，旧配置需转换时会先校验全量备份。默认读取便携目录，`--user-data` 使用独立用户目录。

Windows x64 回归 143 项通过，使用临时配置和模拟输入。特殊应用可能忽略定向点击。真实锁屏、休眠、远程会话断开及所有混合 DPI 组合仍待实机验证。

---

# AutoClicker v1.3.13

发布日期为 2026 年 12 月 29 日。本次汇总 v1.3.4 至 v1.3.13，历史阶段版通过版本索引和标签追溯。部分阶段版仅留有运行备份，采用归档标签记录校验和，集中发布通过回归验证的最新版。

- 整理快捷键、方案管理、方案排序、迷你窗和常驻托盘。
- 更新提示音、透明度和备份交互，改进重新采集和点位参数编辑。
- 稳定高级与简洁模式切换时的点位表尺寸。
- 配置沿用现有格式。最小化默认保留任务栏图标。当前包附非商业许可协议 1.1，既有版本的授权按原条款处理。

将 ZIP 完整解压后运行 AutoClicker.exe，保留同目录的 _internal。默认 F2 采集、F4 开始或停止，Ctrl+Alt+Esc 紧急停止。升级前可通过应用保存备份。

构建环境为 Windows x64，使用 Python、Tkinter 和 PyInstaller。安装 requirements-dev.txt 后执行以下命令。

    python -m PyInstaller --windowed --onedir --name AutoClicker --icon AutoClicker.ico --add-data "AutoClicker.ico;." --add-data "LICENSE;." --hidden-import pystray._win32 auto_clicker.py

已知限制包括特殊应用可能忽略定向点击，以及部分混合 DPI 和跨显示器组合尚未覆盖。逐版记录见版本索引与 CHANGELOG。

---

# AutoClicker v1.3.3 · 界面升级与备份管理

2026-12-29 · Windows x64 · [下载便携版](https://github.com/201Ai/AutoClicker/releases/download/v1.3.3/AutoClicker-v1.3.3-windows-x64.zip) · [SHA-256](https://github.com/201Ai/AutoClicker/releases/download/v1.3.3/SHA256SUMS.txt)

## 本次汇总发布的版本范围

基线为 v1.2.6（5f0afc3）。v1.3.0 至 v1.3.3 在同一工作区连续开发，前三个阶段没有独立的 Git 提交或标签，无法从版本库逐版复现构建。因此仅为最终验证的 v1.3.3 创建标签和发布包。

- v1.3.0 增加主题、简洁视图、迷你窗、托盘、按住运行、提示音及方案分组、搜索和收藏。
- v1.3.1 精简简洁视图，调整窗口居中，修复分数缩放下部分定向点击被误拦截的问题。
- v1.3.2 为绑定窗口的跟随鼠标模式增加可选的兼容点击，默认关闭。
- v1.3.3 从迷你窗当前位置展开，统一滑动条和悬停提示，调整方案管理与备份导入导出。

## 升级与操作变化

先在旧版保存备份并退出。完整解压到新的可写目录，保留 _internal，双击 AutoClicker.exe。可在「备份管理」导入旧版完整备份，选中后确认恢复会替换所有方案与设置。导入本身不覆盖配置。

移除一键导出全部方案，改用 Ctrl 或 Shift 多选后「导出所选」。重命名和删除移入方案管理。要迁移当前完整配置，先「保存备份」，再到「备份管理」导出对应记录。

F2 采集点位，F4 启停，Ctrl + Alt + Esc 紧急停止。最小化会停止并进入托盘，还原后需手动启动。按住运行只支持单键。

## 构建与验证

Windows 11 x64 Insider Preview、CPython 3.12.14、PyInstaller 6.22.3。在仓库根目录使用独立 Python 环境运行以下命令。79 项测试通过。

```powershell
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -s tests -v
python -m PyInstaller --windowed --onedir --name AutoClicker --icon AutoClicker.ico --add-data "AutoClicker.ico;." --hidden-import pystray._win32 auto_clicker.py
```

## 已知限制

部分应用会忽略定向点击。仅在需要时尝试兼容点击，系统输入仍可能受权限和目标应用限制。文件选择框的自动化测试使用模拟路径，未覆盖所有显示器和缩放组合。

---

# AutoClicker v1.2.6

发布日期为 2026 年 12 月 28 日。[Windows x64 便携版](https://github.com/201Ai/AutoClicker/releases/download/v1.2.6/AutoClicker-v1.2.6-windows-x64.zip) · [SHA-256](https://github.com/201Ai/AutoClicker/releases/download/v1.2.6/SHA256SUMS.txt)

## 汇总版本范围

发布基线为 v1.2.2（`7d37a1611a6e8463a0a9e8e9b9f4366da79f88c7`）。本次发布包含 v1.2.3 至 v1.2.6 的累计改动。[源码差异](https://github.com/201Ai/AutoClicker/compare/v1.2.2...v1.2.6)

| 版本 | 纳入本次发布的改动 |
| --- | --- |
| v1.2.3 | 点位独立保存具体参数，移除复制和粘贴。点位参数、启动倒计时、停止条件移至主界面。固定模式加入 4 像素移鼠阈值。 |
| v1.2.4 | 独立保存各点位点击次数，主界面单列方案循环次数。标题栏加入可记忆状态的置顶图钉，统一界面术语。 |
| v1.2.5 | 标记透明度、半径、颜色、箭头和坐标可配置。今日停止时间加入格式提示。跟随模式锁定方案循环次数为 0、点位点击次数为 1。 |
| v1.2.6 | 移除定位、执行选中点位和测试一轮。明确间隔在点击后生效。绑定跟随增加内容区域校验和越界保护。 |

v1.2.3 至 v1.2.5 保留了本地构建，但没有各自的 Git 提交或标签可关联。为使下载包能追溯到对应源码，统一发布 v1.2.6。

## 使用与兼容性变更

1. 完整解压到可写目录，保留 EXE 旁的 `_internal`，然后双击 `AutoClicker.exe`。升级前可备份旧目录中的 `profiles.json` 和 `settings.json`，退出旧版后将这两个文件复制到新版 EXE 旁。
2. 默认 F2 采集，F4 启停，Ctrl + Alt + Esc 紧急停止。「显示点位」可核对点位，方案循环次数设为 1 可运行一轮。
3. 点位参数独立保存。旧方案中的继承值会按读取时的方案参数补齐。此前的复制、粘贴、定位及两种测试入口已移除。

## 已知限制

绑定窗口的跟随模式使用定向窗口消息。部分应用或控件可能忽略消息，测试中有一个 Tk 控件没有响应。原生 Windows 测试控件已验证左右键。鼠标轻微越界时立即禁止点击，默认容差为 6 像素和 250 毫秒。失焦直接停止。

## 构建

环境为 Windows x64、CPython 3.12.14、PyInstaller 6.22.3。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m PyInstaller --windowed --onedir --name AutoClicker auto_clicker.py
Copy-Item .\docs\使用说明.txt .\dist\AutoClicker\
```

使用 `Get-FileHash -Algorithm SHA256` 校验 ZIP，结果应与 `SHA256SUMS.txt` 一致。
