"""Check the Python codec against the C implementation (firmware/main/proto.c).
   python3 host/test_codec.py   (no hardware or pyserial needed)"""
import random, struct
from protocol import (crc16_ccitt, cobs_encode, cobs_decode, frame_encode, frame_decode,
                      parse_status, parse_event, parse_bay, START_CHECKOUT)
from agent import event_text

assert crc16_ccitt(b"123456789") == 0x29B1
assert cobs_encode(bytes([0x11, 0x22, 0x00, 0x33])) == bytes([0x03, 0x11, 0x22, 0x02, 0x33])
assert cobs_encode(bytes(range(1, 255))) == b"\xff" + bytes(range(1, 255)) + b"\x01"

# the shared test vector, also checked byte for byte by tests/test_proto.c
c_frame = bytes.fromhex("06040602010701010265010103ff6f00")
assert frame_encode(START_CHECKOUT, 0x0102, struct.pack("<II", 7, 101)) == c_frame
v, t, seq, payload = frame_decode(c_frame[:-1])
assert (v, t, seq) == (4, START_CHECKOUT, 0x0102) and struct.unpack("<II", payload) == (7, 101)

# every single-bit flip is caught (COBS or CRC)
for i in range(len(c_frame) - 1):
    for bit in range(8):
        bad = bytearray(c_frame[:-1])
        bad[i] ^= 1 << bit
        try:
            for body in bytes(bad).split(b"\x00"):   # a flip can make a 0x00 and split the frame
                frame_decode(body)
            assert False, f"flip at byte {i} bit {bit} passed"
        except ValueError:
            pass

# STATUS: B01 out on loan to 101, C01 overdue, checkout session 3 open
status = struct.pack("<IBBBBBBBIIHIHIIIIBB", 123456, 0b1010, 0b000001, 0b000010, 0b011,
                     1, 1, 1, 3, 101, 42, 3, 5, 7200, 55, 1, 9, 6, 2)
status += struct.pack("<I", 77)
status += struct.pack("<IIBBI", 1, 101, 0, 0, 2) + struct.pack("<IIBBI", 2, 102, 1, 1, 0)
assert len(status) == 49 + 2 * 14
s = parse_status(status)
assert not s["data_loss_fault"]
assert s["recovery_id"] == 77 and not s["recovery_pending"]
loss_status = bytearray(status)
loss_status[7] |= 12
assert parse_status(loss_status)["data_loss_fault"]
assert s["t_ms"] == 123456 and s["present"] == 0b1010 and s["attention"] == 1
assert s["pending"] == 2 and s["sensors_ready"] and s["reconciled"] and not s["fault"]
assert (s["boards_free"], s["cables_free"], s["mode"]) == (1, 1, 1)
assert (s["session_id"], s["borrower"], s["left_s"]) == (3, 101, 42)
assert (s["last_session_id"], s["lost_events"], s["loan_duration_s"]) == (3, 5, 7200)
assert (s["boot_id"], s["first_event"], s["newest_event"], s["reset_reason"]) == \
    (55, 1, 9, "task watchdog")
assert s["loans"] == [{"loan_id": 1, "borrower": 101, "type": 0, "overdue": 0, "left_s": 2},
                      {"loan_id": 2, "borrower": 102, "type": 1, "overdue": 1, "left_s": 0}]
for bad in (status[:-1], status[:44], status + b"\x00"):
    try:
        parse_status(bad)
        assert False, "wrong STATUS length accepted"
    except ValueError:
        pass

# EVENT: checkout of B01 for borrower 101 in session 3
e = parse_event(struct.pack("<BBBBIIIIIII", 1, 0, 0, 0, 7, 101, 3, 99000, 12, 55, 123000))
assert e == {"event": 1, "bay": 0, "type": 0, "late": 0, "loan_id": 7, "borrower": 101,
             "session_id": 3, "t_ms": 99000, "number": 12, "boot_id": 55, "deadline_ms": 123000}
