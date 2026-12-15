"""Follow-up round: admission to a full target table by distance (SPECIFICATION-DECISIONS section 7, rule 4).

With a reference, a newcomer whose victim would be the farthest reported target (rule 2c) is admitted only if it
is known to be nearer: a UAT position, or one 1090ES position decoded against the reference (half a CPR zone,
180 NM airborne, decides the decode, Doc 9871 and docs/Decoder-Spec.md). A message without a position is refused.
Drivers and the expected-table model are test_p4_table's (Rig); positions come from the independent builders.
Nothing here is taken from a run of the product.

Evidence class: documented requirement (section 7 rule 4 is proposed for owner ratification).
"""
import unittest

from independent import p4a_boundary as pb
import harness
from independent import adsb_builder as adsb
from test_p4_table import (ACQ, FAR, IMPLS, NEW, NEW2, NEW_POS, REF, F, Newcomer, Rig, dg_ident, dg_pair, full,
                           nc_even, nc_ident, nc_uat)

T0 = 1000.0


def table_with_f(impl, f_uat=True):
    """A full table with a reference: F 50 NM away (the farthest), fillers 2 NM away; all reported at T0 + 1."""
    rig = Rig(impl, ref=REF)
    (rig.uat if f_uat else rig.pair)(F, FAR, T0)
    rig.fill(T0, rig.n - 1)
    rig.run()
    full(rig)
    return rig


def nc_surface_even(addr=NEW, pos=NEW_POS, tc=7):
    """One even surface position (type code tc, 5 to 8) and an identification of addr."""
    me = adsb.surface_position_me(pos[0], pos[1], 0, kt=12.0, track=90.0, tc=tc)
    return Newcomer(addr, harness.sentry_modes_datagram(adsb.df17(addr, me)) + dg_ident(addr), "1090")


def nc_odd_then_ident(addr, pos):
    """One odd airborne position and an identification of addr."""
    return Newcomer(addr, dg_pair(addr, pos)[1] + dg_ident(addr), "1090")


class TestAdmissionByDistance(unittest.TestCase):
    def check(self, nc, victim, f_uat=True):
        bad = []
        for impl in IMPLS:
            rig = table_with_f(impl, f_uat)
            t = T0 + 2.0
            bad += rig.event(t, nc, victim)
            if victim == F:
                bad += rig.probes(t, [(NEW, True), (F, False)])
            else:
                bad += rig.probes(t, [(F, True)])
        return bad

    def test_nearer_1090_newcomer_replaces_the_farthest(self):
        """One even position 3 NM away, nearer than F (50 NM): F goes, the newcomer stays (it is placed by its
        pair later; the probe sends it)."""
        self.assertEqual(self.check(nc_even(), F), [])

    def test_newcomer_without_a_position_is_refused(self):
        """An identification says nothing about distance: refused, F stays."""
        self.assertEqual(self.check(nc_ident(), None), [])

    def test_farther_1090_newcomer_is_refused(self):
        """One even position 60 NM away, farther than F: refused."""
        self.assertEqual(self.check(nc_even(pos=pb.offset(REF, 90.0, 60.0)), None), [])

    def test_uat_newcomer_nearer_or_not(self):
        """UAT carries its position: 3 NM away it replaces F; at F's own position (equal distance, not nearer)
        and 60 NM away it is refused."""
        self.assertEqual(self.check(nc_uat(), F), [])
        self.assertEqual(self.check(nc_uat(pos=FAR), None), [])
        self.assertEqual(self.check(nc_uat(pos=pb.offset(REF, 90.0, 60.0)), None), [])

    def test_surface_newcomer_decoded_on_the_surface_span(self):
        """A surface position 3 NM away, decoded against the reference on the surface span (90 degrees; Doc 9871
        surface CPR, docs/Decoder-Spec.md): nearer than F, so F goes. Decoded on the airborne span it would land
        about 90 NM away and be refused. Every surface type code, 5 to 8, carries a position (Doc 9871)."""
        for tc in (5, 7, 8):
            self.assertEqual(self.check(nc_surface_even(tc=tc), F), [], tc)

    def test_aircraft_beyond_half_a_zone_cannot_look_near(self):
        """An aircraft 200 NM north: one message decoded against the reference lands a zone nearer, about 160 NM
        south, still farther than F (50 NM): refused, as its true distance requires."""
        self.assertEqual(self.check(nc_odd_then_ident(NEW, pb.offset(REF, 0.0, 200.0)), None), [])

    def test_refused_aircraft_is_admitted_once_nearer(self):
        """No starvation of an approaching aircraft: refused at 60 NM, admitted (replacing F) when its next
        message puts it 3 NM away."""
        bad = []
        for impl in IMPLS:
            rig = table_with_f(impl)
            bad += rig.event(T0 + 2.0, nc_even(pos=pb.offset(REF, 90.0, 60.0)), None)
            bad += rig.event(T0 + 2.5, nc_even(pos=NEW_POS), F)
            bad += rig.probes(T0 + 2.5, [(NEW, True), (F, False)])
        self.assertEqual(bad, [])

    def test_crowded_unsure_acquiring_target_goes_before_a_sure_one(self):
        """Rule 2b: more than 32 targets still collecting their first position. S, admitted on a sure distance (one
        even position 3 NM from the reference), was first heard before every other one; the 32 others were
        admitted on an identification (no distance). The newcomer evicts the earliest unsure one, ACQ, not S."""
        bad = []
        for impl in IMPLS:
            t = 1100.0
            rig = Rig(impl, ref=REF)
            rig.fill(t - 19, rig.n - 33)
            rig.at(t - 9.5, lambda t, r=rig: r._msg(t, NEW2, "1090", [nc_even(NEW2).data]))
            for i in range(32):
                rig.ident(ACQ + i, t - 9 + 0.125 * i)
            rig.refill(t - 3)
            rig.run()
            full(rig)
            bad += rig.event(t, nc_ident(), ACQ)
            bad += rig.probes(t, [(NEW2, True), (NEW, True), (ACQ, False)])
        self.assertEqual(bad, [])

    def test_sure_newcomer_is_not_refused_without_a_scan(self):
        """Rule 3: after a refusal, newcomers are refused without a scan until the victim has had its 2 s, unless
        their distance is sure. 33 targets admitted on an identification, the earliest (ACQ) first heard at 1098.5;
        an identification at 1099 is refused; a sure newcomer (one even position 3 NM away) at 1099.25 evicts ACQ."""
        bad = []
        for impl in IMPLS:
            rig = Rig(impl, ref=REF)
            rig.fill(1097.0, rig.n - 33)
            for i in range(33):
                rig.ident(ACQ + i, 1098.5 + i / 128)
            rig.run()
            full(rig)
            bad += rig.event(1099.0, nc_ident(NEW2), None)
            bad += rig.event(1099.25, nc_even(), ACQ)
            bad += rig.probes(1099.25, [(NEW, True), (ACQ, False)])
        self.assertEqual(bad, [])

    def test_without_a_reference_the_rule_does_not_apply(self):
        """No ownship, no --ref: an identification still replaces a positioned target (rule 2c, least recently
        heard: F, heard first)."""
        bad = []
        for impl in IMPLS:
            rig = Rig(impl)
            rig.pair(F, FAR, T0)
            rig.fill(T0 + 0.5, rig.n - 1)
            rig.run()
            full(rig)
            bad += rig.event(T0 + 2.0, nc_ident(), F)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
