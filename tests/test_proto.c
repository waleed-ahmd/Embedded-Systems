/* Host tests for the serial protocol (proto.c). */
#include "proto.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define SEC 1000000LL

static void roundtrip(const uint8_t *in, size_t len)
{
    uint8_t enc[600], dec[600];
    size_t e = cobs_encode(in, len, enc);
    for (size_t i = 0; i < e; i++)
    {
        assert(enc[i] != 0); /* no zeros on the wire */
    }
    assert(e <= len + len / 254 + 1);
    int d = cobs_decode(enc, e, dec, sizeof dec);
    assert(d == (int)len && memcmp(in, dec, len) == 0);
}

static msg_t start_checkout(uint16_t seq, uint32_t session_id, uint32_t borrower_id)
{
    msg_t m = {.version = PROTO_VERSION, .type = MSG_START_CHECKOUT, .seq = seq, .payload_len = 8};
    put_u32(&m.payload[0], session_id);
    put_u32(&m.payload[4], borrower_id);
    return m;
}

/* feed a whole buffer; true if any byte completed a good message */
static bool feed(frame_rx_t *rx, const uint8_t *bytes, size_t n, msg_t *got)
{
    bool done = false;
    for (size_t i = 0; i < n; i++)
    {
        done |= frame_rx_byte(rx, bytes[i], got);
    }
    return done;
}

static void crc_and_cobs(void)
{
    /* CRC check value from the CRC catalogue */
    assert(crc16_ccitt((const uint8_t *)"123456789", 9) == 0x29B1);

    /* COBS: the example on the slide */
    const uint8_t ex[] = {0x11, 0x22, 0x00, 0x33};
    uint8_t enc[16];
    size_t e = cobs_encode(ex, sizeof ex, enc);
    const uint8_t want[] = {0x03, 0x11, 0x22, 0x02, 0x33};
    assert(e == sizeof want && memcmp(enc, want, e) == 0);

    /* edge cases: empty, all zeros, either side of the 254-byte block, random */
    uint8_t buf[600] = {0};
    roundtrip(buf, 0);
    memset(buf, 0, 10);
    roundtrip(buf, 10);
    memset(buf, 0x5A, sizeof buf);
    roundtrip(buf, 253);
    roundtrip(buf, 254);
    roundtrip(buf, 255);
    roundtrip(buf, 509);
    srand(1);
    for (int t = 0; t < 10000; t++)
    {
        size_t n = (size_t)(rand() % 300);
        for (size_t i = 0; i < n; i++)
        {
            buf[i] = (rand() % 4) ? (uint8_t)rand() : 0;
        }
        roundtrip(buf, n);
    }
}

static void shared_vector(void)
{
    /* host/test_codec.py checks the same bytes, so both sides agree on the format */
    const uint8_t want[] = {0x06, 0x03, 0x06, 0x02, 0x01, 0x07, 0x01, 0x01,
                            0x02, 0x65, 0x01, 0x01, 0x03, 0xb4, 0x67, 0x00};
    msg_t m = start_checkout(0x0102, 7, 101);
    uint8_t wire[FRAME_MAX_WIRE];
    size_t w = frame_encode(&m, wire);
    assert(w == sizeof want && memcmp(wire, want, w) == 0);
}

