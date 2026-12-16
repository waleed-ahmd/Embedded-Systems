#ifndef LABDOCK_MESSAGES_H
#define LABDOCK_MESSAGES_H

#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "hardware.h"
#include "loan_manager.h"

typedef struct
{
    equipment_presence_t presence;
    uint32_t sequence;
    int64_t timestamp_us;
    uint32_t edge_us; /* first switch edge behind this reading, 0 = none */
} sensor_event_t;

typedef enum
{
    COMMAND_GET_STATUS,
    COMMAND_START_CHECKOUT,
    COMMAND_START_RETURN,
    COMMAND_FINISH_SESSION,
    COMMAND_RECONCILE,
    COMMAND_SET_LOAN_DURATION,
    COMMAND_CLEAR_FAULT,
    COMMAND_RESTORE
} command_type_t;

typedef struct
{
    command_type_t type;
    item_id_t item;
    uint32_t command_id;
    uint32_t session_id;
    uint32_t borrower_id;
    uint32_t duration_s; /* COMMAND_SET_LOAN_DURATION only */
    recovery_snapshot_t recovery;
} station_command_t;

typedef struct
{
    uint32_t command_id;
    loan_result_t result;
} command_ack_t;

typedef struct
{
    loan_station_t station;
    bool sensors_ready;
    uint32_t sensor_sequence;
    uint32_t lost_events;
    uint32_t event_number; /* events queued since boot */
    int64_t timestamp_us;
} station_status_t;

/* Sensor: sensor -> controller. Commands: communication -> controller.
 * ACKs, events and latest status: controller -> communication. */
typedef struct
{
    QueueHandle_t sensor_queue;
    QueueHandle_t command_queue;
    QueueHandle_t status_queue;
    QueueHandle_t ack_queue;
    QueueHandle_t event_queue;
} station_queues_t;

#endif
