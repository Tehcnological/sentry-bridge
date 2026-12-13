"""Pass-4 requirement checks for the traffic feeds: SBS-1 BaseStation lines and dump1090-style aircraft.json
(author C).

Requirements: docs/Command-Line.md "Traffic feeds: SBS and aircraft.json" (only aircraft the bridge is reporting,
with the --stale rules; MSG,1 callsign when known, MSG,3 airborne position and altitude or MSG,2 on the ground,
MSG,4 speed, track and vertical rate when known; the example line), core/sbcore.h sb_sbs_lines and
sb_target_json (reported: positioned, not lost, position no older than stale_s; only fields no older than
stale_s; CRLF-terminated lines; bounded output: length written, or 0 with an empty buf when cap is too small),
SPECIFICATION-DECISIONS.md section 4 (15 s output staleness per field, reported at exactly 15 s) and section 6
("older than" exclusive; the latest message is the current state of a field),
docs/Decoder-Spec.md "Identification" (invalid characters and spaces left out), docs/Sentry-Protocol.md (the UAT
call sign field alternates between flight ID and squawk: keep the last flight ID), and dump1090's README-json.md
(flightaware/dump1090: now, messages, hex with "~" for a non-ICAO address, type values, flight, alt_baro, gs,
track, baro_rate, lat, lon, seen_pos, seen; "Keys will be omitted if data is not available").

Expected values: 1090ES messages built from the published field layouts (independent/p4c_formats.py,
adsb_builder.py), CPR positions decoded with independent/cpr_reference.py, UAT fields from uat_builder.py codes
whose meaning dump978 confirms in test_uat_oracle.py. Freshness times are multiples of 0.25 s, exact in binary,
and each time limit is checked with the doubles just below, exactly at and just above it (math.nextafter).
"""
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import harness
import p4c_common as C
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import p4c_formats as F
from independent.uat_builder import Payload, pack, signed11

PAYLOAD = dict(mdb_type=1, qualifier=0, address=0xA66002, lat_raw=F.deg_code(33.5) & 0x7FFFFF,
               lon_raw=F.deg_code(-112.0) & 0xFFFFFF, alt_raw=241, nic=8, airground=0, emitter=1,
               callsign="UAT1", nacp=9)


def one(name, b, now, stale=None):
    """The single reported target's (SBS records, JSON object); fails unless exactly one target writes."""
    outs = C.outputs(name, b, now, stale)
    assert len(outs) == 1, outs
    sbs, js = outs[0]
    return C.sbs_records(sbs), json.loads(js)


class TestFieldStaleness(unittest.TestCase):
    """REQ-P4C-FEED-FIELD-STALE: pressure altitude and the velocity fields (speed, track, vertical rate) each leave
    the feeds once older than 15 s, each on its own clock, while the position stays fresh (present at exactly
    15 s). Pressure altitude last at 8.25 (TC 11 pair), velocity last at 9.0 (TC 19); positions continue
    every 2 s with GNSS height only (TC 20). MSG,4 is written only while a speed, track or vertical rate is
    fresh. Boundary times: the double just below, exactly at and just above 15 s for each clock (math.nextafter).
    (Speed and vertical rate arrive in the same TC 19 message; a later message marking one of them unavailable
    clears it at once, TestFeedLatestMessageIsCurrent.)"""

    ICAO = 0xA60001

    def events(self):
        even, odd = C.pair(self.ICAO, *C.OWN, 5000)
        ev = [(8.0, even), (8.25, odd), (9.0, C.velocity(self.ICAO, 0, 500, 640))]
        for t in range(12, 28, 2):
            even, odd = C.pair(self.ICAO, *C.OWN, 5000, tc=20)
            ev += [(float(t), even), (t + 0.25, odd)]
        return sorted(ev, key=lambda e: e[0])

    ALT_T, VEL_T = 8.25, 9.0
    # now: (altitude, vertical rate, speed and track) present, by the rule "no older than 15 s"
    CHECKS = [(now, (alt, vel, vel)) for now, alt, vel in
              [(C.before(23.25), True, True), (23.25, True, True), (C.after(23.25), False, True),
               (C.before(24.0), False, True), (24.0, False, True), (C.after(24.0), False, False)]]

    def test_each_field_on_its_own_clock(self):
        for name in C.NAMES:
            b, ev, i = C.new(name), self.events(), 0
            for now, (alt, vr, gs) in self.CHECKS:
                while i < len(ev) and ev[i][0] <= now:
                    b.feed(ev[i][1], harness.SENTRY, ev[i][0])
                    i += 1
                b.tick(now)
                recs, js = one(name, b, now)
                case = (name, repr(now))
                self.assertEqual((now - self.ALT_T <= 15.0, now - self.VEL_T <= 15.0), (alt, vr), case)
                self.assertEqual(recs[3][11], "5000" if alt else "", case)
                self.assertEqual(js.get("alt_baro"), 5000 if alt else None, case)
                self.assertEqual("alt_baro" in js, alt, case)
                if vr or gs:
                    f4 = recs[4]
                    self.assertEqual((f4[12], f4[13]), ("500", "90") if gs else ("", ""), case)
                    self.assertEqual(f4[16], "640" if vr else "", case)
                else:
                    self.assertNotIn(4, recs, case)
                self.assertEqual(("gs" in js, "track" in js, "baro_rate" in js), (gs, gs, vr), case)
                if gs:
                    self.assertAlmostEqual(js["gs"], 500, delta=0.05, msg=case)
                    self.assertAlmostEqual(js["track"], 90, delta=0.05, msg=case)
                if vr:
                    self.assertEqual(js["baro_rate"], 640, case)
                self.assertIn("lat", js, case)


