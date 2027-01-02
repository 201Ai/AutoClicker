"""Prepare validated immutable tasks on the UI thread."""
from datetime import datetime

from core.runner import Halt, Step
from core.storage import limits, point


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
