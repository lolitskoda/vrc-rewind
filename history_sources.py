import hashlib
import heapq
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict, deque
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from operator import itemgetter
from pathlib import Path

from avatar_history import SOURCES as AVATAR_SOURCES, avatar_rankings, merge_lifetime, read_avatar_history
from recap_schedule import period_starts, recap_periods

INVITE_TYPES = {
    "invite": "Invites",
    "requestInvite": "Invite requests",
    "inviteResponse": "Invite replies",
    "requestInviteResponse": "Request replies",
}
INVITE_METRICS = {f"{name} {direction}" for name in INVITE_TYPES.values() for direction in ("sent", "received")}
SESSION_EVENTS = {"visit", "joined", "left", "avatar-switch", "Game events", "Video events", "Portals"}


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
    """Import read-only companion records once a week per configured source."""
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
            lifetime, wear = [], []
            if exists and key in AVATAR_SOURCES:
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as source:
                    source.execute("PRAGMA trusted_schema=OFF")
                    lifetime, wear = read_avatar_history(source)
            try:
                events = read_events(key, path) if exists else []
            except ValueError:
                if not (lifetime or wear):
                    raise
                events = []
        except (OSError, sqlite3.Error, ValueError):
            events = []
            lifetime, wear = [], []
            errors.append(f"Could not import {HISTORY_SOURCES[key].name} history.")
        with db:
            db.executemany("INSERT OR IGNORE INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                           ((key, *event) for event in events))
            for avatar in lifetime:
                merge_lifetime(db, key, *avatar)
            db.executemany("INSERT OR IGNORE INTO avatar_wear VALUES (?,?,?,?,?,?)",
                           ((key, *avatar) for avatar in wear))
            db.execute("INSERT OR REPLACE INTO history_imports VALUES (?, ?, ?)", (key, str(path), now))
    if force and not found and not errors:
        return "No companion databases found. Check the paths in Settings."
    return " ".join(errors)


def read_events(key, path):
    records = []
    matched = False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if key in AVATAR_SOURCES:
            records.extend(read_invites(db))
        for spec in HISTORY_SOURCES[key].tables:
            columns = {row[1].lower(): row[1] for row in db.execute(f"PRAGMA table_info({spec.table})")}

            def column(*names):
                return next((f'"{columns[name.lower()]}"' for name in names if name.lower() in columns), "NULL")

            stamp = column(spec.timestamp)
            event_type = column(spec.event_column, "kind")
            if stamp == "NULL" or (spec.event_types and event_type == "NULL"):
                continue
            matched = True
            modifiers = ",'unixepoch','localtime'" if spec.epoch_ms else "" if spec.local_timestamp else ",'localtime'"
            stamp = f"strftime('%Y-%m-%dT%H:%M:%f',{stamp}{'/1000.0' if spec.epoch_ms else ''}{modifiers})"
            world = spec.label in {"World visits", "World join observations"}
            identity = column("world_id", "WorldId") if world else column("user_id", "UserId", "video_id", "video_url")
            label = (column(spec.world_column, "world_name") if world else
                     column("video_name", "Title", "VideoTitle") if spec.label == "Video events" else
                     column("display_name", "user_name"))
            instance = column("location", "instance_id") if world else "NULL"
            payload = column("payload_json", "data")
            duration = column("time") if world and key in AVATAR_SOURCES else "NULL"
            where = ""
            if spec.event_types:
                where = f"WHERE {event_type} IN (" + ",".join("?" for _ in spec.event_types) + ")"
            elif key == "nexus" and spec.table == "presence":
                # Nexus also has the underlying player join events.
                continue
            for at, entity, name, location, raw_kind, data, elapsed in db.execute(
                f"SELECT {stamp}, {identity}, {label}, {instance}, {event_type}, {payload}, {duration} FROM {spec.table} {where}",
                spec.event_types,
            ):
                if not at or not 2 <= int(at[:4]) <= 9998:
                    continue
                entity, name, location = (str(value or "") for value in (entity, name, location))
                raw_kind = str(raw_kind or "").lower()
                kind = "visit" if world else spec.label
                if key == "vrclog" and data:
                    try:
                        payload_data = json.loads(data)
                    except (TypeError, ValueError):
                        continue
                    detail = payload_data.get("world" if world else "player") if isinstance(payload_data, dict) else {}
                    detail = detail if isinstance(detail, dict) else {}
                    entity = str(detail.get("id") or entity)
                    name = str(detail.get("name") or detail.get("display_name") or name)
                    location = str(detail.get("instance_id") or location)
                if not world:
                    if raw_kind in {"onplayerjoined", "join", "player.joined", "first_meet", "meet_again"} or spec.label in {"Player sessions", "Player encounters"}:
                        kind = "joined"
                    elif raw_kind in {"onplayerleft", "leave", "player.left"}:
                        kind = "left"
                    elif raw_kind == "avatar" and isinstance(data, str):
                        kind, name, location = "avatar-switch", data, name
                    elif spec.label == "Video events" or raw_kind == "video":
                        if raw_kind == "video" and spec.label != "Video events":
                            name = ""
                        kind = "Video events"
                        if name:
                            location = "title:v1"
                        entity = entity or str(data or "")
                    elif isinstance(data, str):
                        entity = entity or hashlib.sha256(data.encode()).hexdigest()
                if world and location:
                    world_id, separator, tail = location.partition(":")
                    if separator:
                        entity = entity or world_id
                        location = tail
                    location = location.split("~", 1)[0]
                amount = int(elapsed) if isinstance(elapsed, (int, float)) and 1 < elapsed < 2**53 else 1
                records.append((at, kind, entity, name, location, amount))
    if not matched and not records:
        raise ValueError("No supported activity tables were found.")
    return records


def read_invites(db):
    def account(value):
        return re.sub(r"[-_]", "", value.casefold()) if isinstance(value, str) else ""

    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%_notifications'"):
        match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)_notifications", table)
        if not match:
            continue
        owner = account(match[1])
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if not {"id", "created_at", "type", "sender_user_id", "receiver_user_id"} <= columns:
            continue
        for identifier, stamp, kind, sender, recipient in db.execute(f"""
            SELECT id, strftime('%Y-%m-%dT%H:%M:%f', created_at, 'localtime'),
                   type, sender_user_id, receiver_user_id
            FROM "{table}" WHERE type IN ('invite','requestInvite','inviteResponse','requestInviteResponse')
        """):
            if not identifier or not stamp or not 2 <= int(stamp[:4]) <= 9998:
                continue
            sender, recipient = account(sender), account(recipient)
            if sender == owner and recipient and recipient != owner:
                direction = "sent"
            elif sender and sender != owner and recipient in {"", owner}:
                direction = "received"
            else:
                continue
            yield stamp, f"{INVITE_TYPES[kind]} {direction}", str(identifier), "", "", 1


