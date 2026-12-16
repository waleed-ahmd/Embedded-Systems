"""Loan database tests. No hardware, pyserial or web server needed.
   python3 host/test_database.py"""
import os
import tempfile

import database
from database import LoanDB
from protocol import session_payload

clock = [1_000_000.0]                     # fake host clock, so reboot detection is repeatable
database.time.time = lambda: clock[0]


station = {"boot": 1, "events": 0}       # the fake station's current boot


def status(t_ms, loans=(), reconciled=True, mode=0, session_id=0, last_session_id=0,
           duration=30, boot=None, first=None, newest=None):
    if boot is not None and boot != station["boot"]:
        station.update(boot=boot, events=0)
    newest = station["events"] if newest is None else newest
    first = (1 if newest else 0) if first is None else first
    return {"boot_id": station["boot"], "first_event": first, "newest_event": newest,
            "reset_reason": "task watchdog",
            "t_ms": t_ms, "present": 0x0F, "attention": 0, "pending": 0, "sensors_ready": True,
            "reconciled": reconciled, "fault": False, "boards_free": 2, "cables_free": 2,
            "mode": mode, "session_id": session_id, "borrower": 0, "left_s": 0,
            "last_session_id": last_session_id, "lost_events": 0, "loan_duration_s": duration,
            "loans": [dict(loan_id=i, borrower=b, type=k, overdue=o, left_s=10)
                      for i, b, k, o in loans]}


def event(kind, bay=0xFF, equipment=2, loan_id=0, borrower=0, session_id=0, late=0):
    code = {v: k for k, v in database.EVENTS.items()}[kind]
    return {"event": code, "bay": bay, "type": equipment, "late": late, "loan_id": loan_id,
            "borrower": borrower, "session_id": session_id, "t_ms": 0,
            "number": 0, "boot_id": 0, "deadline_ms": 30000}


def emit(e):
    """Deliver the station's next event."""
    station["events"] += 1
    return db.record_event(dict(e, number=station["events"], boot_id=station["boot"]))


def tick(seconds):
    clock[0] += seconds


# ---- students: the station only ever sees borrower_ref ----
db = LoanDB(":memory:")
alex = db.add_student("Alex Murphy", "26000001")
bea = db.add_student(" Bea Kowalski ", "26000002")
assert (alex["borrower_ref"], bea["borrower_ref"]) == (1001, 1002)
assert bea["name"] == "Bea Kowalski"
for bad in (("Alex Again", "26000001"), ("", "1"), ("Name", " ")):
    try:
        db.add_student(*bad)
        assert False, f"accepted {bad}"
    except ValueError:
        pass
assert [s["name"] for s in db.find_students("kow")] == ["Bea Kowalski"]
assert len(db.find_students("2600000")) == 2
assert db.seed_demo() == 2                # Alex and Bea already exist

# ---- sessions: open only after the station says OK ----
assert db.observe_status(status(1000)) == []
row, ref = db.begin_session("checkout", alex["id"], 1)
assert ref == 1001 and b"26000001" not in session_payload(1, ref)
assert db.open_session() is None          # pending is not open
assert db.session_acked(row, True, "OK") == "open"
assert db.open_session()["name"] == "Alex Murphy"

# loans come from station EVENTs only
tick(1)
emit(event("checkout", bay=0, equipment=0, loan_id=1, borrower=1001, session_id=1))
emit(event("session_finished", session_id=1, borrower=1001))
assert db.open_session() is None
[loan] = db.loans("active")
assert (loan["name"], loan["equipment"], loan["out_bay"], loan["device_loan_id"]) == \
    ("Alex Murphy", "board", "B01", 1)
assert loan["due_at"] is not None
tick(1)
assert db.observe_status(status(3000, loans=[(1, 1001, 0, 0)], last_session_id=1)) == []

