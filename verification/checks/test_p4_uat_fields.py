"""UAT ADS-B payload fields at their range boundaries.

Expected values: the field layout and formulas of docs/Decoder-Spec.md ("UAT ADS-B message data block"),
computed here from the text, cross-checked against the dump978 oracle wherever dump978 defines the field; the
payload-type rule of docs/Sentry-Protocol.md; GDL90 ICD Rev A for the EFB output (vectors/gdl90_icd_rev_a.json).
DO-282B itself is not in hand (verification/sources.json): conformance here means the documented layout plus
agreement with dump978, not a claim of DO-282B conformance.

Note on positions: the UAT latitude/longitude LSB (360 / 2^24 degrees) equals the GDL90 LSB (180 / 2^23), so the
GDL90 code of a UAT position is exact: latitude code = the 23-bit code (two's complement for the southern half),
longitude code = the 24-bit code.

Drivers: C sbd_decode_uat and Python uat.decode_mdb on corrected payloads, and both bridges end to end with
Sentry 0x24 frames (Reed-Solomon parity from reedsolo), read back with the ICD reader.
"""
import math
import unittest

import harness
from independent.uat_builder import Payload, pack, signed11

DEG = 180.0 / math.pi
BASE = dict(address=0xD00000, lat_raw=0x17D27D, lon_raw=0xB0A3D7, alt_raw=241, nic=8, airground=0,
            vel_a=signed11(100), vel_b=signed11(10), vv_raw=0, emitter=1, callsign="UATF", nacp=9,
            capability_flags=0x02)


def build(**kw):
    fields = dict(BASE)
    fields.update(kw)
    return pack(Payload(**fields))


def decoders(p):
    """Both production decoders on a corrected payload, as plain dicts (None = rejected)."""
    import uat
    c = harness.c_decode_uat(p)
    py = uat.decode_mdb(p)
    out = {}
    out["c"] = None if c is None else dict(
        type=c.payload_type, pos=(c.lat, c.lon) if c.has_pos else None, alt=c.alt_ft if c.has_alt else None,
        geo=bool(c.alt_geo), alt2=c.alt2_ft if c.has_alt2 else None, nic=c.nic, ag=c.airground,
        gs=c.gs_kt if c.has_gs else None, trk=c.track_deg if c.has_trk else None,
        tt=c.track_type, vs=c.vs_fpm if c.has_vs else None, ms=bool(c.has_ms), emitter=c.emitter)
    out["python"] = None if py is None else dict(
        type=py.payload_type, pos=None if py.lat is None else (py.lat, py.lon), alt=py.alt_ft, geo=bool(py.alt_geo),
        alt2=py.alt2_ft, nic=py.nic, ag=py.airground, gs=py.gs_kt, trk=py.track_deg, tt=py.track_type,
        vs=py.vs_fpm, ms=bool(py.has_ms), emitter=py.emitter)
    return out


def frame(p):
    return harness.sentry_uat_datagram(p)


def end_to_end(payloads, t0=10.0):
    """{name: {address: report}} after feeding the payloads (long blocks) to a fresh bridge of each kind."""
    out = {}
    for name, b in harness.both_bridges().items():
        for i, p in enumerate(payloads):
            b.feed(frame(p), harness.SENTRY, t0 + i * 0.01)
        out[name] = {r.address: r for r in harness.reports(b.tick(t0 + len(payloads) * 0.01 + 0.3))}
    return out


# ------------------------------------------------------------------ formulas from docs/Decoder-Spec.md
def spec_position(rlat, rlon):
    if not (rlat or rlon):
        return None
    lat = rlat * 360.0 / 16777216.0
    lon = rlon * 360.0 / 16777216.0
    return (lat - 180 if lat > 90.0 else lat), (lon - 360 if lon > 180.0 else lon)


def spec_altitude(raw):
    return None if raw == 0 else (raw - 1) * 25 - 1000


