"""Pass-4 requirement checks for the flight log: what sb_flight_points records and how sb_flight_export turns a log
into GPX 1.1 and KML 2.2 (author C).

Requirements: core/sbcore.h "Flight log" (SB_FLIGHT_NM 10, SB_FLIGHT_GAP_S 60, SB_FLIGHT_MAX_AIRCRAFT 256,
SB_FLIGHT_MIN_UTC / SB_FLIGHT_MAX_UTC; line formats "O,utc,lat,lon,alt" and "T,utc,id,callsign,lat,lon,alt"; id six
hex digits after "~" for a non-ICAO address; alt pressure altitude in feet, blank when unknown or on the ground;
ownship fix no older than 10 s, any NIC; whole lines only, as many as fit in cap; export: one track for ownship,
then one per aircraft in the order first logged, split at gaps, malformed lines and an unterminated last line
skipped, 0 and nothing written without an ownship point, first_utc the first ownship time), docs/GUI-Controls.md
"Save flight logs" (GPX and KML; pressure altitude; traffic within 10 NM), SPECIFICATION-DECISIONS.md section 2
(flight log: any available position), section 4 (reported: last position at most 15 s old) and section 6
(distance metric; "within" inclusive, "older than" exclusive; latest message is the current state; ownship line
altitude). Distance limits use exact positions (ownship on the GDL90 grid, UAT targets on the same grid, 1090ES
exact CPR codes) nearest each side of the limit; time limits the doubles just below, at and just above.

Schemas: GPX 1.1 (topografix gpx.xsd: element order, latitudeType -90..90, longitudeType -180 <= lon < 180,
xsd:decimal without exponent, xsd:dateTime) and OGC KML 2.2 (coordinates "lon,lat[,alt]" in degrees and metres,
LineString with two or more tuples), checked by independent/p4c_formats.py. Elevations: feet x 0.3048 (the
international foot); times: UTC from Python's datetime. Both bridges and both exporters are checked.
"""
import datetime
import re
import unittest
import xml.etree.ElementTree as ET

import harness
import p4c_common as C
from independent import p4c_formats as F

UTC0 = 1765432100
O_LINE = re.compile(r"O,(\d+),(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(-?\d*)\Z")
T_LINE = re.compile(r"T,(\d+),(~?[0-9A-Fa-f]{6}),([0-9A-Z]{0,8}),(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(-?\d*)\Z")
GX = "http://www.google.com/kml/ext/2.2"


def points(b, now, utc=UTC0):
    return b.flight_points(now, utc)


def parse(text):
    """{"O": [match groups], "T": [match groups]}; every line must match its documented format."""
    out = {"O": [], "T": []}
    assert text == "" or text.endswith("\n"), repr(text)
    for line in text.splitlines():
        m = (O_LINE if line.startswith("O,") else T_LINE).fullmatch(line)
        assert m, line
        out[line[0]].append(m.groups())
    return out


def export(name, log, kml=False):
    if name == "python":
        import bridge
        return bridge.flight_export(log, kml)
    import sbcore_ffi
    return sbcore_ffi.flight_export(harness.lib(), log, kml)


def iso(t):
    return datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gpx_tracks(text):
    ns = "{%s}" % F.GPX_NS
    root = ET.fromstring(text)
    return [[[(float(p.get("lat")), float(p.get("lon")), p.findtext(ns + "ele"), p.findtext(ns + "time"))
              for p in seg.findall(ns + "trkpt")] for seg in trk.findall(ns + "trkseg")]
            for trk in root.findall(ns + "trk")]


def kml_points(text):
    """Every (lon, lat, alt or None) in kml:coordinates and gx:coord elements."""
    root = ET.fromstring(text)
    out = []
    for c in root.iter("{%s}coordinates" % F.KML_NS):
        for t in F.kml_tuples(c.text or ""):
            out.append((float(t[0]), float(t[1]), float(t[2]) if len(t) > 2 else None))
    for c in root.iter("{%s}coord" % GX):
        v = (c.text or "").split()
        out.append((float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else None))
    return out


