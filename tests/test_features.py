"""Feature tests use simulated input and temporary data only."""
import gc
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from ui import main_window as ac
from core.runner import Runner, Task, Step, Halt
from ui.point_editor import fmt, seconds, reorder
from core.storage import PROTECTION_RANGES, point, limits, decode
from core import target_window as tw

LAYOUT = ((-1920, 0, 0, 1080, 144, 144), (0, 0, 1920, 1080, 96, 96))


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class TestOptions(unittest.TestCase):
    def test_seconds_and_old_display_unit(self):
        for n in (.05, .1275, 1, 9999):
            self.assertEqual(seconds(fmt(n)), n)
        old = decode("settings", dict(unit="毫秒", follow=dict(interval=.25, loop_count=8)))
        self.assertEqual(old["follow"]["interval"], .25)
        self.assertEqual(old["follow"]["loop_count"], 0)
        self.assertEqual((old["marker_opacity"], old["radius"]), (100, 21))
        self.assertNotIn("unit", old)
        for key, bad in (("marker_opacity", .5),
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
            self.start((Step((12, 30), 5, "left"),), stop_on_move=True)
            time.sleep(.1)
            coords[0] += 1
            time.sleep(.08)
            self.assertTrue(self.runner.thread.is_alive())
            self.assertEqual(self.runner.task.move_px, 20)
            coords[0] += self.runner.task.move_px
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
            tw.InputCheck((8, 0), False)()
            tw.InputCheck((3, 3), False)()
            with self.assertRaisesRegex(Halt, "鼠标移动"):
                tw.InputCheck((6, 6), False)()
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
            for xy in [(94, 200), (205, 299), (100, 194), (199, 305), (84, 200), (215, 299)]:
                cursor.return_value = xy
                self.assertIsNone(target.follow_hit())
                self.assertFalse(target.click_client(hit, "left"))
            user.PostMessageW.assert_not_called()
            for xy in [(93, 200), (206, 299), (204, 304)]:
                cursor.return_value = xy
                with self.assertRaisesRegex(Halt, "越界"):
                    target.follow_hit(6)
            for xy in [(83, 200), (216, 299), (211, 311)]:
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
        tray = patch.object(ac, "Tray")
        tray.start()
        self.addCleanup(tray.stop)
        self.root = ac.tk.Tk()
        self.root.attributes("-alpha", 0)
        self.click = Mock()
        self.gui = ac.AutoClickerApp(self.root, self.d, Mock(), self.click)
        # Tests using synthetic screen coordinates opt into their own target checks.
        guards = patch.object(self.gui, "_fixed_guards", return_value=())
        guards.start()
        self.addCleanup(guards.stop)
        self.root.update()
        self.addCleanup(self.gui._on_close)

    def collect_ui(self):
        self.gui = self.app = self.root = self.keys = self.click = None
        gc.collect()

    def test_protection_settings_ui(self):
        a = self.gui
        def exercise(dlg, parent, **kwargs):
            tabs = next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Notebook))
            self.assertEqual([tabs.tab(page, "text") for page in tabs.tabs()], ["常规", "高级", "关于"])
            tabs.select(1)
            dlg.update_idletasks()
            fields = dlg.protection_fields
            if a.mode == "fixed":
                boxes = {str(w.cget("variable")): w for w in descendants(tabs)
                         if isinstance(w, ac.ttk.Checkbutton)}
                self.assertTrue(boxes[str(fields["fixed_safety"])].instate(["!disabled"]))
                self.assertTrue(boxes[str(fields["stop_on_move"])].instate(["disabled"]))
                fields["fixed_safety"].set(False)
                self.assertTrue(boxes[str(fields["stop_on_move"])].instate(["!disabled"]))
                fields["stop_on_move"].set(True)
                fields["move_px"].set("51")
                subpages = next(w for w in descendants(tabs) if isinstance(w, ac.ttk.Notebook))
                subpages.select(1)
                tabs.select(0)
                dlg.apply_btn.invoke()
                self.assertEqual(tabs.index(tabs.select()), 1)
                self.assertEqual(subpages.index(subpages.select()), 0)
                self.assertEqual(a.settings["move_px"], 30)
                fields["move_px"].set("31")
                fields["edge_ms"].set("12")
                fields["stop_on_focus"].set(True)
                dlg.apply_btn.invoke()
                self.assertEqual(a.settings_store.load()["move_px"], 31)
                self.assertEqual(a.settings["edge_ms"], 500)
                self.assertTrue(a.settings["stop_on_focus"])
            else:
                fields["edge_ms"].set("0")
                fields["edge_px"].set("200")
                fields["move_px"].set("10")
                dlg.apply_btn.invoke()
                self.assertEqual(a.settings["move_px"], 31)
                self.assertEqual(a.settings["edge_px"], 200)
                self.assertEqual(a.settings["edge_ms"], 0)
            dlg.destroy()
        with patch("ui.preferences_ui.show_dialog", exercise):
            a._preferences()
            a.mode_follow_rb.invoke()
            a._preferences()

    def test_main_controls_and_emergency(self):
        a = self.gui
        self.assertEqual(a.keys, {"f2_hotkey": "f2", "f4_hotkey": "f4", "panic_hotkey": "f6"})
        self.assertFalse(hasattr(a, "sequence_btn"))
        self.assertIn("启动", a.start_btn.cget("text"))
        self.assertTrue(a.emergency_btn.instate(["disabled"]))
        for left, right in ((a.save_backup_btn, a.backup_btn), (a.btn_new, a.manage_btn),
                            (a.emergency_btn, a.start_btn)):
            self.assertEqual(left.winfo_width(), right.winfo_width())
            self.assertEqual(left.winfo_rooty(), right.winfo_rooty())
            self.assertEqual(right.winfo_rootx(), left.winfo_rootx() + left.winfo_width() + 6)
            self.assertEqual(right.winfo_rootx() + right.winfo_width(),
                             a.pref_btn.winfo_rootx() + a.pref_btn.winfo_width())
        for button in (a.save_backup_btn, a.backup_btn, a.btn_new, a.manage_btn):
            self.assertEqual((button.winfo_width(), button.winfo_height()),
                             (a.pref_btn.winfo_width(), a.pref_btn.winfo_height()))
        for compact in (False, True):
            if compact:
                a._view()
            a.rule_vars["delay"].set("10")
            with patch.object(ac, "notify"):
                a.start_btn.invoke()
                self.assertTrue(a.runner.busy)
                self.assertTrue(a.emergency_btn.instate(["!disabled"]))
                a.emergency_btn.invoke()
                self.assertTrue(a.runner.event.is_set())
                a.runner.thread.join(1)
                self.root.after_cancel(a.poll_id)
                a._poll()
            self.assertEqual(a.runner.kind, ac.End.EMERGENCY)
            self.assertTrue(a.emergency_btn.instate(["disabled"]))
            self.click.assert_not_called()
            a.panic_until = 0

    def test_long_controls_preserve_status_space(self):
        a = self.gui
        with patch.dict(a.keys, f4_hotkey="ctrl+shift+alt+win+page down",
                        panic_hotkey="ctrl+shift+alt+win+backspace"):
            a._labels()
            a._resize()
            self.root.update()
            self.assertGreater(a.status_label.winfo_width(), a.start_btn.winfo_width())
            self.assertLessEqual(a.status_label.winfo_rooty() + a.status_label.winfo_height(),
                                 a.start_btn.winfo_rooty())
        a._labels()
        self.root.update_idletasks()
        self.assertEqual(a.status_label.pack_info()["side"], "left")

    def test_minimize_preference(self):
        a = self.gui
        self.assertEqual(a.settings["minimize"], "保留任务栏图标")
        a.apply_preferences(dict(minimize="最小化到托盘"))
        self.assertEqual(a.settings_store.load()["minimize"], "最小化到托盘")
        a.tray.ready = True
        a.root.iconify()
        a.root.update()
        self.assertEqual(a.root.state(), "withdrawn")
        self.assertTrue(a.minimized)
        a._tray_action("show")
        a.root.update()
        self.assertFalse(a.minimized)
        self.assertFalse(a.runner.busy)
        a.tray.close.assert_not_called()

    def test_editor_marker_recapture(self):
        a = self.gui
        a.tree.selection_set("0")
        a._draw()
        seen = []
        def edit():
            form = next(w for w in self.root.winfo_children() if isinstance(w, ac.PointForm))
            try:
                seen.append(bool(a.overlay.windows))
                with patch("ui.point_editor.pick_position", side_effect=[None, (220, 210)]):
                    form.x.set("150")
                    form.y.set("160")
                    form.recapture()
                    seen.append((form.x.get(), form.y.get()))
                    form.recapture()
                    seen.append((form.x.get(), form.y.get()))
            finally:
                form.cancel()
        self.root.after(180, edit)
        with patch.object(ac.Overlay, "show") as preview:
            a._edit()
            self.assertIn([(220, 210)], [call.args[1] for call in preview.call_args_list])
        self.assertEqual(seen, [False, ("150", "160"), ("220", "210")])
        self.assertEqual(a._target()["points"][0]["x"], 2)

    def test_fixed_action_choices(self):
        a = self.gui
        a.tree.selection_set("0")
        self.assertEqual(tuple(a.action_box["values"]), tuple(ac.ACTIONS.values()))
        for i, key in enumerate(ac.ACTIONS):
            a.action_box.current(i)
            a.action_box.event_generate("<<ComboboxSelected>>")
            a._apply_selected()
            profile = a.profile_store.load()["A"]
            self.assertEqual(profile["button"], key)
            self.assertEqual(profile["points"][0]["button"], key)
            self.assertEqual(profile["points"][1]["button"], "left")

    def test_temporary_manager_sort(self):
        a = self.gui
        seen = []
        def inspect():
            d = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            try:
                d.tree.selection_set(["A", "B"])
                for col in ("名称", "收藏", "分组"):
                    for n in range(2):
                        d.tk.call(d.tree.heading(col)["command"])
                        seen.append((d.tree.get_children(), d.tree.heading(col)["text"], len(d.tree.selection()), d.begin("A")))
                d.manual()
                seen.append(d.tree.get_children())
            finally:
                d.destroy()
        self.root.after(150, inspect)
        a._manage()
        self.assertEqual(seen[1], (("B", "A"), "名称 ▼", 2, None))
        self.assertEqual(seen[-1], ("A", "B"))
        self.assertEqual(list(a.profiles), ["A", "B"])

    def test_progress_geometry_and_point_toolbar(self):
        a = self.gui
        self.assertNotIn("编辑", [w.cget("text") for w in a.point_tools.winfo_children()])
        for _ in range(2):
            for requested in ("100x100", "1100x900"):
                self.root.geometry(requested)
                self.root.update()
                before = self.root.geometry(), self.root.minsize()
                table_height = a.point_table.winfo_height()
                with patch.object(a, "runner") as r:
                    r.task = Mock(points=[], duration=10, loop_count=0, max_clicks=0, compat_click=False)
                    r.elapsed, r.count, r.cycles, r.remaining = 4, 3, 2, 0
                    r.waiting_for = "兼容点击 · 等待恢复 · 窗口正在捕获鼠标、显示菜单或移动"
                    for r.busy in (True, False):
                        a._editing(not r.busy)
                        a._statistics()
                        self.root.update_idletasks()
                        a._check_size()
                        self.root.update_idletasks()
                        self.assertEqual(before, (self.root.geometry(), self.root.minsize()))
                        self.assertEqual(bool(a.progress_row.winfo_ismapped()), r.busy)
                        self.assertLessEqual(a.start_btn.winfo_rooty()+a.start_btn.winfo_height(),
                                             self.root.winfo_rooty()+self.root.winfo_height())
                        if r.busy:
                            self.assertLess(a.point_table.winfo_height(), table_height)
                        else:
                            self.assertEqual(a.point_table.winfo_height(), table_height)
            a._view()

    def test_double_click_preserves_batch(self):
        a = self.gui
        a.tree.selection_set(("0", "1"))
        a._drag_start("0")
        a.tree.selection_set("0")
        with patch.object(a, "_edit") as edit:
            a._double_click(Mock(y=a.tree.bbox("0")[1]+3))
            edit.assert_called_once()
        self.assertEqual(a._selected(), [0, 1])

    def test_conditional_progress(self):
        a = self.gui
        self.assertFalse(a.progress_row.winfo_manager())
        with patch.object(a, "runner") as r:
            r.task = Mock(points=[], duration=10, loop_count=4, max_clicks=0, compat_click=False)
            r.busy, r.elapsed, r.count, r.cycles, r.remaining = True, 4, 3, 2, 0
            a._statistics()
            self.assertIn("50%", a.progress_label.cget("text"))
            self.assertTrue(a.progress_row.winfo_manager())
            r.task.duration = r.task.loop_count = 0
            a._statistics()
            self.assertFalse(a.progress_row.winfo_manager())

    def test_move_threshold(self):
        self.assertFalse(tw.moved_too_far((8, 0), (0, 0)))
        self.assertTrue(tw.moved_too_far((8, 1), (0, 0)))
        self.assertTrue(tw.moved_too_far((9, 0), (0, 0)))

    def test_drag_guides_and_persistence(self):
        a = self.gui
        states = []
        def drag(tree):
            first, last = tree.get_children()
            x, y, _, h = tree.bbox(first)
            tree.event_generate("<ButtonPress-1>", x=x+10, y=y+h//2)
            y = tree.bbox(last)[1]+h-3
            tree.event_generate("<B1-Motion>", x=x+10, y=y)
            tree.update_idletasks()
            states.append(bool(tree.place_slaves()))
            tree.event_generate("<ButtonRelease-1>", x=x+10, y=y)
            states.append(bool(tree.place_slaves()))
        drag(a.tree)
        self.assertEqual([p["x"] for p in a.profile_store.load()["A"]["points"]], [4, 2])
        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            try:
                drag(dlg.tree)
            finally:
                dlg.destroy()
        self.root.after(150, inspect)
        a._manage()
        self.assertEqual(states, [True, False, True, False])
        self.assertEqual(list(a.profile_store.load()), ["B", "A"])

    def test_compact_numbered_point_edit(self):
        a = self.gui
        a._view()
        self.root.update()
        self.assertTrue(a.loop_spin.winfo_ismapped())
        self.assertNotIn("f2_hotkey", a._active_keys(a.keys))
        self.assertFalse(hasattr(a.time_hint, "_hint"))
        self.assertTrue(a.loop_spin.instate(["disabled"]))
        a.tree.selection_set("0")
        with patch.object(a, "_dialog") as dialog:
            for op in ("edit", "undo", "delete", "clear", "up", "down"):
                a._edit(op)
            a._manage()
            a._drop([0], 2)
            dialog.assert_not_called()
        self.assertEqual([p["x"] for p in a._target()["points"]], [2, 4])
        self.assertIsNone(a._drag_start("0"))
        a._view()
        self.assertFalse(a.loop_spin.instate(["disabled"]))
        a.loop_var.set("27")
        a.tree.selection_set("0")
        checks = []
        def edit():
            form = next(w for w in self.root.winfo_children() if isinstance(w, ac.PointForm))
            checks.append(hasattr(form, "capture_btn"))
            with patch("ui.point_editor.messagebox.showwarning"):
                for raw in ["", "0", "-1", "a", "1.2", "3"]:
                    form.order.set(raw)
                    checks.append(not form.validate())
            form.order.set("2")
            form.ok()
        self.root.after(150, edit)
        a._edit()
        self.assertEqual(checks, [True]*7)
        self.assertEqual([p["x"] for p in a.profile_store.load()["A"]["points"]], [4, 2])
        self.assertEqual(a.loop_var.get(), "27")
        self.assertIn("f2_hotkey", a._active_keys(a.keys))

    def test_point_table_size_across_views(self):
        a = self.gui
        a._target()["points"] *= 25
        a._points()
        changes = []
        def bounds():
            return (a.tree.winfo_width(), a.tree.winfo_height(),
                    a.tree.winfo_rooty()-self.root.winfo_rooty())
        a.tree.bind("<Configure>", lambda _: changes.append(bounds()), add="+")
        for size in ("100x100", "1100x950", "zoomed"):
            if size == "zoomed":
                self.root.state(size)
            else:
                self.root.geometry(size)
            self.root.update()
            original = bounds()
            a.tree.selection_set("49")
            a.tree.see("49")
            self.root.update()
            for _ in range(4):
                changes.clear()
                a._view()
                self.root.update()
                self.assertEqual(original, bounds())
                self.assertTrue(all(item == original for item in changes), changes)
                self.assertTrue(a.tree.bbox("49"))
                self.assertEqual(a._selected(), [49])
                self.assertLessEqual(a.start_btn.winfo_rooty()+a.start_btn.winfo_height(),
                                     self.root.winfo_rooty()+self.root.winfo_height())

    def test_point_table_size_at_work_area_edge(self):
        a = self.gui
        self.root.geometry("1100x950")
        self.root.update()
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        table_size = a.tree.winfo_width(), a.tree.winfo_height()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        # The mapped client may already reach the reported work-area edges.
        with patch.object(ac.win, "work_area", return_value=(x, y, x + width, y + height)):
            for _ in range(2):
                a._view()
                self.root.update()
                self.assertEqual(self.root.winfo_width(), width)
                self.assertEqual((a.tree.winfo_width(), a.tree.winfo_height()), table_size)

    def test_editor_inputs_align(self):
        a = self.gui
        for selection in (("0",), ("0", "1")):
            a.tree.selection_set(selection)
            positions = []
            def inspect():
                form = next(w for w in self.root.winfo_children() if isinstance(w, ac.PointForm))
                try:
                    for widget in form.inputs.values():
                        positions.append((widget.winfo_rootx(), widget.winfo_width()))
                finally:
                    form.cancel()
            self.root.after(180, inspect)
            a._edit()
            self.assertEqual(len(positions), 7 if len(selection) == 1 else 4)
            self.assertEqual(len(set(positions)), 1)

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
        self.assertLessEqual(a.start_btn.winfo_rooty() + a.start_btn.winfo_height(),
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
        self.assertEqual(set(a._active_keys(a.keys)), {"f4_hotkey", "panic_hotkey"})
        self.assertEqual(set(a.hotkeys.configure.call_args.args[0]), {"f4_hotkey", "panic_hotkey"})
        self.assertEqual([button.cget("text") for button in (
            a.mini.toggle, a.mini.emergency_btn, a.mini.settings_btn, a.mini.expand_btn
        )], ["", "", "", ""])
        for button, icon in ((a.mini.toggle, "play"), (a.mini.settings_btn, "settings"),
                             (a.mini.expand_btn, "expand"), (a.mini.emergency_btn, "emergency")):
            self.assertEqual(button.cget("image")[0], str(a.icons[icon]))
        self.assertTrue(a.mini.emergency_btn.instate(["disabled"]))
        a.events.put((a.revision, "f2_hotkey", ac.time.monotonic()))
        a.events.put((a.revision, "switch:B", ac.time.monotonic()))
        self.root.after_cancel(a.poll_id)
        with patch.object(a, "_capture") as capture, patch.object(a, "_switch") as switch:
            a._poll()
            capture.assert_not_called()
            switch.assert_not_called()
        self.assertEqual(a.current, "A")
        a._capture((2, 4))
        self.assertEqual(len(a._target()["points"]), 2)
        left, top, right, bottom = ac.win.frame_rect(a.mini)
        expected = ac.win.centered(bounds, (right-left, bottom-top), ac.win.work_area(bounds))
        self.assertEqual((left, top), expected)
        self.assertFalse(a.minimized)
        a.mini.move(left+120, top+45)
        moved = ac.win.frame_rect(a.mini)
        a.mini.toggle.invoke()
        self.assertTrue(a.runner.busy)
        a.mini.refresh()
        self.assertEqual(a.mini.toggle.cget("image")[0], str(a.icons["stop"]))
        self.assertTrue(a.mini.emergency_btn.instate(["!disabled"]))
        a.mini.emergency_btn.invoke()
        self.assertTrue(a.runner.event.is_set())
        a._expand()
        self.root.update()
        self.assertIsNone(a.mini)
        self.assertEqual(set(a.hotkeys.configure.call_args.args[0]), set(a._all_keys(a.keys)))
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
                with patch("ui.profiles_ui.messagebox.askyesno", side_effect=[False, True]):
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
        from ui.profiles_ui import merge_profiles
        source = self.gui.profiles
        merged = merge_profiles(source, source, lambda name: False)
        self.assertEqual(len(merged), 4)
        self.assertEqual(merged["A (2)"]["hotkey"], "")
        self.assertEqual(source["A"]["hotkey"], "ctrl+1")
        self.assertEqual(merge_profiles(source, source, lambda name: None), source)
        self.assertEqual(decode("profiles", merged), merged)

    def test_sound_migration_and_limits(self):
        from core.storage import sound_settings
        old = {"开始": 0, "停止": 73, "完成": 79, "采集": 65, "异常停止": 45}
        self.assertEqual(sound_settings(old), dict(normal=True, alert=True, muted=False, volume=45))
        off = sound_settings(dict.fromkeys(old, 0))
        self.assertFalse(off["alert"] or off["normal"])
        old["异常停止"] = 0
        self.assertEqual(sound_settings(old), dict(normal=True, alert=False, muted=False, volume=65))
        for invalid in (dict(volume=101), dict(volume=-1), dict(volume=True), dict(alert=1),
                        dict(normal=None), dict(muted="yes")):
            with self.assertRaises(ValueError):
                sound_settings({**off, **invalid})

    def test_sound_events_and_input_reversion(self):
        from ui import preferences_ui as audio
        a = self.gui
        with patch.object(audio.threading, "Thread", side_effect=lambda target, daemon: Mock(start=target)), \
             patch.object(audio.winsound, "PlaySound") as play:
            for normal in (True, False):
                for alert in (True, False):
                    for muted in (True, False):
                        for volume in (0, 37, 100):
                            a.settings["sounds"] = dict(normal=normal, alert=alert, muted=muted, volume=volume)
                            for event in ("开始", "停止", "采集", "完成", "异常提示音"):
                                play.reset_mock()
                                audio._last_played.clear()
                                audio.notify(a.settings, event)
                                enabled = alert if event == "异常提示音" else normal
                                self.assertEqual(play.call_count, int(enabled and not muted and volume > 0))
                                if play.called:
                                    self.assertEqual(play.call_args.args[0], audio.tone(event, volume))
            play.reset_mock()
            audio._last_played.clear()
            a.settings["sounds"] = dict(normal=False, alert=True, muted=False, volume=36)
            a.loop_var.set("-1")
            a._snapshot(manual=False)
            play.assert_not_called()
            self.assertFalse(a._commit())
            self.assertTrue(a._commit())
            play.assert_called_once()
            self.assertEqual(play.call_args.args[0], audio.tone("异常提示音", 36))

    def test_cue_shapes_and_cooldown(self):
        from ui import preferences_ui as audio
        from array import array
        import wave
        import io
        waves = set()
        for name, duration in zip(("采集", "开始", "停止", "完成", "异常提示音"), (42, 92, 100, 172, 340)):
            with wave.open(io.BytesIO(audio.tone(name, 100))) as wav:
                self.assertEqual(wav.getnframes(), duration * 16)
                frames = wav.readframes(wav.getnframes())
                waves.add(frames)
                samples = array("h", frames)
                self.assertTrue(0 < max(map(abs, samples)) < 32767)
                self.assertEqual((samples[0], samples[-1]), (0, 0))
        self.assertEqual(len(waves), 5)
        self.assertFalse(any(samples[86*16:104*16]))
        settings = dict(sounds=dict(normal=True, alert=True, muted=False, volume=45))
        with patch.object(audio, "_last_played", {}), patch.object(audio, "time") as clock, patch.object(audio.threading, "Thread") as thread:
            for t, name in [(1, "异常提示音"), (1.1, "开始"), (1.4, "异常提示音"), (1.6, "异常提示音")]:
                clock.monotonic.return_value = t
                audio.notify(settings, name)
            self.assertEqual(thread.call_count, 2)

    def test_mini_opacity_preview_and_cancel(self):
        a = self.gui
        a._collapse()
        seen = []
        def edit(save):
            dlg = next(w for w in a.mini.winfo_children() if isinstance(w, ac.Preferences))
            try:
                dlg.opacity.set(37)
                seen.append(round(a.mini.attributes("-alpha") * 100))
                if save:
                    next(w for w in dlg.winfo_children()
                         if isinstance(w, ac.ttk.Button) and w.cget("text") == "确定").invoke()
            finally:
                if dlg.winfo_exists():
                    dlg.destroy()
        for save, expected in [(False, 90), (True, 37)]:
            self.root.after(120, edit, save)
            a._preferences()
            self.assertEqual(round(a.mini.attributes("-alpha") * 100), expected)
        self.assertEqual(seen, [37, 37])
        self.assertEqual(a.settings_store.load()["mini_opacity"], 37)
        a._expand()

    def test_sound_mute_restore_and_cancel(self):
        a = self.gui
        checks = []
        def change(first, save):
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Preferences))
            try:
                if first:
                    dlg.switches["alert"].set(False)
                    dlg.switches["normal"].set(True)
                    dlg.volume.set(63)
                checks.append(dlg.mute_btn.cget("text"))
                dlg.mute_btn.invoke()
                checks.append(dlg.mute_btn.cget("text"))
                if save:
                    next(w for w in dlg.winfo_children()
                         if isinstance(w, ac.ttk.Button) and w.cget("text") == "确定").invoke()
            finally:
                if dlg.winfo_exists():
                    dlg.destroy()
        for first, save, muted in [(True, True, True), (False, False, True), (False, True, False)]:
            self.root.after(140, change, first, save)
            a._preferences()
            expected = dict(normal=True, alert=False, volume=63, muted=muted)
            self.assertEqual(a.settings_store.load()["sounds"], expected)
            self.assertEqual(a.settings["sounds"], expected)
            a._snapshot(manual=True)
            self.assertEqual(a.backups.read(a.backups.scan()[0][0])["settings"]["sounds"], expected)
        self.assertEqual(checks, ["全部静音", "解除静音", "解除静音", "全部静音", "解除静音", "全部静音"])

    def test_preferences_validation_and_roundtrip(self):
        settings = decode("settings", {})
        self.assertEqual(settings["view"], "高级")
        self.assertEqual(settings["sounds"], dict(normal=True, alert=True, muted=False, volume=50))
        settings.update(theme="深色", view="简洁", trigger="按住")
        self.assertEqual(decode("settings", settings), settings)
        with self.assertRaises(ValueError):
            decode("settings", dict(settings, f4_hotkey="ctrl+f4"))
        self.assertEqual(settings["mini_opacity"], 90)
        for key in ("marker_opacity", "mini_opacity"):
            for value, wanted in [(-1, 30), (0, 30), (29, 30), (30, 30), (64, 64), (101, 100)]:
                self.assertEqual(decode("settings", {key: value})[key], wanted)
            for value in (False, None, "35", 32.5):
                with self.assertRaises(ValueError):
                    decode("settings", {key: value})

    def test_selected_and_new_points_are_independent(self):
        a = self.gui
        def rename():
            manager = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            with patch("ui.profiles_ui.ask_name", return_value="New"):
                manager.rename_btn.invoke()
            manager.destroy()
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
        results = []
        def change():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            with patch.object(a, "_record", return_value="alt+8"):
                dlg.clear_btn.invoke()
                results.append(dlg.tree.set("A", "热键"))
                dlg.key_btn.invoke()
            dlg.destroy()
        self.root.after(140, change)
        a._manage()
        self.assertEqual(results, ["未设置"])
        self.assertEqual(a.profile_store.load()["A"]["hotkey"], "alt+8")
        self.assertEqual(a.shortcut.cget("text"), "Alt+8")
        self.assertEqual(a.shortcut.winfo_class(), "TLabel")
        a._view()
        self.root.update()
        self.assertTrue(a.shortcut.winfo_ismapped())
        a._switch("B")
        self.assertEqual(a.shortcut.cget("text"), "Ctrl+2")

    def test_capture_preference_requires_fixed_advanced_main(self):
        a = self.gui
        original = a.keys["f2_hotkey"]
        seen = []

        def inspect():
            owner = a.mini or self.root
            dlg = next(w for w in owner.winfo_children() if isinstance(w, ac.Preferences))
            try:
                button = dlg.key_buttons["f2_hotkey"]
                tabs = next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Notebook))
                tabs.select(0)
                self.root.update_idletasks()
                buttons = dlg.key_buttons.values()
                seen.append(len({(b.winfo_rootx(), b.winfo_width()) for b in buttons}) == 1)
                seen.append(button.instate(["disabled"]))
                with patch.object(a, "_record", return_value=None) as record:
                    button.invoke()
                    seen.append(record.called)
                seen.append(dlg.apply_btn.instate(["disabled"]))
            finally:
                dlg.destroy()

        for transition in (a.mode_follow_rb.invoke, a.mode_fixed_rb.invoke, a._collapse, a._expand):
            transition()
            self.root.update()
            self.root.after(150, inspect)
            a._preferences()
            if not a._can_edit_points():
                a.apply_preferences({"f2_hotkey": "f9"})
                self.assertEqual(a.keys["f2_hotkey"], original)
                self.assertEqual(a.settings_store.load()["f2_hotkey"], original)
        self.assertEqual(seen, [True, True, False, True, True, False, True, True] * 2)

    def test_preferences_in_compact_mini(self):
        a = self.gui
        a._view()
        a._collapse()
        seen = []

        def inspect():
            dlg = next(w for w in a.mini.winfo_children() if isinstance(w, ac.Preferences))
            try:
                tabs = next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Notebook))
                general = tabs.nametowidget(tabs.tabs()[0])
                radios = {w.cget("text"): w for w in descendants(general)
                          if isinstance(w, ac.ttk.Radiobutton)}
                seen.append(radios["最小化到托盘"].instate(["disabled"]))
                radios["最小化到托盘"].invoke()
                seen.append(dlg.apply_btn.instate(["disabled"]))
                radios["按住"].invoke()
                dlg.opacity.set(74)
                with patch.object(a, "_record", side_effect=["f8", "ctrl+f9"]):
                    for btn in dlg.key_buttons.values():
                        btn.invoke()
                tabs.select(1)
                dlg.apply_btn.invoke()
                seen.append(dlg.apply_btn.instate(["disabled"]))
                dlg.opacity.set(52)
            finally:
                dlg.destroy()

        self.root.after(180, inspect)
        a._preferences()
        self.assertEqual(seen, [True]*3)
        a.apply_preferences({"minimize": "最小化到托盘", "f2_hotkey": "f7"})
        saved = a.settings_store.load()
        self.assertEqual(saved["minimize"], "保留任务栏图标")
        self.assertEqual(saved["trigger"], "按住")
        self.assertEqual(saved["mini_opacity"], 74)
        self.assertEqual(round(a.mini.attributes("-alpha")*100), 74)
        self.assertEqual(a.keys, {"f2_hotkey":"f2", "f4_hotkey":"f8", "panic_hotkey":"ctrl+f9"})
        self.assertEqual(a.mini.emergency_btn.cget("image")[0], str(a.icons["emergency"]))
        a._expand()
        a.apply_preferences({"minimize": "最小化到托盘", "mini_opacity": 46})
        self.assertEqual(a.settings["minimize"], "最小化到托盘")
        self.assertEqual(a.settings["mini_opacity"], 74)

    def test_settings_shortcuts_and_compact_lock(self):
        a = self.gui
        states = []
        def edit():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Preferences))
            tabs = next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Notebook))
            tabs.select(0)
            self.root.update_idletasks()
            states.append(tabs.tab(0, "text") == "常规" and all(
                btn.winfo_viewable() for btn in dlg.key_buttons.values()))
            choices = ["f7", "f8", "ctrl+f9"] if a.settings["view"] == "高级" else ["f10", "ctrl+f11"]
            with patch.object(a, "_record", side_effect=choices):
                for btn in dlg.key_buttons.values():
                    states.append(btn.instate(["disabled"]))
                    btn.invoke()
            next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Button) and w.cget("text") == "确定").invoke()
        self.root.after(140, edit)
        a._preferences()
        self.assertIn("F7", a.point_hint.cget("text"))
        self.assertEqual(a.points_frame.cget("text"), "点位列表")
        self.assertIn("F8", a.start_btn.cget("text"))
        self.assertIn("Ctrl+F9", a.emergency_btn.cget("text"))
        a._view()
        self.root.after(140, edit)
        a._preferences()
        self.assertEqual(states, [True, False, False, False, True, True, False, False])
        self.assertEqual(a.settings_store.load()["f2_hotkey"], "f7")
        self.assertEqual(a.settings_store.load()["panic_hotkey"], "ctrl+f11")

    def test_record_errors_and_timer(self):
        a = self.gui
        seen = []
        def interact():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.tk.Toplevel) and w.title() == title)
            label, row = dlg.winfo_children()
            ok, cancel = row.winfo_children()
            seen.append(dlg.title())
            dlg.focus_force()
            ok.invoke()
            seen.append(label.cget("text"))
            def retry():
                seen.append(label.cget("text"))
                dlg.event_generate("<KeyPress>", keycode=65)
                seen.append(label.cget("text"))
                dlg.event_generate("<KeyPress>", keycode=113)
                seen.append(label.cget("text"))
                dlg.event_generate("<KeyPress>", keycode=120)
                seen.append(label.cget("text"))
                def finish():
                    seen.append(label.cget("text"))
                    ok.invoke()
                    if dlg.winfo_exists():
                        cancel.invoke()
                dlg.after(1600, finish)
            dlg.after(1600, retry)
        for action, title in [("panic_hotkey", "快捷键 · 紧急停止"), ("switch:A", "热键 · A")]:
            seen.clear()
            self.root.after(150, interact)
            with patch.object(ac.win.user, "GetKeyState", return_value=0), patch.object(ac, "notify") as sound:
                key = a._record(action, self.root, a._all_keys(a.keys))
            self.assertEqual(key, "f9")
            self.assertEqual(seen, [title, "该按键暂不支持", "请按功能键或组合键", "该按键暂不支持",
                                    "热键已占用，请选择其他按键", "F9", "F9"])
            self.assertEqual(sound.call_count, 3)
            sound.assert_called_with(a.settings, "异常提示音")

    def test_modes_minimum_and_resize_roundtrip(self):
        a = self.gui
        for _ in range(2):
            for button in (a.mode_follow_rb, a.mode_fixed_rb):
                button.invoke()
                self.root.geometry("100x100")
                self.root.update()
                self.assertGreaterEqual(a.canvas.winfo_height(), a.content.winfo_reqheight())
                self.assertGreaterEqual(a.canvas.winfo_width(), a.content.winfo_reqwidth())
                self.assertTrue(a.start_btn.winfo_ismapped())
                self.assertLessEqual(a.start_btn.winfo_rooty()+a.start_btn.winfo_height(),
                                     self.root.winfo_rooty()+self.root.winfo_height())
                before = self.root.minsize()
                self.root.geometry("1100x900")
                self.root.update()
                a._resize()
                self.assertEqual(before, self.root.minsize())
            a._view()

    def test_settings_apply_cancel_and_tabs(self):
        a = self.gui
        checks = []
        def interact():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Preferences))
            try:
                tabs = next(w for w in dlg.winfo_children() if isinstance(w, ac.ttk.Notebook))
                checks.append(dlg.apply_btn.instate(["disabled"]))
                dlg.opacity.set(68)
                checks.append(dlg.apply_btn.instate(["disabled"]))
                tabs.select(1)
                dlg.update_idletasks()
                advanced = tabs.nametowidget(tabs.select())
                self.assertEqual(set(dlg.protection_fields), {
                    *PROTECTION_RANGES, "stop_on_focus", "stop_on_move", "wait_return", "fixed_safety",
                })
                backend = next(widget for widget in descendants(advanced)
                               if isinstance(widget, ac.ttk.Radiobutton)
                               and widget.cget("text") == "Windows 原生")
                backend.invoke()
                checks.append(a.settings["mini_opacity"])
                dlg.volume.set(26)
                dlg.apply_btn.invoke()
                checks.extend([dlg.apply_btn.instate(["disabled"]), a.settings_store.load()["mini_opacity"]])
                dlg.volume.set(70)
                dlg.opacity.set(80)
                tabs.select(0)
                checks.append(dlg.apply_btn.instate(["!disabled"]))
            finally:
                dlg.destroy()
        self.root.after(160, interact)
        a._preferences()
        self.assertEqual(checks, [True, True, 90, True, 90, True])
        self.assertEqual(a.settings["sounds"]["volume"], 26)
        self.assertEqual(a.settings_store.load()["backend"], "Windows 原生")
        self.assertEqual(a.settings["mini_opacity"], 90)

    def test_conflict_reject_and_manager_rollback(self):
        a = self.gui
        old = a.keys.copy()
        def configure(keys):
            if "f9" in keys.values():
                raise ValueError("F9 被占用")
            return 1
        a.hotkeys.configure.side_effect = configure
        with patch.object(ac, "notify") as sound:
            with self.assertRaisesRegex(ValueError, "被占用"):
                a.apply_preferences(dict(f4_hotkey="f9"))
            self.assertEqual(a.keys, old)
            self.assertEqual(a.settings_store.load()["f4_hotkey"], old["f4_hotkey"])
            def edit():
                dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
                try:
                    with patch.object(a, "_record", return_value="f9"), patch("ui.profiles_ui.messagebox.showerror"):
                        dlg.key_btn.invoke()
                    with patch("ui.profiles_ui.ask_name", return_value="即时"):
                        dlg.group_btn.invoke()
                finally:
                    dlg.destroy()
            self.root.after(150, edit)
            a._manage()
            self.assertEqual(sound.call_count, 2)
            self.assertEqual(a.profile_store.load()["A"]["hotkey"], "ctrl+1")
            self.assertEqual(a.profile_store.load()["A"]["group"], "即时")

    def test_manager_import_commit_and_reject_conflict(self):
        a = self.gui
        path = self.d / "import.json"
        checks = []
        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.Manager))
            try:
                with patch("ui.profiles_ui.filedialog.askopenfilename", return_value=str(path)), \
                     patch("ui.profiles_ui.messagebox.showinfo"), patch("ui.profiles_ui.messagebox.showerror"):
                    for name, key in [("new", "alt+6"), ("bad", "alt+6")]:
                        from core.storage import SCHEMA
                        path.write_text(json.dumps(dict(version=SCHEMA, profiles={name: dict(points=[], hotkey=key)})))
                        dlg.load()
                        checks.append(name in a.profile_store.load())
            finally:
                dlg.destroy()
        with patch.object(ac, "notify") as sound:
            self.root.after(160, inspect)
            a._manage()
            sound.assert_called_once_with(a.settings, "异常提示音")
        self.assertEqual(checks, [True, False])
        self.assertIn("new", a.profile_cb.cget("values"))

    def test_advanced_notice_and_session_choice(self):
        app = self.gui
        for _ in range(2):
            self.assertTrue(app.start_btn.cget("text").startswith("启动"))
            self.assertEqual(app.start_btn.cget("image")[0], str(app.icons["play"]))
            self.assertTrue(app.emergency_btn.cget("text").startswith("紧急停止"))
            self.assertEqual(app.pref_btn.cget("text"), "设置")
            self.assertEqual(app.pref_btn.cget("image")[0], str(app.icons["settings"]))
            app._view()

        def inspect(skip):
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, ac.Preferences))
            try:
                tabs = next(w for w in dialog.winfo_children() if isinstance(w, ac.ttk.Notebook))
                page = tabs.nametowidget(tabs.tabs()[1])
                tabs.select(page)
                self.root.update()
                confirm = next(w for w in descendants(page)
                               if isinstance(w, ac.ttk.Button) and w.cget("text") == "确认")
                fields = next(w for w in descendants(page) if isinstance(w, ac.ttk.Notebook))
                if skip:
                    self.assertTrue(fields.winfo_viewable())
                    self.assertFalse(confirm.winfo_viewable())
                    return
                self.assertTrue(confirm.winfo_viewable())
                self.assertFalse(fields.winfo_viewable())
                confirm.invoke()
                self.root.update()
                self.assertTrue(fields.winfo_viewable())
                tabs.select(0)
                self.root.update()
                tabs.select(page)
                self.root.update()
                self.assertTrue(confirm.winfo_viewable())
                check = next(w for w in descendants(page) if isinstance(w, ac.ttk.Checkbutton)
                             and w.cget("text") == "本次运行不再提醒")
                check.invoke()
                confirm.invoke()
                self.assertTrue(app.skip_advanced_notice)
                self.assertNotIn("skip_advanced_notice", app.settings_store.load())
            finally:
                dialog.destroy()

        for skip in (False, True):
            self.root.after(150, inspect, skip)
            app._preferences()

    def test_license_reader(self):
        from ui.preferences_ui import show_license
        seen = []
        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.tk.Toplevel) and "许可协议" in w.title())
            try:
                control = next(w for w in dlg.winfo_children()[0].winfo_children() if isinstance(w, ac.tk.Text))
                seen.append(control.get("1.0", "end-1c"))
            finally:
                dlg.destroy()
        self.root.after(130, inspect)
        show_license(self.root)
        self.assertEqual(seen, [(Path(__file__).resolve().parents[1] / "LICENSE").read_text(encoding="utf-8")])

    def test_beside_mini_boundaries(self):
        self.assertEqual(ac.win.clear_dialog((300, 300, 700, 380), (200, 280, 740, 680),
                                             (0, 0, 1024, 680)), (300, 200))
        area = (-1920, 0, 0, 1040)
        for l, t in [(-1920, 0), (-420, 960), (-1420, 480), (-420, 0), (-1920, 960)]:
            x, y = ac.win.beside((l,t,l+420,t+80), (540,400), area)
            self.assertTrue(-1920 <= x <= -540 and 0 <= y <= 640)
            self.assertTrue(x+540 <= l or x >= l+420 or y+400 <= t or y >= t+80)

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
        self.assertEqual(ac.AUTO_BACKUP_INTERVAL_SECONDS, 3600)
        with patch("time.monotonic", return_value=start + 1799) as clock:
            a._auto_backup()
            self.assertEqual(a.backups.scan()[0], files)
            a._save_backup()
            self.assertEqual(a.backups.last_backup, start)
            clock.return_value = start + 3599
            a._auto_backup()
            self.assertEqual(len(a.backups.scan()[0]), 2)
            a.loop_var.set("19")
            clock.return_value += 1
            a._auto_backup()
            a._auto_backup()
            files, _ = a.backups.scan()
            self.assertEqual(len(files), 3)
            self.assertEqual(a.backups.read(files[0])["profiles"]["A"]["loop_count"], 19)
            clock.return_value += ac.AUTO_BACKUP_INTERVAL_SECONDS + 1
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
        with patch("time.monotonic", return_value=start + ac.AUTO_BACKUP_INTERVAL_SECONDS) as clock:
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
        self.assertEqual(a.shortcut.cget("text"), "不适用")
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
                with patch("ui.backup_dialog.filedialog.asksaveasfilename", return_value=str(dest)):
                    dlg.export_btn.invoke()
                results.append(dest.read_bytes() == old.read_bytes())
                with patch("ui.backup_dialog.filedialog.askopenfilename", return_value=str(dest)):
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
                with patch("ui.profiles_ui.filedialog.asksaveasfilename", return_value=str(path)), patch("ui.profiles_ui.messagebox.showinfo"):
                    dlg.export()
                with patch("ui.profiles_ui.filedialog.askopenfilename", return_value=str(old)), patch("ui.profiles_ui.messagebox.showerror") as error:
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

    def test_backup_retention_and_restore_confirmations(self):
        a = self.gui
        old = a.backups.scan()[0][0]
        a._save_backup()
        manual = a.backups.scan()[0][0]
        os.utime(old, (1, 1))
        results = []

        def inspect():
            dlg = next(w for w in self.root.winfo_children() if isinstance(w, ac.BackupDialog))
            try:
                with patch.object(dlg, "_confirm", side_effect=[False, True]):
                    results.append(old.exists())
                    results.append(hasattr(dlg, "clean_btn"))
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
