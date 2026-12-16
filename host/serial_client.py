"""
USB serial or TCP link to the LabDock RT station, shared by the CLI (agent.py) and the dashboard (app.py).

A reader thread splits incoming bytes into frames and calls back:
    on_status(dict)            every STATUS (on each change and at least once a second)
    on_event(dict)             every loan EVENT
    on_link(state, detail)     "up", "down" (3 s of silence) or "reopening" (port lost)
    on_log(text)               things worth telling the operator (retries, bad frames)

Callbacks run on the reader thread: keep them short and hand work to your own thread
or event loop. send() blocks the caller until the ACK arrives or the retries run out.
Nothing here waits for the station before the program can carry on: with
wait_for_port=True a missing board just means the link stays down and is retried.
"""
import queue
import random
import struct
import threading
import time

from protocol import ACK, ACK_BUSY, DIAG, EVENT, STATUS, frame_encode, frame_decode, parse_ack, \
    parse_diag, parse_event, parse_status, FRAME_MAX_BODY, VERSION, GET_RUNTIME_STATS, \
    RUNTIME_STATS, RUNTIME_STATS_MAX_BYTES

BAUD = 115200
RETRIES = 3
ACK_TIMEOUT_S = 0.5
LINK_TIMEOUT_S = 3.0    # the device sends STATUS every second, so 3 s of silence means trouble
REOPEN_DELAY_S = 1.0


def _ignore(*_args):
    pass


class FrameReader:
    """Discard an oversized frame through its delimiter, keeping memory bounded."""

    def __init__(self):
        self.reset()
        self.too_long = 0

    def reset(self):
        self.buf = bytearray()
        self.discarding = False

    def feed(self, data):
        for b in data:
            if b == 0:
                if self.buf and not self.discarding:
                    body = bytes(self.buf)
                    self.reset()
                    yield body
                else:
                    self.reset()
            elif not self.discarding:
                if len(self.buf) >= FRAME_MAX_BODY:
                    self.buf.clear()
                    self.discarding = True
                    self.too_long += 1
                else:
                    self.buf.append(b)


class RuntimeReport:
    """Bounded, request-matched reassembly. A missing chunk cannot yield a table."""

    def __init__(self):
        self.lock = threading.Lock()
        self.start(None)

    def start(self, request):
        with self.lock:
            self.request = request
            self.total = 0
            self.data = bytearray()

    def feed(self, payload):
        request, offset, total = struct.unpack_from("<HHH", payload)
        chunk = payload[6:]
        with self.lock:
            if request != self.request:
                return
            if (not 0 < total < RUNTIME_STATS_MAX_BYTES or not 1 <= len(chunk) <= 122
                    or offset + len(chunk) > total or not chunk.isascii()):
                self.data.clear()
                self.total = 0
                raise ValueError("invalid runtime stats length")
            if offset == 0:
                self.total = total
                self.data.clear()
            if total != self.total or offset != len(self.data):
                self.data.clear()
                self.total = 0
                raise ValueError("missing runtime stats chunk")
            self.data.extend(chunk)

    def text(self):
        with self.lock:
            if self.total and len(self.data) == self.total:
                return self.data.decode("ascii")
            return None


