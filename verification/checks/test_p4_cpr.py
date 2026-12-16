"""Position integrity, part 1: CPR position decoding (1090ES airborne and surface, global and local).

Specification: the CPR algorithm of DO-260B Appendix A / ICAO Annex 10 Vol IV, as published in J. Sun, The 1090
Megahertz Riddle (verification/sources.json, "1090-riddle"), chapters "Airborne position" and "Surface position".
Expected positions come from verification/independent/cpr_reference.py (written from that text, exact rational
arithmetic, the NL special cases NL(0) = 59, NL(+/-87) = 2, NL = 1 beyond +/-87), which TestOracle cross-checks
against pyModeS. Inputs are built from raw 17-bit YZ/XZ codes, so every latitude tested is one the encoding
carries exactly.

Interfaces: the C decoder entry points sbd_cpr_global and sbd_cpr_local (core/sbdecode.h), and both bridges end
to end (Sentry 0x21 datagrams in, GDL90 Traffic Reports out, read with the ICD reader). A reported position is
compared within half a GDL90 code (ICD 3.5.1.3, 180 / 2^23 degrees; the bridges round to nearest,
SPECIFICATION-DECISIONS section 1).
"""
import ctypes
import math
import random
import unittest

import pyModeS as pms

import harness
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr

HALF_CODE = 90.0 / (1 << 23) + 1e-12
LONS = (-179.9999, -112.3, -0.004, 0.004, 45.678, 100.7, 179.9999)


# ------------------------------------------------------------------ message building (raw CPR codes)
def airborne_me(yz, xz, odd, feet=4500, tc=11):
    """DF17 airborne position ME (Riddle, "Airborne position": TC, SS, NICsb, ALT, T, F, LAT-CPR, LON-CPR)."""
    return (tc << 51 | adsb.altitude_code(feet) << 36 | odd << 34 | yz << 17 | xz).to_bytes(7, "big")


def surface_me(yz, xz, odd, tc=7):
    """DF17 surface position ME with no movement and no track (MOV 0, S 0)."""
    return (tc << 51 | odd << 34 | yz << 17 | xz).to_bytes(7, "big")


def codes(lat, lon, odd, span=360):
    """(yz, xz) for a latitude on the CPR grid, the longitude coded in that latitude's zones."""
    yz = cpr.encode_lat(lat, odd, span)
    return yz, cpr.encode_lon(lon, lat, odd, span)


def lon_err(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def close(got, want, tol):
    """Same position within tol degrees; at a pole every longitude is the same point."""
    if got is None or want is None:
        return got is None and want is None
    if abs(got[0] - want[0]) > tol:
        return False
    return abs(want[0]) == 90.0 or lon_err(got[1], want[1]) <= tol


# ------------------------------------------------------------------ production interfaces
def c_global(even, odd, t_even, t_odd):
    lib = harness.lib()
    lib.sbd_cpr_global.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
                                   ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lib.sbd_cpr_global.restype = ctypes.c_int
    lat, lon = ctypes.c_double(), ctypes.c_double()
    ok = lib.sbd_cpr_global(even, odd, t_even, t_odd, ctypes.byref(lat), ctypes.byref(lon))
    return (lat.value, lon.value) if ok else None


def c_local(msg, span, ref):
    lib = harness.lib()
    lib.sbd_cpr_local.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                  ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lat, lon = ctypes.c_double(), ctypes.c_double()
    lib.sbd_cpr_local(msg, float(span), float(ref[0]), float(ref[1]), ctypes.byref(lat), ctypes.byref(lon))
    return lat.value, lon.value


def run_bridges(targets, t0=10.0, spacing=0.1, **kw):
    """targets: {icao: [message, ...]} fed in order, spacing seconds apart. Returns {impl: {icao: report}}."""
    out = {}
    for name, b in harness.both_bridges(**kw).items():
        last = t0
        for icao, msgs in targets.items():
            for i, m in enumerate(msgs):
                last = max(last, t0 + spacing * i)
                b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, t0 + spacing * i)
        reps = {r.address: r for r in harness.reports(b.tick(last + 0.5))}
        out[name] = {icao: reps.get(icao) for icao in targets}
    return out


