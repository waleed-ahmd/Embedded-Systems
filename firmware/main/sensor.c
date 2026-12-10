#include "sensor.h"
#include "config.h"
#include "hardware.h"
#include "messages.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_timer.h"
#include "esp_err.h"

#if !SIMULATE_SENSORS

/*
 * GPIO interrupt handler.
 *
 * Both equipment switches use the same ISR.
 * The task handle is passed through the argument.
 */
static void switch_isr_handler(void *arg)
{
    TaskHandle_t sensor_handle = (TaskHandle_t)arg;

    BaseType_t higher_priority_task_woken = pdFALSE;

    /*
     * Notify the sensor task that a switch changed.
     * All actual processing takes place outside the ISR.
     */
    vTaskNotifyGiveFromISR(
        sensor_handle,
        &higher_priority_task_woken
    );

    /*
     * Request an immediate context switch if a higher
     * priority task has been made ready.
     */
    if (higher_priority_task_woken == pdTRUE)
    {
        portYIELD_FROM_ISR();
    }
}


/*
 * Register interrupts for both occupancy switches.
 */
static void configure_switch_interrupts(void)
{
    TaskHandle_t sensor_handle =
        xTaskGetCurrentTaskHandle();

    ESP_ERROR_CHECK(gpio_install_isr_service(0));

    /*
     * Detect both rising and falling edges so that
     * equipment insertion and removal are detected.
     */
    ESP_ERROR_CHECK(
        gpio_set_intr_type(
            BOARD_SWITCH_GPIO,
            GPIO_INTR_ANYEDGE
        )
    );

    ESP_ERROR_CHECK(
        gpio_set_intr_type(
            CABLE_SWITCH_GPIO,
            GPIO_INTR_ANYEDGE
        )
    );

    ESP_ERROR_CHECK(
        gpio_isr_handler_add(
            BOARD_SWITCH_GPIO,
            switch_isr_handler,
            sensor_handle
        )
    );

    ESP_ERROR_CHECK(
        gpio_isr_handler_add(
            CABLE_SWITCH_GPIO,
            switch_isr_handler,
            sensor_handle
        )
    );

    ESP_ERROR_CHECK(
        gpio_intr_enable(BOARD_SWITCH_GPIO)
    );

    ESP_ERROR_CHECK(
        gpio_intr_enable(CABLE_SWITCH_GPIO)
    );
}


/*
 * Wait until no further switch-edge notifications
 * arrive during the debounce interval.
 */
static void wait_for_stable_inputs(void)
{
    /*
     * Add an extra tick to compensate for the
     * granularity of the FreeRTOS tick.
     */
    const TickType_t debounce_ticks =
        pdMS_TO_TICKS(SENSOR_DEBOUNCE_MS) + 1U;

    while (ulTaskNotifyTake(
               pdTRUE,
               debounce_ticks
           ) != 0U)
    {
        /*
         * Another edge occurred.
         * Restart the debounce interval.
         *
         * Yield for at least one tick to avoid
         * continuously spinning during heavy bouncing.
         */
        vTaskDelay(1);
    }
}

#endif /* !SIMULATE_SENSORS */


/*
 * Read equipment occupancy and publish stable changes
 * to the control task.
 */
void sensor_task(void *pvParameters)
{
    const station_queues_t *queues = pvParameters;

    uint32_t sequence = 0;

    equipment_presence_t previous = {0};

    bool first_reading = true;

#if !SIMULATE_SENSORS

    configure_switch_interrupts();

    /* Debounce the initial physical readings. */
    wait_for_stable_inputs();

#endif

    while (1)
    {
        equipment_presence_t current =
            hardware_read_presence();

        /*
         * Publish the initial reading and subsequent
         * changes only.
         */
        bool changed =
            first_reading ||
            current.board_present != previous.board_present ||
            current.cable_present != previous.cable_present;

        if (changed)
        {
            sensor_event_t event = {
                .presence = current,
                .sequence = ++sequence,
                .timestamp_us = esp_timer_get_time()
            };

            /*
             * The sensor queue has a length of one.
             * Replace an older reading with the latest
             * physical occupancy snapshot.
             */
            xQueueOverwrite(
                queues->sensor_queue,
                &event
            );

            previous = current;
            first_reading = false;
        }

#if SIMULATE_SENSORS

        /*
         * Stage 1 simulator changes the equipment
         * configuration every two seconds.
         */
        vTaskDelay(
            pdMS_TO_TICKS(SIMULATION_PERIOD_MS)
        );

#else

        /*
         * Sleep until an interrupt arrives or until
         * the periodic reconciliation timeout expires.
         */
        ulTaskNotifyTake(
            pdTRUE,
            pdMS_TO_TICKS(SENSOR_RECHECK_MS)
        );

        wait_for_stable_inputs();

#endif
    }
}