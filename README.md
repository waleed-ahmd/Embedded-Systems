# LabDock RT

LabDock RT is an ESP32 equipment loan station built in C with ESP-IDF and
FreeRTOS. It monitors two board bays and two cable bays. Physical
occupancy and borrower loans are separate records. A Python host sends commands
over USB serial or optional Wi-Fi TCP and receives ACKs, events and status
snapshots. The TA dashboard is a local web application backed by SQLite;
student names and IDs remain on the laptop.

**Release status:** software and native regression suite implemented; assembled
hardware validation, measured deadline results and final submission are pending.
See the [hardware bring-up](docs/HARDWARE.md), [architecture](docs/ARCHITECTURE.md),
[measurement procedure](docs/STAGE8.md), [interview plan](docs/DEMO.md) and
[submission checklist](docs/SUBMISSION.md).

## How it works

1. On startup, switches establish physical occupancy and the dashboard restores
   outstanding SQLite loans. If there are no saved loans, check the holder and
   reconcile with all four items present. See [restart recovery](docs/RECOVERY.md).
2. A checkout session identifies one borrower using a nonzero numeric borrower
   reference. No slot or equipment type is selected in advance.
3. Each stable removal during the session creates a separate loan with its own
   deadline based on the configured loan duration (two hours by default). Finishing the session or
   reaching its 60-second timeout does not cancel loans.
4. A return session identifies the same borrower reference. Each insertion into
   any empty bay closes that borrower's oldest active loan of the corresponding
   equipment type. The original slot is irrelevant. Return events retain the
   loan ID, borrower ID, return session ID and lateness.
5. Inserting an item without a return session emits `RETURN_PENDING`. Its slot
   is marked `return_pending`, its loan stays active, and new checkouts are
   blocked. Identify the borrower by opening a return session, then lift and
   replace each pending item. Starting the session alone does not close loans.
   Each borrower resolves their own matching loans; other students can identify
   themselves and resolve their pending returns separately. Lifted pending items
   are tracked by equipment type, so replacement into a different bay does not
   leave a stale pending flag. Retry counts survive session finish or expiry.
   The host agent prints the `return_pending` event so the operator can ask the
   student to identify themselves.
6. An unexpected removal, a mismatched return during a live session, or a lost sensor/event message latches a
   station fault. Physical readings continue to update and active loan deadlines
   continue to run, but new transactions are blocked. No unrelated loan is closed.
   An ordinary mismatch can be cleared after the holder is accounted for; a
   data-loss fault requires operator verification and restart.
   Students should start the correct session before touching equipment; early
   returns can use the retry flow above. Pending-return flags live in RAM; saved loans restore from SQLite after a restart.
   Deadlines continue until a valid return is completed.

Only one checkout or return session may be active at a time. Physical counts
are still reported when a fault occurs; available-to-borrow counts become zero.
The controller assigns debounced observations to sessions, so students should
wait for collection/return confirmation before ending a session. Session IDs must
increase within a boot; loan IDs are allocated by the controller within a boot.
The host database maps a stable borrower reference to a student ID across
sessions. The switches cannot authenticate a student or verify equipment identity.

## Firmware architecture

The controller is the sole owner of the station's loan records. Tasks exchange
copied messages through FreeRTOS queues rather than sharing mutable loan state.

| Task | Responsibility | Priority |
| --- | --- | --- |
| Sensor | Debounce physical switches; publish sequenced readings | 8 |
| Controller | Process readings and commands, check deadlines, update LEDs and publish status/events | 6 |
| Communication | Own UART0 and optional TCP session; decode host commands, send ACKs, events and status frames | 4 |
| Load | Optional low-priority CPU overload test | 2 |

Sensor readings, commands, acknowledgements and loan events use separate FIFO
queues. Status uses a single-entry queue containing the latest snapshot. Sequence
numbers expose missed sensor readings, and a counter records dropped events or
reading gaps. The event queue is not a persistent audit log.

The loan manager has no ESP-IDF or FreeRTOS dependencies. The controller supplies
monotonic timestamps in microseconds, allowing the same logic to run in native
unit tests. The protocol code (`proto.c`) is pure C too.

Sensor and controller are pinned to core 1 and communication to core 0, so the
host link is separated from sensing and control. Shared resources still require
measurement under load; core separation alone does not establish a deadline bound.
All three station tasks are watched by the task watchdog: one that stops running for 3 seconds resets the chip, and
`diag` reports the reset reason afterwards. A fourth task, `load` (priority 2,
core 1), does nothing until switched on for the overload test.

## Event history and recovery

