#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_log.h"
#include "esp_err.h"

#include "config.h"
#include "hardware.h"

static const char *TAG = "LABDOCK";


void app_main(void)
{
    ESP_LOGI(TAG, "================================");
    ESP_LOGI(TAG, "LabDock RT");
    ESP_LOGI(TAG, "Stage 1 - Hardware Test");
    ESP_LOGI(TAG, "================================");

    /* Initialise the station hardware. */
    ESP_ERROR_CHECK(hardware_init());

    /*
     * Temporary hardware testing loop.
     *
     * This will be replaced by dedicated FreeRTOS tasks
     * during Stage 2.
     */
    while (1)
    {
        equipment_presence_t presence =
            hardware_read_presence();

        ESP_LOGI(TAG, "Board: %s | Cable: %s",
                 presence.board_present
                     ? "PRESENT" : "MISSING",

                 presence.cable_present
                     ? "PRESENT" : "MISSING");

        /*
         * For this hardware test, illuminate the green
         * LED only when both equipment slots are occupied.
         *
         * This is not yet the final loan-state logic.
         */
        bool both_present =
            presence.board_present &&
            presence.cable_present;

#if USE_GREEN_LED
        ESP_ERROR_CHECK(
            hardware_set_led(LED_GREEN, both_present)
        );
#endif

        ESP_LOGI(TAG, "Hardware test: %s",
                 both_present
                     ? "BOTH ITEMS PRESENT"
                     : "EQUIPMENT MISSING");

        /*
         * Block the current task between test readings,
         * allowing other FreeRTOS tasks to execute.
         */
        vTaskDelay(
            pdMS_TO_TICKS(SIMULATION_PERIOD_MS)
        );
    }
}