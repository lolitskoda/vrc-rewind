import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from collector import LogCollector, live_data, open_store
from history_sources import combined_history, default_source_paths, history_paths, import_history, read_history


class HistorySourcesTests(unittest.TestCase):
    def test_sessions_split_on_idle_time_and_ignore_invite_only_activity(self):
        events = [
            ("vrcx", "2026-11-12T18:00:00", "visit", "wrld_sample", "Sample", "", 1),
            ("vrcx", "2026-11-12T18:10:00", "joined", "usr_fixture", "Friend", "", 1),
            ("vrcx", "2026-11-12T18:50:00", "Invites received", "notice", "", "", 1),
            ("vrcx", "2026-11-12T19:05:00", "visit", "wrld_other", "Other", "", 1),
            ("vrcx", "2026-11-13T09:00:00", "Invites received", "notice2", "", "", 1),
        ]
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            with db:
                db.executemany("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)", events)
            sessions = combined_history(db, [])[("Monthly", "2026-11-01")]["combined"]["sessions"]
            self.assertEqual([(row["first"], row["events"]) for row in sessions], [("18:00", 2), ("19:05", 1)])
            self.assertEqual(sessions[0]["elapsed"], 600000)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def create(self, filename, script):
        path = self.root / filename
        with closing(sqlite3.connect(path)) as db:
            db.executescript(script)
        return path

    def test_weekly_import_persists_when_source_is_missing_and_manual_sync_bypasses_schedule(self):
        path = self.create("VRCX.sqlite3", """
            CREATE TABLE gamelog_location(created_at, world_name);
            INSERT INTO gamelog_location VALUES ('2026-11-12T18:00:00Z', 'Original');
        """)
        paths = {"vrcx": path}
        key = "Monthly", "2026-11-01"
        store = self.root / "activity.sqlite3"
        with closing(open_store(store)) as db:
            self.assertFalse(import_history(db, paths, 1))
            with closing(sqlite3.connect(path)) as source, source:
                source.execute("INSERT INTO gamelog_location VALUES ('2026-11-13T18:00:00Z', 'Later')")
            import_history(db, paths, 2)
            self.assertEqual(combined_history(db, {})[key]["combined"]["counts"]["World visits"], 1)
            import_history(db, paths, 3, force=True)
            self.assertEqual(combined_history(db, {})[key]["combined"]["counts"]["World visits"], 2)
        path.unlink()
        with closing(open_store(store)) as db:
            import_history(db, paths, 7 * 86400 + 4)
            self.assertEqual(combined_history(db, {})[key]["combined"]["counts"]["World visits"], 2)

    def test_matches_cross_source_events_and_keeps_repeat_sessions_and_highlights(self):
        stamp = datetime(2026, 11, 12, 18, tzinfo=timezone.utc)
        local = stamp.astimezone()
        first = stamp.isoformat()
        duplicate = stamp.replace(second=3).isoformat()
        second = stamp.replace(hour=20).isoformat()
        vrcx = self.create("VRCX.sqlite3", f"""
            CREATE TABLE gamelog_location(created_at, world_id, world_name, location);
            INSERT INTO gamelog_location VALUES ('{first}', 'wrld_test', 'Example', 'wrld_test:100');
            INSERT INTO gamelog_location VALUES ('{second}', 'wrld_test', 'Example', 'wrld_test:100');
        """)
        vrcx0 = self.create("VRCX-0.sqlite3", f"""
            CREATE TABLE gamelog_location(created_at, world_id, world_name, location);
            INSERT INTO gamelog_location VALUES ('{duplicate}', 'wrld_test', 'Example', 'wrld_test:100');
            INSERT INTO gamelog_location VALUES ('{duplicate}', 'wrld_test', 'Example', 'wrld_test:200');
        """)
        vrcnext = self.create("VRCNData.db", f"""
            CREATE TABLE events(timestamp, type, world_id, world_name, location);
            INSERT INTO events VALUES ('{duplicate}', 'instance_join', 'wrld_test', 'Example', 'wrld_test:100');
            INSERT INTO events VALUES ('{second}', 'instance_join', 'wrld_only', 'Companion-only world', 'wrld_only:900');
        """)
        lines = [
            'Initialized PlayerAPI "Test Me" is local',
            "Entering Room: Example", "Joining wrld_test",
            "OnPlayerJoined Another Person (usr_other)", "Switching Test Me to avatar Fox",
            "OnPlayerMuted Another Person (usr_other)", "OnPlayerUnmuted Another Person (usr_other)",
            "Downloaded avatar avtr_test (1048576 bytes)", "Downloaded world wrld_test (524288 bytes)",
        ]
        (self.root / "output_log_fixture.txt").write_text("".join(
            f"{local:%Y.%m.%d %H:%M:%S} Log - [Behaviour] {line}\n" for line in lines), encoding="utf-8")
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            import_history(db, {"vrcx": vrcx, "vrcx0": vrcx0, "vrcnext": vrcnext}, 5)
            LogCollector().collect(db, self.root)
            _, live = live_data(db, include_events=True)
            report = combined_history(db, live)[("Monthly", "2026-11-01")]["combined"]
            self.assertEqual(report["worlds"], [("Example", 3), ("Companion-only world", 1)])
            self.assertEqual(report["people"], [("Another Person", 1)])
            self.assertEqual(report["own_avatars"], [("Fox", 1)])
            self.assertNotIn("Mutes", report["counts"])
            self.assertNotIn("Unmutes", report["counts"])
            self.assertEqual(report["downloads"], {"avatar-download": 1048576, "world-download": 524288})

    def test_people_ranking_excludes_the_local_player_and_their_old_name(self):
        path = self.create("VRCX.sqlite3", """
            CREATE TABLE gamelog_join_leave(created_at, type, display_name, user_id);
            INSERT INTO gamelog_join_leave VALUES
                ('2026-11-12T18:00:00Z', 'OnPlayerJoined', 'Current Name', 'usr_self'),
                ('2026-11-12T19:00:00Z', 'OnPlayerJoined', 'Former Name', 'usr_self'),
                ('2026-11-13T18:00:00Z', 'OnPlayerJoined', 'Current Name', 'usr_self'),
                ('2026-11-13T18:01:00Z', 'OnPlayerJoined', 'Friend', 'usr_friend');
        """)
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            import_history(db, {"vrcx": path}, 1)
            key = "Monthly", "2026-11-01"
            fallback = combined_history(db, [], " current name ")[key]["combined"]
            self.assertEqual(fallback["people"], [("Friend", 1)])
            db.execute("INSERT INTO shared_events(identity,stream,offset,stamp,kind,key,label) VALUES (?,?,?,?,?,?,?)",
                       ("login", "log", 0, "2026-11-12T18:00:00", "self", "", "Current Name"))
            automatic = combined_history(db, [])[key]["combined"]
            self.assertEqual(automatic["people"], [("Friend", 1)])

    def test_video_titles_use_media_metadata_and_login_uuid_identifies_former_name(self):
        path = self.create("VRCX.sqlite3", """
            CREATE TABLE gamelog_video_play(created_at, video_id, video_name, display_name);
            INSERT INTO gamelog_video_play VALUES ('2026-11-12T18:00:00Z', 'fixture', 'Actual title', 'Former Name');
            INSERT INTO gamelog_video_play VALUES ('2026-11-12T18:01:00Z', 'untitled', '', 'Another player');
            CREATE TABLE gamelog_join_leave(created_at, type, display_name, user_id);
            INSERT INTO gamelog_join_leave VALUES ('2026-11-12T18:02:00Z', 'OnPlayerJoined', 'Former Name', 'usr_abc');
            INSERT INTO gamelog_join_leave VALUES ('2026-11-12T18:03:00Z', 'OnPlayerJoined', 'Friend', 'usr_friend');
        """)
        log = self.root / "output_log_local.txt"
        log.write_text("2026.11.12 17:00:00 Log - [Behaviour] User Authenticated: New Name (usr_abc)\n")
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            import_history(db, {"vrcx": path}, 1)
            LogCollector().collect(db, self.root)
            stamp = db.execute("SELECT stamp FROM rewind_events WHERE identity='fixture'").fetchone()[0]
            with db:
                db.execute("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                           ("vrcx", stamp, "Video events", "fixture", "Former Name", "", 1))
                db.execute("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                           ("vrcx", stamp, "avatar-switch", "", "Fox", "Former Name", 1))
            summary = combined_history(db, [])[("Monthly", "2026-11-01")]["combined"]
            self.assertEqual(summary["counts"]["Video events"], 2)
            self.assertEqual(summary["videos"], [("Actual title", 1)])
            self.assertEqual(summary["people"], [("Friend", 1)])
            self.assertEqual(summary["own_avatars"], [("Fox", 1)])

    def test_avatar_history_resolves_cached_names_and_keeps_lifetime_separate_from_wear(self):
        vrcx = self.create("VRCX.sqlite3", """
            CREATE TABLE cache_avatar(id TEXT, name TEXT);
            INSERT INTO cache_avatar VALUES ('avtr_fox', 'Fox');
            CREATE TABLE usrtest_avatar_history(avatar_id TEXT, created_at TEXT, time INTEGER);
            INSERT INTO usrtest_avatar_history VALUES ('avtr_fox', '2026-11-12T18:00:00Z', 7200000);
        """)
        start = datetime(2026, 11, 30, 23, 30).astimezone().isoformat()
        end = datetime(2026, 12, 1, 0, 30).astimezone().isoformat()
        vrcx0 = self.create("VRCX-0.sqlite3", f"""
            CREATE TABLE usrtest_avatar_history(avatar_id TEXT, created_at TEXT, time INTEGER);
            INSERT INTO usrtest_avatar_history VALUES ('avtr_fox', '{start}', 3600000);
            CREATE TABLE usrtest_avatar_wear_log(avatar_id TEXT, started_at TEXT, ended_at TEXT);
            INSERT INTO usrtest_avatar_wear_log VALUES ('avtr_fox', '{start}', '{end}');
        """)
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            self.assertFalse(import_history(db, {"vrcx": vrcx, "vrcx0": vrcx0}, 1))
            data = combined_history(db, [])
            for stamp in ("2026-11-01", "2026-12-01"):
                summary = data[("Monthly", stamp)]["combined"]
                self.assertEqual(summary["avatar_wear"], [("Fox", 1800000)])
                self.assertEqual(summary["avatar_lifetime"], [("Fox", 7200000)])
                self.assertEqual(summary["own_avatars"], [])

    def test_invite_notifications_keep_direction_and_dedupe_across_companions(self):
        schema = """
            CREATE TABLE usrown_notifications(id TEXT, created_at TEXT, type TEXT,
                                               sender_user_id TEXT, receiver_user_id TEXT);
            INSERT INTO usrown_notifications VALUES
                ('not_1','2026-11-12T18:00:00Z','invite','usr_friend','usr_own'),
                ('not_2','2026-11-12T18:01:00Z','requestInvite','usr_own','usr_friend'),
                ('not_3','2026-11-12T18:02:00Z','requestInviteResponse','usr_friend','usr_own'),
                ('not_4','2026-11-12T18:03:00Z','invite','usr_friend',NULL),
                ('not_5','2026-11-12T18:04:00Z','invite','usr_friend','usr_someone_else');
        """
        paths = {"vrcx": self.create("VRCX.sqlite3", schema), "vrcx0": self.create("VRCX-0.sqlite3", schema)}
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            self.assertFalse(import_history(db, paths, 1))
            counts = combined_history(db, [])[("Monthly", "2026-11-01")]["combined"]["counts"]
            self.assertEqual(counts["Invites received"], 2)
            self.assertEqual(counts["Invite requests sent"], 1)
            self.assertEqual(counts["Request replies received"], 1)
            self.assertNotIn("Invites sent", counts)

    def test_vrcx_variants_share_the_game_log_schema(self):
        path = self.create("history.sqlite3", """
            CREATE TABLE gamelog_location(created_at, world_name, owner_id);
            CREATE TABLE gamelog_join_leave(created_at, type, display_name, owner_id);
            INSERT INTO gamelog_location VALUES ('2026-11-12T18:00:00Z', 'Skyline', 1);
            INSERT INTO gamelog_join_leave VALUES ('2026-11-12T18:01:00Z', 'OnPlayerJoined', 'Example', 1);
        """)
        for key in ("vrcx", "vrcx0", "vrcs"):
            result = read_history(key, path)[("Monthly", "2026-11-01")]
            self.assertEqual(result["counts"], {"World visits": 1, "Player events": 1})
            self.assertEqual(result["worlds"], [("Skyline", 1)])

    def test_vrcnext_counts_only_instance_joins_as_visits(self):
        path = self.create("VRCNData.db", """
            CREATE TABLE events(timestamp, type, world_name);
            CREATE TABLE friend_events(timestamp, type);
            INSERT INTO events VALUES
              ('2026-11-12T18:00:00Z', 'instance_join', 'Town'),
              ('2026-11-12T18:01:00Z', 'photo', 'Town'),
              ('2026-11-12T18:02:00Z', 'first_meet', 'Town');
            INSERT INTO friend_events VALUES ('2026-11-12T18:00:00Z', 'gps');
        """)
        metadata = read_history("vrcnext", path)[("Monthly", "2026-11-01")]
        self.assertEqual(metadata["worlds"], [("Town", 1)])
        self.assertEqual(metadata["counts"], {"World visits": 1, "Recorded encounters": 1, "Friend events": 1})

    def test_nexus_and_vrcx_ng_convert_epoch_milliseconds(self):
        stamp = int(datetime(2026, 11, 12, 18, tzinfo=timezone.utc).timestamp() * 1000)
        nexus = self.create("nexus-export.sqlite3", f"""
            CREATE TABLE gamelog_location(ts, world_name);
            CREATE TABLE gamelog_event(ts, kind);
            CREATE TABLE presence(joined_ts);
            INSERT INTO gamelog_location VALUES ({stamp}, 'Island');
            INSERT INTO gamelog_event VALUES ({stamp}, 'join');
            INSERT INTO presence VALUES ({stamp});
        """)
        ng = self.create("vrcx-ng.db", f"""
            CREATE TABLE feed_events(created_at, world_name);
            CREATE TABLE notifications(created_at);
            INSERT INTO feed_events VALUES ({stamp}, 'Friend location');
            INSERT INTO notifications VALUES ({stamp});
        """)
        week = "Weekly", "2026-11-08"
        self.assertEqual(read_history("nexus", nexus)[week]["worlds"], [("Island", 1)])
        self.assertEqual(read_history("nexus", nexus)[week]["counts"],
                         {"World visits": 1, "Game events": 1, "Presence records": 1})
        self.assertEqual(read_history("vrcx_ng", ng)[week],
                         {"counts": {"Feed events": 1, "Notifications": 1}, "worlds": []})

    def test_vrctimeline_and_activity_tools_keep_local_calendar_dates(self):
        timeline = self.create("vrchat_activity.db", """
            CREATE TABLE WorldVisits(JoinedAt, WorldName);
            CREATE TABLE PlayerSessions(JoinedAt);
            INSERT INTO WorldVisits VALUES ('2026-11-01 00:05:00', 'Rooftop');
            INSERT INTO PlayerSessions VALUES ('2026-11-01 00:07:00');
        """)
        legacy = self.create("VRChatActivityLog.db", """
            CREATE TABLE ActivityLogs(Timestamp, WorldName, ActivityType INTEGER);
            INSERT INTO ActivityLogs VALUES
              ('2026-11-01 00:05:00', 'Bridge', 0),
              ('2026-11-01 00:07:00', NULL, 1),
              ('2026-11-01 00:08:00', NULL, 2);
        """)
        month = "Monthly", "2026-11-01"
        self.assertEqual(read_history("vrctimeline", timeline)[month],
                         {"counts": {"World visits": 1, "Player sessions": 1}, "worlds": [("Rooftop", 1)]})
        self.assertEqual(read_history("activity_tools", legacy)[month],
                         {"counts": {"World visits": 1, "Player encounters": 1}, "worlds": [("Bridge", 1)]})

    def test_vrclog_reads_selected_observation_types_without_payload(self):
        path = self.create("vrclog.sqlite", """
            CREATE TABLE observations(occurred_at, type, payload_json);
            INSERT INTO observations VALUES
              ('2026-11-12T18:00:00Z', 'world.joining_observed', '{"world":"Test"}'),
              ('2026-11-12T18:00:00Z', 'world.entering_observed', ''),
              ('2026-11-12T18:00:00Z', 'player.joined', ''),
              ('2026-11-12T18:00:00Z', 'player.left', ''),
              ('2026-11-12T18:00:00Z', 'media.resource_resolved', '');
        """)
        result = read_history("vrclog", path)[("Monthly", "2026-11-01")]
        self.assertEqual(result, {"counts": {"World join observations": 1, "Player events": 2}, "worlds": []})

    def test_defaults_follow_vrcx0_pointer_and_keep_legacy_config(self):
        default = self.root / "VRCX-0"
        default.mkdir()
        custom = self.root / "custom profile"
        custom.mkdir()
        database = custom / "VRCX-0.sqlite3"
        database.touch()
        (default / "VRCX-0.data-dir.json").write_text(json.dumps({"data_dir": str(custom)}))
        defaults = default_source_paths(self.root, self.root / "Local")
        self.assertEqual(defaults["vrcx0"], database)
        self.assertEqual(defaults["vrclog"], self.root / "Local" / "vrclog" / "vrclog.sqlite")
        legacy = str(self.root / "older.sqlite3")
        self.assertEqual(history_paths({"vrcx": legacy}, defaults)["vrcx"], Path(legacy))
        self.assertIsNone(history_paths({"vrcx": legacy, "history_sources": {"vrcx": ""}}, defaults)["vrcx"])
        self.assertNotIn("nexus", defaults)
        self.assertNotIn("vrcx_ng", defaults)

    def test_bad_companion_does_not_block_another_and_the_file_is_read_only(self):
        good = self.create("VRCX-0.sqlite3", """
            CREATE TABLE gamelog_location(created_at, world_name);
            INSERT INTO gamelog_location VALUES ('2026-11-12T18:00:00Z', 'Town');
        """)
        invalid = self.root / "nexus.db"
        invalid.write_bytes(b"unreadable fixture")
        before = good.read_bytes()
        with closing(open_store(self.root / "activity.sqlite3")) as db:
            status = import_history(db, {"vrcx0": good, "nexus": invalid}, 0)
            data = combined_history(db, {})
            self.assertEqual(data[("Yearly", "2026-01-01")]["combined"]["worlds"], [("Town", 1)])
            self.assertIn("Could not import Nexus", status)
        self.assertEqual(good.read_bytes(), before)
        self.assertEqual(invalid.read_bytes(), b"unreadable fixture")
