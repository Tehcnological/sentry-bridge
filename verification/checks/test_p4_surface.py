"""Position integrity, part 3: placing surface targets (1090ES type codes 5 to 8).

Specification: surface CPR (Riddle, "Surface position"; DO-260B Appendix A): 90-degree latitude and longitude
zones, so one message is unambiguous only within half a zone of a reference (45 NM in latitude; core/sbdecode.h:
"Only right within ... 45 NM (surface) of the reference"), and even a pair leaves the hemisphere and the
longitude quadrant open: the reference picks the candidate nearest to it. Type codes 5 to 8 are surface
position (Riddle, type code table). The reference is the Sentry's fix (NIC 1 to 11) or --ref
(SPECIFICATION-DECISIONS section 2).

Changed in the closure phase (open item O1, SPECIFICATION-DECISIONS section 6): one surface message is right only
within 45 NM of its reference, and the receiver cannot know that a surface target is that close (from an aircraft
in flight it can be heard far beyond), so a single message never places a new surface target against ownship or
--ref. A first position comes from an even/odd pair; later single messages are decoded against the target's own
recent position (under 60 s old). The checks below that fed single messages to a new target expected a placement
(from docs/Command-Line.md's 60 NM, which describes airborne messages); they now expect none.

Expected positions: verification/independent/cpr_reference.py (local decoding with the true position as the
reference gives where a message built for that position decodes). Both bridges, end to end.
"""
import ctypes
import math
import random
import unittest

import harness
import test_features as tf
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr

HALF_CODE = 90.0 / (1 << 23) + 1e-12


def surf(icao, pos, odd, tc=7):
    return adsb.df17(icao, adsb.surface_position_me(pos[0], pos[1], odd, kt=12.0, track=90.0, tc=tc))


def coded(pos, odd):
    yz, xz = adsb.cpr_surface(pos[0], pos[1], odd)
    return cpr.local(yz, xz, odd, *pos, span=90)


def at(got, want):
    return got is not None and abs(got.lat - want[0]) <= HALF_CODE and abs((got.lon - want[1] + 180) % 360 - 180) <= HALF_CODE


def run(name, msgs, ref=None, own=None, t0=10.0):
    """Feed messages 0.2 s apart (after an ownship report, if given); the report of the target, or None."""
    b = harness.both_bridges(**({"ref": ref} if ref else {}))[name]
    if own:
        b.feed(own, harness.SENTRY, t0 - 0.05)
    for i, m in enumerate(msgs):
        b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, t0 + 0.2 * i)
    icao = int.from_bytes(msgs[0][1:4], "big")
    rs = [r for r in harness.reports(b.tick(t0 + 0.2 * len(msgs))) if r.address == icao]
    return rs[0] if rs else None


class TestSurfaceTypeCodes(unittest.TestCase):
    """Every surface type code 5 to 8 is placed, on the ground (GDL90 ICD Table 9: misc bit 3 clear), at the
    position the newest message codes: pairs in both orders. A single message (even, odd) places nothing (O1)."""

    def test_type_codes(self):
        pos, ref = (33.4300, -112.0100), (33.4, -112.0)
        bad = []
        for tc in (5, 6, 7, 8):
            for name in ("python", "c"):
                for seq in ((0,), (1,), (0, 1), (1, 0)):
                    r = run(name, [surf(0x800000 + tc, pos, odd, tc) for odd in seq], ref=ref)
                    if len(seq) == 1:
                        if r is not None:
                            bad.append((tc, name, seq, "single message placed", r.lat, r.lon))
                    elif not at(r, coded(pos, seq[-1])) or r.airborne:
                        bad.append((tc, name, seq, r and (r.lat, r.lon, r.airborne)))
        self.assertEqual(bad, [])


