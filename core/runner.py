"""Single worker. Count physical clicks and keep active time separate from wall time."""
from dataclasses import dataclass
from enum import Enum, auto
import logging
import threading
import time


from core.storage import PROTECTION_DEFAULTS

FOLLOW_EDGE_PX = PROTECTION_DEFAULTS["edge_px"]
FOLLOW_EDGE_MS = PROTECTION_DEFAULTS["edge_ms"]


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
    fixed_guards: tuple = ()
    mouse_buttons: object = None
    released: object = None
    start_keys_down: object = None
    modifier_seconds: int = PROTECTION_DEFAULTS["modifier_seconds"]
    compat_click: bool = False
    native: bool = False
    edge_px: int = FOLLOW_EDGE_PX
    edge_ms: int = FOLLOW_EDGE_MS
    stop_on_move: bool = PROTECTION_DEFAULTS["stop_on_move"]
    move_px: int = PROTECTION_DEFAULTS["move_px"]
    stop_on_focus: bool = PROTECTION_DEFAULTS["stop_on_focus"]
    focus_ms: int = PROTECTION_DEFAULTS["focus_ms"]
    bound_focus_ms: int = PROTECTION_DEFAULTS["bound_focus_ms"]
    cover_ms: int = PROTECTION_DEFAULTS["cover_ms"]
    move_ms: int = PROTECTION_DEFAULTS["move_ms"]
    wait_return: bool = False

    @property
    def edge_limit(self):
        return None if self.wait_return else self.edge_px


class End(Enum):
    COMPLETE = auto()
    LIMIT = auto()
    USER = auto()
    SYSTEM = auto()
    EMERGENCY = auto()
    PROTECTION = auto()
    FAILURE = auto()
    RELEASE_FAILURE = auto()

    @property
    def sound(self):
        if self in (End.COMPLETE, End.LIMIT):
            return "完成"
        if self in (End.USER, End.SYSTEM):
            return "停止"
        return "异常提示音"


class Halt(Exception):
    def __init__(self, message, kind=End.PROTECTION):
        super().__init__(message)
        self.kind = kind


class RetryBeforeSend(Halt):
    """Only validation before the first input event may request another attempt."""
    def __init__(self, message, timeout=.5, *, moved=False, policy=None):
        super().__init__(message)
        self.timeout = timeout
        self.moved = moved
        self.policy = policy


