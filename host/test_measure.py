"""Portable tests for the Stage 8 collector. Fake readings are test fixtures only."""
import csv
import json
from pathlib import Path
import tempfile

import measure as m
import protocol as p


def diag(samples, misses=0, last=35000):
    return {"samples": samples, "misses": misses, "latency_last_us": last,
            "latency_max_us": max(last, 35000), "load_on": False, "reset_reason": "power-on",
            "stack_free": {n: 1024 for n in p.DIAG_TASKS[:4]},
            "cpu_percent": {n: 10 for n in p.DIAG_TASKS}}


def status():
    return {"boot_id": 123, "newest_event": 10, "first_event": 1, "lost_events": 0,
            "t_ms": 1000, "present": 15, "mode": 0, "session_id": 0, "last_session_id": 0,
            "fault": False, "data_loss_fault": False, "pending": 0, "reset_reason": "power-on",
            "sensors_ready": True, "reconciled": True, "loans": [], "loan_duration_s": 3}


def event(num, kind=3, t=0x10, due=0xfffffff0):
    return {"boot_id": 123, "number": num, "event": kind, "bay": 0, "loan_id": 1,
            "session_id": 1, "t_ms": t, "deadline_ms": due}


assert m.overdue_delay(event(11)) == 32
assert m.overdue_delay(event(11, t=40, due=50)) is None
assert m.percentile([1, 2, 3, 4, 5], .95) == 5
assert m.distribution([])["mean_ms"] is None
assert m.counter_delta(diag(2, 0), diag(4, 1)) == (2, 1)

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)
    r = m.Record(path / "gap", {"expected_transitions": 4})
    r.status(status())
    r.diag(diag(10), "baseline")
    r.diag(diag(11), "one")
    r.diag(diag(14, 1, 120000), "burst")
    r.event(event(12))
    r.event(event(11))
    r.event(event(11))  # replay duplicate
    assert r.cursor == 12
    summary = r.finish(True, None)
    assert summary["firmware_sample_count"] == 4
    assert summary["firmware_deadline_misses"] == 1
    assert summary["unobserved_samples"] == 3
    assert summary["latency_observed_only"]["n"] == 1
    assert summary["switch_sample_result"] == "FAIL"
    assert summary["events_received"] == 2 and summary["event_history_missing"] == 0
    assert summary["overdue_decision_only"]["n"] == 2
    assert len(list(csv.DictReader((path / "gap/latency.csv").open()))) == 1
    assert "<svg" in (path / "gap/latency.svg").read_text()

    r = m.Record(path / "empty", {"expected_transitions": None})
    r.status(status())
    r.diag(diag(50), "baseline")
    s = status()
    s["newest_event"] = 11
    r.status(s)
    summary = r.finish(True, None)
    assert summary["switch_sample_result"] == "INCONCLUSIVE"
    assert summary["event_history_missing"] == 1
    assert summary["sample_coverage_complete"] is False
    assert summary["latency_observed_only"]["max_ms"] is None
    assert "No isolated samples" in (path / "empty/latency.svg").read_text()

    r = m.Record(path / "reset", {"expected_transitions": None})
    r.status(status())
    s = status()
    s["boot_id"] = 999
    try:
        r.status(s)
        assert False, "must reject another boot"
    except m.TestError:
        pass
    r.finish(False, "reboot")

    class FakeLink:
        def __init__(self, _port, on_event, **_kwargs):
            self.status = status()
            self.up = True
            self.diag = None
            self.n = 0
            self.loan = 0
            self.on_event = on_event
            self.load = False

        def emit(self, kind):
            self.status["newest_event"] += 1
            self.on_event(event(self.status["newest_event"], kind=kind))

        def send(self, kind, payload):
            import struct
            if kind == p.GET_DIAG:
                self.diag = diag(self.n)
                self.diag["load_on"] = self.load
            elif kind in (p.START_CHECKOUT, p.START_RETURN):
                sid, borrower = struct.unpack("<II", payload)
                self.status.update(mode=1 if kind == p.START_CHECKOUT else 2,
                                   session_id=sid, last_session_id=sid)
                assert borrower == m.TEST_BORROWER
                self.emit(7)
            elif kind == p.FINISH_SESSION:
                self.status.update(mode=0, session_id=0)
                self.emit(8)
            elif kind == p.SET_LOAD:
                self.load = bool(payload[0])
            return p.ACK_OK

        def move(self, bay, present):
            self.n += 1
            if present:
                self.status["present"] |= 1 << bay
                self.status["loans"] = []
                self.emit(2)
            else:
                self.loan += 1
                self.status["present"] &= ~(1 << bay)
                self.status["loans"] = [{"borrower": m.TEST_BORROWER, "loan_id": self.loan,
                                          "overdue": False}]
                self.emit(1)

        def close(self):
            self.up = False

    args = m.parse_args(["fake", "--out", str(path / "cycle"), "--mode", "physical",
                         "--condition", "unit-fixture", "--cycles", "2", "--load",
                         "--confirm-test-station"])
    rec = m.Record(args.out, {"expected_transitions": 4})
    class PhysicalFixtureRunner(m.Runner):
        def wait(self, predicate, timeout, description):
            if description == "stable bay change":
                self.link.move(p.parse_bay(self.args.bay), self.link.status["mode"] == 2)
            return super().wait(predicate, timeout, description)

    runner = PhysicalFixtureRunner(args, rec, link_factory=FakeLink)
    done, error = runner.run()
    assert done and error is None and not runner.link.load
    summary = rec.finish(done, error)
    assert summary["firmware_sample_count"] == 4
    assert summary["latency_observed_only"]["n"] == 4
    assert summary["sample_coverage_complete"] and summary["command_failures"] == 0
    assert summary["switch_sample_result"] == "PASS_OBSERVED_SAMPLES"
    assert json.loads((path / "cycle/summary.json").read_text())["completed"]

print("PASS: Stage 8 collector, percentiles, missed-sample accounting, replay deduplication, boot guard and physical cycle fixture")
