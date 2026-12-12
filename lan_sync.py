import base64
import hashlib
import http.client
import ipaddress
import json
import msvcrt
import os
import re
import socket
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from collector import merge_event
from history_sync import merge_history, read_history_page, validate_history

PORT = 47842
PAGE = 100
MAX_BODY = 1024 * 1024
PATH = "/rewind-sync/v1"
REQUEST = b"VRCRewind LAN request v1"
RESPONSE = b"VRCRewind LAN response v1"
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX32 = re.compile(r"[0-9a-f]{32}")
LAN_RANGES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                          "169.254.0.0/16", "127.0.0.0/8")))
KINDS = {"visit", "next-name", "name", "self", "joined", "left", "exit"}
FILE_SUFFIX = ".rewind-sync"
FILE_FORMAT = "VRCRewind shared activity v1"
HISTORY_FILE_FORMAT = "VRCRewind shared history v1"
MAX_LINE = 16 * 1024


def is_lan(address):
    try:
        resolved = ipaddress.IPv4Address(address)
    except ipaddress.AddressValueError:
        return False
    return any(resolved in network for network in LAN_RANGES)


def local_addresses():
    try:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        return []
    preferred = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            # UDP connect selects a local route here without sending traffic.
            route.connect(("192.0.2.1", 9))
            preferred = route.getsockname()[0]
    except OSError:
        pass
    return sorted(
        (address for address in addresses if is_lan(address) and not address.startswith("127.")),
        key=lambda address: (address != preferred, ipaddress.IPv4Address(address).is_link_local, address),
    )


def make_code(address, secret):
    if len(secret) != 32 or not is_lan(address):
        raise ValueError("Choose a private IPv4 address on this computer.")
    raw = ipaddress.IPv4Address(address).packed + secret
    return "RW1-" + base64.urlsafe_b64encode(raw).decode("ascii")


def read_code(code):
    match = re.fullmatch(r"RW1-([a-zA-Z0-9_-]{48})", code.strip())
    if not match:
        raise ValueError("Paste the complete pairing code from the host.")
    raw = base64.urlsafe_b64decode(match[1])
    address = str(ipaddress.IPv4Address(raw[:4]))
    if not is_lan(address):
        raise ValueError("The host address must be on a private local network.")
    return address, raw[4:]


def encode(cipher, context, data):
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    nonce = os.urandom(12)
    return nonce + cipher.encrypt(nonce, raw, context)


def decode(cipher, context, envelope):
    value = json.loads(cipher.decrypt(envelope[:12], envelope[12:], context))
    if not isinstance(value, dict):
        raise ValueError("Invalid sync message.")
    return value