The station keeps its last 128 events, so a laptop that was closed or unplugged
can replay what remains when it returns, with event numbers preventing duplicate
host records. If older events were overwritten, the dashboard reports the gap.
The event ring is in RAM and clears on reset. The dashboard restores outstanding
SQLite loans through a boot-bound snapshot, preserving their original deadlines.
See [database restart recovery](docs/RECOVERY.md) for the handshake and limitations.

The watchdog remains active for real task stalls; deliberate task-hang commands are not available.

## Timing evidence

The control target is that the outputs reflect a switch change within 100 ms,
including the 30 ms debounce.

- **Logic analyser or scope:** GPIO 23 goes high in the switch interrupt and low
  once the controller has updated the LEDs. Overlapping edges keep the pin high until all tracked readings finish; their
  pulses coalesce. Per-reading latency remains available in DIAG.
- **Firmware's own figures:** `diag` in the host agent prints the last and worst
  latency, the number of samples and misses, CPU load per task since the previous
  `diag`, free stack and the last reset reason.
- **Required CPU resource table:** type `runtime cpu-runtime.txt` in the same
  agent to show and save the actual `vTaskGetRunTimeStats()` output (use a new
  filename for each capture). Run separately from latency tests, shortly after
  boot, and record the workload. This is cumulative CPU use across both cores,
  unlike the interval/per-core percentages from `diag`.
- **Overload test:** type `load on`, keep working the switches, then run `diag`
  again. The nominal load task duty cycle is about 90 % when not pre-empted;
  check actual CPU and measured misses instead of assuming they are zero.
- **Flash and RAM:** `idf.py size`.

Measurements start in the physical switch ISR. Use real switch observations for timing evidence.

## Host protocol

The laptop and the station exchange COBS-framed messages with a CRC-16, the same
framing as the L15 lab. The host sends commands (reconcile, start checkout,
start return, finish session and get status).
The station ACKs decoded commands, sends loan events and publishes full status
snapshots on changes and nominally every second.
Lost ACKs are retried with the same sequence number. The most recent forwarded
command is cached by transport, sequence, type and payload; matching retries
receive the cached result. This is not a permanent exactly-once guarantee.
The station is designed to keep working with no host connected.