def distinct_events(rows, *, chronological=False):
    """Match nearby observations one-to-one across sources, never within one source."""
    indexed = {}
    active = deque()
    window = timedelta(seconds=5)
    ordered = rows if chronological else sorted(rows, key=itemgetter(1, 0))
    for source, stamp, kind, entity, label, context, amount in ordered:
        time = datetime.fromisoformat(stamp)
        cutoff = time - window
        while active and active[0]["time"] < cutoff:
            expired = active.popleft()
            for alias in expired["aliases"]:
                bucket = indexed[alias]
                del bucket[id(expired)]
                if not bucket:
                    del indexed[alias]
            yield expired
        if kind == "Video events":
            if context != "title:v1":
                label = ""
            context = ""
        identity = (hashlib.sha256(entity.encode()).hexdigest() if entity.startswith(("https://", "http://"))
                    else entity.casefold())
        name = label.strip().casefold() if label != entity else ""
        aliases = [(kind, prefix, value) for prefix, value in (("id", identity), ("name", name)) if value]
        if kind == "Video events":
            aliases.append((kind, source, stamp))
        candidates = {}
        for alias in aliases:
            for event in indexed.get(alias, {}).values():
                exact_record = (time == event["time"] and context == event["context"] and
                                ((identity and identity == event["identity"]) or
                                 (not identity and not event["identity"] and name) or
                                 (kind == "Video events" and (not identity or not event["identity"])
                                  and bool(name) != event["named"])))
                if ((source not in event["sources"] or exact_record)
                        and (not kind.endswith("-download") or amount == event["amount"])
                        and (not identity or not event["identity"] or identity == event["identity"])
                        and (not context or not event["context"] or context.casefold() == event["context"].casefold())):
                    candidates[id(event)] = event
        if candidates:
            event = max(candidates.values(), key=itemgetter("time"))
            event["identity"] = event["identity"] or identity
            event["context"] = event["context"] or context
            event["amount"] = max(event["amount"], amount)
            if name and not event["named"]:
                event["label"] = label
                event["named"] = True
        else:
            event = dict(time=time, stamp=stamp, kind=kind, identity=identity, label=label or entity,
                         context=context, amount=amount, sources=set(), aliases=set(), named=bool(name))
            active.append(event)
        event["sources"].add(source)
        for alias in aliases:
            if alias not in event["aliases"]:
                event["aliases"].add(alias)
                indexed.setdefault(alias, {})[id(event)] = event
    yield from active


