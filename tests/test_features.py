"""Feature tests use simulated input and temporary data only."""
import gc
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import auto_clicker as ac
from runner import Runner, Task, Step, Halt
from point_editor import fmt, seconds, reorder
from storage import point, limits, decode
import target_window as tw

LAYOUT = ((-1920, 0, 0, 1080, 144, 144), (0, 0, 1920, 1080, 96, 96))


class TestOptions(unittest.TestCase):
    def test_conversion(self):
        for n in (.05, .1275, 1, 9999):
            self.assertEqual(seconds(fmt(n, "毫秒"), "毫秒"), n)
        self.assertEqual(fmt(.05, "毫秒"), "50")

    def test_order(self):
        self.assertEqual(reorder(list("abcde"), [1, 3], 5), (list("acebd"), [3, 4]))
        self.assertEqual(reorder(list("abcd"), [2, 3], 0), (list("cdab"), [0, 1]))

    def test_invalid(self):
        for mapping in (dict(count=0), dict(interval=.002), dict(hold=-1), dict(button="unknown")):
            with self.assertRaises(ValueError):
                point(dict(x=-999, y=10, **mapping))
        for mapping in (dict(delay=-1), dict(duration=float("inf")), dict(max_clicks=.5), dict(until="24:01")):
            with self.assertRaises(ValueError):
                limits(mapping)

    def test_migrate_v2(self):
        doc = dict(version=2, profiles={"abc":dict(points=[[-1920, 4]], button="right", loop_count=7)})
        record = decode("profiles", doc)["abc"]
        self.assertEqual(record["points"][0]["count"], 1)
        self.assertEqual(record["points"][0]["x"], -1920)
        self.assertEqual(record["loop_count"], 7)
        self.assertEqual(record["button"], "right")


class TestTasks(unittest.TestCase):
    def setUp(self):
        self.clicks = []
        self.runner = Runner(lambda p, b, e: self.clicks.append((p, b)), lambda: LAYOUT)
        self.addCleanup(self.runner.stop)

    def start(self, steps=(), **kw):
        self.runner.start(Task(steps, .05, 0, "left", LAYOUT, **kw))

    def finish(self):
        self.runner.thread.join(2)
        self.assertFalse(self.runner.thread.is_alive())
        return self.runner.finish()

    def test_double_repetitions_and_cap(self):
        self.start((Step((-22, 8), .05, "right", 2), Step((23, 1), .05, "double", 2)), max_clicks=5)
        self.assertIn("上限", self.finish())
        self.assertEqual(self.clicks, [((-22, 8), "right")]*2 + [((23, 1), "left")]*3)

    def test_stop_countdown_never_clicks(self):
        self.start(delay=.22, max_clicks=1)
        self.runner.stop()
        self.assertEqual(self.finish(), "已手动停止")
        self.assertFalse(self.clicks)

    def test_stop_then_restart_at_first_point(self):
        steps = (Step((1, 1), .5, "left"), Step((2, 2), .05, "middle"))
        self.start(steps)
        time.sleep(.10)
        self.runner.stop()
        self.finish()
        self.start(steps, max_clicks=1)
        self.finish()
        self.assertEqual(self.clicks, [((1, 1), "left")]*2)

    def test_absolute_deadline_during_delay(self):
        self.start(delay=20, deadline=time.time()+.12)
        self.assertIn("指定时间", self.finish())
        self.assertFalse(self.clicks)

    def test_duration(self):
        self.start((Step((5, 5), 20, "right"),), duration=.1)
        self.assertIn("时长", self.finish())
        self.assertEqual(len(self.clicks), 1)

    def test_obstruction_ends_task(self):
        guard = Mock()
        guard.resolve.side_effect = Halt("被遮挡")
        self.start((Step((-100, 5), .05, "middle"),), guard=guard, max_clicks=1)
        self.assertIn("停止", self.finish())
        self.assertFalse(self.clicks)
        self.assertFalse(self.runner.busy)

    def test_focus_loss_during_wait(self):
        guard = Mock()
        guard.resolve.return_value = (5, 5)
        self.start((Step((5, 5), 10, "left"),), guard=guard)
        time.sleep(.1)
        guard.check_focus.side_effect = Halt("目标窗口失焦")
        self.assertIn("失焦", self.finish())
        self.assertEqual(len(self.clicks), 1)

    def test_close_during_countdown(self):
        guard = Mock()
        self.start(delay=5, guard=guard)
        guard.alive.side_effect = Halt("已关闭")
        self.assertEqual(self.finish(), "已关闭")

    def test_pointer_movement_ends_wait_before_next_click(self):
        with patch.object(ac, "pyautogui") as mouse, patch.object(ac.win, "user") as user, \
                patch.object(tw, "user") as desktop:
            user.GetAsyncKeyState.return_value = 0
            desktop.GetForegroundWindow.return_value = 12
            coords = [12, 30]
            def cursor(ptr):
                ptr._obj.x, ptr._obj.y = coords
                return 1
            desktop.GetCursorPos.side_effect = cursor
            mouse.position.return_value = (12, 30)
            mouse.FailSafeException = RuntimeError
            self.runner.click = ac.click
            self.start((Step((12, 30), 5, "left"),))
            time.sleep(.1)
            coords[0] += 1
            self.assertIn("鼠标移动", self.finish())
            mouse.click.assert_called_once()
            self.assertFalse(self.runner.busy)

    def test_hold_releases_on_exception(self):
        with patch.object(ac.win, "user") as user, patch.object(ac, "pyautogui") as mouse:
            user.GetAsyncKeyState.return_value = 0
            mouse.FailSafeException = RuntimeError
            token = Mock(hold=.25)
            token.is_set.return_value = False
            token.wait.side_effect = Halt("停止")
            with self.assertRaises(Halt):
                ac.click(None, "hold", token)
            mouse.mouseDown.assert_called_once()
            user.mouse_event.assert_called_once_with(4, 0, 0, 0, 0)


