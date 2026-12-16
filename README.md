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

1. On startup, switches establish physical occupancy. The operator must verify
   host records and reconcile the station before use. Current reconciliation
   requires all four slots present and no active RAM loans.
2. A checkout session identifies one borrower using a nonzero numeric borrower
   reference. No slot or equipment type is selected in advance.
3. Each stable removal during the session creates a separate loan with its own
   deadline based on the configured loan duration (two hours in normal operation;
   three seconds in the checked-in demo configuration). Finishing the session or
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
   returns can use the retry flow above. Pending returns and loans remain in RAM
   only, and deadlines continue until a valid return is completed.

Only one checkout or return session may be active at a time. Physical counts
are still reported when a fault occurs; available-to-borrow counts become zero.
The controller assigns debounced observations to sessions, so students should
wait for collection/return confirmation before ending a session. Session IDs must
increase within a boot; loan IDs are allocated by the controller within a boot.
The host database maps a stable borrower reference to a student ID across
sessions. The switches cannot authenticate a student or verify equipment identity.

The host agent's `demo` command uses fictional borrowers 101 and 102. It
reconciles an initially full station, collects one board and one cable for each
borrower, then returns them into the other borrower's original bays. It waits
for successful command acknowledgements and observed loan counts.

## Firmware architecture

The controller is the sole owner of the station's loan records. Tasks exchange
copied messages through FreeRTOS queues rather than sharing mutable loan state.

| Task | Responsibility | Priority |
| --- | --- | --- |
| Sensor | Debounce physical or simulated switches; publish sequenced readings | 8 |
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
The history is in RAM: a reset clears it, and the dashboard then marks open loans **Needs checking**.

To show watchdog recovery, type `hang controller` (or `sensor`, `comm`) in the host
agent. The board resets about 3 seconds later. `diag` then shows the reset reason,
and the station waits for `reconcile` again.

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

In a simulated build the measurement starts when the `sim` command is applied
instead of at a switch interrupt. Quote interview figures from real switches.

## Host protocol

The laptop and the station exchange COBS-framed messages with a CRC-16, the same
framing as the L15 lab. The host sends commands (reconcile, start checkout,
start return, finish session, get status, and `SIM_BAY` on simulated builds).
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
python3 host/app.py PORT --seed-demo      # PORT as for the agent
```

Then open <http://localhost:8000>. `--seed-demo` adds four fictional students. The
loan database is `host/labdock.db` (change it with `--db`; it is ignored by Git).
Use one control client at a time; close the CLI agent, measurement runner and
`idf.py monitor` first.

**Using it**

1. After the station starts, put all four items in the holder and press
   **Reconcile** in the banner.
2. Find or register the student, check their ID card, and press **Start checkout**.
   The student lifts what they need; each item lifted becomes a loan under their name.
   Press **Finish session**.
3. For a return, select the student and press **Start return**. The student puts
   items into any empty bay of the right type. Press **Finish session**.
4. A **Check the holder** banner means something moved unexpectedly. It names the
   bay. Put the holder right, then press **I've checked it: clear fault**. The
   station refuses if items are still missing or extra; loans and due times are
   never changed.
5. **Settings** sets the loan length for new loans, and has simulator buttons for
   simulated builds.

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
- **Station restarts.** Loans live only in the station's RAM. When the station
  reboots (a new boot ID arrives), open loans from before become **Needs checking**,
  and the TA settles each one by hand after checking the holder.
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
| `SIMULATE_SENSORS` | `1` | Bays start full and change only on host `sim` commands |
| `DEMO_SHORT_LOANS` | `1` | Use 3-second loans instead of the standard 2 hours |
| `SESSION_TIMEOUT_S` | `60` | Allow 60 seconds for each checkout or return session |
| `SENSOR_DEBOUNCE_MS` | `30` | Require stable switch readings for 30 ms |
| `STATUS_PERIOD_MS` | `1000` | Send a status snapshot at least this often |

The loan length is only the boot default: the host can change it at any time
(`SET_LOAN_DURATION`, the dashboard's Settings tab or `duration <s>` in the agent),
for new loans only.

For physical operation set `SIMULATE_SENSORS` to 0 and enable only the LEDs
actually connected. Set `DEMO_SHORT_LOANS` to 0 for normal operation; a short
duration is useful in an isolated interview demo. Reconciliation and sessions are
started from the host agent.

## Demonstration sequence

Flash a simulated build, start the host agent and type `demo`. Each step prints
the session, checkout and return events as the station reports them. Both
borrowers should finish with no outstanding loans and 2/2 boards and cables
available (`status`). With short loans, a slow step can show overdue events,
which is expected.

You can also drive it by hand (wait for the checkout/return EVENT before each
finish command):

```text
> reconcile
> checkout 101
> sim B01 out
> finish
> return 101
> sim B01 in
> finish
> status
```

With physical switches, begin with all four pressed and do the lifts and
returns yourself after each session starts.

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

Use the standalone `host/measure.py` runner over USB or Wi-Fi for physical or
simulated checkout/return cycles, CPU and network stress, and offline observation.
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
| [Firmware CI](.github/workflows/firmware-ci.yml) | Simulated, physical and Wi-Fi configuration builds using `espressif/idf:v6.1`; firmware binaries and memory reports |
| [Code quality](.github/workflows/quality.yml) | Native tests, ASan/UBSan, loan-manager coverage, Cppcheck and an advisory clang-format 18 check |

CI changes configuration only in its disposable checkout. Physical builds use
standard loan durations and real switch inputs; all build modes
enable all LED code paths. The Wi-Fi job uses dummy credentials only. Download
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
    config.h              GPIO, demo, timing and task settings
    hardware.c/.h         GPIO access and simulated presence readings
    sensor.c/.h           Sensor task and physical switch debounce
    controller.c/.h       Station state ownership and local outputs
    event_buffer.c/.h     Portable ring of recent events for replay
    diagnostics.c/.h      Latency, CPU and stack figures; load and hang tests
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

The station holds loans in RAM and requires reconciliation after restart; the
dashboard's database keeps the history and flags loans lost in a restart for the
TA to settle. The station cannot identify students: the TA checks ID at the desk.
Optional Wi-Fi TCP is implemented; OTA, MQTT/cloud reporting and production-grade
authentication are out of scope. Hardware behaviour and timing still need validation
on the connected station; build results alone do not establish real-time deadlines.

Keep this README aligned with changes to behaviour, wiring, configuration and
build/test commands. Detailed CI procedures belong in `docs/CI.md`; update both
when a change affects the development workflow.

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.

## Submission

After reviewing the final commit and collecting evidence, follow
[docs/SUBMISSION.md](docs/SUBMISSION.md). Run
`python3 scripts/package-submission.py --out submission/final`
from a clean committed checkout to create separate embedded and host source ZIPs.

### Protocol/database compatibility

The Stage 6 recovery fixes use protocol version 3 with boot IDs in STATUS and
EVENT, event replay numbers, and captured loan deadlines. Update and flash firmware together with the host. Existing SQLite databases
are upgraded in place; legacy boots that cannot be identified retain outstanding
loans as unknown for manual checking. Early events wait for a matching STATUS,
and active loan deadlines follow station snapshots rather than the current
new-loan duration setting.
