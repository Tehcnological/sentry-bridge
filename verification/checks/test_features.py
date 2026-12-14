"""Requirement checks for the features around the protocol core: traffic callouts, the flight log and its
GPX/KML export, the range plot, the SBS and JSON feeds.

No specification defines these; the requirements are the user documentation (docs/GUI-Controls.md) and the
API contracts in core/sbcore.h, cited per test. Expected values are computed here, independently of both
implementations: distances and bearings with the haversine formula below, times with Python's datetime,
unit conversions from their definitions. Both bridges (Python reference and C core) are driven end to end
through Sentry datagrams built from the ICD.
"""
import datetime
import json
import math
import re
import unittest
import xml.etree.ElementTree as ET

import harness
from independent import adsb_builder as adsb
from independent import gdl90_reader as icd
from independent.uat_builder import Payload, pack, signed11

OWN = (33.5, -112.0)
EARTH_NM = 3440.065   # mean Earth radius in NM; distances below are checked to 0.05 NM


def dist_nm(a, b):
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_NM * math.asin(math.sqrt(h))


def bearing_deg(a, b):
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                   math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) % 360


def offset(origin, bearing, nm):
    """The point nm from origin on the given true bearing (spherical, as dist_nm)."""
    d, b = nm / EARTH_NM, math.radians(bearing)
    p1, l1 = math.radians(origin[0]), math.radians(origin[1])
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def ownship(lat=OWN[0], lon=OWN[1], alt_ft=5000, track=0.0, nic=8, nacp=9, track_valid=True):
    """A Sentry ownship report (ICD 3.4, the Traffic Report layout with ID 10), framed per ICD 2.2."""
    def s24(deg):
        return round(deg / (180 / (1 << 23))) & 0xFFFFFF
    m = bytearray(28)
    m[0] = 10
    m[2:5] = (0xABCDEF).to_bytes(3, "big")
    m[5:8], m[8:11] = s24(lat).to_bytes(3, "big"), s24(lon).to_bytes(3, "big")
    alt = (alt_ft + 1000) // 25
    misc = 0x8 | (1 if track_valid else 0)          # airborne; tt = 1 true track, 0 not valid
    m[11], m[12] = alt >> 4, (alt & 0xF) << 4 | misc
    m[13] = nic << 4 | nacp
    m[17] = round(track * 256 / 360) & 0xFF
    m[19:27] = b"OWN     "
    return icd.stuff(bytes(m))


def modes_pair(icao, lat, lon, feet, df=17, ca=5):
    return [harness.sentry_modes_datagram(adsb.df17(icao, adsb.airborne_position_me(lat, lon, feet, odd), ca=ca, df=df))
            for odd in (0, 1)]


def uat_datagram(address, lat, lon, qualifier=0, alt_raw=241, **kw):
    fields = dict(mdb_type=1, qualifier=qualifier, address=address, lat_raw=round(lat * (1 << 24) / 360) & 0x7FFFFF,
                  lon_raw=round(lon * (1 << 24) / 360) & 0xFFFFFF, alt_raw=alt_raw, nic=8, airground=0,
                  vel_a=signed11(100), vel_b=signed11(0), vv_raw=0, emitter=1, callsign="UAT1", nacp=9)
    fields.update(kw)
    return harness.sentry_uat_datagram(pack(Payload(**fields)))


def bridges(**kw):
    return harness.both_bridges(**kw).items()


def feed_all(b, datagrams, t0):
    for i, d in enumerate(datagrams):
        b.feed(d, harness.SENTRY, t0 + 0.01 * i)


# ------------------------------------------------------------------ ownship policy
class TestOwnshipPolicy(unittest.TestCase):
    """SPECIFICATION-DECISIONS.md section 2. Availability, ICD 3.4: an invalid fix has latitude, longitude and
    NIC all ZERO. Integrity and accuracy, ICD Table 10: 0 unknown, 12-15 unused (unknown). Per use: CPR reference
    and range plot NIC 1-11; flight log any available position; callouts NIC and NACp 5 or better (the ICD's MFD
    recommendation calls 4 or lower degraded)."""

    def test_reference_needs_known_integrity(self):
        """Changed in the closure phase (open item O2): one message is no longer placed against any reference, so
        an even/odd pair 25 NM away places the target in every case, and the range plot, measured from the
        reference, shows whether ownship was used as one."""
        tgt = offset(OWN, 0.0, 25.0)
        for nic, used in ((0, False), (1, True), (11, True), (12, False), (15, False)):
            for name, b in bridges():
                feed_all(b, [ownship(nic=nic, nacp=9)] + modes_pair(0xA55555, *tgt, 7000), 10.0)
                rs = harness.reports(b.tick(10.5))
                self.assertEqual(len(rs), 1, (name, nic))
                self.assertLess(dist_nm((rs[0].lat, rs[0].lon), tgt), 0.01, (name, nic))
                plot = b.range_nm() if callable(b.range_nm) else b.range_nm   # C wrapper: a method
                self.assertAlmostEqual(max(plot[0]), 25.0 if used else 0.0, delta=0.05, msg=(name, nic))

    def test_any_available_position_is_logged(self):
        for nic, nacp, logged in ((0, 0, True), (0, 9, True), (13, 14, True), (8, 9, True)):
            for name, b in bridges():
                feed_all(b, [ownship(nic=nic, nacp=nacp)], 10.0)
                self.assertEqual(b.flight_points(10.5, 1765432100).startswith("O,1765432100,"), logged, (name, nic, nacp))

    def test_invalid_fix_is_unavailable_and_replaces_the_last_one(self):
        invalid = ownship(lat=0.0, lon=0.0, nic=0, nacp=0)
        for name, b in bridges():
            feed_all(b, [invalid], 10.0)
            self.assertEqual(b.flight_points(10.5, 1765432100), "", name)
            feed_all(b, [ownship()], 11.0)
            self.assertTrue(b.flight_points(11.5, 1765432101), name)
            feed_all(b, [invalid], 12.0)          # one second later, the fix is gone
            self.assertEqual(b.flight_points(12.5, 1765432102), "", name)

    def test_callouts_need_integrity_and_accuracy_of_5(self):
        for nic, nacp, said in ((5, 5, True), (11, 11, True), (4, 11, False), (11, 4, False), (0, 9, False),
                                (9, 0, False), (14, 9, False), (9, 13, False)):
            for name, b in bridges():
                text, _ = TestCallouts.run_case(self, b, own=ownship(nic=nic, nacp=nacp))
                self.assertEqual(bool(text), said, (name, nic, nacp, text))


