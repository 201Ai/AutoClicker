"""Validated, versioned local storage with atomic writes and rolling backups."""
import json
import logging
import math
import os
import re
import tempfile
import time
from pathlib import Path

VERSION = "2.0.7"
SCHEMA = 3
MAX_INTERVAL = 9999
MAX_LOOP = 99999
AUTO_BACKUP_INTERVAL_SECONDS = 60 * 60
AUTO_BACKUP_RETRY_SECONDS = 60
AUTO_BACKUP_COUNT = 5
AUTO_BACKUP_DAYS = 7
COLORS = {"蓝色": "#1763cf", "橙色": "#d74308", "绿色": "#037758"}
MIN_RADIUS, MAX_RADIUS = 15, 36
MIN_OPACITY = 30
MARKER_DEFAULTS = {"marker_color": "蓝色", "radius": 21, "marker_opacity": 100,
                   "arrows": True, "coords": True}
KEY_LABELS = {"f2_hotkey": "采集点位", "f4_hotkey": "启动/停止", "panic_hotkey": "紧急停止"}
DEFAULT_KEYS = {"f2_hotkey": "f2", "f4_hotkey": "f4", "panic_hotkey": "f6"}


def parameters(interval, loops, button):
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise ValueError("「点击后暂停」须填数字，单位为秒")
    if not 0.05 <= interval <= MAX_INTERVAL or not math.isfinite(interval):
        raise ValueError("「点击后暂停」须在 0.05 至 9999 秒之间")
    if type(loops) is not int or not 0 <= loops <= MAX_LOOP:
        raise ValueError("方案循环次数须为 0 至 99999 的整数")
    if not isinstance(button, str) or button not in ACTIONS:
        raise ValueError("按键方式无效")
    return dict(interval=interval, loop_count=loops, button=button)


def options(data):
    if not isinstance(data, dict):
        raise ValueError("点击设置格式错误")
    return parameters(data.get("interval", 0.5), data.get("loop_count", 0),
                      data.get("button", "left"))


ACTIONS = {"left": "左键", "right": "右键", "middle": "中键",
           "double": "左键双击", "hold": "左键长按"}


def point_count(value):
    if type(value) is not int or not 1 <= value <= MAX_LOOP:
        raise ValueError("点位参数中的点击次数须为 1 至 99999 的整数")
    return value


def read_count(text):
    if not re.fullmatch(r"[0-9]{1,5}", text.strip()):
        raise ValueError("点位参数中的点击次数须为 1 至 99999 的整数")
    return point_count(int(text))


def point(value, defaults=None):
    if isinstance(value, (tuple, list)) and len(value) == 2:
        value = dict(x=value[0], y=value[1])
    if not isinstance(value, dict) or not all(type(value.get(k)) is int and
            -(2**31) <= value[k] < 2**31 for k in ("x", "y")):
        raise ValueError("点位坐标须为 −2147483648 至 2147483647 的整数")
    p = dict({"interval": None, "button": "", "count": 1, "hold": .5}, **value)
    # Resolve legacy placeholders once, including when restoring old backups.
    if p["button"] == "":
        p["button"] = defaults["button"] if defaults else "left"
    if p["interval"] is None:
        p["interval"] = defaults["interval"] if defaults else .5
    if not isinstance(p["button"], str) or p["button"] not in ACTIONS:
        raise ValueError("点位按键方式无效")
    point_count(p["count"])
    parameters(p["interval"], 0, "left")
    parameters(p["hold"], 0, "left")
    return p


