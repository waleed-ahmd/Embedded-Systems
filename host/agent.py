#!/usr/bin/env python3
"""
LabDock RT host agent: talks to the loan station over USB serial.

    pip install pyserial
    python3 host/agent.py /dev/ttyUSB0          (Windows: COM5, macOS: /dev/cu.usbserial-...)
    python3 host/agent.py socket://localhost:5555    QEMU or a test device over TCP
    python3 host/agent.py /dev/ttyUSB0 --corrupt 0.05    flip bits in 5% of the frames we send

Type at the prompt:   status                 bays, loans and the open session
                      reconcile              operator confirms all six bays are full
                      checkout <borrower>    open a checkout session
                      return <borrower>      open a return session
                      finish                 close the open session
                      sim <bay> in|out       simulated builds only, e.g. sim B01 out
                      demo                   two borrowers take and return two items each
                      stats                  link statistics
                      help, quit

Same rules as firmware/main/proto.c: COBS framing with a 0x00 terminator,
CRC-16/CCITT-FALSE, little-endian fields. The device keeps working without us.
"""
import argparse, queue, random, struct, sys, threading, time

VERSION = 1
STATUS, EVENT, ACK = 0x01, 0x02, 0x03
GET_STATUS, RECONCILE, START_CHECKOUT = 0x04, 0x05, 0x06
START_RETURN, FINISH_SESSION, SIM_BAY = 0x07, 0x08, 0x09
SET_LOAN_DURATION, CLEAR_FAULT = 0x0A, 0x0B

ACK_OK, ACK_BUSY = 0, 4
ACK_TEXT = {0: "OK", 1: "bad version", 2: "bad type", 3: "bad value", 4: "busy",
            5: "not ready", 6: "not available", 7: "mismatch"}

BAYS = ["B01", "B02", "B03", "C01", "C02", "C03"]
EQUIPMENT = {0: "board", 1: "cable"}
MODES = ["idle", "checkout", "return"]
EVENTS = {1: "checkout", 2: "return", 3: "overdue", 4: "unexpected_removal",
          5: "unexpected_return", 6: "reconciled", 7: "session_started",
          8: "session_finished", 9: "session_expired", 10: "return_pending",
          11: "fault_cleared"}

RETRIES = 3
ACK_TIMEOUT_S = 0.5
LINK_TIMEOUT_S = 3.0    # the device sends STATUS every second, so 3 s of silence means trouble
REOPEN_DELAY_S = 1.0


# ---- codec (mirrors proto.c) ----

def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    out, block = bytearray(), bytearray()
    for b in data:
        if b == 0:
            out += bytes([len(block) + 1]) + block
            block.clear()
        else:
            block.append(b)
            if len(block) == 254:
                out += b"\xff" + block
                block.clear()
    out += bytes([len(block) + 1]) + block
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        code = data[i]
        i += 1
        if code == 0 or i + code - 1 > len(data):
            raise ValueError("bad_cobs")
        out += data[i:i + code - 1]
        i += code - 1
        if code != 0xFF and i < len(data):
            out.append(0)
    return bytes(out)


def frame_encode(mtype: int, seq: int, payload: bytes) -> bytes:
    msg = struct.pack("<BBH", VERSION, mtype, seq) + payload
    return cobs_encode(msg + struct.pack("<H", crc16_ccitt(msg))) + b"\x00"


def frame_decode(body: bytes):
    """body: the bytes between two 0x00 delimiters. Returns (version, type, seq, payload)."""
    raw = cobs_decode(body)
    if len(raw) < 6:
        raise ValueError("bad_cobs")    # proto.c counts a short frame as bad COBS too
    msg, (crc,) = raw[:-2], struct.unpack("<H", raw[-2:])
    if crc16_ccitt(msg) != crc:
        raise ValueError("bad_crc")
    version, mtype, seq = struct.unpack("<BBH", msg[:4])
    return version, mtype, seq, msg[4:]


def parse_status(payload: bytes) -> dict:
    """STATUS payload: 32 fixed bytes, then 14 bytes per active loan."""
    if len(payload) < 32:
        raise ValueError("short STATUS")
    (t_ms, present, attention, pending, flags, boards_free, cables_free, mode,
     session_id, borrower, left_s, last_session_id, lost_events, loan_duration_s,
     n) = struct.unpack("<IBBBBBBBIIHIHIB", payload[:32])
    if len(payload) != 32 + 14 * n:
        raise ValueError("STATUS length does not match loan count")
    loans = []
    for i in range(n):
        loan_id, loan_borrower, kind, overdue, loan_left_s = struct.unpack_from(
            "<IIBBI", payload, 32 + 14 * i)
        loans.append({"loan_id": loan_id, "borrower": loan_borrower, "type": kind,
                      "overdue": overdue, "left_s": loan_left_s})
    return {"t_ms": t_ms, "present": present, "attention": attention, "pending": pending,
            "sensors_ready": bool(flags & 1), "reconciled": bool(flags & 2),
            "fault": bool(flags & 4), "boards_free": boards_free, "cables_free": cables_free,
            "mode": mode, "session_id": session_id, "borrower": borrower, "left_s": left_s,
            "last_session_id": last_session_id, "lost_events": lost_events,
            "loan_duration_s": loan_duration_s, "loans": loans}


