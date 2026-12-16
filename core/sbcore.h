/* SPDX-License-Identifier: GPL-3.0-only
 * Copyright (c) 2026 Christopher DeFoe.
 * See NOTICE.txt.
 */
/*
 * sbcore: portable core of the Sentry bridge.
 *
 * Turns the datagrams a uAvionix Sentry sends in Compatibility Mode (publicGDL90) into
 * standard GDL90: 0x21 (raw 1090ES Mode S) and 0x24 (raw, uncorrected UAT) become 0x14
 * Traffic Reports. Also tracks whether the Sentry is in public or encrypted mode.
 *
 * Pure C99. No sockets, no threads, no heap allocation: the platform layer (Linux, Windows,
 * Android, ESP32) owns networking and calls sb_feed() for every datagram and sb_tick()
 * about once a second. Behaviour mirrors bridge.py, which is the reference implementation;
 * tests/test_core_parity.py checks the two produce identical output on simulated traffic.
 */
#ifndef SBCORE_H
#define SBCORE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SB_VERSION "0.5.0"
#ifndef SB_MAX_TARGETS
#define SB_MAX_TARGETS 1024 /* target table; microcontroller builds define 256 (firmware/esp32c3, firmware/pico) */
#endif
#define SB_RANGE_SECTORS 36 /* range plot: 10-degree bearing sectors, clockwise from true north */
#define SB_MAX_FRAME 128 /* largest frame sb_tick() emits (a stuffed 0x14 is <= 64). Frames relayed by
                            sb_feed() are the Sentry's own and can be much larger: a FIS-B uplink is ~440 */

typedef void (*sb_emit_fn)(void *ctx, const uint8_t *frame, size_t len);
typedef void (*sb_log_fn)(void *ctx, const char *msg);

typedef struct {
    uint32_t sentry_ip;   /* IPv4 in host byte order, e.g. 0xC0A80401 for 192.168.4.1; 0 = accept any */
    int32_t ownship_icao; /* this aircraft's ICAO address, filtered from traffic; -1 = none */
    int has_ref;          /* fallback CPR reference when the Sentry has no GPS fix */
    double ref_lat, ref_lon;
    double stale_s;       /* stop sending a target this many seconds after its last position */
    int relay;            /* also return the Sentry's standard frames from sb_feed() */
    sb_log_fn log;        /* may be NULL */
    void *log_ctx;
} sb_config;

typedef struct {
    uint32_t datagrams;
    uint32_t frames[256]; /* count per GDL90 message ID */
    uint32_t crc_bad;
    uint32_t modes_msgs, modes_other;
    uint32_t pos_decoded, pos_rejected;
    uint32_t sent;
    uint32_t uat_msgs, uat_fixed, uat_bad, uat_skipped;
    uint32_t modes_bad_parity; /* DF17/18 whose CRC-24 parity does not check: dropped */
} sb_stats;

typedef enum { SB_MODE_UNKNOWN = 0, SB_MODE_PUBLIC = 1, SB_MODE_ENCRYPTED = 2 } sb_mode;

/* One tracked target. Meaning of the fields, as the core and the platform layers use them: used, uat, airborne,
   has_pos and the other has_* flags, lost, ghost_reported and called are truth values (zero or not; which nonzero
   value is stored carries no meaning). nic, nacp, airborne and the altitude and motion fields describe a target
   once it has a position; before that they hold placeholders that no output uses. ref_nm and ref_gen are the
   core's eviction cache, and sure its admission tier: working state, not output. */
