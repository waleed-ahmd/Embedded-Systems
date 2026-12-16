#!/usr/bin/env python3
"""
LabDock RT TA dashboard: a local web app for checking equipment out and in.

    pip install -r host/requirements.txt
    python3 host/app.py /dev/cu.usbserial-XXXX --seed-demo
    open http://localhost:8000

One process owns the serial port and the SQLite database, because a browser can do
neither. FastAPI serves the page and its commands. A WebSocket pushes every STATUS,
EVENT and link change to the page as it arrives. Uvicorn is the web server that runs it.

Threads:
    serial reader (serial_client.Link)  -> callbacks: update the DB, then hand a message
                                           to the event loop with call_soon_threadsafe
    asyncio event loop                  -> one queue per open page; WebSocket sends
    FastAPI worker threads              -> the plain `def` endpoints; link.send() blocks
                                           here (up to ~1.5 s), never on the event loop
The station never waits for any of this: it keeps running if the laptop goes away.
"""
import argparse
import asyncio
import os
import sys
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import protocol as p
from database import LoanDB
from serial_client import Link

HERE = os.path.dirname(os.path.abspath(__file__))

# What each ACK means to a TA, per kind of command. None = no ACK at all.
NO_REPLY = ("No reply from the station, so the result is unknown. The dashboard will "
            "settle it from the station's next status update.")
MESSAGES = {
    "session": {
        p.ACK_NOT_READY: "The station isn't ready: reconcile it, clear the fault, or finish "
                         "the open session first.",
        p.ACK_NOT_AVAILABLE: "Nothing is available to borrow right now.",
        p.ACK_MISMATCH: "The station has no loans for this student.",
        p.ACK_BAD_VALUE: "The station refused the session number; try again.",
    },
    "finish": {p.ACK_MISMATCH: "That session has already ended."},
    "reconcile": {p.ACK_NOT_READY: "Can't reconcile: all four items must be in the holder, "
                                   "with no loans and no open session."},
    "clear_fault": {p.ACK_NOT_READY: "Can't clear yet: the holder doesn't match the loans. Put "
                                     "back any item taken without a checkout, or take out any "
                                     "item pushed in outside a return session."},
    "duration": {p.ACK_BAD_VALUE: "The station refused that loan length."},
    "sim": {p.ACK_BAD_TYPE: "This firmware reads real switches; the simulator is off."},
}


def explain(kind, status):
    if status is None:
        return NO_REPLY
    if status == p.ACK_OK:
        return "Done."
    return MESSAGES.get(kind, {}).get(status, f"The station said: {p.ack_text(status)}.")


class Hub:
    """Fan-out to every open dashboard page. publish() may be called from any thread."""

    def __init__(self):
        self.loop = None
        self.clients = set()

    def add(self):
        q = asyncio.Queue(maxsize=200)
        self.clients.add(q)
        return q

    def remove(self, q):
        self.clients.discard(q)

    def _put(self, msg):
        for q in list(self.clients):
            if q.full():                  # a stalled page: drop its oldest message
                q.get_nowait()
            q.put_nowait(msg)

    def publish(self, msg):
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._put, msg)


