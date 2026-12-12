"""Position integrity, part 2: how the tracker turns 1090ES position messages into positions over time.

Requirements (no protocol specification defines these; they are the documented product behaviour):
- docs/Command-Line.md, sbdecode: "a 1090ES target gets lat and lon once an even and an odd position message
  arrive within 10 seconds. --ref LAT,LON gives the receiver's position ...: a single message then places an
  aircraft within 60 NM of it, and positions more than 300 NM from it are rejected" ("Positions use the bridge's
  tracker").
- SPECIFICATION-DECISIONS.md section 2: the Sentry's fix is the CPR reference for single-message decoding with
  NIC 1 to 11, else the fixed reference; "a reference wrong by more than about 120 NM decodes traffic in the wrong
  CPR zone" (180 NM half zone less the 60 NM placement radius).
- SPECIFICATION-DECISIONS.md section 4: local CPR decoding against the target's own last position while
  now - pos_t < 60, "far inside the 170 NM local radius"; core/sbdecode.h: "the bridge trusts it to 170 NM".

Expected positions come from the CPR oracle (verification/independent/cpr_reference.py); distances and offsets
from test_features.py's spherical formulas (mean Earth radius 3440.065 NM). No document states the distance
metric the product uses, so distance cases sit at least 1 percent inside or outside each limit.
"""
import json
import subprocess
import unittest

import harness
import test_features as tf
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr

HALF_CODE = 90.0 / (1 << 23) + 1e-12
A = (40.0, -100.0)


def pos_msg(icao, pos, odd, feet=7000):
    return adsb.df17(icao, adsb.airborne_position_me(pos[0], pos[1], feet, odd))


def coded(pos, odd):
    """Where a message built for pos decodes (the reference at pos itself): the expected reported position."""
    yz, xz = adsb.cpr_airborne(pos[0], pos[1], odd)
    return cpr.local(yz, xz, odd, *pos)


def ident(icao):
    return adsb.df17(icao, adsb.identification_me(4, 0, "TRK1"))


def feed(b, msg, t):
    b.feed(harness.sentry_modes_datagram(msg), harness.SENTRY, t)


def report(b, icao, t):
    rs = [r for r in harness.reports(b.tick(t)) if r.address == icao]
    return (rs[0].lat, rs[0].lon) if rs else None


def at(got, want):
    return got is not None and abs(got[0] - want[0]) <= HALF_CODE and abs((got[1] - want[1] + 180) % 360 - 180) <= HALF_CODE


def sbdecode(lines, ref=None):
    """Run the sbdecode CLI; returns the decoded JSON objects in order."""
    cmd = [harness.os.environ["SBDECODE_BIN"]] + ([f"--ref={ref[0]},{ref[1]}"] if ref else [])
    out = subprocess.run(cmd, input="".join(l + "\n" for l in lines), capture_output=True, text=True, check=True).stdout
    return [json.loads(l) for l in out.splitlines() if l.strip()]


def avr(msg, t=None):
    """AVR line; with t, dump1090's 12 MHz receive timestamp ("@" and 12 hex digits)."""
    return (f"@{round(t * 12e6):012X}" if t is not None else "*") + msg.hex().upper() + ";"


def last_pos(objs, icao):
    ps = [(o["lat"], o["lon"]) for o in objs if o.get("icao") == f"{icao:06X}" and "lat" in o]
    return ps[-1] if ps else None


class TestPairWindow(unittest.TestCase):
    """docs/Command-Line.md: an even and an odd message "within 10 seconds" give a position (no reference, no
    earlier position). Below (9.99 s) placed, above (10.01 s) not. Exactly 10 s: the documentation does not say
    whether "within" includes it, so it is not asserted."""

    def test_bridges(self):
        for dt, placed in ((0.5, True), (9.99, True), (10.01, False), (30.0, False)):
            for odd_first in (False, True):
                for name, b in harness.both_bridges().items():
                    icao = 0x710001
                    feed(b, pos_msg(icao, A, int(odd_first)), 100.0)
                    feed(b, pos_msg(icao, A, int(not odd_first)), 100.0 + dt)
                    got = report(b, icao, 100.0 + dt)
                    want = coded(A, int(not odd_first))
                    self.assertEqual(at(got, want), placed, (name, dt, odd_first, got))
                    if not placed:
                        self.assertIsNone(got, (name, dt, odd_first))

    def test_sbdecode_with_receive_timestamps(self):
        for dt, placed in ((9.99, True), (10.01, False)):
            icao = 0x710002
            objs = sbdecode([avr(pos_msg(icao, A, 0), 100.0), avr(pos_msg(icao, A, 1), 100.0 + dt)])
            got = last_pos(objs, icao)
            self.assertEqual(at(got, coded(A, 1)), placed, (dt, got))
            if not placed:
                self.assertIsNone(got, dt)


