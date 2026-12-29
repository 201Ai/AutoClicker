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
    def test_seconds_and_old_display_unit(self):
        for n in (.05, .1275, 1, 9999):
            self.assertEqual(seconds(fmt(n)), n)
        old = decode("settings", dict(unit="毫秒", follow=dict(interval=.25, loop_count=8)))
        self.assertEqual(old["follow"]["interval"], .25)
        self.assertEqual(old["follow"]["loop_count"], 0)
        self.assertEqual((old["marker_opacity"], old["radius"]), (100, 21))
        self.assertNotIn("unit", old)
        for key, bad in (("marker_opacity", -1), ("marker_opacity", 101), ("marker_opacity", .5),
                         ("radius", 14), ("radius", 37), ("radius", True)):
            with self.assertRaises(ValueError):
                decode("settings", {key: bad})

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
        self.assertIn("累计点击次数", self.finish())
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
        self.assertIn("今日停止时间", self.finish())
        self.assertFalse(self.clicks)

    def test_follow_edge_reentry(self):
        guard = Mock()
        guard.follow_hit.side_effect = [None, None] + [(12, (100, 200))] * 4
        self.start(guard=guard, max_clicks=1)
        self.assertIn("累计点击次数", self.finish())
        self.assertEqual(self.clicks, [(None, "left")])

    def test_follow_edge_timeout(self):
        guard = Mock()
        guard.follow_hit.return_value = None
        self.start(guard=guard)
        self.assertIn("持续越界", self.finish())
        self.assertFalse(self.clicks)

    def test_focus_loss_during_grace(self):
        guard = Mock()
        guard.follow_hit.side_effect = [None, Halt("目标窗口失焦")]
        self.start(guard=guard)
        self.assertIn("失焦", self.finish())
        self.assertFalse(self.clicks)

    def test_release_before_first_click_and_during_delay(self):
        self.start(released=lambda: True)
        self.assertIn("已松开", self.finish())
        self.assertEqual(self.clicks, [])
        self.start(released=lambda: bool(self.clicks))
        self.assertIn("已松开", self.finish())
        self.assertEqual(len(self.clicks), 1)

    def test_duration(self):
        self.start((Step((5, 5), 20, "right"),), duration=.1)
        self.assertIn("运行时间", self.finish())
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
            time.sleep(.08)
            self.assertTrue(self.runner.thread.is_alive())
            coords[0] += tw.MOUSE_STOP_RADIUS_PX
            self.assertIn("鼠标移动", self.finish())
            mouse.click.assert_called_once()
            self.assertFalse(self.runner.busy)

    def test_hold_releases_on_exception(self):
        with patch.object(ac.win, "user") as user, patch.object(ac, "pyautogui") as mouse:
            user.GetAsyncKeyState.return_value = 0
            mouse.FailSafeException = RuntimeError
            token = Mock(hold=.25, excluded_window=None)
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
            tw.InputCheck((4, 0), False)()
            with self.assertRaisesRegex(Halt, "鼠标移动"):
                tw.InputCheck((3, 3), False)()
            with self.assertRaisesRegex(Halt, "鼠标移动"):
                tw.InputCheck((-123, 13), False)()
            follow = tw.InputCheck(None, False)
            follow()
            user.GetForegroundWindow.return_value = 35
            with self.assertRaisesRegex(Halt, "失焦"):
                follow()

    def test_compat_delivery_and_partial_failure(self):
        with patch.object(tw, "user") as user:
            def send(n, events, size):
                self.assertEqual(n, 2)
                self.assertEqual(size, 40 if tw.c.sizeof(tw.c.c_void_p) == 8 else 28)
                self.assertEqual([e.mouse.flags for e in events], [8, 16])
                return n
            user.SendInput.side_effect = send
            tw.send_mouse_pair("right")
            user.SendInput.reset_mock()
            user.SendInput.side_effect = [1, 1]
            with self.assertRaisesRegex(Halt, "已释放"):
                tw.send_mouse_pair("left")
            self.assertEqual([c.args[0] for c in user.SendInput.call_args_list], [2, 1])
            user.SendInput.side_effect = [0]
            with self.assertRaisesRegex(Halt, "系统未接受"):
                tw.send_mouse_pair("left")
            user.PostMessageW.assert_not_called()

    def test_compat_guard_rechecks_before_input(self):
        target = object.__new__(tw.Target)
        target.hwnd = 11
        hit = (12, (55, 50))
        def gui(_, info):
            info._obj.active = 11
            return True
        def bounds(_, rect):
            rect._obj.right = rect._obj.bottom = 100
            return True
        with patch.object(tw, "user") as user, patch.object(tw, "cursor_position", return_value=hit[1]):
            user.GetClientRect.side_effect = bounds
            user.GetGUIThreadInfo.side_effect = gui
            user.GetAsyncKeyState.return_value = 0
            user.SendInput.return_value = 2
            target.follow_hit = Mock(return_value=None)
            self.assertFalse(target.click_client(hit, "left", compat=True))
            user.SendInput.assert_not_called()
            target.follow_hit.return_value = hit
            user.GetAsyncKeyState.return_value = 32768
            with self.assertRaises(Halt):
                target.click_client(hit, "left", compat=True)
            user.SendInput.assert_not_called()
            user.GetAsyncKeyState.return_value = 0
            self.assertTrue(target.click_client(hit, "left", compat=True))
            user.SendInput.assert_called_once()
            user.PostMessageW.assert_not_called()
            self.assertTrue(target.click_client(hit, "left"))
            self.assertEqual(user.PostMessageW.call_count, 2)
            user.SendInput.assert_called_once()

    def test_follow_bounds_and_obstruction(self):
        with patch.object(tw, "pid", return_value=10), patch.object(tw, "user") as user, \
                patch.object(tw, "geometry", return_value=((100, 200), (100, 100, 96))), \
                patch.object(tw, "cursor_position") as cursor:
            target = tw.Target(11, "demo")
            user.GetForegroundWindow.return_value = user.GetAncestor.return_value = 11
            user.WindowFromPoint.return_value = 12
            cursor.return_value = (199, 299)
            hit = target.follow_hit()
            self.assertEqual(hit, (12, (199, 299)))
            def bounds(_, rect):
                rect._obj.right = rect._obj.bottom = 400
                return True
            user.GetClientRect.side_effect = bounds
            for xy in [(94, 200), (205, 299), (100, 194), (199, 305)]:
                cursor.return_value = xy
                self.assertIsNone(target.follow_hit())
                self.assertFalse(target.click_client(hit, "left"))
            user.PostMessageW.assert_not_called()
            for xy in [(93, 200), (206, 299), (204, 304)]:
                cursor.return_value = xy
                with self.assertRaisesRegex(Halt, "越界"):
                    target.follow_hit()
            cursor.return_value = (199, 299)
            user.GetAncestor.return_value = 13
            with self.assertRaisesRegex(Halt, "遮挡"):
                target.click_client(hit, "right")
            user.PostMessageW.assert_not_called()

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

    def test_compact_preserves_rules_and_layout(self):
        a = self.gui
        a.rule_vars["max_clicks"].set("9")
        before = a.content.pack_slaves()
        a._view()
        self.root.update()
        self.assertIn("累计点击 9", a.digest.cget("text"))
        self.assertFalse(a.interval_spin.winfo_ismapped())
        a._view()
        self.root.update()
        self.assertEqual(before, a.content.pack_slaves())
        self.assertEqual(a.rule_vars["max_clicks"].get(), "9")

    def test_compact_switch_back_fits_controls(self):
        a = self.gui
        a.mode_follow_rb.invoke()
        a._view()
        self.root.update()
        self.assertFalse(a.profile_cb.winfo_ismapped())
        a.mode_fixed_rb.invoke()
        self.root.update()
        self.assertTrue(a.profile_cb.winfo_ismapped())
        self.assertLessEqual(a.compact_hint.winfo_rooty() + a.compact_hint.winfo_height(),
                             self.root.winfo_rooty() + self.root.winfo_height())
        self.assertFalse(a.point_tools.winfo_ismapped())

    def test_centering_on_negative_monitor(self):
        area = (-2560, 0, 0, 1380)
        self.assertEqual(ac.win.centered((-1800, 100, -1000, 700), (400, 80), area), (-1600, 360))
        self.assertEqual(ac.win.centered((-260, 1300, 0, 1380), (500, 420), area), (-500, 960))

    def test_mini_can_run_and_expand(self):
        a = self.gui
        bounds = ac.win.frame_rect(self.root)
        a._collapse()
        self.root.update()
        self.assertTrue(a.mini.winfo_viewable())
        left, top, right, bottom = ac.win.frame_rect(a.mini)
        expected = ac.win.centered(bounds, (right-left, bottom-top), ac.win.work_area(bounds))
        self.assertEqual((left, top), expected)
        self.assertFalse(a.minimized)
        a.mini.move(left+120, top+45)
        moved = ac.win.frame_rect(a.mini)
        a._toggle()
        self.assertTrue(a.runner.busy)
        a._toggle()
        a._expand()
        self.root.update()
        self.assertIsNone(a.mini)
        left, top, right, bottom = ac.win.frame_rect(self.root)
        expected = ac.win.centered(moved, (right-left, bottom-top), ac.win.work_area(moved))
        self.assertEqual((left, top), expected)

    def test_manager_immediate_favorite_and_delete(self):
        a = self.gui
        results = []
        def inspect():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            try:
                dialog.favorite_btn.invoke()
                results.append(dialog.favorite_btn.cget("text"))
                results.append(a.profile_store.load()["A"]["favorite"])
                dialog.tree.selection_set(["A", "B"])
                dialog.selection_changed()
                results.append(dialog.favorite_btn.cget("text"))
                dialog.favorite_btn.invoke()
                results.append(all(p["favorite"] for p in a.profile_store.load().values()))
                dialog.tree.selection_set("A")
                dialog.selection_changed()
                with patch("profiles_ui.messagebox.askyesno", side_effect=[False, True]):
                    dialog.delete_btn.invoke()
                    results.append("A" in dialog.profiles)
                    dialog.delete_btn.invoke()
            finally:
                dialog.destroy()
        self.root.after(150, inspect)
        a._manage()
        self.assertEqual(results, ["取消收藏", True, "收藏", True, True])
        self.assertEqual(a.current, "B")
        self.assertEqual(tuple(a.profile_cb.cget("values")), ("B",))
        self.assertNotIn("A", a.profile_store.load())

    def test_profile_exchange_conflicts(self):
        from profiles_ui import merge_profiles
        source = self.gui.profiles
        merged = merge_profiles(source, source, lambda name: False)
        self.assertEqual(len(merged), 4)
        self.assertEqual(merged["A (2)"]["hotkey"], "")
        self.assertEqual(source["A"]["hotkey"], "ctrl+1")
        self.assertEqual(merge_profiles(source, source, lambda name: None), source)
        self.assertEqual(decode("profiles", merged), merged)

    def test_preferences_validation_and_roundtrip(self):
        settings = decode("settings", {})
        self.assertEqual(settings["view"], "高级")
        self.assertEqual([k for k, v in settings["sounds"].items() if v], ["异常停止"])
        settings.update(theme="深色", view="简洁", trigger="按住")
        self.assertEqual(decode("settings", settings), settings)
        with self.assertRaises(ValueError):
            decode("settings", dict(settings, f4_hotkey="ctrl+f4"))
        with self.assertRaises(ValueError):
            decode("settings", dict(settings, mini_opacity=0))

    def test_selected_and_new_points_are_independent(self):
        a = self.gui
        def rename():
            manager = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            with patch("profiles_ui.ask_name", return_value="New"):
                manager.rename_btn.invoke()
            manager.accept()
        self.root.after(120, rename)
        a._manage()
        self.assertEqual(a.current, "New")
        a.tree.selection_set("0")
        a.count_var.set("3")
        a.loop_var.set("2")
        a.interval_var.set("0.7")
        a.click_type_var.set("right")
        a.rule_vars["duration"].set("10")
        a.rule_vars["until"].set("20:45")
        a.apply_btn.invoke()
        a.count_var.set("5")
        a._capture((10, 20))
        rows = a.profile_store.load()["New"]["points"]
        self.assertEqual([p["count"] for p in rows], [3, 1, 5])
        self.assertEqual(a.profile_store.load()["New"]["loop_count"], 2)
        self.assertEqual([p["interval"] for p in rows], [.7, .05, .7])
        self.assertEqual([p["button"] for p in rows], ["right", "left", "right"])
        self.assertEqual(a._target()["duration"], 10)
        self.assertEqual(a._target()["until"], "20:45")
        a._edit("undo")
        a._edit("undo")
        self.assertEqual(a._target()["points"][0]["button"], "left")

    def test_point_and_loop_counts(self):
        a = self.gui
        a.count_var.set("0")
        a._capture((30, 20))
        self.assertEqual(len(a._target()["points"]), 2)
        self.assertIn("点击次数", a.status_label.cget("text"))
        a.loop_var.set("2")
        a.count_var.set("3")
        a.tree.selection_set("0")
        a.apply_btn.invoke()
        a.mode_follow_rb.invoke()
        self.assertTrue(a.count_spin.instate(["disabled"]))
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        a.mode_fixed_rb.invoke()
        self.assertEqual(a.count_var.get(), "3")
        self.assertEqual(a.loop_var.get(), "2")
        a._toggle()
        a.runner.thread.join(2)
        self.assertEqual(a.runner.finish(), "已完成")
        self.assertEqual(self.click.call_count, 8)

    def test_pin_toggle_and_backup_restore(self):
        a = self.gui
        a._save_backup()
        saved = a.backups.scan()[0][0]
        a.pin.icon.event_generate("<ButtonRelease-1>", x=8, y=8)
        self.root.update()
        self.assertFalse(self.root.attributes("-topmost"))
        self.assertFalse(a.settings_store.load()["topmost"])
        with patch.object(a, "_dialog", return_value=saved):
            a._restore_backup()
        self.root.update()
        self.assertTrue(self.root.attributes("-topmost"))
        self.assertTrue(a.settings_store.load()["topmost"])
        self.assertTrue(a.pin.window.winfo_ismapped())

    def test_shortcut_only_switch(self):
        a = self.gui
        a.events.put((a.revision, "switch:B", time.monotonic()))
        self.root.after(80, self.root.quit)
        self.root.mainloop()
        self.assertEqual(a.current, "B")
        self.assertFalse(a.runner.busy)
        self.click.assert_not_called()

    def test_selection_does_not_limit_run(self):
        a = self.gui
        a.tree.selection_set("1")
        a.loop_var.set("1")
        a._toggle()
        self.root.after(230, self.root.quit)
        self.root.mainloop()
        self.assertEqual(self.click.call_count, 2)

    def test_follow_count_locks_and_stop_total(self):
        a = self.gui
        a.loop_var.set("5")
        a.count_var.set("3")
        a.mode_follow_rb.invoke()
        self.assertEqual((a.interval_var.get(), a.loop_var.get(), a.count_var.get()), ("0.5", "0", "1"))
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        self.assertTrue(a.count_spin.instate(["disabled"]))
        self.assertTrue(a.apply_btn.instate(["disabled"]))
        a.rule_vars["max_clicks"].set("2")
        a.interval_var.set("0.05")
        a.click_type_var.set("right")
        a._toggle()
        self.root.after(250, self.root.quit)
        self.root.mainloop()
        self.assertEqual(self.click.call_count, 2)
        self.assertEqual(self.click.call_args.args[:2], (None, "right"))
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        self.assertTrue(a.count_spin.instate(["disabled"]))
        a.mode_fixed_rb.invoke()
        self.assertFalse(a.loop_spin.instate(["disabled"]))
        self.assertFalse(a.count_spin.instate(["disabled"]))
        self.assertEqual((a.loop_var.get(), a.count_var.get(), a.rule_vars["max_clicks"].get()), ("5", "3", "0"))

    def test_time_hint_is_not_input(self):
        a = self.gui
        a.interval_spin.focus_force()
        self.root.update()
        self.assertTrue(a.time_hint.winfo_ismapped())
        self.assertEqual(a._read_fields()["until"], "")
        a.time_hint.event_generate("<Button-1>", x=5, y=5)
        self.root.update()
        self.assertFalse(a.time_hint.winfo_ismapped())
        self.assertIs(self.root.focus_get(), a.until_entry)
        a.until_entry.insert(0, "18:30")
        self.assertEqual(a._read_fields()["until"], "18:30")
        a.rule_vars["until"].set("18:30:25")
        self.assertEqual(a._read_fields()["until"], "18:30:25")
        a.rule_vars["until"].set("24:00:00")
        with self.assertRaises(ValueError):
            a._read_fields()
        a.rule_vars["until"].set("")
        a.interval_spin.focus_force()
        self.root.update()
        self.assertTrue(a.time_hint.winfo_ismapped())

    def test_marker_preview_save_cancel_and_reload(self):
        a = self.gui
        values = dict(radius=23, marker_opacity=42, marker_color="橙色", arrows=False, coords=False)
        previews = []
        def change(save):
            form = next(w for w in self.root.winfo_children() if isinstance(w, ac.MarkerForm))
            for key, value in values.items():
                form.variables[key].set(value)
            def finish():
                previews.append(a.marker_preview)
                form.ok() if save else form.cancel()
            self.root.after(100, finish)
        self.root.after(60, change, False)
        a._markers()
        self.assertEqual(a.settings["marker_opacity"], 100)
        self.assertIsNone(a.marker_preview)
        self.root.after(60, change, True)
        a._markers()
        self.assertEqual(previews, [values, values])
        saved = a.settings_store.load()
        self.assertEqual({k: saved[k] for k in values}, values)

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
            result = ac.PointForm(self.root, rows, a._position).result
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
        a.rule_vars["delay"].set("10")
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

    def test_compat_switch_scope_persistence_and_run(self):
        a = self.gui
        self.assertFalse(a.compat_switch.winfo_ismapped())
        self.assertFalse(decode("settings", {})["follow"]["compat_click"])
        with self.assertRaises(ValueError):
            decode("settings", {"follow": {"compat_click": 1}})
        a.mode_follow_rb.invoke()
        self.root.update()
        self.assertTrue(a.compat_switch.winfo_ismapped())
        a.compat_switch.invoke()
        self.assertTrue(a.settings_store.load()["follow"]["compat_click"])
        a._toggle()
        self.assertFalse(a.runner.busy)
        self.assertIn("绑定", a.status_label.cget("text"))
        a._snapshot(manual=True)
        path = a.backups.scan()[0][0]
        a.compat_switch.invoke()
        self.assertFalse(a.settings_store.load()["follow"]["compat_click"])
        with patch.object(a, "_dialog", return_value=path):
            a._restore_backup()
        self.assertTrue(a.compat_var.get())
        a._view()
        self.root.update()
        self.assertFalse(a.compat_switch.winfo_ismapped())
        self.assertIn("兼容点击", a.digest.cget("text"))
        a._view()
        a.targets[None] = Mock()
        a.rule_vars["delay"].set("3")
        a._toggle()
        self.assertTrue(a.runner.task.compat_click)
        self.assertTrue(a.compat_switch.instate(["disabled"]))
        a._toggle()

    def test_restore_automatic_follow_snapshot(self):
        a = self.gui
        a.mode_var.set("follow")
        a._change_mode()
        a.interval_var.set("0.3")
        values = dict(marker_color="绿色", radius=36, marker_opacity=78, arrows=False, coords=False)
        a.settings.update(values)
        a._snapshot(manual=False)
        path = a.backups.scan()[0][0]
        a.mode_var.set("fixed")
        a._change_mode()
        a.profiles.pop("B")
        a.settings.update(marker_color="蓝色", radius=21, marker_opacity=100, arrows=True, coords=True)
        with patch.object(a, "_dialog", return_value=path):
            a._restore_backup()
        self.assertEqual(a.mode, "follow")
        self.assertIn("B", a.profiles)
        self.assertEqual(a.interval_var.get(), "0.3")
        self.assertEqual({k: a.settings[k] for k in values}, values)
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

    def test_backup_file_dialog_roundtrip(self):
        a = self.gui
        old = a.backups.scan()[0][0]
        a.loop_var.set("37")
        a._save_backup()
        timer = a.backups.last_backup
        dest = self.d / "external.json"
        results = []

        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.BackupDialog))
            try:
                results.append(dlg.export_btn.instate(["disabled"]))
                dlg.tree.selection_set(next(i for i, path in dlg.files.items() if path == old))
                dlg._selection()
                with patch("backup_dialog.filedialog.asksaveasfilename", return_value=str(dest)):
                    dlg.export_btn.invoke()
                results.append(dest.read_bytes() == old.read_bytes())
                with patch("backup_dialog.filedialog.askopenfilename", return_value=str(dest)):
                    dlg.import_backup()
                added = dlg.files[dlg.tree.selection()[0]]
                results.extend([added.name.startswith("manual-"), added.read_bytes() == old.read_bytes(),
                                len(dlg.files), a.loop_var.get(), a.backups.last_backup == timer])
                with patch.object(dlg, "_confirm", side_effect=[False, True]):
                    dlg.ok()
                    results.append(dlg.result is None)
                    dlg.ok()
            finally:
                if dlg.winfo_exists():
                    dlg.cancel()
        self.root.after(100, inspect)
        a._restore_backup()
        self.assertEqual(results, [True, True, True, True, 3, "37", True, True])
        self.assertNotEqual(a.loop_var.get(), "37")

    def test_selected_profiles_and_backup_isolation(self):
        a = self.gui
        path = self.d / "selected.json"
        old = a.backups.scan()[0][0]
        results = []

        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            try:
                dlg.tree.selection_set("B")
                with patch("profiles_ui.filedialog.asksaveasfilename", return_value=str(path)), patch("profiles_ui.messagebox.showinfo"):
                    dlg.export()
                with patch("profiles_ui.filedialog.askopenfilename", return_value=str(old)), patch("profiles_ui.messagebox.showerror") as error:
                    dlg.load()
                    results.append("备份管理" in error.call_args.args[1])
            finally:
                dlg.destroy()
        self.root.after(100, inspect)
        a._manage()
        self.assertEqual(results, [True])
        doc = json.loads(path.read_bytes())
        self.assertEqual(set(doc), {"version", "profiles"})
        self.assertEqual(set(doc["profiles"]), {"B"})
        with self.assertRaisesRegex(ValueError, "方案管理"):
            a.backups.import_backup(path, a.validate_import)
        for dest in (self.d / "profiles.json", self.d / "settings.json", old, self.d / "app.exe"):
            with self.assertRaises(ValueError):
                a.backups.export_backup(old, dest)
        data = json.loads(old.read_bytes())
        data["profiles"]["B"]["hotkey"] = data["profiles"]["A"]["hotkey"]
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            a.backups.import_backup(path, a.validate_import)
        self.assertEqual(a.backups.scan()[0], [old])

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