class TestTarget(unittest.TestCase):
    def test_external_movement_and_focus(self):
        with patch.object(tw, "user") as user:
            user.GetForegroundWindow.return_value = 33
            user.GetCursorPos.return_value = True  # reports (0, 0)
            with self.assertRaisesRegex(Halt, "鼠标移动"):
                tw.InputCheck((-123, 13), False)()
            follow = tw.InputCheck(None, False)
            follow()
            user.GetForegroundWindow.return_value = 35
            with self.assertRaisesRegex(Halt, "失焦"):
                follow()

    def test_guard(self):
        with patch.object(tw, "pid", return_value=10) as proc, patch.object(tw, "user") as user, \
                patch.object(tw, "geometry", return_value=((-1400, 150), (800, 600, 144))) as geo:
            target = tw.Target(11, "example")
            user.GetForegroundWindow.return_value = 11
            user.GetAncestor.return_value = 11
            geo.return_value = ((100, 200), (800, 600, 144))
            xy = target.resolve((-1300, 250))
            self.assertEqual(xy, (200, 300))
            self.assertEqual(target.translate(xy, to_base=True), (-1300, 250))
            target.confirm(xy)
            user.GetAncestor.return_value = 12
            with self.assertRaises(Halt):
                target.confirm(xy)
            user.GetForegroundWindow.return_value = 12
            with self.assertRaises(Halt):
                target.check_focus()
            user.GetForegroundWindow.return_value = 11
            geo.return_value = ((100, 200), (800, 600, 96))
            with self.assertRaises(Halt):
                target.check_focus()
            proc.return_value = 9
            with self.assertRaises(Halt):
                target.alive()


