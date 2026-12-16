/*
 * Protocol framing and message packing: CRC, COBS, whole frames, then the
 * STATUS, EVENT and command messages for this station.
 * Every field is written byte by byte, little-endian: never a raw struct.
 */
#include "proto.h"
#include <string.h>

_Static_assert(STATUS_FIXED_LEN + STATUS_LOAN_LEN * ITEM_COUNT <= MSG_MAX_PAYLOAD,
               "STATUS with every bay on loan must fit in one message");

uint16_t crc16_ccitt(const uint8_t *data, size_t len)
{
    /* CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection.
     * Check value: "123456789" -> 0x29B1. Bitwise: small and slow is fine
     * at serial speeds. */
    uint16_t crc = 0xFFFF;
    while (len--)
    {
        crc ^= (uint16_t)(*data++) << 8;
        for (int i = 0; i < 8; i++)
        {
            crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

size_t cobs_encode(const uint8_t *in, size_t len, uint8_t *out)
{
    /* Each block starts with a code byte: the distance to the next zero
     * (or 0xFF for 254 non-zero bytes with no zero). The output contains
     * no 0x00 at all, so 0x00 can mark the end of a frame. */
    size_t code_pos = 0, o = 1;
    uint8_t code = 1;
    for (size_t i = 0; i < len; i++)
    {
        if (in[i] == 0)
        {
            out[code_pos] = code;
            code_pos = o++;
            code = 1;
        }
        else
        {
            out[o++] = in[i];
            if (++code == 0xFF)
            {
                out[code_pos] = code;
                code_pos = o++;
                code = 1;
            }
        }
    }
    out[code_pos] = code;
    return o;
}

int cobs_decode(const uint8_t *in, size_t len, uint8_t *out, size_t out_max)
{
    size_t i = 0, o = 0;
    while (i < len)
    {
        uint8_t code = in[i++];
        if (code == 0)
        {
            return -1; /* zero inside a frame */
        }
        for (uint8_t k = 1; k < code; k++)
        {
            if (i >= len || o >= out_max)
            {
                return -1; /* truncated or too long */
            }
            if (in[i] == 0)
            {
                return -1;
            }
            out[o++] = in[i++];
        }
        if (code != 0xFF && i < len) /* implied zero between blocks */
        {
            if (o >= out_max)
            {
                return -1;
            }
            out[o++] = 0;
        }
    }
    return (int)o;
}

size_t frame_encode(const msg_t *m, uint8_t out[FRAME_MAX_WIRE])
{
    uint8_t raw[FRAME_MAX_RAW];
    raw[0] = m->version;
    raw[1] = m->type;
    put_u16(&raw[2], m->seq);
    memcpy(&raw[MSG_HEADER_LEN], m->payload, m->payload_len);
    size_t n = MSG_HEADER_LEN + m->payload_len;
    put_u16(&raw[n], crc16_ccitt(raw, n));
    n += 2;
    size_t w = cobs_encode(raw, n, out);
    out[w++] = 0x00; /* end of frame */
    return w;
}

void frame_rx_init(frame_rx_t *rx)
{
    memset(rx, 0, sizeof *rx);
}

bool frame_rx_byte(frame_rx_t *rx, uint8_t byte, msg_t *m)
{
    if (byte != 0x00) /* still inside a frame */
    {
        if (rx->n < sizeof rx->buf)
        {
            rx->buf[rx->n++] = byte;
        }
        else
        {
            rx->overflow = true; /* keep going until the 0x00 */
        }
        return false;
    }
    /* 0x00: end of frame. Whatever happens, start afresh afterwards:
     * this is what lets the receiver resynchronise after garbage. */
    size_t n = rx->n;
    bool overflow = rx->overflow;
    rx->n = 0;
    rx->overflow = false;
    if (n == 0)
    {
        return false; /* empty frame: ignore */
    }
    if (overflow)
    {
        rx->too_long++;
        return false;
    }

    uint8_t raw[FRAME_MAX_RAW];
    int len = cobs_decode(rx->buf, n, raw, sizeof raw);
    if (len < MSG_HEADER_LEN + 2)
    {
        rx->bad_cobs++;
        return false;
    }
    if (crc16_ccitt(raw, len - 2) != get_u16(&raw[len - 2]))
    {
        rx->bad_crc++;
        return false;
    }

    m->version = raw[0];
    m->type = raw[1];
    m->seq = get_u16(&raw[2]);
    m->payload_len = (uint8_t)(len - 2 - MSG_HEADER_LEN);
    memcpy(m->payload, &raw[MSG_HEADER_LEN], m->payload_len);
    rx->good++;
    return true;
}

void msg_ack(msg_t *m, uint16_t seq, uint16_t acked_seq, uint8_t status)
{
    m->version = PROTO_VERSION;
    m->type = MSG_ACK;
    m->seq = seq;
    put_u16(&m->payload[0], acked_seq);
    m->payload[2] = status;
    m->payload_len = 3;
}

/* Whole seconds until deadline_us, rounded up so 0 only shows once it is due. */
static uint32_t seconds_left(int64_t deadline_us, int64_t now_us)
{
    if (deadline_us <= now_us)
    {
        return 0;
    }
    return (uint32_t)((deadline_us - now_us + 999999) / 1000000);
}

void msg_status(msg_t *m, uint16_t seq, const loan_station_t *s, int64_t now_us, bool sensors_ready,
                uint32_t lost_events, const history_t *history)
{
    uint8_t *p = m->payload;
    uint8_t present = 0, attention = 0, pending = 0;
    for (int i = 0; i < ITEM_COUNT; i++)
    {
        uint8_t bit = (uint8_t)(1u << i);
        if (s->slots[i].known && s->slots[i].present)
        {
            present |= bit;
        }
        if (s->slots[i].attention_required)
        {
            attention |= bit;
        }
        if (s->slots[i].return_pending)
        {
            pending |= bit;
        }
    }
    uint8_t flags = 0;
    if (sensors_ready)
    {
        flags |= FLAG_SENSORS_READY;
    }
    if (s->reconciled)
    {
        flags |= FLAG_RECONCILED;
    }
    if (s->fault)
    {
        flags |= FLAG_FAULT;
    }

    if (s->data_loss_fault)
    {
        flags |= FLAG_DATA_LOSS;
    }

    if (s->recovery_pending)
    {
        flags |= FLAG_RECOVERY_PENDING;
    }
    m->version = PROTO_VERSION;
    m->type = MSG_STATUS;
    m->seq = seq;
    put_u32(&p[0], (uint32_t)(now_us / 1000));
    p[4] = present;
    p[5] = attention;
    p[6] = pending;
    p[7] = flags;
    p[8] = (uint8_t)station_available(s, EQUIPMENT_BOARD);
    p[9] = (uint8_t)station_available(s, EQUIPMENT_CABLE);
    p[10] = (uint8_t)s->session.mode;
    /* the loan manager zeroes the session when idle, so these read 0 then */
    put_u32(&p[11], s->session.id);
    put_u32(&p[15], s->session.borrower_id);
    put_u16(&p[19], (uint16_t)seconds_left(s->session.expires_us, now_us));
    put_u32(&p[21], s->last_session_id);
    put_u16(&p[25], lost_events > 0xFFFF ? 0xFFFF : (uint16_t)lost_events);
    put_u32(&p[27], s->loan_duration_s);

    uint8_t count = 0;
    for (int i = 0; i < ITEM_COUNT; i++)
    {
        const loan_t *loan = &s->loans[i];
        if (!loan->active)
        {
            continue;
        }
        uint8_t *l = &p[STATUS_FIXED_LEN + count * STATUS_LOAN_LEN];
        put_u32(&l[0], loan->loan_id);
        put_u32(&l[4], loan->borrower_id);
        l[8] = (uint8_t)loan->type;
        l[9] = loan->overdue;
        put_u32(&l[10], seconds_left(loan->deadline_us, now_us));
        count++;
    }
    put_u32(&p[31], history->boot_id);
    put_u32(&p[35], history->first_event);
    put_u32(&p[39], history->newest_event);
    p[43] = history->reset_reason;
    p[44] = count;
    put_u32(&p[45], s->recovery_id);
    m->payload_len = (uint8_t)(STATUS_FIXED_LEN + count * STATUS_LOAN_LEN);
}

void msg_event(msg_t *m, uint16_t seq, const loan_event_t *e, uint32_t boot_id)
{
    uint8_t *p = m->payload;
    m->version = PROTO_VERSION;
    m->type = MSG_EVENT;
    m->seq = seq;
    p[0] = (uint8_t)e->type;
    p[1] = (unsigned)e->item < ITEM_COUNT ? (uint8_t)e->item : NO_BAY;
    p[2] = (uint8_t)e->equipment_type;
    p[3] = e->was_overdue;
    put_u32(&p[4], e->loan_id);
    put_u32(&p[8], e->borrower_id);
    put_u32(&p[12], e->session_id);
    put_u32(&p[16], (uint32_t)(e->timestamp_us / 1000));
    put_u32(&p[20], e->number);
    put_u32(&p[24], boot_id);
    put_u32(&p[28], (uint32_t)(e->deadline_us / 1000));
    m->payload_len = EVENT_LEN;
}

void msg_diag(msg_t *m, uint16_t seq, const diag_t *d)
{
    uint8_t *p = m->payload;
    m->version = PROTO_VERSION;
    m->type = MSG_DIAG;
    m->seq = seq;
    put_u32(&p[0], d->latency_last_us);
    put_u32(&p[4], d->latency_max_us);
    put_u32(&p[8], d->latency_samples);
    put_u32(&p[12], d->latency_misses);
    for (int i = 0; i < DIAG_STACK_COUNT; i++)
    {
        put_u16(&p[16 + 2 * i], d->stack_free[i]);
    }
    for (int i = 0; i < DIAG_TASK_COUNT; i++)
    {
        put_u16(&p[24 + 2 * i], d->cpu_permille[i]);
    }
    p[36] = d->load_on;
    p[37] = d->reset_reason;
    m->payload_len = DIAG_LEN;
}

uint8_t proto_parse_command(const msg_t *m, proto_cmd_t *cmd)
{
    const uint8_t *p = m->payload;
    *cmd = (proto_cmd_t){.type = m->type, .seq = m->seq};
    if (m->version != PROTO_VERSION)
    {
        return ACK_BAD_VERSION;
    }
    /* validate everything: a wrong length or value is refused, never obeyed */
    switch (m->type)
    {
    case MSG_GET_STATUS:
    case MSG_RECONCILE:
    case MSG_CLEAR_FAULT:
    case MSG_GET_DIAG:
    case MSG_GET_RUNTIME_STATS:
        return m->payload_len == 0 ? ACK_OK : ACK_BAD_VALUE;
    case MSG_RESTORE:
        if (m->payload_len < 13 || p[12] > ITEM_COUNT ||
            m->payload_len != 13 + 17 * p[12])
        {
            return ACK_BAD_VALUE;
        }
        cmd->recovery.boot_id = get_u32(p);
        cmd->recovery.id = get_u32(p + 4);
        cmd->recovery.reference_ms = get_u32(p + 8);
        cmd->recovery.count = p[12];
        if (!cmd->recovery.id)
        {
            return ACK_BAD_VALUE;
        }
        for (unsigned i = 0; i < p[12]; ++i)
        {
            const uint8_t *record = p + 13 + i * 17;
            recovery_loan_t *loan = &cmd->recovery.loans[i];
            loan->loan_id = get_u32(record);
            loan->borrower_id = get_u32(record + 4);
            loan->type = (equipment_type_t)record[8];
            uint64_t raw = (uint64_t)get_u32(record + 9) |
                           ((uint64_t)get_u32(record + 13) << 32);
            loan->remaining_ms = raw <= INT64_MAX ? (int64_t)raw : -1 - (int64_t)(UINT64_MAX - raw);
        }
        return ACK_OK;
    case MSG_GET_EVENTS:
        if (m->payload_len != 4)
        {
            return ACK_BAD_VALUE;
        }
        cmd->after_event = get_u32(&p[0]);
        return ACK_OK;
    case MSG_SET_LOAD:
        if (m->payload_len != 1 || p[0] > 1)
        {
            return ACK_BAD_VALUE;
        }
        cmd->load_on = p[0] == 1;
        return ACK_OK;
    case MSG_SET_LOAN_DURATION:
        if (m->payload_len != 4)
        {
            return ACK_BAD_VALUE;
        }
        cmd->duration_s = get_u32(&p[0]);
        return (cmd->duration_s >= LOAN_DURATION_MIN_S && cmd->duration_s <= LOAN_DURATION_MAX_S)
                   ? ACK_OK
                   : ACK_BAD_VALUE;
    case MSG_START_CHECKOUT:
    case MSG_START_RETURN:
        if (m->payload_len != 8)
        {
            return ACK_BAD_VALUE;
        }
        cmd->session_id = get_u32(&p[0]);
        cmd->borrower_id = get_u32(&p[4]);
        return (cmd->session_id != 0 && cmd->borrower_id != 0) ? ACK_OK : ACK_BAD_VALUE;
    case MSG_FINISH_SESSION:
        if (m->payload_len != 4)
        {
            return ACK_BAD_VALUE;
        }
        cmd->session_id = get_u32(&p[0]);
        return cmd->session_id != 0 ? ACK_OK : ACK_BAD_VALUE;
    default:
        return ACK_BAD_TYPE; /* unknown, or a device -> host type: say so, don't crash */
    }
}

uint8_t proto_ack_status(loan_result_t r)
{
    switch (r)
    {
    case RESULT_OK:
        return ACK_OK;
    case RESULT_NOT_AVAILABLE:
        return ACK_NOT_AVAILABLE;
    case RESULT_NOT_READY:
        return ACK_NOT_READY;
    case RESULT_MISMATCH:
        return ACK_MISMATCH;
    case RESULT_INVALID:
    default:
        return ACK_BAD_VALUE;
    }
}
