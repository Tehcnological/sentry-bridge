"""Position integrity, part 4: the position-jump gate (requirements.json REQ-SPEED-GATE; SPECIFICATION-DECISIONS
section 3).

Requirement: while the last accepted position is under window_s (30 s, arrival time) old, a new position farther
from it than value_kt x dt + slack_nm (900 kt, 0.1 NM) is rejected; dt is the arrival-time difference, or the
larger of that and (k + 1) x heartbeat_s when k >= 1 heartbeats arrived in between (ICD 3.1: traffic after a
heartbeat belongs to that heartbeat's second).

Inputs: UAT positions (24-bit codes, about 2.4 m) and 1090ES positions (CPR, about 5 m). Distances are computed
here on the coded positions with the spherical formula of test_features.py. No document states the distance
metric or Earth model the product uses, so the exact limit cannot be hit; cases sit 2.5 to 4 percent inside or
outside it (any spherical or ellipsoidal metric differs by well under 1 percent over these distances).
An accepted position is reported where it was sent; a rejected one is not reported there.
"""
import math
import unittest

import harness
import test_features as tf
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent.uat_builder import Payload, pack, signed11

REQ = {r["id"]: r for r in harness.json.loads((harness.ROOT / "verification" / "requirements.json").read_text())["requirements"]}
GATE = REQ["REQ-SPEED-GATE"]
CODE = (1 << 24) / 360.0
START = (33.5, -112.0)
HALF_CODE = 90.0 / (1 << 23) + 1e-12


def limit_nm(dt):
    return GATE["value_kt"] * dt / 3600.0 + GATE["slack_nm"]


def heartbeat():
    """GDL90 Heartbeat (ICD 3.1), GPS position valid, UAT initialized."""
    return harness.gdl90_reader.stuff(bytes([0x00, 0x81, 0x01, 0, 0, 0, 0]))


# ------------------------------------------------------------------ UAT
def uat_lat(code):
    return code / CODE


def uat_payload(lat_code, lon_code, address=0xA6A6A6):
    return pack(Payload(mdb_type=0, long=False, address=address, lat_raw=lat_code & 0x7FFFFF,
                        lon_raw=lon_code & 0xFFFFFF, alt_raw=241, nic=9, airground=0, vel_a=signed11(100),
                        vel_b=signed11(0), vv_raw=0))


def uat_move(nm, factor):
    """Latitude code offsets (start code, moved code) for a north move whose coded distance is factor x nm,
    rounded away from the limit, and the actual coded distance."""
    c0 = round(START[0] * CODE)
    lon = round(START[1] * CODE) / CODE
    step = tf.dist_nm((uat_lat(c0), lon), (uat_lat(c0 + 1), lon))
    n = math.floor(factor * nm / step) if factor < 1 else math.ceil(factor * nm / step)
    return c0, c0 + n, tf.dist_nm((uat_lat(c0), lon), (uat_lat(c0 + n), lon))


def uat_case(name, t_first, t_second, nm, factor, beats=(), lon_code=None):
    """First position at t_first, heartbeats at the given times, a north move of factor x nm at t_second.
    True when the second position is reported."""
    b = harness.both_bridges()[name]
    c0, c1, d = uat_move(nm, factor)
    assert (d < 0.975 * nm) if factor < 1 else (d > 1.025 * nm), (nm, factor, d)
    lon_code = round(START[1] * CODE) if lon_code is None else lon_code
    b.feed(harness.sentry_uat_datagram(uat_payload(c0, lon_code)), harness.SENTRY, t_first)
    b.tick(t_first)
    for t in beats:
        b.feed(heartbeat(), harness.SENTRY, t)
    b.feed(harness.sentry_uat_datagram(uat_payload(c1, lon_code)), harness.SENTRY, t_second)
    rs = [r for r in harness.reports(b.tick(t_second)) if r.address == 0xA6A6A6]
    return bool(rs) and abs(rs[0].lat - uat_lat(c1)) <= HALF_CODE


# ------------------------------------------------------------------ 1090ES
def es_case(name, t_pair, t_second, nm, factor, beats=()):
    """A pair at START ending at t_pair, then one even message factor x nm north at t_second (decoded against the
    target's own position). True when the second position is reported where it was sent."""
    b = harness.both_bridges()[name]
    icao = 0xA7A7A7
    dist = factor * nm
    tgt = tf.offset(START, 0.0, dist)
    yz, xz = adsb.cpr_airborne(*tgt, 0)
    want = cpr.local(yz, xz, 0, *tgt)
    yo, xo = adsb.cpr_airborne(*START, 1)
    first = cpr.local(yo, xo, 1, *START)
    d = tf.dist_nm(first, want)
    assert (d < 0.975 * nm) if factor < 1 else (d > 1.025 * nm), (nm, factor, d)
    for i, odd in enumerate((0, 1)):
        b.feed(harness.sentry_modes_datagram(adsb.df17(icao, adsb.airborne_position_me(*START, 7000, odd))),
               harness.SENTRY, t_pair - 0.25 * (1 - i))
    b.tick(t_pair)
    for t in beats:
        b.feed(heartbeat(), harness.SENTRY, t)
    b.feed(harness.sentry_modes_datagram(adsb.df17(icao, adsb.airborne_position_me(*tgt, 7000, 0))),
           harness.SENTRY, t_second)
    rs = [r for r in harness.reports(b.tick(t_second)) if r.address == icao]
    return bool(rs) and abs(rs[0].lat - want[0]) <= HALF_CODE


