# Hardware bring-up — FireBeetle ESP32

The table gives **GPIO numbers**, not physical header pin positions. Match
the exact FireBeetle board's silk screen and pinout against config.h before
connecting. No final wiring or physical timing verification is claimed.

| Part | GPIO | Wiring / interpretation |
| --- | ---: | --- |
| B01 board bay | 25 | Switch NO → GPIO, COM → GND |
| B02 board bay | 26 | Switch NO → GPIO, COM → GND |
| C01 cable bay | 13 | Switch NO → GPIO, COM → GND |
| C02 cable bay | 16 | Switch NO → GPIO, COM → GND |
| Green LED | 18 | GPIO → current-limiting resistor → LED anode; cathode → GND |
| Amber LED | 19 | Same individual resistor and LED connection |
| Red LED | 21 | Same individual resistor and LED connection |
| Timing probe | 23 | Logic analyser input only, common ground |

Use one resistor per LED (the team's earlier 1 kΩ test resistor is a
conservative starting point; verify visibility and LED suitability).
Disconnect USB power when changing connections. Use 3.3 V-compatible test
equipment, a shared ground and no external voltage on switch inputs.
For each SPDT switch use COM and NO only, leaving NC disconnected. Place
the mechanical lever so insertion presses it fully, and removal releases
it. Internal pull-ups give HIGH when open/empty and LOW when pressed/present.
Check actual COM/NO continuity with an unpowered switch before wiring.

```text
 One of four inputs:       One of three outputs:
 GPIO25 ── NO              GPIO18 ── resistor ── |>| ── GND
           switch                                LED
 GND ───── COM
 NC not connected
```

LED outputs are active-high. Green = available equipment; amber = active
session/loan; red = attention, pending return, fault or overdue. Multiple
colours can be lit together. LEDs summarize the station, not individual bays.

## Before enabling physical mode

- [ ] Verify actual board variant, GPIO labels, GND and individual resistor wiring.
- [ ] Individually test all LEDs and active-low switches.
- [ ] Check the empty/present readings are correct for all four bay positions.
- [ ] Check mechanical bounce and that an item cannot rest halfway on a lever.
- [ ] Confirm all equipment is present and the holder/operator records agree.

The checked-in defaults are simulated sensors, green LED enabled and amber/red
disabled; short demo loans and fault injection are enabled. These are not a
claim that the final hardware is connected. Edit config.h only after verification:
set SIMULATE_SENSORS to 0, enable only the wired LEDs, choose the desired
short demo duration or normal two-hour default. Disable FAULT_INJECTION
for normal use outside the controlled watchdog test. Build and flash again.
For Wi-Fi follow [STAGE7.md](STAGE7.md); for timing use [STAGE8.md](STAGE8.md).

Record actual pin assignments, tested components, photos and results in the
final evidence; if any GPIO changes, update config.h and this wiring table.
