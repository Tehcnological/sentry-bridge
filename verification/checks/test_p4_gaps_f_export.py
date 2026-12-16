"""Pass-4 gap checks, sbcore part 2 (author F): flight log points, log parsing and GPX/KML export, and the JSON
helpers (EFB announcements, Sentry settings). Input: gaps/requirement-gaps-sbcore-2.md; the other groups are in
test_p4_gaps_f.py.

Every check names its evidence class in its docstring (independent, documented requirement, proposed requirement;
see test_p4_gaps_f.py). Expected values come from the cited statements: GPX 1.1 and KML 2.2 (schemas), RFC 8259,
UTC calendar times from Python's datetime, core/sbcore.h and SPECIFICATION-DECISIONS.md, or the gap list.
"""
import ctypes
import datetime
import re
import unittest
import xml.etree.ElementTree as ET

import harness
import p4c_common as C
from test_p4_flightlog import export, gpx_tracks, parse
from independent import p4c_formats as F

UTC0 = 1765432100
MIN_UTC, MAX_UTC = 946684800, 32503680000      # core/sbcore.h SB_FLIGHT_MIN_UTC, SB_FLIGHT_MAX_UTC
BASE = f"O,{UTC0},33.5,-112.0,1000\n"
GPX, KML = "{%s}" % F.GPX_NS, "{%s}" % F.KML_NS


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def points_per_track(name, log):
    """Number of GPX trkpts in each track (ownship first); [] when the export writes nothing."""
    n, _, text = export(name, log.encode())
    if not text:
        return []
    return [sum(len(seg) for seg in trk) for trk in gpx_tracks(text)]


def o_line(utc=UTC0 + 1, lat="33.6", lon="-112.0", alt="1000"):
    return f"O,{utc},{lat},{lon},{alt}"


def t_line(utc=UTC0, ident="A80040", cs="N1", lat="33.51", lon="-112.01", alt="3000"):
    return f"T,{utc},{ident},{cs},{lat},{lon},{alt}"


# ------------------------------------------------------------------ sb_flight_points
class TestFlightPointsAltitudeAge(unittest.TestCase):
    """FLIGHT-POINTS. core/sbcore.h (traffic lines for reported targets within SB_FLIGHT_NM; alt blank when
    unknown); SPECIFICATION-DECISIONS 4 (altitude stops stale_s after its own last update, exactly stale_s still
    fresh) and 6. The 10 NM limit is checked at the nearest representable positions by
    test_p4_flightlog.TestTrafficRadius; no input lies exactly on it."""

    def test_altitude_exactly_stale(self):
        """Evidence: documented requirement. Pressure altitude last at 10.25 (TC 11 pair), positions continue with
        GNSS height only (TC 20): the traffic line has "7000" at altitude age just under and exactly 15 s, and a
        blank altitude just over."""
        icao, pos = 0xA9B001, F.offset(C.OWN, 30.0, 3.0)
        for now, alt in C.around(10.25 + 15.0):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, C.pair(icao, *pos, 7000), 10.0)
                for t in (12.0, 15.0, 18.0, 21.0, 24.0):
                    C.feed(b, [C.own()] + C.pair(icao, *pos, 7000, tc=20), t)
                b.tick(now)
                got = parse(b.flight_points(now, UTC0))
                self.assertEqual(len(got["T"]), 1, (name, repr(now)))
                self.assertEqual(got["T"][0][5], "7000" if alt else "", (name, repr(now)))


