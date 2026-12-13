"""Pass-4 gap checks, sbdecode (author G). Input: gaps/requirement-gaps-sbdecode.md.

Every check names its evidence class in its docstring:
- independent: a published specification or an oracle (CRC-24 polynomial definition, DO-260B / DO-282B field
  layouts, the exact CPR oracle verification/independent/cpr_reference.py);
- documented requirement: core/sbdecode.h, docs/Decoder-Spec.md or verification/SPECIFICATION-DECISIONS.md;
- proposed requirement: the gap list records current design and asks the owner to ratify it.

Expected values are computed here from those statements (the Decoder-Spec formulas evaluated in double precision,
in the written order, as the spec requires "bit for bit"), never from a run. Drivers: the C entry points of
core/sbdecode.h through verification/harness.py, and both bridges where the requirement concerns what they emit.

Note on NL near 87 degrees: open item O3 was resolved in the closure phase: Decoder-Spec now follows DO-260B A.1.7.2
(NL 2 at exactly +-87, NL 1 for every latitude beyond), and the former tolerance band (1e-08 + 1e-05 * 87 degrees)
is gone. TestCprNl87Band now checks that the codes which were inside the band get NL 1.

Not checkable here: the "clean under ASan and UBSan" part of UAT-MS-CALLSIGN-TRIM (this copy has prebuilt
libraries only, no sanitizer build and no C sources); the CI sanitizer gate covers it when it runs these checks.
"""
import ctypes
import json
import math
import random
import unittest

import harness
import p4c_common as C
from test_p4_gaps_e_table import spec_local, spec_nl
from test_p4_modes_typecodes import velocity_me
from test_p4_table import Target
from test_p4_uat_fields import build
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import p4c_formats as F
from independent.uat_builder import signed11

BITS = 131072.0
G = 0x1FFF409
B40 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ  .."


# ------------------------------------------------------------------ drivers (raw return values)
def lib():
    lb = harness.lib()
    lb.sbd_cpr_global.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
                                  ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lb.sbd_cpr_global.restype = ctypes.c_int
    lb.sbd_cpr_local.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                 ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lb.sbd_cpr_local.restype = None
    lb.sbd_crc24.argtypes = [ctypes.c_char_p]
    lb.sbd_crc24.restype = ctypes.c_uint32
    return lb


def cpr_global(even, odd, t_even, t_odd):
    """(return value, lat, lon) of sbd_cpr_global."""
    lat, lon = ctypes.c_double(), ctypes.c_double()
    rc = lib().sbd_cpr_global(even, odd, t_even, t_odd, ctypes.byref(lat), ctypes.byref(lon))
    return rc, lat.value, lon.value


def cpr_local(msg, ref, span=360.0):
    lat, lon = ctypes.c_double(), ctypes.c_double()
    lib().sbd_cpr_local(msg, span, ref[0], ref[1], ctypes.byref(lat), ctypes.byref(lon))
    return lat.value, lon.value


def decode_uat(data):
    """(return value, sbd_uat) of sbd_decode_uat."""
    r = harness.SbdUat()
    return lib().sbd_decode_uat(bytes(data), len(data), ctypes.byref(r)), r


def decode_modes(msg):
    r = harness.SbdModes()
    return lib().sbd_decode_modes(bytes(msg), ctypes.byref(r)), r


def airborne(yz, xz, odd, tc=11, icao=0xA7C001):
    return adsb.df17(icao, F.airborne_me_codes(yz, xz, odd, 4500, tc=tc))


def surface(mov, track_bit=1, icao=0xA7C002, pos=(33.43, -112.01), odd=0):
    me = int.from_bytes(adsb.surface_position_me(pos[0], pos[1], odd, kt=None, track=90.0), "big")
    me = F.put(F.put(me, 5, 11, mov), 12, 12, track_bit)
    return adsb.df17(icao, me.to_bytes(7, "big"))


def with_words(payload, w0=None, w1=None, w2=None):
    """A long UAT payload with the three mode-status words (bits 136..183) replaced."""
    p = bytearray(payload)
    for i, w in ((17, w0), (19, w1), (21, w2)):
        if w is not None:
            p[i:i + 2] = w.to_bytes(2, "big")
    return bytes(p)


def w40(a, b, c):
    return a * 1600 + b * 40 + c


def word_bytes(w0, w1, w2):
    """uat_builder extra bytes for the three mode-status words."""
    return {17: w0 >> 8, 18: w0 & 0xFF, 19: w1 >> 8, 20: w1 & 0xFF, 21: w2 >> 8, 22: w2 & 0xFF}


# ------------------------------------------------------------------ docs/Decoder-Spec.md, in double precision
def spec_global(yz0, xz0, yz1, xz1, t_even, t_odd):
    """Global airborne position, steps 1-6, written order and grouping; None for return 0."""
    YZ0, XZ0, YZ1, XZ1 = yz0 / BITS, xz0 / BITS, yz1 / BITS, xz1 / BITS
    j = math.floor(59 * YZ0 - 60 * YZ1 + 0.5)
    lat0 = (360.0 / 60) * (j % 60 + YZ0)
    lat1 = (360.0 / 59) * (j % 59 + YZ1)
    if lat0 >= 270:
        lat0 -= 360
    if lat1 >= 270:
        lat1 -= 360
    if spec_nl(lat0) != spec_nl(lat1):
        return None
    if t_even > t_odd:
        lat = lat0
        nl = spec_nl(lat)
        ni, XZ = max(nl, 1), XZ0
    else:
        lat = lat1
        nl = spec_nl(lat)
        ni, XZ = max(nl - 1, 1), XZ1
    m = math.floor(XZ0 * (nl - 1) - XZ1 * nl + 0.5)
    lon = (360.0 / ni) * (m % ni + XZ)
    if lon > 180:
        lon -= 360
    return lat, lon


