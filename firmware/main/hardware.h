#ifndef LABDOCK_HARDWARE_H
#define LABDOCK_HARDWARE_H

#include <stdbool.h>
#include "esp_err.h"

/*
 * Represents the independent occupancy state
 * of the two equipment slots.
 */
typedef struct
{
    bool board_present;
    bool cable_present;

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

#endif /* LABDOCK_HARDWARE_H */