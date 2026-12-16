"""Exercise the actual command handler with a fake queue and captured ACKs."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STUBS = {
    "freertos/FreeRTOS.h": "#pragma once\n#define pdTRUE 1\n",
    "freertos/queue.h": "#pragma once\ntypedef void *QueueHandle_t;\n",
    "driver/gpio.h": "#pragma once\ntypedef int gpio_num_t;\n",
    "esp_err.h": "#pragma once\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_ERR_NOT_SUPPORTED 1\n",
}
HARNESS = r'''
#include "messages.h"
#include "proto.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static uint32_t tcp_session = 1, route_epoch = 1;
static uint16_t tx_seq;
static uint32_t boot_id = 123;
static unsigned forwarded, acknowledgements;
static bool queue_full;
static uint8_t received_status;
static station_command_t queued;
static void send_ack(uint16_t seq, uint8_t status)
{
    assert(seq == 42);
    ++acknowledgements;
    received_status = status;
}
static int xQueueSend(QueueHandle_t q, const void *value, unsigned wait)
{
    (void)q; (void)wait;
    if (queue_full) return 0;
    queued = *(const station_command_t *)value;
    ++forwarded;
    return pdTRUE;
}
static void replay_events(uint32_t after) { (void)after; }
static void diag_set_load(bool on) { (void)on; }
static void diag_collect(diag_t *out) { *out = (diag_t){0}; }
static char report[300];
static bool report_ready = true;
static size_t report_offset;
static unsigned chunks;
static size_t diag_runtime_stats(const char **out)
{
    *out = report;
    return report_ready ? sizeof report : 0;
}
static void send_msg(const msg_t *m)
{
    if (m->type != MSG_RUNTIME_STATS) return;
    assert(m->version == PROTO_VERSION && m->seq == chunks);
    assert(get_u16(m->payload) == 42 && get_u16(m->payload + 2) == report_offset);
    assert(get_u16(m->payload + 4) == sizeof report);
    size_t n = m->payload_len - RUNTIME_STATS_HEADER_LEN;
    assert(n > 0 && n <= 122 && report_offset + n <= sizeof report);
    assert(memcmp(m->payload + RUNTIME_STATS_HEADER_LEN, report + report_offset, n) == 0);
    report_offset += n;
    ++chunks;
}
'''
TEST = r'''
int main(void)
{
    station_queues_t queues = {0};
    msg_t restore = {.version = PROTO_VERSION, .type = MSG_RESTORE, .seq = 42, .payload_len = 13};
    put_u32(restore.payload, boot_id + 1);
    put_u32(restore.payload + 4, 99);
    handle(&queues, &restore);
    assert(forwarded == 0 && acknowledgements == 1 && received_status == ACK_MISMATCH);
    acknowledgements = 0;

    msg_t command = {.version = PROTO_VERSION, .type = MSG_START_CHECKOUT,
                     .seq = 42, .payload_len = 8, .payload = {1, 0, 0, 0, 101, 0, 0, 0}};
    handle(&queues, &command);
    assert(forwarded == 1 && acknowledgements == 0);
    assert(queued.borrower_id == 101 && queued.session_id == 1);

    /* An identical reconnect retry must wait for the original controller ACK. */
    ++tcp_session; ++route_epoch;
    handle(&queues, &command);
    assert(forwarded == 1 && acknowledgements == 0 && ack_epoch == route_epoch);

    /* A different borrower cannot claim that pending command's ACK. */
    command.payload[4] = 102;
    handle(&queues, &command);
    assert(forwarded == 1 && acknowledgements == 1 && received_status == ACK_BUSY);
    last_answered = true;
    last_status = ACK_OK;
    handle(&queues, &command);
    assert(forwarded == 2 && queued.borrower_id == 102 && !last_answered);

    /* A completed identical retry returns the cached result without executing twice. */
    last_answered = true;
    last_status = ACK_MISMATCH;
    unsigned before = acknowledgements;
    handle(&queues, &command);
    assert(forwarded == 2 && acknowledgements == before + 1 && received_status == ACK_MISMATCH);

    /* Session ID and loan duration changes also distinguish new commands. */
    command.payload[0] = 2;
    handle(&queues, &command);
    assert(forwarded == 3 && queued.session_id == 2);
    last_answered = true;
    command.type = MSG_SET_LOAN_DURATION;
    command.payload_len = 4;
    memset(command.payload, 0, sizeof command.payload);
    command.payload[0] = 60;
    handle(&queues, &command);
    assert(forwarded == 4 && queued.duration_s == 60);
    last_answered = true;
    command.payload[0] = 120;
    handle(&queues, &command);
    assert(forwarded == 5 && queued.duration_s == 120);

    /* USB takeover must execute its command, even with an identical payload. */
    last_answered = true;
    tcp_session = 0; ++route_epoch;
    handle(&queues, &command);
    assert(forwarded == 6);
    last_answered = true;
    command.payload[0] = 180;
    queue_full = true;
    handle(&queues, &command);
    assert(forwarded == 6 && received_status == ACK_BUSY);
    queue_full = false;
    handle(&queues, &command);
    assert(forwarded == 7 && queued.duration_s == 180);
    puts("PASS: command payload collisions, reconnect retries, pending ACKs, USB takeover and queue retries");

    /* Read-only reports never forward a controller command or overwrite its cache. */
    for (size_t i = 0; i < sizeof report; ++i) report[i] = 'a' + i % 26;
    command.type = MSG_GET_RUNTIME_STATS;
    command.payload_len = 0;
    before = acknowledgements;
    handle(&queues, &command);
    assert(forwarded == 7 && chunks == 3 && report_offset == sizeof report);
    assert(acknowledgements == before + 1 && received_status == ACK_OK);
    assert(last_type == MSG_SET_LOAN_DURATION && !last_answered);
    report_ready = false;
    handle(&queues, &command);
    assert(chunks == 3 && received_status == ACK_NOT_READY);
    puts("PASS: runtime stats chunking, pending command isolation and unavailable report");
}
'''
source = (ROOT / "firmware/main/communication.c").read_text()
# Compile the production cache declarations and handler; replace only I/O dependencies.
cache = source[source.index("static bool last_valid;"):source.index("static void send_msg(")]
handler = source[source.index("static command_type_t command_type("):source.index("static void read_frames(")]
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)
    for name, body in STUBS.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    (path / "test.c").write_text(HARNESS + cache + handler + TEST)
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(path),
                    "-I", str(ROOT / "firmware/main"), str(path / "test.c"),
                    str(ROOT / "firmware/main/proto.c"), str(ROOT / "firmware/main/loan_manager.c"),
                    "-o", str(path / "test")], check=True)
    subprocess.run([str(path / "test")], check=True)
