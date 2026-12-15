"""Loan database tests. No hardware, pyserial or web server needed.
   python3 host/test_database.py"""
import os
import tempfile

import database
from database import LoanDB
from protocol import session_payload

device_boot = [1]
clock = [1_000_000.0]                     # fake host clock, so reboot detection is repeatable
database.time.time = lambda: clock[0]


def status(t_ms, loans=(), reconciled=True, mode=0, session_id=0, last_session_id=0,
           duration=30):
    return {"boot_id": device_boot[0], "t_ms": t_ms, "present": 0x3F, "attention": 0, "pending": 0, "sensors_ready": True,
            "reconciled": reconciled, "fault": False, "boards_free": 3, "cables_free": 3,
            "mode": mode, "session_id": session_id, "borrower": 0, "left_s": 0,
            "last_session_id": last_session_id, "lost_events": 0, "loan_duration_s": duration,
            "loans": [dict(loan_id=i, borrower=b, type=k, overdue=o, left_s=10)
                      for i, b, k, o in loans]}


def event(kind, bay=0xFF, equipment=2, loan_id=0, borrower=0, session_id=0, late=0):
    code = {v: k for k, v in database.EVENTS.items()}[kind]
    return {"boot_id": device_boot[0], "deadline_ms": 30000, "event": code, "bay": bay, "type": equipment, "late": late, "loan_id": loan_id,
            "borrower": borrower, "session_id": session_id, "t_ms": 0}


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
db.record_event(event("checkout", bay=0, equipment=0, loan_id=1, borrower=1001, session_id=1))
db.record_event(event("session_finished", session_id=1, borrower=1001))
assert db.open_session() is None
[loan] = db.loans("active")
assert (loan["name"], loan["equipment"], loan["out_bay"], loan["device_loan_id"]) == \
    ("Alex Murphy", "board", "B01", 1)
assert loan["due_at"] is not None
tick(1)
assert db.observe_status(status(3000, loans=[(1, 1001, 0, 0)], last_session_id=1)) == []

tick(1)
db.record_event(event("overdue", equipment=0, loan_id=1, borrower=1001))
assert db.loans("active")[0]["overdue"] == 1
db.record_event(event("return", bay=1, equipment=0, loan_id=1, borrower=1001, late=1))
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
db.record_event(event("checkout", bay=3, equipment=1, loan_id=3, borrower=1001, session_id=5))
tick(1)
assert db.observe_status(status(9000, loans=[(3, 1001, 1, 0)], last_session_id=5)) == []
tick(1)                                   # a normal second later, uptime slightly behind: same boot
assert db.observe_status(status(9900, loans=[(3, 1001, 1, 0)], last_session_id=5)) == []
first_boot = db.boot_id
tick(1)
device_boot[0] += 1
notes = db.observe_status(status(400, reconciled=False))     # uptime went backwards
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
db.record_event(event("checkout", bay=0, equipment=0, loan_id=1, borrower=1002, session_id=1))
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

    tick(86_400)                          # a day later: the station has been up only 2 h,
    db = LoanDB(path)                     # more than before, but far less than a day
    device_boot[0] += 1
    db.observe_status(status(7_200_000))
    assert db.boot_id != boot
    db.close()

print("database: students, sessions, event-driven loans, recovery and reboots OK")

# ---- review regressions: explicit boots, early events, authoritative deadlines ----
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, 'regressions.db')
    db = LoanDB(path)
    a = db.add_student('Alice', 'A')
    b = db.add_student('Bob', 'B')
    db.observe_status(status(3000, loans=[(1, a['borrower_ref'], 0, 0)]))
    boot = db.boot_id
    tick(1)
    device_boot[0] += 1
    # Restart + reconciliation can finish before the next observed STATUS.
    db.observe_status(status(500, loans=[(1, b['borrower_ref'], 0, 0)]))
    assert db.boot_id != boot
    assert db.loans('unknown')[0]['borrower_ref'] == a['borrower_ref']
    assert db.loans('active')[0]['borrower_ref'] == b['borrower_ref']
    db.close()

    db = LoanDB(path)
    # The return arrives before this host instance has identified the boot.
    early_return = event('return', bay=1, equipment=0, loan_id=1,
                         borrower=b['borrower_ref'], late=1)
    assert db.record_event(early_return) is None
    tick(1)
    db.observe_status(status(1500))
    returned = db.loans('returned')[0]
    assert returned['late'] == 1 and returned['return_bay'] == 'B02'
    assert len(db.take_ready_events()) == 1
    assert db.take_ready_events() == []
    db.close()

    db = LoanDB(path)
    tick(1)
    # Checkout can also arrive before initial STATUS: no NOT NULL failure.
    assert db.record_event(event('checkout', bay=0, equipment=0, loan_id=2,
                                 borrower=b['borrower_ref'])) is None
    snap = status(2500, loans=[(2, b['borrower_ref'], 0, 0)], duration=60)
    snap['loans'][0]['left_s'] = 59
    db.observe_status(snap)
    active = db.loans('active')[0]
    from datetime import datetime
    assert datetime.fromisoformat(active['due_at']).timestamp() == clock[0] + 59
    assert active['out_bay'] == 'B01'
    # A changed default never changes the deadline of an already active loan.
    tick(1)
    snap['t_ms'] += 1000
    snap['loan_duration_s'] = 120
    snap['loans'][0]['left_s'] = 58
    db.observe_status(snap)
    assert db.loans('active')[0]['due_at'] == active['due_at']
    tick(60)
    snap['t_ms'] += 60000
    snap['loans'][0].update(left_s=0, overdue=1)
    db.observe_status(snap)
    assert db.loans('active')[0]['due_at'] == active['due_at']
    db.close()

    # Upgrade an existing database; old history is retained for manual review.
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute('ALTER TABLE boots DROP COLUMN device_boot')
    conn.commit()
    conn.close()
    db = LoanDB(path)
    assert 'device_boot' in {row[1] for row in db.conn.execute('PRAGMA table_info(boots)')}
    db.observe_status(snap)
    assert db.loans('unknown')
    db.close()

print('database regressions: reused IDs, pre-STATUS events, deadlines and schema migration OK')

# A buffered checkout/return pair is never present in STATUS. Its original
# deadline must still be correct, even if a different default is reported later.
db = LoanDB(':memory:')
e = event('checkout', bay=0, equipment=0, loan_id=1, borrower=1001)
e.update(t_ms=1000, deadline_ms=31000)
assert db.record_event(e) is None
returned = dict(e, event=2, bay=1, t_ms=40000, late=1)
assert db.record_event(returned) is None
db.observe_status(status(41000, duration=120))
row = db.loans('returned')[0]
assert datetime.fromisoformat(row['due_at']).timestamp() == clock[0] - 10
assert row['return_bay'] == 'B02' and row['late'] == 1
assert len(db.take_ready_events()) == 2
db.close()
print('database regression: replayed completed loans retain captured deadlines OK')
