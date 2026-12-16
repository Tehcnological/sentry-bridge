"""Pass-4 gap checks, set E (gaps/requirement-gaps-sbcore-1.md), part 2: 1090ES position handling and the target
table (admission and eviction).

Requirements: verification/SPECIFICATION-DECISIONS.md sections 3, 4, 6 and 7, verification/requirements.json
REQ-SPEED-GATE, docs/Decoder-Spec.md (CPR formulas, evaluated here in double precision exactly as written there),
DO-260B type codes (pyModeS), the GDL90 ICD coordinate ranges. Drivers and the expected-table model come from
test_p4_table (Rig: every scenario fills the table from empty in time order, expected outcomes are computed from
the section 7 rules) and test_p4_speed_gate; positions from the independent builders. Slot order is checked on the
C core only (it is not a documented notion of the Python bridge). Nothing here is taken from a run of the product.

Evidence classes: SPECIFICATION-DECISIONS sections 6 and 7 are marked there as proposed and awaiting owner review;
they are still documents, so checks resting on them are "documented requirement" unless the gap file marks the
statement itself as proposed.
"""
import math
import unittest

import harness
import pyModeS as pms
import test_features as tf
import test_p4_speed_gate as sg
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import p4a_boundary as pb
from test_p4_table import (ACQ, C_IMPLS, FAR, IMPLS, MID, NEAR, NEW, NEW2, REF, X_POS, X2_POS, F, L,
                           P0, S, X, X1, X2, Y, Newcomer, Rig, Target, after, before, dg_ident, full,
                           nc_even, nc_ident, nc_uat)

HALF_CODE = 90.0 / (1 << 23) + 1e-12
BITS = 131072.0


# ------------------------------------------------------------------ docs/Decoder-Spec.md, in double precision
def spec_nl(lat):
    if abs(lat) <= 1e-08:
        return 59
    if abs(lat) == 87:   # Decoder-Spec NL step 2 (closure phase, O3: DO-260B A.1.7.2, no tolerance band)
        return 2
    if lat > 87 or lat < -87:
        return 1
    a = 1 - math.cos(math.pi / (2 * 15))
    b = math.pow(math.cos(math.pi / 180 * abs(lat)), 2)
    return int(math.floor(2 * math.pi / math.acos(1 - a / b)))


def spec_local(yz, xz, odd, lat_ref, lon_ref, span=360.0):
    YZ, XZ = yz / BITS, xz / BITS
    dlat = span / 59 if odd else span / 60
    j = math.floor(0.5 + lat_ref / dlat - YZ)
    lat = dlat * (j + YZ)
    ni = spec_nl(lat) - odd
    dlon = span / ni if ni > 0 else span
    m = math.floor(0.5 + lon_ref / dlon - XZ)
    lon = dlon * (m + XZ)
    if lon > 180:
        lon -= 360
    elif lon < -180:
        lon += 360
    return lat, lon


def at(got, want):
    return got is not None and abs(got[0] - want[0]) <= HALF_CODE and abs((got[1] - want[1] + 180) % 360 - 180) <= HALF_CODE


def report_pos(b, addr, t):
    rs = [r for r in harness.reports(b.tick(t)) if r.message_id == 20 and r.address == addr]
    return (rs[0].lat, rs[0].lon) if rs else None


def msg_airborne(addr, yz, xz, odd, tc=11):
    return harness.sentry_modes_datagram(pb.airborne_msg(addr, yz, xz, odd, tc=tc))


def msg_surface(addr, yz, xz, odd, tc=7, kt=12.0, trk_code=32):
    me = tc << 51 | adsb.movement_code(kt) << 44 | 1 << 43 | trk_code << 36 | odd << 34 | yz << 17 | xz
    return harness.sentry_modes_datagram(adsb.df17(addr, me.to_bytes(7, "big")))


def crowded(impl, f0=1098.0, fill_pos=NEAR, **kw):
    """Section 7 rule 3 setup (as test_p4_table.TestRefusal): fillers positioned near the reference, 33 acquiring
    targets heard by identification only, the earliest (ACQ) first heard at f0, so rule 2b chooses ACQ."""
    rig = Rig(impl, **kw)
    rig.fill(1097.0, rig.n - 33, pos=fill_pos)
    rig.ident(ACQ, f0)
    for i in range(1, 33):
        rig.ident(ACQ + i, f0 + i / 128)
    rig.run()
    full(rig)
    return rig


# ------------------------------------------------------------------ MODES-POSITION-TYPECODES
NON_POSITION_TCS = (0, 19, 23, 24, 25, 26, 27, 30)


def position_bits(tc, pos, odd):
    """An ME field whose bits 8..55 are those of a TC 11 airborne position at pos, with type code tc."""
    me = int.from_bytes(adsb.airborne_position_me(pos[0], pos[1], 5000, odd), "big")
    return ((me & ((1 << 51) - 1)) | tc << 51).to_bytes(7, "big")


