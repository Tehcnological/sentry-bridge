/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/* Test oracle: decodes UAT ADS-B payloads with dump978's uat_decode.c (Oliver Jowett, GPL-2.0-or-later),
 * an implementation independent of this project, and prints every decoded field as one JSON object per line.
 * Input: one hex payload per line (18 bytes Basic or 34 bytes Long, after FEC). Built by build.py against a
 * pinned, hash-checked copy of dump978; never shipped.
 */
#include <stdio.h>
#include <string.h>
#include <ctype.h>
#include "uat_decode.h"

static int hexval(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    c = tolower(c);
    return (c >= 'a' && c <= 'f') ? c - 'a' + 10 : -1;
}

int main(void) {
    char line[512];
    while (fgets(line, sizeof line, stdin)) {
        uint8_t frame[LONG_FRAME_DATA_BYTES];
        struct uat_adsb_mdb m;
        size_t n = 0, i;
        int ok = 1;
        memset(frame, 0, sizeof frame);
        for (i = 0; line[i] && line[i] != '\n' && line[i] != '\r'; i += 2) {
            int hi = hexval((unsigned char)line[i]), lo = line[i + 1] ? hexval((unsigned char)line[i + 1]) : -1;
            if (hi < 0 || lo < 0 || n >= sizeof frame) { ok = 0; break; }
            frame[n++] = (uint8_t)(hi << 4 | lo);
        }
        if (!ok || (n != SHORT_FRAME_DATA_BYTES && n != LONG_FRAME_DATA_BYTES)) {
            printf("{\"error\":\"bad input\"}\n");
            continue;
        }
        uat_decode_adsb_mdb(frame, &m);
        printf("{\"len\":%u,\"mdb_type\":%u,\"address_qualifier\":%d,\"address\":%u,"
               "\"has_sv\":%d,\"has_ms\":%d,\"has_auxsv\":%d,"
               "\"position_valid\":%d,\"lat\":%.17g,\"lon\":%.17g,\"nic\":%u,"
               "\"altitude_type\":%d,\"altitude\":%d,\"airground_state\":%d,"
               "\"ns_vel_valid\":%d,\"ns_vel\":%d,\"ew_vel_valid\":%d,\"ew_vel\":%d,"
               "\"track_type\":%d,\"track\":%u,\"speed_valid\":%d,\"speed\":%u,"
               "\"vert_rate_source\":%d,\"vert_rate\":%d,\"utc_coupled\":%d,\"tisb_site_id\":%u,"
               "\"emitter_category\":%u,\"callsign_type\":%d,\"callsign\":\"%s\",\"emergency_status\":%u,"
               "\"uat_version\":%u,\"sil\":%u,\"nac_p\":%u,\"nac_v\":%u,\"nic_baro\":%u,"
               "\"sec_altitude_type\":%d,\"sec_altitude\":%d}\n",
               (unsigned)n, m.mdb_type, (int)m.address_qualifier, m.address,
               m.has_sv ? 1 : 0, m.has_ms ? 1 : 0, m.has_auxsv ? 1 : 0,
               m.position_valid ? 1 : 0, m.lat, m.lon, m.nic,
               (int)m.altitude_type, m.altitude, (int)m.airground_state,
               m.ns_vel_valid ? 1 : 0, m.ns_vel, m.ew_vel_valid ? 1 : 0, m.ew_vel,
               (int)m.track_type, m.track, m.speed_valid ? 1 : 0, m.speed,
               (int)m.vert_rate_source, m.vert_rate, m.utc_coupled ? 1 : 0, m.tisb_site_id,
               m.emitter_category, (int)m.callsign_type, m.callsign, m.emergency_status,
               m.uat_version, m.sil, m.nac_p, m.nac_v, m.nic_baro,
               (int)m.sec_altitude_type, m.sec_altitude);
    }
    return 0;
}
