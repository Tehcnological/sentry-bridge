#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Sentry bridge: turns the Sentry's public-mode raw ADS-B into standard GDL90 traffic.

In publicGDL90 ("Compatibility Mode") the Sentry already sends standard Heartbeat (0x00)
and Ownship (0x0A/0x0B) frames, but traffic arrives in two vendor wrappers that EFB apps
ignore:
  0x21  raw 1090ES Mode S DF17/18 squitters, decoded with pyModeS v2
  0x24  raw 978 MHz UAT ADS-B messages, sent WITHOUT error correction; uat.py applies
        Reed-Solomon correction and drops anything uncorrectable
Each target is tracked and sent as a standard GDL90 Traffic Report (0x14) at 1 Hz.

If the Sentry is in ForeFlight (encrypted) mode there is nothing to bridge; the bridge
logs a warning. With --auto-enable it switches compatibility mode back on, but only when
the Sentry comes up encrypted after a gap in its stream (a power cycle or the bridge
starting). A switch in the middle of a running stream is somebody pressing Disable in
ForeFlight, and is left alone.

Typical cockpit use (this computer joined to the Sentry WiFi, tablet on the same WiFi):
    python3 bridge.py --ownship-icao A1B2C3 --dest 192.168.4.20:4000

The tablet keeps receiving heartbeat/ownship straight from the Sentry and gets traffic
from the bridge. Use --relay if the tablet is NOT on the Sentry's network, so the
bridge forwards those standard frames too.

Positions are never extrapolated. A target stops being sent STALE seconds after its
last position (default 15 s) and is dropped after 60 s of silence.
"""

from __future__ import annotations

import argparse
import datetime
import http.client
import ipaddress
import json
import math
import os
import queue
import re
import select
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

import gdl90
import uat
from sentry_ctl import RECEIVER, keepalive_due  # receiver HTTP: no proxy, no redirects

try:
    import pyModeS as pms
except ImportError:  # pragma: no cover
    sys.exit("pyModeS v2 is required:  pip install -r requirements.txt")

NM_PER_RAD = 3440.065
RANGE_SECTORS = 36              # range plot: 10-degree bearing sectors, clockwise from true north
FLIGHT_NM = 10.0               # flight log: traffic this close to ownship (sb_flight_points)
FLIGHT_GAP_S = 60              # a longer gap between two points of one aircraft starts a new segment
FLIGHT_MAX_AIRCRAFT = 256      # traffic tracks per export
FLIGHT_MIN_UTC, FLIGHT_MAX_UTC = 946684800, 32503680000   # log times: 2000-01-01 to the end of 2999 (Windows gmtime)
CALLOUT_NM, CALLOUT_FT = 2.0, 1000             # traffic callouts (sb_callouts): called inside these...
CALLOUT_CLEAR_NM, CALLOUT_CLEAR_FT = 3.0, 1500  # ...and again only after going past these
MAX_LOCAL_REF_NM = 170.0       # airborne local CPR decode is valid within ~180 NM of ref
MAX_GLOBAL_REF_NM = 300.0      # beyond 1090 radio range: a global fix farther from ownship is bad data
MAX_TARGET_KT = 900.0          # sanity limit between successive positions
JUMP_SLACK_NM = 0.1            # ...plus this much, for CPR rounding and arrival jitter
HEARTBEAT_S = 1.0              # GDL90 ICD 3.1: the heartbeat is sent once per second
# Ownship integrity (NIC) and accuracy (NACp) each use needs (ICD Table 10; 0 is unknown), see own_for and
# verification/SPECIFICATION-DECISIONS.md section 2
OWN_REF_NIC = 1                # CPR reference and range plot: containment under 20 NM
OWN_CALLOUT_NIC = OWN_CALLOUT_NACP = 5   # callouts: not degraded per the ICD's MFD recommendation (4 or lower)
OWN_GHOST_NACP = 7             # the 0.2 NM ownship-ghost test: accuracy under 0.1 NM


def fold_lon(lon):
    """Bring a local CPR longitude into ±180. Global decode already does this."""
    if lon is None:
        return None
    if lon > 180:
        return lon - 360
    if lon < -180:
        return lon + 360
    return lon
GLOBAL_PAIR_WINDOW_S = 10.0
DROP_AFTER_S = 60.0
MAX_TARGETS = 1024             # SB_MAX_TARGETS: the C core's fixed target table (256 on microcontrollers)
ACQUIRE_SLOTS = 32             # new targets protected from eviction while they collect a CPR pair...
ACQUIRE_S = GLOBAL_PAIR_WINDOW_S   # ...for this long after first heard
MIN_RESIDENCE_S = 2.0          # a crowded table replaces a new target only after it has had this long
MAX_FRAME_BYTES = 1024         # the C core's frame buffer (sb_feed raw[])
STREAM_GAP_S = 10.0            # silence longer than this means the Sentry (or bridge) restarted
ENABLE_RETRY_S = 20.0          # auto-enable: wait between attempts
ENABLE_MAX_TRIES = 3

# GDL90 emitter categories (GDL 90 ICD Table 11) from ADS-B (typecode, CA): sets A, B, C are type codes 4, 3, 2
# (EASA CS-ACNS Table 13). Reserved codes and set D have no category.
_EMITTER = {
    (4, 1): 1, (4, 2): 2, (4, 3): 3, (4, 4): 4, (4, 5): 5, (4, 6): 6, (4, 7): 7,
    (3, 1): 9, (3, 2): 10, (3, 3): 11, (3, 4): 12, (3, 6): 14, (3, 7): 15,
    (2, 1): 17, (2, 2): 18, (2, 3): 19, (2, 4): 20, (2, 5): 21,
}
# NIC implied by position typecode when the integrity supplements are 0 (DO-260B 2.2.3.2.3.1.3).
# TC 11, 16, 7 and 8 change with the supplements (nic_for).
_NIC_BY_TC = {9: 11, 10: 10, 11: 8, 12: 7, 13: 6, 14: 5, 15: 4, 16: 2, 17: 1, 18: 0,
              20: 11, 21: 10, 22: 0, 5: 11, 6: 10, 7: 8, 8: 0}


def nic_for(tc: int, version: int, sup_a: bool, sup_b: bool, sup_c: bool = False) -> int:
    """NIC of a position message (ICAO Doc 9871 B.2.3.10.6 and Table C-28). TC 11 is NIC 9 instead of 8, and
    TC 16 NIC 3 instead of 2, when the supplements say so: version 2 needs supplement-A (operational status) and
    supplement-B (ME bit 8 of the position), version 1 has only the one supplement. On the surface, TC 7 with
    supplement-A is NIC 9 (version 2: with supplement-C 0), and version 2 gives TC 8 NIC 7, 6, 6 or 0 by
    supplements A and C. An unknown version, or a combination no table lists, keeps the lower value."""
    nic = _NIC_BY_TC.get(tc, 8)
    if tc in (11, 16) and sup_a and (version == 1 or (version == 2 and sup_b)):
        nic += 1
    if tc == 7 and sup_a and (version == 1 or (version == 2 and not sup_c)):
        nic = 9
    if tc == 8 and version == 2:
        nic = (7 if sup_c else 6) if sup_a else (6 if sup_c else 0)
    return nic


def modes_imf(body: bytes) -> int:
    """ICAO/Mode A flag of a TIS-B or ADS-R message (Doc 9871 C.3.4, C.4.4), as the C core's modes_imf: 1 when
    the AA field is not an ICAO address. ME bit 8 of an airborne position, 21 of a surface position, 9 of a
    velocity, 56 of an ADS-R operational status; none in identification (ADS-R TC 28 and 29 are not decoded)."""
    me = int.from_bytes(body[4:11], "big")
    tc, adsr = body[4] >> 3, body[0] & 7 == 6
    bit = (21 if 5 <= tc <= 8 else 8 if 9 <= tc <= 18 or 20 <= tc <= 22 else 9 if tc == 19
           else 56 if adsr and tc == 31 else 0)
    return (me >> (56 - bit)) & 1 if bit else 0


def cpr_nl(lat: float) -> int:
    """Longitude zones at a latitude (sbd_nl). DO-260B A.1.7.2: NL(+-87) = 2, NL = 1 only beyond."""
    if abs(lat) <= 1e-08:   # NL(0) = 59; this close to 0 the formula's rounding is not reliable
        return 59
    if abs(lat) == 87:
        return 2
    if lat > 87 or lat < -87:
        return 1
    a = 1 - math.cos(math.pi / (2 * 15))
    b = math.pow(math.cos(math.pi / 180 * abs(lat)), 2)
    return math.floor(2 * math.pi / math.acos(1 - a / b))


def _cpr_fields(hexmsg: str):
    """(odd, YZ, XZ) of a position message: ME bit 21, bits 22-38 and 39-55."""
    me = int(hexmsg[8:22], 16)
    return (me >> 34) & 1, ((me >> 17) & 0x1FFFF) / 131072.0, (me & 0x1FFFF) / 131072.0


def cpr_pair(even: str, odd: str, t_even: float, t_odd: float, ref=None):
    """(lat, lon) of the newer message of an even/odd pair, or None when the pair straddles an NL boundary.
    Airborne (sbd_cpr_global) without ref; surface (sbd_cpr_surface) with ref, which picks the hemisphere
    and the 90-degree longitude quadrant (None when ref is not finite)."""
    if ref is not None and not (math.isfinite(ref[0]) and math.isfinite(ref[1])):
        return None
    _, yz0, xz0 = _cpr_fields(even)
    _, yz1, xz1 = _cpr_fields(odd)
    span = 360.0 if ref is None else 90.0
    j = math.floor(59 * yz0 - 60 * yz1 + 0.5)
    lat0 = (span / 60) * (j % 60 + yz0)
    lat1 = (span / 59) * (j % 59 + yz1)
    if ref is None:
        lat0 = lat0 - 360 if lat0 >= 270 else lat0
        lat1 = lat1 - 360 if lat1 >= 270 else lat1
    else:   # northern solutions, 0 to 90; the southern ones are 90 lower: the one nearer the reference
        lat0 = lat0 - 90 if abs(lat0 - 90 - ref[0]) < abs(lat0 - ref[0]) else lat0
        lat1 = lat1 - 90 if abs(lat1 - 90 - ref[0]) < abs(lat1 - ref[0]) else lat1
    if cpr_nl(lat0) != cpr_nl(lat1):
        return None
    if t_even > t_odd:
        lat, nl, xz = lat0, cpr_nl(lat0), xz0
        ni = max(nl, 1)
    else:
        lat, nl, xz = lat1, cpr_nl(lat1), xz1
        ni = max(nl - 1, 1)
    m = math.floor(xz0 * (nl - 1) - xz1 * nl + 0.5)
    lon = (span / ni) * (m % ni + xz)
    if ref is None:
        return lat, lon - 360 if lon > 180 else lon
    best, out = 360.0, 0.0
    for k in range(4):   # four solutions 90 degrees apart: the one nearest the reference around the circle
        c = lon + 90 * k
        d = abs((c - ref[1] + 180) % 360.0 - 180)
        if d < best:
            best, out = d, (c - 360 if c > 180 else c)
    return lat, out


def odd_time(t, hexmsg: str) -> float:
    """The odd half's time for the pair decode (sbcore.c odd_time): on a tie the message just received is newer."""
    return t.odd[1] - 1 if t.even[1] == t.odd[1] and not _cpr_fields(hexmsg)[0] else t.odd[1]