# ------------------------------------------------------------------ log parsing
class TestFlightLogParsing(unittest.TestCase):
    """FLIGHT-LOG-PARSING. core/sbcore.h: line formats "O,utc,lat,lon,alt" and "T,utc,id,callsign,lat,lon,alt",
    id six hex digits after "~" for a non-ICAO address, utc from SB_FLIGHT_MIN_UTC to SB_FLIGHT_MAX_UTC,
    "Malformed lines ... are skipped". Field syntax and length limits are proposed. A candidate O line is added to
    a log with one ownship point (accepted: 2 ownship points, skipped: 1, never more); a candidate T line to the
    same log (accepted: one traffic point, skipped: none)."""

    def check_o(self, cases):
        bad = []
        for line, want in cases:
            for name in C.NAMES:
                got = points_per_track(name, BASE + line + "\n")[0] - 1
                if got != int(want):
                    bad.append((name, line, want, got))
        self.assertEqual(bad, [], "(impl, O line, accepted, extra ownship points)")

    def check_t(self, cases, base=BASE, already=0):
        """already: traffic points in base."""
        bad = []
        for line, want in cases:
            for name in C.NAMES:
                got = sum(points_per_track(name, base + line + "\n")[1:]) - already
                if got != int(want):
                    bad.append((name, line, want, got))
        self.assertEqual(bad, [], "(impl, T line, accepted, traffic points)")

    def test_utc_range(self):
        """Evidence: documented requirement. utc from SB_FLIGHT_MIN_UTC inclusive to SB_FLIGHT_MAX_UTC exclusive, in
        O and T lines: MIN - 1, MIN, MAX - 1, MAX."""
        self.check_o([(o_line(MIN_UTC - 1), False), (o_line(MIN_UTC), True), (o_line(MAX_UTC - 1), True),
                      (o_line(MAX_UTC), False)])
        self.check_t([(t_line(MIN_UTC - 1), False), (t_line(MIN_UTC), True), (t_line(MAX_UTC - 1), True),
                      (t_line(MAX_UTC), False)])

    def test_utc_syntax(self):
        """Evidence: proposed requirement. utc is digits only, at most 12 characters, leading zeros allowed: 12
        characters with leading zeros accepted, 13 skipped; sign, fraction, empty and a letter skipped."""
        self.check_o([("O,001765432101,33.6,-112.0,1000", True), ("O,000946684800,33.6,-112.0,1000", True),
                      ("O,0001765432101,33.6,-112.0,1000", False), (o_line("+1765432101"), False),
                      (o_line("-1765432101"), False), (o_line("1765432101.0"), False), (o_line(""), False),
                      (o_line("17654321O1"), False)])
        self.check_t([(t_line("001765432100"), True), (t_line("0001765432100"), False)])

    def test_field_count(self):
        """Evidence: documented requirement. Exactly the documented fields: O with 4 or 6 fields and T with 6 or 8
        skipped; 5 and 7 accepted."""
        self.check_o([(o_line(), True), (o_line() + ",5", False), ("O,1765432101,33.6,-112.0", False)])
        self.check_t([(t_line(), True), (t_line() + ",5", False), ("T,1765432100,A80040,N1,33.51,-112.01", False)])

    def test_id(self):
        """Evidence: documented requirement. id is six hex digits, optionally after "~": 6 digits and "~" + 6
        accepted; 5 or 7 digits, a non-hex digit, "~~" and a trailing "~" skipped."""
        self.check_t([(t_line(ident="A80040"), True), (t_line(ident="~A80040"), True), (t_line(ident="0A9F3C"), True),
                      (t_line(ident="A8004"), False), (t_line(ident="A800400"), False), (t_line(ident="A8004G"), False),
                      (t_line(ident="~~A80040"), False), (t_line(ident="A80040~"), False), (t_line(ident=""), False)])

    def test_id_lower_case(self):
        """Evidence: proposed requirement. id hex digits are upper case: "a80040" skipped."""
        self.check_t([(t_line(ident="a80040"), False)])

    def test_callsign(self):
        """Evidence: proposed requirement. Call sign 0 to 8 characters of A-Z and 0-9: empty, 1, 8 accepted; 9
        characters, '.', a space and lower case skipped."""
        self.check_t([(t_line(cs=""), True), (t_line(cs="N"), True), (t_line(cs="ABCDEFGH"), True),
                      (t_line(cs="12345678"), True), (t_line(cs="ABCDEFGHI"), False), (t_line(cs="N12.3"), False),
                      (t_line(cs="N 123"), False), (t_line(cs="n123"), False)])

    def test_number_syntax(self):
        """Evidence: proposed requirement. lat and lon: optional leading minus, at least one digit, optionally a point
        and at least one digit: "12.", ".5", "-", "", "+33.6" and "3e1" skipped; "33", "-33.6" accepted."""
        good = [(o_line(lat="33"), True), (o_line(lat="-33.6"), True), (o_line(lon="-112"), True)]
        bad = [(o_line(lat=v), False) for v in ("12.", ".5", "-", "", "+33.6", "3e1")]
        bad += [(o_line(lon=v), False) for v in ("112.", ".5", "-", "", "+112.0")]
        self.check_o(good + bad)
        self.check_t([(t_line(lat="12."), False), (t_line(lon=".5"), False), (t_line(lat=""), False)])

    def test_number_length(self):
        """Evidence: proposed requirement. lat and lon at most 12 characters: 12 accepted, 13 skipped."""
        self.check_o([(o_line(lat="-33.12345678"), True), (o_line(lat="-33.123456789"), False),
                      (o_line(lon="-112.1234567"), True), (o_line(lon="-112.12345678"), False)])

    def test_coordinate_range(self):
        """Evidence: proposed requirement. |lat| <= 90 and |lon| <= 180, both inclusive (every line sb_flight_points
        can write is accepted): 90, -90, -180, 180 accepted; one millionth beyond skipped."""
        self.check_o([(o_line(lat="90"), True), (o_line(lat="-90.000000"), True), (o_line(lat="90.000001"), False),
                      (o_line(lat="-90.000001"), False), (o_line(lon="-180.000000"), True), (o_line(lon="180"), True),
                      (o_line(lon="180.000001"), False), (o_line(lon="-180.000001"), False)])
        self.check_t([(t_line(cs="ABCDEFGH", lat="90.000000", lon="-180.000000"), True)])

    def test_altitude(self):
        """Evidence: proposed requirement. alt empty, or an optional minus and digits, at most 6 characters: "",
        "-1000", "100000", "-99999" accepted; "1000000", "-100000", "1.5", "1e3", "+100" skipped."""
        self.check_o([(o_line(alt=v), True) for v in ("", "-1000", "100000", "-99999")] +
                     [(o_line(alt=v), False) for v in ("1000000", "-100000", "1.5", "1e3", "+100")])

    def test_skipped_line_of_an_existing_track(self):
        """Evidence: documented requirement. A malformed line for a track that already has a point yields nothing:
        not a partly read point, not a repeat of the previous point (T with latitude 91, "12.", 8 fields; O with
        latitude 91)."""
        base = BASE + t_line() + "\n"
        self.check_t([(t_line(utc=UTC0 + 1, lat="91"), False), (t_line(utc=UTC0 + 1, lat="12."), False),
                      (t_line(utc=UTC0 + 1) + ",5", False), (t_line(utc=UTC0 + 1, lat="33.52"), True)],
                     base=base, already=1)
        self.check_o([(o_line(lat="91"), False)])


