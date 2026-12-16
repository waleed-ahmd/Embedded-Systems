# Stage 8 — real-time evidence collection

Stage 8 implements an automated measurement runner and a repeatable physical test
procedure. It deliberately adds no product features, changes no wire format, and
does not generate example measurement values. A small firmware change makes the
four latency counters a coherent snapshot across cores. Physical results must
be collected on the actual FireBeetle after flashing the current firmware.

The CS4447 specification requires evidence of timing. The roadmap targets a
switch-to-output response of at most 100 ms including debounce and overdue
indication within 100 ms of the loan deadline. Lecture 8 emphasises measuring
rather than assuming schedulability, avoiding excessive debug prints in a task
being measured, and considering interference. All host processing/file writes
are outside the firmware control loop.

## Safety and setup

Use an isolated demonstration station, fictional borrower records only, and the
private Wi-Fi test network. Do not run these tests on a station containing real
loans or while the dashboard/agent owns the same port. The cycle mode uses a
fictional borrower 901 and deliberately opens legitimate checkout/return
sessions. It does not update SQLite. Return all equipment and reconcile the
test station before reconnecting the real dashboard. If interrupted, inspect
the actual state with the agent; don't automatically reset or clear loans.

In firmware/main/config.h verify `SIMULATE_SENSORS`:
- 0 reads real GPIO switches; enable only LEDs actually wired and tested.
- 1 uses the existing SIM_BAY command to exercise the ESP32 firmware's sensing
  and control, but bypasses physical inputs/ISR. Do not describe that as a physical
  switch measurement. Never use --mode physical with this firmware.

The ZIP baseline currently selects simulated sensors, green LED only, test
3-second loans and fault injection. Stage 8 preserves these settings, because
the wiring and real available LEDs have to be confirmed by the team. For the
physical demo with all three LEDs actually connected, enable all three and set
SIMULATE_SENSORS to 0; rebuild and flash.

From the activated ESP-IDF environment:

```sh
cd firmware
idf.py build
idf.py size
idf.py size-components
idf.py -p PORT flash
cd ..
python3 -m pip install -r host/requirements.txt
```

Record the exact Git commit, sdkconfig, hardware/wiring and whether transport
is USB or Wi-Fi. Save genuine size output (e.g. run `mkdir -p ../measurements` and
`idf.py size > ../measurements/size.txt` from firmware/). Do not publish any private credentials
or actual student records. Keep the ESP32 powered during disconnect testing.

## Fast smoke test (simulated build on actual ESP32)

Close the dashboard, change PORT to the real serial port (Mac: usually
/dev/cu.usbserial-..., Windows: COMx). Use a new --out directory per run.

```sh
python3 host/measure.py PORT --mode simulated --condition smoke --bay B01 --cycles 2 --confirm-test-station --out measurements/smoke
```

Four switch timing samples are expected: checkout and return per cycle. The
runner waits for stable bay changes and matching loan state, then requests
the firmware diagnostic snapshot. No synthetic data or test-fixture data are
saved by the runner. It refuses to open test sessions unless the station is
full, idle, loan-free and without faults. A fresh, clean station is reconciled
only after explicit test-station confirmation.

## Physical measurement procedure

With the physical firmware flashed, place all four items in their bays.
For each cycle, the tool opens a checkout session and prompts you to lift the
selected item; then it opens a return session and prompts you to put it back.
Wait for the prompt before every transition; touch only the selected bay.
The individual response time is measured inside the ESP32, not from how long
you take to move the switch. 50 cycles = 100 transitions, and 5 cycles = 10
transitions for a quick demonstration.

```sh
python3 host/measure.py PORT --mode physical --condition normal --bay B01 --cycles 50 --confirm-test-station --out measurements/normal-B01
python3 host/measure.py PORT --mode physical --condition cpu-load --bay B01 --cycles 50 --load --confirm-test-station --out measurements/cpu-B01
python3 host/measure.py socket://ESP32-IP:5555 --mode physical --condition wifi-traffic --bay B01 --cycles 50 --traffic-hz 10 --confirm-test-station --out measurements/wifi-B01
python3 host/measure.py socket://ESP32-IP:5555 --mode physical --condition combined --bay B01 --cycles 50 --traffic-hz 10 --load --confirm-test-station --out measurements/combined-B01
```

Repeat for B02, C01 and C02; select the appropriate actual transport. The
additional GET_STATUS worker targets up to 10 requests/second; the achieved
count is in summary.json and commands.csv. It is repeated communication
activity, not a proof of maximum network saturation. CPU overload uses the
existing priority-2 load task pinned to Core 1. The runner tries to restore
load OFF even if the run aborts. If that fails, use agent.py load off before
testing again.

For genuine overdue decision timing, use the existing short test loan
duration (1–15 seconds), e.g. the default 3-second demo:

```sh
python3 host/measure.py PORT --mode physical --condition overdue --bay B01 --cycles 3 --overdue --confirm-test-station --out measurements/overdue-B01
```

This waits for each loan's overdue state before returning it. The event's
device timestamp minus its captured loan deadline yields controller
decision lateness in milliseconds. This is NOT a direct measurement of
the red LED output pin. Verify the red LED is wired and visibly activates;
use independent timing instrumentation for the actual output deadline.

## Offline recovery and observation

