"""Offline-first notes with deterministic sync.

Model
-----
Every note carries a Lamport clock stamp `(lamport, device_id)`. The last
writer wins by that ordering — globally consistent without coordination.

Sync is a full-state exchange against a central server:

  client -> {device_id, notes, bases}   (bases: lamport of each note the
                                          last time client and server agreed)
  server -> {notes, conflicts}          (merged state + preserved losers)

A *conflict* is detected when both sides changed a note since the agreed
base and the contents differ. The (lamport, device) winner becomes the note;
the loser is preserved as a visible "<title> (conflict)" copy instead of
being silently dropped. Deletes are tombstones and propagate like edits.

Transports: LocalTransport (in-process, used in tests) and HttpTransport
(urllib) speak the same exchange payload, so the engine is identical online
and off — offline is just "nobody called exchange() yet".
"""

import copy
import json
import time
import urllib.request
import uuid
from pathlib import Path


def _order(note):
    return (int(note.get("lamport", 0)), str(note.get("device_id", "")))


def _content(note):
    return (note.get("title", ""), note.get("body", ""), bool(note.get("deleted", False)))


def _conflict_copy(note, device_id):
    stamp = time.strftime("%H%M%S")
    return {
        "id": uuid.uuid4().hex,
        "title": f"{note.get('title', 'Untitled')} (conflict {device_id} {stamp})",
        "body": note.get("body", ""),
        "deleted": False,
        "lamport": int(note.get("lamport", 0)),
        "device_id": device_id,
        "updated_at": note.get("updated_at", time.time()),
        "conflict_of": note.get("id"),
    }


# ---------------------------------------------------------------------- store

class NoteStore:
    """One device's local notes + the base snapshot from its last sync."""

    def __init__(self, device_id: str, path: Path | None = None):
        self.device_id = device_id
        self.path = Path(path) if path else None
        self.notes: dict[str, dict] = {}
        self.base: dict[str, int] = {}  # note id -> lamport at last sync
        self.clock = 0
        if self.path and self.path.exists():
            self.load()

    # -- persistence ---------------------------------------------------------
    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return
        self.notes = {n["id"]: n for n in data.get("notes", [])}
        self.base = {str(k): int(v) for k, v in data.get("base", {}).items()}
        self.clock = int(data.get("clock", 0))

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({
            "notes": list(self.notes.values()), "base": self.base, "clock": self.clock,
        }, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    # -- local edits -----------------------------------------------------------
    def _tick(self):
        self.clock += 1
        return self.clock

    def create(self, title: str, body: str = "") -> dict:
        note = {
            "id": uuid.uuid4().hex,
            "title": title,
            "body": body,
            "deleted": False,
            "lamport": self._tick(),
            "device_id": self.device_id,
            "updated_at": time.time(),
        }
        self.notes[note["id"]] = note
        self.save()
        return dict(note)

    def update(self, note_id: str, title=None, body=None) -> dict | None:
        note = self.notes.get(note_id)
        if note is None or note.get("deleted"):
            return None
        if title is not None:
            note["title"] = title
        if body is not None:
            note["body"] = body
        note["lamport"] = self._tick()
        note["device_id"] = self.device_id
        note["updated_at"] = time.time()
        self.save()
        return dict(note)

    def delete(self, note_id: str) -> bool:
        note = self.notes.get(note_id)
        if note is None or note.get("deleted"):
            return False
        note["deleted"] = True
        note["lamport"] = self._tick()
        note["device_id"] = self.device_id
        note["updated_at"] = time.time()
        self.save()
        return True

    def visible(self) -> list[dict]:
        return sorted(
            (dict(n) for n in self.notes.values() if not n.get("deleted")),
            key=lambda n: n.get("updated_at", 0),
        )

    def all_notes(self) -> list[dict]:
        return [dict(n) for n in self.notes.values()]

    # -- sync application --------------------------------------------------------
    def apply_remote(self, remote_notes: list[dict]):
        for remote in remote_notes:
            self.clock = max(self.clock, int(remote.get("lamport", 0)))
            local = self.notes.get(remote["id"])
            if local is None or _order(remote) > _order(local):
                self.notes[remote["id"]] = dict(remote)
        self.save()

    def mark_synced(self):
        self.base = {note_id: int(note.get("lamport", 0))
                     for note_id, note in self.notes.items()}
        self.save()


# ---------------------------------------------------------------------- server

class CentralServer:
    """The single source of truth every device syncs against."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self.notes: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.notes = {n["id"]: n for n in data.get("notes", [])}
            except (ValueError, OSError):
                pass

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"notes": list(self.notes.values())}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def exchange(self, payload: dict) -> dict:
        device_id = str(payload.get("device_id", "unknown"))
        bases = {str(k): int(v) for k, v in payload.get("bases", {}).items()}
        conflicts = []
        for incoming in payload.get("notes", []):
            note_id = incoming["id"]
            current = self.notes.get(note_id)
            if current is None:
                # A brand-new note id could still be a conflict copy minted
                # elsewhere; just adopt it.
                self.notes[note_id] = dict(incoming)
                continue
            if _content(current) == _content(incoming):
                continue
            base_lamport = bases.get(note_id, 0)
            changed_since_base = int(current.get("lamport", 0)) > base_lamport
            if _order(incoming) > _order(current):
                winner, loser = incoming, current
            else:
                winner, loser = current, incoming
            self.notes[note_id] = dict(winner)
            if changed_since_base:
                copy_note = _conflict_copy(loser, device_id)
                self.notes[copy_note["id"]] = copy_note
                conflicts.append(copy_note)
        self.save()
        return {
            "notes": [dict(n) for n in self.notes.values()],
            "conflicts": conflicts,
        }

    def list_visible(self):
        return sorted(
            (dict(n) for n in self.notes.values() if not n.get("deleted")),
            key=lambda n: n.get("updated_at", 0),
        )


# ------------------------------------------------------------------ transports

class LocalTransport:
    def __init__(self, server: CentralServer):
        self.server = server

    def exchange(self, payload: dict) -> dict:
        return self.server.exchange(payload)


class HttpTransport:
    def __init__(self, base_url: str, timeout=10):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def exchange(self, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/sync", data=data, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------- client

class SyncClient:
    def __init__(self, store: NoteStore, transport):
        self.store = store
        self.transport = transport
        self.last_sync_at = None
        self.last_report = None

    def sync(self) -> dict:
        # Only push notes changed since the last agreed base. Re-pushing
        # untouched notes would resurrect stale content (e.g. undeleting a
        # note another device deleted while we were away).
        dirty = [n for n in self.store.all_notes()
                 if self.store.base.get(n["id"]) != int(n.get("lamport", 0))]
        payload = {
            "device_id": self.store.device_id,
            "notes": dirty,
            "bases": dict(self.store.base),
        }
        response = self.transport.exchange(payload)
        before = {n["id"]: _content(n) for n in self.store.all_notes()}
        self.store.apply_remote(response.get("notes", []))
        self.store.mark_synced()
        after = {n["id"]: _content(n) for n in self.store.all_notes()}
        changed = [note_id for note_id in after if before.get(note_id) != after[note_id]]
        self.last_sync_at = time.time()
        self.last_report = {
            "device_id": self.store.device_id,
            "pulled_changes": len(changed),
            "conflicts": response.get("conflicts", []),
            "at": self.last_sync_at,
        }
        return self.last_report