def reported(r):
    return None if r is None else (r.lat, r.lon)


# ------------------------------------------------------------------ transition cases
def transition_cases(n, sign):
    """Coded latitudes on both sides of the NL transition t(n), even and odd: (lat_even, lat_odd, kind) where
    kind is 'below' (both NL n), 'above' (both NL n - 1) or 'straddle' (the two NL differ: the pair must be
    rejected). Southern cases mirror the northern ones (the CPR grid is symmetric about the equator)."""
    t = cpr.TRANSITIONS[n]
    (_, _, e_lo), (_, _, e_hi) = cpr.grid_neighbours(t, 0)
    (_, _, o_lo), (_, _, o_hi) = cpr.grid_neighbours(t, 1)
    out = [(e_lo, o_lo, "below"), (e_hi, o_hi, "above"), (e_lo, o_hi, "straddle"), (e_hi, o_lo, "straddle")]
    return [(sign * a, sign * b, kind) for a, b, kind in out]


class TestOracle(unittest.TestCase):
    """The oracle against the published values and pyModeS, before anything is judged with it."""

    def test_transition_latitudes(self):
        # Riddle / DO-260B NL transition table values also used in test_modes_oracle.py
        for n, published in ((59, 10.47047130), (30, 59.95459277), (3, 86.53536998), (2, 87.0)):
            self.assertAlmostEqual(cpr.TRANSITIONS[n], published, delta=1e-8, msg=n)
        for n, t in cpr.TRANSITIONS.items():
            if n > 2:
                self.assertEqual((cpr.nl(t - 1e-7), cpr.nl(t + 1e-7)), (n, n - 1), n)
                self.assertEqual(cpr.nl(-t - 1e-7), n - 1, n)
        self.assertEqual((cpr.nl(0.0), cpr.nl(87.0), cpr.nl(-87.0), cpr.nl(87.0 + 1e-9), cpr.nl(90.0)), (59, 2, 2, 1, 1))

    def test_against_pymodes(self):
        rnd = random.Random(4)
        bad = []
        for _ in range(1500):
            lat, lon = rnd.uniform(-86.9, 86.9), rnd.uniform(-180, 180)
            e, o = adsb.cpr_airborne(lat, lon, 0), adsb.cpr_airborne(lat, lon, 1)
            em, om = adsb.df17(0x111111, airborne_me(*e, 0)).hex(), adsb.df17(0x111111, airborne_me(*o, 1)).hex()
            for newest_odd in (False, True):
                want = cpr.global_airborne(*e, *o, newest_odd)
                got = pms.adsb.position(em, om, int(not newest_odd), int(newest_odd))
                if not close(got if got and got[0] is not None else None, want, 1e-9):
                    bad.append((lat, lon, newest_odd, want, got))
            ref = (lat + rnd.uniform(-1, 1), lon + rnd.uniform(-1, 1))
            for odd, (yz, xz), m in ((0, e, em), (1, o, om)):
                if not close(pms.adsb.position_with_ref(m, *ref), cpr.local(yz, xz, odd, *ref), 1e-9):
                    bad.append(("local", lat, lon, ref))
            # surface: pyModeS picks the hemisphere by the sign of the reference latitude, so keep away from 0
            slat = math.copysign(max(abs(lat), 1.0), lat)
            se, so = adsb.cpr_surface(slat, lon, 0), adsb.cpr_surface(slat, lon, 1)
            sem, som = adsb.df17(0x111111, surface_me(*se, 0)).hex(), adsb.df17(0x111111, surface_me(*so, 1)).hex()
            sref = (slat + rnd.uniform(-0.3, 0.3), lon + rnd.uniform(-0.3, 0.3))
            want = cpr.global_surface(*se, *so, True, *sref)
            got = pms.adsb.surface_position(sem, som, 0, 1, *sref)
            if not close(tuple(got) if got and got[0] is not None else None, want, 1e-9):
                bad.append(("surface", slat, lon, want, got))
            if not close(pms.adsb.surface_position_with_ref(som, *sref), cpr.local(*so, 1, *sref, span=90), 1e-9):
                bad.append(("surface local", slat, lon))
        self.assertEqual(bad, [])


