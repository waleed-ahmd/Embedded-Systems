#include "loan_manager.h"
#define US_PER_SECOND 1000000LL

equipment_type_t equipment_type(item_id_t id)
{
    if ((unsigned)id >= ITEM_COUNT)
    {
        return EQUIPMENT_NONE;
    }
    return id < ITEM_C01 ? EQUIPMENT_BOARD : EQUIPMENT_CABLE;
}

static loan_event_t event_for(loan_event_type_t type, item_id_t item, const loan_t *loan,
                              uint32_t session, int64_t now)
{
    loan_event_t e = {.type = type, .item = item, .session_id = session, .timestamp_us = now};
    e.equipment_type = equipment_type(item);
    if (loan)
    {
        e.equipment_type = loan->type;
        e.deadline_us = loan->deadline_us;
        e.loan_id = loan->loan_id;
        e.borrower_id = loan->borrower_id;
        e.was_overdue = now >= loan->deadline_us;
    }
    return e;
}

unsigned station_present(const loan_station_t *s, equipment_type_t type)
{
    unsigned n = 0;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        if (equipment_type((item_id_t)i) == type && s->slots[i].known && s->slots[i].present)
        {
            ++n;
        }
    }
    return n;
}

unsigned station_available(const loan_station_t *s, equipment_type_t type)
{
    unsigned n = 0;
    if (s->recovery_pending || s->fault || !s->reconciled || s->return_retries[EQUIPMENT_BOARD] ||
        s->return_retries[EQUIPMENT_CABLE])
    {
        return 0;
    }
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        /* Do not lend equipment again until unidentified returns are resolved. */
        if (s->slots[i].return_pending)
        {
            return 0;
        }
        if (equipment_type((item_id_t)i) == type && s->slots[i].known && s->slots[i].present &&
            !s->slots[i].attention_required)
        {
            ++n;
        }
    }
    return n;
}

/* A mismatch cannot be corrected by guessing whose loan ended. Freeze new
 * transactions but keep observing switches and running existing deadlines. */
void station_fault(loan_station_t *s)
{
    s->fault = true;
    s->session = (checkout_session_t){0};
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        s->slots[i].attention_required = true;
    }
}

void station_data_loss(loan_station_t *s)
{
    s->data_loss_fault = true;
    station_fault(s);
}

loan_result_t station_reconcile(loan_station_t *s, int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (s->recovery_pending || s->data_loss_fault || s->session.mode != SESSION_IDLE)
    {
        return RESULT_NOT_READY;
    }
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        if (!s->slots[i].known || !s->slots[i].present || s->loans[i].active)
        {
            return RESULT_NOT_READY;
        }
    }
    /* Operator must also verify persistent host records; firmware cannot do so yet. */
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        s->slots[i].attention_required = false;
        s->slots[i].return_pending = false;
    }
    s->return_retries[EQUIPMENT_BOARD] = 0;
    s->return_retries[EQUIPMENT_CABLE] = 0;
    s->fault = false;
    s->reconciled = true;
    *event = event_for(EVENT_RECONCILED, ITEM_COUNT, 0, 0, now);
    return RESULT_OK;
}

/* Counts one equipment type: items sitting in a bay plus items out on a loan. A pending
 * return is in a bay but its loan is still open, so it is counted once, as the loan. */
static unsigned accounted_for(const loan_station_t *s, equipment_type_t type)
{
    unsigned n = 0;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        const equipment_slot_t *slot = &s->slots[i];
        if (equipment_type((item_id_t)i) == type && slot->present && !slot->return_pending)
        {
            ++n;
        }
        if (s->loans[i].active && s->loans[i].type == type)
        {
            ++n;
        }
    }
    return n;
}

loan_result_t station_clear_fault(loan_station_t *s, int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (s->recovery_pending || s->data_loss_fault || !s->reconciled)
    {
        return RESULT_NOT_READY; /* nothing to compare against yet: reconcile instead */
    }
    if (!s->fault)
    {
        return RESULT_OK; /* already clear; a repeated request changes nothing */
    }
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        if (!s->slots[i].known)
        {
            return RESULT_NOT_READY;
        }
    }
    /* Each type has ITEM_COUNT / 2 items. If one is missing (taken without a loan) or
     * extra (returned without a session), the holder must be put right first. */
    if (accounted_for(s, EQUIPMENT_BOARD) != ITEM_COUNT / 2 ||
        accounted_for(s, EQUIPMENT_CABLE) != ITEM_COUNT / 2)
    {
        return RESULT_NOT_READY;
    }
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        s->slots[i].attention_required = false;
    }
    s->fault = false;
    *event = event_for(EVENT_FAULT_CLEARED, ITEM_COUNT, 0, 0, now);
    return RESULT_OK;
}

