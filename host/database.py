"""
LabDock RT loan records (SQLite, standard library only).

Who owns what:
  * The station owns the live loans. A loan row is created or closed here only when
    the station reports it (an EVENT, or a STATUS seen after a disconnect), never
    because the dashboard asked for something. So the record follows what really happened.
  * Student names and numbers live only here. The station sees a borrower_ref, a
    number this database hands out (1001, 1002, ...), never the student number.

Station loan IDs restart at 1 after every reboot, so loans are keyed by (boot, loan ID).
A reboot is recognised by the random boot ID carried in STATUS and EVENT. Loans still open from an earlier boot become "unknown": the station has
forgotten them, and the TA must check the holder and settle them by hand.

All methods are thread-safe (one connection, one lock): the serial reader thread
and the web server's worker threads both call in.
"""
from collections import deque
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
    device_boot INTEGER,                     -- random identity supplied by the station
    last_t_ms   INTEGER NOT NULL,             -- latest station uptime seen
    last_seen   REAL NOT NULL,                -- host clock (epoch s) when it was seen
    reconciled  INTEGER NOT NULL DEFAULT 0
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
    state          TEXT NOT NULL,             -- active | returned | unknown | resolved
    returned_at    TEXT,
    return_bay     TEXT,
    late           INTEGER,
    note           TEXT,
    UNIQUE (boot_id, device_loan_id)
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


def now_iso(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t).isoformat(timespec="seconds")