class TestNLTransitionsCApi(unittest.TestCase):
    """Every NL transition latitude t(n), n = 3..59 (n = 2, 87 degrees, is in TestPolar), both hemispheres: the
    coded latitudes just below and just above t(n), even and odd. A pair whose two latitudes have the same NL
    decodes to the oracle position, with the newer message placing it; a pair that straddles t(n) is rejected
    (Riddle: "if NL(lat_even) != NL(lat_odd) ... the position cannot be computed")."""

    def test_global_pairs(self):
        bad, kinds = [], set()
        for n in range(3, 60):
            for sign in (1, -1):
                for lat_e, lat_o, kind in transition_cases(n, sign):
                    self.assertGreater(min(cpr.margin_to_transition(lat_e), cpr.margin_to_transition(lat_o)), 1e-9)
                    for lon in LONS:
                        e, o = codes(lat_e, lon, 0), codes(lat_o, lon, 1)
                        em, om = adsb.df17(0x222222, airborne_me(*e, 0)), adsb.df17(0x222222, airborne_me(*o, 1))
                        for newest_odd in (False, True):
                            want = cpr.global_airborne(*e, *o, newest_odd)
                            kinds.add((kind, want is None))
                            got = c_global(em, om, *((0.0, 1.0) if newest_odd else (1.0, 0.0)))
                            if not close(got, want, 1e-9):
                                bad.append((n, sign, kind, lon, newest_odd, want, got))
        self.assertEqual(kinds, {("below", False), ("above", False), ("straddle", True)})
        self.assertEqual(bad, [], "(n, hemisphere, case, lon, odd newest, oracle, sbd_cpr_global)")

    def test_local_decoding_on_both_sides(self):
        """sbd_cpr_local with a reference 0.01 degree away: the latitude zone and NL(lat) - F longitude zones."""
        bad = []
        for n in range(3, 60):
            for sign in (1, -1):
                for lat_e, lat_o, kind in transition_cases(n, sign)[:2]:
                    for odd, lat in ((0, lat_e), (1, lat_o)):
                        for lon in LONS:
                            yz, xz = codes(lat, lon, odd)
                            ref = (lat - 0.01 * sign, lon + 0.01)
                            want = cpr.local(yz, xz, odd, *ref)
                            self.assertTrue(close(want, cpr.local(yz, xz, odd, lat, lon), 1e-12), (n, lat, lon))
                            got = c_local(adsb.df17(0x222222, airborne_me(yz, xz, odd)), 360, ref)
                            if not close(got, want, 1e-9):
                                bad.append((n, sign, kind, odd, lon, want, got))
        self.assertEqual(bad, [])


class TestNLTransitionsBridges(unittest.TestCase):
    """The same transition pairs end to end through both bridges with no reference: a same-side pair is reported
    at the oracle position, the newer message placing it; a straddling pair is not reported."""

    def test_pairs_end_to_end(self):
        bad = []
        for n in range(3, 60):
            for sign in (1, -1):
                targets, want = {}, {}
                for k, (lat_e, lat_o, kind) in enumerate(transition_cases(n, sign)):
                    for j, lon in enumerate((LONS[(n + k) % len(LONS)], LONS[(n + k + 3) % len(LONS)])):
                        e, o = codes(lat_e, lon, 0), codes(lat_o, lon, 1)
                        for newest_odd in (False, True):
                            icao = 0x300000 + k * 16 + j * 2 + newest_odd
                            em, om = adsb.df17(icao, airborne_me(*e, 0)), adsb.df17(icao, airborne_me(*o, 1))
                            targets[icao] = [em, om] if newest_odd else [om, em]
                            want[icao] = (kind, lon, newest_odd, cpr.global_airborne(*e, *o, newest_odd))
                for name, reps in run_bridges(targets).items():
                    for icao, (kind, lon, newest_odd, w) in want.items():
                        got = reported(reps[icao])
                        if not close(got, w, HALF_CODE):
                            bad.append((name, n, sign, kind, lon, newest_odd, w, got))
        self.assertEqual(bad, [], "(impl, n, hemisphere, case, lon, odd newest, oracle, reported)")


