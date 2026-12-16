/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* libFuzzer target for the receive path: sb_feed, the 1090ES and UAT decoders (sbdecode.c), the UAT
 * Reed-Solomon corrector, the target table with eviction, and sb_tick. The input is a script of
 * operations. This file fills in Mode S parity, UAT Reed-Solomon parity and GDL90 CRCs so mutations
 * reach the decoders instead of stopping at a checksum. Build and run: tools/libfuzzer/run.sh
 */
#include "../../core/sbcore.c" /* the static helpers: GF(256) tables, sbd_crc24 */
#include <stdlib.h>

typedef struct { const uint8_t *p; size_t n; } script;

static uint8_t next(script *s) {
    if (!s->n) return 0;
    s->n--;
    return *s->p++;
}

/* GDL90 framing: flags at both ends only, valid escapes, and a matching CRC. Returns the message length. */
static size_t check_frame(const uint8_t *f, size_t len, uint8_t *msg, size_t cap) {
    size_t i, n = 0;
    if (len < 5 || f[0] != 0x7E || f[len - 1] != 0x7E) abort();
    for (i = 1; i + 1 < len; i++) {
        uint8_t c = f[i];
        if (c == 0x7E) abort();
        if (c == 0x7D) {
            if (++i + 1 >= len) abort();
            c = f[i] ^ 0x20;
            if (c != 0x7E && c != 0x7D) abort(); /* only the two special bytes are escaped */
        }
        if (n >= cap) abort();
        msg[n++] = c;
    }
    if (n < 3 || sb_crc16(msg, n - 2) != (uint16_t)(msg[n - 2] | msg[n - 1] << 8)) abort();
    return n - 2;
}

static void on_emit(void *ctx, const uint8_t *f, size_t len) {
    uint8_t msg[2 * 1024 + 4];
    (void)ctx;
    check_frame(f, len, msg, sizeof msg);
}

/* Semantic invariants of a Traffic Report, from the GDL 90 ICD Rev A section 3.5.1 (verification/vectors). */
static void check_report(const uint8_t *m) {
    uint32_t lat = (uint32_t)m[5] << 16 | (uint32_t)m[6] << 8 | m[7];
    unsigned vv = (unsigned)(m[15] & 0xF) << 8 | m[16], i;   /* m[0] is the Message ID */
    if ((m[1] & 0xF) > 5) abort();                              /* address types 0-5 (3.5.1.2) */
    if (lat > 0x400000 && lat < 0xC00000) abort();              /* latitude within +/-90 degrees (3.5.1.3) */
    if ((m[13] >> 4) > 11 || (m[13] & 0xF) > 11) abort();       /* NIC and NACp 0-11 (Table 10) */
    if ((vv >= 0x1FF && vv <= 0x7FF) || (vv >= 0x801 && vv <= 0xE01)) abort(); /* unused codes (3.5.1.8) */
    if (m[18] > 39) abort();                                    /* emitter category 0-39 (3.5.1.10) */
    for (i = 19; i < 27; i++)                                   /* call sign characters (3.5.1.11) */
        if (!((m[i] >= '0' && m[i] <= '9') || (m[i] >= 'A' && m[i] <= 'Z') || m[i] == ' ')) abort();
    if ((m[27] >> 4) > 6 || (m[27] & 0xF)) abort();             /* emergency 0-6, spare zero (3.5.1.12) */
}

static void on_tick(void *ctx, const uint8_t *f, size_t len) {
    uint8_t msg[SB_MAX_FRAME];
    (void)ctx;
    if (len > SB_MAX_FRAME || check_frame(f, len, msg, sizeof msg) != 28 || msg[0] != 0x14) abort();
    check_report(msg);
}

static void on_log(void *ctx, const char *msg) {
    (void)ctx;
    if (!memchr(msg, 0, 256)) abort();
}

/* Systematic encoder for the same code sb_uat_correct decodes: roots alpha^(FCR + j), j < nroots,
   block[0] the highest degree. block[0 .. n - nroots) is the data; the parity goes after it. */
