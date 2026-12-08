"""Tests for offline-first sync: convergence, conflicts, tombstones, HTTP.

Run: python -m unittest discover -s tests -v
"""

import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server as srv  # noqa: E402
from sync import CentralServer, HttpTransport, LocalTransport, NoteStore, SyncClient  # noqa: E402


def titles(store):
    return sorted((n["title"], n["body"]) for n in store.visible())


class SyncEngineTests(unittest.TestCase):
    def setUp(self):
        self.server = CentralServer()
        self.a_store = NoteStore("device-a")
        self.b_store = NoteStore("device-b")
        self.a = SyncClient(self.a_store, LocalTransport(self.server))
        self.b = SyncClient(self.b_store, LocalTransport(self.server))

    def converge(self):
        self.a.sync()
        self.b.sync()
        self.a.sync()
        self.b.sync()

    def test_create_and_sync_both_ways(self):
        note = self.a_store.create("Shopping", "milk")
        self.a.sync()
        self.b.sync()
        self.assertEqual(titles(self.b_store), [("Shopping", "milk")])
        self.b_store.update(note["id"], body="milk and eggs")
        self.converge()
        self.assertEqual(titles(self.a_store), [("Shopping", "milk and eggs")])
        self.assertEqual(titles(self.a_store), titles(self.b_store))

    def test_offline_edits_queue_and_flush(self):
        note = self.a_store.create("Draft", "v1")
        self.a.sync()
        self.b.sync()
        # A goes offline: three edits, no sync calls.
        self.a_store.update(note["id"], body="v2")
        self.a_store.update(note["id"], body="v3")
        self.a_store.create("Second", "offline note")
        # B sees nothing yet.
        self.b.sync()
        self.assertEqual(titles(self.b_store), [("Draft", "v1")])
        # Back online: converge.
        self.converge()
        self.assertEqual(titles(self.a_store), titles(self.b_store))
        self.assertIn(("Second", "offline note"), titles(self.b_store))

    def test_simultaneous_edits_create_conflict_copy(self):
        note = self.a_store.create("Shared", "base")
        self.a.sync()
        self.b.sync()
        # Both edit the same note while offline from each other.
        self.a_store.update(note["id"], title="Shared A", body="edit from A")
        self.b_store.update(note["id"], title="Shared B", body="edit from B")
        self.converge()
        a_titles = titles(self.a_store)
        b_titles = titles(self.b_store)
        self.assertEqual(a_titles, b_titles, "devices must converge identically")
        bodies = {body for _t, body in a_titles}
        self.assertEqual(bodies, {"edit from A", "edit from B"},
                         "both edits survive: winner as note, loser as conflict copy")
        conflict_titles = [t for t, _b in a_titles if "conflict" in t]
        self.assertEqual(len(conflict_titles), 1)

    def test_delete_propagates_as_tombstone(self):
        note = self.a_store.create("Doomed", "bye")
        self.a.sync()
        self.b.sync()
        self.b_store.delete(note["id"])
        self.converge()
        self.assertEqual(titles(self.a_store), [])
        self.assertEqual(titles(self.b_store), [])
        # Tombstone retained internally for future syncs.
        self.assertTrue(any(n.get("deleted") for n in self.a_store.all_notes()))

    def test_lamport_clock_advances_on_remote(self):
        note = self.a_store.create("Clock", "x")
        for _ in range(5):
            self.a_store.update(note["id"], body="x")
        self.a.sync()
        self.b.sync()
        before = self.b_store.clock
        self.b_store.update(note["id"], body="y")
        self.assertGreater(self.b_store.notes[note["id"]]["lamport"], before)

    def test_store_persistence_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.json"
            store = NoteStore("device-a", path)
            store.create("Kept", "across restarts")
            reloaded = NoteStore("device-a", path)
            self.assertEqual(titles(reloaded), [("Kept", "across restarts")])


class HttpSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_server = srv.SERVER
        srv.SERVER = CentralServer()
        cls.httpd = srv.make_server(0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        srv.SERVER = cls.old_server

    def test_two_http_devices_converge(self):
        a_store = NoteStore("http-a")
        b_store = NoteStore("http-b")
        a = SyncClient(a_store, HttpTransport(self.base))
        b = SyncClient(b_store, HttpTransport(self.base))
        a_store.create("Over HTTP", "synced bytes")
        a.sync()
        b.sync()
        self.assertEqual(titles(b_store), [("Over HTTP", "synced bytes")])
        b_store.update(b_store.visible()[0]["id"], body="edited over http")
        b.sync()
        a.sync()
        self.assertEqual(titles(a_store), [("Over HTTP", "edited over http")])

    def test_health_endpoint(self):
        import urllib.request, json
        with urllib.request.urlopen(self.base + "/api/health", timeout=5) as resp:
            data = json.loads(resp.read().decode())
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