tick(1)
emit(event("overdue", equipment=0, loan_id=1, borrower=1001))
assert db.loans("active")[0]["overdue"] == 1
emit(event("return", bay=1, equipment=0, loan_id=1, borrower=1001, late=1))
[loan] = db.loans("returned")
assert (loan["return_bay"], loan["late"]) == ("B02", 1)
assert "Alex Murphy returned board B02 (late)" in [e["text"] for e in db.events()]

# no reply: unknown until a STATUS settles it
row, _ = db.begin_session("checkout", bea["id"], 2)
assert db.session_acked(row, None, "no reply") == "unknown"
tick(1)
notes = db.observe_status(status(5000, mode=1, session_id=2, last_session_id=2))
assert notes == ["session 2 settled from status: open"]
assert db.open_session()["name"] == "Bea Kowalski"
row, _ = db.begin_session("return", alex["id"], 3)
db.session_acked(row, None, "no reply")
tick(1)
db.observe_status(status(6000, mode=1, session_id=2, last_session_id=2))
assert db.loans() and [s["state"] for s in db._rows(
    "SELECT state FROM sessions WHERE session_id = 3")] == ["rejected"]
row, _ = db.begin_session("checkout", alex["id"], 4)
assert db.session_acked(row, False, "not ready") == "rejected"

# ---- missed while disconnected: STATUS repairs the records ----
tick(1)
notes = db.observe_status(status(7000, loans=[(2, 1002, 1, 0)], last_session_id=2))
assert notes == ["recovered loan 2 from station status"]
[loan] = db.loans("active")
assert (loan["name"], loan["equipment"], loan["out_bay"]) == ("Bea Kowalski", "cable", None)
tick(1)
notes = db.observe_status(status(8000, loans=[], last_session_id=2))
assert notes == ["loan 2 was returned while disconnected"]
assert db.loans("active") == []

# ---- reboots ----
emit(event("checkout", bay=3, equipment=1, loan_id=3, borrower=1001, session_id=5))
tick(1)
assert db.observe_status(status(9000, loans=[(3, 1001, 1, 0)], last_session_id=5)) == []
tick(1)                                   # a normal second later, uptime slightly behind: same boot
assert db.observe_status(status(9900, loans=[(3, 1001, 1, 0)], last_session_id=5)) == []
first_boot = db.boot_id
tick(1)
notes = db.observe_status(status(400, reconciled=False, boot=2))    # new boot ID
assert db.boot_id != first_boot
assert notes == ["station restarted: 1 open loan(s) need checking by hand"]
[loan] = db.loans("unknown")
db.resolve_loan(loan["id"], "cable found in C01")
assert db.loans("resolved")[0]["note"] == "cable found in C01"
try:
    db.resolve_loan(loan["id"], "again")
    assert False, "resolved twice"
except ValueError:
    pass

# loan IDs restart after a reboot without clashing with the old boot's loan 1
emit(event("checkout", bay=0, equipment=0, loan_id=1, borrower=1002, session_id=1))
assert len(db.loans()) == 4 and db.loans("active")[0]["name"] == "Bea Kowalski"
db.close()

# ---- the laptop app restarts; was the station rebooted meanwhile? (file DB) ----
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "loans.db")
    db = LoanDB(path)
    db.observe_status(status(60_000))
    boot = db.boot_id
    db.close()

    tick(30)                              # app restarted 30 s later, station kept running
    db = LoanDB(path)
    db.observe_status(status(90_000))
    assert db.boot_id == boot
    db.close()

    tick(86_400)                          # a day later the station has been reset,
    db = LoanDB(path)                     # though its uptime is higher than before
    db.observe_status(status(7_200_000, boot=3))
    assert db.boot_id != boot
    db.close()

# ---- event replay after the laptop was away ----
station.update(boot=10, events=0)
db = LoanDB(":memory:")
alex = db.add_student("Alex Murphy", "26000001")
db.observe_status(status(1000))
# While away: a loan was taken and returned, and something was removed without a checkout.
missed = [event("checkout", bay=0, equipment=0, loan_id=1, borrower=1001, session_id=1),
          event("return", bay=1, equipment=0, loan_id=1, borrower=1001, session_id=2),
          event("unexpected_removal", bay=2, equipment=1)]
