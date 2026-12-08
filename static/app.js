"use strict";
/* Offline-first notes client.
 *
 * The local mirror (localStorage) is the source of truth for editing:
 * every keystroke-save lands there instantly with a bumped Lamport clock,
 * whether or not the network is up. Sync exchanges the full local state
 * plus per-note base lamports; the server merges with the same rules the
 * Python SyncClient uses, so browser and CLI devices interoperate. */

const KEY = "offline-notes-v1";
let deviceId = localStorage.getItem("offline-notes-device");
if (!deviceId) {
  deviceId = "web-" + Math.random().toString(36).slice(2, 8);
  localStorage.setItem("offline-notes-device", deviceId);
}
document.getElementById("device").textContent = deviceId;

let state = load() || { notes: {}, base: {}, clock: 0 };
let selectedId = null;

function load() {
  try { return JSON.parse(localStorage.getItem(KEY)); } catch { return null; }
}
function persist() { localStorage.setItem(KEY, JSON.stringify(state)); }
function tick() { state.clock += 1; return state.clock; }
function online() { return document.getElementById("online").checked && navigator.onLine; }
function order(n) { return [n.lamport || 0, n.device_id || ""]; }
function gt(a, b) { return a[0] > b[0] || (a[0] === b[0] && a[1] > b[1]); }
function isDirty(note) { return (state.base[note.id] || 0) !== (note.lamport || 0); }

function visibleNotes() {
  return Object.values(state.notes)
    .filter((n) => !n.deleted)
    .sort((a, b) => (a.updated_at || 0) - (b.updated_at || 0));
}

function render() {
  const list = document.getElementById("note-list");
  list.innerHTML = "";
  for (const note of visibleNotes()) {
    const li = document.createElement("li");
    if (note.id === selectedId) li.className = "active";
    const t = document.createElement("span"); t.className = "t"; t.textContent = note.title || "Untitled";
    const b = document.createElement("span"); b.className = "b"; b.textContent = note.body || "";
    li.append(t, b);
    if (isDirty(note)) {
      const d = document.createElement("span"); d.className = "dirty"; d.textContent = "● unsynced";
      li.appendChild(d);
    }
    li.addEventListener("click", () => select(note.id));
    list.appendChild(li);
  }
  const pending = Object.values(state.notes).filter(isDirty).length;
  document.getElementById("status").textContent =
    `${visibleNotes().length} note(s) · ${pending} unsynced change(s) · last sync: ${state.lastSync ? new Date(state.lastSync).toLocaleTimeString() : "never"}`;
}

function select(id) {
  selectedId = id;
  const note = state.notes[id];
  document.getElementById("title").value = note ? note.title : "";
  document.getElementById("body").value = note ? note.body : "";
  render();
}

document.getElementById("new-btn").addEventListener("click", () => {
  const note = {
    id: (crypto.randomUUID ? crypto.randomUUID() : "n" + Date.now() + Math.random()),
    title: "Untitled", body: "", deleted: false,
    lamport: tick(), device_id: deviceId, updated_at: Date.now() / 1000,
  };
  state.notes[note.id] = note;
  persist(); select(note.id);
  document.getElementById("title").focus();
});

document.getElementById("save-btn").addEventListener("click", async () => {
  if (!selectedId || !state.notes[selectedId]) return;
  const note = state.notes[selectedId];
  note.title = document.getElementById("title").value;
  note.body = document.getElementById("body").value;
  note.lamport = tick();
  note.device_id = deviceId;
  note.updated_at = Date.now() / 1000;
  persist(); render();
  if (online()) await sync();
});

document.getElementById("delete-btn").addEventListener("click", async () => {
  if (!selectedId || !state.notes[selectedId]) return;
  const note = state.notes[selectedId];
  note.deleted = true;
  note.lamport = tick();
  note.device_id = deviceId;
  note.updated_at = Date.now() / 1000;
  persist();
  selectedId = null;
  document.getElementById("title").value = "";
  document.getElementById("body").value = "";
  render();
  if (online()) await sync();
});

document.getElementById("online").addEventListener("change", async (ev) => {
  if (ev.target.checked) await sync();
  else render();
});

document.getElementById("sync-btn").addEventListener("click", sync);

async function sync() {
  if (!online()) { render(); return; }
  try {
    const res = await fetch("/api/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        device_id: deviceId,
        notes: Object.values(state.notes).filter((n) => (state.base[n.id] || 0) !== (n.lamport || 0)),
        bases: state.base,
      }),
    });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    for (const remote of data.notes) {
      state.clock = Math.max(state.clock, remote.lamport || 0);
      const local = state.notes[remote.id];
      if (!local || gt(order(remote), order(local))) state.notes[remote.id] = remote;
    }
    state.base = {};
    for (const note of Object.values(state.notes)) state.base[note.id] = note.lamport;
    state.lastSync = Date.now();
    persist();
    if (data.conflicts && data.conflicts.length) {
      document.getElementById("status").textContent =
        `Synced with ${data.conflicts.length} conflict(s) preserved as copies.`;
    }
    if (selectedId && state.notes[selectedId]) select(selectedId); else render();
  } catch (e) {
    document.getElementById("status").textContent = "Sync failed — changes are safe locally: " + e.message;
  }
}

render();
sync();