static void rs_encode(uint8_t *block, size_t n, int nroots) {
    uint8_t g[15] = {1}, p[14] = {0}, fb;
    int j, k, deg = 0;
    size_t i;
    for (j = 0; j < nroots; j++, deg++) { /* g(x) *= (x + alpha^(FCR + j)), g[k] the x^k coefficient */
        uint8_t r = apow(FCR + j);
        for (k = deg + 1; k > 0; k--) g[k] = g[k - 1] ^ gmul(g[k], r);
        g[0] = gmul(g[0], r);
    }
    for (i = 0; i < n - (size_t)nroots; i++) {
        fb = block[i] ^ p[0];
        for (k = 0; k < nroots - 1; k++) p[k] = p[k + 1] ^ gmul(fb, g[nroots - 1 - k]);
        p[nroots - 1] = gmul(fb, g[0]);
    }
    memcpy(block + n - nroots, p, (size_t)nroots);
}

static void modes_parity(uint8_t *m) {
    uint32_t crc = 0;
    int i, k;
    for (i = 0; i < 11; i++) {
        crc ^= (uint32_t)m[i] << 16;
        for (k = 0; k < 8; k++) {
            crc <<= 1;
            if (crc & 0x1000000) crc ^= 0x1FFF409;
        }
    }
    m[11] = (uint8_t)(crc >> 16); m[12] = (uint8_t)(crc >> 8); m[13] = (uint8_t)crc;
    if (sbd_crc24(m)) abort();
}

static void feed_message(sb_bridge *b, const uint8_t *msg, size_t len, double now) {
    uint8_t framed[2 * 260 + 4];
    size_t fl = sb_frame(msg, len, framed, sizeof framed);
    if (!fl) abort();
    sb_feed(b, framed, fl, 0, now, on_emit, NULL);
}

/* Up to t symbol errors, where 2t <= nroots, must always be corrected back to the data. */
static void uat_block(sb_bridge *b, script *s, double now) {
    uint8_t sel = next(s), msg[4 + 48], clean[48], data[34];
    int lng = sel & 1, nroots = lng ? 14 : 12, nerr = -1, errors = 0, k;
    size_t n = lng ? 48 : 30, dn = n - (size_t)nroots, i;
    msg[0] = 0x24; msg[1] = msg[2] = msg[3] = 0xFF;
    for (i = 0; i < dn; i++) msg[4 + i] = next(s);
    rs_encode(msg + 4, n, nroots);
    memcpy(clean, msg + 4, n);
    if (!sb_uat_correct(clean, n, data, &nerr) || nerr) abort();
    for (k = (sel >> 1) % 10; k > 0; k--) {
        uint8_t at = next(s), x = next(s);
        msg[4 + at % n] ^= x ? x : 1;
    }
    for (i = 0; i < n; i++) errors += msg[4 + i] != clean[i];
    if (2 * errors <= nroots &&
        (!sb_uat_correct(msg + 4, n, data, &nerr) || nerr != errors || memcmp(data, clean, dn))) abort();
    feed_message(b, msg, 4 + n, now);
}

/* One table entry per identity (address type and address); checked at each tick, the scan is quadratic. */
static void check_unique(const sb_bridge *b) {
    int i, j;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        if (!b->targets[i].used) continue;
        for (j = i + 1; j < SB_MAX_TARGETS; j++)
            if (b->targets[j].used && b->targets[j].icao == b->targets[i].icao &&
                b->targets[j].addr_type == b->targets[i].addr_type) abort();
    }
}