typedef struct {
    uint8_t used, addr_type, emitter, nic, nacp, emergency, track_type, uat, airborne;
    uint8_t spd_type; /* what gs_kt holds: 0 ground speed, 1 indicated airspeed, 2 true airspeed */
    uint8_t has_pos, has_alt, has_gs, has_trk, has_vs, has_even, has_odd;
    /* has_pos/lat/lon/pos_t keep the last accepted position for plausibility checks. lost: a newer 1090ES
       position failed the decode against this one, so nothing is reported until a fresh position passes those
       checks. A rejected UAT position (absolute, not CPR) is dropped; the target keeps its last position. */
    uint8_t lost;
    uint32_t icao;
    char callsign[9];
    double lat, lon, pos_t, last_seen, alt_t;
    double first_seen; /* when this table entry was created */
    double ref_nm;     /* distance from the reference, cached for eviction scans; valid while ref_gen */
    uint32_t ref_gen;  /* equals the bridge's ref_gen (0: never) and the position is unchanged */
    uint32_t pos_hb;   /* the bridge's heartbeat count when the position was accepted */
    /* alt_ft is pressure altitude only; geometric height never goes in a 0x14, so it is not kept. */
    int32_t alt_ft, vs_fpm;
    double gs_kt, track_deg;
    double gs_t, trk_t, vs_t; /* speed, track and vertical rate freshness, each on its own */
    int8_t adsb_version;      /* from operational status; -1 until one arrives */
    uint8_t nic_sup_a;        /* NIC supplement-A, from operational status */
    uint8_t even[14], odd[14];
    double even_t, odd_t;
    uint32_t msgs;
    uint16_t ghost_hits;
    uint8_t ghost_reported;
    uint8_t called; /* sb_callouts announced it and it has not left the callout zone since */
    uint8_t nic_sup_c; /* NIC supplement-C (surface, version 2), from operational status */
    uint8_t nic_sup_b; /* ADS-R NIC supplement-B (version 2), from its airborne operational status */
    uint8_t sure;      /* rule 4 (SPECIFICATION-DECISIONS section 7): the reference (1 ownship, 2 --ref) the latest
                          position message placed this target airborne under 60 NM of; 0 otherwise */
} sb_target;

typedef struct {
    sb_config cfg;
    sb_stats stats;
    /* ownship from the Sentry's 0x0A */
    int has_own; /* a position is available (GDL90 ICD 3.4: an invalid fix has latitude, longitude and NIC 0) */
    double own_lat, own_lon, own_t;
    int own_nic, own_nacp; /* integrity and accuracy of that position: 0 unknown (12-15, unused, also 0) */
    int has_own_alt;
    int32_t own_alt;
    int has_own_trk; /* track or heading valid in the last 0x0A */
    double own_trk;
    int gps_valid;
    uint32_t heartbeats; /* heartbeats received: the sender's clock for the position-jump gate */
    /* stream mode tracking: the core's working state (fresh and has_last_rx are truth values); platforms read the
       mode and stream starts through sb_get_mode and sb_stream_starts */
    sb_mode mode;
    int has_last_rx;
    double last_rx;
    int fresh;
    uint32_t stream_starts;
    int encrypted_after_gap;
    int enable_tries;
    double enable_last;
    double ref_at_lat, ref_at_lon; /* reference of the cached eviction distances... */
    uint32_t ref_gen;              /* ...bumped whenever it changes */
    double refuse_until;           /* a crowded table turns newcomers away until then (new_target) */
    double range_nm[2][SB_RANGE_SECTORS]; /* sb_range_nm */
    /* Last, so a read one past the table leaves the structure: AddressSanitizer reports it when the bridge is
       allocated on its own (the tests, the fuzz targets), which it cannot inside the structure. */
    sb_target targets[SB_MAX_TARGETS];
} sb_bridge;

/* Lifecycle */
void sb_config_defaults(sb_config *cfg); /* 192.168.4.1, no ownship filter, stale 15 s, no relay */
void sb_init(sb_bridge *b, const sb_config *cfg);
size_t sb_bridge_size(void);             /* sizeof(sb_bridge), for FFI callers */

/* All now arguments use seconds from the same monotonic clock, including feed, tick and
   wants_enable. Wall-clock corrections must never affect ages, CPR pairs or retries. Below 2^53 s the clock
   resolves the one-second tie rule of a CPR pair; at or beyond it (no real clock) both halves of a pair received
   in one datagram may tie, and the older half is placed, as in bridge.py.
   Feed one UDP datagram from src_ip (host byte order). Relayed standard frames, if cfg.relay,
   go to emit; emit may be NULL (sb_tick too), which discards them. Returns the number of relayed frames. */