def cpr_local(hexmsg: str, span: float, lat_ref: float, lon_ref: float):
    """(lat, lon) of one message near a reference (sbd_cpr_local): span 360 airborne, 90 surface."""
    f, yz, xz = _cpr_fields(hexmsg)
    dlat = span / 59 if f else span / 60
    lat = dlat * (math.floor(0.5 + lat_ref / dlat - yz) + yz)
    ni = cpr_nl(lat) - f
    dlon = span / ni if ni > 0 else span
    return lat, fold_lon(dlon * (math.floor(0.5 + lon_ref / dlon - xz) + xz))


SURE_NM = 360.0 - MAX_GLOBAL_REF_NM   # an airborne alias inside radio range is at least this far


def newcomer_nm(hexmsg: str, ref):
    """(distance, sure): a newcomer's distance from the reference, for admission only (sbcore.c newcomer_nm). One
    position message decoded against it gives the candidate nearest the reference, so the newcomer is at least
    that far; it is that far when within half a CPR zone (180 NM airborne, 45 NM surface), else one zone farther.
    sure: airborne and under SURE_NM, as an alias would lie beyond radio range. Never reported (O2). Infinite
    without a position. A UAT newcomer is positioned at once, so it never needs the tier (sbcore.c newcomer_nm)."""
    tc = int(hexmsg[8:10], 16) >> 3
    air = 9 <= tc <= 18 or 20 <= tc <= 22
    if air:
        lat, lon = cpr_local(hexmsg, 360.0, *ref)
    elif 5 <= tc <= 8:
        lat, lon = cpr_local(hexmsg, 90.0, *ref)
    else:
        return math.inf, False
    if not -90 <= lat <= 90:   # a decode no position passes (_accept) tells nothing
        return math.inf, False
    d = dist_nm(ref[0], ref[1], lat, lon)
    return d, air and d < SURE_NM


