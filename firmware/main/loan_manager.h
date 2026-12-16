#ifndef LABDOCK_LOAN_MANAGER_H
#define LABDOCK_LOAN_MANAGER_H

#include <stdbool.h>
#include <stdint.h>

/* Limits for a loan length set by the host (SET_LOAN_DURATION). */
#define LOAN_DURATION_MIN_S 1U
#define LOAN_DURATION_MAX_S 86400U

typedef enum
{
    ITEM_B01,
    ITEM_B02,
    ITEM_C01,
    ITEM_C02,
    ITEM_COUNT
} item_id_t;

typedef enum
{
    EQUIPMENT_BOARD,
    EQUIPMENT_CABLE,
    EQUIPMENT_NONE
} equipment_type_t;

typedef enum
{
    SESSION_IDLE,
    SESSION_CHECKOUT,
    SESSION_RETURN
} session_mode_t;

/* Slots describe physical occupancy only; loans describe borrowers independently. */
typedef struct
{
    bool known;
    bool present;
    bool attention_required;
    /* A return placed before identification must be lifted and reinserted. */
    bool return_pending;
} equipment_slot_t;

typedef struct
{
    bool active;
    bool overdue;
    uint32_t loan_id;
    uint32_t borrower_id;
    equipment_type_t type;
    int64_t checkout_time_us;
    int64_t deadline_us;
} loan_t;

typedef struct
{
    session_mode_t mode;
    uint32_t id;
    uint32_t borrower_id;
    int64_t opened_us;
    int64_t expires_us;
} checkout_session_t;

typedef struct
{
    equipment_slot_t slots[ITEM_COUNT];
    loan_t loans[ITEM_COUNT];
    checkout_session_t session;
    /* Pending items lifted for reinsertion, indexed by equipment type.
     * These survive session finish/expiry, but not a reboot. */
    unsigned return_retries[EQUIPMENT_NONE];
    uint32_t next_loan_id;
    uint32_t last_session_id;
    /* Length of new loans; the host can change it. Existing deadlines keep theirs. */
    uint32_t loan_duration_s;
    bool fault;
    bool data_loss_fault; /* missing history cannot be cleared by balancing inventory */
    bool reconciled;
    bool recovery_pending; /* controller starts blocked until a database snapshot arrives */
    uint32_t recovery_id;   /* accepted snapshot token: makes retries idempotent */
} loan_station_t;

typedef enum
{
    EVENT_NONE,
    EVENT_CHECKOUT,
    EVENT_RETURN,
    EVENT_OVERDUE,
    EVENT_UNEXPECTED_REMOVAL,
    EVENT_UNEXPECTED_RETURN,
    EVENT_RECONCILED,
    EVENT_SESSION_STARTED,
    EVENT_SESSION_FINISHED,
    EVENT_SESSION_EXPIRED,
    EVENT_RETURN_PENDING,
    EVENT_FAULT_CLEARED,
    EVENT_RECOVERED
} loan_event_type_t;

typedef struct
{
    loan_event_type_t type;
    item_id_t item; /* ITEM_COUNT for events without a physical slot */
    equipment_type_t equipment_type;
    uint32_t loan_id;
    uint32_t borrower_id;
    uint32_t session_id;
    int64_t timestamp_us;
    bool was_overdue;
    int64_t deadline_us; /* captured before a return clears its loan */
    uint32_t number;     /* 1, 2, 3... since boot; set by the controller when queued */
} loan_event_t;

typedef enum
{
    RESULT_OK,
    RESULT_INVALID,
    RESULT_NOT_AVAILABLE,
    RESULT_NOT_READY,
    RESULT_MISMATCH
} loan_result_t;

/* Deadlines are relative to one recent STATUS observation, not to ACK receipt. */
typedef struct
{
    uint32_t loan_id;
    uint32_t borrower_id;
    equipment_type_t type;
    int64_t remaining_ms;
} recovery_loan_t;

typedef struct
{
    uint32_t boot_id;
    uint32_t id;
    uint32_t reference_ms;
    uint8_t count;
    recovery_loan_t loans[ITEM_COUNT];
} recovery_snapshot_t;

loan_result_t station_restore(loan_station_t *s, const recovery_snapshot_t *snapshot,
                              int64_t now, loan_event_t *event);
equipment_type_t equipment_type(item_id_t id);
unsigned station_present(const loan_station_t *s, equipment_type_t type);
unsigned station_available(const loan_station_t *s, equipment_type_t type);
void station_fault(loan_station_t *s);
void station_data_loss(loan_station_t *s);
loan_result_t station_reconcile(loan_station_t *s, int64_t now, loan_event_t *event);
/* Operator has checked the holder: clear the fault only if every item is either in a
 * bay or out on an active loan. Loans and deadlines are never changed. */
loan_result_t station_clear_fault(loan_station_t *s, int64_t now, loan_event_t *event);
loan_result_t station_set_loan_duration(loan_station_t *s, uint32_t seconds);
loan_result_t session_start(loan_station_t *s, session_mode_t mode, uint32_t id, uint32_t borrower,
                            uint32_t seconds, int64_t now, loan_event_t *event);
loan_result_t session_finish(loan_station_t *s, uint32_t id, int64_t now, loan_event_t *event);
loan_event_t session_expire(loan_station_t *s, int64_t now);
loan_event_t station_presence(loan_station_t *s, item_id_t id, bool present, int64_t now,
                              uint32_t duration_s);
loan_event_t loan_tick(loan_t *loan, int64_t now);
#endif
