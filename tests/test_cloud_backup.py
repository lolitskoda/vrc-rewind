import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cloud_backup import backup_target, detected_folders, import_cloud_backups, save_backup
from collector import merge_event, open_store, share_record
from history_sources import combined_history


class CloudBackupTests(unittest.TestCase):
    def test_detects_existing_one_drive_and_dropbox_custom_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            one_drive = root / "OneDrive"
            one_drive.mkdir()
            custom = root / "Team folder"
            custom.mkdir()
            appdata = root / "AppData"
            (appdata / "Dropbox").mkdir(parents=True)
            (appdata / "Dropbox" / "info.json").write_text(json.dumps({"business": {"path": str(custom)}}))
            result = detected_folders({"OneDrive": str(one_drive), "APPDATA": str(appdata)}, root)
            self.assertEqual(result, [("OneDrive", one_drive), ("Dropbox", custom)])

    def test_backup_includes_committed_wal_and_failed_replace_preserves_previous_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cloud = root / "cloud"
            cloud.mkdir()
            with closing(open_store(root / "activity.sqlite3")) as db:
                target = backup_target(db, cloud)
                with db:
                    merge_event(db, ("stream", 1, "2026-11-01T12:00:00", "visit", "wrld_example", "Example"))
                self.assertTrue((root / "activity.sqlite3-wal").is_file())
                save_backup(db, target)
                with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as copy:
                    self.assertEqual(copy.execute("SELECT count(*) FROM shared_events").fetchone()[0], 1)
                    self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                before = target.read_bytes()
                with db:
                    merge_event(db, ("stream", 2, "2026-11-01T13:00:00", "visit", "wrld_example", "Example"))
                with patch.object(Path, "replace", side_effect=PermissionError("Cloud client locked the target")):
                    with self.assertRaises(PermissionError):
                        save_backup(db, target)
                self.assertEqual(target.read_bytes(), before)
                self.assertFalse(target.with_suffix(".tmp").exists())

    def test_one_drive_discovery_and_multiple_pc_backups_merge_without_replacing_local_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cloud = root / "OneDrive"
            cloud.mkdir()
            other = root / "OneDrive - Work"
            other.mkdir()
            with (closing(open_store(root / "pc-a.sqlite3")) as a, closing(open_store(root / "pc-b.sqlite3")) as b,
                  closing(open_store(root / "local.sqlite3")) as local):
                with a:
                    merge_event(a, share_record("output_log_a.txt", 1, ("2026-11-01T12:00:00", "visit", "wrld_a", "")))
                    a.execute("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                              ("vrcx", "2026-11-01T13:00:00", "visit", "wrld_cloud", "Cloud World", "", 1))
                with b:
                    b.execute("INSERT INTO avatar_lifetime VALUES (?,?,?,?,?)",
                              ("vrcx", "usrtest", "avtr_fox", "Fox", 60000))
                    # Older cloud backups predate the separate history queue.
                    b.execute("DROP TABLE history_sync")
                with local:
                    merge_event(local, share_record("output_log_local.txt", 2, ("2026-11-01T14:00:00", "visit", "wrld_local", "")))
                targets = [backup_target(db, cloud) for db in (a, b, local)]
                for db, target in zip((a, b, local), targets):
                    save_backup(db, target)
                checksums = [target.read_bytes() for target in targets]
                self.assertEqual(detected_folders({"OneDrive": str(other)}, root)[0][1], cloud)
                self.assertEqual(import_cloud_backups(local, cloud), (2, 0))
                self.assertEqual(import_cloud_backups(local, cloud), (0, 0))
                self.assertEqual(local.execute("SELECT count(*) FROM shared_events").fetchone()[0], 2)
                month = combined_history(local, [])[("Monthly", "2026-11-01")]["combined"]
                self.assertEqual(month["worlds"], [("Cloud World", 1)])
                self.assertEqual(month["avatar_lifetime"], [("Fox", 60000)])
                self.assertEqual([target.read_bytes() for target in targets], checksums)