class TestFeedLatestMessageIsCurrent(unittest.TestCase):
    """REQ-P4C-LATEST-STATE (SPECIFICATION-DECISIONS.md section 6 item 3): a message that marks a field unavailable
    clears the earlier, still fresh value at once; the other fields stay. 1090ES: TC 19 with vertical rate field 0
    after one with a rate; TC 19 with both velocity fields 0 after one with a speed; a TC 11 position pair with
    altitude field 0 after one with an altitude. UAT: the same state vector with altitude code 0, with both
    velocity magnitudes 0, or with vertical rate magnitude 0 (docs/Decoder-Spec.md UAT fields). Checked 0.5 s
    after the clearing message, in SBS (MSG,3 field 12, MSG,4 fields 13, 14 and 17) and JSON (keys omitted)."""

    def check(self, name, first, clearing, gone, want):
        b = C.new(name)
        C.feed(b, first, 10.0)
        C.feed(b, clearing, 11.0)
        b.tick(11.75)
        recs, js = one(name, b, 11.75)
        sbs = {"alt": recs[3][11], "gs": recs.get(4, [""] * 22)[12], "trk": recs.get(4, [""] * 22)[13],
               "vr": recs.get(4, [""] * 22)[16]}
        keys = {"alt": "alt_baro", "gs": "gs", "trk": "track", "vr": "baro_rate"}
        for field, value in want.items():
            case = (name, gone, field)
            if field in gone:
                self.assertEqual(sbs[field], "", case)
                self.assertNotIn(keys[field], js, case)
            else:
                self.assertEqual(sbs[field], value[0], case)
                self.assertAlmostEqual(js[keys[field]], value[1], delta=0.05, msg=case)

    BASE_1090 = {"alt": ("5000", 5000), "gs": ("500", 500), "trk": ("90", 90), "vr": ("640", 640)}
    UAT_KW = dict(vel_a=signed11(300), vel_b=signed11(400), vv_raw=0x400 | 3)   # N 300, E 400 kt, up 128 fpm
    BASE_UAT = {"alt": ("5000", 5000), "gs": ("500", 500),
                "trk": (str(round(math.degrees(math.atan2(400, 300)))), math.degrees(math.atan2(400, 300))),
                "vr": ("128", 128)}
    UAT_CLEAR = {"alt": {"alt_raw": 0}, "velocity": {"vel_a": 0, "vel_b": 0}, "vr": {"vv_raw": 0x400}}

    def run_1090(self, clearing, gone):
        icao = 0xA66001
        base = C.pair(icao, *C.OWN, 5000) + [C.velocity(icao, 0, 500, 640)]
        msgs = {"vr": [C.velocity(icao, 0, 500, None)], "velocity": [C.velocity(icao, None, None, 640)],
                "alt": C.pair_without_altitude(icao, *C.OWN)}
        for name in C.NAMES:
            self.check(name, base, msgs[clearing], gone, self.BASE_1090)

    def run_uat(self, clearing, gone, want=None):
        change = self.UAT_CLEAR[clearing]
        second = pack(Payload(**dict(PAYLOAD, **dict(self.UAT_KW, **change))))
        o, = harness.dump978([second])          # the oracle confirms what the clearing message marks unavailable
        self.assertEqual({"alt": o["altitude_type"], "velocity": o["speed_valid"] + o["track_type"],
                          "vr": o["vert_rate"]}[clearing], 0, clearing)
        for name in C.NAMES:
            self.check(name, [C.uat(0xA66002, *C.OWN, **self.UAT_KW)],
                       [C.uat(0xA66002, *C.OWN, **dict(self.UAT_KW, **change))], gone, want or self.BASE_UAT)

    def test_cleared_at_once(self):
        self.run_1090("vr", {"vr"})
        self.run_1090("alt", {"alt"})
        self.run_uat("vr", {"vr"})
        self.run_uat("velocity", {"gs"}, {k: v for k, v in self.BASE_UAT.items() if k != "trk"})

    def test_1090_velocity_unavailable(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6, item 3).
        # SUSPECTED DEFECT: SPECIFICATION-DECISIONS.md section 6 item 3 (latest message is the current state).
        # A TC 19 subtype 1 message with both velocity fields 0 ("no velocity information", docs/Decoder-Spec.md:
        # speed and track only when both are non-zero) after one with 500 kt / 90 deg: expected no speed or track
        # (SBS MSG,4 fields 13-14 empty, no "gs"/"track"); observed "500" / "90" kept (both bridges), while the same
        # message's vertical rate is taken.
        self.run_1090("velocity", {"gs", "trk"})

    def test_uat_altitude_unavailable(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6, item 3).
        # SUSPECTED DEFECT: section 6 item 3. A UAT state vector with altitude code 0 (no altitude; dump978:
        # altitude_type 0) after one with 5000 ft: expected no altitude (MSG,3 field 12 empty, no "alt_baro");
        # observed 5000 kept (both bridges). The 1090ES equivalent (altitude field 0) clears it.
        self.run_uat("alt", {"alt"})

    def test_uat_velocity_unavailable_track(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6, item 3).
        # SUSPECTED DEFECT: section 6 item 3. A UAT state vector with both velocity magnitudes 0 (dump978:
        # speed_valid 0, track_type 0) after one with 300 kt N / 400 kt E: the speed is cleared but the track is
        # not: expected no track (MSG,4 field 14 empty, no "track"); observed 53 / 53.1 kept (both bridges).
        self.run_uat("velocity", {"gs", "trk"})