int sb_feed(sb_bridge *b, const uint8_t *data, size_t len, uint32_t src_ip, double now,
            sb_emit_fn emit, void *ctx);

/* Call about once a second. Emits one framed 0x14 Traffic Report per live target.
   Returns the number emitted. */
int sb_tick(sb_bridge *b, double now, sb_emit_fn emit, void *ctx);

/* True when the Sentry came up encrypted after a stream gap (power cycle or bridge start) and a
   re-enable attempt is due: at most 3 per episode, 20 s apart. Never after a mid-stream switch. */
int sb_wants_enable(sb_bridge *b, double now);

/* Feed one message from any receiver instead of Sentry datagrams (dump1090, dump978, an SDR): a 14-byte
   1090ES message with parity, or a UAT ADS-B message as a raw FEC block (48 or 30 bytes) or a corrected
   payload (34 or 18 bytes). Tracked targets come out of sb_tick() as from a Sentry, and the table is
   b->targets. Stateless decoding of single messages: sbdecode.h. */
void sb_feed_modes(sb_bridge *b, const uint8_t msg[14], double now);
void sb_feed_uat(sb_bridge *b, const uint8_t *data, size_t len, double now);

/* Feeds for other traffic tools (Virtual Radar Server, tar1090), over one entry of the target table. Both
   write nothing and return 0 unless the target is being reported, as sb_tick() decides (positioned, not lost,
   position no older than stale_s), and include only fields no older than stale_s. Bounded: they return the
   length written (NUL-terminated), or 0 with an empty buf when cap is too small. */
const sb_target *sb_target_at(const sb_bridge *b, int i); /* &b->targets[i], NULL out of range */
/* SBS-1 BaseStation lines, CRLF-terminated, as served on TCP port 30003: MSG,1 (identification) when there is
   a callsign, MSG,3 (airborne position) or MSG,2 (surface position), and MSG,4 (airborne velocity) when a speed,
   track or vertical rate is fresh. when: the date and time fields, "yyyy/mm/dd,HH:MM:SS.mmm" in local time. */
int sb_sbs_lines(const sb_target *t, double now, double stale_s, const char *when, char *buf, size_t cap);
/* One aircraft object of a dump1090-style aircraft.json: {"hex":"a1b2c3","type":"adsb_icao",...}. */
int sb_target_json(const sb_target *t, double now, double stale_s, char *buf, size_t cap);

/* Range plot: the farthest accepted position heard directly (not TIS-B or ADS-R, which a ground station
   rebroadcasts) in one 10-degree bearing sector from the receiver, measured from the reference position at
   the time (the Sentry's GPS fix with NIC 1 to 11, else cfg.ref). band 0 is 1090ES, 1 UAT. 0 when nothing was heard there or
   either index is out of range. Kept since sb_init or the last sb_range_reset. */
double sb_range_nm(const sb_bridge *b, int band, int sector);
void sb_range_reset(sb_bridge *b);

/* Flight log. While flying, the platform calls sb_flight_points() about once a second and appends what it
   writes to a log file; after the flight, sb_flight_export() turns that file into GPX or KML. */