class LoanDB:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        # Existing Stage 5 databases are upgraded without discarding history.
        if 'device_boot' not in {row[1] for row in self.conn.execute('PRAGMA table_info(boots)')}:
            self.conn.execute('ALTER TABLE boots ADD COLUMN device_boot INTEGER')
            self.conn.commit()
        self.lock = threading.RLock()
        self.boot_id = None               # the boot we are talking to, once a STATUS arrives
        self.pending_events = deque()
        self.ready_events = []
        self.uptime_ms = 0
        self.status_seen_at = 0.0
        self.loan_duration_s = None       # from the latest STATUS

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

    def seed_demo(self):
        """Fictional students for development and the demo. Never use real data here."""
        demo = [("Alex Murphy", "26000001"), ("Bea Kowalski", "26000002"),
                ("Chidi Okafor", "26000003"), ("Dana Byrne", "26000004")]
        added = 0
        for name, number in demo:
            try:
                self.add_student(name, number)
                added += 1
            except ValueError:
                pass                      # already there
        return added

    # ---- station boots ----

    def observe_status(self, s):
        """Call with every STATUS. Detects a reboot, then makes the records agree with the
        station. Returns a list of notes (strings) describing anything it had to repair."""
        notes = []
        with self.lock, self.conn:
            self.loan_duration_s = s["loan_duration_s"]
            self.uptime_ms = s["t_ms"]
            self.status_seen_at = time.time()
            boot = self._one("SELECT * FROM boots WHERE id = ?", (self.boot_id,)) \
                if self.boot_id else self._one("SELECT * FROM boots ORDER BY id DESC LIMIT 1")
            now = time.time()
            if boot is None or boot["device_boot"] != s["boot_id"]:
                notes += self._new_boot(s, now)
            else:
                self.boot_id = boot["id"]
                self.conn.execute("UPDATE boots SET last_t_ms = ?, last_seen = ?, reconciled = ? "
                                  "WHERE id = ?", (s["t_ms"], now, int(s["reconciled"]), self.boot_id))
            # Apply early events before snapshot repair, preserving actual return
            # bay/lateness and checkout metadata instead of inventing a repair.
            waiting = self.pending_events
            self.pending_events = deque()
            for event in waiting:
                if event["boot_id"] == s["boot_id"]:
                    self.ready_events.append(self._record_event(event))
                else:
                    notes.append("discarded an event from a different station boot")
            notes += self._sync_loans(s)
            notes += self._sync_sessions(s)
        return notes

    def _new_boot(self, s, now):
        had_boot = self._one("SELECT id FROM boots LIMIT 1") is not None
        cur = self.conn.execute("INSERT INTO boots (seen_at, last_t_ms, last_seen, reconciled, device_boot) "
                                "VALUES (?, ?, ?, ?, ?)",
                                (now_iso(now), s["t_ms"], now, int(s["reconciled"]), s["boot_id"]))
        self.boot_id = cur.lastrowid
        if not had_boot:
            return []
        notes = []
        lost = self.conn.execute(
            "UPDATE loans SET state = 'unknown', note = 'station restarted while on loan: check "
            "the holder and settle by hand' WHERE state = 'active' AND boot_id != ?",
            (self.boot_id,)).rowcount
        if lost:
            notes.append(f"station restarted: {lost} open loan(s) need checking by hand")
        self.conn.execute(
            "UPDATE sessions SET state = 'closed', detail = 'station restarted', updated_at = ? "
            "WHERE state IN ('pending', 'open', 'unknown')", (now_iso(),))
        self._log("station_restarted", text="station restarted: loans in its memory were lost")
        return notes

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
                     now_iso(now + loan["left_s"]), loan["overdue"],
                     "checkout not seen live (laptop was disconnected); recovered from status"))
                notes.append(f"recovered loan {loan_id} from station status")
            else:
                # Remaining time belongs to this loan, not the current default
                # duration. Do not move an already elapsed deadline to now.
                due = now_iso(now + loan["left_s"]) if loan["left_s"] > 0 else row["due_at"]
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

    def record_event(self, e):
        """Never apply an event to a guessed boot, including after reconnects."""
        with self.lock, self.conn:
            boot = self._one("SELECT device_boot FROM boots WHERE id = ?", (self.boot_id,))
            if boot is None or boot["device_boot"] != e["boot_id"]:
                if len(self.pending_events) >= 256:
                    raise ValueError("too many events before boot identification; check station history")
                self.pending_events.append(dict(e))
                return None
            return self._record_event(e)

    def take_ready_events(self):
        with self.lock:
            events, self.ready_events = self.ready_events, []
            return events

    def _record_event(self, e):
        """Apply an event after identifying its boot; caller holds the DB lock."""
        kind = EVENTS.get(e["event"], f"event_{e['event']}")
        bay = BAYS[e["bay"]] if e["bay"] < len(BAYS) else None
        equipment = EQUIPMENT.get(e["type"])
        student = self._one("SELECT * FROM students WHERE borrower_ref = ?", (e["borrower"],)) \
            if e["borrower"] else None
        if kind in ("checkout", "return", "overdue"):
            # Captured before the loan is cleared; independent of delivery delay
            # and the duration configured for subsequent loans.
            delta_ms = (e["deadline_ms"] - self.uptime_ms + 0x80000000) % 0x100000000 - 0x80000000
            due = now_iso(self.status_seen_at + delta_ms / 1000)
        if kind == "checkout":
            self.conn.execute(
                "INSERT INTO loans (boot_id, device_loan_id, student_id, borrower_ref, "
                "equipment, out_bay, session_id, checked_out_at, due_at, state) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active') "
                "ON CONFLICT (boot_id, device_loan_id) DO UPDATE SET out_bay = excluded.out_bay",
                (self.boot_id, e["loan_id"], student["id"] if student else None,
                 e["borrower"], equipment, bay, e["session_id"], now_iso(), due))
        elif kind == "return":
            self.conn.execute(
                "UPDATE loans SET state = 'returned', returned_at = ?, return_bay = ?, "
                "late = ?, due_at = ? WHERE boot_id = ? AND device_loan_id = ?",
                (now_iso(), bay, e["late"], due, self.boot_id, e["loan_id"]))
        elif kind == "overdue":
            self.conn.execute("UPDATE loans SET overdue = 1, due_at = ? WHERE boot_id = ? AND "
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
        return self._log(kind, e, bay, equipment, student)

    def _log(self, kind, e=None, bay=None, equipment=None, student=None, text=None):
        e = e or {}
        if text is None:
            text = describe_event(kind, bay, equipment, e, student)
        cur = self.conn.execute(
            "INSERT INTO events (at, boot_id, t_ms, kind, bay, equipment, loan_id, borrower_ref, "
            "session_id, late, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), self.boot_id, e.get("t_ms"), kind, bay, equipment, e.get("loan_id") or None,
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
        "reconciled": "station reconciled: all six bays full",
        "session_started": f"session {e.get('session_id')} opened for {who}",
        "session_finished": f"session {e.get('session_id')} finished",
        "session_expired": f"session {e.get('session_id')} timed out",
        "return_pending": f"{item} returned before the student identified themselves",
        "fault_cleared": "fault cleared after the holder was checked",
    }.get(kind, kind).strip()