class TestReportedTargets(unittest.TestCase):
    """REQ-P4C-FEED-REPORTED: the feeds carry only aircraft the bridge is reporting. Boundaries: last position
    just under, exactly and just over stale_s old (written, written, nothing written, neither SBS nor JSON), for
    the default 15 s and a configured 5 s; the stale_s argument of the feed functions itself on a position exactly
    10 s old (stale_s just above 10, exactly 10: written; just below 10: nothing); a target with an
    identification but no position; a lost target (a position implying over 900 kt)."""

    def test_position_age(self):
        for stale in (15.0, 5.0):
            for now, written in C.around(10.25 + stale):
                for name in C.NAMES:
                    b = C.new(name, stale_s=stale)
                    C.feed(b, C.pair(0xA60002, *C.OWN), 10.0)          # position at 10.25
                    b.tick(now)
                    self.assertEqual(bool(C.outputs(name, b, now)), written, (name, stale, repr(now)))

    def test_stale_argument(self):
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, C.pair(0xA60003, *C.OWN), 10.0)
            b.tick(20.25)
            self.assertTrue(C.outputs(name, b, 20.25, stale=C.after(10.0)), name)
            self.assertTrue(C.outputs(name, b, 20.25, stale=10.0), name)
            self.assertEqual(C.outputs(name, b, 20.25, stale=C.before(10.0)), [], name)

    def test_no_position(self):
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, [C.ident(0xA60004, F.chars("NOPOS1  "))], 10.0)
            b.tick(10.5)
            self.assertEqual(C.outputs(name, b, 10.5), [], name)
            if name == "python":
                self.assertEqual(len(b.targets), 1)            # tracked, so the empty output is a decision
            C.feed(b, C.pair(0xA60004, *C.OWN), 11.0)
            b.tick(11.5)
            self.assertEqual(len(C.outputs(name, b, 11.5)), 1, name)

    def test_lost_target(self):
        for jump_at, written in ((10.75, False), (90.0, True)):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, C.pair(0xA60005, *C.OWN), 10.0)
                # 30 NM north: 0.5 s after the last position implies over 200,000 kt; 79.75 s later it is new
                C.feed(b, C.pair(0xA60005, *F.offset(C.OWN, 0.0, 30.0)), jump_at)
                b.tick(jump_at + 0.5)
                self.assertEqual(bool(C.outputs(name, b, jump_at + 0.5)), written, (name, jump_at))


