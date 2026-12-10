#include "loan_manager.h"
#include <assert.h>
#include <stdio.h>

/* Convert test seconds to the monotonic microseconds used by the firmware. */
#define SECONDS(x) ((int64_t)(x) * 1000000LL)

int main(void)
{
    equipment_item_t board = {0};
    equipment_item_t cable = {0};
    loan_event_t e;

    /* Boot requires reconciliation before either item can be reserved. */
    loan_presence(&board, ITEM_BOARD, true, 0);
    loan_presence(&cable, ITEM_CABLE, true, 0);
    assert(board.attention_required);
    assert(loan_reconcile(&board, ITEM_BOARD, 0, &e) == RESULT_OK);
    assert(loan_reconcile(&cable, ITEM_CABLE, 0, &e) == RESULT_OK);

    /* Reservation does not start the loan timer; physical pickup does. */
    assert(loan_reserve(&board, ITEM_BOARD, 101, 7200, 60, SECONDS(1), &e) == RESULT_OK);
    assert(board.deadline_us == 0 && cable.state == ITEM_AVAILABLE);
    assert(loan_reserve(&board, ITEM_BOARD, 103, 7200, 60, SECONDS(2), &e) == RESULT_NOT_AVAILABLE);
    assert(loan_presence(&board, ITEM_BOARD, false, SECONDS(5)).type == EVENT_CHECKOUT);
    assert(board.deadline_us == SECONDS(7205));
    assert(loan_reserve(&cable, ITEM_CABLE, 102, 7200, 60, SECONDS(6), &e) == RESULT_OK);
    loan_presence(&cable, ITEM_CABLE, false, SECONDS(7));

    /* Each item keeps its own deadline, including the exact expiry boundary. */
    assert(loan_tick(&board, ITEM_BOARD, SECONDS(7205) - 1).type == EVENT_NONE);
    assert(loan_tick(&board, ITEM_BOARD, SECONDS(7205)).type == EVENT_OVERDUE);
    assert(cable.state == ITEM_ON_LOAN);
    e = loan_presence(&board, ITEM_BOARD, true, SECONDS(7206));
    assert(e.type == EVENT_RETURN && e.loan_id == 101 && e.was_overdue);
    assert(board.loan_id == 0 && board.state == ITEM_AVAILABLE && cable.loan_id == 102);
    e = loan_presence(&cable, ITEM_CABLE, true, SECONDS(7206));
    assert(e.type == EVENT_RETURN && !e.was_overdue);

    /* An unused reservation expires; later removal requires operator attention. */
    assert(loan_reserve(&board, ITEM_BOARD, 104, 7200, 60, SECONDS(7300), &e) == RESULT_OK);
    assert(loan_tick(&board, ITEM_BOARD, SECONDS(7360)).type == EVENT_CANCELLED);
    assert(board.state == ITEM_AVAILABLE);
    assert(loan_presence(&board, ITEM_BOARD, false, SECONDS(7361)).type ==
        EVENT_UNEXPECTED_REMOVAL);
    loan_presence(&board, ITEM_BOARD, true, SECONDS(7362));
    assert(board.attention_required && board.state == ITEM_UNAVAILABLE);
    puts("PASS: startup, reservation, independent timers, deadline boundary, "
         "automatic returns, expiry, unexpected removal");
}
