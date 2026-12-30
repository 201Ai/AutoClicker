"""Safety waits, end reasons and sequencing with synthetic input."""
from dataclasses import replace
import unittest
import time
import tempfile
from unittest.mock import Mock, patch

from core.runner import Runner, End, Entry, Task, Halt, RetryBeforeSend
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

    def test_previous_item_check_does_not_leak(self):
        def first(*args):
            def verify():
                if self.r.stage.endswith("等待"):
                    raise Halt("上一项残留")
            self.r.check_input = verify
        self.send.side_effect = first
        self.r.start_sequence([Entry("A", ONE), Entry("等待", replace(ONE, points=()), .04, True)], 1)
        self.assertEqual(self.finish(), "已完成")
        self.assertEqual(self.r.kind, End.COMPLETE)

    def test_item_seconds_cannot_override_limit(self):
        now = [0.]
        self.r.clock = lambda: now[0]
        self.send.side_effect = lambda *_: now.__setitem__(0, 1.1)
        first = Entry("A", replace(ONE, loop_count=0, max_clicks=1), 1)
        self.r.start_sequence([first, Entry("B", ONE)], 2)
        self.assertIn("累计点击", self.finish())
        self.assertEqual(self.r.kind, End.LIMIT)
        self.send.assert_called_once()

    def test_late_stop_and_single_finish(self):
        self.r.start(ONE)
        self.r.thread.join(1)
        self.r.stop()
        self.assertEqual(self.finish(), "已完成")
        self.assertIsNone(self.r.finish())
        self.assertEqual(self.r.count, 1)

    def test_pause_then_stop_cleans_up(self):
        self.r.start_sequence([Entry("等待", replace(ONE, points=()), 5, True)], 1)
        self.r.paused.set()
        self.r.stop("已紧急停止", End.EMERGENCY)
        self.r.stop()
        self.assertEqual(self.finish(), "已紧急停止")
        self.assertEqual(self.r.kind.sound, "异常提示音")
        self.assertFalse(self.r.paused.is_set())
        self.assertEqual((self.r.item_seconds, self.r.stage, self.r.check_input), (0, "", None))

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

    def test_recheck_respects_stop_and_duration(self):
        guard = Mock()
        guard.resolve.return_value = (10, 10)
        guard.confirm.side_effect = RetryBeforeSend("遮挡")
        self.r.start(replace(ONE, guard=guard, duration=.06))
        self.assertIn("运行时间", self.finish())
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

    def test_settings_validation_and_backup(self):
        from core.storage import Store, Backups, decode
        settings = decode("settings", {})
        self.assertEqual((settings["move_px"], settings["edge_px"], settings["edge_ms"]), (20, 16, 500))
        self.assertTrue(settings["stop_on_focus"] and settings["stop_on_move"])
        self.assertFalse(settings["pause_hotkey"])
        for key, bad in [("move_px", 0), ("move_px", 51), ("edge_px", 201), ("edge_ms", 5001),
                         ("edge_ms", -1), ("stop_on_move", 1), ("stop_on_focus", None)]:
            with self.assertRaises(ValueError):
                decode("settings", {key: bad})
        with tempfile.TemporaryDirectory() as d:
            saved = dict(settings, move_px=50, edge_px=200, edge_ms=5000, stop_on_move=False,
                         stop_on_focus=False, pause_hotkey="ctrl+f7")
            stores = {k: Store(d, k) for k in ("profiles", "settings")}
            for store in stores.values():
                store.load()
            backups = Backups(d)
            path = backups.save({}, saved, manual=True)
            backups.restore(backups.read(path), stores)
            self.assertEqual(stores["settings"].load(), saved)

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

    def test_pause_rechecks_foreground_before_resume(self):
        check = Mock()
        check.can_resume.return_value = False
        self.send.side_effect = lambda *_: setattr(self.r, "check_input", check)
        self.r.start_sequence([Entry("A", replace(ONE, loop_count=2, interval=.3))], 1)
        until = time.monotonic() + 1
        while self.r.check_input is None and time.monotonic() < until:
            time.sleep(.005)
        self.r.toggle_pause()
        self.assertTrue(self.r.pause_ready.wait(1))
        check.reset_mock()
        self.r.toggle_pause()
        time.sleep(.08)
        self.assertTrue(self.r.paused.is_set())
        self.assertIn("原窗口", self.r.resume_notice)
        check.assert_not_called()
        check.can_resume.return_value = True
        self.r.toggle_pause()
        self.assertEqual(self.finish(), "已完成")
        self.assertEqual(self.send.call_count, 2)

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
        event = Mock(pause_time=0)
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
