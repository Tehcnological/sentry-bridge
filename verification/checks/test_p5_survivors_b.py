"""Pass-5 checks for surviving mutants (review B): gaps in the surface CPR decoder's documented tie rules, the IMF of
messages that carry none, the eviction distance cache, and the Python UAT decoder's documented field values.

Each check names its evidence class:
- independent: a specification (DO-282B, the GDL 90 ICD, ICAO Doc 9871) or an independent oracle (reedsolo);
- documented requirement: docs/Decoder-Spec.md, core/sbcore.h, core/sbdecode.h, uat.py's documented interface or
  verification/SPECIFICATION-DECISIONS.md.
Expected values come from those statements, never from a run of the product. docs/Decoder-Spec.md defines the
decoder entry points bit for bit ("Evaluate every formula in the written order and grouping, in double precision:
the results must match a reference bit for bit"), so spec_surface below evaluates its "Global surface position"
steps as written.
"""
import ctypes
import math
import unittest

import harness
import test_features as tf
from test_p4_gaps_f import cstate
from test_p4_table import dg_uat
from independent import adsb_builder as adsb
from independent import p4a_boundary as pb
from independent.uat_builder import Payload, pack, signed11

import uat as production_uat  # production Python decoder (driver only)

DBL = ctypes.c_double


# ------------------------------------------------------------------ docs/Decoder-Spec.md, written from the text
def spec_nl(lat):
    """NL (number of longitude zones), Decoder-Spec.md "NL"."""
    if math.fabs(lat) <= 1e-08:
        return 59
    if math.fabs(lat) == 87:
        return 2
    if lat > 87 or lat < -87:
        return 1
    a = 1 - math.cos(math.pi / (2 * 15))
    b = math.pow(math.cos(math.pi / 180 * math.fabs(lat)), 2)
    return math.floor(2 * math.pi / math.acos(1 - a / b))


def spec_fmod360(x):
    r = math.fmod(x, 360.0)
    if r != 0 and r < 0:
        r += 360.0
    return r


def spec_surface(y0, x0, y1, x1, t_even, t_odd, lat_ref, lon_ref, half_turn=180):
    """Decoder-Spec.md "Global surface position", steps 1 to 5: (lat, lon), or None for a return of 0. half_turn=-180
    is not the spec: only a test precondition uses it, to show the written grouping matters for that input."""
    yz0, xz0, yz1, xz1 = y0 / 131072.0, x0 / 131072.0, y1 / 131072.0, x1 / 131072.0
    j = math.floor(59 * yz0 - 60 * yz1 + 0.5)
    lat0 = (90.0 / 60) * (j % 60 + yz0)   # Python % on ints is the floor modulo the spec names mod
    lat1 = (90.0 / 59) * (j % 59 + yz1)
    if math.fabs(lat0 - 90 - lat_ref) < math.fabs(lat0 - lat_ref):
        lat0 -= 90
    if math.fabs(lat1 - 90 - lat_ref) < math.fabs(lat1 - lat_ref):
        lat1 -= 90
    if spec_nl(lat0) != spec_nl(lat1):
        return None
    if t_even > t_odd:
        lat, nl = lat0, spec_nl(lat0)
        ni, xz = max(nl, 1), xz0
    else:
        lat, nl = lat1, spec_nl(lat1)
        ni, xz = max(nl - 1, 1), xz1
    m = math.floor(xz0 * (nl - 1) - xz1 * nl + 0.5)
    lon = (90.0 / ni) * (m % ni + xz)
    best = None
    for k in range(4):   # the first with the smallest distance
        c = lon + 90 * k
        d = math.fabs(spec_fmod360(c - lon_ref + half_turn) - 180)
        if best is None or d < best[0]:
            best = (d, c)
    c = best[1]
    return lat, (c - 360 if c > 180 else c)


def surface_msg(odd, yz, xz, tc=7):
    """A DF17 surface position with raw CPR codes (ME bit 21 the format, 22-38 YZ, 39-55 XZ)."""
    me = tc << 51 | odd << 34 | yz << 17 | xz
    return adsb.df17(0xABCDEF, me.to_bytes(7, "big"))


def c_surface(y0, x0, y1, x1, t_even, t_odd, lat_ref, lon_ref):
    lib = harness.lib()
    lib.sbd_cpr_surface.argtypes = [ctypes.c_char_p] * 2 + [DBL] * 4 + [ctypes.POINTER(DBL)] * 2
    lib.sbd_cpr_surface.restype = ctypes.c_int
    lat, lon = DBL(), DBL()
    ok = lib.sbd_cpr_surface(surface_msg(0, y0, x0), surface_msg(1, y1, x1), t_even, t_odd, lat_ref, lon_ref,
                             ctypes.byref(lat), ctypes.byref(lon))
    return ok, lat.value, lon.value