class TestPolar(unittest.TestCase):
    """87 degrees (NL 2 to 1), beyond it and the poles; NL(+/-87) = 2 and NL = 1 for |lat| > 87 (Riddle, NL
    function; DO-260B A.1.7.2.d)."""

    STEP_E = 6.0 / (1 << 17)

    def pairs(self):
        """(lat_even, lat_odd): 87 itself is on the even grid (6 x 14.5); the odd grid has no 87."""
        (_, _, o_lo), (_, _, o_hi) = cpr.grid_neighbours(87.0, 1)
        out = [(87.0, o_lo), (87.0 - self.STEP_E, o_lo)]           # both NL 2
        for target in (87.001, 87.5, 88.0, 89.0, 89.99, 90.0):       # both NL 1
            out.append((cpr.snap_lat(target, 0), cpr.snap_lat(target, 1)))
        return out

    def check(self, pairs, sign):
        bad = []
        for lat_e, lat_o in pairs:
            lat_e, lat_o = sign * lat_e, sign * lat_o
            for lon in LONS:
                e, o = codes(lat_e, lon, 0), codes(lat_o, lon, 1)
                em, om = adsb.df17(0x444444, airborne_me(*e, 0)), adsb.df17(0x444444, airborne_me(*o, 1))
                for newest_odd in (False, True):
                    want = cpr.global_airborne(*e, *o, newest_odd)
                    got = c_global(em, om, *((0.0, 1.0) if newest_odd else (1.0, 0.0)))
                    if not close(got, want, 1e-9):
                        bad.append(("sbd_cpr_global", lat_e, lat_o, lon, newest_odd, want, got))
                for odd, lat, (yz, xz) in ((0, lat_e, e), (1, lat_o, o)):
                    ref = (lat - sign * 0.02, lon)
                    want = cpr.local(yz, xz, odd, *ref)
                    got = c_local(adsb.df17(0x444444, airborne_me(yz, xz, odd)), 360, ref)
                    if not close(got, want, 1e-9):
                        bad.append(("sbd_cpr_local", lat, lon, odd, want, got))
            targets, want = {}, {}
            for k, lon in enumerate(LONS):
                e, o = codes(lat_e, lon, 0), codes(lat_o, lon, 1)
                for newest_odd in (False, True):
                    icao = 0x450000 + 2 * k + newest_odd
                    em, om = adsb.df17(icao, airborne_me(*e, 0)), adsb.df17(icao, airborne_me(*o, 1))
                    targets[icao] = [em, om] if newest_odd else [om, em]
                    want[icao] = cpr.global_airborne(*e, *o, newest_odd)
            for name, reps in run_bridges(targets).items():
                for icao, w in want.items():
                    if not close(reported(reps[icao]), w, HALF_CODE):
                        bad.append((name, lat_e, lat_o, w, reported(reps[icao])))
        return bad

    def test_at_87_beyond_and_poles(self):
        for sign in (1, -1):
            self.assertEqual(self.check(self.pairs(), sign), [], sign)

    def test_just_above_87(self):
        """Coded latitudes in (87, 87.001): NL is 1 by the specification. Even latitudes 87 + k x 6 / 2^17,
        k = 1..18, paired with the odd latitude just above 87 (same NL 1), and the even one just above 87 with the
        odd one just below (NL 1 and 2: the pair must be rejected)."""
        # Fixed in the closure phase (open item O3); the record of the defect follows.
        # SUSPECTED DEFECT: DO-260B A.1.7.2.d / Riddle NL(): NL(lat) = 1 for |lat| > 87, so a pair in
        # (87, 87.00087] decodes with one longitude zone (even) and the straddling pair is rejected. Observed:
        # both implementations treat |lat| within 1e-8 + 1e-5 x 87 (0.00087 degree) of 87 as 87 (NL 2;
        # docs/Decoder-Spec.md NL step 2, also pyModeS's isclose), so these positions are placed in the wrong
        # longitude zone (tens of degrees of longitude away: up to about 280 NM at that latitude) and the straddling
        # pair is accepted. Example: even 87.0000458, true longitude -112.3, sbd_cpr_global gives -56.15 (about
        # 176 NM east); through both bridges an even-newest pair is reported there.
        (_, _, o_lo), (_, _, o_hi) = cpr.grid_neighbours(87.0, 1)
        pairs = [(87.0 + k * self.STEP_E, o_hi) for k in range(1, 19)] + [(87.0 + self.STEP_E, o_lo)]
        self.assertEqual(cpr.global_airborne(*codes(pairs[-1][0], 10, 0), *codes(o_lo, 10, 1), True), None)
        bad = self.check(pairs, 1) + self.check(pairs, -1)
        self.assertEqual(bad, [])

    def test_lat_outside_90_is_never_reported(self):
        """GDL90 ICD 3.5.1.3: latitude is limited to +/-90. A pair whose zone index puts the even latitude at
        123 degrees (j = 20) has equal NL (1) on both sides, so the CPR arithmetic yields 123; it must not reach
        the EFB as a latitude beyond 90."""
        yz0, yz1 = 1 << 16, round((29.5 - 20) / 60 * (1 << 17))
        self.assertGreater(cpr.global_airborne(yz0, 0, yz1, 0, False)[0], 90)
        targets = {0x460001: [adsb.df17(0x460001, airborne_me(yz0, 0, 0)), adsb.df17(0x460001, airborne_me(yz1, 0, 1))],
                   0x460002: [adsb.df17(0x460002, airborne_me(yz1, 0, 1)), adsb.df17(0x460002, airborne_me(yz0, 0, 0))]}
        for name, reps in run_bridges(targets).items():
            for icao, r in reps.items():
                self.assertTrue(r is None or abs(r.lat) <= 90.0, (name, hex(icao), r and r.lat))



