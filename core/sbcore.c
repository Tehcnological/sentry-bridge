/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/*
 * sbcore implementation. See sbcore.h. Produces the same output as bridge.py, gdl90.py and
 * uat.py, which stay the reference; the parity tests compare outputs. The 1090ES and UAT field
 * decoders are in sbdecode.c, written from docs/Decoder-Spec.md.
 */
#include "sbcore.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

const char sb_enable_body[] = "{\"publicGDL90\":true}";
const char sb_enable_path[] = "/settings/?action=set";
const char sb_settings_path[] = "/settings/?action=get";

#define NM_PER_RAD 3440.065
#define MAX_LOCAL_REF_NM 170.0
#define MAX_GLOBAL_REF_NM 300.0 /* beyond 1090 radio range */
#define MAX_TARGET_KT 900.0
#define JUMP_SLACK_NM 0.1
#define HEARTBEAT_S 1.0 /* GDL90 ICD 3.1: the heartbeat is sent once per second */
#define GLOBAL_PAIR_WINDOW_S 10.0
#define ACQUIRE_SLOTS 32 /* new targets protected from eviction while they collect a CPR pair... */
#define ACQUIRE_S GLOBAL_PAIR_WINDOW_S /* ...for this long after first heard */
#define MIN_RESIDENCE_S 2.0 /* a crowded table replaces a new target only after it has had this long */
#define DROP_AFTER_S 60.0
#define STREAM_GAP_S 10.0
#define ENABLE_RETRY_S 20.0
#define ENABLE_MAX_TRIES 3

/* ------------------------------------------------------------------ small helpers */

static void logf_(sb_bridge *b, const char *fmt, ...) {
    char buf[256];
    va_list ap;
    if (!b->cfg.log) return;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    b->cfg.log(b->cfg.log_ctx, buf);
}

/* Python floor-mod for ints and floats */
static long pymod_l(long a, long n) {
    long r = a % n;
    return (r != 0 && ((r < 0) != (n < 0))) ? r + n : r;
}
static double pymod_d(double a, double n) {
    double r = fmod(a, n);
    if (r != 0.0 && ((r < 0) != (n < 0))) r += n;
    else if (r == 0.0) r = copysign(0.0, n);
    return r;
}
/* Python round() on a float: round half to even */
static long pyround(double x) {
    double f = floor(x), d = x - f;
    if (d > 0.5) return (long)f + 1;
    if (d < 0.5) return (long)f;
    return ((long)f % 2 == 0) ? (long)f : (long)f + 1;
}

static const double DEG_TO_RAD = M_PI / 180.0;

static double dist_nm(double lat1, double lon1, double lat2, double lon2) {
    double p1 = lat1 * DEG_TO_RAD, p2 = lat2 * DEG_TO_RAD;
    double dp = p2 - p1, dl = (lon2 - lon1) * DEG_TO_RAD;
    double a = sin(dp / 2) * sin(dp / 2) + cos(p1) * cos(p2) * sin(dl / 2) * sin(dl / 2);
    double s = sqrt(a);
    return 2 * NM_PER_RAD * asin(s < 1.0 ? s : 1.0);
}

/* initial great-circle bearing from 1 to 2, 0 to 360 degrees clockwise from true north */
static double bearing_deg(double lat1, double lon1, double lat2, double lon2) {
    double p1 = lat1 * DEG_TO_RAD, p2 = lat2 * DEG_TO_RAD, dl = (lon2 - lon1) * DEG_TO_RAD;
    double brg = atan2(sin(dl) * cos(p2), cos(p1) * sin(p2) - sin(p1) * cos(p2) * cos(dl)) * (180.0 / M_PI); /* as math.degrees */
    return brg < 0 ? brg + 360.0 : brg;
}

/* ------------------------------------------------------------------ GDL90 */

static uint16_t crc_table[256];
static int crc_ready = 0;

static void crc_init(void) {
    int i, k;
    for (i = 0; i < 256; i++) {
        uint32_t c = (uint32_t)i << 8;
        for (k = 0; k < 8; k++) c = (c & 0x8000) ? ((c << 1) ^ 0x1021) : (c << 1);
        crc_table[i] = (uint16_t)(c & 0xFFFF);
    }
    crc_ready = 1;
}

uint16_t sb_crc16(const uint8_t *d, size_t n) {
    uint16_t crc = 0;
    size_t i;
    if (!crc_ready) crc_init();
    for (i = 0; i < n; i++) crc = (uint16_t)(crc_table[crc >> 8] ^ (uint16_t)(crc << 8) ^ d[i]);
    return crc;
}

static size_t stuff_byte(uint8_t b, uint8_t *out, size_t pos, size_t cap) {
    if (b == 0x7E || b == 0x7D) {
        if (pos + 2 > cap) return (size_t)-1;
        out[pos] = 0x7D;
        out[pos + 1] = (uint8_t)(b ^ 0x20);
        return pos + 2;
    }
    if (pos + 1 > cap) return (size_t)-1;
    out[pos] = b;
    return pos + 1;
}

size_t sb_frame(const uint8_t *msg, size_t len, uint8_t *out, size_t cap) {
    size_t pos = 0, i;
    uint16_t crc = sb_crc16(msg, len);
    if (cap < 2) return 0;
    out[pos++] = 0x7E;
    for (i = 0; i < len; i++)
        if ((pos = stuff_byte(msg[i], out, pos, cap)) == (size_t)-1) return 0;
    if ((pos = stuff_byte((uint8_t)(crc & 0xFF), out, pos, cap)) == (size_t)-1) return 0;
    if ((pos = stuff_byte((uint8_t)(crc >> 8), out, pos, cap)) == (size_t)-1) return 0;
    if (pos + 1 > cap) return 0;
    out[pos++] = 0x7E;
    return pos;
}

typedef struct {
    uint32_t address;
    double lat, lon;
    int has_alt;
    int32_t alt_ft;
    int nic, nacp;
    int has_trk;
    double trk;
} own_report;

static long s24(uint32_t v) { return (v & 0x800000) ? (long)v - (1L << 24) : (long)v; }

static void decode_ownship(const uint8_t *m, own_report *r) {
    uint32_t lat24 = ((uint32_t)m[5] << 16) | ((uint32_t)m[6] << 8) | m[7];
    uint32_t lon24 = ((uint32_t)m[8] << 16) | ((uint32_t)m[9] << 8) | m[10];
    int alt = (m[11] << 4) | (m[12] >> 4);
    double res = 180.0 / (1 << 23);
    r->nic = m[13] >> 4;
    r->nacp = m[13] & 15;
    r->lat = (double)s24(lat24) * res;
    r->lon = (double)s24(lon24) * res;
    r->has_alt = alt != 0xFFF;
    r->alt_ft = alt * 25 - 1000;
    r->has_trk = (m[12] & 3) == 1 || (m[12] & 3) == 3; /* GDL90 track type: true track or true heading */
    r->trk = m[17] * 360.0 / 256;
}

/* Fields of a Traffic Report, as bridge.py's tick() fills gdl90.Report */
typedef struct {
    uint32_t address;
    double lat, lon;
    int has_alt;
    int32_t alt_ft;
    int airborne, nic, nacp;
    int has_gs;
    double gs_kt;
    int has_vs;
    int32_t vs_fpm;
    int has_trk;
    double track_deg;
    int track_type, emitter, addr_type, emergency;
    const char *callsign;
} traffic;

static size_t encode_traffic(const traffic *r, uint8_t *out, size_t cap) {
    uint8_t b[28];
    double res = 180.0 / (1 << 23);
    uint32_t lat24 = (uint32_t)(pyround(r->lat / res) & 0xFFFFFF);
    uint32_t lon24 = (uint32_t)(pyround(r->lon / res) & 0xFFFFFF);
    long alt, hv, vv;
    int tt, i, n = 0;
    char cs[9];
    memset(b, 0, sizeof b);
    b[0] = 0x14;
    b[1] = (uint8_t)(((0 & 0xF) << 4) | (r->addr_type & 0xF));
    b[2] = (uint8_t)(r->address >> 16);
    b[3] = (uint8_t)(r->address >> 8);
    b[4] = (uint8_t)r->address;
    b[5] = (uint8_t)(lat24 >> 16); b[6] = (uint8_t)(lat24 >> 8); b[7] = (uint8_t)lat24;
    b[8] = (uint8_t)(lon24 >> 16); b[9] = (uint8_t)(lon24 >> 8); b[10] = (uint8_t)lon24;
    if (!r->has_alt) alt = 0xFFF;
    else {
        alt = pyround((r->alt_ft + 1000) / 25.0);
        if (alt > 0xFFE) alt = 0xFFE;
        if (alt < 0) alt = 0;
    }
    tt = r->has_trk ? r->track_type : 0;
    b[11] = (uint8_t)(alt >> 4);
    b[12] = (uint8_t)(((alt & 0xF) << 4) | (r->airborne ? 0x8 : 0) | (tt & 0x3));
    /* ICD Table 10: 12-15 are unused, so a reserved value from the source (UAT carries 4-bit fields) goes out as 0, unknown */
    b[13] = (uint8_t)(((r->nic <= 11 ? r->nic : 0) << 4) | (r->nacp <= 11 ? r->nacp : 0));
    if (!r->has_gs) hv = 0xFFF;
    else {
        hv = pyround(r->gs_kt);
        if (hv > 0xFFE) hv = 0xFFE;
        if (hv < 0) hv = 0;
    }
    if (!r->has_vs) vv = 0x800;
    else {
        vv = pyround(r->vs_fpm / 64.0);
        if (vv > 510) vv = 510;
        if (vv < -510) vv = -510;
        vv &= 0xFFF;
    }
    b[14] = (uint8_t)(hv >> 4);
    b[15] = (uint8_t)(((hv & 0xF) << 4) | (vv >> 8));
    b[16] = (uint8_t)(vv & 0xFF);
    b[17] = r->has_trk ? (uint8_t)(pyround(pymod_d(r->track_deg, 360.0) / (360.0 / 256)) & 0xFF) : 0;
    b[18] = (uint8_t)r->emitter;
    for (i = 0; r->callsign && r->callsign[i] && n < 8; i++) {
        char c = r->callsign[i];
        if (c >= 'a' && c <= 'z') c = (char)(c - 32);
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) cs[n++] = c;
    }
    while (n < 8) cs[n++] = ' ';
    memcpy(b + 19, cs, 8);
    b[27] = (uint8_t)((r->emergency >= 0 && r->emergency <= 6 ? r->emergency : 0) << 4); /* ICD 3.5.1.12: 7-15 reserved */
    return sb_frame(b, sizeof b, out, cap);
}

/* ------------------------------------------------------------------ Mode S */

static uint32_t bits(const uint8_t *m, int start, int n) {
    uint32_t v = 0;
    int i;
    for (i = 0; i < n; i++) {
        int p = start + i;
        v = (v << 1) | ((m[p >> 3] >> (7 - (p & 7))) & 1);
    }
    return v;
}
#define ME(m, s, n) bits((m), 32 + (s), (n))

#include "sbdecode.c" /* 1090ES and UAT field decoding, written from docs/Decoder-Spec.md */

/* GDL90 emitter categories (GDL 90 ICD Table 11) from ADS-B (typecode, CA): sets A, B, C are type codes 4, 3, 2
   (EASA CS-ACNS Table 13); reserved codes and set D have no category. As bridge.py _EMITTER */
