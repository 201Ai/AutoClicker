"""Single worker. Count physical clicks and keep active time separate from wall time."""
from dataclasses import dataclass
import logging
import threading
import time


FOLLOW_EDGE_PX = 6
FOLLOW_EDGE_GRACE_SECONDS = .250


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
    released: object = None
    compat_click: bool = False


class Halt(Exception):
    """A safety stop with a message suitable for display."""


class Runner:
    def __init__(self, click, monitors, clock=time.perf_counter):
        self.click, self.monitors, self.clock = click, monitors, clock
        self.thread = self.event = self.task = None
        self.excluded_window = None
        self.reason = self.result = ""
        self.check_input = None
        self.elapsed = self.remaining = self.count = self.cycles = self.index = 0
        self.hold = 0

    @property
    def busy(self):
        return self.thread is not None

    def start(self, task):
        if self.busy:
            return False
        if task.compat_click and (task.points or not task.guard):
            raise Halt("兼容点击仅适用于已绑定窗口的跟随鼠标模式")
        self.task = task
        self.event = threading.Event()
        self.reason = self.result = ""
        self.check_input = None
        self.elapsed = self.count = self.cycles = self.index = 0
        self.remaining = task.delay
        self.outside_since = None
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
        self.thread = self.event = None
        self.check_input = None
        self.remaining = 0
        return self.reason or self.result

    def _execute(self, task, event):
        try:
            self._loop(task, event)
            self.result = "已完成"
        except Halt as exc:
            self.result = str(exc) if "停止" in str(exc) or str(exc).startswith("已") else f"{exc}，已停止"
        except Exception:
            logging.exception("任务异常停止")
            self.result = "点击失败，已停止。请查看 autoclicker.log"

    def _tick(self):
        now = self.clock()
        if not self.remaining:
            self.elapsed += now - self._last
        self._last = now
        if self.event.is_set():
            raise Halt("已停止")
        if self.task.released and self.task.released():
            raise Halt("已松开开始/停止快捷键")
        if self.task.deadline and time.time() >= self.task.deadline:
            raise Halt("已到今日停止时间")
        if self.task.duration and self.elapsed >= self.task.duration:
            raise Halt("已达到设定的运行时间")
        if self.task.guard:
            if self.remaining:
                self.task.guard.alive()
            elif self.task.points:
                self.task.guard.check_focus()
            else:
                hit = self.task.guard.follow_hit()
                if hit is not None:
                    self.outside_since = None
                elif self.outside_since is None:
                    self.outside_since = now
                elif now - self.outside_since >= FOLLOW_EDGE_GRACE_SECONDS:
                    raise Halt("鼠标持续越界，未及时返回绑定窗口内容区域")
                return hit
        if self.check_input:
            self.check_input()

    def wait_for_hit(self):
        # The grace period never suspends stop, focus or duration checks.
        while True:
            hit = self._tick()
            if hit is not None:
                if not visible(hit[1], self.task.layout):
                    raise Halt("鼠标超出屏幕")
                return hit
            self.event.wait(.015)

    def _sleep(self, seconds, countdown=False):
        # Check input even during long waits. Countdown allows switching to the target.
        end = self.clock() + seconds
        while (left := end - self.clock()) > 1e-7:
            self._tick()
            self.event.wait(min(left, .015))
            if countdown:
                self.remaining = max(0, end - self.clock())
        if countdown:
            self.remaining = 0
            self._last = self.clock()

    def confirm(self, xy):
        """Re-check after moving and immediately before input."""
        self._tick()
        if self.task.guard:
            self.task.guard.confirm(xy)

    def wait(self, seconds):
        """Interruptible hold or modifier wait. The caller releases any held button."""
        self._sleep(seconds)
        self._tick()

    def _perform(self, step, button):
        if self.monitors() != self.task.layout:
            raise Halt("显示器布局已变，已停止")
        xy = step.xy
        if self.task.guard and not self.task.points:
            self.wait_for_hit()
        else:
            if self.task.guard:
                xy = self.task.guard.resolve(xy)
            if xy is not None and not visible(xy, self.task.layout):
                raise Halt("点位超出屏幕，已停止")
            self.confirm(xy)
        self.hold = step.hold
        self.click(xy, button, self)
        self.count += 1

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
                        raise Halt("已达到设定的累计点击次数")
                    if task.loop_count and self.cycles >= task.loop_count:
                        return
                    interval = .075 if double and j % 2 == 0 else step.interval
                    # Time spent outside the window must not shorten the next wait.
                    delay = interval if task.guard and not task.points else interval - (self.elapsed - start)
                    self._sleep(delay if delay > 0 else interval)
