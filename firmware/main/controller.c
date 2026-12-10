#include "controller.h"
#include "config.h"
#include "messages.h"
#include "esp_timer.h"
#include "esp_err.h"

static void emit(const station_queues_t *q, station_status_t *s, loan_event_t e)
{
    if (e.type != EVENT_NONE && xQueueSend(q->event_queue, &e, 0) != pdTRUE)
    {
        /* Explicit gap: event stream is not a durable audit log. */
        ++s->lost_events;
    }
}

static void publish(const station_queues_t *q, station_status_t *s)
{
    /* Each LED summarises all items, so several colours can be on at once. */
    bool green = false;
    bool amber = false;
    bool red = false;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        const equipment_item_t *item = &s->items[i];
        green |= item->state == ITEM_AVAILABLE && !item->attention_required;
        amber |= item->state == ITEM_ON_LOAN || item->state == ITEM_OVERDUE;
        red |= item->attention_required || item->state == ITEM_OVERDUE;
    }
#if USE_GREEN_LED
    ESP_ERROR_CHECK(hardware_set_led(LED_GREEN, green));
#endif
#if USE_AMBER_LED
    ESP_ERROR_CHECK(hardware_set_led(LED_AMBER, amber));
#endif
#if USE_RED_LED
    ESP_ERROR_CHECK(hardware_set_led(LED_RED, red));
#endif
    (void)green;
    (void)amber;
    (void)red;
    s->timestamp_us = esp_timer_get_time();
    /* Status is a latest-value snapshot; events use their own FIFO queue. */
    xQueueOverwrite(q->status_queue, s);
}

void controller_task(void *pvParameters)
{
    const station_queues_t *q = pvParameters;
    /* This task alone owns and modifies the loan states. Other tasks exchange
     * copied messages rather than accessing this state directly. */
    station_status_t s = {0};
    sensor_event_t reading;
    station_command_t cmd;
    publish(q, &s);
    for (;;)
    {
        bool dirty = false;
        TickType_t wait = pdMS_TO_TICKS(CONTROL_WAIT_MS);
        if (xQueueReceive(q->sensor_queue, &reading, wait ? wait : 1) == pdTRUE)
        {
            /* A sequence gap means a physical transition may have been lost.
             * Preserve outstanding loans and require operator recovery. */
            if (reading.sequence != s.sensor_sequence + 1U)
            {
                for (int i = 0; i < ITEM_COUNT; ++i)
                {
                    s.items[i].attention_required = true;
                }
                ++s.lost_events;
            }
            emit(q, &s, loan_presence(&s.items[ITEM_BOARD], ITEM_BOARD,
                reading.presence.board_present, reading.timestamp_us));
            emit(q, &s, loan_presence(&s.items[ITEM_CABLE], ITEM_CABLE,
                reading.presence.cable_present, reading.timestamp_us));
            s.sensor_sequence = reading.sequence;
            s.sensors_ready = true;
            dirty = true;
        }
        /* Check deadlines even when no sensor transition has arrived. */
        int64_t now = esp_timer_get_time();
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            loan_event_t e = loan_tick(&s.items[i], (item_id_t)i, now);
            if (e.type != EVENT_NONE)
            {
                emit(q, &s, e);
                dirty = true;
            }
        }
        /* Only the controller produces ACKs. Reserve space before consuming a
         * command; a stalled communication task cannot block local control. */
        if (uxQueueSpacesAvailable(q->ack_queue) > 0 &&
            xQueueReceive(q->command_queue, &cmd, 0) == pdTRUE)
        {
            loan_event_t e = {0};
            loan_result_t result = RESULT_INVALID;
            if (cmd.type == COMMAND_GET_STATUS)
            {
                result = RESULT_OK;
            }
            else if (!s.sensors_ready)
            {
                result = RESULT_NOT_READY;
            }
            else if ((unsigned)cmd.item < ITEM_COUNT)
            {
                equipment_item_t *item = &s.items[cmd.item];
                if (cmd.type == COMMAND_REGISTER_CHECKOUT)
                {
                    result = loan_reserve(item, cmd.item, cmd.loan_id,
                        DEFAULT_LOAN_DURATION_S, PENDING_CHECKOUT_S, now, &e);
                }
                else if (cmd.type == COMMAND_RECONCILE)
                {
                    result = loan_reconcile(item, cmd.item, now, &e);
                }
            }
            emit(q, &s, e);
            command_ack_t ack = {cmd.command_id, result};
            xQueueSend(q->ack_queue, &ack, 0);
            dirty = true;
        }
        if (dirty)
        {
            publish(q, &s);
        }
    }
}
