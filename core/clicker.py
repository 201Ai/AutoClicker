"""Mouse delivery for the immutable running task."""
import time

from core import target_window, windows_input as win
from core.runner import Halt, RetryBeforeSend


def deliver(point, button, event, pyautogui):
    native = event.task.native is True
    try:
        # Do not turn a hotkey's held modifiers into Ctrl/Alt/Shift-clicks.
        deadline = time.monotonic() + 5
        waited = False
        while any(win.user.GetAsyncKeyState(vk) & 0x8000 for vk in (16, 17, 18, 91, 92)):
            waited = True
            event.waiting_for = "等待松开 Ctrl / Shift / Alt / Win…"
            before_pause = event.pause_time
            event.wait(0.01)
            deadline += event.pause_time - before_pause
            if time.monotonic() >= deadline:
                raise Halt("修饰键持续按下超过 5 秒，已停止")
        if waited:
            event.waiting_for = ""
            event.check_layout()
        if point is None and not event.task.points and event.task.guard:
            hit = event.wait_for_hit()
            pyautogui.failSafeCheck()
            if event.task.guard.click_client(hit, button, compat=event.task.compat_click,
                                             edge_px=event.task.edge_px):
                return
            raise RetryBeforeSend("鼠标或目标控件位置持续变化")
        # Validate the previous position before moving the pointer ourselves.
        if event.check_input:
            event.check_input()
        event.check_input = None
        if point is not None:
            if native:
                pyautogui.failSafeCheck()
                if not win.user.SetCursorPos(*point):
                    raise Halt("鼠标定位失败")
            else:
                pyautogui.moveTo(*point)
            if target_window.moved_too_far(pyautogui.position(), point):
                raise Halt("鼠标未到达指定点位，已停止")
        event.confirm(point)
        if event.excluded_window:
            xy = point or target_window.cursor_position()
            if win.window_at(xy) == event.excluded_window:
                raise Halt("任务列表遮挡点击位置，已停止" if event.stage else "迷你窗遮挡点击位置，已停止")
        if point is not None and target_window.moved_too_far(pyautogui.position(), point):
            raise Halt(f"检测到鼠标移动，偏离固定点位超过 {target_window.MOUSE_STOP_RADIUS_PX} 像素")
        # Send the checked coordinates even when a small drift is tolerated.
        coords = point if point is not None else ()
        fixed_xy = point if event.task.points else None
        if button == "hold":
            if native:
                pyautogui.failSafeCheck()
                target_window.send_left(True)
            else:
                pyautogui.mouseDown(*coords, button="left")
            try:
                event.check_input = target_window.InputCheck(fixed_xy, event.task.guard, focus=event.task.stop_on_focus)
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
        if button == "hold":
            # Keep the original foreground identity but leave drag protection after release.
            event.check_input.xy = fixed_xy if event.task.stop_on_move else None
            event.check_input.radius = event.task.move_px
        else:
            event.check_input = target_window.InputCheck(
                fixed_xy if event.task.stop_on_move else None, event.task.guard,
                radius=event.task.move_px, focus=event.task.stop_on_focus)
    except pyautogui.FailSafeException:
        raise Halt("触发屏幕角落保护，已停止") from None
