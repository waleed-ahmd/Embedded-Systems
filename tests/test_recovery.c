/* Restart recovery: validate a complete snapshot before changing live loans. */
#include "loan_manager.h"
#include "proto.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define SEC 1000000LL

static loan_station_t waiting(unsigned mask)
{
    loan_station_t s = {.loan_duration_s = 7200, .recovery_pending = true};
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        station_presence(&s, (item_id_t)i, (mask & (1U << i)) != 0, SEC, 7200);
    }
    return s;
}

static recovery_snapshot_t one(void)
{
    recovery_snapshot_t snapshot = {.boot_id = 123, .id = 9, .reference_ms = 1000, .count = 1};
    snapshot.loans[0] = (recovery_loan_t){.loan_id = 7, .borrower_id = 1001,
                                         .type = EQUIPMENT_BOARD, .remaining_ms = 5000};
    return snapshot;
}

int main(void)
{
    loan_station_t s = waiting(14);
    loan_event_t event;
    recovery_snapshot_t snapshot = one();
    assert(station_reconcile(&s, SEC, &event) == RESULT_NOT_READY);
    assert(session_start(&s, SESSION_CHECKOUT, 1, 1002, 60, SEC, &event) == RESULT_NOT_READY);
    assert(station_clear_fault(&s, SEC, &event) == RESULT_NOT_READY);
    assert(station_available(&s, EQUIPMENT_BOARD) == 0);
    /* Movement while waiting only updates observations; it cannot start or close loans. */
    assert(station_presence(&s, ITEM_C02, false, SEC, 7200).type == EVENT_NONE);
    assert(station_presence(&s, ITEM_C02, true, SEC, 7200).type == EVENT_NONE);
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK);
    assert(event.type == EVENT_RECOVERED && !s.recovery_pending && s.recovery_id == 9);
    assert(s.reconciled && !s.fault && s.session.mode == SESSION_IDLE);
    assert(s.loans[0].deadline_us == 6 * SEC && s.next_loan_id == 7);
    assert(station_available(&s, EQUIPMENT_BOARD) == 1);
    int64_t deadline = s.loans[0].deadline_us;
    assert(station_restore(&s, &snapshot, 3 * SEC, &event) == RESULT_OK);
    assert(event.type == EVENT_NONE && s.loans[0].deadline_us == deadline);
    snapshot.id++;
    assert(station_restore(&s, &snapshot, 3 * SEC, &event) == RESULT_MISMATCH);
    assert(session_start(&s, SESSION_RETURN, 1, 1001, 60, 3 * SEC, &event) == RESULT_OK);
    event = station_presence(&s, ITEM_B01, true, 4 * SEC, 7200);
    assert(event.type == EVENT_RETURN && event.loan_id == 7 && !s.loans[0].active);
    assert(station_restore(&s, &(recovery_snapshot_t){.id = 9}, 5 * SEC, &event) == RESULT_OK);
    assert(!s.loans[0].active); /* a late retry must not resurrect a returned loan */
    assert(session_finish(&s, 1, 5 * SEC, &event) == RESULT_OK);
    assert(session_start(&s, SESSION_CHECKOUT, 2, 1002, 60, 6 * SEC, &event) == RESULT_OK);
    event = station_presence(&s, ITEM_B01, false, 7 * SEC, 7200);
    assert(event.type == EVENT_CHECKOUT && event.loan_id == 8);

    s = waiting(14);
    snapshot = one();
    snapshot.loans[0].remaining_ms = -5000;
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK);
    assert(s.loans[0].overdue && s.loans[0].deadline_us == -4 * SEC);

    s = waiting(15); /* item returned during power loss: retain its loan, flag mismatch */
    snapshot = one();
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK);
    assert(s.fault && s.loans[0].active && !s.recovery_pending);
    station_presence(&s, ITEM_B01, false, 3 * SEC, 7200);
    assert(station_clear_fault(&s, 4 * SEC, &event) == RESULT_OK);
    assert(s.loans[0].active);

    s = waiting(12); /* another board is unaccounted for */
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK && s.fault);
    s = waiting(0);
    snapshot.count = 4;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        snapshot.loans[i] = (recovery_loan_t){.loan_id = (uint32_t)i + 1, .borrower_id = 1001,
                                             .type = equipment_type((item_id_t)i), .remaining_ms = 5000};
    }
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK && !s.fault);

    s = waiting(15);
    snapshot = one();
    snapshot.count = 0;
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_OK);
    assert(!s.reconciled && station_reconcile(&s, 3 * SEC, &event) == RESULT_OK);

    /* Invalid records and stale reference times leave the complete station unchanged. */
    s = waiting(14);
    loan_station_t before = s;
    snapshot = one(); snapshot.count = 2; snapshot.loans[1] = snapshot.loans[0];
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_INVALID);
    assert(memcmp(&s, &before, sizeof s) == 0);
    snapshot = one(); snapshot.loans[0].type = EQUIPMENT_NONE;
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_INVALID);
    snapshot = one(); snapshot.loans[0].remaining_ms = INT64_MIN;
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_INVALID);
    snapshot = one();
    assert(station_restore(&s, &snapshot, 12 * SEC, &event) == RESULT_NOT_READY);
    assert(memcmp(&s, &before, sizeof s) == 0);
    s.data_loss_fault = true;
    assert(station_restore(&s, &snapshot, 2 * SEC, &event) == RESULT_NOT_READY);
    /* Reference age is modular; device uptime wrapping does not extend a deadline. */
    s = waiting(14); snapshot.reference_ms = 0xfffffff0;
    assert(station_restore(&s, &snapshot, (0x100000010LL) * 1000, &event) == RESULT_OK);
    assert(s.loans[0].deadline_us == (0xfffffff0LL + 5000) * 1000);

    msg_t message = {.version = PROTO_VERSION, .type = MSG_RESTORE, .payload_len = 30};
    put_u32(message.payload, 123); put_u32(message.payload + 4, 9);
    put_u32(message.payload + 8, 1000); message.payload[12] = 1;
    put_u32(message.payload + 13, 7); put_u32(message.payload + 17, 1001);
    message.payload[21] = EQUIPMENT_BOARD;
    memset(message.payload + 22, 0xff, 8); /* signed -1 ms */
    proto_cmd_t command;
    assert(proto_parse_command(&message, &command) == ACK_OK);
    assert(command.recovery.boot_id == 123 && command.recovery.id == 9);
    assert(command.recovery.loans[0].remaining_ms == -1);
    message.payload_len--;
    assert(proto_parse_command(&message, &command) == ACK_BAD_VALUE);
    message.payload_len = 30; message.payload[12] = 5;
    assert(proto_parse_command(&message, &command) == ACK_BAD_VALUE);
    puts("PASS: atomic recovery, original deadlines, expired/all-borrowed loans, inventory mismatches, retries and malformed snapshots");
}
