#include "diagnostics.h"
#include "config.h"

#include <stdatomic.h>
#include <string.h>
#include "driver/gpio.h"
#include "esp_err.h"
#include "esp_system.h"
#include "esp_timer.h"

/* The ISR/simulator and controller can update the timing GPIO on different
 * cores. Protect the timestamp, in-flight count and GPIO as one operation. */
static portMUX_TYPE edge_lock = portMUX_INITIALIZER_UNLOCKED;
static unsigned pending_edge_us; /* 0 = no edge waiting */
static unsigned edges_in_flight;

/* Controller writes, communication reads. The same short critical section
 * protects the complete snapshot so a new sample cannot be counted with an
 * older last/max/miss value. No formatting or network I/O in this update. */
static unsigned latency_last_us, latency_max_us, latency_samples, latency_misses;

static atomic_bool load_on;
static atomic_uint hang_mask;
static TaskHandle_t tasks[DIAG_TASK_COUNT];

void diag_init(void)
{
    gpio_config_t config = {.pin_bit_mask = 1ULL << TIMING_GPIO, .mode = GPIO_MODE_OUTPUT};
    ESP_ERROR_CHECK(gpio_config(&config));
    ESP_ERROR_CHECK(gpio_set_level(TIMING_GPIO, 0));
}

void IRAM_ATTR diag_edge_mark(void)
{
    portENTER_CRITICAL_SAFE(&edge_lock);
    if (pending_edge_us == 0)
    {
        unsigned now = (unsigned)esp_timer_get_time();
        /* Reserve zero without moving the timestamp into the future. */
        pending_edge_us = now ? now : UINT32_MAX;
        gpio_set_level(TIMING_GPIO, 1);
    }
    portEXIT_CRITICAL_SAFE(&edge_lock);
}

uint32_t diag_edge_take(void)
{
    portENTER_CRITICAL_SAFE(&edge_lock);
    unsigned edge = pending_edge_us;
    if (edge != 0)
    {
        pending_edge_us = 0;
        ++edges_in_flight;
    }
    portEXIT_CRITICAL_SAFE(&edge_lock);
    return edge;
}

void diag_edge_expire(uint32_t max_age_us)
{
    portENTER_CRITICAL_SAFE(&edge_lock);
    if (pending_edge_us != 0 && (unsigned)esp_timer_get_time() - pending_edge_us > max_age_us)
    {
        pending_edge_us = 0;
        if (edges_in_flight == 0)
        {
            gpio_set_level(TIMING_GPIO, 0);
        }
    }
    portEXIT_CRITICAL_SAFE(&edge_lock);
}

void diag_output_done(uint32_t edge_us)
{
    if (edge_us == 0)
    {
        return;
    }
    unsigned latency = (unsigned)esp_timer_get_time() - edge_us;
    portENTER_CRITICAL_SAFE(&edge_lock);
    if (edges_in_flight != 0)
    {
        --edges_in_flight;
    }
    /* Finishing one reading must not end a newer edge's timing pulse. */
    if (pending_edge_us == 0 && edges_in_flight == 0)
    {
        gpio_set_level(TIMING_GPIO, 0);
    }
    latency_last_us = latency;
    if (latency > latency_max_us)
    {
        latency_max_us = latency;
    }
    if (latency > CONTROL_DEADLINE_MS * 1000U)
    {
        ++latency_misses;
    }
    ++latency_samples;
    portEXIT_CRITICAL_SAFE(&edge_lock);
}

void diag_register_task(int index, TaskHandle_t task)
{
    tasks[index] = task;
}

void diag_collect(diag_t *out)
{
    static uint32_t previous_run[DIAG_TASK_COUNT];
    static uint32_t previous_time;
    uint32_t now = (uint32_t)esp_timer_get_time(); /* the run-time stats clock */
    uint32_t elapsed = now - previous_time;
    previous_time = now;

    portENTER_CRITICAL_SAFE(&edge_lock);
    *out = (diag_t){
        .latency_last_us = latency_last_us,
        .latency_max_us = latency_max_us,
        .latency_samples = latency_samples,
        .latency_misses = latency_misses,
        .load_on = atomic_load(&load_on),
    };
    portEXIT_CRITICAL_SAFE(&edge_lock);
    out->reset_reason = (uint8_t)esp_reset_reason();
    for (int i = 0; i < DIAG_TASK_COUNT; ++i)
    {
        TaskHandle_t task = i == DIAG_TASK_IDLE0   ? xTaskGetIdleTaskHandleForCore(0)
                            : i == DIAG_TASK_IDLE1 ? xTaskGetIdleTaskHandleForCore(1)
                                                   : tasks[i];
        TaskStatus_t info;
        vTaskGetInfo(task, &info, pdTRUE, eRunning);
        uint32_t run = (uint32_t)info.ulRunTimeCounter;
        if (elapsed != 0)
        {
            uint64_t permille = (uint64_t)(run - previous_run[i]) * 1000U / elapsed;
            out->cpu_permille[i] = permille > 1000U ? 1000U : (uint16_t)permille;
        }
        previous_run[i] = run;
        if (i < DIAG_STACK_COUNT)
        {
            out->stack_free[i] = (uint16_t)info.usStackHighWaterMark; /* bytes in ESP-IDF */
        }
    }
}

size_t diag_runtime_stats(const char **report)
{
    /* ESP-IDF's legacy formatter takes no buffer length. The fixed station
     * has far fewer than 48 tasks, including Wi-Fi/system tasks. Allow ample
     * extra rows for transient SDK tasks and refuse unexpectedly large sets.
     * Keep this buffer off the communication task's stack. */
    static char buffer[RUNTIME_STATS_MAX_BYTES];
    enum { TASK_LIMIT = 48 };
    _Static_assert(TASK_LIMIT * (configMAX_TASK_NAME_LEN + 48) < sizeof buffer,
                   "runtime statistics buffer too small");
    *report = NULL;
    /* The configured 32-bit microsecond clock is only valid before wrap. */
    if (esp_timer_get_time() >= UINT32_MAX || uxTaskGetNumberOfTasks() > TASK_LIMIT)
    {
        return 0;
    }
    memset(buffer, 0, sizeof buffer);
    vTaskGetRunTimeStats(buffer); /* explicitly required for the resource slide */
    const char *end = memchr(buffer, '\0', sizeof buffer);
    if (!end || end == buffer || esp_timer_get_time() >= UINT32_MAX ||
        uxTaskGetNumberOfTasks() > TASK_LIMIT)
    {
        return 0;
    }
    *report = buffer;
    return (size_t)(end - buffer);
}

void diag_set_load(bool on)
{
    atomic_store(&load_on, on);
}

void diag_request_hang(int index)
{
    atomic_fetch_or(&hang_mask, 1U << index);
}

void diag_hang_point(int index)
{
    /* As in L12: block forever, which only the watchdog can notice. */
    while (atomic_load(&hang_mask) & (1U << index))
    {
        vTaskDelay(portMAX_DELAY);
    }
}

void load_task(void *pvParameters)
{
    (void)pvParameters;
    for (;;)
    {
        if (!atomic_load(&load_on))
        {
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }
        int64_t end = esp_timer_get_time() + (int64_t)LOAD_BURST_MS * 1000;
        while (esp_timer_get_time() < end)
        {
        }
        vTaskDelay(1); /* let the idle task run so its watchdog stays fed */
    }
}