class TestModesPositionTypeCodes(unittest.TestCase):
    """MODES-POSITION-TYPECODES. Evidence: independent (DO-260B type code table, pyModeS): only type codes 5-8, 9-18
    and 20-22 carry a position. Messages of type code 23 (and the other non-position codes) whose remaining bits are
    a valid airborne position never create, move or report a position, and do not count as placeable at
    admission."""

    def test_decoder_and_oracle(self):
        bad = []
        for tc in NON_POSITION_TCS:
            m = adsb.df17(0xAB0001, position_bits(tc, REF, 0))
            self.assertEqual(pms.adsb.typecode(m.hex()), tc)
            r = harness.c_decode_modes(m)
            if r is not None and r.has_cpr:
                bad.append(tc)
        self.assertEqual(bad, [])

    def test_never_creates_a_position(self):
        bad = []
        for tc in NON_POSITION_TCS:
            for name in ("python", "c"):
                for kw in ({}, {"ref": REF}):
                    b = harness.both_bridges(**kw)[name]
                    addr = 0xAB0100 + tc
                    for i, odd in enumerate((0, 1)):
                        b.feed(harness.sentry_modes_datagram(adsb.df17(addr, position_bits(tc, NEAR, odd))),
                               harness.SENTRY, 10.0 + 0.25 * i)
                    if report_pos(b, addr, 10.75) is not None:
                        bad.append((name, tc, bool(kw)))
        self.assertEqual(bad, [])

    def test_never_moves_a_tracked_position(self):
        """A target positioned by a TC 11 pair at NEAR, then (1 s later) a TC 23 message whose bits encode a
        position 1 NM north: the report stays at the pair's position."""
        P = cpr.global_airborne(*adsb.cpr_airborne(*NEAR, 0), *adsb.cpr_airborne(*NEAR, 1), True)
        Q = pb.offset(NEAR, 0.0, 1.0)
        bad = []
        for tc in (23, 0, 24):
            for name in ("python", "c"):
                b = harness.both_bridges(ref=REF)[name]
                addr = 0xAB0200 + tc
                for i, odd in enumerate((0, 1)):
                    b.feed(harness.sentry_modes_datagram(adsb.df17(addr, adsb.airborne_position_me(*NEAR, 5000, odd))),
                           harness.SENTRY, 10.0 + 0.25 * i)
                for i, odd in enumerate((0, 1)):
                    b.feed(harness.sentry_modes_datagram(adsb.df17(addr, position_bits(tc, Q, odd))),
                           harness.SENTRY, 11.25 + 0.25 * i)
                got = report_pos(b, addr, 12.0)
                if not at(got, P):
                    bad.append((name, tc, got))
        self.assertEqual(bad, [])

    def test_not_placeable_at_admission(self):
        """Crowded table, victim first heard 1 s ago (rule 3), --ref: a TC 23 newcomer whose bits would decode 10 NM
        from the reference is refused; the same bits as TC 11 are admitted (control). Changed in the closure phase
        (open item O2): one TC 11 message no longer places a newcomer against the reference, so it is refused too;
        the type-code control is now an uncrowded table, where a TC 11 even/odd pair is placed and a TC 23 pair
        (the same bits) is not. Changed in the follow-up round (section 7 rule 3): the TC 11 message's distance
        (10 NM) is sure, so it is admitted in place of ACQ (admitted on no distance), still without a position."""
        Q = pb.offset(REF, 45.0, 10.0)
        bad = []
        for impl in IMPLS:
            for tc, admitted in ((23, False), (11, True)):
                rig = crowded(impl, ref=REF)
                nc = Newcomer(NEW, harness.sentry_modes_datagram(adsb.df17(NEW, position_bits(tc, Q, 0))), "1090")
                bad += [(tc,) + e for e in rig.event(1099.0, nc, ACQ if admitted else None)]
                if report_pos(rig.b, NEW, 1099.0) is not None:
                    bad.append((impl, tc, "placed by one message"))
        for impl in ("python", "c"):
            for tc in (23, 11):
                b = harness.both_bridges(ref=REF)[impl]
                for i, odd in enumerate((1, 0)):
                    b.feed(harness.sentry_modes_datagram(adsb.df17(0xAB0300 + tc, position_bits(tc, Q, odd))),
                           harness.SENTRY, 10.0 + 0.25 * i)
                got = report_pos(b, 0xAB0300 + tc, 11.0)
                if (got is not None) != (tc == 11):
                    bad.append(("uncrowded pair", impl, tc, got))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ POSITION-COORDINATE-RANGE
def yz_for(lat, j, odd):
    dlat = 360.0 / (59 if odd else 60)
    return round((lat / dlat - j) * BITS)


# (label, odd, yz, xz, reference for single-message and crowded paths, own-position nominal, accepted)
COORD_CASES = [
    ("lat exactly 90", 0, 0, 0, (90.0, 0.0), (89.8, 0.0), True),
    ("lat 89.5", 0, yz_for(89.5, 14, 0), 0, (90.0, 0.0), (89.8, 0.0), True),
    ("lat 90.5", 0, yz_for(90.5, 15, 0), 0, (90.0, 0.0), (89.8, 0.0), False),
    ("lat exactly -90", 0, 0, 0, (-90.0, 0.0), (-89.8, 0.0), True),
    ("lat -89.5", 0, yz_for(-89.5, -15, 0), 0, (-90.0, 0.0), (-89.8, 0.0), True),
    ("lat -90.6 (odd)", 1, yz_for(-90.6, -15, 1), 0, (-90.0, 0.0), (-89.8, 0.0), False),
    ("lon exactly -180", 0, yz_for(86.8, 14, 0), 0, (86.8, -175.0), (86.8, -175.0), True),
    ("lon -179.5", 0, yz_for(86.8, 14, 0), round(0.5 / 180 * BITS), (86.8, -175.0), (86.8, -175.0), True),
    ("lon exactly 180", 0, yz_for(86.8, 14, 0), 0, (86.8, 175.0), (86.8, 175.0), True),
    ("lon 179.5", 0, yz_for(86.8, 14, 0), round(179.5 / 180 * BITS), (86.8, 175.0), (86.8, 175.0), True),
]