def spec_airborne_velocity(a, b, supersonic):
    """(gs, track) from the two 11-bit sign-and-magnitude fields."""
    ma, mb = a & 0x3FF, b & 0x3FF
    if not (ma and mb):
        return None, None
    mult = 4 if supersonic else 1
    ns = (ma - 1) * mult * (-1 if a & 0x400 else 1)
    ew = (mb - 1) * mult * (-1 if b & 0x400 else 1)
    gs = math.hypot(ns, ew)
    if not (ns or ew):
        return gs, None
    r = math.fmod(math.atan2(ew, ns) * DEG, 360.0)
    return gs, (r + 360.0 if r < 0 else r)


def spec_vertical_rate(v):
    mag = v & 0x1FF
    return None if mag == 0 else (mag - 1) * 64 * (-1 if v & 0x200 else 1)


def close(a, b):
    if a is None or b is None:
        return a is b
    return abs(a - b) <= 1e-9


class TestPayloadType(unittest.TestCase):
    """REQ-P4-UAT-PAYLOAD-TYPE (docs/Sentry-Protocol.md: a long message must carry payload type 1 to 10 and a
    basic one type 0; anything else is damaged). Boundaries: long 0 / 1 / 10 / 11 / 31, basic 0 / 1 / 31."""

    CASES = [(True, 0, False), (True, 1, True), (True, 2, True), (True, 10, True), (True, 11, False),
             (True, 31, False), (False, 0, True), (False, 1, False), (False, 10, False), (False, 31, False)]

    def test_decoders(self):
        bad = []
        for long, ptype, ok in self.CASES:
            p = build(mdb_type=ptype, long=long)
            for name, r in decoders(p).items():
                if (r is not None) != ok or (ok and r["type"] != ptype):
                    bad.append((name, long, ptype, ok, r and r["type"]))
            if (harness.c_decode_uat(harness.uat_block(p)) is not None) != ok:
                bad.append(("c raw block", long, ptype, ok))
        self.assertEqual(bad, [])

    def test_bridges(self):
        cases = [(ptype, ok) for long, ptype, ok in self.CASES if long]
        got = end_to_end([build(mdb_type=t, address=0xD10000 + t) for t, _ in cases])
        for name, reps in got.items():
            self.assertEqual(sorted(reps), sorted(0xD10000 + t for t, ok in cases if ok), name)


class TestPayloadTypeContents(unittest.TestCase):
    """REQ-P4-UAT-MS-AUXSV (docs/Decoder-Spec.md): mode status (emitter, call sign, NACp) only in payload types 1
    and 3; secondary altitude only in types 1, 2, 5 and 6. Every type 0-10 (0 as the basic message)."""

    def test_every_payload_type(self):
        bad = []
        for ptype in range(11):
            p = build(mdb_type=ptype, long=ptype != 0, sec_alt_raw=0x100, emitter=14)
            for name, r in decoders(p).items():
                want_ms, want_alt2 = ptype in (1, 3), ptype in (1, 2, 5, 6)
                if r["ms"] != want_ms or (want_ms and r["emitter"] != 14) or (not want_ms and r["emitter"]):
                    bad.append((name, ptype, "mode status", r["ms"], r["emitter"]))
                if (r["alt2"] is not None) != want_alt2 or (want_alt2 and r["alt2"] != spec_altitude(0x100)):
                    bad.append((name, ptype, "secondary altitude", r["alt2"]))
        self.assertEqual(bad, [])