# ------------------------------------------------------------------ traffic callouts
class TestCallouts(unittest.TestCase):
    """docs/GUI-Controls.md "Traffic callouts" and core/sbcore.h sb_callouts: within 2 NM and 1000 ft, once per
    approach, "Traffic, 2 o'clock, 1.5 miles, 500 feet above"; needs ownship's fix, altitude and track; ground
    traffic and aircraft without an altitude are not called out."""

    def run_case(self, b, target_feet=5500, bearing=90.0, nm=1.5, own=None, extra=(), now=10.0):
        tgt = offset(OWN, bearing, nm)
        feed_all(b, [own if own is not None else ownship()] + modes_pair(0xA11111, *tgt, target_feet) + list(extra), now)
        b.tick(now + 0.5)
        return b.callouts(now + 0.5), tgt

    def test_text_clock_distance_and_height(self):
        cases = [(90.0, 1.5, 5500), (0.0, 1.0, 4500), (215.0, 1.8, 5000), (300.0, 0.6, 5900), (180.0, 1.2, 4300)]
        for name, _ in bridges():
            for bearing, nm, feet in cases:
                b = dict(bridges())[name]
                text, tgt = self.run_case(b, feet, bearing, nm)
                clock = round(bearing_deg(OWN, tgt) / 30) % 12 or 12
                d = dist_nm(OWN, tgt)
                h = round((feet - 5000) / 100) * 100
                height = "same altitude" if h == 0 else f"{abs(h)} feet {'above' if h > 0 else 'below'}"
                m = re.fullmatch(r"Traffic, (\d+) o'clock, (\d+\.\d) miles, (.+)\n", text)
                self.assertIsNotNone(m, (name, bearing, text))
                self.assertEqual(int(m.group(1)), clock, (name, bearing))
                self.assertAlmostEqual(float(m.group(2)), d, delta=0.051, msg=(name, bearing))
                self.assertEqual(m.group(3), height, (name, bearing))

    def test_clock_is_relative_to_ownship_track(self):
        for name, b in bridges():
            text, tgt = self.run_case(b, bearing=90.0, own=ownship(track=90.0))
            self.assertTrue(text.startswith("Traffic, 12 o'clock"), (name, text))

    def test_once_per_approach_then_again_after_clearing(self):
        for name, b in bridges():
            text, _ = self.run_case(b)
            self.assertTrue(text, name)
            self.assertEqual(b.callouts(10.6), "", name)              # once
            far = offset(OWN, 90.0, 3.5)                               # past the 3 NM clearing distance
            feed_all(b, [ownship()] + modes_pair(0xA11111, *far, 5500), 12.0)
            b.tick(12.5)
            self.assertEqual(b.callouts(12.5), "", name)
            near = offset(OWN, 90.0, 1.5)
            feed_all(b, [ownship()] + modes_pair(0xA11111, *near, 5500), 14.0)
            b.tick(14.5)
            self.assertTrue(b.callouts(14.5).startswith("Traffic, 3 o'clock"), name)

    def test_not_called(self):
        for name in ("python", "c"):
            def fresh():
                return harness.both_bridges()[name]
            # outside 2 NM or 1000 ft
            self.assertEqual(self.run_case(fresh(), nm=2.3)[0], "", name)
            self.assertEqual(self.run_case(fresh(), target_feet=6200)[0], "", name)
            # no ownship track (ICD misc tt = 0)
            self.assertEqual(self.run_case(fresh(), own=ownship(track_valid=False))[0], "", name)
            # target without an altitude (altitude field 0: no altitude)
            b = fresh()
            tgt = offset(OWN, 90.0, 1.5)
            noalt = []
            for odd in (0, 1):
                me = bytearray(adsb.airborne_position_me(*tgt, 5500, odd))
                me[1], me[2] = 0, me[2] & 0x0F   # 12-bit altitude field (ME bits 9-20) zero: not available
                noalt.append(harness.sentry_modes_datagram(adsb.df17(0xA22222, bytes(me))))
            feed_all(b, [ownship()] + noalt, 10.0)
            reps = [r for r in harness.reports(b.tick(10.5)) if r.address == 0xA22222]
            self.assertEqual(len(reps), 1, name)            # reported, without altitude
            self.assertEqual(reps[0].alt_code, 0xFFF, name)
            self.assertEqual(b.callouts(10.5), "", name)
            # ground traffic, even with an altitude (UAT A/G state 2: on ground)
            b = fresh()
            tgt = offset(OWN, 90.0, 1.5)
            feed_all(b, [ownship(), uat_datagram(0xA33334, *tgt, alt_raw=241, airground=2)], 10.0)
            reps = [r for r in harness.reports(b.tick(10.5)) if r.address == 0xA33334]
            self.assertEqual((len(reps), reps[0].airborne if reps else None), (1, False), name)
            self.assertEqual(b.callouts(10.5), "", name)
            # an altitude that has gone stale: pressure altitude last heard at 3.5 NM; then 20 s of positions with
            # GNSS height only (type code 20, no pressure altitude) while it closes to 1.5 NM (360 kt)
            b = fresh()
            feed_all(b, [ownship()] + modes_pair(0xA33335, *offset(OWN, 90.0, 3.5), 5500), 10.0)
            b.tick(10.5)
            self.assertEqual(b.callouts(10.5), "", name)
            for k in range(0, 21, 2):
                noalt = []
                for odd in (0, 1):
                    me = adsb.airborne_position_me(*offset(OWN, 90.0, 3.5 - 2.0 * k / 20), 5500, odd, tc=20)
                    noalt.append(harness.sentry_modes_datagram(adsb.df17(0xA33335, me)))
                feed_all(b, [ownship()] + noalt, 11.0 + k)
                reps = [r for r in harness.reports(b.tick(11.5 + k)) if r.address == 0xA33335]
                self.assertEqual(len(reps), 1, (name, k))      # still reported, so only the altitude rule applies
                self.assertEqual(b.callouts(11.5 + k), "", (name, k))
            # the same between ticks: sb_callouts judges freshness itself (core/sbcore.h: "a fresh altitude")
            b = fresh()
            feed_all(b, [ownship()] + modes_pair(0xA33336, *offset(OWN, 90.0, 3.5), 5500), 10.0)
            b.tick(10.5)
            gnss = [harness.sentry_modes_datagram(adsb.df17(0xA33336, adsb.airborne_position_me(
                *offset(OWN, 90.0, 1.9), 5500, odd, tc=20))) for odd in (0, 1)]
            feed_all(b, [ownship()] + gnss, 24.0)
            self.assertEqual(b.callouts(26.0), "", name)    # pressure altitude 16 s old, no tick since
            # ownship fix older than 10 s
            b = fresh()
            feed_all(b, [ownship()], 0.0)
            tgt = offset(OWN, 90.0, 1.5)
            feed_all(b, modes_pair(0xA11111, *tgt, 5500), 11.0)
            b.tick(11.5)
            self.assertEqual(b.callouts(11.5), "", name)


