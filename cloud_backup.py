import json
import os
import re
import shutil
import socket
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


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
    return [(name, folder) for folder, name in result.items()]


def backup_target(db, folder):
    identifier = db.execute("SELECT value FROM sync_state WHERE name='database_id'").fetchone()[0]
    if not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("The Rewind database has an invalid backup ID.")
    hostname = re.sub(r"[^A-Za-z0-9-]+", "-", socket.gethostname()).strip("-")[:32] or "pc"
    return folder / "VRC Rewind" / f"activity-{hostname}-{identifier[:16]}.sqlite3"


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
