#pragma once

/*
 * Evidence of timing and resource use: switch-to-output latency, the TIMING_GPIO
 * pulse, per-task CPU load and stack headroom, and a low-priority load task for
 * the overload test.
 */
#include <stdbool.h>
#include <stdint.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "proto.h"

void diag_init(void);

/* A switch moved (ISR or simulator). Only the first edge of a burst is kept. */
void diag_edge_mark(void);
/* The time of that edge, or 0 if none. The caller now owns the measurement. */
uint32_t diag_edge_take(void);
/* Drop an edge older than max_age_us: the switch bounced back and nothing changed. */
void diag_edge_expire(uint32_t max_age_us);
/* The outputs reflect the change that started at edge_us (0: nothing to measure). */
void diag_output_done(uint32_t edge_us);

/* Tell diagnostics which task is which (DIAG_TASK_* in proto.h). */
void diag_register_task(int index, TaskHandle_t task);
/* CPU load is measured since the previous call. */
void diag_collect(diag_t *out);
/* On-demand debug snapshot; communication task only. 0 means unavailable.
 * The returned buffer is valid until the next call. */
size_t diag_runtime_stats(const char **report);

void diag_set_load(bool on);
/* Watchdog test: ask a station task (DIAG_TASK_*) to stop for good. */
void diag_request_hang(int index);
/* Each station task calls this once per loop. Never returns if a hang was asked for. */
void diag_hang_point(int index);
void load_task(void *pvParameters);