def limits(data):
    if not isinstance(data, dict):
        raise ValueError("停止条件格式错误")
    origin = data.get("origin")
    if origin is not None and (not isinstance(origin, list) or len(origin) != 2 or
                               not all(type(n) is int for n in origin)):
        raise ValueError("绑定窗口的初始位置无效")
    values = {"delay": 0, "duration": 0, "max_clicks": 0, "until": "", "origin": None, **data}
    for key in ("delay", "duration"):
        n = values[key]
        if type(n) not in (int, float) or not 0 <= n <= 86400:
            raise ValueError("启动倒计时和运行时间须在 0 至 86400 秒之间")
    if type(values["max_clicks"]) is not int or not 0 <= values["max_clicks"] <= 999999999:
        raise ValueError("停止条件中的点击次数须为 0 至 999999999 的整数")
    clock = values["until"]
    if not isinstance(clock, str) or (clock and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", clock)):
        raise ValueError("今日停止时间请按 24 小时制填写 HH:MM 或 HH:MM:SS")
    return {k: values[k] for k in ("delay", "duration", "max_clicks", "until", "origin")}


DEFAULT_SOUNDS = dict(normal=True, alert=True, volume=50, muted=False)


def sound_settings(data):
    if isinstance(data, dict):
        # Migrate per-event volumes without making any active sound louder.
        if set(data) == {"开始", "停止", "采集", "完成", "异常停止"}:
            if all(type(v) is int and 0 <= v <= 100 for v in data.values()):
                return dict(normal=any(data[k] for k in ("开始", "停止", "采集", "完成")),
                            alert=bool(data["异常停止"]), muted=False,
                            volume=min((v for v in data.values() if v), default=DEFAULT_SOUNDS["volume"]))
        elif (data.keys() == DEFAULT_SOUNDS.keys()
              and all(type(data[k]) is bool for k in ("normal", "alert", "muted"))
              and type(data["volume"]) is int and 0 <= data["volume"] <= 100):
            return data.copy()
    raise ValueError("提示音设置无效，请检查开关和音量范围（0～100%）")


def clamp_opacity(value):
    if type(value) is not int:
        raise ValueError("透明度须为整数百分比")
    return max(MIN_OPACITY, min(100, value))


def normalize_opacities(settings):
    result = settings.copy()
    for key in ("marker_opacity", "mini_opacity"):
        if key in result:
            result[key] = clamp_opacity(result[key])
    return result


PROTECTION_DEFAULTS = dict(stop_on_move=False, move_px=20, stop_on_focus=False,
                           edge_px=16, edge_ms=500, modifier_seconds=0, wait_return=False,
                           focus_ms=1000, bound_focus_ms=1000, cover_ms=500, move_ms=100)
PROTECTION_RANGES = {"modifier_seconds": ("修饰键等待（0 不限）", 0, 3600),
                     "focus_ms": ("未绑定失焦等待", 0, 60000),
                     "bound_focus_ms": ("绑定失焦等待", 0, 60000),
                     "cover_ms": ("绑定遮挡等待", 0, 60000),
                     "move_ms": ("绑定移动等待", 0, 60000),
                     "move_px": ("固定点位允许偏移", 1, 50),
                     "edge_px": ("越界距离", 0, 200), "edge_ms": ("越界时间", 0, 5000)}


def protection(data):
    result = {k: data.get(k, default) for k, default in PROTECTION_DEFAULTS.items()}
    for key, (label, low, high) in PROTECTION_RANGES.items():
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"{label}须为 {low}～{high} 的整数")
    if any(type(result[k]) is not bool for k in ("stop_on_move", "stop_on_focus", "wait_return")):
        raise ValueError("运行保护开关无效")
    return result


def run_keys(settings):
    return {k: settings[k] for k in DEFAULT_KEYS}


def preferences(data):
    result = {}
    for key, choices in {"backend": ("PyAutoGUI", "Windows 原生"),
                         "theme": ("跟随系统", "浅色", "深色"),
                         "minimize": ("保留任务栏图标", "最小化到托盘"),
                         "view": ("高级", "简洁"), "trigger": ("切换", "按住")}.items():
        value = data.get(key, choices[0])
        if value not in choices:
            raise ValueError("界面或触发方式无效")
        result[key] = value
    if result["trigger"] == "按住" and "+" in data.get("f4_hotkey", "f4"):
        raise ValueError("按住模式仅支持单键，请先修改启动/停止快捷键")
    fixed_safety = data.get("fixed_safety", False)
    if type(fixed_safety) is not bool:
        raise ValueError("固定点位安全模式开关无效")
    opacity = data.get("mini_opacity", 90)
    return dict(result, **protection(data), sounds=sound_settings(data.get("sounds", DEFAULT_SOUNDS)),
                mini_opacity=opacity, fixed_safety=fixed_safety)