def combined_history(db, live_events, own_display_name=""):
    days = {}
    for day, payload in db.execute("""
        SELECT day, payload FROM companion_days AS old
        WHERE NOT EXISTS (SELECT 1 FROM rewind_events AS current
                          WHERE current.source=old.source AND current.stamp >= old.day
                            AND current.stamp < old.day || 'Z')
    """):
        value = json.loads(payload)
        counts, worlds = days.setdefault(day, (Counter(), Counter()))
        counts |= Counter(value["counts"])
        worlds |= Counter(dict(value["worlds"]))
    actual = defaultdict(lambda: (Counter(), Counter()))
    extras = defaultdict(lambda: (Counter(), Counter(), Counter(), Counter()))
    world_time = defaultdict(Counter)
    timed_visits = Counter()
    longest_visits = {}
    hours = defaultdict(Counter)
    videos = defaultdict(Counter)
    sessions_by_day = defaultdict(list)
    local_accounts = db.execute("SELECT DISTINCT key, label FROM shared_events WHERE kind='self'").fetchall()
    self_names = {label.strip().casefold() for _, label in local_accounts if label.strip()}
    if own_display_name.strip():
        self_names.add(own_display_name.strip().casefold())
    metrics = {"visit": "World visits", "joined": "Player events", "left": "Player events",
               "avatar-switch": "Avatar switches",
               "avatar-download": "Avatar downloads", "world-download": "World downloads",
               "avatar-download-estimate": "Avatar downloads", "world-download-estimate": "World downloads",
               "accessory-download-estimate": "Accessory downloads"}
    order = itemgetter(1, 0)
    live_ordered = sorted(live_events, key=order)
    self_ids = {key.casefold() for key, _ in local_accounts if key.casefold().startswith("usr_")}
    if self_names or self_ids:
        aliases_by_id = defaultdict(set)
        ids_by_name = defaultdict(set)
        for identity, label in db.execute("""
            SELECT identity, label FROM rewind_events WHERE kind IN ('joined', 'left')
            UNION
            SELECT key, label FROM shared_events WHERE kind IN ('joined', 'left')
        """):
            identity, label = identity.casefold(), label.strip().casefold()
            if label and identity.startswith("usr_"):
                aliases_by_id[identity].add(label)
                ids_by_name[label].add(identity)
        for name in self_names:
            candidates = ids_by_name.get(name, set())
            if len(candidates) == 1:
                self_ids.update(candidates)
        for identity in self_ids:
            self_names.update(aliases_by_id[identity])
    stored = db.execute("SELECT source, stamp, kind, identity, label, instance, amount "
                        "FROM rewind_events ORDER BY stamp, source")
    observations = heapq.merge(stored, live_ordered, key=order)
    for event in distinct_events(observations, chronological=True):
        day = event["stamp"][:10]
        kind, label = event["kind"], event["label"]
        if kind in {"muted", "unmuted"}:
            continue
        if kind in {"joined", "left"} and (label.strip().casefold() in self_names or event["identity"] in self_ids):
            continue
        counts, worlds = actual[day]
        people, avatars, own_avatars, downloads = extras[day]
        counts[metrics.get(kind, kind)] += 1
        hours[day][event["time"].hour] += 1
        if kind in SESSION_EVENTS:
            session_time = event["time"]
            sessions = sessions_by_day[day]
            if not sessions or (session_time - sessions[-1]["last"]).total_seconds() > 45 * 60:
                sessions.append({"first": session_time, "last": session_time, "events": 0, "worlds": Counter()})
            session = sessions[-1]
            session["last"] = session_time
            session["events"] += 1
        if kind == "visit" and label:
            worlds[label] += 1
            sessions_by_day[day][-1]["worlds"][label] += 1
            if event["amount"] > 1:
                world_time[day][label] += event["amount"]
                timed_visits[day] += 1
                longest_visits[day] = max(longest_visits.get(day, (0, "")), (event["amount"], label))
        elif kind == "joined" and label:
            people[label] += 1
        elif kind == "avatar-switch" and label:
            avatars[label] += 1
            if event["context"].strip().casefold() in self_names:
                own_avatars[label] += 1
        elif kind in {"avatar-download", "world-download", "avatar-download-estimate",
                      "world-download-estimate", "accessory-download-estimate"}:
            downloads[kind] += event["amount"]
        elif kind == "Video events" and event["named"]:
            videos[day][label] += 1
    for day, (counts, worlds) in actual.items():
        legacy_counts, legacy_worlds = days.setdefault(day, (Counter(), Counter()))
        days[day] = legacy_counts | counts, legacy_worlds | worlds
    periods = defaultdict(lambda: (Counter(), Counter(), {}, Counter(), Counter(), Counter(), Counter(), {}))
    period_world_time = defaultdict(Counter)
    period_videos = defaultdict(Counter)
    period_hours = defaultdict(Counter)
    period_timed_visits = Counter()
    period_longest_visits = {}
    period_sessions = defaultdict(list)
    for day, (counts, worlds) in days.items():
        counts["World visits"] = max(counts.get("World visits", 0), worlds.total())
        for key in recap_periods(date.fromisoformat(day)):
            totals, ranking, calendar, people, avatars, own_avatars, downloads, details = periods[key]
            totals.update(counts)
            ranking.update(worlds)
            calendar[day] = counts.total()
            for target, values in zip((people, avatars, own_avatars, downloads), extras[day]):
                target.update(values)
            details[day] = dict(counts)
            period_world_time[key].update(world_time[day])
            period_videos[key].update(videos[day])
            period_hours[key].update(hours[day])
            period_timed_visits[key] += timed_visits[day]
            period_longest_visits[key] = max(period_longest_visits.get(key, (0, "")), longest_visits.get(day, (0, "")))
        if sessions_by_day.get(day):
            day_sessions = [
                {"day": day, "first": entry["first"].strftime("%H:%M"), "last": entry["last"].strftime("%H:%M"),
                 "elapsed": round((entry["last"] - entry["first"]).total_seconds() * 1000),
                 "events": entry["events"], "world": next(iter(entry["worlds"].most_common(1)), ("", 0))[0]}
                for entry in sessions_by_day[day]
            ]
            for key in recap_periods(date.fromisoformat(day)):
                period_sessions[key].extend(day_sessions)
    lifetime, worn = avatar_rankings(db, self_ids)
    result = {
        key: {"combined": {"counts": {**counts, "Active days": len(calendar)},
                            "worlds": worlds.most_common(20), "calendar": calendar, "people": people.most_common(10),
                            "avatars": avatars.most_common(10), "own_avatars": own_avatars.most_common(10),
                            "downloads": dict(downloads), "days": details,
                            "unique_worlds": len(worlds), "revisited_worlds": sum(count > 1 for count in worlds.values()),
                            "unique_people": len(people), "encounters": people.total(),
                            "repeat_encounters": sum(count > 1 for count in people.values())}}
        for key, (counts, worlds, calendar, people, avatars, own_avatars, downloads, details) in periods.items()
    }
    keys = worn.keys() | result.keys()
    if lifetime and not keys:
        keys = set(period_starts(date.today()).items())
    for key in keys:
        if key not in result:
            result[key] = {"combined": {"counts": {}, "worlds": [], "calendar": {}, "people": [],
                                        "avatars": [], "own_avatars": [], "downloads": {}, "days": {}}}
        summary = result[key]
        summary["combined"]["avatar_lifetime"] = lifetime
        summary["combined"]["avatar_wear"] = worn.get(key, [])
        summary["combined"]["world_time"] = period_world_time[key].most_common(10)
        summary["combined"]["world_time_total"] = period_world_time[key].total()
        summary["combined"]["videos"] = period_videos[key].most_common(10)
        summary["combined"]["unique_videos"] = len(period_videos[key])
        summary["combined"]["busiest_hour"] = next(iter(period_hours[key].most_common(1)), None)
        summary["combined"]["timed_visits"] = period_timed_visits[key]
        summary["combined"]["longest_visit"] = period_longest_visits.get(key, (0, ""))
        summary["combined"]["sessions"] = sorted(period_sessions[key], key=lambda row: (row["day"], row["first"]))
    return result