class TestSurfaceQuadrants(unittest.TestCase):
    """The reference chooses the latitude hemisphere and the longitude quadrant: targets in every quadrant, at
    high latitude (few longitude zones), on both sides of the equator and of the antimeridian with the reference
    across them, reference 5 NM away on four bearings; pairs placed, single messages not placed (O1)."""

    SITES = [(33.43, -112.01), (-33.95, 151.18), (51.47, -0.45), (51.47, 0.45), (-22.81, -43.25),
             (35.55, 139.78), (-16.5, 179.97), (-16.5, -179.97), (64.13, -21.94), (78.25, 15.5), (-77.85, 166.67)]
    EQUATOR = [(0.03, 32.44), (-0.03, 32.44), (0.01, -78.4), (-0.01, -78.4)]

    def check(self, sites):
        bad = []
        for k, pos in enumerate(sites):
            for bearing in (0.0, 90.0, 180.0, 270.0):
                ref = tf.offset(pos, bearing, 5.0)
                for seq in ((0,), (1,), (0, 1), (1, 0)):
                    msgs = [surf(0x810000 + k, pos, odd) for odd in seq]
                    for name in ("python", "c"):
                        r = run(name, msgs, ref=ref)
                        if (r is not None) if len(seq) == 1 else not at(r, coded(pos, seq[-1])):
                            bad.append((name, pos, bearing, seq, r and (r.lat, r.lon)))
        return bad

    def test_quadrants(self):
        self.assertEqual(self.check(self.SITES), [])

    def test_equator_with_reference_across(self):
        """Within 0.03 degree of the equator, the reference 5 NM away is often on the other side: the hemisphere
        is the candidate nearest the reference, not the sign of the reference latitude."""
        self.assertEqual(self.check(self.EQUATOR), [])