# ------------------------------------------------------------------ export
class TestExportTimestamps(unittest.TestCase):
    """EXPORT-TIMESTAMPS. GPX 1.1 time is xsd:dateTime; core/sbcore.h utc range 2000-01-01 to the end of 2999.
    Expected times from Python's datetime (proleptic Gregorian, UTC)."""

    TIME = re.compile(r"<time>([^<]*)</time>")

    def test_every_day(self):
        """Evidence: independent. One ownship point per day from 2000-01-01 to 2999-12-31, at a time of day that
        varies from day to day (seconds (7919 * day) mod 86400): every GPX trkpt time is the UTC date and time,
        YYYY-MM-DDTHH:MM:SSZ."""
        days = (MAX_UTC - MIN_UTC) // 86400
        self.assertEqual(days, 365243)
        step = 40000
        for name in C.NAMES:
            for start in range(0, days, step):
                utcs = [MIN_UTC + d * 86400 + (d * 7919) % 86400 for d in range(start, min(start + step, days))]
                log = "".join(f"O,{u},33.5,-112.0,1000\n" for u in utcs)
                _, first, text = export(name, log.encode())
                got = self.TIME.findall(text)
                self.assertEqual(first, utcs[0], name)
                self.assertEqual(got[0], iso(utcs[0]), (name, "metadata time"))
                bad = [(u, g) for u, g in zip(utcs, got[1:]) if g != iso(u)]
                self.assertEqual((len(got) - 1, bad[:5]), (len(utcs), []), (name, start))

    def test_boundary_days_and_document_name(self):
        """Evidence: independent. 00:00:00 and 23:59:59 on 2000-01-31, 2000-02-29, 2000-03-01 to 2000-03-07,
        2000-07-01, 2000-12-01, 2100-03-01, 2400-03-01, 2800-03-01 and 2999-12-31: the trkpt time, the GPX
        metadata name and the KML document name carry that date and time."""
        days = [datetime.date(2000, 1, 31), datetime.date(2000, 2, 29)] + \
            [datetime.date(2000, 3, d) for d in range(1, 8)] + \
            [datetime.date(*d) for d in ((2000, 7, 1), (2000, 12, 1), (2100, 3, 1), (2400, 3, 1), (2800, 3, 1),
                                         (2999, 12, 31))]
        for day in days:
            midnight = (day - datetime.date(1970, 1, 1)).days * 86400
            for u in (midnight, midnight + 86399):
                want = iso(u)
                self.assertTrue(want.startswith(day.isoformat()), want)
                for name in C.NAMES:
                    log = f"O,{u},33.5,-112.0,1000\n".encode()
                    gpx = ET.fromstring(export(name, log)[2])
                    self.assertIn(want, gpx.findtext(f"{GPX}metadata/{GPX}name"), (name, want))
                    self.assertEqual(gpx.find(f".//{GPX}trkpt").findtext(f"{GPX}time"), want, (name, want))
                    kml = ET.fromstring(export(name, log, kml=True)[2])
                    self.assertIn(want, kml.findtext(f"{KML}Document/{KML}name"), (name, want))


