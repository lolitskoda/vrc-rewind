import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cloud_backup import backup_target, detected_folders, save_backup
from collector import merge_event, open_store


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