static int emitter_for(int tc, int ca) {
    if (tc == 4 && ca >= 1 && ca <= 7) return ca;
    if (tc == 3) {
        static const int m3[8] = {0, 9, 10, 11, 12, 0, 14, 15};
        return m3[ca & 7];
    }
    if (tc == 2) {
        static const int m2[8] = {0, 17, 18, 19, 20, 21, 0, 0};
        return m2[ca & 7];
    }
    return 0;
}

/* NIC of a position typecode with the integrity supplements at 0 (as bridge.py _NIC_BY_TC) */
static int nic_for_tc(int tc) {
    switch (tc) {
    case 9: return 11; case 10: return 10; case 11: return 8; case 12: return 7;
    case 13: return 6; case 14: return 5; case 15: return 4; case 16: return 2;
    case 17: return 1; case 18: return 0; case 20: return 11; case 21: return 10;
    case 22: return 0; case 5: return 11; case 6: return 10; case 7: return 8; case 8: return 0;
    default: return 8;
    }
}

/* NIC of a position message with the supplements of the operational status (ICAO Doc 9871 B.2.3.10.6 and Table C-28,
   bridge.py nic_for). TC 11 is NIC 9 and TC 16 NIC 3 when the supplements say so: version 2 needs supplement-A
   and supplement-B (ME bit 8 of the position), version 1 has only the one supplement. On the surface, TC 7 with
   supplement-A is NIC 9 (version 2: with supplement-C 0), and version 2 gives TC 8 NIC 7, 6, 6 or 0 by
   supplements A and C. An unknown version, or a combination no table lists, keeps the lower value. */
static int nic_for(int tc, int version, int sup_a, int sup_b, int sup_c) {
    int nic = nic_for_tc(tc);
    if ((tc == 11 || tc == 16) && sup_a && (version == 1 || (version == 2 && sup_b))) nic++;
    if (tc == 7 && sup_a && (version == 1 || (version == 2 && !sup_c))) nic = 9;
    if (tc == 8 && version == 2) nic = sup_a ? (sup_c ? 7 : 6) : (sup_c ? 6 : 0);
    return nic;
}

/* ICAO/Mode A flag (IMF) of a TIS-B or ADS-R message: 1 when the AA field is not an ICAO address (Doc 9871
   C.3.4, C.4.4). Its bit depends on the message: ME bit 8 of an airborne position, 21 of a surface position, 9 of a
   velocity and 56 of an ADS-R operational status. Identification messages have none: they are sent for ICAO
   addresses only. ADS-R status and target state (TC 28, 29) carry it too, but are not decoded. */
static int modes_imf(const uint8_t *m) {
    int tc = m[4] >> 3, adsr = (m[0] & 7) == 6;
    if (tc >= 5 && tc <= 8) return (int)ME(m, 20, 1);
    if ((tc >= 9 && tc <= 18) || (tc >= 20 && tc <= 22)) return m[4] & 1;
    if (tc == 19) return (int)ME(m, 8, 1);
    if (adsr && tc == 31) return (int)ME(m, 55, 1);
    return 0;
}

/* GDL90 address type of a DF17/18 message, or -1 for one that is not decoded (Doc 9871 Table C-37): DF18 CF 2 fine
   TIS-B (IMF 1: a Mode A code and track file number), CF 5 TIS-B with a non-ICAO address (IMF 1 reserved), CF 6
   ADS-R (IMF 1: an anonymous or ground vehicle address); coarse TIS-B, management and reserved are not decoded */
static int modes_addr_type(const uint8_t *m) {
    int cf = m[0] & 7;
    if ((m[0] >> 3) != 18) return 0;
    switch (cf) {
    case 0: return 0;
    case 1: return 1;
    case 2: return modes_imf(m) ? 3 : 2;
    case 5: return modes_imf(m) ? -1 : 3;
    case 6: return modes_imf(m) ? 1 : 0;
    default: return -1;
    }
}

int sbd_decode_modes(const uint8_t m[14], sbd_modes *r) {
    int tc;
    memset(r, 0, sizeof *r);
    r->df = m[0] >> 3;
    if ((r->df != 17 && r->df != 18) || sbd_crc24(m) || (r->addr_type = modes_addr_type(m)) < 0) return 0;
    r->icao = ((uint32_t)m[1] << 16) | ((uint32_t)m[2] << 8) | m[3];
    r->tc = tc = m[4] >> 3;
    if (tc >= 1 && tc <= 4) {
        r->has_callsign = 1;
        sbd_callsign(m, r->callsign);
        r->emitter = emitter_for(tc, m[4] & 7);
    } else if ((tc >= 5 && tc <= 18) || (tc >= 20 && tc <= 22)) {
        r->has_cpr = 1;
        r->surface = tc <= 8;
        r->cpr_odd = sbd_cpr_odd(m);
        r->has_alt = sbd_altitude(m, tc, &r->alt_ft);
        if (r->surface) sbd_surface_velocity(m, &r->vel);
        r->has_vel = r->surface && (r->vel.has_spd || r->vel.has_trk);
    } else if (tc == 19 && ME(m, 5, 3) >= 1 && ME(m, 5, 3) <= 4) { /* subtypes 0 and 5-7 are reserved */
        sbd_airborne_velocity(m, &r->vel);
        r->has_vel = 1;
    } else if (tc == 31 && ME(m, 5, 3) <= 1) {
        r->has_opstatus = 1;
        r->adsb_version = (int)ME(m, 40, 3);
        if (r->adsb_version >= 1) {
            r->nic_sup_a = (int)ME(m, 43, 1);
            r->nacp = (int)ME(m, 44, 4);
        }
    }
    return 1;
}

/* ------------------------------------------------------------------ UAT (DO-282B) Reed-Solomon */

static uint8_t gf_exp[512], gf_log[256];
static int gf_ready = 0;

static void gf_init(void) {
    int i, x = 1;
    for (i = 0; i < 255; i++) {
        gf_exp[i] = (uint8_t)x;
        gf_log[x] = (uint8_t)i;
        x <<= 1;
        if (x & 0x100) x ^= 0x187;
    }
    for (i = 255; i < 512; i++) gf_exp[i] = gf_exp[i - 255];
    gf_ready = 1;
}
static uint8_t gmul(uint8_t a, uint8_t b) { return (a && b) ? gf_exp[gf_log[a] + gf_log[b]] : 0; }
static uint8_t gdiv(uint8_t a, uint8_t b) {
    return a ? gf_exp[(gf_log[a] + 255 - gf_log[b]) % 255] : 0;
}
static uint8_t apow(long e) { return gf_exp[pymod_l(e, 255)]; }
#define FCR 120

static uint8_t poly_eval_hi(const uint8_t *p, size_t n, uint8_t x) { /* p[0] highest degree */
    uint8_t y = 0;
    size_t i;
    for (i = 0; i < n; i++) y = (uint8_t)(gmul(y, x) ^ p[i]);
    return y;
}

int sb_uat_correct(const uint8_t *block, size_t n, uint8_t *out, int *nerr_out) {
    uint8_t cw[48], synd[14], lam[16], prev[16], tmp[32], omega[14];
    int nroots, j, k, L = 0, m = 1, lam_len = 1, prev_len = 1, nerr, npos = 0, pos[16];
    uint8_t bcoef = 1;
    if (!gf_ready) gf_init();
    if (n == 48) nroots = 14;
    else if (n == 30) nroots = 12;
    else return 0;
    memcpy(cw, block, n);
    {
        int any = 0;
        for (j = 0; j < nroots; j++) {
            synd[j] = poly_eval_hi(cw, n, apow(FCR + j));
            any |= synd[j];
        }
        if (!any) {
            memcpy(out, cw, n - nroots);
            *nerr_out = 0;
            return 1;
        }
    }
    memset(lam, 0, sizeof lam);
    memset(prev, 0, sizeof prev);
    lam[0] = 1;
    prev[0] = 1;
    for (k = 0; k < nroots; k++) {
        uint8_t d = synd[k], coef;
        int i, slen, newlen;
        for (i = 1; i <= L; i++)
            if (i < lam_len) d ^= gmul(lam[i], synd[k - i]);
        if (d == 0) { m++; continue; }
        coef = gdiv(d, bcoef);
        slen = m + prev_len;
        newlen = lam_len > slen ? lam_len : slen;
        if (newlen > 16) return 0;
        memset(tmp, 0, sizeof tmp);
        memcpy(tmp, lam, (size_t)lam_len);
        for (i = 0; i < prev_len; i++) tmp[m + i] ^= gmul(coef, prev[i]);
        if (2 * L <= k) {
            memcpy(prev, lam, sizeof lam);
            prev_len = lam_len;
            L = k + 1 - L;
            bcoef = d;
            m = 1;
        } else m++;
        memcpy(lam, tmp, 16);
        lam_len = newlen;
    }
    while (lam_len > 1 && lam[lam_len - 1] == 0) lam_len--;
    nerr = lam_len - 1;
    if (nerr == 0 || nerr > nroots / 2) return 0;
    for (j = 0; j < (int)n; j++) { /* Chien search over the shortened block */
        long deg = (long)n - 1 - j;
        uint8_t xinv = apow(-deg), y = 0;
        int i;
        for (i = lam_len - 1; i >= 0; i--) y = (uint8_t)(gmul(y, xinv) ^ lam[i]);
        if (y == 0) {
            if (npos >= 16) return 0;
            pos[npos++] = j;
        }
    }
    if (npos != nerr) return 0;
    memset(omega, 0, sizeof omega);
    for (j = 0; j < nroots; j++)
        for (k = 0; k < lam_len; k++)
            if (j + k < nroots) omega[j + k] ^= gmul(synd[j], lam[k]);
    for (j = 0; j < npos; j++) { /* Forney */
        long deg = (long)n - 1 - pos[j];
        uint8_t xinv = apow(-deg), om = 0, dl = 0, mag;
        int i;
        for (i = nroots - 1; i >= 0; i--) om = (uint8_t)(gmul(om, xinv) ^ omega[i]);
        for (i = 1; i < lam_len; i += 2) dl ^= gmul(lam[i], apow(-deg * (i - 1)));
        if (dl == 0) return 0;
        mag = gmul(apow(deg * (1 - FCR)), gdiv(om, dl));
        cw[pos[j]] ^= mag;
    }
    for (j = 0; j < nroots; j++)
        if (poly_eval_hi(cw, n, apow(FCR + j))) return 0;
    memcpy(out, cw, n - nroots);
    *nerr_out = nerr;
    return 1;
}

static int uat_decode_frame(const uint8_t *msg, size_t len, sbd_uat *r) {
    /* bytes 1-3: GDL90 time of reception (ff ff ff = not valid), skipped whatever its value. The Sentry
       sends raw FEC blocks only. */
    if (len < 4 || msg[0] != 0x24 || (len - 4 != 48 && len - 4 != 30)) return 0;
    return sbd_decode_uat(msg + 4, len - 4, r);
}

/* ------------------------------------------------------------------ bridge */

void sb_config_defaults(sb_config *c) {
    memset(c, 0, sizeof *c);
    c->sentry_ip = 0xC0A80401u;
    c->ownship_icao = -1;
    c->stale_s = 15.0;
}

size_t sb_bridge_size(void) { return sizeof(sb_bridge); }