def cursor(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("Invalid sync cursor.")
    return value


def validate_events(events):
    if not isinstance(events, list) or len(events) > PAGE:
        raise ValueError("Invalid sync batch.")
    for record in events:
        if not isinstance(record, list) or len(record) != 6:
            raise ValueError("Invalid activity record.")
        stream, offset, stamp, kind, key, label = record
        cursor(offset)
        if (not isinstance(stream, str) or not HEX64.fullmatch(stream)
                or not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", stamp)
                or not isinstance(kind, str) or kind not in KINDS or not isinstance(key, str) or len(key) > 512
                or not isinstance(label, str) or len(label) > 1024):
            raise ValueError("Invalid activity record.")
        if not 2 <= datetime.fromisoformat(stamp).year <= 9998:
            raise ValueError("Invalid activity date.")
        key.encode("utf-8")
        label.encode("utf-8")
    return events


def read_page(db, after):
    rows = db.execute("SELECT seq,stream,offset,stamp,kind,key,label FROM shared_events "
                      "WHERE seq>? ORDER BY seq LIMIT ?", (after, PAGE)).fetchall()
    return (rows[-1][0] if rows else after), [list(row[1:]) for row in rows]


def database_id(db):
    return db.execute("SELECT value FROM sync_state WHERE name='database_id'").fetchone()[0]


def respond(db, message, share_history=False):
    events = validate_events(message["events"])
    known = message["database"]
    after = cursor(message["after"])
    identity = database_id(db)
    history = message.get("history") if share_history else None
    if history is not None and not isinstance(history, dict):
        raise ValueError("Invalid history request.")
    if history is not None:
        history_after = cursor(history["after"])
        incoming_history = validate_history(history["events"])
    with db:
        for record in events:
            merge_event(db, record)
        if history is not None:
            for record in incoming_history:
                merge_history(db, record)
            if incoming_history:
                db.execute("INSERT OR IGNORE INTO sync_state VALUES ('synced_rewind_history', '1')")
    next_cursor, outgoing = read_page(db, after if known == identity else 0)
    reply = {"database": identity, "next": next_cursor, "events": outgoing}
    if history is not None:
        next_history, outgoing_history, more = read_history_page(db, history_after if known == identity else 0)
        reply["history"] = {"next": next_history, "events": outgoing_history, "more": more}
    return reply


class LanHost(HTTPServer):
    allow_reuse_address = True

    def __init__(self, address, secret, database, port=PORT, share_history=False):
        self.cipher = AESGCM(secret)
        self.database = database
        self.exchanges = 0
        self.share_history = share_history
        super().__init__((address, port), LanHandler)
        self.timeout = 1.0

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(4)
        return connection, address

    def handle_error(self, request, client_address):
        # A dropped connection must not expose activity or credentials in logs.
        return


class LanHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != PATH or not is_lan(self.client_address[0]):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 28 <= length <= MAX_BODY:
                self.send_error(413)
                return
            envelope = self.rfile.read(length)
            message = decode(self.server.cipher, REQUEST, envelope)
            with closing(sqlite3.connect(self.server.database, timeout=4)) as db:
                reply = respond(db, message, self.server.share_history)
            payload = encode(self.server.cipher, RESPONSE + envelope[:12], reply)
        except InvalidTag:
            self.send_error(403)
            return
        except (KeyError, ValueError, RecursionError):
            self.send_error(400)
            return
        except (sqlite3.Error, OSError, TypeError):
            self.send_error(503)
            return
        self.server.exchanges += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


def exchange(db, address, secret, port=PORT, share_history=False):
    state_key = "peer:" + hashlib.sha256(address.encode() + secret + str(port).encode()).hexdigest()
    row = db.execute("SELECT value FROM sync_state WHERE name=?", (state_key,)).fetchone()
    known, sent, received = json.loads(row[0]) if row else ("", 0, 0)
    upload_cursor, events = read_page(db, sent)
    message = {"database": known, "after": received, "events": events}
    history_key = f"{state_key}:history"
    if share_history:
        history_row = db.execute("SELECT value FROM sync_state WHERE name=?", (history_key,)).fetchone()
        history_sent, history_received, confirmed = json.loads(history_row[0]) if history_row else (0, 0, False)
        next_history, upload_history, more_upload = (read_history_page(db, history_sent) if confirmed
                                                     else (history_sent, [], False))
        message["history"] = {"after": history_received, "events": upload_history}
    cipher = AESGCM(secret)
    payload = encode(cipher, REQUEST, message)
    connection = http.client.HTTPConnection(address, port, timeout=5)
    with closing(connection):
        connection.request("POST", PATH, body=payload, headers={"Content-Type": "application/octet-stream"})
        response = connection.getresponse()
        if response.status == 403:
            raise PermissionError("The pairing code was rejected. Copy a new code from the host.")
        if response.status != 200:
            raise OSError(f"The host returned HTTP {response.status}.")
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError("Sync response exceeded its size limit.")
    reply = decode(cipher, RESPONSE + payload[:12], raw)
    identity = reply["database"]
    if not isinstance(identity, str) or not HEX32.fullmatch(identity):
        raise ValueError("Invalid host identity.")
    after = cursor(reply["next"])
    incoming = validate_events(reply["events"])
    # Reset the upload cursor if the host started a new activity database.
    if known and identity != known:
        upload_cursor = 0
    if incoming or (identity, upload_cursor, after) != (known, sent, received):
        with db:
            for record in incoming:
                merge_event(db, record)
            db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)",
                       (state_key, json.dumps([identity, upload_cursor, after])))
    more_history = False
    if share_history and isinstance(reply.get("history"), dict):
        history = reply["history"]
        history_incoming = validate_history(history["events"])
        history_after = cursor(history["next"])
        if known and identity != known:
            next_history = 0
        state = (next_history, history_after, True)
        if history_incoming or state != (history_sent, history_received, confirmed):
            with db:
                for record in history_incoming:
                    merge_history(db, record)
                if history_incoming:
                    db.execute("INSERT OR IGNORE INTO sync_state VALUES ('synced_rewind_history', '1')")
                db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (history_key, json.dumps(state)))
        more_history = more_upload or bool(history.get("more")) or not confirmed
    elif share_history and confirmed:
        state = (0, 0, False) if known != identity else (history_sent, history_received, False)
        with db:
            db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (history_key, json.dumps(state)))
    return len(incoming) == PAGE or len(events) == PAGE or more_history or (bool(known) and identity != known)