class TestPosition(unittest.TestCase):
    """REQ-P4-UAT-LATLON: latitude 23 bits, longitude 24 bits, LSB 360 / 2^24 degrees; latitude above 90 and
    longitude above 180 wrap negative; both codes 0 is no position. Boundaries: 0, 1, the code below 90 / 180,
    exactly 90 / 180, the code above, the all-ones code."""

    LATS = (0, 1, 0x3FFFFF, 0x400000, 0x400001, 0x7FFFFF)
    LONS = (0, 1, 0x7FFFFF, 0x800000, 0x800001, 0xFFFFFF)

    def test_decoders_against_the_formula_and_dump978(self):
        bad = []
        payloads = [build(lat_raw=a, lon_raw=o) for a in self.LATS for o in self.LONS]
        rows = harness.dump978(payloads)
        for p, o, (a, lo) in zip(payloads, rows, [(a, o) for a in self.LATS for o in self.LONS]):
            want = spec_position(a, lo)
            if want is not None:     # dump978 agrees wherever a position exists (self-check of the formula)
                self.assertTrue(o["position_valid"] and close(o["lat"], want[0]) and close(o["lon"], want[1]),
                                (a, lo, o["lat"], o["lon"], want))
            for name, r in decoders(p).items():
                got = r["pos"]
                if (got is None) != (want is None) or (want and not (close(got[0], want[0]) and close(got[1], want[1]))):
                    bad.append((name, hex(a), hex(lo), want, got))
        self.assertEqual(bad, [])
        self.assertEqual(spec_position(0x400000, 0x800000), (90.0, 180.0))
        self.assertEqual(spec_position(0x400001, 0x800001)[0], -90.0 + 360.0 / 16777216.0)

    def test_gdl90_codes_end_to_end(self):
        """The reported codes equal the UAT codes (same LSB): latitude 0x400000 (90) stays 0x400000, a code above
        it becomes its southern two's complement, longitude 0x800000 (180) is the ICD's -180 code 0x800000."""
        cases = [(a, o) for a in self.LATS for o in self.LONS if a or o]
        addr = {c: 0xD20000 + i for i, c in enumerate(cases)}
        got = end_to_end([build(address=addr[c], lat_raw=c[0], lon_raw=c[1]) for c in cases])
        bad = []
        for name, reps in got.items():
            for (a, o), address in addr.items():
                want = (a if a <= 0x400000 else (a + 0x800000) & 0xFFFFFF, o)
                r = reps.get(address)
                if r is None or (r.lat_code, r.lon_code) != want:
                    bad.append((name, hex(a), hex(o), [hex(x) for x in want], r and (hex(r.lat_code), hex(r.lon_code))))
        self.assertEqual(bad, [])


class TestAltitude(unittest.TestCase):
    """REQ-P4-UAT-ALT: 12-bit altitude, 0 = none, else (code - 1) x 25 - 1000 ft. Boundaries 0, 1 (-1000 ft),
    2, 41 (0 ft), 0xFFE, 0xFFF (101350 ft). GDL90 (ICD 3.5.1.4): -1000 ft is 0x000, 101350 ft is 0xFFE, no
    altitude 0xFFF. Geometric altitude never goes in a traffic report (core/sbcore.h, sb_target alt_ft)."""

    CODES = (0, 1, 2, 41, 0xFFE, 0xFFF)

    def test_decoders(self):
        payloads = [build(alt_raw=c, alt_geo=g) for c in self.CODES for g in (0, 1)]
        rows = harness.dump978(payloads)
        bad = []
        for p, o, (c, g) in zip(payloads, rows, [(c, g) for c in self.CODES for g in (0, 1)]):
            want = spec_altitude(c)
            self.assertEqual(o["altitude"] if o["altitude_type"] else None, want, c)
            for name, r in decoders(p).items():
                if r["alt"] != want or (want is not None and r["geo"] != bool(g)):
                    bad.append((name, c, g, want, r["alt"], r["geo"]))
        self.assertEqual(bad, [])
        self.assertEqual((spec_altitude(1), spec_altitude(41), spec_altitude(0xFFF)), (-1000, 0, 101350))

    def test_barometric_codes_end_to_end(self):
        addr = {c: 0xD30000 + c for c in self.CODES}
        got = end_to_end([build(address=a, alt_raw=c, sec_alt_raw=0) for c, a in addr.items()])
        for name, reps in got.items():
            for c, a in addr.items():
                self.assertEqual(reps[a].alt_code, 0xFFF if c == 0 else c - 1, (name, c))

    def test_geometric_altitude_never_reported_as_pressure_altitude(self):
        """Primary geometric (the secondary is then barometric): the report holds no altitude or the secondary;
        primary barometric with a geometric secondary: the primary."""
        geo_only, geo_sec, baro_sec = 0xD3F001, 0xD3F002, 0xD3F003
        got = end_to_end([build(address=geo_only, alt_geo=1, alt_raw=401, sec_alt_raw=0),
                          build(address=geo_sec, alt_geo=1, alt_raw=401, sec_alt_raw=361),
                          build(address=baro_sec, alt_geo=0, alt_raw=401, sec_alt_raw=361)])
        for name, reps in got.items():
            self.assertEqual(reps[geo_only].alt_code, 0xFFF, name)
            self.assertIn(reps[geo_sec].alt_code, (0xFFF, 360), name)
            self.assertEqual(reps[baro_sec].alt_code, 400, name)


