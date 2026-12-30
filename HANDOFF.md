# AutoClicker 交接 · v2.0.1

v2.0.1 是本轮正式发布目标，汇总 v1.3.14 至 v2.0.1 的本地改动。以 GitHub 发布页核对发布状态，以 `git status -sb` 和 `git log -1 --oneline --decorate` 核对当前工作区。源码在用户目录的 `AutoClicker`，D 盘便携版已升级至 v2.0.1。

- 开发、测试、构建及 D 盘同步流程见 [AGENTS.md](AGENTS.md)。逐版变化见 [CHANGELOG](CHANGELOG.md)，下载入口见 [版本索引](VERSION_INDEX.md)。
- 近期重点为任务列表、停止原因、有限等待和运行保护。关键入口为 `core/runner.py`、`core/target_window.py`、`core/session_events.py` 和 `ui/sequence.py`。具体决策见 [v2.0.1 变更清单](docs/变更清单-v2.0.1.md)。
- 模式权限由 `preference_locks`、`apply_preferences` 和 `_active_keys` 协同。迷你窗只注册启停和紧急停止键。主窗最小化即停，任务列表暂停键仅在列表运行时注册。
- 配置为格式 3。需要转换时先校验启动全量备份。便携目录和 `--user-data` 数据隔离。D 盘升级前程序和数据备份位于 `D:/AutoClicker-backups/v1.3.16-before-2.0.1-20261230224637`。
- 发布回归 143 项通过。测试使用临时配置及模拟输入。
- 待复核真实锁屏、休眠、会话断开及混合 DPI 跨屏。特殊应用可能忽略定向点击，发送计数表示输入已提交。许可为当前非商业条款 1.1，待专业审阅事项见 [修订说明](docs/许可协议修订说明-v1.1.md)。