class Link:
    def __init__(self, port, corrupt=0.0, on_status=None, on_event=None, on_link=None,
                 on_log=None, wait_for_port=False):
        import serial                     # imported here so the codec is testable without it
        self.serial = serial
        self.port = port
        self.is_tcp = port.startswith("socket://")
        self.corrupt = corrupt
        self.on_status = on_status or _ignore
        self.on_event = on_event or _ignore
        self.on_link = on_link or _ignore
        self.on_log = on_log or _ignore
        self.seq = random.randint(1, 0xFFFF)  # a restarted host won't reuse the device's last seq
        self.acks = queue.Queue()
        self.send_lock = threading.Lock()     # one command in flight: ACKs are matched by seq
        self.seq_lock = threading.Lock()      # post() and send() share the counter and port
        self.status = None                # latest parsed STATUS
        self.status_time = 0.0            # host time it arrived
        self.diag = None                  # latest parsed DIAG, sent before its ACK
        self.runtime_report = RuntimeReport()
        self.last_rx = 0.0
        self.up = False
        self.last_seq = None
        self.running = True
        self.stats = {"good": 0, "bad_crc": 0, "bad_cobs": 0, "acks": 0, "retries": 0,
                      "timeouts": 0, "gaps": 0, "reconnects": 0, "too_long": 0}
        self.ser = None
        try:
            self.ser = self._open()
            self.opened_at = time.time()
        except serial.SerialException:
            if not wait_for_port:
                raise
        self.thread = threading.Thread(target=self.reader, name="labdock-serial", daemon=True)
        self.thread.start()

    def _open(self):
        return self.serial.serial_for_url(self.port, BAUD, timeout=0.1,
                                          **({"write_timeout": 0.2} if self.is_tcp else {}))

    def close(self):
        self.running = False
        if self.ser:
            self.ser.close()

    def _invalidate_status(self):
        self.status = None
        self.status_time = 0.0
        self.diag = None
        self.runtime_report.start(None)

    def _set_up(self, up, detail=""):
        if not up:
            self._invalidate_status()
        if self.up != up:
            self.up = up
            self.on_link("up" if up else "down", detail)

    def reopen(self, err):
        """The port dropped (cable pulled, board reset) or never opened: wait for it."""
        if self.ser:
            self.ser.close()
            self.ser = None
        self.up = False
        self._invalidate_status()
        self.last_seq = None
        self.on_link("reopening", f"{err}; trying again every {REOPEN_DELAY_S:.0f} s")
        while self.running:
            time.sleep(REOPEN_DELAY_S)
            try:
                self.ser = self._open()
            except self.serial.SerialException:
                continue
            self.stats["reconnects"] += 1
            self.opened_at = self.last_rx = time.time()  # give the station LINK_TIMEOUT_S to speak
            self.on_log("port open again")
            return

    def _status_expired(self, now):
        # Even a new TCP socket that never receives STATUS must be reopened.
        # ACKs/events are not a heartbeat and cannot extend this deadline.
        return now - (self.status_time or self.opened_at) > LINK_TIMEOUT_S

    def reader(self):
        frames = FrameReader()
        while self.running:
            if self.ser is None:
                self.reopen(f"cannot open {self.port}")
                frames.reset()
                continue
            try:
                data = self.ser.read(256)
            except (self.serial.SerialException, OSError, TypeError) as err:
                # TypeError/OSError: pyserial can raise these when the port vanishes mid-read
                if not self.running:
                    return
                self.reopen(err)
                frames.reset()            # half a frame from before the drop is useless
                continue
            if not self.is_tcp and self.up and self._status_expired(time.time()):
                self._set_up(False, f"no fresh STATUS for {LINK_TIMEOUT_S:.0f} s")
            for body in frames.feed(data):
                self.on_frame(body)
            self.stats["too_long"] = frames.too_long
            if self.is_tcp and self._status_expired(time.time()):
                # A half-open TCP connection can otherwise remain silent indefinitely.
                self.reopen(f"no fresh STATUS for {LINK_TIMEOUT_S:.0f} s")
                frames.reset()

    def on_frame(self, body):
        try:
            _version, mtype, seq, payload = frame_decode(body)
        except ValueError as err:
            self.stats[str(err)] += 1     # the device's boot log lands here too
            return
        if _version != VERSION:
            self.on_log(f"unsupported protocol version {_version}; expected {VERSION}")
            return
        self.stats["good"] += 1
        self.last_rx = time.time()
        if self.last_seq is not None and seq != (self.last_seq + 1) & 0xFFFF:
            self.stats["gaps"] += 1       # lost frames, or the device restarted
        self.last_seq = seq
        try:
            if mtype == ACK:
                self.stats["acks"] += 1
                self.acks.put(parse_ack(payload))
            elif mtype == STATUS:
                status = parse_status(payload)
                if self.status is not None and self.status["boot_id"] != status["boot_id"]:
                    self._set_up(False, "station restarted; synchronising")
                # Synchronise the host database before marking a new link ready.
                self.on_status(status)
                self.status = status
                self.status_time = time.time()
                self._set_up(True)
            elif mtype == DIAG:
                self.diag = parse_diag(payload)
            elif mtype == RUNTIME_STATS:
                self.runtime_report.feed(payload)
            elif mtype == EVENT:
                self.on_event(parse_event(payload))
        except (ValueError, struct.error):
            self.on_log(f"malformed message type {mtype}")

    def write(self, frame):
        out = bytearray(frame)
        if random.random() < self.corrupt:    # simulate a noisy link
            i = random.randrange(len(out) - 1)
            out[i] ^= 1 << random.randrange(8)
        try:
            with self.seq_lock:           # never interleave two frames
                if self.ser:
                    self.ser.write(out)
        except (self.serial.SerialException, OSError):
            pass                          # the reader thread is already reopening the port

    def _next_seq(self):
        with self.seq_lock:
            seq, self.seq = self.seq, (self.seq + 1) & 0xFFFF
            return seq

    def post(self, mtype, payload=b""):
        """Send without waiting for the ACK. For requests that are safe to lose or repeat,
        and the only way to send from a callback (the reader thread is what reads ACKs)."""
        self.write(frame_encode(mtype, self._next_seq(), payload))

    def send(self, mtype, payload=b""):
        """Send a command and wait for its ACK. Returns the ACK status, or None.
        Retries reuse the same seq, so the device can spot the repeat and not act twice."""
        with self.send_lock:
            seq = self._next_seq()
            frame = frame_encode(mtype, seq, payload)
            while not self.acks.empty():      # stale ACKs from a timed-out command
                self.acks.get_nowait()
            for attempt in range(1, RETRIES + 1):
                if attempt > 1:
                    self.stats["retries"] += 1
                    self.on_log(f"no ACK for seq {seq}, sending it again ({attempt}/{RETRIES})")
                if mtype == GET_RUNTIME_STATS:
                    self.runtime_report.start(seq)
                self.write(frame)
                # A formatted multi-frame report can take longer than a normal ACK.
                deadline = time.time() + (2.0 if mtype == GET_RUNTIME_STATS else ACK_TIMEOUT_S)
                while time.time() < deadline:
                    try:
                        acked, status = self.acks.get(timeout=max(0.0, deadline - time.time()))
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