# ------------------------------------------------------------------ sb_flight_points
class TestTrafficRadius(unittest.TestCase):
    """REQ-P4C-LOG-RADIUS: traffic is logged when reported and within 10 NM (inclusive) of ownship by the
    documented metric, in every direction and at any latitude. Boundary: for each case of
    p4c_common.boundaries(10.0) (UAT near bearings 0, 90, 225 and 1090ES near 0, ownship at 33.5 N and 60 N on the
    GDL90 grid) the representable position nearest inside is logged and the nearest outside is not."""

    def test_nearest_inside_and_outside(self):
        cases, left_out = C.boundaries(10.0)
        self.assertEqual(len(cases), 8)
        for bd in cases:
            for side, logged in ((bd.below, True), (bd.above, False)):
                for name in C.NAMES:
                    b = C.new(name)
                    dgs = [C.own(codes=bd.own_codes)] + side.datagrams(0xA80001, 7000)
                    C.feed(b, dgs, 10.0)
                    now = 10.0 + 0.25 * len(dgs)
                    b.tick(now)
                    got = parse(points(b, now))
                    case = (name, bd.label, side.tech, f"{side.distance:.9f}")
                    self.assertEqual(len(got["O"]), 1, case)
                    self.assertEqual(len(got["T"]), int(logged), case)


class TestOnlyReportedTraffic(unittest.TestCase):
    """REQ-P4C-LOG-REPORTED: traffic lines are for targets sb_tick() reports. Boundary: last position just under,
    exactly and just over 15 s old (logged, logged, not); a lost target (a position implying over 900 kt) is not
    logged, the same move 80 s later is."""

    def test_position_age(self):
        for now, logged in C.around(10.25 + 15.0):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, C.pair(0xA80002, *F.offset(C.OWN, 45.0, 3.0)), 10.0)   # position at 10.25
                C.feed(b, [C.own()], 25.0)
                b.tick(now)
                self.assertEqual(len(parse(points(b, now))["T"]), int(logged), (name, repr(now)))

    def test_lost(self):
        for jump_at, logged in ((10.75, False), (90.0, True)):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, C.pair(0xA80003, *F.offset(C.OWN, 45.0, 3.0)), 10.0)
                C.feed(b, C.pair(0xA80003, *F.offset(C.OWN, 225.0, 5.0)), jump_at)
                C.feed(b, [C.own()], jump_at + 0.5)
                b.tick(jump_at + 0.5)
                self.assertEqual(len(parse(points(b, jump_at + 0.5))["T"]), int(logged), (name, jump_at))


class TestOwnshipFixAge(unittest.TestCase):
    """REQ-P4C-LOG-FIX: the ownship line needs the Sentry's fix no older than 10 s (inclusive, SPECIFICATION-
    DECISIONS.md section 6), and nothing is written without a fix. Boundary: fix age just under 10 s, exactly
    10 s (written) and just over (nothing)."""

    def case(self, name, age):
        b = C.new(name)
        C.feed(b, [C.own()], 0.0)
        C.feed(b, C.pair(0xA80004, *F.offset(C.OWN, 0.0, 2.0)), 9.0)
        b.tick(age)
        return points(b, age)

    def test_age(self):
        # Exactly 10 s was a suspected defect found by this check (pass 4); fixed in both bridges (section 6).
        for age, written in C.around(10.0):
            for name in C.NAMES:
                text = self.case(name, age)
                if written:
                    got = parse(text)
                    self.assertEqual((len(got["O"]), len(got["T"])), (1, 1), (name, repr(age)))
                else:
                    self.assertEqual(text, "", (name, repr(age)))


