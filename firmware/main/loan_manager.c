#include "loan_manager.h"

#define US_PER_SECOND 1000000LL

static loan_event_t make_event(loan_event_type_t type, item_id_t id,
    const equipment_item_t *item, int64_t now)
{
    return (loan_event_t){
        .type = type,
        .item = id,
        .loan_id = item->loan_id,
        .timestamp_us = now,
        .was_overdue = item->state == ITEM_OVERDUE ||
            (item->deadline_us != 0 && now >= item->deadline_us)
    };
}

/* Clear transaction data only after capturing its event and loan ID. */
static void clear_loan(equipment_item_t *item)
{
    item->loan_id = 0;
    item->pending_deadline_us = 0;
    item->checkout_time_us = 0;
    item->deadline_us = 0;
    item->duration_s = 0;
}

loan_result_t loan_reserve(equipment_item_t *item, item_id_t id,
    uint32_t loan_id, uint32_t duration_s, uint32_t pending_s,
    int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (!loan_id || !duration_s || !pending_s || duration_s > 86400U)
    {
        return RESULT_INVALID;
    }
    if (item->state != ITEM_AVAILABLE || !item->present || item->attention_required)
    {
        return RESULT_NOT_AVAILABLE;
    }
    /* Reservation expiry is separate from the loan deadline: the loan starts
     * only when a valid pickup is detected. */
    item->loan_id = loan_id;
    item->duration_s = duration_s;
    item->pending_deadline_us = now + (int64_t)pending_s * US_PER_SECOND;
    item->state = ITEM_CHECKOUT_PENDING;
    *event = make_event(EVENT_RESERVED, id, item, now);
    return RESULT_OK;
}

/* Explicit operator reconciliation after checking physical equipment and host
 * records. This never discards an active loan. */
loan_result_t loan_reconcile(equipment_item_t *item, item_id_t id,
    int64_t now, loan_event_t *event)
{
    *event = (loan_event_t){0};
    if (!item->present || item->loan_id != 0 || item->state == ITEM_UNKNOWN)
    {
        return RESULT_NOT_READY;
    }
    item->attention_required = false;
    item->state = ITEM_AVAILABLE;
    *event = make_event(EVENT_RECONCILED, id, item, now);
    return RESULT_OK;
}

loan_event_t loan_presence(equipment_item_t *item, item_id_t id,
    bool present, int64_t now)
{
    bool changed = item->present != present;
    item->present = present;
    if (item->state == ITEM_UNKNOWN)
    {
        /* RAM cannot establish the previous loan after a reboot. */
        item->state = ITEM_UNAVAILABLE;
        item->attention_required = true;
        return (loan_event_t){0};
    }
    if (!changed)
    {
        return (loan_event_t){0};
    }
    if (!present)
    {
        if (item->state == ITEM_CHECKOUT_PENDING &&
            now < item->pending_deadline_us && !item->attention_required)
        {
            /* Start the full loan duration at physical removal, not reservation. */
            item->state = ITEM_ON_LOAN;
            item->checkout_time_us = now;
            item->deadline_us = now + (int64_t)item->duration_s * US_PER_SECOND;
            item->pending_deadline_us = 0;
            return make_event(EVENT_CHECKOUT, id, item, now);
        }
        if (item->state == ITEM_AVAILABLE || item->state == ITEM_CHECKOUT_PENDING)
        {
            loan_event_t e = make_event(EVENT_UNEXPECTED_REMOVAL, id, item, now);
            clear_loan(item);
            item->state = ITEM_UNAVAILABLE;
            item->attention_required = true;
            return e;
        }
    }
    else if ((item->state == ITEM_ON_LOAN || item->state == ITEM_OVERDUE)
        && !item->attention_required)
    {
        /* Capture the loan ID and lateness before clearing the transaction.
         * An attention flag prevents an uncertain reading from closing a loan. */
        loan_event_t e = make_event(EVENT_RETURN, id, item, now);
        clear_loan(item);
        item->state = ITEM_AVAILABLE;
        return e;
    }
    return (loan_event_t){0};
}

loan_event_t loan_tick(equipment_item_t *item, item_id_t id, int64_t now)
{
    if (item->state == ITEM_CHECKOUT_PENDING && now >= item->pending_deadline_us)
    {
        loan_event_t e = make_event(EVENT_CANCELLED, id, item, now);
        clear_loan(item);
        item->state = item->present && !item->attention_required
            ? ITEM_AVAILABLE
            : ITEM_UNAVAILABLE;
        return e;
    }
    if (item->state == ITEM_ON_LOAN && now >= item->deadline_us)
    {
        item->state = ITEM_OVERDUE;
        return make_event(EVENT_OVERDUE, id, item, now);
    }
    return (loan_event_t){0};
}

const char *loan_state_name(item_state_t state)
{
    switch (state)
    {
    case ITEM_UNKNOWN:
        return "UNKNOWN";
    case ITEM_AVAILABLE:
        return "AVAILABLE";
    case ITEM_CHECKOUT_PENDING:
        return "CHECKOUT_PENDING";
    case ITEM_ON_LOAN:
        return "ON_LOAN";
    case ITEM_OVERDUE:
        return "OVERDUE";
    case ITEM_UNAVAILABLE:
        return "UNAVAILABLE";
    default:
        return "INVALID";
    }
}