class TestEquatorAndAntimeridian(unittest.TestCase):
    """Zone-index wrap-around: latitude 0 and one code either side (NL(0) = 59 is a special case of the closed
    form), the even/odd zone index j and the longitude zone index m going negative (mod), and longitude at and
    either side of +/-180, globally and locally with a reference on the other side of the antimeridian."""

    def test_global_and_local(self):
        step_e, step_o = 6.0 / (1 << 17), (360.0 / 59) / (1 << 17)
        lats = [(0.0, 0.0), (step_e, step_o), (-step_e, -step_o), (5.5, 5.5), (-5.5, -5.5)]
        lons = (-180.0, -179.99995, 179.99995, -0.00001, 0.0, 0.00001, 6.0, -6.0)
        bad = []
        for k, (le, lo) in enumerate(lats):
            le, lo = cpr.snap_lat(le, 0), cpr.snap_lat(lo, 1)
            targets, want = {}, {}
            for j, lon in enumerate(lons):
                e, o = codes(le, lon, 0), codes(lo, lon, 1)
                em, om = adsb.df17(0x500000, airborne_me(*e, 0)), adsb.df17(0x500000, airborne_me(*o, 1))
                for newest_odd in (False, True):
                    w = cpr.global_airborne(*e, *o, newest_odd)
                    self.assertTrue(close(w, (lo if newest_odd else le, lon), 1e-4), (le, lon))
                    if not close(c_global(em, om, *((0.0, 1.0) if newest_odd else (1.0, 0.0))), w, 1e-9):
                        bad.append(("global", le, lon, newest_odd))
                for odd, lat, (yz, xz) in ((0, le, e), (1, lo, o)):
                    for ref in ((lat + 0.05, lon - 0.05), (lat - 0.05, lon + 0.05)):
                        ref = (ref[0], (ref[1] + 180) % 360 - 180)
                        w = cpr.local(yz, xz, odd, *ref)
                        self.assertTrue(close(w, (lat, lon), 1e-4), (lat, lon, ref))
                        if not close(c_local(adsb.df17(0x500000, airborne_me(yz, xz, odd)), 360, ref), w, 1e-9):
                            bad.append(("local", lat, lon, odd, ref))
                icao = 0x510000 + k * 16 + j
                targets[icao] = [adsb.df17(icao, airborne_me(*e, 0)), adsb.df17(icao, airborne_me(*o, 1))]
                want[icao] = cpr.global_airborne(*e, *o, True)
            for name, reps in run_bridges(targets).items():
                for icao, w in want.items():
                    if not close(reported(reps[icao]), w, HALF_CODE):
                        bad.append((name, le, lo, w, reported(reps[icao])))
        self.assertEqual(bad, [])