class TestOwnPositionWindow(unittest.TestCase):
    """SPECIFICATION-DECISIONS section 4: a single message is decoded against the target's own last position
    while now - pos_t < 60 s. The target is kept alive by identification messages (REQ-DROP-AFTER counts any
    message); no reference and no recent pair, so only the own-position decode can place the new message.
    Ages 59.99 (placed), exactly 60 (not), 60.01 (not); times are binary-exact so the age 60 is exact."""

    def test_age_boundary(self):
        B = tf.offset(A, 0.0, 1.0)
        for age, placed in ((30.0, True), (59.99, True), (60.0, False), (60.01, False)):
            for name, b in harness.both_bridges().items():
                icao = 0x720001
                feed(b, pos_msg(icao, A, 0), 100.0)
                feed(b, pos_msg(icao, A, 1), 100.5)          # pos_t = 100.5
                self.assertTrue(at(report(b, icao, 100.5), coded(A, 1)), name)
                t = 100.5 + age
                for k in range(105, 161, 5):
                    if k < t:
                        feed(b, ident(icao), float(k))
                        b.tick(float(k))
                feed(b, pos_msg(icao, B, 1), t)
                got = report(b, icao, t)
                self.assertEqual(at(got, coded(B, 1)), placed, (name, age, got))
                if not placed:
                    self.assertIsNone(got, (name, age))


class TestOwnPositionRadius(unittest.TestCase):
    """core/sbdecode.h ("the bridge trusts it to 170 NM") and SPECIFICATION-DECISIONS section 4 ("the 170 NM
    local radius"): a single message decoded against the target's own last position is placed within 170 NM of
    it. 45 s after the last position (past the 30 s position-jump window, inside the 60 s decode window): 168 NM
    placed, 172 NM not (no reference, no pair)."""

    def test_radius(self):
        for nm, placed in ((100.0, True), (168.0, True), (172.0, False)):
            for bearing in (0.0, 90.0, 180.0, 270.0):
                B = tf.offset(A, bearing, nm)
                for name, b in harness.both_bridges().items():
                    icao = 0x730001
                    feed(b, pos_msg(icao, A, 0), 100.0)
                    feed(b, pos_msg(icao, A, 1), 100.5)
                    for t in (110.0, 120.0, 130.0, 140.0):
                        feed(b, ident(icao), t)
                    feed(b, pos_msg(icao, B, 0), 145.5)
                    got = report(b, icao, 145.5)
                    self.assertEqual(at(got, coded(B, 0)), placed, (name, nm, bearing, got))
                    if not placed:
                        self.assertIsNone(got, (name, nm, bearing))


class TestReferencePlacement(unittest.TestCase):
    """A single airborne message of a new target, placed against the fixed reference (--ref) or the Sentry's fix
    (NIC 8): docs/Command-Line.md "a single message then places an aircraft within 60 NM of it". 59 NM placed at
    the decoded position, 61 NM not placed; eight bearings, even and odd."""

    CASES = ((1.0, True), (30.0, True), (59.0, True), (61.0, False), (100.0, False))

    def run_case(self, name, nm, bearing, odd, use_ownship):
        tgt = tf.offset(tf.OWN, bearing, nm)
        b = harness.both_bridges(**({} if use_ownship else {"ref": tf.OWN}))[name]
        icao = 0x740001
        if use_ownship:
            b.feed(tf.ownship(nic=8, nacp=9), harness.SENTRY, 10.0)
        feed(b, pos_msg(icao, tgt, odd), 10.1)
        return report(b, icao, 10.5), coded(tgt, odd)

    def check(self, use_ownship):
        bad = []
        for nm, placed in self.CASES:
            for bearing in range(0, 360, 45):
                for odd in (0, 1):
                    for name in ("python", "c"):
                        got, want = self.run_case(name, nm, float(bearing), odd, use_ownship)
                        if (at(got, want) != placed) or (not placed and got is not None):
                            bad.append((name, nm, bearing, odd, got))
        return bad

    def test_fixed_reference(self):
        self.assertEqual(self.check(False), [])

    def test_ownship_fix(self):
        self.assertEqual(self.check(True), [])

    def test_sbdecode_reference(self):
        bad = []
        for nm, placed in self.CASES:
            for bearing in range(0, 360, 45):
                for odd in (0, 1):
                    tgt = tf.offset(tf.OWN, float(bearing), nm)
                    got = last_pos(sbdecode([avr(pos_msg(0x740002, tgt, odd))], ref=tf.OWN), 0x740002)
                    if at(got, coded(tgt, odd)) != placed or (not placed and got is not None):
                        bad.append((nm, bearing, odd, got))
        self.assertEqual(bad, [])


