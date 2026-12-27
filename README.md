# AutoClicker 多方案连点器

Windows 桌面连点器，支持固定点位和跟随鼠标。v1.1.0 增加独立紧急停止、配置备份和多屏检查。

**[下载 v1.1.0 Windows x64 便携版（ZIP）](https://github.com/201Ai/AutoClicker/releases/download/v1.1.0/AutoClicker-v1.1.0-windows-x64.zip)** · [发布说明](https://github.com/201Ai/AutoClicker/releases/tag/v1.1.0) · [更新记录](CHANGELOG.md) · [离线说明](docs/使用说明.txt)

将 Windows 程序包完整解压到可写目录，保留 `AutoClicker.exe` 旁的 `_internal` 文件夹，双击 EXE 即可运行，无需安装 Python。GitHub 的 **Code → Download ZIP** 下载的是源码。

> **v1.1.0 最小化即停，还原后须手动启动。** 默认按 **Ctrl + Alt + Esc** 紧急停止，此键不会启动任务。旧版 v1.0 最小化后可能继续点击且热键失效，使用旧版时请先停止再最小化。

## 从 v1.0 升级

1. 停止连点并退出旧版，保留旧目录作为备份。将新版解压到新目录，避免混用不同版本的运行库。
2. 将旧目录下已有的 `profiles.json` 和 `settings.json` **复制**到新版 EXE 旁。若只迁移方案，复制 `profiles.json` 即可。
3. 启动新版后确认方案、点位和快捷键。建议先把循环次数设为 `1` 试跑，确认无误后再恢复原次数。

<details>
<summary>核对压缩包的 SHA-256 校验值</summary>

在下载目录打开 PowerShell，运行下方命令。将输出与同一版本的 [SHA256SUMS.txt](https://github.com/201Ai/AutoClicker/releases/download/v1.1.0/SHA256SUMS.txt) 比对，忽略字母大小写。若不同，请重新下载后再解压。

```powershell
(Get-FileHash .\AutoClicker-v1.1.0-windows-x64.zip -Algorithm SHA256).Hash
```

</details>

## 第一次使用

1. 打开一个空白记事本文档，在连点器选择「固定点位」→「新建」，给方案取名。
2. 将鼠标移到文档空白处按 **F2**，移到另一处再按一次。用「上移」「下移」调整点位顺序。
3. 选择左键，间隔设为 `0.5` 秒，循环次数设为 `1`。确保目标没有被连点器遮挡，可取消「窗口置顶」。
4. 按 **F4**。程序先点击第一处，等待约半秒后点击第二处，然后自动停止。再次运行期间按 **F4** 可以提前停止。

<img src="docs/fixed-mode.png" alt="双点位单轮测试，窗口下方列出三个快捷键" width="500">

| 模式 | 点击位置 | 循环次数 |
| --- | --- | --- |
| 固定点位 | 按列表顺序点击屏幕坐标 | 完整列表为一轮，两个点位循环三轮共点击六次 |
| 跟随鼠标 | 每次点击光标当前位置 | 一次点击为一轮，可独立设定次数 |

每个固定方案和跟随模式分别记住间隔、循环次数和左右键。间隔为 0.05 至 9999 秒，系统负载会影响实际速度。循环次数须为 0 至 99999 的整数，**0 表示无限循环**。运行时暂停编辑，修改前请先停止。

点击窗口底部键名，按新功能键或组合键后用鼠标点「确定」。三组快捷键不能重复。注册失败时请检查占用并重新设置。跟随模式不占用采集键，最小化或打开设置对话框时只保留紧急停止键。屏幕角落保护仍开启。使用组合键启动后请松开修饰键。

## 多屏与配置

- 允许负坐标。程序在启动前检查点位有效性。显示器位置、分辨率或缩放变化时，已经记录布局的方案需要重新确认。任务中检测到布局变化会停止。
- 旧方案没有历史布局，第一次启动该方案前请核对坐标。点位不会跟随目标窗口移动。目标被遮挡时请先停机。
- 配置位于 EXE 或源码所在目录。`profiles.json` 保存方案，`settings.json` 保存窗口、模式、快捷键、置顶和跟随参数。两者均使用版本 2 格式。
- v1.0 文件首次写入新版格式前会自动备份。请勿让旧版直接读取新版配置。降级请恢复升级前的两份原始文件。
- `backups/` 为每类配置保留最近 10 份有效历史。点击「恢复备份」可恢复全部方案。损坏时会提示恢复最近有效副本，恢复前原件另存为 `.bak`。找不到备份时保留原件并退出。
- 无法保存时请检查目录权限和文件是否被外部修改。错误日志为 `autoclicker.log`，单份 256 KiB，最多保留 3 份轮转日志。请勿公开个人配置、备份和日志。

## 从源码运行

在 Windows 上安装含 Tkinter 的 Python 3.12，在仓库根目录用 PowerShell 运行以下命令。普通运行无需 PyInstaller。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\launch.bat
```

也可用 `py -3 -m venv .venv` 创建环境。启动脚本优先使用项目虚拟环境。全局快捷键使用 Windows 原生接口，升级后无需安装 keyboard。

## 测试和打包

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m PyInstaller --windowed --onedir --name AutoClicker auto_clicker.py
Copy-Item .\docs\使用说明.txt .\dist\AutoClicker\
```

测试使用临时配置和模拟点击，需要可用的 Windows 桌面。确认输出目录 `dist\AutoClicker\` 不含个人配置后，再将整个目录打包。
