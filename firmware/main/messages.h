#ifndef LABDOCK_MESSAGES_H
#define LABDOCK_MESSAGES_H

#include <stdint.h>
#include <stdbool.h>

#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"

#include "hardware.h"

/*
 * A stable equipment reading produced by the sensor task.
 */
typedef struct
{
    equipment_presence_t presence;
    uint32_t sequence;
    int64_t timestamp_us;

} sensor_event_t;


/*
 * Commands that can be sent to the control task.
 *
 * Checkout and return commands will be added in Stage 3.
 */
typedef enum
{
    COMMAND_GET_STATUS

} command_type_t;


typedef struct
{
    command_type_t type;

} station_command_t;


/*
 * Current station status produced by the control task.
 */
typedef struct
{
    equipment_presence_t presence;

    bool sensors_ready;
    bool both_present;

    uint32_t sensor_sequence;
    int64_t timestamp_us;

} station_status_t;


/*
 * Queue handles shared by the application tasks.
 *
 * The queues are created before any task starts.
 */
typedef struct
{
    QueueHandle_t sensor_queue;
    QueueHandle_t command_queue;
    QueueHandle_t status_queue;

} station_queues_t;

#endif /* LABDOCK_MESSAGES_H */