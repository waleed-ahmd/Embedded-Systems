#include "communication.h"
#include "config.h"
#include "messages.h"
#include "esp_log.h"
#include <inttypes.h>

static const char *TAG = "COMM";

static const char *item_name(item_id_t id)
{
    return id == ITEM_BOARD ? "Board" : "Cable";
}

static const char *event_name(loan_event_type_t type)
{
    switch (type)
    {
    case EVENT_RESERVED:
        return "RESERVED";
    case EVENT_CANCELLED:
        return "CANCELLED";
    case EVENT_CHECKOUT:
        return "CHECKOUT";
    case EVENT_RETURN:
        return "RETURN";
    case EVENT_OVERDUE:
        return "OVERDUE";
    case EVENT_UNEXPECTED_REMOVAL:
        return "UNEXPECTED_REMOVAL";
    case EVENT_RECONCILED:
        return "RECONCILED";
    default:
        return "NONE";
    }
}

void communication_task(void *pvParameters)
{
    /* The current external interface is serial logging. Demo commands travel
     * through the same command queue intended for a future host interface. */
    const station_queues_t *q = pvParameters;
    station_status_t s;
    command_ack_t ack;
    loan_event_t e;
#if DEMO_AUTO_CHECKOUT
    bool reconciled[ITEM_COUNT] = {false};
    bool reserved[ITEM_COUNT] = {false};
    uint32_t next_command = 1;
    ESP_LOGW(TAG, "TEST MODE: automatic fictional checkout enabled");
#endif
    for (;;)
    {
        while (xQueueReceive(q->ack_queue, &ack, 0) == pdTRUE)
        {
            ESP_LOGI(TAG, "ACK command=%" PRIu32 " result=%d (0=OK)",
                ack.command_id, (int)ack.result);
        }
        while (xQueueReceive(q->event_queue, &e, 0) == pdTRUE)
        {
            ESP_LOGI(TAG, "EVENT %s %s loan=%" PRIu32 " time_us=%" PRId64 " late=%d",
                item_name(e.item), event_name(e.type), e.loan_id, e.timestamp_us, e.was_overdue);
        }
        if (xQueueReceive(q->status_queue, &s, pdMS_TO_TICKS(COMM_WAIT_MS)) != pdTRUE)
        {
            continue;
        }
        if (!s.sensors_ready)
        {
            continue;
        }
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            const equipment_item_t *item = &s.items[i];
            ESP_LOGI(TAG, "%s %s %s loan=%" PRIu32 " deadline_us=%" PRId64 " attention=%d",
                item_name((item_id_t)i), item->present ? "PRESENT" : "ABSENT",
                loan_state_name(item->state), item->loan_id,
                item->deadline_us, item->attention_required);
#if DEMO_AUTO_CHECKOUT
            /* Temporary test driver, not a real student registration interface.
             * One reconciliation and one reservation per item per boot. */
            if (!reconciled[i] && item->present && item->state == ITEM_UNAVAILABLE)
            {
                station_command_t cmd = {
                    .type = COMMAND_RECONCILE,
                    .item = (item_id_t)i,
                    .command_id = next_command++
                };
                if (xQueueSend(q->command_queue, &cmd, 0) == pdTRUE)
                {
                    reconciled[i] = true;
                }
            }
            else if (!reserved[i] && item->state == ITEM_AVAILABLE)
            {
                station_command_t cmd = {
                    .type = COMMAND_REGISTER_CHECKOUT,
                    .item = (item_id_t)i,
                    .command_id = next_command++,
                    .loan_id = 101U + (uint32_t)i
                };
                if (xQueueSend(q->command_queue, &cmd, 0) == pdTRUE)
                {
                    reserved[i] = true;
                }
            }
#endif
        }
        if (s.lost_events)
        {
            ESP_LOGW(TAG, "Event/reading gaps=%" PRIu32, s.lost_events);
        }
    }
}