void sb_init(sb_bridge *b, const sb_config *cfg) {
    memset(b, 0, sizeof *b);
    b->cfg = *cfg;
    b->fresh = 1;
    b->enable_last = -1e9;
    b->refuse_until = -HUGE_VAL; /* no refusal yet, whatever the clock's origin */
    if (!crc_ready) crc_init();
    if (!gf_ready) gf_init();
}

static sb_target *find_target(sb_bridge *b, uint32_t icao, int addr_type) {
    int i;
    for (i = 0; i < SB_MAX_TARGETS; i++)
        if (b->targets[i].used && b->targets[i].icao == icao &&
            b->targets[i].addr_type == addr_type) return &b->targets[i];
    return NULL;
}

/* Ownship position fit for one use: available, under 10 s old, and integrity (NIC) and accuracy (NACp) at
   least min_nic and min_nacp (ICD Table 10; 0 is unknown). verification/SPECIFICATION-DECISIONS.md section 2. */
static int own_for(const sb_bridge *b, double now, int min_nic, int min_nacp) {
    return b->has_own && now - b->own_t <= 10 && b->own_nic >= min_nic && b->own_nacp >= min_nacp;
}
#define OWN_REF_NIC 1      /* CPR reference and range plot: containment under 20 NM */
#define OWN_CALLOUT_NIC 5  /* callouts: not degraded per the ICD's MFD recommendation (NIC or NACp 4 or lower) */
#define OWN_CALLOUT_NACP 5
#define OWN_GHOST_NACP 7   /* the 0.2 NM ownship-ghost test: accuracy under 0.1 NM */

/* Which reference: 1 ownship, 2 --ref, 0 none */
static int ref_position(sb_bridge *b, double now, double *lat, double *lon) {
    if (own_for(b, now, OWN_REF_NIC, 0)) { *lat = b->own_lat; *lon = b->own_lon; return 1; }
    if (b->cfg.has_ref) { *lat = b->cfg.ref_lat; *lon = b->cfg.ref_lon; return 2; }
    return 0;
}

/* Range plot: called with every accepted position a target sent directly (direct: DF17, DF18 CF 0/1, UAT
   qualifier 0, 1 or 4) */
static void note_range(sb_bridge *b, int band, double lat, double lon, double now) {
    double rlat, rlon, d, brg;
    int s;
    if (!ref_position(b, now, &rlat, &rlon)) return;
    d = dist_nm(rlat, rlon, lat, lon);
    brg = bearing_deg(rlat, rlon, lat, lon);
    s = (int)(brg / (360.0 / SB_RANGE_SECTORS));
    if (s >= SB_RANGE_SECTORS) s = SB_RANGE_SECTORS - 1; /* a bearing a hair below 0 rounds up to 360 */
    if (d > b->range_nm[band][s]) b->range_nm[band][s] = d;
}

double sb_range_nm(const sb_bridge *b, int band, int sector) {
    if (band < 0 || band > 1 || sector < 0 || sector >= SB_RANGE_SECTORS) return 0;
    return b->range_nm[band][sector];
}

void sb_range_reset(sb_bridge *b) { memset(b->range_nm, 0, sizeof b->range_nm); }

static int acquiring(const sb_target *t, double now) { return !t->has_pos && now - t->first_seen < ACQUIRE_S; }

/* Rule 4 tier (SPECIFICATION-DECISIONS section 7): the latest position message put the target under SURE_NM of
   the reference in use now (src, from ref_position). Measured against another reference, or with none, it is
   not. Read only while the target is acquiring, which bounds the evidence's age by ACQUIRE_S. */
static int sure_now(const sb_target *t, int src) { return src && t->sure == src; }

/* Eviction order when the table is full (bridge.py _target): a target not being reported (lost, stale, or
   never positioned and older than ACQUIRE_S) heard least recently; when more than ACQUIRE_SLOTS new targets
   are still collecting their first position, one of those (admitted on an unsure distance first, then the
   oldest); a positioned target, the farthest from
   the reference (without one, the one heard least recently); last, a new target (in the same order). Smaller key goes
   first; the lowest slot wins a tie. has_ref: the reference in use (ref_position). */
static void evict_key(const sb_bridge *b, sb_target *t, double now, int crowded, int has_ref, double rlat,
                      double rlon, double k[3]) {
    if (acquiring(t, now)) {
        k[0] = crowded ? 1 : 3; k[1] = sure_now(t, has_ref); k[2] = t->first_seen; /* unsure ones first */
    } else if (!t->has_pos || t->lost || now - t->pos_t > b->cfg.stale_s) {
        k[0] = 0; k[1] = t->last_seen; k[2] = 0;
    } else {
        /* Every newcomer scans the whole table. Distances are cached until the reference or the target's
           position changes, so boards without an FPU keep up (bridge.py _target does the same). */
        if (has_ref && t->ref_gen != b->ref_gen) {
            t->ref_nm = dist_nm(rlat, rlon, t->lat, t->lon);
            t->ref_gen = b->ref_gen;
        }
        k[0] = 2; k[1] = has_ref ? -t->ref_nm : 0.0; k[2] = t->last_seen;
    }
}

static int is_air_tc(int tc) { return (tc >= 9 && tc <= 18) || (tc >= 20 && tc <= 22); }

#define SURE_NM (360.0 - MAX_GLOBAL_REF_NM) /* an airborne alias inside radio range is at least this far */

/* A newcomer's distance from the reference, for admission only: a UAT position (pos), or one 1090ES position
   message decoded against the reference. The decode picks the candidate nearest the reference, so the newcomer is
   at least that far; it is that far when within half a CPR zone (180 NM airborne, 45 NM surface), else one zone
   farther. *sure (1090ES only): airborne under SURE_NM, so the estimate is the distance, as an alias would lie
   beyond radio range. A UAT newcomer is positioned at once, so it never needs the tier. Never reported (O2).
   HUGE_VAL when the message carries no position. */
static double newcomer_nm(const uint8_t *m, const double *pos, double rlat, double rlon, int *sure) {
    double lat, lon, d;
    int tc;
    *sure = 0;
    if (pos) return dist_nm(rlat, rlon, pos[0], pos[1]);
    tc = m[4] >> 3;
    if (is_air_tc(tc)) sbd_cpr_local(m, 360.0, rlat, rlon, &lat, &lon);
    else if (tc >= 5 && tc <= 8) sbd_cpr_local(m, 90.0, rlat, rlon, &lat, &lon);
    else return HUGE_VAL;
    if (!(lat >= -90 && lat <= 90)) return HUGE_VAL; /* a decode no position passes (accept_pos) tells nothing */
    d = dist_nm(rlat, rlon, lat, lon);
    *sure = is_air_tc(tc) && d < SURE_NM;
    return d;
}

/* The new target, or NULL when a full table turns it away (SPECIFICATION-DECISIONS section 7):
   - the victim would be a reported target, the farthest, and the newcomer is not known to be nearer (with a
     reference): otherwise far aircraft displace each other, crowd the table with targets that have no
     position yet, and a near newcomer waits for a slot;
   - or the table is crowded and the victim would be a new target that has had less than MIN_RESIDENCE_S to
     collect its CPR pair, and the newcomer is a 1090ES target (m), which needs a pair too; a UAT message
     (pos) positions its target at once. Without that, newcomers evict each other faster than any can pair.
     A newcomer whose distance is sure still replaces such a target that is not sure now (a possible alias of a
     far aircraft), which sure ones are kept ahead of (sure_now). */
static sb_target *new_target(sb_bridge *b, uint32_t icao, int addr_type, double now, const uint8_t *m,
                             const double *pos) {
    int i, victim = -1, sure = 0, has_ref;
    double rlat = 0, rlon = 0, est = HUGE_VAL;
    sb_target *t;
    has_ref = ref_position(b, now, &rlat, &rlon);
    if (has_ref) est = newcomer_nm(m, pos, rlat, rlon, &sure);
    for (i = 0; i < SB_MAX_TARGETS; i++)
        if (!b->targets[i].used) { victim = i; break; }
    if (victim < 0) {
        double best[3], k[3];
        int crowded, n_acquiring = 0;
        /* Turned-away aircraft keep sending: skip the full scan until the newest refusal's victim is due. */
        if (now < b->refuse_until && m && !sure) return NULL;
        if (has_ref && (!b->ref_gen || rlat != b->ref_at_lat || rlon != b->ref_at_lon)) {
            b->ref_at_lat = rlat; b->ref_at_lon = rlon;
            if (!++b->ref_gen) b->ref_gen = 1; /* 0 means never measured */
        }
        for (i = 0; i < SB_MAX_TARGETS; i++) n_acquiring += acquiring(&b->targets[i], now);
        crowded = n_acquiring > ACQUIRE_SLOTS;
        victim = 0;
        evict_key(b, &b->targets[0], now, crowded, has_ref, rlat, rlon, best);
        for (i = 1; i < SB_MAX_TARGETS; i++) {
            evict_key(b, &b->targets[i], now, crowded, has_ref, rlat, rlon, k);
            if (k[0] < best[0] || (k[0] == best[0] && (k[1] < best[1] || (k[1] == best[1] && k[2] < best[2])))) {
                victim = i;
                memcpy(best, k, sizeof best);
            }
        }
        if (crowded && acquiring(&b->targets[victim], now) &&
            now - b->targets[victim].first_seen < MIN_RESIDENCE_S && m && !(sure && !sure_now(&b->targets[victim], has_ref))) {
            b->refuse_until = b->targets[victim].first_seen + MIN_RESIDENCE_S;
            return NULL;
        }
        if (has_ref && best[0] == 2 && !(est < -best[1])) return NULL;
    }
    t = &b->targets[victim];
    memset(t, 0, sizeof *t);
    t->used = 1;
    t->icao = icao;
    t->addr_type = (uint8_t)addr_type;
    t->nic = 8;
    t->nacp = 0; /* unknown until a decoded mode-status message supplies it */
    t->adsb_version = -1;
    t->first_seen = now;
    t->airborne = 1;
    return t;
}

/* Rule 4 tier of a target without a position: each 1090ES position message measures it against the reference in
   use, so the latest one decides, either way. A message without a position, or no reference, changes nothing. */
static void note_estimate(sb_bridge *b, sb_target *t, const uint8_t *m, double now) {
    double rlat = 0, rlon = 0;
    int sure, src = ref_position(b, now, &rlat, &rlon);
    if (src && newcomer_nm(m, NULL, rlat, rlon, &sure) != HUGE_VAL) t->sure = (uint8_t)(sure ? src : 0);
}

static int accept_pos(const sb_bridge *b, const sb_target *t, double lat, double lon, double now, int has_ref,
                      double rlat, double rlon, double limit_nm) {
    if (!(lat >= -90 && lat <= 90) || !(lon >= -180 && lon <= 180)) return 0;
    if (has_ref && dist_nm(rlat, rlon, lat, lon) > limit_nm) return 0;
    /* Speed gate, with slack for CPR rounding and arrival jitter between closely spaced messages */
    if (t->has_pos && now >= t->pos_t && now - t->pos_t < 30) {
        /* Arrival time understates the time between two positions delivered in one burst after a stall (the
           Sentry's time-of-reception field is never valid). Its heartbeats share the ordered stream, so k of
           them received in between put the two positions less than k + 1 seconds apart. */
        double dt = now - t->pos_t;
        uint32_t k = b->heartbeats - t->pos_hb;
        if (k && (k + 1) * HEARTBEAT_S > dt) dt = (k + 1) * HEARTBEAT_S;
        if (dist_nm(t->lat, t->lon, lat, lon) > MAX_TARGET_KT * dt / 3600.0 + JUMP_SLACK_NM) return 0;
    }
    return 1;
}