class Station:
    """Glue between the serial link, the database and the pages."""

    def __init__(self, port, db, corrupt=0.0):
        self.port = port
        self.db = db
        self.corrupt = corrupt
        self.hub = Hub()
        self.link = None
        self.link_state = {"state": "connecting", "detail": f"opening {port}", "since": time.time()}
        self.replay_asked = 0.0           # host time of the last GET_EVENTS
        self.replay_batch_end = 0         # number of the last event that request can return
        self.last_session_tried = 0       # session ids must increase, even after a lost ACK
        self.cmd_lock = threading.Lock()  # one TA command at a time

    def start(self, loop):
        self.hub.loop = loop
        self.link = Link(self.port, self.corrupt, on_status=self.on_status, on_event=self.on_event,
                         on_link=self.on_link, on_log=self.on_log, wait_for_port=True)

    def stop(self):
        if self.link:
            self.link.close()

    # ---- from the serial reader thread ----

    def on_status(self, s):
        try:
            for note in self.db.observe_status(s):
                self._event(self.db.log_note("repair", note))
            # Fetch missed events. post() does not block this reader thread; if the request
            # or a reply is lost, the next STATUS asks again.
            after = self.db.replay_after(s)
            if after is not None and self.link and time.time() - self.replay_asked > 0.3:
                self.request_events(after)
        except Exception as err:          # never let a DB problem stop the serial reader
            self.on_log(f"database: {err}")
        self.hub.publish({"type": "status", "status": self.view(s)})

    def on_event(self, e):
        try:
            row = self.db.record_event(e)
            if row:                       # None: duplicate or out of order
                self._event(row)
                if e["number"] == self.replay_batch_end:  # full batch: there may be more
                    self.request_events(e["number"])
        except Exception as err:
            self.on_log(f"database: {err}")

    def request_events(self, after):
        self.replay_asked = time.time()
        self.replay_batch_end = after + p.EVENT_REPLAY_BATCH
        self.link.post(p.GET_EVENTS, p.events_payload(after))

    def on_link(self, state, detail):
        self.link_state = {"state": state, "detail": detail, "since": time.time()}
        self.hub.publish({"type": "link", "link": self.link_state})
        text = {"up": "link up: station connected", "down": f"link down: {detail}",
                "reopening": f"station transport lost: {detail}"}[state]
        self._event(self.db.log_note("link", text))

    def on_log(self, text):
        self.hub.publish({"type": "log", "text": text})

    def _event(self, row):
        self.hub.publish({"type": "event", "event": row})

    # ---- views ----

    def view(self, s):
        """STATUS plus the names that only the laptop knows."""
        if s is None:
            return None
        names = self.db.names_by_ref()
        bays = [{"name": name, "equipment": "board" if i < p.BOARD_BAYS else "cable",
                 "present": bool(s["present"] >> i & 1), "attention": bool(s["attention"] >> i & 1),
                 "pending": bool(s["pending"] >> i & 1)} for i, name in enumerate(p.BAYS)]
        loans = [dict(loan, equipment=p.EQUIPMENT.get(loan["type"], "?"),
                      name=names.get(loan["borrower"])) for loan in s["loans"]]
        return dict(s, bays=bays, loans=loans, mode_name=p.MODES[s["mode"]] if s["mode"] < 3 else "?",
                    borrower_name=names.get(s["borrower"]))

    def snapshot(self):
        return {"type": "hello", "port": self.port, "link": self.link_state,
                "status": self.view(self.link.status if self.link else None),
                "loans": self.db.loans("active") + self.db.loans("unknown"),
                "events": self.db.events(60), "session": self.db.open_session()}

    # ---- commands from the TA (FastAPI worker threads) ----

    def _status_or_fail(self):
        link = self.link
        status = link.status if link else None
        if status is None or not link.up:
            raise HTTPException(503, "Waiting for fresh station status. Check the USB cable or Wi-Fi connection.")
        return status

    def _send(self, kind, mtype, payload=b"", log=None):
        self._status_or_fail()
        status = self.link.send(mtype, payload)
        message = explain(kind, status)
        if log:
            self._event(self.db.log_note("ta", f"{log}: {message}"))
        return {"ok": status == p.ACK_OK, "unknown": status is None, "message": message}

    def start_session(self, kind, student_id):
        with self.cmd_lock:
            s = self._status_or_fail()
            student = self.db.student(student_id)
            if student is None:
                raise HTTPException(404, "No such student.")
            session_id = max(s["last_session_id"], self.last_session_tried) + 1
            self.last_session_tried = session_id
            row, ref = self.db.begin_session(kind, student_id, session_id)
            mtype = p.START_CHECKOUT if kind == "checkout" else p.START_RETURN
            status = self.link.send(mtype, p.session_payload(session_id, ref))
            message = explain("session", status)
            self.db.session_acked(row, None if status is None else status == p.ACK_OK,
                                  p.ack_text(status))
            self._event(self.db.log_note(
                "ta", f"TA opened a {kind} session for {student['name']}: {message}"))
            return {"ok": status == p.ACK_OK, "unknown": status is None, "message": message,
                    "session_id": session_id}

    def finish_session(self):
        with self.cmd_lock:
            s = self._status_or_fail()
            if not s["session_id"]:
                return {"ok": True, "unknown": False, "message": "No session is open."}
            return self._send("finish", p.FINISH_SESSION, p.finish_payload(s["session_id"]))


# ---- web app ----

