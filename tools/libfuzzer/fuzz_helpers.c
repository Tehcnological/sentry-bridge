/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* libFuzzer target for the core's text and framing helpers: the EFB announcement and receiver settings
 * JSON readers (untrusted UDP and HTTP input), sb_parse_ipv4, sb_parse_ref, sb_frame, sb_uat_correct on
 * arbitrary blocks, the stateless decoders (sbdecode.h) on arbitrary messages and sb_flight_export on
 * arbitrary log files. Build and run: tools/libfuzzer/run.sh
 */
#include "sbcore.h"
#include "sbdecode.h"
#include <stdlib.h>
#include <string.h>

static void on_text(void *ctx, const uint8_t *text, size_t len) {
    (void)ctx;
    if (!len || memchr(text, 0, len)) abort(); /* XML text: never empty chunks or NUL bytes */
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    uint8_t sel, framed[2 * 512 + 4], out[48];
    size_t i, n, fl, cap;
    int nerr;
    if (!size) return 0;
    sel = data[0];
    data++; size--;
    switch (sel & 3) {
    case 0: { /* the JSON readers get libFuzzer's buffer, which ends at size: ASan sees any read past it */
        char app[64];
        uint32_t ip;
        const char *json = (const char *)data;
        char *text;
        size_t app_cap = (sel >> 2) % sizeof app;
        int port;
        port = sb_parse_announce(json, size, app_cap ? app : NULL, app_cap);
        if (port != -1 && (port < 1 || port > 65535)) abort();
        if (app_cap) {
            n = strnlen(app, app_cap);
            if (n == app_cap) abort();
            for (i = 0; i < n; i++)
                if (app[i] < 0x20 || app[i] > 0x7E || app[i] == '\\') abort();
        }
        port = sb_power_savings_on(json, size);
        if (port < -1 || port > 1) abort();
        { /* a flight log file read back: no read past its end, a bounded number of tracks */
            long long first;
            int tracks = sb_flight_export(json, size, sel & 4, &first, on_text, NULL);
            if (tracks < 0 || tracks > 1 + SB_FLIGHT_MAX_AIRCRAFT || (tracks && first < SB_FLIGHT_MIN_UTC)) abort();
        }
        if (!(text = (char *)malloc(size + 1))) abort(); /* sb_parse_ipv4 takes a C string */
        memcpy(text, data, size);
        text[size] = 0;
        if (sb_parse_ipv4(text, &ip)) { /* only dotted quads of 1-3 digits, nothing after */
            n = strlen(text);
            if (strspn(text, "0123456789.") != n || n < 7 || n > 15) abort();
        }
        {
            double lat, lon;
            if (sb_parse_ref(text, &lat, &lon) && !(lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180)) abort();
        }
        free(text);
        break;
    }
    case 1: /* framing round trip at 64 output capacities up to 1020 bytes */
        n = size > 512 ? 512 : size;
        cap = (size_t)(sel >> 2) * 17 % (sizeof framed + 1);
        fl = sb_frame(data, n, framed, cap);
        if (fl > cap) abort();
        if (fl) {
            uint8_t msg[512 + 2];
            size_t m = 0;
            if (framed[0] != 0x7E || framed[fl - 1] != 0x7E) abort();
            for (i = 1; i + 1 < fl; i++) {
                uint8_t c = framed[i];
                if (c == 0x7E || m >= sizeof msg) abort();
                if (c == 0x7D) { /* only the two special bytes are escaped, never the closing flag */
                    if (i + 2 >= fl) abort();
                    c = framed[++i] ^ 0x20;
                    if (c != 0x7E && c != 0x7D) abort();
                }
                msg[m++] = c;
            }
            if (m != n + 2 || memcmp(msg, data, n) || sb_crc16(data, n) != (uint16_t)(msg[n] | msg[n + 1] << 8))
                abort();
        }
        break;
    default: /* Reed-Solomon on arbitrary blocks of every length */
        n = (sel & 1) ? 48 : 30;
        if (sel & 4) n = sel >> 3;
        if (size < n) return 0;
        nerr = -1;
        if (sb_uat_correct(data, n, out, &nerr)) {
            if (n != 30 && n != 48) abort();
            if (nerr < 0 || nerr > (n == 48 ? 7 : 6)) abort();
        }
        { /* every length, corrected payloads included; a decoded 1090ES message always has valid parity */
            sbd_uat u;
            sbd_modes m;
            if (sbd_decode_uat(data, n, &u) && n != 48 && n != 30 && n != 34 && n != 18) abort();
            if (size >= 34) { sbd_decode_uat(data, 34, &u); sbd_decode_uat(data, 18, &u); }
            if (size >= 14) { /* with its parity filled in, so the field decoding is reached, not only the reject */
                uint8_t msg[14];
                uint32_t crc;
                memcpy(msg, data, 14);
                msg[11] = msg[12] = msg[13] = 0;
                crc = sbd_crc24(msg);
                msg[11] = (uint8_t)(crc >> 16); msg[12] = (uint8_t)(crc >> 8); msg[13] = (uint8_t)crc;
                if (sbd_decode_modes(data, &m) && sbd_crc24(data)) abort();
                if (sbd_decode_modes(msg, &m) && (sbd_crc24(msg) || (m.df != 17 && m.df != 18))) abort();
            }
        }
        break;
    }
    return 0;
}