static void set_pos(sb_bridge *b, sb_target *t, double lat, double lon, const uint8_t *m, int tc, double now) {
    t->has_pos = 1;
    t->lost = 0;
    t->lat = lat;
    t->lon = lon;
    t->pos_t = now;
    t->pos_hb = b->heartbeats;
    t->ref_gen = 0;
    /* ME bit 8 is supplement-B in ADS-B; in TIS-B and ADS-R it is the IMF. ADS-R sends supplement-B in its
       operational status (Doc 9871 C.4.4.7); TIS-B sends none, so it keeps the lower NIC */
    t->nic = (uint8_t)nic_for(tc, t->adsb_version, t->nic_sup_a,
                              ((m[0] >> 3) == 17 || (m[0] & 7) <= 1) ? (m[4] & 1) : (m[0] & 7) == 6 && t->nic_sup_b,
                              t->nic_sup_c);
    b->stats.pos_decoded++;
    if ((m[0] >> 3) == 17 || (m[0] & 7) <= 1) note_range(b, 0, lat, lon, now);
}

/* Keep the message as the even or odd half of a CPR pair. A pair never mixes surface and airborne
   messages, so a half of the other kind is dropped. */
static void store_cpr(sb_target *t, const uint8_t *m, double now) {
    int surf = sbd_typecode(m) <= 8;
    if (t->has_even && (sbd_typecode(t->even) <= 8) != surf) t->has_even = 0;
    if (t->has_odd && (sbd_typecode(t->odd) <= 8) != surf) t->has_odd = 0;
    if (sbd_cpr_odd(m)) { memcpy(t->odd, m, 14); t->odd_t = now; t->has_odd = 1; }
    else { memcpy(t->even, m, 14); t->even_t = now; t->has_even = 1; }
}

/* The odd half's time for the pair decode, which places the newer half: on a tie (both halves in one
   datagram) the message just received (m) is the newer. */
static double odd_time(const sb_target *t, const uint8_t *m) {
    return t->even_t == t->odd_t && !sbd_cpr_odd(m) ? t->odd_t - 1 : t->odd_t;
}

/* returns 0, or -1 when the reference rejects the CPR pair (counted as modes_other by the caller) */
static int do_airborne(sb_bridge *b, sb_target *t, const uint8_t *m, int tc, double now) {
    double lat = 0, lon = 0, rlat = 0, rlon = 0;
    int32_t alt;
    t->airborne = 1;
    if (tc < 19) { /* 20-22 carry GNSS height, which a traffic report has no field for */
        t->has_alt = (uint8_t)sbd_altitude(m, tc, &alt);
        if (t->has_alt) { t->alt_ft = alt; t->alt_t = now; }
    }
    store_cpr(t, m, now);
    /* 1) local decode against the target's own recent position */
    if (t->has_pos && now - t->pos_t < 60) {
        sbd_cpr_local(m, 360.0, t->lat, t->lon, &lat, &lon);
        if (accept_pos(b, t, lat, lon, now, 1, t->lat, t->lon, MAX_LOCAL_REF_NM)) { set_pos(b, t, lat, lon, m, tc, now); return 0; }
        /* Lost track: stop reporting, but keep the last accepted position as the speed-check anchor
           so neither this jump nor a repeat of it can return through the decodes below. */
        t->lost = 1;
    }
    /* 2) global decode from an even/odd pair */
    if (t->has_even && t->has_odd && fabs(t->even_t - t->odd_t) <= GLOBAL_PAIR_WINDOW_S) {
        int tc0 = sbd_typecode(t->even), tc1 = sbd_typecode(t->odd);
        int ok = (tc0 >= 9 && tc0 <= 18 && tc1 >= 9 && tc1 <= 18) || (tc0 >= 20 && tc0 <= 22 && tc1 >= 20 && tc1 <= 22);
        if (!ok) return -1;
        if (sbd_cpr_global(t->even, t->odd, t->even_t, odd_time(t, m), &lat, &lon)) {
            /* 170 NM is the local-CPR ambiguity radius; a global fix only has to be in radio range. */
            int hr = ref_position(b, now, &rlat, &rlon);
            if (accept_pos(b, t, lat, lon, now, hr, rlat, rlon, MAX_GLOBAL_REF_NM)) { set_pos(b, t, lat, lon, m, tc, now); return 0; }
            b->stats.pos_rejected++;
            return 0;
        }
    }
    /* No decode of one message against ownship or --ref (O2): it is right only within 180 NM of the reference,
       and an aircraft at altitude can be heard from farther, which would put it one zone (360 NM) nearer. */
    return 0;
}

/* One surface message is right only within 45 NM of its reference (half a 90 NM zone), and nothing bounds
   how far from an aircraft in flight a surface target can be heard. So one message is placed only against
   the target's own recent position; a first position needs an even/odd pair, which fixes the position
   within its zone and leaves only the hemisphere and the longitude quadrant to ownship or --ref. */
static void do_surface(sb_bridge *b, sb_target *t, const uint8_t *m, int tc, double now) {
    double rlat = 0, rlon = 0, lat = 0, lon = 0;
    sbd_velocity v;
    t->airborne = 0;
    store_cpr(t, m, now);
    if (t->has_pos && now - t->pos_t < 60) {
        sbd_cpr_local(m, 90.0, t->lat, t->lon, &lat, &lon);
        if (accept_pos(b, t, lat, lon, now, 0, 0, 0, 0) && dist_nm(t->lat, t->lon, lat, lon) < 40)
            set_pos(b, t, lat, lon, m, tc, now);
    } else if (!ref_position(b, now, &rlat, &rlon)) {
        return;
    } else if (t->has_even && t->has_odd && fabs(t->even_t - t->odd_t) <= GLOBAL_PAIR_WINDOW_S &&
               sbd_cpr_surface(t->even, t->odd, t->even_t, odd_time(t, m), rlat, rlon, &lat, &lon)) {
        if (accept_pos(b, t, lat, lon, now, 1, rlat, rlon, MAX_GLOBAL_REF_NM)) set_pos(b, t, lat, lon, m, tc, now);
        else b->stats.pos_rejected++;
    }
    sbd_surface_velocity(m, &v);
    if (v.has_spd) { t->has_gs = 1; t->gs_kt = v.spd; t->spd_type = 0; t->gs_t = now; }
    if (v.has_trk) { t->has_trk = 1; t->track_deg = v.trk; t->track_type = 1; t->trk_t = now; }
    t->has_vs = 1;
    t->vs_fpm = 0;
    t->vs_t = now;
}

static void raw_modes(sb_bridge *b, const uint8_t *msg, size_t len, double now) {
    const uint8_t *body;
    uint8_t m[14];
    int df, tc, addr_type;
    uint32_t icao;
    sb_target *t;
    /* ID, 3-byte GDL90 time of reception (ff ff ff = not valid), then the 14-byte message with its parity.
       The Sentry passes the message on unchanged in Compatibility Mode. */
    if (len != 18) { b->stats.modes_other++; return; }
    body = msg + 4;
    df = body[0] >> 3;
    if (df != 17 && df != 18) { b->stats.modes_other++; return; }
    if (sbd_crc24(body)) { b->stats.modes_bad_parity++; return; } /* DF17/18: plain parity, remainder 0 */
    if ((addr_type = modes_addr_type(body)) < 0) { b->stats.modes_other++; return; }
    icao = ((uint32_t)body[1] << 16) | ((uint32_t)body[2] << 8) | body[3];
    if ((addr_type == 0 || addr_type == 2) && b->cfg.ownship_icao >= 0 &&
        icao == (uint32_t)b->cfg.ownship_icao) return;
    b->stats.modes_msgs++;
    memcpy(m, body, 14);
    t = find_target(b, icao, addr_type);
    if (!t && !(t = new_target(b, icao, addr_type, now, m, NULL))) return;
    t->last_seen = now;
    t->msgs++;
    if (!t->has_pos) note_estimate(b, t, m, now);
    tc = body[4] >> 3;
    if (tc >= 1 && tc <= 4) {
        sbd_callsign(m, t->callsign);
        t->emitter = (uint8_t)emitter_for(tc, body[4] & 7);
    } else if (tc >= 5 && tc <= 8) {
        do_surface(b, t, m, tc, now);
    } else if (is_air_tc(tc)) {
        if (do_airborne(b, t, m, tc, now) < 0) {
            b->stats.modes_other++;
            logf_(b, "decode error %06X tc=%d: Incorrect or inconsistent message types", icao, tc);
        }
    } else if (tc == 19 && ME(m, 5, 3) >= 1 && ME(m, 5, 3) <= 4) { /* subtypes 0 and 5-7 are reserved */
        sbd_velocity v;
        sbd_airborne_velocity(m, &v);
        /* the latest message is the current state: a field it marks unavailable is cleared */
        if (v.has_spd) {
            t->has_gs = 1; t->gs_kt = v.spd; t->spd_type = (uint8_t)(v.gs_type ? 0 : v.tas ? 2 : 1); t->gs_t = now;
        } else t->has_gs = 0;
        if (v.has_trk) {
            t->has_trk = 1; t->track_deg = v.trk; t->track_type = (uint8_t)(v.gs_type ? 1 : 2); t->trk_t = now;
        } else t->has_trk = 0;
        t->has_vs = (uint8_t)v.has_vs;
        t->vs_fpm = v.vs;
        if (v.has_vs) t->vs_t = now;
    } else if (tc == 31 && ME(m, 5, 3) <= 1) {
        /* Aircraft operational status: version in ME bits 41-43. DO-260A/B (version 1 or 2) put NIC
           supplement-A in ME bit 44 and NACp in ME bits 45-48. Version 0 has neither, so those targets
           keep NACp 0 (unknown) and the lower NIC. */
        t->adsb_version = (int8_t)ME(m, 40, 3);
        if (t->adsb_version >= 1) {
            t->nic_sup_a = (uint8_t)ME(m, 43, 1);
            t->nacp = (uint8_t)ME(m, 44, 4);
        }
        if (t->adsb_version == 2 && ME(m, 5, 3) == 1) t->nic_sup_c = (uint8_t)ME(m, 19, 1); /* surface CC, ME bit 20 */
        /* ADS-R airborne CC: ME bit 20 ("reserved for ADS-R", Table C-23) is supplement-B (C.4.4.7) */
        if (t->adsb_version == 2 && ME(m, 5, 3) == 0 && (m[0] >> 3) == 18 && (m[0] & 7) == 6)
            t->nic_sup_b = (uint8_t)ME(m, 19, 1);
    }
}

