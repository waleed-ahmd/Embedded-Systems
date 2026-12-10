#include "communication.h"
#include "config.h"
#include "messages.h"

#include <inttypes.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_log.h"

static const char *TAG = "COMM";


/*
 * Temporary terminal representation of station status.
 *
 * This function will later be replaced with JSON
 * serialisation for the laptop application.
 */
static void print_status(
    const station_status_t *status
)
{
    if (!status->sensors_ready)
    {
        ESP_LOGI(TAG, "Waiting for sensor readings");

        return;
    }

    ESP_LOGI(
        TAG,
        "Board: %s | Cable: %s | Occupancy: %s | Seq: %" PRIu32,

        status->presence.board_present
            ? "PRESENT" : "MISSING",

        status->presence.cable_present
            ? "PRESENT" : "MISSING",

        status->both_present
            ? "FULL" : "INCOMPLETE",

        status->sensor_sequence
    );
}


/*
 * Handle external communication at a lower priority
 * than sensing and local control.
 */
void communication_task(void *pvParameters)
{
    const station_queues_t *queues = pvParameters;

    station_status_t status;

    TickType_t last_request =
        xTaskGetTickCount();

    ESP_LOGI(TAG, "Communication task started");

    while (1)
    {
        /*
         * Receive and display the latest station status.
         */
        if (xQueueReceive(
                queues->status_queue,
                &status,
                pdMS_TO_TICKS(COMM_WAIT_MS)
            ) == pdTRUE)
        {
            print_status(&status);
        }

        TickType_t now = xTaskGetTickCount();

        /*
         * Temporary internal command generator.
         * Request a fresh status every five seconds.
         *
         * This tests bidirectional queue communication
         * before implementing the external host protocol.
         */
        if ((now - last_request) >=
            pdMS_TO_TICKS(COMM_STATUS_REQUEST_MS))
        {
            station_command_t command = {
                .type = COMMAND_GET_STATUS
            };

            if (xQueueSend(
                    queues->command_queue,
                    &command,
                    0
                ) == pdTRUE)
            {
                ESP_LOGI(TAG, "Status request sent");
            }
            else
            {
                ESP_LOGW(TAG, "Command queue full");
            }

            last_request = now;
        }
    }
}