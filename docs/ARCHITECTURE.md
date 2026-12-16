# LabDock RT — design reference

## Problem and scope

A lab teaching assistant needs accountable loans of two boards and two cables.
A switch reports occupancy, not the identity of the item or student. The TA
identifies the borrower, starts a checkout/return session and the controller
matches stable movements to that session. The embedded station, not the laptop,
owns the current loan state and enforces deadlines.

## Architecture and data flow

```mermaid
flowchart LR
  SW[Four GPIO switches] --> ISR["GPIO ISR: timestamp + notification"]
  subgraph RT["Core 1: real-time application tasks"]
    ISR --> S["Sensor P8: debounce"]
    S -->|sensor queue| C["Controller P6: sole state owner"]
    C --> LED[Three local LEDs]
    C --> TIM[GPIO23 timing probe]
    L["Load P2: optional stress"]
  end
  subgraph IO["Core 0: communication"]
    M["Communication P4: protocol + event ring"]
    W["Optional TCP / UART0"]
    M <--> W
    C -->|status / ACK / event queues| M
    M -->|command queue| C
  end
  W <--> H["Python host / dashboard"]
  H <--> DB[(SQLite: students and history)]
```

The GPIO ISR is not a FreeRTOS task; the sensor task installs the interrupt
service on Core 1. It marks a timing edge and calls `vTaskNotifyGiveFromISR`
followed by `portYIELD_FROM_ISR` if needed. No parsing, Wi-Fi or debounce loop
inside the ISR. The sensor task applies independent 30 ms stability windows.
A 10 ms notification timeout and one-tick yield provide a bounded polling
fallback and help avoid continuous interrupt-induced starvation. At 100 Hz,
one scheduler tick is 10 ms. Neither a debounce setting nor the nominal
poll timeout proves a worst-case response time.

| Application task | Priority | Core | Trigger / nominal wait | Configured stack (bytes) |
| --- | ---: | ---: | --- | ---: |
| Sensor | 8 | 1 | GPIO notification or 10 ms recheck; yields 1 tick | 4096 |
| Controller | 6 | 1 | Sensor queue or 20 ms wait; process commands, deadlines and outputs | 4096 |
| Communication | 4 | 0 | UART read up to 20 ms, TCP poll, queue drain, 1 tick yield; 1 s STATUS | 4096 (USB), 6144 (Wi-Fi) |
| Load | 2 | 1 | Off: 100 ms sleep; on: 90 ms busy burst then 1 tick yield | 2048 |

Highest priority goes to sensing (avoid delaying acquisitions); controller
next (deadline decisions); communication lower (host latency is less
critical); artificial load lowest. Priorities are meaningful relative to
tasks eligible on the same core. Wi-Fi and lwIP tasks are configured for
Core 0; other SDK/system tasks also exist. Core pinning reduces interference
but does not eliminate shared memory, locks, interrupts or flash/cache effects.

## Bounded inter-task communication

| Queue | Capacity | Producer → consumer | Full/empty policy |
| --- | ---: | --- | --- |
| Sensor | 32 | Sensor → controller | Zero-wait send; retry current snapshot; sequence gap latches data-loss fault |
| Command | 8 | Communication → controller | Nonblocking enqueue, BUSY/retry; one pending controller ACK guard |
| ACK | 8 | Controller → communication | Controller only receives command when reply space available |
| Status | 1 | Controller → communication | Overwrite latest snapshot; not an audit log |
| Event | 64 | Controller → communication | Nonblocking; dropped event increments loss and latches fault |

The communication task owns a 128-entry RAM event ring. It overwrites old
events and replays up to 16 per request. A boot ID and sequence number allow
the host to detect restarts and deduplicate events. Missing history is
reported, not reconstructed as certain. A controller data-loss fault is
different from ring overwrite; it requires manual verification and reset.

## State and protocol

- Physical bay presence, active loans, session and attention flags are separate.
- A session identifies one borrower and lasts 60 seconds. Each removal creates
  a loan, and its monotonic deadline is fixed at creation.
- Return matches that borrower's oldest active loan of the corresponding type,
  regardless of original bay. Pending unidentified returns do not close loans.
- An ordinary mismatch freezes new transactions until the holder is accounted
  for. After restart the controller waits for a boot-bound database snapshot.
  The host restores outstanding loans and original deadlines; inventory differences
  retain the loans and require operator attention. See [RECOVERY.md](RECOVERY.md).
- The controller checks queued observations before overdue decisions, so an
  on-time observed return is not made late merely by queue delay.
- COBS delimiting, CRC-16, version/type/sequence, explicit little-endian fields,
  validation, ACK/retry and cached recent command follow Lecture 15 principles.
  See [PROTOCOL.md](PROTOCOL.md) for wire layouts and limits.
- TCP is chosen for a single local station and dashboard: no broker or extra
  host codec. MQTT would make sense for multiple subscribers/cloud reporting.
  Lecture 16's separation of acquisition from communication, reconnect and
  offline buffering are preserved. Our bounded fixed retry is adequate for
  one controlled test station; exponential backoff would help at fleet scale.
- USB is the default and fallback when no TCP client owns the session. The
  station is a prototype: use a private network; CRC is not authentication.

## Timing and evidence

100 ms switch-to-output target includes debounce; 100 ms overdue target
is measured separately. The Stage 8 runner uses firmware timestamps and
DIAG counters, not host RTT, for switch timing. GPIO23 can be checked with
a logic analyser. An overdue event timestamp measures the decision, not
physical LED latency; verify the latter independently. Record real sample
counts, max, percentiles and misses under normal and stressed conditions.
Measured maximum is not a universal bound.

CPU and stack are reported from `vTaskGetInfo()` runtime counters and
high-water marks, with the ESP timer as the FreeRTOS runtime clock. This
retains structured per-core interval measurements for Stage 8. The CLI
`runtime` command separately invokes the specification's
`vTaskGetRunTimeStats()` in the communication task and transfers the actual
formatted table in CRC-checked chunks rather than printing raw UART text.
The formatter is diagnostic-only: take the cumulative, both-core percentage
snapshot shortly after boot and outside timing experiments, because task
enumeration and formatting may perturb scheduling. The 32-bit microsecond
clock wraps after about 71 minutes; the cumulative report is refused after
wrap. Verify the extra static RAM and communication stack usage on the final
build. See [STAGE8.md](STAGE8.md) and [DEMO.md](DEMO.md).

## Code walkthrough

| Responsibility | File(s) |
| --- | --- |
| Setup and task creation | firmware/main/main.c, config.h |
| GPIO/ISR/debounce | hardware.c, sensor.c |
| State and deadlines | controller.c, loan_manager.c |
| Queue message types | messages.h |
| Protocol and transport | proto.c, communication.c, wifi_transport.c |
| Event history and measurements | event_buffer.c, diagnostics.c |
| Link and binary codec | host/serial_client.py, protocol.py |
| Dashboard and data persistence | host/app.py, database.py, static/ |
| Evidence collection | host/measure.py |