static void track_uat(sb_bridge *b, const sbd_uat *rp, double now) {
    sbd_uat r = *rp;
    int addr_type;
    double pos[2];
    sb_target *t;
    /* qualifier 6: ADS-R with a non-ICAO address (ICAO Doc 9861 Table I-2-4), like DF18 CF 6 with IMF 1 */
    static const int qmap[8] = {0, 1, 2, 3, 4, -1, 1, -1};
    b->stats.uat_msgs++;
    if (r.fec_errors) b->stats.uat_fixed++;
    addr_type = qmap[r.qualifier];
    if (addr_type < 0 || !r.has_pos) { b->stats.uat_skipped++; return; }
    if ((r.qualifier == 0 || r.qualifier == 2) && b->cfg.ownship_icao >= 0 &&
        r.address == (uint32_t)b->cfg.ownship_icao)
        return;
    pos[0] = r.lat;
    pos[1] = r.lon;
    t = find_target(b, r.address, addr_type);
    if (!t && !(t = new_target(b, r.address, addr_type, now, NULL, pos))) return;
    t->last_seen = now;
    t->msgs++;
    t->uat = 1;
    if (r.has_ms) {
        t->emitter = (uint8_t)r.emitter;
        t->nacp = (uint8_t)r.nacp;
        t->emergency = (uint8_t)r.emergency;
        if (r.callsign_is_flight_id && r.callsign[0]) { /* the field alternates with the squawk */
            memcpy(t->callsign, r.callsign, sizeof t->callsign);
        }
    }
    if (r.has_alt && !r.alt_geo) { t->has_alt = 1; t->alt_ft = r.alt_ft; t->alt_t = now; }
    else if (r.has_alt2 && r.alt_geo) { t->has_alt = 1; t->alt_ft = r.alt2_ft; t->alt_t = now; }
    else if (!r.has_alt) t->has_alt = 0; /* altitude unavailable; a geometric altitude alone leaves the baro one */
    t->airborne = (uint8_t)(r.airground != 2);
    t->has_gs = (uint8_t)r.has_gs;
    t->gs_kt = r.gs_kt;
    t->spd_type = 0;
    if (r.has_gs) t->gs_t = now;
    if (r.has_trk) {
        t->has_trk = 1; t->track_deg = r.track_deg; t->track_type = (uint8_t)r.track_type; t->trk_t = now;
    } else t->has_trk = 0;
    if (t->airborne) { t->has_vs = (uint8_t)r.has_vs; t->vs_fpm = r.vs_fpm; }
    else { t->has_vs = 1; t->vs_fpm = 0; }
    if (t->has_vs) t->vs_t = now;
    if (accept_pos(b, t, r.lat, r.lon, now, 0, 0, 0, 0)) {
        t->has_pos = 1;
        t->lost = 0;
        t->lat = r.lat;
        t->lon = r.lon;
        t->pos_t = now;
        t->pos_hb = b->heartbeats;
        t->ref_gen = 0;
        t->nic = (uint8_t)r.nic;
        b->stats.pos_decoded++;
        if (r.qualifier <= 1 || r.qualifier == 4) note_range(b, 1, r.lat, r.lon, now);
    } else
        b->stats.pos_rejected++;
}

static void raw_uat(sb_bridge *b, const uint8_t *msg, size_t len, double now) {
    sbd_uat r;
    if (uat_decode_frame(msg, len, &r)) track_uat(b, &r, now);
    else b->stats.uat_bad++;
}

void sb_feed_modes(sb_bridge *b, const uint8_t msg[14], double now) {
    uint8_t m[18] = {0x21, 0xFF, 0xFF, 0xFF}; /* as the Sentry frames it: ID, time of reception not valid */
    memcpy(m + 4, msg, 14);
    raw_modes(b, m, sizeof m, now);
}

void sb_feed_uat(sb_bridge *b, const uint8_t *data, size_t len, double now) {
    sbd_uat r;
    if (sbd_decode_uat(data, len, &r)) track_uat(b, &r, now);
    else b->stats.uat_bad++;
}

static void set_mode(sb_bridge *b, sb_mode mode) {
    sb_mode prev;
    if (b->fresh) {
        b->fresh = 0;
        b->encrypted_after_gap = mode == SB_MODE_ENCRYPTED;
    } else if (mode == SB_MODE_ENCRYPTED && b->mode != SB_MODE_ENCRYPTED)
        b->encrypted_after_gap = 0; /* switched mid-stream: deliberate */
    if (mode == SB_MODE_PUBLIC) b->enable_tries = 0;
    if (mode == b->mode) return;
    prev = b->mode;
    b->mode = mode;
    if (mode == SB_MODE_ENCRYPTED)
        logf_(b, "WARNING: Sentry %s ForeFlight (encrypted) mode. No traffic can be bridged. "
                 "Turn Compatibility Mode back on (sentry-ctl enable).",
              b->encrypted_after_gap ? "came up in" : "switched to");
    else if (prev == SB_MODE_ENCRYPTED)
        logf_(b, "Sentry is back in compatibility (public) mode");
}

typedef struct {
    sb_emit_fn emit;
    void *ctx;
    int n;
} emit_state;

int sb_feed(sb_bridge *b, const uint8_t *d, size_t n, uint32_t src_ip, double now, sb_emit_fn emit, void *ctx) {
    size_t i = 0;
    int relayed = 0;
    uint8_t raw[1024], out[2 * 1024 + 4];
    if (b->cfg.sentry_ip && src_ip != b->cfg.sentry_ip) return 0;
    b->stats.datagrams++;
    if (!b->has_last_rx || now - b->last_rx > STREAM_GAP_S) {
        b->fresh = 1;
        b->stream_starts++;
    }
    b->has_last_rx = 1;
    b->last_rx = now;
    while (i <= n) {
        /* one chunk between 0x7E flags (Python: datagram.split(b"\x7e")) */
        size_t j = i, rl = 0;
        int esc = 0, overflow = 0;
        while (j < n && d[j] != 0x7E) {
            uint8_t c = d[j++];
            if (esc) { c ^= 0x20; esc = 0; }
            else if (c == 0x7D) { esc = 1; continue; }
            if (rl < sizeof raw) raw[rl++] = c;
            else overflow = 1;
        }
        i = j + 1;
        if (overflow) { b->stats.crc_bad++; continue; } /* longer than any GDL90 frame: bad, as in bridge.py */
        if (rl < 3) continue;
        {
            size_t ml = rl - 2;
            uint16_t rx = (uint16_t)(raw[rl - 2] | (raw[rl - 1] << 8));
            uint8_t mid = raw[0];
            if (sb_crc16(raw, ml) != rx) { b->stats.crc_bad++; continue; }
            b->stats.frames[mid]++;
            if (mid == 0x00 && ml >= 7) {
                b->gps_valid = (raw[1] & 0x80) != 0;
                b->heartbeats++;
                set_mode(b, SB_MODE_PUBLIC);
            } else if (mid == 0x26) {
                set_mode(b, SB_MODE_ENCRYPTED);
            } else if (mid == 0x0A && ml >= 28) {
                own_report r;
                decode_ownship(raw, &r);
                /* ICD 3.4 marks an invalid fix with latitude, longitude and NIC all ZERO, so NIC 0 alone is an
                   available position of unknown integrity. 0, 0 is not a fix whatever NIC says (a device that
                   zeroes the position but not NIC must not become a reference); the 24-bit field reaches
                   +-180 degrees, and past +-90 is not a position. */
                if (fabs(r.lat) <= 90 && !(fabs(r.lat) < 1e-6 && fabs(r.lon) < 1e-6)) {
                    b->has_own = 1;
                    b->own_lat = r.lat;
                    b->own_lon = r.lon;
                    b->own_t = now;
                    b->own_nic = r.nic <= 11 ? r.nic : 0;
                    b->own_nacp = r.nacp <= 11 ? r.nacp : 0;
                    b->has_own_alt = r.has_alt;
                    b->own_alt = r.alt_ft;
                    b->has_own_trk = r.has_trk;
                    b->own_trk = r.trk;
                } else
                    b->has_own = 0; /* the latest report says no usable fix (sent once a second regardless, 3.4) */
            } else if (mid == 0x21) {
                raw_modes(b, raw, ml, now);
            } else if (mid == 0x24) {
                raw_uat(b, raw, ml, now);
            }
            if (b->cfg.relay && mid != 0x21 && mid != 0x24 && mid != 0x26 && mid != 0x25 && mid != 0x28) {
                size_t fl = sb_frame(raw, ml, out, sizeof out);
                if (fl && emit) emit(ctx, out, fl);
                relayed++;
            }
        }
    }
    return relayed;
}

static void ghost_check(sb_bridge *b, sb_target *t, double now) {
    int close;
    if ((t->addr_type != 0 && t->addr_type != 2) || b->cfg.ownship_icao >= 0 ||
        !own_for(b, now, 0, OWN_GHOST_NACP) || !t->has_alt || !b->has_own_alt) return;
    if (t->ghost_reported) return;
    close = dist_nm(b->own_lat, b->own_lon, t->lat, t->lon) <= 0.2 && abs(t->alt_ft - b->own_alt) <= 300;
    t->ghost_hits = close ? (uint16_t)(t->ghost_hits + 1) : 0;
    if (t->ghost_hits >= 10) {
        t->ghost_reported = 1;
        logf_(b, "HINT: target %06X has tracked ownship for 10 s. If that is this aircraft, "
                 "set it as the ownship ICAO (--ownship-icao %06X)", t->icao, t->icao);
    }
}

int sb_tick(sb_bridge *b, double now, sb_emit_fn emit, void *ctx) {
    int i, n = 0;
    uint8_t out[SB_MAX_FRAME];
    for (i = 0; i < SB_MAX_TARGETS; i++)
        if (b->targets[i].used && now - b->targets[i].last_seen > DROP_AFTER_S) b->targets[i].used = 0;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        sb_target *t = &b->targets[i];
        traffic r;
        size_t fl;
        /* each field ages on its own: a target that stops sending one must not show it stale */
        if (t->has_alt && now - t->alt_t > b->cfg.stale_s) t->has_alt = 0;
        if (t->has_gs && now - t->gs_t > b->cfg.stale_s) t->has_gs = 0;
        if (t->has_trk && now - t->trk_t > b->cfg.stale_s) t->has_trk = 0;
        if (t->has_vs && now - t->vs_t > b->cfg.stale_s) t->has_vs = 0;
        if (!t->used || !t->has_pos || t->lost || now - t->pos_t > b->cfg.stale_s) continue;
        ghost_check(b, t, now);
        memset(&r, 0, sizeof r);
        r.address = t->icao;
        r.lat = t->lat;
        r.lon = t->lon;
        r.has_alt = t->has_alt;
        r.alt_ft = t->alt_ft;
        r.airborne = t->airborne;
        r.nic = t->nic;
        r.nacp = t->nacp;
        r.has_gs = t->has_gs;
        r.gs_kt = t->gs_kt;
        r.has_vs = t->has_vs;
        r.vs_fpm = t->vs_fpm;
        r.has_trk = t->has_trk;
        r.track_deg = t->track_deg;
        r.track_type = t->has_trk ? t->track_type : 0;
        r.emitter = t->emitter;
        r.callsign = t->callsign;
        r.addr_type = t->addr_type;
        r.emergency = t->emergency;
        fl = encode_traffic(&r, out, sizeof out);
        if (fl && emit) emit(ctx, out, fl);
        n++;
    }
    b->stats.sent += (uint32_t)n;
    return n;
}

int sb_wants_enable(sb_bridge *b, double now) {
    if (b->mode == SB_MODE_ENCRYPTED && b->encrypted_after_gap && b->enable_tries < ENABLE_MAX_TRIES &&
        now - b->enable_last >= ENABLE_RETRY_S) {
        b->enable_tries++;
        b->enable_last = now;
        return 1;
    }
    return 0;
}