loan_result_t station_set_loan_duration(loan_station_t *s, uint32_t seconds)
{
    if (seconds < LOAN_DURATION_MIN_S || seconds > LOAN_DURATION_MAX_S)
    {
        return RESULT_INVALID;
    }
    s->loan_duration_s = seconds;
    return RESULT_OK;
}

loan_result_t session_start(loan_station_t *s, session_mode_t mode, uint32_t id, uint32_t borrower,
                            uint32_t seconds, int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (!borrower || !id || id <= s->last_session_id || !seconds || seconds > 86400U ||
        (mode != SESSION_CHECKOUT && mode != SESSION_RETURN))
    {
        return RESULT_INVALID;
    }
    if (s->recovery_pending || !s->reconciled || s->fault || s->session.mode != SESSION_IDLE)
    {
        return RESULT_NOT_READY;
    }
    if (mode == SESSION_RETURN)
    {
        bool found = false;
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            found |= s->loans[i].active && s->loans[i].borrower_id == borrower;
        }
        if (!found)
        {
            return RESULT_MISMATCH;
        }
    }
    else if (!station_available(s, EQUIPMENT_BOARD) && !station_available(s, EQUIPMENT_CABLE))
    {
        return RESULT_NOT_AVAILABLE;
    }
    s->session =
        (checkout_session_t){mode, id, borrower, now, now + (int64_t)seconds * US_PER_SECOND};
    s->last_session_id = id;
    *event = event_for(EVENT_SESSION_STARTED, ITEM_COUNT, 0, id, now);
    event->borrower_id = borrower;
    return RESULT_OK;
}

static loan_event_t close_session(loan_station_t *s, loan_event_type_t type, int64_t now)
{
    loan_event_t e = event_for(type, ITEM_COUNT, 0, s->session.id, now);
    e.borrower_id = s->session.borrower_id;
    s->session = (checkout_session_t){0};
    return e;
}

loan_result_t session_finish(loan_station_t *s, uint32_t id, int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (!id || s->session.id != id || now >= s->session.expires_us)
    {
        return RESULT_MISMATCH;
    }
    *event = close_session(s, EVENT_SESSION_FINISHED, now);
    return RESULT_OK;
}

loan_event_t session_expire(loan_station_t *s, int64_t now)
{
    if (s->session.mode != SESSION_IDLE && now >= s->session.expires_us)
    {
        return close_session(s, EVENT_SESSION_EXPIRED, now);
    }
    return (loan_event_t){0};
}

loan_event_t station_presence(loan_station_t *s, item_id_t id, bool present, int64_t now,
                              uint32_t duration_s)
{
    if ((unsigned)id >= ITEM_COUNT)
    {
        return (loan_event_t){0};
    }
    equipment_slot_t *slot = &s->slots[id];
    bool changed = slot->present != present;
    slot->present = present; /* Always record reality, including invalid returns. */
    if (!slot->known || s->recovery_pending)
    {
        slot->known = true;
        slot->attention_required = true;
        return (loan_event_t){0};
    }
    if (!changed)
    {
        return (loan_event_t){0};
    }
    equipment_type_t type = equipment_type(id);
    checkout_session_t session = s->session;
    bool valid = s->reconciled && !s->fault && !slot->attention_required &&
                 now >= session.opened_us && now < session.expires_us;
    /* Lifting an unidentified return is a retry, not a new checkout. Its loan
     * stays active until reinsertion during an identified return session. */
    if (!present && slot->return_pending && s->reconciled && !s->fault && !slot->attention_required)
    {
        slot->return_pending = false;
        ++s->return_retries[type];
        return (loan_event_t){0};
    }
    if (!present && valid && session.mode == SESSION_CHECKOUT && duration_s &&
        duration_s <= LOAN_DURATION_MAX_S && s->next_loan_id < UINT32_MAX)
    {
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            loan_t *loan = &s->loans[i];
            if (loan->active)
            {
                continue;
            }
            *loan = (loan_t){.active = true,
                             .loan_id = ++s->next_loan_id,
                             .borrower_id = session.borrower_id,
                             .type = type,
                             .checkout_time_us = now,
                             .deadline_us = now + (int64_t)duration_s * US_PER_SECOND};
            return event_for(EVENT_CHECKOUT, id, loan, session.id, now);
        }
    }
    if (present && valid && session.mode == SESSION_RETURN)
    {
        loan_t *oldest = 0;
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            loan_t *loan = &s->loans[i];
            if (loan->active && loan->borrower_id == session.borrower_id && loan->type == type &&
                (!oldest || loan->loan_id < oldest->loan_id))
            {
                oldest = loan;
            }
        }
        if (oldest)
        {
            loan_event_t e = event_for(EVENT_RETURN, id, oldest, session.id, now);
            *oldest = (loan_t){0};
            slot->return_pending = false;
            if (s->return_retries[type])
            {
                --s->return_retries[type];
            }
            return e;
        }
    }
    /* Missing/expired identification can be retried by the student. A wrong
     * return during a live session remains a fault, as do missing readings. */
    if (present && s->reconciled && !s->fault && !slot->attention_required &&
        (session.mode == SESSION_IDLE ||
         (session.mode == SESSION_RETURN && now >= session.expires_us)))
    {
        /* An expired/absent session moves a lifted retry back onto its bay,
         * rather than counting the same physical item twice. */
        if (s->return_retries[type])
        {
            --s->return_retries[type];
        }
        slot->return_pending = true;
        return event_for(EVENT_RETURN_PENDING, id, 0, 0, now);
    }
    station_fault(s);
    loan_event_t e = event_for(present ? EVENT_UNEXPECTED_RETURN : EVENT_UNEXPECTED_REMOVAL, id, 0,
                               session.id, now);
    e.borrower_id = session.borrower_id;
    return e;
}