def dist_nm(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * NM_PER_RAD * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2) -> float:
    """Initial great-circle bearing from 1 to 2, 0 to 360 degrees clockwise from true north."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    brg = math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                  math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)))
    return brg + 360.0 if brg < 0 else brg


@dataclass
class Target:
    icao: int
    addr_type: int = 0
    callsign: str = ""
    emitter: int = 0
    lat: float | None = None
    lon: float | None = None
    pos_t: float = 0.0
    nic: int = 8
    alt_ft: int | None = None
    alt_t: float = 0.0          # pressure-altitude freshness, independent of position
    # Geometric height is not kept: a traffic report carries pressure altitude only.
    airborne: bool = True
    gs_kt: float | None = None
    spd_type: int = 0           # what gs_kt holds: 0 ground speed, 1 indicated airspeed, 2 true airspeed
    track_deg: float | None = None
    track_type: int = 0
    vs_fpm: int | None = None
    gs_t: float = 0.0           # speed, track and vertical rate freshness, each on its own
    trk_t: float = 0.0
    vs_t: float = 0.0
    adsb_version: int = -1      # from operational status; -1 until one arrives
    nic_sup_a: bool = False     # NIC supplement-A, from operational status
    nic_sup_c: bool = False     # NIC supplement-C (surface, version 2), from operational status
    nic_sup_b: bool = False     # ADS-R NIC supplement-B (version 2), from its airborne operational status
    sure: int = 0               # rule 4 (SPECIFICATION-DECISIONS section 7): the reference (1 ownship, 2 fixed)
                                # the latest position message placed this target airborne under SURE_NM of; else 0
    last_seen: float = 0.0
    first_seen: float = 0.0     # when this table entry was created
    ref_nm: float = 0.0         # distance from the reference, cached for eviction scans; valid while
    ref_gen: int = 0            # this equals Bridge._ref_gen (0: never) and the position is unchanged
    pos_hb: int = 0             # Bridge.heartbeats when the position was accepted
    even: tuple | None = None   # (hex, t)
    odd: tuple | None = None
    msgs: int = 0
    nacp: int = 0              # unknown until operational status (1090) or mode status (UAT)
    emergency: int = 0
    uat: bool = False           # heard on 978 MHz
    slot: int = 0               # index in the C core's table, which decides eviction ties
    # lat/lon/pos_t keep the last accepted position for plausibility checks. lost: a newer message
    # was implausible, so nothing is reported until a fresh position passes those checks.
    lost: bool = False
    called: bool = False        # sb_callouts announced it and it has not left the callout zone since


@dataclass
class Stats:
    datagrams: int = 0
    frames: dict = field(default_factory=dict)
    crc_bad: int = 0
    modes_msgs: int = 0
    modes_other: int = 0
    pos_decoded: int = 0
    pos_rejected: int = 0
    sent: int = 0
    uat_msgs: int = 0           # FEC-valid UAT messages
    uat_fixed: int = 0          # ... of which needed byte corrections
    uat_bad: int = 0            # uncorrectable, dropped
    uat_skipped: int = 0        # valid but not traffic (beacons, reserved, no position)
    modes_bad_parity: int = 0   # DF17/18 whose CRC-24 parity does not check: dropped


class Bridge:
    def __init__(self, sentry_ip: str | None = "192.168.4.1", ownship_icao: int | None = None,
                 ref: tuple[float, float] | None = None, stale_s: float = 15.0, relay: bool = False,
                 log=print):
        self.sentry_ip = sentry_ip or None
        self.ownship_icao = ownship_icao
        self.fixed_ref = ref
        self.stale_s = stale_s
        self.relay = relay
        self.log = log
        self.targets: dict[tuple[int, int], Target] = {}  # (GDL90 address type, address)
        self.stats = Stats()
        self.own_lat = self.own_lon = None
        self._ref_at, self._ref_gen = None, 0   # reference of the cached eviction distances
        self._refuse_until = -math.inf  # a crowded table turns newcomers away until then (see _target)
        # Range plot: farthest direct position per 10-degree bearing sector, [0] 1090ES, [1] UAT (sb_range_nm)
        self.range_nm = [[0.0] * RANGE_SECTORS for _ in range(2)]
        self.own_alt = None
        self.own_trk = None             # track or heading from the last 0x0A, None when invalid
        self.own_t = 0.0
        self.own_nic = self.own_nacp = 0   # of the available position: 0 unknown (12-15, unused, also 0)
        self.gps_valid = False
        self.heartbeats = 0             # heartbeats received: the sender's clock for the position-jump gate
        self._ghost_hits: dict[tuple[int, int], int] = {}
        self._ghost_reported: set[tuple[int, int]] = set()
        # stream mode tracking
        self.mode = "?"                 # PUBLIC, ENCRYPTED or ? (nothing seen yet)
        self.last_rx: float | None = None
        self._fresh = True              # next mode-bearing frame is the first after a gap
        self.stream_starts = 0          # bumps on the first datagram and after every gap
        self.encrypted_after_gap = False
        self._enable_tries = 0
        self._enable_last = -1e9

    # ----------------------------------------------------------- reference position
    def own_for(self, now: float, min_nic: int = 0, min_nacp: int = 0) -> bool:
        """Ownship position fit for one use: available, under 10 s old, NIC and NACp at least these."""
        return (self.own_lat is not None and now - self.own_t <= 10
                and self.own_nic >= min_nic and self.own_nacp >= min_nacp)

    def ref_position(self, now: float):
        if self.own_for(now, OWN_REF_NIC):
            return self.own_lat, self.own_lon
        return self.fixed_ref

    def ref_source(self, now: float) -> int:
        """Which reference ref_position gives: 1 ownship, 2 the fixed one, 0 none (sbcore.c ref_position)."""
        return 1 if self.own_for(now, OWN_REF_NIC) else 2 if self.fixed_ref is not None else 0

    def _note_estimate(self, t: Target, hexmsg: str, now: float):
        """Rule 4 tier of a target without a position (sbcore.c note_estimate): each 1090ES position message
        measures it against the reference in use, so the latest one decides, either way. A message without a
        position, or no reference, changes nothing."""
        src = self.ref_source(now)
        if src:
            d, sure = newcomer_nm(hexmsg, self.ref_position(now))
            if d != math.inf:
                t.sure = src if sure else 0

    def _note_range(self, band: int, lat: float, lon: float, now: float):
        """Called with every accepted position a target sent directly (DF17, DF18 CF 0/1, UAT qualifier 0, 1, 4)."""
        ref = self.ref_position(now)
        if ref is None:
            return
        d = dist_nm(ref[0], ref[1], lat, lon)
        s = min(int(bearing_deg(ref[0], ref[1], lat, lon) / (360.0 / RANGE_SECTORS)), RANGE_SECTORS - 1)   # a hair below 0 rounds up to 360
        self.range_nm[band][s] = max(self.range_nm[band][s], d)

    def flight_points(self, now: float, utc: float) -> str:
        """Flight log lines for one second, as sb_flight_points writes them: ownship, then each reported
        target within FLIGHT_NM. Empty without a GPS fix no older than 10 s, or when utc is outside FLIGHT_MIN_UTC
        to FLIGHT_MAX_UTC (a clock that was never set)."""
        if not self.own_for(now) or not FLIGHT_MIN_UTC <= utc < FLIGHT_MAX_UTC:   # any available position
            return ""
        sec = math.floor(utc)
        alt = "" if self.own_alt is None else str(self.own_alt)
        out = f"O,{sec},{self.own_lat:.6f},{self.own_lon:.6f},{alt}\n"
        for t in self.targets.values():
            if not _reported(t, now, self.stale_s) or dist_nm(self.own_lat, self.own_lon, t.lat, t.lon) > FLIGHT_NM:
                continue
            fresh = t.airborne and t.alt_ft is not None and now - t.alt_t <= self.stale_s
            other = "" if t.addr_type in (0, 2) else "~"
            out += (f"T,{sec},{other}{t.icao:06X},{_clean_callsign(t.callsign)},{t.lat:.6f},{t.lon:.6f},"
                    f"{t.alt_ft if fresh else ''}\n")
        return out

    def callouts(self, now: float) -> str:
        """Traffic callout lines to speak, as sb_callouts writes them: "Traffic, 2 o'clock, 1.5 miles, 500 feet
        above" for each target newly within CALLOUT_NM and CALLOUT_FT. Called about once a second."""
        own = (self.own_for(now, OWN_CALLOUT_NIC, OWN_CALLOUT_NACP)
               and self.own_alt is not None and self.own_trk is not None)
        out = ""
        for t in self.targets.values():
            if not _reported(t, now, self.stale_s):
                t.called = False    # even without ownship
                continue
            if not own or not t.airborne or t.alt_ft is None or now - t.alt_t > self.stale_s:
                continue
            d = dist_nm(self.own_lat, self.own_lon, t.lat, t.lon)
            dalt = t.alt_ft - self.own_alt
            if d > CALLOUT_CLEAR_NM or abs(dalt) > CALLOUT_CLEAR_FT:
                t.called = False
                continue
            if t.called or d > CALLOUT_NM or abs(dalt) > CALLOUT_FT or (
                    self.ownship_icao is None and d <= 0.2 and abs(dalt) <= 300):
                continue    # without an Ownship ICAO, inside 0.2 NM and 300 ft is ownship's own transponder
            clock = round(((bearing_deg(self.own_lat, self.own_lon, t.lat, t.lon) - self.own_trk) % 360.0) / 30) % 12
            h = round(dalt / 100) * 100
            height = f"{abs(h)} feet {'above' if h > 0 else 'below'}" if h else "same altitude"
            out += f"Traffic, {clock or 12} o'clock, {d:.1f} miles, {height}\n"
            t.called = True
        return out

    # ----------------------------------------------------------- input
    def feed(self, datagram: bytes, src: str | None, now: float) -> list[bytes]:
        """Process a datagram; now uses the same monotonic seconds as tick/wants_enable.
        Returns frames to relay immediately."""
        if self.sentry_ip and src != self.sentry_ip:
            return []
        self.stats.datagrams += 1
        if self.last_rx is None or now - self.last_rx > STREAM_GAP_S:
            self._fresh = True
            self.stream_starts += 1
        self.last_rx = now
        out = []
        for f in gdl90.parse(datagram):
            # Over MAX_FRAME_BYTES (CRC included, unstuffed) is longer than any GDL90 frame; the C
            # core's buffer holds no more, so both count it as bad.
            if not f.crc_ok or len(f.raw) > MAX_FRAME_BYTES:
                self.stats.crc_bad += 1
                continue
            mid = f.msg_id
            self.stats.frames[mid] = self.stats.frames.get(mid, 0) + 1
            if mid == gdl90.MSG_HEARTBEAT and len(f.msg) >= 7:
                self.gps_valid = gdl90.decode_heartbeat(f.msg)["gps_pos_valid"]
                self.heartbeats += 1
                self._set_mode("PUBLIC")
            elif mid == gdl90.MSG_UAV_ENCRYPTED:
                self._set_mode("ENCRYPTED")
            elif mid == gdl90.MSG_OWNSHIP and len(f.msg) >= 28:
                self._ownship(f.msg, now)
            elif mid == gdl90.MSG_UAV_TRAFFIC_RAW:
                self._raw_modes(f.msg, now)
            elif mid == gdl90.MSG_UAV_UAT_RAW:
                self._uat(f.msg, now)
            if self.relay and mid not in (gdl90.MSG_UAV_TRAFFIC_RAW, gdl90.MSG_UAV_UAT_RAW,
                                          gdl90.MSG_UAV_ENCRYPTED, gdl90.MSG_UAV_STATUS,
                                          gdl90.MSG_UAV_SENSOR):
                out.append(gdl90.frame(f.msg))
        return out

    # ----------------------------------------------------------- mode tracking
    def _set_mode(self, mode: str):
        if self._fresh:
            self._fresh = False
            self.encrypted_after_gap = mode == "ENCRYPTED"
        elif mode == "ENCRYPTED" and self.mode != "ENCRYPTED":
            self.encrypted_after_gap = False   # switched mid-stream: deliberate
        if mode == "PUBLIC":
            self._enable_tries = 0
        if mode == self.mode:
            return
        prev, self.mode = self.mode, mode
        if mode == "ENCRYPTED":
            how = "came up in" if self.encrypted_after_gap else "switched to"
            self.log(f"WARNING: Sentry {how} ForeFlight (encrypted) mode. No traffic can be bridged. "
                     f"Run: python sentry_ctl.py enable")
        elif prev == "ENCRYPTED":
            self.log("Sentry is back in compatibility (public) mode")

    def wants_enable(self, now: float) -> bool:
        """True when the Sentry came up encrypted after a stream gap and an enable attempt is due
        (at most ENABLE_MAX_TRIES per episode, ENABLE_RETRY_S apart)."""
        if (self.mode == "ENCRYPTED" and self.encrypted_after_gap
                and self._enable_tries < ENABLE_MAX_TRIES and now - self._enable_last >= ENABLE_RETRY_S):
            self._enable_tries += 1
            self._enable_last = now
            return True
        return False

    # ----------------------------------------------------------- UAT (978 MHz)
    def _uat(self, msg: bytes, now: float):
        r = uat.decode_frame(msg)
        if r is None:
            self.stats.uat_bad += 1
            return
        self.stats.uat_msgs += 1
        if r.fec_errors:
            self.stats.uat_fixed += 1
        addr_type = uat.GDL90_ADDR_TYPE.get(r.qualifier)
        if addr_type is None or r.lat is None:
            self.stats.uat_skipped += 1
            return
        if r.qualifier in (0, 2) and self.ownship_icao is not None and r.address == self.ownship_icao:
            return
        # always positioned at once: it carries a position
        t = self._target(addr_type, r.address, now, nm=lambda ref: (dist_nm(ref[0], ref[1], r.lat, r.lon), False))
        if t is None:
            return
        t.last_seen = now
        t.msgs += 1
        t.uat = True
        if r.has_ms:
            t.emitter = r.emitter
            t.nacp = r.nacp
            t.emergency = r.emergency
            if r.callsign_is_flight_id and r.callsign:   # the field alternates with the squawk
                t.callsign = r.callsign
        alt = r.baro_alt_ft
        if alt is not None:
            t.alt_ft, t.alt_t = alt, now
        elif r.alt_ft is None:   # altitude unavailable; a geometric altitude alone leaves the baro one
            t.alt_ft = None
        t.airborne = r.airborne
        t.gs_kt, t.spd_type = r.gs_kt, 0
        if r.gs_kt is not None:
            t.gs_t = now
        t.track_deg = r.track_deg
        if r.track_deg is not None:
            t.track_type, t.trk_t = r.track_type, now
        t.vs_fpm = r.vs_fpm if r.airborne else 0
        if t.vs_fpm is not None:
            t.vs_t = now
        if self._accept(t, r.lat, r.lon, now, None):
            t.lat, t.lon, t.pos_t, t.nic, t.lost, t.ref_gen = r.lat, r.lon, now, r.nic, False, 0
            t.pos_hb = self.heartbeats
            self.stats.pos_decoded += 1
            if r.qualifier in (0, 1, 4):
                self._note_range(1, r.lat, r.lon, now)
        else:
            self.stats.pos_rejected += 1

    def _target(self, addr_type: int, icao: int, now: float, placed=lambda: True,
                nm=lambda ref: (math.inf, False)) -> Target | None:
        """The target for an address, or None when a full table turns a newcomer away (see below). A new
        one takes the lowest free slot. When all MAX_TARGETS are
        in use it replaces, in this order: a target not being reported (lost, stale, or never positioned
        and older than ACQUIRE_S) heard least recently; when more than ACQUIRE_SLOTS new targets are
        still collecting their first position, the oldest of those; a positioned target, the farthest
        from the reference (without one, the one heard least recently); last, the oldest new target.
        Lowest slot on a tie, as in C. Keeping near traffic matters most: least-recently-heard alone
        churns the table and drops near targets once more aircraft than slots are heard. New targets
        get a short window, or newcomers whose even and odd messages interleave would keep evicting
        each other before either has a pair. When the victim would be such a newcomer, in the table for less
        than MIN_RESIDENCE_S, the message is dropped instead, unless placed() says this one message positions
        the newcomer at once (UAT; a 1090ES target needs a pair): otherwise newcomers evict each other faster
        than any can pair. When the victim would be a reported target, the farthest, a newcomer is admitted
        only if nm(ref), its distance from the reference by this one message (newcomer_nm), is smaller:
        otherwise far aircraft displace each other, crowd the table with targets that have no position yet,
        and a near newcomer waits for a slot. A newcomer whose distance is sure still replaces a new target that
        is not sure now (a possible alias of a far aircraft), and those go first among new targets. Sure now: the
        latest position message placed it under SURE_NM of the reference in use (_note_estimate)."""
        key = (addr_type, icao)
        t = self.targets.get(key)
        if t is None:
            ref, src = self.ref_position(now), self.ref_source(now)
            est, sure = nm(ref) if ref is not None else (math.inf, False)
            sure_now = lambda o: bool(src) and o.sure == src
            if len(self.targets) < MAX_TARGETS:
                used = {other.slot for other in self.targets.values()}
                slot = next(i for i in range(MAX_TARGETS) if i not in used)
            else:
                # Turned-away aircraft keep sending: skip the full scan until the newest refusal's victim is due.
                if now < self._refuse_until and not placed() and not sure:
                    return None
                if ref is not None and ref != self._ref_at:
                    self._ref_at, self._ref_gen = ref, self._ref_gen + 1
                acquiring = lambda o: o.lat is None and now - o.first_seen < ACQUIRE_S
                crowded = sum(map(acquiring, self.targets.values())) > ACQUIRE_SLOTS

                def order(o):
                    if acquiring(o):
                        return (1 if crowded else 3, sure_now(o), o.first_seen, o.slot)   # unsure ones first
                    if o.lat is None or o.lost or now - o.pos_t > self.stale_s:
                        return (0, o.last_seen, 0, o.slot)
                    if ref is None:
                        return (2, 0.0, o.last_seen, o.slot)
                    # A full table scans every target for each newcomer. Distances are cached until the
                    # reference or the target's position changes, so boards without an FPU keep up.
                    if o.ref_gen != self._ref_gen:
                        o.ref_nm, o.ref_gen = dist_nm(ref[0], ref[1], o.lat, o.lon), self._ref_gen
                    return (2, -o.ref_nm, o.last_seen, o.slot)
                victim = min(self.targets.values(), key=order)
                if (crowded and acquiring(victim) and now - victim.first_seen < MIN_RESIDENCE_S and not placed()
                        and not (sure and not sure_now(victim))):
                    self._refuse_until = victim.first_seen + MIN_RESIDENCE_S
                    return None
                if ref is not None and order(victim)[0] == 2 and not (est < victim.ref_nm):
                    return None
                self._forget((victim.addr_type, victim.icao))
                slot = victim.slot
            t = self.targets[key] = Target(icao=icao, addr_type=addr_type, slot=slot, first_seen=now)
        return t

    def _forget(self, key):
        """Remove a target and its ownship-ghost state; C clears both with the slot."""
        del self.targets[key]
        self._ghost_hits.pop(key, None)
        self._ghost_reported.discard(key)

    def _ownship(self, msg: bytes, now: float):
        r = gdl90.decode_report(msg)
        # ICD 3.4 marks an invalid fix with latitude, longitude and NIC all ZERO, so NIC 0 alone is an
        # available position of unknown integrity (decode_report hides it; decode it here). 0, 0 is not a fix
        # whatever NIC says (a device that zeroes the position but not NIC must not become a reference); the
        # 24-bit field reaches +-180 degrees, and past +-90 is not a position.
        lat = gdl90._s24(int.from_bytes(msg[5:8], "big")) * 180.0 / (1 << 23)
        lon = gdl90._s24(int.from_bytes(msg[8:11], "big")) * 180.0 / (1 << 23)
        if abs(lat) > 90 or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
            self.own_lat = self.own_lon = None   # the latest report (sent once a second regardless) has no fix
            return
        self.own_lat, self.own_lon, self.own_t = lat, lon, now
        self.own_nic = r.nic if r.nic <= 11 else 0
        self.own_nacp = r.nacp if r.nacp <= 11 else 0
        self.own_alt = r.alt_ft
        self.own_trk = r.track_deg if r.track_type in (1, 3) else None   # true track or heading only

    def _raw_modes(self, msg: bytes, now: float):
        # ID, 3-byte GDL90 time of reception (ff ff ff = not valid), then the 14-byte message with its
        # parity. The Sentry passes the message on unchanged in Compatibility Mode.
        if len(msg) != 18:
            self.stats.modes_other += 1
            return
        body = msg[4:]
        df = body[0] >> 3
        if df not in (17, 18):
            self.stats.modes_other += 1
            return
        hexmsg = body.hex().upper()
        if pms.crc(hexmsg) != 0:   # DF17/18 parity is plain CRC-24 (no address overlay): remainder 0
            self.stats.modes_bad_parity += 1
            return
        addr_type = 0
        if df == 18:
            cf = body[0] & 0x7
            if cf in (3, 4, 7):        # coarse TIS-B, management, reserved: not decoded
                self.stats.modes_other += 1
                return
            # Doc 9871 Table C-37: IMF 1 is a Mode A code and track file number (CF 2), reserved (CF 5), or
            # an anonymous or ground vehicle address (CF 6 ADS-R)
            imf = modes_imf(body)
            if cf == 5 and imf:
                self.stats.modes_other += 1
                return
            addr_type = {0: 0, 1: 1, 2: 3 if imf else 2, 5: 3, 6: 1 if imf else 0}[cf]
        icao = int.from_bytes(body[1:4], "big")
        if addr_type in (0, 2) and self.ownship_icao is not None and icao == self.ownship_icao:
            return
        self.stats.modes_msgs += 1
        tc = body[4] >> 3
        t = self._target(addr_type, icao, now, lambda: False, lambda ref: newcomer_nm(hexmsg, ref))   # needs a CPR pair
        if t is None:
            return
        t.last_seen = now
        t.msgs += 1
        if t.lat is None:
            self._note_estimate(t, hexmsg, now)
        try:
            if 1 <= tc <= 4:
                t.callsign = pms.adsb.callsign(hexmsg).replace("_", "").strip()
                t.emitter = _EMITTER.get((tc, body[4] & 0x7), 0)
            elif 5 <= tc <= 8:
                self._surface(t, hexmsg, tc, now)
            elif 9 <= tc <= 18 or 20 <= tc <= 22:
                self._airborne(t, hexmsg, tc, now)
            elif tc == 19 and 1 <= body[4] & 0x7 <= 4:   # subtypes 0 and 5-7 are reserved (DO-260B)
                spd, ang, vr, kind = pms.adsb.velocity(hexmsg)
                # the latest message is the current state: a field it marks unavailable is cleared
                t.gs_kt = spd
                if spd is not None:
                    t.gs_t, t.spd_type = now, {"IAS": 1, "TAS": 2}.get(kind, 0)
                t.track_deg = ang
                if ang is not None:
                    t.trk_t = now
                    t.track_type = 1 if kind == "GS" else 2
                t.vs_fpm = vr
                if vr is not None:
                    t.vs_t = now
            elif tc == 31:
                # Aircraft operational status: version in ME bits 41-43. DO-260A/B (version 1 or 2)
                # put NIC supplement-A in ME bit 44 and NACp in ME bits 45-48. Version 0 has neither,
                # so those targets keep NACp 0 (unknown) and the lower NIC.
                me = int.from_bytes(body[4:11], "big")
                subtype, version = (me >> 48) & 0x7, (me >> 13) & 0x7
                if subtype <= 1:
                    t.adsb_version = version
                    if version >= 1:
                        t.nic_sup_a = bool((me >> 12) & 1)
                        t.nacp = (me >> 8) & 0xF
                    if version == 2 and subtype == 1:
                        t.nic_sup_c = bool((me >> 36) & 1)   # surface capability class, ME bit 20
                    # ADS-R airborne CC: ME bit 20 ("reserved for ADS-R", Table C-23) is supplement-B (C.4.4.7)
                    b0 = int(hexmsg[:2], 16)
                    if version == 2 and subtype == 0 and b0 >> 3 == 18 and b0 & 7 == 6:
                        t.nic_sup_b = bool((me >> 36) & 1)
        except Exception as e:  # malformed or unexpected message: count and move on
            self.stats.modes_other += 1
            self.log(f"decode error {icao:06X} tc={tc}: {e}")

    def _accept(self, t: Target, lat: float, lon: float, now: float, ref, limit=MAX_LOCAL_REF_NM) -> bool:
        if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            return False
        if ref is not None and dist_nm(ref[0], ref[1], lat, lon) > limit:
            return False
        # Speed gate, with slack for CPR rounding and arrival jitter between closely spaced messages.
        if t.lat is not None and 0 <= now - t.pos_t < 30:
            # Arrival time understates the time between two positions delivered in one burst after a stall
            # (the Sentry's time-of-reception field is never valid). Its heartbeats share the ordered stream,
            # so k of them received in between put the two positions less than k + 1 seconds apart.
            dt, k = now - t.pos_t, (self.heartbeats - t.pos_hb) & 0xFFFFFFFF   # the C core's uint32_t
            if k and (k + 1) * HEARTBEAT_S > dt:
                dt = (k + 1) * HEARTBEAT_S
            if dist_nm(t.lat, t.lon, lat, lon) > MAX_TARGET_KT * dt / 3600.0 + JUMP_SLACK_NM:
                return False
        return True

    def _set_pos(self, t: Target, lat, lon, tc, hexmsg, now):
        t.lat, t.lon, t.pos_t, t.lost, t.ref_gen, t.pos_hb = lat, lon, now, False, 0, self.heartbeats
        # ME bit 8 is NIC supplement-B in ADS-B; in TIS-B and ADS-R it is the IMF. ADS-R sends supplement-B in its
        # operational status (Doc 9871 C.4.4.7); TIS-B sends none, so it keeps the lower NIC
        b0 = int(hexmsg[:2], 16)
        sup_b = bool(int(hexmsg[9], 16) & 1) if (b0 >> 3 == 17 or b0 & 7 <= 1) else (b0 & 7 == 6 and t.nic_sup_b)
        t.nic = nic_for(tc, t.adsb_version, t.nic_sup_a, sup_b, t.nic_sup_c)
        self.stats.pos_decoded += 1
        if b0 >> 3 == 17 or b0 & 7 <= 1:
            self._note_range(0, lat, lon, now)

    def _airborne(self, t: Target, hexmsg: str, tc: int, now: float):
        t.airborne = True
        alt = pms.adsb.altitude(hexmsg)   # also for 20-22, so a decode error counts as in C
        if tc < 19:   # 20-22 carry GNSS height, which a traffic report has no field for
            t.alt_ft = int(alt) if alt is not None else None
            t.alt_t = now
        self._store_cpr(t, hexmsg, tc, now)
        # 1) local decode against the target's own recent position
        if t.lat is not None and now - t.pos_t < 60:
            lat, lon = cpr_local(hexmsg, 360.0, t.lat, t.lon)
            if self._accept(t, lat, lon, now, (t.lat, t.lon)):
                return self._set_pos(t, lat, lon, tc, hexmsg, now)
            # Lost track: stop reporting, but keep the last accepted position as the speed-check
            # anchor so neither this jump nor a repeat of it can return through the decodes below.
            t.lost = True
        self._fresh_position(t, hexmsg, tc, now)

    @staticmethod
    def _store_cpr(t: Target, hexmsg: str, tc: int, now: float):
        """Keep the message as the even or odd half of a CPR pair. A pair never mixes surface and airborne
        messages, so a half of the other kind is dropped."""
        surf = tc <= 8
        if t.even and (int(t.even[0][8:10], 16) >> 3 <= 8) != surf:
            t.even = None
        if t.odd and (int(t.odd[0][8:10], 16) >> 3 <= 8) != surf:
            t.odd = None
        if _cpr_fields(hexmsg)[0]:
            t.odd = (hexmsg, now)
        else:
            t.even = (hexmsg, now)

    def _fresh_position(self, t: Target, hexmsg: str, tc: int, now: float) -> bool:
        # 2) global decode from an even/odd pair (no reference needed)
        if t.even and t.odd and abs(t.even[1] - t.odd[1]) <= GLOBAL_PAIR_WINDOW_S:
            tc0, tc1 = int(t.even[0][8:10], 16) >> 3, int(t.odd[0][8:10], 16) >> 3
            if not (9 <= tc0 <= 18 and 9 <= tc1 <= 18 or 20 <= tc0 <= 22 and 20 <= tc1 <= 22):
                raise RuntimeError("Incorrect or inconsistent message types")
            pos = cpr_pair(t.even[0], t.odd[0], t.even[1], odd_time(t, hexmsg))
            if pos is not None:
                # 170 NM is the local-CPR ambiguity radius; a global fix only has to be in radio range.
                lat, lon = pos
                if self._accept(t, lat, lon, now, self.ref_position(now), MAX_GLOBAL_REF_NM):
                    self._set_pos(t, lat, lon, tc, hexmsg, now)
                    return True
                self.stats.pos_rejected += 1
                return False
        # No decode of one message against ownship or --ref (O2): it is right only within 180 NM of the
        # reference, and an aircraft at altitude can be heard from farther, which would put it one zone nearer.
        return False

    def _surface(self, t: Target, hexmsg: str, tc: int, now: float):
        # One surface message is right only within 45 NM of its reference (half a 90 NM zone), and nothing
        # bounds how far from an aircraft in flight a surface target can be heard. So one message is placed
        # only against the target's own recent position; a first position needs an even/odd pair, which fixes
        # the position within its zone and leaves only the hemisphere and longitude quadrant to the reference.
        t.airborne = False
        self._store_cpr(t, hexmsg, tc, now)
        if t.lat is not None and now - t.pos_t < 60:
            lat, lon = cpr_local(hexmsg, 90.0, t.lat, t.lon)
            if self._accept(t, lat, lon, now, None) and dist_nm(t.lat, t.lon, lat, lon) < 40:
                self._set_pos(t, lat, lon, tc, hexmsg, now)
        else:
            ref = self.ref_position(now)
            if ref is None:
                return
            if t.even and t.odd and abs(t.even[1] - t.odd[1]) <= GLOBAL_PAIR_WINDOW_S:
                pos = cpr_pair(t.even[0], t.odd[0], t.even[1], odd_time(t, hexmsg), ref)
                if pos is not None:
                    if self._accept(t, pos[0], pos[1], now, ref, MAX_GLOBAL_REF_NM):
                        self._set_pos(t, pos[0], pos[1], tc, hexmsg, now)
                    else:
                        self.stats.pos_rejected += 1
        spd, trk, _, _ = pms.adsb.surface_velocity(hexmsg)
        if spd is not None:
            t.gs_kt, t.gs_t, t.spd_type = spd, now, 0
        if trk is not None:
            t.track_deg, t.track_type, t.trk_t = trk, 1, now
        t.vs_fpm, t.vs_t = 0, now

    # ----------------------------------------------------------- output
    def tick(self, now: float) -> list[bytes]:
        """Called about once per second. Returns GDL90 Traffic Report frames."""
        frames = []
        for key in [k for k, t in self.targets.items() if now - t.last_seen > DROP_AFTER_S]:
            self._forget(key)
        for t in self.targets.values():
            # Each field ages on its own: a target that stops sending one must not show it stale.
            if t.alt_ft is not None and now - t.alt_t > self.stale_s:
                t.alt_ft = None
            if t.gs_kt is not None and now - t.gs_t > self.stale_s:
                t.gs_kt = None
            if t.track_deg is not None and now - t.trk_t > self.stale_s:
                t.track_deg = None
            if t.vs_fpm is not None and now - t.vs_t > self.stale_s:
                t.vs_fpm = None
            if t.lat is None or t.lost or now - t.pos_t > self.stale_s:
                continue
            self._ghost_check(t, now)
            r = gdl90.Report(
                address=t.icao, lat=t.lat, lon=t.lon, alt_ft=t.alt_ft, airborne=t.airborne,
                nic=t.nic, nacp=t.nacp, gs_kt=t.gs_kt, vs_fpm=t.vs_fpm, track_deg=t.track_deg,
                track_type=t.track_type if t.track_deg is not None else 0,
                extrapolated=False, emitter=t.emitter, callsign=t.callsign, addr_type=t.addr_type,
                emergency=t.emergency,
            )
            frames.append(gdl90.encode_report(r))
        self.stats.sent += len(frames)
        return frames

    def _ghost_check(self, t: Target, now: float):
        """Hint at the aircraft's own ICAO when a target sits on top of ownship."""
        if (t.addr_type not in (0, 2) or self.ownship_icao is not None or not self.own_for(now, 0, OWN_GHOST_NACP)
                or t.alt_ft is None or self.own_alt is None):
            return
        key = (t.addr_type, t.icao)
        if key in self._ghost_reported:
            return
        close = dist_nm(self.own_lat, self.own_lon, t.lat, t.lon) <= 0.2 and abs(t.alt_ft - self.own_alt) <= 300
        self._ghost_hits[key] = self._ghost_hits.get(key, 0) + 1 if close else 0
        if self._ghost_hits[key] >= 10:
            self._ghost_reported.add(key)
            self.log(f"HINT: target {t.icao:06X} has tracked ownship for 10 s. "
                     f"If that is this aircraft, restart with --ownship-icao {t.icao:06X}")

    def summary(self) -> str:
        s = self.stats
        live = sum(1 for t in self.targets.values() if t.lat is not None and not t.lost)
        live_uat = sum(1 for t in self.targets.values() if t.lat is not None and not t.lost and t.uat)
        ids = " ".join(f"{k:02X}:{v}" for k, v in sorted(s.frames.items()))
        ref = "ownship" if self.own_lat is not None and self.own_nic >= OWN_REF_NIC else ("fixed" if self.fixed_ref else "none")
        return (f"mode={self.mode} dgrams={s.datagrams} frames[{ids}] modes={s.modes_msgs} other={s.modes_other} "
                f"uat={s.uat_msgs}(fixed {s.uat_fixed}, bad {s.uat_bad}) "
                f"targets={len(self.targets)} positioned={live} (uat {live_uat}) sent={s.sent} "
                f"rejected={s.pos_rejected} crc_bad={s.crc_bad} parity_bad={s.modes_bad_parity} gps={'ok' if self.gps_valid else 'no'} ref={ref}")


