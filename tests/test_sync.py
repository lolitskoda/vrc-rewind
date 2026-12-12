import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Thread
from time import sleep
from unittest.mock import patch

from collector import live_data, merge_event, open_store, share_record
from history_sources import combined_history
from lan_sync import LanHost, exchange, local_addresses, make_code, read_code, sync_file


def record(device, index):
    return share_record(f"output_log_{device}.txt|2", index,
                        ("2026-12-09T12:00:00", "visit", f"wrld_{device}_{index}", ""))


class SyncTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def database(self, name):
        return open_store(self.root / name)

    def test_paired_and_shared_file_rewinds_include_companion_history_without_a_local_source(self):
        secret = os.urandom(32)
        with (closing(self.database("host-history")) as host, closing(self.database("source")) as source,
              closing(self.database("peer")) as peer, closing(self.database("file-peer")) as file_peer):
            path = self.root / "history.rewind-sync"
            with source:
                source.execute("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                               ("vrcx", "2026-11-09T12:00:00.125", "visit", "wrld_fixture", "Shared World", "100", 60000))
                source.execute("INSERT INTO rewind_events VALUES (?,?,?,?,?,?,?)",
                               ("vrcx", "2026-11-09T12:01:00", "Invites received", "fixture-notification", "", "", 1))
                source.execute("INSERT INTO avatar_lifetime VALUES (?,?,?,?,?)",
                               ("vrcx", "usrfixture", "avtr_fixture", "Shared Avatar", 120000))
            with LanHost("127.0.0.1", secret, self.root / "host-history", port=0, share_history=True) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    exchange(source, "127.0.0.1", secret, server.server_port)
                    self.assertEqual(host.execute("SELECT count(*) FROM rewind_events").fetchone()[0], 0)
                    for db in (source, peer, source, peer):
                        for _ in range(6):
                            if not exchange(db, "127.0.0.1", secret, server.server_port, share_history=True):
                                break
                        else:
                            self.fail("Companion sync did not catch up")
                finally:
                    server.shutdown()
                    thread.join()
            for db in (source, file_peer, source, file_peer):
                while sync_file(db, str(path), history=True):
                    pass
            for db in (host, peer, file_peer):
                report = combined_history(db, [])[("Monthly", "2026-11-01")]["combined"]
                self.assertEqual(report["worlds"], [("Shared World", 1)])
                self.assertEqual(report["counts"]["Invites received"], 1)
                self.assertEqual(report["avatar_lifetime"], [("Shared Avatar", 120000)])
                self.assertTrue(db.execute("SELECT 1 FROM sync_state WHERE name='synced_rewind_history'").fetchone())
            self.assertEqual(len(path.read_bytes().splitlines()), 4)

    def test_pairing_code_rejects_invalid_codes_and_public_addresses(self):
        secret = os.urandom(32)
        self.assertEqual(read_code(make_code("192.168.1.17", secret)), ("192.168.1.17", secret))
        with self.assertRaises(ValueError):
            make_code("8.8.8.8", secret)
        with self.assertRaises(ValueError):
            read_code("RW1-not-a-code")

    def test_network_route_is_preferred_over_virtual_and_link_local_addresses(self):
        addresses = [(None, None, None, None, (ip, 0))
                     for ip in ("169.254.10.11", "172.31.16.1", "192.168.50.11", "127.0.0.1")]
        with patch("lan_sync.socket.getaddrinfo", return_value=addresses), patch("lan_sync.socket.socket") as socket:
            socket.return_value.__enter__.return_value.getsockname.return_value = ("192.168.50.11", 0)
            self.assertEqual(local_addresses(), ["192.168.50.11", "172.31.16.1", "169.254.10.11"])

    def test_encrypted_lan_relays_batches_without_duplicate_writes(self):
        secret = os.urandom(32)
        with closing(self.database("host")) as host, closing(self.database("a")) as a, closing(self.database("b")) as b:
            with a:
                for index in range(125):
                    merge_event(a, record("a", index))
            with b:
                merge_event(b, record("b", 1))
                merge_event(b, record("a", 1))
            with LanHost("127.0.0.1", secret, self.root / "host", port=0) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def sync(db):
                        for _ in range(8):
                            if not exchange(db, "127.0.0.1", secret, server.server_port):
                                return
                        self.fail("Sync did not catch up")
                    with self.assertRaises(PermissionError):
                        exchange(a, "127.0.0.1", os.urandom(32), server.server_port)
                    for db in (a, b, a, b):
                        sync(db)
                    self.assertEqual([live_data(db)[0] for db in (host, a, b)], [126] * 3)
                    sync(a)
                    previous = a.total_changes
                    sync(a)
                    self.assertEqual(a.total_changes, previous)
                finally:
                    server.shutdown()
                    thread.join()

    def test_shared_file_concurrency_interrupted_write_and_idle(self):
        path = self.root / "group.rewind-sync"
        clients = ("a", "b", "c")
        for client in clients:
            with closing(self.database(client)) as db, db:
                for index in range(42):
                    merge_event(db, record(client, index))

        def worker(client):
            with closing(self.database(client)) as db:
                for _ in range(18):
                    try:
                        sync_file(db, str(path))
                    except OSError as error:
                        if "file is busy" not in str(error):
                            raise
                    sleep(0.012)

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(worker, clients))
        # A worker can exhaust its concurrent attempts while the file is locked.
        # Give each PC a turn to publish before checking convergence on all PCs.
        for client in clients:
            with closing(self.database(client)) as db:
                while sync_file(db, str(path)):
                    pass
        for client in clients:
            with closing(self.database(client)) as db:
                while sync_file(db, str(path)):
                    pass
                self.assertEqual(live_data(db)[0], 126)
                previous = db.total_changes
                self.assertFalse(sync_file(db, str(path)))
                self.assertEqual(db.total_changes, previous)
        with path.open("ab") as stream:
            stream.write(b'["partial record"')
        with closing(self.database("a")) as db:
            sync_file(db, str(path))
        self.assertEqual(len(path.read_bytes().splitlines()), 127)
        self.assertTrue(path.read_bytes().endswith(b"\n"))

    def test_shared_file_resumes_v041_cursor_and_does_not_touch_other_files(self):
        journal = self.root / "shared.rewind-sync"
        wrong = self.root / "unrelated.rewind-sync"
        wrong.write_bytes(b"unrelated")
        with closing(self.database("one")) as db, db:
            merge_event(db, record("one", 0))
        with closing(self.database("one")) as db:
            while sync_file(db, str(journal)):
                pass
            identity = json.loads(journal.read_bytes().splitlines()[0])["id"]
            key = "file:" + identity
            with db:
                db.execute("UPDATE sync_state SET value=? WHERE name=?", (str(journal.stat().st_size), key))
            while sync_file(db, str(journal)):
                pass
            self.assertEqual(len(journal.read_bytes().splitlines()), 2)
            with self.assertRaises(ValueError):
                sync_file(db, str(wrong))
        self.assertEqual(wrong.read_bytes(), b"unrelated")
