"""Durable restart plans: confirmation, retries, host crashes and preserved deadlines."""
import json
from datetime import datetime
from pathlib import Path
import struct
import sqlite3
import tempfile
from unittest.mock import patch

import database
from database import LoanDB


def status(boot=1, **changes):
    value = {"boot_id": boot, "t_ms": 1000, "first_event": 0, "newest_event": 0,
             "reset_reason": "power-on", "lost_events": 0, "reconciled": True,
             "data_loss_fault": False, "fault": False, "mode": 0, "session_id": 0,
             "last_session_id": 0, "loan_duration_s": 7200, "loans": [],
             "recovery_pending": False, "recovery_id": 0}
    value.update(changes)
    return value


def loan(ident=1, kind=0, left=20):
    return {"loan_id": ident, "borrower": 1001, "type": kind, "left_s": left, "overdue": left == 0}


def event(number, kind, boot=2):
    return {"boot_id": boot, "number": number, "event": kind, "bay": 0, "type": 0,
            "loan_id": 1, "borrower": 1001, "session_id": 0, "t_ms": 1500,
            "deadline_ms": 1000, "late": kind == 2}


with tempfile.TemporaryDirectory() as tmp, patch.object(database.time, "time", return_value=10000) as clock:
    path = Path(tmp) / "loans.db"
    db = LoanDB(path)
    student = db.add_student("Recovery Test", "TEST-001")
    db.observe_status(status(loans=[loan()]))
    original = db.loans("active")[0]
    due = original["due_at"]
    clock.return_value += 5
    startup = status(2, t_ms=500, recovery_pending=True, reconciled=False)
    db.observe_status(startup)
    assert db.loans("unknown")[0]["id"] == original["id"]
    assert not db.recovery_ready(startup)
    payload = db.recovery_request(startup)
    boot, token, reference, count = struct.unpack_from("<IIIB", payload)
    assert boot == 2 and token and reference == 500 and count == 1
    ident, borrower, equipment, remaining = struct.unpack_from("<IIBq", payload, 13)
    assert (ident, borrower, equipment, remaining) == (1, 1001, 0, 15000)
    try:
        db.resolve_loan(original["id"], "Cannot change a recovery in flight")
        raise AssertionError("in-flight recovery loan settled by hand")
    except ValueError:
        pass
    assert db.record_event(event(1, 12)) is None  # no event can close a source record before confirmation
    assert db._last_event() == 0
    db.close()

    # Host crashes before the ACK arrives. Reopen SQLite and reuse the stored token.
    clock.return_value += 3
    db = LoanDB(path)
    startup["t_ms"] = 3500
    db.observe_status(startup)
    retry = db.recovery_request(startup)
    assert struct.unpack_from("<I", retry, 4)[0] == token
    assert struct.unpack_from("<q", retry, 22)[0] == 12000
    assert db.loans("unknown")[0]["due_at"] == due
    db.close()

    # ESP32 accepted the snapshot before another host crash. Its STATUS is enough to confirm.
    db = LoanDB(path)
    complete = status(2, t_ms=3500, recovery_id=token, newest_event=1, first_event=1, loans=[loan(left=12)])
    db.observe_status(complete)
    assert db.recovery_ready(complete) and db.recovery_request(complete) is None
    restored = db.loans("active")[0]
    assert restored["id"] == original["id"] and restored["student_id"] == student["id"]
    assert restored["checked_out_at"] == original["checked_out_at"] and restored["due_at"] == due
    assert restored["restored"] == 1
    assert db.record_event(event(1, 12)) is not None
    db.observe_status(complete)
    assert len(db.loans()) == 1

    # Neither rounded STATUS nor later event dating can change a restored due date.
    clock.return_value += 1
    complete["loans"][0]["left_s"] = 100
    db.observe_status(complete)
    assert db.loans("active")[0]["due_at"] == due
    assert db.record_event(event(2, 3)) is not None
    assert db.loans("active")[0]["due_at"] == due
    assert db.record_event(event(3, 2)) is not None
    returned = db.loans("returned")[0]
    assert returned["id"] == original["id"] and returned["due_at"] == due and returned["late"] == 1
    db.observe_status(status(3, recovery_pending=True))
    assert db.recovery_request(status(3, recovery_pending=True))[12] == 0
    db.close()

    # Already expired loans retain negative remaining time, rather than receiving a new duration.
    db = LoanDB(":memory:")
    db.observe_status(status(loans=[loan()]))
    clock.return_value += 30
    startup = status(2, recovery_pending=True)
    db.observe_status(startup)
    payload = db.recovery_request(startup)
    assert struct.unpack_from("<q", payload, 22)[0] == -10000
    db.close()

    # A clean database sends an explicit empty snapshot; it never invents previous borrowers.
    db = LoanDB(":memory:")
    startup = status(recovery_pending=True, reconciled=False)
    db.observe_status(startup)
    payload = db.recovery_request(startup)
    assert len(payload) == 13 and payload[12] == 0
    token = struct.unpack_from("<I", payload, 4)[0]
    db.observe_status(status(recovery_id=token, reconciled=False))
    assert db.recovery_ready(status()) and db.loans() == []
    assert not db.recovery_ready(status(99))
    db.close()

    # All four items can legitimately remain borrowed while recovery completes.
    db = LoanDB(":memory:")
    loans = [loan(i + 1, i // 2) for i in range(4)]
    db.observe_status(status(loans=loans))
    db.observe_status(status(2, recovery_pending=True))
    payload = db.recovery_request(status(2, recovery_pending=True))
    assert len(payload) == 81 and payload[12] == 4
    token = struct.unpack_from("<I", payload, 4)[0]
    db.observe_status(status(2, recovery_id=token, loans=loans))
    assert len(db.loans("active")) == 4
    db.close()

    # Bad saved records must leave recovery blocked and preserve the original loans.
    for corruption in ("due_at = NULL", "equipment = 'unknown'", "borrower_ref = 0"):
        db = LoanDB(":memory:")
        db.observe_status(status(loans=[loan()]))
        db.conn.execute("UPDATE loans SET " + corruption)
        db.conn.commit()
        startup = status(2, recovery_pending=True)
        db.observe_status(startup)
        try:
            db.recovery_request(startup)
            raise AssertionError("invalid saved record accepted")
        except ValueError:
            pass
        assert not db.recovery_ready(startup) and len(db.loans("unknown")) == 1
        db.close()

    # A mismatched token must not migrate or close records.
    db = LoanDB(":memory:")
    db.observe_status(status(loans=[loan()]))
    db.observe_status(status(2, recovery_pending=True))
    payload = db.recovery_request(status(2, recovery_pending=True))
    token = struct.unpack_from("<I", payload, 4)[0]
    try:
        db.observe_status(status(2, recovery_id=token ^ 1))
        raise AssertionError("wrong token accepted")
    except ValueError:
        pass
    assert len(db.loans("unknown")) == 1 and not db.recovery_ready(status(2))
    db.close()

# Fractional-second due times must survive persistence, restart and subsequent events.
with patch.object(database.time, "time", return_value=10000.9) as clock:
    db = LoanDB(":memory:")
    db.observe_status(status())
    checkout = event(1, 1, boot=1)
    checkout.update(t_ms=1000, deadline_ms=5000)
    original_due = db._station_time(checkout["deadline_ms"])
    db.record_event(checkout)
    saved_due = db.loans("active")[0]["due_at"]
    assert datetime.fromisoformat(saved_due).timestamp() == original_due
    clock.return_value = 10001.1
    startup = status(2, t_ms=100, recovery_pending=True, reconciled=False)
    db.observe_status(startup)
    payload = db.recovery_request(startup)
    assert struct.unpack_from("<q", payload, 22)[0] == 3800  # previously 2900 ms
    token = struct.unpack_from("<I", payload, 4)[0]
    complete = status(2, t_ms=100, recovery_id=token, loans=[loan(left=4)])
    db.observe_status(complete)
    db.record_event(event(1, 3))
    db.record_event(event(2, 2))
    assert db.loans("returned")[0]["due_at"] == saved_due
    db.close()

    # Status-only estimates also retain their host receipt fraction.
    clock.return_value = 10000.9
    db = LoanDB(":memory:")
    db.observe_status(status(loans=[loan(left=20)]))
    assert datetime.fromisoformat(db.loans("active")[0]["due_at"]).timestamp() == 10020.9
    clock.return_value = 10001.2
    db.observe_status(status(loans=[loan(left=19)]))
    assert datetime.fromisoformat(db.loans("active")[0]["due_at"]).timestamp() == 10020.2
    db.close()

# Existing SQLite loan tables gain the restoration marker without losing their rows.
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(database.SCHEMA.replace("    restored       INTEGER NOT NULL DEFAULT 0,\n", ""))
    conn.execute("INSERT INTO boots (id, seen_at, last_t_ms, last_seen, device_boot) "
                 "VALUES (1, '2026-01-01T00:00:00', 1000, 1000, 1)")
    conn.execute("INSERT INTO loans (boot_id, device_loan_id, borrower_ref, equipment, "
                 "checked_out_at, due_at, state) VALUES (1, 1, 1001, 'board', "
                 "'2026-01-01T00:00:00', '2026-01-01T02:00:00', 'active')")
    conn.commit(); conn.close()
    db = LoanDB(path)
    assert db.loans("active")[0]["restored"] == 0
    assert db.loans("active")[0]["due_at"] == "2026-01-01T02:00:00"
    db.close()

print("PASS: durable recovery plans, host crashes, idempotent confirmation, preserved deadlines, expired/all-borrowed loans and invalid-record guards")