static void receiver(void)
{
    msg_t m = start_checkout(0x0102, 7, 101), got;
    uint8_t wire[FRAME_MAX_WIRE];
    size_t w = frame_encode(&m, wire);
    frame_rx_t rx;

    /* a whole frame through the receiver */
    frame_rx_init(&rx);
    assert(feed(&rx, wire, w, &got));
    assert(got.version == PROTO_VERSION && got.type == MSG_START_CHECKOUT && got.seq == 0x0102);
    assert(got.payload_len == 8 && get_u32(&got.payload[4]) == 101);

    /* boot log text before the frame: resync on the 0x00 */
    frame_rx_init(&rx);
    const char *junk = "ets Jun  8 2016 00:22:57\r\nrst:0x1 (POWERON_RESET)\r\n";
    assert(!feed(&rx, (const uint8_t *)junk, strlen(junk), &got));
    assert(!feed(&rx, wire, w, &got)); /* the junk merged into the first frame... */
    assert(rx.bad_cobs + rx.bad_crc == 1);
    assert(feed(&rx, wire, w, &got) && got.seq == 0x0102); /* ...but the next one gets through */

    /* corrupt a data byte: COBS still decodes, the CRC catches it */
    uint8_t bad[FRAME_MAX_WIRE];
    memcpy(bad, wire, w);
    bad[1] ^= 0x02;
    frame_rx_init(&rx);
    assert(!feed(&rx, bad, w, &got));
    assert(rx.bad_crc == 1 && rx.good == 0);

    /* every single-bit error in a frame is caught */
    for (size_t byte = 0; byte < w - 1; byte++)
    {
        for (int bit = 0; bit < 8; bit++)
        {
            memcpy(bad, wire, w);
            bad[byte] ^= (uint8_t)(1u << bit);
            frame_rx_init(&rx);
            bool ok = feed(&rx, bad, w, &got);
            ok |= frame_rx_byte(&rx, 0, &got); /* flush, in case the flip made a 0x00 */
            assert(!ok);
        }
    }

    /* a frame longer than the buffer is dropped and counted, then the next one works */
    frame_rx_init(&rx);
    for (int i = 0; i < FRAME_MAX_WIRE + 10; i++)
    {
        assert(!frame_rx_byte(&rx, 0x55, &got));
    }
    assert(!frame_rx_byte(&rx, 0x00, &got));
    assert(rx.too_long == 1);
    assert(feed(&rx, wire, w, &got) && rx.good == 1);

    /* the largest payload still fits the wire buffer */
    msg_t big = {.version = PROTO_VERSION, .type = MSG_STATUS, .payload_len = MSG_MAX_PAYLOAD};
    memset(big.payload, 0xAB, MSG_MAX_PAYLOAD);
    w = frame_encode(&big, wire);
    assert(w <= FRAME_MAX_WIRE);
    frame_rx_init(&rx);
    assert(feed(&rx, wire, w, &got));
    assert(got.payload_len == MSG_MAX_PAYLOAD && memcmp(got.payload, big.payload, 128) == 0);
}

static void parse_commands(void)
{
    proto_cmd_t cmd;
    msg_t m = start_checkout(9, 7, 101);
    assert(proto_parse_command(&m, &cmd) == ACK_OK);
    assert(cmd.type == MSG_START_CHECKOUT && cmd.seq == 9);
    assert(cmd.session_id == 7 && cmd.borrower_id == 101);

    m.type = MSG_START_RETURN;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.type == MSG_START_RETURN);

    m.type = MSG_FINISH_SESSION;
    m.payload_len = 4;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.session_id == 7);

    m.type = MSG_GET_STATUS;
    m.payload_len = 0;
    assert(proto_parse_command(&m, &cmd) == ACK_OK);
    m.type = MSG_RECONCILE;
    assert(proto_parse_command(&m, &cmd) == ACK_OK);
    m.type = MSG_CLEAR_FAULT;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.type == MSG_CLEAR_FAULT);
    m.payload_len = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);

    m.type = MSG_SET_LOAN_DURATION;
    m.payload_len = 4;
    put_u32(m.payload, 30);
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.duration_s == 30);
    put_u32(m.payload, LOAN_DURATION_MAX_S);
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.duration_s == LOAN_DURATION_MAX_S);
    put_u32(m.payload, 0);
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    put_u32(m.payload, LOAN_DURATION_MAX_S + 1);
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    put_u32(m.payload, 30);
    m.payload_len = 2;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.payload_len = 0;

    m.type = MSG_SIM_BAY;
    m.payload_len = 2;
    m.payload[0] = ITEM_C02;
    m.payload[1] = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.bay == ITEM_C02 && cmd.present);
    m.payload[0] = ITEM_B01;
    m.payload[1] = 0;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.bay == ITEM_B01 && !cmd.present);

    /* errors */
    m = start_checkout(9, 7, 101);
    m.version = 2;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VERSION && cmd.seq == 9);

    m = start_checkout(9, 7, 101);
    m.type = 0x42;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_TYPE);
    m.type = MSG_STATUS; /* device -> host only */
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_TYPE);

    m = start_checkout(9, 7, 101);
    m.payload_len = 7;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.payload_len = 9;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.type = MSG_GET_STATUS;
    m.payload_len = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.type = MSG_FINISH_SESSION;
    m.payload_len = 8;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);

    m = start_checkout(9, 0, 101);
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m = start_checkout(9, 7, 0);
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m = start_checkout(9, 0, 101);
    m.type = MSG_FINISH_SESSION;
    m.payload_len = 4;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);

    m.type = MSG_SIM_BAY;
    m.payload_len = 2;
    m.payload[0] = ITEM_COUNT; /* bay 4 does not exist */
    m.payload[1] = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.payload[0] = ITEM_B01;
    m.payload[1] = 2;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);

    assert(proto_ack_status(RESULT_OK) == ACK_OK);
    assert(proto_ack_status(RESULT_INVALID) == ACK_BAD_VALUE);
    assert(proto_ack_status(RESULT_NOT_AVAILABLE) == ACK_NOT_AVAILABLE);
    assert(proto_ack_status(RESULT_NOT_READY) == ACK_NOT_READY);
    assert(proto_ack_status(RESULT_MISMATCH) == ACK_MISMATCH);
}