missed = [dict(e, number=n, boot_id=10, t_ms=2000 * n) for n, e in enumerate(missed, 1)]
tick(60)
back = status(61_000, newest=3)
assert db.observe_status(back) == [] and db.replay_after(back) == 0
assert db.record_event(missed[1]) is None                 # out of order: ask again
assert all(db.record_event(e) for e in missed)
assert db.replay_after(back) is None
[loan] = db.loans()
assert (loan["state"], loan["out_bay"], loan["return_bay"]) == ("returned", "B01", "B02")
assert loan["checked_out_at"] < loan["returned_at"] < database.now_iso()   # dated when it happened
rows = len(db.events())
assert [db.record_event(e) for e in missed] == [None] * 3  # replayed twice: no duplicates
assert len(db.events()) == rows and len(db.loans()) == 1
assert db.record_event(dict(missed[0], number=4, boot_id=99)) is None      # unknown boot

# ---- the buffer overflowed while away: count what is gone, replay the rest ----
full = status(90_000, first=73, newest=200)
assert db.observe_status(full) == ["69 event(s) lost: overwritten before the laptop collected them"]
assert db.replay_after(full) == 72
db.close()

# ---- a database from before event replay is upgraded in place ----
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "old.db")
    old = database.sqlite3.connect(path)
    old.execute("CREATE TABLE boots (id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL, "
                "last_t_ms INTEGER NOT NULL, last_seen REAL NOT NULL, "
                "reconciled INTEGER NOT NULL DEFAULT 0)")
    old.execute("INSERT INTO boots VALUES (1, 'x', 0, 0, 0)")
    old.commit()
    old.close()
    db = LoanDB(path)
    db.observe_status(status(1000))
    assert db.boot_id == 2
    db.close()

print("database: students, sessions, event-driven loans, recovery and reboots OK")

# ---- review regressions: independently migrated columns ----
for extras in ('', ', device_boot INTEGER', ', last_event INTEGER NOT NULL DEFAULT 0'):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'partial-upgrade.db')
        old = database.sqlite3.connect(path)
        old.execute('CREATE TABLE boots (id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL, '
                    'last_t_ms INTEGER NOT NULL, last_seen REAL NOT NULL, '
                    'reconciled INTEGER NOT NULL DEFAULT 0' + extras + ')')
        old.execute("INSERT INTO boots (id, seen_at, last_t_ms, last_seen) VALUES (1, 'kept', 0, 0)")
        old.commit()
        old.close()
        for _ in range(2):
            migrated = LoanDB(path)
            columns = {r['name'] for r in migrated.conn.execute('PRAGMA table_info(boots)')}
            assert {'device_boot', 'last_event'} <= columns
            assert migrated._one('SELECT seen_at FROM boots WHERE id=1')['seen_at'] == 'kept'
            migrated.close()

# Historical event times are anchored to receipt of STATUS, not replay delivery.
station.update(boot=50, events=0)
db = LoanDB(':memory:')
alex = db.add_student('Alice', 'A')
snapshot_time = clock[0]
back = status(61000, newest=2, duration=120)
db.observe_status(back)
tick(5)  # Delayed batch: neither timestamps nor deadlines should move by five seconds.
checkout = dict(event('checkout', bay=0, equipment=0, loan_id=1,
                      borrower=alex['borrower_ref'], session_id=1),
                boot_id=50, number=1, t_ms=2000, deadline_ms=32000)
