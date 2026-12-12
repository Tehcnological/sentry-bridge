"""Position integrity, part 3: placing surface targets (1090ES type codes 5 to 8).

Specification: surface CPR (Riddle, "Surface position"; DO-260B Appendix A): 90-degree latitude and longitude
zones, so one message is unambiguous only within half a zone of a reference (45 NM in latitude; core/sbdecode.h:
"Only right within ... 45 NM (surface) of the reference"), and even a pair leaves the hemisphere and the
longitude quadrant open: the reference picks the candidate nearest to it. Type codes 5 to 8 are surface
position (Riddle, type code table). The reference is the Sentry's fix (NIC 1 to 11) or --ref
(SPECIFICATION-DECISIONS section 2); docs/Command-Line.md: a single message is placed within 60 NM of it.

Expected positions: verification/independent/cpr_reference.py (local decoding with the true position as the
reference gives where a message built for that position decodes). Both bridges, end to end.
"""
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
    position the newest message codes: single messages (even, odd) and pairs in both orders."""

    def test_type_codes(self):
        pos, ref = (33.4300, -112.0100), (33.4, -112.0)
        bad = []
        for tc in (5, 6, 7, 8):
            for name in ("python", "c"):
                for seq in ((0,), (1,), (0, 1), (1, 0)):
                    r = run(name, [surf(0x800000 + tc, pos, odd, tc) for odd in seq], ref=ref)
                    if not at(r, coded(pos, seq[-1])) or r.airborne:
                        bad.append((tc, name, seq, r and (r.lat, r.lon, r.airborne)))
        self.assertEqual(bad, [])


class TestSurfaceQuadrants(unittest.TestCase):
    """The reference chooses the latitude hemisphere and the longitude quadrant: targets in every quadrant, at
    high latitude (few longitude zones), on both sides of the equator and of the antimeridian with the reference
    across them, reference 5 NM away on four bearings; single messages and pairs."""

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
                        if not at(r, coded(pos, seq[-1])):
                            bad.append((name, pos, bearing, seq, r and (r.lat, r.lon)))
        return bad

    def test_quadrants(self):
        self.assertEqual(self.check(self.SITES), [])

    def test_equator_with_reference_across(self):
        """Within 0.03 degree of the equator, the reference 5 NM away is often on the other side: the hemisphere
        is the candidate nearest the reference, not the sign of the reference latitude."""
        self.assertEqual(self.check(self.EQUATOR), [])


class TestSurfaceRange(unittest.TestCase):
    """One surface message is unambiguous within 45 NM of the reference (half the 90 NM latitude zone; core/
    sbdecode.h), and docs/Command-Line.md places a single message within 60 NM. Inside both: placed at the decoded
    position. Beyond 45 NM one message decodes one zone (90 NM) nearer, so a report, if any, must be at the true
    position. A pair resolves the zone itself (the reference only picks the quadrant), so it must never be
    reported anywhere but at the true position."""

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
        self.assertEqual([c for c in self.single((10.0, 30.0)) + self.single((30.0,), own=True) if c[4] != 0.0], [])

    @unittest.expectedFailure
    def test_just_inside_45_nm(self):
        # SUSPECTED DEFECT (or an undocumented surface radius): 44 NM is inside both the 45 NM unambiguous range
        # (core/sbdecode.h) and the documented 60 NM single-message placement radius (docs/Command-Line.md), so the
        # target should be placed. Observed: both bridges report nothing at 44 and 42 NM on every bearing (and at
        # 40 NM on some): the surface placement radius in use is smaller than any documented value.
        self.assertEqual([c for c in self.single((44.0,)) if c[4] != 0.0], [])

    @unittest.expectedFailure
    def test_single_messages_beyond_45_nm_are_not_misplaced(self):
        # SUSPECTED DEFECT: Riddle / DO-260B surface local decoding is valid only within half a zone (45 NM).
        # Expected: a single surface message from 46 to 200 NM is not reported, or reported where it is.
        # Observed in both bridges: from 55 NM (east and west), 59 NM and beyond, including 100 and 200 NM, the
        # target is reported in a neighbouring zone, 90 to 185 NM from where it is (for example 61 NM north is
        # reported about 29 NM south of the reference).
        self.assertEqual([c for c in self.single((46.0, 50.0, 55.0, 59.0, 61.0, 100.0, 200.0))
                          + self.single((59.0, 100.0), own=True) if c[4]], [])

    @unittest.expectedFailure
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
