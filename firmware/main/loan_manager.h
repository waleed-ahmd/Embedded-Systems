#ifndef LABDOCK_LOAN_MANAGER_H
#define LABDOCK_LOAN_MANAGER_H

#include <stdbool.h>
#include <stdint.h>

typedef enum
{
    ITEM_BOARD,
    ITEM_CABLE,
    ITEM_COUNT
} item_id_t;

typedef enum
{
    ITEM_UNKNOWN,
    ITEM_AVAILABLE,
    ITEM_CHECKOUT_PENDING,
    ITEM_ON_LOAN,
    ITEM_OVERDUE,
    ITEM_UNAVAILABLE
} item_state_t;

/* One independent loan record per slot. All timestamps are monotonic
 * microseconds; a zero deadline means that timer is inactive. */
typedef struct
{
    bool present;
    bool attention_required;
    item_state_t state;
    uint32_t loan_id;
    int64_t pending_deadline_us;
    int64_t checkout_time_us;
    int64_t deadline_us;
    uint32_t duration_s;
} equipment_item_t;

typedef enum
{
    EVENT_NONE,
    EVENT_RESERVED,
    EVENT_CANCELLED,
    EVENT_CHECKOUT,
    EVENT_RETURN,
    EVENT_OVERDUE,
    EVENT_UNEXPECTED_REMOVAL,
    EVENT_RECONCILED
} loan_event_type_t;

typedef struct
{
    loan_event_type_t type;
    item_id_t item;
    uint32_t loan_id;
    int64_t timestamp_us;
    bool was_overdue;
} loan_event_t;

typedef enum
{
    RESULT_OK,
    RESULT_INVALID,
    RESULT_NOT_AVAILABLE,
    RESULT_NOT_READY,
    RESULT_MISMATCH
} loan_result_t;

/* All functions are called by the sole owner (controller task). Time is
 * monotonic microseconds supplied by the caller, allowing native unit tests. */

/* Reserve a present, available item and open a limited pickup window. */
loan_result_t loan_reserve(equipment_item_t *item, item_id_t id,
    uint32_t loan_id, uint32_t duration_s, uint32_t pending_s,
    int64_t now, loan_event_t *event);

/* Restore availability after operator checks; active loans are retained. */
loan_result_t loan_reconcile(equipment_item_t *item, item_id_t id,
    int64_t now, loan_event_t *event);

/* Apply a sensor reading, producing at most one transition event. */
loan_event_t loan_presence(equipment_item_t *item, item_id_t id,
    bool present, int64_t now);

/* Expire a pending reservation or mark an active loan overdue. */
loan_event_t loan_tick(equipment_item_t *item, item_id_t id, int64_t now);
const char *loan_state_name(item_state_t state);

#endif
