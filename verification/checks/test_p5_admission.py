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

SURE_POS = pb.offset(REF, 180.0, 3.0)     # one airborne message here is sure (under 60 NM)
UNSURE_POS = pb.offset(REF, 180.0, 120.0)  # under half a zone: decoded where it is, but not under 60 NM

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

    def test_without_a_reference_no_newcomer_is_sure(self):
        """Rule 3 without a reference: no distance is sure (section 7, rule 4), so the even position that would be
        sure 3 NM from a reference gets no exemption. 33 targets admitted on an identification, the earliest (ACQ)
        first heard at 1098.5: the 1090ES newcomer at 1099.25 is refused (ACQ has had under 2 s)."""
        bad = []
        for impl in IMPLS:
            rig = Rig(impl)
            rig.fill(1097.0, rig.n - 33)
            for i in range(33):
                rig.ident(ACQ + i, 1098.5 + i / 128)
            rig.run()
            full(rig)
            bad += rig.event(1099.25, nc_even(), None)
            bad += rig.probes(1099.25, [(ACQ, True)])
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


class TestTierLifecycle(unittest.TestCase):
    """Rule 4 tier of a target still collecting its first position: the latest position message decides, measured
    against the reference in use, in either direction (SPECIFICATION-DECISIONS section 7, rule 4, follow-up
    round 2). Setup as in test_crowded_unsure_acquiring_target_goes_before_a_sure_one: S (NEW2), first heard at
    t - 9.5, is the earliest of 33 acquiring targets; the 32 others (ACQ first) came by an identification. A
    newcomer's identification at t evicts S when S is not sure at t, else ACQ. S's messages carry one CPR parity
    (even), so they never pair and S stays acquiring."""
    T = 1100.0

    def run_s(self, s_msgs, victim, ref=REF, own=None):
        """s_msgs: [(seconds before T, datagram)] from S; own: seconds before T of one ownship report at REF
        (valid for 10 s)."""
        bad, t = [], self.T
        for impl in IMPLS:
            rig = Rig(impl, ref=ref) if ref else Rig(impl)
            if own is not None:
                rig.own(REF, t - own)
            rig.fill(t - 19, rig.n - 33)
            for dt, d in s_msgs:
                # each followed by an identification (no position: tier unchanged), so a probe can name S
                rig.at(t - dt, lambda t, r=rig, d=d: r._msg(t, NEW2, "1090", [d + dg_ident(NEW2)]))
            for i in range(32):
                rig.ident(ACQ + i, t - 9 + 0.125 * i)
            rig.refill(t - 3)
            rig.run()
            full(rig)
            bad += rig.event(t, nc_ident(), victim)
            keep = ACQ if victim == NEW2 else NEW2
            bad += rig.probes(t, [(keep, True), (NEW, True), (victim, False)])
        return bad

    def test_identified_target_becomes_sure_at_its_first_near_position(self):
        """S came by an identification (unsure), then one airborne position 3 NM away: sure, so ACQ goes."""
        self.assertEqual(self.run_s([(9.5, dg_ident(NEW2)), (9.4, dg_pair(NEW2, SURE_POS)[0])], ACQ), [])

    def test_sure_target_turns_unsure_when_its_next_position_is_far(self):
        """Sure at 3 NM, then a position 120 NM away (not under 60 NM): unsure, so S goes."""
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0]), (9.4, dg_pair(NEW2, UNSURE_POS)[0])],
                                    NEW2), [])

    def test_sure_target_turns_unsure_on_a_surface_position(self):
        """Sure at 3 NM, then a surface position 3 NM away: a surface estimate is never sure, so S goes."""
        surf = nc_surface_even(NEW2, SURE_POS).data
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0]), (9.4, surf)], NEW2), [])

    def test_message_without_a_position_keeps_the_tier(self):
        """Sure at 3 NM, then an identification: no new evidence, still sure, so ACQ goes."""
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0]), (9.4, dg_ident(NEW2))], ACQ), [])

    def test_sure_against_ownship_is_stale_once_the_reference_is_fixed(self):
        """Ownship (reported at t - 11, so the reference until t - 1) measured S sure; at t the --ref position is
        the reference, which S was never measured against, so S goes. With the same --ref throughout (no
        ownship), S stays sure and ACQ goes."""
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0])], NEW2, own=11.0), [])
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0])], ACQ), [])

    def test_sure_against_ownship_lapses_without_a_reference(self):
        """No --ref: ownship measured S sure; at t there is no reference, so no target is sure and S goes."""
        self.assertEqual(self.run_s([(9.5, dg_pair(NEW2, SURE_POS)[0])], NEW2, ref=None, own=11.0), [])

    def test_rule_3_uses_the_tier_now(self):
        """33 targets, each admitted on one even position 3 NM from ownship (reported at t - 11) within the last
        2 s; at t the --ref position is the reference, so none is sure now, and a sure newcomer (one even
        position 3 NM from the reference) evicts the earliest (ACQ) instead of being refused (rule 3)."""
        bad, t = [], self.T
        for impl in IMPLS:
            rig = Rig(impl, ref=REF)
            rig.own(REF, t - 11.0)
            rig.fill(t - 19, rig.n - 33)
            for i in range(33):
                rig.at(t - 1.5 + i / 128, lambda t, r=rig, a=ACQ + i: r._msg(t, a, "1090", [dg_pair(a, SURE_POS)[0] + dg_ident(a)]))
            rig.refill(t - 3)
            rig.run()
            full(rig)
            bad += rig.event(t, nc_even(), ACQ)
            bad += rig.probes(t, [(NEW, True), (ACQ, False)])
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
