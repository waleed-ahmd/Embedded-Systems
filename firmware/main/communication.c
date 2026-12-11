#include "communication.h"
#include "config.h"
#include "messages.h"
#include "esp_log.h"
#include <inttypes.h>

static const char *TAG = "COMM";
static const char *item_name(item_id_t id)
{
    static const char *const names[] = {"B01", "B02", "B03", "C01", "C02", "C03"};
    return (unsigned)id < ITEM_COUNT ? names[id] : "-";
}

static const char *event_name(loan_event_type_t type)
{
    switch (type)
    {
    case EVENT_CHECKOUT:
        return "CHECKOUT";
    case EVENT_RETURN:
        return "RETURN";
    case EVENT_OVERDUE:
        return "OVERDUE";
    case EVENT_UNEXPECTED_REMOVAL:
        return "UNEXPECTED_REMOVAL";
    case EVENT_UNEXPECTED_RETURN:
        return "UNEXPECTED_RETURN";
    case EVENT_RETURN_PENDING:
        return "RETURN_PENDING";
    case EVENT_RECONCILED:
        return "RECONCILED";
    case EVENT_SESSION_STARTED:
        return "SESSION_STARTED";
    case EVENT_SESSION_FINISHED:
        return "SESSION_FINISHED";
    case EVENT_SESSION_EXPIRED:
        return "SESSION_EXPIRED";
    default:
        return "NONE";
    }
}
#if DEMO_AUTO_CHECKOUT
static unsigned borrower_loans(const loan_station_t *s, uint32_t borrower)
{
    unsigned n = 0;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        if (s->loans[i].active && s->loans[i].borrower_id == borrower)
        {
            ++n;
        }
    }
    return n;
}
/* Commands are advanced only on successful acknowledgement. For physical
 * demo, collect two items per borrower, then return two each in that order. */
static bool demo_command(const loan_station_t *s, unsigned phase, station_command_t *cmd)
{
    *cmd = (station_command_t){.command_id = phase + 1U};
    switch (phase)
    {
    case 0:
        cmd->type = COMMAND_RECONCILE;
        return true;
    case 1:
        cmd->type = COMMAND_START_CHECKOUT;
        cmd->session_id = 1;
        cmd->borrower_id = 101;
        return true;
    case 2:
        cmd->type = COMMAND_FINISH_SESSION;
        cmd->session_id = 1;
        return borrower_loans(s, 101) >= 2;
    case 3:
        cmd->type = COMMAND_START_CHECKOUT;
        cmd->session_id = 2;
        cmd->borrower_id = 102;
        return true;
    case 4:
        cmd->type = COMMAND_FINISH_SESSION;
        cmd->session_id = 2;
        return borrower_loans(s, 102) >= 2;
    case 5:
        cmd->type = COMMAND_START_RETURN;
        cmd->session_id = 3;
        cmd->borrower_id = 101;
        return true;
    case 6:
        cmd->type = COMMAND_FINISH_SESSION;
        cmd->session_id = 3;
        return borrower_loans(s, 101) == 0;
    case 7:
        cmd->type = COMMAND_START_RETURN;
        cmd->session_id = 4;
        cmd->borrower_id = 102;
        return true;
    case 8:
        cmd->type = COMMAND_FINISH_SESSION;
        cmd->session_id = 4;
        return borrower_loans(s, 102) == 0;
    default:
        return false;
    }
}
#endif

void communication_task(void *pvParameters)
{
    const station_queues_t *q = pvParameters;
    station_status_t s = {0};
    command_ack_t ack;
    loan_event_t e;
#if DEMO_AUTO_CHECKOUT
    unsigned phase = 0;
    bool waiting = false;
    bool failed = false;
    ESP_LOGW(TAG, "TEST MODE: fictional borrowers 101 and 102");
#endif
    for (;;)
    {
        while (xQueueReceive(q->ack_queue, &ack, 0) == pdTRUE)
        {
            ESP_LOGI(TAG, "ACK command=%" PRIu32 " result=%d", ack.command_id, (int)ack.result);
#if DEMO_AUTO_CHECKOUT
            if (waiting && ack.command_id == phase + 1U)
            {
                waiting = false;
                if (ack.result == RESULT_OK)
                {
                    ++phase;
                }
                else
                {
                    failed = true;
                    ESP_LOGW(TAG, "Demo stopped: command rejected");
                }
            }
#endif
        }
        while (xQueueReceive(q->event_queue, &e, 0) == pdTRUE)
        {
            if (e.type == EVENT_RETURN_PENDING)
            {
                ESP_LOGW(TAG,
                         "Return at %s awaiting identification: start your return session, "
                         "then lift and replace the item",
                         item_name(e.item));
            }
            ESP_LOGI(TAG,
                     "EVENT %s slot=%s type=%d loan=%" PRIu32 " borrower=%" PRIu32
                     " session=%" PRIu32 " time_us=%" PRId64 " late=%d",
                     event_name(e.type), item_name(e.item), (int)e.equipment_type, e.loan_id,
                     e.borrower_id, e.session_id, e.timestamp_us, e.was_overdue);
        }
        bool fresh = xQueueReceive(q->status_queue, &s, pdMS_TO_TICKS(COMM_WAIT_MS)) == pdTRUE;
        if (!s.sensors_ready)
        {
            continue;
        }
        if (fresh)
        {
            ESP_LOGI(TAG,
                     "Available boards=%u/3 cables=%u/3 session=%" PRIu32 " fault=%d gaps=%" PRIu32,
                     station_available(&s.station, EQUIPMENT_BOARD),
                     station_available(&s.station, EQUIPMENT_CABLE), s.station.session.id,
                     s.station.fault, s.lost_events);
            ESP_LOGI(TAG, "Physically present boards=%u/3 cables=%u/3",
                     station_present(&s.station, EQUIPMENT_BOARD),
                     station_present(&s.station, EQUIPMENT_CABLE));
            for (int i = 0; i < ITEM_COUNT; ++i)
            {
                const loan_t *loan = &s.station.loans[i];
                if (loan->active)
                {
                    ESP_LOGI(TAG,
                             "LOAN id=%" PRIu32 " borrower=%" PRIu32 " type=%d deadline=%" PRId64
                             " overdue=%d",
                             loan->loan_id, loan->borrower_id, (int)loan->type, loan->deadline_us,
                             loan->overdue);
                }
            }
        }
#if DEMO_AUTO_CHECKOUT
        station_command_t cmd;
        if (!failed && !waiting && !s.station.fault && demo_command(&s.station, phase, &cmd))
        {
            waiting = xQueueSend(q->command_queue, &cmd, 0) == pdTRUE;
        }
#endif
    }
}