class TestLatestAltitudeIsCurrent(unittest.TestCase):
    """REQ-P4C-LATEST-STATE (SPECIFICATION-DECISIONS.md section 6 item 3) in the log: a traffic line's altitude is
    blank as soon as the latest message marks the altitude unavailable, although the earlier altitude is only 1 s
    old: 1090ES position pair with altitude field 0 after one with 7000 ft; UAT state vector with altitude code 0
    after one with 5000 ft."""

    def run_case(self, name, first, second):
        b = C.new(name)
        C.feed(b, [C.own()] + first, 10.0)
        C.feed(b, [C.own()] + second, 11.0)
        b.tick(12.0)
        got = parse(points(b, 12.0))
        self.assertEqual(len(got["T"]), 1, name)
        return got["T"][0][5]

    def test_1090(self):
        near = F.offset(C.OWN, 30.0, 4.0)
        for name in C.NAMES:
            self.assertEqual(self.run_case(name, C.pair(0xA80070, *near, 7000), C.pair_without_altitude(0xA80070, *near)),
                             "", name)

    def test_uat(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6, item 3).
        # SUSPECTED DEFECT: section 6 item 3. Expected a blank altitude after a UAT state vector with altitude code 0
        # (dump978: altitude_type 0, test_p4_feeds); observed "5000" kept (both bridges). Same root as
        # test_p4_feeds.TestFeedLatestMessageIsCurrent.test_uat_altitude_unavailable.
        near = F.offset(C.OWN, 30.0, 4.0)
        for name in C.NAMES:
            self.assertEqual(self.run_case(name, [C.uat(0xA80071, *near)], [C.uat(0xA80071, *near, alt_raw=0)]), "",
                             name)


class TestLineFields(unittest.TestCase):
    """REQ-P4C-LOG-FIELDS: id is six hex digits, after "~" for an address that is not ICAO (UAT qualifier 1,
    DF18 CF 1); alt is the pressure altitude in feet, blank when unknown (altitude code 0, ownship code 0xFFF)
    or on the ground (UAT air/ground state 2, ownship airborne flag clear); the call sign is the cleaned
    identification (Decoder-Spec: invalid characters and spaces left out), blank when unknown, and never a UAT
    squawk (docs/Sentry-Protocol.md)."""

    def lines(self, name, datagrams, **own_kw):
        b = C.new(name)
        C.feed(b, [C.own(**own_kw)] + datagrams, 10.0)
        b.tick(10.0 + 0.25 * len(datagrams) + 0.25)
        return parse(points(b, 10.0 + 0.25 * len(datagrams) + 0.25))

    def test_traffic_fields(self):
        near = F.offset(C.OWN, 30.0, 4.0)
        cases = [
            ("1090 ICAO", C.pair(0xA80010, *near, 7025), "A80010", "", "7025"),
            ("1090 call sign", [C.ident(0xA80011, F.chars("N1 23AB "))] + C.pair(0xA80011, *near, 7000), "A80011",
             "N123AB", "7000"),
            ("1090 non-ICAO", C.pair(0x0A8012, *near, 7000, df=18, ca=1), "~0A8012", "", "7000"),
            ("1090 no altitude", C.pair_without_altitude(0xA80013, *near), "A80013", "", ""),
            ("UAT ICAO", [C.uat(0xA80014, *near, callsign="N55")], "A80014", "N55", "5000"),
            ("UAT non-ICAO", [C.uat(0xA80015, *near, qualifier=1, callsign="N56")], "~A80015", "N56", "5000"),
            ("UAT on ground", [C.uat(0xA80016, *near, airground=2, vel_a=20, vel_b=0, callsign="N57")], "A80016",
             "N57", ""),
            ("UAT squawk only", [C.uat(0xA80017, *near, callsign="4321", flight_id=False)], "A80017", "", "5000"),
        ]
        for label, datagrams, ident, callsign, alt in cases:
            for name in C.NAMES:
                got = self.lines(name, datagrams)
                self.assertEqual(len(got["T"]), 1, (name, label))
                utc, i, cs, lat, lon, a = got["T"][0]
                self.assertEqual((utc, i.upper(), cs, a), (str(UTC0), ident, callsign, alt), (name, label))
                self.assertLess(F.dist_nm((float(lat), float(lon)), near), 0.01, (name, label))

    def test_ownship_altitude(self):
        for own_kw, alt in (({"alt_ft": -1000}, "-1000"), ({"alt_ft": 4475}, "4475"), ({"alt_ft": None}, "")):
            for name in C.NAMES:
                got = self.lines(name, [], **own_kw)
                self.assertEqual(got["O"][0][3], alt, (name, own_kw))

    def test_ownship_on_the_ground(self):
        # The header was ambiguous (this check first expected a blank). Resolved in SPECIFICATION-DECISIONS 6: the
        # ownship line carries the ownship's reported altitude whenever one is known; "blank on the ground" is for
        # traffic lines. The header now says so.
        for name in C.NAMES:
            got = self.lines(name, [], alt_ft=4475, airborne=False)
            self.assertEqual(got["O"][0][3], "4475", name)

    def test_utc_limits(self):
        # SB_FLIGHT_MIN_UTC is the first second of 2000 (inside), SB_FLIGHT_MAX_UTC the first second of 3000
        # (outside: "to the end of 2999"); the doubles just below and at each.
        for utc, want in ((946684800.0, "946684800"), (C.before(946684800.0), None), (946684799.0, None),
                          (C.before(32503680000.0), "32503679999"), (32503680000.0, None)):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, [C.own()], 10.0)
                text = b.flight_points(10.5, utc)
                if want is None:
                    self.assertEqual(text, "", (name, repr(utc)))
                else:
                    self.assertEqual(parse(text)["O"][0][0], want, (name, repr(utc)))