# ------------------------------------------------------------------ feeds for other traffic tools
# Mirrors sb_sbs_lines and sb_target_json in core/sbcore.c; tests/test_core_parity.py compares them.

_JSON_TYPE = ("adsb_icao", "adsb_other", "tisb_icao", "tisb_other", "adsb_other")  # 4: UAT surface vehicle


def _reported(t: Target, now: float, stale_s: float) -> bool:
    return t.lat is not None and not t.lost and now - t.pos_t <= stale_s


def _clean_callsign(cs: str) -> str:
    """Letters and digits only, as in a Traffic Report: nothing in it needs escaping."""
    return "".join(c for c in cs[:8] if "A" <= c <= "Z" or "0" <= c <= "9")


def sbs_lines(t: Target, now: float, stale_s: float, when: str) -> str:
    """SBS-1 BaseStation lines for one target, CRLF-terminated, as served on TCP port 30003: MSG,1 when there
    is a callsign, MSG,3 (airborne) or MSG,2 (surface) position, and MSG,4 when a speed, track or vertical
    rate is fresh. Empty unless the target is being reported. when: "yyyy/mm/dd,HH:MM:SS.mmm" (sbs_when)."""
    if not _reported(t, now, stale_s):
        return ""

    def fresh(v, at):
        return v is not None and now - at <= stale_s

    alt = str(t.alt_ft) if fresh(t.alt_ft, t.alt_t) else ""
    gs = str(round(t.gs_kt)) if t.spd_type == 0 and fresh(t.gs_kt, t.gs_t) else ""   # an airspeed is not one
    # SBS has only a ground track field: a heading (track_type 2 or 3) is not one
    trk = str(round(t.track_deg) % 360) if t.track_type == 1 and fresh(t.track_deg, t.trk_t) else ""
    vs = str(t.vs_fpm) if fresh(t.vs_fpm, t.vs_t) else ""
    lat, lon = f"{t.lat:.5f}", f"{t.lon:.5f}"

    def msg(kind, fields):   # fields 11-22: callsign ... IsOnGround
        return f"MSG,{kind},1,1,{t.icao:06X},1,{when},{when}," + ",".join(fields) + "\r\n"

    out = ""
    cs = _clean_callsign(t.callsign)
    if cs:
        out += msg(1, [cs] + [""] * 11)
    if t.airborne:
        out += msg(3, ["", alt, "", "", lat, lon, "", "", "", "-1" if t.emergency else "0", "", "0"])
        if gs or trk or vs:
            out += msg(4, ["", "", gs, trk, "", "", vs, "", "", "", "", ""])
    else:
        out += msg(2, ["", alt, gs, trk, lat, lon, "", "", "", "", "", "-1"])
    return out