class TestPairRecency(unittest.TestCase):
    """Riddle, global decoding: the position is computed from the most recent message of the pair. A target
    moving 0.5 NM north between the even and the odd message: the newer one's latitude is the answer."""

    A, B = (40.0, -100.0), (40.0 + 0.5 / 60, -100.0)

    def msgs(self, icao, first, second, odd_first):
        f = codes(cpr.snap_lat(first[0], int(odd_first)), first[1], int(odd_first))
        s = codes(cpr.snap_lat(second[0], int(not odd_first)), second[1], int(not odd_first))
        return adsb.df17(icao, airborne_me(*f, int(odd_first))), adsb.df17(icao, airborne_me(*s, int(not odd_first))), f, s

    def test_c_api(self):
        for odd_newest in (False, True):
            # older message at A, newer at B
            older, newer, fc, sc = self.msgs(0x600001, self.A, self.B, odd_first=not odd_newest)
            e_msg, o_msg = (older, newer) if odd_newest else (newer, older)
            e, o = (fc, sc) if odd_newest else (sc, fc)
            want = cpr.global_airborne(*e, *o, odd_newest)
            self.assertLess(abs(want[0] - self.B[0]), 1e-4)
            got = c_global(e_msg, o_msg, *((0.0, 1.0) if odd_newest else (1.0, 0.0)))
            self.assertTrue(close(got, want, 1e-9), (odd_newest, want, got))

    def test_bridges(self):
        """Fed in arrival order 2 s apart: the second message places the target; a third (even, at C, 0.5 NM on)
        moves it to C (0.5 NM in 2 s is inside the 900 kt position-jump limit of 0.6 NM)."""
        C = (40.0 + 1.0 / 60, -100.0)
        targets, want = {}, {}
        for k, odd_first in enumerate((False, True)):
            icao = 0x600010 + k
            first, second, fc, sc = self.msgs(icao, self.A, self.B, odd_first)
            targets[icao] = [first, second]
            e, o = (sc, fc) if odd_first else (fc, sc)
            want[icao] = cpr.global_airborne(*e, *o, not odd_first)
            self.assertLess(abs(want[icao][0] - self.B[0]), 1e-4)
        icao = 0x600020
        first, second, fc, sc = self.msgs(icao, self.A, self.B, odd_first=False)
        third_codes = codes(cpr.snap_lat(C[0], 0), C[1], 0)
        targets[icao] = [first, second, adsb.df17(icao, airborne_me(*third_codes, 0))]
        want[icao] = cpr.global_airborne(*third_codes, *sc, False)
        self.assertLess(abs(want[icao][0] - C[0]), 1e-4)
        for name, reps in run_bridges(targets, spacing=2.0).items():
            for icao, w in want.items():
                self.assertTrue(close(reported(reps[icao]), w, HALF_CODE), (name, hex(icao), w, reported(reps[icao])))