class TestExportTrackNames(unittest.TestCase):
    """EXPORT-TRACK-NAMES (proposed; core/sbcore.h says only "one per aircraft")."""

    def test_names(self):
        """Evidence: proposed requirement. "<callsign> <id>" with one space, the first non-empty call sign logged
        whatever its length (1 character "N", later "XY" ignored; empty then "AB"); "<id>" with none logged."""
        log = BASE + "".join(ln + "\n" for ln in (
            t_line(ident="A80040", cs="N"), t_line(UTC0 + 1, ident="A80040", cs="XY"),
            t_line(ident="A80041", cs=""), t_line(UTC0 + 1, ident="A80041", cs="AB"),
            t_line(ident="A80043", cs=""), t_line(UTC0 + 1, ident="A80043", cs="")))
        want = ["N A80040", "AB A80041", "A80043"]
        for name in C.NAMES:
            gpx = ET.fromstring(export(name, log.encode())[2])
            self.assertEqual([t.findtext(f"{GPX}name") for t in gpx.findall(f"{GPX}trk")][1:], want, name)
            kml = ET.fromstring(export(name, log.encode(), kml=True)[2])
            self.assertEqual([p.findtext(f"{KML}name") for p in kml.iter(f"{KML}Placemark")][1:], want, name)


class TestExportSegments(unittest.TestCase):
    """EXPORT-SEGMENTS. core/sbcore.h SB_FLIGHT_GAP_S 60 ("a longer gap ... starts a new segment"); equal and
    earlier times are proposed rules."""

    def segments(self, seconds):
        log = BASE + "".join(t_line(UTC0 + s, lat=f"{33.51 + k * 0.001:.6f}") + "\n" for k, s in enumerate(seconds))
        return {name: [len(seg) for seg in gpx_tracks(export(name, log.encode())[2])[1]] for name in C.NAMES}

    def test_gap_60_and_61(self):
        """Evidence: documented requirement. Traffic points at +0, +60, +121 s: a gap of 60 s keeps the segment, 61 s
        starts one: segments of 2 and 1 points."""
        self.assertEqual(self.segments((0, 60, 121)), {"python": [2, 1], "c": [2, 1]})

    def test_equal_and_earlier_times(self):
        """Evidence: proposed requirement. Traffic points at +0, +0, +1, +0 s: the same whole second stays in the
        segment, an earlier time starts one: segments of 3 and 1 points."""
        self.assertEqual(self.segments((0, 0, 1, 0)), {"python": [3, 1], "c": [3, 1]})