class TestCalloutBoundaries(unittest.TestCase):
    """core/sbcore.h sb_callouts: called within 2 NM and 1000 ft (inclusive), again only after the target has
    gone past 3 NM or 1500 ft; heights to the nearest 100 ft; "Traffic, N o'clock" with N in 1-12 from the
    bearing relative to ownship's track, to the nearest 30 degrees. Positions are CPR-coded (about 5 m), so
    distance cases sit 0.02 NM inside or outside each limit."""

    def say(self, b, nm, feet, t, bearing=90.0, icao=0xA77777):
        feed_all(b, [ownship()] + modes_pair(icao, *offset(OWN, bearing, nm), feet), t)
        b.tick(t + 0.5)
        return b.callouts(t + 0.5)

    def test_limits(self):
        for nm, feet, said in ((1.98, 5000, True), (2.02, 5000, False), (1.0, 6000, True), (1.0, 6025, False),
                               (1.0, 4000, True), (1.0, 3975, False)):
            for name, b in bridges():
                self.assertEqual(bool(self.say(b, nm, feet, 10.0)), said, (name, nm, feet))

    def test_clearing_hysteresis(self):
        # once called, a target must pass 3 NM (or 1500 ft) before it is called again. 10 s between the three
        # reports keeps every move under the 900 kt position-jump limit, so the target stays reported.
        for leave, again in (((2.95, 5000), False), ((3.05, 5000), True), ((1.5, 6500), False), ((1.5, 6525), True)):
            for name, b in bridges():
                self.assertTrue(self.say(b, 1.5, 5000, 10.0), name)
                self.assertEqual(self.say(b, *leave, 20.0), "", (name, leave))
                self.assertEqual(bool(self.say(b, 1.5, 5000, 30.0)), again, (name, leave))

    def test_height_rounding_and_clock(self):
        # 1090 altitude codes are 25 ft steps: 5025 and 5050 from 5000 round to "same altitude" (round half to
        # even, as the specification of the phrase leaves the half-way case open), 5075 and 5150 to 100 and 200.
        for feet, height in ((5025, "same altitude"), (5075, "100 feet above"), (4925, "100 feet below"),
                             (5150, "200 feet above"), (4850, "200 feet below"), (5975, "1000 feet above")):
            for name, b in bridges():
                text = self.say(b, 1.0, feet, 10.0)
                self.assertTrue(text.endswith(height + "\n"), (name, feet, text))
        for bearing in range(0, 360, 10):
            want = round(bearing / 30) % 12 or 12
            if bearing % 30 == 15:
                continue   # half-way: either neighbour
            for name, b in bridges():
                text = self.say(b, 1.0, 5000, 10.0, bearing=float(bearing))
                self.assertTrue(text.startswith(f"Traffic, {want} o'clock,"), (name, bearing, text))


