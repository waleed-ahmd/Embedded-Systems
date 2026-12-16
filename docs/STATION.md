# The station: hardware and firmware

This is the box on the bench. It knows which bays have something in them,
keeps the clock on every loan, and drives three LEDs on the front. It does all of
that on its own. The laptop is useful, but the station never waits for it.

## The box

The holder is a plywood case split into a 2 × 3 grid by chipboard dividers,
glued together.

- **Four bays** (the outer compartments) hold the equipment: two for boards
  (B01, B02) and two for cables (C01, C02).
- **The middle back compartment** holds a battery pack, so the station keeps
  running when nothing is plugged in.
- **The middle front compartment** holds the FireBeetle ESP32 on a breadboard.
  Three LEDs (green, amber, red) sit in holes drilled through the front wall so
  you can see them from outside.

Each bay has a microswitch glued to the floor with a cardboard platform resting
on its lever. Cardboard supports on the sides hold the platform level and stop
it dropping too far. Put an item on the platform and its weight presses the
switch. Lift it off and the lever springs back.

## Wiring

| Part | GPIO | How it's connected |
| --- | ---: | --- |
| B01 board bay | 25 | Switch NO → GPIO, COM → GND |
| B02 board bay | 26 | same |
| C01 cable bay | 13 | same |
| C02 cable bay | 16 | same |
| Green LED | 18 | GPIO → 330 Ω → LED → GND |
| Amber LED | 19 | same |
| Red LED | 21 | same |
| Timing pin | 23 | Spare output for a logic analyser |

The switch inputs use the ESP32's internal pull-ups, so an empty bay reads HIGH
and an occupied bay reads LOW. Each LED has its own 330 Ω resistor, which keeps
the current to about 4 mA, well inside what a GPIO pin can supply. All the pin
numbers live in [`firmware/main/config.h`](../firmware/main/config.h).

What the LEDs mean:

- **Green:** at least one item is available to borrow.
- **Amber:** a session is open or something is on loan.
- **Red:** something needs attention: an overdue loan, an item put back without
  a return session, or a fault.

More than one can be on at once.

## What the firmware does

The firmware is C on ESP-IDF and FreeRTOS. It is split into three tasks that
each do one job, plus one test task.

| Task | Priority | Core | Wakes up when | Job |
| --- | ---: | ---: | --- | --- |
| Sensor | 8 | 1 | a switch interrupt fires, or every tick | Debounce the four switches |
| Controller | 6 | 1 | a reading arrives, or every 20 ms | Own the loans, check deadlines, set the LEDs |
| Communication | 4 | 0 | the laptop sends something, or every 20 ms | Talk to the laptop over USB or Wi-Fi |
| Load | 2 | 1 | only when switched on | Burn CPU on purpose to test the others |

**Why these priorities.** The sensor goes highest because it runs most often,
and everything after it depends on its reading. A late reading delays every
decision that follows it. The controller is next because it owns the deadlines
and drives the outputs. Communication is lowest of the three because the laptop
can retry a command, while a missed switch change can't be recovered. The load
task sits under all of them, so when we switch it on the other tasks should
carry on unaffected. That is the point of the test.

**Why two cores.** Sensing and control run on core 1. The laptop link, and
Wi-Fi when it's enabled, run on core 0. Network traffic and serial parsing then
never compete with the control loop for CPU time.

### The interrupt

When a switch changes, a GPIO interrupt fires. The interrupt routine does as
little as possible:

```c
static void IRAM_ATTR switch_isr(void *arg)
{
    diag_edge_mark();                      /* timestamp, timing pin high */
    BaseType_t woken = pdFALSE;
    vTaskNotifyGiveFromISR((TaskHandle_t)arg, &woken);
    if (woken) portYIELD_FROM_ISR();
}
```

It records when the edge happened and wakes the sensor task. Debouncing,
deciding what the change means and talking to anyone else all happen in tasks.
Each switch has to stay stable for 30 ms before the reading counts.

### How the tasks talk

Nothing shares loan data directly. Tasks pass small copied messages through
FreeRTOS queues:

- **Sensor → controller:** debounced bay readings (queue of 32).
- **Communication → controller:** commands from the laptop (queue of 8).
- **Controller → communication:** acknowledgements (8), loan events (64) and the
  latest status snapshot (1, always overwritten with the newest).

Commands go in and status comes back out, so the controller and the comms task
exchange data in both directions. Only the controller changes loan records,
so they need no mutex. If a queue ever fills up, the loss is counted and shown
rather than ignored. A lost sensor reading or event raises a data-loss fault,
and a full command queue makes the station reply BUSY so the laptop retries.

### Loans and the timer

The loan rules live in [`loan_manager.c`](../firmware/main/loan_manager.c), a plain C
state machine with no ESP-IDF code in it, so we can test it on a laptop.

- A checkout session is opened for one student. Every item lifted during that
  session becomes its own loan with its own deadline. The default is two hours,
  and it can be changed from the dashboard.
- A return session closes that student's oldest loan of the matching type. The
  item can go into any empty bay of its type; it doesn't need to go back where
  it came from.
- Deadlines are checked on the station itself. If the laptop is closed, an
  overdue item still turns the red LED on at the right time.
- An item lifted with no session open raises a fault. An item put back with no
  return session is marked "pending" until the student identifies themselves.
  Neither one silently changes somebody's loan.

### Staying up

- **Watchdog.** If the sensor, controller or comms task stalls for 3 seconds,
  the chip resets, and the reset reason is reported to the laptop afterwards.
- **Event history.** The station keeps its last 128 events in a ring buffer. When
  the laptop reconnects, it replays anything it missed.
- **After a reboot.** The station won't lend anything until the laptop has sent
  back the saved loans, which then resume with their original deadlines. See
  [RECOVERY.md](RECOVERY.md).

## Timing

The target is that the LEDs reflect a switch change within **100 ms**, counting
the 30 ms debounce.

We measure it in two ways:

- **On the timing pin.** GPIO 23 goes high inside the interrupt and low once the
  controller has updated the LEDs. A logic analyser on that pin shows the full
  switch-to-output time.
- **In the firmware.** The firmware records each latency itself. `diag` in the
  host agent shows the last value, the worst value, the sample count and how
  many missed 100 ms.

To show that control holds up under pressure, we switch on the load task, which
uses about 90 % of core 1, and repeat the measurement. `runtime` prints CPU use
per task from `vTaskGetRunTimeStats()`. `host/measure.py` runs whole test
sessions and saves CSVs and a chart. The procedure and results are in
[STAGE8.md](STAGE8.md).

## Going deeper

- [ARCHITECTURE.md](ARCHITECTURE.md): the full design: queues, policies, state
- [HARDWARE.md](HARDWARE.md): bring-up checklist for the wiring
- [STAGE7.md](STAGE7.md): running the link over Wi-Fi instead of USB
