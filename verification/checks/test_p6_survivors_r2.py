"""Follow-up round 2, second survivor review: inputs that tell surviving mutants apart from the original.

Each case sits exactly on a limit that floating point can reach, found by searching the encodings, not by running
the C core. Expected values come from the specification or from the Python reference bridge.

Evidence class: documented requirement (core/sbcore.h: C mirrors bridge.py; SPECIFICATION-DECISIONS section 6,
convention 2: the jump gate rejects beyond its limit, so a jump exactly at the limit is accepted).
"""
import unittest

import bridge
import harness
import p4c_common as pc

LSB = 360.0 / 2 ** 24


class CalloutClockAtHalfHour(unittest.TestCase):
    """sb_callouts: the clock position is (bearing - track) mod 360 / 30, rounded half to even, as bridge.py
    computes it. Ownship and target share a longitude code (4224); the target's 1090ES position decodes (odd half
    newer, 19 longitude zones) to one unit in the last place west of it, 0.8 NM south, so the bearing is one unit
    above 180 and the relative bearing with a 45 degree track one unit above 135 (4.5 hours): 5 o'clock. A floor
    modulo that adds 360 to every positive remainder loses that unit and rounds the tie 16.5 to 4 o'clock."""

    def test_same_clock_as_reference(self):
        out = {}
        for name in pc.NAMES:
            b = pc.new(name)
            pc.feed(b, [pc.own(codes=(3260061, 4224), track=45.0, alt_ft=5000)]
                    + pc.pair(0xA70001, 69.94, 4224 * LSB, 5500), 10.0)
            b.tick(11.0)
            out[name] = b.callouts(11.0)
        self.assertEqual(out["python"], "Traffic, 5 o'clock, 0.8 miles, 500 feet above\n")
        self.assertEqual(out["c"], out["python"])


class JumpGateExactLimit(unittest.TestCase):
    """SPECIFICATION-DECISIONS section 3 and section 6 convention 2: a position is rejected only beyond
    900 kt x dt + 0.1 NM from the last one. Two UAT positions of one target, no heartbeat between them, dt chosen
    so that the distance equals the limit exactly in the documented metric as bridge.py computes it: the second
    position is accepted and reported."""

    A, B, DT = (1561213, -5219578), (1561614, -5219278), 2.0356030243416656

    def test_jump_at_the_limit_is_accepted(self):
        a, b = pc.F.code_point(self.A), pc.F.code_point(self.B)
        self.assertEqual(bridge.dist_nm(*a, *b), 900.0 * self.DT / 3600.0 + 0.1)   # the case is on the limit
        for name in pc.NAMES:
            with self.subTest(name=name):
                br = pc.new(name)
                br.feed(pc.uat(0xAB0001, codes=self.A), harness.SENTRY, 0.0)
                br.feed(pc.uat(0xAB0001, codes=self.B), harness.SENTRY, self.DT)
                got = [(r.lat_code, r.lon_code & 0xFFFFFF) for r in harness.reports(br.tick(self.DT))
                       if r.message_id == 20]
                self.assertEqual(got, [(self.B[0], self.B[1] & 0xFFFFFF)])


if __name__ == "__main__":
    unittest.main()
