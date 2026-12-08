/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/*
 * sbdecode: decode 1090ES and UAT ADS-B messages from any receiver with the Sentry Bridge core.
 *
 * Reads one message per line on stdin and prints one JSON object per decoded message on stdout:
 *   *8D4840D6202CC371C32CE0576098;     1090ES, AVR format (dump1090 port 30002, rtl_adsb)
 *   @0123456789AB8D4840D6...;          AVR with a 12-digit timestamp (ignored)
 *   8D4840D6202CC371C32CE0576098       bare hex
 *   -0B28...;rs=1;                     UAT downlink, dump978 format (corrected payload or raw FEC block)
 * Other lines (short Mode S, UAT uplinks, junk) are skipped. Positions come from the same tracker
 * the bridge uses, so a 1090ES target gets "lat"/"lon" once it has a CPR pair or, with --ref, at once.
 */
#if !defined(_WIN32)
#define _POSIX_C_SOURCE 200112L /* clock_gettime under -std=c99 */
#endif
#include "sbcore.h"
#include "sbdecode.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <time.h>
#endif

static sb_bridge g_bridge; /* about 200 KB: not on the stack */

static double mono_now(void) {
#ifdef _WIN32
    return (double)GetTickCount64() / 1000.0;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
#endif
}

/* Hex digits at s (up to a ';', space or end) into out. Returns the byte count, or 0 on bad input. */
static size_t parse_hex(const char *s, uint8_t *out, size_t cap) {
    size_t n = 0;
    while (isxdigit((unsigned char)s[0])) {
        int hi, lo;
        if (!isxdigit((unsigned char)s[1]) || n == cap) return 0;
        hi = isdigit((unsigned char)s[0]) ? s[0] - '0' : (tolower((unsigned char)s[0]) - 'a' + 10);
        lo = isdigit((unsigned char)s[1]) ? s[1] - '0' : (tolower((unsigned char)s[1]) - 'a' + 10);
        out[n++] = (uint8_t)(hi << 4 | lo);
        s += 2;
    }
    return (*s == '\0' || *s == ';' || *s == '\r' || *s == '\n' || *s == ' ') ? n : 0;
}

/* The tracked position of a target, when this message set it. */
static const sb_target *placed(uint32_t icao, double now) {
    int i;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        const sb_target *t = &g_bridge.targets[i];
        if (t->used && t->icao == icao && t->has_pos && !t->lost && t->pos_t == now) return t;
    }
    return NULL;
}

static void print_position(uint32_t icao, double now) {
    const sb_target *t = placed(icao, now);
    if (t) printf(",\"lat\":%.6f,\"lon\":%.6f", t->lat, t->lon);
}

static void print_modes(const uint8_t *m, double now) {
    sbd_modes r;
    if (!sbd_decode_modes(m, &r)) return;
    sb_feed_modes(&g_bridge, m, now);
    printf("{\"type\":\"1090es\",\"icao\":\"%06X\",\"df\":%d,\"tc\":%d,\"addr_type\":%d", r.icao, r.df, r.tc, r.addr_type);
    if (r.has_callsign) printf(",\"callsign\":\"%s\",\"emitter\":%d", r.callsign, r.emitter);
    if (r.has_alt) printf(",\"alt_ft\":%ld", (long)r.alt_ft);
    if (r.has_cpr) printf(",\"cpr\":\"%s\",\"surface\":%s", r.cpr_odd ? "odd" : "even", r.surface ? "true" : "false");
    if (r.has_vel) {
        if (r.vel.has_spd) printf(",\"%s\":%.1f", r.vel.gs_type || r.surface ? "gs_kt" : "airspeed_kt", r.vel.spd);
        if (r.vel.has_trk) printf(",\"%s\":%.1f", r.vel.gs_type || r.surface ? "track_deg" : "heading_deg", r.vel.trk);
        if (r.vel.has_vs) printf(",\"vs_fpm\":%ld", (long)r.vel.vs);
    }
    if (r.has_opstatus) {
        printf(",\"adsb_version\":%d", r.adsb_version);
        if (r.adsb_version >= 1) printf(",\"nacp\":%d", r.nacp);
    }
    print_position(r.icao, now);
    printf("}\n");
}

static void print_uat(const uint8_t *d, size_t n, double now) {
    sbd_uat r;
    if (!sbd_decode_uat(d, n, &r)) return;
    sb_feed_uat(&g_bridge, d, n, now);
    printf("{\"type\":\"uat\",\"address\":\"%06X\",\"qualifier\":%d,\"payload_type\":%d,\"nic\":%d,\"airground\":%d",
           r.address, r.qualifier, r.payload_type, r.nic, r.airground);
    if (r.fec_errors) printf(",\"fec_errors\":%d", r.fec_errors);
    if (r.has_pos) printf(",\"lat\":%.6f,\"lon\":%.6f", r.lat, r.lon);
    if (r.has_alt) printf(",\"%s\":%ld", r.alt_geo ? "geo_alt_ft" : "alt_ft", (long)r.alt_ft);
    if (r.has_alt2) printf(",\"%s\":%ld", r.alt_geo ? "alt_ft" : "geo_alt_ft", (long)r.alt2_ft);
    if (r.has_gs) printf(",\"gs_kt\":%.1f", r.gs_kt);
    if (r.has_trk) printf(",\"track_deg\":%.1f", r.track_deg);
    if (r.has_vs) printf(",\"vs_fpm\":%ld", (long)r.vs_fpm);
    if (r.has_ms) {
        printf(",\"emitter\":%d,\"emergency\":%d,\"nacp\":%d", r.emitter, r.emergency, r.nacp);
        if (r.callsign_is_flight_id && r.callsign[0]) printf(",\"callsign\":\"%s\"", r.callsign);
    }
    printf("}\n");
}

int main(int argc, char **argv) {
    sb_config cfg;
    char line[512];
    double last_tick = 0;
    int i;
    sb_config_defaults(&cfg);
    for (i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--ref") && i + 1 < argc) {
            if (!sb_parse_ref(argv[++i], &cfg.ref_lat, &cfg.ref_lon)) { fprintf(stderr, "bad --ref, want LAT,LON\n"); return 2; }
            cfg.has_ref = 1;
        } else if (!strncmp(argv[i], "--ref=", 6)) {
            if (!sb_parse_ref(argv[i] + 6, &cfg.ref_lat, &cfg.ref_lon)) { fprintf(stderr, "bad --ref, want LAT,LON\n"); return 2; }
            cfg.has_ref = 1;
        } else {
            fprintf(stderr, "usage: sbdecode [--ref LAT,LON] < messages\n"
                            "Decodes 1090ES (AVR or hex) and UAT (dump978) lines into JSON, one per line.\n");
            return !strcmp(argv[i], "-h") || !strcmp(argv[i], "--help") ? 0 : 2;
        }
    }
    sb_init(&g_bridge, &cfg);
    while (fgets(line, sizeof line, stdin)) {
        uint8_t buf[64];
        const char *p = line;
        double now = mono_now();
        size_t n;
        if (now - last_tick >= 1.0) { sb_tick(&g_bridge, now, NULL, NULL); last_tick = now; } /* ages and drops targets */
        if (*p == '-') {
            n = parse_hex(p + 1, buf, sizeof buf);
            if (n) print_uat(buf, n, now);
            continue;
        }
        if (*p == '*') p++;
        else if (*p == '@') { if (strlen(p) < 13) continue; p += 13; }
        if (parse_hex(p, buf, sizeof buf) == 14) print_modes(buf, now);
    }
    return 0;
}
