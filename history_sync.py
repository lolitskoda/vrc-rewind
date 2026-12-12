import hashlib
import json
import re
from datetime import datetime

from avatar_history import merge_lifetime
from history_sources import HISTORY_SOURCES, INVITE_METRICS


PAGE = 100
SOURCES = set(HISTORY_SOURCES)
KINDS = ({"visit", "joined", "left", "avatar-switch", "avatar-download", "world-download",
          "avatar-download-estimate", "world-download-estimate", "accessory-download-estimate"}
         | INVITE_METRICS | {spec.label for source in HISTORY_SOURCES.values() for spec in source.tables})


def read_history_page(db, after):
    rows = db.execute("""
        SELECT queue.seq, queue.category, e.source, e.stamp, e.kind, e.identity, e.label, e.instance, e.amount,
               lifetime.source, lifetime.account, lifetime.avatar, lifetime.name, lifetime.milliseconds,
               wear.source, wear.account, wear.avatar, wear.name, wear.started, wear.ended
        FROM history_sync AS queue
        LEFT JOIN rewind_events AS e ON queue.category='event' AND e.rowid=queue.row_number
        LEFT JOIN avatar_lifetime AS lifetime ON queue.category='lifetime' AND lifetime.rowid=queue.row_number
        LEFT JOIN avatar_wear AS wear ON queue.category='wear' AND wear.rowid=queue.row_number
        WHERE queue.seq > ? ORDER BY queue.seq LIMIT ?
    """, (after, PAGE)).fetchall()
    records = []
    for row in rows:
        category = row[1]
        if category == "event" and row[2] is not None and row[4] in KINDS:
            source, stamp, kind, identity, label, instance, amount = row[2:9]
            if identity.startswith(("https://", "http://")):
                identity = hashlib.sha256(identity.encode()).hexdigest()
            if label.startswith(("https://", "http://")):
                label = ""
            records.append([category, source, stamp, kind, identity[:512], label[:1024], instance[:512], amount])
        elif category == "lifetime" and row[9] is not None:
            records.append([category, *row[9:14]])
        elif category == "wear" and row[14] is not None:
            records.append([category, *row[14:20]])
    return (rows[-1][0] if rows else after), records, len(rows) == PAGE


def bounded_text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("Invalid synced history text.")
    value.encode("utf-8")


def validate_history(records):
    if not isinstance(records, list) or len(records) > PAGE:
        raise ValueError("Invalid history batch.")
    for record in records:
        if not isinstance(record, list) or not record or not isinstance(record[0], str):
            raise ValueError("Invalid history record.")
        category = record[0]
        if category == "event" and len(record) == 8:
            _, source, stamp, kind, identity, label, instance, amount = record
            bounded_text(source, 68)
            bounded_text(kind, 64)
            bounded_text(stamp, 24)
            bounded_text(identity, 512)
            bounded_text(label, 1024)
            bounded_text(instance, 512)
            if (source not in SOURCES and not re.fullmatch(r"log:[0-9a-f]{64}", source)
                    or kind not in KINDS or type(amount) is not int or not 0 < amount <= 2**53
                    or identity.startswith(("http://", "https://"))
                    or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?", stamp)
                    or not 2 <= datetime.fromisoformat(stamp).year <= 9998):
                raise ValueError("Invalid synced rewind event.")
        elif (category == "lifetime" and len(record) == 6) or (category == "wear" and len(record) == 7):
            source, account, avatar, name = record[1:5]
            for value, maximum in ((source, 32), (account, 128), (avatar, 128), (name, 1024)):
                bounded_text(value, maximum)
            if source not in SOURCES or not re.fullmatch(r"[a-z0-9_]+", account):
                raise ValueError("Invalid synced avatar source.")
            if category == "lifetime":
                if type(record[5]) is not int or not 0 < record[5] <= 2**53:
                    raise ValueError("Invalid synced avatar duration.")
            else:
                start, end = record[5:7]
                if (any(type(value) not in (int, float) for value in (start, end))
                        or not -62104060800 <= start < end < 253370764800):
                    raise ValueError("Invalid synced avatar session.")
        else:
            raise ValueError("Unknown synced history record.")
    return records


def merge_history(db, record):
    category, *values = record
    if category == "event":
        db.execute("INSERT OR IGNORE INTO rewind_events VALUES (?,?,?,?,?,?,?)", values)
    elif category == "lifetime":
        merge_lifetime(db, *values)
    else:
        db.execute("INSERT OR IGNORE INTO avatar_wear VALUES (?,?,?,?,?,?)", values)
    return hashlib.sha256(json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
