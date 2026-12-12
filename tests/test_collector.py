import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from collector import LogCollector, live_data, merge_event, open_store, parse, private_activity, share_record
from history_sources import read_history


def log(message, stamp="2026.12.09 12:00:00"):
    return f"{stamp} Log - [Behaviour] {message}\n"


class CollectorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = open_store(self.root / "activity.sqlite3")
        self.addCleanup(self.db.close)
        self.scanner = LogCollector()

    def test_parser_matches_supported_events_and_rejects_noise(self):
        self.assertEqual(parse(log("OnPlayerJoined A Player (usr_abc)"))[1:], ("joined", "usr_abc", "A Player"))
        self.assertEqual(parse(log("Entering Room: Skyline"))[1:], ("next-name", "", "Skyline"))
        self.assertEqual(parse(log("Joining or Creating Room: Skyline"))[1:], ("name", "", "Skyline"))
        self.assertEqual(parse(log("OnPlayerLeftRoom"))[1], "exit")
        self.assertEqual(parse(log('Initialized PlayerAPI "Me" is local'))[1:], ("self", "", "Me"))
        self.assertIsNone(parse(log("OnPlayerJoined:<noise>")))
        self.assertIsNone(parse(log("Joining wrld_abc", "2026.02.30 00:00:00")))

    def test_bundle_downloads_only_count_completed_log_lines(self):
        prefix = "2026.12.07 23:40:00 Log - [AssetBundleDownloadManager] "
        start = prefix + "Starting download of Avatar @ 2.15 MB, 0 still queued."
        complete = prefix + ("Download for avatar (Worn:0 Dist:8.01) (2.15 MB) "
                             "started 0.01 seconds and completed 0.29 seconds after queueing.")
        self.assertIsNone(private_activity(start))
        self.assertEqual(private_activity(complete)[1:], ("avatar-download-estimate", "", "", "", 2150000))
        path = self.root / "output_log_bundle.txt"
        path.write_text("\n".join([start, complete, complete]) + "\n", encoding="utf-8")
        self.scanner.collect(self.db, self.root)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rewind_events").fetchone()[0], 2)

    def test_partial_line_restart_and_unchanged_scan(self):
        file = self.root / "output_log_example.txt"
        file.write_text(log("Entering Room: Test World") + log("Joining wrld_abc")[:-1], encoding="utf-8")
        self.assertEqual(self.scanner.collect(self.db, self.root), 1)
        self.assertEqual(live_data(self.db)[0], 0)
        with patch.object(self.scanner, "read_file", wraps=self.scanner.read_file) as read:
            self.scanner.collect(self.db, self.root)
            read.assert_not_called()
        with file.open("a", encoding="utf-8") as stream:
            stream.write("\n")
        self.scanner.collect(self.db, self.root)
        LogCollector().collect(self.db, self.root)
        self.assertEqual(live_data(self.db)[:5], (1, 1, 0, 1, [("Test World", 1)]))

    def test_room_names_self_exclusion_and_period_boundaries(self):
        file = self.root / "output_log_example.txt"
        file.write_text(
            log("Joining wrld_first", "2026.12.05 23:58:00")
            + log("Joining or Creating Room: First", "2026.12.05 23:58:01")
            + log("OnPlayerJoined Me (usr_self)", "2026.12.05 23:59:00")
            + log('Initialized PlayerAPI "Me" is local', "2026.12.05 23:59:01")
            + log("Entering Room: Second", "2026.12.06 00:00:01")
            + log("Joining wrld_second", "2026.12.06 00:01:00")
            + log("OnPlayerJoined Friend (usr_friend)", "2026.12.06 00:01:01"),
            encoding="utf-8",
        )
        self.scanner.collect(self.db, self.root)
        total, recaps = live_data(self.db, True)
        self.assertEqual(total[:4], (2, 2, 1, 2))
        self.assertEqual(recaps[("Weekly", "2026-11-29")][:5], (1, 1, 0, 1, [("First", 1)]))
        self.assertEqual(recaps[("Weekly", "2026-12-06")][:5], (1, 1, 1, 1, [("Second", 1)]))
        self.assertEqual(recaps[("Monthly", "2026-12-01")][:4], (2, 2, 1, 2))
        self.assertNotIn(("Yearly", "2026-01-01"), recaps)

    def test_legacy_events_are_migrated_once(self):
        legacy = self.root / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy)) as old, old:
            old.execute("CREATE TABLE events(file,offset,stamp,kind,key,label, PRIMARY KEY(file,offset))")
            old.execute("INSERT INTO events VALUES (?,?,?,?,?,?)",
                        (r"C:\legacy\output_log_old.txt|1", 1, "2026-12-09T12:00:00", "visit", "wrld_old", ""))
        for _ in range(2):
            with closing(open_store(legacy)) as migrated:
                self.assertEqual(live_data(migrated)[0], 1)

    def test_recent_activity_is_bounded_and_ordered(self):
        with self.db:
            for minute in range(240):
                stamp = f"2026-12-09T{minute // 60:02d}:{minute % 60:02d}:00"
                merge_event(self.db, share_record("output_log_example.txt|1", minute,
                                                 (stamp, "joined", str(minute), str(minute))))
        result = live_data(self.db)
        self.assertEqual(result[2], 240)
        self.assertEqual(len(result[5]), 150)
        self.assertEqual(result[5][0][-1], "239")
        self.assertEqual(result[5][-1][-1], "90")

    def test_switching_log_folders_preserves_existing_records(self):
        first, second = self.root / "first", self.root / "second"
        first.mkdir()
        second.mkdir()
        (first / "output_log_one.txt").write_text(log("Joining wrld_first"), encoding="utf-8")
        (second / "output_log_two.txt").write_text(log("Joining wrld_second"), encoding="utf-8")
        for folder in (first, second, first):
            self.scanner.collect(self.db, folder)
        self.assertEqual(live_data(self.db)[:2], (2, 2))


class VrcxTests(unittest.TestCase):
    def test_aggregates_periods_read_only_and_counts_unnamed_worlds(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "VRCX.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("CREATE TABLE gamelog_location(created_at,world_name);"
                                 "CREATE TABLE gamelog_join_leave(created_at);"
                                 "CREATE TABLE gamelog_video_play(wrong_column);")
                db.executemany("INSERT INTO gamelog_location VALUES (?,?)", [
                    ("2026-12-09T15:00:00", "Town"),
                    ("2026-12-09T15:10:00", None),
                    ("2026-12-10T15:00:00", "Town"),
                    ("2025-11-09T15:00:00", "Hill"),
                    ("invalid", "Ignore"),
                ])
                db.execute("INSERT INTO gamelog_join_leave VALUES ('2026-12-09T15:00:00')")
            before = path.read_bytes()
            result = read_history("vrcx", path)
            for key in (("Weekly", "2026-12-06"), ("Monthly", "2026-12-01")):
                self.assertEqual(result[key]["counts"], {"World visits": 3, "Player events": 1})
                self.assertEqual(result[key]["worlds"], [("Town", 2)])
            self.assertEqual(result[("Yearly", "2025-01-01")]["worlds"], [("Hill", 1)])
            self.assertNotIn(("Yearly", "2026-01-01"), result)
            self.assertEqual(path.read_bytes(), before)