class TestPointsBuffer(unittest.TestCase):
    """REQ-P4C-LOG-BUFFER (C core): whole lines only, as many as fit in cap, in order (ownship first); returns the
    length written, NUL-terminated, nothing written at or beyond cap. Every cap from 0 to the full length + 2:
    the output is a subsequence of the full output's lines, and a missing line did not fit."""

    def test_every_cap(self):
        b = harness.c_bridge()
        C.feed(b, [C.own()] + C.pair(0xA80021, *F.offset(C.OWN, 10.0, 2.0), 7000) +
               C.pair(0xA80022, *F.offset(C.OWN, 100.0, 3.0), 8000) + C.pair(0xA80023, *F.offset(C.OWN, 200.0, 4.0)),
               10.0)
        b.tick(12.0)
        full = b.flight_points(12.0, UTC0)
        lines = full.splitlines(keepends=True)
        self.assertEqual(len(lines), 4, full)
        for cap in range(0, len(full) + 3):
            rc, raw = C.with_sentinel(cap, lambda r, n: b.lib.sb_flight_points(b.buf, 12.0, float(UTC0), r, n))
            self.assertEqual(raw[cap:], b"\xAA" * 16, cap)
            if cap == 0:
                self.assertEqual(rc, 0)
                continue
            self.assertIn(b"\0", raw[:cap], cap)
            text = raw[:raw.index(b"\0")].decode()
            self.assertEqual(rc, len(text), cap)
            got = text.splitlines(keepends=True)
            it = iter(lines)
            self.assertTrue(all(g in it for g in got), (cap, text))           # a subsequence, in order
            if got:
                self.assertEqual(got[0], lines[0], cap)
            missing = [ln for ln in lines if ln not in got]
            if missing:
                self.assertGreater(len(text) + len(missing[0]) + 1, cap, (cap, text))
            else:
                self.assertGreaterEqual(cap, len(full) + 1)


# ------------------------------------------------------------------ sb_flight_export
def recorded_log(name):
    """A log written by sb_flight_points over 8 s of a flight: ownship climbing north, three traffic aircraft,
    the third first logged from the fourth second; one written per second as the platform does."""
    b = C.new(name)
    log = ""
    for k in range(8):
        now = 10.0 + k
        ownpos = (C.OWN[0] + 0.001 * k, C.OWN[1])
        dg = [C.own(*ownpos, alt_ft=4500 + 25 * k)]
        dg += [C.ident(0xA80031, F.chars("N123AB  "))] + C.pair(0xA80031, *F.offset(C.OWN, 45.0, 3.0), 7000)
        dg += [C.uat(0xA80032, *F.offset(C.OWN, 180.0, 5.0), qualifier=1, callsign="N7")]
        if k >= 3:
            dg += C.pair_without_altitude(0xA80033, *F.offset(C.OWN, 300.0, 6.0))
        C.feed(b, dg, now, step=0.05)
        b.tick(now + 0.5)
        log += b.flight_points(now + 0.5, UTC0 + k)
    return log