def parse_event(payload: bytes) -> dict:
    if len(payload) != 20:
        raise ValueError("EVENT must be 20 bytes")
    event, bay, kind, late, loan_id, borrower, session_id, t_ms = struct.unpack(
        "<BBBBIIII", payload)
    return {"event": event, "bay": bay, "type": kind, "late": late, "loan_id": loan_id,
            "borrower": borrower, "session_id": session_id, "t_ms": t_ms}


# ---- text for the user ----

def parse_bay(text: str) -> int:
    """B01, b1, C02, c2 ... -> bay index 0..5 (boards first, like item_id_t)."""
    kind, number = text[:1].upper(), int(text[1:])
    if kind not in ("B", "C") or not 1 <= number <= 3:
        raise ValueError(f"unknown bay {text}")
    return (0 if kind == "B" else 3) + number - 1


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
    if s["fault"]:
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


# ---- link ----

class Link:
    def __init__(self, port, corrupt=0.0):
        import serial                     # imported here so the codec is testable without it
        self.serial = serial
        self.port = port
        self.ser = serial.serial_for_url(port, 115200, timeout=0.1)
        self.corrupt = corrupt
        self.seq = random.randint(1, 0xFFFF)  # a restarted host won't reuse the device's last seq
        self.acks = queue.Queue()
        self.status = None                # latest parsed STATUS
        self.status_time = 0.0            # host time it arrived
        self.last_rx = 0.0
        self.up = False
        self.last_seq = None
        self.stats = {"good": 0, "bad_crc": 0, "bad_cobs": 0, "acks": 0, "retries": 0,
                      "timeouts": 0, "gaps": 0, "reconnects": 0}
        threading.Thread(target=self.reader, daemon=True).start()

    def reopen(self, err):
        """The port dropped (cable pulled, board reset): wait for it to come back."""
        show(f"link: {err}, reopening every {REOPEN_DELAY_S:.0f} s")
        self.ser.close()
        self.up = False
        self.last_seq = None
        while True:
            time.sleep(REOPEN_DELAY_S)
            try:
                self.ser = self.serial.serial_for_url(self.port, 115200, timeout=0.1)
            except self.serial.SerialException:
                continue
            self.stats["reconnects"] += 1
            show("link: port open again")
            return

    def reader(self):
        buf = bytearray()
        while True:
            try:
                data = self.ser.read(256)
            except self.serial.SerialException as err:
                self.reopen(err)
                buf.clear()               # half a frame from before the drop is useless
                continue
            if self.up and time.time() - self.last_rx > LINK_TIMEOUT_S:
                self.up = False
                show(f"link down: nothing heard for {LINK_TIMEOUT_S:.0f} s")
            for b in data:
                if b != 0:
                    buf.append(b)
                    continue
                body, buf = bytes(buf), bytearray()
                if body:
                    self.on_frame(body)

    def on_frame(self, body):
        try:
            version, mtype, seq, payload = frame_decode(body)
        except ValueError as err:
            self.stats[str(err)] += 1     # the device's boot log lands here too
            return
        self.stats["good"] += 1
        self.last_rx = time.time()
        if not self.up:
            self.up = True
            show("link up")
        if self.last_seq is not None and seq != (self.last_seq + 1) & 0xFFFF:
            self.stats["gaps"] += 1       # lost frames, or the device restarted
        self.last_seq = seq
        try:
            if mtype == ACK:
                acked, status = struct.unpack("<HB", payload)
                self.stats["acks"] += 1
                self.acks.put((acked, status))
            elif mtype == STATUS:
                self.status = parse_status(payload)
                self.status_time = time.time()
            elif mtype == EVENT:
                show(event_text(parse_event(payload)))
        except (ValueError, struct.error):
            show(f"link: malformed message type {mtype}")

    def write(self, frame):
        out = bytearray(frame)
        if random.random() < self.corrupt:    # simulate a noisy link
            i = random.randrange(len(out) - 1)
            out[i] ^= 1 << random.randrange(8)
        try:
            self.ser.write(out)
        except self.serial.SerialException:
            pass                          # the reader thread is already reopening the port

    def send(self, mtype, payload=b""):
        """Send a command and wait for its ACK. Returns the ACK status, or None.
        Retries reuse the same seq, so the device can spot the repeat and not act twice."""
        seq, self.seq = self.seq, (self.seq + 1) & 0xFFFF
        frame = frame_encode(mtype, seq, payload)
        for attempt in range(1, RETRIES + 1):
            if attempt > 1:
                self.stats["retries"] += 1
                show(f"no ACK for seq {seq}, sending it again ({attempt}/{RETRIES})")
            self.write(frame)
            deadline = time.time() + ACK_TIMEOUT_S
            while time.time() < deadline:
                try:
                    acked, status = self.acks.get(timeout=deadline - time.time())
                except queue.Empty:
                    break
                if acked == seq and status == ACK_BUSY:
                    time.sleep(0.1)      # device queue full: not acted on, so try again
                    break
                if acked == seq:
                    return status
                # an ACK for an older seq: a late duplicate, ignore it
        self.stats["timeouts"] += 1
        return None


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
    return "no ACK" if status is None else f"ACK {ACK_TEXT.get(status, status)}"


