"""Run the actual controller loop against a deterministic queued-return scenario."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STUBS = {
    "freertos/FreeRTOS.h": """
#pragma once
#include <stdint.h>
#include <stddef.h>
typedef int BaseType_t;
typedef unsigned TickType_t;
#define pdTRUE 1
#define pdMS_TO_TICKS(ms) (ms)
""",
    "freertos/queue.h": """
#pragma once
#include "FreeRTOS.h"
typedef void *QueueHandle_t;
BaseType_t xQueueSend(QueueHandle_t, const void *, TickType_t);
BaseType_t xQueueReceive(QueueHandle_t, void *, TickType_t);
BaseType_t xQueueOverwrite(QueueHandle_t, const void *);
unsigned uxQueueSpacesAvailable(QueueHandle_t);
unsigned uxQueueMessagesWaiting(QueueHandle_t);
""",
    "driver/gpio.h": """
#pragma once
typedef int gpio_num_t;
""",
    "esp_err.h": """
#pragma once
#include <assert.h>
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_ERROR_CHECK(value) assert((value) == ESP_OK)
""",
    "freertos/task.h": """
#pragma once
#include "FreeRTOS.h"
typedef void *TaskHandle_t;
""",
    "esp_task_wdt.h": """
#pragma once
#include <stddef.h>
#include "esp_err.h"
esp_err_t esp_task_wdt_add(void *task);
esp_err_t esp_task_wdt_reset(void);
""",
    "esp_timer.h": """
