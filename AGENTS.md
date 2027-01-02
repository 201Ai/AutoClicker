# AutoClicker 开发约定

先读 [HANDOFF.md](HANDOFF.md)，检查 Git 状态，按任务查下表中的源码。历史变更查 [CHANGELOG.md](CHANGELOG.md)，操作说明查 [README.md](README.md)。通常无需遍历 `docs/`、构建目录或旧备份。

技术栈为 Windows x64、Python 3.12、Tkinter/ttk、Win32 API 和 PyInstaller。

## 从哪里改

| 任务 | 入口 |
| --- | --- |
| 启动、主界面、模式、任务调度 | `launch.bat` → `auto_clicker.py` → `ui/main_window.py` 中的 `main`、`AutoClickerApp` |
| 任务列表与快照 | `ui/sequence.py`、`core/plans.py`、`core/runner.py` |
| 点击执行、计时、停止、窗口保护 | `core/runner.py` 的 `Task`、`Step`、`Runner`，`core/clicker.py` 的 `deliver`，`core/target_window.py` 的 `Target` |
| 全局热键、单实例、DPI、显示器 | `core/windows_input.py` 的 `Hotkeys` 和窗口辅助函数，锁屏、会话及挂起通知见 `core/session_events.py` |
| 设置、提示音、方案管理、点位与标记 | `ui/preferences_ui.py`、`ui/profiles_ui.py`、`ui/point_editor.py` |
| 样式、弹窗、迷你窗、托盘、置顶 | `ui/appearance.py`、`ui/mini.py`、`ui/tray.py`、`ui/title_pin.py` |
| 版本、配置、迁移、全量备份 | `core/storage.py` 的 `VERSION`、`SCHEMA`、`decode`、`Store`、`Backups`，`ui/backup_dialog.py` |

## 修改原则

- 用中文沟通，延续 Tkinter/ttk 风格与现有术语。只改任务范围，保留工作树中的用户改动。涉及产品取舍时先说明选项、影响和建议，等确认再做依赖部分。
- Tk 控件只在主线程操作。点击线程使用任务快照与可中断等待，热键和托盘事件经队列回到 `_poll`。保留紧急停止、按键释放和发送前目标校验。固定点位安全模式确认目标后锁定窗口几何；偏移超限停止，鼠标键占用时等待松键。自动备份在启动和每小时执行，只有新自动备份验证通过才清理超量且过期的自动备份。
- 新设置同步检查默认值、旧配置、导入导出、备份恢复、模式限制和保存失败回退。持久化复用 `Store` 与 `Backups`。用临时数据、模拟点击做测试。
- 修改界面时同步检查最小尺寸、切换中间帧、深浅主题、负坐标和高 DPI。按需查 [界面回归检查](docs/界面回归检查.md)。
- 配置、备份、日志、凭据、个人路径和带个人数据的截图留在本机。保留本地数据，避免把整个运行目录提交或打包。

## 验证命令

在有交互桌面的 Windows x64 上，从仓库根目录运行 PowerShell。首次建环境用 `py -3.12 -m venv .venv`，Python 需含 Tkinter。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-dev.txt -r requirements-lock.txt
& $py -m pip check
& $py -B -m unittest discover -s tests -q
& $py package_app.py
```

按改动范围判断验证成本，不默认运行全量测试。局部界面、文案或纯逻辑改动，先运行对应测试文件或 `-k` 筛选，并做必要的启动检查。涉及跨模块运行流程、配置迁移、共享持久化、输入安全、打包入口或多个核心路径时，运行全量测试。若局部测试无法覆盖关键交互或回归影响不易界定，也升级到全量测试。每次交付说明选择的测试范围、实际结果及未验证项。快速定位可在命令后加 `-p test_features.py -k preference`。界面与输入见 `test_features.py`，停止和异常见 `test_stability.py`，备份及回滚见 `test_backups.py`。手动启动用 `\.\launch.bat`，会读取仓库目录下的配置。

## 交付

- 每次功能迭代同步版本号、使用说明、变更摘要和交接状态。在 HANDOFF.md 中替换旧状态，历史变更写入 CHANGELOG.md。纯文档维护沿用当前版本。报告实际测试结果和未验证项。
- 构建按 [README 的打包命令](README.md#测试和打包)。在独立目录验证启动、版本和正常退出。用户已授权每次本地程序更新通过测试和构建验证后，同步更新 D:\AutoClicker，无需另行请求部署。先在 D:\AutoClicker-backups 下按版本和时间备份旧程序及配置，再配套替换 EXE 和 `_internal`，同步使用说明和变更清单。核对运行文件哈希，隔离数据验证启动退出，确认原配置、备份和日志不受影响。程序运行中先确认能否正常关闭。失败时回滚并报告。纯文档维护不替换程序。
- 仅在用户要求发布时操作远程。先核对分支、标签和 Release，冲突即停。禁止强推、移动已有标签或覆盖同名资产。汇总发布保留中间版本的实际变更记录，仅为正式提交创建对应版本标签。使用 Windows x64 ZIP、`SHA256SUMS.txt` 和 `RELEASE_NOTES.md`，发布后回下载核对。
