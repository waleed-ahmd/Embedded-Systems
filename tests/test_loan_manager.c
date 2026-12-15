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
    assert(!s.slots[ITEM_B01].return_pending && s.return_retries[EQUIPMENT_BOARD] == 1 &&
           s.loans[0].active);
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

    /* A borrower with a cable may open a session despite another student's
     * pending board. Only a matching type can close their loan. */
    s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    start(&s, SESSION_CHECKOUT, 2, 102, 4 * SEC);
    presence(&s, ITEM_C01, false, 5 * SEC);
    finish(&s, 2, 6 * SEC);
    assert(presence(&s, ITEM_B01, true, 7 * SEC).type == EVENT_RETURN_PENDING);
    start(&s, SESSION_RETURN, 3, 102, 8 * SEC);
    assert(!s.fault && s.loans[0].active && s.loans[1].active);
    finish(&s, 3, 8 * SEC);
    /* Even lifting before identifying must not create another loan. */
    assert(presence(&s, ITEM_B01, false, 9 * SEC).type == EVENT_NONE);
    start(&s, SESSION_RETURN, 4, 101, 10 * SEC);
    assert(presence(&s, ITEM_B01, true, 11 * SEC).loan_id == 1);
    assert(!s.loans[0].active && s.loans[1].active);
    finish(&s, 4, 12 * SEC);

    /* A real fault cannot be bypassed through the pending-return path. */
    station_fault(&s);
    assert(session_start(&s, SESSION_RETURN, 5, 101, 60, 7208 * SEC, &e) == RESULT_NOT_READY);
}

static void separate_pending_borrowers(void)
{
    loan_station_t s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    start(&s, SESSION_CHECKOUT, 2, 102, 4 * SEC);
    presence(&s, ITEM_B02, false, 5 * SEC);
    finish(&s, 2, 6 * SEC);
    assert(presence(&s, ITEM_B01, true, 7 * SEC).type == EVENT_RETURN_PENDING);
    assert(presence(&s, ITEM_B02, true, 8 * SEC).type == EVENT_RETURN_PENDING);

    /* Each borrower resolves one of two pending boards independently. */
    start(&s, SESSION_RETURN, 3, 101, 9 * SEC);
    presence(&s, ITEM_B01, false, 10 * SEC);
    assert(presence(&s, ITEM_B01, true, 11 * SEC).loan_id == 1);
    finish(&s, 3, 12 * SEC);
    assert(!s.loans[0].active && s.loans[1].active);
    assert(s.slots[ITEM_B02].return_pending);
    assert(station_available(&s, EQUIPMENT_BOARD) == 0);
    start(&s, SESSION_RETURN, 4, 102, 13 * SEC);
    presence(&s, ITEM_B02, false, 14 * SEC);
    assert(presence(&s, ITEM_B02, true, 15 * SEC).loan_id == 2);
    finish(&s, 4, 16 * SEC);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3 && !s.fault);
}

static void moved_pending_return(void)
{
    loan_station_t s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    start(&s, SESSION_CHECKOUT, 2, 102, 4 * SEC);
    presence(&s, ITEM_B02, false, 5 * SEC);
    finish(&s, 2, 6 * SEC);
    presence(&s, ITEM_B01, true, 7 * SEC);
    start(&s, SESSION_RETURN, 3, 101, 8 * SEC);
    presence(&s, ITEM_B01, false, 9 * SEC);
    /* A repeated absence cannot create a second retry. */
    presence(&s, ITEM_B01, false, 10 * SEC);
    assert(!s.slots[ITEM_B01].return_pending && s.return_retries[EQUIPMENT_BOARD] == 1);
    finish(&s, 3, 11 * SEC);
    assert(station_available(&s, EQUIPMENT_CABLE) == 0);
    start(&s, SESSION_RETURN, 4, 101, 12 * SEC);
    assert(presence(&s, ITEM_B02, true, 13 * SEC).loan_id == 1);
    assert(!s.return_retries[EQUIPMENT_BOARD] && !s.slots[ITEM_B01].return_pending);
    finish(&s, 4, 14 * SEC);
    assert(!s.loans[0].active && s.loans[1].active);
    assert(station_available(&s, EQUIPMENT_BOARD) == 2);
    assert(station_available(&s, EQUIPMENT_CABLE) == 3);
}

static void multiple_lifted_returns(void)
{
    loan_station_t s = ready();
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    presence(&s, ITEM_B02, false, 3 * SEC);
    finish(&s, 1, 4 * SEC);
    presence(&s, ITEM_B01, true, 5 * SEC);
    presence(&s, ITEM_B02, true, 6 * SEC);
    presence(&s, ITEM_B01, false, 7 * SEC);
    presence(&s, ITEM_B02, false, 8 * SEC);
    assert(s.return_retries[EQUIPMENT_BOARD] == 2);
    start(&s, SESSION_RETURN, 2, 101, 9 * SEC);
    assert(session_expire(&s, 69 * SEC).type == EVENT_SESSION_EXPIRED);
    /* Reinsertion without a live session transfers a retry back onto a bay. */
    assert(presence(&s, ITEM_B02, true, 70 * SEC).type == EVENT_RETURN_PENDING);
    assert(s.return_retries[EQUIPMENT_BOARD] == 1);
    start(&s, SESSION_RETURN, 3, 101, 71 * SEC);
    presence(&s, ITEM_B02, false, 72 * SEC);
    assert(s.return_retries[EQUIPMENT_BOARD] == 2);
    assert(presence(&s, ITEM_B01, true, 73 * SEC).loan_id == 1);
    assert(presence(&s, ITEM_B02, true, 74 * SEC).loan_id == 2);
    assert(!s.return_retries[EQUIPMENT_BOARD] && !s.return_retries[EQUIPMENT_CABLE]);
    finish(&s, 3, 75 * SEC);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3);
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

