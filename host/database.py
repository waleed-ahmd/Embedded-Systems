"""
LabDock RT loan records (SQLite, standard library only).

Who owns what:
  * The station owns the live loans. A loan row is created or closed here only when
    the station reports it (an EVENT, or a STATUS seen after a disconnect), never
    because the dashboard asked for something. So the record follows what really happened.
  * Student names and numbers live only here. The station sees a borrower_ref, a
    number this database hands out (1001, 1002, ...), never the student number.

Station loan IDs restart at 1 after every reboot, so loans are keyed by (boot, loan ID).
The station draws a random boot ID at startup, so a reboot is never missed. Its events
are numbered from 1 and applied strictly in order, once each: after a gap (laptop away,
damaged frame) the caller asks for the missing ones with replay_after(). On a new boot,
outstanding loans wait for an atomic database snapshot. Their existing rows and
deadlines are preserved when the station confirms the durable recovery token.

All methods are thread-safe (one connection, one lock): the serial reader thread
and the web server's worker threads both call in.
"""
import json
import secrets
import struct
import sqlite3
import threading
import time
from datetime import datetime

from protocol import BAYS, EQUIPMENT, EVENTS

FIRST_BORROWER_REF = 1001

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    student_number TEXT NOT NULL UNIQUE,
    borrower_ref   INTEGER NOT NULL UNIQUE,   -- the only identity the station sees
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS boots (
    id          INTEGER PRIMARY KEY,
    seen_at     TEXT NOT NULL,                -- host time we first heard this boot
    last_t_ms   INTEGER NOT NULL,             -- latest station uptime seen
    last_seen   REAL NOT NULL,                -- host clock (epoch s) when it was seen
    reconciled  INTEGER NOT NULL DEFAULT 0,
    device_boot INTEGER,                      -- the station's random boot ID
    last_event  INTEGER NOT NULL DEFAULT 0    -- number of the last event applied
);
CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY,
    boot_id      INTEGER REFERENCES boots(id),
    session_id   INTEGER NOT NULL,            -- the station's session number
    kind         TEXT NOT NULL,               -- checkout | return
    student_id   INTEGER REFERENCES students(id),
    borrower_ref INTEGER NOT NULL,
    state        TEXT NOT NULL,               -- pending | open | rejected | unknown | finished | expired | closed
    detail       TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS loans (
    id             INTEGER PRIMARY KEY,
    boot_id        INTEGER NOT NULL REFERENCES boots(id),
    device_loan_id INTEGER NOT NULL,
    student_id     INTEGER REFERENCES students(id),
    borrower_ref   INTEGER NOT NULL,
    equipment      TEXT NOT NULL,             -- board | cable
    out_bay        TEXT,                      -- bay it was taken from (unknown if recovered)
    session_id     INTEGER,
    checked_out_at TEXT NOT NULL,
    due_at         TEXT,
    overdue        INTEGER NOT NULL DEFAULT 0,
    restored       INTEGER NOT NULL DEFAULT 0,
    state          TEXT NOT NULL,             -- active | returned | unknown | resolved
    returned_at    TEXT,
    return_bay     TEXT,
    late           INTEGER,
    note           TEXT,
    UNIQUE (boot_id, device_loan_id)
);
CREATE TABLE IF NOT EXISTS recoveries (
    boot_id INTEGER PRIMARY KEY REFERENCES boots(id),
    token INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    applied INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    boot_id      INTEGER,
    t_ms         INTEGER,
    kind         TEXT NOT NULL,
    bay          TEXT,
    equipment    TEXT,
    loan_id      INTEGER,
    borrower_ref INTEGER,
    session_id   INTEGER,
    late         INTEGER,
    text         TEXT NOT NULL
);
"""


def now_iso(t=None, *, timespec="seconds"):
    return datetime.fromtimestamp(time.time() if t is None else t).isoformat(timespec=timespec)


class LoanDB:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        columns = [r["name"] for r in self.conn.execute("PRAGMA table_info(boots)")]
        if "device_boot" not in columns:  # database made before event replay
            self.conn.execute("ALTER TABLE boots ADD COLUMN device_boot INTEGER")
        if "last_event" not in columns:
            self.conn.execute("ALTER TABLE boots ADD COLUMN last_event INTEGER NOT NULL DEFAULT 0")
        loan_columns = [r["name"] for r in self.conn.execute("PRAGMA table_info(loans)")]
        if "restored" not in loan_columns:
            self.conn.execute("ALTER TABLE loans ADD COLUMN restored INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()
        self.lock = threading.RLock()
        self.boot_id = None               # the boot we are talking to, once a STATUS arrives
        self.loan_duration_s = None       # from the latest STATUS
        self.status_seen_at = 0.0
        self.uptime_ms = 0                # from the latest STATUS, to date replayed events

    def close(self):
        with self.lock:
            self.conn.close()

    def _rows(self, sql, args=()):
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        r = self.conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    # ---- students ----

    def add_student(self, name, student_number):
        name, student_number = name.strip(), student_number.strip()
        if not name or not student_number:
            raise ValueError("name and student number are both required")
        with self.lock, self.conn:
            if self._one("SELECT id FROM students WHERE student_number = ?", (student_number,)):
                raise ValueError(f"student number {student_number} is already registered")
            ref = self.conn.execute("SELECT MAX(borrower_ref) FROM students").fetchone()[0]
            ref = FIRST_BORROWER_REF if ref is None else ref + 1
            cur = self.conn.execute(
                "INSERT INTO students (name, student_number, borrower_ref, created_at) "
                "VALUES (?, ?, ?, ?)", (name, student_number, ref, now_iso()))
            return self.student(cur.lastrowid)

    def student(self, student_id):
        with self.lock:
            return self._one("SELECT * FROM students WHERE id = ?", (student_id,))

    def student_by_ref(self, borrower_ref):
        with self.lock:
            return self._one("SELECT * FROM students WHERE borrower_ref = ?", (borrower_ref,))

    def find_students(self, query="", limit=20):
        like = f"%{query.strip()}%"
        with self.lock:
            return self._rows(
                "SELECT s.*, (SELECT COUNT(*) FROM loans l WHERE l.student_id = s.id "
                "AND l.state = 'active') AS active_loans FROM students s "
                "WHERE s.name LIKE ? OR s.student_number LIKE ? ORDER BY s.name LIMIT ?",
                (like, like, limit))

    # ---- station boots ----

    def observe_status(self, s):
        """Call with every STATUS. Detects a reboot, then makes the records agree with the
        station. Returns a list of notes (strings) describing anything it had to repair."""
        notes = []
        with self.lock, self.conn:
            self.loan_duration_s = s["loan_duration_s"]
            self.uptime_ms = s["t_ms"]
            self.status_seen_at = time.time()
            boot = self._one("SELECT * FROM boots ORDER BY id DESC LIMIT 1")
            now = time.time()
            if boot is None or boot["device_boot"] != s["boot_id"]:
                notes += self._new_boot(s, now)
            else:
                self.boot_id = boot["id"]
                self.conn.execute("UPDATE boots SET last_t_ms = ?, last_seen = ?, reconciled = ? "
                                  "WHERE id = ?", (s["t_ms"], now, int(s["reconciled"]), self.boot_id))
            plan = self._one("SELECT * FROM recoveries WHERE boot_id = ?", (self.boot_id,))
            if s.get("recovery_pending"):
                return notes  # An empty startup STATUS must not close durable loans.
            if plan and not plan["applied"]:
                notes += self._finish_recovery(s, plan)
            notes += self._skip_overwritten(s)
            # Only compare loan lists when this snapshot and the applied events cover the same
            # history. Behind: replay will say exactly what happened. Ahead: stale snapshot.
            if s["newest_event"] == self._last_event():
                notes += self._sync_loans(s)
            notes += self._sync_sessions(s)
        return notes

    def _new_boot(self, s, now):
        had_boot = self._one("SELECT id FROM boots LIMIT 1") is not None
        cur = self.conn.execute(
            "INSERT INTO boots (seen_at, last_t_ms, last_seen, reconciled, device_boot) "
            "VALUES (?, ?, ?, ?, ?)",
            (now_iso(now), s["t_ms"], now, int(s["reconciled"]), s["boot_id"]))
        self.boot_id = cur.lastrowid
        if not had_boot:
            return []
        reason = s.get("reset_reason", "unknown")
        notes = []
        lost = self.conn.execute(
            "UPDATE loans SET state = 'unknown', note = 'station restarted while on loan: check "
            "the holder and settle by hand' WHERE state = 'active' AND boot_id != ?",
            (self.boot_id,)).rowcount
        if lost:
            if s.get("recovery_pending"):
                self.conn.execute("UPDATE loans SET note = 'awaiting database recovery after restart' "
                                  "WHERE state = 'unknown' AND boot_id != ?", (self.boot_id,))
                notes.append(f"station restarted: restoring {lost} outstanding loan(s)")
            else:
                notes.append(f"station restarted: {lost} open loan(s) need checking by hand")
        self.conn.execute(
            "UPDATE sessions SET state = 'closed', detail = 'station restarted', updated_at = ? "
            "WHERE state IN ('pending', 'open', 'unknown')", (now_iso(),))
        self._log("station_restarted", text=f"station restarted (reset: {reason}): loans and "
                                             "events in its memory were lost")
        return notes

    def recovery_request(self, s):
        """Persist a complete plan before sending it. Retries reuse its token and due dates."""
        if not s.get("recovery_pending"):
            return None
        with self.lock, self.conn:
            if s["data_loss_fault"]:
                raise ValueError("Station data was lost; verify records before recovery.")
            plan = self._one("SELECT * FROM recoveries WHERE boot_id = ?", (self.boot_id,))
            boot = self._one("SELECT device_boot FROM boots WHERE id = ?", (self.boot_id,))
            if boot is None or boot["device_boot"] != s["boot_id"]:
                raise ValueError("Recovery STATUS belongs to a different boot.")
            if plan is None:
                rows = self._rows("SELECT * FROM loans WHERE state IN ('active', 'unknown') "
                                  "AND boot_id != ? ORDER BY id", (self.boot_id,))
                if len(rows) > 4:
                    raise ValueError("More than four outstanding records; check old loans before recovery.")
                ids = set()
                counts = {"board": 0, "cable": 0}
                snapshot = []
                for row in rows:
                    if (row["equipment"] not in counts or not row["due_at"] or
                            not 0 < row["device_loan_id"] <= 0xffffffff or
                            not 0 < row["borrower_ref"] <= 0xffffffff or row["device_loan_id"] in ids):
                        raise ValueError("Outstanding loan records are incomplete or ambiguous; check them before recovery.")
                    # Validate the timestamp before a plan can be stored or sent.
                    datetime.fromisoformat(row["due_at"]).timestamp()
                    ids.add(row["device_loan_id"])
                    counts[row["equipment"]] += 1
                    if counts[row["equipment"]] > 2:
                        raise ValueError("Too many loans for one equipment type; check records before recovery.")
                    snapshot.append({"row_id": row["id"], "loan_id": row["device_loan_id"],
                                     "borrower": row["borrower_ref"], "equipment": row["equipment"],
                                     "due_at": row["due_at"]})
                token = secrets.randbits(32) or 1
                self.conn.execute("INSERT INTO recoveries (boot_id, token, snapshot) VALUES (?, ?, ?)",
                                  (self.boot_id, token, json.dumps(snapshot)))
                plan = self._one("SELECT * FROM recoveries WHERE boot_id = ?", (self.boot_id,))
            snapshot = json.loads(plan["snapshot"])
            payload = struct.pack("<IIIB", s["boot_id"], plan["token"], s["t_ms"], len(snapshot))
            for loan in snapshot:
                deadline = datetime.fromisoformat(loan["due_at"]).timestamp()
                remaining = round((deadline - self.status_seen_at) * 1000)
                if not -315576000000 <= remaining <= 86400000:
                    raise ValueError("Loan deadline is outside the recovery range; check the clock and records.")
                payload += struct.pack("<IIBq", loan["loan_id"], loan["borrower"],
                                       0 if loan["equipment"] == "board" else 1, remaining)
            return payload

    def _finish_recovery(self, s, plan):
        if s.get("recovery_id") != plan["token"]:
            raise ValueError("Recovery token does not match the saved plan; lending remains blocked.")
        snapshot = json.loads(plan["snapshot"])
        for loan in snapshot:
            row = self._one("SELECT * FROM loans WHERE id = ?", (loan["row_id"],))
            if (not row or row["state"] not in ("active", "unknown") or
                    row["device_loan_id"] != loan["loan_id"] or row["due_at"] != loan["due_at"] or
                    row["borrower_ref"] != loan["borrower"] or row["equipment"] != loan["equipment"]):
                raise ValueError("A saved loan changed during recovery; verify records before continuing.")
        for loan in snapshot:
            self.conn.execute("UPDATE loans SET boot_id = ?, state = 'active', restored = 1, "
                              "note = 'restored after controller restart' WHERE id = ?",
                              (self.boot_id, loan["row_id"]))
        self.conn.execute("UPDATE recoveries SET applied = 1 WHERE boot_id = ?", (self.boot_id,))
        return [f"restored {len(snapshot)} outstanding loan(s); original deadlines preserved"]

    def recovery_ready(self, s):
        with self.lock:
            if s.get("recovery_pending"):
                return False
            boot = self._one("SELECT device_boot FROM boots WHERE id = ?", (self.boot_id,))
            if boot is None or boot["device_boot"] != s["boot_id"]:
                return False
            plan = self._one("SELECT applied FROM recoveries WHERE boot_id = ?", (self.boot_id,))
            return plan is None or bool(plan["applied"])

    # ---- event history ----

    def _last_event(self):
        return self._one("SELECT last_event FROM boots WHERE id = ?", (self.boot_id,))["last_event"]

    def _set_last_event(self, number):
        self.conn.execute("UPDATE boots SET last_event = ? WHERE id = ?", (number, self.boot_id))

    def _skip_overwritten(self, s):
        """Events older than the station's buffer are gone: count them and move on."""
        first, last = s["first_event"], self._last_event()
        if first <= last + 1:
            return []
        self._set_last_event(first - 1)
        return [f"{first - 1 - last} event(s) lost: overwritten before the laptop collected them"]

    def replay_after(self, s):
        """The event number to request replay from, or None if nothing is missing."""
        with self.lock:
            if self.boot_id is None:
                return None
            last = self._last_event()
            return last if s["newest_event"] > last else None

    def _sync_loans(self, s):
        """STATUS lists every active loan. Fill in any we missed while disconnected, and
        close any the station has ended without us hearing the return."""
        notes = []
        mine = {r["device_loan_id"]: r for r in self._rows(
            "SELECT * FROM loans WHERE boot_id = ? AND state = 'active'", (self.boot_id,))}
        theirs = {loan["loan_id"]: loan for loan in s["loans"]}
        now = time.time()
        for loan_id, loan in theirs.items():
            row = mine.get(loan_id)
            if row is None:
                known = self._one("SELECT id FROM loans WHERE boot_id = ? AND device_loan_id = ?",
                                  (self.boot_id, loan_id))
                if known:
                    continue              # closed here by hand; leave it
                student = self._one("SELECT id FROM students WHERE borrower_ref = ?",
                                    (loan["borrower"],))
                self.conn.execute(
                    "INSERT INTO loans (boot_id, device_loan_id, student_id, borrower_ref, "
                    "equipment, checked_out_at, due_at, overdue, state, note) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                    (self.boot_id, loan_id, student["id"] if student else None, loan["borrower"],
                     EQUIPMENT.get(loan["type"], "?"), now_iso(),
                     now_iso(now + loan["left_s"], timespec="milliseconds"), loan["overdue"],
                     "checkout not seen live (laptop was disconnected); recovered from status"))
                notes.append(f"recovered loan {loan_id} from station status")
            else:
                # Only refine estimates for status-only loans. Event deadlines are
                # based on the device clock, not rounded remaining seconds.
                estimated = row["out_bay"] is None and (row["note"] or "").endswith("recovered from status")
                due = row["due_at"]
                if estimated and loan["left_s"] > 0 and not row["restored"]:
                    due = now_iso(now + loan["left_s"], timespec="milliseconds")
                self.conn.execute("UPDATE loans SET overdue = ?, due_at = ? WHERE id = ?",
                                  (loan["overdue"], due, row["id"]))
        for loan_id, row in mine.items():
            if loan_id not in theirs:
                self.conn.execute(
                    "UPDATE loans SET state = 'returned', returned_at = ?, note = ? WHERE id = ?",
                    (now_iso(), "return not seen live (laptop was disconnected); closed from "
                     "station status", row["id"]))
                notes.append(f"loan {loan_id} was returned while disconnected")
        return notes

    def _sync_sessions(self, s):
        """Settle sessions whose ACK never came, and close any the station has ended."""
        notes = []
        for row in self._rows("SELECT * FROM sessions WHERE boot_id = ? AND state IN "
                              "('pending', 'unknown', 'open')", (self.boot_id,)):
            if s["mode"] and s["session_id"] == row["session_id"]:
                state = "open"
            elif row["state"] == "pending":
                continue                  # its ACK may still be on the way
            elif s["last_session_id"] < row["session_id"]:
                state = "rejected"        # the station never used this session number
            else:
                state = "closed"          # it opened and has since finished or expired
            if state != row["state"]:
                self.conn.execute("UPDATE sessions SET state = ?, updated_at = ? WHERE id = ?",
                                  (state, now_iso(), row["id"]))
                if row["state"] == "unknown":
                    notes.append(f"session {row['session_id']} settled from status: {state}")
        return notes

    # ---- sessions requested by the TA ----

    def begin_session(self, kind, student_id, session_id):
        """Record the request before sending it, so a crash mid-send still leaves a trace."""
        if kind not in ("checkout", "return"):
            raise ValueError("kind must be checkout or return")
        with self.lock, self.conn:
            student = self._one("SELECT * FROM students WHERE id = ?", (student_id,))
            if student is None:
                raise ValueError("unknown student")
            cur = self.conn.execute(
                "INSERT INTO sessions (boot_id, session_id, kind, student_id, borrower_ref, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (self.boot_id, session_id, kind, student_id, student["borrower_ref"],
                 now_iso(), now_iso()))
            return cur.lastrowid, student["borrower_ref"]

    def session_acked(self, row_id, ok, detail):
        """ok=True: the station opened it. ok=False: refused. ok=None: no reply, result unknown."""
        state = "open" if ok else ("unknown" if ok is None else "rejected")
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE sessions SET state = ?, detail = ?, updated_at = ? WHERE id = ? "
                "AND state = 'pending'", (state, detail, now_iso(), row_id))
        return state

    def open_session(self):
        with self.lock:
            return self._one(
                "SELECT se.*, st.name, st.student_number FROM sessions se "
                "LEFT JOIN students st ON st.id = se.student_id "
                "WHERE se.boot_id = ? AND se.state = 'open' ORDER BY se.id DESC LIMIT 1",
                (self.boot_id,))

    # ---- events from the station ----

    def _station_time(self, t_ms):
        """Date device times from STATUS receipt, not from delayed replay arrival.

        Signed modular subtraction handles the 32-bit uptime clock wrapping.
        """
        delta_ms = (t_ms - self.uptime_ms + 0x80000000) % 0x100000000 - 0x80000000
        return self.status_seen_at + delta_ms / 1000

    def record_event(self, e):
        """Store one EVENT and apply it to the loan records. Returns the logged row, or None
        for a duplicate, an out-of-order event, or one from a boot not yet seen in a STATUS."""
        kind = EVENTS.get(e["event"], f"event_{e['event']}")
        bay = BAYS[e["bay"]] if e["bay"] < len(BAYS) else None
        equipment = EQUIPMENT.get(e["type"])
        with self.lock, self.conn:
            boot = self._one("SELECT * FROM boots WHERE id = ?", (self.boot_id,))
            plan = self._one("SELECT applied FROM recoveries WHERE boot_id = ?", (self.boot_id,))
            if plan and not plan["applied"]:
                return None  # Replay after the new boot confirms the snapshot token.
            if boot is None or boot["device_boot"] != e["boot_id"] \
                    or e["number"] != boot["last_event"] + 1:
                return None
            self._set_last_event(e["number"])
            # A replayed event happened in the past: date it from the station's uptime.
            happened = self._station_time(e["t_ms"])
            at = now_iso(happened)
            student = self._one("SELECT * FROM students WHERE borrower_ref = ?", (e["borrower"],)) \
                if e["borrower"] else None
            if kind in ("checkout", "return", "overdue"):
                # Recovery uses this timestamp: retain the wire deadline's milliseconds.
                due = now_iso(self._station_time(e["deadline_ms"]), timespec="milliseconds")
            if kind == "checkout":
                self.conn.execute(
                    "INSERT INTO loans (boot_id, device_loan_id, student_id, borrower_ref, "
                    "equipment, out_bay, session_id, checked_out_at, due_at, state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active') "
                    "ON CONFLICT (boot_id, device_loan_id) DO UPDATE SET out_bay = excluded.out_bay, "
                    "checked_out_at = excluded.checked_out_at, due_at = excluded.due_at, "
                    "session_id = excluded.session_id, note = CASE WHEN loans.state = 'active' "
                    "THEN NULL ELSE loans.note END",
                    (self.boot_id, e["loan_id"], student["id"] if student else None,
                     e["borrower"], equipment, bay, e["session_id"], at, due))
            elif kind == "return":
                self.conn.execute(
                    "UPDATE loans SET state = 'returned', returned_at = ?, return_bay = ?, "
                    "late = ?, due_at = CASE WHEN restored THEN due_at ELSE ? END, note = NULL "
                    "WHERE boot_id = ? AND device_loan_id = ?",
                    (at, bay, e["late"], due, self.boot_id, e["loan_id"]))
            elif kind == "overdue":
                self.conn.execute("UPDATE loans SET overdue = 1, due_at = CASE WHEN restored THEN due_at ELSE ? END, "
                                  "note = CASE WHEN state = 'active' "
                                  "AND note LIKE '%recovered from status' THEN NULL ELSE note END "
                                  "WHERE boot_id = ? AND "
                                  "device_loan_id = ?", (due, self.boot_id, e["loan_id"]))
            elif kind in ("session_finished", "session_expired"):
                self.conn.execute(
                    "UPDATE sessions SET state = ?, updated_at = ? WHERE boot_id = ? AND "
                    "session_id = ? AND state IN ('open', 'unknown', 'pending')",
                    ("finished" if kind == "session_finished" else "expired", now_iso(),
                     self.boot_id, e["session_id"]))
            elif kind == "session_started":
                self.conn.execute(
                    "UPDATE sessions SET state = 'open', updated_at = ? WHERE boot_id = ? AND "
                    "session_id = ? AND state IN ('unknown', 'pending')",
                    (now_iso(), self.boot_id, e["session_id"]))
            return self._log(kind, e, bay, equipment, student, at=at)

    def _log(self, kind, e=None, bay=None, equipment=None, student=None, text=None, at=None):
        e = e or {}
        if text is None:
            text = describe_event(kind, bay, equipment, e, student)
        cur = self.conn.execute(
            "INSERT INTO events (at, boot_id, t_ms, kind, bay, equipment, loan_id, borrower_ref, "
            "session_id, late, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (at or now_iso(), self.boot_id, e.get("t_ms"), kind, bay, equipment, e.get("loan_id") or None,
             e.get("borrower") or None, e.get("session_id") or None, e.get("late"), text))
        return self._one("SELECT * FROM events WHERE id = ?", (cur.lastrowid,))

    def log_note(self, kind, text):
        """Something the host noticed (a repair, a TA action) for the event log."""
        with self.lock, self.conn:
            return self._log(kind, text=text)

    # ---- queries for the dashboard ----

    def loans(self, state=None, limit=200):
        sql = ("SELECT l.*, s.name, s.student_number FROM loans l "
               "LEFT JOIN students s ON s.id = l.student_id")
        args = []
        if state:
            sql += " WHERE l.state = ?"
            args.append(state)
        sql += " ORDER BY l.id DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            return self._rows(sql, args)

    def resolve_loan(self, loan_row_id, note):
        """TA settles an 'unknown' loan (station restarted) after checking the holder."""
        with self.lock, self.conn:
            plan = self._one("SELECT snapshot FROM recoveries WHERE boot_id = ? AND applied = 0",
                             (self.boot_id,))
            if plan and any(loan["row_id"] == loan_row_id for loan in json.loads(plan["snapshot"])):
                raise ValueError("Recovery is in progress; wait before settling this loan.")
            n = self.conn.execute(
                "UPDATE loans SET state = 'resolved', returned_at = ?, note = ? "
                "WHERE id = ? AND state = 'unknown'", (now_iso(), note, loan_row_id)).rowcount
            if not n:
                raise ValueError("only loans marked unknown can be settled by hand")
            self._log("loan_resolved", text=f"loan record {loan_row_id} settled by TA: {note}")

    def events(self, limit=100):
        with self.lock:
            return self._rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    def names_by_ref(self):
        """borrower_ref -> name, for labelling the station's loans on the dashboard."""
        with self.lock:
            return {r["borrower_ref"]: r["name"] for r in
                    self._rows("SELECT borrower_ref, name FROM students")}


def describe_event(kind, bay, equipment, e, student):
    who = student["name"] if student else (f"borrower {e['borrower']}" if e.get("borrower") else "")
    item = f"{equipment} {bay}" if equipment and bay else (equipment or bay or "")
    late = " (late)" if e.get("late") else ""
    return {
        "checkout": f"{who} took {item}",
        "return": f"{who} returned {item}{late}",
        "overdue": f"{who}'s {equipment} is overdue",
        "unexpected_removal": f"{item} removed without a checkout: check the holder",
        "unexpected_return": f"{item} put back outside a return: check the holder",
        "reconciled": "station reconciled: all four bays full",
        "session_started": f"session {e.get('session_id')} opened for {who}",
        "session_finished": f"session {e.get('session_id')} finished",
        "session_expired": f"session {e.get('session_id')} timed out",
        "return_pending": f"{item} returned before the student identified themselves",
        "fault_cleared": "fault cleared after the holder was checked",
        "recovered": "saved loan snapshot restored; check any inventory mismatch",
    }.get(kind, kind).strip()

