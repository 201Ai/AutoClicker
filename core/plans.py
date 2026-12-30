"""Prepare validated immutable tasks on the UI thread."""
from datetime import datetime

from core.runner import Entry, Halt, Step, Task, visible
from core.storage import limits, options, point


def stop_rules(target):
    rules = limits(target)
    rules.pop("origin")
    until = rules.pop("until")
    if until:
        values = [int(i) for i in until.split(":")]
        deadline = datetime.now().replace(hour=values[0], minute=values[1],
                                          second=values[2] if len(values) > 2 else 0,
                                          microsecond=0)
        if deadline <= datetime.now():
            raise Halt("今日停止时间已过，请重新设置")
        rules["deadline"] = deadline.timestamp()
    return rules


def make_steps(target):
    rows = (point(p) for p in target["points"])
    return tuple(Step((p["x"], p["y"]), p["interval"], p["button"], p["count"], p["hold"])
                 for p in rows)


def sequence(rows, profiles, bindings, layout, native, protections=None):
    result = []
    for name, mode, amount, saved in rows:
        if mode == "等待秒数":
            result.append(Entry("等待", Task((), .1, 0, "left", layout), amount, True))
            continue
        profile = profiles.get(name)
        if not profile or profile != saved:
            raise Halt(f"方案「{name}」已变更或缺失，请重新添加")
        if name in bindings or profile.get("origin") is not None or not profile["points"]:
            raise Halt(f"「{name}」需要未绑定窗口且含点位的方案")
        if "layout" in profile and profile["layout"] != [list(r) for r in layout]:
            raise Halt(f"「{name}」显示器布局已变，请先单独运行核对")
        steps = make_steps(profile)
        if not all(visible(step.xy, layout) for step in steps):
            raise Halt(f"「{name}」点位超出屏幕")
        config = options(profile)
        config["loop_count"] = amount if mode == "轮数" else 0
        task = Task(steps, layout=layout, native=native, **(protections or {}), **config, **stop_rules(profile))
        result.append(Entry(name, task, amount if mode == "运行秒数" else 0))
    return tuple(result)
