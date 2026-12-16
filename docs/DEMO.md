# Interview and presentation plan (15 minutes)

The CS4447 draft specifies a 15-minute interview: demonstrate the system,
walk through code and answer questions. All teammates should understand all
parts. The scoring includes planning/design, demonstration, real-time
implementation, communication, innovation and code structure. The outline
below is a rehearsal plan, not a claim of tests already performed.

## Rehearsal order

| Time | Show | Explain |
| --- | --- | --- |
| 0–2 min | Holder, four bays, dashboard | Problem, real-time requirements, TA identifies student |
| 2–5 min | Checkout, then return to any same-type bay | Separate occupancy and loan state, monotonic deadline |
| 5–7 min | Short test loan expires; unexpected move/recovery | Local LED decisions, correct session, reconciliation |
| 7–9 min | Disconnect host (keep board powered), reconnect | Core split, event replay, same boot ID |
| 9–12 min | Architecture, ISR, queue and protocol code | Priorities, no network in ISR, bounded queues, COBS/CRC |
| 12–14 min | Actual Stage 8 results and resource summary | Tested conditions, misses, limits, CPU/free stack/flash |
| 14–15 min | Questions / buffer | Justify design choices and limitations |

Have a USB-only fallback and verified local demo database with fictional
students. Practice the final sequence with the physical holder. Do not reset the board with active loans. If time is short, prioritise a real
checkout/return, overdue indication and measured timing under stress.
A recorded real test can support the live demonstration if permitted,
but do not present native fixtures as hardware measurements.

## Short presentation outline

Slides are intentionally specified here rather than filled with invented
results. Build the final deck after collecting the data.

1. **LabDock RT** — problem, team and physical station photo after assembly.
2. **System design** — architecture from ARCHITECTURE.md, core split and
   queues; highlight real-time decisions remain inside ESP32.
3. **Real-time implementation** — task priorities, triggers, short FromISR
   notification, debounce and deadline control. Show GPIO23 timing points.
4. **Protocol and recovery** — v4 frame, CRC/COBS, sequence/ACK, boot ID and
   128-event ring; USB/TCP choice, no broker for single local station.
5. **Demonstration and measured evidence** — checkout/return/overdue,
   measured latency vs 100 ms target: label conditions, N, max and misses.
   Include actual overdue LED verification separately from decision timing.
6. **Resource summary (required one slide)** — table below, flash/RAM,
   measured CPU and stack values; distinguish configuration from results.
7. **Limitations and conclusion** — RAM not persistent, switch cannot identify
   item/student, test network only, no universal worst-case timing guarantee.

## Slide 6 resource summary template

| Task | Priority | Core | Trigger / nominal wait | Stack bytes configured | CPU % measured | Min free stack bytes measured |
| --- | ---: | ---: | --- | ---: | --- | --- |
| Sensor | 8 | 1 | ISR / 10 ms recheck | 4096 | Pending | Pending |
| Controller | 6 | 1 | queue / 20 ms wait | 4096 | Pending | Pending |
| Communication | 4 | 0 | UART/TCP / 20 ms wait | 4096 USB or 6144 Wi-Fi | Pending | Pending |
| Load | 2 | 1 | optional 90 ms bursts | 2048 | Pending | Pending |

Flash size (actual `idf.py size`): **Pending**. Static RAM use (same report):
**Pending**. ESP-IDF version: expected 6.1, verify actual. Specify the exact
firmware build, measured conditions and uptime. Fill the CPU column from the
actual `vTaskGetRunTimeStats()` report: with the dashboard/measurement runner
disconnected, open the agent and type `runtime cpu-runtime.txt`. The table
contains cumulative CPU percentages across both cores; capture shortly after
boot with a representative workload, separately from latency experiments.
Use `diag` for free stack (bytes) and Stage 8 per-core interval CPU percentages;
do not mix the two CPU denominators. Retain the unedited runtime file and
record test conditions. Add idle and system tasks if useful, and do not pretend
the app tasks alone sum to total CPU. Do not paste guessed values into the
presentation.

## Questions every teammate should be able to answer

**What makes this real-time?** Correctness includes meeting deadlines; local
sensing/control runs regardless of host connection. The measured target is
100 ms including debounce; evidence is measured on hardware, not assumed.

**Why FreeRTOS priorities 8, 6, 4 and 2?** Sensor/controller have urgency;
communication is less critical and can retry; load tests demonstrate higher
priority work can pre-empt lower priority computation. Wi-Fi on Core 0
reduces interference, but shared resources still exist.

**Why use an ISR and task notification?** Notify the sensor rapidly; do
debouncing and queue work in task context. ISR doesn't block or log.

**Why queues rather than shared global loan records?** Copied messages
separate responsibilities. Controller is sole mutable owner; bounded queue
capacities and full policies make loss visible.

**Why a 30 ms debounce?** Mechanical contacts can bounce; require stable
readings before a transition. It trades latency for noise rejection; verify
with real switches. The controller measures edge to output, not host RTT.

**Why COBS and CRC?** Serial and TCP are streams. COBS reserves zero as
delimiter; CRC detects corruption, not malicious input. Explicit little-endian
serialization avoids struct padding differences. ACKs are application replies.

**What if an ACK is lost?** Retry the same frame; firmware caches the recent
forwarded command using type, sequence and payload. The host also reconciles
from fresh STATUS. No permanent exactly-once guarantee after reboot.

**Why TCP rather than MQTT?** Single local dashboard, existing byte-aligned
protocol, no broker; MQTT would simplify fan-out/cloud use. Both need
disconnection handling and task isolation.

**What happens offline or after reset?** Local loan deadlines continue while
powered; recent events replay if retained. Reset changes the boot ID; the dashboard restores saved loans and original
deadlines. Inventory mismatches require operator attention. Events not saved in
SQLite before power loss remain a limitation.

**What does the watchdog do?** If a watched task stops feeding it, the ESP32
resets after about 3 seconds. Deliberate hang injection is no longer available.
After any real reset, check the reset reason, loan records and reconciliation state.

**What is the difference between response time and execution time?** Response
time includes waiting, debounce, preemption, queue delay and output update;
execution time is only time actively executing. CPU utilisation and latency
are different measures. A finite measured max is not a formal upper bound.

**Why use SQLite?** Local persistent student/loan history; names never sent
to firmware. Firmware remains authoritative for live state. No student
authentication by switch; the TA checks ID.

**What did we actually verify?** Native tests check logic, codec, recovery
and test tooling without ESP hardware. CI checks build paths. Only physical
measurements after assembly establish observed real-time behaviour.