def target_json(t: Target, now: float, stale_s: float) -> str:
    """One aircraft object of a dump1090-style aircraft.json, or "" unless the target is being reported."""
    if not _reported(t, now, stale_s):
        return ""
    other = "" if t.addr_type in (0, 2) else "~"   # not an ICAO address, as dump1090 marks it
    kind = _JSON_TYPE[t.addr_type] if 0 <= t.addr_type < len(_JSON_TYPE) else "unknown"
    s = f'{{"hex":"{other}{t.icao:06x}","type":"{kind}"'
    cs = _clean_callsign(t.callsign)
    if cs:
        s += f',"flight":"{cs}"'
    if not t.airborne:
        s += ',"alt_baro":"ground"'
    elif t.alt_ft is not None and now - t.alt_t <= stale_s:
        s += f',"alt_baro":{t.alt_ft}'
    if t.gs_kt is not None and now - t.gs_t <= stale_s:
        s += f',"{("gs", "ias", "tas")[t.spd_type]}":{t.gs_kt:.1f}'
    if t.track_deg is not None and now - t.trk_t <= stale_s:   # GDL90 track type: 1 track, 2 mag/3 true heading
        field = {2: "mag_heading", 3: "true_heading"}.get(t.track_type, "track")
        s += f',"{field}":{t.track_deg:.1f}'
    if t.vs_fpm is not None and now - t.vs_t <= stale_s:
        s += f',"baro_rate":{t.vs_fpm}'
    return s + (f',"lat":{t.lat:.6f},"lon":{t.lon:.6f},"seen_pos":{now - t.pos_t:.1f},"messages":{t.msgs},'
                f'"seen":{now - t.last_seen:.1f}}}')


