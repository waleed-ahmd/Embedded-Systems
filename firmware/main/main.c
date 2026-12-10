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
    queues.sensor_queue = xQueueCreate(
        SENSOR_QUEUE_LENGTH,
        sizeof(sensor_event_t)
    );

    queues.command_queue = xQueueCreate(
        COMMAND_QUEUE_LENGTH,
        sizeof(station_command_t)
    );

    queues.status_queue = xQueueCreate(
        STATUS_QUEUE_LENGTH,
        sizeof(station_status_t)
    );

    queues.ack_queue = xQueueCreate(
        ACK_QUEUE_LENGTH,
        sizeof(command_ack_t)
    );

    queues.event_queue = xQueueCreate(
        EVENT_QUEUE_LENGTH,
        sizeof(loan_event_t)
    );

    /*
     * Stop startup if any queue allocation fails.
     */
    ESP_ERROR_CHECK(
        queues.sensor_queue != NULL &&
        queues.command_queue != NULL &&
        queues.status_queue != NULL &&
        queues.ack_queue != NULL &&
        queues.event_queue != NULL
            ? ESP_OK
            : ESP_ERR_NO_MEM
    );

    ESP_LOGI(TAG, "All queues created");
}


/*
 * Create the three application tasks with distinct
 * priorities according to their responsibilities.
 */
static void create_tasks(void)
{
    BaseType_t result;

    result = xTaskCreate(
        controller_task,
        "controller",
        CONTROL_TASK_STACK_SIZE,
        &queues,
        CONTROL_TASK_PRIORITY,
        NULL
    );

    ESP_ERROR_CHECK(
        result == pdPASS ? ESP_OK : ESP_ERR_NO_MEM
    );


    result = xTaskCreate(
        communication_task,
        "communication",
        COMM_TASK_STACK_SIZE,
        &queues,
        COMM_TASK_PRIORITY,
        NULL
    );

    ESP_ERROR_CHECK(
        result == pdPASS ? ESP_OK : ESP_ERR_NO_MEM
    );


    result = xTaskCreate(
        sensor_task,
        "sensor",
        SENSOR_TASK_STACK_SIZE,
        &queues,
        SENSOR_TASK_PRIORITY,
        NULL
    );

    ESP_ERROR_CHECK(
        result == pdPASS ? ESP_OK : ESP_ERR_NO_MEM
    );

    ESP_LOGI(TAG, "All application tasks created");
}


void app_main(void)
{
    ESP_LOGI(TAG, "================================");
    ESP_LOGI(TAG, "LabDock RT");
    ESP_LOGI(TAG, "Stage 3 - Independent Loan Management");
    ESP_LOGI(TAG, "================================");

    ESP_ERROR_CHECK(hardware_init());

    create_queues();

    create_tasks();

    ESP_LOGI(TAG, "Station initialisation complete");

    /*
     * app_main can now return.
     * The FreeRTOS scheduler continues running
     * our three application tasks.
     */
}
