# Host protocol

How the laptop and station exchange the same binary protocol over USB serial
(UART0, 115200 8N1) or optional Wi-Fi TCP (port 5555). The framing follows the
Lecture 15 approach. Firmware: `proto.c`, `communication.c`, `wifi_transport.c`.
Host: `protocol.py`, `serial_client.py`, shared by the CLI, dashboard and measurement runner.

## Frames

```
wire = COBS( version(1) type(1) seq(2) payload(0..128) crc(2) ) 0x00
```

- COBS removes every 0x00 byte, so 0x00 can only mean "end of frame". After
  garbage (for example the boot log), the receiver picks up again at the next 0x00.
- The CRC is CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) over version..payload.
  The check value is `"123456789"` → `0x29B1`.
- Every multi-byte field is little-endian and written byte by byte, never as a C struct.
- `version` is 4. The station refuses any other version with `ACK_BAD_VERSION`.
- Each side numbers its own frames with `seq`. The station uses one counter for
  everything it sends, so a discontinuity can indicate frame loss, transport changes or a restart.

Test vector, checked by both `tests/test_proto.c` and `host/test_codec.py`:
START_CHECKOUT with seq 0x0102, session 7, borrower 101 is
`06 03 06 02 01 07 01 01 02 65 01 01 03 b4 67 00`.

## Messages

Bays are numbered 0–3: B01, B02, C01, C02.

| Type | Name | Direction | Payload | ACK? |
|---|---|---|---|---|
| 0x01 | STATUS | station → host | snapshot, see below | no |
| 0x02 | EVENT | station → host | one loan event, see below | no |
| 0x03 | ACK | station → host | u16 acked_seq, u8 status | never ACK an ACK |
| 0x04 | GET_STATUS | host → station | none | yes, then a STATUS |
| 0x05 | RECONCILE | host → station | none | yes |
| 0x06 | START_CHECKOUT | host → station | u32 session_id, u32 borrower_id | yes |
| 0x07 | START_RETURN | host → station | u32 session_id, u32 borrower_id | yes |
| 0x08 | FINISH_SESSION | host → station | u32 session_id | yes |
| 0x09 | Reserved | — | Removed simulated bay command; rejected with BAD_TYPE | — |
| 0x0A | SET_LOAN_DURATION | host → station | u32 seconds (1–86400) | yes |
| 0x0B | CLEAR_FAULT | host → station | none | yes |

The payload length must be exact, and IDs must be non-zero. Anything else gets
`ACK_BAD_VALUE` and is not acted on. Session IDs must go up within a boot. The host
takes `last_session_id` from the latest STATUS and adds one.

`SET_LOAN_DURATION` changes the length of loans created from then on. Loans that
are already out keep their deadline. The value starts at the firmware default
(`DEFAULT_LOAN_DURATION_S`) after every boot and is reported in STATUS.

`CLEAR_FAULT` is sent after the operator has physically checked the holder. The
station clears the fault and the attention flags only if every item is accounted
for: for each type, items in a bay plus items on an active loan must equal 2 (a
pending return counts once, as its loan). If not, it answers `NOT_READY` and the
operator must put the holder right first (put a taken item back, or take out an
item that was pushed in without a return session). Active loans, deadlines and
pending returns are never changed. A station with no fault answers `OK`.

### ACK status

| Value | Name | Meaning |
|---|---|---|
| 0 | OK | done |
| 1 | BAD_VERSION | unknown protocol version |
| 2 | BAD_TYPE | unknown or retired command |
| 3 | BAD_VALUE | wrong length or out-of-range field (or an old session ID) |
| 4 | BUSY | command queue full or another controller ACK is pending; host retries |
| 5 | NOT_READY | not reconciled, station fault, a session is already open, or CLEAR_FAULT with items unaccounted for |
| 6 | NOT_AVAILABLE | nothing left to borrow |
| 7 | MISMATCH | wrong session ID, or a return for a borrower with no loans |

### STATUS (49 bytes + 14 per active loan)

