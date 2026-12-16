#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"

#include "esp_log.h"
#include "esp_err.h"

#include "config.h"
#include "hardware.h"
#include "messages.h"

#include "sensor.h"
#include "controller.h"
#include "communication.h"
#include "diagnostics.h"
#include "esp_task_wdt.h"

_Static_assert(portNUM_PROCESSORS == 2, "LabDock requires a dual-core ESP32 build");

static const char *TAG = "LABDOCK";

/*
 * Static lifetime ensures the queue handles remain
 * valid after app_main() returns.
 */
static station_queues_t queues;

/*
 * Create all inter-task communication queues
 * before starting any application tasks.
 */
static void create_queues(void)
{
    queues.sensor_queue = xQueueCreate(SENSOR_QUEUE_LENGTH, sizeof(sensor_event_t));

    queues.command_queue = xQueueCreate(COMMAND_QUEUE_LENGTH, sizeof(station_command_t));

    queues.status_queue = xQueueCreate(STATUS_QUEUE_LENGTH, sizeof(station_status_t));

    queues.ack_queue = xQueueCreate(ACK_QUEUE_LENGTH, sizeof(command_ack_t));

    queues.event_queue = xQueueCreate(EVENT_QUEUE_LENGTH, sizeof(loan_event_t));

    /*
     * Stop startup if any queue allocation fails.
     */
    ESP_ERROR_CHECK(queues.sensor_queue != NULL && queues.command_queue != NULL &&
                            queues.status_queue != NULL && queues.ack_queue != NULL &&
                            queues.event_queue != NULL
                        ? ESP_OK
                        : ESP_ERR_NO_MEM);

    ESP_LOGI(TAG, "All queues created");
}

/* Reset the chip, rather than only log, when a watched task stops running. */
static void configure_watchdog(void)
{
    esp_task_wdt_config_t config = {
        .timeout_ms = WATCHDOG_TIMEOUT_MS,
        .idle_core_mask = (1U << portNUM_PROCESSORS) - 1U,
        .trigger_panic = true,
    };
    ESP_ERROR_CHECK(esp_task_wdt_reconfigure(&config));
}

static void start_task(TaskFunction_t function, const char *name, uint32_t stack,
                       UBaseType_t priority, BaseType_t core, int diag_index)
{
    TaskHandle_t handle = NULL;
    BaseType_t result =
        xTaskCreatePinnedToCore(function, name, stack, &queues, priority, &handle, core);
    ESP_ERROR_CHECK(result == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(xTaskGetCoreID(handle) == core ? ESP_OK : ESP_ERR_INVALID_STATE);
    diag_register_task(diag_index, handle);
}

/*
 * Create the three application tasks with distinct priorities according to
 * their responsibilities, plus the idle-until-asked overload test task.
 */
static void create_tasks(void)
{
    start_task(controller_task, "controller", CONTROL_TASK_STACK_SIZE, CONTROL_TASK_PRIORITY,
               REALTIME_CORE, DIAG_TASK_CONTROLLER);
    start_task(load_task, "load", LOAD_TASK_STACK_SIZE, LOAD_TASK_PRIORITY, REALTIME_CORE,
               DIAG_TASK_LOAD);
    start_task(sensor_task, "sensor", SENSOR_TASK_STACK_SIZE, SENSOR_TASK_PRIORITY, REALTIME_CORE,
               DIAG_TASK_SENSOR);
    /* Last: it answers diagnostics requests, so every handle must be registered. */
    start_task(communication_task, "communication", COMM_TASK_STACK_SIZE, COMM_TASK_PRIORITY,
               COMM_CORE, DIAG_TASK_COMM);

    ESP_LOGI(TAG, "All application tasks created");
}

void app_main(void)
{
    ESP_LOGI(TAG, "================================");
    ESP_LOGI(TAG, "LabDock RT");
    ESP_LOGI(TAG, "================================");

    ESP_ERROR_CHECK(hardware_init());
    diag_init();
    configure_watchdog();

    create_queues();

    create_tasks();

    ESP_LOGI(TAG, "Station initialisation complete");

    /*
     * app_main can now return.
     * The FreeRTOS scheduler continues running
     * our three application tasks.
     */
}
