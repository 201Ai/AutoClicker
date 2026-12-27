"""One immutable task, one cancellation event and one worker per run."""
from dataclasses import dataclass
import logging
import threading
import time


def visible(point, layout):
    x, y = point
    return any(l <= x < r and t <= y < b for l, t, r, b, *_ in layout)


@dataclass(frozen=True)
class Task:
    points: tuple  # Empty only in follow mode
    interval: float
    loop_count: int
    button: str
    layout: tuple


class Halt(Exception):
    """A safety stop with a message suitable for display."""


class Runner:
    def __init__(self, click, monitors, clock=time.perf_counter):
        self.click, self.monitors, self.clock = click, monitors, clock
        self.thread = None
        self.event = None
        self.reason = ""
        self.result = ""

    @property
    def busy(self):
        return self.thread is not None

    def start(self, task):
        if self.busy:
            return False
        self.event = threading.Event()
        self.reason = self.result = ""
        self.thread = threading.Thread(target=self._execute, args=(task, self.event),
                                       name="clicker", daemon=True)
        try:
            self.thread.start()
        except RuntimeError:
            self.thread = None
            raise
        return True

    def stop(self, reason="已手动停止"):
        event = self.event
        if event is not None and self.busy:
            if not self.reason or reason == "已紧急停止":
                self.reason = reason
            event.set()

    def finish(self):
        if not self.busy or self.thread.is_alive():
            return None
        self.thread.join()
        self.thread = None
        self.event = None
        return self.reason or self.result

    def _execute(self, task, event):
        try:
            self._loop(task, event)
            self.result = "已完成"
        except Halt as exc:
            self.result = str(exc)
        except Exception:
            logging.exception("任务异常停止")
            self.result = "点击失败，已停止，请查看日志"

    def _loop(self, task, event):
        targets = task.points or (None,)
        count = 0
        while not event.is_set():
            start = self.clock()
            if self.monitors() != task.layout:
                raise Halt("显示器布局已变，已停止")
            point = targets[count % len(targets)]
            if point is not None and not visible(point, task.layout):
                raise Halt("点位超出屏幕，已停止")
            if event.is_set():
                return
            self.click(point, task.button, event)
            count += 1
            if task.loop_count and count >= task.loop_count * len(targets):
                return
            # Never issue a burst to make up for a late tick.
            delay = start + task.interval - self.clock()
            if event.wait(delay if delay > 0 else task.interval):
                return
