#include "controller.h"
#include "config.h"
#include "hardware.h"
#include "messages.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_timer.h"
#include "esp_err.h"


/*
 * Update the station's local indicators.
 *
 * Stage 2 only represents equipment occupancy.
 * Full loan-state behaviour will be added in Stage 3.
 */
static void update_indicators(
    const station_status_t *status
)
{
#if USE_GREEN_LED

    ESP_ERROR_CHECK(
        hardware_set_led(
            LED_GREEN,
            status->sensors_ready &&
            status->both_present
        )
    );

#endif

#if USE_AMBER_LED

    ESP_ERROR_CHECK(
        hardware_set_led(LED_AMBER, false)
    );

#endif

#if USE_RED_LED

    ESP_ERROR_CHECK(
        hardware_set_led(
            LED_RED,
            status->sensors_ready &&
            !status->both_present
        )
    );

#endif
}


/*
 * Publish a snapshot of the current station state.
 */
static void publish_status(
    const station_queues_t *queues,
    station_status_t *status
)
{
    status->timestamp_us = esp_timer_get_time();

    /*
     * Never block control while waiting for the
     * communication task to consume status.
     */
    xQueueOverwrite(
        queues->status_queue,
        status
    );
}


/*
 * Main station control task.
 *
 * This task is the sole owner of station status.
 */
void controller_task(void *pvParameters)
{
    const station_queues_t *queues = pvParameters;

    station_status_t status = {0};

    sensor_event_t sensor_event;
    station_command_t command;

    update_indicators(&status);

    publish_status(queues, &status);

    while (1)
    {
        /*
         * Wait for a sensor reading, but use a bounded
         * timeout so that commands and future loan
         * deadlines can also be processed.
         */
        if (xQueueReceive(
                queues->sensor_queue,
                &sensor_event,
                pdMS_TO_TICKS(CONTROL_WAIT_MS)
            ) == pdTRUE)
        {
            status.presence = sensor_event.presence;

            status.sensors_ready = true;

            status.both_present =
                sensor_event.presence.board_present &&
                sensor_event.presence.cable_present;

            status.sensor_sequence =
                sensor_event.sequence;

            update_indicators(&status);

            publish_status(queues, &status);
        }

        /*
         * Check for one incoming command per iteration.
         * Do not block while checking the command queue.
         */
        if (xQueueReceive(
                queues->command_queue,
                &command,
                0
            ) == pdTRUE)
        {
            switch (command.type)
            {
                case COMMAND_GET_STATUS:

                    publish_status(queues, &status);

                    break;

                default:
                    break;
            }
        }

        /*
         * Loan deadline checks and the state machine
         * will be introduced here in Stage 3.
         */
    }
}