#include "loan_manager.h"
#include <assert.h>
#include <stdio.h>
#define SEC 1000000LL

static loan_station_t ready(void)
{
    loan_station_t s = {0};
    loan_event_t e;
    assert(station_reconcile(&s, 0, &e) == RESULT_NOT_READY);
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        assert(station_presence(&s, (item_id_t)i, true, 0, 7200).type == EVENT_NONE);
    }
    assert(station_available(&s, EQUIPMENT_BOARD) == 0);
    assert(station_reconcile(&s, 1, &e) == RESULT_OK);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3);
    return s;
}

static void start(loan_station_t *s, session_mode_t mode, unsigned id, unsigned borrower, int64_t t)
{
    loan_event_t e;
    assert(session_start(s, mode, id, borrower, 60, t, &e) == RESULT_OK);
    assert(e.type == EVENT_SESSION_STARTED && e.borrower_id == borrower);
}

static void finish(loan_station_t *s, unsigned id, int64_t t)
{
    loan_event_t e;
    assert(session_finish(s, id, t, &e) == RESULT_OK);
}

static loan_event_t presence(loan_station_t *s, item_id_t slot, bool present, int64_t t)
{
    return station_presence(s, slot, present, t, 7200);
}

static void swapped_returns(void)
{
    loan_station_t s = ready();
    loan_event_t e;
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    assert(session_start(&s, SESSION_CHECKOUT, 2, 102, 60, SEC, &e) == RESULT_NOT_READY);
    assert(presence(&s, ITEM_B01, false, 2 * SEC).loan_id == 1);
    assert(presence(&s, ITEM_C01, false, 3 * SEC).loan_id == 2);
    assert(presence(&s, ITEM_C01, false, 4 * SEC).type == EVENT_NONE);
    assert(session_finish(&s, 99, 5 * SEC, &e) == RESULT_MISMATCH);
    finish(&s, 1, 5 * SEC);
    assert(session_start(&s, SESSION_CHECKOUT, 1, 999, 60, 6 * SEC, &e) == RESULT_INVALID);
    start(&s, SESSION_CHECKOUT, 2, 102, 6 * SEC);
    assert(presence(&s, ITEM_B02, false, 7 * SEC).loan_id == 3);
    assert(presence(&s, ITEM_C02, false, 8 * SEC).loan_id == 4);
    finish(&s, 2, 9 * SEC);
    assert(station_available(&s, EQUIPMENT_BOARD) == 1);
    assert(station_available(&s, EQUIPMENT_CABLE) == 1);
    assert(session_start(&s, SESSION_RETURN, 3, 999, 60, 10 * SEC, &e) == RESULT_MISMATCH);
    start(&s, SESSION_RETURN, 3, 101, 7201 * SEC);
    assert(loan_tick(&s.loans[0], 7202 * SEC - 1).type == EVENT_NONE);
    assert(loan_tick(&s.loans[0], 7202 * SEC).type == EVENT_OVERDUE);
    e = presence(&s, ITEM_B02, true, 7203 * SEC);
    assert(e.type == EVENT_RETURN && e.loan_id == 1 && e.borrower_id == 101 && e.was_overdue);
    assert(s.loans[2].active && s.loans[2].borrower_id == 102);
    e = presence(&s, ITEM_C02, true, 7204 * SEC);
    assert(e.loan_id == 2 && e.borrower_id == 101);
    finish(&s, 3, 7205 * SEC);
    start(&s, SESSION_RETURN, 4, 102, 7206 * SEC);
    assert(presence(&s, ITEM_B01, true, 7207 * SEC).loan_id == 3);
    assert(presence(&s, ITEM_C01, true, 7208 * SEC).loan_id == 4);
    finish(&s, 4, 7209 * SEC);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3);
    assert(station_available(&s, EQUIPMENT_CABLE) == 3);
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        assert(!s.loans[i].active);
    }
}

static void six_and_oldest(void)
{
    loan_station_t s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        assert(presence(&s, (item_id_t)i, false, (2 + i) * SEC).loan_id == (unsigned)i + 1);
    }
    finish(&s, 1, 9 * SEC);
    start(&s, SESSION_RETURN, 2, 101, 10 * SEC);
    assert(presence(&s, ITEM_B03, true, 11 * SEC).loan_id == 1);
    assert(presence(&s, ITEM_C03, true, 12 * SEC).loan_id == 4);
    assert(s.loans[1].active && s.loans[4].active);
    finish(&s, 2, 13 * SEC);
    start(&s, SESSION_CHECKOUT, 3, 102, 14 * SEC);
    assert(presence(&s, ITEM_B03, false, 15 * SEC).loan_id == 7);
}