class NewStudent(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    student_number: str = Field(min_length=1, max_length=20)


class StudentRef(BaseModel):
    student_id: int


class Duration(BaseModel):
    seconds: int = Field(ge=p.LOAN_DURATION_MIN_S, le=p.LOAN_DURATION_MAX_S)


class SimBay(BaseModel):
    bay: str
    present: bool


class Resolve(BaseModel):
    note: str = Field(min_length=1, max_length=200)


def create_app(station: Station) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        station.start(asyncio.get_running_loop())
        yield
        station.stop()

    app = FastAPI(title="LabDock RT", lifespan=lifespan)
    db = station.db

    @app.get("/")
    def index():
        return FileResponse(os.path.join(HERE, "static", "index.html"))

    @app.get("/api/state")
    def state():
        return station.snapshot()

    @app.get("/api/students")
    def students(q: str = ""):
        return db.find_students(q)

    @app.post("/api/students")
    def add_student(body: NewStudent):
        try:
            student = db.add_student(body.name, body.student_number)
        except ValueError as err:
            raise HTTPException(400, str(err))
        db.log_note("ta", f"registered student {student['name']}")
        return student

    @app.post("/api/checkout")
    def checkout(body: StudentRef):
        return station.start_session("checkout", body.student_id)

    @app.post("/api/return")
    def give_back(body: StudentRef):
        return station.start_session("return", body.student_id)

    @app.post("/api/finish")
    def finish():
        return station.finish_session()

    @app.post("/api/reconcile")
    def reconcile():
        return station._send("reconcile", p.RECONCILE, log="TA reconciled the station")

    @app.post("/api/clear-fault")
    def clear_fault():
        if station._status_or_fail().get("data_loss_fault"):
            raise HTTPException(409, "Sensor or event data was lost. Verify loan records before "
                                     "restarting and reconciling; inventory counts cannot clear this fault.")
        return station._send("clear_fault", p.CLEAR_FAULT,
                             log="TA checked the holder and cleared the fault")

    @app.post("/api/loan-duration")
    def loan_duration(body: Duration):
        return station._send("duration", p.SET_LOAN_DURATION,
                             p.loan_duration_payload(body.seconds),
                             log=f"TA set new loans to {body.seconds} s")

    @app.post("/api/sim")
    def sim(body: SimBay):
        try:
            bay = p.parse_bay(body.bay)
        except ValueError as err:
            raise HTTPException(400, str(err))
        return station._send("sim", p.SIM_BAY, p.sim_bay_payload(bay, body.present))

    @app.get("/api/loans")
    def loans(state: str = ""):
        return db.loans(state or None)

    @app.post("/api/loans/{loan_row_id}/resolve")
    def resolve(loan_row_id: int, body: Resolve):
        try:
            db.resolve_loan(loan_row_id, body.note)
        except ValueError as err:
            raise HTTPException(400, str(err))
        return {"ok": True, "message": "Loan settled."}

    @app.get("/api/events")
    def events(limit: int = 100):
        return db.events(min(limit, 500))

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        q = station.hub.add()
        try:
            await sock.send_json(station.snapshot())
            while True:
                await sock.send_json(await q.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            station.hub.remove(q)

    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    return app


def main():
    ap = argparse.ArgumentParser(description="LabDock RT TA dashboard")
    ap.add_argument("port", help="USB serial port, or socket://ESP32-IP:5555 for Wi-Fi")
    ap.add_argument("--db", default=os.path.join(HERE, "labdock.db"), help="SQLite file")
    ap.add_argument("--http-port", type=int, default=8000)
    ap.add_argument("--listen", default="127.0.0.1",
                    help="address to serve on (default: this laptop only)")
    ap.add_argument("--seed-demo", action="store_true", help="add fictional demo students")
    ap.add_argument("--corrupt", type=float, default=0.0, help="flip bits in this share of frames")
    args = ap.parse_args()

    import uvicorn
    db = LoanDB(args.db)
    if args.seed_demo:
        print(f"added {db.seed_demo()} demo students")
    station = Station(args.port, db, args.corrupt)
    print(f"LabDock RT dashboard on http://{args.listen}:{args.http_port}  (station: {args.port})")
    try:
        uvicorn.run(create_app(station), host=args.listen, port=args.http_port, log_level="warning")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