class TestLocalReferenceRange(unittest.TestCase):
    """Local decoding picks the zone whose coded latitude (and then longitude) is nearest the reference: right
    while the target is within half a zone of the reference, aliased by one zone beyond (Riddle, "locally
    unambiguous position"; core/sbdecode.h: "Only right within 180 NM (airborne) or 45 NM (surface) of the
    reference"). Boundaries at exactly half a zone (exact in binary for even zones of 6 and 1.5 degrees),
    1e-6 degree either side, and 1.5 zones; latitude and longitude separately."""

    def test_latitude_half_zone(self):
        bad = []
        for span in (360, 90):
            for odd in (0, 1):
                dlat = span / (60 - odd)
                yz, z = 40000, 5
                lat = cpr.grid_lat(z, yz, odd, span)
                lon = 10.25
                xz = cpr.encode_lon(lon, lat, odd, span)
                msg = adsb.df17(0x700000, (airborne_me if span == 360 else surface_me)(yz, xz, odd))
                offsets = [-1.5 * dlat, -dlat / 2 - 1e-6, -dlat / 2 + 1e-6, 0.0, dlat / 2 - 1e-6, dlat / 2 + 1e-6,
                           1.5 * dlat]
                if odd == 0:
                    offsets += [-dlat / 2, dlat / 2]     # exact ties: floor(x + 1/2) rounds the half up
                for d in offsets:
                    ref = (lat + d, lon)
                    want = cpr.local(yz, xz, odd, *ref, span=span)
                    inside = abs(d) < dlat / 2 or d == -dlat / 2
                    self.assertEqual(abs(want[0] - lat) < 1e-9, inside, (span, odd, d))
                    got = c_local(msg, span, ref)
                    if not close(got, want, 1e-9):
                        bad.append((span, odd, d, want, got))
        self.assertEqual(bad, [])

    def test_longitude_half_zone(self):
        """At a latitude where NL = 36 the even longitude zone is exactly 10 degrees (360 / 36), so the half-zone
        tie is exact in binary."""
        lat = cpr.grid_lat(8, 107000, 0)          # 52.9 degrees: NL 36
        self.assertEqual(cpr.nl(lat), 36)
        yz = cpr.encode_lat(lat, 0)
        bad = []
        for zone in (1, -17, 17):
            xz = 30000
            lon = 10.0 * (zone + xz / (1 << 17))   # a coded longitude, exact in binary
            msg = adsb.df17(0x700001, airborne_me(yz, xz, 0))
            for d in (-15.0, -5.0, -5.0 + 1e-6, -5.0 - 1e-6, 0.0, 5.0 - 1e-6, 5.0, 5.0 + 1e-6, 15.0):
                ref = (lat, lon + d)
                want = cpr.local(yz, xz, 0, *ref)
                self.assertEqual(lon_err(want[1], lon) < 1e-9, abs(d) < 5.0 or d == -5.0, (lon, d))
                if not close(c_local(msg, 360, ref), want, 1e-9):
                    bad.append((lon, d, want, c_local(msg, 360, ref)))
        self.assertEqual(bad, [])

    def test_documented_radius_is_unambiguous(self):
        """core/sbdecode.h: right within 180 NM (airborne) and 45 NM (surface). Reference 179.9 NM (44.9 NM) from
        the target on 8 bearings at latitudes up to 85 degrees: the decoded position is the target's."""
        import test_features as tf
        bad = []
        for span, nm in ((360, 179.9), (90, 44.9)):
            for lat0 in (-85.0, -60.0, -33.0, 0.5, 10.0, 33.5, 52.0, 70.0, 85.0):
                for odd in (0, 1):
                    lat, lon = cpr.snap_lat(lat0, odd, span), -100.2
                    yz, xz = codes(lat, lon, odd, span)
                    msg = adsb.df17(0x700002, (airborne_me if span == 360 else surface_me)(yz, xz, odd))
                    for bearing in range(0, 360, 45):
                        ref = tf.offset((lat, lon), bearing, nm)
                        want = cpr.local(yz, xz, odd, *ref, span=span)
                        got = c_local(msg, span, ref)
                        truth = cpr.local(yz, xz, odd, lat, lon, span=span)   # the reference on the target
                        if not close(want, truth, 1e-12) or not close(got, want, 1e-9):
                            bad.append((span, lat0, odd, bearing, want, got))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
