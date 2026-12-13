#pragma once

#include "driver/gpio.h"

/* =========================================================
 * Hardware Configuration
 * ========================================================= */

/* Provisional GPIO assignments for the original ESP32. */
#define LED_GREEN_GPIO GPIO_NUM_18
#define LED_AMBER_GPIO GPIO_NUM_19
#define LED_RED_GPIO GPIO_NUM_21

#define B01_SWITCH_GPIO GPIO_NUM_25
#define B02_SWITCH_GPIO GPIO_NUM_26
#define B03_SWITCH_GPIO GPIO_NUM_27
#define C01_SWITCH_GPIO GPIO_NUM_13
#define C02_SWITCH_GPIO GPIO_NUM_16
#define C03_SWITCH_GPIO GPIO_NUM_17

/* Reserved for future timing measurements. */
#define TIMING_GPIO GPIO_NUM_23

/* Enable only the hardware currently available. */
#define USE_GREEN_LED 1
#define USE_AMBER_LED 0
#define USE_RED_LED 0

/*
 * Use simulated equipment readings until the physical
 * switches are connected and tested.
 */
#define SIMULATE_SENSORS 1

/* =========================================================
 * Timing Configuration
 * ========================================================= */

#define SENSOR_DEBOUNCE_MS 30U
#define CONTROL_DEADLINE_MS 100U
/* Test-only 3 s loans so overdue shows quickly; disable for real student use. */
#define DEMO_SHORT_LOANS 1
#define STANDARD_LOAN_DURATION_S (2U * 60U * 60U)
#if DEMO_SHORT_LOANS
#define DEFAULT_LOAN_DURATION_S 3U
#else
#define DEFAULT_LOAN_DURATION_S STANDARD_LOAN_DURATION_S
#endif
#define SESSION_TIMEOUT_S 60U

/* =========================================================
 * FreeRTOS Configuration
 * ========================================================= */

#define SENSOR_TASK_PRIORITY 8
#define CONTROL_TASK_PRIORITY 6
#define COMM_TASK_PRIORITY 4

/* =========================================================
 * Task Stack Configuration (bytes in ESP-IDF)
 * ========================================================= */

#define SENSOR_TASK_STACK_SIZE 4096U
#define CONTROL_TASK_STACK_SIZE 4096U
#define COMM_TASK_STACK_SIZE 4096U

/* =========================================================
 * Queue Configuration
 * ========================================================= */

#define SENSOR_QUEUE_LENGTH 32U
#define STATUS_QUEUE_LENGTH 1U
#define COMMAND_QUEUE_LENGTH 8U
#define ACK_QUEUE_LENGTH 8U
#define EVENT_QUEUE_LENGTH 64U

/* =========================================================
 * Task Timing Configuration
 * ========================================================= */

#define CONTROL_WAIT_MS 20U
#define SENSOR_RECHECK_MS 10U
#define COMM_WAIT_MS 20U /* longest wait for UART bytes: bounds ACK latency */

/* =========================================================
 * Host Protocol Configuration
 * ========================================================= */

/* UART_NUM_0 is the FireBeetle's USB port (driver/uart.h, included by communication.c
 * so the native controller test doesn't need a uart stub). */
#define PROTO_UART UART_NUM_0
#define PROTO_BAUD 115200
#define UART_RX_BUFFER_SIZE 1024U
#define STATUS_PERIOD_MS 1000U /* heartbeat: a host that connects gets a snapshot within 1 s */
