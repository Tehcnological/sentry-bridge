"""Product requirements (verification/requirements.json), end to end through both bridges.

Inputs are UAT payloads from the independent packer (meaning confirmed by dump978 in test_uat_oracle.py);
outputs are read with the ICD reader. Values come from requirements.json, never from the code under test.
Distances use this file's own haversine, with margins far larger than any difference in Earth radius.
"""
import math
import unittest

import harness
from independent.uat_builder import Payload, pack, signed11

REQ = {r["id"]: r for r in harness.json.loads((harness.ROOT / "verification" / "requirements.json").read_text())["requirements"]}
LAT0, LON0 = 33.5, -112.0
CODE = (1 << 24) / 360.0


def payload(lat=LAT0, lon=LON0, mdb_type=1, callsign="REQ1"):
    return pack(Payload(mdb_type=mdb_type, long=mdb_type != 0, address=0xA5A5A5, lat_raw=round(lat * CODE) & 0x7FFFFF,
                        lon_raw=round(lon * CODE) & 0xFFFFFF, alt_raw=241, nic=9, airground=0,
                        vel_a=signed11(100), vel_b=signed11(0), vv_raw=0x400 | 1, emitter=1, callsign=callsign,
                        nacp=9))


def haversine_nm(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(h))


def feed(b, data, t):
    b.feed(harness.sentry_uat_datagram(data), harness.SENTRY, t)


def heartbeat():
    """GDL90 heartbeat (ICD 3.1): sent once per second, ahead of that second's traffic. Status bytes say GPS valid."""
    return harness.gdl90_reader.stuff(bytes([0x00, 0x81, 0x01, 0, 0, 0, 0]))


class TestStaleDefault(unittest.TestCase):
    def test_reported_until_stale_then_not(self):
        s = REQ["REQ-STALE-DEFAULT"]["value_s"]
        for age, shown in ((s - 0.01, True), (s, True), (s + 0.01, False)):
            for name, b in harness.both_bridges().items():
                feed(b, payload(), 100.0)
                self.assertEqual(len(harness.reports(b.tick(100.0 + age))), int(shown), (name, age))


class TestDropAfter(unittest.TestCase):
    def test_identity_is_kept_until_the_drop_time_then_forgotten(self):
        drop = REQ["REQ-DROP-AFTER"]["value_s"]
        for gap, kept in ((drop - 0.01, True), (drop, True), (drop + 0.01, False)):
            for name, b in harness.both_bridges().items():
                feed(b, payload(), 100.0)
                b.tick(100.5)
                b.tick(100.0 + gap)                          # the bridges expire targets when they tick
                feed(b, payload(mdb_type=0), 100.0 + gap)   # Basic payload: position, no call sign
                r, = harness.reports(b.tick(100.0 + gap))
                self.assertEqual(r.callsign == "REQ1", kept, (name, gap))

    def test_output_stops_at_the_stale_limit_long_before_the_drop(self):
        s, drop = REQ["REQ-STALE-DEFAULT"]["value_s"], REQ["REQ-DROP-AFTER"]["value_s"]
        for name, b in harness.both_bridges().items():
            feed(b, payload(), 100.0)
            for t in range(1, int(drop) + 2):
                self.assertEqual(len(harness.reports(b.tick(100.0 + t))), int(t <= s), (name, t))


class TestSpeedGate(unittest.TestCase):
    """A position is rejected when farther from the last accepted one than value_kt allows over dt, plus
    slack_nm; dt is the arrival-time difference, or (k + 1) heartbeat periods when k >= 1 heartbeats arrived in
    between and that is longer (ICD 3.1: traffic after a heartbeat belongs to that heartbeat's second)."""

    REQ = REQ["REQ-SPEED-GATE"]

    def limit(self, dt):
        return self.REQ["value_kt"] * dt / 3600.0 + self.REQ["slack_nm"]

    def moved(self, b, now, limit):
        r, = harness.reports(b.tick(now))
        return haversine_nm((r.lat, r.lon), (LAT0, LON0)) > limit * 0.5

    def test_jump_beyond_the_gate_is_rejected_and_within_it_accepted(self):
        dt = 10.0
        limit = self.limit(dt)
        for factor, accepted in ((0.85, True), (1.15, False)):
            target = (LAT0 + limit * factor / 60.0, LON0)
            for name, b in harness.both_bridges().items():
                feed(b, payload(), 100.0)
                b.tick(100.5)
                feed(b, payload(lat=target[0]), 100.0 + dt)
                self.assertEqual(self.moved(b, 100.5 + dt, limit), accepted, (name, factor))

    def test_heartbeats_between_positions_bound_the_time_when_arrivals_bunch_up(self):
        """Two positions 1 ms apart by arrival: no heartbeat between them, the arrival gap decides; k
        heartbeats, (k + 1) periods do. 0.9 and 1.1 of each limit."""
        hb = self.REQ["heartbeat_s"]
        for k in (0, 1, 3, 9):
            dt = (k + 1) * hb if k else 0.001
            limit = self.limit(dt)
            for factor, accepted in ((0.9, True), (1.1, False)):
                target = (LAT0 + limit * factor / 60.0, LON0)
                for name, b in harness.both_bridges().items():
                    feed(b, payload(), 100.0)
                    for i in range(k):
                        b.feed(heartbeat(), harness.SENTRY, 100.0 + 0.0001 * (i + 1))
                    feed(b, payload(lat=target[0]), 100.001)
                    self.assertEqual(self.moved(b, 100.5, limit), accepted, (name, k, factor))

    def test_burst_delivery_keeps_a_450_kt_target_on_every_tick(self):
        """A position and a heartbeat each second, as sent, delivered in 10 s bursts: once the first burst has
        arrived the target is reported on every tick, at the burst's last position."""
        kt = 450.0
        for name, b in harness.both_bridges().items():
            shown = 0
            for burst in range(6):
                arrive = 110.0 + 10 * burst
                for i, sec in enumerate(range(10 * burst, 10 * burst + 10)):
                    b.feed(heartbeat(), harness.SENTRY, arrive + 0.0002 * i)
                    feed(b, payload(lat=LAT0 + kt * sec / 3600.0 / 60.0), arrive + 0.0002 * i + 0.0001)
                for tick in range(10):
                    rs = harness.reports(b.tick(arrive + 0.5 + tick))
                    shown += len(rs)
                    if rs and tick == 0:
                        nm = haversine_nm((rs[0].lat, rs[0].lon), (LAT0, LON0))
                        self.assertAlmostEqual(nm, kt * (10 * burst + 9) / 3600.0, delta=0.01)
            self.assertEqual(shown, 60, name)


if __name__ == "__main__":
    unittest.main()