class TestPositionCoordinateRange(unittest.TestCase):
    """POSITION-COORDINATE-RANGE. Evidence: documented requirement (SPECIFICATION-DECISIONS section 6, "within"
    includes the limit; GDL90 ICD 3.5.1.3 ranges). A decoded position is valid with latitude in -90..90 and longitude
    in -180..180, both ends included. Local CPR decoding (docs/Decoder-Spec.md, evaluated in double precision as
    written) against a reference at or near a pole reaches latitudes beyond 90; with two longitude zones (latitude
    86.8) m = -1 or 1 with XZ = 0 gives exactly -180 or 180. Every case is inside the distance limit, so only the
    coordinate range can reject. Paths: single-message placement against --ref, a crowded-table newcomer (rule 3,
    placeable or refused), and a tracked target decoded against its own position 35 s after its pair (past the 30 s
    jump-gate window, under the 60 s own-position window). An accepted position is reported where it decodes
    (longitude compared modulo 360: 180 is coded as -180 in GDL90)."""

    def test_oracle_self_check(self):
        """The cases decode where their labels say, by the document's formula and by the exact CPR oracle."""
        for label, odd, yz, xz, ref, own, ok in COORD_CASES:
            got = spec_local(yz, xz, odd, *ref)
            ex = cpr.local(yz, xz, odd, *ref)
            self.assertTrue(abs(got[0] - ex[0]) < 1e-9 and abs((got[1] - ex[1] + 180) % 360 - 180) < 1e-9, label)
            self.assertEqual((-90 <= got[0] <= 90) and (-180 <= got[1] <= 180), ok, (label, got))
            self.assertLess(pb.dist_nm(ref, got), 60.0, label)
            self.assertEqual(spec_local(yz, xz, odd, *own), got, label)
        exact = {c[0]: spec_local(c[2], c[3], c[1], *c[4]) for c in COORD_CASES if "exactly" in c[0]}
        self.assertEqual([exact["lat exactly 90"][0], exact["lat exactly -90"][0], exact["lon exactly -180"][1],
                          exact["lon exactly 180"][1]], [90.0, -90.0, -180.0, 180.0])

    def test_single_message_against_ref(self):
        """Changed in the closure phase (open item O2): a single message is never placed against --ref, so no case
        is reported, whatever its coordinates."""
        bad = []
        for label, odd, yz, xz, ref, own, ok in COORD_CASES:
            for name in ("python", "c"):
                b = harness.both_bridges(ref=ref)[name]
                b.feed(msg_airborne(0xAC0001, yz, xz, odd), harness.SENTRY, 10.0)
                got = report_pos(b, 0xAC0001, 10.5)
                if got is not None:
                    bad.append((name, label, got))
        self.assertEqual(bad, [])

    def test_crowded_newcomer(self):
        """Changed in the closure phase (open item O2): a single 1090ES message never places a crowded-table
        newcomer, whatever its coordinates. Changed in the follow-up round (section 7 rule 3): a newcomer whose
        message decodes to a valid position near the reference has a sure distance and is admitted in place of ACQ
        (admitted on no distance); one decoding beyond the coordinate range tells no distance and is refused."""
        bad = []
        for label, odd, yz, xz, ref, own, ok in COORD_CASES:
            for impl in IMPLS:
                rig = crowded(impl, fill_pos=pb.offset(ref, 180.0 if ref[0] > 0 else 0.0, 2.0), ref=ref)
                nc = Newcomer(NEW, msg_airborne(NEW, yz, xz, odd), "1090")
                bad += [(label,) + e for e in rig.event(1099.0, nc, ACQ if ok else None)]
                if report_pos(rig.b, NEW, 1099.0) is not None:
                    bad.append((impl, label, "position", report_pos(rig.b, NEW, 1099.0)))
        self.assertEqual(bad, [])

    def test_tracked_target(self):
        bad = []
        for label, odd, yz, xz, ref, own, ok in COORD_CASES:
            P = cpr.global_airborne(*adsb.cpr_airborne(*own, 0), *adsb.cpr_airborne(*own, 1), True)
            want = spec_local(yz, xz, odd, *P)
            self.assertEqual(want, spec_local(yz, xz, odd, *ref), label)
            for name in ("python", "c"):
                b, addr = harness.both_bridges()[name], 0xAC0100
                for i, o in enumerate((0, 1)):
                    b.feed(harness.sentry_modes_datagram(adsb.df17(addr, adsb.airborne_position_me(*own, 5000, o))),
                           harness.SENTRY, 100.0 + 0.5 * i)
                if not at(report_pos(b, addr, 100.5), P):
                    bad.append((name, label, "setup pair not reported"))
                for t in (110.0, 120.0, 130.0):
                    b.feed(dg_ident(addr), harness.SENTRY, t)
                b.feed(msg_airborne(addr, yz, xz, odd), harness.SENTRY, 135.5)
                got = report_pos(b, addr, 135.5)
                if not (at(got, want) if ok else got is None):
                    bad.append((name, label, got))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ JUMP-GATE-ZERO-ELAPSED