class TestSurfaceRange(unittest.TestCase):
    """One surface message is unambiguous only within 45 NM of the reference (half the 90 NM latitude zone; core/
    sbdecode.h); beyond, it decodes one zone (90 NM) nearer. The receiver cannot tell which, so a single message
    places no new surface target at any distance (O1). A pair resolves the zone itself (the reference only picks
    the quadrant): it is reported at the true position at every distance up to the 300 NM global-fix limit
    (SPECIFICATION-DECISIONS section 6), and not at all beyond it. Once placed, a target's single messages are
    decoded against its own position, so a target far from the reference stays where it is."""

    def single(self, distances, own=False):
        """(impl, NM, bearing, odd, error NM or None when not reported) for every single message."""
        out = []
        for nm in distances:
            for bearing in (0.0, 90.0, 180.0, 270.0):
                pos = tf.offset(tf.OWN, bearing, nm)
                for odd in (0, 1):
                    for name in ("python", "c"):
                        kw = {"own": tf.ownship(nic=8, nacp=9)} if own else {"ref": tf.OWN}
                        r = run(name, [surf(0x820002, pos, odd)], **kw)
                        err = None if r is None else (0.0 if at(r, coded(pos, odd)) else
                                                      round(tf.dist_nm((r.lat, r.lon), pos), 1))
                        out.append((name, nm, bearing, odd, err))
        return out

    def test_well_inside_45_nm(self):
        # O1: even well inside 45 NM a single message places nothing (the bridge cannot know the target is there)
        self.assertEqual([c for c in self.single((0.5, 10.0, 30.0)) + self.single((30.0,), own=True)
                          if c[4] is not None], [])

    def test_just_inside_45_nm(self):
        self.assertEqual([c for c in self.single((40.0, 44.0)) if c[4] is not None], [])

    def test_single_messages_beyond_45_nm_are_not_misplaced(self):
        # SUSPECTED DEFECT: Riddle / DO-260B surface local decoding is valid only within half a zone (45 NM).
        # Expected: a single surface message from 46 to 200 NM is not reported, or reported where it is.
        # Observed in both bridges: from 55 NM (east and west), 59 NM and beyond, including 100 and 200 NM, the
        # target is reported in a neighbouring zone, 90 to 185 NM from where it is (for example 61 NM north is
        # reported about 29 NM south of the reference).
        self.assertEqual([c for c in self.single((46.0, 50.0, 55.0, 59.0, 61.0, 100.0, 200.0))
                          + self.single((59.0, 100.0), own=True) if c[4]], [])

    def test_pairs_beyond_45_nm(self):
        # SUSPECTED DEFECT: an even/odd surface pair is globally decodable (Riddle, "Surface position": the pair
        # fixes the position within the 90-degree zone, the reference picks the quadrant), so a pair must not be
        # placed in the wrong zone. Observed in both bridges: a pair 59 NM from the reference (all four bearings,
        # both orders) is reported 90 to 94 NM from the target; at 46 and 50 NM the pair is not reported.
        bad = []
        for nm in (46.0, 50.0, 59.0, 100.0):
            for bearing in (0.0, 90.0, 180.0, 270.0):
                pos = tf.offset(tf.OWN, bearing, nm)
                for seq in ((0, 1), (1, 0)):
                    for name in ("python", "c"):
                        r = run(name, [surf(0x820003, pos, odd) for odd in seq], ref=tf.OWN)
                        if r is not None and not at(r, coded(pos, seq[-1])):
                            bad.append((name, nm, bearing, seq, round(tf.dist_nm((r.lat, r.lon), pos), 1)))
        self.assertEqual(bad, [])

    def test_pairs_placed_at_every_range(self):
        """O1 regression: a pair is reported at the true position from 0.5 NM to 299 NM (both orders, four
        bearings, --ref and a Sentry fix as the reference), and not reported 301 NM away or more."""
        bad = []
        for nm in (0.5, 44.0, 46.0, 55.0, 90.0, 135.0, 180.0, 250.0, 299.0, 301.0, 400.0):
            for bearing in (0.0, 90.0, 180.0, 270.0):
                pos = tf.offset(tf.OWN, bearing, nm)
                for seq in ((0, 1), (1, 0)):
                    for name in ("python", "c"):
                        for kw in ({"ref": tf.OWN}, {"own": tf.ownship(nic=8, nacp=9)}):
                            r = run(name, [surf(0x820004, pos, odd) for odd in seq], **kw)
                            ok = r is None if nm > 300 else at(r, coded(pos, seq[-1]))
                            if not ok:
                                bad.append((name, nm, bearing, seq, list(kw), r and round(tf.dist_nm((r.lat, r.lon), pos), 1)))
        self.assertEqual(bad, [])

    def test_single_messages_follow_the_target_far_away(self):
        """O1 regression: placed by a pair 100 NM from the reference, a target's later single messages (positions
        0.01 to 0.05 NM along its track, even and odd) are decoded against its own position: each report is where
        the message codes, never one zone nearer the reference."""
        bad = []
        for bearing in (0.0, 90.0, 180.0, 270.0):
            start = tf.offset(tf.OWN, bearing, 100.0)
            for name in ("python", "c"):
                b = harness.both_bridges(ref=tf.OWN)[name]
                for i, odd in enumerate((0, 1)):
                    b.feed(harness.sentry_modes_datagram(surf(0x820005, start, odd)), harness.SENTRY, 10.0 + 0.2 * i)
                for k in range(1, 6):
                    pos, odd = tf.offset(start, 45.0, 0.01 * k), k % 2
                    now = 10.4 + 1.0 * k
                    b.feed(harness.sentry_modes_datagram(surf(0x820005, pos, odd)), harness.SENTRY, now)
                    rs = [r for r in harness.reports(b.tick(now + 0.1)) if r.address == 0x820005]
                    if not rs or not at(rs[0], coded(pos, odd)):
                        bad.append((name, bearing, k, rs and round(tf.dist_nm((rs[0].lat, rs[0].lon), pos), 2)))
        self.assertEqual(bad, [])