returned = dict(checkout, event=2, bay=1, number=2, t_ms=33000, late=1)
assert db.record_event(checkout)
assert db.record_event(returned)
loan = db.loans('returned')[0]
from datetime import datetime
assert datetime.fromisoformat(loan['checked_out_at']).timestamp() == snapshot_time - 59
assert datetime.fromisoformat(loan['returned_at']).timestamp() == snapshot_time - 28
assert datetime.fromisoformat(loan['due_at']).timestamp() == snapshot_time - 29
assert loan['late'] == 1 and loan['return_bay'] == 'B02'
assert db.record_event(returned) is None
# Correct subtraction across 32-bit uptime wrap, without inventing a reboot.
wrapped = status(80, newest=2, duration=120)
db.observe_status(wrapped)
assert abs(db._station_time(0xffffff00) - (clock[0] - 0.336)) < 0.001
db.close()

# Event-derived deadlines survive rounded STATUS estimates, changed defaults,
# and overdue snapshots.
station.update(boot=51, events=0)
db = LoanDB(':memory:')
a = db.add_student('Alice', 'A')
db.observe_status(status(1000))
e = dict(event('checkout', bay=0, equipment=0, loan_id=1, borrower=a['borrower_ref']),
         number=1, boot_id=51, t_ms=2000, deadline_ms=32000)
assert db.record_event(e)
event_due = db.loans("active")[0]["due_at"]
s = status(2000, loans=[(1, a['borrower_ref'], 0, 0)], newest=1, duration=120)
s['loans'][0]['left_s'] = 29
db.observe_status(s)
due = db.loans('active')[0]['due_at']
assert due == event_due
assert datetime.fromisoformat(due).timestamp() == clock[0] + 31
tick(1)
s['t_ms'] += 1000
s['loans'][0]['left_s'] = 28
db.observe_status(s)
assert db.loans('active')[0]['due_at'] == due
tick(60)
s['t_ms'] += 60000
s['loans'][0].update(left_s=0, overdue=1)
db.observe_status(s)
assert db.loans('active')[0]['due_at'] == due
db.close()

# On host restart, pre-STATUS returns wait for replay instead of being inferred
# from the absence of the loan in the first snapshot.
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, 'reconnect.db')
    station.update(boot=52, events=0)
    db = LoanDB(path)
    a = db.add_student('Alice', 'A')
    db.observe_status(status(1000))
    e = dict(event('checkout', bay=0, equipment=0, loan_id=1, borrower=a['borrower_ref']),
             boot_id=52, number=1, t_ms=2000, deadline_ms=32000)
    assert db.record_event(e)
    db.close()
    db = LoanDB(path)
    returned = dict(e, event=2, number=2, bay=1, t_ms=33000, late=1)
    assert db.record_event(returned) is None
    back = status(34000, newest=2)
    db.observe_status(back)
    assert db.replay_after(back) == 1
    assert db.loans('active')  # Do not silently close before receiving the return event.
    assert db.record_event(returned)
    loan = db.loans('returned')[0]
    assert loan['late'] == 1 and loan['return_bay'] == 'B02'
    db.close()

print('database regressions: partial upgrades, delayed replay, captured deadlines and reconnects OK')

# A status-only loan can still refine its estimate. An authoritative overdue
# event replaces that estimate and prevents later snapshots changing it.
station.update(boot=53, events=0)
db = LoanDB(':memory:')
a = db.add_student('Alice', 'A')
s = status(1000, loans=[(1, a['borrower_ref'], 0, 0)])
db.observe_status(s)
tick(2)
s['t_ms'] += 2000
s['loans'][0]['left_s'] = 7
db.observe_status(s)
assert datetime.fromisoformat(db.loans('active')[0]['due_at']).timestamp() == clock[0] + 7
e = dict(event('overdue', equipment=0, loan_id=1, borrower=a['borrower_ref']),
         boot_id=53, number=1, t_ms=4000, deadline_ms=4000)
assert db.record_event(e)
due = db.loans('active')[0]['due_at']
s['newest_event'] = 1
s['loans'][0]['left_s'] = 99
db.observe_status(s)
assert db.loans('active')[0]['due_at'] == due
db.close()
print('PASS: event deadlines preserved; status-only estimates remain recoverable')