class TestExportCoordinates(unittest.TestCase):
    """EXPORT-COORDINATES. GPX 1.1 longitudeType -180 <= lon < 180 and SPECIFICATION-DECISIONS 6 (180 written as
    -180); KML 2.2 coordinates lon,lat[,alt], altitude in metres."""

    LOG = BASE + "".join(ln + "\n" for ln in (
        t_line(UTC0, ident="A80050", lat="33.510000", alt="2000"), t_line(UTC0 + 1, ident="A80050", lat="33.520000", alt=""),
        t_line(UTC0 + 100, ident="A80050", lat="33.530000", alt="1000")))

    def test_gpx_longitude_180(self):
        """Evidence: independent. A logged longitude of exactly 180 (O and T lines) is written as -180."""
        log = f"O,{UTC0},33.5,180.000000,1000\n" + t_line(lon="180") + "\n"
        for name in C.NAMES:
            trks = gpx_tracks(export(name, log.encode())[2])
            self.assertEqual([trk[0][0][1] for trk in trks], [-180.0, -180.0], name)

    def kml_tuples(self, name):
        kml = ET.fromstring(export(name, self.LOG.encode(), kml=True)[2])
        out = []
        for c in kml.iter(f"{KML}coordinates"):
            out += F.kml_tuples(c.text or "")
        return out

    def test_kml_altitude_metres(self):
        """Evidence: independent. Every coordinate tuple is lon,lat,alt; known altitudes are feet x 0.3048 metres
        (2000 ft 609.6 m, 1000 ft 304.8 m), including both tuples of the one-point segment that ends the track
        (the point and the repeat that closes it)."""
        for name in C.NAMES:
            tuples = self.kml_tuples(name)
            self.assertTrue(all(len(t) == 3 for t in tuples), (name, tuples))
            for lat, metres, count in (("33.510000", 609.6, None), ("33.530000", 304.8, 2)):
                alts = [float(t[2]) for t in tuples if t[1] == lat]
                if count:
                    self.assertEqual(len(alts), count, (name, lat))
                self.assertTrue(alts and all(abs(a - metres) <= 0.05 for a in alts), (name, lat, alts))

    def test_kml_altitude_text(self):
        """Evidence: proposed requirement. The altitude has one decimal ("609.6", "304.8") and is "0.0" when unknown."""
        for name in C.NAMES:
            tuples = self.kml_tuples(name)
            self.assertTrue(all(re.fullmatch(r"-?\d+\.\d", t[2]) for t in tuples if t[1] != "33.500000"), name)
            self.assertEqual({t[2] for t in tuples if t[1] == "33.520000"}, {"0.0"}, name)
            self.assertEqual({t[2] for t in tuples if t[1] == "33.530000"}, {"304.8"}, name)


# ------------------------------------------------------------------ JSON helpers
LIB = harness.lib()


def c_announce(data, cap=64, fill=b"\xAA"):
    app = ctypes.create_string_buffer(fill * (cap + 8), cap + 8)
    port = LIB.sb_parse_announce(data, len(data), app, cap)
    return port, app.raw


def py_announce(data):
    import bridge
    return bridge.parse_announce(data)


def c_power(data, n=None):
    return LIB.sb_power_savings_on(data, len(data) if n is None else n)


def py_power(text):
    import bridge
    return bridge.power_savings_on(text)


WS = ("\t", "\r", "\n", " ")


class TestJsonWhitespace(unittest.TestCase):
    """JSON-WHITESPACE. RFC 8259 section 2: insignificant whitespace (space, tab, LF, CR) may precede or follow any
    of the six structural characters."""

    def test_announcement(self):
        """Evidence: independent. Each whitespace character before the object, before every colon and around every
        structural character: port 4000 and App "X" (C and Python)."""
        for w in WS:
            docs = [w + '{"App":"X","GDL90":{"port":4000}}',
                    '{"App"' + w + ':"X","GDL90"' + w + ':{"port"' + w + ':4000}}',
                    w.join(['', '{', '"App"', ':', '"X"', ',', '"GDL90"', ':', '{', '"port"', ':', '4000', '}', '}', ''])]
            for doc in docs:
                data = doc.encode()
                port, raw = c_announce(data)
                self.assertEqual((port, raw[:raw.index(b"\0")]), (4000, b"X"), repr(doc))
                self.assertEqual(py_announce(data), ("X", 4000), repr(doc))

    def test_settings(self):
        """Evidence: independent. The same for Power.powerSavings true: 1 (C), True (Python)."""
        for w in WS:
            for doc in (w + '{"Power":{"powerSavings":true}}', '{"Power"' + w + ':{"powerSavings"' + w + ':true}}',
                        w.join(['', '{', '"Power"', ':', '{', '"powerSavings"', ':', 'true', '}', '}', ''])):
                self.assertEqual(c_power(doc.encode()), 1, repr(doc))
                self.assertIs(py_power(doc), True, repr(doc))


