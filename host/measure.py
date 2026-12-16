#!/usr/bin/env python3
"""Stage 8: collect genuine LabDock RT diagnostics over its existing v3 link.

No synthetic measurement rows. A simulated bay on an actual ESP32 exercises
firmware timing, not a physical switch/ISR. Close the dashboard before running.
"""
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import queue
import statistics
import sys
import threading
import time

import protocol as p
from serial_client import Link

DEADLINE_US = 100_000
U32_MASK = 0xFFFFFFFF
TEST_BORROWER = 901  # fictional borrower, only on an isolated test station


class TestError(RuntimeError):
    pass


def percentile(values, q):
    """Nearest-rank percentile: no interpolation or invented observations."""
    return sorted(values)[max(0, math.ceil(len(values) * q) - 1)] if values else None


def distribution(values):
    if not values:
        return {"n": 0, "min_ms": None, "mean_ms": None, "max_ms": None,
                "p95_ms": None, "p99_ms": None, "observed_misses": 0}
    return {"n": len(values), "min_ms": min(values), "mean_ms": statistics.mean(values),
            "max_ms": max(values), "p95_ms": percentile(values, .95),
            "p99_ms": percentile(values, .99), "observed_misses": sum(x > 100 for x in values)}


def overdue_delay(event):
    """Firmware decision lateness, not host arrival or measured LED latency."""
    if event["event"] != 3:
        return None
    delay = (event["t_ms"] - event["deadline_ms"]) & U32_MASK
    # A timestamp before its deadline is inconsistent, not a 49-day latency.
    return delay if delay < 0x80000000 else None


def counter_delta(previous, current):
    samples = current["samples"] - previous["samples"]
    misses = current["misses"] - previous["misses"]
    if samples < 0 or misses < 0 or misses > samples:
        raise TestError("diagnostic counters changed inconsistently; cannot combine intervals")
    return samples, misses


