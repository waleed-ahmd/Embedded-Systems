"""
LabDock RT protocol: the laptop side of firmware/main/proto.c.

Frame on the wire:  COBS( version(1) type(1) seq(2) payload crc(2) ) 0x00
CRC-16/CCITT-FALSE over version..payload, every field little-endian.
The byte layouts are documented in docs/PROTOCOL.md.

Pure Python, no pyserial: the codec test (test_codec.py) and the database tests
run without hardware.
"""
import struct

VERSION = 4

# message types
STATUS, EVENT, ACK = 0x01, 0x02, 0x03
GET_STATUS, RECONCILE, START_CHECKOUT = 0x04, 0x05, 0x06
START_RETURN, FINISH_SESSION = 0x07, 0x08
# 0x09 reserved: removed simulated bay command.
SET_LOAN_DURATION, CLEAR_FAULT = 0x0A, 0x0B
GET_DIAG, SET_LOAD, DIAG = 0x0C, 0x0D, 0x0E
GET_EVENTS = 0x0F
# 0x10 reserved: removed deliberate task hang command.
GET_RUNTIME_STATS, RUNTIME_STATS = 0x11, 0x12
RESTORE = 0x13
RUNTIME_STATS_MAX_BYTES = 4096
EVENT_REPLAY_BATCH = 16             # most events one GET_EVENTS returns (proto.h)

# ACK status
ACK_OK, ACK_BAD_VERSION, ACK_BAD_TYPE, ACK_BAD_VALUE = 0, 1, 2, 3
ACK_BUSY, ACK_NOT_READY, ACK_NOT_AVAILABLE, ACK_MISMATCH = 4, 5, 6, 7
ACK_TEXT = {0: "OK", 1: "bad version", 2: "bad type", 3: "bad value", 4: "busy",
            5: "not ready", 6: "not available", 7: "mismatch"}

BAYS = ["B01", "B02", "C01", "C02"]
BOARD_BAYS = 2                      # boards come first, the rest are cables
EQUIPMENT = {0: "board", 1: "cable"}
MODES = ["idle", "checkout", "return"]
EVENTS = {1: "checkout", 2: "return", 3: "overdue", 4: "unexpected_removal",
          5: "unexpected_return", 6: "reconciled", 7: "session_started",
          8: "session_finished", 9: "session_expired", 10: "return_pending",
          11: "fault_cleared", 12: "recovered"}
NO_BAY = 0xFF

LOAN_DURATION_MIN_S, LOAN_DURATION_MAX_S = 1, 86400
STATUS_FIXED_LEN, STATUS_LOAN_LEN, EVENT_LEN = 49, 14, 32
FRAME_MAX_RAW = 4 + 128 + 2
FRAME_MAX_BODY = FRAME_MAX_RAW + FRAME_MAX_RAW // 254 + 1


# ---- framing ----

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


# ---- station -> host messages ----

def parse_status(payload: bytes) -> dict:
    """STATUS payload: 49 fixed bytes, then 14 bytes per active loan."""
    if len(payload) < STATUS_FIXED_LEN:
        raise ValueError("short STATUS")
    (t_ms, present, attention, pending, flags, boards_free, cables_free, mode,
     session_id, borrower, left_s, last_session_id, lost_events, loan_duration_s,
     boot_id, first_event, newest_event, reason,
     n) = struct.unpack("<IBBBBBBBIIHIHIIIIBB", payload[:45])
    if len(payload) != STATUS_FIXED_LEN + STATUS_LOAN_LEN * n:
        raise ValueError("STATUS length does not match loan count")
    loans = []
    for i in range(n):
        loan_id, loan_borrower, kind, overdue, loan_left_s = struct.unpack_from(
            "<IIBBI", payload, STATUS_FIXED_LEN + STATUS_LOAN_LEN * i)
        loans.append({"loan_id": loan_id, "borrower": loan_borrower, "type": kind,
                      "overdue": overdue, "left_s": loan_left_s})
    return {"t_ms": t_ms, "present": present, "attention": attention, "pending": pending,
            "sensors_ready": bool(flags & 1), "reconciled": bool(flags & 2),
            "recovery_pending": bool(flags & 16), "recovery_id": struct.unpack_from("<I", payload, 45)[0],
            "fault": bool(flags & 4), "data_loss_fault": bool(flags & 8), "boards_free": boards_free, "cables_free": cables_free,
            "mode": mode, "session_id": session_id, "borrower": borrower, "left_s": left_s,
            "last_session_id": last_session_id, "lost_events": lost_events,
            "loan_duration_s": loan_duration_s, "boot_id": boot_id, "first_event": first_event,
            "newest_event": newest_event,
            "reset_reason": RESET_REASONS.get(reason, str(reason)), "loans": loans}


