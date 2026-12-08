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
 * --sbs-out prints the tracked target as SBS (BaseStation) lines instead, once it has a position.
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
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#else
#include <time.h>
#endif

static sb_bridge g_bridge; /* about 200 KB: not on the stack */
static int g_sbs;           /* --sbs-out */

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

/* Exactly n bytes of hex at s, whatever follows. 1 ok, 0 not. */
static int parse_hex_n(const char *s, uint8_t *out, size_t n) {
    char tmp[2 * 8 + 1];
    size_t i;
    if (n > 8) return 0;
    for (i = 0; i < 2 * n; i++)
        if (!isxdigit((unsigned char)s[i])) return 0;
    memcpy(tmp, s, 2 * n);
    tmp[2 * n] = 0;
    return parse_hex(tmp, out, n) == n;
}

/* The position this message gave its target (each message has its own time, so pos_t identifies it). */
static void print_position(uint32_t icao, int addr_type, double now) {
    int i;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        const sb_target *t = &g_bridge.targets[i];
        if (t->used && t->icao == icao && t->addr_type == addr_type && t->has_pos && !t->lost && t->pos_t == now) {
            printf(",\"lat\":%.6f,\"lon\":%.6f", t->lat, t->lon);
            return;
        }
    }
}

/* The BaseStation date and time fields, local time: "yyyy/mm/dd,HH:MM:SS.mmm" */
static void sbs_when(char *out, size_t cap) {
#ifdef _WIN32
    SYSTEMTIME st;
    GetLocalTime(&st);
    snprintf(out, cap, "%04u/%02u/%02u,%02u:%02u:%02u.%03u", st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute,
             st.wSecond, st.wMilliseconds);
#else
    struct timespec ts;
    struct tm lt;
    clock_gettime(CLOCK_REALTIME, &ts);
    localtime_r(&ts.tv_sec, &lt);
    snprintf(out, cap, "%04d/%02d/%02d,%02d:%02d:%02d.%03ld", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday,
             lt.tm_hour, lt.tm_min, lt.tm_sec, ts.tv_nsec / 1000000L);
#endif
}

/* --sbs-out: the SBS lines of each tracked target with this address (one per address type) */
static void print_sbs(uint32_t icao, double now) {
    char when[96], out[512];
    int i;
    sbs_when(when, sizeof when);
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        const sb_target *t = &g_bridge.targets[i];
        if (t->used && t->icao == icao && sb_sbs_lines(t, now, g_bridge.cfg.stale_s, when, out, sizeof out))
            fputs(out, stdout);
    }
}

static void print_modes(const uint8_t *m, double now) {
    sbd_modes r;
    uint32_t placed_before = sb_get_stats(&g_bridge)->pos_decoded;
    if (!sbd_decode_modes(m, &r)) return;
    sb_feed_modes(&g_bridge, m, now);
    if (g_sbs) { print_sbs(r.icao, now); return; }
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
    if (r.has_cpr && sb_get_stats(&g_bridge)->pos_decoded != placed_before) print_position(r.icao, r.addr_type, now);
    printf("}\n");
    fflush(stdout); /* a pipe is fully buffered otherwise, and MSVC has no line buffering */
}

static void print_uat(const uint8_t *d, size_t n, double now) {
    sbd_uat r;
    uint32_t placed_before = sb_get_stats(&g_bridge)->pos_decoded;
    if (!sbd_decode_uat(d, n, &r)) return;
    sb_feed_uat(&g_bridge, d, n, now);
    if (g_sbs) { print_sbs(r.address, now); return; }
    printf("{\"type\":\"uat\",\"address\":\"%06X\",\"qualifier\":%d,\"payload_type\":%d,\"nic\":%d,\"airground\":%d",
           r.address, r.qualifier, r.payload_type, r.nic, r.airground);
    if (r.fec_errors) printf(",\"fec_errors\":%d", r.fec_errors);
    /* as for 1090ES: only a position the tracker accepted (in range, plausible speed) */
    if (r.has_pos && sb_get_stats(&g_bridge)->pos_decoded != placed_before) printf(",\"lat\":%.6f,\"lon\":%.6f", r.lat, r.lon);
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
    fflush(stdout);
}

int main(int argc, char **argv) {
    sb_config cfg;
    char line[512];
    double last_tick = 0, last_now = -1, offset = 0;
    int i;
    sb_config_defaults(&cfg);
    for (i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--ref") && i + 1 < argc) {
            if (!sb_parse_ref(argv[++i], &cfg.ref_lat, &cfg.ref_lon)) { fprintf(stderr, "bad --ref, want LAT,LON\n"); return 2; }
            cfg.has_ref = 1;
        } else if (!strncmp(argv[i], "--ref=", 6)) {
            if (!sb_parse_ref(argv[i] + 6, &cfg.ref_lat, &cfg.ref_lon)) { fprintf(stderr, "bad --ref, want LAT,LON\n"); return 2; }
            cfg.has_ref = 1;
        } else if (!strcmp(argv[i], "--sbs-out")) {
            g_sbs = 1;
#ifdef _WIN32
            _setmode(_fileno(stdout), _O_BINARY); /* SBS lines end in CRLF already */
#endif
        } else {
            fprintf(stderr, "usage: sbdecode [--ref LAT,LON] [--sbs-out] < messages\n"
                            "Decodes 1090ES (AVR or hex) and UAT (dump978) lines into JSON, one per line,\n"
                            "or with --sbs-out into SBS (BaseStation) lines for each positioned target.\n");
            return !strcmp(argv[i], "-h") || !strcmp(argv[i], "--help") ? 0 : 2;
        }
    }
    sb_init(&g_bridge, &cfg);
    while (fgets(line, sizeof line, stdin)) {
        uint8_t buf[64];
        const char *p = line;
        double now = mono_now();
        size_t n;
        uint8_t ts[6];
        if (!strchr(line, '\n') && !feof(stdin)) { /* longer than any message: skip all of it */
            int c;
            while ((c = getchar()) != EOF && c != '\n') {}
            continue;
        }
        /* AVR-MLAT "@" lines carry dump1090's 12 MHz receive clock: use it, so a saved capture replays with
           its real timing. Other lines are timed on arrival, which suits live streams only. */
        if (*p == '@' && parse_hex_n(p + 1, ts, 6))
            now = (double)(((uint64_t)ts[0] << 40) | ((uint64_t)ts[1] << 32) | ((uint64_t)ts[2] << 24) |
                           ((uint64_t)ts[3] << 16) | ((uint64_t)ts[4] << 8) | ts[5]) / 12e6;
        now += offset;
        /* A big step back (receiver restart, a switch between timestamped and plain lines): carry on from
           the last time rather than freezing the tracker's clock. */
        if (now < last_now - 5.0) { offset += last_now - now; now = last_now; }
        /* strictly increasing: CPR pairs are ordered by time, and print_position finds a message by it */
        if (now <= last_now) now = last_now + 1e-6;
        last_now = now;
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