class Record:
    """Keep raw observations and identifiable coverage gaps separate."""
    def __init__(self, path, metadata):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=False)
        self.metadata = metadata
        self.start = time.monotonic()
        self.lock = threading.Lock()
        self.files = {}
        self.writers = {}
        self.latencies = []
        self.overdue = []
        self.previous = None
        self.sample_total = self.miss_total = self.unobserved = 0
        self.boot = self.start_event = self.cursor = None
        self.start_lost = self.end_lost = None
        self.data_loss_fault_seen = False
        self.last_event = 0
        self.event_ids = set()
        self.invalid_overdue = 0
        self.diag_count = 0
        self.max_since_boot_us = None
        self.stack_min = {}
        self.cpu_observations = {name: [] for name in p.DIAG_TASKS}
        self.callback_drops = 0
        self.commands = self.command_failures = self.traffic_commands = 0
        self.link_outages = 0
        self.link_was_up = False
        self.rows("diagnostics", ["elapsed_s", "boot_id", "label", "samples", "misses",
                                  "latency_last_us", "latency_max_since_boot_us", "delta_samples",
                                  "delta_misses", "load_on", "cpu_interval_valid"] +
                  [f"cpu_{name}_percent" for name in p.DIAG_TASKS] +
                  [f"stack_{name}_free_bytes" for name in p.DIAG_TASKS[:4]])
        self.rows("latency", ["elapsed_s", "boot_id", "label", "sample_number", "latency_us",
                              "latency_ms", "miss"])
        self.rows("events", ["elapsed_s", "boot_id", "number", "event", "bay", "loan_id",
                             "session_id", "device_t_ms", "deadline_ms", "overdue_decision_ms"])
        self.rows("commands", ["elapsed_s", "label", "type", "ack", "host_round_trip_ms"])
        self.rows("link", ["elapsed_s", "state", "detail"])
        self.rows("status", ["elapsed_s", "boot_id", "device_t_ms", "present_mask", "mode",
                             "fault", "data_loss_fault", "lost_events", "newest_event",
                             "first_event", "reset_reason"])
        (self.path / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")

    def elapsed(self):
        return round(time.monotonic() - self.start, 6)

    def rows(self, name, headers):
        file = (self.path / (name + ".csv")).open("w", newline="")
        self.files[name] = file
        self.writers[name] = csv.writer(file)
        self.writers[name].writerow(headers)
        file.flush()

    def row(self, name, values):
        with self.lock:
            self.writers[name].writerow(values)
            self.files[name].flush()

    def status(self, s):
        if self.boot is None:
            self.boot = s["boot_id"]
            self.start_event = self.cursor = s["newest_event"]
            self.start_lost = s["lost_events"]
        if self.boot != s["boot_id"]:
            raise TestError("station rebooted: stop this run; start a new one for the new boot ID")
        self.last_event = max(self.last_event, s["newest_event"])
        self.end_lost = s["lost_events"]
        self.data_loss_fault_seen |= s["data_loss_fault"]
        self.row("status", [self.elapsed(), self.boot, s["t_ms"], s["present"], s["mode"],
                            s["fault"], s["data_loss_fault"], s["lost_events"],
                            s["newest_event"], s["first_event"], s["reset_reason"]])

    def event(self, e):
        if self.boot != e["boot_id"] or e["number"] <= self.start_event:
            return  # pre-run history or a different boot is not part of this run
        if e["number"] in self.event_ids:
            return  # replay is intentionally idempotent
        self.event_ids.add(e["number"])
        self.last_event = max(self.last_event, e["number"])
        while self.cursor + 1 in self.event_ids:
            self.cursor += 1
        delay = overdue_delay(e)
        if e["event"] == 3:
            if delay is None:
                self.invalid_overdue += 1
            else:
                self.overdue.append(delay)
        self.row("events", [self.elapsed(), e["boot_id"], e["number"],
                            p.EVENTS.get(e["event"], e["event"]), p.bay_name(e["bay"]),
                            e["loan_id"], e["session_id"], e["t_ms"], e["deadline_ms"], delay])

    def diag(self, d, label):
        n = missed = None
        if self.previous is not None:
            n, missed = counter_delta(self.previous, d)
            self.sample_total += n
            self.miss_total += missed
            if n == 1:
                latency = d["latency_last_us"]
                if missed != int(latency > DEADLINE_US):
                    raise TestError("last sample conflicts with the deadline counter")
                self.latencies.append(latency / 1000)
                self.row("latency", [self.elapsed(), self.boot, label, d["samples"], latency,
                                     latency / 1000, latency > DEADLINE_US])
            elif n > 1:
                # The wire format reports only the last sample. Do not copy it n times,
                # or attribute a burst to a particular physical bay.
                self.unobserved += n
        self.diag_count += 1
        self.max_since_boot_us = d["latency_max_us"]
        for name, value in d["stack_free"].items():
            self.stack_min[name] = min(self.stack_min.get(name, value), value)
        if self.previous is not None:
            for name, value in d["cpu_percent"].items():
                self.cpu_observations[name].append(value)
        self.row("diagnostics", [self.elapsed(), self.boot, label, d["samples"], d["misses"],
                                 d["latency_last_us"], d["latency_max_us"], n, missed,
                                 d["load_on"], self.previous is not None] +
                 [d["cpu_percent"][name] for name in p.DIAG_TASKS] +
                 [d["stack_free"][name] for name in p.DIAG_TASKS[:4]])
        self.previous = d
        return n

    def command(self, label, kind, ack, elapsed):
        with self.lock:
            self.commands += 1
            self.command_failures += ack != p.ACK_OK
            self.traffic_commands += label == "traffic"
        self.row("commands", [self.elapsed(), label, f"0x{kind:02x}", p.ack_text(ack),
                              round(elapsed * 1000, 3)])

    def finish(self, completed, error):
        expected = self.metadata["expected_transitions"]
        missing = None if self.start_event is None else self.last_event - self.start_event - len(self.event_ids)
        lost = None if self.start_lost is None else self.end_lost - self.start_lost
        # Counters count accepted diagnostic samples, not all physical edges.
        # An incomplete sample history is never advertised as a passing test.
        quality_ok = (completed and not self.callback_drops and missing == 0 and lost == 0 and
                      not self.data_loss_fault_seen and self.end_lost != 65535 and
                      self.unobserved == 0 and (expected is None or self.sample_total == expected))
        result = {
            "completed": completed, "error": error, "boot_id": self.boot,
            "elapsed_s": self.elapsed(), "diagnostic_snapshots": self.diag_count,
            "expected_transitions": expected, "firmware_sample_count": self.sample_total,
            "firmware_deadline_misses": self.miss_total, "unobserved_samples": self.unobserved,
            "latency_observed_only": distribution(self.latencies),
            "max_since_boot_us": self.max_since_boot_us,
            "overdue_decision_only": distribution(self.overdue),
            "invalid_overdue_events": self.invalid_overdue,
            "events_received": len(self.event_ids), "event_history_missing": missing,
            "station_lost_events_delta": lost, "data_loss_fault_seen": self.data_loss_fault_seen,
            "station_loss_counter_saturated": self.end_lost == 65535,
            "host_callback_drops": self.callback_drops,
            "link_outages": self.link_outages, "commands": self.commands,
            "command_failures": self.command_failures, "traffic_commands": self.traffic_commands,
            "stack_min_free_bytes": self.stack_min,
            "cpu_percent_interval_mean_unweighted": {
                name: statistics.mean(values) if values else None
                for name, values in self.cpu_observations.items()},
            "sample_coverage_complete": quality_ok,
            "switch_sample_result": (
                "FAIL" if self.miss_total else "PASS_OBSERVED_SAMPLES"
                if quality_ok and self.sample_total else "INCONCLUSIVE"),
            "overdue_decision_result": (
                "FAIL" if any(v > 100 for v in self.overdue) else "PASS_OBSERVED_DECISIONS"
                if completed and self.overdue and missing == 0 and lost == 0 and not self.invalid_overdue
                and not self.data_loss_fault_seen and self.end_lost != 65535 and not self.callback_drops
                else "INCONCLUSIVE"),
        }
        for f in self.files.values():
            f.close()
        (self.path / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        write_chart(self.path / "latency.svg", self.latencies)
        return result


def write_chart(path, values):
    """A small self-contained SVG; no plotting libraries or generated sample data."""
    width, height = 800, 360
    left, top, right, bottom = 65, 50, 770, 310
    ymax = max(120, max(values, default=0) * 1.1)

    def y(v):
        return bottom - (bottom - top) * v / ymax

    points = " ".join(f"{left + (right-left)*i/max(1,len(values)-1):.2f},{y(v):.2f}"
                      for i, v in enumerate(values))
    chart = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="sans-serif" fill="#172033">',
             '<text x="400" y="24" font-size="18" text-anchor="middle">Observed switch-to-output samples</text>',
             f'<path d="M {left} {top} V {bottom} H {right}" stroke="#333" fill="none"/>',
             f'<path d="M {left} {y(100)} H {right}" stroke="#b91c1c" stroke-dasharray="6 4"/>',
             f'<text x="{right}" y="{y(100)-5}" font-size="12" text-anchor="end" fill="#b91c1c">100 ms target</text>',
             f'<text x="{left-8}" y="{top+4}" font-size="12" text-anchor="end">{ymax:.0f}</text>',
             f'<text x="{left-8}" y="{bottom+4}" font-size="12" text-anchor="end">0</text>',
             '<text x="20" y="185" transform="rotate(-90 20 185)" text-anchor="middle" font-size="12">Latency (ms)</text>',
             f'<text x="400" y="342" text-anchor="middle" font-size="12">Observation order (n={len(values)})</text>']
    if values:
        chart.append(f'<polyline points="{points}" fill="none" stroke="#1463a3" stroke-width="1.5"/>')
        for i, v in enumerate(values):
            chart.append(f'<circle cx="{left+(right-left)*i/max(1,len(values)-1):.2f}" cy="{y(v):.2f}" r="2" fill="#1463a3"/>')
    else:
        chart.append('<text x="415" y="185" text-anchor="middle" font-size="16">No isolated samples collected</text>')
    chart.append("</g></svg>")
    path.write_text("\n".join(chart) + "\n")


class Runner:
    def __init__(self, args, record, link_factory=Link):
        self.args = args
        self.record = record
        self.inbox = queue.Queue(maxsize=512)
        self.stop_traffic = threading.Event()
        self.traffic = None
        self.traffic_error = None
        self.changed_load = False
        self.link = link_factory(args.port, on_event=lambda e: self.enqueue("event", e),
                                 on_link=lambda state, detail: self.enqueue("link", (state, detail)),
                                 on_log=lambda line: self.enqueue("log", line), wait_for_port=True)

    def enqueue(self, kind, value):
        try:
            self.inbox.put_nowait((kind, value))
        except queue.Full:
            self.record.callback_drops += 1

    def drain(self):
        while True:
            try:
                kind, value = self.inbox.get_nowait()
            except queue.Empty:
                return
            if kind == "event" and self.record.boot is not None:
                self.record.event(value)
            elif kind == "link":
                state, detail = value
                if state == "up":
                    self.record.link_was_up = True
                elif state in ("down", "reopening") and self.record.link_was_up:
                    self.record.link_outages += 1
                    self.record.link_was_up = False
                self.record.row("link", [self.record.elapsed(), state, detail])
            elif kind == "log":
                self.record.row("link", [self.record.elapsed(), "log", value])

    def status(self):
        status = self.link.status
        if not self.link.up or status is None:
            return None
        if self.record.boot is not None and status["boot_id"] != self.record.boot:
            raise TestError("station rebooted; start a new run")
        return status

    def wait(self, predicate, timeout, description):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.drain()
            s = self.status()
            if s and predicate(s):
                return s
            time.sleep(.025)
        raise TestError(f"timed out waiting for {description}")

    def command(self, kind, payload=b"", label="control", required=True):
        if not self.link.up:
            if required:
                raise TestError("link down; command not sent")
            return None
        start = time.monotonic()
        ack = self.link.send(kind, payload)
        self.record.command(label, kind, ack, time.monotonic() - start)
        if required and ack != p.ACK_OK:
            raise TestError(f"{label}: {p.ack_text(ack)}; inspect station state before retrying")
        return ack

    def snapshot(self, label, required=True):
        s = self.status()
        if not s:
            if required:
                raise TestError("no fresh STATUS for diagnostic snapshot")
            self.drain()
            return None
        self.record.status(s)
        self.link.diag = None
        if self.command(p.GET_DIAG, label="diagnostics", required=required) != p.ACK_OK:
            self.drain()
            return None
        d = self.link.diag
        # GET_DIAG reply precedes the matched application ACK on the same link.
        if self.status() is None or d is None:
            if required:
                raise TestError("diagnostic reply missing or connection changed")
            return None
        self.drain()
        return self.record.diag(d, label)

    def replay(self):
        """Recover gaps on the same boot, bounded by the 128-entry firmware ring."""
        self.drain()
        s = self.status()
        if not s:
            return
        self.record.status(s)
        for _ in range(8):
            # Skip a permanently overwritten gap for replay purposes only.
            # Missing events are still counted from the original run cursor.
            after = max(self.record.cursor, s["first_event"] - 1)
            while after + 1 in self.record.event_ids:
                after += 1
            if after >= s["newest_event"]:
                break
            before = len(self.record.event_ids)
            if self.command(p.GET_EVENTS, p.events_payload(after), "replay", False) != p.ACK_OK:
                break
            self.drain()
            if len(self.record.event_ids) == before:
                break

    def traffic_loop(self):
        try:
            while not self.stop_traffic.is_set():
                if self.link.up:
                    self.command(p.GET_STATUS, label="traffic", required=False)
                self.stop_traffic.wait(1 / self.args.traffic_hz)
        except (OSError, TestError) as exc:
            self.traffic_error = str(exc)

    def begin(self):
        self.wait(lambda s: s["sensors_ready"], 12, "initial station STATUS")
        if self.args.mode != "observe":
            s = self.status()
            if (s["present"] != (1 << len(p.BAYS)) - 1 or s["loans"] or s["mode"] or
                    s["fault"] or s["data_loss_fault"] or s["pending"]):
                raise TestError("test station must start full, idle, loan-free and without faults")
            if not s["reconciled"]:
                self.command(p.RECONCILE, label="test-station reconcile")
                self.wait(lambda s: s["reconciled"], 3, "reconciliation")
            if self.args.overdue and s["loan_duration_s"] > 15:
                raise TestError("overdue mode requires an existing test loan duration of 1–15 seconds")
        self.snapshot("baseline")
        print(f"Baseline ready (boot {self.record.boot}); waiting for test actions.", flush=True)
        initial = self.record.previous
        if initial["load_on"]:
            raise TestError("load task is already on; switch it off before starting a new run")
        if self.args.load:
            self.changed_load = True  # even if ACK was lost, attempt to restore afterward
            self.command(p.SET_LOAD, b"\x01", "load on")
            time.sleep(.2)
            self.snapshot("load started")
            if not self.record.previous["load_on"]:
                raise TestError("load task did not turn on")
        if self.args.traffic_hz:
            self.traffic = threading.Thread(target=self.traffic_loop, daemon=True)
            self.traffic.start()

    def session(self, mtype):
        s = self.status()
        if s is None:
            raise TestError("station disconnected")
        session_id = s["last_session_id"] + 1
        self.command(mtype, p.session_payload(session_id, TEST_BORROWER), "start session")
        self.wait(lambda s: s["session_id"] == session_id, 3, "new session")
        return session_id

    def transition(self, cycle, present):
        bay = p.parse_bay(self.args.bay)
        name = f"cycle_{cycle}_{self.args.bay}_{'in' if present else 'out'}"
        self.snapshot(name + "_before")
        start = self.record.previous["samples"]
        if self.args.mode == "simulated":
            self.command(p.SIM_BAY, p.sim_bay_payload(bay, present), name)
        else:
            print(f"{name}: {'Insert equipment' if present else 'Remove equipment'} NOW; touch only this bay.",
                  flush=True)
        s = self.wait(lambda s: bool(s["present"] & (1 << bay)) == present,
                      30, "stable bay change")
        if s["fault"] or s["data_loss_fault"] or s["pending"]:
            raise TestError("unexpected station fault during cycle")
        if present:
            self.wait(lambda s: not s["loans"], 3, "loan returned")
        else:
            self.wait(lambda s: len(s["loans"]) == 1 and
                      s["loans"][0]["borrower"] == TEST_BORROWER, 3, "test loan opened")
        end = time.monotonic() + 2
        while time.monotonic() < end:
            self.snapshot(name)
            if self.record.previous["samples"] > start:
                break
            time.sleep(.025)
        else:
            raise TestError("bay transitioned but no completed timing sample was recorded")
        print(f"{name}: {self.record.previous['samples'] - start} timing sample(s)", flush=True)

    def cycle(self):
        for i in range(1, self.args.cycles + 1):
            session = self.session(p.START_CHECKOUT)
            self.transition(i, False)
            self.command(p.FINISH_SESSION, p.finish_payload(session), "finish checkout")
            self.wait(lambda s: not s["mode"], 3, "closed checkout session")
            if self.args.overdue:
                self.wait(lambda s: len(s["loans"]) == 1 and s["loans"][0]["overdue"],
                          20, "overdue test loan")
            session = self.session(p.START_RETURN)
            self.transition(i, True)
            self.command(p.FINISH_SESSION, p.finish_payload(session), "finish return")
            self.wait(lambda s: not s["mode"] and not s["loans"], 3, "closed return session")
            self.replay()

    def observe(self):
        end = time.monotonic() + self.args.seconds
        while time.monotonic() < end:
            self.snapshot("observe", required=False)
            self.replay()
            self.stop_traffic.wait(self.args.interval)
        # Allow a last reconnect to be observed; don't invent a closing snapshot.
        self.wait(lambda s: True, 12, "final link recovery")

    def cleanup(self):
        self.stop_traffic.set()
        if self.traffic:
            self.traffic.join(timeout=5)
            if self.traffic.is_alive():
                raise TestError("traffic worker did not stop; close link and inspect station")
        if self.changed_load:
            if self.status() is None or self.command(p.SET_LOAD, b"\x00", "restore load", False) != p.ACK_OK:
                raise TestError("could not restore load OFF; use agent.py load off before next test")
            self.changed_load = False
        if self.traffic_error:
            raise TestError(f"traffic worker failed: {self.traffic_error}")

    def run(self):
        error = None
        completed = False
        try:
            self.begin()
            if self.args.mode == "observe":
                self.observe()
            else:
                self.cycle()
            self.snapshot("final")
            self.replay()
            completed = True
        except (TestError, OSError, KeyboardInterrupt) as exc:
            error = str(exc) or "interrupted by operator"
        finally:
            try:
                self.cleanup()
                self.drain()
            except (TestError, OSError, KeyboardInterrupt) as exc:
                completed = False
                error = "; ".join(filter(None, [error, str(exc)]))
            self.link.close()
        return completed, error


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("port", help="USB serial port or socket://ESP32-IP:5555")
    ap.add_argument("--out", required=True, help="new directory for CSVs, JSON and SVG")
    ap.add_argument("--mode", choices=["physical", "simulated", "observe"], required=True)
    ap.add_argument("--condition", required=True, help="operator label, e.g. normal or wifi-loss")
    ap.add_argument("--bay", choices=p.BAYS, default="B01")
    ap.add_argument("--cycles", type=int, default=5, help="each cycle is a checkout and return")
    ap.add_argument("--seconds", type=float, default=60, help="observe mode duration")
    ap.add_argument("--interval", type=float, default=.25, help="observe polling interval in seconds")
    ap.add_argument("--load", action="store_true", help="enable and restore existing CPU stress task")
    ap.add_argument("--traffic-hz", type=float, default=0, help="additional GET_STATUS calls/sec (0–10)")
    ap.add_argument("--overdue", action="store_true", help="cycle mode: wait for each test loan to expire")
    ap.add_argument("--confirm-test-station", action="store_true",
                    help="confirm isolated station, fictional borrower, dashboard closed; enables test mutations")
    args = ap.parse_args(argv)
    if not (1 <= args.cycles <= 500 and 1 <= args.seconds <= 3600 and
            .1 <= args.interval <= 10 and 0 <= args.traffic_hz <= 10):
        ap.error("cycles 1–500; seconds 1–3600; interval .1–10; traffic 0–10 Hz")
    if (args.mode != "observe" or args.load) and not args.confirm_test_station:
        ap.error("--confirm-test-station is required for checkout/return or CPU stress")
    if args.mode == "observe" and args.overdue:
        ap.error("--overdue applies only to checkout/return cycles")
    return args


def main():
    args = parse_args()
    metadata = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "protocol_version": p.VERSION, "mode": args.mode, "condition": args.condition,
        "transport": "tcp" if args.port.startswith("socket://") else "usb",
        "target_ms": 100, "bay": args.bay if args.mode != "observe" else None,
        "expected_transitions": 2 * args.cycles if args.mode != "observe" else None,
        "load_requested": args.load, "traffic_hz_requested": args.traffic_hz,
        "overdue_requested": args.overdue, "observe_seconds": args.seconds if args.mode == "observe" else None,
        "note": "operator-declared input mode; no hardware identity or physical LED verification on the wire",
    }
    try:
        record = Record(args.out, metadata)
    except OSError as exc:
        sys.exit(f"cannot create new output directory: {exc}")
    try:
        runner = Runner(args, record)
        completed, error = runner.run()
    except (OSError, ImportError, KeyboardInterrupt) as exc:
        completed, error = False, str(exc) or "interrupted"
    result = record.finish(completed, error)
    print(json.dumps(result, indent=2))
    print(f"Evidence directory: {record.path}")
    if error:
        print("Run incomplete; inspect station and restore any open test loan/session with the agent.",
              file=sys.stderr)
    if not completed or result["switch_sample_result"] == "FAIL" or result["overdue_decision_result"] == "FAIL":
        return 1
    if args.mode != "observe" and result["switch_sample_result"] != "PASS_OBSERVED_SAMPLES":
        return 1
    if args.overdue and (result["overdue_decision_result"] != "PASS_OBSERVED_DECISIONS" or
                         result["overdue_decision_only"]["n"] != args.cycles):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