sb_mode sb_get_mode(const sb_bridge *b) { return b->mode; }
uint32_t sb_stream_starts(const sb_bridge *b) { return b->stream_starts; }
const sb_stats *sb_get_stats(const sb_bridge *b) { return &b->stats; }

int sb_summary(const sb_bridge *b, char *buf, size_t cap) {
    const sb_stats *s = &b->stats;
    int i, live = 0, live_uat = 0, targets = 0;
    size_t pos;
    static const char *names[] = {"?", "PUBLIC", "ENCRYPTED"};
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        const sb_target *t = &b->targets[i];
        if (!t->used) continue;
        targets++;
        if (t->has_pos && !t->lost) { live++; if (t->uat) live_uat++; }
    }
    pos = (size_t)snprintf(buf, cap, "mode=%s dgrams=%u frames[", names[b->mode], (unsigned)s->datagrams);
    for (i = 0; i < 256 && pos < cap; i++)
        if (s->frames[i]) pos += (size_t)snprintf(buf + pos, cap - pos, "%s%02X:%u", buf[pos - 1] == '[' ? "" : " ", i, (unsigned)s->frames[i]);
    if (pos < cap)
        pos += (size_t)snprintf(buf + pos, cap - pos,
                                "] modes=%u other=%u uat=%u(fixed %u, bad %u) targets=%d positioned=%d (uat %d) "
                                "sent=%u rejected=%u crc_bad=%u parity_bad=%u gps=%s ref=%s",
                                (unsigned)s->modes_msgs, (unsigned)s->modes_other, (unsigned)s->uat_msgs,
                                (unsigned)s->uat_fixed, (unsigned)s->uat_bad, targets, live, live_uat,
                                (unsigned)s->sent, (unsigned)s->pos_rejected, (unsigned)s->crc_bad,
                                (unsigned)s->modes_bad_parity,
                                b->gps_valid ? "ok" : "no",
                                b->has_own && b->own_nic >= OWN_REF_NIC ? "ownship" : (b->cfg.has_ref ? "fixed" : "none"));
    return (int)pos;
}

/* ------------------------------------------------------------------ feeds for other traffic tools */

const sb_target *sb_target_at(const sb_bridge *b, int i) {
    return i >= 0 && i < SB_MAX_TARGETS ? &b->targets[i] : NULL;
}

typedef struct { char *p; size_t cap, n; int ok; } outbuf;

static void put(outbuf *o, const char *fmt, ...) {
    va_list ap;
    int w;
    if (!o->ok) return;
    va_start(ap, fmt);
    w = vsnprintf(o->p + o->n, o->cap - o->n, fmt, ap);
    va_end(ap);
    if (w < 0 || (size_t)w >= o->cap - o->n) o->ok = 0;
    else o->n += (size_t)w;
}

static int done(outbuf *o) {
    if (!o->ok) { o->p[0] = 0; return 0; }
    return (int)o->n;
}

static int reported(const sb_target *t, double now, double stale_s) {
    return t->used && t->has_pos && !t->lost && now - t->pos_t <= stale_s;
}

/* The callsign as letters and digits only, as in a Traffic Report: nothing in it needs escaping. */
static void clean_callsign(const sb_target *t, char out[9]) {
    int i, n = 0;
    for (i = 0; i < 8 && t->callsign[i]; i++) {
        char c = t->callsign[i];
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) out[n++] = c;
    }
    out[n] = 0;
}

/* One BaseStation line: fields 1-10, then f[0..11] as fields 11-22 (callsign ... IsOnGround). */
static void sbs_msg(outbuf *o, int kind, const sb_target *t, const char *when, const char *const f[12]) {
    int i;
    put(o, "MSG,%d,1,1,%06X,1,%s,%s", kind, (unsigned)t->icao, when, when);
    for (i = 0; i < 12; i++) put(o, ",%s", f[i]);
    put(o, "\r\n");
}

int sb_sbs_lines(const sb_target *t, double now, double stale_s, const char *when, char *buf, size_t cap) {
    outbuf o;
    char cs[9], alt[16] = "", gs[16] = "", trk[16] = "", vs[16] = "", lat[16], lon[16];
    const char *f[12] = {"", "", "", "", "", "", "", "", "", "", "", ""};
    if (!cap) return 0;
    o.p = buf; o.cap = cap; o.n = 0; o.ok = 1;
    if (!reported(t, now, stale_s)) { buf[0] = 0; return 0; }
    if (t->has_alt && now - t->alt_t <= stale_s) snprintf(alt, sizeof alt, "%ld", (long)t->alt_ft);
    /* SBS has only a ground speed field: an airspeed is not one */
    if (t->has_gs && t->spd_type == 0 && now - t->gs_t <= stale_s) snprintf(gs, sizeof gs, "%ld", pyround(t->gs_kt));
    /* SBS has only a ground track field: a heading (track_type 2 or 3) is not one */
    if (t->has_trk && t->track_type == 1 && now - t->trk_t <= stale_s) snprintf(trk, sizeof trk, "%ld", pymod_l(pyround(t->track_deg), 360));
    if (t->has_vs && now - t->vs_t <= stale_s) snprintf(vs, sizeof vs, "%ld", (long)t->vs_fpm);
    snprintf(lat, sizeof lat, "%.5f", t->lat);
    snprintf(lon, sizeof lon, "%.5f", t->lon);
    clean_callsign(t, cs);
    if (cs[0]) {
        f[0] = cs;
        sbs_msg(&o, 1, t, when, f);
        f[0] = "";
    }
    f[1] = alt; f[4] = lat; f[5] = lon;
    if (t->airborne) {
        f[9] = t->emergency ? "-1" : "0"; /* Emergency */
        f[11] = "0";                      /* IsOnGround */
        sbs_msg(&o, 3, t, when, f);
        if (gs[0] || trk[0] || vs[0]) {
            const char *v[12] = {"", "", gs, trk, "", "", vs, "", "", "", "", ""};
            sbs_msg(&o, 4, t, when, v);
        }
    } else {
        f[2] = gs; f[3] = trk; f[11] = "-1";
        sbs_msg(&o, 2, t, when, f);
    }
    return done(&o);
}

int sb_target_json(const sb_target *t, double now, double stale_s, char *buf, size_t cap) {
    /* GDL90 address types 0-4; a UAT surface vehicle (4) has no dump1090 type of its own */
    static const char *const types[] = {"adsb_icao", "adsb_other", "tisb_icao", "tisb_other", "adsb_other"};
    outbuf o;
    char cs[9];
    if (!cap) return 0;
    o.p = buf; o.cap = cap; o.n = 0; o.ok = 1;
    if (!reported(t, now, stale_s)) { buf[0] = 0; return 0; }
    /* "~" marks an address that is not an ICAO one, as dump1090 does */
    put(&o, "{\"hex\":\"%s%06x\",\"type\":\"%s\"", t->addr_type == 0 || t->addr_type == 2 ? "" : "~",
        (unsigned)t->icao, t->addr_type < 5 ? types[t->addr_type] : "unknown");
    clean_callsign(t, cs);
    if (cs[0]) put(&o, ",\"flight\":\"%s\"", cs);
    if (!t->airborne) put(&o, ",\"alt_baro\":\"ground\"");
    else if (t->has_alt && now - t->alt_t <= stale_s) put(&o, ",\"alt_baro\":%ld", (long)t->alt_ft);
    if (t->has_gs && now - t->gs_t <= stale_s)
        put(&o, ",\"%s\":%.1f", t->spd_type == 1 ? "ias" : t->spd_type == 2 ? "tas" : "gs", t->gs_kt);
    if (t->has_trk && now - t->trk_t <= stale_s) /* GDL90 track type: 1 true track, 2 magnetic heading, 3 true heading */
        put(&o, ",\"%s\":%.1f", t->track_type == 2 ? "mag_heading" : t->track_type == 3 ? "true_heading" : "track",
            t->track_deg);
    if (t->has_vs && now - t->vs_t <= stale_s) put(&o, ",\"baro_rate\":%ld", (long)t->vs_fpm);
    put(&o, ",\"lat\":%.6f,\"lon\":%.6f,\"seen_pos\":%.1f,\"messages\":%lu,\"seen\":%.1f}", t->lat, t->lon,
        now - t->pos_t, (unsigned long)t->msgs, now - t->last_seen);
    return done(&o);
}

/* ------------------------------------------------------------------ flight log */

int sb_flight_points(const sb_bridge *b, double now, double utc, char *buf, size_t cap) {
    char line[96], cs[9], alt[16];
    size_t n = 0;
    int i, w;
    long long sec;
    if (!cap) return 0;
    buf[0] = 0;
    if (!own_for(b, now, 0, 0)) return 0; /* a log records any available position */
    if (!(utc >= SB_FLIGHT_MIN_UTC && utc < SB_FLIGHT_MAX_UTC)) return 0; /* sb_flight_export would drop these lines */
    sec = (long long)floor(utc);
    alt[0] = 0;
    if (b->has_own_alt) snprintf(alt, sizeof alt, "%ld", (long)b->own_alt);
    for (i = -1; i < SB_MAX_TARGETS; i++) {
        if (i < 0) {
            w = snprintf(line, sizeof line, "O,%lld,%.6f,%.6f,%s\n", sec, b->own_lat, b->own_lon, alt);
        } else {
            const sb_target *t = &b->targets[i];
            if (!reported(t, now, b->cfg.stale_s) || dist_nm(b->own_lat, b->own_lon, t->lat, t->lon) > SB_FLIGHT_NM)
                continue;
            clean_callsign(t, cs);
            alt[0] = 0;
            if (t->airborne && t->has_alt && now - t->alt_t <= b->cfg.stale_s) snprintf(alt, sizeof alt, "%ld", (long)t->alt_ft);
            w = snprintf(line, sizeof line, "T,%lld,%s%06X,%s,%.6f,%.6f,%s\n", sec,
                         t->addr_type == 0 || t->addr_type == 2 ? "" : "~", (unsigned)t->icao, cs, t->lat, t->lon, alt);
        }
        if (w < 0 || (size_t)w >= sizeof line || (size_t)w >= cap - n) break; /* whole lines only */
        memcpy(buf + n, line, (size_t)w + 1);
        n += (size_t)w;
    }
    return (int)n;
}

typedef struct {
    int own;            /* an O line, else T */
    long long utc;
    char id[8], cs[9];  /* T only: "A1B2C3", or "~" and six digits for an address that is not ICAO */
    double lat, lon;
    int has_alt;
    long alt_ft;
} flight_pt;

/* Digits, with one leading minus when sign and one decimal point with digits after it when frac. */
static int plain_number(const char *s, int sign, int frac) {
    int digits = 0;
    if (sign && *s == '-') s++;
    while (*s >= '0' && *s <= '9') { s++; digits++; }
    if (frac && *s == '.' && digits) {
        s++;
        digits = 0;
        while (*s >= '0' && *s <= '9') { s++; digits++; }
    }
    return digits && !*s;
}

