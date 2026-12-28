# AutoClicker v1.2.6

发布日期为 2026 年 12 月 28 日。[Windows x64 便携版](https://github.com/201Ai/AutoClicker/releases/download/v1.2.6/AutoClicker-v1.2.6-windows-x64.zip) · [SHA-256](https://github.com/201Ai/AutoClicker/releases/download/v1.2.6/SHA256SUMS.txt)

## 汇总版本范围

发布基线为 v1.2.2（`7d37a1611a6e8463a0a9e8e9b9f4366da79f88c7`）。本次发布包含 v1.2.3 至 v1.2.6 的累计改动。[源码差异](https://github.com/201Ai/AutoClicker/compare/v1.2.2...v1.2.6)

| 版本 | 纳入本次发布的改动 |
| --- | --- |
| v1.2.3 | 点位独立保存具体参数，移除复制和粘贴。点位参数、启动倒计时、停止条件移至主界面。固定模式加入 4 像素移鼠阈值。 |
| v1.2.4 | 独立保存各点位点击次数，主界面单列方案循环次数。标题栏加入可记忆状态的置顶图钉，统一界面术语。 |
| v1.2.5 | 标记透明度、半径、颜色、箭头和坐标可配置。今日停止时间加入格式提示。跟随模式锁定方案循环次数为 0、点位点击次数为 1。 |
| v1.2.6 | 移除定位、执行选中点位和测试一轮。将间隔改称运行后暂停时间。绑定跟随增加内容区域校验和越界保护。 |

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
