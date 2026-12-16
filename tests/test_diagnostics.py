"""Exercise the real timing GPIO implementation with deterministic edge ordering."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STUBS = {
    'freertos/FreeRTOS.h': '''
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <pthread.h>
#define pdTRUE 1
#define configMAX_TASK_NAME_LEN 16
#define pdMS_TO_TICKS(x) (x)
#define portMAX_DELAY 0xffffffff
#define IRAM_ATTR
typedef pthread_mutex_t portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED PTHREAD_MUTEX_INITIALIZER
#define portENTER_CRITICAL_SAFE(mux) pthread_mutex_lock(mux)
#define portEXIT_CRITICAL_SAFE(mux) pthread_mutex_unlock(mux)
''',
    'freertos/task.h': '''
#pragma once
#include "FreeRTOS.h"
typedef void *TaskHandle_t;
typedef struct {unsigned ulRunTimeCounter; unsigned usStackHighWaterMark;} TaskStatus_t;
enum {eRunning};
TaskHandle_t xTaskGetIdleTaskHandleForCore(int);
void vTaskGetInfo(TaskHandle_t,TaskStatus_t*,int,int);
void vTaskDelay(unsigned);
unsigned uxTaskGetNumberOfTasks(void);
void vTaskGetRunTimeStats(char *);
''',
    'driver/gpio.h': '''
#pragma once
#include <stdint.h>
#define GPIO_NUM_23 23
#define GPIO_MODE_OUTPUT 1
typedef struct {uint64_t pin_bit_mask;int mode;} gpio_config_t;
int gpio_config(const gpio_config_t*);
int gpio_set_level(int,int);
''',
    'esp_err.h': '''
#pragma once
#include <assert.h>
#define ESP_ERROR_CHECK(x) assert((x)==0)
''',
    'esp_system.h': '#pragma once\nint esp_reset_reason(void);\n',
    'esp_timer.h': '#pragma once\n#include <stdint.h>\nint64_t esp_timer_get_time(void);\n',
}
HARNESS = r'''
#include "diagnostics.h"
#include "driver/gpio.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static int64_t now;
static int level;
int64_t esp_timer_get_time(void) { return now; }
int gpio_config(const gpio_config_t *c) { (void)c; return 0; }
int gpio_set_level(int pin,int value) { (void)pin; level=value; return 0; }
int esp_reset_reason(void) { return 1; }
TaskHandle_t xTaskGetIdleTaskHandleForCore(int n) { (void)n; return NULL; }
void vTaskGetInfo(TaskHandle_t t,TaskStatus_t *s,int b,int e)
{ (void)t; (void)b; (void)e; *s=(TaskStatus_t){0}; }
void vTaskDelay(unsigned ticks) { (void)ticks; }
static unsigned task_count = 8, format_calls;
static bool format_ok = true;
unsigned uxTaskGetNumberOfTasks(void) { return task_count; }
void vTaskGetRunTimeStats(char *out)
{
    ++format_calls;
    if (format_ok) strcpy(out, "sensor\t123\t5%\r\n");
}

int main(void)
{
    diag_init();
    assert(!level && diag_edge_take() == 0);
    now=100; diag_edge_mark(); uint32_t first=diag_edge_take();
    now=140; diag_edge_mark();
    now=150; diag_output_done(first);
    assert(level); /* New edge still waiting for the sensor. */
    uint32_t second=diag_edge_take();
    assert(second != 0);
    now=200; diag_output_done(second);
    assert(!level);

    now=300; diag_edge_mark(); first=diag_edge_take();
    now=340; diag_edge_mark(); second=diag_edge_take();
    now=350; diag_output_done(first);
    assert(level); /* New edge already queued, rather than pending. */
    diag_output_done(0);
    assert(level);
    now=400; diag_output_done(second);
    assert(!level);

    now=500; diag_edge_mark(); first=diag_edge_take();
    now=540; diag_edge_mark();
    now=700; diag_edge_expire(100);
    assert(level); /* Bounce expired but a queued measurement is unfinished. */
    assert(diag_edge_take() == 0);
    now=750; diag_output_done(first);
    assert(!level);
    now=800; diag_edge_mark();
    now=1000; diag_edge_expire(100);
    assert(!level && diag_edge_take() == 0);

    now=0xffffff00LL; diag_edge_mark(); first=diag_edge_take();
    now=0x100000010LL; diag_output_done(first);
    diag_t figures; diag_collect(&figures);
    assert(!level && figures.latency_last_us == 272);
    now=0x200000000LL; diag_edge_mark(); first=diag_edge_take();
    now=0x200000001LL; diag_output_done(first);
    diag_collect(&figures);
    assert(!level && figures.latency_last_us < 3 && figures.latency_misses == 0);
    unsigned before = figures.latency_samples;
    now=0x200100000LL; diag_edge_mark(); first=diag_edge_take();
    now+=100000; diag_output_done(first);
    diag_collect(&figures);
    assert(figures.latency_samples == before+1 && figures.latency_misses == 0);
    now+=1000; diag_edge_mark(); first=diag_edge_take();
    now+=100001; diag_output_done(first);
    diag_collect(&figures);
    assert(figures.latency_samples == before+2 && figures.latency_misses == 1);
    assert(figures.latency_last_us == 100001 && figures.latency_max_us == 100001);
    puts("PASS: timing GPIO overlap, queued edges, bounce expiry, wrap and coherent deadline counters");
    const char *report;
    assert(diag_runtime_stats(&report) == 0 && report == NULL && format_calls == 0);
    now = 1000000; /* a fresh boot for cumulative statistics */
    size_t n = diag_runtime_stats(&report);
    assert(format_calls == 1 && n == strlen("sensor\t123\t5%\r\n"));
    assert(strcmp(report, "sensor\t123\t5%\r\n") == 0);
    format_ok = false;
    assert(diag_runtime_stats(&report) == 0 && report == NULL && format_calls == 2);
    task_count = 49;
    assert(diag_runtime_stats(&report) == 0 && report == NULL && format_calls == 2);
    puts("PASS: named FreeRTOS formatter, empty report and task-count guard");
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix='labdock-diagnostics-') as temporary:
    directory = Path(temporary)
    for name, body in STUBS.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    harness = directory / 'test.c'
    harness.write_text(HARNESS)
    binary = directory / 'test-diagnostics'
    subprocess.run([
        'cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pedantic', '-pthread',
        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
        f'-I{directory}', f'-I{ROOT / "firmware/main"}',
        str(ROOT / 'firmware/main/diagnostics.c'), str(harness), '-o', str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