class TestSbsLineFormat(unittest.TestCase):
    """REQ-P4C-SBS-FORMAT: SBS-1 lines are CRLF-terminated, 22 comma-separated fields; fields 3, 4 and 6 (session,
    aircraft and flight IDs) "1" and fields 7-10 the given date and time, as in the documented example
    "MSG,3,1,1,A12345,1,2026/12/08,14:03:22.120,..."; field 5 the address as six upper-case hex digits (leading
    zeros kept); latitude and longitude with 5 decimals as in the example, rounded (not truncated) from the
    CPR-decoded position, negative values with a minus sign; altitude, ground speed, track and vertical rate
    as integers (track 0 for due north, not 360; negative vertical rate signed)."""

    CASES = [((33.5, -112.0), 0x00A1B2, (500, 0, -1280), ("500", "0", "-1280")),
             ((-33.94612, 151.17722), 0xA60006, (-500, 0, 64), ("500", "180", "64")),
             ((51.47063, -0.45694), 0x0000F1, (0, -500, None), ("500", "270", "")),
             ((-0.01234, -0.04567), 0x3C6DD1, (0, 500, 0), ("500", "90", "0"))]

    def test_lines(self):
        for (lat, lon), icao, (north, east, vr), want4 in self.CASES:
            yz0, xz0 = adsb.cpr_airborne(lat, lon, 0)
            yz1, xz1 = adsb.cpr_airborne(lat, lon, 1)
            plat, plon = cpr.global_airborne(yz0, xz0, yz1, xz1, True)
            for v in (plat, plon):
                frac = abs(v) * 1e5 % 1
                self.assertGreater(abs(frac - 0.5), 1e-6, "case too close to a rounding tie")
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, C.pair(icao, lat, lon, 4475) + [C.velocity(icao, north, east, vr)], 10.0)
                b.tick(11.0)
                (sbs, _), = C.outputs(name, b, 11.0)
                recs = C.sbs_records(sbs)
                case = (name, icao)
                self.assertEqual(sorted(recs), [3, 4], case)
                for kind, f in recs.items():
                    self.assertEqual(len(f), 22, case)
                    self.assertEqual((f[0], f[2], f[3], f[4], f[5]), ("MSG", "1", "1", f"{icao:06X}", "1"), case)
                    self.assertEqual(",".join(f[6:10]), WHEN2, case)
                f3 = recs[3]
                self.assertEqual((f3[11], f3[14], f3[15]), ("4475", f"{plat:.5f}", f"{plon:.5f}"), case)
                f4 = recs[4]
                self.assertEqual((f4[12], f4[13], f4[16]), want4, case)


WHEN2 = ",".join(C.WHEN.split(",") * 2)


