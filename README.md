# LabDock RT

LabDock RT is an ESP32 equipment loan station built in C with ESP-IDF and
FreeRTOS. It monitors three board bays and three cable bays. Physical
occupancy and borrower loans are separate records. Stage 4 adds the laptop link:
a Python host agent sends commands over USB serial and gets ACKs, loan events and
status snapshots back.

## How it works

1. On startup, switches establish physical occupancy. The operator must verify
   host records and reconcile the station before use. Current reconciliation
   requires all six slots present and no active RAM loans.
2. A checkout session identifies one borrower using a nonzero numeric borrower
   reference. No slot or equipment type is selected in advance.
3. Each stable removal during the session creates a separate loan with its own
   two-hour deadline. Finishing the session or reaching its 60-second timeout
   does not cancel loans.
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
   Recovery with active loans requires a future operator workflow.
   Students should start the correct session before touching equipment; early
   returns can use the retry flow above. Pending returns and loans remain in RAM
   only, and deadlines continue until a valid return is completed.

Only one checkout or return session may be active at a time. Physical counts
are still reported when a fault occurs; available-to-borrow counts become zero.
The controller assigns debounced observations to sessions, so students should
wait for collection/return confirmation before ending a session. Session IDs must
increase within a boot; loan IDs are allocated by the controller within a boot.
The future host must map a stable borrower reference to a student ID across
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
| Communication | Own UART0: decode host commands, send ACKs, events and status frames | 4 |

Sensor readings, commands, acknowledgements and loan events use separate FIFO
queues. Status uses a single-entry queue containing the latest snapshot. Sequence
numbers expose missed sensor readings, and a counter records dropped events or
reading gaps. The event queue is not a persistent audit log.

The loan manager has no ESP-IDF or FreeRTOS dependencies. The controller supplies
monotonic timestamps in microseconds, allowing the same logic to run in native
unit tests. The protocol code (`proto.c`) is pure C too.

## Host protocol

The laptop and the station exchange COBS-framed messages with a CRC-16, the same
framing as the L15 lab. The host sends commands (reconcile, start checkout,
start return, finish session, get status, and `SIM_BAY` on simulated builds).
The station ACKs every command, sends a loan event as each one happens, and
sends a full status snapshot whenever it changes and at least once a second.
Lost ACKs are retried with the same sequence number, and the station never
applies the same command twice. The station keeps working with no host
connected. A host that connects or reconnects gets a full snapshot within a second.

The message table and byte layout are in [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

## Hardware and configuration

The target is the **original ESP32**. Settings live in
[`firmware/main/config.h`](firmware/main/config.h).

| Connection | GPIO | Current setting |
| --- | --- | --- |
| Green LED | 18 | Enabled |
| Amber LED | 19 | Disabled |
| Red LED | 21 | Disabled |
| Board switches 1–3 | 25, 26, 27 | Simulated |
| Cable switches 1–3 | 13, 16, 17 | Simulated |
| Timing measurement pin | 23 | Reserved for future use |

Physical switches use internal pull-ups and active-low logic: LOW means equipment
is present. LEDs use active-high logic. GPIO assignments are provisional; match
these settings to your wiring before enabling physical inputs or additional LEDs.

Enabled LEDs summarise all six bays and loans: green indicates an available item without an
attention flag, amber indicates an active session or loan, and red indicates an
attention flag, pending return, fault or overdue item. Several colours may be active together.

| Setting | Checked-in value | Purpose |
| --- | --- | --- |
| `SIMULATE_SENSORS` | `1` | Bays start full and change only on host `sim` commands |
| `DEMO_SHORT_LOANS` | `1` | Use 3-second loans instead of the standard 2 hours |
| `SESSION_TIMEOUT_S` | `60` | Allow 60 seconds for each checkout or return session |
| `SENSOR_DEBOUNCE_MS` | `30` | Require stable switch readings for 30 ms |
| `STATUS_PERIOD_MS` | `1000` | Send a status snapshot at least this often |

For physical operation, set `SIMULATE_SENSORS` and `DEMO_SHORT_LOANS` to 0 and
enable only the LEDs actually connected. Reconciliation and sessions are
started from the host agent.

## Demonstration sequence

Flash a simulated build, start the host agent and type `demo`. Each step prints
the session, checkout and return events as the station reports them. Both
borrowers should finish with no outstanding loans and 3/3 boards and cables
available (`status`). With short loans, a slow step can show overdue events,
which is expected.

You can also drive it by hand:

```text
> reconcile
> checkout 101
> sim B01 out
> finish
> return 101
> sim B02 in
> finish
> status
```

With physical switches, begin with all six pressed and do the lifts and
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
URL such as `socket://localhost:5555`, which is how the firmware was tested in
QEMU without a board.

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
also runs the protocol tests (`tests/test_proto.c`) and the host codec test
(`python3 host/test_codec.py`), which check the same encoded frame byte for byte.
Tests cover startup reconciliation, six simultaneous loans, different-slot returns,
borrower/type isolation, independent deadlines, pending-return retries across
borrowers and bays, session expiry and invalid returns. Native controller tests
also check queued on-time returns and movement between bays in one snapshot.
These checks do not validate physical GPIO operation or real-time scheduling
on the device.

## Continuous integration

GitHub Actions runs on **pull requests and updates to open pull requests**, with
manual workflow dispatch also available. Standalone pushes do not trigger CI.

| Workflow | Checks and outputs |
| --- | --- |
| [Firmware CI](.github/workflows/firmware-ci.yml) | Simulated and physical configuration builds using `espressif/idf:v6.1`; firmware binaries and memory reports |
| [Code quality](.github/workflows/quality.yml) | Native tests, ASan/UBSan, loan-manager coverage, Cppcheck and an advisory clang-format 18 check |

CI changes configuration only in its disposable checkout. Physical builds use
standard loan durations and real switch inputs; both build modes
enable all LED code paths. Artifacts are available from the workflow run's
**Artifacts** section for 14 days. Flashing remains manual.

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
    communication.c/.h    UART0 owner: host commands in, ACKs/events/status out
    proto.c/.h            Portable framing, CRC and message packing
    loan_manager.c/.h     Portable loan state machine
    messages.h            Queue messages and station snapshots
host/
  agent.py                Laptop command line client (pyserial)
  test_codec.py           Codec test, no pyserial needed
scripts/                  CI configuration and native test helpers
tests/                    Native loan-manager, protocol and controller tests
docs/                     CI and protocol documentation
.github/workflows/        GitHub Actions workflows
.clang-format             C formatting configuration
```

## Current limits and next steps

Loan records are held in RAM and require reconciliation after restart. A fault
with active loans cannot yet be cleared without a proper operator recovery flow.
Student
identification, a persistent loan database and dashboard (Stage 5), Wi-Fi and
OTA updates are not implemented. Hardware behaviour and timing still need validation
on the connected station; build results alone do not establish real-time deadlines.

Keep this README aligned with changes to behaviour, wiring, configuration and
build/test commands. Detailed CI procedures belong in `docs/CI.md`; update both
when a change affects the development workflow.

## License

See [LICENSE](LICENSE) for the GNU General Public License, version 3.