# ------------------------------------------------------------------ flight log
# Mirrors sb_flight_export in core/sbcore.c; tests/test_core_parity.py compares them.

def _plain(s: str, sign: bool, frac: bool) -> bool:
    return re.fullmatch(("-?" if sign else "") + "[0-9]+" + (r"(?:\.[0-9]+)?" if frac else ""), s) is not None


def _parse_flight(line: str):
    """(own, utc, id, callsign, lat, lon, alt_ft or None) for a well-formed log line, else None."""
    if len(line) >= 96 or "\0" in line:
        return None
    f = line.split(",")
    if (f[0], len(f)) not in (("O", 5), ("T", 7)):
        return None
    own = f[0] == "O"
    if not _plain(f[1], False, False) or len(f[1]) > 12 or not FLIGHT_MIN_UTC <= int(f[1]) < FLIGHT_MAX_UTC:
        return None
    ident = cs = ""
    if not own:
        if not re.fullmatch("~?[0-9A-F]{6}", f[2]) or not re.fullmatch("[A-Z0-9]{0,8}", f[3]):
            return None
        ident, cs = f[2], f[3]
    i = 2 if own else 4
    if not all(_plain(v, True, True) and len(v) <= 12 for v in f[i:i + 2]):
        return None
    lat, lon = float(f[i]), float(f[i + 1])
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    alt = None
    if f[i + 2]:
        if not _plain(f[i + 2], True, False) or len(f[i + 2]) > 6:
            return None
        alt = int(f[i + 2])
    return own, int(f[1]), ident, cs, lat, lon, alt