class TestCallsignCleaning(unittest.TestCase):
    """REQ-P4C-FEED-CALLSIGN: the 1090ES call sign keeps the valid characters in order and leaves out invalid
    6-bit values and spaces (docs/Decoder-Spec.md "Identification"); a call sign with no valid character is no
    call sign: no MSG,1 line (sbcore.h "MSG,1 when there is a callsign") and no "flight" key (README-json: keys
    omitted when not available). UAT: the call sign field alternates between flight ID and squawk
    (docs/Sentry-Protocol.md; DO-282B call sign ID flag, docs/Decoder-Spec.md bit 214): the feeds keep the last
    flight ID and never show a squawk as a call sign."""

    CASES = [(F.chars("N1 23AB "), "N123AB"), (F.chars("ABCD1234"), "ABCD1234"),
             ([14, 0, 49, 27, 50, 63, 32, 32], "N12"), (F.chars("        "), None), ([0, 59, 32, 47, 0, 0, 0, 0], None)]

    def test_1090(self):
        for k, (codes, want) in enumerate(self.CASES):
            icao = 0xA61000 + k
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, [C.ident(icao, codes)] + C.pair(icao, *C.OWN), 10.0)
                b.tick(11.0)
                recs, js = one(name, b, 11.0)
                case = (name, codes)
                if want is None:
                    self.assertNotIn(1, recs, case)
                    self.assertNotIn("flight", js, case)
                else:
                    self.assertEqual(recs[1][10], want, case)
                    self.assertEqual(js.get("flight", "").rstrip(" "), want, case)

    def test_uat_flight_id_and_squawk(self):
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, [C.uat(0xA62001, *C.OWN, callsign="N123AB"), C.uat(0xA62001, *C.OWN, callsign="1200",
                                                                          flight_id=False)], 10.0)
            b.tick(11.0)
            recs, js = one(name, b, 11.0)
            self.assertEqual((recs[1][10], js.get("flight", "").rstrip(" ")), ("N123AB", "N123AB"), name)
            b = C.new(name)
            C.feed(b, [C.uat(0xA62002, *C.OWN, callsign="4321", flight_id=False)], 10.0)
            b.tick(11.0)
            recs, js = one(name, b, 11.0)
            self.assertNotIn(1, recs, name)
            self.assertNotIn("flight", js, name)


class TestJsonFields(unittest.TestCase):
    """REQ-P4C-JSON-FIELDS: README-json: "hex" six hex digits (lower case as dump1090 writes it, leading zeros
    kept), "~" first for a non-ICAO address; "type" per source: DF17 adsb_icao, DF18 CF 0 (non-transponder with ICAO
    address) adsb_icao_nt, DF18 CF 1 (non-ICAO address) adsb_other, DF18 CF 2 with IMF 0 (fine TIS-B, ICAO address)
    tisb_icao. DF18 control field values from DO-260B as in test_p4_modes_typecodes. Values: alt_baro, gs, track,
    baro_rate, lat and lon as decoded independently."""

    def run_one(self, name, icao, df, ca):
        b = C.new(name)
        C.feed(b, C.pair(icao, 33.5, -112.0, 7025, df=df, ca=ca), 10.0)
        b.tick(11.0)
        outs = C.outputs(name, b, 11.0)
        return json.loads(outs[0][1]) if outs else None

    def check_types(self, cases):
        for icao, df, ca, mark, want in cases:
            for name in C.NAMES:
                js = self.run_one(name, icao, df, ca)
                case = (name, df, ca)
                self.assertIsNotNone(js, case)
                self.assertEqual(js["hex"], mark + f"{icao:06x}", case)
                self.assertEqual(js["type"], want, case)
                self.assertEqual(js["alt_baro"], 7025, case)

    def test_hex_and_type(self):
        self.check_types(((0x00A1B2, 17, 5, "", "adsb_icao"), (0x0A6301, 18, 1, "~", "adsb_other"),
                          (0xA63002, 18, 2, "", "tisb_icao")))

    def test_df18_cf0_is_non_transponder(self):
        """DF18 CF 0: an ADS-B emitter without a transponder, with an ICAO address.
        Changed after the closure phase (open item O7, decided): dump1090's README-json gives "adsb_icao_nt" for
        DF18 CF 0 (DO-260B 2.2.3.1); docs/Command-Line.md now documents "adsb_icao" for it (the type follows the
        GDL90 address type), and this checks the documented value instead of being an expected failure."""
        self.check_types(((0xA63000, 18, 0, "", "adsb_icao"),))

    def test_values(self):
        lat, lon = 40.1, -100.037
        yz0, xz0 = adsb.cpr_airborne(lat, lon, 0)
        yz1, xz1 = adsb.cpr_airborne(lat, lon, 1)
        plat, plon = cpr.global_airborne(yz0, xz0, yz1, xz1, True)
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, C.pair(0xA63010, lat, lon, -1000) + [C.velocity(0xA63010, -300, -400, -64)], 10.0)
            b.tick(11.0)
            recs, js = one(name, b, 11.0)
            self.assertEqual((js["alt_baro"], js["baro_rate"]), (-1000, -64), name)
            self.assertAlmostEqual(js["gs"], 500, delta=0.05, msg=name)
            self.assertAlmostEqual(js["track"], math.degrees(math.atan2(-400, -300)) % 360, delta=0.05, msg=name)
            self.assertAlmostEqual(js["lat"], plat, delta=5e-6, msg=name)
            self.assertAlmostEqual(js["lon"], plon, delta=5e-6, msg=name)
            self.assertEqual(recs[3][11], "-1000", name)
            self.assertAlmostEqual(js["seen_pos"], 0.75, delta=0.051, msg=name)  # odd position at 10.25
            self.assertAlmostEqual(js["seen"], 0.5, delta=0.051, msg=name)       # velocity at 10.5


