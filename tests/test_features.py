"""Feature tests use simulated input and temporary data only."""
import gc
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import auto_clicker as ac
from runner import Runner, Task, Step, Halt, Pause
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

    def test_pause_delay(self):
        self.start(delay=.22, max_clicks=1)
        self.runner.pause()
        time.sleep(.27)
        self.assertFalse(self.clicks)
        self.runner.pause()
        self.finish()
        self.assertEqual(len(self.clicks), 1)

    def test_remaining_wait_and_index(self):
        self.start((Step((1, 1), .28, "left"), Step((2, 2), .05, "middle")), max_clicks=2)
        time.sleep(.06)
        self.runner.pause()
        time.sleep(.33)
        self.assertEqual(len(self.clicks), 1)
        self.runner.pause()
        time.sleep(.04)
        self.assertEqual(len(self.clicks), 1)
        self.finish()
        self.assertEqual(self.clicks[-1], ((2, 2), "middle"))
        self.assertEqual(self.runner.cycles, 1)

    def test_deadline_during_pause(self):
        self.start(delay=20, deadline=time.time()+.12)
        self.runner.pause()
        self.assertIn("指定时间", self.finish())
        self.assertFalse(self.clicks)

    def test_duration(self):
        self.start((Step((5, 5), 20, "right"),), duration=.1)
        self.assertIn("时长", self.finish())
        self.assertEqual(len(self.clicks), 1)

    def test_target_pause_requires_manual_resume(self):
        guard = Mock()
        guard.resolve.side_effect = [Pause("被遮挡"), (0, 5)]
        self.start((Step((-100, 5), .05, "middle"),), guard=guard, max_clicks=1)
        time.sleep(.12)
        self.assertTrue(self.runner.paused)
        self.assertFalse(self.clicks)
        self.runner.pause()
        self.finish()
        self.assertEqual(self.clicks, [((0, 5), "middle")])

    def test_close_while_paused(self):
        guard = Mock()
        self.start(delay=5, guard=guard)
        self.runner.pause()
        guard.alive.side_effect = Halt("已关闭")
        self.assertEqual(self.finish(), "已关闭")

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
    def test_guard(self):
        with patch.object(tw, "pid", return_value=10) as proc, patch.object(tw, "user") as user, \
                patch.object(tw, "geometry", return_value=((-1400, 150), (800, 600, 144))) as geo:
            target = tw.Target(11, "example")
            user.GetForegroundWindow.return_value = 11
            user.GetAncestor.return_value = 11
            geo.return_value = ((100, 200), (800, 600, 144))
            xy = target.resolve((-1300, 250))
            self.assertEqual(xy, (200, 300))
            self.assertEqual(target.translate(xy, reverse=True), (-1300, 250))
            target.confirm(xy)
            user.GetAncestor.return_value = 12
            with self.assertRaises(Pause):
                target.confirm(xy)
            user.GetForegroundWindow.return_value = 12
            with self.assertRaises(Pause):
                target.check_focus()
            user.GetForegroundWindow.return_value = 11
            geo.return_value = ((100, 200), (800, 600, 96))
            with self.assertRaises(Pause):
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
        a._edit("reverse")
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