static void status_and_event(void)
{
    /* all four present, borrower 101 takes B01 in session 1 */
    loan_station_t s = {.loan_duration_s = 7200};
    loan_event_t started, e;
    for (int i = 0; i < ITEM_COUNT; i++)
    {
        station_presence(&s, (item_id_t)i, true, 0, 7200);
    }
    assert(station_reconcile(&s, 0, &e) == RESULT_OK);
    assert(session_start(&s, SESSION_CHECKOUT, 1, 101, 60, SEC, &started) == RESULT_OK);
    loan_event_t taken = station_presence(&s, ITEM_B01, false, 2 * SEC, 7200);
    assert(taken.type == EVENT_CHECKOUT);

    msg_t m;
    history_t about = {.boot_id = 55, .first_event = 1, .newest_event = 9, .reset_reason = 6};
    msg_status(&m, 5, &s, 3 * SEC, true, 70000, &about);
    const uint8_t *p = m.payload;
    assert(m.type == MSG_STATUS && m.seq == 5);
    assert(m.payload_len == STATUS_FIXED_LEN + STATUS_LOAN_LEN);
    assert(get_u32(&p[0]) == 3000);
    assert(p[4] == 0x0E); /* B01 lifted, the other three present */
    assert(p[5] == 0 && p[6] == 0);
    assert(p[7] == (FLAG_SENSORS_READY | FLAG_RECONCILED));
    assert(p[8] == 1 && p[9] == 2);
    assert(p[10] == SESSION_CHECKOUT);
    assert(get_u32(&p[11]) == 1 && get_u32(&p[15]) == 101);
    assert(get_u16(&p[19]) == 58); /* opened at 1 s for 60 s, now 3 s */
    assert(get_u32(&p[21]) == 1);
    assert(get_u16(&p[25]) == 0xFFFF); /* lost_events saturates */
    assert(get_u32(&p[27]) == 7200);   /* loan length for new loans */
    assert(get_u32(&p[31]) == 55 && get_u32(&p[35]) == 1 && get_u32(&p[39]) == 9);
    assert(p[43] == 6 && p[44] == 1);
    assert(get_u32(&p[45]) == 1 && get_u32(&p[49]) == 101);
    assert(p[53] == EQUIPMENT_BOARD && p[54] == 0);
    assert(get_u32(&p[55]) == 7199);

    taken.number = 12;
    msg_event(&m, 6, &taken, 55);
    assert(m.type == MSG_EVENT && m.seq == 6 && m.payload_len == EVENT_LEN);
    assert(p[0] == EVENT_CHECKOUT && p[1] == ITEM_B01 && p[2] == EQUIPMENT_BOARD && p[3] == 0);
    assert(get_u32(&p[4]) == 1 && get_u32(&p[8]) == 101 && get_u32(&p[12]) == 1);
    assert(get_u32(&p[16]) == 2000);
    assert(get_u32(&p[20]) == 12 && get_u32(&p[24]) == 55);
    assert(get_u32(&p[28]) == 7202000);

    msg_event(&m, 7, &started, 55);
    assert(p[0] == EVENT_SESSION_STARTED && p[1] == NO_BAY && p[2] == EQUIPMENT_NONE);

    /* idle again: session fields go back to 0 */
    assert(session_finish(&s, 1, 4 * SEC, &e) == RESULT_OK);
    msg_status(&m, 8, &s, 5 * SEC, true, 0, &about);
    assert(p[10] == SESSION_IDLE && get_u32(&p[11]) == 0 && get_u16(&p[19]) == 0);
    assert(get_u32(&p[21]) == 1 && get_u16(&p[25]) == 0);
    station_data_loss(&s);
    msg_status(&m, 9, &s, 6 * SEC, true, 1, &about);
    assert(p[7] == (FLAG_SENSORS_READY | FLAG_RECONCILED | FLAG_FAULT | FLAG_DATA_LOSS));
    assert(m.payload_len == STATUS_FIXED_LEN + STATUS_LOAN_LEN);
}