class TestSurfaceDecoderTieRules(unittest.TestCase):
    """Evidence: documented requirement (docs/Decoder-Spec.md "Global surface position"; core/sbdecode.h "1 ok, 0
    when the pair straddles a latitude zone boundary"). The spec fixes the cases a nearest-solution rule leaves open:
    the southern latitude only when strictly nearer ("<"), of equally near longitudes the first (k = 0 to 3), a
    longitude of exactly 180 kept (only "above 180" becomes negative), and the distance as fmod360(c - lon_ref + 180).
    Each case's precondition (the tie, or the near tie the written formula decides) is asserted on the spec's own
    arithmetic before the decoder is called."""

    # (even yz, even xz, odd yz, odd xz, t_even, t_odd, lat_ref, lon_ref), expected (lat, lon)
    LAT0_TIE = (0, 1000, 65537, 1000, 2.0, 1.0, 0.0, 10.0)          # even newer: lat0 = 45, reference 45 south
    LAT1_TIE = (1, 1000, 65536, 1000, 1.0, 2.0, 0.0, 10.0)          # odd newer: lat1 = 45, reference 45 south
    LON_TIE = (66963, 7603, 93987, 122060, 2.0, 1.0, 30.0, 54.74845083136307)   # reference midway: k = 0 wins
    ANTIMERIDIAN = (78999, 0, 886, 0, 2.0, 1.0, 30.0, 170.0)        # lon = 0, candidate 180 nearest
    NEAR_TIE = (108765, 38194, 43504, 69156, 2.0, 1.0, 60.0, -65.80414908272878)   # decided by "+ 180" as written

    def check(self, case, want):
        got = spec_surface(*case)
        self.assertEqual(got, want, "the spec arithmetic of this test")
        ok, lat, lon = c_surface(*case)
        self.assertEqual(ok, 1, "sbdecode.h: 1 ok")
        self.assertEqual((lat, lon), want)

    def test_latitude_tie_keeps_the_northern_solution(self):
        for case, which in ((self.LAT0_TIE, 0), (self.LAT1_TIE, 1)):
            yz = case[2 * which] / 131072.0
            j = math.floor(59 * case[0] / 131072.0 - 60 * case[2] / 131072.0 + 0.5)
            lat = (90.0 / (60 - which)) * (j % (60 - which) + yz)
            self.assertEqual(lat, 45.0)
            self.assertEqual(math.fabs(lat - 90 - case[6]), math.fabs(lat - case[6]), "an exact tie")
            self.check(case, (45.0, spec_surface(*case)[1]))

    def test_longitude_tie_takes_the_first_candidate(self):
        lat, lon = spec_surface(*self.LON_TIE)
        ref = self.LON_TIE[7]
        d = [math.fabs(spec_fmod360(lon + 90 * k - ref + 180) - 180) for k in range(2)]
        self.assertEqual(d[0], d[1], "an exact tie between k = 0 and k = 1")
        self.check(self.LON_TIE, (lat, lon))

    def test_longitude_180_is_not_folded(self):
        lat, lon = spec_surface(*self.ANTIMERIDIAN)
        self.assertEqual(lon, 180.0)
        self.check(self.ANTIMERIDIAN, (lat, 180.0))

    def test_distance_formula_as_written(self):
        """Mathematically c - lon_ref - 180 is the same angle; in doubles it rounds differently, and here that picks
        another candidate. The spec's grouping decides."""
        case = self.NEAR_TIE
        lat, lon = spec_surface(*case)
        self.assertNotEqual(spec_surface(*case, half_turn=-180), (lat, lon), "precondition: the grouping matters")
        self.check(case, (lat, lon))

    def test_return_value_is_one(self):
        """core/sbdecode.h documents 1 for a decoded pair, also for an ordinary one."""
        pos = (47.25, 8.5)
        ye, xe = adsb.cpr_surface(*pos, 0)
        yo, xo = adsb.cpr_surface(*pos, 1)
        ok, lat, lon = c_surface(ye, xe, yo, xo, 2.0, 1.0, 47.0, 8.0)
        self.assertEqual(ok, 1)
        self.assertLess(pb.dist_nm(pos, (lat, lon)), 0.01)


class TestImfOnlyWhereCarried(unittest.TestCase):
    """Evidence: independent (ICAO Doc 9871 Table C-37, C.3.4, C.4.4) as recorded in SPECIFICATION-DECISIONS.md O4:
    the IMF is read from the bit each message carries it in (ME bit 8 of an airborne position, type codes 9-18 and
    20-22). A type code 23 (test) message carries none, so its ME bit 8 is not an IMF: DF18 CF 2 is TIS-B with an
    ICAO address (GDL90 address type 2), CF 5 TIS-B with another address (3), CF 6 ADS-R with an ICAO address (0),
    whatever that bit holds (core/sbdecode.h: addr_type is the GDL90 address type)."""

    def test_type_code_23(self):
        for cf, want in ((2, 2), (5, 3), (6, 0)):
            for bit8 in (0, 1):
                me = (23 << 51 | bit8 << 48).to_bytes(7, "big")   # ME bit 8, numbered from 1
                r = harness.c_decode_modes(adsb.df17(0xA1B2C3, me, ca=cf, df=18))
                self.assertIsNotNone(r, (cf, bit8))
                self.assertEqual((r.tc, r.addr_type), (23, want), (cf, bit8))


