/*
 * Communication task: owns UART0 and the optional Wi-Fi TCP session.
 * Commands from the laptop go to the controller's command_queue; ACKs, events and
 * status snapshots come back as frames (wire format in proto.h).
 *
 * One loop, no extra application tasks: wait up to COMM_WAIT_MS for UART bytes,
 * poll TCP, then send whatever the controller has queued. Control keeps running
 * even with no host connected.
 *
 * Duplicate check: the host retries a command with the same seq if its ACK is lost. We
 * remember the seq and payload of the last command forwarded, then its ACK status
 * once the controller answers. A repeat gets the cached ACK and is not forwarded twice.
 */
#include "communication.h"
#include "config.h"
#include "messages.h"
#include "hardware.h"
#include "proto.h"
#include "diagnostics.h"
#include "event_buffer.h"
#include "wifi_transport.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "driver/uart.h"
#include "esp_timer.h"
#include "esp_log.h"
#include <string.h>

static const char *TAG = "COMM";

static frame_rx_t rx;   /* static: keeps ~160 bytes of buffer off the task stack */
static uint32_t tcp_session; /* zero selects USB; a new socket gets a new number */
static uint32_t route_epoch; /* tracks both USB -> TCP and TCP -> USB changes */
static uint16_t tx_seq; /* one sequence counter for everything we send */

static event_buffer_t history; /* what a reconnecting host can ask for */
static uint32_t boot_id;

/* the last command forwarded to the controller */
static bool last_valid; /* false until the first command */
static uint16_t last_seq;
static uint8_t last_type;
static uint8_t last_payload[MSG_MAX_PAYLOAD];
static uint8_t last_payload_len;
static bool last_answered; /* the controller's ACK has come back */
static uint8_t last_status;
static bool last_tcp;
static uint32_t ack_epoch;

static void send_msg(const msg_t *m)
{
    static uint8_t wire[FRAME_MAX_WIRE];
    size_t n = frame_encode(m, wire);
    if (tcp_session)
    {
        wifi_transport_write(wire, n);
    }
    else
    {
        uart_write_bytes(PROTO_UART, wire, n);
    }
}

static void send_ack(uint16_t acked_seq, uint8_t status)
{
    msg_t m;
    msg_ack(&m, tx_seq++, acked_seq, status);
    send_msg(&m);
}

static void send_event(const loan_event_t *e)
{
    msg_t m;
    msg_event(&m, tx_seq++, e, boot_id);
    send_msg(&m);
}

/* One batch after `after`; the host asks again while it is still behind. */
static void replay_events(uint32_t after)
{
    uint32_t number = after + 1U;
    uint32_t first = event_buffer_first(&history);
    if (number < first)
    {
        number = first;
    }
    loan_event_t e;
    for (unsigned n = 0; n < EVENT_REPLAY_BATCH && event_buffer_get(&history, number, &e); ++n)
    {
        send_event(&e);
        ++number;
    }
}

static command_type_t command_type(uint8_t msg_type)
{
    switch (msg_type)
    {
    case MSG_RECONCILE:
        return COMMAND_RECONCILE;
    case MSG_START_CHECKOUT:
        return COMMAND_START_CHECKOUT;
    case MSG_START_RETURN:
        return COMMAND_START_RETURN;
    case MSG_FINISH_SESSION:
        return COMMAND_FINISH_SESSION;
    case MSG_SET_LOAN_DURATION:
        return COMMAND_SET_LOAN_DURATION;
    case MSG_CLEAR_FAULT:
        return COMMAND_CLEAR_FAULT;
    case MSG_GET_STATUS: /* the controller ACKs it and publishes a fresh STATUS */
    default:
        return COMMAND_GET_STATUS;
    }
}

/* Send a read-only report as bounded CRC-protected chunks, never raw UART text.
 * A retry takes a fresh snapshot; offset zero starts a new report on the host. */
