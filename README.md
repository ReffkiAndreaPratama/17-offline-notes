# Offline-First Notes

A notes app built around the hard part of sync: editing offline, converging
without a coordinator, and never losing a simultaneous edit. Python standard
library — a deterministic sync engine, an HTTP central server, and a browser
client whose local mirror is the editing source of truth.

## Run it

```sh
cd 17-offline-notes
python server.py            # http://127.0.0.1:8050
```

Open the page in **two browsers** (each gets its own device id). Toggle
"online" off in one, edit a note, toggle back on and sync — the other browser
converges. Edit the *same* note in both while disconnected: on sync both
versions survive — one as the note, the other as a visible
`"(conflict …)"` copy you can merge by hand.

## How sync works

Every note carries a Lamport stamp `(lamport, device_id)` — a logical clock
that never goes backwards and breaks ties deterministically.

```
client ──► {device_id, dirty notes, bases} ──► server.exchange()
                                                  │
              winner = max(lamport, device) ◄─────┘
              loser preserved as conflict copy when both sides changed
              the note since the agreed base
client ◄── {full merged state, conflicts} ────────┘
```

Key rules:

- **Only dirty notes are pushed.** Re-sending untouched notes would resurrect
  stale content (the classic bug: undeleting a note another device deleted
  while you were away). The test suite caught exactly this before the fix.
- **Bases detect real conflicts.** Each client remembers the lamport each
  note had at the last sync (`base`). If the server's note moved past that
  base *and* yours is different, both edited — the loser is kept as a
  conflict copy instead of vanishing.
- **Deletes are tombstones.** A delete is just another versioned edit; it
  propagates to every device and only the tombstone remains.
- **Offline is the default state.** Edits hit the local store (JSON file for
  the Python client, `localStorage` for the browser) instantly. Sync is an
  explicit, retryable exchange — the same code path online or off.

## Layout

```
sync.py       NoteStore, CentralServer.exchange, SyncClient,
              LocalTransport + HttpTransport (same payload)
server.py     HTTP central server: /api/sync, /api/notes, /api/health
static/       browser client: local mirror, online toggle, unsynced badges
tests/        8 tests: convergence, offline queueing, conflict copies,
              tombstone propagation, Lamport monotonicity, persistence,
              two devices over real HTTP
```

## Tests

```sh
python -m unittest discover -s tests -v
```

8 tests including the scenario that matters: two devices edit the same note
offline, then converge to *identical* states with both bodies preserved (one
as the winner, one as exactly one conflict copy).

```
Ran 8 tests in 1.8s — OK
```

## Design notes

**Last-writer-wins needs an escape hatch.** Pure LWW silently drops one side
of a genuine conflict. Detecting "both changed since base" via per-note base
lamports costs one integer per note and buys you a merge UX: no data loss,
ever, and conflicts are rare enough to resolve manually.

**Full-state exchange, deliberately.** Notes are small and personal-scale;
exchanging complete state is simpler to reason about than op-logs and makes
convergence trivially checkable (sets equal ⇒ synced). The dirty-filter on
push and base-tracking keep it correct, not just simple.

## Screenshot

Run `python server.py`, open http://127.0.0.1:8050 in two browsers, and try
the offline-edit experiment described above.