class TestVelocity(unittest.TestCase):
    """REQ-P4-UAT-VEL: airborne N/S and E/W fields are sign and 10-bit magnitude, 0 = not available, else
    magnitude - 1 knots, x 4 when supersonic; speed and track only when both are available, track only when the
    speed is not 0. Vertical rate magnitude 0 = none, else (m - 1) x 64 fpm. On the ground: speed code 0 = none,
    else code - 1; air/ground 3: no velocity. Boundaries: magnitude 0, 1, 2, 1022, 1023 with both signs."""

    MAGS = (0, 1, 2, 1022, 1023)

    def codes(self):
        return [m | s for m in self.MAGS for s in (0, 0x400)]

    def test_airborne_decoders(self):
        bad = []
        for ag in (0, 1, 3):
            for a in self.codes():
                for b in self.codes():
                    p = build(airground=ag, vel_a=a, vel_b=b)
                    want = spec_airborne_velocity(a, b, ag == 1) if ag != 3 else (None, None)
                    for name, r in decoders(p).items():
                        if not (close(r["gs"], want[0]) and close(r["trk"], want[1])):
                            bad.append((name, ag, hex(a), hex(b), want, r["gs"], r["trk"]))
        self.assertEqual(bad[:10], [], f"{len(bad)} problems")

    def test_airborne_against_dump978(self):
        payloads = [build(airground=ag, vel_a=a, vel_b=b) for ag in (0, 1) for a in self.codes() for b in self.codes()]
        for p, o in zip(payloads, harness.dump978(payloads)):
            want = spec_airborne_velocity((p[12] & 0x1F) << 6 | p[13] >> 2, (p[13] & 3) << 9 | p[14] << 1 | p[15] >> 7,
                                          o["airground_state"] == 1)
            both = o["ns_vel_valid"] and o["ew_vel_valid"]
            self.assertEqual(want[0] is not None, bool(both), p.hex())
            if both:
                self.assertTrue(close(want[0], math.hypot(o["ns_vel"], o["ew_vel"])), p.hex())

    def test_vertical_rate_decoders(self):
        bad = []
        for mag in (0, 1, 2, 510, 511):
            for down in (0, 0x200):
                for src in (0, 0x400):
                    p = build(vv_raw=src | down | mag)
                    for name, r in decoders(p).items():
                        if r["vs"] != spec_vertical_rate(down | mag):
                            bad.append((name, mag, down, src, r["vs"]))
        self.assertEqual(bad, [])

    def test_ground_speed_decoders(self):
        bad = []
        for code in (0, 1, 2, 1022, 1023):
            p = build(airground=2, vel_a=code, vel_b=(1 << 9) | 128)
            for name, r in decoders(p).items():
                if r["gs"] != (None if code == 0 else code - 1):
                    bad.append((name, code, r["gs"]))
        self.assertEqual(bad, [])

    def test_end_to_end_boundaries(self):
        """GDL90 horizontal velocity in whole knots (3.5.1.7), track code 360/256 (3.5.1.9), vertical velocity in
        64 fpm (3.5.1.8): 0 kt with no track; 1022 kt north (subsonic top); 4088 kt east (supersonic top, below
        the 4094 kt hold code); 1022 kt on the ground; +/-32576 fpm (0x1FD / 0xE03) and +/-32640 fpm, beyond the
        largest code (0x1FE / 0xE02); 0 fpm (0x000); no rate (0x800)."""
        z = signed11(0)
        cases = {  # address: (fields, hvel, (track type, track code) or None, vvel)
            0xD40001: (dict(vel_a=z, vel_b=z, vv_raw=1), 0, (0, None), 0x000),
            0xD40002: (dict(vel_a=signed11(1022), vel_b=z, vv_raw=511), 1022, (1, 0), 0x1FE),
            0xD40003: (dict(airground=1, vel_a=z, vel_b=signed11(1022), vv_raw=510), 4088, (1, 64), 0x1FD),
            0xD40004: (dict(vel_a=signed11(-500), vel_b=z, vv_raw=0x200 | 510), 500, (1, 128), 0xE03),
            0xD40005: (dict(vel_a=z, vel_b=signed11(-500), vv_raw=0x200 | 511), 500, (1, 192), 0xE02),
            0xD40006: (dict(vel_a=signed11(300), vel_b=z, vv_raw=0), 300, (1, 0), 0x800),
            0xD40007: (dict(airground=2, vel_a=1023, vel_b=(1 << 9) | 128, vv_raw=0), 1022, (1, 64), None),
        }
        got = end_to_end([build(address=a, **f) for a, (f, *_) in cases.items()])
        bad = []
        for name, reps in got.items():
            for a, (f, hvel, (tt, tc), vvel) in cases.items():
                r = reps[a]
                seen = (r.hvel_code, r.misc & 3, r.track_code if tc is not None else None,
                        r.vvel_code if vvel is not None else None)
                if seen != (hvel, tt, tc, vvel):
                    bad.append((name, hex(a), (hvel, tt, tc, vvel), seen))
            self.assertFalse(reps[0xD40007].airborne, name)
        self.assertEqual(bad, [])


