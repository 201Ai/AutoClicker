"""Coverage for local backup retention, isolation, and recovery."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from core.storage import AUTO_BACKUP_COUNT, AUTO_BACKUP_DAYS, Store, Backups


class BackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.stores = {k: Store(self.folder, k) for k in ("settings", "profiles")}
        self.manager = Backups(self.folder)
        self.settings = self.stores["settings"].load()
        self.profiles = self.stores["profiles"].load()
        self.profiles["A"] = dict(points=[[10, 30]], loop_count=4)
        self.stores["profiles"].save(self.profiles)
        self.stores["settings"].save(self.settings)

    def test_opacity_clamp_on_disk_and_backup_exchange(self):
        store = self.stores["settings"]
        store.save(dict(self.settings, marker_opacity=0, mini_opacity=120))
        path = self.manager.save(self.profiles, self.settings)
        doc = json.loads(path.read_bytes())
        doc["settings"].update(marker_opacity=0, mini_opacity=120)
        path.write_text(json.dumps(doc))
        imported = self.manager.import_backup(path, lambda *_: None)
        exported = self.folder / "out.json"
        self.manager.export_backup(path, exported)
        for item in (store.path, imported, exported):
            settings = json.loads(item.read_bytes())["settings"]
            self.assertEqual((settings["marker_opacity"], settings["mini_opacity"]), (30, 100))
        self.assertEqual(json.loads(path.read_bytes()), doc)

    def test_snapshot_roundtrip_and_recovery(self):
        f = self.manager.save(self.profiles, self.settings, manual=True)
        self.profiles["A"]["loop_count"] = 88
        self.settings["topmost"] = False
        for k, data in (("profiles", self.profiles), ("settings", self.settings)):
            self.stores[k].save(data)
        self.manager.restore(self.manager.read(f), self.stores)
        self.assertEqual(self.stores["profiles"].load()["A"]["loop_count"], 4)
        self.assertTrue(self.stores["settings"].load().get("topmost", True))
        self.assertTrue(f.exists())
        self.stores["settings"].path.write_text("{broken")
        with self.assertRaises(ValueError):
            self.stores["settings"].load()
        with self.assertRaises(ValueError):
            self.manager.restore(self.manager.read(f), self.stores)
        self.manager.restore(self.manager.read(f), self.stores, recovery=True)
        self.assertTrue(self.stores["settings"].load().get("topmost", True))

    def test_age_count_and_manual_protection(self):
        manual = self.manager.save(self.profiles, self.settings, manual=True)
        automatic = [self.manager.save(self.profiles, self.settings) for _ in range(10)]
        history, stale = self.manager.scan()
        self.assertFalse(stale)
        self.assertEqual(len(history), len(automatic) + 1)
        stamp = time.time() - (AUTO_BACKUP_DAYS + 1) * 86400
        for index, item in enumerate([manual, *automatic]):
            os.utime(item, (stamp + index, stamp + index))
        self.assertEqual(self.manager.scan()[1], automatic[:-AUTO_BACKUP_COUNT][::-1])
        timer = self.manager.last_backup
        another_manual = self.manager.save(self.profiles, self.settings, manual=True)
        self.assertEqual(self.manager.last_backup, timer)
        self.assertTrue(all(item.exists() for item in automatic))
        newest = self.manager.save(self.profiles, self.settings)
        self.assertEqual(set(self.manager.scan()[0]),
                         {newest, manual, another_manual, *automatic[-(AUTO_BACKUP_COUNT - 1):]})
        self.manager.delete(manual)
        self.assertFalse(manual.exists())

    def test_failed_verification_skips_cleanup(self):
        automatic = [self.manager.save(self.profiles, self.settings) for _ in range(AUTO_BACKUP_COUNT + 1)]
        stamp = time.time() - (AUTO_BACKUP_DAYS + 1) * 86400
        for index, item in enumerate(automatic):
            os.utime(item, (stamp + index, stamp + index))
        timer = self.manager.last_backup
        with patch.object(self.manager, "read", side_effect=ValueError("校验失败")):
            with self.assertRaises(ValueError):
                self.manager.save(self.profiles, self.settings)
        self.assertEqual(set(self.manager.directory.iterdir()), set(automatic))
        self.assertEqual(self.manager.last_backup, timer)

    def test_old_backups_stay_when_under_minimum(self):
        automatic = [self.manager.save(self.profiles, self.settings) for _ in range(AUTO_BACKUP_COUNT - 1)]
        stamp = time.time() - (AUTO_BACKUP_DAYS + 1) * 86400
        for index, item in enumerate(automatic):
            os.utime(item, (stamp + index, stamp + index))
        newest = self.manager.save(self.profiles, self.settings)
        self.assertEqual(self.manager.scan(), ([newest, *automatic[::-1]], []))

    def test_cleanup_ignores_unmanaged_files(self):
        self.manager.directory.mkdir()
        for item in (self.folder/"profiles-123.json", self.manager.directory/"profiles-work.json",
                     self.manager.directory/"manual-notes.json", self.manager.directory/"original-settings-notes.bak"):
            item.write_text("keep")
            with self.assertRaises(ValueError):
                self.manager.delete(item)
            self.assertTrue(item.exists())
        self.assertEqual(self.manager.scan(), ([], []))

    def test_same_payload_and_restore_for_both_kinds(self):
        self.profiles["B"] = dict(points=[], hotkey="alt+1", duration=33)
        self.settings.update(mode="follow", current_profile="B", marker_opacity=30, topmost=False,
                             marker_color="绿色", radius=36, arrows=False, coords=False)
        self.settings["follow"]["max_clicks"] = 22
        auto = self.manager.save(self.profiles, self.settings)
        manual = self.manager.save(self.profiles, self.settings, manual=True)
        self.assertEqual(auto.read_bytes(), manual.read_bytes())
        self.assertEqual(set(self.manager.directory.iterdir()), {auto, manual})
        for path in (auto, manual):
            self.stores["profiles"].save({})
            self.stores["settings"].save({})
            data = self.manager.read(path)
            self.manager.restore(data, self.stores)
            self.assertEqual(self.stores["settings"].load(), self.settings)
            self.assertEqual(self.stores["profiles"].load(), data["profiles"])
            self.assertEqual(set(data["profiles"]), {"A", "B"})

    def test_preserve_unverified_files_and_failed_writes(self):
        self.manager.directory.mkdir()
        before = {k: store.path.read_bytes() for k, store in self.stores.items()}
        partial = {"profiles-1.json": before["profiles"], "settings-2.json": before["settings"],
                   "manual-3.json": b'{"version":3,"profiles":{}}',
                   "auto-4.json": b'{"version":3,"profiles":{},"settings":{}}',
                   "original-settings-5.bak": b"{damaged"}
        for name, raw in partial.items():
            (self.manager.directory / name).write_bytes(raw)
        with patch("core.storage.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.manager.save(self.profiles, self.settings)
        self.assertEqual({p.name for p in self.manager.directory.iterdir()}, set(partial))
        with self.assertRaises(ValueError):
            self.manager.restore({"profiles": {}}, self.stores)
        with self.assertRaises(ValueError):
            self.manager.restore({"profiles": {}, "settings": {}}, self.stores)
        newest = self.manager.save(self.profiles, self.settings)
        self.assertEqual({item.name for item in self.manager.directory.iterdir()}, {*partial, newest.name})
        self.assertEqual({k: store.path.read_bytes() for k, store in self.stores.items()}, before)
        self.assertEqual(self.manager.scan(), ([newest], []))

    def test_keep_latest_valid_and_old_full_manual(self):
        auto = self.manager.save(self.profiles, self.settings)
        stamp = time.time() - 9 * 86400
        os.utime(auto, (stamp, stamp))
        legacy = json.loads(auto.read_bytes())
        for field in ("marker_color", "marker_opacity", "radius", "arrows", "coords"):
            del legacy["settings"][field]
        manual = self.manager.directory / "manual-1.json"
        manual.write_text(json.dumps(legacy))
        os.utime(manual, (stamp - 1, stamp - 1))
        self.assertEqual(self.manager.scan(), ([auto, manual], []))
        latest = self.manager.save(self.profiles, self.settings)
        self.assertEqual(self.manager.scan(), ([latest, auto, manual], []))

    def test_external_changes_block_both_writes(self):
        f = self.manager.save(self.profiles, self.settings, manual=True)
        old = self.stores["profiles"].path.read_bytes()
        self.stores["settings"].path.write_text("{}")
        with self.assertRaises(ValueError):
            self.manager.restore(self.manager.read(f), self.stores)
        self.assertEqual(self.stores["profiles"].path.read_bytes(), old)

    def test_failed_second_write_rolls_back_first(self):
        backup = self.manager.save(self.profiles, self.settings, manual=True)
        self.profiles["A"]["loop_count"] = 17
        self.stores["profiles"].save(self.profiles)
        before = self.stores["profiles"].path.read_bytes()
        with patch.object(self.stores["settings"], "write", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.manager.restore(self.manager.read(backup), self.stores)
        self.assertEqual(self.stores["profiles"].path.read_bytes(), before)
        self.assertEqual(self.stores["profiles"].previous, before)
