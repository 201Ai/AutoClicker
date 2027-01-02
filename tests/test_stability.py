"""Run on Windows with python -m unittest discover -s tests -v.
No mouse input, global hotkey registration or access to user profiles.
"""
import gc
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ui import main_window as ac
from core.runner import Runner, Task, visible
from core.storage import Store, DEFAULT_KEYS
from core import windows_input as win

SCREENS = ((-1920, 0, 0, 1080, 144, 144), (0, 0, 1920, 1080, 96, 96))
POINTS = ((-200, 300), (400, 350))
PLAN = Task(POINTS, 0.05, 1, "right", SCREENS)


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.store = Store(self.folder, "profiles")
        self.original = {
            "A": dict(points=[[1, 2]], interval=0.05, loop_count=0),
            "B": dict(points=[[-200, 300]], interval=1.7, loop_count=3)
        }
        self.raw = json.dumps(self.original).encode()
        self.store.path.write_bytes(self.raw)
        (self.folder / "settings.json").write_text(json.dumps(dict(
            current_profile="B", mode="fixed", f2_hotkey="f7", f4_hotkey="f8")))


class StorageTests(Files):
    def test_upgrade_backup_failure_blocks_start(self):
        root = ac.tk.Tk()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0)
        originals = {path: path.read_bytes() for path in self.folder.glob("*.json")}
        keys = Mock()
        with patch.object(ac.Backups, "save", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "升级前全量备份失败"):
                ac.AutoClickerApp(root, self.folder, keys, Mock())
        keys.assert_not_called()
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)

    def test_migration_and_edits_do_not_create_partial_backups(self):
        data = self.store.load()
        self.store.save(data)
        for i in range(14):
            data["A"]["loop_count"] = i
            self.store.save(data)
        self.assertFalse((self.folder / "backups").exists())
        self.assertEqual(self.store.load()["B"]["points"], [dict(x=-200, y=300, count=1, button="left", interval=1.7, hold=.5)])

    def test_bad_config_cannot_be_overwritten(self):
        self.store.save(self.store.load())
        self.store.path.write_bytes(b"{bad")
        with self.assertRaises(ValueError):
            self.store.load()
        with self.assertRaises(ValueError):
            self.store.save({})
        self.assertEqual(self.store.path.read_bytes(), b"{bad")

    def test_write_failure_and_external_change(self):
        data = self.store.load()
        with patch("core.storage.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.save(data)
        self.assertEqual(self.store.path.read_bytes(), self.raw)
        self.store.path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.store.save(data)
        self.assertEqual(self.store.path.read_bytes(), b"{}")

    def test_invalid_schema(self):
        for bad in (b'[]', b'{"version":99}', b'{"A":{"points":[[1]]}}',
                    b'{"A":{"points":[],"loop_count":0.5}}'):
            with self.assertRaises(ValueError):
                self.store.parse(bad)

    def test_fields(self):
        for x, y in [("", "1"), ("nan", "2"), ("inf", "1"), ("0.04", "1"),
                     ("1", "0.5"), ("1", ""), ("1", "-1"), ("1", "100000")]:
            with self.assertRaises(ValueError):
                ac.parse_fields(x, y, "left")
        self.assertEqual(ac.parse_fields("0.05", "0", "left")["loop_count"], 0)


class RunnerTests(unittest.TestCase):
    def test_cancel_and_restart(self):
        entered = threading.Event()
        blocked = threading.Event()
        def click(*args):
            entered.set()
            blocked.wait(1)
        r = Runner(click, lambda: SCREENS)
        self.assertTrue(r.start(PLAN))
        self.assertTrue(entered.wait(1))
        r.stop()
        self.assertFalse(r.start(PLAN))
        blocked.set()
        r.thread.join(1)
        self.assertEqual(r.finish(), "已手动停止")
        r.start(PLAN)
        r.thread.join(1)
        self.assertEqual(r.finish(), "已完成")

    def test_fixed_and_follow(self):
        for plan, expected in [(PLAN, list(POINTS)), (Task((), .05, 3, "left", SCREENS), [None]*3)]:
            calls = []
            r = Runner(lambda p, b, e: calls.append((p, b)), lambda: SCREENS)
            r.start(plan)
            r.thread.join(1)
            self.assertEqual(r.finish(), "已完成")
            self.assertEqual(calls, [(p, plan.button) for p in expected])

    def test_layout_change(self):
        click = Mock()
        r = Runner(click, lambda: SCREENS[:1])
        r.start(PLAN)
        r.thread.join(1)
        self.assertIn("布局", r.finish())
        click.assert_not_called()
        self.assertTrue(visible((-1920, 0), SCREENS))
        self.assertFalse(visible((1920, 0), SCREENS))

    def test_failsafe(self):
        with patch.object(ac.pyautogui, "moveTo", side_effect=ac.pyautogui.FailSafeException), \
                patch.object(ac.pyautogui, "click") as click, patch.object(ac.win, "user") as user:
            user.GetAsyncKeyState.return_value = 0
            r = Runner(ac.click, lambda: SCREENS)
            r.start(PLAN)
            r.thread.join(1)
            self.assertIn("保护", r.finish())
            click.assert_not_called()

    def test_wait_can_be_interrupted(self):
        signal = threading.Event()
        r = Runner(lambda *a: signal.set(), lambda: SCREENS)
        r.start(Task(POINTS, 9999, 0, "left", SCREENS))
        self.assertTrue(signal.wait(1))
        r.stop("已紧急停止")
        r.thread.join(1)
        self.assertEqual(r.finish(), "已紧急停止")

    def test_compensate_overhead_without_burst(self):
        now = [0.]
        overhead = iter((.01, .1, .01))
        starts = []
        def click(*args):
            starts.append(now[0])
            now[0] += next(overhead)
        def wait(delay):
            now[0] += delay
        r = Runner(click, lambda: SCREENS, lambda: now[0])
        r.event = threading.Event()
        r.task = Task((), .05, 3, "left", SCREENS)
        r.event.wait = wait
        r._loop(r.task, r.event)
        self.assertAlmostEqual(starts[1]-starts[0], .05)
        self.assertAlmostEqual(starts[2]-starts[1], .15)


class HotkeyTests(unittest.TestCase):
    def test_conflict(self):
        with self.assertRaises(ValueError):
            win.check_keys({"a": "shift+ctrl+x", "b": "ctrl+shift+x"})
        with self.assertRaises(ValueError):
            win.key_code("a")

    def test_registration_rollback(self):
        with patch.object(win, "user") as u:
            u.PeekMessageW.return_value = 0
            k = win.Hotkeys(Mock(), Mock())
            try:
                k.configure(DEFAULT_KEYS)
                before = k.bound.copy()
                u.RegisterHotKey.side_effect = [True, False]
                with self.assertRaises(ValueError):
                    k.configure(dict(DEFAULT_KEYS, f2_hotkey="f7", f4_hotkey="f8"))
                self.assertEqual(k.bound, before)
            finally:
                k.close()


class WindowTests(Files):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.collect_ui)
        tray = patch.object(ac, "Tray")
        tray.start()
        self.addCleanup(tray.stop)
        self.root = ac.tk.Tk()
        self.root.attributes("-alpha", 0)
        self.addCleanup(self.cleanup)
        patcher = patch.object(win, "monitors", return_value=SCREENS)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.keys = Mock()
        self.keys.configure.return_value = 1
        self.click = Mock()
        self.app = ac.AutoClickerApp(self.root, self.folder, Mock(return_value=self.keys), self.click)
        self.root.update()

    def cleanup(self):
        if not self.app.closing:
            self.app.runner.stop()
            self.root.after_cancel(self.app.poll_id)
            self.app.pin.close()
            self.root.destroy()

    def collect_ui(self):
        self.gui = self.app = self.root = self.keys = self.click = None
        gc.collect()

    def test_restore_and_follow(self):
        a = self.app
        self.assertEqual(self.store.path.read_bytes(), self.raw)
        self.assertEqual(a.current, "B")
        self.assertEqual(a.loop_var.get(), "3")
        self.assertIn("F8", a.start_btn.cget("text"))
        a.mode_follow_rb.invoke()
        self.assertNotIn("f2_hotkey", self.keys.configure.call_args.args[0])
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        self.assertEqual(a.loop_var.get(), "0")
        a.loop_var.set("4")
        a.click_type_var.set("right")
        a.mode_fixed_rb.invoke()
        self.assertEqual(a.loop_var.get(), "3")
        self.assertEqual(a.settings["follow"]["button"], "right")
        self.assertEqual(a.settings["follow"]["loop_count"], 0)
        self.assertFalse(a.loop_spin.instate(["disabled"]))
        self.assertEqual(a.click_type_var.get(), "left")

    def test_minimize_and_restore(self):
        a = self.app
        a._toggle()
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        self.root.iconify()
        self.root.update()
        self.assertTrue(a.minimized)
        self.assertEqual(list(self.keys.configure.call_args.args[0]), ["panic_hotkey"])
        self.root.after(90, self.root.quit)
        self.root.mainloop()
        self.root.deiconify()
        self.root.update()
        self.assertFalse(a.runner.busy)
        self.assertIn("启动", a.start_btn.cget("text"))

    def test_invalid_input_and_exit(self):
        a = self.app
        a.loop_var.set("0.5")
        a._toggle()
        self.assertFalse(a.runner.busy)
        self.assertEqual(a.loop_var.get(), "3")
        a._toggle()
        a.interval_var.set("")
        a._on_close()
        if a.runner.busy:
            self.root.mainloop()
        self.assertFalse(a.runner.busy)
        self.assertEqual(self.store.load()["B"]["interval"], 1.7)

    def test_stale_event_cannot_stop_new_run(self):
        a = self.app
        a._toggle()
        self.root.after_cancel(a.poll_id)
        a.events.put((a.revision, "f4_hotkey", a.runner.started_at - .01))
        a._poll()
        self.assertFalse(a.runner.event.is_set())
        a.runner.stop()

    def test_rebind_failure_is_not_manual(self):
        a = self.app
        a._toggle()
        a.hotkeys.configure.side_effect = [ValueError("可选键冲突"), 2]
        self.assertTrue(a._bind())
        self.assertEqual(set(a.hotkeys.configure.call_args.args[0]), {"f4_hotkey", "panic_hotkey"})
        self.assertFalse(a.runner.event.is_set())
        self.assertTrue(a.key_warning)
        a.hotkeys.configure.side_effect = [ValueError("模拟冲突"), ValueError("核心键冲突"), 3]
        self.assertFalse(a._bind())
        a.runner.thread.join(1)
        self.assertIn("热键注册失败", a.runner.finish())
        self.assertEqual(a.runner.kind.sound, "异常提示音")

    def test_rapid_toggle_does_not_ignore_stop_or_restart(self):
        a = self.app
        for _ in range(3):
            a.events.put((1, "f4_hotkey", time.monotonic()))
        self.root.after(100, self.root.quit)
        self.root.mainloop()
        self.assertFalse(a.runner.busy)
        self.assertLessEqual(self.click.call_count, 1)

    def test_shutdown_during_write_error(self):
        a = self.app
        a._toggle()
        with patch.object(a.profile_store, "save", side_effect=PermissionError), \
                patch.object(ac.messagebox, "showwarning") as warning, self.assertLogs(level="WARNING"):
            a._on_close()
            if a.runner.busy:
                self.root.mainloop()
        self.assertFalse(a.runner.busy)
        warning.assert_called_once()

    def test_saved_keys_and_buttons(self):
        a = self.app
        a.apply_preferences(dict(f2_hotkey="f9", f4_hotkey="f10"))
        data = a.settings_store.load()
        self.assertEqual((data["f2_hotkey"], data["f4_hotkey"]), ("f9", "f10"))
        a.click_type_var.set("right")
        a.profile_var.set("A")
        a._select()
        self.assertEqual(self.store.load()["B"]["button"], "right")

    def test_layout_prompt_and_invalid_point(self):
        a = self.app
        a._target()["layout"] = []
        with patch.object(a, "_dialog", return_value=False):
            a._toggle()
        self.assertFalse(a.runner.busy)
        a._target()["points"] = [[-9999, 0]]
        a._toggle()
        self.assertFalse(a.runner.busy)
        self.click.assert_not_called()