class TestIntegrityAndCategory(unittest.TestCase):
    """REQ-P4-UAT-NIC-EMITTER: NIC is the 4-bit header field; GDL90 NIC (ICD 3.5.1.6, Table 10) carries the same
    0-11 scale (boundaries 0, 1, 10, 11). Emitter category is (w0 / 1600) mod 40 (0-39); dump978's category names
    for 0-21 are the GDL90 Table 11 meanings index for index, so the report carries the same code."""

    def test_nic_decoders_and_end_to_end(self):
        for nic in range(16):
            for name, r in decoders(build(nic=nic)).items():
                self.assertEqual(r["nic"], nic, (name, nic))
        addr = {n: 0xD50000 + n for n in (0, 1, 10, 11)}
        got = end_to_end([build(address=a, nic=n) for n, a in addr.items()])
        for name, reps in got.items():
            for n, a in addr.items():
                if n == 0 and a not in reps:
                    continue     # NIC 0 with a position: reporting is not required, a wrong NIC is
                self.assertEqual(reps[a].nic, n, (name, n))

    def test_emitter_decoders_every_code(self):
        payloads = [build(emitter=e) for e in range(40)]
        for e, (p, o) in enumerate(zip(payloads, harness.dump978(payloads))):
            self.assertEqual(o["emitter_category"], e)
            for name, r in decoders(p).items():
                self.assertEqual(r["emitter"], e, (name, e))

    def test_emitter_end_to_end_defined_codes(self):
        """Defined in both tables: 0-7, 9-12, 14, 15, 17-21 (8, 13, 16 are unassigned, 22-39 reserved)."""
        codes = [e for e in range(22) if e not in (8, 13, 16)]
        got = end_to_end([build(address=0xD60000 + e, emitter=e) for e in codes])
        for name, reps in got.items():
            self.assertEqual({e: reps[0xD60000 + e].emitter for e in codes}, {e: e for e in codes}, name)


class TestCallsignType(unittest.TestCase):
    """REQ-P4-UAT-FLIGHT-ID (docs/Sentry-Protocol.md: the call sign field alternates between the flight ID and the
    squawk code, so keep the last flight ID): a squawk-coded call sign after a flight ID leaves the flight ID."""

    def test_squawk_does_not_replace_flight_id(self):
        a = 0xD70001
        got = end_to_end([build(address=a, callsign="N825V", capability_flags=0x02),
                          build(address=a, callsign="1200", capability_flags=0x00)])
        for name, reps in got.items():
            self.assertEqual(reps[a].callsign, "N825V", name)


if __name__ == "__main__":
    unittest.main()