class TestSbsTrackAlone(unittest.TestCase):
    """Added after the closure phase (a behaviour found reachable through the public interface and untested).
    Evidence: documented requirement. docs/Command-Line.md: "an MSG,4 line (speed, track and vertical rate, when
    known)". sb_sbs_lines takes any sb_target (core/sbcore.h); an airborne target whose only known motion field
    is a one-digit true track gets an MSG,4 line with that track, ground speed and vertical rate empty."""

    def test_one_digit_track_alone(self):
        import ctypes
        from test_p4_table import Target
        lib = harness.lib()
        now = 100.0
        t = Target(used=1, has_pos=1, airborne=1, icao=0xA64002, lat=33.5, lon=-112.0, pos_t=now, last_seen=now,
                   has_trk=1, track_type=1, track_deg=6.0, trk_t=now)
        buf = ctypes.create_string_buffer(4096)
        n = lib.sb_sbs_lines(ctypes.addressof(t), now, 15.0, C.WHEN.encode(), buf, 4096)
        recs = C.sbs_records(buf.value.decode())
        self.assertEqual(n, len(buf.value))
        self.assertEqual((recs[4][12], recs[4][13], recs[4][16]), ("", "6", ""))


class TestFeedBufferCapacity(unittest.TestCase):
    """REQ-P4C-FEED-BUFFER (C core): sb_sbs_lines and sb_target_json return the length written, NUL-terminated,
    or 0 with an empty buf when cap is too small, and never write at or beyond cap. Every cap from 0 to the full
    length + 2, with all fields present (MSG,1, MSG,3, MSG,4)."""

    def test_every_cap(self):
        b = harness.c_bridge()
        icao = 0xA64001
        C.feed(b, [C.ident(icao, F.chars("CAPTEST1"))] + C.pair(icao, *C.OWN) + [C.velocity(icao, 100, 0, 640)], 10.0)
        b.tick(11.0)
        lib = b.lib
        for slot in range(1024):
            t = lib.sb_target_at(b.buf, slot)
            if C.with_sentinel(4096, lambda r, n: lib.sb_target_json(t, 11.0, 15.0, r, n))[0]:
                break
        fns = {"sbs": lambda r, n: lib.sb_sbs_lines(t, 11.0, 15.0, C.WHEN.encode(), r, n),
               "json": lambda r, n: lib.sb_target_json(t, 11.0, 15.0, r, n)}
        for kind, fn in fns.items():
            full_len, raw = C.with_sentinel(4096, fn)
            full = raw[:full_len]
            self.assertEqual(raw[full_len], 0, kind)
            self.assertGreater(full_len, 40, kind)
            for cap in range(0, full_len + 3):
                rc, raw = C.with_sentinel(cap, fn)
                self.assertEqual(raw[cap:], b"\xAA" * 16, (kind, cap))
                if cap >= full_len + 1:
                    self.assertEqual((rc, raw[:full_len + 1]), (full_len, full + b"\0"), (kind, cap))
                else:
                    self.assertEqual(rc, 0, (kind, cap))
                    if cap:
                        self.assertEqual(raw[0], 0, (kind, cap))


