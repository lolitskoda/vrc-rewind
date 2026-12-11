import json
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from recap_schedule import recap_periods


@dataclass(frozen=True)
class HistoryTable:
    table: str
    label: str
    timestamp: str
    epoch_ms: bool = False
    world_column: str = ""
    event_types: tuple = ()
    event_column: str = "type"
    local_timestamp: bool = False


VRCX_TABLES = (
    HistoryTable("gamelog_location", "World visits", "created_at", world_column="world_name"),
    HistoryTable("gamelog_join_leave", "Player events", "created_at"),
    HistoryTable("gamelog_video_play", "Video events", "created_at"),
    HistoryTable("gamelog_event", "Game events", "created_at"),
    HistoryTable("gamelog_portal_spawn", "Portals", "created_at"),
)


@dataclass(frozen=True)
class HistorySource:
    name: str
    filename: str
    default_folder: str
    tables: tuple


HISTORY_SOURCES = {
    "vrcx": HistorySource("VRCX", "VRCX.sqlite3", "VRCX", VRCX_TABLES),
    "vrcx0": HistorySource("VRCX-0", "VRCX-0.sqlite3", "VRCX-0", VRCX_TABLES),
    "vrcs": HistorySource("VRCS", "VRCS.sqlite3", "VRCS", VRCX_TABLES),
    "vrcnext": HistorySource("VRCNext", "VRCNData.db", "VRCNext", (
        HistoryTable("events", "World visits", "timestamp", world_column="world_name", event_types=("instance_join",)),
        HistoryTable("events", "Recorded encounters", "timestamp", event_types=("first_meet", "meet_again")),
        HistoryTable("friend_events", "Friend events", "timestamp"),
    )),
    "vrctimeline": HistorySource("VRCTimeline", "vrchat_activity.db", "VRCTimeline", (
        HistoryTable("WorldVisits", "World visits", "JoinedAt", world_column="WorldName", local_timestamp=True),
        HistoryTable("PlayerSessions", "Player sessions", "JoinedAt", local_timestamp=True),
        HistoryTable("NotificationRecords", "Notifications", "ReceivedAt", local_timestamp=True),
        HistoryTable("VideoRecords", "Video events", "DetectedAt", local_timestamp=True),
    )),
    "vrclog": HistorySource("vrclog-companion", "vrclog.sqlite", "vrclog", (
        HistoryTable("observations", "World join observations", "occurred_at", event_types=("world.joining_observed",)),
        HistoryTable("observations", "Player events", "occurred_at", event_types=("player.joined", "player.left")),
    )),
    "activity_tools": HistorySource("VRChat Activity Tools", "VRChatActivityLog.db", "", (
        HistoryTable("ActivityLogs", "World visits", "Timestamp", world_column="WorldName",
                     event_types=(0,), event_column="ActivityType", local_timestamp=True),
        HistoryTable("ActivityLogs", "Player encounters", "Timestamp", event_types=(1,),
                     event_column="ActivityType", local_timestamp=True),
    )),
    "vrcx_ng": HistorySource("VRCX-NG", "vrcx-ng.db", "", (
        HistoryTable("feed_events", "Feed events", "created_at", epoch_ms=True),
        HistoryTable("notifications", "Notifications", "created_at", epoch_ms=True),
    )),
    "nexus": HistorySource("Nexus export", "nexus.db", "", (
        HistoryTable("gamelog_location", "World visits", "ts", epoch_ms=True, world_column="world_name"),
        HistoryTable("gamelog_event", "Game events", "ts", epoch_ms=True),
        HistoryTable("presence", "Presence records", "joined_ts", epoch_ms=True),
    )),
}


def vrcx0_folder(default):
    pointer = default / "VRCX-0.data-dir.json"
    try:
        with pointer.open("rb") as file:
            value = json.loads(file.read(16384))
        custom = Path(value["data_dir"])
        if custom.is_absolute() and (custom / HISTORY_SOURCES["vrcx0"].filename).is_file():
            return custom
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return default


def default_source_paths(roaming=None, local=None):
    roaming = Path(os.environ["APPDATA"]) if roaming is None else roaming
    local = Path(os.environ.get("LOCALAPPDATA") or roaming) if local is None else local
    defaults = {}
    for key, source in HISTORY_SOURCES.items():
        if not source.default_folder:
            continue
        folder = (local if key == "vrclog" else roaming) / source.default_folder
        if key == "vrcx0":
            folder = vrcx0_folder(folder)
        path = folder / source.filename
        if key == "vrctimeline" and not path.is_file() and (folder / "vrctimeline.db").is_file():
            path = folder / "vrctimeline.db"
        defaults[key] = path
    return defaults


