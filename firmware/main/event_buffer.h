#pragma once

/*
 * Fixed-size history of station events, so a host that was away can ask for what
 * it missed. A ring like L10's: the newest event overwrites the oldest. Held in
 * RAM only, so a reset empties it. One task owns it, so it needs no lock.
 */
#include <stdbool.h>
#include <stdint.h>
#include "loan_manager.h"

#define EVENT_BUFFER_LEN 128U

typedef struct
{
    loan_event_t items[EVENT_BUFFER_LEN];
    uint32_t newest; /* number of the latest event */
    uint32_t count;  /* how many are held */
} event_buffer_t;

/* e->number must be one more than the previous event's. */
void event_buffer_push(event_buffer_t *b, const loan_event_t *e);
/* Number of the oldest event still held, 0 if empty. */
uint32_t event_buffer_first(const event_buffer_t *b);
/* False if that event was overwritten or has not happened. */
bool event_buffer_get(const event_buffer_t *b, uint32_t number, loan_event_t *out);