class TestExportRoundTrip(unittest.TestCase):
    """REQ-P4C-EXPORT-GPX and REQ-P4C-EXPORT-KML: a log recorded by either bridge, exported by either exporter, is a
    schema-valid GPX 1.1 document with one track for ownship then one per aircraft in the order first logged,
    each point at the logged position (to 1e-5 degrees), elevation feet x 0.3048 (to 0.05 m) and none when the
    altitude is blank, time the logged UTC second in ISO 8601 with Z; and a KML 2.2 document whose coordinates
    hold every logged point (lon, lat order) with metres for any altitude given. The return value is the number
    of tracks and first_utc the first ownship time."""

    def test_gpx_and_kml(self):
        for writer in C.NAMES:
            log = recorded_log(writer)
            got = parse(log)
            self.assertEqual(len(got["O"]), 8, writer)
            order = []
            for t in got["T"]:
                if t[1] not in order:
                    order.append(t[1])
            self.assertEqual(len(order), 3, (writer, order))
            for reader in C.NAMES:
                case = (writer, reader)
                tracks, first, gpx = export(reader, log.encode())
                self.assertEqual(F.validate_gpx(gpx), [], case)
                self.assertEqual((tracks, first), (4, UTC0), case)
                trks = gpx_tracks(gpx)
                self.assertEqual(len(trks), 4, case)
                wanted = [[(o[0], o[1], o[2], o[3]) for o in got["O"]]]
                wanted += [[(t[0], t[3], t[4], t[5]) for t in got["T"] if t[1] == ident] for ident in order]
                for trk, want in zip(trks, wanted):
                    pts = [p for seg in trk for p in seg]
                    self.assertEqual(len(pts), len(want), case)
                    for (lat, lon, ele, when), (utc, wlat, wlon, walt) in zip(pts, want):
                        self.assertLessEqual(abs(lat - float(wlat)), 1e-5, case)
                        self.assertLessEqual(abs(lon - float(wlon)), 1e-5, case)
                        self.assertEqual(when, iso(utc), case)
                        if walt == "":
                            self.assertIsNone(ele, case)
                        else:
                            self.assertAlmostEqual(float(ele), int(walt) * 0.3048, delta=0.05, msg=case)
                ktracks, kfirst, kml = export(reader, log.encode(), kml=True)
                self.assertEqual((ktracks, kfirst), (4, UTC0), case)
                errors, _ = F.validate_kml(kml)
                self.assertEqual(errors, [], case)
                kp = kml_points(kml)
                for utc, wlat, wlon, walt in [w for track in wanted for w in track]:
                    near = [p for p in kp if abs(p[0] - float(wlon)) <= 1e-5 and abs(p[1] - float(wlat)) <= 1e-5]
                    self.assertTrue(near, (case, wlat, wlon))
                    if walt and any(p[2] is not None for p in near):
                        self.assertTrue(any(p[2] is not None and abs(p[2] - int(walt) * 0.3048) <= 0.05
                                            for p in near), (case, wlat, wlon, walt, near))


