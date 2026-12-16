/*
 * Laptop <-> station protocol over USB serial: framing, CRC and message packing.
 *
 * Frame on the wire:   COBS( message bytes + CRC-16 ) followed by 0x00
 * Message bytes:       version(1) type(1) seq(2, LE) payload(0..MSG_MAX_PAYLOAD)
 * CRC:                 CRC-16/CCITT-FALSE over the message bytes, little-endian
 *
 * Pure C, no ESP-IDF: the same file builds on a laptop (tests/test_proto.c),
 * and host/agent.py implements the same rules in Python.
 */
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include "loan_manager.h"

#define PROTO_VERSION 4
#define MSG_HEADER_LEN 4
#define MSG_MAX_PAYLOAD 128 /* STATUS needs 49 + 14 * 4 = 105 */
#define MSG_MAX_LEN (MSG_HEADER_LEN + MSG_MAX_PAYLOAD)
#define FRAME_MAX_RAW (MSG_MAX_LEN + 2)                          /* + CRC */
#define FRAME_MAX_WIRE (FRAME_MAX_RAW + FRAME_MAX_RAW / 254 + 2) /* COBS overhead + 0x00 */

#define STATUS_FIXED_LEN 49 /* includes the accepted recovery token */
#define STATUS_LOAN_LEN 14  /* bytes per active loan */
#define EVENT_LEN 32
#define EVENT_REPLAY_BATCH 16 /* events sent for one GET_EVENTS */
#define DIAG_LEN 38
#define RUNTIME_STATS_MAX_BYTES 4096 /* including the terminating NUL, not sent */
#define RUNTIME_STATS_HEADER_LEN 6 /* request seq, offset, total length: u16 each */

/* Order of the tasks in DIAG. The first DIAG_STACK_COUNT also report free stack. */
enum
{
    DIAG_TASK_SENSOR,
    DIAG_TASK_CONTROLLER,
    DIAG_TASK_COMM,
    DIAG_TASK_LOAD,
    DIAG_TASK_IDLE0,
    DIAG_TASK_IDLE1,
    DIAG_TASK_COUNT
};
#define DIAG_STACK_COUNT DIAG_TASK_IDLE0
#define NO_BAY 0xFF /* EVENT bay field for events without a bay */

/* STATUS flags byte */
#define FLAG_SENSORS_READY (1u << 0)
#define FLAG_RECONCILED (1u << 1)
#define FLAG_FAULT (1u << 2)
#define FLAG_DATA_LOSS (1u << 3) /* sticky until restart and verified reconciliation */

#define FLAG_RECOVERY_PENDING (1u << 4)

/* message types */
enum
{
    MSG_STATUS = 0x01,            /* device -> host: station snapshot             */
    MSG_EVENT = 0x02,             /* device -> host: one loan event               */
    MSG_ACK = 0x03,               /* device -> host: u16 acked_seq, u8 status     */
    MSG_GET_STATUS = 0x04,        /* host -> device: no payload                   */
    MSG_RECONCILE = 0x05,         /* host -> device: no payload                   */
    MSG_START_CHECKOUT = 0x06,    /* host -> device: u32 session_id, u32 borrower */
    MSG_START_RETURN = 0x07,      /* host -> device: u32 session_id, u32 borrower */
    MSG_FINISH_SESSION = 0x08,    /* host -> device: u32 session_id               */
    /* 0x09 reserved: removed simulated bay command. */
    MSG_SET_LOAN_DURATION = 0x0A, /* host -> device: u32 seconds for new loans */
    MSG_CLEAR_FAULT = 0x0B,       /* host -> device: no payload; holder checked */
    MSG_GET_DIAG = 0x0C,          /* host -> device: no payload; answered with DIAG */
    MSG_SET_LOAD = 0x0D,          /* host -> device: u8 on, overload test task  */
    MSG_DIAG = 0x0E,              /* device -> host: timing and resource figures */
    MSG_GET_EVENTS = 0x0F,        /* host -> device: u32 last event number it has */
    /* 0x10 reserved: removed deliberate task hang command. */
    MSG_GET_RUNTIME_STATS = 0x11, /* host -> device: no payload                  */
    MSG_RUNTIME_STATS = 0x12,     /* device -> host: chunk of FreeRTOS text      */
    MSG_RESTORE = 0x13,          /* host -> device: atomic, boot-bound loan snapshot */
};