def parse_event(payload: bytes) -> dict:
    if len(payload) != EVENT_LEN:
        raise ValueError("EVENT must be 32 bytes")
    event, bay, kind, late, loan_id, borrower, session_id, t_ms, number, boot_id, deadline_ms = struct.unpack(
        "<BBBBIIIIIII", payload)
    return {"event": event, "bay": bay, "type": kind, "late": late, "loan_id": loan_id,
            "borrower": borrower, "session_id": session_id, "t_ms": t_ms,
            "number": number, "boot_id": boot_id, "deadline_ms": deadline_ms}


def parse_ack(payload: bytes):
    """ACK payload -> (acked_seq, status). Raises struct.error on a wrong length."""
    return struct.unpack("<HB", payload)


# ---- host -> station payloads ----

def session_payload(session_id: int, borrower: int) -> bytes:
    """START_CHECKOUT / START_RETURN."""
    return struct.pack("<II", session_id, borrower)


def finish_payload(session_id: int) -> bytes:
    return struct.pack("<I", session_id)


def loan_duration_payload(seconds: int) -> bytes:
    if not LOAN_DURATION_MIN_S <= seconds <= LOAN_DURATION_MAX_S:
        raise ValueError(f"loan duration must be {LOAN_DURATION_MIN_S}-{LOAN_DURATION_MAX_S} s")
    return struct.pack("<I", seconds)


DIAG_TASKS = ["sensor", "controller", "comm", "load", "idle0", "idle1"]
RESET_REASONS = {1: "power-on", 3: "software", 4: "panic", 5: "interrupt watchdog",
                 6: "task watchdog", 7: "other watchdog", 9: "brown-out"}


def parse_diag(p: bytes) -> dict:
    v = struct.unpack("<IIII4H6HBB", p)
    return {"latency_last_us": v[0], "latency_max_us": v[1], "samples": v[2], "misses": v[3],
            "stack_free": dict(zip(DIAG_TASKS, v[4:8])),
            "cpu_percent": {name: x / 10 for name, x in zip(DIAG_TASKS, v[8:14])},
            "load_on": bool(v[14]), "reset_reason": RESET_REASONS.get(v[15], str(v[15]))}


def diag_text(d: dict) -> str:
    lines = [f"switch-to-output: last {d['latency_last_us'] / 1000:.1f} ms, "
             f"max {d['latency_max_us'] / 1000:.1f} ms, {d['samples']} samples, "
             f"{d['misses']} over the deadline",
             f"load task {'ON' if d['load_on'] else 'off'}, last reset: {d['reset_reason']}",
             f"{'task':<12}{'CPU %':>7}{'free stack':>12}"]
    for name in DIAG_TASKS:
        lines.append(f"{name:<12}{d['cpu_percent'][name]:>7.1f}{d['stack_free'].get(name, ''):>12}")
    return "\n".join(lines)


def events_payload(after: int) -> bytes:
    """GET_EVENTS: replay what follows event number `after`."""
    return struct.pack("<I", after)


# ---- names ----

def parse_bay(text: str) -> int:
    """B01, b1, C02, c2 ... -> bay index 0..3 (boards first, like item_id_t)."""
    kind, number = text[:1].upper(), int(text[1:])
    if kind not in ("B", "C") or not 1 <= number <= BOARD_BAYS:
        raise ValueError(f"unknown bay {text}")
    return (0 if kind == "B" else BOARD_BAYS) + number - 1


def bay_name(bay: int):
    """Bay index -> "B01".."C02", or None for events without a bay."""
    return BAYS[bay] if 0 <= bay < len(BAYS) else None


def ack_text(status) -> str:
    return "no reply" if status is None else ACK_TEXT.get(status, str(status))
