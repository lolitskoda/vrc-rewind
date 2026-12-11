import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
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
    """)
    return db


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
                if last is None or offset != last[0]:
                    db.execute("INSERT OR REPLACE INTO progress VALUES (?,?)", (identity, offset))
        except (PermissionError, FileNotFoundError):
            continue
    return len(files)


def live_data(db, year=None):
    events = db.execute("SELECT file, stamp, kind, key, label FROM events ORDER BY file, offset")
    rows = defaultdict(list)
    for file, stamp, kind, key, label in events:
        rows[file].append((stamp, kind, key, label))
    names, visits, people, days, recent = {}, [], {}, set(), []
    for events in rows.values():
        own_names = {label for _, kind, _, label in events if kind == "self"}
        world = pending = ""
        for stamp, kind, key, label in events:
            included = year is None or stamp.startswith(year)
            if kind == "next-name":
                pending = label
            elif kind == "name" and world:
                names[world] = label
            elif kind == "visit":
                if pending:
                    names[key] = pending
                world, pending = key, ""
                if included:
                    visits.append(key)
                    days.add(stamp[:10])
                    recent.append((stamp, kind, key))
            elif kind == "exit":
                world = pending = ""
            elif included and kind in {"joined", "left"} and label not in own_names:
                if kind == "joined":
                    people[key] = label
                days.add(stamp[:10])
                recent.append((stamp, kind, label))
    worlds = Counter(visits)
    recent = [(stamp, kind, names.get(label, label) if kind == "visit" else label)
              for stamp, kind, label in sorted(recent, reverse=True)[:150]]
    return len(visits), len(worlds), len(people), len(days), [(names.get(key, key), count) for key, count in worlds.most_common(20)], recent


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
            year = "strftime('%Y', created_at, 'localtime')"
            for yr, count in db.execute(f"SELECT {year}, count(*) FROM {table} GROUP BY 1"):
                if yr:
                    result.setdefault(yr, {"counts": {}, "worlds": []})["counts"][label] = count
            if table == "gamelog_location" and "world_name" in columns:
                for yr, name, count in db.execute(f"SELECT {year}, world_name, count(*) FROM {table} WHERE trim(world_name) <> '' GROUP BY 1,2 ORDER BY 1,3 DESC"):
                    if yr and len(result[yr]["worlds"]) < 20:
                        result[yr]["worlds"].append((name, count))
    return result