class TestJumpGateZeroElapsed(unittest.TestCase):
    """JUMP-GATE-ZERO-ELAPSED. Evidence: documented requirement (SPECIFICATION-DECISIONS sections 3 and 6: the gate
    applies while the last position is under 30 s old, which includes 0; REQ-SPEED-GATE limit 900 kt x dt + 0.1 NM).
    A second position with the same timestamp and no heartbeat in between: the coded position nearest below 0.1 NM is
    accepted, the nearest above and a 5 NM jump are rejected. UAT (whole latitude codes) and 1090ES (CPR codes
    decoded against the target's own position), both bridges."""

    def test_uat(self):
        below, above, skipped = sg.uat_north(0.1)
        self.assertEqual(skipped, 0)
        far = (sg.C0[0] + round(5.0 / 60.0 / pb.UAT_LSB), sg.C0[1])
        bad = []
        for codes, ok in ((below[0], True), (above[0], False), (far, False)):
            for name in ("python", "c"):
                if sg.uat_accepted(name, 100.0, 100.0, codes) != ok:
                    bad.append((name, codes, ok))
        self.assertEqual(bad, [])

    def test_1090(self):
        """Pair: even at 99.75, odd at 100.0 (the accepted position, at 100.0). Then an odd message at 100.0 (odd,
        so that a pair with the stored even and a decode against the own position give the same place)."""
        below, above, skipped = pb.straddle(pb.cpr_local_cands(pb.offset(sg.P0, 0.0, 0.1), 1, sg.P0), sg.P0, 0.1)
        self.assertEqual(skipped, 0)
        far = adsb.cpr_airborne(*pb.offset(sg.P0, 0.0, 5.0), 1)
        bad = []
        for codes, ok in ((below[0], True), (above[0], False), (far, False)):
            for name in ("python", "c"):
                b = harness.both_bridges()[name]
                b.feed(harness.sentry_modes_datagram(pb.airborne_msg(sg.ES_ICAO, *sg.E0, 0)), harness.SENTRY, 99.75)
                b.feed(harness.sentry_modes_datagram(pb.airborne_msg(sg.ES_ICAO, *sg.O0, 1)), harness.SENTRY, 100.0)
                b.tick(100.0)
                b.feed(harness.sentry_modes_datagram(pb.airborne_msg(sg.ES_ICAO, *codes, 1)), harness.SENTRY, 100.0)
                if sg.reported_at(b, sg.ES_ICAO, 100.0, cpr.local(*codes, 1, *sg.P0)) != ok:
                    bad.append((name, codes, ok))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ OWN-POSITION-REFERENCE-AGE
class TestOwnPositionReferenceAge(unittest.TestCase):
    """OWN-POSITION-REFERENCE-AGE. Evidence: documented requirement (SPECIFICATION-DECISIONS sections 4 and 6: a
    single message is decoded against the target's own last position while it is under 60 s old; surface placement
    under 40 NM of the reference). Surface target first placed at P by an even/odd pair (odd 0.1 s before the even,
    since open item O1 a single message places no new surface target) against a fresh Sentry fix O1 (5 NM away), kept
    alive by identification. A surface message for Q (0.5 NM from P) at pos_t + 60 less one ulp is decoded against
    P and accepted. At exactly pos_t + 60 the own position is not used: with --ref R (Q 42 NM away) or a fresh fix
    O2 (Q 42 NM away) it is not placed (O1: one message is never placed against a reference); with neither, it gives no
    position, and (C, sb_target public fields) no speed or track update. The Python bridge's target object is not a
    documented interface, so the speed and track part is checked on the C core only."""

    R = REF
    Q = pb.offset(REF, 0.0, 42.0)
    P = pb.offset(Q, 180.0, 0.5)
    O1 = pb.offset(P, 90.0, 5.0)
    O2 = pb.offset(Q, 0.0, 42.0)

    def run_case(self, name, t1, mode):
        kw = {"ref": self.R} if mode == "ref" else {}
        b = harness.both_bridges(**kw)[name]
        addr = 0xAD0001
        b.feed(tf.ownship(lat=self.O1[0], lon=self.O1[1], nic=8), harness.SENTRY, 999.75)
        pyz, pxz = adsb.cpr_surface(*self.P, 0)
        b.feed(msg_surface(addr, *adsb.cpr_surface(*self.P, 1), 1, kt=12.0, trk_code=32), harness.SENTRY, 999.9)
        b.feed(msg_surface(addr, pyz, pxz, 0, kt=12.0, trk_code=32), harness.SENTRY, 1000.0)
        p_dec = spec_local(pyz, pxz, 0, *pb.gdl90_quantized(self.O1), span=90.0)
        setup = at(report_pos(b, addr, 1000.0), p_dec)
        for t in (1010.0, 1020.0, 1030.0, 1040.0, 1050.0, 1055.0):
            b.feed(dg_ident(addr), harness.SENTRY, t)
        if mode == "own":
            b.feed(tf.ownship(lat=self.O2[0], lon=self.O2[1], nic=8), harness.SENTRY, t1 - 0.5)
        qyz, qxz = adsb.cpr_surface(*self.Q, 1)
        b.feed(msg_surface(addr, qyz, qxz, 1, kt=30.0, trk_code=64), harness.SENTRY, t1)
        q_dec = spec_local(qyz, qxz, 1, *p_dec, span=90.0)
        return b, setup, report_pos(b, addr, t1), q_dec

    def test_age_boundary(self):
        self.assertGreater(pb.dist_nm(self.R, self.Q), 41.9)
        self.assertGreater(pb.dist_nm(pb.gdl90_quantized(self.O2), self.Q), 41.9)
        self.assertLess(pb.dist_nm(pb.gdl90_quantized(self.O1), self.P), 6.0)
        bad = []
        for mode in ("ref", "own", "none"):
            for t1, ok in ((before(1060.0), True), (1060.0, False), (1060.5, False)):
                for name in ("python", "c"):
                    b, setup, got, want = self.run_case(name, t1, mode)
                    if not setup:
                        bad.append((name, mode, "setup: P not placed"))
                    if not (at(got, want) if ok else got is None):
                        bad.append((name, mode, t1 - 1000.0, got))
        self.assertEqual(bad, [])

    def test_no_speed_or_track_update_without_reference(self):
        bad = []
        for t1, updated in ((before(1060.0), True), (1060.0, False)):
            b, *_ = self.run_case("c", t1, "none")
            found = [Target.from_address(b.lib.sb_target_at(b.buf, i)) for i in range(4)]
            found = [t for t in found if t.used and t.icao == 0xAD0001]
            got = [(t.gs_t, t.trk_t, t.gs_kt, t.track_deg) for t in found]
            want = [(t1, t1, 30.0, 180.0) if updated else (1000.0, 1000.0, 12.0, 90.0)]
            if got != want:
                bad.append((t1 - 1000.0, got, want))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ ADMISSION-SINGLE-MESSAGE-PLACEMENT