/* ACK status */
enum
{
    ACK_OK = 0,
    ACK_BAD_VERSION = 1,
    ACK_BAD_TYPE = 2,
    ACK_BAD_VALUE = 3,
    ACK_BUSY = 4,          /* command queue full: retry later */
    ACK_NOT_READY = 5,     /* not reconciled, fault, or a session already open */
    ACK_NOT_AVAILABLE = 6, /* nothing left to borrow */
    ACK_MISMATCH = 7,      /* wrong session id, or no loans for this borrower */
};

typedef struct
{
    uint8_t version;
    uint8_t type;
    uint16_t seq;
    uint8_t payload[MSG_MAX_PAYLOAD];
    uint8_t payload_len;
} msg_t;

/* A checked command from the host. Only the fields its type uses are set. */
typedef struct
{
    uint8_t type;
    uint16_t seq;
    uint32_t session_id;
    uint32_t borrower_id;
    uint32_t duration_s;
    bool load_on;
    uint32_t after_event;
    recovery_snapshot_t recovery;
} proto_cmd_t;

/* Timing and resource figures for one DIAG message. */
typedef struct
{
    uint32_t latency_last_us, latency_max_us; /* switch edge to outputs updated */
    uint32_t latency_samples, latency_misses; /* misses: over the control deadline */
    uint16_t stack_free[DIAG_STACK_COUNT];    /* bytes never used */
    uint16_t cpu_permille[DIAG_TASK_COUNT];   /* of one core, since the last DIAG */
    uint8_t load_on;
    uint8_t reset_reason; /* esp_reset_reason_t */
} diag_t;

/* What STATUS says about this boot and its event history. */
typedef struct
{
    uint32_t boot_id;      /* random per boot: event numbers restart with it */
    uint32_t first_event;  /* oldest number still buffered, 0 = none */
    uint32_t newest_event; /* events reflected in this snapshot */
    uint8_t reset_reason;  /* esp_reset_reason_t */
} history_t;

/* ---- building blocks ---- */
uint16_t crc16_ccitt(const uint8_t *data, size_t len);
size_t cobs_encode(const uint8_t *in, size_t len, uint8_t *out);
int cobs_decode(const uint8_t *in, size_t len, uint8_t *out, size_t out_max);

/* ---- explicit little-endian serialisation ---- */
static inline void put_u16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static inline void put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline uint16_t get_u16(const uint8_t *p)
{
    return (uint16_t)(p[0] | p[1] << 8);
}

static inline uint32_t get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* ---- whole frames ---- */
/* msg -> wire bytes (COBS, CRC, trailing 0x00). Returns bytes written. */
size_t frame_encode(const msg_t *m, uint8_t out[FRAME_MAX_WIRE]);

/* Byte-at-a-time receiver: feed every received byte in. */
typedef struct
{
    uint8_t buf[FRAME_MAX_WIRE];
    size_t n;
    bool overflow;
    /* statistics: worth reporting, they show link quality */
    uint32_t good, bad_crc, bad_cobs, too_long;
} frame_rx_t;

void frame_rx_init(frame_rx_t *rx);
/* Returns true when *m holds a complete, CRC-checked message. */
bool frame_rx_byte(frame_rx_t *rx, uint8_t byte, msg_t *m);

/* ---- this project's messages ---- */
void msg_ack(msg_t *m, uint16_t seq, uint16_t acked_seq, uint8_t status);
/* Snapshot of the station. now_us is the device uptime used for t_ms and time left. */
void msg_status(msg_t *m, uint16_t seq, const loan_station_t *s, int64_t now_us, bool sensors_ready,
                uint32_t lost_events, const history_t *history);
void msg_event(msg_t *m, uint16_t seq, const loan_event_t *e, uint32_t boot_id);
void msg_diag(msg_t *m, uint16_t seq, const diag_t *d);

/* Checks version, type, payload length and values. Returns ACK_OK and fills *cmd,
 * or the ACK status to send back. */
uint8_t proto_parse_command(const msg_t *m, proto_cmd_t *cmd);
/* Controller result -> ACK status. */
uint8_t proto_ack_status(loan_result_t r);