#pragma once
#include <stdint.h>
int64_t esp_timer_get_time(void);
""",
}
HARNESS = r'''
#include "messages.h"
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>
#include "controller.h"

static jmp_buf done;
static int step = -3;
static int sensor_id, command_id, ack_id, event_id, status_id;
static station_queues_t queues = {
    &sensor_id, &command_id, &status_id, &ack_id, &event_id
};
static station_status_t latest;
static unsigned overdue_count, return_count;
static uint32_t measured_edges;
static uint32_t events_queued;

esp_err_t esp_task_wdt_add(void *task)
{
    (void)task;
    return ESP_OK;
}

esp_err_t esp_task_wdt_reset(void)
{
    return ESP_OK;
}

void diag_output_done(uint32_t edge_us)
{
    measured_edges += edge_us != 0;
}

int64_t esp_timer_get_time(void)
{
    /* Loan begins at 2s and is due at 5s after the explicit duration command.
     * At 6s, two older observations remain: unchanged then return at 4.5s. */
#ifdef MOVE_PENDING_TEST
    return step < 0 ? 0 : step * 1000000LL;
#else
    return step >= 4 ? 6000000LL : (step < 0 ? 0 : step * 1000000LL);
#endif
}

esp_err_t hardware_set_led(station_led_t led, bool enabled)
{
    (void)led;
    (void)enabled;
    return ESP_OK;
}

unsigned uxQueueSpacesAvailable(QueueHandle_t queue)
{
    (void)queue;
    return 64;
}

unsigned uxQueueMessagesWaiting(QueueHandle_t queue)
{
    assert(queue == queues.sensor_queue);
#ifdef MOVE_PENDING_TEST
    return 0;
#else
    return step == 4;
#endif
}

BaseType_t xQueueOverwrite(QueueHandle_t queue, const void *value)
{
    assert(queue == queues.status_queue);
    latest = *(const station_status_t *)value;
    return pdTRUE;
}

BaseType_t xQueueSend(QueueHandle_t queue, const void *value, TickType_t wait)
{
    (void)wait;
    if (queue == queues.event_queue)
    {
        const loan_event_t *event = value;
        assert(event->number == ++events_queued); /* consecutive from 1 */
        overdue_count += event->type == EVENT_OVERDUE;
        if (event->type == EVENT_RETURN)
        {
            ++return_count;
            assert(event->borrower_id == 101);
#ifndef MOVE_PENDING_TEST
            assert(!event->was_overdue);
#endif
        }
    }
    else
    {
        assert(queue == queues.ack_queue);
        assert(((const command_ack_t *)value)->result == RESULT_OK);
    }
    return pdTRUE;
}

BaseType_t xQueueReceive(QueueHandle_t queue, void *value, TickType_t wait)
{
    (void)wait;
    if (queue == queues.sensor_queue)
    {
#ifdef MOVE_PENDING_TEST
        const int last_step = 7;
#else
        const int last_step = 5;
#endif
        if (++step > last_step)
        {
            longjmp(done, 1);
        }
        if (step < 0)
        {
            sensor_event_t initial = {.sequence = (uint32_t)(step + 3)};
            for (int i = 0; i < ITEM_COUNT; ++i) initial.presence.present[i] = true;
            memcpy(value, &initial, sizeof initial);
            return pdTRUE;
        }
        if (step == 1 || step == 3
#ifdef MOVE_PENDING_TEST
            || step == 6
#endif
        )
        {
            return 0;
        }
        sensor_event_t reading = {0};
        for (int i = 0; i < ITEM_COUNT; ++i)
        {
            reading.presence.present[i] = true;
        }
#ifdef MOVE_PENDING_TEST
        /* 101 borrows B02; 102 borrows B01. Early return to B02 is retried
         * into B01 in one snapshot, which visits B01 first by slot number. */
        reading.presence.present[ITEM_B02] = step == 0 || step == 5;
        reading.presence.present[ITEM_B01] = step < 4 || step == 7;
        reading.sequence = step == 0 ? 1 : step == 2 ? 2 : step == 4 ? 3 : step == 5 ? 4 : 5;
        reading.timestamp_us = step * 1000000LL;
#else
        reading.presence.present[ITEM_B01] = step == 0 || step == 5;
        reading.sequence = step == 0 ? 1 : step == 2 ? 2 : step == 4 ? 3 : 4;
        reading.timestamp_us = step == 5 ? 4500000LL : step * 1000000LL;
#endif
        reading.sequence += 2;
        reading.edge_us = step == 5 ? 1U : 0U;
        memcpy(value, &reading, sizeof(reading));
        return pdTRUE;
    }
    assert(queue == queues.command_queue);
    if (step < 0)
    {
        station_command_t initial = {.type = step == -2 ? COMMAND_RESTORE : COMMAND_SET_LOAN_DURATION,
                                     .duration_s = 3, .recovery = {.id = 1}};
        memcpy(value, &initial, sizeof initial);
        return pdTRUE;
    }
#ifdef MOVE_PENDING_TEST
    if (step == 5 || step == 7)
#else
    if (step >= 4)
#endif
    {
        return 0;
    }
    station_command_t command = {.command_id = (uint32_t)step + 1};
#ifdef MOVE_PENDING_TEST
    command.type = step == 0 ? COMMAND_RECONCILE : (step == 1 || step == 3) ? COMMAND_START_CHECKOUT
                                 : (step == 2 || step == 4) ? COMMAND_FINISH_SESSION : COMMAND_START_RETURN;
    command.session_id = step <= 2 ? 1 : step <= 4 ? 2 : 3;
    command.borrower_id = (step == 3 || step == 4) ? 102 : 101;
#else
    command.type = step == 0 ? COMMAND_RECONCILE : step == 1 ? COMMAND_START_CHECKOUT
                                 : step == 2 ? COMMAND_FINISH_SESSION : COMMAND_START_RETURN;
    command.session_id = step == 3 ? 2 : 1;
    command.borrower_id = 101;
#endif
    memcpy(value, &command, sizeof(command));
    return pdTRUE;
}

int main(void)
{
    if (!setjmp(done))
    {
        controller_task(&queues);
    }
    assert(events_queued > 0 && latest.event_number == events_queued);
    assert(measured_edges == 1); /* each timed reading is reported exactly once */
#ifdef MOVE_PENDING_TEST
    assert(return_count == 1);
    assert(!latest.station.slots[ITEM_B02].return_pending);
    assert(!latest.station.return_retries[EQUIPMENT_BOARD]);
    assert(station_available(&latest.station, EQUIPMENT_BOARD) == 1);
    assert(latest.station.loans[1].active && latest.station.loans[1].borrower_id == 102);
    puts("PASS: controller handles pending return moved to lower-numbered bay in one snapshot");
#else
    assert(return_count == 1 && overdue_count == 0);
    puts("PASS: controller drains queued on-time return before overdue checks");
#endif
    assert(!latest.station.loans[0].active && !latest.station.fault);
    return 0;
}
'''

with tempfile.TemporaryDirectory(prefix="labdock-controller-") as temporary:
    directory = Path(temporary)
    for name, contents in STUBS.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    harness = directory / "test.c"
    harness.write_text(HARNESS)
    binary = directory / "test-controller"
    for defines in ([], ["-DMOVE_PENDING_TEST"]):
        subprocess.run(
            ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic",
             "-fsanitize=address,undefined", "-fno-sanitize-recover=all", *defines,
             f"-I{directory}", f"-I{ROOT / 'firmware/main'}",
             str(ROOT / "firmware/main/controller.c"),
             str(ROOT / "firmware/main/loan_manager.c"), str(harness), "-o", str(binary)],
            check=True,
        )
        subprocess.run([str(binary)], check=True)