class TestAdmissionSingleMessagePlacement(unittest.TestCase):
    """ADMISSION-SINGLE-MESSAGE-PLACEMENT. Evidence: documented requirement (SPECIFICATION-DECISIONS section 7 step 3
    and section 6). Crowded table, rule 3 would refuse (victim first heard 1 s ago), --ref. A newcomer whose own
    message places it is admitted (the victim evicted) and reported where the message decodes: airborne type codes
    9-18 and 20-22 with the 360-degree zone within 60 NM; airborne beyond 60 NM is refused. Surface type codes 5-8
    are refused at every distance (open item O1, closure phase: one surface message never places a new target;
    before, under 40 NM placed it). Distances are those of the decoded positions (section 6 metric), asserted on
    the stated side of each airborne limit.

    Changed in the closure phase (open item O2): one airborne message never places a new target either; the last
    field of each case says on which side of 60 NM its decoded position lies. Changed in the follow-up round (section
    7 rule 3): below 60 NM an airborne message's distance is sure, so the newcomer is admitted in place of ACQ
    (admitted on no distance), still without a position; beyond 60 NM, and on the surface, it is refused."""

    def cases(self):
        out = []
        for tc in (5, 6, 7, 8):
            out.append((f"surface tc {tc} 20 NM", "s", tc, 20.0, 45.0, 0, False))
        for tc, odd in ((5, 0), (8, 0), (5, 1)):
            out += [(f"surface tc {tc} 39.9 NM", "s", tc, 39.9, 0.0, odd, False),
                    (f"surface tc {tc} 40.5 NM", "s", tc, 40.5, 0.0, odd, False)]
        out.append(("surface tc 8 45 NM", "s", 8, 45.0, 120.0, 0, False))
        for tc in (9, 18, 20, 22):
            out.append((f"airborne tc {tc} 45 NM", "a", tc, 45.0, 120.0, 0, True))
        for tc in (9, 22):
            out += [(f"airborne tc {tc} 59.5 NM", "a", tc, 59.5, 300.0, 1, True),
                    (f"airborne tc {tc} 60.5 NM", "a", tc, 60.5, 300.0, 1, False)]
        return out

    def test_placement(self):
        bad = []
        for label, kind, tc, nm, bearing, odd, below in self.cases():
            nominal = pb.offset(REF, bearing, nm)
            span = 90.0 if kind == "s" else 360.0
            yz, xz = (adsb.cpr_surface if kind == "s" else adsb.cpr_airborne)(*nominal, odd)
            want = spec_local(yz, xz, odd, *REF, span=span)
            d = pb.dist_nm(REF, want)
            limit = 40.0 if kind == "s" else 60.0
            if kind == "a":
                self.assertTrue(d <= limit if below else d > limit, (label, d))
            data = msg_surface(NEW, yz, xz, odd, tc=tc) if kind == "s" else msg_airborne(NEW, yz, xz, odd, tc=tc)
            for impl in IMPLS:
                rig = crowded(impl, ref=REF)
                bad += [(label,) + e for e in rig.event(1099.0, Newcomer(NEW, data, "1090"), ACQ if below and kind == "a"
                                                        else None)]
                if report_pos(rig.b, NEW, 1099.0) is not None:
                    bad.append((impl, label, "position", report_pos(rig.b, NEW, 1099.0), want))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ TABLE-TIME-BOUNDARIES
