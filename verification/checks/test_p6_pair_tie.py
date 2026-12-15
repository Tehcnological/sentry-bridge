"""Follow-up round 2: C and the Python reference place the same half of a pair whose halves tie on time.

From the independent validation of proposed equivalent mutants (mutant b33, odd_time 1 -> 2: at 2^53 + 4 s the one
second tie adjustment is below the clock's resolution, so the original and the mutant place different halves, and
only the original matches bridge.py). Expected values come from the Python reference bridge, never from a run of the
C core.

Evidence class: documented requirement (core/sbcore.h: C mirrors bridge.py; now is seconds of any monotonic clock).
Known limitation, recorded for the owner: at such clock values both bridges place the older half, against their own
tie rule (the message just received is placed); no real clock reaches 2^53 s.
"""
import unittest

import harness
import p4c_common as pc
import test_features as tf
from independent import adsb_builder as adsb

P = (33.5, -112.0)
X = 0xA6E001


class PairTieParity(unittest.TestCase):
    """Both halves of a pair in one datagram tie on time. Whatever the bridges place, they place the same."""

    def test_same_placement_as_reference(self):
        north = tf.offset(P, 0.0, 0.5)
        dg = (pc.modes(X, adsb.airborne_position_me(*north, 5000, 1))
              + pc.modes(X, adsb.airborne_position_me(*P, 5000, 0)))
        for now in (1000.0, 2.0 ** 53 + 4):
            with self.subTest(now=now):
                out = {}
                for name in pc.NAMES:
                    b = pc.new(name)
                    b.feed(dg, harness.SENTRY, now)
                    out[name] = [(r.address, r.lat, r.lon) for r in harness.reports(b.tick(now))]
                self.assertEqual(len(out["python"]), 1)
                self.assertEqual(out["c"], out["python"])


if __name__ == "__main__":
    unittest.main()
