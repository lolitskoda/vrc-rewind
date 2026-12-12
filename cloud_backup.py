import json
import hashlib
import os
import re
import shutil
import socket
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from collector import merge_event
from history_sync import merge_history, read_history_page, validate_history
from lan_sync import read_page, validate_events

STORAGE_ESTIMATE = (
    "Ten years of heavy use is estimated at 2.3 GiB for 1,000 VRChat log events and "
    "1,000 companion records a day. Allow about 5 GiB for growth and a backup in progress. "
    "Cloud version history may use additional space."
)


def detected_folders(environ=None, home=None):
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    candidates = [
        ("OneDrive", environ.get("OneDrive")),
        ("OneDrive for work", environ.get("OneDriveCommercial")),
        ("Personal OneDrive", environ.get("OneDriveConsumer")),
    ]
    try:
        candidates.extend(("OneDrive", path) for path in sorted(home.glob("OneDrive*")))
    except OSError:
        pass
    candidates += [(name, home / name) for name in ("Dropbox", "Google Drive", "iCloudDrive")]
    if environ is os.environ and os.name == "nt":
        candidates.append(("Google Drive", Path("G:/My Drive")))
    appdata = environ.get("APPDATA")
    if appdata:
        try:
            metadata = (Path(appdata) / "Dropbox" / "info.json").read_text(encoding="utf-8")
            entries = json.loads(metadata)
            if isinstance(entries, dict):
                candidates.extend(("Dropbox", entry.get("path")) for entry in entries.values() if isinstance(entry, dict))
        except (OSError, UnicodeError, ValueError):
            pass
    result = {}
    for name, candidate in candidates:
        if not isinstance(candidate, (str, Path)) or not candidate:
            continue
        folder = Path(candidate)
        if folder.is_absolute() and folder.is_dir():
            result.setdefault(folder, name)
    return sorted(((name, folder) for folder, name in result.items()),
                  key=lambda entry: not bool(backup_files(entry[1])))


def backup_directory(folder):
    return folder if folder.name.casefold() == "vrc rewind" else folder / "VRC Rewind"


def backup_files(folder):
    try:
        return sorted(path for path in backup_directory(folder).glob("activity-*.sqlite3")
                      if re.fullmatch(r"activity-[a-zA-Z0-9-]+-[a-f0-9]{16}\.sqlite3", path.name) and path.is_file())
    except OSError:
        return []


def backup_target(db, folder):
    identifier = db.execute("SELECT value FROM sync_state WHERE name='database_id'").fetchone()[0]
    if not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("The Rewind database has an invalid backup ID.")
    hostname = re.sub(r"[^A-Za-z0-9-]+", "-", socket.gethostname()).strip("-")[:32] or "pc"
    return backup_directory(folder) / f"activity-{hostname}-{identifier[:16]}.sqlite3"


def save_backup(db, target, *, cancelled=None):
    if not target.parent.parent.is_dir():
        raise OSError("The selected cloud folder is unavailable.")
    target.parent.mkdir(exist_ok=True)

    def check_cancelled(*_):
        if cancelled and cancelled():
            raise InterruptedError("Cloud backup settings changed.")

    with tempfile.TemporaryDirectory(prefix="vrc-rewind-backup-") as folder:
        snapshot = Path(folder) / "activity.sqlite3"
        with closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy, pages=256, progress=check_cancelled)
            copy.execute("PRAGMA journal_mode=DELETE")
        temporary = target.with_suffix(".tmp")
        try:
            check_cancelled()
            shutil.copyfile(snapshot, temporary)
            check_cancelled()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


def legacy_history(snapshot, tables):
    for table, category, columns in (
        ("rewind_events", "event", "source, stamp, kind, identity, label, instance, amount"),
        ("avatar_lifetime", "lifetime", "source, account, avatar, name, milliseconds"),
        ("avatar_wear", "wear", "source, account, avatar, name, started, ended"),
    ):
        if table in tables:
            for values in snapshot.execute(f"SELECT {columns} FROM {table}"):
                record = [category, *values]
                if category == "event" and isinstance(record[4], str) and record[4].startswith(("https://", "http://")):
                    record[4] = hashlib.sha256(record[4].encode()).hexdigest()
                try:
                    validate_history([record])
                except ValueError:
                    continue
                yield record


def import_cloud_backups(db, folder, *, cancelled=None):
    """Merge read-only snapshots without replacing the active SQLite database."""
    local_id = db.execute("SELECT value FROM sync_state WHERE name='database_id'").fetchone()[0]
    imported = unreadable = 0
    for path in backup_files(folder):
        if cancelled and cancelled():
            break
        try:
            stat = path.stat()
            key = "cloud-peer:" + hashlib.sha256(os.fsencode(path)).hexdigest()
            row = db.execute("SELECT value FROM sync_state WHERE name=?", (key,)).fetchone()
            state = json.loads(row[0]) if row else {}
            signature = [stat.st_size, stat.st_mtime_ns]
            if state.get("signature") == signature:
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as snapshot:
                snapshot.execute("PRAGMA trusted_schema=OFF")
                snapshot.execute("BEGIN")
                identity = snapshot.execute("SELECT value FROM sync_state WHERE name='database_id'").fetchone()[0]
                if identity == local_id:
                    continue
                if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{32}", identity):
                    raise ValueError("Invalid backup identity.")
                if state.get("identity") != identity:
                    state = {"identity": identity}
                tables = {name for name, in snapshot.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                cursor = state.get("activity", 0)
                maximum = snapshot.execute("SELECT coalesce(max(seq),0) FROM shared_events").fetchone()[0]
                if cursor > maximum:
                    cursor = 0
                while cursor < maximum:
                    if cancelled and cancelled():
                        return imported, unreadable
                    cursor, records = read_page(snapshot, cursor)
                    with db:
                        for record in validate_events(records):
                            merge_event(db, record)
                        state["activity"] = cursor
                        db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (key, json.dumps(state)))
                if "history_sync" in tables:
                    cursor = state.get("history", 0)
                    maximum = snapshot.execute("SELECT coalesce(max(seq),0) FROM history_sync").fetchone()[0]
                    if cursor > maximum:
                        cursor = 0
                    while cursor < maximum:
                        if cancelled and cancelled():
                            return imported, unreadable
                        cursor, records, _ = read_history_page(snapshot, cursor)
                        with db:
                            for record in validate_history(records):
                                merge_history(db, record)
                            state["history"] = cursor
                            db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (key, json.dumps(state)))
                else:
                    with db:
                        for record in legacy_history(snapshot, tables):
                            if cancelled and cancelled():
                                return imported, unreadable
                            merge_history(db, record)
                with db:
                    state["signature"] = signature
                    db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (key, json.dumps(state)))
                    db.execute("INSERT OR IGNORE INTO sync_state VALUES ('cloud_rewind_history', '1')")
                imported += 1
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            unreadable += 1
    return imported, unreadable