| Offset | Field | Notes |
|---|---|---|
| 0 | u32 t_ms | station uptime |
| 4 | u8 present_mask | bit i = bay i has an item |
| 5 | u8 attention_mask | bit i = bay needs the operator |
| 6 | u8 pending_mask | bit i = return waiting for identification |
| 7 | u8 flags | bit0 sensors ready, bit1 reconciled, bit2 fault, bit3 data-loss fault, bit4 waiting for database recovery |
| 8 | u8 boards_free | available to borrow |
| 9 | u8 cables_free | available to borrow |
| 10 | u8 session_mode | 0 idle, 1 checkout, 2 return |
| 11 | u32 session_id | 0 when idle |
| 15 | u32 session_borrower | 0 when idle |
| 19 | u16 session_left_s | seconds before the session expires |
| 21 | u32 last_session_id | highest session ID used this boot |
| 25 | u16 lost_events | dropped events or sensor gaps (stops at 65535) |
| 27 | u32 loan_duration_s | length given to new loans |
| 31 | u32 boot_id | random per boot |
| 35 | u32 first_event | oldest event number still buffered, 0 if none |
| 39 | u32 newest_event | number of events this snapshot reflects |
| 43 | u8 reset_reason | `esp_reset_reason_t` of the last boot |
| 44 | u8 loan_count | n |
| 45 | u32 recovery_id | accepted recovery token; zero until restored |
| 49 | n × loan | u32 loan_id, u32 borrower_id, u8 type (0 board, 1 cable), u8 overdue, u32 left_s |

### EVENT (32 bytes)

| Offset | Field | Notes |
|---|---|---|
| 0 | u8 event | 1 checkout, 2 return, 3 overdue, 4 unexpected removal, 5 unexpected return, 6 reconciled, 7 session started, 8 session finished, 9 session expired, 10 return pending, 11 fault cleared |
| 1 | u8 bay | 0–3, or 0xFF for events without a bay |
| 2 | u8 equipment | 0 board, 1 cable, 2 none |
| 3 | u8 late | 1 if the event timestamp is at or after the captured loan deadline |
| 4 | u32 loan_id | |
| 8 | u32 borrower_id | |
| 12 | u32 session_id | |
| 16 | u32 t_ms | when it happened (station uptime) |
| 20 | u32 number | 1, 2, 3... since boot |
| 24 | u32 boot_id | the boot the number belongs to |
| 28 | u32 deadline_ms | captured loan deadline in station uptime milliseconds; zero for non-loan events |

## Event history

The station keeps its last 128 events in RAM. The host applies events strictly in
number order, once each, and remembers the last number per `boot_id`.

| Type | Name | Direction | Payload |
| --- | --- | --- | --- |
| 0x0F | GET_EVENTS | host to station | u32 after: replay up to 16 events numbered after this, then ACK |
| 0x10 | Reserved | — | Removed task-hang command; rejected with BAD_TYPE |

- **Catching up:** when STATUS reports a `newest_event` above the host's last one,
  the host sends GET_EVENTS, and asks again after each full batch. Nothing is
  recorded twice, because a repeated number is ignored.
- **Overflow:** the oldest event is overwritten. If `first_event` is more than one
  above the host's last number, the difference is logged as lost events. The
  current loans still come from STATUS.
- **Reset:** event history is lost. The host restores outstanding database loans
  through RESTORE before lending resumes; event numbering starts again at 1.

## Retries and disconnects

- The host waits 0.5 s for each ACK and sends the same frame up to 3 times.
  A retry keeps the same `seq`.
- The station remembers the transport kind, sequence, type and exact payload of
  the last forwarded command, and its reply. A matching retry can recover the
  ACK. Other controller commands receive BUSY while the cached command is pending.
  The cache is not permanent and resets on reboot; session IDs and fresh STATUS
  are additional safeguards. History, diagnostics and CPU-load controls are handled separately.
- STATUS goes out on changes and nominally every second; congestion or a
  disconnected host can delay receipt. The host requires fresh STATUS and
  invalidates readiness after 3 s without it. It retries opening a lost
  transport every second. Silent TCP connections are also reopened.
- The controller does not wait for the host. Communication owns the transport
  on Core 0, below sensor/control priority (above the optional load task). Queue
  reads are nonblocking; UART and TCP handling are isolated from the controller.

