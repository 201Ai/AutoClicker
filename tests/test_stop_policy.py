"""Safety waits, end reasons and sequencing with synthetic input."""
from dataclasses import replace
import json
import unittest
import time
import tempfile
from unittest.mock import Mock, patch

from core.runner import Runner, End, Task, Halt, RetryBeforeSend
from core import target_window as target, windows_input as win

LAYOUT = ((0, 0, 100, 100),)
ONE = Task(((10, 10),), .05, 1, "left", LAYOUT)


class StopPolicyTests(unittest.TestCase):
    def setUp(self):
        self.send = Mock()
        self.r = Runner(self.send, lambda: LAYOUT)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        if self.r.busy:
            self.r.stop()
            self.r.thread.join(1)
            self.r.finish()

    def finish(self):
        self.r.thread.join(2)
        self.assertFalse(self.r.thread.is_alive())
        return self.r.finish()

    def test_emergency_releases_native_hold(self):
        import threading
        from core import clicker
        from core.runner import Step

        pressed = threading.Event()
        mouse = Mock()
        mouse.position.return_value = (10, 10)
        mouse.FailSafeException = RuntimeError
        self.r.click = lambda *args: clicker.deliver(*args, mouse)
        step = Step((10, 10), .05, "hold", hold=5)
        with patch.object(win, "user") as user, patch.object(target, "send_left") as send:
            user.GetAsyncKeyState.return_value = 0
            send.side_effect = lambda down: pressed.set() if down else None
            self.r.start(replace(ONE, points=(step,), native=True))
            self.assertTrue(pressed.wait(1))
            self.r.stop("已紧急停止", End.EMERGENCY)
            self.assertEqual(self.finish(), "已紧急停止")
            self.assertEqual([call.args for call in send.call_args_list], [(True,), (False,)])
            self.assertEqual(self.r.kind, End.EMERGENCY)

    def test_late_stop_and_single_finish(self):
        self.r.start(ONE)
        self.r.thread.join(1)
        self.r.stop()
        self.assertEqual(self.finish(), "已完成")
        self.assertIsNone(self.r.finish())
        self.assertEqual(self.r.count, 1)

    def test_recheck_before_send_once(self):
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.confirm.side_effect = [RetryBeforeSend("遮挡"), None]
        self.r.start(replace(ONE, guard=guard))
        self.assertEqual(self.finish(), "已完成")
        self.send.assert_called_once()
        self.assertEqual(guard.resolve.call_count, 2)

    def test_moving_window_bounded(self):
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.confirm.side_effect = RetryBeforeSend("移动", .1, moved=True)
        self.r.start(replace(ONE, guard=guard))
        self.assertIn("移动", self.finish())
        self.assertLessEqual(guard.confirm.call_count, 4)
        self.send.assert_not_called()

    def test_protection_wait_freezes_duration(self):
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.confirm.side_effect = RetryBeforeSend("遮挡")
        self.r.start(replace(ONE, guard=guard, duration=.06))
        self.assertIn("遮挡", self.finish())
        self.assertLess(self.r.elapsed, .06)
        self.r.start(replace(ONE, guard=guard))
        self.r.stop()
        self.assertEqual(self.finish(), "已手动停止")
        self.send.assert_not_called()

    def test_no_retry_after_partial_input(self):
        with patch.object(target, "user") as api:
            api.SendInput.side_effect = [1, 0]
            self.send.side_effect = lambda *_: target.send_mouse_pair("left")
            self.r.start(ONE)
            self.assertIn("Windows 原生点击", self.finish())
            self.assertEqual(self.r.kind, End.RELEASE_FAILURE)
            self.assertEqual(api.SendInput.call_count, 2)
            self.send.assert_called_once()

    def test_follow_sends_only_after_recovery(self):
        from core.clicker import deliver
        guard = Mock()
        guard.follow_hit.return_value = (10, (40, 40))
        guard.click_client.side_effect = [RetryBeforeSend("禁用"), True]
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        with patch.object(win, "user") as api:
            api.GetAsyncKeyState.return_value = 0
            self.r.click = lambda *args: deliver(*args, mouse)
            self.r.start(replace(ONE, points=(), guard=guard, edge_px=17))
            self.assertEqual(self.finish(), "已完成")
            self.assertEqual(guard.click_client.call_count, 2)
            self.assertEqual(guard.click_client.call_args.kwargs["edge_px"], 17)
            self.assertEqual(self.r.count, 1)
            mouse.click.assert_not_called()

    def test_short_custom_grace_never_clicks_outside(self):
        guard = Mock()
        guard.follow_hit.return_value = None
        self.r.start(replace(ONE, points=(), guard=guard, edge_px=3, edge_ms=30))
        self.assertIn("持续越界", self.finish())
        guard.follow_hit.assert_called_with(3)
        self.send.assert_not_called()

    def test_follow_blocked_timeout(self):
        guard = Mock()
        guard.follow_hit.side_effect = RetryBeforeSend("遮挡", .05)
        self.r.start(replace(ONE, points=(), guard=guard))
        self.assertIn("遮挡", self.finish())
        self.send.assert_not_called()

    def test_fixed_point_guard_stops_on_move_resize_or_coverage(self):
        xy = (20, 20)
        with patch.object(target, "pid", return_value=8), patch.object(target, "geometry") as geometry:
            geometry.return_value = ((0, 0), (100, 100, 96))
            with patch.object(target, "user") as api:
                api.WindowFromPoint.return_value = 42
                api.GetAncestor.return_value = 7
                window = target.Target(7, "Target")
                safe = target.FixedPointGuard(window, xy, 1)
                safe.check(xy)
                with self.assertRaisesRegex(Halt, "边缘"):
                    target.FixedPointGuard(window, (3, 20), 1)
                api.GetAncestor.return_value = 9
                with self.assertRaisesRegex(Halt, "遮挡"):
                    safe.check(xy)
                api.GetAncestor.return_value = 7
                geometry.return_value = ((1, 0), (100, 100, 96))
                with self.assertRaisesRegex(Halt, "移动"):
                    safe.check(xy)
                geometry.return_value = ((0, 0), (100, 100, 144))
                with self.assertRaisesRegex(Halt, "缩放"):
                    safe.check(xy)
                geometry.return_value = ((1, 0), (100, 100, 96))
                self.r.start(replace(ONE, fixed_guards=(safe,)))
                self.assertIn("移动", self.finish())
                self.send.assert_not_called()

    def test_fixed_safety_waits_for_mouse_button_release(self):
        fixed = Mock(xy=ONE.points[0])
        pressed = Mock(return_value=0x8000)
        with patch.object(target.user, "GetAsyncKeyState", pressed):
            self.r.start(replace(ONE, fixed_guards=(fixed,), mouse_buttons=target.check_mouse_buttons))
            try:
                deadline = time.monotonic() + 1
                while not self.r.waiting_for and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertIn("松开鼠标键", self.r.waiting_for)
                self.send.assert_not_called()
                pressed.return_value = 0
                self.finish()
                self.send.assert_called_once()
            finally:
                if self.r.busy:
                    self.r.stop()
                    self.finish()

    def test_settings_validation_and_backup(self):
        from core.storage import Store, Backups, decode
        settings = decode("settings", {})
        self.assertEqual((settings["move_px"], settings["edge_px"], settings["edge_ms"]), (30, 16, 500))
        self.assertFalse(settings["stop_on_focus"])
        self.assertTrue(settings["stop_on_move"])
        self.assertTrue(settings["fixed_safety"])
        self.assertEqual((settings["view"], settings["mode"], settings["f2_hotkey"]), ("高级", "fixed", "f2"))
        legacy = decode("settings", {"mode": "follow"})
        self.assertFalse(legacy["fixed_safety"])
        self.assertEqual((legacy["mode"], legacy["stop_on_move"], legacy["move_px"]), ("follow", True, 20))
        explicit = decode("settings", {"mode": "fixed", "stop_on_move": False, "move_px": 13})
        self.assertEqual((explicit["stop_on_move"], explicit["move_px"]), (False, 13))
        old = decode("settings", dict(settings, stop_on_focus=True, stop_on_move=True,
                                      panic_hotkey="ctrl+alt+esc", pause_hotkey="f7", next_on_limit=True))
        self.assertTrue(old["stop_on_focus"] and old["stop_on_move"])
        self.assertEqual(old["panic_hotkey"], "ctrl+alt+esc")
        self.assertNotIn("pause_hotkey", old)
        self.assertNotIn("next_on_limit", old)
        for key, bad in [("move_px", 0), ("move_px", 51), ("edge_px", 201), ("edge_ms", 5001),
                         ("edge_ms", -1), ("stop_on_move", 1), ("stop_on_focus", None)]:
            with self.assertRaises(ValueError):
                decode("settings", {key: bad})
        with tempfile.TemporaryDirectory() as d:
            saved = dict(settings, move_px=50, edge_px=200, edge_ms=5000, stop_on_move=False,
                         stop_on_focus=True)
            stores = {k: Store(d, k) for k in ("profiles", "settings")}
            for store in stores.values():
                store.load()
            backups = Backups(d)
            path = backups.save({}, saved, manual=True)
            backups.restore(backups.read(path), stores)
            self.assertEqual(stores["settings"].load(), saved)
            legacy_backup = json.loads(path.read_text(encoding="utf-8"))
            del legacy_backup["settings"]["move_px"], legacy_backup["settings"]["stop_on_move"]
            path.write_text(json.dumps(legacy_backup), encoding="utf-8")
            backups.restore(backups.read(path), stores)
            recovered = stores["settings"].load()
            self.assertEqual((recovered["stop_on_move"], recovered["move_px"]), (True, 20))

    def test_move_and_focus_switches(self):
        with patch.object(target, "user") as api, patch.object(target, "cursor_position") as cursor:
            api.GetForegroundWindow.return_value = 1
            check = target.InputCheck((0, 0), None, radius=20)
            free = target.InputCheck(None, None, focus=False)
            cursor.return_value = (20, 0)
            check()
            cursor.return_value = (20, 1)
            with self.assertRaisesRegex(Halt, "20"):
                check()
            api.GetForegroundWindow.return_value = 2
            with self.assertRaisesRegex(Halt, "失焦"):
                check()
            free()

    def test_focus_recovers_before_send(self):
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.check_focus.side_effect = [RetryBeforeSend("目标窗口失焦", 1)] + [None]*8
        self.r.start(replace(ONE, guard=guard))
        self.assertEqual(self.finish(), "已完成")
        self.send.assert_called_once()

    def test_zero_grace_exits_on_first_miss(self):
        guard = Mock()
        guard.follow_hit.return_value = None
        self.r.start(replace(ONE, points=(), guard=guard, edge_ms=0))
        self.assertIn("越界", self.finish())
        guard.follow_hit.assert_called_once()
        self.send.assert_not_called()

    def test_modifier_timeout_never_sends(self):
        from core.clicker import deliver
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        event = Mock(task=replace(ONE, modifier_seconds=5))
        with patch.object(win, "user") as api, patch("core.clicker.time.monotonic", side_effect=[0, 1.1, 5.1]):
            api.GetAsyncKeyState.return_value = 0x8000
            with self.assertRaisesRegex(Halt, "5 秒"):
                deliver((10, 10), "left", event, mouse)
            self.assertEqual(event.wait.call_count, 2)
            mouse.click.assert_not_called()

    def test_retry_deadline_does_not_cut_short_hold(self):
        from core.clicker import deliver
        from core.runner import Step
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.confirm.side_effect = [RetryBeforeSend("短暂遮挡", .1), None, None]
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        mouse.position.return_value = (10, 10)
        with patch.object(win, "user") as api, patch.object(target, "cursor_position", return_value=(10, 10)):
            api.GetAsyncKeyState.return_value = 0
            self.r.click = lambda *args: deliver(*args, mouse)
            self.r.start(replace(ONE, points=(Step((10, 10), .05, "hold", hold=.16),), guard=guard))
            self.assertEqual(self.finish(), "已完成")
            self.assertGreaterEqual(self.r.elapsed, .16)
            mouse.mouseDown.assert_called_once()
            api.mouse_event.assert_called_once()

    def test_bound_hold_releases_before_focus_wait(self):
        from core.clicker import deliver
        from core.runner import Step
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        mouse.position.return_value = (10, 10)
        def check_focus():
            if self.r.holding:
                raise RetryBeforeSend("目标窗口失焦", 1)
        guard.check_focus.side_effect = check_focus
        with patch.object(win, "user") as api, patch.object(target, "cursor_position", return_value=(10, 10)):
            api.GetAsyncKeyState.return_value = 0
            self.r.click = lambda *args: deliver(*args, mouse)
            self.r.start(replace(ONE, points=(Step((10, 10), .05, "hold", hold=5),), guard=guard))
            self.assertEqual(self.finish(), "已完成")
            mouse.mouseDown.assert_called_once()
            api.mouse_event.assert_called_once()

            self.assertIn("提前释放", self.r.notice)

    def test_wait_return_freezes_elapsed(self):
        guard = Mock()
        guard.follow_hit.return_value = None
        self.r.start(replace(ONE, points=(), guard=guard, edge_ms=0, wait_return=True,
                             duration=.04, deadline=time.time()+.15))
        self.assertIn("今日停止时间", self.finish())
        guard.follow_hit.assert_called_with(None)
        self.assertLess(self.r.elapsed, .04)
        self.send.assert_not_called()

    def test_shortcut_release_before_start(self):
        pressed = Mock(side_effect=[True, True, True, False])
        self.r.start(replace(ONE, start_keys_down=pressed, duration=.03))
        self.assertEqual(self.finish(), "已完成")
        self.send.assert_called_once()

    def test_default_modifier_wait_can_stop_without_click(self):
        from core.clicker import deliver
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        with patch.object(win, "user") as api:
            api.GetAsyncKeyState.return_value = 0x8000
            self.r.click = lambda *args: deliver(*args, mouse)
            self.r.start(replace(ONE, duration=.05, deadline=time.time()+.15))
            self.assertIn("今日停止时间", self.finish())
            mouse.click.assert_not_called()
            self.assertLess(self.r.elapsed, .05)

    def test_control_cover_interruptible(self):
        self.r.excluded_window = 55
        self.r.covered = Mock(return_value=True)
        self.r.start(replace(ONE, deadline=time.time()+.1))
        self.assertIn("今日停止时间", self.finish())
        self.send.assert_not_called()

    def test_system_messages(self):
        from core.session_events import SessionEvents, WM_POWERBROADCAST, WM_WTSSESSION_CHANGE
        stop = Mock()
        monitor = SessionEvents(stop)
        self.addCleanup(monitor.close)
        for msg, code in [(WM_WTSSESSION_CHANGE, 7), (WM_WTSSESSION_CHANGE, 2),
                          (WM_WTSSESSION_CHANGE, 4), (WM_POWERBROADCAST, 4)]:
            win.user.SendMessageW(win.w.HWND(monitor.hwnd), msg, code, 0)
        win.user.SendMessageW(win.w.HWND(monitor.hwnd), WM_WTSSESSION_CHANGE, 8, 0)
        self.assertEqual(stop.call_count, 4)
        monitor.close()

    def test_hotkey_thread_close_vs_failure(self):
        with patch.object(win, "user") as api:
            api.PeekMessageW.return_value = 0
            callback = Mock()
            service = win.Hotkeys(Mock(), callback)
            service.close()
            callback.assert_not_called()
            api.PeekMessageW.side_effect = RuntimeError("模拟故障")
            with self.assertRaises(RuntimeError):
                service._listen()
            callback.assert_called_once_with(failed=True)