Observer mode does not start sessions or simulate switches. You can observe an
existing demonstration loan. First use the agent to make a test loan whose
duration is long enough to switch to the observer and disconnect Wi-Fi
(e.g. 30 seconds; use the existing duration command). Close the agent.
Start the observer while the loan is still active:

```sh
python3 host/measure.py socket://ESP32-IP:5555 --mode observe --condition wifi-loss --seconds 60 --out measurements/wifi-loss
```

After the observer receives its baseline, switch off the access point long
enough for the loan to become overdue. Keep the board powered, observe the
LED locally, then restore Wi-Fi within the run window. The host reopens the
TCP link, requests missed event batches from the existing 128-entry ring and
deduplicates replayed events by boot ID and event number. Compare event
timestamps and boot ID, not laptop receipt times. If DHCP changes the
address, the run may be incomplete; use the new address for a new run.
A reset ends the run rather than mixing boot-relative timestamps. If no
final STATUS is recovered, the run remains incomplete.

## Raw evidence

Each run creates a fresh directory, never overwriting an earlier run:

| File | Meaning |
| --- | --- |
| metadata.json | UTC start, operator-declared mode, condition and target |
| diagnostics.csv | Original firmware counters, interval differences, CPU and stack |
| latency.csv | Only isolated, individually identifiable completed timing samples |
| events.csv | Unique live/replayed device events, device timestamp, loan deadline |
| commands.csv | Host command round-trip time including queueing, retries and ACK |
| status.csv | Boot ID, bay mask, controller health, event history boundaries |
| link.csv | Connection transitions / host messages |
| summary.json | Coverage, min/mean/max, nearest-rank p95/p99, misses, event gaps |
| latency.svg | Plot of observed individual samples and 100 ms target |

The plot is generated from measured rows only. A missing measurement is not
filled in. The first diagnostic poll establishes a baseline; its CPU
percentages are excluded. Counters are boot-cumulative; interval differences
are run-specific; max_since_boot_us is **not** a per-run maximum.
If multiple completed measurements occur between diagnostic polls, only
their aggregate sample/miss counts are available. The runner records all
of them as unobserved individual samples instead of inventing a distribution.
Only intervals with exactly one new sample contribute to the chart/percentiles.
No samples or incomplete sample coverage means an inconclusive timing result.
A failing sample dominates even if other data are incomplete. In cycle mode
a missing expected sample or deadline miss yields a nonzero exit code.
Observer mode can legitimately have no switch samples (e.g. overdue-only).

Stack free is the observed task high-water mark in ESP-IDF bytes; CPU is
percent of one core over intervals between DIAG requests. Report the first
baseline as excluded, the configured task stacks and the minimum free values;
the summary mean is unweighted over intervals, not a whole-run utilisation
guarantee. System and Wi-Fi tasks are not all represented by these four app
tasks and two idle tasks. The host round-trip time measures communication,
not GPIO response.

The 100 ms switch limit is applied to the firmware's microsecond samples.
The overdue event uses millisecond fields (with 32-bit wrap handled); report
the coarser timestamp resolution. The software edge timestamp begins when
the ISR/simulator marks an edge, not the physical electrical transition.
Multiple simultaneous edges can coalesce. Test one bay at a time; the GPIO23
signal is high while edge processing is outstanding, so also check with a
logic analyser if available. Compare selected switch GPIO to GPIO23 and/or
the applicable LED GPIO using common GND, appropriate 3.3 V instrumentation
and the actual hardware wiring. Do not infer a maximum possible response
time from the measured maximum. Measurement overhead, real wiring, contact
bounce, shared locks and Wi-Fi activity still matter.

## Manual acceptance checks (record measured outcomes, not expected outcomes)

| Scenario | Criterion | Actual evidence |
| --- | --- | --- |
| All four real inputs | 100 ms switch-to-output target, stable readings | Pending |
| CPU overload / Wi-Fi traffic | No measured deadline miss, adequate free stack | Pending |
| Short loan expiry | Decision within 100 ms; independently check physical LED target | Pending |
| Return in another same-type bay | Correct loan returned, no duplicate record | Pending |
| Wrong-type/partial return and unexpected removal | Correct fault/pending behaviour | Pending |
| Switch bouncing | Stable transitions counted once; no false loans | Pending |
| Malformed frames / duplicate commands | Reject invalid or avoid duplicate effect | Pending |
| Wi-Fi off / on with active loan | Same boot, overdue locally, recover events | Pending |
| USB fallback after TCP closure | Fresh status and working command | Pending |
| Watchdog test (test station only) | New boot ID/reset reason, safe reconciliation | Pending |
| Flash/RAM/stack/CPU | idf.py size, DIAG stack/interval CPU, and separate `runtime cpu-runtime.txt` capture from vTaskGetRunTimeStats() | Pending |

For the watchdog, use the existing agent's `hang controller` on an isolated
station with no active loans and FAULT_INJECTION enabled; inspect the new
boot ID, reset reason and reconciliation status after reset. Do not run
during an active measurement run except as a separately documented fault
test; a forced reset is not a switch latency observation.

The native regression suite now checks the collector with deterministic fake
inputs as software test fixtures. It does not generate or represent real
hardware evidence. For Stage 9, copy only reviewed real result files into the
submission; measurements/ is ignored to prevent accidental commits. If time
is limited, prioritise a smaller honest sample on each real switch over
large simulated datasets or fabricated results.