class TestCommandLineFeeds(unittest.TestCase):
    """REQ-P4C-CLI-FEEDS: docs/Command-Line.md: --json FILE rewrites FILE every interval in the shape of dump1090's
    aircraft.json ("now", "messages" and an "aircraft" list); --sbs PORT serves the SBS lines over TCP on
    127.0.0.1; neither needs --dest. README-json: "now" is Unix time in seconds; "messages" the number of Mode S
    messages processed (at least the 4 sent here). Native build and bridge.py, from UDP datagrams on localhost."""

    ICAO = 0xA65001

    @staticmethod
    def free_port(kind):
        s = socket.socket(socket.AF_INET, kind)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def run_cli(self, argv0):
        udp, tcp = self.free_port(socket.SOCK_DGRAM), self.free_port(socket.SOCK_STREAM)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "aircraft.json")
            args = argv0 + ["--listen-port", str(udp), "--sentry-ip", "127.0.0.1", "--json", path, "--sbs", str(tcp),
                            "--announce-port", "0", "--stats-every", "100"]
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    cwd=str(harness.ROOT))
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                client = None
                for _ in range(50):
                    try:
                        client = socket.create_connection(("127.0.0.1", tcp), timeout=0.2)
                        break
                    except OSError:
                        time.sleep(0.1)
                self.assertIsNotNone(client, argv0)
                client.settimeout(0.2)
                datagrams = [C.ident(self.ICAO, F.chars("CLI1    "))] + C.pair(self.ICAO, *C.OWN, 6000) + \
                    [C.velocity(self.ICAO, 0, 300, 128)]
                for d in datagrams:
                    sock.sendto(d, ("127.0.0.1", udp))
                    time.sleep(0.05)
                sock.close()
                sent_at = time.time()
                text, deadline = b"", time.time() + 4
                while time.time() < deadline:
                    try:
                        chunk = client.recv(65536)
                        if not chunk:
                            break
                        text += chunk
                    except socket.timeout:
                        pass
                client.close()
                doc = json.loads(Path(path).read_text())
                return doc, text.decode(), sent_at
            finally:
                proc.terminate()
                proc.wait(5)

    def check(self, argv0):
        doc, sbs, sent_at = self.run_cli(argv0)
        self.assertLessEqual(abs(doc["now"] - time.time()), 6, (argv0, doc["now"]))
        self.assertIsInstance(doc["messages"], int)
        self.assertGreaterEqual(doc["messages"], 4, argv0)
        ac, = [a for a in doc["aircraft"] if a["hex"] == f"{self.ICAO:06x}"]
        self.assertEqual((ac["flight"].rstrip(" "), ac["alt_baro"], ac["baro_rate"]), ("CLI1", 6000, 128), argv0)
        self.assertAlmostEqual(ac["gs"], 300, delta=0.05)
        self.assertAlmostEqual(ac["track"], 90, delta=0.05)
        self.assertAlmostEqual(ac["lat"], C.OWN[0], delta=1e-4)
        self.assertTrue(0 <= ac["seen"] <= ac["seen_pos"] < 15, (argv0, ac))
        lines = [ln for ln in sbs.split("\r\n") if f",{self.ICAO:06X}," in ln]
        self.assertTrue(sbs.endswith("\r\n"), argv0)
        kinds = {ln.split(",")[1] for ln in lines}
        self.assertEqual(kinds, {"1", "3", "4"}, (argv0, sbs))
        self.assertIn(",CLI1,", [ln for ln in lines if ln.startswith("MSG,1,")][0])

    def test_native(self):
        self.check([os.environ["SENTRY_BRIDGE_BIN"]])

    def test_python(self):
        self.check([sys.executable, str(next(p for p in (harness.ROOT / "bridge.py", harness.ROOT / "bridge.pyc") if p.exists()))])


if __name__ == "__main__":
    unittest.main()
