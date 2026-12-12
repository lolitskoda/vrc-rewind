import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from recap_schedule import recap_periods


SOURCES = {"vrcx", "vrcx0", "vrcs"}
TABLE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)_(avatar_history|avatar_wear_log)")


def merge_lifetime(db, source, account, avatar, name, milliseconds):
    previous = db.execute("SELECT name, milliseconds FROM avatar_lifetime WHERE source=? AND account=? AND avatar=?",
                          (source, account, avatar)).fetchone()
    if previous:
        if name == avatar or (milliseconds <= previous[1] and previous[0] != avatar):
            name = previous[0]
        milliseconds = max(milliseconds, previous[1])
    if previous != (name, milliseconds):
        db.execute("INSERT OR REPLACE INTO avatar_lifetime VALUES (?,?,?,?,?)",
                   (source, account, avatar, name, milliseconds))


def read_avatar_history(db):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cache = {}
    if "cache_avatar" in tables:
        columns = {row[1] for row in db.execute("PRAGMA table_info(cache_avatar)")}
        if {"id", "name"} <= columns:
            cache = dict(db.execute("SELECT id, name FROM cache_avatar"))
    lifetime, wear = [], []
    for table in sorted(tables):
        match = TABLE.fullmatch(table)
        if not match:
            continue
        account, category = match.groups()
        account = account.lower()
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if category == "avatar_history" and {"avatar_id", "time"} <= columns:
            for avatar, milliseconds in db.execute(f'SELECT avatar_id, time FROM "{table}" WHERE time > 0'):
                if isinstance(avatar, str) and isinstance(milliseconds, (float, int)) and 0 < milliseconds < 2**53:
                    lifetime.append((account, avatar, cache.get(avatar) or avatar, int(milliseconds)))
        elif category == "avatar_wear_log" and {"avatar_id", "started_at", "ended_at"} <= columns:
            for avatar, start, end in db.execute(f'SELECT avatar_id, started_at, ended_at FROM "{table}"'):
                if not isinstance(avatar, str):
                    continue
                try:
                    start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
                    if start.tzinfo is None or end.tzinfo is None or not 2 <= start.year <= end.year <= 9998:
                        continue
                    if end <= start:
                        continue
                except (ValueError, TypeError, OverflowError):
                    continue
                wear.append((account, avatar, cache.get(avatar) or avatar, start.timestamp(), end.timestamp()))
    return lifetime, wear


def avatar_rankings(db, self_ids):
    totals = list(db.execute("SELECT account, avatar, name, milliseconds FROM avatar_lifetime"))
    sessions = list(db.execute("SELECT account, avatar, name, started, ended FROM avatar_wear"))
    accounts = {row[0] for row in totals + sessions}
    selected = {re.sub(r"[-_]", "", user_id) for user_id in self_ids} & accounts
    if len(selected) != 1:
        if len(accounts) != 1:
            return [], {}
        selected = accounts
    account = next(iter(selected))
    names, lifetime, wear = {}, Counter(), defaultdict(list)
    for owner, avatar, name, milliseconds in totals:
        if owner == account:
            if name != avatar or avatar not in names:
                names[avatar] = name
            lifetime[avatar] = max(lifetime[avatar], milliseconds)
    for owner, avatar, name, start, end in sessions:
        if owner == account:
            if name != avatar or avatar not in names:
                names[avatar] = name
            wear[avatar].append((start, end))
    periods = defaultdict(Counter)
    for avatar, intervals in wear.items():
        merged = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        for start, end in merged:
            while start < end:
                day = datetime.fromtimestamp(start).date()
                midnight = datetime.combine(day + timedelta(days=1), time.min).timestamp()
                boundary = min(end, midnight)
                for key in recap_periods(day):
                    periods[key][avatar] += round((boundary - start) * 1000)
                start = boundary
    return ([(names[avatar], value) for avatar, value in lifetime.most_common(10)],
            {key: [(names[avatar], value) for avatar, value in counts.most_common(10)]
             for key, counts in periods.items()})
