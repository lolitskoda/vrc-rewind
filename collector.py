import hashlib
import heapq
import json
import os
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from recap_schedule import recap_periods

DEFAULT_LOGS = Path.home() / "AppData/LocalLow/VRChat/VRChat"
STAMP = re.compile(r"^(\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\s+\w+\s+-\s+\[(Behaviour|RoomManager|NetworkManager|Player)\]\s+(.*)$")
WORLD = re.compile(r"Joining (wrld_[\w-]+)(?::(\d+))?")
PERSON = re.compile(r"OnPlayer(Joined|Left) (.+?)(?: \((usr_[\w-]+)\))?$")
AUTHENTICATED = re.compile(r"User Authenticated: (.+?) \((usr_[0-9a-fA-F-]+)\)$")
AVATAR = re.compile(r"Switching (.+) to avatar (.+)")
DOWNLOAD = re.compile(r"Downloaded (avatar|world) (.+?) \(([0-9]+) bytes\)", re.IGNORECASE)
BUNDLE_DOWNLOAD = re.compile(
    r"^(\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\s+\w+\s+-\s+"
    r"\[AssetBundleDownloadManager\] Download for (avatar|world|accessory) "
    r"(?:\(Worn:[01] Dist:[0-9]+(?:\.[0-9]+)?\) )?"
    r"\(([0-9]{1,9}(?:\.[0-9]{1,9})?) MB\) started [\d.]+ seconds? and completed [\d.]+ seconds? after queueing\.$",
    re.IGNORECASE,
)


def parse(line):
    match = STAMP.match(line.strip())
    if not match:
        return None
    stamp, _, message = match.groups()
    world = WORLD.match(message)
    if world:
        record = "visit", world[1], ""
    elif message.startswith("Entering Room: "):
        record = "next-name", "", message[15:]
    elif message.startswith("Joining or Creating Room: "):
        record = "name", "", message[26:]
    elif person := PERSON.fullmatch(message):
        record = person[1].lower(), person[3] or person[2], person[2]
    elif authenticated := AUTHENTICATED.fullmatch(message):
        record = "self", authenticated[2].lower(), authenticated[1].strip()
    elif message.endswith('" is local') and message.startswith('Initialized PlayerAPI "'):
        record = "self", "", message.split('"', 2)[1]
    elif message.startswith(("OnPlayerLeftRoom", "OnApplicationQuit")):
        record = "exit", "", ""
    else:
        return None
    at = stamp.replace(".", "-").replace(" ", "T")
    try:
        if not 2 <= datetime.fromisoformat(at).year <= 9998:
            return None
    except ValueError:
        return None
    return at, *record