def _iso_utc(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def flight_export(log: bytes, kml: bool) -> tuple[int, int, str]:
    """A GPX 1.1 or KML 2.2 document from a flight log (sb_flight_points lines): (tracks, first ownship
    time, text). (0, 0, "") when the log has no ownship point."""
    tracks = {}   # "" (ownship), then each aircraft id in the order first logged -> [callsign, all_alt, points]
    first = 0
    log = log[:log.rfind(b"\n") + 1]   # whole lines only: a crash can cut the last one short
    for line in log.decode("latin-1").split("\n"):
        pt = _parse_flight(line)
        if pt is None:
            continue
        own, utc, ident, cs, lat, lon, alt = pt
        if ident not in tracks:
            if not tracks and not own:
                continue   # traffic is logged only with an ownship fix, after its line
            if len(tracks) == 1 + FLIGHT_MAX_AIRCRAFT:
                continue
            if own:
                first = utc
            tracks[ident] = ["", True, []]
        tr = tracks[ident]
        if not tr[0] and cs:
            tr[0] = cs
        tr[1] = tr[1] and alt is not None
        tr[2].append((utc, lat, lon, alt))
    if not tracks:
        return 0, 0, ""
    when = _iso_utc(first)
    if kml:
        out = [f'<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>\n'
               f'<name>Flight {when}</name>\n<description>Altitudes are pressure altitude.</description>\n',
               '<Style id="own"><LineStyle><color>ffff7f00</color><width>3</width></LineStyle></Style>\n'
               '<Style id="traffic"><LineStyle><color>ff00b0ff</color><width>1.5</width></LineStyle></Style>\n']
    else:
        out = ['<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Sentry Bridge" '
               'xmlns="http://www.topografix.com/GPX/1/1">\n',
               f'<metadata><name>Flight {when}</name><desc>Elevations are pressure altitude.</desc><time>{when}</time>'
               '</metadata>\n']

    def coord(p):
        return f"{p[2]:.6f},{p[1]:.6f},{p[3] * 0.3048 if p[3] is not None else 0.0:.1f}\n"

    for ident, (cs, all_alt, points) in tracks.items():
        name = f"{cs}{' ' if cs else ''}{ident or 'Ownship'}"
        if kml:
            out.append(f"<Placemark><name>{name}</name><styleUrl>#{'traffic' if ident else 'own'}</styleUrl><MultiGeometry>\n")
        else:
            out.append(f"<trk><name>{name}</name>{'<type>traffic</type>' if ident else ''}\n")
        segments = []
        for p in points:
            if not segments or p[0] < segments[-1][-1][0] or p[0] - segments[-1][-1][0] > FLIGHT_GAP_S:
                segments.append([])
            segments[-1].append(p)
        for seg in segments:
            if kml:
                out.append(f"<LineString><altitudeMode>{'absolute' if all_alt else 'clampToGround'}</altitudeMode><coordinates>\n")
                out += [coord(p) for p in seg * (2 if len(seg) == 1 else 1)]   # a LineString needs two coordinates
                out.append("</coordinates></LineString>\n")
            else:
                out.append("<trkseg>\n")
                for utc, lat, lon, alt in seg:
                    ele = f"<ele>{alt * 0.3048:.1f}</ele>" if alt is not None else ""
                    lon = lon - 360 if lon >= 180 else lon   # GPX 1.1 longitude is -180 <= lon < 180
                    out.append(f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}">{ele}<time>{_iso_utc(utc)}</time></trkpt>\n')
                out.append("</trkseg>\n")
        out.append("</MultiGeometry></Placemark>\n" if kml else "</trk>\n")
    out.append("</Document></kml>\n" if kml else "</gpx>\n")
    return len(tracks), first, "".join(out)


def sbs_when(t: float | None = None) -> str:
    """The BaseStation date and time fields, local time."""
    t = time.time() if t is None else t
    return time.strftime("%Y/%m/%d,%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"


# ------------------------------------------------------------------ socket runner

def _parse_dest(s: str) -> tuple[str, int]:
    host, _, port = s.rpartition(":")
    return (host or s), int(port or 4000)


ANNOUNCE_PORT = 63093
ANNOUNCE_TTL_S = 30.0
MAX_APPS = 32                  # announcements noted, not destinations
MAX_SBS_CLIENTS = 8


def local_route(address: str) -> str | None:
    """This machine's address the OS uses to reach address, or None. Sends nothing (a UDP connect
    only selects a route)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((address, 9))
            local = probe.getsockname()[0]
        except OSError:
            return None
    return None if local == "0.0.0.0" else local


def changed_route(sentry_ip: str, bound: str) -> str | None:
    """The new local address that reaches the Sentry when it differs from bound, else None."""
    local = local_route(sentry_ip)
    return local if local and not local.startswith("127.") and local != bound else None


def is_this_device(address: str) -> bool:
    """Loopback or one of this machine's addresses: the OS picks it as the source to reach itself."""
    return address.startswith("127.") or local_route(address) == address


def announce_label(app) -> str:
    """The announced app name as a log label: printable ASCII without backslashes, like the C core."""
    return "".join(c for c in str(app) if " " <= c <= "~" and c != "\\")[:63]


PORT_DIGITS = re.compile(r"[1-9][0-9]{0,4}")


class _Members(list):
    """A JSON object as its (key, value) pairs, in order, so a repeated key stays visible (json.loads keeps the
    last one in a dict)."""


ANNOUNCE_MAX_DEPTH = 32   # objects and arrays; an announcement nests two (C: ANNOUNCE_MAX_DEPTH)


def _json_depth(value) -> int:
    if isinstance(value, _Members):
        return 1 + max((_json_depth(v) for _, v in value), default=0)
    if isinstance(value, list):
        return 1 + max((_json_depth(v) for v in value), default=0)
    return 0


def announce_fields(data: bytes):
    """(GDL90 port value, App value or None) of an EFB announcement, or None when it is not JSON, has no top-level
    "GDL90" object holding a "port", or repeats "GDL90", "App" or "port" (ambiguous). Only the top-level object's
    own keys count, never a key of the same name nested elsewhere. Kept identical to tools/discovery.py and to the
    C core's sb_parse_announce."""
    top = json.loads(data.decode("utf-8", "strict"), object_pairs_hook=_Members)
    if not isinstance(top, _Members) or _json_depth(top) > ANNOUNCE_MAX_DEPTH:
        return None
    gdl = [v for k, v in top if k == "GDL90"]
    app = [v for k, v in top if k == "App"]
    if len(gdl) != 1 or not isinstance(gdl[0], _Members) or len(app) > 1:
        return None
    port = [v for k, v in gdl[0] if k == "port"]
    return (port[0], app[0] if app else None) if len(port) == 1 else None


def parse_announce(data: bytes) -> tuple[str, int | None]:
    """EFB discovery broadcast, e.g. {"App":"ForeFlight","GDL90":{"port":4000}}."""
    try:
        fields = announce_fields(data)
        if fields is None:
            return "", None
        port, app = fields
        # A JSON integer, or a string of its digits: 1-5 digits without a leading zero, as the C core reads it.
        # Not true (int(True) is 1), 4000.5, 4e3, "+4000" or " 4000", which int() would turn into a port.
        if type(port) is int:
            port = str(port)
        if not isinstance(port, str) or not PORT_DIGITS.fullmatch(port):
            return "", None
        port = int(port)
        # The label is the App string only; anything else (absent, a number, an object) is "?", as in C
        return announce_label(app if isinstance(app, str) else "?"), port if port < 65536 else None
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):   # deep nesting: not an EFB
        return "", None


# Receiver HTTP failures: network errors, bad URLs and malformed responses (http.client raises
# HTTPException, not OSError, for a bad status line or a truncated body). None may end a worker thread.
RECEIVER_ERRORS = (OSError, ValueError, http.client.HTTPException)


def enable_public(host: str, timeout: float = 5.0) -> tuple[bool, str]:
    """POST {"publicGDL90": true}, the same request sentry_ctl.py enable sends."""
    req = urllib.request.Request(f"http://{host}/settings/?action=set", data=b'{"publicGDL90":true}',
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with RECEIVER.open(req, timeout=timeout) as r:
            return r.status == 200, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        e.close()  # also a refused redirect: close its response
        return False, f"HTTP {e.code}"
    except RECEIVER_ERRORS as e:
        return False, str(e)


POWER_SAVINGS_WARNING = (
    "WARNING: Sentry Power Savings is ON. It shuts the Sentry off after 30 min without "
    "ForeFlight connected. Disable it in Sentry's web settings; ForeFlight is optional.")


def power_savings_on(settings_json: str) -> bool | None:
    """True/False from the Sentry's settings JSON: the top-level "Power" object's own "powerSavings". None if it
    can't be read or "Power" or "powerSavings" is repeated (ambiguous). Same as sb_power_savings_on on valid JSON
    (on text that is not JSON, the C core may still read a value: O9)."""
    try:
        top = json.loads(settings_json, object_pairs_hook=_Members)
        if not isinstance(top, _Members) or _json_depth(top) > ANNOUNCE_MAX_DEPTH:
            return None
        power = [v for k, v in top if k == "Power"]
        if len(power) != 1 or not isinstance(power[0], _Members):
            return None
        v = [x for k, x in power[0] if k == "powerSavings"]
    except (ValueError, TypeError, RecursionError):
        return None
    return v[0] if len(v) == 1 and isinstance(v[0], bool) else None


def check_power_savings(host: str, log, timeout: float = 3.0) -> bool | None:
    """Read the settings and log a warning if Power Savings is on. Read-only."""
    try:
        with RECEIVER.open(f"http://{host}/settings/?action=get", timeout=timeout) as r:
            on = power_savings_on(r.read().decode("utf-8", "replace"))
    except RECEIVER_ERRORS as e:
        if isinstance(e, urllib.error.HTTPError):
            e.close()  # also a refused redirect: close its response
        log(f"could not read Sentry settings to check Power Savings: {e}")
        return None
    if on:
        log(POWER_SAVINGS_WARNING)
    return on


def write_feeds(bridge: Bridge, now: float, a, clients: list, state: dict, log):
    """After each tick: SBS lines to every client, dropping one that cannot take them at once (slow or gone),
    and aircraft.json rewritten through a temporary file so readers never see half of it."""
    live = sorted(bridge.targets.values(), key=lambda t: t.slot)   # table order, as the C bridge
    if clients:
        when = sbs_when()
        data = "".join(sbs_lines(t, now, bridge.stale_s, when) for t in live).encode()
        for c in list(clients):
            try:
                sent = c.send(data) if data else 0
            except OSError:
                sent = -1
            if sent != len(data):
                c.close()
                clients.remove(c)
                log("SBS client dropped (closed, or not reading fast enough)")
    if a.json:
        aircraft = ",".join(j for j in (target_json(t, now, bridge.stale_s) for t in live) if j)
        messages = bridge.stats.modes_msgs + bridge.stats.uat_msgs
        try:
            # A new file of our own, mode at most 0644: never a symlink or a file another user left
            # there (as the C bridge); os.O_BINARY keeps the newline as written on Windows
            try:
                os.remove(a.json + ".tmp")
            except FileNotFoundError:
                pass
            fd = os.open(a.json + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
            with open(fd, "w", encoding="ascii", newline="\n") as f:
                f.write(f'{{"now":{time.time():.1f},"messages":{messages},"aircraft":[{aircraft}]}}\n')
            os.replace(a.json + ".tmp", a.json)
            state["json_failed"] = False
        except OSError as e:
            try:
                os.remove(a.json + ".tmp")
            except OSError:
                pass
            if not state.get("json_failed"):
                log(f"cannot write {a.json} ({e})")
            state["json_failed"] = True


def run(a) -> int:
    def log(msg):
        print(time.strftime("%H:%M:%S ") + msg, flush=True)

    ref = None
    if a.ref:
        lat, lon = (float(x) for x in a.ref.split(","))
        ref = (lat, lon)
    bridge = Bridge(sentry_ip=a.sentry_ip, ownship_icao=int(a.ownship_icao, 16) if a.ownship_icao else None,
                    ref=ref, stale_s=a.stale, relay=a.relay, log=log)
    dests = [_parse_dest(d) for d in a.dest]
    # An EFB on this device on the input port shares it, as in the GUIs: bind only the address that
    # reaches the Sentry, so its unicast reaches the bridge and loopback output reaches the EFB.
    shared = any(host.startswith("127.") and port == a.listen_port for host, port in dests)
    bind_ip = "0.0.0.0"
    if shared:
        bind_ip = local_route(a.sentry_ip) if a.sentry_ip else None
        if not bind_ip or bind_ip.startswith("127."):
            log(f"ERROR: sharing UDP {a.listen_port} with an EFB on this device needs --sentry-ip of a Sentry on "
                f"another device, reachable from this one (join its WiFi first).")
            return 2
    def open_input(ip):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows: SO_REUSEADDR would let another socket take the port and split its packets
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif ip != "0.0.0.0":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((ip, a.listen_port))
        except OSError:
            sock.close()
            raise
        return sock

    try:
        rx = open_input(bind_ip)
    except OSError as e:
        if shared:
            log(f"ERROR: cannot share UDP port {a.listen_port} ({e}): the EFB holding it does not allow port "
                f"sharing. Close it, or give the EFB another port and use --dest 127.0.0.1:<that port>.")
        else:
            log(f"ERROR: cannot listen on UDP port {a.listen_port} ({e}). Another program is probably "
                f"using it: an EFB app or a second copy of this bridge. Close it and try again.")
        return 2
    if shared:
        log(f"sharing UDP {a.listen_port} with the EFB on this device (bound to {bind_ip})")
    sbs, clients, feed_state = None, [], {}
    if a.sbs:
        sbs = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sbs.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sbs.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # restart while old ones linger
        try:
            sbs.bind((a.sbs_bind, a.sbs))
            sbs.listen(4)
        except OSError as e:
            log(f"ERROR: cannot serve SBS on TCP {a.sbs_bind}:{a.sbs} ({e})")
            sbs.close()
            rx.close()
            return 2
        sbs.setblocking(False)
        log(f"SBS feed on TCP {a.sbs_bind}:{a.sbs}")
    if a.json:
        log(f"aircraft.json: {a.json}")
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rawlog = open(a.log_raw, "a", buffering=1) if a.log_raw else None
    log(f"listening :{a.listen_port} from {a.sentry_ip or 'any'}; sending to {dests}; relay={a.relay}")

    ann = None
    if a.announce_port:
        ann = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ann.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            ann.bind(("0.0.0.0", a.announce_port))
        except OSError as e:
            log(f"note: EFB discovery off, port {a.announce_port} unavailable ({e})")
            ann.close()
            ann = None
    dynamic: dict[tuple[str, int], float] = {}

    def send(frames):
        for d in dests:
            for fr in frames:
                try:
                    tx.sendto(fr, d)
                except OSError as e:
                    log(f"send to {d} failed: {e}")
                    break

    next_tick = time.monotonic() + a.interval
    checked_starts = 0
    http_host = a.sentry_ip if a.http_port == 80 else f"{a.sentry_ip}:{a.http_port}"

    # Sentry web requests run on one worker thread, in order, so a slow or absent web server
    # never pauses traffic forwarding.
    web = queue.Queue()

    def web_worker():
        while True:
            web.get()()

    def auto_enable():
        ok, info = enable_public(http_host)
        log(f"auto-enable: compatibility mode {'requested' if ok else 'FAILED'} ({info})")

    contact = {"ok": None, "pending": False, "last": None, "rx": None}

    def keepalive():
        """Read-only status request; logs only when the result changes."""
        try:
            with RECEIVER.open(f"http://{http_host}/?action=get", timeout=3.0) as r:
                r.read(65536)
                ok, info = True, f"HTTP {r.status}"
        except RECEIVER_ERRORS as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()
            ok, info = False, str(e)
        finally:
            contact["pending"] = False
        if ok != contact["ok"]:
            log(f"keepalive: receiver status {'OK' if ok else 'FAILED'} ({info})")
            contact["ok"] = ok

    threading.Thread(target=web_worker, name="sentry-web", daemon=True).start()
    next_stat = time.monotonic() + a.stats_every
    socks = [rx] + ([ann] if ann else []) + ([sbs] if sbs else [])
    next_route = time.monotonic() + 5
    try:
        while True:
            timeout = max(0.0, next_tick - time.monotonic())
            ready, _, _ = select.select(socks + clients, [], [], timeout)
            now = time.monotonic()
            if rx in ready:
                data, (src, _) = rx.recvfrom(65535)
                if rawlog:
                    rawlog.write(json.dumps({"t": round(time.time(), 4), "src": src, "hex": data.hex()}) + "\n")
                if not a.sentry_ip or src == a.sentry_ip:
                    contact["rx"] = now
                relay = bridge.feed(data, src, now)
                if relay:
                    send(relay)
            if ann is not None and ann in ready:
                data, (src, _) = ann.recvfrom(4096)
                app, port = parse_announce(data)
                key = (src, port)
                # Noted only. Traffic goes to --dest, never to an address that merely announced.
                if (port and src != a.sentry_ip and (key in dynamic or len(dynamic) < MAX_APPS)
                        and not (port == a.listen_port and is_this_device(src))):
                    if key not in dynamic:
                        log(f"app '{app}' announced at {src}:{port}; not sent (pass --dest)")
                    dynamic[key] = time.monotonic()
            if sbs is not None and sbs in ready:
                try:
                    c, _ = sbs.accept()
                except OSError:
                    c = None
                if c is not None and len(clients) < MAX_SBS_CLIENTS:
                    c.setblocking(False)
                    c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 18)   # a whole second of a busy sky
                    clients.append(c)
                    log(f"SBS client connected ({len(clients)} of {MAX_SBS_CLIENTS})")
                elif c is not None:
                    c.close()
                    log(f"SBS client refused: all {MAX_SBS_CLIENTS} connections in use")
            # A client that closed is noticed here, not only when a send to it fails (none while no traffic).
            for c in [c for c in clients if c in ready]:
                try:
                    gone = not c.recv(256)
                except BlockingIOError:
                    gone = False
                except OSError:
                    gone = True
                if gone:
                    c.close()
                    clients.remove(c)
                    log("SBS client disconnected")
            if a.sentry_ip and bridge.stream_starts != checked_starts:
                checked_starts = bridge.stream_starts
                web.put(lambda: check_power_savings(http_host, log))
            if a.auto_enable and bridge.wants_enable(now):
                if not a.sentry_ip:
                    log("--auto-enable needs --sentry-ip")
                else:
                    web.put(auto_enable)
            # One request at a time; a slow receiver delays the next one instead of queueing more.
            if a.sentry_ip and not contact["pending"] and keepalive_due(now, contact["last"], contact["rx"]):
                contact.update(pending=True, last=now)
                # Its own thread: a slow status page must not delay the checks on the web queue.
                threading.Thread(target=keepalive, name="sentry-keepalive", daemon=True).start()
            # A shared input is bound to the address that reached the Sentry at start. While silent, follow
            # a new one (this computer rejoined the Sentry's WiFi), as the GUIs do.
            if shared and now >= next_route and (contact["rx"] is None or now - contact["rx"] >= 5):
                next_route = now + 5
                local = changed_route(a.sentry_ip, bind_ip)
                if local:
                    try:
                        replacement = open_input(local)
                    except OSError as e:
                        log(f"the route to the Sentry changed to {local}, but UDP {a.listen_port} could not be bound there ({e})")
                    else:
                        rx.close()
                        rx = socks[0] = replacement
                        bind_ip = local
                        log(f"the route to the Sentry changed: listening on {local}:{a.listen_port}")
            m = time.monotonic()
            if m >= next_tick:
                for d in [k for k, seen in dynamic.items() if m - seen > ANNOUNCE_TTL_S]:
                    del dynamic[d]
                    log(f"app at {d[0]}:{d[1]} stopped announcing, removed")
                send(bridge.tick(now))
                if sbs is not None or a.json:
                    write_feeds(bridge, now, a, clients, feed_state, log)
                next_tick = m + a.interval
            if m >= next_stat:
                log(bridge.summary() + f" noted={len(dynamic)}")
                next_stat = m + a.stats_every
    except KeyboardInterrupt:
        log("stopped")
    finally:
        if rawlog:
            rawlog.close()
    return 0


DOUBLE_CLICK_BANNER = """Sentry bridge
-------------
1. Join this computer to the Sentry's WiFi (SentryPlus_XXXX).
2. Put your tablet on the same WiFi and pick a GDL90 device in your EFB.
Start it with --dest <efb-ipv4>:4000 --auto-enable. It does not broadcast.
Close this window to stop.
"""


def double_clicked(argv=None) -> bool:
    """A packaged build started with no arguments, e.g. by double-clicking the .exe."""
    return bool(getattr(sys, "frozen", False)) and not (sys.argv[1:] if argv is None else argv)


def main(argv=None) -> int:
    if double_clicked(argv):
        print(DOUBLE_CLICK_BANNER, flush=True)
        argv = ["--auto-enable"]
        try:
            return _main(argv)
        finally:
            try:
                input("\nBridge stopped. Press Enter to close this window.")
            except (EOFError, KeyboardInterrupt):
                pass
    return _main(argv)


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen-port", type=int, default=4000)
    ap.add_argument("--sentry-ip", default="192.168.4.1", help="only accept data from this IP ('' = any)")
    ap.add_argument("--dest", action="append", default=None,
                    help="unicast host:port to send GDL90 to, repeatable (required without --sbs or --json)")
    ap.add_argument("--relay", action="store_true", help="also forward the Sentry's standard frames")
    ap.add_argument("--ownship-icao", help="this aircraft's ICAO hex, filtered from traffic")
    ap.add_argument("--ref", help="fallback reference LAT,LON when the Sentry has no GPS fix")
    ap.add_argument("--stale", type=float, default=15.0, help="stop sending a target after N s without position")
    ap.add_argument("--interval", type=float, default=1.0, help="traffic report interval (s)")
    ap.add_argument("--stats-every", type=float, default=10.0)
    ap.add_argument("--log-raw", help="also record every received datagram to this .jsonl")
    ap.add_argument("--announce-port", type=int, default=ANNOUNCE_PORT,
                    help="note EFB announcements; do not send to them (0 = off)")
    ap.add_argument("--auto-enable", action="store_true",
                    help="re-enable compatibility mode when the Sentry comes up encrypted after a "
                         "stream gap (power cycle / bridge start); never after a mid-stream Disable")
    ap.add_argument("--http-port", type=int, default=80, help="Sentry web port (default 80)")
    ap.add_argument("--sbs", type=int, default=0, metavar="PORT",
                    help="serve traffic as SBS (BaseStation) text on this TCP port, e.g. 30003")
    ap.add_argument("--sbs-bind", default="127.0.0.1", metavar="IP",
                    help="address --sbs listens on (default 127.0.0.1: this computer only)")
    ap.add_argument("--json", metavar="FILE", help="rewrite FILE as a dump1090-style aircraft.json every interval")
    a = ap.parse_args(argv)
    if not 0 < a.listen_port < 65536:
        ap.error("bad --listen-port")
    if not 0 < a.http_port < 65536:
        ap.error("bad --http-port")
    if not 0 <= a.announce_port < 65536:
        ap.error("bad --announce-port")
    if not 0 <= a.sbs < 65536:
        ap.error("bad --sbs")
    try:
        ipaddress.IPv4Address(a.sbs_bind)
    except ValueError:
        ap.error("bad --sbs-bind")
    if a.json is not None and not a.json:
        ap.error("bad --json")
    # A zero or negative interval would resend traffic in a tight loop.
    if not (a.interval > 0 and a.stale > 0 and a.stats_every > 0):
        ap.error("--interval, --stale and --stats-every must be greater than 0")
    if a.ref is not None:
        try:  # the same characters the C CLI accepts: no spaces, underscores, hex, nan or inf
            if not set(a.ref) <= set("0123456789.+-eE,"):
                raise ValueError
            lat, lon = (float(x) for x in a.ref.split(","))
        except ValueError:
            lat = lon = float("nan")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):  # also rejects nan
            ap.error("bad --ref, want LAT,LON")
    if not a.dest and not a.sbs and not a.json:
        ap.error("pass --dest HOST:PORT (unicast). Broadcast is not used.")
    a.dest = a.dest or []
    for dest in a.dest:
        host = dest.rpartition(":")[0] or dest
        try:  # resolve once, as the C CLI does, so a placeholder or typo stops here
            ip = ipaddress.IPv4Address(socket.gethostbyname(host))
        except OSError:
            ap.error(f"cannot resolve --dest {dest}")
        if ip.is_multicast or ip.is_unspecified or int(ip) in (0xFFFFFFFF, 0xC0A804FF):
            ap.error(f"use a unicast address, not {host}")
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
