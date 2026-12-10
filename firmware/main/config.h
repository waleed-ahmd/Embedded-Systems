#ifndef LABDOCK_CONFIG_H
#define LABDOCK_CONFIG_H

#include "driver/gpio.h"

/* =========================================================
 * Hardware Configuration
 * ========================================================= */

/* Provisional GPIO assignments for the original ESP32. */
#define LED_GREEN_GPIO       GPIO_NUM_18
#define LED_AMBER_GPIO       GPIO_NUM_19
#define LED_RED_GPIO         GPIO_NUM_21

#define BOARD_SWITCH_GPIO    GPIO_NUM_25
#define CABLE_SWITCH_GPIO    GPIO_NUM_26

/* Reserved for future timing measurements. */
#define TIMING_GPIO          GPIO_NUM_23

/* Enable only the hardware currently available. */
#define USE_GREEN_LED        1
#define USE_AMBER_LED        0
#define USE_RED_LED          0

/*
 * Use simulated equipment readings until the physical
 * switches are connected and tested.
 */
#define SIMULATE_SENSORS     1

/* =========================================================
 * Timing Configuration
 * ========================================================= */

#define SIMULATION_PERIOD_MS     2000U
#define SENSOR_DEBOUNCE_MS       30U
#define CONTROL_DEADLINE_MS      100U
#define DEFAULT_LOAN_DURATION_S  30U

/* =========================================================
 * FreeRTOS Configuration
 * ========================================================= */

#define SENSOR_TASK_PRIORITY     8
#define CONTROL_TASK_PRIORITY    6
#define COMM_TASK_PRIORITY       4

#endif /* LABDOCK_CONFIG_H */