class TestCalloutClockAgainstTrack(unittest.TestCase):
    """The clock position is the bearing to the target relative to ownship's true track or true heading (GDL90
    track type 1 or 3; 2, magnetic heading, and 0, not valid, give no callouts), to the nearest 30 degrees,
    for every relation of bearing and track, including a bearing smaller than the track."""

    def test_relative_bearings_all_round(self):
        for track_code in (0, 64, 213, 255):            # 0, 90, 299.53, 358.59 degrees (360/256 per code)
            track = track_code * 360 / 256
            for bearing in range(5, 360, 20):
                rel = (bearing - track) % 360
                if abs(rel % 30 - 15) < 1.0:
                    continue                             # within a degree of half-way
                want = round(rel / 30) % 12 or 12
                own = ownship(track=track)
                for name, b in bridges():
                    feed_all(b, [own] + modes_pair(0xA88888, *offset(OWN, float(bearing), 1.0), 5000), 10.0)
                    b.tick(10.5)
                    text = b.callouts(10.5)
                    self.assertTrue(text.startswith(f"Traffic, {want} o'clock,"), (name, track, bearing, text))

    def test_track_types(self):
        for tt, said in ((0, False), (1, True), (2, False), (3, True)):
            m = bytearray(icd.messages(ownship())[0])
            m[12] = (m[12] & 0xFC) | tt
            for name, b in bridges():
                feed_all(b, [icd.stuff(bytes(m))] + modes_pair(0xA99999, *offset(OWN, 90.0, 1.0), 5000), 10.0)
                b.tick(10.5)
                self.assertEqual(bool(b.callouts(10.5)), said, (name, tt))


class TestRangePlotSectors(unittest.TestCase):
    """sb_range_nm: sector k holds bearings k*10 to (k+1)*10 degrees from the reference; 0 for an index out of
    range; sb_range_reset clears; the reference is the ownship fix, else the fixed one, else nothing counts."""

    def test_sector_edges(self):
        for bearing, sector in ((0.5, 0), (9.5, 0), (10.5, 1), (179.5, 17), (180.5, 18), (349.5, 34), (359.5, 35)):
            for name, b in bridges():
                feed_all(b, [ownship()] + modes_pair(0xB20000, *offset(OWN, bearing, 25.0), 9000), 10.0)
                plot = b.range_nm() if callable(b.range_nm) else b.range_nm
                self.assertEqual([k for k, v in enumerate(plot[0]) if v], [sector], (name, bearing))
                self.assertAlmostEqual(plot[0][sector], 25.0, delta=0.05, msg=(name, bearing))

    def test_reference_and_reset(self):
        far = offset(OWN, 45.0, 40.0)
        for name, _ in bridges():
            # no reference: a global even/odd fix places the target, but there is nothing to measure from
            b = harness.both_bridges()[name]
            feed_all(b, modes_pair(0xB30000, *far, 9000), 10.0)
            self.assertEqual(len(harness.reports(b.tick(10.5))), 1, name)
            plot = b.range_nm() if callable(b.range_nm) else b.range_nm
            self.assertEqual(max(plot[0]), 0.0, name)
            # the fixed reference, when there is no fix
            b = harness.both_bridges(ref=OWN)[name]
            feed_all(b, modes_pair(0xB30000, *far, 9000), 10.0)
            plot = b.range_nm() if callable(b.range_nm) else b.range_nm
            self.assertAlmostEqual(plot[0][4], 40.0, delta=0.05, msg=name)
        lib = harness.lib()
        import ctypes
        lib.sb_range_nm.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.sb_range_nm.restype = ctypes.c_double
        b = harness.c_bridge(ref=OWN)
        feed_all(b, modes_pair(0xB30000, *far, 9000), 10.0)
        self.assertGreater(lib.sb_range_nm(b.buf, 0, 4), 39.0)
        for band, sector in ((-1, 4), (2, 4), (0, -1), (0, 36)):
            self.assertEqual(lib.sb_range_nm(b.buf, band, sector), 0.0, (band, sector))
        lib.sb_range_reset(b.buf)
        self.assertEqual(lib.sb_range_nm(b.buf, 0, 4), 0.0)