static void send_runtime_stats(uint16_t request)
{
    const char *report;
    size_t total = diag_runtime_stats(&report);
    if (!total)
    {
        send_ack(request, ACK_NOT_READY);
        return;
    }
    for (size_t offset = 0; offset < total;)
    {
        msg_t reply = {.version = PROTO_VERSION, .type = MSG_RUNTIME_STATS, .seq = tx_seq++};
        size_t n = total - offset;
        if (n > MSG_MAX_PAYLOAD - RUNTIME_STATS_HEADER_LEN)
        {
            n = MSG_MAX_PAYLOAD - RUNTIME_STATS_HEADER_LEN;
        }
        put_u16(reply.payload, request);
        put_u16(reply.payload + 2, (uint16_t)offset);
        put_u16(reply.payload + 4, (uint16_t)total);
        memcpy(reply.payload + RUNTIME_STATS_HEADER_LEN, report + offset, n);
        reply.payload_len = (uint8_t)(RUNTIME_STATS_HEADER_LEN + n);
        send_msg(&reply);
        offset += n;
    }
    send_ack(request, ACK_OK);
}

static void handle(const station_queues_t *q, const msg_t *m)
{
    if (m->type == MSG_ACK)
    {
        return; /* never ACK an ACK */
    }
    proto_cmd_t cmd;
    uint8_t status = proto_parse_command(m, &cmd);
    if (status != ACK_OK)
    {
        send_ack(cmd.seq, status);
        return;
    }
    /* setting a bay twice is harmless, so SIM_BAY skips the duplicate check */
    if (cmd.type == MSG_SIM_BAY)
    {
        esp_err_t err = hardware_sim_set((item_id_t)cmd.bay, cmd.present);
        if (err == ESP_OK)
        {
            send_ack(cmd.seq, ACK_OK);
        }
        else
        {
            send_ack(cmd.seq, err == ESP_ERR_NOT_SUPPORTED ? ACK_BAD_TYPE : ACK_BAD_VALUE);
        }
        return;
    }
    /* History and diagnostics never touch station state, so they are answered here. */
    if (cmd.type == MSG_GET_EVENTS)
    {
        replay_events(cmd.after_event);
        send_ack(cmd.seq, ACK_OK);
        return;
    }
    if (cmd.type == MSG_TEST_HANG)
    {
        send_ack(cmd.seq, FAULT_INJECTION ? ACK_OK : ACK_BAD_TYPE);
        if (FAULT_INJECTION)
        {
            diag_request_hang(cmd.task);
        }
        return;
    }
    if (cmd.type == MSG_SET_LOAD)
    {
        diag_set_load(cmd.load_on);
        send_ack(cmd.seq, ACK_OK);
        return;
    }
    if (cmd.type == MSG_GET_RUNTIME_STATS)
    {
        send_runtime_stats(cmd.seq);
        return;
    }
    if (cmd.type == MSG_GET_DIAG)
    {
        diag_t figures;
        msg_t reply;
        diag_collect(&figures);
        msg_diag(&reply, tx_seq++, &figures);
        send_msg(&reply);
        send_ack(cmd.seq, ACK_OK);
        return;
    }
    /* A new host may reuse a sequence number with different command details. */
    if (last_valid && last_tcp == (tcp_session != 0) && cmd.seq == last_seq && cmd.type == last_type &&
        m->payload_len == last_payload_len && memcmp(m->payload, last_payload, last_payload_len) == 0)
    {
        ack_epoch = route_epoch; /* a reconnect retry can receive its pending ACK */
        if (last_answered)
        {
            send_ack(cmd.seq, last_status);
        }
        return; /* otherwise the controller's ACK is still on its way */
    }
    /* Do not replace a pending ACK when a different host takes over. */
    if (last_valid && !last_answered)
    {
        send_ack(cmd.seq, ACK_BUSY);
        return;
    }
    station_command_t sc = {
        .type = command_type(cmd.type),
        .command_id = cmd.seq,
        .session_id = cmd.session_id,
        .borrower_id = cmd.borrower_id,
        .duration_s = cmd.duration_s,
    };
    if (xQueueSend(q->command_queue, &sc, 0) != pdTRUE)
    {
        send_ack(cmd.seq, ACK_BUSY); /* not cached, so the host's retry is tried again */
        return;
    }
    last_valid = true;
    last_seq = cmd.seq;
    last_type = cmd.type;
    last_payload_len = m->payload_len;
    memcpy(last_payload, m->payload, last_payload_len);
    last_answered = false;
    last_tcp = tcp_session != 0;
    ack_epoch = route_epoch;
}

