#pragma once

#include <stdbool.h>
#include "esp_err.h"
#include "driver/gpio.h"
#include "loan_manager.h"
extern const gpio_num_t switch_pins[ITEM_COUNT];

/*
 * Represents the independent occupancy state
 * of the four equipment slots.
 */
typedef struct
{
    bool present[ITEM_COUNT];

} equipment_presence_t;

/*
 * Identifies the station's individual LED indicators.
 */
typedef enum
{
    LED_GREEN,
    LED_AMBER,
    LED_RED

} station_led_t;

/*
 * Initialise the enabled hardware peripherals.
 */
esp_err_t hardware_init(void);

/*
 * Turn an individual LED on or off.
 */
esp_err_t hardware_set_led(station_led_t led, bool enabled);

/*
 * Read the current equipment presence.
 *
 * The readings are simulated or physical depending
 * on the configuration in config.h.
 */
equipment_presence_t hardware_read_presence(void);

/*
 * Simulated builds only: set one bay present or empty (host SIM_BAY command).
 * Returns ESP_ERR_NOT_SUPPORTED with real switches, ESP_ERR_INVALID_ARG for a bad bay.
 */
esp_err_t hardware_sim_set(item_id_t bay, bool present);