def c_surface(even, odd, t_even, t_odd, ref):
    lib = harness.lib()
    lib.sbd_cpr_surface.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                    ctypes.c_double, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lib.sbd_cpr_surface.restype = ctypes.c_int
    lat, lon = ctypes.c_double(), ctypes.c_double()
    ok = lib.sbd_cpr_surface(even, odd, t_even, t_odd, float(ref[0]), float(ref[1]), ctypes.byref(lat), ctypes.byref(lon))
    return (lat.value, lon.value) if ok else None


class TestSurfacePairDecoder(unittest.TestCase):
    """O1 regression, decoder level: sbd_cpr_surface (core/sbdecode.h) against the exact surface-pair oracle
    (verification/independent/cpr_reference.global_surface, written from the Riddle's 'Surface position'): same
    rejection, and the same position within 1e-9 degree, for seeded random positions and references up to 40
    degrees away (any reference within 45 degrees picks the right hemisphere and quadrant), both message orders,
    and the edge cases pyModeS 2.22 gets wrong: a receiver within a few degrees of the equator with the target
    across it, and a receiver near the antimeridian with the target across it."""

    def check(self, pos, ref, bad):
        e = adsb.df17(0x840001, adsb.surface_position_me(pos[0], pos[1], 0))
        o = adsb.df17(0x840001, adsb.surface_position_me(pos[0], pos[1], 1))
        ye, xe = adsb.cpr_surface(pos[0], pos[1], 0)
        yo, xo = adsb.cpr_surface(pos[0], pos[1], 1)
        for newest_odd in (False, True):
            want = cpr.global_surface(ye, xe, yo, xo, newest_odd, *ref)
            got = c_surface(e, o, float(not newest_odd), float(newest_odd), ref)
            if (want is None) != (got is None) or (want is not None and (
                    abs(got[0] - want[0]) > 1e-9 or abs((got[1] - want[1] + 180) % 360 - 180) > 1e-9)):
                bad.append((pos, ref, newest_odd, want, got))
            if want is not None and (abs(want[0] - pos[0]) > 0.01 or abs((want[1] - pos[1] + 180) % 360 - 180) > 0.1):
                bad.append(("oracle far from the true position", pos, ref, newest_odd, want))

    def test_reference_not_finite(self):
        """A NaN or infinite reference picks no hemisphere or quadrant: rejected (core/sbdecode.h), not a
        position (before the follow-up round 2 fix, C and Python returned success with longitude 0). C and the
        Python reference (bridge.cpr_pair) alike; each coordinate alone."""
        import bridge
        pos = (33.5, -112.0)
        e = adsb.df17(0x840001, adsb.surface_position_me(pos[0], pos[1], 0))
        o = adsb.df17(0x840001, adsb.surface_position_me(pos[0], pos[1], 1))
        bad = []
        for v in (math.nan, math.inf, -math.inf):
            for ref in ((v, pos[1]), (pos[0], v), (v, v)):
                for newest_odd in (False, True):
                    got = c_surface(e, o, float(not newest_odd), float(newest_odd), ref)
                    py = bridge.cpr_pair(e.hex(), o.hex(), float(not newest_odd), float(newest_odd), ref)
                    if got is not None or py is not None:
                        bad.append((ref, newest_odd, got, py))
        self.assertEqual(bad, [])
        self.assertIsNotNone(c_surface(e, o, 0.0, 1.0, pos))

    def test_random(self):
        rnd, bad = random.Random(42), []
        for _ in range(3000):
            pos = (rnd.uniform(-86.5, 86.5), rnd.uniform(-180, 180))
            ref = (max(-90.0, min(90.0, pos[0] + rnd.uniform(-40, 40))), pos[1] + rnd.uniform(-40, 40))
            self.check(pos, ref, bad)
        self.assertEqual(bad[:10], [], f"{len(bad)} wrong")

    def test_pairs_straddling_an_nl_transition_are_rejected(self):
        """Even and odd surface positions on opposite sides of a longitude-zone transition latitude (NL differs):
        no position, as the exact oracle says, in both hemispheres and both message orders (Riddle: a pair whose
        latitudes have different NL cannot be decoded)."""
        bad = []
        for n in (59, 45, 30, 10, 3, 2):
            t = cpr.transition_lat(n)
            for sign in (1, -1):
                for de, do in ((-0.002, 0.002), (0.002, -0.002)):
                    pe, po = (sign * (t + de), 20.0), (sign * (t + do), 20.0)
                    ye, xe = adsb.cpr_surface(*pe, 0)
                    yo, xo = adsb.cpr_surface(*po, 1)
                    e = adsb.df17(0x840002, adsb.surface_position_me(*pe, 0))
                    o = adsb.df17(0x840002, adsb.surface_position_me(*po, 1))
                    for newest_odd in (False, True):
                        want = cpr.global_surface(ye, xe, yo, xo, newest_odd, pe[0], 20.0)
                        got = c_surface(e, o, float(not newest_odd), float(newest_odd), (pe[0], 20.0))
                        if want is not None or got is not None:
                            bad.append((n, sign, de, newest_odd, want, got))
        self.assertEqual(bad, [])

    def test_equator_and_antimeridian(self):
        bad = []
        for pos, ref in (((0.5, 30.0), (-0.1, 30.0)), ((-0.5, 30.0), (0.1, 30.0)), ((0.2, 30.0), (0.0, 30.0)),
                         ((-0.2, 30.0), (0.0, 30.0)), ((2.0, 30.0), (-3.0, 30.0)),
                         ((10.0, 179.8), (10.0, -179.9)), ((10.0, -179.8), (10.0, 179.9)),
                         ((-40.0, 179.99), (-40.0, -179.5)), ((-40.0, -179.99), (-40.0, 179.5))):
            self.check(pos, ref, bad)
        self.assertEqual(bad, [])