class TestTableTimeBoundaries(unittest.TestCase):
    """TABLE-TIME-BOUNDARIES. Evidence: documented requirement (SPECIFICATION-DECISIONS section 7 boundaries list and
    section 4). Variants of the boundaries that separate first heard from last heard, and the refusal period's end
    (victim's first heard + 2 s) from the refusal time + 0.5 s."""

    def survivors(self, rig, t, keep, gone):
        return rig.probes(t, [(a, True) for a in keep] + ([(gone, False)] if gone is not None else []))

    def test_acquiring_ends_exactly_10_s_after_first_heard(self):
        """X first heard at 1000 (identification), heard again at 1009, never positioned; F positioned 50 NM from
        --ref. A newcomer at exactly 1010: X is no longer acquiring, so it is not reported (2a) and goes before F
        (2c). Control 1010 less one ulp: X acquiring, F goes."""
        bad = []
        for t, victim in ((1010.0, X), (before(1010.0), F)):
            for impl in IMPLS:
                rig = Rig(impl, ref=REF)
                rig.ident(X, 1000.0)
                rig.ident(X, 1009.0)
                rig.uat(F, FAR, 1007.0)
                rig.fill(1007.0, rig.n - 2)
                rig.run()
                full(rig)
                bad += [(t - 1000.0,) + e for e in rig.event(t, nc_uat(), victim)]
                bad += [(t - 1000.0,) + e for e in self.survivors(rig, t, [] if victim == X else [X],
                                                                   X if victim == X else None)]
        self.assertEqual(bad, [])

    def test_position_exactly_stale_old_with_recent_messages(self):
        """X: a 1090ES pair at pos_t = 1000.25, then an identification 1 s before the newcomer (last heard recent,
        position old). Position exactly stale_s old (7.5 and 15, sums exact in binary): still reported, so F (farthest
        from --ref) goes; one ulp older: X is not reported (2a) and goes."""
        bad = []
        for s in (15.0, 7.5):
            for t, victim in ((1000.25 + s, F), (after(1000.25 + s), X)):
                for impl in IMPLS:
                    rig = Rig(impl, ref=REF, stale_s=s)
                    rig.pair(X, X_POS, 1000.25)
                    rig.ident(X, t - 1)
                    rig.uat(F, FAR, t - 2)
                    rig.fill(t - 2, rig.n - 2)
                    rig.run()
                    full(rig)
                    case = (s, t - 1000.25)
                    bad += [case + e for e in rig.event(t, nc_uat(), victim)]
                    bad += [case + e for e in self.survivors(rig, t, [X] if victim == F else [],
                                                             X if victim == X else None)]
        self.assertEqual(bad, [])

    def test_refusal_uses_first_heard_not_last_heard(self):
        """33 acquiring; the earliest, ACQ, first heard at f0 = 1098.375 and heard again at f0 + 1.5. A newcomer at
        f0 + 2 exactly: ACQ was first heard 2 s ago, so it is evicted and the newcomer admitted; at f0 + 2 less one
        ulp the newcomer is refused."""
        f0 = 1098.375
        bad = []
        for t, refused in ((f0 + 2.0, False), (before(f0 + 2.0), True)):
            for impl in IMPLS:
                rig = Rig(impl)
                rig.fill(1097.0, rig.n - 33)
                rig.ident(ACQ, f0)
                for i in range(1, 33):
                    rig.ident(ACQ + i, f0 + i / 128)
                rig.ident(ACQ, f0 + 1.5)
                rig.run()
                full(rig)
                case = (t - f0,)
                bad += [case + e for e in rig.event(t, nc_ident(), None if refused else ACQ)]
                checks = [(ACQ, True), (NEW, False)] if refused else [(NEW, True), (ACQ, False)]
                bad += [case + e for e in rig.probes(t, checks)]
        self.assertEqual(bad, [])

    def test_no_scan_period_ends_at_victim_first_heard_plus_2_s(self):
        """Refusal at 1099.25 with the victim first heard at 1098.5 (0.75 s): the no-scan period lasts until 1100.5
        (victim + 2 s), not refusal + 0.5 s. S's position (1085.125) is stale from 1100.125 on, so a scan evicts S
        (2a). N2 (identification) at 1100.25 and 1100.5 less one ulp: refused, S kept; at 1100.5: S evicted."""
        bad = []
        for t2, evicted in ((1100.25, False), (before(1100.5), False), (1100.5, True)):
            for impl in IMPLS:
                rig = Rig(impl)
                rig.uat(S, MID, 1085.125)
                rig.fill(1097.0, rig.n - 34)
                rig.ident(ACQ, 1098.5)
                for i in range(1, 33):
                    rig.ident(ACQ + i, 1098.5 + i / 128)
                rig.run()
                full(rig)
                bad += [(t2,) + e for e in rig.event(1099.25, nc_ident(), None)]
                bad += [(t2,) + e for e in rig.event(t2, nc_ident(NEW2), S if evicted else None)]
                checks = [(ACQ, True)] + ([(NEW2, True), (S, False)] if evicted else [(S, True), (NEW2, False)])
                bad += [(t2,) + e for e in rig.probes(t2, checks)]
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ TABLE-CLASS-ORDER
class TestTableClassOrder(unittest.TestCase):
    """TABLE-CLASS-ORDER. Evidence: documented requirement (SPECIFICATION-DECISIONS section 7: 2c before 2d with 32
    or fewer acquiring; core/sbcore.h: now is any monotonic clock). Clocks starting at 0, at -1000 and at -5.5: k = 1
    or 32 acquiring targets, the first first heard at T0; P0 positioned (10 NM) heard at T0 + 0.5; F positioned 50 NM
    away and the fillers (2 NM) heard at T0 + 1. A newcomer at T0 + 5 evicts a positioned target: without a
    reference an identification evicts P0 (heard least recently); with --ref one even position 3 NM away (nearer
    than F, rule 4 since the follow-up round) evicts F (farthest). No acquiring target is evicted. Note: the
    "negative now" part rests on reading "any monotonic clock" as allowing negative values; section 6 item 4 only
    excludes times earlier than the previous one."""

    def run_origins(self, origins):
        bad = []
        for T0 in origins:
            for k in (1, 32):
                for with_ref, victim in ((False, P0), (True, F)):
                    for impl in IMPLS:
                        rig = Rig(impl, **({"ref": REF} if with_ref else {}))
                        for i in range(k):
                            rig.ident(ACQ + i, T0 + i / 128)
                        rig.pair(P0, MID, T0 + 0.5)
                        rig.uat(F, FAR, T0 + 1.0)
                        rig.fill(T0 + 1.0, rig.n - 2 - k)
                        rig.run()
                        full(rig)
                        t = T0 + 5.0
                        case = (T0, k, with_ref)
                        # with --ref only a newcomer known to be nearer than F replaces it (rule 4, follow-up round)
                        nc = nc_even() if with_ref else nc_ident()
                        bad += [case + e for e in rig.event(t, nc, victim)]
                        bad += [case + e for e in rig.probes(t, [(ACQ, True), (NEW, True)])]
        return bad

    def test_clock_from_zero(self):
        self.assertEqual(self.run_origins((0.0,)), [])

    # SUSPECTED DEFECT: SPECIFICATION-DECISIONS section 7 (2c before 2d) with core/sbcore.h "now: any monotonic
    # clock". Expected: with T0 = -1000 or -5.5 (newcomer at -995 or -0.5), P0 (no reference) or F (--ref) is evicted
    # and the newcomer admitted. Observed in both bridges (Python, C 256 and 1024): the newcomer is not admitted and
    # no slot changes, as if a refusal period were running before any refusal happened (a refusal deadline that
    # starts at time 0 would do this). Low consequence for a real monotonic clock, which does not go negative.
    def test_clock_negative(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (no refusal before the first one).
        self.assertEqual(self.run_origins((-1000.0, -5.5)), [])


# ------------------------------------------------------------------ TABLE-TIE-LOWEST-SLOT
class TestTableTieLowestSlot(unittest.TestCase):
    """TABLE-TIE-LOWEST-SLOT. Evidence: documented requirement (SPECIFICATION-DECISIONS section 7, "ties to the
    lowest slot"). C core only (slot order is not documented for the Python bridge). Two lost targets last heard at
    the same now (both lose their track to an implausible jump at 1063): X1 entered slot 0 (freed by removal) after
    X2 took slot 1, so neither admission order nor first heard decides; the lower slot, X1, is evicted."""

    def test_two_lost_targets(self):
        bad = []
        for impl in C_IMPLS:
            rig = Rig(impl, ref=REF)
            rig.uat(Y, MID, 1000.0)
            rig.pair(X2, X2_POS, 1000.0)
            rig.fill(1000.0, rig.n - 2)
            rig.pair(X2, X2_POS, 1050.0)
            rig.refill(1050.0)
            rig.tick_at(1060.5)                          # Y silent 60.5 s: removed, slot 0 free
            rig.ident(X1, 1061.5)
            rig.pair(X1, X_POS, 1062.0)
            rig.pair(X2, X2_POS, 1062.0)
            rig.jump(X1, 1063.0)
            rig.jump(X2, 1063.0)
            rig.refill(1075.0)
            rig.run()
            full(rig)
            if rig.slotmap[:2] != [X1, X2]:
                bad.append((impl, "setup", rig.slotmap[:2]))
            bad += rig.event(1080.0, nc_uat(), X1)
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ EVICTION-CURRENT-REFERENCE
class TestEvictionCurrentReference(unittest.TestCase):
    """EVICTION-CURRENT-REFERENCE. Evidence: documented requirement (SPECIFICATION-DECISIONS section 7 rule 2c: the
    farthest from the reference, ownship or --ref; section 2: the Sentry's fix with NIC 1 to 11 no older than 10 s).
    Distances are from the reference current at each scan. The counter-wrap boundary (2^32 reference changes) is not
    checked: it is not practical through the public interface."""

    O1 = (33.5, -112.0)
    O2 = (33.5, -111.0)

    def test_ownship_moves_due_east(self):
        """Ownship at O1, then due east at O2 (same latitude code). C (100 NM south of O1) is farthest from O1 and goes
        at the first admission. At the second, A (50 NM west of O1) is farthest from O2, while B (15 NM east of O2) is
        farthest from O1: A must go."""
        o1, o2 = pb.gdl90_quantized(self.O1), pb.gdl90_quantized(self.O2)
        self.assertEqual(o1[0], o2[0])
        Cp, A, B = pb.offset(self.O1, 180.0, 100.0), pb.offset(self.O1, 270.0, 50.0), pb.offset(self.O2, 90.0, 15.0)
        fill_pos, n1, n2 = pb.offset(self.O2, 90.0, 2.0), pb.offset(self.O2, 0.0, 1.0), pb.offset(self.O2, 180.0, 1.0)
        d1 = {k: pb.dist_nm(o1, p) for k, p in (("C", Cp), ("A", A), ("B", B), ("f", fill_pos), ("n1", n1))}
        d2 = {k: pb.dist_nm(o2, p) for k, p in (("A", A), ("B", B), ("f", fill_pos), ("n1", n1), ("n2", n2))}
        self.assertEqual(max(d1, key=d1.get), "C")
        self.assertEqual(max(d2, key=d2.get), "A")
        self.assertGreater(d1["B"], max(d1["A"], d1["f"], d1["n1"]))
        bad = []
        t = 1100.0
        for impl in IMPLS:
            rig = Rig(impl)
            rig.uat(X, Cp, t - 5)
            rig.uat(X1, A, t - 5)
            rig.uat(X2, B, t - 5)
            rig.fill(t - 5, rig.n - 3, pos=fill_pos)
            rig.own(self.O1, t - 1)
            rig.run()
            full(rig)
            bad += [("first",) + e for e in rig.event(t, nc_uat(NEW, n1), X)]
            rig.own(self.O2, t + 1)
            rig.run()
            bad += [("second",) + e for e in rig.event(t + 2, nc_uat(NEW2, n2), X1)]
            bad += rig.probes(t + 2, [(X2, True), (X1, False)])
        self.assertEqual(bad, [])

    def test_fix_lost_then_back_at_the_same_position(self):
        """Fix at O: C (100 NM) goes. Fix lost (an invalid Ownship Report: position and NIC zero): no reference, so L
        (heard least recently) goes, and its slot gets N2, a UAT target 90 NM north of O. Fix back at O: N2 is now the
        farthest from O and must go (not judged by anything remembered from before the fix was lost)."""
        O = self.O1
        oq = pb.gdl90_quantized(O)
        Cp, Lp, far = pb.offset(O, 180.0, 100.0), pb.offset(O, 270.0, 30.0), pb.offset(O, 0.0, 90.0)
        fill_pos, n1, n3 = pb.offset(O, 90.0, 2.0), pb.offset(O, 0.0, 1.0), pb.offset(O, 180.0, 1.0)
        self.assertGreater(pb.dist_nm(oq, far), max(pb.dist_nm(oq, p) for p in (Lp, fill_pos, n1, n3)) + 50)
        bad = []
        t = 1100.0
        for impl in IMPLS:
            rig = Rig(impl)
            rig.uat(L, Lp, t - 6)
            rig.uat(X, Cp, t - 5)
            rig.fill(t - 5, rig.n - 2, pos=fill_pos)
            rig.own(O, t - 1)
            rig.run()
            full(rig)
            bad += [("fix",) + e for e in rig.event(t, nc_uat(NEW, n1), X)]
            rig.at(t + 1, lambda tt, r=rig: r.b.feed(tf.ownship(lat=0.0, lon=0.0, nic=0), harness.SENTRY, tt))
            rig.run()
            bad += [("no fix",) + e for e in rig.event(t + 2, nc_uat(NEW2, far), L)]
            rig.own(O, t + 3)
            rig.run()
            bad += [("fix back",) + e for e in rig.event(t + 4, nc_uat(0xB00003, n3), NEW2)]
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ DISTANCE-LIMIT-EQUALITY
def haversine_variants():
    """The documented metric (SPECIFICATION-DECISIONS section 6: haversine on a 3440.065 NM sphere) in 36 common
    double-precision evaluation orders: degree-to-radian conversion (math.radians, x * pi / 180, x * (pi / 180)),
    latitude difference (p2 - p1 or converted lat2 - lat1), longitude difference (converted difference or difference
    of converted values), and the final step (2 R asin(sqrt h), R 2 atan2(sqrt h, sqrt(1 - h)), R (2 asin(sqrt h)))."""
    rads = (math.radians, lambda x: x * math.pi / 180, lambda x: x * (math.pi / 180))
    r_nm = 3440.065

    def make(rad, dpm, form, dlm):
        def d(a, b):
            p1, p2 = rad(a[0]), rad(b[0])
            dp = (p2 - p1) if dpm == 0 else rad(b[0] - a[0])
            dl = rad(b[1] - a[1]) if dlm == 0 else rad(b[1]) - rad(a[1])
            s1, s2 = math.sin(dp / 2), math.sin(dl / 2)
            h = s1 * s1 + math.cos(p1) * math.cos(p2) * s2 * s2
            if form == 0:
                return 2 * r_nm * math.asin(math.sqrt(h))
            if form == 1:
                return r_nm * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))
            return r_nm * (2 * math.asin(math.sqrt(h)))
        return d
    return [make(r, dp, f, dl) for r in rads for dp in (0, 1) for f in (0, 1, 2) for dl in (0, 1)]