class TestAnnounceStructure(unittest.TestCase):
    """ANNOUNCE-STRUCTURE. RFC 8259 (an object starts with "{"; a member name is a string followed by ":");
    core/sbcore.h sb_parse_announce; docs/Sentry-Protocol.md announcement example. The lenient result for non-JSON
    such as {""GDL90":{"port":4000}} is left to the owner and not checked."""

    def test_structure(self):
        """Evidence: independent. A first non-whitespace character other than "{" is rejected; a string value equal
        to "GDL90" is not the key: {"App":"GDL90","GDL90":{"port":4000}} gives 4000 and App "GDL90", while
        {"App":"GDL90","X":{"port":4000}} and {"App":"GDL90"} give no port."""
        for doc, port, app in (('x{"App":"A","GDL90":{"port":4000}}', -1, None),
                               ('[{"App":"A","GDL90":{"port":4000}}]', -1, None),
                               (' {"App":"A","GDL90":{"port":4000}}', 4000, "A"),
                               ('{"App":"GDL90","GDL90":{"port":4000}}', 4000, "GDL90"),
                               ('{"App":"GDL90","X":{"port":4000}}', -1, None),
                               ('{"X":"GDL90","Y":{"port":4000}}', -1, None),
                               ('{"App":"GDL90"}', -1, None)):
            data = doc.encode()
            got, raw = c_announce(data)
            self.assertEqual(got, port, doc)
            self.assertEqual(py_announce(data)[1], None if port < 0 else port, doc)
            if app is not None:
                self.assertEqual(raw[:raw.index(b"\0")].decode(), app, doc)
                self.assertEqual(py_announce(data)[0], app, doc)


def announce_doc(app_json):
    return b'{"App":"' + app_json + b'","GDL90":{"port":4000}}'


