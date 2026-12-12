"""Position integrity, part 4: the position-jump gate (requirements.json REQ-SPEED-GATE; SPECIFICATION-DECISIONS
sections 3 and 6).

Requirement: while the last accepted position is under window_s (30 s, arrival time; exactly 30 s: not applied)
old, a new position farther from it than value_kt x dt + slack_nm (900 kt, 0.1 NM) is rejected ("beyond the
limit": exactly at it is accepted); dt is the arrival-time difference, or the larger of that and
(k + 1) x heartbeat_s when k >= 1 heartbeats arrived in between (ICD 3.1).

Exact boundaries (section 6 metric: haversine, sphere of 3440.065 NM; verification/independent/p4a_boundary.py):
for each dt the coded positions nearest below and nearest above the limit are sent, UAT (24-bit codes, a north
move of whole codes) and 1090ES (17-bit CPR codes, decoded against the target's own position). No coded position
lies exactly on the limit (it is not a multiple of a code step); a candidate within 1e-9 NM of it would be skipped
and the run asserts none was. Times are binary doubles; the window is tested at the doubles next to 30 s and at
exactly 30 s. An accepted position is reported where it was sent; a rejected one is not reported there.
"""
import math
import unittest

import harness
from independent import p4a_boundary as pb
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent.uat_builder import Payload, pack, signed11

REQ = {r["id"]: r for r in harness.json.loads((harness.ROOT / "verification" / "requirements.json").read_text())["requirements"]}
GATE = REQ["REQ-SPEED-GATE"]
START = (33.5, -112.0)
HALF_CODE = 90.0 / (1 << 23) + 1e-12


def limit_nm(dt):
    return GATE["value_kt"] * dt / 3600.0 + GATE["slack_nm"]


def gate_dt(t_first, t_second, k):
    arrival = t_second - t_first            # the same double subtraction the bridges do
    return max(arrival, (k + 1) * GATE["heartbeat_s"]) if k >= 1 else arrival


def heartbeat():
    """GDL90 Heartbeat (ICD 3.1), GPS position valid, UAT initialized."""
    return harness.gdl90_reader.stuff(bytes([0x00, 0x81, 0x01, 0, 0, 0, 0]))


def beats_between(t0, t1, k):
    return [t0 + (t1 - t0) * (i + 1) / (k + 1) for i in range(k)]


def reported_at(b, icao, t, pos):
    rs = [r for r in harness.reports(b.tick(t)) if r.address == icao]
    return bool(rs) and abs(rs[0].lat - pos[0]) <= HALF_CODE and abs((rs[0].lon - pos[1] + 180) % 360 - 180) <= HALF_CODE


# ------------------------------------------------------------------ UAT
UAT_ICAO = 0xA6A6A6
C0 = (round(START[0] / pb.UAT_LSB), round(START[1] / pb.UAT_LSB))


def uat_payload(codes):
    return pack(Payload(mdb_type=0, long=False, address=UAT_ICAO, lat_raw=codes[0] & 0x7FFFFF,
                        lon_raw=codes[1] & 0xFFFFFF, alt_raw=241, nic=9, airground=0, vel_a=signed11(100),
                        vel_b=signed11(0), vv_raw=0))


def uat_north(limit):
    """The north moves (whole latitude codes) nearest below and above limit from C0."""
    n = int(limit / (pb.UAT_LSB * 60.0))
    cands = [((C0[0] + m, C0[1]), pb.code_pos(C0[0] + m, C0[1])) for m in range(max(n - 20, 0), n + 20)]
    return pb.straddle(cands, pb.code_pos(*C0), limit)


def uat_accepted(name, t_first, t_second, codes, beats=()):
    b = harness.both_bridges()[name]
    b.feed(harness.sentry_uat_datagram(uat_payload(C0)), harness.SENTRY, t_first)
    b.tick(t_first)
    for t in beats:
        b.feed(heartbeat(), harness.SENTRY, t)
    b.feed(harness.sentry_uat_datagram(uat_payload(codes)), harness.SENTRY, t_second)
    return reported_at(b, UAT_ICAO, t_second, pb.code_pos(*codes))


# ------------------------------------------------------------------ 1090ES
ES_ICAO = 0xA7A7A7
E0, O0 = adsb.cpr_airborne(*START, 0), adsb.cpr_airborne(*START, 1)
P0 = cpr.global_airborne(*E0, *O0, True)          # the first position: the pair, odd newest


def es_north(limit):
    """Even-message CPR codes nearest below and above limit north of P0, decoded against P0."""
    return pb.straddle(pb.cpr_local_cands(pb.offset(P0, 0.0, limit), 0, P0), P0, limit)


