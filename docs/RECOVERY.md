# Database recovery after an ESP32 restart

The dashboard's existing SQLite database supplies outstanding loans after an
ESP32 restart. Firmware and host must both use protocol **4**. Continue using the
same `--db` file; switching to an empty database cannot recover old records.

## Normal startup and restart

1. The controller reads the switches but starts with `recovery_pending` set.
   Checkout, return, reconciliation and fault-clearing are blocked until a
   complete recovery snapshot is accepted. No session is resumed automatically.
2. The dashboard detects the new boot ID, closes interrupted host sessions and
   temporarily marks previous outstanding loans unknown. It saves a recovery
   plan in SQLite before transmitting anything.
3. One `RESTORE` frame carries the target boot ID, a persistent random token,
   a recent STATUS uptime reference and up to four loan records. Each record
   includes its loan ID, borrower reference, equipment type and signed remaining
   milliseconds calculated from its **original** database due date.
4. Communication rejects another boot's frame. The controller validates the whole
   snapshot, the input baseline and the reference age (at most ten seconds), then
   applies it in one controller operation. No partial loan list becomes live.
5. STATUS confirms the accepted token. The host reattaches the existing loan rows
   to the new boot, retaining student identity, checkout time and original due date.
   Event replay follows confirmation; it cannot prematurely close the old rows.

A dropped reply, reconnect or host restart reuses the saved token. An already
accepted token returns success without applying the snapshot again, extending
any deadline or resurrecting a loan returned since recovery. Retries recalculate
remaining time from the saved due dates. Expired loans remain overdue. The laptop
clock and saved timestamps must be correct; invalid or ambiguous records leave
recovery blocked with an explanation on the dashboard.

New loan deadlines retain millisecond precision in SQLite. Older whole-second
timestamps remain readable, but their previously discarded fractions cannot be recovered.

With no outstanding database loans, the host sends an explicit empty snapshot.
It releases the recovery gate but does **not** reconcile inventory automatically:
put all four items in the holder, check records and reconcile as before. Start the
dashboard before using the standalone agent or measurement runner after a restart;
close it before giving either tool ownership of the transport.

## Inventory differences

Restoring a loan does not imply an unidentified item was returned:

| Physical inventory and saved loans | Result |
| --- | --- |
| One board present, one board loan, both cables present | Resume the saved loan; inventory agrees |
| No equipment present, two board loans and two cable loans | All four loans resume; inventory agrees |
| Both boards present, one board loan | Keep the loan open; extra board needs operator/borrower identification |
| No boards present, one board loan | Keep the loan open; another board is unaccounted for |

For mismatches, the controller retains the loans and raises an ordinary fault.
Follow the dashboard instructions to restore accounted inventory, clear the fault,
then open the student's return session and reinsert their item. Do not clear a
loan merely because a switch is pressed: switches identify occupancy, not borrowers.
Data-loss faults still require operator verification and cannot be bypassed by
this recovery command.

## Durability boundaries

SQLite stores recovery plans transactionally, and database upgrades are automatic.
Do not settle a loan manually while its saved plan is in flight. Back up the
existing database before a release or manual record repair.

This change does **not** add an ESP32 NVS loan/event journal. Events created while
the host is offline, or not saved before sudden power loss, may still be absent
from SQLite. Inventory mismatches require verification; matching quantities alone
cannot prove borrower identity or detect offsetting unrecorded movements. A lost,
incorrect or incomplete database cannot reconstruct unknown borrowers. Keep that
limitation distinct from restoration of loans already recorded durably.

## Verification

`bash scripts/test-native.sh` covers controller startup gating, malformed/stale
snapshots, signed deadlines and clock wrap, atomic application, retry identity,
all-borrowed inventory, mismatches and ordinary return/fault flows. Database tests
cover host restarts before/after device acceptance, token mismatch, bad records,
row identity and original due-date preservation. USB/Wi-Fi builds check firmware
compilation, not physical operation.

On an isolated test station with the same database, borrow an item through the
dashboard, restart the board, and verify recovery preserves the borrower and due
time. Repeat with an expired loan and with an item replaced during downtime;
verify the latter requires identification rather than silently ending the loan.
Keep the raw results and exact firmware commit with the release evidence.
