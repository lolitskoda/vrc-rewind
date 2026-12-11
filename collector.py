import hashlib
import heapq
import json
import os
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_LOGS = Path.home() / "AppData/LocalLow/VRChat/VRChat"
DEFAULT_VRCX = Path(os.environ["APPDATA"]) / "VRCX/VRCX.sqlite3"
STAMP = re.compile(r"^(\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\s+\w+\s+-\s+\[(Behaviour|RoomManager|NetworkManager|Player)\]\s+(.*)$")
WORLD = re.compile(r"Joining (wrld_[\w-]+)")
PERSON = re.compile(r"OnPlayer(Joined|Left) (.+?)(?: \((usr_[\w-]+)\))?$")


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
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO sync_state VALUES ('database_id', ?)", (uuid.uuid4().hex,))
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
                if event := parse(line.decode("utf-8-sig", errors="replace")):
                    merge_event(db, normalized_record(stream_id, offset, event))
                offset += len(line)
            if last is None or offset != last[0]:
                db.execute("INSERT OR REPLACE INTO progress VALUES (?,?)", (identity, offset))
            return signature(info)


def period_starts(day):
    return {
        "Weekly": (day - timedelta(days=day.weekday())).isoformat(),
        "Monthly": day.replace(day=1).isoformat(),
        "Yearly": day.replace(month=1, day=1).isoformat(),
    }


def live_data(db, include_recaps=False):
    events = db.execute("SELECT stream, stamp, kind, key, label FROM shared_events ORDER BY stream, offset, stamp")
    self_names = defaultdict(set)
    for stream, label in db.execute("SELECT stream, label FROM shared_events WHERE kind='self'"):
        self_names[stream].add(label)
    names, worlds, people, days, recent = {}, Counter(), set(), set(), []
    periods = {}
    periods_by_day = {}
    previous_stream = None
    world = pending = ""
    for stream, stamp, kind, key, label in events:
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
        if include_recaps:
            if day not in periods_by_day:
                bins = []
                for key_period in period_starts(date.fromisoformat(day)).items():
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
    if not include_recaps:
        return summary
    recaps = {
        period: (world_counts.total(), len(world_counts), len(players), len(calendar),
                 [(names.get(key, key), count) for key, count in world_counts.most_common(20)],
                 dict(calendar))
        for period, (world_counts, players, calendar) in periods.items()
    }
    return summary, recaps


def vrcx_data(path):
    if not path or not path.is_file():
        return {}
    result = {}
    world_totals = defaultdict(Counter)
    days = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, label in (("gamelog_location", "World visits"), ("gamelog_join_leave", "Player events"),
                             ("gamelog_video_play", "Video events"), ("gamelog_event", "Game events"),
                             ("gamelog_portal_spawn", "Portals")):
            if table not in tables:
                continue
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if "created_at" not in columns:
                continue
            name_column = "world_name" if table == "gamelog_location" and "world_name" in columns else "NULL"
            rows = db.execute(f"SELECT date(created_at, 'localtime'), {name_column}, count(*) "
                              f"FROM {table} GROUP BY 1,2")
            for day, name, count in rows:
                if not day:
                    continue
                if day not in days:
                    try:
                        day_value = date.fromisoformat(day)
                        days[day] = list(period_starts(day_value).items()) if 2 <= day_value.year <= 9998 else []
                    except ValueError:
                        days[day] = []
                for key in days[day]:
                    counts = result.setdefault(key, {"counts": {}, "worlds": []})["counts"]
                    counts[label] = counts.get(label, 0) + count
                    if isinstance(name, str) and name.strip():
                        world_totals[key][name] += count
    for key, totals in world_totals.items():
        result[key]["worlds"] = totals.most_common(20)
    return result
