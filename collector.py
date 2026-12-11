import os
import hashlib
import json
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
    try:
        at = datetime.strptime(stamp, "%Y.%m.%d %H:%M:%S").isoformat()
    except ValueError:
        return None
    world = WORLD.match(message)
    person = PERSON.fullmatch(message)
    if world:
        return at, "visit", world[1], ""
    if message.startswith("Entering Room: "):
        return at, "next-name", "", message[15:]
    if message.startswith("Joining or Creating Room: "):
        return at, "name", "", message[26:]
    if person:
        return at, person[1].lower(), person[3] or person[2], person[2]
    if message.endswith('" is local') and message.startswith('Initialized PlayerAPI "'):
        return at, "self", "", message.split('"', 2)[1]
    if message.startswith(("OnPlayerLeftRoom", "OnApplicationQuit")):
        return at, "exit", "", ""
    return None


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
    stamp, kind, key, label = event
    filename = Path(file.rsplit("|", 1)[0]).name.casefold()
    stream = hashlib.sha256(filename.encode()).hexdigest()
    return stream, offset, stamp, kind, key[:512], label[:1024]


def merge_event(db, record):
    identity = hashlib.sha256(json.dumps(list(record), ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    db.execute("INSERT INTO shared_events(identity,stream,offset,stamp,kind,key,label) VALUES (?,?,?,?,?,?,?) "
               "ON CONFLICT(identity) DO NOTHING", (identity, *record))
    return identity


def collect(db, folder):
    files = sorted(folder.glob("output_log*.txt"))
    for path in files:
        try:
            with path.open("rb") as stream, db:
                info = os.fstat(stream.fileno())
                identity = f"{path.resolve()}|{info.st_ctime_ns}"
                last = db.execute("SELECT offset FROM progress WHERE file=?", (identity,)).fetchone()
                offset = last[0] if last else 0
                if offset > info.st_size:
                    db.execute("DELETE FROM events WHERE file=?", (identity,))
                    offset = 0
                stream.seek(offset)
                while stream.tell() < info.st_size:
                    start = stream.tell()
                    line = stream.readline()
                    if not line.endswith(b"\n"):
                        break
                    offset = stream.tell()
                    event = parse(line.decode("utf-8-sig", errors="replace"))
                    if event:
                        db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?)", (identity, start, *event))
                        merge_event(db, share_record(identity, start, event))
                if last is None or offset != last[0]:
                    db.execute("INSERT OR REPLACE INTO progress VALUES (?,?)", (identity, offset))
        except (PermissionError, FileNotFoundError):
            continue
    return len(files)


def period_starts(day):
    return {
        "Weekly": (day - timedelta(days=day.weekday())).isoformat(),
        "Monthly": day.replace(day=1).isoformat(),
        "Yearly": day.replace(month=1, day=1).isoformat(),
    }


def live_data(db, include_recaps=False):
    events = db.execute("SELECT stream, stamp, kind, key, label FROM shared_events ORDER BY stream, offset, stamp")
    rows = defaultdict(list)
    for file, stamp, kind, key, label in events:
        rows[file].append((stamp, kind, key, label))
    names, visits, people, days, recent = {}, [], {}, set(), []
    periods = {}
    periods_by_day = {}
    for events in rows.values():
        own_names = {label for _, kind, _, label in events if kind == "self"}
        world = pending = ""
        for stamp, kind, key, label in events:
            if kind == "next-name":
                pending = label
            elif kind == "name" and world:
                names[world] = label
            elif kind == "visit":
                if pending:
                    names[key] = pending
                world, pending = key, ""
                visits.append(key)
                recent.append((stamp, kind, key))
            elif kind == "exit":
                world = pending = ""
            elif kind in {"joined", "left"} and label not in own_names:
                if kind == "joined":
                    people[key] = label
                recent.append((stamp, kind, label))
            else:
                continue
            if kind != "visit" and (kind not in {"joined", "left"} or label in own_names):
                continue
            day = stamp[:10]
            days.add(day)
            if include_recaps:
                if day not in periods_by_day:
                    periods_by_day[day] = period_starts(date.fromisoformat(day))
                for key_period in periods_by_day[day].items():
                    if key_period not in periods:
                        periods[key_period] = (Counter(), set(), Counter())
                    world_counts, players, calendar = periods[key_period]
                    calendar[day] += 1
                    if kind == "visit":
                        world_counts[key] += 1
                    if kind == "joined":
                        players.add(key)
    worlds = Counter(visits)
    recent = [(stamp, kind, names.get(label, label) if kind == "visit" else label)
              for stamp, kind, label in sorted(recent, reverse=True)[:150]]
    summary = (len(visits), len(worlds), len(people), len(days),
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
            expressions = {
                "Weekly": "date(created_at, 'localtime', 'weekday 0', '-6 days')",
                "Monthly": "date(created_at, 'localtime', 'start of month')",
                "Yearly": "date(created_at, 'localtime', 'start of year')",
            }
            for period, start in expressions.items():
                for day, count in db.execute(f"SELECT {start}, count(*) FROM {table} GROUP BY 1"):
                    if day:
                        result.setdefault((period, day), {"counts": {}, "worlds": []})["counts"][label] = count
                if table == "gamelog_location" and "world_name" in columns:
                    for day, name, count in db.execute(f"SELECT {start}, world_name, count(*) FROM {table} WHERE trim(world_name) <> '' GROUP BY 1,2 ORDER BY 1,3 DESC"):
                        if day and len(result[(period, day)]["worlds"]) < 20:
                            result[(period, day)]["worlds"].append((name, count))
    return result