static void history_messages(void)
{
    msg_t m = {.version = PROTO_VERSION, .type = MSG_GET_EVENTS, .payload_len = 4};
    proto_cmd_t cmd;
    put_u32(m.payload, 41);
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.after_event == 41);
    m.payload_len = 3;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.type = MSG_TEST_HANG;
    m.payload_len = 1;
    m.payload[0] = DIAG_TASK_COMM;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.task == DIAG_TASK_COMM);
    m.payload[0] = DIAG_TASK_COMM + 1;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
}

static void diag_messages(void)
{
    msg_t m = {.version = PROTO_VERSION, .type = MSG_SET_LOAD, .payload_len = 1};
    proto_cmd_t cmd;
    m.payload[0] = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_OK && cmd.load_on);
    m.payload[0] = 2;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.type = MSG_GET_DIAG;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE); /* takes no payload */
    m.payload_len = 0;
    assert(proto_parse_command(&m, &cmd) == ACK_OK);
    m.type = MSG_GET_RUNTIME_STATS;
    assert(proto_parse_command(&m, &cmd) == ACK_OK);
    m.payload_len = 1;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_VALUE);
    m.type = MSG_RUNTIME_STATS;
    assert(proto_parse_command(&m, &cmd) == ACK_BAD_TYPE);
    m.payload_len = 0;

    diag_t d = {.latency_max_us = 41000, .latency_samples = 7, .load_on = 1, .reset_reason = 6};
    d.stack_free[DIAG_TASK_LOAD] = 900;
    d.cpu_permille[DIAG_TASK_IDLE1] = 1000;
    msg_diag(&m, 9, &d);
    assert(m.type == MSG_DIAG && m.payload_len == DIAG_LEN);
    assert(get_u32(&m.payload[4]) == 41000 && get_u32(&m.payload[8]) == 7);
    assert(get_u16(&m.payload[22]) == 900 && get_u16(&m.payload[34]) == 1000);
    assert(m.payload[36] == 1 && m.payload[37] == 6);
}

int main(void)
{
    diag_messages();
    history_messages();
    crc_and_cobs();
    shared_vector();
    receiver();
    parse_commands();
    status_and_event();
    puts("PASS: CRC, COBS, shared test vector, resync, bit flips, too long, command parsing, "
         "STATUS/EVENT layout, loan duration and clear fault");
    return 0;
}
