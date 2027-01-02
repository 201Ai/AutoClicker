"""Mouse delivery for the immutable running task."""
import time

from core import target_window, windows_input as win
from core.runner import Halt, RetryBeforeSend


def covered(event):
    task = event.task
    if task.points:
        step = task.points[event.index - 1]
        xy = step.xy if hasattr(step, "xy") else step
        if task.guard:
            xy = task.guard.translate(xy)
    else:
        xy = target_window.cursor_position()
    return win.window_at(xy) == event.excluded_window


def deliver(point, button, event, pyautogui):
    native = event.task.native is True
    try:
        # Do not turn a hotkey's held modifiers into Ctrl/Alt/Shift-clicks.
        timeout = event.task.modifier_seconds
        deadline = None
        while any(win.user.GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92)):
            if deadline is None:
                deadline = time.monotonic() + timeout
            event.waiting_for = "等待松开 Ctrl / Shift / Alt / Win…"
            event.wait(0.01)
            if timeout and time.monotonic() >= deadline:
                raise Halt(f"修饰键持续按下超过 {timeout} 秒，已停止")
        if deadline is not None:
            event.waiting_for = ""
            event.check_layout()
        if point is None and not event.task.points and event.task.guard:
            hit = event.wait_for_hit()
            pyautogui.failSafeCheck()
            if event.task.guard.click_client(hit, button, compat=event.task.compat_click,
                                             edge_px=event.task.edge_limit):
                return
            raise RetryBeforeSend("鼠标或目标控件位置持续变化")
        # Validate the previous position before moving the pointer ourselves.
        if event.check_input:
            event.check_input()
            event.check_input.xy = None
        if point is not None:
            if native:
                pyautogui.failSafeCheck()
                if not win.user.SetCursorPos(*point):
                    raise Halt("鼠标定位失败")
            else:
                pyautogui.moveTo(*point)
            if target_window.moved_too_far(pyautogui.position(), point):
                raise RetryBeforeSend("鼠标未到达指定点位", .1, moved=True)
        event.confirm(point)
        if event.excluded_window:
            xy = point or target_window.cursor_position()
            if win.window_at(xy) == event.excluded_window:
                raise RetryBeforeSend("请移开遮挡点击位置的控制窗口", float("inf"))
        if point is not None and target_window.moved_too_far(pyautogui.position(), point):
            raise RetryBeforeSend("鼠标偏离固定点位，重新定位失败", .1, moved=True)
        # Send the checked coordinates even when a small drift is tolerated.
        coords = point if point is not None else ()
        fixed_xy = point if event.task.points and event.task.stop_on_move else None

        def input_check():
            return target_window.InputCheck(fixed_xy, event.task.guard, radius=event.task.move_px,
                                            focus=event.task.stop_on_focus, focus_ms=event.task.focus_ms,
                                            movement_first=bool(event.task.fixed_guards))

        if button == "hold":
            if native:
                pyautogui.failSafeCheck()
                target_window.send_left(True)
            else:
                pyautogui.mouseDown(*coords, button="left")
            try:
                event.check_input = input_check()
                event.begin_hold()
                event.wait(event.hold)
            finally:
                event.holding = False
                # Release even if the cursor moves into a fail-safe corner.
                if native:
                    target_window.send_left(False)
                else:
                    win.user.mouse_event(4, 0, 0, 0, 0)
        else:
            if native:
                pyautogui.failSafeCheck()
                target_window.send_mouse_pair(button)
            else:
                pyautogui.click(*coords, button=button)
            event.check_input = input_check()
    except pyautogui.FailSafeException:
        raise Halt("触发屏幕角落保护，已停止") from None