class TestGhostHint(unittest.TestCase):
    """docs/Command-Line.md: "If your own aircraft shows up as traffic, the bridge logs its ICAO address" (when the
    fix has NACp 7 or better). Requirement used here: an ICAO-addressed target within 0.2 NM and 300 ft of
    ownship for 10 consecutive reports gets one log line naming its address; none with --ownship-icao set,
    for a non-ICAO address, after a report outside those limits resets the count, or more than once."""

    def run_hint(self, seconds, nm=0.05, dfeet=0, icao=0xADF00E, own_icao=None, gap_at=None, **kw):
        logs = []
        if kw.get("impl") == "python":
            import bridge
            b = bridge.Bridge(sentry_ip=harness.SENTRY, log=logs.append, ownship_icao=own_icao)
        else:
            b = harness.c_bridge(ownship_icao=own_icao)
            logs = b.logs
        for t in range(seconds):
            dz = 1000 if gap_at is not None and t == gap_at else dfeet   # one report 1000 ft off
            feed_all(b, [ownship()] + modes_pair(icao, *offset(OWN, 90.0, nm), 5000 + dz), 10.0 + t)
            b.tick(10.5 + t)
        return [m for m in logs if "HINT" in m]

    def test_hint(self):
        for impl in ("python", "c"):
            self.assertEqual(self.run_hint(9, impl=impl), [], impl)
            hints = self.run_hint(25, impl=impl)
            self.assertEqual(len(hints), 1, impl)
            self.assertIn("ADF00E", hints[0], impl)
            self.assertEqual(self.run_hint(12, nm=0.25, impl=impl), [], impl)        # outside 0.2 NM
            self.assertEqual(self.run_hint(12, dfeet=325, impl=impl), [], impl)      # outside 300 ft
            self.assertEqual(len(self.run_hint(12, dfeet=275, impl=impl)), 1, impl)
            self.assertEqual(self.run_hint(15, gap_at=7, impl=impl), [], impl)       # count restarts
            self.assertEqual(self.run_hint(12, own_icao=0x123456, impl=impl), [], impl)


# ------------------------------------------------------------------ flight log
def gpx_points(text):
    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    root = ET.fromstring(text)
    return [[[(float(p.get("lat")), float(p.get("lon")), p.findtext("g:ele", None, ns), p.findtext("g:time", None, ns))
              for p in seg.findall("g:trkpt", ns)] for seg in trk.findall("g:trkseg", ns)]
            for trk in root.findall("g:trk", ns)]


def export(name, log, kml=False):
    import bridge
    import sbcore_ffi
    if name == "python":
        return bridge.flight_export(log, kml)
    return sbcore_ffi.flight_export(harness.lib(), log, kml)


class TestFlightLog(unittest.TestCase):
    """core/sbcore.h sb_flight_points and sb_flight_export: line format, UTC bounds, GPX 1.1 times and
    elevations, segments split at gaps longer than 60 s, malformed lines skipped."""

    def test_points_format(self):
        tgt = offset(OWN, 45.0, 4.0)
        utc = 1765432100.7
        for name, b in bridges():
            feed_all(b, [ownship(alt_ft=5000)] + modes_pair(0xA33333, *tgt, 7000), 10.0)
            b.tick(10.5)
            lines = b.flight_points(10.5, utc).splitlines()
            self.assertEqual(len(lines), 2, (name, lines))
            o, t = lines[0].split(","), lines[1].split(",")
            self.assertEqual((o[0], o[1], o[4]), ("O", "1765432100", "5000"), name)
            self.assertAlmostEqual(float(o[2]), OWN[0], delta=3e-5)
            self.assertAlmostEqual(float(o[3]), OWN[1], delta=3e-5)
            self.assertEqual((t[0], t[1], t[2], t[6]), ("T", "1765432100", "A33333", "7000"), name)
            self.assertLess(dist_nm((float(t[4]), float(t[5])), tgt), 0.01, name)
            self.assertEqual(b.flight_points(10.5, 946684799.0), "", name)     # clock never set
            self.assertEqual(b.flight_points(10.5, 32503680000.0), "", name)

    def test_traffic_beyond_10_nm_is_not_logged(self):
        for name, b in bridges():
            feed_all(b, [ownship()] + modes_pair(0xA44444, *offset(OWN, 10.0, 10.5), 7000), 10.0)
            b.tick(10.5)
            self.assertEqual(len(b.flight_points(10.5, 1765432100).splitlines()), 1, name)

    TIMES = [946684800, 951782400, 951868799, 1709164800 + 3599, 1709164800 + 3600, 1709164800 + 7198,
             1709164800 + 86399, 4107542400, 4107542400 + 86399 + 1, 13574563200, 32503679999]

    def test_gpx_times_and_elevation(self):
        log = "".join(f"O,{t},{33.5 + i * 1e-4:.6f},-112.000000,{1000 + i}\n" for i, t in enumerate(self.TIMES))
        for name in ("python", "c"):
            tracks, first, text = export(name, log.encode())
            self.assertEqual((tracks, first), (1, self.TIMES[0]), name)
            pts = [p for seg in gpx_points(text)[0] for p in seg]
            self.assertEqual(len(pts), len(self.TIMES), name)
            for (lat, lon, ele, when), t, i in zip(pts, self.TIMES, range(len(self.TIMES))):
                want = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.assertEqual(when, want, (name, t))
                self.assertAlmostEqual(float(ele), (1000 + i) * 0.3048, delta=0.051)

    def test_segments_split_only_after_a_longer_gap(self):
        t0 = 1765432100
        log = "".join(f"O,{t},33.5,-112.0,1000\n" for t in (t0, t0 + 60, t0 + 121, t0 + 122))
        for name in ("python", "c"):
            segs = gpx_points(export(name, log.encode())[2])[0]
            self.assertEqual([len(s) for s in segs], [2, 2], name)

    def test_malformed_lines_are_skipped(self):
        good = "O,1765432100,33.5,-112.0,1000\nT,1765432100,A55555,N123AB,33.51,-112.01,3000\n"
        bad = ["T,1765432101,A55555,n123ab,33.51,-112.01,3000", "T,1765432101,A55555,N12-AB,33.51,-112.01,3000",
               "T,1765432101,G55555,N123AB,33.51,-112.01,3000", "T,1765432101,A5555,N123AB,33.51,-112.01,3000",
               "T,17654321O1,A55555,N123AB,33.51,-112.01,3000", "T,1765432101x,A55555,N123AB,33.51,-112.01,3000",
               "T,17654321:1,A55555,N123AB,33.51,-112.01,3000", "T,1765432101:,A55555,N123AB,33.51,-112.01,3000",
               "T,1765432101,A55555,N123AB,33.51:,-112.01,3000", "T,1765432101,A55555,N123AB,33.51,-112.01,3000:", "T,1234567890123,A55555,N123AB,33.51,-112.01,3000",
               "T,1765432101,A55555,N123AB,91.0,-112.01,3000", "T,1765432101,A55555,N123AB,33.51,-181.0,3000",
               "T,1765432101,A55555,N123AB,33.5.1,-112.01,3000", "T,1765432101,A55555,N123AB,33.51,-112.01,30a0",
               "T,1765432101,A55555,N123AB,33.51,-112.01", "X,1765432101,33.5,-112.0,1000",
               "T,1765432101,A55555,N123ABCDE,33.51,-112.01,3000"]
        for name in ("python", "c"):
            want = export(name, good.encode())
            for line in bad:
                self.assertEqual(export(name, (good + line + "\n").encode()), want, (name, line))
            # an accepted second point changes the export, so the comparison above can see a bad line
            self.assertNotEqual(export(name, (good + "T,1765432101,A55555,N123AB,33.51,-112.01,3000\n").encode()), want)