class TestDistanceLimitEquality(unittest.TestCase):
    """DISTANCE-LIMIT-EQUALITY, the surface limit. Evidence: documented requirement (SPECIFICATION-DECISIONS section
    6: single-message surface placement "under 40 NM", and "under" excludes the limit). A surface message (type code
    7, even, codes 101906 / 2913) and a --ref found by stepping its latitude and longitude by single ulps so that the
    distance from the reference to the decoded position is exactly 40.0 in every one of 36 common evaluation orders
    of the documented formula (asserted). At equality the target is not placed: no report for a new target, and a
    crowded table refuses it. Controls: the reference due south (distance under 40 in every order: placed) and
    1e-4 degree farther east (over 40: not placed).

    The other limits of this group are not checked (see the module report): exact equality depends on the order in
    which a product evaluates the formula, and only this input was found on which all 36 orders agree.

    Changed in the closure phase (open item O1): a single surface message no longer places a new target against a
    reference at any distance, so the new-target and crowded-newcomer checks expect no placement on all three sides.
    The 40 NM limit now applies only against the target's own recent position, a decoded CPR grid point; no input
    at exactly 40.0 NM from such a point has been constructed, so equality there is not checked."""

    CODES = (101906, 2913)
    D = (34.166221618652344, -111.99999595174984)
    REF_EQ = (33.50000421372457, -111.99995200490808)

    def refs(self):
        return [(self.REF_EQ, "equal", False), ((self.REF_EQ[0], self.D[1]), "below", True),
                ((self.REF_EQ[0], self.REF_EQ[1] + 1e-4), "above", False)]

    def test_oracle_self_check(self):
        variants = haversine_variants()
        for ref, side, placed in self.refs():
            self.assertEqual(spec_local(*self.CODES, 0, *ref, span=90.0), self.D, side)
            ds = {v(ref, self.D) for v in variants}
            if side == "equal":
                self.assertEqual(ds, {40.0})
            else:
                self.assertTrue(all((d < 40.0) == placed for d in ds), (side, ds))

    def test_new_target(self):
        bad = []
        for ref, side, placed in self.refs():
            for name in ("python", "c"):
                b = harness.both_bridges(ref=ref)[name]
                b.feed(msg_surface(0xAE0001, *self.CODES, 0), harness.SENTRY, 10.0)
                got = report_pos(b, 0xAE0001, 10.5)
                if got is not None:
                    bad.append((name, side, got))
        self.assertEqual(bad, [])

    def test_crowded_newcomer(self):
        bad = []
        for ref, side, placed in self.refs():
            for impl in IMPLS:
                rig = crowded(impl, fill_pos=pb.offset(ref, 90.0, 2.0), ref=ref)
                nc = Newcomer(NEW, msg_surface(NEW, *self.CODES, 0), "1090", None)
                bad += [(side,) + e for e in rig.event(1099.0, nc, None)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