# ------------------------------------------------------------------ eviction distance cache
REF = (33.5, -112.0)
FAR_SE = pb.offset(REF, 135.0, 50.0)      # farthest from the reference
NEAR = pb.offset(REF, 0.0, 2.0)
NEW_POS = pb.offset(REF, 270.0, 3.0)
F, N1, FILL = 0xA0000F, 0xB00001, 0xF00000


def feed(b, data, t):
    b.feed(data, harness.SENTRY, t)


def addresses(b, t):
    return {r.address for r in harness.reports(b.tick(t)) if r.message_id == 20}


class TestEvictionCounterWrap(unittest.TestCase):
    """Evidence: documented requirement (SPECIFICATION-DECISIONS.md section 7 rule 2c: a full table evicts the
    positioned, reported target farthest from the reference; section 2: the reference is the Sentry's fix, NIC 1 to
    11, while no older than 10 s). C only: the distances are cached per reference generation, a uint32_t in the
    public sb_bridge (core/sbcore.h, "bumped whenever it changes"; core/sbcore.c, 0 means never measured). After it
    wraps, the rule must still hold."""

    def test_generation_counter_wrap(self):
        b = harness.c_bridge()
        feed(b, tf.ownship(*REF), 99.0)
        for i in range(1024 - 1):
            feed(b, dg_uat(FILL + i, NEAR), 99.5)
        feed(b, dg_uat(F, FAR_SE), 99.9)           # heard last, so only its distance can make it the victim
        cstate(b).ref_gen = 0xFFFFFFFF             # the last value before the wrap
        feed(b, dg_uat(N1, NEW_POS), 100.0)
        got = addresses(b, 100.5)
        self.assertNotIn(F, got)
        self.assertIn(N1, got)
        self.assertEqual(len(got), 1024)


# ------------------------------------------------------------------ Python UAT decoder (uat.py)
def basic_payload(**kw):
    """A basic UAT ADS-B message (payload type 0: header and state vector, no mode status, DO-282B)."""
    fields = dict(mdb_type=0, long=False, address=0xA1B2C3, lat_raw=0x17D2A0, lon_raw=0xB06666, alt_raw=241, nic=8,
                  airground=0, vel_a=signed11(100), vel_b=signed11(0))
    fields.update(kw)
    return pack(Payload(**fields))


class TestPythonUatDecoderFields(unittest.TestCase):
    """Evidence: independent (DO-282B: emergency status and NACp are mode status fields, which a basic message does
    not carry; a velocity component code 0 means not available; GDL 90 ICD Traffic Report: track type 0 is "not
    valid", NACp 0 unknown, emergency 0 none) and documented requirement (uat.py UatReport: track_type "0 invalid";
    decode_mdb decodes an already corrected payload; decode_frame decodes a Sentry 0x24 frame, None if invalid; the C
    decoder's fec_errors is "left 0" for a payload, docs/Decoder-Spec.md)."""

    def test_basic_message_has_no_mode_status_values(self):
        r = production_uat.decode_mdb(basic_payload())
        self.assertFalse(r.has_ms)
        self.assertEqual((r.emergency, r.nacp), (0, 0))
        c = harness.c_decode_uat(basic_payload())
        self.assertEqual((c.emergency, c.nacp), (0, 0))

    def test_no_track_is_track_type_0(self):
        for kw in (dict(vel_a=0, vel_b=signed11(0)), dict(vel_a=signed11(100), vel_b=0)):   # a component missing
            r = production_uat.decode_mdb(basic_payload(**kw))
            self.assertIsNone(r.track_deg, kw)
            self.assertEqual(r.track_type, 0, kw)

    def test_payload_has_no_corrected_errors(self):
        for long in (False, True):
            payload = basic_payload() if not long else pack(Payload(mdb_type=1, address=0xA1B2C3, lat_raw=0x17D2A0,
                                                                    lon_raw=0xB06666, alt_raw=241, nic=8))
            self.assertEqual(production_uat.decode_mdb(payload).fec_errors, 0, long)

    def test_frame_must_be_0x24(self):
        block = harness.uat_block(basic_payload())
        self.assertIsNotNone(production_uat.decode_frame(b"\x24\xff\xff\xff" + block), "control: a valid frame")
        for frame in (b"\x25\xff\xff\xff" + block, b"\x14\xff\xff\xff" + block, b"", b"\x24", b"\x24\xff\xff"):
            self.assertIsNone(production_uat.decode_frame(frame), frame[:4].hex())


if __name__ == "__main__":
    unittest.main()