class Runner:
    def __init__(self, click, monitors, clock=time.perf_counter):
        self.click, self.monitors, self.clock = click, monitors, clock
        self.thread = self.event = self.task = None
        self.excluded_window = None
        self.covered = None
        self.reason = self.result = ""
        self.elapsed = self.remaining = self.count = self.cycles = self.index = 0
        self._reset_input()
        self.terminal = threading.Lock()
        self.in_attempt = False
        self.kind = None
        self.notice = ""
        self.started_at = 0

    @property
    def busy(self):
        return self.thread is not None

    def start(self, task):
        if self.busy:
            return False
        if task.compat_click and (task.points or not task.guard):
            raise Halt("兼容点击仅适用于已绑定窗口的跟随鼠标模式")
        self.started_at = time.monotonic()
        self.kind = None
        self.notice = ""
        self._reset_input()
        self.task = task
        self.event = threading.Event()
        self.reason = self.result = ""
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

    def stop(self, reason="已手动停止", kind=End.USER):
        with self.terminal:
            if not self.busy or self.result:
                return
            if not self.reason or kind is End.EMERGENCY:
                self.reason, self.kind = reason, kind
            self.event.set()

    def _complete(self, message, kind):
        # Seal the result before the UI polls. A failed release must remain visible.
        with self.terminal:
            if kind is End.RELEASE_FAILURE:
                self.reason = ""
            if not self.reason:
                self.kind = kind
            self.result = message

    def _reset_input(self):
        self.next_layout_check = 0
        self.check_input = self.outside_since = None
        self.holding = False
        self._clear_wait()
        self.hold = 0

    def finish(self):
        if not self.busy or self.thread.is_alive():
            return None
        self.thread.join()
        with self.terminal:
            self.thread = self.event = None
        self._reset_input()
        self.remaining = 0
        return self.reason or self.result

    def _execute(self, task, event):
        try:
            self._loop(task, event)
            self._complete("已完成", End.COMPLETE)
        except Halt as exc:
            text = str(exc)
            self._complete(text if "停止" in text or text.startswith("已") else f"{text}，已停止", exc.kind)
        except Exception:
            logging.exception("任务异常停止")
            self._complete("点击失败，已停止。请查看 autoclicker.log", End.FAILURE)

    def _blocked(self, exc):
        now = self.clock()
        timeout = getattr(self.task, exc.policy) / 1000 if exc.policy else exc.timeout
        if self.retry_until is None or self.retry_error != str(exc):
            self.retry_until = now + timeout
        if exc.moved:
            self.move_retries += 1
        if now >= self.retry_until or self.move_retries > 3 or self.holding:
            raise Halt(str(exc))
        self.retry_error = str(exc)
        self.waiting_for = f"等待恢复 · {exc}"

    def _wait_shortcut(self, keys_down):
        if not keys_down or not keys_down():
            return
        self.waiting_for = "等待松开快捷键…"
        try:
            while keys_down():
                if self.event.wait(.01):
                    raise Halt("已停止")
                if self.task.deadline and time.time() >= self.task.deadline:
                    raise Halt("已到今日停止时间", End.LIMIT)
            self.check_layout()
        finally:
            self.waiting_for = ""

    def _tick(self):
        while True:
            try:
                return self._check()
            except RetryBeforeSend as exc:
                if self.holding:
                    # Unwind the held press before waiting. Never replay this press.
                    raise
                self._blocked(exc)
                self.event.wait(.015)

    def _check(self):
        now = self.clock()
        if not self.remaining and not self.waiting_for and self.outside_since is None:
            self.elapsed += now - self._last
        self._last = now
        if self.event.is_set():
            raise Halt("已停止")
        if self.task.released and self.task.released():
            raise Halt("已松开启动/停止快捷键", End.USER)
        self._limits()
        if self.waiting_for and now >= self.next_layout_check:
            self.check_layout()
            self.next_layout_check = now + .25
        if self.retry_until is not None and now >= self.retry_until:
            raise Halt(self.retry_error)
        if self.excluded_window and self.covered and not self.remaining and self.index:
            if self.covered(self):
                if self.task.guard:
                    self.task.guard.position()
                if self.check_input:
                    self.check_input.xy = None
                raise RetryBeforeSend("请移开遮挡点击位置的控制窗口", float("inf"))
        if self.task.fixed_guards:
            fixed = self.task.fixed_guards[max(0, self.index - 1)]
            fixed.check(fixed.xy)
            if self.check_input:
                self.check_input()
        if self.task.mouse_buttons:
            self.task.mouse_buttons(self.holding)
        hit = None
        if self.task.guard:
            if self.remaining:
                self.task.guard.alive()
            elif self.task.points:
                self.task.guard.check_focus()
            else:
                if self.task.compat_click:
                    self.task.guard.check_focus()
                    self.task.guard.check_capture()
                hit = self.task.guard.follow_hit(self.task.edge_limit)
                if hit is not None:
                    if self.outside_since is not None:
                        self.check_layout()
                        self.waiting_for = ""
                    self.outside_since = None
                else:
                    if self.outside_since is None:
                        self.outside_since = now
                    self.waiting_for = "等待鼠标返回绑定窗口…"
                    if not self.task.wait_return and now - self.outside_since >= self.task.edge_ms / 1000:
                        raise Halt("鼠标持续越界，未及时返回绑定窗口内容区域")
        if not self.task.fixed_guards and self.check_input:
            self.check_input()
        if not self.in_attempt and self.outside_since is None:
            self._clear_wait()
        return hit

    def _limits(self):
        if self.task.deadline and time.time() >= self.task.deadline:
            raise Halt("已到今日停止时间", End.LIMIT)
        count_limit = self.task.max_clicks and self.count >= self.task.max_clicks
        time_limit = self.task.duration and self.elapsed >= self.task.duration
        if count_limit or time_limit:
            raise Halt("已达到设定的累计点击次数" if count_limit else "已达到设定的运行时间", End.LIMIT)

    def _clear_wait(self):
        self.retry_until = self.retry_error = None
        self.move_retries = 0
        self.waiting_for = ""

    def wait_for_hit(self):
        # The grace period never suspends stop, focus or duration checks.
        missed = False
        while True:
            hit = self._tick()
            if hit is not None:
                if self.waiting_for or missed:
                    self.check_layout()
                if not visible(hit[1], self.task.layout):
                    raise Halt("鼠标超出屏幕")
                return hit
            missed = True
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
        if self.waiting_for:
            self.check_layout()
        if self.task.guard:
            self.task.guard.confirm(xy)
        if self.task.fixed_guards:
            self.check_layout()
            self.task.fixed_guards[self.index - 1].check(xy)

    def begin_hold(self):
        # The press is already sent. The pre-send retry budget must not shorten it.
        self._clear_wait()
        self.holding = True

    def wait(self, seconds):
        """Let the caller release a held button immediately on focus loss."""
        try:
            self._sleep(seconds)
            self._tick()
        except RetryBeforeSend as exc:
            if not self.holding:
                raise
            self.notice = "长按提前释放，已计为一次发送"
            self.waiting_for = f"等待恢复 · {exc}"

    def _perform(self, step, button):
        self.in_attempt = True
        try:
            self._retry_before_send(step, button)
        finally:
            self.in_attempt = False
            self._clear_wait()

    def _retry_before_send(self, step, button):
        while True:
            try:
                self._attempt(step, button)
                return
            except RetryBeforeSend as exc:
                self._blocked(exc)
                self.event.wait(.020 if exc.moved else .015)
                self._tick()

    def check_layout(self):
        if self.monitors() != self.task.layout:
            raise Halt("显示器布局已变，已停止，请重新核对点位")

    def _attempt(self, step, button):
        self.check_layout()
        xy = step.xy
        if self.task.fixed_guards:
            fixed = self.task.fixed_guards[self.index - 1]
            fixed.check(fixed.xy)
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
        self._wait_shortcut(task.start_keys_down)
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
                    if index == len(targets)-1 and j == repeats-1:
                        self.cycles += 1
                    self._tick()
                    if task.loop_count and self.cycles >= task.loop_count:
                        return
                    interval = .075 if double and j % 2 == 0 else step.interval
                    # Time spent outside the window must not shorten the next wait.
                    delay = interval if task.guard and not task.points else interval - (self.elapsed - start)
                    self._sleep(delay if delay > 0 else interval)