#define SB_FLIGHT_NM 10.0             /* traffic logged: reported targets this close to ownship */
#define SB_FLIGHT_GAP_S 60            /* a longer gap between two points of one aircraft starts a new segment */
#define SB_FLIGHT_MAX_AIRCRAFT 256    /* traffic tracks per export, in the order first logged */
#define SB_FLIGHT_MIN_UTC 946684800LL /* log times are UTC seconds, 2000-01-01... */
#define SB_FLIGHT_MAX_UTC 32503680000LL /* ...to the end of 2999 (Windows gmtime stops in 3000) */
/* Log lines, LF-terminated: "O,utc,lat,lon,alt" for ownship (the Sentry's GPS fix, no older than 10 s, any NIC), then
   "T,utc,id,callsign,lat,lon,alt" for each target sb_tick() reports within SB_FLIGHT_NM. utc: whole seconds
   from the utc argument; id: six hex digits, after "~" for an address that is not ICAO; alt: pressure altitude
   in feet, blank when unknown (a traffic line also when the target is on the ground; the ownship line keeps the
   ownship's altitude on the ground). Writes nothing without a fix or when utc is outside
   SB_FLIGHT_MIN_UTC to SB_FLIGHT_MAX_UTC (a clock that was never set). Whole lines only, as many as
   fit in cap (64 KiB holds a full table); returns the length written (NUL-terminated). */
int sb_flight_points(const sb_bridge *b, double now, double utc, char *buf, size_t cap);
/* A GPX 1.1 (kml 0) or KML 2.2 (kml 1) document from a log: one track for ownship, then one per aircraft, split
   at gaps. Malformed lines and an unterminated last line are skipped. Writes through emit (bytes, not frames)
   and returns the number of tracks, or 0, writing nothing, when the log has no ownship point. first_utc (may be
   NULL) gets the first ownship time. */
int sb_flight_export(const char *log, size_t len, int kml, long long *first_utc, sb_emit_fn emit, void *ctx);

/* Traffic callouts. The platform calls sb_callouts() about once a second and speaks each line it writes:
   "Traffic, 2 o'clock, 1.5 miles, 500 feet above". A target is called once when it is reported, airborne with a
   fresh altitude, within SB_CALLOUT_NM and SB_CALLOUT_FT of ownship, and again only after it has gone past
   SB_CALLOUT_CLEAR_NM or SB_CALLOUT_CLEAR_FT or stopped being reported. Needs ownship's fix (no older than
   10 s, NIC and NACp 5 or better), altitude and true track or heading; without an Ownship ICAO, a target within 0.2 NM and 300 ft is taken
   for ownship's own transponder and skipped. Whole lines only; a target that does not fit is called next time. Returns the length written. */
#define SB_CALLOUT_NM 2.0
#define SB_CALLOUT_FT 1000
#define SB_CALLOUT_CLEAR_NM 3.0
#define SB_CALLOUT_CLEAR_FT 1500
int sb_callouts(sb_bridge *b, double now, char *buf, size_t cap);

sb_mode sb_get_mode(const sb_bridge *b);
uint32_t sb_stream_starts(const sb_bridge *b); /* bumps on the first datagram and after each gap */
const sb_stats *sb_get_stats(const sb_bridge *b);
/* One-line status, like bridge.py, cut to cap - 1 characters and NUL-terminated. Returns its length when it fits,
   at least cap when it was cut. */
int sb_summary(const sb_bridge *b, char *buf, size_t cap);

/* Helpers the platform layers share */
/* Port, or -1. app gets the announced name as printable ASCII (no backslash), truncated to app_cap - 1 */
int sb_parse_announce(const char *data, size_t len, char *app, size_t app_cap);
int sb_power_savings_on(const char *json, size_t len);                          /* 1, 0, or -1 */
int sb_parse_ipv4(const char *s, uint32_t *out);                                /* 1 ok, 0 bad */
int sb_parse_ref(const char *s, double *lat, double *lon);  /* "LAT,LON" in decimal degrees: 1 ok, 0 bad */
extern const char sb_enable_body[];  /* {"publicGDL90":true} */
extern const char sb_enable_path[];  /* /settings/?action=set */
extern const char sb_settings_path[];/* /settings/?action=get */

/* Lower-level pieces, exposed for tests */
uint16_t sb_crc16(const uint8_t *data, size_t len);
size_t sb_frame(const uint8_t *msg, size_t len, uint8_t *out, size_t cap);
int sb_uat_correct(const uint8_t *block, size_t len, uint8_t *out, int *nerr); /* 1 ok, 0 uncorrectable */

#ifdef __cplusplus
}
#endif
#endif
