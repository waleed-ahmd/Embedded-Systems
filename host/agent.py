#!/usr/bin/env python3
"""
LabDock RT host agent: command line client for the loan station over USB serial.
(The TA dashboard is app.py; both use protocol.py and serial_client.py.)

    pip install pyserial
    python3 host/agent.py /dev/ttyUSB0          (Windows: COM5, macOS: /dev/cu.usbserial-...)
    python3 host/agent.py socket://ESP32-IP:5555    ESP32 over Wi-Fi TCP

Type at the prompt:   status                 bays, loans and the open session
                      reconcile              operator confirms all four bays are full
                      checkout <borrower>    open a checkout session
                      return <borrower>      open a return session
                      finish                 close the open session
                      duration <seconds>     loan length for new loans
                      clearfault             operator has checked the holder
                      stats                  link statistics
                      runtime [file]         FreeRTOS CPU report (optionally save)
                      help, quit

The device keeps working without us.
"""
import argparse, struct, sys, time

from protocol import (ACK_OK, BAYS, CLEAR_FAULT, GET_DIAG, GET_RUNTIME_STATS, SET_LOAD, diag_text, GET_EVENTS, events_payload, EQUIPMENT, EVENTS, FINISH_SESSION, GET_STATUS,
                      MODES, RECONCILE, SET_LOAN_DURATION, START_CHECKOUT, START_RETURN,
                      ack_text as protocol_ack_text, finish_payload, loan_duration_payload,
                      session_payload)
from serial_client import Link


# ---- text for the user ----

def event_text(e: dict) -> str:
    words = ["EVENT", EVENTS.get(e["event"], str(e["event"]))]
    if e["bay"] < len(BAYS):              # 0xFF: the event has no bay
        words.append(BAYS[e["bay"]])
    if e["type"] in EQUIPMENT:
        words.append(EQUIPMENT[e["type"]])
    if e["late"]:
        words.append("late")
    for name, key in (("loan", "loan_id"), ("borrower", "borrower"), ("session", "session_id")):
        if e[key]:
            words.append(f"{name}={e[key]}")
    return " ".join(words)


def status_text(s: dict, link_up: bool) -> str:
    words = [f"device {s['t_ms'] / 1000:.1f} s", "link up" if link_up else "link DOWN",
             "sensors ready" if s["sensors_ready"] else "sensors NOT ready",
             "reconciled" if s["reconciled"] else "NOT reconciled",
             f"free boards {s['boards_free']} cables {s['cables_free']}",
             f"lost events {s['lost_events']}"]
    if s.get("recovery_pending"):
        words.append("waiting for dashboard database recovery")
    if s.get("data_loss_fault"):
        words.append("DATA LOSS FAULT (operator recovery required)")
    elif s["fault"]:
        words.append("FAULT")
    lines = [", ".join(words), (" " * 8 + "".join(f"{bay:^5}" for bay in BAYS)).rstrip()]
    for name, mask in (("present", s["present"]), ("attn", s["attention"]),
                       ("pending", s["pending"])):
        marks = ["x" if mask & (1 << i) else "." for i in range(len(BAYS))]
        lines.append((f"{name:<8}" + "".join(f"{m:^5}" for m in marks)).rstrip())
    if s["mode"]:
        lines.append(f"session {s['session_id']}: {MODES[s['mode']]} for borrower "
                     f"{s['borrower']}, {s['left_s']} s left")
    else:
        lines.append(f"no session (last id {s['last_session_id']})")
    lines.append(f"new loans last {s['loan_duration_s']} s")
    for loan in s["loans"]:
        due = "OVERDUE" if loan["overdue"] else f"{loan['left_s']} s left"
        lines.append(f"loan {loan['loan_id']}: borrower {loan['borrower']}, "
                     f"{EQUIPMENT.get(loan['type'], '?')}, {due}")
    if not s["loans"]:
        lines.append("no active loans")
    return "\n".join(lines)


def show(text):
    """Print a line from the reader thread without burying the prompt."""
    print(f"\r{text}\n> ", end="", flush=True)


# ---- commands ----