class TestExportEdges(unittest.TestCase):
    """REQ-P4C-EXPORT-EDGES: negative pressure altitude (-1000 ft is -304.8 m); a traffic track splits into a new
    segment only after a gap longer than 60 s (60 s same segment, 61 s new); SB_FLIGHT_MAX_AIRCRAFT 256 (255,
    256 and 257 aircraft give 256, 257 and 257 tracks, and the 257th aircraft first logged is the one left out);
    an unterminated last line is skipped; a log without an ownship point gives 0 and writes nothing; first_utc is
    the first ownship time even when a traffic line comes first."""

    def test_negative_altitude(self):
        log = f"O,{UTC0},33.5,-112.0,-1000\nO,{UTC0 + 1},33.5001,-112.0,-975\n".encode()
        for name in C.NAMES:
            pts = gpx_tracks(export(name, log)[2])[0][0]
            self.assertAlmostEqual(float(pts[0][2]), -304.8, delta=0.05, msg=name)
            self.assertAlmostEqual(float(pts[1][2]), -297.18, delta=0.05, msg=name)

    def test_traffic_gap(self):
        log = "".join(f"O,{UTC0 + s},33.5,-112.0,1000\nT,{UTC0 + s},A80040,N1,33.51,-112.01,3000\n"
                      for s in (0, 60, 121, 122))
        for name in C.NAMES:
            trks = gpx_tracks(export(name, log.encode())[2])
            self.assertEqual([len(s) for s in trks[1]], [2, 2], name)

    def test_max_aircraft(self):
        for count, tracks in ((255, 256), (256, 257), (257, 257)):
            log = f"O,{UTC0},33.5,-112.0,1000\n" + "".join(
                f"T,{UTC0},{0xD00000 + i:06X},N{i},{30.0 + i * 0.01:.6f},-112.010000,3000\n" for i in range(count))
            for name in C.NAMES:
                n, _, gpx = export(name, log.encode())
                trks = gpx_tracks(gpx)
                self.assertEqual((n, len(trks)), (tracks, tracks), (name, count))
                lats = [round(trk[0][0][0], 2) for trk in trks[1:]]
                self.assertEqual(lats, [round(30.0 + i * 0.01, 2) for i in range(tracks - 1)], (name, count))

    def test_unterminated_last_line(self):
        good = f"O,{UTC0},33.5,-112.0,1000\nT,{UTC0},A80041,N1,33.51,-112.01,3000\n"
        for tail in (f"T,{UTC0 + 1},A80041,N1,33.52,-112.01,3000", f"O,{UTC0 + 1},33.6,-112.0,1000"):
            for name in C.NAMES:
                self.assertEqual(export(name, (good + tail).encode()), export(name, good.encode()), (name, tail))
                self.assertNotEqual(export(name, (good + tail + "\n").encode()), export(name, good.encode()), name)

    def test_no_ownship(self):
        log = f"T,{UTC0},A80042,N1,33.51,-112.01,3000\nT,{UTC0 + 1},A80042,N1,33.52,-112.01,3000\n".encode()
        for name in C.NAMES:
            for kml in (False, True):
                n, _, text = export(name, log, kml)
                self.assertEqual((n, text), (0, ""), (name, kml))

    def test_first_utc(self):
        # Whether a traffic line before the first ownship line is exported is not documented: only first_utc is
        # checked here.
        log = f"T,{UTC0 - 5},A80043,N1,33.51,-112.01,3000\nO,{UTC0},33.5,-112.0,1000\nO,{UTC0 + 9},33.5,-112.0,1000\n"
        for name in C.NAMES:
            for kml in (False, True):
                self.assertEqual(export(name, log.encode(), kml)[1], UTC0, (name, kml))


class TestExportSchemaLimits(unittest.TestCase):
    """REQ-P4C-EXPORT-SCHEMA: the exports stay schema-valid at the edges of their value spaces. GPX longitudeType is
    -180 <= lon < 180, so a logged longitude of exactly 180 (a valid line: the same meridian as -180) must not be
    written as 180; a KML LineString needs two or more tuples, so a one-point track or segment (ownship seen once,
    an aircraft seen once, an aircraft split by a gap into single points) must not become a LineString."""

    def test_longitudes_near_180_in_gpx(self):
        log = f"O,{UTC0},33.5,179.999990,1000\nO,{UTC0 + 2},33.5,-179.999990,1000\nO,{UTC0 + 3},33.5,-180.000000,1000\n"
        for name in C.NAMES:
            self.assertEqual(F.validate_gpx(export(name, log.encode())[2]), [], name)

    def test_longitude_180_in_gpx(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6).
        # SUSPECTED DEFECT: GPX 1.1 gpx.xsd longitudeType is -180.0 <= value < 180.0. A target exactly on the
        # antimeridian (CPR longitude code 0 there; docs/Decoder-Spec.md subtracts 360 only above 180) is logged
        # by sb_flight_points as "180.000000", and both exporters write it as trkpt lon="180.000000": expected a
        # schema-valid document (-180.000000, or the point left out); observed lon="180.000000" (both bridges,
        # both exporters).
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, [C.own(33.5, 179.96)] + C.pair(0xA80060, 33.5, 180.0, 7000), 10.0)
            b.tick(11.0)
            recorded = b.flight_points(11.0, UTC0)
            for reader in C.NAMES:
                self.assertEqual(F.validate_gpx(export(reader, recorded.encode())[2]), [], (name, reader, recorded))

    def test_single_points_in_kml(self):
        log = (f"O,{UTC0},33.5,-112.0,1000\nT,{UTC0},A80050,N1,33.51,-112.01,3000\n"
               f"T,{UTC0},A80051,N2,33.52,-112.01,3000\nT,{UTC0 + 70},A80051,N2,33.53,-112.01,3000\n")
        for name in C.NAMES:
            errors, _ = F.validate_kml(export(name, log.encode(), kml=True)[2])
            self.assertEqual(errors, [], name)


if __name__ == "__main__":
    unittest.main()