# ------------------------------------------------------------------ range plot
class TestRangePlot(unittest.TestCase):
    """docs/GUI-Controls.md "Range" and sb_range_nm: the farthest aircraft heard directly in each 10-degree
    bearing sector from the Sentry's fix, band 0 1090ES and 1 UAT; TIS-B and ADS-R are left out."""

    def test_1090_direct_only(self):
        for name, b in bridges():
            feed_all(b, [ownship()], 10.0)
            cases = {(17, 5): True, (18, 0): True, (18, 1): True, (18, 2): False, (18, 6): False}
            for i, ((df, cf), counted) in enumerate(sorted(cases.items())):
                tgt = offset(OWN, 5 + 36 * i, 20 + i)
                feed_all(b, [ownship()] + modes_pair(0xB00000 + i, *tgt, 9000, df=df, ca=cf), 10.1 + i * 0.1)
            r = b.range_nm[0]
            for i, ((df, cf), counted) in enumerate(sorted(cases.items())):
                sector = int((5 + 36 * i) // 10)
                if counted:
                    self.assertAlmostEqual(r[sector], 20 + i, delta=0.05, msg=(name, df, cf))
                else:
                    self.assertEqual(r[sector], 0, (name, df, cf))
            self.assertEqual(sum(1 for x in b.range_nm[1] if x), 0, name)

    def test_uat_direct_only(self):
        for name, b in bridges():
            feed_all(b, [ownship()], 10.0)
            counted = {0: True, 1: True, 2: False, 3: False, 4: True, 6: False}
            for i, (q, want) in enumerate(sorted(counted.items())):
                tgt = offset(OWN, 15 + 50 * i, 30 + i)
                feed_all(b, [ownship(), uat_datagram(0xC00000 + i, *tgt, qualifier=q)], 10.1 + i * 0.1)
            r = b.range_nm[1]
            for i, (q, want) in enumerate(sorted(counted.items())):
                sector = int((15 + 50 * i) // 10)
                if want:
                    self.assertAlmostEqual(r[sector], 30 + i, delta=0.05, msg=(name, q))
                else:
                    self.assertEqual(r[sector], 0, (name, q))
            self.assertEqual(sum(1 for x in b.range_nm[0] if x), 0, name)

    def test_keeps_the_farthest(self):
        for name, b in bridges():
            for k, nm in enumerate((40.0, 55.0, 30.0)):
                feed_all(b, [ownship()] + modes_pair(0xB10000 + k, *offset(OWN, 123.0, nm), 9000), 10.0 + k)
            self.assertAlmostEqual(b.range_nm[0][12], 55.0, delta=0.05, msg=name)


# ------------------------------------------------------------------ feeds
WHEN = "2026/12/11,10:00:00.000"   # SBS fields 7-8 (date, time generated) and 9-10 (logged)


def feeds(name, b, now):
    """(sbs, json) for every reported target of either bridge."""
    import bridge
    if name == "python":
        return [(bridge.sbs_lines(t, now, b.stale_s, WHEN), bridge.target_json(t, now, b.stale_s)) for t in b.targets.values()]
    out, slot = [], 0
    while b.lib.sb_target_at(b.buf, slot):   # NULL past the last slot
        sbs, js = b.feeds(slot, now, WHEN)
        if sbs or js:
            out.append((sbs, js))
        slot += 1
    return out


class TestFeeds(unittest.TestCase):
    """SBS-1 BaseStation lines (port 30003) and dump1090-style JSON for a UAT target whose meaning dump978
    confirms: ground speed and track in MSG,4 and in "gs"/"track"."""

    def test_uat_speed_and_track(self):
        payload = pack(Payload(mdb_type=1, qualifier=0, address=0xC12345, lat_raw=round(OWN[0] * (1 << 24) / 360),
                               lon_raw=round(OWN[1] * (1 << 24) / 360) & 0xFFFFFF, alt_raw=241, nic=8, airground=0,
                               vel_a=signed11(100), vel_b=signed11(100), vv_raw=0, emitter=1, callsign="UAT1", nacp=9))
        o, = harness.dump978([payload])
        gs = math.hypot(o["ns_vel"], o["ew_vel"])
        trk = math.degrees(math.atan2(o["ew_vel"], o["ns_vel"])) % 360
        for name, b in bridges():
            b.feed(harness.sentry_uat_datagram(payload), harness.SENTRY, 10.0)
            b.tick(10.5)
            (sbs, js), = [f for f in feeds(name, b, 10.5) if "C12345" in f[0]]
            msg4 = [line.split(",") for line in sbs.split("\r\n") if line.startswith("MSG,4,")]
            self.assertEqual(len(msg4), 1, (name, sbs))
            self.assertEqual(int(msg4[0][12]), round(gs), name)              # field 13: GroundSpeed
            self.assertEqual(int(msg4[0][13]), round(trk) % 360, name)       # field 14: Track
            self.assertIn(f'"gs":{gs:.1f}', js, name)


class TestFeedFields(unittest.TestCase):
    """docs/Command-Line.md "Traffic feeds" field by field, for UAT targets whose meaning dump978 gives.
    SBS-1 (BaseStation) MSG lines: 22 comma-separated fields, of which 11 callsign, 12 altitude, 13 ground speed,
    14 track, 15-16 latitude and longitude, 17 vertical rate, 20 emergency, 22 on ground; MSG,1 identification,
    MSG,3 airborne position, MSG,2 surface position, MSG,4 airborne velocity. Speed and track fields hold ground
    speed and true track only. aircraft.json: hex ("~" before an address that is not ICAO), type, flight,
    alt_baro ("ground" on the ground), gs or ias/tas, track or mag_heading/true_heading, baro_rate, lat, lon."""

    TYPES = {0: ("adsb_icao", ""), 1: ("adsb_other", "~"), 2: ("tisb_icao", ""), 3: ("tisb_other", "~"),
             4: ("adsb_other", "~"), 6: ("adsb_other", "~")}     # 6: ADS-R, non-ICAO address (ICAO Doc 9861 Table I-2-4)

    def payload(self, address, qualifier=0, airground=0, vel_a=signed11(100), vel_b=signed11(50), vv_raw=0x400 | 3,
                emergency=0, callsign="FEED1"):
        return pack(Payload(mdb_type=1, qualifier=qualifier, address=address, lat_raw=round(OWN[0] * (1 << 24) / 360),
                            lon_raw=round(OWN[1] * (1 << 24) / 360) & 0xFFFFFF, alt_raw=241, nic=8,
                            airground=airground, vel_a=vel_a, vel_b=vel_b, vv_raw=vv_raw, emitter=1, callsign=callsign,
                            nacp=9, emergency=emergency))

    def outputs(self, payload, hexid):
        o, = harness.dump978([payload])
        got = {}
        for name, b in bridges():
            b.feed(harness.sentry_uat_datagram(payload), harness.SENTRY, 10.0)
            b.tick(10.5)
            (sbs, js), = [f for f in feeds(name, b, 10.5) if hexid in f[0]]
            lines = {int(x.split(",")[1]): x.split(",") for x in sbs.split("\r\n") if x}
            got[name] = (lines, json.loads(js))
        return o, got

    def test_airborne_lines_and_object(self):
        for q, (jtype, mark) in self.TYPES.items():
            for emergency in (0, 1):
                address = 0xC20000 + q * 16 + emergency
                hexid = f"{address:06X}"
                o, got = self.outputs(self.payload(address, qualifier=q, emergency=emergency), hexid)
                gs, trk = math.hypot(o["ns_vel"], o["ew_vel"]), math.degrees(math.atan2(o["ew_vel"], o["ns_vel"])) % 360
                for name, (lines, js) in got.items():
                    msg = (name, q, emergency)
                    self.assertEqual(sorted(lines), [1, 3, 4], msg)
                    for kind, f in lines.items():
                        self.assertEqual(len(f), 22, msg)
                        self.assertEqual((f[0], f[4], f[6:10]), ("MSG", hexid, WHEN.split(",") * 2), msg)
                    self.assertEqual(lines[1][10], o["callsign"], msg)
                    f3 = lines[3]
                    self.assertEqual(int(f3[11]), o["altitude"], msg)
                    self.assertAlmostEqual(float(f3[14]), o["lat"], delta=1e-5, msg=msg)
                    self.assertAlmostEqual(float(f3[15]), o["lon"], delta=1e-5, msg=msg)
                    self.assertEqual((f3[19], f3[21]), ("-1" if o["emergency_status"] else "0", "0"), msg)
                    f4 = lines[4]
                    self.assertEqual((int(f4[12]), int(f4[13]), int(f4[16])), (round(gs), round(trk) % 360, o["vert_rate"]), msg)
                    self.assertEqual(js["hex"], mark + hexid.lower(), msg)
                    self.assertEqual((js["type"], js["flight"], js["alt_baro"], js["baro_rate"]),
                                     (jtype, o["callsign"], o["altitude"], o["vert_rate"]), msg)
                    self.assertAlmostEqual(js["gs"], gs, delta=0.051, msg=msg)
                    self.assertAlmostEqual(js["track"], trk, delta=0.051, msg=msg)
                    self.assertAlmostEqual(js["lat"], o["lat"], delta=1e-6, msg=msg)

    def test_seen_and_seen_pos(self):
        """dump1090's aircraft.json: "seen" is seconds since any message from the aircraft, "seen_pos" since
        its last position. Position pair at 100 s, an identification message at 104 s, written at 105 s."""
        for name, b in bridges():
            feed_all(b, modes_pair(0xA66666, *OWN, 5000), 100.0)
            b.feed(harness.sentry_modes_datagram(adsb.df17(0xA66666, adsb.identification_me(4, 1, "SEEN1"))),
                   harness.SENTRY, 104.0)
            b.tick(105.0)
            (sbs, js), = [f for f in feeds(name, b, 105.0) if "A66666" in f[0]]
            js = json.loads(js)
            self.assertAlmostEqual(js["seen_pos"], 4.99, delta=0.051, msg=name)
            self.assertAlmostEqual(js["seen"], 1.0, delta=0.051, msg=name)
            self.assertEqual(js["flight"], "SEEN1", name)

    def test_on_the_ground(self):
        # UAT on the ground: vel_a carries the ground speed, vel_b the track type and angle (dump978 reads both)
        for ttype, sbs_trk, key in ((1, True, "track"), (2, False, "mag_heading"), (3, False, "true_heading")):
            address = 0xC30000 + ttype
            hexid = f"{address:06X}"
            o, got = self.outputs(self.payload(address, airground=2, vel_a=20, vel_b=(ttype << 9) | 100, vv_raw=0), hexid)
            exact = 100 * 360.0 / 512
            self.assertEqual((o["track_type"], int(exact)), (ttype, o["track"]))
            for name, (lines, js) in got.items():
                msg = (name, ttype)
                self.assertEqual(sorted(lines), [1, 2], msg)
                f2 = lines[2]
                self.assertEqual((int(f2[12]), f2[21]), (o["speed"], "-1"), msg)
                self.assertEqual(f2[13], str(round(exact) % 360) if sbs_trk else "", msg)
                self.assertEqual(js["alt_baro"], "ground", msg)
                self.assertAlmostEqual(js[key], exact, delta=0.051, msg=msg)
                self.assertEqual(js["gs"], o["speed"], msg)


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ core API contracts (core/sbcore.h)
class TestCoreApi(unittest.TestCase):
    def test_frame_never_overflows_and_matches_the_icd(self):
        """sb_frame: the ICD framing (2.2.1) of msg, or 0 when cap is too small; never writes past cap."""
        import ctypes
        lib = harness.lib()
        lib.sb_frame.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
        lib.sb_frame.restype = ctypes.c_size_t
        for msg in (bytes([0, 0x81, 0x41, 0xDB, 0xD0, 0x08, 0x02]), b"\x7e\x7d" * 5, bytes(range(30))):
            want = icd.stuff(msg)
            for cap in range(0, len(want) + 3):
                buf = ctypes.create_string_buffer(b"\xAA" * (cap + 8), cap + 8)
                n = lib.sb_frame(msg, len(msg), buf, cap)
                if cap < len(want):
                    self.assertEqual(n, 0, (msg.hex(), cap))
                else:
                    self.assertEqual(buf.raw[:n], want, (msg.hex(), cap))
                self.assertEqual(buf.raw[cap:cap + 8], b"\xAA" * 8, (msg.hex(), cap))

    def test_parse_ipv4(self):
        import ctypes
        lib = harness.lib()
        lib.sb_parse_ipv4.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
        out = ctypes.c_uint32()
        for text, want in (("192.168.4.1", (192 << 24) | (168 << 16) | (4 << 8) | 1), ("0.0.0.0", 0),
                           ("255.255.255.255", 0xFFFFFFFF), ("10.0.99.9", (10 << 24) | (99 << 8) | 9)):
            self.assertEqual(lib.sb_parse_ipv4(text.encode(), ctypes.byref(out)), 1, text)
            self.assertEqual(out.value, want, text)
        for bad in ("256.1.1.1", "1.2.3", "1.2.3.4.5", "1.2.3.1234", "a.b.c.d", "", "1..2.3"):
            self.assertEqual(lib.sb_parse_ipv4(bad.encode(), ctypes.byref(out)), 0, bad)

    def test_airborne_type_codes_9_to_18_are_airborne(self):
        """DO-260B airborne position type codes 9 to 18 (baro altitude): reported airborne (ICD Table 9)."""
        for name in ("python", "c"):
            for tc in (9, 11, 18):
                b = harness.both_bridges()[name]
                icao = 0xD00000 + tc
                for i, odd in enumerate((0, 1)):
                    me = adsb.airborne_position_me(33.5, -112.0, 4500, odd, tc=tc)
                    b.feed(harness.sentry_modes_datagram(adsb.df17(icao, me)), harness.SENTRY, 10.0 + i * 0.1)
                r, = [r for r in harness.reports(b.tick(11.0)) if r.address == icao]
                self.assertTrue(r.airborne, (name, tc))

    def test_summary_counts_the_targets(self):
        for name, b in bridges():
            feed_all(b, modes_pair(0xD11111, 33.5, -112.0, 4500), 10.0)
            b.tick(10.5)
            self.assertIn("targets=1 positioned=1", b.summary(), name)