def wait_for(test, timeout_s):
    """Poll until test() is true. STATUS arrives by itself, so we only watch it."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if test():
            return True
        time.sleep(0.05)
    return False


def ack_text(status):
    return "no ACK" if status is None else f"ACK {protocol_ack_text(status)}"


def command(link, mtype, payload=b""):
    """Send, print the ACK, and say whether it was OK."""
    status = link.send(mtype, payload)
    print(ack_text(status))
    return status == ACK_OK


def start_session(link, mtype, borrower):
    session_id = link.status["last_session_id"] + 1    # the device rejects old ids
    print(f"opening session {session_id}")
    return command(link, mtype, session_payload(session_id, borrower))


def finish(link):
    session_id = link.status["session_id"]
    if not session_id:
        print("no open session")
        return False
    return command(link, FINISH_SESSION, finish_payload(session_id))


HELP = ("commands: status, reconcile, checkout <borrower>, return <borrower>, finish,\n"
        "          duration <seconds>, clearfault, stats,\n"
        "          diag, runtime [file], load on|off,\n"
        "          events [after], help, quit")


def handle(link, words):
    cmd = words[0]
    if cmd == "status":
        asked = time.time()
        if command(link, GET_STATUS) and wait_for(lambda: link.status_time > asked, 1.5):
            print(status_text(link.status, link.up))
        elif link.status:
            print("showing an older STATUS:\n" + status_text(link.status, link.up))
    elif cmd == "reconcile":
        command(link, RECONCILE)
    elif cmd == "clearfault":
        command(link, CLEAR_FAULT)
    elif cmd == "duration" and len(words) == 2:
        command(link, SET_LOAN_DURATION, loan_duration_payload(int(words[1])))
    elif cmd == "stats":
        print(" ".join(f"{k}={v}" for k, v in link.stats.items()))
    elif cmd == "diag":
        if command(link, GET_DIAG):
            print(diag_text(link.diag))
    elif cmd == "runtime" and len(words) <= 2:
        if command(link, GET_RUNTIME_STATS):
            report = link.runtime_report.text()
            if report is None:
                print("Incomplete runtime statistics; try again.")
            else:
                print("FreeRTOS runtime statistics (cumulative since boot):")
                print("Task name       Runtime count   CPU %")
                print(report, end="" if report.endswith("\n") else "\n")
                if len(words) == 2:
                    try:
                        with open(words[1], "x", encoding="ascii", newline="") as output:
                            output.write(report)
                        print(f"Saved {words[1]}")
                    except (OSError, UnicodeError) as err:
                        print(f"Cannot save runtime statistics: {err}")
    elif cmd == "load" and len(words) == 2 and words[1] in ("on", "off"):
        command(link, SET_LOAD, bytes([words[1] == "on"]))
    elif cmd == "events" and len(words) <= 2:
        # the station replays up to 16; they print as they arrive
        command(link, GET_EVENTS, events_payload(int(words[1]) if len(words) == 2 else 0))
    elif cmd == "help":
        print(HELP)
    elif link.status is None:
        print("no STATUS from the device yet")    # session ids come from STATUS
    elif cmd in ("checkout", "return") and len(words) == 2:
        start_session(link, START_CHECKOUT if cmd == "checkout" else START_RETURN,
                      int(words[1]))
    elif cmd == "finish":
        finish(link)
    else:
        print(HELP)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", help="serial port, or a pyserial URL like socket://localhost:5555")
    args = ap.parse_args()
    try:
        link = Link(args.port, on_event=lambda e: show(event_text(e)),
                    on_link=lambda state, detail: show(f"link {state}" + (f": {detail}" if detail else "")),
                    on_log=lambda text: show(f"link: {text}"))
    except OSError as err:                # SerialException is an OSError
        sys.exit(f"cannot open {args.port}: {err}")
    while True:
        try:
            words = input("> ").split()
        except (EOFError, KeyboardInterrupt):
            break
        if not words:
            continue
        if words[0] == "quit":
            break
        try:
            handle(link, words)
        except (ValueError, struct.error) as err:
            print(f"bad argument: {err}")


if __name__ == "__main__":
    main()