def es_accepted(name, t_pair, t_second, codes, beats=()):
    """A pair at START (even 0.25 s before t_pair, odd at t_pair), heartbeats, then one even message with the
    given codes at t_second. True when it is reported where it decodes."""
    b = harness.both_bridges()[name]
    b.feed(harness.sentry_modes_datagram(pb.airborne_msg(ES_ICAO, *E0, 0)), harness.SENTRY, t_pair - 0.25)
    b.feed(harness.sentry_modes_datagram(pb.airborne_msg(ES_ICAO, *O0, 1)), harness.SENTRY, t_pair)
    b.tick(t_pair)
    for t in beats:
        b.feed(heartbeat(), harness.SENTRY, t)
    b.feed(harness.sentry_modes_datagram(pb.airborne_msg(ES_ICAO, *codes, 0)), harness.SENTRY, t_second)
    return reported_at(b, ES_ICAO, t_second, cpr.local(*codes, 0, *P0))


class GateCase(unittest.TestCase):
    def run_gate(self, band, timings):
        """timings: (t_first, t_second, k). For each, the nearest coded position below the limit must be accepted
        and the nearest above rejected, in both bridges."""
        bad, skipped = [], 0
        for t1, t2, k in timings:
            limit = limit_nm(gate_dt(t1, t2, k))
            below, above, sk = (uat_north if band == "uat" else es_north)(limit)
            skipped += sk
            beats = beats_between(t1, t2, k)
            for (codes, _, d), accepted in ((below, True), (above, False)):
                for name in ("python", "c"):
                    run = uat_accepted if band == "uat" else es_accepted
                    if run(name, t1, t2, codes, beats) != accepted:
                        bad.append((name, t2 - t1, k, round(limit, 9), round(d, 9), accepted))
        self.assertEqual(skipped, 0, "a candidate within 1e-9 NM of a limit")
        self.assertEqual(bad, [], "(impl, arrival dt, k, limit NM, distance NM, expected accepted)")


class TestArrivalTime(GateCase):
    """k = 0 (no heartbeat between the positions): dt is the arrival-time difference."""

    def test_uat(self):
        self.run_gate("uat", [(100.0, 100.0 + dt, 0) for dt in (0.001, 0.5, 1.0, 5.0, 10.0, 29.99)]
                      + [(100.0, math.nextafter(130.0, 0.0), 0)])

    def test_1090(self):
        self.run_gate("1090", [(100.0, 100.0 + dt, 0) for dt in (0.5, 1.0, 10.0, 29.99)])


class TestHeartbeats(GateCase):
    """k >= 1 heartbeats between the positions: dt = max(arrival difference, (k + 1) x heartbeat_s). Bunched
    arrivals (1 ms: the heartbeat term decides) and spread arrivals (the arrival term decides), so each term is
    shown to matter on its own."""

    TIMINGS = [(100.0, 100.001, k) for k in (1, 2, 5, 9)] + [(100.0, 105.0, 1), (100.0, 103.0, 3), (100.0, 104.5, 3)]

    def test_uat(self):
        self.run_gate("uat", self.TIMINGS)

    def test_1090(self):
        self.run_gate("1090", [(100.0, 100.001, 1), (100.0, 100.001, 5), (100.0, 105.0, 1)])

    def test_heartbeats_do_not_close_the_window(self):
        """The 30 s window is arrival time: 29 and 40 heartbeats within 30 ms make dt 30 s and 41 s, yet the
        previous position is 30 ms old, so the gate applies with those dt."""
        self.run_gate("uat", [(100.0, 100.03, 29), (100.0, 100.03, 40)])


class TestWindow(unittest.TestCase):
    """The gate applies to a position under 30 s old (exactly 30 s: not applied; SPECIFICATION-DECISIONS section 6).
    A 50 NM jump (far beyond the 7.6 NM limit at 30 s): rejected at 29.99 s and at the double just below 30 s,
    accepted at exactly 30 s, the double just above, and 30.01 s."""

    AGES = ((100.0 + 29.99, False), (math.nextafter(130.0, 0.0), False), (130.0, True),
            (math.nextafter(130.0, 200.0), True), (130.01, True))

    def test_uat(self):
        codes = (C0[0] + round(50.0 / 60.0 / pb.UAT_LSB), C0[1])
        self.assertGreater(pb.dist_nm(pb.code_pos(*C0), pb.code_pos(*codes)), 49.0)
        for t, accepted in self.AGES:
            for name in ("python", "c"):
                self.assertEqual(uat_accepted(name, 100.0, t, codes), accepted, (name, t - 100.0))

    def test_1090(self):
        codes = adsb.cpr_airborne(*pb.offset(P0, 0.0, 50.0), 0)
        self.assertGreater(pb.dist_nm(P0, cpr.local(*codes, 0, *P0)), 49.0)
        for t, accepted in self.AGES:
            for name in ("python", "c"):
                self.assertEqual(es_accepted(name, 100.0, t, codes), accepted, (name, t - 100.0))


if __name__ == "__main__":
    unittest.main()