/* One log line, without its newline. Anything malformed is skipped. */
static int parse_flight(const char *p, size_t n, flight_pt *pt) {
    char tmp[96], *f[7], *s;
    int k = 0, i, want;
    if (n >= sizeof tmp || memchr(p, 0, n)) return 0;
    memcpy(tmp, p, n);
    tmp[n] = 0;
    for (s = tmp, f[k++] = s; *s; s++)
        if (*s == ',') { if (k == 7) return 0; *s = 0; f[k++] = s + 1; }
    want = !strcmp(f[0], "O") ? 5 : !strcmp(f[0], "T") ? 7 : 0;
    if (!want || k != want) return 0;
    memset(pt, 0, sizeof *pt);
    pt->own = want == 5;
    if (!plain_number(f[1], 0, 0) || strlen(f[1]) > 12) return 0;
    pt->utc = strtoll(f[1], NULL, 10);
    if (pt->utc < SB_FLIGHT_MIN_UTC || pt->utc >= SB_FLIGHT_MAX_UTC) return 0;
    if (!pt->own) {
        const char *id = f[2] + (f[2][0] == '~');
        if (strlen(id) != 6 || strlen(f[3]) > 8) return 0;
        for (i = 0; i < 6; i++) if (!((id[i] >= '0' && id[i] <= '9') || (id[i] >= 'A' && id[i] <= 'F'))) return 0;
        for (s = f[3]; *s; s++) if (!((*s >= 'A' && *s <= 'Z') || (*s >= '0' && *s <= '9'))) return 0;
        strcpy(pt->id, f[2]);
        strcpy(pt->cs, f[3]);
    }
    i = pt->own ? 2 : 4;
    if (!plain_number(f[i], 1, 1) || !plain_number(f[i + 1], 1, 1) || strlen(f[i]) > 12 || strlen(f[i + 1]) > 12) return 0;
    pt->lat = strtod(f[i], NULL);
    pt->lon = strtod(f[i + 1], NULL);
    if (fabs(pt->lat) > 90 || fabs(pt->lon) > 180) return 0;
    if (f[i + 2][0]) {
        if (!plain_number(f[i + 2], 1, 0) || strlen(f[i + 2]) > 6) return 0;
        pt->has_alt = 1;
        pt->alt_ft = strtol(f[i + 2], NULL, 10);
    }
    return 1;
}

/* Days since 1970-01-01 to a civil date (H. Hinnant's algorithm), as "YYYY-MM-DDTHH:MM:SSZ". */
static void iso_utc(long long t, char out[48]) {
    long long z = t / 86400 + 719468, era = z / 146097, y;
    unsigned doe = (unsigned)(z - era * 146097), yoe, doy, mp, d, m, sec = (unsigned)(t % 86400);
    yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    mp = (5 * doy + 2) / 153;
    d = doy - (153 * mp + 2) / 5 + 1;
    m = mp < 10 ? mp + 3 : mp - 9;
    y = (long long)yoe + era * 400 + (m <= 2);
    snprintf(out, 48, "%04lld-%02u-%02uT%02u:%02u:%02uZ", y, m, d, sec / 3600, sec / 60 % 60, sec % 60);
}

typedef struct {
    char id[8], cs[9];
    size_t first, last; /* byte offsets of its first and last line, so each track reads only its own span */
    int all_alt;
} flight_track;

typedef struct { sb_emit_fn emit; void *ctx; } flight_out;

static void emitf(const flight_out *o, const char *fmt, ...) {
    char s[320];
    va_list ap;
    int w;
    va_start(ap, fmt);
    w = vsnprintf(s, sizeof s, fmt, ap);
    va_end(ap);
    if (w > 0 && o->emit) o->emit(o->ctx, (const uint8_t *)s, (size_t)((size_t)w < sizeof s ? (size_t)w : sizeof s - 1));
}

/* The line starting at offset at: its length, without the newline, in *n. Returns where the next one starts. */
static size_t next_line(const char *log, size_t len, size_t at, size_t *n) {
    const char *nl = memchr(log + at, '\n', len - at);
    *n = nl ? (size_t)(nl - (log + at)) : len - at;
    return at + *n + (nl ? 1 : 0);
}

static int same_track(const flight_pt *pt, const flight_track *tr) {
    return tr->id[0] ? !pt->own && !strcmp(pt->id, tr->id) : pt->own;
}

/* A cheap test that the line is this track's, before parse_flight: "O," for ownship, "T,utc,<id>," for traffic.
   Without it, every track would fully parse every line of its span, which is slow on a long log. */
static int line_is(const char *p, size_t n, const flight_track *tr) {
    const char *c;
    size_t k = strlen(tr->id);
    if (n < 2 || p[0] != (k ? 'T' : 'O') || p[1] != ',') return 0;
    if (!k) return 1;
    c = memchr(p + 2, ',', n - 2);
    return c && (size_t)(p + n - c) > k + 1 && !memcmp(c + 1, tr->id, k) && c[1 + k] == ',';
}

static void write_track(const flight_out *o, const char *log, size_t len, const flight_track *tr, int kml) {
    size_t at = tr->first, n;
    long long prev = 0;
    int seg = 0;
    char when[48];
    const char *sp = tr->cs[0] ? " " : "", *id = tr->id[0] ? tr->id : "Ownship"; /* "UAL123 A1B2C3" */
    flight_pt pt, last = {0};
    if (kml)
        emitf(o, "<Placemark><name>%s%s%s</name><styleUrl>#%s</styleUrl><MultiGeometry>\n", tr->cs, sp, id,
              tr->id[0] ? "traffic" : "own");
    else
        emitf(o, "<trk><name>%s%s%s</name>%s\n", tr->cs, sp, id, tr->id[0] ? "<type>traffic</type>" : "");
    while (at <= tr->last && at < len) {
        size_t start = at;
        at = next_line(log, len, at, &n);
        if (!line_is(log + start, n, tr) || !parse_flight(log + start, n, &pt) || !same_track(&pt, tr)) continue;
        if (seg && (pt.utc < prev || pt.utc - prev > SB_FLIGHT_GAP_S)) {
            /* a KML LineString needs two coordinates: a lone point is drawn as a zero-length line */
            if (kml && seg == 1) emitf(o, "%.6f,%.6f,%.1f\n", last.lon, last.lat, last.has_alt ? last.alt_ft * 0.3048 : 0.0);
            emitf(o, kml ? "</coordinates></LineString>\n" : "</trkseg>\n");
            seg = 0;
        }
        if (!seg)
            emitf(o, kml ? "<LineString><altitudeMode>%s</altitudeMode><coordinates>\n" : "<trkseg>\n",
                  tr->all_alt ? "absolute" : "clampToGround");
        if (kml) {
            emitf(o, "%.6f,%.6f,%.1f\n", pt.lon, pt.lat, pt.has_alt ? pt.alt_ft * 0.3048 : 0.0);
        } else {
            iso_utc(pt.utc, when);
            if (pt.lon >= 180) pt.lon -= 360; /* GPX 1.1 longitude is -180 <= lon < 180 */
            if (pt.has_alt) emitf(o, "<trkpt lat=\"%.6f\" lon=\"%.6f\"><ele>%.1f</ele><time>%s</time></trkpt>\n",
                                  pt.lat, pt.lon, pt.alt_ft * 0.3048, when);
            else emitf(o, "<trkpt lat=\"%.6f\" lon=\"%.6f\"><time>%s</time></trkpt>\n", pt.lat, pt.lon, when);
        }
        seg++;
        prev = pt.utc;
        last = pt;
    }
    if (seg) {
        if (kml && seg == 1) emitf(o, "%.6f,%.6f,%.1f\n", last.lon, last.lat, last.has_alt ? last.alt_ft * 0.3048 : 0.0);
        emitf(o, kml ? "</coordinates></LineString>\n" : "</trkseg>\n");
    }
    emitf(o, kml ? "</MultiGeometry></Placemark>\n" : "</trk>\n");
}

int sb_flight_export(const char *log, size_t len, int kml, long long *first_utc, sb_emit_fn emit, void *ctx) {
    flight_track tracks[1 + SB_FLIGHT_MAX_AIRCRAFT];
    flight_out o;
    flight_pt pt;
    size_t at = 0, n, start;
    int count = 0, i;
    long long first = 0;
    char when[48];
    o.emit = emit;
    o.ctx = ctx;
    if (first_utc) *first_utc = 0;
    while (len && log[len - 1] != '\n') len--; /* whole lines only: a crash can cut the last one short */
    /* one pass to find the tracks: [0] is ownship, then each aircraft in the order first logged */
    while (at < len) {
        start = at;
        at = next_line(log, len, at, &n);
        if (!parse_flight(log + start, n, &pt)) continue;
        for (i = 0; i < count && !same_track(&pt, &tracks[i]); i++) {}
        if (i == count) {
            if (!count && !pt.own) continue; /* traffic is logged only with an ownship fix, after its line */
            /* shortcut: aircraft past the limit are left out; raise SB_FLIGHT_MAX_AIRCRAFT if logs need more */
            if (count == 1 + SB_FLIGHT_MAX_AIRCRAFT) continue;
            memset(&tracks[i], 0, sizeof tracks[i]);
            if (pt.own) first = pt.utc;
            else strcpy(tracks[i].id, pt.id);
            tracks[i].first = start;
            tracks[i].all_alt = 1;
            count++;
        }
        tracks[i].last = start;
        if (!tracks[i].cs[0] && pt.cs[0]) strcpy(tracks[i].cs, pt.cs);
        if (!pt.has_alt) tracks[i].all_alt = 0;
    }
    if (!count) return 0;
    if (first_utc) *first_utc = first;
    iso_utc(first, when);
    if (kml) {
        emitf(&o, "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<kml xmlns=\"http://www.opengis.net/kml/2.2\"><Document>\n"
                  "<name>Flight %s</name>\n<description>Altitudes are pressure altitude.</description>\n", when);
        emitf(&o, "<Style id=\"own\"><LineStyle><color>ffff7f00</color><width>3</width></LineStyle></Style>\n"
                  "<Style id=\"traffic\"><LineStyle><color>ff00b0ff</color><width>1.5</width></LineStyle></Style>\n");
    } else {
        emitf(&o, "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<gpx version=\"1.1\" creator=\"Sentry Bridge\" "
                  "xmlns=\"http://www.topografix.com/GPX/1/1\">\n");
        emitf(&o, "<metadata><name>Flight %s</name><desc>Elevations are pressure altitude.</desc><time>%s</time>"
                  "</metadata>\n", when, when);
    }
    for (i = 0; i < count; i++) write_track(&o, log, len, &tracks[i], kml);
    emitf(&o, kml ? "</Document></kml>\n" : "</gpx>\n");
    return count;
}

/* ------------------------------------------------------------------ tiny JSON helpers */