assert event_text(e) == "EVENT checkout B01 board loan=7 borrower=101 session=3"
none = parse_event(struct.pack("<BBBBIIIIIII", 6, 0xFF, 2, 0, 0, 0, 0, 5, 1, 55, 0))
assert event_text(none) == "EVENT reconciled"

assert [parse_bay(b) for b in ("B01", "b2", "C01", "c2")] == [0, 1, 2, 3]

random.seed(2)
for _ in range(2000):
    data = bytes(random.choice([0, random.randrange(256)]) for _ in range(random.randrange(600)))
    enc = cobs_encode(data)
    assert 0 not in enc and cobs_decode(enc) == data
print("codec matches the C implementation")

from serial_client import FrameReader
from protocol import FRAME_MAX_BODY
reader = FrameReader()
assert list(reader.feed(c_frame[:5])) == []
assert list(reader.feed(c_frame[5:])) == [c_frame[:-1]]
assert list(reader.feed(b"x" * (FRAME_MAX_BODY + 10000))) == []
assert len(reader.buf) == 0 and reader.too_long == 1 and reader.discarding
assert list(reader.feed(c_frame)) == []  # discard until delimiter, not a valid suffix
assert list(reader.feed(c_frame)) == [c_frame[:-1]]
maximum = frame_encode(START_CHECKOUT, 1, b"x" * 128)
assert len(maximum) - 1 == FRAME_MAX_BODY
assert list(reader.feed(maximum)) == [maximum[:-1]]
assert list(reader.feed(b"x")) == []
reader.reset()
assert list(reader.feed(c_frame)) == [c_frame[:-1]]
print("codec matches the C implementation; bounded receiver recovers after oversized frames")

# An incompatible firmware version must not mark the link up or parse a STATUS.
from serial_client import Link, RuntimeReport
logs = []
link = Link.__new__(Link)
link.on_log = logs.append
link.stats = {"good": 0}
link.up = False
old_raw = struct.pack("<BBH", 2, 1, 99)
old_body = cobs_encode(old_raw + struct.pack("<H", crc16_ccitt(old_raw)))
link.on_frame(old_body)
assert logs and "unsupported protocol version" in logs[0]
assert link.stats["good"] == 0 and not link.up

# A CRC-valid ACK or EVENT cannot enable commands after a disconnect.
import queue
from protocol import ACK, STATUS, EVENT
link.stats = dict(good=0, bad_crc=0, bad_cobs=0, gaps=0, acks=0)
link.last_seq = None
link.status = None
link.status_time = 0.0
link.diag = None
link.runtime_report = RuntimeReport()
link.acks = queue.Queue()
transitions = []
link.on_link = lambda state, detail: transitions.append((state, link.status))
link.on_event = lambda event: None
seen = []
link.on_status = lambda snapshot: seen.append((snapshot, link.up))

def receive(kind, seq, payload):
    link.on_frame(frame_encode(kind, seq, payload)[:-1])

receive(ACK, 1, struct.pack('<HB', 1, 0))
assert not link.up and link.status is None
receive(STATUS, 2, b'bad')
assert not link.up and link.status is None
receive(STATUS, 3, status)
assert link.up and link.status['boot_id'] == 55 and not seen[-1][1]
assert transitions[-1][0] == 'up' and transitions[-1][1] == link.status
link._set_up(False, 'timeout')
assert link.status is None and link.status_time == 0 and not link.up
receive(EVENT, 4, struct.pack('<BBBBIIIIIII', 6, 0xff, 2, 0, 0, 0, 0, 5, 1, 55, 0))
assert not link.up and link.status is None
receive(STATUS, 5, status)
assert link.up
# A changed boot without a transport disconnect also invalidates readiness.
reboot = bytearray(status)
struct.pack_into('<I', reboot, 31, 56)
receive(STATUS, 6, reboot)
assert link.up and link.status['boot_id'] == 56
assert transitions[-2] == ('down', None) and not seen[-1][1]
print('PASS: fresh STATUS required after disconnect and boot change')