def shared_file_path(value):
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != FILE_SUFFIX:
        raise ValueError(f"Choose an absolute path ending in {FILE_SUFFIX}.")
    return path


def file_line(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"


def sync_file(db, value, *, history=False):
    path = shared_file_path(value)
    file_format = HISTORY_FILE_FORMAT if history else FILE_FORMAT
    validate = validate_history if history else validate_events
    merge = merge_history if history else merge_event
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_BINARY)
    with os.fdopen(fd, "r+b") as stream:
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise OSError("The file is busy. Rewind will retry shortly.") from error
        line = stream.readline(MAX_LINE)
        if not line:
            line = file_line({"format": file_format, "id": uuid.uuid4().hex})
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            header = json.loads(line)
            if not line.endswith(b"\n") or header["format"] != file_format or not HEX32.fullmatch(header["id"]):
                raise ValueError
        except (KeyError, TypeError, ValueError, RecursionError) as error:
            raise ValueError("This is not a Rewind shared file.") from error
        journal = header["id"]
        state_key = "file:" + journal
        initial = stream.tell()
        end = stream.seek(0, os.SEEK_END)
        row = db.execute("SELECT value FROM sync_state WHERE name=?", (state_key,)).fetchone()
        stored = json.loads(row[0]) if row else initial
        position, upload_cursor = stored if isinstance(stored, list) else (stored, 0)
        original = position, upload_cursor
        with db:
            if not initial <= position <= end:
                # A shorter replacement needs a fresh pass before exporting again.
                db.execute("DELETE FROM file_seen WHERE journal=?", (journal,))
                position, upload_cursor = initial, 0
            stream.seek(position)
            for _ in range(PAGE):
                line = stream.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    raise ValueError("The shared file contains an oversized record.")
                if not line.endswith(b"\n"):
                    # An interrupted append may leave a final partial line.
                    stream.truncate(position)
                    stream.seek(position)
                    end = position
                    break
                record = validate([json.loads(line)])[0]
                identity = merge(db, record)
                if history:
                    db.execute("INSERT OR IGNORE INTO sync_state VALUES ('synced_rewind_history', '1')")
                db.execute("INSERT OR IGNORE INTO file_seen VALUES (?,?)", (journal, identity))
                position = stream.tell()
            # Import the existing file first, so copied activity is not appended again.
            if position < end:
                db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)",
                           (state_key, json.dumps([position, upload_cursor])))
                return True
            appended = False
            if history:
                upload_cursor, records, more = read_history_page(db, upload_cursor)
                outgoing = []
                for record in records:
                    identity = hashlib.sha256(file_line(record)[:-1]).hexdigest()
                    seen = db.execute("SELECT 1 FROM file_seen WHERE journal=? AND identity=?", (journal, identity)).fetchone()
                    outgoing.append((identity, record, seen))
            else:
                rows = db.execute("""
                    SELECT seq, file_seen.identity IS NOT NULL, events.identity,stream,offset,stamp,kind,key,label
                    FROM shared_events AS events
                    LEFT JOIN file_seen ON file_seen.journal=? AND file_seen.identity=events.identity
                    WHERE seq>? ORDER BY seq LIMIT ?
                    """, (journal, upload_cursor, PAGE)).fetchall()
                if rows:
                    upload_cursor = rows[-1][0]
                outgoing = [(identity, record, seen) for _, seen, identity, *record in rows]
                more = len(rows) == PAGE
            for identity, record, seen in outgoing:
                if not seen:
                    stream.write(file_line(record))
                    db.execute("INSERT OR IGNORE INTO file_seen VALUES (?,?)", (journal, identity))
                    appended = True
            if appended:
                stream.flush()
                os.fsync(stream.fileno())
                position = stream.tell()
            if not row or (position, upload_cursor) != original:
                db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)",
                           (state_key, json.dumps([position, upload_cursor])))
            return more


