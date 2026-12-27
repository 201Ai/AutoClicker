# AutoClicker 多方案连点器

Windows 桌面连点器。可以按顺序点击一组固定坐标，也可以跟随鼠标，在光标所在位置连续点击。常用的点位、间隔和循环次数可以保存成多个方案，随时切换。

**[下载 Windows 版 v1.0（ZIP）](https://github.com/201Ai/AutoClicker/releases/download/v1.0/AutoClicker-v1.0.zip)** · [查看发布记录](https://github.com/201Ai/AutoClicker/releases) · [从源码运行](#从源码运行)

将压缩包完整解压到可写目录，保留 `AutoClicker.exe` 旁的 `_internal` 文件夹，双击 EXE 即可运行，无需安装 Python。GitHub 的 **Code → Download ZIP** 下载的是源码。

## 第一次使用

> 默认按 **F4** 开始，再按一次停止。连点时请保持窗口展开。最小化会注销快捷键，但正在进行的连点仍可能继续。此时请先还原窗口，再按停止键或点击「停止连点」。

先打开一个空白的记事本文档，用两个点位试跑一轮。

1. 选择「固定点位」→「新建」，给方案取名，例如「两点测试」。
2. 把鼠标移到文档空白处，按 **F2** 记录第一个位置。移到另一处，再按 **F2**。确认列表里有两个点位。
3. 选「左键」，将点击间隔设为 `0.5` 秒，循环次数设为 `1`。
4. 按 **F4**。程序先点第一处，等约半秒，再点第二处，然后自动停止。

<img src="docs/fixed-mode.png" alt="固定点位示例，两个坐标，间隔 0.5 秒，循环 1 次" width="480">

## 两种模式

| 模式 | 点击位置 | 循环次数 |
| --- | --- | --- |
| 固定点位 | 按列表从上到下点击，可用「上移」「下移」调整顺序 | 整个列表算一轮。两个点位循环三轮，共点击六次 |
| 跟随鼠标 | 每次点击前读取光标当前位置，无需新建方案 | 每点击一次算一轮。次数框灰显时仍沿用切换前的值 |

两种模式均可选左键或右键。点击间隔以秒为单位，范围为 `0.05` 至 `9999`，它决定相邻两次点击之间的等待时间。循环次数为 `0` 时持续点击，最多可设为 `99999` 轮。需要持续跟随鼠标时，先在固定点位模式把次数调为 `0`，再切换模式。

点击窗口底部的快捷键按钮，按下新按键或组合键（如 `Ctrl+Shift+X`），再点击「确定」。改键后请以底部按钮显示的键位为准，部分提示仍会显示默认的 F2 或 F4。

## 备份与排错

配置保存在 EXE 或 `auto_clicker.py` 所在目录。迁移或更新前先退出程序，备份以下文件，再将需要的文件复制到新目录。

| 文件 | 内容 |
| --- | --- |
| `profiles.json` | 方案名称、点位顺序、间隔和循环次数 |
| `settings.json` | 窗口大小与位置、上次使用的模式和方案、快捷键 |

- **点击位置偏了** — 点位记录的是屏幕坐标。移动目标窗口、更改缩放比例或调整显示器布局后，请重新采集点位。
- **换显示器后找不到窗口** — 退出进程后，将 `settings.json` 改名为 `settings.json.bak` 再启动。窗口和快捷键会恢复默认值，保留 `profiles.json` 即可保留方案。
- **快捷键没反应** — 先还原连点器窗口，再检查底部键位。若与其他软件冲突，换一组快捷键，用单轮测试确认可用。

## 从源码运行

在 Windows 上安装包含 Tkinter 的 Python 3，在仓库根目录打开 PowerShell。以下步骤已用 Python 3.13 验证。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\launch.bat
```

如果系统只提供 `py` 命令，第一行可改用 `py -3 -m venv .venv`。以后双击 `launch.bat` 即可。脚本优先使用项目的 `.venv`，找不到时依次尝试 `py -3` 和 `python`。

## 打包 Windows 版

在完成源码环境配置后运行以下命令。PyInstaller 仅在打包时需要。

```powershell
.\.venv\Scripts\python.exe -m pip install "pyinstaller>=6.11,<7"
.\.venv\Scripts\python.exe -m PyInstaller --windowed --onedir --name AutoClicker auto_clicker.py
Copy-Item .\docs\使用说明.txt .\dist\AutoClicker\
```

输出目录为 `dist\AutoClicker\`。发布时压缩整个目录，包含 EXE、`_internal` 和[离线使用说明](docs/使用说明.txt)。如果试运行过，打包前检查目录内是否有个人配置，避免一起分发。
