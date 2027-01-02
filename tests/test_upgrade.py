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