static void read_frames(const station_queues_t *q, const uint8_t *buf, int n)
{
    for (int i = 0; i < n; i++)
    {
        msg_t m;
        if (frame_rx_byte(&rx, buf[i], &m))
        {
            handle(q, &m);
        }
    }
}

static void read_uart(const station_queues_t *q)
{
    uint8_t buf[64];
    /* Block until at least one byte arrives, then take whatever else is
     * already buffered. The timeout lets the loop send ACKs and events. */
    int n = uart_read_bytes(PROTO_UART, buf, 1, pdMS_TO_TICKS(COMM_WAIT_MS));
    if (n <= 0)
    {
        return;
    }
    size_t more = 0;
    uart_get_buffered_data_len(PROTO_UART, &more);
    if (more > sizeof buf - 1)
    {
        more = sizeof buf - 1;
    }
    if (more > 0)
    {
        int got = uart_read_bytes(PROTO_UART, buf + 1, more, 0);
        if (got > 0)
        {
            n += got;
        }
    }
    if (!tcp_session)
    {
        read_frames(q, buf, n);
    }
    /* While TCP owns the link, discard USB commands rather than run two hosts. */
}

void communication_task(void *pvParameters)
{
    const station_queues_t *q = pvParameters;
    station_status_t latest = {0}; /* last snapshot from the controller */
    int64_t last_status_us = 0;
    command_ack_t ack;
    loan_event_t e;
    msg_t m;

    uart_config_t cfg = {
        .baud_rate = PROTO_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(PROTO_UART, UART_RX_BUFFER_SIZE, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(PROTO_UART, &cfg));
    frame_rx_init(&rx);
    boot_id = esp_random();

    /* ESP_LOG also writes to UART0 and would corrupt our frames. Boot text sent before
     * this point is just garbage to the host, which resyncs on the next 0x00. */
    ESP_LOGI(TAG, "starting protocol on UART0: logging off from here");
    esp_log_level_set("*", ESP_LOG_NONE);

    wifi_transport_init(); /* no association/DHCP wait, USB remains available */
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;)
    {
        ESP_ERROR_CHECK(esp_task_wdt_reset());
        diag_hang_point(DIAG_TASK_COMM);
        uint32_t next_session = wifi_transport_poll();
        bool changed = next_session != tcp_session;
        if (changed)
        {
            tcp_session = next_session;
            ++route_epoch;
            frame_rx_init(&rx);
            uart_flush_input(PROTO_UART);
        }
        read_uart(q); /* still the bounded wait, even if TCP is active */
        if (tcp_session)
        {
            uint8_t buf[64];
            read_frames(q, buf, wifi_transport_read(buf, sizeof buf));
        }

        while (xQueueReceive(q->ack_queue, &ack, 0) == pdTRUE)
        {
            uint16_t seq = (uint16_t)ack.command_id;
            uint8_t status = proto_ack_status(ack.result);
            if (last_valid && seq == last_seq)
            {
                last_answered = true;
                last_status = status;
            }
            /* Never deliver an old host's ACK to a new transport/session. */
            if (ack_epoch == route_epoch)
            {
                send_ack(seq, status);
            }
        }

        /* Take the snapshot before draining events: the controller queues an event
         * before publishing it, so every event the snapshot counts is then buffered. */
        bool fresh = xQueueReceive(q->status_queue, &latest, 0) == pdTRUE;

        while (xQueueReceive(q->event_queue, &e, 0) == pdTRUE)
        {
            event_buffer_push(&history, &e);
            send_event(&e);
        }

        /* send each new snapshot, and at least every STATUS_PERIOD_MS as a heartbeat */
        int64_t now_us = esp_timer_get_time();
        bool due = now_us - last_status_us >= (int64_t)STATUS_PERIOD_MS * 1000;
        if (latest.sensors_ready && (fresh || due || changed))
        {
            history_t about = {.boot_id = boot_id,
                               .first_event = event_buffer_first(&history),
                               .newest_event = latest.event_number,
                               .reset_reason = (uint8_t)esp_reset_reason()};
            msg_status(&m, tx_seq++, &latest.station, now_us, latest.sensors_ready,
                       latest.lost_events, &about);
            send_msg(&m);
            last_status_us = now_us;
        }
        vTaskDelay(1); /* let Core 0 idle run even under continuous UART traffic */
    }
}