static void clear_fault(void)
{
    loan_station_t s = {0};
    loan_event_t e;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        presence(&s, (item_id_t)i, true, 0);
    }
    assert(station_clear_fault(&s, 0, &e) == RESULT_NOT_READY && e.type == EVENT_NONE);
    s = ready();
    assert(station_clear_fault(&s, 0, &e) == RESULT_OK && e.type == EVENT_NONE);

    /* Taken with no session: refused until the item is back in the holder. */
    assert(presence(&s, ITEM_B01, false, SEC).type == EVENT_UNEXPECTED_REMOVAL && s.fault);
    assert(station_clear_fault(&s, 2 * SEC, &e) == RESULT_NOT_READY && s.fault);
    assert(presence(&s, ITEM_B01, true, 3 * SEC).type == EVENT_UNEXPECTED_RETURN);
    assert(station_clear_fault(&s, 4 * SEC, &e) == RESULT_OK && e.type == EVENT_FAULT_CLEARED);
    assert(!s.fault && !s.slots[ITEM_B01].attention_required);
    assert(station_available(&s, EQUIPMENT_BOARD) == 3);

    /* An active loan and its deadline survive a fault and its clearing. */
    start(&s, SESSION_CHECKOUT, 1, 101, 5 * SEC);
    assert(presence(&s, ITEM_B01, false, 6 * SEC).type == EVENT_CHECKOUT);
    finish(&s, 1, 7 * SEC);
    int64_t deadline = s.loans[0].deadline_us;
    assert(presence(&s, ITEM_C02, false, 8 * SEC).type == EVENT_UNEXPECTED_REMOVAL);
    assert(station_clear_fault(&s, 9 * SEC, &e) == RESULT_NOT_READY);
    presence(&s, ITEM_C02, true, 10 * SEC);
    assert(station_clear_fault(&s, 11 * SEC, &e) == RESULT_OK);
    assert(s.loans[0].active && s.loans[0].borrower_id == 101 && s.loans[0].deadline_us == deadline);
    assert(station_available(&s, EQUIPMENT_BOARD) == 2);

    /* A board pushed back in during a fault would be counted twice (bay + loan). */
    station_fault(&s);
    presence(&s, ITEM_B01, true, 12 * SEC);
    assert(station_clear_fault(&s, 13 * SEC, &e) == RESULT_NOT_READY);
    presence(&s, ITEM_B01, false, 14 * SEC);
    assert(station_clear_fault(&s, 15 * SEC, &e) == RESULT_OK && s.loans[0].active);

    /* A pending return is in its bay but still on loan: counted once, flag kept. */
    assert(presence(&s, ITEM_B01, true, 16 * SEC).type == EVENT_RETURN_PENDING);
    station_fault(&s);
    assert(station_clear_fault(&s, 17 * SEC, &e) == RESULT_OK);
    assert(s.slots[ITEM_B01].return_pending && s.loans[0].active);
}

static void data_loss_fault(void)
{
    loan_station_t s = ready();
    loan_event_t e;
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    presence(&s, ITEM_B01, false, 2 * SEC);
    finish(&s, 1, 3 * SEC);
    int64_t deadline = s.loans[0].deadline_us;
    station_data_loss(&s);
    assert(s.fault && s.data_loss_fault);
    /* Inventory balances, but the missing transaction history is not recovered. */
    assert(station_clear_fault(&s, 4 * SEC, &e) == RESULT_NOT_READY);
    assert(e.type == EVENT_NONE && s.loans[0].active);
    assert(s.loans[0].deadline_us == deadline);
    assert(session_start(&s, SESSION_RETURN, 2, 101, 60, 5 * SEC, &e) == RESULT_NOT_READY);
    assert(loan_tick(&s.loans[0], deadline).type == EVENT_OVERDUE);
    station_fault(&s);
    assert(s.data_loss_fault);
    s = ready();
    station_data_loss(&s);
    assert(station_reconcile(&s, 6 * SEC, &e) == RESULT_NOT_READY);
    assert(station_clear_fault(&s, 6 * SEC, &e) == RESULT_NOT_READY);
}

static void loan_duration(void)
{
    loan_station_t s = ready();
    loan_event_t e;
    assert(station_set_loan_duration(&s, 0) == RESULT_INVALID);
    assert(station_set_loan_duration(&s, LOAN_DURATION_MAX_S + 1) == RESULT_INVALID);
    assert(station_set_loan_duration(&s, 30) == RESULT_OK && s.loan_duration_s == 30);
    start(&s, SESSION_CHECKOUT, 1, 101, SEC);
    e = station_presence(&s, ITEM_B01, false, 2 * SEC, s.loan_duration_s);
    assert(e.type == EVENT_CHECKOUT && s.loans[0].deadline_us == 32 * SEC);
    /* Changing it later leaves the existing deadline alone. */
    assert(station_set_loan_duration(&s, 600) == RESULT_OK);
    assert(s.loans[0].deadline_us == 32 * SEC);
}

int main(void)
{
    swapped_returns();
    six_and_oldest();
    pending_returns();
    separate_pending_borrowers();
    moved_pending_return();
    multiple_lifted_returns();
    faults();
    clear_fault();
    data_loss_fault();
    loan_duration();
    puts("PASS: six slots, swapped returns, borrower/type isolation, deadlines, FIFO matching, "
         "expiry, faults, clear fault, data-loss latch, loan duration");
    return 0;
}