class TestSurfaceOwnPosition(unittest.TestCase):
    """SPECIFICATION-DECISIONS section 6, surface placement: after a pair places a target, a later single message is
    decoded against the target's own position (under 60 s old) and accepted under 40 NM of it. 35 s later (past
    the 30 s speed-check window), a message coding a position 38 NM away moves the target there; one coding 42 NM
    away is rejected: no report there (the first position, 35 s old, is past the output staleness). Both bridges,
    --ref."""

    def test_40_nm_from_its_own_position(self):
        bad = []
        start = tf.offset(tf.OWN, 90.0, 20.0)
        for nm, moves in ((38.0, True), (42.0, False)):
            for bearing in (0.0, 180.0):
                to = tf.offset(start, bearing, nm)
                for name in ("python", "c"):
                    b = harness.both_bridges(ref=tf.OWN)[name]
                    for i, odd in enumerate((1, 0)):
                        b.feed(harness.sentry_modes_datagram(surf(0x850001, start, odd)), harness.SENTRY, 10.0 + 0.2 * i)
                    b.feed(harness.sentry_modes_datagram(surf(0x850001, to, 1)), harness.SENTRY, 45.2)
                    rs = [r for r in harness.reports(b.tick(45.3)) if r.address == 0x850001]
                    ok = (rs and at(rs[0], coded(to, 1))) if moves else (not rs or at(rs[0], coded(start, 0)))
                    if not ok:
                        bad.append((name, nm, bearing, rs and (rs[0].lat, rs[0].lon)))
        self.assertEqual(bad, [])