class TestUI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name)
        (self.d / "profiles.json").write_text(json.dumps({"A": dict(points=[[2,3], [4,5]], interval=.05,
             hotkey="ctrl+1"), "B": dict(points=[[-300, 9]], hotkey="ctrl+2")}))
        self.addCleanup(self.collect_ui)
        self.root = ac.tk.Tk()
        self.root.attributes("-alpha", 0)
        self.click = Mock()
        self.gui = ac.AutoClickerApp(self.root, self.d, Mock(), self.click)
        self.root.update()
        self.addCleanup(self.gui._on_close)

    def collect_ui(self):
        self.gui = self.app = self.root = self.keys = self.click = None
        gc.collect()

    def test_copy_rename_edit(self):
        a = self.gui
        with patch.object(a, "_dialog", side_effect=["Copy", "New"]):
            a._profile("copy")
            a._profile("rename")
        self.assertNotIn("hotkey", a._target())
        self.assertEqual(a.current, "New")
        a.tree.selection_set("0")
        a._edit("copy")
        a._edit("paste")
        self.assertEqual(len(a._target()["points"]), 3)
        a._edit("undo")
        a.tree.selection_set("1")
        a._edit("up")
        self.assertEqual(a._target()["points"][0]["x"], 4)
        self.assertEqual(a.profiles["A"]["points"][0]["x"], 2)

    def test_shortcut_only_switch(self):
        a = self.gui
        a.events.put((a.revision, "switch:B", time.monotonic()))
        self.root.after(80, self.root.quit)
        self.root.mainloop()
        self.assertEqual(a.current, "B")
        self.assertFalse(a.runner.busy)
        self.click.assert_not_called()

    def test_single_and_round(self):
        a = self.gui
        a.tree.selection_set("1")
        a._toggle("single")
        self.root.after(160, self.root.quit)
        self.root.mainloop()
        self.assertEqual(self.click.call_count, 1)
        self.assertEqual(self.click.call_args.args[0], (4,5))
        a._toggle("round")
        self.root.after(200, self.root.quit)
        self.root.mainloop()
        self.assertEqual(self.click.call_count, 3)
        self.assertEqual(a._target()["loop_count"], 0)

    def test_units_and_follow(self):
        a = self.gui
        a.units.set("毫秒")
        a._convert()
        self.assertEqual(a.interval_var.get(), "50")
        a.mode_follow_rb.invoke()
        self.assertEqual(a.interval_var.get(), "500")
        self.assertEqual(a._read_fields()["interval"], .5)

    def test_shortcut_label_and_clear(self):
        a = self.gui
        self.assertEqual(a.shortcut.cget("text"), "Ctrl+1")
        with patch.object(a, "_dialog", side_effect=["", "alt+8"]):
            a.shortcut.invoke()
            self.assertEqual(a.shortcut.cget("text"), "点击添加热键")
            a.shortcut.invoke()
        self.assertEqual(a.shortcut.cget("text"), "Alt+8")
        self.assertIs(a.shortcut.master, a.profile_cb.master)
        self.assertIsNot(a.shortcut.master, a.key_buttons["f4_hotkey"].master)
        self.assertEqual(a.shortcut.winfo_class(), a.key_buttons["f4_hotkey"].winfo_class())

    def test_hold_field_follows_single_and_multiple_actions(self):
        a = self.gui
        for rows, enabled in [([point([1, 2])], False),
                              ([point(dict(x=1, y=1, button="hold"))]*2, True),
                              ([point([1, 2]), point(dict(x=1, y=1, button="hold"))], False)]:
            states = []
            def inspect():
                form = next(w for w in self.root.winfo_children() if isinstance(w, ac.PointForm))
                states.append(not form.hold_entry.instate(["disabled"]))
                form.action.set("左键长按")
                states.append(not form.hold_entry.instate(["disabled"]))
                form.hold.set("1.25")
                form.action.set("左键双击")
                states.append(not form.hold_entry.instate(["disabled"]))
                form.ok()
            self.root.after(40, inspect)
            result = ac.PointForm(self.root, rows, "秒", a._position).result
            self.assertEqual(states, [enabled, True, False])
            self.assertEqual(result[0]["hold"], .5)

    def test_startup_timer_and_manual_reset(self):
        a = self.gui
        files, stale = a.backups.scan()
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].name.startswith("auto-"))
        self.assertFalse(stale)
        saved = a.backups.read(files[0])
        self.assertEqual(saved["profiles"], a.profiles)
        self.assertEqual(saved["settings"], a._settings())
        start = a.backups.last_backup
        self.assertEqual(ac.AUTO_BACKUP_INTERVAL_SECONDS, 1800)
        with patch("time.monotonic", return_value=start + 1799) as clock:
            a._auto_backup()
            self.assertEqual(a.backups.scan()[0], files)
            a._save_backup()
            self.assertEqual(a.backups.last_backup, start + 1799)
            clock.return_value += 1799
            a._auto_backup()
            self.assertEqual(len(a.backups.scan()[0]), 2)
            a.loop_var.set("19")
            clock.return_value += 1
            a._auto_backup()
            a._auto_backup()
            files, _ = a.backups.scan()
            self.assertEqual(len(files), 3)
            self.assertEqual(a.backups.read(files[0])["profiles"]["A"]["loop_count"], 19)
            clock.return_value += 3601
            a.loop_var.set("")
            a._auto_backup()
            a._auto_backup()
            files, _ = a.backups.scan()
            self.assertEqual(len(files), 4)
            self.assertEqual(a.backups.read(files[0])["profiles"], a.profiles)
            self.assertEqual(a.loop_var.get(), "")

    def test_poll_creates_one_scheduled_backup_while_running(self):
        a = self.gui
        a.profiles["A"]["delay"] = 10
        a._toggle()
        self.assertTrue(a.runner.busy)
        a.backups.last_backup -= ac.AUTO_BACKUP_INTERVAL_SECONDS + 1
        self.root.after(100, self.root.quit)
        self.root.mainloop()
        self.assertEqual(len(a.backups.scan()[0]), 2)
        self.assertTrue(a.runner.busy)
        a.runner.stop()
        a.runner.thread.join(1)
        a.runner.finish()
        self.click.assert_not_called()

    def test_auto_failure_throttled_and_success_reschedules(self):
        a = self.gui
        start = a.backups.last_backup
        with patch("time.monotonic", return_value=start + 1800) as clock:
            with patch.object(a.backups, "save", side_effect=PermissionError) as save:
                with self.assertLogs(level="WARNING"):
                    a._auto_backup()
                a._auto_backup()
                self.assertEqual(save.call_count, 1)
                self.assertEqual(a.backups.last_backup, start)
            clock.return_value += ac.AUTO_BACKUP_RETRY_SECONDS
            a._auto_backup()
            self.assertEqual(a.backups.last_backup, clock.return_value)

    def test_startup_recovery_requires_confirmation_and_replaces_pair(self):
        a = self.gui
        a.settings_store.save({"mode": "follow", "unit": "毫秒"})
        a.profile_store.path.write_bytes(b"broken")
        with patch.object(ac.messagebox, "askyesno", side_effect=[False, True]) as confirm:
            with self.assertLogs(level="WARNING"):
                with self.assertRaises(ValueError):
                    a._load()
                self.assertEqual(a.profile_store.path.read_bytes(), b"broken")
                self.assertEqual(a.settings_store.load()["mode"], "follow")
                profiles, settings = a._load()
            self.assertEqual(confirm.call_count, 2)
        self.assertEqual(profiles, a.profiles)
        self.assertEqual(settings["mode"], "fixed")
        self.assertEqual(a.settings_store.load(), settings)
        self.assertEqual(a.profile_store.load(), profiles)
        self.assertEqual(len(list(a.backups.directory.iterdir())), 1)

    def test_restore_automatic_follow_snapshot(self):
        a = self.gui
        a.mode_var.set("follow")
        a._change_mode()
        a.units.set("毫秒")
        a._convert()
        a.interval_var.set("300")
        a.marker_color, a.radius, a.arrows, a.coords = "绿色", 36, False, False
        a._snapshot(manual=False)
        path = a.backups.scan()[0][0]
        a.mode_var.set("fixed")
        a._change_mode()
        a.profiles.pop("B")
        a.marker_color, a.radius, a.arrows, a.coords = "蓝色", 21, True, True
        with patch.object(a, "_dialog", return_value=path):
            a._restore_backup()
        self.assertEqual(a.mode, "follow")
        self.assertIn("B", a.profiles)
        self.assertEqual(a.interval_var.get(), "300")
        self.assertEqual(a.unit, "毫秒")
        self.assertEqual((a.marker_color, a.radius, a.arrows, a.coords), ("绿色", 36, False, False))
        self.assertTrue(a.shortcut.instate(["disabled"]))
        self.assertFalse(a.runner.busy)

    def test_manual_snapshot_includes_pending_edits_and_settings(self):
        a = self.gui
        a.loop_var.set("14")
        a.topmost.set(False)
        a._save_backup()
        snapshot = a.backups.scan()[0][0]
        a.loop_var.set("3")
        a.topmost.set(True)
        with patch.object(a, "_dialog", return_value=snapshot):
            a._restore_backup()
        self.assertEqual(a.loop_var.get(), "14")
        self.assertFalse(a.topmost.get())
        self.assertFalse(a.runner.busy)

    def test_backup_cleanup_and_restore_confirmations(self):
        a = self.gui
        old = a.backups.scan()[0][0]
        a._save_backup()
        manual = a.backups.scan()[0][0]
        os.utime(old, (1, 1))
        results = []

        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.BackupDialog))
            try:
                with patch.object(dlg, "_confirm", side_effect=[False, True, False, True]):
                    dlg.cleanup()
                    results.append(old.exists())
                    dlg.cleanup()
                    results.append(old.exists())
                    dlg.tree.selection_set(dlg.tree.get_children()[0])
                    results.append(dlg.validate())
                    results.append(dlg.validate())
                    results.append(dlg.result == manual)
            finally:
                dlg.cancel()
        self.root.after(50, inspect)
        a._restore_backup()
        self.assertEqual(results, [True, False, False, True, True])
        self.assertTrue(manual.exists())

    def test_backup_dialog_confirmations(self):
        a = self.gui
        a._save_backup()
        state = []
        def inspect():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, ac.BackupDialog))
            dialog.tree.selection_set(dialog.tree.get_children()[0])
            with patch.object(dialog, "_confirm", side_effect=[False, True]):
                dialog.delete_selected()
                state.append(len(dialog.files))
                dialog.delete_selected()
                state.append(len(dialog.files))
            dialog.cancel()
        self.root.after(50, inspect)
        a._restore_backup()
        self.assertEqual(state, [2, 1])