def beats_between(t0, t1, k):
    return [t0 + (t1 - t0) * (i + 1) / (k + 1) for i in range(k)]


class TestArrivalTime(unittest.TestCase):
    """k = 0 (no heartbeat between the positions): dt is the arrival-time difference. Inside (0.97) and outside
    (1.03) the limit at dt from 1 ms to 29.99 s."""

    DTS = (0.001, 0.5, 1.0, 5.0, 10.0, 29.99)

    def test_uat(self):
        bad = []
        for dt in self.DTS:
            for factor, accepted in ((0.97, True), (1.03, False)):
                for name in ("python", "c"):
                    if uat_case(name, 100.0, 100.0 + dt, limit_nm(dt), factor) != accepted:
                        bad.append((name, dt, factor))
        self.assertEqual(bad, [])

    def test_1090(self):
        bad = []
        for dt in (0.5, 1.0, 10.0, 29.99):
            for factor, accepted in ((0.96, True), (1.04, False)):
                for name in ("python", "c"):
                    if es_case(name, 100.0, 100.0 + dt, limit_nm(dt), factor) != accepted:
                        bad.append((name, dt, factor))
        self.assertEqual(bad, [])


class TestHeartbeats(unittest.TestCase):
    """k >= 1 heartbeats between the positions: dt = max(arrival difference, (k + 1) x heartbeat_s). Arrivals
    bunched (1 ms apart: the heartbeat term decides), and arrivals spread wider than the heartbeat term (the
    arrival term decides): each term is shown to matter on its own."""

    def cases(self):
        hb = GATE["heartbeat_s"]
        for k in (1, 2, 5, 9):
            yield k, 0.001, (k + 1) * hb               # bunched: heartbeats decide
        yield 1, 5.0, 5.0                              # arrival 5 s > 2 s
        yield 3, 3.0, 4.0 * hb                         # arrival 3 s < 4 s
        yield 3, 4.5, 4.5                              # arrival 4.5 s > 4 s

    def test_uat(self):
        bad = []
        for k, arrival, dt in self.cases():
            for factor, accepted in ((0.97, True), (1.03, False)):
                for name in ("python", "c"):
                    beats = beats_between(100.0, 100.0 + arrival, k)
                    if uat_case(name, 100.0, 100.0 + arrival, limit_nm(dt), factor, beats) != accepted:
                        bad.append((name, k, arrival, factor))
        self.assertEqual(bad, [])

    def test_1090(self):
        bad = []
        for k, arrival, dt in ((1, 0.001, 2.0), (5, 0.001, 6.0), (1, 5.0, 5.0)):
            for factor, accepted in ((0.96, True), (1.04, False)):
                for name in ("python", "c"):
                    beats = beats_between(100.0, 100.0 + arrival, k)
                    if es_case(name, 100.0, 100.0 + arrival, limit_nm(dt), factor, beats) != accepted:
                        bad.append((name, k, arrival, factor))
        self.assertEqual(bad, [])

    def test_heartbeats_do_not_close_the_window(self):
        """The 30 s window is arrival time: 29 and 40 heartbeats delivered within 30 ms make dt 30 s and 41 s, yet
        the previous position is 30 ms old, so the gate applies with those dt."""
        bad = []
        for k in (29, 40):
            dt = (k + 1) * GATE["heartbeat_s"]
            for factor, accepted in ((0.97, True), (1.03, False)):
                for name in ("python", "c"):
                    if uat_case(name, 100.0, 100.03, limit_nm(dt), factor, beats_between(100.0, 100.03, k)) != accepted:
                        bad.append((name, k, factor))
        self.assertEqual(bad, [])


class TestWindow(unittest.TestCase):
    """SPECIFICATION-DECISIONS section 3: the gate applies to a position "under 30 s old". A 50 NM jump (far past
    the 7.6 NM limit at 30 s): rejected at 29.99 s, accepted at exactly 30 s (not under 30 s old) and at 30.01 s.
    requirements.json words it "within window_s"; the section 3 wording is taken for the exact boundary."""

    def test_uat(self):
        for age, accepted in ((29.99, False), (30.0, True), (30.01, True)):
            for name in ("python", "c"):
                self.assertEqual(uat_case(name, 100.0, 100.0 + age, 50.0 / 1.03, 1.03), accepted, (name, age))

    def test_1090(self):
        for age, accepted in ((29.99, False), (30.0, True), (30.01, True)):
            for name in ("python", "c"):
                self.assertEqual(es_case(name, 100.0, 100.0 + age, 50.0 / 1.04, 1.04), accepted, (name, age))


if __name__ == "__main__":
    unittest.main()