static const char *skip_ws(const char *p, const char *e) {
    while (p < e && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    return p;
}

#define ANNOUNCE_MAX_DEPTH 32 /* objects and arrays: an announcement nests two (bridge.py ANNOUNCE_MAX_DEPTH) */

/* The next character of a JSON string, at *s inside its quotes, with escapes decoded ("\u0034" is '4'); *s moves
   past it. Returns -1 at the closing quote (moving past it), -2 when the string is cut off or malformed. */
static long json_char(const char **s, const char *e) {
    const char *p = *s;
    long c;
    if (p >= e) return -2;
    c = (unsigned char)*p++;
    if (c == '"') { *s = p; return -1; }
    if (c < 0x20) return -2;
    if (c == '\\') {
        if (p >= e) return -2;
        c = (unsigned char)*p++;
        if (c == 'u') {
            int k;
            for (c = 0, k = 0; k < 4; k++, p++) {
                if (p >= e || !*p || !strchr("0123456789abcdefABCDEF", *p)) return -2;
                c = c * 16 + (*p <= '9' ? *p - '0' : (*p | 0x20) - 'a' + 10);
            }
        } else if (c == 'b') c = 8;
        else if (c == 'f') c = 12;
        else if (c == 'n') c = 10;
        else if (c == 'r') c = 13;
        else if (c == 't') c = 9;
        else if (c != '"' && c != '\\' && c != '/') return -2;
    }
    *s = p;
    return c;
}

/* A JSON string at p (its opening quote): returns the byte after its closing quote, or NULL if it is cut off or
   malformed. When name is given, *match says whether the string, escapes decoded ("GDL\u0039\u0030" is "GDL90",
   as a JSON parser reads it), equals that ASCII name. */
static const char *json_string(const char *p, const char *e, const char *name, int *match) {
    size_t n = 0;
    int same = 1;
    long c;
    p++;
    while ((c = json_char(&p, e)) >= 0)
        if (name && same) same = name[n] && (unsigned char)name[n] == c, n++;
    if (c != -1) return NULL;
    if (match) *match = name && same && !name[n];
    return p;
}

/* The JSON value at p: returns the byte after it, or NULL. Strings honour escapes; objects and arrays nest (with
   the strings inside them); any other token runs to the next comma, bracket or white space. */
static const char *json_value(const char *p, const char *e) {
    int depth = 0;
    if (p >= e) return NULL;
    if (*p != '{' && *p != '[') {
        const char *q = p;
        if (*p == '"') return json_string(p, e, NULL, NULL);
        while (q < e && !strchr(",}] \t\r\n", *q) && *q) q++;
        return q > p ? q : NULL;
    }
    while (p < e) {
        if (*p == '"') {
            if (!(p = json_string(p, e, NULL, NULL))) return NULL;
            continue;
        }
        if (*p == '{' || *p == '[') depth++;
        else if ((*p == '}' || *p == ']') && --depth == 0) return p + 1;
        p++;
    }
    return NULL;
}

/* The value of member name of the JSON object at obj ('{'), among its own members only (not those of objects
   nested in it). Returns 1 with *val set when it occurs once, 0 when it does not occur, -1 when it occurs more
   than once (ambiguous) or the object is not well formed. *end, if given, is set after the closing brace. */
static int json_member(const char *obj, const char *e, const char *name, const char **val, const char **end) {
    const char *p = skip_ws(obj + 1, e), *v;
    int found = 0, match;
    *val = NULL;
    if (p < e && *p == '}') { if (end) *end = p + 1; return 0; }
    for (;;) {
        if (p >= e || *p != '"' || !(p = json_string(p, e, name, &match))) return -1;
        if ((p = skip_ws(p, e)) >= e || *p != ':') return -1;
        v = skip_ws(p + 1, e);
        if (match) {
            if (found++) return -1;
            *val = v;
        }
        if (!(p = json_value(v, e)) || (p = skip_ws(p, e)) >= e) return -1;
        if (*p == '}') break;
        if (*p != ',') return -1;
        p = skip_ws(p + 1, e);
    }
    if (end) *end = p + 1;
    return found;
}

/* True when no object or array in the JSON text nests deeper than max (strings skipped). An announcement is flat;
   a deep one is rejected, as bridge.py rejects it (Python's parser runs out of recursion on very deep text). */
static int json_depth_ok(const char *p, const char *e, int max) {
    int depth = 0;
    while (p < e) {
        if (*p == '"') {
            if (!(p = json_string(p, e, NULL, NULL))) return 0;
            continue;
        }
        if ((*p == '{' || *p == '[') && ++depth > max) return 0;
        if (*p == '}' || *p == ']') depth--;
        p++;
    }
    return 1;
}

int sb_parse_announce(const char *data, size_t len, char *app, size_t app_cap) {
    const char *e = data + len, *p, *v, *gdl, *a, *end;
    long port = 0;
    int digits = 0;
    if (app && app_cap) app[0] = 0;
    p = skip_ws(data, e);
    if (p >= e || *p != '{' || !json_depth_ok(p, e, ANNOUNCE_MAX_DEPTH)) return -1;
    /* The top-level "GDL90" object's own "port" (not a key of the same name nested elsewhere); a repeated
       "GDL90", "port" or "App" is ambiguous and rejected, as bridge.py does; nothing may follow the object */
    if (json_member(p, e, "GDL90", &gdl, &end) != 1 || *gdl != '{' || skip_ws(end, e) != e) return -1;
    if (json_member(p, e, "App", &a, NULL) < 0 || json_member(gdl, e, "port", &v, NULL) != 1) return -1;
    /* every digit counts: a port has at most 5 ("port":0004000 is not 400; JSON has no leading zeros) */
    if (*v == '"') { /* a string of digits, escapes decoded ("\u0034000" is "4000", as bridge.py reads it) */
        long c;
        int lead = 0;
        v++;
        while ((c = json_char(&v, e)) >= 0) {
            if (c < '0' || c > '9' || ++digits > 5) return -1;
            if (digits == 1) lead = c == '0';
            port = port * 10 + (c - '0');
        }
        if (c != -1 || (digits > 1 && lead)) return -1;
    } else {
        while (v < e && *v >= '0' && *v <= '9') { if (++digits > 5) return -1; port = port * 10 + (*v - '0'); v++; }
        if (digits > 1 && v[-digits] == '0') return -1;
        /* the whole number: "port":4e3, 4000.5 or 40 00 is not port 4 or 40 (bridge.py rejects them too) */
        if ((v = skip_ws(v, e)) >= e || (*v != ',' && *v != '}')) return -1;
    }
    if (!digits) return -1;
    if (port <= 0 || port >= 65536) return -1;
    if (app && app_cap) {
        if (a && *a == '"') {
            size_t n = 0;
            a++;
            /* Display label only: the JSON string's printable ASCII without backslashes, as bridge.py keeps it,
               so logs and JNI strings stay valid text. Escapes are decoded: \" and \/ are characters, \uXXXX
               is one (kept only when printable ASCII), the rest are control characters or a backslash. */
            for (; a < e && *a != '"' && n + 1 < app_cap; a++) {
                int c = (unsigned char)*a;
                if (c == '\\') {
                    if (++a >= e) break;
                    c = (unsigned char)*a;
                    if (c == 'u') {
                        int k, v = 0;
                        for (k = 0; k < 4 && a + 1 < e && a[1] && strchr("0123456789abcdefABCDEF", a[1]); k++) {
                            int h = *++a;
                            v = v * 16 + (h <= '9' ? h - '0' : (h | 0x20) - 'a' + 10);
                        }
                        c = k == 4 ? v : 0;
                    } else if (c != '"' && c != '/')
                        c = 0;
                }
                if (c >= 0x20 && c <= 0x7E && c != '\\') app[n++] = (char)c;
            }
            app[n] = 0;
        } else
            snprintf(app, app_cap, "?");
    }
    return (int)port;
}

int sb_power_savings_on(const char *json, size_t len) {
    const char *e = json + len, *p = skip_ws(json, e), *pw, *v, *end;
    /* The top-level "Power" object's own "powerSavings" (not a key of the same name nested elsewhere), as
       bridge.py reads it; a repeated key is ambiguous and gives -1; nothing may follow the object */
    if (p >= e || *p != '{' || !json_depth_ok(p, e, ANNOUNCE_MAX_DEPTH)) return -1;
    if (json_member(p, e, "Power", &pw, &end) != 1 || *pw != '{' || skip_ws(end, e) != e) return -1;
    if (json_member(pw, e, "powerSavings", &v, NULL) != 1) return -1;
    end = json_value(v, e); /* the whole token: "trueX" is no literal */
    if (end - v == 4 && memcmp(v, "true", 4) == 0) return 1;
    if (end - v == 5 && memcmp(v, "false", 5) == 0) return 0;
    return -1;
}

int sb_parse_ipv4(const char *s, uint32_t *out) {
    uint32_t v = 0;
    int part, i;
    for (i = 0; i < 4; i++) {
        int digits = 0;
        part = 0;
        while (*s >= '0' && *s <= '9' && digits < 3) { part = part * 10 + (*s - '0'); s++; digits++; }
        if (!digits || part > 255) return 0;
        v = (v << 8) | (uint32_t)part;
        if (i < 3) {
            if (*s != '.') return 0;
            s++;
        }
    }
    if (*s) return 0;
    *out = v;
    return 1;
}

int sb_parse_ref(const char *s, double *lat, double *lon) {
    int used = -1;
    double la, lo;
    /* the same characters bridge.py accepts: no spaces, hex, nan or inf. Range-checked: NaN or a huge
       value would reach float-to-integer conversions in CPR decoding. */
    if (strspn(s, "0123456789.+-eE,") != strlen(s) || sscanf(s, "%lf,%lf%n", &la, &lo, &used) != 2 ||
        used < 0 || s[used] || !(la >= -90 && la <= 90) || !(lo >= -180 && lo <= 180))
        return 0;
    *lat = la;
    *lon = lo;
    return 1;
}

/* ------------------------------------------------------------------ traffic callouts */

int sb_callouts(sb_bridge *b, double now, char *buf, size_t cap) {
    char line[96], height[32];
    size_t n = 0;
    int i, w, own;
    if (!cap) return 0;
    buf[0] = 0;
    own = own_for(b, now, OWN_CALLOUT_NIC, OWN_CALLOUT_NACP) && b->has_own_alt && b->has_own_trk;
    for (i = 0; i < SB_MAX_TARGETS; i++) {
        sb_target *t = &b->targets[i];
        double d;
        long dalt, clock, h;
        if (!reported(t, now, b->cfg.stale_s)) { t->called = 0; continue; } /* even without ownship */
        if (!own || !t->airborne || !t->has_alt || now - t->alt_t > b->cfg.stale_s) continue;
        d = dist_nm(b->own_lat, b->own_lon, t->lat, t->lon);
        dalt = (long)t->alt_ft - b->own_alt;
        if (d > SB_CALLOUT_CLEAR_NM || labs(dalt) > SB_CALLOUT_CLEAR_FT) { t->called = 0; continue; }
        if (t->called || d > SB_CALLOUT_NM || labs(dalt) > SB_CALLOUT_FT ||
            (b->cfg.ownship_icao < 0 && d <= 0.2 && labs(dalt) <= 300)) continue; /* without an Ownship ICAO: our own transponder */
        clock = pyround(pymod_d(bearing_deg(b->own_lat, b->own_lon, t->lat, t->lon) - b->own_trk, 360.0) / 30) % 12;
        h = pyround(dalt / 100.0) * 100;
        if (h) snprintf(height, sizeof height, "%ld feet %s", labs(h), h > 0 ? "above" : "below");
        else snprintf(height, sizeof height, "same altitude");
        w = snprintf(line, sizeof line, "Traffic, %ld o'clock, %.1f miles, %s\n", clock ? clock : 12, d, height);
        if (w < 0 || (size_t)w >= sizeof line || (size_t)w >= cap - n) break; /* whole lines only */
        memcpy(buf + n, line, (size_t)w + 1);
        n += (size_t)w;
        t->called = 1;
    }
    return (int)n;
}
