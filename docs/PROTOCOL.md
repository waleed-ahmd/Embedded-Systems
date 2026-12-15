# Host protocol

How the laptop and the station talk over the FireBeetle's USB serial port
(UART0, 115200 8N1). The framing is copied from the L15 lab. The firmware side is
`firmware/main/proto.c` and `communication.c`. The laptop side is `host/agent.py`.

## Frames

```
wire = COBS( version(1) type(1) seq(2) payload(0..128) crc(2) ) 0x00
```

- COBS removes every 0x00 byte, so 0x00 can only mean "end of frame". After
  garbage (for example the boot log), the receiver picks up again at the next 0x00.
- The CRC is CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) over version..payload.
  The check value is `"123456789"` → `0x29B1`.
- Every multi-byte field is little-endian and written byte by byte, never as a C struct.
- `version` is 2. The station refuses any other version with `ACK_BAD_VERSION`.
- Each side numbers its own frames with `seq`. The station uses one counter for
  everything it sends, so a gap in the numbers means frames were lost or the station restarted.

Test vector, checked by both `tests/test_proto.c` and `host/test_codec.py`:
START_CHECKOUT with seq 0x0102, session 7, borrower 101 is
`06 02 06 02 01 07 01 01 02 65 01 01 03 c1 64 00`.

## Messages

Bays are numbered 0–5: B01, B02, B03, C01, C02, C03.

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
| 0x09 | SIM_BAY | host → station | u8 bay, u8 present (0/1) | yes, simulated builds only |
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
for: for each type, items in a bay plus items on an active loan must equal 3 (a
pending return counts once, as its loan). If not, it answers `NOT_READY` and the
operator must put the holder right first (put a taken item back, or take out an
item that was pushed in without a return session). Active loans, deadlines and
pending returns are never changed. A station with no fault answers `OK`.
A sensor sequence gap or event queue data-loss fault stays latched for the
current boot: neither `CLEAR_FAULT` nor `RECONCILE` can clear it. Keep the
station out of service, preserve and verify outstanding loan records, then
restart and reconcile only when safe. Restarting does not recover lost history.

### ACK status

| Value | Name | Meaning |
|---|---|---|
| 0 | OK | done |
| 1 | BAD_VERSION | unknown protocol version |
| 2 | BAD_TYPE | unknown command, or SIM_BAY on a physical build |
| 3 | BAD_VALUE | wrong length or out-of-range field (or an old session ID) |
| 4 | BUSY | command queue full; the host waits briefly and retries |
| 5 | NOT_READY | not reconciled, station fault, a session is already open, or CLEAR_FAULT with items unaccounted for |
| 6 | NOT_AVAILABLE | nothing left to borrow |
| 7 | MISMATCH | wrong session ID, or a return for a borrower with no loans |

### STATUS (36 bytes + 14 per active loan)

| Offset | Field | Notes |
|---|---|---|
| 0 | u32 t_ms | station uptime |
| 4 | u8 present_mask | bit i = bay i has an item |
| 5 | u8 attention_mask | bit i = bay needs the operator |
| 6 | u8 pending_mask | bit i = return waiting for identification |
| 7 | u8 flags | bit0 sensors ready, bit1 reconciled, bit2 fault, bit3 data-loss fault |
| 8 | u8 boards_free | available to borrow |
| 9 | u8 cables_free | available to borrow |
| 10 | u8 session_mode | 0 idle, 1 checkout, 2 return |
| 11 | u32 session_id | 0 when idle |
| 15 | u32 session_borrower | 0 when idle |
| 19 | u16 session_left_s | seconds before the session expires |
| 21 | u32 last_session_id | highest session ID used this boot |
| 25 | u16 lost_events | dropped events or sensor gaps (stops at 65535) |
| 27 | u32 loan_duration_s | length given to new loans |
| 31 | u32 boot_id | random identity for this firmware boot |
| 35 | u8 loan_count | n |
| 36 | n × loan | u32 loan_id, u32 borrower_id, u8 type (0 board, 1 cable), u8 overdue, u32 left_s |

### EVENT (28 bytes)

| Offset | Field | Notes |
|---|---|---|
| 0 | u8 event | 1 checkout, 2 return, 3 overdue, 4 unexpected removal, 5 unexpected return, 6 reconciled, 7 session started, 8 session finished, 9 session expired, 10 return pending, 11 fault cleared |
| 1 | u8 bay | 0–5, or 0xFF for events without a bay |
| 2 | u8 equipment | 0 board, 1 cable, 2 none |
| 3 | u8 late | 1 if the loan was overdue when it ended |
| 4 | u32 loan_id | |
| 8 | u32 borrower_id | |
| 12 | u32 session_id | |
| 16 | u32 t_ms | when it happened (station uptime) |
| 20 | u32 boot_id | same identity as STATUS; loan IDs are scoped to this boot |
| 24 | u32 deadline_ms | actual loan deadline in station uptime milliseconds; zero for non-loan events |

## Retries and disconnects

- The host waits 0.5 s for each ACK and sends the same frame up to 3 times.
  A retry keeps the same `seq`.
- The station remembers the seq and type of the last command it forwarded, and
  the answer once the controller replies. A repeat gets that ACK again and is
  never forwarded twice, so a lost ACK can't open two sessions.
- STATUS goes out on every change and at least every second, so a host that
  connects or reconnects has the full picture within a second. The host reports
  "link down" after 3 s with no frames. If the port disappears, it reopens it
  every second (our addition; the lab agent doesn't do this).
- Nothing in the station waits for the host. The comm task is the lowest-priority
  application task, and it only reads its queues with a zero timeout.

## Host database recovery

Version 2 adds boot identities; flash the matching firmware when updating the host.
Old firmware versions are rejected by the host rather than parsed as version 2.
Existing databases gain a boot-identity column in place. Loans whose legacy boot
cannot be identified are retained as unknown for operator review.

Events received before the first matching STATUS are buffered (up to 256), then
applied before snapshot repair so return bay and lateness are preserved. Checkout and return events carry the captured loan deadline, even if the default
loan duration has since changed. Active loan deadlines are also corrected from
per-loan remaining time in STATUS; changing the
new-loan duration does not extend existing loans.