class TestAnnounceAppName(unittest.TestCase):
    """ANNOUNCE-APP-NAME. core/sbcore.h sb_parse_announce: app gets the name as printable ASCII, no backslash,
    truncated to app_cap - 1; RFC 8259 section 7 (\\uXXXX is exactly four hex digits, either case). Handling of
    invalid escapes and "empty when rejected" are proposed (the cited tools/libfuzzer/fuzz_helpers.c is not in this
    copy)."""

    def check(self, cases, python=True):
        bad = []
        for app_json, want in cases:
            data = announce_doc(app_json)
            for cap in (1, 2, 4, 64):
                port, raw = c_announce(data, cap)
                text = raw[:raw.index(b"\0")] if b"\0" in raw[:cap] else None
                if port != 4000 or text is None or text.decode("latin-1") != want[:cap - 1] or raw[cap:] != b"\xAA" * 8:
                    bad.append(("c", app_json, cap, port, raw[:cap + 8]))
            if python and py_announce(data) != (want, 4000):
                bad.append(("python", app_json, py_announce(data)))
        self.assertEqual(bad, [])

    def test_rfc_escapes(self):
        """Evidence: independent. \\u0041 then "1" is "A1" (a fifth hex digit is a literal); \\u0039 is "9";
        \\u004A and \\u004a are "J"."""
        self.check([(rb"\u00411", "A1"), (rb"\u0039", "9"), (rb"\u004A", "J"), (rb"\u004a", "J"),
                    (rb"x\u0041\u0042y", "xABy")])

    def test_printable_ascii_only(self):
        """Evidence: documented requirement. Decoded characters outside 0x20-0x7E and backslash are dropped
        (\\u00e9, \\u007f, \\u005c, \\u001f); "~" (0x7E) and " " (0x20) are kept."""
        self.check([(rb"Caf\u00e9", "Caf"), (rb"a\u007fb", "ab"), (rb"a\u005cb", "ab"), (rb"a\\b", "ab"),
                    (rb"a\u001fb", "ab"), (b"A~B", "A~B"), (b"A B", "A B")])

    def test_invalid_escapes(self):
        """Evidence: decided (open items O8 and O9, after the closure phase). An App with an invalid escape (\\uZZZZ,
        \\u + NUL) is not valid JSON, so the result is not specified, but it may not be a plausible wrong value:
        the announcement is rejected (the Python bridge rejects it; since open item O11 the C core reads the whole
        top-level object and rejects it too), or the port is the one written and the label holds only characters of
        the text, in order. Changed after the closure phase: this pinned C's earlier reading ("ZZZZ", "0041")."""
        self.check_unspecified([rb"\uZZZZ", b"\\u\x000041"])

    def check_unspecified(self, texts):
        for text in texts:
            port, raw = c_announce(announce_doc(text), 64)
            label = raw[:raw.index(b"\0")]
            self.assertIn(port, (-1, 4000), text)
            if port == -1:
                self.assertEqual(label, b"", text)
            rest = iter(text.replace(b"\\", b""))
            self.assertTrue(all(ch in rest for ch in label), (text, label))   # a subsequence of the text

    def test_incomplete_escape_at_end_of_string(self):
        """Evidence: decided (open items O8 and O9, after the closure phase). App "X\\u12" is not valid JSON, so its
        label is not specified, but it may not be a plausible wrong value: the announcement is rejected, or the port
        is the one written and the label holds only printable ASCII characters of the announced text, in their order.
        Changed after the closure phase: this was an expected failure pinning the proposed reading "X12"; since
        open item O11 the C core rejects these announcements, as the Python bridge does."""
        self.check_unspecified([rb"X\u12", rb"X\u1", rb"X\u", rb"X\u12Z"])

    def test_rejected_clears_app(self):
        """Evidence: proposed requirement. A rejected announcement leaves app empty (NUL first) in a pre-filled
        buffer, for app_cap 1 and 64."""
        for data in (b"[]", b'{"App":"X"}', b'{"App":"X","GDL90":{"port":0}}', b"x"):
            for cap in (1, 64):
                port, raw = c_announce(data, cap, fill=b"Q")
                self.assertEqual((port, raw[0]), (-1, 0), (data, cap))


class TestPowerSavings(unittest.TestCase):
    """POWER-SAVINGS. core/sbcore.h sb_power_savings_on: "1, 0, or -1"; RFC 8259 literals true and false."""

    def test_partial_literals(self):
        """Evidence: independent. A value that only starts like a literal is no boolean: "tru}" and "fals}" give -1
        (Python None), also when len ends the data just after "tru" of a buffer holding "true"."""
        for doc in ('{"Power":{"powerSavings":tru}}', '{"Power":{"powerSavings":fals}}'):
            self.assertEqual(c_power(doc.encode()), -1, doc)
            self.assertIsNone(py_power(doc), doc)
        full = b'{"Power":{"powerSavings":true}}'
        self.assertEqual(c_power(full, full.index(b"true") + 3), -1)
        full = b'{"Power":{"powerSavings":false}}'
        self.assertEqual(c_power(full, full.index(b"false") + 4), -1)

    def test_literal_at_end_of_data(self):
        """Evidence: reference implementation. sb_power_savings_on reads len bytes only and, like the Python bridge,
        reads the top-level Power object only when the document is whole: a buffer or a len that ends right after
        "true" or "false" is cut off and gives -1 (Python None); the whole document gives 1 or 0."""
        for lit, want in ((b"true", 1), (b"false", 0)):
            full = b'{"Power":{"powerSavings":' + lit + b"}}"
            end = full.index(lit) + len(lit)
            self.assertEqual(c_power(full, end), -1, lit)
            self.assertEqual(c_power(full[:end]), -1, lit)
            self.assertIsNone(py_power(full[:end].decode()), lit)
            self.assertEqual(c_power(full), want, lit)


if __name__ == "__main__":
    unittest.main()
