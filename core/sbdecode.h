/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/*
 * sbdecode: stateless 1090ES (DF17/18) and UAT ADS-B message decoding, usable without the Sentry
 * bridge: one message in, its fields out. Field layouts and numeric behaviour: docs/Decoder-Spec.md.
 *
 * A 1090ES position needs a CPR pair or a nearby reference (sbd_cpr_global, sbd_cpr_surface, sbd_cpr_local). To track
 * targets over time, with the bridge's plausibility checks, feed messages to sb_feed_modes() and
 * sb_feed_uat() in sbcore.h instead. The code is compiled as part of core/sbcore.c, so linking the
 * core provides these functions.
 */
#ifndef SBDECODE_H
#define SBDECODE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int has_spd;  double spd;   /* knots */
    int has_trk;  double trk;   /* degrees */
    int has_vs;   int32_t vs;   /* feet per minute */
    int gs_type;                /* 1 = ground speed / true track, 0 = airspeed / heading */
    int tas;                    /* airspeed only: 1 true airspeed, 0 indicated */
} sbd_velocity;

typedef struct {
    int payload_type, qualifier, fec_errors;  /* fec_errors: bytes corrected, 0 for an already corrected payload */
    uint32_t address;
    int has_pos;  double lat, lon;
    int has_alt, alt_geo, has_alt2;  int32_t alt_ft, alt2_ft;
    int nic, airground;
    int has_gs, has_trk, has_vs, track_type;
    double gs_kt, track_deg;  int32_t vs_fpm;
    int has_ms, emitter, emergency, nacp, callsign_is_flight_id;
    char callsign[9];
} sbd_uat;

typedef struct {
    int df, tc;          /* downlink format (17 or 18) and ADS-B type code */
    uint32_t icao;
    int addr_type;       /* GDL90 address type: 0 ADS-B ICAO, 1 ADS-B other, 2 TIS-B ICAO, 3 TIS-B other */
    int has_callsign;  char callsign[9];  int emitter;  /* emitter: GDL90 emitter category */
    int has_alt;  int32_t alt_ft;                        /* pressure altitude */
    int has_cpr, surface, cpr_odd;                       /* a position message: decode with sbd_cpr_* */
    int has_vel;  sbd_velocity vel;
    int has_opstatus, adsb_version, nic_sup_a, nacp;     /* operational status; nic_sup_a and nacp from version 1 */
} sbd_modes;

/* One 112-bit message (14 bytes, parity included). 1 when it is a DF17 or DF18 ADS-B message whose
   parity checks, 0 otherwise (short messages, other formats, DF18 with no ADS-B payload). */
int sbd_decode_modes(const uint8_t msg[14], sbd_modes *out);

/* One UAT ADS-B message: a raw FEC block (48 bytes long, 30 bytes basic), which is Reed-Solomon
   corrected first, or an already corrected payload (34 or 18 bytes, as dump978 prints). 1 ok, 0 not.
   The first call builds the shared Reed-Solomon tables: make one call before decoding on several threads. */
int sbd_decode_uat(const uint8_t *data, size_t len, sbd_uat *out);

/* CRC-24 remainder of a 14-byte message; 0 for a DF17/18 message with valid parity. */
uint32_t sbd_crc24(const uint8_t *msg);

/* Airborne position from an even and an odd airborne position message (both TC 9-18, or both 20-22; a
   surface pair needs sbd_cpr_surface). Receive times in seconds; the newer one is placed. 1 ok, 0 when the
   pair straddles a latitude zone boundary. */
int sbd_cpr_global(const uint8_t *even, const uint8_t *odd, double t_even, double t_odd,
                   double *lat, double *lon);

/* Surface position from an even and an odd surface position message (both TC 5-8). The pair fixes the
   position within a 90-degree zone; the reference, anywhere within 45 degrees of latitude and of longitude
   of the target, picks the hemisphere and the longitude quadrant. The newer message is placed. 1 ok, 0 when
   the pair straddles a latitude zone boundary or the reference is not finite (NaN or infinite). */
int sbd_cpr_surface(const uint8_t *even, const uint8_t *odd, double t_even, double t_odd,
                    double lat_ref, double lon_ref, double *lat, double *lon);

/* Position from one message near a reference: span 360 for airborne, 90 for surface. Only right
   within 180 NM (airborne) or 45 NM (surface) of the reference; the bridge trusts it to 170 NM. */
void sbd_cpr_local(const uint8_t *msg, double span, double lat_ref, double lon_ref,
                   double *lat, double *lon);

#ifdef __cplusplus
}
#endif
#endif