static void pending_returns(void)
{
    loan_station_t s = ready();
    loan_event_t e;
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    presence(&s, ITEM_C01, false, 3 * SEC);
    finish(&s, 1, 4 * SEC);

    /* Both early returns remain on loan and block new checkouts. */
    assert(presence(&s, ITEM_B02, true, 5 * SEC).type == EVENT_NONE);
    assert(presence(&s, ITEM_B01, true, 5 * SEC).type == EVENT_RETURN_PENDING);
    assert(presence(&s, ITEM_C01, true, 5 * SEC).type == EVENT_RETURN_PENDING);
    assert(!s.fault && s.slots[ITEM_B01].return_pending && s.loans[0].active);
    assert(station_available(&s, EQUIPMENT_BOARD) == 0);
    assert(session_start(&s, SESSION_CHECKOUT, 2, 102, 60, 6 * SEC, &e) == RESULT_NOT_AVAILABLE);
    assert(session_start(&s, SESSION_RETURN, 2, 999, 60, 6 * SEC, &e) == RESULT_MISMATCH);

    start(&s, SESSION_RETURN, 2, 101, 7 * SEC);
    /* Starting a session or repeating the same reading must not close loans. */
    assert(s.loans[0].active && s.loans[1].active);
    assert(presence(&s, ITEM_B01, true, 8 * SEC).type == EVENT_NONE);
    assert(presence(&s, ITEM_B01, false, 9 * SEC).type == EVENT_NONE);
    assert(s.slots[ITEM_B01].return_pending && s.loans[0].active);
    e = presence(&s, ITEM_B01, true, 10 * SEC);
    assert(e.type == EVENT_RETURN && e.borrower_id == 101 && e.loan_id == 1);
    assert(!s.slots[ITEM_B01].return_pending && !s.loans[0].active);

    /* Expiry while retrying preserves the pending item and original deadline. */
    assert(presence(&s, ITEM_C01, false, 11 * SEC).type == EVENT_NONE);
    assert(session_expire(&s, 67 * SEC).type == EVENT_SESSION_EXPIRED);
    assert(presence(&s, ITEM_C01, true, 68 * SEC).type == EVENT_RETURN_PENDING);
    assert(s.loans[1].active && !s.fault);
    start(&s, SESSION_RETURN, 3, 101, 7204 * SEC);
    presence(&s, ITEM_C01, false, 7205 * SEC);
    e = presence(&s, ITEM_C01, true, 7206 * SEC);
    assert(e.type == EVENT_RETURN && e.was_overdue && e.loan_id == 2);
    finish(&s, 3, 7207 * SEC);
    assert(!s.slots[ITEM_C01].return_pending && !s.loans[1].active && !s.fault);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3);
    assert(station_available(&s, EQUIPMENT_CABLE) == 3);

    /* A borrower with only a cable cannot claim a pending board return. */
    s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    start(&s, SESSION_CHECKOUT, 2, 102, 4 * SEC);
    presence(&s, ITEM_C01, false, 5 * SEC);
    finish(&s, 2, 6 * SEC);
    assert(presence(&s, ITEM_B01, true, 7 * SEC).type == EVENT_RETURN_PENDING);
    assert(session_start(&s, SESSION_RETURN, 3, 102, 60, 8 * SEC, &e) == RESULT_MISMATCH);
    assert(!s.fault && s.loans[0].active && s.loans[1].active);
    /* Even lifting before identifying must not create another loan. */
    assert(presence(&s, ITEM_B01, false, 9 * SEC).type == EVENT_NONE);
    start(&s, SESSION_RETURN, 3, 101, 10 * SEC);
    assert(presence(&s, ITEM_B01, true, 11 * SEC).loan_id == 1);
    assert(!s.loans[0].active && s.loans[1].active);
    finish(&s, 3, 12 * SEC);

    /* A real fault cannot be bypassed through the pending-return path. */
    station_fault(&s);
    assert(session_start(&s, SESSION_RETURN, 4, 101, 60, 7208 * SEC, &e) == RESULT_NOT_READY);
}

static void faults(void)
{
    loan_station_t s = ready();
    loan_event_t e;
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    assert(presence(&s, ITEM_B01, false, 2 * SEC).type == EVENT_CHECKOUT);
    finish(&s, 1, 3 * SEC);
    assert(presence(&s, ITEM_B01, true, 4 * SEC).type == EVENT_RETURN_PENDING);
    assert(s.slots[ITEM_B01].present && !s.fault && s.loans[0].active);
    assert(station_present(&s, EQUIPMENT_BOARD) == 3);
    assert(station_available(&s, EQUIPMENT_BOARD) == 0);
    assert(station_reconcile(&s, 5 * SEC, &e) == RESULT_NOT_READY);
    assert(loan_tick(&s.loans[0], 7202 * SEC).type == EVENT_OVERDUE);
    s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    assert(presence(&s, ITEM_B01, false, 0).type == EVENT_UNEXPECTED_REMOVAL);
    assert(s.fault && !s.loans[0].active);
    s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    assert(session_expire(&s, 61 * SEC - 1).type == EVENT_NONE);
    assert(session_expire(&s, 61 * SEC).type == EVENT_SESSION_EXPIRED);
    assert(presence(&s, ITEM_C01, false, 61 * SEC).type == EVENT_UNEXPECTED_REMOVAL);
    s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    start(&s, SESSION_CHECKOUT, 2, 102, 4 * SEC);
    presence(&s, ITEM_C01, false, 5 * SEC);
    finish(&s, 2, 6 * SEC);
    start(&s, SESSION_RETURN, 3, 101, 7 * SEC);
    assert(presence(&s, ITEM_C01, true, 8 * SEC).type == EVENT_UNEXPECTED_RETURN);
    assert(s.loans[0].active && s.loans[1].active && s.fault);
    assert(presence(&s, ITEM_B01, true, 9 * SEC).type == EVENT_UNEXPECTED_RETURN);
    assert(s.loans[0].active);
}

int main(void)
{
    swapped_returns();
    six_and_oldest();
    pending_returns();
    faults();
    puts("PASS: six slots, swapped returns, borrower/type isolation, deadlines, FIFO matching, "
         "expiry, faults");
    return 0;
}