def history_paths(config, defaults):
    settings = config.get("history_sources")
    configured = settings.copy() if isinstance(settings, dict) else {}
    if "vrcx" not in configured and "vrcx" in config:
        configured["vrcx"] = config["vrcx"]
    paths = {}
    for key, source in HISTORY_SOURCES.items():
        value = configured.get(key, defaults.get(key))
        if value is None:
            continue
        path = Path(value) if isinstance(value, (str, Path)) and value else None
        paths[key] = path / source.filename if path and path.is_dir() else path
    return paths


def read_history(key, path, *, daily=False):
    result = {}
    world_totals = defaultdict(Counter)
    days = {}
    matched = False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {}
        for spec in HISTORY_SOURCES[key].tables:
            if spec.table not in tables:
                continue
            if spec.table not in columns:
                columns[spec.table] = {row[1] for row in db.execute(f"PRAGMA table_info({spec.table})")}
            available = columns[spec.table]
            if spec.timestamp not in available or (spec.event_types and spec.event_column not in available):
                continue
            matched = True
            if spec.epoch_ms:
                stamp = f"date({spec.timestamp}/1000.0,'unixepoch','localtime')"
            elif spec.local_timestamp:
                stamp = f"date({spec.timestamp})"
            else:
                stamp = f"date({spec.timestamp},'localtime')"
            name_column = spec.world_column if spec.world_column in available else "NULL"
            where = ""
            if spec.event_types:
                where = f"WHERE {spec.event_column} IN (" + ",".join("?" for _ in spec.event_types) + ")"
            rows = db.execute(f"SELECT {stamp}, {name_column}, count(*) "
                              f"FROM {spec.table} {where} GROUP BY 1,2", spec.event_types)
            for day, name, count in rows:
                if not day:
                    continue
                if day not in days:
                    try:
                        day_value = date.fromisoformat(day)
                        days[day] = ([day] if daily else list(recap_periods(day_value))) if 2 <= day_value.year <= 9998 else []
                    except ValueError:
                        days[day] = []
                for period in days[day]:
                    counts = result.setdefault(period, {"counts": {}, "worlds": []})["counts"]
                    counts[spec.label] = counts.get(spec.label, 0) + count
                    if isinstance(name, str) and name.strip():
                        world_totals[period][name] += count
    if not matched:
        raise ValueError("No supported activity tables were found.")
    for period, totals in world_totals.items():
        result[period]["worlds"] = totals.most_common(None if daily else 20)
    return result


def import_history(db, paths, now, *, force=False):
    """Import read-only companion summaries once a week per configured source."""
    errors = []
    found = False
    for key, path in paths.items():
        if path is None:
            continue
        previous = db.execute("SELECT path, scanned_at FROM history_imports WHERE source=?", (key,)).fetchone()
        if not force and previous and previous[0] == str(path) and now - previous[1] < 7 * 86400:
            continue
        try:
            exists = path.is_file()
            found |= exists
            days = read_history(key, path, daily=True) if exists else {}
        except (OSError, sqlite3.Error, ValueError):
            days = {}
            errors.append(f"Could not import {HISTORY_SOURCES[key].name} history.")
        with db:
            for day, value in days.items():
                db.execute("INSERT OR REPLACE INTO companion_days VALUES (?, ?, ?)",
                           (key, day, json.dumps(value, ensure_ascii=False)))
            db.execute("INSERT OR REPLACE INTO history_imports VALUES (?, ?, ?)", (key, str(path), now))
    if force and not found and not errors:
        return "No companion databases found. Check the paths in Settings."
    return " ".join(errors)


def combined_history(db, live_days):
    days = {}
    for day, payload in db.execute("SELECT day, payload FROM companion_days"):
        value = json.loads(payload)
        counts, worlds = days.setdefault(day, (Counter(), Counter()))
        counts |= Counter(value["counts"])
        worlds |= Counter(dict(value["worlds"]))
    for day, (live_counts, live_worlds) in live_days.items():
        counts, worlds = days.setdefault(day, (Counter(), Counter()))
        counts |= live_counts
        worlds |= live_worlds
    periods = {}
    for day, (counts, worlds) in days.items():
        counts["World visits"] = max(counts.get("World visits", 0), worlds.total())
        for key in recap_periods(date.fromisoformat(day)):
            totals, ranking, calendar = periods.setdefault(key, (Counter(), Counter(), {}))
            totals.update(counts)
            ranking.update(worlds)
            calendar[day] = counts.total()
    return {
        key: {"combined": {"counts": {**counts, "Active days": len(calendar)},
                            "worlds": worlds.most_common(20), "calendar": calendar}}
        for key, (counts, worlds, calendar) in periods.items()
    }