def open_store(path):
    db = sqlite3.connect(path, timeout=4)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS progress (
            file TEXT PRIMARY KEY, offset INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            file TEXT, offset INTEGER, stamp TEXT, kind TEXT, key TEXT, label TEXT,
            PRIMARY KEY (file, offset)
        );
        CREATE INDEX IF NOT EXISTS events_stamp ON events(stamp);
        CREATE TABLE IF NOT EXISTS shared_events (
            seq INTEGER PRIMARY KEY, identity TEXT UNIQUE NOT NULL, stream TEXT NOT NULL,
            offset INTEGER NOT NULL, stamp TEXT NOT NULL, kind TEXT NOT NULL,
            key TEXT NOT NULL, label TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS shared_stream ON shared_events(stream, offset, stamp);
        CREATE INDEX IF NOT EXISTS shared_self ON shared_events(stream, label) WHERE kind='self';
        CREATE TABLE IF NOT EXISTS sync_state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS file_seen (
            journal TEXT NOT NULL, identity TEXT NOT NULL, PRIMARY KEY (journal, identity)
        );
        CREATE TABLE IF NOT EXISTS companion_days (
            source TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source, day)
        );
        CREATE TABLE IF NOT EXISTS history_imports (
            source TEXT PRIMARY KEY, path TEXT NOT NULL, scanned_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rewind_events (
            source TEXT NOT NULL, stamp TEXT NOT NULL, kind TEXT NOT NULL, identity TEXT NOT NULL,
            label TEXT NOT NULL, instance TEXT NOT NULL, amount INTEGER NOT NULL,
            PRIMARY KEY(source, stamp, kind, identity, label, instance, amount)
        );
        CREATE TABLE IF NOT EXISTS rewind_visit_context (
            stream TEXT NOT NULL, offset INTEGER NOT NULL, instance TEXT NOT NULL,
            PRIMARY KEY(stream, offset)
        );
        CREATE TABLE IF NOT EXISTS avatar_lifetime (
            source TEXT NOT NULL, account TEXT NOT NULL, avatar TEXT NOT NULL, name TEXT NOT NULL,
            milliseconds INTEGER NOT NULL, PRIMARY KEY(source, account, avatar)
        );
        CREATE TABLE IF NOT EXISTS avatar_wear (
            source TEXT NOT NULL, account TEXT NOT NULL, avatar TEXT NOT NULL, name TEXT NOT NULL,
            started REAL NOT NULL, ended REAL NOT NULL, PRIMARY KEY(source, account, avatar, started, ended)
        );
        CREATE TABLE IF NOT EXISTS history_sync (
            seq INTEGER PRIMARY KEY, category TEXT NOT NULL, row_number INTEGER NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS share_rewind_event AFTER INSERT ON rewind_events BEGIN
            INSERT INTO history_sync(category, row_number) VALUES ('event', new.rowid);
        END;
        CREATE TRIGGER IF NOT EXISTS share_avatar_lifetime AFTER INSERT ON avatar_lifetime BEGIN
            INSERT INTO history_sync(category, row_number) VALUES ('lifetime', new.rowid);
        END;
        CREATE TRIGGER IF NOT EXISTS share_avatar_wear AFTER INSERT ON avatar_wear BEGIN
            INSERT INTO history_sync(category, row_number) VALUES ('wear', new.rowid);
        END;
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO sync_state VALUES ('database_id', ?)", (uuid.uuid4().hex,))
        if not db.execute("SELECT 1 FROM sync_state WHERE name='history_sync_v1'").fetchone():
            for category, table in (("event", "rewind_events"), ("lifetime", "avatar_lifetime"), ("wear", "avatar_wear")):
                db.execute(f"INSERT INTO history_sync(category, row_number) SELECT ?, rowid FROM {table}", (category,))
            db.execute("INSERT INTO sync_state VALUES ('history_sync_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='rewind_events_v1'").fetchone():
            db.execute("DELETE FROM progress")
            db.execute("DELETE FROM history_imports")
            db.execute("INSERT INTO sync_state VALUES ('rewind_events_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='avatar_history_v1'").fetchone():
            db.execute("DELETE FROM history_imports WHERE source IN ('vrcx','vrcx0','vrcs')")
            db.execute("INSERT INTO sync_state VALUES ('avatar_history_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='visit_duration_v1'").fetchone():
            db.execute("DELETE FROM history_imports WHERE source IN ('vrcx','vrcx0','vrcs')")
            db.execute("INSERT INTO sync_state VALUES ('visit_duration_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='bundle_downloads_v1'").fetchone():
            db.execute("DELETE FROM progress")
            db.execute("INSERT INTO sync_state VALUES ('bundle_downloads_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='invite_history_v1'").fetchone():
            db.execute("DELETE FROM history_imports WHERE source IN ('vrcx','vrcx0','vrcs')")
            db.execute("INSERT INTO sync_state VALUES ('invite_history_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='video_titles_v1'").fetchone():
            db.execute("DELETE FROM history_imports")
            db.execute("DELETE FROM progress")
            db.execute("INSERT INTO sync_state VALUES ('video_titles_v1', '1')")
        if not db.execute("SELECT 1 FROM sync_state WHERE name='backfilled'").fetchone():
            rows = db.execute("SELECT file, offset, stamp, kind, key, label FROM events")
            for file, offset, stamp, kind, key, label in rows:
                merge_event(db, share_record(file, offset, (stamp, kind, key, label)))
            db.execute("INSERT INTO sync_state VALUES ('backfilled', '1')")
    return db


def share_record(file, offset, event):
    filename = Path(file.rsplit("|", 1)[0]).name.casefold()
    return normalized_record(hashlib.sha256(filename.encode()).hexdigest(), offset, event)


def normalized_record(stream, offset, event):
    stamp, kind, key, label = event
    return stream, offset, stamp, kind, key[:512], label[:1024]


def merge_event(db, record):
    identity = hashlib.sha256(json.dumps(list(record), ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    db.execute("INSERT INTO shared_events(identity,stream,offset,stamp,kind,key,label) VALUES (?,?,?,?,?,?,?) "
               "ON CONFLICT(identity) DO NOTHING", (identity, *record))
    return identity


def signature(info):
    return info.st_ctime_ns, info.st_mtime_ns, info.st_size


class LogCollector:
    def __init__(self):
        self.folder = None
        self.observed = {}

    def collect(self, db, folder):
        if self.folder != folder:
            self.folder = folder
            self.observed.clear()
        count = 0
        observed = {}
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if not entry.name.lower().startswith("output_log") or not entry.name.lower().endswith(".txt"):
                        continue
                    try:
                        if not entry.is_file():
                            continue
                        count += 1
                        marker = signature(entry.stat())
                        if self.observed.get(entry.name) != marker:
                            marker = self.read_file(db, Path(entry.path))
                        observed[entry.name] = marker
                    except (PermissionError, FileNotFoundError):
                        continue
        except FileNotFoundError:
            pass
        self.observed = observed
        return count

    @staticmethod
    def read_file(db, path):
        with path.open("rb") as stream, db:
            info = os.fstat(stream.fileno())
            identity = f"{path.resolve()}|{info.st_ctime_ns}"
            last = db.execute("SELECT offset FROM progress WHERE file=?", (identity,)).fetchone()
            offset = last[0] if last and last[0] <= info.st_size else 0
            stream.seek(offset)
            stream_id = hashlib.sha256(path.name.casefold().encode()).hexdigest()
            while offset < info.st_size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break
                text = line.decode("utf-8-sig", errors="replace")
                if event := parse(text):
                    merge_event(db, normalized_record(stream_id, offset, event))
                    if event[1] == "visit":
                        message = STAMP.match(text.strip())[3]
                        instance = WORLD.match(message)[2]
                        if instance:
                            db.execute("INSERT OR IGNORE INTO rewind_visit_context VALUES (?,?,?)",
                                       (stream_id, offset, instance))
                elif activity := private_activity(text):
                    if activity[1].endswith("-download-estimate"):
                        stamp, kind, _, label, context, amount = activity
                        activity = stamp, kind, f"{stream_id}:{offset}", label, context, amount
                    db.execute("INSERT OR IGNORE INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                               (f"log:{stream_id}", *activity))
                offset += len(line)
            if last is None or offset != last[0]:
                db.execute("INSERT OR REPLACE INTO progress VALUES (?,?)", (identity, offset))
            return signature(info)


def private_activity(line):
    if bundle := BUNDLE_DOWNLOAD.fullmatch(line.strip()):
        stamp = bundle[1].replace(".", "-").replace(" ", "T")
        try:
            datetime.fromisoformat(stamp)
        except ValueError:
            return None
        amount = int(Decimal(bundle[3]) * 1_000_000)
        if 0 < amount <= 2**40:
            return stamp, f"{bundle[2].lower()}-download-estimate", "", "", "", amount
        return None
    match = STAMP.match(line.strip())
    if not match:
        return None
    stamp, _, message = match.groups()
    stamp = stamp.replace(".", "-").replace(" ", "T")
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if avatar := AVATAR.fullmatch(message):
        return stamp, "avatar-switch", "", avatar[2], avatar[1], 1
    if download := DOWNLOAD.fullmatch(message):
        amount = int(download[3])
        if 0 < amount <= 2**40:
            return stamp, f"{download[1].lower()}-download", "", download[2], "", amount
    return None


def live_data(db, include_recaps=False, *, include_events=False):
    if include_events:
        events = db.execute("""
            SELECT s.stream, s.stamp, s.kind, s.key, s.label, coalesce(c.instance, '')
            FROM shared_events AS s LEFT JOIN rewind_visit_context AS c ON c.stream=s.stream AND c.offset=s.offset
            ORDER BY s.stream, s.offset, s.stamp
        """)
    else:
        events = db.execute("SELECT stream, stamp, kind, key, label, '' FROM shared_events ORDER BY stream, offset, stamp")
    self_names = defaultdict(set)
    for stream, label in db.execute("SELECT stream, label FROM shared_events WHERE kind='self'"):
        self_names[stream].add(label)
    names, worlds, people, days, recent = {}, Counter(), set(), set(), []
    periods = {}
    periods_by_day = {}
    rewind_events = []
    previous_stream = None
    world = pending = ""
    for stream, stamp, kind, key, label, instance in events:
        if stream != previous_stream:
            previous_stream = stream
            own_names = self_names.get(stream, ())
            world = pending = ""
        if kind == "next-name":
            pending = label
            continue
        if kind == "name" and world:
            names[world] = label
            continue
        if kind == "exit":
            world = pending = ""
            continue
        if kind == "visit":
            if pending:
                names[key] = pending
            world, pending = key, ""
            worlds[key] += 1
            activity = stamp, kind, key
        elif kind in {"joined", "left"} and label not in own_names:
            if kind == "joined":
                people.add(key)
            activity = stamp, kind, label
        else:
            continue
        if len(recent) < 150:
            heapq.heappush(recent, activity)
        elif activity > recent[0]:
            heapq.heapreplace(recent, activity)
        day = stamp[:10]
        days.add(day)
        if include_events:
            entity = key if kind == "visit" or key.startswith("usr_") else ""
            rewind_events.append((f"log:{stream}", stamp, kind, entity, label, instance, 1))
        if include_recaps:
            if day not in periods_by_day:
                bins = []
                for key_period in recap_periods(date.fromisoformat(day)):
                    if key_period not in periods:
                        periods[key_period] = (Counter(), set(), Counter())
                    bins.append(periods[key_period])
                periods_by_day[day] = bins
            for world_counts, players, calendar in periods_by_day[day]:
                calendar[day] += 1
                if kind == "visit":
                    world_counts[key] += 1
                if kind == "joined":
                    players.add(key)
    recent = [(stamp, kind, names.get(label, label) if kind == "visit" else label)
              for stamp, kind, label in sorted(recent, reverse=True)]
    summary = (worlds.total(), len(worlds), len(people), len(days),
               [(names.get(key, key), count) for key, count in worlds.most_common(20)], recent)
    if include_events:
        return summary, [(source, stamp, kind, key, names.get(key, key) if kind == "visit" else label, instance, amount)
                         for source, stamp, kind, key, label, instance, amount in rewind_events]
    if not include_recaps:
        return summary
    recaps = {
        period: (world_counts.total(), len(world_counts), len(players), len(calendar),
                 [(names.get(key, key), count) for key, count in world_counts.most_common(20)],
                 dict(calendar))
        for period, (world_counts, players, calendar) in periods.items()
    }
    return summary, recaps
