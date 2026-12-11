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


class TestStaleDefault(unittest.TestCase):
    def test_reported_until_stale_then_not(self):
        s = REQ["REQ-STALE-DEFAULT"]["value_s"]
        for name, b in harness.both_bridges().items():
            feed(b, payload(), 100.0)
            self.assertEqual(len(harness.reports(b.tick(100.0 + s - 1))), 1, name)
            self.assertEqual(harness.reports(b.tick(100.0 + s + 1)), [], name)


class TestDropAfter(unittest.TestCase):
    def test_identity_is_kept_until_the_drop_time_then_forgotten(self):
        drop = REQ["REQ-DROP-AFTER"]["value_s"]
        for gap, kept in ((drop - 2, True), (drop + 2, False)):
            for name, b in harness.both_bridges().items():
                feed(b, payload(), 100.0)
                b.tick(100.5)
                b.tick(100.0 + gap - 0.5)                    # the bridges expire targets when they tick
                feed(b, payload(mdb_type=0), 100.0 + gap)   # Basic payload: position, no call sign
                r, = harness.reports(b.tick(100.5 + gap))
                self.assertEqual(r.callsign == "REQ1", kept, (name, gap))


class TestSpeedGate(unittest.TestCase):
    def test_jump_beyond_the_gate_is_rejected_and_within_it_accepted(self):
        req = REQ["REQ-SPEED-GATE"]
        dt = 10.0
        limit = req["value_kt"] * dt / 3600.0 + req["slack_nm"]
        for factor, accepted in ((0.85, True), (1.15, False)):
            target = (LAT0 + limit * factor / 60.0, LON0)
            for name, b in harness.both_bridges().items():
                feed(b, payload(), 100.0)
                b.tick(100.5)
                feed(b, payload(lat=target[0]), 100.0 + dt)
                r, = harness.reports(b.tick(100.5 + dt))
                moved = haversine_nm((r.lat, r.lon), (LAT0, LON0)) > limit * 0.5
                self.assertEqual(moved, accepted, (name, factor))


if __name__ == "__main__":
    unittest.main()
