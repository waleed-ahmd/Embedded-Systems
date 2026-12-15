#include "sensor.h"
#include "config.h"
#include "messages.h"
#include "diagnostics.h"
#include "esp_task_wdt.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_err.h"

#if !SIMULATE_SENSORS
/* Keep interrupts short: debounce and queue operations run in the task. */
static void IRAM_ATTR switch_isr(void *arg)
{
    diag_edge_mark(); /* timestamp the edge for the latency measurement */
    BaseType_t woken = pdFALSE;
    vTaskNotifyGiveFromISR((TaskHandle_t)arg, &woken);
    if (woken)
    {
        portYIELD_FROM_ISR();
    }
}

static void setup_interrupts(void)
{
    TaskHandle_t task = xTaskGetCurrentTaskHandle();
    ESP_ERROR_CHECK(gpio_install_isr_service(0));
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        ESP_ERROR_CHECK(gpio_set_intr_type(switch_pins[i], GPIO_INTR_ANYEDGE));
        ESP_ERROR_CHECK(gpio_isr_handler_add(switch_pins[i], switch_isr, task));
        ESP_ERROR_CHECK(gpio_intr_enable(switch_pins[i]));
    }
}
#endif

void sensor_task(void *pvParameters)
{
    const station_queues_t *q = pvParameters;
    /* Increment for every send attempt so queue overflow is detectable. */
    uint32_t seq = 0;
    bool retry = false;
    bool candidate[ITEM_COUNT] = {false};
    bool stable[ITEM_COUNT] = {false};
    bool ready[ITEM_COUNT] = {false};
    int64_t since[ITEM_COUNT] = {0};
    bool initial = true;
    bool published = false;
    uint32_t edge_us = 0; /* held until a reading carrying it is queued */
#if !SIMULATE_SENSORS
    setup_interrupts();
#endif
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;)
    {
        ESP_ERROR_CHECK(esp_task_wdt_reset());
        diag_hang_point(DIAG_TASK_SENSOR);
        equipment_presence_t raw = hardware_read_presence();
        equipment_presence_t output = {0};
        int64_t now = esp_timer_get_time();
        bool changed = false;
        /* Independent stability windows: bouncing on one slot does not
         * restart the other slot's debounce timer. */
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            if (initial || raw.present[i] != candidate[i])
            {
                candidate[i] = raw.present[i];
                since[i] = now;
            }
            if (now - since[i] >= (int64_t)SENSOR_DEBOUNCE_MS * 1000 &&
                (!ready[i] || stable[i] != candidate[i]))
            {
                stable[i] = candidate[i];
                ready[i] = true;
                changed = true;
            }
        }
        initial = false;
        bool all_ready = true;
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            output.present[i] = stable[i];
            all_ready &= ready[i];
        }
        if (!all_ready)
        {
            changed = false;
        }
        else if (!published)
        {
            changed = true;
            published = true;
        }
        if (changed && edge_us == 0)
        {
            edge_us = diag_edge_take();
        }
        else if (!changed)
        {
            bool settled = true;
            for (int i = 0; i < ITEM_COUNT; ++i)
            {
                settled &= candidate[i] == stable[i];
            }
            if (settled)
            {
                diag_edge_expire(2U * SENSOR_DEBOUNCE_MS * 1000U);
            }
        }
        if (changed || retry)
        {
            sensor_event_t event = {.presence = output,
                                    .sequence = ++seq,
                                    .timestamp_us = esp_timer_get_time(),
                                    .edge_us = edge_us};
            /* FIFO preserves stable transitions under ordinary load.
             * On saturation retry a current snapshot; sequence gap is visible. */
            retry = xQueueSend(q->sensor_queue, &event, 0) != pdTRUE;
            if (!retry)
            {
                edge_us = 0;
            }
        }
        /* Simulated bays never notify, so this just polls every SENSOR_RECHECK_MS. */
        TickType_t wait = pdMS_TO_TICKS(SENSOR_RECHECK_MS);
        ulTaskNotifyTake(pdTRUE, wait ? wait : 1);
        /* Bound work even if a noisy switch continuously triggers interrupts. */
        vTaskDelay(1);
    }
}