class TestSbdecodeGlobalRange(unittest.TestCase):
    """docs/Command-Line.md, sbdecode --ref: "positions more than 300 NM from it are rejected". An even/odd pair
    (globally decoded, no ambiguity) 298 NM away is placed, 302 NM away is not."""

    def run_range(self, cases):
        bad = []
        for nm, placed in cases:
            for bearing in (0.0, 90.0, 180.0, 270.0):
                tgt = tf.offset(tf.OWN, bearing, nm)
                icao = 0x750001
                objs = sbdecode([avr(pos_msg(icao, tgt, 0)), avr(pos_msg(icao, tgt, 1))], ref=tf.OWN)
                got = last_pos(objs, icao)
                if at(got, coded(tgt, 1)) != placed or (not placed and got is not None):
                    bad.append((nm, bearing, got))
        return bad

    def test_range(self):
        self.assertEqual(self.run_range(((150.0, True), (298.0, True), (600.0, False))), [])

    @unittest.expectedFailure
    def test_just_beyond_300_nm(self):
        # SUSPECTED DEFECT: docs/Command-Line.md says positions more than 300 NM from --ref are rejected. Observed:
        # at 302 NM east or west the first (even) message is placed alone against the reference, in the CPR zone
        # next to the true one, about 59.5 NM from the reference and 361 NM from the aircraft (see
        # TestNoAliasPlacement).
        self.assertEqual(self.run_range(((302.0, False),)), [])


class TestNoAliasPlacement(unittest.TestCase):
    """Local CPR decoding is right only while the target is within half a zone (about 180 NM airborne) of the
    reference (Riddle, locally unambiguous decoding; core/sbdecode.h). A target 302 to 418 NM from the
    reference is sent as a single message, even or odd, five bearings: its locally decoded position lands one
    zone (about 360 NM) closer, inside the 60 NM placement radius. A report, if any, must be at the true
    position; not reporting it is the only correct outcome from one message."""

    def wrong(self):
        bad = []
        for nm in (302.0, 330.0, 360.0, 400.0, 418.0):
            for bearing in (0.0, 45.0, 90.0, 180.0, 270.0):
                tgt = tf.offset(tf.OWN, bearing, nm)
                for odd in (0, 1):
                    for use_own in (False, True):
                        for name, b in harness.both_bridges(**({} if use_own else {"ref": tf.OWN})).items():
                            if use_own:
                                b.feed(tf.ownship(nic=8, nacp=9), harness.SENTRY, 10.0)
                            feed(b, pos_msg(0x760001, tgt, odd), 10.1)
                            got = report(b, 0x760001, 10.5)
                            if got is not None and not at(got, coded(tgt, odd)):
                                bad.append((name, use_own, nm, bearing, odd, round(tf.dist_nm(got, tgt), 1)))
                    got = last_pos(sbdecode([avr(pos_msg(0x760002, tgt, odd))], ref=tf.OWN), 0x760002)
                    if got is not None and not at(got, coded(tgt, odd)):
                        bad.append(("sbdecode", True, nm, bearing, odd, round(tf.dist_nm(got, tgt), 1)))
        return bad

    @unittest.expectedFailure
    def test_single_message_beyond_half_zone(self):
        # SUSPECTED DEFECT: DO-260B / Riddle local decoding is valid only within half a zone of the reference;
        # expected: no report (or the true position). Observed in both bridges (fixed reference and ownship fix)
        # and sbdecode: the aircraft is reported 12 to 60 NM from the reference, 361 to 369 NM from where it is,
        # until a pair arrives (a pair is then rejected by the global range check). The 60 NM radius plus the
        # 300 NM global limit add up to one zone, so they cannot catch it.
        self.assertEqual(self.wrong(), [])


if __name__ == "__main__":
    unittest.main()