class TestSurfacePairTiming(unittest.TestCase):
    """SPECIFICATION-DECISIONS section 6: the two halves of a pair arrive within 10 s (inclusive). A surface pair 10 s
    apart is placed and one 10 s plus one ulp apart is not. Both halves in one datagram (the same receive time):
    the message received last is the newer, so its own coded position is reported (even last or odd last)."""

    def test_window(self):
        bad, pos = [], (33.43, -112.01)
        for t1, placed in ((110.0, True), (math.nextafter(110.0, 111.0), False)):   # 110 - 100 = 10 exactly
            for name in ("python", "c"):
                b = harness.both_bridges(ref=(33.4, -112.0))[name]
                b.feed(harness.sentry_modes_datagram(surf(0x870001, pos, 1)), harness.SENTRY, 100.0)
                b.feed(harness.sentry_modes_datagram(surf(0x870001, pos, 0)), harness.SENTRY, t1)
                rs = [r for r in harness.reports(b.tick(t1 + 0.1)) if r.address == 0x870001]
                gap = t1 - 100.0
                if bool(rs) != placed:
                    bad.append((name, gap, rs and (rs[0].lat, rs[0].lon)))
        self.assertEqual(bad, [])

    def test_same_datagram_last_is_newer(self):
        bad = []
        pos = (51.47, -0.45)
        for last in (0, 1):
            for name in ("python", "c"):
                b = harness.both_bridges(ref=(51.4, -0.4))[name]
                data = harness.sentry_modes_datagram(surf(0x870002, pos, 1 - last)) + \
                    harness.sentry_modes_datagram(surf(0x870002, pos, last))
                b.feed(data, harness.SENTRY, 10.0)
                rs = [r for r in harness.reports(b.tick(10.1)) if r.address == 0x870002]
                if not rs or not at(rs[0], coded(pos, last)):
                    bad.append((name, last, rs and (rs[0].lat, rs[0].lon)))
        self.assertEqual(bad, [])


class TestPairsNeverMix(unittest.TestCase):
    """A CPR pair is two surface or two airborne messages (Riddle: surface and airborne positions use different zone
    sizes). An airborne odd followed within 10 s by a surface even of the same target places nothing (no reference
    hemisphere or zone can make them a pair), and nor does a surface odd followed by an airborne even."""

    def test_surface_after_airborne_and_back(self):
        bad = []
        pos = (33.43, -112.01)
        for first, second in (("air", "surf"), ("surf", "air")):
            for name in ("python", "c"):
                b = harness.both_bridges(ref=(33.4, -112.0))[name]
                for i, (kind, odd) in enumerate(((first, 1), (second, 0))):
                    m = surf(0x860001, pos, odd) if kind == "surf" else \
                        adsb.df17(0x860001, adsb.airborne_position_me(*pos, 3000, odd))
                    b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0 + 0.2 * i)
                rs = [r for r in harness.reports(b.tick(10.5)) if r.address == 0x860001]
                if rs:
                    bad.append((name, first, second, rs[0].lat, rs[0].lon))
        self.assertEqual(bad, [])


class TestSurfaceNeedsReference(unittest.TestCase):
    """A surface pair cannot be placed without a reference (hemisphere and quadrant unknown). The Sentry's fix is
    a reference only with NIC 1 to 11 (SPECIFICATION-DECISIONS section 2): each condition shown on its own."""

    def test_reference_conditions(self):
        pos = (33.43, -112.01)
        cases = [({}, False),                                                  # no reference at all
                 ({"ref": (33.4, -112.0)}, True),                              # fixed reference
                 ({"own": tf.ownship(lat=33.4, lon=-112.0, nic=8)}, True),     # fix, NIC 8
                 ({"own": tf.ownship(lat=33.4, lon=-112.0, nic=0)}, False),    # fix, integrity unknown
                 ({"own": tf.ownship(lat=33.4, lon=-112.0, nic=1)}, True),     # NIC 1: lowest known
                 ({"own": tf.ownship(lat=33.4, lon=-112.0, nic=12)}, False)]   # 12-15 unused: unknown
        for kw, placed in cases:
            for seq in ((0, 1), (1, 0)):
                for name in ("python", "c"):
                    r = run(name, [surf(0x830001, pos, odd) for odd in seq], **kw)
                    self.assertEqual(at(r, coded(pos, seq[-1])), placed, (name, kw.keys(), seq))
                    if not placed:
                        self.assertIsNone(r, (name, kw.keys(), seq))


if __name__ == "__main__":
    unittest.main()