The message table and byte layout are in [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

## TA dashboard (Stage 5)

The dashboard is what a TA uses at the desk. It runs on the laptop and talks to
the station over the same USB serial or optional TCP link as the CLI agent.

```sh
pip install -r host/requirements.txt
python3 host/app.py PORT      # PORT as for the agent
```

Then open <http://localhost:8000>. Enter the student’s name and ID to register or select them. The
loan database is `host/labdock.db` (change it with `--db`; it is ignored by Git).
Use one control client at a time; close the CLI agent, measurement runner and
`idf.py monitor` first.

**Using it**

1. After the station starts, put all four items in the holder and press
   **Reconcile** in the banner.
2. Find or register the student, check their ID card, and press **Check out**.
   The student lifts what they need; each item lifted becomes a loan under their name.
   Press **Finish session**.
3. For a return, select the student and press **Return items**. The student puts
   items into any empty bay of the right type. Press **Finish session**.
4. A **Check equipment** banner gives recovery instructions based on current bays and active loans.
   Follow them, then press **Clear fault**. Borrowed items can remain out; loan records and due times stay intact.
5. **Settings** sets the loan length for new loans.

**How it works**

| Part | File | Role |
| --- | --- | --- |
| Web server | `host/app.py` | FastAPI app run by Uvicorn. Owns the serial port and the database. JSON commands in, live updates out over a WebSocket |
| Page | `host/static/` | Plain HTML, CSS and JavaScript; no build step |
| Records | `host/database.py` | SQLite: students, sessions, loans, event log |
| Link | `host/serial_client.py` | Framing, ACK retries and reconnects (shared with `agent.py`) |
| Codec | `host/protocol.py` | Message layouts (shared with `agent.py`) |

- **The station is the source of truth.** Checkout/return events normally drive
  loan records; fresh STATUS can reconcile missed events and current loans. A session is marked open only after an `OK` ACK. With no ACK the
  dashboard says "result unknown" and settles it from the next STATUS.
- **Disconnects.** The station keeps lending and timing while the laptop is away.
  On reconnect, every STATUS is compared with the database: loans taken or
  returned meanwhile are recovered and noted in the activity log.
- **Station restarts.** The controller waits for a complete database recovery snapshot.
  Confirmed loans resume with their original deadlines; inventory discrepancies
  keep those loans open and require operator attention. Interrupted sessions stay closed.
- **Privacy.** The station only ever sees a borrower number the database hands
  out (1001, 1002, ...), never a name or student number. The server listens on
  127.0.0.1 only. Use fictional students for development and the demo.

## Hardware and configuration

The target is the **original ESP32**. Settings live in
[`firmware/main/config.h`](firmware/main/config.h).

| Connection | GPIO | Current setting |
| --- | --- | --- |
| Green LED | 18 | Enabled |
| Amber LED | 19 | Disabled |
| Red LED | 21 | Disabled |
| Board switches 1–2 | 25, 26 | Simulated |
| Cable switches 1–2 | 13, 16 | Simulated |
| Timing measurement pin | 23 | High from a switch change until the outputs update |

Physical switches use internal pull-ups and active-low logic: LOW means equipment
is present. LEDs use active-high logic. GPIO assignments are provisional; match
these settings to your wiring before enabling physical inputs or additional LEDs.

Enabled LEDs summarise all four bays and loans: green indicates an available item without an
attention flag, amber indicates an active session or loan, and red indicates an
attention flag, pending return, fault or overdue item. Several colours may be active together.

| Setting | Checked-in value | Purpose |
| --- | --- | --- |
| `DEFAULT_LOAN_DURATION_S` | `7200` | Two-hour default for new loans |
| `SESSION_TIMEOUT_S` | `60` | Allow 60 seconds for each checkout or return session |
| `SENSOR_DEBOUNCE_MS` | `30` | Require stable switch readings for 30 ms |
| `STATUS_PERIOD_MS` | `1000` | Send a status snapshot at least this often |

The loan length is only the boot default: the host can change it at any time
(`SET_LOAN_DURATION`, the dashboard's Settings tab or `duration <s>` in the agent),
for new loans only.

All four switches use physical GPIO inputs; all three wired LEDs are enabled.
Reconciliation and sessions are started from the dashboard or host agent.

## Physical checkout and return

Start with all four items in the holder. In the dashboard, reconcile, confirm the
student’s name and ID, then start checkout. Remove equipment only after the
session opens, and finish the session afterward. For a return, identify the same
student, open a return session, put the item into an empty bay of its type and finish.
The CLI provides equivalent `reconcile`, `checkout <borrower>`, `return <borrower>`
and `finish` commands. Move the physical items yourself after opening each session.

## Build and run

Use **ESP-IDF 6.1** with its ESP32 toolchain. Activate the SDK environment before
running the commands below. On the existing macOS development installation:

```sh
source ~/.espressif/tools/activate_idf_v6.1.sh
```

Other installations may use the SDK's `export.sh`. Confirm the active version:

```sh
idf.py --version
```

From the repository root, build the firmware:

```sh
cd firmware
idf.py build
```

Connect the ESP32 and replace `PORT` with its serial port to flash it:

```sh
idf.py -p PORT flash
```

Generated binaries and reports are written to `firmware/build/`, which is
ignored by Git. Once the protocol starts, the firmware switches ESP-IDF logging
off, because the log shares UART0 with the protocol frames. `idf.py monitor` only
shows the boot messages. Close it before starting the host agent, because only
one program can open the port.

Run the host agent from the repository root (Python 3, pyserial):

```sh
pip install -r host/requirements.txt
python3 host/agent.py PORT
```

Type `help` at the prompt for the command list. `PORT` can also be a pyserial
URL such as `socket://ESP32-IP:5555` when Wi-Fi is enabled.

## Stage 7: optional Wi-Fi

The same host protocol can run over Wi-Fi TCP (port 5555), with USB as the
default/fallback and the existing FreeRTOS core split preserved. Follow
[Stage 7 setup and verification](docs/STAGE7.md) for private credential
configuration, reconnect behaviour and hardware acceptance tests.

## Stage 8: timing and evidence collection

Use the standalone `host/measure.py` runner over USB or Wi-Fi for physical checkout/return cycles, CPU and network stress, and offline observation.
It produces raw CSVs, a JSON summary and an SVG chart of real observed samples.
See [Stage 8 procedures and interpretation](docs/STAGE8.md) for commands, hardware
setup, coverage limitations and manual acceptance tests.

## Native tests

The loan-manager tests run without an ESP32 or ESP-IDF. From the repository root,
use a C11 compiler:

```sh
mkdir -p build/native
cc -std=c11 -Wall -Wextra -Werror -pedantic \
  -Ifirmware/main firmware/main/loan_manager.c tests/test_loan_manager.c \
  -o build/native/test_loan_manager
./build/native/test_loan_manager
```

For the CI test routine with sanitizers and coverage instrumentation, use Linux
with GCC:

```sh
bash scripts/test-native.sh
```

That script writes test results and coverage data to `build_ci/native/`. It
also runs the protocol tests (`tests/test_proto.c`), the host codec test
(`python3 host/test_codec.py`), which checks the same encoded frame byte for byte,
and the loan database test (`python3 host/test_database.py`).
Tests cover startup reconciliation, four simultaneous loans, different-slot returns,
borrower/type isolation, independent deadlines, pending-return retries across
borrowers and bays, session expiry and invalid returns. Native controller tests
also check queued on-time returns and movement between bays in one snapshot.
Diagnostics regressions cover overlapping edges, bounce expiry and uptime wrap.
Database regressions cover partially upgraded schemas and delayed event replay.
These checks do not validate physical GPIO operation or real-time scheduling
on the device.

## Continuous integration

GitHub Actions runs on **pull requests and updates to open pull requests**, with
manual workflow dispatch also available. Standalone pushes do not trigger CI.

| Workflow | Checks and outputs |
| --- | --- |
| [Firmware CI](.github/workflows/firmware-ci.yml) | Physical USB and Wi-Fi configuration builds using `espressif/idf:v6.1`; firmware binaries and memory reports |
| [Code quality](.github/workflows/quality.yml) | Native tests, ASan/UBSan, loan-manager coverage, Cppcheck and an advisory clang-format 18 check |

Both firmware builds use real switch inputs, all three wired LEDs and the
standard two-hour default. The Wi-Fi job adds dummy credentials in its disposable checkout only. Download
artifacts from the workflow run's **Artifacts** section for 14 days. Flashing remains manual.

See [`docs/CI.md`](docs/CI.md) for coverage reports, local quality checks,
artifact details and suggested branch protection settings.

## Repository layout

```text
firmware/
  CMakeLists.txt           ESP-IDF project definition
  sdkconfig               Checked-in SDK configuration
  main/
    main.c                Hardware, queue and task startup
    config.h              GPIO, timing and task settings
    hardware.c/.h         Physical GPIO inputs and LED outputs
    sensor.c/.h           Sensor task and physical switch debounce
    controller.c/.h       Station state ownership and local outputs
    event_buffer.c/.h     Portable ring of recent events for replay
    diagnostics.c/.h      Latency, CPU and stack figures; CPU-load measurement task
    communication.c/.h    USB/TCP owner: host commands in, ACKs/events/status out
    wifi_transport.c/.h   Optional Wi-Fi nonblocking TCP transport
    secrets.example.h     Copy to ignored secrets.h for private test Wi-Fi
    proto.c/.h            Portable framing, CRC and message packing
    loan_manager.c/.h     Portable loan state machine
    messages.h            Queue messages and station snapshots
host/
  app.py                  TA dashboard server (FastAPI + Uvicorn)
  static/                 Dashboard page: index.html, style.css, app.js
  database.py             SQLite loan records
  serial_client.py        Serial link: framing, ACK retries, reconnects
  protocol.py             Message codec shared by the agent and the dashboard
  agent.py                Laptop command line client (pyserial)
  test_codec.py           Codec test, no pyserial needed
  test_database.py        Loan database test, no hardware needed
  measure.py              Stage 8 guided/automated measurements
  test_measure.py         Measurement collector regression tests
scripts/                  CI, native tests and source packaging
tests/                    Native loan-manager, protocol and controller tests
docs/                     Design, hardware, protocol, testing and submission
.github/workflows/        GitHub Actions workflows
.clang-format             C formatting configuration
```

## Current limits and next steps

The station restores loans already saved in the dashboard database after restart.
It does not yet journal loans/events in ESP32 NVS: unsaved events during a power
failure cannot be reconstructed from quantities alone. The station cannot identify students: the TA checks ID at the desk.
Optional Wi-Fi TCP is implemented; OTA, MQTT/cloud reporting and production-grade
authentication are out of scope. Hardware behaviour and timing still need validation
on the connected station; build results alone do not establish real-time deadlines.

Keep this README aligned with changes to behaviour, wiring, configuration and
build/test commands. Detailed CI procedures belong in `docs/CI.md`; update both
when a change affects the development workflow.

For startup gates, deadlines, retry handling and durability limits, see
[docs/RECOVERY.md](docs/RECOVERY.md).

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.

## Submission

After reviewing the final commit and collecting evidence, follow
[docs/SUBMISSION.md](docs/SUBMISSION.md). Run
`python3 scripts/package-submission.py --out submission/final`
from a clean committed checkout to create separate embedded and host source ZIPs.

### Protocol/database compatibility

Protocol version 4 adds atomic SQLite-backed restart recovery and its STATUS
confirmation token to the boot IDs, event replay numbers and captured loan deadlines. Update and flash firmware together with the host. Existing SQLite databases
are upgraded in place; legacy boots that cannot be identified retain outstanding
loans as unknown for manual checking. Early events wait for a matching STATUS,
and active loan deadlines follow station snapshots rather than the current
new-loan duration setting.
