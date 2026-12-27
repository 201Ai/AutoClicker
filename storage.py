"""Validated, versioned local storage with atomic writes and rolling backups."""
import json
import math
import os
import tempfile
import time
from pathlib import Path

VERSION = "1.1.0"
SCHEMA = 2
MAX_INTERVAL = 9999
MAX_LOOP = 99999
DEFAULT_KEYS = {"f2_hotkey": "f2", "f4_hotkey": "f4", "panic_hotkey": "ctrl+alt+esc"}


def parameters(interval, loops, button):
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise ValueError("点击间隔必须是数字")
    if not 0.05 <= interval <= MAX_INTERVAL or not math.isfinite(interval):
        raise ValueError("间隔应在 0.05 至 9999 秒之间")
    if type(loops) is not int or not 0 <= loops <= MAX_LOOP:
        raise ValueError("循环次数必须是 0 至 99999 的整数")
    if button not in ("left", "right"):
        raise ValueError("鼠标按键无效")
    return dict(interval=interval, loop_count=loops, button=button)


def options(data):
    if not isinstance(data, dict):
        raise ValueError("点击设置格式错误")
    return parameters(data.get("interval", 0.5), data.get("loop_count", 0),
                      data.get("button", "left"))


def decode(kind, data):
    if not isinstance(data, dict):
        raise ValueError("配置应为对象")
    # A legacy profile may itself be named "version".
    if "version" in data and not isinstance(data["version"], dict):
        if data["version"] != SCHEMA or kind not in data or not isinstance(data[kind], dict):
            raise ValueError("不支持的配置版本")
        data = data[kind]
    if kind == "settings":
        if data.get("mode", "fixed") not in ("fixed", "follow"):
            raise ValueError("未知模式")
        for key in (*DEFAULT_KEYS, "geo", "current_profile"):
            if not isinstance(data.get(key, ""), str):
                raise ValueError("设置字段格式错误")
        if type(data.get("topmost", True)) is not bool:
            raise ValueError("置顶设置格式错误")
        return {**DEFAULT_KEYS, **data, "follow": options(data.get("follow", {}))}
    result = {}
    for name, profile in data.items():
        if not name.strip() or not isinstance(profile, dict):
            raise ValueError("方案名称或结构无效")
        points = profile.get("points")
        if not isinstance(points, list) or not all(
            isinstance(p, list) and len(p) == 2 and all(type(n) is int and
            -(2**31) <= n < 2**31 for n in p) for p in points
        ):
            raise ValueError("点位坐标格式错误")
        result[name] = {**profile, **options(profile)}
    return result


def atomic_write(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".ac-") as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        except OSError:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Store:
    def __init__(self, folder, kind):
        self.kind = kind
        self.path = Path(folder) / (kind + ".json")
        self.backups = self.path.parent / "backups"
        self.previous = None
        self.locked = True

    def parse(self, raw):
        return decode(self.kind, json.loads(raw.decode("utf-8-sig")))

    def load(self):
        self.locked = True
        try:
            self.previous = self.path.read_bytes()
        except FileNotFoundError:
            self.previous = None
        data = self.parse(self.previous) if self.previous is not None else decode(self.kind, {})
        self.locked = False
        return data

    def history(self):
        return sorted(self.backups.glob(self.kind + "-*.json"), reverse=True)

    def recover(self, backup):
        raw = backup.read_bytes()
        data = self.parse(raw)
        # Never discard a damaged original, even on explicit recovery.
        if self.previous is not None:
            self.backups.mkdir(exist_ok=True)
            atomic_write(self.backups / f"original-{self.kind}-{time.time_ns()}.bak", self.previous)
        self.locked = False
        try:
            self.save(data, restoring=True)
        except (ValueError, OSError):
            self.locked = True
            raise
        return data

    def save(self, data, restoring=False):
        if self.locked:
            raise ValueError(f"{self.path.name} 已保护，无法写入")
        payload = json.dumps({"version": SCHEMA, self.kind: data}, ensure_ascii=False,
                             allow_nan=False, indent=2).encode("utf-8")
        self.parse(payload)
        try:
            disk = self.path.read_bytes()
        except FileNotFoundError:
            disk = None
        if disk != self.previous:
            raise ValueError(f"{self.path.name} 已被外部修改，请重新加载")
        if disk == payload:
            return
        if disk is not None and not restoring:
            self.parse(disk)
            self.backups.mkdir(exist_ok=True)
            atomic_write(self.backups / f"{self.kind}-{time.time_ns()}.json", disk)
            for old in self.history()[10:]:
                old.unlink(missing_ok=True)
        atomic_write(self.path, payload)
        self.previous = payload