loan_event_t loan_tick(loan_t *loan, int64_t now)
{
    if (loan->active && !loan->overdue && now >= loan->deadline_us)
    {
        loan->overdue = true;
        return event_for(EVENT_OVERDUE, ITEM_COUNT, loan, 0, now);
    }
    return (loan_event_t){0};
}

/* Validate every record before changing any live state. Inventory mismatches keep
 * the restored loans and deadlines, but require the existing operator fault flow. */
loan_result_t station_restore(loan_station_t *s, const recovery_snapshot_t *snapshot,
                              int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (!snapshot->id || snapshot->count > ITEM_COUNT)
    {
        return RESULT_INVALID;
    }
    if (!s->recovery_pending)
    {
        return s->recovery_id == snapshot->id ? RESULT_OK : RESULT_MISMATCH;
    }
    if (s->data_loss_fault || s->session.mode != SESSION_IDLE)
    {
        return RESULT_NOT_READY;
    }
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        if (!s->slots[i].known || s->loans[i].active)
        {
            return RESULT_NOT_READY;
        }
    }
    uint32_t age_ms = (uint32_t)(now / 1000) - snapshot->reference_ms;
    if (age_ms > 10000U)
    {
        return RESULT_NOT_READY; /* stale or future observation: ask for a fresh snapshot */
    }
    unsigned counts[EQUIPMENT_NONE] = {0};
    uint32_t highest = 0;
    for (unsigned i = 0; i < snapshot->count; ++i)
    {
        const recovery_loan_t *loan = &snapshot->loans[i];
        /* Bound arithmetic, preserving long-expired loans without accepting overflow. */
        if (!loan->loan_id || !loan->borrower_id || (unsigned)loan->type >= EQUIPMENT_NONE ||
            loan->remaining_ms > LOAN_DURATION_MAX_S * 1000LL ||
            loan->remaining_ms < -315576000000LL || ++counts[loan->type] > ITEM_COUNT / 2)
        {
            return RESULT_INVALID;
        }
        for (unsigned j = 0; j < i; ++j)
        {
            if (snapshot->loans[j].loan_id == loan->loan_id)
            {
                return RESULT_INVALID;
            }
        }
        if (loan->loan_id > highest)
        {
            highest = loan->loan_id;
        }
    }
    int64_t reference_us = (now / 1000 - age_ms) * 1000;
    for (unsigned i = 0; i < snapshot->count; ++i)
    {
        const recovery_loan_t *loan = &snapshot->loans[i];
        int64_t deadline = reference_us + loan->remaining_ms * 1000;
        s->loans[i] = (loan_t){.active = true, .overdue = deadline <= now,
                               .loan_id = loan->loan_id, .borrower_id = loan->borrower_id,
                               .type = loan->type, .deadline_us = deadline};
    }
    s->next_loan_id = highest;
    s->session = (checkout_session_t){0};
    s->recovery_id = snapshot->id;
    s->recovery_pending = false;
    if (snapshot->count)
    {
        s->reconciled = true;
        s->fault = false;
        bool mismatch = accounted_for(s, EQUIPMENT_BOARD) != ITEM_COUNT / 2 ||
                        accounted_for(s, EQUIPMENT_CABLE) != ITEM_COUNT / 2;
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            s->slots[i].attention_required = mismatch;
        }
        if (mismatch)
        {
            station_fault(s);
        }
    }
    /* An empty database does not establish physical inventory: reconcile manually. */
    *event = event_for(EVENT_RECOVERED, ITEM_COUNT, 0, 0, now);
    return RESULT_OK;
}