## Diagnostics

| Type | Name | Direction | Payload |
| --- | --- | --- | --- |
| 0x0C | GET_DIAG | host to device | none; the device sends DIAG, then ACK |
| 0x0D | SET_LOAD | host to device | u8 on (0 or 1): overload test task |
| 0x0E | DIAG | device to host | 38 bytes, below |
| 0x11 | GET_RUNTIME_STATS | host to device | none; report chunks followed by ACK |
| 0x12 | RUNTIME_STATS | device to host | u16 request_seq, u16 offset, u16 total, 1–122 bytes of text |

| Offset | Field | Meaning |
| --- | --- | --- |
| 0 | u32 latency_last_us | switch change to outputs updated |
| 4 | u32 latency_max_us | worst since boot |
| 8 | u32 samples | changes measured |
| 12 | u32 misses | samples over the 100 ms deadline |
| 16 | u16 × 4 | free stack in bytes: sensor, controller, comm, load |
| 24 | u16 × 6 | CPU use in tenths of a percent of one core since the last DIAG: sensor, controller, comm, load, idle core 0, idle core 1 |
| 36 | u8 load_on | overload task running |
| 37 | u8 reset_reason | `esp_reset_reason_t` of the last boot |

The runtime report is the ASCII table from `vTaskGetRunTimeStats()` (no NUL
terminator on the wire), requested only on demand. All chunks have the same
request sequence and total byte count (1–4095), and contiguous byte offsets
starting at zero. Each has its own normal frame sequence and CRC. ACK_OK
follows the last chunk; an unavailable report gets ACK_NOT_READY. The host
only displays a complete report after its matching ACK and discards partial
reports on disconnect. An explicit retry takes a new snapshot at offset zero.
The runtime report layout is unchanged in version 4. Firmware and host must
use matching protocol versions.

## Compatibility and recovery fixes

Protocol version 4 adds boot-bound database recovery to four-bay operation and
event replay. Update firmware and host together; older protocol versions are rejected.
Database upgrades check the boot-ID and replay-cursor columns independently,
including databases already upgraded by Stage 5.

Replayed dates use the host time at which the matching STATUS was received, plus
the signed difference between the event and STATUS uptime. The same calculation
handles 32-bit uptime wrap. Loan events carry their captured deadline, so later
changes to the default duration cannot rewrite historical deadlines.

A sensor sequence gap or dropped controller event latches a data-loss fault.
CLEAR_FAULT and RECONCILE cannot clear it; verify records before restarting.
Replay recovers events already in the ring, not events lost before reaching it.

## RESTORE (0x13, protocol 4)

One frame carries the entire recovery snapshot; no partial apply commands exist.

| Offset | Field | Notes |
| --- | --- | --- |
| 0 | u32 boot_id | target ESP32 boot, checked before queueing |
| 4 | u32 recovery_id | nonzero token saved transactionally by the host |
| 8 | u32 reference_ms | uptime from the recent STATUS used to calculate deadlines |
| 12 | u8 count | 0–4; total payload length must be 13 + 17 × count |
| 13 | count × record | u32 loan_id, u32 borrower_ref, u8 type, i64 remaining_ms |

Negative remaining time denotes an overdue loan. The controller accounts for the
reference's elapsed age rather than restarting a duration at receipt. It refuses
references older than ten seconds, malformed records, duplicate IDs, more than two
loans per type, missing sensor baselines and data-loss faults. A fresh request can
retry with the same token and due dates. Accepted tokens appear in STATUS; event
12 (`recovered`) marks application. A repeated accepted token never reapplies a
snapshot, including after a restored loan has returned.

While flag bit4 is set, physical readings continue but checkout, return,
reconciliation and fault clearing are blocked. The controller clears this flag
only after a valid snapshot; inventory mismatches then use the existing ordinary
fault flow. An empty snapshot still needs normal full-holder reconciliation.
See [RECOVERY.md](RECOVERY.md) for SQLite migration, host crash recovery and the
remaining unsaved-event limitation. All fields are little-endian.