def command(link, mtype, payload=b""):
    """Send, print the ACK, and say whether it was OK."""
    status = link.send(mtype, payload)
    print(ack_text(status))
    return status == ACK_OK


def borrower_loans(link, borrower):
    return sum(loan["borrower"] == borrower for loan in link.status["loans"])


def start_session(link, mtype, borrower):
    session_id = link.status["last_session_id"] + 1    # the device rejects old ids
    print(f"opening session {session_id}")
    return command(link, mtype, struct.pack("<II", session_id, borrower))


def finish(link):
    session_id = link.status["session_id"]
    if not session_id:
        print("no open session")
        return False
    return command(link, FINISH_SESSION, struct.pack("<I", session_id))


def demo_step(link, mtype, borrower, bays, loans_after):
    """One session: open it, lift or replace the bays, wait for the loans, finish."""
    present = mtype == START_RETURN
    print(f"demo: borrower {borrower} {'returns into' if present else 'takes'} {' '.join(bays)}")
    if not start_session(link, mtype, borrower):
        return False
    ok = all(command(link, SIM_BAY, struct.pack("<BB", parse_bay(bay), present)) for bay in bays)
    # the ACK only says the bay changed; the loan appears a debounce later in STATUS
    if ok and not wait_for(lambda: borrower_loans(link, borrower) == loans_after, 5):
        print(f"demo: borrower {borrower} should have {loans_after} loans by now")
        ok = False
    finished = finish(link)    # close the session even after a failure, or it blocks for 60 s
    return ok and finished


def demo(link):
    """The old firmware demo, now run from the host: 101 and 102 each take a board and
    a cable, then hand them back into each other's bays."""
    if not command(link, RECONCILE) or not wait_for(lambda: link.status["reconciled"], 2):
        print("demo: reconcile failed (all six bays full, no loans, no session?)")
        return
    steps = [(START_CHECKOUT, 101, ["B01", "C01"], 2),
             (START_CHECKOUT, 102, ["B02", "C02"], 2),
             (START_RETURN, 101, ["B02", "C02"], 0),
             (START_RETURN, 102, ["B01", "C01"], 0)]
    for step in steps:
        if not demo_step(link, *step):
            print("demo: stopped")
            return
    print("demo: done")


HELP = ("commands: status, reconcile, checkout <borrower>, return <borrower>, finish,\n"
        "          sim <bay> in|out, demo, stats, help, quit")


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
    elif cmd == "stats":
        print(" ".join(f"{k}={v}" for k, v in link.stats.items()))
    elif cmd == "sim" and len(words) == 3 and words[2] in ("in", "out"):
        command(link, SIM_BAY, struct.pack("<BB", parse_bay(words[1]), words[2] == "in"))
    elif cmd == "help":
        print(HELP)
    elif link.status is None:
        print("no STATUS from the device yet")    # session ids come from STATUS
    elif cmd in ("checkout", "return") and len(words) == 2:
        start_session(link, START_CHECKOUT if cmd == "checkout" else START_RETURN,
                      int(words[1]))
    elif cmd == "finish":
        finish(link)
    elif cmd == "demo":
        demo(link)
    else:
        print(HELP)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", help="serial port, or a pyserial URL like socket://localhost:5555")
    ap.add_argument("--corrupt", type=float, default=0.0)
    args = ap.parse_args()
    try:
        link = Link(args.port, args.corrupt)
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
