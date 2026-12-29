"""Single worker. Count physical clicks and keep active time separate from wall time."""
from dataclasses import dataclass
import logging
import threading
import time


def visible(point, layout):
    x, y = point
    return any(l <= x < r and t <= y < b for l, t, r, b, *_ in layout)


@dataclass(frozen=True)
class Step:
    xy: tuple | None
    interval: float
    button: str
    count: int = 1
    hold: float = .5


@dataclass(frozen=True)
class Task:
    points: tuple
    interval: float
    loop_count: int
    button: str
    layout: tuple
    delay: float = 0
    duration: float = 0
    max_clicks: int = 0
    deadline: float = 0
    guard: object = None


class Halt(Exception):
    """A safety stop with a message suitable for display."""


class Pause(Exception):
    """A resumable target or input interruption."""


class Runner:
    def __init__(self, click, monitors, clock=time.perf_counter):
        self.click, self.monitors, self.clock = click, monitors, clock
        self.thread = self.event = self.task = None
        self.reason = self.result = self.paused = ""
        self.elapsed = self.remaining = self.count = self.cycles = self.index = 0
        self.hold = 0

    @property
    def busy(self):
        return self.thread is not None

    def start(self, task):
        if self.busy:
            return False
        self.task = task
        self.event = threading.Event()
        self.reason = self.result = self.paused = ""
        self.elapsed = self.count = self.cycles = self.index = 0
        self.remaining = task.delay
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

    def pause(self):
        if self.busy and not self.event.is_set():
            self.paused = "" if self.paused else "已暂停"

    def finish(self):
        if not self.busy or self.thread.is_alive():
            return None
        self.thread.join()
        self.thread = self.event = None
        self.paused = ""
        self.remaining = 0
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

    def _tick(self):
        now = self.clock()
        if not self.paused and not self.remaining:
            self.elapsed += now - self._last
        self._last = now
        if self.event.is_set():
            raise Halt("已停止")
        if self.task.deadline and time.time() >= self.task.deadline:
            raise Halt("已到指定时间")
        if self.task.duration and self.elapsed >= self.task.duration:
            raise Halt("已达运行时长")
        if self.task.guard:
            self.task.guard.alive()

    def _sleep(self, seconds, countdown=False):
        # Pausing preserves the pending delay. Absolute deadlines also apply while paused.
        while seconds > 1e-7 or self.paused:
            self._tick()
            if self.paused:
                self.event.wait(.025)
                self._last = self.clock()
                continue
            if self.task.guard and not countdown:
                try:
                    self.task.guard.check_focus()
                except Pause as exc:
                    self.paused = str(exc)
                    continue
            before = self.clock()
            self.event.wait(min(seconds, .025))
            seconds = max(0, seconds - (self.clock() - before))
            if countdown:
                self.remaining = seconds
        if countdown:
            self.remaining = 0
            self._last = self.clock()

    def confirm(self, xy):
        """Re-check after moving and immediately before input."""
        self._tick()
        if self.paused:
            raise Pause(self.paused)
        if self.task.guard:
            self.task.guard.confirm(xy)

    def wait(self, seconds):
        """Interruptible hold or modifier wait. Always release the physical key on exit."""
        until = self.clock() + seconds
        while self.clock() < until:
            self._tick()
            if self.paused:
                return True
            if self.task.guard:
                self.task.guard.check_focus()
            if self.event.wait(min(.01, max(0, until-self.clock()))):
                return True
        return False

    def is_set(self):
        return self.event.is_set()

    def _perform(self, step, button):
        while True:
            self._sleep(0)
            self._tick()
            if self.monitors() != self.task.layout:
                raise Halt("显示器布局已变，已停止")
            try:
                xy = self.task.guard.resolve(step.xy) if self.task.guard else step.xy
                if xy is not None and not visible(xy, self.task.layout):
                    raise Halt("点位超出屏幕，已停止")
                self.confirm(xy)
                self.hold = step.hold
                self.click(xy, button, self)
                self.count += 1
                return
            except Pause as exc:
                self.paused = str(exc)

    def _loop(self, task, event):
        self._last = self.clock()
        self._sleep(task.delay, countdown=True)
        targets = task.points or (None,)
        while not event.is_set():
            for index, value in enumerate(targets):
                self.index = index + 1
                step = value if isinstance(value, Step) else Step(value, task.interval, task.button)
                double = step.button == "double"
                repeats = step.count * (2 if double else 1)
                for j in range(repeats):
                    self._tick()
                    start = self.elapsed
                    self._perform(step, "left" if double else step.button)
                    self._tick()
                    if index == len(targets)-1 and j == repeats-1:
                        self.cycles += 1
                    if task.max_clicks and self.count >= task.max_clicks:
                        raise Halt("已达点击上限")
                    if task.loop_count and self.cycles >= task.loop_count:
                        return
                    interval = .075 if double and j % 2 == 0 else step.interval
                    delay = interval - (self.elapsed - start)
                    self._sleep(delay if delay > 0 else interval)