class LanSync:
    def __init__(self, database, publish):
        self.database = database
        self.publish = publish
        self.configuration = {}
        self.changed = threading.Event()
        self.stop = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def configure(self, configuration):
        self.configuration = configuration
        self.changed.set()

    def sync_now(self):
        self.changed.set()

    def close(self):
        self.stop.set()
        self.changed.set()

    def run(self):
        while not self.stop.is_set():
            self.changed.clear()
            configuration = self.configuration
            mode = configuration.get("mode")
            interval = 8
            try:
                if mode == "host":
                    self.host(configuration)
                elif mode == "join":
                    address, secret = read_code(configuration["code"])
                    more = False
                    with closing(sqlite3.connect(self.database, timeout=4)) as db:
                        before = db.total_changes
                        for _ in range(8):
                            if self.stop.is_set() or self.changed.is_set():
                                break
                            more = exchange(db, address, secret, share_history=configuration.get("history", False))
                            if not more:
                                break
                        if db.total_changes == before:
                            interval = 18
                    if more:
                        interval = 1
                    self.publish(f"{'Catching up with' if more else 'Synced with'} {address}")
                elif mode == "file":
                    more = False
                    with closing(sqlite3.connect(self.database, timeout=4)) as db:
                        before = db.total_changes
                        for _ in range(8):
                            if self.stop.is_set() or self.changed.is_set():
                                break
                            more = sync_file(db, configuration["file"])
                            if configuration.get("history", False):
                                journal = shared_file_path(configuration["file"])
                                history_file = journal.with_name(journal.stem + ".history" + FILE_SUFFIX)
                                more |= sync_file(db, str(history_file), history=True)
                            if not more:
                                break
                        if db.total_changes == before:
                            interval = 18
                    if more:
                        interval = 1
                    self.publish("Catching up with the shared file" if more else "Shared file synced")
                else:
                    self.publish("LAN sync is off")
            except PermissionError as error:
                self.publish(str(error))
            except (OSError, sqlite3.Error, ValueError, KeyError, InvalidTag, RecursionError, http.client.HTTPException) as error:
                message = {"host": "Could not start sharing", "file": "Could not sync the shared file"}.get(
                    mode, "Could not sync with the host")
                self.publish(f"{message}. {error}")
            self.changed.wait(interval if mode in {"host", "join", "file"} else None)

    def host(self, configuration):
        address = configuration["address"]
        if address not in local_addresses():
            raise ValueError("This computer’s LAN address changed. Choose its current address in Settings.")
        with LanHost(address, bytes.fromhex(configuration["secret"]), self.database,
                     share_history=configuration.get("history", False)) as server:
            self.publish(f"Sharing on {address} · waiting for paired devices")
            previous = server.exchanges
            while not self.stop.is_set() and not self.changed.is_set():
                server.handle_request()
                if server.exchanges != previous:
                    previous = server.exchanges
                    self.publish(f"Sharing on {address} · paired device synced")
