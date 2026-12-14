#include "event_buffer.h"

void event_buffer_push(event_buffer_t *b, const loan_event_t *e)
{
    if (b->count != 0 && e->number != b->newest + 1U)
    {
        b->count = 0; /* never replay across a hole */
    }
    b->items[e->number % EVENT_BUFFER_LEN] = *e;
    b->newest = e->number;
    if (b->count < EVENT_BUFFER_LEN)
    {
        ++b->count;
    }
}

uint32_t event_buffer_first(const event_buffer_t *b)
{
    return b->count != 0 ? b->newest - b->count + 1U : 0U;
}

bool event_buffer_get(const event_buffer_t *b, uint32_t number, loan_event_t *out)
{
    if (b->count == 0 || number < event_buffer_first(b) || number > b->newest)
    {
        return false;
    }
    *out = b->items[number % EVENT_BUFFER_LEN];
    return true;
}