static void check_targets(const sb_bridge *b) {
    int i;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        const sb_target *t = &b->targets[i];
        if (!t->used) continue;
        if (!memchr(t->callsign, 0, sizeof t->callsign)) abort();
        if (t->has_pos && !(t->lat >= -90 && t->lat <= 90 && t->lon >= -180 && t->lon <= 180)) abort();
        if (t->has_gs && !(t->gs_kt >= 0 && t->gs_kt < 1e5)) abort();
        if (t->has_trk && !(t->track_deg >= 0 && t->track_deg <= 360)) abort();
    }
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    static sb_bridge b;
    static const double steps[8] = {0, 0.001, 0.1, 0.5, 1, 2.5, 11, 61};
    script s = {data, size};
    sb_config cfg;
    double now = 1000;
    uint8_t flags = next(&s), msg[260];
    sb_config_defaults(&cfg);
    cfg.sentry_ip = 0;
    cfg.relay = flags & 1;
    cfg.log = on_log;
    if (flags & 2) { /* a reference anywhere on the globe */
        int16_t la = (int16_t)(next(&s) << 8), lo;
        la = (int16_t)(la | next(&s));
        lo = (int16_t)(next(&s) << 8);
        lo = (int16_t)(lo | next(&s));
        cfg.has_ref = 1; cfg.ref_lat = la * (90.0 / 32768); cfg.ref_lon = lo * (180.0 / 32768);
    }
    if (flags & 4) {
        cfg.ownship_icao = next(&s) << 16;
        cfg.ownship_icao |= next(&s) << 8;
        cfg.ownship_icao |= next(&s);
    }
    sb_init(&b, &cfg);
    while (s.n) {
        uint8_t op = next(&s);
        size_t len, i;
        now += steps[op >> 5];
        switch (op & 7) {
        case 0: /* a raw datagram, straight from the input so ASan sees any read past its end */
            len = next(&s);
            len = (len << 8 | next(&s)) % 2400;
            if (len > s.n) len = s.n;
            sb_feed(&b, s.p, len, 0, now, on_emit, NULL);
            s.p += len; s.n -= len;
            break;
        case 1: /* 1090ES with valid parity: 0x21, time of reception, 14-byte message */
            msg[0] = 0x21; msg[1] = msg[2] = msg[3] = 0xFF;
            for (i = 0; i < 11; i++) msg[4 + i] = next(&s);
            if (op & 8) msg[4] = (uint8_t)((msg[4] & 7) | ((op & 16) ? 0x90 : 0x88)); /* force DF17/18 */
            modes_parity(msg + 4);
            feed_message(&b, msg, 18, now);
            break;
        case 2: /* UAT with valid Reed-Solomon parity, then injected symbol errors */
            uat_block(&b, &s, now);
            break;
        case 3: /* any GDL90 message with a valid CRC: heartbeat, ownship, relayed frames */
            len = next(&s) % sizeof msg;
            for (i = 0; i < len; i++) msg[i] = next(&s);
            if (op & 8 && len) msg[0] = (op & 16) ? 0x0A : 0x00;
            feed_message(&b, msg, len, now);
            break;
        case 4: case 5:
            sb_tick(&b, now, on_tick, NULL);
            check_unique(&b);
            break;
        case 6: { /* every summary truncation */
            size_t cap = next(&s) * 2u;
            char *buf = (char *)malloc(cap ? cap : 1);
            if (!buf) abort();
            sb_summary(&b, buf, cap);
            if (cap && !memchr(buf, 0, cap)) abort();
            { /* flight log lines: whole lines only, and every line written reads back */
                int fn = sb_flight_points(&b, now, 1.8e9 + now, buf, cap);
                if (fn < 0 || (cap && ((size_t)fn >= cap || strlen(buf) != (size_t)fn)) || (!cap && fn)) abort();
                if (fn && (buf[fn - 1] != '\n' || sb_flight_export(buf, (size_t)fn, op & 8, NULL, NULL, NULL) < 1)) abort();
            }
            { /* traffic callouts: whole lines only */
                int cn = sb_callouts(&b, now, buf, cap);
                if (cn < 0 || (cap && ((size_t)cn >= cap || strlen(buf) != (size_t)cn)) || (!cap && cn)) abort();
                if (cn && buf[cn - 1] != '\n') abort();
            }
            free(buf);
            sb_wants_enable(&b, now);
            break;
        }
        case 7:
            if (op & 8) { sb_init(&b, &cfg); break; }
            { /* a burst of up to 63 aircraft sharing one ME field, so short inputs fill the table */
                size_t count = next(&s) % 64;
                uint8_t base = next(&s);
                msg[0] = 0x21; msg[1] = msg[2] = msg[3] = 0xFF; msg[4] = 0x8D; msg[5] = base;
                for (i = 0; i < 7; i++) msg[8 + i] = next(&s);
                for (i = 0; i < count; i++) {
                    msg[6] = (uint8_t)(i >> 8); msg[7] = (uint8_t)i;
                    modes_parity(msg + 4);
                    feed_message(&b, msg, 18, now);
                }
            }
            break;
        }
        check_targets(&b);
    }
    return 0;
}