def spec_callsign_1090(codes):
    """Identification: keep 1-26 (A-Z) and 48-57 (0-9) in order; spaces and every other value left out."""
    return "".join(chr(64 + c) if 1 <= c <= 26 else chr(c) if 48 <= c <= 57 else "" for c in codes)


def spec_movement(mov):
    """Surface velocity table: None (no speed) or knots."""
    if mov == 0 or mov > 124:
        return None
    if mov == 1:
        return 0.0
    if mov == 124:
        return 175.0
    for lo, hi, base, step in ((2, 8, 0.125, 0.125), (9, 12, 1, 0.25), (13, 38, 2, 0.5), (39, 93, 15, 1),
                               (94, 108, 70, 2), (109, 123, 100, 5)):
        if lo <= mov <= hi:
            return base + (mov - lo) * step


def spec_ms_callsign(w0, w1, w2):
    chars = [(w0 // 40) % 40, w0 % 40]
    for w in (w1, w2):
        chars += [(w // 1600) % 40, (w // 40) % 40, w % 40]
    return "".join(B40[c] for c in chars).rstrip(" ")


def poly_crc(msg):
    """CRC-24 remainder by its definition: M(x) * x^24 mod G(x), G = 0x1FFF409."""
    r = int.from_bytes(msg, "big") << 24
    for k in range(r.bit_length() - 1, 23, -1):
        if r >> k & 1:
            r ^= G << (k - 24)
    return r


def text(r):
    return r.callsign.decode("ascii", "replace")


# ------------------------------------------------------------------ FLAG-VALUE-ONE
class TestFlagValueOne(unittest.TestCase):
    """FLAG-VALUE-ONE. docs/Decoder-Spec.md writes has_spd = 1, has_trk = 1, has_vs = 1, has_pos = 1, has_alt = 1,
    has_gs = 1, has_ms = 1 and "Return 1 and set *feet": a present field's flag is exactly 1, an absent one 0."""

    def test_modes_flags(self):
        """Evidence: documented requirement. sbd_modes.has_alt and vel.has_spd/has_trk/has_vs compared with 1 and 0:
        airborne velocity subtypes 1-4 with every field present and with every field absent, surface positions with
        movement and track present and absent (no vertical rate on the surface), TC 11 with and without altitude."""
        def m(me):
            return adsb.df17(0xA7C003, me.to_bytes(7, "big"))

        cases = []
        for sub in (1, 2):
            cases += [((sub, "all"), m(velocity_me(sub, 11, 21, 6)), (1, 0, 1, 1, 1)),
                      ((sub, "none"), m(velocity_me(sub, 0, 0, 0)), (1, 0, 0, 0, 0))]
        for sub in (3, 4):
            cases += [((sub, "all"), m(velocity_me(sub, 256, 201, 6, bit13=1)), (1, 0, 1, 1, 1)),
                      ((sub, "none"), m(velocity_me(sub, 256, 0, 0, bit13=0)), (1, 0, 0, 0, 0))]
        no_alt = F.put(int.from_bytes(F.airborne_me_codes(1000, 2000, 0, 4500), "big"), 8, 19, 0)
        cases += [(("surface", 10, 1), surface(10, 1), (1, 0, 1, 1, 0)),
                  (("surface", 0, 0), surface(0, 0), (1, 0, 0, 0, 0)),
                  (("tc11", "alt"), airborne(1000, 2000, 0), (1, 1, 0, 0, 0)),
                  (("tc11", "no alt"), m(no_alt), (1, 0, 0, 0, 0))]
        bad = []
        for name, msg, want in cases:
            rc, r = decode_modes(msg)
            got = (rc, r.has_alt, r.vel.has_spd, r.vel.has_trk, r.vel.has_vs)
            if got != want:
                bad.append((name, got, want))
        self.assertEqual(bad, [], "(case, (rc, has_alt, has_spd, has_trk, has_vs), want)")

    def test_uat_flags(self):
        """Evidence: documented requirement. sbd_uat has_pos, has_alt, has_alt2, has_gs, has_trk, has_vs and has_ms
        compared with 1 and 0: airborne (subsonic and supersonic) and on-ground forms, payload types 1, 2 and 3,
        each field present and absent."""
        on_ground = dict(airground=2, vel_a=51, vel_b=1 << 9 | 128)
        cases = [
            ("airborne", build(sec_alt_raw=100, vv_raw=signed11(5)), (1, 1, 1, 1, 1, 1, 1, 1)),
            ("supersonic", build(airground=1, mdb_type=3, vv_raw=signed11(5)), (1, 1, 1, 0, 1, 1, 1, 1)),
            ("on ground", build(mdb_type=2, sec_alt_raw=100, **on_ground), (1, 1, 1, 1, 1, 1, 0, 0)),
            ("absent", build(mdb_type=2, lat_raw=0, lon_raw=0, alt_raw=0, vel_a=0, vel_b=0), (1, 0, 0, 0, 0, 0, 0, 0)),
            ("ground, none", build(mdb_type=1, airground=2, vel_a=0, vel_b=0), (1, 1, 1, 0, 0, 0, 0, 1)),
        ]
        bad = []
        for name, p, want in cases:
            rc, r = decode_uat(p)
            got = (rc, r.has_pos, r.has_alt, r.has_alt2, r.has_gs, r.has_trk, r.has_vs, r.has_ms)
            if got != want:
                bad.append((name, got, want))
        self.assertEqual(bad, [], "(case, (rc, has_pos, has_alt, has_alt2, has_gs, has_trk, has_vs, has_ms), want)")

    def test_other_modes_flags(self):
        """Evidence: proposed requirement (core/sbdecode.h names has_callsign, has_cpr, has_vel and has_opstatus but
        gives no values; the gap statement says every has_* flag). Each is exactly 1 for its message kind."""
        ident = adsb.df17(0xA7C004, F.identification_me_codes(F.chars("N825V   ")))
        vel = adsb.df17(0xA7C004, velocity_me(1, 11, 21, 6).to_bytes(7, "big"))
        ops = adsb.df17(0xA7C004, F.put(F.put(F.put(0, 0, 4, 31), 40, 42, 2), 44, 47, 9).to_bytes(7, "big"))
        got = {k: getattr(decode_modes(msg)[1], k) for k, msg in
               (("has_callsign", ident), ("has_cpr", airborne(1, 2, 0)), ("has_vel", vel), ("has_opstatus", ops))}
        self.assertEqual(got, dict.fromkeys(got, 1))


# ------------------------------------------------------------------ DOCUMENTED-RETURN-ONE
class TestDocumentedReturnOne(unittest.TestCase):
    """DOCUMENTED-RETURN-ONE. core/sbdecode.h: sbd_cpr_global "1 ok, 0 when the pair straddles"; sbd_decode_uat
    "1 ok, 0 not"; sbd_decode_modes "1 when it is a DF17 or DF18 ADS-B message whose parity checks, 0 otherwise"."""

    def test_cpr_global(self):
        """Evidence: documented requirement. Decodable pairs (both newer orders, several latitudes) return exactly
        1; a pair that straddles an NL boundary (as the exact CPR oracle predicts) returns exactly 0."""
        bad = []
        for lat, lon in ((0.5, 1.0), (33.5, -112.0), (-45.2, 170.0), (80.1, -3.0)):
            e, o = adsb.cpr_airborne(lat, lon, 0), adsb.cpr_airborne(lat, lon, 1)
            for te, to in ((1.0, 2.0), (2.0, 1.0)):
                rc = cpr_global(airborne(*e, 0), airborne(*o, 1), te, to)[0]
                if rc != 1:
                    bad.append((lat, lon, te, to, rc))
        t = cpr.TRANSITIONS[30]
        (_, ke, _), _ = cpr.grid_neighbours(t, 0)
        _, (_, ko, _) = cpr.grid_neighbours(t, 1)
        self.assertIsNone(cpr.global_airborne(ke, 0, ko, 0, True))
        rc = cpr_global(airborne(ke, 0, 0), airborne(ko, 0, 1), 1.0, 2.0)[0]
        if rc != 0:
            bad.append(("straddle", rc))
        self.assertEqual(bad, [])

    def test_decode_uat(self):
        """Evidence: documented requirement. Corrected payloads (34 and 18 bytes) and raw FEC blocks (48 and 30
        bytes, parity from reedsolo) return exactly 1; a long payload of type 0 returns 0."""
        long_p, basic_p = build(), build(mdb_type=0, long=False)
        got = [decode_uat(d)[0] for d in (long_p, basic_p, harness.uat_block(long_p), harness.uat_block(basic_p),
                                          build(mdb_type=0))]
        self.assertEqual(got, [1, 1, 1, 1, 0])

    def test_decode_modes(self):
        """Evidence: documented requirement. DF17 and DF18 (CF 0) ADS-B messages return exactly 1; a corrupted one
        returns 0."""
        me = F.airborne_me_codes(1000, 2000, 0, 4500)
        good = [adsb.df17(0xA7C005, me), adsb.df17(0xA7C005, me, ca=0, df=18)]
        broken = bytearray(good[0])
        broken[5] ^= 1
        self.assertEqual([decode_modes(m)[0] for m in good + [bytes(broken)]], [1, 1, 0])


# ------------------------------------------------------------------ CRC24-REMAINDER-VALUE
class TestCrc24Remainder(unittest.TestCase):
    """CRC24-REMAINDER-VALUE. core/sbdecode.h "CRC-24 remainder of a 14-byte message"; docs/Decoder-Spec.md Parity
    (generator 0x1FFF409)."""

    def test_stated_values(self):
        """Evidence: documented requirement. 13 zero bytes then 0x01 give 0xFFF409; 14 zero bytes give 0; a valid
        DF17 message gives 0."""
        df17 = adsb.df17(0xA7C006, F.airborne_me_codes(1000, 2000, 0, 4500))
        got = [lib().sbd_crc24(m) for m in (bytes(13) + b"\x01", bytes(14), df17)]
        self.assertEqual(got, [0xFFF409, 0, 0])

    def test_every_single_bit_and_random_messages(self):
        """Evidence: independent (polynomial definition M(x) x^24 mod G(x), cross-checked with the independent
        builder's bytewise CRC). Each of the 112 single-bit messages gives the remainder of x^(135 - k), and 500
        seeded random messages give their full remainder."""
        rnd = random.Random(7)
        msgs = [(1 << (111 - k)).to_bytes(14, "big") for k in range(112)]
        msgs += [bytes(rnd.getrandbits(8) for _ in range(14)) for _ in range(500)]
        bad = []
        for m in msgs:
            want = poly_crc(m)
            self.assertEqual(want, adsb.crc24(m))
            got = lib().sbd_crc24(m)
            if got != want:
                bad.append((m.hex(), hex(got), hex(want)))
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong remainders")


# ------------------------------------------------------------------ MODES-IDENT-CHARSET
class TestModesIdentCharset(unittest.TestCase):
    """MODES-IDENT-CHARSET. docs/Decoder-Spec.md Identification: values 1-26 are A-Z, 48-57 are 0-9; spaces and
    every other value are left out; the remaining characters keep their order."""

    EDGES = (0, 1, 26, 27, 32, 47, 48, 57, 58, 63)
    FILL = F.chars("ABCDEFGH")

    def test_decoder_every_value_every_position(self):
        """Evidence: documented requirement. Every 6-bit value 0-63 in each of the eight positions (others A-H),
        through sbd_decode_modes, for type codes 1 and 4."""
        bad = []
        for tc in (1, 4):
            for pos in range(8):
                for v in range(64):
                    codes = list(self.FILL)
                    codes[pos] = v
                    rc, r = decode_modes(adsb.df17(0xA7C007, F.identification_me_codes(codes, tc=tc)))
                    want = spec_callsign_1090(codes)
                    if rc != 1 or text(r) != want:
                        bad.append((tc, pos, v, rc, r.callsign, want))
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong")

    def test_decoder_mixed_order(self):
        """Evidence: documented requirement. Invalid values at the boundaries mixed with valid ones keep the valid
        characters in order; all invalid gives an empty callsign."""
        cases = {(0, 1, 27, 26, 47, 48, 58, 57): "AZ09", (58, 0, 32, 47, 27, 63, 32, 1): "A",
                 (0, 27, 32, 47, 58, 63, 0, 32): ""}
        got = {c: text(decode_modes(adsb.df17(0xA7C008, F.identification_me_codes(list(c))))[1]) for c in cases}
        self.assertEqual(got, cases)

    def test_bridges_callsign(self):
        """Evidence: documented requirement. The bridges' target callsign (GDL90 Traffic Report, read with the ICD
        reader) is the filtered callsign: boundary values in first, middle and last position, with a position."""
        cases = []
        for v in self.EDGES:
            for pos in (0, 4, 7):
                codes = list(self.FILL)
                codes[pos] = v
                cases.append(codes)
        bad = []
        for name in C.NAMES:
            b = C.new(name)
            for i, codes in enumerate(cases):
                icao = 0xA7D000 + i
                C.feed(b, [C.ident(icao, codes)] + C.pair(icao, 33.5, -112.0), 10.0)
            got = {r.address: r.callsign for r in harness.reports(b.tick(11.0)) if r.message_id == 20}
            for i, codes in enumerate(cases):
                want = spec_callsign_1090(codes)
                if got.get(0xA7D000 + i) != want:
                    bad.append((name, codes, got.get(0xA7D000 + i), want))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ CPR-NL-87-BAND
class TestCprNl87Band(unittest.TestCase):
    """CPR-NL-87-BAND. docs/Decoder-Spec.md NL steps 2 and 3 (closure phase, O3): NL 2 at exactly +-87, NL 1 for
    every latitude beyond, as DO-260B A.1.7.2. The codes either side of the former tolerance band's edge
    (87.00087001) therefore both get NL 1; before the closure phase the inner ones got NL 2."""

    # the coded latitudes either side of the band edge 87.00087001: even (6-degree zones) and odd (360/59 degrees)
    EVEN_IN, EVEN_OUT, ODD_IN, ODD_OUT = 65555, 65556, 33878, 33879

    def test_band_edge_codes(self):
        """Evidence: documented requirement. Self-check (no production call): the boundary codes sit on the stated
        sides of the Decoder-Spec band in both hemispheres, and the stated latitudes are what they code."""
        for yz, odd, inside in ((self.EVEN_IN, 0, True), (self.EVEN_OUT, 0, False), (self.ODD_IN, 1, True),
                                (self.ODD_OUT, 1, False)):
            lat = (360.0 / (60 - odd)) * (14 + yz / BITS)
            self.assertTrue(87.0008 < lat < 87.00093, lat)
            self.assertEqual(spec_nl(lat), 1, (yz, odd, lat, inside))
            self.assertEqual(spec_nl(-lat), 1)
        self.assertEqual(6.0 * (14 + self.EVEN_IN / BITS), 87.000869750976562)
        self.assertEqual((360.0 / 59) * (14 + self.ODD_OUT / BITS), 87.000872078588444)

    def test_local_even_both_hemispheres(self):
        """Evidence: documented requirement. Even messages with the in-band and out-of-band codes, decoded with span
        360 against references (+-87.0, lon) for several longitudes: latitude and longitude bit-identical to the
        Decoder-Spec local decode (one 360-degree zone on both sides of the former band edge). The southern
        hemisphere uses the mirrored codes 2^17 - yz."""
        bad = []
        for sign in (1, -1):
            for yz in (self.EVEN_IN, self.EVEN_OUT):
                code = yz if sign > 0 else 131072 - yz
                for xz in (1, 32768, 65536, 100000, 131071):
                    for lon_ref in (-170.0, -10.0, 10.0, 100.0):
                        ref = (87.0 * sign, lon_ref)
                        want = spec_local(code, xz, 0, *ref)
                        self.assertEqual(abs(want[0]), 6.0 * (14 + yz / BITS))
                        got = cpr_local(airborne(code, xz, 0), ref)
                        if got != want:
                            bad.append((sign, yz, xz, lon_ref, got, want))
        self.assertEqual(spec_local(self.EVEN_IN, 32768, 0, 87.0, 10.0)[1], 90.0)    # NL 1: one 360-degree zone
        self.assertEqual(spec_local(self.EVEN_OUT, 32768, 0, 87.0, 10.0)[1], 90.0)   # NL 1: one 360-degree zone
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong")

    def test_global_pairs_across_the_edge(self):
        """Evidence: documented requirement. Pairs of the boundary codes (and the stated odd 33879 with even 64445):
        equal NL decodes bit-identically to Decoder-Spec, different NL returns 0. Both hemispheres, both orders."""
        pairs = [(64445, self.ODD_OUT), (64445, self.ODD_IN), (self.EVEN_IN, self.ODD_IN),
                 (self.EVEN_OUT, self.ODD_OUT), (self.EVEN_IN, self.ODD_OUT), (self.EVEN_OUT, self.ODD_IN)]
        self.assertIsNone(spec_global(64445, 0, self.ODD_OUT, 0, 1.0, 2.0))
        self.assertIsNone(spec_global(64445, 0, self.ODD_IN, 0, 1.0, 2.0))   # NL 2 below 87, NL 1 above
        bad = []
        for sign in (1, -1):
            for y0, y1 in pairs:
                if sign < 0:
                    y0, y1 = 131072 - y0, 131072 - y1
                for xz0, xz1 in ((1000, 2000), (70000, 30000)):
                    for te, to in ((1.0, 2.0), (2.0, 1.0)):
                        want = spec_global(y0, xz0, y1, xz1, te, to)
                        rc, lat, lon = cpr_global(airborne(y0, xz0, 0), airborne(y1, xz1, 1), te, to)
                        got = (lat, lon) if rc == 1 else None if rc == 0 else ("rc", rc)
                        if got != want:
                            bad.append((sign, y0, y1, xz0, xz1, te, got, want))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ CPR-GLOBAL-BIT-EXACT
class TestCprGlobalBitExact(unittest.TestCase):
    """CPR-GLOBAL-BIT-EXACT. docs/Decoder-Spec.md CPR fields (YZ = ME bits 22..38 / 131072.0) and Global airborne
    position, "must match a reference bit for bit"."""

    def test_stated_pair(self):
        """Evidence: documented requirement. Even and odd YZ 1000, odd newer: latitude exactly
        (360.0 / 59) * (0 + 1000 / 131072.0) = 0.046552237817796611; even newer: (360.0 / 60) * (1000 / 131072.0)."""
        e, o = airborne(1000, 5000, 0), airborne(1000, 5000, 1)
        self.assertEqual(cpr_global(e, o, 1.0, 2.0)[1], 0.046552237817796611)
        self.assertEqual(cpr_global(e, o, 1.0, 2.0)[1], (360.0 / 59) * (0 + 1000 / BITS))
        self.assertEqual(cpr_global(e, o, 2.0, 1.0)[1], (360.0 / 60) * (0 + 1000 / BITS))

    def test_sweep(self):
        """Evidence: documented requirement (bit-exact formula), with the exact CPR oracle as an independent
        cross-check of the expected values. 1500 seeded pairs (1000 positions from the CPR encoder, 500 raw random
        code pairs that mostly straddle), both orders, type codes 11 and 20: return value, latitude and longitude
        identical to the Decoder-Spec formula; where it decodes away from NL transitions, within 1e-9 deg of the
        exact oracle."""
        rnd = random.Random(11)
        cases = []
        for _ in range(1000):
            lat, lon = rnd.uniform(-86.9, 86.9), rnd.uniform(-180, 180)
            cases.append(adsb.cpr_airborne(lat, lon, 0) + adsb.cpr_airborne(lat, lon, 1))
        cases += [tuple(rnd.randrange(131072) for _ in range(4)) for _ in range(500)]
        bad = []
        for y0, x0, y1, x1 in cases:
            for te, to in ((1.0, 2.0), (2.0, 1.0)):
                want = spec_global(y0, x0, y1, x1, te, to)
                tc = rnd.choice((11, 20))
                rc, lat, lon = cpr_global(airborne(y0, x0, 0, tc), airborne(y1, x1, 1, tc), te, to)
                got = (lat, lon) if rc == 1 else None if rc == 0 else ("rc", rc)
                if got != want:
                    bad.append((y0, x0, y1, x1, te, got, want))
                exact = cpr.global_airborne(y0, x0, y1, x1, to > te)
                if want is not None and exact is not None and abs(want[0]) < 87 \
                        and cpr.margin_to_transition(want[0]) > 1e-6:
                    self.assertLess(abs(want[0] - exact[0]), 1e-9)
                    self.assertLess(abs((want[1] - exact[1] + 180) % 360 - 180), 1e-9)
        self.assertEqual(bad[:10], [], f"{len(bad)} differ")


# ------------------------------------------------------------------ CPR-GLOBAL-LAT-WRAP
class TestCprGlobalLatWrap(unittest.TestCase):
    """CPR-GLOBAL-LAT-WRAP. docs/Decoder-Spec.md Global step 2 (and DO-260B: a latitude of 270 or more subtracts
    360): an intermediate latitude is reduced by 360 only when it is 270 or more. sbd_cpr_global only: the bridges
    reject latitudes beyond 90."""

    # (even yz, odd yz, odd newer): zone 44 (j = 44); the placed latitude before reduction is just below, at or
    # just above 270
    CASES = [(117965, 19661, False), (117965, 19661, True), (109227, 11000, False), (131071, 32000, False),
             (130417, 32767, True), (130417, 32768, True), (130417, 32769, True)]

    def test_wrap_boundary(self):
        """Evidence: documented requirement (bit-exact), with the exact CPR oracle as an independent cross-check.
        Placed latitudes in [269, 270) come back unchanged; 270.0 exactly and above come back reduced by 360."""
        bad, seen = [], set()
        for y0, y1, newer_odd in self.CASES:
            te, to = (1.0, 2.0) if newer_odd else (2.0, 1.0)
            raw = (360.0 / 59) * (44 + y1 / BITS) if newer_odd else (360.0 / 60) * (44 + y0 / BITS)
            self.assertTrue(269 <= raw < 271, (y0, y1, raw))
            seen.add("below" if raw < 270 else "at" if raw == 270 else "above")
            want = spec_global(y0, 5000, y1, 7000, te, to)
            self.assertIsNotNone(want)
            self.assertEqual(want[0], raw if raw < 270 else raw - 360)
            exact = cpr.global_airborne(y0, 5000, y1, 7000, newer_odd)
            self.assertLess(abs(exact[0] - want[0]), 1e-9)
            got = cpr_global(airborne(y0, 5000, 0), airborne(y1, 7000, 1), te, to)
            if got != (1,) + want:
                bad.append((y0, y1, newer_odd, got, want))
        self.assertEqual(seen, {"below", "at", "above"})
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ CPR-LON-NORMALIZATION
class TestCprLonNormalization(unittest.TestCase):
    """CPR-LON-NORMALIZATION. docs/Decoder-Spec.md Global step 6 (lon > 180 subtracts 360) and Local step 5
    (lon > 180 subtracts 360, else lon < -180 adds 360): exactly 180.0 and -180.0 stay; beyond them shift."""

    def test_global(self):
        """Evidence: documented requirement. Even YZ 0, XZ 65536 with odd YZ 0, XZ 0, even newer: 180.0; even XZ
        65537 (just beyond 180) shifts to the Decoder-Spec value near -180; XZ 65535 stays just below 180."""
        odd = airborne(0, 0, 1)
        got = {xz: cpr_global(airborne(0, xz, 0), odd, 2.0, 1.0) for xz in (65535, 65536, 65537)}
        self.assertEqual(got[65536], (1, 0.0, 180.0))
        for xz in (65535, 65537):
            self.assertEqual(got[xz], (1,) + spec_global(0, xz, 0, 0, 2.0, 1.0), xz)
        self.assertLess(got[65537][2], -179.99)
        self.assertGreater(got[65535][2], 179.99)

    def test_local(self):
        """Evidence: documented requirement. Even YZ 65556, span 360, reference 86.5: XZ 65536 gives 180.0 with
        reference longitude 10 and -180.0 with -10; XZ 65537 and 65535 shift into range (Decoder-Spec values)."""
        def msg(xz):
            return airborne(65556, xz, 0)

        self.assertEqual(cpr_local(msg(65536), (86.5, 10.0))[1], 180.0)
        self.assertEqual(cpr_local(msg(65536), (86.5, -10.0))[1], -180.0)
        for xz, ref in ((65537, (86.5, 10.0)), (65535, (86.5, -10.0)), (65537, (86.5, -10.0)), (65535, (86.5, 10.0))):
            want = spec_local(65556, xz, 0, *ref)
            self.assertTrue(-180 <= want[1] <= 180)
            self.assertEqual(cpr_local(msg(xz), ref), want, (xz, ref))


# ------------------------------------------------------------------ SURFACE-MOVEMENT-TABLE
class TestSurfaceMovementTable(unittest.TestCase):
    """SURFACE-MOVEMENT-TABLE. docs/Decoder-Spec.md Surface velocity: code 0 and 125-127 no speed, 1 is 0.0 kt,
    2-8 from 0.125 kt in 0.125 kt steps, ..., 124 is 175 kt; each with speed present."""

    def test_decoder_every_code(self):
        """Evidence: documented requirement. Movement codes 0-127 through sbd_decode_modes: has_spd exactly 1 or 0
        and spd equal to the table value."""
        bad = []
        for mov in range(128):
            want = spec_movement(mov)
            v = decode_modes(surface(mov))[1].vel
            got = (v.has_spd, v.spd if v.has_spd else None)
            if got != ((0, None) if want is None else (1, want)):
                bad.append((mov, got, want))
        self.assertEqual(bad, [])

    def test_bridges_ground_speed(self):
        """Evidence: documented requirement. Codes 0, 1, 2 and 3 end to end (surface target near the --ref
        position; an odd then an even message, since open item O1 a surface target needs a pair to be placed): the
        C target's has_gs and gs_kt (core/sbcore.h sb_target) are exactly none, 0.0, 0.125 and 0.25;
        aircraft.json "gs" is absent for 0 and within 0.05 kt of the table value otherwise (both bridges)."""
        bad = []
        for mov in (0, 1, 2, 3):
            want = spec_movement(mov)
            icao = 0xA7E000 + mov
            for name in C.NAMES:
                b = C.new(name, ref=(33.4, -112.0))
                b.feed(harness.sentry_modes_datagram(surface(mov, icao=icao, odd=1)), harness.SENTRY, 9.9)
                b.feed(harness.sentry_modes_datagram(surface(mov, icao=icao)), harness.SENTRY, 10.0)
                outs = C.outputs(name, b, 10.5)
                js = json.loads(outs[0][1]) if outs else None
                if js is None or ("gs" in js) != (want is not None) or (
                        want is not None and abs(js["gs"] - want) > 0.05):
                    bad.append((name, mov, js and js.get("gs"), want))
                if name == "c":
                    t = [Target.from_address(b.lib.sb_target_at(b.buf, i)) for i in range(4)]
                    t = [x for x in t if x.used and x.icao == icao]
                    got = (t[0].has_gs, t[0].gs_kt if t[0].has_gs else None) if t else None
                    if got != ((0, None) if want is None else (1, want)):
                        bad.append(("c target", mov, got, want))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ UAT mode status
class TestUatModeStatus(unittest.TestCase):
    """UAT-MS-EMITTER, UAT-MS-CALLSIGN, UAT-MS-NACP. docs/Decoder-Spec.md UAT mode status (DO-282B base-40 packing):
    emitter = (w0 / 1600) % 40; callsign characters for (w0 / 40) % 40, w0 % 40, then (w / 1600) % 40,
    (w / 40) % 40, w % 40 for w1 and w2, trailing spaces removed; nacp = bits 200..203."""

    def test_emitter_boundaries(self):
        """Evidence: documented requirement. First word 1599, 1600, 63999, 64000, 65535 give emitter 0, 1, 39, 0, 0
        and the formula's first two characters, for payload types 1 and 3."""
        want = {1599: 0, 1600: 1, 63999: 39, 64000: 0, 65535: 0}
        w1, w2 = w40(10, 11, 12), w40(13, 14, 15)
        bad = []
        for t in (1, 3):
            base = build(mdb_type=t)
            for w0, e in want.items():
                rc, r = decode_uat(with_words(base, w0, w1, w2))
                cs = spec_ms_callsign(w0, w1, w2)
                if (rc, r.has_ms, r.emitter, text(r)) != (1, 1, e, cs):
                    bad.append((t, w0, rc, r.emitter, r.callsign, e, cs))
        self.assertEqual(bad, [])

    def test_emitter_every_word(self):
        """Evidence: documented requirement. Every first word 0-65535: emitter and the first two callsign
        characters per the base-40 formula (integer division)."""
        base, w1, w2 = build(), w40(10, 11, 12), w40(13, 14, 15)
        bad = []
        for w0 in range(65536):
            r = decode_uat(with_words(base, w0, w1, w2))[1]
            if r.emitter != (w0 // 1600) % 40 or text(r) != spec_ms_callsign(w0, w1, w2):
                bad.append((w0, r.emitter, r.callsign))
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong")

    def test_emitter_bridges(self):
        """Evidence: documented requirement (emitter categories pass through unchanged, as in
        test_p4_uat_fields.TestIntegrityAndCategory). First words 1600, 64000 and 65535 give GDL90 emitter 1, 0, 0."""
        bad = []
        for name in C.NAMES:
            b = C.new(name)
            for i, w0 in enumerate((1600, 64000, 65535)):
                b.feed(C.uat(0xA7F000 + i, *C.OWN, extra={17: w0 >> 8, 18: w0 & 0xFF}), harness.SENTRY, 10.0)
            got = {r.address: r.emitter for r in harness.reports(b.tick(10.5)) if r.message_id == 20}
            if got != {0xA7F000: 1, 0xA7F001: 0, 0xA7F002: 0}:
                bad.append((name, got))
        self.assertEqual(bad, [])

    def test_callsign_boundaries(self):
        """Evidence: documented requirement. Words 1599, 1600, 62399, 62400, 63999, 64000 in the second and third
        positions: "0..", "100", "...", ".00", "...", "000" (64000 wraps to 0, not a truncated string)."""
        words = {1599: "0..", 1600: "100", 62399: "...", 62400: ".00", 63999: "...", 64000: "000"}
        first, filler = w40(1, 10, 11), w40(12, 13, 14)          # emitter 1, "AB"; "CDE"
        bad = []
        for w, chars in words.items():
            for second in (True, False):
                w1, w2 = (w, filler) if second else (filler, w)
                want = "AB" + (chars + "CDE" if second else "CDE" + chars)
                got = text(decode_uat(with_words(build(), first, w1, w2))[1])
                if got != want:
                    bad.append((w, second, got, want))
        self.assertEqual(bad, [])

    def test_callsign_every_word(self):
        """Evidence: documented requirement. Every second and every third word 0-65535 (the other one "CDE"): the
        callsign is the base-40 table characters, full length, each one of 0-9, A-Z, space or '.'."""
        base, first, filler = build(), w40(1, 10, 11), w40(12, 13, 14)
        bad = []
        for second in (True, False):
            for w in range(65536):
                w1, w2 = (w, filler) if second else (filler, w)
                got = text(decode_uat(with_words(base, first, w1, w2))[1])
                if got != spec_ms_callsign(first, w1, w2):
                    bad.append((second, w, got))
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong")

    def test_nacp_bits(self):
        """Evidence: documented requirement. NACp 0-15 with bit 199 and bit 204 each set and clear: nacp is the
        field (bits 200..203) only. Stated case: bit 199 set, field 6, reports 6."""
        bad = []
        for nacp in range(16):
            for b199 in (0, 1):
                for b204 in (0, 1):
                    p = bytearray(build(nacp=nacp))
                    p[24] |= b199
                    p[25] |= b204 << 3
                    r = decode_uat(p)[1]
                    if r.nacp != nacp:
                        bad.append((nacp, b199, b204, r.nacp))
        self.assertEqual(bad, [])


class TestUatModeStatusCallsignTrim(unittest.TestCase):
    """UAT-MS-CALLSIGN-TRIM. docs/Decoder-Spec.md UAT mode status, "trailing spaces removed" (values 36 and 37 are
    space)."""

    def test_decoder(self):
        """Evidence: documented requirement. Eight spaces (36, 37 and mixed) give an empty callsign; one character
        then spaces gives that character; an inner or leading space stays. The byte after the callsign is NUL."""
        cases = {(36,) * 8: "", (37,) * 8: "", (36, 37, 36, 37, 37, 36, 37, 36): "", (10,) + (36,) * 7: "A",
                 (10, 37, 11) + (36,) * 5: "A B", (36, 10) + (37,) * 6: " A"}
        off = harness.SbdUat.callsign.offset
        bad = []
        for c, want in cases.items():
            rc, r = decode_uat(with_words(build(), w40(1, c[0], c[1]), w40(*c[2:5]), w40(*c[5:8])))
            raw = bytes(r)[off:off + 9]
            if (rc, text(r), raw[len(want)]) != (1, want, 0):
                bad.append((c, rc, raw, want))
        self.assertEqual(bad, [])

    def test_bridges_keep_stored_callsign(self):
        """Evidence: proposed requirement (gap list; bridge behaviour). With the flight-ID flag set: an all-space
        callsign after "N123AB" leaves "N123AB"; an all-space callsign first gives no callsign; "A" then spaces
        gives "A"."""
        spaces = word_bytes(w40(1, 36, 36), w40(37, 37, 37), w40(36, 36, 36))
        bad = []
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, [C.uat(0xA7F100, *C.OWN, callsign="N123AB"), C.uat(0xA7F100, *C.OWN, extra=spaces),
                       C.uat(0xA7F101, *C.OWN, extra=spaces), C.uat(0xA7F102, *C.OWN, callsign="A")], 10.0)
            got = {r.address: r.callsign for r in harness.reports(b.tick(11.5)) if r.message_id == 20}
            if got != {0xA7F100: "N123AB", 0xA7F101: "", 0xA7F102: "A"}:
                bad.append((name, got))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ UAT-SECONDARY-ALTITUDE
class TestUatSecondaryAltitude(unittest.TestCase):
    """UAT-SECONDARY-ALTITUDE. docs/Decoder-Spec.md UAT long blocks: payload types 1, 2, 5 and 6, secondary altitude
    = bits 232..243, raw 0 none, else (raw - 1) * 25 - 1000."""

    def test_bits(self):
        """Evidence: documented requirement. Long payload types 1-10 with raw 0, 1, 2, 4094, 4095 and bits 231 and
        244 each set and clear: types 1, 2, 5, 6 report has_alt2 exactly 1 with alt2_ft from the formula (raw 1:
        -1000 ft, 4095: 101350 ft) or 0 for raw 0; types 3, 4 and 7-10 never report a secondary altitude."""
        bad = []
        for t in range(1, 11):
            for raw in (0, 1, 2, 4094, 4095):
                for b231 in (0, 1):
                    for b244 in (0, 1):
                        p = bytearray(build(mdb_type=t, sec_alt_raw=raw))
                        p[28] |= b231
                        p[30] |= b244 << 3
                        rc, r = decode_uat(p)
                        want = (1, 0, None) if t not in (1, 2, 5, 6) or raw == 0 else (1, 1, (raw - 1) * 25 - 1000)
                        got = (rc, r.has_alt2, r.alt2_ft if r.has_alt2 else None)
                        if got != want:
                            bad.append((t, raw, b231, b244, got, want))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
