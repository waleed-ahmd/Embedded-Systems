# LabDock RT

A real-time equipment loan station for a teaching lab, built on an ESP32 running
FreeRTOS.

This is our team project for **CS4447 Embedded Real-Time Systems, Block 3.2:
Embedded Systems**, taught by **Mark Burkley**.

## The problem

In our labs, the TA lends out dev boards and cables. Every time, they wrote down
the student's ID, what was taken and when, then crossed it off when it came
back. It was slow, easy to get wrong, and nobody could tell at a glance what was
overdue.

We automated that. Students come to the desk, give their name and student
number once, take what they need from the box, and put it back when they're
done. The station keeps track of what's in it. The laptop keeps track of who
has what. A timer runs on every loan, and the box lights up red when something
is overdue.

## Two parts

**[The station](docs/STATION.md)** is a plywood box with four bays. Each bay has
a microswitch under a platform, so the ESP32 can tell when an item is lifted or
put back. Green, amber and red LEDs on the front show the state at a glance. The
station runs every loan timer itself and keeps working with the laptop
unplugged.

**[The laptop hub](docs/DASHBOARD.md)** is a small web dashboard the TA keeps
open. It stores students and loan history in SQLite, opens checkout and return
sessions, and shows live what's on loan and when it's due. It talks to the
station over USB serial, or Wi-Fi, using a binary protocol we designed.

Start with those two pages; they explain how everything works.

## How it covers the brief

| Requirement | Where |
| --- | --- |
| 3+ tasks at different priorities | Sensor (8), controller (6), communication (4), plus a load-test task (2) |
| ISR that defers work to a task | Switch interrupt timestamps the edge and notifies the sensor task |
| Queues, including two-way exchange | Commands in, ACKs, events and status out, all through FreeRTOS queues |
| Real-time control that never stops | Debounce, deadlines and LEDs run on core 1 regardless of the host |
| Sensor / actuator | Four microswitches in, three LEDs out |
| External interface | COBS + CRC-16 binary protocol over USB serial or Wi-Fi TCP |
| Timing evidence | Timing pin for a logic analyser, built-in latency stats, CPU overload test |
| Stretch goal: core split | Real-time tasks on core 1, comms and Wi-Fi on core 0 |

## Running it

Firmware (ESP-IDF 6.1):

```sh
cd firmware
idf.py build
idf.py -p PORT flash
```

Dashboard:

```sh
pip install -r host/requirements.txt
python3 host/app.py PORT          # then open http://localhost:8000
```

Command-line agent, for `diag`, `runtime` and load tests:

```sh
python3 host/agent.py PORT        # type `help`
```

Tests (loan logic, protocol and host code, no board needed):

```sh
bash scripts/test-native.sh
```

Only one program can hold the serial port at a time, so close `idf.py monitor`
before starting the dashboard or agent.

## Troubleshooting

**`idf.py` not found, or the build fails on version errors.** The ESP-IDF
environment isn't active in this terminal. Run its activate or `export.sh`
script first, for example `source ~/.espressif/tools/activate_idf_v6.1.sh`.
Then check `idf.py --version` reports 6.1.

**I don't know which port to use.** Plug the board in and run `ls /dev/cu.*`
on macOS or `ls /dev/ttyUSB*` on Linux. It's the one that appears when the
board is connected, for example `/dev/cu.usbserial-0001`. If nothing appears,
try a different cable (some are charge-only) and check that the USB-serial
driver is installed.

**"Permission denied" opening the port on Linux.** Add yourself to the
`dialout` group (`sudo usermod -aG dialout $USER`), then log out and back in.

**"Could not open port" or "resource busy".** Another program already has the
port: `idf.py monitor`, the agent, the measurement runner, or a second copy
of the dashboard. Close it and try again.

**`idf.py monitor` shows the boot messages and then goes quiet.** That's
expected. Once the protocol starts, the firmware turns logging off because
logs and protocol frames would share the same UART. Use the dashboard or
`agent.py` instead.

**`ModuleNotFoundError: fastapi` (or `serial`).** Run
`pip install -r host/requirements.txt` with the same Python you use to start
the dashboard.

**The dashboard says the station isn't ready.**
- No STATUS for 3 s: check the cable and port. The dashboard keeps trying to
  reconnect on its own.
- "Reconcile" banner: this appears after a fresh start with no saved loans. Put
  all four items in the box, then press **Reconcile**.
- "Restoring saved loans": the station has rebooted and is waiting for the
  dashboard to send the loans back. Leave the equipment where it is until it
  finishes.

**"Unsupported protocol version" in the log.** The firmware and the host code
come from different commits. Flash the firmware from the same checkout you run
the host from.

**Red LED on and a "Check equipment" banner.** Something moved without a
session, for example an item lifted before checkout was opened. Check the box
against the loan list, then press **Clear fault**.

If the banner says the fault is data loss, Clear fault is refused. Check the
records, then restart the station.

**A bay shows the wrong state, or flickers.**
- Shows full when empty (or the other way round): the switch is probably wired
  to NC instead of NO. Use COM and NO only.
- Flickers: the platform is resting halfway on the lever. Adjust it so an item
  presses the switch fully and lifting it releases the switch fully.

**An LED never lights.** LEDs only work one way round. The longer leg goes
towards the GPIO and resistor, the shorter leg to GND. Check the pin in
`firmware/main/config.h` matches where it's wired.

**The board resets when USB is unplugged.** The battery pack isn't powering it:
check the pack is switched on, charged and connected to the board's power input.
A brown-out reset shows up later as the reset reason in `diag`.

**Wi-Fi doesn't connect.**
- Wi-Fi is only built in when `firmware/main/secrets.h` exists; copy it from
  `secrets.example.h`.
- The ESP32 only sees 2.4 GHz networks.
- Find its IP address in your router's or hotspot's DHCP list, then use
  `socket://IP:5555` as the port. The address can change after a reconnect.
- USB keeps working either way. See [STAGE7.md](docs/STAGE7.md).

## Repository

```text
firmware/main/   ESP32 firmware: tasks, loan state machine, protocol, config.h
host/            Dashboard, command-line agent, measurement runner
tests/           Native C tests and mocked task tests
docs/            Design notes, protocol, wiring, timing procedure
```

More detail: [architecture](docs/ARCHITECTURE.md) · [protocol](docs/PROTOCOL.md) ·
[recovery](docs/RECOVERY.md) · [Wi-Fi](docs/STAGE7.md) ·
[timing measurements](docs/STAGE8.md) · [CI](docs/CI.md) ·
[submission](docs/SUBMISSION.md)

## License

GNU GPL v3. See [LICENSE](LICENSE).