def decode(kind, data):
    if not isinstance(data, dict):
        raise ValueError("配置文件格式错误")
    # A legacy profile may itself be named "version".
    if "version" in data and not isinstance(data["version"], dict):
        if data["version"] not in (2, SCHEMA) or kind not in data or not isinstance(data[kind], dict):
            raise ValueError("不支持的配置版本")
        data = data[kind]
    if kind == "settings":
        data = normalize_opacities(data)
        if data:
            # Old configurations without these fields used the original safeguards.
            data.setdefault("stop_on_focus", True)
            data.setdefault("stop_on_move", True)
        else:
            # Fresh settings use the new fixed-point defaults. Older files keep
            # the historical fallback in PROTECTION_DEFAULTS.
            data = {"stop_on_move": True, "move_px": 30, "fixed_safety": True}
        if data.get("mode", "fixed") not in ("fixed", "follow"):
            raise ValueError("点击模式无效")
        for key in (*DEFAULT_KEYS, "geo", "current_profile"):
            if not isinstance(data.get(key, ""), str):
                raise ValueError("设置字段格式错误")
        if type(data.get("topmost", True)) is not bool:
            raise ValueError("置顶设置格式错误")
        follow = data.get("follow", {})
        if isinstance(follow, dict) and follow.get("button", "left") not in ("left", "right"):
            raise ValueError("跟随鼠标仅支持左键或右键")
        if not isinstance(follow, dict) or type(follow.get("compat_click", False)) is not bool:
            raise ValueError("跟随鼠标的兼容点击设置无效")
        # Older versions stored intervals in seconds even when displaying milliseconds.
        markers = {k: data.get(k, v) for k, v in MARKER_DEFAULTS.items()}
        color, radius = markers["marker_color"], markers["radius"]
        if (not isinstance(color, str) or color not in COLORS
                or type(radius) is not int or not MIN_RADIUS <= radius <= MAX_RADIUS
                or type(markers["arrows"]) is not bool or type(markers["coords"]) is not bool):
            raise ValueError("点位标记设置无效")
        return {**preferences(data), **{k: data.get(k, v) for k, v in DEFAULT_KEYS.items()},
                "geo": data.get("geo", ""), "current_profile": data.get("current_profile", ""),
                "mode": data.get("mode", "fixed"), "topmost": data.get("topmost", True), **markers,
                "follow": {**options(follow), **limits(follow), "loop_count": 0,
                           "compat_click": follow.get("compat_click", False)}}
    result = {}
    for name, profile in data.items():
        if not name.strip() or not isinstance(profile, dict):
            raise ValueError("方案名称或结构无效")
        points = profile.get("points")
        if not isinstance(points, list):
            raise ValueError("点位列表格式错误")
        if not isinstance(profile.get("hotkey", ""), str):
            raise ValueError("方案热键格式错误")
        if (not isinstance(profile.get("group", ""), str) or type(profile.get("favorite", False)) is not bool
                or type(profile.get("used", 0)) is not int or profile.get("used", 0) < 0):
            raise ValueError("方案分组、收藏或使用记录无效")
        meta = {k: profile[k] for k in ("hotkey", "layout", "group", "favorite", "used") if k in profile}
        defaults = options(profile)
        result[name] = {**meta, **defaults, **limits(profile),
                        "point_count": point_count(profile.get("point_count", 1)),
                        "points": [point(p, defaults) for p in points]}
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


class IncompleteBackup(ValueError):
    """A legacy single-file copy or a snapshot missing required data."""


