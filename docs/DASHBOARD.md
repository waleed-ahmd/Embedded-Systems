# The laptop hub: the TA dashboard

The station knows *that* a board was lifted. The dashboard knows *who* lifted
it. It runs on the TA's laptop, holds the student records, and gives the TA one
screen showing what's in the box, what's out and who has it.

## Using it at the desk

```sh
pip install -r host/requirements.txt
python3 host/app.py PORT        # e.g. /dev/cu.usbserial-0001, or socket://IP:5555 over Wi-Fi
```

Then open <http://localhost:8000>.

1. **"Who's at the desk?"** The student gives their name and student number.
   Search for them, or register them the first time. Then press **Confirm student**.
2. **Check out.** The student lifts whatever they need from the box. Every item
   they lift becomes a loan under their name, with its own due time. Press
   **Finish session** when they're done.
3. **Return items.** Pick the student again and press **Return items**. They put
   each item into any empty bay of the right type, and the matching loan closes.
4. **Currently on loan** lists every open loan with its due time. Overdue loans
   are flagged, and the red LED on the box comes on at the same moment.
5. **Activity** and **Loan history** keep a record of everything. **Settings**
   changes the loan length (30 s and 2 min are there for demos; the default is
   2 h).

If something doesn't add up, for example an item lifted with no session open,
the dashboard shows a **Check equipment** banner explaining what to look at.
Once the TA has checked the box, they press **Clear fault**.

## What's behind it

| Part | File | What it does |
| --- | --- | --- |
| Web server | `host/app.py` | FastAPI app. Owns the serial port and the database, and pushes live updates to the page over a WebSocket |
| Page | `host/static/` | Plain HTML, CSS and JavaScript |
| Records | `host/database.py` | SQLite: students, sessions, loans, events |
| Link | `host/serial_client.py` | Framing, retries and reconnects |
| Messages | `host/protocol.py` | Encodes and decodes every message type |
| Command line | `host/agent.py` | Same link without the web page; used for `diag`, `runtime` and load tests |

### The protocol

The laptop and the station talk using a small binary protocol we designed. Each
message is:

```
version (1) | type (1) | sequence (2) | payload (0–128) | CRC-16 (2)   then COBS-encoded, ends in 0x00
```

- Fields are written byte by byte in little-endian order, never as a raw C struct.
- COBS encoding means a `0x00` byte can only ever mark the end of a frame, so after
  any corruption the receiver simply waits for the next `0x00` and carries on.
- The CRC catches corrupted frames, which are dropped.

The laptop sends commands: start checkout, start return, finish session, set
loan length, reconcile, clear fault, get events. The station answers each one
with an ACK. It also sends a status snapshot on every change and at least once a
second, and an event for every loan that opens or closes.

If an ACK doesn't arrive within 0.5 s, the laptop resends the same command with
the same sequence number, up to three times. The station remembers the last
command, so a resend never creates a second session. The full message table is
in [PROTOCOL.md](PROTOCOL.md).

### When the link drops

The station doesn't need the laptop to do its job. Lending, deadlines and the
LEDs keep running whether the laptop is there or not.

- If no status arrives for 3 s, the dashboard shows the station as not ready
  and keeps trying to reconnect.
- When it's back, it asks for the events it missed (the station keeps the last
  128) and fills in the database. Event numbers and a boot ID stop anything from
  being recorded twice.
- If the station itself restarted, the dashboard sends the saved loans back to
  it, and they continue with their original due times. See
  [RECOVERY.md](RECOVERY.md).

### Privacy

The station never sees a name or student number. The database gives each
student a borrower number (1001, 1002, …), and that number is all that travels
over the wire. The web server only listens on `127.0.0.1`, so it can't be
reached from other machines.