# Runtime reports are bounded and matched to the command, not the frame seq.
from protocol import RUNTIME_STATS
report = b"sensor\t123\t5%\r\n" * 20
def chunk(request, offset):
    return struct.pack("<HHH", request, offset, len(report)) + report[offset:offset+122]

link.runtime_report.start(42)
receive(RUNTIME_STATS, 7, chunk(41, 0))  # stale request
assert link.runtime_report.text() is None
receive(RUNTIME_STATS, 8, chunk(42, 0))
receive(RUNTIME_STATS, 9, chunk(42, 244))  # missing second chunk
assert link.runtime_report.text() is None
# A retry begins at offset zero, replacing the partial report.
for i, offset in enumerate(range(0, len(report), 122)):
    receive(RUNTIME_STATS, 10 + i, chunk(42, offset))
assert link.runtime_report.text() == report.decode("ascii")
receive(RUNTIME_STATS, 20, struct.pack("<HHH", 42, 0, 4096) + b"x")
assert link.runtime_report.text() is None
for i, offset in enumerate(range(0, len(report), 122)):
    receive(RUNTIME_STATS, 21 + i, chunk(42, offset))
assert link.runtime_report.text() == report.decode("ascii")
link._set_up(False, "disconnected")
assert link.runtime_report.text() is None
receive(RUNTIME_STATS, 30, chunk(42, 0))
assert link.runtime_report.text() is None
print("PASS: runtime reports reject stale, missing and oversized chunks; reconnect clears report")

# Exercise the CLI and real Link.send with a deterministic fake device.
from agent import handle
from protocol import GET_RUNTIME_STATS, ACK_OK
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
link.send_lock = threading.Lock()
link.seq_lock = threading.Lock()
link.seq = 80
link.stats.update(retries=0, timeouts=0)
def reply(frame, complete=True):
    _, mtype, request, payload = frame_decode(frame[:-1])
    assert mtype == GET_RUNTIME_STATS and payload == b""
    for i, offset in enumerate(range(0, len(report), 122)):
        if complete or i != 1:
            receive(RUNTIME_STATS, 100+i, chunk(request, offset))
    receive(ACK, 110, struct.pack("<HB", request, ACK_OK))

with TemporaryDirectory() as temporary:
    path = Path(temporary) / "cpu.txt"
    link.write = reply
    handle(link, ["runtime", str(path)])
    assert path.read_bytes() == report
    missing = Path(temporary) / "incomplete.txt"
    link.write = lambda frame: reply(frame, complete=False)
    handle(link, ["runtime", str(missing)])
    assert not missing.exists()
print("PASS: CLI saves only a complete ACKed report")

# A TCP peer which accepts but never sends a STATUS, or later goes silent,
# must be reopened. ACK traffic cannot keep the connection fresh.
link.opened_at = 100.0
link.status_time = 0.0
assert not link._status_expired(102.9)
assert link._status_expired(103.1)
link.status_time = 102.0
link.last_rx = 104.0
assert not link._status_expired(104.9)
assert link._status_expired(105.1)
print("PASS: TCP freshness timeout requires STATUS, even on a newly opened socket")

from unittest.mock import patch
from types import SimpleNamespace
import serial_client

class SilentPort:
    def read(self, _size):
        return b""

silent_link = Link.__new__(Link)
silent_link.running = True
silent_link.is_tcp = True
silent_link.up = False
silent_link.ser = SilentPort()
silent_link.serial = SimpleNamespace(SerialException=OSError)
silent_link.stats = {}
silent_link.opened_at = 100.0
silent_link.status_time = 0.0
reopened = []

def reopen_silent(detail):
    reopened.append(detail)
    silent_link.running = False

silent_link.reopen = reopen_silent
with patch.object(serial_client.time, "time", return_value=104.0):
    silent_link.reader()
assert reopened == ["no fresh STATUS for 3 s"]
print("PASS: reader reopens a silent TCP connection before first STATUS")