class Backups:
    """One snapshot contains both stores. Only manage AutoClicker's own filenames."""
    pattern = re.compile(r"(?:auto|manual|profiles|settings)-[0-9]+\.json|original-(?:profiles|settings)-[0-9]+\.bak")

    def __init__(self, folder):
        self.directory = Path(folder) / "backups"
        self.last_backup = None

    def _safe_directory(self):
        return not self.directory.is_symlink() and not self.directory.is_junction()

    def _safe(self, path):
        return (path.parent == self.directory and self.pattern.fullmatch(path.name)
                and self._safe_directory() and path.is_file() and not path.is_symlink())

    def scan(self):
        """Return restorable snapshots and cleanup candidates, newest first."""
        if not self._safe_directory() or not self.directory.exists():
            return [], []
        files = sorted((p for p in self.directory.iterdir() if self._safe(p)),
                       key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
        valid, stale = [], []
        cutoff = time.time() - AUTO_BACKUP_DAYS * 86400
        count = 0
        for path in files:
            try:
                self.read(path)
            except (OSError, ValueError, RecursionError):
                # Keep files we cannot inspect, including snapshots from a newer version.
                logging.warning("跳过无法验证的备份 %s", path.name)
                continue
            valid.append(path)
            if path.name.startswith("auto-"):
                count += 1
                if count > AUTO_BACKUP_COUNT and path.stat().st_mtime < cutoff:
                    stale.append(path)
        return valid, stale

    def delete(self, path):
        if not self._safe(path):
            raise ValueError("请重新选择有效的备份")
        path.unlink()

    def _clean(self):
        try:
            _, stale = self.scan()
            for path in stale:
                self.delete(path)
        except (OSError, ValueError):
            logging.warning("自动清理备份失败", exc_info=True)

    def save(self, profiles, settings, *, manual=False):
        doc = {"version": SCHEMA, "profiles": profiles, "settings": settings}
        data = {key: decode(key, doc) for key in ("profiles", "settings")}
        payload = json.dumps({"version": SCHEMA, **data}, ensure_ascii=False,
                             allow_nan=False, indent=2).encode("utf-8")
        path = self._store(payload, data, "manual" if manual else "auto")
        if not manual:
            self.last_backup = time.monotonic()
            self._clean()
        return path

    def _store(self, payload, data, kind):
        self.directory.mkdir(exist_ok=True)
        if not self._safe_directory():
            raise ValueError("备份目录不能是链接")
        path = self.directory / f"{kind}-{time.time_ns()}.json"
        if os.path.lexists(path):
            raise FileExistsError("备份文件已存在")
        atomic_write(path, payload)
        try:
            if self.read(path) != data:
                raise ValueError("备份校验失败")
        except (OSError, ValueError, RecursionError):
            try:
                self.delete(path)
            except (OSError, ValueError):
                logging.warning("无法移除本次校验失败的备份 %s", path.name, exc_info=True)
            raise
        return path

    def import_backup(self, source, validate):
        payload = source.read_bytes()
        data, payload = self._parse(payload)
        validate(data["profiles"], data["settings"])
        return self._store(payload, data, "manual")

    @staticmethod
    def _normalized_payload(payload, doc):
        # Preserve historical snapshots byte for byte unless an opacity needs correction.
        settings = normalize_opacities(doc["settings"])
        if settings == doc["settings"]:
            return payload
        doc["settings"] = settings
        return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")

    def export_backup(self, path, destination):
        dest = destination.resolve()
        if dest.suffix.lower() != ".json":
            raise ValueError("请保存为 JSON 文件")
        if dest.is_relative_to(self.directory.resolve()) or any(
                dest == (self.directory.parent / name).resolve() for name in ("profiles.json", "settings.json")):
            raise ValueError("请在当前配置和备份目录以外选择文件")
        payload = self._payload(path)
        _, payload = self._parse(payload)
        atomic_write(dest, payload)

    def _payload(self, path):
        if not self._safe(path):
            raise ValueError("备份不存在或路径无效")
        return path.read_bytes()

    def read(self, path):
        data, _ = self._parse(self._payload(path))
        return data

    def _parse(self, payload):
        try:
            doc = json.loads(payload.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IncompleteBackup("备份损坏") from exc
        if not isinstance(doc, dict):
            raise IncompleteBackup("备份不完整")
        if type(doc.get("version")) is int and doc["version"] > SCHEMA:
            raise ValueError("不支持的备份版本")
        if "profiles" in doc and "settings" not in doc:
            raise IncompleteBackup("这是方案文件，请在「方案管理」中导入")
        self._check_contents(doc)
        if type(doc.get("version")) is not int or doc["version"] != SCHEMA:
            raise ValueError("不支持的备份版本")
        data = {key: decode(key, doc) for key in ("profiles", "settings")}
        return data, self._normalized_payload(payload, doc)

    @staticmethod
    def _check_contents(data):
        if not all(isinstance(data.get(k), dict) for k in ("profiles", "settings")):
            raise IncompleteBackup("备份不完整")
        # Earlier full manual backups used defaults for the unit and marker appearance.
        required = (*DEFAULT_KEYS, "follow", "mode", "geo", "current_profile", "topmost")
        if not all(key in data["settings"] for key in required):
            raise IncompleteBackup("备份设置不完整")

    def restore(self, data, stores, *, recovery=False):
        self._check_contents(data)
        # Validate both files before the first write. Roll back if the second write fails.
        pending = [(stores[k], stores[k].encode(data[k])) for k in ("profiles", "settings")]
        for store, _ in pending:
            store.check_disk(recovery=recovery)
        changed = []
        try:
            for store, payload in pending:
                before = store.previous
                store.write(payload, recovery=recovery)
                if before != store.previous:
                    changed.append((store, before))
        except (OSError, ValueError):
            for store, before in reversed(changed):
                store.check_disk(recovery=recovery)
                if before is None:
                    store.path.unlink()
                else:
                    atomic_write(store.path, before)
                store.previous = before
            raise
        for store, _ in pending:
            store.locked = False


class Store:
    def __init__(self, folder, kind):
        self.kind = kind
        self.path = Path(folder) / (kind + ".json")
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

    def needs_conversion(self, data):
        if self.previous is None:
            return False
        doc = json.loads(self.previous.decode("utf-8-sig"))
        return doc != {"version": SCHEMA, self.kind: data}

    def encode(self, data):
        if self.kind == "settings" and isinstance(data, dict):
            data = normalize_opacities(data)
        payload = json.dumps({"version": SCHEMA, self.kind: data}, ensure_ascii=False,
                             allow_nan=False, indent=2).encode("utf-8")
        self.parse(payload)
        return payload

    def check_disk(self, *, recovery=False):
        if self.locked and not recovery:
            raise ValueError(f"{self.path.name} 已保护，无法写入")
        try:
            disk = self.path.read_bytes()
        except FileNotFoundError:
            disk = None
        if disk != self.previous:
            raise ValueError(f"{self.path.name} 已被外部修改，请重新加载")

    def save(self, data):
        self.write(self.encode(data))

    def write(self, payload, *, recovery=False):
        self.check_disk(recovery=recovery)
        if self.previous == payload:
            return
        atomic_write(self.path, payload)
        self.previous = payload
