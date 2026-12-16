# Stage 7 — Wi-Fi and dual-core processing

Stage 7 is optional. The CS4447 specification requires a host interface and local real-time
control, and gives splitting communications and real-time tasks across the ESP32 cores as a
stretch goal. USB already satisfies the host-interface requirement. This extension adds
wireless transport without changing the state machine, queues, database schema, GPIO
assignments or protocol version.

## Architecture

```text
Core 1                                    Core 0
GPIO ISR -> sensor (8) -> controller (6)   communication (4) <-> USB UART or TCP
                              ^     |         ^      |
                              |     +---------+      |
                              +----------------------+
           load (2)              existing command / status / ACK / event queues
```

All priorities and the original core assignments are unchanged. The firmware now checks
that two cores are enabled and verifies the affinity reported for each application task
after creating it with `xTaskCreatePinnedToCore`. Wi-Fi's internal task was already pinned
to CPU0 by sdkconfig; the lwIP TCP/IP task is now pinned there too. Core 1 still owns sensor
processing, the control state, LED output and the optional load task. ESP-IDF event callbacks
only publish atomic link state; the communication task owns the TCP sockets, the wire codec
and the 128-entry event history. It never waits for Wi-Fi association or DHCP.

This is isolation, not a proof of hard real-time guarantees: cores share RAM, the scheduler,
interrupts, locks and the flash/cache subsystem. The timing target must still be measured on
hardware under network and CPU load. Check the stack high-water marks and flash/RAM sizes
after building, particularly with Wi-Fi active (the communication stack is increased from
4096 to 6144 bytes only in the Wi-Fi build).

## USB-only baseline

Without a `firmware/main/secrets.h` file, Wi-Fi initialization is not compiled in. Keep
using the existing serial commands and dashboard setup. No new Python dependencies.

## Enable Wi-Fi

1. Use a private 2.4 GHz WPA2-Personal network (e.g. a test router or compatible hotspot).
   Make sure the laptop and ESP32 can communicate; guest networks/client isolation can
   prevent the connection. Do not use a public campus network or expose TCP port 5555 to the
   internet. There is no application-level login or TLS: Wi-Fi network membership alone
   is not an authorization boundary suitable for deployment.
2. From the repository root, copy the example and edit the two settings:

   ```sh
   cp firmware/main/secrets.example.h firmware/main/secrets.h
   git check-ignore firmware/main/secrets.h
   ```

   Use your own SSID and WPA2 passphrase. The existing `.gitignore` excludes this filename.
   Never force-add it, share a build with real credentials, or publish logs/configuration
   containing your credentials. The password also exists in the compiled firmware binary.
3. Build and flash using the usual ESP-IDF environment:

   ```sh
   cd firmware
   idf.py build
   idf.py size
   idf.py -p PORT flash
   ```

   Inspect the reported app/partition fit and static memory before flashing. The project
   retains its existing partition table. CI has a Wi-Fi compile job using dummy credentials,
   in addition to the existing simulated and physical USB jobs.
4. Find the ESP32's IPv4 address in your test router/hotspot's DHCP client list. USB remains
   usable if the network is unavailable, the password is wrong or the IP address cannot
   be found. Wi-Fi setup does not erase NVS. A local configuration or initialization error
   leaves USB working; Wi-Fi association failures are retried.
5. On the laptop, replace the example IP with the board's assigned IP:

   ```sh
   python3 host/agent.py socket://192.168.1.50:5555
   # Or close the CLI, then:
   python3 host/app.py socket://192.168.1.50:5555 --seed-demo
   ```

   Open the dashboard at http://localhost:8000. Use the same SQLite database as USB operation
   rather than creating a second database. Use fictional student information.

## Transport policy and reconnect

One host controls the station at a time. While a TCP client is connected it owns the wire
link; UART input is drained but ignored and replies go to TCP. Additional TCP clients are
rejected. Close the dashboard/CLI before switching transports. USB resumes when the TCP
session ends; with an abrupt loss TCP keepalive or socket failure may take several seconds
to detect. Unplugging USB may also remove board power: use a USB power source if testing
wireless disconnects without a reset. After a network reconnect DHCP may give a different
address; check the DHCP list and restart the host with the new IP if necessary.

TCP carries the unchanged COBS-delimited, CRC-protected binary protocol (v3). TCP read
boundaries do not imply frame boundaries. Every transport/session change resets the frame
decoder; partial data cannot be joined to a new client. Status is sent immediately on the
change when sensors are ready, and periodically afterwards. The original host requires
fresh STATUS before enabling controls, and a silent TCP link is reopened automatically.
A controller command whose ACK is still pending is not replaced by a second command;
the communication task returns BUSY. ACKs from a previous transport/session are suppressed;
a same-transport retry using the same sequence and type can receive a cached ACK.
As with the original protocol, a timed-out command has an unknown outcome and must be
reconciled from fresh status, not blindly reissued from another host.

Sockets are nonblocking. If the TCP peer cannot accept an entire outgoing frame, the
connection is closed rather than blocking on backpressure or allocating an unbounded
buffer. On reconnect the host requests missing events from the existing event ring and
deduplicates them; RAM history still disappears on reset; older events are overwritten once the ring
capacity is exceeded. The controller does not know which transport is used.

Test/demo features (simulated switches, short loans, explicit load and watchdog fault
injection) retain the existing configuration. Do not leave fault injection enabled on
an untrusted network; use only the private test network for this stage.

## Evidence to collect

The native tests use fake ESP-IDF events and real local TCP sockets to exercise socket
session ownership, disconnect and reconnect. They do not execute the ESP32 radio, RTOS
scheduler or Wi-Fi driver. Use a real FireBeetle ESP32 to confirm the following:

| Test | Expected result |
| --- | --- |
| USB-only build and original demo | Existing checkout/return, overdue, telemetry and diagnostics work |
| Wi-Fi build, router off | Local controller continues; USB works |
| Connect dashboard via TCP | Fresh status, successful checkout, return, ACKs and events |
| Disconnect Wi-Fi during an active loan (keep ESP32 powered) | Controller still enforces the deadline; no reset solely due to lost network |
| Reconnect laptop/board and dashboard | Same boot ID, new fresh status, missed events recovered without duplicate loan records |
| Switch from TCP to USB | Close TCP host; USB regains control and shows fresh status |
| Connect a second TCP client | First client remains the only active TCP host |
| Run diagnostics with load off/on and frequent commands | Record GPIO timing samples, maximum, misses, task CPU usage and free stack |
| Real switches and LEDs | Measure switch-to-output and overdue latency with GPIO23 / logic analyser; target <= 100 ms |

Complete Stage 8 with raw measurements (normal, network load, disconnect and CPU overload)
before claiming the stretch goal or any timing guarantee. If Wi-Fi fails or time is short,
remove secrets.h, rebuild/flash the USB-only version and prioritise the assessed timing
evidence.

ESP-IDF references (not a substitute for the lecture slides):
- Wi-Fi driver event handling: https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/wifi-driver/overview.html
- Socket API: https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-guides/lwip.html
- FreeRTOS affinity: https://docs.espressif.com/projects/esp-idf/en/stable/esp32/api-reference/system/freertos_additions.html
