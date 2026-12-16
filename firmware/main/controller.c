#include "controller.h"
#include "config.h"
#include "messages.h"
#include "diagnostics.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "esp_err.h"

static void emit(const station_queues_t *q, station_status_t *s, loan_event_t e)
{
    if (e.type == EVENT_NONE)
    {
        return;
    }
    e.number = s->event_number + 1U;
    if (xQueueSend(q->event_queue, &e, 0) == pdTRUE)
    {
        s->event_number = e.number; /* only queued events are numbered: no holes */
    }
    else
    {
        ++s->lost_events;
        station_data_loss(&s->station);
    }
}

static void publish(const station_queues_t *q, station_status_t *s)
{
    loan_station_t *station = &s->station;
    bool green =
        station_available(station, EQUIPMENT_BOARD) || station_available(station, EQUIPMENT_CABLE);
    bool amber = station->session.mode != SESSION_IDLE;
    bool red = station->fault || station->return_retries[EQUIPMENT_BOARD] ||
               station->return_retries[EQUIPMENT_CABLE];
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        amber |= station->loans[i].active;
        red |= station->slots[i].attention_required || station->slots[i].return_pending ||
               station->loans[i].overdue;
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
    xQueueOverwrite(q->status_queue, s);
}

void controller_task(void *pvParameters)
{
    const station_queues_t *q = pvParameters;
    station_status_t s = {0};
    s.station.recovery_pending = true;
    s.station.loan_duration_s = DEFAULT_LOAN_DURATION_S; /* until the host sets another */
    sensor_event_t reading;
    station_command_t cmd;
    publish(q, &s);
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;)
    {
        ESP_ERROR_CHECK(esp_task_wdt_reset());

        bool dirty = false;
        uint32_t edge_us = 0;
        TickType_t wait = pdMS_TO_TICKS(CONTROL_WAIT_MS);
        if (xQueueReceive(q->sensor_queue, &reading, wait ? wait : 1) == pdTRUE)
        {
            if (reading.sequence != s.sensor_sequence + 1U)
            {
                station_data_loss(&s.station);
                ++s.lost_events;
            }
            for (int pass = 0; pass < 2; ++pass)
            {
                for (int i = 0; i < ITEM_COUNT; ++i)
                {
                    /* Process lifts before insertions, including a retry moved
                     * from a higher-numbered bay into a lower-numbered bay. */
                    if (reading.presence.present[i] != (pass != 0))
                    {
                        continue;
                    }
                    /* Reserve event space before any transition that could close a loan. */
                    if (s.station.slots[i].known &&
                        s.station.slots[i].present != reading.presence.present[i] &&
                        !uxQueueSpacesAvailable(q->event_queue))
                    {
                        station_data_loss(&s.station);
                    }
                    emit(q, &s,
                         station_presence(&s.station, (item_id_t)i, reading.presence.present[i],
                                          reading.timestamp_us, s.station.loan_duration_s));
                }
            }
            s.sensor_sequence = reading.sequence;
            s.sensors_ready = true;
            edge_us = reading.edge_us;
            dirty = true;
        }
        /* Drain older sensor observations before changing session boundaries. */
        bool pending_readings = uxQueueMessagesWaiting(q->sensor_queue) != 0;
        int64_t now = esp_timer_get_time();
        if (!pending_readings)
        {
            loan_event_t expired = session_expire(&s.station, now);
            if (expired.type != EVENT_NONE)
            {
                emit(q, &s, expired);
                dirty = true;
            }
        }
        /* A queued on-time return must be applied before announcing overdue. */
        if (!pending_readings)
        {
            for (int i = 0; i < ITEM_COUNT; ++i)
            {
                loan_event_t e = loan_tick(&s.station.loans[i], now);
                if (e.type != EVENT_NONE)
                {
                    emit(q, &s, e);
                    dirty = true;
                }
            }
        }
        if (!pending_readings && uxQueueSpacesAvailable(q->ack_queue) > 0 &&
            xQueueReceive(q->command_queue, &cmd, 0) == pdTRUE)
        {
            loan_event_t e = {0};
            loan_result_t result = RESULT_INVALID;
            if (cmd.type == COMMAND_GET_STATUS)
            {
                result = RESULT_OK;
            }
            else if (!s.sensors_ready || !uxQueueSpacesAvailable(q->event_queue))
            {
                result = RESULT_NOT_READY;
            }
            else if (cmd.type == COMMAND_RESTORE)
            {
                result = station_restore(&s.station, &cmd.recovery, now, &e);
            }
            else if (cmd.type == COMMAND_RECONCILE)
            {
                result = station_reconcile(&s.station, now, &e);
            }
            else if (cmd.type == COMMAND_START_CHECKOUT || cmd.type == COMMAND_START_RETURN)
            {
                result = session_start(&s.station,
                                       cmd.type == COMMAND_START_CHECKOUT ? SESSION_CHECKOUT
                                                                          : SESSION_RETURN,
                                       cmd.session_id, cmd.borrower_id, SESSION_TIMEOUT_S, now, &e);
            }
            else if (cmd.type == COMMAND_FINISH_SESSION)
            {
                result = session_finish(&s.station, cmd.session_id, now, &e);
            }
            else if (cmd.type == COMMAND_SET_LOAN_DURATION)
            {
                result = station_set_loan_duration(&s.station, cmd.duration_s);
            }
            else if (cmd.type == COMMAND_CLEAR_FAULT)
            {
                result = station_clear_fault(&s.station, now, &e);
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
        diag_output_done(edge_us); /* the LEDs now reflect the switch change */
    }
}
