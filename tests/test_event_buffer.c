#include "event_buffer.h"
#include <assert.h>
#include <stdio.h>

static event_buffer_t b; /* about 5 KB: keep it off the stack */

static void push(uint32_t number)
{
    loan_event_t e = {.type = EVENT_UNEXPECTED_REMOVAL, .number = number,
                      .timestamp_us = (int64_t)number * 1000};
    event_buffer_push(&b, &e);
}

int main(void)
{
    loan_event_t e;
    assert(event_buffer_first(&b) == 0 && !event_buffer_get(&b, 1, &e));

    for (uint32_t n = 1; n <= EVENT_BUFFER_LEN; ++n)
    {
        push(n);
    }
    assert(event_buffer_first(&b) == 1);
    assert(event_buffer_get(&b, 1, &e) && e.number == 1 && e.timestamp_us == 1000);
    assert(!event_buffer_get(&b, 0, &e) && !event_buffer_get(&b, EVENT_BUFFER_LEN + 1, &e));

    /* Overflow: the oldest go, the newest EVENT_BUFFER_LEN stay. */
    for (uint32_t n = EVENT_BUFFER_LEN + 1; n <= 3 * EVENT_BUFFER_LEN + 5; ++n)
    {
        push(n);
    }
    uint32_t first = 2 * EVENT_BUFFER_LEN + 6;
    assert(event_buffer_first(&b) == first);
    assert(!event_buffer_get(&b, first - 1, &e));
    for (uint32_t n = first; n <= 3 * EVENT_BUFFER_LEN + 5; ++n)
    {
        assert(event_buffer_get(&b, n, &e) && e.number == n);
    }

    /* A hole would make older entries wrong: they are dropped instead. */
    push(1000);
    assert(event_buffer_first(&b) == 1000 && !event_buffer_get(&b, 999, &e));
    puts("PASS: event buffer order, overflow and holes");
    return 0;
}
