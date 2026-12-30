"""Upgrade checks with synthetic documents only."""
import json
from pathlib import Path
import tempfile
import unittest

from core.storage import Store, Backups


class UpgradeTests(unittest.TestCase):
    def test_legacy_pair_through_full_backup(self):
        for version in (None, 2, 3):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                docs = dict(profiles={"旧": dict(points=[[-200, 45]], hotkey="f9")},
                            settings=dict(current_profile="旧", f4_hotkey="f8",
                                          marker_color="绿色", radius=27, arrows=False,
                                          sounds={"开始": 20, "停止": 0, "采集": 0,
                                                  "完成": 0, "异常停止": 50}))
                stores = {k: Store(folder, k) for k in docs}
                original = {}
                for k, value in docs.items():
                    doc = value if version is None else {"version": version, k: value}
                    original[k] = json.dumps(doc).encode("utf-8-sig")
                    stores[k].path.write_bytes(original[k])
                data = {k: s.load() for k, s in stores.items()}
                manager = Backups(Path(folder))
                path = manager.save(**data, manual=True)
                self.assertEqual({k: s.path.read_bytes() for k, s in stores.items()}, original)
                manager.restore(manager.read(path), stores)
                self.assertEqual({k: s.load() for k, s in stores.items()}, data)
                profile = data["profiles"]["旧"]
                self.assertEqual((profile["hotkey"], profile["points"][0]["x"]), ("f9", -200))
                settings = data["settings"]
                self.assertEqual((settings["marker_color"], settings["radius"], settings["arrows"],
                                  settings["f4_hotkey"], settings["sounds"]["volume"]),
                                 ("绿色", 27, False, "f8", 20))

    def test_separate_user_directory(self):
        from unittest.mock import patch
        from ui.main_window import data_dir, BASE_DIR
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", LOCALAPPDATA=folder):
            self.assertEqual(data_dir([]), BASE_DIR)
            dest = data_dir(["--user-data"])
            self.assertEqual(dest, Path(folder) / "AutoClicker")
            self.assertEqual(list(dest.iterdir()), [])

    def test_update_check(self):
        from unittest.mock import patch
        from core.updates import latest_message
        with patch("core.updates.urlopen") as request:
            response = request.return_value.__enter__.return_value
            for tag, expected in [("v2.0.10", "发现"), ("v1.3.13", "无需")]:
                response.read.return_value = json.dumps(dict(tag_name=tag)).encode()
                self.assertIn(expected, latest_message())
            response.read.return_value = b'{"tag_name":"invalid"}'
            with self.assertRaises(ValueError):
                latest_message()

    def test_native_mouse(self):
        from unittest.mock import Mock, patch
        from core import clicker
        from core.runner import Halt
        event = Mock(check_input=None, excluded_window=None)
        event.task.native = True
        mouse = Mock()
        mouse.FailSafeException = RuntimeError
        mouse.position.return_value = (-200, 45)
        with patch.object(clicker.win, "user") as user, patch.object(clicker.target_window, "user") as api:
            user.GetAsyncKeyState.return_value = 0
            api.SendInput.return_value = 2
            clicker.deliver((-200, 45), "middle", event, mouse)
            user.SetCursorPos.assert_called_once_with(-200, 45)
            self.assertEqual(api.SendInput.call_args.args[1][0].mouse.flags, 32)
            event.check_input = None
            user.SetCursorPos.return_value = 0
            with self.assertRaises(Halt):
                clicker.deliver((-200, 45), "left", event, mouse)
            api.SendInput.assert_called_once()
            mouse.click.assert_not_called()


class SequenceTests(unittest.TestCase):
    def setUp(self):
        from core.runner import Runner, Task, Entry
        self.layout = ((0, 0, 100, 100),)
        self.calls = []
        self.runner = Runner(lambda xy, *_: self.calls.append(xy), lambda: self.layout)
        self.a = Entry("A", Task(((10, 12),), .05, 1, "left", self.layout))
        self.b = Entry("B", Task(((20, 21),), .5, 0, "left", self.layout), .08)
        self.wait = Entry("等待", Task((), .1, 0, "left", self.layout), .06, True)
        self.addCleanup(self.runner.stop)

    def finish(self):
        self.runner.thread.join(2)
        self.assertFalse(self.runner.thread.is_alive())
        return self.runner.finish()

    def test_order_and_repeat(self):
        self.runner.start_sequence([self.a, self.wait, self.b], 2)
        self.assertEqual(self.finish(), "已完成")
        self.assertEqual(self.calls, [(10, 12), (20, 21)] * 2)

    def test_pause_resume_and_emergency(self):
        import time
        r = self.runner
        r.start_sequence([self.wait, self.a], 1)
        r.paused.set()
        time.sleep(.13)
        self.assertFalse(self.calls)
        self.assertLess(r.elapsed, .06)
        r.paused.clear()
        self.assertEqual(self.finish(), "已完成")
        self.assertEqual(len(self.calls), 1)
        r.start_sequence([self.wait, self.b], 3)
        r.paused.set()
        r.stop("已紧急停止")
        self.assertEqual(self.finish(), "已紧急停止")
        self.assertEqual(len(self.calls), 1)

    def test_limit_stops_whole_list(self):
        from dataclasses import replace
        entry = replace(self.a, task=replace(self.a.task, max_clicks=1))
        self.runner.start_sequence([entry, self.b], 2)
        self.assertIn("累计点击", self.finish())
        self.assertEqual(self.calls, [(10, 12)])

    def test_pause_releases_native_hold(self):
        import threading
        from unittest.mock import Mock, patch
        from core import clicker
        from core.runner import Entry, Task, Step
        pressed, released = threading.Event(), threading.Event()
        r = self.runner
        mouse = Mock()
        mouse.position.return_value = (10, 12)
        mouse.FailSafeException = RuntimeError
        r.click = lambda *args: clicker.deliver(*args, mouse)
        task = Task((Step((10, 12), .05, "hold", hold=5),), .05, 1, "left", self.layout, native=True)
        with patch.object(clicker.win, "user") as user, patch.object(clicker.target_window, "InputCheck"), \
                patch.object(clicker.target_window, "send_left", side_effect=lambda down: (pressed if down else released).set()):
            user.GetAsyncKeyState.return_value = 0
            r.start_sequence([Entry("A", task)], 1)
            try:
                self.assertTrue(pressed.wait(1))
                r.paused.set()
                self.assertTrue(released.wait(1))
                self.assertTrue(r.thread.is_alive())
            finally:
                r.stop()
                self.finish()

    def test_stale_or_bound_profile(self):
        from core.plans import sequence
        from core.runner import Halt
        from core.storage import decode
        profiles = decode("profiles", {"A": dict(points=[[10, 12]])})
        row = ("A", "轮数", 2, profiles["A"])
        task = sequence([row], profiles, {}, self.layout, True)[0].task
        self.assertTrue(task.native)
        self.assertEqual(task.loop_count, 2)
        for data, bindings in [({}, {}), ({"A": dict(points=[])}, {}), (profiles, {"A": object()})]:
            with self.assertRaises(Halt):
                sequence([row], data, bindings, self.layout, False)
