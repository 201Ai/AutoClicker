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
        f = self.manager.save(self.profiles, self.settings, manual=True)
        for i in range(10):
            self.profiles["A"]["loop_count"] = i
            self.stores["profiles"].save(self.profiles)
            self.settings["geo"] = str(i)
            self.stores["settings"].save(self.settings)
            self.manager.save(self.profiles, self.settings)
        history, stale = self.manager.scan()
        self.assertFalse(stale)
        self.assertEqual(len(history), AUTO_BACKUP_COUNT + 1)
        stamp = time.time() - (AUTO_BACKUP_DAYS + 1) * 86400
        auto = next(item for item in history if item != f)
        for item in (auto, f):
            os.utime(item, (stamp, stamp))
        self.assertEqual(self.manager.scan()[1], [auto])
        self.manager.clean()
        self.assertFalse(auto.exists())
        self.assertTrue(f.exists())
        self.manager.delete(f)
        self.assertFalse(f.exists())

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

    def test_prune_only_incomplete_files_after_successful_write(self):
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
        self.assertEqual(list(self.manager.directory.iterdir()), [newest])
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
        self.manager.clean()
        self.assertEqual(self.manager.scan(), ([auto, manual], []))
        latest = self.manager.save(self.profiles, self.settings)
        self.assertEqual(self.manager.scan(), ([latest, manual], []))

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
