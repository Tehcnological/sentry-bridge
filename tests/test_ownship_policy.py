"""Ownship position: availability apart from integrity and accuracy, and what each use needs
(verification/SPECIFICATION-DECISIONS.md section 2), checked on Python and C alike.

Availability (GDL90 ICD 3.4): an invalid fix has latitude, longitude and NIC all ZERO, so NIC 0 with a
position is available with unknown integrity. Per use: CPR reference and range plot NIC 1-11; flight log any
available position; callouts NIC and NACp 5 or better (the ICD's MFD recommendation calls 4 or lower
degraded); ownship-ghost hint NACp 7 or better. NIC and NACp 12-15 are unused, which counts as unknown.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import bridge
import gdl90
import sbcore_ffi
import sim
from test_traffic_semantics import surface_me

SENTRY = "192.168.4.1"
LIB = sbcore_ffi.load()
UTC0 = 1_765_432_100.0
FAR = (sim.ORIGIN[0] + 30 / 60.0, sim.ORIGIN[1])   # 30 NM north
FIXED = (sim.ORIGIN[0] - 1.0, sim.ORIGIN[1])        # a fixed reference 60 NM south of ownship


def ownship(nic, nacp, pos=sim.ORIGIN, alt=3000, track=0.0):
    """0x0A with NIC and NACp written as given, 12-15 included (encode_report would send those as 0)."""
    lat, lon = pos if pos else (0.0, 0.0)
    msg = bytearray(gdl90.parse(gdl90.encode_report(
        gdl90.Report(address=0, lat=lat, lon=lon, alt_ft=alt, track_deg=track, track_type=1), gdl90.MSG_OWNSHIP))[0].msg)
    msg[13] = (nic << 4) | nacp
    if pos is None:
        msg[5:11] = bytes(6)
    return gdl90.frame(bytes(msg))


def traffic(pos, alt=3000, odd=0, addr=0xA12345):
    return gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(addr, sim.me_airborne_position(*pos, alt, odd)))


def pair(pos, alt=3000):
    """An airborne even/odd pair in one datagram: since O2 only a pair places a new 1090ES target."""
    return traffic(pos, alt, 1) + traffic(pos, alt, 0)


def surface_pair(pos, addr=0xA12345):
    """A surface even/odd pair in one datagram: it is placed only with a reference, which picks the hemisphere
    and the longitude quadrant."""
    return b"".join(gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(addr, surface_me(*pos, odd=odd))) for odd in (1, 0))


class OwnshipPolicy:
    def make_bridge(self, **kw):
        raise NotImplementedError

    def logs(self, b):
        raise NotImplementedError

    def reports(self, b, now):
        return [gdl90.decode_report(gdl90.parse(fr)[0].msg) for fr in b.tick(now)]

    def ref_of(self, b):
        return b.summary().rsplit("ref=", 1)[1]

    def test_cpr_reference_needs_nic_1_to_11(self):
        """A surface position pair 30 NM away is placed only against a reference: NIC 0 and the unused 12-15 do
        not make ownship one, whatever NACp says. Changed in the closure phase (open item O2): a single airborne
        message is no longer placed against any reference, so the surface pair, which needs one, shows its use."""
        for nic, nacp, used in ((0, 9, False), (1, 0, True), (8, 9, True), (11, 11, True), (12, 9, False),
                                (15, 9, False)):
            with self.subTest(nic=nic, nacp=nacp):
                b = self.make_bridge()
                b.feed(ownship(nic, nacp), SENTRY, 0.0)
                b.feed(surface_pair(FAR), SENTRY, 0.5)
                self.assertEqual(len(self.reports(b, 1.0)), int(used))
                self.assertEqual(self.ref_of(b), "ownship" if used else "none")

    def test_unknown_integrity_falls_back_to_the_fixed_reference(self):
        """Changed in the closure phase (open item O2): a surface pair, which needs a reference, replaces the
        single airborne message, which no reference places any more."""
        b = self.make_bridge(ref=FIXED)
        b.feed(ownship(0, 9), SENTRY, 0.0)
        self.assertEqual(self.ref_of(b), "fixed")
        b.feed(surface_pair(FIXED), SENTRY, 0.5)   # placed against the fixed reference
        r, = self.reports(b, 1.0)
        self.assertLess(bridge.dist_nm(r.lat, r.lon, *FIXED), 0.01)

    def test_range_plot_uses_the_cpr_reference(self):
        for nic, nm in ((8, 30.0), (0, 0.0)):
            with self.subTest(nic=nic):
                b = self.make_bridge()
                b.feed(ownship(nic, 9), SENTRY, 0.0)
                b.feed(pair(FAR), SENTRY, 0.5)
                plot = b.range_nm() if callable(b.range_nm) else b.range_nm   # C wrapper: a method
                self.assertAlmostEqual(max(plot[0]), nm, delta=0.05)

    def test_flight_log_records_any_available_position(self):
        for nic, nacp, logged in ((0, 0, True), (0, 9, True), (8, 9, True), (12, 12, True)):
            with self.subTest(nic=nic, nacp=nacp):
                b = self.make_bridge()
                b.feed(ownship(nic, nacp), SENTRY, 0.0)
                self.assertEqual(b.flight_points(1.0, UTC0).startswith("O,"), logged)

    def test_invalid_fix_is_unavailable_and_ends_the_previous_one_at_once(self):
        b = self.make_bridge()
        b.feed(ownship(0, 0, pos=None), SENTRY, 0.0)
        self.assertEqual(b.flight_points(0.5, UTC0), "")
        b.feed(ownship(8, 9), SENTRY, 1.0)
        self.assertTrue(b.flight_points(1.5, UTC0))
        b.feed(ownship(0, 0, pos=None), SENTRY, 2.0)   # the next second's report: no fix
        self.assertEqual(b.flight_points(2.5, UTC0), "")
        self.assertEqual(self.ref_of(b), "none")

    def test_callouts_need_nic_and_nacp_5(self):
        ahead = (sim.ORIGIN[0] + 1.5 / 60.0, sim.ORIGIN[1])
        for nic, nacp, said in ((5, 5, True), (8, 9, True), (4, 9, False), (9, 4, False), (0, 9, False),
                                (12, 9, False), (9, 12, False)):
            with self.subTest(nic=nic, nacp=nacp):
                b = self.make_bridge(ref=sim.ORIGIN)
                b.feed(ownship(nic, nacp), SENTRY, 0.0)
                b.feed(pair(ahead), SENTRY, 0.5)
                b.tick(1.0)
                self.assertEqual(b.callouts(1.0), "Traffic, 12 o'clock, 1.5 miles, same altitude\n" if said else "")

    def test_ghost_hint_needs_nacp_7_and_a_current_fix(self):
        for nacp, age, hinted in ((7, 0, True), (6, 0, False), (0, 0, False), (9, 10, False)):
            with self.subTest(nacp=nacp, age=age):
                b = self.make_bridge(ref=sim.ORIGIN)
                b.feed(ownship(8, nacp), SENTRY, 0.0)
                for t in range(age, age + 12):   # age 10: the only fix is 10 s old when traffic starts
                    if not age:
                        b.feed(ownship(8, nacp), SENTRY, t)
                    b.feed(traffic(sim.ORIGIN, odd=t % 2), SENTRY, t + 0.5)
                    b.tick(t + 1.0)
                self.assertEqual(any("HINT" in m for m in self.logs(b)), hinted)


class TestPythonOwnshipPolicy(OwnshipPolicy, unittest.TestCase):
    def make_bridge(self, **kw):
        b = bridge.Bridge(log=lambda m: b.log_lines.append(m), **kw)
        b.log_lines = []
        return b

    def logs(self, b):
        return b.log_lines


@unittest.skipIf(LIB is None, "no C compiler available")
class TestCOwnshipPolicy(OwnshipPolicy, unittest.TestCase):
    def make_bridge(self, **kw):
        return sbcore_ffi.CBridge(LIB, **kw)

    def logs(self, b):
        return b.logs


if __name__ == "__main__":
    unittest.main()
